import unittest
from unittest.mock import patch
from typing import Any

import collectors.readers
from core.models import Metric, SourceJobSpec
from core.source_dispatch import collect_source


def make_job(*, device, source, reader, fields, settings=None):
    return SourceJobSpec(
        device=device,
        source=source,
        tier="static",
        reader=reader,
        interval_ms=12345,
        timeout_ms=2345,
        execution="thread",
        priority=7,
        locator={},
        settings=settings or {},
        fields=tuple(fields),
    )


class InventoryReaderTests(unittest.TestCase):
    def test_graphics_reader_runs_only_configured_probes_and_preserves_configured_ids(self):
        fields = (
            {"id": "api_vulkan", "datatype": "json", "pointer": {
                "operation": "probe", "probe": "vulkan", "source": "test-vulkan"
            }},
            {"id": "api_opengl", "datatype": "json", "pointer": {
                "operation": "probe", "probe": "opengl", "source": "test-opengl"
            }},
            {"id": "video_vaapi", "datatype": "boolean", "pointer": {
                "operation": "probe", "probe": "video_capabilities", "select": "vaapi"
            }},
            {"id": "video_ffmpeg", "datatype": "boolean", "pointer": {
                "operation": "probe", "probe": "video_capabilities", "select": "ffmpeg"
            }},
        )
        job = make_job(device="test_device", source="test_graphics", reader="graphics_inventory", fields=fields)
        probe_values = {
            "vulkan": {"available": True},
            "opengl": {"available": True},
            "video_capabilities": {"vaapi": False, "ffmpeg": True},
        }
        with patch("collectors.readers.graphics_inventory.collect_graphics_probe",
                   side_effect=lambda name, settings: probe_values[name]) as probe:
            result: Any = collect_source(job, job.settings)

        self.assertEqual(set(result), {
            "test_device.api_vulkan", "test_device.api_opengl",
            "test_device.video_vaapi", "test_device.video_ffmpeg",
        })
        self.assertTrue(result["test_device.api_vulkan"].value["available"])
        self.assertEqual(result["test_device.api_vulkan"].source, "test-vulkan")
        self.assertFalse(result["test_device.video_vaapi"].value)
        self.assertTrue(result["test_device.video_ffmpeg"].value)
        self.assertEqual(probe.call_count, 3)

    def test_development_inventory_uses_only_configured_tools_and_properties(self):
        tool = {"id": "example_tool", "command_id": "example_probe"}
        fields = (
            {"id": "binary_present", "datatype": "boolean", "pointer": {"property": "available"}},
            {"id": "reported_version", "datatype": "text", "pointer": {"property": "version"}},
            {"id": "resolved_executable", "datatype": "text", "pointer": {"property": "path"}},
        )
        command_result = {
            "available": True, "executable": "/opt/example/bin/tool", "returncode": 0,
            "stdout": "example-tool 1.2\n", "stderr": "", "error": None,
        }
        job = make_job(
            device="custom_device", source="custom_tools", reader="development_inventory",
            fields=fields, settings={"tools": [tool], "_command_results": {"example_probe": command_result}},
        )
        with patch("collectors.readers.development_inventory.collect_tool", return_value={
            "available": Metric(True, "", "PATH"),
            "version": Metric("example-tool 1.2", "", "version-command"),
            "path": Metric("/opt/example/bin/tool", "", "PATH"),
        }) as collect:
            result = collect_source(job, job.settings)

        self.assertEqual(set(result), {
            "custom_device.binary_present", "custom_device.reported_version",
            "custom_device.resolved_executable",
        })
        self.assertEqual(result["custom_device.reported_version"].value, "example-tool 1.2")
        collect.assert_called_once_with(tool, command_result)

    def test_configured_command_duration_is_attributed_once_to_declaring_metrics(self):
        fields = (
            {"id": "first", "datatype": "integer", "pointer": {"commands": ["shared", "first_only"]}},
            {"id": "second", "datatype": "integer", "pointer": {"commands": ["shared"]}},
        )
        job = make_job(device="test_device", source="test", reader="timed_test_reader", fields=fields)
        reader = lambda *_args: {"first": Metric(1), "second": Metric(2)}
        settings = {
            "_diagnostics_enabled": True,
            "_command_results": {
                "shared": {"duration_ms": 12.5},
                "first_only": {"duration_ms": 3.25},
            },
        }
        with patch("core.source_dispatch.get_source_reader", return_value=reader):
            result: Any = collect_source(job, settings)

        self.assertAlmostEqual(result["test_device.first"].duration_ms, 15.75, delta=0.05)
        self.assertLess(result["test_device.second"].duration_ms, 1.0)

    def test_command_dependency_selectors_match_configured_pointer_metadata(self):
        fields = ({"id": "video_vaapi", "datatype": "boolean", "pointer": {
            "operation": "probe", "select": "vaapi"
        }},)
        job = make_job(device="test_device", source="test", reader="timed_test_reader", fields=fields)
        reader = lambda *_args: {"video_vaapi": Metric(True)}
        settings = {
            "_diagnostics_enabled": True,
            "command_dependencies": [{
                "match": {"select": "vaapi"}, "commands": ["vainfo"]
            }],
            "_command_results": {"vainfo": {"duration_ms": 18.0}},
        }
        with patch("core.source_dispatch.get_source_reader", return_value=reader):
            result: Any = collect_source(job, settings)
            untimed = collect_source(job, {**settings, "_diagnostics_enabled": False})
        self.assertAlmostEqual(result["test_device.video_vaapi"].duration_ms, 18.0, delta=0.05)
        self.assertIsNone(untimed["test_device.video_vaapi"].duration_ms)

    def test_dynamic_command_reference_resolves_per_metric_instance(self):
        fields = ({"id": "*.version", "datatype": "text", "pointer": {"property": "version"}},)
        job = make_job(device="development", source="inventory", reader="timed_test_reader", fields=fields)
        reader = lambda *_args: {
            "clang.version": Metric("clang 1.0"),
            "gcc.version": Metric("gcc 2.0"),
            "vscode.version": Metric("VS Code"),
        }
        settings = {
            "_diagnostics_enabled": True,
            "tools": [
                {"id": "clang", "command_id": "clang_version"},
                {"id": "gcc", "command_id": "gcc_version"},
                {"id": "vscode", "version_source": "pacman_local_db"},
            ],
            "command_dependencies": [{
                "match": {"property": "version"},
                "command_ref": {
                    "collection": "tools", "match": {"id": "{instance}"},
                    "command_field": "command_id",
                },
            }],
            "_command_results": {
                "clang_version": {"duration_ms": 12.0},
                "gcc_version": {"duration_ms": 24.0},
            },
        }
        with patch("core.source_dispatch.get_source_reader", return_value=reader):
            result: Any = collect_source(job, settings)

        self.assertGreaterEqual(result["development.clang.version"].duration_ms, 12.0)
        self.assertGreaterEqual(result["development.gcc.version"].duration_ms, 24.0)
        self.assertLess(result["development.vscode.version"].duration_ms, 1.0)

    def test_expanded_command_duration_sums_instance_execution_time(self):
        fields = ({"id": "interfaces", "datatype": "integer", "pointer": {"commands": ["probe"]}},)
        job = make_job(device="test_device", source="test", reader="timed_test_reader", fields=fields)
        reader = lambda *_args: {"interfaces": Metric(2)}
        settings = {
            "_diagnostics_enabled": True,
            "_command_results": {"probe": {"per_instance": {
                "a": {"duration_ms": 4.0}, "b": {"duration_ms": 6.5},
            }, "duration_ms": 10.5}},
        }
        with patch("core.source_dispatch.get_source_reader", return_value=reader):
            result: Any = collect_source(job, settings)
        self.assertAlmostEqual(result["test_device.interfaces"].duration_ms, 10.5, delta=0.05)

    def test_generic_metric_timing_is_attached_only_when_diagnostics_are_enabled(self):
        import time
        from unittest.mock import patch
        from core.source_dispatch import collect_source

        fields = (
            {"id": "first", "datatype": "integer", "unit": "1", "pointer": {}},
            {"id": "second", "datatype": "integer", "unit": "1", "pointer": {}},
        )
        job = make_job(device="test_device", source="test", reader="timed_test_reader", fields=fields)

        def reader(_locator, _settings, _fields):
            first = Metric(1, "1", "test")
            time.sleep(0.005)
            second = Metric(2, "1", "test")
            return {"first": first, "second": second}

        with patch("core.source_dispatch.get_source_reader", return_value=reader):
            timed = collect_source(job, {"_diagnostics_enabled": True})
            untimed = collect_source(job, {"_diagnostics_enabled": False})
        
        self.assertIsNotNone(timed["test_device.first"].duration_ms)
        if timed["test_device.second"].duration_ms:
            self.assertGreaterEqual(timed["test_device.second"].duration_ms, 4.0)
        self.assertIsNone(untimed["test_device.first"].duration_ms)
        self.assertIsNone(untimed["test_device.second"].duration_ms)


if __name__ == "__main__":
    unittest.main()
