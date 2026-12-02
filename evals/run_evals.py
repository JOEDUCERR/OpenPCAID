"""
run_evals.py - run the real model against the realistic issue set.

This is the step-9 harness. It does not use the interactive terminal: ask_user
automatically picks the first option, no change tools are offered, and the
result of every case is written to a JSONL file for reading.

Usage (from the project root, with Ollama running and the model downloaded):
    python -m evals.run_evals --model qwen3.5:4b
    python -m evals.run_evals --limit 5 --out evals/results/today.jsonl
    python -m evals.run_evals --all          # include other platforms' cases

The checks are heuristics: at least one sensible tool was called, the answer is
not empty, and no obviously wrong-OS command appears. Read the answers too.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from pcaid.checks import build_read_tools
from pcaid.ollama_client import ChatChunk, OllamaClient, OllamaError
from pcaid.permissions import PermissionManager
from pcaid.profiler import collect_profile, summarize
from pcaid.prompts import build_system_prompt
from pcaid.selector import format_selection, load_models, select_model
from pcaid.session import DEFAULT_NUM_CTX, Notice, Session, ToolStart
from pcaid.toolbox import ToolContext, Toolbox

CASES_FILE = Path(__file__).with_name("cases.json")
RESULTS_DIR = Path(__file__).with_name("results")


def load_cases() -> list:
    with open(CASES_FILE, encoding="utf-8") as handle:
        return json.load(handle)["cases"]


def pick_cases(platform_name: str, include_all: bool) -> list:
    cases = load_cases()
    if include_all:
        return cases
    return [case for case in cases
            if case.get("platform") in ("any", platform_name)]


def auto_asker(answers: list):
    def ask(question: str, options: list) -> str:
        answers.append({"question": question, "options": options,
                        "picked": options[0] if options else ""})
        return options[0] if options else ""
    return ask


def run_case(client: OllamaClient, tag: str, prompt: str, case: dict,
             family: str, num_ctx: int, max_tools: int):
    answers: list = []
    tools = build_read_tools(family)
    context = ToolContext(family=family, asker=auto_asker(answers), allow_changes=False)
    box = Toolbox(tools, context,
                  permissions=PermissionManager(confirmer=None, allow_changes=False))
    session = Session(client, tag, prompt, case["issue"], num_ctx=num_ctx,
                      toolbox=box, max_tool_calls=max_tools)

    started = time.monotonic()
    text_parts = []
    called = []
    notices = []
    error = None
    try:
        for event in session.ask(case["issue"]):
            if isinstance(event, ChatChunk) and event.kind == "content":
                text_parts.append(event.text)
            elif isinstance(event, ToolStart):
                called.append(event.name)
            elif isinstance(event, Notice):
                notices.append(event.text)
    except OllamaError as exc:
        error = str(exc)
    except KeyboardInterrupt:
        error = "interrupted"

    answer = "".join(text_parts).strip()
    problems = []
    if error:
        problems.append("error: " + error)
    if not answer:
        problems.append("no answer")
    expected = case.get("expect_tools") or []
    if expected and not set(called) & set(expected) and not error:
        problems.append("none of the useful checks were called")
    if not called and not case.get("allow_no_tools") and not error:
        problems.append("no check was called")
    lowered = answer.lower()
    for forbidden in case.get("forbid") or []:
        if forbidden.lower() in lowered:
            problems.append(f"wrong-OS text: {forbidden!r}")

    return {
        "id": case["id"],
        "platform": case.get("platform", "any"),
        "issue": case["issue"],
        "tools": called,
        "ask_user": answers,
        "answer": answer,
        "notices": notices,
        "problems": problems,
        "seconds": round(time.monotonic() - started, 1),
        "error": error,
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Run pcaid against realistic issues.")
    parser.add_argument("--model", metavar="TAG", help="model to test (default: selector's choice)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--light", action="store_true")
    group.add_argument("--heavy", action="store_true")
    parser.add_argument("--ollama-url", default=None)
    parser.add_argument("--ctx", type=int, default=DEFAULT_NUM_CTX)
    parser.add_argument("--max-tools", type=int, default=6)
    parser.add_argument("--limit", type=int, default=0, help="only the first N cases")
    parser.add_argument("--all", action="store_true", help="include other platforms' cases")
    parser.add_argument("--out", metavar="FILE", help="JSONL result file")
    parser.add_argument("--download", action="store_true", help="download the model if missing")
    args = parser.parse_args(argv)

    from pcaid.ollama_client import DEFAULT_URL

    profile = collect_profile(check_network=False)
    family = platform.system()
    cases = pick_cases(family, args.all)
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("No cases for this platform. Use --all to run every case.")
        return 1

    if args.model:
        tag = args.model
    else:
        models, headroom = load_models()
        preference = "light" if args.light else "heavy" if args.heavy else "auto"
        selection = select_model(profile, models, preference, headroom)
        if selection.model is None:
            print(format_selection(selection))
            return 1
        tag = selection.model.ollama_tag

    try:
        client = OllamaClient(args.ollama_url or DEFAULT_URL)
        client.version()
        if not client.has_model(tag):
            if not args.download:
                print(f"{tag} is not downloaded. Add --download, or run: ollama pull {tag}")
                return 1
            client.pull(tag, on_progress=lambda event: print(" ", event.get("status", "")))
    except OllamaError as exc:
        print(f"Error: {exc}")
        return 1

    os_info = profile.get("os") or {}
    os_name = os_info.get("name")
    prompt = build_system_prompt(
        summarize(profile), os_name, family,
        variant="tools", can_write_commands=False, max_tool_calls=args.max_tools,
    )

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = Path(args.out) if args.out else RESULTS_DIR / f"run-{stamp}.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"Model: {tag}")
    print(f"Platform: {family}")
    print(f"Cases: {len(cases)}")
    print(f"Results: {out_path}\n")

    passed = 0
    with open(out_path, "w", encoding="utf-8") as handle:
        for index, case in enumerate(cases, 1):
            print(f"[{index}/{len(cases)}] {case['id']}: {case['issue']}")
            result = run_case(client, tag, prompt, case, family, args.ctx, args.max_tools)
            handle.write(json.dumps(result, ensure_ascii=False) + "\n")
            handle.flush()
            if result["problems"]:
                print("  FAIL: " + "; ".join(result["problems"]))
                print(f"  tools: {result['tools'] or 'none'}")
            else:
                passed += 1
                print(f"  ok ({result['seconds']}s, tools: {result['tools']})")

    print(f"\n{passed}/{len(cases)} passed the heuristics. Read the answers in {out_path}.")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
