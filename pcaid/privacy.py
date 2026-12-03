"""
privacy.py - keep personal data out of anything the model (or a log) can see.

The rules from PROJECT.md:
  * No host name, user name, serial number, IP/MAC address or home folder
    path is sent to the model.
  * Tool output comes from the PC, so it may contain those things by accident.
    Every tool result passes through sanitize() before it reaches the model.

sanitize() is deliberately conservative: it removes things it is sure about
(host name, user name, home directory) and obvious network addresses. It does
not try to rewrite arbitrary text, because that would damage useful output
such as log messages and version numbers.
"""
from __future__ import annotations

import getpass
import os
import re
import socket
from typing import Iterable, Optional

# An IPv4 address, but not a version number such as 10.0.26200: every part
# must be 0-255 and the address must not be part of a longer dotted number.
_IPV4 = re.compile(
    r"(?<![\d.])"
    r"((?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)"
    r"(?![\d.])"
)
# A dotted number right after one of these words is far more likely to be a
# version or build number than an address (for example "Python 3.12.3.1").
_VERSION_CONTEXT = re.compile(
    r"(?i)(?:version|build|release|kernel|python|ollama|windows|macos|ubuntu|"
    r"debian|fedora|centos|arch)\s*[:=]?\s*$"
)
_MAC = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
# IPv6, including compressed forms. Requiring at least three colons (or a
# compressed "::") keeps clock times such as 12:30:45 out of the match.
_IPV6 = re.compile(
    r"(?<![:0-9A-Fa-f])"
    r"(?:"
    r"(?:[0-9A-Fa-f]{1,4}:){3,7}[0-9A-Fa-f]{1,4}"
    r"|(?:[0-9A-Fa-f]{1,4}:){1,7}:[0-9A-Fa-f]{1,4}"
    r"|:(?::[0-9A-Fa-f]{1,4}){1,7}"
    r"|::1"
    r")"
    r"(?:%[0-9A-Za-z_.-]+)?"
    r"(?![:0-9A-Fa-f])"
)
# A home-directory path: /home/name, /Users/name, C:\Users\name,
# C:\Documents and Settings\name, and the rest of that path.
_HOME_PATH = re.compile(
    r"(?:[A-Za-z]:\\(?:Users|Documents and Settings)\\[^\\\s]+[^ \t\r\n\"']*"
    r"|/home/[^/\s]+[^ \t\r\n\"']*"
    r"|/Users/[^/\s]+[^ \t\r\n\"']*"
    r"|/var/root(?:/[^ \t\r\n\"']*)?"
    r"|/root(?=/|\s|$)(?:/[^ \t\r\n\"']*)?)",
    re.IGNORECASE,
)
# A UNC share (\\server\share\...). The server name is often a person or a
# company, so the whole path is replaced.
_UNC_PATH = re.compile(r"\\\\[^\\\s\"']+\\[^\\\s\"']+(?:\\[^ \t\r\n\"']*)*")
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+(?![\w-])")
# key=value / key: value secrets. Keep the key so logs remain readable.
_SECRET = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
    r"client[_-]?secret|password|passwd|secret)"
    r"(\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


# Words that are also ordinary OS/distribution names. Redacting them would
# mangle useful diagnostics (for example turning "Ubuntu 24.04" into
# "[private] 24.04") without protecting anything identifying.
_COMMON_NAMES = {
    "localhost", "unknown", "ubuntu", "debian", "fedora", "centos", "arch",
    "linux", "windows", "macos", "darwin", "root", "admin", "user", "test",
}


def _names() -> Iterable[str]:
    """Candidate private strings, longest first so substrings do not win."""
    seen = set()
    for value in (
        _safe(lambda: socket.gethostname()),
        _safe(lambda: socket.getfqdn()),
        _safe(getpass.getuser),
        os.environ.get("USER"),
        os.environ.get("USERNAME"),
        os.environ.get("LOGNAME"),
    ):
        if (value and len(value) >= 3
                and value.lower() not in _COMMON_NAMES):
            seen.add(value)
    return sorted(seen, key=len, reverse=True)


def _redact_ipv4(text: str) -> str:
    """Replace addresses, but leave a dotted version/build number alone."""
    def replace(match):
        prefix = text[max(0, match.start() - 40):match.start()]
        if _VERSION_CONTEXT.search(prefix):
            return match.group(0)
        return "[address]"

    return _IPV4.sub(replace, text)


def _safe(func) -> Optional[str]:
    try:
        return func()
    except Exception:  # a broken environment must not stop the chat
        return None


def home_directory() -> Optional[str]:
    value = _safe(lambda: os.path.expanduser("~"))
    if value and value not in ("~", "/", "\\"):
        return value
    return None


def sanitize(text: str, extra: Iterable[str] = ()) -> str:
    """Remove likely personal data from text that is about to leave the PC.

    `extra` lets a caller add values it knows are private (for example a
    device name from a profile).
    """
    if not text:
        return text
    cleaned = str(text)
    home = home_directory()
    if home:
        cleaned = cleaned.replace(home, "[home]")

    for value in sorted(set(extra), key=len, reverse=True):
        if value and len(value) >= 3:
            cleaned = re.sub(re.escape(value), "[private]", cleaned, flags=re.IGNORECASE)

    for value in _names():
        cleaned = re.sub(re.escape(value), "[private]", cleaned, flags=re.IGNORECASE)

    cleaned = _SECRET.sub(lambda m: m.group(1) + m.group(2) + "[secret]", cleaned)
    cleaned = _BEARER.sub("Bearer [secret]", cleaned)
    cleaned = _UNC_PATH.sub("[unc]", cleaned)
    cleaned = _HOME_PATH.sub("[home]", cleaned)
    cleaned = _MAC.sub("[mac]", cleaned)
    cleaned = _IPV6.sub("[address]", cleaned)
    cleaned = _redact_ipv4(cleaned)
    cleaned = _EMAIL.sub("[email]", cleaned)
    return cleaned


def sanitize_structured(value, depth: int = 0):
    """Sanitize a JSON-like diagnostic before it reaches the model or a log.

    Tool results are usually strings; profiles and arguments are dicts. This
    keeps the shape (so the model can still reason about it) while applying the
    same string rules everywhere.
    """
    if depth > 8:
        return "[deep]"
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, dict):
        return {str(key): sanitize_structured(item, depth + 1)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_structured(item, depth + 1) for item in value]
    return value


def redact_value(value, depth: int = 0):
    """Recursively sanitize JSON-like values for the log."""
    if depth > 6:
        return "[deep]"
    if isinstance(value, str):
        return sanitize(value)
    if isinstance(value, dict):
        return {str(key): redact_value(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(item, depth + 1) for item in value]
    return value
