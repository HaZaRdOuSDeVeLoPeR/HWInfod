"""Configuration-driven reads from Linux hwmon sysfs devices.

The reader has no knowledge of NCT, k10temp, SPD5118, Wi-Fi, Ethernet, or
chipset semantics. Device names, attributes, labels, conversions, and dynamic
field expansion are entirely supplied by device configuration.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source
from ._shared import expand_field_id, system_access

_ATTRIBUTE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_INSTANCE_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def _slug(value: str) -> str:
    return _INSTANCE_RE.sub("_", value.strip()).strip("_").lower() or "unknown"


def _chip_records(reader, hwmon_root: Path) -> list[tuple[Path, str, Path]]:
    records: list[tuple[Path, str, Path]] = []
    for chip in reader.discover_hwmon_paths(hwmon_root):
        name = reader.read_text(chip / "name")
        if not name:
            continue
        device_link = chip / "device"
        try:
            device = device_link.resolve(strict=True) if device_link.exists() else chip.resolve()
        except OSError:
            device = chip
        records.append((chip, name.strip(), device))
    return records


def _select_chips(records, pointer: dict[str, Any]):
    names = pointer.get("chip_names")
    if not isinstance(names, list) or not names or any(not isinstance(x, str) or not x for x in names):
        raise ValueError("hwmon pointer.chip_names must be a non-empty array of names")
    device_names = pointer.get("device_names")
    if device_names is not None and (
        not isinstance(device_names, list) or any(not isinstance(x, str) for x in device_names)
    ):
        raise ValueError("hwmon pointer.device_names must be an array of strings")
    selected = []
    for chip, name, device in records:
        if name not in names:
            continue
        if device_names is not None and device.name not in device_names:
            continue
        selected.append((chip, name, device))
    return selected


def _read_numeric(reader, chip: Path, attribute: str, pointer: dict[str, Any], field_id: str) -> float | None:
    if not isinstance(attribute, str) or not _ATTRIBUTE_RE.fullmatch(attribute):
        raise ValueError(f"invalid hwmon attribute for {field_id}: {attribute!r}")
    raw = reader.read_text(chip / attribute)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    scale = pointer.get("scale", 1.0)
    offset = pointer.get("offset", 0.0)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale):
        raise ValueError(f"invalid hwmon scale for {field_id}")
    if isinstance(offset, bool) or not isinstance(offset, (int, float)) or not math.isfinite(offset):
        raise ValueError(f"invalid hwmon offset for {field_id}")
    value = value * scale + offset
    minimum = pointer.get("minimum")
    maximum = pointer.get("maximum")
    if minimum is not None and value < minimum:
        return None
    if maximum is not None and value > maximum:
        return None
    decimals = pointer.get("round")
    if decimals is not None:
        if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 12:
            raise ValueError(f"invalid hwmon round precision for {field_id}")
        value = round(value, decimals)
    return value if math.isfinite(value) else None


@register_source("hwmon_sysfs")
def read_hwmon_sysfs(
    locator: dict[str, Any],
    settings: dict[str, Any],
    fields: tuple[dict[str, Any], ...],
) -> dict[str, Metric]:
    reader = system_access(locator, settings)
    sys_root = Path(settings.get("sys_root", "/sys"))
    hwmon_root = Path(settings.get("hwmon_root", sys_root / "class/hwmon"))
    records = _chip_records(reader, hwmon_root)
    result: dict[str, Metric] = {}

    for field in fields:
        pointer = field["pointer"]
        operation = pointer.get("operation", "attribute")
        if operation == "attribute":
            selected = _select_chips(records, pointer)
            attribute = pointer.get("attribute")
            expected_label = pointer.get("expected_label")
            value = None
            source = "hwmon"
            for chip, chip_name, device in selected:
                if expected_label is not None:
                    if not isinstance(expected_label, str):
                        raise ValueError(f"invalid expected_label for {field['id']}")
                    label_attribute = pointer.get("label_attribute")
                    if label_attribute is None:
                        match = re.fullmatch(r"(in|temp|fan|power|curr)([0-9]+)_input", str(attribute))
                        label_attribute = f"{match.group(1)}{match.group(2)}_label" if match else None
                    if not label_attribute or reader.read_text(chip / label_attribute) != expected_label:
                        continue
                source = f"hwmon:{chip_name}:{device.name}:{attribute}"
                value = _read_numeric(reader, chip, attribute, pointer, field["id"])
                if value is not None:
                    break
            result[field["id"]] = Metric(value, field.get("unit", ""), source)
            continue

        if operation == "discover_attributes":
            pattern = pointer.get("attribute_glob")
            if not isinstance(pattern, str) or not pattern or "/" in pattern:
                raise ValueError(f"invalid attribute_glob for {field['id']}")
            if field["id"].count("*") != 1:
                raise ValueError(f"dynamic hwmon field must contain exactly one '*': {field['id']}")
            expected_labels = pointer.get("expected_labels")
            excluded_labels = pointer.get("excluded_labels", [])
            if expected_labels is not None and not isinstance(expected_labels, list):
                raise ValueError(f"expected_labels must be an array for {field['id']}")
            if not isinstance(excluded_labels, list):
                raise ValueError(f"excluded_labels must be an array for {field['id']}")
            for chip, chip_name, device in _select_chips(records, pointer):
                try:
                    attributes = sorted(chip.glob(pattern), key=lambda path: path.name)
                except OSError:
                    continue
                for attribute_path in attributes:
                    attribute = attribute_path.name
                    if not _ATTRIBUTE_RE.fullmatch(attribute):
                        continue
                    stem = attribute.removesuffix("_input")
                    label = reader.read_text(chip / f"{stem}_label")
                    if expected_labels is not None and label not in expected_labels:
                        continue
                    if label in excluded_labels:
                        continue
                    value = _read_numeric(reader, chip, attribute, pointer, field["id"])
                    if value is None:
                        continue
                    instance_template = pointer.get("instance", "{chip}_{device}_{attribute}")
                    if not isinstance(instance_template, str):
                        raise ValueError(f"invalid instance template for {field['id']}")
                    instance = instance_template.format(
                        chip=_slug(chip_name), device=_slug(device.name),
                        attribute=_slug(stem), label=_slug(label or stem),
                    )
                    expanded = expand_field_id(field, instance)
                    result[expanded] = Metric(value, field.get("unit", ""), f"hwmon:{chip_name}:{attribute}")
            continue

        raise ValueError(f"unsupported hwmon operation for {field['id']}: {operation!r}")

    return result
