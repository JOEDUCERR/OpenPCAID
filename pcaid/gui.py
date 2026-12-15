"""
gui.py - optional PySide6 desktop interface for pcaid.

The GUI is a presentation layer around the same Phase 1/2 engine used by the
CLI.  Importing ``pcaid`` never imports PySide6; only ``pcaid.gui`` does.

Threading rules:
  * Profiling, model preparation and every diagnostic turn run in a QThread.
  * The worker emits Qt signals; all widget updates happen in the main thread.
  * ask_user and approval requests block the worker, never the UI thread, and
    default to no answer / rejection if the dialog is closed or the app exits.
  * Cancellation is cooperative. A tool already inside a bounded subprocess
    finishes or reaches its registered timeout; no privileged operation is
    started after cancellation.
"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import traceback
from pathlib import Path
from typing import Optional

try:  # pragma: no cover - exercised by importing with/without PySide6
    from PySide6.QtCore import QDate, QSize, Qt, QThread, QTimer, QUrl, Signal
    from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont,
                               QKeySequence, QPalette, QTextCursor)
    from PySide6.QtWidgets import (
        QAbstractItemView, QApplication, QCheckBox, QComboBox, QDateEdit,
        QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
        QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog,
        QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
        QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
        QSizePolicy, QSpinBox, QSplitter, QStackedWidget, QStatusBar,
        QTabWidget, QTableWidget, QTableWidgetItem, QTextBrowser, QTreeWidget,
        QTreeWidgetItem, QVBoxLayout, QWidget)
    QT_AVAILABLE = True
except ImportError:  # noqa: F401 - the CLI must work without a GUI toolkit
    QT_AVAILABLE = False


def _format_bytes(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return f"{number:.1f} {unit}"
        number /= 1024
    return f"{number:.1f} TB"


def _friendly_error(exc: Exception) -> str:
    from .ollama_client import out_of_memory_hint
    text = str(exc).strip() or exc.__class__.__name__
    hint = out_of_memory_hint(text)
    if hint and hint not in text:
        text = text[:900] + "\n" + hint
    return text[:1800]


def _print_usage() -> None:
    print("usage: pcaid-gui [--help] [--version]\n")
    print("Open the pcaid desktop interface.")
    print()
    print("The desktop needs the optional PySide6 package. The terminal")
    print("interface (pcaid) works without it.")
    print()
    print("options:")
    print("  -h, --help     show this help message and exit")
    print("  --version      show the application version and exit")


# Qt's X11 plugin needs these system libraries on Linux. The PySide6 wheel
# provides the Python package and Qt plugins, not the host X11/EGL libraries.
# Check before QApplication starts, because a missing plugin dependency makes
# Qt abort the process instead of raising a Python exception.
_QT_XCB_LIBRARIES = (
    ("libxcb-cursor.so.0", "libxcb-cursor0", "xcb-util-cursor", "xcb-util-cursor"),
    ("libxkbcommon-x11.so.0", "libxkbcommon-x11-0", "libxkbcommon-x11", "libxkbcommon-x11"),
    ("libGL.so.1", "libgl1", "mesa-libGL", "libglvnd"),
    ("libEGL.so.1", "libegl1", "mesa-libEGL", "libglvnd"),
    ("libdbus-1.so.3", "libdbus-1-3", "dbus-libs", "dbus"),
    ("libfontconfig.so.1", "libfontconfig1", "fontconfig", "fontconfig"),
)


def _library_available(name: str) -> bool:
    try:
        import ctypes
        ctypes.CDLL(name)
        return True
    except OSError:
        return False


def _no_display_message() -> str:
    return (
        "The pcaid desktop interface needs a graphical display.\n"
        "No DISPLAY or WAYLAND_DISPLAY is set in this session.\n\n"
        "Run pcaid-gui from a desktop session. The terminal interface works here:\n"
        '  python3 -m pcaid "describe the problem"\n'
    )


def _qt_platform_problem() -> Optional[str]:
    """Explain common Linux Qt startup failures before Qt can abort."""
    if not sys.platform.startswith("linux"):
        return None
    platform = os.environ.get("QT_QPA_PLATFORM", "").strip().lower()
    display = os.environ.get("DISPLAY", "").strip()
    wayland = os.environ.get("WAYLAND_DISPLAY", "").strip()
    session = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()

    if platform and not platform.startswith("xcb"):
        return None  # offscreen, wayland, minimal, etc. are intentional choices
    if not display:
        if not platform and wayland:
            return None  # Wayland-only session; Qt will use the Wayland plugin
        return _no_display_message()
    if not platform and wayland and session == "wayland":
        return None

    missing = [entry for entry in _QT_XCB_LIBRARIES
               if not _library_available(entry[0])]
    if not missing:
        return None

    lines = [
        "The pcaid desktop interface cannot start because Qt's X11 platform "
        "plugin needs system libraries that are missing:",
        "",
    ]
    for library, debian, fedora, arch in missing:
        lines.append(
            f"  - {library} (Ubuntu/Debian: {debian}; Fedora/RHEL: {fedora}; Arch: {arch})")
    debian_packages = " ".join(dict.fromkeys(entry[1] for entry in missing))
    fedora_packages = " ".join(dict.fromkeys(entry[2] for entry in missing))
    arch_packages = " ".join(dict.fromkeys(entry[3] for entry in missing))
    lines.extend([
        "",
        "Install them with your system package manager, then try again:",
        f"  Ubuntu/Debian: sudo apt install {debian_packages}",
        f"  Fedora/RHEL:   sudo dnf install {fedora_packages}",
        f"  Arch:          sudo pacman -S {arch_packages}",
        "",
        "In a Wayland session you can also try the Wayland plugin instead:",
        "  QT_QPA_PLATFORM=wayland pcaid-gui",
        "",
        "The terminal interface does not need these packages:",
        '  python3 -m pcaid "describe the problem"',
        "",
        'Use "pcaid-gui" or "python3 -m pcaid.gui" to start the desktop '
        '(not "python -m pcaid-gui").',
    ])
    return "\n".join(lines)


if QT_AVAILABLE:

    # ------------------------------------------------------------------
    # Background workers
    # ------------------------------------------------------------------

    class StatusWorker(QThread):
        """Collect mode, Ollama and model status without blocking the UI."""
        ready = Signal(dict)

        def __init__(self, mode: str, model_preference: str = "auto",
                     technician_policy: Optional[str] = None, parent=None):
            super().__init__(parent)
            self.mode = mode
            self.model_preference = model_preference
            self.technician_policy = technician_policy

        def run(self):
            result = {"ok": False, "error": "", "mode": self.mode}
            try:
                from .modes import resolve_mode
                from .ollama_client import OllamaClient
                from .selector import find_model, select_model
                from .model_distribution import ModelManager
                from .services import resolve_environment

                environment = resolve_environment(self.mode, self.technician_policy,
                                                  check_network=False)
                authorization = environment.authorization
                result.update({
                    "ok": True,
                    "authorization": {
                        "mode": authorization.mode,
                        "technician_authorized": authorization.technician_authorized,
                        "allow_modifications": authorization.allow_modifications,
                        "reason": authorization.reason,
                        "policy_path": authorization.policy_path or "",
                    },
                    "profile_summary": environment.summary,
                    "profile": environment.profile,
                })
                client = OllamaClient()
                try:
                    version = client.version()
                    installed = client.list_models()
                    result["ollama_available"] = True
                    result["ollama_version"] = version
                    result["installed_models"] = installed
                except Exception as exc:
                    result["ollama_available"] = False
                    result["ollama_version"] = ""
                    result["installed_models"] = []
                    result["ollama_error"] = _friendly_error(exc)
                    installed = []
                manager = ModelManager(client=client, profile=environment.profile)
                model_view = manager.status()
                result["model_view"] = model_view
                result["managed"] = bool(model_view.get("managed"))
                result["catalog_verified"] = bool(model_view.get("catalog_verified"))
                result["catalog_version"] = model_view.get("catalog_version") or ""
                result["model_error"] = model_view.get("error") or ""

                selected = ""
                selected_spec = None
                if model_view.get("managed"):
                    installed_approved = [item for item in model_view.get("models") or []
                                          if item.get("status") == "installed"]
                    if installed_approved:
                        selected = installed_approved[0]["tag"]
                        selected_spec = find_model(environment.models, selected)
                else:
                    try:
                        preference = self.model_preference
                        selection = select_model(environment.profile, environment.models,
                                                 preference, environment.settings, 8192)
                        if selection.model is not None:
                            selected = selection.model.ollama_tag
                            selected_spec = selection.model
                            result["selection_reasons"] = selection.reasons
                            result["selection_warnings"] = selection.warnings
                    except Exception as exc:
                        result["selection_error"] = _friendly_error(exc)
                result["selected_model"] = selected
                if selected_spec is not None:
                    result["selected_model_name"] = selected_spec.name
                    result["selected_model_tier"] = selected_spec.id
                elif model_view.get("models"):
                    first = (model_view.get("models") or [None])[0]
                    if first:
                        result["selected_model_name"] = first.get("display_name", "")
                        result["selected_model_tier"] = ""
                result["selected_model_installed"] = bool(selected and selected in installed)
                memory = (environment.profile.get("memory") or {})
                cpu = (environment.profile.get("cpu") or {})
                gpus = environment.profile.get("gpus") or []
                result["resources"] = {
                    "ram_total_gb": memory.get("total_gb"),
                    "ram_available_gb": memory.get("available_gb"),
                    "cpu": cpu.get("model"),
                    "logical_cores": cpu.get("logical_cores"),
                    "gpus": [gpu.get("name") for gpu in gpus if isinstance(gpu, dict)],
                    "disk": (environment.profile.get("disk") or {}),
                }
            except Exception as exc:
                result["error"] = _friendly_error(exc)
            self.ready.emit(result)


    class DiagnosisWorker(QThread):
        """Run one diagnostic session and stream real events to the UI."""
        status = Signal(str)
        text = Signal(str)
        thinking = Signal(str)
        tool_started = Signal(str)
        tool_done = Signal(str, bool, float, bool, str)  # display, ok, seconds, declined, output
        notice = Signal(str)
        question = Signal(str, list)
        approval = Signal(str)
        report_ready = Signal(dict)
        turn_finished = Signal()
        failed = Signal(str, str)  # friendly message, detail
        stopped = Signal()
        finished = Signal()
        download = Signal(dict)

        def __init__(self, config: dict, parent=None):
            super().__init__(parent)
            self.config = dict(config)
            self._cancel = threading.Event()
            self._queue: "queue.Queue" = queue.Queue()
            self._question_event = threading.Event()
            self._question_answer: Optional[str] = None
            self._approval_event = threading.Event()
            self._approval_answer = False
            self.engine = None
            self.log = None
            self.session = None
            self._issue = self.config.get("issue", "")

        # -- interaction called from the worker thread ------------------
        def ask_user(self, question: str, options: list) -> str:
            if self._cancel.is_set():
                return ""
            self._question_answer = None
            self._question_event.clear()
            self.question.emit(str(question), [str(item) for item in options])
            while not self._question_event.wait(0.2):
                if self._cancel.is_set():
                    return ""
            return self._question_answer or ""

        def answer_question(self, answer: str) -> None:
            self._question_answer = answer
            self._question_event.set()

        def confirm(self, preview: str) -> bool:
            if self._cancel.is_set():
                return False
            self._approval_answer = False
            self._approval_event.clear()
            self.approval.emit(str(preview))
            while not self._approval_event.wait(0.2):
                if self._cancel.is_set():
                    return False
            return bool(self._approval_answer)

        def answer_approval(self, approved: bool) -> None:
            self._approval_answer = bool(approved)
            self._approval_event.set()

        def submit(self, text: str) -> None:
            if self._cancel.is_set():
                return
            self._queue.put(str(text))

        def stop(self) -> None:
            self._cancel.set()
            self._question_event.set()
            self._approval_event.set()
            self._queue.put(None)

        # -- execution ---------------------------------------------------
        def run(self):
            from .logbook import LogBook
            from .services import TroubleshootingEngine, build_session_report
            from .ollama_client import ChatChunk, OllamaError
            from .session import (MessageTooLong, Notice, SessionStats,
                                  ToolDone, ToolStart)

            self.log = LogBook()
            try:
                self.status.emit("Checking this PC and preparing the local model...")
                self.engine = TroubleshootingEngine(
                    mode=self.config.get("mode", "employee"),
                    technician_policy=self.config.get("technician_policy"),
                    ctx=self.config.get("ctx", 8192),
                    allow_changes=self.config.get("allow_changes", False),
                    no_changes=False,
                    requested_model=self.config.get("requested_model"),
                    preference=self.config.get("preference", "auto"),
                    allowed_model_tags=self.config.get("allowed_model_tags"),
                    profile=self.config.get("profile"),
                    check_network=self.config.get("check_network", False),
                    log=self.log,
                    status=self.status.emit,
                    download_progress=self.download.emit,
                    asker=self.ask_user,
                    confirmer=self.confirm,
                    allow_download=self.config.get("allow_download", True),
                )
                state = self.engine.open(self._issue)
                self.session = state.session
                self.status.emit(
                    f"Model {state.tag} is ready. Mode: {state.environment.authorization.mode}.")
                if self.config.get("show_tool_output"):
                    self.notice.emit("Raw check output display is enabled in Settings.")
                self._run_turn(self._issue)
                while not self._cancel.is_set():
                    try:
                        text = self._queue.get(timeout=0.25)
                    except queue.Empty:
                        continue
                    if text is None or self._cancel.is_set():
                        break
                    self._run_turn(text)
            except OllamaError as exc:
                from .ollama_client import out_of_memory_hint
                if self.log is not None:
                    self.log.event("chat_error", error=str(exc))
                detail = ""
                if not out_of_memory_hint(str(exc)):
                    detail = ("Ollama is the local program that runs the AI model. "
                              "Start it and try again.")
                self.failed.emit(_friendly_error(exc), detail)
            except Exception as exc:
                detail = traceback.format_exc(limit=6) if self.config.get("mode") == "technician" else ""
                self.failed.emit(_friendly_error(exc), detail)
            finally:
                try:
                    if self.engine is not None:
                        self.engine.close()
                except Exception:
                    pass
                try:
                    if self.log is not None:
                        self.log.event("gui_session_end")
                        self.log.close()
                except Exception:
                    pass
                self.finished.emit()

        def _consume_stream(self, stream) -> bool:
            """Present one streamed answer, keeping channels separate.

            Thinking is internal reasoning. It is never added to the
            conversation transcript; the UI only shows a neutral activity
            status. Normal content is streamed verbatim, and tool/progress
            events keep their existing signals. Returns False when the
            session was cancelled while reading.
            """
            from .ollama_client import ChatChunk
            from .session import Notice, SessionStats, ToolDone, ToolStart

            content_started = False
            for event in stream:
                if self._cancel.is_set():
                    return False
                if isinstance(event, ChatChunk):
                    if event.kind == "thinking":
                        self.thinking.emit(event.text)
                    elif event.kind == "content":
                        if not content_started:
                            content_started = True
                            self.status.emit("Writing the answer...")
                        self.text.emit(event.text)
                elif isinstance(event, ToolStart):
                    self.tool_started.emit(event.display)
                    self.status.emit("Checking: " + event.display)
                elif isinstance(event, ToolDone):
                    output = event.output if self.config.get("show_tool_output") else ""
                    self.tool_done.emit(event.display, event.ok, event.seconds,
                                        event.declined, output)
                    self.status.emit("Finished: " + event.display)
                elif isinstance(event, Notice):
                    self.notice.emit(event.text)
                elif isinstance(event, SessionStats):
                    self.status.emit(
                        f"Answer complete ({event.tool_calls} check"
                        f"{'' if event.tool_calls == 1 else 's'}).")
            return not self._cancel.is_set()

        def _report_turn_error(self, exc: Exception):
            """Keep the session usable after a failed answer or follow-up."""
            message = _friendly_error(exc)
            if self.log is not None:
                self.log.event("chat_error", error=str(exc))
            self.notice.emit("\n[error: " + message + "]")
            first_line = message.splitlines()[0] if message else "Answer failed"
            self.status.emit("Answer failed: " + first_line)
            self.turn_finished.emit()

        def _run_turn(self, text: str):
            from .ollama_client import OllamaError
            from .services import build_session_report
            from .session import MessageTooLong

            session = self.session
            if session is None:
                return
            self.text.emit("\n\nYOU\n" + text + "\n\nPCAID\n")
            try:
                stream = session.ask(text)
            except MessageTooLong as exc:
                self.notice.emit(
                    f"That message is too long for the model memory (about {exc.needed} "
                    f"tokens; room for about {exc.allowed}). Paste less.")
                return
            except OllamaError as exc:
                self._report_turn_error(exc)
                return
            except Exception as exc:
                self.failed.emit(_friendly_error(exc), "")
                return
            try:
                self._consume_stream(stream)
            except OllamaError as exc:
                try:
                    stream.close()
                except Exception:
                    pass
                self._report_turn_error(exc)
                return
            except Exception as exc:
                self.failed.emit(_friendly_error(exc), "")
                return
            finally:
                try:
                    stream.close()
                except Exception:
                    pass
            if self._cancel.is_set():
                self.stopped.emit()
                return
            try:
                report = build_session_report(
                    session, self.engine.state.environment.authorization,
                    self.engine.state.environment.profile, self.engine.state.tag)
                self.report_ready.emit(report)
            except Exception as exc:
                self.failed.emit("The diagnostic report could not be built: " +
                                 _friendly_error(exc), "")
            self.turn_finished.emit()


    class ModelInstallWorker(QThread):
        progress = Signal(str)
        bytes_progress = Signal(dict)
        finished_ok = Signal(dict)
        failed = Signal(str)

        def __init__(self, model_id: str, policy_path: Optional[str] = None,
                     catalog_path: Optional[str] = None, parent=None):
            super().__init__(parent)
            self.model_id = model_id
            self.policy_path = policy_path
            self.catalog_path = catalog_path

        def _artifact_progress(self, done: int, total: int) -> None:
            self.bytes_progress.emit({"completed": done, "total": total,
                                      "status": "Verifying approved GGUF artifact"})

        def run(self):
            try:
                from .model_distribution import ModelManager
                manager = ModelManager(policy_path=self.policy_path,
                                       catalog_path=self.catalog_path,
                                       status=self.progress.emit,
                                       download_progress=self.bytes_progress.emit)
                manager.load_catalog()
                result = manager.install(self.model_id, allow_update=False,
                                         progress=self._artifact_progress)
                self.finished_ok.emit(result)
            except Exception as exc:
                self.failed.emit(_friendly_error(exc))


    # ------------------------------------------------------------------
    # Dialogs
    # ------------------------------------------------------------------

    class AskDialog(QDialog):
        def __init__(self, question: str, options: list, parent=None):
            super().__init__(parent)
            self.setWindowTitle("pcaid needs more information")
            self.setMinimumWidth(520)
            self.answer = ""
            layout = QVBoxLayout(self)
            layout.setContentsMargins(24, 22, 24, 22)
            layout.setSpacing(10)
            title = QLabel(question)
            title.setWordWrap(True)
            title.setObjectName("dialogTitle")
            layout.addWidget(title)
            for option in options:
                button = QPushButton(str(option))
                button.setObjectName("optionButton")
                button.setAccessibleName("Answer: " + str(option))
                button.clicked.connect(lambda _checked=False, value=str(option):
                                       self._choose(value))
                layout.addWidget(button)
            other = QHBoxLayout()
            other.setSpacing(8)
            self.other = QLineEdit()
            self.other.setPlaceholderText("Or type a different answer")
            self.other.setAccessibleName("Your own answer")
            submit = QPushButton("Use this answer")
            submit.setObjectName("primary")
            submit.clicked.connect(lambda: self._choose(self.other.text().strip()))
            other.addWidget(self.other)
            other.addWidget(submit)
            layout.addLayout(other)
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            layout.addWidget(cancel)

        def _choose(self, value: str):
            self.answer = value
            self.accept()

        @classmethod
        def ask(cls, question: str, options: list, parent=None) -> str:
            dialog = cls(question, options, parent)
            dialog.exec()
            return dialog.answer


    class ApprovalDialog(QDialog):
        def __init__(self, preview: str, parent=None):
            super().__init__(parent)
            self.setWindowTitle("Action requires approval")
            self.setMinimumSize(620, 460)
            self.approved = False
            layout = QVBoxLayout(self)
            layout.setContentsMargins(24, 22, 24, 22)
            layout.setSpacing(10)
            title = QLabel("ACTION REQUIRES APPROVAL")
            title.setObjectName("dialogTitle")
            layout.addWidget(title)
            note = QLabel("The default is Reject. Closing this window rejects the action.")
            note.setWordWrap(True)
            note.setObjectName("subtle")
            layout.addWidget(note)
            text = QPlainTextEdit(preview)
            text.setReadOnly(True)
            text.setAccessibleName("Action preview")
            layout.addWidget(text, 1)
            buttons = QHBoxLayout()
            buttons.setSpacing(8)
            reject = QPushButton("Reject")
            reject.setDefault(True)
            reject.setAutoDefault(True)
            approve = QPushButton("Approve")
            approve.setObjectName("primary")
            reject.clicked.connect(self.reject)
            approve.clicked.connect(self._approve)
            buttons.addStretch(1)
            buttons.addWidget(reject)
            buttons.addWidget(approve)
            layout.addLayout(buttons)

        def _approve(self):
            self.approved = True
            self.accept()

        @classmethod
        def ask(cls, preview: str, parent=None) -> bool:
            dialog = cls(preview, parent)
            dialog.exec()
            return dialog.approved


    class ExportDialog(QDialog):
        def __init__(self, preview: str, parent=None):
            super().__init__(parent)
            self.setWindowTitle("Export support bundle")
            self.setMinimumSize(640, 480)
            self.consented = False
            layout = QVBoxLayout(self)
            layout.setContentsMargins(24, 22, 24, 22)
            layout.setSpacing(10)
            title = QLabel("SUPPORT BUNDLE PREVIEW")
            title.setObjectName("dialogTitle")
            layout.addWidget(title)
            text = QPlainTextEdit(preview)
            text.setReadOnly(True)
            text.setAccessibleName("Support bundle privacy preview")
            layout.addWidget(text, 1)
            self.checkbox = QCheckBox(
                "I reviewed this preview and consent to writing this local bundle.")
            layout.addWidget(self.checkbox)
            buttons = QHBoxLayout()
            buttons.setSpacing(8)
            cancel = QPushButton("Cancel")
            export = QPushButton("Export")
            export.setObjectName("primary")
            export.setEnabled(False)
            self.checkbox.toggled.connect(export.setEnabled)
            cancel.clicked.connect(self.reject)
            export.clicked.connect(self._accept)
            buttons.addStretch(1)
            buttons.addWidget(cancel)
            buttons.addWidget(export)
            layout.addLayout(buttons)

        def _accept(self):
            if self.checkbox.isChecked():
                self.consented = True
                self.accept()

        @classmethod
        def ask(cls, preview: str, parent=None) -> bool:
            dialog = cls(preview, parent)
            dialog.exec()
            return dialog.consented


    # ------------------------------------------------------------------
    # Report viewer
    # ------------------------------------------------------------------

    class ReportPanel(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.report = None
            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(10)
            header = QHBoxLayout()
            self.title = QLabel("No report selected")
            self.title.setObjectName("pageTitle")
            self.outcome = QLabel("")
            self.outcome.setObjectName("badge")
            header.addWidget(self.title, 1)
            header.addWidget(self.outcome)
            layout.addLayout(header)
            self.meta = QLabel("")
            self.meta.setWordWrap(True)
            layout.addWidget(self.meta)
            self.tabs = QTabWidget()
            self.employee = QTextBrowser()
            self.employee.setOpenExternalLinks(False)
            self.employee.setAccessibleName("Employee report view")
            self.technician = QTextBrowser()
            self.technician.setAccessibleName("Technician report view")
            self.findings = QTableWidget(0, 5)
            self.findings.setHorizontalHeaderLabels(
                ["Severity", "Finding", "Category", "Status", "Description"])
            self.findings.horizontalHeader().setSectionResizeMode(
                QHeaderView.ResizeToContents)
            self.findings.horizontalHeader().setStretchLastSection(True)
            self.findings.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.evidence = QTreeWidget()
            self.evidence.setHeaderLabels(["Check", "Status", "Detail"])
            self.evidence.header().setSectionResizeMode(QHeaderView.ResizeToContents)
            self.evidence.header().setStretchLastSection(True)
            self.actions = QTableWidget(0, 4)
            self.actions.setHorizontalHeaderLabels(
                ["Action", "Approval", "Execution", "Verification"])
            self.actions.horizontalHeader().setStretchLastSection(True)
            self.actions.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.tabs.addTab(self.employee, "Summary")
            self.tabs.addTab(self.findings, "Findings")
            self.tabs.addTab(self.technician, "Technician")
            self.tabs.addTab(self.evidence, "Evidence")
            self.tabs.addTab(self.actions, "Actions")
            layout.addWidget(self.tabs, 1)
            self.warning = QLabel("")
            self.warning.setWordWrap(True)
            self.warning.setObjectName("warning")
            layout.addWidget(self.warning)

        def set_report(self, report: dict, warning: str = ""):
            from .services import render_report
            self.report = report
            problem = report.get("problem") or {}
            self.title.setText(problem.get("description") or "Diagnostic report")
            self.outcome.setText(str(report.get("final_outcome") or "UNKNOWN"))
            platform_info = report.get("platform") or {}
            self.meta.setText(
                f"Report {str(report.get('report_id') or '')[:12]}  |  "
                f"Created {report.get('created_at') or 'unknown'}  |  "
                f"Mode {report.get('mode') or 'unknown'}  |  "
                f"{platform_info.get('name') or ''} {platform_info.get('version') or ''}"
            )
            self.employee.setPlainText(render_report(report, "employee"))
            self.technician.setPlainText(render_report(report, "technician"))
            self.warning.setText(warning)
            self.warning.setVisible(bool(warning))
            findings = report.get("findings") or []
            self.findings.setRowCount(len(findings))
            for row, item in enumerate(findings):
                values = [item.get("severity"), item.get("title"),
                          item.get("category"), item.get("status"),
                          item.get("description")]
                for column, value in enumerate(values):
                    self.findings.setItem(row, column,
                                          QTableWidgetItem(str(value or "")))
            checks = report.get("checks") or []
            self.evidence.clear()
            for check in checks:
                node = QTreeWidgetItem([
                    f"{check.get('id')} {check.get('tool')}",
                    str(check.get("status") or ""),
                    str((check.get("data") or {}).get("summary") or "")[:300],
                ])
                for warning_item in check.get("warnings") or []:
                    node.addChild(QTreeWidgetItem(["warning", "", str(warning_item)]))
                for error in check.get("errors") or []:
                    node.addChild(QTreeWidgetItem(["error", "", str(error)]))
                data = check.get("data") or {}
                if data:
                    node.addChild(QTreeWidgetItem([
                        "data", "", json.dumps(data, ensure_ascii=False,
                                               sort_keys=True, default=str)[:1500]]))
                self.evidence.addTopLevelItem(node)
            actions = report.get("actions") or []
            self.actions.setRowCount(len(actions))
            for row, action in enumerate(actions):
                verification = action.get("verification") or {}
                values = [action.get("tool"), action.get("approval"),
                          action.get("execution"), verification.get("status", "none")]
                for column, value in enumerate(values):
                    self.actions.setItem(row, column,
                                         QTableWidgetItem(str(value or "")))
            return report


    # ------------------------------------------------------------------
    # Pages
    # ------------------------------------------------------------------

    CATEGORIES = [
        ("Computer running slowly", "My computer is running slowly, especially when I use several programs."),
        ("Internet or network problems", "I cannot connect to the internet or the network keeps dropping."),
        ("Application crashes", "An application crashes, freezes or will not start."),
        ("Printer problems", "My printer is not responding or print jobs are stuck."),
        ("Battery and power problems", "My battery drains quickly or the computer shuts down unexpectedly."),
        ("Storage problems", "I am running out of disk space or a drive is not working."),
        ("Hardware and overheating", "My computer gets very hot, the fan is loud, or hardware is failing."),
        ("Other problem", ""),
    ]


    class HomePage(QWidget):
        start_requested = Signal(str)
        open_report = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(28, 24, 28, 24)
            layout.setSpacing(14)
            hero = QFrame()
            hero.setObjectName("hero")
            hero_layout = QVBoxLayout(hero)
            hero_layout.setContentsMargins(20, 16, 20, 16)
            hero_layout.setSpacing(4)
            title = QLabel("Welcome to pcaid")
            title.setObjectName("heroTitle")
            hero_layout.addWidget(title)
            subtitle = QLabel("Local PC troubleshooting. Your problem stays on this computer.")
            subtitle.setObjectName("heroSubtle")
            subtitle.setWordWrap(True)
            hero_layout.addWidget(subtitle)
            layout.addWidget(hero)
            cards = QHBoxLayout()
            cards.setSpacing(12)
            self.mode_value = QLabel("Employee")
            self.ollama_value = QLabel("Checking...")
            self.model_value = QLabel("Checking...")
            for label, widget in (("Mode", self.mode_value),
                                  ("Ollama", self.ollama_value),
                                  ("Model", self.model_value)):
                box = QFrame()
                box.setObjectName("card")
                box_layout = QVBoxLayout(box)
                box_layout.setContentsMargins(16, 12, 16, 12)
                box_layout.setSpacing(4)
                caption = QLabel(label.upper())
                caption.setObjectName("cardCaption")
                box_layout.addWidget(caption)
                widget.setWordWrap(True)
                widget.setObjectName("cardValue")
                box_layout.addWidget(widget)
                cards.addWidget(box)
            layout.addLayout(cards)
            question = QLabel("What would you like to fix?")
            question.setObjectName("sectionTitle")
            layout.addWidget(question)
            grid = QGridLayout()
            grid.setHorizontalSpacing(12)
            grid.setVerticalSpacing(10)
            for index, (label, description) in enumerate(CATEGORIES):
                button = QPushButton(label)
                button.setObjectName("categoryButton")
                button.setMinimumHeight(46)
                button.setAccessibleName("Start a diagnosis for: " + label)
                button.clicked.connect(
                    lambda _checked=False, value=description, name=label:
                    self._choose_category(value, name))
                grid.addWidget(button, index // 2, index % 2)
            layout.addLayout(grid)
            describe = QLabel("Describe the problem")
            describe.setObjectName("sectionTitle")
            layout.addWidget(describe)
            self.issue = QLineEdit()
            self.issue.setPlaceholderText(
                "Example: my laptop has been slow since yesterday and the fan is loud")
            self.issue.setAccessibleName("Problem description")
            self.issue.returnPressed.connect(self._start)
            layout.addWidget(self.issue)
            start = QPushButton("Start diagnosis")
            start.setObjectName("primary")
            start.setMinimumHeight(44)
            start.clicked.connect(self._start)
            layout.addWidget(start)
            recent_title = QLabel("Recently saved reports")
            recent_title.setObjectName("sectionTitle")
            layout.addWidget(recent_title)
            self.recent = QListWidget()
            self.recent.setObjectName("panelList")
            self.recent.setAccessibleName("Recently saved reports")
            self.recent.itemDoubleClicked.connect(self._open_recent)
            layout.addWidget(self.recent, 1)
            self.status_note = QLabel("Preparing local model status...")
            self.status_note.setWordWrap(True)
            self.status_note.setObjectName("subtle")
            layout.addWidget(self.status_note)

        def _choose_category(self, description: str, name: str):
            if description:
                self.issue.setText(description)
                self.status_note.setText(f"Selected: {name}. Review the description, then start.")
            else:
                self.issue.clear()
                self.status_note.setText("Describe the problem in your own words, then start.")
            self.issue.setFocus()

        def _start(self):
            text = self.issue.text().strip()
            if not text:
                self.status_note.setText("Please describe the problem first.")
                return
            self.start_requested.emit(text)

        def _open_recent(self, item):
            report_id = item.data(Qt.UserRole)
            if report_id:
                self.open_report.emit(str(report_id))

        def set_recent(self, entries: list):
            self.recent.clear()
            for entry in entries[:8]:
                label = (f"{entry.created_at[:10]}  {entry.issue_summary}  "
                         f"[{entry.outcome or 'unknown'}]")
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, entry.report_id)
                self.recent.addItem(item)
            if not entries:
                item = QListWidgetItem("No saved reports yet. Saving is always explicit.")
                item.setFlags(Qt.NoItemFlags)
                self.recent.addItem(item)

        def set_status(self, view: dict):
            auth = view.get("authorization") or {}
            mode = auth.get("mode") or "employee"
            if mode == "technician":
                state = "verified" if auth.get("technician_authorized") else "NOT verified (read-only)"
                self.mode_value.setText("IT technician\nAuthorization: " + state)
            else:
                self.mode_value.setText("Employee")
            if view.get("ollama_available"):
                self.ollama_value.setText("Connected\nOllama " + str(view.get("ollama_version") or ""))
            else:
                self.ollama_value.setText("Not available\n" +
                                          str(view.get("ollama_error") or "start Ollama"))
            model = view.get("selected_model_name") or view.get("selected_model") or "none"
            installed = "installed" if view.get("selected_model_installed") else "not installed"
            managed = "approved by IT" if view.get("managed") and view.get("catalog_verified") \
                else "managed policy problem" if view.get("managed") else "standalone"
            self.model_value.setText(f"{model}\n{installed}; {managed}")
            note = []
            if view.get("model_error"):
                note.append("Model policy: " + view["model_error"])
            if view.get("error"):
                note.append(view["error"])
            resources = view.get("resources") or {}
            if resources.get("ram_available_gb") is not None:
                note.append(f"RAM available: {resources['ram_available_gb']} GB")
            if resources.get("gpus"):
                note.append("GPU: " + ", ".join(str(item) for item in resources["gpus"]))
            self.status_note.setText("  |  ".join(note) if note else "Ready.")


    class DiagnosisPage(QWidget):
        followup_requested = Signal(str)
        stop_requested = Signal()
        save_requested = Signal()
        export_requested = Signal()
        view_report_requested = Signal()
        home_requested = Signal()

        def __init__(self, parent=None):
            super().__init__(parent)
            self._running = False
            layout = QVBoxLayout(self)
            layout.setContentsMargins(28, 24, 28, 24)
            layout.setSpacing(12)
            top = QHBoxLayout()
            self.issue = QLabel("")
            self.issue.setObjectName("pageTitle")
            self.issue.setWordWrap(True)
            top.addWidget(self.issue, 1)
            home = QPushButton("Home")
            home.clicked.connect(self.home_requested)
            top.addWidget(home)
            layout.addLayout(top)
            self.status_label = QLabel("Starting...")
            self.status_label.setWordWrap(True)
            self.status_label.setObjectName("statusBanner")
            layout.addWidget(self.status_label)
            splitter = QSplitter(Qt.Horizontal)
            splitter.setHandleWidth(8)
            left = QWidget()
            left_layout = QVBoxLayout(left)
            left_layout.setContentsMargins(0, 0, 8, 0)
            left_layout.setSpacing(10)
            self.transcript = QPlainTextEdit()
            self.transcript.setReadOnly(True)
            self.transcript.setObjectName("transcript")
            transcript_font = QFont("DejaVu Sans Mono")
            transcript_font.setStyleHint(QFont.Monospace)
            transcript_font.setPointSize(10)
            self.transcript.setFont(transcript_font)
            self.transcript.setAccessibleName("Diagnostic conversation")
            left_layout.addWidget(self.transcript, 1)
            follow = QHBoxLayout()
            follow.setSpacing(8)
            self.followup = QLineEdit()
            self.followup.setPlaceholderText("Ask a follow-up question")
            self.followup.setAccessibleName("Follow-up question")
            self.followup.returnPressed.connect(self._send_followup)
            self.send = QPushButton("Send")
            self.send.clicked.connect(self._send_followup)
            follow.addWidget(self.followup, 1)
            follow.addWidget(self.send)
            left_layout.addLayout(follow)
            splitter.addWidget(left)
            right = QWidget()
            right_layout = QVBoxLayout(right)
            right_layout.setContentsMargins(8, 0, 0, 0)
            right_layout.setSpacing(10)
            checks_title = QLabel("Diagnostic progress")
            checks_title.setObjectName("sectionTitle")
            right_layout.addWidget(checks_title)
            self.checks = QTableWidget(0, 3)
            self.checks.setHorizontalHeaderLabels(["Check", "Status", "Time"])
            self.checks.horizontalHeader().setStretchLastSection(True)
            self.checks.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
            self.checks.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            self.checks.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
            self.checks.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.checks.setSelectionBehavior(QAbstractItemView.SelectRows)
            self.checks.setShowGrid(False)
            self.checks.verticalHeader().setVisible(False)
            self.checks.setAccessibleName("Diagnostic checks and their actual status")
            right_layout.addWidget(self.checks, 1)
            self.download = QProgressBar()
            self.download.setVisible(False)
            right_layout.addWidget(self.download)
            self.download_label = QLabel("")
            self.download_label.setWordWrap(True)
            self.download_label.setObjectName("subtle")
            right_layout.addWidget(self.download_label)
            buttons = QVBoxLayout()
            buttons.setSpacing(8)
            self.stop = QPushButton("Stop session")
            self.stop.setObjectName("danger")
            self.stop.clicked.connect(self._stop)
            self.view_report = QPushButton("View report")
            self.view_report.setObjectName("primary")
            self.view_report.clicked.connect(self.view_report_requested)
            self.view_report.setEnabled(False)
            self.save = QPushButton("Save report")
            self.save.clicked.connect(self.save_requested)
            self.save.setEnabled(False)
            self.export = QPushButton("Export support bundle")
            self.export.clicked.connect(self.export_requested)
            self.export.setEnabled(False)
            for button in (self.stop, self.view_report, self.save, self.export):
                buttons.addWidget(button)
            buttons.addStretch(1)
            right_layout.addLayout(buttons)
            splitter.addWidget(right)
            splitter.setSizes([650, 420])
            layout.addWidget(splitter, 1)
            self._check_rows = {}

        def begin(self, issue: str):
            self.issue.setText(issue)
            self.transcript.clear()
            self.checks.setRowCount(0)
            self._check_rows = {}
            self.status_label.setText("Checking this PC...")
            self.download.setVisible(False)
            self.download_label.clear()
            self._running = True
            self.stop.setEnabled(True)
            self.send.setEnabled(False)
            self.followup.setEnabled(False)
            self.view_report.setEnabled(False)
            self.save.setEnabled(False)
            self.export.setEnabled(False)

        def set_running(self, running: bool):
            self._running = running
            self.stop.setEnabled(running)
            self.send.setEnabled(not running)
            self.followup.setEnabled(not running)
            if not running:
                self.status_label.setText("Session stopped or finished.")

        def append_text(self, text: str):
            self.transcript.moveCursor(QTextCursor.End)
            self.transcript.insertPlainText(text)
            self.transcript.moveCursor(QTextCursor.End)

        def append_line(self, text: str):
            self.transcript.appendPlainText(text)

        def thinking_arrived(self, text: str = ""):
            """Show only a neutral activity status, never raw reasoning text."""
            if self._running:
                self.status_label.setText("Analyzing...")

        def set_status(self, text: str):
            self.status_label.setText(text)

        @staticmethod
        def _status_item(text: str, color: str) -> QTableWidgetItem:
            item = QTableWidgetItem(text)
            item.setForeground(QColor(color))
            font = item.font()
            font.setBold(True)
            item.setFont(font)
            return item

        def tool_started(self, display: str):
            row = self.checks.rowCount()
            self.checks.insertRow(row)
            self.checks.setItem(row, 0, QTableWidgetItem(display))
            dark = QApplication.instance().palette().window().color().lightness() < 128
            self.checks.setItem(
                row, 1, self._status_item("RUNNING", "#60a5fa" if dark else "#2563eb"))
            self.checks.setItem(row, 2, QTableWidgetItem(""))
            self._check_rows[display] = row
            self.checks.scrollToBottom()

        def tool_done(self, display: str, ok: bool, seconds: float,
                      declined: bool, output: str):
            row = self._check_rows.get(display)
            if row is None:
                row = self.checks.rowCount()
                self.checks.insertRow(row)
                self.checks.setItem(row, 0, QTableWidgetItem(display))
                self._check_rows[display] = row
            dark = QApplication.instance().palette().window().color().lightness() < 128
            if declined:
                status, color = "DECLINED", ("#fbbf24" if dark else "#b45309")
            elif ok:
                status, color = "COMPLETE", ("#4ade80" if dark else "#15803d")
            else:
                status, color = "FAILED", ("#f87171" if dark else "#b91c1c")
            self.checks.setItem(row, 1, self._status_item(status, color))
            self.checks.setItem(row, 2, QTableWidgetItem(f"{seconds:.2f}s"))
            if output:
                self.append_line("\n[check output: " + display + "]\n" + output)

        def set_report(self, report: dict):
            self.view_report.setEnabled(True)
            self.save.setEnabled(True)
            self.export.setEnabled(True)
            outcome = report.get("final_outcome") or "report ready"
            self.status_label.setText("Report ready: " + str(outcome))
            self.append_line("\nDiagnostic report ready. Use View report to review it.")

        def set_download(self, event: dict):
            self.download.setVisible(True)
            total = event.get("total") or 0
            completed = event.get("completed") or 0
            status = event.get("status") or "Working"
            if total:
                self.download.setRange(0, 100)
                self.download.setValue(min(100, int(100 * completed / total)))
                self.download_label.setText(
                    f"{status}: {_format_bytes(completed)} / {_format_bytes(total)}")
            else:
                self.download.setRange(0, 0)
                self.download_label.setText(str(status))

        def _send_followup(self):
            text = self.followup.text().strip()
            if not text:
                return
            self.followup.clear()
            self.followup_requested.emit(text)

        def _stop(self):
            self.status_label.setText("Stopping after the current bounded step...")
            self.stop_requested.emit()


    class HistoryPage(QWidget):
        def __init__(self, store, parent=None):
            super().__init__(parent)
            self.store = store
            self.current_report = None
            self.current_entry = None
            layout = QVBoxLayout(self)
            layout.setContentsMargins(28, 24, 28, 24)
            layout.setSpacing(12)
            title = QLabel("Troubleshooting history")
            title.setObjectName("pageTitle")
            layout.addWidget(title)
            self.storage = QLabel("")
            self.storage.setWordWrap(True)
            self.storage.setObjectName("subtle")
            layout.addWidget(self.storage)
            filters = QHBoxLayout()
            self.search = QLineEdit()
            self.search.setPlaceholderText("Search issue summaries or report id")
            self.search.setAccessibleName("Search reports")
            self.search.textChanged.connect(self._apply_filters)
            self.category = QComboBox()
            self.category.addItem("All categories", "")
            self.outcome = QComboBox()
            self.outcome.addItem("All results", "")
            self.mode = QComboBox()
            self.mode.addItem("All modes", "")
            self.mode.addItem("Employee", "employee")
            self.mode.addItem("Technician", "technician")
            self.os_filter = QComboBox()
            self.os_filter.addItem("All systems", "")
            filters.addWidget(self.search, 2)
            for combo in (self.category, self.outcome, self.mode, self.os_filter):
                combo.setAccessibleName("History filter")
                filters.addWidget(combo, 1)
            refresh = QPushButton("Refresh")
            refresh.clicked.connect(self.refresh)
            filters.addWidget(refresh)
            layout.addLayout(filters)
            date_row = QHBoxLayout()
            self.from_check = QCheckBox("From")
            self.from_date = QDateEdit(QDate.currentDate().addYears(-5))
            self.from_date.setCalendarPopup(True)
            self.from_date.setDisplayFormat("dd MMM yyyy")
            self.from_date.setEnabled(False)
            self.from_check.toggled.connect(self.from_date.setEnabled)
            self.from_check.toggled.connect(self._apply_filters)
            self.from_date.dateChanged.connect(self._apply_filters)
            self.to_check = QCheckBox("To")
            self.to_date = QDateEdit(QDate.currentDate())
            self.to_date.setCalendarPopup(True)
            self.to_date.setDisplayFormat("dd MMM yyyy")
            self.to_date.setEnabled(False)
            self.to_check.toggled.connect(self.to_date.setEnabled)
            self.to_check.toggled.connect(self._apply_filters)
            self.to_date.dateChanged.connect(self._apply_filters)
            clear_dates = QPushButton("Clear date filter")
            clear_dates.clicked.connect(self._clear_dates)
            for widget in (self.from_check, self.from_date,
                           self.to_check, self.to_date, clear_dates):
                date_row.addWidget(widget)
            date_row.addStretch(1)
            layout.addLayout(date_row)
            splitter = QSplitter(Qt.Vertical)
            self.table = QTableWidget(0, 7)
            self.table.setHorizontalHeaderLabels(
                ["Date", "Issue", "Category", "System", "Mode", "Result", "Report ID"])
            self.table.horizontalHeader().setStretchLastSection(True)
            self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
            self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.table.verticalHeader().setVisible(False)
            self.table.setShowGrid(False)
            self.table.itemSelectionChanged.connect(self._selection_changed)
            self.table.setAccessibleName("Saved reports")
            splitter.addWidget(self.table)
            self.detail = ReportPanel()
            splitter.addWidget(self.detail)
            splitter.setSizes([300, 450])
            layout.addWidget(splitter, 1)
            actions = QHBoxLayout()
            self.open_button = QPushButton("Open selected report")
            self.open_button.setObjectName("primary")
            self.open_button.clicked.connect(self._open_selected)
            self.export_button = QPushButton("Export selected")
            self.export_button.clicked.connect(self._export_selected)
            self.delete_button = QPushButton("Delete selected")
            self.delete_button.setObjectName("danger")
            self.delete_button.clicked.connect(self._delete_selected)
            self.clear_button = QPushButton("Clear all history")
            self.clear_button.setObjectName("danger")
            self.clear_button.clicked.connect(self._clear_all)
            for button in (self.open_button, self.export_button,
                           self.delete_button, self.clear_button):
                actions.addWidget(button)
            actions.addStretch(1)
            layout.addLayout(actions)
            self.entries = []

        def refresh(self):
            try:
                self.entries = self.store.refresh()
            except Exception as exc:
                QMessageBox.warning(self, "History", _friendly_error(exc))
                self.entries = []
            info = self.store.storage_info()
            self.storage.setText(
                f"{info['report_files']} saved report(s), {_format_bytes(info['total_bytes'])}. "
                f"Location: {info['directory']} (owner-only storage).")
            categories = sorted({entry.category for entry in self.entries if entry.category})
            outcomes = sorted({entry.outcome for entry in self.entries if entry.outcome})
            systems = sorted({entry.os_name for entry in self.entries if entry.os_name})
            self._fill_combo(self.category, "All categories", categories)
            self._fill_combo(self.outcome, "All results", outcomes)
            self._fill_combo(self.os_filter, "All systems", systems)
            self._apply_filters()

        @staticmethod
        def _fill_combo(combo, label: str, values: list):
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(label, "")
            for value in values:
                combo.addItem(str(value), str(value))
            index = combo.findData(current)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.blockSignals(False)

        def _clear_dates(self):
            self.from_check.setChecked(False)
            self.to_check.setChecked(False)
            self._apply_filters()

        def _apply_filters(self):
            entries = self.store.search(
                query=self.search.text(),
                category=self.category.currentData() or "",
                outcome=self.outcome.currentData() or "",
                mode=self.mode.currentData() or "",
                os_name=self.os_filter.currentData() or "",
                date_from=(self.from_date.date().toString("yyyy-MM-dd")
                           if self.from_check.isChecked() else ""),
                date_to=(self.to_date.date().toString("yyyy-MM-dd")
                         if self.to_check.isChecked() else ""),
            )
            self.table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                values = [entry.created_at[:10], entry.issue_summary, entry.category,
                          entry.os_name, entry.mode, entry.outcome, entry.report_id]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value or ""))
                    if column == 0:
                        item.setData(Qt.UserRole, entry.report_id)
                    self.table.setItem(row, column, item)
            if not entries:
                self.detail.title.setText("No reports match these filters")
                self.detail.outcome.setText("")
                self.detail.meta.setText("Saving a report is always an explicit action.")
                self.detail.employee.clear()
                self.detail.technician.clear()
                self.detail.findings.setRowCount(0)
                self.detail.evidence.clear()
                self.detail.actions.setRowCount(0)
            self._update_buttons()

        def _update_buttons(self):
            has_selection = self.table.currentRow() >= 0 and self.table.rowCount() > 0
            self.open_button.setEnabled(has_selection)
            self.export_button.setEnabled(has_selection)
            self.delete_button.setEnabled(has_selection)

        def selected_ids(self) -> list:
            ids = []
            for item in self.table.selectedItems():
                if item.column() == 0:
                    ids.append(str(item.data(Qt.UserRole) or ""))
            return sorted(set(item for item in ids if item))

        def _selection_changed(self):
            self._update_buttons()
            ids = self.selected_ids()
            if not ids:
                return
            entry = self.store.get_entry(ids[0])
            if entry is not None and not entry.valid:
                self.detail.title.setText("Compatibility warning")
                self.detail.outcome.setText("PRESERVED")
                self.detail.meta.setText(entry.path)
                self.detail.employee.setPlainText(
                    entry.error + "\n\nThe original file was not modified. "
                    "Open it with the pcaid version that created it, or export it "
                    "to IT exactly as it is.")
                self.detail.technician.clear()
                self.detail.warning.setText(entry.error)
                self.detail.warning.setVisible(True)

        def _open_selected(self):
            ids = self.selected_ids()
            if not ids:
                return
            self.open_report(ids[0])

        def open_report(self, report_id: str):
            try:
                report = self.store.load(report_id)
            except Exception as exc:
                QMessageBox.warning(self, "Open report", _friendly_error(exc))
                return
            warning = self.store.compatibility_warning(report) or ""
            self.detail.set_report(report, warning)
            self.current_report = report
            self.current_entry = self.store.get_entry(report_id)

        def _export_selected(self):
            ids = self.selected_ids()
            if not ids:
                return
            report_id = ids[0]
            try:
                preview = self.store.preview_export(report_id, "employee")
            except Exception as exc:
                QMessageBox.warning(self, "Export", _friendly_error(exc))
                return
            if not ExportDialog.ask(preview[0], self):
                return
            destination, _ = QFileDialog.getSaveFileName(
                self, "Save support bundle",
                str(Path.home() / f"pcaid-support-{report_id[:12]}.zip"),
                "ZIP archive (*.zip)")
            if not destination:
                return
            try:
                path = self.store.export(report_id, destination=destination,
                                         mode="employee", overwrite=True,
                                         preview=preview)
            except Exception as exc:
                QMessageBox.warning(self, "Export", _friendly_error(exc))
                return
            QMessageBox.information(self, "Support bundle",
                                    "Written locally:\n" + path +
                                    "\nNothing was uploaded.")

        def _delete_selected(self):
            ids = self.selected_ids()
            if not ids:
                return
            answer = QMessageBox.question(
                self, "Delete reports",
                f"Delete {len(ids)} selected report(s)? This cannot be undone. "
                "The pcaid diagnostic engine will not run.")
            if answer != QMessageBox.Yes:
                return
            try:
                deleted = self.store.delete(ids)
            except Exception as exc:
                QMessageBox.warning(self, "Delete", _friendly_error(exc))
                return
            self.refresh()
            QMessageBox.information(self, "History", f"Deleted {deleted} report(s).")

        def _clear_all(self):
            text, ok = QInputDialog.getText(
                self, "Clear all history",
                "This deletes every saved report in the report folder. Type DELETE to confirm:")
            if not ok or text.strip() != "DELETE":
                return
            try:
                deleted = self.store.clear(confirm=True)
            except Exception as exc:
                QMessageBox.warning(self, "Clear history", _friendly_error(exc))
                return
            self.refresh()
            QMessageBox.information(self, "History", f"Deleted {deleted} report(s).")


    class ModelsPage(QWidget):
        install_requested = Signal(str)
        refresh_requested = Signal()

        def __init__(self, parent=None):
            super().__init__(parent)
            self.view = {}
            layout = QVBoxLayout(self)
            layout.setContentsMargins(28, 24, 28, 24)
            layout.setSpacing(12)
            title = QLabel("Approved models")
            title.setObjectName("pageTitle")
            layout.addWidget(title)
            self.summary = QLabel("Checking model policy...")
            self.summary.setWordWrap(True)
            self.summary.setObjectName("subtle")
            layout.addWidget(self.summary)
            info = QHBoxLayout()
            self.source = QLabel("")
            self.catalog = QLabel("")
            self.checked = QLabel("")
            for widget in (self.source, self.catalog, self.checked):
                widget.setWordWrap(True)
                widget.setObjectName("card")
                info.addWidget(widget, 1)
            layout.addLayout(info)
            self.table = QTableWidget(0, 6)
            self.table.setHorizontalHeaderLabels(
                ["Model", "Tag", "Status", "Reason", "License", "Size"])
            self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            self.table.horizontalHeader().setStretchLastSection(True)
            self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
            self.table.verticalHeader().setVisible(False)
            self.table.setShowGrid(False)
            self.table.setAccessibleName("Approved and installed models")
            self.table.itemSelectionChanged.connect(self._selection)
            layout.addWidget(self.table, 1)
            self.detail = QLabel("")
            self.detail.setWordWrap(True)
            self.detail.setObjectName("subtle")
            layout.addWidget(self.detail)
            buttons = QHBoxLayout()
            buttons.setSpacing(8)
            self.install = QPushButton("Install selected approved model")
            self.install.setObjectName("primary")
            self.install.setEnabled(False)
            self.install.clicked.connect(self._install)
            refresh = QPushButton("Refresh")
            refresh.clicked.connect(self.refresh_requested)
            buttons.addWidget(self.install)
            buttons.addWidget(refresh)
            buttons.addStretch(1)
            layout.addLayout(buttons)
            self.progress = QProgressBar()
            self.progress.setVisible(False)
            layout.addWidget(self.progress)

        def set_status(self, view: dict):
            self.view = view or {}
            self.table.setRowCount(0)
            managed = self.view.get("managed")
            verified = self.view.get("catalog_verified")
            if managed and not verified:
                self.summary.setText(
                    "Organization-managed distribution is configured, but the catalog "
                    "could not be verified. Fail-closed: no model installation is allowed.")
            elif managed:
                if self.view.get("preinstallation_required") or \
                        self.view.get("endpoint_installation_allowed") is False:
                    self.summary.setText(
                        "This PC uses an administrator-managed model catalog. "
                        "Models must be preinstalled by IT; installation on this "
                        "endpoint is disabled by policy.")
                else:
                    self.summary.setText(
                        "This PC uses an administrator-managed model catalog. "
                        "Only approved models are shown. Employees cannot install "
                        "unapproved models.")
            else:
                self.summary.setText(
                    "Standalone mode: no administrator-managed model policy is installed. "
                    "The normal pcaid model selection and Ollama cache are used.")
            if self.view.get("error"):
                self.summary.setText(self.summary.text() + "\n\n" + self.view["error"])
            self.source.setText("Distribution source\n" +
                                str(self.view.get("source") or "Ollama on this PC"))
            self.catalog.setText("Catalog\n" +
                                 (str(self.view.get("catalog_version") or "not managed") +
                                  (" (verified)" if verified else "")))
            self.checked.setText("Last checked\n" + QDate.currentDate().toString("dd MMM yyyy"))
            models = self.view.get("models") or []
            self.table.setRowCount(len(models))
            for row, item in enumerate(models):
                values = [item.get("display_name"), item.get("tag"),
                          item.get("status"), item.get("reason"), item.get("license"),
                          _format_bytes(item.get("size_bytes"))]
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(str(value or ""))
                    if column == 0:
                        cell.setData(Qt.UserRole, item.get("id"))
                    self.table.setItem(row, column, cell)
            self.install.setEnabled(False)

        def _selection(self):
            rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
            if not rows:
                self.install.setEnabled(False)
                return
            row = rows[0].row()
            status_item = self.table.item(row, 2)
            status = status_item.text() if status_item else ""
            model_id = self.table.item(row, 0).data(Qt.UserRole) if self.table.item(row, 0) else ""
            managed = bool(self.view.get("managed")) and bool(self.view.get("catalog_verified"))
            allowed = self.view.get("endpoint_installation_allowed", True)
            status_reason = self.table.item(row, 3).text() if self.table.item(row, 3) else ""
            self.detail.setText(f"Status: {status}. {status_reason}")
            self.install.setEnabled(bool(managed and allowed and model_id
                                         and status == "available"))

        def _install(self):
            rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
            if not rows:
                return
            model_id = self.table.item(rows[0].row(), 0).data(Qt.UserRole)
            if model_id:
                self.install_requested.emit(str(model_id))

        def set_installing(self, text: str):
            self.progress.setVisible(True)
            self.progress.setRange(0, 0)
            self.detail.setText(text)

        def set_install_progress(self, event: dict):
            self.progress.setVisible(True)
            total = event.get("total") or 0
            completed = event.get("completed") or 0
            status = event.get("status") or "Installing"
            if total:
                self.progress.setRange(0, 100)
                self.progress.setValue(min(100, int(100 * completed / total)))
                self.detail.setText(
                    f"{status}: {_format_bytes(completed)} / {_format_bytes(total)}")
            else:
                self.progress.setRange(0, 0)
                self.detail.setText(str(status))

        def install_done(self, result: dict):
            self.progress.setVisible(False)
            self.detail.setText(result.get("message") or "Installation finished.")


    class SettingsPage(QWidget):
        settings_changed = Signal(dict)
        retention_requested = Signal(int)
        refresh_requested = Signal()
        open_path = Signal(str)

        def __init__(self, settings: dict, parent=None):
            super().__init__(parent)
            self.settings_data = dict(settings)
            layout = QVBoxLayout(self)
            layout.setContentsMargins(28, 24, 28, 24)
            layout.setSpacing(12)
            title = QLabel("Settings")
            title.setObjectName("pageTitle")
            layout.addWidget(title)
            form_box = QGroupBox("Application")
            form = QFormLayout(form_box)
            form.setContentsMargins(16, 16, 16, 16)
            form.setHorizontalSpacing(18)
            form.setVerticalSpacing(10)
            self.theme = QComboBox()
            self.theme.addItem("Follow system", "system")
            self.theme.addItem("Light", "light")
            self.theme.addItem("Dark", "dark")
            self.mode = QComboBox()
            self.mode.addItem("Employee", "employee")
            self.mode.addItem("IT technician", "technician")
            self.preference = QComboBox()
            self.preference.addItem("Automatic (largest comfortable model)", "auto")
            self.preference.addItem("Lightest model", "light")
            self.preference.addItem("Largest model that fits", "heavy")
            self.retention = QSpinBox()
            self.retention.setRange(0, 3650)
            self.retention.setSpecialValueText("Keep indefinitely")
            self.show_output = QCheckBox("Show raw check output in the diagnosis transcript")
            form.addRow("Theme", self.theme)
            form.addRow("Preferred mode", self.mode)
            form.addRow("Model preference (standalone)", self.preference)
            form.addRow("Report retention (days)", self.retention)
            form.addRow("", self.show_output)
            layout.addWidget(form_box)
            self.mode_status = QLabel("Checking mode authorization...")
            self.mode_status.setWordWrap(True)
            self.mode_status.setObjectName("subtle")
            layout.addWidget(self.mode_status)
            storage_box = QGroupBox("Reports and logs")
            storage_layout = QVBoxLayout(storage_box)
            self.storage = QLabel("")
            self.storage.setWordWrap(True)
            storage_layout.addWidget(self.storage)
            buttons = QHBoxLayout()
            buttons.setSpacing(8)
            open_reports = QPushButton("Open report folder")
            open_reports.clicked.connect(
                lambda: self.open_path.emit(str(Path.home() / ".pcaid" / "reports")))
            open_logs = QPushButton("Open log folder")
            open_logs.clicked.connect(
                lambda: self.open_path.emit(str(Path.home() / ".pcaid" / "logs")))
            self.apply_retention = QPushButton("Apply retention now")
            self.apply_retention.clicked.connect(self._retention)
            self.apply_policy_retention = QPushButton(
                "Apply administrator retention")
            self.apply_policy_retention.setEnabled(False)
            self.apply_policy_retention.clicked.connect(self._retention_policy)
            buttons.addWidget(open_reports)
            buttons.addWidget(open_logs)
            buttons.addWidget(self.apply_retention)
            buttons.addWidget(self.apply_policy_retention)
            buttons.addStretch(1)
            storage_layout.addLayout(buttons)
            self.policy_info = QLabel("No administrator retention policy is installed.")
            self.policy_info.setWordWrap(True)
            self.policy_info.setObjectName("subtle")
            storage_layout.addWidget(self.policy_info)
            layout.addWidget(storage_box)
            model_box = QGroupBox("Model and policy information")
            model_layout = QVBoxLayout(model_box)
            self.model_info = QLabel("")
            self.model_info.setWordWrap(True)
            model_layout.addWidget(self.model_info)
            layout.addWidget(model_box)
            save = QPushButton("Save settings")
            save.setObjectName("primary")
            save.clicked.connect(self._save)
            layout.addWidget(save)
            layout.addStretch(1)
            self._load_values()

        def _load_values(self):
            data = self.settings_data
            self.theme.setCurrentIndex(max(0, self.theme.findData(data.get("theme", "system"))))
            self.mode.setCurrentIndex(max(0, self.mode.findData(data.get("preferred_mode", "employee"))))
            self.preference.setCurrentIndex(max(0, self.preference.findData(
                data.get("model_preference", "auto"))))
            self.retention.setValue(int(data.get("report_retention_days") or 0))
            self.show_output.setChecked(bool(data.get("show_tool_output")))
            self.apply_retention.setEnabled(self.retention.value() > 0)

        def _save(self):
            data = dict(self.settings_data)
            data.update({
                "theme": self.theme.currentData(),
                "preferred_mode": self.mode.currentData(),
                "model_preference": self.preference.currentData(),
                "report_retention_days": self.retention.value(),
                "show_tool_output": self.show_output.isChecked(),
            })
            self.settings_data = data
            self.apply_retention.setEnabled(self.retention.value() > 0)
            self.settings_changed.emit(data)

        def _retention(self):
            days = self.retention.value()
            if days <= 0:
                return
            if QMessageBox.question(
                    self, "Apply retention",
                    f"Delete saved reports older than {days} days? This is explicit and "
                    "cannot be undone.") != QMessageBox.Yes:
                return
            self.retention_requested.emit(days)

        def _retention_policy(self):
            days = int(self.apply_policy_retention.property("retention_days") or 0)
            if days <= 0:
                return
            self.retention_requested.emit(days)

        def set_status(self, view: dict):
            auth = view.get("authorization") or {}
            mode = auth.get("mode") or "employee"
            if mode == "technician":
                state = "VERIFIED" if auth.get("technician_authorized") else "NOT VERIFIED"
                self.mode_status.setText(
                    f"Mode: IT TECHNICIAN\nAuthorization: {state}\n"
                    f"Permissions: "
                    f"{'extended read-only diagnostics' if not auth.get('allow_modifications') else 'approved modifications remain gated'}\n"
                    f"OS privileges: standard user; pcaid never elevates.\n"
                    f"Reason: {auth.get('reason') or ''}")
            else:
                self.mode_status.setText(
                    "Mode: EMPLOYEE\nAuthorization: not required\n"
                    "Permissions: read-only diagnostics; approved changes only.\n"
                    "OS privileges: standard user; pcaid never elevates.")
            model_view = view.get("model_view") or {}
            self.model_info.setText(
                f"Application version: {view.get('version', '')}\n"
                f"Selected model: {view.get('selected_model_name') or view.get('selected_model') or 'none'}\n"
                f"Model tier: {view.get('selected_model_tier') or 'not a listed tier'}\n"
                f"Managed distribution: {'yes' if model_view.get('managed') else 'no'}\n"
                f"Catalog: {model_view.get('catalog_version') or 'not managed'}"
                f"{' (verified)' if model_view.get('catalog_verified') else ''}\n"
                f"Distribution source: {model_view.get('source') or 'Ollama on this PC'}\n"
                f"Technician policy: {auth.get('policy_path') or 'not installed'}"
            )
            info = (view.get("history_info") or {})
            if info:
                self.storage.setText(
                    f"{info.get('report_files', 0)} saved report(s). Location: "
                    f"{info.get('directory')}.\nOwner-only storage: "
                    f"{'0700 directory / 0600 files' if os.name != 'nt' else 'Windows user ACL (best effort)'}.")
            policy = view.get("history_policy") or {}
            if policy.get("error"):
                self.policy_info.setText(
                    "Administrator retention policy: FAILED VALIDATION. "
                    + str(policy.get("error"))
                    + "\nNo automatic deletion is performed while the policy is invalid.")
                self.apply_policy_retention.setEnabled(False)
                self.apply_policy_retention.setProperty("retention_days", 0)
            elif policy.get("active"):
                days = int(policy.get("retention_days") or 0)
                auto = "on startup (established policy)" if policy.get("auto_apply") else \
                    "only after explicit confirmation"
                self.policy_info.setText(
                    f"Administrator retention policy: {days} day(s), applied {auto}.\n"
                    f"Policy: {policy.get('path') or 'protected path'}")
                self.apply_policy_retention.setProperty("retention_days", days)
                self.apply_policy_retention.setEnabled(days > 0)
            else:
                self.policy_info.setText(
                    "No administrator retention policy is installed. "
                    "Reports are kept until the user deletes them explicitly.")
                self.apply_policy_retention.setEnabled(False)
                self.apply_policy_retention.setProperty("retention_days", 0)

        def update_storage(self, info: dict):
            self.storage.setText(
                f"{info.get('report_files', 0)} saved report(s), "
                f"{_format_bytes(info.get('total_bytes'))}. Location: {info.get('directory')}.")
            self.apply_retention.setEnabled(self.retention.value() > 0)


    # ------------------------------------------------------------------
    # Main window
    # ------------------------------------------------------------------

    class MainWindow(QMainWindow):
        def __init__(self):
            super().__init__()
            from . import __version__
            from .history import HistoryStore
            from .user_settings import load_settings

            self.version = __version__
            self.settings = load_settings()
            self.history = HistoryStore()
            self.history_policy = None
            self._retention_checked = False
            self.current_report = None
            self.worker: Optional[DiagnosisWorker] = None
            self.status_worker: Optional[StatusWorker] = None
            self.install_worker: Optional[ModelInstallWorker] = None
            self.model_view = {}
            self.setWindowTitle("pcaid - local PC troubleshooting")
            self.resize(1180, 780)
            self.setMinimumSize(940, 640)

            central = QWidget()
            outer = QVBoxLayout(central)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)
            header = QFrame()
            header.setObjectName("header")
            header.setFixedHeight(64)
            header_layout = QHBoxLayout(header)
            header_layout.setContentsMargins(22, 0, 22, 0)
            header_layout.setSpacing(12)
            brand = QLabel("PCAID")
            brand.setObjectName("brand")
            header_layout.addWidget(brand)
            subtitle = QLabel("Local PC troubleshooting")
            subtitle.setObjectName("headerSubtle")
            header_layout.addWidget(subtitle)
            header_layout.addStretch(1)
            settings_button = QPushButton("Settings")
            settings_button.setObjectName("headerButton")
            settings_button.clicked.connect(lambda: self.navigate("settings"))
            header_layout.addWidget(settings_button)
            outer.addWidget(header)
            body = QHBoxLayout()
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(0)
            self.nav = QListWidget()
            self.nav.setObjectName("nav")
            self.nav.setFixedWidth(210)
            self.nav.setAccessibleName("Main navigation")
            for label in ("Home", "New Diagnosis", "History", "Reports", "Models", "Settings"):
                self.nav.addItem(label)
            self.nav.currentRowChanged.connect(self._nav_changed)
            body.addWidget(self.nav)
            self.stack = QStackedWidget()
            body.addWidget(self.stack, 1)
            outer.addLayout(body, 1)
            self.setCentralWidget(central)

            self.home = HomePage()
            self.diagnosis = DiagnosisPage()
            self.history_page = HistoryPage(self.history)
            self.report_page = QWidget()
            report_layout = QVBoxLayout(self.report_page)
            report_layout.setContentsMargins(28, 24, 28, 24)
            report_layout.setSpacing(12)
            report_title = QLabel("Reports")
            report_title.setObjectName("pageTitle")
            report_layout.addWidget(report_title)
            self.report_panel = ReportPanel()
            report_layout.addWidget(self.report_panel, 1)
            report_buttons = QHBoxLayout()
            report_buttons.setSpacing(8)
            self.report_save = QPushButton("Save report to history")
            self.report_save.setObjectName("primary")
            self.report_save.setEnabled(False)
            self.report_save.clicked.connect(self.save_report)
            self.report_export = QPushButton("Export support bundle")
            self.report_export.setEnabled(False)
            self.report_export.clicked.connect(self.export_report)
            report_buttons.addWidget(self.report_save)
            report_buttons.addWidget(self.report_export)
            report_buttons.addStretch(1)
            report_layout.addLayout(report_buttons)
            self.models_page = ModelsPage()
            self.settings_page = SettingsPage(self.settings)
            for page in (self.home, self.diagnosis, self.history_page, self.report_page,
                         self.models_page, self.settings_page):
                self.stack.addWidget(page)

            self.setStatusBar(QStatusBar())
            self.mode_status = QLabel("Employee mode")
            self.ai_status = QLabel("Local AI: checking")
            self.model_status = QLabel("Model: checking")
            self.ready_status = QLabel("Starting")
            for widget in (self.mode_status, self.ai_status,
                           self.model_status, self.ready_status):
                widget.setAccessibleName("Status: " + widget.text())
                self.statusBar().addPermanentWidget(widget)
            self.statusBar().addPermanentWidget(QLabel(""))  # spacing

            self.home.start_requested.connect(self.start_diagnosis)
            self.home.open_report.connect(self.open_report)
            self.diagnosis.followup_requested.connect(self.send_followup)
            self.diagnosis.stop_requested.connect(self.stop_diagnosis)
            self.diagnosis.save_requested.connect(self.save_report)
            self.diagnosis.export_requested.connect(self.export_report)
            self.diagnosis.view_report_requested.connect(lambda: self.navigate("reports"))
            self.diagnosis.home_requested.connect(lambda: self.navigate("home"))
            self.models_page.install_requested.connect(self.install_model)
            self.models_page.refresh_requested.connect(self.refresh_status)
            self.settings_page.settings_changed.connect(self.apply_settings)
            self.settings_page.retention_requested.connect(self.apply_retention)
            self.settings_page.refresh_requested.connect(self.refresh_status)
            self.settings_page.open_path.connect(self.open_path)

            self._install_shortcuts()
            self._refresh_history()
            self.navigate("home")
            QTimer.singleShot(100, self.refresh_status)

        def _install_shortcuts(self):
            for key, page in (("Ctrl+N", "diagnosis"), ("Ctrl+H", "history"),
                              ("Ctrl+R", "reports"), ("Ctrl+M", "models"),
                              ("Ctrl+,", "settings"), ("Ctrl+1", "home")):
                action = QAction(self)
                action.setShortcut(QKeySequence(key))
                action.triggered.connect(lambda _checked=False, target=page: self.navigate(target))
                self.addAction(action)

        def navigate(self, page: str):
            mapping = {"home": 0, "diagnosis": 1, "history": 2, "reports": 3,
                       "models": 4, "settings": 5}
            index = mapping.get(page, 0)
            self.nav.setCurrentRow(index)
            self.stack.setCurrentIndex(index)
            if page == "history":
                self.history_page.refresh()
            if page == "models":
                self.models_page.set_status(self.model_view)

        def _nav_changed(self, row: int):
            if row < 0:
                return
            self.stack.setCurrentIndex(row)
            if row == 2:
                self.history_page.refresh()
            if row == 4:
                self.models_page.set_status(self.model_view)

        # -- status ------------------------------------------------------

        def refresh_status(self):
            if self.status_worker is not None and self.status_worker.isRunning():
                return
            self.ready_status.setText("Checking")
            self.status_worker = StatusWorker(
                self.settings.get("preferred_mode", "employee"),
                self.settings.get("model_preference", "auto"))
            self.status_worker.ready.connect(self.status_ready)
            self.status_worker.finished.connect(self.status_worker.deleteLater)
            self.status_worker.start()

        def status_ready(self, view: dict):
            view = dict(view or {})
            view["version"] = self.version
            view["history_info"] = self.history.storage_info()
            try:
                from .history_policy import load_policy
                state = load_policy()
                self.history_policy = state
                view["history_policy"] = {
                    "active": state.active,
                    "error": state.error or "",
                    "path": state.path or "",
                    "retention_days": state.retention_days,
                    "auto_apply": state.auto_apply,
                    "reason": state.reason,
                }
            except Exception as exc:
                view["history_policy"] = {"active": False,
                                          "error": _friendly_error(exc)}
            self.model_view = view.get("model_view") or {}
            self.home.set_status(view)
            self.models_page.set_status(self.model_view)
            self.settings_page.set_status(view)
            auth = view.get("authorization") or {}
            mode = auth.get("mode") or "employee"
            if mode == "technician":
                suffix = "verified" if auth.get("technician_authorized") else "not verified"
                self.mode_status.setText("IT technician (" + suffix + ")")
            else:
                self.mode_status.setText("Employee mode")
            if view.get("ollama_available"):
                self.ai_status.setText("Local AI: Ollama " + str(view.get("ollama_version") or ""))
            else:
                self.ai_status.setText("Local AI: unavailable")
            self.model_status.setText("Model: " + str(
                view.get("selected_model_name") or view.get("selected_model") or "none"))
            self.ready_status.setText("Ready" if view.get("ok") else "Needs attention")
            self._refresh_history()
            self._apply_admin_retention_once()
            self.status_worker = None

        def _refresh_history(self):
            try:
                entries = self.history.refresh()
            except Exception:
                entries = []
            self.home.set_recent(entries)
            try:
                self.settings_page.update_storage(self.history.storage_info())
            except Exception:
                pass

        def _apply_admin_retention_once(self):
            """Apply a protected auto_apply policy once per app start.

            A present but invalid policy never deletes anything. If auto_apply
            is false (the default), only the explicit button applies retention.
            """
            if self._retention_checked:
                return
            self._retention_checked = True
            state = self.history_policy
            if state is None or not getattr(state, "active", False) \
                    or getattr(state, "error", None):
                return
            if not getattr(state, "auto_apply", False):
                return
            days = int(getattr(state, "retention_days", 0) or 0)
            if days <= 0:
                return
            try:
                candidates = self.history.retention_candidates(days)
                if not candidates:
                    return
                deleted = self.history.apply_retention(days, confirm=True)
                self.ready_status.setText(
                    f"Retention policy applied: {deleted} report(s) expired")
                self._refresh_history()
            except Exception as exc:
                self.ready_status.setText("Retention policy failed: " + _friendly_error(exc))

        # -- diagnosis ---------------------------------------------------

        def start_diagnosis(self, issue: str):
            if self.worker is not None and self.worker.isRunning():
                QMessageBox.information(self, "pcaid", "A diagnostic session is already running.")
                return
            view = self.model_view or {}
            auth = view.get("authorization") or {}
            requested = None
            allowed_tags = None
            if view.get("managed"):
                if not view.get("catalog_verified"):
                    QMessageBox.warning(
                        self, "Managed model policy",
                        "The administrator-managed model catalog could not be verified. "
                        "Starting a diagnosis is blocked until IT fixes the policy or catalog.")
                    return
                installed = [item for item in (view.get("models") or [])
                             if item.get("status") == "installed"]
                if not installed:
                    QMessageBox.warning(
                        self, "Approved model required",
                        "No approved model is installed on this PC. Open Models to install "
                        "an approved model, or ask IT to preinstall one.")
                    self.navigate("models")
                    return
                requested = installed[0]["tag"]
                allowed_tags = {item["tag"] for item in installed}
            config = {
                "issue": issue,
                "mode": auth.get("mode") or self.settings.get("preferred_mode", "employee"),
                "technician_policy": None,
                "requested_model": requested,
                "allowed_model_tags": allowed_tags,
                "preference": self.settings.get("model_preference", "auto"),
                "profile": view.get("profile"),
                "allow_changes": True,  # every actual change still needs approval
                "show_tool_output": bool(self.settings.get("show_tool_output")),
                "check_network": False,
            }
            self.diagnosis.begin(issue)
            self.worker = DiagnosisWorker(config)
            worker = self.worker
            self._wire_diagnosis_worker(worker)
            self.navigate("diagnosis")
            self.ready_status.setText("Diagnosing")
            worker.start()

        def _wire_diagnosis_worker(self, worker):
            """Connect one worker's signals to the diagnosis presentation."""
            worker.status.connect(self.diagnosis.set_status)
            worker.text.connect(self.diagnosis.append_text)
            # Thinking is internal: show an activity label, not the text.
            worker.thinking.connect(self.diagnosis.thinking_arrived)
            worker.tool_started.connect(self.diagnosis.tool_started)
            worker.tool_done.connect(self.diagnosis.tool_done)
            worker.notice.connect(lambda text: self.diagnosis.append_line("\n" + text))
            worker.question.connect(self._ask_question)
            worker.approval.connect(self._ask_approval)
            worker.report_ready.connect(self._report_ready)
            worker.turn_finished.connect(self._turn_finished)
            worker.failed.connect(self._diagnosis_failed)
            worker.stopped.connect(lambda: self.diagnosis.append_line(
                "\n[Session stopped safely. No new action was started.]"))
            worker.finished.connect(self._diagnosis_finished)
            worker.download.connect(self.diagnosis.set_download)

        def send_followup(self, text: str):
            if self.worker is None:
                return
            self.diagnosis.append_line("\nYOU\n" + text)
            self.worker.submit(text)

        def stop_diagnosis(self):
            if self.worker is not None:
                self.worker.stop()

        def _ask_question(self, question: str, options: list):
            if self.worker is None:
                return
            answer = AskDialog.ask(question, options, self)
            self.worker.answer_question(answer)

        def _ask_approval(self, preview: str):
            if self.worker is None:
                return
            approved = ApprovalDialog.ask(preview, self)
            self.worker.answer_approval(approved)

        def _report_ready(self, report: dict):
            self.current_report = report
            self.diagnosis.set_report(report)
            self.report_panel.set_report(report)
            self.report_save.setEnabled(True)
            self.report_export.setEnabled(True)

        def _turn_finished(self):
            self.diagnosis.set_running(False)
            self.ready_status.setText("Ready")

        def _diagnosis_failed(self, message: str, detail: str):
            self.diagnosis.append_line("\nERROR\n" + message)
            if detail:
                self.diagnosis.append_line("\nTechnical detail (technician mode):\n" + detail)
            self.diagnosis.set_status("Session failed: " + message)
            self.ready_status.setText("Error")

        def _diagnosis_finished(self):
            self.diagnosis.set_running(False)
            self.worker = None
            self.ready_status.setText("Ready")
            self._refresh_history()

        # -- reports -----------------------------------------------------

        def save_report(self):
            if not self.current_report:
                QMessageBox.information(self, "Save report", "No report is available yet.")
                return
            try:
                from .services import save_report_to_history
                path = save_report_to_history(self.current_report)
            except Exception as exc:
                QMessageBox.warning(self, "Save report", _friendly_error(exc))
                return
            self._refresh_history()
            QMessageBox.information(
                self, "Report saved",
                "Saved locally with owner-only permissions:\n" + path +
                "\nIt is not uploaded and does not include the full conversation.")

        def export_report(self):
            report = self.current_report
            if not report:
                QMessageBox.information(self, "Export", "No report is available yet.")
                return
            try:
                from .services import export_preview, write_support_bundle
                preview = export_preview(report, report.get("mode") or "employee")
            except Exception as exc:
                QMessageBox.warning(self, "Export", _friendly_error(exc))
                return
            if not ExportDialog.ask(preview[0], self):
                return
            destination, _ = QFileDialog.getSaveFileName(
                self, "Save support bundle",
                str(Path.home() / f"pcaid-support-{str(report.get('report_id'))[:12]}.zip"),
                "ZIP archive (*.zip)")
            if not destination:
                return
            try:
                path = write_support_bundle(
                    report, report.get("mode") or "employee",
                    destination=destination, overwrite=True, preview=preview)
            except Exception as exc:
                QMessageBox.warning(self, "Export", _friendly_error(exc))
                return
            QMessageBox.information(self, "Support bundle",
                                    "Written locally:\n" + path + "\nNothing was uploaded.")

        def open_report(self, report_id: str):
            self.navigate("history")
            self.history_page.open_report(report_id)

        # -- models ------------------------------------------------------

        def install_model(self, model_id: str):
            if self.install_worker is not None and self.install_worker.isRunning():
                QMessageBox.information(self, "Models", "An installation is already running.")
                return
            if not self.model_view.get("managed") or not self.model_view.get("catalog_verified"):
                QMessageBox.warning(self, "Models", "No verified managed model catalog is active.")
                return
            if (self.model_view.get("preinstallation_required")
                    or self.model_view.get("endpoint_installation_allowed") is False):
                QMessageBox.warning(
                    self, "Models",
                    "The managed policy requires IT preinstallation; installation on "
                    "this endpoint is disabled.")
                return
            self.models_page.set_installing(f"Installing approved model {model_id}...")
            self.install_worker = ModelInstallWorker(model_id)
            self.install_worker.progress.connect(self.models_page.set_installing)
            self.install_worker.bytes_progress.connect(
                self.models_page.set_install_progress)
            self.install_worker.finished_ok.connect(self._install_done)
            self.install_worker.failed.connect(self._install_failed)
            self.install_worker.finished.connect(self.install_worker.deleteLater)
            self.install_worker.start()

        def _install_done(self, result: dict):
            self.models_page.install_done(result)
            self.install_worker = None
            self.refresh_status()
            QMessageBox.information(self, "Model installed",
                                    result.get("message") or "Installation finished.")

        def _install_failed(self, message: str):
            self.models_page.progress.setVisible(False)
            self.models_page.detail.setText("Installation failed: " + message)
            self.install_worker = None
            QMessageBox.warning(self, "Model installation failed", message)

        # -- settings ----------------------------------------------------

        def apply_settings(self, data: dict):
            self.settings = dict(data)
            try:
                from .user_settings import save_settings
                save_settings(self.settings)
            except Exception as exc:
                QMessageBox.warning(self, "Settings", _friendly_error(exc))
            if QT_AVAILABLE:
                apply_theme(QApplication.instance(), self.settings.get("theme", "system"))
            self.refresh_status()

        def apply_retention(self, days: int):
            try:
                count = len(self.history.retention_candidates(days))
                if count == 0:
                    QMessageBox.information(self, "Retention", "No reports are old enough.")
                    return
                if QMessageBox.question(
                        self, "Apply retention",
                        f"Delete {count} report(s) older than {days} days?") != QMessageBox.Yes:
                    return
                deleted = self.history.apply_retention(days, confirm=True)
            except Exception as exc:
                QMessageBox.warning(self, "Retention", _friendly_error(exc))
                return
            self._refresh_history()
            self.history_page.refresh()
            QMessageBox.information(self, "Retention", f"Deleted {deleted} report(s).")

        def open_path(self, path: str):
            target = Path(path).expanduser()
            if not target.exists():
                try:
                    target.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

        # -- shutdown ----------------------------------------------------

        def closeEvent(self, event):
            if self.worker is not None and self.worker.isRunning():
                answer = QMessageBox.question(
                    self, "Stop the active session?",
                    "A diagnostic session is active. Stop it safely and close pcaid?")
                if answer != QMessageBox.Yes:
                    event.ignore()
                    return
                self.worker.stop()
                if not self.worker.wait(10000):
                    QMessageBox.warning(
                        self, "Still stopping",
                        "A bounded check is still finishing. pcaid will not force-kill it. "
                        "Wait a moment and close again.")
                    event.ignore()
                    return
            if self.status_worker is not None and self.status_worker.isRunning():
                self.status_worker.wait(3000)
            if self.install_worker is not None and self.install_worker.isRunning():
                self.install_worker.wait(3000)
            event.accept()


    def _theme_stylesheet(dark: bool) -> str:
        """Shared, restrained QSS for the light and dark palettes."""
        if dark:
            colors = {
                "window": "#171a1f", "base": "#101216", "surface": "#1c2026",
                "elevated": "#252a31", "hover": "#2d343d", "border": "#2b3037",
                "border_strong": "#3a414a", "text": "#e7e9ec", "muted": "#aab1bb",
                "subtle": "#8f98a3", "accent": "#2f6f9f", "accent_hover": "#3b82b8",
                "accent_soft": "#25313d", "hero": "#1a2430", "hero_border": "#2b3a4a",
                "banner": "#1d2a35", "banner_border": "#2c4355", "banner_accent": "#60a5fa",
                "danger": "#b91c1c", "danger_hover": "#dc2626", "danger_text": "#ff8a8a",
                "warning": "#ffb86b", "selection": "#2f5373", "selection_text": "#ffffff",
                "disabled": "#747b85", "nav": "#12151a", "field": "#15191f",
            }
        else:
            colors = {
                "window": "#f6f7f9", "base": "#ffffff", "surface": "#ffffff",
                "elevated": "#f7f8fa", "hover": "#e9edf2", "border": "#d7dce2",
                "border_strong": "#b9c1ca", "text": "#1f2933", "muted": "#5d6570",
                "subtle": "#6f7883", "accent": "#2f6f9f", "accent_hover": "#255d86",
                "accent_soft": "#dbe5ee", "hero": "#eef5fb", "hero_border": "#cfe0ee",
                "banner": "#eef5fb", "banner_border": "#c7dceb", "banner_accent": "#2f6f9f",
                "danger": "#b91c1c", "danger_hover": "#991b1b", "danger_text": "#991b1b",
                "warning": "#9a5b00", "selection": "#cfe0ee", "selection_text": "#17202a",
                "disabled": "#9aa1aa", "nav": "#eef1f4", "field": "#ffffff",
            }
        c = colors
        return f"""
            QWidget {{ font-size: 14px; }}
            QMainWindow, QDialog {{ background: {c['window']}; }}
            QFrame#header {{
                background: {c['base']};
                border-bottom: 1px solid {c['border']};
            }}
            QLabel#brand {{
                font-size: 20px; font-weight: 700; letter-spacing: 2px;
                color: {c['accent']};
            }}
            QLabel#headerSubtle {{ color: {c['muted']}; }}
            QPushButton#headerButton {{ padding: 6px 12px; }}
            QLabel#heroTitle {{ font-size: 26px; font-weight: 650; color: {c['text']}; }}
            QLabel#heroSubtle {{ color: {c['muted']}; font-size: 14px; }}
            QLabel#pageTitle {{ font-size: 21px; font-weight: 650; color: {c['text']}; }}
            QLabel#sectionTitle {{
                font-size: 15px; font-weight: 600; color: {c['text']};
                margin-top: 4px;
            }}
            QLabel#dialogTitle {{ font-size: 17px; font-weight: 650; color: {c['text']}; }}
            QLabel#subtle {{ color: {c['muted']}; }}
            QLabel#cardCaption {{
                color: {c['subtle']}; font-size: 11px; font-weight: 600;
                letter-spacing: 1px;
            }}
            QLabel#cardValue {{ color: {c['text']}; font-weight: 600; }}
            QLabel#warning {{ color: {c['warning']}; }}
            QLabel#badge {{
                background: {c['accent_soft']}; color: {c['text']};
                padding: 4px 10px; border-radius: 4px; font-weight: 600;
            }}
            QLabel#statusBanner {{
                background: {c['banner']};
                border: 1px solid {c['banner_border']};
                border-left: 3px solid {c['banner_accent']};
                border-radius: 6px;
                padding: 9px 12px;
                color: {c['text']};
            }}
            QFrame#hero {{
                background: {c['hero']};
                border: 1px solid {c['hero_border']};
                border-radius: 10px;
            }}
            QFrame#card {{
                background: {c['surface']};
                border: 1px solid {c['border']};
                border-radius: 8px;
            }}
            QListWidget#nav {{
                background: {c['nav']};
                border: none;
                border-right: 1px solid {c['border']};
                padding-top: 10px;
                outline: 0;
            }}
            QListWidget#nav::item {{
                padding: 11px 16px; margin: 2px 8px; border-radius: 6px;
                color: {c['text']};
            }}
            QListWidget#nav::item:hover {{ background: {c['hover']}; }}
            QListWidget#nav::item:selected {{
                background: {c['accent_soft']};
                color: {c['selection_text']};
                font-weight: 600;
            }}
            QListWidget#panelList {{
                border: 1px solid {c['border']};
                border-radius: 8px;
                background: {c['base']};
                padding: 4px;
            }}
            QListWidget#panelList::item {{ padding: 7px 8px; border-radius: 4px; }}
            QListWidget#panelList::item:hover {{ background: {c['hover']}; }}
            QPushButton {{
                padding: 6px 14px;
                min-height: 18px;
                border: 1px solid {c['border_strong']};
                border-radius: 6px;
                background: {c['elevated']};
                color: {c['text']};
            }}
            QPushButton:hover {{ background: {c['hover']}; }}
            QPushButton:pressed {{ background: {c['accent_soft']}; }}
            QPushButton:focus {{ border: 1px solid {c['accent']}; }}
            QPushButton:disabled {{
                color: {c['disabled']};
                border-color: {c['border']};
                background: {c['surface']};
            }}
            QPushButton#primary {{
                background: {c['accent']};
                border-color: {c['accent']};
                color: #ffffff;
                font-weight: 600;
            }}
            QPushButton#primary:hover {{
                background: {c['accent_hover']};
                border-color: {c['accent_hover']};
            }}
            QPushButton#primary:disabled {{
                background: {c['accent_soft']};
                border-color: {c['border']};
                color: {c['disabled']};
            }}
            QPushButton#danger {{
                color: {c['danger_text']};
                border-color: {c['danger']};
                background: transparent;
                font-weight: 600;
            }}
            QPushButton#danger:hover {{
                background: {c['danger']};
                border-color: {c['danger_hover']};
                color: #ffffff;
            }}
            QPushButton#danger:disabled {{ color: {c['disabled']}; border-color: {c['border']}; }}
            QPushButton#categoryButton {{
                text-align: left;
                padding: 10px 14px;
                background: {c['surface']};
                border-color: {c['border']};
                font-weight: 500;
            }}
            QPushButton#categoryButton:hover {{
                background: {c['hover']};
                border-color: {c['accent']};
            }}
            QPushButton#optionButton {{
                text-align: left;
                padding: 9px 14px;
            }}
            QLineEdit, QComboBox, QSpinBox, QDateEdit {{
                background: {c['field']};
                color: {c['text']};
                border: 1px solid {c['border_strong']};
                border-radius: 6px;
                padding: 6px 9px;
                selection-background-color: {c['selection']};
                selection-color: {c['selection_text']};
            }}
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDateEdit:focus {{
                border: 1px solid {c['accent']};
            }}
            QPlainTextEdit, QTextBrowser, QTableWidget, QTreeWidget, QListWidget {{
                background: {c['base']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 6px;
                selection-background-color: {c['selection']};
                selection-color: {c['selection_text']};
            }}
            QPlainTextEdit#transcript {{
                padding: 10px;
                font-size: 14px;
            }}
            QTableWidget::item {{ padding: 6px 8px; }}
            QTableWidget::item:selected, QTreeWidget::item:selected,
            QListWidget::item:selected {{
                background: {c['selection']};
                color: {c['selection_text']};
            }}
            QHeaderView::section {{
                background: {c['surface']};
                color: {c['muted']};
                border: none;
                border-bottom: 1px solid {c['border']};
                padding: 7px 8px;
                font-weight: 600;
            }}
            QTabWidget::pane {{
                border: 1px solid {c['border']};
                border-radius: 6px;
                background: {c['base']};
            }}
            QTabBar::tab {{
                padding: 7px 14px;
                margin-right: 2px;
                border: 1px solid transparent;
                border-bottom: 2px solid transparent;
                background: transparent;
                color: {c['muted']};
            }}
            QTabBar::tab:hover {{ color: {c['text']}; }}
            QTabBar::tab:selected {{
                color: {c['accent']};
                border-bottom: 2px solid {c['accent']};
                font-weight: 600;
            }}
            QGroupBox {{
                border: 1px solid {c['border']};
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 8px;
                font-weight: 600;
                color: {c['text']};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 12px;
                padding: 0 5px;
            }}
            QSplitter::handle {{ background: {c['border']}; }}
            QProgressBar {{
                border: 1px solid {c['border']};
                border-radius: 5px;
                background: {c['base']};
                text-align: center;
                color: {c['text']};
            }}
            QProgressBar::chunk {{ background: {c['accent']}; border-radius: 4px; }}
            QStatusBar {{
                background: {c['base']};
                border-top: 1px solid {c['border']};
                color: {c['muted']};
            }}
            QStatusBar QLabel {{ color: {c['muted']}; padding: 0 6px; }}
            QToolTip {{
                background: {c['elevated']};
                color: {c['text']};
                border: 1px solid {c['border_strong']};
                padding: 4px;
            }}
        """

    def apply_theme(app, theme: str):
        """A restrained neutral theme; status always has a text label, not just colour."""
        from PySide6.QtWidgets import QStyleFactory
        app.setStyle(QStyleFactory.create("Fusion"))
        dark = theme == "dark"
        if dark:
            palette = QPalette()
            palette.setColor(QPalette.Window, QColor("#171a1f"))
            palette.setColor(QPalette.WindowText, QColor("#e7e9ec"))
            palette.setColor(QPalette.Base, QColor("#101216"))
            palette.setColor(QPalette.AlternateBase, QColor("#1c2026"))
            palette.setColor(QPalette.ToolTipBase, QColor("#20242a"))
            palette.setColor(QPalette.ToolTipText, QColor("#e7e9ec"))
            palette.setColor(QPalette.Text, QColor("#e7e9ec"))
            palette.setColor(QPalette.Button, QColor("#252a31"))
            palette.setColor(QPalette.ButtonText, QColor("#e7e9ec"))
            palette.setColor(QPalette.BrightText, QColor("#ff6b6b"))
            palette.setColor(QPalette.Highlight, QColor("#2f6f9f"))
            palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
            palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#8a9099"))
            palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#8a9099"))
            app.setPalette(palette)
        else:
            app.setPalette(app.style().standardPalette())
        app.setStyleSheet(_theme_stylesheet(dark))


    def main(argv=None) -> int:
        arguments = list(sys.argv[1:] if argv is None else argv)
        if any(flag in arguments for flag in ("-h", "--help")):
            _print_usage()
            return 0
        if "--version" in arguments:
            from . import __version__
            print(f"pcaid-gui {__version__}")
            return 0
        unknown = [flag for flag in arguments if flag not in ("--",)]
        if unknown:
            print(f"pcaid-gui: unrecognised argument: {unknown[0]}", file=sys.stderr)
            _print_usage()
            return 2
        problem = _qt_platform_problem()
        if problem:
            print(problem, file=sys.stderr)
            return 1
        from .user_settings import load_settings
        app = QApplication(list(sys.argv if argv is None else argv))
        app.setApplicationName("pcaid")
        app.setApplicationDisplayName("pcaid")
        settings = load_settings()
        apply_theme(app, settings.get("theme", "system"))
        window = MainWindow()
        window.show()
        return app.exec()

else:  # PySide6 is not installed

    def main(argv=None) -> int:
        arguments = list(sys.argv[1:] if argv is None else argv)
        if any(flag in arguments for flag in ("-h", "--help")):
            _print_usage()
            print("\nPySide6 is not installed in this environment.", file=sys.stderr)
            return 0
        if "--version" in arguments:
            from . import __version__
            print(f"pcaid-gui {__version__} (PySide6 not installed)")
            return 0
        print(
            "The pcaid desktop interface requires the optional PySide6 package.\n\n"
            "Install it with:\n"
            "  python -m pip install \"pcaid[gui]\"\n"
            "or, from this repository:\n"
            "  python -m pip install PySide6\n\n"
            "The terminal interface works without it:\n"
            "  python -m pcaid \"describe the problem\"",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
