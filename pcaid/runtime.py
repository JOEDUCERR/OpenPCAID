"""
runtime.py - model lifecycle: download, unload, remove, and crash cleanup.

PROJECT.md, step 7:
  * Download the chosen model if it is not on this PC.
  * Remove it from disk when the session ends, unless --keep is given.
  * If the program crashes or is killed, leave a small marker; the next run
    notices the stale marker and removes the model that session downloaded.
  * Never delete a model that was already on the PC before this run.
  * Unload the model from memory on exit (unless --keep-loaded).

The marker is a JSON file in ~/.pcaid/state (or --state-dir). It contains only
the model tag, a PID and a timestamp, never personal data.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .ollama_client import OllamaError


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


@dataclass
class Lifecycle:
    client: object
    keep_model: bool = False          # --keep: leave the downloaded files on disk
    keep_loaded: bool = False         # --keep-loaded: leave the model in memory
    state_dir: Optional[str] = None
    log: object = None
    out: Callable[[str], None] = print
    progress: Optional[Callable[[dict], None]] = None

    def __post_init__(self):
        self._dir = Path(self.state_dir).expanduser() if self.state_dir else _default_state_dir()
        self._marker = self._dir / "active.json"

    # -- marker handling ----------------------------------------------------

    def _record(self, kind: str, **fields) -> None:
        if self.log is not None:
            try:
                self.log.event(kind, **fields)
            except Exception:
                pass

    def _write_marker(self, tag: str, downloaded: bool) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "tag": tag,
                "downloaded": bool(downloaded),
                "pid": os.getpid(),
                "started": time.time(),
            }
            temporary = self._marker.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            temporary.replace(self._marker)
        except OSError:
            pass  # cleanup is best effort; it must not stop the session

    def _clear_marker(self) -> None:
        try:
            self._marker.unlink()
        except OSError:
            pass

    def sweep_orphans(self) -> list:
        """Remove a model left behind by a crashed session. Returns messages."""
        messages = []
        try:
            raw = self._marker.read_text(encoding="utf-8")
        except OSError:
            return messages
        try:
            data = json.loads(raw)
        except ValueError:
            self._clear_marker()
            return messages

        tag = data.get("tag")
        downloaded = bool(data.get("downloaded"))
        pid = int(data.get("pid") or 0)
        # A live process may still be using the model. Leave its marker alone,
        # however old it is: deleting a model out from under a running session
        # is worse than cleaning up on the next run. If the PID was reused by
        # an unrelated process, cleanup is simply delayed.
        if tag and _pid_alive(pid):
            return messages

        if tag and downloaded:
            try:
                if self.client.has_model(tag):
                    self.client.delete(tag)
                    messages.append(f"Removed {tag}, left behind by an interrupted session.")
                    self._record("orphan_removed", tag=tag)
            except OllamaError as exc:
                messages.append(f"Could not remove {tag} from an interrupted session: {exc}")
        self._clear_marker()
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
        """Make sure the model exists. Returns True if this run downloaded it."""
        if self.client.has_model(tag):
            self._write_marker(tag, downloaded=False)
            self._record("model_present", tag=tag)
            return False
        if not allow_download:
            raise OllamaError(
                f"The model {tag} is not downloaded and downloads are disabled."
            )

        size = f" (about {expected_gb:.1f} GB)" if expected_gb else ""
        self.out(f"Downloading {tag}{size}. This happens once and can take a while...")
        self._record("model_download_start", tag=tag)
        try:
            self.client.pull(tag, on_progress=self._show_progress)
        except OllamaError as exc:
            self._clear_marker()
            self._record("model_download_failed", tag=tag, error=str(exc))
            raise OllamaError(
                f"Could not download {tag}: {exc}\n"
                "If the PC is offline, try a smaller model (--light) or connect to the "
                "internet first."
            ) from exc
        if not self.client.has_model(tag):
            self._clear_marker()
            raise OllamaError(f"The download of {tag} finished, but Ollama does not list it.")
        self._write_marker(tag, downloaded=True)
        self._record("model_download_done", tag=tag)
        self.out(f"{tag} is downloaded.")
        return True

    # -- finish -------------------------------------------------------------

    def finish(self, tag: str, downloaded: bool) -> None:
        """Unload (and optionally delete) the model. Never raises."""
        if not self.keep_loaded:
            try:
                self.client.unload(tag)
                self.out("Model unloaded from memory.")
                self._record("model_unloaded", tag=tag)
            except OllamaError:
                pass  # the model will unload itself after its keep-alive time

        delete_failed = False
        if downloaded and not self.keep_model:
            try:
                self.client.delete(tag)
                self.out(f"Model {tag} removed from disk (it can be downloaded again next time).")
                self._record("model_deleted", tag=tag)
            except OllamaError as exc:
                delete_failed = True
                self.out(f"Could not remove the model from disk: {exc}")
                self._record("model_delete_failed", tag=tag, error=str(exc))
        elif downloaded and self.keep_model:
            self.out(f"Model {tag} kept on disk (--keep).")
            self._record("model_kept", tag=tag)
        if not delete_failed:
            # If deletion failed, keep the marker so the next run tries again.
            self._clear_marker()
