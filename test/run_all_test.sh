#!/bin/bash
# Offline tests for test/run_all.sh's test-dependency read and guard.
#
# Each case runs a copy of run_all.sh in a sandbox repo (its REPO is the copy's parent dir) with
# one dummy suite, a filter that picks only that suite, and a `uv` shim first on PATH. The shim
# logs every call, arguments joined by |; it hands the pyproject read to the real uv and answers suite runs with exit 0,
# so no real suite ever runs from here and run_all never recurses into this file.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REAL_UV="$(command -v uv)" || { echo "FAIL: uv not on PATH" >&2; exit 1; }
TMP="$(mktemp -d)"; PASS=0; FAILED=0
cleanup() { [ "$FAILED" = 0 ] && rm -rf "${TMP:?}" || echo "kept $TMP" >&2; }
trap cleanup EXIT
fail() { FAILED=1; echo "FAIL: $1" >&2; exit 1; }
eq() { [ "$1" = "$2" ] && PASS=$((PASS+1)) || fail "$3: expected [$2], got [$1]"; }
has() { grep -qF -- "$1" "$2" && PASS=$((PASS+1)) || fail "$3 (no [$1] in $2)"; }
hasnt() { grep -qF -- "$1" "$2" && fail "$3 ([$1] in $2)" || PASS=$((PASS+1)); }

# make_case <name> <pyproject-source>: sandbox repo with run_all.sh, the given pyproject.toml, one
# dummy suite and a bin dir holding the uv shim.
make_case() {
  CASE="$TMP/$1"
  mkdir -p "$CASE/repo/test" "$CASE/bin"
  cp "$ROOT/test/run_all.sh" "$CASE/repo/test/run_all.sh"
  cp "$2" "$CASE/repo/pyproject.toml"
  echo 'print("dummy")' > "$CASE/repo/test/zz_dummy_suite_test.py"
  cat > "$CASE/bin/uv" <<EOF
#!/bin/bash
(IFS='|'; printf '%s\n' "\$*") >> "$CASE/uv.log"
case " \$* " in *" -c "*) exec "$REAL_UV" "\$@" ;; esac
exit 0
EOF
  chmod +x "$CASE/bin/uv"
  : > "$CASE/uv.log"
}

# old_python3 <case>: a python3 (and python) before 3.11, as far as the read can tell: no tomllib.
old_python3() {
  local p
  for p in python3 python; do
    cat > "$CASE/bin/$p" <<'EOF'
#!/bin/sh
echo "ModuleNotFoundError: No module named 'tomllib'" >&2
exit 1
EOF
    chmod +x "$CASE/bin/$p"
  done
}

run_case() {
  set +e
  PATH="$CASE/bin:$PATH" WHOSAID_TEST_LOGS="$CASE/logs" \
    bash "$CASE/repo/test/run_all.sh" zz_dummy_suite >"$CASE/out" 2>"$CASE/err"
  RC=$?
  set -e
}

# 1. No test dependency read (pyproject has no [dependency-groups] test): stop with exit 2 and a
#    clear message, and run no suite.
cat > "$TMP/no-group.toml" <<'EOF'
[project]
name = "sandbox"
version = "0.0.0"
requires-python = ">=3.11"
EOF
make_case no_group "$TMP/no-group.toml"
run_case
eq "$RC" 2 "no test group: exit code"
has "run_all: no test dependencies read from pyproject.toml" "$CASE/err" "no test group: message"
hasnt "zz_dummy_suite_test.py" "$CASE/uv.log" "no test group: no suite ran"

# 2. An empty test group is the same as none.
cat > "$TMP/empty-group.toml" <<'EOF'
[project]
name = "sandbox"
version = "0.0.0"
requires-python = ">=3.11"

[dependency-groups]
test = []
EOF
make_case empty_group "$TMP/empty-group.toml"
run_case
eq "$RC" 2 "empty test group: exit code"
has "run_all: no test dependencies read from pyproject.toml" "$CASE/err" "empty test group: message"

# Cases 3 and 4 use a fixed group, not the repo's own, so a dependency bump can't break them.
cat > "$TMP/deps.toml" <<'EOF'
[project]
name = "sandbox"
version = "0.0.0"
requires-python = ">=3.11"

[dependency-groups]
test = ["alpha>=1.2", "beta[cli]>=2,<3", "gamma>=12"]
EOF

# 3. The first python3 on PATH has no tomllib: the deps are still read (through uv's python) and
#    every suite gets them.
make_case old_python3 "$TMP/deps.toml"
old_python3
run_case
eq "$RC" 0 "old python3: exit code ($(cat "$CASE/err"))"
has "PASS  zz_dummy_suite_test.py" "$CASE/out" "old python3: suite line"
has "--with|alpha>=1.2|--with|beta[cli]>=2,<3|--with|gamma>=12|python|test/zz_dummy_suite_test.py" \
  "$CASE/uv.log" "old python3: suite ran with every test dep"

# 4. Normal case, real python3: the suite gets the deps, in pyproject order.
make_case normal "$TMP/deps.toml"
run_case
eq "$RC" 0 "normal: exit code ($(cat "$CASE/err"))"
has "--with|alpha>=1.2|--with|beta[cli]>=2,<3|--with|gamma>=12|python|test/zz_dummy_suite_test.py" \
  "$CASE/uv.log" "normal: suite ran with every test dep"

echo "run_all_test: $PASS checks passed"
