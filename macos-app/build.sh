#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="算力泉"
BIN_NAME="TokenSpringBar"
BUNDLE_ID="${BUNDLE_ID:-com.tokenspring.menubar}"
SIGN_ID="${SIGN_ID:-}"
APP_DIR="$ROOT/dist/${APP_NAME}.app"
EXT_DIR="$(cd "$ROOT/../chrome-extension" && pwd)"
EXT_ICON="$EXT_DIR/icons/icon128.png"

rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

echo "[1/4] Building AppIcon.icns..."
ICON_TMP="$(mktemp -d)"
if python3 -c "import PIL" 2>/dev/null; then
python3 - "$ICON_TMP/icon_512.png" <<'PY'
import sys, math
from PIL import Image, ImageDraw

s = 1024
img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
pad = int(s * 0.05)
rad = int(s * 0.24)
d.rounded_rectangle([pad, pad, s - pad, s - pad], radius=rad, fill=(13, 74, 54, 255))
d.rounded_rectangle([pad, pad, s - pad, s - pad], radius=rad, outline=(94, 234, 212, 110), width=18)

cx = s * 0.5
cy_ring = s * 0.66
r1, r2 = s * 0.28, s * 0.165
d.ellipse([cx - r1, cy_ring - r1, cx + r1, cy_ring + r1], outline=(94, 234, 212, 115), width=36)
d.ellipse([cx - r2, cy_ring - r2, cx + r2, cy_ring + r2], outline=(110, 231, 183, 195), width=34)

pts = [(cx, s * 0.19)]
bot_cy = s * 0.50
drop_r = s * 0.155
for i in range(1, 21):
    t = i / 20.0
    pts.append((cx + drop_r * math.sin(t * math.pi * 0.5) ** 0.85, s * 0.19 + (bot_cy - s * 0.19) * (t ** 1.15)))
for i in range(1, 36):
    ang = (i / 36.0) * math.pi
    pts.append((cx + drop_r * math.cos(ang), bot_cy + drop_r * math.sin(ang)))
for i in range(20, 0, -1):
    t = i / 20.0
    pts.append((cx - drop_r * math.sin(t * math.pi * 0.5) ** 0.85, s * 0.19 + (bot_cy - s * 0.19) * (t ** 1.15)))
d.polygon(pts, fill=(236, 253, 245, 255))
ir = s * 0.052
d.ellipse([cx - ir, bot_cy - ir, cx + ir, bot_cy + ir], fill=(13, 74, 54, 255))
img.resize((512, 512), Image.Resampling.LANCZOS).save(sys.argv[1])
PY
elif [ -f "$EXT_ICON" ]; then
  cp "$EXT_ICON" "$ICON_TMP/icon_512.png"
  command -v sips >/dev/null 2>&1 && sips -z 512 512 "$ICON_TMP/icon_512.png" >/dev/null 2>&1 || true
fi

if command -v iconutil >/dev/null 2>&1 && command -v sips >/dev/null 2>&1; then
  ICONSET="$ICON_TMP/AppIcon.iconset"
  mkdir -p "$ICONSET"
  for sz in 16 32 64 128 256 512; do
    sips -z "$sz" "$sz" "$ICON_TMP/icon_512.png" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null 2>&1 || true
  done
  cp "$ICONSET/icon_32x32.png" "$ICONSET/icon_16x16@2x.png"
  cp "$ICONSET/icon_64x64.png" "$ICONSET/icon_32x32@2x.png"
  cp "$ICONSET/icon_256x256.png" "$ICONSET/icon_128x128@2x.png"
  cp "$ICONSET/icon_512x512.png" "$ICONSET/icon_256x256@2x.png"
  iconutil -c icns "$ICONSET" -o "$APP_DIR/Contents/Resources/AppIcon.icns" >/dev/null 2>&1 || true
fi
rm -rf "$ICON_TMP"

ARCH="${ARCH:-$(uname -m)}"
echo "[2/4] Compiling $BIN_NAME (${ARCH} SwiftUI + AppKit + WebKit)..."
swiftc -O -swift-version 5 -parse-as-library \
  -target "${ARCH}-apple-macosx14.0" \
  -framework AppKit \
  -framework SwiftUI \
  -framework Combine \
  -framework WebKit \
  "$ROOT/Sources/"*.swift \
  -o "$APP_DIR/Contents/MacOS/$BIN_NAME"

echo "[3/4] Writing Info.plist..."
cat > "$APP_DIR/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleExecutable</key>
  <string>${BIN_NAME}</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>${BUNDLE_ID}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>${APP_NAME}</string>
  <key>CFBundleDisplayName</key>
  <string>${APP_NAME}</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
  <key>LSUIElement</key>
  <true/>
  <key>TokenSpringExtensionDir</key>
  <string>${EXT_DIR}</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsArbitraryLoads</key>
    <true/>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
</dict>
</plist>
PLIST

echo "[4/4] Signing & installing /Applications/${APP_NAME}.app..."
if [ -n "$SIGN_ID" ] && security find-identity -v -p codesigning 2>/dev/null | grep -q "$SIGN_ID"; then
  codesign --force --deep --options runtime --timestamp=none --sign "$SIGN_ID" "$APP_DIR"
  echo "Signed with Developer ID ($SIGN_ID)"
else
  codesign --force --deep --sign - "$APP_DIR"
  echo "Signed ad-hoc"
fi

pkill -x "$BIN_NAME" 2>/dev/null || true
sleep 0.3
rm -rf "/Applications/${APP_NAME}.app"
cp -R "$APP_DIR" "/Applications/${APP_NAME}.app"

# Install LaunchAgent so the Menu Bar app starts cleanly and persists across logins
PLIST_PATH="$HOME/Library/LaunchAgents/${BUNDLE_ID}.plist"
cat > "$PLIST_PATH" <<LA
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${BUNDLE_ID}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Applications/${APP_NAME}.app/Contents/MacOS/${BIN_NAME}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <false/>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
</dict>
</plist>
LA

launchctl bootout "gui/$(id -u)/${BUNDLE_ID}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH" 2>/dev/null || open "/Applications/${APP_NAME}.app"
echo "DONE: /Applications/${APP_NAME}.app launched in Menu Bar!"
