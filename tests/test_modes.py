"""Tests for employee/technician modes and protected policy authorization."""
import io
import json
import os
import platform
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pcaid import chat, modes
from pcaid.modes import Authorization, EMPLOYEE, TECHNICIAN, policy_template, resolve_mode
from pcaid.prompts import build_system_prompt
from fake_ollama import FakeOllama

PROFILE = {
    "os": {"name": "Test OS", "version": "1", "family": platform.system(),
           "arch": platform.machine()},
    "cpu": {"model": "Test CPU", "physical_cores": 8, "logical_cores": 16},
    "memory": {"total_gb": 15.3, "available_gb": 7.4},
    "gpus": [],
    "disk": {"temp_dir": {"free_gb": 53.0}},
}


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "technician-policy.json"
        self.path.write_text(json.dumps({
            "version": 1, "enabled": True, "allowed_users": ["tech"],
            "allowed_groups": [], "allow_modifications": True,
        }))
        os.chmod(self.path, 0o600)

    def test_employee_is_default_and_always_available(self):
        result = resolve_mode(EMPLOYEE)
        self.assertEqual(result.mode, EMPLOYEE)
        self.assertTrue(result.allow_modifications)
        self.assertFalse(result.technician_authorized)

    def test_missing_policy_keeps_technician_read_only(self):
        with mock.patch("pcaid.modes.policy_paths", return_value=["/nonexistent/policy"]):
            result = resolve_mode(TECHNICIAN)
        self.assertEqual(result.mode, TECHNICIAN)
        self.assertFalse(result.technician_authorized)
        self.assertFalse(result.allow_modifications)
        self.assertTrue(result.read_only_technician)

    def test_valid_policy_authorizes_the_named_user(self):
        with mock.patch("pcaid.modes._posix_secure", return_value=(True, "ok")), \
                mock.patch("pcaid.modes.getpass.getuser", return_value="tech"):
            result = resolve_mode(TECHNICIAN, str(self.path))
        self.assertTrue(result.technician_authorized)
        self.assertTrue(result.allow_modifications)

    def test_policy_can_keep_modifications_disabled(self):
        self.path.write_text(json.dumps({
            "version": 1, "enabled": True, "allowed_users": ["tech"],
            "allowed_groups": [], "allow_modifications": False,
        }))
        with mock.patch("pcaid.modes._posix_secure", return_value=(True, "ok")), \
                mock.patch("pcaid.modes.getpass.getuser", return_value="tech"):
            result = resolve_mode(TECHNICIAN, str(self.path))
        self.assertTrue(result.technician_authorized)
        self.assertFalse(result.allow_modifications)

    def test_other_user_is_not_authorized(self):
        with mock.patch("pcaid.modes._posix_secure", return_value=(True, "ok")), \
                mock.patch("pcaid.modes.getpass.getuser", return_value="employee"):
            result = resolve_mode(TECHNICIAN, str(self.path))
        self.assertFalse(result.technician_authorized)
        self.assertFalse(result.allow_modifications)

    def test_invalid_schema_fails_closed(self):
        for payload in (
            {"version": 99, "enabled": True, "allowed_users": ["tech"]},
            {"version": 1, "enabled": False, "allowed_users": ["tech"]},
            {"version": 1, "enabled": True, "allowed_users": [], "allowed_groups": []},
            {"version": 1, "enabled": True, "allowed_users": "tech"},
        ):
            self.path.write_text(json.dumps(payload))
            with mock.patch("pcaid.modes._posix_secure", return_value=(True, "ok")):
                policy, reason = modes.read_policy(str(self.path))
            self.assertIsNone(policy, payload)
            self.assertTrue(reason)

    def test_not_json_fails_closed(self):
        self.path.write_text("not json")
        with mock.patch("pcaid.modes._posix_secure", return_value=(True, "ok")):
            policy, _reason = modes.read_policy(str(self.path))
        self.assertIsNone(policy)

    def test_posix_permissions_are_checked(self):
        if os.name == "nt":
            self.skipTest("POSIX permission model")
        uid = os.geteuid()
        ok, _reason = modes._posix_secure(self.path, trusted_uid=uid)
        self.assertTrue(ok)
        os.chmod(self.path, 0o666)
        ok, reason = modes._posix_secure(self.path, trusted_uid=uid)
        self.assertFalse(ok)
        self.assertIn("writable", reason)
        os.chmod(self.path, 0o600)
        ok, _reason = modes._posix_secure(self.path, trusted_uid=uid + 1)
        self.assertFalse(ok)

    def test_policy_template_is_valid_json_shape(self):
        template = policy_template()
        self.assertEqual(template["version"], 1)
        self.assertIs(template["enabled"], True)
        self.assertIn("allowed_users", template)


class PromptTests(unittest.TestCase):
    def test_employee_prompt_is_the_default_and_has_mode_note(self):
        prompt = build_system_prompt("PC facts", "Linux", "Linux")
        self.assertIn("MODE: EMPLOYEE", prompt)
        self.assertNotIn("MODE: IT TECHNICIAN", prompt)
        self.assertIn("cannot change this PC", prompt)

    def test_technician_prompt_adds_detail_and_keeps_safety(self):
        prompt = build_system_prompt("PC facts", "Linux", "Linux", mode="technician",
                                     technician_authorized=True)
        self.assertIn("MODE: IT TECHNICIAN", prompt)
        self.assertIn("measured facts from hypotheses", prompt)
        self.assertIn("SAFETY", prompt)
        self.assertIn("user must approve every change", prompt)

    def test_unauthorized_technician_prompt_says_read_only(self):
        prompt = build_system_prompt("PC facts", "Linux", "Linux", mode="technician",
                                     technician_authorized=False)
        self.assertIn("Modifying operations are disabled", prompt)


class ChatModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_chat(self, fake, extra, typed=None):
        output = io.StringIO()
        args = ["slow", "--ollama-url", fake.url,
                "--log-dir", str(Path(self.tmp.name) / "logs"),
                "--state-dir", str(Path(self.tmp.name) / "state")] + extra
        with mock.patch("pcaid.chat.collect_profile", return_value=PROFILE), \
                mock.patch("builtins.input", side_effect=typed or ["/exit"]), \
                redirect_stdout(output):
            code = chat.main(args)
        return code, output.getvalue()

    def test_unauthorized_technician_gets_detailed_read_only_tools(self):
        fake = FakeOllama(script=[{"content": "Detailed answer."}]).start()
        self.addCleanup(fake.stop)
        with mock.patch("pcaid.chat.resolve_mode",
                        return_value=Authorization(mode=TECHNICIAN,
                                                   technician_authorized=False,
                                                   allow_modifications=False,
                                                   reason="no policy")):
            code, text = self.run_chat(fake, ["--mode", "technician", "--allow-changes"])
        self.assertEqual(code, 0)
        self.assertIn("authorization could not be verified", text)
        request = fake.chat_requests()[0]
        names = [tool["function"]["name"] for tool in request["tools"]]
        self.assertIn("check_network_layers", names)
        self.assertNotIn("flush_dns_cache", names)
        self.assertIn("MODE: IT TECHNICIAN", request["messages"][0]["content"])
        self.assertIn("Modifying operations are disabled", request["messages"][0]["content"])

    def test_authorized_technician_can_be_offered_changes_but_not_elevated(self):
        fake = FakeOllama(script=[{"content": "Detailed answer."}]).start()
        self.addCleanup(fake.stop)
        with mock.patch("pcaid.chat.resolve_mode",
                        return_value=Authorization(mode=TECHNICIAN,
                                                   technician_authorized=True,
                                                   allow_modifications=True,
                                                   reason="policy accepted")):
            code, text = self.run_chat(fake, ["--mode", "technician", "--allow-changes"])
        self.assertEqual(code, 0)
        names = [tool["function"]["name"] for tool in fake.chat_requests()[0]["tools"]]
        self.assertIn("flush_dns_cache", names)
        self.assertIn("check_network_layers", names)
        self.assertIn("never run by pcaid", text.lower())

    def test_employee_is_default(self):
        fake = FakeOllama(script=[{"content": "Hello."}]).start()
        self.addCleanup(fake.stop)
        code, text = self.run_chat(fake, [])
        self.assertEqual(code, 0)
        self.assertIn("Mode: Employee", text)
        prompt = fake.chat_requests()[0]["messages"][0]["content"]
        self.assertIn("MODE: EMPLOYEE", prompt)
        self.assertNotIn("check_network_layers",
                         [tool["function"]["name"] for tool in fake.chat_requests()[0]["tools"]])


if __name__ == "__main__":
    unittest.main()
