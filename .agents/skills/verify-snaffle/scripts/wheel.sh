#!/usr/bin/env bash
# Install only the locked runtime dependencies and the wheel under test.
set -euo pipefail

if [ "$#" != 1 ] || [ ! -f "$1" ]; then
  echo "Expected one built wheel" >&2
  exit 1
fi

python="$(uv run --no-sync python -c 'import sys; print(sys.executable)')"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export UV_PROJECT_ENVIRONMENT="$work/venv"
uv sync --locked --no-dev --no-install-project --python "$python"
bin="$UV_PROJECT_ENVIRONMENT/bin"
uv pip install --python "$bin/python" --no-deps "$1"
uv pip check --python "$bin/python"

# Reuse the public API tests without putting the checkout on sys.path.
mkdir "$work/tests"
cp tests/{_isolation,test_init,test_guard_public_modules}.py "$work/tests/"
unset PYTHONPATH PYTHONHOME
cd "$work"
"$bin/python" -X dev -W error -m unittest tests.test_init tests.test_guard_public_modules
"$bin/python" -I -m snaffle --help
"$bin/snaffle" --help
