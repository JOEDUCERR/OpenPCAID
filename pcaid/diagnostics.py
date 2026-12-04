"""
diagnostics.py - the Phase 2 diagnostic registry and read-only collectors.

Phase 1 kept its checks in checks.py as human-readable text.  Phase 2 adds a
single, central registry around them:

  * every tool has metadata (category, supported systems, permission class,
    timeout, output cap, privacy classification, availability and failure
    behaviour),
  * every new check returns a structured result instead of free text,
  * measurements that are not available are reported as unavailable, never as
    zero,
  * command execution stays list-based and shell-free.

The old checks remain in checks.py and are still tested directly.  This module
wraps them for the model (including a short human summary), so existing
behaviour is preserved while the report engine gets machine-readable evidence.
"""
from __future__ import annotations

import ctypes
import glob
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from . import checks
from .permissions import READ_ONLY
from .toolbox import Tool, ToolContext

# Structured status values. "not_applicable" means the check itself is valid but
# the hardware is absent (for example a desktop with no battery).
SUCCESS = "success"
PARTIAL = "partial"
UNSUPPORTED = "unsupported"
UNAVAILABLE = "unavailable"
PERMISSION_DENIED = "permission_denied"
TIMEOUT = "timeout"
NOT_APPLICABLE = "not_applicable"
ERROR = "error"


class DiagnosticError(Exception):
    """Base class for a collector that cannot return a measurement."""

    status = UNAVAILABLE
    code = "unavailable"

    def __init__(self, message: str, *, code: Optional[str] = None):
        super().__init__(message)
        if code:
            self.code = code


class UnsupportedDiagnostic(DiagnosticError):
    status = UNSUPPORTED
    code = "unsupported_platform"


class PermissionDiagnostic(DiagnosticError):
    status = PERMISSION_DENIED
    code = "permission_denied"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def make_result(
    tool: str,
    platform_name: str,
    started: float,
    *,
    data=None,
    status: str = SUCCESS,
    warnings: Optional[list] = None,
    errors: Optional[list] = None,
    complete: bool = True,
) -> dict:
    """Build the common structured result shape used by every new check."""
    return {
        "tool": tool,
        "status": status,
        "platform": platform_name,
        "collected_at": utc_now(),
        "duration_ms": max(0, int((time.monotonic() - started) * 1000)),
        "data": data if data is not None else {},
        "warnings": list(warnings or []),
        "errors": list(errors or []),
        "complete": bool(complete),
    }


def _safe_float(value, minimum: Optional[float] = None,
                maximum: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def _safe_int(value, minimum: Optional[int] = None,
              maximum: Optional[int] = None) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def _read_text(path: str) -> Optional[str]:
    return checks._read(path)


def _command_available(name: str) -> bool:
    return shutil.which(name) is not None


def _short(text: Optional[str], limit: int = 300) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


# ---------------------------------------------------------------------------
# CPU and performance
# ---------------------------------------------------------------------------

def parse_proc_stat(text: str) -> dict:
    """Parse /proc/stat CPU lines into totals and per-core idle/total ticks."""
    cores = []
    for line in (text or "").splitlines():
        if not re.match(r"^cpu\d+\s", line):
            continue
        parts = line.split()
        try:
            values = [int(part) for part in parts[1:]]
        except ValueError:
            continue
        if len(values) < 4:
            continue
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        cores.append({"name": parts[0], "total": total, "idle": idle})
    return {"cores": cores}


def _cpu_times() -> dict:
    text = _read_text("/proc/stat") or ""
    return parse_proc_stat(text)


def _cpu_delta(before: dict, after: dict) -> tuple:
    old = {core["name"]: core for core in before.get("cores", [])}
    new = {core["name"]: core for core in after.get("cores", [])}
    per_core = []
    total_delta = 0
    idle_delta = 0
    for name, current in new.items():
        previous = old.get(name)
        if previous is None:
            continue
        delta_total = current["total"] - previous["total"]
        delta_idle = current["idle"] - previous["idle"]
        if delta_total <= 0:
            continue
        total_delta += delta_total
        idle_delta += delta_idle
        percent = 100.0 * (delta_total - delta_idle) / delta_total
        per_core.append({"core": name, "percent": round(max(0.0, min(100.0, percent)), 1)})
    overall = None
    if total_delta > 0:
        overall = 100.0 * (total_delta - idle_delta) / total_delta
        overall = round(max(0.0, min(100.0, overall)), 1)
    return overall, per_core


def parse_ps_pcpu(text: str) -> list:
    """Parse `ps -eo pcpu=,comm=` into (name, percent), ignoring headers."""
    entries = []
    for line in (text or "").splitlines():
        match = re.match(r"^\s*([\d.]+)\s+(.+?)\s*$", line)
        if not match:
            continue
        percent = _safe_float(match.group(1), 0, 10000)
        name = match.group(2).strip()
        if percent is None or not name or name.lower() in ("comm", "command", "%cpu"):
            continue
        entries.append((name, percent))
    return entries


def group_cpu_processes(entries: list, limit: int = 10) -> list:
    totals = {}
    for name, percent in entries:
        short = os.path.basename(name.replace("\\", "/")).lower()
        short = re.sub(r"\.exe$", "", short)
        if not short:
            continue
        totals[short] = totals.get(short, 0.0) + percent
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return [{"name": name, "percent": round(value, 1)} for name, value in ranked[:limit]]


def _load_average_linux() -> Optional[dict]:
    text = _read_text("/proc/loadavg")
    if not text:
        return None
    parts = text.split()
    values = [_safe_float(part, 0) for part in parts[:3]]
    if any(value is None for value in values):
        return None
    return {"one": values[0], "five": values[1], "fifteen": values[2],
            "running_tasks": parts[3] if len(parts) > 3 else None}


def _load_average_macos() -> Optional[dict]:
    ok, out, _ = checks._run(["sysctl", "-n", "vm.loadavg"], timeout=5)
    if not ok:
        return None
    numbers = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", out)[:3]]
    if len(numbers) != 3:
        return None
    return {"one": numbers[0], "five": numbers[1], "fifteen": numbers[2],
            "running_tasks": None}


def _saturation(overall: Optional[float], load: Optional[dict],
                logical_cores: Optional[int]) -> str:
    if overall is not None:
        if overall >= 90:
            return "high"
        if overall >= 75:
            return "moderate"
        return "normal"
    if load and logical_cores:
        per_core = load.get("one", 0) / max(1, logical_cores)
        if per_core >= 1.5:
            return "high"
        if per_core >= 1.0:
            return "moderate"
        return "normal"
    return "unknown"


def _cpu_linux(interval: float = 0.3) -> dict:
    before = _cpu_times()
    if before.get("cores"):
        time.sleep(max(0.05, min(interval, 1.0)))
        after = _cpu_times()
        overall, per_core = _cpu_delta(before, after)
        measurement = "sampled_interval"
    else:
        overall, per_core = None, []
        measurement = "unavailable"
    load = _load_average_linux()
    ok, out, _ = checks._run(["ps", "-eo", "pcpu=,comm="], timeout=10)
    top = group_cpu_processes(parse_ps_pcpu(out)) if ok else []
    logical = os.cpu_count()
    return {
        "overall_percent": overall,
        "per_core_percent": per_core if per_core else None,
        "load_average": load,
        "top_processes": top,
        "sampling_seconds": interval if measurement == "sampled_interval" else None,
        "measurement_kind": measurement,
        "logical_cores": logical,
        "saturation": _saturation(overall, load, logical),
    }


def _cpu_macos(interval: float = 1.0) -> dict:
    overall = None
    ok, out, _ = checks._run(["top", "-l", "2", "-n", "0", "-s", "1"], timeout=8)
    if ok:
        matches = re.findall(r"CPU usage:\s*([\d.]+)% user,\s*([\d.]+)% sys,\s*([\d.]+)% idle",
                             out)
        if matches:
            user, system, _idle = matches[-1]
            overall = round(float(user) + float(system), 1)
    load = _load_average_macos()
    ok, out, _ = checks._run(["ps", "-axo", "pcpu=,comm="], timeout=10)
    top = group_cpu_processes(parse_ps_pcpu(out)) if ok else []
    logical = os.cpu_count()
    return {
        "overall_percent": overall,
        "per_core_percent": None,
        "load_average": load,
        "top_processes": top,
        "sampling_seconds": interval if overall is not None else None,
        "measurement_kind": "sampled_interval" if overall is not None else "unavailable",
        "logical_cores": logical,
        "saturation": _saturation(overall, load, logical),
    }


def _windows_perf() -> dict:
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$cores=@(Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor | "
        "Select-Object Name,PercentProcessorTime);"
        "$procs=@(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | "
        "Select-Object Name,PercentProcessorTime,IDProcess);"
        "$load=(Get-CimInstance Win32_Processor | "
        "Measure-Object -Property LoadPercentage -Average).Average;"
        "@{cores=$cores;procs=$procs;load=$load} | ConvertTo-Json -Depth 3 -Compress"
    )
    ok, out, _ = checks._run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
    if not ok or not out:
        return {}
    try:
        data = json.loads(out.lstrip("\ufeff"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _cpu_windows() -> dict:
    raw = _windows_perf()
    cores_raw = raw.get("cores")
    if isinstance(cores_raw, dict):
        cores_raw = [cores_raw]
    per_core = []
    overall = None
    for item in cores_raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "")
        value = _safe_float(item.get("PercentProcessorTime"), 0, 100)
        if value is None:
            continue
        if name == "_Total":
            overall = round(value, 1)
        elif name.isdigit():
            per_core.append({"core": f"cpu{name}", "percent": round(value, 1)})
    procs_raw = raw.get("procs")
    if isinstance(procs_raw, dict):
        procs_raw = [procs_raw]
    entries = []
    for item in procs_raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "")
        value = _safe_float(item.get("PercentProcessorTime"), 0, 10000)
        if name and value is not None and name not in ("_Total", "Idle"):
            entries.append((name, value))
    load = None
    if raw.get("load") is not None:
        value = _safe_float(raw.get("load"), 0, 100)
        if value is not None:
            load = {"one": None, "five": None, "fifteen": None,
                    "running_tasks": None, "processor_load_percent": value}
    logical = os.cpu_count()
    return {
        "overall_percent": overall,
        "per_core_percent": per_core or None,
        "load_average": load,
        "top_processes": group_cpu_processes(entries),
        "sampling_seconds": None,
        "measurement_kind": "instantaneous" if overall is not None else "unavailable",
        "logical_cores": logical,
        "saturation": _saturation(overall, load, logical),
        "note": "Windows process CPU counters can exceed 100% on multi-core systems.",
    }


def collect_cpu_performance(family: str, interval: float = 0.3) -> dict:
    family = family or platform.system()
    if family == "Windows":
        return _cpu_windows()
    if family == "Darwin":
        return _cpu_macos(interval=max(interval, 0.5))
    if family == "Linux":
        return _cpu_linux(interval=interval)
    raise UnsupportedDiagnostic(f"CPU diagnostics are not implemented for {family or 'this system'}.")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

_SIZE_UNITS = {"B": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3,
               "T": 1024 ** 4, "P": 1024 ** 5}


def parse_size_bytes(text: str) -> Optional[int]:
    match = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([BKMGTP])?i?B?\s*$", str(text or ""),
                     re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "B").upper()
    return int(number * _SIZE_UNITS[unit])


def parse_df_kb(text: str) -> list:
    """Parse `df -kP`: device, total, used, available, percent, mount."""
    rows = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0] in ("Filesystem", "File system"):
            continue
        mount = " ".join(parts[5:])
        rows.append({
            "device": parts[0],
            "total_bytes": (_safe_int(parts[1]) or 0) * 1024,
            "used_bytes": (_safe_int(parts[2]) or 0) * 1024,
            "available_bytes": (_safe_int(parts[3]) or 0) * 1024,
            "use_percent": _safe_float(str(parts[4]).rstrip("%"), 0, 100),
            "mount": mount,
        })
    return rows


def parse_df_inodes(text: str) -> dict:
    result = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0] in ("Filesystem", "File system"):
            continue
        mount = " ".join(parts[5:])
        result[mount] = {
            "inodes_total": _safe_int(parts[1], 0),
            "inodes_used": _safe_int(parts[2], 0),
            "inodes_free": _safe_int(parts[3], 0),
            "inodes_use_percent": _safe_float(str(parts[4]).rstrip("%"), 0, 100),
        }
    return result


def parse_mounts_linux(text: str) -> list:
    mounts = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        options = parts[3].split(",")
        mounts.append({"device": parts[0], "mount": parts[1], "fstype": parts[2],
                       "read_only": "ro" in options})
    return mounts


def parse_mount_macos(text: str) -> list:
    mounts = []
    pattern = re.compile(r"^(.+?) on (.+?) \(([^,)]+)(?:,\s*([^)]*))?\)")
    for line in (text or "").splitlines():
        match = pattern.match(line)
        if not match:
            continue
        device, mount, fstype, options = match.groups()
        mounts.append({"device": device, "mount": mount, "fstype": fstype,
                       "read_only": "read-only" in (options or "").lower()})
    return mounts


def _windows_filesystems() -> list:
    try:
        drives_mask = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        return []
    rows = []
    for index, letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
        if not (drives_mask >> index) & 1:
            continue
        root = f"{letter}:\\"
        free = ctypes.c_ulonglong(0)
        total = ctypes.c_ulonglong(0)
        ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(root), ctypes.byref(free), ctypes.byref(total), None)
        if not ok or total.value <= 0:
            continue
        used = max(0, total.value - free.value)
        rows.append({
            "device": f"{letter}:",
            "mount": root,
            "fstype": None,
            "total_bytes": int(total.value),
            "used_bytes": int(used),
            "available_bytes": int(free.value),
            "use_percent": round(100.0 * used / total.value, 1),
            "read_only": False,
        })
    return rows


def _filesystems(family: str) -> tuple:
    warnings = []
    if family == "Windows":
        return _windows_filesystems(), warnings
    ok, out, err = checks._run(["df", "-kP"], timeout=15)
    if not ok:
        raise DiagnosticError("Could not read filesystem capacity: " +
                              (_short(err) or "df failed"), code="df_failed")
    rows = parse_df_kb(out)
    inode_rows = {}
    if family != "Windows":
        ok_inodes, inode_out, _ = checks._run(["df", "-iP"], timeout=15)
        if ok_inodes:
            inode_rows = parse_df_inodes(inode_out)
        else:
            warnings.append("Inode information is not available on this system.")
    mounts = {}
    if family == "Linux":
        mount_text = _read_text("/proc/mounts") or ""
        mount_rows = parse_mounts_linux(mount_text)
    elif family == "Darwin":
        ok_mount, mount_text, _ = checks._run(["mount"], timeout=10)
        mount_rows = parse_mount_macos(mount_text) if ok_mount else []
    else:
        mount_rows = []
    for row in mount_rows:
        mounts[row["mount"]] = row
    for row in rows:
        info = inode_rows.get(row["mount"]) or {}
        row.update(info)
        mount_info = mounts.get(row["mount"]) or {}
        row["fstype"] = mount_info.get("fstype")
        row["read_only"] = bool(mount_info.get("read_only"))
    return rows, warnings


def _smart_health(family: str, rows: list) -> dict:
    devices = []
    for row in rows[:4]:
        device = row.get("device")
        if not device or not str(device).startswith("/dev/"):
            continue
        devices.append(str(device))
    if family == "Windows":
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "Get-PhysicalDisk | Select-Object FriendlyName,HealthStatus,"
            "OperationalStatus,MediaType,Size | ConvertTo-Json -Depth 3 -Compress"
        )
        ok, out, _ = checks._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
        if not ok or not out:
            return {"status": UNAVAILABLE, "source": "windows_storage",
                    "reason": "Physical disk health is not available to this user."}
        try:
            data = json.loads(out.lstrip("\ufeff"))
        except json.JSONDecodeError:
            return {"status": UNAVAILABLE, "source": "windows_storage",
                    "reason": "The disk health response could not be read."}
        if isinstance(data, dict):
            data = [data]
        disks = []
        for item in data or []:
            if not isinstance(item, dict):
                continue
            disks.append({
                "name": item.get("FriendlyName"),
                "health": item.get("HealthStatus"),
                "operational": item.get("OperationalStatus"),
                "media": item.get("MediaType"),
                "size_bytes": _safe_int(item.get("Size"), 0),
            })
        return {"status": SUCCESS if disks else UNAVAILABLE, "source": "windows_storage",
                "devices": disks}

    if not _command_available("smartctl"):
        return {"status": UNAVAILABLE, "source": "smartctl",
                "reason": "smartctl is not installed; disk health was not read."}
    devices = devices[:2]
    results = []
    for device in devices:
        ok, out, err = checks._run(["smartctl", "-H", "-j", device], timeout=6)
        if not ok and not out:
            text = (err or "").lower()
            if "permission denied" in text or "operation not permitted" in text:
                return {"status": PERMISSION_DENIED, "source": "smartctl",
                        "reason": "Reading SMART data needs higher privileges; "
                                  "pcaid does not elevate."}
            results.append({"device": device, "status": UNAVAILABLE,
                            "reason": _short(err) or "smartctl failed"})
            continue
        passed = None
        try:
            payload = json.loads(out)
            passed = (payload.get("smart_status") or {}).get("passed")
        except (ValueError, AttributeError):
            match = re.search(r"(PASSED|FAILED|OK)", out or "", re.IGNORECASE)
            if match:
                passed = match.group(1).upper() in ("PASSED", "OK")
        results.append({"device": device,
                        "status": SUCCESS if passed is not None else UNAVAILABLE,
                        "passed": passed,
                        "reason": None if passed is not None else "SMART status was not reported"})
    if not results:
        return {"status": UNAVAILABLE, "source": "smartctl",
                "reason": "No physical device was available for a SMART check."}
    overall = SUCCESS if any(item["passed"] is not None for item in results) else UNAVAILABLE
    return {"status": overall, "source": "smartctl", "devices": results}


def _storage_errors(family: str) -> dict:
    if family == "Linux":
        ok, out, err = checks._run(
            ["journalctl", "-k", "-p", "err", "--since", "-24h", "-n", "5", "--no-pager"],
            timeout=15)
        if not ok:
            return {"status": UNAVAILABLE, "reason": _short(err) or "journalctl unavailable"}
        lines = [line.strip() for line in out.splitlines() if line.strip()][-5:]
        return {"status": SUCCESS, "lines": lines}
    if family == "Windows":
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "$start=(Get-Date).AddHours(-24);"
            "Get-WinEvent -FilterHashtable @{LogName='System';Level=1,2;StartTime=$start} "
            "-MaxEvents 40 | Where-Object {$_.ProviderName -match 'disk|stor|ntfs|volmgr'} | "
            "Select-Object -First 5 | ForEach-Object { \"$($_.TimeCreated.ToString('yyyy-MM-dd HH:mm')) "
            "[$($_.ProviderName)] $($_.Message -replace '\\s+',' ')\" }"
        )
        ok, out, err = checks._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=30)
        if not ok and not out:
            return {"status": UNAVAILABLE, "reason": _short(err) or "event log unavailable"}
        lines = [line.strip() for line in out.splitlines() if line.strip()][:5]
        return {"status": SUCCESS, "lines": lines}
    return {"status": UNAVAILABLE, "reason": "Storage error events are not collected on this system."}


def collect_storage_health(family: str) -> dict:
    family = family or platform.system()
    filesystems, warnings = _filesystems(family)
    health = _smart_health(family, filesystems)
    errors = _storage_errors(family)
    if health.get("status") != SUCCESS:
        warnings.append(health.get("reason") or "Disk health is not available.")
    return {
        "filesystems": filesystems,
        "disk_health": health,
        "recent_storage_errors": errors,
        "warnings": warnings,
        "status": SUCCESS if filesystems else UNAVAILABLE,
    }


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

def parse_ip_brief_addr(text: str) -> list:
    adapters = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name, state = parts[0], parts[1]
        addresses = parts[2:]
        ipv4 = [item.split("/", 1)[0] for item in addresses if ":" not in item]
        ipv6 = [item.split("/", 1)[0] for item in addresses if ":" in item]
        adapters.append({"name": name, "state": state, "ipv4": ipv4, "ipv6": ipv6})
    return adapters


def parse_ifconfig(text: str) -> list:
    adapters = []
    current = None
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if line and not line[0].isspace() and ":" in line:
            name = line.split(":", 1)[0]
            current = {"name": name, "state": "unknown", "ipv4": [], "ipv6": []}
            adapters.append(current)
            if "UP" in line:
                current["state"] = "UP"
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith("status:"):
            current["state"] = stripped.split(":", 1)[1].strip().upper()
        elif stripped.startswith("inet "):
            parts = stripped.split()
            if len(parts) > 1:
                current["ipv4"].append(parts[1])
        elif stripped.startswith("inet6 "):
            parts = stripped.split()
            if len(parts) > 1:
                current["ipv6"].append(parts[1].split("%", 1)[0])
    return adapters


def parse_resolv_conf(text: str) -> list:
    servers = []
    for line in (text or "").splitlines():
        match = re.match(r"^\s*nameserver\s+(\S+)", line)
        if not match:
            continue
        try:
            servers.append(str(ipaddress.ip_address(match.group(1))))
        except ValueError:
            continue
    return servers[:6]


def parse_scutil_dns(text: str) -> list:
    servers = re.findall(r"nameserver\[\d+\]\s*:\s*([0-9a-fA-F:.]+)", text or "")
    unique = []
    for value in servers:
        try:
            value = str(ipaddress.ip_address(value))
        except ValueError:
            continue
        if value not in unique:
            unique.append(value)
    return unique[:6]


def parse_default_route_linux(text: str) -> Optional[dict]:
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts or parts[0] != "default":
            continue
        gateway = None
        interface = None
        if "via" in parts:
            index = parts.index("via")
            if index + 1 < len(parts):
                gateway = parts[index + 1]
        if "dev" in parts:
            index = parts.index("dev")
            if index + 1 < len(parts):
                interface = parts[index + 1]
        return {"gateway": gateway, "interface": interface}
    return None


def parse_default_route_macos(text: str) -> Optional[dict]:
    gateway = None
    interface = None
    for line in (text or "").splitlines():
        match = re.match(r"^\s*(gateway|interface):\s*(\S+)", line)
        if match:
            if match.group(1) == "gateway":
                gateway = match.group(2)
            else:
                interface = match.group(2)
    return {"gateway": gateway, "interface": interface} if (gateway or interface) else None


def _windows_network() -> dict:
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$adapters=@(Get-NetAdapter | Select-Object Name,Status,LinkSpeed,InterfaceDescription);"
        "$cfg=@(Get-NetIPConfiguration | Select-Object InterfaceAlias,InterfaceDescription,"
        "@{n='IPv4';e={@($_.IPv4Address.IPAddress)}},"
        "@{n='IPv6';e={@($_.IPv6Address.IPAddress)}},"
        "@{n='Gateway';e={@($_.IPv4DefaultGateway.NextHop)}},"
        "@{n='DNS';e={@($_.DNSServer.ServerAddresses)}});"
        "@{adapters=$adapters;config=$cfg} | ConvertTo-Json -Depth 5 -Compress"
    )
    ok, out, _ = checks._run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=25)
    if not ok or not out:
        return {}
    try:
        data = json.loads(out.lstrip("\ufeff"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _network_adapters(family: str) -> tuple:
    warnings = []
    if family == "Windows":
        raw = _windows_network()
        adapters = []
        for item in _as_list(raw.get("adapters")):
            if not isinstance(item, dict):
                continue
            status = str(item.get("Status") or "unknown").lower()
            adapters.append({
                "name": item.get("Name"),
                "state": "UP" if status == "up" else status.upper(),
                "link_speed": item.get("LinkSpeed"),
                "description": item.get("InterfaceDescription"),
                "ipv4": [], "ipv6": [],
                "wireless": "wi-fi" in str(item.get("InterfaceDescription") or "").lower()
                            or "wireless" in str(item.get("InterfaceDescription") or "").lower(),
            })
        configs = []
        for item in _as_list(raw.get("config")):
            if not isinstance(item, dict):
                continue
            configs.append({
                "name": item.get("InterfaceAlias"),
                "ipv4": [str(x) for x in _as_list(item.get("IPv4")) if x],
                "ipv6": [str(x).split("%", 1)[0] for x in _as_list(item.get("IPv6")) if x],
                "gateways": [str(x) for x in _as_list(item.get("Gateway")) if x],
                "dns": [str(x) for x in _as_list(item.get("DNS")) if x],
            })
        by_name = {item.get("name"): item for item in adapters}
        for config in configs:
            adapter = by_name.get(config["name"])
            if adapter is not None:
                adapter["ipv4"] = config["ipv4"]
                adapter["ipv6"] = config["ipv6"]
        default = next((cfg for cfg in configs if cfg.get("gateways")), None)
        dns = []
        for config in configs:
            for server in config.get("dns", []):
                if server not in dns:
                    dns.append(server)
        return {
            "adapters": adapters,
            "default_route": ({"gateway": default["gateways"][0],
                               "interface": default.get("name")} if default else None),
            "dns_servers": dns[:6],
        }, warnings

    if family == "Darwin":
        ok, out, err = checks._run(["ifconfig", "-a"], timeout=10)
        adapters = parse_ifconfig(out) if ok else []
        ok_route, route_out, _ = checks._run(["route", "-n", "get", "default"], timeout=5)
        default = parse_default_route_macos(route_out) if ok_route else None
        ok_dns, dns_out, _ = checks._run(["scutil", "--dns"], timeout=8)
        dns = parse_scutil_dns(dns_out) if ok_dns else []
        if not ok:
            warnings.append("Network adapters could not be read: " + (_short(err) or "ifconfig failed"))
        return {"adapters": adapters, "default_route": default,
                "dns_servers": dns}, warnings

    if family == "Linux":
        ok, out, err = checks._run(["ip", "-brief", "addr"], timeout=8)
        if ok:
            adapters = parse_ip_brief_addr(out)
        else:
            ok_if, if_out, _ = checks._run(["ifconfig", "-a"], timeout=10)
            adapters = parse_ifconfig(if_out) if ok_if else []
            if not ok_if:
                warnings.append("Network adapters could not be read: " +
                                (_short(err) or "ip/ifconfig unavailable"))
        ok_route, route_out, _ = checks._run(["ip", "route", "show", "default"], timeout=5)
        default = parse_default_route_linux(route_out) if ok_route else None
        dns = parse_resolv_conf(_read_text("/etc/resolv.conf") or "")
        return {"adapters": adapters, "default_route": default,
                "dns_servers": dns}, warnings

    raise UnsupportedDiagnostic(f"Network diagnostics are not implemented for {family or 'this system'}.")


def _ping_gateway(family: str, gateway: Optional[str]) -> Optional[bool]:
    if not gateway:
        return None
    try:
        ipaddress.ip_address(str(gateway))
    except ValueError:
        return None
    if not _command_available("ping"):
        return None
    if family == "Windows":
        command = ["ping", "-n", "1", "-w", "1000", str(gateway)]
    elif family == "Darwin":
        command = ["ping", "-c", "1", "-t", "1", str(gateway)]
    else:
        command = ["ping", "-c", "1", "-W", "1", str(gateway)]
    ok, _out, _err = checks._run(command, timeout=4)
    return ok


def _wifi_status(family: str, adapters: list) -> dict:
    if family == "Linux":
        wifi_name = None
        for adapter in adapters:
            name = adapter.get("name") or ""
            if name.startswith(("wl", "wlan", "wlp", "wifi")):
                wifi_name = name
                break
        if not wifi_name:
            return {"status": "not_available", "reason": "No wireless interface was detected."}
        signal = None
        if _command_available("iw"):
            ok, out, _ = checks._run(["iw", "dev", wifi_name, "link"], timeout=4)
            if ok:
                match = re.search(r"signal:\s*(-?\d+)\s*dBm", out)
                if match:
                    dbm = int(match.group(1))
                    signal = max(0, min(100, int((dbm + 100) * 2)))
        return {"status": "available", "interface": wifi_name,
                "signal_percent": signal,
                "signal_note": "Signal is an estimate from dBm." if signal is not None else
                               "Signal strength is not available."}
    if family == "Windows":
        ok, out, _ = checks._run(["netsh", "wlan", "show", "interfaces"], timeout=8)
        if not ok:
            return {"status": "not_available", "reason": "The wireless interface was not reported."}
        state = re.search(r"^\s*State\s*:\s*(.+)$", out, re.MULTILINE)
        signal = re.search(r"^\s*Signal\s*:\s*(\d+)%", out, re.MULTILINE)
        return {"status": "available",
                "connected": bool(state and "connected" in state.group(1).lower()),
                "state": state.group(1).strip() if state else None,
                "signal_percent": int(signal.group(1)) if signal else None}
    if family == "Darwin":
        ok, out, _ = checks._run(["networksetup", "-listallhardwareports"], timeout=8)
        wireless = "Wi-Fi" in (out or "") or "AirPort" in (out or "")
        return {"status": "available" if wireless else "not_available",
                "signal_percent": None,
                "signal_note": "macOS does not expose Wi-Fi signal strength to a standard user."}
    return {"status": "not_available", "reason": "Wireless status is not collected on this system."}


def _system_proxy(family: str) -> dict:
    names = [name for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                               "http_proxy", "https_proxy", "all_proxy")
             if os.environ.get(name)]
    result = {"configured": bool(names), "source": "environment" if names else None,
              "variable_names": names}
    if family == "Darwin":
        ok, out, _ = checks._run(["scutil", "--proxy"], timeout=5)
        if ok:
            enabled = any(re.search(rf"{key}\s*:\s*1", out)
                          for key in ("HTTPEnable", "HTTPSEnable", "ProxyAutoConfigEnable"))
            if enabled:
                result.update({"configured": True, "source": "system",
                               "variable_names": result["variable_names"]})
    elif family == "Windows":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                 r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
            try:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if int(enabled or 0):
                    result.update({"configured": True, "source": "system"})
            finally:
                key.Close()
        except (ImportError, OSError, ValueError, TypeError):
            pass
    return result


def collect_network_layers(family: str, *, probe_external: bool = True,
                           probe_dns: bool = True,
                           ping_gateway: bool = True,
                           timeout: float = 3.0) -> dict:
    family = family or platform.system()
    layers = []
    warnings = []
    info, layer_warnings = _network_adapters(family)
    warnings.extend(layer_warnings)
    adapters = info.get("adapters") or []
    active = [adapter for adapter in adapters
              if str(adapter.get("state") or "").upper() in ("UP", "ACTIVE")]
    layers.append({"layer": "adapter", "status": SUCCESS if adapters else UNAVAILABLE,
                   "detail": {"count": len(adapters), "active": len(active),
                              "adapters": adapters[:8]}})
    if not active:
        assessment = "ADAPTER_DISCONNECTED"
        layers.append({"layer": "ip_configuration", "status": UNAVAILABLE,
                       "detail": {"reason": "No connected adapter was found."}})
        layers.append({"layer": "default_gateway", "status": UNAVAILABLE,
                       "detail": {"reason": "No connected adapter was found."}})
        layers.append({"layer": "dns_configuration", "status": UNAVAILABLE,
                       "detail": {"reason": "No connected adapter was found."}})
        layers.append({"layer": "dns_resolution", "status": UNAVAILABLE,
                       "detail": {"reason": "No connected adapter was found."}})
        layers.append({"layer": "external_connectivity", "status": UNAVAILABLE,
                       "detail": {"reason": "No connected adapter was found."}})
        return {"layers": layers, "adapters": adapters,
                "default_route": info.get("default_route"),
                "dns_servers": info.get("dns_servers") or [],
                "wifi": _wifi_status(family, adapters),
                "proxy": _system_proxy(family),
                "assessment": assessment,
                "restricted_network_suspected": False,
                "proxy_restriction_suspected": False,
                "warnings": warnings}

    has_ip = any(adapter.get("ipv4") or adapter.get("ipv6") for adapter in active)
    layers.append({"layer": "ip_configuration",
                   "status": SUCCESS if has_ip else UNAVAILABLE,
                   "detail": {"configured": has_ip}})
    route = info.get("default_route")
    gateway = (route or {}).get("gateway")
    dns_servers = info.get("dns_servers") or []
    layers.append({"layer": "default_gateway",
                   "status": SUCCESS if gateway else UNAVAILABLE,
                   "detail": route or {"reason": "No default route was reported."}})
    layers.append({"layer": "dns_configuration",
                   "status": SUCCESS if dns_servers else UNAVAILABLE,
                   "detail": {"servers": dns_servers,
                              "reason": None if dns_servers else "No DNS server was reported."}})

    gateway_reachable = _ping_gateway(family, gateway) if ping_gateway else None
    if ping_gateway:
        layers.append({"layer": "gateway_reachability",
                       "status": (SUCCESS if gateway_reachable else
                                  UNAVAILABLE if gateway_reachable is None else
                                  "failed"),
                       "detail": {"reachable": gateway_reachable, "gateway": gateway}})

    dns_ok = None
    if probe_dns:
        try:
            socket.getaddrinfo("example.com", 443, proto=socket.IPPROTO_TCP)
            dns_ok = True
        except OSError:
            dns_ok = False
    layers.append({"layer": "dns_resolution",
                   "status": (SUCCESS if dns_ok else
                              UNAVAILABLE if dns_ok is None else "failed"),
                   "detail": {"policy_name": "example.com", "resolved": dns_ok}})

    external = None
    if probe_external:
        try:
            with socket.create_connection(("1.1.1.1", 443), timeout=timeout):
                external = True
        except OSError:
            external = False
    layers.append({"layer": "external_connectivity",
                   "status": (SUCCESS if external else
                              UNAVAILABLE if external is None else "failed"),
                   "detail": {"policy_address": "1.1.1.1:443", "connected": external}})

    proxy = _system_proxy(family)
    proxy_restriction = bool(external is False and proxy.get("configured"))
    restricted = bool(dns_ok is True and external is False and not proxy.get("configured"))
    layers.append({"layer": "proxy_and_restrictions",
                   "status": SUCCESS,
                   "detail": {"proxy_configured": proxy.get("configured", False),
                              "proxy_restriction_suspected": proxy_restriction,
                              "captive_or_restricted_network_suspected": restricted}})

    if not active:
        assessment = "ADAPTER_DISCONNECTED"
    elif not has_ip:
        assessment = "NO_VALID_IP"
    elif gateway_reachable is False:
        assessment = "GATEWAY_UNREACHABLE"
    elif dns_ok is False:
        assessment = "DNS_RESOLUTION_FAILED"
    elif external is False:
        assessment = "PROXY_RESTRICTION" if proxy.get("configured") else \
                     "EXTERNAL_CONNECTIVITY_FAILED"
    elif external is True and dns_ok is True:
        assessment = "OK"
    else:
        assessment = "INCONCLUSIVE"

    if gateway_reachable is False:
        warnings.append("The default gateway did not answer a single bounded ping.")
    if external is False and proxy.get("configured"):
        warnings.append("A proxy is configured; direct connection failure does not "
                        "by itself mean the internet is unavailable.")
    return {
        "layers": layers,
        "adapters": adapters,
        "default_route": route,
        "dns_servers": dns_servers,
        "gateway_reachable": gateway_reachable,
        "dns_resolution_ok": dns_ok,
        "external_connectivity_ok": external,
        "wifi": _wifi_status(family, adapters),
        "proxy": proxy,
        "assessment": assessment,
        "restricted_network_suspected": restricted,
        "proxy_restriction_suspected": proxy_restriction,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------

SELECTED_LINUX_SERVICES = ("cups", "NetworkManager", "systemd-resolved", "ssh", "bluetooth")
SELECTED_WINDOWS_SERVICES = ("Spooler", "Dnscache", "wuauserv", "AudioSrv", "BITS")


def parse_systemctl_failed(text: str) -> list:
    units = []
    for line in (text or "").splitlines():
        match = re.match(r"^\s*([^\s]+)\s+loaded\s+failed", line)
        if match:
            units.append(match.group(1))
    return units[:20]


def collect_system_services(family: str) -> dict:
    family = family or platform.system()
    warnings = []
    if family == "Linux":
        if not _command_available("systemctl"):
            raise UnsupportedDiagnostic("systemd is not available on this Linux system.",
                                        code="systemd_missing")
        ok, out, err = checks._run(
            ["systemctl", "--failed", "--no-pager", "--plain", "--no-legend"], timeout=10)
        if not ok:
            raise DiagnosticError("Could not read systemd unit state: " +
                                  (_short(err) or "systemctl failed"), code="systemctl_failed")
        failed = parse_systemctl_failed(out)
        services = []
        for name in SELECTED_LINUX_SERVICES:
            ok_state, state, _ = checks._run(
                ["systemctl", "is-active", name], timeout=4)
            value = (state or "").strip()
            if value in ("", "unknown"):
                services.append({"name": name, "state": "not_installed",
                                 "expected_running": None})
                continue
            services.append({"name": name, "state": value,
                             "expected_running": None})
        anomalies = [{"name": unit, "reason": "systemd unit is in the failed state"}
                     for unit in failed]
        return {"failed_units": failed, "services": services, "anomalies": anomalies,
                "assessment": "FAILED_UNITS_PRESENT" if failed else "NO_FAILED_UNITS",
                "warnings": warnings}
    if family == "Windows":
        selected = ",".join(f"'{name}'" for name in SELECTED_WINDOWS_SERVICES)
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            f"$names=@({selected});"
            "$selected=@($names | ForEach-Object { $s=Get-Service -Name $_; "
            "if($s){[pscustomobject]@{name=$s.Name;state=$s.Status.ToString();"
            "start_type=$s.StartType.ToString();expected_running=($s.StartType -eq 'Automatic')}}});"
            "$stopped=@(Get-Service | Where-Object {$_.Status -eq 'Stopped' -and "
            "$_.StartType -eq 'Automatic'} | Select-Object -First 20 | "
            "ForEach-Object {[pscustomobject]@{name=$_.Name;state=$_.Status.ToString();"
            "start_type=$_.StartType.ToString();expected_running=$true}});"
            "$failed=@(Get-Service | Where-Object {$_.Status -eq 'Stopped' -and "
            "$_.StartType -eq 'Automatic'} | Select-Object -First 20 -ExpandProperty Name);"
            "@{selected=$selected;stopped=$stopped;failed=$failed} | "
            "ConvertTo-Json -Depth 4 -Compress"
        )
        ok, out, err = checks._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=25)
        if not ok or not out:
            raise DiagnosticError("Could not read Windows services: " +
                                  (_short(err) or "no access"), code="service_query_failed")
        try:
            data = json.loads(out.lstrip("\ufeff"))
        except json.JSONDecodeError as exc:
            raise DiagnosticError("The Windows service response could not be read.",
                                  code="bad_service_output") from exc
        selected = _as_list(data.get("selected"))
        stopped = _as_list(data.get("stopped"))
        failed = _as_list(data.get("failed"))
        anomalies = [{"name": str(item), "reason": "automatic service is stopped"}
                     for item in failed[:20]]
        return {"failed_units": failed[:20], "services": selected,
                "stopped_automatic_services": stopped,
                "anomalies": anomalies,
                "assessment": "STOPPED_AUTOMATIC_SERVICES" if failed else "NO_FAILED_SERVICES",
                "warnings": warnings}
    if family == "Darwin":
        ok, out, err = checks._run(["launchctl", "list"], timeout=10)
        if not ok:
            raise DiagnosticError("Could not read launchd services: " +
                                  (_short(err) or "launchctl failed"), code="launchctl_failed")
        services = []
        failed = []
        for line in out.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            pid, status_text, label = parts[0].strip(), parts[1].strip(), parts[2].strip()
            status_code = _safe_int(status_text)
            if status_code is not None and status_code != 0:
                failed.append(label)
            services.append({"name": label, "pid": _safe_int(pid), "state": status_text,
                             "expected_running": None,
                             "user_level": not label.startswith("com.apple.")})
        anomalies = [{"name": name, "reason": "launchd reported a non-zero status"}
                     for name in failed[:20]]
        return {"failed_units": failed[:20], "services": services[:60],
                "anomalies": anomalies,
                "assessment": "FAILED_SERVICES_PRESENT" if failed else "NO_FAILED_SERVICES",
                "warnings": warnings}
    raise UnsupportedDiagnostic(f"Service diagnostics are not implemented for {family or 'this system'}.")


# ---------------------------------------------------------------------------
# Battery and power
# ---------------------------------------------------------------------------

def _power_supply_values(directory: str) -> dict:
    values = {}
    for key in ("type", "status", "capacity", "energy_full", "energy_full_design",
                "charge_full", "charge_full_design", "cycle_count", "power_now",
                "online"):
        text = _read_text(os.path.join(directory, key))
        if text is not None:
            values[key] = text.strip()
    return values


def collect_battery_power(family: str) -> dict:
    family = family or platform.system()
    if family == "Linux":
        batteries = []
        for type_path in glob.glob("/sys/class/power_supply/*/type"):
            directory = os.path.dirname(type_path)
            if (_read_text(type_path) or "").strip().lower() != "battery":
                continue
            values = _power_supply_values(directory)
            full = _safe_float(values.get("energy_full")) or _safe_float(values.get("charge_full"))
            design = (_safe_float(values.get("energy_full_design")) or
                      _safe_float(values.get("charge_full_design")))
            health = round(100.0 * full / design, 1) if full and design and design > 0 else None
            batteries.append({
                "name": os.path.basename(directory),
                "percent": _safe_float(values.get("capacity"), 0, 100),
                "charging": (values.get("status") or "").lower() in ("charging", "full"),
                "status": values.get("status"),
                "health_percent": health,
                "full_charge_capacity": full,
                "design_capacity": design,
                "cycle_count": _safe_int(values.get("cycle_count"), 0),
                "power_now": _safe_float(values.get("power_now"), 0),
            })
        if not batteries:
            return {"present": False, "batteries": [],
                    "power_source": _linux_power_source(),
                    "status": NOT_APPLICABLE,
                    "reason": "No battery was reported by the operating system."}
        source = _linux_power_source()
        if source is None:
            states = {(b.get("status") or "").lower() for b in batteries}
            source = "ac" if states & {"charging", "full"} else "battery"
        return {"present": True, "batteries": batteries,
                "power_source": source,
                "status": SUCCESS}

    if family == "Darwin":
        ok, out, err = checks._run(["pmset", "-g", "batt"], timeout=8)
        if not ok:
            raise DiagnosticError("Could not read the battery state: " +
                                  (_short(err) or "pmset failed"), code="pmset_failed")
        percent_match = re.search(r"(\d+)%", out)
        charging = "charging" in out.lower() and "discharging" not in out.lower()
        present = "InternalBattery" in out or "Battery" in out
        if not present:
            return {"present": False, "batteries": [], "power_source": None,
                    "status": NOT_APPLICABLE,
                    "reason": "macOS did not report an internal battery."}
        design = full = None
        cycles = None
        ok_ioreg, ioreg, _ = checks._run(["ioreg", "-rc", "AppleSmartBattery"], timeout=8)
        if ok_ioreg:
            design_match = re.search(r'"DesignCapacity"\s*=\s*(\d+)', ioreg)
            full_match = re.search(r'"(?:AppleRawMaxCapacity|MaxCapacity)"\s*=\s*(\d+)', ioreg)
            cycle_match = re.search(r'"CycleCount"\s*=\s*(\d+)', ioreg)
            design = int(design_match.group(1)) if design_match else None
            full = int(full_match.group(1)) if full_match else None
            cycles = int(cycle_match.group(1)) if cycle_match else None
        health = None
        if design and full and design > 0 and full <= design * 1.5:
            health = round(100.0 * full / design, 1)
        return {"present": True, "batteries": [{
                    "name": "InternalBattery",
                    "percent": int(percent_match.group(1)) if percent_match else None,
                    "charging": charging,
                    "status": "charging" if charging else "discharging",
                    "health_percent": health,
                    "full_charge_capacity": full,
                    "design_capacity": design,
                    "cycle_count": cycles,
                }],
                "power_source": "ac" if "AC Power" in out else "battery",
                "status": SUCCESS}

    if family == "Windows":
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "$b=@(Get-CimInstance Win32_Battery | Select-Object Name,EstimatedChargeRemaining,"
            "BatteryStatus,DesignCapacity,FullChargeCapacity);"
            "$w=@(Get-CimInstance -Namespace root/wmi -ClassName BatteryCycleCount | "
            "Select-Object CycleCount);"
            "@{batteries=$b;cycle=$w} | ConvertTo-Json -Depth 4 -Compress"
        )
        ok, out, err = checks._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
        if not ok or not out:
            raise DiagnosticError("Could not read the battery state: " +
                                  (_short(err) or "no battery reported"), code="battery_query_failed")
        try:
            data = json.loads(out.lstrip("\ufeff"))
        except json.JSONDecodeError:
            data = {}
        batteries_raw = _as_list(data.get("batteries"))
        cycles_raw = _as_list(data.get("cycle"))
        if not batteries_raw:
            return {"present": False, "batteries": [], "power_source": None,
                    "status": NOT_APPLICABLE,
                    "reason": "Windows did not report a battery."}
        batteries = []
        for index, item in enumerate(batteries_raw):
            if not isinstance(item, dict):
                continue
            design = _safe_float(item.get("DesignCapacity"), 0)
            full = _safe_float(item.get("FullChargeCapacity"), 0)
            health = round(100.0 * full / design, 1) if design and full and design > 0 else None
            cycles = None
            if index < len(cycles_raw) and isinstance(cycles_raw[index], dict):
                cycles = _safe_int(cycles_raw[index].get("CycleCount"), 0)
            batteries.append({
                "name": item.get("Name"),
                "percent": _safe_float(item.get("EstimatedChargeRemaining"), 0, 100),
                "charging": _safe_int(item.get("BatteryStatus")) in (2, 6, 7),
                "status": item.get("BatteryStatus"),
                "health_percent": health,
                "full_charge_capacity": full,
                "design_capacity": design,
                "cycle_count": cycles,
            })
        return {"present": True, "batteries": batteries, "power_source": None,
                "status": SUCCESS}
    raise UnsupportedDiagnostic(f"Battery diagnostics are not implemented for {family or 'this system'}.")


def _linux_power_source() -> Optional[str]:
    for type_path in glob.glob("/sys/class/power_supply/*/type"):
        directory = os.path.dirname(type_path)
        if (_read_text(type_path) or "").strip().lower() == "mains":
            online = _read_text(os.path.join(directory, "online"))
            if online is not None:
                return "ac" if online.strip() == "1" else "battery"
    return None


# ---------------------------------------------------------------------------
# Thermal and hardware
# ---------------------------------------------------------------------------

def parse_thermal_zone(text: str) -> Optional[float]:
    value = _safe_float(str(text or "").strip())
    if value is None:
        return None
    if value > 1000:  # millidegrees C
        value /= 1000.0
    if -40 <= value <= 150:
        return round(value, 1)
    return None


def _thermal_linux() -> dict:
    temperatures = []
    for zone in glob.glob("/sys/class/thermal/thermal_zone*")[:12]:
        value = parse_thermal_zone(_read_text(os.path.join(zone, "temp")) or "")
        if value is None:
            continue
        label = (_read_text(os.path.join(zone, "type")) or os.path.basename(zone)).strip()
        temperatures.append({"sensor": label, "celsius": value})
    fans = []
    for hwmon in glob.glob("/sys/class/hwmon/hwmon*")[:8]:
        name = (_read_text(os.path.join(hwmon, "name")) or os.path.basename(hwmon)).strip()
        for input_path in glob.glob(os.path.join(hwmon, "temp*_input"))[:8]:
            value = parse_thermal_zone(_read_text(input_path) or "")
            if value is None:
                continue
            label_path = input_path.replace("_input", "_label")
            label = (_read_text(label_path) or os.path.basename(input_path)).strip()
            temperatures.append({"sensor": f"{name}/{label}", "celsius": value})
        for fan_path in glob.glob(os.path.join(hwmon, "fan*_input"))[:8]:
            value = _safe_int(_read_text(fan_path), 0, 100000)
            if value is not None:
                fans.append({"sensor": name, "rpm": value})
    throttle_events = 0
    throttle_found = False
    for path in glob.glob("/sys/devices/system/cpu/cpu*/thermal_throttle/*_throttle_count"):
        value = _safe_int(_read_text(path), 0)
        if value is not None:
            throttle_found = True
            throttle_events += value
    return {"temperatures_c": temperatures, "fans_rpm": fans,
            "throttling": {"supported": throttle_found,
                           "observed_since_boot": throttle_events > 0 if throttle_found else None,
                           "events_total": throttle_events if throttle_found else None,
                           "current": None,
                           "source": "linux thermal_throttle counters"}}


def _thermal_macos(interval: int = 0) -> dict:
    ok, out, err = checks._run(["pmset", "-g", "therm"], timeout=8)
    if not ok:
        raise DiagnosticError("Could not read macOS thermal state: " +
                              (_short(err) or "pmset failed"), code="pmset_therm_failed")
    scheduler = re.search(r"CPU_Scheduler_Limit\s*=\s*(\d+)", out)
    speed = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", out)
    available = re.search(r"CPU_Available_CPUs\s*=\s*(\d+)", out)
    active = None
    if speed is not None:
        active = int(speed.group(1)) < 100
    return {"temperatures_c": [], "fans_rpm": [],
            "throttling": {"supported": speed is not None,
                           "current": active,
                           "cpu_speed_limit_percent": int(speed.group(1)) if speed else None,
                           "cpu_scheduler_limit_percent": int(scheduler.group(1)) if scheduler else None,
                           "available_cpus": int(available.group(1)) if available else None,
                           "source": "pmset -g therm"},
            "note": "macOS does not expose temperature sensors to a standard user."}


def _thermal_windows() -> dict:
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$zones=@(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature | "
        "Select-Object InstanceName,CurrentTemperature);"
        "$cpu=@(Get-CimInstance Win32_Processor | Select-Object Name,CurrentClockSpeed,"
        "MaxClockSpeed,LoadPercentage);"
        "@{zones=$zones;cpu=$cpu} | ConvertTo-Json -Depth 4 -Compress"
    )
    ok, out, err = checks._run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
    if not ok or not out:
        raise DiagnosticError("Could not read Windows thermal state: " +
                              (_short(err) or "no thermal zone"), code="thermal_query_failed")
    try:
        data = json.loads(out.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise DiagnosticError("The Windows thermal response could not be read.",
                              code="bad_thermal_output") from exc
    temperatures = []
    for item in _as_list(data.get("zones")):
        if not isinstance(item, dict):
            continue
        raw = _safe_float(item.get("CurrentTemperature"))
        if raw is None:
            continue
        celsius = round(raw / 10.0 - 273.15, 1)
        if -40 <= celsius <= 150:
            temperatures.append({"sensor": item.get("InstanceName") or "thermal zone",
                                 "celsius": celsius})
    cpu_items = _as_list(data.get("cpu"))
    throttle = None
    details = []
    for item in cpu_items:
        if not isinstance(item, dict):
            continue
        current = _safe_float(item.get("CurrentClockSpeed"), 0)
        maximum = _safe_float(item.get("MaxClockSpeed"), 0)
        load = _safe_float(item.get("LoadPercentage"), 0, 100)
        details.append({"name": item.get("Name"), "current_mhz": current,
                        "max_mhz": maximum, "load_percent": load})
        if current and maximum and maximum > 0 and load is not None and load >= 50:
            if current < maximum * 0.7:
                throttle = True
    if throttle is None and details:
        throttle = False
    return {"temperatures_c": temperatures, "fans_rpm": [],
            "throttling": {"supported": bool(details), "current": throttle,
                           "processors": details,
                           "source": "Win32_Processor clock/load comparison"},
            "note": "Fan speeds are not exposed by Windows to a standard user."}


def collect_thermal_status(family: str) -> dict:
    family = family or platform.system()
    if family == "Linux":
        data = _thermal_linux()
    elif family == "Darwin":
        data = _thermal_macos()
    elif family == "Windows":
        data = _thermal_windows()
    else:
        raise UnsupportedDiagnostic(f"Thermal diagnostics are not implemented for {family or 'this system'}.")
    has_measurement = bool(data.get("temperatures_c")) or bool(
        (data.get("throttling") or {}).get("supported"))
    data["measurement_status"] = SUCCESS if has_measurement else UNAVAILABLE
    data["status"] = SUCCESS if has_measurement else UNAVAILABLE
    if not has_measurement:
        data.setdefault("reason", "No temperature or throttling sensor was available.")
    return data


# ---------------------------------------------------------------------------
# Printers
# ---------------------------------------------------------------------------

def parse_lpstat_printers(text: str) -> list:
    printers = []
    for line in (text or "").splitlines():
        match = re.match(r"^printer\s+(\S+)\s+(?:is\s+)?(.+)$", line, re.IGNORECASE)
        if match:
            printers.append({"name": match.group(1), "status": match.group(2).strip()})
    return printers


def collect_printer_status(family: str) -> dict:
    family = family or platform.system()
    if family in ("Linux", "Darwin"):
        if not _command_available("lpstat"):
            raise DiagnosticError("The printing command lpstat is not installed; "
                                  "printer status is unavailable.", code="lpstat_missing")
        ok_scheduler, scheduler, _ = checks._run(["lpstat", "-r"], timeout=8)
        ok_printers, printers_out, err = checks._run(["lpstat", "-p"], timeout=8)
        ok_default, default_out, _ = checks._run(["lpstat", "-d"], timeout=8)
        ok_jobs, jobs_out, _ = checks._run(["lpstat", "-o"], timeout=8)
        if not ok_printers and not ok_scheduler:
            raise DiagnosticError("Could not read printer status: " +
                                  (_short(err) or "lpstat failed"), code="lpstat_failed")
        printers = parse_lpstat_printers(printers_out) if ok_printers else []
        default = None
        if ok_default:
            match = re.search(r"system default destination:\s*(\S+)", default_out,
                              re.IGNORECASE)
            if match:
                default = match.group(1)
        for printer in printers:
            printer["is_default"] = printer["name"] == default
        jobs = [line for line in (jobs_out or "").splitlines() if line.strip()] if ok_jobs else []
        service_active = None
        service_name = "cups"
        if family == "Linux" and _command_available("systemctl"):
            ok_state, state, _ = checks._run(["systemctl", "is-active", "cups"], timeout=4)
            service_active = (state or "").strip() == "active"
        if family == "Darwin":
            ok_state, state, _ = checks._run(["launchctl", "print", "system/org.cups.cupsd"],
                                              timeout=5)
            service_active = ok_state
        return {"available": True,
                "service": {"name": service_name, "running": service_active,
                            "scheduler_running": bool(ok_scheduler and "scheduler is running" in
                                                      (scheduler or "").lower())},
                "printers": printers[:20],
                "default_printer": default,
                "pending_jobs": len(jobs),
                "jobs_bounded": bool(ok_jobs)}
    if family == "Windows":
        script = (
            "$ErrorActionPreference='SilentlyContinue';"
            "$svc=Get-Service -Name Spooler;"
            "$printers=@(Get-Printer | Select-Object Name,PrinterStatus,JobCount,"
            "@{n='Default';e={$_.Name -eq (Get-CimInstance Win32_Printer | "
            "Where-Object {$_.Default -eq $true} | Select-Object -First 1 -ExpandProperty Name)}});"
            "@{service=@{running=($svc.Status -eq 'Running');name='Spooler'};"
            "printers=$printers} | ConvertTo-Json -Depth 4 -Compress"
        )
        ok, out, err = checks._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
        if not ok or not out:
            raise DiagnosticError("Could not read printer status: " +
                                  (_short(err) or "no access"), code="printer_query_failed")
        try:
            data = json.loads(out.lstrip("\ufeff"))
        except json.JSONDecodeError as exc:
            raise DiagnosticError("The Windows printer response could not be read.",
                                  code="bad_printer_output") from exc
        printers = []
        for item in _as_list(data.get("printers")):
            if not isinstance(item, dict):
                continue
            printers.append({"name": item.get("Name"),
                             "status": item.get("PrinterStatus"),
                             "pending_jobs": _safe_int(item.get("JobCount"), 0),
                             "is_default": bool(item.get("Default"))})
        default = next((item["name"] for item in printers if item.get("is_default")), None)
        service = data.get("service") or {}
        return {"available": True,
                "service": {"name": "Spooler", "running": bool(service.get("running"))},
                "printers": printers[:20],
                "default_printer": default,
                "pending_jobs": sum(item.get("pending_jobs") or 0 for item in printers),
                "jobs_bounded": True}
    raise UnsupportedDiagnostic(f"Printer diagnostics are not implemented for {family or 'this system'}.")


# ---------------------------------------------------------------------------
# Legacy checks as structured results
# ---------------------------------------------------------------------------

def _legacy_tool_result(name: str, family: str, started: float,
                        summary: str, data: Optional[dict] = None,
                        status: str = SUCCESS, warnings: Optional[list] = None) -> dict:
    payload = {"summary": summary}
    if data:
        payload.update(data)
    return make_result(name, family or platform.system(), started, data=payload,
                       status=status, warnings=warnings)


def _disk_handler(family: str):
    def handler(args, _ctx):
        started = time.monotonic()
        summary = checks.check_disk_space(family)
        warnings = []
        try:
            data = collect_storage_health(family)
            filesystems = data.get("filesystems") or []
            status = SUCCESS if filesystems else UNAVAILABLE
            if data.get("disk_health", {}).get("status") != SUCCESS:
                warnings.append(data["disk_health"].get("reason") or
                                "Disk health was not available.")
            return _legacy_tool_result("check_disk_space", family, started, summary,
                                       {"filesystems": filesystems[:8],
                                        "disk_health": data.get("disk_health")},
                                       status=status, warnings=warnings)
        except DiagnosticError as exc:
            return _legacy_tool_result("check_disk_space", family, started, summary,
                                       status=exc.status, warnings=[str(exc)])
    return handler


def _memory_handler(family: str):
    def handler(args, _ctx):
        started = time.monotonic()
        summary = checks.check_memory_and_programs(family)
        return _legacy_tool_result("check_memory_and_programs", family, started, summary)
    return handler


def _startup_handler(family: str):
    def handler(args, _ctx):
        started = time.monotonic()
        summary = checks.check_startup_programs(family)
        return _legacy_tool_result("check_startup_programs", family, started, summary)
    return handler


def _errors_handler(family: str):
    def handler(args, _ctx):
        started = time.monotonic()
        hours = int(args.get("hours", 24))
        summary = checks.check_recent_errors(family, hours)
        return _legacy_tool_result("check_recent_errors", family, started, summary)
    return handler


def _network_handler(_family: str):
    def handler(_args, _ctx):
        started = time.monotonic()
        summary = checks.check_network()
        return _legacy_tool_result("check_network", _family, started, summary)
    return handler


def _uptime_handler(family: str):
    def handler(args, _ctx):
        started = time.monotonic()
        summary = checks.check_uptime_and_reboot(family)
        return _legacy_tool_result("check_uptime_and_reboot", family, started, summary)
    return handler


def _structured_handler(name: str, family: str, collector: Callable[..., dict],
                        summary: Optional[Callable[[dict], str]] = None,
                        wants_args: bool = False):
    def handler(_args, _ctx):
        started = time.monotonic()
        try:
            data = collector(_args) if wants_args else collector()
        except DiagnosticError as exc:
            return make_result(name, family or platform.system(), started,
                               data={}, status=exc.status, errors=[str(exc)],
                               complete=False)
        except Exception as exc:  # structured failure, never a traceback
            return make_result(name, family or platform.system(), started,
                               data={}, status=ERROR,
                               errors=[f"{type(exc).__name__}: {exc}"], complete=False)
        status = data.pop("status", SUCCESS) if isinstance(data, dict) else SUCCESS
        warnings = data.pop("warnings", []) if isinstance(data, dict) else []
        if status in (NOT_APPLICABLE,):
            complete = True
        else:
            complete = status in (SUCCESS,)
        result = make_result(name, family or platform.system(), started, data=data,
                             status=status, warnings=warnings, complete=complete)
        if summary is not None:
            try:
                result["data"]["summary"] = summary(data)
            except Exception:
                pass
        return result
    return handler


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

def _no_args() -> dict:
    return {"type": "object", "properties": {}, "additionalProperties": False}


def _network_layers_args() -> dict:
    return {
        "type": "object",
        "properties": {
            "probe_external": {"type": "boolean"},
            "ping_gateway": {"type": "boolean"},
        },
        "additionalProperties": False,
    }


def _specs(family: str) -> list:
    """Every read-only Phase 2 tool with its registry metadata."""
    return [
        dict(name="check_disk_space", employee=True,
             description=("Show free and total space for each disk and the health of the "
                          "storage where the operating system reports it."),
             category="storage", parameters=_no_args(), handler=_disk_handler(family),
             summary=lambda _a: "disk space", timeout=20, output=4200,
             privacy="filesystem sizes; device names are not personal data",
             availability="df on Unix-like systems; Windows storage API",
             failure="Unavailable measurements are reported as unavailable."),
        dict(name="check_memory_and_programs", employee=True,
             description=("Show total and available RAM, CPU load on Linux/macOS, and the top "
                          "programs by memory. Use for slowness or freezing."),
             category="performance", parameters=_no_args(), handler=_memory_handler(family),
             summary=lambda _a: "memory and top programs", timeout=25, output=2200,
             privacy="program names only; no command-line arguments",
             availability="OS memory APIs",
             failure="Unreadable memory is reported as unavailable."),
        dict(name="check_startup_programs", employee=True,
             description=("List programs that start automatically at login. Use for slow "
                          "startup or unexpected programs."),
             category="performance", parameters=_no_args(), handler=_startup_handler(family),
             summary=lambda _a: "startup programs", timeout=20, output=2200,
             privacy="application names only",
             availability="autostart folders / launch items / registry",
             failure="Empty or unreadable lists are reported honestly."),
        dict(name="check_recent_errors", employee=True,
             description=("Read the most recent error-level system log lines (up to 25). "
                          "Use for crashes or repeated errors."),
             category="system", parameters={
                 "type": "object",
                 "properties": {"hours": {"type": "integer", "minimum": 1, "maximum": 72}},
                 "additionalProperties": False,
             }, handler=_errors_handler(family),
             summary=lambda a: f"recent errors (last {a.get('hours', 24)} hours)",
             timeout=50, output=2200,
             privacy="bounded log lines; sanitized before leaving the tool",
             availability="journalctl / macOS log / Windows event log",
             failure="Permission problems are explained; macOS is bounded to 6 hours."),
        dict(name="check_network", employee=True,
             description=("Test basic internet connectivity: connect by address, DNS lookup, "
                          "connect by name, and whether a proxy is configured."),
             category="network", parameters=_no_args(), handler=_network_handler(family),
             summary=lambda _a: "network connection", timeout=15, output=2200,
             privacy="app-selected destinations only; no payload",
             availability="standard library sockets",
             failure="A failed probe is reported; a proxy may explain a direct failure."),
        dict(name="check_uptime_and_reboot", employee=True,
             description=("Show how long since the last restart and whether a restart is "
                          "pending. Use after updates or for repeated problems."),
             category="system", parameters=_no_args(), handler=_uptime_handler(family),
             summary=lambda _a: "uptime and restart state", timeout=15, output=2200,
             privacy="no personal identifiers",
             availability="/proc / sysctl / Windows APIs",
             failure="Unknown values are labelled unknown."),
        dict(name="check_cpu_performance", employee=True,
             description=("Measure overall and per-core CPU use over a short interval, load "
                          "average where available, and the top CPU-consuming programs."),
             category="performance", parameters=_no_args(),
             handler=_structured_handler(
                 "check_cpu_performance", family,
                 lambda: collect_cpu_performance(family),
                 lambda data: _cpu_summary(data)),
             summary=lambda _a: "CPU performance", timeout=15, output=2600,
             privacy="process names only; no command lines or environment",
             availability="/proc on Linux; ps/top on macOS; performance counters on Windows",
             failure="Unavailable readings are null, never zero."),
        dict(name="check_storage_health", employee=False,
             description=("Check filesystem capacity, inode availability, read-only mounts, "
                          "and best-effort disk health. Does not modify disks."),
             category="storage", parameters=_no_args(),
             handler=_structured_handler(
                 "check_storage_health", family,
                 lambda: collect_storage_health(family),
                 lambda data: _storage_summary(data)),
             summary=lambda _a: "storage health", timeout=35, output=5200,
             privacy="mount and device names; no file contents",
             availability="df and optional smartctl; Windows disk health",
             failure="SMART is best-effort; missing utilities or privileges are reported."),
        dict(name="check_network_layers", employee=False,
             description=("Run layered network diagnostics: adapters, IP configuration, "
                          "default gateway, DNS, external connectivity and proxy or "
                          "restricted-network indications."),
             category="network", parameters=_network_layers_args(),
             handler=_structured_handler(
                 "check_network_layers", family,
                 lambda args: collect_network_layers(
                     family,
                     probe_external=bool(args.get("probe_external", True)),
                     probe_dns=True,
                     ping_gateway=bool(args.get("ping_gateway", True))),
                 lambda data: _network_summary(data), wants_args=True),
             summary=lambda _a: "layered network diagnostics", timeout=25, output=3600,
             privacy="app-selected destinations only; addresses sanitized",
             availability="OS network tools and standard-library sockets",
             failure="Inconclusive results are labelled; no network scanning or port scanning."),
        dict(name="check_system_services", employee=False,
             description=("Inspect failed systemd units, important service states, and "
                          "failed services. Read-only; nothing is restarted."),
             category="services", parameters=_no_args(),
             handler=_structured_handler(
                 "check_system_services", family,
                 lambda: collect_system_services(family),
                 lambda data: _services_summary(data)),
             summary=lambda _a: "system services", timeout=35, output=3000,
             privacy="service names only",
             availability="systemd / Windows service manager / launchd",
             failure="A stopped service is only an anomaly when the OS marks it as failed."),
        dict(name="check_battery_power", employee=True,
             description=("Report battery presence, charge, charging state, power source and "
                          "battery health where the OS provides capacity data."),
             category="power", parameters=_no_args(),
             handler=_structured_handler(
                 "check_battery_power", family,
                 lambda: collect_battery_power(family),
                 lambda data: _battery_summary(data)),
             summary=lambda _a: "battery and power", timeout=20, output=2600,
             privacy="battery counters only",
             availability="OS battery interfaces",
             failure="No battery is reported as not applicable; health is not invented."),
        dict(name="check_thermal_status", employee=False,
             description=("Best-effort temperature, fan and thermal-throttling diagnostics. "
                          "Uses only sensors the operating system exposes."),
             category="thermal", parameters=_no_args(),
             handler=_structured_handler(
                 "check_thermal_status", family,
                 lambda: collect_thermal_status(family),
                 lambda data: _thermal_summary(data)),
             summary=lambda _a: "thermal and hardware status", timeout=25, output=2800,
             privacy="sensor names and readings only",
             availability="thermal sysfs / pmset / Windows thermal zones",
             failure="Missing sensors are unavailable; fan activity alone is not overheating."),
        dict(name="check_printer_status", employee=True,
             description=("List printers, the default printer, service state, and queued job "
                          "counts. Document contents are never read."),
             category="printer", parameters=_no_args(),
             handler=_structured_handler(
                 "check_printer_status", family,
                 lambda: collect_printer_status(family),
                 lambda data: _printer_summary(data)),
             summary=lambda _a: "printer status", timeout=20, output=3000,
             privacy="printer names and counts only; no document contents",
             availability="lpstat / systemd cups / Windows print service",
             failure="Missing print tools or services are reported as unavailable."),
    ]


def _cpu_summary(data: dict) -> str:
    overall = data.get("overall_percent")
    parts = [f"CPU overall: {overall}%" if overall is not None else "CPU overall: unavailable"]
    load = data.get("load_average") or {}
    if load.get("one") is not None:
        parts.append(f"load 1/5/15 min: {load.get('one')}/{load.get('five')}/{load.get('fifteen')}")
    top = data.get("top_processes") or []
    if top:
        parts.append("top CPU: " + ", ".join(f"{item['name']} {item['percent']}%"
                                             for item in top[:5]))
    return "; ".join(parts)


def _storage_summary(data: dict) -> str:
    filesystems = data.get("filesystems") or []
    if not filesystems:
        return "storage capacity: unavailable"
    worst = max(filesystems, key=lambda row: row.get("use_percent") or 0)
    return (f"{len(filesystems)} filesystem(s); highest use: {worst.get('mount')} "
            f"{worst.get('use_percent')}%")


def _network_summary(data: dict) -> str:
    return f"network assessment: {data.get('assessment') or 'INCONCLUSIVE'}"


def _services_summary(data: dict) -> str:
    failed = data.get("failed_units") or []
    return f"{len(failed)} failed unit(s)" if failed else "no failed units"


def _battery_summary(data: dict) -> str:
    if not data.get("present"):
        return "no battery reported"
    batteries = data.get("batteries") or []
    if not batteries:
        return "battery state unavailable"
    first = batteries[0]
    return f"battery {first.get('percent')}% ({first.get('status')})"


def _thermal_summary(data: dict) -> str:
    temps = data.get("temperatures_c") or []
    if not temps:
        return "no temperature sensor available"
    hottest = max(temps, key=lambda item: item.get("celsius") or 0)
    return f"hottest sensor {hottest.get('sensor')}: {hottest.get('celsius')} C"


def _printer_summary(data: dict) -> str:
    return (f"{len(data.get('printers') or [])} printer(s), "
            f"{data.get('pending_jobs')} pending job(s)")


def build_diagnostic_tools(family: Optional[str] = None,
                           mode: str = "employee") -> list:
    """Build the read-only tools for a mode.

    Employee mode gets the basic set; technician mode gets every read-only
    check.  The permission class is always read_only; the mode never grants a
    change.
    """
    family = family or platform.system()
    tools = []
    for spec in _specs(family):
        if mode != "technician" and not spec.get("employee", False):
            continue
        tools.append(Tool(
            name=spec["name"],
            description=spec["description"],
            parameters=spec["parameters"],
            handler=spec["handler"],
            tier=READ_ONLY,
            summary=spec.get("summary"),
            category=spec.get("category", "general"),
            supported_os=("Linux", "Darwin", "Windows"),
            timeout_seconds=spec.get("timeout"),
            output_limit=spec.get("output"),
            privacy=spec.get("privacy", "standard"),
            availability=spec.get("availability", ""),
            failure_behavior=spec.get("failure", ""),
            detail_level="basic" if spec.get("employee") else "detailed",
        ))
    tools.append(Tool(
        name="ask_user",
        description=("Ask the user one question with 2 to 4 short options when you need a "
                     "decision or a fact only they know. The user may also type a different answer."),
        parameters=checks.ASK_USER_SPEC,
        handler=checks.ask_user,
        summary=lambda args: "waiting for the user's answer",
        category="interaction",
        supported_os=("Linux", "Darwin", "Windows"),
        interactive=True,
        detail_level="basic",
        privacy="the user's answer stays on the PC",
        availability="interactive terminal",
        failure_behavior="A missing interactive user is reported as an error.",
    ))
    return tools


def registry_metadata(tools: Optional[list] = None) -> list:
    """A serializable inventory for documentation and /registry."""
    tools = tools if tools is not None else build_diagnostic_tools(
        platform.system(), mode="technician")
    result = []
    for tool in tools:
        result.append({
            "name": tool.name,
            "description": tool.description,
            "arguments": tool.parameters,
            "category": tool.category,
            "supported_os": list(tool.supported_os),
            "permission": tool.tier,
            "timeout_seconds": tool.timeout_seconds,
            "output_limit": tool.output_limit,
            "privacy": tool.privacy,
            "availability": tool.availability,
            "failure_behavior": tool.failure_behavior,
            "detail_level": tool.detail_level,
        })
    return result
