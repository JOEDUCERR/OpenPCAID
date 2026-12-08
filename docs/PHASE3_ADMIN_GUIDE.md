# pcaid Phase 3 administrator guide

This guide is for IT administrators who deploy pcaid, operate signing keys and
distribute approved local models. Employee use is described in
[PHASE3_USER_GUIDE.md](PHASE3_USER_GUIDE.md).

## 1. Deployment model

pcaid is an endpoint application:

- diagnostics run locally;
- inference runs locally through Ollama;
- reports, settings and logs stay in the user's profile;
- there is no central dashboard, telemetry stream or remote command channel;
- model distribution is driven by a signed, versioned catalog and a protected
  local policy.

The installer installs pcaid only. It does **not** install Ollama, start a
service, download a multi-GB model, or create a privileged helper.

Supported targets:

| Platform | Package | Notes |
| --- | --- | --- |
| Ubuntu/Debian | `.deb` | Built and inspected in this workspace with `dpkg-deb`; not installed system-wide |
| Windows 10/11 | `.msix` | Workflow provided; not executable in this Linux workspace |
| macOS 12+ | `.app`, `.pkg`, `.dmg` | Workflow provided; not executable in this Linux workspace |
| Arch | source `PKGBUILD` | Built with `makepkg` in this workspace; community source path |

## 2. Install, upgrade and remove

### Debian/Ubuntu

```sh
sudo apt install ./pcaid_<version>_amd64.deb
```

The package places the frozen CLI, GUI and model-admin tool under
`/opt/pcaid/` and wrappers in `/usr/bin/`. It recommends Ollama but does not
depend on it. If the `.deb` is signed by your repository, verify with your
normal `apt`/`dpkg-sig` process. The build script labels an unsigned artifact
`_UNSIGNED.deb`.

### Windows

Deploy the signed `.msix` through your normal app deployment tooling. The
package uses full-trust desktop execution. A signed package is required for
normal installation; unsigned MSIX builds are development artifacts and need
developer mode or a test certificate.

### macOS

Deploy the signed and notarized `.pkg` (or `.dmg`). Verify:

```sh
codesign --verify --deep --strict /Applications/pcaid.app
spctl --assess --type install pcaid_<version>_macOS.pkg
xcrun stapler validate pcaid_<version>_macOS.pkg
```

### What removal preserves

Removing or uninstalling pcaid does not delete:

- `~/.pcaid/reports`, `~/.pcaid/logs`, `~/.pcaid/settings.json` or
  `~/.pcaid/state`;
- the Ollama model cache;
- any model or report outside the package installation directory.

There are no installer custom actions that delete user data. If your retention
policy requires deletion, do it explicitly and document it.

## 3. Protected paths

| Purpose | Linux/macOS | Windows |
| --- | --- | --- |
| Technician authorization | `/etc/pcaid/technician-policy.json` | `%PROGRAMDATA%\pcaid\technician-policy.json` |
| Model policy | `/etc/pcaid/model-policy.json` | `%PROGRAMDATA%\pcaid\model-policy.json` |
| Report retention policy (optional) | `/etc/pcaid/history-policy.json` | `%PROGRAMDATA%\pcaid\history-policy.json` |
| Signed catalog (example) | `/etc/pcaid/model-catalog.json` | `%PROGRAMDATA%\pcaid\model-catalog.json` |
| User reports | `~/.pcaid/reports` | `%USERPROFILE%\.pcaid\reports` |
| User settings | `~/.pcaid/settings.json` | `%USERPROFILE%\.pcaid\settings.json` |
| Session logs | `~/.pcaid/logs` | `%USERPROFILE%\.pcaid\logs` |
| Ollama cache | Ollama-managed | Ollama-managed |

Test/enterprise override:

```sh
export PCAID_TECHNICIAN_POLICY=/path/to/technician-policy.json
export PCAID_MODEL_POLICY=/path/to/model-policy.json
export PCAID_HISTORY_POLICY=/path/to/history-policy.json   # optional
```

An override is still checked: it must not be a symlink, must be a regular file,
must not be group/other writable, and must be owned by root or the current user.
On Windows the default policy location must be under `%PROGRAMDATA%\pcaid` and
`icacls` must not show broad write access. If any check cannot be completed,
pcaid fails closed.

Set ownership and modes on POSIX:

```sh
sudo install -d -o root -g root -m 0755 /etc/pcaid
sudo install -o root -g root -m 0644 /etc/pcaid/model-policy.json
```

`load_policy` rejects a group/other-writable policy or directory. Do not place
the policy in a user-writable folder.

## 4. Technician mode

Technician mode is not an OS privilege and does not elevate. It changes how much
read-only detail is shown and whether modifying tools may be offered.

A technician policy must be valid JSON with a supported schema and ownership/
permission checks. If the request is `--mode technician` but authorization is
not proven, pcaid continues in detailed read-only mode with modifications
disabled and explains why. Never treat a GUI setting or command-line flag as
authorization.

Use the existing Phase 1/2 technician policy schema; Phase 3 does not replace
it. Keep technician and model policies in separate files with separate
purposes.

## 5. Signed model distribution

### 5.1 Components

- **Model policy** (protected): enables managed distribution, pins trusted
  Ed25519 public keys, sets which installation paths are allowed and may set a
  minimum catalog version.
- **Signed catalog** (distributable): versioned JSON listing approved models,
  digests, sizes, platform support, licence/attribution and source.
- **Endpoint installer**: verifies policy and signature, checks resources,
  installs via Ollama's supported pull or `ollama create`, and verifies the
  digest/SHA-256 before activation.

Signature algorithm: Ed25519 from the `cryptography` package. No custom
cryptography is implemented by pcaid. The signature covers canonical JSON:

- the catalog object without its top-level `signature` member,
- keys sorted, UTF-8, compact separators (`json.dumps(..., sort_keys=True,
  separators=(",", ":"))`).

### 5.2 Policy example

See `packaging/models/example-model-policy.json`. Important fields:

| Field | Effect |
| --- | --- |
| `enabled` | `true` activates managed distribution. A present invalid policy still fails closed. |
| `catalog_path` | Local signed catalog path, normally under `/etc/pcaid` or `%PROGRAMDATA%`. |
| `catalog_url` | HTTPS catalog URL. No plain HTTP is accepted. |
| `trusted_keys` | Pinned Ed25519 public keys with `key_id`, optional validity window and `revoked`. |
| `allow_external_downloads` | Permit registry pulls / HTTPS GGUF downloads. |
| `allow_offline_install` | Permit a local file GGUF artifact. |
| `require_preinstallation` | `true` blocks endpoint installation; IT must preinstall. |
| `allow_user_model_selection` | Permit an employee to choose a different approved model. |
| `allow_endpoint_installation` | `false` blocks installs from the endpoint. |
| `require_admin_approval_for_updates` | A different installed digest cannot be updated without an explicit administrator-approved deployment. |
| `require_catalog_not_expired` | Reject an expired catalog (default true). |
| `minimum_catalog_version` | Rollback protection. |

An invalid policy, unknown key, revoked key, revoked/expired key window,
expired catalog, bad signature or older-than-minimum catalog is rejected. The
employee GUI then blocks diagnosis and installation rather than falling back to
an unapproved model.

### 5.3 Key management

Generate keys on the IT signing machine, not on an employee PC:

```sh
python -m pip install "pcaid[crypto]"
pcaid-model-admin keygen \
  --private ~/secure/pcaid-catalog-2026.pem \
  --public ~/secure/pcaid-catalog-2026.pub \
  --key-id corp-2026
```

- The private key is written with `0600`; keep it offline and never commit it.
- Add only the base64 public key to `trusted_keys`.
- Keep at least one older public key trusted during rotation.
- Sign a new catalog with the new key, publish it, then mark the old key
  `"revoked": true` in the policy.
- Raise `minimum_catalog_version` after emergency key revocation to block
  rollback.
- `not_before` / `not_after` bound key validity.

The tooling never accepts or logs a password for the private key. If your
organisation stores keys in an HSM or signing service, integrate that service
outside this prototype rather than copying a private key to an endpoint.

### 5.4 Build and sign

```sh
pcaid-model-admin build \
  --metadata model-metadata.json \
  --catalog-version 2026.12.01 \
  --expires-at 2027-12-01T00:00:00Z \
  --out catalog-unsigned.json

pcaid-model-admin sign \
  --catalog catalog-unsigned.json \
  --key ~/secure/pcaid-catalog-2026.pem \
  --key-id corp-2026 \
  --out catalog-signed.json

pcaid-model-admin verify \
  --catalog catalog-signed.json \
  --policy /etc/pcaid/model-policy.json
```

`validate` checks schema without a policy. `verify` performs the full policy
and signature check.

### 5.5 Catalog formats

Registry model:

```json
{
  "id": "qwen-small",
  "display_name": "Qwen 2B (approved)",
  "ollama_tag": "qwen3.5:2b",
  "format": "ollama_registry",
  "license": "Apache-2.0",
  "attribution": "Publisher and model card reference",
  "digest": "sha256:<exact approved manifest digest>",
  "size_bytes": 2900000000,
  "platforms": ["linux-amd64", "windows-amd64", "darwin-arm64"],
  "source": {"type": "registry"},
  "redistribution_allowed": true
}
```

GGUF model:

```json
{
  "id": "qwen-medium-gguf",
  "display_name": "Internal Qwen 4B GGUF",
  "ollama_tag": "pcaid/qwen4b-q4",
  "format": "gguf",
  "license": "Apache-2.0",
  "attribution": "Publisher, conversion and internal distribution reference",
  "sha256": "<exact SHA-256 of the artifact>",
  "size_bytes": 3400000000,
  "context_limit": 32768,
  "platforms": ["linux-amd64", "windows-amd64", "darwin-arm64"],
  "source": {"type": "file", "path": "/srv/pcaid/models/qwen.gguf"},
  "redistribution_allowed": true
}
```

Rules enforced by the catalog validator:

- schema `1.0`, non-empty `catalog_version`, optional ISO `expires_at`;
- unique, path-safe model `id` and a safe Ollama `ollama_tag` (no `..`, no
  absolute paths, at most one namespace slash and one tag);
- non-empty `display_name`, `license` and `attribution`;
- licence values such as `unknown`, `unverified` or `tbd` are refused;
- `redistribution_allowed: false` is refused;
- registry models require an exact `sha256:<64 lowercase/uppercase hex>`
  digest; `sha256:` alone or a short value is rejected;
- GGUF models require an exact 64-character SHA-256 and a local file or HTTPS
  source;
- HTTPS sources must use `https://`;
- platform identifiers must be from the supported list.

A model may be in the catalogue but incompatible with a particular PC; the
resource preflight uses the Phase 1 estimator (RAM, usable VRAM, free disk) and
refuses installation with a reason.

### 5.6 Installation and update behavior

```sh
pcaid-model-admin status --policy /etc/pcaid/model-policy.json --json
pcaid-model-admin install --policy /etc/pcaid/model-policy.json \
  --catalog /etc/pcaid/model-catalog.json --model qwen-small
```

- Registry: Ollama's documented pull API, then the reported digest must match
  the signed catalog.
- GGUF: verify size and SHA-256, write a Modelfile with absolute `FROM`, run
  `ollama create`, verify the model appears.
- An update first creates a backup tag with `ollama cp`. If the backup cannot
  be created, the update is refused. On failure the previous tag is restored.
- No code deletes an old model automatically. Old backups remain until an
  administrator removes them explicitly.
- Installation is refused if policy disables endpoint installation or requires
  preinstallation.

Before publishing or copying a GGUF artifact, verify it locally against the
signed catalog:

```sh
pcaid-model-admin verify-artifact \
  --catalog catalog-signed.json --model qwen-medium-gguf --file model.gguf
```

This checks both the SHA-256 and the declared size. `prepare-offline` also
accepts `--policy` so the catalog signature is verified before any artifact is
packaged.

### 5.7 Offline model preparation

For a GGUF entry with an HTTPS source:

```sh
pcaid-model-admin prepare-offline \
  --catalog catalog-signed.json \
  --model qwen-medium-gguf \
  --out ./offline-qwen-medium
```

The output contains the verified artifact, a manifest with SHA-256 and catalogue
version, and a copy of the signed catalog. Copy it to the offline endpoint,
change the source to a local file in a newly signed catalog, then install. A
registry-only model cannot be exported as GGUF; use Ollama's supported pull on a
controlled machine or obtain a GGUF artifact from the publisher.

### 5.8 Licence and attribution obligations

Every catalog entry must identify a verified licence and attribution. This
project does not grant a model licence. Confirm the publisher's current terms,
redistribution rights and notices before shipping weights. The example
catalog uses placeholders and is not a legal review.

## 6. Employee experience

The GUI Models screen shows standalone or organization-managed status, catalogue
version, verification state, approved models, installed/update states, licence
and size. If policy forbids endpoint installation, the install button is
disabled and the reason is shown. If the catalog cannot be verified, diagnosis
is blocked rather than silently using an unapproved model.

The shared engine passes an allowed-tag set to model selection. The terminal
`pcaid` command also honours an active managed policy: it selects an installed
approved model, refuses unapproved tags, and fails closed if the policy or
catalog cannot be validated.

`allow_user_model_selection` controls whether an employee may pick a different
approved installed tag. The default is false.

## 7. Reports, history and retention

Phase 3 reuses the Phase 2 report store and schema:

- `~/.pcaid/reports/report-<id[:12]>.json`, schema `1.0`;
- index `~/.pcaid/reports/index.json` with only listing metadata;
- index is rebuildable and never the source of truth;
- opening a report is read-only and runs no diagnostics;
- invalid/newer-schema files are preserved with a warning;
- delete and clear require confirmation and stay inside the report folder;
- support bundles use the existing Phase 2 preview, consent, redaction, manifest
  and SHA-256 mechanism.

Retention is opt-in and explicit. A positive `report_retention_days` in the
employee's non-privileged settings does not silently delete anything; the
user/GUI must apply retention and confirm. `0` keeps indefinitely.

### 7.1 Administrator history policy (optional)

An organisation can establish a protected retention policy at
`/etc/pcaid/history-policy.json` (POSIX) or
`%PROGRAMDATA%\pcaid\history-policy.json` (Windows). Schema:

```json
{
  "schema_version": 1,
  "enabled": true,
  "retention_days": 365,
  "auto_apply": false
}
```

- The file must be a regular file, not a symlink, not group/other writable,
  and owned by root (default POSIX location) or the current user (override).
  The parent directory is checked too. Windows uses the protected ProgramData
  location and an `icacls` check.
- A missing file means "no retention policy", preserving Phase 2 behaviour.
- A present but invalid, unsafe or unreadable file fails closed: the GUI shows
  **FAILED VALIDATION** and performs no deletion.
- `auto_apply: false` (recommended default) means retention runs only when the
  user presses **Apply administrator retention** and confirms.
- `auto_apply: true` is an explicit administrator decision. The GUI applies
  that established policy once at startup and reports the number deleted.
- pcaid never deletes reports merely because a clock advanced when no policy
  authorises it. Backups remain the administrator's responsibility.

Administrators should decide whether endpoint-local report retention is
appropriate. pcaid does not upload reports and does not index them centrally.

## 8. Logging and privacy

- No telemetry, cloud inference, web dashboard or LAN-exposed Ollama.
- Ollama must be loopback (`127.0.0.1`, `localhost`, `::1`); remote hosts are
  refused.
- Session logs contain event metadata, not full tool results; strings pass
  through privacy sanitization.
- Reports exclude host name, user name, serial number, home path and obvious
  addresses.
- Support bundles redact known patterns, but redaction is not a guarantee.
  Review the preview before sharing.

## 9. Signing and release process

Use real organisation credentials only. The build scripts never fake a
certificate or print a secret.

### Debian

```sh
PCAID_DEBSIGN_KEY=<gpg-key-id> bash packaging/linux/build-deb.sh
```

Requires `dpkg-sig`. Without it the artifact is `_UNSIGNED.deb`.

### Windows MSIX

Certificate must be in the current user's certificate store; set only the
thumbprint:

```powershell
$env:PCAID_WINDOWS_CERT_THUMBPRINT = "<thumbprint>"
.\packaging\windows\build-msix.ps1 -Publisher "CN=Your Organisation"
```

The manifest publisher must match the certificate subject. No password is
accepted or printed. Without a thumbprint the artifact is `_UNSIGNED.msix`.

### macOS

```sh
PCAID_MACOS_SIGNING_IDENTITY="Developer ID Application: ..." \
PCAID_MACOS_INSTALLER_IDENTITY="Developer ID Installer: ..." \
PCAID_NOTARY_PROFILE="pcaid-notary" \
bash packaging/macos/build-pkg.sh
```

Create the notary profile once with `xcrun notarytool store-credentials`.
Artifacts are labeled `UNSIGNED` and/or `NOT NOTARIZED` when real credentials are
missing.

### Debian repository (optional)

A single `.deb` checksum is not repository authentication. To build a flat APT
repository whose metadata is signed by a real organisation key:

```sh
PCAID_APT_GPG_KEY=<key-id-or-fingerprint> \
  bash packaging/linux/build-apt-repo.sh dist/packages
```

Without `PCAID_APT_GPG_KEY` the metadata is still generated for inspection but
is labeled **UNSIGNED** and must not be added as a trusted `apt` source. The
script writes `InRelease`, `Release.gpg`, `Packages` and a `pcaid.list.example`
that uses `signed-by=`. It requires `dpkg-scanpackages` from `dpkg-dev`.

### Release integrity manifest

After building packages, generate a manifest that records each artifact's
SHA-256, size, type and signing marker:

```sh
python3 packaging/release_manifest.py --folder dist/packages
python3 packaging/release_manifest.py --folder dist/packages --require-signed
```

`--require-signed` exits non-zero if any artifact is marked UNSIGNED or not
notarized. A SHA-256 checksum is explicitly recorded as a checksum, never as a
signature. Signing status is derived only from artifact names and marker files;
verify real signatures with the platform tool.

### Verification

Every native script writes SHA-256 files. Verify signatures with the platform
tool (`dpkg-sig`, `signtool verify /pa`, `codesign`, `spctl`, `stapler`). CI
uploads unsigned artifacts for pull requests/forks; do not publish them as
release builds.

## 10. Operational checklist

- [ ] Decide standalone or managed model distribution.
- [ ] Choose Ollama version and local model source; confirm licences.
- [ ] Create the protected model policy with correct ownership/mode.
- [ ] Generate signing key offline; pin the public key in the policy.
- [ ] Build, sign and verify a catalogue on a test endpoint.
- [ ] Test fail-closed cases: bad signature, revoked key, expired catalogue,
      rollback, missing approved model, forbidden installation.
- [ ] Test offline GGUF preparation and digest mismatch refusal.
- [ ] Package and sign installers with real credentials.
- [ ] Verify uninstall/removal preserves reports, settings and Ollama cache.
- [ ] Document report retention and export consent expectations.
- [ ] Record which platforms were really validated. Do not claim Windows/macOS
      validation from a Linux build host.

## 11. Known limitations

- Windows and macOS package scripts have not been executed in this Linux
  workspace. They are workflows, not validated releases.
- Production code signing, MSIX trust, Developer ID signing and notarization
  require real credentials and were not tested here.
- The Arch PKGBUILD builds locally but is a community source path and is not
  CI-built. It excludes `__pycache__` and ships the Python sources, not the
  frozen bundles.
- Registry installation requires a real upstream digest; placeholder digests
  in examples intentionally fail. The example metadata now uses all-zero
  digest values so the build/sign/verify walkthrough can run without pretending
  an artifact was verified.
- Real GGUF import through `ollama create` and backup/restore with a live
  Ollama instance were not run in this workspace.
- Per-user report ACLs on Windows are best-effort in the current code; validate
  them on a real domain-joined or local Windows account.
- The Debian package was assembled and inspected with `dpkg-deb` on an Arch
  host; it was not installed or removed system-wide. A disposable Debian/Ubuntu
  VM should still run the install/upgrade/uninstall cycle before release.
