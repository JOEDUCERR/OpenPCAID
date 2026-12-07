"""
history.py - browsing saved diagnostic reports.

Phase 2 already stores validated report snapshots as
``~/.pcaid/reports/report-<id>.json`` with owner-only permissions.  Phase 3
does not create a second report store: the history browser reads those files
and keeps only a small metadata index beside them.

Design rules:
  * A report file is the source of truth. The index is a cache and is rebuilt
    from the files whenever it is missing, corrupt or inconsistent.
  * Only index metadata is stored (id, time, issue summary, category, outcome,
    mode, OS and file name). Diagnostic contents are not duplicated.
  * Invalid or too-new reports are preserved and listed with a compatibility
    warning. They are never silently deleted, migrated or overwritten.
  * Opening a report is read-only. No diagnostics are run.
  * Deletion is always explicit. Retention runs only when a caller supplies a
    positive, administrator-established policy value.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from .reports import (REPORT_SCHEMA_VERSION, load_report, render_employee,
                      render_technician, validate_report)
from .support_bundle import (ExportError, build_preview, export_support_bundle)

INDEX_SCHEMA_VERSION = 1
INDEX_NAME = "index.json"
REPORT_GLOB = "report-*.json"


class HistoryError(Exception):
    """A history operation could not be completed safely."""


@dataclass
class HistoryEntry:
    report_id: str
    file: str
    path: str
    created_at: str = ""
    issue_summary: str = ""
    category: str = "general"
    outcome: str = ""
    mode: str = ""
    os_name: str = ""
    schema_version: str = ""
    valid: bool = True
    error: str = ""
    mtime: float = 0.0
    size: int = 0

    def as_index(self) -> dict:
        data = asdict(self)
        data.pop("path", None)  # the file name is relative to the report folder
        return data

    @classmethod
    def from_index(cls, data: dict, folder: Path) -> "HistoryEntry":
        file = str(data.get("file") or "")
        return cls(
            report_id=str(data.get("report_id") or ""),
            file=file,
            path=str(folder / file) if file else "",
            created_at=str(data.get("created_at") or ""),
            issue_summary=str(data.get("issue_summary") or ""),
            category=str(data.get("category") or "general"),
            outcome=str(data.get("outcome") or ""),
            mode=str(data.get("mode") or ""),
            os_name=str(data.get("os_name") or ""),
            schema_version=str(data.get("schema_version") or ""),
            valid=bool(data.get("valid", True)),
            error=str(data.get("error") or ""),
            mtime=float(data.get("mtime") or 0.0),
            size=int(data.get("size") or 0),
        )


def _ensure_private_dir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        pass
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _private_file(path: Path) -> None:
    if os.name == "nt":
        # Reports are already user-owned. Tighten the ACL best-effort without
        # making a failure fatal; full Windows ACL validation is documented as
        # a remaining hardware test.
        try:
            import subprocess
            user = os.environ.get("USERNAME")
            if user:
                subprocess.run(["icacls", str(path), "/inheritance:r",
                                "/grant:r", f"{user}:F"],
                               capture_output=True, text=True, timeout=10,
                               shell=False, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _atomic_write(path: Path, text: str) -> None:
    _ensure_private_dir(path.parent)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with open(temporary, "w", encoding="utf-8", errors="replace") as handle:
        handle.write(text)
    _private_file(temporary)
    os.replace(temporary, path)
    _private_file(path)


def _parse_time(value: str) -> Optional[datetime]:
    try:
        text = str(value or "").replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _safe_text(value, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class HistoryStore:
    """A lightweight, rebuildable index over saved report files."""

    def __init__(self, directory=None):
        self.folder = Path(directory).expanduser() if directory else \
            Path.home() / ".pcaid" / "reports"
        self.index_path = self.folder / INDEX_NAME
        self._entries: dict = {}

    # -- public information -------------------------------------------------

    @property
    def count(self) -> int:
        return len(self._entries)

    def storage_info(self) -> dict:
        files = sorted(self.folder.glob(REPORT_GLOB)) if self.folder.is_dir() else []
        total = 0
        for path in files:
            try:
                total += path.stat().st_size
            except OSError:
                pass
        mode = ""
        if self.folder.exists() and os.name != "nt":
            try:
                mode = oct(stat.S_IMODE(self.folder.stat().st_mode))
            except OSError:
                pass
        return {
            "directory": str(self.folder),
            "report_files": len(files),
            "indexed": len(self._entries),
            "total_bytes": total,
            "directory_mode": mode,
            "index": str(self.index_path),
        }

    # -- index --------------------------------------------------------------

    def _read_index(self) -> Optional[dict]:
        try:
            with open(self.index_path, "r", encoding="utf-8", errors="replace") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("schema_version") != INDEX_SCHEMA_VERSION:
            return None
        reports = data.get("reports")
        if not isinstance(reports, list):
            return None
        return data

    def _write_index(self) -> None:
        data = {
            "schema_version": INDEX_SCHEMA_VERSION,
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0)
                                   .isoformat().replace("+00:00", "Z"),
            "report_schema_version": REPORT_SCHEMA_VERSION,
            "reports": [entry.as_index() for entry in self._entries.values()],
        }
        _atomic_write(self.index_path,
                      json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))

    def _entry_from_file(self, path: Path, previous: Optional[HistoryEntry]) -> HistoryEntry:
        try:
            info = path.stat()
            mtime, size = info.st_mtime, info.st_size
        except OSError:
            mtime, size = 0.0, 0
        if (previous is not None and previous.valid and previous.mtime == mtime
                and previous.size == size):
            return previous
        entry = HistoryEntry(report_id=path.stem.replace("report-", ""),
                             file=path.name, path=str(path), mtime=mtime, size=size)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                report = json.load(handle)
            if not isinstance(report, dict):
                raise ValueError("the file does not contain an object")
            entry.schema_version = str(report.get("schema_version") or "")
            entry.report_id = str(report.get("report_id") or entry.report_id)
            entry.created_at = str(report.get("created_at") or "")
            problem = report.get("problem") or {}
            entry.issue_summary = _safe_text(problem.get("normalized_summary")
                                             or problem.get("description")
                                             or "No problem description")
            entry.category = str(problem.get("category") or "general")
            entry.outcome = str(report.get("final_outcome") or "")
            entry.mode = str(report.get("mode") or "")
            platform_info = report.get("platform") or {}
            entry.os_name = _safe_text(platform_info.get("name") or "", 60)
            errors = validate_report(report)
            if errors:
                entry.valid = False
                entry.error = "Report cannot be read safely: " + "; ".join(errors[:3])
            elif entry.schema_version != REPORT_SCHEMA_VERSION:
                entry.valid = False
                entry.error = (f"Report schema {entry.schema_version or 'unknown'} is newer "
                               "or unsupported. The original file is preserved; a "
                               "compatibility warning is shown instead of rewriting it.")
        except (OSError, ValueError) as exc:
            entry.valid = False
            entry.error = "Corrupted or unreadable report: " + str(exc)[:200]
        return entry

    def refresh(self) -> list:
        """Rebuild the index from report files, repairing a corrupt cache."""
        folder = self.folder
        _ensure_private_dir(folder)
        index = self._read_index()
        previous = {}
        if index is not None:
            for raw in index.get("reports") or []:
                if isinstance(raw, dict):
                    entry = HistoryEntry.from_index(raw, folder)
                    previous[entry.file] = entry
        files = sorted(folder.glob(REPORT_GLOB)) if folder.is_dir() else []
        entries = {}
        changed = index is None
        for path in files:
            if not path.is_file():
                continue
            old = previous.get(path.name)
            entry = self._entry_from_file(path, old)
            if old is None or asdict(old) != asdict(entry):
                changed = True
            entries[path.name] = entry
        if set(previous) != set(entries):
            changed = True
        self._entries = entries
        if changed:
            try:
                self._write_index()
            except OSError as exc:
                raise HistoryError("The history index cannot be written: " +
                                   exc.__class__.__name__) from exc
        return self.entries()

    def entries(self) -> list:
        return sorted(self._entries.values(),
                      key=lambda item: (_parse_time(item.created_at) or
                                        datetime.fromtimestamp(item.mtime, timezone.utc)),
                      reverse=True)

    def search(self, query: str = "", category: str = "", outcome: str = "",
               mode: str = "", os_name: str = "", date_from: str = "",
               date_to: str = "") -> list:
        text = (query or "").strip().lower()
        start = _parse_time(date_from) if date_from else None
        end = _parse_time(date_to) if date_to else None
        if end is not None:
            end = end + timedelta(days=1)
        result = []
        for entry in self.entries():
            if text and text not in (entry.issue_summary + " " + entry.report_id +
                                     " " + entry.category).lower():
                continue
            if category and entry.category != category:
                continue
            if outcome and entry.outcome != outcome:
                continue
            if mode and entry.mode != mode:
                continue
            if os_name and entry.os_name != os_name:
                continue
            created = _parse_time(entry.created_at)
            if start is not None and (created is None or created < start):
                continue
            if end is not None and (created is None or created >= end):
                continue
            result.append(entry)
        return result

    def get_entry(self, report_id: str) -> Optional[HistoryEntry]:
        for entry in self._entries.values():
            if entry.report_id == report_id:
                return entry
        return None

    # -- report access ------------------------------------------------------

    def load(self, report_id: str) -> dict:
        """Load one saved report read-only. Never runs diagnostics."""
        entry = self.get_entry(report_id)
        if entry is None:
            raise HistoryError("That report is no longer in the history.")
        if not entry.valid:
            raise HistoryError(entry.error or "This report cannot be read safely.")
        try:
            return load_report(entry.path)
        except (OSError, ValueError) as exc:
            raise HistoryError("The report file could not be read: " + str(exc)[:200]) from exc

    def render(self, report_id: str, mode: str = "employee") -> str:
        report = self.load(report_id)
        return render_technician(report) if mode == "technician" else render_employee(report)

    def preview_export(self, report_id: str, mode: str = "employee") -> tuple:
        report = self.load(report_id)
        try:
            return build_preview(report, mode)
        except ExportError as exc:
            raise HistoryError(str(exc)) from exc

    def export(self, report_id: str, destination: Optional[str] = None,
               mode: str = "employee", overwrite: bool = False,
               preview: Optional[tuple] = None) -> str:
        """Export a saved report through the Phase 2 support-bundle engine."""
        report = self.load(report_id)
        try:
            return export_support_bundle(report, destination=destination, mode=mode,
                                         consent=True, overwrite=overwrite,
                                         preview=preview)
        except (ExportError, OSError) as exc:
            raise HistoryError(str(exc)) from exc

    # -- deletion -----------------------------------------------------------

    def _safe_path(self, entry: HistoryEntry) -> Path:
        path = Path(entry.path)
        try:
            path.resolve().relative_to(self.folder.resolve())
        except (OSError, ValueError) as exc:
            raise HistoryError("Refusing to touch a file outside the report folder.") from exc
        if path.suffix != ".json" or not path.name.startswith("report-"):
            raise HistoryError("Refusing to delete a file that is not a pcaid report.")
        return path

    def delete(self, report_ids: Iterable[str]) -> int:
        wanted = [str(item) for item in report_ids]
        deleted = 0
        for report_id in wanted:
            entry = self.get_entry(report_id)
            if entry is None:
                continue
            path = self._safe_path(entry)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise HistoryError("Could not delete the report: " +
                                   exc.__class__.__name__) from exc
            self._entries.pop(entry.file, None)
            deleted += 1
        if deleted:
            self._write_index()
        return deleted

    def clear(self, confirm: bool = False) -> int:
        if not confirm:
            raise HistoryError("Clearing all history requires explicit confirmation.")
        deleted = 0
        for path in list(self.folder.glob(REPORT_GLOB)):
            try:
                path.unlink()
                deleted += 1
            except OSError as exc:
                raise HistoryError("Could not clear the history: " +
                                   exc.__class__.__name__) from exc
        self._entries = {}
        self._write_index()
        return deleted

    def retention_candidates(self, days: int) -> list:
        if days <= 0:
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        return [entry for entry in self.entries()
                if (_parse_time(entry.created_at) or
                    datetime.fromtimestamp(entry.mtime, timezone.utc)) < cutoff]

    def apply_retention(self, days: int, confirm: bool = False) -> int:
        """Delete expired reports only under an explicit administrator policy."""
        if days <= 0:
            return 0
        candidates = self.retention_candidates(days)
        if not candidates:
            return 0
        if not confirm:
            raise HistoryError("Retention deletion requires explicit confirmation.")
        return self.delete([entry.report_id for entry in candidates])

    # -- migration ----------------------------------------------------------

    @staticmethod
    def compatibility_warning(report: dict) -> Optional[str]:
        version = str(report.get("schema_version") or "unknown")
        if version == REPORT_SCHEMA_VERSION:
            return None
        return (f"Report schema {version} is not the current schema "
                f"{REPORT_SCHEMA_VERSION}. The original file was preserved; "
                "open it with the pcaid version that created it if rendering "
                "looks incomplete.")
