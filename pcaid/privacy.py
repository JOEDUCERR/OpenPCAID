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
_MAC = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
# A home-directory path: /home/name, /Users/name, C:\Users\name
_HOME_PATH = re.compile(
    r"(?:[A-Za-z]:\\Users\\[^\\\s]+|/home/[^/\s]+|/Users/[^/\s]+)",
    re.IGNORECASE,
)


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
        if value and len(value) >= 3 and value.lower() not in ("localhost", "unknown"):
            seen.add(value)
    return sorted(seen, key=len, reverse=True)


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

    cleaned = _HOME_PATH.sub("[home]", cleaned)
    cleaned = _MAC.sub("[mac]", cleaned)
    cleaned = _IPV4.sub("[address]", cleaned)
    return cleaned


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
