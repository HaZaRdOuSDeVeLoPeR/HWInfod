from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from typing import Any

from collectors.readers import system_inventory


class SystemInventoryProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sys_root = self.root / "sys"
        self.proc_root = self.root / "proc"
        self.sys_root.mkdir()
        self.proc_root.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_boot_provider_reads_firmware_loader_and_kernel_image(self):
        (self.sys_root / "firmware/efi/efivars").mkdir(parents=True)
        (self.proc_root / "cmdline").write_text(
            'BOOT_IMAGE="/boot/vmlinuz-linux" root=UUID=abc quiet\n'
        )
        efivars = self.sys_root / "firmware/efi/efivars"
        loader = "systemd-boot 257.3".encode("utf-16-le") + b"\0\0"
        (efivars / f"LoaderInfo-{system_inventory._SYSTEMD_EFI_GUID}").write_bytes(
            b"\x07\x00\x00\x00" + loader
        )
        result = system_inventory._boot_info(self.sys_root, self.proc_root, {})
        self.assertEqual(result["firmware_type"], "uefi")
        self.assertEqual(result["kernel_image"], "/boot/vmlinuz-linux")
        self.assertEqual(result["bootloader"], "systemd-boot")
        self.assertEqual(result["bootloader_version"], "257.3")

    def test_boot_provider_resolves_selected_systemd_boot_entry_and_initramfs(self):
        efivars = self.sys_root / "firmware/efi/efivars"
        efivars.mkdir(parents=True)
        loader_info = "systemd-boot 257.3".encode("utf-16-le") + b"\0\0"
        selected_entry = "cachyos.conf".encode("utf-16-le") + b"\0\0"
        (efivars / f"LoaderInfo-{system_inventory._SYSTEMD_EFI_GUID}").write_bytes(
            b"\x07\x00\x00\x00" + loader_info
        )
        (efivars / f"LoaderEntrySelected-{system_inventory._SYSTEMD_EFI_GUID}").write_bytes(
            b"\x07\x00\x00\x00" + selected_entry
        )
        boot = self.root / "boot"
        entries = boot / "loader/entries"
        entries.mkdir(parents=True)
        (entries / "cachyos.conf").write_text("title CachyOS\nlinux /vmlinuz-linux\ninitrd /initramfs-linux.img\n")
        (boot / "initramfs-linux.img").write_bytes(b"\x1f\x8b\x08" + bytes(16))
        (self.proc_root / "cmdline").write_text("BOOT_IMAGE=/vmlinuz-linux root=UUID=abc\n")
        (self.proc_root / "mounts").write_text(f"UUID=boot {boot} vfat rw 0 0\n")
        result = system_inventory._boot_info(
            self.sys_root, self.proc_root, {"efivars_root": str(efivars)}
        )
        self.assertEqual(result["current_initramfs"], [str(boot / "initramfs-linux.img")])
        self.assertEqual(result["initramfs_compression"], ["gzip"])

    def test_security_provider_reports_secure_boot_tpm_iommu_and_virtualization(self):
        efivars = self.sys_root / "firmware/efi/efivars"
        efivars.mkdir(parents=True)
        for name, value in (("SecureBoot", 1), ("SetupMode", 0)):
            (efivars / f"{name}-{system_inventory._EFI_GUID}").write_bytes(
                b"\x07\x00\x00\x00" + bytes((value,))
            )
        lockdown = self.sys_root / "kernel/security"
        lockdown.mkdir(parents=True)
        (lockdown / "lockdown").write_text("none [integrity] confidentiality\n")
        tpm = self.sys_root / "class/tpm/tpm0"
        (tpm / "device").mkdir(parents=True)
        (tpm / "tpm_version_major").write_text("2\n")
        (tpm / "device/caps").write_text(
            "Manufacturer: 0x49424d00\nTCG version: 2.0\n"
        )
        iommu_group = self.sys_root / "kernel/iommu_groups/0"
        iommu_group.mkdir(parents=True)
        (self.proc_root / "cpuinfo").write_text("flags : fpu vmx sse\n")
        dmi = self.sys_root / "class/dmi/id"
        dmi.mkdir(parents=True)
        (dmi / "sys_vendor").write_text("QEMU\n")
        (dmi / "product_name").write_text("Standard PC\n")
        result = system_inventory._security_info(
            self.sys_root, self.proc_root, {"efivars_root": str(efivars), "run_root": str(self.root / "run"), "root": str(self.root / "root")}
        )
        self.assertTrue(result["secure_boot"])
        self.assertEqual(result["kernel_lockdown"], "integrity")
        self.assertTrue(result["tpm_available"])
        self.assertEqual(result["tpm_version"], "2.0")
        self.assertEqual(result["tpm_manufacturer"], "0x49424d00")
        self.assertTrue(result["iommu_available"])
        self.assertTrue(result["iommu_enabled"])
        self.assertTrue(result["virtualization_supported"])
        self.assertEqual(result["virtualization_type"], "qemu")
        self.assertEqual(result["virtualization_role"], "guest")

    def test_runtime_provider_parses_load_tasks_and_sched_ext_state(self):
        (self.proc_root / "uptime").write_text("12345.67 100.0\n")
        (self.proc_root / "loadavg").write_text("1.25 0.75 0.50 3/456 1234\n")
        (self.proc_root / "stat").write_text("procs_blocked 2\n")
        sched = self.sys_root / "kernel/sched_ext"
        sched.mkdir(parents=True)
        (sched / "state").write_text("enabled\n")
        (sched / "root").mkdir()
        (sched / "root/ops").write_text("scx_example\n")
        (sched / "enable_seq").write_text("42\n")
        result = system_inventory._runtime_info(self.sys_root, self.proc_root)
        self.assertEqual(result["uptime_seconds"], 12345.67)
        self.assertEqual(result["load_1m"], 1.25)
        self.assertEqual(result["tasks_running"], 3)
        self.assertEqual(result["tasks_total"], 456)
        self.assertEqual(result["tasks_blocked"], 2)
        self.assertEqual(result["scheduler_type"], "sched_ext")
        self.assertTrue(result["sched_ext_enabled"])
        self.assertEqual(result["sched_ext_ops"], "scx_example")
        self.assertEqual(result["sched_ext_enable_seq"], 42)

    def test_ras_provider_reads_database_and_kernel_counters(self):
        database = self.root / "ras.db"
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE mc_event(timestamp TEXT)")
            connection.executemany("INSERT INTO mc_event VALUES (?)", [("2026-01-01",), ("2026-02-01",)])
        edac = self.sys_root / "devices/system/edac/mc/mc0"
        edac.mkdir(parents=True)
        (edac / "ce_count").write_text("7\n")
        (edac / "ue_count").write_text("1\n")
        pci = self.sys_root / "bus/pci/devices/0000:00:01.0"
        pci.mkdir(parents=True)
        (pci / "aer_dev_correctable").write_text("3\n")
        (pci / "aer_dev_nonfatal").write_text("2\n")
        (pci / "aer_dev_fatal").write_text("0\n")
        taint = self.proc_root / "sys/kernel"
        taint.mkdir(parents=True)
        (taint / "tainted").write_text("4096\n")
        result = system_inventory._ras_info(
            {"ras_database": str(database), "proc_root": str(self.proc_root)}, self.sys_root
        )
        self.assertTrue(result["ras_database_available"])
        self.assertEqual(result["ras_mc_event_count"], 2)
        self.assertEqual(result["ras_mc_event_latest_timestamp"], "2026-02-01")
        self.assertEqual(result["edac_ce_count"], 7)
        self.assertEqual(result["edac_ue_count"], 1)
        self.assertEqual(result["pcie_aer_dev_correctable"], 3)
        self.assertEqual(result["kernel_taint_mask"], 4096)
        self.assertTrue(result["kernel_tainted"])

    def test_filesystem_provider_probes_only_mounted_local_filesystems(self):
        fstab = self.root / "fstab"
        fstab.write_text(
            "UUID=root / ext4 defaults 0 1\n"
            "server:/share /mnt/share nfs defaults 0 0\n"
            "UUID=swap none swap defaults 0 0\n"
        )
        (self.proc_root / "self").mkdir(parents=True)
        (self.proc_root / "self/mountinfo").write_text(
            "1 0 8:1 / / rw - ext4 /dev/root rw\n"
            "2 0 0:42 / /mnt/share rw - nfs server:/share rw\n"
        )
        (self.proc_root / "swaps").write_text(
            "Filename Type Size Used Priority\n/dev/zram0 partition 100 0 100\n"
        )
        stat = SimpleNamespace(f_frsize=4096, f_bsize=4096, f_blocks=1000, f_bfree=200, f_bavail=150)
        with patch.object(system_inventory.os, "statvfs", return_value=stat) as statvfs:
            result = system_inventory._filesystem_info({
                "fstab_path": str(fstab), "proc_root": str(self.proc_root),
            })
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["swap_configured_entries"], 1)
        self.assertEqual(result["swap_active_entries"], 1)
        self.assertEqual(result["filesystem_0_capacity_bytes"], 4_096_000)
        self.assertEqual(result["filesystem_0_used_bytes"], 3_276_800)
        self.assertEqual(result["filesystem_0_available_bytes"], 614_400)
        self.assertIsNone(result["filesystem_1_capacity_bytes"])
        self.assertEqual(statvfs.call_count, 1)

    @staticmethod
    def make_edid(*, hdr=False):
        base = bytearray(128)
        base[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
        manufacturer = (19 << 10) | (1 << 5) | 13
        base[8:10] = manufacturer.to_bytes(2, "big")
        base[10:12] = (0x1234).to_bytes(2, "little")
        base[21:23] = bytes((52, 29))
        base[24] = 0x02
        timing = bytearray(18)
        timing[0:2] = (14850).to_bytes(2, "little")
        timing[2:5] = bytes((0x80, 0x18, 0x71))
        timing[5:8] = bytes((0x38, 0x2D, 0x40))
        base[54:72] = timing
        descriptor = bytearray(18)
        descriptor[:5] = b"\x00\x00\x00\xfc\x00"
        descriptor[5:18] = b"C24F390\n".ljust(13, b" ")
        base[72:90] = descriptor
        extensions = b""
        if hdr:
            extension = bytearray(128)
            extension[0:3] = bytes((2, 3, 8))
            extension[4:8] = bytes((0xE3, 6, 12, 1))
            extension[127] = (-sum(extension[:127])) & 0xFF
            base[126] = 1
            extensions = bytes(extension)
        base[127] = (-sum(base[:127])) & 0xFF
        return bytes(base) + extensions

    def test_edid_provider_decodes_identity_dimensions_native_mode_and_hdr(self):
        parsed: Any = system_inventory._edid(self.make_edid(hdr=True))
        self.assertEqual(parsed["manufacturer"], "SAM")
        self.assertEqual(parsed["model"], "C24F390")
        self.assertEqual(parsed["physical_width_mm"], 520)
        self.assertEqual(parsed["physical_height_mm"], 290)
        self.assertEqual((parsed["preferred_width_px"], parsed["preferred_height_px"]), (1920, 1080))
        self.assertTrue(parsed["hdr_capable"])
        invalid = bytearray(self.make_edid())
        invalid[20] ^= 1
        self.assertIsNone(system_inventory._edid(bytes(invalid)))

    def test_display_refresh_calculation_accounts_for_interlace_and_doublescan(self):
        mode = SimpleNamespace(clock=148500, htotal=2200, vtotal=1125, flags=0, vscan=1)
        self.assertEqual(system_inventory._refresh(mode), 60.0)
        mode.flags = 1 << 4
        self.assertEqual(system_inventory._refresh(mode), 120.0)
        mode.flags = 1 << 5
        self.assertEqual(system_inventory._refresh(mode), 30.0)


if __name__ == "__main__":
    unittest.main()
