# Phase 2 validation

_Last updated: 2026-12-04_

This file records what was actually run for Phase 2. It is a test log, not a
claim that every platform works. Rows marked **NOT TESTED** or **BLOCKED** are
requirements that still need a real machine or a real OS privilege.

Phase 2 adds expanded diagnostics, structured reports, post-fix verification,
support-bundle export, and employee/technician modes. It does **not** add a GUI,
dashboard, remote management, telemetry or cloud inference.

---

## 1. Environment actually used

| Item | Value |
|---|---|
| OS | Ubuntu 24.04.4 LTS |
| Kernel | Linux 7.0.0-29-generic |
| Python | 3.12.3 |
| Ollama | 0.32.14 |
| Model used for smoke runs | `qwen3:8b` (already cached) |
| RAM | 46 GiB total, about 44 GiB available during the runs |
| GPU | 4 x NVIDIA GTX 1080 Ti (the Phase 1 validation host) |
| Install mode | run from the repository with `python3 -m pcaid` |

Windows 11, macOS, Python 3.13/3.14/3.15 and AMD/Intel GPU acceleration were
**not available** in this environment. They remain **NOT TESTED**.

---

## 2. Automated test result

Command:

```sh
python3 -m unittest discover -s tests
```

Observed result on 2026-12-04:

```text
Ran 343 tests in 4.024s

OK
```

The suite is standard-library only and uses a fake Ollama server, canned
command output and temporary folders. It does not need Ollama, a model or
internet access. One existing test still performs a real disk check on the
machine running the suite.

Phase 2 test files added or extended:

| File | Covers |
|---|---|
| `tests/test_diagnostics.py` | parsers, collectors, registry metadata, employee/technician tool sets, structured evidence, output caps |
| `tests/test_reports.py` | report schema, deterministic findings, model-answer validation and fallback, employee/technician renderings, verification outcomes, save permissions |
| `tests/test_verification.py` | fixed probe mapping, before/after comparisons, every verification status, no callables in metadata |
| `tests/test_support_bundle.py` | consent gate, redaction preview, manifest and SHA-256 hashes, safe archive names, restrictive permissions |
| `tests/test_modes.py` | employee default, protected policy loading, fail-closed technician authorization, prompt notes, chat mode wiring |

---

## 3. Real Linux diagnostic run

Every Phase 2 diagnostic tool was built for `platform.system() == "Linux"` in
technician mode and executed through the real `Toolbox` (not a direct function
call). This exercises argument validation, the per-tool timeout wrapper,
structured evidence capture, sanitization and output capping.

Observed result:

| Tool | Toolbox result | Structured status | Warnings |
|---|---|---|---|
| `check_disk_space` | ok | `success` | 1 (SMART unavailable) |
| `check_memory_and_programs` | ok | `success` | 0 |
| `check_startup_programs` | ok | `success` | 0 |
| `check_recent_errors` | ok | `success` | 0 |
| `check_network` | ok | `success` | 0 |
| `check_uptime_and_reboot` | ok | `success` | 0 |
| `check_cpu_performance` | ok | `success` | 0 |
| `check_storage_health` | ok | `success` | 1 (SMART unavailable) |
| `check_network_layers` | ok | `success` | 0 |
| `check_system_services` | ok | `success` | 0 |
| `check_battery_power` | ok | `not_applicable` | 0 (desktop has no battery) |
| `check_thermal_status` | ok | `success` | 0 |
| `check_printer_status` | ok | `success` | 0 |

The registry reported 14 entries including `ask_user`. Each entry contained
`name`, `description`, `arguments` (JSON schema), `category`, `supported_os`,
`permission`, `timeout_seconds`, `output_limit`, `privacy`, `availability`,
`failure_behavior` and `detail_level`.

Example real values from that run:

- CPU: `CPU overall: 3.3%; load 1/5/15 min: 0.12/0.23/0.16`.
- Storage: 8 filesystems, highest use `/` at 68.0%.
- Network: layered assessment `OK`.
- Services: `no failed units`.
- Thermal: hottest readable sensor `x86_pkg_temp: 39.0 C`.
- Printer: 0 printers, 0 pending jobs.

A report built from those 13 real check results validated with **no schema
errors**. It produced one finding (`ISSUE_IDENTIFIED`) from the storage
evidence and rendered successfully in both employee and technician form.

---

## 4. Real Ollama smoke runs

### 4.1 Technician view without a policy (fail-closed)

Command (abridged):

```sh
printf '/report technician\n/report save\n/export-report /tmp/opencode/pcaid-smoke-employee.zip\n/exit\n' |
  python3 -m pcaid --no-network --no-changes --mode technician \
    --model qwen3:8b --ctx 4096 --no-stats --plain --unload \
    "Use check_cpu_performance once, then tell me in one sentence the CPU utilisation and the top process."
```

Observed:

- pcaid printed: `Technician view requested, but authorization could not be
  verified (...). Detailed read-only diagnostics are available; modifying
  operations are disabled.`
- The model called `check_cpu_performance` once.
- The real measurement was `CPU overall: 3.3%`, with `ps` listed as the top
  process.
- `/report technician` rendered the full technician report with schema `1.0`.
- `/report save` wrote `~/.pcaid/reports/report-728762e83b08.json`.
- `/export-report` showed the privacy preview and then **cancelled** because no
  approval was entered. Nothing was written.

This confirms that `--mode technician` alone does not grant modification
authority and that detailed read-only diagnostics still work.

### 4.2 Interactive support-bundle consent

The saved report was exported through the CLI with an interactive `y`:

```sh
printf 'y\n' | python3 -m pcaid export-report --plain \
  --out /tmp/opencode/pcaid-smoke-technician.zip --overwrite
```

Observed:

- The preview was printed first.
- After `y`, pcaid wrote the bundle.
- `inspect_bundle()` read the manifest: bundle schema `1.0`, export mode
  `technician`, 8 hashed files, every SHA-256 value 64 hex characters.
- File permissions were `-rw-------` (`0600`).
- Nothing was uploaded.

### 4.3 Real approved change and independent verification

A dedicated temp folder was used so the test could not touch unrelated files:

```sh
mkdir -p /tmp/opencode/pcaid-temp-test2
dd if=/dev/zero of=/tmp/opencode/pcaid-temp-test2/old-1.tmp bs=1M count=1
dd if=/dev/zero of=/tmp/opencode/pcaid-temp-test2/old-2.tmp bs=1M count=1
touch -d '3 days ago' /tmp/opencode/pcaid-temp-test2/old-*.tmp

printf 'y\n/report technician\n/exit\n' |
  TMPDIR=/tmp/opencode/pcaid-temp-test2 \
  python3 -m pcaid --no-network --allow-changes --model qwen3:8b \
    --ctx 4096 --no-stats --plain --unload \
    "Call the clear_temp_files tool exactly once with days=1 and max_mb=10, then tell me in one sentence what happened."
```

Observed:

- The preview listed exactly 2 files, 2.0 MB, owned by the current user, with
  the dedicated folder as scope.
- After `y`, the tool deleted both files.
- Verification measured the temp filesystem before and after:
  - before: `free_bytes: 144187752448`
  - after: `free_bytes: 144189849600`
  - delta: `2097152` bytes (exactly 2 MiB)
- Verification status: `VERIFIED_SUCCESS`.
- Report outcome: `ISSUE_PARTIALLY_RESOLVED`, with the explicit reason that an
  approved action was verified but no diagnostic check established a baseline.
- The assessment said: `No diagnostic checks were completed, so no condition
  was assessed.`
- The temp folder was empty afterwards.

This is a real application-controlled before/after verification, not a model
claim. The model's sentence agreed with the measured result, but the report
kept the measurement and the interpretation separate.

---

## 5. Requirement matrix

| Requirement | Result | Evidence |
|---|---|---|
| Expanded OS-aware diagnostics with argument validation | **PASS on Linux**; Windows/macOS parsers are canned-output tested only | 13 tools executed through the real Toolbox on Linux |
| Registry metadata: name, description, category, OS, permission, schema, timeout, output limit, privacy, availability, failure behaviour | **PASS** | 14 entries, all fields present |
| Read-only diagnostics and no shell | **PASS** | all diagnostic tools are `read_only`; execution is list-based and `shell=True` is rejected in `checks._run` |
| Honest unavailable measurements | **PASS** | no battery returned `not_applicable`; missing SMART produced a warning, not a zero |
| Structured report schema/version | **PASS** | schema `1.0`; validation returned `[]` for real and synthetic reports |
| Measured evidence separate from model interpretation | **PASS** | model JSON with an invented evidence reference was rejected and the deterministic report kept |
| Evidence/finding reference validation | **PASS** | unknown finding, contradicting-evidence, assessment-evidence and recommendation references are rejected by `validate_report()` |
| Employee and technician renderings from one report model | **PASS** | both renderers used the same report object |
| Action to verification mapping | **PASS** | `flush_dns_cache`, `clear_temp_files`, `restart_print_spooler` are mapped in `verification.py`; all statuses are unit tested |
| Real before/after verification | **PASS for `clear_temp_files` on Linux** | `VERIFIED_SUCCESS`, 2 MiB measured increase |
| No automatic retry or modification during verification | **PASS** | verification probes are read-only; unit tests cover execution-failure skipping |
| Support bundle with manifest, SHA-256, preview, consent, safe zip, restrictive permissions, no upload | **PASS on Linux** | 8 hashed files, `0600`, interactive consent, fixed archive names |
| Employee mode default | **PASS** | `--mode` defaults to `employee`; real runs printed `Mode: Employee` |
| `--mode technician` | **PASS** | real technician run used detailed read-only tools |
| Technician not authorized by flag/username alone | **PASS** | no policy on the validation host produced a read-only technician session |
| Protected technician policy and fail-closed behaviour | **PASS in unit tests**; real OS policy install **NOT TESTED** | `tests/test_modes.py` |
| Unauthorized technician keeps enhanced read-only diagnostics, modifications disabled | **PASS** | real run plus `tests/test_modes.py` |
| OS privileges independent of pcaid mode | **PASS by design** | pcaid never elevates; `privileged` tools are refused |
| No Phase 3 features (GUI, dashboard, remote management, telemetry, cloud inference) | **PASS** | none added |

---

## 6. Not tested or blocked

These are real gaps, not passes.

| Item | Status | Why |
|---|---|---|
| Windows 11 collectors, registry metadata and service queries | **NOT TESTED** | no Windows 11 machine in this environment |
| macOS collectors (`pmset`, `ioreg`, `launchctl`, `scutil`) | **NOT TESTED** | no Mac in this environment |
| Real `flush_dns_cache` verification | **NOT TESTED** | unit-tested comparison only; a real run depends on the host DNS service and privileges |
| Real `restart_print_spooler` verification | **BLOCKED by design on this host** | the tool is `privileged` and pcaid refuses to elevate; comparison logic is unit-tested |
| Protected `/etc/pcaid/technician-policy.json` on a real Linux/macOS install | **NOT TESTED** | unit tests use controlled policy files and mocks; no administrator policy was installed on the host |
| `%PROGRAMDATA%\pcaid\technician-policy.json` ACL check | **NOT TESTED** | requires Windows 11 |
| Python 3.13, 3.14 and 3.15 | **NOT TESTED** | not installed here |
| AMD/Intel GPU acceleration | **NOT TESTED / out of scope** | pcaid only counts NVIDIA and Apple Silicon |
| Real Windows/macOS support-bundle export and file permissions | **NOT TESTED** | Linux export tested; Windows ACL behaviour still needs a real machine |
| Full 28-case evaluation batch against a real model | **NOT TESTED** | not run in Phase 2 |

---

## 7. Exact commands for the remaining validation

### 7.1 Windows 11

```powershell
python --version
python -m unittest discover -s tests -v

python -m pcaid --no-network --no-changes --mode technician --model qwen3:8b "Use check_storage_health once and summarise the disks."
# at the prompt:
# /report technician
# /report save
# /export-report %USERPROFILE%\Desktop\pcaid-support.zip
# /exit
```

Expected: Windows collectors return structured results, the report validates,
the bundle is written with owner-only access, and no UAC prompt appears.

### 7.2 macOS

```sh
python3 --version
python3 -m unittest discover -s tests -v

python3 -m pcaid --no-network --no-changes --mode technician --model qwen3:8b \
  "Use check_thermal_status and check_battery_power once and summarise them."
# at the prompt:
# /report technician
# /report save
# /export-report ~/Desktop/pcaid-support.zip
# /exit
```

### 7.3 Protected technician policy (Linux/macOS)

```sh
sudo install -d -m 0755 /etc/pcaid
sudo tee /etc/pcaid/technician-policy.json >/dev/null <<'JSON'
{
  "version": 1,
  "enabled": true,
  "allowed_users": ["your-login-name"],
  "allowed_groups": [],
  "allow_modifications": false
}
JSON
sudo chown root:root /etc/pcaid/technician-policy.json
sudo chmod 0644 /etc/pcaid/technician-policy.json

python3 -m pcaid --mode technician "check my network"
# at the prompt:
# /mode
```

Expected: `/mode` says authorization verified. With
`"allow_modifications": false`, `--allow-changes` must still leave the session
read-only.

Negative tests:

```sh
# world-writable policy must be rejected
sudo chmod 0666 /etc/pcaid/technician-policy.json
python3 -m pcaid --mode technician "check my network"
# /mode must say NOT verified and modifications disabled

# wrong owner must be rejected
sudo chown nobody /etc/pcaid/technician-policy.json
python3 -m pcaid --mode technician "check my network"
```

### 7.4 Real DNS verification

Only on a disposable machine or a machine where clearing the DNS cache is
acceptable:

```sh
python3 -m pcaid --allow-changes --model qwen3:8b \
  "Call flush_dns_cache once, then tell me what happened."
# approve with y, then /report technician
```

Expected: `VERIFIED_SUCCESS` if name resolution changed from failed to working,
`PARTIAL_SUCCESS` if it worked both before and after, `VERIFIED_FAILURE` if it
still fails, and `NOT_AVAILABLE` if a measurement could not be taken.

### 7.5 Python version matrix

```sh
for v in 3.13 3.14 3.15; do
  command -v python$v >/dev/null || { echo "python$v NOT INSTALLED"; continue; }
  python$v -m unittest discover -s tests -v
done
```

---

## 8. Validation notes and limitations

- The real approved-change test used `clear_temp_files` only. The other two
  verification mappings were exercised by unit tests, not by a real OS change.
- The Linux host has no battery, so `check_battery_power` correctly returned
  `not_applicable`; battery health and wear logic is covered by canned tests.
- SMART data was unavailable to the normal user on this host. The report
  recorded that as a warning instead of inventing a healthy status.
- The technician policy on this host was not installed under `/etc`; the real
  run deliberately showed the fail-closed path. The authorization-accepted path
  is unit-tested with controlled files.
- Support-bundle redaction markers are a safety net, not a guarantee. The
  preview and the explicit consent step remain the primary control.
- A report is a snapshot from a short, bounded collection window. A verified
  action proves that the action changed the measured condition; it does not by
  itself prove that the user's original problem is fixed.
