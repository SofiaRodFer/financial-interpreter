#!/bin/zsh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PYINSTALLER="$ROOT_DIR/.venv/bin/pyinstaller"
NPM="$(command -v npm || true)"

if [[ ! -x "$PYINSTALLER" ]]; then
  echo "PyInstaller não encontrado. Execute: python -m pip install -e '.[desktop]'"
  exit 1
fi

if [[ -z "$NPM" ]]; then
  echo "Node.js/npm são necessários para compilar a interface documental. Instale Node.js e execute novamente."
  exit 1
fi

cd "$ROOT_DIR"
(cd "$ROOT_DIR/frontend" && "$NPM" ci && "$NPM" run build)
"$PYINSTALLER" \
  --noconfirm \
  --clean \
  --distpath "$ROOT_DIR/dist/macos" \
  --workpath "$ROOT_DIR/.cache/build/macos" \
  "$ROOT_DIR/packaging/financial-interpreter.spec"

echo "Aplicativo criado em: $ROOT_DIR/dist/macos/Financial Interpreter.app"
