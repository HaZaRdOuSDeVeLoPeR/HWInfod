"""Canonical human-readable unit symbols used by HWInfod configuration.

The symbols in this registry are the units stored in Metric.unit and emitted in
cache files.  Keep this vocabulary independent of metric names and collectors.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class UnitDefinition:
    dimension: str
    # Multiplicative factor to the dimension's base unit.  These definitions
    # are metadata for validation and future conversion support; collectors do
    # not perform implicit conversions from them.
    scale: float = 1.0
    offset: float = 0.0


UNIT_DEFINITIONS: dict[str, UnitDefinition] = {
    # Dimensionless
    "1": UnitDefinition("dimensionless"),
    "%": UnitDefinition("dimensionless", 0.01),
    # Temperature (base: K)
    "K": UnitDefinition("temperature"),
    "°C": UnitDefinition("temperature", 1.0, 273.15),
    "m°C": UnitDefinition("temperature", 0.001, 273.15),
    # Rotation
    "RPM": UnitDefinition("rotational_speed"),
    # Data size (base: B)
    "B": UnitDefinition("data", 1),
    "kB": UnitDefinition("data", 1_000),
    "MB": UnitDefinition("data", 1_000_000),
    "GB": UnitDefinition("data", 1_000_000_000),
    "TB": UnitDefinition("data", 1_000_000_000_000),
    "KiB": UnitDefinition("data", 1024),
    "MiB": UnitDefinition("data", 1024**2),
    "GiB": UnitDefinition("data", 1024**3),
    "TiB": UnitDefinition("data", 1024**4),
    # Data rate (base: B/s)
    "B/s": UnitDefinition("data_rate", 1),
    "kB/s": UnitDefinition("data_rate", 1_000),
    "MB/s": UnitDefinition("data_rate", 1_000_000),
    "GB/s": UnitDefinition("data_rate", 1_000_000_000),
    "KiB/s": UnitDefinition("data_rate", 1024),
    "MiB/s": UnitDefinition("data_rate", 1024**2),
    "GiB/s": UnitDefinition("data_rate", 1024**3),
    "TiB/s": UnitDefinition("data_rate", 1024**4),
    # Time (base: s)
    "ns": UnitDefinition("time", 1e-9),
    "µs": UnitDefinition("time", 1e-6),
    "ms": UnitDefinition("time", 1e-3),
    "s": UnitDefinition("time"),
    "min": UnitDefinition("time", 60),
    "h": UnitDefinition("time", 3600),
    # Frequency / transfer rate
    "MHz": UnitDefinition("frequency", 1_000_000),
    "GHz": UnitDefinition("frequency", 1_000_000_000),
    "Hz": UnitDefinition("frequency", 1),
    "MT/s": UnitDefinition("transfer_rate"),
    # Electrical / power / energy
    "V": UnitDefinition("voltage"),
    "mV": UnitDefinition("voltage", 1e-3),
    "A": UnitDefinition("current"),
    "mA": UnitDefinition("current", 1e-3),
    "W": UnitDefinition("power"),
    "mW": UnitDefinition("power", 1e-3),
    "J": UnitDefinition("energy"),
    "mJ": UnitDefinition("energy", 1e-3),
    # Additional hardware and display dimensions used by device telemetry.
    "mm": UnitDefinition("length", 1e-3),
    "px": UnitDefinition("pixel"),
    "count": UnitDefinition("count"),
    "count/s": UnitDefinition("count_rate"),
    "cycles": UnitDefinition("cycle_count"),
    "lanes": UnitDefinition("lane_count"),
    "sectors": UnitDefinition("sector_count"),
}


def is_known_unit(unit: str) -> bool:
    """Return whether *unit* is part of the project's unit vocabulary."""
    return unit in UNIT_DEFINITIONS


def convert_value(value: int | float, source: str, target: str) -> int | float:
    """Convert between compatible registered units.

    Conversion is explicit: callers must name both units.  No collector or
    cache path applies this automatically.
    """
    if source == target:
        return value
    try:
        source_def = UNIT_DEFINITIONS[source]
        target_def = UNIT_DEFINITIONS[target]
    except KeyError as exc:
        raise ValueError(f"unknown unit: {exc.args[0]}") from exc
    if source_def.dimension != target_def.dimension:
        raise ValueError(f"incompatible units: {source} -> {target}")
    base_value = value * source_def.scale + source_def.offset
    return (base_value - target_def.offset) / target_def.scale
