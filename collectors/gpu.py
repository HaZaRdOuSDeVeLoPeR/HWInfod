"""GPU device discovery and sysfs access; API acquisition lives in source readers."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.discovery import PathDiscoveryCache
from core.hwmon import HwmonReader

PCI_BDF_RE = re.compile(r"[0-9a-fA-F]{4,8}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]")



def _decode_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode(errors="replace")
    value = value.split("\x00", 1)[0]
    return value.strip() if isinstance(value, str) and value.strip() else None


def _normalize_bus_id(value: Any) -> str | None:
    text = _decode_text(value)
    if text is None:
        return None
    match = re.fullmatch(r"([0-9a-fA-F]{4,8}):([0-9a-fA-F]{2}):([0-9a-fA-F]{2})\.([0-7])", text)
    if not match:
        return text.lower()
    return f"{int(match.group(1), 16):04x}:{match.group(2).lower()}:{match.group(3).lower()}.{match.group(4)}"


class GPUDeviceAccess(HwmonReader):
    def __init__(self, sys_root: Path, gpu_index: int = 0, nvapi_index: int = 0, pci_bus_id: str | None = None):
        super().__init__(sys_root)
        self.gpu_index = int(gpu_index)
        self.nvapi_index = int(nvapi_index)
        self.pci_bus_id = _normalize_bus_id(pci_bus_id) if pci_bus_id else None
        self.discovery_cache = PathDiscoveryCache()

    def _pci_device(self, bus_id: str | None) -> Path | None:
        if not bus_id:
            return None
        path = self.sys_root / "bus/pci/devices" / bus_id
        return path if path.exists() else None

    def _hwmon_paths(self, bus_id: str | None) -> list[Path]:
        device = self._pci_device(bus_id)
        if device is None:
            return []
        key = ("gpu_hwmon", bus_id)
        return self.discovery_cache.get(
            key,
            lambda: sorted(path for path in (device / "hwmon").glob("hwmon*") if path.is_dir()),
        )

    def hwmon_readings(self, bus_id: str | None) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for hwmon in self._hwmon_paths(bus_id):
            chip = self.read_text(hwmon / "name") or hwmon.name
            for input_path in sorted(hwmon.glob("temp*_input")):
                stem = input_path.name.removesuffix("_input")
                raw = self.read_text(input_path)
                try:
                    value = int(raw) / 1000.0 if raw is not None else None
                except ValueError:
                    value = None
                if value is not None:
                    label = self.read_text(hwmon / f"{stem}_label") or stem
                    result[f"{chip}.{label}"] = {"value": value, "unit": "°C"}
            for input_path in sorted(hwmon.glob("fan*_input")):
                raw = self.read_text(input_path)
                try:
                    value = int(raw) if raw is not None else None
                except ValueError:
                    value = None
                if value is not None:
                    result[f"{chip}.{input_path.stem}"] = {"value": value, "unit": "RPM"}
            for input_path in sorted(hwmon.glob("power*_average")):
                raw = self.read_text(input_path)
                try:
                    value = int(raw) / 1_000_000.0 if raw is not None else None
                except ValueError:
                    value = None
                if value is not None:
                    result[f"{chip}.{input_path.stem}"] = {"value": value, "unit": "W"}
        return result
