"""
model_distribution.py - install IT-approved models through supported Ollama paths.

This module never invents an Ollama storage format and never edits Ollama's
private blob directory.  Two controlled approaches are supported:

  * ``ollama_registry``: pull an exact approved tag through Ollama's documented
    pull API and verify the immutable digest reported by Ollama.
  * ``gguf``: download or read an IT-approved GGUF artifact, verify its SHA-256,
    write a Modelfile with an absolute ``FROM`` path, and run Ollama's
    documented ``ollama create`` import command.

Employees cannot install arbitrary tags while a managed model policy is active.
Existing cached models are never automatically deleted; an update uses a
backup tag and leaves the old model in place when verification fails.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform as platform_module
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .model_catalog import (Catalog, CatalogError, PolicyState, load_catalog,
                            load_policy, verify_catalog)
from .ollama_client import OllamaClient, OllamaError
from .profiler import collect_profile
from .selector import ModelSettings, ModelSpec, assess_model, load_models

GIB = 1024 ** 3
DOWNLOAD_CHUNK = 1024 * 1024
MAX_ARTIFACT_BYTES = 60 * GIB


class DistributionError(Exception):
    """A managed model operation was refused or failed safely."""


@dataclass
class ModelEntry:
    id: str
    display_name: str
    tag: str
    format: str
    license: str
    status: str = "unknown"
    reason: str = ""
    installed: bool = False
    digest: str = ""
    installed_digest: str = ""
    size_bytes: int = 0
    min_ram_gb: float = 0.0
    min_vram_gb: float = 0.0
    context_limit: int = 0
    source_type: str = ""
    approved: bool = True
    update_available: bool = False

    def as_dict(self) -> dict:
        return {
            "id": self.id, "display_name": self.display_name, "tag": self.tag,
            "format": self.format, "license": self.license, "status": self.status,
            "reason": self.reason, "installed": self.installed,
            "digest": self.digest, "installed_digest": self.installed_digest,
            "size_bytes": self.size_bytes, "min_ram_gb": self.min_ram_gb,
            "min_vram_gb": self.min_vram_gb, "context_limit": self.context_limit,
            "source_type": self.source_type, "approved": self.approved,
            "update_available": self.update_available,
        }


def platform_id() -> str:
    system = platform_module.system().lower()
    machine = platform_module.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else \
           "amd64" if machine in ("x86_64", "amd64", "i686", "x86") else machine
    name = {"darwin": "darwin", "windows": "windows", "linux": "linux"}.get(system, system)
    return f"{name}-{arch}"


def _gb(bytes_value) -> float:
    try:
        return float(bytes_value) / GIB
    except (TypeError, ValueError):
        return 0.0


def _digest_matches(expected: str, actual: Optional[str]) -> bool:
    if not expected:
        return True
    if not actual:
        return False
    return str(expected).strip().lower() == str(actual).strip().lower()


def _source(model: dict) -> dict:
    source = model.get("source")
    if isinstance(source, str):
        if source.startswith("https://"):
            return {"type": "https", "url": source}
        return {"type": "file", "path": source}
    return dict(source or {})


def _safe_tag_fragment(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text))[:40].strip("-") or "model"


def _ollama_binary() -> str:
    found = shutil.which("ollama")
    if not found:
        raise DistributionError(
            "The Ollama command-line tool was not found. Install Ollama and start it.")
    return found


def _run_ollama(args: list, timeout: int = 600) -> tuple:
    try:
        result = subprocess.run([_ollama_binary()] + args, capture_output=True,
                                text=True, encoding="utf-8", errors="replace",
                                timeout=timeout, check=False, shell=False,
                                stdin=subprocess.DEVNULL, close_fds=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DistributionError("Ollama could not run: " + str(exc)[:200]) from exc
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "Ollama returned an error").strip()
        raise DistributionError("Ollama refused the operation: " + message[:300])
    return result.returncode, result.stdout, result.stderr


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(DOWNLOAD_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _copy_artifact(source: Path, target: Path, expected_sha256: str,
                   expected_size: Optional[int] = None,
                   progress: Optional[Callable[[int, int], None]] = None) -> str:
    if not source.is_file():
        raise DistributionError("The approved model artifact is missing.")
    size = source.stat().st_size
    if expected_size is not None and size != expected_size:
        raise DistributionError(
            f"The model artifact size {size} does not match the signed catalog "
            f"({expected_size}).")
    digest = hashlib.sha256()
    copied = 0
    with open(source, "rb") as reader, open(target, "wb") as writer:
        for block in iter(lambda: reader.read(DOWNLOAD_CHUNK), b""):
            writer.write(block)
            digest.update(block)
            copied += len(block)
            if progress:
                progress(copied, size)
    actual = digest.hexdigest()
    if actual.lower() != str(expected_sha256).lower():
        raise DistributionError("The model artifact failed its SHA-256 check.")
    return actual


def _download_artifact(url: str, target: Path, expected_sha256: str,
                       expected_size: Optional[int] = None,
                       progress: Optional[Callable[[int, int], None]] = None) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise DistributionError("Approved model downloads must use HTTPS.")
    request = Request(url, headers={"User-Agent": "pcaid-model-installer"})
    digest = hashlib.sha256()
    copied = 0
    try:
        with urlopen(request, timeout=120) as response:
            length = response.headers.get("Content-Length")
            total = int(length) if length and length.isdigit() else 0
            if total and total > MAX_ARTIFACT_BYTES:
                raise DistributionError("The model artifact is larger than the safety limit.")
            with open(target, "wb") as writer:
                for block in iter(lambda: response.read(DOWNLOAD_CHUNK), b""):
                    copied += len(block)
                    if copied > MAX_ARTIFACT_BYTES:
                        raise DistributionError("The model download exceeded the safety limit.")
                    writer.write(block)
                    digest.update(block)
                    if progress:
                        progress(copied, total or max(copied, 1))
    except DistributionError:
        raise
    except OSError as exc:
        raise DistributionError("The approved model download failed: " + str(exc)[:200]) from exc
    actual = digest.hexdigest()
    if actual.lower() != str(expected_sha256).lower():
        raise DistributionError("The downloaded model artifact failed its SHA-256 check.")
    if expected_size is not None and copied != expected_size:
        raise DistributionError(
            f"The downloaded artifact size {copied} does not match the signed catalog "
            f"({expected_size}).")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return actual


class ModelManager:
    """Verifies the policy/catalog and installs approved models."""

    def __init__(self, policy_path: Optional[str] = None,
                 catalog_path: Optional[str] = None,
                 client: Optional[OllamaClient] = None,
                 profile: Optional[dict] = None,
                 log=None,
                 status: Optional[Callable[[str], None]] = None,
                 download_progress: Optional[Callable[[dict], None]] = None):
        self.policy_path = policy_path
        self.catalog_path = catalog_path
        self.client = client
        self.profile = profile
        self.log = log
        self._status_callback = status or (lambda _text: None)
        self.download_progress = download_progress
        self.policy_state: Optional[PolicyState] = None
        self.catalog: Optional[Catalog] = None
        self.catalog_verified = False

    # -- loading ------------------------------------------------------------

    def _say(self, text: str) -> None:
        if self.log is not None:
            try:
                self.log.event("model_distribution", message=text)
            except Exception:
                pass
        try:
            self._status_callback(text)
        except Exception:
            pass

    def _client(self) -> OllamaClient:
        if self.client is None:
            self.client = OllamaClient()
        return self.client

    def load_catalog(self) -> Optional[Catalog]:
        state = load_policy(self.policy_path)
        self.policy_state = state
        if state.error:
            raise DistributionError(state.error)
        if not state.active or not state.policy:
            self.catalog = None
            self.catalog_verified = False
            return None
        policy = state.policy
        path = self.catalog_path or policy.get("catalog_path")
        url = policy.get("catalog_url")
        try:
            if path:
                catalog = load_catalog(str(Path(path).expanduser()))
            elif url:
                if not str(url).startswith("https://"):
                    raise DistributionError("catalog_url must use HTTPS")
                catalog = self._download_catalog(str(url))
            else:
                raise DistributionError("the model policy names no catalog_path or catalog_url")
            verify_catalog(catalog, policy)
        except (CatalogError, DistributionError) as exc:
            self.catalog = None
            self.catalog_verified = False
            raise DistributionError(str(exc)) from exc
        self.catalog = catalog
        self.catalog_verified = True
        return catalog

    def _download_catalog(self, url: str) -> Catalog:
        try:
            with urlopen(Request(url, headers={"User-Agent": "pcaid-catalog"}), timeout=60) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
        except OSError as exc:
            raise DistributionError("the model catalog download failed: " +
                                    str(exc)[:200]) from exc
        if len(raw) > 4 * 1024 * 1024:
            raise DistributionError("the model catalog is larger than the safety limit")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise DistributionError("the downloaded model catalog is not valid JSON") from exc
        from .model_catalog import parse_catalog
        return parse_catalog(data)

    # -- status -------------------------------------------------------------

    def _profile(self) -> dict:
        if self.profile is None:
            self.profile = collect_profile(check_network=False)
        return self.profile

    def _platform_ok(self, model: dict) -> tuple:
        platforms = model.get("platforms")
        if platforms and platform_id() not in platforms:
            return False, f"not built for {platform_id()}"
        return True, ""

    def _resource_problem(self, model: dict) -> str:
        profile = self._profile()
        memory = profile.get("memory") or {}
        gpus = profile.get("gpus") or []
        total_ram = memory.get("total_gb")
        try:
            min_ram = float(model.get("min_ram_gb") or 0)
        except (TypeError, ValueError):
            min_ram = 0.0
        try:
            min_vram = float(model.get("min_vram_gb") or 0)
        except (TypeError, ValueError):
            min_vram = 0.0
        if min_ram and total_ram is not None and float(total_ram) < min_ram:
            return f"needs at least {min_ram:.1f} GB RAM; this PC has {float(total_ram):.1f} GB"
        if min_vram:
            vram = max([float(gpu.get("vram_gb") or 0) for gpu in gpus
                        if isinstance(gpu, dict)] or [0.0])
            if vram < min_vram:
                return (f"needs at least {min_vram:.1f} GB of usable GPU memory; "
                        f"this PC reports {vram:.1f} GB")
        size = model.get("size_bytes") or 0
        try:
            needed = float(size) / GIB + 2.0
        except (TypeError, ValueError):
            needed = 0.0
        if needed:
            disk = profile.get("disk") or {}
            free_values = []
            for part in (disk.get("system_drive"), disk.get("temp_dir")):
                if isinstance(part, dict) and part.get("free_gb") is not None:
                    free_values.append(float(part["free_gb"]))
            if free_values and min(free_values) < needed:
                return (f"needs about {needed:.1f} GB free disk space; "
                        f"{min(free_values):.1f} GB is free")
        return ""

    def status(self) -> dict:
        """Return the managed or standalone model view. Never installs anything."""
        result = {
            "managed": False,
            "policy_path": "",
            "catalog_verified": False,
            "catalog_version": "",
            "error": "",
            "models": [],
            "installed_local": [],
            "selected": "",
            "standalone": True,
            "source": "Ollama on this PC",
        }
        state = load_policy(self.policy_path)
        self.policy_state = state
        result["policy_path"] = state.path or ""
        if state.error:
            result.update({"managed": True, "standalone": False, "error": state.error,
                           "source": "organization-managed (policy invalid)"})
            return result
        if not state.active:
            result["reason"] = state.reason
            self._standalone_models(result)
            return result

        result.update({"managed": True, "standalone": False,
                       "source": "Organization-managed"})
        try:
            catalog = self.load_catalog()
        except DistributionError as exc:
            result["error"] = str(exc)
            result["source"] = "organization-managed (catalog rejected)"
            return result
        if catalog is None:
            return result
        result["catalog_version"] = catalog.catalog_version
        result["catalog_verified"] = self.catalog_verified
        result["endpoint_installation_allowed"] = (
            state.policy.get("allow_endpoint_installation") is not False
            and state.policy.get("require_preinstallation") is not True)
        result["preinstallation_required"] = (
            state.policy.get("require_preinstallation") is True)
        client = self._client()
        try:
            installed = client.list_models()
        except OllamaError as exc:
            result["error"] = str(exc)
            installed = []
        result["installed_local"] = list(installed)
        entries = []
        approved_tags = set()
        for model in catalog.data.get("models") or []:
            tag = str(model.get("ollama_tag") or "")
            approved_tags.add(tag)
            entry = ModelEntry(
                id=str(model.get("id") or ""),
                display_name=str(model.get("display_name") or tag),
                tag=tag, format=str(model.get("format") or ""),
                license=str(model.get("license") or ""),
                digest=str(model.get("digest") or ""),
                size_bytes=int(model.get("size_bytes") or 0),
                min_ram_gb=float(model.get("min_ram_gb") or 0),
                min_vram_gb=float(model.get("min_vram_gb") or 0),
                context_limit=int(model.get("context_limit") or 0),
                source_type=str(_source(model).get("type") or ""),
                approved=True,
            )
            detail = None
            try:
                detail = client.model_details(tag)
            except OllamaError:
                detail = None
            if detail is not None:
                entry.installed = True
                entry.installed_digest = str(detail.get("digest") or "")
                if entry.format == "ollama_registry" and entry.digest:
                    if _digest_matches(entry.digest, entry.installed_digest):
                        entry.status = "installed"
                        entry.reason = "installed and matches the approved digest"
                    else:
                        entry.status = "update_available"
                        entry.update_available = True
                        entry.reason = ("the installed digest differs from the approved "
                                        "catalog digest")
                else:
                    entry.status = "installed"
                    entry.reason = "installed"
            else:
                platform_ok, platform_reason = self._platform_ok(model)
                resource = self._resource_problem(model)
                if not platform_ok:
                    entry.status = "incompatible"
                    entry.reason = platform_reason
                elif resource:
                    entry.status = "incompatible"
                    entry.reason = resource
                else:
                    entry.status = "available"
                    entry.reason = "approved and not installed"
            entries.append(entry)
        for tag in installed:
            if tag not in approved_tags:
                entries.append(ModelEntry(id=tag, display_name=tag, tag=tag,
                                          format="local", license="unknown",
                                          status="not_approved", installed=True,
                                          approved=False,
                                          reason="installed locally but not in the approved catalog"))
        result["models"] = [entry.as_dict() for entry in entries]
        result["selected"] = next((entry.tag for entry in entries
                                   if entry.status == "installed"), "")
        return result

    def _standalone_models(self, result: dict) -> None:
        try:
            models, _settings = load_models()
        except (OSError, ValueError):
            models = []
        entries = []
        client = self._client()
        installed = []
        try:
            installed = client.list_models()
        except OllamaError as exc:
            result["error"] = str(exc)
        result["installed_local"] = list(installed)
        for spec in models:
            entries.append(ModelEntry(
                id=spec.id, display_name=spec.name, tag=spec.ollama_tag,
                format="ollama_registry", license="see models.json",
                status="installed" if spec.ollama_tag in installed else "available",
                installed=spec.ollama_tag in installed,
                size_bytes=int(spec.download_gb * GIB),
            ).as_dict())
        for tag in installed:
            if not any(item["tag"] == tag for item in entries):
                entries.append(ModelEntry(id=tag, display_name=tag, tag=tag,
                                          format="local", license="unknown",
                                          status="installed", installed=True,
                                          reason="installed locally").as_dict())
        result["models"] = entries
        result["selected"] = entries[0]["tag"] if entries else ""

    # -- installation -------------------------------------------------------

    def _entry_model(self, model_id: str) -> dict:
        if self.catalog is None:
            raise DistributionError("No verified model catalog is loaded.")
        model = self.catalog.model(model_id)
        if model is None:
            raise DistributionError(f"The model {model_id!r} is not approved by the catalog.")
        return model

    def install(self, model_id: str, allow_update: bool = False,
                progress: Optional[Callable[[int, int], None]] = None) -> dict:
        """Install one approved model after all checks. Never deletes old models."""
        state = load_policy(self.policy_path)
        if state.error:
            raise DistributionError(state.error)
        if not state.active or not state.policy:
            raise DistributionError("No managed model policy is active; use the normal "
                                    "pcaid model selection instead.")
        policy = state.policy
        if policy.get("require_preinstallation") is True:
            raise DistributionError(
                "The managed policy requires models to be preinstalled by IT; "
                "endpoint installation is disabled.")
        if policy.get("allow_endpoint_installation") is False:
            raise DistributionError(
                "The managed policy does not allow installation on this endpoint.")
        if self.catalog is None or not self.catalog_verified:
            self.load_catalog()
        model = self._entry_model(model_id)
        if model.get("redistribution_allowed") is False:
            raise DistributionError(
                "The catalog marks this artifact as not redistributable; installation is refused.")
        license_name = str(model.get("license") or "").strip()
        if not license_name or license_name.lower() in ("unknown", "unverified", "tbd"):
            raise DistributionError(
                "The catalog has no verified license reference for this model; "
                "installation is refused.")
        platform_ok, platform_reason = self._platform_ok(model)
        if not platform_ok:
            raise DistributionError("This model is not compatible with this PC: " +
                                    platform_reason)
        resource = self._resource_problem(model)
        if resource:
            raise DistributionError("This model cannot be installed on this PC: " + resource)
        source = _source(model)
        source_type = source.get("type") or ("registry" if model.get("format") == "ollama_registry" else "")
        client = self._client()
        tag = str(model.get("ollama_tag") or "")
        expected = str(model.get("digest") or "")
        existing = None
        try:
            existing = client.model_details(tag)
        except OllamaError:
            existing = None
        if existing is not None and expected and _digest_matches(
                expected, existing.get("digest")):
            return {"status": "installed", "model_id": model_id, "tag": tag,
                    "message": "The approved model is already installed.",
                    "digest": existing.get("digest"), "changed": False}
        if existing is not None and self._update_needs_admin(policy, allow_update):
            raise DistributionError(
                "An installed model has a different digest. Updating it requires an "
                "administrator-approved deployment.")

        backup_tag = self._backup_existing(client, tag) if existing is not None else ""
        try:
            if model.get("format") == "ollama_registry":
                if not policy.get("allow_external_downloads", True):
                    raise DistributionError("External model downloads are disabled by policy.")
                if source_type not in ("registry", ""):
                    raise DistributionError("A registry model has an invalid source.")
                self._say(f"Downloading approved model {tag} through Ollama...")
                try:
                    client.pull(tag, on_progress=self._pull_progress)
                except OllamaError as exc:
                    raise DistributionError(
                        "The approved model could not be downloaded: " + str(exc)) from exc
                detail = client.model_details(tag)
                if detail is None:
                    raise DistributionError("Ollama did not report the installed model.")
                actual = str(detail.get("digest") or "")
                if expected and not _digest_matches(expected, actual):
                    raise DistributionError(
                        "The installed model digest does not match the signed catalog. "
                        "The previous model was restored.")
            elif model.get("format") == "gguf":
                if source_type == "file" and not policy.get("allow_offline_install", True):
                    raise DistributionError("Offline model installation is disabled by policy.")
                if source_type == "https" and not policy.get("allow_external_downloads", True):
                    raise DistributionError("External model downloads are disabled by policy.")
                actual = self._install_gguf(model, source, client, progress)
            else:
                raise DistributionError("Unsupported model format in the catalog.")
        except Exception:
            if backup_tag:
                self._restore_backup(client, backup_tag, tag)
            raise
        try:
            detail = client.model_details(tag)
        except OllamaError as exc:
            raise DistributionError("The model was installed but cannot be verified: " + str(exc)) from exc
        if detail is None:
            if backup_tag:
                self._restore_backup(client, backup_tag, tag)
            raise DistributionError("The model was not found after installation.")
        result = {
            "status": "installed", "model_id": model_id, "tag": tag,
            "digest": detail.get("digest") or actual,
            "backup": backup_tag, "changed": True,
            "message": "The approved model was installed and verified.",
        }
        if self.log is not None:
            try:
                self.log.event("model_installed", model_id=model_id, tag=tag,
                               digest=result["digest"], backup=backup_tag)
            except Exception:
                pass
        return result

    @staticmethod
    def _update_needs_admin(policy: dict, allow_update: bool) -> bool:
        if allow_update:
            return False
        if policy.get("require_admin_approval_for_updates") is False:
            return False
        return True

    def _pull_progress(self, event: dict) -> None:
        if self.download_progress is not None:
            try:
                self.download_progress(event)
                return
            except Exception:
                pass
        total = event.get("total") or 0
        completed = event.get("completed") or 0
        status = event.get("status") or "downloading"
        if total and completed:
            self._say(f"{status}: {completed / GIB:.1f} / {total / GIB:.1f} GB")
        else:
            self._say(str(status))

    def _backup_existing(self, client: OllamaClient, tag: str) -> str:
        if not tag:
            return ""
        backup = f"pcaid-backup-{_safe_tag_fragment(tag)}-{int(os.getpid())}"
        try:
            _run_ollama(["cp", tag, backup], timeout=600)
            return backup
        except DistributionError as exc:
            # An update must never overwrite a working model without a backup.
            raise DistributionError(
                "The existing model could not be backed up, so the update was refused: " +
                str(exc)) from exc

    def _restore_backup(self, client: OllamaClient, backup: str, tag: str) -> None:
        try:
            _run_ollama(["cp", backup, tag], timeout=600)
            self._say("The previous model was restored after a failed update.")
        except DistributionError as exc:
            self._say("The previous model could not be restored automatically: " + str(exc))

    def _install_gguf(self, model: dict, source: dict, client: OllamaClient,
                      progress: Optional[Callable[[int, int], None]]) -> str:
        expected_sha = str(model.get("sha256") or "")
        expected_size = int(model.get("size_bytes") or 0) or None
        with tempfile.TemporaryDirectory(prefix="pcaid-model-") as folder:
            target = Path(folder) / "model.gguf"
            kind = source.get("type")
            if kind == "https":
                self._say("Downloading the approved GGUF artifact...")
                actual = _download_artifact(str(source.get("url")), target, expected_sha,
                                            expected_size, progress)
            elif kind == "file":
                self._say("Copying the approved GGUF artifact...")
                actual = _copy_artifact(Path(str(source.get("path"))).expanduser(), target,
                                        expected_sha, expected_size, progress)
            else:
                raise DistributionError(
                    "A GGUF catalog entry needs an HTTPS or local file source.")
            modelfile = Path(folder) / "Modelfile"
            context = int(model.get("context_limit") or 8192)
            modelfile.write_text(
                "# Generated by pcaid from a signed model catalog.\n"
                f"FROM {target.resolve()}\n"
                f"PARAMETER num_ctx {context}\n",
                encoding="utf-8",
            )
            try:
                os.chmod(modelfile, 0o600)
            except OSError:
                pass
            tag = str(model.get("ollama_tag") or "")
            staging = f"pcaid-stage-{_safe_tag_fragment(model.get('id') or tag)}-{actual[:10]}"
            self._say(f"Importing the verified GGUF artifact as {staging}...")
            _run_ollama(["create", staging, "-f", str(modelfile)], timeout=1800)
            if not client.has_model(staging):
                raise DistributionError("Ollama did not list the imported model.")
            if staging != tag:
                _run_ollama(["cp", staging, tag], timeout=600)
            if not client.has_model(tag):
                raise DistributionError("Ollama did not list the final model tag.")
            return actual

    # -- selection ----------------------------------------------------------

    def select_tag(self, preferred: str = "") -> Optional[str]:
        """Choose an installed approved tag, honouring user-selection policy."""
        state = load_policy(self.policy_path)
        if state.error:
            raise DistributionError(state.error)
        if not state.active:
            return preferred or None
        policy = state.policy or {}
        if preferred:
            if not policy.get("allow_user_model_selection", False):
                raise DistributionError(
                    "The managed model policy does not allow a user-selected model.")
            if self.catalog is None:
                self.load_catalog()
            entry = None
            if self.catalog is not None:
                entry = self.catalog.model(preferred)
                if entry is None:
                    entry = next((model for model in
                                  (self.catalog.data.get("models") or [])
                                  if str(model.get("ollama_tag") or "") == preferred),
                                 None)
            if entry is None:
                raise DistributionError(f"{preferred} is not an approved model.")
            preferred = str(entry.get("ollama_tag") or preferred)
        view = self.status()
        if view.get("error"):
            raise DistributionError(view["error"])
        installed = [item for item in view.get("models") or []
                     if item.get("status") == "installed"]
        if not installed:
            return None
        if preferred:
            for item in installed:
                if item["tag"] == preferred:
                    return preferred
            raise DistributionError(f"The approved model {preferred} is not installed.")
        return installed[0]["tag"]


def admin_install(policy_path: str, catalog_path: str, model_id: str,
                  profile: Optional[dict] = None) -> dict:
    """A convenience wrapper for IT preinstallation commands."""
    manager = ModelManager(policy_path=policy_path, catalog_path=catalog_path,
                           profile=profile)
    manager.load_catalog()
    return manager.install(model_id, allow_update=True)
