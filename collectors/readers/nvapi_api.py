from __future__ import annotations
import ctypes
import struct
import threading
import time
from typing import Any

class NVAPIAccess:
    """Small read-only NVAPI wrapper for thermal sensors and voltage rails."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._library: Any = None
        self._query: Any = None
        self._initialized = False
        self._handles: list[Any] | None = None
        self._thermal_function: Any = None
        self._voltage_function: Any = None
        self._retry_at = 0.0
        self._initialization_error: str | None = None

    def _initialize(self, request: dict[str, Any]) -> None:
        if self._initialized:
            return
        if time.monotonic() < self._retry_at:
            raise RuntimeError(self._initialization_error or "NVAPI initialization is temporarily unavailable")
        try:
            self._initialize_once(request)
        except (OSError, AttributeError, TypeError, RuntimeError, ctypes.ArgumentError) as exc:
            self._initialization_error = str(exc)
            self._retry_at = time.monotonic() + 30.0
            raise

    def _initialize_once(self, request: dict[str, Any]) -> None:
        self._library = ctypes.CDLL("libnvidia-api.so.1")
        self._query = self._library.nvapi_QueryInterface
        self._query.restype = ctypes.c_void_p
        self._query.argtypes = [ctypes.c_uint32]
        initialize_ptr = self._query(request["entrypoints"]["initialize"])
        if not initialize_ptr:
            raise RuntimeError("NvAPI_Initialize entry point unavailable")
        initialize = ctypes.CFUNCTYPE(ctypes.c_int)(initialize_ptr)
        status = int(initialize())
        if status != 0:
            raise RuntimeError(f"NvAPI_Initialize failed: 0x{status & 0xffffffff:08x}")

        enum_ptr = self._query(request["entrypoints"]["enumerate_gpus"])
        if not enum_ptr:
            raise RuntimeError("NvAPI_EnumPhysicalGPUs entry point unavailable")
        enum_gpus = ctypes.CFUNCTYPE(
            ctypes.c_int, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32)
        )(enum_ptr)
        handles = (ctypes.c_void_p * 64)()
        count = ctypes.c_uint32(0)
        status = int(enum_gpus(handles, ctypes.byref(count)))
        if status != 0:
            raise RuntimeError(f"NvAPI_EnumPhysicalGPUs failed: 0x{status & 0xffffffff:08x}")
        self._handles = [handles[index] for index in range(min(count.value, 64))]

        signature = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        # Resolve both optional entry points during API setup. Actual sensor
        # calls remain conditional on the configured fields in read().
        thermal_ptr = self._query(request["entrypoints"]["thermal_sensors"])
        voltage_ptr = self._query(request["entrypoints"]["voltage_rails"])
        self._thermal_function = signature(thermal_ptr) if thermal_ptr else None
        self._voltage_function = signature(voltage_ptr) if voltage_ptr else None
        self._initialized = True
        self._retry_at = 0.0
        self._initialization_error = None

    @staticmethod
    def _decode_temperature(raw: int, spec: dict[str, Any]) -> float | None:
        value = raw / spec["divisor"]
        lower, upper = spec["valid_range"]
        if raw <= 0 or not lower < value <= upper:
            return None
        return round(value, spec["precision"])

    def read(self, gpu_index: int, request: dict[str, Any]) -> dict[str, Any]:
        """Execute configured NVAPI requests and expose source-shaped readings."""
        with self._lock:
            result: dict[str, Any] = {
                "thermal": {"sensors": [], "available": False, "api_version": None, "error": None},
                "voltage": {"core": None, "available": False, "error": None},
                "availability": {"api": False, "thermal": False, "voltage": False, "thermal_sensors": [], "memory_temperature": False},
                "errors": {"initialization": None},
            }
            try:
                self._initialize(request)
                result["availability"]["api"] = True
                assert self._handles is not None
                if gpu_index < 0 or gpu_index >= len(self._handles):
                    raise RuntimeError(f"NVAPI GPU index {gpu_index} is unavailable")
                handle = self._handles[gpu_index]

                thermal_spec = request.get("thermal")
                if thermal_spec and self._thermal_function is not None:
                    attempts = [thermal_spec["v2"], thermal_spec.get("v1")]
                    for attempt in attempts:
                        if attempt is None:
                            continue
                        size = attempt["buffer_size"]
                        buffer = ctypes.create_string_buffer(size)
                        struct.pack_into("<II", buffer, 0, attempt["version"], attempt["mask"])
                        status = int(self._thermal_function(handle, buffer))
                        if status != 0:
                            continue
                        count = attempt["sensor_count"]
                        offset = attempt["values_offset"]
                        raw_values = struct.unpack_from(f"<{count}i", buffer, offset)
                        decode = thermal_spec["temperature"]
                        result["thermal"]["sensors"] = [self._decode_temperature(raw, decode) for raw in raw_values]
                        result["thermal"]["available"] = any(value is not None for value in result["thermal"]["sensors"])
                        result["thermal"]["api_version"] = attempt["api_version"]
                        result["availability"]["thermal"] = result["thermal"]["available"]
                        result["availability"]["thermal_sensors"] = [value is not None for value in result["thermal"]["sensors"]]
                        # Channel 7 is the empirically validated VRAM temperature.
                        # The legacy v1 structure has only three values and cannot
                        # identify that channel, so memory remains unavailable there.
                        result["availability"]["memory_temperature"] = (
                            attempt["api_version"] == 2
                            and len(result["thermal"]["sensors"]) > 7
                            and result["thermal"]["sensors"][7] is not None
                        )
                        break
                    else:
                        result["thermal"]["error"] = "configured NVAPI thermal requests failed"
                elif thermal_spec:
                    result["thermal"]["error"] = "NVAPI thermal entry point unavailable"

                voltage_spec = request.get("voltage")
                if voltage_spec and self._voltage_function is not None:
                    buffer = ctypes.create_string_buffer(voltage_spec["buffer_size"])
                    struct.pack_into("<I", buffer, 0, voltage_spec["version"])
                    status = int(self._voltage_function(handle, buffer))
                    if status == 0:
                        raw = struct.unpack_from("<I", buffer, voltage_spec["value_offset"])[0]
                        value = raw / voltage_spec["divisor"]
                        lower, upper = voltage_spec["valid_range"]
                        if lower <= value <= upper:
                            result["voltage"]["core"] = round(value, voltage_spec["precision"])
                            result["voltage"]["available"] = True
                            result["availability"]["voltage"] = True
                    else:
                        result["voltage"]["error"] = "configured NVAPI voltage request failed"
                elif voltage_spec:
                    result["voltage"]["error"] = "NVAPI voltage entry point unavailable"
            except (OSError, AttributeError, TypeError, ValueError, RuntimeError, ctypes.ArgumentError) as exc:
                result["errors"]["initialization"] = str(exc)
            return result

_NVAPI = NVAPIAccess()
