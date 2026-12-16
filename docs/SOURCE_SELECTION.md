# Source selection and acquisition reference

This document describes the sources, reader assignments, enabled tiers, and collection intervals in the shipped `config/devices/*.json` files. Configuration is authoritative: if a device configuration changes, this reference must be updated to match it.

The central rule is:

> **Configuration selects the source, fields, output IDs, units, and cadence. A reader implements how those configured fields are acquired.**

All intervals below are configured scheduling intervals, not guarantees of exact sampling time. Jobs can be delayed or skipped when they overlap, exceed their timeout, or encounter scheduler capacity limits.

## CPU

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `cpu.linux` | `linux_device_files` | static | 3600 s | Processor identity, topology, cache and static CPU information. |
| `cpu.linux` | `linux_device_files` | realtime | 1.5 s | CPU frequency/policy information and utilization derived from procfs samples. |
| `cpu.hwmon` | `hwmon_sysfs` | realtime | 1.5 s | Configured CPU temperature channels. |
| `cpu.ryzen_pm_table` | `ryzen_smu_pm_table` | static | 3600 s | Static metadata required to interpret configured Ryzen PM-table values. |
| `cpu.ryzen_pm_table` | `ryzen_smu_pm_table` | realtime | 1.5 s | Configured Ryzen power, current, voltage, temperature, frequency and per-core measurements. |

## Memory

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `memory.proc_memory` | `linux_device_files` | static | 3600 s | Static memory information selected from procfs. |
| `memory.proc_memory` | `linux_device_files` | dynamic | 20 s | Memory counters and pressure-related values. |
| `memory.proc_memory` | `linux_device_files` | realtime | 5 s | RAM and swap usage values. |
| `memory.hwmon_memory` | `hwmon_sysfs` | realtime | 5 s | Configured DIMM temperature and DRAM rail voltage channels. |
| `memory.ryzen_pm_table` | `ryzen_smu_pm_table` | static | 360 s | Static PM-table metadata. |
| `memory.ryzen_pm_table` | `ryzen_smu_pm_table` | realtime | 2 s | Configured memory-controller clocks and bandwidth measurements. |
| `memory.ryzen_umc` | `ryzen_smu_umc` | realtime | 3600 s | Configured Raphael UMC channel state, operating mode, and timing registers through the SMN sysfs mailbox. |
| `memory.spd_eeprom` | `ddr5_spd` | realtime | 3600 s | Configured DIMM SPD identity, capacity, geometry, manufacturer/part number, and CRC information. |

The UMC reader uses separate read and write descriptors for the SMN mailbox and does not issue hardware register writes. The SPD reader is limited to the configured I2C device selectors. Unsupported or unavailable fields are not inferred.

## GPU

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `gpu.nvml` | `nvml` | static | 3600 s | NVIDIA device identity, memory capacity and other configured inventory fields. |
| `gpu.nvml` | `nvml` | dynamic | 5 s | Configured slower-changing GPU telemetry. |
| `gpu.nvml` | `nvml` | realtime | 1.5 s | Configured utilization, clocks, memory, power/energy, fan, video-engine, PCIe and throttle metrics. |
| `gpu.nvapi` | `nvapi` | realtime | 2 s | Configured NVIDIA sensor channels, core voltage and sensor availability/status. |
| `gpu.pci_sysfs` | `pci_sysfs` | realtime | 3600 s | PCI endpoint identity, driver, NUMA information and upstream bridge topology. |

NVML operations and field identifiers are configured in `config/devices/gpu.json`. The NVML reader executes configured operations and memoizes identical calls within a job. API-native values are scaled by field configuration. NVML memory v2 is used where configured, with the older API path retained for drivers exposing only the older structure.

NVAPI request identifiers, structures, versions, sensor counts, offsets, masks, and decoding scales are configured rather than selected by a hardcoded telemetry catalogue. The configured thermal mapping uses channel 0 for GPU core, channel 1 for hotspot, and channel 7 for VRAM. No other channel mapping or per-chip VRAM temperature is inferred. The configured GPU path does not use an LACT socket/daemon or an `nvidia-smi` subprocess.

## Disk and NVMe

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `disk.nvme_sysfs` | `nvme_sysfs` | realtime | 3600 s | NVMe controller identity and properties from controller sysfs. |
| `disk.block_sysfs` | `block_sysfs` | static | 3600 s | Namespace identity, capacity, queue geometry and static block-device information. |
| `disk.block_sysfs` | `block_sysfs` | dynamic | 4 s | Configured block-device utilization and related dynamic counters. |
| `disk.block_sysfs` | `block_sysfs` | realtime | 2 s | Block I/O counters and rates from successive sysfs samples. |
| `disk.hwmon_sysfs` | `nvme_hwmon_sysfs` | dynamic | 4 s | Controller-associated NVMe temperature channels. |
| `disk.nvme_admin` | `nvme_admin` | static | 600 s | Configured SMART/Health identity and static log fields. |
| `disk.nvme_admin` | `nvme_admin` | dynamic | 60 s | Configured SMART/Health counters and health fields. |

Block I/O accounting uses the kernel's 512-byte sector counters. Rates use consecutive samples and monotonic elapsed time; the first sample establishes a baseline. When a namespace disappears, its previous-sample baseline is discarded; reappearance starts with a new baseline.

The NVMe admin reader performs the configured read-only Get Log Page ioctl and decodes the selected SMART/Health fields. Generic ioctl packing and binary parsing live in the reader; request details and field mappings live in configuration. The configured path does not invoke `nvme-cli` or issue modifying admin commands.

Controller and namespace field selectors include wildcard instance segments. Published cache keys use discovered concrete names, for example `disk.nvme0.model` and `disk.nvme0n1.read_bytes`.

## System

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `system.inventory` | `system_inventory` | static | 3600 s | Platform, DMI/OS/kernel, firmware, boot, package, Secure Boot, TPM, IOMMU and virtualization inventory. |
| `system.runtime` | `system_inventory` | static | 60 s | Configured low-frequency runtime identity/state fields. |
| `system.runtime` | `system_inventory` | dynamic | 5 s | Uptime, load, task counts and sched_ext state. |
| `system.health` | `system_inventory` | static | 600 s | Configured static health and capacity information. |
| `system.health` | `system_inventory` | dynamic | 30 s | systemd health, RAS/EDAC/PCIe counters, kernel taint, filesystem capacity, and swap health/configuration. |
| `system.display` | `system_inventory` | dynamic | 5 s | DRM connector state, active modes and refresh rates. Static EDID identity/capability fields are part of inventory configuration. |
| `system.sensors` | `hwmon_sysfs` | realtime | 3 s | Configured motherboard, chipset, Ethernet and Wi-Fi temperatures/voltages/fan measurements. |

System inventory commands are declared in configuration and executed by the central execution manager. The system reader consumes captured command results rather than launching subprocesses. RAS database access is read-only. Filesystem capacity is queried only for mounted, recognized local filesystems.

The configured board sensor endpoint is selected by its device identity and configured channel mapping. The native kernel hwmon interface is used; no out-of-tree driver is required by this source selection. CPU and DIMM sensor channels are assigned to their respective CPU and memory sources rather than duplicated in the system source.

## Network

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `network.interfaces` | `network` | realtime | 600 s | Interface identity/type, ifindex, operational state, MAC, MTU, speed/duplex/carrier, driver and PCI identity. |
| `network.traffic` | `network` | realtime | 1.5 s | Per-interface RX/TX bytes, packets, errors, drops and throughput rates from sysfs counters. |
| `network.addressing` | `network` | realtime | 30 s | Interface IPv4/IPv6 addresses, default routes and DNS servers. |
| `network.wireless` | `network` | realtime | 10 s | Wireless interface type/state, SSID/BSSID, frequency, signal and TX bitrate. |
| `network.public_ip` | `network` | realtime | 600 s | Public IPv4 and IPv6 through configured bounded `curl` requests. Each family is acquired independently. |
| `network.protocols` | `network` | realtime | 10 s | Established TCP connections, cumulative retransmitted segments and retransmission rate from procfs counters. |

Configured `iw` and `curl` commands are executed by the central execution manager. The network reader does not launch subprocesses. Traffic and TCP rates use monotonic elapsed time and in-memory previous samples. The first sample establishes a baseline; counter resets make the rate unavailable for that sample. Sampling state is not persisted across service restarts.

## Graphics capability inventory

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `graphics.inventory` | `graphics_inventory` | static | 3600 s | Configured Vulkan, headless EGL/OpenGL, OpenCL, VA-API and FFmpeg capability inventory. |

Graphics inventory runs in a supervised process because graphics-library initialization and capability probing can consume substantial memory and retain native driver state. Process exit reclaims those process-local resources. FFmpeg encoder/decoder listings describe build-time capabilities; they do not prove successful hardware encode/decode operation.

## Development-tool inventory

| Source | Reader | Tier | Interval | Configured purpose |
|---|---|---:|---:|---|
| `development.inventory` | `development_inventory` | static | 3600 s | Configured compiler, runtime, package/build, editor, container and deployment-tool availability, paths and versions. |

Development inventory runs in a supervised process. Executable names and argument vectors are configured; the execution manager resolves commands, applies timeouts and captures output. The reader parses those results and publishes only configured properties.

## Execution and source boundaries

- The scheduler owns collection intervals, priorities, job lifecycle, overlap prevention and timeouts.
- The execution manager owns bounded thread/process execution and configured external commands.
- The source registry exposes only explicitly registered readers.
- Each reader interprets its source-specific selectors and returns values under configured field IDs.
- The generic dispatcher validates datatype/unit contracts and constructs device-qualified metric names.
- The cache manager owns stale-state transitions and atomic publication.

No collector or reader should add a hardcoded telemetry metric list, choose its own sampling cadence, or launch external commands directly. Changes to source selection, metric identities, field lists, units or intervals belong in the device configuration.
