# pcaid

Local, private PC troubleshooting from a terminal or a desktop app.

`pcaid` profiles the PC, picks a small AI model that fits the hardware, runs the
model **on the PC itself**, lets it call a fixed set of read-only checks, and
guides the user through a fix. The model is cached on disk after the first
download and is left loaded by default, because Ollama shares its model store
and memory with other clients. Every session leaves a readable log.

An optional PySide6 desktop application provides a guided, non-technical
interface over the same engine: problem categories, live check progress,
question and approval dialogs, employee/technician reports, searchable history,
and a Models screen for IT-managed distribution. The terminal interface remains
fully functional without the GUI and without any extra Python package.

Nothing the user types is sent anywhere. Apart from the model download and the
profiler's optional reachability probe, the only outbound calls are the three
small connection/DNS tests in the `check_network` tool; no data is sent. Managed
model distribution only contacts the approved Ollama registry or an
administrator-provided HTTPS artifact.

![cli image](pcaid-cli.png)

> Status: Phase 3 complete (2026-12-08), with post-Phase-3 fixes for context
> exhaustion, desktop polish, GPU vision-projector preflight, out-of-memory
> recovery and Linux desktop startup preflight. Phase 3 validation ran on Arch
> Linux with Python 3.14.10; the suite grew from 343 to 405 tests in Phase 3
> and now has **428
> tests** (8 thinking-output, 5 context/theme, 7 vision/OOM and 3 Linux
> Qt-startup regression tests added afterwards). Latest workspace run on Linux
> with Python 3.12.3: 428 tests pass with optional extras installed (1 skipped)
> and without PySide6 (21 skipped: 14 desktop + 7 thinking GUI tests;
> cryptography was present). The selector now adds a conservative GPU
> multimodal-projector allowance for Qwen3.5 vision tiers, so the 9B model is
> not auto-selected on an ~11 GB card where Ollama aborted with `CUDA error:
> out of memory`; mid-answer OOM errors now explain recovery and keep earlier
> turns. On Linux, the desktop startup checks for a display and Qt's X11
> system libraries and prints the exact package command instead of letting Qt
> abort when one is missing. Real Linux validation covered
> the frozen CLI/GUI/model-admin bundles, a Debian `.deb` assembly and content
> inspection with `dpkg-deb`, an Arch `makepkg` build, an offscreen desktop
> smoke test, the Ed25519 catalog keygen/build/sign/verify round trip, tamper
> rejection and administrator report retention policies. Real Windows 11,
> macOS, production code signing/notarization, real desktop interaction, real
> managed-model downloads and a system-wide install/uninstall cycle are **not
> tested** and are listed with exact commands in
> [docs/PHASE3_VALIDATION.md](docs/PHASE3_VALIDATION.md). See
> [Status and limitations](#status-and-limitations).
>
> Phase 2 functionality and validation remain in
> [docs/PHASE2_VALIDATION.md](docs/PHASE2_VALIDATION.md); Phase 1 history is in
> [docs/PHASE1_VALIDATION.md](docs/PHASE1_VALIDATION.md). For a plain-language
> explanation of every feature, check, failure path and model-selection rule,
> read [explanation.md](explanation.md). User and IT guides are
> [docs/PHASE3_USER_GUIDE.md](docs/PHASE3_USER_GUIDE.md) and
> [docs/PHASE3_ADMIN_GUIDE.md](docs/PHASE3_ADMIN_GUIDE.md). The per-criterion
> outcome table is in
> [docs/PHASE3_ACCEPTANCE_REPORT.md](docs/PHASE3_ACCEPTANCE_REPORT.md).

---

## Requirements

- Python **3.12 or newer** (stable release; 3.12, 3.13 and 3.14 are the
  supported targets).
- [Ollama](https://ollama.com/download) 0.6.4 or newer installed and running on
  the same PC. pcaid warns and falls back to advice-only on older versions.
- Disk space for the model: about 1.0 GB (tiny) to 6.6 GB (large).
- Core and terminal interface: **no Python packages**; the standard library is
  enough.
- Optional desktop interface: `PySide6` (install the `gui` extra). On Linux,
  Qt's X11 plugin also needs system packages (`libxcb-cursor0`,
  `libxkbcommon-x11-0`, `libegl1`, `libgl1` on Ubuntu/Debian); `pcaid-gui`
  checks this before starting and prints the exact install command if one is
  missing.
- Optional IT model tooling: `cryptography` (install the `crypto` extra).
  Without it, signed-catalog commands explain what is missing instead of
  falling back to weak cryptography.

Supported systems: Windows 10/11, macOS, and Linux (Ubuntu tested). Only NVIDIA
GPUs and Apple Silicon count as acceleration. AMD/Intel GPUs are ignored until a
runtime that supports them is chosen.

---

## Install

### Linux / macOS

```sh
sh install/install.sh
```

This puts a `pcaid` launcher in `~/.local/bin` (no pip, no internet needed). Add
that folder to `PATH` if the installer says so. You can also run the program
directly from this folder with `python3 -m pcaid`.

### Windows

```powershell
powershell -ExecutionPolicy Bypass -File install\install.ps1
```

This creates `%LOCALAPPDATA%\pcaid\pcaid.cmd`. Add that folder to `PATH`, or run
from the project folder with `python -m pcaid`.

### Optional: normal Python install

```sh
python3 -m pip install .                    # terminal interface only
python3 -m pip install ".[gui]"             # + desktop interface
python3 -m pip install ".[gui,crypto]"      # + signed model-catalog tooling
pcaid --help
pcaid-gui --help
pcaid-model-admin --help
```

On Windows use `py -3 -m pip` instead of `python3 -m pip`. On Ubuntu, the
`python` command may not exist until a virtual environment is activated; use
`python3` (or create one with `python3 -m venv .venv && source .venv/bin/activate`).
`pyproject.toml` exposes `pcaid`, `pcaid-gui` and `pcaid-model-admin` and
includes `models.json`.

### Native installers and packaging

Phase 3 adds PyInstaller bundles and native package workflows:

| Platform | Build | Artifact |
| --- | --- | --- |
| Linux | `python packaging/build.py`, then `bash packaging/linux/build-deb.sh` | `.deb` |
| Linux repository | `bash packaging/linux/build-apt-repo.sh` | signed or labeled-UNSIGNED APT metadata |
| Windows | `python packaging\build.py`, then `packaging\windows\build-msix.ps1` | `.msix` |
| macOS | `python packaging/build.py`, then `bash packaging/macos/build-pkg.sh` | `.app`, `.pkg`, `.dmg` |
| Arch | `cd packaging/arch && makepkg -si` | source package |

The installers install pcaid only. They do **not** install Ollama, download a
model, start a service, or delete reports, settings or the Ollama cache on
uninstall. Signing uses real organisation credentials only; if none are
configured, artifacts are clearly named `UNSIGNED`. `packaging/release_manifest.py`
records SHA-256 checksums, sizes and signing markers, and
`--require-signed` fails when an artifact is unsigned or not notarized. See
[packaging/README.md](packaging/README.md) and
[docs/PHASE3_ADMIN_GUIDE.md](docs/PHASE3_ADMIN_GUIDE.md). Windows and macOS
scripts have **not** been executed in this Linux workspace; the Debian package
was assembled and inspected but not system-installed here.

### Ollama

Install it from <https://ollama.com/download>, or on Linux:

```sh
curl -fsSL https://ollama.com/install.sh | sh
```

Start it (`ollama serve`, or the desktop app) before running `pcaid`. The
program does **not** install or start Ollama for you.

---

## Run it

### Terminal interface

```sh
pcaid "my laptop has been very slow since yesterday"   # installed launcher / pip entry point
pcaid --help
```

If you have not installed pcaid, run it from the project folder instead:

```sh
python3 -m pcaid "my laptop has been very slow since yesterday"  # Linux / macOS
py -3 -m pcaid "my laptop has been very slow since yesterday"     # Windows PowerShell/cmd
```

The Windows source installer creates `%LOCALAPPDATA%\pcaid\pcaid.cmd`; if that
folder is not on `PATH`, run `python -m pcaid` from the project folder. The
Linux/macOS installer creates `~/.local/bin/pcaid`.

### Desktop application

The desktop interface needs the optional PySide6 package. On Ubuntu/Debian,
`python3` is the default interpreter and `python` may not exist. From the
project folder, a virtual environment is the cleanest setup:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[gui]"
pcaid-gui
```

Without a virtual environment, install once with `python3 -m pip install ".[gui]"`
(or `py -3 -m pip install ".[gui]"` on Windows), then start the app:

```sh
pcaid-gui                                             # installed console script
pcaid --gui                                           # same from the terminal command
python3 -m pcaid.gui                                  # from the project folder without installing the script
python3 -m pcaid --gui                                # from the project folder
```

`python3 -m pcaid-gui` does not work because the console script name contains
a hyphen; use `pcaid-gui`, `pcaid --gui` or `python3 -m pcaid.gui` instead.

On Linux, PySide6's X11 platform plugin also needs system libraries that `pip`
does not install. If one is missing, `pcaid-gui` prints the exact package
command and exits cleanly instead of letting Qt abort:

```sh
sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1            # Ubuntu/Debian
sudo dnf install xcb-util-cursor libxkbcommon-x11 mesa-libEGL mesa-libGL     # Fedora/RHEL
sudo pacman -S xcb-util-cursor libxkbcommon-x11 libglvnd                     # Arch
```

In a Wayland session, `QT_QPA_PLATFORM=wayland pcaid-gui` can avoid the X11
packages. If no graphical display is available (for example an SSH or console
session), the app explains how to run the terminal interface instead of
aborting.

On Windows from the project folder, use `py -3 -m pcaid.gui` or
`py -3 -m pcaid --gui`. If you installed with the source installer (which does
not use pip), install PySide6 into the same Python interpreter and run
`pcaid --gui`. If PySide6 is missing, pcaid prints the install hint and exits
without crashing; the terminal interface continues to work without it.

The first run:

1. prints a short profile of the PC (OS, CPU, RAM, GPU, disk, package managers),
2. estimates the memory each tier needs and explains why it chose one,
3. downloads the model if it is missing (one time; it is then cached),
4. loads it into memory,
5. asks the model to look at the problem using read-only checks,
6. asks before anything is changed (only with `--allow-changes`),
7. leaves the model on disk, and leaves it loaded unless `--unload` is given
   and no other pcaid session is using it.

pcaid never deletes an Ollama model. The model store is shared with the user,
the Ollama app and any other client.

### Examples

```sh
pcaid                                      # asks for the problem first
pcaid --light "no sound"                   # smallest model
pcaid --heavy "PC freezes"                 # largest model that fits (may be slow)
pcaid --model qwen3.5:2b "printer offline" # skip the selector
pcaid --no-tools "how do I free disk space?"   # plain advice, no PC access
pcaid --no-changes "disk is full"          # read-only checks, no change tools
pcaid --show-tool-output "why is it slow?" # print the raw check output
pcaid --allow-changes "disk is full"       # offer changes, each still needs approval
pcaid --unload "check my network"          # free the model from memory afterwards
pcaid --explain "wifi drops"               # show the full selection reasoning
pcaid --mode technician "printer offline"  # detailed read-only view (policy required for changes)
pcaid export-report --list                 # list saved diagnostic reports
pcaid export-report --out ~/pcaid-support.zip  # redacted bundle after a preview
```

Phase 2 adds `--mode technician`. A flag alone never authorizes a technician to
change the PC: pcaid requires a protected administrator policy file. Without
that policy the session still gets detailed read-only diagnostics, but all
modifying tools are disabled.

`--model TAG` accepts any tag Ollama already knows. If the tag is not one of the
four tiers in `models.json`, pcaid builds a best-effort estimate from Ollama's
own size/layer/context metadata and refuses the load when it clearly does not
fit. The real Linux smoke runs used `--model qwen3:8b` this way.

### Flags

| Flag | What it does |
|---|---|
| `--light` / `--heavy` | smallest model / largest model that fits |
| `--model TAG` | use this Ollama tag, bypassing the selector |
| `--ctx N` | context window in tokens (default 8192) |
| `--think on\|off` | let a model that supports it reason first (default off) |
| `--no-tools` | plain chat; the model cannot look at the PC |
| `--allow-changes` | offer change tools; each change still needs an explicit yes |
| `--no-changes` | read-only checks; this always wins, even with `--allow-changes` |
| `--show-tool-output` | print what each check returned |
| `--no-stats` | hide the speed/context line |
| `--unload` | free the model from memory on exit, unless another pcaid session uses it |
| `--keep-loaded` | deprecated: the model is left loaded by default |
| `--keep` | deprecated: downloaded models are always kept in Ollama's cache |
| `--no-download` | do not download; explain what is missing |
| `--max-tools N` | maximum tool calls per question (default 6) |
| `--ollama-url URL` | local Ollama address (default `http://127.0.0.1:11434`) |
| `--log-dir DIR` | where to write session logs (default `~/.pcaid/logs`) |
| `--log-retention-days N` | delete pcaid session logs older than N days (default 30) |
| `--state-dir DIR` | session-registry folder (default `~/.pcaid/state`) |
| `--no-log` | do not write a session log |
| `--plain` | no colours |
| `--explain` | show all model-selection reasons |
| `--no-network` | skip the internet probe while profiling |
| `--mode employee\|technician` | employee mode (default) or detailed technician mode |
| `--technician-policy PATH` | use a protected technician policy at a non-default path (enterprise/testing) |

`pcaid export-report [REPORT]` is a separate subcommand. It loads a saved report
(or the most recent one), shows a redaction preview, and writes a local zip only
after explicit consent. `--list`, `--out PATH`, `--mode`, `--report-dir`,
`--yes`, `--overwrite` and `--plain` are supported. Nothing is uploaded.

### Desktop application

`pcaid-gui` (or `pcaid --gui`) opens a six-page PySide6 application:

- **Home** shows mode, Ollama/model status, problem categories and a free-text
  problem box.
- **Diagnosis** runs the shared engine in a background thread. A progress table
  shows real tool start/finish events and durations; the window stays
  responsive.
- **Reports** renders the employee summary, findings, technician view, evidence
  and actions for the current session.
- **History** lists saved reports from `~/.pcaid/reports` with text search,
  category/result/mode/OS filters, optional From/To dates, read-only viewing,
  export, delete and clear.
- **Models** shows standalone or IT-managed model status and approval/licence
  information, with real byte progress for approved GGUF downloads.
- **Settings** stores non-privileged preferences such as theme, preferred mode,
  model preference and report retention, and displays an administrator
  history-policy state.

The interface uses a restrained Fusion theme with consistent spacing, clearer
typography and card/banner hierarchy across the system, light and dark
themes. Tool progress uses bold text status (`RUNNING`, `COMPLETE`, `FAILED`,
`DECLINED`) as well as colour, so state is never conveyed by colour alone.

Questions use an explicit dialog; closing it leaves the question unanswered.
Changes show an exact preview with **Reject** as the default. Closing the
window during a session asks for confirmation and performs a safe stop; pcaid
never force-kills a bounded check and never starts a new privileged operation
after a stop. If PySide6 is missing, the command prints the install hint and
exits instead of crashing. The terminal interface does not import PySide6.

### Saved history

`~/.pcaid/reports/` remains the source of truth. A small, rebuildable
`index.json` caches listing metadata (date, issue, category, outcome, mode, OS,
file name). It is not a database and is rebuilt from the report files whenever it
is missing, corrupt or out of date.

- Opening a report is read-only and runs no diagnostics.
- Search and filters read metadata only, including optional date bounds.
- The index is untrusted input: a tampered entry that points outside the
  report folder is ignored and the index is rebuilt from real files.
- Reports from a newer schema or damaged files are preserved and shown with a
  compatibility warning; they are not silently rewritten or deleted.
- Delete requires confirmation and is confined to the report folder; **Clear
  all** requires typing `DELETE`.
- Retention is opt-in and still requires confirmation. `0` keeps reports
  indefinitely.
- An optional protected `/etc/pcaid/history-policy.json` (or
  `%PROGRAMDATA%\pcaid\history-policy.json`) can set an administrator retention
  period. Invalid or unsafe policies fail closed and delete nothing; automatic
  deletion happens only when an administrator explicitly sets
  `"auto_apply": true`.
- Support-bundle export reuses the Phase 2 preview, consent, redaction,
  manifest, SHA-256 and owner-only permissions.
- No conversation transcript is saved or retained automatically.

### IT-managed models

A protected model policy
(`/etc/pcaid/model-policy.json` or `%PROGRAMDATA%\pcaid\model-policy.json`,
separate from the technician policy) can pin Ed25519 public keys and point at a
signed, versioned model catalog. pcaid verifies the signature, key validity,
revocation, catalog expiry and rollback version before using or installing a
model.

- If the policy or catalog is present but invalid, pcaid **fails closed**; it
  does not fall back to an unapproved model.
- Registry models use Ollama's documented pull API and must match the signed
  `sha256:` digest.
- GGUF models are verified by size and SHA-256, then imported with a generated
  Modelfile through `ollama create`.
- Resource/platform preflight uses the Phase 1 estimator and refuses a model
  that does not fit.
- Every catalog entry must declare a verified `license` and `attribution`;
  `redistribution_allowed: false` is refused.
- Installation can be disabled by policy (`require_preinstallation` /
  `allow_endpoint_installation: false`).
- An update first creates an `ollama cp` backup tag and restores it on failure.
  pcaid never deletes a working model automatically.

IT tools:

```sh
pcaid-model-admin keygen          --private KEY --public PUB --key-id ID
pcaid-model-admin build           --metadata FILE --catalog-version V --out CAT
pcaid-model-admin sign            --catalog CAT --key KEY --key-id ID --out SIGNED
pcaid-model-admin validate        --catalog FILE
pcaid-model-admin verify          --catalog FILE --policy POLICY
pcaid-model-admin status          --json
pcaid-model-admin install         --model ID [--allow-update]
pcaid-model-admin verify-artifact --catalog FILE --model ID --file ARTIFACT
pcaid-model-admin prepare-offline --catalog FILE --model ID --out DIR [--policy POLICY]
pcaid-model-admin policy-template --key-id ID --public-key BASE64
```

The tooling never accepts or prints a private-key password, never fabricates a
certificate and never claims a signature succeeded when it did not. See
[packaging/models/README.md](packaging/models/README.md) for the full workflow.

### Inside the chat

| Command | What it does |
|---|---|
| `/help` | list commands |
| `/info` | model, context size, tools, changes, log file |
| `/tools` | list the tools the model may use |
| `/system` | show the instructions and PC facts sent to the model |
| `/log` | show the log file path |
| `/reset` | forget the conversation, keep the PC facts and the problem |
| `/report` | show the structured diagnostic report |
| `/report technician` | show the detailed technician rendering |
| `/report save` | save the report under `~/.pcaid/reports` with owner-only permissions |
| `/export-report [PATH]` | preview redaction, then write a local support bundle after approval |
| `/mode` | show the active mode, authorization result and whether modifications are enabled |
| `/exit` | quit |

`Ctrl+C` at the prompt quits. `Ctrl+C` while the model is answering stops that
answer and drops the whole turn.

---

## What the model can do

The model **never gets a shell**. It can only call named tools with validated
arguments.

### Read-only checks (run automatically)

**Employee mode (default) gets the basic set:**

| Tool | Reports |
|---|---|
| `check_disk_space` | free/total space per disk, plus best-effort disk health |
| `check_memory_and_programs` | RAM, CPU load (Linux/macOS), top programs by memory |
| `check_startup_programs` | programs that start at login |
| `check_recent_errors(hours)` | up to 25 recent error log lines (1-72 hours) |
| `check_network` | connect by address, DNS lookup, connect by name, proxy yes/no, verdict |
| `check_uptime_and_reboot` | time since restart, restart pending |
| `check_cpu_performance` | short CPU sample, load average, top CPU programs |
| `check_battery_power` | battery presence, charge, power source and health |
| `check_printer_status` | printers, default printer, service state, queued jobs |
| `ask_user(question, options)` | a 2-4 option question the user answers in the terminal |

**Technician mode adds detailed read-only checks:**

| Tool | Reports |
|---|---|
| `check_storage_health` | filesystems, inodes, read-only mounts, SMART/Windows disk health |
| `check_network_layers` | adapters, IP configuration, gateway, DNS, external reachability, proxy/restricted-network indications |
| `check_system_services` | failed systemd units, selected services, stopped automatic services |
| `check_thermal_status` | temperatures, fans and throttling where the OS exposes them |

Every tool has central registry metadata: name, description, category,
supported systems, permission class, argument schema, timeout, output limit,
privacy classification, availability and failure behaviour. Missing
measurements are reported as unavailable, never as zero.

### Changes (each one needs a yes)

| Tool | What it changes | Undo |
|---|---|---|
| `flush_dns_cache` | clears the DNS cache | cache refills automatically |
| `clear_temp_files(days, max_mb)` | deletes old user temp files | cannot be restored |
| `restart_print_spooler` | restarts the printing service | restarts with defaults |

Before a change runs, the user sees the exact action, the scope, what it
affects, and how to undo it. The default is **read-only**: change tools are only
offered with `--allow-changes`, and `--no-changes` always wins. Destructive
actions (formatting disks, deleting system files, editing the registry) are not
implemented at all and are marked `blocked` in the permission layer.

### Post-fix verification

A successful change is not the same as a fixed problem. Each change tool has an
application-controlled verification mapping, so the model cannot choose what
counts as success:

| Change | Independent read-only probe |
|---|---|
| `flush_dns_cache` | resolve a fixed application-chosen name before and after |
| `clear_temp_files` | free space on the temp filesystem before and after |
| `restart_print_spooler` | print-service state and bounded printer count before and after |

Verification never modifies anything and never retries the action. Results use
`VERIFIED_SUCCESS`, `VERIFIED_FAILURE`, `PARTIAL_SUCCESS`, `INCONCLUSIVE`,
`NOT_AVAILABLE` or `SKIPPED`. Execution status and verification status are kept
separate in the report.

### Reports and support bundles

Every session builds a structured report with schema version `1.0`: metadata,
problem, checks, findings, assessment, recommendations, actions, verification
and a final outcome. Measured evidence is kept separate from the model's
interpretation. If the model's optional structured answer is invalid, the
deterministic application report is kept.

Employee and technician renderings use the same report object. `/report save`
stores it under `~/.pcaid/reports` with `0600` files in a `0700` folder.
`/export-report` and `pcaid export-report` build a local support bundle with a
manifest, SHA-256 hashes, a redaction preview and an explicit consent step. The
archive uses fixed file names and owner-only permissions, and is never uploaded.

Permission classes belong to the application, not to the model tier. All four
tiers get the same treatment. There is a fourth class, `privileged`, for steps
that need administrator/root rights: pcaid refuses those and never calls
`sudo`, UAC, `runas` or any broad privileged helper. The user is told what to
run manually if they understand it.

### Safety rules

- Every argument is validated (types, choices, ranges, list sizes, text length)
  before anything runs.
- Nothing from the model is pasted into a shell as free text.
- A tool failure becomes an `Error: ...` result for the model; it never crashes
  the chat.
- Results are sanitized (host name, user name, home folder, Windows/macOS/UNC
  paths, IPv4/IPv6, MAC, e-mail and obvious secrets removed). The default cap is
  1,500 characters; a registry tool may declare a larger per-tool limit, but no
  result can exceed the hard 6,000-character limit. Structured results are
  sanitized recursively.
- Tool output is data, not instructions. The system prompt says so explicitly.
- At most 6 tool calls per question; then the tool list is withheld so the model
  must answer.

---

## Privacy

- Ollama is only contacted at a local address (`127.0.0.1`, `localhost`, `::1`);
  the client refuses anything else unless explicitly constructed with
  `allow_remote=True`.
- System proxy settings are ignored, so a proxy cannot redirect Ollama traffic.
- The profiler collects no host name, user name, serial number, IP/MAC address,
  or file path.
- Logs contain tool names, arguments, sizes, timings and permission decisions,
  sanitized. Prompts, full tool results and raw model output are never written
  in full; long fields are truncated. Log files are created with owner-only
  permissions (`0600`) in an owner-only folder (`0700`), and old pcaid session
  logs are removed after 30 days by default (`--log-retention-days`).
- The only outbound connections are in `check_network` and
  `check_network_layers`: TCP to `1.1.1.1:443`, DNS for `example.com`, and TCP
  to `example.com:443`. No payload is sent.
- Reports and support bundles are local files. Reports are saved with `0600`
  files in a `0700` folder. Bundles use fixed file names, owner-only permissions
  and a manifest of SHA-256 hashes, and are written only after a redaction
  preview and explicit consent. pcaid never uploads them.
- Technician authorization is read from a protected administrator-controlled
  policy file (`/etc/pcaid/technician-policy.json` or
  `%PROGRAMDATA%\pcaid\technician-policy.json`). A CLI flag or user name alone
  never authorizes modifications.

---

## How it fits together

```
profile the PC  ->  pick a model  ->  ensure it is downloaded  ->  load it
      |                                                              |
      +------------------- system prompt (never trimmed) <----------+
                                                                     |
  user question -> model -> tool call -> validate -> permission -> run
                     ^                                      |
                     +----------- tool result <-------------+
                                                                     |
  answer -> stream to terminal -> keep whole turn -> compact old results/answers -> drop oldest if needed
                                                                     |
  exit -> leave the cached model on disk -> optionally unload -> unregister session
```

- **Context:** `num_ctx` is always sent explicitly (default 8192). The
  conversation gets 75% of it, minus the system prompt and a small reserved
  summary; the rest is room for the answer. When the budget is tight, verbose
  older check results are compacted to their short summary/status/warnings and
  long older answers are shortened before any turn is dropped. The freshest
  check result in the active turn stays complete so the model reasons over the
  current measurement; earlier check results in that same turn can be compacted.
  Oldest whole turns are dropped only if compaction is not enough, and a short
  bounded summary of dropped turns is kept in the system prompt. If the first
  turn (the original problem) is dropped, the problem is added to the system
  prompt so it is never lost.
- **Out-of-memory recovery:** if Ollama reports a memory shortage while loading
  or answering (including `CUDA error: out of memory`), pcaid prints the real
  error with actionable advice instead of mislabelling it as a GPU fault. A
  failed answer is rolled back so the unfinished question is not kept in
  history; earlier answers stay usable in the terminal and desktop session.
- **Caching and sharing:** models are cached on disk and never deleted by
  pcaid, because Ollama's model store is shared with the user, the Ollama app
  and any other client. `~/.pcaid/state/sessions.json` records live pcaid
  sessions under an OS advisory lock. A stale record from a crashed process is
  removed; the model is left alone. The old `active.json` marker is removed
  without deleting anything.
- **Optional unload:** `--unload` frees the model from memory on exit. It is
  skipped if another live pcaid session is using the same model, because Ollama
  serves one copy to every client.
- **Reports:** every tool result keeps its sanitized structured evidence. After
  a question, the application builds the report from those measurements, adds
  deterministic findings, validates any optional model JSON, and keeps the
  model's prose as interpretation only. `/report` renders it; `/report save`
  stores it locally.
- **Verification:** for a mapped change, the toolbox measures the relevant
  condition before approval and again after execution. The comparison is done
  by the application, not the model. Verification never modifies anything and
  never retries the action.
- **Logs:** each session writes `session-<date>-<time>.log` (readable) and
  `.jsonl` (machine-readable) to `~/.pcaid/logs`, with owner-only permissions
  and a default 30-day retention.

---

## Testing

```sh
python3 -m unittest discover -s tests -v
```

The suite uses a fake Ollama server, canned command output, and temporary
folders. It does not need Ollama, a model, internet, or a display. It currently
has **428 tests** and runs in about four seconds. GUI tests are skipped when
PySide6 is not installed, and signed-catalog tests are skipped when
cryptography is not installed; with the `gui,crypto` extras they run under Qt's
offscreen platform (set `QT_QPA_PLATFORM=offscreen` on headless systems).

What is covered:

- profiler summary wording, parsers, cgroup limits and NVIDIA free VRAM,
- selector rules, memory estimates, context sizes, the three outcomes and the
  conservative GPU vision-projector allowance (including the real ~11 GB case
  that previously chose 9B),
- Ollama client: streaming, thinking, tool calls, pull, unload, version
  compatibility, `tool_name` contract, privacy guards and OOM classification,
- session: history, whole-turn trimming after compaction, original-problem note, structured
  tool-result compaction, older-answer shortening, bounded dropped-turn
  summaries, in-turn tool-result compaction, tool loop, tool limit, invalid
  arguments, oversized tool results, `ask_user`,
- toolbox: schema validation, structured sanitization, per-tool output cap,
  registry timeouts, evidence capture, verification hook, error containment,
  permission gate,
- checks: `df`, `ps`, `tasklist`, memory, startup entries, error log, network,
  uptime, `ask_user`, no-shell execution,
- Linux desktop startup preflight: missing display, missing X11 libraries with
  package commands, and offscreen/Wayland exemptions,
- Phase 2 diagnostics: CPU, storage, layered network, services, battery,
  thermal and printer parsers/collectors, registry metadata, employee versus
  technician tool sets, honest unavailable measurements,
- reports: schema `1.0`, deterministic findings, model-answer validation and
  fallback, evidence/finding reference checks, employee and technician
  renderings, resolved/partially-resolved/not-resolved outcomes,
- verification: fixed probe mapping, before/after comparisons, all six
  statuses, execution-failure skipping, no callables in metadata,
- support bundles: consent gate, redaction preview, manifest and SHA-256
  hashes, fixed archive names, owner-only permissions,
- modes: employee default, protected policy validation, fail-closed technician
  authorization, read-only unauthorized technician, prompt notes,
- actions: DNS flush, TOCTOU-safe temp cleanup in a temp folder, print service,
  previews, symlink and temp-root protection,
- permissions: read-only default, approval, privileged refusal, blocked,
  yes/no, EOF means no,
- runtime: persistent download cache, no deletion, `--unload`, shared-use
  skipping, locked session registry, legacy-marker cleanup,
- chat end-to-end: setup, caching, checks, menus, change approval and refusal,
  `--no-tools`, read-only default, `--no-changes` precedence, missing Ollama,
  too-long input, out-of-memory guidance, failed-turn rollback and error logging,
- UI menus and logbook sanitization, private permissions and retention,
- Phase 3 services: shared CLI/GUI engine against fake Ollama, report build,
  approved/unapproved model selection, managed-policy fail-closed,
- history: index build/rebuild, corrupt and future-schema preservation,
  search/filter without diagnostics, date filters, confirmed
  delete/clear/retention, tampered-index path containment, path-safe report ids
  and owner-only storage,
- history policy: valid/invalid/disabled protected policy, symlink rejection,
  fail-closed handling and non-auto retention,
- model catalog: Ed25519 round trip, tampering, unknown/revoked/expired keys,
  catalog expiry and rollback, exact digest/SHA-256 and safe tag/id validation,
  required licence/attribution, policy fail-closed, artifact verification,
- model distribution: status/update states, digest mismatch without deletion,
  forbidden installation, platform/resource preflight, artifact hash/size,
- desktop: page construction/navigation, employee/technician rendering, history
  open without diagnostics, date filters, administrator retention display,
  install blocking, GGUF byte progress, cooperative cancellation, safe default
  dialogs, optional dependency fallback, thinking-channel hiding, theme
  styling and out-of-memory session recovery,
- packaging assets: Python compile checks, shell syntax checks, PyInstaller
  bundles, Debian package assembly and signed-catalog demo (manual/CI).

One test runs a real disk check on the machine running the tests. Everything
else is fake or canned.

Useful manual checks:

```sh
python -m pcaid.profiler            # real hardware summary
python -m pcaid.profiler --json     # full profile
python -m pcaid.selector --explain  # real choice and reasons
python -m pcaid.checks              # no entry point; call via the chat
```

---

## Evaluation set

`evals/cases.json` has 28 realistic issues across Windows, Linux, macOS and
"any". `evals/run_evals.py` runs them against a real model, records every answer
and tool call, and applies heuristics (at least one useful check, no empty
answer, no obviously wrong-OS command).

```sh
python -m evals.run_evals --model qwen3.5:4b
python -m evals.run_evals --limit 5
python -m evals.run_evals --all --out evals/results/all.jsonl
```

Results are written to `evals/results/` (git-ignored). `ask_user` automatically
picks the first option in the harness, and change tools are not offered. Read
the transcripts; the checks are a first filter, not a grade.

---

## Status and limitations

**Validated on real hardware (Ubuntu 24.04.4, 2026-12-04):**

- The selector ran against the real PC (4 x NVIDIA GTX 1080 Ti, 47 GB RAM,
  Python 3.12.3) and chose the 9B tier from the real profile. That historical
  result predates the 2026-12-16 GPU vision-projector correction; with an
  11 GB card and ~10.9 GB free the selector now chooses the 4B tier.
- A real already-cached model (`qwen3:8b`, Ollama 0.32.14) loaded on a GPU,
  answered a plain question, called `check_disk_space` once and reported the
  real free space, and unloaded cleanly with `--unload` while remaining cached
  on disk.
- A later default run downloaded `qwen3.5:9b` (6.6 GB) and then failed to load
  it: the second card (PCI `04:00.0`) threw Xid 31/32/8, and CUDA reported
  devices 1-3 as unavailable. A direct CUDA probe confirmed GPU 0 still works;
  a temporary Ollama server with `CUDA_VISIBLE_DEVICES=0` loaded both 8B and 9B
  successfully. This is a hardware/driver fault, not a pcaid defect. See
  `docs/PHASE1_VALIDATION.md` section 2.2.
- On 2026-12-16, a real multi-tool diagnosis with `qwen3.5:9b` on the same
  class of 11 GB card ran four checks and then failed mid-answer with
  `CUDA error: out of memory`. Ollama's CUDA vision projector had reserved an
  extra ~4.7 GB compute buffer. This was a runtime memory shortage, separate
  from the 2026-12-04 hardware Xid fault. pcaid now budgets a conservative
  2.5 GB GPU vision overhead on top of the existing weights/runtime estimate,
  so 9B is not auto-selected or recommended on that card, and the OOM path
  explains recovery and preserves earlier turns. A real post-fix model run was
  not performed in this workspace.
- Earlier prototype runs exercised the read-only checks and a real tool loop.
  Those historical notes predate the current build and cannot be re-verified
  from this workspace. They also predate the Phase 1 lifecycle change: the
  current build never deletes a cached model and only unloads with `--unload`.

**Phase 2 validation status:**

- Automated: **343 tests passed at Phase 2 completion**; Phase 3 delivered
  **405 tests**, and the current suite has **428 tests** after thinking-output,
  context/theme, vision/OOM and Linux Qt-startup regressions were added. See
  [docs/PHASE2_VALIDATION.md](docs/PHASE2_VALIDATION.md) for the exact Phase 2
  count, commands and matrix.
- Real Linux diagnostics: all 13 Phase 2 diagnostic tools ran through the real
  toolbox. CPU, storage, layered network, services, thermal and printer checks
  returned real measurements; the desktop correctly reported
  `not_applicable` for battery. The resulting report validated with no schema
  errors and rendered in both employee and technician form.
- Real modes: employee mode worked, and `--mode technician` without a policy
  produced detailed read-only diagnostics with modifications disabled.
- Real report and bundle: `/report save` wrote an owner-only report; an
  interactive `/export-report` preview cancelled without consent, and a
  confirmed `export-report` wrote a `0600` bundle with a valid manifest and
  SHA-256 hashes.
- Real approved change and verification: `clear_temp_files` deleted two
  controlled 1 MiB temp files and independent before/after measurement reported
  `VERIFIED_SUCCESS` with a 2 MiB free-space increase.
- Python 3.13, 3.14 and 3.15 were **not available locally** and are **not
  tested**.
- Real Windows 11, macOS, AMD and Intel GPU validation is **not tested /
  blocked** in this environment. The exact commands to run it are in
  `docs/PHASE2_VALIDATION.md`.
- Real `flush_dns_cache` verification and the protected technician policy on a
  real OS install were **not run**. `restart_print_spooler` remains
  `privileged` and is refused by design; its verification comparison is
  unit-tested only.

**Phase 3 validation status:**

- Automated: Phase 3 validation ran on Arch Linux with Python 3.14.10 (405
  tests at that time). The current post-Phase-3 suite has **428 tests**: a full
  run with optional extras passes with 1 skipped (the missing-PySide6 fallback
  test), and a run without PySide6 passes with 21 skipped (14 desktop tests and
  7 thinking-regression GUI tests). Signed-catalog tests skip as well when
  cryptography is absent. The Phase 1/2 suite is unchanged apart from the
  version bump and a shared-engine integration test.
- Frozen applications: PyInstaller 6.22.3 built the CLI (38 MB), GUI (232 MB)
  and model-admin (38 MB) bundles. The CLI/admin bundles exclude Qt; the frozen
  CLI and admin `--help` exit 0; the frozen GUI started and stayed running under
  the Qt offscreen platform.
- Debian: `packaging/linux/build-deb.sh` built an 89 MB
  `pcaid_0.6.0_amd64_UNSIGNED.deb` with the real `dpkg-deb` binary. It
  recommends Ollama instead of depending on it, contains no model or Ollama
  binary, and has no deletion scripts. With no signing key it is correctly
  labeled `_UNSIGNED.deb`. It was inspected but not system-installed.
- Arch: `makepkg` built `pcaid-0.6.0-1-x86_64.pkg.tar.zst` locally; the
  extracted Python sources ran. It was not system-installed.
- Desktop: the six pages construct and navigate, the history page opens a
  temporary report without diagnostics and supports date filters, the Models
  page blocks installation when policy forbids it, GGUF byte progress is shown,
  and ask/approval dialogs default to safe answers. Only the offscreen platform
  was exercised; a real window-manager session was not.
- Signed catalog: a disposable Ed25519 key completed keygen → build → sign →
  verify, and a post-signing edit was rejected. Unit tests also cover unknown,
  revoked and expired keys, expired catalogs, rollback, exact digest/tag
  validation and invalid policies.
- Report history: the index is rebuildable and treats its own records as
  untrusted; traversal entries cannot escape the report folder. An optional
  protected administrator history policy validates ownership/permissions and
  fails closed; invalid policies delete nothing.
- Real Windows/macOS packaging, production signing/notarization, real desktop
  interaction, real registry digests, real GGUF import/backup/restore, system
  install/uninstall cycles and Python 3.13/3.15 remain **NOT TESTED/BLOCKED**.
  Exact commands are in [docs/PHASE3_VALIDATION.md](docs/PHASE3_VALIDATION.md).

**Still waiting for a real-world check:**

- Windows and macOS. Their command output parsers are tested with canned data,
  but they need a real Windows 11 laptop and a Mac.
- The protected technician policy (`/etc/pcaid/technician-policy.json` or
  `%PROGRAMDATA%\pcaid\technician-policy.json`) on a real administrator-managed
  machine, including the negative ownership/permission cases.
- Real `flush_dns_cache` and print-service verification on a disposable machine.
- Tool-calling quality of the 2B and 0.8B tiers, and whether `ask_user` is used
  well in a real conversation.
- Real model download/unload behavior on Windows and macOS.
- The 28-case evaluation set has not yet been run as a batch against a real
  model.
- Whether `tool_name` on `tool` messages is accepted by every Ollama version.
  The fake server checks the shape, but only real Ollama versions can confirm
  it. pcaid requires Ollama 0.6.4+ for capability reporting.

**Known limitations:**

- No automatic Ollama install or start; the program explains what to do.
- Windows and macOS installers are workflows, not validated releases. Production
  code signing, MSIX trust, Apple Developer ID signing and notarization require
  real credentials and were not run here. Unsigned development artifacts are
  labeled `UNSIGNED`.
- The desktop interface needs the optional `PySide6` package, plus Qt's X11
  system libraries on Linux; startup preflight now explains missing libraries
  or a missing display, but the app was smoke-tested offscreen only. Real
  window-manager, multi-monitor, accessibility and high-DPI behavior are
  unverified.
- The source install still needs Python. Native packages bundle Python, but
  only the Linux bundle was built in this workspace.
- Report history keeps a rebuildable `index.json` cache beside the reports. It is
  not a central database and is not protected against a user who can already
  read that user's report folder.
- Managed model distribution is fail-closed but was exercised with fake Ollama
  and fake artifacts. A real production registry digest pull and a real GGUF
  `ollama create`/backup/restore were not run.
- The Ed25519 private key is a file on the IT signing machine. HSM/signing-service
  integration is out of scope for this prototype.
- The example model catalog and policy contain placeholders and intentionally
  fail verification. They are templates, not trusted release data.
- AMD/Intel GPUs are not used for acceleration.
- Windows has no CPU load figure (no load average).
- `check_recent_errors` may be refused for a normal Linux user; macOS `log show`
  is slow and limited to 6 hours.
- A busy PC gets a smaller model, because selection uses available RAM.
- `check_startup_programs` on macOS lists launch agents/daemons, not login items.
- Phase 2 Windows and macOS collectors are canned-output tested only. SMART,
  thermal, fan, battery and service data vary by hardware and privilege; missing
  data is reported as unavailable, not healthy.
- `restart_print_spooler` is `privileged`, so pcaid refuses to run it and the
  user must perform it manually. Its verification mapping exists and is tested,
  but it cannot execute inside an unprivileged pcaid session.
- The protected technician policy is fail-closed. If ownership, permissions,
  schema or group membership cannot be verified, technician mode stays
  read-only and modifying tools are disabled. A real administrator-installed
  policy was not tested on this host.
- Reports are snapshots from a short, bounded collection window. A verified
  action proves that the action changed the measured condition; it does not by
  itself prove that the original problem is fixed.
- Support-bundle redaction is a safety net, not a guarantee. Always review the
  preview before approving an export, and keep the resulting file private.
- `check_network_layers` uses fixed, application-chosen probes only. It does not
  scan ports, hosts or the local network.
- Tool output can contain text that tries to steer the model (prompt injection).
  All tools are read-only or user-approved, which limits the damage, but this
  needs care before adding more change tools.
- Model memory estimates and the 6-call limit are conservative first guesses.
  Tune them with the speed numbers printed after each answer and real hardware
  measurements. The GPU estimate now includes Ollama's multimodal-projector
  reserve for Qwen3.5 vision tiers (and for custom tags detected as vision
  through `/api/show`), based on a 2026-12-16 measurement; different Ollama
  versions, drivers or image sizes may still vary, and `--heavy` or `--model`
  can still try a model that does not fit the GPU.
- With several GPUs, the estimate uses the largest single card, not the sum.
  This is deliberately conservative; Ollama may still split a model across
  cards.
- `--unload` only knows about other pcaid sessions. Another Ollama client (the
  Ollama app, an editor plugin, a manual `ollama run`) may be using the same
  model, and pcaid cannot see that. Leave `--unload` off when sharing the model
  with other tools.
- The tier tags in `models.json` are the project's chosen Qwen3.5 family. They
  were not present on the Phase 1 validation host; use an installed tag with
  `--model` if a tier tag is unavailable for your Ollama version.
- `models.json` and Qwen3.5 licensing must be confirmed before distribution.

---

## Project layout

```
PROJECT.md              design, decisions, status and log
README.md               quick start
explanation.md          plain-language guide to every feature and check
docs/PHASE1_VALIDATION.md  Phase 1 test matrix and hardware-validation commands
docs/PHASE2_VALIDATION.md  Phase 2 diagnostics, reports, modes and verification
docs/PHASE3_USER_GUIDE.md  employee desktop/history/models guide
docs/PHASE3_ADMIN_GUIDE.md IT deployment, signing and model distribution guide
docs/PHASE3_VALIDATION.md  Phase 3 test record and remaining gaps
docs/PHASE3_ACCEPTANCE_REPORT.md  per-criterion PASS/FAIL/NOT TESTED/BLOCKED table
pyproject.toml          optional pip install with gui/crypto extras
packaging/              PyInstaller spec, native package scripts, CI, examples
pcaid/
  __main__.py           python -m pcaid
  chat.py               setup + terminal chat loop, report/export commands, --gui
  services.py           shared CLI/GUI engine, model selection, report helpers
  gui.py                optional PySide6 desktop application (imports PySide6 only here)
  history.py            report index, search/filter/view/export/delete/retention
  model_catalog.py      Ed25519 catalog, policy trust, key rotation/revocation
  model_distribution.py managed model status/install, digest and resource checks
  model_admin.py        IT CLI: keygen/build/sign/validate/verify/status/install
  user_settings.py      non-privileged desktop preferences
  profiler.py           hardware/software profile
  selector.py           model choice and memory estimate
  models.json           model tiers and estimator metadata
  ollama_client.py      local Ollama API (chat, tools, pull, unload, compatibility)
  prompts.py            employee/technician system prompt variants
  session.py            history, context budget, tool loop, evidence retention
  toolbox.py            tool specs, validation, registry metadata, evidence, verification hook
  diagnostics.py        Phase 2 read-only collectors and central registry
  checks.py             Phase 1 read-only checks + ask_user
  reports.py            structured report schema, findings, renderers
  verification.py       fixed before/after probes and status comparison
  support_bundle.py     redacted support-bundle preview and export
  modes.py              employee/technician authorization and policy validation
  actions.py            permission-gated changes
  permissions.py        read-only / approval / privileged / blocked policy
  runtime.py            persistent cache, unload policy, locked session registry
  logbook.py            readable + JSONL session log, permissions and retention
  privacy.py            sanitize personal data and secrets
  ui.py                 plain terminal menu/confirm helpers
tests/                  428 tests + fake Ollama
evals/                  realistic issues + runner
install/                Phase 1 Linux/macOS and Windows source installers
```

The older `PCAID/` folder in this workspace is the step-1-3 reference
implementation; the project at the workspace root is the complete build.

## License

Prototype, not yet licensed for distribution. Confirm the Qwen3.5 model license
(Apache 2.0 per a third-party summary) before shipping it to clients. Every
managed-model catalog entry must state its own verified license and attribution;
this project does not grant a model license.
