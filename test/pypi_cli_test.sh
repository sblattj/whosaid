#!/bin/bash
#
# test/pypi_cli_test.sh: the PyPI wheel ships its own `whosaid` script (#256).
#
# Before #256 the wheel had only whosaid-mcp, so `uvx --from whosaid==X whosaid ...` ran whatever
# `whosaid` came first on PATH. This builds the wheel from this checkout, installs it (no deps but
# numpy) in a temp venv, and puts an impostor `whosaid` on PATH after the venv, the way uvx orders
# them. Done-when:
#   * `whosaid --version` prints this checkout's version and never the impostor's
#   * `whosaid decisions <fixture> --json --engine local` runs the packaged module (3 decisions)
#   * a launcher-only subcommand (`whosaid live`) exits 2 and names the git install
#
# Run: bash test/pypi_cli_test.sh   (needs uv; builds offline once hatchling is cached)

set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d -t whosaid-pypi-cli)"
trap 'rm -rf -- "$TMP"' EXIT
PASS=0; FAIL=0
ok()  { echo "ok   $1"; PASS=$((PASS + 1)); }
bad() { echo "FAIL $1"; FAIL=$((FAIL + 1)); }

VERSION="$(python3 -c 'import re,sys; print(re.search(r"__version__ = \"([^\"]+)\"", open(sys.argv[1]).read()).group(1))' "$REPO/lib/__init__.py")"

uv build --quiet --wheel --out-dir "$TMP/dist" "$REPO" >"$TMP/build.log" 2>&1 || { cat "$TMP/build.log"; echo "FAIL wheel build"; exit 1; }
WHEEL="$(ls "$TMP"/dist/whosaid-*.whl 2>/dev/null | head -1)"
[ -n "$WHEEL" ] || { echo "FAIL no wheel in $TMP/dist"; exit 1; }
uv venv --quiet "$TMP/venv" >/dev/null 2>&1 || { echo "FAIL uv venv"; exit 1; }
uv pip install --quiet --python "$TMP/venv/bin/python" --no-deps "$WHEEL" >/dev/null 2>&1 \
  && uv pip install --quiet --python "$TMP/venv/bin/python" numpy >/dev/null 2>&1 \
  || { echo "FAIL installing the wheel"; exit 1; }

mkdir -p "$TMP/impostor"
printf '#!/bin/sh\necho "whosaid 0.0.0-impostor (PATH)"\n' >"$TMP/impostor/whosaid"
chmod +x "$TMP/impostor/whosaid"
RUN_PATH="$TMP/venv/bin:$TMP/impostor:/usr/bin:/bin"

out="$(cd "$TMP" && PATH="$RUN_PATH" whosaid --version 2>&1)"
if [[ "$out" == *"$VERSION"* && "$out" != *impostor* ]]; then ok "--version runs the wheel's $VERSION"
else bad "--version ran something else: $out"; fi

out="$(cd "$TMP" && PATH="$RUN_PATH" WHOSAID_SPEAKER_DB="$TMP/none.json" \
  whosaid decisions "$REPO/test/fixtures/decisions" 2026-03-02-1000 --json --engine local 2>"$TMP/dec.err")"
n="$(printf '%s' "$out" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["decisions"]))' 2>/dev/null)"
if [ "$n" = "3" ]; then ok "decisions runs the packaged module (3 decisions)"
else bad "decisions: got '${n:-no json}': ${out:0:200} $(head -c 300 "$TMP/dec.err")"; fi

out="$(cd "$TMP" && PATH="$RUN_PATH" whosaid live --help 2>&1)"; rc=$?
if [ "$rc" = "2" ] && [[ "$out" == *"git clone"* && "$out" != *impostor* ]]; then ok "a launcher-only subcommand exits 2 and names the git install"
else bad "live: rc=$rc out=${out:0:200}"; fi

echo "pypi cli: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
