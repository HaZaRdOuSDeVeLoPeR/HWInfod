from __future__ import annotations

import tempfile
import ast
import unittest
from pathlib import Path
from unittest.mock import patch
import unittest.mock as Patch

from core.executor import ExecutionManager
import collectors.readers  # noqa: F401 - register built-in source readers


ROOT = Path(__file__).resolve().parents[1]


class SchedulerCommandExecutionTests(unittest.TestCase):
    @patch("core.executor.subprocess.Popen")
    @patch("core.executor.shutil.which", return_value="/usr/bin/example")
    def test_command_is_executed_by_executor_and_captured_for_reader(self, _which, run):
        process = Patch.Mock()
        process.communicate.return_value = ("example 1.2\n", "")
        process.returncode = 0
        run.return_value = process
        settings = {"commands": [{"id": "example", "executable": "example", "args": ["--version"], "timeout_ms": 500}]}
        manager = ExecutionManager(ROOT, max_workers=1, max_subprocesses=1)
        try:
            prepared = manager._prepare_settings(settings, 1000)
        finally:
            manager.shutdown()
        self.assertEqual(prepared["_command_results"]["example"]["stdout"], "example 1.2\n")
        self.assertGreaterEqual(prepared["_command_results"]["example"]["duration_ms"], 0.0)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/example", "--version"])
        self.assertTrue(run.call_args.kwargs["start_new_session"])
        self.assertNotIn("_command_results", settings)

    @patch("core.executor.subprocess.Popen")
    @patch("core.executor.shutil.which", return_value="/usr/bin/example")
    def test_command_execution_never_uses_a_shell(self, _which, run):
        process = Patch.Mock()
        process.communicate.return_value = ("ok", "")
        process.returncode = 0
        run.return_value = process
        manager = ExecutionManager(ROOT, max_workers=1, max_subprocesses=1)
        try:
            manager._prepare_settings({"commands": [{
                "id": "probe", "executable": "example", "args": ["; touch /tmp/should-not-exist"]
            }]}, 1000)
        finally:
            manager.shutdown()
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertEqual(run.call_args.args[0], ["/usr/bin/example", "; touch /tmp/should-not-exist"])

    @patch("core.executor.collect_source")
    @patch("core.executor.subprocess.Popen")
    @patch("core.executor.shutil.which", return_value="/usr/bin/example")
    def test_thread_job_receives_command_results_before_reader_runs(self, _which, run, collect):
        process = Patch.Mock()
        process.communicate.return_value = ("captured", "")
        process.returncode = 0
        run.return_value = process
        collect.return_value = {}
        from core.models import SourceJobSpec
        job = SourceJobSpec(
            device="test", source="inventory", tier="static", reader="test_reader",
            interval_ms=60000, timeout_ms=1000, execution="thread", priority=1,
            locator={}, settings={}, fields=(),
        )
        manager = ExecutionManager(ROOT, max_workers=1, max_subprocesses=1)
        try:
            manager.submit(job, {"commands": [{"id": "probe", "executable": "example"}]}).result(timeout=2)
        finally:
            manager.shutdown()
        captured_settings = collect.call_args.args[1]
        self.assertEqual(captured_settings["_command_results"]["probe"]["stdout"], "captured")


    @patch("core.executor.subprocess.Popen")
    @patch("core.executor.shutil.which", return_value="/usr/bin/iw")
    def test_configured_command_expands_over_sysfs_interfaces(self, _which, run):
        process = Patch.Mock()
        process.communicate.return_value = ("Not connected.\n", "")
        process.returncode = 0
        run.return_value = process
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            for name in ("wlan0", "wlan1"):
                (sys_root / "class/net" / name / "wireless").mkdir(parents=True)
            settings = {"sys_root": str(sys_root), "commands": [{
                "id": "iw_link", "executable": "iw",
                "args": ["dev", "{instance}", "link"],
                "for_each": {"root": "sys", "pattern": "class/net/*/wireless", "instance_from": "parent_name"},
            }]}
            manager = ExecutionManager(ROOT, max_workers=1, max_subprocesses=1)
            try:
                prepared = manager._prepare_settings(settings, 1000)
            finally:
                manager.shutdown()
        per_instance = prepared["_command_results"]["iw_link"]["per_instance"]
        self.assertEqual(set(per_instance), {"wlan0", "wlan1"})
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0], ["/usr/bin/iw", "dev", "wlan0", "link"])

    def test_command_duration_reaches_development_metric_in_thread_and_process_modes(self):
        from core.models import SourceJobSpec

        fields = ({"id": "*.version", "datatype": "text", "pointer": {"property": "version"}},)
        for execution in ("thread", "process"):
            job = SourceJobSpec(
                device="development", source="inventory", tier="static",
                reader="development_inventory", interval_ms=60000, timeout_ms=3000,
                execution=execution, priority=1, locator={}, settings={}, fields=fields,
            )
            settings = {
                "_diagnostics_enabled": True,
                "tools": [{"id": "tool", "command_id": "version_probe"}],
                "command_dependencies": [{
                    "match": {"property": "version"},
                    "command_ref": {
                        "collection": "tools", "match": {"id": "{instance}"},
                        "command_field": "command_id",
                    },
                }],
                "commands": [{
                    "id": "version_probe", "executable": "/bin/sh",
                    "args": ["-c", "sleep 0.04; printf 'example 1.0\\n'"],
                    "timeout_ms": 1000,
                }],
            }
            manager = ExecutionManager(ROOT, max_workers=1, max_subprocesses=1)
            try:
                result = manager.submit(job, settings).result(timeout=5)
            finally:
                manager.shutdown()
            metric = result["development.tool.version"]
            self.assertEqual(metric.value, "example 1.0")
            self.assertGreaterEqual(metric.duration_ms, 35.0, execution)

    def test_collectors_do_not_launch_processes_directly(self):
        forbidden = {"run", "Popen", "call", "check_call", "check_output"}
        for path in (ROOT / "collectors").rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                if node.func.attr in forbidden and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
                    self.fail(f"{path.relative_to(ROOT)} launches a subprocess at line {node.lineno}")
                if node.func.attr == "system" and isinstance(node.func.value, ast.Name) and node.func.value.id == "os":
                    self.fail(f"{path.relative_to(ROOT)} launches a shell at line {node.lineno}")
                if node.func.attr == "find_library" and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "util":
                    self.fail(f"{path.relative_to(ROOT)} uses ctypes.util.find_library at line {node.lineno}; it may spawn helper processes")


if __name__ == "__main__":
    unittest.main()
