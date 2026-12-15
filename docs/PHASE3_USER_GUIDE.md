# pcaid Phase 3 user guide

This guide is for employees who use the pcaid desktop application or terminal.
It covers the guided interface, approvals, questions, saved reports and the
Models screen. IT-specific deployment is in
[PHASE3_ADMIN_GUIDE.md](PHASE3_ADMIN_GUIDE.md).

## What pcaid does

pcaid checks this computer and explains the result with a local AI model. The
model runs on the same PC through Ollama. Your problem description and the
check results are not uploaded.

pcaid can:

- collect read-only facts about the PC,
- explain what it found,
- ask you a short question when the PC cannot answer it,
- offer a fix with an exact preview, and
- save a structured report locally when you ask.

pcaid cannot run an unrestricted shell, elevate itself to administrator/root,
change something without your approval, or delete a model automatically.

## Install and start

Your organisation may provide a signed installer, or you may run from a Python
checkout. The desktop application needs the optional PySide6 package:

```sh
python3 -m pip install "pcaid[gui]"
pcaid-gui
```

From a source checkout on Ubuntu/Debian, `python` may not exist; use `python3`
and a virtual environment if you prefer a clean setup:

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[gui]"  # or: python3 -m pip install PySide6
pcaid-gui                           # installed console script
python3 -m pcaid.gui                # Linux / macOS, without installing the script
python3 -m pcaid --gui              # same
py -3 -m pcaid.gui                  # Windows
py -3 -m pcaid --gui                # same
```

`python3 -m pcaid-gui` does **not** work because the console script name
contains a hyphen; use `pcaid-gui`, `pcaid --gui` or `python3 -m pcaid.gui`.
On Windows use `py -3 -m pip` instead of `python3 -m pip`.

On Linux, PySide6's X11 platform plugin also needs system libraries that pip
does not install. If one is missing, pcaid prints the exact package command
instead of letting Qt abort:

```sh
sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1            # Ubuntu/Debian
sudo dnf install xcb-util-cursor libxkbcommon-x11 mesa-libEGL mesa-libGL     # Fedora/RHEL
sudo pacman -S xcb-util-cursor libxkbcommon-x11 libglvnd                     # Arch
```

In a Wayland session, `QT_QPA_PLATFORM=wayland pcaid-gui` can avoid the X11
packages. In a console or SSH session with no graphical display, pcaid explains
the problem and points to the terminal interface instead of aborting.

The terminal interface works without PySide6:

```sh
pcaid "my laptop is slow"                      # installed launcher / pip entry point
python3 -m pcaid "my laptop is slow"           # source checkout (Linux / macOS)
py -3 -m pcaid "my laptop is slow"             # source checkout (Windows)
```

`pcaid --gui` and `python3 -m pcaid --gui` (or `py -3 -m pcaid --gui` on
Windows) are equivalent shortcuts. If PySide6 is missing, they print the
install command instead of crashing.

You also need Ollama 0.6.4 or newer installed and running. pcaid does not
install Ollama and does not start it for you.

## Home screen

The Home screen shows:

- the current mode (Employee, or IT technician),
- whether Ollama is reachable,
- the selected local model and whether it is installed,
- problem categories such as slow performance, network, applications,
  printer, battery, storage and hardware,
- a free-text problem box.

Choosing a category fills in an example description. Edit it so it matches
what you actually see, then choose **Start diagnosis**.

The recent-reports list is read-only. Double-clicking a report opens it without
running any new check.

## A guided session

1. pcaid profiles the PC and prepares the local model. If the model is missing
   it may download once, which can take several minutes. A progress bar shows
   download activity when Ollama reports it.
2. The model asks for one or more read-only checks. The **Diagnostic progress**
   table shows the real tool name, whether it is running, and its measured
   duration. A row is never marked complete before it actually finishes.
3. If more information is needed, a question dialog appears. Choose an option
   or type your own answer. Closing the dialog leaves the question unanswered;
   pcaid does not invent an answer.
4. If a change is proposed, an **Action requires approval** dialog shows the
   exact preview. **Reject** is the default. Closing the window rejects. A
   change is never executed without an explicit **Approve**.
5. When the answer is complete, a structured report is built from measured
   evidence, not only from the model's prose.

You can ask follow-up questions in the same session. The model can use the
same bounded tools, still with the same approval rules.

### Long conversations and memory

The local model has a fixed context window (8,192 tokens by default). In a long
session pcaid keeps it from filling up quickly:

- Older verbose check results are compacted to their short summary, status and
  warnings/errors, and long older answers are shortened before any whole turn is
  dropped. Earlier verbose results in the current question are compacted the
  same way, while the freshest check result stays complete for the model.
- If whole turns still need to be dropped, pcaid keeps a short bounded summary
  of them and preserves your original problem in the system prompt.
- The terminal status line and `/info` show an estimated context size. `/reset`
  in the terminal forgets the conversation while keeping the PC facts and your
  original problem.

If a single very large question still cannot fit, pcaid tells you the question
was dropped and asks for a narrower question or a reset. Nothing is uploaded.

### When the model runs out of memory

If Ollama reports `out of memory` (including `CUDA error: out of memory`), pcaid
keeps your earlier answers, discards the unfinished question so it is not sent
again, and shows recovery advice instead of calling it a GPU fault. The session
stays usable in the terminal and desktop. Try again with a smaller model
(`--light` or `--model qwen3.5:4b` in the terminal; choose a lighter model in
Settings in the desktop), close other programs using the GPU, or check
`nvidia-smi` for another process using the same card. If the card is busy,
point Ollama at a free card and restart it. pcaid never deletes cached models.

### Stopping safely

**Stop session** asks the session to stop after the current bounded step.
pcaid does not force-kill a check, and it does not start a new privileged
operation after you press stop. If a check is still finishing, wait a moment.

Closing the window during a session asks for confirmation and uses the same
safe stop. If a step cannot finish in the shutdown grace period, pcaid refuses
to force-kill it and asks you to try again shortly.

### Modes

- **Employee** is the default. Read-only diagnostics and approved changes are
  available.
- **IT technician** shows more detail. The mode is only *authorized* when a
  protected administrator policy is present and valid. Without it, pcaid still
  shows detailed read-only diagnostics but disables modifying tools. A GUI
  setting or command-line flag is not proof of authorization.

Technician status is shown on Home and in Settings. The application never
elevates OS privileges.

## Reports

A report contains:

- the problem summary and category,
- measured checks and their evidence,
- findings with severity,
- approved actions, execution result and post-fix verification,
- the model's answer and the application's own assessment,
- platform facts without host name, user name, serial number or address.

The report is **not saved automatically**. Choose **Save report** or
**Save report to history**. Conversation text is not saved as part of the
report, and the full chat transcript is not retained automatically.

### Report views

- **Summary** is the employee view: plain language, findings and next steps.
- **Findings** lists severity, category, status and description.
- **Technician** is the detailed view, available read-only without a protected
  policy.
- **Evidence** shows checks, warnings, errors and structured data.
- **Actions** shows approval, execution and verification status.

Reports are snapshots from a short collection window. A verified action proves
that the measured condition changed; it does not by itself prove that the
original problem is gone.

## History

Open **History** to browse saved reports. pcaid reads the existing report
folder:

```text
~/.pcaid/reports/
```

The folder uses owner-only permissions (`0700` on POSIX, user-only ACLs on
Windows where available); report files are `0600` on POSIX. A small
`index.json` beside the reports is only a rebuildable cache of metadata such as
date, issue summary, category, outcome, mode and file name. If the index is
missing or corrupt, pcaid rebuilds it from the report files.

### Search and filter

Search matches issue summaries and report IDs. Filters cover category, result,
mode and operating system, plus optional **From** and **To** dates. Selecting a
row previews the report; opening it is read-only and runs no diagnostics.

### Compatibility warnings

If a report was written by a newer pcaid schema or is damaged, pcaid preserves
the original file and shows a compatibility warning. It does not silently
rewrite, migrate or delete it. Export it unchanged to IT if you need help.

### Export a support bundle

Select a report and choose **Export selected** (or **Export support bundle** in
Reports):

1. pcaid shows a privacy preview of what the bundle will contain.
2. You must tick the consent box.
3. Choose a local destination.
4. pcaid writes a redacted ZIP with a manifest and SHA-256 hashes.

Nothing is uploaded. The bundle does not include raw system logs, the full
conversation or an environment dump, but redaction is a safety net. Review the
preview before sharing it.

### Delete and retention

- **Delete selected** requires confirmation and deletes only the selected
  report files inside the report folder.
- **Clear all history** requires typing `DELETE`.
- Retention is opt-in. A positive number in Settings means "delete saved
  reports older than this many days" and still requires explicit confirmation
  before anything is deleted.
- `0` means keep indefinitely.
- Your organisation may install a protected history policy. When it is valid,
  Settings shows its retention period. If `auto_apply` is false (the default),
  nothing is deleted until you press **Apply administrator retention**. If an
  administrator deliberately set `"auto_apply": true`, pcaid applies that
  established policy once when the app starts and reports how many expired
  reports were removed.
- An invalid or unsafe history policy is shown as **FAILED VALIDATION** and
  causes no deletion at all.

Opening a report never deletes, rewrites or migrates another report.

## Models

The **Models** screen shows the local model situation:

- **Standalone** means no administrator model policy is installed. Normal
  pcaid selection and the existing Ollama cache are used.
- **Organization-managed** means IT controls an approved catalog. Only approved
  models are shown. A catalog signature, key validity, expiry and rollback
  version are verified before use.
- If the policy or catalog is invalid, pcaid fails closed. Diagnosis cannot
  start with an unapproved model and the Models screen will not install one.
- If policy requires preinstallation, installation is disabled in the GUI;
  ask IT to install the approved model.
- An installed model whose digest differs from the approved catalog is marked
  as an update, not silently overwritten. Updates require administrator
  approval by policy.

pcaid never deletes a working model automatically. A managed update creates a
backup tag and restores it if verification fails.

## Settings

Settings contains non-privileged preferences:

- theme: follow system, light or dark,
- preferred mode: employee or IT technician (technician still needs the
  protected policy),
- model preference for standalone pcaid: automatic, lightest or largest,
- report retention days (0 keeps indefinitely),
- whether to show raw check output in the transcript,
- links to the report and log folders,
- policy, catalog and selected-model information.

Raw check output is sanitized but may still contain private details. Leave it
off unless you need it for a specific diagnosis, and do not paste it into a
public issue.

## Privacy and safety

- No telemetry, cloud inference or web dashboard.
- No conversation is retained automatically.
- The model only receives sanitized check output; host/user names, home paths
  and obvious addresses are removed.
- The model never gets an unrestricted shell.
- All change tools are fixed, previewed, permission-gated and verified.
- OS privilege elevation is never automatic.
- Reports and settings are local and owner-only where the OS supports it.
- The Ollama address must be a loopback address; a remote Ollama server is
  refused.

## Troubleshooting the application

**"PySide6 is not installed"**: install `pcaid[gui]` or use the terminal.

**Qt platform plugin "xcb" / missing `libxcb-cursor.so.0`**: install Qt's
Linux X11 runtime packages (`sudo apt install libxcb-cursor0 libxkbcommon-x11-0
libegl1 libgl1` on Ubuntu/Debian, or the `dnf`/`pacman` equivalents printed by
pcaid), try `QT_QPA_PLATFORM=wayland pcaid-gui` in a Wayland session, or use
the terminal. pcaid prints this guidance before Qt starts.

**No graphical display**: run `pcaid-gui` from a desktop session, or use
`pcaid "problem"` / `python3 -m pcaid "problem"` in a console or SSH session.
`python3 -m pcaid-gui` is not a valid module invocation; use `pcaid-gui` or
`python3 -m pcaid.gui`.

**Ollama is not available**: start Ollama, then refresh. On Linux, check
`ollama serve`; on Windows/macOS, start the Ollama app.

**The model ran out of memory**: pcaid shows the real Ollama error and recovery
advice. Try a smaller/light model, close other GPU users, check `nvidia-smi`,
and restart Ollama if it is pinned to a busy card. The unfinished question is
discarded; earlier answers are kept and pcaid does not delete cached models.

**No approved model**: ask IT to preinstall one, or use the Models screen if
policy allows endpoint installation.

**Managed catalog cannot be verified**: pcaid is failing closed. Do not try to
bypass it. Ask IT to check the policy, catalog signature, key validity, expiry
and catalog version.

**A report is marked preserved / unsupported**: do not edit it. Export it
unchanged for IT or open it with the pcaid version that created it.

**The window does not update during a check**: checks run in a background
thread; look at the progress table and status line. Stop only if a bounded
check is taking unreasonably long.

## Terminal equivalents

| Task | Command |
| --- | --- |
| Diagnose | `pcaid "problem"` (or `python3 -m pcaid "problem"` from a checkout) |
| Read-only | `pcaid --no-changes "problem"` |
| Allow changes (still approved) | `pcaid --allow-changes "problem"` |
| Plain advice | `pcaid --no-tools "question"` |
| Save report | `/report save` inside the chat |
| Export report | `/export-report [PATH]` |
| Desktop | `pcaid-gui`, `pcaid --gui` or `python3 -m pcaid.gui` |
| Model status (IT) | `pcaid-model-admin status` |

The terminal interface remains fully functional without the desktop package.
