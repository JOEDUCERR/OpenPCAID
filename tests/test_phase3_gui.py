"""Optional desktop-interface tests.

They are skipped when PySide6 is not installed. In CI the GUI extra is installed
and the tests run with Qt's offscreen platform, so no display or window manager
is required.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pcaid import gui
from pcaid.history import HistoryStore
from pcaid.reports import ReportBuilder, save_report


def sample_report():
    return ReportBuilder("The computer is slow", mode="employee",
                         platform_info={"name": "Linux", "version": "24.04"},
                         app_version="0.6.0", model="qwen3.5:4b").finalize(
                             "A bounded answer.")


@unittest.skipUnless(gui.QT_AVAILABLE, "PySide6 is not installed")
class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_main_window_constructs_and_navigates(self):
        from pcaid.gui import MainWindow
        window = MainWindow()
        try:
            self.assertEqual(window.stack.count(), 6)
            for page in ("home", "history", "models", "settings", "reports",
                         "diagnosis"):
                window.navigate(page)
                self.app.processEvents()
        finally:
            window.close()
            self.app.processEvents()

    def test_theme_stylesheets_cover_all_pages_for_every_theme(self):
        from pcaid.gui import apply_theme
        for theme in ("system", "light", "dark"):
            apply_theme(self.app, theme)
            sheet = self.app.styleSheet()
            for selector in ("QFrame#hero", "QFrame#card", "QLabel#statusBanner",
                             "QPushButton#primary", "QPushButton#danger",
                             "QListWidget#nav", "QTableWidget"):
                self.assertIn(selector, sheet)

    def test_report_panel_renders_both_views_without_diagnostics(self):
        from pcaid.gui import ReportPanel
        panel = ReportPanel()
        report = sample_report()
        panel.set_report(report)
        self.assertIn("pcaid diagnostic report", panel.employee.toPlainText().lower())
        self.assertIn("technician", panel.technician.toPlainText().lower())
        self.assertEqual(panel.findings.rowCount(), len(report["findings"]))

    def test_history_page_refreshes_a_temp_store(self):
        from pcaid.gui import HistoryPage
        with tempfile.TemporaryDirectory() as folder:
            save_report(sample_report(), directory=folder)
            store = HistoryStore(Path(folder))
            page = HistoryPage(store)
            page.refresh()
            self.assertEqual(page.table.rowCount(), 1)
            page.table.selectRow(0)
            self.app.processEvents()
            self.assertTrue(page.open_button.isEnabled())
            page.open_report(store.entries()[0].report_id)
            self.assertIn("slow", page.detail.title.text().lower())

    def test_models_page_blocks_installation_when_policy_forbids_it(self):
        from pcaid.gui import ModelsPage
        page = ModelsPage()
        page.set_status({
            "managed": True, "catalog_verified": True,
            "catalog_version": "2026.12.01", "source": "Organization-managed",
            "endpoint_installation_allowed": False,
            "preinstallation_required": True,
            "models": [{
                "id": "qwen-small", "display_name": "Qwen 2B",
                "tag": "qwen3.5:2b", "status": "available",
                "reason": "approved and not installed", "license": "Apache-2.0",
                "size_bytes": 2900000000,
            }],
        })
        page.table.selectRow(0)
        self.app.processEvents()
        self.assertFalse(page.install.isEnabled())
        self.assertIn("preinstalled", page.summary.text().lower())

    def test_settings_page_reflects_administrator_retention_policy(self):
        from pcaid.gui import SettingsPage
        page = SettingsPage({})
        page.set_status({
            "version": "0.6.0",
            "history_policy": {
                "active": True, "error": "", "path": "/etc/pcaid/history-policy.json",
                "retention_days": 30, "auto_apply": False,
            },
        })
        self.assertIn("30 day", page.policy_info.text())
        self.assertIn("explicit confirmation", page.policy_info.text())
        self.assertTrue(page.apply_policy_retention.isEnabled())
        self.assertEqual(page.apply_policy_retention.property("retention_days"), 30)

    def test_settings_page_disables_retention_when_policy_is_invalid(self):
        from pcaid.gui import SettingsPage
        page = SettingsPage({})
        page.set_status({
            "version": "0.6.0",
            "history_policy": {"active": False, "error": "bad ownership",
                               "retention_days": 30},
        })
        self.assertIn("FAILED VALIDATION", page.policy_info.text())
        self.assertFalse(page.apply_policy_retention.isEnabled())

    def test_model_install_progress_is_displayed_from_bytes(self):
        from pcaid.gui import ModelsPage
        page = ModelsPage()
        page.set_install_progress({"completed": 50, "total": 100,
                                   "status": "Verifying approved GGUF artifact"})
        self.assertEqual(page.progress.maximum(), 100)
        self.assertEqual(page.progress.value(), 50)
        self.assertIn("Verifying", page.detail.text())

    def test_diagnosis_worker_cancellation_is_cooperative(self):
        from pcaid.gui import DiagnosisWorker
        worker = DiagnosisWorker({"issue": "slow"})
        worker.stop()
        self.assertTrue(worker._cancel.is_set())
        worker.submit("after stop")
        # stop() enqueues a single sentinel; submit() must not add more work.
        first = worker._queue.get_nowait()
        self.assertIsNone(first)
        self.assertTrue(worker._queue.empty())

    def test_diagnosis_worker_keeps_session_after_out_of_memory(self):
        from pcaid.gui import DiagnosisWorker
        from pcaid.ollama_client import ChatChunk, OllamaError

        class FailingSession:
            model = "qwen3.5:9b"

            def ask(self, text):
                def stream():
                    yield ChatChunk("content", "Partial answer")
                    raise OllamaError("CUDA error\nCUDA error: out of memory")
                return stream()

        class RecordingLog:
            def __init__(self):
                self.events = []

            def event(self, kind, **fields):
                self.events.append((kind, fields))

        worker = DiagnosisWorker({"issue": "slow"})
        worker.session = FailingSession()
        log = RecordingLog()
        worker.log = log
        notices = []
        turns = []
        failures = []
        worker.notice.connect(notices.append)
        worker.turn_finished.connect(lambda: turns.append(True))
        worker.failed.connect(lambda message, detail: failures.append(message))
        worker._run_turn("slow")
        self.app.processEvents()
        self.assertEqual(failures, [])
        self.assertEqual(turns, [True])
        rendered = "\n".join(notices)
        self.assertIn("CUDA error: out of memory", rendered)
        self.assertIn("ran out of memory", rendered)
        self.assertIn("Try a smaller model", rendered)
        self.assertNotIn("GPU or driver fault", rendered)
        self.assertTrue(any(kind == "chat_error" for kind, _ in log.events))

    def test_ask_and_approval_dialogs_default_to_safe_answers(self):
        from pcaid.gui import ApprovalDialog, AskDialog
        ask = AskDialog("Which program?", ["Browser", "Mail"])
        self.assertEqual(ask.answer, "")
        ask.reject()
        self.assertEqual(ask.answer, "")
        approval = ApprovalDialog("delete two files")
        self.assertFalse(approval.approved)
        approval.reject()
        self.assertFalse(approval.approved)


@unittest.skipIf(gui.QT_AVAILABLE, "the fallback only applies without PySide6")
class NoQtTests(unittest.TestCase):
    def test_gui_entry_point_explains_the_optional_dependency(self):
        self.assertEqual(gui.main([]), 1)


class GuiCommandLineTests(unittest.TestCase):
    """--help and --version must work even without a display or PySide6."""

    def test_help_prints_usage_and_exits_zero(self):
        import io
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(gui.main(["--help"]), 0)
        self.assertIn("usage: pcaid-gui", buffer.getvalue())

    def test_version_does_not_start_a_window(self):
        import io
        from contextlib import redirect_stdout
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            self.assertEqual(gui.main(["--version"]), 0)
        self.assertIn("pcaid-gui 0.6.0", buffer.getvalue())

    def test_out_of_memory_errors_include_recovery_advice(self):
        message = gui._friendly_error(Exception("CUDA error: out of memory"))
        self.assertIn("CUDA error: out of memory", message)
        self.assertIn("ran out of memory", message)
        self.assertIn("Try a smaller model", message)
        # A very long error must not push the recovery advice out of the box.
        long_message = gui._friendly_error(Exception("CUDA error: out of memory\n" + "x" * 3000))
        self.assertIn("Try a smaller model", long_message)


@unittest.skipUnless(gui.QT_AVAILABLE and sys.platform.startswith("linux"),
                     "Linux desktop startup check needs PySide6 on Linux")
class LinuxStartupTests(unittest.TestCase):
    @staticmethod
    def _environment(**values):
        clean = {key: value for key, value in os.environ.items()
                 if key not in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM",
                                "XDG_SESSION_TYPE")}
        clean.update(values)
        return mock.patch.dict(os.environ, clean, clear=True)

    def test_no_display_explains_the_problem_and_the_terminal_alternative(self):
        with self._environment():
            problem = gui._qt_platform_problem()
        self.assertIsNotNone(problem)
        self.assertIn("graphical display", problem)
        self.assertIn("DISPLAY", problem)
        self.assertIn("python3 -m pcaid", problem)

    def test_missing_xcb_cursor_explains_packages_before_qt_aborts(self):
        with self._environment(DISPLAY=":0", XDG_SESSION_TYPE="x11"):
            with mock.patch.object(
                    gui, "_library_available",
                    side_effect=lambda name: name != "libxcb-cursor.so.0"):
                buffer = io.StringIO()
                with redirect_stderr(buffer):
                    code = gui.main([])
        self.assertEqual(code, 1)
        text = buffer.getvalue()
        self.assertIn("libxcb-cursor.so.0", text)
        self.assertIn("libxcb-cursor0", text)
        self.assertIn("sudo apt install libxcb-cursor0", text)
        self.assertIn("xcb-util-cursor", text)
        self.assertIn('Use "pcaid-gui" or "python3 -m pcaid.gui"', text)
        self.assertNotIn("Traceback", text)

    def test_offscreen_and_wayland_platforms_skip_the_x11_check(self):
        with self._environment(QT_QPA_PLATFORM="offscreen"):
            with mock.patch.object(gui, "_library_available", return_value=False):
                self.assertIsNone(gui._qt_platform_problem())
        with self._environment(DISPLAY=":0", WAYLAND_DISPLAY="wayland-0",
                               XDG_SESSION_TYPE="wayland"):
            with mock.patch.object(gui, "_library_available", return_value=False):
                self.assertIsNone(gui._qt_platform_problem())
        with self._environment(DISPLAY=":0", WAYLAND_DISPLAY="wayland-0",
                               QT_QPA_PLATFORM="wayland"):
            with mock.patch.object(gui, "_library_available", return_value=False):
                self.assertIsNone(gui._qt_platform_problem())


if __name__ == "__main__":
    unittest.main()
