"""Tests for environment bootstrapping and virtual environment management."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from openstick.bootstrap import (
    EDL_COMMIT,
    EDL_REPO_URL,
    is_in_venv,
    check_missing_modules,
    get_venv_executables,
    ensure_environment,
    ensure_edl_tool,
)


class TestBootstrap(unittest.TestCase):
    def test_is_in_venv_returns_bool(self):
        result = is_in_venv()
        self.assertIsInstance(result, bool)

    def test_check_missing_modules_known(self):
        # sys and os are built-in and always available
        missing = check_missing_modules(["sys", "os"])
        self.assertEqual(len(missing), 0)

        # Non-existent module must be detected
        missing = check_missing_modules(["non_existent_module_xyz_123"])
        self.assertIn("non_existent_module_xyz_123", missing)

    def test_get_venv_executables(self):
        dummy_dir = Path("/tmp/fake_venv")
        py_bin, pip_bin = get_venv_executables(dummy_dir)
        if sys.platform == "win32":
            self.assertEqual(py_bin.name, "python.exe")
            self.assertEqual(pip_bin.name, "pip.exe")
        else:
            self.assertEqual(py_bin.name, "python")
            self.assertEqual(pip_bin.name, "pip")

    def test_ensure_environment_dry_run(self):
        self.assertTrue(ensure_environment(dry_run=True))

    @patch("openstick.edl.find_edl_runner", return_value=None)
    @patch("openstick.bootstrap.shutil.which", return_value="/usr/bin/git")
    @patch("openstick.bootstrap.subprocess.run")
    def test_ensure_edl_tool_pins_commit_via_git(self, mock_run, _mock_which, _mock_find):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pip_bin = root / "venv" / "bin" / "pip"
            # Not creating edl.py so ensure_edl_tool returns False after git steps
            ensure_edl_tool(root, pip_bin)

            edl_dir = str(root / "edl")
            calls = [c.args[0] for c in mock_run.call_args_list]
            self.assertEqual(calls[0], ["git", "init", edl_dir])
            self.assertEqual(calls[1], ["git", "-C", edl_dir, "fetch", "--depth", "1", EDL_REPO_URL, EDL_COMMIT])
            self.assertEqual(calls[2], ["git", "-C", edl_dir, "checkout", "FETCH_HEAD"])
            self.assertEqual(
                calls[3],
                ["git", "-C", edl_dir, "submodule", "update", "--init", "--recursive", "--depth", "1"],
            )

    @patch("openstick.edl.find_edl_runner", return_value=None)
    @patch("openstick.bootstrap.shutil.which", return_value=None)
    @patch("openstick.bootstrap.download_and_extract_zip", return_value=False)
    def test_ensure_edl_tool_pins_commit_in_zip_url(self, mock_dl, _mock_which, _mock_find):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pip_bin = root / "venv" / "bin" / "pip"
            self.assertFalse(ensure_edl_tool(root, pip_bin))
            mock_dl.assert_called_once_with(
                f"https://github.com/bkerler/edl/archive/{EDL_COMMIT}.zip",
                root / "edl",
            )

    @patch("openstick.edl.find_edl_runner", return_value=None)
    @patch("openstick.bootstrap.shutil.which", return_value="/usr/bin/git")
    @patch("openstick.bootstrap.download_and_extract_zip", return_value=False)
    @patch("openstick.bootstrap.subprocess.run", side_effect=subprocess.CalledProcessError(1, "git"))
    def test_ensure_edl_tool_cleans_up_and_falls_back_on_git_error(self, _mock_run, mock_dl, _mock_which, _mock_find):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pip_bin = root / "venv" / "bin" / "pip"
            self.assertFalse(ensure_edl_tool(root, pip_bin))
            self.assertFalse((root / "edl").exists())
            mock_dl.assert_called_once()


if __name__ == "__main__":
    unittest.main()
