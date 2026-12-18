"""Configuration-driven graphics API and video capability acquisition."""
from __future__ import annotations

from typing import Any

from core.models import Metric
from core.source_registry import register_source
from collectors.graphics import collect_graphics_probe, resolve_graphics_target


@register_source("graphics_inventory")
def read_graphics_inventory(
    locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]
) -> dict[str, Metric]:
    """Execute only configured probes and publish them under configured IDs."""
    result: dict[str, Metric] = {}
    probe_cache: dict[str, Any] = {}
    probe_settings = settings
    if any(field["pointer"].get("operation") == "probe" and field["pointer"].get("probe") == "opengl" for field in fields):
        probe_settings = dict(settings)
        probe_settings["_resolved_gpu_pci"] = resolve_graphics_target(settings)

    # Acquire each configured probe once, even when multiple fields select from it.
    for field in fields:
        pointer = field["pointer"]
        if pointer.get("operation") != "probe":
            continue
        probe = pointer.get("probe")
        if not isinstance(probe, str) or not probe:
            raise ValueError(f"graphics field {field['id']} requires a probe operation")
        if probe not in probe_cache:
            probe_cache[probe] = collect_graphics_probe(probe, probe_settings)
        value = probe_cache[probe]
        selection = pointer.get("select")
        if selection is not None:
            if not isinstance(value, dict) or selection not in value:
                raise ValueError(f"graphics probe {probe!r} has no configured result {selection!r}")
            value = value[selection]
        result[field["id"]] = Metric(value, field.get("unit", ""), pointer.get("source", "graphics"))

    for field in fields:
        if field["pointer"].get("operation") != "probe":
            raise ValueError(f"unsupported graphics field operation for {field['id']}")
    return result
