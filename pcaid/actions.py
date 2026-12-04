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
import stat
import tempfile
import time
from pathlib import Path
from typing import Optional

from .checks import _run
from .permissions import APPROVAL_REQUIRED, ChangePreview, PRIVILEGED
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
    """Temporary folders for this session.

    On Windows these are the per-user TEMP/TMP folders. On Linux and macOS
    this is the system temp folder (often /tmp), which is shared: the scan
    below only ever offers files owned by the current user.
    """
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
    home = Path.home().resolve()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        # Never treat a filesystem root or the home folder itself as a temp
        # root: deleting "everything old" there would be far too broad.
        if resolved == Path(resolved.anchor) or resolved == home:
            continue
        if resolved.is_dir() and resolved not in result:
            result.append(resolved)
    return result


def _is_within(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([str(path), str(root)]) == str(root)
    except (ValueError, OSError):
        return False


def _owned_by_current_user(info) -> bool:
    """True only for files this user owns (POSIX). Windows has no st_uid.

    /tmp is world-writable on Linux and macOS, so without this check an
    unprivileged cleanup could try to delete another user's files. The kernel
    would usually refuse, but the preview must not even offer them.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return True
    try:
        return int(info.st_uid) == int(geteuid())
    except (AttributeError, TypeError, ValueError):
        return True


def _scan_temp(days: int, max_mb: int) -> tuple:
    """Find deletable files: regular, not links, owned by us, older than `days`.

    Each result also carries its temp root, so deletion can stay inside that
    root even if the tree changes between the scan and the delete.
    """
    cutoff = time.time() - days * 86400
    limit_bytes = max_mb * 1024 * 1024
    found = []
    total = 0
    for root in temp_roots():
        stack = [root]
        while stack:
            directory = stack.pop()
            try:
                entries = list(os.scandir(directory))
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                if not _owned_by_current_user(info):
                    continue
                if info.st_mtime > cutoff or info.st_size <= 0:
                    continue
                if total + info.st_size > limit_bytes:
                    continue
                found.append((root, Path(entry.path), info.st_size, info.st_mtime,
                              info.st_dev, info.st_ino))
                total += info.st_size
    found.sort(key=lambda item: item[3])  # oldest first
    return found, total


def _relative_parts(root: Path, path: Path):
    """Return the path components below root, or None if path is not below it."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return None
    parts = relative.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def _open_dir(path, dir_fd=None):
    """Open a directory without following a symlink at the final component."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if dir_fd is None:
        return os.open(path, flags)
    return os.open(path, flags, dir_fd=dir_fd)


def _walk_to_parent(root: Path, parts):
    """Open the parent of the final component using openat-style traversal.

    Each component is opened with O_NOFOLLOW. A directory swapped for a symlink
    after the scan therefore cannot redirect the delete outside the temp root.
    """
    dir_fd = _open_dir(root)
    try:
        for part in parts[:-1]:
            next_fd = _open_dir(part, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        return dir_fd
    except Exception:
        os.close(dir_fd)
        raise


def _unlink_candidate(root: Path, path: Path, device: int, inode: int) -> bool:
    """Delete one regular file, re-checking that it is the same file.

    Symlinks are never followed. On POSIX the parent directory is opened by
    walking each component with O_NOFOLLOW, so a renamed or replaced parent
    cannot redirect the delete outside the temp root. The inode/device and file
    type are checked again through that directory descriptor immediately
    before the unlink. Windows has no dir_fd API in Python; there the real path
    and lstat identity are checked immediately before removal.
    """
    try:
        if not _is_within(path, root):
            return False
        parts = _relative_parts(root, path)
        if parts is None:
            return False
        if os.name != "nt":
            parent_fd = _walk_to_parent(root, parts)
            try:
                info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    return False
                if info.st_dev != device or info.st_ino != inode:
                    return False
                os.unlink(parts[-1], dir_fd=parent_fd)
                return True
            finally:
                os.close(parent_fd)
        # Windows: no dir_fd support. Re-check lstat immediately before delete.
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_dev != device or info.st_ino != inode:
            return False
        if not _is_within(Path(os.path.realpath(path)), Path(os.path.realpath(root))):
            return False
        os.remove(path)
        return True
    except (OSError, ValueError):
        return False


def _rmdir_candidate(root: Path, folder: Path) -> bool:
    """Remove one empty subfolder without following links, never the root."""
    try:
        parts = _relative_parts(root, folder)
        if parts is None:
            return False
        if os.name != "nt":
            parent_fd = _walk_to_parent(root, parts)
            try:
                info = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode):
                    return False
                os.rmdir(parts[-1], dir_fd=parent_fd)
                return True
            finally:
                os.close(parent_fd)
        if not _is_within(Path(os.path.realpath(folder)), Path(os.path.realpath(root))):
            return False
        if Path(os.path.realpath(folder)) == Path(os.path.realpath(root)):
            return False
        if os.path.islink(folder):
            return False
        os.rmdir(folder)
        return True
    except (OSError, ValueError):
        return False


def _clear_temp(arguments: dict, context: ToolContext) -> str:
    days = int(arguments.get("days", 7))
    max_mb = int(arguments.get("max_mb", 500))

    # The toolbox passes the plan built for the preview the user approved.
    # Execute exactly that list: a fresh scan here would delete files the user
    # never saw if one appeared between the preview and the yes.
    plan = getattr(context, "approved_plan", None)
    if isinstance(plan, dict) and "found" in plan:
        found = list(plan["found"])
        roots = {str(root) for root in plan.get("roots", ())}
    else:
        # Direct calls (for example a unit test or a future caller that does
        # not show a preview) still work, but the normal path always binds.
        found, _total = _scan_temp(days, max_mb)
        roots = {str(root) for root in temp_roots()}
    if not found:
        return f"No temporary files older than {days} days were found (or they are in use)."

    removed = 0
    removed_bytes = 0
    failed = 0
    folders = set()
    for root, path, size, _mtime, device, inode in found:
        if str(root) in roots and _unlink_candidate(root, path, device, inode):
            removed += 1
            removed_bytes += size
            folders.add((root, path.parent))
        else:
            failed += 1  # locked/in use/changed, which is normal

    # Remove now-empty subfolders deepest-first, but never a temp root or
    # anything outside it.
    for root, folder in sorted(folders, key=lambda item: len(str(item[1])), reverse=True):
        if str(folder) in roots or folder == root:
            continue
        _rmdir_candidate(root, folder)

    text = (f"Deleted {removed} temporary file(s), freeing {removed_bytes / 1024 ** 2:.1f} MB. "
            f"Files older than {days} days were selected, up to {max_mb} MB.")
    if failed:
        text += f" {failed} file(s) were in use, changed, or could not be removed."
    return text


def _clear_temp_preview(arguments: dict) -> ChangePreview:
    days = int(arguments.get("days", 7))
    max_mb = int(arguments.get("max_mb", 500))
    roots = temp_roots()
    plan = None
    try:
        found, total = _scan_temp(days, max_mb)
        detail = (f"This will delete {len(found)} regular file(s), {total / 1024 ** 2:.1f} MB, "
                  f"owned by you and older than {days} days, up to the {max_mb} MB limit. "
                  f"Newer files and files owned by other users stay. On Linux/macOS the "
                  f"temp folder is shared, so the ownership check matters.")
        scope = ", ".join(str(root) for root in roots) or "no temp folder found"
        if found:
            ages = [max(0.0, (time.time() - item[3]) / 86400) for item in found]
            detail += (f" Oldest selected file: about {max(ages):.0f} days old; "
                       f"newest selected file: about {min(ages):.0f} days old.")
        # Bind the exact previewed list. The handler will not rescan.
        plan = {"found": tuple(found), "roots": tuple(roots),
                "days": days, "max_mb": max_mb}
    except Exception:
        detail = (f"Files older than {days} days in the user temporary folder(s), up to "
                  f"{max_mb} MB. The list could not be read in advance; nothing will be "
                  f"deleted unless a fresh list can be shown and approved.")
        scope = ", ".join(str(root) for root in roots) or "temp folder unavailable"
        # Fail closed: bind an empty list so the handler cannot rescan and
        # delete files the user never saw.
        plan = {"found": (), "roots": tuple(roots), "days": days, "max_mb": max_mb}
    return ChangePreview(
        action=f"Delete temporary files older than {days} days (up to {max_mb} MB).",
        detail=detail,
        scope=scope,
        undo=("Deleted temporary files cannot be restored. They are recreated by programs "
              "when needed; no documents or program files are included."),
        warning=("Only regular files you own inside the user temp folder are touched; "
                 "symlinks, folders, the temp root itself and other users' files are never "
                 "deleted. Close programs that are doing important work first; a file in "
                 "use is skipped."),
        plan=plan,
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
            tier=APPROVAL_REQUIRED,
            preview=lambda _args: _flush_dns_preview(family),
            summary=lambda _args: "clearing the DNS cache",
            category="network",
            privacy="no payload; only cache state",
            availability="the operating system DNS cache service",
            failure_behavior="A missing cache service is explained; nothing is retried.",
            verification="flush_dns_cache",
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
            tier=APPROVAL_REQUIRED,
            preview=_clear_temp_preview,
            summary=lambda args: (f"clearing temp files older than "
                                  f"{args.get('days', 7)} days"),
            category="storage",
            privacy="file names are never returned; only counts and sizes",
            availability="the user temporary folder",
            failure_behavior="Files in use are skipped; partial results are reported.",
            verification="clear_temp_files",
        ),
        Tool(
            name="restart_print_spooler",
            description=("Restart the printing service. Use when print jobs are stuck or the "
                         "printer queue will not clear."),
            parameters={"type": "object", "properties": {},
                        "additionalProperties": False},
            handler=spooler,
            tier=PRIVILEGED,
            preview=lambda _args: _restart_spooler_preview(family),
            summary=lambda _args: "restarting the print service",
            category="printer",
            privacy="service state only; no document contents",
            availability="the operating system print service",
            failure_behavior="Privilege failures are reported; pcaid never elevates.",
            verification="restart_print_spooler",
        ),
    ]
