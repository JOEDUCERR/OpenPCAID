# Phase 1 validation

_Last updated: 2026-12-03_

This file records what was actually run for Phase 1 and what was not. It does not
claim results from hardware that was unavailable. The status words are used
strictly:

| Status | Meaning |
|---|---|
| **PASS (automated)** | A test ran in this workspace and passed. It may still use a fake server or canned data. |
| **PASS (real hardware)** | The action ran on the named real machine/OS/device. |
| **FAIL** | A run failed. Details and the failing command are included. |
| **NOT TESTED** | No run was possible in this environment. |
| **BLOCKED** | The required hardware/OS/runtime was not available in this environment. |

## 1. Environment actually used

| Item | Value |
|---|---|
| Host OS | Arch Linux, kernel `7.3.6-arch1-2`, x86_64 (`arch-laptop`) |
| Python | **3.14.10** (`/usr/bin/python3`) |
| Other Python versions | **None installed locally.** 3.12, 3.13 and 3.15 are NOT TESTED. |
| Ollama | **0.40.19** installed and running |
| Ollama model store | **Empty** (`ollama list` showed only the header) |
| NVIDIA GPU | **Not present** (`nvidia-smi` not found) |
| Other GPUs | No NVIDIA/AMD/Intel GPU validation was possible |
| RAM | about 19.3 GiB total, about 14.3 GiB available during the check |
| Windows 11 / macOS | **Not available** in this environment |

The selector's real-machine probe on this host produced:

```
Selected model: Qwen3.5 4B [medium] (Ollama tag qwen3.5:4b, download about 3.4 GB)
Preference: auto
Context for the estimate: 8192 tokens
Why:
  - Available RAM: 14.3 GB of 19.3 GB total.
  - CPU threads: 8.
  - GPU acceleration: none usable (only NVIDIA GPUs and Apple Silicon are used for now).
  - Free disk space for the download: 9.6 GB.
  - Memory estimate: context 8192 tokens, one sequence; figures are estimates, not measurements.
  - Chose Qwen3.5 4B: the largest model that should run comfortably here.
  ...
```

This shows the preflight works on one real Linux profile. It is **not** a
real-model run: no model was downloaded.

## 2. Automated test result

Command, from the repository root:

```sh
python3 -m unittest discover -s tests -v
```

Actual result on 2026-12-03:

```
Ran 249 tests in 1.902s

OK
```

That is **PASS (automated)** on Linux/Python 3.14.10. The suite uses the fake
Ollama server, canned command output and temporary folders. It does not prove
real Ollama behavior, real Windows/macOS behavior, real GPU behavior, or real
model quality.

## 3. Task matrix

| Phase 1 task | Linux / Python 3.14 (automated) | Real Windows 11 | Real macOS | NVIDIA | AMD / Intel | Notes |
|---|---|---|---|---|---|---|
| 1. Model selection and memory estimation | **PASS (automated)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | `tests/test_selector.py`; real profile probe in section 1. Architecture/KV values are estimates. |
| 2. Model caching and concurrency-safe lifecycle | **PASS (automated)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | `tests/test_runtime.py` covers persistent cache, no delete, `--unload`, shared-use skip, stale records. POSIX lock is exercised; Windows `msvcrt` lock is NOT TESTED. |
| 3. Permission separation from OS privileges | **PASS (automated)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | `tests/test_permissions.py`, `tests/test_toolbox.py`, `tests/test_actions.py`. No sudo/UAC/runas path exists. Real admin/standard-user behavior is NOT TESTED. |
| 4. Python and Ollama compatibility | **PASS (automated, 3.14)**; 3.12/3.13/3.15 **NOT TESTED** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | Version guard, installers, `parse_version`, capability gating and fake-server contract are tested. Ollama 0.40.19 was reachable; older versions are NOT TESTED. |
| 5. Logging and privacy | **PASS (automated)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | Sanitizer, structured redaction, `0600`/`0700` best-effort permissions and retention are tested on Linux. Windows ACL behavior is NOT TESTED. |
| 6. Real-hardware validation | **BLOCKED** | BLOCKED | BLOCKED | BLOCKED | BLOCKED | No Windows/macOS machine, no NVIDIA GPU, no AMD/Intel test path, empty Ollama model store. |

## 4. What the automated tests prove

- The selector computes weights + KV cache + runtime overhead + reserve, honours
  `--ctx`, reports `recommended` / `can_run` / `not_recommended`, and never lets
  a preference exceed the hard limits.
- A missing model is downloaded once and kept. `finish()` never calls Ollama's
  delete API. `--unload` is skipped while another live session uses the tag.
- The session registry is updated under an OS advisory lock, is written
  atomically, ignores a corrupt file, and removes stale records without touching
  a model.
- Permission classes are attached to tools, all four tiers are treated
  identically, read-only is the default, `--no-changes` wins, and `privileged`
  is refused without asking the user.
- `clear_temp_files` skips symlinks and non-regular files, re-checks
  device/inode, walks parent components with `O_NOFOLLOW` on POSIX, and never
  removes a temp root.
- Subprocesses are never run through a shell; `shell=True` is refused.
- Ollama version parsing, capability gating and the `tool_name` message shape are
  covered by the fake server.
- The sanitizer removes names, home paths, Windows/macOS/UNC paths, IPv4/IPv6,
  MAC, e-mail and obvious secrets; structured values keep their shape.
- Log files are created with owner-only permissions where the OS supports
  `chmod`, prompts/full results are omitted, and old pcaid logs are removed by
  the retention policy.

## 5. Exact commands for the remaining real-hardware validation

Run these from the repository root. Record the command, the output and the date.
Do not mark a row PASS unless the command actually ran on that machine.

### 5.1 Python version matrix (any OS)

Repeat for every installed stable CPython version. Do not use prereleases.

Linux/macOS:

```sh
python3.12 -m unittest discover -s tests -v
python3.13 -m unittest discover -s tests -v
python3.14 -m unittest discover -s tests -v
```

Windows PowerShell (the `py` launcher is the reliable way to select a version):

```powershell
py -3.12 -m unittest discover -s tests -v
py -3.13 -m unittest discover -s tests -v
py -3.14 -m unittest discover -s tests -v
```

Then verify the package guard and version:

```sh
python3.12 -c "import pcaid; print(pcaid.__version__)"
```

Expected: a printed version such as `0.5.0`; an interpreter below 3.12 must stop
with the "requires Python 3.12 or newer" message.

### 5.2 Linux real hardware and real model (this host class)

```sh
python3 --version
ollama --version
ollama list
python3 -m pcaid.selector --table
python3 -m pcaid.profiler
python3 -m pcaid.profiler --json
```

Then download a real model once:

```sh
ollama pull qwen3.5:4b
ollama list
```

Run a read-only session, then exit with `/exit`:

```sh
python3 -m pcaid --explain --no-changes "the laptop has been slow since yesterday"
```

After exit, verify the persistent-cache policy:

```sh
ollama list                 # qwen3.5:4b must still be present
ollama ps                   # by default the model should still be loaded
```

Run again with explicit memory release:

```sh
python3 -m pcaid --unload "check my network"
ollama ps                   # the model should be unloaded when no other pcaid session uses it
```

Concurrency check (two terminals, same PC):

```sh
# terminal 1
python3 -m pcaid --unload "first session"

# terminal 2, while terminal 1 is still at the prompt
python3 -m pcaid --unload "second session"
```

Exit terminal 1 first. Expected: pcaid says the model is still in use by another
session and leaves it loaded. Exit terminal 2; the model may then unload.

Permission checks:

```sh
python3 -m pcaid --allow-changes "clear old temporary files"
# at the prompt: /tools
# ask the model to use clear_temp_files with days=7, max_mb=500
# say "n" at the preview: the change must not run
# repeat and say "y": the preview must show scope, warning and undo
```

Then confirm the precedence rule:

```sh
python3 -m pcaid --allow-changes --no-changes "disk is full"
# at the prompt: /tools
# expected: no flush_dns_cache, clear_temp_files or restart_print_spooler
```

Privileged refusal check:

```sh
python3 -m pcaid --allow-changes "the printer queue is stuck"
# ask the model to use restart_print_spooler
# expected: refused, with an administrator/root explanation; no sudo/UAC prompt
```

Log checks:

```sh
ls -l ~/.pcaid/logs
stat -c '%a %n' ~/.pcaid/logs ~/.pcaid/logs/session-*.log ~/.pcaid/logs/session-*.jsonl
python3 - <<'PY'
import json, pathlib
for path in pathlib.Path.home().joinpath(".pcaid/logs").glob("session-*.jsonl"):
    for line in path.read_text(encoding="utf-8").splitlines():
        json.loads(line)
print("jsonl ok")
PY
```

Expected: folder mode `700`, files mode `600`; no prompt text, full tool output
or raw model output in the `.log`/`.jsonl` files.

### 5.3 Windows 11

```powershell
py -3.14 --version
py -3.14 -m unittest discover -s tests -v
```

Install Ollama from <https://ollama.com/download>, start it, then:

```powershell
ollama --version
ollama pull qwen3.5:4b
ollama list
py -3.14 -m pcaid.profiler
py -3.14 -m pcaid.profiler --json
py -3.14 -m pcaid.selector --table --explain
py -3.14 -m pcaid --explain "my laptop is slow"
```

Windows-specific checks:

1. **Selector memory:** compare the output with Task Manager's available memory.
   The preflight must use available memory, not total.
2. **GPU:** on an NVIDIA machine, check that `nvidia-smi` is found and the
   selector prints the NVIDIA line with free VRAM.
3. **Temp cleanup (disposable VM):** run `py -3.14 -m pcaid --allow-changes ...`,
   ask for `clear_temp_files(days=7, max_mb=100)`, inspect the preview, decline
   once, then approve. Confirm `%TEMP%` itself still exists and that a test
   junction/symlink was not followed.
4. **Privileged refusal:** request `restart_print_spooler`; it must be refused
   with no UAC prompt and no service restart.
5. **Registry lock:** start two pcaid sessions; one should see the other in
   `%USERPROFILE%\.pcaid\state\sessions.json`, and the unload check must skip.
6. **Log ACL:** run `icacls "%USERPROFILE%\.pcaid\logs"` and
   `icacls "%USERPROFILE%\.pcaid\logs\session-*.log"`. Record whether only the
   current user and SYSTEM/Administrators can read them. Python's `chmod` is
   only best-effort on Windows; this row is NOT TESTED until this command is run.
7. **No shell:** inspect tests and code (`grep -n "shell=" pcaid/checks.py`) or
   run `py -3.14 -m unittest tests.test_checks -v`.

### 5.4 macOS (Intel and Apple Silicon)

```sh
python3.12 --version
python3.12 -m unittest discover -s tests -v
brew install ollama        # or install the app from https://ollama.com/download
ollama serve &             # or start the app
ollama pull qwen3.5:4b
ollama list
python3.12 -m pcaid.profiler
python3.12 -m pcaid.profiler --json
python3.12 -m pcaid.selector --table --explain
python3.12 -m pcaid --explain "wi-fi drops after sleep"
```

macOS-specific checks:

1. **Apple Silicon memory:** on an M-series Mac, the selector must print
   "Apple Silicon (shares system memory)" and use the unified-memory estimate.
2. **Intel Mac:** the selector must fall back to system RAM/CPU threads.
3. **Temp cleanup:** run in a disposable user account/VM. Confirm symlinks in
   `/var/folders/.../T` or `$TMPDIR` are not followed and the temp root survives.
4. **Print service:** `restart_print_spooler` must be refused as privileged; no
   `sudo` prompt.
5. **Log permissions:** `stat -f '%Lp %N' ~/.pcaid/logs ~/.pcaid/logs/session-*`
   (expect `700` and `600`).
6. **DNS tool:** `flush_dns_cache` is approval-required; approve it once on a
   disposable machine and record whether macOS asks for admin rights. If it does,
   the tool should be reclassified as privileged rather than elevated.

### 5.5 NVIDIA GPU

```sh
nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv
python3 -m pcaid.selector --table
python3 -m pcaid --explain "the screen stutters in games"
ollama ps
```

Expected: the selector prints the NVIDIA GPU, total VRAM and free VRAM; it uses
free VRAM when the driver reports it. `ollama ps` shows the CPU/GPU split after
the model loads. Record the numbers; they are the first real test of the GPU
estimate.

### 5.6 AMD or Intel GPU

```sh
python3 -m pcaid.profiler --json
python3 -m pcaid.selector --table
```

Expected for this prototype: the GPU may be listed by the profiler, but the
selector says "none usable (only NVIDIA GPUs and Apple Silicon are used for
now)" and chooses from RAM/CPU threads. A PASS here means "did not wrongly claim
AMD/Intel acceleration", not "GPU acceleration works".

### 5.7 Older Ollama versions

Use a disposable VM or container; do not downgrade the user's daily Ollama.

```sh
ollama --version
python3 -m pcaid --no-download "test"
```

Expected with a version below 0.6.4: a warning that tool support cannot be
verified, and advice-only mode. Expected with 0.6.4 to 0.9.x: tools work, but the
loaded context length may be unknown. Record the exact version and output. This
row is **NOT TESTED** until an older version is actually run.

## 6. Record template

Copy this table into the final validation note and fill it with actual runs:

| Date | OS / version | Python | Ollama | Hardware | Command | Result | Evidence |
|---|---|---|---|---|---|---|---|
|  |  |  |  |  |  | PASS / FAIL / NOT TESTED / BLOCKED |  |

## 7. Known validation gaps after Phase 1

- Real model download, load, tool call and unload: **not run** in Phase 1
  because the local Ollama model store was empty.
- Windows 11: **not run**.
- macOS Intel and Apple Silicon: **not run**.
- NVIDIA, AMD and Intel GPU behavior: **not run**.
- Python 3.12, 3.13 and 3.15: **not run** (only 3.14.10 installed).
- Ollama versions older than 0.40.19: **not run**.
- Windows ACLs for log files: **not run**; `chmod(0o600)` is best-effort there.
- Real admin/standard-user permission behavior on Windows/macOS: **not run**.
- The 28-case evaluation set against a real model: **not run**.
