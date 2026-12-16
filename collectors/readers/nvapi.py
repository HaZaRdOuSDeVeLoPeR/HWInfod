from __future__ import annotations
from typing import Any
from core.models import Metric
from core.source_registry import register_source
from ._shared import gpu_access
from .nvapi_api import _NVAPI


@register_source("nvapi")
def read_nvapi(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = gpu_access(locator, settings)
    paths = {tuple(field["pointer"]["path"].split(".")) for field in fields}
    configured_request = settings.get("request")
    if not isinstance(configured_request, dict):
        raise ValueError("nvapi source requires a request description in config")
    request = dict(configured_request)
    needs_thermal = any(path[0] == "thermal" or (path[0] == "availability" and path[1:2] in {("thermal",), ("thermal_sensors",), ("memory_sensors",), ("memory_temperature",)}) for path in paths)
    needs_voltage = any(path[0] == "voltage" or (path[0] == "availability" and path[1:2] == ("voltage",)) for path in paths)
    if not needs_thermal:
        request["thermal"] = None
    if not needs_voltage:
        request["voltage"] = None
    readings = _NVAPI.read(collector.nvapi_index, request)
    values: dict[tuple[str, ...], Any] = {}
    for path in paths:
        value: Any = readings
        for part in path:
            if isinstance(value, dict):
                value = value.get(part)
            elif isinstance(value, (list, tuple)) and part.isdigit():
                index = int(part)
                value = value[index] if index < len(value) else None
            else:
                value = None
                break
        values[path] = value
    result: dict[str, Metric] = {}
    for field in fields:
        pointer = field["pointer"]
        path = tuple(pointer["path"].split("."))
        value = values.get(path)
        if "index" in pointer:
            index = pointer["index"]
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ValueError(f"invalid NVAPI array index for {field['id']}")
            value = value[index] if isinstance(value, (list, tuple)) and index < len(value) else None
        transform = pointer.get("transform")
        if transform == "max_non_null":
            candidates = value if isinstance(value, (list, tuple)) else []
            value = max((item for item in candidates if item is not None), default=None)
        elif transform is not None:
            raise ValueError(f"unsupported NVAPI reader transform: {transform!r}")
        result[field["id"]] = Metric(value, "", "nvapi")
    return result
