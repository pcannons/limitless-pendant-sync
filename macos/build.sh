#!/bin/bash
# Builds Pendant.app (macOS menu bar app + optional Mac audio recorder) and installs to /Applications.
# Pass --no-install to build macos/build/Pendant.app without touching /Applications.
# Pass --replace to overwrite a Pendant.app in /Applications that was not built from this project.
# Set SIGN_IDENTITY="..." to choose a signing certificate, or SIGN_IDENTITY=- for ad-hoc signing.
set -euo pipefail
cd "$(dirname "$0")"

INSTALL=1
REPLACE=0
for arg in "$@"; do
    case "$arg" in
        --no-install) INSTALL=0 ;;
        --replace) REPLACE=1 ;;
        *) echo "Usage: ./macos/build.sh [--no-install] [--replace]" >&2; exit 2 ;;
    esac
done

REPO_ROOT="$(cd .. && pwd)"
swift build -c release
BIN="$(swift build -c release --show-bin-path)/Pendant"
APP="$PWD/build/Pendant.app"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/Pendant"
cp Info.plist "$APP/Contents/Info.plist"
cp AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

# Record the repository location: Pendant.app starts the journal server from mac/ and keeps Mac recordings in mac/data/mac.
plutil -replace PendantRepoDir -string "$REPO_ROOT" "$APP/Contents/Info.plist"

if [[ -n "${SIGN_IDENTITY:-}" ]]; then
    IDENTITY="$SIGN_IDENTITY"
else
    IDENTITIES=()
    while IFS= read -r line; do
        [[ -n "$line" ]] && IDENTITIES+=("$line")
    done < <(security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/Developer ID Application|Apple Development/{print $2}' || true)
    if [[ "${#IDENTITIES[@]}" -eq 1 ]]; then
        IDENTITY="${IDENTITIES[0]}"
    elif [[ "${#IDENTITIES[@]}" -gt 1 ]]; then
        IDENTITY="-"
        echo "Multiple signing identities found in your keychain; signing ad hoc so the wrong certificate is not used automatically." >&2
        echo "To sign with a specific certificate (so macOS keeps audio permissions across rebuilds), rerun with:" >&2
        printf '  SIGN_IDENTITY="%s" ./macos/build.sh\n' "${IDENTITIES[@]}" >&2
    else
        IDENTITY="-"
    fi
fi

if [[ -n "$IDENTITY" && "$IDENTITY" != "-" ]]; then
    codesign --force --options runtime --entitlements Pendant.entitlements --sign "$IDENTITY" "$APP"
    SIGN_LABEL="$IDENTITY"
else
    codesign --force --entitlements Pendant.entitlements --sign - "$APP"
    SIGN_LABEL="ad hoc"
fi

if [[ "$INSTALL" == 1 ]]; then
    OURS="$(plutil -extract CFBundleIdentifier raw "$APP/Contents/Info.plist")"
    THEIRS="$(plutil -extract CFBundleIdentifier raw "/Applications/Pendant.app/Contents/Info.plist" 2>/dev/null || true)"
    if [[ -e "/Applications/Pendant.app" && "$THEIRS" != "$OURS" && "$REPLACE" != 1 ]]; then
        echo "A different Pendant.app is already in /Applications (${THEIRS:-unknown app}), so it was left alone." >&2
        echo "The new build is at $APP. Move the other app away, or rerun with --replace to overwrite it." >&2
        exit 1
    fi
    if pkill -x Pendant 2>/dev/null; then
        for _ in 1 2 3 4 5 6 7 8 9 10; do
            pgrep -x Pendant >/dev/null || break
            sleep 0.2
        done
    fi
    rm -rf "/Applications/Pendant.app"
    cp -R "$APP" "/Applications/Pendant.app"
    echo "Installed /Applications/Pendant.app (signed: $SIGN_LABEL)"
else
    echo "Built $APP (signed: $SIGN_LABEL)"
fi
