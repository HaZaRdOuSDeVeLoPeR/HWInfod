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
        result[f"{job.device}.{field_id}"] = Metric(
            value, unit, metric.source or job.source, metric.duration_ms
        )
    return result
