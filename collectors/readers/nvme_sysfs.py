from __future__ import annotations
from typing import Any
from core.models import Metric
from core.source_registry import register_source
from ._shared import disk_access, expand_field_id


@register_source("nvme_sysfs")
def read_nvme_sysfs(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = disk_access(locator, settings)
    result: dict[str, Metric] = {}
    for controller in collector.controllers():
        for field in fields:
            path = field["pointer"]["path"]
            if path == "@present":
                value: Any = True
            else:
                if path not in {"model", "serial", "firmware_rev", "state", "transport", "address"}:
                    raise ValueError(f"unsupported NVMe controller sysfs path: {path!r}")
                value = collector.read_text(controller / path)
            result[expand_field_id(field, controller.name)] = Metric(value, "", "sysfs")
    return result
