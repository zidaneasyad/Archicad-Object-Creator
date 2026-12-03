#!/usr/bin/env bash
# Build dist/ObjectCreator.app (one-folder bundle) with ad-hoc codesign. Run on macOS (arm64).
# TODO(notarisation): needs an Apple Developer ID. Replace "-" in the codesign line with
#   "Developer ID Application: NAME (TEAMID)", then:
#     xcrun notarytool submit ObjectCreator.zip --apple-id ... --team-id ... --password <app-specific> --wait
#     xcrun stapler staple dist/ObjectCreator.app
#   Keep credentials in CI secrets / keychain, never in the repo.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
[ -x .venv/bin/python ] && PY=.venv/bin/python
"$PY" -c "import PyInstaller" 2>/dev/null || "$PY" -m pip install -r requirements-dev.txt
rm -rf dist/ObjectCreator dist/ObjectCreator.app
"$PY" -m PyInstaller packaging/ObjectCreator.spec --noconfirm --distpath dist --workpath build/pyi
APP=dist/ObjectCreator.app
[ -d "$APP" ] || { echo "app not produced"; exit 1; }
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP" && echo "ad-hoc signature OK"
du -sh "$APP"
echo "Launch: open $APP  (starts the local server and opens the browser)"
echo "Self-test: $APP/Contents/MacOS/ObjectCreator --selftest"
