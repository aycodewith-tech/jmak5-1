#!/bin/zsh
# Jdive for macOS — build the native app bundle + the installer
#
#   ./build_mac.sh                 # dist/Jdive.app + dist/Jdive-5.0.0.dmg
#
# Output:
#   dist/Jdive.app                 native macOS app (own WKWebView window, icon,
#                                  signed with the local "Jdive Local Signing"
#                                  identity (falls back to ad-hoc), TCC usage strings)
#   dist/Jdive-5.0.0.dmg           installer: drag Jdive to Applications
#
# The bundle runs `jdive_launcher.py` → `app.main()`.  While frozen the app is
# windowed (console=False): stdout/stderr go to ~/Library/Logs/Jdive/jdive.log.
set -e
cd "$(dirname "$0")"

VERSION="5.0.1"
APP="dist/Jdive.app"
BIN="$APP/Contents/MacOS/Jdive"
DMG="dist/Jdive-${VERSION}.dmg"
LOG="$HOME/Library/Logs/Jdive/jdive.log"

echo "── 1/5  selftest (source)"
python3 app.py --selftest > /tmp/jdive_build_selftest.log 2>&1 || { tail -20 /tmp/jdive_build_selftest.log; exit 1; }
tail -1 /tmp/jdive_build_selftest.log

echo "── 2/5  PyInstaller → $APP"
rm -rf build dist
python3 -m PyInstaller --noconfirm --clean Jdive.spec > /tmp/jdive_build.log 2>&1 || { tail -30 /tmp/jdive_build.log; exit 1; }
du -sh "$APP"

# ── stable code identity ──────────────────────────────────────────────────
# TCC (Accessibility / Screen Recording) pins a grant to the app's code
# signature. An ad-hoc signature pins it to the cdhash, which changes on every
# rebuild — macOS then silently drops the permission the user already granted.
# Signing with a fixed local certificate makes the designated requirement
# "identifier + certificate root", which survives rebuilds.
SIGN_ID="Jdive Local Signing"
if security find-identity -v -p codesigning 2>/dev/null | grep -q "$SIGN_ID"; then
  codesign --force --deep -s "$SIGN_ID" --timestamp=none "$APP" >/dev/null 2>&1 \
    && echo "    signed with stable identity: $SIGN_ID"
else
  echo "    !! no '$SIGN_ID' identity found — signing ad-hoc."
  echo "       TCC grants will be LOST on the next rebuild."
  echo "       Fix once:  security import ~/jdive/signing/jdive.p12 -k ~/Library/Keychains/login.keychain-db -P jdive -A"
  echo "                  security add-trusted-cert -r trustRoot -p codeSign -k ~/Library/Keychains/login.keychain-db ~/jdive/signing/jdive_cert.pem"
  codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true
fi

echo "── 3/5  check the bundle"
test -x "$BIN" || { echo "  ✗ no executable at $BIN"; exit 1; }
file "$BIN"
plutil -lint "$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" \
                        -c "Print :CFBundleShortVersionString" \
                        -c "Print :CFBundleIconFile" \
                        -c "Print :NSMicrophoneUsageDescription" \
                        -c "Print :LSMinimumSystemVersion" \
                        "$APP/Contents/Info.plist"
codesign --verify --deep --strict "$APP" && echo "    codesign: valid ($(codesign -dv --verbose=4 "$APP" 2>&1 | sed -n 's/^Authority=//p' | head -1))"

echo "── 4/5  selftest INSIDE the frozen bundle (real HTTP, real files)"
# the windowed bundle has no stdout: the launcher writes to $LOG, so the exit
# code is the verdict — and we show the tail of the log for the record.
: > "$LOG"
set +e
"$BIN" --selftest
rc=$?
set -e
grep -E "^\[[0-9]+\]|selftest complete|Traceback|AssertionError" "$LOG" | tail -24
if [ $rc -ne 0 ]; then
  echo "  ✗ frozen selftest FAILED (exit $rc) — see $LOG"
  tail -25 "$LOG"
  exit 1
fi
echo "    frozen selftest: exit 0 — every section passed inside the .app"

echo "── 5/5  installer → $DMG"
STAGE=$(mktemp -d /tmp/jdive_dmg.XXXXXX)
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cat > "$STAGE/Read Me.txt" <<EOF
Jdive ${VERSION} — AI Agent Automation Harness
==============================================

Install
  Drag  Jdive  into the  Applications  folder on the right, then
  open it from Launchpad / Applications (or double-click it).

First launch
  Jdive opens in its own window — no Terminal, no browser tab.
  macOS may ask for Accessibility / Screen Recording / Microphone the
  first time a feature needs them.  Grant them in
  System Settings ▸ Privacy & Security.
  Your data lives in  ~/.jmak5  and is not touched by reinstalling.

Note
  The app is signed with a local "Jdive Local Signing" certificate.
  It is built on this Mac and not notarised by Apple, and the
  certificate does not exist on any other machine - so another Mac
  will not trust it.
  If you copy it through AirDrop / a download and macOS says it
  "cannot be opened", right-click the app ▸ Open once, or run:
      xattr -dr com.apple.quarantine /Applications/Jdive.app

  Permissions
  If you build Jdive yourself on this Mac, the Accessibility and
  Screen Recording grants survive rebuilds, because the same local
  certificate is used every time.
EOF
hdiutil create -volname "Jdive ${VERSION}" -srcfolder "$STAGE" -ov -format UDZO "$DMG" > /tmp/jdive_dmg.log 2>&1 \
  || { tail -10 /tmp/jdive_dmg.log; rm -rf "$STAGE"; exit 1; }
rm -rf "$STAGE"
hdiutil verify "$DMG" > /tmp/jdive_dmg_verify.log 2>&1 && echo "    dmg: verified"
du -sh "$DMG"
echo
echo "done — $APP"
echo "       $DMG"
