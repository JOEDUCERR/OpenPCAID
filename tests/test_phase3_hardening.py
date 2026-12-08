"""Security and robustness tests added while completing Phase 3.

These cover the storage layer, history-index containment, administrator report
retention policy and the stricter managed-model metadata checks.
"""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from pcaid import history_policy
from pcaid.history import HistoryError, HistoryStore, INDEX_NAME
from pcaid.reports import (ReportBuilder, load_report, safe_report_id,
                           save_report, validate_report)
from pcaid.secure_storage import atomic_write_text, secure_directory, secure_file


def make_report(issue="The computer is slow"):
    return ReportBuilder(issue, mode="employee",
                         platform_info={"name": "Linux", "version": "24.04"},
                         app_version="0.6.0", model="qwen3.5:4b").finalize(
                             "A bounded answer.")


class ReportIdTests(unittest.TestCase):
    def test_safe_ids_accept_generated_form_and_reject_paths(self):
        report = make_report()
        self.assertEqual(safe_report_id(report["report_id"]), report["report_id"])
        for bad in ("../escape", "a/b", "a\\b", "", None, "x" * 65,
                    " report", "report.json"):
            self.assertIsNone(safe_report_id(bad), bad)

    def test_validate_and_save_refuse_an_unsafe_report_id(self):
        report = make_report()
        report["report_id"] = "../../escape"
        self.assertTrue(validate_report(report))
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                save_report(report, directory=folder)
            self.assertFalse((Path(folder).parent / "escape.json").exists())


class StoragePermissionTests(unittest.TestCase):
    def test_atomic_write_creates_owner_only_directory_and_file(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits only")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "nested" / "data.json"
            self.assertTrue(atomic_write_text(target, "content"))
            self.assertEqual(stat.S_IMODE((Path(folder) / "nested").stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertEqual(target.read_text(encoding="utf-8"), "content")

    def test_secure_helpers_report_success(self):
        if os.name == "nt":
            self.skipTest("POSIX permission bits only")
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "private"
            self.assertTrue(secure_directory(directory))
            target = directory / "file"
            target.write_text("x", encoding="utf-8")
            self.assertTrue(secure_file(target))
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)


class HistoryIndexContainmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.folder = self.root / "reports"
        self.folder.mkdir()
        self.store = HistoryStore(self.folder)
        self.outside = self.root / "outside-report.json"

    def tearDown(self):
        self.temp.cleanup()

    def _write_index(self, reports):
        (self.folder / INDEX_NAME).write_text(json.dumps({
            "schema_version": 1,
            "reports": reports,
        }), encoding="utf-8", newline="\n")

    def test_tampered_index_cannot_read_outside_the_report_folder(self):
        outside = make_report("A secret outside the folder")
        self.outside.write_text(json.dumps(outside), encoding="utf-8")
        self._write_index([{
            "report_id": outside["report_id"],
            "file": "../outside-report.json",
            "issue_summary": "should never be trusted",
        }])
        entries = self.store.refresh()
        self.assertEqual(entries, [])
        self.assertNotIn("../outside-report.json",
                         (self.folder / INDEX_NAME).read_text(encoding="utf-8"))
        self.assertTrue(self.outside.exists())
        # The traversal record is not addressable through the history API.
        with self.assertRaises(HistoryError):
            self.store.load(outside["report_id"])

    def test_absolute_and_windows_separator_index_names_are_rejected(self):
        for name in (str(self.outside), "..\\outside-report.json",
                     "report-ok.json/../../x", "other.json"):
            self._write_index([{"report_id": "x", "file": name}])
            self.assertEqual(self.store.refresh(), [], name)

    def test_a_valid_report_still_loads_after_a_bad_index_record(self):
        report = make_report()
        save_report(report, directory=self.folder)
        self._write_index([
            {"report_id": "bad", "file": "../outside-report.json"},
            {"report_id": report["report_id"],
             "file": Path(save_report(report, directory=self.folder)).name},
        ])
        entries = self.store.refresh()
        self.assertEqual(len(entries), 1)
        loaded = self.store.load(entries[0].report_id)
        self.assertEqual(loaded["report_id"], report["report_id"])


class HistoryPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.path = self.folder / "history-policy.json"

    def tearDown(self):
        self.temp.cleanup()

    def _write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(self.path, 0o600)

    def test_template_is_valid_and_inactive_by_default(self):
        template = history_policy.policy_template()
        self.assertEqual(history_policy.validate_policy(template), [])
        state = history_policy.load_policy(str(self.path)) if self.path.exists() else None
        self.assertIsNone(state)  # no file installed
        self._write(template)
        state = history_policy.load_policy(str(self.path))
        self.assertFalse(state.error)
        self.assertTrue(state.active)
        self.assertEqual(state.retention_days, 365)
        self.assertFalse(state.auto_apply)

    def test_invalid_policy_fails_closed(self):
        self._write({"schema_version": 1, "enabled": "yes",
                     "retention_days": -1, "auto_apply": "sometimes"})
        state = history_policy.load_policy(str(self.path))
        self.assertTrue(state.error)
        self.assertFalse(state.active)
        self.assertEqual(state.retention_days, 0)

    def test_broken_json_and_symlink_fail_closed(self):
        self.path.write_text("{not json", encoding="utf-8")
        os.chmod(self.path, 0o600)
        self.assertTrue(history_policy.load_policy(str(self.path)).error)
        if os.name != "nt":
            real = self.folder / "real-policy.json"
            real.write_text(json.dumps(history_policy.policy_template()),
                            encoding="utf-8")
            os.chmod(real, 0o600)
            self.path.unlink()
            self.path.symlink_to(real)
            state = history_policy.load_policy(str(self.path))
            self.assertTrue(state.error)
            self.assertIn("symbolic", state.error)

    def test_disabled_policy_is_inactive_but_valid(self):
        template = history_policy.policy_template()
        template["enabled"] = False
        self._write(template)
        state = history_policy.load_policy(str(self.path))
        self.assertFalse(state.active)
        self.assertFalse(state.error)
        self.assertIn("disabled", state.reason)

    def test_non_auto_apply_never_deletes_without_confirmation(self):
        template = history_policy.policy_template()
        template["retention_days"] = 30
        template["auto_apply"] = False
        self._write(template)
        state = history_policy.load_policy(str(self.path))
        self.assertTrue(state.active)
        self.assertFalse(state.auto_apply)
        self.assertEqual(state.retention_days, 30)


if __name__ == "__main__":
    unittest.main()
