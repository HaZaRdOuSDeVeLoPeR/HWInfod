import json
import tempfile
import unittest
from pathlib import Path

from core.cache import CacheManager
from core.models import Metric


class CacheTests(unittest.TestCase):
    def test_failure_marks_configured_fields_stale_and_preserves_last_good_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CacheManager(Path(tmp))
            cache.publish("gpu", {
                "gpu.temperature_c": Metric(55.0, "°C", "nvml"),
                "gpu.name": Metric("RTX 4070", "", "nvml"),
            }, collected_at=123.0)
            cache.publish_failure("gpu", ("gpu.temperature_c",))
            data = json.loads((Path(tmp) / "gpu-info.json").read_text())
            self.assertEqual(data["schema_version"], 3)
            self.assertEqual(data["metrics"]["gpu.temperature_c"]["value"], 55.0)
            self.assertEqual(data["metrics"]["gpu.temperature_c"]["collected_at"], 123.0)
            self.assertTrue(data["metrics"]["gpu.temperature_c"]["stale"])
            self.assertFalse(data["metrics"]["gpu.name"]["stale"])
            self.assertNotIn("job", data["metrics"]["gpu.temperature_c"])
            self.assertEqual(data["metrics"]["gpu.temperature_c"]["unit"], "°C")
            self.assertEqual(data["metrics"]["gpu.name"]["unit"], "")
            self.assertNotIn("unit_display", data["metrics"]["gpu.temperature_c"])

    def test_unsupported_cache_schema_is_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "disk-info.json").write_text(json.dumps({
                "schema_version": 2, "device": "disk", "updated_at": 1.0,
                "metrics": {"disk.old_metric": {"value": 1, "unit": "count", "source": "sysfs", "collected_at": 1.0}},
            }))
            cache = CacheManager(root)
            cache.publish("disk", {"disk.nvme0.model": Metric("SSD", "", "nvme_sysfs")})
            data = json.loads((root / "disk-info.json").read_text())
            self.assertEqual(set(data["metrics"]), {"disk.nvme0.model"})
            self.assertEqual(data["schema_version"], 3)

    def test_cache_loaded_from_previous_service_lifetime_is_marked_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "gpu-info.json").write_text(json.dumps({
                "schema_version": 3, "device": "gpu", "updated_at": 10.0,
                "metrics": {"gpu.temperature_c": {
                    "value": 50.0, "unit": "°C", "source": "nvml",
                    "collected_at": 9.0, "stale": False,
                }},
            }))
            cache = CacheManager(root)
            cache.publish_failure("gpu", ("gpu.not_present",))
            data = json.loads((root / "gpu-info.json").read_text())
            self.assertTrue(data["metrics"]["gpu.temperature_c"]["stale"])
            self.assertEqual(data["metrics"]["gpu.temperature_c"]["value"], 50.0)


    def test_prefix_selector_marks_discovered_instances_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CacheManager(Path(tmp))
            cache.publish("disk", {
                "disk.nvme0n1.read_bytes": Metric(10, "B", "block_sysfs"),
                "disk.nvme0n1.write_bytes": Metric(20, "B", "block_sysfs"),
                "disk.nvme0.model": Metric("SSD", "", "nvme_sysfs"),
            })
            cache.publish_failure("disk", ("disk.nvme0n1.*",))
            data = json.loads((Path(tmp) / "disk-info.json").read_text())
            self.assertTrue(data["metrics"]["disk.nvme0n1.read_bytes"]["stale"])
            self.assertTrue(data["metrics"]["disk.nvme0n1.write_bytes"]["stale"])
            self.assertFalse(data["metrics"]["disk.nvme0.model"]["stale"])

    def test_batch_coalesces_atomic_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CacheManager(Path(tmp))
            with cache.batch():
                cache.publish("gpu", {"gpu.a": Metric(1, "1", "nvml")})
                cache.publish("gpu", {"gpu.b": Metric(2, "1", "nvml")})
            data = json.loads((Path(tmp) / "gpu-info.json").read_text())
            self.assertEqual(set(data["metrics"]), {"gpu.a", "gpu.b"})
            self.assertEqual(list(Path(tmp).glob(".*.tmp")), [])

    def test_numeric_statistics_are_incremental_persistent_and_type_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = CacheManager(root, statistics=True)
            cache.publish("cpu", {
                "cpu.temperature_c": Metric(45, "°C", "hwmon"),
                "cpu.name": Metric("Ryzen", "", "sysfs"),
                "cpu.available": Metric(True, "", "sysfs"),
            })
            cache.publish("cpu", {"cpu.temperature_c": Metric(57, "°C", "hwmon")})
            data = json.loads((root / "cpu-info.json").read_text())
            record = data["metrics"]["cpu.temperature_c"]
            self.assertEqual(record["count"], 2)
            self.assertEqual(record["average"], 51)
            self.assertEqual(record["min"], 45)
            self.assertEqual(record["max"], 57)
            self.assertNotIn("count", data["metrics"]["cpu.name"])
            self.assertNotIn("average", data["metrics"]["cpu.available"])

            restarted = CacheManager(root, statistics=True)
            restarted.publish("cpu", {"cpu.temperature_c": Metric(42, "°C", "hwmon")})
            record = json.loads((root / "cpu-info.json").read_text())["metrics"]["cpu.temperature_c"]
            self.assertEqual(record["count"], 3)
            self.assertEqual(record["average"], 48)
            self.assertEqual(record["min"], 42)
            self.assertEqual(record["max"], 57)

    def test_numeric_statistics_handle_large_opposite_finite_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CacheManager(Path(tmp), statistics=True)
            cache.publish("cpu", {"cpu.extreme": Metric(1.7e308)})
            cache.publish("cpu", {"cpu.extreme": Metric(-1.7e308)})
            record = json.loads((Path(tmp) / "cpu-info.json").read_text())["metrics"]["cpu.extreme"]
            self.assertEqual(record["count"], 2)
            self.assertTrue(-1e292 < record["average"] < 1e292)
            self.assertEqual(record["min"], -1.7e308)
            self.assertEqual(record["max"], 1.7e308)

    def test_publish_failure_ignores_malformed_cached_metric_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "gpu-info.json").write_text(json.dumps({
                "schema_version": 3,
                "device": "gpu",
                "updated_at": 1.0,
                "metrics": {"gpu.broken": None},
            }))
            cache = CacheManager(root)
            cache.publish_failure("gpu", ("gpu.broken",))
            self.assertEqual(cache.matching_metric_names("gpu", ("gpu.broken",)), ("gpu.broken",))

    def test_statistics_disabled_does_not_add_statistical_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = CacheManager(Path(tmp), statistics=False)
            cache.publish("cpu", {"cpu.temperature_c": Metric(45, "°C", "hwmon")})
            record = json.loads((Path(tmp) / "cpu-info.json").read_text())["metrics"]["cpu.temperature_c"]
            self.assertFalse({"count", "average", "min", "max"} & record.keys())

    def test_disabled_statistics_does_not_scan_and_strip_untouched_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = CacheManager(root, statistics=True)
            cache.publish("cpu", {
                "cpu.temperature_c": Metric(45, "°C", "hwmon"),
                "cpu.voltage_v": Metric(1.1, "V", "hwmon"),
            })

            disabled = CacheManager(root, statistics=False)
            disabled.publish("cpu", {"cpu.temperature_c": Metric(46, "°C", "hwmon")})
            records = json.loads((root / "cpu-info.json").read_text())["metrics"]
            self.assertNotIn("count", records["cpu.temperature_c"])
            # Untouched historical records are retained without a statistics cleanup pass.
            self.assertEqual(records["cpu.voltage_v"]["count"], 1)
            self.assertTrue(records["cpu.voltage_v"]["stale"])

    def test_disabling_statistics_removes_previous_statistical_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            enabled = CacheManager(root, statistics=True)
            enabled.publish("cpu", {"cpu.temperature_c": Metric(45, "°C", "hwmon")})
            disabled = CacheManager(root, statistics=False)
            disabled.publish("cpu", {"cpu.temperature_c": Metric(46, "°C", "hwmon")})
            record = json.loads((root / "cpu-info.json").read_text())["metrics"]["cpu.temperature_c"]
            self.assertFalse({"count", "average", "min", "max"} & record.keys())


if __name__ == "__main__":
    unittest.main()
