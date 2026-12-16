from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collectors.readers import system_inventory
from collectors.readers.system_inventory import read_system_inventory


class SystemInventoryReaderTests(unittest.TestCase):
    def test_configured_field_ids_map_to_provider_keys_without_metric_catalogue(self):
        fields = (
            {"id": "platform_name", "datatype": "text", "pointer": {"provider": "uname", "key": "kernel_name"}},
            {"id": "platform_release", "datatype": "text", "pointer": {"provider": "uname", "key": "kernel_release"}},
        )
        result = read_system_inventory({}, {}, fields)
        self.assertEqual(set(result), {"platform_name", "platform_release"})
        self.assertTrue(result["platform_name"].value)
        self.assertTrue(result["platform_release"].value)

    def test_dynamic_field_template_expands_from_provider_instances(self):
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp) / "proc"
            (proc / "self").mkdir(parents=True)
            (proc / "self/mountinfo").write_text(
                "1 0 8:1 / / rw - ext4 /dev/root rw\n"
                "2 0 8:2 / /boot rw - vfat /dev/boot rw\n"
            )
            (Path(temp) / "etc").mkdir()
            (Path(temp) / "etc/fstab").write_text(
                "UUID=root / ext4 defaults 0 1\nUUID=boot /boot vfat defaults 0 2\n"
                "UUID=swap none swap defaults 0 0\n"
            )
            fields = ({"id": "filesystems.*.mountpoint", "datatype": "text",
                       "pointer": {"provider": "filesystem", "key": "filesystem_*_mountpoint"}},)
            result = read_system_inventory({}, {"proc_root": str(proc), "fstab_path": str(Path(temp) / "etc/fstab")}, fields)
            self.assertEqual(result["filesystems.0.mountpoint"].value, "/")
            self.assertEqual(result["filesystems.1.mountpoint"].value, "/boot")

    def test_filesystem_dynamic_keys_do_not_overlap_mounted_type_suffix(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            proc = root / "proc"
            (proc / "self").mkdir(parents=True)
            (proc / "self/mountinfo").write_text(
                "1 0 8:1 / / rw - ext4 /dev/root rw\n"
            )
            fstab = root / "fstab"
            fstab.write_text("UUID=root / ext4 defaults 0 1\n")
            fields = (
                {"id": "filesystems.*.filesystem_type", "datatype": "text",
                 "pointer": {"provider": "filesystem", "key": "filesystem_*_filesystem_type",
                             "instance_pattern": "^[0-9]+$"}},
                {"id": "filesystems.*.mounted_filesystem_type", "datatype": "json",
                 "pointer": {"provider": "filesystem", "key": "filesystem_*_mounted_filesystem_type",
                             "instance_pattern": "^[0-9]+$"}},
            )
            result = read_system_inventory({}, {
                "proc_root": str(proc), "fstab_path": str(fstab),
            }, fields)
        self.assertEqual(result["filesystems.0.filesystem_type"].value, "ext4")
        self.assertEqual(result["filesystems.0.mounted_filesystem_type"].value, ["ext4"])
        self.assertEqual(set(result), {
            "filesystems.0.filesystem_type", "filesystems.0.mounted_filesystem_type",
        })

    def test_missing_pacman_database_is_unavailable_not_empty(self):
        with tempfile.TemporaryDirectory() as temp:
            result = system_inventory._package_info({"pacman_local_db": str(Path(temp) / "missing")})
        self.assertIsNone(result["total"])
        self.assertIsNone(result["explicit"])
        self.assertIsNone(result["dependencies"])

    def test_pacman_inventory_reads_versions_and_install_reasons_from_local_db(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "local"
            root.mkdir()
            records = {
                "pacman-7.1.0-1": ("pacman", "7.1.0-1", None),
                "systemd-258.1-1": ("systemd", "258.1-1", "1"),
                "glibc-2.43-1": ("glibc", "2.43-1", None),
            }
            for directory_name, (name, version, reason) in records.items():
                directory = root / directory_name
                directory.mkdir()
                content = f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n"
                if reason is not None:
                    content += f"%REASON%\n{reason}\n\n"
                (directory / "desc").write_text(content)
            result = system_inventory._package_info({"pacman_local_db": str(root)})
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["explicit"], 2)
        self.assertEqual(result["dependencies"], 1)
        self.assertEqual(result["pacman_version"], "7.1.0-1")
        self.assertEqual(result["systemd_version"], "258.1-1")
        self.assertEqual(result["glibc_version"], "2.43-1")

    def test_pacman_query_counts_use_scheduler_captured_command_results(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "local"
            root.mkdir()
            for name, version, reason in (("pacman", "7.1.0-1", "0"), ("systemd", "258.1-1", "0"), ("glibc", "2.43-1", "1")):
                package = root / f"{name}-{version}"
                package.mkdir()
                (package / "desc").write_text(f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%REASON%\n{reason}\n")
            settings = {
                "pacman_local_db": str(root),
                "_command_results": {
                    "pacman_foreign": {"returncode": 0, "stdout": "foreign 1.0-1\nforeign-two 2.0-1\n"},
                    "pacman_orphans": {"returncode": 1, "stdout": "orphan 1.0-1\n"},
                },
            }
            result = system_inventory._package_info(settings)
        self.assertEqual(result["foreign"], 2)
        self.assertEqual(result["orphans"], 1)

    def test_pacman_query_errors_are_not_reported_as_empty_results(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "local"
            root.mkdir()
            settings = {
                "pacman_local_db": str(root),
                "_command_results": {
                    "pacman_foreign": {"returncode": 1, "stdout": "", "stderr": "error: database is invalid"},
                    "pacman_orphans": {"returncode": 1, "stdout": "", "stderr": ""},
                },
            }
            result = system_inventory._package_info(settings)
        self.assertIsNone(result["foreign"])
        self.assertEqual(result["orphans"], 0)

    def test_systemd_health_parses_scheduler_captured_command_results(self):
        settings = {"_command_results": {
            "systemd_state": {"returncode": 0, "stdout": "degraded\n"},
            "systemd_units": {"returncode": 0, "stdout": (
                "sshd.service loaded failed failed OpenSSH\n"
                "systemd-journald.service loaded active running Journal\n"
                "dbus.socket loaded active running D-Bus\n"
            )},
        }}
        result = system_inventory._systemd_info(settings)
        self.assertTrue(result["available"])
        self.assertTrue(result["degraded"])
        self.assertEqual(result["units_total"], 3)
        self.assertEqual(result["services_failed_names"], ["sshd.service"])

    def test_os_release_provider_parses_quoted_values(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "os-release"
            path.write_text('NAME="CachyOS Linux"\nID=cachyos\nPRETTY_NAME="CachyOS Linux"\n')
            fields = ({"id": "distribution", "datatype": "text",
                       "pointer": {"provider": "os_release", "key": "NAME"}},)
            result = read_system_inventory({}, {"os_release_path": str(path)}, fields)
            self.assertEqual(result["distribution"].value, "CachyOS Linux")

    def test_display_dynamic_fields_use_configured_connector_templates(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "drm"
            connector = root / "card0-DP-1"
            connector.mkdir(parents=True)
            (connector / "status").write_text("connected\n")
            fields = (
                {"id": "display.*.connected", "datatype": "boolean", "pointer": {"provider": "display_dynamic", "key": "*_connected"}},
                {"id": "display.*.active", "datatype": "boolean", "pointer": {"provider": "display_dynamic", "key": "*_active"}},
                {"id": "display.*.width_px", "datatype": "integer", "unit": "px", "pointer": {"provider": "display_dynamic", "key": "*_width_px"}},
            )
            with patch.object(system_inventory, "_drm_modes", return_value={"DP-1": {"width_px": 2560, "height_px": 1440, "refresh_rate_hz": 164.96}}):
                result = read_system_inventory({}, {"drm_root": str(root), "dri_root": str(Path(temp) / "dri")}, fields)
            self.assertTrue(result["display.card0-DP-1.connected"].value)
            self.assertTrue(result["display.card0-DP-1.active"].value)
            self.assertEqual(result["display.card0-DP-1.width_px"].value, 2560)



if __name__ == "__main__":
    unittest.main()
