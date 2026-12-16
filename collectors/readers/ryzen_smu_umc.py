"""Configuration-selected Raphael UMC register decoding over ryzen_smu SMN."""
from __future__ import annotations

import errno
import os
import struct
import threading
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source


class ReadOnlySMNTransport:
    """Read one SMN register using the driver's write-request/read-result ABI.

    The ryzen_smu driver's ``smn`` sysfs attribute uses separate open/write and
    open/read transactions. Its result slot is global, so all instances in
    this process share one lock. This transport never sends a register-write
    payload.
    """

    _transaction_lock = threading.Lock()

    def __init__(self, attribute: Path):
        self.attribute = attribute

    def read(self, address: int) -> int:
        if isinstance(address, bool) or not isinstance(address, int) or not 0 <= address <= 0xFFFFFFFF or address & 3:
            raise ValueError("SMN address must be an aligned 32-bit integer")
        request = struct.pack("<I", address)
        with self._transaction_lock:
            write_fd = os.open(self.attribute, os.O_WRONLY | os.O_CLOEXEC)
            try:
                written = os.write(write_fd, request)
                if written != 4:
                    raise OSError(errno.EIO, f"short SMN address write at 0x{address:08X}")
            finally:
                os.close(write_fd)
            read_fd = os.open(self.attribute, os.O_RDONLY | os.O_CLOEXEC)
            try:
                response = os.read(read_fd, 4)
                if len(response) != 4:
                    raise OSError(errno.EIO, f"short SMN response at 0x{address:08X}")
            finally:
                os.close(read_fd)
        value = struct.unpack("<I", response)[0]
        if value == 0xFFFFFFFF:
            raise OSError(errno.EIO, f"invalid SMN value at 0x{address:08X}")
        return value


def _bits(value: int, high: int, low: int) -> int:
    return (value >> low) & ((1 << (high - low + 1)) - 1)


def _optional_read(read_fn, address: int) -> int | None:
    try:
        return read_fn(address)
    except OSError:
        return None


def decode_raphael_umc_channel(read_fn, channel: int) -> dict[str, int | float | bool] | None:
    """Decode the experimentally validated Raphael DDR5/LPDDR5 UMC fields."""
    if isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel < 12:
        raise ValueError("Raphael UMC channel must be in range 0..11")
    base = channel << 20
    if read_fn(base | 0x50DF0) & (1 << 19):
        return None
    cs_cfg = [read_fn(base | (0x50000 + cs * 4)) for cs in range(4)]
    if not any(value & 1 for value in cs_cfg):
        return None
    cfg = read_fn(base | 0x50100)
    dram_code = cfg & 0x03
    if dram_code not in (1, 3):
        return None

    pstate = read_fn(base | 0x50D6C) & 0x07
    if pstate > 3:
        pstate = 0
    elif pstate:
        remapped = read_fn(base | (0x50200 + pstate * 0x100))
        if remapped in (0, 0xFFFFFFFF) or not (remapped & 0xFFFF):
            pstate = 0
    offset = pstate * 0x100
    addresses = {
        "r200": 0x50200, "r204": 0x50204, "r208": 0x50208,
        "r20c": 0x5020C, "r210": 0x50210, "r214": 0x50214,
        "r218": 0x50218, "r220": 0x50220, "r224": 0x50224,
        "r228": 0x50228, "r230": 0x50230, "r234": 0x50234,
    }
    r = {name: read_fn(base | (address + offset)) for name, address in addresses.items()}
    mclk = float(_bits(r["r200"], 15, 0))
    if not 100.0 <= mclk <= 10000.0:
        return None
    wck_mode = _bits(r["r200"], 27, 26)
    rate_multiplier = (8 if wck_mode == 2 else 4 if wck_mode == 1 else 2) if dram_code == 3 else 2
    r12c = read_fn(base | 0x5012C)

    fields: dict[str, int | float | bool] = {
        "mclk_mhz": mclk,
        "active_pstate": pstate,
        "pstate_mapping_validated": pstate == 0,
        "data_rate_mts": int(mclk * rate_multiplier),
        "ecc_enabled": bool(cfg & (1 << 12)),
        "cmd_2t": bool(r["r200"] & (1 << 17)),
        "gear_down_mode": bool(r["r200"] & (1 << 18)),
        "tcl": _bits(r["r204"], 5, 0), "tras": _bits(r["r204"], 14, 8),
        "trcd_rd": _bits(r["r204"], 21, 16), "trcd_wr": _bits(r["r204"], 29, 24),
        "trc": _bits(r["r208"], 7, 0), "trp": _bits(r["r208"], 21, 16),
        "trrds": _bits(r["r20c"], 4, 0), "trrdl": _bits(r["r20c"], 12, 8),
        "trtp": _bits(r["r20c"], 28, 24), "tfaw": _bits(r["r210"], 7, 0),
        "tcwl": _bits(r["r214"], 5, 0), "twtrs": _bits(r["r214"], 12, 8),
        "twtrl": _bits(r["r214"], 22, 16), "twr": _bits(r["r218"], 7, 0),
        "trefi": _bits(r["r230"], 15, 0),
        "trdrdscl": _bits(r["r220"], 29, 24), "trdrdsc": _bits(r["r220"], 19, 16),
        "trdrdsd": _bits(r["r220"], 11, 8), "trdrddd": _bits(r["r220"], 3, 0),
        "twrwrscl": _bits(r["r224"], 29, 24), "twrwrsc": _bits(r["r224"], 19, 16),
        "twrwrsd": _bits(r["r224"], 11, 8), "twrwrdd": _bits(r["r224"], 3, 0),
        "twrrd": _bits(r["r228"], 3, 0), "trdwr": _bits(r["r228"], 13, 8),
        "tmrd": _bits(r["r234"], 5, 0), "tmod": _bits(r["r234"], 13, 8),
        "tmrd_pda": _bits(r["r234"], 21, 16), "tmod_pda": _bits(r["r234"], 29, 24),
        "power_down_enabled": bool(r12c & (1 << 28)),
        "refresh_mode_code": _bits(r12c, 18, 16),
    }

    for address, members in (
        (0x50250, (("tstagsb", 8, 0), ("tstag", 26, 16))),
        (0x50254, (("txp", 5, 0), ("tcacsh", 13, 8), ("tcpded", 20, 16), ("tcke", 28, 24))),
        (0x50258, (("rddata_en", 6, 0), ("tphywrl", 15, 8), ("tphyrdl", 23, 16), ("tphywrd", 26, 24))),
    ):
        value = _optional_read(read_fn, base | (address + offset))
        if value is not None:
            for name, high, low in members:
                fields[name] = _bits(value, high, low)

    for address, name, mask in (
        (0x500D0, "bank_group_swap", 0x3F000000),
        (0x500D4, "bank_group_swap_alt", 0x00000F00),
    ):
        value = _optional_read(read_fn, base | address)
        if value is not None:
            fields[name] = bool(value & mask)

    refresh = []
    for cs, cs_value in enumerate(cs_cfg):
        if not cs_value & 1:
            continue
        raw = _optional_read(read_fn, base | (0x50260 + cs * 4 + offset))
        raw_sb = _optional_read(read_fn, base | (0x502C0 + cs * 4 + offset))
        if raw is None:
            continue
        trfc1, trfc2 = _bits(raw, 15, 0), _bits(raw, 31, 16)
        fields[f"cs{cs}_trfc1"], fields[f"cs{cs}_trfc2"] = trfc1, trfc2
        trfcsb = None
        if raw_sb is not None:
            trfcsb = _bits(raw_sb, 10, 0)
            fields[f"cs{cs}_trfcsb"] = trfcsb
            fields[f"cs{cs}_trefsbrd"] = _bits(raw_sb, 23, 16)
        refresh.append((trfc1, trfc2, trfcsb))
    if refresh:
        fields["trfc1"], fields["trfc2"], trfcsb = refresh[0]
        fields["trfc1_ns"] = fields["trfc1"] * 1000.0 / mclk
        if trfcsb is not None:
            fields["trfcsb"] = trfcsb

    trc_pb, trp_pb = _bits(r["r208"], 15, 8), _bits(r["r208"], 29, 24)
    if trc_pb:
        fields["trc_pb"] = trc_pb
    if trp_pb:
        fields["trp_pb"] = trp_pb
    fields["trefi_ns"] = fields["trefi"] * 1000.0 / mclk
    fields["active_pstate"] = pstate
    fields["pstate_mapping_validated"] = pstate == 0
    return fields


@register_source("ryzen_smu_umc")
def read_ryzen_smu_umc(
    locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]
) -> dict[str, Metric]:
    """Read configured UMC channels and expose only configured decoded members."""
    root = Path(settings.get("driver_root", "/sys/kernel/ryzen_smu_drv"))
    attribute = settings.get("smn_file", "smn")
    if not isinstance(attribute, str) or not attribute or Path(attribute).is_absolute() or ".." in Path(attribute).parts:
        raise ValueError("ryzen_smu_umc smn_file must be a safe relative path")
    channel_setting = settings.get("channels", "active")
    if channel_setting == "active":
        channels = range(12)
    elif isinstance(channel_setting, list) and channel_setting and all(
        isinstance(channel, int) and not isinstance(channel, bool) and 0 <= channel < 12
        for channel in channel_setting
    ):
        channels = tuple(dict.fromkeys(channel_setting))
    else:
        raise ValueError("ryzen_smu_umc channels must be 'active' or a non-empty list of channel indices")

    requested = {}
    for field in fields:
        pointer = field["pointer"]
        member = pointer.get("member")
        if not isinstance(member, str) or not member:
            raise ValueError(f"ryzen_smu_umc field {field['id']} requires pointer.member")
        selected = pointer.get("channel", "all")
        if selected == "all":
            selected_channels = channels
        elif isinstance(selected, int) and not isinstance(selected, bool) and selected in channels:
            selected_channels = (selected,)
        else:
            raise ValueError(f"invalid UMC channel selector for {field['id']}")
        instance_prefix = pointer.get("instance_prefix", "")
        if not isinstance(instance_prefix, str) or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for ch in instance_prefix):
            raise ValueError(f"invalid UMC instance_prefix for {field['id']}")
        for channel in selected_channels:
            requested.setdefault(channel, []).append((field, member, pointer.get("optional", False), instance_prefix))

    transport = ReadOnlySMNTransport(root / attribute)
    result: dict[str, Metric] = {}
    for channel, channel_fields in requested.items():
        try:
            decoded = decode_raphael_umc_channel(transport.read, channel)
        except OSError:
            continue
        if decoded is None:
            continue
        for field, member, optional, instance_prefix in channel_fields:
            if member not in decoded:
                if optional:
                    continue
                raise ValueError(f"configured UMC member {member!r} is unavailable for channel {channel}")
            field_id = field["id"]
            if "*" in field_id:
                from ._shared import expand_field_id
                field_id = expand_field_id(field, f"{instance_prefix}{channel}")
            result[field_id] = Metric(decoded[member], "", "ryzen-smu-umc")
    return result
