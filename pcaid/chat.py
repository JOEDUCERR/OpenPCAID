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

from .actions import build_action_tools
from .checks import build_read_tools
from .logbook import LogBook
from .ollama_client import DEFAULT_URL, ChatChunk, OllamaClient, OllamaError
from .permissions import PermissionManager
from .profiler import collect_profile, summarize
from .prompts import build_system_prompt
from .runtime import Lifecycle
from .selector import (assess_model, find_model, format_selection, load_models,
                       select_model, spec_from_ollama)
from .session import (DEFAULT_MAX_TOOL_CALLS, DEFAULT_NUM_CTX, MessageTooLong,
                      Notice, Session, SessionStats, ToolDone, ToolStart)
from .toolbox import ToolContext, Toolbox
from .ui import Console

HELP_TEXT = """\
Commands:
  /help     show this help
  /info     show the model, context size, tools and log file
  /tools    list the tools the model may use
  /system   show the instructions and PC facts given to the model
  /log      show where this session is logged
  /reset    forget the conversation (keeps the PC facts and the original problem)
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
                  show_stats: bool, show_tool_output: bool) -> None:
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
               logbook: LogBook, changes: bool) -> None:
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
    console.line("Changes:", "allowed with approval" if changes else "read-only")
    console.line("Log:", str(logbook.path) if logbook.path else "not saved")


def _handle_command(command: str, session: Session, client: OllamaClient, toolbox,
                    console: Console, logbook: LogBook, changes: bool) -> bool:
    name = command.split()[0].lower()
    if name in ("/exit", "/quit"):
        return True
    if name == "/help":
        console.print(HELP_TEXT)
    elif name == "/info":
        _show_info(session, client, toolbox, console, logbook, changes)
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
               show_tool_output: bool) -> None:
    while True:
        try:
            text = input("\n" + console.bold("you> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text:
            continue
        if text.startswith("/"):
            if _handle_command(text, session, client, toolbox, console, logbook, changes):
                return
            continue
        logbook.event("question", characters=len(text))
        _print_answer(session, text, console, show_stats, show_tool_output)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main(argv: Optional[list] = None) -> int:
    args = _parse_args(argv)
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

        console.print("\nChecking this PC...")
        profile = collect_profile(check_network=not args.no_network)
        pc_summary = summarize(profile)
        logbook.event("profile", summary=pc_summary)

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
            hint = _gpu_fault_hint(str(exc))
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
        # Read-only is the default; --no-changes always wins.
        changes_allowed = bool(tools_on and args.allow_changes and not args.no_changes)

        family = (profile.get("os") or {}).get("family")
        toolbox = None
        if tools_on:
            tools = build_read_tools(family)
            if changes_allowed:
                tools += build_action_tools(family)
            permissions = PermissionManager(
                confirmer=console.confirm,
                allow_changes=changes_allowed,
                log=logbook,
            )
            context = ToolContext(
                family=family or "",
                asker=console.ask_menu,
                allow_changes=changes_allowed,
            )
            toolbox = Toolbox(tools, context, permissions=permissions, log=logbook)

        variant = "plain"
        if tools_on:
            variant = "small" if (spec and spec.id in ("tiny", "small")) else "tools"
        os_name, os_family = _os_facts(profile)
        base_prompt = build_system_prompt(
            pc_summary, os_name, os_family,
            variant=variant,
            allow_changes=changes_allowed,
            max_tool_calls=args.max_tools,
        )

        # Load the model now and say so: on a slow disk this takes a minute or
        # more, and silence looks like a hang.
        console.print(f"\nLoading {tag} into memory (this can take a minute on a slow disk)...")
        started = time.monotonic()
        try:
            client.preload(tag, args.ctx)
        except OllamaError as exc:
            console.print(console.red(f"Error: could not load the model: {exc}"))
            hint = _gpu_fault_hint(str(exc))
            if hint:
                console.print(console.yellow(hint))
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
                      changes=changes_allowed, downloaded=downloaded)

        print("\n" + console.bold("you> ") + issue)
        _print_answer(session, issue, console, not args.no_stats, args.show_tool_output)
        _chat_loop(session, client, toolbox, console, logbook, changes_allowed,
                   not args.no_stats, args.show_tool_output)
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
