from __future__ import annotations
import json
from fnmatch import fnmatchcase
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .models import Metric


class CacheManager:
    """Single-writer, per-device JSON caches with atomic visibility."""

    SCHEMA_VERSION = 3

    def __init__(self, directory: Path, mode: int = 0o644):
        self.directory = directory
        self.mode = mode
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
    def _record(metric: Metric, timestamp: float) -> dict[str, Any]:
        return {
            "value": metric.value,
            "unit": metric.unit,
            "source": metric.source,
            "collected_at": timestamp,
            "stale": False,
        }

    def publish(self, device: str, values: dict[str, Metric], collected_at: float | None = None) -> None:
        timestamp = time.time() if collected_at is None else collected_at
        with self._lock:
            document = self._document(device)
            for name, metric in values.items():
                if not name.startswith(device + "."):
                    raise ValueError(f"metric {name!r} is outside device namespace {device!r}")
                document["metrics"][name] = self._record(metric, timestamp)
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
                    if (fnmatchcase(name, selector) if has_pattern else name == selector):
                        if record.get("stale") is not True:
                            record["stale"] = True
                            changed = True
            if changed or device in self._dirty_devices:
                document["updated_at"] = time.time()
                self._write(device, document)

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
