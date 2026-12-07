#!/usr/bin/env python3
"""Build the frozen pcaid applications with PyInstaller.

This script only builds development artifacts. Native installers are produced
by the platform scripts in packaging/linux, packaging/windows and packaging/macos.
Those scripts label anything that was not signed with real organisation
credentials as UNSIGNED. This script never creates, emulates or prints a key or
a certificate.

Usage:
    python packaging/build.py [--clean]

Output:
    dist/pcaid/              command-line application
    dist/pcaid-gui/          desktop application
    dist/pcaid-model-admin/  IT model-distribution tool
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "pcaid.spec"
DIST = ROOT / "dist"


def version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("version = "):
            return stripped.split("=", 1)[1].strip().strip('"').strip("'")
    return "0.0.0"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", action="store_true",
                        help="remove previous build output first")
    args = parser.parse_args(argv)

    pyinstaller = os.environ.get("PYINSTALLER") or shutil.which("pyinstaller")
    if not pyinstaller:
        sibling = Path(sys.executable).with_name(
            "pyinstaller.exe" if os.name == "nt" else "pyinstaller")
        if sibling.is_file():
            pyinstaller = str(sibling)
    if not pyinstaller:
        print("PyInstaller was not found. Install it in the build environment:\n"
              "  python -m pip install pyinstaller\n"
              "PyInstaller is a build-time tool; it is not a runtime dependency.",
              file=sys.stderr)
        return 2
    if args.clean:
        for folder in (ROOT / "build", DIST):
            if folder.exists():
                shutil.rmtree(folder)
    DIST.mkdir(parents=True, exist_ok=True)
    command = [pyinstaller, "--noconfirm", "--clean", str(SPEC)]
    print("Running:", " ".join(command))
    result = subprocess.run(command, cwd=str(ROOT), check=False)
    if result.returncode != 0:
        return result.returncode
    for name in ("pcaid", "pcaid-gui", "pcaid-model-admin"):
        if not (DIST / name).is_dir():
            print(f"Expected build output is missing: dist/{name}", file=sys.stderr)
            return 1
    note = DIST / f"pcaid-{version()}-UNSIGNED.txt"
    note.write_text(
        "UNSIGNED DEVELOPMENT BUILD\n"
        "These are local PyInstaller artifacts, not signed installers.\n"
        "Do not distribute them as a signed release. Native package scripts\n"
        "produce signed artifacts only when real organisation credentials are\n"
        "provided through the documented environment variables.\n",
        encoding="utf-8",
    )
    print(f"Built unsigned development artifacts in {DIST}")
    print(f"Marker: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
