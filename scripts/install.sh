#!/usr/bin/env bash
set -euo pipefail

# TokenSpring one-command installer & launcher for macOS / Linux
# Usage: curl -fsSL https://raw.githubusercontent.com/diankourenxia/tokenspring/main/scripts/install.sh | bash

REPO_URL="${TOKENSPRING_REPO:-https://github.com/diankourenxia/tokenspring.git}"
INSTALL_DIR="${TOKENSPRING_DIR:-$HOME/.tokenspring/app}"
PORT="${TOKENSPRING_PORT:-8789}"

echo "==> Installing TokenSpring (算力泉) to ${INSTALL_DIR}..."

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 (>= 3.10) is required. Install Python or download a Rust single binary from GitHub Releases."
  exit 1
fi

PY_OK="$(python3 -c 'import sys; print(int(sys.version_info >= (3, 10)))')"
if [ "$PY_OK" != "1" ]; then
  echo "[ERROR] Python 3.10+ is required (found $(python3 --version))."
  exit 1
fi

mkdir -p "$(dirname "$INSTALL_DIR")"
if [ -d "$INSTALL_DIR/.git" ]; then
  echo "==> Updating existing checkout..."
  git -C "$INSTALL_DIR" pull --ff-only
else
  git clone --depth 1 "$REPO_URL" "$INSTALL_DIR"
fi

bash "$INSTALL_DIR/scripts/install_cli.sh"

OS="$(uname -s)"
if [ "$OS" = "Darwin" ]; then
  echo "==> Installing macOS LaunchAgent (auto-start on login)..."
  bash "$INSTALL_DIR/scripts/install_launchagent.sh"
elif [ "$OS" = "Linux" ] && command -v systemctl >/dev/null 2>&1; then
  SERVICE_DIR="$HOME/.config/systemd/user"
  mkdir -p "$SERVICE_DIR"
  cat > "$SERVICE_DIR/tokenspring.service" <<EOF
[Unit]
Description=TokenSpring Free LLM Gateway
After=network-online.target

[Service]
Type=simple
WorkingDirectory=${INSTALL_DIR}
ExecStart=$(command -v python3) ${INSTALL_DIR}/serve.py --host 127.0.0.1 --port ${PORT}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload && systemctl --user enable --now tokenspring.service || true
fi

echo ""
echo "[OK] TokenSpring is ready!"
echo "  Console : http://127.0.0.1:${PORT}/"
echo "  OpenAI  : http://127.0.0.1:${PORT}/v1"
echo "  Claude  : ANTHROPIC_BASE_URL=http://127.0.0.1:${PORT} claude --model auto:agent"
echo "  CLI     : tokenspring status"
