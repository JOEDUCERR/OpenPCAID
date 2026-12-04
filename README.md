# pcaid

Local, private PC troubleshooting from one terminal command.

`pcaid` profiles the PC, picks a small AI model that fits the hardware, runs the
model **on the PC itself**, lets it call a fixed set of read-only checks, and
guides the user through a fix. The model is cached on disk after the first
download and is left loaded by default, because Ollama shares its model store
and memory with other clients. Every session leaves a readable log.

Nothing the user types is sent anywhere. Apart from the model download and the
profiler's optional reachability probe, the only outbound calls are the three
small connection/DNS tests in the `check_network` tool; no data is sent.

> Status: Phase 2 complete (2026-12-04). Automated tests pass on Ubuntu
> 24.04.4 with Python 3.12.3 and Ollama 0.32.14. Real Linux runs covered the
> Phase 2 diagnostics, employee and unauthorized-technician modes, structured
> report generation and saving, a redacted support-bundle export, and a real
> approved `clear_temp_files` change with independent `VERIFIED_SUCCESS`
> verification. Real Windows 11, macOS, AMD/Intel GPU and Python
> 3.13/3.14/3.15 validation is **not tested** and is listed with exact commands
> in [docs/PHASE2_VALIDATION.md](docs/PHASE2_VALIDATION.md). See
> [Status and limitations](#status-and-limitations).
>
> Phase 1 history and its validation matrix remain in
> [docs/PHASE1_VALIDATION.md](docs/PHASE1_VALIDATION.md). For a plain-language
> explanation of every feature, check, failure path and model-selection rule,
> read [explanation.md](explanation.md).

---

## Requirements

- Python **3.12 or newer** (stable release; 3.12, 3.13 and 3.14 are the
  supported targets).
- [Ollama](https://ollama.com/download) 0.6.4 or newer installed and running on
  the same PC. pcaid warns and falls back to advice-only on older versions.
- Disk space for the model: about 1.0 GB (tiny) to 6.6 GB (large).
- No Python packages. The program uses the standard library only.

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
python -m pip install .
pcaid --help
```

`pyproject.toml` exposes the `pcaid` console command and includes `models.json`.

### Ollama

Install it from <https://ollama.com/download>, or on Linux:

```sh
curl -fsSL https://ollama.com/install.sh | sh
```

Start it (`ollama serve`, or the desktop app) before running `pcaid`. The
program does **not** install or start Ollama for you.

---

## Run it

```sh
pcaid "my laptop has been very slow since yesterday"
```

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
  answer -> stream to terminal -> keep whole turn -> trim oldest turn
                                                                     |
  exit -> leave the cached model on disk -> optionally unload -> unregister session
```

- **Context:** `num_ctx` is always sent explicitly (default 8192). The
  conversation gets 75% of it, minus the system prompt; the rest is room for the
  answer. Oldest whole turns are dropped first. If the first turn (the original
  problem) is dropped, the problem is added to the system prompt so it is never
  lost.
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
python -m unittest discover -s tests -v
```

The suite uses a fake Ollama server, canned command output, and temporary
folders. It does not need Ollama, a model, or internet. It currently has
**343 tests** and runs in about four seconds.

What is covered:

- profiler summary wording, parsers, cgroup limits and NVIDIA free VRAM,
- selector rules, memory estimates, context sizes and the three outcomes,
- Ollama client: streaming, thinking, tool calls, pull, unload, version
  compatibility, `tool_name` contract, privacy guards,
- session: history, whole-turn trimming, original-problem note, tool loop,
  tool limit, invalid arguments, oversized tool results, `ask_user`,
- toolbox: schema validation, structured sanitization, per-tool output cap,
  registry timeouts, evidence capture, verification hook, error containment,
  permission gate,
- checks: `df`, `ps`, `tasklist`, memory, startup entries, error log, network,
  uptime, `ask_user`, no-shell execution,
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
  too-long input,
- UI menus and logbook sanitization, private permissions and retention.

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
  Python 3.12.3) and chose the 9B tier from the real profile.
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
- Earlier prototype runs exercised the read-only checks and a real tool loop.
  An Arch Linux run was recorded in the old notes but cannot be re-verified
  from this workspace. Those runs predate the Phase 1 lifecycle change: the
  current build never deletes a cached model and only unloads with `--unload`.

**Phase 2 validation status:**

- Automated: **343 tests pass** on Ubuntu 24.04.4 with Python 3.12.3. See
  [docs/PHASE2_VALIDATION.md](docs/PHASE2_VALIDATION.md) for the exact count,
  commands and matrix.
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
- No code signing yet. Windows SmartScreen and macOS Gatekeeper will warn.
- Python is still required.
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
  measurements.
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
pyproject.toml          optional pip install
pcaid/
  __main__.py           python -m pcaid
  chat.py               setup + terminal chat loop, report/export commands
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
tests/                  343 tests + fake Ollama
evals/                  realistic issues + runner
install/                Linux/macOS and Windows installers
```

The older `PCAID/` folder in this workspace is the step-1-3 reference
implementation; the project at the workspace root is the complete build.

## License

Prototype, not yet licensed for distribution. Confirm the Qwen3.5 model license
(Apache 2.0 per a third-party summary) before shipping it to clients.
