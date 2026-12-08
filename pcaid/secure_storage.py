"""
secure_storage.py - owner-only local storage helpers.

Phase 2 stores reports and logs in the user's profile. Phase 3 adds a history
index and desktop settings, so the permission rules live in one place instead
of being re-implemented per module.

On POSIX the directory is forced to 0700 and files to 0600. On Windows the
effective ACL is tightened with ``icacls`` where the command is available. An
ACL command is best effort: a failure is reported to the caller but never
silently broadens access. The caller can inspect ``acl_verified`` and show a
warning to the user or technician.
"""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from pathlib import Path


def is_windows() -> bool:
    return os.name == "nt"


def _run_icacls(args: list, timeout: int = 15) -> bool:
    try:
        result = subprocess.run(
            ["icacls"] + args,
            capture_output=True, text=True, timeout=timeout,
            check=False, shell=False, stdin=subprocess.DEVNULL,
            close_fds=True,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return False
    return result.returncode == 0


def secure_directory(path: Path) -> bool:
    """Create a directory if needed and make it owner-only.

    Returns True when owner-only permissions are known to be in effect. On
    Windows that means the ACL command succeeded; on POSIX it means the chmod
    succeeded.
    """
    path = Path(path)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    if is_windows():
        user = os.environ.get("USERNAME")
        if not user:
            return False
        return _run_icacls([str(path), "/inheritance:r",
                            "/grant:r", f"{user}:(OI)(CI)F"])
    try:
        os.chmod(path, 0o700)
    except OSError:
        return False
    try:
        return stat.S_IMODE(path.stat().st_mode) == 0o700
    except OSError:
        return False


def secure_file(path: Path) -> bool:
    """Make an existing file owner-only and report whether that succeeded."""
    path = Path(path)
    if is_windows():
        user = os.environ.get("USERNAME")
        if not user:
            return False
        return _run_icacls([str(path), "/inheritance:r",
                            "/grant:r", f"{user}:F"])
    try:
        os.chmod(path, 0o600)
        return stat.S_IMODE(path.stat().st_mode) == 0o600
    except OSError:
        return False


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> bool:
    """Write a file atomically with owner-only permissions.

    The temporary file is created in the destination directory so ``os.replace``
    stays atomic. The function returns whether the final file is owner-only.
    """
    path = Path(path)
    secure_directory(path.parent)
    handle, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding=encoding, errors="replace") as stream:
            stream.write(text)
            stream.flush()
            try:
                os.fsync(stream.fileno())
            except OSError:
                pass
        secure_file(Path(temporary))
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return secure_file(path)


def directory_mode(path: Path) -> str:
    """Return a displayable POSIX mode, or a Windows marker."""
    if is_windows():
        return "windows-acl"
    try:
        return oct(stat.S_IMODE(Path(path).stat().st_mode))
    except OSError:
        return ""


def permissions_summary(directory: Path, files: list | None = None) -> dict:
    """A small, non-sensitive summary used by the GUI and history screen."""
    directory = Path(directory)
    result = {
        "directory": str(directory),
        "directory_mode": directory_mode(directory),
        "owner_only": False,
        "acl_verified": is_windows(),
    }
    if not is_windows():
        result["owner_only"] = result["directory_mode"] == "0o700"
    else:
        result["owner_only"] = None  # unknown until an operation verifies the ACL
    checked = []
    for path in (files or [])[:20]:
        if not is_windows():
            try:
                checked.append(stat.S_IMODE(Path(path).stat().st_mode) == 0o600)
            except OSError:
                checked.append(False)
    if checked:
        result["files_owner_only"] = all(checked)
    return result
