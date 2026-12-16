import ctypes
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from collectors import gpu
from collectors.readers.nvml_api import (_NvmlMemoryV2, _NvmlFanSpeedInfoV1, _NVML_MEMORY_V2_VERSION, _NVML_FAN_SPEED_INFO_V1_VERSION, _NVML)
from collectors.readers.nvapi_api import NVAPIAccess


class NVMLABITests(unittest.TestCase):
    def test_versioned_memory_and_fan_structures_match_expected_abi(self):
        self.assertEqual(ctypes.sizeof(_NvmlMemoryV2), 40)
        self.assertEqual(_NvmlMemoryV2.total.offset, 8)
        self.assertEqual(_NvmlMemoryV2.reserved.offset, 16)
        self.assertEqual(_NvmlMemoryV2.free.offset, 24)
        self.assertEqual(_NvmlMemoryV2.used.offset, 32)
        self.assertEqual(_NVML_MEMORY_V2_VERSION, 40 | (2 << 24))
        self.assertEqual(ctypes.sizeof(_NvmlFanSpeedInfoV1), 12)
        self.assertEqual(_NVML_FAN_SPEED_INFO_V1_VERSION, 12 | (1 << 24))


class NVAPIAccessTests(unittest.TestCase):
    REQUEST = {
        "thermal": {
            "v2": {"api_version": 2, "buffer_size": 168, "version": 168 | (2 << 16), "mask": 0xFF, "values_offset": 40, "sensor_count": 32},
            "v1": {"api_version": 1, "buffer_size": 60, "version": 60 | (1 << 16), "mask": 0x7, "values_offset": 40, "sensor_count": 3},
            "temperature": {"divisor": 256, "valid_range": [0, 150], "precision": 1},
        },
        "voltage": {"buffer_size": 76, "version": 76 | (1 << 16), "value_offset": 40, "divisor": 1_000_000, "valid_range": [0.1, 2.5], "precision": 3},
    }
    def test_decodes_32_channels_for_core_hotspot_and_vram_temperature(self):
        access = NVAPIAccess()
        access._initialized = True
        access._handles = [ctypes.c_void_p(1)]

        def thermal(_handle, buffer):
            self.assertEqual(len(buffer), 168)
            version, mask = struct.unpack_from("<II", buffer, 0)
            self.assertEqual(version, 168 | (2 << 16))
            self.assertEqual(mask, 0xFF)
            values = [37, 61, 42, 43, 44, 45, 41, 68] + [0] * 24
            ctypes.memmove(ctypes.addressof(buffer) + 40, struct.pack("<32i", *(v * 256 for v in values)), 128)
            return 0

        def voltage(_handle, buffer):
            ctypes.memmove(ctypes.addressof(buffer) + 40, struct.pack("<I", 925000), 4)
            return 0

        access._thermal_function = thermal
        access._voltage_function = voltage
        result = access.read(0, self.REQUEST)

        self.assertEqual(len(result["thermal"]["sensors"]), 32)
        self.assertEqual(result["thermal"]["sensors"][0], 37.0)
        self.assertEqual(result["thermal"]["sensors"][1], 61.0)
        self.assertEqual(result["thermal"]["sensors"][7], 68.0)
        self.assertEqual(result["voltage"]["core"], 0.925)
        self.assertTrue(result["availability"]["api"])
        self.assertTrue(result["availability"]["thermal_sensors"][7])
        self.assertTrue(result["availability"]["memory_temperature"])

    def test_falls_back_to_thermal_v1_when_v2_is_unavailable(self):
        access = NVAPIAccess()
        access._initialized = True
        access._handles = [ctypes.c_void_p(1)]
        calls = []

        def thermal(_handle, buffer):
            version, mask = struct.unpack_from("<II", buffer, 0)
            calls.append((version, mask))
            if version == (168 | (2 << 16)):
                return 1
            ctypes.memmove(ctypes.addressof(buffer) + 40, struct.pack("<iii", 38 * 256, 62 * 256, 49 * 256), 12)
            return 0

        access._thermal_function = thermal
        access._voltage_function = None
        result = access.read(0, self.REQUEST)
        self.assertEqual(calls, [(168 | (2 << 16), 0xFF), (60 | (1 << 16), 0x7)])
        self.assertEqual(result["thermal"]["sensors"], [38.0, 62.0, 49.0])
        self.assertTrue(result["availability"]["thermal_sensors"][1])
        self.assertFalse(result["availability"]["memory_temperature"])

    def test_rejects_implausible_sensor_values(self):
        spec = {"divisor": 256, "valid_range": [0, 150], "precision": 1}
        self.assertIsNone(NVAPIAccess._decode_temperature(0, spec))
        self.assertIsNone(NVAPIAccess._decode_temperature(-256, spec))
        self.assertIsNone(NVAPIAccess._decode_temperature(151 * 256, spec))
        self.assertEqual(NVAPIAccess._decode_temperature(42 * 256, spec), 42.0)


class GPUDeviceAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sys = self.root / "sys"
        self.device = self.sys / "devices/pci0000:00/0000:00:01.1/0000:01:00.0"
        self.device.mkdir(parents=True)
        (self.sys / "bus/pci/devices").mkdir(parents=True)
        (self.sys / "bus/pci/devices/0000:01:00.0").symlink_to(self.device)
        self.bridge = self.sys / "devices/pci0000:00/0000:00:01.1"
        self.bridge.mkdir(parents=True, exist_ok=True)
        (self.sys / "bus/pci/devices/0000:00:01.1").symlink_to(self.bridge)
        self.write(self.device / "vendor", "0x10de")
        self.write(self.device / "device", "0x2786")
        self.write(self.device / "subsystem_vendor", "0x1458")
        self.write(self.device / "subsystem_device", "0x40ee")
        self.write(self.device / "class", "0x030000")
        self.write(self.device / "revision", "0xa1")
        self.write(self.device / "numa_node", "-1")
        self.write(self.device / "current_link_speed", "2.5 GT/s PCIe")
        self.write(self.device / "current_link_width", "16")
        self.write(self.device / "max_link_speed", "16.0 GT/s PCIe")
        self.write(self.device / "max_link_width", "16")
        self.write(self.device / "power_state", "D0")
        self.write(self.device / "enable", "1")
        self.write(self.bridge / "vendor", "0x1022")
        self.write(self.bridge / "device", "0x14db")
        self.write(self.bridge / "current_link_speed", "2.5 GT/s PCIe")
        self.write(self.bridge / "current_link_width", "16")
        self.write(self.bridge / "max_link_speed", "8.0 GT/s PCIe")
        self.write(self.bridge / "max_link_width", "16")
        self.collector = gpu.GPUDeviceAccess(self.sys)

    def tearDown(self):
        self.collector.close()
        self.temp.cleanup()

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def test_rejects_invalid_device_selection_settings(self):
        from collectors.readers._shared import gpu_access
        with self.assertRaisesRegex(ValueError, "gpu_index"):
            gpu_access({"gpu_index": -1}, {"sys_root": str(self.sys)})
        with self.assertRaisesRegex(ValueError, "pci_bus_id"):
            gpu_access({"pci_bus_id": "not-a-bdf"}, {"sys_root": str(self.sys)})

    def test_bus_id_normalization(self):
        self.assertEqual(gpu._normalize_bus_id("00000000:01:00.0"), "0000:01:00.0")
        self.assertEqual(gpu._normalize_bus_id(b"0000:01:00.0\x00"), "0000:01:00.0")

    def test_hwmon_sensor_catalogue_preserves_labels_and_units(self):
        hwmon = self.device / "hwmon/hwmon0"
        hwmon.mkdir(parents=True)
        self.write(hwmon / "name", "nvidia")
        self.write(hwmon / "temp1_label", "GPU Core")
        self.write(hwmon / "temp1_input", "42500")
        self.write(hwmon / "fan1_input", "1200")
        self.write(hwmon / "power1_average", "12500000")
        values = self.collector.hwmon_readings("0000:01:00.0")
        self.assertEqual(values["nvidia.GPU Core"], {"value": 42.5, "unit": "°C"})
        self.assertEqual(values["nvidia.fan1_input"], {"value": 1200, "unit": "RPM"})
        self.assertEqual(values["nvidia.power1_average"], {"value": 12.5, "unit": "W"})

    def test_nvml_reader_executes_only_configured_operations_and_scales_in_reader(self):
        from collectors.readers.nvml import read_nvml
        handle = object()
        class FakeAccess:
            gpu_index = 0
            pci_bus_id = None
        fields = (
            {"id": "gpu_name", "datatype": "text", "pointer": {"operation": {"kind": "cached", "member": "name"}}},
            {"id": "gpu_power_w", "datatype": "number", "pointer": {"operation": {"kind": "device_call", "function": "nvmlDeviceGetPowerUsage"}, "scale": 0.001}},
        )
        with patch("collectors.readers.nvml.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvml._NVML.device", return_value=(handle, {"name": "RTX 4070"})), \
             patch("collectors.readers.nvml._execute", side_effect=["RTX 4070", 5808]) as execute:
            values = read_nvml({}, {}, fields)
        self.assertEqual(values["gpu_name"].value, "RTX 4070")
        self.assertEqual(values["gpu_power_w"].value, 5.808)
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(execute.call_args_list[1].args[0]["function"], "nvmlDeviceGetPowerUsage")

    def test_nvml_reader_uses_configured_special_operation_for_memory(self):
        from collectors.readers.nvml import read_nvml
        handle = object()
        class FakeAccess:
            gpu_index = 0
            pci_bus_id = None
        field = {"id": "vram_reserved", "datatype": "integer",
                 "pointer": {"operation": {"kind": "memory_info", "member": "reserved"}}}
        with patch("collectors.readers.nvml.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvml._NVML.device", return_value=(handle, {})), \
             patch("collectors.readers.nvml._execute", return_value=1048576) as execute:
            values = read_nvml({}, {}, (field,))
        self.assertEqual(values["vram_reserved"].value, 1048576)
        self.assertEqual(execute.call_args.args[0], {"kind": "memory_info", "member": "reserved"})

    def test_gpu_temperature_metrics_use_only_validated_nvapi_channels(self):
        import json
        config_path = Path(__file__).parents[1] / "config/devices/gpu.json"
        config = json.loads(config_path.read_text())
        nvml_fields = {
            field["id"]
            for tier in config["sources"]["nvml"]["tiers"].values()
            for field in tier["fields"]
        }
        nvapi_fields = {
            field["id"]: field
            for field in config["sources"]["nvapi"]["tiers"]["realtime"]["fields"]
        }
        self.assertNotIn("temperature_c", nvml_fields)
        self.assertEqual(nvapi_fields["temperature_c"]["pointer"]["index"], 0)
        self.assertEqual(nvapi_fields["hotspot_temperature_c"]["pointer"]["index"], 1)
        self.assertEqual(nvapi_fields["memory_temperature_c"]["pointer"]["index"], 7)
        self.assertEqual(nvapi_fields["temperature_c"]["datatype"], "number")
        self.assertFalse(any(name.startswith("memory_chip_") for name in nvapi_fields))
        self.assertFalse(any(name.startswith("sensor_status.memory_chip_") for name in nvapi_fields))

    def test_nvapi_reader_resolves_configured_paths_without_metric_catalogue(self):
        from collectors.readers.nvapi import read_nvapi
        class FakeAccess:
            nvapi_index = 0
        fields = ({"id": "memory_temperature_c", "datatype": "number",
                   "pointer": {"path": "thermal.sensors", "index": 7}},)
        readings = {"thermal": {"sensors": [39.0, 45.0, 42.0, 43.0, 44.0, 45.0, 41.0, 44.0]}}
        with patch("collectors.readers.nvapi.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvapi._NVAPI.read", return_value=readings):
            values = read_nvapi({}, {"request": {"thermal": {}}}, fields)
        self.assertEqual(values["memory_temperature_c"].value, 44.0)

    def test_hwmon_reader_uses_discovered_source_readings(self):
        from collectors.readers.gpu_hwmon_sysfs import read_gpu_hwmon_sysfs
        inventory = {"nvidia.GPU Core": {"value": 42.5, "unit": "°C"}}
        fields = ({"id": "sensor_inventory", "datatype": "json", "pointer": {"query": "inventory"}},)
        with patch("collectors.readers.gpu_hwmon_sysfs.gpu_access", return_value=self.collector), \
             patch.object(self.collector, "hwmon_readings", return_value=inventory):
            values = read_gpu_hwmon_sysfs({"pci_bus_id": "0000:01:00.0"}, {}, fields)
        self.assertEqual(values["sensor_inventory"].value, inventory)

    def test_throttle_reasons_use_event_api_and_return_human_readable_labels(self):
        handle = object()
        fake_pynvml = SimpleNamespace(
            nvmlClocksEventReasonGpuIdle=0x1,
            nvmlClocksEventReasonApplicationsClocksSetting=0x2,
            nvmlClocksEventReasonSwPowerCap=0x4,
            nvmlClocksEventReasonHwSlowdown=0x8,
            nvmlClocksEventReasonSyncBoost=0x10,
            nvmlClocksEventReasonSwThermalSlowdown=0x20,
            nvmlClocksEventReasonHwThermalSlowdown=0x40,
            nvmlClocksEventReasonHwPowerBrakeSlowdown=0x80,
            nvmlClocksEventReasonDisplayClockSetting=0x100,
            nvmlClocksThrottleReasonBoardLimit=0x200,
            nvmlClocksThrottleReasonReliability=0x400,
            nvmlClocksThrottleReasonAll=0x7fffffff,
        )
        with patch("collectors.readers.nvml_api.pynvml", fake_pynvml), \
             patch.object(_NVML, "query", return_value=0x1):
            self.assertEqual(_NVML.throttle_reasons(handle, "nvmlDeviceGetCurrentClocksEventReasons", [{"constant": "nvmlClocksEventReasonGpuIdle", "label": "GPU Idle"}]), ["GPU Idle"])
        with patch("collectors.readers.nvml_api.pynvml", fake_pynvml), \
             patch.object(_NVML, "query", return_value=0):
            self.assertEqual(_NVML.throttle_reasons(handle, "nvmlDeviceGetCurrentClocksEventReasons", [{"constant": "nvmlClocksEventReasonGpuIdle", "label": "GPU Idle"}]), ["None"])

    def test_throttle_reasons_preserve_unknown_bits_without_generic_all_flag(self):
        handle = object()
        fake_pynvml = SimpleNamespace(nvmlClocksEventReasonGpuIdle=0x1)
        with patch("collectors.readers.nvml_api.pynvml", fake_pynvml), \
             patch.object(_NVML, "query", return_value=0x5):
            self.assertEqual(_NVML.throttle_reasons(handle, "nvmlDeviceGetCurrentClocksEventReasons", [{"constant": "nvmlClocksEventReasonGpuIdle", "label": "GPU Idle"}]), ["GPU Idle", "Unknown (0x4)"])



if __name__ == "__main__":
    unittest.main()
