"""
permissions.py - decide whether a tool may run, and ask the user when needed.

Permission classes are a property of the tool, never of the model tier and
never of whether pcaid happens to be running as administrator/root:

  READ_ONLY          runs automatically, changes nothing
  APPROVAL_REQUIRED  shows a preview and waits for an explicit yes
  PRIVILEGED         needs administrator/root; pcaid never elevates, so it is
                     refused and the user is told what to run manually
  BLOCKED            never runs and cannot be unlocked in this prototype

Policy (Phase 1):
  * The default is read-only. Change tools are only offered with
    --allow-changes, and every change still needs the user's yes.
  * --no-changes always wins, even if --allow-changes is also present.
  * pcaid never calls sudo, UAC, runas or any broad privileged helper.
  * No answer (end of input) means no.
  * A model size never changes these rules.

The manager knows nothing about the tools themselves, so it can be tested on
its own.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

READ_ONLY = "read_only"
APPROVAL_REQUIRED = "approval_required"
PRIVILEGED = "privileged"
BLOCKED = "blocked"

# Backwards-compatible names. New code should use the names above.
READ = READ_ONLY
WRITE = APPROVAL_REQUIRED

_ALLOWED_TIERS = (READ_ONLY, APPROVAL_REQUIRED, PRIVILEGED, BLOCKED)


def normalize_tier(tier: str) -> str:
    """Map old/unknown tier spellings onto the four permission classes."""
    text = str(tier or "").strip().lower()
    if text == "read":
        return READ_ONLY
    if text == "write":
        return APPROVAL_REQUIRED
    return text if text in _ALLOWED_TIERS else BLOCKED


@dataclass(frozen=True)
class ChangePreview:
    """What the user is shown before a change is allowed."""
    action: str                 # one line: what will happen
    detail: str = ""            # a little more context, optional
    undo: str = ""              # how to undo it, or why it cannot be undone
    warning: str = ""           # extra risk note
    scope: str = ""             # what exactly will be touched (real data)
    # Opaque, tool-specific plan built while the preview is shown. The toolbox
    # hands it back to the handler so an approved change executes exactly the
    # targets the user saw, not a fresh scan taken after approval (TOCTOU).
    plan: object = None


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str


class PermissionManager:
    def __init__(
        self,
        confirmer: Optional[Callable[[str], bool]] = None,
        allow_changes: bool = False,
        log=None,
    ):
        """`confirmer` receives the full preview text and returns True for yes."""
        self.confirmer = confirmer
        self.allow_changes = bool(allow_changes)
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
        if preview.scope:
            lines.append("Scope: " + preview.scope)
        if preview.detail:
            lines.append(preview.detail)
        if preview.warning:
            lines.append("Warning: " + preview.warning)
        lines.append("Undo: " + (preview.undo or "this cannot be undone automatically."))
        lines.append(f"Tool: {name}")
        return "\n".join(lines)

    def decide(self, name: str, tier: str, preview: Optional[ChangePreview] = None) -> Decision:
        tier = normalize_tier(tier)

        if tier == READ_ONLY:
            return Decision(True, "read-only")

        if tier == BLOCKED:
            decision = Decision(False, "this action is blocked for safety")
            self._record("permission", tool=name, tier=tier, allowed=False,
                         reason=decision.reason)
            return decision

        if tier == PRIVILEGED:
            decision = Decision(
                False,
                "this action needs administrator/root rights. pcaid never elevates "
                "itself; run the step manually if you understand it",
            )
            self._record("permission", tool=name, tier=tier, allowed=False,
                         reason=decision.reason)
            return decision

        # APPROVAL_REQUIRED
        if not self.allow_changes:
            decision = Decision(
                False,
                "changes are disabled (read-only by default; start with "
                "--allow-changes only if you want to approve changes)",
            )
            self._record("permission", tool=name, tier=tier, allowed=False,
                         reason=decision.reason)
            return decision

        if preview is None:
            preview = ChangePreview(action=name)

        if self.confirmer is None:
            decision = Decision(False, "no one is available to approve the change")
            self._record("permission", tool=name, tier=tier, allowed=False,
                         reason=decision.reason)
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
