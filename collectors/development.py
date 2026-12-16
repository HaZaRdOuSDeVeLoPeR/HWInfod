"""Pure parsing helpers for scheduler-executed development-tool probes."""
from __future__ import annotations

from core.models import Metric


def _first_line(output: str) -> str | None:
    for line in output.splitlines():
        value = line.strip()
        if value:
            return value[:512]
    return None


def collect_tool(
    command: dict,
    result: dict | None,
    *,
    package_version: str | None = None,
) -> dict[str, Metric]:
    """Translate one scheduler-captured command result into tool properties."""
    version_source = "package-manager" if command.get("version_source") == "pacman_local_db" else "version-command"
    executable = result.get("executable") if result else None
    if not result or not result.get("available"):
        return {
            "available": Metric(False, "", "PATH"),
            "version": Metric(None, "", version_source),
            "path": Metric(None, "", "PATH"),
        }

    if command.get("version_source") == "pacman_local_db":
        values = {
            "available": Metric(True, "", "PATH"),
            "version": Metric(package_version, "", "package-manager"),
            "path": Metric(executable, "", "PATH"),
        }
        if package_version is None:
            values["error"] = Metric(
                "package ownership/version not found in local Pacman database",
                "", "package-manager",
            )
        return values

    output = "\n".join(part for part in (result.get("stdout", ""), result.get("stderr", "")) if part)
    version = _first_line(output)
    successful = result.get("returncode") == 0 and version is not None
    values = {
        "available": Metric(True, "", "PATH"),
        "version": Metric(version if successful else None, "", "version-command"),
        "path": Metric(executable, "", "PATH"),
    }
    if not successful:
        error = result.get("error")
        if not error:
            error = f"exit status {result.get('returncode')}" if result.get("returncode") is not None else "no version output"
        values["error"] = Metric(str(error)[:512], "", "version-command")
    return values
