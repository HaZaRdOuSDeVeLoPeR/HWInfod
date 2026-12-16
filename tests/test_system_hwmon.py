from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from collectors.readers.hwmon_sysfs import read_hwmon_sysfs


class SystemHwmonReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sys = self.root / "sys"
        self.hwmon = self.sys / "class/hwmon"
        self.hwmon.mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def make_chip(self, index: int, name: str, device_name: str, attributes: dict[str, str]):
        chip = self.hwmon / f"hwmon{index}"
        chip.mkdir()
        (chip / "name").write_text(name + "\n")
        device = self.sys / "devices" / device_name
        device.mkdir(parents=True, exist_ok=True)
        (chip / "device").symlink_to(device)
        for attribute, value in attributes.items():
            (chip / attribute).write_text(value + "\n")

    def test_configured_chip_selectors_and_scaling_are_applied(self):
        self.make_chip(0, "nct6687", "platform/nct6683.2592", {
            "fan1_input": "840", "fan2_input": "3550", "fan3_input": "1035", "fan4_input": "5240",
            "temp1_input": "43000", "temp2_input": "49500", "temp3_input": "44000",
            "temp4_input": "46000", "temp5_input": "38000", "temp6_input": "76500",
            "in0_input": "1008", "in1_input": "992", "in2_input": "1264",
            "in3_input": "688", "in4_input": "1156", "in8_input": "3312",
            "in9_input": "3344", "in10_input": "3344", "in11_input": "2032", "in12_input": "3184",
        })
        self.make_chip(1, "prom21_xhci", "0000:0e:00.0", {"temp1_input": "54646"})
        self.make_chip(2, "r8169_0_c00:00", "r8169-0-c00:00", {"temp1_input": "51000"})
        self.make_chip(3, "mt7921_phy0", "0000:0d:00.0", {"temp1_input": "56000"})
        self.make_chip(4, "spd5118", "6-0050", {"temp1_input": "41000"})
        self.make_chip(5, "k10temp", "0000:00:18.3", {"temp1_input": "45000"})

        fields = (
            {"id": "custom_fan_speed", "datatype": "integer", "unit": "rpm",
             "pointer": {"chip_names": ["nct6687"], "device_names": ["nct6683.2592"],
                         "attribute": "fan1_input", "scale": 1.0}},
            {"id": "custom_board_temperature", "datatype": "number", "unit": "°C",
             "pointer": {"chip_names": ["nct6687"], "device_names": ["nct6683.2592"],
                         "attribute": "temp2_input", "scale": 0.001}},
            {"id": "custom_rail_voltage", "datatype": "number", "unit": "V",
             "pointer": {"chip_names": ["nct6687"], "device_names": ["nct6683.2592"],
                         "attribute": "in1_input", "scale": 0.00505}},
            {"id": "custom_chipset_temperature", "datatype": "number", "unit": "°C",
             "pointer": {"chip_names": ["prom21_xhci"], "attribute": "temp1_input", "scale": 0.001}},
        )
        result: Any = read_hwmon_sysfs({}, {"sys_root": str(self.sys)}, fields)

        self.assertEqual(set(result), {"custom_fan_speed", "custom_board_temperature",
                                       "custom_rail_voltage", "custom_chipset_temperature"})
        self.assertEqual(result["custom_fan_speed"].value, 840)
        self.assertEqual(result["custom_fan_speed"].source, "hwmon:nct6687:nct6683.2592:fan1_input")
        self.assertEqual(result["custom_board_temperature"].value, 49.5)
        self.assertAlmostEqual(result["custom_rail_voltage"].value, 5.01, places=2)
        self.assertEqual(result["custom_chipset_temperature"].value, 54.646)
        self.assertFalse(any("spd5118" in metric.source or "k10temp" in metric.source for metric in result.values()))
        self.assertFalse(any(metric.source.startswith("hwmon:nct6687:") and any(node in metric.source for node in ("temp1_input", "temp5_input", "temp6_input")) for metric in result.values()))


if __name__ == "__main__":
    unittest.main()
