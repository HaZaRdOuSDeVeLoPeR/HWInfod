from __future__ import annotations
import json
import math
from fnmatch import fnmatchcase
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .models import Metric


class CacheManager:
    """Single-writer, per-device JSON caches with atomic visibility."""

    SCHEMA_VERSION = 3

    def __init__(self, directory: Path, mode: int = 0o644, statistics: bool = False):
        self.directory = directory
        self.mode = mode
        self.statistics = statistics
        # Select the cache-recording path once. The disabled path never looks up
        # previous records or performs statistics-specific work per metric.
        self._record_metric: Callable[
            [Metric, float, dict[str, Any] | None], dict[str, Any]
        ] = self._record_with_statistics if statistics else self._record
        self._lock = threading.RLock()
        self._documents: dict[str, dict[str, Any]] = {}
        self._batch_depth = 0
        self._dirty_devices: set[str] = set()
        directory.mkdir(parents=True, exist_ok=True, mode=0o755)

    @contextmanager
    def batch(self):
        with self._lock:
            self._batch_depth += 1
            try:
                yield self
            finally:
                self._batch_depth -= 1
                if self._batch_depth == 0:
                    for device in sorted(self._dirty_devices):
                        self._write_now(device, self._documents[device])
                    self._dirty_devices.clear()

    def _document(self, device: str) -> dict[str, Any]:
        if device not in self._documents:
            path = self.directory / f"{device}-info.json"
            document: dict[str, Any] | None = None
            try:
                candidate = json.loads(path.read_text(encoding="utf-8"))
                if (
                    isinstance(candidate, dict)
                    and candidate.get("schema_version") == self.SCHEMA_VERSION
                    and candidate.get("device") == device
                    and isinstance(candidate.get("metrics"), dict)
                ):
                    document = candidate
                    stale_changed = False
                    for record in document["metrics"].values():
                        if not isinstance(record, dict):
                            continue
                        if record.get("stale") is not True:
                            record["stale"] = True
                            stale_changed = True
                    if stale_changed:
                        document["updated_at"] = time.time()
                        self._dirty_devices.add(device)
            except (OSError, ValueError, TypeError):
                pass
            # Unsupported cache schemas are ignored.
            self._documents[device] = document or {
                "schema_version": self.SCHEMA_VERSION,
                "device": device,
                "updated_at": None,
                "metrics": {},
            }
        return self._documents[device]

    @staticmethod
    def _record(
        metric: Metric, timestamp: float, previous: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return {
            "value": metric.value,
            "unit": metric.unit,
            "source": metric.source,
            "collected_at": timestamp,
            "stale": False,
        }

    @staticmethod
    def _record_with_statistics(
        metric: Metric, timestamp: float, previous: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        record = CacheManager._record(metric, timestamp)
        value = metric.value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            old_count = previous.get("count", 0) if isinstance(previous, dict) else 0
            old_average = previous.get("average") if isinstance(previous, dict) else None
            old_min = previous.get("min") if isinstance(previous, dict) else None
            old_max = previous.get("max") if isinstance(previous, dict) else None
            count = old_count + 1
            record.update({
                "count": count,
                "average": value if old_average is None else old_average * ((count - 1) / count) + value / count,
                "min": value if old_min is None else min(old_min, value),
                "max": value if old_max is None else max(old_max, value),
            })
        elif isinstance(previous, dict):
            # Preserve historical aggregates if a metric temporarily changes type.
            for key in ("count", "average", "min", "max"):
                if key in previous:
                    record[key] = previous[key]
        return record

    def publish(self, device: str, values: dict[str, Metric], collected_at: float | None = None) -> None:
        timestamp = time.time() if collected_at is None else collected_at
        with self._lock:
            document = self._document(device)
            if self.statistics:
                for name, metric in values.items():
                    if not name.startswith(device + "."):
                        raise ValueError(f"metric {name!r} is outside device namespace {device!r}")
                    previous = document["metrics"].get(name)
                    document["metrics"][name] = self._record_metric(metric, timestamp, previous)
            else:
                for name, metric in values.items():
                    if not name.startswith(device + "."):
                        raise ValueError(f"metric {name!r} is outside device namespace {device!r}")
                    document["metrics"][name] = self._record_metric(metric, timestamp, None)
            document["updated_at"] = timestamp
            self._write(device, document)

    def publish_failure(self, device: str, metric_names: tuple[str, ...] | list[str]) -> None:
        """Mark configured fields stale while retaining their last good values."""
        with self._lock:
            document = self._document(device)
            metrics = document["metrics"]
            changed = False
            for selector in metric_names:
                has_pattern = "*" in selector or "?" in selector or "[" in selector
                for name, record in metrics.items():
                    if not isinstance(record, dict):
                        continue
                    if (fnmatchcase(name, selector) if has_pattern else name == selector):
                        if record.get("stale") is not True:
                            record["stale"] = True
                            changed = True
            if changed or device in self._dirty_devices:
                document["updated_at"] = time.time()
                self._write(device, document)

    def matching_metric_names(self, device: str, selectors: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        """Resolve configured selectors to concrete cached metric identifiers."""
        with self._lock:
            metrics = self._document(device)["metrics"]
            names: set[str] = set()
            for selector in selectors:
                has_pattern = "*" in selector or "?" in selector or "[" in selector
                if has_pattern:
                    names.update(name for name in metrics if fnmatchcase(name, selector))
                else:
                    names.add(selector)
            return tuple(sorted(names))

    def _write(self, device: str, document: dict[str, Any]) -> None:
        if self._batch_depth:
            self._dirty_devices.add(device)
        else:
            self._write_now(device, document)
            self._dirty_devices.discard(device)

    def _write_now(self, device: str, document: dict[str, Any]) -> None:
        destination = self.directory / f"{device}-info.json"
        fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(document, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fchmod(stream.fileno(), self.mode)
            os.replace(temporary, destination)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
