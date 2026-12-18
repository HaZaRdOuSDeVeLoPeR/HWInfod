from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable


class DiagnosticsManager:
    """Optional per-metric collection diagnostics, stored separately from caches."""

    def __init__(self, directory: Path):
        self.path = directory / "diagnostics.json"
        self._lock = threading.Lock()
        self._document: dict[str, Any] = {"schema_version": 2, "updated_at": None, "metrics": {}}

    def _update(self, metric: str, status: str, duration_ms: float | None, error: str | None) -> None:
        record = self._document["metrics"].setdefault(metric, {
            "runs_total": 0, "errors_total": 0, "timeouts_total": 0,
            "min_duration_ms": None, "max_duration_ms": None,
            "average_duration_ms": None,
        })
        if status in ("success", "error", "timeout"):
            record["runs_total"] += 1
        if status in ("error", "timeout"):
            record["errors_total"] += 1
        if status == "timeout":
            record["timeouts_total"] += 1
        if duration_ms is not None:
            samples = record["runs_total"] - record["errors_total"]
            samples = max(1, samples)
            record["min_duration_ms"] = duration_ms if record["min_duration_ms"] is None else min(record["min_duration_ms"], duration_ms)
            record["max_duration_ms"] = duration_ms if record["max_duration_ms"] is None else max(record["max_duration_ms"], duration_ms)
            average = record["average_duration_ms"]
            record["average_duration_ms"] = duration_ms if average is None else average + (duration_ms - average) / samples
        if error is not None:
            record["last_error"] = error

    def record_many(self, entries: Iterable[tuple[str, str, float | None, str | None]]) -> None:
        now = time.time()
        with self._lock:
            for metric, status, duration_ms, error in entries:
                self._update(metric, status, duration_ms, error)
            self._document["updated_at"] = now
            self._write()

    def record(self, metric: str, status: str, *, duration_ms: float | None = None,
               error: str | None = None) -> None:
        self.record_many(((metric, status, duration_ms, error),))

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(self._document, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fchmod(stream.fileno(), 0o644)
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
