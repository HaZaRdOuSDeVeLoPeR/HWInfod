from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from .models import SourceJobSpec
from .units import is_known_unit


class ConfigurationError(ValueError):
    pass


IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]*")
FIELD_ID = re.compile(r"(?:[a-z0-9][a-z0-9_-]*|\*)(?:\.(?:[a-z0-9][a-z0-9_-]*|\*))*")
TIERS = ("static", "dynamic", "realtime")
DATATYPES = {"number", "integer", "text", "boolean", "json"}


def _read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(f"cannot read configuration {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigurationError(f"configuration must contain a JSON object: {path}")
    return value


def _positive_int(value: Any, name: str, minimum: int = 1) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ConfigurationError(f"{name} must be an integer >= {minimum}")
    return value


def _merge_settings(source: dict[str, Any], tier: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(source)
    for key, value in tier.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_settings(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged

def _validate_commands(settings: dict[str, Any], job_id: str) -> None:
    commands = settings.get("commands", [])
    if not isinstance(commands, list):
        raise ConfigurationError(f"{job_id}.settings.commands must be an array")
    seen: set[str] = set()
    for index, command in enumerate(commands):
        name = f"{job_id}.settings.commands[{index}]"
        if not isinstance(command, dict):
            raise ConfigurationError(f"{name} must be an object")
        command_id = command.get("id")
        executable = command.get("executable")
        args = command.get("args", [])
        timeout = command.get("timeout_ms", 2000)
        if not isinstance(command_id, str) or not IDENTIFIER.fullmatch(command_id) or command_id in seen:
            raise ConfigurationError(f"{name}.id must be a unique identifier")
        if not isinstance(executable, str) or not executable or "\x00" in executable:
            raise ConfigurationError(f"{name}.executable must be a non-empty executable name")
        if not isinstance(args, list) or any(not isinstance(arg, str) or "\x00" in arg for arg in args):
            raise ConfigurationError(f"{name}.args must be an array of strings")
        _positive_int(timeout, f"{name}.timeout_ms")
        for_each = command.get("for_each")
        if for_each is not None:
            if not isinstance(for_each, dict) or for_each.get("root") not in ("sys", "proc"):
                raise ConfigurationError(f"{name}.for_each must specify root='sys' or root='proc'")
            pattern = for_each.get("pattern")
            instance_from = for_each.get("instance_from", "parent_name")
            if (not isinstance(pattern, str) or not pattern or pattern.startswith("/")
                    or ".." in Path(pattern).parts or not re.fullmatch(r"[A-Za-z0-9_./*+?!\[\]-]+", pattern)):
                raise ConfigurationError(f"{name}.for_each.pattern must be a safe relative glob")
            if instance_from not in ("name", "parent_name"):
                raise ConfigurationError(f"{name}.for_each.instance_from must be name or parent_name")
            if any("{instance}" not in arg for arg in args) and "{instance}" not in " ".join(args):
                raise ConfigurationError(f"{name}.for_each requires an {{instance}} argument placeholder")
        seen.add(command_id)


def _validate_field(field: Any, where: str) -> dict[str, Any]:
    if not isinstance(field, dict):
        raise ConfigurationError(f"{where}: each field must be an object")
    field_id = field.get("id")
    if not isinstance(field_id, str) or not FIELD_ID.fullmatch(field_id):
        raise ConfigurationError(f"{where}: field id must be a safe lowercase metric identifier")
    datatype = field.get("datatype")
    if datatype not in DATATYPES:
        raise ConfigurationError(f"{where}.{field_id}: unsupported datatype")
    pointer = field.get("pointer")
    if not isinstance(pointer, dict):
        raise ConfigurationError(f"{where}.{field_id}.pointer must be an object")
    command_dependencies = pointer.get("commands")
    if command_dependencies is not None and (
        not isinstance(command_dependencies, list)
        or any(not isinstance(command_id, str) or not IDENTIFIER.fullmatch(command_id)
               for command_id in command_dependencies)
        or len(command_dependencies) != len(set(command_dependencies))
    ):
        raise ConfigurationError(
            f"{where}.{field_id}.pointer.commands must be an array of unique command identifiers"
        )
    unit = field.get("unit")
    if datatype in ("text", "boolean", "json") and unit is not None:
        raise ConfigurationError(f"{where}.{field_id}: non-numeric fields cannot declare units")
    if datatype in ("number", "integer"):
        if not isinstance(unit, str) or not unit:
            raise ConfigurationError(f"{where}.{field_id}: numeric fields must declare a unit symbol")
        if not is_known_unit(unit):
            raise ConfigurationError(f"{where}.{field_id}: unknown unit symbol {unit!r}")
    return field


def load_configuration(config_dir: Path) -> tuple[dict[str, Any], list[SourceJobSpec]]:
    global_config = _read_object(config_dir / "scheduler.json")
    if global_config.get("schema_version") != 2:
        raise ConfigurationError("scheduler configuration schema_version must be 2")
    post_processing = global_config.get("post_processing", {})
    if not isinstance(post_processing, dict):
        raise ConfigurationError("post_processing must be an object")
    for option in ("diagnostics", "statistics"):
        if not isinstance(post_processing.get(option, False), bool):
            raise ConfigurationError(f"post_processing.{option} must be a boolean")
    scheduler = global_config.get("scheduler")
    if not isinstance(scheduler, dict):
        raise ConfigurationError("scheduler must be an object")
    _positive_int(scheduler.get("max_workers", 4), "scheduler.max_workers")
    _positive_int(scheduler.get("max_pending_tasks", 16), "scheduler.max_pending_tasks", 0)
    _positive_int(scheduler.get("max_subprocesses", 1), "scheduler.max_subprocesses")
    overrides = scheduler.get("execution_overrides", {})
    if not isinstance(overrides, dict):
        raise ConfigurationError("scheduler.execution_overrides must be an object")
    default_execution = scheduler.get("default_execution", "thread")
    if default_execution not in ("thread", "process"):
        raise ConfigurationError("scheduler.default_execution must be thread or process")
    cache_directory = scheduler.get("cache_directory", "/run/HWInfod")
    if not isinstance(cache_directory, str) or not cache_directory.startswith("/"):
        raise ConfigurationError("scheduler.cache_directory must be an absolute path")
    enabled_devices = global_config.get("enabled_devices")
    if not isinstance(enabled_devices, list) or not enabled_devices or any(
        not isinstance(device, str) or not IDENTIFIER.fullmatch(device) for device in enabled_devices
    ):
        raise ConfigurationError("enabled_devices must be a non-empty array of device identifiers")
    if len(set(enabled_devices)) != len(enabled_devices):
        raise ConfigurationError("enabled_devices contains duplicates")

    jobs: list[SourceJobSpec] = []
    seen_sources: set[tuple[str, str]] = set()
    seen_jobs: set[tuple[str, str, str]] = set()
    devices_dir = config_dir / "devices"
    if not devices_dir.is_dir():
        raise ConfigurationError(f"missing device configuration directory: {devices_dir}")

    for device in enabled_devices:
        path = devices_dir / f"{device}.json"
        config = _read_object(path)
        if config.get("schema_version") != 2:
            raise ConfigurationError(f"{path}: device configuration schema_version must be 2")
        if config.get("device") != device:
            raise ConfigurationError(f"{path}: device must match filename and enabled_devices")
        sources = config.get("sources")
        if not isinstance(sources, dict):
            raise ConfigurationError(f"{path}: sources must be an object")

        for source_id, source in sources.items():
            if not isinstance(source_id, str) or not IDENTIFIER.fullmatch(source_id):
                raise ConfigurationError(f"{path}: invalid source identifier {source_id!r}")
            if (device, source_id) in seen_sources:
                raise ConfigurationError(f"duplicate source: {device}.{source_id}")
            seen_sources.add((device, source_id))
            if not isinstance(source, dict):
                raise ConfigurationError(f"{path}: source {source_id} must be an object")
            enabled = source.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ConfigurationError(f"{device}.{source_id}.enabled must be boolean")
            reader = source.get("reader")
            if not isinstance(reader, str) or not IDENTIFIER.fullmatch(reader):
                raise ConfigurationError(f"{device}.{source_id}.reader must be a safe reader identifier")
            mode = source.get("mode")
            if mode not in ("tiered", "single"):
                raise ConfigurationError(f"{device}.{source_id}.mode must be tiered or single")
            locator = source.get("locator", {})
            source_settings = source.get("settings", {})
            if not isinstance(locator, dict) or not isinstance(source_settings, dict):
                raise ConfigurationError(f"{device}.{source_id}: locator and settings must be objects")
            tiers = source.get("tiers")
            if not isinstance(tiers, dict):
                raise ConfigurationError(f"{device}.{source_id}.tiers must be an object")
            expected_tiers = {"realtime"} if mode == "single" else set(TIERS)
            if set(tiers) != expected_tiers:
                raise ConfigurationError(
                    f"{device}.{source_id}: {mode} mode requires exactly {sorted(expected_tiers)} tiers"
                )
            if not enabled:
                continue

            for tier_name in TIERS:
                if tier_name not in tiers:
                    continue
                tier = tiers[tier_name]
                if not isinstance(tier, dict):
                    raise ConfigurationError(f"{device}.{source_id}.{tier_name} must be an object")
                tier_enabled = tier.get("enabled", True)
                if not isinstance(tier_enabled, bool):
                    raise ConfigurationError(f"{device}.{source_id}.{tier_name}.enabled must be boolean")
                if not tier_enabled:
                    continue
                interval = _positive_int(tier.get("interval_ms"), f"{device}.{source_id}.{tier_name}.interval_ms")
                timeout = _positive_int(tier.get("timeout_ms", 2000), f"{device}.{source_id}.{tier_name}.timeout_ms")
                execution = tier.get("execution", "default")
                job_id = f"{device}.{source_id}.{tier_name}"
                if execution == "default":
                    execution = overrides.get(job_id, default_execution)
                if execution not in ("thread", "process"):
                    raise ConfigurationError(f"{job_id}.execution must resolve to thread or process")
                priority = tier.get("priority", 50)
                _positive_int(priority, f"{job_id}.priority", 0)
                tier_settings = tier.get("settings", {})
                fields = tier.get("fields")
                if not isinstance(tier_settings, dict) or not isinstance(fields, list) or not fields:
                    raise ConfigurationError(f"{job_id} requires settings object and non-empty fields array")
                validated_fields = tuple(_validate_field(field, job_id) for field in fields)
                merged_settings = _merge_settings(source_settings, tier_settings)
                _validate_commands(merged_settings, job_id)
                command_ids = {item["id"] for item in merged_settings.get("commands", [])}
                for field in validated_fields:
                    field_commands = field["pointer"].get("commands", [])
                    if any(command_id not in command_ids for command_id in field_commands):
                        raise ConfigurationError(
                            f"{job_id}.{field['id']}.pointer.commands references an unknown command id"
                        )
                dependencies = merged_settings.get("command_dependencies", [])
                if not isinstance(dependencies, list):
                    raise ConfigurationError(f"{job_id}.settings.command_dependencies must be an array")
                for index, dependency in enumerate(dependencies):
                    where = f"{job_id}.settings.command_dependencies[{index}]"
                    if not isinstance(dependency, dict):
                        raise ConfigurationError(f"{where} must be an object")
                    selector = dependency.get("match")
                    command_list = dependency.get("commands")
                    command_ref = dependency.get("command_ref")
                    if (not isinstance(selector, dict) or not selector
                            or any(not isinstance(key, str) or not isinstance(value, str)
                                   for key, value in selector.items())):
                        raise ConfigurationError(f"{where}.match must be a non-empty string selector object")
                    if (command_list is None) == (command_ref is None):
                        raise ConfigurationError(
                            f"{where} must define exactly one of commands or command_ref"
                        )
                    if command_list is not None:
                        if (not isinstance(command_list, list) or not command_list
                                or any(not isinstance(command_id, str) or command_id not in command_ids
                                       for command_id in command_list)
                                or len(command_list) != len(set(command_list))):
                            raise ConfigurationError(
                                f"{where}.commands must reference unique configured command ids"
                            )
                    else:
                        if not isinstance(command_ref, dict):
                            raise ConfigurationError(f"{where}.command_ref must be an object")
                        collection_name = command_ref.get("collection")
                        reference_match = command_ref.get("match")
                        command_field = command_ref.get("command_field")
                        collection = merged_settings.get(collection_name) if isinstance(collection_name, str) else None
                        if (not isinstance(collection_name, str) or not collection_name
                                or not isinstance(collection, list)):
                            raise ConfigurationError(
                                f"{where}.command_ref.collection must name a configured array"
                            )
                        if (not isinstance(reference_match, dict) or not reference_match
                                or any(not isinstance(key, str) or not isinstance(value, str)
                                       for key, value in reference_match.items())):
                            raise ConfigurationError(
                                f"{where}.command_ref.match must be a non-empty string selector object"
                            )
                        if not isinstance(command_field, str) or not command_field:
                            raise ConfigurationError(
                                f"{where}.command_ref.command_field must be a non-empty string"
                            )
                        instance_tokens = sum(value.count("{instance}") for value in reference_match.values())
                        matching_wildcard_fields = [
                            field for field in validated_fields
                            if field["id"].count("*") == 1
                            and all(field["pointer"].get(key) == expected for key, expected in selector.items())
                        ]
                        if instance_tokens != 1 or not matching_wildcard_fields:
                            raise ConfigurationError(
                                f"{where}.command_ref.match must use {{instance}} exactly once and match a single-wildcard field"
                            )
                        if not collection:
                            raise ConfigurationError(
                                f"{where}.command_ref.collection must not be empty"
                            )
                        matching_entries = []
                        for entry in collection:
                            if not isinstance(entry, dict):
                                raise ConfigurationError(
                                    f"{where}.command_ref.collection entries must be objects"
                                )
                            for key, expected in reference_match.items():
                                actual = entry.get(key)
                                if actual is None or (expected == "{instance}" and not isinstance(actual, str)):
                                    raise ConfigurationError(
                                        f"{where}.command_ref.match references missing or incompatible collection fields"
                                    )
                            if all(
                                expected == "{instance}" or entry.get(key) == expected
                                for key, expected in reference_match.items()
                            ):
                                matching_entries.append(entry)
                        if not matching_entries:
                            raise ConfigurationError(
                                f"{where}.command_ref.match does not match any collection entries"
                            )
                        for entry in matching_entries:
                            command_id = entry.get(command_field)
                            if command_id is not None and (
                                not isinstance(command_id, str) or command_id not in command_ids
                            ):
                                raise ConfigurationError(
                                    f"{where}.command_ref references an unknown command id"
                                )
                    if not any(
                        all(field["pointer"].get(key) == expected for key, expected in selector.items())
                        for field in validated_fields
                    ):
                        raise ConfigurationError(f"{where}.match does not match any configured field pointer")
                key = (device, source_id, tier_name)
                if key in seen_jobs:
                    raise ConfigurationError(f"duplicate source tier job: {job_id}")
                seen_jobs.add(key)
                jobs.append(SourceJobSpec(
                    device=device,
                    source=source_id,
                    tier=tier_name,
                    reader=reader,
                    interval_ms=interval,
                    timeout_ms=timeout,
                    execution=execution,
                    priority=priority,
                    locator=deepcopy(locator),
                    settings=merged_settings,
                    fields=validated_fields,
                ))
    return global_config, jobs
