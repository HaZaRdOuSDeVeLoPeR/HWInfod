# HWInfod documentation

## 1. Overview and scope

HWInfod is a Linux hardware-information and telemetry service. It schedules configured acquisition jobs, dispatches them to explicitly registered source readers, validates the returned values, and publishes per-device JSON cache files.

The current configuration enables eight device domains:

- `cpu`
- `memory`
- `gpu`
- `disk`
- `system`
- `network`
- `graphics`
- `development`

The project is configuration-driven. Device configuration selects source interfaces, fields, output identities, units, collection intervals, timeouts, execution mode, and priority. Readers implement source access and decoding; they do not own the telemetry metric catalogue or scheduling policy.

HWInfod does not provide a graphical user interface. Its JSON caches are intended for independent consumers.

## 2. Architecture

The configured execution model is:

```text
scheduler.json
    └── enabled device domains
          └── devices/<device>.json
                └── source
                      ├── reader and locator
                      ├── shared settings
                      └── enabled collection tier(s)
                            └── configured fields
                                  └── source-specific pointer

Scheduler
    ├── Execution manager
    ├── Source registry / dispatcher
    └── Cache manager
          └── /run/HWInfod/<device>-info.json
```

A source is an acquisition interface such as procfs, sysfs, hwmon, NVML, NVAPI, an ioctl, or a configured inventory probe. A field is a configured selector within that source. Different source readers may interpret `pointer` differently; the configuration format intentionally does not impose one universal pointer language.

### 2.1 Collection modes and tiers

A source declares one of two modes:

- `tiered`: the source may define independently scheduled `static`, `dynamic`, and `realtime` jobs. The configuration must contain exactly these three tier entries; individual tiers can be disabled.
- `single`: the source defines exactly one `realtime` tier.

A tier has its own interval, timeout, execution selection, priority, optional settings, and explicit field list. Source-level settings are inherited by each tier. Tier-level settings recursively override matching source-level settings.

A source can therefore publish different configured fields at different cadences without requiring the reader to contain a metric list. The same metric ID should not be configured in multiple independently scheduled jobs unless the last-completed-publication behavior is intentional.

### 2.2 Component responsibilities

| Component | Responsibility |
|---|---|
| `HWInfod.py` | Command-line entry point, logging setup, configuration validation, reader listing, and service startup. |
| `core.config` | Loads and validates scheduler/device configuration, expands enabled sources and tiers into job specifications, and merges settings. |
| `core.scheduler` | Owns deadlines, priority ordering, job lifecycle, overlap prevention, timeouts, failure handling, and shutdown. |
| `core.executor` | Owns bounded thread/process execution and all configured external command execution. |
| `core.source_registry` | Maps configured reader identifiers to explicitly registered reader functions. Configuration cannot dynamically import arbitrary modules. |
| `core.source_dispatch` | Invokes the selected reader, validates returned datatypes and finite numeric values, applies configured units, and constructs device-qualified metric names. |
| `collectors/` | Contains device-domain collectors and source-reader implementations. These modules implement acquisition mechanics, not collection cadence or a hardcoded telemetry catalogue. |
| `core.cache` | Maintains per-device documents, records timestamps and stale state, and atomically publishes JSON snapshots. |
| `core.diagnostics` | Optionally records scheduler job outcomes separately from telemetry caches. |

The central execution manager owns configured command execution. Commands are represented as an executable plus an argument vector; they are not evaluated by a shell. It applies timeouts, captures output, and can expand a configured command over a safe sysfs/procfs glob. Readers consume the captured command results where configured; collectors do not launch subprocesses directly.
A source may declare `settings.command_dependencies` selectors that match field-pointer properties to command IDs. Dependencies can list fixed `commands`, or use `command_ref` to resolve a command ID from a configured collection using the dynamic field instance (for example, a tool-specific version field). This connects captured command execution time to the metrics that consume those results without embedding command names or timing logic in readers. Shared commands are attributed once to the first matching metric.

### 2.3 Process isolation

The graphics and development inventory tiers are configured for process execution. Graphics inventory initializes native graphics/video libraries and can retain substantial process-local memory or driver state. Running it in a supervised worker process allows those resources to be reclaimed when the inventory job exits. Development inventory is also an hourly process job. Both use the shared process execution path; neither collector implements its own scheduler or process manager.

## 3. Configuration

The shipped configuration uses schema version 2 for both the global scheduler file and each device file.

### 3.1 Global scheduler configuration

`config/scheduler.json` contains:

| Key | Purpose |
|---|---|
| `schema_version` | Must be `2`. |
| `enabled_devices` | Non-empty list of device configuration names to load. |
| `scheduler.max_workers` | Maximum worker threads. |
| `scheduler.max_pending_tasks` | Scheduler/executor pending-task limit. |
| `scheduler.max_subprocesses` | Maximum concurrent supervised subprocesses/commands. |
| `scheduler.default_execution` | `thread` or `process`. |
| `scheduler.execution_overrides` | Optional per-job execution overrides keyed by `device.source.tier`. |
| `scheduler.cache_directory` | Absolute path for cache and optional diagnostics files. |
| `post_processing.diagnostics` | Enables per-metric collection diagnostics. Defaults to false. |
| `post_processing.statistics` | Adds running numeric statistics to each numeric metric cache record. Defaults to false. |

The shipped cache directory is `/run/HWInfod`. The systemd unit creates this runtime directory and grants the service write access to it.

### 3.2 Device configuration

Each enabled device has a matching file at `config/devices/<device>.json` with:

- `schema_version`: must be `2`.
- `device`: must match the filename and the corresponding entry in `enabled_devices`.
- `sources`: an object keyed by source identifier.

Each source defines:

| Key | Purpose |
|---|---|
| `enabled` | Enables or disables the source; defaults to true. |
| `reader` | Identifier of an explicitly registered source reader. |
| `mode` | `tiered` or `single`. |
| `locator` | Source-specific device selection or discovery information. |
| `settings` | Source-level settings inherited by its tiers. |
| `tiers` | Exactly `static`, `dynamic`, and `realtime` for tiered mode, or only `realtime` for single mode. |

An enabled tier defines `enabled`, `interval_ms`, `timeout_ms`, `execution`, `priority`, optional `settings`, and `fields`. `execution` accepts `thread`, `process`, or `default`. `default` resolves through `scheduler.execution_overrides["device.source.tier"]` and then `scheduler.default_execution`.

### 3.3 Field declarations

Each field defines:

```json
{
  "id": "temperature_c",
  "datatype": "number",
  "pointer": { "reader_specific_selector": "..." },
  "unit": "°C"
}
```

Supported datatypes are `number`, `integer`, `text`, `boolean`, and `json`. Numeric fields must declare a unit symbol recognized by `core/units.py`. Text, boolean, and JSON fields must not declare a unit. Field IDs are lowercase, dot-separated metric identifiers; wildcard segments are supported for dynamically discovered instances.

The configured field ID is the publication identity. The generic dispatcher prefixes it with the device name, producing keys such as `cpu.frequency_mhz` or `disk.nvme0n1.read_bytes`. Source-native names may appear inside reader implementations and pointers because they describe source access, not the published metric catalogue.

### 3.4 Configuration ownership rule

The configuration is the sole authority for:

- which device sources are enabled;
- which reader is selected;
- which fields are queried and published;
- published metric IDs and datatypes;
- numeric unit symbols;
- collection intervals, timeouts, execution mode, and priority.

A reader should only implement how to retrieve and decode the configured fields. It must not add hardcoded output metrics, silently expand a fixed metric catalogue, or choose its own polling interval.

## 4. Scheduling and execution

The scheduler expands each enabled source tier into an independent job. Jobs are ordered by priority and deadline. A job is not submitted again while its previous execution is still running. If a deadline is missed because a job overlaps or execution capacity is exhausted, the scheduler advances the deadline rather than building an unbounded backlog.

Each job has a configured timeout. The execution manager supervises worker threads and processes, bounds subprocess concurrency, and terminates timed-out subprocess process groups. Configured commands use executable names and argument arrays; shell expansion, pipelines, and shell operators are not provided.

The scheduler marks the configured metric selectors stale when a job fails or times out. A successful result first marks the job's configured selectors stale and then republishes the fields returned by that successful run as fresh. This ensures that a dynamically discovered instance that disappears does not remain represented as a current reading.

The scheduler handles SIGTERM and SIGINT as orderly stop requests, shuts down its executors, processes completed work, and exits.

## 5. Cache API

### 5.1 Files

The cache manager writes one file per device into the configured cache directory. With the shipped configuration, the files are:

```text
/run/HWInfod/
├── cpu-info.json
├── memory-info.json
├── gpu-info.json
├── disk-info.json
├── system-info.json
├── network-info.json
├── graphics-info.json
└── development-info.json
```

A file is present when its device has been loaded/published by the service; an unavailable device or disabled domain may not have a corresponding file.

### 5.2 Document structure

Cache schema version 3 has this top-level structure:

```json
{
  "schema_version": 3,
  "device": "cpu",
  "updated_at": 1797440000.0,
  "metrics": {
    "cpu.frequency_mhz": {
      "value": 4200.0,
      "unit": "MHz",
      "source": "linux",
      "collected_at": 1797440000.0,
      "stale": false
    }
  }
}
```

The example metric is illustrative. Actual metric keys and units are defined by the enabled device configuration.

| Property | Meaning |
|---|---|
| `schema_version` | Cache contract version; currently `3`. |
| `device` | Device-domain identifier. |
| `updated_at` | Unix timestamp of the most recent document update. |
| `metrics` | Map of fully qualified metric IDs to records. |
| `value` | Metric value. May be a number, integer, string, boolean, JSON object/array, or null according to the configured datatype. |
| `unit` | Configured unit symbol; empty for non-numeric values. |
| `source` | Source identifier that produced the metric. |
| `collected_at` | Unix timestamp associated with the metric publication. |
| `stale` | `false` for a successful current publication; `true` when the last value is retained but the configured source job has not produced a current value. |

### 5.3 Freshness and failure behavior

A failed or timed-out job does not erase the last good value. The cache retains that value and marks the corresponding configured metric stale. Consumers should check both the record and its `stale` flag before presenting a value as current. A consumer should display an unavailable indicator rather than silently treating a stale value as fresh.

When the service loads a supported cache left from a previous service lifetime, it marks existing records stale before new collection results arrive. This avoids presenting pre-restart readings as current. Cache files with an unsupported schema version are ignored.

### 5.4 Atomic publication

The cache manager writes a temporary file in the cache directory, flushes it, applies the configured file mode, and atomically replaces the destination with `os.replace`. Readers therefore observe either the previous complete JSON document or the next complete document, not a partially written file. The manager can batch multiple device updates during one scheduler cycle to reduce redundant writes.

### 5.5 Optional post-processing

When `post_processing.diagnostics` is true, `diagnostics.json` stores per-metric run, error, and timeout counts plus minimum, maximum, and average collection durations. Durations include reader-side acquisition and configured external command execution where the field declares a command dependency. When a command is shared by multiple fields, its duration is attributed once to the first matching metric to avoid double-counting. The most recent error is retained for diagnosis. Diagnostics are separate from device caches. When disabled, command timing is not propagated into metrics, the diagnostics manager is not created, and no diagnostics file is written.

When `post_processing.statistics` is true, numeric cache records gain `count`, `average`, `min`, and `max` fields. These are maintained incrementally and don't survive service restarts. Boolean, text, JSON, null, and non-finite values are excluded. The feature is independent of diagnostics.

## 6. Device coverage

The shipped source selections and their current intervals are documented in [SOURCE_SELECTION.md](SOURCE_SELECTION.md). The eight domains cover CPU, memory, NVIDIA GPU, disk/NVMe, system sensors and inventory, network, graphics capability inventory, and development-tool inventory.

The source selection document is generated from the shipped configuration and describes the current checkout. If intervals, enabled tiers, fields, or reader assignments change, update that document to match the configuration.

## 7. Installation and service operation

### 7.1 Requirements

- A Linux system with Python 3 and systemd.
- Root privileges for installation and for the service's hardware-interface access.
- Kernel and driver interfaces required by the enabled sources.
- The `pynvml` Python module (provided by the `nvidia-ml-py` distribution) for the configured NVML path. The NVML binding is imported optionally, so its absence does not prevent unrelated domains from running.
- Optional external utilities required by configured probes (for example, `curl`, `iw`, and graphics/video inspection tools) when those configured commands are enabled.

The core service otherwise uses Python's standard library. Individual hardware sources may also depend on kernel interfaces and native driver libraries. Missing sources, bindings, libraries, or commands should be treated as unavailable telemetry, not as a guarantee that every device supports every metric.

### 7.2 Install

From the repository root:

```bash
python3 HWInfod.py --check-config
sudo ./install.sh
```

The installer validates the repository configuration and source readers before installing. It installs the application under `/usr/lib/HWInfod`, default configuration under `/etc/HWInfod`, the systemd unit, and documentation under `/usr/share/doc/HWInfod`.

On first installation, configuration files are copied from the repository. On later installations, existing files are preserved; newly introduced configuration files are added only when they do not already exist. Review configuration changes between releases before adopting new defaults.

### 7.3 Service

```bash
systemctl status HWInfod.service
journalctl -u HWInfod.service -f
```

The service runs as root, creates `/run/HWInfod`, and writes cache files there. The unit enables common systemd protections, uses a read-only system view, and grants the configured writable paths required by the cache and Ryzen SMU mailbox access.

### 7.4 Uninstall

```bash
sudo ./uninstall.sh
```

The uninstall script disables the service and removes the unit, installed application, installed documentation, and runtime cache. It intentionally preserves `/etc/HWInfod`. Remove that directory separately only if you also want to discard the configuration:

```bash
sudo rm -rf /etc/HWInfod
```

## 8. Validation and development

Run from the repository root:

```bash
python3 HWInfod.py --check-config
python3 HWInfod.py --list-readers
python3 -m unittest discover -s tests -v
```

`--check-config` loads the configured device domains, validates the schema and field declarations, and confirms that every configured reader identifier is registered. `--list-readers` prints the explicitly registered reader identifiers.

The test suite exercises configuration validation, scheduling, cache behavior, execution boundaries, source readers, unit handling, and device-specific parsing. Hardware-dependent behavior should additionally be checked on the target machine because unit tests cannot guarantee that a particular kernel, driver, device, or firmware exposes every configured interface.

Before a public source release, remove generated Python bytecode and test artifacts:

```bash
./scripts/clean-release.sh
```

## 9. Operational considerations and limitations

- HWInfod is Linux-focused; source availability depends on the kernel, hardware, driver, firmware, and permissions.
- NVIDIA-specific GPU telemetry depends on the configured NVML/NVAPI paths and installed driver interfaces.
- Ryzen SMU metrics depend on the configured SMU interfaces and supported firmware/driver behavior. The UMC reader is configured for the supported Raphael path and does not imply universal AMD-generation support.
- The first sample of a counter-derived rate establishes a baseline; a rate may not be available until a later sample.
- Dynamic device instances can appear or disappear. Missing instances retain their last value as stale until a successful publication refreshes them.
- Graphics inventory is process-isolated because of its memory and native-library behavior; it is not a realtime frame-monitoring facility.
- Development inventory reports configured tool availability and versions; it does not validate that every tool can successfully build or deploy a project.
- Cache consumers must respect `stale` and must not assume every optional metric is present.
- The current service configuration and this repository's device JSON files are authoritative. This document does not promise metrics that are not configured in the checkout.

## 10. Design invariants

1. The scheduler owns collection cadence, job lifecycle, overlap prevention, and timeouts.
2. The execution manager owns bounded execution and all configured external commands.
3. Configuration owns source selection, metric identities, field selectors, units, and intervals.
4. Source readers implement acquisition mechanics for their configured fields and do not own a hardcoded metric catalogue.
5. The generic dispatcher validates values and publishes device-qualified metric identities.
6. The cache manager owns freshness state and atomic publication.
7. Presentation tools consume the cache; they do not need to duplicate hardware collection.
