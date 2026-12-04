"""Tests for the redacted support-bundle export."""
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from pcaid.reports import ReportBuilder, save_report
from pcaid.support_bundle import (BUNDLE_SCHEMA_VERSION, ExportCancelled, ExportError,
                                  _validate_destination, build_preview,
                                  export_support_bundle, inspect_bundle)
from pcaid.toolbox import Tool, ToolResult


def make_report(secret_issue="disk full"):
    builder = ReportBuilder(secret_issue, mode="employee",
                            platform_info={"name": "Linux", "version": "24.04",
                                           "family": "Linux", "arch": "x86_64",
                                           "environment": {"host": "private-host"}})
    evidence = {
        "tool": "check_disk_space", "status": "success", "platform": "Linux",
        "collected_at": "2026-12-04T10:30:00Z", "duration_ms": 10,
        "data": {"summary": "disk", "filesystems": [
            {"mount": "/", "use_percent": 96.0, "available_bytes": 100}]},
        "warnings": [], "errors": [], "complete": True,
    }
    result = ToolResult(name="check_disk_space", ok=True, content=json.dumps(evidence),
                        display="disk", evidence=evidence)
    builder.add_result(result, Tool(name="check_disk_space", description="d",
                                    parameters={}, handler=lambda a, c: "",
                                    category="storage"))
    action = ToolResult(name="clear_temp_files", ok=True, content="deleted 2 files",
                        display="clear", tier="approval_required", arguments={"days": 7},
                        verification={"status": "VERIFIED_SUCCESS", "reason": "space up",
                                      "before": {"free_bytes": 10},
                                      "after": {"free_bytes": 20}})
    builder.add_result(action, Tool(name="clear_temp_files", description="d",
                                    parameters={}, handler=lambda a, c: "",
                                    category="storage"))
    return builder.finalize("")


class PreviewTests(unittest.TestCase):
    def test_preview_is_generated_from_actual_files(self):
        report = make_report()
        text, files, manifest = build_preview(report, "employee")
        self.assertIn("SUPPORT BUNDLE PREVIEW", text)
        self.assertIn("raw system logs: NOT INCLUDED", text)
        self.assertEqual(manifest["bundle_schema_version"], BUNDLE_SCHEMA_VERSION)
        self.assertEqual(manifest["export_mode"], "employee")
        self.assertIn("report.json", files)
        self.assertIn("manifest.json", text)
        self.assertTrue(all(item["sha256"] for item in manifest["files"]))

    def test_invalid_report_is_refused(self):
        report = make_report()
        report["final_outcome"] = "MADE_UP"
        with self.assertRaises(ExportError):
            build_preview(report, "employee")

    def test_employee_profile_omits_raw_measurements(self):
        report = make_report()
        _text, files, _manifest = build_preview(report, "employee")
        employee = json.loads(files["report.json"])
        self.assertNotIn("filesystems", employee["checks"][0])
        _text, tech_files, _manifest = build_preview(report, "technician")
        technician = json.loads(tech_files["report.json"])
        self.assertIn("filesystems", technician["checks"][0]["data"])

    def test_secrets_and_paths_are_redacted(self):
        report = make_report("password=hunter2 in /home/alice/report.txt")
        _text, files, _manifest = build_preview(report, "employee")
        joined = b"\n".join(files.values()).decode("utf-8", "replace")
        self.assertNotIn("hunter2", joined)
        self.assertNotIn("alice", joined)
        self.assertIn("[secret]", joined)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = str(Path(self.tmp.name) / "bundle.zip")

    def test_export_requires_consent(self):
        report = make_report()
        with self.assertRaises(ExportCancelled):
            export_support_bundle(report, self.dest, consent=False)
        self.assertFalse(os.path.exists(self.dest))

    def test_valid_bundle_has_manifest_and_matching_hashes(self):
        report = make_report()
        path = export_support_bundle(report, self.dest, mode="employee", consent=True)
        self.assertTrue(os.path.exists(path))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        manifest = inspect_bundle(path)
        self.assertEqual(manifest["report_id"], report["report_id"])
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            self.assertEqual(set(names), {
                "manifest.json", "report.json", "report.txt", "system-profile.json",
                "diagnostic-checks.json", "action-history.json",
                "verification-results.json", "application-info.json", "README.txt"})
            for entry in manifest["files"]:
                data = archive.read(entry["name"])
                self.assertEqual(len(data), entry["size"])
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
            for name in names:
                self.assertFalse(name.startswith("/"))
                self.assertNotIn("..", Path(name).parts)

    def test_existing_destination_needs_overwrite(self):
        report = make_report()
        Path(self.dest).write_bytes(b"old")
        with self.assertRaises(ExportError):
            export_support_bundle(report, self.dest, consent=True)
        self.assertEqual(Path(self.dest).read_bytes(), b"old")
        export_support_bundle(report, self.dest, consent=True, overwrite=True)
        self.assertNotEqual(Path(self.dest).read_bytes(), b"old")

    def test_system_directories_are_refused(self):
        if os.name == "nt":
            self.skipTest("POSIX path rule")
        with self.assertRaises(ExportError):
            _validate_destination("/etc/pcaid-bundle.zip", overwrite=False)

    def test_failed_archive_leaves_no_output(self):
        report = make_report()
        with mock.patch("pcaid.support_bundle.zipfile.ZipFile",
                        side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                export_support_bundle(report, self.dest, consent=True)
        self.assertFalse(os.path.exists(self.dest))

    def test_technician_export_keeps_more_detail_but_still_redacts(self):
        report = make_report("api_key=sk-123 on /home/bob/notes.txt")
        path = export_support_bundle(report, self.dest, mode="technician", consent=True)
        with zipfile.ZipFile(path) as archive:
            text = archive.read("report.json").decode("utf-8")
        self.assertIn("filesystems", text)
        self.assertNotIn("sk-123", text)
        self.assertNotIn("bob", text)


if __name__ == "__main__":
    unittest.main()
