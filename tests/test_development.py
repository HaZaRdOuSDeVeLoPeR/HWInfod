import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from typing import Any

from collectors import development
from collectors.readers.development_inventory import read_development_inventory


class DevelopmentAcquisitionTests(unittest.TestCase):
    def test_first_nonempty_line_is_used_as_version(self):
        self.assertEqual(development._first_line("\n  Python 3.13.1  \nmore detail\n"), "Python 3.13.1")
        self.assertIsNone(development._first_line(" \n"))

    def test_scheduler_captured_command_result_is_parsed(self):
        result = development.collect_tool(
            {"id": "python3"},
            {"available": True, "executable": "/usr/bin/python3", "returncode": 0,
             "stdout": "Python 3.13.1\n", "stderr": "", "error": None},
        )
        self.assertEqual(result["version"].value, "Python 3.13.1")
        self.assertTrue(result["available"].value)
        self.assertEqual(result["path"].value, "/usr/bin/python3")

    def test_package_managed_tool_uses_local_pacman_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "local"
            package = database / "visual-studio-code-bin-1.150.0-1"
            package.mkdir(parents=True)
            (package / "desc").write_text(
                "%NAME%\nvisual-studio-code-bin\n\n%VERSION%\n1.150.0-1\n"
            )
            (package / "files").write_text(
                "%FILES%\nusr/bin/code\nopt/visual-studio-code/bin/code\n\n%BACKUP%\n"
            )
            with patch("collectors.readers.development_inventory.shutil.which", return_value="/usr/bin/code"):
                result = read_development_inventory({}, {
                    "tools": [{"id": "vscode", "executable": "code", "version_source": "pacman_local_db"}],
                    "pacman_local_db": str(database),
                }, (
                    {"id": "*.available", "datatype": "boolean", "pointer": {"property": "available"}},
                    {"id": "*.version", "datatype": "text", "pointer": {"property": "version"}},
                    {"id": "*.path", "datatype": "text", "pointer": {"property": "path"}},
                ))
        self.assertTrue(result["vscode.available"].value)
        self.assertEqual(result["vscode.version"].value, "1.150.0-1")
        self.assertEqual(result["vscode.version"].source, "package-manager")
        self.assertEqual(result["vscode.path"].value, "/usr/bin/code")

    def test_missing_tool_is_reported_without_command_result(self):
        result = development.collect_tool({"id": "clang"}, None)
        self.assertFalse(result["available"].value)
        self.assertIsNone(result["version"].value)
        self.assertIsNone(result["path"].value)

    def test_failed_command_preserves_availability_and_error(self):
        result: Any = development.collect_tool(
            {"id": "clang"},
            {"available": True, "executable": "/usr/bin/clang", "returncode": 124,
             "stdout": "", "stderr": "", "error": "command timed out after 1000 ms"},
        )
        self.assertTrue(result["available"].value)
        self.assertIsNone(result["version"].value)
        self.assertIn("timed out", result["error"].value)


if __name__ == "__main__":
    unittest.main()
