"""
services.py - reusable application services shared by the CLI and desktop app.

Phase 3 adds a desktop interface and a history browser, but the diagnostic
engine must not be duplicated.  This module contains the wiring that both
front ends use: mode resolution, model choice, Ollama lifecycle, toolbox
construction, session creation, report building and support-bundle export.

It deliberately imports no GUI framework.  The desktop application imports
this module; the CLI keeps its existing presentation code.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .actions import build_action_tools
from .diagnostics import build_diagnostic_tools
from .modes import EMPLOYEE, Authorization, resolve_mode
from .ollama_client import DEFAULT_URL, OllamaClient, OllamaError
from .permissions import PermissionManager
from .profiler import collect_profile, summarize
from .prompts import build_system_prompt
from .reports import (ReportBuilder, load_report, render_employee,
                      render_technician, save_report)
from .runtime import Lifecycle
from .selector import (ModelSettings, ModelSpec, find_model, format_selection,
                       load_models, select_model, spec_from_ollama)
from .session import DEFAULT_MAX_TOOL_CALLS, DEFAULT_NUM_CTX, Session
from .support_bundle import (ExportError, build_preview,
                             export_support_bundle)
from .toolbox import ToolContext, Toolbox
from .verification import VerificationRecorder


@dataclass
class Environment:
    """Read-only facts collected before a session starts."""
    profile: dict
    summary: str
    authorization: Authorization
    models: list = field(default_factory=list)
    settings: Optional[ModelSettings] = None


@dataclass
class EngineState:
    """Everything the presentation layer needs for one diagnostic session."""
    environment: Environment
    client: OllamaClient
    lifecycle: Lifecycle
    tag: str
    spec: Optional[ModelSpec]
    session: Session
    toolbox: Optional[Toolbox]
    changes_allowed: bool
    downloaded: bool = False
    compatibility_warnings: list = field(default_factory=list)


def report_platform(profile: dict) -> dict:
    """Bounded platform facts for a report. No host name, user or address."""
    os_info = profile.get("os") or {}
    cpu = profile.get("cpu") or {}
    memory = profile.get("memory") or {}
    gpus = []
    for gpu in profile.get("gpus") or []:
        if isinstance(gpu, dict):
            gpus.append({"name": gpu.get("name"), "memory_gb": gpu.get("memory_gb")})
    return {
        "name": os_info.get("name"),
        "version": os_info.get("version"),
        "family": os_info.get("family"),
        "arch": os_info.get("arch") or profile.get("arch"),
        "environment": {
            "cpu": cpu.get("model"),
            "logical_cores": cpu.get("logical_cores"),
            "memory_gb": memory.get("total_gb"),
            "gpus": gpus,
        },
    }


def build_session_report(session: Session, authorization: Authorization,
                         profile: dict, tag: str) -> dict:
    """Build the structured report from the evidence the session collected."""
    builder = ReportBuilder(
        session.issue,
        mode=authorization.mode,
        platform_info=report_platform(profile),
        app_version=__version__,
        model=tag,
        model_id=tag,
    )
    for item in getattr(session, "evidence", []):
        builder.add_result(item["result"], item.get("tool"))
    report = builder.finalize(getattr(session, "last_answer", ""))
    session.report = report
    return report


def render_report(report: dict, mode: str) -> str:
    return render_technician(report) if mode == "technician" else render_employee(report)


def export_preview(report: dict, mode: str) -> tuple:
    return build_preview(report, mode)


def write_support_bundle(report: dict, mode: str, destination: Optional[str] = None,
                         overwrite: bool = False, preview: Optional[tuple] = None) -> str:
    """Write a bundle only when the caller has already obtained consent."""
    return export_support_bundle(report, destination=destination, mode=mode,
                                 consent=True, overwrite=overwrite, preview=preview)


def save_report_to_history(report: dict, directory=None) -> str:
    return save_report(report, directory=directory)


def load_report_file(path: str) -> dict:
    return load_report(path)


def default_report_directory() -> Path:
    return Path.home() / ".pcaid" / "reports"


def resolve_environment(mode: str = EMPLOYEE, technician_policy: Optional[str] = None,
                        check_network: bool = True, profile: Optional[dict] = None) -> Environment:
    """Resolve mode and collect the PC profile. Safe to run off the UI thread."""
    authorization = resolve_mode(mode, technician_policy)
    if profile is None:
        profile = collect_profile(check_network=check_network)
    pc_summary = summarize(profile)
    try:
        models, settings = load_models()
    except (OSError, ValueError):
        models, settings = [], ModelSettings()
    return Environment(profile=profile, summary=pc_summary,
                       authorization=authorization, models=models, settings=settings)


def choose_model(environment: Environment, requested_tag: Optional[str] = None,
                 preference: str = "auto", ctx: int = DEFAULT_NUM_CTX,
                 allowed_tags: Optional[set] = None) -> tuple:
    """Return (tag, spec, selection_text, warnings) or raise ValueError.

    An administrator-managed allowed-tags set is enforced before any download.
    """
    models = environment.models
    settings = environment.settings or ModelSettings()
    if allowed_tags is None:
        from .model_catalog import load_policy
        state = load_policy()
        if state.error:
            raise ValueError("The managed model policy cannot be trusted: " + state.error)
        if state.active:
            raise ValueError(
                "A managed model policy is active. The caller must supply the "
                "installed approved model tags; unapproved models are refused.")
    if requested_tag:
        if allowed_tags is not None and requested_tag not in allowed_tags:
            raise ValueError(
                f"The model {requested_tag} is not approved by the managed model policy.")
        spec = find_model(models, requested_tag)
        if spec is not None:
            from .selector import assess_model
            assessment = assess_model(spec, profile=environment.profile,
                                      settings=settings, context_tokens=ctx)
            if not assessment.possible:
                raise ValueError(f"{spec.name} ({requested_tag}) cannot run on this PC: "
                                 f"{assessment.problem}")
            return requested_tag, spec, "", [assessment.problem] if assessment.problem else []
        return requested_tag, None, "", [
            "This tag is not in models.json; pcaid will preflight it from Ollama metadata."
        ]

    selection = select_model(environment.profile, models, preference, settings, ctx)
    if selection.model is None:
        raise ValueError("This PC cannot run any of the local models.\n" +
                         format_selection(selection, show_table=True))
    tag = selection.model.ollama_tag
    if allowed_tags is not None and tag not in allowed_tags:
        # Fall back to the largest approved model that fits, if any.
        approved = [a for a in selection.assessments
                    if a.possible and a.model.ollama_tag in allowed_tags]
        if not approved:
            raise ValueError("No model approved by the managed policy can run on this PC.")
        tag = approved[-1].model.ollama_tag
    return tag, selection.model, format_selection(selection), list(selection.warnings)


def preflight_custom_model(client: OllamaClient, tag: str, profile: dict,
                           ctx: int, settings: Optional[ModelSettings] = None) -> tuple:
    """Best-effort preflight for a tag that is not in models.json."""
    settings = settings or ModelSettings()
    try:
        details = client.model_details(tag)
    except OllamaError:
        return None, True
    if details is None:
        return None, True
    try:
        show_info = client.show(tag)
    except OllamaError:
        show_info = {}
    spec = spec_from_ollama(tag, details, show_info)
    if spec is None:
        return None, True
    from .selector import assess_model
    assessment = assess_model(spec, profile=profile, settings=settings,
                              context_tokens=ctx)
    return spec, assessment.possible


def build_toolbox(family: str, mode: str, changes_allowed: bool,
                  asker: Optional[Callable[[str, list], str]] = None,
                  confirmer: Optional[Callable[[str], bool]] = None,
                  log=None) -> Toolbox:
    """Build the shared diagnostic toolbox. The model never gets a shell."""
    tools = build_diagnostic_tools(family, mode=mode)
    if changes_allowed:
        tools += build_action_tools(family)
    permissions = PermissionManager(confirmer=confirmer,
                                    allow_changes=changes_allowed, log=log)
    context = ToolContext(family=family or "", asker=asker,
                          allow_changes=changes_allowed)
    return Toolbox(tools, context, permissions=permissions, log=log,
                   verifier=VerificationRecorder(family or ""))


class TroubleshootingEngine:
    """Prepares and runs one session using the existing Phase 1/2 engine."""

    def __init__(self, mode: str = EMPLOYEE,
                 technician_policy: Optional[str] = None,
                 ollama_url: str = DEFAULT_URL,
                 ctx: int = DEFAULT_NUM_CTX,
                 max_tools: int = DEFAULT_MAX_TOOL_CALLS,
                 allow_changes: bool = False,
                 no_changes: bool = False,
                 requested_model: Optional[str] = None,
                 preference: str = "auto",
                 allowed_model_tags: Optional[set] = None,
                 profile: Optional[dict] = None,
                 check_network: bool = True,
                 log=None,
                 status: Optional[Callable[[str], None]] = None,
                 download_progress: Optional[Callable[[dict], None]] = None,
                 asker: Optional[Callable[[str, list], str]] = None,
                 confirmer: Optional[Callable[[str], bool]] = None,
                 allow_download: bool = True,
                 state_dir: Optional[str] = None):
        self.mode = mode
        self.technician_policy = technician_policy
        self.ollama_url = ollama_url
        self.ctx = ctx
        self.max_tools = max_tools
        self.allow_changes = allow_changes
        self.no_changes = no_changes
        self.requested_model = requested_model
        self.preference = preference
        self.allowed_model_tags = allowed_model_tags
        self.profile = profile
        self.check_network = check_network
        self.log = log
        self.status = status or (lambda _text: None)
        self.download_progress = download_progress
        self.asker = asker
        self.confirmer = confirmer
        self.allow_download = allow_download
        self.state_dir = state_dir
        self.state: Optional[EngineState] = None

    def _say(self, text: str) -> None:
        if self.log is not None:
            try:
                self.log.event("setup", message=text)
            except Exception:
                pass
        try:
            self.status(text)
        except Exception:
            pass

    def open(self, issue: str) -> EngineState:
        """Collect the profile, prepare the model and build a ready Session."""
        environment = resolve_environment(self.mode, self.technician_policy,
                                          self.check_network, self.profile)
        self._say("Checking this PC...")
        authorization = environment.authorization
        tag, spec, selection_text, warnings = choose_model(
            environment, self.requested_model, self.preference, self.ctx,
            self.allowed_model_tags)
        if selection_text:
            self._say(selection_text)
        for warning in warnings:
            self._say("Warning: " + warning)
        if self.log is not None:
            try:
                self.log.event("mode", mode=authorization.mode,
                               technician_authorized=authorization.technician_authorized,
                               reason=authorization.reason)
            except Exception:
                pass

        client = OllamaClient(self.ollama_url)
        client.version()  # fail fast with a clear OllamaError
        compatibility = client.check_compatibility()

        if spec is None:
            spec, may_continue = preflight_custom_model(
                client, tag, environment.profile, self.ctx, environment.settings)
            if not may_continue:
                raise ValueError(f"{tag} cannot run on this PC.")

        lifecycle = Lifecycle(
            client, unload=False, state_dir=self.state_dir, log=self.log,
            out=self._say, progress=self.download_progress,
        )
        lifecycle.sweep_orphans()
        self._say(f"Preparing model {tag}...")
        downloaded = lifecycle.prepare(
            tag, expected_gb=spec.download_gb if spec else None,
            allow_download=self.allow_download)
        if spec is None:
            spec, may_continue = preflight_custom_model(
                client, tag, environment.profile, self.ctx, environment.settings)
            if not may_continue:
                lifecycle.finish(tag, downloaded)
                raise ValueError(f"{tag} cannot run on this PC.")

        tools_supported = client.supports_tools(tag) and compatibility.can_use_tools
        tools_on = bool(tools_supported)
        requested_changes = bool(tools_on and self.allow_changes and not self.no_changes)
        changes_allowed = bool(requested_changes and authorization.allow_modifications)
        family = (environment.profile.get("os") or {}).get("family") or ""

        toolbox = None
        if tools_on:
            toolbox = build_toolbox(family, authorization.mode, changes_allowed,
                                    asker=self.asker, confirmer=self.confirmer,
                                    log=self.log)

        variant = "plain"
        if tools_on:
            variant = "small" if (spec and spec.id in ("tiny", "small")) else "tools"
        os_info = environment.profile.get("os") or {}
        os_name = os_info.get("name")
        if os_name == "macOS" and os_info.get("version"):
            os_name = f"macOS {os_info['version']}"
        base_prompt = build_system_prompt(
            environment.summary, os_name, os_info.get("family"),
            variant=variant, allow_changes=changes_allowed,
            max_tool_calls=self.max_tools, mode=authorization.mode,
            technician_authorized=authorization.technician_authorized,
        )

        self._say(f"Loading {tag} into memory (this can take a minute)...")
        client.preload(tag, self.ctx)
        session = Session(client, tag, base_prompt, issue, num_ctx=self.ctx,
                          think=None, toolbox=toolbox, max_tool_calls=self.max_tools)
        state = EngineState(environment=environment, client=client,
                            lifecycle=lifecycle, tag=tag, spec=spec,
                            session=session, toolbox=toolbox,
                            changes_allowed=changes_allowed,
                            downloaded=downloaded,
                            compatibility_warnings=list(compatibility.warnings))
        self.state = state
        self._say(f"Model ready ({tag}).")
        return state

    def close(self) -> None:
        """Unregister the session. Never deletes a model or a report."""
        if self.state is not None:
            try:
                self.state.lifecycle.finish(self.state.tag, self.state.downloaded)
            except Exception:
                pass


def utc_timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
