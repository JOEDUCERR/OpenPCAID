"""Regression tests for GUI stream presentation.

The desktop app must never display raw thinking-channel chunks in the main
conversation. Thinking is presented only as a neutral activity status; normal
assistant content is streamed verbatim. These tests use deterministic fake
streams and the fake Ollama server, so they do not need a real model.
"""
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pcaid import gui
from pcaid.modes import Authorization
from pcaid.ollama_client import ChatChunk, OllamaClient
from pcaid.prompts import build_system_prompt
from pcaid.reports import save_report
from pcaid.services import (build_session_report, export_preview,
                            write_support_bundle)
from pcaid.session import Notice, Session, SessionStats, ToolDone, ToolStart
from tests.fake_ollama import FakeOllama

THOUGHTS = (
    "INTERNAL_THOUGHT_ONE",
    "INTERNAL_THOUGHT_TWO",
    "INTERNAL_THOUGHT_THREE",
)


class _CloseableStream(list):
    """A finite event list that behaves like the client's generator."""

    def close(self):
        pass


class _FakeSession:
    def __init__(self, events, answer="Visible answer."):
        self.events = list(events)
        self.issue = "the computer is slow"
        self.evidence = []
        self.last_answer = answer
        self.report = None

    def ask(self, text):
        return _CloseableStream(self.events)


def _profile():
    return {
        "os": {"name": "Linux", "version": "24.04", "family": "Linux",
               "arch": "x86_64"},
        "cpu": {"model": "Test CPU", "logical_cores": 8},
        "memory": {"total_gb": 16.0},
        "gpus": [],
    }


@unittest.skipUnless(gui.QT_AVAILABLE, "PySide6 is not installed")
class DiagnosisThinkingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_window(self):
        from pcaid.gui import DiagnosisWorker, MainWindow
        # Do not let the window's delayed status probe touch a real Ollama
        # instance or leave a background QThread running during the tests.
        with mock.patch.object(MainWindow, "refresh_status", lambda self: None):
            window = MainWindow()
        self.addCleanup(window.close)
        window.diagnosis.begin("the computer is slow")
        worker = DiagnosisWorker({"issue": "the computer is slow"})
        window.worker = worker
        window._wire_diagnosis_worker(worker)
        return window, worker

    def transcript(self, window):
        return window.diagnosis.transcript.toPlainText()

    def test_multiple_thinking_chunks_are_not_displayed(self):
        window, worker = self.make_window()
        worker._consume_stream([ChatChunk("thinking", text) for text in THOUGHTS])
        self.app.processEvents()
        self.assertEqual(self.transcript(window), "")
        self.assertIn("Analyzing", window.diagnosis.status_label.text())

    def test_normal_assistant_content_is_streamed(self):
        window, worker = self.make_window()
        worker._consume_stream([
            ChatChunk("content", "The disk "),
            ChatChunk("content", "is almost full."),
        ])
        self.app.processEvents()
        self.assertEqual(self.transcript(window), "The disk is almost full.")
        self.assertIn("Writing the answer", window.diagnosis.status_label.text())

    def test_thinking_and_content_in_sequence_keep_channels_separate(self):
        window, worker = self.make_window()
        worker._consume_stream([
            ChatChunk("thinking", THOUGHTS[0]),
            ChatChunk("thinking", THOUGHTS[1]),
            ChatChunk("content", "Visible answer"),
            ChatChunk("thinking", THOUGHTS[2]),
            ChatChunk("content", " continues."),
        ])
        self.app.processEvents()
        text = self.transcript(window)
        self.assertEqual(text, "Visible answer continues.")
        for thought in THOUGHTS:
            self.assertNotIn(thought, text)
        self.assertNotIn("[thinking]", text)

    def test_tool_calls_still_run_and_do_not_disturb_the_answer(self):
        window, worker = self.make_window()
        worker._consume_stream([
            ChatChunk("thinking", THOUGHTS[0]),
            ToolStart("check_disk_space", "disk space", {}),
            ToolDone("check_disk_space", "disk space", True, "42 GB free", 0.2, False),
            ChatChunk("content", "You have 42 GB free."),
            SessionStats(0, 5, 0.0, 1.0, tool_calls=1),
        ])
        self.app.processEvents()
        self.assertIn("You have 42 GB free.", self.transcript(window))
        row = window.diagnosis._check_rows["disk space"]
        self.assertEqual(window.diagnosis.checks.item(row, 1).text(), "COMPLETE")
        self.assertIn("Answer complete (1 check)", window.diagnosis.status_label.text())
        self.assertNotIn(THOUGHTS[0], self.transcript(window))

    def test_popup_question_is_answered_inside_the_stream(self):
        window, worker = self.make_window()

        def stream():
            answer = worker.ask_user("Which program is slow?", ["Browser", "Mail"])
            yield ChatChunk("content", "You chose " + answer)

        with mock.patch.object(gui.AskDialog, "ask", return_value="Mail") as ask:
            worker._consume_stream(stream())
            self.app.processEvents()
        ask.assert_called_once()
        self.assertIn("You chose Mail", self.transcript(window))

    def test_completion_event_finalizes_the_response_and_builds_a_report(self):
        window, worker = self.make_window()
        worker.session = _FakeSession([
            ChatChunk("thinking", THOUGHTS[0]),
            ChatChunk("content", "The user-facing answer."),
            SessionStats(0, 5, 0.0, 1.0, tool_calls=0),
        ], answer="The user-facing answer.")
        worker.engine = SimpleNamespace(state=SimpleNamespace(
            environment=SimpleNamespace(authorization=Authorization(mode="employee"),
                                        profile=_profile()),
            tag="qwen3.5:4b"))
        reports = []
        finished = []
        worker.report_ready.connect(reports.append)
        worker.turn_finished.connect(lambda: finished.append(True))
        report = {"report_id": "test-report", "final_outcome": "DIAGNOSIS_INCOMPLETE"}
        with mock.patch("pcaid.services.build_session_report", return_value=report) as build:
            worker._run_turn("the computer is slow")
            self.app.processEvents()
        build.assert_called_once()
        self.assertEqual(reports, [report])
        self.assertEqual(finished, [True])
        self.assertEqual(window.current_report, report)
        text = self.transcript(window)
        self.assertIn("The user-facing answer.", text)
        self.assertNotIn(THOUGHTS[0], text)

    def test_cancelled_session_does_not_build_or_emit_a_report(self):
        window, worker = self.make_window()
        worker.session = _FakeSession([ChatChunk("content", "should not complete")])
        worker._cancel.set()
        reports = []
        stopped = []
        worker.report_ready.connect(reports.append)
        worker.stopped.connect(lambda: stopped.append(True))
        with mock.patch("pcaid.services.build_session_report") as build:
            worker._run_turn("the computer is slow")
            self.app.processEvents()
        build.assert_not_called()
        self.assertEqual(reports, [])
        self.assertEqual(stopped, [True])
        self.assertNotIn("should not complete", self.transcript(window))


class ThinkingPersistenceTests(unittest.TestCase):
    """Raw thinking must not reach saved reports or support bundles."""

    def test_thinking_is_not_persisted_in_report_history_or_bundle(self):
        fake = FakeOllama(thinking_chunks=THOUGHTS,
                          reply_chunks=("The visible answer.",)).start()
        self.addCleanup(fake.stop)
        client = OllamaClient(fake.url)
        session = Session(
            client, "qwen3.5:4b",
            build_system_prompt("OS: TestOS", "TestOS 1", "Linux"),
            "the computer is slow")
        events = list(session.ask("the computer is slow"))

        visible = "".join(event.text for event in events
                          if isinstance(event, ChatChunk) and event.kind == "content")
        self.assertIn("The visible answer.", visible)

        report = build_session_report(session, Authorization(mode="employee"),
                                      _profile(), "qwen3.5:4b")
        report_text = json.dumps(report)
        for thought in THOUGHTS:
            self.assertNotIn(thought, report_text)

        with tempfile.TemporaryDirectory() as folder:
            saved = save_report(report, directory=folder)
            saved_text = Path(saved).read_text(encoding="utf-8")
            for thought in THOUGHTS:
                self.assertNotIn(thought, saved_text)

            preview = export_preview(report, "employee")
            bundle = write_support_bundle(
                report, "employee",
                destination=str(Path(folder) / "support.zip"),
                preview=preview)
            with zipfile.ZipFile(bundle) as archive:
                bundle_text = "".join(
                    archive.read(name).decode("utf-8", "replace")
                    for name in archive.namelist())
            for thought in THOUGHTS:
                self.assertNotIn(thought, bundle_text)
            self.assertIn("The visible answer.", bundle_text)


if __name__ == "__main__":
    unittest.main()
