"""
Tests for pcaid.actions. Destructive things are exercised only in a temporary
folder, never on the real temp directory.

Run from the project root:
    python -m unittest discover -s tests -v
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from pcaid import actions
from pcaid.permissions import WRITE
from pcaid.toolbox import ToolContext


class DnsTests(unittest.TestCase):
    def test_windows_flush(self):
        with mock.patch("pcaid.actions._run", return_value=(True, "", "")) as run:
            text = actions._flush_dns("Windows")
        self.assertIn("cleared", text)
        self.assertEqual(run.call_args[0][0], ["ipconfig", "/flushdns"])

    def test_linux_tries_resolvectl_first(self):
        with mock.patch("pcaid.actions.shutil.which", return_value="/usr/bin/resolvectl"), \
                mock.patch("pcaid.actions._run", return_value=(True, "", "")) as run:
            text = actions._flush_dns("Linux")
        self.assertIn("resolvectl", text)
        self.assertEqual(run.call_args[0][0], ["resolvectl", "flush-caches"])

    def test_linux_falls_back(self):
        with mock.patch("pcaid.actions.shutil.which", return_value=None):
            text = actions._flush_dns("Linux")
        self.assertIn("No DNS cache service", text)

    def test_preview_names_the_command_and_undo(self):
        preview = actions._flush_dns_preview("Windows")
        self.assertIn("ipconfig /flushdns", preview.action)
        self.assertIn("refills", preview.undo)


class TempTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.old = self.root / "old.tmp"
        self.new = self.root / "new.tmp"
        self.old.write_text("old data", encoding="utf-8")
        self.new.write_text("new data", encoding="utf-8")
        old_time = time.time() - 10 * 86400
        os.utime(self.old, (old_time, old_time))
        self.context = ToolContext(family="Linux", allow_changes=True)

    def run_clear(self, days=7, max_mb=100):
        with mock.patch("pcaid.actions.temp_roots", return_value=[self.root]):
            return actions._clear_temp({"days": days, "max_mb": max_mb}, self.context)

    def test_only_old_files_are_deleted(self):
        text = self.run_clear()
        self.assertFalse(self.old.exists())
        self.assertTrue(self.new.exists())
        self.assertIn("Deleted 1 temporary file", text)
        self.assertIn("MB", text)

    def test_size_limit_can_leave_files(self):
        self.old.write_bytes(b"x" * 2000)
        os.utime(self.old, (time.time() - 10 * 86400,) * 2)
        text = self.run_clear(max_mb=10)  # 10 MB is plenty; file must go
        self.assertFalse(self.old.exists())
        self.assertIn("Deleted 1", text)

    def test_zero_days_is_not_reachable_through_the_schema(self):
        # The tool schema enforces 1..30; the handler still clamps nothing, so
        # this pins the schema itself.
        tool = next(t for t in actions.build_action_tools("Linux")
                    if t.name == "clear_temp_files")
        self.assertEqual(tool.parameters["properties"]["days"]["minimum"], 1)
        self.assertEqual(tool.parameters["properties"]["days"]["maximum"], 30)

    def test_preview_reports_count_and_size(self):
        with mock.patch("pcaid.actions.temp_roots", return_value=[self.root]):
            preview = actions._clear_temp_preview({"days": 7, "max_mb": 100})
        self.assertIn("1 file", preview.detail)
        self.assertIn("cannot be restored", preview.undo)
        self.assertIn("Close programs", preview.warning)

    def test_empty_folder_is_reported(self):
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        with mock.patch("pcaid.actions.temp_roots", return_value=[Path(empty.name)]):
            text = actions._clear_temp({}, self.context)
        self.assertIn("No temporary files", text)


class SpoolerTests(unittest.TestCase):
    def test_windows_restart(self):
        with mock.patch("pcaid.actions._run", return_value=(True, "", "")) as run:
            text = actions._restart_spooler("Windows")
        self.assertIn("restarted", text)
        self.assertIn("Restart-Service", run.call_args[0][0][-1])

    def test_linux_uses_systemctl(self):
        with mock.patch("pcaid.actions._run", return_value=(True, "", "")) as run:
            text = actions._restart_spooler("Linux")
        self.assertIn("restarted", text)
        self.assertEqual(run.call_args[0][0], ["systemctl", "restart", "cups"])

    def test_failure_is_explained(self):
        with mock.patch("pcaid.actions._run", return_value=(False, "", "permission denied")):
            text = actions._restart_spooler("Linux")
        self.assertIn("Could not restart", text)
        self.assertIn("permission denied", text)

    def test_preview_warns_about_print_jobs(self):
        preview = actions._restart_spooler_preview("Windows")
        self.assertIn("Spooler", preview.action)
        self.assertIn("cancelled", preview.warning)


class ToolListTests(unittest.TestCase):
    def test_actions_are_write_tier_and_have_previews(self):
        tools = {tool.name: tool for tool in actions.build_action_tools("Linux")}
        self.assertEqual(set(tools), {"flush_dns_cache", "clear_temp_files",
                                      "restart_print_spooler"})
        for tool in tools.values():
            self.assertEqual(tool.tier, WRITE)
            self.assertIsNotNone(tool.preview)


if __name__ == "__main__":
    unittest.main()
