import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from core.executor import ExecutionManager
from core.models import Metric, SourceJobSpec
from core.scheduler import RunningJob, Scheduler


def source_job(execution="thread"):
    return SourceJobSpec(
        device="gpu", source="nvml", tier="realtime", reader="nvml",
        interval_ms=1000, timeout_ms=1000, execution=execution, priority=10,
        locator={"gpu_index": 0}, settings={},
        fields=({"id": "temperature_c", "datatype": "number", "pointer": {
            "operation": {"kind": "device_call", "function": "nvmlDeviceGetTemperature", "args": [{"constant": "NVML_TEMPERATURE_GPU"}]}},
            "unit": "°C"},),
    )


def make_scheduler_root(root: Path, *, diagnostics=False, reader="nvml", fields=None):
    (root / "config/devices").mkdir(parents=True)
    (root / "config/scheduler.json").write_text(json.dumps({
        "schema_version": 2, "enabled_devices": ["gpu"],
        "scheduler": {"max_workers": 1, "max_pending_tasks": 1, "max_subprocesses": 1,
                      "cache_directory": str(root / "run")},
        "post_processing": {"diagnostics": diagnostics, "statistics": False},
    }))
    if fields is None:
        fields = [{"id": "name", "datatype": "text", "pointer": {
            "operation": {"kind": "cached", "member": "name"}}}]
    (root / "config/devices/gpu.json").write_text(json.dumps({
        "schema_version": 2, "device": "gpu", "sources": {
            "nvml": {"enabled": True, "reader": reader, "mode": "single", "locator": {"gpu_index": 0},
                     "settings": {}, "tiers": {"realtime": {
                         "enabled": True, "interval_ms": 60000, "timeout_ms": 1000,
                         "execution": "thread", "priority": 10, "fields": fields,
                     }}},
        }
    }))


class SchedulerTests(unittest.TestCase):
    def test_process_execution_uses_allow_listed_source_reader(self):
        root = Path(__file__).resolve().parents[1]
        manager = ExecutionManager(root, max_workers=1, max_subprocesses=1)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                sys_root = Path(tmp) / "sys"
                device = sys_root / "bus/pci/devices/0000:01:00.0"
                device.mkdir(parents=True)
                (device / "vendor").write_text("0x10de")
                (device / "device").write_text("0x2786")
                job = SourceJobSpec(
                    device="gpu", source="pci_sysfs", tier="realtime", reader="pci_sysfs",
                    interval_ms=60000, timeout_ms=3000, execution="process", priority=50,
                    locator={"pci_bus_id": "0000:01:00.0"}, settings={},
                    fields=({"id": "pcie.vendor_id", "datatype": "text", "pointer": {
                        "scope": "endpoint", "path": "vendor"}},),
                )
                result = manager.submit(job, {"sys_root": str(sys_root), "_diagnostics_enabled": True}).result(timeout=5)
            self.assertEqual(result["gpu.pcie.vendor_id"].value, "0x10de")
            self.assertIsNotNone(result["gpu.pcie.vendor_id"].duration_ms)
        finally:
            manager.shutdown()

    def test_executor_start_callback_waits_until_queued_job_starts(self):
        manager = ExecutionManager(Path(__file__).resolve().parents[1], max_workers=1, max_subprocesses=1)
        release_first = threading.Event()
        first_started = threading.Event()
        second_started = threading.Event()

        def blocking(_job, _settings):
            release_first.wait(timeout=3)
            return {}

        try:
            with patch("core.executor.collect_source", side_effect=blocking):
                job = source_job()
                first = manager.submit(job, {}, on_start=lambda _started: first_started.set())
                self.assertTrue(first_started.wait(timeout=1))
                second = manager.submit(job, {}, on_start=lambda _started: second_started.set())
                self.assertFalse(second_started.wait(timeout=0.05))
                release_first.set()
                first.result(timeout=2)
                second.result(timeout=2)
                self.assertTrue(second_started.is_set())
        finally:
            release_first.set()
            manager.shutdown()

    def test_queued_job_timeout_starts_only_after_future_begins_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_scheduler_root(root)
            scheduler = Scheduler(root)
            try:
                job = scheduler.jobs[0]
                future = Future()
                running = RunningJob(job, future, submitted=0.0)
                scheduler.running[(job.device, job.source, job.tier)] = running
                scheduler._check_timeouts(10.0)
                self.assertFalse(running.timed_out)
                running.started = 10.0
                scheduler._check_timeouts(10.0)
                self.assertFalse(running.timed_out)
                scheduler._check_timeouts(11.001)
                self.assertTrue(running.timed_out)
            finally:
                scheduler.executor.shutdown()

    def test_scheduler_expands_source_tier_identity_and_publishes_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_scheduler_root(root)
            scheduler = Scheduler(root)
            try:
                self.assertEqual(scheduler.jobs[0].job_id, "gpu.nvml.realtime")
                scheduler._schedule_due(time.monotonic())
                future = next(iter(scheduler.running.values())).future
                self.assertIsNotNone(future)
                if future is not None:
                    future.result(timeout=5)
                scheduler._completed()
                cache = json.loads((root / "run/gpu-info.json").read_text())
                self.assertIn("gpu.name", cache["metrics"])
                self.assertNotIn("job", cache["metrics"]["gpu.name"])
            finally:
                scheduler.executor.shutdown()

    def test_successful_collection_marks_missing_dynamic_fields_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_scheduler_root(root)
            scheduler = Scheduler(root)
            try:
                scheduler.cache.publish("gpu", {"gpu.name": Metric("RTX 4070", "", "nvml")})
                future = Future()
                future.set_result({})
                job = scheduler.jobs[0]
                scheduler.running[(job.device, job.source, job.tier)] = RunningJob(job, future, submitted=0.0)
                scheduler._completed()
                cache = json.loads((root / "run/gpu-info.json").read_text())
                self.assertEqual(cache["metrics"]["gpu.name"]["value"], "RTX 4070")
                self.assertTrue(cache["metrics"]["gpu.name"]["stale"])
            finally:
                scheduler.executor.shutdown()

    def test_failure_marks_only_the_failed_tier_field_list_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_scheduler_root(root)
            scheduler = Scheduler(root)
            try:
                scheduler.cache.publish("gpu", {
                    "gpu.name": Metric("RTX 4070", "", "nvml"),
                    "gpu.temperature_c": Metric(40.0, "°C", "nvml"),
                })
                scheduler._mark_failure(scheduler.jobs[0])
                cache = json.loads((root / "run/gpu-info.json").read_text())
                self.assertTrue(cache["metrics"]["gpu.name"]["stale"])
                self.assertFalse(cache["metrics"]["gpu.temperature_c"]["stale"])
            finally:
                scheduler.executor.shutdown()


if __name__ == "__main__":
    unittest.main()
