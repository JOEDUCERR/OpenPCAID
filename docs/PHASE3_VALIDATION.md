# pcaid Phase 3 validation

Phase 3 adds a guided desktop interface, searchable report history, signed
installation packages, and IT-managed local model distribution. It does **not**
add telemetry, cloud inference, a web dashboard, LAN-exposed Ollama, an
unrestricted shell, weaker approvals, automatic elevation, automatic model
deletion or silent conversation retention.

This document records what was actually run in the build environment. Anything
that could not be run is listed as **NOT TESTED** or **BLOCKED** with the exact
command needed on the target platform.

- Date: 2026-12-08
- Branch: `dev`
- Last Phase 2 commit: `a0050b2 Phase 2 implemented`
- Phase 3 starting commit: `a49a331 Started phase 3 + Halfway there + Techlead AI Server`
- App version: `0.6.0`
- Host: Arch Linux x86_64, kernel 7.3.7-arch1-1, Python 3.14.10
- Optional packages: PySide6 6.12.1, cryptography 51.0.1, PyInstaller 6.22.3

> **Post-Phase-3 update (2026-12-16).** Context-exhaustion, desktop-polish,
> GPU vision/OOM and Linux Qt-startup fixes added 15 tests, bringing the
> current suite to **428 tests**: full extras pass with 1 skipped; without
> PySide6 (cryptography present) 428 pass with 21 skipped (14 desktop + 7
> thinking GUI tests). See section 2.1. The Phase 3 tables and logs below remain
> the historical 2026-12-08 record.

## 1. Summary

| Area | Result |
| --- | --- |
| Full automated suite (optional extras installed) | **PASS** — 405 tests, 1 skipped |
| Core-only suite (no PySide6/cryptography) | **PASS** — 405 tests, 25 skipped (optional extras) |
| Python compile check | **PASS** |
| Shell script syntax checks | **PASS** |
| Frozen CLI / GUI / model-admin build (PyInstaller) | **PASS** (Linux) |
| Debian `.deb` build and content inspection | **PASS**, artifact labeled `UNSIGNED`; not system-installed |
| Arch source package build (`makepkg`) | **PASS**; not system-installed |
| Desktop construction and navigation (Qt offscreen) | **PASS** |
| Desktop under a real X server | **NOT TESTED** (no `xvfb`/X session used) |
| Signed catalog keygen/build/sign/verify round trip | **PASS** |
| Tampered catalog rejection | **PASS** — fails closed |
| Administrator history-policy validation and fail-closed behavior | **PASS** (unit tests) |
| Windows MSIX build/sign/install | **NOT TESTED** |
| macOS `.app`/`.pkg`/`.dmg`, signing, notarization | **NOT TESTED** |
| Real registry pull with a production digest | **NOT TESTED** |
| Real GGUF import through `ollama create` | **NOT TESTED** |
| Real Windows/macOS desktop use | **NOT TESTED** |
| Real protected `/etc` or `%PROGRAMDATA%` policy with OS ownership | **NOT TESTED** |
| Installer install/upgrade/uninstall cycle on a disposable VM | **NOT TESTED** |

The Phase 1 and Phase 2 behavior is preserved: the suite grew from 343 to 405
tests with no Phase 1/2 test removed or weakened. The 25 core-only skips are the
9 desktop tests (PySide6 absent) and 16 signed-catalog tests (cryptography
absent); they are optional extras, not silent passes.

## 2. Automated tests

```sh
# Core only, using the system interpreter without optional extras:
python3 -m unittest discover -s tests

# With the optional GUI, crypto and packaging extras:
python3 -m venv .venv
.venv/bin/pip install ".[gui,crypto]" pyinstaller
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
```

Actual results in this workspace:

```text
# With extras:
Ran 405 tests in 2.156s
OK (skipped=1)

# Core only:
Ran 405 tests in 2.061s
OK (skipped=25)
```

The single skip in the full run is `NoQtTests.test_gui_entry_point_explains_the_optional_dependency`,
which only applies when PySide6 is **not** installed.

### 2.1 Post-Phase-3 context, desktop, OOM and startup fixes (2026-12-16)

Host for this update: Linux workspace (Ubuntu 24.04.4), Python 3.12.3,
PySide6 6.12.1, cryptography 51.0.1.

```text
# With extras:
Ran 428 tests in 7.733s
OK (skipped=1)

# System interpreter without PySide6 (cryptography present):
Ran 428 tests in 4.256s
OK (skipped=21)
```

New tests cover:

- structured older tool-result compaction to summary/status/warnings and
  truncation of plain verbose output (`tests/test_session.py`),
- shortening of long older answers before any turn is dropped,
- bounded dropped-turn summary in the system prompt plus stable history budget,
- compaction of earlier verbose checks inside the current question while the
  freshest tool result stays complete,
- shared theme stylesheet coverage for system/light/dark palettes
  (`tests/test_phase3_gui.py`),
- the real 11 GB GPU profile no longer auto-selecting the 9B vision model,
- GPU vision-projector overhead being excluded from CPU-only estimates,
- custom vision tags receiving GPU vision overhead from `/api/show`,
- OOM classification and recovery hints distinct from GPU/driver faults
  (`tests/test_ollama_client.py`, `tests/test_chat.py`),
- failed-load and mid-turn OOM logging, failed-turn rollback and continued chat
  (`tests/test_chat.py`),
- desktop error advice including OOM guidance and a session staying usable
  after a mid-answer OOM (`tests/test_phase3_gui.py`),
- Linux startup preflight: missing display advice, missing X11 library package
  commands (simulating the host's missing `libxcb-cursor.so.0`) and the
  offscreen/Wayland exemptions (`tests/test_phase3_gui.py`).

The 21 skips without PySide6 are 14 desktop tests and 7 thinking-regression GUI
tests (`tests/test_gui_thinking.py`). Signed-catalog tests would also skip if
cryptography were absent; it was installed in this workspace. No real
interactive desktop or real-Ollama post-fix run was performed for this update.
The real Ubuntu 24.04 host also lacks `libxcb-cursor0`: running
`python3 -m pcaid.gui` with `DISPLAY=:0` and `QT_QPA_PLATFORM=xcb` printed the
`libxcb-cursor.so.0` package guidance and exited 1 instead of Qt aborting; no
system package was installed in this session.
The 2026-12-16 real OOM investigation is recorded in `PROJECT.md` section 9:
Ollama 0.32.14 reserved a 4,657.81 MiB CUDA compute buffer for the Qwen3.5 9B
vision projector on an 11 GB card; the selector now adds a conservative 2.5 GB
GPU-only allowance for vision models, and CLI/GUI OOM paths give recovery
advice, log `chat_error` and keep earlier turns.

Phase 3 test files:

| File | Tests | Covers |
| --- | --- | --- |
| `tests/test_phase3_history.py` | 10 | index build/rebuild, corrupt and future-schema reports preserved, search/filters, retention confirmation, clear confirmation, path containment, owner-only storage, export preview reusing Phase 2 |
| `tests/test_phase3_models.py` | 16 | owner-only key generation, signed catalog verify, tampering/unknown key, revoked/expired key and rollback, expired catalog, invalid policy fail-closed, exact digest/SHA-256 and safe tag/ID validation, licence/attribution, admin round trip, artifact verification, status/update states, digest mismatch without deletion, unapproved model refusal, platform/resource preflight, artifact hash/size |
| `tests/test_phase3_services.py` | 12 | shared engine against fake Ollama, report platform identity exclusion, approved/unapproved model selection, no-fitting-model error, managed-policy fail-closed, settings defaults/normalization/owner-only |
| `tests/test_phase3_gui.py` | 18 | window construction and navigation, all-theme stylesheet coverage, employee/technician report rendering, history page refresh/open, date filters, administrator-retention display, install blocking, GGUF byte progress, cooperative cancellation, safe default ask/approval dialogs, `--help`/`--version` without a window, missing-PySide6 fallback, OOM advice and session recovery, Linux display/X11 library startup preflight |
| `tests/test_phase3_hardening.py` | 12 | path-safe report IDs, atomic owner-only storage, tampered-index containment, absolute/Windows-separator rejection, administrator history policy valid/invalid/disabled/symlink/fail-closed |

The shared service test proves that the GUI and CLI use one diagnostic engine:
`TroubleshootingEngine` ran a real turn against the fake Ollama server, produced
a streamed answer and built a report that passed the existing validator.

## 3. Frozen applications

Bundler: **PyInstaller 6.22.3**.

```sh
.venv/bin/python packaging/build.py --clean
```

Generated (Linux x86_64):

| Path | Runtime tree size | Smoke result |
| --- | --- | --- |
| `dist/pcaid/pcaid` | 38 MB | `--help` exits 0; `--gui` prints the optional-PySide6 hint and exits 1 |
| `dist/pcaid-gui/pcaid-gui` | 232 MB | `--help`/`--version` exit 0; starts under `QT_QPA_PLATFORM=offscreen` and stays running |
| `dist/pcaid-model-admin/pcaid-model-admin` | 38 MB | `--help` exits 0 |

The CLI and admin bundles deliberately exclude `PySide6` and `shiboken6`, so
they do not carry a second copy of Qt. The CLI still imports the optional GUI
module and fails gracefully with the install hint when `--gui` is used. The GUI
bundle includes Qt.

The frozen GUI was started for 6 seconds with the offscreen platform; it
remained running until the timeout. `timeout` returning 124 is the expected
"still running" result. This proves the bundle starts and loads Qt; it is not a
substitute for interactive use on a real desktop.

`packaging/build.py` writes `dist/pcaid-0.6.0-UNSIGNED.txt`. The frozen bundles
are development artifacts, not signed installers.

## 4. Debian package (Linux)

The host is Arch Linux and does not ship `dpkg-deb`. To exercise the real
Debian toolchain, `dpkg-deb` 1.23.11 was downloaded as the Arch `dpkg` package
(HTTP 200 from `geo.mirror.pkgbuild.com`), extracted under
`/tmp/opencode/dpkg-root`, and put on `PATH`. This is the real Debian
`dpkg-deb`, not a shim or an emulation.

```sh
export PATH="/tmp/opencode/dpkg-root/usr/bin:$PATH"
bash packaging/linux/build-deb.sh
```

Result:

```text
Created: dist/packages/pcaid_0.6.0_amd64_UNSIGNED.deb
Signed:  no
```

- Size: 89 MB (`92,517,448` bytes); `Installed-Size: 313192` KiB.
- SHA-256: `fa474fdc2fe66d64ef2ecf66ce504673572a38b16c9b415c1e3dd35b9399f485`.
- `dpkg-deb -I` reports `Package: pcaid`, `Version: 0.6.0`,
  `Architecture: amd64`, and `Recommends: ollama` (**not** `Depends`).
- `dpkg-deb -c` shows the frozen CLI, GUI and model-admin trees under
  `/opt/pcaid/`, wrappers in `/usr/bin/`, the desktop entry and the icon.
- No model weights, no `.gguf`, no `safetensors` and no Ollama binary are inside
  the package.
- `postinst` only prints a note when Ollama is missing; it does not install
  Ollama, download a model, start a service or elevate.
- `postrm` does nothing; it does **not** delete `~/.pcaid` or the Ollama cache.
- Because no real signing key was configured, the filename ends in
  `_UNSIGNED.deb` and a marker file explains it. Nothing was faked.
- The three frozen entry points were extracted from the `.deb` into a temporary
  root and their `--help`/`--version` paths exited 0.

`packaging/release_manifest.py` was run against the output folder:

```json
{
  "application_version": "0.6.0",
  "build_identifier": "a49a33100533",
  "artifacts": [{
    "file": "pcaid_0.6.0_amd64_UNSIGNED.deb",
    "package_type": "debian-unsigned",
    "signing_status": "UNSIGNED",
    "size_bytes": 92517448
  }]
}
```

`--require-signed` exited 2 as designed. The manifest records SHA-256 as a
checksum, not a signature.

Signing was **NOT TESTED**; it requires `dpkg-sig` and an organisation GPG key:

```sh
PCAID_DEBSIGN_KEY=<gpg-key-id> bash packaging/linux/build-deb.sh
```

**BLOCKED / NOT TESTED:** installing and removing the `.deb` system-wide was
not performed on this workstation (no root, and the host is Arch). The archive
structure, maintainer scripts and extracted binaries were inspected instead. A
real install/upgrade/remove cycle on a disposable Debian/Ubuntu VM is still
required before release.

The optional APT repository builder was syntax-checked
(`bash -n packaging/linux/build-apt-repo.sh`) but not run with a real
`dpkg-scanpackages` or a signing key here.

## 5. Arch source package

```sh
cd packaging/arch
makepkg --nodeps --cleanbuild --force --noconfirm
```

Result: **PASS**, `pcaid-0.6.0-1-x86_64.pkg.tar.zst` (179 KB). The package was
extracted to a temporary root; `python3 -m pcaid --help` and
`python3 -m pcaid.model_admin --help` with `PYTHONPATH` set to the extracted
`/usr/lib/pcaid` both exited 0. The package excludes `__pycache__`/`*.pyc`.
It was not installed system-wide. Arch remains a community source path, not part
of the Phase 3 release workflow.

## 6. Desktop interface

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
QT_AVAILABLE True pages 6 history 0
GUI smoke OK
```

Validated behavior in the offscreen tests:

- The six main pages exist and can be navigated.
- A history page reads a temporary report folder, enables Open on selection, and
  opens a report without running a diagnosis.
- Date From/To filters narrow the list.
- Employee and technician report views render; the findings table is populated.
- The Models page disables installation when policy requires preinstallation.
- GGUF download byte progress updates the progress bar and detail text.
- The administrator retention state is displayed; an invalid policy disables
  the policy-retention button.
- DiagnosisWorker cancellation sets the cooperative stop flag and refuses new
  work after stop.
- The ask dialog returns no answer unless the user chooses or types one.
- The approval dialog is not approved by default and stays unapproved when
  closed.
- `pcaid-gui --help` and `--version` print text and exit 0 without opening a
  window, so they work in headless environments.

**NOT TESTED:** a real interactive X11/Wayland session, accessibility,
multi-monitor behavior and high-DPI scaling were not exercised. Only the Qt
offscreen platform was used. The frozen GUI was confirmed to start and remain
running under that platform.

## 7. Signed model catalog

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

Result (2026-12-08):

```text
Catalog signature VERIFIED.
  catalog version: 2026.12.01
  key id:          val-2026
  signed at:       2026-12-08T14:58:08Z
  models:          2
```

The private key is created with `0600` (asserted by tests) and was not written
to the repository. The test key is disposable and is not a trust anchor.

Tampering after signing was rejected in the unit tests:

```text
VERIFICATION FAILED: the model catalog signature is invalid
```

Unit tests additionally cover unknown keys, revoked keys, keys outside their
validity window, expired catalogs, catalog rollback via
`minimum_catalog_version`, invalid policies, placeholder licences,
`redistribution_allowed: false`, malformed digest/SHA-256 values, unsafe
Ollama tags/IDs, and artifact hash/size verification.

The example metadata in `packaging/models/example-catalog-metadata.json` now
uses all-zero digest values. They have the correct shape so the documented
build/sign/verify walkthrough runs, but they can never match a real download.
The example policy in `packaging/models/example-model-policy.json` still
contains a placeholder key and therefore fails verification; it is a template,
not trusted data.

### Policy fail-closed

`load_policy` returns an inactive state when no policy exists, preserving
standalone pcaid behavior. If a policy file exists but is invalid, untrusted or
unsafe (symlink, group/other writable, wrong owner where checkable), the state
carries an error and the CLI, shared engine and GUI refuse to select or install
a model. Tests cover this path.

### Managed model installation

The distribution tests use a fake Ollama server and fake artifacts. They verify:

- approved installed models are selected and unapproved tags are refused;
- a digest mismatch is shown as an update, not silently accepted;
- a failed update does not delete the old model;
- `require_preinstallation` and `allow_endpoint_installation: false` block
  endpoint installation;
- platform and RAM/VRAM/disk preflight rejects an unsuitable model with a
  reason;
- artifact size and SHA-256 are checked before activation;
- `verify-artifact` accepts a matching GGUF and rejects a wrong file or unknown
  model ID.

**NOT TESTED:** a real registry pull whose digest is a production `sha256:`
manifest, and a real GGUF `ollama create` with backup/restore against a live
Ollama install. Both require a real approved model artifact and network access,
which were not available here.

## 8. Reports, history and administrator retention

The history tests use temporary report folders and assert:

- the index is written beside reports and rebuilt when missing or corrupt;
- a tampered index entry with `../`, an absolute path, a Windows separator or a
  non-report name is discarded and cannot read/delete a file outside the report
  folder;
- report IDs must be path-safe; `save_report` refuses a traversal ID and never
  writes outside the supplied folder;
- corrupt reports and newer-schema reports are preserved unchanged with a
  compatibility warning;
- search and filters read metadata only and do not run diagnostics; date bounds
  are inclusive of the end day;
- delete refuses paths outside the report folder;
- clear and retention require explicit confirmation;
- the directory is `0700` and files are `0600` on POSIX;
- atomic writes use a temporary file in the destination directory and an
  owner-only final file;
- export preview uses the existing Phase 2 support-bundle engine.

The optional administrator history policy is tested with temporary files:

- a valid template is accepted and reports its retention period;
- invalid JSON, wrong types and negative values fail closed;
- a symlink policy is rejected;
- a disabled policy is valid but inactive;
- `auto_apply` defaults to false and is only true when explicitly set.

The report JSON remains the source of truth. `index.json` is a rebuildable
metadata cache, not a database. No conversation transcript is stored
automatically.

## 9. Packaging assets delivered

| Path | Purpose |
| --- | --- |
| `packaging/build.py`, `packaging/pcaid.spec` | PyInstaller build for three entry points |
| `packaging/entry_cli.py`, `entry_gui.py`, `entry_admin.py` | frozen entry points |
| `packaging/linux/build-deb.sh`, `pcaid.desktop` | Debian/Ubuntu package |
| `packaging/linux/build-apt-repo.sh` | optional signed/labeled-UNSIGNED APT repository |
| `packaging/windows/build-msix.ps1`, `AppxManifest.xml.in`, `make_assets.py`, `create-desktop-shortcut.ps1` | Windows MSIX |
| `packaging/macos/build-pkg.sh`, `Info.plist.in`, `entitlements.plist` | macOS app/pkg/dmg |
| `packaging/arch/PKGBUILD` | Arch source package |
| `packaging/release_manifest.py` | SHA-256/size/signing-status release manifest |
| `packaging/icons/pcaid.svg` | application icon |
| `packaging/models/` | example catalog, policy template and IT guide |
| `.github/workflows/phase3-packages.yml` | test + native package CI |
| `docs/PHASE3_USER_GUIDE.md`, `docs/PHASE3_ADMIN_GUIDE.md` | user and IT documentation |

Python assets compile (`python -m compileall -q pcaid packaging tests`), the
shell scripts pass `sh -n`/`bash -n`, the Debian path was executed, and the Arch
path was executed. PowerShell and macOS scripts were reviewed but could not be
executed on Linux.

## 10. Not tested or blocked

These items are explicitly **not** claimed as validated:

1. **Windows 10/11**: `build-msix.ps1`, MakeAppx, SignTool, MSIX install,
   full-trust aliases, desktop-shortcut script, Windows ACLs for reports,
   Windows GUI behavior.
2. **macOS 12+**: `.app` assembly, `codesign`, `pkgbuild`, `productsign`,
   `hdiutil`, notarization and stapling.
3. **Production signing**: Windows certificate, Debian repository key, Apple
   Developer ID and notarization profile. No real credentials exist here. All
   unsigned artifacts are labeled `UNSIGNED`; no certificate or key was
   fabricated.
4. **Real desktop interaction**: only the Qt offscreen platform was exercised.
   A real window manager, accessibility and multi-monitor behavior are
   unverified.
5. **Real model distribution**: production registry digest pulls and real GGUF
   import/backup/restore.
6. **Real protected policies on a system path**: tests use temporary directories
   and environment overrides. Installing to `/etc/pcaid` or
   `%PROGRAMDATA%\pcaid` with real ownership was not performed.
7. **System install/uninstall cycle** for the `.deb`, `.msix`, `.pkg` or Arch
   package on a disposable VM.
8. **Python 3.13 and 3.15** (this workspace ran 3.14.10; Phase 2 ran 3.12.3).
9. **Accessibility and high-DPI** checks on real displays.
10. **Real APT repository consumption** with `apt update` from a signed
    `Release.gpg`/`InRelease` metadata set.

## 11. Exact commands to close the remaining gaps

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

### Debian/Ubuntu install/remove cycle

```sh
sudo apt install ./pcaid_0.6.0_amd64_UNSIGNED.deb
pcaid --help
pcaid-gui --version
sudo apt remove pcaid
test -d ~/.pcaid/reports
```

Also verify a real signed repository:

```sh
PCAID_APT_GPG_KEY=<key-id> bash packaging/linux/build-apt-repo.sh dist/packages
gpg --verify dist/apt-repo/dists/stable/Release.gpg dist/apt-repo/dists/stable/Release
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

### Administrator history policy

```sh
sudo install -d -o root -g root -m 0755 /etc/pcaid
sudo install -o root -g root -m 0644 history-policy.json /etc/pcaid/history-policy.json
```

Create old disposable reports in a test profile, start the GUI, and verify:

- the policy period and `auto_apply` state appear in Settings;
- with `auto_apply: false`, nothing is deleted until the button is used and
  confirmed;
- with `auto_apply: true`, expired reports are removed once and the count is
  shown;
- an invalid or symlinked policy deletes nothing and shows **FAILED VALIDATION**.

## 12. Security guarantees preserved

- Local inference only; Ollama must be a loopback address.
- No telemetry, cloud inference, web dashboard or LAN-exposed Ollama.
- No unrestricted shell; only fixed tools with validated arguments.
- Every change needs explicit approval; the GUI approval default is Reject.
- No automatic OS privilege elevation.
- No automatic deletion of cached models, reports or conversations. Report
  deletion requires confirmation or an explicit administrator policy.
- Reports are not saved automatically; opening history runs no diagnostics.
- Model policy, technician policy and history policy are separate protected
  files; each fails closed when present and invalid.
- The history index is untrusted input; records cannot escape the report
  folder, and report IDs used for file names are path-safe.
- Model artifacts are verified by exact digest/SHA-256 before activation; a
  failed update restores the previous tag.
- Installers install pcaid only: no Ollama install, no model download, no
  user-data deletion on uninstall.
- Signing uses real credentials only; unsigned artifacts are clearly labeled
  `UNSIGNED`, and release manifests distinguish checksums from signatures.

## 13. Conclusion

Phase 3 is **implemented and validated on Linux** at the level described above.
The automated suite, frozen bundles, Debian package assembly and inspection,
Arch package build, offscreen desktop smoke test, signed-catalog lifecycle and
administrator retention-policy tests all pass. Windows, macOS, production
signing/notarization, real desktop interaction, real managed-model downloads,
system install/uninstall cycles and real protected policies remain
**NOT TESTED/BLOCKED** and must be completed on their native platforms before
any release claim. The per-criterion outcome table is in
[PHASE3_ACCEPTANCE_REPORT.md](PHASE3_ACCEPTANCE_REPORT.md).
