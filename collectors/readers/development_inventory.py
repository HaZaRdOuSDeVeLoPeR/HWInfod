"""Configuration-driven local development-tool version acquisition."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from core.models import Metric
from core.source_registry import register_source
from collectors.development import collect_tool
from ._shared import expand_field_id


def _pacman_package_version(database: Path, executable: str) -> str | None:
    """Resolve an executable's owning package version from the local ALPM DB."""
    path = Path(executable)
    candidates = {path.as_posix().lstrip("/")}
    try:
        candidates.add(path.resolve(strict=False).as_posix().lstrip("/"))
    except OSError:
        pass

    try:
        package_directories = sorted(item for item in database.iterdir() if item.is_dir())
    except OSError:
        return None

    for package in package_directories:
        files_path = package / "files"
        desc_path = package / "desc"
        try:
            files_text = files_path.read_text(encoding="utf-8", errors="replace")
            in_files = False
            owns_executable = False
            for line in files_text.splitlines():
                if line == "%FILES%":
                    in_files = True
                    continue
                if line.startswith("%") and line.endswith("%"):
                    in_files = False
                    continue
                if in_files and line.lstrip("./") in candidates:
                    owns_executable = True
                    break
            if not owns_executable:
                continue
            desc = desc_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        section = None
        name = version = None
        for line in desc.splitlines():
            if line.startswith("%") and line.endswith("%"):
                section = line.strip("%")
            elif line and section == "NAME" and name is None:
                name = line
            elif line and section == "VERSION" and version is None:
                version = line
        if name and version:
            return version
    return None


@register_source("development_inventory")
def read_development_inventory(
    locator: dict[str, Any], settings: dict[str, Any], fields: tuple[dict[str, Any], ...]
) -> dict[str, Metric]:
    """Run configured command probes and expand configured property fields."""
    tools = settings.get("tools")
    if not isinstance(tools, list):
        raise ValueError("development settings.tools must be an array")
    command_results = settings.get("_command_results", {})
    if not isinstance(command_results, dict):
        raise ValueError("development command results must be an object")

    result: dict[str, Metric] = {}
    seen: set[str] = set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise ValueError("each development tool configuration must be an object")
        tool_id = tool.get("id")
        if not isinstance(tool_id, str) or not tool_id or tool_id in seen:
            raise ValueError(f"invalid or duplicate development tool id: {tool_id!r}")
        seen.add(tool_id)

        package_version = None
        if tool.get("version_source") == "pacman_local_db":
            executable_name = tool.get("executable")
            executable = shutil.which(executable_name) if isinstance(executable_name, str) else None
            command_result = {
                "available": executable is not None,
                "executable": executable,
            }
            if executable is not None:
                package_version = _pacman_package_version(
                    Path(settings.get("pacman_local_db", "/var/lib/pacman/local")), executable
                )
        else:
            command_result = command_results.get(tool.get("command_id", tool_id))

        if tool.get("version_source") == "pacman_local_db":
            values = collect_tool(tool, command_result, package_version=package_version)
        else:
            values = collect_tool(tool, command_result)
        for field in fields:
            property_name = field["pointer"].get("property")
            if property_name not in values:
                continue
            field_id = expand_field_id(field, tool_id)
            result[field_id] = values[property_name]
    return result
