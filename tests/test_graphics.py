import unittest
from unittest.mock import patch

from collectors import graphics


class GraphicsAcquisitionTests(unittest.TestCase):
    def test_vulkan_version_decode(self):
        raw = (1 << 22) | (3 << 12) | 280
        self.assertEqual(graphics._version_string(raw), "1.3.280")

    def test_vaapi_profile_parser(self):
        result = graphics._parse_vaapi(
            "Driver version: Mesa Gallium driver 25.0\n"
            "VAProfileH264Main : VAEntrypointVLD\n"
            "VAProfileHEVCMain : VAEntrypointEncSlice"
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["driver"], "Mesa Gallium driver 25.0")
        self.assertEqual(result["profiles"], [
            {"profile": "H264Main", "entrypoint": "VLD"},
            {"profile": "HEVCMain", "entrypoint": "EncSlice"},
        ])

    def test_ffmpeg_encoder_decoder_parser(self):
        output = """
 V..... h264_nvenc           NVIDIA NVENC H.264 encoder
 V..... hevc_nvenc           NVIDIA NVENC hevc encoder
 V..... h264                 H.264 decoder
"""
        self.assertEqual(graphics._parse_ffmpeg_list(output), ["h264_nvenc", "hevc_nvenc", "h264"])

    def test_pci_bus_id_normalization_matches_eight_digit_nvml_domains(self):
        self.assertEqual(graphics._normalize_pci_bus_id("00000000:01:00.0"), "0000:01:00.0")
        self.assertEqual(graphics._normalize_pci_bus_id(b"0000:01:00.0\x00"), "0000:01:00.0")

    def test_target_gpu_can_be_configured_without_nvml(self):
        self.assertEqual(graphics._target_gpu_pci({"gpu_pci_bus_id": "0000:01:00.0"}), "0000:01:00.0")

    def test_video_capabilities_parse_scheduler_captured_command_results(self):
        from collectors.graphics import _video_capabilities
        settings = {"_command_results": {
            "vaapi": {"returncode": 0, "stdout": "Driver version: Mesa 25.0\nVAProfileH264Main : VAEntrypointVLD\n", "stderr": ""},
            "ffmpeg_encoders": {"returncode": 0, "stdout": "", "stderr": " V..... h264_vaapi encoder\n"},
            "ffmpeg_decoders": {"returncode": 0, "stdout": "", "stderr": " V..... h264 decoder\n"},
        }}
        result = _video_capabilities(settings)
        self.assertTrue(result["vaapi"]["available"])
        self.assertEqual(result["vaapi"]["driver"], "Mesa 25.0")
        self.assertTrue(result["ffmpeg"]["available"])
        self.assertIn("h264_vaapi", result["ffmpeg"]["encoders"])

    def test_probe_dispatch_contains_acquisition_operations_not_metric_ids(self):
        with patch.object(graphics, "_vulkan_version", return_value={"available": True}) as probe:
            self.assertEqual(graphics.collect_graphics_probe("vulkan", {}), {"available": True})
        probe.assert_called_once_with()
        with self.assertRaises(ValueError):
            graphics.collect_graphics_probe("graphics.vulkan", {})


if __name__ == "__main__":
    unittest.main()
