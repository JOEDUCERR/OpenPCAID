"""
model_admin.py - IT administrator tooling for signed model distribution.

This is a local command-line tool. It does not contact a central management
service, does not execute remote commands and does not collect telemetry.

Examples:
    pcaid-model-admin keygen --private ~/secure/pcaid-catalog.pem \
        --public ~/secure/pcaid-catalog.pub

    pcaid-model-admin build --metadata models-metadata.json \
        --catalog-version 2026.12.01 --out catalog.json
    pcaid-model-admin sign --catalog catalog.json \
        --key ~/secure/pcaid-catalog.pem --key-id corp-2026 --out signed-catalog.json
    pcaid-model-admin verify --catalog signed-catalog.json --policy model-policy.json
    pcaid-model-admin prepare-offline --catalog signed-catalog.json \
        --model qwen-small --out ./offline-qwen-small
    pcaid-model-admin install --policy model-policy.json \
        --catalog signed-catalog.json --model qwen-small
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from .model_catalog import (CatalogError, build_catalog, generate_keypair,
                            load_catalog, load_policy, parse_catalog,
                            sign_catalog, validate_catalog, verify_catalog)
from .model_distribution import (DistributionError, ModelManager,
                                 _copy_artifact, _download_artifact,
                                 _sha256_file, _source)


def _read_json(path: str):
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return json.load(handle)


def _write_json(path: str, data: dict) -> str:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temporary = target.with_suffix(target.suffix + ".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, target)
    return str(target)


def _cmd_keygen(args) -> int:
    result = generate_keypair(args.private, args.public, args.key_id)
    print("Ed25519 keypair created.")
    print("  private key:", result["private_key"], "(keep this offline; never commit it)")
    print("  public key: ", result["public_key"])
    print("  key id:     ", result["key_id"])
    print("Add this public key to the trusted_keys list in the protected model policy:")
    print(json.dumps({
        "key_id": result["key_id"],
        "algorithm": "ed25519",
        "public_key": result["public_key_base64"],
        "revoked": False,
    }, indent=2))
    return 0


def _cmd_build(args) -> int:
    metadata = _read_json(args.metadata)
    if isinstance(metadata, dict):
        models = metadata.get("models")
    else:
        models = metadata
    if not isinstance(models, list):
        print("Error: the metadata file must contain a model list or a 'models' list.",
              file=sys.stderr)
        return 1
    catalog = build_catalog(models, args.catalog_version,
                            generated_at=args.generated_at,
                            expires_at=args.expires_at)
    path = _write_json(args.out, catalog)
    print("Catalog written (unsigned):", path)
    print("Sign it with: pcaid-model-admin sign --catalog", path,
          "--key <private-key.pem> --key-id <id>")
    return 0


def _cmd_sign(args) -> int:
    catalog = _read_json(args.catalog)
    try:
        key_data = Path(args.key).expanduser().read_bytes()
        signed = sign_catalog(catalog, key_data, args.key_id, args.signed_at)
    except (OSError, CatalogError) as exc:
        print("Error:", exc, file=sys.stderr)
        return 1
    path = _write_json(args.out or args.catalog, signed)
    print("Signed catalog written:", path)
    print("Signature key id:", args.key_id)
    print("Verify it on an endpoint before publishing.")
    return 0


def _cmd_validate(args) -> int:
    try:
        catalog = load_catalog(args.catalog)
    except CatalogError as exc:
        print("INVALID:", exc, file=sys.stderr)
        return 1
    print("Catalog schema is valid.")
    print("  schema:  ", catalog.data.get("schema_version"))
    print("  version: ", catalog.catalog_version)
    print("  models:  ", len(catalog.models))
    print("  signature present:", bool(catalog.data.get("signature")))
    return 0


def _cmd_verify(args) -> int:
    state = load_policy(args.policy)
    if state.error:
        print("POLICY INVALID:", state.error, file=sys.stderr)
        return 1
    if not state.active or not state.policy:
        print("POLICY INACTIVE:", state.reason, file=sys.stderr)
        return 1
    try:
        catalog = load_catalog(args.catalog)
        signature = verify_catalog(catalog, state.policy)
    except CatalogError as exc:
        print("VERIFICATION FAILED:", exc, file=sys.stderr)
        return 1
    print("Catalog signature VERIFIED.")
    print("  catalog version:", catalog.catalog_version)
    print("  key id:         ", signature.get("key_id"))
    print("  signed at:      ", signature.get("signed_at"))
    print("  models:         ", len(catalog.models))
    return 0


def _cmd_status(args) -> int:
    manager = ModelManager(policy_path=args.policy, catalog_path=args.catalog)
    view = manager.status()
    if args.json:
        print(json.dumps(view, indent=2, sort_keys=True))
        return 0 if not view.get("error") else 1
    print("Managed:        ", "yes" if view.get("managed") else "no")
    print("Policy:         ", view.get("policy_path") or "(none)")
    print("Catalog:        ", view.get("catalog_version") or "(not loaded)")
    print("Verified:       ", "yes" if view.get("catalog_verified") else "no")
    print("Source:         ", view.get("source"))
    if view.get("error"):
        print("Error:          ", view["error"])
    print("\nModels:")
    for item in view.get("models") or []:
        print(f"  {item['display_name']:<28} {item['status']:<18} {item['tag']}")
        if item.get("reason"):
            print("    " + item["reason"])
    return 0 if not view.get("error") else 1


def _cmd_install(args) -> int:
    manager = ModelManager(policy_path=args.policy, catalog_path=args.catalog,
                           status=lambda text: print(text))
    try:
        manager.load_catalog()
        result = manager.install(args.model, allow_update=args.allow_update)
    except DistributionError as exc:
        print("Error:", exc, file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def _cmd_verify_artifact(args) -> int:
    """Check a local artifact against the approved catalog entry."""
    try:
        catalog = load_catalog(args.catalog)
    except CatalogError as exc:
        print("Error:", exc, file=sys.stderr)
        return 1
    model = catalog.model(args.model)
    if model is None:
        print("Error: that model is not in the catalog.", file=sys.stderr)
        return 1
    target = Path(args.file).expanduser()
    if not target.is_file():
        print("Error: the artifact file does not exist.", file=sys.stderr)
        return 1
    size = target.stat().st_size
    expected_size = int(model.get("size_bytes") or 0)
    expected_sha = str(model.get("sha256") or "")
    actual_sha = _sha256_file(target)
    problems = []
    if expected_sha and actual_sha.lower() != expected_sha.lower():
        problems.append("SHA-256 does not match the signed catalog")
    if expected_size and size != expected_size:
        problems.append(
            f"size {size} does not match the signed catalog ({expected_size})")
    if problems:
        print("ARTIFACT INVALID:", "; ".join(problems), file=sys.stderr)
        return 1
    print("Artifact matches the signed catalog.")
    print("  model:  ", model.get("id"))
    print("  sha256: ", actual_sha)
    print("  size:   ", size)
    return 0


def _cmd_prepare_offline(args) -> int:
    try:
        catalog = load_catalog(args.catalog)
    except CatalogError as exc:
        print("Error:", exc, file=sys.stderr)
        return 1
    if args.policy:
        state = load_policy(args.policy)
        if state.error:
            print("POLICY INVALID:", state.error, file=sys.stderr)
            return 1
        if not state.active or not state.policy:
            print("POLICY INACTIVE:", state.reason, file=sys.stderr)
            return 1
        try:
            verify_catalog(catalog, state.policy)
        except CatalogError as exc:
            print("VERIFICATION FAILED:", exc, file=sys.stderr)
            return 1
        print("Signed catalog verified against the supplied policy.")
    else:
        print("Warning: no --policy supplied; only the catalog schema was checked.",
              file=sys.stderr)
    model = catalog.model(args.model)
    if model is None:
        print("Error: that model is not in the catalog.", file=sys.stderr)
        return 1
    if model.get("format") == "ollama_registry":
        print("Registry models cannot be exported as GGUF files.")
        print("Use Ollama's supported pull on a controlled machine, or request a GGUF")
        print("artifact from the model publisher and approve that artifact in the catalog.")
        return 1
    source = _source(model)
    folder = Path(args.out).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"{model['id']}-{str(model.get('sha256'))[:12]}.gguf"
    target = folder / filename
    expected_sha = str(model.get("sha256") or "")
    expected_size = int(model.get("size_bytes") or 0) or None
    try:
        if source.get("type") == "https":
            actual = _download_artifact(str(source.get("url")), target, expected_sha,
                                        expected_size,
                                        lambda done, total: print(
                                            f"\r{done / (1024 ** 2):.0f} / {total / (1024 ** 2):.0f} MB",
                                            end="", flush=True))
            print()
        elif source.get("type") == "file":
            actual = _copy_artifact(Path(str(source.get("path"))).expanduser(), target,
                                    expected_sha, expected_size)
        else:
            raise DistributionError("A GGUF artifact needs an HTTPS or local file source.")
    except (DistributionError, OSError) as exc:
        print("Error:", exc, file=sys.stderr)
        return 1
    manifest = {
        "schema_version": "1.0",
        "model_id": model.get("id"),
        "ollama_tag": model.get("ollama_tag"),
        "artifact": filename,
        "sha256": actual,
        "size_bytes": target.stat().st_size,
        "license": model.get("license"),
        "catalog_version": catalog.catalog_version,
        "catalog_sha256": _sha256_file(Path(args.catalog).expanduser()),
        "install_note": ("Install on the endpoint with: pcaid-model-admin install "
                         "--policy <policy> --catalog <signed catalog> --model "
                         + str(model.get("id"))),
    }
    _write_json(str(folder / "pcaid-offline-model.json"), manifest)
    shutil.copy2(Path(args.catalog).expanduser(), folder / "catalog.json")
    print("Offline model package prepared:", folder)
    print("  artifact:", filename)
    print("  sha256:  ", actual)
    print("  license: ", model.get("license"))
    print("Keep the signed catalog and this manifest together.")
    return 0


def _cmd_policy_template(args) -> int:
    template = {
        "schema_version": 1,
        "enabled": True,
        "catalog_path": args.catalog_path or "/etc/pcaid/model-catalog.json",
        "trusted_keys": [{
            "key_id": args.key_id or "corp-catalog-2026",
            "algorithm": "ed25519",
            "public_key": args.public_key or "REPLACE_WITH_BASE64_PUBLIC_KEY",
            "revoked": False,
        }],
        "allow_external_downloads": True,
        "allow_offline_install": True,
        "require_preinstallation": False,
        "allow_user_model_selection": False,
        "allow_endpoint_installation": True,
        "require_admin_approval_for_updates": True,
        "require_catalog_not_expired": True,
        "minimum_catalog_version": "",
        "retention_days": 0,
    }
    print(json.dumps(template, indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pcaid-model-admin",
        description="Build, sign and verify pcaid model catalogs and prepare models.")
    sub = parser.add_subparsers(dest="command", required=True)

    keygen = sub.add_parser("keygen", help="create an Ed25519 signing keypair")
    keygen.add_argument("--private", required=True, help="private key output (PEM, 0600)")
    keygen.add_argument("--public", required=True, help="public key output (base64)")
    keygen.add_argument("--key-id", default="pcaid-catalog-key")
    keygen.set_defaults(func=_cmd_keygen)

    build = sub.add_parser("build", help="build an unsigned catalog from metadata")
    build.add_argument("--metadata", required=True, help="JSON list or {models:[...]}")
    build.add_argument("--catalog-version", required=True)
    build.add_argument("--out", required=True)
    build.add_argument("--generated-at", default="")
    build.add_argument("--expires-at", default="")
    build.set_defaults(func=_cmd_build)

    sign = sub.add_parser("sign", help="sign a catalog with an Ed25519 private key")
    sign.add_argument("--catalog", required=True)
    sign.add_argument("--key", required=True, help="Ed25519 private key (PEM)")
    sign.add_argument("--key-id", required=True)
    sign.add_argument("--out", default="")
    sign.add_argument("--signed-at", default="")
    sign.set_defaults(func=_cmd_sign)

    validate = sub.add_parser("validate", help="validate catalog schema without a policy")
    validate.add_argument("--catalog", required=True)
    validate.set_defaults(func=_cmd_validate)

    verify = sub.add_parser("verify", help="verify a catalog against a protected policy")
    verify.add_argument("--catalog", required=True)
    verify.add_argument("--policy", required=True)
    verify.set_defaults(func=_cmd_verify)

    status = sub.add_parser("status", help="show approved and installed model status")
    status.add_argument("--policy", default=None)
    status.add_argument("--catalog", default=None)
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=_cmd_status)

    install = sub.add_parser("install", help="preinstall an approved model")
    install.add_argument("--policy", required=True)
    install.add_argument("--catalog", required=True)
    install.add_argument("--model", required=True)
    install.add_argument("--allow-update", action="store_true")
    install.set_defaults(func=_cmd_install)

    artifact = sub.add_parser(
        "verify-artifact", help="verify a GGUF artifact against the signed catalog")
    artifact.add_argument("--catalog", required=True)
    artifact.add_argument("--model", required=True)
    artifact.add_argument("--file", required=True)
    artifact.set_defaults(func=_cmd_verify_artifact)

    offline = sub.add_parser("prepare-offline",
                             help="prepare a GGUF artifact for offline installation")
    offline.add_argument("--catalog", required=True)
    offline.add_argument("--model", required=True)
    offline.add_argument("--out", required=True)
    offline.add_argument("--policy", default="",
                         help="verify the catalog against this protected policy")
    offline.set_defaults(func=_cmd_prepare_offline)

    template = sub.add_parser("policy-template", help="print a model policy template")
    template.add_argument("--catalog-path", default="")
    template.add_argument("--key-id", default="")
    template.add_argument("--public-key", default="")
    template.set_defaults(func=_cmd_policy_template)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
