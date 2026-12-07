# pcaid Phase 3 validation

Phase 3 adds a guided desktop interface, searchable report history, signed
installation packages, and IT-managed local model distribution. It does **not**
add telemetry, cloud inference, a web dashboard, LAN-exposed Ollama, an
unrestricted shell, weaker approvals, automatic elevation, automatic model
deletion or silent conversation retention.

This document records what was actually run in the build environment. Anything
that could not be run is listed as **NOT TESTED** or **BLOCKED** with the exact
command needed on the target platform.

- Date: 2026-12-07
- Branch: `dev`
- Last Phase 2 commit: `a0050b2 Phase 2 implemented`
- App version: `0.6.0`
- Host: Ubuntu 24.04.4, Linux x86_64, Python 3.12.3

## 1. Summary

| Area | Result |
| --- | --- |
| Full automated suite | **PASS** — 387 tests, 1 skipped |
| Phase 3 tests | **PASS** — 44 tests, 1 skipped |
| Python compile check | **PASS** |
| Frozen CLI / GUI / model-admin build (PyInstaller) | **PASS** (Linux) |
| Debian `.deb` build and content inspection | **PASS**, artifact labeled `UNSIGNED` |
| Desktop construction and navigation (Qt offscreen) | **PASS** |
| Desktop under a real X server (`xvfb-run`) | **BLOCKED** — host lacks Qt `xcb` runtime libraries |
| Signed catalog keygen/build/sign/verify round trip | **PASS** |
| Tampered catalog rejection | **PASS** — fails closed |
| Windows MSIX build/sign | **NOT TESTED** |
| macOS `.app`/`.pkg`/`.dmg`, signing, notarization | **NOT TESTED** |
| Real registry pull with a production digest | **NOT TESTED** |
| Real GGUF import through `ollama create` | **NOT TESTED** |
| Real Windows/macOS desktop use | **NOT TESTED** |
| Arch `PKGBUILD` build | **NOT TESTED** |

The Phase 1 and Phase 2 behavior is preserved: the suite grew from 343 to 387
tests with no Phase 1/2 test removed or weakened.

## 2. Automated tests

```sh
# Core only (no GUI extras):
python3 -m unittest discover -s tests

# With optional GUI, crypto and packaging extras:
python3 -m venv .venv
.venv/bin/pip install ".[gui,crypto]" pyinstaller
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
```

Result:

```text
Ran 387 tests in 4.148s
OK (skipped=1)
```

The skip is `test_gui_entry_point_explains_the_optional_dependency`, which only
applies when PySide6 is **not** installed. A core-only run (system Python without
the extras) also reports 387 tests with 5 desktop tests skipped, confirming that
the terminal package and its tests work without PySide6.

Phase 3 test files:

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase3_history.py` | 10 | index build/rebuild, corrupt and future-schema reports preserved, search/filters, retention confirmation, clear confirmation, path containment, owner-only storage, export preview reusing Phase 2 |
| `tests/test_phase3_models.py` | 14 | owner-only key generation, signed catalog verify, tampering/unknown key, revoked/expired key and rollback, expired catalog, invalid policy fail-closed, licence/attribution, admin round trip, status/update states, digest mismatch without deletion, unapproved model refusal, platform/resource preflight, artifact hash/size |
| `tests/test_phase3_services.py` | 12 | shared engine against fake Ollama, report platform identity exclusion, approved/unapproved model selection, no-fitting-model error, managed-policy fail-closed, settings defaults/normalization/owner-only |
| `tests/test_phase3_gui.py` | 8 | window construction and navigation, employee/technician report rendering, history page refresh and open, install blocked by policy, safe default ask/approval dialogs, `--help`/`--version` without a window, missing-PySide6 fallback |

The shared service test proves that the GUI and CLI use one diagnostic engine:
`TroubleshootingEngine` ran a real turn against the fake Ollama server, produced
a streamed answer and built a report that passed the existing validator.

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest \
  tests.test_phase3_history tests.test_phase3_models \
  tests.test_phase3_services tests.test_phase3_gui
# Ran 44 tests — OK (skipped=1)
```

## 3. Frozen applications

Bundler: **PyInstaller 6.22.3**.

```sh
.venv/bin/python packaging/build.py --clean
```

Generated (Linux x86_64):

| Path | Size | Smoke result |
| --- | --- | --- |
| `dist/pcaid/pcaid` | 189 MB tree | `--help` exits 0 |
| `dist/pcaid-gui/pcaid-gui` | 189 MB tree | `--help`/`--version` exit 0; stays running under `QT_QPA_PLATFORM=offscreen` |
| `dist/pcaid-model-admin/pcaid-model-admin` | 36 MB tree | `--help` exits 0; status JSON valid |

The frozen GUI was started for 6 seconds with the offscreen platform; it created
its window and remained running until the timeout. `timeout` returning 124 is
the expected "still running" result. This proves the bundle starts and loads
Qt; it is not a substitute for interactive use on a real desktop.

`packaging/build.py` writes `dist/pcaid-<version>-UNSIGNED.txt`. The frozen
bundles are development artifacts, not signed installers.

## 4. Debian package (Linux)

```sh
bash packaging/linux/build-deb.sh
```

Result:

```text
Created: dist/packages/pcaid_0.6.0_amd64_UNSIGNED.deb
Signed:  no
```

- Size: 122 MB.
- `dpkg-deb -I` shows `Package: pcaid`, `Version: 0.6.0`,
  `Architecture: amd64`, and `Recommends: ollama` (**not** `Depends`).
- `dpkg-deb -c` shows the frozen CLI, GUI and model-admin trees under
  `/opt/pcaid/`, wrappers in `/usr/bin/`, the desktop entry and the icon.
- No model weights and no Ollama binary are inside the package.
- `postinst` only prints a note when Ollama is missing.
- `postrm` does nothing; it does **not** delete `~/.pcaid` or the Ollama cache.
- Because no real signing key was configured, the filename ends in
  `_UNSIGNED.deb` and a marker file explains it. Nothing was faked.

Signing was **NOT TESTED**; it requires `dpkg-sig` and an organisation GPG key:

```sh
PCAID_DEBSIGN_KEY=<gpg-key-id> bash packaging/linux/build-deb.sh
```

Installing the `.deb` system-wide was **not** performed on this workstation; the
archive structure and scripts were inspected instead. Removing a package with
no deletion scripts cannot remove user profile data, but a real install/remove
cycle on a disposable VM is still recommended before release.

## 5. Desktop interface

Environment: PySide6 6.12.1, Qt offscreen platform.

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python - <<'PY'
from PySide6.QtWidgets import QApplication
from pcaid.gui import MainWindow, apply_theme, QT_AVAILABLE
app = QApplication([])
apply_theme(app, "dark")
w = MainWindow(); w.show(); app.processEvents()
for page in ("home", "history", "models", "settings", "reports", "diagnosis"):
    w.navigate(page); app.processEvents()
print("QT_AVAILABLE", QT_AVAILABLE, "pages", w.stack.count(), "history", w.history.count)
w.close(); app.processEvents()
print("GUI smoke OK")
PY
```

Result:

```text
QT_AVAILABLE True pages 6 history 3
GUI smoke OK
```

Validated behavior in the offscreen tests:

- The six main pages exist and can be navigated.
- A history page reads a temporary report folder, enables Open on selection, and
  opens a report without running a diagnosis.
- Employee and technician report views render; the findings table is populated.
- The Models page disables installation when policy requires preinstallation.
- The ask dialog returns no answer unless the user chooses or types one.
- The approval dialog is not approved by default and stays unapproved when
  closed.
- `pcaid-gui --help` and `--version` print text and exit 0 without opening a
  window, so they work in headless environments.

**BLOCKED:** a real X11/Qt platform smoke test through `xvfb-run` failed because
this host does not have the Qt `xcb` system libraries installed:

```text
This application failed to start because no Qt platform plugin could be initialized.
```

This is a host dependency gap, not a code failure; the same code works with the
offscreen platform. Real desktop use on Ubuntu/Windows/macOS is **NOT TESTED**.

## 6. Signed model catalog

A disposable Ed25519 key and catalog were created in `/tmp/opencode`:

```sh
export PYTHONPATH=$PWD
V=.venv/bin/python
D=/tmp/opencode/pcaid-val

$V -m pcaid.model_admin keygen \
  --private "$D/key.pem" --public "$D/key.pub" --key-id val-2026

$V -m pcaid.model_admin build \
  --metadata packaging/models/example-catalog-metadata.json \
  --catalog-version 2026.12.01 \
  --expires-at 2027-12-01T00:00:00Z \
  --out "$D/cat.json"

$V -m pcaid.model_admin sign \
  --catalog "$D/cat.json" --key "$D/key.pem" \
  --key-id val-2026 --out "$D/signed.json"

$V -m pcaid.model_admin policy-template \
  --catalog-path "$D/signed.json" --key-id val-2026 \
  --public-key "$(cat "$D/key.pub")" > "$D/policy.json"
chmod 600 "$D/policy.json"

$V -m pcaid.model_admin verify \
  --catalog "$D/signed.json" --policy "$D/policy.json"
```

Result:

```text
Catalog signature VERIFIED.
  catalog version: 2026.12.01
  key id:          val-2026
  signed at:       2026-12-07T18:02:33Z
  models:          2
```

The private key is created with `0600` (asserted by tests) and was not written
to the repository. The test key is disposable and is not a trust anchor.

Tampering after signing was rejected:

```text
VERIFICATION FAILED: the model catalog signature is invalid
tamper_rc=1
```

Unit tests additionally cover unknown keys, revoked keys, keys outside their
validity window, expired catalogs, catalog rollback via
`minimum_catalog_version`, invalid policies, placeholder licences and
`redistribution_allowed: false`.

### Policy fail-closed

`load_policy` returns an inactive state when no policy exists, preserving
standalone pcaid behavior. If a policy file exists but is invalid, untrusted or
unsafe (symlink, group/other writable, wrong owner where checkable), the state
carries an error and the CLI, shared engine and GUI refuse to select or install
a model. Tests cover this path. The example policy in
`packaging/models/example-model-policy.json` deliberately contains placeholder
keys and therefore fails verification; it is a template, not trusted data.

### Managed model installation

The distribution tests use a fake Ollama server and fake artifacts. They verify:

- approved installed models are selected and unapproved tags are refused;
- a digest mismatch is shown as an update, not silently accepted;
- a failed update does not delete the old model;
- `require_preinstallation` and `allow_endpoint_installation: false` block
  endpoint installation;
- platform and RAM/VRAM/disk preflight rejects an unsuitable model with a
  reason;
- artifact size and SHA-256 are checked before activation.

**NOT TESTED:** a real registry pull whose digest is a production
`sha256:` manifest, and a real GGUF `ollama create` with backup/restore against
a live Ollama install. Both require a real approved model artifact and network
access, which were not available here.

## 7. Reports, history and privacy

The history tests use temporary report folders and assert:

- the index is written beside reports and rebuilt when missing or corrupt;
- corrupt reports and newer-schema reports are preserved unchanged with a
  compatibility warning;
- search and filters read metadata only and do not run diagnostics;
- delete refuses paths outside the report folder;
- clear and retention require explicit confirmation;
- the directory is `0700` and files `0600` on POSIX;
- export preview uses the existing Phase 2 support-bundle engine.

The report JSON remains the source of truth. `index.json` is a rebuildable
metadata cache, not a database. No conversation transcript is stored
automatically.

## 8. Packaging assets delivered

| Path | Purpose |
| --- | --- |
| `packaging/build.py`, `packaging/pcaid.spec` | PyInstaller build for three entry points |
| `packaging/entry_cli.py`, `entry_gui.py`, `entry_admin.py` | frozen entry points |
| `packaging/linux/build-deb.sh`, `pcaid.desktop` | Debian/Ubuntu package |
| `packaging/windows/build-msix.ps1`, `AppxManifest.xml.in`, `make_assets.py` | Windows MSIX |
| `packaging/macos/build-pkg.sh`, `Info.plist.in`, `entitlements.plist` | macOS app/pkg/dmg |
| `packaging/arch/PKGBUILD` | Arch source package |
| `packaging/icons/pcaid.svg` | application icon |
| `packaging/models/` | example catalog, policy template and IT guide |
| `.github/workflows/phase3-packages.yml` | test + native package CI |
| `docs/PHASE3_USER_GUIDE.md`, `docs/PHASE3_ADMIN_GUIDE.md` | user and IT documentation |

Scripts were syntax-checked (`sh -n`), the Python assets compile, and the Debian
path was executed end to end. PowerShell and macOS scripts were reviewed but
could not be executed on Linux.

## 9. Not tested or blocked

These items are explicitly **not** claimed as validated:

1. **Windows 10/11**: `build-msix.ps1`, MakeAppx, SignTool, MSIX install,
   full-trust aliases, Windows ACLs for reports, Windows GUI behavior.
2. **macOS 12+**: `.app` assembly, `codesign`, `pkgbuild`, `productsign`,
   `hdiutil`, notarization and stapling.
3. **Production signing**: Windows certificate, Debian repository key, Apple
   Developer ID and notarization profile. No real credentials exist here. All
   unsigned artifacts are labeled `UNSIGNED`; no certificate or key was
   fabricated.
4. **Real desktop interaction**: only the Qt offscreen platform was exercised.
   A real window manager and multi-monitor behavior are unverified.
5. **Real model distribution**: production registry digest pulls and real GGUF
   import/backup/restore.
6. **Real managed policy on a protected system path**: tests use temporary
   directories and environment overrides. Installing to `/etc/pcaid` or
   `%PROGRAMDATA%\pcaid` with real ownership was not performed.
7. **Arch**: `makepkg` was not run; the `PKGBUILD` is a community source path.
8. **Installer uninstall cycle** for each native package on a disposable VM.
9. **Python 3.13/3.14/3.15**.
10. **Accessibility and high-DPI** checks on real displays.

## 10. Exact commands to close the remaining gaps

### Windows

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install ".[gui,crypto]" pyinstaller
.\.venv\Scripts\python packaging\build.py --clean
# Certificate already installed in CurrentUser\My; publisher must match subject.
$env:PCAID_WINDOWS_CERT_THUMBPRINT = "<thumbprint>"
.\packaging\windows\build-msix.ps1 -Version 0.6.0 -Publisher "CN=Your Organisation"
signtool verify /pa /all .\dist\packages\pcaid_0.6.0_x64.msix
```

Install on a test VM, run `pcaid-gui`, run a bounded diagnosis, save a report,
export a bundle, then uninstall and confirm `%USERPROFILE%\.pcaid` and the
Ollama cache remain.

### macOS

```sh
python3 -m venv .venv
.venv/bin/pip install ".[gui,crypto]" pyinstaller
.venv/bin/python packaging/build.py --clean
PCAID_MACOS_SIGNING_IDENTITY="Developer ID Application: ..." \
PCAID_MACOS_INSTALLER_IDENTITY="Developer ID Installer: ..." \
PCAID_NOTARY_PROFILE="pcaid-notary" \
bash packaging/macos/build-pkg.sh
codesign --verify --deep --strict build/macos/pcaid.app
spctl --assess --type install dist/packages/pcaid_0.6.0_macOS.pkg
xcrun stapler validate dist/packages/pcaid_0.6.0_macOS.pkg
```

### Managed model end to end

On an isolated test endpoint with a disposable Ollama store:

```sh
sudo install -d -o root -g root -m 0755 /etc/pcaid
sudo install -o root -g root -m 0644 policy.json /etc/pcaid/model-policy.json
sudo install -o root -g root -m 0644 signed-catalog.json /etc/pcaid/model-catalog.json
pcaid-model-admin status --json
pcaid-model-admin install --model <approved-id>
pcaid "the computer is slow"   # must use only the approved installed model
```

Then repeat with a bad signature, revoked key, expired catalog and a lower
catalog version; each must fail closed without deleting a working model.

## 11. Security guarantees preserved

- Local inference only; Ollama must be a loopback address.
- No telemetry, cloud inference, web dashboard or LAN-exposed Ollama.
- No unrestricted shell; only fixed tools with validated arguments.
- Every change needs explicit approval; the GUI approval default is Reject.
- No automatic OS privilege elevation.
- No automatic deletion of cached models, reports or conversations.
- Reports are not saved automatically; opening history runs no diagnostics.
- Model policy and technician policy are separate protected files; both fail
  closed when present and invalid.
- Model artifacts are verified by digest/SHA-256 before activation; a failed
  update restores the previous tag.
- Installers install pcaid only: no Ollama install, no model download, no
  user-data deletion on uninstall.
- Signing uses real credentials only; unsigned artifacts are clearly labeled.

## 12. Conclusion

Phase 3 is **implemented and validated on Linux** at the level described above.
The automated suite, frozen bundles, Debian package assembly, offscreen desktop
smoke test, and signed-catalog lifecycle all pass. Windows, macOS, production
signing/notarization, real desktop interaction, real managed-model downloads and
the Arch package remain **NOT TESTED/BLOCKED** and must be completed on their
native platforms before any release claim.
