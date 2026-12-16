from __future__ import annotations

import math
import struct
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source


def _read_u32(path: Path) -> int:
    raw = path.read_bytes()
    if len(raw) < 4:
        raise OSError(f"{path} returned {len(raw)} bytes; expected at least 4")
    return struct.unpack_from("<I", raw)[0]


def _read_size(path: Path) -> int:
    raw = path.read_bytes()
    if len(raw) not in (4, 8):
        raise OSError(f"{path} returned {len(raw)} bytes; expected 4 or 8")
    return int.from_bytes(raw, "little")


def _decode_entry(table: bytes, pointer: dict[str, Any]) -> int | float | None:
    index = pointer.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise ValueError("Ryzen SMU PM-table fields require a non-negative integer index")
    encoding = pointer.get("encoding", "float32_le")
    widths = {"float32_le": 4, "uint32_le": 4}
    if encoding not in widths:
        raise ValueError(f"unsupported PM-table encoding: {encoding!r}")
    offset = index * widths[encoding]
    if offset + widths[encoding] > len(table):
        raise ValueError(f"PM-table index {index} is outside the {len(table)}-byte table")
    if encoding == "float32_le":
        value: int | float = struct.unpack_from("<f", table, offset)[0]
        if not math.isfinite(value):
            return None
    else:
        value = struct.unpack_from("<I", table, offset)[0]

    value = value * pointer.get("scale", 1) + pointer.get("offset", 0)
    valid_range = pointer.get("valid_range")
    if valid_range is not None and not valid_range[0] <= value <= valid_range[1]:
        return None
    precision = pointer.get("precision")
    if precision is not None:
        value = round(value, precision)
    return value


@register_source("ryzen_smu_pm_table")
def read_ryzen_smu_pm_table(
    locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]
) -> dict[str, Metric]:
    """Read a version-validated Ryzen SMU PM table and decode configured entries.

    The reader contains only the binary transport and generic entry decoding.
    Metric identity, table indices, units, scaling, and validation ranges live
    in the device configuration.
    """
    root = Path(settings.get("driver_root", "/sys/kernel/ryzen_smu_drv"))
    version_name = settings.get("version_file", "pm_table_version")
    size_name = settings.get("size_file", "pm_table_size")
    table_name = settings.get("table_file", "pm_table")
    expected_version = settings.get("expected_version")
    expected_size = settings.get("expected_size")
    if not isinstance(expected_version, int) or isinstance(expected_version, bool):
        raise ValueError("ryzen_smu_pm_table requires integer expected_version")
    if not isinstance(expected_size, int) or isinstance(expected_size, bool) or expected_size <= 0:
        raise ValueError("ryzen_smu_pm_table requires positive integer expected_size")

    version = _read_u32(root / version_name)
    advertised_size = _read_size(root / size_name)
    if version != expected_version:
        raise RuntimeError(
            f"unsupported Ryzen SMU PM-table version 0x{version:08X}; "
            f"expected 0x{expected_version:08X}"
        )
    if advertised_size != expected_size:
        raise RuntimeError(
            f"unexpected Ryzen SMU PM-table size 0x{advertised_size:X}; "
            f"expected 0x{expected_size:X}"
        )

    table = (root / table_name).read_bytes()
    if len(table) != advertised_size:
        raise RuntimeError(
            f"Ryzen SMU PM table returned {len(table)} bytes; driver advertises {advertised_size}"
        )
    if len(table) % 4:
        raise RuntimeError("Ryzen SMU PM-table size is not divisible by four")

    result: dict[str, Metric] = {}
    for field in fields:
        pointer = field["pointer"]
        instance_indices = pointer.get("instance_indices")
        if instance_indices is not None:
            metric_pattern = field["id"]
            if not isinstance(metric_pattern, str) or metric_pattern.count("*") != 1:
                raise ValueError("PM-table instance mappings require exactly one '*' in the metric id")
            if not isinstance(instance_indices, dict) or not instance_indices:
                raise ValueError("PM-table instance_indices must be a non-empty object")
            if "index" in pointer or "member" in pointer:
                raise ValueError("PM-table instance mappings cannot be combined with index or member")
            indices = list(instance_indices.values())
            if any(
                not isinstance(index, int) or isinstance(index, bool) or index < 0
                for index in indices
            ):
                raise ValueError("PM-table instance indices must be non-negative integers")
            if len(set(indices)) != len(indices):
                raise ValueError("PM-table instance indices must be unique")
            for instance, index in instance_indices.items():
                if not isinstance(instance, str) or not instance or "*" in instance or "." in instance:
                    raise ValueError("PM-table instance names must be non-empty path components")
                expanded_id = metric_pattern.replace("*", instance)
                expanded_pointer = {key: value for key, value in pointer.items() if key != "instance_indices"}
                expanded_pointer["index"] = index
                value = _decode_entry(table, expanded_pointer)
                if expanded_id in result:
                    raise ValueError(f"duplicate expanded PM-table metric id: {expanded_id}")
                result[expanded_id] = Metric(value, "", "ryzen-smu-pm-table")
            continue

        if pointer.get("member") == "version":
            value: int | float | None = version
        elif pointer.get("member") == "size":
            value = advertised_size
        else:
            value = _decode_entry(table, pointer)
        result[field["id"]] = Metric(value, "", "ryzen-smu-pm-table")
    return result
