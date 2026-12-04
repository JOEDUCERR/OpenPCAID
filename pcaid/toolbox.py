"""
toolbox.py - the only way the model can touch this PC.

Design rules (PROJECT.md):
  * The model never gets a shell. It can only call named tools from this
    fixed list.
  * Every argument is validated against the tool's JSON schema before
    anything runs. Nothing is pasted into a shell as free text.
  * A tool can never crash the chat: every exception becomes an "Error: ..."
    result the model can read.
  * Results are capped at MAX_OUTPUT_CHARS and are data for the model, never
    instructions to the program.
  * Read-only tools run automatically. Change tools go through
    permissions.PermissionManager.
  * Everything is logged (name, arguments, outcome, size, time).

The schema support is a small, deliberate subset of JSON Schema: enough for
these tools, small enough to audit and test.
"""
from __future__ import annotations

import concurrent.futures
import json
import math
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .permissions import (APPROVAL_REQUIRED, READ_ONLY, ChangePreview,
                          PermissionManager, normalize_tier)
from .privacy import redact_value, sanitize, sanitize_structured

MAX_OUTPUT_CHARS = 1500
HARD_OUTPUT_LIMIT = 6000


class ToolArgumentError(ValueError):
    """An argument the model sent is not acceptable. The text is shown to the model."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[[dict, "ToolContext"], object]
    tier: str = READ_ONLY
    summary: Optional[Callable[[dict], str]] = None
    preview: Optional[Callable[[dict], ChangePreview]] = None
    # Small tiers may be given fewer tools; hidden tools stay out of the spec
    # list but can still be explained in the prompt.
    hidden: bool = False
    # Central registry metadata. Phase 1 tools keep their old behaviour: the
    # defaults below describe a read-only check with the global output cap and
    # no separate timeout. New diagnostics set these explicitly.
    category: str = "general"
    supported_os: tuple = ("Linux", "Darwin", "Windows")
    timeout_seconds: Optional[float] = None
    output_limit: Optional[int] = None
    privacy: str = "standard"
    availability: str = ""
    failure_behavior: str = ""
    detail_level: str = "basic"
    interactive: bool = False
    # Read-only verification key used after an approved change. The mapping is
    # application-controlled (verification.py); the model never picks it.
    verification: Optional[str] = None


@dataclass
class ToolContext:
    """Everything a tool handler may use. It has no access to the shell."""
    family: str                       # "Windows", "Darwin" or "Linux"
    asker: Optional[Callable[[str, list], str]] = None
    allow_changes: bool = False       # read-only unless the user opted in
    show_changes: bool = True
    # Set by Toolbox.run to the plan returned by the preview that the user
    # actually approved. Handlers that support it must execute this plan and
    # never rescan after approval.
    approved_plan: object = None


@dataclass
class ToolResult:
    name: str
    ok: bool
    content: str                    # what the model sees
    display: str                    # what the user sees ("disk space")
    seconds: float = 0.0
    declined: bool = False
    tier: str = READ_ONLY
    arguments: dict = field(default_factory=dict)
    # Structured measurement (a dict) for the report engine. This is the same
    # sanitized data the model sees, kept separately so evidence survives even
    # when the model's answer is incomplete.
    evidence: Optional[dict] = None
    # Result of the application-controlled post-fix verification, if any.
    verification: Optional[dict] = None
    # Why the permission manager refused, when it did.
    permission_reason: str = ""

    def error(self, message: str) -> "ToolResult":
        self.ok = False
        self.content = "Error: " + message
        return self


def _type_name(value) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _coerce(value, schema: dict, label: str):
    """Validate one value against a property schema and return it normalized."""
    expected = schema.get("type")

    if expected == "integer":
        if isinstance(value, bool):
            raise ToolArgumentError(f"{label} must be a whole number.")
        if isinstance(value, float):
            if not value.is_integer():
                raise ToolArgumentError(f"{label} must be a whole number.")
            value = int(value)
        elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
            value = int(value.strip())
        elif not isinstance(value, int):
            raise ToolArgumentError(f"{label} must be a whole number.")
    elif expected == "number":
        if isinstance(value, bool):
            raise ToolArgumentError(f"{label} must be a number.")
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError as exc:
                raise ToolArgumentError(f"{label} must be a number.") from exc
        if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise ToolArgumentError(f"{label} must be a number.")
        value = float(value)
    elif expected == "boolean":
        if isinstance(value, str) and value.lower() in ("true", "false"):
            value = value.lower() == "true"
        if not isinstance(value, bool):
            raise ToolArgumentError(f"{label} must be true or false.")
    elif expected == "string":
        if not isinstance(value, str):
            raise ToolArgumentError(f"{label} must be text.")
    elif expected == "array":
        if not isinstance(value, list):
            raise ToolArgumentError(f"{label} must be a list.")
    elif expected == "object":
        if not isinstance(value, dict):
            raise ToolArgumentError(f"{label} must be an object.")
    elif expected is not None:
        raise ToolArgumentError(f"{label} has an unsupported type.")

    if "enum" in schema and value not in schema["enum"]:
        choices = ", ".join(json.dumps(item) for item in schema["enum"])
        raise ToolArgumentError(f"{label} must be one of: {choices}.")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ToolArgumentError(f"{label} is too short (at least {schema['minLength']} characters).")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ToolArgumentError(f"{label} is too long (at most {schema['maxLength']} characters).")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolArgumentError(f"{label} must be at least {schema['minimum']}.")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolArgumentError(f"{label} must be at most {schema['maximum']}.")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ToolArgumentError(f"{label} needs at least {schema['minItems']} items.")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ToolArgumentError(f"{label} allows at most {schema['maxItems']} items.")
        item_schema = schema.get("items")
        if item_schema:
            value = [_coerce(item, item_schema, f"{label}[{index}]")
                     for index, item in enumerate(value)]

    return value


def validate_arguments(tool: Tool, arguments) -> dict:
    """Return normalized arguments, or raise ToolArgumentError with a clear message."""
    schema = tool.parameters or {}
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ToolArgumentError(f"arguments for {tool.name} must be an object.")

    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    allow_extra = bool(schema.get("additionalProperties", False))

    for key in arguments:
        if key not in properties and not allow_extra:
            known = ", ".join(sorted(properties)) or "none"
            raise ToolArgumentError(
                f"{tool.name} has no argument named {key!r} (known: {known})."
            )

    normalized = {}
    for key in required:
        if key not in arguments or arguments[key] is None:
            raise ToolArgumentError(f"{tool.name} needs the argument {key!r}.")

    for key, value in arguments.items():
        if value is None:
            continue
        if key not in properties:
            normalized[key] = value
            continue
        normalized[key] = _coerce(value, properties[key], key)
    return normalized


def _compact(value, limit: int = 80) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True) if value else "{}"
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_call(tool: Tool, arguments: dict) -> str:
    """Short human wording for '[checking: ...]'."""
    if tool.summary:
        try:
            return tool.summary(arguments)
        except Exception:
            pass
    if arguments:
        return f"{tool.name.replace('_', ' ')} ({_compact(arguments)})"
    return tool.name.replace("_", " ")


class Toolbox:
    def __init__(
        self,
        tools: list,
        context: ToolContext,
        permissions: Optional[PermissionManager] = None,
        log=None,
        max_output_chars: int = MAX_OUTPUT_CHARS,
        verifier=None,
    ):
        self.tools = {tool.name: tool for tool in tools}
        self.context = context
        self.permissions = permissions or PermissionManager(
            confirmer=None,
            allow_changes=context.allow_changes,
            log=log,
        )
        self.log = log
        self.max_output_chars = max_output_chars
        self.verifier = verifier

    # -- specs --------------------------------------------------------------

    def specs(self, exclude=()) -> list:
        """OpenAI/Ollama-style function specs for the model."""
        result = []
        for tool in self.tools.values():
            if tool.hidden or tool.name in exclude:
                continue
            result.append({
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            })
        return result

    def names(self) -> list:
        return [name for name, tool in self.tools.items() if not tool.hidden]

    def get(self, name: str) -> Optional[Tool]:
        return self.tools.get(name)

    # -- running ------------------------------------------------------------

    def _log(self, kind: str, **fields) -> None:
        if self.log is not None:
            try:
                self.log.event(kind, **fields)
            except Exception:
                pass

    def _cap(self, text: str, limit: Optional[int] = None) -> str:
        text = str(text)
        effective = int(limit) if limit else self.max_output_chars
        # A per-tool limit may be larger than the old global default, but never
        # unbounded: registry tools declare a small, auditable figure.
        effective = max(1, min(effective, HARD_OUTPUT_LIMIT))
        if len(text) <= effective:
            return text
        kept = text[:effective].rstrip()
        return kept + "\n[output cut off: too long. Ask a narrower question.]"

    def _execute(self, tool: Tool, normalized: dict) -> object:
        """Run a handler, enforcing its registry timeout when one is declared.

        Threads cannot be killed, so a timeout only stops waiting; the handler
        itself is required to use bounded subprocess calls. That is already the
        rule in checks.py and diagnostics.py.
        """
        timeout = tool.timeout_seconds
        if not timeout:
            return tool.handler(normalized, self.context)
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(tool.handler, normalized, self.context)
            return future.result(timeout=float(timeout))
        except concurrent.futures.TimeoutError as exc:
            raise TimeoutError(
                f"the check took longer than {int(float(timeout))} seconds and was stopped"
            ) from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def run(self, name: str, arguments) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            result = ToolResult(name, False, "", name)
            self._log("tool_refused", tool=name, reason="unknown tool")
            return result.error(
                f"there is no tool named {name!r}. Use only the tools in the list."
            )

        display = name.replace("_", " ")
        try:
            normalized = validate_arguments(tool, arguments)
        except ToolArgumentError as exc:
            self._log("tool_refused", tool=name, reason=str(exc))
            return ToolResult(name, False, "", display).error(str(exc))

        display = describe_call(tool, normalized)
        tier = normalize_tier(tool.tier)
        result = ToolResult(name, True, "", display, tier=tier, arguments=normalized)
        try:
            preview = tool.preview(normalized) if tool.preview else None
        except Exception:
            preview = None
        decision = self.permissions.decide(name, tier, preview)
        if not decision.allowed:
            result.declined = tier == APPROVAL_REQUIRED
            result.permission_reason = decision.reason
            message = decision.reason
            if tier == APPROVAL_REQUIRED:
                message = (f"the user did not approve this change ({decision.reason}). "
                           "Do not retry it.")
            self._log("tool_refused", tool=name, arguments=redact_value(normalized),
                      reason=decision.reason)
            return result.error(message)

        self._log("tool_start", tool=name, tier=tier,
                  arguments=redact_value(normalized))
        started = time.monotonic()
        # Bind the handler to the plan the user just approved. A handler that
        # rescans the filesystem here would open a time-of-check/time-of-use
        # gap between the preview and the change.
        self.context.approved_plan = getattr(preview, "plan", None) if preview else None
        verification_before = None
        if self.verifier is not None and tool.verification:
            try:
                verification_before = self.verifier.before(tool.verification, normalized,
                                                           self.context)
            except Exception as exc:
                verification_before = {"status": "NOT_AVAILABLE",
                                       "reason": sanitize(str(exc))}
        try:
            output = self._execute(tool, normalized)
            if output is None:
                output = "(no output)"
            if isinstance(output, str):
                text = output
                structured = None
            else:
                # A structured tool keeps its shape. It is sanitized before
                # either the model or the report engine sees it.
                structured = sanitize_structured(output)
                if not isinstance(structured, dict):
                    structured = {"value": structured}
                text = json.dumps(structured, ensure_ascii=False,
                                  sort_keys=True, default=str)
            result.content = self._cap(sanitize(text), tool.output_limit)
            result.evidence = structured if isinstance(structured, dict) else None
            result.ok = True
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # every tool failure is data for the model
            result.ok = False
            result.content = "Error: " + sanitize(f"{type(exc).__name__}: {exc}")
        finally:
            self.context.approved_plan = None
            result.seconds = time.monotonic() - started
            if self.verifier is not None and tool.verification:
                try:
                    result.verification = self.verifier.after(
                        tool.verification, normalized, self.context,
                        ok=result.ok, before=verification_before)
                except Exception as exc:
                    result.verification = {
                        "status": "INCONCLUSIVE",
                        "reason": "verification could not run: " + sanitize(str(exc)),
                    }

        self._log(
            "tool_done",
            tool=name,
            ok=result.ok,
            result_chars=len(result.content),
            seconds=round(result.seconds, 3),
        )
        return result
