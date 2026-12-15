"""
selector.py - decide which model (if any) this PC should run.

This is pure logic. It takes the profile dict from profiler.py and the model
list from models.json and returns a Selection. It never downloads anything,
never touches the hardware and never calls a model, so it can be tested with
made-up profiles (see tests/test_selector.py).

Memory is estimated from the model itself, not from a hand-written RAM number:

    weights + KV cache + runtime overhead + operating-system reserve

The KV cache grows with the context window. The estimate is deliberately
conservative: the numbers in models.json are estimates, and Ollama's real
allocation depends on the quantisation, the backend and the driver. Every
estimate says so in the text the user sees.

Rules:
  * Hardware limits are hard. Available memory and free disk decide which
    models are possible at all. A user preference can never push past them.
  * Three outcomes are reported for every tier:
        recommended      - fits with headroom and should be usable
        can_run          - fits, but slowly or with little spare memory
        not_recommended  - does not fit the hard limits
  * Among the models that fit:
        auto  -> the largest recommended one (smallest that fits if none is)
        light -> the smallest one
        heavy -> the largest one that fits, even if it may be slow
  * `--ctx` is honoured: a larger context needs a larger KV cache.
  * Every decision comes with plain-language reasons, so the user (and the
    log) can see why a model was chosen or why none was.

The tier list is data (models.json), not code. No tier grants extra
permissions.

Try it:
    python -m pcaid.selector                  # probe this PC, auto choice
    python -m pcaid.selector --light          # force the lightest model
    python -m pcaid.selector --heavy          # largest model that fits
    python -m pcaid.selector --ctx 4096       # estimate with a smaller context
    python -m pcaid.selector --profile p.json # use a saved profile instead
"""
from __future__ import annotations

import argparse
import codecs
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

PREFERENCES = ("auto", "light", "heavy")
OUTCOME_RECOMMENDED = "recommended"
OUTCOME_CAN_RUN = "can_run"
OUTCOME_NOT_RECOMMENDED = "not_recommended"
OUTCOMES = (OUTCOME_RECOMMENDED, OUTCOME_CAN_RUN, OUTCOME_NOT_RECOMMENDED)

MODELS_FILE = Path(__file__).with_name("models.json")

# Only these GPUs count as "can speed up the model". NVIDIA needs the CUDA
# driver, which nvidia-smi (used by the profiler) confirms. Apple Silicon is
# handled separately as unified memory. AMD and Intel GPUs are ignored until a
# runtime that supports them is chosen (PROJECT.md).
ACCELERATED_VENDORS = ("NVIDIA",)

# Even when the model sits in GPU memory, the runtime and OS still need RAM.
MIN_RAM_WITH_GPU_GB = 2.0

# Ollama's llama.cpp CUDA backend reserves a large compute buffer for the
# multimodal projector even when no image is sent. Measured on 2026-12-16 with
# Ollama 0.32.14 and Qwen3.5 9B: 4657.81 MiB of extra CUDA compute buffer at
# startup. The existing tier weights/runtime estimates already overstate the
# model by roughly 2 GB, so this conservative allowance closes the gap and
# keeps 9B off ~11 GB cards where it crashed with CUDA out of memory mid-turn.
GPU_VISION_OVERHEAD_GB = 2.5

GB = 1024 ** 3
MIB = 1024 ** 2


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ModelSettings:
    """Estimator settings from models.json, with conservative defaults."""
    disk_headroom_gb: float = 2.0
    default_context_tokens: int = 8192
    os_reserve_gb: float = 1.0
    os_reserve_fraction: float = 0.15
    recommended_headroom_gb: float = 0.5
    gpu_reserve_fraction: float = 0.10
    gpu_reserve_min_gb: float = 0.5
    default_kv_kib_per_token: float = 64.0
    concurrent_sequences: int = 1

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "ModelSettings":
        data = data or {}
        defaults = cls()
        values = {}
        for name in cls.__dataclass_fields__:
            raw = data.get(name, getattr(defaults, name))
            try:
                values[name] = type(getattr(defaults, name))(raw)
            except (TypeError, ValueError):
                values[name] = getattr(defaults, name)
        if values["default_context_tokens"] < 1:
            values["default_context_tokens"] = 8192
        if values["concurrent_sequences"] < 1:
            values["concurrent_sequences"] = 1
        return cls(**values)


def architecture_kv_bytes(architecture: Optional[dict]) -> Optional[int]:
    """Compute KV-cache bytes per token from explicit architecture fields.

    Returns None when the metadata is incomplete, so callers can fall back to
    the precomputed value or the conservative default. Only full-attention
    layers are counted; hybrid linear-attention layers do not keep this cache.
    """
    architecture = architecture or {}
    try:
        full_layers = architecture.get("full_attention_layers")
        if full_layers is None:
            full_layers = architecture.get("layers")
        layers = int(full_layers or 0)
        kv_heads = int(architecture.get("kv_heads") or 0)
        head_dim = int(architecture.get("head_dim") or 0)
        element_bytes = int(architecture.get("kv_cache_bytes_per_element") or 0)
    except (TypeError, ValueError):
        return None
    if not (layers and kv_heads and head_dim and element_bytes):
        return None
    # Two tensors (keys and values) per layer, per token.
    return 2 * layers * kv_heads * head_dim * element_bytes


@dataclass(frozen=True)
class ModelSpec:
    """One entry of models.json. Field names must match the JSON keys."""
    id: str
    name: str
    ollama_tag: str
    download_gb: float
    weights_gb: float = 0.0
    runtime_overhead_gb: float = 0.5
    gpu_runtime_overhead_gb: float = 0.0
    cpu_min_threads: int = 2
    supports_tools: bool = True
    architecture: dict = field(default_factory=dict)
    notes: str = ""

    @property
    def max_context_tokens(self) -> int:
        try:
            return int(self.architecture.get("max_context_tokens") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def kv_bytes_per_token(self) -> Optional[int]:
        """KV bytes per token, computed from the architecture when possible.

        For a hybrid model only the full-attention layers keep a KV cache.
        Per token per layer that is 2 (K and V) * kv_heads * head_dim *
        bytes per element. The precomputed `kv_bytes_per_token` value is kept
        as a fallback for model entries that do not list the architecture.
        """
        computed = architecture_kv_bytes(self.architecture)
        if computed is not None:
            return computed
        value = self.architecture.get("kv_bytes_per_token")
        try:
            return int(value) if value else None
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True)
class Capacity:
    """What this PC offers, read from the profile. None means unknown."""
    free_ram_gb: Optional[float]
    total_ram_gb: Optional[float]
    threads: Optional[int]
    accelerator: str                # "none", "discrete" or "unified"
    vram_gb: Optional[float]        # best usable discrete GPU total, else None
    vram_free_gb: Optional[float]   # free VRAM when the driver reports it
    free_disk_gb: Optional[float]
    internet: Optional[bool]
    memory_note: str = ""


@dataclass(frozen=True)
class MemoryEstimate:
    """A transparent memory calculation for one model at one context size."""
    mode: str                       # "gpu", "unified" or "cpu"
    context_tokens: int
    weights_gb: float
    kv_cache_gb: float
    runtime_overhead_gb: float
    reserve_gb: float
    required_gb: float
    available_gb: Optional[float]
    headroom_gb: Optional[float]
    fits: bool
    source: str = "estimated"
    requested_tokens: int = 0
    clamped: bool = False

    def describe(self) -> str:
        where = {"gpu": "GPU memory", "unified": "shared memory",
                 "cpu": "system RAM"}.get(self.mode, "memory")
        text = (f"{where}: about {self.required_gb:.1f} GB "
                f"({self.weights_gb:.1f} weights + {self.kv_cache_gb:.1f} KV cache "
                f"at {self.context_tokens} tokens + {self.runtime_overhead_gb:.1f} runtime "
                f"+ {self.reserve_gb:.1f} reserve)")
        if self.clamped and self.requested_tokens:
            text += (f"; the requested {self.requested_tokens} tokens exceed the model "
                     f"maximum, so the estimate uses {self.context_tokens}")
        if self.available_gb is not None:
            text += f"; {self.available_gb:.1f} GB available"
        return text


@dataclass(frozen=True)
class Assessment:
    """How one model fares on this PC."""
    model: ModelSpec
    outcome: str            # OUTCOME_*
    memory: MemoryEstimate
    problem: str = ""       # why it is not recommended ('' if fine)
    disk_problem: str = ""

    @property
    def possible(self) -> bool:
        """Backwards-compatible name: the hard memory/disk limits are met."""
        return self.outcome != OUTCOME_NOT_RECOMMENDED

    @property
    def comfortable(self) -> bool:
        """Backwards-compatible name: the model is recommended."""
        return self.outcome == OUTCOME_RECOMMENDED


@dataclass(frozen=True)
class Selection:
    model: Optional[ModelSpec]      # None = no model can run on this PC
    preference: str
    reasons: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    assessments: list = field(default_factory=list)
    context_tokens: int = 8192
    settings: Optional[ModelSettings] = None


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_models(path: Path = MODELS_FILE) -> tuple:
    """Read models.json. Returns (models smallest-first, ModelSettings)."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)

    try:
        models = [ModelSpec(**entry) for entry in data["models"]]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"{path.name}: bad model entry ({exc})") from exc

    if not models:
        raise ValueError(f"{path.name}: no models listed")
    if len({model.id for model in models}) != len(models):
        raise ValueError(f"{path.name}: model ids must be unique")

    def size(model: ModelSpec) -> float:
        weights = model.weights_gb or model.download_gb
        return weights + (model.kv_bytes_per_token or 0) / GB

    for smaller, larger in zip(models, models[1:]):
        if size(larger) <= size(smaller):
            raise ValueError(
                f"{path.name}: list models smallest first "
                f"({larger.id} is not larger than {smaller.id})"
            )

    return models, ModelSettings.from_dict(data.get("settings"))


def find_model(models: list, tag: str) -> Optional[ModelSpec]:
    """Find a tier by Ollama tag, tolerating a missing ':latest'."""
    for model in models:
        if model.ollama_tag == tag or model.ollama_tag.split(":")[0] == tag:
            return model
        if ":" not in tag and model.ollama_tag == tag + ":latest":
            return model
    return None


def spec_from_ollama(tag: str, details: Optional[dict],
                     show_info: Optional[dict] = None) -> Optional[ModelSpec]:
    """Build a best-effort ModelSpec for a tag that is not in models.json.

    `details` is the /api/tags entry (it carries the on-disk size); `show_info`
    is /api/show, whose model_info gives the layer/head/context metadata. This
    lets `--model <unlisted tag>` get the same memory preflight as a tier
    instead of being accepted with only a warning. Returns None when the size
    is unknown, because guessing would defeat the check.
    """
    details = details or {}
    try:
        size_bytes = float(details.get("size") or 0)
    except (TypeError, ValueError):
        size_bytes = 0.0
    if size_bytes <= 0:
        return None

    meta = details.get("details") or {}
    info = show_info or {}
    model_info = info.get("model_info") or {}
    values = {}
    for key, value in model_info.items():
        short = str(key).split(".")[-1]
        if short in ("block_count", "head_count_kv", "key_length",
                     "value_length", "context_length", "embedding_length"):
            values[short] = value

    try:
        layers = int(values.get("block_count") or 0)
    except (TypeError, ValueError):
        layers = 0
    try:
        kv_heads = int(values.get("head_count_kv") or 0)
    except (TypeError, ValueError):
        kv_heads = 0
    head_dim = 0
    for key in ("key_length", "value_length"):
        try:
            head_dim = max(head_dim, int(values.get(key) or 0))
        except (TypeError, ValueError):
            pass
    try:
        context = int(values.get("context_length")
                      or meta.get("context_length") or 0)
    except (TypeError, ValueError):
        context = 0

    projector = info.get("projector_info")
    has_vision = bool(isinstance(projector, dict)
                      and projector.get("clip.has_vision_encoder"))
    if not has_vision:
        capabilities = info.get("capabilities")
        has_vision = bool(isinstance(capabilities, list)
                          and "vision" in capabilities)

    architecture = {
        "family": meta.get("family") or "unknown",
        "kind": "custom tag from Ollama",
        "layers": layers or None,
        # A custom tag's hybrid layout is unknown; counting every block is the
        # conservative choice (it can only overestimate the KV cache).
        "full_attention_layers": layers or None,
        "kv_heads": kv_heads or None,
        "head_dim": head_dim or None,
        "kv_cache_bytes_per_element": 2,
        "max_context_tokens": context,
        "source": "Ollama /api/tags + /api/show; estimated, not measured",
        "estimated": True,
    }
    size_gb = size_bytes / GB
    return ModelSpec(
        id="custom",
        name=tag,
        ollama_tag=tag,
        download_gb=round(size_gb, 2),
        weights_gb=round(size_gb * 0.95, 2),
        runtime_overhead_gb=0.7,
        gpu_runtime_overhead_gb=GPU_VISION_OVERHEAD_GB if has_vision else 0.0,
        architecture=architecture,
    )


def _read_json(path: str) -> dict:
    """Read a JSON file written by either Python or Windows PowerShell.

    PowerShell's '>' operator saves UTF-16, which json.load cannot read.
    """
    raw = Path(path).read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig")
    return json.loads(text)


# ---------------------------------------------------------------------------
# Reading the profile
# ---------------------------------------------------------------------------

def read_capacity(profile: dict) -> Capacity:
    memory = profile.get("memory") or {}
    cpu = profile.get("cpu") or {}
    disk = profile.get("disk") or {}
    network = profile.get("network")
    gpus = profile.get("gpus") or []

    # Discrete GPUs we can use: NVIDIA with a known VRAM size.
    usable = [
        gpu for gpu in gpus
        if gpu.get("vendor") in ACCELERATED_VENDORS
        and not gpu.get("unified_memory")
        and (gpu.get("vram_gb") or gpu.get("vram_free_gb"))
    ]
    if usable:
        accelerator = "discrete"
        vram = max(float(gpu.get("vram_gb") or gpu.get("vram_free_gb")) for gpu in usable)
        free_values = [float(gpu["vram_free_gb"]) for gpu in usable
                       if gpu.get("vram_free_gb") is not None]
        vram_free = max(free_values) if free_values else None
    elif any(gpu.get("unified_memory") for gpu in gpus):
        accelerator, vram, vram_free = "unified", None, None
    else:
        accelerator, vram, vram_free = "none", None, None

    internet = None
    if network is not None:
        internet = any((network.get("model_hosts_reachable") or {}).values())

    # Ollama stores models on the home/system drive, not necessarily in temp.
    # Use the smaller free value we know about so the check cannot overstate it.
    disk_candidates = []
    for part in (disk.get("system_drive"), disk.get("temp_dir")):
        if isinstance(part, dict) and part.get("free_gb") is not None:
            disk_candidates.append(float(part["free_gb"]))
    free_disk = min(disk_candidates) if disk_candidates else None

    return Capacity(
        free_ram_gb=memory.get("available_gb"),
        total_ram_gb=memory.get("total_gb"),
        threads=cpu.get("logical_cores"),
        accelerator=accelerator,
        vram_gb=vram,
        vram_free_gb=vram_free,
        free_disk_gb=free_disk,
        internet=internet,
        memory_note=str(memory.get("available_note") or ""),
    )


# ---------------------------------------------------------------------------
# Estimating memory
# ---------------------------------------------------------------------------

def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _kv_gb(model: ModelSpec, context_tokens: int, settings: ModelSettings) -> float:
    per_token = model.kv_bytes_per_token
    if per_token is None:
        per_token = int(settings.default_kv_kib_per_token * 1024)
    sequences = max(1, settings.concurrent_sequences)
    return (per_token * context_tokens * sequences) / GB


def estimate_memory(
    model: ModelSpec,
    cap: Capacity,
    context_tokens: int,
    settings: ModelSettings,
) -> MemoryEstimate:
    """Estimate the memory this model needs at this context size.

    Two modes are considered for a discrete GPU: the whole model on the GPU,
    and the model on the CPU. The GPU is preferred when it fits, because it is
    much faster. If neither fits, the smaller shortfall is reported.
    """
    requested = max(1, int(context_tokens or settings.default_context_tokens))
    maximum = model.max_context_tokens
    used_ctx = min(requested, maximum) if maximum else requested
    clamped = bool(maximum and requested > maximum)
    weights = model.weights_gb or model.download_gb * 0.95
    base_overhead = model.runtime_overhead_gb
    kv = _kv_gb(model, used_ctx, settings)

    total_ram = cap.total_ram_gb
    if total_ram is not None and total_ram > 0:
        os_reserve = max(settings.os_reserve_gb, total_ram * settings.os_reserve_fraction)
    else:
        os_reserve = settings.os_reserve_gb

    def make(mode: str, reserve: float, available: Optional[float]) -> MemoryEstimate:
        overhead = base_overhead
        if mode == "gpu":
            overhead += model.gpu_runtime_overhead_gb
        required = weights + kv + overhead + reserve
        headroom = None if available is None else available - required
        return MemoryEstimate(
            mode=mode,
            context_tokens=used_ctx,
            weights_gb=weights,
            kv_cache_gb=kv,
            runtime_overhead_gb=overhead,
            reserve_gb=reserve,
            required_gb=required,
            available_gb=available,
            headroom_gb=headroom,
            fits=available is not None and available >= required,
            source=(model.architecture.get("source") or "estimated"),
            requested_tokens=requested,
            clamped=clamped,
        )

    if cap.accelerator == "discrete" and cap.vram_gb:
        gpu_reserve = max(settings.gpu_reserve_min_gb,
                          cap.vram_gb * settings.gpu_reserve_fraction)
        # Prefer free VRAM (the driver knows what is already allocated); fall
        # back to total VRAM when the driver cannot report free memory.
        gpu_available = cap.vram_free_gb if cap.vram_free_gb is not None else cap.vram_gb
        gpu = make("gpu", gpu_reserve, gpu_available)
        ram_available = cap.free_ram_gb
        if ram_available is not None:
            ram_available = max(0.0, ram_available - MIN_RAM_WITH_GPU_GB)
        cpu = make("cpu", os_reserve, ram_available)
        if gpu.fits:
            return gpu
        if cpu.fits:
            return cpu
        # Neither fits. Report the mode that is closest, so the explanation is
        # about the right resource.
        return gpu if (gpu.headroom_gb or -999) >= (cpu.headroom_gb or -999) else cpu

    available = cap.free_ram_gb
    if cap.accelerator == "unified":
        return make("unified", os_reserve, available)
    return make("cpu", os_reserve, available)


# ---------------------------------------------------------------------------
# Assessing models
# ---------------------------------------------------------------------------

def assess_model(
    model: ModelSpec,
    cap: Optional[Capacity] = None,
    settings: Optional[ModelSettings] = None,
    context_tokens: Optional[int] = None,
    profile: Optional[dict] = None,
) -> Assessment:
    """Assess one model. Accepts either a Capacity or a profile dict."""
    if cap is None:
        cap = read_capacity(profile or {})
    settings = settings or ModelSettings()
    ctx = context_tokens or settings.default_context_tokens
    memory = estimate_memory(model, cap, ctx, settings)

    disk_needed = model.download_gb + settings.disk_headroom_gb
    disk_problem = ""
    if cap.free_disk_gb is not None and cap.free_disk_gb < disk_needed:
        disk_problem = (f"needs {disk_needed:.1f} GB free disk space (download plus "
                        f"working room); {cap.free_disk_gb:.1f} GB is free")
        return Assessment(model, OUTCOME_NOT_RECOMMENDED, memory, disk_problem, disk_problem)

    if not memory.fits:
        if memory.available_gb is None:
            problem = "cannot be checked because available memory could not be read"
        else:
            problem = memory.describe()
        return Assessment(model, OUTCOME_NOT_RECOMMENDED, memory, problem)

    problems = []
    if memory.headroom_gb is not None and memory.headroom_gb < settings.recommended_headroom_gb:
        problems.append(
            f"only {memory.headroom_gb:.1f} GB of memory would be left free; "
            f"about {settings.recommended_headroom_gb:.1f} GB is advised"
        )
    if memory.mode == "cpu" and cap.threads is not None and cap.threads < model.cpu_min_threads:
        problems.append(
            f"on the CPU alone it wants {model.cpu_min_threads}+ threads; "
            f"this PC has {cap.threads}, so it would be slow"
        )
    if model.max_context_tokens and ctx > model.max_context_tokens:
        problems.append(
            f"the requested context ({ctx} tokens) is larger than the model's "
            f"maximum ({model.max_context_tokens}); Ollama will clamp it"
        )

    if problems:
        return Assessment(model, OUTCOME_CAN_RUN, memory, "; ".join(problems))
    return Assessment(model, OUTCOME_RECOMMENDED, memory, "")


def _assess(model: ModelSpec, cap: Capacity, settings: ModelSettings,
            context_tokens: int) -> Assessment:
    """Backwards-compatible wrapper used by older callers/tests."""
    return assess_model(model, cap=cap, settings=settings, context_tokens=context_tokens)


def _gb_text(value: Optional[float]) -> str:
    return "unknown" if value is None else f"{value:.1f} GB"


def _describe_capacity(cap: Capacity) -> list:
    if cap.accelerator == "discrete":
        gpu_line = (f"GPU acceleration: NVIDIA GPU with {_gb_text(cap.vram_gb)} VRAM"
                    f"{'' if cap.vram_free_gb is None else f' ({cap.vram_free_gb:.1f} GB free)'}.")
    elif cap.accelerator == "unified":
        gpu_line = "GPU acceleration: Apple Silicon (shares system memory)."
    else:
        gpu_line = ("GPU acceleration: none usable (only NVIDIA GPUs and Apple Silicon "
                    "are used for now).")
    memory_line = (f"Available RAM: {_gb_text(cap.free_ram_gb)} of "
                   f"{_gb_text(cap.total_ram_gb)} total.")
    if cap.memory_note:
        memory_line += f" {cap.memory_note}"
    return [
        memory_line,
        f"CPU threads: {'unknown' if cap.threads is None else cap.threads}.",
        gpu_line,
        f"Free disk space for the download: {_gb_text(cap.free_disk_gb)}.",
    ]


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------

def select_model(
    profile: dict,
    models: list,
    preference: str = "auto",
    settings: Any = None,
    context_tokens: Optional[int] = None,
) -> Selection:
    """Pick a model for this PC. `models` must be ordered smallest first.

    `settings` accepts a ModelSettings, a plain float (legacy disk headroom),
    or None. `context_tokens` defaults to the setting in models.json.
    """
    if preference not in PREFERENCES:
        raise ValueError(f"preference must be one of {PREFERENCES}, not {preference!r}")

    if not isinstance(settings, ModelSettings):
        if isinstance(settings, (int, float)):
            settings = ModelSettings(disk_headroom_gb=float(settings))
        else:
            settings = ModelSettings.from_dict(settings)
    ctx = int(context_tokens or settings.default_context_tokens)

    cap = read_capacity(profile)
    reasons = _describe_capacity(cap)
    reasons.append(f"Memory estimate: context {ctx} tokens, one sequence; "
                   "figures are estimates, not measurements.")
    warnings: list = []
    if cap.free_disk_gb is None:
        warnings.append("Free disk space could not be read; the download may fail if space is short.")
    if cap.internet is False:
        warnings.append(
            "The model download sites could not be reached (no internet, or a proxy "
            "blocks direct connections); the download may fail."
        )

    assessments = [_assess(model, cap, settings, ctx) for model in models]
    possible = [a for a in assessments if a.possible]
    recommended = [a for a in possible if a.outcome == OUTCOME_RECOMMENDED]

    if not possible:
        smallest = assessments[0]
        reasons.append(f"No model can run on this PC. Even the smallest, {smallest.model.name}, "
                       f"{smallest.problem}.")
        return Selection(None, preference, reasons, warnings, assessments, ctx, settings)

    if preference == "light":
        chosen, why = possible[0], "the smallest model, as requested (light)."
    elif preference == "heavy":
        chosen, why = possible[-1], "the largest model this PC can hold, as requested (heavy)."
    elif recommended:
        chosen, why = recommended[-1], "the largest model that should run comfortably here."
    else:
        chosen, why = possible[0], "no model should run comfortably here, so the smallest one."
    reasons.append(f"Chose {chosen.model.name}: {why}")
    reasons.append(f"{chosen.model.name}: {chosen.memory.describe()}.")

    if chosen.outcome != OUTCOME_RECOMMENDED:
        warnings.append(f"{chosen.model.name}: {chosen.problem}.")
    if chosen.memory.clamped:
        warnings.append(
            f"Requested context {ctx} tokens is larger than {chosen.model.name}'s "
            f"maximum of {chosen.model.max_context_tokens}; Ollama will clamp it. "
            f"The estimate uses {chosen.memory.context_tokens} tokens."
        )

    # Explain why the next size up was not chosen (not needed for 'light').
    index = assessments.index(chosen)
    if preference != "light" and index + 1 < len(assessments):
        bigger = assessments[index + 1]
        if bigger.outcome == OUTCOME_NOT_RECOMMENDED:
            reasons.append(f"Next size up, {bigger.model.name}, cannot run: {bigger.problem}.")
        else:
            reasons.append(f"Next size up, {bigger.model.name}, is only a fallback: "
                           f"{bigger.problem}.")

    return Selection(chosen.model, preference, reasons, warnings, assessments, ctx, settings)


def format_selection(selection: Selection, show_table: bool = False) -> str:
    """Human-readable text for the terminal."""
    model = selection.model
    if model is None:
        lines = ["Selected model: none"]
    else:
        lines = [
            f"Selected model: {model.name} [{model.id}] "
            f"(Ollama tag {model.ollama_tag}, download about {model.download_gb:.1f} GB)"
        ]
    lines.append(f"Preference: {selection.preference}")
    lines.append(f"Context for the estimate: {selection.context_tokens} tokens")
    lines.append("Why:")
    lines.extend(f"  - {reason}" for reason in selection.reasons)
    if show_table and selection.assessments:
        lines.append("All tiers (estimated):")
        for item in selection.assessments:
            label = {
                OUTCOME_RECOMMENDED: "recommended",
                OUTCOME_CAN_RUN: "can run",
                OUTCOME_NOT_RECOMMENDED: "not recommended",
            }.get(item.outcome, item.outcome)
            lines.append(f"  - {item.model.name}: {label}. {item.memory.describe()}")
            if item.problem and item.outcome != OUTCOME_RECOMMENDED:
                lines.append(f"      {item.problem}")
    if selection.warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in selection.warnings)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Choose a model for this PC.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--light", action="store_true", help="use the lightest model")
    group.add_argument("--heavy", action="store_true", help="use the largest model that fits")
    parser.add_argument("--ctx", type=int, metavar="TOKENS",
                        help="context window to estimate with (default from models.json)")
    parser.add_argument("--profile", metavar="FILE",
                        help="read a saved profile (JSON) instead of probing this PC")
    parser.add_argument("--no-network", action="store_true",
                        help="skip the internet check when probing")
    parser.add_argument("--table", "--explain", dest="table", action="store_true",
                        help="show every tier's estimate and all selection reasons")
    args = parser.parse_args()

    preference = "light" if args.light else "heavy" if args.heavy else "auto"

    if args.profile:
        profile = _read_json(args.profile)
    else:
        from .profiler import collect_profile  # imported here so tests need no OS probing
        profile = collect_profile(check_network=not args.no_network)

    models, settings = load_models()
    print(format_selection(select_model(profile, models, preference, settings, args.ctx),
                           show_table=args.table))


if __name__ == "__main__":
    main()
