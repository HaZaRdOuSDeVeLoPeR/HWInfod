import unittest

from core.source_registry import registered_source_readers
import collectors.readers  # register the active source readers for this test


class SourceReaderRegistryTests(unittest.TestCase):
    def test_source_reader_registry_contains_only_explicit_source_readers(self):
        self.assertEqual(set(registered_source_readers()), {
            "nvml", "nvapi", "pci_sysfs", "gpu_hwmon_sysfs",
            "nvme_sysfs", "block_sysfs", "nvme_hwmon_sysfs", "nvme_admin", "hwmon_sysfs", "linux_device_files",
            "ryzen_smu_pm_table", "ryzen_smu_umc", "ddr5_spd",
            "graphics_inventory", "development_inventory", "system_inventory", "network",
        })
