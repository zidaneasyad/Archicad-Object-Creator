#!/bin/bash
# =============================================================================
# Object Creator - one-click installer / updater for macOS (no admin, no Python needed).
# Double-click to install (first time: right-click > Open). Run again any time to update.
#
#   ObjectCreator-Mac.command [ref] [--dry-run]
#     ref        GitHub branch or tag to install (default: main). Example: v2.0.0
#     --dry-run  print what would happen, change nothing
#
# Optional environment variables (mostly for testing):
#   OC_INSTALL_HOME   install folder (default ~/.objcreator)
#   OC_REF            same as the ref argument
#   OC_SOURCE_DIR     copy the app from this local folder instead of downloading from GitHub
#   OC_APP_DIR        where to put "Object Creator.app" (default ~/Applications)
#   OC_NO_PAUSE       set to 1 to not wait for Enter at the end
# =============================================================================
set -u

REPO="zidaneasyad/Archicad-Object-Creator"
REF="${OC_REF:-v2}"   # TODO: back to main when v2 merges into main
DRY=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    *) REF="$a" ;;
  esac
done

OCHOME="${OC_INSTALL_HOME:-$HOME/.objcreator}"
UVDIR="$OCHOME/uv"
UV="$UVDIR/uv"
ENVDIR="$OCHOME/env"
APPSRC="$OCHOME/app"
PYX="$ENVDIR/bin/python"
TMPDIR_OC="$OCHOME/tmp"
APPDIR="${OC_APP_DIR:-$HOME/Applications}"
BUNDLE="$APPDIR/Object Creator.app"

# keep everything uv does inside the install folder: no PATH change, easy uninstall
export UV_INSTALL_DIR="$UVDIR"
export UV_UNMANAGED_INSTALL="$UVDIR"
export UV_NO_MODIFY_PATH=1
export UV_PYTHON_INSTALL_DIR="$OCHOME/python"
export UV_CACHE_DIR="$OCHOME/cache"

pause_end() {
  if [ "${OC_NO_PAUSE:-0}" != "1" ] && [ -t 0 ]; then
    echo
    read -r -p "Press Enter to close this window. " _
  fi
}

fail() {
  echo
  echo " Something went wrong (see the messages above)."
  echo " Check your internet connection and run this installer again."
  echo " Install folder: $OCHOME"
  pause_end
  exit 1
}

echo
echo " Object Creator installer"
echo " ------------------------"
echo " Install folder : $OCHOME"
echo " Version (ref)  : $REF"
[ "$DRY" = "1" ] && echo " DRY RUN: nothing will be changed."
echo

if [ "$DRY" = "1" ]; then
  echo "[1/5] Would install uv into         $UVDIR   (skipped if present)"
  if [ -n "${OC_SOURCE_DIR:-}" ]; then
    echo "[2/5] Would copy app from           $OC_SOURCE_DIR"
  else
    echo "[2/5] Would download app from       https://github.com/$REPO/archive/$REF.zip"
  fi
  echo "      and place it in               $APPSRC"
  echo "[3/5] Would create Python 3.12 env   $ENVDIR"
  echo "[4/5] Would pip-install              $APPSRC/requirements.txt  (via uv)"
  echo "[5/5] Would create launcher          $BUNDLE"
  pause_end
  exit 0
fi

mkdir -p "$OCHOME" || fail

# ---- 1. uv (standalone, user folder, no admin)
if [ -x "$UV" ]; then
  echo "[1/5] uv already installed."
else
  echo "[1/5] Installing uv (small helper that fetches Python) ..."
  curl -LsSf https://astral.sh/uv/install.sh | sh || fail
  [ -x "$UV" ] || fail
fi

# ---- 2. app source
echo "[2/5] Getting Object Creator ($REF) ..."
rm -rf "$TMPDIR_OC"
mkdir -p "$TMPDIR_OC" || fail
if [ -n "${OC_SOURCE_DIR:-}" ]; then
  echo "      (local source: $OC_SOURCE_DIR)"
  rm -rf "$APPSRC"
  mkdir -p "$APPSRC" || fail
  (cd "$OC_SOURCE_DIR" && tar --exclude=.git --exclude=.claude --exclude=__pycache__ \
      --exclude=test_assets --exclude=.venv -cf - .) | (cd "$APPSRC" && tar -xf -) || fail
else
  curl -LfsS "https://github.com/$REPO/archive/$REF.zip" -o "$TMPDIR_OC/src.zip" || fail
  unzip -q "$TMPDIR_OC/src.zip" -d "$TMPDIR_OC/x" || fail
  top=$(find "$TMPDIR_OC/x" -mindepth 1 -maxdepth 1 -type d | head -n 1)
  [ -n "$top" ] || fail
  rm -rf "$APPSRC"
  mv "$top" "$APPSRC" || fail
fi
rm -rf "$TMPDIR_OC"
[ -d "$APPSRC/objcreator" ] || fail

# ---- 3. Python 3.12 + environment
echo "[3/5] Preparing Python 3.12 environment (downloads Python the first time) ..."
if [ ! -x "$PYX" ]; then
  "$UV" venv --python 3.12 "$ENVDIR" || fail
fi

# ---- 4. libraries
echo "[4/5] Installing libraries (several minutes the first time) ..."
"$UV" pip install --python "$PYX" -r "$APPSRC/requirements.txt" || fail

# ---- 5. launcher: ~/Applications/Object Creator.app (tiny shell app, runs the env's Python)
echo "[5/5] Creating launcher ..."
cat > "$OCHOME/run.sh" <<RUNEOF
#!/bin/bash
# Starts Object Creator (opens your browser). Log: $OCHOME/app.log
cd "$APPSRC" || exit 1
exec "$PYX" -m objcreator "\$@" >> "$OCHOME/app.log" 2>&1
RUNEOF
chmod +x "$OCHOME/run.sh"

rm -rf "$BUNDLE"
mkdir -p "$BUNDLE/Contents/MacOS" "$BUNDLE/Contents/Resources" || fail
cat > "$BUNDLE/Contents/MacOS/ObjectCreator" <<APPEOF
#!/bin/bash
exec "$OCHOME/run.sh" "\$@"
APPEOF
chmod +x "$BUNDLE/Contents/MacOS/ObjectCreator"
cat > "$BUNDLE/Contents/Info.plist" <<'PLEOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Object Creator</string>
  <key>CFBundleDisplayName</key><string>Object Creator</string>
  <key>CFBundleIdentifier</key><string>com.objectcreator.launcher</string>
  <key>CFBundleExecutable</key><string>ObjectCreator</string>
  <key>CFBundleIconFile</key><string>icon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
</dict>
</plist>
PLEOF
[ -f "$APPSRC/packaging/icon.icns" ] && cp "$APPSRC/packaging/icon.icns" "$BUNDLE/Contents/Resources/icon.icns"
# files written here are not quarantined, so Gatekeeper does not block the launcher
xattr -dr com.apple.quarantine "$BUNDLE" 2>/dev/null || true

echo
echo " Done. Open \"Object Creator\" from the Applications folder in your home folder"
echo " ($APPDIR), or find it with Spotlight. Drag it to the Dock if you like."
echo " To update later, run this installer again."
pause_end
exit 0
