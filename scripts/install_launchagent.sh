#!/usr/bin/env bash
set -euo pipefail

LABEL="com.tokenspring.gateway"
LEGACY_LABEL="com.wodeapp.free-model-cockpit"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
LEGACY_PLIST="$HOME/Library/LaunchAgents/${LEGACY_LABEL}.plist"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
LOG_PATH="$HOME/.tokenspring/gateway.log"
UID_NUM="$(id -u)"

if [ "${1:-}" = "uninstall" ]; then
  launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Uninstalled ${LABEL}"
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.tokenspring"

PYTHON_BIN="$(command -v python3)"
if [ -x "/usr/local/bin/python3" ]; then
  PYTHON_BIN="/usr/local/bin/python3"
elif [ -x "/opt/homebrew/bin/python3" ]; then
  PYTHON_BIN="/opt/homebrew/bin/python3"
fi

# Cleanly retire legacy wodeapp-hosted LaunchAgent if present (avoids :8789 conflict)
if [ -f "$LEGACY_PLIST" ]; then
  launchctl bootout "gui/${UID_NUM}/${LEGACY_LABEL}" 2>/dev/null || true
  rm -f "$LEGACY_PLIST"
  echo "Retired legacy LaunchAgent ${LEGACY_LABEL}"
fi

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${PROJECT_DIR}/serve.py</string>
    <string>--host</string>
    <string>127.0.0.1</string>
    <string>--port</string>
    <string>8789</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${PROJECT_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${HOME}</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>TZ</key>
    <string>Asia/Shanghai</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_PATH}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_PATH}</string>
</dict>
</plist>
EOF

launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$PLIST"
launchctl kickstart -k "gui/${UID_NUM}/${LABEL}"
echo "Installed & started ${LABEL} (${PROJECT_DIR}) -> http://127.0.0.1:8789/"
