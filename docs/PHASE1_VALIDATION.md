# Phase 1 validation

_Last updated: 2026-12-04_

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
| Host OS | Ubuntu 24.04.4 LTS, kernel `7.0.0-29-generic`, x86_64 |
| Python | **3.12.3** (`/usr/bin/python3`) |
| Other Python versions | 3.13, 3.14 and 3.15 are **NOT TESTED** (not installed here). |
| Ollama | **0.32.14** installed and running |
| Ollama model store | 6 models already present; `qwen3:8b` (5.2 GB) used for the real runs |
| NVIDIA GPU | 4 x NVIDIA GeForce GTX 1080 Ti, 11.0 GB each; driver reported 10.9 GB free per card |
| Other GPUs | No AMD/Intel GPU validation was possible |
| RAM | about 47.0 GiB total, about 43.9 GiB available during the check |
| Windows 11 / macOS | **Not available** in this environment |

The selector's real-machine probe on this host produced:

```
Selected model: Qwen3.5 9B [large] (Ollama tag qwen3.5:9b, download about 6.6 GB)
Preference: auto
Context for the estimate: 8192 tokens
Why:
  - Available RAM: 43.9 GB of 47.0 GB total.
  - CPU threads: 4.
  - GPU acceleration: NVIDIA GPU with 11.0 GB VRAM (10.9 GB free).
  - Free disk space for the download: 140.2 GB.
  - Memory estimate: context 8192 tokens, one sequence; figures are estimates, not measurements.
  - Chose Qwen3.5 9B: the largest model that should run comfortably here.
  - Qwen3.5 9B: GPU memory: about 8.8 GB (6.5 weights + 0.2 KV cache at
    8192 tokens + 0.9 runtime + 1.1 reserve); 10.9 GB available.
```

This shows the preflight works on one real Linux profile. It chose the 9B tier,
which is not downloaded on this host, so the selector itself did not download
anything. The real-model runs used the already-downloaded `qwen3:8b` tag and
are recorded in section 2.1.

## 2. Automated test result

Command, from the repository root:

```sh
python3 -m unittest discover -s tests -v
```

Actual result on 2026-12-04:

```
Ran 272 tests in 3.749s

OK
```

That is **PASS (automated)** on Linux/Python 3.12.3. The suite uses the fake
Ollama server, canned command output and temporary folders. It does not prove
real Windows/macOS behavior or real model quality; the real-model smoke runs
are listed separately below.

### 2.1 Real Linux model runs (2026-12-04)

All three runs used the already-downloaded `qwen3:8b` tag, so no model was
downloaded or deleted. Ollama was 0.32.14.

1. Plain chat, no tools:

   ```sh
   printf '/exit\n' | python3 -m pcaid --no-network --no-tools \
       --model qwen3:8b --ctx 2048 --no-stats --plain \
       "Reply with exactly OK and nothing else."
   ```

   Result: **PASS**. The custom-tag preflight estimated 6.7 GB and reported
   10.9 GB free VRAM; the model loaded in 43 s and answered `OK`. `ollama ps`
   showed `qwen3:8b` loaded at 100% GPU with context 2048, and `ollama list`
   still showed it after exit.

2. Real read-only tool call:

   ```sh
   printf '/exit\n' | python3 -m pcaid --no-network --no-changes \
       --model qwen3:8b --ctx 4096 --no-stats --plain \
       "Use the disk space check once, then tell me in one sentence how much free space the root filesystem has."
   ```

   Result: **PASS**. The model called `check_disk_space` once, the tool ran on
   the real PC, and the answer reported 141 GB free (the profiler reported
   140.2 GB at the same time).

3. Real unload:

   ```sh
   printf '/exit\n' | python3 -m pcaid --no-network --no-tools \
       --model qwen3:8b --ctx 2048 --no-stats --plain --unload "Say OK."
   ```

   Result: **PASS**. pcaid printed "Model unloaded from memory (--unload)."
   `ollama ps` was then empty, while `ollama list` still showed `qwen3:8b`.
   This confirms the cache-versus-memory policy on real hardware.

These are smoke runs, not a hardware matrix: they do not test Windows, macOS,
AMD/Intel GPUs, older Ollama versions, an approved change, or the 2B/0.8B
tiers.

### 2.2 Real Linux GPU fault observed during validation (2026-12-04)

After the smoke runs above, the default `pcaid "my pc is hanging..."` run chose
the 9B tier and downloaded `qwen3.5:9b` (6.6 GB). Loading it failed inside
Ollama with:

```
cudaMalloc failed: CUDA-capable device(s) is/are busy or unavailable
alloc_tensor_range: failed to allocate CUDA0 buffer of size 5046011904
error loading model: unable to allocate CUDA0 buffer
```

`nvidia-smi` still showed all four cards idle, so this was not a memory
shortage. The kernel log showed the actual cause on the second card, PCI
`04:00.0` (Gigabyte GTX 1080 Ti, UUID `GPU-94e1e039-...cbf489`):

```
NVRM: Xid (PCI:0000:04:00): 32, pid=899, name=nvidia-persiste
NVRM: Xid (PCI:0000:04:00): 32, pid=1060091, name=llama-server
NVRM: Xid (PCI:0000:04:00): 31 ... MMU Fault: ENGINE GRAPHICS ... FAULT_PDE
NVRM: Xid (PCI:0000:04:00): 8, pid=1060983, name=llama-server
NVRM: Xid (PCI:0000:04:00): 8, pid=1061273, name=llama-server
```

A direct CUDA probe (`cudaSetDevice` + a 64 MB `cudaMalloc` + a one-block
kernel) reported:

- device 0 (PCI `01:00.0`): every call succeeds;
- devices 1, 2 and 3: `CUDA-capable device(s) is/are busy or unavailable`.

`qwen3:8b`, which had passed in section 2.1, also failed after the fault. This
is a **hardware/driver fault on the second card**, not a pcaid or model-selection
defect. Xid 8 plus a saturated PCIe replay counter (`Replays Since Reset:
65535`) on `04:00.0` point at a failing card, slot or riser.

Workaround verified without a reboot: a temporary Ollama server started with
`CUDA_VISIBLE_DEVICES=0` loaded both `qwen3:8b` and `qwen3.5:9b` on the healthy
card and generated tokens. `qwen3.5:9b` used 5.6 GB of VRAM at 4096 context.
Recommended recovery: reboot, re-test all four cards with the probe, and if Xid
8 returns on `04:00.0`, remove that card or move it to another slot.

pcaid now prints a GPU-fault hint (check `nvidia-smi` and
`journalctl -k | grep -i xid`; try `CUDA_VISIBLE_DEVICES=0`) when a load error
mentions CUDA/GPU/Xid. It does not try to repair the driver.

## 3. Task matrix

| Phase 1 task | Linux / Python 3.12.3 (automated) | Real Linux model run | Real Windows 11 | Real macOS | NVIDIA | AMD / Intel | Notes |
|---|---|---|---|---|---|---|---|
| 1. Model selection and memory estimation | **PASS (automated)** | **PASS (real profile)** | NOT TESTED | NOT TESTED | **PASS (real profile)** | NOT TESTED | `tests/test_selector.py`; real profile probe in section 1. KV cache is now computed from architecture fields. Architecture values are still estimates. |
| 2. Model caching and concurrency-safe lifecycle | **PASS (automated)** | **PASS (real model)** | NOT TESTED | NOT TESTED | **PASS (real model)** | NOT TESTED | `tests/test_runtime.py` covers persistent cache, no delete, `--unload`, shared-use skip, stale/PID-reuse records, per-model lock. Real run: `qwen3:8b` stayed cached after exit and `--unload` freed it. Windows `msvcrt` lock is NOT TESTED. |
| 3. Permission separation from OS privileges | **PASS (automated)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | `tests/test_permissions.py`, `tests/test_toolbox.py`, `tests/test_actions.py`, including approval-bound temp targets. No sudo/UAC/runas path exists. Real admin/standard-user behavior is NOT TESTED. |
| 4. Python and Ollama compatibility | **PASS (automated, 3.12.3)**; 3.13/3.14/3.15 **NOT TESTED** | **PASS (Ollama 0.32.14)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | Version guard, installers, `parse_version`, capability gating, malformed replies and fake-server contract are tested. Ollama 0.32.14 was reachable; older versions are NOT TESTED. |
| 5. Logging and privacy | **PASS (automated)** | **PASS (real files)** | NOT TESTED | NOT TESTED | NOT TESTED | NOT TESTED | Sanitizer, structured redaction, `0600`/`0700` permissions and retention are tested on Linux and checked on real log files. Windows ACL behavior is NOT TESTED. |
| 6. Real-hardware validation | **PASS (Linux)** | **PASS then FAIL (hardware)** | BLOCKED | BLOCKED | **PARTIAL: earlier PASS, later FAIL on GPU 1** | BLOCKED | Real Linux chat, tool call and `--unload` passed before the fault. A later default 9B run failed when GPU 1 (PCI `04:00.0`) threw Xid 31/32/8; GPU 0 still works and the `CUDA_VISIBLE_DEVICES=0` workaround passed (section 2.2). Windows/macOS/AMD/Intel remain blocked. |

## 4. What the automated tests prove

- The selector computes weights + KV cache + runtime overhead + reserve. The KV
  cache is derived from `full_attention_layers`, `kv_heads`, `head_dim` and
  `kv_cache_bytes_per_element` when present, with the precomputed value and a
  conservative default as fallbacks. It honours `--ctx`, reports
  `recommended` / `can_run` / `not_recommended`, warns when the requested
  context exceeds the model maximum, and never lets a preference exceed the
  hard limits.
- A missing model is downloaded once and kept. `finish()` never calls Ollama's
  delete API. `--unload` is skipped while another live session uses the tag.
  Check-and-download is serialized per model with an OS advisory lock, so two
  sessions starting together pull only once.
- The session registry is updated under an OS advisory lock, is written
  atomically, ignores a corrupt file, stores a process start time to detect PID
  reuse, and removes stale records without touching a model. Registry and lock
  files are owner-only (`0600`) in a `0700` folder.
- Permission classes are attached to tools, all four tiers are treated
  identically, read-only is the default, `--no-changes` wins, and `privileged`
  is refused without asking the user.
- `clear_temp_files` binds the exact file list shown in the preview to the
  approved action, so a file created after the preview is not deleted. It only
  offers files owned by the current user (important because `/tmp` is shared),
  skips symlinks and non-regular files, re-checks device/inode, walks parent
  components with `O_NOFOLLOW` on POSIX, and never removes a temp root.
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

Note: the tier tags in `models.json` are the Qwen3.5 family. They were not in
this host's model store, so the smoke runs used the installed `qwen3:8b` tag
through `--model` (which now gets a preflight from Ollama metadata). If a tier
tag is not published for your Ollama version, use an installed tag with
`--model`.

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

- Real model download **was run** (`qwen3.5:9b`, 6.6 GB). Real load, plain
  chat, one read-only tool call and `--unload` **were run** on Linux
  (section 2.1).
- The default all-GPU path **fails** on this host because GPU 1 (PCI
  `04:00.0`) has Xid 31/32/8 faults. The fault is hardware/driver, not pcaid.
  GPU 0 works and the `CUDA_VISIBLE_DEVICES=0` workaround passed (section 2.2).
  A clean NVIDIA PASS needs a healthy machine or a reboot that clears the
  fault.
- An approved change (`flush_dns_cache`, `clear_temp_files`,
  `restart_print_spooler`) against a real model: **not run**. The temp-cleanup
  logic is covered in disposable folders by automated tests.
- Windows 11: **not run**.
- macOS Intel and Apple Silicon: **not run**.
- AMD and Intel GPU behavior: **not run**. NVIDIA was exercised only as a
  smoke run (`ollama ps` showed 100% GPU); the selector's VRAM estimate was not
  compared with measured allocation.
- Python 3.13, 3.14 and 3.15: **not run** (only 3.12.3 installed).
- Ollama versions older than 0.32.14: **not run**.
- Windows ACLs for log files: **not run**; `chmod(0o600)` is best-effort there.
- Real admin/standard-user permission behavior on Windows/macOS: **not run**.
- The 28-case evaluation set against a real model: **not run**.
