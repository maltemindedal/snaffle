#!/usr/bin/env bash
# Drive Snaffle the way a contributor and a CLI user do, and keep the evidence.
# Usage: verify.sh <doctor|test|cli|cleanup|all|ci|lowest-direct|highest>
set -uo pipefail

ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
RUN_ID="${VERIFY_RUN:-$(date +%Y%m%d-%H%M%S)-$$}"
ART="${VERIFY_ARTIFACTS:-/tmp/snaffle-verify/$RUN_ID}"
mkdir -p "$ART" || exit 1
ART="$(cd "$ART" && pwd -P)" || exit 1
cd "$ROOT" || exit 1

# run <name> <cmd...>: records command, stdout, stderr and exit code under $ART/<name>.*
run() {
  local name="$1"; shift
  printf '%q ' "$@" > "$ART/$name.cmd"; echo >> "$ART/$name.cmd"
  "$@" > "$ART/$name.stdout" 2> "$ART/$name.stderr"
  local rc=$?
  echo "$rc" > "$ART/$name.exit"
  echo "[$name] exit=$rc  ($ART/$name.*)"
  return "$rc"
}

expect() {
  local desc="$1" file="$2" pattern="$3"
  if grep -E -- "$pattern" "$file" >/dev/null; then echo "  PASS $desc"; else echo "  FAIL $desc (no /$pattern/ in $file)"; FAILED=1; fi
}

# gate <name> <cmd...>: one pre-PR gate step that must exit 0
gate() {
  local name="$1"; shift
  if run "$name" "$@"; then echo "  PASS $name"; else echo "  FAIL $name (see $ART/$name.stdout/.stderr)"; FAILED=1; fi
}

FAILED=0
SKIPPED=0
SERVER_PID=

doctor_common() {
  echo "artifacts: $ART"
  echo "repo: $ROOT @ $(git rev-parse --short HEAD) ($(git rev-parse --abbrev-ref HEAD))"
  command -v uv >/dev/null || { echo "  FAIL uv not on PATH (https://docs.astral.sh/uv/)"; return 1; }
  echo "  PASS uv $(uv --version | cut -d' ' -f2)"
}

result() {
  if [ "$FAILED" != 0 ]; then echo "RESULT: FAIL ($1)"; elif [ "$SKIPPED" != 0 ]; then echo "RESULT: PASS with SKIP ($1): skipped features are unverified"; else echo "RESULT: PASS ($1)"; fi
  exit "$FAILED"
}

doctor() {
  doctor_common || return 1
  run sync uv sync --locked --group dev --extra speedups || { echo "  FAIL uv sync --locked (stale uv.lock?)"; return 1; }
  echo "  PASS synced as CI does (dev group, speedups extra)"
  local pv; pv="$(uv run --no-sync python -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  if uv run --no-sync python -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then echo "  PASS python $pv >= 3.11"; else echo "  FAIL python $pv < 3.11"; return 1; fi
}

run_suite() {
  gate unittest "$@"
  if [ "$(cat "$ART/unittest.exit")" = 0 ]; then
    expect "unittest reports OK" "$ART/unittest.stderr" '^OK'
  fi
  grep -E '^Ran [0-9]+ tests' "$ART/unittest.stderr" | sed 's/^/  /'
  if grep '^SKIP ' "$ART/unittest.stderr"; then SKIPPED=1; fi
  if grep -F 'ResourceWarning' "$ART"/unittest.{stdout,stderr} >/dev/null; then
    echo "  FAIL unclosed-resource warning in test output"
    FAILED=1
  fi
}

# CI checks the changelog in a separate job with the full Git history.
test_gate() {
  gate lint uv run --no-sync ruff check .
  gate format uv run --no-sync ruff format --check .
  gate ty uv run --no-sync ty check
  run_suite uv run --no-sync python -X dev -W error -m tests._verify discover tests
  if [ "$1" != ci ]; then
    gate changelog "$ROOT/.agents/skills/verify-snaffle/scripts/changelog.sh"
  fi
  gate build uv build --out-dir "$ART/dist"
  if unzip -l "$ART"/dist/*.whl 2>/dev/null | grep -E 'snaffle/py\.typed$' >/dev/null; then echo "  PASS wheel ships snaffle/py.typed"; else echo "  FAIL wheel lacks snaffle/py.typed"; FAILED=1; fi
  gate wheel bash "$ROOT/.agents/skills/verify-snaffle/scripts/wheel.sh" "$ART"/dist/*.whl "$ART"/dist/*.tar.gz
  if grep '^SKIP ' "$ART/wheel.stderr"; then SKIPPED=1; fi
  if grep -F 'ResourceWarning' "$ART"/wheel.{stdout,stderr} >/dev/null; then
    echo "  FAIL unclosed-resource warning in test output"
    FAILED=1
  fi
}

# The real user path: `snaffle <METHOD> <url>` against a local server this run starts.
cli() {
  # Keep the proxy bypass local to the drive. A user's .netrc can also
  # replace the Authorization header that the fixture needs to check.
  local -x NO_PROXY=127.0.0.1 no_proxy=127.0.0.1 NETRC=/dev/null
  run cli-help uv run --no-sync snaffle --help
  expect "--help exits 0" "$ART/cli-help.exit" '^0$'
  expect "--help lists GET" "$ART/cli-help.stdout" 'GET \(get\) +Make a GET request'

  local www="$ART/www" port python
  mkdir -p "$www"; echo "hello-from-verify-$RUN_ID" > "$www/hello.txt"
  python="$(uv run --no-sync python -c 'import sys; print(sys.executable)')" || { FAILED=1; return 1; }
  : > "$ART/server.port"
  (cd "$www" && exec "$python" "$ROOT/.agents/skills/verify-snaffle/scripts/server.py") > "$ART/server.port" 2> "$ART/server.log" &
  SERVER_PID=$!
  trap stop_server EXIT
  for _ in $(seq 50); do [ -s "$ART/server.port" ] && break; sleep 0.1; done
  if ! read -r port < "$ART/server.port"; then
    echo "  FAIL fixture did not start (see $ART/server.log)"
    FAILED=1
    return 1
  fi

  run cli-get uv run --no-sync snaffle GET "http://127.0.0.1:$port/hello.txt"
  expect "GET exits 0" "$ART/cli-get.exit" '^0$'
  expect "GET prints Status Code: 200" "$ART/cli-get.stdout" '^Status Code: 200$'
  expect "GET prints the served body" "$ART/cli-get.stdout" "^hello-from-verify-$RUN_ID$"
  run cli-404 uv run --no-sync snaffle GET "http://127.0.0.1:$port/missing"
  expect "404 exits 1" "$ART/cli-404.exit" '^1$'
  expect "404 error printed (stdout)" "$ART/cli-404.stdout" '^Error: HTTP error occurred: 404'
  expect "server saw the GET" "$ART/server.log" '"GET /hello\.txt HTTP/1\.1" 200'
  expect "server saw the missing path" "$ART/server.log" '"GET /missing HTTP/1\.1" 404'

  run cli-post uv run --no-sync snaffle POST "http://127.0.0.1:$port/items" \
    -d '{"key":"value"}' -H 'Authorization: Bearer test-secret' -H 'X-Trace: verify' -v
  expect "POST exits 0" "$ART/cli-post.exit" '^0$'
  expect "POST prints Status Code: 201" "$ART/cli-post.stdout" '^Status Code: 201$'
  expect "POST prints the response" "$ART/cli-post.stdout" '^    "created": true$'
  expect "verbose output redacts Authorization" "$ART/cli-post.stdout" "^\[VERBOSE\] Sending POST .*'Authorization': '<redacted>'"
  expect "verbose output keeps X-Trace" "$ART/cli-post.stdout" "^\[VERBOSE\] Sending POST .*'X-Trace': 'verify'"
  grep -F 'test-secret' "$ART/cli-post.stdout" "$ART/cli-post.stderr" >/dev/null
  case $? in
    1) echo "  PASS synthetic credential absent from stdout and stderr" ;;
    0) echo "  FAIL POST leaked the synthetic credential"; FAILED=1 ;;
    *) echo "  FAIL could not inspect POST output"; FAILED=1 ;;
  esac
  expect "server accepted the JSON and both headers" "$ART/server.log" '"POST /items HTTP/1\.1" 201'
  if [ "$(grep -c '"POST ' "$ART/server.log")" != 1 ]; then
    echo "  FAIL expected exactly one POST"
    FAILED=1
  fi
  stop_server
}

stop_server() {
  # A PID left in an evidence directory may now belong to another process.
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
    SERVER_PID=
  fi
}

cleanup() {
  stop_server
  echo "cleanup done; evidence kept in $ART"
}

# Reserve the build directory before the first log is opened. Two runs
# sharing a path must never remove or overwrite each other's distributions.
case "${1:-}" in
  test|all|ci|lowest-direct|highest)
    if [ -e "$ART/build.json" ] || ! mkdir "$ART/dist"; then
      echo "  FAIL use a fresh VERIFY_ARTIFACTS directory (cannot start a build in $ART)"
      FAILED=1
      result "$1"
    fi ;;
esac

case "${1:-}" in
  doctor) doctor || FAILED=1 ;;
  lowest-direct|highest)
    gate build uv build --out-dir "$ART/dist"
    if [ "$FAILED" = 0 ]; then
      run_suite bash "$ROOT/.agents/skills/verify-snaffle/scripts/compatibility.sh" "$1" "$ART"/dist/*.whl
      cat "$ART/unittest.stdout"
    fi ;;
  test) test_gate "$1" ;;
  cli) cli ;;
  cleanup) cleanup ;;
  all|ci)
    if doctor; then
      test_gate "$1"
      cli
    else
      FAILED=1
      echo "  doctor failed: not driving this checkout"
      rmdir "$ART/dist"
    fi
    cleanup ;;
  *) sed -n '2,3p' "$0"; exit 2 ;;
esac
result "$1"
