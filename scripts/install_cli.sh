#!/usr/bin/env bash
set -euo pipefail

# Install the global `tokenspring` CLI wrapper into ~/.local/bin/tokenspring
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN_DIR="${TOKENSPRING_BIN_DIR:-$HOME/.local/bin}"
TARGET="$BIN_DIR/tokenspring"

mkdir -p "$BIN_DIR"
cat > "$TARGET" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec python3 "${ROOT}/scripts/tokenspring_cli.py" "\$@"
EOF
chmod 755 "$TARGET" "$ROOT/scripts/tokenspring_cli.py" "$ROOT/scripts/daily_review.py"

echo "[OK] Installed tokenspring CLI -> $TARGET"
if ! echo ":$PATH:" | grep -q ":$BIN_DIR:"; then
  echo "[NOTE] Add $BIN_DIR to your PATH, e.g.: export PATH=\"$BIN_DIR:\$PATH\""
fi
