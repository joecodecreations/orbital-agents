#!/bin/bash
# Builds "build/Orbital Browser Toggle.app" (release, menu bar only) and signs it: an "Apple Development"
# identity when the keychain has one, otherwise ad-hoc.
#
#   scripts/build.sh            (ARCHS="arm64 x86_64" for a universal app when Xcode is installed)
#
# Bundle id: <apple.bundle_prefix>.orbitalagents.browser-toggle from $ORBITAL_HOME/config.resolved.json
# (com.example when there is none). Overrides: ORBITAL_TOGGLE_BUNDLE_ID, CODESIGN_IDENTITY ("-" = ad-hoc).
set -euo pipefail
cd "$(dirname "$0")/.."
HERE="$PWD"
REPO="$(cd ../.. && pwd)"
APP_NAME="Orbital Browser Toggle"
BUILD_DIR="$HERE/build"
APP="$BUILD_DIR/$APP_NAME.app"
HOME_DIR="${ORBITAL_HOME:-$HOME/.orbital-agents}"
RESOLVED="$HOME_DIR/config.resolved.json"

PREFIX=""
if [ -f "$RESOLVED" ]; then
  PREFIX="$(plutil -extract apple.bundle_prefix raw -o - "$RESOLVED" 2>/dev/null || true)"
fi
PREFIX="${PREFIX:-com.example}"
BUNDLE_ID="${ORBITAL_TOGGLE_BUNDLE_ID:-$PREFIX.orbitalagents.browser-toggle}"
if ! [[ "$BUNDLE_ID" =~ ^[A-Za-z0-9.-]+$ ]]; then
  echo "build: bad bundle id '$BUNDLE_ID' (letters, digits, '.' and '-' only)" >&2
  exit 1
fi
VERSION="$(sed -nE 's/^__version__ = "([^"]+)".*/\1/p' "$REPO/orbital/__init__.py" | head -1)"
VERSION="${VERSION:-0.1.0}"
BUILD_NUMBER="$(date -u +%Y%m%d%H%M)"

CLI_PATH=""
for c in "$HOME/.local/bin/orbital" "$REPO/.venv/bin/orbital"; do
  if [ -x "$c" ]; then CLI_PATH="$c"; break; fi
done

ARCH_FLAGS=()
for a in ${ARCHS:-}; do ARCH_FLAGS+=(--arch "$a"); done
swift build -c release --product OrbitalBrowserToggle ${ARCH_FLAGS[@]+"${ARCH_FLAGS[@]}"}
BIN="$(swift build -c release ${ARCH_FLAGS[@]+"${ARCH_FLAGS[@]}"} --show-bin-path)"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN/OrbitalBrowserToggle" "$APP/Contents/MacOS/OrbitalBrowserToggle"
sed -e "s|__BUNDLE_ID__|$BUNDLE_ID|g" -e "s|__VERSION__|$VERSION|g" -e "s|__BUILD__|$BUILD_NUMBER|g" \
    -e "s|__ORBITAL_CLI__|$CLI_PATH|g" Resources/Info.plist.in > "$APP/Contents/Info.plist"
plutil -lint "$APP/Contents/Info.plist" >/dev/null
TRACKER_ICON="$REPO/apps/tracker/build/AppIcon.icns"
if [ -f "$TRACKER_ICON" ]; then cp "$TRACKER_ICON" "$APP/Contents/Resources/AppIcon.icns"; fi
printf 'APPL????' > "$APP/Contents/PkgInfo"

if [ -n "${CODESIGN_IDENTITY:-}" ]; then
  IDENTITY="$CODESIGN_IDENTITY"
else
  IDENTITY="$(security find-identity -v -p codesigning 2>/dev/null | grep -m1 '"Apple Development' | sed -E 's/.*"(.*)"/\1/' || true)"
fi
IDENTITY="${IDENTITY:--}"
codesign --force --sign "$IDENTITY" --timestamp=none --identifier "$BUNDLE_ID" "$APP" 2>/dev/null \
  || codesign --force --sign - --identifier "$BUNDLE_ID" "$APP"
if [ "$IDENTITY" = "-" ]; then SIGNED="ad-hoc"; else SIGNED="Apple Development identity"; fi
echo "Built: $APP"
echo "  bundle id $BUNDLE_ID, version $VERSION ($BUILD_NUMBER), $(lipo -archs "$APP/Contents/MacOS/OrbitalBrowserToggle"), signed: $SIGNED"
