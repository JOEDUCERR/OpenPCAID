# PROJECT.md: pcaid (working name)

_Last updated: 2026-12-03_

> Update rule: this file is updated at the end of **every** completed piece of work
> (new file, change, test result, decision). Newest log entry goes first.
> Step markers: `[x]` done and checked, `[~]` written and tested with fakes but waiting for a
> real-world check, `[ ]` not started.

## 1. What this is

A terminal tool for troubleshooting a PC with a single command, for example
`pcaid "<issue explained>"`. It pulls a local AI model onto the client's PC,
diagnoses the issue (and fixes it where safe), asks the user to choose from options
when it needs more information, and removes the model once the issue is solved.
Everything runs locally for client privacy. It is intended to replace physical
desktop-support visits for problems a standard user could not fix without a lot of
IT experience.

## 2. Requirements (from the owner)

- Runs on Windows, macOS and at least Ubuntu.
- Fully local: the model runs on the client PC.
- Single-command start, entirely in the terminal, opencode / Claude Code style UI.
- If the model needs more info, it presents a set of options to the user.
- Ephemeral: the model is removed as soon as the issue is solved.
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
| Python 3.9+ | Done (code is 3.9-compatible; CI has not run 3.9 yet) |
| No host name, user name, serials, IP/MAC or file paths collected or shown to the model | Done |
| Ollama client talks only to this PC and ignores system proxy settings | Done |
| Context window is always set explicitly (`num_ctx`); default 8192 | Done; value Proposed (tune) |
| System message = rules + OS/shell + PC facts; sent every time, never trimmed | Done |
| The problem is the first user message; added to the system message once trimmed or after `/reset` | Done |
| History is whole turns; oldest turns dropped first; budget 75% of `num_ctx` | Done |
| Token counts are estimates (characters / 3, pessimistic) | Done |
| Prompt states the OS and shell, forbids other systems' tools, asks for plain text | Done |
| Thinking is switched off by default when the model allows it; `--think on` enables it | Done (real-model check pending) |
| Chat is a plain `input()`/`print()` loop; a richer TUI is step 6 | Done for the plain UI; richer TUI not built |
| Ctrl+C during an answer stops it and drops that whole turn; at the prompt it quits | Done |
| On exit the model is unloaded from memory | Done |
| `--model TAG` bypasses the selector | Done |
| **The model never gets a shell.** Only named, read-only tools plus three approved changes | Done |
| Tool arguments are validated against a small JSON-schema subset before anything runs | Done |
| A tool can never crash the chat; every failure becomes an `Error: ...` result | Done |
| Tool results are capped at 1,500 characters and sanitized | Done |
| At most 6 tool calls per question; then the tool list is withheld | Done; value Proposed |
| `ask_user(question, 2-4 options)` is a tool; the user may also type an answer | Done |
| The user sees `[checking: ...]`; raw output only with `--show-tool-output` | Done |
| `--no-tools` gives plain chat; a model without tool support falls back automatically | Done |
| Small tiers may not propose changes (`can_write_commands: false`) | Done; revisit |
| Medium/large tiers may propose changes; every change needs an explicit yes | Done |
| Destructive actions (format, delete system files, registry/partition edits) are blocked and not implemented | Done |
| Every tool call and permission decision is logged (sanitized) | Done |
| Crash-safe cleanup removes a model downloaded by an interrupted run; never removes a pre-existing model | Done |
| `--keep` leaves the model on disk; `--keep-loaded` leaves it in memory | Done |
| Automatic model download through the local Ollama API | Done |
| Only fake-server tests so far; real model, Windows and macOS checks still needed | Known gap |
| Weak-PC fallback ladder: no-AI runbooks, tiny model, remote model on LAN, offline model from USB | Proposed (only `--light` / `--model` advice exists) |
| Prototype on Ollama behind a runtime interface; later swap to llama.cpp in a temp folder | Proposed |

## 4. Build plan

- [x] 1. Profiler: hardware/software facts as compact JSON + short text summary
- [x] 2. Model selector: pure function (profile + preference -> model or none), config-driven
- [x] 3. Chat loop. Ran on real Ollama (Ubuntu); analysis is good, it asks the user to run commands (expected before tools)
- [~] 4. Read-only tools + tool-calling loop + ask_user menu. The real model called the read-only checks successfully on Linux and found the cause of a slowdown. `ask_user` and the 2B/0.8B tool quality have not been seen in a real run; Windows and macOS checks are still canned-output only
- [~] 5. Permission layer + command log + changing tools (DNS cache, temp files, print service). Tested with fakes and in temporary folders; real Windows/macOS runs and a real approved change pending
- [~] 6. Terminal UI: streaming output and plain option menus are done. Live status, arrow-key menus and a full-screen layout are not
- [~] 7. Lifecycle: download, unload, crash-safe cleanup, `--keep`, orphan sweep. Real download, unload and deletion confirmed on Linux (2026-12-03); the crash sweep is still fake-server tested
- [~] 8. Packaging: `pyproject.toml`, Linux/macOS and Windows installers. No code signing, no VM matrix, no real Mac test
- [~] 9. Evaluation set: 28 realistic issues + a runner. Written; not yet run as a batch against a real model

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
  models.json        # step 2: model tiers, thresholds, can_write_commands
  ollama_client.py   # step 3: local Ollama (chat, tools, pull, delete, unload)
  prompts.py         # step 3/4: tools, plain and small-model prompts
  session.py         # step 3/4: turns, context budget, tool loop
  toolbox.py         # step 4: tool specs, validation, output cap
  checks.py          # step 4: read-only checks per OS + ask_user
  actions.py         # step 5: DNS cache, temp files, print service
  permissions.py     # step 5: read/write/blocked policy
  logbook.py         # step 5: readable + JSONL log
  privacy.py         # redact names, paths, addresses
  runtime.py         # step 7: download, unload, delete, orphan sweep
  ui.py              # plain terminal menu/confirm helpers
  chat.py            # the terminal program
tests/
  fake_ollama.py     # fake server (not part of the product)
  test_profiler.py, test_selector.py, test_ollama_client.py, test_session.py,
  test_chat.py, test_toolbox.py, test_checks.py, test_actions.py,
  test_permissions.py, test_runtime.py, test_privacy.py, test_ui.py
evals/
  cases.json         # 28 realistic issues
  run_evals.py       # real-model harness
install/
  install.sh, install.ps1
```

Commands (from the project root):

- `python -m pcaid "describe the problem"` (or `python -m pcaid.chat`)
  - `--light` / `--heavy`, `--model TAG`, `--ctx N`, `--think on`,
    `--no-tools`, `--no-changes`, `--show-tool-output`, `--no-stats`,
    `--keep-loaded`, `--keep`, `--no-download`, `--max-tools N`,
    `--ollama-url`, `--log-dir`, `--state-dir`, `--no-log`, `--plain`,
    `--explain`, `--no-network`
  - Inside the chat: `/help`, `/info`, `/tools`, `/system`, `/log`, `/reset`, `/exit`
- `python -m pcaid.profiler` (summary), `--json`, `--no-network`
- `python -m pcaid.selector` (probe this PC, auto), `--light`, `--heavy`, `--profile FILE`
- `python -m unittest discover -s tests -v` (211 tests, about two seconds)
- `python -m evals.run_evals --model qwen3.5:4b` (real model required)

## 6. Selector rules (current)

1. A model is **possible** if there is enough free disk (download + 2 GB working room)
   and enough memory: available RAM >= `min_ram_gb`, or a usable GPU with VRAM >=
   `min_vram_gb` (and at least 2 GB RAM free), or Apple Silicon with enough free RAM.
2. A possible model is **comfortable** if it runs on a usable GPU, or the CPU has at
   least `cpu_min_threads` threads.
3. `auto` picks the largest comfortable model, or the smallest possible one if none is
   comfortable (with a warning). `light` picks the smallest possible. `heavy` picks the
   largest possible (warning if slow).
4. If no model is possible, the result is "none" with the reason. Unreadable RAM also
   gives "none". Unknown disk or no internet only add warnings.
5. Every result carries plain-language reasons, including why the next size up was not
   chosen.

Current tiers (`models.json`):

| id | model | Ollama tag | download | min RAM | min VRAM | CPU threads | may change |
|---|---|---|---|---|---|---|---|
| tiny | Qwen3.5 0.8B | qwen3.5:0.8b | 1.0 GB | 2 GB | 1.5 GB | 2 | no |
| small | Qwen3.5 2B | qwen3.5:2b | 2.7 GB | 4 GB | 3.5 GB | 4 | no |
| medium | Qwen3.5 4B | qwen3.5:4b | 3.4 GB | 6 GB | 5 GB | 6 | yes |
| large | Qwen3.5 9B | qwen3.5:9b | 6.6 GB | 9 GB | 9 GB | 12 | yes |

Download sizes come from a third-party summary of the Ollama library (checked 2026-09-30).
RAM, VRAM and thread thresholds are **first guesses**; tune them with the speed numbers the
chat prints after every answer. First real measurements are in section 9.

## 7. The tools

The model can call these. Every argument is validated; every result is sanitized and
capped at 1,500 characters. Output never contains user names, home folders, the PC's
name or IP/MAC addresses.

| tool | reports / changes | Linux | macOS | Windows |
|---|---|---|---|---|
| `check_disk_space` | free / total per disk | `df -hP` | same | fixed drives (Windows API) |
| `check_memory_and_programs` | RAM, CPU load, top 8 programs by memory | `/proc/meminfo`, `ps` | `vm_stat`, `ps` | Windows API, `tasklist` (no CPU load) |
| `check_startup_programs` | names of login programs | autostart `.desktop` | LaunchAgents/Daemons | registry Run keys + Startup folders |
| `check_recent_errors(hours 1-72)` | last 25 error lines | `journalctl -p err` | `log show` (max 6 h) | `Get-WinEvent` System + Application |
| `check_network` | connect by address, DNS, connect by name, proxy, verdict | stdlib | stdlib | stdlib |
| `check_uptime_and_reboot` | time since restart, restart pending | `/proc/uptime`, reboot marker | `sysctl kern.boottime` (pending unknown) | tick count + registry markers |
| `ask_user(question, options)` | the user's answer (2-4 options or typed) | menu | menu | menu |
| `flush_dns_cache` **(change)** | clears the DNS cache | `resolvectl`/`systemd-resolve`/`nscd` | `dscacheutil`, `killall mDNSResponder` | `ipconfig /flushdns` |
| `clear_temp_files(days, max_mb)` **(change)** | deletes old user temp files | user temp | user temp | `%TEMP%` / `%LOCALAPPDATA%\Temp` |
| `restart_print_spooler` **(change)** | restarts the print service | `systemctl restart cups` | `launchctl kickstart cupsd` | `Restart-Service Spooler` |

How a question is answered: send system + history + tool list -> the model answers or
asks for tools -> validate, check permission, run -> results go back -> repeat (max 6
tool calls, then the tool list is withheld). Messages follow Ollama's format: an
assistant message with `tool_calls`, then `role: tool` messages with `tool_name` and
`content`.

## 8. How the chat manages the model's memory

- Each request sends: system message + the conversation so far. `num_ctx` is sent every time.
- System message (never dropped): rules, the PC's OS and shell, and the PC summary.
- The history is a list of turns. A turn = a user message + any tool requests and results + the answer.
  Over budget: the oldest whole turn is dropped, repeatedly; the chat prints a notice.
- The user's problem is the first user message. When its turn is dropped, or after `/reset`, the
  problem is added to the system message so it is never lost.
- Budget for the conversation = 75% of `num_ctx` minus the system message (with room reserved for
  the problem note); the rest is room for the answer.
- A single message too big to ever fit is refused. If one question plus its tool results cannot
  fit even alone, the question is dropped with a message ("ask a narrower question, or /reset").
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

### Arch Linux desktop, 2026-12-03 (first full tool and lifecycle run)

- The owner ran `python3 -m pcaid "my laptop has been slow since yesterday"`.
- The selector chose a mid-sized model and `pcaid` downloaded it through Ollama.
- The model called the read-only checks and identified a model process that was using memory as
  a likely cause of the slowdown.
- Pressing Ctrl+C at the prompt unloaded the model and removed the downloaded files, as designed.
- Speed numbers, model tier name and exact tool sequence were not recorded.
- Not yet seen in a real run: `ask_user`, an approved change, the 2B/0.8B tool loop, and the
  batch evaluation set.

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
- Tool-call quality of the small models is unknown. Both small tiers get the same tool list;
  they could be given fewer tools.
- No per-program CPU list; only load average (Linux/macOS). Windows has no CPU figure.
- `check_recent_errors`: a normal Linux user may not be allowed to read the system journal;
  macOS `log show` is slow, so it looks back at most 6 hours.
- Tool output can contain prompt-injection text. All tools are read-only or user-approved,
  which limits the damage, but this needs care before adding more change tools.
- `runtime.sweep_orphans` leaves a marker alone whenever its PID is still alive, so a second
  run cannot delete the model out from under a long-running session. If that PID was reused by
  an unrelated process, cleanup is simply delayed until that process exits. The Windows branch
  uses `OpenProcess`/`GetExitCodeProcess`; `os.kill(pid, 0)` is never used there because Python
  would call `TerminateProcess` instead of checking liveness.
- The model is downloaded through Ollama's API and stored by Ollama. Removal uses the same API.
  If Ollama is uninstalled mid-session, cleanup cannot run.
- No automatic Ollama install/start. The client only talks to `127.0.0.1` and ignores proxies.
- Profiler verified on real Linux (Ubuntu 24.04, and Arch) and real Windows 11. **macOS is
  still untested on a real Mac** (canned-output tests only).
- Windows WMI caps GPU memory at 4 GB, so a discrete AMD card shows "VRAM unknown". Exact VRAM
  comes only from `nvidia-smi`.
- The profiler's network probe is a direct TCP connection; behind an HTTP-only proxy it reports
  "no". The selector therefore only warns.
- macOS available RAM is an estimate (free + inactive + speculative pages).
- Not collected: CPU instruction set (AVX2 etc.), GPU on Linux without `lspci`.
- Selector uses currently *available* RAM, so a busy PC gets a smaller model.
- Qwen3.5 supports thinking. The client checks `/api/show` at runtime and only sends
  `think: false` if the model allows switching it off.
- Ollama's `prompt_eval_count` may only count uncached tokens, so the context figure in the
  stats line uses our own estimate.
- The system prompt is still a first draft. Tune its wording after seeing more real answers.
- The weak-PC fallback ladder (runbooks, LAN model, USB model) is still only advice in the
  error message, not implemented.
- No code signing. Windows SmartScreen / macOS Gatekeeper will warn. No VM matrix, no real Mac.
- Python is still required on the client PC. Packaging must remove that eventually.
- `models.json` is package data in `pyproject.toml`; verify it ships in a built wheel.
- Name `pcaid` is a placeholder. Model license needs confirmation before distribution.

## 11. Permission and lifecycle model (implemented)

- Tiers: `read` runs automatically; `write` shows action, detail, warning and undo, then waits
  for `y`; `blocked` is refused outright. No answer/EOF means no.
- `--no-changes` removes change tools from the list and refuses any write call.
- `clear_temp_files` only touches regular files older than 1-30 days in the user temp folder,
  never follows links, skips files in use, and caps the total at 10-5000 MB.
- Log: `~/.pcaid/logs/session-<date>-<time>.log` and `.jsonl`; arguments and decisions are
  sanitized, full results are not stored.
- Lifecycle marker: `~/.pcaid/state/active.json` records the tag, whether this run downloaded
  it, the PID and the start time. The next run removes a model left by a dead run. A model
  that existed before the run is never removed.
- Exit: unload from memory (unless `--keep-loaded`), delete only what this run downloaded
  (unless `--keep`), clear the marker.

## 12. Log (newest first)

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
  (`can_write_commands`, `supports_tools`). New tests for every module and a fake Ollama that
  streams text, tool calls, pulls and deletes. 211 tests pass in about two seconds. Added
  `README.md`, `pyproject.toml`, `install/install.sh`, `install/install.ps1`, and
  `evals/cases.json` (28 issues) + `evals/run_evals.py`. Final review fixed three latent bugs:
  the Windows PID check would have terminated a process (now uses the Windows API), a second
  run could delete the model used by a long-running first run (a live PID now always wins),
  and a failed model delete now leaves the cleanup marker for the next run. Also closed leaked
  HTTP error responses and log handles (ResourceWarnings). Real checks ran on Arch Linux;
  Windows/macOS and the real-model flow still need a real machine.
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
