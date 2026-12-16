"""Configuration-selected DDR5 SPD EEPROM decoding."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source
from ._shared import expand_field_id, memory_access

_SLOT_RE = re.compile(r"[0-9]+-[0-9a-fA-F]{4}\Z")


def crc16_jedec(data: bytes) -> int:
    """Compute the JEDEC CRC-16 (polynomial 0x1021, initial value zero)."""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def decode_ddr5_spd(raw: bytes) -> dict[str, Any] | None:
    """Decode the conservative DDR5-family base/module fields used here.

    The decoder intentionally does not interpret XMP/EXPO profiles or
    unverified vendor-specific regions. CRC validity is reported, not used as
    a gate, so a readable but corrupt EEPROM remains diagnosable.
    """
    if len(raw) < 512 or raw[2] not in (0x12, 0x13, 0x15):
        return None

    dram_type = {0x12: "DDR5", 0x13: "LPDDR5", 0x15: "LPDDR5X"}[raw[2]]
    module_type = {
        0x01: "RDIMM", 0x02: "UDIMM", 0x03: "SODIMM", 0x04: "LRDIMM",
        0x07: "DDIMM", 0x0A: "CAMM2", 0x0B: "CUDIMM", 0x0C: "CSODIMM",
    }.get(raw[3] & 0x0F, "DIMM")

    density_gbit = {
        1: 4, 2: 8, 3: 12, 4: 16, 5: 24, 6: 32, 7: 48, 8: 64,
    }.get(raw[4] & 0x1F)
    io_width = 4 << ((raw[6] >> 5) & 0x07)
    ranks = ((raw[234] >> 3) & 0x07) + 1
    subchannels = 1 << ((raw[235] >> 5) & 0x03)
    channel_bus_width = 8 << (raw[235] & 0x07)

    capacity_gib = None
    if density_gbit and io_width and channel_bus_width >= io_width:
        capacity_gib = int(
            (density_gbit / 8)
            * (channel_bus_width / io_width)
            * subchannels
            * ranks
        )

    expected_crc = int.from_bytes(raw[510:512], "little")
    actual_crc = crc16_jedec(raw[:510])
    manufacturer_code = f"JEDEC 0x{raw[512]:02X}{raw[513]:02X}" if len(raw) >= 514 else None
    part_number = (
        raw[521:551].decode("ascii", errors="replace").strip("\x00 ")
        if len(raw) >= 551 else ""
    )
    bank_groups = {0: 1, 1: 2, 2: 4, 3: 8}.get((raw[7] >> 5) & 0x07)

    return {
        "info": 1,
        "dram_type": dram_type,
        "module_type": module_type,
        "manufacturer_code": manufacturer_code,
        "part_number": part_number,
        "ranks": ranks,
        "crc_valid": expected_crc == actual_crc,
        "capacity_gib": capacity_gib,
        "bank_groups": bank_groups,
    }


@register_source("ddr5_spd")
def read_ddr5_spd(
    locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]
) -> dict[str, Metric]:
    """Read configured SPD EEPROMs and expose only configured decoded members."""
    root = Path(settings.get("i2c_devices_root", "/sys/bus/i2c/devices"))
    eeprom_name = settings.get("eeprom_file", "eeprom")
    if (
        not isinstance(eeprom_name, str)
        or not eeprom_name
        or Path(eeprom_name).is_absolute()
        or ".." in Path(eeprom_name).parts
        or len(Path(eeprom_name).parts) != 1
    ):
        raise ValueError("ddr5_spd eeprom_file must be a safe filename")

    slots = settings.get("slots")
    if not isinstance(slots, list) or not slots or any(
        not isinstance(slot, str) or not _SLOT_RE.fullmatch(slot) for slot in slots
    ):
        raise ValueError("ddr5_spd slots must be a non-empty list of I2C device names")
    slots = tuple(dict.fromkeys(slots))

    requested: dict[str, list[dict[str, Any]]] = {}
    for field in fields:
        pointer = field["pointer"]
        member = pointer.get("member")
        if not isinstance(member, str) or not member:
            raise ValueError(f"ddr5_spd field {field['id']} requires pointer.member")
        selected = pointer.get("slot", "all")
        if selected == "all":
            selected_slots = slots
        elif isinstance(selected, str) and selected in slots:
            selected_slots = (selected,)
        else:
            raise ValueError(f"invalid SPD slot selector for {field['id']}")
        for slot in selected_slots:
            requested.setdefault(slot, []).append(field)

    result: dict[str, Metric] = {}
    access = memory_access(locator, settings)
    discovered = {path.name: path for path in access.i2c_devices(slots, root=root)}
    for slot, slot_fields in requested.items():
        try:
            raw = (discovered[slot] / eeprom_name).read_bytes()
        except OSError:
            continue
        decoded = decode_ddr5_spd(raw)
        if decoded is None:
            continue
        for field in slot_fields:
            member = field["pointer"]["member"]
            value = decoded.get(member)
            if value is None:
                continue
            field_id = expand_field_id(field, slot) if "*" in field["id"] else field["id"]
            result[field_id] = Metric(value, "", "ddr5-spd")
    return result
