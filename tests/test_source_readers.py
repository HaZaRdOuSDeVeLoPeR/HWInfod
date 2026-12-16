import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from typing import Any

from core.models import Metric, SourceJobSpec
from core.source_dispatch import collect_source
from collectors.readers import close_readers
from collectors.readers.block_sysfs import read_block_sysfs
from collectors.readers.nvme_sysfs import read_nvme_sysfs
from collectors.readers.nvme_hwmon_sysfs import read_nvme_hwmon_sysfs
from collectors.readers.nvme_admin import read_nvme_admin
from collectors.readers.pci_sysfs import read_pci_sysfs


class SourceReaderTests(unittest.TestCase):
    def tearDown(self):
        close_readers()

    @staticmethod
    def write(path: Path, value: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def make_nvme_fixture(self, root: Path):
        sys_root = root / "sys"
        controller = sys_root / "devices/pci0000:00/0000:00:01.0/nvme/nvme0"
        controller.mkdir(parents=True)
        (sys_root / "class/nvme").mkdir(parents=True)
        (sys_root / "class/nvme/nvme0").symlink_to(controller)
        for name, value in {
            "model": "XPG GAMMIX S60", "serial": "TESTSERIAL",
            "firmware_rev": "ELFMH0.1", "state": "live",
            "transport": "pcie", "address": "0000:01:00.0",
        }.items():
            self.write(controller / name, value)
        namespace = sys_root / "devices/virtual/block/nvme0n1"
        (namespace / "queue").mkdir(parents=True)
        (sys_root / "class/block").mkdir(parents=True)
        (sys_root / "class/block/nvme0n1").symlink_to(namespace)
        self.write(namespace / "size", "2000409264")
        self.write(namespace / "stat", "10 2 100 30 20 3 200 40 1 50 60 4 5 600 70 8 90")
        for name, value in {
            "logical_block_size": "512", "physical_block_size": "4096",
            "minimum_io_size": "4096", "optimal_io_size": "0",
        }.items():
            self.write(namespace / "queue" / name, value)
        hwmon = controller / "hwmon/hwmon0"
        self.write(hwmon / "name", "nvme")
        self.write(hwmon / "temp1_input", "47850")
        self.write(hwmon / "temp1_label", "Composite")
        self.write(hwmon / "temp2_input", "49000")
        self.write(hwmon / "temp2_label", "Sensor 1")
        return sys_root, controller, namespace

    def test_nvme_controller_reader_uses_controller_sysfs_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root, _, _ = self.make_nvme_fixture(Path(tmp))
            fields = (
                {"id": "*.product_label", "datatype": "text", "pointer": {"path": "model"}},
                {"id": "*.firmware_label", "datatype": "text", "pointer": {"path": "firmware_rev"}},
            )
            values = read_nvme_sysfs({}, {"sys_root": str(sys_root)}, fields)
            self.assertEqual(values["nvme0.product_label"].value, "XPG GAMMIX S60")
            self.assertEqual(values["nvme0.firmware_label"].value, "ELFMH0.1")

    def test_block_reader_preserves_sector_conversion_and_namespace_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root, _, _ = self.make_nvme_fixture(Path(tmp))
            fields = (
                {"id": "*.namespace_number", "datatype": "integer", "pointer": {"path": "@namespace_id", "scope": "namespace", "transform": "identity"}},
                {"id": "*.capacity_raw_bytes", "datatype": "integer", "pointer": {"path": "size", "scope": "namespace", "transform": "sectors_512_to_bytes"}},
                {"id": "*.logical_block_bytes", "datatype": "integer", "pointer": {"path": "queue/logical_block_size", "scope": "namespace", "transform": "identity"}},
                {"id": "*.read_operations", "datatype": "integer", "pointer": {"path": "stat", "scope": "io", "stat_field": "reads_completed", "transform": "identity"}},
                {"id": "*.read_volume_bytes", "datatype": "integer", "pointer": {"path": "stat", "scope": "io", "stat_field": "sectors_read", "transform": "sectors_512_to_bytes"}},
                {"id": "*.read_rate_bytes_per_second", "datatype": "number", "pointer": {"path": "stat", "scope": "io", "stat_field": "sectors_read", "transform": "delta_sectors_512_to_bytes_per_second"}},
                {"id": "*.busy_percent", "datatype": "number", "pointer": {"path": "stat", "scope": "io", "stat_field": "io_time_ms", "transform": "delta_io_time_to_percent"}},
            )
            values = read_block_sysfs({}, {"sys_root": str(sys_root)}, fields)
            self.assertEqual(values["nvme0n1.namespace_number"].value, 1)
            self.assertEqual(values["nvme0n1.capacity_raw_bytes"].value, 2000409264 * 512)
            self.assertEqual(values["nvme0n1.logical_block_bytes"].value, 512)
            self.assertEqual(values["nvme0n1.read_operations"].value, 10)
            self.assertEqual(values["nvme0n1.read_volume_bytes"].value, 100 * 512)
            import time
            time.sleep(0.01)
            self.write(sys_root / "devices/virtual/block/nvme0n1/stat", "11 2 200 35 21 3 300 45 1 70 80 4 6 620 90 9 100")
            updated: Any = read_block_sysfs({}, {"sys_root": str(sys_root)}, fields)
            self.assertGreater(updated["nvme0n1.read_rate_bytes_per_second"].value, 0)
            self.assertGreaterEqual(updated["nvme0n1.busy_percent"].value, 0)

    def test_nvme_hwmon_reader_preserves_labelled_temperature_sensors(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root, _, _ = self.make_nvme_fixture(Path(tmp))
            fields = (
                {"id": "*.primary_thermal_reading", "datatype": "number", "pointer": {"chip_name": "nvme", "label": "Composite", "input": "temp1_input", "scale": 0.001}},
                {"id": "*.secondary_thermal_reading", "datatype": "number", "pointer": {"chip_name": "nvme", "label": "Sensor 1", "input": "temp2_input", "scale": 0.001}},
            )
            values = read_nvme_hwmon_sysfs({}, {"sys_root": str(sys_root)}, fields)
            self.assertEqual(values["nvme0.primary_thermal_reading"].value, 47.85)
            self.assertEqual(values["nvme0.secondary_thermal_reading"].value, 49.0)

    def test_nvme_admin_reader_exposes_selected_smart_health_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root, _, _ = self.make_nvme_fixture(Path(tmp))
            fields = (
                {"id": "*.smart_temperature_alias", "datatype": "number", "pointer": {"offset": 1, "encoding": "uint16_le", "transform": "kelvin_to_celsius"}},
                {"id": "*.written_bytes_alias", "datatype": "integer", "pointer": {"offset": 48, "encoding": "uint128_le", "transform": "data_units_bytes"}},
            )
            raw = bytearray(512)
            raw[1:3] = (321).to_bytes(2, "little")
            raw[48:64] = (10).to_bytes(16, "little")
            request = {"ioctl_request": 0xC0484E41, "command_size": 72, "data_length": 512,
                       "opcode": 2, "namespace_id": 0xFFFFFFFF, "log_page_id": 2,
                       "cdw10_offset": 40, "result_offset": 68,
                       "encodings": {"uint8": 1, "uint16_le": 2, "uint128_le": 16},
                       "transforms": {"kelvin_to_celsius": {"type": "kelvin_to_celsius", "offset": 273.15, "null_value": 0, "valid_range": [-273.15, 300], "precision": 2},
                                      "data_units_bytes": {"type": "nvme_data_units", "bytes_per_unit": 512000, "divisor": 1}}}
            with patch("collectors.readers.nvme_admin._read_controller_log", return_value=bytes(raw)):
                values = read_nvme_admin({}, {"sys_root": str(sys_root), "dev_root": str(Path(tmp) / "dev"), "request": request}, fields)
            self.assertEqual(values["nvme0.smart_temperature_alias"].value, 47.85)
            self.assertEqual(values["nvme0.written_bytes_alias"].value, 5120000)

    def test_nvme_admin_reader_rejects_implausible_composite_temperature(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root, _, _ = self.make_nvme_fixture(Path(tmp))
            field = {"id": "*.temperature_alias", "datatype": "number", "pointer": {
                "offset": 1, "encoding": "uint16_le", "transform": "kelvin_to_celsius"}}
            raw = bytearray(512)
            raw[1:3] = (1000).to_bytes(2, "little")
            request = {"ioctl_request": 0xC0484E41, "command_size": 72, "data_length": 512,
                       "opcode": 2, "namespace_id": 0xFFFFFFFF, "log_page_id": 2,
                       "cdw10_offset": 40, "result_offset": 68,
                       "encodings": {"uint8": 1, "uint16_le": 2, "uint128_le": 16},
                       "transforms": {"kelvin_to_celsius": {"type": "kelvin_to_celsius", "offset": 273.15, "null_value": 0, "valid_range": [-273.15, 300], "precision": 2}}}
            with patch("collectors.readers.nvme_admin._read_controller_log", return_value=bytes(raw)):
                values = read_nvme_admin({}, {"sys_root": str(sys_root), "request": request}, (field,))
            self.assertIsNone(values["nvme0.temperature_alias"].value)

    def test_pci_reader_reads_endpoint_and_upstream_bridge_attributes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            endpoint = sys_root / "devices/pci0000:00/0000:00:01.1/0000:01:00.0"
            bridge = sys_root / "devices/pci0000:00/0000:00:01.1"
            endpoint.mkdir(parents=True)
            bridge.mkdir(parents=True, exist_ok=True)
            (sys_root / "bus/pci/devices").mkdir(parents=True)
            (sys_root / "bus/pci/devices/0000:01:00.0").symlink_to(endpoint)
            for path, value in ((endpoint / "vendor", "0x10de"), (endpoint / "device", "0x2786"),
                                (bridge / "vendor", "0x1022"), (bridge / "device", "0x14db")):
                self.write(path, value)
            fields = (
                {"id": "pcie.vendor_id", "datatype": "text", "pointer": {"scope": "endpoint", "path": "vendor"}},
                {"id": "pcie.upstream_bridge.vendor_id", "datatype": "text", "pointer": {"scope": "upstream_bridge", "path": "vendor"}},
            )
            with patch("collectors.readers.nvml_api._NVML.device", return_value=None):
                values = read_pci_sysfs({"pci_bus_id": "0000:01:00.0"}, {"sys_root": str(sys_root)}, fields)
            self.assertEqual(values["pcie.vendor_id"].value, "0x10de")
            self.assertEqual(values["pcie.upstream_bridge.vendor_id"].value, "0x1022")


    def test_nvml_reader_uses_configured_field_ids_and_operations(self):
        from collectors.readers.nvml import read_nvml
        class FakeAccess:
            gpu_index = 0
            pci_bus_id = None
        fields = (
            {"id": "identity_label", "datatype": "text", "pointer": {"operation": {"kind": "cached", "member": "name"}}},
            {"id": "thermal_reading", "datatype": "number", "pointer": {"operation": {"kind": "device_call", "function": "nvmlDeviceGetTemperature", "args": [{"constant": "NVML_TEMPERATURE_GPU"}]}}},
        )
        with patch("collectors.readers.nvml.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvml._NVML.device", return_value=(object(), {"name": "RTX 4070"})), \
             patch("collectors.readers.nvml._execute", side_effect=["RTX 4070", 48]):
            values = read_nvml({}, {}, fields)
        self.assertEqual(values["identity_label"].value, "RTX 4070")
        self.assertEqual(values["thermal_reading"].value, 48)
        self.assertNotIn("gpu.name", values)

    def test_nvml_reader_applies_configured_scale_and_keeps_output_identity_configured(self):
        from collectors.readers.nvml import read_nvml
        class FakeAccess:
            gpu_index = 0
            pci_bus_id = None
        field = {"id": "board_power", "datatype": "number",
                 "pointer": {"operation": {"kind": "device_call", "function": "nvmlDeviceGetPowerUsage"}, "scale": 0.001}}
        with patch("collectors.readers.nvml.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvml._NVML.device", return_value=(object(), {})), \
             patch("collectors.readers.nvml._execute", return_value=5808):
            values = read_nvml({}, {}, (field,))
        self.assertEqual(values["board_power"].value, 5.808)
        self.assertEqual(set(values), {"board_power"})

    def test_nvml_reader_requires_configured_operation(self):
        from collectors.readers.nvml import read_nvml
        class FakeAccess:
            gpu_index = 0
            pci_bus_id = None
        field = {"id": "board_power", "datatype": "number", "pointer": {"query": "device.power_usage_mw"}}
        with patch("collectors.readers.nvml.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvml._NVML.device", return_value=(object(), {})):
            with self.assertRaisesRegex(ValueError, "configured operation"):
                read_nvml({}, {}, (field,))

    def test_nvapi_reader_resolves_configured_array_element_to_configured_id(self):
        from collectors.readers.nvapi import read_nvapi
        class FakeAccess:
            nvapi_index = 0
        field = {"id": "vram_sensor_b", "datatype": "number",
                 "pointer": {"path": "thermal.sensors", "index": 1}}
        with patch("collectors.readers.nvapi.gpu_access", return_value=FakeAccess()), \
             patch("collectors.readers.nvapi._NVAPI.read", return_value={"thermal": {"sensors": [45.0, 46.0, 47.0]}}):
            values = read_nvapi({}, {"request": {"thermal": {}}}, (field,))
        self.assertEqual(values["vram_sensor_b"].value, 46.0)
        self.assertEqual(set(values), {"vram_sensor_b"})

    def test_gpu_hwmon_reader_applies_configured_inventory_transforms(self):
        from collectors.readers.gpu_hwmon_sysfs import read_gpu_hwmon_sysfs
        inventory = {"nvidia.GPU Core": {"value": 42.5, "unit": "°C"}}
        class FakeAccess:
            pci_bus_id = "0000:01:00.0"
            gpu_index = 0
            def hwmon_readings(self, bus_id):
                return inventory
        fields = (
            {"id": "detected_sensors", "datatype": "json", "pointer": {"query": "inventory", "transform": "identity"}},
            {"id": "sensor_total", "datatype": "integer", "pointer": {"query": "inventory", "transform": "count"}},
            {"id": "sensor_presence", "datatype": "boolean", "pointer": {"query": "inventory", "transform": "available"}},
        )
        with patch("collectors.readers.gpu_hwmon_sysfs.gpu_access", return_value=FakeAccess()):
            values = read_gpu_hwmon_sysfs({}, {}, fields)
        self.assertEqual(values["detected_sensors"].value, inventory)
        self.assertEqual(values["sensor_total"].value, 1)
        self.assertTrue(values["sensor_presence"].value)

    def test_generic_dispatch_uses_configured_human_readable_unit(self):
        job = SourceJobSpec(
            device="gpu", source="nvapi", tier="realtime", reader="nvapi",
            interval_ms=1000, timeout_ms=1000, execution="thread", priority=10,
            locator={}, settings={}, fields=({
                "id": "hotspot_temperature_c", "datatype": "number",
                "pointer": {"path": "hotspot_temp_c"}, "unit": "°C",
            },),
        )
        with patch("core.source_dispatch.get_source_reader", return_value=lambda *_: {
            "hotspot_temperature_c": Metric(50.0, "", "nvapi"),
        }):
            values = collect_source(job, {})
        self.assertEqual(values["gpu.hotspot_temperature_c"].value, 50.0)
        self.assertEqual(values["gpu.hotspot_temperature_c"].unit, "°C")

    def test_generic_dispatch_expands_dynamic_field_patterns_without_tier_in_metric_name(self):
        job = SourceJobSpec(
            device="disk", source="block_sysfs", tier="realtime", reader="block_sysfs",
            interval_ms=1000, timeout_ms=1000, execution="thread", priority=10,
            locator={}, settings={}, fields=({
                "id": "*.read_bytes", "datatype": "integer",
                "pointer": {"path": "stat", "scope": "io", "stat_field": "sectors_read", "transform": "sectors_512_to_bytes"},
                "unit": "B",
            },),
        )
        with patch("core.source_dispatch.get_source_reader", return_value=lambda *_: {
            "nvme0n1.read_bytes": Metric(512, "", "block_sysfs"),
            "nvme1n1.read_bytes": Metric(1024, "", "block_sysfs"),
        }):
            from core.source_dispatch import collect_source
            values = collect_source(job, {})
        self.assertEqual(set(values), {"disk.nvme0n1.read_bytes", "disk.nvme1n1.read_bytes"})
        self.assertEqual(values["disk.nvme0n1.read_bytes"].unit, "B")
        self.assertNotIn("realtime", " ".join(values))


if __name__ == "__main__":
    unittest.main()

class HwmonSysfsReaderTests(unittest.TestCase):
    def tearDown(self):
        close_readers()

    @staticmethod
    def write(path: Path, value: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def test_reads_configured_attribute_without_chip_specific_logic(self):
        from collectors.readers.hwmon_sysfs import read_hwmon_sysfs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sys"
            chip = root / "class/hwmon/hwmon7"
            self.write(chip / "name", "nct6687")
            self.write(chip / "in3_input", "612")
            self.write(chip / "in3_label", "DRAM")
            fields = ({
                "id": "voltage.dram_rail_v", "datatype": "number", "unit": "V",
                "pointer": {
                    "operation": "attribute", "chip_names": ["nct6687", "nct6683"],
                    "attribute": "in3_input", "expected_label": "DRAM", "scale": 0.002,
                    "round": 3,
                },
            },)
            result = read_hwmon_sysfs({}, {"sys_root": str(root)}, fields)
            self.assertEqual(result["voltage.dram_rail_v"].value, 1.224)
            self.assertEqual(result["voltage.dram_rail_v"].unit, "V")

    def test_label_mismatch_returns_unavailable(self):
        from collectors.readers.hwmon_sysfs import read_hwmon_sysfs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sys"
            chip = root / "class/hwmon/hwmon0"
            self.write(chip / "name", "nct6687")
            self.write(chip / "in3_input", "612")
            self.write(chip / "in3_label", "VTT")
            fields = ({
                "id": "voltage.dram_rail_v", "datatype": "number", "unit": "V",
                "pointer": {
                    "operation": "attribute", "chip_names": ["nct6687"],
                    "attribute": "in3_input", "expected_label": "DRAM", "scale": 0.002,
                },
            },)
            result = read_hwmon_sysfs({}, {"sys_root": str(root)}, fields)
            self.assertIsNone(result["voltage.dram_rail_v"].value)

    def test_dynamic_temperature_discovery_expands_configured_field(self):
        from collectors.readers.hwmon_sysfs import read_hwmon_sysfs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sys"
            for chip_name, device_name, value in (
                ("mt7921_phy0", "0000:0d:00.0", "42000"),
                ("r8169", "0000:0c:00.0", "51000"),
            ):
                chip = root / "class/hwmon" / ("hwmon" + str(len(list((root / "class/hwmon").glob("hwmon*")))))
                self.write(chip / "name", chip_name)
                self.write(chip / "temp1_input", value)
                self.write(chip / "temp1_label", "Temperature")
                device = root / "devices" / device_name
                device.mkdir(parents=True, exist_ok=True)
                (chip / "device").symlink_to(device)
            fields = ({
                "id": "sensors.*.temperature_c", "datatype": "number", "unit": "°C",
                "pointer": {
                    "operation": "discover_attributes", "chip_names": ["mt7921_phy0", "r8169"],
                    "attribute_glob": "temp*_input", "scale": 0.001,
                    "instance": "{chip}_{attribute}",
                },
            },)
            result = read_hwmon_sysfs({}, {"sys_root": str(root)}, fields)
            self.assertEqual(result["sensors.mt7921_phy0_temp1.temperature_c"].value, 42.0)
            self.assertEqual(result["sensors.r8169_temp1.temperature_c"].value, 51.0)

class LinuxDeviceFilesReaderTests(unittest.TestCase):
    @staticmethod
    def _write(path: Path, value: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def test_read_operation_uses_configured_path_type_and_transform(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "sys/devices/example/value", "1250\n")
            field = {"id": "board.voltage", "datatype": "number", "unit": "V",
                     "pointer": {"root": "sys", "path": "devices/example/value",
                                 "value_type": "float", "scale": 0.001, "round": 3}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result["board.voltage"].value, 1.25)
            self.assertEqual(result["board.voltage"].unit, "V")

    def test_key_value_operation_supports_procfs_units(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/meminfo", "MemTotal: 16384 kB\nMemFree: 4096 kB\n")
            field = {"id": "ram.total", "datatype": "integer", "unit": "B",
                     "pointer": {"root": "proc", "path": "meminfo", "operation": "key_value",
                                 "key": "MemTotal", "separator": ":", "value_type": "integer",
                                 "suffix_index": 1, "suffix_multipliers": {"kB": 1024}}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(result["ram.total"].value, 16_777_216)

    def test_key_value_text_preserves_multiword_payload_by_default(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/cpuinfo", "model name\t: AMD Ryzen 5 7600X 6-Core Processor\n")
            field = {"id": "cpu.model", "datatype": "text",
                     "pointer": {"root": "proc", "path": "cpuinfo", "operation": "key_value",
                                 "key": "model name", "separator": ":", "value_type": "text"}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(result["cpu.model"].value, "AMD Ryzen 5 7600X 6-Core Processor")

    def test_key_value_text_can_still_select_an_explicit_token(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/example", "identity: Vendor Model Revision\n")
            field = {"id": "identity.first_token", "datatype": "text",
                     "pointer": {"root": "proc", "path": "example", "operation": "key_value",
                                 "key": "identity", "separator": ":", "value_type": "text",
                                 "value_index": 0}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(result["identity.first_token"].value, "Vendor")

    def test_key_value_integer_with_suffix_preserves_integer_datatype(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/meminfo", "MemTotal: 16384 kB\n")
            field = {"id": "ram.total_bytes", "datatype": "integer", "unit": "B",
                     "pointer": {"root": "proc", "path": "meminfo", "operation": "key_value",
                                 "key": "MemTotal", "value_type": "integer",
                                 "suffix_index": 1, "suffix_multipliers": {"kB": 1024}}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            value = result["ram.total_bytes"].value
            self.assertEqual(value, 16_777_216)
            self.assertIsInstance(value, int)

    def test_explicit_fractional_transform_still_returns_float(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "sys/devices/example/value", "1250\n")
            field = {"id": "board.voltage", "datatype": "number", "unit": "V",
                     "pointer": {"root": "sys", "path": "devices/example/value",
                                 "value_type": "integer", "scale": 0.001}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result["board.voltage"].value, 1.25)
            self.assertIsInstance(result["board.voltage"].value, float)

    def test_glob_count_accepts_bracket_character_classes(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sys/devices/system/cpu/cpu0").mkdir(parents=True)
            (root / "sys/devices/system/cpu/cpu1").mkdir(parents=True)
            (root / "sys/devices/system/cpu/cpufreq").mkdir(parents=True)
            field = {"id": "topology.logical_cpus", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "sys", "operation": "glob_count",
                                 "pattern": "devices/system/cpu/cpu[0-9]*",
                                 "entry_type": "directory"}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result["topology.logical_cpus"].value, 2)

    def test_glob_pattern_rejects_unmatched_character_class(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            field = {"id": "topology.logical_cpus", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "sys", "operation": "glob_count",
                                 "pattern": "devices/system/cpu/cpu[0-9*",
                                 "entry_type": "directory"}}
            with self.assertRaisesRegex(ValueError, "invalid glob pattern"):
                read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))

    def test_key_value_operation_supports_whitespace_delimited_files(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/vmstat", "pgfault 12345\npgmajfault 12\n")
            field = {"id": "vm.pgfault", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "proc", "path": "vmstat", "operation": "key_value",
                                 "key": "pgfault", "separator": " ", "value_type": "integer"}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(result["vm.pgfault"].value, 12345)

    def test_named_record_operation_reads_configured_record_and_key(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/pressure/memory",
                        "some avg10=0.12 avg60=0.10 avg300=0.08 total=1234\n"
                        "full avg10=0.02 avg60=0.01 avg300=0.01 total=234\n")
            field = {"id": "memory.pressure.some.avg10", "datatype": "number", "unit": "%",
                     "pointer": {"root": "proc", "path": "pressure/memory", "operation": "named_record",
                                 "record": "some", "key": "avg10", "value_type": "float", "round": 2}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(result[field["id"]].value, 0.12)

    def test_glob_operation_expands_configured_instance_without_metric_knowledge(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "3500000\n")
            self._write(root / "sys/devices/system/cpu/cpu4/cpufreq/scaling_cur_freq", "4200000\n")
            field = {"id": "frequency.cpu_*.khz", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "sys", "operation": "glob",
                                 "pattern": "devices/system/cpu/cpu*/cpufreq/scaling_cur_freq",
                                 "instance_from": "relative_path",
                                 "instance_regex": r"cpu([0-9]+)/cpufreq/scaling_cur_freq",
                                 "value_type": "integer"}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result["frequency.cpu_0.khz"].value, 3500000)
            self.assertEqual(result["frequency.cpu_4.khz"].value, 4200000)

    def test_glob_aggregate_applies_configured_transform_and_reduction(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "sys/devices/system/cpu"
            self._write(base / "cpu0/cpufreq/scaling_cur_freq", "3000000\n")
            self._write(base / "cpu1/cpufreq/scaling_cur_freq", "4000000\n")
            self._write(base / "cpu2/cpufreq/scaling_cur_freq", "5000000\n")
            fields = (
                {"id": "frequency.mean_mhz", "datatype": "number", "unit": "MHz",
                 "pointer": {"root": "sys", "operation": "glob_aggregate",
                             "pattern": "devices/system/cpu/cpu*/cpufreq/scaling_cur_freq",
                             "value_type": "integer", "aggregate": "mean", "scale": 0.001, "round": 3}},
                {"id": "frequency.minimum_mhz", "datatype": "number", "unit": "MHz",
                 "pointer": {"root": "sys", "operation": "glob_aggregate",
                             "pattern": "devices/system/cpu/cpu*/cpufreq/scaling_cur_freq",
                             "value_type": "integer", "aggregate": "min", "scale": 0.001}},
                {"id": "frequency.maximum_mhz", "datatype": "number", "unit": "MHz",
                 "pointer": {"root": "sys", "operation": "glob_aggregate",
                             "pattern": "devices/system/cpu/cpu*/cpufreq/scaling_cur_freq",
                             "value_type": "integer", "aggregate": "max", "scale": 0.001}},
            )
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, fields)
            self.assertEqual(result["frequency.mean_mhz"].value, 4000.0)
            self.assertEqual(result["frequency.minimum_mhz"].value, 3000.0)
            self.assertEqual(result["frequency.maximum_mhz"].value, 5000.0)

    def test_glob_aggregate_returns_unavailable_when_no_values_match(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            field = {"id": "frequency.mean_mhz", "datatype": "number", "unit": "MHz",
                     "pointer": {"root": "sys", "operation": "glob_aggregate",
                                 "pattern": "devices/system/cpu/cpu*/cpufreq/scaling_cur_freq",
                                 "value_type": "integer", "aggregate": "mean"}}
            result = read_linux_device_files({}, {"sys_root": tmp}, (field,))
            self.assertIsNone(result["frequency.mean_mhz"].value)

    def test_read_operation_rejects_paths_outside_configured_root(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        field = {"id": "bad.path", "datatype": "text",
                 "pointer": {"root": "sys", "path": "../etc/passwd", "value_type": "text"}}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "path escapes configured root"):
                read_linux_device_files({}, {"sys_root": tmp}, (field,))

    def test_integer_parser_accepts_decimal_values_with_leading_zeroes(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "sys/example/value", "00042\n")
            field = {"id": "example.value", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "sys", "path": "example/value", "value_type": "integer"}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result[field["id"]].value, 42)

    def test_range_list_count_merges_overlapping_ranges(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "sys/devices/system/cpu/online", "0-3,2-5,8,10-11\n")
            field = {"id": "topology.online_count", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "sys", "path": "devices/system/cpu/online",
                                 "operation": "range_list_count"}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result[field["id"]].value, 9)

    def test_unique_count_counts_distinct_values_from_glob(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "sys/devices/system/cpu"
            for cpu, core in ((0, 0), (1, 0), (2, 1), (3, 1)):
                self._write(base / f"cpu{cpu}/topology/core_cpus_list", f"{core * 2}-{core * 2 + 1}\n")
            field = {"id": "topology.physical_core_count", "datatype": "integer", "unit": "count",
                     "pointer": {"root": "sys", "operation": "unique_count",
                                 "pattern": "devices/system/cpu/cpu*/topology/core_cpus_list"}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result[field["id"]].value, 2)

    def test_directory_attribute_selects_by_sibling_attributes_and_parses_size(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "sys/devices/system/cpu/cpu0/cache"
            self._write(base / "index0/level", "1\n")
            self._write(base / "index0/type", "Data\n")
            self._write(base / "index0/size", "32K\n")
            self._write(base / "index1/level", "1\n")
            self._write(base / "index1/type", "Instruction\n")
            self._write(base / "index1/size", "32K\n")
            field = {"id": "cache.l1_data_bytes", "datatype": "integer", "unit": "B",
                     "pointer": {"root": "sys", "operation": "directory_attribute",
                                 "pattern": "devices/system/cpu/cpu0/cache/index*",
                                 "match": {"level": "1", "type": "Data"},
                                 "attribute": "size", "value_type": "quantity",
                                 "suffix_multipliers": {"": 1, "K": 1024, "M": 1048576}}}
            result = read_linux_device_files({}, {"sys_root": str(root / "sys")}, (field,))
            self.assertEqual(result[field["id"]].value, 32768)

    def test_counter_ratio_uses_deltas_and_configured_guest_subtraction(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stat = root / "proc/stat"
            field = {"id": "cpu.*.usage_user_pct", "datatype": "number", "unit": "%",
                     "pointer": {"root": "proc", "path": "stat", "operation": "counter_ratio",
                                 "record_regex": r"cpu(\d+)", "instance_group": 1,
                                 "numerator_indices": [0], "subtract_indices": [8],
                                 "denominator_indices": list(range(8)), "round": 1}}
            self._write(stat, "cpu0 100 20 30 400 5 6 7 8 10 2\n")
            first = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(first, {})
            self._write(stat, "cpu0 150 30 50 430 5 6 7 8 20 2\n")
            second: Any = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            # (50 user ticks - 10 guest ticks) / 100 total ticks.
            self.assertAlmostEqual(second["cpu.0.usage_user_pct"].value, 36.4)

    def test_reader_preserves_configured_metric_ids(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root / "proc/cpuinfo", "vendor_id : AuthenticAMD\n")
            field = {"id": "cpu.identity.vendor", "datatype": "text",
                     "pointer": {"root": "proc", "path": "cpuinfo", "operation": "key_value",
                                 "key": "vendor_id", "separator": ":", "value_type": "text"}}
            result = read_linux_device_files({}, {"proc_root": str(root / "proc")}, (field,))
            self.assertEqual(set(result), {"cpu.identity.vendor"})
            self.assertEqual(result[field["id"]].value, "AuthenticAMD")

    def test_ryzen_smu_pm_table_decodes_configured_float_entries(self):
        import struct
        from collectors.readers.ryzen_smu_pm_table import read_ryzen_smu_pm_table
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pm_table_version").write_bytes((0x00540104).to_bytes(4, "little"))
            (root / "pm_table_size").write_bytes((16).to_bytes(4, "little"))
            table = bytearray(16)
            struct.pack_into("<f", table, 8, 1.23456)
            (root / "pm_table").write_bytes(table)
            fields = (
                {"id": "rail_voltage", "datatype": "number", "unit": "V",
                 "pointer": {"index": 2, "encoding": "float32_le", "precision": 3}},
                {"id": "table_version", "datatype": "integer", "unit": "1",
                 "pointer": {"member": "version"}},
                {"id": "table_size", "datatype": "integer", "unit": "B",
                 "pointer": {"member": "size"}},
            )
            values = read_ryzen_smu_pm_table({}, {
                "driver_root": str(root), "expected_version": 0x00540104,
                "expected_size": 16,
            }, fields)
            self.assertEqual(values["rail_voltage"].value, 1.235)
            self.assertEqual(values["table_version"].value, 0x00540104)
            self.assertEqual(values["table_size"].value, 16)

    def test_ryzen_smu_pm_table_expands_configured_instance_indices(self):
        import struct
        from collectors.readers.ryzen_smu_pm_table import read_ryzen_smu_pm_table
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pm_table_version").write_bytes((7).to_bytes(4, "little"))
            (root / "pm_table_size").write_bytes((32).to_bytes(4, "little"))
            table = bytearray(32)
            struct.pack_into("<f", table, 4, 1.25)
            struct.pack_into("<f", table, 20, 5.5)
            (root / "pm_table").write_bytes(table)
            fields = ({
                "id": "*.power_w", "datatype": "number", "unit": "W",
                "pointer": {
                    "encoding": "float32_le", "precision": 2,
                    "instance_indices": {"core0": 1, "core3": 5},
                },
            },)
            values = read_ryzen_smu_pm_table({}, {
                "driver_root": str(root), "expected_version": 7, "expected_size": 32,
            }, fields)
            self.assertEqual(set(values), {"core0.power_w", "core3.power_w"})
            self.assertEqual(values["core0.power_w"].value, 1.25)
            self.assertEqual(values["core3.power_w"].value, 5.5)

    def test_ryzen_smu_pm_table_rejects_invalid_instance_mapping(self):
        from collectors.readers.ryzen_smu_pm_table import read_ryzen_smu_pm_table
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pm_table_version").write_bytes((7).to_bytes(4, "little"))
            (root / "pm_table_size").write_bytes((8).to_bytes(4, "little"))
            (root / "pm_table").write_bytes(bytes(8))
            settings = {"driver_root": str(root), "expected_version": 7, "expected_size": 8}
            invalid = (
                {"id": "core.power_w", "pointer": {"instance_indices": {"core0": 0}}},
                {"id": "*.power_w", "pointer": {"instance_indices": {"core0": -1}}},
                {"id": "*.power_w", "pointer": {"instance_indices": {"core0": 0, "core1": 0}}},
            )
            for field in invalid:
                with self.subTest(field=field), self.assertRaises(ValueError):
                    read_ryzen_smu_pm_table({}, settings, (field,))

    def test_ryzen_smu_pm_table_rejects_version_size_and_truncated_data(self):
        from collectors.readers.ryzen_smu_pm_table import read_ryzen_smu_pm_table
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pm_table_version").write_bytes((1).to_bytes(4, "little"))
            (root / "pm_table_size").write_bytes((8).to_bytes(4, "little"))
            (root / "pm_table").write_bytes(bytes(8))
            settings = {"driver_root": str(root), "expected_version": 2, "expected_size": 8}
            field = ({"id": "sample", "datatype": "number", "unit": "W",
                      "pointer": {"index": 0}},)
            with self.assertRaisesRegex(RuntimeError, "unsupported.*version"):
                read_ryzen_smu_pm_table({}, settings, field)
            (root / "pm_table_version").write_bytes((2).to_bytes(4, "little"))
            (root / "pm_table_size").write_bytes((12).to_bytes(4, "little"))
            with self.assertRaisesRegex(RuntimeError, "unexpected.*size"):
                read_ryzen_smu_pm_table({}, settings, field)
            (root / "pm_table_size").write_bytes((8).to_bytes(4, "little"))
            (root / "pm_table").write_bytes(bytes(4))
            with self.assertRaisesRegex(RuntimeError, "returned 4 bytes"):
                read_ryzen_smu_pm_table({}, settings, field)



class DDR5SPDReaderTests(unittest.TestCase):
    @staticmethod
    def _fixture_spd():
        from collectors.readers.ddr5_spd import crc16_jedec
        raw = bytearray(1024)
        raw[2] = 0x12
        raw[3] = 0x02
        raw[4] = 4
        raw[6] = 1 << 5
        raw[7] = 3 << 5
        raw[234] = 0
        raw[235] = (1 << 5) | 2
        raw[512:514] = bytes((0x2C, 0xCE))
        raw[521:551] = b"CMK32GX5M2B6000C40".ljust(30, b" ")
        raw[510:512] = crc16_jedec(bytes(raw[:510])).to_bytes(2, "little")
        return bytes(raw)

    def test_ddr5_spd_decodes_configured_fields_for_each_slot(self):
        from collectors.readers.ddr5_spd import read_ddr5_spd
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for slot in ("6-0050", "6-0052"):
                device = root / slot
                device.mkdir()
                (device / "eeprom").write_bytes(self._fixture_spd())
            fields = tuple(
                {"id": f"dimm.*.{member}", "datatype": datatype,
                 "pointer": {"member": member, "slot": "all"}}
                for member, datatype in (("dram_type", "text"), ("module_type", "text"),
                    ("manufacturer_code", "text"), ("part_number", "text"),
                    ("info", "integer"), ("ranks", "integer"),
                    ("crc_valid", "boolean"), ("capacity_gib", "integer"),
                    ("bank_groups", "integer"))
            )
            values = read_ddr5_spd({}, {"i2c_devices_root": str(root),
                "slots": ["6-0050", "6-0052"]}, fields)
        self.assertEqual(values["dimm.6-0050.dram_type"].value, "DDR5")
        self.assertEqual(values["dimm.6-0052.module_type"].value, "UDIMM")
        self.assertEqual(values["dimm.6-0050.capacity_gib"].value, 16)
        self.assertEqual(values["dimm.6-0052.ranks"].value, 1)
        self.assertTrue(values["dimm.6-0050.crc_valid"].value)
        self.assertEqual(values["dimm.6-0050.info"].value, 1)
        self.assertEqual(values["dimm.6-0050.part_number"].value, "CMK32GX5M2B6000C40")

    def test_ddr5_spd_rejects_unknown_type_and_unsafe_slot(self):
        from collectors.readers.ddr5_spd import decode_ddr5_spd, read_ddr5_spd
        self.assertIsNone(decode_ddr5_spd(bytes(1024)))
        with self.assertRaisesRegex(ValueError, "slots"):
            read_ddr5_spd({}, {"slots": ["../../etc"]}, ({
                "id": "dimm.*.dram_type", "datatype": "text",
                "pointer": {"member": "dram_type"},
            },))

class RyzenSMUUMCReaderTests(unittest.TestCase):
    def test_raphael_umc_decoder_and_configured_channel_expansion(self):
        from collectors.readers.ryzen_smu_umc import (
            decode_raphael_umc_channel, read_ryzen_smu_umc,
        )

        registers = {
            0x50DF0: 0,
            0x50000: 1,
            0x50004: 0,
            0x50008: 0,
            0x5000C: 0,
            0x50100: 1,
            0x50D6C: 0,
            0x50200: 3000 | (1 << 17),
            0x50204: 34 | (40 << 8) | (38 << 16) | (38 << 24),
            0x50208: 80 | (16 << 16),
            0x5020C: 8 | (8 << 8) | (8 << 24),
            0x50210: 32,
            0x50214: 16 | (4 << 8) | (8 << 16),
            0x50218: 48,
            0x50220: 0,
            0x50224: 0,
            0x50228: 0,
            0x50230: 0x4000,
            0x50234: 0,
            0x5012C: 0,
            0x50260: 0x00100020,
            0x502C0: 0x00050010,
        }
        def read_fn(address):
            return registers.get(address & 0xFFFFF, 0)

        decoded: Any = decode_raphael_umc_channel(read_fn, 0)
        self.assertEqual(decoded["mclk_mhz"], 3000.0)
        self.assertEqual(decoded["data_rate_mts"], 6000)
        self.assertEqual(decoded["tcl"], 34)
        self.assertEqual(decoded["active_pstate"], 0)
        self.assertTrue(decoded["pstate_mapping_validated"])
        self.assertEqual(decoded["cs0_trfc1"], 32)

        fields = (
            {"id": "controller.umc.channel*.tcl", "datatype": "integer", "unit": "cycles", "pointer": {"member": "tcl", "channel": "all"}},
            {"id": "controller.umc.channel*.mclk_mhz", "datatype": "number", "unit": "MHz", "pointer": {"member": "mclk_mhz", "channel": "all"}},
        )
        # Replace the transport with the deterministic register fixture.
        with patch("collectors.readers.ryzen_smu_umc.ReadOnlySMNTransport.read", side_effect=read_fn):
            values = read_ryzen_smu_umc({}, {"driver_root": "/not-used", "channels": [0]}, fields)
        self.assertEqual(values["controller.umc.channel0.tcl"].value, 34)
        self.assertEqual(values["controller.umc.channel0.mclk_mhz"].value, 3000.0)
        prefixed_fields = (
            {"id": "controller.*.tcl", "datatype": "integer", "unit": "cycles",
             "pointer": {"member": "tcl", "channel": "all", "instance_prefix": "channel"}},
            {"id": "controller.*.mclk_mhz", "datatype": "number", "unit": "MHz",
             "pointer": {"member": "mclk_mhz", "channel": "all", "instance_prefix": "umc"}},
        )
        with patch("collectors.readers.ryzen_smu_umc.ReadOnlySMNTransport.read", side_effect=read_fn):
            prefixed_values = read_ryzen_smu_umc({}, {"driver_root": "/not-used", "channels": [0]}, prefixed_fields)
        self.assertEqual(prefixed_values["controller.channel0.tcl"].value, 34)
        self.assertEqual(prefixed_values["controller.umc0.mclk_mhz"].value, 3000.0)

        optional_fields = ({
            "id": "controller.umc.optional_phy", "datatype": "integer",
            "unit": "cycles", "pointer": {"member": "unavailable_phy", "channel": 0, "optional": True},
        },)
        with patch("collectors.readers.ryzen_smu_umc.ReadOnlySMNTransport.read", side_effect=read_fn):
            self.assertEqual(read_ryzen_smu_umc({}, {"driver_root": "/not-used", "channels": [0]}, optional_fields), {})
        mixed_fields = optional_fields + (fields[0],)
        with patch("collectors.readers.ryzen_smu_umc.ReadOnlySMNTransport.read", side_effect=read_fn):
            mixed_values = read_ryzen_smu_umc({}, {"driver_root": "/not-used", "channels": [0]}, mixed_fields)
        self.assertEqual(mixed_values["controller.umc.channel0.tcl"].value, 34)
        invalid_prefix = ({"id": "controller.*.tcl", "datatype": "integer",
            "unit": "cycles", "pointer": {"member": "tcl", "channel": "all",
            "instance_prefix": "../"}},)
        with self.assertRaisesRegex(ValueError, "instance_prefix"):
            read_ryzen_smu_umc({}, {"driver_root": "/not-used", "channels": [0]}, invalid_prefix)

    def test_raphael_umc_ignores_inactive_or_unsupported_channels(self):
        from collectors.readers.ryzen_smu_umc import decode_raphael_umc_channel
        self.assertIsNone(decode_raphael_umc_channel(lambda address: 1 << 19 if (address & 0xFFFFF) == 0x50DF0 else 0, 0))
        def unsupported(address):
            offset = address & 0xFFFFF
            return {0x50DF0: 0, 0x50000: 1, 0x50100: 0}.get(offset, 0)
        self.assertIsNone(decode_raphael_umc_channel(unsupported, 0))

    def test_smn_transport_uses_separate_write_and_read_descriptors(self):
        from collectors.readers.ryzen_smu_umc import ReadOnlySMNTransport
        calls = []
        def fake_open(path, flags):
            calls.append(("open", flags))
            return 10 if flags & os.O_WRONLY else 11
        def fake_write(fd, data):
            calls.append(("write", fd, data))
            return len(data)
        def fake_read(fd, size):
            calls.append(("read", fd, size))
            return struct.pack("<I", 0x12345678)
        def fake_close(fd):
            calls.append(("close", fd))
        with patch("collectors.readers.ryzen_smu_umc.os.open", side_effect=fake_open), \
             patch("collectors.readers.ryzen_smu_umc.os.write", side_effect=fake_write), \
             patch("collectors.readers.ryzen_smu_umc.os.read", side_effect=fake_read), \
             patch("collectors.readers.ryzen_smu_umc.os.close", side_effect=fake_close):
            value = ReadOnlySMNTransport(Path("/fake/smn")).read(0x1234)
        self.assertEqual(value, 0x12345678)
        self.assertEqual([item[0] for item in calls], ["open", "write", "close", "open", "read", "close"])
        self.assertEqual(calls[1][2], struct.pack("<I", 0x1234))

    def test_linux_device_files_key_value_difference_with_suffix_units(self):
        from collectors.readers.linux_device_files import read_linux_device_files
        with tempfile.TemporaryDirectory() as tmp:
            proc_root = Path(tmp) / "proc"
            (proc_root).mkdir(parents=True, exist_ok=True)
            (proc_root / "meminfo").write_text("MemTotal:       32000000 kB\nMemAvailable:   24000000 kB\n")
            field = {"id": "ram.used_bytes", "datatype": "integer", "unit": "B", "pointer": {
                "root": "proc", "path": "meminfo", "operation": "key_value_difference",
                "left_key": "MemTotal", "right_key": "MemAvailable", "value_index": 0,
                "suffix_index": 1, "suffix_multipliers": {"kB": 1024},
            }}
            values = read_linux_device_files({}, {"proc_root": str(proc_root)}, (field,))
            self.assertEqual(values["ram.used_bytes"].value, 8_000_000 * 1024)
