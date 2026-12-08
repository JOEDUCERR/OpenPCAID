#!/bin/sh
# Build a Debian/Ubuntu .deb from PyInstaller output.
#
# The package installs only pcaid. It does not install Ollama, does not download
# a model, and does not touch any user's ~/.pcaid data on install or removal.
#
# Signing uses a real key only:
#   PCAID_DEBSIGN_KEY=<gpg-key-id>   dpkg-sig must be installed
# Without it the artifact name and a marker file say UNSIGNED.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
VERSION=${PCAID_VERSION:-$(python3 -c "import tomllib,pathlib;print(tomllib.loads(pathlib.Path('$ROOT/pyproject.toml').read_text())['project']['version'])")}
ARCH=$(dpkg --print-architecture)
DIST="$ROOT/dist"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/pcaid-deb.XXXXXX")
trap 'rm -rf "$WORK"' EXIT INT TERM
PKG="$WORK/pcaid"
OUTDIR="$ROOT/dist/packages"
mkdir -p "$OUTDIR"

for app in pcaid pcaid-gui pcaid-model-admin; do
    if [ ! -x "$DIST/$app/$app" ]; then
        echo "Error: dist/$app/$app is missing. Run: python3 packaging/build.py" >&2
        exit 1
    fi
done

mkdir -p "$PKG/DEBIAN" "$PKG/opt/pcaid" "$PKG/usr/bin" \
         "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/scalable/apps" \
         "$PKG/usr/share/doc/pcaid"
cp -R "$DIST/pcaid" "$PKG/opt/pcaid/cli"
cp -R "$DIST/pcaid-gui" "$PKG/opt/pcaid/gui"
cp -R "$DIST/pcaid-model-admin" "$PKG/opt/pcaid/model-admin"
cp "$ROOT/packaging/linux/pcaid.desktop" "$PKG/usr/share/applications/pcaid.desktop"
cp "$ROOT/packaging/icons/pcaid.svg" "$PKG/usr/share/icons/hicolor/scalable/apps/pcaid.svg"
cp "$ROOT/README.md" "$PKG/usr/share/doc/pcaid/README.md"
[ -f "$ROOT/docs/PHASE3_USER_GUIDE.md" ] && \
    cp "$ROOT/docs/PHASE3_USER_GUIDE.md" "$PKG/usr/share/doc/pcaid/USER_GUIDE.md"

make_wrapper() {
    name=$1
    target=$2
    printf '%s\n' '#!/bin/sh' "exec /opt/pcaid/$target \"\$@\"" > "$PKG/usr/bin/$name"
    chmod 0755 "$PKG/usr/bin/$name"
}
make_wrapper pcaid cli/pcaid
make_wrapper pcaid-gui gui/pcaid-gui
make_wrapper pcaid-model-admin model-admin/pcaid-model-admin

cat > "$PKG/DEBIAN/control" <<EOF
Package: pcaid
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Maintainer: pcaid project <pcaid@example.invalid>
Installed-Size: $(du -sk "$PKG/opt/pcaid" | cut -f1)
Depends: libc6, libstdc++6, libgl1, libegl1, libxcb-cursor0, libxkbcommon-x11-0, libdbus-1-3, libfontconfig1, libfreetype6
Recommends: ollama
Description: Local, private PC troubleshooting with a local AI model
 pcaid runs diagnostic checks on this computer and explains them with a
 local model. The desktop and command-line interfaces are included.
 .
 This package does not install Ollama and does not download models. User
 reports, settings and Ollama caches are preserved when the package is removed.
EOF

cat > "$PKG/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
# This script only inspects the environment. It never installs Ollama, never
# downloads a model, never starts a service and never elevates.
if ! command -v ollama >/dev/null 2>&1; then
    echo "pcaid: Ollama is not installed. pcaid does not install it automatically."
    echo "pcaid: Install Ollama from https://ollama.com/download, then start it."
else
    OLLAMA_VERSION=$(ollama --version 2>/dev/null || true)
    echo "pcaid: Ollama detected ${OLLAMA_VERSION:-(version not reported)}"
    if command -v systemctl >/dev/null 2>&1; then
        if ! systemctl is-active --quiet ollama 2>/dev/null; then
            echo "pcaid: The Ollama service is not active. Start it before launching pcaid."
        fi
    elif ! pgrep -x ollama >/dev/null 2>&1; then
        echo "pcaid: The Ollama service does not appear to be running."
    fi
fi
if [ -d /home ]; then
    echo "pcaid: Existing reports and settings under user profiles are preserved."
fi
exit 0
EOF
chmod 0755 "$PKG/DEBIAN/postinst"

cat > "$PKG/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
# Removing pcaid never deletes ~/.pcaid reports/settings or the Ollama model cache.
exit 0
EOF
chmod 0755 "$PKG/DEBIAN/postrm"

find "$PKG" -type d -exec chmod 0755 {} +
find "$PKG" -type f -exec chmod 0644 {} +
chmod 0755 "$PKG/usr/bin/pcaid" "$PKG/usr/bin/pcaid-gui" "$PKG/usr/bin/pcaid-model-admin"
chmod 0755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"
chmod 0755 "$PKG/opt/pcaid/cli/pcaid" "$PKG/opt/pcaid/gui/pcaid-gui" \
            "$PKG/opt/pcaid/model-admin/pcaid-model-admin"

DEB="$OUTDIR/pcaid_${VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$PKG" "$DEB" >/dev/null

if [ -n "${PCAID_DEBSIGN_KEY:-}" ] && command -v dpkg-sig >/dev/null 2>&1; then
    dpkg-sig --sign builder -k "$PCAID_DEBSIGN_KEY" "$DEB"
    echo "Signed .deb with the configured real key."
    SIGNED=yes
else
    mv "$DEB" "${DEB%.deb}_UNSIGNED.deb"
    DEB="${DEB%.deb}_UNSIGNED.deb"
    cat > "${DEB}.UNSIGNED.txt" <<'EOF'
UNSIGNED DEVELOPMENT PACKAGE
No Debian signing key was configured, or dpkg-sig was unavailable.
This package is not a signed release artifact.
EOF
    SIGNED=no
    echo "No signing key configured; artifact is labeled UNSIGNED." >&2
fi

(cd "$OUTDIR" && sha256sum "$(basename "$DEB")" > "$(basename "$DEB").sha256")
if command -v python3 >/dev/null 2>&1; then
    python3 "$ROOT/packaging/release_manifest.py" --folder "$OUTDIR" >/dev/null || true
fi
echo "Created: $DEB"
echo "Signed:  $SIGNED"
