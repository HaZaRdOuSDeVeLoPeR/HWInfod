# HWInfod

HWInfod is a Linux hardware-information and telemetry service. It periodically reads configured hardware and operating-system interfaces, normalizes the selected measurements, and publishes them as per-device JSON cache files.

The project is designed around one separation of responsibilities:

> **Configuration decides what is collected, from which source, and how often. Readers implement how the configured source is accessed.**

HWInfod currently covers eight domains: CPU, memory, GPU, disk/NVMe, system, network, graphics capability inventory, and development-tool inventory. Its cache is intended to be consumed by independent presentation tools such as terminal status lines, system information tools, dashboards, and game overlays.

## Features

- Configuration-selected source readers and metric fields; no runtime metric catalogue is inferred by collectors.
- Independent `static`, `dynamic`, and `realtime` collection tiers, or a single realtime tier where tiering is not useful.
- Bounded thread and subprocess execution, per-job timeouts, overlap prevention, and priority-based scheduling.
- Atomic per-device JSON cache publication with per-metric timestamps and stale-state tracking.
- Optional scheduler diagnostics, stored separately from device telemetry.
- Configured command execution using argument vectors, without shell interpretation.
- Linux-native acquisition paths including procfs, sysfs, hwmon, PCI sysfs, NVML, NVAPI, NVMe admin ioctls, and configured Ryzen SMU interfaces.

## Telemetry domains

| Domain | Coverage |
|---|---|
| CPU | Identity, topology, cache, frequency, utilization, temperature, voltage, power, and per-core information. |
| Memory | RAM and swap, memory pressure, DIMM identity and temperature, DRAM voltage, memory-controller data, clocks, bandwidth, and timings. |
| GPU | NVIDIA device information, utilization, clocks, memory, power/energy, thermal channels, PCIe information, fans, and throttle information where supported by the configured source. |
| Disk/NVMe | Controller and namespace inventory, capacity, block I/O counters/rates/utilization, temperatures, and SMART/Health data. |
| System | Platform, firmware, boot, security, package, runtime, scheduler, display, filesystem, swap, RAS, systemd, and selected board/peripheral sensors. |
| Network | Interface inventory, traffic counters/rates, addressing, routes, DNS, wireless link information, public IP, and selected TCP statistics. |
| Graphics | Vulkan, OpenGL/EGL, OpenCL, VA-API, and FFmpeg capability inventory. |
| Development | Configured compiler, runtime, build, editor, container, and deployment-tool inventory. |

Availability depends on hardware, kernel interfaces, drivers, permissions, and the sources enabled in the configuration. A configured field can be absent or stale when its source is unavailable.

## Quick start

Run the validation commands from the repository root:

```bash
python3 HWInfod.py --check-config
python3 HWInfod.py --list-readers
python3 -m unittest discover -s tests -v
```

Install the system service:

```bash
sudo ./install.sh
```

Inspect service status and logs:

```bash
systemctl status HWInfod.service
journalctl -u HWInfod.service -f
```

Remove the service and installed application while preserving configuration:

```bash
sudo ./uninstall.sh
```

See [the full documentation](docs/DOCUMENTATION.md) for architecture, configuration, cache format, operation, and development. See [source selection](docs/SOURCE_SELECTION.md) for the configured acquisition sources and their current collection intervals.

## Runtime locations

| Purpose | Location |
|---|---|
| Installed application | `/usr/lib/HWInfod/` |
| Configuration | `/etc/HWInfod/` |
| Runtime cache and optional diagnostics | `/run/HWInfod/` |
| systemd unit | `/etc/systemd/system/HWInfod.service` |
| Installed documentation | `/usr/share/doc/HWInfod/` |

The cache contains one file per enabled device, named `<device>-info.json`, for example `cpu-info.json` and `gpu-info.json`. Cache files use schema version 3.

## Configuration at a glance

- `config/scheduler.json` controls enabled device domains, scheduler limits, the cache directory, and optional diagnostics.
- `config/devices/<device>.json` defines the sources and configured fields for one device domain.
- A source selects an explicitly registered reader, a source locator, shared settings, and either three collection tiers or one realtime tier.
- Each field defines its published metric ID, datatype, source-specific pointer, and unit when numeric.

The installer creates configuration files on first installation. On subsequent installations it preserves existing files under `/etc/HWInfod`; review new defaults manually when upgrading.

## Project status

HWInfod is Linux-focused and currently includes configured support for the sources described in the documentation. It is not a universal hardware compatibility layer: source support and metric availability are dependent on the running machine. The configuration files are authoritative for the metrics and acquisition paths enabled by a particular checkout.

## License

See [LICENSE](LICENSE).
