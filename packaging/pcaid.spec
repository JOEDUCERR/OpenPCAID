# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for the three pcaid entry points.

Each entry point gets its own onedir bundle so the command-line tool does not
carry the GUI toolkit and the model-admin tool remains usable on an IT
workstation. Nothing here downloads Ollama or a model.
"""
from pathlib import Path

ROOT = Path(SPECPATH).parent
ENTRY = ROOT / "packaging"

datas = [(str(ROOT / "pcaid" / "models.json"), "pcaid")]

targets = [
    ("pcaid", ENTRY / "entry_cli.py", True),
    ("pcaid-gui", ENTRY / "entry_gui.py", False),
    ("pcaid-model-admin", ENTRY / "entry_admin.py", True),
]

for name, script, console in targets:
    # Only the desktop bundle needs the Qt toolkit. The CLI and admin tools
    # keep the optional --gui path importable but report the missing optional
    # dependency instead of shipping a second copy of Qt.
    excludes = ["tkinter"]
    if name != "pcaid-gui":
        excludes += ["PySide6", "shiboken6"]
    analysis = Analysis(
        [str(script)],
        pathex=[str(ROOT)],
        binaries=[],
        datas=datas,
        hiddenimports=[],
        hookspath=[],
        runtime_hooks=[],
        excludes=excludes,
        noarchive=False,
    )
    pyz = PYZ(analysis.pure)
    exe = EXE(
        pyz,
        analysis.scripts,
        [],
        exclude_binaries=True,
        name=name,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=console,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
    )
    COLLECT(
        exe,
        analysis.binaries,
        analysis.datas,
        strip=False,
        upx=False,
        name=name,
    )
