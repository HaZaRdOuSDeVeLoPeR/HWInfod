from __future__ import annotations
from typing import Any
from core.models import Metric
from core.source_registry import register_source
from ._shared import gpu_access
from .nvml_api import _NVML


@register_source("gpu_hwmon_sysfs")
def read_gpu_hwmon_sysfs(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = gpu_access(locator, settings)
    bus_id = collector.pci_bus_id
    if bus_id is None:
        selected = _NVML.device(collector.gpu_index, None)
        bus_id = selected[1].get("pci_bus_id") if selected is not None else None
    inventory = collector.hwmon_readings(bus_id)
    result: dict[str, Metric] = {}
    for field in fields:
        pointer = field["pointer"]
        if pointer.get("query") != "inventory":
            raise ValueError(f"unsupported GPU hwmon query for {field['id']}")
        transform = pointer.get("transform", "identity")
        if transform == "identity":
            value: Any = inventory
        elif transform == "count":
            value = len(inventory)
        elif transform == "available":
            value = bool(inventory)
        else:
            raise ValueError(f"unsupported GPU hwmon transform: {transform!r}")
        result[field["id"]] = Metric(value, "", "hwmon")
    return result
