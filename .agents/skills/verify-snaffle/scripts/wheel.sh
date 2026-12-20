#!/usr/bin/env bash
# Install only the locked runtime dependencies and the wheel under test.
set -euo pipefail

if [ "$#" != 2 ] || [ ! -f "$1" ] || [ ! -f "$2" ]; then
  echo "Expected one built wheel and one source archive" >&2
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

# Use the tests shipped in the source archive. Only write known paths and
# check their contents against the checkout before running them.
archive="${2##*/}"
mkdir -p "$work/tests" "$work/docs/reference"
for file in tests/{_isolation,_verify,test_init,test_guard_public_modules,test_docs}.py \
            docs/getting-started.md docs/reference/{cli,python-api}.md uv.lock; do
  tar -xOf "$2" "${archive%.tar.gz}/$file" > "$work/$file"
  cmp "$file" "$work/$file"
done
unset PYTHONPATH PYTHONHOME
(
  cd "$work"
  "$bin/python" -X dev -W error -m tests._verify discover tests
  "$bin/python" -I -m snaffle --help
  "$bin/snaffle" --help
)
"$bin/python" -I "$(dirname "$0")/record.py" "$1" "$2"
