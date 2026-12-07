"""Tests for the Phase 3 report history index and safe report handling."""
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pcaid.history import (INDEX_NAME, HistoryError, HistoryStore,
                           INDEX_SCHEMA_VERSION)
from pcaid.reports import ReportBuilder, save_report


def make_report(issue="The computer is slow", created_at=None):
    builder = ReportBuilder(issue, mode="employee",
                            platform_info={"name": "Linux", "version": "24.04",
                                           "family": "Linux", "arch": "x86_64"},
                            app_version="0.6.0", model="qwen3.5:4b")
    report = builder.finalize("A bounded answer.")
    if created_at:
        report["created_at"] = created_at
    return report


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.store = HistoryStore(self.folder)

    def tearDown(self):
        self.temp.cleanup()

    def test_refresh_indexes_saved_reports_and_writes_index(self):
        report = make_report()
        save_report(report, directory=self.folder)
        entries = self.store.refresh()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].report_id, report["report_id"])
        self.assertTrue(entries[0].valid)
        self.assertEqual(entries[0].category, report["problem"]["category"])
        index = json.loads((self.folder / INDEX_NAME).read_text(encoding="utf-8"))
        self.assertEqual(index["schema_version"], INDEX_SCHEMA_VERSION)
        self.assertEqual(len(index["reports"]), 1)
        # The index holds metadata, not a duplicate diagnostic report.
        self.assertNotIn("checks", index["reports"][0])
        self.assertNotIn("findings", index["reports"][0])

    def test_index_is_rebuilt_when_missing_or_corrupt(self):
        save_report(make_report(), directory=self.folder)
        self.store.refresh()
        (self.folder / INDEX_NAME).write_text("{not json", encoding="utf-8")
        entries = self.store.refresh()
        self.assertEqual(len(entries), 1)
        self.assertTrue((self.folder / INDEX_NAME).is_file())
        self.assertTrue(self.store.load(entries[0].report_id))

    def test_corrupt_report_is_preserved_and_reported(self):
        bad = self.folder / "report-bad.json"
        bad.write_text("{not a report", encoding="utf-8")
        entries = self.store.refresh()
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0].valid)
        self.assertIn("unreadable", entries[0].error.lower())
        self.assertTrue(bad.exists())
        with self.assertRaises(HistoryError):
            self.store.load(entries[0].report_id)
        # An explicit delete is still allowed and removes only that file.
        self.assertEqual(self.store.delete([entries[0].report_id]), 1)
        self.assertFalse(bad.exists())

    def test_future_schema_is_preserved_with_a_warning(self):
        report = make_report()
        report["schema_version"] = "9.9"
        path = self.folder / "report-future.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        entries = self.store.refresh()
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0].valid)
        self.assertIn("unsupported", entries[0].error.lower())
        self.assertTrue(path.exists())
        warning = HistoryStore.compatibility_warning(report)
        self.assertIn("9.9", warning)

    def test_search_filters_do_not_run_diagnostics(self):
        old = make_report("Printer does not respond")
        old["created_at"] = "2026-01-01T00:00:00Z"
        save_report(old, directory=self.folder)
        new = make_report("The computer is slow")
        save_report(new, directory=self.folder)
        self.store.refresh()
        self.assertEqual(len(self.store.search(query="printer")), 1)
        self.assertEqual(len(self.store.search(query="slow")), 1)
        self.assertEqual(len(self.store.search(category="performance")), 1)
        self.assertEqual(len(self.store.search(category="printer")), 1)
        self.assertEqual(len(self.store.search(category="general")), 0)
        self.assertEqual(len(self.store.search(date_from="2026-06-01")), 1)
        self.assertEqual(len(self.store.search(date_to="2026-01-01")), 1)
        self.assertEqual(len(self.store.search(mode="technician")), 0)

    def test_retention_requires_confirmation_and_explicit_policy(self):
        old = make_report("Old issue")
        old["created_at"] = (datetime.now(timezone.utc) - timedelta(days=90)) \
            .replace(microsecond=0).isoformat().replace("+00:00", "Z")
        save_report(old, directory=self.folder)
        save_report(make_report("Current issue"), directory=self.folder)
        self.store.refresh()
        self.assertEqual(self.store.apply_retention(0), 0)
        self.assertEqual(len(self.store.retention_candidates(30)), 1)
        with self.assertRaises(HistoryError):
            self.store.apply_retention(30)
        self.assertEqual(len(self.store.refresh()), 2)
        self.assertEqual(self.store.apply_retention(30, confirm=True), 1)
        self.assertEqual(len(self.store.refresh()), 1)

    def test_clear_requires_explicit_confirmation(self):
        save_report(make_report(), directory=self.folder)
        self.store.refresh()
        with self.assertRaises(HistoryError):
            self.store.clear()
        self.assertEqual(len(self.store.refresh()), 1)
        self.assertEqual(self.store.clear(confirm=True), 1)
        self.assertEqual(self.store.refresh(), [])

    def test_delete_refuses_files_outside_the_report_folder(self):
        entry = self.store.refresh()  # empty store
        outsider = self.folder.parent / "outside-report.json"
        outsider.write_text("{}", encoding="utf-8")
        try:
            from pcaid.history import HistoryEntry
            fake = HistoryEntry(report_id="outside", file="outside-report.json",
                                path=str(outsider))
            with self.assertRaises(HistoryError):
                self.store._safe_path(fake)
            self.assertTrue(outsider.exists())
        finally:
            outsider.unlink(missing_ok=True)
        self.assertEqual(entry, [])

    @unittest.skipIf(os.name == "nt", "POSIX permission bits only")
    def test_report_and_index_storage_is_owner_only(self):
        report = make_report()
        path = Path(save_report(report, directory=self.folder))
        self.store.refresh()
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.folder / INDEX_NAME).stat().st_mode), 0o600)

    def test_export_preview_uses_existing_support_bundle_engine(self):
        report = make_report()
        save_report(report, directory=self.folder)
        entries = self.store.refresh()
        preview, files, manifest = self.store.preview_export(entries[0].report_id,
                                                             "employee")
        self.assertIn("SUPPORT BUNDLE PREVIEW", preview)
        self.assertTrue(files)
        self.assertTrue(manifest["redaction"]["applied"])


if __name__ == "__main__":
    unittest.main()
