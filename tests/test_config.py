import json
import tempfile
import unittest
from pathlib import Path

from core.config import ConfigurationError, load_configuration


def field(field_id="temperature", datatype="number", pointer=None, unit=None):
    value = {"id": field_id, "datatype": datatype, "pointer": pointer or {"query": "device.temperature.gpu_c"}}
    if unit is not None:
        value["unit"] = unit
    return value


def make_config(root: Path, *, sources=None, enabled_devices=None, overrides=None):
    (root / "devices").mkdir(parents=True, exist_ok=True)
    (root / "scheduler.json").write_text(json.dumps({
        "schema_version": 2,
        "enabled_devices": enabled_devices or ["gpu"],
        "scheduler": {
            "max_workers": 2, "max_pending_tasks": 0, "max_subprocesses": 1,
            "default_execution": "thread", "execution_overrides": overrides or {},
            "cache_directory": str(root / "cache"),
        },
    }))
    (root / "devices/gpu.json").write_text(json.dumps({
        "schema_version": 2, "device": "gpu", "sources": sources or {
            "nvml": {
                "enabled": True, "reader": "nvml", "mode": "tiered",
                "locator": {"gpu_index": 0}, "settings": {"device": {"index": 0}, "sys_root": "/sys"},
                "tiers": {
                    "static": {"enabled": False, "interval_ms": 3600000, "timeout_ms": 1000, "fields": []},
                    "dynamic": {"enabled": False, "interval_ms": 5000, "timeout_ms": 1000, "fields": []},
                    "realtime": {"enabled": True, "interval_ms": 1000, "timeout_ms": 1500, "execution": "default", "priority": 10,
                                 "settings": {"device": {"index": 1}}, "fields": [field(unit="°C")]},
                },
            }
        }
    }))


class ConfigTests(unittest.TestCase):
    def test_expands_source_tiers_and_merges_source_and_tier_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_config(root, overrides={"gpu.nvml.realtime": "process"})
            config, jobs = load_configuration(root)
            self.assertEqual(config["enabled_devices"], ["gpu"])
            self.assertEqual(len(jobs), 1)
            job = jobs[0]
            self.assertEqual(job.job_id, "gpu.nvml.realtime")
            self.assertEqual(job.execution, "process")
            self.assertEqual(job.priority, 10)
            self.assertEqual(job.settings["device"], {"index": 1})
            self.assertEqual(job.settings["sys_root"], "/sys")
            self.assertEqual(job.metric_names, ("gpu.temperature",))

    def test_user_selected_metric_set_and_interval_are_not_catalogue_constrained(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"custom_reader": {
                "enabled": True, "reader": "nvapi", "mode": "single", "locator": {}, "settings": {},
                "tiers": {"realtime": {"interval_ms": 2345, "timeout_ms": 900,
                    "fields": [
                        field("user_selected_value", pointer={"path": "custom.value"}, unit="°C"),
                    ]}}
            }}
            make_config(root, sources=source)
            _, jobs = load_configuration(root)

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].interval_ms, 2345)
        self.assertEqual(jobs[0].metric_names, ("gpu.user_selected_value",))

    def test_single_source_requires_only_realtime_tier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"nvapi": {
                "enabled": True, "reader": "nvapi", "mode": "single", "locator": {}, "settings": {},
                "tiers": {"realtime": {"interval_ms": 2000, "timeout_ms": 1000, "fields": [
                    field("hotspot_temperature_c", pointer={"path": "hotspot_temp_c"},
                          unit="°C")
                ]}}
            }}
            make_config(root, sources=source)
            _, jobs = load_configuration(root)
            self.assertEqual([(job.source, job.tier) for job in jobs], [("nvapi", "realtime")])

    def test_rejects_unsupported_configuration_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "devices").mkdir()
            (root / "scheduler.json").write_text('{"schema_version":1,"scheduler":{}}')
            with self.assertRaisesRegex(ConfigurationError, "schema_version must be 2"):
                load_configuration(root)

    def test_rejects_units_on_non_numeric_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"nvml": {
                "enabled": True, "reader": "nvml", "mode": "single", "locator": {}, "settings": {},
                "tiers": {"realtime": {"interval_ms": 1000, "fields": [
                    field("model", "text", {"query": "device.name"}, "1")
                ]}}
            }}
            make_config(root, sources=source)
            with self.assertRaisesRegex(ConfigurationError, "non-numeric fields cannot declare units"):
                load_configuration(root)

    def test_rejects_unknown_unit_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"nvml": {
                "enabled": True, "reader": "nvml", "mode": "single", "locator": {}, "settings": {},
                "tiers": {"realtime": {"interval_ms": 1000, "fields": [
                    field(unit="made-up-unit")
                ]}}
            }}
            make_config(root, sources=source)
            with self.assertRaisesRegex(ConfigurationError, "unknown unit symbol"):
                load_configuration(root)

    def test_numeric_fields_must_declare_a_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"nvml": {
                "enabled": True, "reader": "nvml", "mode": "single", "locator": {}, "settings": {},
                "tiers": {"realtime": {"interval_ms": 1000, "fields": [field(unit=None)]}}
            }}
            make_config(root, sources=source)
            with self.assertRaisesRegex(ConfigurationError, "numeric fields must declare a unit"):
                load_configuration(root)

    def test_rejects_command_dependency_for_unknown_command_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"probe": {
                "enabled": True, "reader": "nvml", "mode": "single", "locator": {},
                "settings": {"commands": [{"id": "known", "executable": "true"}],
                             "command_dependencies": [{"match": {"operation": "probe"},
                                                        "commands": ["missing"]}]},
                "tiers": {"realtime": {"interval_ms": 1000, "fields": [
                    field("sample", "boolean", {"operation": "probe"})
                ]}}
            }}
            make_config(root, sources=source)
            with self.assertRaisesRegex(ConfigurationError, "reference unique configured command ids"):
                load_configuration(root)

    def test_accepts_dynamic_command_reference_for_wildcard_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"inventory": {
                "enabled": True, "reader": "development_inventory", "mode": "tiered",
                "locator": {},
                "settings": {
                    "tools": [
                        {"id": "clang", "command_id": "clang_version"},
                        {"id": "vscode", "version_source": "pacman_local_db"},
                    ],
                    "commands": [{"id": "clang_version", "executable": "clang", "args": ["--version"]}],
                    "command_dependencies": [{
                        "match": {"property": "version"},
                        "command_ref": {
                            "collection": "tools", "match": {"id": "{instance}"},
                            "command_field": "command_id",
                        },
                    }],
                },
                "tiers": {
                    "static": {"enabled": True, "interval_ms": 3600000, "timeout_ms": 1000,
                               "fields": [field("*.version", "text", {"property": "version"})]},
                    "dynamic": {"enabled": False, "interval_ms": 5000, "fields": []},
                    "realtime": {"enabled": False, "interval_ms": 1000, "fields": []},
                },
            }}
            make_config(root, sources=source)
            _, jobs = load_configuration(root)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].settings["command_dependencies"][0]["command_ref"]["collection"], "tools")

    def test_rejects_dynamic_command_reference_to_unknown_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = {"inventory": {
                "enabled": True, "reader": "development_inventory", "mode": "tiered",
                "locator": {},
                "settings": {
                    "tools": [{"id": "clang", "command_id": "missing"}],
                    "commands": [{"id": "known", "executable": "clang"}],
                    "command_dependencies": [{
                        "match": {"property": "version"},
                        "command_ref": {
                            "collection": "tools", "match": {"id": "{instance}"},
                            "command_field": "command_id",
                        },
                    }],
                },
                "tiers": {
                    "static": {"enabled": True, "interval_ms": 3600000, "timeout_ms": 1000,
                               "fields": [field("*.version", "text", {"property": "version"})]},
                    "dynamic": {"enabled": False, "interval_ms": 5000, "fields": []},
                    "realtime": {"enabled": False, "interval_ms": 1000, "fields": []},
                },
            }}
            make_config(root, sources=source)
            with self.assertRaisesRegex(ConfigurationError, "unknown command id"):
                load_configuration(root)

    def test_post_processing_diagnostics_must_be_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_config(root)
            config = json.loads((root / "scheduler.json").read_text())
            config["post_processing"] = {"diagnostics": "yes"}
            (root / "scheduler.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(ConfigurationError, "post_processing.diagnostics"):
                load_configuration(root)


if __name__ == "__main__":
    unittest.main()
