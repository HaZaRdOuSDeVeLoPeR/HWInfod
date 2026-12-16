from __future__ import annotations
import threading
from pathlib import Path
from typing import Any

from collectors.disk import DiskDeviceAccess
from collectors.cpu import CPUDeviceAccess
from collectors.memory import MemoryDeviceAccess
from collectors.system import SystemDeviceAccess
from collectors.network import NetworkDeviceAccess
from collectors.gpu import GPUDeviceAccess, PCI_BDF_RE, _normalize_bus_id

_LOCK = threading.RLock()
_GPU: dict[tuple[Any, ...], GPUDeviceAccess] = {}
_DISK: dict[str, DiskDeviceAccess] = {}
_CPU: dict[tuple[str, str], CPUDeviceAccess] = {}
_MEMORY: dict[tuple[str, str], MemoryDeviceAccess] = {}
_SYSTEM: dict[str, SystemDeviceAccess] = {}
_NETWORK: dict[tuple[str, str], NetworkDeviceAccess] = {}


def gpu_access(locator: dict[str, Any], settings: dict[str, Any]) -> GPUDeviceAccess:
    sys_root = Path(settings.get("sys_root", "/sys"))
    gpu_index = locator.get("gpu_index", 0)
    nvapi_index = locator.get("nvapi_index", gpu_index)
    pci_bus_id = locator.get("pci_bus_id")
    if isinstance(gpu_index, bool) or not isinstance(gpu_index, int) or gpu_index < 0:
        raise ValueError("locator.gpu_index must be a non-negative integer")
    if isinstance(nvapi_index, bool) or not isinstance(nvapi_index, int) or nvapi_index < 0:
        raise ValueError("locator.nvapi_index must be a non-negative integer")
    if pci_bus_id is not None:
        if not isinstance(pci_bus_id, str) or not PCI_BDF_RE.fullmatch(pci_bus_id.strip()):
            raise ValueError("locator.pci_bus_id must be a PCI BDF address")
        pci_bus_id = _normalize_bus_id(pci_bus_id)
    key = (str(sys_root), gpu_index, nvapi_index, pci_bus_id)
    with _LOCK:
        collector = _GPU.get(key)
        if collector is None:
            collector = _GPU[key] = GPUDeviceAccess(sys_root, gpu_index, nvapi_index, pci_bus_id)
        return collector


def disk_access(locator: dict[str, Any], settings: dict[str, Any]) -> DiskDeviceAccess:
    sys_root = str(settings.get("sys_root", "/sys"))
    with _LOCK:
        collector = _DISK.get(sys_root)
        if collector is None:
            collector = _DISK[sys_root] = DiskDeviceAccess(Path(sys_root))
        return collector


def cpu_access(locator: dict[str, Any], settings: dict[str, Any]) -> CPUDeviceAccess:
    """Return a shared CPU access object for the configured procfs/sysfs roots."""
    sys_root = str(Path(settings.get("sys_root", "/sys")))
    proc_root = str(Path(settings.get("proc_root", "/proc")))
    key = (sys_root, proc_root)
    with _LOCK:
        collector = _CPU.get(key)
        if collector is None:
            collector = _CPU[key] = CPUDeviceAccess(Path(sys_root), Path(proc_root))
        return collector


def memory_access(locator: dict[str, Any], settings: dict[str, Any]) -> MemoryDeviceAccess:
    """Return a shared memory access object for the configured procfs/sysfs roots."""
    sys_root = str(Path(settings.get("sys_root", "/sys")))
    proc_root = str(Path(settings.get("proc_root", "/proc")))
    key = (sys_root, proc_root)
    with _LOCK:
        collector = _MEMORY.get(key)
        if collector is None:
            collector = _MEMORY[key] = MemoryDeviceAccess(Path(sys_root), Path(proc_root))
        return collector


def expand_field_id(field: dict[str, Any], instance: str | None = None) -> str:
    """Expand a configured dynamic selector without interpreting its suffix."""
    field_id = field["id"]
    if "*" in field_id:
        if not instance:
            raise ValueError(f"dynamic field {field_id!r} requires an instance")
        return field_id.replace("*", instance, 1)
    return field_id


def close_readers() -> None:
    with _LOCK:
        for collector in _GPU.values():
            collector.close()
        for collector in _DISK.values():
            collector.close()
        for collector in _CPU.values():
            collector.close()
        for collector in _MEMORY.values():
            collector.close()
        _GPU.clear()
        _DISK.clear()
        _CPU.clear()
        _MEMORY.clear()
        for collector in _SYSTEM.values():
            collector.close()
        _SYSTEM.clear()
        for collector in _NETWORK.values():
            collector.close()
        _NETWORK.clear()
        for reader in _DEVICE_FILES.values():
            reader.close()
        _DEVICE_FILES.clear()

_DEVICE_FILES: dict[tuple[str, str], Any] = {}


def system_access(locator: dict[str, Any], settings: dict[str, Any]):
    """Return shared system hwmon access for the configured sysfs root."""
    sys_root = Path(settings.get("sys_root", "/sys"))
    key = str(sys_root)
    with _LOCK:
        collector = _SYSTEM.get(key)
        if collector is None:
            collector = _SYSTEM[key] = SystemDeviceAccess(sys_root)
        return collector


def device_file_access(locator: dict[str, Any], settings: dict[str, Any]):
    """Return a shared persistent text reader for configured procfs/sysfs roots."""
    from core.hwmon import PersistentTextReader

    proc_root = str(Path(settings.get("proc_root", "/proc")))
    sys_root = str(Path(settings.get("sys_root", "/sys")))
    key = (proc_root, sys_root)
    with _LOCK:
        reader = _DEVICE_FILES.get(key)
        if reader is None:
            reader = _DEVICE_FILES[key] = PersistentTextReader()
        return reader


def network_access(locator: dict[str, Any], settings: dict[str, Any]) -> NetworkDeviceAccess:
    """Return shared network sysfs/procfs access and sampling state."""
    sys_root = str(Path(settings.get("sys_root", "/sys")))
    proc_root = str(Path(settings.get("proc_root", "/proc")))
    key = (sys_root, proc_root)
    with _LOCK:
        collector = _NETWORK.get(key)
        if collector is None:
            collector = _NETWORK[key] = NetworkDeviceAccess(Path(sys_root), Path(proc_root))
        return collector
