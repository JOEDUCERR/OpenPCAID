# IT-managed model distribution

The files here are **templates**, not trusted production data. The example
public key and digest values are placeholders. The example metadata uses
all-zero digest values so that the documented `build`/`sign`/`verify` walkthrough
can run without pretending a real artifact was verified; those values can never
match a real download. A policy with an invalid key or a catalog with a wrong
digest fails closed: pcaid will not install or run a managed model.

## What is trusted

- `model-policy.json` lives in a protected administrator location:
  - Linux/macOS: `/etc/pcaid/model-policy.json`
  - Windows: `%PROGRAMDATA%\pcaid\model-policy.json`
  - Test/enterprise override: `PCAID_MODEL_POLICY` (still checked for unsafe
    ownership and write permissions).
- The policy pins one or more Ed25519 public keys. A catalog signed by an
  unknown, revoked or out-of-window key is rejected.
- The catalog is canonical JSON without its top-level `signature` object.
- Catalog version rollback protection uses `minimum_catalog_version`.
- Expired catalogs are rejected unless the policy explicitly disables expiry
  checking.

## Build and sign a catalog

Keep the private key offline, on the signing machine only. Never put it in this
repository or on an employee PC.

```sh
python -m pip install ".[crypto]"

# One time, on the IT signing machine:
pcaid-model-admin keygen \
  --private ~/secure/pcaid-catalog-2026.pem \
  --public ~/secure/pcaid-catalog-2026.pub \
  --key-id corp-2026

# Build from the organisation's verified metadata:
pcaid-model-admin build \
  --metadata model-metadata.json \
  --catalog-version 2026.12.01 \
  --expires-at 2027-12-01T00:00:00Z \
  --out catalog-unsigned.json

# Sign and verify against the protected policy:
pcaid-model-admin sign \
  --catalog catalog-unsigned.json \
  --key ~/secure/pcaid-catalog-2026.pem \
  --key-id corp-2026 \
  --out catalog-signed.json

pcaid-model-admin verify \
  --catalog catalog-signed.json \
  --policy /etc/pcaid/model-policy.json
```

`keygen` writes the private key with owner-only permissions. The public key is
printed as base64 for the policy's `trusted_keys` list.

## Key rotation and revocation

1. Add the new public key to `trusted_keys` while the old key is still trusted.
2. Sign a new catalog with the new `key_id`.
3. Publish it. Endpoints verify against the new key.
4. Set `"revoked": true` on the old key and republish the policy.
5. Optionally raise `minimum_catalog_version` to block rollback to catalogs
   signed before the rotation.

`not_before` / `not_after` give each key a validity window.

## Installation paths

Registry models use Ollama's documented pull API and must match the exact
`sha256:` digest in the signed catalog. GGUF models use a verified local file or
HTTPS artifact, a SHA-256 check, and a generated Modelfile passed to
`ollama create`. pcaid never edits Ollama's private blob directory.

```sh
pcaid-model-admin status --policy /etc/pcaid/model-policy.json --json
pcaid-model-admin install --policy /etc/pcaid/model-policy.json \
  --catalog /etc/pcaid/model-catalog.json --model qwen-small
```

`install` never deletes a working model. An update first creates a backup tag
with `ollama cp`; if the new artifact or digest does not verify, the backup is
restored.

## Offline preparation

For a GGUF entry with an HTTPS source, prepare the package on a connected IT
machine:

```sh
pcaid-model-admin prepare-offline \
  --catalog catalog-signed.json \
  --model qwen-medium-gguf \
  --out ./offline-qwen-medium
```

Copy the folder to the offline endpoint. Change the catalog entry's `source` to
`{"type": "file", "path": "/srv/pcaid/models/....gguf"}` in a newly signed
catalog, then run `install`. Registry models cannot be exported as GGUF; use
Ollama's supported pull on a controlled machine or obtain a GGUF artifact from
the publisher.

## Licences and attribution

Every catalog entry requires a non-placeholder `license` and `attribution`.
Entries marked `"redistribution_allowed": false` are refused. Verify the
publisher's current licence before redistributing weights. This project does not
grant any model licence.
