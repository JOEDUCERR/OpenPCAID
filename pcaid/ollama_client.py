"""
ollama_client.py - minimal client for the Ollama server on this PC.

Standard library only (see PROJECT.md). It implements just the calls this
project needs: version, list/show/delete models, streaming pull, streaming
chat (with tool calls), unload, and "which context size is loaded".

Privacy rules enforced here:
  * The client refuses any server address that is not on this PC.
  * It ignores the system proxy settings, so even on a PC configured to send
    web traffic through a proxy, requests to Ollama never leave the machine.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional, Union
from urllib.parse import urlparse

DEFAULT_URL = "http://127.0.0.1:11434"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

# Version gates, from the Ollama release notes:
#   0.6.4  /api/show and `ollama show` report capabilities, including "tools"
#   0.10.0 /api/ps reports the loaded context_length
MIN_CAPABILITIES_VERSION = (0, 6, 4)
MIN_CONTEXT_LENGTH_VERSION = (0, 10, 0)
MIN_RECOMMENDED_VERSION = MIN_CAPABILITIES_VERSION


class OllamaError(Exception):
    """A problem talking to Ollama. The message is written to be shown to the user."""


def is_out_of_memory(message: str) -> bool:
    """True when an Ollama/runtime error is a memory shortage, not a GPU fault."""
    lowered = (message or "").lower()
    if not lowered:
        return False
    markers = (
        "out of memory",
        "not enough memory",
        "insufficient memory",
        "cannot allocate memory",
        "memory allocation failed",
        "failed to allocate cuda",
        "failed to allocate gpu",
    )
    return any(marker in lowered for marker in markers)


def out_of_memory_hint(message: str) -> str:
    """Actionable advice for an out-of-memory error from Ollama or llama.cpp."""
    if not is_out_of_memory(message):
        return ""
    return (
        "The model ran out of memory while loading or answering.\n"
        "  - If this happened during an answer, the unfinished question was "
        "discarded; earlier answers are kept.\n"
        "  - Try a smaller model (CLI: --light or --model qwen3.5:4b; desktop: "
        "choose the lightest model in Settings).\n"
        "  - Close other programs using the GPU or free memory, then try again.\n"
        "  - On NVIDIA, check nvidia-smi for other processes; if Ollama is pinned "
        "to a busy card, point it at a card with enough free VRAM and restart it."
    )


def parse_version(text: Any) -> Optional[tuple]:
    """Parse '0.40.19' into (0, 40, 19). Return None if it is not a version."""
    match = re.match(r"^\s*(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def version_at_least(version: Any, minimum: tuple) -> bool:
    parsed = parse_version(version)
    return parsed is not None and parsed >= minimum


@dataclass(frozen=True)
class Compatibility:
    """What a particular Ollama version can be trusted to report."""
    version: str
    parsed: Optional[tuple]
    supports_capabilities: bool
    supports_context_length: bool
    warnings: list = field(default_factory=list)

    @property
    def can_use_tools(self) -> bool:
        return self.supports_capabilities


@dataclass(frozen=True)
class ChatChunk:
    """A piece of the reply, delivered as it is generated."""
    kind: str   # "content" (the answer) or "thinking" (reasoning, only when thinking is on)
    text: str


@dataclass(frozen=True)
class ToolCall:
    """One tool the model asked to run. Arguments are already parsed."""
    name: str
    arguments: dict


@dataclass(frozen=True)
class ChatStats:
    """The last event of a reply: Ollama's own timing numbers."""
    prompt_tokens: int
    output_tokens: int
    load_seconds: float
    generation_seconds: float

    @property
    def tokens_per_second(self) -> Optional[float]:
        if self.generation_seconds <= 0:
            return None
        return self.output_tokens / self.generation_seconds


def _error_text(exc: urllib.error.HTTPError) -> str:
    """Ollama explains errors as {"error": "..."}; fall back to the HTTP code."""
    try:
        message = json.loads(exc.read().decode("utf-8", errors="replace")).get("error")
    except (ValueError, AttributeError, OSError):
        message = None
    finally:
        try:
            exc.close()
        except OSError:
            pass
    return str(message) if message else f"Ollama returned HTTP {exc.code}."


def _stats_from(event: dict) -> ChatStats:
    nanoseconds = 1e9  # Ollama reports durations in nanoseconds
    return ChatStats(
        prompt_tokens=int(event.get("prompt_eval_count") or 0),
        output_tokens=int(event.get("eval_count") or 0),
        load_seconds=(event.get("load_duration") or 0) / nanoseconds,
        generation_seconds=(event.get("eval_duration") or 0) / nanoseconds,
    )


def _capability_list(info: dict) -> list:
    """Return a clean list of capability strings from an /api/show reply."""
    capabilities = (info or {}).get("capabilities")
    if not isinstance(capabilities, list):
        return []
    return [str(item) for item in capabilities if isinstance(item, str)]


def _tool_calls_from(message: dict) -> list:
    """Turn Ollama's tool_calls into ToolCall objects.

    Ollama normally sends `arguments` as an object. Some versions and some
    models send a JSON string instead; accept both rather than crash.
    """
    calls = []
    raw_calls = message.get("tool_calls")
    if isinstance(raw_calls, dict):
        raw_calls = [raw_calls]
    if not isinstance(raw_calls, list):
        return calls
    for raw in raw_calls:
        if not isinstance(raw, dict):
            continue
        function = raw.get("function") or {}
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not name:
            continue
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append(ToolCall(str(name), arguments))
    return calls


class OllamaClient:
    def __init__(self, base_url: str = DEFAULT_URL, allow_remote: bool = False,
                 timeout: float = 300.0):
        parsed = urlparse(base_url)
        host = parsed.hostname
        if host not in LOCAL_HOSTS and not allow_remote:
            raise OllamaError(
                f"{base_url!r} is not a local Ollama address. This tool only talks to "
                f"Ollama on this PC (use a full address such as {DEFAULT_URL})."
            )
        self.base_url = base_url.rstrip("/")
        # Generous: the first reply has to wait for the model to load, which
        # can take a while on a slow PC.
        self.timeout = timeout
        # An empty ProxyHandler means "no proxy, whatever the system says".
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._version: Optional[str] = None
        self._show_cache: dict = {}

    # -- plumbing -----------------------------------------------------------

    def _open(self, method: str, path: str, payload: Optional[dict] = None,
              timeout: Optional[float] = None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            return self._opener.open(request, timeout=timeout or self.timeout)
        except urllib.error.HTTPError as exc:  # must come before URLError: it is a subclass
            raise OllamaError(_error_text(exc)) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise OllamaError(
                f"Cannot reach Ollama at {self.base_url} ({exc}). "
                "Is Ollama running? Start the Ollama app, or run 'ollama serve'."
            ) from exc

    @staticmethod
    def _read_json(response) -> dict:
        try:
            data = json.load(response)
        except (ValueError, OSError) as exc:
            raise OllamaError("Ollama sent a reply this program cannot read.") from exc
        if not isinstance(data, dict):
            raise OllamaError("Ollama sent a reply this program cannot read.")
        return data

    def _get_json(self, path: str) -> dict:
        with self._open("GET", path, timeout=10.0) as response:
            return self._read_json(response)

    # -- simple calls -------------------------------------------------------

    def version(self) -> str:
        if self._version is None:
            self._version = str(self._get_json("/api/version").get("version", "unknown"))
        return self._version

    def check_compatibility(self) -> Compatibility:
        """Check the running Ollama version against the API features we use.

        Older servers still work for plain chat, but their tool capability
        reports and loaded-context reporting are missing or unreliable. The
        caller can then fall back to advice-only mode instead of guessing.
        """
        warnings: list = []
        try:
            raw = self.version()
        except OllamaError as exc:
            return Compatibility("unknown", None, False, False,
                                 [f"Could not read the Ollama version ({exc})."])
        parsed = parse_version(raw)
        if parsed is None:
            warnings.append(
                f"Ollama reported an unrecognised version {raw!r}; capability "
                "checks were skipped."
            )
            return Compatibility(raw, None, False, False, warnings)

        supports_caps = parsed >= MIN_CAPABILITIES_VERSION
        supports_context = parsed >= MIN_CONTEXT_LENGTH_VERSION
        if not supports_caps:
            warnings.append(
                f"Ollama {raw} is older than 0.6.4, so it cannot report whether a "
                "model supports tools. Tool use is disabled; plain advice still works. "
                "Upgrade Ollama from https://ollama.com/download."
            )
        elif not supports_context:
            warnings.append(
                f"Ollama {raw} is older than 0.10.0, so the loaded context size "
                "cannot be verified. Everything else works."
            )
        return Compatibility(raw, parsed, supports_caps, supports_context, warnings)

    def list_models(self) -> list:
        """Names of the models downloaded on this PC."""
        models = self._get_json("/api/tags").get("models") or []
        if not isinstance(models, list):
            return []
        return [str(entry.get("name")) for entry in models
                if isinstance(entry, dict) and entry.get("name")]

    def model_details(self, tag: str) -> Optional[dict]:
        """The /api/tags entry for a tag, or None if it is not downloaded."""
        models = self._get_json("/api/tags").get("models") or []
        if not isinstance(models, list):
            return None
        wanted = {tag} if ":" in tag else {tag, tag + ":latest"}
        for entry in models:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or entry.get("model")
            if name in wanted:
                return entry
        return None

    def has_model(self, tag: str) -> bool:
        # 'qwen3' and 'qwen3:latest' are the same model.
        wanted = {tag} if ":" in tag else {tag, tag + ":latest"}
        return any(name in wanted for name in self.list_models())

    def show(self, model: str) -> dict:
        # The same model is shown several times per session (tool support,
        # thinking support, context). Cache the answer for this client only.
        if model not in self._show_cache:
            with self._open("POST", "/api/show", {"model": model}, timeout=30.0) as response:
                self._show_cache[model] = self._read_json(response)
        return self._show_cache[model]

    def supports_thinking_toggle(self, model: str) -> bool:
        """True if the model has a thinking mode that can be switched off.

        Only then is it safe (and useful) to send an explicit think=False.
        """
        info = self.show(model)
        if "thinking" not in _capability_list(info):
            return False
        thinking = info.get("thinking")
        values = thinking.get("values") if isinstance(thinking, dict) else None
        return values is None or (isinstance(values, list) and False in values)

    def supports_tools(self, model: str) -> bool:
        """True if Ollama reports the model as able to call tools."""
        try:
            info = self.show(model)
        except OllamaError:
            return False
        return "tools" in _capability_list(info)

    def running_context(self, model: str) -> Optional[int]:
        """Context size (tokens) the loaded model is actually running with."""
        models = self._get_json("/api/ps").get("models") or []
        if not isinstance(models, list):
            return None
        for entry in models:
            if not isinstance(entry, dict):
                continue
            if model in (entry.get("name"), entry.get("model")):
                value = entry.get("context_length")
                try:
                    return int(value) if value is not None else None
                except (TypeError, ValueError):
                    return None
        return None

    def preload(self, model: str, num_ctx: int, keep_alive: str = "30m") -> None:
        """Load the model into memory now, so the first real question is not slow.

        Ollama's documented way to do this is a chat request with no messages.
        On a slow disk this call can take a minute or more.
        """
        payload = {
            "model": model,
            "messages": [],
            "stream": False,
            "options": {"num_ctx": num_ctx},
            "keep_alive": keep_alive,
        }
        with self._open("POST", "/api/chat", payload) as response:
            self._read_json(response)

    def unload(self, model: str) -> None:
        """Free the model's memory now. (The downloaded files stay on disk.)"""
        payload = {"model": model, "keep_alive": 0}
        with self._open("POST", "/api/generate", payload, timeout=30.0) as response:
            response.read()

    def pull(self, model: str, on_progress=None) -> None:
        """Download a model, streaming Ollama's progress events.

        `on_progress` is called with each event dict. Raises OllamaError on a
        download error or if the connection drops.
        """
        payload = {"model": model, "stream": True}
        response = self._open("POST", "/api/pull", payload, timeout=3600.0)
        try:
            for raw_line in response:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError as exc:
                    raise OllamaError("Ollama sent a download reply this program cannot read.") from exc
                if not isinstance(event, dict):
                    continue
                if event.get("error"):
                    raise OllamaError(str(event["error"]))
                if on_progress:
                    on_progress(event)
                if event.get("status") == "success":
                    return
        except OSError as exc:
            raise OllamaError(f"Lost the connection while downloading the model ({exc}).") from exc
        finally:
            response.close()

    # -- chat ---------------------------------------------------------------

    def chat_stream(
        self,
        model: str,
        messages: list,
        num_ctx: int,
        think: Optional[bool] = None,
        keep_alive: str = "30m",
        tools: Optional[list] = None,
    ) -> Iterator[Union[ChatChunk, ToolCall, ChatStats]]:
        """Send the conversation and yield the reply piece by piece.

        Yields ChatChunk items and ToolCall items, then one final ChatStats.
        Always close the generator (stream.close()) if you stop reading early:
        that closes the connection, which tells Ollama to stop generating.

        num_ctx is always sent explicitly, because Ollama's default context
        window is small and silently cuts off long conversations.
        """
        payload: dict = {
            "model": model,
            "messages": messages,
            "stream": True,
            "options": {"num_ctx": num_ctx},
            "keep_alive": keep_alive,
        }
        if think is not None:
            payload["think"] = think
        if tools:
            payload["tools"] = tools

        response = self._open("POST", "/api/chat", payload)
        try:
            for raw_line in response:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError as exc:
                    raise OllamaError("Ollama sent a reply this program cannot read.") from exc
                if not isinstance(event, dict):
                    continue
                if "error" in event:
                    raise OllamaError(str(event["error"]))

                message = event.get("message") or {}
                if message.get("thinking"):
                    yield ChatChunk("thinking", message["thinking"])
                if message.get("content"):
                    yield ChatChunk("content", message["content"])
                for call in _tool_calls_from(message):
                    yield call
                if event.get("done"):
                    yield _stats_from(event)
                    return
            raise OllamaError("Ollama stopped before the answer was finished.")
        except OSError as exc:  # connection dropped or timed out mid-answer
            raise OllamaError(
                f"Lost the connection to Ollama while it was answering ({exc})."
            ) from exc
        finally:
            response.close()
