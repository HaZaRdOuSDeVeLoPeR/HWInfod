from __future__ import annotations
import shutil
import logging
import signal
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import collectors.readers  # noqa: F401 - registers configured source readers
from .cache import CacheManager
from .config import load_configuration
from .diagnostics import DiagnosticsManager
from .executor import ExecutionManager
from .models import Metric, SourceJobSpec
from .source_registry import get_source_reader

LOG = logging.getLogger("HWInfod")


@dataclass
class RunningJob:
    spec: SourceJobSpec
    future: Future | None
    submitted: float
    started: float | None = None
    timed_out: bool = False


class Scheduler:
    def __init__(self, root: Path, config_dir: Path | None = None):
        self.root = root.resolve()
        self.config_dir = config_dir or self.root / "config"
        self.global_config, self.jobs = load_configuration(self.config_dir)
        for job in self.jobs:
            get_source_reader(job.reader)
        settings = self.global_config["scheduler"]
        cache_directory = Path(settings.get("cache_directory", "/run/HWInfod"))
        post_processing = self.global_config.get("post_processing", {})
        self.cache = CacheManager(cache_directory, statistics=post_processing.get("statistics", False))
        diagnostics_enabled = post_processing.get("diagnostics", False)
        self.diagnostics = DiagnosticsManager(cache_directory) if diagnostics_enabled else None
        if self.diagnostics is None:
            (cache_directory / "diagnostics.json").unlink(missing_ok=True)
        self.executor = ExecutionManager(
            self.root, settings.get("max_workers", 4), settings.get("max_subprocesses", 1)
        )
        self.max_outstanding = settings.get("max_workers", 4) + settings.get("max_pending_tasks", 16)
        self.condition = threading.Condition()
        self.stop_event = threading.Event()
        self.running: dict[tuple[str, str, str], RunningJob] = {}
        now = time.monotonic()
        self.deadlines = {(job.device, job.source, job.tier): now for job in self.jobs}

    def request_stop(self, *_args: Any) -> None:
        self.stop_event.set()
        with self.condition:
            self.condition.notify_all()

    def _cleanup_cache(self) -> None:
        try:
            for entry in self.cache.directory.iterdir():
                try:
                    if entry.is_dir() and not entry.is_symlink():
                        shutil.rmtree(entry)
                    else:
                        entry.unlink()
                except OSError:
                    LOG.exception("failed to remove cache entry: %s", entry)
        except FileNotFoundError:
            pass
        except OSError:
            LOG.exception("failed to clean cache directory: %s", self.cache.directory)

    def _settings(self, job: SourceJobSpec) -> dict[str, Any]:
        values = dict(job.settings)
        values.setdefault("sys_root", "/sys")
        values.setdefault("proc_root", "/proc")
        values.setdefault("dev_root", "/dev")
        values["_diagnostics_enabled"] = self.diagnostics is not None
        return values

    def _advance_deadline(self, key: tuple[str, str, str], job: SourceJobSpec, now: float) -> None:
        interval = job.interval_ms / 1000.0
        next_deadline = self.deadlines[key] + interval
        if next_deadline <= now:
            missed = int((now - next_deadline) // interval) + 1
            next_deadline += missed * interval
        self.deadlines[key] = next_deadline

    def _mark_failure(self, job: SourceJobSpec) -> None:
        self.cache.publish_failure(job.device, job.metric_names)

    def _diagnostic_metric_names(self, job: SourceJobSpec) -> tuple[str, ...]:
        return self.cache.matching_metric_names(job.device, job.metric_names)

    def _completed(self) -> None:
        for key, running in list(self.running.items()):
            if running.future is None or not running.future.done():
                continue
            del self.running[key]
            job = running.spec
            if running.timed_out:
                continue
            try:
                result = running.future.result()
                if not isinstance(result, dict):
                    raise TypeError("source reader must return a metric dictionary")
                for name, metric in result.items():
                    if not name.startswith(job.device + "."):
                        raise ValueError(f"source emitted metric outside {job.device} namespace: {name}")
                    if not isinstance(metric, Metric):
                        raise TypeError(f"source returned invalid metric record for {name}")
                # Refresh the configured selector set first. Any dynamic
                # instance that disappeared or could not be sampled remains
                # present with its last value but is marked stale; values in
                # this successful result are immediately republished fresh.
                self._mark_failure(job)
                self.cache.publish(job.device, result)
                if self.diagnostics is not None:
                    self.diagnostics.record_many(
                        (name, "success", metric.duration_ms, None)
                        for name, metric in result.items()
                    )
            except Exception as exc:
                timed_out = isinstance(exc, TimeoutError)
                status = "timeout" if timed_out else "error"
                LOG.warning("source job %s %s: %s", job.job_id, status, exc)
                self._mark_failure(job)
                if self.diagnostics is not None:
                    error = None if timed_out else str(exc)[:1000]
                    self.diagnostics.record_many((name, status, None, error) for name in self._diagnostic_metric_names(job))

    def _check_timeouts(self, now: float) -> None:
        for running in self.running.values():
            if running.timed_out or running.started is None:
                continue
            if (now - running.started) * 1000 > running.spec.timeout_ms:
                running.timed_out = True
                self._mark_failure(running.spec)
                if self.diagnostics is not None:
                    self.diagnostics.record_many(
                        (name, "timeout", None, None) for name in self._diagnostic_metric_names(running.spec)
                    )

    def _schedule_due(self, now: float) -> None:
        due = [job for job in self.jobs if self.deadlines[(job.device, job.source, job.tier)] <= now]
        due.sort(key=lambda item: (
            item.priority, self.deadlines[(item.device, item.source, item.tier)],
            item.device, item.source, item.tier,
        ))
        for job in due:
            key = (job.device, job.source, job.tier)
            if key in self.running:
                self._advance_deadline(key, job, now)
                continue
            if len(self.running) >= self.max_outstanding:
                self._advance_deadline(key, job, now)
                continue
            running = RunningJob(job, None, now)
            try:
                future = self.executor.submit(
                    job, self._settings(job),
                    on_start=lambda started, state=running: setattr(state, "started", started),
                )
            except Exception as exc:
                self._mark_failure(job)
                if self.diagnostics is not None:
                    self.diagnostics.record_many(
                        (name, "error", None, str(exc)[:1000]) for name in self._diagnostic_metric_names(job)
                    )
                self._advance_deadline(key, job, now)
                continue
            running.future = future
            self.running[key] = running
            future.add_done_callback(lambda _future: self._notify())
            self._advance_deadline(key, job, now)

    def _notify(self) -> None:
        with self.condition:
            self.condition.notify_all()

    def run(self) -> None:
        LOG.info("scheduler started: %d enabled source-tier jobs", len(self.jobs))
        self._cleanup_cache()
        try:
            while not self.stop_event.is_set():
                with self.cache.batch():
                    now = time.monotonic()
                    self._completed()
                    self._check_timeouts(now)
                    self._schedule_due(now)
                    if self.stop_event.is_set():
                        break
                    next_deadline = min(self.deadlines.values(), default=now + 1.0)
                    delay = max(0.01, min(1.0, next_deadline - time.monotonic()))
                with self.condition:
                    self.condition.wait(timeout=delay)
        finally:
            self.executor.shutdown()
            with self.cache.batch():
                self._completed()
            self._cleanup_cache()
            LOG.info("scheduler stopped")


def run_service(root: Path, config_dir: Path | None = None) -> int:
    scheduler = Scheduler(root, config_dir)
    signal.signal(signal.SIGTERM, scheduler.request_stop)
    signal.signal(signal.SIGINT, scheduler.request_stop)
    scheduler.run()
    return 0
