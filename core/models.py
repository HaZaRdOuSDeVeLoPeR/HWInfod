from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any
from .metric_timing import capture_metric_duration


@dataclass(frozen=True)
class Metric:
    value: int | float | str | bool | dict[str, Any] | list[Any] | None
    unit: str = ""
    source: str = ""
    duration_ms: float | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        # Populated only while diagnostics are explicitly enabled.
        duration = capture_metric_duration()
        if duration is not None:
            accumulated = duration + (self.duration_ms or 0.0)
            object.__setattr__(self, "duration_ms", round(accumulated, 3))


@dataclass(frozen=True)
class SourceJobSpec:
    device: str
    source: str
    tier: str
    reader: str
    interval_ms: int
    timeout_ms: int
    execution: str
    priority: int
    locator: dict[str, Any]
    settings: dict[str, Any]
    fields: tuple[dict[str, Any], ...]

    @property
    def name(self) -> str:
        return f"{self.source}.{self.tier}"

    @property
    def job_id(self) -> str:
        return f"{self.device}.{self.name}"

    @property
    def metric_names(self) -> tuple[str, ...]:
        names: list[str] = []
        for field in self.fields:
            names.append(f"{self.device}.{field['id']}")
        return tuple(names)
