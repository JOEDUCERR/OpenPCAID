# PROJECT.md: pcaid (working name)

_Last updated: 2026-12-16_

> Update rule: this file is updated at the end of **every** completed piece of work
> (new file, change, test result, decision). Newest log entry goes first.
> Step markers: `[x]` done and checked, `[~]` written and tested with fakes but waiting for a
> real-world check, `[ ]` not started.

## 1. What this is

A terminal tool for troubleshooting a PC with a single command, for example
`pcaid "<issue explained>"`. It pulls a local AI model onto the client's PC,
diagnoses the issue (and fixes it where safe), asks the user to choose from options
when it needs more information, and leaves the model cached for later sessions.
Everything runs locally for client privacy. It is intended to replace physical
desktop-support visits for problems a standard user could not fix without a lot of
IT experience.

## 2. Requirements (from the owner)

- Runs on Windows, macOS and at least Ubuntu.
- Fully local: the model runs on the client PC.
- Single-command start, entirely in the terminal, opencode / Claude Code style UI.
- If the model needs more info, it presents a set of options to the user.
- Ephemeral disk use was the original requirement. **Phase 1 changed this**:
  Ollama's model store is shared with the user, the Ollama app and other
  clients, so pcaid must never delete it. Models are cached after the first
  download; `--unload` can free memory after a session.
- Prototype offers 3-4 models, chosen by hardware and issue, with a user override
  for an extremely light or a heavier model.
- On start, run commands to check hardware and software and keep the result as
  permanent context for the session.
- Strictly for PC troubleshooting.

## 3. Decisions

| Decision | Status |
|---|---|
| Build order: profiler, model selector, chat loop, read-only tools, then permissions | Agreed |
| Keep this PROJECT.md, updated after every piece of work | Agreed |
| Code is built and delivered file by file, reviewed and integrated manually | Agreed |
| Test machines: a Windows 11 laptop and an Ubuntu desktop | Agreed |
| Hardware limits are hard: a user preference never pushes the choice past what fits | Done (selector) |
| `auto` = largest comfortable model; `--light` = smallest; `--heavy` = largest that fits, may be slow | Done |
| Model tiers live in `models.json`, not in code | Done |
| Four tiers from one model family (Qwen3.5 0.8B / 2B / 4B / 9B) so tool-call format is identical | Proposed (verify on real PCs) |
| Selection ignores the issue text for now | Proposed |
| Only NVIDIA GPUs and Apple Silicon count as acceleration; AMD/Intel ignored | Done |
| Standard library only | Done |
| Python 3.12+ (stable releases) | Done; 3.12.3 tested locally, 3.13/3.14/3.15 NOT TESTED |
| No host name, user name, serials, IP/MAC, e-mail, secrets or file paths sent to the model | Done |
| Ollama client talks only to this PC and ignores system proxy settings | Done |
| Ollama 0.6.4+ required for capability reporting; older versions get advice-only mode with a warning | Done (fake-server tested) |
| Context window is always set explicitly (`num_ctx`); default 8192 | Done; value Proposed (tune) |
| System message = rules + OS/shell + PC facts; sent every time, never trimmed | Done |
| The problem is the first user message; added to the system message once trimmed or after `/reset` | Done |
| History is whole turns; oldest turns are dropped only after compaction; budget 75% of `num_ctx` minus prompt and reserved summary | Done |
| Context upkeep compacts older verbose tool results to summaries and shortens long older answers before dropping turns; bounded summary of dropped turns stays in system prompt | Done (post-Phase-3 fix) |
| GUI uses one shared Fusion QSS for system/light/dark palettes with card/hero/banner hierarchy, accessible text+colour statuses and clearer spacing | Done (post-Phase-3 polish) |
| GPU memory estimates include Ollama's conservative multimodal-projector overhead for vision models; 9B is not auto-selected on ~11 GB cards | Done (post-Phase-3 fix) |
| OOM errors are distinguished from GPU/driver faults, give recovery advice, roll back the failed turn and are logged (`chat_error`) | Done (post-Phase-3 fix) |
| Linux desktop startup preflights the display and Qt X11 system libraries, printing package commands instead of letting Qt abort | Done (post-Phase-3 fix) |
| Token counts are estimates (characters / 3, pessimistic) | Done |
| Prompt states the OS and shell, forbids other systems' tools, asks for plain text | Done |
| Thinking is switched off by default when the model allows it; `--think on` enables it | Done (real-model check pending) |
| Chat is a plain `input()`/`print()` loop; a richer TUI is step 6 | Done for the plain UI; richer TUI not built |
| Ctrl+C during an answer stops it and drops that whole turn; at the prompt it quits | Done |
| On exit the model is left loaded by default; `--unload` frees it if no other pcaid session uses it | Done |
| Cached model files are never deleted by pcaid | Done |
| `--model TAG` bypasses the selector but is still preflighted against memory/disk | Done |
| **The model never gets a shell.** Only named, read-only tools plus approved changes | Done |
| Tool arguments are validated against a small JSON-schema subset before anything runs | Done |
| A tool can never crash the chat; every failure becomes an `Error: ...` result | Done |
| Tool results are capped at 1,500 characters and sanitized (strings and structured data) | Done |
| At most 6 tool calls per question; then the tool list is withheld | Done; value Proposed |
| `ask_user(question, 2-4 options)` is a tool; the user may also type an answer | Done |
| The user sees `[checking: ...]`; raw output only with `--show-tool-output` | Done |
| `--no-tools` gives plain chat; a model without tool support falls back automatically | Done |
| All model tiers get identical permissions; no tier-specific `can_write_commands` | Done |
| Read-only is the default; `--allow-changes` offers changes; `--no-changes` always wins | Done |
| Permission classes: read_only, approval_required, privileged, blocked | Done |
| pcaid never elevates (no sudo/UAC/runas/privileged helper); privileged tools are refused | Done |
| Destructive actions (format, delete system files, registry/partition edits) are blocked and not implemented | Done |
| Every tool call and permission decision is logged (sanitized, owner-only files, 30-day retention) | Done |
| Crash safety: stale session records are removed under an OS lock; no model is deleted | Done |
| `--keep` and `--keep-loaded` are accepted as deprecated no-ops | Done |
| Automatic model download through the local Ollama API | Done |
| Phase 1 real Linux smoke runs done (chat, read-only tool call, `--unload`); Windows/macOS/AMD/Intel and Python 3.13/3.14/3.15 still needed | Known gap |
| Phase 2: extend Phase 1, do not redesign; preserve local-only, read-only default, approval gate, no shell, no elevation and privacy rules | Done |
| Phase 2 diagnostics live in `diagnostics.py` with one central registry: category, OS support, permission, argument schema, timeout, output limit, privacy, availability, failure behaviour | Done |
| Phase 2 adds CPU/performance, storage health, layered network, services, battery/power, thermal/hardware and printer diagnostics | Done |
| Diagnostic results are structured; missing measurements are `not_applicable`/`unavailable`, never zero; legacy `checks.py` text remains for compatibility | Done |
| Report schema version `1.0`: metadata, problem, checks, findings, assessment, recommendations, actions, verification, final outcome | Done |
| Measured evidence is separate from model interpretation; invalid model JSON is rejected and the deterministic report is kept | Done |
| Evidence and finding references are validated before save/export | Done |
| Employee mode is the default; technician mode uses the same engine and report model with more read-only detail | Done |
| Technician authorization requires a protected policy file; a CLI flag or user name alone never authorizes modifications; fail closed | Done |
| Unauthorized technician keeps enhanced read-only diagnostics and has modifying tools disabled | Done |
| Verification mapping is application-controlled for `flush_dns_cache`, `clear_temp_files`, `restart_print_spooler`; statuses are separate from execution status | Done |
| Verification never modifies or retries; missing measurements are `NOT_AVAILABLE` | Done |
| Support bundle has a manifest, SHA-256 hashes, redaction preview, explicit consent, fixed safe names, owner-only permissions and no upload | Done |
| Output cap remains 1,500 characters by default, with per-tool limits and a hard 6,000-character ceiling | Done |
| Phase 2 real Linux validation covers diagnostics, modes, reports, export and one approved change with `VERIFIED_SUCCESS`; Windows/macOS and a real protected policy remain NOT TESTED | Known gap |
| Do not start Phase 4 (remote management, telemetry, cloud inference, web dashboard) | Agreed |
| Phase 3: guided desktop UI, report history, native packages, IT-managed model distribution; preserve Phase 1/2 architecture and security | Done |
| GUI framework: optional PySide6, imported only by `pcaid/gui.py`; core and CLI work without it | Done |
| Bundler: PyInstaller for frozen CLI/GUI/model-admin; native `.deb`, `.msix`, `.app`/`.pkg`/`.dmg`, Arch source `PKGBUILD` | Done; only Linux executed |
| History keeps report JSON as the source of truth with a rebuildable metadata `index.json`; no database | Done |
| Model policy is separate from technician policy; invalid policy fails closed | Done |
| Catalogs use Ed25519 (`cryptography`), pinned keys, validity windows, revocation, expiry and rollback protection | Done |
| Every catalog entry requires licence and attribution; redistribution-disallowed entries are refused | Done |
| Weak-PC fallback ladder: no-AI runbooks, tiny model, remote model on LAN, offline model from USB | Proposed (only `--light` / `--model` advice exists) |
| Prototype on Ollama behind a runtime interface; later swap to llama.cpp in a temp folder | Proposed |

## 4. Build plan

- [x] 1. Profiler: hardware/software facts as compact JSON + short text summary
- [x] 2. Model selector: pure function (profile + preference -> model or none), config-driven
- [x] 3. Chat loop. Ran on real Ollama (Ubuntu); analysis is good, it asks the user to run commands (expected before tools)
- [~] 4. Read-only tools + tool-calling loop + ask_user menu. The real model called the read-only checks successfully on Linux and found the cause of a slowdown. `ask_user` and the 2B/0.8B tool quality have not been seen in a real run; Windows and macOS checks are still canned-output only
- [~] 5. Permission layer + command log + changing tools (DNS cache, temp files, print service). Tested with fakes and in temporary folders; real Windows/macOS runs and a real approved change pending
- [~] 6. Terminal UI: streaming output and plain option menus are done. Live status, arrow-key menus and a full-screen layout are not
- [~] 7. Lifecycle: persistent cache, guarded session registry, `--unload`, legacy-marker cleanup. Fake-server tested; real Phase 1 hardware validation pending
- [x] 8. Packaging: `pyproject.toml` (Python 3.12+), Linux/macOS and Windows source installers. Phase 3 supersedes this with PyInstaller bundles and native package workflows; signing was not tested with real credentials
- [~] 9. Evaluation set: 28 realistic issues + a runner. Written; not yet run as a batch against a real model
- [~] 10. Phase 2: expanded diagnostics, structured reports, post-fix verification, support-bundle export and employee/technician modes. Implemented and tested on Linux, including a real approved `clear_temp_files` change with `VERIFIED_SUCCESS`; Windows/macOS, a real protected technician policy and real DNS/print verification remain NOT TESTED
- [x] 11. Phase 3 shared services: `services.py` gives the CLI and GUI one engine, model selection, report builder and export path
- [x] 12. Phase 3 desktop: optional PySide6 GUI with categories, event-driven progress, ask/approval dialogs, employee/technician reports, models, settings and safe stop
- [x] 13. Phase 3 history: rebuildable metadata index, search/filter/date-bounds/view/export/delete/clear/retention over the existing report store, owner-only storage, path-safe IDs, tampered-index containment
- [x] 14. Phase 3 model trust: Ed25519 signed catalog, protected model policy, key rotation/revocation/expiry, rollback protection, licence/attribution enforcement
- [x] 15. Phase 3 distribution: approved registry pulls with digest checks, GGUF import with SHA-256 and Modelfile, resource/platform preflight, backup/restore, no automatic deletion
- [x] 16. Phase 3 IT tooling: `pcaid-model-admin` keygen/build/sign/validate/verify/status/install/verify-artifact/prepare-offline/policy-template
- [x] 17. Phase 3 packaging: PyInstaller bundles, Debian/MSIX/macOS/Arch scripts, CI, real-credentials-only signing with `UNSIGNED` labeling
- [x] 18. Phase 3 tests and docs: 62 new tests (405 total), Python compile checks, frozen-bundle, Debian assembly and Arch `makepkg` validation, Ed25519 round trip, administrator history policy, user/admin/validation guides. Windows/macOS/signing/real-desktop/real-model-download/system install remain NOT TESTED

## 5. Layout

```
PROJECT.md
README.md
explanation.md      # plain-language guide for users and support staff
pyproject.toml
pcaid/
  __init__.py
  __main__.py        # python -m pcaid
  profiler.py        # step 1: probe the PC
  selector.py        # step 2: choose a model from the profile
  models.json        # step 2: model tiers and estimator metadata
  ollama_client.py   # step 3: local Ollama (chat, tools, pull, unload, version)
  prompts.py         # step 3/4: employee/technician, tools, plain and small-model prompts
  session.py         # step 3/4: turns, context budget, tool loop, evidence retention
  toolbox.py         # step 4: tool specs, validation, registry metadata, evidence, verification hook
  diagnostics.py     # Phase 2: read-only collectors + central diagnostic registry
  checks.py          # step 4: read-only checks per OS + ask_user
  reports.py         # Phase 2: report schema, deterministic findings, renderers
  verification.py    # Phase 2: fixed before/after probes and status comparison
  support_bundle.py  # Phase 2: redacted support-bundle preview and export
  modes.py           # Phase 2: employee/technician authorization and policy validation
  actions.py         # step 5: DNS cache, temp files, print service
  permissions.py     # step 5: read_only / approval_required / privileged / blocked
  logbook.py         # step 5: readable + JSONL log, owner-only, retention
  privacy.py         # redact names, paths, addresses, secrets
  runtime.py         # step 7: persistent cache, unload, guarded session registry
  ui.py              # plain terminal menu/confirm helpers
  chat.py            # the terminal program, /report, /export-report, --gui
  services.py        # Phase 3: shared CLI/GUI engine and report helpers
  gui.py             # Phase 3: optional PySide6 desktop application
  history.py         # Phase 3: report index, search/filter/view/export/delete
  model_catalog.py   # Phase 3: Ed25519 catalogs, policy trust, rotation/revocation
  model_distribution.py # Phase 3: managed status/install, digest and resource checks
  model_admin.py     # Phase 3: IT keygen/build/sign/validate/verify/status/install
  user_settings.py   # Phase 3: non-privileged desktop preferences
tests/
  fake_ollama.py     # fake server (not part of the product)
  test_profiler.py, test_selector.py, test_ollama_client.py, test_session.py,
  test_chat.py, test_toolbox.py, test_checks.py, test_actions.py,
  test_permissions.py, test_runtime.py, test_privacy.py, test_ui.py,
  test_diagnostics.py, test_reports.py, test_verification.py,
  test_support_bundle.py, test_modes.py,
  test_phase3_history.py, test_phase3_models.py, test_phase3_services.py,
  test_phase3_gui.py, test_gui_thinking.py
evals/
  cases.json         # 28 realistic issues
  run_evals.py       # real-model harness
install/
  install.sh, install.ps1   # Phase 1 source installers
packaging/           # Phase 3: PyInstaller, native package scripts, CI, icons, examples
docs/
  PHASE1_VALIDATION.md  # test matrix and remaining hardware commands
  PHASE2_VALIDATION.md  # Phase 2 diagnostics, reports, modes, verification and export
  PHASE3_USER_GUIDE.md  # employee desktop/history/models guide
  PHASE3_ADMIN_GUIDE.md # IT deployment, signing and model distribution guide
  PHASE3_VALIDATION.md  # Phase 3 test record and remaining gaps
```

Commands (from the project root):

- `python -m pcaid "describe the problem"` (or `python -m pcaid.chat`)
  - `--light` / `--heavy`, `--model TAG`, `--ctx N`, `--think on`,
    `--no-tools`, `--allow-changes`, `--no-changes`, `--show-tool-output`,
    `--no-stats`, `--unload`, `--keep-loaded` (deprecated), `--keep`
    (deprecated), `--no-download`, `--max-tools N`, `--ollama-url`,
    `--log-dir`, `--log-retention-days`, `--state-dir`, `--no-log`, `--plain`,
    `--explain`, `--no-network`, `--mode employee|technician`,
    `--technician-policy PATH`, `--gui`
  - Inside the chat: `/help`, `/info`, `/tools`, `/system`, `/log`, `/reset`,
    `/report`, `/report technician`, `/report save`, `/export-report [PATH]`,
    `/mode`, `/exit`
- `pcaid-gui` (or `pcaid --gui`) opens the optional desktop application
- `pcaid-model-admin` with `keygen`, `build`, `sign`, `validate`, `verify`,
  `status`, `install`, `verify-artifact`, `prepare-offline` and
  `policy-template`
- `python packaging/build.py [--clean]` builds the PyInstaller bundles
- `python -m pcaid export-report [REPORT]` with `--list`, `--out`, `--mode`,
  `--report-dir`, `--yes`, `--overwrite`, `--plain`
- `python -m pcaid.profiler` (summary), `--json`, `--no-network`
- `python -m pcaid.selector` (probe this PC, auto), `--light`, `--heavy`, `--ctx N`, `--table`, `--profile FILE`
- `python -m unittest discover -s tests -v` (428 tests, about four seconds)
- `python -m evals.run_evals --model qwen3.5:4b` (real model required)

## 6. Selector rules (current)

1. The selector estimates memory from the model itself:
   `weights + KV cache + runtime overhead + OS/GPU reserve`. The KV cache grows
   with `--ctx` (default 8192). For GPU mode, multimodal models add a
   conservative `gpu_runtime_overhead_gb` allowance for Ollama's CUDA
   vision-projector compute reserve; custom tags get it when `/api/show`
   reports a vision projector or `vision` capability. All figures are estimates,
   not measurements.
2. Every tier gets one of three outcomes:
   - `recommended` — fits with at least `recommended_headroom_gb` left over and
     enough CPU threads;
   - `can_run` — fits, but slowly or with little spare memory;
   - `not_recommended` — exceeds the hard memory or disk limit.
3. Free disk must cover the download plus `disk_headroom_gb` working room.
   Unreadable disk or no internet only add warnings.
4. `auto` picks the largest `recommended` tier (smallest that fits if none is);
   `light` picks the smallest that fits; `heavy` picks the largest that fits,
   even if slow.
5. `--model TAG` skips the choice but is still preflighted against the same
   memory/disk limits before any download.
6. Every result carries plain-language reasons, including the memory breakdown
   and why the next size up was not chosen.

Current tiers (`models.json`, schema v3):

| id | model | Ollama tag | download | weights | CPU threads | notes |
|---|---|---|---|---|---|---|
| tiny | Qwen3.5 0.8B | qwen3.5:0.8b | 1.0 GB | 0.9 GB | 2 | fastest |
| small | Qwen3.5 2B | qwen3.5:2b | 2.7 GB | 2.6 GB | 4 | weak-PC fallback |
| medium | Qwen3.5 4B | qwen3.5:4b | 3.4 GB | 3.3 GB | 6 | default on the first real test machine |
| large | Qwen3.5 9B | qwen3.5:9b | 6.6 GB | 6.5 GB | 12 | best answers when it fits |

Download sizes come from a third-party summary of the Ollama library (checked
2026-09-30); weights, KV metadata and thresholds are conservative maintainer
estimates checked 2026-12. They are **not** measurements from a client PC.
Permissions are identical for every tier.

## 7. The tools

The model can call these. Every argument is validated; every result is sanitized
and capped (1,500 characters by default, a per-tool registry limit where
declared, never above 6,000). Output never contains user names, home folders,
the PC's name or IP/MAC addresses.

| tool | tier | reports / changes | Linux | macOS | Windows |
|---|---|---|---|---|---|
| `check_disk_space` | read_only | free / total per disk, best-effort health | `df -hP` + storage | same | fixed drives (Windows API) |
| `check_memory_and_programs` | read_only | RAM, CPU load, top 8 programs by memory | `/proc/meminfo`, `ps` | `vm_stat`, `ps` | Windows API, `tasklist` (no CPU load) |
| `check_startup_programs` | read_only | names of login programs | autostart `.desktop` | LaunchAgents/Daemons | registry Run keys + Startup folders |
| `check_recent_errors(hours 1-72)` | read_only | last 25 error lines | `journalctl -p err` | `log show` (max 6 h) | `Get-WinEvent` System + Application |
| `check_network` | read_only | connect by address, DNS, connect by name, proxy, verdict | stdlib | stdlib | stdlib |
| `check_uptime_and_reboot` | read_only | time since restart, restart pending | `/proc/uptime`, reboot marker | `sysctl kern.boottime` (pending unknown) | tick count + registry markers |
| `check_cpu_performance` | read_only | short CPU sample, per-core, load, top CPU programs | `/proc/stat`, `ps` | `top`, `ps` | performance counters |
| `check_storage_health` | read_only (technician) | filesystems, inodes, read-only mounts, SMART/disk health | `df`, `smartctl` if present | `df`, `smartctl` if present | `Get-PhysicalDisk` |
| `check_network_layers` | read_only (technician) | adapters, IP, gateway, DNS, external reachability, proxy/restricted indications | `ip`, `/proc`, stdlib | `ifconfig`, `route`, `scutil` | `Get-NetAdapter`, `Get-NetIPConfiguration` |
| `check_system_services` | read_only (technician) | failed/selected services | `systemctl` | `launchctl` | `Get-Service` |
| `check_battery_power` | read_only | battery presence, charge, power source, health | `/sys/class/power_supply` | `pmset`, `ioreg` | `Win32_Battery` |
| `check_thermal_status` | read_only (technician) | temperatures, fans, throttling where exposed | thermal sysfs/hwmon | `pmset -g therm` | thermal zones + CPU clocks |
| `check_printer_status` | read_only | printers, default, service state, queued jobs | `lpstat` + cups | `lpstat` + launchd | `Get-Printer` + Spooler |
| `ask_user(question, options)` | read_only | the user's answer (2-4 options or typed) | menu | menu | menu |
| `flush_dns_cache` | approval_required | clears the DNS cache; verified by a fixed name lookup | `resolvectl`/`systemd-resolve`/`nscd` | `dscacheutil`, `killall mDNSResponder` | `ipconfig /flushdns` |
| `clear_temp_files(days, max_mb)` | approval_required | deletes old user temp files; verified by temp free space | user temp | user temp | `%TEMP%` / `%LOCALAPPDATA%\Temp` |
| `restart_print_spooler` | privileged | restarts the print service; pcaid refuses and tells the user; verification comparison exists | `systemctl restart cups` | `launchctl kickstart cupsd` | `Restart-Service Spooler` |

How a question is answered: send system + history + tool list -> the model answers or
asks for tools -> validate, check permission, run -> results go back -> repeat (max 6
tool calls, then the tool list is withheld). Messages follow Ollama's format: an
assistant message with `tool_calls`, then `role: tool` messages with `tool_name` and
`content`.

## 8. How the chat manages the model's memory

- Each request sends: system message + the conversation so far. `num_ctx` is sent every time.
- System message (never dropped): rules, the PC's OS and shell, and the PC summary.
- The history is a list of turns. A turn = a user message + any tool requests and results + the answer.
- Over budget: first, older verbose tool results are compacted to their structured summary, status
  and warnings/errors, and long older answers are shortened. Earlier verbose results inside the
  current question are compacted too, while the freshest tool result stays complete. If compaction
  is still not enough, the oldest whole turn is dropped, repeatedly, and the chat prints a notice.
- A bounded summary of dropped turns is kept in the system message. The user's problem is the first
  user message; when its turn is dropped, or after `/reset`, the problem is added to the system
  message so it is never lost.
- Budget for the conversation = 75% of `num_ctx` minus the system message and reserved space for the
  problem note and dropped-turn summary; the rest is room for the answer.
- A single message too big to ever fit is refused. If one question plus its tool results cannot
  fit even after compaction, the question is dropped with a message ("ask a narrower question, or
  /reset").
- `/info` shows the context size Ollama is really running with (from `/api/ps`) and the tools on.

## 9. Real measurements

### Ubuntu desktop, 2026-11-11 (step 3, before tools)

| model | speed | first load | notes |
|---|---|---|---|
| Qwen3.5 2B | 18.8 - 20.4 tokens/s | 15.1 s | ignored the OS: gave Windows/PowerShell steps and an invented cmdlet (`get-diagnostics`) |
| Qwen3.5 4B (selector's `auto` choice) | 10.4 - 11.3 tokens/s | 63.0 s | used the PC facts (Ubuntu, low free disk), gave sensible Linux commands |

- Not recorded: whether the GPU was used (`ollama ps` shows the CPU/GPU split), and the profiler
  output for that machine, so the speeds cannot yet be tied to hardware.
- After the step-3 fixes the owner reported: it analyzes the issue well and asks the user to run
  commands. The echo line, Markdown and 2B-on-Linux fixes were not reported individually.

### Earlier prototype run (environment not re-verified in this workspace)

- An earlier prototype run was recorded before Phase 1. Its exact machine, model tier and tool
  sequence cannot be verified from this workspace, so it is **not** counted in the Phase 1
  matrix.
- That prototype was designed to unload and remove the downloaded model on exit. **Phase 1
  changed this policy**: the current build never deletes a cached model and only unloads with
  `--unload`.

### Phase 1 real Linux smoke runs, 2026-12-04

- Host: Ubuntu 24.04.4 LTS, kernel 7.0.0-29-generic, Python 3.12.3, Ollama 0.32.14,
  4 x NVIDIA GTX 1080 Ti (11 GB each), 47 GB RAM.
- `python3 -m pcaid.selector --table` chose the 9B tier from the real profile.
- With the already-cached `qwen3:8b`: a plain chat answered `OK`; a read-only session called
  `check_disk_space` once and reported 141 GB free; `--unload` removed the model from memory
  while `ollama list` still showed it on disk.
- An approved change, the 2B/0.8B tiers, Windows, macOS, AMD/Intel GPUs and Python
  3.13/3.14/3.15 were **not** run.

### Post-Phase-3 real OOM investigation, 2026-12-16

- A real default run (`python3 -m pcaid "my laptop has been very slow since
  yesterday"`, Ollama 0.32.14, 4 x 11 GB GTX 1080 Ti, ~10.9 GB free on the
  selected card) chose `qwen3.5:9b`, completed `check_recent_errors`,
  `check_memory_and_programs`, `check_startup_programs` and
  `check_cpu_performance`, then aborted mid-answer with
  `CUDA error: out of memory` at 3,635 tokens (inside the 8,192-token context).
- Ollama's log showed the model's normal buffers plus a 4,657.81 MiB CUDA
  compute reserve for the 1472 x 1472 multimodal-projector warmup. pcaid's old
  estimate was ~8.8 GB, below the effective GPU footprint on the 11 GB card.
- `/api/show` reports `projector_info`/`vision` for `qwen3.5:9b`; the Ollama
  registry manifests for all four Qwen3.5 tiers include a projector layer.
  `models.json` and `spec_from_ollama` now add a conservative 2.5 GB GPU-only
  vision allowance because the existing weight/runtime estimates already
  overstate the loaded model by roughly 2 GB.
- With the corrected estimate the real profile's `auto` choice is `qwen3.5:4b`
  (GPU about 7.8 GB of 10.9 GB available); 9B's GPU estimate (~11.25 GB) does
  not fit. `--heavy` can still choose 9B via its CPU fallback on a 47 GB RAM
  machine; a real post-fix run was not performed and no host Ollama
  configuration was changed.

### Phase 1 automated validation, 2026-12-04

- Ubuntu 24.04.4, Python 3.12.3: `python3 -m unittest discover -s tests -v` → all tests pass.
  See `docs/PHASE1_VALIDATION.md` for the exact count.
- Real hardware validation for Windows 11, macOS, AMD/Intel and Python 3.13/3.14/3.15
  was **not performed** in this environment. The exact commands and the PASS/FAIL/NOT TESTED
  matrix are in `docs/PHASE1_VALIDATION.md`.

### Phase 2 real Linux validation, 2026-12-04

- Host as above (Ubuntu 24.04.4, Python 3.12.3, Ollama 0.32.14, `qwen3:8b`).
- All 13 Phase 2 diagnostic tools ran through the real toolbox. CPU, storage,
  layered network, services, thermal and printer checks returned real values;
  battery correctly returned `not_applicable` on the desktop; missing SMART data
  was a warning, not a fake healthy result.
- A report built from those 13 real results validated with no schema errors,
  produced one finding and rendered in both employee and technician form.
- `--mode technician` without a policy produced detailed read-only diagnostics
  and printed that modifications were disabled.
- `/report save` wrote an owner-only report. `/export-report` cancelled without
  consent; a confirmed `export-report` wrote a `0600` bundle with a valid
  manifest and SHA-256 hashes.
- A real approved `clear_temp_files` change deleted two controlled 1 MiB temp
  files. Independent before/after measurement reported `VERIFIED_SUCCESS` with a
  2 MiB free-space increase. The report outcome was
  `ISSUE_PARTIALLY_RESOLVED` because no diagnostic baseline check had run.
- Real `flush_dns_cache` verification, real print-service verification, a real
  protected technician policy, Windows 11, macOS and Python 3.13/3.14/3.15 were
  **not run**. See `docs/PHASE2_VALIDATION.md` for the matrix and commands.

### Phase 3 automated and Linux validation, 2026-12-08

- Full suite: **405 tests pass**, 1 skipped only in the GUI-enabled run
  (the missing-PySide6 fallback test). The core-only run also passes 405 tests
  with 25 skips (9 desktop, 16 signed-catalog) because PySide6/cryptography are
  optional extras. 62 tests are new Phase 3 tests across history, catalog/
  distribution, shared services, the desktop and storage/policy hardening.
- Desktop: PySide6 6.12.1 on the Qt offscreen platform constructed and navigated
  all six pages, opened a temporary history report without diagnostics, applied
  date filters, displayed administrator retention state and GGUF byte progress,
  blocked installation under a preinstallation policy, and kept ask/approval
  defaults safe. A real interactive X11/Wayland session was not exercised.
- Frozen builds: PyInstaller 6.22.3 produced `dist/pcaid` (38 MB),
  `dist/pcaid-gui` (232 MB) and `dist/pcaid-model-admin` (38 MB). CLI/admin
  `--help` exited 0; CLI/admin bundles exclude PySide6 and `--gui` reports the
  optional dependency; the GUI stayed running under the offscreen platform.
- Debian: `build-deb.sh` produced an 89 MB
  `pcaid_0.6.0_amd64_UNSIGNED.deb` using the real `dpkg-deb` binary (extracted
  from the Arch `dpkg` package because the host is Arch). `dpkg-deb` inspection
  confirmed `Recommends: ollama`, no Ollama/model inside, wrappers in
  `/usr/bin`, and no deletion actions in `postrm`. It was not system-installed.
- Arch: `makepkg` built `pcaid-0.6.0-1-x86_64.pkg.tar.zst` locally; extracted
  Python sources ran. It was not system-installed.
- Catalog trust: disposable Ed25519 keygen → build → sign → verify succeeded;
  editing the catalog after signing produced
  `VERIFICATION FAILED: the model catalog signature is invalid`.
- History/storage: tampered index records cannot escape the report folder,
  report IDs used as filenames are path-safe, POSIX storage is `0700/0600`, and
  an optional administrator history policy validates ownership/permissions and
  fails closed.
- Not run: Windows MSIX, macOS app/pkg/dmg, production signing/notarization,
  real protected model policy under `/etc` or `%PROGRAMDATA%`, real registry
  digest pulls, real GGUF `ollama create`/backup/restore, Arch `makepkg`,
  installer install/uninstall on disposable VMs, real desktop interaction and
  Python 3.13/3.14/3.15. See `docs/PHASE3_VALIDATION.md`.

### Post-Phase-3 context, desktop and OOM fixes, 2026-12-16

- Linux workspace, Python 3.12.3, PySide6 6.12.1, cryptography 51.0.1:
  full suite **428 tests pass**, 1 skipped (the missing-PySide6 fallback test);
  the system interpreter without PySide6 passes 428 tests with 21 skipped
  (14 desktop + 7 thinking-regression GUI tests; cryptography was present).
  Fifteen tests were added across the 2026-12-16 updates: four for context
  compaction/summaries, one for theme stylesheet coverage, seven for GPU
  vision preflight/OOM classification, logging, rollback and desktop recovery,
  and three for Linux Qt startup preflight (missing display, missing X11
  packages and offscreen/Wayland exemptions).
- Context: older verbose tool results and long older answers are compacted
  before whole turns are dropped; earlier verbose tool results inside the
  current question are compacted too while the freshest result stays intact;
  dropped turns leave a bounded summary in the system prompt. Verified with the
  fake Ollama server and unit tests; no real Ollama timing run was performed.
- Desktop: `apply_theme` now renders one shared QSS for system/light/dark
  palettes with hero/card/status-banner hierarchy and explicit text labels plus
  colour for check states. Offscreen theme-application tests pass; a real
  interactive X11/Wayland desktop was not exercised.
- OOM/vision: the selector adds a GPU-only vision-projector allowance, detects
  vision tags through `/api/show`, and no longer recommends or auto-selects 9B
  on the 11 GB profile. CLI/GUI distinguish OOM from GPU faults, print
  actionable recovery advice, log `chat_error`, roll back the failed turn and
  keep the session usable. A real post-fix run was not performed.
- Linux desktop startup: on Ubuntu 24.04 the host lacked `libxcb-cursor0`, so
  Qt aborted before Python could report the problem. `pcaid-gui` now checks
  for a display and the Qt X11 runtime libraries before creating
  `QApplication`, and prints the exact `apt`/`dnf`/`pacman` command (or a
  Wayland alternative) with exit code 1. The real host command printed the
  package instructions cleanly; `python3 -m pcaid-gui` is documented as
  invalid because the console script has a hyphen. No real interactive
  desktop was exercised.

## 10. Open questions and known limitations

- **The full tool loop has run once with a real model on Linux, but not broadly yet.** It worked
  on the mid-sized tier. Next: does Qwen3.5 2B/0.8B call tools correctly with this list; does it
  stop after enough checks; does `ask_user` get used for real decisions; does an approved change
  work; are answers better than step 3's "please run this command"; does it respect the permission
  prompts. Also run `evals/run_evals.py` as a batch and record the transcripts.
- **Windows and macOS checks are only tested with canned command output.** Run each on the
  Windows laptop and a Mac: `pcaid --show-tool-output "..."` or call the functions directly.
  The end-to-end test runs `check_disk_space` for real on whatever machine runs the tests.
- **The three change tools have never run for real on Windows or macOS.** Test on a disposable
  machine or VM, especially `clear_temp_files` (it only deletes files older than N days in the
  user temp folder).
- `tool_name` on tool-result messages follows Ollama's guides but is not in the published
  OpenAPI spec. If an Ollama version rejects it, remove that field in `session.py`.
- **Phase 2 is Linux-validated, not cross-platform-validated.** Windows 11 and
  macOS collectors are canned-output tested only. SMART, thermal, fan, battery
  and service data vary by hardware and privilege; missing data is reported as
  unavailable, never as healthy.
- **Phase 3 is Linux-validated, not cross-platform-validated.** Windows MSIX and
  macOS `.app`/`.pkg`/`.dmg` scripts were reviewed but not executed on Linux.
  Production signing, MSIX trust, Developer ID signing and notarization were not
  run. Unsigned artifacts are labeled `UNSIGNED` and must not be published as
  release builds.
- **Desktop behavior was smoke-tested offscreen only.** Real window managers,
  multi-monitor, accessibility, high-DPI and packaged desktop installs are not
  verified. PySide6 is optional; the terminal package must stay usable without
  it.
- **Managed model distribution was tested with fake Ollama and fake artifacts.**
  A real production registry digest pull, real GGUF `ollama create`, and real
  backup/restore were not run. Placeholder example digests intentionally fail.
- **A real protected model policy was not installed under `/etc/pcaid` or
  `%PROGRAMDATA%\pcaid`.** Tests use temporary directories and environment
  overrides; Windows ACL checks are best-effort and unverified on a real domain
  machine.
- **The Arch PKGBUILD is a community source path**, not part of the automated
  release workflow, and was not built with `makepkg`.
- **History is a per-user local cache.** `index.json` is rebuildable and no more
  private than the report folder. It is not centrally indexed and nothing is
  uploaded.
- **The Ed25519 private key is a file on the signing machine.** HSM or signing
  service integration is out of scope; the private key must never be on an
  endpoint or in the repository.
- **Technician mode is fail-closed.** The policy must be in a protected
  administrator-controlled location and pass schema, ownership and write-
  permission checks. A real administrator-installed policy was not tested on
  this host. A CLI flag or user name alone never grants modifications.
- **`restart_print_spooler` cannot execute inside pcaid.** It is `privileged`
  and refused by design; the verification comparison is unit-tested only.
- **Verification is not a guarantee that the original problem is fixed.** It
  proves that the action changed the measured condition. Reports are snapshots
  from a short, bounded window.
- **Support-bundle redaction is a safety net, not a guarantee.** The preview and
  explicit consent remain the primary control; the archive is never uploaded.
- **`check_network_layers` uses fixed application-chosen probes only.** It does
  not scan ports, hosts or the local network.
- Tool-call quality of the small models is unknown. Both small tiers get the same tool list;
  they could be given fewer tools.
- No per-program CPU list; only load average (Linux/macOS). Windows has no CPU figure.
- `check_recent_errors`: a normal Linux user may not be allowed to read the system journal;
  macOS `log show` is slow, so it looks back at most 6 hours.
- Tool output can contain prompt-injection text. All tools are read-only or user-approved,
  which limits the damage, but this needs care before adding more change tools.
- `python3` 3.12+ must be installed for a source install (stable releases).
  Phase 3 native packages bundle Python with PyInstaller, but only the Linux
  bundle was built here. Only 3.12.3 was available locally; 3.13, 3.14 and 3.15
  are **not tested**.
- Desktop installs need the optional PySide6 package. On Linux, Qt's X11
  plugin also needs host X11/EGL libraries such as `libxcb-cursor0` (the
  `.deb` declares them; source/pip installs must install them, and
  `pcaid-gui` prints the exact command before Qt starts if one is missing).
  Packaged builds include PySide6; the core and terminal never import it.
- `runtime.sweep_orphans` only removes stale *session records*. It never deletes
  or unloads a model. A live PID wins, but the registry also stores a process
  start time: a reused PID with a different start time is treated as stale on
  Linux and Windows. The Windows branch uses `OpenProcess`/`GetExitCodeProcess`;
  `os.kill(pid, 0)` is never used there because Python would call
  `TerminateProcess` instead of checking liveness.
- Models are downloaded and stored by Ollama and are never removed by pcaid. The
  old `active.json` crash marker is cleaned up without deleting anything. If the
  state folder is unavailable, the session still runs but cannot tell other
  pcaid processes it is using a model.
- `--unload` only sees other pcaid sessions. The Ollama app, editor plugins or a
  manual `ollama run` can also be using the model; pcaid cannot detect that and
  may unload it from under them. Leave `--unload` off on a shared machine.
- With multiple GPUs the selector uses the largest single card, not the sum. It
  is conservative; Ollama may split a model across cards.
- The Qwen3.5 tier tags in `models.json` were not in this host's model store.
  `--model` with an installed tag now gets an Ollama-metadata preflight.
- No automatic Ollama install/start. The client only talks to `127.0.0.1` and ignores proxies.
- Profiler verified on real Ubuntu 24.04.4 in this workspace. Earlier Windows 11/Arch notes
  cannot be re-verified here. **macOS is still untested on a real Mac** (canned-output tests
  only). Phase 1 changes to cgroup, Windows memory and free-VRAM probing are **not tested on
  those real machines**.
- Windows WMI caps GPU memory at 4 GB, so a discrete AMD card shows "VRAM unknown". Exact VRAM
  comes only from `nvidia-smi`.
- The profiler's network probe is a direct TCP connection; behind an HTTP-only proxy it reports
  "no". The selector therefore only warns.
- macOS available RAM is an estimate (free + inactive + speculative pages).
- Not collected: CPU instruction set (AVX2 etc.), GPU on Linux without `lspci`.
- Selector uses currently *available* RAM, so a busy PC gets a smaller model.
- Qwen3.5 supports thinking. The client checks `/api/show` at runtime and only sends
  `think: false` if the model allows switching it off.
- Ollama compatibility: pcaid reads `/api/version` and requires 0.6.4+ for capability
  reporting. Older versions fall back to advice-only with a warning. This is fake-server
  tested; real old-version testing is **not done**.
- Ollama's `prompt_eval_count` may only count uncached tokens, so the context figure in the
  stats line uses our own estimate.
- The system prompt is still a first draft. Tune its wording after seeing more real answers.
- The weak-PC fallback ladder (runbooks, LAN model, USB model) is still only advice in the
  error message, not implemented.
- No tested code signing. Windows SmartScreen / macOS Gatekeeper will warn for
  unsigned development artifacts; real organisation credentials were not
  available. No VM matrix and no real Mac.
- A source install still needs Python on the client PC. Phase 3 native packages
  bundle Python, but only the Linux bundle was built here.
- `models.json` is package data in `pyproject.toml`; verify it ships in a built wheel.
- Name `pcaid` is a placeholder. Model license needs confirmation before distribution.

## 11. Permission and lifecycle model (implemented)

### Permissions

- Classes are attached to tools, never to model tiers:
  - `read_only` runs automatically and changes nothing;
  - `approval_required` shows action, scope, detail, warning and undo, then waits
    for an explicit `y`;
  - `privileged` is refused because pcaid never elevates. The user is told what
    to run manually if they understand it;
  - `blocked` is refused outright and cannot be unlocked.
- Read-only is the default. `--allow-changes` offers change tools;
  `--no-changes` always wins, even if both flags are present.
- No answer/EOF/approval error means no. The model is told a declined change must
  not be retried.
- All four tiers get identical treatment. `can_write_commands` was removed.
- `clear_temp_files` uses `os.scandir` without following links, checks that each
  candidate is a regular file, re-checks device/inode, and on POSIX walks the
  parent components with `O_NOFOLLOW` before unlinking through a directory
  descriptor. It never deletes a symlink, a directory, the temp root, the home
  folder, or a filesystem root. Empty subfolders are removed only after files.
- `flush_dns_cache` and `clear_temp_files` are `approval_required`;
  `restart_print_spooler` is `privileged` and refused.

### Lifecycle

- Models are cached on disk permanently. pcaid never calls Ollama's delete API.
- `~/.pcaid/state/sessions.json` records live sessions (random id, tag, PID,
  start time) under an OS advisory lock (`flock` on POSIX, `msvcrt.locking` on
  Windows). Stale records are removed; models are left alone.
- The old `active.json` marker is removed without deleting a model.
- Exit leaves the model loaded by default. `--unload` frees it, unless another
  live pcaid session uses the same tag. `--keep` and `--keep-loaded` are
  deprecated no-ops.
- Logs: `~/.pcaid/logs/session-<date>-<time>.log` and `.jsonl`, created with
  `0600` in a `0700` folder, sanitized, with prompts/full results omitted or
  truncated. Old pcaid session logs are removed after 30 days by default
  (`--log-retention-days`).

## 12. Log (newest first)

- **2026-12-16 (Linux desktop startup preflight)**: `pcaid-gui` on the Ubuntu
  24.04 host aborted with Qt's xcb platform plugin error because
  `libxcb-cursor0` was missing, after `pip install -e ".[gui]"` had succeeded
  and `python3 -m pcaid-gui` had failed as a non-module name. `gui.py` now
  checks, before `QApplication`, for a graphical display and the Linux Qt X11
  runtime libraries (`libxcb-cursor`, `libxkbcommon-x11`, libGL, libEGL,
  libdbus-1, libfontconfig). Missing libraries or a missing display print
  distro-specific install commands, a Wayland option and the terminal
  alternative, then exit 1 instead of aborting. `--help` and `--version` still
  work without a display. README and the user guide now use `python3 -m pip`
  on Linux, show the venv flow, list the Linux system packages and warn that
  `python3 -m pcaid-gui` is not valid. Added 3 Linux startup tests. Full suite:
  **428 tests pass** (1 skipped with extras; 21 skipped without PySide6 with
  cryptography present). The host's missing package was not installed in this
  session and no real window was opened.
- **2026-12-16 (CUDA OOM preflight and recovery)**: Investigated a real
  multi-tool `qwen3.5:9b` run that failed mid-answer with `CUDA error: out of
  memory` on an 11 GB GTX 1080 Ti. Ollama 0.32.14 reserved a 4,657.81 MiB CUDA
  compute buffer for the multimodal projector warmup on top of the model; the
  old estimate (~8.8 GB) was too optimistic. `models.json` now carries a
  GPU-only `gpu_runtime_overhead_gb` (2.5 GB) for all four Qwen3.5 vision
  tiers, `spec_from_ollama` applies it to custom vision tags detected through
  `projector_info`/`capabilities`, and `estimate_memory` adds it only in GPU
  mode. On the real 11 GB profile `auto` now selects 4B instead of 9B.
  `ollama_client.py` classifies OOM separately from GPU faults and provides
  recovery guidance; CLI and GUI print that guidance, log `chat_error`, roll
  back the failed turn via the existing session snapshot and keep earlier
  answers. `pcaid.selector` also accepts `--explain` as an alias for `--table`.
  Added/updated tests for the 11 GB profile, CPU-mode overhead exclusion,
  custom vision-tag overhead, OOM classification/hints, failed-load/mid-turn
  logging, failed-turn rollback and GUI session recovery. Full suite: **425
  tests pass** (1 skipped with extras; 18 skipped without PySide6 with
  cryptography present). Host Ollama config was not changed; no real post-fix
  model run was performed.
- **2026-12-16 (Context exhaustion and desktop polish)**: Fixed long sessions
  filling the model context in both CLI and GUI. `session.py` now compacts
  verbose older tool results to their summary/status/warnings and shortens long
  older answers when the budget is tight, including earlier tool results inside
  the current question while keeping the freshest result complete. If whole
  turns must still be dropped, a bounded summary of dropped turns is kept in the
  system prompt alongside the original-problem note. The history budget reserves
  room for that summary so it remains stable during a conversation, and
  failed/cancelled turns restore the summary state with the history snapshot.
  `gui.py` gained one shared Fusion stylesheet for system/light/dark themes,
  consistent card/hero/status-banner hierarchy, left-aligned category buttons,
  clearer table/header spacing and bold text status labels with accessible
  colours. README gained explicit terminal and desktop run commands, including
  source-checkout forms. Tests added for tool-result compaction, dropped-turn
  summaries, in-turn compaction and all-theme stylesheets. Full suite: **418
  tests pass** (1 skipped with extras; 17 skipped without PySide6 with
  cryptography present). Validated on Linux with Python 3.12.3; no real
  interactive desktop or real-Ollama timing run was performed.
- **2026-12-08 (GUI thinking-output fix)**: Fixed the desktop diagnosis panel
  showing raw thinking-channel chunks as `[thinking] ...` words. `gui.py` now
  keeps stream channels separate: thinking only updates a neutral
  `Analyzing...` status, normal assistant content is still streamed verbatim,
  and tool/progress/completion events keep their existing signals. Model
  reasoning is not disabled. Raw thinking was already excluded from the
  session's stored answer; new regression tests confirm it also stays out of
  saved reports, history and support bundles. Added `tests/test_gui_thinking.py`
  (8 tests: multiple thinking chunks, normal content, mixed sequence, tool
  calls, popup questions, completion, cancelled sessions and persistence) using
  deterministic fake streams and the fake Ollama server. Full suite: **413
  tests pass** (1 PySide6-only skip in the GUI run; 16 optional-dependency skips
  in the core-only run). Real local Ollama check with `qwen3.5:9b`: 672
  thinking chunks arrived and were hidden; the readable answer streamed with no
  `[thinking]` prefix and the session completed normally.
- **2026-12-08 (Phase 3)**: Completed the guided desktop application, report
  history, native packaging and IT-managed model distribution. New modules:
  `services.py` (one engine for CLI and GUI), `gui.py` (optional PySide6, six
  pages, background worker, real tool progress, ask/approval dialogs, safe stop),
  `history.py` (rebuildable `index.json`, search/filter/view/export/delete/
  clear/retention over the existing report store), `model_catalog.py` (Ed25519
  signed catalogs, protected policy, key rotation/revocation/expiry, rollback,
  required licence/attribution), `model_distribution.py` (approved registry
  digest pulls, GGUF SHA-256 + Modelfile import, resource/platform preflight,
  backup/restore, no automatic deletion), `model_admin.py` (IT CLI) and
  `user_settings.py`. `chat.py` gained `--gui` and managed-catalog model
  selection; the shared engine fails closed on an invalid policy.
  Hardening added `secure_storage.py` (owner-only atomic writes and Windows ACL
  best effort), `history_policy.py` (protected administrator retention policy),
  path-safe report IDs, untrusted-index containment, exact digest/SHA-256 and
  safe tag/ID catalog validation, `verify-artifact`, GUI date filters,
  administrator retention display, GGUF byte progress, and
  `packaging/release_manifest.py` / `build-apt-repo.sh`.
  Packaging: PyInstaller spec/build, Debian, Windows MSIX, macOS app/pkg/dmg,
  Arch PKGBUILD, icon, CI workflow, example catalog/policy and IT guide. Signing
  uses real credentials only; unsigned artifacts are labeled `UNSIGNED`.
  Validation: 405 tests pass (62 new), frozen CLI/GUI/model-admin built, an
  89 MB Debian package assembled and inspected with real `dpkg-deb`, the Arch
  package built with `makepkg`, desktop smoke-tested offscreen, Ed25519
  keygen/build/sign/verify passed and tampered data was rejected.
  Windows, macOS, production signing/notarization, real desktop interaction,
  real managed-model downloads, a real protected policy, system install/
  uninstall cycles and Python 3.13/3.15 remain NOT TESTED/BLOCKED; see
  `docs/PHASE3_VALIDATION.md`.
- **2026-12-04 (Phase 2)**: Added expanded diagnostics, structured reports,
  post-fix verification, support-bundle export and employee/technician modes.
  New modules: `diagnostics.py`, `reports.py`, `verification.py`,
  `support_bundle.py`, `modes.py`; extended `toolbox.py`, `session.py`,
  `actions.py`, `prompts.py`, `chat.py`, `ui.py`. Diagnostics now have a central
  registry (category, OS, permission, argument schema, timeout, output limit,
  privacy, availability, failure behaviour). Reports use schema `1.0` and keep
  measured evidence separate from model interpretation; invalid model JSON is
  rejected. Verification maps `flush_dns_cache`, `clear_temp_files` and
  `restart_print_spooler` to fixed read-only probes with six statuses. Support
  bundles have a manifest, SHA-256 hashes, a redaction preview, explicit consent,
  fixed safe names and `0600` permissions. Technician mode requires a protected
  policy and fails closed; a flag alone never grants modifications. Real Linux
  validation covered all 13 diagnostic tools, a validated report, employee and
  unauthorized-technician modes, report save, bundle export and a real approved
  `clear_temp_files` change with `VERIFIED_SUCCESS` (2 MiB measured increase).
  The suite is now 343 tests. Windows 11, macOS, a real protected policy, real
  DNS/print verification and Python 3.13/3.14/3.15 remain NOT TESTED; see
  `docs/PHASE2_VALIDATION.md`.
- **2026-12-04 (GPU fault during validation)**: The default `pcaid` run
  downloaded `qwen3.5:9b` and then failed to load it. The kernel log showed
  Xid 31/32/8 on GPU 1 (PCI `04:00.0`, Gigabyte 1080 Ti); a direct CUDA probe
  confirmed GPU 0 works while devices 1-3 return "busy or unavailable". This
  is a hardware/driver fault, not a pcaid defect. A temporary Ollama server
  with `CUDA_VISIBLE_DEVICES=0` loaded both 8B and 9B successfully, so the
  healthy card is a usable workaround. Added a concise GPU-fault hint to the
  model-load error path (checks `nvidia-smi` / `journalctl -k | grep -i xid`
  and suggests `CUDA_VISIBLE_DEVICES=0`). Updated the validation matrix and
  README to record the fault honestly.
- **2026-12-04**: Phase 1 completion and real Linux smoke validation.
  Finished the audit fixes: `clear_temp_files` now executes exactly the
  previewed targets (no post-approval rescan), filters by file ownership, and
  reports count/size/scope; the selector computes the KV cache from
  architecture fields and warns on a clamped `--ctx`; unlisted `--model` tags
  get a preflight from Ollama metadata; check-and-download is serialized per
  model; the session registry stores process start times to detect PID reuse
  and uses owner-only files; sanitizer handling for `/root`, version-like
  dotted numbers and common OS names; Ollama replies are parsed defensively.
  Real Linux runs (Ubuntu 24.04.4, Python 3.12.3, Ollama 0.32.14, 4 x GTX
  1080 Ti) covered a plain chat, a real `check_disk_space` call and `--unload`.
  All automated tests pass. Windows, macOS, AMD/Intel and Python
  3.13/3.14/3.15 remain NOT TESTED; see `docs/PHASE1_VALIDATION.md`.
- **2026-12-03**: Phase 1 technical hardening. New memory estimator and
  schema-v3 `models.json`; persistent model cache with no deletion and an
  advisory-locked session registry; `--unload` plus deprecated `--keep` /
  `--keep-loaded`; four permission classes with read-only default,
  `--allow-changes`, `--no-changes` precedence and privileged refusal; TOCTOU-
  and symlink-safe temp cleanup; no-shell subprocess execution; Python 3.12+
  guard and installers; Ollama version/capability checks; expanded privacy
  sanitizer (Windows/macOS/UNC paths, IPv6, e-mail, secrets); owner-only logs
  with retention. Automated tests passed; real hardware validation was not
  possible in the original environment.
- **2026-12-03**: Wrote `explanation.md`, a plain-language guide for users and support staff.
  It covers what each feature does, how to install and run it, every command-line flag, the
  background profiler checks (per OS), the AI-facing tools (including the three change tools),
  the full failure/fallback table, privacy, the files the program creates, tests and evals, and
  the hardware-to-model selection rules with worked examples. Also updated `README.md` status
  after the owner's confirmed Linux run (download, tools, Ctrl+C unload/delete) and added the
  guide to the project layout. `PROJECT.md` status, measurements and open questions now record
  that run. No code changed; tests re-run after the docs pass.
- **2026-12-03**: Complete build from scratch at the workspace root. New package modules:
  `privacy.py`, `toolbox.py`, `checks.py`, `actions.py`, `permissions.py`, `logbook.py`,
  `runtime.py`, `ui.py`, `__main__.py`; rewritten `profiler.py`, `selector.py`,
  `ollama_client.py`, `prompts.py`, `session.py`, `chat.py`; new `models.json` schema
  (`can_write_commands`, `supports_tools`; both later removed/replaced in Phase 1). New tests
  for every module and a fake Ollama that streams text, tool calls and pulls. 211 tests passed
  at that time. Added
  `README.md`, `pyproject.toml`, `install/install.sh`, `install/install.ps1`, and
  `evals/cases.json` (28 issues) + `evals/run_evals.py`. Final review fixed three latent bugs:
  the Windows PID check would have terminated a process (now uses the Windows API), a second
  run could delete the model used by a long-running first run (a live PID now always wins),
  and a failed model delete now leaves the cleanup marker for the next run. Also closed leaked
  HTTP error responses and log handles (ResourceWarnings). Real checks were reported on Linux;
  the recorded Arch Linux environment cannot be re-verified here. Windows/macOS and the
  real-model flow still need a real machine.
- **2026-11-13**: Step 4 written in the earlier `PCAID/` tree. New: `toolbox.py`, `checks.py`,
  tests. Changed: Ollama client, session, prompts, selector, chat, fake server. 161 tests.
  All six checks ran on Linux; Windows/macOS canned output only. Not run with a real model.
- **2026-11-13**: Step 3 re-tested by the owner after the fixes: the model analyzes the issue well and
  asks the user to run commands. Step 3 marked done.
- **2026-11-11**: Step 3 fixes after the first real run (OS/shell line, plain text, problem not repeated
  in the system prompt, preload message, Linux version printed once). 72 tests.
- **2026-11-11**: Step 3 first real run on an Ubuntu desktop with Qwen3.5 2B and 4B (section 9).
- **2026-11-11**: Step 3 written (Ollama client, prompts, session, chat). 60 tests.
- **2026-11-09**: Step 2 done (selector, `models.json`). 21 tests.
- **2026-11-09**: Step 1 verified on real Windows 11 (Ryzen 7 5800H, 15.3 GB RAM, RX 6600M).
- **2026-11-09**: Step 1 done (profiler). Project created. 61 tests.
