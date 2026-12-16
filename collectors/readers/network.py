"""Configuration-driven Linux network telemetry acquisition."""
from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source
from ._shared import network_access


def _command(settings: dict[str, Any], command_id: str) -> dict[str, Any] | None:
    results = settings.get("_command_results", {})
    item = results.get(command_id) if isinstance(results, dict) else None
    return item if isinstance(item, dict) else None


def _stdout(settings: dict[str, Any], command_id: str) -> str | None:
    item = _command(settings, command_id)
    if item is None or item.get("returncode") != 0 or item.get("timed_out"):
        return None
    value = item.get("stdout")
    return value.strip() if isinstance(value, str) else None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _interface_type(path: Path) -> str:
    if path.name == "lo":
        return "loopback"
    if (path / "wireless").exists():
        return "wireless"
    if (path / "device").exists():
        return "ethernet"
    return "virtual"


def _pci_name_map(settings: dict[str, Any]) -> dict[str, str]:
    raw = _stdout(settings, "lspci")
    names: dict[str, str] = {}
    if raw:
        for line in raw.splitlines():
            match = re.match(r"^(\S+)\s+.*?:\s*(.+)$", line)
            if match:
                names[match.group(1).lower()] = match.group(2).strip()
    return names


def _interfaces(access, pointer: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    attributes = pointer.get("attributes", {})
    if not isinstance(attributes, dict):
        raise ValueError("network interfaces attributes must be an object")
    pci_names = _pci_name_map(settings)
    result = []
    name_key = pointer.get("name_key", "name")
    if not isinstance(name_key, str) or not name_key:
        raise ValueError("network interface name_key must be a non-empty string")
    for interface in access.interfaces():
        item: dict[str, Any] = {name_key: interface.name}
        for output_name, spec in attributes.items():
            if not isinstance(output_name, str) or not isinstance(spec, dict):
                raise ValueError("network interface attributes must map names to objects")
            kind = spec.get("kind", "sysfs")
            value: Any = None
            if kind == "type":
                value = _interface_type(interface)
            elif kind == "driver":
                try:
                    value = (interface / "device/driver").resolve(strict=True).name
                except OSError:
                    value = None
            elif kind == "pci_address":
                try:
                    device = (interface / "device").resolve(strict=True)
                    value = next((parent.name for parent in (device, *device.parents)
                                  if re.fullmatch(r"[0-9a-fA-F]{4,8}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", parent.name)), None)
                except OSError:
                    value = None
            elif kind == "pci_name":
                try:
                    device = (interface / "device").resolve(strict=True)
                    bdf = next((parent.name.lower() for parent in (device, *device.parents)
                                if re.fullmatch(r"[0-9a-fA-F]{4,8}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]", parent.name)), None)
                    value = pci_names.get(bdf) if bdf else None
                except OSError:
                    value = None
            elif kind == "sysfs":
                relative = spec.get("path")
                if not isinstance(relative, str) or not relative or relative.startswith("/") or ".." in Path(relative).parts:
                    raise ValueError(f"invalid network interface attribute path: {relative!r}")
                raw = access.read_text(interface / relative)
                value_type = spec.get("value_type", "text")
                if raw is not None:
                    try:
                        value = int(raw) if value_type == "integer" else float(raw) if value_type == "float" else raw
                        minimum = spec.get("minimum")
                        maximum = spec.get("maximum")
                        if isinstance(value, (int, float)) and (
                            (minimum is not None and value < minimum)
                            or (maximum is not None and value > maximum)
                        ):
                            value = None
                    except ValueError:
                        value = None
            else:
                raise ValueError(f"unsupported network interface attribute kind: {kind!r}")
            item[output_name] = value
        result.append(item)
    return result


def _addressing(settings: dict[str, Any], pointer: dict[str, Any]) -> dict[str, Any]:
    def decode(command_id: str) -> list[Any]:
        raw = _stdout(settings, command_id)
        if not raw:
            return []
        try:
            value = json.loads(raw)
            return value if isinstance(value, list) else []
        except ValueError:
            return []

    addresses = decode(pointer.get("address_command", "ip_address"))
    routes4 = decode(pointer.get("ipv4_route_command", "ip_default4"))
    routes6 = decode(pointer.get("ipv6_route_command", "ip_default6"))
    interfaces = []
    for interface in addresses:
        if not isinstance(interface, dict):
            continue
        addr_info = interface.get("addr_info", [])
        subkeys = pointer.get("interface_keys", {})
        if not isinstance(subkeys, dict):
            raise ValueError("network addressing interface_keys must be an object")
        interfaces.append({
            subkeys.get("name", "name"): interface.get("ifname"),
            subkeys.get("state", "state"): interface.get("operstate"),
            subkeys.get("addresses", "addresses"): [item for item in addr_info if isinstance(item, dict) and item.get("family") in ("inet", "inet6")],
        })
    dns_path = Path(pointer.get("resolv_conf", "/etc/resolv.conf"))
    dns = []
    raw_dns = _read(dns_path)
    if raw_dns:
        for line in raw_dns.splitlines():
            match = re.match(r"\s*nameserver\s+(\S+)", line)
            if match:
                dns.append(match.group(1))
    keys = pointer.get("output_keys", {})
    if not isinstance(keys, dict):
        raise ValueError("network addressing output_keys must be an object")
    return {
        keys.get("interfaces", "interfaces"): interfaces,
        keys.get("default_ipv4_routes", "default_ipv4_routes"): routes4,
        keys.get("default_ipv6_routes", "default_ipv6_routes"): routes6,
        keys.get("dns_servers", "dns_servers"): dns,
    }


def _wifi(settings: dict[str, Any], pointer: dict[str, Any]) -> list[dict[str, Any]]:
    raw = _stdout(settings, pointer.get("devices_command", "iw_devices"))
    if not raw:
        return []
    devices: list[dict[str, Any]] = []
    output_keys = pointer.get("output_keys", {})
    if not isinstance(output_keys, dict):
        raise ValueError("network wireless output_keys must be an object")
    key = lambda name: output_keys.get(name, name)
    station_keys = pointer.get("station_keys", {})
    if not isinstance(station_keys, dict):
        raise ValueError("network wireless station_keys must be an object")
    station_key = lambda name: station_keys.get(name, name)

    current: dict[str, Any] | None = None
    for line in raw.splitlines():
        match = re.match(r"\s*Interface\s+(\S+)", line)
        if match:
            current = {key("interface"): match.group(1)}
            devices.append(current)
            continue
        match = re.match(r"\s*type\s+(\S+)", line)
        if match and current is not None:
            current[key("type")] = match.group(1)

    command_results = {
        name: _command(settings, pointer.get(name + "_command", default))
        for name, default in (
            ("link", "iw_link"),
            ("info", "iw_info"),
            ("stations", "iw_station_dump"),
        )
    }
    per_instance = {
        name: result.get("per_instance", {}) if isinstance(result, dict) else {}
        for name, result in command_results.items()
    }
    sys_root = Path(settings.get("sys_root", "/sys"))

    def successful_output(results: dict[str, Any], interface_name: str) -> str | None:
        item = results.get(interface_name)
        if not isinstance(item, dict) or item.get("returncode") != 0 or item.get("timed_out"):
            return None
        value = item.get("stdout")
        return value if isinstance(value, str) else None

    def assign_match(device: dict[str, Any], text: str, source_key: str, pattern: str, converter):
        match = re.search(pattern, text, re.I | re.M)
        if match:
            try:
                device[key(source_key)] = converter(match.group(1).strip())
            except (TypeError, ValueError):
                pass

    def parse_stations(text: str) -> list[dict[str, Any]]:
        stations: list[dict[str, Any]] = []
        blocks = re.split(r"(?=^Station\s+)", text, flags=re.M)
        for block in blocks:
            header = re.match(r"^Station\s+([0-9a-fA-F:]{17})", block)
            if not header:
                continue
            station: dict[str, Any] = {station_key("mac_address"): header.group(1).lower()}
            for name, pattern, converter in (
                ("inactive_time_ms", r"^\s*inactive time:\s*(\d+)\s*ms", int),
                ("rx_bytes", r"^\s*rx bytes:\s*(\d+)", int),
                ("rx_packets", r"^\s*rx packets:\s*(\d+)", int),
                ("tx_bytes", r"^\s*tx bytes:\s*(\d+)", int),
                ("tx_packets", r"^\s*tx packets:\s*(\d+)", int),
                ("signal_dbm", r"^\s*signal:\s*(-?\d+)", int),
                ("signal_avg_dbm", r"^\s*signal avg:\s*(-?\d+)", int),
                ("tx_bitrate_mbps", r"^\s*tx bitrate:\s*([\d.]+)", float),
                ("rx_bitrate_mbps", r"^\s*rx bitrate:\s*([\d.]+)", float),
            ):
                match = re.search(pattern, block, re.I | re.M)
                if match:
                    try:
                        station[station_key(name)] = converter(match.group(1))
                    except ValueError:
                        pass
            stations.append(station)
        return stations

    for device in devices:
        interface_name = device[key("interface")]
        if not isinstance(interface_name, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", interface_name):
            continue
        mode = device.get(key("type"), "unknown")
        device[key("mode")] = mode
        info = successful_output(per_instance["info"], interface_name)
        link = successful_output(per_instance["link"], interface_name)

        # `iw dev <interface> info` reports AP identity and channel details,
        # while `iw ... link` is meaningful for client-mode association.
        if info:
            assign_match(device, info, "ssid", r"^\s*ssid\s+(.+)$", str)
            assign_match(device, info, "bssid", r"^\s*addr\s+([0-9a-f:]{17})", str)
            assign_match(device, info, "frequency_mhz", r"^\s*channel\s+\d+\s+\((\d+)\s+MHz\)", int)
            assign_match(device, info, "channel", r"^\s*channel\s+(\d+)", int)
            assign_match(device, info, "channel_width_mhz", r"\bwidth:\s*(\d+)\s*MHz", int)
            assign_match(device, info, "tx_power_dbm", r"^\s*txpower\s+(-?[\d.]+)\s+dBm", float)

        if mode.lower() == "ap":
            operstate = _read(sys_root / "class/net" / interface_name / "operstate")
            station_output = successful_output(per_instance["stations"], interface_name)
            stations = parse_stations(station_output) if station_output is not None else None
            device[key("active")] = bool(info) and operstate == "up"
            if stations is not None:
                device[key("connected_clients")] = len(stations)
                device[key("stations")] = stations
            else:
                device[key("connected_clients")] = None
                device[key("stations")] = None
            continue

        connected = bool(link) and "Not connected." not in link
        device[key("connected")] = connected
        if connected and link:
            assign_match(device, link, "ssid", r"\bSSID:\s*(.+)", str)
            assign_match(device, link, "bssid", r"\bConnected to\s+([0-9a-f:]+)", str)
            assign_match(device, link, "frequency_mhz", r"\bfreq:\s*(\d+)", int)
            assign_match(device, link, "signal_dbm", r"\bsignal:\s*(-?\d+)", int)
            assign_match(device, link, "tx_bitrate_mbps", r"\btx bitrate:\s*([\d.]+)", float)
    return devices


def _protocol_value(access, pointer: dict[str, Any], field_id: str):
    path = pointer.get("path", "net/snmp")
    if not isinstance(path, str) or path.startswith("/") or ".." in Path(path).parts:
        raise ValueError(f"invalid protocol statistics path for {field_id}")
    protocol = pointer.get("protocol")
    key = pointer.get("key")
    if not isinstance(protocol, str) or not isinstance(key, str):
        raise ValueError(f"protocol and key are required for {field_id}")
    raw = access.read_text(access.proc_root / path)
    if raw is None:
        return None
    lines = [line.split() for line in raw.splitlines()]
    for index in range(len(lines) - 1):
        header, values = lines[index], lines[index + 1]
        if header and values and header[0].rstrip(":") == protocol and values[0].rstrip(":") == protocol:
            names, numbers = header[1:], values[1:]
            if key in names:
                position = names.index(key)
                if position < len(numbers):
                    try:
                        return int(numbers[position])
                    except ValueError:
                        return None
    return None


@register_source("network")
def read_network(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    access = network_access(locator, settings)
    result: dict[str, Metric] = {}
    for field in fields:
        pointer = field["pointer"]
        operation = pointer.get("operation")
        field_id = field["id"]
        if operation == "interfaces":
            value = _interfaces(access, pointer, settings)
        elif operation == "counters":
            selected = pointer.get("counters")
            rate_fields = pointer.get("rate_fields", {})
            if not isinstance(selected, list) or not selected or any(not isinstance(name, str) for name in selected):
                raise ValueError(f"invalid counter list for {field_id}")
            if not isinstance(rate_fields, dict) or any(not isinstance(output, str) or counter not in selected for output, counter in rate_fields.items()):
                raise ValueError(f"invalid rate_fields for {field_id}")
            samples = access.counter_samples(selected, list(rate_fields.values()))
            value = {
                name: ({key: row["counters"].get(key) for key in selected}
                       | {output: row["rates"].get(counter) for output, counter in rate_fields.items()})
                for name, row in samples.items()
            }
        elif operation == "addressing":
            value = _addressing(settings, pointer)
        elif operation == "wireless":
            value = _wifi(settings, pointer)
        elif operation == "public_ip":
            command_id = pointer.get("command")
            raw = _stdout(settings, command_id) if isinstance(command_id, str) else None
            value = None
            if raw:
                try:
                    parsed = ipaddress.ip_address(raw.strip())
                    expected = pointer.get("version")
                    value = str(parsed) if expected in (None, parsed.version) else None
                except ValueError:
                    value = None
        elif operation == "protocol_counter":
            value = _protocol_value(access, pointer, field_id)
            if value is not None and pointer.get("rate", False):
                value = access.protocol_rate(field_id, value)
        else:
            raise ValueError(f"unsupported network operation for {field_id}: {operation!r}")
        result[field_id] = Metric(value, field.get("unit", ""), "network")
    return result
