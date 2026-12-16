"""Configuration-driven acquisition from Linux procfs and sysfs text files.

This reader deliberately has no CPU, memory, or system metric knowledge. Each
field declares its root, path, parsing operation, selection keys, and explicit
transformations in device configuration.
"""
from __future__ import annotations

import math
import re
import threading
import time
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source
from ._shared import device_file_access, expand_field_id

_SAFE_RELATIVE = re.compile(r"^[A-Za-z0-9_./*+-]+$")
_SAFE_GLOB = re.compile(r"^[A-Za-z0-9_./*+?!\[\]-]+$")
_INSTANCE_INVALID = re.compile(r"[^A-Za-z0-9_-]+")
_COUNTER_INIT_LOCK = threading.Lock()


def _path(root: Path, relative: Any, field_id: str) -> Path:
    if not isinstance(relative, str) or not relative or not _SAFE_RELATIVE.fullmatch(relative):
        raise ValueError(f"invalid relative path for {field_id}: {relative!r}")
    candidate = root / relative
    # Paths are declarative and must remain beneath the selected proc/sys root.
    resolved_root = root.resolve()
    resolved_candidate = candidate.resolve(strict=False)
    if resolved_candidate != resolved_root and resolved_root not in resolved_candidate.parents:
        raise ValueError(f"path escapes configured root for {field_id}: {relative!r}")
    return candidate


def _root(settings: dict[str, Any], name: Any, field_id: str) -> Path:
    if name == "proc":
        value = settings.get("proc_root", "/proc")
    elif name == "sys":
        value = settings.get("sys_root", "/sys")
    else:
        raise ValueError(f"root must be 'proc' or 'sys' for {field_id}")
    return Path(value)


def _number(raw: str | None, value_type: str, field_id: str) -> int | float | str | None:
    if raw is None:
        return None
    if value_type == "text":
        return raw
    try:
        if value_type == "integer":
            try:
                return int(raw, 0)
            except ValueError:
                return int(raw, 10)
        if value_type == "float":
            value = float(raw)
            return value if math.isfinite(value) else None
    except ValueError:
        return None
    raise ValueError(f"unsupported value_type for {field_id}: {value_type!r}")


def _transform(value: int | float | str | None, pointer: dict[str, Any], field_id: str):
    if value is None or isinstance(value, str):
        return value
    # Preserve integer values when the configured transform is the identity.
    # Using 1.0/0.0 here silently promoted integer procfs counters to floats.
    scale = pointer.get("scale", 1)
    offset = pointer.get("offset", 0)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale):
        raise ValueError(f"invalid scale for {field_id}")
    if isinstance(offset, bool) or not isinstance(offset, (int, float)) or not math.isfinite(offset):
        raise ValueError(f"invalid offset for {field_id}")
    value = value * scale + offset
    minimum = pointer.get("minimum")
    maximum = pointer.get("maximum")
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    precision = pointer.get("round")
    if precision is not None:
        if isinstance(precision, bool) or not isinstance(precision, int) or not 0 <= precision <= 12:
            raise ValueError(f"invalid round precision for {field_id}")
        value = round(value, precision)
    return value if math.isfinite(value) else None


def _quantity(raw: str | None, pointer: dict[str, Any], field_id: str):
    if raw is None:
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*", raw)
    if match is None:
        return None
    multipliers = pointer.get("suffix_multipliers", {"": 1})
    if not isinstance(multipliers, dict):
        raise ValueError(f"suffix_multipliers must be an object for {field_id}")
    suffix = match.group(2)
    multiplier = multipliers.get(suffix)
    if isinstance(multiplier, bool) or not isinstance(multiplier, (int, float)):
        return None
    value = float(match.group(1)) * multiplier
    if not math.isfinite(value):
        return None
    return int(value) if value.is_integer() else value


def _valid_glob_pattern(pattern: Any) -> bool:
    if not isinstance(pattern, str) or not pattern or not _SAFE_GLOB.fullmatch(pattern):
        return False
    # Permit bracket character classes (e.g. cpu[0-9]*) but reject unmatched
    # or empty classes rather than letting malformed patterns act as literals.
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "]":
            return False
        if char == "[":
            end = pattern.find("]", index + 1)
            if end < 0 or end == index + 1:
                return False
            index = end
        index += 1
    return True


def _glob_paths(root: Path, pattern: str, field_id: str):
    if not _valid_glob_pattern(pattern):
        raise ValueError(f"invalid glob pattern for {field_id}")
    resolved_root = root.resolve()
    try:
        paths = sorted(root.glob(pattern), key=lambda item: str(item))
    except OSError:
        return []
    safe = []
    for path in paths:
        try:
            resolved = path.resolve(strict=False)
        except OSError:
            continue
        if resolved == resolved_root or resolved_root in resolved.parents:
            safe.append(path)
    return safe


def _range_list_count(value: str | None):
    if value is None or not value.strip():
        return None
    intervals = []
    for item in value.split(","):
        match = re.fullmatch(r"\s*(\d+)(?:-(\d+))?\s*", item)
        if match is None:
            return None
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if end < start:
            return None
        intervals.append((start, end))
    intervals.sort()
    total = 0
    current_start = current_end = -1
    for start, end in intervals:
        if current_start == -1:
            current_start, current_end = start, end
        elif start <= current_end + 1:
            current_end = max(current_end, end)
        else:
            total += current_end - current_start + 1
            current_start, current_end = start, end
    return total + (current_end - current_start + 1)


def _counter_ratio(reader, root: Path, pointer: dict[str, Any], field: dict[str, Any]):
    field_id = field["id"]
    path = _path(root, pointer.get("path"), field_id)
    text = reader.read_text(path)
    if text is None:
        return {}
    pattern = pointer.get("record_regex")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"record_regex is required for {field_id}")
    try:
        record_re = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid record_regex for {field_id}: {exc}") from exc
    numerator = pointer.get("numerator_indices")
    denominator = pointer.get("denominator_indices")
    subtract = pointer.get("subtract_indices", [])
    for name, indices in (("numerator_indices", numerator), ("denominator_indices", denominator), ("subtract_indices", subtract)):
        if not isinstance(indices, list) or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in indices):
            raise ValueError(f"{name} must be an array of non-negative indices for {field_id}")
    if not numerator or not denominator:
        raise ValueError(f"numerator_indices and denominator_indices cannot be empty for {field_id}")
    group = pointer.get("instance_group")
    state_key = pointer.get("state_key", field_id)
    if not isinstance(state_key, str) or not state_key:
        raise ValueError(f"state_key must be a non-empty string for {field_id}")
    state = getattr(reader, "_linux_counter_state", None)
    if state is None:
        with _COUNTER_INIT_LOCK:
            state = getattr(reader, "_linux_counter_state", None)
            if state is None:
                state = {}
                reader._linux_counter_state = state
                reader._linux_counter_lock = threading.RLock()
    lock = reader._linux_counter_lock
    now = time.monotonic()
    output = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        match = record_re.fullmatch(parts[0])
        if match is None:
            continue
        try:
            counters = tuple(int(item, 10) for item in parts[1:])
        except ValueError:
            continue
        required = numerator + denominator + subtract
        if max(required, default=-1) >= len(counters):
            continue
        if group is None:
            instance = None
        else:
            try:
                instance = match.group(group)
            except (IndexError, KeyError) as exc:
                raise ValueError(f"invalid instance_group for {field_id}") from exc
        key = (str(root), str(path), state_key, parts[0])
        with lock:
            previous = state.get(key)
            state[key] = (counters, now)
        if previous is None:
            continue
        old = previous[0]
        if len(old) != len(counters) or any(counters[index] < old[index] for index in required):
            continue
        deltas = [max(0, current - prior) for current, prior in zip(counters, old)]
        total = sum(deltas[index] for index in denominator)
        if total <= 0:
            continue
        value = sum(deltas[index] for index in numerator) - sum(deltas[index] for index in subtract)
        value = max(0.0, value) * 100.0 / total
        if pointer.get("complement", False):
            value = 100.0 - value
        value = max(0.0, min(100.0, value))
        value = _transform(value, pointer, field_id)
        if value is not None:
            output[expand_field_id(field, str(instance) if instance is not None else None)] = Metric(
                value, field.get("unit", "%"), "procfs"
            )
    return output


def _directory_attribute(reader, root: Path, pointer: dict[str, Any], field_id: str):
    pattern = pointer.get("pattern")
    directories = _glob_paths(root, str(pattern), field_id)
    match_values = pointer.get("match", {})
    if not isinstance(match_values, dict):
        raise ValueError(f"match must be an object for {field_id}")
    attribute = pointer.get("attribute")
    if not isinstance(attribute, str) or not _SAFE_RELATIVE.fullmatch(attribute) or "/" in attribute:
        raise ValueError(f"invalid attribute for {field_id}")
    for directory in directories:
        if not directory.is_dir():
            continue
        matched = True
        for name, expected in match_values.items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
                raise ValueError(f"invalid match attribute for {field_id}")
            if reader.read_text(directory / name) != str(expected):
                matched = False
                break
        if not matched:
            continue
        raw = reader.read_text(directory / attribute)
        value_type = pointer.get("value_type", "text")
        value = _quantity(raw, pointer, field_id) if value_type == "quantity" else _number(raw, value_type, field_id)
        return _transform(value, pointer, field_id)
    return None


def _read_value(reader, root: Path, pointer: dict[str, Any], field_id: str):
    path = _path(root, pointer.get("path"), field_id)
    raw = reader.read_text(path)
    value = _number(raw, pointer.get("value_type", "text"), field_id)
    return _transform(value, pointer, field_id)


def _key_value(reader, root: Path, pointer: dict[str, Any], field_id: str):
    path = _path(root, pointer.get("path"), field_id)
    text = reader.read_text(path)
    if text is None:
        return None
    key = pointer.get("key")
    separator = pointer.get("separator", ":")
    if not isinstance(key, str) or not key or not isinstance(separator, str) or not separator:
        raise ValueError(f"key and separator are required for {field_id}")
    for line in text.splitlines():
        if separator in line:
            name, payload = line.split(separator, 1)
            if name.strip() != key:
                continue
            parts = payload.split()
        else:
            parts = line.split()
            if not parts or parts[0] != key:
                continue
            parts = parts[1:]
            payload = " ".join(parts)

        value_type = pointer.get("value_type", "integer")
        # Text-valued key/value records commonly contain multi-word values
        # (for example, the processor model in /proc/cpuinfo). Preserve the
        # complete payload unless the configuration explicitly selects a token.
        if value_type == "text" and "value_index" not in pointer and pointer.get("suffix_index") is None:
            value: Any = payload.strip()
        else:
            index = pointer.get("value_index", 0)
            if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= len(parts):
                return None
            value = _number(parts[index], value_type, field_id)
        if value is None:
            return None
        suffix_index = pointer.get("suffix_index")
        if suffix_index is not None:
            if isinstance(suffix_index, bool) or not isinstance(suffix_index, int) or suffix_index < 0 or suffix_index >= len(parts):
                return None
            suffix = parts[suffix_index]
            multipliers = pointer.get("suffix_multipliers", {})
            if not isinstance(multipliers, dict):
                raise ValueError(f"suffix_multipliers must be an object for {field_id}")
            multiplier = multipliers.get(suffix, 1)
            if isinstance(multiplier, bool) or not isinstance(multiplier, (int, float)):
                raise ValueError(f"invalid suffix multiplier for {field_id}")
            value *= multiplier
        return _transform(value, pointer, field_id)
    return None


def _glob_aggregate(reader, root: Path, pointer: dict[str, Any], field_id: str):
    """Aggregate configured numeric files without assigning device metric semantics."""
    pattern = pointer.get("pattern")
    if not _valid_glob_pattern(pattern):
        raise ValueError(f"invalid glob pattern for {field_id}")
    if "*" in field_id:
        raise ValueError(f"glob_aggregate requires a scalar field id: {field_id}")
    aggregate = pointer.get("aggregate")
    if aggregate not in ("mean", "min", "max"):
        raise ValueError(f"unsupported glob aggregate for {field_id}: {aggregate!r}")
    values = []
    value_type = pointer.get("value_type", "integer")
    for path in _glob_paths(root, str(pattern), field_id):
        if not path.is_file():
            continue
        value = _number(reader.read_text(path), value_type, field_id)
        if value is None or isinstance(value, str):
            continue
        value = _transform(value, pointer, field_id)
        if value is not None:
            values.append(value)
    if not values:
        return None
    if aggregate == "mean":
        return sum(values) / len(values)
    if aggregate == "min":
        return min(values)
    return max(values)


def _glob(reader, root: Path, field: dict[str, Any]) -> dict[str, Metric]:
    pointer = field["pointer"]
    pattern = pointer.get("pattern")
    if not _valid_glob_pattern(pattern):
        raise ValueError(f"invalid glob pattern for {field['id']}")
    if field["id"].count("*") != 1:
        raise ValueError(f"glob field must contain exactly one wildcard: {field['id']}")
    value_type = pointer.get("value_type", "integer")
    instance_from = pointer.get("instance_from", "name")
    instance_regex = pointer.get("instance_regex")
    instance_group = pointer.get("instance_group", 1)
    if instance_from not in ("name", "parent_name", "relative_path"):
        raise ValueError(f"invalid instance_from for {field['id']}")
    if instance_regex is not None and not isinstance(instance_regex, str):
        raise ValueError(f"invalid instance_regex for {field['id']}")
    paths = _glob_paths(root, pattern, field["id"])
    result: dict[str, Metric] = {}
    for path in paths:
        if not path.is_file():
            continue
        if instance_from == "name":
            instance_source = path.name
        elif instance_from == "parent_name":
            instance_source = path.parent.name
        else:
            instance_source = str(path.relative_to(root))
        if instance_regex:
            match = re.search(instance_regex, instance_source)
            if match is None:
                continue
            try:
                instance = match.group(instance_group)
            except (IndexError, KeyError):
                raise ValueError(f"invalid instance_group for {field['id']}")
        else:
            instance = instance_source
        instance = _INSTANCE_INVALID.sub("_", str(instance)).strip("_").lower()
        if not instance:
            continue
        raw = reader.read_text(path)
        value = _number(raw, value_type, field["id"])
        value = _transform(value, pointer, field["id"])
        result[expand_field_id(field, instance)] = Metric(value, field.get("unit", ""), f"{pointer['root']}fs")
    return result


def _key_value_difference(reader, root: Path, pointer: dict[str, Any], field_id: str):
    """Subtract two numeric key/value records from one procfs-style file."""
    path = _path(root, pointer.get("path"), field_id)
    text = reader.read_text(path)
    if text is None:
        return None
    left_key = pointer.get("left_key")
    right_key = pointer.get("right_key")
    if not isinstance(left_key, str) or not left_key or not isinstance(right_key, str) or not right_key:
        raise ValueError(f"left_key and right_key are required for {field_id}")
    separator = pointer.get("separator", ":")
    value_index = pointer.get("value_index", 0)
    suffix_index = pointer.get("suffix_index")
    multipliers = pointer.get("suffix_multipliers", {})
    if not isinstance(separator, str) or not separator or not isinstance(value_index, int) or isinstance(value_index, bool) or value_index < 0:
        raise ValueError(f"invalid key/value selection for {field_id}")
    if suffix_index is not None and (not isinstance(suffix_index, int) or isinstance(suffix_index, bool) or suffix_index < 0):
        raise ValueError(f"invalid suffix_index for {field_id}")
    if not isinstance(multipliers, dict):
        raise ValueError(f"suffix_multipliers must be an object for {field_id}")

    values = {}
    for line in text.splitlines():
        if separator in line:
            name, payload = line.split(separator, 1)
            name = name.strip()
            parts = payload.split()
        else:
            parts = line.split()
            if not parts:
                continue
            name, parts = parts[0], parts[1:]
        if name not in (left_key, right_key):
            continue
        if value_index >= len(parts):
            return None
        value = _number(parts[value_index], pointer.get("value_type", "integer"), field_id)
        if value is None or isinstance(value, str):
            return None
        if suffix_index is not None:
            if suffix_index >= len(parts):
                return None
            multiplier = multipliers.get(parts[suffix_index], 1)
            if isinstance(multiplier, bool) or not isinstance(multiplier, (int, float)):
                return None
            value *= multiplier
        values[name] = value
    if left_key not in values or right_key not in values:
        return None
    return _transform(values[left_key] - values[right_key], pointer, field_id)


def _named_records(reader, root: Path, field: dict[str, Any]):
    pointer = field["pointer"]
    path = _path(root, pointer.get("path"), field["id"])
    text = reader.read_text(path)
    if text is None:
        return None
    record_name = pointer.get("record")
    key = pointer.get("key")
    if not isinstance(record_name, str) or not isinstance(key, str):
        raise ValueError(f"record and key are required for {field['id']}")
    for line in text.splitlines():
        parts = line.split()
        if not parts or parts[0] != record_name:
            continue
        for token in parts[1:]:
            if "=" not in token:
                continue
            name, raw = token.split("=", 1)
            if name == key:
                value = _number(raw, pointer.get("value_type", "float"), field["id"])
                return _transform(value, pointer, field["id"])
    return None


@register_source("linux_device_files")
def read_linux_device_files(
    locator: dict[str, Any],
    settings: dict[str, Any],
    fields: tuple[dict[str, Any], ...],
) -> dict[str, Metric]:
    reader = device_file_access(locator, settings)
    result: dict[str, Metric] = {}
    for field in fields:
        pointer = field["pointer"]
        root = _root(settings, pointer.get("root"), field["id"])
        operation = pointer.get("operation", "read")
        if operation == "glob":
            result.update(_glob(reader, root, field))
            continue
        if operation == "glob_aggregate":
            value = _glob_aggregate(reader, root, pointer, field["id"])
        elif operation == "glob_count":
            paths = _glob_paths(root, pointer.get("pattern"), field["id"])
            entry_type = pointer.get("entry_type", "file")
            if entry_type not in ("file", "directory", "any"):
                raise ValueError(f"invalid entry_type for {field['id']}")
            selected = [path for path in paths if (entry_type == "any" or (entry_type == "file" and path.is_file()) or (entry_type == "directory" and path.is_dir()))]
            value = len(selected)
        elif operation == "unique_count":
            values = set()
            for path in _glob_paths(root, pointer.get("pattern"), field["id"]):
                raw = reader.read_text(path)
                if raw is not None:
                    values.add(raw)
            value = len(values)
        elif operation == "range_list_count":
            path = _path(root, pointer.get("path"), field["id"])
            value = _range_list_count(reader.read_text(path))
        elif operation == "directory_attribute":
            value = _directory_attribute(reader, root, pointer, field["id"])
        elif operation == "counter_ratio":
            result.update(_counter_ratio(reader, root, pointer, field))
            continue
        elif operation == "key_value":
            value = _key_value(reader, root, pointer, field["id"])
        elif operation == "named_record":
            value = _named_records(reader, root, field)
        elif operation == "key_value_difference":
            value = _key_value_difference(reader, root, pointer, field["id"])
        elif operation == "read":
            value = _read_value(reader, root, pointer, field["id"])
        else:
            raise ValueError(f"unsupported linux device file operation for {field['id']}: {operation!r}")
        result[field["id"]] = Metric(value, field.get("unit", ""), f"{pointer['root']}fs")
    return result
