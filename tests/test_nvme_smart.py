import ctypes
import struct
import tempfile
import unittest
from pathlib import Path
from typing import Any

from collectors.readers.nvme_admin import _build_admin_command, _decode_field, _read_controller_log


REQUEST = {
    "ioctl_request": 0xC0484E41, "command_size": 72, "data_length": 512,
    "opcode": 2, "namespace_id": 0xFFFFFFFF, "log_page_id": 2,
    "cdw10_offset": 40, "result_offset": 68,
    "encodings": {"uint8": 1, "uint16_le": 2, "uint128_le": 16},
    "transforms": {
        "kelvin_to_celsius": {"type": "kelvin_to_celsius", "offset": 273.15,
                               "null_value": 0, "valid_range": [-273.15, 300], "precision": 2},
        "data_units_bytes": {"type": "nvme_data_units", "bytes_per_unit": 512000, "divisor": 1}
    }
}


class NvmeSmartTests(unittest.TestCase):
    def test_admin_command_layout(self):
        command = _build_admin_command(0x1122334455667788, REQUEST)
        self.assertEqual(len(command), 72)
        self.assertEqual(command[0], 0x02)
        self.assertEqual(struct.unpack_from("<I", command, 4)[0], 0xFFFFFFFF)
        self.assertEqual(struct.unpack_from("<Q", command, 24)[0], 0x1122334455667788)
        self.assertEqual(struct.unpack_from("<I", command, 40)[0], 0x007F0002)

    def test_configured_smart_field_pointers_decode_values_and_data_unit_conversions(self):
        data = bytearray(REQUEST["data_length"])
        struct.pack_into("<H", data, 1, 321)
        data[32:48] = (82_524_996).to_bytes(16, "little")
        data[48:64] = (69_777_403).to_bytes(16, "little")
        temperature: Any = _decode_field(bytes(data), {
            "offset": 1, "encoding": "uint16_le", "transform": "kelvin_to_celsius",
        }, REQUEST)
        bytes_read = _decode_field(bytes(data), {
            "offset": 32, "encoding": "uint128_le", "transform": "data_units_bytes",
        }, REQUEST)
        self.assertAlmostEqual(temperature, 47.85, places=2)
        self.assertEqual(bytes_read, 82_524_996 * 512_000)

    def test_rejects_smart_field_pointer_outside_log_page(self):
        with self.assertRaises(ValueError):
            _decode_field(b"short", {
                "offset": 1, "encoding": "uint16_le", "transform": "identity",
            }, REQUEST)

    def test_read_controller_returns_raw_log_via_read_only_admin_ioctl(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev = Path(tmp) / "nvme0"
            dev.touch()
            expected = bytearray(REQUEST["data_length"])
            struct.pack_into("<H", expected, 1, 321)

            def fake_ioctl(fd, request, command, mutate):
                self.assertEqual(request, REQUEST["ioctl_request"])
                self.assertTrue(mutate)
                address = struct.unpack_from("<Q", command, 24)[0]
                ctypes.memmove(address, bytes(expected), len(expected))
                struct.pack_into("<I", command, 68, 0)
                return 0

            result = _read_controller_log("nvme0", Path(tmp), REQUEST, fake_ioctl)
            self.assertEqual(result, bytes(expected))


if __name__ == "__main__":
    unittest.main()
