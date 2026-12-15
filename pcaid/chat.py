"""
chat.py - the troubleshooting chat: setup, tool loop and terminal loop.

What happens, in order:
  1. Profile this PC (profiler.py); the summary becomes permanent context.
  2. Pick a model (selector.py), or use the one given with --model.
  3. Talk to the Ollama server on this PC; download the model if needed.
  4. Load the model into memory, telling the user while it waits.
  5. Chat. The model can run the read-only checks, ask the user questions, and
     (only with --allow-changes) propose changes that the user must approve.
  6. On exit: leave the cached model on disk. It is also left loaded unless
     --unload is given, because other clients may share it.

Examples (run from the project root):
    python -m pcaid "my laptop is very slow since yesterday"
    python -m pcaid                         # asks for the problem first
    python -m pcaid --light "no sound"      # force the lightest model
    python -m pcaid --model qwen3.5:2b      # skip the selector
    python -m pcaid --no-tools "printer"    # plain advice, no PC access
    python -m pcaid --no-changes "disk full"  # read-only: no change tools

The terminal UI is deliberately plain (ui.py); step 6 can replace it without
touching the session or tool code.
"""
from __future__ import annotations

import argparse
import sys
import time
from typing import Optional

from .logbook import LogBook
from .modes import EMPLOYEE, TECHNICIAN, resolve_mode
from .ollama_client import (DEFAULT_URL, ChatChunk, OllamaClient, OllamaError,
                            is_out_of_memory, out_of_memory_hint)
from .profiler import collect_profile, summarize
from .prompts import build_system_prompt
from .reports import latest_report, load_report, save_report
from .runtime import Lifecycle
from .selector import (assess_model, find_model, format_selection, load_models,
                       select_model, spec_from_ollama)
from .services import (build_session_report, build_toolbox, export_preview,
                       render_report, write_support_bundle)
from .session import (DEFAULT_MAX_TOOL_CALLS, DEFAULT_NUM_CTX, MessageTooLong,
                      Notice, Session, SessionStats, ToolDone, ToolStart)
from .support_bundle import ExportError
from .ui import Console

HELP_TEXT = """\
Commands:
  /help     show this help
  /info     show the model, context size, tools and log file
  /tools    list the tools the model may use
  /system   show the instructions and PC facts given to the model
  /log      show where this session is logged
  /reset    forget the conversation (keeps the PC facts and the original problem)
  /report   show the diagnostic report (add "technician" for the detailed view, or "save" to store it)
  /export-report [PATH]  export a redacted support bundle after a privacy preview
  /mode     show the active mode and whether technician authorization was verified
  /exit     quit  (Ctrl+C at the prompt also quits; Ctrl+C during an answer stops it)"""


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------

def _parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pcaid",
        description="Troubleshoot this PC with a local AI model.",
    )
    parser.add_argument("issue", nargs="*", help="describe the problem (asked for if left out)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--light", action="store_true", help="use the lightest model")
    group.add_argument("--heavy", action="store_true", help="use the largest model that fits")
    parser.add_argument("--model", metavar="TAG", help="use this Ollama model instead of choosing one")
    parser.add_argument("--ctx", type=int, default=DEFAULT_NUM_CTX, metavar="TOKENS",
                        help=f"context window size (default {DEFAULT_NUM_CTX})")
    parser.add_argument("--think", choices=("off", "on"), default="off",
                        help="let models that support it reason before answering (slower; default off)")
    parser.add_argument("--no-tools", action="store_true",
                        help="plain chat: the model cannot run checks or change anything")
    parser.add_argument("--allow-changes", action="store_true",
                        help="offer change tools (each one still needs your approval)")
    parser.add_argument("--no-changes", action="store_true",
                        help="read-only; this always wins, even with --allow-changes")
    parser.add_argument("--show-tool-output", action="store_true",
                        help="print the raw result of every check")
    parser.add_argument("--no-stats", action="store_true",
                        help="hide the speed/context line after each answer")
    parser.add_argument("--keep-loaded", action="store_true",
                        help="deprecated: the model is left loaded by default")
    parser.add_argument("--unload", action="store_true",
                        help="free the model from memory on exit (skipped if another session uses it)")
    parser.add_argument("--keep", action="store_true",
                        help="deprecated: downloaded models are always kept (Ollama cache)")
    parser.add_argument("--no-download", action="store_true",
                        help="do not download a missing model; explain instead")
    parser.add_argument("--max-tools", type=int, default=DEFAULT_MAX_TOOL_CALLS, metavar="N",
                        help=f"maximum tool calls per question (default {DEFAULT_MAX_TOOL_CALLS})")
    parser.add_argument("--ollama-url", default=DEFAULT_URL,
                        help=f"local Ollama address (default {DEFAULT_URL})")
    parser.add_argument("--log-dir", metavar="DIR",
                        help="where to write session logs (default ~/.pcaid/logs)")
    parser.add_argument("--log-retention-days", type=int, default=30, metavar="N",
                        help="delete pcaid session logs older than N days (default 30)")
    parser.add_argument("--state-dir", metavar="DIR",
                        help="where to keep the session registry (default ~/.pcaid/state)")
    parser.add_argument("--no-log", action="store_true", help="do not write a session log")
    parser.add_argument("--plain", action="store_true", help="no colours")
    parser.add_argument("--explain", action="store_true",
                        help="show the full model-selection reasoning")
    parser.add_argument("--no-network", action="store_true",
                        help="skip the internet reachability probe when profiling")
    parser.add_argument("--mode", choices=("employee", "technician"), default="employee",
                        help="employee mode (default) or read-only/detailed technician mode")
    parser.add_argument("--technician-policy", metavar="PATH",
                        help="path to the protected technician policy (enterprise/testing only)")
    parser.add_argument("--gui", action="store_true",
                        help="open the desktop interface (requires the optional PySide6 package)")
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Setup helpers
# ---------------------------------------------------------------------------

def _install_hint() -> str:
    if sys.platform.startswith("win"):
        return ("Install Ollama for Windows from https://ollama.com/download, start it, "
                "then run this again.")
    if sys.platform == "darwin":
        return ("Install Ollama for macOS from https://ollama.com/download (or 'brew install ollama'), "
                "start it, then run this again.")
    return ("Install Ollama with: curl -fsSL https://ollama.com/install.sh | sh\n"
            "Then start it with: ollama serve")


def _ladder() -> str:
    return ("\nWhat you can try:\n"
            "  - Free some memory or disk space, then run this again.\n"
            "  - Use --light to accept the smallest model.\n"
            "  - Use --model TAG for a model already downloaded on this PC.\n"
            "  - If this PC is too weak, a runbook or a remote model on the local network "
            "is planned for a later version.")


_GPU_FAULT_WORDS = ("cuda", "gpu", "device(s) is/are busy", "xid", "nvidia")


def _gpu_fault_hint(message: str) -> str:
    """A short hint when a model load fails because of the GPU or driver.

    pcaid talks to Ollama over HTTP, so it cannot repair a faulted card. The
    hint keeps the raw Ollama error useful without implying pcaid caused it.
    """
    lowered = (message or "").lower()
    if is_out_of_memory(lowered):
        return ""  # memory shortage, not a faulted card
    if not any(word in lowered for word in _GPU_FAULT_WORDS):
        return ""
    return ("This looks like a GPU or driver fault, not a pcaid problem.\n"
            "  - Check the cards: nvidia-smi\n"
            "  - Check for Xid faults: journalctl -k | grep -i xid\n"
            "  - If a card reports Xid errors, reboot; if they return, that card "
            "may be failing.\n"
            "  - To keep working now, tell Ollama to use a healthy card "
            "(for example CUDA_VISIBLE_DEVICES=0) and restart it.")


def _pick_model(args: argparse.Namespace, profile: dict, console: Console):
    """Return (tag, ModelSpec or None). Prints the choice and reasons."""
    models, settings = load_models()

    # An administrator-managed catalog is authoritative for the CLI too. A
    # missing or invalid policy does not restrict standalone pcaid, but a
    # present policy that cannot be verified fails closed before any download.
    from .model_catalog import load_policy
    policy_state = load_policy()
    if policy_state.error:
        console.print(console.red(
            "The managed model policy is present but cannot be trusted: "
            + policy_state.error))
        console.print(console.dim(
            "pcaid fails closed. Ask IT to repair the protected model policy."))
        return None, None
    if policy_state.active:
        from .model_distribution import ModelManager
        manager = ModelManager(profile=profile,
                               client=OllamaClient(args.ollama_url))
        view = manager.status()
        if view.get("error"):
            console.print(console.red(
                "The managed model catalog cannot be used: " + view["error"]))
            console.print(console.dim(
                "pcaid fails closed and will not download or run a model."))
            return None, None
        installed = [item for item in view.get("models") or []
                     if item.get("status") == "installed" and item.get("approved")]
        if not installed:
            console.print(console.red(
                "No approved model is installed on this PC."))
            console.print(console.dim(
                "Ask IT to preinstall an approved model, or use "
                "pcaid-model-admin with the managed policy."))
            return None, None
        policy = policy_state.policy or {}
        default = installed[0]
        requested = args.model
        if requested:
            match = next((item for item in installed
                          if requested in (item.get("tag"), item.get("id"))), None)
            if match is None:
                console.print(console.red(
                    f"{requested} is not an installed model approved by the managed catalog."))
                console.print(console.dim(
                    "The managed policy does not permit an unapproved model."))
                return None, None
            if match.get("tag") != default.get("tag") and not policy.get(
                    "allow_user_model_selection", False):
                console.print(console.red(
                    "The managed policy does not allow a user-selected model."))
                return None, None
            chosen = match
        else:
            chosen = default
        tag = str(chosen.get("tag") or "")
        spec = find_model(models, tag)
        console.line("Model:", f"{chosen.get('display_name') or tag} ({tag})")
        console.print(console.dim(
            "Managed catalog: approved model; licence " +
            str(chosen.get("license") or "listed by the catalog") + "."))
        if args.light or args.heavy:
            console.print(console.dim(
                "The managed catalog chooses the model; --light/--heavy are ignored."))
        return tag, spec

    if args.model:
        spec = find_model(models, args.model)
        if spec is not None:
            # An explicit tier is still held to the hardware limits. Refusing
            # before the download/load is much friendlier than an OOM crash.
            assessment = assess_model(spec, profile=profile, settings=settings,
                                      context_tokens=args.ctx)
            if not assessment.possible:
                console.print(console.red(
                    f"{spec.name} ({args.model}) cannot run on this PC: "
                    f"{assessment.problem}"
                ))
                console.print(_ladder())
                return None, None
            console.line("Model:", f"{spec.name} ({args.model}) - chosen with --model")
            if assessment.outcome != "recommended":
                console.print(console.yellow("  warning: " + assessment.problem))
        else:
            console.line("Model:", f"{args.model} (chosen with --model; not a listed tier)")
            console.print(console.yellow(
                "  warning: this tag is not in models.json; pcaid will try to "
                "preflight it from Ollama's own metadata before loading it."
            ))
        return args.model, spec

    preference = "light" if args.light else "heavy" if args.heavy else "auto"
    selection = select_model(profile, models, preference, settings, args.ctx)
    if selection.model is None:
        console.print(console.red("This PC cannot run any of the local models."))
        console.print(format_selection(selection, show_table=True))
        console.print(_ladder())
        return None, None

    console.line("Model:", f"{selection.model.name} ({selection.model.ollama_tag})")
    for warning in selection.warnings:
        console.print(console.yellow("  warning: " + warning))
    if args.explain:
        console.print(format_selection(selection, show_table=True))
    return selection.model.ollama_tag, selection.model


def _preflight_custom_model(client: OllamaClient, tag: str, profile: dict,
                            context_tokens: int, console: Console):
    """Best-effort memory check for an --model tag that is not in models.json.

    Returns (spec_or_None, may_continue). Ollama's /api/tags gives the on-disk
    size and /api/show gives the layer/head/context metadata. If either is
    unavailable we warn and continue: refusing every custom tag would break
    the documented escape hatch for models already on the PC.
    """
    try:
        details = client.model_details(tag)
    except OllamaError as exc:
        console.print(console.yellow(
            f"  warning: could not read {tag} from Ollama for a preflight ({exc})."))
        return None, True
    if details is None:
        console.print(console.yellow(
            f"  warning: {tag} is not downloaded yet, so its size is unknown; "
            "the memory preflight cannot run."))
        return None, True

    show_info = {}
    try:
        show_info = client.show(tag)
    except OllamaError:
        pass  # size alone still lets us estimate the weights
    spec = spec_from_ollama(tag, details, show_info)
    if spec is None:
        console.print(console.yellow(
            f"  warning: Ollama did not report a usable size for {tag}; "
            "the memory preflight cannot run."))
        return None, True

    _models, settings = load_models()
    assessment = assess_model(spec, profile=profile, settings=settings,
                              context_tokens=context_tokens)
    if not assessment.possible:
        console.print(console.red(
            f"{tag} cannot run on this PC: {assessment.problem}"))
        console.print(_ladder())
        return None, False
    if assessment.outcome != "recommended":
        console.print(console.yellow("  warning: " + assessment.problem))
    console.print(console.dim(
        f"  preflight: {assessment.memory.describe()} (from Ollama metadata; estimated)"))
    return spec, True


def _resolve_thinking(client: OllamaClient, tag: str, wanted: str, console: Console) -> Optional[bool]:
    """Decide what to send as 'think'. None means: do not send it at all."""
    if not client.supports_thinking_toggle(tag):
        if wanted == "on":
            console.print("Note: this model has no thinking mode that can be switched, "
                          "so --think on is ignored.")
        return None
    return wanted == "on"


def _os_facts(profile: dict):
    """(name, family) of the operating system, for the system prompt."""
    info = profile.get("os") or {}
    name = info.get("name")
    if name == "macOS" and info.get("version"):
        name = f"macOS {info['version']}"
    return name, info.get("family")


# ---------------------------------------------------------------------------
# Reports and export
#
# The application logic lives in services.py so the terminal and desktop cannot
# drift apart. These helpers only adapt it to the terminal Console.
# ---------------------------------------------------------------------------

def _build_session_report(session: Session, authorization, profile: dict, tag: str) -> dict:
    return build_session_report(session, authorization, profile, tag)


def _render_report(report: dict, mode: str) -> str:
    return render_report(report, mode)


def _export_report(report: dict, mode: str, console: Console,
                   destination: Optional[str] = None, assume_yes: bool = False,
                   overwrite: bool = False) -> Optional[str]:
    try:
        preview = export_preview(report, mode)
    except ExportError as exc:
        console.print(console.red(f"Cannot export: {exc}"))
        return None
    console.print(preview[0])
    if not assume_yes and not console.confirm_export():
        console.print("Export cancelled. Nothing was written.")
        return None
    try:
        path = write_support_bundle(report, mode, destination=destination,
                                    overwrite=overwrite, preview=preview)
    except ExportError as exc:
        console.print(console.red(f"Cannot export: {exc}"))
        return None
    except OSError as exc:
        console.print(console.red(f"Cannot write the support bundle: {exc}"))
        return None
    console.print(console.green("Support bundle written to: " + path))
    console.print(console.dim("Nothing was uploaded. Keep the file private; it is sanitized "
                              "but still describes this PC."))
    return path


def export_report_main(argv: Optional[list] = None) -> int:
    """`pcaid export-report` - export a saved report after a privacy preview."""
    parser = argparse.ArgumentParser(
        prog="pcaid export-report",
        description="Export a redacted pcaid support bundle from a saved report.",
    )
    parser.add_argument("report", nargs="?", help="report JSON file (default: most recent saved report)")
    parser.add_argument("--out", metavar="PATH", help="destination .zip (default: your home folder)")
    parser.add_argument("--mode", choices=("employee", "technician"),
                        help="export profile (default: the report's mode)")
    parser.add_argument("--report-dir", metavar="DIR", help="folder containing saved reports")
    parser.add_argument("--list", action="store_true", help="list saved reports and exit")
    parser.add_argument("--yes", action="store_true", help="skip the interactive confirmation")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing bundle")
    parser.add_argument("--plain", action="store_true", help="no colours")
    args = parser.parse_args(argv)
    console = Console(color=not args.plain)

    if args.list:
        from pathlib import Path
        folder = Path(args.report_dir).expanduser() if args.report_dir else \
            Path.home() / ".pcaid" / "reports"
        files = sorted(folder.glob("report-*.json")) if folder.is_dir() else []
        if not files:
            console.print("No saved reports were found.")
            return 1
        for path in files:
            console.print(str(path))
        return 0

    path = args.report or latest_report(args.report_dir)
    if not path:
        console.print(console.red("No saved report was found. Run a session and use "
                                  "/report save first, or pass a report file."))
        return 1
    try:
        report = load_report(path)
    except (OSError, ValueError) as exc:
        console.print(console.red(f"Cannot read the report: {exc}"))
        return 1
    mode = args.mode or report.get("mode") or "employee"
    if mode not in ("employee", "technician"):
        mode = "employee"
    result = _export_report(report, mode, console, destination=args.out,
                            assume_yes=args.yes, overwrite=args.overwrite)
    return 0 if result else 1


# ---------------------------------------------------------------------------
# Printing an answer
# ---------------------------------------------------------------------------

def _format_stats(stats: SessionStats, session: Session) -> str:
    parts = [f"{stats.output_tokens} tokens"]
    if stats.tokens_per_second:
        parts.append(f"{stats.tokens_per_second:.1f} tokens/s")
    if stats.tool_calls:
        parts.append(f"{stats.tool_calls} check{'s' if stats.tool_calls != 1 else ''}")
    parts.append(f"context ~{stats.estimated_tokens}/{session.num_ctx} tokens")
    return "[" + ", ".join(parts) + "]"


def _print_answer(session: Session, text: str, console: Console,
                  show_stats: bool, show_tool_output: bool,
                  logbook: Optional[LogBook] = None) -> None:
    try:
        stream = session.ask(text)
    except MessageTooLong as exc:
        console.print(
            f"That message is too long for the model's memory (about {exc.needed} tokens; "
            f"there is room for about {exc.allowed}). Paste less, for example only the last "
            "30 lines of a log."
        )
        return

    printed_prefix = False
    in_thinking = False
    stats: Optional[SessionStats] = None
    try:
        for event in stream:
            if isinstance(event, ChatChunk):
                if event.kind == "thinking":
                    if not printed_prefix:
                        print("\n" + console.dim("thinking> "), end="", flush=True)
                        printed_prefix = True
                    in_thinking = True
                    print(console.dim(event.text), end="", flush=True)
                else:
                    if not printed_prefix:
                        print("\n" + console.bold("assistant> "), end="", flush=True)
                        printed_prefix = True
                    if in_thinking:
                        print("\n")
                        in_thinking = False
                    print(event.text, end="", flush=True)
            elif isinstance(event, ToolStart):
                if in_thinking:
                    print("\n")
                    in_thinking = False
                print("\n" + console.dim(f"[checking: {event.display}]"), flush=True)
            elif isinstance(event, ToolDone):
                if show_tool_output:
                    for line in event.output.splitlines():
                        print("  " + line)
                if event.declined:
                    print(console.yellow("  [the change was not approved]"))
                elif not event.ok:
                    print(console.yellow(f"  [{event.display}: the check failed]"))
                else:
                    print(console.dim(f"  [done in {event.seconds:.2f}s]"))
            elif isinstance(event, Notice):
                print("\n" + console.yellow(event.text), flush=True)
            elif isinstance(event, SessionStats):
                stats = event
    except KeyboardInterrupt:
        print("\n" + console.dim("[stopped. That question was dropped; ask again or rephrase it.]"))
        return
    except OllamaError as exc:
        print("\n" + console.red(f"[error: {exc}]"))
        hint = out_of_memory_hint(str(exc)) or _gpu_fault_hint(str(exc))
        if hint:
            console.print(console.yellow(hint))
        if logbook is not None:
            logbook.event("chat_error", model=session.model, error=str(exc))
        return
    finally:
        stream.close()  # also removes the unanswered question if we stopped early

    if printed_prefix:
        print()
    if show_stats and stats is not None:
        console.print(console.dim(_format_stats(stats, session)))


# ---------------------------------------------------------------------------
# Slash commands
# ---------------------------------------------------------------------------

def _show_info(session: Session, client: OllamaClient, toolbox, console: Console,
               logbook: LogBook, changes: bool, authorization=None) -> None:
    try:
        loaded = client.running_context(session.model)
    except OllamaError:
        loaded = None
    thinking = ("not controlled (model has no switchable thinking mode)"
                if session.think is None else ("on" if session.think else "off"))
    console.line("Model:", session.model)
    console.line("Context requested:", f"{session.num_ctx} tokens")
    console.line("Context running:", f"{loaded if loaded else 'unknown (not loaded yet)'}")
    console.line("Conversation size:", f"~{session.estimated_tokens()} tokens; "
                                      f"{session.dropped_messages} messages dropped")
    console.line("Thinking:", thinking)
    console.line("Tools:", ", ".join(toolbox.names()) if toolbox else "off")
    if authorization is not None:
        console.line("Mode:", authorization.mode +
                     (" (technician authorization verified)" if
                      authorization.technician_authorized else
                      " (technician authorization not verified; read-only)" if
                      authorization.mode == "technician" else ""))
    console.line("Changes:", "allowed with approval" if changes else "read-only")
    console.line("Report:", "ready (/report to view)" if getattr(session, "report", None)
                 else "not built yet")
    console.line("Log:", str(logbook.path) if logbook.path else "not saved")


def _handle_command(command: str, session: Session, client: OllamaClient, toolbox,
                    console: Console, logbook: LogBook, changes: bool,
                    authorization=None, profile=None, tag: str = "") -> bool:
    parts = command.split()
    name = parts[0].lower()
    if name in ("/exit", "/quit"):
        return True
    if name == "/help":
        console.print(HELP_TEXT)
    elif name == "/info":
        _show_info(session, client, toolbox, console, logbook, changes, authorization)
    elif name == "/report":
        if authorization is None or profile is None:
            console.print("The report is not available in this session.")
            return False
        report = getattr(session, "report", None) or _build_session_report(
            session, authorization, profile, tag)
        choice = parts[1].lower() if len(parts) > 1 else ""
        if choice == "save":
            try:
                path = save_report(report)
                console.print("Report saved to: " + path)
                console.print(console.dim("Stored locally with owner-only permissions. "
                                          "It is not uploaded or written to the session log."))
            except (OSError, ValueError) as exc:
                console.print(console.red("Could not save the report: " + str(exc)))
            return False
        view = "technician" if choice == "technician" else authorization.mode
        console.print(_render_report(report, view))
    elif name == "/export-report":
        if authorization is None or profile is None:
            console.print("The report is not available in this session.")
            return False
        report = getattr(session, "report", None) or _build_session_report(
            session, authorization, profile, tag)
        destination = command[len(parts[0]):].strip() or None
        _export_report(report, authorization.mode, console, destination=destination)
    elif name == "/mode":
        if authorization is None:
            console.print("Mode information is not available.")
        else:
            console.print(f"Mode: {authorization.mode}")
            if authorization.mode == "technician":
                console.print("Technician authorization: " +
                              ("verified" if authorization.technician_authorized
                               else "NOT verified (read-only technician view)"))
                console.print("Reason: " + authorization.reason)
                if authorization.policy_path:
                    console.print("Policy: " + authorization.policy_path)
            console.print("Modifying operations: " +
                          ("allowed with approval" if changes else "disabled"))
            console.print("OS privileges: unchanged; pcaid never elevates.")
    elif name == "/tools":
        if toolbox is None:
            console.print("Tools are off (--no-tools, or the model does not support them).")
        else:
            for tool in toolbox.tools.values():
                if tool.hidden:
                    continue
                console.print(f"  {tool.name} [{tool.tier}] - {tool.description}")
    elif name == "/system":
        console.print(session.system_prompt)
    elif name == "/log":
        console.print(str(logbook.path) if logbook.path else "This session is not being logged.")
    elif name == "/reset":
        session.reset()
        console.print("Conversation cleared. The PC facts and your original problem are kept.")
    else:
        console.print(f"Unknown command {name}. Type /help for the list.")
    return False


def _chat_loop(session: Session, client: OllamaClient, toolbox, console: Console,
               logbook: LogBook, changes: bool, show_stats: bool,
               show_tool_output: bool, authorization=None, profile=None,
               tag: str = "") -> None:
    announced = bool(getattr(session, "report", None))
    while True:
        try:
            text = input("\n" + console.bold("you> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text:
            continue
        if text.startswith("/"):
            if _handle_command(text, session, client, toolbox, console, logbook, changes,
                               authorization, profile, tag):
                return
            continue
        logbook.event("question", characters=len(text))
        _print_answer(session, text, console, show_stats, show_tool_output,
                      logbook=logbook)
        if authorization is not None and profile is not None:
            report = _build_session_report(session, authorization, profile, tag)
            if not announced:
                console.print(console.dim(
                    "Diagnostic report ready: /report to view, /report technician for detail, "
                    "/report save to store, /export-report to create a support bundle."))
                announced = True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: Optional[list] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "export-report":
        return export_report_main(raw_argv[1:])
    args = _parse_args(raw_argv)
    if getattr(args, "gui", False):
        from .gui import main as gui_main
        return gui_main([])
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # never crash on an odd console character
    console = Console(color=not args.plain)
    logbook = LogBook(args.log_dir, enabled=not args.no_log,
                      retention_days=args.log_retention_days)
    client: Optional[OllamaClient] = None
    tag: Optional[str] = None
    downloaded = False
    lifecycle: Optional[Lifecycle] = None

    try:
        console.print(console.bold("pcaid") + console.dim(" - local PC troubleshooting"))
        console.print(console.dim("Everything stays on this PC. Type /help for commands."))
        if args.show_tool_output:
            console.print(console.yellow(
                "Note: --show-tool-output prints check results to this terminal. They are "
                "sanitized, but can still contain private details; do not paste them into "
                "a public issue."))

        authorization = resolve_mode(args.mode, args.technician_policy)
        if authorization.mode == "technician":
            if authorization.technician_authorized:
                console.print(console.dim("Mode: IT technician (authorization verified)."))
            else:
                console.print(console.yellow(
                    "Technician view requested, but authorization could not be verified "
                    f"({authorization.reason}). Detailed read-only diagnostics are available; "
                    "modifying operations are disabled."))
        else:
            console.print(console.dim("Mode: Employee."))

        console.print("\nChecking this PC...")
        profile = collect_profile(check_network=not args.no_network)
        pc_summary = summarize(profile)
        logbook.event("profile", summary=pc_summary)
        logbook.event("mode", mode=authorization.mode,
                      technician_authorized=authorization.technician_authorized,
                      reason=authorization.reason)

        tag, spec = _pick_model(args, profile, console)
        if tag is None:
            logbook.event("no_model")
            return 1

        try:
            client = OllamaClient(args.ollama_url)
            client.version()
        except OllamaError as exc:
            console.print(console.red(f"\nError: {exc}"))
            console.print("\nOllama is the local program that runs the AI model.\n" + _install_hint())
            logbook.event("ollama_error", error=str(exc))
            return 1

        compatibility = client.check_compatibility()
        for warning in compatibility.warnings:
            console.print(console.yellow("Warning: " + warning))
        logbook.event("ollama_version", version=compatibility.version,
                      supports_capabilities=compatibility.supports_capabilities)

        # An --model tag outside models.json still gets a hardware check when
        # Ollama already knows its size. This happens before any download or
        # load, so a too-large tag is refused with an explanation instead of
        # an out-of-memory crash.
        if spec is None:
            spec, may_continue = _preflight_custom_model(
                client, tag, profile, args.ctx, console)
            if not may_continue:
                logbook.event("no_model", tag=tag, reason="custom preflight failed")
                return 1

        lifecycle = Lifecycle(
            client,
            unload=args.unload,
            keep_model=args.keep,
            keep_loaded=args.keep_loaded,
            state_dir=args.state_dir,
            log=logbook,
            out=console.print,
        )
        for message in lifecycle.sweep_orphans():
            console.print(console.dim(message))

        try:
            downloaded = lifecycle.prepare(
                tag,
                expected_gb=spec.download_gb if spec else None,
                allow_download=not args.no_download,
            )
        except OllamaError as exc:
            console.print(console.red(f"\nError: {exc}"))
            hint = out_of_memory_hint(str(exc)) or _gpu_fault_hint(str(exc))
            if hint:
                console.print(console.yellow(hint))
            console.print(_ladder())
            logbook.event("model_unavailable", tag=tag, error=str(exc))
            return 1

        # A custom tag that was not downloaded during the first preflight can
        # now be checked before it is loaded. The model stays cached even if
        # the check refuses it; pcaid never deletes an Ollama model.
        if spec is None:
            spec, may_continue = _preflight_custom_model(
                client, tag, profile, args.ctx, console)
            if not may_continue:
                logbook.event("no_model", tag=tag, reason="custom preflight failed after download")
                return 1

        try:
            think = _resolve_thinking(client, tag, args.think, console)
            tools_supported = client.supports_tools(tag) and compatibility.can_use_tools
        except OllamaError as exc:
            console.print(console.red(f"Error: {exc}"))
            return 1

        issue = " ".join(args.issue).strip()
        if not issue:
            issue = console.ask_problem()
        if not issue:
            console.print("No problem described, nothing to do.")
            return 0

        tools_on = not args.no_tools and tools_supported
        if not args.no_tools and not tools_supported:
            if not compatibility.can_use_tools:
                console.print(console.yellow(
                    "This Ollama version cannot verify tool support, so the chat will "
                    "only give advice."))
            else:
                console.print(console.yellow(
                    "This model does not report tool support, so the chat will only give advice."))
        # Permissions belong to the application, never to the model tier.
        # Read-only is the default; --no-changes always wins. Technician mode
        # without verified authorization cannot enable modifications.
        requested_changes = bool(tools_on and args.allow_changes and not args.no_changes)
        changes_allowed = bool(requested_changes and authorization.allow_modifications)
        if requested_changes and not authorization.allow_modifications:
            console.print(console.yellow(
                "Changes were requested, but this technician session is not authorized "
                "for modifications. The session stays read-only."))

        family = (profile.get("os") or {}).get("family")
        toolbox = None
        if tools_on:
            toolbox = build_toolbox(
                family, authorization.mode, changes_allowed,
                asker=console.ask_menu, confirmer=console.confirm, log=logbook)

        variant = "plain"
        if tools_on:
            variant = "small" if (spec and spec.id in ("tiny", "small")) else "tools"
        os_name, os_family = _os_facts(profile)
        base_prompt = build_system_prompt(
            pc_summary, os_name, os_family,
            variant=variant,
            allow_changes=changes_allowed,
            max_tool_calls=args.max_tools,
            mode=authorization.mode,
            technician_authorized=authorization.technician_authorized,
        )

        # Load the model now and say so: on a slow disk this takes a minute or
        # more, and silence looks like a hang.
        console.print(f"\nLoading {tag} into memory (this can take a minute on a slow disk)...")
        started = time.monotonic()
        try:
            client.preload(tag, args.ctx)
        except OllamaError as exc:
            console.print(console.red(f"Error: could not load the model: {exc}"))
            hint = out_of_memory_hint(str(exc)) or _gpu_fault_hint(str(exc))
            if hint:
                console.print(console.yellow(hint))
            logbook.event("model_unavailable", tag=tag, error=str(exc))
            return 1
        console.print(f"Model ready ({time.monotonic() - started:.0f}s).")
        if toolbox is None:
            console.print(console.dim("Tool access is off: the model can only give advice."))
        elif changes_allowed:
            console.print(console.dim(
                "The model may run read-only checks. Any change needs your approval, "
                "and privileged steps are never run by pcaid."))
        else:
            console.print(console.dim(
                "The model may run read-only checks only (the default). "
                "Use --allow-changes to offer approved changes."))
        if logbook.path:
            console.print(console.dim("Log: " + str(logbook.path)))

        session = Session(
            client, tag, base_prompt, issue,
            num_ctx=args.ctx, think=think, toolbox=toolbox,
            max_tool_calls=args.max_tools,
        )
        logbook.event("session_start", model=tag, tools=bool(toolbox),
                      changes=changes_allowed, downloaded=downloaded,
                      mode=authorization.mode)

        print("\n" + console.bold("you> ") + issue)
        _print_answer(session, issue, console, not args.no_stats,
                      args.show_tool_output, logbook=logbook)
        _build_session_report(session, authorization, profile, tag)
        console.print(console.dim(
            "Diagnostic report ready: /report to view, /report technician for detail, "
            "/report save to store, /export-report to create a support bundle."))
        _chat_loop(session, client, toolbox, console, logbook, changes_allowed,
                   not args.no_stats, args.show_tool_output,
                   authorization=authorization, profile=profile, tag=tag)
        return 0
    except KeyboardInterrupt:
        console.print("\nInterrupted.")
        return 130
    finally:
        if lifecycle is not None and tag is not None:
            lifecycle.finish(tag, downloaded)
        logbook.event("session_end")
        logbook.close()


if __name__ == "__main__":
    sys.exit(main())
