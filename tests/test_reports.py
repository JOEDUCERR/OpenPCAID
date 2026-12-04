"""Tests for the structured diagnostic report and its renderings."""
import json
import os
import tempfile
import unittest

from pcaid.reports import (REPORT_SCHEMA_VERSION, ReportBuilder, load_report,
                           render_employee, render_technician, save_report,
                           validate_report)
from pcaid.toolbox import Tool, ToolResult


def tool(name, category="storage"):
    return Tool(name=name, description="desc", parameters={}, handler=lambda a, c: "",
                category=category)


def check_result(name, data, *, status="success", category="storage", ok=True,
                 warnings=None, errors=None):
    evidence = {
        "tool": name, "status": status, "platform": "Linux",
        "collected_at": "2026-12-04T10:30:00Z", "duration_ms": 20,
        "data": data, "warnings": warnings or [], "errors": errors or [],
        "complete": status == "success",
    }
    return ToolResult(name=name, ok=ok, content=json.dumps(evidence), display=name,
                      evidence=evidence), tool(name, category)


def action_result(name, *, ok=True, declined=False, verification=None, category="network"):
    return (ToolResult(name=name, ok=ok, content="done", display=name,
                       tier="approval_required", declined=declined,
                       verification=verification,
                       arguments={}), tool(name, category))


class BuilderTests(unittest.TestCase):
    def test_minimal_report_is_valid_and_incomplete(self):
        builder = ReportBuilder("my PC is slow", mode="employee",
                                platform_info={"name": "Linux", "version": "24.04"},
                                app_version="0.5.0", model="qwen3.5:4b")
        report = builder.finalize("")
        self.assertEqual(report["schema_version"], REPORT_SCHEMA_VERSION)
        self.assertEqual(report["final_outcome"], "DIAGNOSIS_INCOMPLETE")
        self.assertEqual(validate_report(report), [])
        self.assertEqual(report["problem"]["category"], "performance")

    def test_high_disk_use_becomes_a_finding_with_real_evidence(self):
        builder = ReportBuilder("disk full", mode="employee")
        result, meta = check_result("check_disk_space", {
            "filesystems": [{"mount": "/", "use_percent": 96.0,
                             "available_bytes": 100 * 1024 ** 2}],
            "summary": "one filesystem",
        })
        check = builder.add_result(result, meta)
        report = builder.finalize("")
        self.assertEqual(len(report["findings"]), 1)
        finding = report["findings"][0]
        self.assertEqual(finding["severity"], "CRITICAL")
        self.assertEqual(finding["evidence_refs"], [check["id"]])
        self.assertEqual(validate_report(report), [])
        self.assertEqual(report["final_outcome"], "ISSUE_IDENTIFIED")
        self.assertTrue(any("Free disk space" in item["description"]
                            for item in report["recommendations"]))

    def test_missing_measurement_is_not_treated_as_zero(self):
        builder = ReportBuilder("slow", mode="employee")
        result, meta = check_result("check_cpu_performance", {
            "overall_percent": None, "measurement_kind": "unavailable",
            "saturation": "unknown", "top_processes": [],
        }, status="unavailable", category="performance", ok=False)
        builder.add_result(result, meta)
        report = builder.finalize("")
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["final_outcome"], "INSUFFICIENT_EVIDENCE")
        self.assertIn("A check did not complete", " ".join(
            report["assessment"]["missing_information"]))

    def test_invalid_model_json_keeps_deterministic_evidence(self):
        builder = ReportBuilder("disk full", mode="employee")
        result, meta = check_result("check_disk_space", {
            "filesystems": [{"mount": "/", "use_percent": 96.0,
                             "available_bytes": 10}], "summary": "disk"})
        builder.add_result(result, meta)
        bad = ('```json\n{"assessment": {"summary": "x"}, '
               '"findings": [{"title": "invented", "severity": "HIGH", '
               '"evidence_refs": ["C99"]}]}\n```')
        report = builder.finalize(bad)
        self.assertEqual(report["assessment"]["interpretation_status"], "rejected")
        self.assertEqual(len(report["findings"]), 1)
        self.assertEqual(report["findings"][0]["source"], "application")
        self.assertEqual(validate_report(report), [])

    def test_valid_model_assessment_is_accepted_but_marked(self):
        builder = ReportBuilder("slow", mode="technician")
        result, meta = check_result("check_cpu_performance", {
            "overall_percent": 95.0, "saturation": "high", "top_processes": []},
            category="performance")
        check = builder.add_result(result, meta)
        good = ('```json\n{"assessment": {"summary": "CPU is saturated", '
                '"confidence": "HIGH", "likely_causes": ["busy process"]}, '
                '"findings": [{"title": "CPU saturation", "severity": "HIGH", '
                f'"description": "95%", "evidence_refs": ["{check["id"]}"]}}]}}\n```')
        report = builder.finalize(good)
        self.assertEqual(report["assessment"]["source"], "model+application")
        self.assertEqual(report["assessment"]["confidence"], "HIGH")
        self.assertEqual(validate_report(report), [])

    def test_verified_action_marks_matching_findings_resolved(self):
        builder = ReportBuilder("disk full", mode="employee")
        result, meta = check_result("check_disk_space", {
            "filesystems": [{"mount": "/", "use_percent": 96.0,
                             "available_bytes": 10}], "summary": "disk"})
        builder.add_result(result, meta)
        action, action_meta = action_result(
            "clear_temp_files", verification={"status": "VERIFIED_SUCCESS",
                                              "reason": "free space increased"})
        builder.add_result(action, action_meta)
        report = builder.finalize("")
        self.assertEqual(report["findings"][0]["status"], "RESOLVED")
        self.assertEqual(report["final_outcome"], "ISSUE_RESOLVED")
        self.assertEqual(report["actions"][0]["execution"], "success")

    def test_failed_verification_is_not_success(self):
        builder = ReportBuilder("printer stuck", mode="technician")
        result, meta = check_result("check_printer_status", {
            "service": {"running": False}, "printers": []}, category="printer")
        builder.add_result(result, meta)
        action, action_meta = action_result(
            "restart_print_spooler", verification={"status": "VERIFIED_FAILURE",
                                                   "reason": "service still stopped"},
            category="printer")
        builder.add_result(action, action_meta)
        report = builder.finalize("")
        self.assertEqual(report["final_outcome"], "ISSUE_NOT_RESOLVED")
        self.assertNotEqual(report["actions"][0]["execution"],
                            report["actions"][0]["verification"]["status"])

    def test_declined_action_is_not_executed(self):
        builder = ReportBuilder("web", mode="employee")
        action, meta = action_result("flush_dns_cache", declined=True,
                                     verification={"status": "SKIPPED"})
        builder.add_result(action, meta)
        report = builder.finalize("")
        self.assertEqual(report["actions"][0]["approval"], "declined")
        self.assertEqual(report["actions"][0]["execution"], "not_executed")

    def test_verified_action_without_checks_is_not_called_incomplete(self):
        builder = ReportBuilder("disk full", mode="employee")
        action, meta = action_result(
            "clear_temp_files", verification={"status": "VERIFIED_SUCCESS",
                                              "reason": "free space increased"})
        builder.add_result(action, meta)
        report = builder.finalize("")
        self.assertEqual(report["final_outcome"], "ISSUE_PARTIALLY_RESOLVED")
        self.assertIn("no diagnostic check", report["final_outcome_reason"])
        self.assertIn("No diagnostic checks were completed",
                      report["assessment"]["summary"])
        self.assertEqual(validate_report(report), [])


class ValidationTests(unittest.TestCase):
    def make_report(self):
        builder = ReportBuilder("disk full", mode="employee")
        result, meta = check_result("check_disk_space", {
            "filesystems": [{"mount": "/", "use_percent": 96.0,
                             "available_bytes": 10}], "summary": "disk"})
        builder.add_result(result, meta)
        return builder.finalize("")

    def test_unknown_evidence_reference_is_rejected(self):
        report = self.make_report()
        report["findings"][0]["evidence_refs"] = ["C99"]
        self.assertTrue(any("unknown evidence" in error
                            for error in validate_report(report)))

    def test_invalid_severity_and_confidence_are_rejected(self):
        report = self.make_report()
        report["findings"][0]["severity"] = "SEVERE"
        report["assessment"]["confidence"] = "99%"
        errors = validate_report(report)
        self.assertTrue(any("severity" in error for error in errors))
        self.assertTrue(any("confidence" in error for error in errors))

    def test_save_and_load_uses_owner_only_permissions(self):
        report = self.make_report()
        with tempfile.TemporaryDirectory() as folder:
            path = save_report(report, folder)
            self.assertTrue(os.path.exists(path))
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            loaded = load_report(path)
            self.assertEqual(loaded["report_id"], report["report_id"])

    def test_renderers_use_the_same_report(self):
        report = self.make_report()
        employee = render_employee(report)
        technician = render_technician(report)
        self.assertIn("PCAID DIAGNOSTIC REPORT", employee)
        self.assertIn("WHAT I FOUND", employee)
        self.assertIn("PCAID TECHNICIAN DIAGNOSTIC REPORT", technician)
        self.assertIn("CHECKS", technician)
        self.assertIn("Low disk space", employee)
        self.assertIn("Low disk space", technician)
        self.assertIn(report["final_outcome"], technician)


if __name__ == "__main__":
    unittest.main()
