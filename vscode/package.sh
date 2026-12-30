#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p wheels ../build
python -m pip wheel --no-deps -w wheels ..
python -m pip download --no-deps --only-binary=:all: -d wheels pip==26.2.2
python - <<'PY'
import hashlib
from pathlib import Path
pip, = Path("wheels").glob("pip-*.whl")
app, = Path("wheels").glob("interrupt_mcp-*.whl")
if hashlib.sha256(pip.read_bytes()).hexdigest() != "fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70":
    raise SystemExit("pip wheel digest mismatch")
PY
cmp ../LICENSE LICENSE
vsce package --no-dependencies --out ../build/
