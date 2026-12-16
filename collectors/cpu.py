"""CPU device discovery and procfs/sysfs access.

Metric selection and acquisition remain in configuration-selected source readers.
This class only owns CPU-specific paths and cached discovery state, following
GPUDeviceAccess and DiskDeviceAccess.
"""
from __future__ import annotations

import re
from pathlib import Path

from core.discovery import PathDiscoveryCache
from core.hwmon import HwmonReader

_CPU_RE = re.compile(r"cpu[0-9]+\Z")
_POLICY_RE = re.compile(r"policy[0-9]+\Z")


class CPUDeviceAccess(HwmonReader):
    """Shared access to CPU-related procfs/sysfs paths."""

    def __init__(self, sys_root: Path, proc_root: Path):
        super().__init__(sys_root)
        self.proc_root = Path(proc_root)
        self.discovery_cache = PathDiscoveryCache()

    def cpu_directories(self) -> list[Path]:
        """Return online/offline CPU directory entries currently exposed by sysfs."""
        root = self.sys_root / "devices/system/cpu"
        return self.discovery_cache.get(
            "cpu_directories",
            lambda: sorted(
                (path for path in root.glob("cpu[0-9]*") if _CPU_RE.fullmatch(path.name) and path.is_dir()),
                key=lambda path: int(path.name[3:]),
            ),
        )

    def cpufreq_policies(self) -> list[Path]:
        """Return discovered cpufreq policy directories without interpreting them."""
        root = self.sys_root / "devices/system/cpu/cpufreq"
        return self.discovery_cache.get(
            "cpufreq_policies",
            lambda: sorted(
                (path for path in root.glob("policy[0-9]*") if _POLICY_RE.fullmatch(path.name) and path.is_dir()),
                key=lambda path: int(path.name[6:]),
            ),
        )

    def cache_directories(self, cpu: int = 0) -> list[Path]:
        """Return cache index directories for a selected logical CPU."""
        if isinstance(cpu, bool) or not isinstance(cpu, int) or cpu < 0:
            raise ValueError("cpu must be a non-negative integer")
        root = self.sys_root / "devices/system/cpu" / f"cpu{cpu}" / "cache"
        return self.discovery_cache.get(
            ("cpu_cache", cpu),
            lambda: sorted(path for path in root.glob("index*") if path.is_dir()),
        )
