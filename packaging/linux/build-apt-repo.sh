#!/usr/bin/env bash
# Build a Debian/Ubuntu APT repository from built .deb packages.
#
# A standalone .deb checksum is not repository authentication. This script
# creates the flat repository metadata and signs it with a real organisation
# GPG key when one is configured:
#
#   PCAID_APT_GPG_KEY=<key-id-or-fingerprint> bash packaging/linux/build-apt-repo.sh
#
# Without a key the metadata is still generated for local inspection, but the
# repository is labeled UNSIGNED and must not be trusted by apt.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
DEB_DIR=${1:-"$ROOT/dist/packages"}
REPO=${PCAID_APT_REPO_DIR:-"$ROOT/dist/apt-repo"}
CODENAME=${PCAID_APT_CODENAME:-stable}
COMPONENT=${PCAID_APT_COMPONENT:-main}
ARCH=${PCAID_APT_ARCH:-$(dpkg --print-architecture)}
KEY=${PCAID_APT_GPG_KEY:-}
ORIGIN=${PCAID_APT_ORIGIN:-pcaid}
LABEL=${PCAID_APT_LABEL:-pcaid local troubleshooting}

if ! command -v dpkg-scanpackages >/dev/null 2>&1; then
    echo "Error: dpkg-scanpackages is required (package dpkg-dev)." >&2
    exit 1
fi
if [ ! -d "$DEB_DIR" ]; then
    echo "Error: package folder not found: $DEB_DIR" >&2
    exit 1
fi
shopt -s nullglob
DEBS=("$DEB_DIR"/*.deb)
if [ ${#DEBS[@]} -eq 0 ]; then
    echo "Error: no .deb files found in $DEB_DIR" >&2
    exit 1
fi

rm -rf "$REPO"
mkdir -p "$REPO/pool/$COMPONENT/p" \
         "$REPO/dists/$CODENAME/$COMPONENT/binary-$ARCH"
for deb in "${DEBS[@]}"; do
    cp -p "$deb" "$REPO/pool/$COMPONENT/p/"
done

(
    cd "$REPO"
    dpkg-scanpackages --arch "$ARCH" "pool/$COMPONENT" /dev/null \
        > "dists/$CODENAME/$COMPONENT/binary-$ARCH/Packages"
    gzip -9 -c "dists/$CODENAME/$COMPONENT/binary-$ARCH/Packages" \
        > "dists/$CODENAME/$COMPONENT/binary-$ARCH/Packages.gz"
)

RELEASE="$REPO/dists/$CODENAME/Release"
{
    echo "Origin: $ORIGIN"
    echo "Label: $LABEL"
    echo "Suite: $CODENAME"
    echo "Codename: $CODENAME"
    echo "Architectures: $ARCH"
    echo "Components: $COMPONENT"
    echo "Description: pcaid package repository"
    echo "Date: $(LC_ALL=C date -Ru)"
    echo "SHA256:"
    (
        cd "$REPO/dists/$CODENAME"
        find . -type f ! -name Release ! -name "Release.gpg" ! -name InRelease \
             -printf '%P\0' | sort -z | while IFS= read -r -d '' file; do
            echo " $(sha256sum "$file" | cut -d' ' -f1) $(stat -c%s "$file") $file"
        done
    )
} > "$RELEASE"

SIGNED=no
if [ -n "$KEY" ]; then
    if ! command -v gpg >/dev/null 2>&1; then
        echo "Error: PCAID_APT_GPG_KEY is set but gpg is not installed." >&2
        exit 1
    fi
    echo "Signing repository metadata with the configured key..."
    gpg --batch --yes --local-user "$KEY" --armor --detach-sign \
        -o "$REPO/dists/$CODENAME/Release.gpg" "$RELEASE"
    gpg --batch --yes --local-user "$KEY" --clearsign \
        -o "$REPO/dists/$CODENAME/InRelease" "$RELEASE"
    gpg --batch --verify "$REPO/dists/$CODENAME/Release.gpg" "$RELEASE"
    gpg --batch --verify "$REPO/dists/$CODENAME/InRelease"
    gpg --armor --export "$KEY" > "$REPO/pcaid-archive-keyring.asc"
    SIGNED=yes
else
    echo "No PCAID_APT_GPG_KEY configured; repository metadata is UNSIGNED." >&2
    cat > "$REPO/UNSIGNED-APT-REPO.txt" <<'EOF'
UNSIGNED APT REPOSITORY
No organisation signing key was configured. Do not add this repository to an
APT source list as a trusted source. Use it for layout inspection only.
EOF
    SIGNED=no
fi

cat > "$REPO/pcaid.list.example" <<EOF
# Store pcaid-archive-keyring.asc at /usr/share/keyrings/pcaid-archive-keyring.asc
# and use signed-by so the key is trusted only for this repository.
deb [signed-by=/usr/share/keyrings/pcaid-archive-keyring.asc] file://$REPO $CODENAME $COMPONENT
EOF

echo "APT repository: $REPO"
echo "Signed: $SIGNED"
if [ "$SIGNED" = no ]; then
    echo "This repository must not be presented as authenticated." >&2
fi
