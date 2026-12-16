from __future__ import annotations
from typing import Any
import json
from core.models import Metric
from core.source_registry import register_source
from ._shared import gpu_access
from .nvml_api import _NVML, pynvml


def _constant(name: str) -> Any:
    return getattr(pynvml, name, None) if pynvml is not None else None


def _execute(operation: dict[str, Any], handle: Any, info: dict[str, Any]) -> Any:
    """Execute one configured NVML operation; operation mechanics live here."""
    kind = operation["kind"]
    if kind == "cached":
        return info.get(operation["member"])
    if kind == "system_call":
        return _NVML.call(operation["function"])
    if kind == "device_call":
        args = []
        for argument in operation.get("args", []):
            if isinstance(argument, dict) and "constant" in argument:
                args.append(_constant(argument["constant"]))
            else:
                args.append(argument)
        return _NVML.query(handle, operation["function"], *args) if handle is not None else None
    if kind == "architecture":
        return _NVML.architecture_name(handle, operation["function"]) if handle is not None else None
    if kind == "memory_info":
        memory = _NVML.memory_info(handle, operation["native_function"], operation["fallback_function"]) if handle is not None else None
        return memory.get(operation["member"]) if memory else None
    if kind == "power_limit_constraints":
        limits = _NVML.power_limit_constraints(handle, operation["function"]) if handle is not None else None
        index = operation["index"]
        return limits[index] if limits else None
    if kind == "fan_speed_rpm":
        return _NVML.fan_speed_rpm(handle, operation["function"], operation.get("fan", 0)) if handle is not None else None
    if kind == "pcie_throughput":
        constant = _constant(operation["constant"])
        return _NVML.query(handle, operation["function"], constant) if handle is not None and constant is not None else None
    if kind == "encoder_decoder_utilization":
        return _NVML.encoder_decoder_utilization(handle, operation["engine"], operation["function"], operation["native_function"]) if handle is not None else None
    if kind == "throttle_reasons":
        return _NVML.throttle_reasons(handle, operation["function"], operation["reasons"]) if handle is not None else None
    if kind == "utilization":
        rates = _NVML.query(handle, operation["function"]) if handle is not None else None
        return getattr(rates, operation["member"], None) if rates is not None else None
    raise ValueError(f"unsupported configured NVML operation kind: {kind!r}")


@register_source("nvml")
def read_nvml(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = gpu_access(locator, settings)
    needs_device = any(field["pointer"].get("operation", {}).get("kind") != "system_call" for field in fields)
    selected = _NVML.device(collector.gpu_index, collector.pci_bus_id) if needs_device else None
    handle, info = selected if selected is not None else (None, {})
    result: dict[str, Metric] = {}
    operation_cache: dict[str, Any] = {}
    for field in fields:
        pointer = field["pointer"]
        operation = pointer.get("operation")
        if not isinstance(operation, dict):
            raise ValueError(f"NVML field {field['id']} requires a configured operation")
        cache_key = json.dumps(operation, sort_keys=True, separators=(",", ":"))
        if cache_key not in operation_cache:
            operation_cache[cache_key] = _execute(operation, handle, info)
        value = operation_cache[cache_key]
        scale = pointer.get("scale", 1)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)):
            raise ValueError(f"invalid NVML scale for {field['id']}")
        if value is not None and scale != 1:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"configured NVML operation for {field['id']} is not numeric and cannot be scaled")
            value = value * scale
        result[field["id"]] = Metric(value, "", "nvml")
    return result
