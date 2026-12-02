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


class LogBook:
    def __init__(self, directory: Optional[str] = None, enabled: bool = True):
        self.path: Optional[Path] = None
        self.json_path: Optional[Path] = None
        self._handle = None
        self._json_handle = None
        if not enabled:
            return

        folder = Path(directory).expanduser() if directory else Path.home() / ".pcaid" / "logs"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            base = folder / f"session-{stamp}-{os.getpid()}"
            self._handle = open(str(base) + ".log", "a", encoding="utf-8", errors="replace")
            self._json_handle = open(str(base) + ".jsonl", "a", encoding="utf-8", errors="replace")
            self.path = Path(str(base) + ".log")
            self.json_path = Path(str(base) + ".jsonl")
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

    def event(self, kind: str, **fields) -> None:
        if not self.enabled:
            return
        safe = {key: redact_value(value) for key, value in fields.items()}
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
