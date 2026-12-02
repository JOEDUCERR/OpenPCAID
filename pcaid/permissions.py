"""
permissions.py - decide whether a tool may run, and ask the user when needed.

Policy (PROJECT.md, step 5):
  * Read-only tools run automatically.
  * A tool that changes the PC shows exactly what it will do, what it changes
    and how to undo it, then waits for a yes.
  * Destructive actions are blocked outright. There is no "yes" that unlocks
    them in this prototype.
  * If changes are disabled (--no-changes), write tools are refused even if
    the model asks for them.
  * No answer (end of input) means no.

The manager knows nothing about the tools themselves, so it can be tested on
its own.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

READ = "read"
WRITE = "write"
BLOCKED = "blocked"


@dataclass(frozen=True)
class ChangePreview:
    """What the user is shown before a change is allowed."""
    action: str                 # one line: what will happen
    detail: str = ""            # a little more context, optional
    undo: str = ""              # how to undo it, or why it cannot be undone
    warning: str = ""           # extra risk note


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


class PermissionManager:
    def __init__(
        self,
        confirmer: Optional[Callable[[str], bool]] = None,
        allow_changes: bool = True,
        log=None,
    ):
        """`confirmer` receives the full preview text and returns True for yes."""
        self.confirmer = confirmer
        self.allow_changes = allow_changes
        self.log = log

    def _record(self, kind: str, **fields) -> None:
        if self.log is not None:
            try:
                self.log.event(kind, **fields)
            except Exception:
                pass  # logging must never break the tool

    @staticmethod
    def format_preview(name: str, preview: ChangePreview) -> str:
        lines = [f"The assistant wants to change this PC: {preview.action}"]
        if preview.detail:
            lines.append(preview.detail)
        if preview.warning:
            lines.append("Warning: " + preview.warning)
        lines.append("Undo: " + (preview.undo or "this cannot be undone automatically."))
        lines.append(f"Tool: {name}")
        return "\n".join(lines)

    def decide(self, name: str, tier: str, preview: Optional[ChangePreview] = None) -> Decision:
        if tier == BLOCKED:
            decision = Decision(False, "this action is blocked for safety")
            self._record("permission", tool=name, tier=tier, allowed=False, reason=decision.reason)
            return decision

        if tier != WRITE:
            return Decision(True, "read-only")

        if not self.allow_changes:
            decision = Decision(False, "changes are disabled (--no-changes)")
            self._record("permission", tool=name, tier=tier, allowed=False, reason=decision.reason)
            return decision

        if preview is None:
            preview = ChangePreview(action=name)

        if self.confirmer is None:
            decision = Decision(False, "no one is available to approve the change")
            self._record("permission", tool=name, tier=tier, allowed=False, reason=decision.reason)
            return decision

        text = self.format_preview(name, preview)
        try:
            allowed = bool(self.confirmer(text))
        except (EOFError, KeyboardInterrupt):
            allowed = False
        except Exception:
            allowed = False
        decision = Decision(allowed, "approved by the user" if allowed else "the user declined")
        self._record("permission", tool=name, tier=tier, allowed=allowed,
                     action=preview.action, reason=decision.reason)
        return decision
