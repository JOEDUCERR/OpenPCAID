# pcaid Phase 3 acceptance report

Date: 2026-12-08
Branch: `dev`
Version: `0.6.0`
Host: Arch Linux x86_64, Python 3.14.10
Status labels: **PASS**, **FAIL**, **NOT TESTED**, **BLOCKED**.

This report maps the Phase 3 requirements to what was actually executed. It
does not promote an untested platform, signature or live download to PASS.
Detailed evidence and commands are in
[PHASE3_VALIDATION.md](PHASE3_VALIDATION.md).

## A. Scope, integration and preserved guarantees

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| A1 | The four features are one application that reuses the existing engine, not a duplicate implementation | **PASS** | `pcaid/services.py` is shared by CLI and GUI; `tests/test_phase3_services.py` runs a real engine turn against the fake Ollama server and validates the report |
| A2 | Phase 1/2 architecture and CLI are preserved | **PASS** | 405-test suite includes all earlier tests; no Phase 1/2 test removed or weakened |
| A3 | Security guarantees are preserved: fixed read-only tools, explicit approvals, no unrestricted shell, no automatic elevation | **PASS** | Existing tests plus GUI safe-default tests; approval defaults to reject |
| A4 | Inference stays local and Ollama stays loopback-only | **PASS** | Client privacy guards and existing tests unchanged |
| A5 | Technician-policy paths still work and fail closed | **PASS** | Existing policy tests unchanged; Phase 3 model/history policies use the same protected-file pattern |
| A6 | No telemetry, cloud inference, web dashboard or LAN-exposed Ollama | **PASS** | No such code added; README/explanation state the guarantee |
| A7 | No certificate, key or signing result is fabricated | **PASS** | Unsigned artifacts are named `UNSIGNED`; no certificate or key was created; manifests separate checksums from signatures |
| A8 | No automatic deletion of reports or models | **PASS** | Deletion requires confirmation or an explicit administrator policy; failed model updates restore the previous tag |
| A9 | No push/merge to `main`, no destructive git commands | **PASS** | No commit, push or history rewrite was made in this session |

## B. Guided desktop GUI

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| B1 | GUI is optional; the terminal application works without it | **PASS** | PySide6 is the `gui` extra; core-only suite passes; `pcaid --gui` prints an install hint when Qt is absent |
| B2 | Guided workflow covers problem entry, categories, progress, questions, approval and result | **PASS** | Six pages construct and navigate in `tests/test_phase3_gui.py`; shared engine produces the report |
| B3 | Progress is event-driven, not a fake timer | **PASS** | Worker signals update the UI; GGUF byte progress is tested |
| B4 | Cancellation is safe and cooperative | **PASS** | `DiagnosisWorker` sets a stop flag and refuses new work after stop |
| B5 | Ask/approval dialogs never invent answers or approvals | **PASS** | Closing the ask dialog returns no answer; approval defaults to reject |
| B6 | Responsive, cross-platform Qt code | **NOT TESTED** | Only Linux with `QT_QPA_PLATFORM=offscreen` was exercised; Windows/macOS and a real window manager were unavailable |
| B7 | Real interactive desktop use, accessibility, multi-monitor, high-DPI | **NOT TESTED** | No X11/Wayland session; no `xvfb-run`; host lacks Qt `xcb` libraries |

## C. Troubleshooting history

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| C1 | Reuses `~/.pcaid/reports` | **PASS** | `pcaid/history.py` reads that folder; tests use temporary equivalents |
| C2 | Reuses report schema `1.0` | **PASS** | History loads and validates existing reports; no schema fork |
| C3 | Search and filters work without running diagnostics | **PASS** | Tests assert metadata-only search plus category/result/mode/OS and date bounds |
| C4 | Opening a saved report is read-only | **PASS** | GUI test opens a report without invoking diagnostics |
| C5 | Export, delete and clear reuse Phase 2 safety | **PASS** | Export preview/consent/redaction tests; delete confirmation; clear requires `DELETE` |
| C6 | Corrupt and newer-schema reports are preserved | **PASS** | Preserved unchanged with compatibility warning |
| C7 | No silent conversation retention | **PASS** | No transcript is written automatically; opening history saves nothing |
| C8 | Report IDs and index entries cannot escape the report folder | **PASS** | Path-safe IDs, containment checks and tampered-index tests |
| C9 | Retention is opt-in and confirmed | **PASS** | `0` keeps indefinitely; positive values need confirmation |
| C10 | Optional protected administrator retention policy fails closed | **PASS** (unit) | Valid/invalid/disabled/symlink cases tested; real `/etc` ownership **NOT TESTED** |

## D. Signed installation packages

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| D1 | PyInstaller bundles for CLI, GUI and model admin | **PASS** | Three Linux bundles built and smoke-tested |
| D2 | Debian `.deb` is produced and structurally correct | **PASS** | 89 MB artifact built with real `dpkg-deb`; metadata, scripts and extracted binaries inspected |
| D3 | Debian install/upgrade/uninstall cycle | **NOT TESTED** | Host is Arch with no root; package was not system-installed |
| D4 | Windows MSIX build, signing and install | **BLOCKED** | No Windows host, MakeAppx or SignTool in this workspace; PowerShell script reviewed only |
| D5 | macOS `.app`/`.pkg`/`.dmg` build, signing and notarization | **BLOCKED** | No macOS host, `codesign`, `pkgbuild` or `notarytool` in this workspace |
| D6 | Production signing with real credentials | **BLOCKED** | No certificates or keys exist here; unsigned artifacts are clearly labeled |
| D7 | Unsigned artifacts are never presented as signed | **PASS** | `_UNSIGNED` filenames, marker files, manifest `signing_status`, `--require-signed` exits non-zero |
| D8 | Installers do not install Ollama, download models, start services or delete user data | **PASS** | Scripts and package contents inspected; `Recommends: ollama`, no model/Ollama binary, no deletion in `postrm` |
| D9 | Arch source package (additional, community path) | **PASS** (build) | Built with `makepkg`, extracted sources ran; not installed system-wide |
| D10 | Release integrity manifest | **PASS** | SHA-256, size, type and signing marker recorded; checksum is not called a signature |
| D11 | Optional APT repository signing | **NOT TESTED** | Script syntax-checked; no real `dpkg-scanpackages` or GPG signing run |

## E. IT-managed model distribution

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| E1 | Versioned catalog signed with Ed25519 | **PASS** | Disposable key completed keygen → build → sign → verify |
| E2 | Tampering is rejected | **PASS** | Post-signing edit produces a signature failure |
| E3 | Protected model policy is enforced and fails closed | **PASS** (unit) | Invalid, untrusted and unsafe policies block selection/install; real system path **NOT TESTED** |
| E4 | Only approved tags and exact digests are accepted | **PASS** | Strict `sha256:<64 hex>`, 64-hex GGUF SHA-256 and safe tag/ID validation |
| E5 | Key rotation, revocation, expiry and rollback protection | **PASS** (unit) | Unknown/revoked/out-of-window keys, expired catalogs and `minimum_catalog_version` tested |
| E6 | Resource/platform preflight | **PASS** (unit) | RAM/VRAM/disk and platform checks reject unsuitable models with a reason |
| E7 | Registry pull through supported Ollama API | **NOT TESTED** | Fake Ollama server only; no production digest/network run |
| E8 | GGUF import through `ollama create` | **NOT TESTED** | Fake artifacts only; no live Ollama model installed |
| E9 | Backup/restore and no automatic model deletion | **PASS** (unit) | Failed update restores the backup tag; no code deletes an old model |
| E10 | Local artifact verification before publishing | **PASS** | `verify-artifact` checks SHA-256 and size; `prepare-offline --policy` verifies the catalog |
| E11 | Managed mode is enforced by GUI and CLI | **PASS** (unit) | Unapproved model selection/installation refused; GUI blocks install when policy forbids it |

## F. Documentation

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| F1 | `docs/PHASE3_USER_GUIDE.md` | **PASS** | Covers GUI, history, date filters, models, retention and privacy |
| F2 | `docs/PHASE3_ADMIN_GUIDE.md` | **PASS** | Deployment, policies, signing, APT repo, catalog workflow, history policy, limitations |
| F3 | `docs/PHASE3_VALIDATION.md` | **PASS** | Records actual host, commands, results and remaining gaps |
| F4 | `README.md` updated | **PASS** | Phase 3 status, features, test count, packaging and validation links |
| F5 | `explanation.md` updated | **PASS** | Design narrative, history policy, packaging, model trust and limitations |
| F6 | `PROJECT.md` updated | **PASS** | Roadmap and validation log reflect the current work |

## G. Automated and static checks

| # | Check | Status | Result |
| --- | --- | --- | --- |
| G1 | Full suite with optional extras | **PASS** | 405 tests, 1 skipped (`OK`) |
| G2 | Core-only suite without PySide6/cryptography | **PASS** | 405 tests, 25 skipped (`OK`) |
| G3 | Python compile check | **PASS** | `compileall` succeeds for `pcaid`, `packaging`, `tests` |
| G4 | Shell syntax checks | **PASS** | Debian and macOS scripts pass `sh -n`; APT repo script passes `bash -n` |
| G5 | Whitespace/diff check | **PASS** | `git diff --check` clean |

## Post-Phase-3 update (2026-12-16)

| Item | Status | Evidence |
| --- | --- | --- |
| Context exhaustion fixed in CLI and GUI | **PASS (automated)** | Shared `session.py` compacts older tool summaries/answers and earlier in-turn tool results before dropping turns; bounded dropped-turn summary; 4 new tests in `tests/test_session.py` |
| Desktop visual polish with consistent themes | **PASS (offscreen)** | Shared Fusion QSS for system/light/dark palettes, card/hero/status-banner hierarchy, text+colour check statuses; theme stylesheet test in `tests/test_phase3_gui.py`; real window manager **NOT TESTED** |
| README user run commands updated | **PASS** | Terminal, desktop, source-checkout and Windows forms documented under `Run it`; Ubuntu uses `python3 -m pip`, shows the venv flow, lists Linux Qt X11 packages and warns that `python3 -m pcaid-gui` is not valid |
| GPU vision-projector preflight and OOM recovery | **PASS (automated)** | 11 GB profile now auto-selects 4B instead of 9B; custom vision tags include GPU overhead; CLI/GUI OOM messages give recovery advice, log `chat_error`, roll back the failed turn and keep earlier answers. See `PROJECT.md` section 9 for the real 2026-12-16 OOM evidence |
| Linux desktop startup preflight | **PASS (automated + host command)** | Missing display and missing Qt X11 libraries print actionable package/terminal guidance and exit 1 instead of Qt aborting; verified with 3 tests and against the host's missing `libxcb-cursor0`. A real window was **NOT TESTED** |
| Current automated suite | **PASS** | Linux Python 3.12.3: 428 tests pass, 1 skipped with extras; system interpreter without PySide6 (cryptography present) 428 pass, 21 skipped |
| Real interactive desktop / real-Ollama post-fix run | **NOT TESTED** | Fixes verified with fake Ollama, unit tests and the recorded real failure profile; no real post-fix model run or host Ollama config change |

The historical Phase 3 rows above still record the 2026-12-08 run (405 tests).

## Overall conclusion

The four Phase 3 features are implemented, integrated through the existing
engine, and validated on Linux to the extent this workspace allows. The
Linux automation, frozen bundles, Debian assembly/inspection, Arch build,
offscreen desktop smoke test, Ed25519 catalog lifecycle, administrator history
policy and release manifest all pass.

Phase 3 is **not release-ready for all platforms**. Windows MSIX, macOS
packaging/signing, production signing/notarization, real desktop interaction,
real registry/GGUF model operations, protected system-path policies and
system-wide install/uninstall cycles remain **NOT TESTED** or **BLOCKED** and
must be completed on their native platforms first.
