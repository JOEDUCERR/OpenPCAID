"""Tests for post-fix verification: mappings, comparisons and statuses."""
import unittest
from unittest import mock

from pcaid import verification
from pcaid.verification import (INCONCLUSIVE, NOT_AVAILABLE, PARTIAL_SUCCESS, SKIPPED,
                                VERIFIED_FAILURE, VERIFIED_SUCCESS, VerificationRecorder,
                                metadata)


class ComparisonTests(unittest.TestCase):
    def test_dns_success_and_failure(self):
        self.assertEqual(verification._compare_dns({"resolved": False},
                                                   {"resolved": True})[0],
                         VERIFIED_SUCCESS)
        self.assertEqual(verification._compare_dns({"resolved": False},
                                                   {"resolved": False})[0],
                         VERIFIED_FAILURE)
        self.assertEqual(verification._compare_dns({"resolved": True},
                                                   {"resolved": True})[0],
                         PARTIAL_SUCCESS)
        self.assertEqual(verification._compare_dns({"resolved": True},
                                                   {"resolved": False})[0],
                         INCONCLUSIVE)

    def test_temp_space_delta(self):
        self.assertEqual(verification._compare_temp(
            {"available": True, "free_bytes": 100},
            {"available": True, "free_bytes": 200})[0], VERIFIED_SUCCESS)
        self.assertEqual(verification._compare_temp(
            {"available": True, "free_bytes": 100},
            {"available": True, "free_bytes": 100})[0], PARTIAL_SUCCESS)
        self.assertEqual(verification._compare_temp(
            {"available": True, "free_bytes": 200},
            {"available": True, "free_bytes": 100})[0], VERIFIED_FAILURE)
        self.assertEqual(verification._compare_temp(
            {"available": False}, {"available": True, "free_bytes": 100})[0],
            NOT_AVAILABLE)

    def test_print_service_states(self):
        self.assertEqual(verification._compare_print(
            {"running": False}, {"running": True, "printer_count": 2})[0],
            VERIFIED_SUCCESS)
        self.assertEqual(verification._compare_print(
            {"running": True}, {"running": False})[0], VERIFIED_FAILURE)
        self.assertEqual(verification._compare_print(
            {"running": True}, {"running": True, "printer_count": 0})[0],
            PARTIAL_SUCCESS)
        self.assertEqual(verification._compare_print(
            {"running": True}, {"running": None})[0], NOT_AVAILABLE)

    def test_metadata_has_no_callables(self):
        data = metadata()
        self.assertIn("flush_dns_cache", data)
        self.assertIn("clear_temp_files", data)
        self.assertIn("restart_print_spooler", data)
        for value in data.values():
            self.assertNotIn("before", value)
            self.assertNotIn("after", value)


class RecorderTests(unittest.TestCase):
    def test_successful_verification_records_before_and_after(self):
        recorder = VerificationRecorder("Linux")
        calls = {"before": 0, "after": 0}

        def before(_family):
            calls["before"] += 1
            return {"resolved": False}

        def after(_family):
            calls["after"] += 1
            return {"resolved": True}

        with mock.patch.dict(verification.VERIFICATION_SPECS["flush_dns_cache"],
                             {"before": before, "after": after}):
            before_data = recorder.before("flush_dns_cache", {}, None)
            result = recorder.after("flush_dns_cache", {}, None, ok=True,
                                    before=before_data)
        self.assertEqual(result["status"], VERIFIED_SUCCESS)
        self.assertEqual(result["before"], {"resolved": False})
        self.assertEqual(result["after"], {"resolved": True})
        self.assertEqual(calls, {"before": 1, "after": 1})

    def test_execution_failure_skips_verification(self):
        recorder = VerificationRecorder("Linux")
        result = recorder.after("clear_temp_files", {}, None, ok=False,
                                before={"status": "ok", "data": {}})
        self.assertEqual(result["status"], SKIPPED)
        self.assertFalse(result["execution_ok"])

    def test_missing_before_measurement_is_not_available(self):
        recorder = VerificationRecorder("Linux")
        result = recorder.after("clear_temp_files", {}, None, ok=True, before=None)
        self.assertEqual(result["status"], NOT_AVAILABLE)

    def test_unknown_verification_key_never_runs_a_probe(self):
        recorder = VerificationRecorder("Linux")
        result = recorder.after("delete_everything", {}, None, ok=True,
                                before={"status": "ok", "data": {}})
        self.assertEqual(result["status"], NOT_AVAILABLE)
        self.assertIn("no verification", result["reason"])

    def test_probe_exception_is_not_available(self):
        recorder = VerificationRecorder("Linux")

        def boom(_family):
            raise RuntimeError("sensor gone")

        with mock.patch.dict(verification.VERIFICATION_SPECS["restart_print_spooler"],
                             {"before": boom, "after": boom}):
            result = recorder.before("restart_print_spooler", {}, None)
        self.assertEqual(result["status"], NOT_AVAILABLE)
        self.assertIn("probe failed", result["reason"])

    def test_no_retry_is_attempted(self):
        recorder = VerificationRecorder("Linux")
        calls = []

        def before(_family):
            calls.append("before")
            return {"resolved": False}

        def after(_family):
            calls.append("after")
            return {"resolved": False}

        with mock.patch.dict(verification.VERIFICATION_SPECS["flush_dns_cache"],
                             {"before": before, "after": after}):
            data = recorder.before("flush_dns_cache", {}, None)
            result = recorder.after("flush_dns_cache", {}, None, ok=True, before=data)
        self.assertEqual(result["status"], VERIFIED_FAILURE)
        self.assertEqual(calls, ["before", "after"])


if __name__ == "__main__":
    unittest.main()
