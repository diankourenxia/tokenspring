#!/usr/bin/env bash
set -euo pipefail

# Package TokenSpring native cross-platform desktop apps via NSH (macOS AppKit + Windows Win32 + Web)
# Usage:
#   bash nsh-app/package.sh            # check + test + package macOS & Windows
#   bash nsh-app/package.sh macos      # macOS .app only
#   bash nsh-app/package.sh windows    # Windows .exe + .zip only
#   bash nsh-app/package.sh web        # Web static bundle only

ROOT="$(cd "$(dirname "$0")" && pwd)"
TARGET="${1:-all}"
OUT_DIR="$ROOT/dist"

cd "$ROOT"

echo "[1/3] Type-checking & running headless NSH tests..."
nsh check .
nsh test .

mkdir -p "$OUT_DIR"

pkg_macos() {
  echo "[macos] Packaging native AppKit 算力泉.app..."
  nsh package . --target macos --sign - --icon "$ROOT/icon.svg" -o "$OUT_DIR/macos"
  ls -lh "$OUT_DIR/macos"
}

pkg_windows() {
  echo "[windows] Packaging native Win32 算力泉.exe + .zip..."
  nsh package . --target windows --icon "$ROOT/icon.svg" -o "$OUT_DIR/windows"
  ls -lh "$OUT_DIR/windows"
}

pkg_web() {
  echo "[web] Packaging static web bundle..."
  nsh package . --target web --icon "$ROOT/icon.svg" -o "$OUT_DIR/web"
  ls -lh "$OUT_DIR/web"
}

echo "[2/3] Packaging target(s): $TARGET"
case "$TARGET" in
  macos)   pkg_macos ;;
  windows) pkg_windows ;;
  web)     pkg_web ;;
  all)
    pkg_macos
    pkg_windows
    ;;
  *)
    echo "Unknown target: $TARGET (expected: all | macos | windows | web)" >&2
    exit 1
    ;;
esac

echo "[3/3] Done! Artifacts written to: $OUT_DIR"
