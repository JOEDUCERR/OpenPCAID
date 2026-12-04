"""
modes.py - employee and IT-technician operating modes.

Employee mode is the default. Technician mode changes how much *read-only*
detail is available; it is not an administrative switch.

A CLI flag is never proof of authorization.  Technician mode is authorized only
by a policy file in a protected, administrator-controlled location:

    Linux/macOS: /etc/pcaid/technician-policy.json
    Windows:     %PROGRAMDATA%\\pcaid\\technician-policy.json

The policy is validated for schema, ownership and write permissions.  If any of
that cannot be verified, the requested technician mode stays read-only and
modifying operations are disabled.  Operating-system privileges are a separate
concept and are never elevated by pcaid.
"""
from __future__ import annotations

import getpass
import json
import os
import platform
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

EMPLOYEE = "employee"
TECHNICIAN = "technician"
MODES = (EMPLOYEE, TECHNICIAN)

POLICY_SCHEMA_VERSION = 1
POLICY_ENV = "PCAID_TECHNICIAN_POLICY"


@dataclass(frozen=True)
class Authorization:
    mode: str
    technician_authorized: bool = False
    allow_modifications: bool = True
    reason: str = ""
    policy_path: Optional[str] = None

    @property
    def read_only_technician(self) -> bool:
        return self.mode == TECHNICIAN and not self.technician_authorized


def policy_paths() -> list:
    if platform.system() == "Windows":
        programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return [os.path.join(programdata, "pcaid", "technician-policy.json")]
    return ["/etc/pcaid/technician-policy.json"]


def _override_path() -> Optional[str]:
    value = os.environ.get(POLICY_ENV)
    return value if value else None


def _posix_secure(path: Path, trusted_uid: int = 0) -> tuple:
    """Return (ok, reason). The file and its parent must not be writable by others."""
    try:
        info = path.lstat()
    except OSError as exc:
        return False, f"the policy file cannot be read ({exc.__class__.__name__})"
    if stat.S_ISLNK(info.st_mode):
        return False, "the policy file must not be a symbolic link"
    if not stat.S_ISREG(info.st_mode):
        return False, "the policy path is not a regular file"
    if info.st_uid != trusted_uid:
        return False, "the policy file is not owned by the trusted administrator account"
    if info.st_mode & 0o022:
        return False, "the policy file is writable by a group or other users"
    parent = path.parent
    try:
        parent_info = parent.stat()
    except OSError:
        return False, "the policy directory cannot be inspected"
    if parent_info.st_uid != trusted_uid:
        return False, "the policy directory is not owned by the trusted administrator account"
    if parent_info.st_mode & 0o022:
        return False, "the policy directory is writable by a group or other users"
    return True, "ok"


def _windows_secure(path: Path) -> tuple:
    from .checks import _run

    if not str(path).lower().startswith(
            os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                         "pcaid").lower()):
        return False, "the policy file is not in the protected ProgramData location"
    ok, out, _ = _run(["icacls", str(path)], timeout=10)
    if not ok or not out:
        return False, "the policy file permissions cannot be verified"
    lowered = out.lower()
    dangerous = ("everyone:(f", "everyone:(m", "everyone:(w",
                 "builtin\\users:(f", "builtin\\users:(m", "builtin\\users:(w",
                 "authenticated users:(f", "authenticated users:(m",
                 "authenticated users:(w")
    if any(marker in lowered for marker in dangerous):
        return False, "the policy file is writable by non-administrators"
    return True, "ok"


def read_policy(path: Optional[str] = None) -> tuple:
    """Load and validate the policy. Returns (policy, reason). Fail closed."""
    candidates = [path] if path else ([_override_path()] if _override_path() else policy_paths())
    chosen = candidates[0]
    if not chosen:
        return None, "no technician policy path is configured"
    target = Path(chosen).expanduser()
    if not target.exists():
        return None, "no technician authorization policy is installed"
    if platform.system() == "Windows":
        secure, reason = _windows_secure(target)
    else:
        secure, reason = _posix_secure(target)
    if not secure:
        return None, reason
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as handle:
            policy = json.load(handle)
    except (OSError, ValueError) as exc:
        return None, f"the policy file is not valid JSON ({exc.__class__.__name__})"
    if not isinstance(policy, dict):
        return None, "the policy file must contain a JSON object"
    if policy.get("version") != POLICY_SCHEMA_VERSION:
        return None, "the policy schema version is not supported"
    if policy.get("enabled") is not True:
        return None, "technician mode is disabled by policy"
    users = policy.get("allowed_users") or []
    groups = policy.get("allowed_groups") or []
    if not isinstance(users, list) or not isinstance(groups, list):
        return None, "allowed_users and allowed_groups must be lists"
    if not users and not groups:
        return None, "the policy names no authorized user or group"
    if not _user_allowed(users, groups):
        return None, "the current user is not authorized by the technician policy"
    if policy.get("allow_modifications") is not None and not isinstance(
            policy.get("allow_modifications"), bool):
        return None, "allow_modifications must be true or false"
    return policy, "technician policy accepted"


def _user_allowed(users: list, groups: list) -> bool:
    try:
        user = getpass.getuser()
    except Exception:
        return False
    if any(str(item).lower() == user.lower() for item in users):
        return True
    if not groups:
        return False
    if platform.system() == "Windows":
        # Group membership inspection on Windows is best-effort and not used as
        # the sole gate; an explicit user list is preferred.
        return False
    try:
        import grp
    except ImportError:
        return False
    try:
        gids = set(os.getgroups())
        primary = os.getgid()
        gids.add(primary)
    except OSError:
        return False
    for name in groups:
        try:
            group = grp.getgrnam(str(name))
        except KeyError:
            continue
        if group.gr_gid in gids or user in group.gr_mem:
            return True
    return False


def resolve_mode(requested: str = EMPLOYEE, path: Optional[str] = None) -> Authorization:
    """Resolve a requested mode into an authorization decision."""
    requested = (requested or EMPLOYEE).lower()
    if requested not in MODES:
        requested = EMPLOYEE
    if requested == EMPLOYEE:
        return Authorization(mode=EMPLOYEE, technician_authorized=False,
                             allow_modifications=True,
                             reason="employee mode is the default")
    policy, reason = read_policy(path)
    if policy is None:
        return Authorization(mode=TECHNICIAN, technician_authorized=False,
                             allow_modifications=False, reason=reason)
    allowed = policy.get("allow_modifications") is True
    return Authorization(mode=TECHNICIAN, technician_authorized=True,
                         allow_modifications=allowed,
                         reason=reason, policy_path=str(path or (_override_path() or
                                                                 policy_paths()[0])))


def policy_template() -> dict:
    return {
        "version": POLICY_SCHEMA_VERSION,
        "enabled": True,
        "allowed_users": ["it-technician"],
        "allowed_groups": [],
        "allow_modifications": False,
        "comment": ("Install at /etc/pcaid/technician-policy.json (Linux/macOS) or "
                    "%PROGRAMDATA%\\pcaid\\technician-policy.json (Windows). "
                    "The file must be owned by the administrator account and must not be "
                    "writable by a group or other users."),
    }
