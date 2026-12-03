# pcaid

Local, private PC troubleshooting from one terminal command.

`pcaid` profiles the PC, picks a small AI model that fits the hardware, runs the
model **on the PC itself**, lets it call a fixed set of read-only checks, and
guides the user through a fix. When the session ends it unloads the model,
removes the downloaded files (unless `--keep`) and leaves a readable log.

Nothing the user types is sent anywhere. Apart from the model download and the
profiler's optional reachability probe, the only outbound calls are the three
small connection/DNS tests in the `check_network` tool; no data is sent.

> Status: complete prototype (steps 1-9 of `PROJECT.md`). The first real
> end-to-end run on Linux succeeded: it downloaded a mid-sized model, used the
> read-only checks to find that a model process was using memory, and Ctrl+C
> unloaded and removed the model. Windows and macOS still need real-hardware
> runs. See [Status and limitations](#status-and-limitations).
>
> For a plain-language explanation of every feature, check, failure path and
> model-selection rule, read [explanation.md](explanation.md).

---

## Requirements

- Python **3.9 or newer** (3.10+ recommended).
- [Ollama](https://ollama.com/download) installed and running on the same PC.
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
2. chooses a model tier and explains why,
3. downloads the model if it is missing (one time; this can take a while),
4. loads it into memory,
5. asks the model to look at the problem using read-only checks,
6. asks before anything is changed,
7. unloads the model and removes the downloaded files on exit.

If the model was already on the PC before the run, it is **not** deleted.

### Examples

```sh
pcaid                                      # asks for the problem first
pcaid --light "no sound"                   # smallest model
pcaid --heavy "PC freezes"                 # largest model that fits (may be slow)
pcaid --model qwen3.5:2b "printer offline" # skip the selector
pcaid --no-tools "how do I free disk space?"   # plain advice, no PC access
pcaid --no-changes "disk is full"          # read-only checks, no change tools
pcaid --show-tool-output "why is it slow?" # print the raw check output
pcaid --keep "check my network"            # keep the model on disk afterwards
pcaid --explain "wifi drops"               # show the full selection reasoning
```

### Flags

| Flag | What it does |
|---|---|
| `--light` / `--heavy` | smallest model / largest model that fits |
| `--model TAG` | use this Ollama tag, bypassing the selector |
| `--ctx N` | context window in tokens (default 8192) |
| `--think on\|off` | let a model that supports it reason first (default off) |
| `--no-tools` | plain chat; the model cannot look at the PC |
| `--no-changes` | read-only checks; change tools are not offered |
| `--show-tool-output` | print what each check returned |
| `--no-stats` | hide the speed/context line |
| `--keep-loaded` | leave the model in memory on exit |
| `--keep` | leave the model files on disk on exit |
| `--no-download` | do not download; explain what is missing |
| `--max-tools N` | maximum tool calls per question (default 6) |
| `--ollama-url URL` | local Ollama address (default `http://127.0.0.1:11434`) |
| `--log-dir DIR` | where to write session logs (default `~/.pcaid/logs`) |
| `--state-dir DIR` | crash-cleanup marker folder (default `~/.pcaid/state`) |
| `--no-log` | do not write a session log |
| `--plain` | no colours |
| `--explain` | show all model-selection reasons |
| `--no-network` | skip the internet probe while profiling |

### Inside the chat

| Command | What it does |
|---|---|
| `/help` | list commands |
| `/info` | model, context size, tools, changes, log file |
| `/tools` | list the tools the model may use |
| `/system` | show the instructions and PC facts sent to the model |
| `/log` | show the log file path |
| `/reset` | forget the conversation, keep the PC facts and the problem |
| `/exit` | quit |

`Ctrl+C` at the prompt quits. `Ctrl+C` while the model is answering stops that
answer and drops the whole turn.

---

## What the model can do

The model **never gets a shell**. It can only call named tools with validated
arguments.

### Read-only checks (run automatically)

| Tool | Reports |
|---|---|
| `check_disk_space` | free/total space per disk |
| `check_memory_and_programs` | RAM, CPU load (Linux/macOS), top programs by memory |
| `check_startup_programs` | programs that start at login |
| `check_recent_errors(hours)` | up to 25 recent error log lines (1-72 hours) |
| `check_network` | connect by address, DNS lookup, connect by name, proxy yes/no, verdict |
| `check_uptime_and_reboot` | time since restart, restart pending |
| `ask_user(question, options)` | a 2-4 option question the user answers in the terminal |

### Changes (each one needs a yes)

| Tool | What it changes | Undo |
|---|---|---|
| `flush_dns_cache` | clears the DNS cache | cache refills automatically |
| `clear_temp_files(days, max_mb)` | deletes old user temp files | cannot be restored |
| `restart_print_spooler` | restarts the printing service | restarts with defaults |

Before a change runs, the user sees the exact action, what it affects, and how
to undo it. `--no-changes` removes change tools entirely. Destructive actions
(formatting disks, deleting system files, editing the registry) are not
implemented at all and are marked `blocked` in the permission layer.

### Safety rules

- Every argument is validated (types, choices, ranges, list sizes, text length)
  before anything runs.
- Nothing from the model is pasted into a shell as free text.
- A tool failure becomes an `Error: ...` result for the model; it never crashes
  the chat.
- Results are sanitized (host name, user name, home folder, IP/MAC removed) and
  capped at 1,500 characters.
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
  sanitized. They do not contain full tool results. Logs stay in
  `~/.pcaid/logs` unless `--log-dir` changes it.
- The only outbound connections are in `check_network`: TCP to `1.1.1.1:443`,
  DNS for `example.com`, and TCP to `example.com:443`. No payload is sent.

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
  exit -> unload -> delete model (unless --keep) -> clear crash marker
```

- **Context:** `num_ctx` is always sent explicitly (default 8192). The
  conversation gets 75% of it, minus the system prompt; the rest is room for the
  answer. Oldest whole turns are dropped first. If the first turn (the original
  problem) is dropped, the problem is added to the system prompt so it is never
  lost.
- **Crash safety:** a marker in `~/.pcaid/state` records whether this run
  downloaded the model. If the program is killed, the next run removes that
  model. A model that was already on the PC is never removed by the sweep.
- **Logs:** each session writes `session-<date>-<time>.log` (readable) and
  `.jsonl` (machine-readable) to `~/.pcaid/logs`.

---

## Testing

```sh
python -m unittest discover -s tests -v
```

The suite uses a fake Ollama server, canned command output, and temporary
folders. It does not need Ollama, a model, or internet. It currently has
**211 tests** and runs in about two seconds.

What is covered:

- profiler summary wording and parsers,
- selector rules and model tiers,
- Ollama client: streaming, thinking, tool calls, pull, delete, privacy guards,
- session: history, whole-turn trimming, original-problem note, tool loop,
  tool limit, invalid arguments, oversized tool results, `ask_user`,
- toolbox: schema validation, output cap, error containment, permission gate,
- checks: `df`, `ps`, `tasklist`, memory, startup entries, error log, network,
  uptime, `ask_user`,
- actions: DNS flush, temp cleanup in a temp folder, print service, previews,
- permissions: read/write/blocked, yes/no, EOF means no,
- runtime: download, unload, delete, `--keep`, orphan sweep,
- chat end-to-end: setup, download/removal, checks, menus, change approval and
  refusal, `--no-tools`, `--no-changes`, missing Ollama, too-long input,
- UI menus and logbook sanitization.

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

**Validated on real hardware (Linux, 2026-12-03):**

- A real model was downloaded through Ollama, loaded, and used to call the
  read-only checks. It identified a model process using memory as a likely cause
  of the slowdown.
- Ctrl+C at the prompt unloaded the model and removed the downloaded files.
- The Linux read-only checks ran against the real PC.

**Still waiting for a real-world check:**

- Windows and macOS. Their command output parsers are tested with canned data,
  but they need a real Windows 11 laptop and a Mac.
- Tool-calling quality of the 2B and 0.8B tiers, and whether `ask_user` is used
  well in a real conversation. The first successful run used the mid-sized tier.
- Real model download/unload/delete on Windows and macOS.
- The 28-case evaluation set has not yet been run as a batch against a real
  model.
- Whether `tool_name` on `tool` messages is accepted by every Ollama version. It
  follows Ollama's guides but is not in the published OpenAPI spec. If a version
  rejects it, remove that field in `session.py`.

**Known limitations:**

- No automatic Ollama install or start; the program explains what to do.
- No code signing yet. Windows SmartScreen and macOS Gatekeeper will warn.
- Python is still required. Step 8 packaging must remove that.
- AMD/Intel GPUs are not used for acceleration.
- Windows has no CPU load figure (no load average).
- `check_recent_errors` may be refused for a normal Linux user; macOS `log show`
  is slow and limited to 6 hours.
- A busy PC gets a smaller model, because selection uses available RAM.
- `check_startup_programs` on macOS lists launch agents/daemons, not login items.
- Tool output can contain text that tries to steer the model (prompt injection).
  All tools are read-only or user-approved, which limits the damage, but this
  needs care before adding more change tools.
- Model tiers, RAM/VRAM/thread thresholds and the 6-call limit are first
  guesses. Tune them with the speed numbers printed after each answer.
- `models.json` and Qwen3.5 licensing must be confirmed before distribution.

---

## Project layout

```
PROJECT.md              design, decisions, status and log
README.md               quick start
explanation.md          plain-language guide to every feature and check
pyproject.toml          optional pip install
pcaid/
  __main__.py           python -m pcaid
  chat.py               setup + terminal chat loop
  profiler.py           hardware/software profile
  selector.py           model choice from the profile
  models.json           model tiers and thresholds
  ollama_client.py      local Ollama API (chat, tools, pull, delete)
  prompts.py            system prompt variants
  session.py            history, context budget, tool loop
  toolbox.py            tool specs, validation, output cap
  checks.py             read-only checks + ask_user
  actions.py            permission-gated changes
  permissions.py        read/write/blocked policy
  runtime.py            download, unload, delete, crash cleanup
  logbook.py            readable + JSONL session log
  privacy.py            sanitize personal data
  ui.py                 plain terminal menu/confirm helpers
tests/                  211 tests + fake Ollama
evals/                  realistic issues + runner
install/                Linux/macOS and Windows installers
```

The older `PCAID/` folder in this workspace is the step-1-3 reference
implementation; the project at the workspace root is the complete build.

## License

Prototype, not yet licensed for distribution. Confirm the Qwen3.5 model license
(Apache 2.0 per a third-party summary) before shipping it to clients.
