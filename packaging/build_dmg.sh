#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

APP_NAME="SQL Query & Index Advisor"
DMG_NAME="SQL-Query-Index-Advisor.dmg"
PYTHON=".venv/bin/python"
PIP=".venv/bin/pip"

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
  "$PIP" install -q --upgrade pip
  "$PIP" install -q -r requirements.txt
fi

if ! "$PYTHON" -m PyInstaller --version >/dev/null 2>&1; then
  "$PIP" install -q pyinstaller
fi

rm -rf build dist/"$APP_NAME" dist/"$APP_NAME.app" dist/"$DMG_NAME"

"$PYTHON" -m PyInstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "$APP_NAME" \
  --osx-bundle-identifier "com.sqlindexadvisor.app" \
  --add-data "advisor/static:advisor/static" \
  --hidden-import "uvicorn.logging" \
  --hidden-import "uvicorn.loops" \
  --hidden-import "uvicorn.loops.auto" \
  --hidden-import "uvicorn.protocols" \
  --hidden-import "uvicorn.protocols.http" \
  --hidden-import "uvicorn.protocols.http.auto" \
  --hidden-import "uvicorn.lifespan" \
  --hidden-import "uvicorn.lifespan.on" \
  --hidden-import "psycopg_binary" \
  packaging/desktop_entry.py

STAGE="build/dmg_stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "dist/$APP_NAME.app" "$STAGE/"
ln -s /Applications "$STAGE/Applications"

hdiutil create \
  -volname "$APP_NAME" \
  -srcfolder "$STAGE" \
  -ov \
  -format UDZO \
  "dist/$DMG_NAME"

rm -rf "$STAGE"
echo "Built: dist/$DMG_NAME"
