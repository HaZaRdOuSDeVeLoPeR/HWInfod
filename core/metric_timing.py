from __future__ import annotations

import threading
import time

_state = threading.local()

def begin_metric_timing() -> None:
    _state.enabled = True
    _state.previous = time.perf_counter_ns()

def end_metric_timing() -> None:
    _state.enabled = False
    _state.previous = None

def capture_metric_duration() -> float | None:
    if not getattr(_state, "enabled", False):
        return None
    now = time.perf_counter_ns()
    previous = getattr(_state, "previous", now)
    _state.previous = now
    return round((now - previous) / 1_000_000.0, 3)
