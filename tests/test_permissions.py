"""Tests for pcaid.permissions: the gate in front of every change."""

import unittest

from pcaid.permissions import (APPROVAL_REQUIRED, BLOCKED, PRIVILEGED, READ,
                               READ_ONLY, WRITE, ChangePreview,
                               PermissionManager, normalize_tier)


class PermissionTests(unittest.TestCase):
    def test_read_tools_are_always_allowed(self):
        manager = PermissionManager(confirmer=lambda text: False)
        self.assertTrue(manager.decide("check_disk_space", READ_ONLY).allowed)
        self.assertTrue(manager.decide("check_disk_space", READ).allowed)

    def test_read_only_is_the_default_policy(self):
        self.assertFalse(PermissionManager().allow_changes)
        decision = PermissionManager(confirmer=lambda text: True).decide(
            "clear_temp_files", APPROVAL_REQUIRED, ChangePreview("delete temp"))
        self.assertFalse(decision.allowed)
        self.assertIn("read-only by default", decision.reason)
        self.assertIn("--allow-changes", decision.reason)

    def test_no_changes_still_wins_through_the_caller(self):
        # chat.py computes allow_changes=False when --no-changes is present,
        # even if --allow-changes is also present.
        manager = PermissionManager(confirmer=lambda text: True, allow_changes=False)
        decision = manager.decide("clear_temp_files", APPROVAL_REQUIRED,
                                  ChangePreview("delete temp"))
        self.assertFalse(decision.allowed)

    def test_blocked_is_refused_even_with_a_yes(self):
        manager = PermissionManager(confirmer=lambda text: True)
        decision = manager.decide("format_disk", BLOCKED, ChangePreview("format"))
        self.assertFalse(decision.allowed)
        self.assertIn("blocked", decision.reason)

    def test_privileged_is_refused_and_never_elevates(self):
        asked = []
        manager = PermissionManager(confirmer=lambda text: asked.append(text) or True,
                                    allow_changes=True)
        decision = manager.decide("restart_print_spooler", PRIVILEGED,
                                  ChangePreview("restart the service"))
        self.assertFalse(decision.allowed)
        self.assertIn("administrator/root", decision.reason)
        self.assertIn("never elevates", decision.reason)
        self.assertEqual(asked, [])

    def test_approval_tool_needs_a_confirmer(self):
        manager = PermissionManager(confirmer=None, allow_changes=True)
        self.assertFalse(manager.decide("clear_temp_files", APPROVAL_REQUIRED,
                                        ChangePreview("x")).allowed)

    def test_user_yes_allows(self):
        seen = []
        manager = PermissionManager(confirmer=lambda text: seen.append(text) or True,
                                    allow_changes=True)
        decision = manager.decide("clear_temp_files", APPROVAL_REQUIRED,
                                  ChangePreview("delete temp", undo="cannot undo"))
        self.assertTrue(decision.allowed)
        self.assertIn("delete temp", seen[0])
        self.assertIn("cannot undo", seen[0])

    def test_eof_or_interrupt_means_no(self):
        def broken(text):
            raise KeyboardInterrupt
        manager = PermissionManager(confirmer=broken, allow_changes=True)
        self.assertFalse(manager.decide("clear_temp_files", APPROVAL_REQUIRED,
                                        ChangePreview("x")).allowed)

    def test_legacy_names_map_to_the_new_classes(self):
        self.assertEqual(normalize_tier(READ), READ_ONLY)
        self.assertEqual(normalize_tier(WRITE), APPROVAL_REQUIRED)
        self.assertEqual(normalize_tier("something else"), BLOCKED)
        self.assertTrue(PermissionManager().decide("x", WRITE).allowed is False)

    def test_preview_includes_scope_warning_and_tool_name(self):
        manager = PermissionManager(confirmer=lambda text: True)
        text = manager.format_preview("restart_print_spooler", ChangePreview(
            action="restart the service", scope="/tmp/pcaid-test",
            warning="print jobs may be cancelled", undo="it restarts with defaults"))
        self.assertIn("restart the service", text)
        self.assertIn("Scope: /tmp/pcaid-test", text)
        self.assertIn("Warning: print jobs may be cancelled", text)
        self.assertIn("Undo: it restarts with defaults", text)
        self.assertIn("restart_print_spooler", text)


if __name__ == "__main__":
    unittest.main()
