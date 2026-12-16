"""Network-interface discovery and stateful counter sampling."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from core.hwmon import HwmonReader


class NetworkDeviceAccess(HwmonReader):
    """Shared sysfs/procfs access and per-interface counter baselines."""

    def __init__(self, sys_root: Path, proc_root: Path):
        super().__init__(sys_root)
        self.proc_root = Path(proc_root)
        self.previous_counters: dict[str, tuple[dict[str, int], float]] = {}
        self.previous_protocol: dict[str, tuple[int, float]] = {}

    def interfaces(self) -> list[Path]:
        root = self.sys_root / "class/net"
        return sorted((path for path in root.iterdir() if path.is_dir()), key=lambda path: path.name) if root.is_dir() else []

    def counter_samples(
        self, counter_names: tuple[str, ...] | list[str],
        rate_counters: tuple[str, ...] | list[str] = (),
    ) -> dict[str, dict[str, Any]]:
        for label, names in (("counter", counter_names), ("rate", rate_counters)):
            if not isinstance(names, (tuple, list)) or any(
                not isinstance(name, str) or not name.replace("_", "").isalnum() for name in names
            ):
                raise ValueError(f"network {label} names must be simple sysfs attribute names")
        now = time.monotonic()
        result: dict[str, dict[str, Any]] = {}
        active: set[str] = set()
        for interface in self.interfaces():
            stats = interface / "statistics"
            counters: dict[str, int | None] = {}
            for name in counter_names:
                raw = self.read_text(stats / name)
                try:
                    counters[name] = int(raw) if raw is not None else None
                except ValueError:
                    counters[name] = None
            active.add(interface.name)
            previous = self.previous_counters.get(interface.name)
            elapsed = now - previous[1] if previous is not None else 0.0
            rates: dict[str, float | None] = {}
            for name in rate_counters:
                current = counters.get(name)
                old = previous[0].get(name) if previous is not None else None
                rate = None
                if elapsed > 0 and isinstance(current, int) and isinstance(old, int) and current >= old:
                    rate = round((current - old) / elapsed, 2)
                rates[name] = rate
            result[interface.name] = {"counters": counters, "rates": rates}
            valid = {key: value for key, value in counters.items() if isinstance(value, int)}
            self.previous_counters[interface.name] = (valid, now)
        for name in set(self.previous_counters) - active:
            self.previous_counters.pop(name, None)
        return result

    def protocol_rate(self, key: str, value: int) -> float | None:
        now = time.monotonic()
        previous = self.previous_protocol.get(key)
        self.previous_protocol[key] = (value, now)
        if previous is None:
            return None
        old, timestamp = previous
        elapsed = now - timestamp
        if elapsed <= 0 or value < old:
            return None
        return round((value - old) / elapsed, 3)
