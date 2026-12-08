"""
model_catalog.py - signed, versioned model catalogs for IT-managed deployment.

The catalog tells an endpoint which local models an organisation has approved.
It is signed with an Ed25519 key held by IT and verified on the endpoint with a
public key pinned in the protected model policy.  A catalog is never trusted
merely because it came from an internal network location.

Design rules:
  * Cryptographic operations use the ``cryptography`` package. No algorithm is
    implemented here.
  * Private keys never belong on an employee PC or in the repository.
  * Catalogs are rejected when the signature is invalid, the signing key is
    unknown/revoked/out of its validity window, the catalog is expired, or it
    is older than the policy's minimum version (rollback protection).
  * The exact catalog bytes that were signed are canonical JSON without the
    top-level ``signature`` field.
"""
from __future__ import annotations

import base64
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

CATALOG_SCHEMA_VERSION = "1.0"
POLICY_SCHEMA_VERSION = 1
POLICY_ENV = "PCAID_MODEL_POLICY"
SIGNATURE_ALGORITHM = "ed25519"
SUPPORTED_FORMATS = ("ollama_registry", "gguf")
SUPPORTED_PLATFORMS = ("linux-amd64", "linux-arm64", "windows-amd64",
                       "darwin-amd64", "darwin-arm64")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Ollama names may contain one registry/namespace slash and one optional tag.
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?"
                     r"(?::[A-Za-z0-9][A-Za-z0-9._-]*)?$")
_CATALOG_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class CatalogError(Exception):
    """The catalog, policy or signature cannot be trusted."""


class CryptoUnavailable(CatalogError):
    """The optional cryptography dependency is not installed."""


def _crypto():
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey, Ed25519PublicKey)
    except ImportError as exc:  # pragma: no cover - exercised when dependency absent
        raise CryptoUnavailable(
            "Signed model catalogs require the 'cryptography' package. "
            "Install pcaid with the 'crypto' extra.") from exc
    return (InvalidSignature, serialization, Ed25519PrivateKey, Ed25519PublicKey)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        text = str(value).strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def version_tuple(value: str) -> tuple:
    """A tolerant version key for rollback checks (2026.12.01 -> (2026,12,1))."""
    parts = []
    for chunk in str(value or "").replace("-", ".").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if digits:
            parts.append(int(digits))
        else:
            parts.append(0)
    return tuple(parts)


def policy_paths() -> list:
    if sys.platform == "win32":
        programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return [os.path.join(programdata, "pcaid", "model-policy.json")]
    return ["/etc/pcaid/model-policy.json"]


def _override_path() -> Optional[str]:
    value = os.environ.get(POLICY_ENV)
    return value if value else None


def _posix_secure(path: Path, default_location: bool) -> tuple:
    try:
        info = path.lstat()
        parent_info = path.parent.stat()
    except OSError as exc:
        return False, f"the policy cannot be inspected ({exc.__class__.__name__})"
    if stat.S_ISLNK(info.st_mode):
        return False, "the model policy must not be a symbolic link"
    if not stat.S_ISREG(info.st_mode):
        return False, "the model policy path is not a regular file"
    if info.st_mode & 0o022:
        return False, "the model policy is writable by a group or other users"
    if parent_info.st_mode & 0o022:
        return False, "the model policy directory is writable by a group or other users"
    if default_location:
        if info.st_uid != 0:
            return False, "the model policy is not owned by the administrator account"
        if parent_info.st_uid != 0:
            return False, "the model policy directory is not owned by the administrator account"
    else:
        # An explicit override is for testing/enterprise rollout. It must still
        # be owned by root or by the current user and not be world-writable.
        if info.st_uid not in (0, os.getuid()):
            return False, "the model policy is owned by an untrusted account"
    return True, "ok"


def _windows_secure(path: Path, default_location: bool) -> tuple:
    from .checks import _run

    if default_location:
        root = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                            "pcaid").lower()
        if not str(path).lower().startswith(root):
            return False, "the model policy is not in the protected ProgramData location"
    ok, out, _ = _run(["icacls", str(path)], timeout=10)
    if not ok or not out:
        return False, "the model policy permissions cannot be verified"
    lowered = out.lower()
    dangerous = ("everyone:(f", "everyone:(m", "everyone:(w",
                 "builtin\\users:(f", "builtin\\users:(m", "builtin\\users:(w",
                 "authenticated users:(f", "authenticated users:(m",
                 "authenticated users:(w")
    if any(marker in lowered for marker in dangerous):
        return False, "the model policy is writable by non-administrators"
    return True, "ok"


@dataclass
class PolicyState:
    policy: Optional[dict] = None
    path: Optional[str] = None
    reason: str = ""
    active: bool = False
    error: Optional[str] = None

    @property
    def fail_closed(self) -> bool:
        return bool(self.error)


def load_policy(path: Optional[str] = None) -> PolicyState:
    """Load and validate the protected model policy.

    No policy file means standalone pcaid: managed distribution is inactive and
    Phase 1 model selection is preserved. A present but invalid policy fails
    closed.
    """
    chosen = path or _override_path() or policy_paths()[0]
    target = Path(chosen).expanduser()
    default_location = path is None and _override_path() is None
    if not target.exists():
        return PolicyState(policy=None, path=str(target), reason="no model policy is installed")
    if sys.platform == "win32":
        secure, reason = _windows_secure(target, default_location)
    else:
        secure, reason = _posix_secure(target, default_location)
    if not secure:
        return PolicyState(path=str(target), reason=reason, error=reason)
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as handle:
            policy = json.load(handle)
    except (OSError, ValueError) as exc:
        return PolicyState(path=str(target),
                           reason="the model policy is not valid JSON",
                           error=f"the model policy is not valid JSON ({exc.__class__.__name__})")
    problems = validate_policy(policy)
    if problems:
        return PolicyState(path=str(target), reason="; ".join(problems),
                           error="the model policy is invalid: " + "; ".join(problems))
    if policy.get("enabled") is not True:
        return PolicyState(policy=policy, path=str(target),
                           reason="managed model distribution is disabled by policy",
                           active=False)
    return PolicyState(policy=policy, path=str(target),
                       reason="model policy accepted", active=True)


def validate_policy(policy) -> list:
    errors = []
    if not isinstance(policy, dict):
        return ["the model policy must be a JSON object"]
    if policy.get("schema_version") != POLICY_SCHEMA_VERSION:
        errors.append(f"unsupported model policy schema (expected {POLICY_SCHEMA_VERSION})")
    if not isinstance(policy.get("enabled"), bool):
        errors.append("enabled must be true or false")
    keys = policy.get("trusted_keys")
    if keys is not None and not isinstance(keys, list):
        errors.append("trusted_keys must be a list")
        keys = []
    for index, key in enumerate(keys or []):
        if not isinstance(key, dict):
            errors.append(f"trusted_keys[{index}] must be an object")
            continue
        if key.get("algorithm", SIGNATURE_ALGORITHM) != SIGNATURE_ALGORITHM:
            errors.append(f"trusted_keys[{index}] uses an unsupported algorithm")
        try:
            raw = base64.b64decode(str(key.get("public_key") or ""), validate=True)
        except (ValueError, TypeError):
            raw = b""
        if len(raw) != 32:
            errors.append(f"trusted_keys[{index}] is not a valid Ed25519 public key")
        if not key.get("key_id"):
            errors.append(f"trusted_keys[{index}] has no key_id")
        for field in ("not_before", "not_after"):
            if key.get(field) and parse_time(key.get(field)) is None:
                errors.append(f"trusted_keys[{index}].{field} is not a timestamp")
        if key.get("revoked") not in (None, True, False):
            errors.append(f"trusted_keys[{index}].revoked must be true or false")
    for flag in ("allow_external_downloads", "allow_offline_install",
                 "require_preinstallation", "allow_user_model_selection",
                 "allow_endpoint_installation", "require_admin_approval_for_updates",
                 "require_catalog_not_expired"):
        if policy.get(flag) is not None and not isinstance(policy.get(flag), bool):
            errors.append(f"{flag} must be true or false")
    if policy.get("retention_days") is not None:
        try:
            if int(policy["retention_days"]) < 0:
                errors.append("retention_days cannot be negative")
        except (TypeError, ValueError):
            errors.append("retention_days must be a whole number")
    if policy.get("catalog_path") is not None and not isinstance(policy.get("catalog_path"), str):
        errors.append("catalog_path must be a string")
    if policy.get("catalog_url") is not None:
        url = policy.get("catalog_url")
        if not isinstance(url, str) or not url.startswith("https://"):
            errors.append("catalog_url must be an HTTPS address")
    return errors


def trusted_key(policy: dict, key_id: str, now: Optional[datetime] = None) -> bytes:
    now = now or _now()
    if not isinstance(policy, dict):
        raise CatalogError("no model policy is available")
    for key in policy.get("trusted_keys") or []:
        if not isinstance(key, dict) or key.get("key_id") != key_id:
            continue
        if key.get("revoked") is True:
            raise CatalogError(f"the catalog signing key {key_id} has been revoked")
        not_before = parse_time(key.get("not_before"))
        not_after = parse_time(key.get("not_after"))
        if not_before and now < not_before:
            raise CatalogError(f"the catalog signing key {key_id} is not yet valid")
        if not_after and now > not_after:
            raise CatalogError(f"the catalog signing key {key_id} has expired")
        try:
            raw = base64.b64decode(str(key.get("public_key") or ""), validate=True)
        except (ValueError, TypeError) as exc:
            raise CatalogError("the trusted public key is not valid base64") from exc
        if len(raw) != 32:
            raise CatalogError("the trusted public key is not a valid Ed25519 key")
        return raw
    raise CatalogError(f"the catalog signing key {key_id} is not trusted by policy")


def canonical_payload(catalog: dict) -> bytes:
    payload = {key: value for key, value in catalog.items() if key != "signature"}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


@dataclass
class Catalog:
    data: dict
    models: dict
    catalog_version: str
    generated_at: str = ""
    expires_at: str = ""

    def raw(self) -> dict:
        return self.data

    def model(self, model_id: str) -> Optional[dict]:
        return self.models.get(model_id)


def validate_catalog(data) -> list:
    errors = []
    if not isinstance(data, dict):
        return ["the catalog must be a JSON object"]
    if data.get("schema_version") != CATALOG_SCHEMA_VERSION:
        errors.append(f"unsupported catalog schema (expected {CATALOG_SCHEMA_VERSION})")
    if not data.get("catalog_version"):
        errors.append("catalog_version is required")
    elif not _CATALOG_VERSION_RE.match(str(data.get("catalog_version"))):
        errors.append("catalog_version contains unsupported characters")
    if data.get("generated_at") and parse_time(data.get("generated_at")) is None:
        errors.append("generated_at is not a timestamp")
    if data.get("expires_at") and parse_time(data.get("expires_at")) is None:
        errors.append("expires_at is not a timestamp")
    models = data.get("models")
    if not isinstance(models, list) or not models:
        errors.append("models must be a non-empty list")
        return errors
    seen_ids, seen_tags = set(), set()
    for index, model in enumerate(models):
        prefix = f"models[{index}]"
        if not isinstance(model, dict):
            errors.append(f"{prefix} must be an object")
            continue
        for field in ("id", "display_name", "ollama_tag", "format", "license",
                      "attribution"):
            if not str(model.get(field) or "").strip():
                errors.append(f"{prefix}.{field} is required")
        model_id = str(model.get("id") or "")
        tag = str(model.get("ollama_tag") or "")
        if not _MODEL_ID_RE.match(model_id):
            errors.append(f"{prefix}.id contains unsupported characters")
        if not _TAG_RE.match(tag) or ".." in tag:
            errors.append(f"{prefix}.ollama_tag is not a safe Ollama model name")
        if model_id in seen_ids:
            errors.append(f"duplicate model id {model_id!r}")
        if tag in seen_tags:
            errors.append(f"duplicate ollama_tag {tag!r}")
        seen_ids.add(model_id)
        seen_tags.add(tag)
        if model.get("format") not in SUPPORTED_FORMATS:
            errors.append(f"{prefix}.format must be one of {SUPPORTED_FORMATS}")
        for field in ("size_bytes", "min_ram_gb", "min_vram_gb", "context_limit"):
            value = model.get(field, 0)
            try:
                if float(value) < 0:
                    errors.append(f"{prefix}.{field} cannot be negative")
            except (TypeError, ValueError):
                errors.append(f"{prefix}.{field} must be a number")
        platforms = model.get("platforms")
        if platforms is not None:
            if not isinstance(platforms, list):
                errors.append(f"{prefix}.platforms must be a list")
            else:
                for platform in platforms:
                    if platform not in SUPPORTED_PLATFORMS:
                        errors.append(f"{prefix} lists unsupported platform {platform!r}")
        if model.get("format") == "ollama_registry":
            if not _DIGEST_RE.match(str(model.get("digest") or "")):
                errors.append(
                    f"{prefix}.digest must be the exact sha256:<64 hex> digest "
                    "for a registry model")
        if model.get("format") == "gguf":
            if not _SHA256_RE.match(str(model.get("sha256") or "")):
                errors.append(
                    f"{prefix}.sha256 must be the exact 64-character SHA-256 "
                    "of the GGUF artifact")
        source = model.get("source")
        if not isinstance(source, (str, dict)):
            errors.append(f"{prefix}.source must be a string or object")
        elif isinstance(source, dict):
            kind = source.get("type")
            if kind not in ("registry", "https", "file"):
                errors.append(f"{prefix}.source.type must be registry, https or file")
            if kind == "https" and not str(source.get("url") or "").startswith("https://"):
                errors.append(f"{prefix}.source.url must use https")
            if kind == "file" and not source.get("path"):
                errors.append(f"{prefix}.source.path is required for a file source")
        license_name = str(model.get("license") or "").strip()
        if license_name.lower() in ("unknown", "unverified", "tbd"):
            errors.append(f"{prefix}.license must name a verified license, not {license_name!r}")
        if model.get("redistribution_allowed") is False:
            errors.append(f"{prefix} is marked as not redistributable")
        if model.get("redistribution_allowed") not in (None, True, False):
            errors.append(f"{prefix}.redistribution_allowed must be true or false")
    return errors


def load_catalog(path: str) -> Catalog:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise CatalogError(f"the model catalog cannot be read ({exc.__class__.__name__})") from exc
    return parse_catalog(data)


def parse_catalog(data: dict) -> Catalog:
    errors = validate_catalog(data)
    if errors:
        raise CatalogError("the model catalog is invalid: " + "; ".join(errors[:6]))
    models = {str(item["id"]): item for item in data["models"]}
    return Catalog(data=data, models=models,
                   catalog_version=str(data.get("catalog_version") or ""),
                   generated_at=str(data.get("generated_at") or ""),
                   expires_at=str(data.get("expires_at") or ""))


def verify_signature(catalog: Catalog, policy: dict,
                     now: Optional[datetime] = None) -> dict:
    """Verify the catalog signature. Returns the signature metadata."""
    now = now or _now()
    signature = catalog.data.get("signature")
    if not isinstance(signature, dict):
        raise CatalogError("the model catalog is not signed")
    if signature.get("algorithm") != SIGNATURE_ALGORITHM:
        raise CatalogError("the model catalog uses an unsupported signature algorithm")
    key_id = str(signature.get("key_id") or "")
    if not key_id:
        raise CatalogError("the model catalog signature has no key_id")
    public_key = trusted_key(policy, key_id, now)
    try:
        signed = base64.b64decode(str(signature.get("value") or ""), validate=True)
    except (ValueError, TypeError) as exc:
        raise CatalogError("the catalog signature is not valid base64") from exc
    InvalidSignature, serialization, _private, Ed25519PublicKey = _crypto()
    try:
        key = Ed25519PublicKey.from_public_bytes(public_key)
        key.verify(signed, canonical_payload(catalog.data))
    except InvalidSignature as exc:
        raise CatalogError("the model catalog signature is invalid") from exc
    except Exception as exc:
        raise CatalogError("the model catalog signature could not be verified") from exc
    if signature.get("signed_at") and parse_time(signature.get("signed_at")) is None:
        raise CatalogError("the catalog signature has an invalid signed_at timestamp")
    return signature


def verify_catalog(catalog: Catalog, policy: dict,
                   now: Optional[datetime] = None,
                   require_signature: bool = True) -> dict:
    now = now or _now()
    if require_signature:
        signature = verify_signature(catalog, policy, now)
    else:
        signature = {}
    if policy.get("require_catalog_not_expired", True):
        expires = parse_time(catalog.expires_at)
        if expires is not None and now > expires:
            raise CatalogError("the model catalog has expired")
    minimum = str(policy.get("minimum_catalog_version") or "")
    if minimum and version_tuple(catalog.catalog_version) < version_tuple(minimum):
        raise CatalogError(
            f"the model catalog version {catalog.catalog_version} is older than the "
            f"policy minimum {minimum} (rollback protection)")
    return signature


# ---------------------------------------------------------------------------
# Administrator helpers
# ---------------------------------------------------------------------------

def build_catalog(models: list, catalog_version: str, generated_at: str = "",
                  expires_at: str = "", schema_version: str = CATALOG_SCHEMA_VERSION) -> dict:
    data = {
        "schema_version": schema_version,
        "catalog_version": catalog_version,
        "generated_at": generated_at or _now().replace(microsecond=0)
                                             .isoformat().replace("+00:00", "Z"),
        "models": list(models),
    }
    if expires_at:
        data["expires_at"] = expires_at
    errors = validate_catalog(data)
    if errors:
        raise CatalogError("cannot build an invalid catalog: " + "; ".join(errors[:6]))
    return data


def sign_catalog(catalog: dict, private_key_pem: bytes, key_id: str,
                 signed_at: str = "") -> dict:
    """Return a copy of the catalog with an Ed25519 signature."""
    errors = validate_catalog(catalog)
    if errors:
        raise CatalogError("cannot sign an invalid catalog: " + "; ".join(errors[:6]))
    if not key_id:
        raise CatalogError("a signing key id is required")
    _Invalid, serialization, Ed25519PrivateKey, _Public = _crypto()
    try:
        key = serialization.load_pem_private_key(private_key_pem, password=None)
    except (ValueError, TypeError) as exc:
        raise CatalogError("the private key cannot be loaded (is it Ed25519 PEM?)") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise CatalogError("the private key is not an Ed25519 key")
    payload = canonical_payload(catalog)
    signature = key.sign(payload)
    signed = {key: value for key, value in catalog.items() if key != "signature"}
    signed["signature"] = {
        "algorithm": SIGNATURE_ALGORITHM,
        "key_id": key_id,
        "value": base64.b64encode(signature).decode("ascii"),
        "signed_at": signed_at or _now().replace(microsecond=0)
                                     .isoformat().replace("+00:00", "Z"),
    }
    return signed


def generate_keypair(private_path: str, public_path: str, key_id: str = "") -> dict:
    """Create an Ed25519 keypair for an IT signing machine.

    The private key is written with owner-only permissions. It must never be
    committed or copied to an employee PC.
    """
    _Invalid, serialization, Ed25519PrivateKey, _Public = _crypto()
    key = Ed25519PrivateKey.generate()
    private_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    private = Path(private_path).expanduser()
    public = Path(public_path).expanduser()
    private.parent.mkdir(parents=True, exist_ok=True)
    public.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(private_bytes)
    try:
        os.chmod(private, 0o600)
    except OSError:
        pass
    public.write_text(base64.b64encode(public_bytes).decode("ascii") + "\n",
                      encoding="utf-8")
    return {
        "key_id": key_id or "pcaid-catalog-key",
        "private_key": str(private),
        "public_key": str(public),
        "public_key_base64": base64.b64encode(public_bytes).decode("ascii"),
    }


def policy_for_public_key(public_key: str, key_id: str) -> dict:
    """A minimal policy fragment, for documentation and tests."""
    return {
        "schema_version": POLICY_SCHEMA_VERSION,
        "enabled": True,
        "trusted_keys": [{
            "key_id": key_id,
            "algorithm": SIGNATURE_ALGORITHM,
            "public_key": public_key,
            "revoked": False,
        }],
        "allow_external_downloads": True,
        "allow_offline_install": True,
        "require_preinstallation": False,
        "allow_user_model_selection": False,
        "allow_endpoint_installation": True,
        "require_admin_approval_for_updates": True,
        "require_catalog_not_expired": True,
    }
