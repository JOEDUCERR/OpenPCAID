#!/usr/bin/env python3
"""Create a release-integrity manifest for built packages.

The manifest records only facts that can be observed locally:

* application version and optional build identifier,
* host OS and architecture used for the build,
* each artifact's file name, package type, SHA-256 and size,
* whether the artifact name/markers say it is signed, unsigned or notarized.

A SHA-256 checksum is explicitly recorded as a checksum, never as a signature.
The script does not claim that a package is signed unless its name and marker
files say so. Use the platform signing tools to verify real signatures.

Usage:
    python packaging/release_manifest.py [--folder dist/packages] [--require-signed]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_SUFFIXES = {
    ".deb": "debian",
    ".msix": "msix",
    ".pkg": "macos-pkg",
    ".dmg": "macos-dmg",
    ".zip": "archive",
    ".rpm": "rpm",
    ".zst": "arch-package",
    ".pkg.tar.zst": "arch-package",
}


def version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("version = "):
            return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return "0.0.0"


def build_id() -> str:
    value = os.environ.get("PCAID_BUILD_ID", "").strip()
    if value:
        return value
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"], cwd=str(ROOT),
            capture_output=True, text=True, timeout=10, check=False, shell=False)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unrecorded"


def package_type(path: Path) -> str:
    name = path.name.lower()
    for suffix, kind in sorted(PACKAGE_SUFFIXES.items(), key=lambda item: -len(item[0])):
        if name.endswith(suffix):
            if "_unsigned" in name:
                return kind + "-unsigned"
            return kind
    return "file"


def signing_status(path: Path) -> str:
    name = path.name.lower()
    if "unsigned" in name or (path.parent / (path.name + ".UNSIGNED.txt")).exists():
        return "UNSIGNED"
    if "not-notarized" in name:
        return "SIGNED-NOT-NOTARIZED"
    if name.endswith((".deb", ".msix", ".pkg", ".dmg")):
        return "SIGNED-UNVERIFIED"
    return "NOT-APPLICABLE"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def scan(folder: Path) -> list:
    rows = []
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        if not path.is_file():
            continue
        if path.name.endswith((".sha256", ".sha256sum", ".txt", ".json")):
            continue
        rows.append({
            "file": path.name,
            "package_type": package_type(path),
            "size_bytes": path.stat().st_size,
            "sha256": sha256(path),
            "signing_status": signing_status(path),
        })
    return rows


def architecture() -> str:
    machine = platform.machine().lower()
    return {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64",
            "arm64": "arm64"}.get(machine, machine or "unknown")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", default=str(ROOT / "dist" / "packages"),
                        help="folder containing built packages")
    parser.add_argument("--out", default="",
                        help="manifest path (default: <folder>/release-manifest.json)")
    parser.add_argument("--require-signed", action="store_true",
                        help="exit non-zero when any package is not signed")
    args = parser.parse_args(argv)
    folder = Path(args.folder).expanduser()
    if not folder.is_dir():
        print(f"No package folder: {folder}", file=sys.stderr)
        return 1
    artifacts = scan(folder)
    if not artifacts:
        print(f"No package artifacts found in {folder}", file=sys.stderr)
        return 1
    unsigned = [row["file"] for row in artifacts
                if row["signing_status"] in ("UNSIGNED", "SIGNED-NOT-NOTARIZED")]
    manifest = {
        "manifest_schema_version": "1.0",
        "application": "pcaid",
        "application_version": version(),
        "build_identifier": build_id(),
        "built_at": datetime.now(timezone.utc).replace(microsecond=0)
                            .isoformat().replace("+00:00", "Z"),
        "build_host": {
            "os": platform.system(),
            "release": platform.release(),
            "architecture": architecture(),
        },
        "note": ("SHA-256 values are checksums, not signatures. Signing status "
                 "is derived only from artifact names and marker files; verify "
                 "real signatures with the platform signing tool."),
        "artifacts": artifacts,
    }
    target = Path(args.out).expanduser() if args.out else folder / "release-manifest.json"
    target.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    text_lines = [
        f"pcaid {manifest['application_version']} build {manifest['build_identifier']}",
        f"Host: {manifest['build_host']['os']} {manifest['build_host']['architecture']}",
        "",
    ]
    for row in artifacts:
        text_lines.append(
            f"{row['file']}\n  type: {row['package_type']}\n  size: {row['size_bytes']}\n"
            f"  sha256: {row['sha256']}\n  signing: {row['signing_status']}")
    (folder / "release-manifest.txt").write_text("\n".join(text_lines) + "\n",
                                                  encoding="utf-8")
    print("Release manifest written:", target)
    print("Unsigned or not notarized artifacts:", ", ".join(unsigned) or "none")
    if unsigned:
        print("These artifacts must not be presented as trusted production releases.",
              file=sys.stderr)
    if args.require_signed and unsigned:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
