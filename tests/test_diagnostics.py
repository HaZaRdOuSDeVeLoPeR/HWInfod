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
        "diagnostics": {"enabled": diagnostics_enabled},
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

    def test_successful_source_job_keeps_profiling_out_of_device_cache(self):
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
                self.assertEqual(diagnostics["jobs"]["gpu.nvml.realtime"]["success_total"], 1)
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

    def test_diagnostics_key_uses_device_source_and_tier(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DiagnosticsManager(Path(tmp))
            manager.record("gpu", "nvml.realtime", "success", duration_ms=2.5, metrics=12)
            data = json.loads((Path(tmp) / "diagnostics.json").read_text())
            self.assertEqual(data["jobs"]["gpu.nvml.realtime"]["success_total"], 1)
            self.assertEqual(data["jobs"]["gpu.nvml.realtime"]["last_duration_ms"], 2.5)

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
