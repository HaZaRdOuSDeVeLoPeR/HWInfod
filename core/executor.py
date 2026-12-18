from __future__ import annotations
import json
import os
import signal
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, Future
from pathlib import Path
from typing import Any

from .models import Metric, SourceJobSpec
from .source_dispatch import collect_source


class ExecutionManager:
    def __init__(self, root: Path, max_workers: int, max_subprocesses: int):
        self.root = root
        self.threads = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="HWInfod")
        self.processes = ThreadPoolExecutor(max_workers=max_subprocesses, thread_name_prefix="HWInfod-Process")
        self.command_slots = threading.BoundedSemaphore(max_subprocesses)

    def submit(
        self, job: SourceJobSpec, settings: dict[str, Any],
        on_start: Callable[[float], None] | None = None,
    ) -> Future:
        if job.execution == "process":
            return self.processes.submit(self._run_process, job, settings, on_start)
        return self.threads.submit(self._run_thread, job, settings, on_start)

    def _run_thread(
        self, job: SourceJobSpec, settings: dict[str, Any],
        on_start: Callable[[float], None] | None,
    ) -> dict[str, Metric]:
        if on_start is not None:
            on_start(time.monotonic())
        prepared = self._prepare_settings(settings, job.timeout_ms)
        return collect_source(job, prepared)

    def _prepare_settings(self, settings: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        """Execute configured external commands at the scheduler boundary.

        Readers receive captured results and never create child processes.
        Commands may optionally be expanded over a configured procfs/sysfs glob.
        """
        commands = settings.get("commands", [])
        if not commands:
            return settings
        if not isinstance(commands, list):
            raise ValueError("settings.commands must be an array")

        prepared = dict(settings)
        results: dict[str, dict[str, Any]] = {}
        deadline = time.monotonic() + max(1, timeout_ms) / 1000.0
        env = os.environ.copy()
        env.update({"LC_ALL": "C", "LANG": "C"})

        def execute(executable: str, args: list[str], command_timeout: int) -> dict[str, Any]:
            resolved = shutil.which(executable)
            item: dict[str, Any] = {
                "available": resolved is not None, "executable": resolved,
                "returncode": None, "stdout": "", "stderr": "",
                "timed_out": False, "error": None, "duration_ms": 0.0,
            }
            if resolved is None:
                return item
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.command_slots.acquire(timeout=max(0.0, remaining)):
                item["timed_out"] = True
                item["error"] = "source job deadline exhausted before command execution"
                return item
            process = None
            command_started = time.monotonic()
            try:
                remaining = deadline - command_started
                if remaining <= 0:
                    item["timed_out"] = True
                    item["error"] = "source job deadline exhausted before command execution"
                else:
                    process = subprocess.Popen(
                        [resolved, *args], stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, errors="replace", env=env,
                        start_new_session=True,
                    )
                    try:
                        stdout, stderr = process.communicate(timeout=min(command_timeout / 1000.0, remaining))
                        item.update(returncode=process.returncode,
                                    stdout=stdout[:2_000_000], stderr=stderr[:2_000_000])
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        stdout, stderr = process.communicate()
                        item["timed_out"] = True
                        item["error"] = f"command timed out after {command_timeout} ms"
                        item["stdout"] = (stdout or "")[:2_000_000]
                        item["stderr"] = (stderr or "")[:2_000_000]
            except OSError as exc:
                item["error"] = str(exc)[:512]
            finally:
                item["duration_ms"] = round((time.monotonic() - command_started) * 1000.0, 3)
                self.command_slots.release()
            return item

        for command in commands:
            if not isinstance(command, dict):
                raise ValueError("each configured command must be an object")
            command_id = command.get("id")
            executable = command.get("executable")
            args = command.get("args", [])
            command_timeout = command.get("timeout_ms", timeout_ms)
            if (not isinstance(command_id, str) or not command_id
                    or not isinstance(executable, str) or not executable
                    or not isinstance(args, list) or any(not isinstance(arg, str) for arg in args)
                    or isinstance(command_timeout, bool) or not isinstance(command_timeout, int)
                    or command_timeout < 1):
                raise ValueError("invalid configured command specification")
            if command_id in results:
                raise ValueError(f"duplicate configured command id: {command_id}")
            for_each = command.get("for_each")
            if for_each is None:
                results[command_id] = execute(executable, args, command_timeout)
                continue
            root_name = for_each.get("root")
            root = Path(settings.get("sys_root", "/sys") if root_name == "sys" else settings.get("proc_root", "/proc"))
            pattern = for_each["pattern"]
            resolved_root = root.resolve()
            instances: dict[str, dict[str, Any]] = {}
            for path in sorted(root.glob(pattern), key=lambda item: str(item)):
                try:
                    resolved = path.resolve(strict=False)
                    if resolved != resolved_root and resolved_root not in resolved.parents:
                        continue
                except OSError:
                    continue
                instance = path.name if for_each.get("instance_from", "parent_name") == "name" else path.parent.name
                if not instance or instance in instances:
                    continue
                expanded_args = [arg.replace("{instance}", instance) for arg in args]
                instances[instance] = execute(executable, expanded_args, command_timeout)
            expanded_result = {
                "available": shutil.which(executable) is not None,
                "per_instance": instances,
                "returncode": 0 if instances and all(item.get("returncode") == 0 for item in instances.values()) else None,
                "timed_out": any(item.get("timed_out") for item in instances.values()),
            }
            if settings.get("_diagnostics_enabled") is True:
                expanded_result["duration_ms"] = round(
                    sum(item.get("duration_ms", 0.0) for item in instances.values()), 3
                )
            results[command_id] = expanded_result
        prepared["_command_results"] = results
        return prepared

    def _run_process(
        self, job: SourceJobSpec, settings: dict[str, Any],
        on_start: Callable[[float], None] | None = None,
    ) -> dict[str, Metric]:
        started = time.monotonic()
        if on_start is not None:
            on_start(started)
        settings = self._prepare_settings(settings, job.timeout_ms)
        remaining_ms = job.timeout_ms - int((time.monotonic() - started) * 1000)
        if remaining_ms <= 0:
            raise TimeoutError(f"source job exceeded {job.timeout_ms} ms while executing configured commands")
        payload = json.dumps({
            "device": job.device,
            "source": job.source,
            "tier": job.tier,
            "reader": job.reader,
            "locator": job.locator,
            "settings": settings,
            "fields": job.fields,
        }, allow_nan=False)
        if not self.command_slots.acquire(timeout=remaining_ms / 1000.0):
            raise TimeoutError(f"source job exceeded {job.timeout_ms} ms waiting for a subprocess slot")
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "core.process_worker"], cwd=self.root,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True,
            )
            try:
                stdout, stderr = process.communicate(payload, timeout=remaining_ms / 1000.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
                raise TimeoutError(f"subprocess exceeded {job.timeout_ms} ms")
        finally:
            self.command_slots.release()
        if process.returncode != 0:
            raise RuntimeError((stderr or stdout or f"exit status {process.returncode}").strip()[-4000:])
        decoded = json.loads(stdout)
        return {
            name: Metric(item["value"], item.get("unit", ""), item.get("source", ""), item.get("duration_ms"))
            for name, item in decoded.items()
        }

    def shutdown(self) -> None:
        self.threads.shutdown(wait=True, cancel_futures=True)
        self.processes.shutdown(wait=True, cancel_futures=True)
