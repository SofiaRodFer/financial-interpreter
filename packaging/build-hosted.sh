#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON="$ROOT_DIR/.venv/bin/python"
STAGING_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGING_DIR"' EXIT
mkdir -p "$ROOT_DIR/dist/linux" "$STAGING_DIR/source" "$STAGING_DIR/payload"
npm --prefix "$ROOT_DIR/frontend" run build
"$PYTHON" - "$ROOT_DIR" "$STAGING_DIR/source" <<'PYTHON'
import shutil
import sys
from pathlib import Path
root, destination = map(Path, sys.argv[1:])
shutil.copytree(root / 'src', destination / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.egg-info'))
for name in ('pyproject.toml', 'README.md'):
    shutil.copy2(root / name, destination / name)
PYTHON
"$PYTHON" -m pip wheel --no-deps --no-build-isolation --wheel-dir "$STAGING_DIR/payload" "$STAGING_DIR/source"
cp "$ROOT_DIR/packaging/linux/financial-interpreter@.service" "$STAGING_DIR/payload/"
cp "$ROOT_DIR/packaging/linux/runtime.env.example" "$STAGING_DIR/payload/"
if [[ -n "${1:-}" ]]; then
  "$PYTHON" - "$1" "$STAGING_DIR/payload/supabase-ca.crt" <<'PY'
import ssl
import sys
from pathlib import Path
source, destination = map(Path, sys.argv[1:])
text = source.read_text()
if 'PRIVATE' in text:
    raise SystemExit('Expected a public CA certificate')
ssl.PEM_cert_to_DER_cert(text)
destination.write_text(text)
PY
fi
# Allowlisted payload: no source checkout, credentials, local databases or browser profile.
COPYFILE_DISABLE=1 tar -czf "$ROOT_DIR/dist/linux/financial-interpreter-runtime.tar.gz" -C "$STAGING_DIR/payload" .
"$PYTHON" - "$ROOT_DIR/dist/linux/financial-interpreter-runtime.tar.gz" <<'PY'
import hashlib
import sys
from pathlib import Path
p = Path(sys.argv[1])
p.with_suffix(p.suffix + '.sha256').write_text(hashlib.sha256(p.read_bytes()).hexdigest() + '  ' + p.name + '\n')
print('Hosted artifact: ' + str(p))
PY
