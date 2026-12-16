from __future__ import annotations
import re
from typing import Any
from core.models import Metric
from core.source_registry import register_source
from ._shared import disk_access, expand_field_id


@register_source("nvme_hwmon_sysfs")
def read_nvme_hwmon_sysfs(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = disk_access(locator, settings)
    result: dict[str, Metric] = {}
    for controller in collector.controllers():
        for field in fields:
            pointer = field["pointer"]
            chip_name = pointer["chip_name"]
            input_file = pointer["input"]
            scale = pointer.get("scale", 1)
            if not isinstance(chip_name, str) or not re.fullmatch(r"temp[0-9]+_input", input_file):
                raise ValueError(f"invalid NVMe hwmon selector for {field['id']}")
            if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale <= 0:
                raise ValueError(f"invalid NVMe hwmon scale for {field['id']}")
            value: Any = None
            for chip in collector.discover_hwmon_chips(controller):
                if collector.read_text(chip / "name") != chip_name:
                    continue
                label_file = input_file.removesuffix("_input") + "_label"
                label = collector.read_text(chip / label_file)
                if label is None:
                    index = "".join(character for character in input_file if character.isdigit())
                    label = f"Sensor {index}" if index else "Temperature"
                if label != pointer["label"]:
                    continue
                raw = collector.read_text(chip / input_file)
                try:
                    value = float(raw) * scale if raw is not None else None
                except (TypeError, ValueError):
                    value = None
                if value is not None and not -20 <= value <= 150:
                    value = None
                break
            result[expand_field_id(field, controller.name)] = Metric(value, "", "hwmon")
    return result
