"""Allow-listed source readers for source/tier telemetry jobs."""
import atexit
from . import nvml, nvapi, pci_sysfs, gpu_hwmon_sysfs
from . import nvme_sysfs, block_sysfs, nvme_hwmon_sysfs, nvme_admin
from . import hwmon_sysfs, linux_device_files
from . import ryzen_smu_pm_table, ryzen_smu_umc, ddr5_spd
from . import graphics_inventory, development_inventory, system_inventory, network
from ._shared import close_readers

atexit.register(close_readers)

__all__ = [
    "nvml", "nvapi", "pci_sysfs", "gpu_hwmon_sysfs",
    "nvme_sysfs", "block_sysfs", "nvme_hwmon_sysfs", "nvme_admin",
    "hwmon_sysfs", "linux_device_files", "ryzen_smu_pm_table", "ryzen_smu_umc", "ddr5_spd",
    "graphics_inventory", "development_inventory", "system_inventory", "network",
    "close_readers",
]
