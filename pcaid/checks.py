"""
checks.py - the read-only checks the model is allowed to run, plus ask_user.

Every check has one implementation per operating system. Nothing here changes
the PC: the only calls that leave the machine are the two connection tests and
one DNS lookup in check_network (no data is sent).

Output rules:
  * No host name, user name, home folder or IP/MAC address. Toolbox.sanitize()
    is the final safety net, but the checks avoid emitting them in the first
    place.
  * Keep it short. The toolbox caps every result at 1500 characters, but a
    concise answer is easier for a small model to use.
  * A failure is reported as text ("not permitted", "not available"), not as
    an exception where possible. The toolbox catches the rest.
"""
from __future__ import annotations

import csv
import ctypes
import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from .toolbox import Tool, ToolContext

# ---------------------------------------------------------------------------
# Command helpers
# ---------------------------------------------------------------------------

def _run(cmd: list, timeout: int = 20, shell: bool = False):
    """Return (ok, stdout, stderr). Never raises for a missing command/timeout.

    The command is always a list and is never passed through a shell. This is
    deliberate: no model-provided text can become shell syntax, and there is no
    shell metacharacter expansion. `shell=True` is rejected outright so a
    future caller cannot quietly weaken that rule.
    """
    if shell:
        return False, "", "pcaid runs commands without a shell"
    if not isinstance(cmd, (list, tuple)) or not cmd:
        return False, "", "no command to run"
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            shell=False,
            stdin=subprocess.DEVNULL,
            close_fds=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "", str(exc)
    ok = result.returncode == 0
    return ok, (result.stdout or "").strip(), (result.stderr or "").strip()


def _read(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _first_line(text: str, limit: int = 200) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _mb(kilobytes: float) -> str:
    return f"{kilobytes / 1024:.0f} MB"


# ---------------------------------------------------------------------------
# Disk space
# ---------------------------------------------------------------------------

def parse_df(text: str) -> list:
    """Parse `df -hP` output into (mount, size, used, avail, percent) rows."""
    rows = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0] in ("Filesystem", "File system"):
            continue
        # -P guarantees one line per filesystem; the last five fields are fixed
        # even when the device name contains spaces.
        mount = " ".join(parts[5:])
        rows.append((mount, parts[1], parts[2], parts[3], parts[4]))
    return rows


def _linux_macos_disks() -> str:
    ok, out, err = _run(["df", "-hP"], timeout=15)
    if not ok:
        return "Could not read disk space: " + (_first_line(err) or "df failed")
    rows = parse_df(out)
    if not rows:
        return "Could not read disk space: the system returned no filesystems."
    lines = ["Mount point | Size | Used | Free | Use%"]
    for mount, size, used, avail, percent in rows[:20]:
        lines.append(f"{mount} | {size} | {used} | {avail} | {percent}")
    if len(rows) > 20:
        lines.append(f"... and {len(rows) - 20} more filesystems")
    return "\n".join(lines)


def _windows_disks() -> str:
    try:
        drives_mask = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, OSError) as exc:
        return f"Could not read disk space: {exc}"

    def free_space(root: str):
        free = ctypes.c_ulonglong(0)
        total = ctypes.c_ulonglong(0)
        ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(root),
            ctypes.byref(free),
            ctypes.byref(total),
            None,
        )
        if not ok:
            return None
        return free.value, total.value

    lines = ["Drive | Free | Total | Free%"]
    for index, letter in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
        if not (drives_mask >> index) & 1:
            continue
        root = f"{letter}:\\"
        sizes = free_space(root)
        if not sizes:
            continue
        free, total = sizes
        if total <= 0:
            continue
        percent = 100.0 * free / total
        lines.append(f"{letter}: | {free / 1024 ** 3:.1f} GB | "
                     f"{total / 1024 ** 3:.1f} GB | {percent:.0f}%")
    if len(lines) == 1:
        return "Could not read disk space: no fixed drives were found."
    return "\n".join(lines)


def check_disk_space(family: str) -> str:
    return _windows_disks() if family == "Windows" else _linux_macos_disks()


# ---------------------------------------------------------------------------
# Memory, CPU load and top programs
# ---------------------------------------------------------------------------

def parse_meminfo(text: str) -> dict:
    values = {}
    for key in ("MemTotal", "MemAvailable"):
        match = re.search(rf"^{key}:\s+(\d+)\s*kB", text or "", re.MULTILINE)
        if match:
            values[key] = int(match.group(1))
    return values


def parse_ps_rss(text: str) -> list:
    """Parse `ps -eo rss,comm` into (name, kilobytes), ignoring the header."""
    entries = []
    for line in (text or "").splitlines():
        match = re.match(r"^\s*(\d+)\s+(.+?)\s*$", line)
        if not match:
            continue
        name = match.group(2).strip()
        if not name or name.lower() in ("comm", "command"):
            continue
        entries.append((name, int(match.group(1))))
    return entries


def parse_tasklist_csv(text: str) -> list:
    """Parse `tasklist /fo csv /nh` into (name, kilobytes)."""
    entries = []
    for row in csv.reader((text or "").splitlines()):
        if len(row) < 5:
            continue
        name, memory = row[0], row[4]
        match = re.search(r"([\d.,\s]+)\s*K", memory)
        if not match:
            continue
        digits = re.sub(r"[^\d]", "", match.group(1))
        if digits:
            entries.append((name, int(digits)))
    return entries


def group_programs(entries: list, limit: int = 8) -> list:
    """Sum memory per program name, largest first."""
    totals = {}
    for name, kilobytes in entries:
        # Trim a path and a trailing .exe so "C:\...\chrome.exe" and "chrome"
        # group together.
        short = os.path.basename(name.replace("\\", "/")).lower()
        short = re.sub(r"\.exe$", "", short)
        if not short:
            continue
        totals[short] = totals.get(short, 0) + kilobytes
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return ranked[:limit]


def _format_top(entries: list) -> str:
    ranked = group_programs(entries)
    if not ranked:
        return "Top programs by memory: not available"
    lines = ["Top programs by memory:"]
    for index, (name, kilobytes) in enumerate(ranked, 1):
        lines.append(f"  {index}. {name} {_mb(kilobytes)}")
    return "\n".join(lines)


def _linux_memory() -> str:
    info = parse_meminfo(_read("/proc/meminfo") or "")
    total = info.get("MemTotal")
    available = info.get("MemAvailable")
    lines = []
    if total is not None:
        lines.append(f"RAM: {total / 1024 ** 2:.1f} GB total, "
                     f"{available / 1024 ** 2:.1f} GB available"
                     if available is not None else f"RAM: {total / 1024 ** 2:.1f} GB total")
    else:
        lines.append("RAM: could not be read")
    load = _read("/proc/loadavg")
    if load:
        lines.append("CPU load average (1/5/15 min): " + " ".join(load.split()[:3]))
    ok, out, _ = _run(["ps", "-eo", "rss,comm", "--no-headers"], timeout=15)
    if ok:
        lines.append(_format_top(parse_ps_rss(out)))
    else:
        lines.append("Top programs by memory: not available")
    return "\n".join(lines)


def _macos_available_memory() -> Optional[int]:
    ok, out, _ = _run(["vm_stat"])
    if not ok:
        return None
    page = re.search(r"page size of (\d+) bytes", out)
    if not page:
        return None
    pages = 0
    for label in ("Pages free", "Pages inactive", "Pages speculative"):
        match = re.search(rf"^{label}:\s+(\d+)", out, re.MULTILINE)
        if match:
            pages += int(match.group(1))
    return pages * int(page.group(1))


def _macos_memory() -> str:
    ok, out, _ = _run(["sysctl", "-n", "hw.memsize"])
    total = int(out) if ok and out.isdigit() else None
    available = _macos_available_memory()
    if total is None:
        lines = ["RAM: could not be read"]
    else:
        lines = [f"RAM: {total / 1024 ** 3:.1f} GB total" +
                 (f", {available / 1024 ** 3:.1f} GB available (estimate)"
                  if available is not None else "")]
    ok, out, _ = _run(["sysctl", "-n", "vm.loadavg"])
    if ok and out:
        numbers = re.findall(r"\d+\.\d+", out)
        if numbers:
            lines.append("CPU load average (1/5/15 min): " + " ".join(numbers[:3]))
    ok, out, _ = _run(["ps", "-axo", "rss,comm"], timeout=15)
    if ok:
        lines.append(_format_top(parse_ps_rss(out)))
    else:
        lines.append("Top programs by memory: not available")
    return "\n".join(lines)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _windows_memory() -> str:
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(_MemoryStatus)
    try:
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    except (AttributeError, OSError):
        ok = False
    lines = []
    if ok:
        lines.append(f"RAM: {status.ullTotalPhys / 1024 ** 3:.1f} GB total, "
                     f"{status.ullAvailPhys / 1024 ** 3:.1f} GB available")
    else:
        lines.append("RAM: could not be read")
    ok, out, _ = _run(["tasklist", "/fo", "csv", "/nh"], timeout=20)
    if ok:
        lines.append(_format_top(parse_tasklist_csv(out)))
    else:
        lines.append("Top programs by memory: not available")
    lines.append("CPU load: not available on Windows (no load average).")
    return "\n".join(lines)


def check_memory_and_programs(family: str) -> str:
    if family == "Windows":
        return _windows_memory()
    if family == "Darwin":
        return _macos_memory()
    return _linux_memory()


# ---------------------------------------------------------------------------
# Startup programs
# ---------------------------------------------------------------------------

def _desktop_names(directory: Path) -> list:
    names = []
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return names
    for entry in entries:
        if entry.suffix.lower() != ".desktop":
            continue
        text = _read(str(entry)) or ""
        match = re.search(r"^Name=(.+)$", text, re.MULTILINE)
        names.append(match.group(1).strip() if match else entry.stem)
    return names


def _startup_linux() -> str:
    names = []
    for directory in (
        Path("/etc/xdg/autostart"),
        Path.home() / ".config" / "autostart",
    ):
        names.extend(_desktop_names(directory))
    unique = sorted({name for name in names if name})
    if not unique:
        return "Programs that start at login: none found (autostart folders are empty)."
    return "Programs that start at login:\n" + "\n".join(f"  - {name}" for name in unique[:30])


def _plist_names(directory: Path) -> list:
    try:
        return [entry.stem for entry in sorted(directory.iterdir())
                if entry.suffix.lower() == ".plist"]
    except OSError:
        return []


def _startup_macos() -> str:
    names = []
    for directory in (
        Path("/Library/LaunchAgents"),
        Path("/Library/LaunchDaemons"),
        Path.home() / "Library" / "LaunchAgents",
    ):
        names.extend(_plist_names(directory))
    unique = sorted({name for name in names if name})
    if not unique:
        return "Programs that start at login: none found in the LaunchAgents/LaunchDaemons folders."
    return ("Programs that start at login (system launch items, not login items):\n"
            + "\n".join(f"  - {name}" for name in unique[:30]))


def _windows_run_values(root, path: str) -> list:
    import winreg  # only exists on Windows

    names = []
    try:
        key = winreg.OpenKey(root, path)
    except OSError:
        return names
    try:
        index = 0
        while True:
            try:
                name, _, _ = winreg.EnumValue(key, index)
            except OSError:
                break
            if name:
                names.append(name)
            index += 1
    finally:
        key.Close()
    return names


def _startup_windows() -> str:
    import winreg

    names = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for path in (
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            r"Software\Microsoft\Windows\CurrentVersion\RunOnce",
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run",
        ):
            names.extend(_windows_run_values(root, path))
    for directory in (
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup",
        Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup",
    ):
        try:
            names.extend(entry.stem for entry in directory.iterdir()
                         if entry.suffix.lower() in (".lnk", ".exe", ".bat", ".cmd"))
        except OSError:
            pass
    unique = sorted({name for name in names if name})
    if not unique:
        return "Programs that start at login: none found."
    return "Programs that start at login:\n" + "\n".join(f"  - {name}" for name in unique[:30])


def check_startup_programs(family: str) -> str:
    if family == "Windows":
        return _startup_windows()
    if family == "Darwin":
        return _startup_macos()
    return _startup_linux()


# ---------------------------------------------------------------------------
# Recent errors
# ---------------------------------------------------------------------------

def _trim_error_lines(text: str, limit: int = 25) -> str:
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    return "\n".join(lines[-limit:])


def _errors_linux(hours: int) -> str:
    ok, out, err = _run(
        ["journalctl", "-p", "err", "--since", f"-{hours}h", "-n", "40", "--no-pager"],
        timeout=25,
    )
    if ok:
        text = _trim_error_lines(out)
        if not text:
            return f"No error-level messages in the system journal in the last {hours} hours."
        return f"Last error journal lines (up to 25, last {hours} hours):\n{text}"
    reason = _first_line(err) or "journalctl is not available"
    return (f"Could not read the system journal ({reason}).\n"
            "A normal user may not be allowed to read it; errors may be hidden.")


def _errors_macos(hours: int) -> str:
    hours = min(hours, 6)  # log show is slow; keep it bounded
    ok, out, err = _run(
        ["log", "show", "--last", f"{hours}h", "--predicate",
         "messageType == error", "--style", "compact"],
        timeout=45,
    )
    if not ok:
        return "Could not read the macOS log (" + (_first_line(err) or "log show failed") + ")."
    text = _trim_error_lines(out)
    if not text:
        return f"No error-level log messages found in the last {hours} hours."
    return f"Last error log lines (up to 25, last {hours} hours):\n{text}"


def _errors_windows(hours: int) -> str:
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        f"$start=(Get-Date).AddHours(-{int(hours)});"
        "Get-WinEvent -FilterHashtable @{LogName=@('System','Application');"
        "Level=1,2; StartTime=$start} -MaxEvents 25 |"
        "ForEach-Object { \"$($_.TimeCreated.ToString('yyyy-MM-dd HH:mm')) "
        "[$($_.ProviderName)] $($_.Message -replace '\\s+',' ')\" }"
    )
    ok, out, err = _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=45,
    )
    if not ok and not out:
        return "Could not read the Windows event log (" + (_first_line(err) or "no access") + ")."
    text = _trim_error_lines(out)
    if not text:
        return f"No error-level events in the System or Application logs in the last {hours} hours."
    return f"Last error events (up to 25, last {hours} hours):\n{text}"


def check_recent_errors(family: str, hours: int = 24) -> str:
    hours = max(1, min(72, int(hours)))
    if family == "Windows":
        return _errors_windows(hours)
    if family == "Darwin":
        return _errors_macos(hours)
    return _errors_linux(hours)


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

def proxy_configured() -> bool:
    return any(os.environ.get(name) for name in
               ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"))


def check_network(timeout: float = 3.0) -> str:
    """Two connect tests and one DNS lookup. No data is sent."""
    results = {}

    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=timeout):
            results["address"] = True
    except OSError:
        results["address"] = False

    try:
        socket.getaddrinfo("example.com", 443, proto=socket.IPPROTO_TCP)
        results["dns"] = True
    except OSError:
        results["dns"] = False

    results["name"] = False
    if results["dns"]:
        try:
            with socket.create_connection(("example.com", 443), timeout=timeout):
                results["name"] = True
        except OSError:
            results["name"] = False

    lines = [
        "Connect by numeric address (1.1.1.1:443): " + ("yes" if results["address"] else "no"),
        "DNS lookup (example.com): " + ("yes" if results["dns"] else "no"),
        "Connect by name (example.com:443): " + ("yes" if results["name"] else "no"),
        "Proxy configured in the environment: " + ("yes" if proxy_configured() else "no"),
    ]
    if results["address"] and results["dns"] and results["name"]:
        verdict = "Internet works for normal connections."
    elif results["address"] and not results["dns"]:
        verdict = ("The internet connection works, but DNS does not. This usually means a "
                   "DNS server or DNS setting problem.")
    elif results["dns"] and not results["name"]:
        verdict = ("Names resolve, but connections to the internet fail. A firewall or proxy "
                   "is blocking them, or the network requires a login.")
    elif not results["address"] and results["dns"]:
        verdict = ("DNS resolves, but the direct connection test failed. A firewall or proxy "
                   "may be blocking direct connections.")
    else:
        verdict = ("No internet connection (or a firewall blocks these test addresses). "
                   "Check the cable/Wi-Fi and the router.")
    lines.append("Verdict: " + verdict)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Uptime and restart pending
# ---------------------------------------------------------------------------

def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    return ", ".join(parts)


def _reboot_pending_linux() -> Optional[bool]:
    return (os.path.exists("/var/run/reboot-required")
            or os.path.exists("/run/reboot-required"))


def _reboot_pending_windows() -> Optional[bool]:
    import winreg

    paths = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
    )
    for path in paths:
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
            key.Close()
            return True
        except OSError:
            continue
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager",
        )
        try:
            value, _ = winreg.QueryValueEx(key, "PendingFileRenameOperations")
            if value:
                return True
        finally:
            key.Close()
    except OSError:
        pass
    return False


def check_uptime_and_reboot(family: str) -> str:
    if family == "Windows":
        try:
            milliseconds = ctypes.windll.kernel32.GetTickCount64()
            uptime = milliseconds / 1000.0
            lines = [f"Time since restart: {format_duration(uptime)}"]
        except (AttributeError, OSError):
            lines = ["Time since restart: could not be read"]
        pending = _reboot_pending_windows()
        lines.append("Restart pending: " + ("unknown" if pending is None else ("yes" if pending else "no")))
        return "\n".join(lines)

    if family == "Darwin":
        ok, out, _ = _run(["sysctl", "-n", "kern.boottime"])
        match = re.search(r"sec\s*=\s*(\d+)", out or "")
        if ok and match:
            import time
            uptime = time.time() - int(match.group(1))
            lines = [f"Time since restart: {format_duration(uptime)}"]
        else:
            lines = ["Time since restart: could not be read"]
        lines.append("Restart pending: unknown (macOS has no simple marker)")
        return "\n".join(lines)

    uptime = None
    text = _read("/proc/uptime")
    if text:
        try:
            uptime = float(text.split()[0])
        except (ValueError, IndexError):
            uptime = None
    lines = [f"Time since restart: {format_duration(uptime)}" if uptime is not None
             else "Time since restart: could not be read"]
    pending = _reboot_pending_linux()
    lines.append("Restart pending: " + ("yes" if pending else "no"))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# ask_user
# ---------------------------------------------------------------------------

def ask_user(arguments: dict, context: ToolContext) -> str:
    question = str(arguments.get("question", "")).strip()
    options = arguments.get("options") or []
    if context.asker is None:
        raise RuntimeError("no interactive user is available to answer this question.")
    answer = context.asker(question, options)
    if answer is None or not str(answer).strip():
        return "The user did not answer."
    return "The user answered: " + str(answer).strip()


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

def _no_args() -> dict:
    return {"type": "object", "properties": {}, "additionalProperties": False}


ASK_USER_SPEC = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "minLength": 3, "maxLength": 300},
        "options": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 120},
            "minItems": 2,
            "maxItems": 4,
        },
    },
    "required": ["question", "options"],
    "additionalProperties": False,
}


def _args_summary(args: dict) -> str:
    if not args:
        return ""
    return ", ".join(f"{key}={value}" for key, value in args.items())


def build_read_tools(family: Optional[str] = None) -> list:
    """The read-only toolbox plus ask_user, for one operating system."""
    family = family or platform.system()

    def disk(_args, _ctx):
        return check_disk_space(family)

    def memory(_args, _ctx):
        return check_memory_and_programs(family)

    def startup(_args, _ctx):
        return check_startup_programs(family)

    def errors(args, _ctx):
        return check_recent_errors(family, int(args.get("hours", 24)))

    def network(_args, _ctx):
        return check_network()

    def uptime(_args, _ctx):
        return check_uptime_and_reboot(family)

    def summary_hours(args):
        return f"recent errors (last {args.get('hours', 24)} hours)"

    return [
        Tool(
            name="check_disk_space",
            description=("Show free and total space for each disk. Use when the user mentions "
                         "disk space, a full drive, or failed downloads/updates."),
            parameters=_no_args(),
            handler=disk,
            summary=lambda _args: "disk space",
        ),
        Tool(
            name="check_memory_and_programs",
            description=("Show total and available RAM, CPU load on Linux/macOS, and the top "
                         "programs by memory. Use for slowness, freezing or memory problems."),
            parameters=_no_args(),
            handler=memory,
            summary=lambda _args: "memory and top programs",
        ),
        Tool(
            name="check_startup_programs",
            description=("List programs that start automatically at login. Use for slow startup "
                         "or unexpected programs."),
            parameters=_no_args(),
            handler=startup,
            summary=lambda _args: "startup programs",
        ),
        Tool(
            name="check_recent_errors",
            description=("Read the most recent error-level system log lines (up to 25). "
                         "Use for crashes, blue screens, repeated error messages or unexpected restarts."),
            parameters={
                "type": "object",
                "properties": {
                    "hours": {"type": "integer", "minimum": 1, "maximum": 72},
                },
                "additionalProperties": False,
            },
            handler=errors,
            summary=summary_hours,
        ),
        Tool(
            name="check_network",
            description=("Test the internet connection: connect by numeric address, DNS lookup, "
                         "connect by name, and whether a proxy is configured. Use for no internet, "
                         "web pages not loading, or DNS problems."),
            parameters=_no_args(),
            handler=network,
            summary=lambda _args: "network connection",
        ),
        Tool(
            name="check_uptime_and_reboot",
            description=("Show how long since the last restart and whether Windows/Linux is waiting "
                         "for a restart. Use for odd behavior after updates or repeated problems."),
            parameters=_no_args(),
            handler=uptime,
            summary=lambda _args: "uptime and restart state",
        ),
        Tool(
            name="ask_user",
            description=("Ask the user one question with 2 to 4 short options when you need a "
                         "decision or a fact only they know. The user may also type a different answer."),
            parameters=ASK_USER_SPEC,
            handler=ask_user,
            summary=lambda args: "waiting for the user's answer",
        ),
    ]
