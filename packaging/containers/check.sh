#!/usr/bin/env bash
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT_DIR"
docker build --target test -f packaging/containers/Dockerfile -t fi-check:test .
docker build -f packaging/containers/Dockerfile -t fi-check:runtime .
docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges \
  --network none --entrypoint python fi-check:runtime -c '
import importlib.resources as r
import os, subprocess
assert os.getuid() == 10001
assert "por" in subprocess.check_output(["tesseract", "--list-langs"], text=True)
subprocess.run(["pdftoppm", "-v"], check=True, capture_output=True)
root = r.files("financial_interpreter")
assert (root / "static/documents/index.html").is_file()
assert len(list((root / "infrastructure/postgres/finance").glob("*.sql"))) == 3
assert len(list((root / "infrastructure/postgres/documents").glob("*.sql"))) == 8
print("Runtime non-root, Portuguese OCR, Poppler, UI and migrations verified")
'
