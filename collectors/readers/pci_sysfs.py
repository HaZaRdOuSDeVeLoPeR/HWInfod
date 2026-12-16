from __future__ import annotations
from typing import Any
from core.models import Metric
from core.source_registry import register_source
from collectors.gpu import PCI_BDF_RE
from ._shared import gpu_access
from .nvml_api import _NVML


@register_source("pci_sysfs")
def read_pci_sysfs(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = gpu_access(locator, settings)
    bus_id = collector.pci_bus_id
    if bus_id is None:
        selected = _NVML.device(collector.gpu_index, None)
        bus_id = selected[1].get("pci_bus_id") if selected is not None else None
    endpoint = collector._pci_device(bus_id)
    bridge = None
    if endpoint is not None:
        try:
            resolved = endpoint.resolve(strict=True)
            bridge = next((parent for parent in resolved.parents if PCI_BDF_RE.fullmatch(parent.name)), None)
        except OSError:
            bridge = None
    result: dict[str, Metric] = {}
    for field in fields:
        pointer = field["pointer"]
        scope = pointer.get("scope")
        path = pointer.get("path")
        if scope not in ("endpoint", "upstream_bridge"):
            raise ValueError(f"unsupported PCI sysfs scope: {scope!r}")
        allowed_paths = {
            "$bus_id", "$driver", "vendor", "device", "subsystem_vendor",
            "subsystem_device", "class", "revision", "max_link_speed",
            "max_link_width", "numa_node",
        }
        if path not in allowed_paths:
            raise ValueError(f"unsupported PCI sysfs attribute: {path!r}")
        device = endpoint if scope == "endpoint" else bridge
        value = None
        if path == "$bus_id":
            value = bus_id if scope == "endpoint" else bridge.name if bridge is not None else None
        elif device is not None and path == "$driver":
            try:
                value = (device / "driver").resolve(strict=True).name
            except OSError:
                value = None
        elif device is not None and isinstance(path, str):
            raw = collector.read_text(device / path)
            if raw is not None:
                if field["datatype"] == "integer":
                    try:
                        value = int(raw)
                    except ValueError:
                        value = None
                else:
                    value = raw
        result[field["id"]] = Metric(value, "", "pci_sysfs")
    return result
