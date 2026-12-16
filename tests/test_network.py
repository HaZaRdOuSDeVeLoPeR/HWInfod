from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from collectors.network import NetworkDeviceAccess
from collectors.readers.network import read_network


class NetworkCollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sys_root = self.root / "sys"
        self.proc_root = self.root / "proc"
        self.interface = self.sys_root / "class/net/enp1s0"
        self.interface.mkdir(parents=True)
        self.proc_root.mkdir(parents=True)
        self.access = NetworkDeviceAccess(self.sys_root, self.proc_root)

    def tearDown(self):
        self.access.close()
        self.tmp.cleanup()

    def write(self, path: Path, value: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def test_interface_inventory_reads_configured_attributes(self):
        for name, value in {
            "ifindex": "2", "operstate": "up", "address": "02:00:00:00:00:01",
            "mtu": "1500", "speed": "1000", "duplex": "full", "carrier": "1",
        }.items():
            self.write(self.interface / name, value)
        field = {"id": "interfaces", "datatype": "json", "pointer": {
            "operation": "interfaces", "attributes": {
                "type": {"kind": "type"}, "ifindex": {"path": "ifindex", "value_type": "integer"},
                "mac_address": {"path": "address"}, "speed_mbps": {"path": "speed", "value_type": "integer"},
            }
        }}
        values = read_network({}, {"sys_root": str(self.sys_root), "proc_root": str(self.proc_root)}, (field,))
        interface = values["interfaces"].value[0]
        self.assertEqual(interface["name"], "enp1s0")
        self.assertEqual(interface["type"], "virtual")
        self.assertEqual(interface["ifindex"], 2)
        self.assertEqual(interface["speed_mbps"], 1000)

    def test_counter_rates_use_per_interface_monotonic_deltas(self):
        stats = self.interface / "statistics"
        first = {"rx_bytes": 1000, "rx_packets": 10, "rx_errors": 0, "rx_dropped": 0,
                 "tx_bytes": 500, "tx_packets": 5, "tx_errors": 0, "tx_dropped": 0}
        for name, value in first.items():
            self.write(stats / name, str(value))
        initial = self.access.counter_samples(list(first), ["rx_bytes", "tx_bytes"])["enp1s0"]
        self.assertIsNone(initial["rates"]["rx_bytes"])
        self.assertIsNone(initial["rates"]["tx_bytes"])
        time.sleep(0.01)
        for name, value in {"rx_bytes": 2000, "tx_bytes": 1000}.items():
            self.write(stats / name, str(value))
        updated = self.access.counter_samples(list(first), ["rx_bytes", "tx_bytes"])["enp1s0"]
        self.assertGreater(updated["rates"]["rx_bytes"], 0)
        self.assertGreater(updated["rates"]["tx_bytes"], 0)

    def test_protocol_counters_and_retransmission_rate(self):
        path = self.proc_root / "net/snmp"
        self.write(path, "Tcp: RtoAlgorithm RtoMin RtoMax MaxConn ActiveOpens PassiveOpens AttemptFails EstabResets CurrEstab InSegs OutSegs RetransSegs InErrs OutRsts\nTcp: 1 200 120000 -1 2 3 0 0 4 100 90 7 0 1\n")
        fields = (
            {"id": "tcp_established", "datatype": "integer", "unit": "count", "pointer": {"operation": "protocol_counter", "protocol": "Tcp", "key": "CurrEstab"}},
            {"id": "tcp_retrans", "datatype": "integer", "unit": "count", "pointer": {"operation": "protocol_counter", "protocol": "Tcp", "key": "RetransSegs"}},
        )
        values = read_network({}, {"sys_root": str(self.sys_root), "proc_root": str(self.proc_root)}, fields)
        self.assertEqual(values["tcp_established"].value, 4)
        self.assertEqual(values["tcp_retrans"].value, 7)

    def test_addressing_uses_captured_ip_command_results_and_resolv_conf(self):
        resolv = self.root / "resolv.conf"
        self.write(resolv, "nameserver 1.1.1.1\nnameserver 2606:4700:4700::1111\n")
        settings = {"sys_root": str(self.sys_root), "proc_root": str(self.proc_root), "_command_results": {
            "ip_address": {"returncode": 0, "stdout": '[{"ifname":"enp1s0","operstate":"UP","addr_info":[{"family":"inet","local":"192.0.2.2"}]}]'},
            "ip_default4": {"returncode": 0, "stdout": '[{"dst":"default","gateway":"192.0.2.1"}]'},
            "ip_default6": {"returncode": 0, "stdout": '[]'},
        }}
        field = {"id": "addressing", "datatype": "json", "pointer": {"operation": "addressing", "resolv_conf": str(resolv)}}
        value = read_network({}, settings, (field,))["addressing"].value
        self.assertEqual(value["interfaces"][0]["name"], "enp1s0")
        self.assertEqual(value["default_ipv4_routes"][0]["gateway"], "192.0.2.1")
        self.assertEqual(value["dns_servers"], ["1.1.1.1", "2606:4700:4700::1111"])

    def test_wireless_parses_per_interface_iw_link_output(self):
        settings = {"sys_root": str(self.sys_root), "proc_root": str(self.proc_root), "_command_results": {
            "iw_devices": {"returncode": 0, "stdout": "phy#0\n\tInterface wlan0\n\t\ttype managed\n"},
            "iw_link": {"per_instance": {"wlan0": {"returncode": 0, "stdout": "Connected to aa:bb:cc:dd:ee:ff (on wlan0)\n\tSSID: TestNet\n\tfreq: 5180\n\tsignal: -48 dBm\n\ttx bitrate: 866.7 MBit/s\n"}}},
        }}
        field = {"id": "wifi", "datatype": "json", "pointer": {"operation": "wireless"}}
        value = read_network({}, settings, (field,))["wifi"].value[0]
        self.assertTrue(value["connected"])
        self.assertEqual(value["ssid"], "TestNet")
        self.assertEqual(value["signal_dbm"], -48)
        self.assertEqual(value["tx_bitrate_mbps"], 866.7)

    def test_wireless_access_point_reports_channel_and_connected_stations(self):
        interface = self.sys_root / "class/net/wlan0"
        self.write(interface / "operstate", "up")
        self.write(interface / "wireless", "")
        station_dump = """Station aa:bb:cc:dd:ee:01 (on wlan0)
        inactive time: 12 ms
        rx bytes: 123456
        rx packets: 321
        tx bytes: 654321
        tx packets: 456
        tx bitrate: 144.4 MBit/s
        rx bitrate: 130.0 MBit/s
        signal: -43 [-45] dBm
        signal avg: -46 [-47] dBm
Station aa:bb:cc:dd:ee:02 (on wlan0)
        inactive time: 25 ms
        signal: -61 dBm
"""
        settings = {
            "sys_root": str(self.sys_root),
            "proc_root": str(self.proc_root),
            "_command_results": {
                "iw_devices": {"returncode": 0, "stdout": "phy#0\n\tInterface wlan0\n\t\ttype AP\n"},
                "iw_link": {"per_instance": {"wlan0": {"returncode": 0, "stdout": "Not connected.\n"}}},
                "iw_info": {"per_instance": {"wlan0": {"returncode": 0, "stdout": (
                    "Interface wlan0\n\tifindex 4\n\taddr 02:11:22:33:44:55\n"
                    "\tssid Home Hotspot\n\ttype AP\n"
                    "\tchannel 6 (2437 MHz), width: 20 MHz, center1: 2437 MHz\n"
                    "\ttxpower 20.00 dBm\n"
                )}}},
                "iw_station_dump": {"per_instance": {"wlan0": {"returncode": 0, "stdout": station_dump}}},
            },
        }
        field = {"id": "wifi", "datatype": "json", "pointer": {"operation": "wireless"}}
        value = read_network({}, settings, (field,))["wifi"].value[0]

        self.assertEqual(value["type"], "AP")
        self.assertEqual(value["mode"], "AP")
        self.assertTrue(value["active"])
        self.assertNotIn("connected", value)
        self.assertEqual(value["ssid"], "Home Hotspot")
        self.assertEqual(value["bssid"], "02:11:22:33:44:55")
        self.assertEqual(value["channel"], 6)
        self.assertEqual(value["frequency_mhz"], 2437)
        self.assertEqual(value["channel_width_mhz"], 20)
        self.assertEqual(value["tx_power_dbm"], 20.0)
        self.assertEqual(value["connected_clients"], 2)
        self.assertEqual(value["stations"][0]["mac_address"], "aa:bb:cc:dd:ee:01")
        self.assertEqual(value["stations"][0]["signal_dbm"], -43)
        self.assertEqual(value["stations"][0]["tx_bitrate_mbps"], 144.4)
        self.assertEqual(value["stations"][1]["signal_dbm"], -61)

    def test_public_ip_is_validated_by_address_family(self):
        settings = {"sys_root": str(self.sys_root), "proc_root": str(self.proc_root), "_command_results": {
            "v4": {"returncode": 0, "stdout": "203.0.113.10\n"},
            "v6": {"returncode": 0, "stdout": "2001:db8::1\n"},
        }}
        fields = (
            {"id": "public_ipv4", "datatype": "text", "pointer": {"operation": "public_ip", "command": "v4", "version": 4}},
            {"id": "public_ipv6", "datatype": "text", "pointer": {"operation": "public_ip", "command": "v6", "version": 6}},
        )
        values = read_network({}, settings, fields)
        self.assertEqual(values["public_ipv4"].value, "203.0.113.10")
        self.assertEqual(values["public_ipv6"].value, "2001:db8::1")


if __name__ == "__main__":
    unittest.main()
