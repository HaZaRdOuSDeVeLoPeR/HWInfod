"""Configuration-driven acquisition of platform-wide system information.

Metric IDs and units are never defined here. Each configured field selects a
provider and semantic key; providers only return raw, source-labelled values.
"""
from __future__ import annotations

import os
import re
import ctypes
import shlex
import sqlite3
import struct
from pathlib import Path, PurePosixPath
from typing import Any

from core.models import Metric
from core.source_registry import register_source
from ._shared import expand_field_id

_EFI_GUID = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
_SYSTEMD_EFI_GUID = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
_RAS_TABLES = ("mc_event", "aer_event", "mce_record", "memory_failure_event", "extlog_event", "non_standard_event")
_HYPERVISORS = (("vmware", "vmware"), ("virtualbox", "virtualbox"), ("innotek gmbh", "virtualbox"), ("kvm", "kvm"), ("qemu", "qemu"), ("xen", "xen"), ("microsoft corporation virtual machine", "hyper-v"), ("hyper-v", "hyper-v"), ("parallels", "parallels"), ("bhyve", "bhyve"), ("amazon ec2", "amazon"), ("google compute engine", "google"))


def _read(path: Path, limit: int = 1 << 20) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            return stream.read(limit)
    except OSError:
        return None


def _bytes(path: Path, limit: int = 1 << 20) -> bytes | None:
    try:
        with path.open("rb") as stream:
            return stream.read(limit)
    except OSError:
        return None


def _command(settings: dict[str, Any], command_id: str) -> dict[str, Any] | None:
    results = settings.get("_command_results", {})
    value = results.get(command_id) if isinstance(results, dict) else None
    return value if isinstance(value, dict) else None


def _os_release(text: str | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if text is None:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        if not re.fullmatch(r"[A-Z0-9_]+", key):
            continue
        try:
            parsed = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            continue
        if len(parsed) == 1:
            values[key] = parsed[0]
        elif not parsed and not raw:
            values[key] = ""
    return values


def _efi_variable(root: Path, name: str, guid: str | None = None) -> bytes | None:
    try:
        candidates = [root / f"{name}-{guid}"] if guid else sorted(root.glob(f"{name}-*"))
    except OSError:
        return None
    for path in candidates:
        data = _bytes(path, 8192)
        if data is not None and len(data) >= 5:
            return data[4:]
    return None


def _efi_text(data: bytes | None) -> str | None:
    if not data:
        return None
    data = data[:len(data) - len(data) % 2]
    try:
        value = data.decode("utf-16-le").split("\0", 1)[0].strip()
    except UnicodeDecodeError:
        return None
    return value or None


def _boot_info(sys_root: Path, proc_root: Path, settings: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"firmware_type": "uefi" if (sys_root / "firmware/efi").is_dir() else "bios"}
    cmdline = _read(proc_root / "cmdline", 16384) or ""
    try:
        tokens = shlex.split(cmdline, comments=False, posix=True)
    except ValueError:
        tokens = cmdline.split()
    result["kernel_image"] = next((item.split("=", 1)[1][:1024] for item in tokens if item.startswith("BOOT_IMAGE=")), None)
    efivars = Path(settings.get("efivars_root", sys_root / "firmware/efi/efivars"))
    loader = _efi_text(_efi_variable(efivars, "LoaderInfo", _SYSTEMD_EFI_GUID))
    if loader and loader.lower().startswith("systemd-boot"):
        result["bootloader"] = "systemd-boot"
        version_match = re.match(r"^systemd-boot\s+(.+)$", loader, re.IGNORECASE)
        result["bootloader_version"] = version_match.group(1) if version_match else None
    else:
        result["bootloader_version"] = None
        current = _efi_variable(efivars, "BootCurrent", _EFI_GUID)
        image = None
        if current and len(current) >= 2:
            number = struct.unpack_from("<H", current)[0]
            option = _efi_variable(efivars, f"Boot{number:04X}", _EFI_GUID)
            if option and len(option) >= 6:
                path_length = struct.unpack_from("<H", option, 4)[0]
                end = next((i for i in range(6, min(len(option) - 1, 1030), 2) if option[i:i+2] == b"\0\0"), None)
                if end is not None:
                    pos, limit = end + 2, min(len(option), end + 2 + path_length)
                    paths = []
                    while pos + 4 <= limit:
                        kind, subtype, size = struct.unpack_from("<BBH", option, pos)
                        if size < 4 or pos + size > limit:
                            break
                        if kind == 4 and subtype == 4:
                            candidate = _efi_text(option[pos+4:pos+size])
                            if candidate:
                                paths.append(candidate)
                        if kind == 0x7f:
                            break
                        pos += size
                    if paths:
                        image = paths[-1]
        if image:
            base = PurePosixPath(image.replace("\\", "/")).name.lower()
            result["bootloader"] = next((name for suffix, name in (("systemd-bootx64.efi", "systemd-boot"), ("systemd-bootaa64.efi", "systemd-boot"), ("grubx64.efi", "GRUB"), ("grubaa64.efi", "GRUB"), ("refind_x64.efi", "rEFInd"), ("limine.efi", "Limine"), ("shimx64.efi", "shim")) if base == suffix), None)
        else:
            result["bootloader"] = None
    selected = _efi_text(_efi_variable(efivars, "LoaderEntrySelected", _SYSTEMD_EFI_GUID))
    initrds = []
    if selected:
        selected_path = PurePosixPath(selected.replace("\\", "/"))
        if selected_path.suffix.lower() != ".efi" and tuple(part.lower() for part in selected_path.parts[:2]) != ("efi", "linux"):
            entry_name = selected_path.name if selected_path.name.endswith(".conf") else selected_path.name + ".conf"
            mounts = _read(proc_root / "mounts", 1 << 20) or ""
            for line in mounts.splitlines():
                parts = line.split()
                if len(parts) < 3 or parts[2] not in {"vfat", "fat", "msdos"}:
                    continue
                mountpoint = parts[1]
                for escaped, decoded in (("\\040", " "), ("\\011", "\t"), ("\\134", "\\")):
                    mountpoint = mountpoint.replace(escaped, decoded)
                candidate = Path(mountpoint) / "loader/entries" / entry_name
                text = _read(candidate, 65536)
                if text is None:
                    continue
                for line in text.splitlines():
                    parts = line.strip().split(None, 1)
                    if len(parts) != 2 or parts[0].lower() != "initrd":
                        continue
                    relative = PurePosixPath(parts[1].strip().strip("\"'").lstrip("/"))
                    if ".." not in relative.parts:
                        image = Path(mountpoint).joinpath(*relative.parts)
                        if image.is_file():
                            initrds.append(str(image))
                break
    if initrds:
        result["current_initramfs"] = initrds
        compression = []
        signatures = ((b"\x1f\x8b", "gzip"), (b"\xfd7zXZ\x00", "xz"), (b"\x28\xb5\x2f\xfd", "zstd"),
                      (b"\x04\x22\x4d\x18", "lz4"), (b"\x02\x21\x4c\x18", "lz4"), (b"BZh", "bzip2"))
        for image in initrds:
            header = _bytes(Path(image), 9) or b""
            compression.append(next((name for magic, name in signatures if header.startswith(magic)), "none" if header.startswith((b"070701", b"070702")) else "unknown"))
        result["initramfs_compression"] = compression
    else:
        result["current_initramfs"] = None
        result["initramfs_compression"] = None
    return result


def _package_info(settings: dict[str, Any]) -> dict[str, Any]:
    root = Path(settings.get("pacman_local_db", "/var/lib/pacman/local"))
    lock = Path(settings.get("pacman_lock", "/var/lib/pacman/db.lck"))
    result: dict[str, Any] = {
        "total": None,
        "explicit": None,
        "dependencies": None,
        "foreign": None,
        "orphans": None,
        "pacman_version": None,
        "systemd_version": None,
        "glibc_version": None,
    }
    if lock.exists():
        return result
    try:
        if not root.is_dir():
            return result
        directories = sorted(path for path in root.iterdir() if path.is_dir())
    except OSError:
        return result

    packages: dict[str, str] = {}
    explicit = dependencies = 0
    complete = True
    for directory in directories:
        description = _read(directory / "desc")
        if description is None:
            complete = False
            continue
        sections: dict[str, list[str]] = {}
        section = None
        for line in description.splitlines():
            if line.startswith("%") and line.endswith("%"):
                section = line.strip("%")
                sections.setdefault(section, [])
            elif line and section:
                sections[section].append(line)
        names = sections.get("NAME", [])
        versions = sections.get("VERSION", [])
        reasons = sections.get("REASON", [])
        if len(names) != 1 or len(versions) != 1 or names[0] in packages:
            complete = False
            continue
        reason = reasons[0] if len(reasons) == 1 else "0" if not reasons else None
        if reason == "0":
            explicit += 1
        elif reason == "1":
            dependencies += 1
        else:
            complete = False
            continue
        packages[names[0]] = versions[0]

    if not complete or lock.exists():
        return result

    result.update(
        total=len(packages),
        explicit=explicit,
        dependencies=dependencies,
        pacman_version=packages.get("pacman"),
        systemd_version=packages.get("systemd"),
        glibc_version=packages.get("glibc"),
    )
    for key, command_id in (("foreign", "pacman_foreign"), ("orphans", "pacman_orphans")):
        completed = _command(settings, command_id)
        if completed and (completed.get("returncode") == 0 or (
            completed.get("returncode") == 1 and not completed.get("stderr", "").strip()
        )):
            result[key] = sum(1 for line in completed.get("stdout", "").splitlines() if line.strip())
    return result


def _security_info(sys_root: Path, proc_root: Path, settings: dict[str, Any]) -> dict[str, Any]:
    efi = sys_root / "firmware/efi"
    efivars = Path(settings.get("efivars_root", sys_root / "firmware/efi/efivars"))
    secure, setup = _efi_variable(efivars, "SecureBoot", _EFI_GUID), _efi_variable(efivars, "SetupMode", _EFI_GUID)
    secure_boot = None
    if secure and setup and secure[0] in (0, 1) and setup[0] in (0, 1):
        secure_boot = secure[0] == 1 and setup[0] == 0
    lockdown = _read(sys_root / "kernel/security/lockdown", 4096)
    match = re.search(r"\[([^\]]+)\]", lockdown or "")
    tpms = sorted((sys_root / "class/tpm").glob("tpm[0-9]*")) if (sys_root / "class/tpm").exists() else []
    tpm_version = _read(tpms[0] / "tpm_version_major", 128)
    if tpms and tpm_version:
        tpm_version = tpm_version.strip()
    else:
        tpm_version = None
    tpm_manufacturer = None
    if tpms:
        caps = _read(tpms[0] / "device/caps", 4096) or ""
        found = re.search(r"^\s*Manufacturer:\s*(0x[0-9a-fA-F]+)\s*$", caps, re.M)
        tpm_manufacturer = found.group(1).lower() if found else None
        found = re.search(r"^\s*TCG version:\s*(.+?)\s*$", caps, re.M | re.I)
        if found:
            tpm_version = found.group(1)
    iommu_paths = (sys_root / "kernel/iommu_groups", sys_root / "class/iommu")
    iommu_available = any(path.is_dir() for path in iommu_paths)
    iommu_enabled = None
    if iommu_available:
        try:
            iommu_enabled = any(path.is_dir() and any(path.iterdir()) for path in iommu_paths if path.exists())
        except OSError:
            iommu_enabled = None
    cpuinfo_text = _read(proc_root / "cpuinfo", 1 << 20)
    cpuinfo = cpuinfo_text or ""
    flags = set()
    for line in cpuinfo.splitlines():
        if line.startswith(("flags", "Features")) and ":" in line:
            flags.update(line.split(":", 1)[1].lower().split())
            break
    dmi_root = sys_root / "class/dmi/id"
    dmi = " ".join((_read(dmi_root / name, 4096) or "") for name in ("sys_vendor", "product_name", "product_version")).lower()
    hypervisor = (_read(sys_root / "hypervisor/type", 256) or "").strip().lower() or next((kind for signature, kind in _HYPERVISORS if signature in dmi), None)
    container = (_read(Path(settings.get("run_root", "/run")) / "systemd/container", 256) or "").strip().lower() or None
    if not container:
        root = Path(settings.get("root", "/"))
        container = next((kind for marker, kind in (("/.dockerenv", "docker"), ("/run/.containerenv", "podman")) if (root / marker.lstrip("/")).exists()), None)
    if not container:
        cgroup = (_read(proc_root / "1/cgroup", 65536) or "").lower()
        container = next((kind for token, kind in (("docker", "docker"), ("libpod", "podman"), ("lxc", "lxc"), ("kubepods", "kubernetes")) if token in cgroup), None)
    detected = bool(container or hypervisor or "hypervisor" in flags)
    return {"uefi_available": efi.is_dir(), "secure_boot": secure_boot if efi.is_dir() else None,
            "kernel_lockdown": match.group(1) if match else None, "tpm_available": bool(tpms),
            "tpm_version": tpm_version, "tpm_manufacturer": tpm_manufacturer,
            "iommu_available": iommu_available, "iommu_enabled": iommu_enabled,
            "virtualization_supported": bool({"vmx", "svm", "virt"} & flags) if cpuinfo_text is not None else None,
            "virtualization_detected": detected, "virtualization_role": "container" if container else "guest" if detected else "host",
            "virtualization_type": hypervisor or ("container" if container else "unknown" if detected else None),
            "virtualization_container": container}


def _runtime_info(sys_root: Path, proc_root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    uptime = _read(proc_root / "uptime", 256)
    try:
        result["uptime_seconds"] = float(uptime.split()[0]) if uptime else None
    except (ValueError, IndexError):
        result["uptime_seconds"] = None
    load = (_read(proc_root / "loadavg", 256) or "").split()
    for i, name in enumerate(("1m", "5m", "15m")):
        try: result[f"load_{name}"] = float(load[i])
        except (ValueError, IndexError): result[f"load_{name}"] = None
    try:
        running, total = load[3].split("/", 1)
        result["tasks_running"], result["tasks_total"] = int(running), int(total)
    except (ValueError, IndexError):
        result["tasks_running"] = result["tasks_total"] = None
    stat = _read(proc_root / "stat", 1 << 20) or ""
    blocked = re.search(r"^procs_blocked\s+(\d+)$", stat, re.M)
    result["tasks_blocked"] = int(blocked.group(1)) if blocked else None
    sched = sys_root / "kernel/sched_ext"
    state = (_read(sched / "state", 256) or "").strip().lower()
    enabled = True if state in ("enabled", "1") else False if state in ("disabled", "0") else None
    result["scheduler_type"] = "sched_ext" if enabled is True else "kernel-default" if enabled is False else None
    result["sched_ext_enabled"] = enabled
    result["sched_ext_ops"] = (_read(sched / "root/ops", 256) or "").strip() or None if enabled else None
    seq = (_read(sched / "enable_seq", 128) or "").strip()
    try: result["sched_ext_enable_seq"] = int(seq) if enabled else None
    except ValueError: result["sched_ext_enable_seq"] = None
    return result


def _systemd_info(settings: dict[str, Any]) -> dict[str, Any]:
    state = _command(settings, "systemd_state")
    units = _command(settings, "systemd_units")
    if not state or state.get("returncode") != 0 or not units or units.get("returncode") != 0:
        return {"available": False}
    state_text = state.get("stdout", "").strip().lower()
    result: dict[str, Any] = {"available": True, "state": state_text or None,
                              "degraded": state_text == "degraded"}
    totals = {"total": 0, "active": 0, "inactive": 0, "failed": 0}
    services = totals.copy(); by_type: dict[str, dict[str, int]] = {}; failed_services=[]; failed_other=0
    for line in units.get("stdout", "").splitlines():
        parts=line.split(None,4)
        if len(parts)<4 or "." not in parts[0]: continue
        unit, active=parts[0],parts[2]; kind=unit.rsplit(".",1)[1]
        totals["total"]+=1
        if active in totals: totals[active]+=1
        bucket=by_type.setdefault(kind,{"total":0,"active":0,"inactive":0,"failed":0}); bucket["total"]+=1
        if active in bucket: bucket[active]+=1
        if kind=="service":
            services["total"]+=1
            if active in services: services[active]+=1
            if active=="failed": failed_services.append(unit)
        elif active=="failed": failed_other+=1
    result.update({f"units_{k}":v for k,v in totals.items()})
    result.update({f"services_{k}":v for k,v in services.items()})
    result["services_failed_names"] = sorted(failed_services)[:100]
    result["units_failed_non_service"] = failed_other
    for kind, values in by_type.items():
        for state_name, value in values.items(): result[f"by_type_{kind}_{state_name}"] = value
    return result


def _ras_info(settings: dict[str, Any], sys_root: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    completed = _command(settings, "rasdaemon_state")
    if completed and completed.get("returncode") in (0, 3):
        result["rasdaemon_state"] = completed.get("stdout", "").strip() or "inactive"
    else:
        result["rasdaemon_state"] = None
    db = Path(settings.get("ras_database", "/var/lib/rasdaemon/ras-mc_event.db"))
    if not db.is_file():
        result["ras_database_available"] = False
        result.update({f"ras_{table}_count": None for table in _RAS_TABLES})
    else:
        connection = None
        try:
            connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=.25)
            connection.execute("PRAGMA query_only=ON")
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            result["ras_database_available"] = True
            for table in _RAS_TABLES:
                if table in tables:
                    result[f"ras_{table}_count"] = int(connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
                    columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
                    time_column = next((name for name in ("timestamp", "time", "ts") if name in columns), None)
                    if time_column:
                        latest = connection.execute(f'SELECT MAX("{time_column}") FROM "{table}"').fetchone()[0]
                        result[f"ras_{table}_latest_timestamp"] = str(latest) if latest is not None else None
                else:
                    result[f"ras_{table}_count"] = None
                    result[f"ras_{table}_latest_timestamp"] = None
        except (sqlite3.Error, OSError, ValueError):
            result["ras_database_available"] = False
            result.update({f"ras_{table}_count": None for table in _RAS_TABLES})
        finally:
            if connection is not None: connection.close()
    for name in ("ce_count", "ue_count"):
        paths = list((sys_root / "devices/system/edac/mc").glob(f"mc*/{name}"))
        try: result[f"edac_{name}"] = sum(int((_read(path,128) or "").strip()) for path in paths) if paths else None
        except ValueError: result[f"edac_{name}"] = None
    for name in ("aer_dev_correctable", "aer_dev_nonfatal", "aer_dev_fatal"):
        paths = list((sys_root / "bus/pci/devices").glob(f"*/{name}"))
        try: result[f"pcie_{name}"] = sum(int((_read(path,128) or "").strip()) for path in paths) if paths else None
        except ValueError: result[f"pcie_{name}"] = None
    taint = _read(proc_root_path(settings) / "sys/kernel/tainted", 128)
    try: mask = int(taint.strip()) if taint is not None else None
    except ValueError: mask = None
    result["kernel_taint_mask"] = mask
    result["kernel_tainted"] = bool(mask) if mask is not None else None
    return result


def proc_root_path(settings: dict[str, Any]) -> Path:
    return Path(settings.get("proc_root", "/proc"))


def _filesystem_info(settings: dict[str, Any]) -> dict[str, Any]:
    proc_root = proc_root_path(settings)
    fstab_path = Path(settings.get("fstab_path", Path(settings.get("etc_root", "/etc")) / "fstab"))
    fstab = _read(fstab_path, 1 << 20)
    result: dict[str, Any] = {"available": fstab is not None}
    if fstab is None:
        result.update(count=None, swap_configured_entries=None, swap_active_entries=None, swap_configuration_present=None)
        return result
    entries = []
    swaps = 0
    for raw in fstab.splitlines():
        line = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 6:
            continue
        target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[1])
        fs_type = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[2])
        if fs_type.lower() == "swap":
            swaps += 1
        else:
            entries.append((target, fs_type))
    swaps_text = _read(Path(settings.get("swaps_path", proc_root / "swaps")), 1 << 16)
    result.update(count=len(entries), swap_configured_entries=swaps,
                  swap_active_entries=max(0, len(swaps_text.splitlines()) - 1) if swaps_text is not None else None,
                  swap_configuration_present=bool(swaps))
    mount_text = _read(Path(settings.get("mountinfo_path", proc_root / "self/mountinfo")), 1 << 20)
    mounted: dict[str, set[str]] | None = {} if mount_text is not None else None
    if mount_text is not None:
        for line in mount_text.splitlines():
            parts = line.split()
            if "-" not in parts:
                continue
            sep = parts.index("-")
            if len(parts) <= sep + 1 or len(parts) <= 4:
                continue
            target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[4])
            if mounted is not None:
                mounted.setdefault(target, set()).add(parts[sep + 1])
    network = {"nfs", "nfs4", "cifs", "smb3", "ceph", "glusterfs", "9p", "afs", "davfs", "davfs2", "sshfs", "fuse.sshfs", "fuse.rclone", "fuse.s3fs", "lustre", "ocfs2", "gfs2", "virtiofs"}
    safe = {"ext2", "ext3", "ext4", "xfs", "btrfs", "vfat", "fat", "msdos", "exfat", "ntfs", "ntfs3", "f2fs", "bcachefs", "zfs", "tmpfs", "ramfs", "overlay", "squashfs", "erofs", "iso9660", "udf", "jfs", "reiserfs", "proc", "sysfs", "devtmpfs"}
    for index, (target, fs_type) in enumerate(entries):
        prefix = f"filesystem_{index}_"
        actual = mounted.get(target, set()) if mounted is not None else set()
        is_mounted = bool(actual) if mounted is not None else None
        result[prefix + "mountpoint"] = target
        result[prefix + "filesystem_type"] = fs_type
        result[prefix + "mounted_filesystem_type"] = sorted(actual) if actual else None
        result[prefix + "mounted"] = is_mounted
        keys = ("capacity_bytes", "used_bytes", "available_bytes", "use_percent")
        if is_mounted is not True or any(kind.lower() in network for kind in actual) or not all(kind.lower() in safe for kind in (actual or {fs_type})):
            result.update({prefix + key: None for key in keys})
            continue
        try:
            stats = os.statvfs(target)
            size = stats.f_frsize or stats.f_bsize
            total = stats.f_blocks * size
            available = stats.f_bavail * size
            used = max(0, total - stats.f_bfree * size)
            result.update({prefix + "capacity_bytes": total, prefix + "used_bytes": used,
                           prefix + "available_bytes": available,
                           prefix + "use_percent": round(used * 100 / total, 2) if total else None})
        except (OSError, OverflowError, ValueError):
            result.update({prefix + key: None for key in keys})
    return result


def _edid(data: bytes | None) -> dict[str, Any] | None:
    if not data or len(data)<128 or data[:8]!=b"\0\xff\xff\xff\xff\xff\xff\0": return None
    base=data[:128]
    if sum(base)%256: return None
    code=int.from_bytes(base[8:10],"big"); letters=((code>>10)&31,(code>>5)&31,code&31)
    manufacturer="".join(chr(64+x) for x in letters) if all(1<=x<=26 for x in letters) else None
    product=int.from_bytes(base[10:12],"little")
    model=None; preferred=None
    for offset in range(54,126,18):
        desc=base[offset:offset+18]
        if desc[:5]==b"\0\0\0\xfc\0": model=desc[5:18].split(b"\n",1)[0].split(b"\0",1)[0].decode("ascii","replace").strip() or None
        if base[24]&2 and desc[:2]!=b"\0\0":
            w=desc[2]|((desc[4]&0xf0)<<4); h=desc[5]|((desc[7]&0xf0)<<4)
            if w and h and preferred is None: preferred=(w,h)
    ext_count=base[126]; blocks=[data[i*128:(i+1)*128] for i in range(min(ext_count+1,len(data)//128))]
    hdr=None; cta=False
    for block in blocks[1:]:
        if len(block)!=128 or block[0]!=2: continue
        cta=True; end=block[2]
        if end<4 or end>127: continue
        pos=4
        while pos<end:
            header=block[pos]; tag=header>>5; length=header&31; pos+=1
            if pos+length>end: break
            if tag==7 and length>=3 and block[pos]==6 and block[1]>=3: hdr=True
            pos+=length
    if hdr is None and cta: hdr=False
    return {"manufacturer":manufacturer,"model":model or f"0x{product:04x}","physical_width_mm":base[21]*10 or None,"physical_height_mm":base[22]*10 or None,
            "preferred_width_px":preferred[0] if preferred else None,"preferred_height_px":preferred[1] if preferred else None,"hdr_capable":hdr}


class _DrmModeInfo(ctypes.Structure):
    _fields_ = [("clock", ctypes.c_uint32), ("hdisplay", ctypes.c_uint16), ("hsync_start", ctypes.c_uint16),
                ("hsync_end", ctypes.c_uint16), ("htotal", ctypes.c_uint16), ("hskew", ctypes.c_uint16),
                ("vdisplay", ctypes.c_uint16), ("vsync_start", ctypes.c_uint16), ("vsync_end", ctypes.c_uint16),
                ("vtotal", ctypes.c_uint16), ("vscan", ctypes.c_uint16), ("vrefresh", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("type", ctypes.c_uint32), ("name", ctypes.c_char * 32)]


class _DrmResources(ctypes.Structure):
    _fields_ = [("count_fbs", ctypes.c_int), ("fbs", ctypes.POINTER(ctypes.c_uint32)),
                ("count_crtcs", ctypes.c_int), ("crtcs", ctypes.POINTER(ctypes.c_uint32)),
                ("count_connectors", ctypes.c_int), ("connectors", ctypes.POINTER(ctypes.c_uint32)),
                ("count_encoders", ctypes.c_int), ("encoders", ctypes.POINTER(ctypes.c_uint32)),
                ("min_width", ctypes.c_uint32), ("max_width", ctypes.c_uint32),
                ("min_height", ctypes.c_uint32), ("max_height", ctypes.c_uint32)]


class _DrmConnector(ctypes.Structure):
    _fields_ = [("connector_id", ctypes.c_uint32), ("encoder_id", ctypes.c_uint32),
                ("connector_type", ctypes.c_uint32), ("connector_type_id", ctypes.c_uint32),
                ("connection", ctypes.c_int), ("mmWidth", ctypes.c_uint32), ("mmHeight", ctypes.c_uint32),
                ("subpixel", ctypes.c_int), ("count_modes", ctypes.c_int), ("modes", ctypes.POINTER(_DrmModeInfo)),
                ("count_props", ctypes.c_int), ("props", ctypes.POINTER(ctypes.c_uint32)),
                ("prop_values", ctypes.POINTER(ctypes.c_uint64)), ("count_encoders", ctypes.c_int),
                ("encoders", ctypes.POINTER(ctypes.c_uint32))]


class _DrmEncoder(ctypes.Structure):
    _fields_ = [("encoder_id", ctypes.c_uint32), ("encoder_type", ctypes.c_uint32),
                ("crtc_id", ctypes.c_uint32), ("possible_crtcs", ctypes.c_uint32),
                ("possible_clones", ctypes.c_uint32)]


class _DrmCrtc(ctypes.Structure):
    _fields_ = [("crtc_id", ctypes.c_uint32), ("buffer_id", ctypes.c_uint32),
                ("x", ctypes.c_uint32), ("y", ctypes.c_uint32), ("width", ctypes.c_uint32),
                ("height", ctypes.c_uint32), ("mode_valid", ctypes.c_int), ("mode", _DrmModeInfo),
                ("gamma_size", ctypes.c_int)]


_LIBDRM = None
_LIBDRM_TRIED = False
_DRM_TYPES = {1:"VGA",2:"DVI-I",3:"DVI-D",4:"DVI-A",5:"Composite",6:"SVIDEO",7:"LVDS",8:"Component",9:"DIN",10:"DP",11:"HDMI-A",12:"HDMI-B",13:"TV",14:"eDP",15:"Virtual",16:"DSI",17:"DPI",18:"Writeback",19:"SPI",20:"USB"}


def _libdrm():
    global _LIBDRM, _LIBDRM_TRIED
    if _LIBDRM_TRIED:
        return _LIBDRM
    _LIBDRM_TRIED = True
    lib = None
    for name in ("libdrm.so.2", "libdrm.so"):
        try:
            lib = ctypes.CDLL(name, use_errno=True)
            break
        except OSError:
            continue
    if lib is None:
        return None
    try:
        declarations = (("drmModeGetResources", [ctypes.c_int], ctypes.POINTER(_DrmResources)),
                        ("drmModeFreeResources", [ctypes.POINTER(_DrmResources)], None),
                        ("drmModeGetConnector", [ctypes.c_int, ctypes.c_uint32], ctypes.POINTER(_DrmConnector)),
                        ("drmModeFreeConnector", [ctypes.POINTER(_DrmConnector)], None),
                        ("drmModeGetEncoder", [ctypes.c_int, ctypes.c_uint32], ctypes.POINTER(_DrmEncoder)),
                        ("drmModeFreeEncoder", [ctypes.POINTER(_DrmEncoder)], None),
                        ("drmModeGetCrtc", [ctypes.c_int, ctypes.c_uint32], ctypes.POINTER(_DrmCrtc)),
                        ("drmModeFreeCrtc", [ctypes.POINTER(_DrmCrtc)], None))
        for function, args, result in declarations:
            fn = getattr(lib, function); fn.argtypes = args; fn.restype = result
        if hasattr(lib, "drmModeGetConnectorTypeName"):
            lib.drmModeGetConnectorTypeName.argtypes = [ctypes.c_uint32]
            lib.drmModeGetConnectorTypeName.restype = ctypes.c_char_p
        _LIBDRM = lib
    except (OSError, AttributeError):
        _LIBDRM = None
    return _LIBDRM


def _refresh(mode):
    if not mode.clock or not mode.htotal or not mode.vtotal:
        return None
    value = float(mode.clock) * 1000 / (int(mode.htotal) * int(mode.vtotal))
    if mode.flags & (1 << 4): value *= 2
    if mode.flags & (1 << 5): value /= 2
    if mode.vscan > 1: value /= int(mode.vscan)
    return round(value, 3)


def _drm_modes(card: Path):
    lib = _libdrm()
    if lib is None:
        return None
    try: fd = os.open(card, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError: return None
    result = {}
    try:
        resources = lib.drmModeGetResources(fd)
        if not resources: return None
        try:
            for index in range(max(0, resources.contents.count_connectors)):
                connector = lib.drmModeGetConnector(fd, resources.contents.connectors[index])
                if not connector: continue
                try:
                    item = connector.contents
                    type_name = None
                    if hasattr(lib, "drmModeGetConnectorTypeName"):
                        raw = lib.drmModeGetConnectorTypeName(item.connector_type)
                        if raw:
                            type_name = raw.decode("ascii", "replace")
                            if type_name == "DisplayPort": type_name = "DP"
                    type_name = type_name or _DRM_TYPES.get(int(item.connector_type))
                    if not type_name: continue
                    suffix = f"{type_name}-{int(item.connector_type_id)}"
                    mode_data = None
                    if item.encoder_id:
                        encoder = lib.drmModeGetEncoder(fd, item.encoder_id)
                        if encoder:
                            try: crtc_id = int(encoder.contents.crtc_id)
                            finally: lib.drmModeFreeEncoder(encoder)
                            if crtc_id:
                                crtc = lib.drmModeGetCrtc(fd, crtc_id)
                                if crtc:
                                    try:
                                        current = crtc.contents
                                        if current.mode_valid:
                                            mode = current.mode
                                            mode_data = {"width_px": int(mode.hdisplay), "height_px": int(mode.vdisplay), "refresh_rate_hz": _refresh(mode)}
                                    finally: lib.drmModeFreeCrtc(crtc)
                    if mode_data is not None: result[suffix] = mode_data
                finally: lib.drmModeFreeConnector(connector)
        finally: lib.drmModeFreeResources(resources)
    except (OSError, ValueError, TypeError):
        return None
    finally: os.close(fd)
    return result


def _display_info(settings: dict[str, Any], include_static: bool, include_dynamic: bool) -> dict[str, Any]:
    root=Path(settings.get("drm_root","/sys/class/drm")); dri=Path(settings.get("dri_root","/dev/dri")); result={}
    try: connectors=sorted(p for p in root.iterdir() if re.fullmatch(r"card[0-9]+-.+",p.name) and p.is_dir())
    except OSError: return {"connected_count":None,"active_count":None} if include_dynamic else {}
    cards={}; connected=active=0; connected_ok=True; active_ok=True
    for connector in connectors:
        match=re.fullmatch(r"(card[0-9]+)-(.+)",connector.name)
        if not match: continue
        card_name,suffix=match.groups()
        status=(_read(connector/"status",128) or "").strip().lower()
        yes=True if status=="connected" else False if status=="disconnected" else None
        key=re.sub(r"[^A-Za-z0-9_-]+","_",connector.name)
        if include_dynamic:
            if card_name not in cards: cards[card_name]=_drm_modes(dri/card_name)
            if yes is None: connected_ok=False
            if yes: connected+=1
            result[f"{key}_connected"]=yes
            card_modes=cards[card_name]
            if yes is False: is_active=False; mode_data=None
            elif card_modes is None: is_active=None; mode_data=None
            else: mode_data=card_modes.get(suffix); is_active=mode_data is not None
            if is_active is None: active_ok=False
            if is_active: active+=1
            result[f"{key}_active"]=is_active
            for metric in ("width_px","height_px","refresh_rate_hz"):
                result[f"{key}_{metric}"]=mode_data.get(metric) if mode_data else None
        if include_static and yes:
            result[f"{key}_connector"]=suffix
            data=_edid(_bytes(connector/"edid",1<<20))
            if data: result.update({f"{key}_{name}":value for name,value in data.items()})
            modes=_read(connector/"modes",65536)
            if modes is not None:
                result[f"{key}_supported_modes"]=list(dict.fromkeys(x.strip() for x in modes.splitlines() if re.fullmatch(r"[0-9]{1,5}x[0-9]{1,5}(?:i)?",x.strip())))
    if include_dynamic:
        result["connected_count"]=connected if connected_ok else None
        result["active_count"]=active if active_ok else None
    return result


_PROVIDER = {
    "dmi": lambda s,sys,proc: {k: (lambda value: value if value and value not in {"None", "Not Specified", "To be filled by O.E.M."} else None)((_read(sys/"class/dmi/id"/v,4096) or "").strip()) for k,v in {
        "vendor":"sys_vendor","model":"product_name","version":"product_version","board_vendor":"board_vendor","board_model":"board_name","board_version":"board_version","bios_vendor":"bios_vendor","bios_version":"bios_version","bios_date":"bios_date","bios_release":"bios_release","smbios_version":"smbios_version"}.items()},
    "os_release": lambda s,sys,proc: _os_release(
        _read(Path(s["os_release_path"]), 65536)
        or _read(Path(s["os_release_fallback_path"]), 65536)
    ),
    "hostname": lambda s,sys,proc: {
        "hostname": (
            _read(Path(s["hostname_path"]), 4096)
            or _read(Path(s["hostname_fallback_path"]), 4096)
            or os.uname().nodename
        ).strip()
    },
    "uname": lambda s,sys,proc: {"kernel_name":os.uname().sysname,"kernel_release":os.uname().release,"kernel_version":os.uname().version,"kernel_arch":os.uname().machine},
    "boot": lambda s,sys,proc: _boot_info(sys,proc,s),
    "packages": lambda s,sys,proc: _package_info(s),
    "security": lambda s,sys,proc: _security_info(sys,proc,s),
    "runtime": lambda s,sys,proc: _runtime_info(sys,proc),
    "systemd": lambda s,sys,proc: _systemd_info(s),
    "ras": lambda s,sys,proc: _ras_info(s,sys),
    "filesystem": lambda s,sys,proc: _filesystem_info(s),
    "display_static": lambda s,sys,proc: _display_info(s, True, False),
    "display_dynamic": lambda s,sys,proc: _display_info(s, False, True),
}


@register_source("system_inventory")
def read_system_inventory(locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]) -> dict[str, Metric]:
    """Read configured platform sources and map their semantic keys to fields."""
    sys_root=Path(settings.get("sys_root","/sys")); proc_root=Path(settings.get("proc_root","/proc"))
    snapshots: dict[str, dict[str, Any]]={}; result: dict[str, Metric]={}
    for field in fields:
        pointer=field["pointer"]; provider=pointer.get("provider"); key=pointer.get("key")
        if provider not in _PROVIDER or not isinstance(key,str):
            raise ValueError(f"invalid system inventory provider/key for {field['id']}")
        if provider not in snapshots:
            try: snapshots[provider]=_PROVIDER[provider](settings,sys_root,proc_root)
            except (OSError,ValueError,TypeError,sqlite3.Error): snapshots[provider]={}
        snapshot = snapshots[provider]
        if "*" in field["id"]:
            if key.count("*") != 1 or field["id"].count("*") != 1:
                raise ValueError(f"dynamic system inventory fields require one wildcard: {field['id']}")
            before, after = key.split("*", 1)
            instance_pattern = pointer.get("instance_pattern")
            if instance_pattern is not None:
                if not isinstance(instance_pattern, str) or not instance_pattern:
                    raise ValueError(f"invalid instance_pattern for {field['id']}")
                try:
                    re.compile(instance_pattern)
                except re.error as exc:
                    raise ValueError(f"invalid instance_pattern for {field['id']}: {exc}") from exc
            for semantic_key, value in snapshot.items():
                if not semantic_key.startswith(before) or not semantic_key.endswith(after):
                    continue
                instance = semantic_key[len(before):len(semantic_key)-len(after) if after else None]
                if not instance or (instance_pattern is not None and re.fullmatch(instance_pattern, instance) is None):
                    continue
                field_id = expand_field_id(field, instance)
                result[field_id] = Metric(value, field.get("unit", ""), f"system:{provider}")
        else:
            value=snapshot.get(key)
            result[field["id"]]=Metric(value,field.get("unit",""),f"system:{provider}")
    return result
