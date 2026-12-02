"""Tests for pcaid.permissions: the gate in front of every change."""

import unittest

from pcaid.permissions import (BLOCKED, READ, WRITE, ChangePreview,
                               PermissionManager)


class PermissionTests(unittest.TestCase):
    def test_read_tools_are_always_allowed(self):
        manager = PermissionManager(confirmer=lambda text: False)
        self.assertTrue(manager.decide("check_disk_space", READ).allowed)

    def test_changes_are_refused_when_disabled(self):
        manager = PermissionManager(confirmer=lambda text: True, allow_changes=False)
        decision = manager.decide("clear_temp_files", WRITE, ChangePreview("delete temp"))
        self.assertFalse(decision.allowed)
        self.assertIn("--no-changes", decision.reason)

    def test_blocked_is_refused_even_with_a_yes(self):
        manager = PermissionManager(confirmer=lambda text: True)
        decision = manager.decide("format_disk", BLOCKED, ChangePreview("format"))
        self.assertFalse(decision.allowed)
        self.assertIn("blocked", decision.reason)

    def test_write_needs_a_confirmer(self):
        manager = PermissionManager(confirmer=None)
        self.assertFalse(manager.decide("clear_temp_files", WRITE, ChangePreview("x")).allowed)

    def test_user_yes_allows(self):
        seen = []
        manager = PermissionManager(confirmer=lambda text: seen.append(text) or True)
        decision = manager.decide("clear_temp_files", WRITE,
                                  ChangePreview("delete temp", undo="cannot undo"))
        self.assertTrue(decision.allowed)
        self.assertIn("delete temp", seen[0])
        self.assertIn("cannot undo", seen[0])

    def test_eof_or_interrupt_means_no(self):
        def broken(text):
            raise KeyboardInterrupt
        manager = PermissionManager(confirmer=broken)
        self.assertFalse(manager.decide("clear_temp_files", WRITE, ChangePreview("x")).allowed)

    def test_preview_includes_warning_and_tool_name(self):
        manager = PermissionManager(confirmer=lambda text: True)
        text = manager.format_preview("restart_print_spooler", ChangePreview(
            action="restart the service", warning="print jobs may be cancelled",
            undo="it restarts with defaults"))
        self.assertIn("restart the service", text)
        self.assertIn("Warning: print jobs may be cancelled", text)
        self.assertIn("Undo: it restarts with defaults", text)
        self.assertIn("restart_print_spooler", text)


if __name__ == "__main__":
    unittest.main()
