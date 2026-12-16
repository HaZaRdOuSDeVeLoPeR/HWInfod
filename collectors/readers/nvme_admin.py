from __future__ import annotations
import ctypes
import fcntl
import os
import struct
from pathlib import Path
from typing import Any, Callable
from core.models import Metric
from core.source_registry import register_source
from ._shared import disk_access, expand_field_id


def _build_admin_command(data_address: int, request: dict[str, Any]) -> bytearray:
    """Build an NVMe admin command from its declarative request description."""
    command_size = request["command_size"]
    data_length = request["data_length"]
    if command_size < 72 or data_length <= 0 or data_length % 4:
        raise ValueError("invalid NVMe admin command/data buffer dimensions")
    command = bytearray(command_size)
    struct.pack_into(
        "<BBHIIIQQII", command, 0,
        request["opcode"], request.get("flags", 0), request.get("reserved", 0),
        request["namespace_id"], request.get("cdw2", 0), request.get("cdw3", 0),
        request.get("metadata_pointer", 0), data_address,
        request.get("metadata_length", 0), data_length,
    )
    numd = data_length // 4 - 1
    cdw10 = (numd << 16) | request["log_page_id"]
    struct.pack_into("<I", command, request["cdw10_offset"], cdw10)
    return command


def _read_controller_log(
    controller: str, device_root: Path, request: dict[str, Any],
    ioctl_fn: Callable[..., Any] = fcntl.ioctl,
) -> bytes:
    data_length = request["data_length"]
    data = bytearray(data_length)
    data_buffer = (ctypes.c_ubyte * data_length).from_buffer(data)
    command = _build_admin_command(ctypes.addressof(data_buffer), request)
    fd = os.open(device_root / controller, os.O_RDONLY | os.O_CLOEXEC)
    try:
        ioctl_fn(fd, request["ioctl_request"], command, True)
    finally:
        os.close(fd)
    result = struct.unpack_from("<I", command, request["result_offset"])[0]
    if result != 0:
        raise OSError(f"NVMe admin command returned result 0x{result:08x}")
    return bytes(data)


def _decode_field(data: bytes, pointer: dict[str, Any], request: dict[str, Any]) -> int | float | None:
    if len(data) < request["data_length"]:
        raise ValueError(f"NVMe log is truncated: expected {request['data_length']} bytes, got {len(data)}")
    offset = pointer["offset"]
    encoding = pointer["encoding"]
    widths = request["encodings"]
    if encoding not in widths:
        raise ValueError(f"unsupported NVMe field encoding: {encoding!r}")
    width = widths[encoding]
    if offset < 0 or offset + width > len(data):
        raise ValueError("NVMe field pointer is outside the log page")
    value = int.from_bytes(data[offset:offset + width], request.get("byte_order", "little"))
    transform = pointer.get("transform", "identity")
    if transform == "identity":
        return value
    transforms = request.get("transforms", {})
    spec = transforms.get(transform)
    if spec is None:
        raise ValueError(f"unsupported NVMe field transform: {transform!r}")
    if value == spec.get("null_value"):
        return None
    if spec["type"] == "kelvin_to_celsius":
        temperature = value - spec.get("offset", 273.15)
        lower, upper = spec.get("valid_range", [-273.15, 300])
        return round(temperature, spec.get("precision", 2)) if lower <= temperature <= upper else None
    if spec["type"] == "nvme_data_units":
        total_bytes = value * spec["bytes_per_unit"]
        divisor = spec.get("divisor", 1)
        converted = total_bytes / divisor
        if spec.get("precision") is not None:
            return round(converted, spec["precision"])
        return int(converted) if converted.is_integer() else converted
    raise ValueError(f"unsupported NVMe transform type: {spec['type']!r}")


@register_source("nvme_admin")
def read_nvme_admin(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = disk_access(locator, settings)
    device_root = Path(settings.get("dev_root", "/dev"))
    request = settings.get("request")
    if not isinstance(request, dict):
        raise ValueError("nvme_admin source requires a request description in config")
    result: dict[str, Metric] = {}
    for controller in collector.controllers():
        try:
            data = _read_controller_log(controller.name, device_root, request)
        except OSError:
            data = None
        for field in fields:
            value = _decode_field(data, field["pointer"], request) if data is not None else None
            result[expand_field_id(field, controller.name)] = Metric(value, "", "nvme-ioctl")
    return result
