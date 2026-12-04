"""
verification.py - independent, read-only checks after an approved change.

A successful action is not the same as a fixed problem.  Every modifying tool
declares an application-controlled verification key (see actions.py).  The
toolbox asks this module to measure the relevant condition *before* the change
and again *afterwards*; the comparison is done here, not by the model.

Rules:
  * verification never modifies anything and never retries an action;
  * a missing measurement is NOT_AVAILABLE, never success;
  * execution status and verification status are separate;
  * only the fixed probes in VERIFICATION_SPECS can run.  The model cannot
    choose a destination, a command or a verification tool.
"""
from __future__ import annotations

import platform
import shutil
import socket
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from . import checks

VERIFIED_SUCCESS = "VERIFIED_SUCCESS"
VERIFIED_FAILURE = "VERIFIED_FAILURE"
PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
INCONCLUSIVE = "INCONCLUSIVE"
NOT_AVAILABLE = "NOT_AVAILABLE"
SKIPPED = "SKIPPED"

ALL_STATUSES = (VERIFIED_SUCCESS, VERIFIED_FAILURE, PARTIAL_SUCCESS,
                INCONCLUSIVE, NOT_AVAILABLE, SKIPPED)

# The only name resolver used by verification. It is deliberately fixed.
DNS_POLICY_NAME = "example.com"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _dns_resolves(timeout: float = 3.0) -> dict:
    started = time.monotonic()
    try:
        socket.setdefaulttimeout(timeout)  # applies only to this process
        socket.getaddrinfo(DNS_POLICY_NAME, 443, proto=socket.IPPROTO_TCP)
        ok = True
        error = None
    except OSError as exc:
        ok = False
        error = exc.__class__.__name__
    finally:
        socket.setdefaulttimeout(None)
    return {"probe": "dns_resolution", "policy_name": DNS_POLICY_NAME,
            "resolved": ok, "error": error,
            "duration_ms": int((time.monotonic() - started) * 1000)}


def _temp_filesystem(family: str) -> dict:
    """Free space of the filesystem holding the user's temp folder."""
    try:
        from .actions import temp_roots
        roots = temp_roots()
    except Exception:
        roots = []
    if not roots:
        return {"probe": "temp_filesystem", "available": False,
                "reason": "no user temp folder was found"}
    root = roots[0]
    try:
        usage = shutil.disk_usage(str(root))
    except OSError as exc:
        return {"probe": "temp_filesystem", "available": False,
                "reason": exc.__class__.__name__}
    return {"probe": "temp_filesystem", "available": True,
            "root_kind": "user_temp", "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
            "used_percent": round(100.0 * usage.used / usage.total, 1)
            if usage.total else None}


def _print_service(family: str) -> dict:
    """Service state plus a bounded printer count. Read-only."""
    family = family or platform.system()
    running = None
    printer_count = None
    if family == "Windows":
        ok, out, _ = checks._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "$s=Get-Service -Name Spooler; if($s){$s.Status.ToString()}"], timeout=12)
        if ok or out:
            running = (out or "").strip().lower() == "running"
        printer_count = None
    elif family == "Darwin":
        ok, _out, _ = checks._run(
            ["launchctl", "print", "system/org.cups.cupsd"], timeout=8)
        running = bool(ok)
        printer_count = None
    else:
        if shutil.which("systemctl"):
            ok, out, _ = checks._run(["systemctl", "is-active", "cups"], timeout=6)
            if ok or out:
                running = (out or "").strip() == "active"
        if shutil.which("lpstat"):
            ok_p, out_p, _ = checks._run(["lpstat", "-p"], timeout=6)
            if ok_p:
                printer_count = len([line for line in (out_p or "").splitlines()
                                     if line.lower().startswith("printer")])
            else:
                printer_count = None
    return {"probe": "print_service", "service": "cups" if family != "Windows" else "Spooler",
            "running": running, "printer_count": printer_count}


# Each entry: before/after probes and a compare(before, after) -> (status, reason).
def _compare_dns(before: dict, after: dict) -> tuple:
    if not before.get("resolved") and after.get("resolved"):
        return VERIFIED_SUCCESS, "name resolution now succeeds"
    if before.get("resolved") and after.get("resolved"):
        return PARTIAL_SUCCESS, ("name resolution worked before and after; the cache "
                                 "change cannot account for the original symptom")
    if not before.get("resolved") and not after.get("resolved"):
        return VERIFIED_FAILURE, "name resolution still fails after the action"
    return INCONCLUSIVE, "the resolution state changed in an unexpected direction"


def _compare_temp(before: dict, after: dict) -> tuple:
    if not before.get("available") or not after.get("available"):
        return NOT_AVAILABLE, "the temp filesystem could not be measured before and after"
    delta = int(after.get("free_bytes", 0)) - int(before.get("free_bytes", 0))
    if delta > 0:
        return VERIFIED_SUCCESS, f"free space on the temp filesystem increased by {delta} bytes"
    if delta == 0:
        return PARTIAL_SUCCESS, "no measurable free-space change was observed"
    return VERIFIED_FAILURE, "free space decreased after the cleanup"


def _compare_print(before: dict, after: dict) -> tuple:
    if after.get("running") is None:
        return NOT_AVAILABLE, "the print service state could not be read after the action"
    if not after.get("running"):
        return VERIFIED_FAILURE, "the print service is not running after the restart"
    if before.get("running") is False:
        return VERIFIED_SUCCESS, "the print service is now running"
    printers = after.get("printer_count")
    if printers == 0:
        return PARTIAL_SUCCESS, ("the service is running, but no printers are configured; "
                                 "the original printer problem may remain")
    return VERIFIED_SUCCESS, "the print service is running after the restart"


VERIFICATION_SPECS = {
    "flush_dns_cache": {
        "description": "Resolve a fixed, application-chosen name before and after.",
        "before": _dns_resolves,
        "after": _dns_resolves,
        "compare": _compare_dns,
        "timeout_seconds": 8,
        "expected_change": "name resolution changes from failed to successful",
    },
    "clear_temp_files": {
        "description": "Measure free space on the temp filesystem before and after.",
        "before": _temp_filesystem,
        "after": _temp_filesystem,
        "compare": _compare_temp,
        "timeout_seconds": 8,
        "expected_change": "free space increases",
    },
    "restart_print_spooler": {
        "description": "Read the print service state before and after.",
        "before": _print_service,
        "after": _print_service,
        "compare": _compare_print,
        "timeout_seconds": 15,
        "expected_change": "the print service is running after the restart",
    },
}


def metadata() -> dict:
    """Serializable verification inventory for documentation/tests."""
    return {
        key: {name: value for name, value in spec.items()
              if name not in ("before", "after", "compare")}
        for key, spec in VERIFICATION_SPECS.items()
    }


class VerificationRecorder:
    """Captures before/after evidence for the toolbox.

    It only knows the fixed keys above. Any other key is reported as
    NOT_AVAILABLE instead of executing an unregistered probe.
    """

    def __init__(self, family: str = ""):
        self.family = family or platform.system()

    def _probe(self, key: str, phase: str) -> dict:
        spec = VERIFICATION_SPECS.get(key)
        if spec is None:
            return {"status": NOT_AVAILABLE, "reason": "no verification is registered",
                    "measured_at": _now()}
        probe: Callable[[str], dict] = spec[phase]
        try:
            data = probe(self.family)
        except Exception as exc:
            return {"status": NOT_AVAILABLE,
                    "reason": "the verification probe failed: " + exc.__class__.__name__,
                    "measured_at": _now()}
        status = "ok" if not data.get("available") is False else NOT_AVAILABLE
        return {"status": status, "measured_at": _now(), "data": data}

    def before(self, key: str, arguments: dict, context) -> dict:
        return self._probe(key, "before")

    def after(self, key: str, arguments: dict, context, *, ok: bool,
              before: Optional[dict]) -> dict:
        result = {
            "verification_tool": key,
            "execution_ok": bool(ok),
            "verified_at": _now(),
        }
        if not ok:
            result.update({"status": SKIPPED,
                           "reason": "the action did not execute successfully; "
                                     "verification was not attempted"})
            return result
        if before is None or before.get("status") != "ok":
            result.update({"status": NOT_AVAILABLE,
                           "reason": "no usable before-action measurement was captured"})
            return result
        after = self._probe(key, "after")
        result["before"] = before.get("data")
        result["after"] = after.get("data")
        if after.get("status") != "ok":
            result.update({"status": NOT_AVAILABLE,
                           "reason": after.get("reason") or
                                     "the after-action measurement is unavailable"})
            return result
        compare = VERIFICATION_SPECS[key]["compare"]
        try:
            status, reason = compare(before.get("data") or {}, after.get("data") or {})
        except Exception:
            status, reason = INCONCLUSIVE, "the measurements could not be compared"
        result.update({"status": status, "reason": reason})
        return result
