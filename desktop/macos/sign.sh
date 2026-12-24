#!/usr/bin/env bash
# Signs the macOS app for distribution: every Mach-O file inside out, then the nested engine bundle, then the app,
# each with a Developer ID, the hardened runtime and a secure timestamp, as Apple's notary service requires.
#
# Usage: desktop/macos/sign.sh "Resink Catalog.app"
#
# Without APPLE_SIGNING_IDENTITY (a "Developer ID Application: ..." certificate in the keychain) it does nothing
# and exits 0: every build today is unsigned. Notarisation (xcrun notarytool) is a later, separate step.
# Tauri signs only its own executable and frameworks, not the engine's 180-odd libraries, and passes no
# --timestamp; this script does all of it, after the engine is nested and before the DMG is made.
set -euo pipefail
app=${1:?usage: sign.sh APP}
identity=${APPLE_SIGNING_IDENTITY:-}
# A test build (RESINK_ADHOC_SEAL=1) without a Developer ID is sealed ad hoc instead: the same order, no
# certificate, no Apple account, no hardened runtime, no timestamp. macOS then shows a downloaded copy as "not
# verified" (Open Anyway in System Settings) rather than "damaged". It is still not signed by a developer.
adhoc=0
if [ -z "$identity" ]; then
  if [ "${RESINK_ADHOC_SEAL:-}" != 1 ]; then
    echo "sign.sh: APPLE_SIGNING_IDENTITY is not set: nothing signed (an unsigned build)"
    exit 0
  fi
  identity=- adhoc=1
fi
here=$(cd "$(dirname "$0")" && pwd)
engine="$app/Contents/Helpers/resink-catalog-engine.app"
if [ $adhoc = 1 ]; then
  sign() { codesign --force --sign - "$@"; }
else
  sign() { codesign --force --timestamp --options runtime --sign "$identity" "$@"; }
fi

# 1. every Mach-O file of the engine, deepest first; a symbolic link is not followed (its target is signed once)
# (no file name in the engine has a newline; BSD cut has no -z)
find "$engine/Contents" -type f | awk -F/ '{ print NF "\t" $0 }' | sort -rn | cut -f2- | while IFS= read -r f; do
  if file -b "$f" | grep -q 'Mach-O'; then sign "$f"; fi
done
# 2. frameworks inside the engine (Python.framework), then the engine bundle with its entitlements
find "$engine/Contents" -type d -name '*.framework' -prune -print0 | while IFS= read -r -d '' fw; do sign "$fw"; done
sign --entitlements "$here/engine.entitlements" "$engine"
# 3. the app's own executable, then the app, which seals everything inside it
sign "$app/Contents/MacOS/resink-catalog-desktop"
sign "$app"
codesign --verify --deep --strict --verbose=2 "$app"
if [ $adhoc = 1 ]; then echo "sign.sh: sealed ad hoc (a test build, not signed by a developer)"; else echo "sign.sh: signed with $identity"; fi
