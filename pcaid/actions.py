"""
actions.py - the first tools that change the PC (step 5).

Only these named actions exist. None of them takes a free-form command from
the model, and none can be unlocked without the user's explicit yes.

Every action provides:
  * a one-line description of exactly what it does,
  * how to undo it (or why it cannot be undone),
  * a warning when there is a real risk.

The permission manager shows that text and waits for approval. Destructive
ideas (format a disk, delete system files, edit the registry) are deliberately
not implemented at all.
"""
from __future__ import annotations

import os
import platform
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional

from .checks import _run
from .permissions import ChangePreview, WRITE
from .toolbox import Tool, ToolContext


# ---------------------------------------------------------------------------
# DNS cache
# ---------------------------------------------------------------------------

def _flush_dns(family: str) -> str:
    if family == "Windows":
        ok, out, err = _run(["ipconfig", "/flushdns"], timeout=30)
        if ok:
            return "The Windows DNS cache was cleared."
        return "Could not clear the DNS cache: " + (err or out or "ipconfig failed")

    if family == "Darwin":
        ok1, _, err1 = _run(["dscacheutil", "-flushcache"], timeout=20)
        ok2, _, err2 = _run(["killall", "-HUP", "mDNSResponder"], timeout=20)
        if ok1 or ok2:
            return "The macOS DNS cache was cleared."
        return "Could not clear the DNS cache: " + (err1 or err2 or "both commands failed")

    attempts = (
        ["resolvectl", "flush-caches"],
        ["systemd-resolve", "--flush-caches"],
        ["nscd", "-i", "hosts"],
    )
    errors = []
    for command in attempts:
        if shutil.which(command[0]) is None:
            continue
        ok, out, err = _run(command, timeout=20)
        if ok:
            return f"The Linux DNS cache was cleared ({command[0]})."
        errors.append(err or out or command[0] + " failed")
    if not errors:
        return ("No DNS cache service was found (resolvectl, systemd-resolve and nscd are "
                "all missing). The cache will expire on its own.")
    return "Could not clear the DNS cache: " + "; ".join(errors[:2])


def _flush_dns_preview(family: str) -> ChangePreview:
    command = {
        "Windows": "ipconfig /flushdns",
        "Darwin": "dscacheutil -flushcache and killall -HUP mDNSResponder",
        "Linux": "resolvectl flush-caches (or systemd-resolve/nscd)",
    }.get(family, "flush the DNS cache")
    return ChangePreview(
        action=f"Clear the DNS cache ({command}).",
        detail="This removes saved name-to-address answers. Open pages and connections are not affected.",
        undo="The cache refills automatically as names are looked up; there is no permanent change.",
    )


# ---------------------------------------------------------------------------
# Temporary files
# ---------------------------------------------------------------------------

def temp_roots() -> list:
    """User temp folders. Never the system-wide roots unless that is the user's temp."""
    candidates = []
    if platform.system() == "Windows":
        for value in (os.environ.get("TEMP"), os.environ.get("TMP"),
                      os.environ.get("LOCALAPPDATA", "") and
                      os.path.join(os.environ["LOCALAPPDATA"], "Temp")):
            if value:
                candidates.append(Path(value))
    else:
        candidates.append(Path(tempfile.gettempdir()))
    result = []
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved.is_dir() and resolved not in result:
            result.append(resolved)
    return result


def _scan_temp(days: int, max_mb: int) -> tuple:
    """Find deletable files: regular, not links, older than `days`, under max_mb."""
    cutoff = time.time() - days * 86400
    limit_bytes = max_mb * 1024 * 1024
    found = []
    total = 0
    for root in temp_roots():
        for directory, dirnames, filenames in os.walk(root, followlinks=False):
            # Do not descend into links or hidden system folders.
            dirnames[:] = [name for name in dirnames
                           if not os.path.islink(os.path.join(directory, name))]
            for name in filenames:
                path = os.path.join(directory, name)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if not os.path.isfile(path) or os.path.islink(path):
                    continue
                if info.st_mtime > cutoff or info.st_size <= 0:
                    continue
                if total + info.st_size > limit_bytes:
                    continue
                found.append((path, info.st_size, info.st_mtime))
                total += info.st_size
    found.sort(key=lambda item: item[2])  # oldest first
    return found, total


def _clear_temp(arguments: dict, _context: ToolContext) -> str:
    days = int(arguments.get("days", 7))
    max_mb = int(arguments.get("max_mb", 500))
    found, total = _scan_temp(days, max_mb)
    if not found:
        return f"No temporary files older than {days} days were found (or they are in use)."

    removed = 0
    removed_bytes = 0
    failed = 0
    folders = set()
    for path, size, _mtime in found:
        try:
            os.remove(path)
            removed += 1
            removed_bytes += size
            folders.add(os.path.dirname(path))
        except OSError:
            failed += 1  # locked by a running program is normal

    # Remove now-empty subfolders, but never the temp root itself.
    roots = {str(root) for root in temp_roots()}
    for folder in sorted(folders, key=len, reverse=True):
        if folder in roots:
            continue
        try:
            os.rmdir(folder)
        except OSError:
            pass

    text = (f"Deleted {removed} temporary file(s), freeing {removed_bytes / 1024 ** 2:.1f} MB. "
            f"Files older than {days} days were selected, up to {max_mb} MB.")
    if failed:
        text += f" {failed} file(s) were in use and were left alone."
    return text


def _clear_temp_preview(arguments: dict) -> ChangePreview:
    days = int(arguments.get("days", 7))
    max_mb = int(arguments.get("max_mb", 500))
    try:
        found, total = _scan_temp(days, max_mb)
        detail = (f"About {len(found)} file(s), {total / 1024 ** 2:.1f} MB, in the user "
                  f"temporary folder(s). Files newer than {days} days stay.")
    except Exception:
        detail = f"Files older than {days} days in the user temporary folder(s), up to {max_mb} MB."
    return ChangePreview(
        action=f"Delete temporary files older than {days} days (up to {max_mb} MB).",
        detail=detail,
        undo=("Deleted temporary files cannot be restored. They are recreated by programs "
              "when needed; no documents or program files are included."),
        warning="Close programs that are doing important work first; a file in use is skipped.",
    )


# ---------------------------------------------------------------------------
# Print spooler
# ---------------------------------------------------------------------------

def _restart_spooler(family: str) -> str:
    if family == "Windows":
        ok, out, err = _run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Restart-Service -Name Spooler -Force"],
            timeout=45,
        )
        if ok:
            return "The Windows print spooler service was restarted."
        return ("Could not restart the print spooler: " + (err or out or "it may need "
                "administrator rights"))
    if family == "Darwin":
        ok, out, err = _run(["launchctl", "kickstart", "-k", "system/org.cups.cupsd"], timeout=45)
        if ok:
            return "The macOS printing service (cupsd) was restarted."
        return ("Could not restart the printing service: " + (err or out or
                "administrator rights may be needed"))
    ok, out, err = _run(["systemctl", "restart", "cups"], timeout=45)
    if ok:
        return "The Linux printing service (cups) was restarted."
    ok, out, err = _run(["service", "cups", "restart"], timeout=45)
    if ok:
        return "The Linux printing service (cups) was restarted."
    return ("Could not restart the printing service: " + (err or out or
            "administrator rights (sudo) may be needed"))


def _restart_spooler_preview(family: str) -> ChangePreview:
    name = {"Windows": "Spooler", "Darwin": "cupsd (org.cups.cupsd)",
            "Linux": "cups"}.get(family, "the print service")
    return ChangePreview(
        action=f"Restart the printing service ({name}).",
        detail="This stops and starts the service that queues print jobs.",
        undo="The service starts automatically with its default settings; no settings are changed.",
        warning="Documents that are printing right now may be cancelled and need to be sent again.",
    )


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

def build_action_tools(family: Optional[str] = None) -> list:
    family = family or platform.system()

    def flush(_args, _ctx):
        return _flush_dns(family)

    def clear(arguments, context):
        return _clear_temp(arguments, context)

    def spooler(_args, _ctx):
        return _restart_spooler(family)

    return [
        Tool(
            name="flush_dns_cache",
            description=("Clear the DNS cache. Use when websites fail to load or a name points "
                         "to an old address, after the read-only network check."),
            parameters={"type": "object", "properties": {},
                        "additionalProperties": False},
            handler=flush,
            tier=WRITE,
            preview=lambda _args: _flush_dns_preview(family),
            summary=lambda _args: "clearing the DNS cache",
        ),
        Tool(
            name="clear_temp_files",
            description=("Delete old files from the user's temporary folder. Use when the disk "
                         "is full and the user agrees that temporary files may be removed."),
            parameters={
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "minimum": 1, "maximum": 30},
                    "max_mb": {"type": "integer", "minimum": 10, "maximum": 5000},
                },
                "additionalProperties": False,
            },
            handler=clear,
            tier=WRITE,
            preview=_clear_temp_preview,
            summary=lambda args: (f"clearing temp files older than "
                                  f"{args.get('days', 7)} days"),
        ),
        Tool(
            name="restart_print_spooler",
            description=("Restart the printing service. Use when print jobs are stuck or the "
                         "printer queue will not clear."),
            parameters={"type": "object", "properties": {},
                        "additionalProperties": False},
            handler=spooler,
            tier=WRITE,
            preview=lambda _args: _restart_spooler_preview(family),
            summary=lambda _args: "restarting the print service",
        ),
    ]
