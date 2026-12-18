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
