#!/bin/bash
#
# test/cli_test.sh: offline test for the launcher's workspace-search surface
# (GitHub issue #14): `whosaid index | search | context | graph | wiki | watch |
# memos`, plus the `--index` / `--engine` additions to ingest and roll-up.
#
# Sections 1-3 need nothing but bash and the launcher: help text, usage hints,
# and the -h/--help paths. Section 4 is an end-to-end run over a synthetic
# two-meeting workspace (placeholder speakers, hand-written transcripts in
# the real diarizer format) and only runs when lib/search.py and lib/graph.py
# both exist; otherwise it prints a SKIP line and the test still passes.
# Section 5 pushes a stub ingest through `--index` and needs ffmpeg/ffprobe
# for the 1s fixture (SKIP without them). No models, no network: the index is
# built with --no-embed so Ollama is never contacted.
# Section 6 exercises the doctor summarizer-engine lines (GitHub issue #46)
# with fake claude binaries in the temp dir — no real `claude` is resolved,
# nothing touches the network.
#
# macOS/BSD only: BSD grep/awk, bash 3.2 (no associative arrays, no bash-4-isms).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_PATH="$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
WHOSAID="$REPO/whosaid"
SEARCH_PY="$REPO/lib/search.py"
GRAPH_PY="$REPO/lib/graph.py"

PASS=0
TEST_FAILED=0
TMP="$(mktemp -d)"

# Hermetic roll-up: the corpus dedupe would ask a live Ollama on 127.0.0.1:11434
# for embeddings if one answered. Point it at a port nobody listens on so the
# fold results below never depend on a local model.
export WHOSAID_OLLAMA="http://127.0.0.1:9"
unset WHOSAID_EMBED_FAKE

cleanup() {
  if [ "$TEST_FAILED" -eq 0 ]; then
    rm -rf "$TMP"
  else
    echo "" >&2
    echo "FAIL: $PASS check(s) passed before the failure; leaving temp dir for inspection: $TMP" >&2
  fi
}
trap cleanup EXIT

fail() {
  TEST_FAILED=1
  echo "" >&2
  echo "FAIL: $1" >&2
  exit 1
}

assert_eq() {  # assert_eq <actual> <expected> <what>
  if [ "$1" = "$2" ]; then
    PASS=$((PASS + 1))
  else
    fail "$3: expected [$2], got [$1]"
  fi
}

assert_ne() {  # assert_ne <actual> <unexpected> <what>
  if [ "$1" != "$2" ]; then
    PASS=$((PASS + 1))
  else
    fail "$3: expected anything but [$2], got [$1]"
  fi
}

assert_text() {  # assert_text <ERE-pattern> <text> <what>
  # not grep -q: it exits at the first match, printf then dies of SIGPIPE on a
  # text larger than the pipe buffer (whosaid help), and pipefail flips the result
  if printf '%s\n' "$2" | grep -E -- "$1" >/dev/null; then
    PASS=$((PASS + 1))
  else
    fail "$3: pattern [$1] not found in text: [$2]"
  fi
}

assert_not_text() {  # assert_not_text <ERE-pattern> <text> <what>
  # not grep -q: it exits at the first match, printf then dies of SIGPIPE on a
  # text larger than the pipe buffer (whosaid help), and pipefail flips the result
  if printf '%s\n' "$2" | grep -E -- "$1" >/dev/null; then
    fail "$3: pattern [$1] unexpectedly found in text: [$2]"
  else
    PASS=$((PASS + 1))
  fi
}

assert_file() {  # assert_file <path> <what>
  if [ -s "$1" ]; then
    PASS=$((PASS + 1))
  else
    fail "$2: missing or empty: $1"
  fi
}

# run_w <args...>: run the launcher; leaves rc in RC and combined output in
# OUT (never trips set -e). Every command here is expected to be offline.
run_w() {
  set +e
  OUT="$("$WHOSAID" "$@" 2>&1)"
  RC=$?
  set -e
}

echo "== whosaid cli_test: temp dir $TMP =="

# ---------------------------------------------------------------------------
# 0. Static checks.
# ---------------------------------------------------------------------------
[ -f "$WHOSAID" ] || fail "launcher missing: $WHOSAID"
bash -n "$WHOSAID" || fail "bash -n failed on whosaid"
PASS=$((PASS + 1))
bash -n "$SCRIPT_PATH" || fail "bash -n failed on test/cli_test.sh"
PASS=$((PASS + 1))

# The production launcher must select a user-local tool before system prefixes.
# A separate HOME/PATH is the paired control for the host's installed tools and
# does not write to the user's tool directories.
touch "$TMP/no-tools.wav"
mkdir -p "$TMP/no-tools-home/.local/bin"
cat > "$TMP/no-tools-home/.local/bin/uv" <<'EOF'
#!/bin/bash
echo "synthetic user-local uv: invalid peer certificate: UnknownIssuer" >&2
exit 7
EOF
chmod +x "$TMP/no-tools-home/.local/bin/uv"
# Stub ffmpeg/ffprobe in the fake HOME so the launcher reaches uv on hosts whose
# real ffmpeg lives only under a user prefix ($HOME/homebrew, ~/.local/bin).
for t in ffmpeg ffprobe; do printf '#!/bin/bash\nexit 0\n' > "$TMP/no-tools-home/.local/bin/$t"; done
chmod +x "$TMP/no-tools-home/.local/bin/ffmpeg" "$TMP/no-tools-home/.local/bin/ffprobe"
set +e
OUT="$(HOME="$TMP/no-tools-home" PATH="/usr/bin:/bin" "$WHOSAID" "$TMP/no-tools.wav" 2>&1)"
RC=$?
set -e
assert_eq "$RC" 7 "transcribe retains a user-local uv failure exit code"
assert_text "synthetic user-local uv" "$OUT" "transcribe discovers uv from ~/.local/bin before system prefixes"
assert_text "TLS certificate verification failed" "$OUT" "certificate-shaped uv failures receive targeted remediation"
assert_text "UV_SYSTEM_CERTS=1" "$OUT" "TLS remediation names the system-trust setting"

# Vary only PATH: an explicit caller-selected tool must win over automatic
# prefix discovery while the same local fallback remains present.
mkdir -p "$TMP/custom-tools"
cat > "$TMP/custom-tools/uv" <<'EOF'
#!/bin/bash
echo "explicit PATH uv selected" >&2
exit 8
EOF
chmod +x "$TMP/custom-tools/uv"
set +e
OUT="$(HOME="$TMP/no-tools-home" PATH="$TMP/custom-tools:/usr/bin:/bin" "$WHOSAID" "$TMP/no-tools.wav" 2>&1)"
RC=$?
set -e
assert_eq "$RC" 8 "explicit PATH tool selection survives launcher setup"
assert_text "explicit PATH uv selected" "$OUT" "caller PATH precedes discovered prefixes"

# ---------------------------------------------------------------------------
# 1. `whosaid help` names every new command, flag, and env var.
# ---------------------------------------------------------------------------
echo "-- help --"

run_w help
assert_eq "$RC" 0 "'whosaid help' exits 0"
for token in \
  'whosaid index <ws>' \
  'whosaid search <ws>' \
  'whosaid context <ws>' \
  'whosaid graph <ws>' \
  'whosaid wiki <ws>' \
  'whosaid watch run\|install\|uninstall\|status\|menubar' \
  'whosaid memos list\|pull\|delete\|shortcut-recipe' \
  'whosaid backup <ws> --to TARGET' \
  'whosaid share <ws> --to TARGET' \
  '^BACKUP AND SHARE$' \
  'whosaid commitments <ws>' \
  'whosaid live export-items' \
  'whosaid live mark-item' \
  'items\.status\.json' \
  '_WORKLIST-<Owner>\.md' \
  '\-\-all-owners' \
  '^COMMITMENTS$' \
  '^WORKSPACE SEARCH$' \
  '^WATCH$' \
  '--engine E' \
  '--index' \
  'WHOSAID_WORKSPACE' \
  'WHOSAID_OWNER' \
  'WHOSAID_OLLAMA' \
  'WHOSAID_SUMMARIZER_MODEL' \
  'WHOSAID_BIN' \
  '_search\.db' \
  '_WIKI\.md' \
  'whosaid\.toml'; do
  assert_text "$token" "$OUT" "'whosaid help' mentions [$token]"
done

# ---------------------------------------------------------------------------
# 2. Missing-argument paths exit non-zero with a usage hint, before any
#    module is loaded (so they hold even on a partial checkout).
# ---------------------------------------------------------------------------
echo "-- usage hints --"

run_w search
assert_ne "$RC" 0 "'whosaid search' with no args exits non-zero"
assert_text 'usage: whosaid search' "$OUT" "'whosaid search' prints a usage hint"

run_w context
assert_ne "$RC" 0 "'whosaid context' with no args exits non-zero"
assert_text 'usage: whosaid context' "$OUT" "'whosaid context' prints a usage hint"

run_w graph
assert_ne "$RC" 0 "'whosaid graph' with no args exits non-zero"
assert_text 'usage: whosaid graph' "$OUT" "'whosaid graph' prints a usage hint"

run_w graph "$TMP"
assert_ne "$RC" 0 "'whosaid graph <ws>' without a view exits non-zero"
assert_text 'need a view' "$OUT" "'whosaid graph <ws>' says a view is needed"

run_w watch
assert_ne "$RC" 0 "'whosaid watch' with no args exits non-zero"
assert_text 'usage: whosaid watch' "$OUT" "'whosaid watch' prints a usage hint"

run_w watch frobnicate
assert_ne "$RC" 0 "'whosaid watch frobnicate' exits non-zero"
assert_text 'unknown subcommand' "$OUT" "'whosaid watch frobnicate' names the bad subcommand"

run_w memos
assert_ne "$RC" 0 "'whosaid memos' with no args exits non-zero"
assert_text 'usage: whosaid memos' "$OUT" "'whosaid memos' prints a usage hint"

run_w index --bogus-flag
assert_ne "$RC" 0 "'whosaid index --bogus-flag' exits non-zero"
assert_text 'unknown option|module not found' "$OUT" "'whosaid index --bogus-flag' is rejected"

# ---------------------------------------------------------------------------
# 3. -h/--help on every new command answers with the relevant help section
#    and exits 0, whether or not the modules exist.
# ---------------------------------------------------------------------------
echo "-- help paths --"

for cmd in index search context graph wiki; do
  run_w "$cmd" --help
  assert_eq "$RC" 0 "'whosaid $cmd --help' exits 0"
  assert_text '^WORKSPACE SEARCH$' "$OUT" "'whosaid $cmd --help' prints the WORKSPACE SEARCH section"
  run_w "$cmd" -h
  assert_eq "$RC" 0 "'whosaid $cmd -h' exits 0"
done
for cmd in watch memos; do
  run_w "$cmd" --help
  assert_eq "$RC" 0 "'whosaid $cmd --help' exits 0"
  assert_text '^WATCH$' "$OUT" "'whosaid $cmd --help' prints the WATCH section"
  assert_text 'whosaid memos delete' "$OUT" "'whosaid $cmd --help' covers the memos helpers"
done
for cmd in backup share; do
  run_w "$cmd" --help
  assert_eq "$RC" 0 "'whosaid $cmd --help' exits 0"
  assert_text '^BACKUP AND SHARE$' "$OUT" "'whosaid $cmd --help' prints the BACKUP AND SHARE section"
  run_w "$cmd"
  assert_ne "$RC" 0 "'whosaid $cmd' with no args exits non-zero"
  assert_text "usage: whosaid backup" "$OUT" "'whosaid $cmd' prints a usage hint"
done

run_w ingest --help
assert_eq "$RC" 0 "'whosaid ingest --help' exits 0"
assert_text '\-\-engine E' "$OUT" "'whosaid ingest --help' documents --engine"
run_w roll-up --help
assert_eq "$RC" 0 "'whosaid roll-up --help' exits 0"
assert_text "Run 'whosaid index <ws>' after the roll-up" "$OUT" "'whosaid roll-up --help' documents --index"
run_w commitments --help
assert_eq "$RC" 0 "'whosaid commitments --help' exits 0"
assert_text '^COMMITMENTS$' "$OUT" "'whosaid commitments --help' prints the COMMITMENTS section"
assert_text 'P1  boss-requested' "$OUT" "'whosaid commitments --help' documents the tiers"
run_w commitments
assert_eq "$RC" 1 "'whosaid commitments' without a workspace exits 1"
assert_text 'need a workspace directory' "$OUT" "'whosaid commitments' without a workspace prints a usage hint"

# ---------------------------------------------------------------------------
# 4. End-to-end over a synthetic workspace (needs lib/search.py + lib/graph.py).
# ---------------------------------------------------------------------------
echo "-- end-to-end --"

# make_ws <dir>: two dated meetings with speaker-labeled transcripts and
# per-meeting action items, all placeholder names.
make_ws() {
  local ws="$1"
  mkdir -p "$ws/2026-09-16-0900" "$ws/2026-09-17-0900"
  cat > "$ws/2026-09-16-0900/transcript.speakers.txt" <<'EOF'
# Speakers (2): Alice_Example, Bob_Example
[00:00:01] Alice_Example: Let's start with the roadmap for next quarter.
[00:00:06] Bob_Example: I will review the budget spreadsheet before Thursday.
[00:00:14] Alice_Example: Great, and I will send the draft out to the team today.
EOF
  cat > "$ws/2026-09-16-0900/action-items.md" <<'EOF'
# Action items: 2026-09-16-0900

- **Bob_Example:** review the budget spreadsheet before Thursday
- **Alice_Example:** send the draft out to the team today
EOF
  cat > "$ws/2026-09-17-0900/transcript.speakers.txt" <<'EOF'
# Speakers (3): Alice_Example, Bob_Example, Carol_Example
[00:00:02] Carol_Example: PR 42 is ready for review, can someone take a look?
[00:00:09] Bob_Example: I can take it after standup.
[00:00:15] Alice_Example: Also the onboarding checklist needs an update this week.
EOF
  cat > "$ws/2026-09-17-0900/action-items.md" <<'EOF'
# Action items: 2026-09-17-0900

- **Bob_Example:** review PR 42 after standup
- **Alice_Example:** update the onboarding checklist this week
EOF
  cat > "$ws/whosaid.toml" <<'EOF'
[workspace]
owner = "Alice_Example"

[groups]
team = ["Bob_Example", "Carol_Example"]
EOF
}

if [ ! -f "$SEARCH_PY" ] || [ ! -f "$GRAPH_PY" ]; then
  echo "SKIP: end-to-end section needs lib/search.py and lib/graph.py (missing: $([ -f "$SEARCH_PY" ] || printf 'search.py ')$([ -f "$GRAPH_PY" ] || printf 'graph.py'))" >&2
else
  command -v python3 >/dev/null 2>&1 || fail "python3 is required for the end-to-end section"
  python3 -m py_compile "$SEARCH_PY" || fail "python3 -m py_compile failed on lib/search.py"
  python3 -m py_compile "$GRAPH_PY" || fail "python3 -m py_compile failed on lib/graph.py"

  WS="$TMP/ws"
  make_ws "$WS"

  # roll-up first so the manifest + corpus exist for the graph tables; the
  # audit flags the missing audio but exits 0.
  run_w roll-up "$WS" --action-items
  assert_eq "$RC" 0 "roll-up on the synthetic workspace exits 0"
  assert_file "$WS/_WORKLIST-Alice_Example.md" "roll-up wrote the owner's _WORKLIST-<Owner>.md ([workspace] owner)"
  run_w commitments "$WS" --json
  assert_eq "$RC" 0 "'whosaid commitments <ws> --json' exits 0 (output: $OUT)"
  assert_text '"owner": "Alice_Example"' "$OUT" "'whosaid commitments' resolves the owner from whosaid.toml"
  assert_text '"source": "action-items"' "$OUT" "'whosaid commitments' lists the owner's action items"
  run_w commitments "$WS" --owner Bob_Example
  assert_eq "$RC" 0 "'whosaid commitments <ws> --owner NAME' exits 0"
  assert_text '^# Worklist: Bob_Example$' "$OUT" "'whosaid commitments --owner' renders that person's worklist"
  assert_file "$WS/_workspace.json" "roll-up wrote the manifest"
  assert_file "$WS/_ACTION-ITEMS.md" "roll-up wrote the corpus"

  run_w index "$WS" --no-embed
  assert_eq "$RC" 0 "'whosaid index <ws> --no-embed' exits 0 (output: $OUT)"
  assert_file "$WS/_search.db" "index wrote _search.db"
  assert_file "$WS/_WIKI.md" "index wrote _WIKI.md"
  assert_text 'index complete' "$OUT" "index reports completion"

  run_w search "$WS" "budget"
  assert_eq "$RC" 0 "'whosaid search <ws> budget' exits 0"
  assert_text 'budget' "$OUT" "search finds the planted 'budget' line"
  assert_text 'Bob_Example' "$OUT" "search hit names the speaker"
  assert_text '2026-09-16-0900' "$OUT" "search hit names the meeting"
  assert_text '00:00:06' "$OUT" "search hit carries the timestamp"

  run_w search "$WS" "budget" --mode exact --speaker Bob_Example -k 3 --json
  assert_eq "$RC" 0 "'whosaid search ... --json' exits 0"
  JSONCHECK="$(printf '%s\n' "$OUT" | python3 -c '
import json, sys
raw = sys.stdin.read()
start = raw.find("[")
hits = json.loads(raw[start:])
assert isinstance(hits, list) and len(hits) >= 1, hits
assert any("budget" in h.get("text", "") for h in hits), hits
assert all(h.get("speaker") == "Bob_Example" for h in hits), hits
print("ok")
')" || fail "search --json output did not parse as a hit list"
  assert_eq "$JSONCHECK" "ok" "search --json parses, filters by --speaker, and contains the hit"

  run_w search "$WS" "no_such_token_zzz"
  assert_eq "$RC" 0 "search with no hits still exits 0"

  run_w context "$WS" 2026-09-16-0900 00:00:06
  assert_eq "$RC" 0 "'whosaid context <ws> <meeting> <HH:MM:SS>' exits 0"
  assert_text 'Bob_Example: I will review the budget' "$OUT" "context prints the turn at the timestamp"
  assert_text 'Alice_Example' "$OUT" "context prints the surrounding turns"

  run_w graph "$WS" meetings
  assert_eq "$RC" 0 "'whosaid graph <ws> meetings' exits 0"
  assert_text '2026-09-16-0900' "$OUT" "graph meetings lists meeting 1"
  assert_text '2026-09-17-0900' "$OUT" "graph meetings lists meeting 2"

  run_w graph "$WS" speakers
  assert_eq "$RC" 0 "'whosaid graph <ws> speakers' exits 0"
  assert_text 'Alice_Example' "$OUT" "graph speakers lists the placeholder speaker"

  run_w graph "$WS" items --json
  assert_eq "$RC" 0 "'whosaid graph <ws> items --json' exits 0"
  assert_text 'AI-001' "$OUT" "graph items carries the corpus ids"

  run_w graph "$WS" item AI-001
  assert_eq "$RC" 0 "'whosaid graph <ws> item AI-001' exits 0"
  assert_text 'budget' "$OUT" "graph item shows the item text"

  run_w graph "$WS" person Alice_Example
  assert_eq "$RC" 0 "'whosaid graph <ws> person Alice_Example' exits 0"

  run_w graph "$WS" prs
  assert_eq "$RC" 0 "'whosaid graph <ws> prs' exits 0"

  run_w wiki "$WS" --stdout
  assert_eq "$RC" 0 "'whosaid wiki <ws> --stdout' exits 0"
  assert_text '2026-09-16-0900' "$OUT" "wiki --stdout mentions a meeting"

  # <ws> omitted: the modules fall back to $WHOSAID_WORKSPACE.
  set +e
  OUT="$(WHOSAID_WORKSPACE="$WS" "$WHOSAID" search "budget" 2>&1)"
  RC=$?
  set -e
  assert_eq "$RC" 0 "'whosaid search <query>' with WHOSAID_WORKSPACE set exits 0"
  assert_text 'budget' "$OUT" "search via WHOSAID_WORKSPACE finds the hit"

  set +e
  OUT="$(WHOSAID_WORKSPACE="$WS" "$WHOSAID" graph meetings 2>&1)"
  RC=$?
  set -e
  assert_eq "$RC" 0 "'whosaid graph meetings' (view first, no <ws>) exits 0 with WHOSAID_WORKSPACE"
  assert_text '2026-09-17-0900' "$OUT" "graph meetings via WHOSAID_WORKSPACE lists a meeting"

  # roll-up --index chains into index (wiki regenerated).
  rm -f "$WS/_WIKI.md"
  run_w roll-up "$WS" --action-items --index
  assert_eq "$RC" 0 "'whosaid roll-up <ws> --action-items --index' exits 0"
  assert_file "$WS/_WIKI.md" "roll-up --index regenerated _WIKI.md"

  # doctor reports the workspace's index status and never fails.
  set +e
  OUT="$(WHOSAID_WORKSPACE="$WS" "$WHOSAID" doctor 2>&1)"
  RC=$?
  set -e
  assert_eq "$RC" 0 "'whosaid doctor' exits 0 with WHOSAID_WORKSPACE set"
  assert_text 'Ollama' "$OUT" "doctor prints the Ollama line"
  assert_text 'workspace: ' "$OUT" "doctor prints the workspace line"
  assert_text '_search\.db' "$OUT" "doctor prints the index status"

  # index on a nonexistent workspace fails and names the failing step.
  run_w index "$TMP/does-not-exist" --no-embed
  assert_ne "$RC" 0 "'whosaid index <missing dir>' exits non-zero"
  assert_text 'step failed' "$OUT" "'whosaid index <missing dir>' names the failing step"

  # ---------------------------------------------------------------------------
  # 5. ingest --index: stub transcription (WHOSAID_INGEST_DRYRUN), then the
  #    roll-up + index chain runs. Needs ffmpeg/ffprobe for the 1s fixture.
  # ---------------------------------------------------------------------------
  echo "-- ingest --index --"
  if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
    WS2="$TMP/ws-ingest"
    make_ws "$WS2"
    ffmpeg -y -v error -f lavfi -i "anullsrc=r=16000:cl=mono" -t 1 \
      -metadata creation_time="2026-09-18T15:00:00Z" -c:a aac "$TMP/stub.m4a" \
      || fail "ffmpeg failed to synthesize the stub m4a"
    set +e
    OUT="$(WHOSAID_INGEST_DRYRUN=1 "$WHOSAID" ingest "$TMP/stub.m4a" --into "$WS2" --tz UTC --index 2>&1)"
    RC=$?
    set -e
    assert_eq "$RC" 0 "'whosaid ingest ... --index' (dry-run stub) exits 0 (output: $OUT)"
    [ -d "$WS2/2026-09-18-1500" ] || fail "ingest did not create the dated folder"
    PASS=$((PASS + 1))
    assert_text 'index complete' "$OUT" "ingest --index ran the index step"
    assert_file "$WS2/_search.db" "ingest --index built _search.db"
    assert_file "$WS2/_WIKI.md" "ingest --index wrote _WIKI.md"
    assert_file "$WS2/_ACTION-ITEMS.md" "ingest --index ran roll-up --action-items"
  else
    echo "SKIP: ingest --index section needs ffmpeg and ffprobe" >&2
  fi
fi

# ---------------------------------------------------------------------------
# 6. doctor: the summarizer-engine lines (GitHub issue #46). Hermetic: the
#    claude engine always points [summarizer] claude_bin at a fake binary in
#    $TMP, so no real `claude` is resolved or run and no network is touched.
# ---------------------------------------------------------------------------
echo "-- doctor engine --"
command -v python3 >/dev/null 2>&1 || fail "python3 is required for the doctor engine section"
unset WHOSAID_CLAUDE_BIN  # a developer shell must not redirect the probe

mkdir -p "$TMP/eng-bin"
# ok: answers like a logged-in CLI. The checks also prove the probe ran the
# way the watcher would: `-p` first, and under the launchd-like minimal env —
# WHOSAID_OLLAMA is exported in this script's environment, so a probe that
# sees it did not get the scrubbed env.
cat > "$TMP/eng-bin/claude-ok" <<'EOF'
#!/bin/bash
[ "$1" = "-p" ] || { echo "probe must call claude with -p first" >&2; exit 9; }
[ -n "${WHOSAID_OLLAMA:-}" ] && { echo "probe env leak: WHOSAID_OLLAMA visible" >&2; exit 9; }
echo '{"type":"result","result":"ok"}'
EOF
chmod +x "$TMP/eng-bin/claude-ok"
# expired login: the binary is there and runs, but answers non-zero on stderr.
cat > "$TMP/eng-bin/claude-expired" <<'EOF'
#!/bin/bash
echo "Error: Invalid authorization, please log in again" >&2
exit 1
EOF
chmod +x "$TMP/eng-bin/claude-expired"

ENG_WS="$TMP/ws-engine"
mkdir -p "$ENG_WS"

# 6a. engine auto (no whosaid.toml): one engine line and no claude probe —
#     auto never picks claude (issue #44).
set +e
OUT="$(WHOSAID_WORKSPACE="$ENG_WS" "$WHOSAID" doctor 2>&1)"
RC=$?
set -e
assert_eq "$RC" 0 "'whosaid doctor' exits 0 with engine auto"
assert_text 'summarizer engine: auto \(default\) — auto never picks claude' "$OUT" \
  "doctor prints the auto engine line"
assert_not_text 'claude binary' "$OUT" "engine auto triggers no claude probe"

# 6b. engine claude: the binary resolves and answers under the probe env.
printf '[summarizer]\nengine = "claude"\nclaude_bin = "%s/eng-bin/claude-ok"\n' "$TMP" \
  > "$ENG_WS/whosaid.toml"
set +e
OUT="$(WHOSAID_WORKSPACE="$ENG_WS" "$WHOSAID" doctor 2>&1)"
RC=$?
set -e
assert_eq "$RC" 0 "'whosaid doctor' exits 0 with engine claude (probe ok)"
assert_text 'summarizer engine: claude \(whosaid\.toml\)' "$OUT" \
  "doctor prints the claude engine line"
assert_text "claude binary: $TMP/eng-bin/claude-ok" "$OUT" \
  "doctor resolves the configured claude binary"
assert_text '`claude -p` answered under the watcher' "$OUT" \
  "the launchd-like claude -p probe succeeds (fake saw -p and a scrubbed env)"

# 6c. engine claude with an expired login: doctor surfaces the failure, its
#     stderr, and the login fix — without failing the report.
printf '[summarizer]\nengine = "claude"\nclaude_bin = "%s/eng-bin/claude-expired"\n' "$TMP" \
  > "$ENG_WS/whosaid.toml"
set +e
OUT="$(WHOSAID_WORKSPACE="$ENG_WS" "$WHOSAID" doctor 2>&1)"
RC=$?
set -e
assert_eq "$RC" 0 "'whosaid doctor' still exits 0 with an expired claude login"
assert_text '`claude -p` failed under the watcher' "$OUT" \
  "doctor reports the failed claude -p probe"
assert_text 'Invalid authorization, please log in again' "$OUT" \
  "the probe surfaces the CLI's stderr"
assert_text 'claude setup-token' "$OUT" "the failure hint names the login fix"

# 6d. a local engine is reported as configured, with no claude probe.
printf '[summarizer]\nengine = "ollama"\n' > "$ENG_WS/whosaid.toml"
set +e
OUT="$(WHOSAID_WORKSPACE="$ENG_WS" "$WHOSAID" doctor 2>&1)"
RC=$?
set -e
assert_eq "$RC" 0 "'whosaid doctor' exits 0 with engine ollama"
assert_text 'summarizer engine: ollama \(whosaid\.toml\)' "$OUT" \
  "doctor prints a local engine as configured"
assert_not_text 'claude binary' "$OUT" "a local engine triggers no claude probe"

# ---------------------------------------------------------------------------
echo ""
echo "== PASS =="
echo "$PASS check(s) passed, 0 failed"
echo "(temp dir $TMP will be removed on exit)"
