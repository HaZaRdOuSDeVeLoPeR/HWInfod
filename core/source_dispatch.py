from __future__ import annotations
import math
from fnmatch import fnmatchcase
from typing import Any
from .models import Metric, SourceJobSpec
from .source_registry import get_source_reader
from .metric_timing import begin_metric_timing, end_metric_timing


def collect_source(job: SourceJobSpec, runtime_settings: dict[str, Any]) -> dict[str, Metric]:
    reader = get_source_reader(job.reader)
    timing_enabled = runtime_settings.get("_diagnostics_enabled", False) is True
    if timing_enabled:
        begin_metric_timing()
    try:
        values = reader(job.locator, runtime_settings, job.fields)
    finally:
        if timing_enabled:
            end_metric_timing()
    if not isinstance(values, dict):
        raise TypeError(f"source reader {job.reader} must return a metric dictionary")
    result: dict[str, Metric] = {}
    command_results = runtime_settings.get("_command_results", {})
    attributed_commands: set[str] = set()

    def command_duration(command_id: str) -> float:
        if not isinstance(command_results, dict):
            return 0.0
        item = command_results.get(command_id)
        if not isinstance(item, dict):
            return 0.0
        per_instance = item.get("per_instance")
        if isinstance(per_instance, dict):
            return sum(
                float(entry.get("duration_ms", 0.0))
                for entry in per_instance.values()
                if isinstance(entry, dict)
                and isinstance(entry.get("duration_ms", 0.0), (int, float))
                and not isinstance(entry.get("duration_ms", 0.0), bool)
            )
        duration = item.get("duration_ms", 0.0)
        return float(duration) if isinstance(duration, (int, float)) and not isinstance(duration, bool) else 0.0

    def dynamic_instance(field_pattern: str, field_id: str) -> str | None:
        """Return the single wildcard capture for a configured dynamic field."""
        if field_pattern.count("*") != 1:
            return None
        prefix, suffix = field_pattern.split("*", 1)
        if not field_id.startswith(prefix) or not field_id.endswith(suffix):
            return None
        end = len(field_id) - len(suffix) if suffix else len(field_id)
        instance = field_id[len(prefix):end]
        return instance or None

    def configured_command_dependencies(
        dependency: dict[str, Any], field_id: str, field: dict[str, Any]
    ) -> list[str]:
        command_ids = dependency.get("commands")
        if isinstance(command_ids, list):
            return [item for item in command_ids if isinstance(item, str)]

        reference = dependency.get("command_ref")
        if not isinstance(reference, dict):
            return []
        instance = dynamic_instance(field["id"], field_id)
        if instance is None:
            return []
        collection = runtime_settings.get(str(reference.get("collection")))
        if not isinstance(collection, list):
            return []
        match = reference.get("match", {})
        if not isinstance(match, dict):
            return []
        for entry in collection:
            if not isinstance(entry, dict):
                continue
            if all(
                entry.get(key) == (instance if expected == "{instance}" else expected)
                for key, expected in match.items()
            ):
                command_id = entry.get(reference.get("command_field"))
                return [command_id] if isinstance(command_id, str) else []
        return []

    for field_id, metric in values.items():
        if not isinstance(metric, Metric):
            raise TypeError(f"source reader {job.reader} returned invalid metric for {field_id}")
        matches = [field for field in job.fields if fnmatchcase(field_id, field["id"])]
        if not matches:
            raise ValueError(f"source reader {job.reader} returned unconfigured field: {field_id}")
        field = matches[0]
        value = metric.value
        datatype = field["datatype"]
        if value is not None:
            valid = {
                "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
                "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
                "text": lambda x: isinstance(x, str),
                "boolean": lambda x: isinstance(x, bool),
                "json": lambda x: isinstance(x, (dict, list)),
            }[datatype](value)
            if not valid:
                raise TypeError(f"field {field_id} returned value incompatible with datatype {datatype}")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"field {field_id} returned a non-finite number")
        unit = field.get("unit", "")
        duration = metric.duration_ms
        if timing_enabled:
            pointer = field.get("pointer", {})
            dependencies = list(pointer.get("commands", [])) if isinstance(pointer.get("commands", []), list) else []
            configured_dependencies = runtime_settings.get("command_dependencies", [])
            if isinstance(configured_dependencies, list):
                for dependency in configured_dependencies:
                    if not isinstance(dependency, dict):
                        continue
                    selector = dependency.get("match")
                    if (isinstance(selector, dict) and selector
                            and all(pointer.get(key) == expected for key, expected in selector.items())):
                        dependencies.extend(
                            configured_command_dependencies(dependency, field_id, field)
                        )
            extra = 0.0
            for command_id in dependencies:
                if isinstance(command_id, str) and command_id not in attributed_commands:
                    extra += command_duration(command_id)
                    attributed_commands.add(command_id)
            if extra:
                duration = round((duration or 0.0) + extra, 3)
        result[f"{job.device}.{field_id}"] = Metric(
            value, unit, metric.source or job.source, duration
        )
    return result
