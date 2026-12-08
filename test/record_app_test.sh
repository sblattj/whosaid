#!/bin/bash
#
# test/record_app_test.sh: offline launcher test for `whosaid record --app`
# (ScreenCaptureKit app-audio capture). Covers help text and flag errors, which
# all exit before recording, plus a swiftc typecheck of lib/record_app.swift
# when swiftc is present (SKIP otherwise). Capture itself needs a display and
# a Screen Recording grant, so it is not exercised here.
# macOS/BSD only: BSD grep, bash 3.2 (no associative arrays, no bash-4-isms).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
WHOSAID="$REPO/whosaid"

PASS=0
TEST_FAILED=0
TMP="$(mktemp -d)"

cleanup() {
  if [ "$TEST_FAILED" -ne 0 ]; then
    echo "" >&2
    echo "FAIL: $PASS check(s) passed before the failure; leaving temp dir for inspection: $TMP" >&2
  else
    rm -rf "$TMP"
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
    fail "$3 — expected [$2], got [$1]"
  fi
}

assert_contains() {  # assert_contains <haystack> <needle> <what>
  if grep -qF -- "$2" <<<"$1"; then  # a pipe into grep -q SIGPIPEs printf under pipefail
    PASS=$((PASS + 1))
  else
    fail "$3 — expected to find [$2] in [$1]"
  fi
}

run_w() {  # run_w <args...>; sets OUT (stdout+stderr) and RC; runs from $TMP
  OUT="$(cd "$TMP" && "$WHOSAID" "$@" 2>&1)" && RC=0 || RC=$?
}

echo "-- help documents --app --"
run_w help
assert_contains "$OUT" "whosaid record --app A" "help lists record --app"
assert_contains "$OUT" "--list-apps" "help lists --list-apps"
assert_contains "$OUT" "left = mic (you), right = the app (them)" "help documents the channel layout"

echo "-- record --help prints help instead of recording --"
for flag in --help -h; do
  # alarm: before the fix, --help started a mic recording that ran up to 3h.
  OUT="$(cd "$TMP" && perl -e 'alarm 30; exec @ARGV' "$WHOSAID" record $flag 2>&1)" && RC=0 || RC=$?
  assert_eq "$RC" 0 "'record $flag' exits 0"
  assert_contains "$OUT" "whosaid record --app A" "'record $flag' prints the help"
  case "$OUT" in *"whosaid: recording"*) fail "'record $flag' started a recording" ;; esac
  PASS=$((PASS + 1))
done
[ -z "$(ls "$TMP" 2>/dev/null)" ] || fail "record --help left files behind: $(ls "$TMP")"
PASS=$((PASS + 1))

echo "-- flag errors exit 2 before recording --"
run_w record --no-mic
assert_eq "$RC" 2 "'record --no-mic' without --app exits 2"
assert_contains "$OUT" "--no-mic only applies with --app" "explains --no-mic"
run_w record --app
assert_eq "$RC" 2 "'record --app' with no value exits 2"
assert_contains "$OUT" "--app needs an app" "explains the missing value"

echo "-- call flags (#119) exit 2 without --app or --until-call-ends --"
for flag in --wait-for-call --until-call-ends; do
  run_w record $flag
  assert_eq "$RC" 2 "'record $flag' without --app exits 2"
  assert_contains "$OUT" "with --app" "explains $flag"
done
run_w record --app X --idle-seconds 10
assert_eq "$RC" 2 "'--idle-seconds' without --until-call-ends exits 2"
assert_contains "$OUT" "only applies with --until-call-ends" "explains --idle-seconds"
run_w record --app X --until-call-ends --idle-seconds 0
assert_eq "$RC" 2 "'--idle-seconds 0' exits 2"
run_w record --app X --until-call-ends --idle-seconds abc
assert_eq "$RC" 2 "'--idle-seconds abc' exits 2"
run_w record --into "$TMP/in"
assert_eq "$RC" 2 "'record --into' without --app or --browser exits 2"
assert_contains "$OUT" "--into only applies with --browser or --app" "explains --into"
[ ! -e "$TMP/in" ] || fail "record --into without a source created $TMP/in"
PASS=$((PASS + 1))
run_w help
assert_contains "$OUT" "--wait-for-call" "help lists --wait-for-call"
assert_contains "$OUT" "--until-call-ends" "help lists --until-call-ends"

echo "-- ingest defaults --me to the workspace owner (#119) --"
mkdir -p "$TMP/ws"
printf '[workspace]\nowner = "Pat_Example"\n' > "$TMP/ws/whosaid.toml"
assert_eq "$(env -u WHOSAID_OWNER python3 "$REPO/lib/wsconfig.py" owner "$TMP/ws")" "Pat_Example" "wsconfig owner reads [workspace] owner"
assert_eq "$(WHOSAID_OWNER=Env_Name python3 "$REPO/lib/wsconfig.py" owner "$TMP/ws")" "Env_Name" "WHOSAID_OWNER overrides the file"
assert_eq "$(env -u WHOSAID_OWNER python3 "$REPO/lib/wsconfig.py" owner "$TMP")" "" "no owner prints empty"
rm -rf "$TMP/ws" "$TMP/whosaid.toml"

echo "-- a parent can stop record --app with SIGTERM (stub helper) --"
# A stub stands in for the ScreenCaptureKit helper at its cached path: it
# writes two 1 s legs, then waits for a signal like the real one. The driver
# runs the wrapper in its own process group, as an app would, and stops it
# either by SIGTERM to the wrapper pid (a parent) or SIGINT to the group
# (Ctrl-C). Before the fix SIGTERM killed the wrapper and orphaned the helper.
if command -v ffmpeg >/dev/null 2>&1 && [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 15 ]; then
  STUB_CACHE="$TMP/cache"
  mkdir -p "$STUB_CACHE/whosaid"
  STUB_BIN="$STUB_CACHE/whosaid/record-app-$(shasum -a 256 "$REPO/lib/record_app.swift" | cut -c1-12)"
  cat > "$STUB_BIN" <<'STUB'
#!/usr/bin/env python3
import os, signal, subprocess, sys, time
args = sys.argv[1:]
out = args[args.index("--out-dir") + 1]
state = os.environ["STUB_STATE"]
open(state + ".argv", "w").write("\n".join(args))
app_id = os.path.join(out, "app.id")
open(state + ".appid", "w").write(open(app_id).read() if os.path.exists(app_id) else "missing")
mic_mode = os.environ.get("STUB_MIC", "")  # "", "muted" (silent + mic.muted), "silent" (no marker)
for leg, freq in (("mic", 300), ("app", 500)):
    src = "anullsrc=r=16000:cl=mono:d=1" if leg == "mic" and mic_mode else f"sine=f={freq}:d=1"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", src, "-t", "1", "-ar", "16000", "-ac", "1",
                    os.path.join(out, f"{leg}.wav")], check=True)
if mic_mode == "muted":
    open(os.path.join(out, "mic.muted"), "w").write("silenced_frames=16000\ntotal_frames=16000\n")
got = []
def on_signal(signum, _frame):
    got.append(signal.Signals(signum).name)
signal.signal(signal.SIGINT, on_signal)
signal.signal(signal.SIGTERM, on_signal)
open(state + ".ready", "w").write(str(os.getpid()))
deadline = time.time() + 30
while not got and time.time() < deadline:
    time.sleep(0.05)
time.sleep(0.3)  # finishing; a duplicate signal would land here
open(state + ".signals", "w").write(" ".join(got))
sys.exit(0 if got else 9)
STUB
  chmod +x "$STUB_BIN"
  cat > "$TMP/drive.py" <<'DRIVE'
import os, signal, subprocess, sys, time
whosaid, mode, tmp = sys.argv[1:4]
state = os.path.join(tmp, f"stub-{mode}")
env = dict(os.environ, XDG_CACHE_HOME=os.path.join(tmp, "cache"), STUB_STATE=state,
           STUB_MIC={"mutedcall": "muted", "silentmic": "silent"}.get(mode, ""))
log = open(os.path.join(tmp, f"{mode}.log"), "w")
extra = ["--mic-always"] if mode == "micalways" else []
p = subprocess.Popen([whosaid, "record", "--app", "StubApp", *extra, "--into", os.path.join(tmp, f"out-{mode}")],
                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                     env=env, start_new_session=True, text=True)
for _ in range(300):
    if os.path.exists(state + ".ready"):
        break
    time.sleep(0.05)
if mode in ("term", "micalways", "mutedcall", "silentmic"):
    os.kill(p.pid, signal.SIGTERM)
else:
    os.killpg(p.pid, signal.SIGINT)
try:
    printed, _ = p.communicate(timeout=30)
    rc = p.returncode
except subprocess.TimeoutExpired:
    os.killpg(p.pid, signal.SIGKILL)
    printed, rc = "", "timeout"
time.sleep(0.2)
stub_pid = open(state + ".ready").read().strip() if os.path.exists(state + ".ready") else ""
alive = bool(stub_pid) and subprocess.run(["kill", "-0", stub_pid], capture_output=True).returncode == 0
if alive:
    os.kill(int(stub_pid), signal.SIGKILL)
sigs = open(state + ".signals").read() if os.path.exists(state + ".signals") else ""
print(f"rc={rc}|alive={int(alive)}|signals={sigs}|out={printed.strip()}")
DRIVE
  for mode in term int micalways mutedcall silentmic; do
    RES="$(python3 -I "$TMP/drive.py" "$WHOSAID" "$mode" "$TMP")"
    assert_contains "$RES" "rc=0|" "$mode: the wrapper exits 0"
    assert_contains "$RES" "|alive=0|" "$mode: no helper is left running"
    case "$mode" in
      term|micalways|mutedcall|silentmic) assert_contains "$RES" "|signals=SIGTERM|" "$mode: the helper gets exactly one SIGTERM" ;;
      int)  assert_contains "$RES" "|signals=SIGINT|" "int: the helper gets exactly one SIGINT" ;;
    esac
    M4A="${RES##*|out=}"
    [ -s "$M4A" ] || fail "$mode: no output file ($RES)"
    PASS=$((PASS + 1))
    assert_eq "$(ffprobe -v error -show_entries stream=channels -of csv=p=0 "$M4A")" "2" "$mode: output is stereo"
    assert_eq "$(ffprobe -v error -show_entries format_tags=comment -of default=nw=1:nk=1 "$M4A")" "whosaid:channels=mic,app" "$mode: output carries the channel tag"
  done
  # which app is recorded is in the capture folder before the helper starts (live: meta.account)
  assert_eq "$(cat "$TMP/stub-term.appid")" "StubApp" "record --app writes app.id before the helper starts"
  # #224: record --app --mic-always reaches the helper; the default does not pass it.
  assert_eq "$(grep -cx -- --mic-always "$TMP/stub-micalways.argv" || true)" "1" "--app --mic-always is passed to the helper"
  assert_eq "$(grep -cx -- --mic-always "$TMP/stub-term.argv" || true)" "0" "--app without --mic-always does not pass it"
  # #224: a call muted throughout is not reported as a mic-permission problem.
  assert_contains "$(cat "$TMP/mutedcall.log")" "silent because you were muted in the meeting for 1s of 1s" "muted call: says why the mic is silent"
  case "$(cat "$TMP/mutedcall.log")" in *"unauthorized microphone"*) fail "muted call got the permission warning" ;; esac
  PASS=$((PASS + 1))
  assert_contains "$(cat "$TMP/silentmic.log")" "unauthorized microphone" "silent mic without the marker keeps the permission warning"
else
  echo "SKIP: needs ffmpeg and macOS 15+"
fi

echo "-- record --watch-call: flags and help --"
run_w record --watch-call
assert_eq "$RC" 2 "'--watch-call' without --app exits 2"
assert_contains "$OUT" "--watch-call only applies with --app" "explains --watch-call without --app"
run_w record --watch-call --app X --into "$TMP/in"
assert_eq "$RC" 2 "'--watch-call --into' exits 2"
assert_contains "$OUT" "cannot be combined" "explains the --watch-call conflict"
run_w record --watch-call --app X --wait-for-call
assert_eq "$RC" 2 "'--watch-call --wait-for-call' exits 2"
run_w record --watch-call --app X --interval 0
assert_eq "$RC" 2 "'--interval 0' exits 2"
run_w record --watch-call --app X --interval abc
assert_eq "$RC" 2 "'--interval abc' exits 2"
run_w record --app X --interval 1
assert_eq "$RC" 2 "'--interval' without --watch-call exits 2"
run_w record --mute-state
assert_eq "$RC" 2 "'--mute-state' without --app exits 2"
assert_contains "$OUT" "--mute-state needs --app" "explains --mute-state"
run_w record --watch-call --app X --mic-always
assert_eq "$RC" 2 "'--watch-call --mic-always' exits 2"
run_w help
assert_contains "$OUT" "--watch-call" "help lists --watch-call"
assert_contains "$OUT" "--mic-always        With --app or --browser" "help: --mic-always applies to --app"
assert_contains "$OUT" "--interval S" "help lists --interval"

echo "-- record --watch-call: real helper, app not running --"
if command -v swiftc >/dev/null 2>&1 && [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 15 ]; then
  cat > "$TMP/watch.py" <<'WATCH'
import json, os, signal, subprocess, sys, time
whosaid, tmp = sys.argv[1:3]
out = os.path.join(tmp, "watch.out")
p = subprocess.Popen([whosaid, "record", "--watch-call", "--app", "com.example.notrunning", "--interval", "0.2"],
                     stdin=subprocess.DEVNULL, stdout=open(out, "w"), stderr=open(os.path.join(tmp, "watch.err"), "w"),
                     start_new_session=True)
# The first run builds the helper (about a minute); the first line marks it up.
for _ in range(2400):
    if os.path.getsize(out) > 0 or p.poll() is not None:
        break
    time.sleep(0.1)
time.sleep(1.5)
t0 = time.time()
os.kill(p.pid, signal.SIGTERM)
try:
    rc = p.wait(timeout=2)
except subprocess.TimeoutExpired:
    os.killpg(p.pid, signal.SIGKILL)
    rc = "timeout"
took = time.time() - t0
lines = open(out).read().splitlines()
ok = len(lines) == 1
rec = json.loads(lines[0]) if ok else {}
left = subprocess.run(["pgrep", "-f", "record-app-.*--watch-call"], capture_output=True, text=True).stdout.strip()
print(f"rc={rc}|fast={int(took < 2)}|lines={len(lines)}|running={rec.get('running')}|mic={rec.get('mic')}"
      f"|keys={','.join(rec)}|left={left}|")
WATCH
  RES="$(python3 -I "$TMP/watch.py" "$WHOSAID" "$TMP")"
  assert_contains "$RES" "rc=0|fast=1|lines=1|" "watch-call: exits 0 promptly with exactly one line"
  assert_contains "$RES" "|running=False|mic=False|" "watch-call: an unlaunched app is running:false, mic:false"
  assert_contains "$RES" "|keys=app,running,mic,speaker,at|" "watch-call: keys are in order"
  assert_contains "$RES" "|left=|" "watch-call: no helper is left running"
  # #224: --mute-state is read-only and never prompts; an app that is not running is unknown.
  MS="$(cd "$TMP" && WHOSAID_AX_PROMPT=0 "$WHOSAID" record --mute-state --app com.example.notrunning 2>/dev/null)" && MRC=0 || MRC=$?
  assert_eq "$MRC" 0 "mute-state exits 0"
  assert_contains "$MS" "app=com.example.notrunning	running=false	state=unknown" "mute-state: a closed app is unknown"
else
  echo "SKIP: needs swiftc and macOS 15+"
fi

echo "-- mute gate selftest (#224): labels, gate decision, zeros at the same offset --"
if command -v swiftc >/dev/null 2>&1 && [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 15 ]; then
  # Built straight into $TMP: never the cached helper, never AX, no capture.
  swiftc -swift-version 5 -target "$(uname -m)-apple-macos15.0" \
    -framework ScreenCaptureKit -framework AVFoundation -framework CoreMedia \
    "$REPO/lib/record_app.swift" -o "$TMP/record-app-selftest"
  ST_OUT="$("$TMP/record-app-selftest" --selftest-mute 2>&1)" && ST_RC=0 || ST_RC=$?
  printf '%s\n' "$ST_OUT" | grep -v "^mute selftest" || true
  assert_eq "$ST_RC" 0 "record-app --selftest-mute exits 0"
  assert_contains "$ST_OUT" " 0 failed" "mute selftest reports no failures"

  echo "-- Teams local API (#224 option 2) against a fake ws server: listen only, token rotated --"
  printf 'old-token-224\n' > "$TMP/teams-api-token"
  python3 -I "$REPO/test/fixtures/teams_api_fake_server.py" "$TMP/fake.json" > "$TMP/fake.port" &
  FAKE_PID=$!
  for _ in $(seq 1 100); do [ -s "$TMP/fake.port" ] && break; sleep 0.05; done
  API_OUT="$(WHOSAID_TEAMS_API_PORT="$(cat "$TMP/fake.port")" WHOSAID_TEAMS_API_TOKEN_FILE="$TMP/teams-api-token" \
    "$TMP/record-app-selftest" --teams-api-listen 3 2>&1)" && API_RC=0 || API_RC=$?
  wait "$FAKE_PID" || true
  assert_eq "$API_RC" 0 "teams-api-listen exits 0 after connecting"
  assert_eq "$(printf '%s\n' "$API_OUT" | grep -E '^(connected|state=|token refreshed)' | tr '\n' ' ')" \
    "connected state=muted state=unmuted token refreshed " "teams-api-listen events in order"
  assert_eq "$(cat "$TMP/teams-api-token")" "new-token-224" "tokenRefresh replaces the stored token"
  assert_eq "$(stat -f %Lp "$TMP/teams-api-token")" "600" "token file is owner-only"
  FAKE_RES="$(python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d["path"]); print("data_frames=%d" % sum(1 for o in d["client_opcodes"] if o in (1, 2)))' "$TMP/fake.json")"
  assert_contains "$FAKE_RES" "token=old-token-224" "connects with the stored token"
  assert_contains "$FAKE_RES" "protocol-version=2.0.0" "sends protocol-version"
  assert_contains "$FAKE_RES" "data_frames=0" "the helper never sends a command frame"
  rm -f "$TMP/teams-api-token"
  NO_TOK="$(WHOSAID_TEAMS_API_TOKEN_FILE="$TMP/teams-api-token" "$TMP/record-app-selftest" --teams-api-listen 1 2>&1)" && NT_RC=0 || NT_RC=$?
  assert_eq "$NT_RC" 2 "teams-api-listen without a token exits 2"
  assert_contains "$NO_TOK" "whosaid teams pair-api" "points at pair-api"

  echo "-- whosaid teams pair-api / unpair-api: token from stdin, 0600, listen only --"
  TOK="$TMP/cfg/whosaid/teams-api-token"
  PA_OUT="$(printf 'piped-token-224\n' | WHOSAID_TEAMS_API_TOKEN_FILE="$TOK" WHOSAID_TEAMS_API_PORT="$(cat "$TMP/fake.port")" \
    "$WHOSAID" teams pair-api --listen 1 2>&1)" && PA_RC=0 || PA_RC=$?
  assert_eq "$PA_RC" 4 "pair-api with Teams' API closed exits 4"
  assert_eq "$(cat "$TOK")" "piped-token-224" "pair-api stores the token from stdin"
  assert_eq "$(stat -f %Lp "$TOK")" "600" "pair-api token file is owner-only"
  assert_contains "$PA_OUT" "falls back to Accessibility" "pair-api explains the fallback"
  case "$PA_OUT" in *piped-token-224*) fail "pair-api echoed the token: $PA_OUT" ;; esac
  PASS=$((PASS + 1))
  WHOSAID_TEAMS_API_TOKEN_FILE="$TOK" "$WHOSAID" teams unpair-api >/dev/null 2>&1
  [ ! -e "$TOK" ] || fail "unpair-api left $TOK"
  PASS=$((PASS + 1))
  CK_OUT="$(WHOSAID_TEAMS_API_TOKEN_FILE="$TOK" "$WHOSAID" teams pair-api --check 2>&1)" && CK_RC=0 || CK_RC=$?
  assert_eq "$CK_RC" 2 "pair-api --check without a token exits 2"
  for fmode in state nostate; do
    rm -f "$TMP/fake.port"
    python3 -I "$REPO/test/fixtures/teams_api_fake_server.py" "$TMP/fake-$fmode.json" "$fmode" > "$TMP/fake.port" &
    FAKE_PID=$!
    for _ in $(seq 1 100); do [ -s "$TMP/fake.port" ] && break; sleep 0.05; done
    PA_OUT="$(printf 'piped-token-224\n' | WHOSAID_TEAMS_API_TOKEN_FILE="$TOK" WHOSAID_TEAMS_API_PORT="$(cat "$TMP/fake.port")" \
      "$WHOSAID" teams pair-api --listen 3 2>&1)" && PA_RC=0 || PA_RC=$?
    wait "$FAKE_PID" || true
    if [ "$fmode" = state ]; then
      assert_eq "$PA_RC" 0 "pair-api exits 0 once Teams pushes a state"
      assert_contains "$PA_OUT" "Teams pushed a mute state" "pair-api reports the pushed state"
    else
      assert_eq "$PA_RC" 3 "pair-api: connected but no state exits 3"
      assert_contains "$PA_OUT" "connected, but no mute state came" "pair-api does not overclaim on a bare connection"
    fi
  done
  rm -f "$TOK"
else
  echo "SKIP: needs swiftc and macOS 15+"
fi

echo "-- helper source typechecks --"
if command -v swiftc >/dev/null 2>&1; then
  swiftc -typecheck -swift-version 5 -target "$(uname -m)-apple-macos15.0" "$REPO/lib/record_app.swift"
  PASS=$((PASS + 1))
else
  echo "SKIP: swiftc not found"
fi

echo ""
echo "PASS: $PASS check(s)"
