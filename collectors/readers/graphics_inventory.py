"""Configuration-driven graphics API and video capability acquisition."""
from __future__ import annotations

import time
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
    probe_durations: dict[str, float] = {}
    total_started = time.perf_counter()
    command_results = settings.get("_command_results", {})
    if not isinstance(command_results, dict):
        command_results = {}
    command_durations: dict[str, float] = {}
    for command_id, command_result in command_results.items():
        if not isinstance(command_result, dict):
            continue
        try:
            duration = float(command_result.get("duration_ms", 0.0))
        except (TypeError, ValueError):
            continue
        if duration >= 0:
            command_durations[command_id] = duration
    probe_settings = settings
    if any(field["pointer"].get("operation") == "probe" and field["pointer"].get("probe") == "opengl" for field in fields):
        # Preserve the original timing boundary: resolve the selected GPU BDF
        # before per-probe timers, but include it in total collection duration.
        probe_settings = dict(settings)
        probe_settings["_resolved_gpu_pci"] = resolve_graphics_target(settings)

    # Acquire configured probes first so the optional timing field can describe
    # the complete selected inventory, independent of its position in config.
    for field in fields:
        pointer = field["pointer"]
        if pointer.get("operation") != "probe":
            continue
        probe = pointer.get("probe")
        timing_key = pointer.get("timing_key", probe)
        if not isinstance(probe, str) or not probe:
            raise ValueError(f"graphics field {field['id']} requires a probe operation")
        if probe not in probe_cache:
            started = time.perf_counter()
            probe_cache[probe] = collect_graphics_probe(probe, probe_settings)
            duration = (time.perf_counter() - started) * 1000.0
            command_ids = pointer.get("timing_commands", [])
            if not isinstance(command_ids, list) or any(not isinstance(item, str) for item in command_ids):
                raise ValueError(f"graphics field {field['id']} has invalid timing_commands")
            duration += sum(command_durations.get(command_id, 0.0) for command_id in set(command_ids))
            probe_durations[timing_key] = round(duration, 3)
        value = probe_cache[probe]
        selection = pointer.get("select")
        if selection is not None:
            if not isinstance(value, dict) or selection not in value:
                raise ValueError(f"graphics probe {probe!r} has no configured result {selection!r}")
            value = value[selection]
        result[field["id"]] = Metric(value, field.get("unit", ""), pointer.get("source", "graphics"))

    # Command execution occurs in the scheduler before this reader is invoked.
    # Add those measured durations back so timings describe acquisition, not
    # merely parsing of already-captured command output.
    total_ms = round(
        (time.perf_counter() - total_started) * 1000.0 + sum(command_durations.values()), 3
    )
    for field in fields:
        pointer = field["pointer"]
        if pointer.get("operation") == "timings":
            suffix = pointer.get("duration_suffix", "_ms")
            timings = {f"{name}{suffix}": duration for name, duration in probe_durations.items()}
            timings[pointer.get("total_key", "total_ms")] = total_ms
            result[field["id"]] = Metric(timings, field.get("unit", ""), pointer.get("source", "collector"))
        elif pointer.get("operation") != "probe":
            raise ValueError(f"unsupported graphics field operation for {field['id']}")
    return result
