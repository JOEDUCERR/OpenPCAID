"""
history_policy.py - administrator-controlled report retention policy.

Phase 3 keeps report retention separate from the technician authorization and
model distribution policies. The file lives in the same protected configuration
directory:

    Linux/macOS: /etc/pcaid/history-policy.json
    Windows:     %PROGRAMDATA%\\pcaid\\history-policy.json

The policy can set a retention period, but pcaid never deletes a report merely
because time passed. ``auto_apply`` defaults to false. When it is true, an
administrator has explicitly established deletion as policy; the desktop still
shows the count before it applies retention at startup, and every deletion is
written to the normal local log. No report content is uploaded.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SCHEMA_VERSION = 1
POLICY_ENV = "PCAID_HISTORY_POLICY"
DEFAULT_RETENTION_DAYS = 0


class HistoryPolicyError(Exception):
    """The protected history policy cannot be trusted."""


@dataclass
class PolicyState:
    policy: Optional[dict] = None
    path: Optional[str] = None
    reason: str = ""
    active: bool = False
    error: Optional[str] = None

    @property
    def retention_days(self) -> int:
        if not self.policy:
            return 0
        try:
            return max(0, int(self.policy.get("retention_days") or 0))
        except (TypeError, ValueError):
            return 0

    @property
    def auto_apply(self) -> bool:
        return bool(self.policy and self.policy.get("auto_apply") is True)


def policy_paths() -> list:
    if sys.platform == "win32":
        programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return [os.path.join(programdata, "pcaid", "history-policy.json")]
    return ["/etc/pcaid/history-policy.json"]


def _override_path() -> Optional[str]:
    value = os.environ.get(POLICY_ENV)
    return value if value else None


def _posix_secure(path: Path, default_location: bool) -> tuple:
    try:
        info = path.lstat()
        parent = path.parent.stat()
    except OSError as exc:
        return False, f"the history policy cannot be inspected ({exc.__class__.__name__})"
    if stat.S_ISLNK(info.st_mode):
        return False, "the history policy must not be a symbolic link"
    if not stat.S_ISREG(info.st_mode):
        return False, "the history policy path is not a regular file"
    if info.st_mode & 0o022:
        return False, "the history policy is writable by a group or other users"
    if parent.st_mode & 0o022:
        return False, "the history policy directory is writable by a group or other users"
    if default_location:
        if info.st_uid != 0:
            return False, "the history policy is not owned by the administrator account"
        if parent.st_uid != 0:
            return False, "the history policy directory is not owned by the administrator account"
    elif info.st_uid not in (0, os.getuid()):
        return False, "the history policy is owned by an untrusted account"
    return True, "ok"


def _windows_secure(path: Path, default_location: bool) -> tuple:
    from .checks import _run

    if default_location:
        root = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                            "pcaid").lower()
        if not str(path).lower().startswith(root):
            return False, "the history policy is not in the protected ProgramData location"
    ok, out, _ = _run(["icacls", str(path)], timeout=10)
    if not ok or not out:
        return False, "the history policy permissions cannot be verified"
    lowered = out.lower()
    dangerous = ("everyone:(f", "everyone:(m", "everyone:(w",
                 "builtin\\users:(f", "builtin\\users:(m", "builtin\\users:(w",
                 "authenticated users:(f", "authenticated users:(m",
                 "authenticated users:(w")
    if any(marker in lowered for marker in dangerous):
        return False, "the history policy is writable by non-administrators"
    return True, "ok"


def validate_policy(policy) -> list:
    errors = []
    if not isinstance(policy, dict):
        return ["the history policy must be a JSON object"]
    if policy.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"unsupported history policy schema (expected {SCHEMA_VERSION})")
    if not isinstance(policy.get("enabled"), bool):
        errors.append("enabled must be true or false")
    try:
        days = int(policy.get("retention_days", 0))
        if days < 0:
            errors.append("retention_days cannot be negative")
    except (TypeError, ValueError):
        errors.append("retention_days must be a whole number")
    if not isinstance(policy.get("auto_apply", False), bool):
        errors.append("auto_apply must be true or false")
    return errors


def load_policy(path: Optional[str] = None) -> PolicyState:
    """Load the protected policy. No file preserves the Phase 2 behaviour."""
    chosen = path or _override_path() or policy_paths()[0]
    target = Path(chosen).expanduser()
    default_location = path is None and _override_path() is None
    if not target.exists():
        return PolicyState(policy=None, path=str(target),
                           reason="no history policy is installed")
    if sys.platform == "win32":
        secure, reason = _windows_secure(target, default_location)
    else:
        secure, reason = _posix_secure(target, default_location)
    if not secure:
        return PolicyState(path=str(target), reason=reason, error=reason)
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as handle:
            policy = json.load(handle)
    except (OSError, ValueError) as exc:
        return PolicyState(
            path=str(target), reason="the history policy is not valid JSON",
            error=f"the history policy is not valid JSON ({exc.__class__.__name__})")
    problems = validate_policy(policy)
    if problems:
        return PolicyState(path=str(target), reason="; ".join(problems),
                           error="the history policy is invalid: " + "; ".join(problems))
    if policy.get("enabled") is not True:
        return PolicyState(policy=policy, path=str(target),
                           reason="report retention is disabled by policy",
                           active=False)
    return PolicyState(policy=policy, path=str(target),
                       reason="history policy accepted", active=True)


def policy_template() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "enabled": True,
        "retention_days": 365,
        "auto_apply": False,
        "comment": ("Install at /etc/pcaid/history-policy.json (Linux/macOS) or "
                    "%PROGRAMDATA%\\pcaid\\history-policy.json (Windows). "
                    "The file must be administrator-owned and must not be writable "
                    "by a group or other users. Retention deletion still requires "
                    "an explicit confirmation unless auto_apply is true."),
    }
