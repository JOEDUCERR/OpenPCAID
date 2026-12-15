# pcaid, explained

This document explains what `pcaid` is, what it does, every check it runs, how it
chooses a model, how it protects the user's privacy, and what it does when
something goes wrong. It is written for a person, not for a programmer. You do
not need to know Python or AI to read it.

For installation and the short version, see `README.md`. For the design history
and test notes, see `PROJECT.md`.

---

## 1. What pcaid is

`pcaid` is a local PC troubleshooting assistant that runs in a terminal or in a
guided desktop window. Both use the same troubleshooting engine.

You type one command and describe a problem in ordinary words:

```sh
python3 -m pcaid "my laptop has been slow since yesterday"
```

The program then:

1. looks at the PC's hardware and software,
2. estimates the memory each model tier needs and chooses one that fits,
3. downloads the model if it is missing (it is then cached),
4. loads it into memory,
5. lets the model run a fixed set of **read-only checks** on the PC,
6. asks the model to explain what it found and suggest a fix,
7. asks **you** to approve any change before it is made,
8. leaves the cached model on disk, and leaves it loaded unless you ask for
   `--unload`.

Everything the model sees stays on the PC. The model runs on the PC through
[Ollama](https://ollama.com), a local program that runs AI models. `pcaid` is
the assistant around it: it gathers evidence, gives the model safe tools,
enforces permissions, manages the model's memory, and records what happened.

The model never gets a shell. It cannot type a command and run it. It can only
call named tools whose arguments are checked first. Read-only tools run
automatically. Anything that changes the PC needs `--allow-changes` and an
explicit `y` from the user. pcaid never elevates itself.

> **Real-world check:** on 2026-12-03 the owner ran an earlier prototype on a
> Linux desktop. It pulled a mid-sized model, used the read-only checks to find
> that a model process was using memory, and reported that as a likely cause of
> the slowdown. That prototype unloaded and deleted the model on exit; the
> current build deliberately keeps the cached model. Phase 2 was validated on
> Ubuntu 24.04.4 on 2026-12-04: all diagnostic tools ran, a report was built and
> saved, a support bundle was exported, and a real approved `clear_temp_files`
> change was verified with `VERIFIED_SUCCESS`. Windows, macOS, a real protected
> technician policy and Python 3.13/3.14/3.15 have **not** been validated. See
> `docs/PHASE2_VALIDATION.md`.
>
> Phase 3 was validated on Arch Linux on 2026-12-08: the 405-test suite passed,
> PyInstaller built all three frozen applications, the Debian package assembled
> and was inspected with `dpkg-deb`, `makepkg` built the Arch package, the
> desktop worked under Qt's offscreen platform, and a disposable Ed25519 catalog
> completed keygen → build → sign → verify with tampered data rejected. Later
> fixes for context exhaustion, desktop polish, GPU vision/OOM handling and
> Linux Qt startup preflight bring the suite to **428 tests** (8
> thinking-output, 5 context/theme, 7 vision/OOM and 3 Linux Qt-startup
> regressions added after Phase 3), validated on Linux with Python 3.12.3. The
> Debian package was not installed system-wide, and Windows, macOS, real
> signing/notarization, real desktop interaction and real managed-model
> downloads are **not** validated. See `docs/PHASE3_VALIDATION.md`.

---

## 2. The short version

```
you describe a problem
        |
        v
profile the PC  ->  choose a model  ->  download it if missing  ->  load it
        |                                                              |
        |                                           system prompt + PC facts
        v                                                              |
   chat with the model  <---------------------------------------------+
        |
        +--> model asks for a check
        |        |
        |        v
        |    validate arguments -> run read-only check -> sanitize + shorten
        |        |
        |        +--> result goes back to the model
        |
        +--> model asks the user a question (2-4 options)
        |
        +--> model proposes a change
                 |
                 v
            show exactly what will happen, and how to undo it
                 |
                 +--> user says no  -> model is told "not approved"
                 +--> user says yes -> change runs -> result goes back
        |
        v
   answer streamed to the terminal
        |
        v
   exit -> remove session record -> keep model on disk -> optional --unload
```

---

## 3. A run, step by step

### Step 1: Startup and the PC profile

The program prints a short banner, then profiles the PC. This takes a moment.
The profile is **not** sent to an internet service; it becomes context for the
local model. It contains:

- operating system, version, architecture, kernel or build,
- CPU model, physical cores and logical threads,
- total and currently available RAM,
- GPU name, vendor and (when known) VRAM,
- free space on the system drive and in the temp folder,
- whether the program is running as administrator/root,
- which package managers exist (winget, apt, brew, pacman, and so on),
- optionally, whether the model download hosts can be reached.

Personal data is deliberately left out: no host name, user name, serial number,
IP address, MAC address or home-folder path. See section 10.

### Step 2: Model choice

The selector compares the profile with the four model tiers in
`pcaid/models.json` and picks one. It prints the choice and a short reason. With
`--explain` it prints every reason and warning.

Section 8 explains the rules in detail.

### Step 3: Make sure the model is on disk

If Ollama already has the chosen model, nothing is downloaded. If not, `pcaid`
asks Ollama to download it and shows progress. The model is stored by Ollama,
not by `pcaid`, and it is kept for future sessions. pcaid never deletes an
Ollama model, because the model store is shared with the user, the Ollama app
and any other client.

pcaid also records this session in `~/.pcaid/state/sessions.json` (model tag,
process ID, start time, random session id). Updates are protected by an OS
advisory lock. A later run removes stale records from a crashed process, but it
never deletes a model. The old `active.json` crash marker is removed without
deleting anything.

### Step 4: Load the model into memory

The model is loaded before the first question, and the program says so, because
on a slow disk this can take a minute or more. Silence would look like a hang.

### Step 5: The first question

The problem you typed is sent as the first user message. The model also receives:

- a system prompt with its job, the safety rules and the PC profile,
- the list of tools it may call,
- the conversation so far (initially just your problem).

The model may answer directly, or ask to run checks first.

### Step 6: The tool loop

If the model asks for a check, `pcaid`:

1. checks that the tool exists,
2. validates every argument against that tool's schema,
3. checks the permission tier,
4. runs the tool if allowed,
5. cleans and shortens the result,
6. sends the result back to the model.

The model can then ask for another check, ask you a question, propose a change,
or give its answer. There is a limit of **6 tool calls per question** (change it
with `--max-tools N`). When the limit is reached, the tool list is withheld so
the model has to answer with what it has. If it asks for another tool anyway,
the question is stopped with a message rather than inventing a result.

### Step 7: Your questions

The model can ask you a question with 2 to 4 short options, for example:

```
Does the problem also happen on Wi-Fi?
  1) Yes
  2) No
  3) Not sure
  0) None of these - type my own answer
```

You can press a number or type your own answer. Your answer goes back to the
model as a tool result.

### Step 8: Changes need approval

For a change, the program prints a preview like this (the command shown depends
on the operating system; this example is Windows):

```
The assistant wants to change this PC: Clear the DNS cache (ipconfig /flushdns).
This removes saved name-to-address answers. Open pages and connections are not affected.
Undo: The cache refills automatically as names are looked up; there is no permanent change.
Tool: flush_dns_cache

Allow this change? [y/N]
```

Only `y` or `yes` allows it. Anything else, including just pressing Enter or
closing the input, means no. If you say no, the model is told
"the user did not approve this change" and must not retry it.

### Step 9: The answer

The answer is streamed to the terminal as the model writes it. Thinking, when
enabled, is shown dimmed and labelled so it is not confused with the answer.
Afterwards a status line shows token count, speed, tool calls and estimated
context use, unless `--no-stats` is used.

### Step 10: Exit

When you type `/exit`, press Ctrl+C **at the prompt**, or close the input:

1. the session record is removed from the registry,
2. the cached model stays on disk,
3. the model stays loaded in memory **unless** `--unload` was used,
4. with `--unload`, the model is freed only if no other live pcaid session is
   using the same model,
5. the log is closed.

A model is **never** deleted by pcaid. `--keep` and `--keep-loaded` still work as
deprecated no-ops, because keeping the model is now the default.

Ctrl+C **while the model is answering** is different: it stops that answer,
drops the whole question, and returns you to the prompt. It does not exit or
unload the model. This is deliberate, so one bad answer does not end the
session.

---

## 4. Features

### 4.1 One command, plain terminal

The entry point is `pcaid` after installation, or `python3 -m pcaid` from the
project folder. There is no browser, no account and no server to configure.

The interface is deliberately plain `input()`/`print()` so it works in any
terminal, including remote sessions. Colours are used only when the output is a
real terminal and the `NO_COLOR` environment variable is unset. `--plain`
disables them.

### 4.2 Fully local and private

The model runs through Ollama on the same PC. `pcaid` refuses to talk to an
Ollama address that is not `127.0.0.1`, `localhost` or `::1`. System proxy
settings are ignored, so a proxy cannot redirect the conversation. Apart from
the one-time model download, the only outbound connections are three small
network tests inside the `check_network` tool and two reachability tests during
profiling; none of them sends data.

### 4.3 Hardware-aware model choice

Four tiers of the same Qwen3.5 model family are configured: 0.8B, 2B, 4B and
9B. The selector estimates weights, KV cache, runtime overhead and OS/GPU
reserve from the model metadata, then compares that estimate with RAM, free GPU
memory, CPU threads and free disk. For GPU use, the Qwen3.5 vision tiers also
include a conservative allowance for Ollama's multimodal-projector reserve, so
the 9B model is not auto-selected on an ~11 GB card where it can run out of
GPU memory mid-answer. You can override it with `--light`, `--heavy` or
`--model TAG`; an explicit tier is still preflighted. See section 8.

### 4.4 Cached, not deleted

The model is downloaded once and then cached in Ollama's shared model store. It
is not removed when the session ends, because the user, the Ollama app or
another client may need it. Memory is also left in use by default so the next
question does not reload a slow model.

- `--unload` frees the model from memory on exit, unless another pcaid session
  is using it.
- `--keep` and `--keep-loaded` are accepted as deprecated no-ops.
- pcaid never deletes an Ollama model.

### 4.5 Real tools, not a shell

The model can only call a fixed list of named tools. It cannot construct a
command line. This is the main safety boundary. Tool arguments are validated
against a small JSON-schema subset: required fields, types, ranges, allowed
choices, list sizes and text lengths. Unknown arguments are rejected.

### 4.6 Read-only checks run automatically

The model can look at disk, memory, startup programs, error logs, network and
uptime without asking. These tools cannot change the PC. Their output is
cleaned of personal data and capped at 1,500 characters. If a check fails, the
model receives an `Error: ...` message and can try something else. It never
crashes the chat.

### 4.7 Changes are permission-gated

Only three changes exist: flush the DNS cache, delete old temp files, and
restart the print service. Each has a preview with the action, scope, extra
detail, a warning where relevant, and how to undo it. Destructive ideas such as
formatting a disk, deleting system files, editing the registry or partitioning
are not implemented at all and are marked `blocked` in the permission layer.

The default is **read-only**. Change tools are offered only with
`--allow-changes`, and `--no-changes` always wins, even if both flags are given.
All four model tiers get exactly the same permissions; the model size never
grants extra access.

A fourth class, `privileged`, covers steps that need administrator/root rights.
pcaid refuses those and never calls `sudo`, UAC, `runas` or any broad privileged
helper. `restart_print_spooler` is privileged and is refused with an explanation.
`flush_dns_cache` and `clear_temp_files` are `approval_required`.

### 4.8 The model can ask you questions

`ask_user` presents 2 to 4 options and also accepts a typed answer. This is how
the model gets facts only you know (for example, "does it happen on Wi-Fi too?")
without guessing. The answer is returned as a tool result.

### 4.9 Conversation memory that does not break

The model has a fixed context window, 8,192 tokens by default. `pcaid` manages
it so a long conversation does not crash or silently lose the original problem:

- The system prompt (rules + PC facts) is never dropped.
- The conversation gets 75% of the window, minus the system prompt and a small
  reserved summary; the rest is room for the answer.
- When space is tight, verbose older tool results are compacted to their short
  human summary, status and warnings/errors, and long older answers are
  shortened. This happens before any whole turn is dropped, so useful session
  memory survives much longer. Earlier verbose results inside the current
  question are compacted the same way, while the freshest check result stays
  complete so the model reasons over the current measurement.
- Oldest **whole turns** are dropped only if compaction is still not enough. A
  turn includes the user message, any tool calls and results, and the answer. A
  short, bounded summary of dropped turns is kept in the system prompt.
- If the first turn (your original problem) is dropped, the problem is added to
  the system prompt so it is never lost.
- A single message too large to fit is refused before it is sent.
- If one question plus its tool results cannot fit even after compaction, the
  question is dropped with a message: ask a narrower question or `/reset`.

Token counts are estimates (characters divided by three, deliberately
pessimistic). They are shown in the status line and in `/info`.

### 4.10 Logging

Each session writes two files in `~/.pcaid/logs` unless `--no-log` or
`--log-dir` says otherwise:

- `session-<date>-<time>.log` — a readable line per event,
- `session-<date>-<time>.jsonl` — the same events as JSON.

The log records the PC profile summary, the model choice, questions (only their
length, not their text), tool names, sanitized arguments, result sizes, timings,
permission decisions and lifecycle events. It does **not** store prompts, full
tool results or raw model output, because those can contain private data; long
fields are truncated. Log files are created with owner-only permissions
(`0600`) in an owner-only folder (`0700`). Old pcaid session logs are removed
after 30 days by default; `--log-retention-days N` changes that. If the log
folder cannot be written, logging turns itself off quietly instead of stopping
the chat.

The sanitizer removes host/user names, home folders, Windows/macOS/UNC paths,
IPv4/IPv6 addresses, MAC addresses, e-mail addresses and obvious secrets
(`api_key=...`, `password: ...`, `Bearer ...`). It is a safety net, not a
guarantee.

### 4.11 Crash-safe session records

If the program is killed or crashes, its session record stays behind. The next
run removes stale records whose process is gone. **No model is deleted or
unloaded by this sweep**, because another client may still use it.

If the PID in a record is still alive, the record is left alone, however old it
is. On Windows the liveness check uses the Windows API, not `os.kill`, because
Python's `os.kill(pid, 0)` would terminate the process on Windows. A stale record
whose PID was reused by an unrelated process is simply cleaned up later.

The old `active.json` marker from the earlier prototype is removed without
deleting anything.

### 4.12 Thinking and speed information

Some models can "think" before answering. The client asks Ollama whether the
model supports switching thinking off. Thinking is off by default; `--think on`
enables it when supported, and otherwise the program says the flag is ignored.
Thinking text is displayed dimmed and separate from the answer.

After each answer, the status line reports tokens, tokens per second, number of
checks, and estimated context use. These numbers are how the model tiers and
thresholds should be tuned.

### 4.13 Commands inside the chat

| Command | What it does |
|---|---|
| `/help` | show the command list |
| `/info` | model, requested and actual context size, conversation size, thinking, tools, changes, log path |
| `/tools` | list the tools the model may use |
| `/system` | show the exact instructions and PC facts given to the model |
| `/log` | show the log file path |
| `/reset` | forget the conversation, keep the PC facts and the original problem |
| `/report` | show the structured diagnostic report |
| `/report technician` | show the detailed technician rendering |
| `/report save` | save the report under `~/.pcaid/reports` with owner-only permissions |
| `/export-report [PATH]` | preview redaction, then write a local support bundle after approval |
| `/mode` | show the active mode, authorization result and modification state |
| `/exit` or `/quit` | quit and clean up |

Unknown commands are reported locally and are not sent to the model.

### 4.14 Phase 2 diagnostics

Phase 2 adds seven diagnostic areas: CPU/performance, storage health, layered
network, services, battery/power, thermal/hardware and printers. Every check is
read-only, OS-aware, argument-validated, time-bounded and output-bounded.

A missing measurement is reported as **unavailable** or **not applicable**, never
as zero. For example, a desktop with no battery gets `not_applicable`, and a
normal user who cannot read SMART data gets a warning instead of a made-up
"healthy" result.

Every tool has central registry metadata: name, description, category,
supported systems, permission class, argument schema, timeout, output limit,
privacy classification, availability and failure behaviour.

### 4.15 Employee and technician modes

Employee mode is the default. It gets the basic diagnostics and plain-language
answers. Technician mode gets the same engine and report model plus detailed
read-only checks (storage health, layered network, services, thermal) and
technical wording.

A command-line flag is **not** proof of authorization. Technician mode is
authorized only by a protected policy file installed by an administrator:

- Linux/macOS: `/etc/pcaid/technician-policy.json`
- Windows: `%PROGRAMDATA%\pcaid\technician-policy.json`

The policy is checked for schema, ownership, file type and write permissions.
If any check cannot be verified, the session stays read-only and modifying
tools are disabled. Operating-system privileges are separate: pcaid never
elevates.

### 4.16 Structured diagnostic reports

Every session builds a report with schema version `1.0`. It contains metadata,
the problem, checks, findings, assessment, recommendations, actions,
verification and a final outcome.

The report keeps four things apart:

1. measured evidence from actual tool runs,
2. findings derived by deterministic application rules,
3. the model's interpretation (optional and validated),
4. actions and their independent verification.

The model cannot invent a measurement or an evidence reference. If its optional
JSON answer is invalid, the deterministic application report is kept.

`/report` shows the employee rendering, `/report technician` shows the detailed
rendering, and `/report save` writes the report under `~/.pcaid/reports` with
owner-only permissions. Both renderings come from the same report object.

### 4.17 Post-fix verification

A successful change is not the same as a fixed problem. Each change tool has an
application-controlled verification mapping:

| Change | Independent read-only probe |
|---|---|
| `flush_dns_cache` | resolve a fixed application-chosen name before and after |
| `clear_temp_files` | free space on the temp filesystem before and after |
| `restart_print_spooler` | print-service state and printer count before and after |

The model cannot choose the probe or the destination. Verification never
modifies anything and never retries the action. Results use
`VERIFIED_SUCCESS`, `VERIFIED_FAILURE`, `PARTIAL_SUCCESS`, `INCONCLUSIVE`,
`NOT_AVAILABLE` or `SKIPPED`. Execution status and verification status stay
separate.

### 4.18 Support bundles

`/export-report` and `pcaid export-report` build a local support archive for IT.
Before writing anything, pcaid shows a preview of the files and the redaction
markers. The user must explicitly approve. The archive contains a manifest with
SHA-256 hashes, a redacted report, a human-readable rendering, bounded check
results, action history, verification results and application information.

The archive uses fixed file names, owner-only permissions and a safe zip layout.
It is never uploaded. Redaction is a safety net, not a guarantee, so the preview
and consent step remain the primary control.

### 4.19 Output limits in Phase 2

The old 1,500-character default remains. A registry tool may declare a larger
per-tool limit where its output is genuinely useful, but no result can exceed a
hard 6,000-character ceiling. Structured results are sanitized recursively.

### 4.20 The desktop application

`pcaid-gui` (or `pcaid --gui`) opens an optional PySide6 window. It is a
presentation layer over the same `TroubleshootingEngine`, report builder,
permission manager, history store and support-bundle code as the terminal.

- **Home** shows the mode, Ollama and model status, problem categories and a
  free-text problem box.
- **Diagnosis** runs the engine in a background thread, so the window stays
  responsive. The progress table is event-driven: a row appears when a tool
  actually starts and is marked finished only after the result returns, with the
  measured duration. The conversation panel shows only the user-facing answer;
  raw thinking-channel text is never appended, and thinking activity is shown
  only as a neutral `Analyzing...` status.
- **Questions** use a dialog with the model's options or a typed answer.
  Closing the dialog leaves the question unanswered; the GUI does not invent an
  answer.
- **Changes** show the exact preview and require **Approve**. **Reject** is the
  default, and closing the window rejects. The existing `PermissionManager`
  still makes the final decision; the GUI cannot bypass it.
- **Stop** asks the session to stop after the current bounded step. Closing the
  window during a session asks for confirmation and uses the same safe stop.
  pcaid never force-kills a check and never starts a new privileged operation
  after a stop.
- **Reports** shows employee summary, findings, technician detail, evidence and
  actions for the current session.
- **History** adds optional From/To date bounds to the existing metadata
  filters. A selection previews a saved report without running diagnostics.
- **Models** shows managed-model status and real byte progress while an approved
  GGUF artifact is downloaded and verified.
- **Settings** shows ordinary preferences and the state of an optional
  administrator report-retention policy.

The window uses a restrained, professional Fusion theme with consistent
spacing, card-style status panels, a status banner and clearer typography for
the system, light and dark palettes. Check states use bold words (`RUNNING`,
`COMPLETE`, `FAILED`, `DECLINED`) as well as colour, so status is accessible
without relying on colour alone.

To open it, install the optional package (`python3 -m pip install -e ".[gui]"`
from the project folder) and run `pcaid-gui`, `pcaid --gui`, or
`python3 -m pcaid.gui`. `python3 -m pcaid-gui` is not valid because the console
script name has a hyphen. PySide6 is imported only by `gui.py`. The core package
and the terminal work without it; `pcaid --gui` prints the install hint and
exits if it is missing.

On Linux, PySide6's X11 platform plugin also needs host system packages
(`libxcb-cursor0`, `libxkbcommon-x11-0`, `libegl1`, `libgl1` on
Ubuntu/Debian). Before `QApplication` starts, `gui.main` checks for a display
and those libraries; if one is missing, it prints the exact `apt`, `dnf` or
`pacman` command (or the `QT_QPA_PLATFORM=wayland` alternative) and exits with
status 1 instead of letting Qt abort. A console or SSH session with no display
gets the terminal command instead.

### 4.21 Saved history

Saved reports stay in `~/.pcaid/reports` exactly as in Phase 2. Phase 3 adds a
small **rebuildable** `index.json` beside them. The index stores only listing
metadata: report ID, file name, date, issue, category, outcome, mode and OS. It
is a cache, not a database and not the source of truth.

- If the index is missing, corrupt or stale, it is rebuilt from the report
  files.
- The index is treated as untrusted input. An entry whose `file` is absolute,
  contains `..` or path separators, or otherwise falls outside the report
  folder is discarded and the index is rebuilt from real files.
- Opening a report is read-only and runs no diagnostics.
- Search and filters read the index, not the PC. Filters cover text, category,
  outcome, mode, OS and optional date bounds.
- A damaged report or one written by a newer schema is preserved unchanged and
  shown with a compatibility warning. It is never silently rewritten, migrated
  or deleted.
- Delete requires confirmation and refuses paths outside the report folder.
  Clear-all requires typing `DELETE`.
- Retention is opt-in; a positive day count still requires confirmation. `0`
  keeps reports indefinitely.
- An optional protected `history-policy.json` can set an administrator
  retention period. A missing file preserves the old behaviour. A present but
  invalid or unsafe file fails closed and deletes nothing. `auto_apply: false`
  means the user must confirm; `auto_apply: true` applies the established policy
  once at startup.
- Export reuses the Phase 2 support-bundle preview, consent, redaction,
  manifest and SHA-256 mechanism. Nothing is uploaded.
- Conversation text is not retained automatically, and opening history does not
  save anything.

### 4.22 Signed installation packages

Phase 3 adds PyInstaller bundles for the CLI, the GUI and the IT model tool, plus
native package workflows:

- Debian/Ubuntu `.deb` and an optional APT repository whose metadata is signed
  with a real organisation key or clearly labeled UNSIGNED,
- Windows `.msix`,
- macOS `.app`, `.pkg` and `.dmg`,
- an Arch source `PKGBUILD` (community path, built locally with `makepkg`).

The installers install pcaid only. They do not install Ollama, download a
model, start a service, create a privileged helper or delete user data. Removing
the package leaves `~/.pcaid` reports/settings and the Ollama cache alone.

Signing is real or absent, never faked. A build without an organisation key is
named `UNSIGNED` and carries a marker file. Windows signing uses an installed
certificate thumbprint and never accepts or prints a password. macOS signing and
notarization use real Developer ID identities and a `notarytool` keychain
profile. Unsigned development artifacts are explicitly not release artifacts.

`packaging/release_manifest.py` records each artifact's SHA-256, size, type and
signing marker. It calls a checksum a checksum, not a signature, and
`--require-signed` exits non-zero when an artifact is unsigned or not
notarized. `packaging/linux/build-apt-repo.sh` signs repository metadata with a
real GPG key or labels the repository UNSIGNED.

### 4.23 IT-managed model distribution

An administrator can deploy a protected **model policy** at
`/etc/pcaid/model-policy.json` or `%PROGRAMDATA%\pcaid\model-policy.json`,
separate from the technician policy. The policy:

- enables or disables managed distribution,
- pins one or more Ed25519 public keys,
- sets key validity windows and revocation,
- points to a local or HTTPS signed catalog,
- requires (or forbids) a non-expired catalog,
- sets a minimum catalog version to block rollback,
- controls external downloads, offline installs, endpoint installation,
  preinstallation, user model selection and update approval.

The **catalog** is versioned JSON signed with Ed25519 from the `cryptography`
package. Its signature covers canonical JSON (sorted keys, compact separators,
UTF-8, signature member removed). Every model entry must declare an ID, display
name, a path-safe Ollama tag, format, verified `license` and `attribution`.
Registry entries need an exact `sha256:<64 hex>` manifest digest; GGUF entries
need an exact 64-character SHA-256 and a local file or HTTPS source. A `sha256:`
prefix without a full digest, an unsafe tag containing `..` or extra slashes, or
a non-approved ID is rejected. `redistribution_allowed: false` is refused.

At the endpoint pcaid:

- verifies the policy, key, signature, expiry and version before use;
- **fails closed** if a policy or catalog exists but cannot be trusted — it does
  not fall back to an unapproved model;
- checks platform and resources with the Phase 1 estimator;
- pulls registry models through Ollama's documented API and checks the digest;
- verifies a GGUF artifact's size and SHA-256, writes a Modelfile and uses
  `ollama create`;
- creates an `ollama cp` backup before updating an existing model and restores
  it if verification fails;
- never deletes a working model automatically.

`pcaid-model-admin` provides `keygen`, `build`, `sign`, `validate`, `verify`,
`status`, `install`, `verify-artifact`, `prepare-offline` and
`policy-template`. `verify-artifact` checks a local GGUF file's SHA-256 and size
against the signed catalog; `prepare-offline --policy` verifies the catalog
before packaging. The private key is owner-only and stays on the IT signing
machine. The tooling never prints or accepts a key password and never claims a
signature it did not verify.

---

## 5. How to run it

### Requirements

- Python **3.12 or newer** (stable release; 3.12, 3.13 and 3.14 are the
  supported targets).
- Ollama **0.6.4 or newer** installed and running on the same PC. Older
  versions get advice-only mode with a warning.
- Disk space for the chosen model (about 1.0 GB to 6.6 GB), cached by Ollama.
- Core and terminal interface: no Python packages, standard library only.
- Optional desktop interface: `PySide6` (the `gui` extra), plus Qt's X11
  system libraries on Linux (`libxcb-cursor0`, `libxkbcommon-x11-0`, `libegl1`,
  `libgl1` on Ubuntu/Debian); `pcaid-gui` explains missing packages before Qt
  starts.
- Optional IT model tooling: `cryptography` (the `crypto` extra).

Supported systems: Windows 10/11, macOS, Linux. This workspace tested Ubuntu
24.04.4; Windows, macOS, Arch and other distributions are not part of the
Phase 1 verified matrix.

### Install

Linux or macOS:

```sh
sh install/install.sh
```

Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File install\install.ps1
```

Or install as a normal Python package:

```sh
python3 -m pip install .                # terminal only
python3 -m pip install ".[gui]"         # + desktop
python3 -m pip install ".[gui,crypto]"  # + signed model catalog tooling
pcaid --help
pcaid-gui --help
pcaid-model-admin --help
```

On Ubuntu, `python3` is the default interpreter and `python` may not exist.
Use `python3 -m venv .venv && source .venv/bin/activate` for the cleanest
source-checkout setup; on Windows use `py -3 -m pip` instead of `python3 -m pip`.

Native packages can also be built with the scripts in `packaging/`; see
[packaging/README.md](packaging/README.md). The installers do not install Ollama
or a model.

Or run it directly from the project folder without installing:

```sh
python3 -m pcaid "describe the problem"       # Linux / macOS terminal
py -3 -m pcaid "describe the problem"          # Windows
python3 -m pcaid.gui                           # desktop, when PySide6 is installed
```

### Common examples

```sh
pcaid                                      # asks for the problem first
pcaid "my laptop is slow"                  # describe it on the command line
pcaid-gui                                  # open the desktop application
pcaid --gui                                # same, from the terminal command
python3 -m pcaid.gui                       # same, without installing the console script
# Note: "python3 -m pcaid-gui" is not a module; use one of the forms above.
pcaid --light "no sound"                   # smallest model
pcaid --heavy "PC freezes"                 # largest model that fits, may be slow
pcaid --model qwen3.5:2b "printer offline" # skip the selector
pcaid --no-tools "how do I free space?"    # advice only, no PC access
pcaid --no-changes "disk is full"          # read-only checks, no change tools
pcaid --show-tool-output "why so slow?"    # print the raw result of every check
pcaid --allow-changes "disk is full"       # offer changes, each still needs approval
pcaid --unload "check my network"          # free the model from memory afterwards
pcaid --explain "wifi drops"               # show all selection reasoning
```

### All command-line flags

| Flag | What it does |
|---|---|
| `--light` | use the smallest model that can run |
| `--heavy` | use the largest model that can run, even if slow |
| `--model TAG` | use this Ollama tag; still preflighted against memory/disk |
| `--ctx N` | context window in tokens (default 8192) |
| `--think off\|on` | allow thinking if the model supports it (default off) |
| `--no-tools` | plain chat; the model cannot look at the PC or change it |
| `--allow-changes` | offer change tools; every change still needs approval |
| `--no-changes` | read-only checks; always wins, even with `--allow-changes` |
| `--show-tool-output` | print the raw result of every check |
| `--no-stats` | hide the speed/context line |
| `--unload` | free the model from memory on exit if no other session uses it |
| `--keep-loaded` | deprecated: the model is left loaded by default |
| `--keep` | deprecated: downloaded models are always kept |
| `--no-download` | do not download; explain what is missing |
| `--max-tools N` | maximum tool calls per question (default 6) |
| `--ollama-url URL` | local Ollama address (default `http://127.0.0.1:11434`) |
| `--log-dir DIR` | where to write session logs |
| `--log-retention-days N` | delete pcaid logs older than N days (default 30) |
| `--state-dir DIR` | where to keep the session registry |
| `--no-log` | do not write a session log |
| `--plain` | no colours |
| `--explain` | show all model-selection reasons |
| `--no-network` | skip the internet reachability probe during profiling |
| `--mode employee\|technician` | employee mode (default) or detailed technician mode |
| `--technician-policy PATH` | use a protected technician policy at a non-default path |
| `--gui` | open the optional desktop application instead of the terminal |

`pcaid export-report [REPORT]` is a separate subcommand. It loads a saved report
(or the most recent one), shows a redaction preview, and writes a local zip only
after explicit consent. It supports `--list`, `--out PATH`, `--mode`,
`--report-dir`, `--yes`, `--overwrite` and `--plain`. Nothing is uploaded.

---

## 6. Background checks that run when you start the program

These are part of the **profiler**. They run before any model is chosen. They
only read information; none of them changes the PC.

| Check | Why it matters | Linux | macOS | Windows |
|---|---|---|---|---|
| Operating system | The model must give steps for the right OS and shell | `/etc/os-release`, kernel | `sw_vers` | `Get-CimInstance Win32_OperatingSystem` |
| CPU | Speed and how many threads the model may use | `/proc/cpuinfo` | `sysctl` | `Get-CimInstance Win32_Processor` |
| RAM | Whether a model fits; uses **available**, not total | `/proc/meminfo` | `sysctl`, `vm_stat` | `Get-CimInstance Win32_OperatingSystem` |
| GPU | Whether a model can run on the GPU | `lspci`, plus `nvidia-smi` | `system_profiler`, plus `nvidia-smi` | `Win32_VideoController`, plus `nvidia-smi` |
| Disk | Room to download and work | `shutil.disk_usage` | same | same |
| Software | Admin/root status, package managers, Ollama presence | `os.geteuid`, `shutil.which` | same | `IsUserAnAdmin`, `shutil.which` |
| Network (optional) | Whether model download hosts are reachable | TCP to `huggingface.co:443` and `registry.ollama.ai:443` | same | same |

Details and quirks:

- **CPU:** On Linux, "cpu cores" is per socket, so it is multiplied by the
  number of physical sockets. On ARM systems those fields may be missing, so
  physical cores are reported as unknown while logical threads still come from
  the OS.
- **RAM:** The selector uses *currently available* RAM. A busy PC therefore gets
  a smaller model, which is intentional: the model has to share the PC with
  whatever is already running.
- **GPU:** Only NVIDIA GPUs with a known VRAM size count as discrete
  acceleration. Apple Silicon is treated as unified memory (GPU shares system
  RAM). AMD and Intel GPUs are detected but ignored for model selection in this
  prototype. `nvidia-smi` is preferred over OS guesses because it reports the
  real VRAM.
- **Windows VRAM:** Windows WMI stores `AdapterRAM` in 32 bits and caps at 4 GB,
  so a larger card shows "VRAM unknown" instead of a wrong number. NVIDIA's
  `nvidia-smi` avoids that cap.
- **Disk:** Only sizes are reported, never paths, because a Windows temp path
  contains the user name.
- **Network:** This is a direct TCP connection test. On a network that only
  allows internet through an HTTP proxy, it reports "no" even if downloads
  would work. The selector therefore only warns; it does not refuse to run.
- **Failures:** Any probe can fail (missing command, odd OS, permissions). The
  failure is recorded under "Could not determine: ..." and the rest of the
  profile is still used. The profiler never raises.

You can run the profiler on its own:

```sh
python3 -m pcaid.profiler            # readable summary
python3 -m pcaid.profiler --json     # full profile as JSON
python3 -m pcaid.profiler --no-network
```

---

## 7. Checks the AI can run

These are tools offered to the model after it is loaded. All of them are
**read-only** except the three change tools in section 7.8. Every result is
sanitized and capped at 1,500 characters before the model sees it.

### 7.1 `check_disk_space`

Reports free, used and total space per disk, plus the percentage used or free.

- **Linux / macOS:** `df -hP`, up to 20 filesystems.
- **Windows:** the Windows API (`GetLogicalDrives`,
  `GetDiskFreeSpaceExW`) for each drive letter, showing free/total/free%.
- **Useful for:** "disk full", failed updates, low space warnings.
- **Failure:** says "Could not read disk space: ..." instead of crashing.

### 7.2 `check_memory_and_programs`

Reports RAM, CPU load where available, and the top programs by memory.

- **Linux:** `/proc/meminfo` (total and available), `/proc/loadavg`,
  `ps -eo rss,comm --no-headers`; the top 8 program names by summed memory.
- **macOS:** `sysctl -n hw.memsize`, an available-memory estimate from `vm_stat`
  (free + inactive + speculative pages), `sysctl -n vm.loadavg`, and
  `ps -axo rss,comm`.
- **Windows:** `GlobalMemoryStatusEx` for RAM and `tasklist /fo csv /nh` for
  programs. Windows has no load-average figure, so CPU load is reported as not
  available.
- **Useful for:** slowness, freezing, a fan running constantly, a program using
  too much memory.
- **Grouping:** the same program is summed across processes, so several browser
  tabs or helper processes appear as one entry.

### 7.3 `check_startup_programs`

Lists programs that start automatically at login.

- **Linux:** `.desktop` entries in `/etc/xdg/autostart` and
  `~/.config/autostart`, using their `Name=` field.
- **macOS:** `.plist` names in `/Library/LaunchAgents`,
  `/Library/LaunchDaemons` and `~/Library/LaunchAgents`. This lists launch
  items, not the newer "Login Items" list.
- **Windows:** the `Run`, `RunOnce` and 32-bit `Run` registry keys under the
  current user and local machine, plus the user and system Startup folders.
- **Limits:** at most 30 names are shown.
- **Useful for:** slow startup, unexpected programs, "lots of things start by
  themselves".

### 7.4 `check_recent_errors(hours)`

Reads the most recent error-level system log lines. The `hours` argument is
validated to 1–72; the model cannot ask for an unbounded search. Up to 25 lines
are returned.

- **Linux:** `journalctl -p err --since -Nh -n 40 --no-pager`. A normal user may
  not be allowed to read the system journal; if so, the result explains that
  errors may be hidden.
- **macOS:** `log show --last Nh --predicate 'messageType == error' --style
  compact`. Because `log show` is slow, macOS is capped at 6 hours even if the
  model asks for more.
- **Windows:** PowerShell `Get-WinEvent` over the System and Application logs,
  levels 1 and 2 (critical and error), limited to 25 events.
- **Useful for:** crashes, blue screens, repeated errors, unexpected restarts,
  problems that started after an update.

### 7.5 `check_network`

Tests the internet connection without sending data:

1. open a TCP connection to `1.1.1.1:443` (works without DNS),
2. look up `example.com` (DNS),
3. open a TCP connection to `example.com:443` (DNS + routing),
4. report whether an HTTP proxy is configured in the environment,
5. give a plain-language verdict.

Possible verdicts include:

- everything works,
- direct connections work but DNS does not,
- DNS works but connections fail (firewall, proxy or a network login),
- nothing works (cable/Wi-Fi/router problem).

Each connection has a 3-second timeout by default. The tool is useful for "no
internet", "pages will not load" and "DNS problems".

### 7.6 `check_uptime_and_reboot`

Reports how long since the last restart and whether the OS is waiting for a
restart.

- **Linux:** `/proc/uptime`; restart-pending if `/var/run/reboot-required` or
  `/run/reboot-required` exists.
- **macOS:** `sysctl -n kern.boottime`; restart-pending is reported as unknown
  because macOS has no simple marker.
- **Windows:** `GetTickCount64`; restart-pending is checked in the registry
  (Component Based Servicing, Windows Update, and pending file renames).
- **Useful for:** odd behavior after updates, repeated problems, "it has been
  running for weeks".

### 7.7 `ask_user(question, options)`

Not a PC check, but part of the same tool system. The model supplies one short
question (3–300 characters) and 2–4 options (1–120 characters each). The user
picks a number or types a different answer. The answer is returned to the model.
If no interactive user is available, the tool raises an error that the model
sees as a failed tool result.

### 7.8 Change tools

These are the only actions that modify the PC. Each one is offered only when:

- tools are on,
- `--allow-changes` was used (the default is read-only),
- `--no-changes` was not used (it always wins).

Every change shows a preview and needs a `y`. `restart_print_spooler` is
`privileged`, so pcaid refuses it and tells the user what to run manually; pcaid
never elevates itself.

| Tool | What it does | Linux | macOS | Windows | Undo |
|---|---|---|---|---|---|
| `flush_dns_cache` | clears saved name-to-address answers | `resolvectl flush-caches`, `systemd-resolve --flush-caches`, or `nscd -i hosts` (first available) | `dscacheutil -flushcache` and `killall -HUP mDNSResponder` | `ipconfig /flushdns` | cache refills automatically |
| `clear_temp_files(days, max_mb)` | deletes old files from the user's temp folder | user temp folder | user temp folder | `%TEMP%`, `%TMP%`, `%LOCALAPPDATA%\Temp` | cannot be restored |
| `restart_print_spooler` | restarts the print service | `systemctl restart cups`, then `service cups restart` | `launchctl kickstart -k system/org.cups.cupsd` | `Restart-Service -Name Spooler -Force` | service restarts with defaults |

Safety details:

- `clear_temp_files` only considers **regular files owned by the current
  user**, not symbolic links, that are older than the requested number of days
  (1–30) and fit within the size limit (10–5,000 MB). The ownership check
  matters on Linux/macOS, where `/tmp` is shared with other users. The preview
  builds the exact candidate list, and the approved action executes that list;
  a file created after the preview is not deleted. Each candidate is re-checked
  by device/inode immediately before deletion; on POSIX pcaid walks the parent
  folders with `O_NOFOLLOW` and unlinks through a directory descriptor, so a
  folder swapped for a symlink cannot redirect the delete outside the temp
  root. It skips files that are in use, never deletes the temp root, the home
  folder or a filesystem root, and removes empty subfolders only after deleting
  files. The preview tells the user how many files, how much space, which temp
  roots, and that files owned by other users stay.
- `restart_print_spooler` warns that documents currently printing may be
  cancelled and need to be sent again, but the tool is `privileged` and pcaid
  refuses to run it.
- `flush_dns_cache` explains that open pages are not affected and the cache
  refills automatically.

### 7.9 `check_cpu_performance`

Takes a short, bounded CPU sample and reports overall and per-core use, the load
average where available, logical core count and the top CPU-consuming programs.

- **Linux:** reads `/proc/stat` twice over a short interval, plus
  `/proc/loadavg` and `ps`.
- **macOS:** parses two `top` samples, plus `sysctl vm.loadavg` and `ps`.
- **Windows:** reads performance counters and `Win32_Processor.LoadPercentage`.
- **Useful for:** slowness, freezes, a fan that never stops, a program using too
  much CPU. A missing reading is `null`, never zero.

### 7.10 `check_storage_health` (technician)

Reports filesystem capacity, inode availability, read-only mounts and
best-effort disk health. It never modifies disks.

- **Linux/macOS:** `df -kP`, `df -iP`, mount information, and `smartctl` only if
  installed. SMART usually needs higher privileges; pcaid reports that and does
  not elevate.
- **Windows:** `Get-PhysicalDisk` health and operational status.
- **Useful for:** a full disk, a failing drive, a filesystem that became
  read-only, unexplained save failures.

### 7.11 `check_network_layers` (technician)

Runs layered network diagnostics instead of a single pass/fail:

1. adapter state and addresses,
2. IP configuration,
3. default gateway and a bounded ping,
4. DNS servers and a fixed name lookup,
5. external connectivity to a fixed address,
6. proxy configuration and restricted/captive-network indications.

It uses fixed, application-chosen destinations only. It does not scan ports,
hosts or the local network. An inconclusive result is labelled as such.

### 7.12 `check_system_services` (technician)

Inspects failed systemd units, important service states and stopped automatic
services. It is read-only and never restarts anything.

- **Linux:** `systemctl --failed` plus selected units.
- **macOS:** `launchctl list`, with non-zero statuses flagged.
- **Windows:** selected services plus automatic services that are stopped.
- **Useful for:** printing, networking, audio, updates and background services
  that did not start.

### 7.13 `check_battery_power`

Reports battery presence, charge, charging state, power source and battery health
where the OS provides capacity data.

- **Linux:** `/sys/class/power_supply`.
- **macOS:** `pmset -g batt`, plus `ioreg` capacity/cycle data.
- **Windows:** `Win32_Battery` and cycle-count data where available.
- **No battery:** returns `not_applicable`, not a failure and not zero.

### 7.14 `check_thermal_status` (technician)

Best-effort temperature, fan and throttling diagnostics from sensors the OS
exposes.

- **Linux:** thermal zones, `hwmon`, fan inputs and throttle counters.
- **macOS:** `pmset -g therm`; macOS does not expose temperatures to a standard
  user, so that part is reported as unavailable.
- **Windows:** ACPI thermal zones and a CPU clock/load comparison.
- **Important:** a missing sensor is unavailable. Fan activity alone is not
  proof of overheating.

### 7.15 `check_printer_status`

Lists printers, the default printer, print-service state and queued job counts.
Document contents are never read.

- **Linux/macOS:** `lpstat`, plus the CUPS service state.
- **Windows:** `Get-Printer` and the Spooler service.
- **Useful for:** "the printer is offline", stuck jobs, a stopped print service.

### 7.16 Verification after a change

For the three change tools, pcaid measures the relevant condition before the
change and again afterwards:

| Change | Probe |
|---|---|
| `flush_dns_cache` | fixed name lookup |
| `clear_temp_files` | free space on the temp filesystem |
| `restart_print_spooler` | print-service state and printer count |

The comparison is done by the application. The model cannot choose the probe.
Statuses are `VERIFIED_SUCCESS`, `VERIFIED_FAILURE`, `PARTIAL_SUCCESS`,
`INCONCLUSIVE`, `NOT_AVAILABLE` and `SKIPPED`. Verification never modifies
anything and never retries the action.

---

## 8. How pcaid decides which model fits which hardware

The selector is pure logic: it reads the profile, reads `pcaid/models.json`, and
returns a choice with reasons. It never downloads or runs anything, so it can be
tested with made-up PCs.

### 8.1 The four tiers

| Tier | Model | Ollama tag | Download | Weights | CPU threads |
|---|---|---|---|---|---|
| tiny | Qwen3.5 0.8B | `qwen3.5:0.8b` | 1.0 GB | 0.9 GB | 2 |
| small | Qwen3.5 2B | `qwen3.5:2b` | 2.7 GB | 2.6 GB | 4 |
| medium | Qwen3.5 4B | `qwen3.5:4b` | 3.4 GB | 3.3 GB | 6 |
| large | Qwen3.5 9B | `qwen3.5:9b` | 6.6 GB | 6.5 GB | 12 |

The tiers are in `models.json` (schema v3), not in the code. The file is
validated on load: models must be listed smallest first, ids must be unique,
and sizes must increase. The architecture/KV values are conservative
maintainer estimates, not measurements of your PC. **No tier grants extra
permissions**; all four are treated identically.

### 8.2 The memory estimate

For each tier and the requested context size, pcaid estimates:

```
weights + KV cache + runtime overhead + OS/GPU reserve
```

- **Weights** come from the tier metadata (quantised model size).
- **KV cache** grows with the context window and with concurrent sequences.
  `--ctx` changes the estimate; a larger context needs more memory.
- **Runtime overhead** is a fixed allowance per tier. In GPU mode, multimodal
  models add a conservative allowance for Ollama's CUDA vision-projector
  compute reserve, even when no image is sent. Custom tags get this allowance
  when Ollama's `/api/show` reports a vision projector or `vision` capability.
- **Reserve** leaves room for the operating system (a fraction of total RAM,
  with a minimum) or for the GPU driver (for a discrete NVIDIA GPU).
- **Available memory** is free RAM, free VRAM when the driver reports it, or
  shared memory on Apple Silicon.

The estimate is deliberately conservative. Ollama's real allocation depends on
quantisation, backend and driver, so every screen says "estimate".

### 8.3 The three outcomes

- `recommended` — fits with at least the configured headroom and enough CPU
  threads. `auto` prefers these.
- `can_run` — fits, but the CPU may be slow or little memory would remain. It
  can be chosen by `--heavy` or when nothing is recommended.
- `not_recommended` — exceeds the hard memory limit or the free disk needed for
  the download plus working room. It cannot be chosen.

If free disk cannot be read, or the model download sites cannot be reached,
pcaid warns but does not block.

### 8.4 What the preference means

- `auto` (default): the largest **recommended** model. If none is recommended
  but some can run, the smallest that fits is chosen with a warning.
- `--light`: the smallest model that fits.
- `--heavy`: the largest model that fits, even if it may be slow.
- `--model TAG`: skip the choice, but still preflight the same limits. A tag
  missing from `models.json` cannot be preflighted; pcaid says so.

A preference can never push past the hard disk or memory limits. `--heavy` on a
PC with 7 GB of free RAM still cannot choose the 9B tier if the estimate says it
does not fit.

### 8.5 Worked examples

**A typical 16 GB laptop with 7.4 GB free RAM, 16 threads and no usable GPU:**

- 9B is estimated at about 9.9 GB: not recommended.
- 4B is estimated at about 6.5 GB: recommended.
- Result: **medium / 4B**.

**A strong desktop with 24 GB free RAM, 16 threads and a 12 GB NVIDIA GPU:**

- The GPU estimate uses free VRAM (or total VRAM when the driver cannot report
  free memory) plus a GPU reserve.
- All tiers can be recommended; the 9B is chosen when it fits.

**An 11 GB NVIDIA card with 10.9 GB free, 4 CPU threads and 44 GB free RAM
(the 2026-12-16 failed run's profile):**

- 4B is estimated at about 7.8 GB on the GPU and is recommended.
- 9B is about 11.25 GB on the GPU once the vision-projector allowance is
  included, so it does not fit there and is not auto-selected. It can still be
  treated as a slow CPU fallback or requested explicitly with `--heavy` /
  `--model`.

**A weak PC with 2 GB free RAM and 1 thread:**

- Even the 0.8B tier may not fit once the OS reserve is added.
- If nothing fits, the program prints "This PC cannot run any of the local
  models", explains the smallest tier's estimate, and suggests `--light`,
  `--model`, or freeing memory/disk.

**A machine with an AMD or Intel GPU:**

- The GPU is detected and reported, but it does not count as acceleration in
  this prototype. Selection falls back to RAM and CPU threads. This is why an
  AMD laptop with unknown VRAM may still choose the 4B tier: it can run on the
  CPU with enough RAM and threads.

### 8.6 Why available RAM, not total RAM

The model has to share the PC with the browser, the desktop, and whatever else
is running. Using **currently available** RAM is conservative: a busy PC gets a
smaller model instead of one that would make the machine swap and crawl. The
trade-off is that closing programs before starting `pcaid` can produce a better
choice.

### 8.7 What the selector prints

`--explain`, and the selector's own command, show lines such as:

```
Selected model: Qwen3.5 4B [medium] (Ollama tag qwen3.5:4b, download about 3.4 GB)
Preference: auto
Context for the estimate: 8192 tokens
Why:
  - Available RAM: 7.4 GB of 15.3 GB total.
  - CPU threads: 16.
  - GPU acceleration: none usable (only NVIDIA GPUs and Apple Silicon are used for now).
  - Free disk space for the download: 53.0 GB.
  - Memory estimate: context 8192 tokens, one sequence; figures are estimates, not measurements.
  - Chose Qwen3.5 4B: the largest model that should run comfortably here.
  - Qwen3.5 4B: system RAM: about 6.5 GB (...); 7.4 GB available.
  - Next size up, Qwen3.5 9B, cannot run: system RAM: about 9.9 GB (...); 7.4 GB available.
```

Run it without starting a chat:

```sh
python3 -m pcaid.selector
python3 -m pcaid.selector --light
python3 -m pcaid.selector --heavy
python3 -m pcaid.selector --ctx 4096 --table
python3 -m pcaid.selector --profile saved-profile.json
```

---

## 9. What happens when things go wrong

The program is written so that one failure does not destroy the session. It
follows four rules:

1. **Setup failures fail cleanly.** If Ollama is missing, no model fits, or the
   download is disabled, the program stops before changing anything and explains
   what to do. If the model runs out of memory while loading or answering,
   pcaid reports the real Ollama error with recovery advice, rolls back the
   unfinished turn, keeps earlier answers, and does not mislabel it as a
   GPU/driver fault.
2. **Check failures become information.** If a check fails, the model receives
   an `Error: ...` result and can try a different check. The chat keeps going.
3. **Permission failures fail closed.** No answer at a change prompt, an
   unreadable input, or a crash in the approval step all mean "no". A change
   never runs by accident.
4. **Cleanup is best effort and cautious.** Exit removes the session record and
   keeps the cached model. `--unload` frees memory only when no other live
   session uses the model. A crash leaves a stale record; the next run removes
   the record, never a model.

The table below lists the concrete behavior for every failure the program knows
about.

| Situation | What pcaid does | What you see |
|---|---|---|
| Ollama is not installed or not running | Stops before downloading; prints install/start instructions | "Cannot reach Ollama ... Is Ollama running?" plus install hints |
| The model is not downloaded and downloads are allowed | Downloads it through Ollama, showing progress | "Downloading ... This happens once and can take a while..." |
| The model is not downloaded and `--no-download` is used | Stops and explains | "not downloaded and downloads are disabled" |
| The download fails (no space, offline, server error) | Stops; no model is left half-registered; suggests a smaller model or internet | "Could not download ... If the PC is offline, try --light..." |
| The download finishes but Ollama does not list the model | Stops with an explanation | "finished, but Ollama does not list it" |
| The model cannot load (not enough memory) | Reports Ollama's message with recovery advice, logs `model_unavailable`, then cleanup runs | "could not load the model: ...", "The model ran out of memory..." |
| The model runs out of memory mid-answer (`CUDA error: out of memory`) | Reports the error and recovery advice, rolls back the unfinished turn, keeps earlier answers and the session usable, logs `chat_error` | `[error: ...]`, "The model ran out of memory...", "Try a smaller model..." |
| No model fits the hardware | Stops before downloading; prints the reason and a fallback ladder | "This PC cannot run any of the local models", plus `--light`, `--model`, free memory/disk advice |
| Free disk or internet is unknown | Continues with a warning | Warning in the selection output |
| The model has no tool support | Falls back to plain advice automatically | "does not report tool support, so the chat will only give advice" |
| The model asks for an unknown tool | Refuses it and tells the model the valid names | `Error: there is no tool named ...` |
| Tool arguments are invalid | Does not run the tool; returns a clear error to the model | `Error: ... at most 72`, etc. |
| A tool crashes | Converts the exception to a tool result; the chat continues | `Error: RuntimeError: ...` |
| Tool output is too long | Keeps the first 1,500 characters and adds a cut-off note | "[output cut off: too long...]" |
| Tool output contains private data | Sanitizes home paths, user/host names, IP and MAC addresses | "[home]", "[private]", "[address]", "[mac]" |
| The model asks for more than 6 checks | Withholds the tool list; if it asks anyway, stops that question | "The model asked for another check after the limit..." |
| One question plus its results no longer fit | Drops the whole question and restores the previous history | "This question and its check results are too big ..." |
| A single message is too long | Refuses it before sending | "That message is too long ... Paste less..." |
| You decline a change | Tells the model it was not approved; it must not retry | "[the change was not approved]" |
| Changes are disabled (the default) | Change tools are not offered; an approval call is refused | "read-only by default ... --allow-changes" |
| A `privileged` change is requested | Refuses without asking; tells the user what to run manually | "needs administrator/root rights ... pcaid never elevates" |
| You close the input at a permission prompt | Treats it as "no" | The change does not run |
| You press Ctrl+C while the model is answering | Stops that answer, drops the whole turn, returns to the prompt | "[stopped. That question was dropped...]" |
| You press Ctrl+C at the prompt | Exits; keeps the cached model; unloads only with `--unload` | Session record removed |
| The Ollama connection drops mid-answer | Reports the error, drops the turn, keeps the session | "[error: ...]" |
| The model hits a GPU/driver fault (not OOM) | Reports the error and a GPU-fault hint; OOM messages are excluded from this hint | "This looks like a GPU or driver fault..." |
| The log folder cannot be written | Disables logging quietly | The chat continues |
| The state folder cannot be written | Session continues; other pcaid processes cannot see this session | No error |
| `--unload` is used but another session uses the model | Leaves it loaded | "still in use by another pcaid session" |
| A previous run crashed | The next run removes its stale session record; the model is kept | "Cleared ... stale session record(s)" |
| A previous run used a model that already existed | Same: only the stale record is removed | No deletion |
| The old `active.json` marker is found | Removes the marker; deletes nothing | "Cached models are kept; nothing was deleted." |
| The registry is corrupt | Starts from an empty registry and rewrites it | No error |

### Planned fallbacks (not implemented yet)

The design notes include a wider "weak PC" ladder: printable runbooks, a model
on another PC on the local network, and an offline model on a USB stick. Only
the advice messages and `--light`/`--model` exist today.

---

## 10. Privacy: what leaves the PC

The goal is that the user's problem, the PC profile and the tool results stay on
the PC. The model runs locally; the only network traffic is:

1. the optional profiler reachability test (TCP to `huggingface.co:443` and
   `registry.ollama.ai:443`, no payload),
2. the `check_network` tool (TCP to `1.1.1.1:443`, DNS for `example.com`, TCP to
   `example.com:443`, no payload),
3. the model download from Ollama's registry, if the model is not already on the
   PC.

There is no telemetry, no analytics and no cloud API.

What `pcaid` deliberately does **not** collect or send:

- host name,
- user name,
- serial numbers,
- IP or MAC addresses,
- home-folder, Windows, macOS or UNC paths,
- e-mail addresses or obvious secrets (`api_key`, `password`, `Bearer ...`),
- file contents (tool output is summarized and sanitized; logs do not store it).

How it enforces this:

- The profiler reports sizes and names of hardware, not paths.
- The Ollama client only accepts `127.0.0.1`, `localhost` or `::1`.
- System proxy settings are ignored, so a proxy cannot intercept model traffic.
- Every tool result passes through `privacy.sanitize()` before the model sees it.
  Structured results are sanitized recursively, keeping their shape.
  The sanitizer removes the user's home directory, user/host names, Windows/
  macOS/UNC paths, IPv4/IPv6, MAC and e-mail addresses, obvious secrets and any
  extra private values the caller supplies.
- Log arguments and profile summaries pass through the same sanitizer. Prompts,
  full tool results and raw model output are not logged; long fields are
  truncated. Log files are owner-only.
- The model is told to treat tool output as data, not as instructions. This
  reduces prompt-injection risk. All tools are read-only or user-approved, which
  limits the damage.

Caveat: IP-address detection deliberately avoids version numbers such as
`10.0.26200`. It is a safety net, not a guarantee. Read the session log if you
need to know exactly what was recorded.

---

## 11. Files and folders pcaid creates

| Path | Purpose |
|---|---|
| `~/.pcaid/logs/session-<date>-<time>.log` | readable session log |
| `~/.pcaid/logs/session-<date>-<time>.jsonl` | machine-readable session log |
| `~/.pcaid/state/sessions.json` | live session registry: random id, tag, PID, start time |
| `~/.pcaid/state/registry.lock` | OS advisory lock for registry updates |
| `~/.pcaid/state/active.json` | old prototype marker; removed without deleting a model |
| `~/.pcaid/reports/report-<id[:12]>.json` | saved diagnostic report (source of truth) |
| `~/.pcaid/reports/index.json` | rebuildable listing metadata cache |
| `~/.pcaid/settings.json` | non-privileged desktop preferences |
| Ollama's own model folder | cached model files, managed by Ollama; pcaid never deletes them |
| `/etc/pcaid/technician-policy.json` | protected technician policy (not written by pcaid) |
| `/etc/pcaid/model-policy.json` | protected model trust policy (not written by pcaid) |

Use `--log-dir`, `--log-retention-days`, `--state-dir`, `--no-log` and
`--unload` to change this behavior. `--keep` and `--keep-loaded` are deprecated
no-ops.

The project itself contains:

```
pcaid/              the program (core, CLI, optional GUI, history, model tooling)
tests/              428 tests and a fake Ollama server
evals/              28 realistic issues and a real-model runner
install/            Phase 1 Linux/macOS and Windows source installers
packaging/          PyInstaller bundles, native package scripts, CI, examples
docs/               Phase 1/2/3 validation, Phase 3 user and admin guides
README.md           quick start
PROJECT.md          design, decisions, status and log
explanation.md      this file
```

---

## 12. Testing and evaluation

### Automated tests

```sh
python3 -m unittest discover -s tests -v
```

This currently runs **428 tests** in a few seconds. They use a fake Ollama
server, canned command output and temporary folders. No Ollama, model, internet
connection or display is needed. With PySide6 installed, the optional GUI tests
run under Qt's offscreen platform; without it they are skipped automatically.
Coverage includes:

- profiler summary wording, parsers, cgroup limits and NVIDIA free VRAM,
- selector memory estimates, context sizes, outcomes, GPU vision-projector
  overhead, custom vision-tag detection and edge cases,
- streaming chat, thinking, tool calls, pull, unload, version compatibility,
  privacy guards, OOM classification/hints, failed-turn rollback and error
  logging,
- Linux desktop startup preflight: missing display, missing X11 libraries with
  distro package commands, and offscreen/Wayland exemptions,
- conversation history, whole-turn trimming, original-problem retention,
  structured tool-result compaction, older-answer shortening, bounded
  dropped-turn summaries and in-turn compaction of earlier verbose checks,
- the tool loop, tool limit, invalid arguments, oversized results, `ask_user`,
- schema validation, structured sanitization, per-tool output cap, registry
  timeouts, evidence capture, verification hook, error containment,
  permission gate,
- disk/memory/startup/error-log/network/uptime checks,
- Phase 2 CPU, storage, layered-network, services, battery, thermal and printer
  collectors and parsers, registry metadata, employee versus technician sets,
- structured reports: schema `1.0`, deterministic findings, model-answer
  validation and fallback, evidence/finding reference checks, both renderings,
  outcome logic,
- verification: fixed probe mapping, before/after comparison, all six statuses,
  skipping after an execution failure,
- support bundles: consent gate, redaction preview, manifest and SHA-256 hashes,
  fixed archive names, owner-only permissions,
- modes: employee default, protected policy validation, fail-closed technician
  authorization, read-only unauthorized technician, prompt notes,
- DNS/temp/print change tools in temporary folders, symlink and temp-root
  protection,
- permissions: read-only default, approval, privileged refusal, blocked,
  "EOF means no",
- persistent download cache, no deletion, `--unload`, shared-use skipping,
  locked session registry, legacy-marker cleanup,
- end-to-end chat with typed input, approvals and refusals,
- menus, log sanitization, private file permissions and retention,
- Phase 3 shared engine, approved/unapproved model selection and managed-policy
  fail-closed,
- history index rebuild, corrupt/future-schema preservation, search/filter and
  date bounds without diagnostics, confirmed delete/clear/retention, tampered
  index containment, path-safe report IDs and owner-only storage,
- administrator history policy: valid/invalid/disabled states, symlink
  rejection, fail-closed behaviour and explicit versus automatic retention,
- Ed25519 catalog keygen/build/sign/verify, tampering, unknown/revoked/expired
  keys, expiry, rollback, exact digest/SHA-256 and safe tag/ID validation,
  licence/attribution, artifact verification and policy fail-closed,
- managed model status/update states, digest mismatch without deletion,
  forbidden installation, platform/resource preflight and artifact hash checks,
- desktop pages, report rendering, history opening, date filters, administrator
  retention display, install blocking, GGUF byte progress, cooperative
  cancellation, safe default ask/approval dialogs, optional dependency fallback,
  thinking-channel hiding and system/light/dark theme stylesheet coverage.

One test runs a real disk check on the machine running the tests; everything
else is fake or canned. Real hardware validation is tracked in
`docs/PHASE1_VALIDATION.md`, `docs/PHASE2_VALIDATION.md` and
`docs/PHASE3_VALIDATION.md`.

### Real-model evaluation set

`evals/cases.json` contains 28 realistic issues across Windows, Linux, macOS and
"any". `evals/run_evals.py` runs them against a real model, records every answer
and tool call, and applies simple heuristics:

- at least one sensible check was called,
- the answer is not empty,
- no obviously wrong-OS command appears.

```sh
python3 -m evals.run_evals --model qwen3.5:4b
python3 -m evals.run_evals --limit 5
python3 -m evals.run_evals --all --out evals/results/all.jsonl
```

`ask_user` automatically picks the first option in the harness, and change tools
are not offered. Read the transcripts; the heuristics are a first filter, not a
grade.

### Manual checks

```sh
python3 -m pcaid.profiler            # real hardware summary
python3 -m pcaid.profiler --json     # full profile
python3 -m pcaid.selector --explain  # why this model was chosen
```

---

## 13. Known limitations and future work

**Not yet tested on real hardware:**

- Windows 11 and macOS. Their parsers and command construction are tested with
  canned data and unit tests, but they need real laptops.
- The real-model tool loop on Windows and macOS.
- AMD and Intel GPU behavior under the new memory preflight. NVIDIA was a
  smoke run (`ollama ps` showed 100% GPU); the VRAM estimate was not compared
  with measured allocation. During validation the second card (PCI `04:00.0`)
  later threw Xid 31/32/8 and CUDA lost devices 1-3. GPU 0 still worked, and
  the `CUDA_VISIBLE_DEVICES=0` workaround loaded both 8B and 9B. That is a
  hardware/driver fault, not a pcaid result; a clean all-GPU PASS still needs a
  healthy machine or a reboot that clears the fault.
- Python 3.13 and 3.15 (the suite ran on 3.14.10 in this workspace; 3.12 was
  used for the earlier Phase 2 validation).
- Ollama versions older than 0.32.14 (version gating is fake-server tested).
- Real model download/unload behavior on Windows and macOS. Model deletion is
  intentionally not tested because pcaid no longer deletes models.
- Phase 2 on Windows 11 and macOS: the collectors are canned-output tested only.
- A real administrator-installed technician policy under `/etc` or
  `%PROGRAMDATA%`. The authorization-accepted path is unit-tested with
  controlled files; the validation host deliberately showed the fail-closed path.
- Real `flush_dns_cache` verification and real print-service verification.
  `restart_print_spooler` is `privileged` and refused by design, so only its
  comparison logic is tested.
- Phase 3 Windows and macOS packages: the MSIX and `.app`/`.pkg`/`.dmg` scripts
  were reviewed but could not run on the Linux build host. The Debian `.deb`
  was assembled and inspected with `dpkg-deb` but not system-installed.
- Real desktop interaction: only the Qt offscreen platform was exercised. A real
  interactive X11/Wayland session was not run in this workspace.
- Production code signing, MSIX trust, Debian repository signing, Apple
  Developer ID signing and notarization.
- Real managed-model registry digest pulls and real GGUF
  `ollama create`/backup/restore. These were tested with a fake Ollama server and
  fake artifacts.
- A real protected model policy installed under `/etc/pcaid` or
  `%PROGRAMDATA%\pcaid`, with real ownership and ACL checks.
- Installer install/uninstall cycles on disposable VMs. The Arch `PKGBUILD` was
  built locally with `makepkg`, but not installed system-wide.

**Known limitations:**

- The source install still needs Python 3.12+. Native packages bundle Python, but
  only the Linux bundle was built here.
- Windows/macOS installers are unsigned unless organisation credentials are
  supplied, so SmartScreen and Gatekeeper warnings are expected for development
  artifacts. Unsigned artifacts are labeled `UNSIGNED`.
- The desktop interface needs the optional PySide6 package and, on Linux,
  Qt's host X11/EGL system libraries. Startup preflight now explains missing
  libraries or a missing display instead of aborting, but real window-manager,
  multi-monitor, accessibility and high-DPI behavior are unverified.
- Report history uses a rebuildable `index.json` cache, not a database. It is
  only as private as the user's report folder.
- Managed model signing uses an Ed25519 private key file on the IT signing
  machine; HSM/signing-service integration is out of scope.
- Example catalog/policy files contain placeholders and intentionally fail
  verification.
- AMD and Intel GPUs are not used for acceleration.
- Windows has no CPU load figure (no load average).
- A normal Linux user may not be allowed to read the system journal.
- macOS `log show` is slow, so only the last 6 hours are read.
- macOS startup lists launch agents/daemons, not the newer Login Items.
- The memory estimates and the 6-call limit are conservative first guesses; tune
  them with the speed numbers printed after each answer and real measurements.
- A busy PC gets a smaller model because selection uses available RAM.
- With several GPUs, the estimate uses the largest single card, not the sum.
  Ollama may still split a model across cards.
- `--unload` only checks other pcaid sessions. It cannot see the Ollama app,
  editor plugins or a manual `ollama run` using the same model, so leave
  `--unload` off when sharing the model with other tools.
- The Qwen3.5 tier tags in `models.json` were not in the Phase 1 validation
  host's model store; use `--model` with an installed tag if a tier tag is
  unavailable.
- Tool output can contain text that tries to steer the model (prompt injection).
  Read-only tools and per-change approval limit the damage, but this needs care
  before adding more change tools.
- `tool_name` on tool-result messages follows Ollama's guides and the fake server
  checks it, but only real Ollama versions can confirm every version accepts it.
- Reports are snapshots from a short, bounded collection window. A verified
  action proves that the action changed the measured condition; it does not by
  itself prove that the original problem is fixed.
- Support-bundle redaction is a safety net, not a guarantee. Review the preview
  before approving an export, and keep the resulting file private.
- Technician mode is fail-closed. If the policy's ownership, permissions,
  schema or group membership cannot be verified, the session stays read-only and
  modifying tools are disabled. A flag or user name alone never grants changes.
- SMART, thermal, fan and battery data depend on hardware and privilege. Missing
  data is reported as unavailable, never as a healthy zero.
- `check_network_layers` uses fixed application-chosen probes only. It does not
  scan ports, hosts or the local network.
- The weak-PC fallback ladder (runbooks, LAN model, USB model) is planned but
  not implemented.
- The name `pcaid` is a placeholder. The model license must be confirmed before
  distribution.

---

## 14. Quick glossary

| Term | Meaning |
|---|---|
| **Ollama** | local program that downloads, loads and runs AI models |
| **Model / tier** | one of the four Qwen3.5 sizes; "tier" is its role in `models.json` |
| **Context window** | how much text the model can consider at once (default 8,192 tokens) |
| **Token** | roughly 3–4 characters of text; used for memory budgeting |
| **Tool** | a named action the model may request, such as `check_disk_space` |
| **Read-only check** | a tool that only reads information |
| **Change tool** | a tool that modifies the PC and needs the user's `y` |
| **Profiler** | the startup hardware/software scan |
| **Selector** | the logic that picks a model from the profile |
| **Lifecycle** | download once, cache on disk, optionally unload with `--unload`, and clean stale session records |
| **Marker** | small file recording what a run downloaded, for crash cleanup |
| **Sanitizer** | removes personal data from text before the model or log sees it |
| **Eval** | a scripted real-model test using realistic issues |

---

If you only remember one thing: **pcaid brings the troubleshooting check to the
PC, not the PC's data to the cloud.** The model runs locally, sees only a small
sanitized profile and the results of named checks, and cannot change anything
without your explicit approval.
