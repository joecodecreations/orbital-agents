#!/bin/bash
# Installs the menu bar toggle into ~/Applications and starts it at login (LaunchAgent
# io.orbitalagents.browser-toggle, through `orbital services install browser-toggle`).
#
#   scripts/install.sh              build, then install
#   scripts/install.sh --no-build   install build/ as it is (e.g. an app copied from another Mac)
set -euo pipefail
cd "$(dirname "$0")/.."
HERE="$PWD"
REPO="$(cd ../.. && pwd)"
APP_NAME="Orbital Browser Toggle"
if [ "${1:-}" != "--no-build" ]; then scripts/build.sh; fi
SRC="$HERE/build/$APP_NAME.app"
[ -d "$SRC" ] || { echo "install: $SRC is missing; run scripts/build.sh" >&2; exit 1; }
DEST_DIR="$HOME/Applications"
mkdir -p "$DEST_DIR"
DEST="$DEST_DIR/$APP_NAME.app"
# Stop a running copy so the new one replaces it.
pkill -x OrbitalBrowserToggle 2>/dev/null || true
rm -rf "$DEST"
ditto "$SRC" "$DEST"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
echo "Installed: $DEST"
ORBITAL="$HOME/.local/bin/orbital"
[ -x "$ORBITAL" ] || ORBITAL="$REPO/.venv/bin/orbital"
if [ -x "$ORBITAL" ]; then
  "$ORBITAL" services install browser-toggle
else
  echo "orbital is not installed here; open the app yourself: open \"$DEST\""
  open "$DEST"
fi
