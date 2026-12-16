import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collectors.cpu import CPUDeviceAccess
from collectors.memory import MemoryDeviceAccess
from collectors.readers._shared import close_readers, cpu_access, memory_access


class CPUDeviceAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.sys_root = Path(self.temp.name) / "sys"
        self.cpu_root = self.sys_root / "devices/system/cpu"
        self.cpu_root.mkdir(parents=True)

    def tearDown(self):
        close_readers()
        self.temp.cleanup()

    def test_discovers_cpu_directories_and_cpufreq_policies_numerically(self):
        for cpu in ("cpu10", "cpu2", "cpu0"):
            (self.cpu_root / cpu).mkdir()
        policy_root = self.cpu_root / "cpufreq"
        for policy in ("policy10", "policy2", "policy0", "not-a-policy"):
            (policy_root / policy).mkdir(parents=True)
        access = CPUDeviceAccess(self.sys_root, Path(self.temp.name) / "proc")
        self.assertEqual([p.name for p in access.cpu_directories()], ["cpu0", "cpu2", "cpu10"])
        self.assertEqual([p.name for p in access.cpufreq_policies()], ["policy0", "policy2", "policy10"])


    def test_cpu_directory_discovery_refreshes_after_cache_ttl(self):
        from unittest.mock import patch
        first = self.cpu_root / "cpu0"
        first.mkdir()
        access = CPUDeviceAccess(self.sys_root, Path(self.temp.name) / "proc")
        second = self.cpu_root / "cpu1"
        with patch("core.discovery.time.monotonic", side_effect=[0.0, 1.0, 31.0]):
            initial = access.cpu_directories()
            second.mkdir()
            cached = access.cpu_directories()
            refreshed = access.cpu_directories()
        self.assertEqual(initial, [first])
        self.assertEqual(cached, [first])
        self.assertEqual(refreshed, [first, second])

    def test_cache_directory_selector_is_validated(self):
        access = CPUDeviceAccess(self.sys_root, Path(self.temp.name) / "proc")
        with self.assertRaises(ValueError):
            access.cache_directories(True)

    def test_shared_accessor_reuses_instance_for_same_roots(self):
        settings = {"sys_root": str(self.sys_root), "proc_root": str(Path(self.temp.name) / "proc")}
        self.assertIs(cpu_access({}, settings), cpu_access({}, settings))


class MemoryDeviceAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.sys_root = Path(self.temp.name) / "sys"
        self.i2c_root = self.sys_root / "bus/i2c/devices"
        self.i2c_root.mkdir(parents=True)

    def tearDown(self):
        close_readers()
        self.temp.cleanup()

    def test_discovers_only_configured_i2c_devices(self):
        for name in ("6-0050", "6-0052", "6-0060", "adapter6"):
            (self.i2c_root / name).mkdir()
        access = MemoryDeviceAccess(self.sys_root)
        self.assertEqual(
            [p.name for p in access.i2c_devices(["6-0052", "6-0050"])],
            ["6-0052", "6-0050"],
        )
        self.assertEqual(len(access.i2c_devices()), 3)


    def test_i2c_discovery_refreshes_after_cache_ttl(self):
        first = self.i2c_root / "6-0050"
        first.mkdir()
        second = self.i2c_root / "6-0052"
        access = MemoryDeviceAccess(self.sys_root)
        with patch("core.discovery.time.monotonic", side_effect=[0.0, 1.0, 31.0]):
            initial = access.i2c_devices()
            second.mkdir()
            cached = access.i2c_devices()
            refreshed = access.i2c_devices()
        self.assertEqual(initial, [first])
        self.assertEqual(cached, [first])
        self.assertEqual(refreshed, [first, second])

    def test_rejects_invalid_i2c_device_selector(self):
        access = MemoryDeviceAccess(self.sys_root)
        with self.assertRaises(ValueError):
            access.i2c_devices(["../../etc"])

    def test_shared_accessor_reuses_instance_for_same_roots(self):
        settings = {"sys_root": str(self.sys_root), "proc_root": str(Path(self.temp.name) / "proc")}
        self.assertIs(memory_access({}, settings), memory_access({}, settings))


if __name__ == "__main__":
    unittest.main()
