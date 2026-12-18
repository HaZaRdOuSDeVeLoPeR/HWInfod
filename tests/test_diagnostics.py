import json
import tempfile
import time
import unittest
from pathlib import Path

from core.cache import CacheManager
from core.diagnostics import DiagnosticsManager
from core.models import Metric
from core.scheduler import Scheduler


def make_root(root: Path, diagnostics_enabled: bool):
    (root / "config/devices").mkdir(parents=True)
    (root / "config/scheduler.json").write_text(json.dumps({
        "schema_version": 2, "enabled_devices": ["gpu"],
        "scheduler": {"max_workers": 1, "max_pending_tasks": 0, "max_subprocesses": 1,
                      "cache_directory": str(root / "run")},
        "post_processing": {"diagnostics": diagnostics_enabled, "statistics": False},
    }))
    (root / "config/devices/gpu.json").write_text(json.dumps({
        "schema_version": 2, "device": "gpu", "sources": {
            "nvml": {"enabled": True, "reader": "nvml", "mode": "single", "locator": {"gpu_index": 0},
                     "settings": {}, "tiers": {"realtime": {
                         "enabled": True, "interval_ms": 60000, "timeout_ms": 1000,
                         "execution": "thread", "priority": 10,
                         "fields": [{"id": "name", "datatype": "text", "pointer": {
                             "operation": {"kind": "cached", "member": "name"}}}],
                     }}},
        }
    }))


class DiagnosticsTests(unittest.TestCase):
    def test_disabled_diagnostics_create_no_manager_or_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "run").mkdir()
            (root / "run/diagnostics.json").write_text("stale diagnostics")
            make_root(root, False)
            scheduler = Scheduler(root)
            try:
                self.assertIsNone(scheduler.diagnostics)
                self.assertFalse((root / "run/diagnostics.json").exists())
            finally:
                scheduler.executor.shutdown()

    def test_successful_source_job_records_metric_diagnostics_outside_device_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_root(root, True)
            scheduler = Scheduler(root)
            try:
                scheduler._schedule_due(time.monotonic())
                future = next(iter(scheduler.running.values())).future
                self.assertIsNotNone(future)
                if future is not None:
                    future.result(timeout=5)
                scheduler._completed()
                diagnostics = json.loads((root / "run/diagnostics.json").read_text())
                self.assertEqual(diagnostics["metrics"]["gpu.name"]["runs_total"], 1)
                self.assertIn("average_duration_ms", diagnostics["metrics"]["gpu.name"])
                device_cache = json.loads((root / "run/gpu-info.json").read_text())
                self.assertNotIn("jobs", device_cache)
                self.assertTrue(all(not record["stale"] for record in device_cache["metrics"].values()))
            finally:
                scheduler.executor.shutdown()

    def test_successful_source_job_does_not_create_diagnostics_when_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_root(root, False)
            scheduler = Scheduler(root)
            try:
                scheduler._schedule_due(time.monotonic())
                future = next(iter(scheduler.running.values())).future
                self.assertIsNotNone(future)
                if future is not None:
                    future.result(timeout=5)
                scheduler._completed()
                self.assertFalse((root / "run/diagnostics.json").exists())
                device_cache = json.loads((root / "run/gpu-info.json").read_text())
                self.assertNotIn("jobs", device_cache)
                self.assertTrue(all(not record["stale"] for record in device_cache["metrics"].values()))
            finally:
                scheduler.executor.shutdown()

    def test_metric_diagnostics_track_counts_and_duration_aggregates(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DiagnosticsManager(Path(tmp))
            manager.record("gpu.temperature_c", "success", duration_ms=2.5)
            manager.record("gpu.temperature_c", "success", duration_ms=4.5)
            manager.record("gpu.temperature_c", "timeout")
            manager.record("gpu.temperature_c", "error", error="reader failed")
            data = json.loads((Path(tmp) / "diagnostics.json").read_text())
            record = data["metrics"]["gpu.temperature_c"]
            self.assertEqual(record["runs_total"], 4)
            self.assertEqual(record["errors_total"], 2)
            self.assertEqual(record["timeouts_total"], 1)
            self.assertEqual(record["min_duration_ms"], 2.5)
            self.assertEqual(record["max_duration_ms"], 4.5)
            self.assertEqual(record["average_duration_ms"], 3.5)
            self.assertEqual(record["last_error"], "reader failed")
            self.assertNotIn("success_total", record)
            self.assertNotIn("last_duration_ms", record)

    def test_previous_cache_schema_is_replaced_on_first_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "gpu-info.json").write_text(json.dumps({
                "schema_version": 1, "device": "gpu", "updated_at": None,
                "metrics": {"gpu.old": {"value": 1, "unit": "1", "source": "nvml", "collected_at": 1.0}},
            }))
            cache = CacheManager(root)
            cache.publish("gpu", {"gpu.name": Metric("RTX 4070", "", "nvml")})
            data = json.loads((root / "gpu-info.json").read_text())
            self.assertEqual(set(data["metrics"]), {"gpu.name"})
            self.assertEqual(data["schema_version"], 3)


if __name__ == "__main__":
    unittest.main()
