"""
logbook.py - a readable record of everything the assistant did.

Two files per session in the log folder:
  * session-<date>-<time>.log   - one line per event, meant for a human
  * session-<date>-<time>.jsonl - the same events as JSON, for later analysis

The log contains tool names, arguments, results sizes, timings and permission
decisions. It never contains a full tool result (those can hold private data),
and every string passes through privacy.sanitize() before it is written.

The default folder is ~/.pcaid/logs. `--log-dir` changes it. If the folder
cannot be created, logging quietly turns itself off instead of stopping the
chat.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from .privacy import redact_value, sanitize

DEFAULT_RETENTION_DAYS = 30
DEFAULT_MAX_SESSIONS = 50
MAX_FIELD_CHARS = 500
# These keys are never written in full. The point is that a future caller
# cannot accidentally put a prompt or a raw tool result into the log.
_CONTENT_KEYS = {"prompt", "messages", "content", "output", "raw", "raw_output",
                 "tool_output", "tool_result", "model_output", "answer", "text",
                 "question", "question_text", "system_prompt"}


def _private_file(path: Path) -> None:
    """Best-effort restrictive permissions for a log file (0600)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _private_dir(path: Path) -> None:
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _apply_retention(folder: Path, days: int, max_sessions: int) -> None:
    """Delete old pcaid session logs only. Never touches other files."""
    cutoff = time.time() - max(1, days) * 86400
    try:
        logs = [path for path in folder.glob("session-*.log")
                if path.is_file() and not path.is_symlink()]
    except OSError:
        return
    entries = []
    for path in logs:
        try:
            entries.append((path, path.stat().st_mtime))
        except OSError:
            continue
    entries.sort(key=lambda item: item[1], reverse=True)
    keep = {path.stem for path, _ in entries[:max(0, max_sessions)]}
    for path, mtime in entries:
        if path.stem in keep and mtime >= cutoff:
            continue
        for suffix in (".log", ".jsonl"):
            try:
                (folder / (path.stem + suffix)).unlink()
            except OSError:
                pass


class LogBook:
    def __init__(self, directory: Optional[str] = None, enabled: bool = True,
                 retention_days: int = DEFAULT_RETENTION_DAYS,
                 max_sessions: int = DEFAULT_MAX_SESSIONS):
        self.path: Optional[Path] = None
        self.json_path: Optional[Path] = None
        self._handle = None
        self._json_handle = None
        if not enabled:
            return

        folder = Path(directory).expanduser() if directory else Path.home() / ".pcaid" / "logs"
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            _private_dir(folder)
            _apply_retention(folder, retention_days, max_sessions)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            base = folder / f"session-{stamp}-{os.getpid()}"
            self._handle = open(str(base) + ".log", "a", encoding="utf-8", errors="replace")
            self._json_handle = open(str(base) + ".jsonl", "a", encoding="utf-8", errors="replace")
            self.path = Path(str(base) + ".log")
            self.json_path = Path(str(base) + ".jsonl")
            _private_file(self.path)
            _private_file(self.json_path)
        except OSError:
            for handle in (self._handle, self._json_handle):
                if handle is not None:
                    try:
                        handle.close()
                    except OSError:
                        pass
            self._handle = None
            self._json_handle = None

    @property
    def enabled(self) -> bool:
        return self._handle is not None

    @staticmethod
    def _prepare_field(key: str, value):
        if key in _CONTENT_KEYS:
            length = len(str(value)) if value is not None else 0
            return f"[{length} chars omitted]"
        safe = redact_value(value)
        if isinstance(safe, str) and len(safe) > MAX_FIELD_CHARS:
            return safe[: MAX_FIELD_CHARS - 1] + "…"
        return safe

    def event(self, kind: str, **fields) -> None:
        if not self.enabled:
            return
        safe = {key: self._prepare_field(key, value) for key, value in fields.items()}
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        detail = " ".join(f"{key}={value}" for key, value in safe.items())
        line = f"{stamp} [{kind}] {detail}".rstrip()
        record = {"time": time.time(), "kind": kind, **safe}
        try:
            self._handle.write(line + "\n")
            self._handle.flush()
            self._json_handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self._json_handle.flush()
        except (OSError, ValueError):
            pass  # never let logging break the chat

    def close(self) -> None:
        for handle in (self._handle, self._json_handle):
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
        self._handle = None
        self._json_handle = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


def short_path(path: Optional[Path]) -> str:
    if path is None:
        return "not saved"
    try:
        return str(path)
    except Exception:
        return "not saved"
