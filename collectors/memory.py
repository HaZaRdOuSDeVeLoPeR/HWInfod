"""Memory-device discovery and sysfs access.

The class deliberately does not define a memory metric catalogue. Source
readers receive the configured fields and decide which discovered attributes
or register sources to read.
"""
from __future__ import annotations

import re
from pathlib import Path

from core.discovery import PathDiscoveryCache
from core.hwmon import HwmonReader

_I2C_DEVICE_RE = re.compile(r"[0-9]+-[0-9a-fA-F]{4}\Z")
_NODE_RE = re.compile(r"node[0-9]+\Z")
_MEMORY_BLOCK_RE = re.compile(r"memory[0-9]+\Z")


class MemoryDeviceAccess(HwmonReader):
    """Shared access to memory-related sysfs device paths."""

    def __init__(self, sys_root: Path, proc_root: Path = Path("/proc")):
        super().__init__(sys_root)
        self.proc_root = Path(proc_root)
        self.discovery_cache = PathDiscoveryCache()

    def i2c_devices(
        self, names: tuple[str, ...] | list[str] | None = None, root: Path | None = None
    ) -> list[Path]:
        """Discover I2C device directories, optionally restricted by config names."""
        devices_root = Path(root) if root is not None else self.sys_root / "bus/i2c/devices"
        if names is not None:
            if not isinstance(names, (tuple, list)) or any(
                not isinstance(name, str) or not _I2C_DEVICE_RE.fullmatch(name) for name in names
            ):
                raise ValueError("I2C device names must be valid bus-address identifiers")
            selected = tuple(dict.fromkeys(names))
            key = ("i2c_devices", str(devices_root), selected)
            discover = lambda: [
                devices_root / name for name in selected if (devices_root / name).is_dir()
            ]
        else:
            key = ("i2c_devices", str(devices_root))
            discover = lambda: sorted(
                (path for path in devices_root.iterdir() if _I2C_DEVICE_RE.fullmatch(path.name) and path.is_dir()),
                key=lambda path: path.name,
            ) if devices_root.is_dir() else []
        return self.discovery_cache.get(key, discover)

    def numa_nodes(self) -> list[Path]:
        """Return discovered NUMA node directories."""
        root = self.sys_root / "devices/system/node"
        return self.discovery_cache.get(
            "numa_nodes",
            lambda: sorted(
                (path for path in root.glob("node[0-9]*") if _NODE_RE.fullmatch(path.name) and path.is_dir()),
                key=lambda path: int(path.name[4:]),
            ),
        )

    def memory_blocks(self) -> list[Path]:
        """Return discovered memory hotplug block directories."""
        root = self.sys_root / "devices/system/memory"
        return self.discovery_cache.get(
            "memory_blocks",
            lambda: sorted(
                (path for path in root.glob("memory[0-9]*") if _MEMORY_BLOCK_RE.fullmatch(path.name) and path.is_dir()),
                key=lambda path: int(path.name[6:]),
            ),
        )
