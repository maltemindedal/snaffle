#!/usr/bin/env bash
# Test the built wheel without changing the project's environment or lock.
set -euo pipefail
if [ "$#" != 2 ] || [ ! -f "$2" ]; then
  echo "Expected a resolution mode and one built wheel" >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export UV_PROJECT_ENVIRONMENT="$work/venv"
uv venv "$UV_PROJECT_ENVIRONMENT"
python="$UV_PROJECT_ENVIRONMENT/bin/python"
# Make the runtime requirements direct inputs. Resolving the wheel alone
# would treat all its requirements as transitive, even with lowest-direct.
uv pip install --python "$python" --only-binary :all: --resolution "$1" \
  -r pyproject.toml --extra speedups "$2"
uv pip install --python "$python" --only-binary :all: typing-extensions
uv pip check --python "$python"
uv pip list --python "$python"
unset PYTHONPATH PYTHONHOME
export NETRC=/dev/null
uv run --no-sync python -X dev -W error -m tests._verify discover tests
