from __future__ import annotations
import atexit
import ctypes
import threading
import time
from typing import Any

try:
    import pynvml  # type: ignore[import-not-found]
except ImportError:
    pynvml = None

from collectors.gpu import _decode_text, _normalize_bus_id

class _NvmlMemoryV2(ctypes.Structure):
    """ABI layout of nvmlMemory_v2_t from nvml.h."""

    _fields_ = [
        ("version", ctypes.c_uint),
        ("total", ctypes.c_uint64),
        ("reserved", ctypes.c_uint64),
        ("free", ctypes.c_uint64),
        ("used", ctypes.c_uint64),
    ]


_NVML_MEMORY_V2_VERSION = ctypes.sizeof(_NvmlMemoryV2) | (2 << 24)


class _NvmlFanSpeedInfoV1(ctypes.Structure):
    """ABI layout of nvmlFanSpeedInfo_v1_t from nvml.h."""

    _fields_ = [("version", ctypes.c_uint), ("fan", ctypes.c_uint), ("speed", ctypes.c_uint)]


_NVML_FAN_SPEED_INFO_V1_VERSION = ctypes.sizeof(_NvmlFanSpeedInfoV1) | (1 << 24)


class NVMLAccess:
    """Process-wide NVML lifecycle and small direct wrappers for missing APIs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._initialized = False
        self._initialize_retry_at = 0.0
        self._native_library: Any = None
        self._devices: dict[tuple[int, str | None], tuple[Any, dict[str, Any]]] = {}
        self._device_retry_at: dict[tuple[int, str | None], float] = {}

    def initialize(self) -> bool:
        with self._lock:
            if self._initialized:
                return True
            if pynvml is None or time.monotonic() < self._initialize_retry_at:
                return False
            try:
                pynvml.nvmlInit()
            except Exception:
                self._initialize_retry_at = time.monotonic() + 30.0
                return False
            self._initialized = True
            self._initialize_retry_at = 0.0
            return True

    def shutdown(self) -> None:
        with self._lock:
            if self._initialized and pynvml is not None:
                try:
                    pynvml.nvmlShutdown()
                except Exception:
                    pass
            self._initialized = False
            self._initialize_retry_at = 0.0
            self._devices.clear()
            self._device_retry_at.clear()

    def query(self, handle: Any, function_name: str, *args: Any) -> Any:
        if not self.initialize() or pynvml is None:
            return None
        function = getattr(pynvml, function_name, None)
        if function is None:
            return None
        try:
            return function(handle, *args)
        except Exception:
            return None

    def call(self, function_name: str, *args: Any) -> Any:
        if not self.initialize() or pynvml is None:
            return None
        function = getattr(pynvml, function_name, None)
        if function is None:
            return None
        try:
            return function(*args)
        except Exception:
            return None

    def device(self, index: int = 0, pci_bus_id: str | None = None) -> tuple[Any, dict[str, Any]] | None:
        wanted_bus = _normalize_bus_id(pci_bus_id) if pci_bus_id else None
        key = (index, wanted_bus)
        with self._lock:
            if key in self._devices:
                return self._devices[key]
            if time.monotonic() < self._device_retry_at.get(key, 0.0):
                return None
            if not self.initialize() or pynvml is None:
                self._device_retry_at[key] = time.monotonic() + 30.0
                return None
            try:
                nvml_instance = pynvml
                count = int(pynvml.nvmlDeviceGetCount())
                selected = None
                for device_index in range(count):
                    handle = pynvml.nvmlDeviceGetHandleByIndex(device_index)
                    pci = self._safe(lambda: nvml_instance.nvmlDeviceGetPciInfo(handle))
                    bus_id = _normalize_bus_id(getattr(pci, "busId", None)) if pci is not None else None
                    if wanted_bus is not None:
                        if bus_id == wanted_bus:
                            selected = (device_index, handle, bus_id)
                            break
                    elif device_index == index:
                        selected = (device_index, handle, bus_id)
                        break
                if selected is None:
                    self._device_retry_at[key] = time.monotonic() + 30.0
                    return None
                device_index, handle, bus_id = selected
                name = self._safe(lambda: nvml_instance.nvmlDeviceGetName(handle))
                uuid = self._safe(lambda: nvml_instance.nvmlDeviceGetUUID(handle))
                info = {
                    "index": device_index,
                    "name": _decode_text(name),
                    "uuid": _decode_text(uuid),
                    "pci_bus_id": bus_id,
                }
                self._devices[key] = (handle, info)
                self._device_retry_at.pop(key, None)
                return self._devices[key]
            except Exception:
                self._device_retry_at[key] = time.monotonic() + 30.0
                return None

    @staticmethod
    def _safe(function):
        try:
            return function()
        except Exception:
            return None

    def _native(self):
        with self._lock:
            if self._native_library is None:
                try:
                    self._native_library = ctypes.CDLL("libnvidia-ml.so.1")
                except OSError:
                    return None
            return self._native_library

    @staticmethod
    def _native_handle(handle: Any) -> ctypes.c_void_p:
        try:
            return ctypes.cast(handle, ctypes.c_void_p)
        except (TypeError, ctypes.ArgumentError):
            value = getattr(handle, "value", handle)
            return ctypes.c_void_p(value)

    def memory_info(self, handle: Any, native_function: str, fallback_function: str) -> dict[str, int | None] | Any:
        """Return VRAM values, preserving NVML v2's separate reserved field."""
        library = self._native()
        if library is not None:
            try:
                function = getattr(library, native_function)
                function.restype = ctypes.c_int
                function.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlMemoryV2)]
                value = _NvmlMemoryV2()
                value.version = _NVML_MEMORY_V2_VERSION
                status = function(self._native_handle(handle), ctypes.byref(value))
                if status == 0 and value.total > 0 and value.free <= value.total and value.used <= value.total:
                    return {
                        "total": int(value.total),
                        "used": int(value.used),
                        "free": int(value.free),
                        "reserved": int(value.reserved),
                    }
            except (OSError, AttributeError, TypeError, ctypes.ArgumentError):
                pass
        # The v1 API result omits the separate reserved-memory field.
        value = self.query(handle, fallback_function)
        if value is None:
            return None
        try:
            return {
                "total": int(value.total),
                "used": int(value.used),
                "free": int(value.free),
                "reserved": None,
            }
        except (AttributeError, TypeError, ValueError):
            return None

    def fan_speed_rpm(self, handle: Any, function_name: str, fan: int = 0) -> int | None:
        library = self._native()
        if library is None:
            return None
        try:
            function = getattr(library, function_name)
            function.restype = ctypes.c_int
            function.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlFanSpeedInfoV1)]
            info = _NvmlFanSpeedInfoV1()
            info.version = _NVML_FAN_SPEED_INFO_V1_VERSION
            info.fan = int(fan)
            status = function(self._native_handle(handle), ctypes.byref(info))
            return int(info.speed) if status == 0 else None
        except (OSError, AttributeError, TypeError, ValueError, ctypes.ArgumentError):
            return None

    def power_limit_constraints(self, handle: Any, function_name: str) -> tuple[int, int] | None:
        library = self._native()
        if library is None:
            return None
        try:
            function = getattr(library, function_name)
            function.restype = ctypes.c_int
            function.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)
            ]
            minimum, maximum = ctypes.c_uint(), ctypes.c_uint()
            status = function(
                self._native_handle(handle), ctypes.byref(minimum), ctypes.byref(maximum)
            )
            return (minimum.value, maximum.value) if status == 0 else None
        except (OSError, AttributeError, TypeError, ctypes.ArgumentError):
            return None

    def encoder_decoder_utilization(self, handle: Any, which: str, function_name: str, native_function: str) -> int | None:
        if which not in ("Encoder", "Decoder"):
            raise ValueError("which must be Encoder or Decoder")
        value = self.query(handle, function_name)
        if isinstance(value, (tuple, list)) and value:
            try:
                return int(value[0])
            except (TypeError, ValueError):
                return None
        library = self._native()
        if library is None:
            return None
        try:
            function = getattr(library, native_function)
            function.restype = ctypes.c_int
            function.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)
            ]
            utilization, period = ctypes.c_uint(), ctypes.c_uint()
            status = function(
                self._native_handle(handle), ctypes.byref(utilization), ctypes.byref(period)
            )
            return int(utilization.value) if status == 0 else None
        except (OSError, AttributeError, TypeError, ctypes.ArgumentError):
            return None

    def throttle_reasons(self, handle: Any, function_name: str, labels: list[dict[str, str]]) -> list[str] | None:
        """Return decoded current clock-event reasons, not the raw NVML mask.

        This follows NVML's event-reason API and the explicit reason catalogue
        used by the hardware validation script. In particular, it avoids
        enumerating generic mask constants such as ``All`` as active reasons.
        """
        value = self.query(handle, function_name)
        if value is None:
            return None
        mask = int(value)
        if mask == 0:
            return ["None"]
        active: list[str] = []
        known_mask = 0
        if pynvml is not None:
            for item in labels:
                flag = getattr(pynvml, item["constant"], None)
                if isinstance(flag, int) and flag > 0:
                    known_mask |= flag
                    if mask & flag:
                        active.append(item["label"])
        unknown = mask & ~known_mask
        if unknown:
            active.append(f"Unknown (0x{unknown:x})")
        return active or ["None"]

    def architecture_name(self, handle: Any, function_name: str) -> str | None:
        value = self.query(handle, function_name)
        if value is None or pynvml is None:
            return None
        for name in dir(pynvml):
            if name.startswith("NVML_DEVICE_ARCH_") and getattr(pynvml, name, object()) == value:
                return name.removeprefix("NVML_DEVICE_ARCH_").replace("_", " ").title()
        return str(value)





_NVML = NVMLAccess()
atexit.register(_NVML.shutdown)
