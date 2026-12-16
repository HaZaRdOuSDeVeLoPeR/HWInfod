"""System-wide hwmon discovery and read-only sysfs access.

The device configuration selects every chip, attribute, scale, metric identity,
and collection interval. This module only owns reusable sysfs discovery and
file access for system-level hardware sensors.
"""
from __future__ import annotations

from pathlib import Path

from core.discovery import PathDiscoveryCache
from core.hwmon import HwmonReader


class SystemDeviceAccess(HwmonReader):
    """Shared access to the system hwmon tree with bounded path discovery."""

    def __init__(self, sys_root: Path):
        super().__init__(sys_root)
        self.discovery_cache = PathDiscoveryCache()

    def discover_hwmon_paths(self, hwmon_root: Path | None = None) -> list[Path]:
        root = Path(hwmon_root) if hwmon_root is not None else self.sys_root / "class/hwmon"
        return self.discovery_cache.get(
            ("system_hwmon_chips", str(root)),
            lambda: sorted(
                (path for path in root.glob("hwmon*") if path.is_dir()),
                key=lambda path: path.name,
            ),
        )
