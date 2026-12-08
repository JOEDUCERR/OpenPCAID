#!/bin/sh
# Build a signed/notarized macOS .app, .pkg and .dmg from PyInstaller output.
#
# Run on macOS after: python3 packaging/build.py
#
# Real credentials only:
#   PCAID_MACOS_SIGNING_IDENTITY       "Developer ID Application: ..."
#   PCAID_MACOS_INSTALLER_IDENTITY     "Developer ID Installer: ..."
#   PCAID_NOTARY_PROFILE               xcrun notarytool keychain profile
#
# Missing credentials produce artifacts whose names say UNSIGNED and/or a
# separate NOT-NOTARIZED marker. Nothing is faked, and no password is printed.
# The app does not install Ollama or download a model. Uninstalling it leaves
# ~/.pcaid and the Ollama model cache untouched.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
VERSION=${PCAID_VERSION:-$(python3 -c "import tomllib,pathlib;print(tomllib.loads(pathlib.Path('$ROOT/pyproject.toml').read_text())['project']['version'])")}
DIST="$ROOT/dist"
OUTDIR="$ROOT/dist/packages"
BUILD="$ROOT/build/macos"
APP="$BUILD/pcaid.app"
APP_IDENTITY=${PCAID_MACOS_SIGNING_IDENTITY:-}
PKG_IDENTITY=${PCAID_MACOS_INSTALLER_IDENTITY:-}
NOTARY_PROFILE=${PCAID_NOTARY_PROFILE:-}
mkdir -p "$OUTDIR"
rm -rf "$BUILD"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"

if [ ! -x "$DIST/pcaid-gui/pcaid-gui" ]; then
    echo "Error: dist/pcaid-gui/pcaid-gui is missing. Run: python3 packaging/build.py" >&2
    exit 1
fi
cp -R "$DIST/pcaid-gui/." "$APP/Contents/Resources/app/"
sed "s/@VERSION@/$VERSION/g" "$ROOT/packaging/macos/Info.plist.in" > "$APP/Contents/Info.plist"
cat > "$APP/Contents/MacOS/pcaid-gui" <<'EOF'
#!/bin/sh
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "$DIR/../Resources/app/pcaid-gui" "$@"
EOF
chmod 0755 "$APP/Contents/MacOS/pcaid-gui"

SIGNED=no
if [ -n "$APP_IDENTITY" ]; then
    codesign --force --deep --options runtime \
        --entitlements "$ROOT/packaging/macos/entitlements.plist" \
        --sign "$APP_IDENTITY" "$APP"
    codesign --verify --deep --strict --verbose=2 "$APP"
    spctl --assess --type execute --verbose=2 "$APP"
    SIGNED=yes
else
    echo "No Developer ID Application identity configured; .app is UNSIGNED." >&2
fi

PKG="$OUTDIR/pcaid_${VERSION}_macOS.pkg"
if [ -n "$PKG_IDENTITY" ] && [ "$SIGNED" = yes ]; then
    pkgbuild --component "$APP" --install-location /Applications \
        --identifier org.pcaid.app --version "$VERSION" "$BUILD/component.pkg"
    productsign --sign "$PKG_IDENTITY" "$BUILD/component.pkg" "$PKG"
else
    pkgbuild --component "$APP" --install-location /Applications \
        --identifier org.pcaid.app --version "$VERSION" "$BUILD/component.pkg"
    PKG="${PKG%.pkg}-UNSIGNED.pkg"
    mv "$BUILD/component.pkg" "$PKG"
    echo "No Developer ID Installer identity configured; .pkg is UNSIGNED." >&2
fi

DMGROOT="$BUILD/dmg"
mkdir -p "$DMGROOT"
cp -R "$APP" "$DMGROOT/"
ln -s /Applications "$DMGROOT/Applications"
DMG="$OUTDIR/pcaid_${VERSION}_macOS.dmg"
hdiutil create -volname "pcaid" -srcfolder "$DMGROOT" -ov -format UDZO "$DMG" >/dev/null
if [ -n "$APP_IDENTITY" ]; then
    codesign --force --sign "$APP_IDENTITY" "$DMG"
else
    UNSIGNED_DMG="${DMG%.dmg}-UNSIGNED.dmg"
    mv "$DMG" "$UNSIGNED_DMG"
    DMG="$UNSIGNED_DMG"
fi

NOTARIZED=no
PKG_NOTARIZED=no
DMG_NOTARIZED=no
if [ -n "$NOTARY_PROFILE" ]; then
    if [ "$SIGNED" = yes ] && [ -n "$PKG_IDENTITY" ]; then
        # A failed submission aborts the script because set -e is active.
        # Never mark a package notarized unless both submission and stapling
        # actually succeeded.
        xcrun notarytool submit "$PKG" --keychain-profile "$NOTARY_PROFILE" --wait
        xcrun stapler staple "$PKG"
        xcrun stapler validate "$PKG"
        PKG_NOTARIZED=yes
    else
        echo "Package notarization skipped: both a Developer ID app and installer identity are required." >&2
    fi
    if [ -n "$APP_IDENTITY" ]; then
        xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
        xcrun stapler staple "$DMG"
        xcrun stapler validate "$DMG"
        DMG_NOTARIZED=yes
    else
        echo "DMG notarization skipped: a Developer ID Application identity is required." >&2
    fi
    if [ "$PKG_NOTARIZED" = yes ] || [ "$DMG_NOTARIZED" = yes ]; then
        NOTARIZED=yes
    fi
else
    echo "No notarization keychain profile configured; artifacts are NOT NOTARIZED." >&2
fi

if [ "$SIGNED" = no ] || [ "$PKG_NOTARIZED" = no ] || [ "$DMG_NOTARIZED" = no ]; then
    cat > "$OUTDIR/UNSIGNED-NOT-NOTARIZED.txt" <<EOF
This build is not a fully signed and notarized release.
app signed:       $SIGNED
installer signed: $([ -n "$PKG_IDENTITY" ] && echo yes || echo no)
pkg notarized:    $PKG_NOTARIZED
dmg notarized:    $DMG_NOTARIZED
Do not present these artifacts as a trusted production release.
EOF
fi

(cd "$OUTDIR" && shasum -a 256 "$(basename "$PKG")" "$(basename "$DMG")" > SHA256SUMS)
echo "Created: $PKG"
echo "Created: $DMG"
echo "Signed:  $SIGNED"
echo "PKG notarized: $PKG_NOTARIZED"
echo "DMG notarized: $DMG_NOTARIZED"
