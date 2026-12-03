#!/bin/sh
# Install pcaid for the current user on Linux or macOS.
#
# This does NOT need the internet: the program is pure Python, and the
# launcher points at this folder. Ollama and the model are separate downloads.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"

die() {
    echo "Error: $*" >&2
    exit 1
}

command -v python3 >/dev/null 2>&1 || die "python3 was not found. Install Python 3.12 or newer."
python3 - <<'PY' || die "Python 3.12 or newer (stable) is required."
import sys
if sys.version_info < (3, 12):
    raise SystemExit(1)
PY

mkdir -p "$BIN_DIR"
LAUNCHER="$BIN_DIR/pcaid"
cat > "$LAUNCHER" <<EOF
#!/bin/sh
PYTHONPATH="$ROOT\${PYTHONPATH:+:\$PYTHONPATH}" exec python3 -m pcaid "\$@"
EOF
chmod +x "$LAUNCHER"

echo "Installed: $LAUNCHER"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Note: $BIN_DIR is not on your PATH. Add this line to your shell profile:"
       echo "  export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac

if ! command -v ollama >/dev/null 2>&1; then
    echo
    echo "Ollama is not installed. It runs the local AI model:"
    echo "  macOS: https://ollama.com/download (or: brew install ollama)"
    echo "  Linux: curl -fsSL https://ollama.com/install.sh | sh"
    echo "Then start it with: ollama serve"
fi

echo
echo "Next:"
echo "  1. Start Ollama if it is not already running."
echo "  2. Run: pcaid --explain \"describe your problem\""
echo "     (the model is downloaded once and cached; use --unload to free memory)"
echo
echo "Tests: cd \"$ROOT\" && python3 -m unittest discover -s tests -v"
