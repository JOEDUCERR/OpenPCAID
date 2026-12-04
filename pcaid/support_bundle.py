"""
support_bundle.py - build a local, redacted support archive for IT.

Nothing is uploaded.  The export is explicit: the caller shows the generated
preview, the user approves, and only then is a zip written.

Bundle schema version: 1.0 (independent of the report schema version)
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import stat
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import __version__
from .privacy import sanitize_structured
from .reports import (REPORT_SCHEMA_VERSION, render_employee, render_technician,
                      validate_report)

BUNDLE_SCHEMA_VERSION = "1.0"
EXPORT_MODES = ("employee", "technician")

# Fixed names only. No value from the model or the report becomes a path.
_BUNDLE_FILES = (
    "manifest.json",
    "report.json",
    "report.txt",
    "system-profile.json",
    "diagnostic-checks.json",
    "action-history.json",
    "verification-results.json",
    "application-info.json",
    "README.txt",
)

_REDACTION_MARKERS = ("[address]", "[private]", "[home]", "[mac]", "[email]",
                      "[secret]", "[unc]")


class ExportError(Exception):
    """The bundle cannot be built safely."""


class ExportCancelled(ExportError):
    """The user did not approve the export."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _count_markers(text: str) -> dict:
    result = {}
    for marker in _REDACTION_MARKERS:
        count = text.count(marker)
        if count:
            result[marker.strip("[]")] = count
    return result


def _json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True,
                       default=str) + "\n").encode("utf-8")


def _employee_report(report: dict) -> dict:
    """A minimal view: no raw measurement payloads, no environment dump."""
    profile = report.get("platform") or {}
    checks = []
    for check in report.get("checks") or []:
        checks.append({
            "id": check.get("id"),
            "tool": check.get("tool"),
            "category": check.get("category"),
            "status": check.get("status"),
            "duration_ms": check.get("duration_ms"),
            "warnings": list(check.get("warnings") or []),
            "errors": list(check.get("errors") or []),
            "complete": check.get("complete"),
            "summary": (check.get("data") or {}).get("summary")
            if isinstance(check.get("data"), dict) else None,
        })
    return {
        "schema_version": report.get("schema_version"),
        "report_id": report.get("report_id"),
        "created_at": report.get("created_at"),
        "generated_at": report.get("generated_at"),
        "application_version": report.get("application_version"),
        "mode": "employee",
        "model": {"name": (report.get("model") or {}).get("name")},
        "platform": {key: profile.get(key) for key in ("name", "version", "family", "arch")
                     if profile.get(key) is not None},
        "problem": report.get("problem") or {},
        "checks": checks,
        "findings": report.get("findings") or [],
        "assessment": report.get("assessment") or {},
        "recommendations": report.get("recommendations") or [],
        "actions": report.get("actions") or [],
        "verification": report.get("verification") or [],
        "final_outcome": report.get("final_outcome"),
        "final_outcome_reason": report.get("final_outcome_reason"),
        "limitations": report.get("limitations") or [],
    }


def redact_report(report: dict, mode: str = "employee") -> dict:
    if mode not in EXPORT_MODES:
        raise ExportError("unknown export mode")
    chosen = _employee_report(report) if mode == "employee" else report
    redacted = sanitize_structured(chosen)
    # Keep the declared mode consistent with the export profile.
    redacted["mode"] = mode
    return redacted


def _build_files(report: dict, mode: str) -> dict:
    redacted = redact_report(report, mode)
    renderer = render_employee if mode == "employee" else render_technician
    rendered = renderer(redacted)
    platform_info = redacted.get("platform") or {}
    application_info = {
        "name": "pcaid",
        "version": __version__,
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "os": platform.system(),
        "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "export_mode": mode,
        "generated_at": _now(),
    }
    readme = (
        "pcaid support bundle\n"
        "====================\n\n"
        "This archive was created locally by pcaid. It was not uploaded anywhere.\n"
        "It contains a diagnostic report and bounded evidence collected for one\n"
        "troubleshooting session. Personal identifiers, home paths, addresses and\n"
        "secrets have been replaced with privacy markers (square-bracket words).\n\n"
        "Files:\n"
        "  manifest.json              hashes and bundle metadata\n"
        "  report.json                the redacted structured report\n"
        "  report.txt                 a human-readable rendering\n"
        "  system-profile.json        basic platform information\n"
        "  diagnostic-checks.json     bounded check results\n"
        "  action-history.json        approved actions and their results\n"
        "  verification-results.json  before/after verification evidence\n"
        "  application-info.json      pcaid and schema versions\n"
    )
    files = {
        "report.json": _json_bytes(redacted),
        "report.txt": (rendered + "\n").encode("utf-8"),
        "system-profile.json": _json_bytes(platform_info),
        "diagnostic-checks.json": _json_bytes(redacted.get("checks") or []),
        "action-history.json": _json_bytes(redacted.get("actions") or []),
        "verification-results.json": _json_bytes(redacted.get("verification") or []),
        "application-info.json": _json_bytes(application_info),
        "README.txt": readme.encode("utf-8"),
    }
    return files


def build_preview(report: dict, mode: str = "employee") -> tuple:
    """Return (preview_text, files, manifest). No file is written."""
    if not isinstance(report, dict):
        raise ExportError("no report was supplied")
    errors = validate_report(report)
    if errors:
        raise ExportError("the report is not valid: " + "; ".join(errors[:5]))
    files = _build_files(report, mode)
    all_text = "\n".join(data.decode("utf-8", "replace") for data in files.values())
    redactions = _count_markers(all_text)
    report_id = str(report.get("report_id") or "unknown")
    name = f"pcaid-support-{report_id[:12]}.zip"
    manifest = {
        "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "application_version": __version__,
        "report_id": report_id,
        "created_at": _now(),
        "export_mode": mode,
        "redaction": {
            "applied": True,
            "markers": redactions,
            "raw_system_logs_included": False,
            "environment_dump_included": False,
        },
        "files": [
            {"name": name, "size": len(data),
             "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in sorted(files.items())
        ],
    }
    lines = [
        "SUPPORT BUNDLE PREVIEW",
        "",
        f"Bundle: {name}",
        f"Report: {report_id}",
        f"Mode: {mode}",
        f"Files: {len(files) + 1}",
    ]
    for name, data in sorted(files.items()):
        lines.append(f"  - {name} ({len(data)} bytes)")
    lines.append("  - manifest.json (SHA-256 hashes and bundle metadata)")
    lines.extend([
        "",
        "Sensitive information:",
        "  raw system logs: NOT INCLUDED",
        "  environment dump: NOT INCLUDED",
    ])
    if redactions:
        for key, count in sorted(redactions.items()):
            lines.append(f"  {key}: {count} replaced")
    else:
        lines.append("  no redaction markers were needed in this export")
    lines.extend(["", "The archive is written locally. Nothing is uploaded.",
                  "", "Export support bundle? [y/N]"])
    return "\n".join(lines), files, manifest


def _validate_destination(destination: str, overwrite: bool) -> Path:
    path = Path(destination).expanduser()
    if path.exists() and not overwrite:
        raise ExportError(f"{path} already exists; choose another name or allow overwrite")
    if path.is_dir():
        raise ExportError("the destination is a directory")
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExportError("the destination folder cannot be created: " +
                          exc.__class__.__name__) from exc
    # Refuse privileged system locations: a support bundle is user data.
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise ExportError("the destination path cannot be resolved") from exc
    forbidden = [Path("/etc"), Path("/usr"), Path("/bin"), Path("/sbin"),
                 Path("/boot"), Path("/var/lib")]
    if os.name != "nt":
        for root in forbidden:
            try:
                resolved.relative_to(root)
                raise ExportError("refusing to write a support bundle into a system directory")
            except ValueError:
                continue
    return path


def export_support_bundle(report: dict, destination: Optional[str] = None,
                          mode: str = "employee", consent: bool = False,
                          overwrite: bool = False,
                          preview: Optional[tuple] = None) -> str:
    """Write the bundle. Raises ExportCancelled unless consent is explicit."""
    if not consent:
        raise ExportCancelled("the user did not approve the export")
    if preview is None:
        preview = build_preview(report, mode)
    _text, files, manifest = preview
    report_id = str(report.get("report_id") or "unknown")
    target = destination or str(Path.home() / f"pcaid-support-{report_id[:12]}.zip")
    path = _validate_destination(target, overwrite)

    # Build beside the destination, not in the system temp folder: os.replace
    # is only atomic within one filesystem, and Windows may put TEMP on another
    # drive. mkstemp also creates the file with owner-only permissions.
    handle, temp_name = tempfile.mkstemp(prefix=".pcaid-export-", suffix=".zip",
                                         dir=str(path.parent))
    os.close(handle)
    temp_zip = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in _BUNDLE_FILES:
                if name == "manifest.json":
                    continue
                if name not in files:
                    continue
                info = zipfile.ZipInfo(name)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                archive.writestr(info, files[name])
            info = zipfile.ZipInfo("manifest.json")
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, _json_bytes(manifest))
        # Validate the archive before publishing it.
        with zipfile.ZipFile(temp_zip, "r") as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ExportError("the archive failed its integrity check")
            names = set(archive.namelist())
            if names != set(_BUNDLE_FILES):
                raise ExportError("the archive has an unexpected file list")
        os.replace(temp_zip, path)
    except Exception:
        try:
            if temp_zip.exists():
                temp_zip.unlink()
        except OSError:
            pass
        raise
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    return str(path)


def inspect_bundle(path: str) -> dict:
    """Read a bundle's manifest. Only fixed, safe names are read."""
    with zipfile.ZipFile(path, "r") as archive:
        names = set(archive.namelist())
        if any(name.startswith("/") or ".." in Path(name).parts for name in names):
            raise ExportError("the bundle contains an unsafe archive path")
        if "manifest.json" not in names:
            raise ExportError("the bundle has no manifest")
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    if manifest.get("bundle_schema_version") != BUNDLE_SCHEMA_VERSION:
        raise ExportError("unsupported support-bundle schema version")
    return manifest
