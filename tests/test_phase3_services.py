"""Tests for the shared Phase 3 services and user preferences."""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pcaid.modes import Authorization
from pcaid.selector import ModelSettings, ModelSpec
from pcaid.services import (Environment, TroubleshootingEngine,
                            build_session_report, choose_model, report_platform)
from pcaid.toolbox import Tool, ToolResult
from pcaid.user_settings import DEFAULTS, load_settings, save_settings
from tests.fake_ollama import FakeOllama


def spec(tag="qwen3.5:4b", model_id="medium", size=3.4):
    return ModelSpec(id=model_id, name="Qwen 4B", ollama_tag=tag,
                     download_gb=size, weights_gb=size * 0.95)


def environment(models=None):
    profile = {
        "os": {"name": "Linux", "version": "24.04", "family": "Linux",
               "arch": "x86_64"},
        "cpu": {"model": "Test CPU", "logical_cores": 8},
        "memory": {"total_gb": 16.0, "available_gb": 12.0},
        "gpus": [],
        "disk": {"system_drive": {"free_gb": 50.0},
                 "temp_dir": {"free_gb": 40.0}},
    }
    return Environment(profile=profile, summary="Linux 24.04, 16 GB RAM",
                       authorization=Authorization(mode="employee"),
                       models=models if models is not None else [spec()],
                       settings=ModelSettings())


class ServiceTests(unittest.TestCase):
    def test_report_platform_excludes_identity_fields(self):
        platform_info = report_platform(environment().profile)
        self.assertEqual(platform_info["name"], "Linux")
        self.assertEqual(platform_info["environment"]["memory_gb"], 16.0)
        text = json.dumps(platform_info).lower()
        for forbidden in ("hostname", "username", "home", "ip_address"):
            self.assertNotIn(forbidden, text)

    def test_build_session_report_uses_collected_evidence(self):
        evidence = {
            "tool": "check_disk_space", "status": "success", "platform": "Linux",
            "data": {"summary": "disk checked"}, "warnings": [], "errors": [],
            "complete": True,
        }
        result = ToolResult(name="check_disk_space", ok=True,
                            content=json.dumps(evidence), display="disk space",
                            evidence=evidence)
        meta = Tool(name="check_disk_space", description="", parameters={},
                    handler=lambda args, context: "", category="storage")
        session = SimpleNamespace(issue="disk is full", evidence=[
            {"name": "check_disk_space", "tool": meta, "result": result}],
            last_answer="The disk was checked.", report=None)
        report = build_session_report(session, Authorization(mode="employee"),
                                      environment().profile, "qwen3.5:4b")
        self.assertEqual(report["problem"]["description"], "disk is full")
        self.assertEqual(report["mode"], "employee")
        self.assertTrue(report["checks"])
        self.assertEqual(validate_ok(report), [])

    def test_choose_model_rejects_unapproved_requested_tag(self):
        with self.assertRaises(ValueError):
            choose_model(environment(), requested_tag="rogue:latest",
                         allowed_tags={"qwen3.5:4b"})

    def test_choose_model_accepts_an_approved_tag(self):
        tag, chosen, _text, warnings = choose_model(
            environment(), requested_tag="qwen3.5:4b",
            allowed_tags={"qwen3.5:4b"})
        self.assertEqual(tag, "qwen3.5:4b")
        self.assertEqual(chosen.id, "medium")
        self.assertEqual(warnings, [])

    def test_choose_model_falls_back_to_an_approved_installed_model(self):
        tag, chosen, _text, _warnings = choose_model(
            environment(), allowed_tags={"qwen3.5:4b"})
        self.assertEqual(tag, "qwen3.5:4b")
        self.assertEqual(chosen.id, "medium")

    def test_no_approved_model_that_fits_is_an_error(self):
        with self.assertRaises(ValueError):
            choose_model(environment(), allowed_tags={"does-not-exist"})

    def test_shared_engine_runs_a_real_turn_against_the_fake_ollama(self):
        fake = FakeOllama(models=("qwen3.5:4b",),
                          reply_chunks=("The PC is fine.",)).start()
        with tempfile.TemporaryDirectory() as state_dir:
            try:
                engine = TroubleshootingEngine(
                    mode="employee", ollama_url=fake.url,
                    requested_model="qwen3.5:4b",
                    profile=environment().profile, check_network=False,
                    allow_changes=False, state_dir=state_dir)
                state = engine.open("the computer is slow")
                try:
                    events = list(state.session.ask("the computer is slow"))
                    text = "".join(event.text for event in events
                                   if getattr(event, "kind", "") == "content")
                    self.assertIn("fine", text)
                    report = build_session_report(
                        state.session, state.environment.authorization,
                        state.environment.profile, state.tag)
                    self.assertEqual(report["model"]["name"], "qwen3.5:4b")
                    self.assertEqual(validate_ok(report), [])
                finally:
                    engine.close()
            finally:
                fake.stop()

    def test_managed_policy_without_allowed_tags_fails_closed(self):
        import os
        from pcaid.model_catalog import policy_for_public_key
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "policy.json"
            path.write_text(json.dumps(policy_for_public_key(
                "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "test")),
                encoding="utf-8")
            os.chmod(path, 0o600)
            old = os.environ.get("PCAID_MODEL_POLICY")
            os.environ["PCAID_MODEL_POLICY"] = str(path)
            try:
                with self.assertRaises(ValueError):
                    choose_model(environment())
            finally:
                if old is None:
                    os.environ.pop("PCAID_MODEL_POLICY", None)
                else:
                    os.environ["PCAID_MODEL_POLICY"] = old


def validate_ok(report):
    from pcaid.reports import validate_report
    return validate_report(report)


class UserSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "settings.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_defaults_when_missing_or_corrupt(self):
        self.assertEqual(load_settings(self.path), DEFAULTS)
        self.path.write_text("{bad", encoding="utf-8")
        self.assertEqual(load_settings(self.path)["theme"], "system")

    def test_save_and_load_round_trip(self):
        data = dict(DEFAULTS, theme="dark", preferred_mode="technician",
                    model_preference="light", report_retention_days=30,
                    show_tool_output=True)
        path = save_settings(data, self.path)
        self.assertEqual(path, str(self.path))
        loaded = load_settings(self.path)
        self.assertEqual(loaded["theme"], "dark")
        self.assertEqual(loaded["preferred_mode"], "technician")
        self.assertEqual(loaded["report_retention_days"], 30)
        self.assertTrue(loaded["show_tool_output"])

    def test_invalid_values_are_normalized(self):
        self.path.write_text(json.dumps({
            "theme": "neon", "preferred_mode": "admin", "model_preference": "huge",
            "report_retention_days": -5, "show_tool_output": "yes",
        }), encoding="utf-8")
        loaded = load_settings(self.path)
        self.assertEqual(loaded["theme"], "system")
        self.assertEqual(loaded["preferred_mode"], "employee")
        self.assertEqual(loaded["model_preference"], "auto")
        self.assertEqual(loaded["report_retention_days"], 0)
        self.assertTrue(loaded["show_tool_output"])

    @unittest.skipIf(os.name == "nt", "POSIX permission bits only")
    def test_settings_are_owner_only(self):
        save_settings(dict(DEFAULTS), self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
