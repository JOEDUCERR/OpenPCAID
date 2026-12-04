"""
session.py - one troubleshooting conversation: history, budget, tool loop.

The model is given a fixed list of tools. The loop is:

    send system + history + tools
      -> the model answers, or asks for tools
      -> validate and run each tool (read-only checks run at once;
         a change asks the user first)
      -> send the tool results back
      -> repeat, at most MAX_TOOL_CALLS per question
      -> when the model answers without a tool call, the turn is finished

Context management (see PROJECT.md):
  * The system message (rules + PC facts) is sent every time and is NEVER
    dropped.
  * History is a list of whole turns. A turn starts with a user message and
    includes the assistant/tool messages that belong to it.
  * Over budget: the oldest whole turn is dropped, repeatedly.
  * The user's problem is the first user message. When its turn is dropped,
    or after /reset, it is added to the system message.
  * If one question plus its tool results cannot fit even alone, the whole
    question is dropped with a clear message.

Token counts are estimates (characters / 3, deliberately pessimistic) because
counting exactly would need the model's own tokenizer.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterator, Optional, Union

from .ollama_client import ChatChunk, ChatStats, OllamaClient, OllamaError, ToolCall
from .prompts import with_original_problem

DEFAULT_NUM_CTX = 8192
CONTEXT_BUDGET_FRACTION = 0.75   # the rest is left free for the model's answer
CHARS_PER_TOKEN = 3.0            # English is about 4, logs and paths are denser
MESSAGE_OVERHEAD_TOKENS = 4      # role markers and separators
DEFAULT_MAX_TOOL_CALLS = 6


class MessageTooLong(Exception):
    def __init__(self, needed: int, allowed: int):
        super().__init__(f"message needs about {needed} tokens, only {allowed} fit")
        self.needed = needed
        self.allowed = allowed


class ContextFull(Exception):
    """One question (with its tool results) no longer fits in the context."""


@dataclass(frozen=True)
class ToolStart:
    name: str
    display: str
    arguments: dict


@dataclass(frozen=True)
class ToolDone:
    name: str
    display: str
    ok: bool
    output: str
    seconds: float = 0.0
    declined: bool = False


@dataclass(frozen=True)
class Notice:
    text: str


@dataclass(frozen=True)
class SessionStats:
    prompt_tokens: int
    output_tokens: int
    load_seconds: float
    generation_seconds: float
    tool_calls: int = 0
    estimated_tokens: int = 0
    dropped_messages: int = 0

    @property
    def tokens_per_second(self) -> Optional[float]:
        if self.generation_seconds <= 0:
            return None
        return self.output_tokens / self.generation_seconds


Event = Union[ChatChunk, ToolStart, ToolDone, Notice, SessionStats]


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + MESSAGE_OVERHEAD_TOKENS


def _message_tokens(message: dict) -> int:
    total = estimate_tokens(str(message.get("content") or ""))
    if message.get("tool_calls"):
        try:
            total += estimate_tokens(json.dumps(message["tool_calls"]))
        except (TypeError, ValueError):
            total += 20
    return total


def split_turns(history: list) -> list:
    """Split a flat message list into turns, each starting with a user message."""
    turns = []
    for message in history:
        if message.get("role") == "user" or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


def trim_turns(history: list, budget_tokens: int) -> list:
    """Drop the oldest whole turns until the estimate fits.

    Simple alternating history (user, assistant, user, ...) is treated as
    pairs, which is what the step-3 tests and callers expect.
    """
    turns = split_turns(history)
    total = sum(_message_tokens(message) for message in history)
    while total > budget_tokens and len(turns) > 1:
        oldest = turns.pop(0)
        total -= sum(_message_tokens(message) for message in oldest)
    return [message for turn in turns for message in turn]


class Session:
    def __init__(
        self,
        client: OllamaClient,
        model: str,
        base_prompt: str,
        issue: str,
        num_ctx: int = DEFAULT_NUM_CTX,
        think: Optional[bool] = None,
        keep_alive: str = "30m",
        toolbox=None,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    ):
        self.client = client
        self.model = model
        self.base_prompt = base_prompt   # rules + PC facts, fixed for the session
        self.issue = issue.strip()       # the user's first message
        self.issue_in_prompt = False     # True once the issue is no longer in the history
        self.num_ctx = num_ctx
        self.think = think
        self.keep_alive = keep_alive
        self.toolbox = toolbox
        self.max_tool_calls = max_tool_calls
        self.history: list = []          # user, assistant and tool messages
        self.dropped_messages = 0        # total messages dropped to fit the context
        self.tool_calls_used = 0         # for the current question
        self.last_tool_calls = 0         # for the last finished question
        self.started = True
        # Evidence for the structured report. Each item keeps the ToolResult
        # and the Tool metadata so the report can describe the check. These
        # are measured results, separate from the model's answer.
        self.evidence: list = []
        self.last_answer: str = ""

    # -- context ------------------------------------------------------------

    @property
    def system_prompt(self) -> str:
        if self.issue_in_prompt:
            return with_original_problem(self.base_prompt, self.issue)
        return self.base_prompt

    @property
    def history_budget(self) -> int:
        """Tokens available for history, after the system message and answer room.

        Room for the original-problem note is always reserved, so the budget
        does not shrink in the middle of a conversation.
        """
        largest_prompt = with_original_problem(self.base_prompt, self.issue)
        return int(self.num_ctx * CONTEXT_BUDGET_FRACTION) - estimate_tokens(largest_prompt)

    def estimated_tokens(self) -> int:
        return estimate_tokens(self.system_prompt) + sum(
            _message_tokens(message) for message in self.history
        )

    def reset(self) -> None:
        """Forget the conversation. PC facts stay, and the problem moves into the system message."""
        self.history.clear()
        self.issue_in_prompt = True
        self.dropped_messages = 0

    def _fit(self) -> None:
        """Drop old turns; raise ContextFull if the newest turn alone is too big."""
        turns = split_turns(self.history)
        total = sum(_message_tokens(message) for message in self.history)
        while total > self.history_budget and len(turns) > 1:
            oldest = turns.pop(0)
            removed = sum(_message_tokens(message) for message in oldest)
            total -= removed
            self.dropped_messages += len(oldest)
            self.issue_in_prompt = True
        self.history = [message for turn in turns for message in turn]
        if total > self.history_budget:
            raise ContextFull()

    # -- asking -------------------------------------------------------------

    def ask(self, user_text: str) -> Iterator[Event]:
        """Send a message and drive the tool loop.

        Raises MessageTooLong straight away if the message can never fit.
        The conversation changes only while the stream is being read:
          * on a complete answer the whole turn is kept;
          * on an error, Ctrl+C or a context overflow, the turn is removed,
            as if it had never been sent.
        """
        needed = estimate_tokens(user_text)
        if needed > self.history_budget:
            raise MessageTooLong(needed, self.history_budget)
        return self._run(user_text)

    def _run(self, user_text: str) -> Iterator[Event]:
        snapshot = list(self.history)
        dropped_before = self.dropped_messages
        issue_before = self.issue_in_prompt
        self.history.append({"role": "user", "content": user_text})
        self.tool_calls_used = 0
        generated = ChatStats(0, 0, 0.0, 0.0)
        completed = False

        try:
            while True:
                try:
                    self._fit()
                except ContextFull:
                    yield Notice(
                        "This question and its check results are too big for the model's "
                        "memory. The question was dropped. Ask a narrower question, or "
                        "type /reset and start again."
                    )
                    return

                tools = None
                if self.toolbox is not None and self.tool_calls_used < self.max_tool_calls:
                    tools = self.toolbox.specs()

                messages = [{"role": "system", "content": self.system_prompt}] + self.history
                stream = self.client.chat_stream(
                    self.model, messages, self.num_ctx,
                    think=self.think, keep_alive=self.keep_alive, tools=tools,
                )
                content_parts = []
                calls = []
                round_stats = None
                try:
                    for event in stream:
                        if isinstance(event, ChatChunk):
                            if event.kind == "content":
                                content_parts.append(event.text)
                            yield event
                        elif isinstance(event, ToolCall):
                            calls.append(event)
                        elif isinstance(event, ChatStats):
                            round_stats = event
                finally:
                    stream.close()

                if round_stats is not None:
                    generated = ChatStats(
                        generated.prompt_tokens + round_stats.prompt_tokens,
                        generated.output_tokens + round_stats.output_tokens,
                        generated.load_seconds + round_stats.load_seconds,
                        generated.generation_seconds + round_stats.generation_seconds,
                    )

                assistant: dict = {"role": "assistant", "content": "".join(content_parts)}
                if calls:
                    assistant["tool_calls"] = [
                        {"function": {"name": call.name, "arguments": call.arguments}}
                        for call in calls
                    ]
                self.history.append(assistant)

                if not calls:
                    completed = True
                    self.last_answer = assistant["content"]
                    yield SessionStats(
                        prompt_tokens=generated.prompt_tokens,
                        output_tokens=generated.output_tokens,
                        load_seconds=generated.load_seconds,
                        generation_seconds=generated.generation_seconds,
                        tool_calls=self.tool_calls_used,
                        estimated_tokens=self.estimated_tokens(),
                        dropped_messages=self.dropped_messages,
                    )
                    return

                if tools is None:
                    # The tool limit was reached and the list was withheld, but
                    # the model asked anyway. Do not invent a result.
                    yield Notice(
                        "The model asked for another check after the limit of "
                        f"{self.max_tool_calls}. This question was stopped; try a narrower "
                        "question, or ask what it found so far."
                    )
                    return

                for call in calls:
                    self.tool_calls_used += 1
                    display = call.name.replace("_", " ")
                    result = None
                    if self.toolbox is not None:
                        tool = self.toolbox.get(call.name)
                        if tool is not None:
                            display = self._display_name(tool, call.arguments)
                    yield ToolStart(call.name, display, call.arguments)
                    if self.toolbox is None:
                        result = None
                    else:
                        result = self.toolbox.run(call.name, call.arguments)
                    if result is None:
                        from .toolbox import ToolResult
                        result = ToolResult(call.name, False, "Error: tools are not available.",
                                            display)
                    yield ToolDone(result.name, result.display, result.ok, result.content,
                                   result.seconds, result.declined)
                    self.evidence.append({
                        "name": call.name,
                        "tool": self.toolbox.get(call.name) if self.toolbox else None,
                        "result": result,
                    })
                    self.history.append({
                        "role": "tool",
                        "tool_name": call.name,
                        "content": result.content,
                    })

                # The next round sends the results back. If they no longer fit,
                # the loop's _fit() raises and the whole question is dropped.
        finally:
            if not completed:
                self.history = snapshot
                self.dropped_messages = dropped_before
                self.issue_in_prompt = issue_before

    @staticmethod
    def _display_name(tool, arguments: dict) -> str:
        from .toolbox import describe_call
        try:
            return describe_call(tool, arguments)
        except Exception:
            return tool.name.replace("_", " ")
