from __future__ import annotations
from typing import Any
from core.models import Metric
from core.source_registry import register_source
from collectors.disk import NAMESPACE_RE, read_integer
from ._shared import disk_access, expand_field_id


def parse_block_stat(text: str) -> dict[str, int] | None:
    """Parse Linux block stat fields; all sector counters use 512-byte sectors."""
    parts = text.split()
    if len(parts) < 11:
        return None
    try:
        values = [int(value) for value in parts]
    except ValueError:
        return None
    if any(value < 0 for value in values):
        return None
    result = {
        "reads_completed": values[0],
        "reads_merged": values[1],
        "sectors_read": values[2],
        "read_time_ms": values[3],
        "writes_completed": values[4],
        "writes_merged": values[5],
        "sectors_written": values[6],
        "write_time_ms": values[7],
        "ios_in_progress": values[8],
        "io_time_ms": values[9],
        "weighted_io_time_ms": values[10],
    }
    # Discard and flush statistics were added to the block stat ABI later.
    if len(values) >= 15:
        result.update({
            "discards_completed": values[11],
            "discards_merged": values[12],
            "sectors_discarded": values[13],
            "discard_time_ms": values[14],
        })
    if len(values) >= 17:
        result.update({
            "flushes_completed": values[15],
            "flush_time_ms": values[16],
        })
    return result


_SECTOR_BYTES = 512
_GIB_BYTES = 1024 ** 3


def _transform(value: int | None, transform: str, deltas: dict[str, int] | None = None, elapsed: float | None = None, stat_field: str | None = None) -> int | float | None:
    if transform == "identity":
        return value
    if transform == "sectors_512_to_bytes":
        return value * _SECTOR_BYTES if value is not None else None
    if transform == "sectors_512_to_gib":
        return round(value * _SECTOR_BYTES / _GIB_BYTES, 6) if value is not None else None
    if transform == "delta_sectors_512_to_bytes_per_second":
        delta = deltas.get(stat_field) if deltas is not None and stat_field else None
        return round(delta * _SECTOR_BYTES / elapsed, 1) if delta is not None and elapsed and elapsed > 0 else None
    if transform == "delta_io_time_to_percent":
        delta = deltas.get(stat_field) if deltas is not None and stat_field else None
        return min(100.0, delta / (elapsed * 1000.0) * 100.0) if delta is not None and elapsed and elapsed > 0 else None
    raise ValueError(f"unsupported block sysfs transform: {transform!r}")


@register_source("block_sysfs")
def read_block_sysfs(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    collector = disk_access(locator, settings)
    result: dict[str, Metric] = {}
    namespace_fields = [field for field in fields if field["pointer"].get("scope") == "namespace"]
    io_fields = [field for field in fields if field["pointer"].get("scope") == "io"]
    invalid = [field["id"] for field in fields if field["pointer"].get("scope") not in {"namespace", "io"}]
    if invalid:
        raise ValueError(f"unsupported block sysfs scopes: {invalid}")

    if namespace_fields:
        for namespace in collector.namespaces():
            match = NAMESPACE_RE.fullmatch(namespace.name)
            if match is None:
                continue
            for field in namespace_fields:
                pointer = field["pointer"]
                path = pointer["path"]
                if path == "@namespace_id":
                    raw: int | None = int(match.group("namespace"))
                else:
                    allowed = {"size", "queue/logical_block_size", "queue/physical_block_size", "queue/minimum_io_size", "queue/optimal_io_size"}
                    if path not in allowed:
                        raise ValueError(f"unsupported block namespace sysfs path: {path!r}")
                    raw = read_integer(namespace / path)
                value = _transform(raw, pointer.get("transform", "identity"))
                result[expand_field_id(field, namespace.name)] = Metric(value, "", "sysfs")

    if io_fields:
        samples = collector.io_samples(parse_block_stat)
        for device, stats, deltas, elapsed in samples:
            for field in io_fields:
                pointer = field["pointer"]
                if pointer.get("path") != "stat":
                    raise ValueError(f"block I/O field {field['id']} must select the stat file")
                stat_field = pointer["stat_field"]
                if stat_field not in stats:
                    raw = None
                else:
                    raw = stats[stat_field]
                value = _transform(raw, pointer.get("transform", "identity"), deltas, elapsed, stat_field)
                result[expand_field_id(field, device)] = Metric(value, "", "sysfs")
    return result
