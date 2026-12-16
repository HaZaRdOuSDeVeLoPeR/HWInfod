from __future__ import annotations
import re
import time
from pathlib import Path
from core.hwmon import HwmonReader, read_text
from core.discovery import PathDiscoveryCache

CONTROLLER_RE = re.compile(r"nvme(?P<controller>\d+)")
NAMESPACE_RE = re.compile(r"nvme(?P<controller>\d+)n(?P<namespace>\d+)")

def read_integer(path: Path) -> int | None:
    raw = read_text(path)
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None

class DiskDeviceAccess(HwmonReader):
    def __init__(self, sys_root: Path):
        super().__init__(sys_root)
        self.previous_io: dict[str, tuple[dict[str, int], float]] = {}
        self.discovery_cache = PathDiscoveryCache()

    def controllers(self) -> list[Path]:
        root = self.sys_root / "class/nvme"
        return self.discovery_cache.get(
            "nvme_controllers",
            lambda: sorted(
                path for path in root.glob("nvme*")
                if CONTROLLER_RE.fullmatch(path.name) and path.exists()
            ),
        )

    def namespaces(self) -> list[Path]:
        root = self.sys_root / "class/block"
        return self.discovery_cache.get(
            "nvme_namespaces",
            lambda: sorted(
                path for path in root.glob("nvme*n*")
                if NAMESPACE_RE.fullmatch(path.name) and path.exists()
            ),
        )

    def discover_hwmon_chips(self, controller: Path) -> list[Path]:
        return self.discovery_cache.get(
            ("nvme_hwmon_chips", controller.name),
            lambda: self._scan_hwmon_chips(controller),
        )

    def _scan_hwmon_chips(self, controller: Path) -> list[Path]:
        candidates: set[Path] = set()
        for pattern in ("device/hwmon/hwmon*", "hwmon/hwmon*"):
            candidates.update(controller.glob(pattern))
        # Some kernels expose the hwmon device only through /sys/class/hwmon.
        # Associate it by resolved sysfs ancestry, not by unstable hwmon index.
        try:
            controller_real = controller.resolve()
        except OSError:
            controller_real = controller
        for chip in (self.sys_root / "class/hwmon").glob("hwmon*"):
            if read_text(chip / "name") != "nvme":
                continue
            try:
                chip_real = chip.resolve()
                if chip_real.is_relative_to(controller_real):
                    candidates.add(chip)
            except (OSError, ValueError):
                continue
        found_by_realpath: dict[Path, Path] = {}
        for chip in candidates:
            if chip.exists() and read_text(chip / "name") == "nvme":
                try:
                    found_by_realpath[chip.resolve()] = chip
                except OSError:
                    found_by_realpath[chip] = chip
        found = list(found_by_realpath.values())
        if not found:
            controllers = self.controllers()
            global_nvme = [
                chip for chip in (self.sys_root / "class/hwmon").glob("hwmon*")
                if read_text(chip / "name") == "nvme"
            ]
            if len(controllers) == 1 and len(global_nvme) == 1 and controller.name == controllers[0].name:
                found = global_nvme
        return sorted(found)

    def io_samples(self, parse_stat) -> list[tuple[str, dict[str, int], dict[str, int] | None, float | None]]:
        """Return raw block-stat samples and deltas for discovered namespaces."""
        samples = []
        now = time.monotonic()
        active_namespaces = set()
        for namespace in self.namespaces():
            if NAMESPACE_RE.fullmatch(namespace.name) is None:
                continue
            stats_text = self.read_text(namespace / "stat")
            stats = parse_stat(stats_text) if stats_text else None
            if stats is None:
                continue
            device = namespace.name
            active_namespaces.add(device)
            previous = self.previous_io.get(device)
            deltas: dict[str, int] | None = None
            elapsed: float | None = None
            if previous is not None:
                previous_stats, previous_time = previous
                elapsed = now - previous_time
                if elapsed <= 0:
                    elapsed = None
                else:
                    deltas = {
                        key: value - previous_stats[key]
                        for key, value in stats.items()
                        if key in previous_stats and value >= previous_stats[key]
                    }
            self.previous_io[device] = (stats, now)
            samples.append((device, stats, deltas, elapsed))
        for device in set(self.previous_io) - active_namespaces:
            self.previous_io.pop(device, None)
        return samples
