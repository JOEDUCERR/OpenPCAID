# Phase 3 packaging

The bundler is **PyInstaller**. It is a build-time dependency only. The Python
package and CLI keep working without PyInstaller and without PySide6.

## Build the frozen applications

```sh
python -m pip install ".[gui,crypto]" pyinstaller
python packaging/build.py --clean
```

Output:

| Path | Purpose |
| --- | --- |
| `dist/pcaid/` | command-line interface |
| `dist/pcaid-gui/` | optional PySide6 desktop interface |
| `dist/pcaid-model-admin/` | IT model catalog and installation tool |

`packaging/build.py` writes `dist/pcaid-<version>-UNSIGNED.txt`. These are
development bundles, not signed installers.

## Native packages

| Platform | Script | Artifact |
| --- | --- | --- |
| Ubuntu/Debian | `packaging/linux/build-deb.sh` | `.deb` |
| Ubuntu/Debian repository | `packaging/linux/build-apt-repo.sh` | signed or labeled-UNSIGNED APT metadata |
| Windows 10/11 | `packaging/windows/build-msix.ps1` | `.msix` |
| macOS | `packaging/macos/build-pkg.sh` | `.app`, `.pkg`, `.dmg` |
| Arch (community source package) | `packaging/arch/PKGBUILD` | local `makepkg` build |

The installers install pcaid only. They **do not** install Ollama, download a
model, enable a service, or delete user data. Uninstalling leaves
`~/.pcaid` reports/settings and the Ollama model cache untouched.

### Debian/Ubuntu

```sh
bash packaging/linux/build-deb.sh
sudo apt install ./dist/packages/pcaid_*_amd64*.deb
```

Signing needs a real key and `dpkg-sig`:

```sh
PCAID_DEBSIGN_KEY=<gpg-key-id> bash packaging/linux/build-deb.sh
```

Without that, the file name ends in `_UNSIGNED.deb` and a marker is written.
This is package-level signing; use your organisation's repository signing for
release distribution.

To build flat repository metadata signed with a real GPG key:

```sh
PCAID_APT_GPG_KEY=<key-id-or-fingerprint> \
  bash packaging/linux/build-apt-repo.sh dist/packages
```

Without a key the repository metadata is generated for inspection but labeled
**UNSIGNED** and must not be added as a trusted `apt` source. The script needs
`dpkg-scanpackages` from `dpkg-dev`.

### Windows MSIX

Run in PowerShell on Windows with the Windows SDK (`MakeAppx`, `SignTool`):

```powershell
python packaging\build.py
.\packaging\windows\build-msix.ps1 -Version 0.6.0 -Publisher "CN=Your Organisation"
```

Signing uses a certificate already installed in the current user's store. Set
its thumbprint; no password is accepted or printed:

```powershell
$env:PCAID_WINDOWS_CERT_THUMBPRINT = "<thumbprint>"
```

The manifest `Publisher` must exactly match the certificate subject. Without a
thumbprint the artifact is renamed `_UNSIGNED.msix`.

### macOS

Run on macOS after the frozen build:

```sh
PCAID_MACOS_SIGNING_IDENTITY="Developer ID Application: ..." \
PCAID_MACOS_INSTALLER_IDENTITY="Developer ID Installer: ..." \
PCAID_NOTARY_PROFILE="pcaid-notary" \
bash packaging/macos/build-pkg.sh
```

The notary profile is created once with `xcrun notarytool store-credentials`.
Without all real credentials the script clearly labels the output `UNSIGNED`
and/or `NOT NOTARIZED`. It never fabricates a certificate, key or successful
notarization.

### Arch

`packaging/arch/PKGBUILD` builds from a local checkout and installs source plus
launcher scripts; it is not part of the automated Phase 3 release workflow.
The package was built locally with `makepkg` and the extracted sources were
smoke-tested, but it was not installed system-wide. See
`docs/PHASE3_VALIDATION.md`.

## Verification

Each native script writes a SHA-256 file next to the artifact. Generate a
release-integrity manifest that records sizes, checksums and signing markers:

```sh
python3 packaging/release_manifest.py --folder dist/packages
python3 packaging/release_manifest.py --folder dist/packages --require-signed
```

`--require-signed` exits non-zero when an artifact is marked `UNSIGNED` or not
notarized. A checksum is not a signature. Verify a release with the
organisation's expected signature:

```sh
# Linux (only if the repository signed the package)
dpkg-sig --verify dist/packages/pcaid_*.deb

# Windows
signtool verify /pa /all pcaid_*.msix

# macOS
codesign --verify --deep --strict pcaid.app
spctl --assess --type install pcaid_*.pkg
xcrun stapler validate pcaid_*.pkg
```

## CI

`.github/workflows/phase3-packages.yml` runs the test suite and builds each
native package on its native runner. Signed and notarized release artifacts
require organisation secrets. Without secrets the workflow uploads only
artifacts whose names/markers say `UNSIGNED`; this is expected for pull
requests and forks.
