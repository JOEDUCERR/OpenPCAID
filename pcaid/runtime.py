"""
runtime.py - model lifecycle: persistent cache, shared use and session state.

Policy (Phase 1):
  * Models are cached on disk. pcaid downloads a missing model once and then
    leaves it there. It never deletes an Ollama model, because Ollama's model
    store is shared with the user, the Ollama app and any other client.
  * The model is left loaded in memory by default. Unloading is opt-in
    (--unload) and is skipped when another pcaid session is still using the
    same model, because Ollama serves one copy of a model to every client.
  * Session state is kept in a small JSON registry under ~/.pcaid/state (or
    --state-dir). Updates are protected by an OS advisory lock (flock on
    POSIX, msvcrt.locking on Windows), so two pcaid processes cannot corrupt
    it. A stale record from a crashed process is removed; no model is touched.
  * Nothing personal is written: only a random session id, the model tag, the
    PID and a timestamp.

The old --keep flag is accepted for compatibility and is now the default.
The old --keep-loaded flag is also accepted; keeping the model loaded is now
the default, and --unload is the explicit opposite.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .ollama_client import OllamaError

REGISTRY_NAME = "sessions.json"
LEGACY_MARKER_NAME = "active.json"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) is NOT a liveness check on Windows: Python calls
        # TerminateProcess for any signal other than Ctrl+C/Ctrl+Break. Ask the
        # Windows API instead.
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_ACCESS_DENIED = 5
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # Access denied means the process exists but belongs to someone else.
            return kernel32.GetLastError() == ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _default_state_dir() -> Path:
    return Path.home() / ".pcaid" / "state"


@contextmanager
def _advisory_lock(path: Path):
    """Hold an OS advisory lock for the duration of the block.

    This is a lock, not a claim that the data is private: its purpose is to
    make read-modify-write of the registry atomic across processes. If the
    platform refuses the lock, the operation still proceeds under a best-effort
    local lock; losing a stale-session cleanup is not worth stopping a chat.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            locked = True
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


@dataclass
class Lifecycle:
    client: object
    unload: bool = False              # --unload: explicitly free memory
    keep_model: bool = True           # deprecated: models are always kept
    keep_loaded: Optional[bool] = None  # deprecated: loaded is the default
    state_dir: Optional[str] = None
    log: object = None
    out: Callable[[str], None] = print
    progress: Optional[Callable[[dict], None]] = None

    def __post_init__(self):
        self._dir = Path(self.state_dir).expanduser() if self.state_dir else _default_state_dir()
        self._registry = self._dir / REGISTRY_NAME
        self._legacy_marker = self._dir / LEGACY_MARKER_NAME
        self.session_id: Optional[str] = None
        self._tag: Optional[str] = None

    # -- logging ------------------------------------------------------------

    def _record(self, kind: str, **fields) -> None:
        if self.log is not None:
            try:
                self.log.event(kind, **fields)
            except Exception:
                pass

    # -- registry -----------------------------------------------------------

    def _read_registry(self) -> dict:
        try:
            raw = self._registry.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return {"sessions": {}}
        if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
            return {"sessions": {}}
        return data

    def _write_registry(self, data: dict) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            temporary = self._registry.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            os.replace(temporary, self._registry)
        except OSError:
            pass  # cleanup/state is best effort; it must not stop the session

    def _update_registry(self, mutate: Callable[[dict], None]) -> dict:
        data = {"sessions": {}}
        try:
            with _advisory_lock(self._dir / "registry.lock"):
                data = self._read_registry()
                mutate(data)
                self._write_registry(data)
        except OSError:
            # State directory unavailable: the session still works, it just
            # cannot tell other pcaid processes that it is using a model.
            pass
        return data

    def _register(self, tag: str) -> None:
        if self.session_id is not None:
            return
        self.session_id = f"{os.getpid()}-{int(time.time())}-{uuid.uuid4().hex[:12]}"
        self._tag = tag
        entry = {
            "tag": tag,
            "pid": os.getpid(),
            "started": time.time(),
        }

        def mutate(data: dict) -> None:
            data["sessions"][self.session_id] = entry
            # Opportunistically drop records whose process is gone. This is
            # state cleanup only: it never deletes a model or unloads one.
            stale = [key for key, value in data["sessions"].items()
                     if key != self.session_id and not _pid_alive(int(value.get("pid") or 0))]
            for key in stale:
                data["sessions"].pop(key, None)

        self._update_registry(mutate)
        self._record("session_registered", tag=tag)

    def _unregister(self) -> None:
        if self.session_id is None:
            return
        session_id = self.session_id

        def mutate(data: dict) -> None:
            data["sessions"].pop(session_id, None)

        self._update_registry(mutate)
        self.session_id = None

    def _live_sessions(self, tag: str) -> list:
        data = {"sessions": {}}
        try:
            with _advisory_lock(self._dir / "registry.lock"):
                data = self._read_registry()
        except OSError:
            return []
        return [
            value for key, value in data.get("sessions", {}).items()
            if key != self.session_id
            and value.get("tag") == tag
            and _pid_alive(int(value.get("pid") or 0))
        ]

    def in_use(self, tag: str) -> bool:
        """True if another live pcaid session is using this model."""
        return bool(self._live_sessions(tag))

    # -- legacy marker ------------------------------------------------------

    def _clear_legacy_marker(self) -> bool:
        try:
            self._legacy_marker.unlink()
            return True
        except OSError:
            return False

    def sweep_orphans(self) -> list:
        """Clean stale session records. Never deletes or unloads a model."""
        messages = []
        stale_count = 0

        def mutate(data: dict) -> None:
            nonlocal stale_count
            for key, value in list(data["sessions"].items()):
                if not _pid_alive(int(value.get("pid") or 0)):
                    data["sessions"].pop(key, None)
                    stale_count += 1

        if self._registry.exists():
            self._update_registry(mutate)

        if self._clear_legacy_marker():
            messages.append(
                "Removed the old crash-cleanup marker. Cached models are kept; "
                "nothing was deleted."
            )
            self._record("legacy_marker_cleared")
        if stale_count:
            messages.append(
                f"Cleared {stale_count} stale session record(s) from an interrupted run. "
                "Cached models were left alone."
            )
            self._record("stale_sessions_cleared", count=stale_count)
        return messages

    # -- download -----------------------------------------------------------

    def _show_progress(self, event: dict) -> None:
        if self.progress is not None:
            try:
                self.progress(event)
                return
            except Exception:
                pass
        status = event.get("status") or ""
        total = event.get("total")
        completed = event.get("completed")
        if total and completed:
            percent = int(100 * completed / total)
            self.out(f"  {status}: {completed / 1e9:.1f} / {total / 1e9:.1f} GB ({percent}%)")
        elif status:
            self.out("  " + status)

    def prepare(self, tag: str, expected_gb: Optional[float] = None,
                allow_download: bool = True) -> bool:
        """Make sure the model exists. Returns True if this run downloaded it.

        The model is cached persistently. `prepare` never removes it.
        """
        if self.client.has_model(tag):
            self._register(tag)
            self._record("model_present", tag=tag)
            return False
        if not allow_download:
            raise OllamaError(
                f"The model {tag} is not downloaded and downloads are disabled."
            )

        size = f" (about {expected_gb:.1f} GB)" if expected_gb else ""
        self.out(f"Downloading {tag}{size}. This happens once and it is kept for next time...")
        self._record("model_download_start", tag=tag)
        try:
            self.client.pull(tag, on_progress=self._show_progress)
        except OllamaError as exc:
            self._record("model_download_failed", tag=tag, error=str(exc))
            raise OllamaError(
                f"Could not download {tag}: {exc}\n"
                "If the PC is offline, try a smaller model (--light) or connect to the "
                "internet first."
            ) from exc
        if not self.client.has_model(tag):
            raise OllamaError(f"The download of {tag} finished, but Ollama does not list it.")
        self._register(tag)
        self._record("model_download_done", tag=tag, persistent=True)
        self.out(f"{tag} is downloaded and will be kept for next time.")
        return True

    # -- finish -------------------------------------------------------------

    def finish(self, tag: str, downloaded: bool = False) -> None:
        """Unregister this session and optionally unload. Never raises.

        `downloaded` is accepted for compatibility and ignored: cached models
        are never deleted.
        """
        try:
            if self.unload:
                if self.in_use(tag):
                    self.out(
                        f"Model {tag} is still in use by another pcaid session; "
                        "it was left loaded."
                    )
                    self._record("model_unload_skipped", tag=tag, reason="in use")
                else:
                    try:
                        self.client.unload(tag)
                        self.out("Model unloaded from memory (--unload).")
                        self._record("model_unloaded", tag=tag, reason="--unload")
                    except OllamaError:
                        pass  # it will unload itself after its keep-alive time
            else:
                self._record("model_left_loaded", tag=tag,
                             reason="persistent cache; use --unload to free memory")
        finally:
            self._unregister()
