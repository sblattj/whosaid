#!/bin/bash
#
# test/e2e.sh — offline end-to-end smoke test for whosaid.
#
# Requires the models to already be downloaded (run ./bootstrap.sh once
# first). Fully offline and self-contained otherwise: synthesizes a
# two-speaker dialog with two macOS `say` voices, builds a one-clip
# enrollment reference for one of them, and runs the real transcribe +
# diarize + name pipeline against it in a temp directory. Takes a few
# minutes (model load + inference on the synthesized audio).
#
# macOS/BSD only: relies on `say`, BSD grep/awk, bash 3.2 (no associative
# arrays, no bash-4-isms).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_PATH="$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
SHERPA_SPEC="${WHOSAID_SHERPA_SPEC:-sherpa-onnx==1.13.8}"
# Python for every `uv run` below: sherpa-onnx ships wheels only up to its newest supported
# CPython, and on a newer one (Homebrew's python3 moved to 3.15) uv builds the sdist, which needs
# cmake. Raise the bound with the SHERPA_SPEC pin once that release has the wheels. An explicit
# UV_PYTHON from the caller wins.
export UV_PYTHON="${UV_PYTHON:-${WHOSAID_UV_PYTHON:->=3.11,<3.15}}"

fail() {
  echo "FAIL: $1" >&2
  exit 1
}

PASS=0
TMP="$(mktemp -d)"

cleanup() {
  if [ "$PASS" -eq 1 ]; then
    rm -rf "$TMP"
  else
    echo "" >&2
    echo "FAIL: leaving temp dir for inspection: $TMP" >&2
  fi
}
trap cleanup EXIT

echo "== whosaid e2e: temp dir $TMP =="

# ---------------------------------------------------------------------------
# 1. Static checks — every source file must exist and parse cleanly. A
#    missing file is a failure, never a skip.
# ---------------------------------------------------------------------------
echo "-- static checks --"

for f in "$REPO/whosaid" "$REPO/bootstrap.sh" "$REPO/lib/transcribe_mlx.py" "$REPO/lib/diarize_sherpa.py"; do
  [ -f "$f" ] || fail "required source file missing: $f"
done

bash -n "$REPO/whosaid"      || fail "bash -n failed on whosaid"
bash -n "$REPO/bootstrap.sh" || fail "bash -n failed on bootstrap.sh"
bash -n "$SCRIPT_PATH"       || fail "bash -n failed on test/e2e.sh"

command -v python3 >/dev/null 2>&1 || fail "python3 not found on PATH"
python3 -m py_compile "$REPO/lib/transcribe_mlx.py" "$REPO/lib/diarize_sherpa.py" \
  || fail "python3 -m py_compile failed on lib/*.py"

echo "static checks OK"

# ---------------------------------------------------------------------------
# 2. Install contract: the command must work through a symlink outside the
#    checkout, because consumers depend on the executable rather than repo
#    internals. This is local and does not touch the user's real ~/.local/bin.
# ---------------------------------------------------------------------------
echo "-- checking install contract --"

mkdir -p "$TMP/bin"
WHOSAID_INSTALL_DIR="$TMP/bin" "$REPO/whosaid" install \
  || fail "whosaid install failed"
[ -L "$TMP/bin/whosaid" ] || fail "install did not create a command symlink"
WHOSAID_INSTALL_DIR="$TMP/bin" "$REPO/whosaid" install \
  || fail "re-running whosaid install was not idempotent"
"$TMP/bin/whosaid" help >/dev/null \
  || fail "installed command could not resolve its checkout through the symlink"

mkdir -p "$TMP/update-bin"
ln -s "/old/checkout/whosaid" "$TMP/update-bin/whosaid"
WHOSAID_INSTALL_DIR="$TMP/update-bin" "$REPO/whosaid" install \
  || fail "install could not update an existing command symlink"
[ "$(readlink "$TMP/update-bin/whosaid")" = "$REPO/whosaid" ] \
  || fail "install did not repoint an existing command symlink"

mkdir -p "$TMP/occupied-bin"
printf 'unrelated-command\n' > "$TMP/occupied-bin/whosaid"
set +e
WHOSAID_INSTALL_DIR="$TMP/occupied-bin" "$REPO/whosaid" install >/dev/null 2>&1
INSTALL_RC=$?
set -e
[ "$INSTALL_RC" -ne 0 ] || fail "install replaced an unrelated existing command"
grep -qx 'unrelated-command' "$TMP/occupied-bin/whosaid" \
  || fail "install mutated an unrelated existing command"

echo "install contract OK"

# ---------------------------------------------------------------------------
# 3. Pick two distinct `say` voices, in preference order.
# ---------------------------------------------------------------------------
echo "-- selecting say voices --"

command -v say >/dev/null 2>&1 || fail "macOS 'say' command not found"

AVAILABLE_VOICES="$(say -v '?' | awk '{print $1}')"
PREFERRED="Samantha Daniel Karen Moira Rishi Fred Alex"

VOICE_A=""
VOICE_B=""
for v in $PREFERRED; do
  if grep -qx "$v" <<<"$AVAILABLE_VOICES"; then
    if [ -z "$VOICE_A" ]; then
      VOICE_A="$v"
    elif [ -z "$VOICE_B" ]; then
      VOICE_B="$v"
      break
    fi
  fi
done

if [ -z "$VOICE_A" ] || [ -z "$VOICE_B" ]; then
  fail "need at least two of these 'say' voices installed: $PREFERRED (available: $(echo "$AVAILABLE_VOICES" | tr '\n' ' '))"
fi

echo "voice A (will be enrolled as Alice): $VOICE_A"
echo "voice B (left unenrolled):           $VOICE_B"

# ---------------------------------------------------------------------------
# 4. Synthesize a 2-speaker dialog: 6 alternating utterances, 0.8s gaps.
# ---------------------------------------------------------------------------
echo "-- synthesizing dialog --"

command -v ffmpeg >/dev/null 2>&1 || fail "ffmpeg not found on PATH"

U1="The weather this weekend looks perfect for a hike. The forecast is calling for clear skies and mild temperatures all the way through Sunday afternoon."
U2="That is great news. I was thinking about trying that new trail near the reservoir, as long as the ground is not too muddy from last week's rain."
U3="I tried a new pasta recipe last night with roasted garlic and lemon. It turned out much better than I expected for a first attempt."
U4="I have been meaning to cook more at home instead of ordering takeout so often. Maybe you can send me that recipe sometime this week."
U5="We are planning a trip to Portugal this fall. I have heard the coastal towns are beautiful and a lot quieter than the big cities."
U6="That sounds wonderful. I visited Lisbon a few years ago, and the food alone made the entire trip worth it."

TEXTS=("$U1" "$U2" "$U3" "$U4" "$U5" "$U6")
VOICES=("$VOICE_A" "$VOICE_B" "$VOICE_A" "$VOICE_B" "$VOICE_A" "$VOICE_B")

ffmpeg -y -v error -f lavfi -i "anullsrc=r=16000:cl=mono" -t 0.8 -c:a pcm_s16le "$TMP/silence.wav" \
  || fail "ffmpeg failed to synthesize the inter-utterance silence clip"

LIST="$TMP/concat_list.txt"
: > "$LIST"

i=1
while [ "$i" -le 6 ]; do
  idx=$((i - 1))
  text="${TEXTS[$idx]}"
  voice="${VOICES[$idx]}"
  raw="$TMP/u${i}.aiff"
  wav="$TMP/u${i}.wav"

  say -v "$voice" -o "$raw" "$text" || fail "say failed to synthesize utterance $i"
  ffmpeg -y -v error -i "$raw" -ar 16000 -ac 1 -c:a pcm_s16le "$wav" \
    || fail "ffmpeg failed to normalize utterance $i to 16kHz mono WAV"

  echo "file '$wav'" >> "$LIST"
  if [ "$i" -lt 6 ]; then
    echo "file '$TMP/silence.wav'" >> "$LIST"
  fi

  i=$((i + 1))
done

ffmpeg -y -v error -f concat -safe 0 -i "$LIST" -c copy "$TMP/dialog.wav" \
  || fail "ffmpeg failed to concatenate the dialog from utterance clips"

echo "dialog synthesized: $TMP/dialog.wav"

# ---------------------------------------------------------------------------
# 5. Build the enrollment reference: ~20s of different text, voice A, saved
#    as Alice.wav in a temp voice-refs dir (never the repo's real voices/).
# ---------------------------------------------------------------------------
echo "-- building enrollment reference --"

mkdir -p "$TMP/refs"

ENROLL_TEXT="Good morning everyone. I wanted to share a quick update on the community garden project before we get started today. Over the past month, several volunteers have been repairing the fence line and turning over the soil in preparation for the spring planting season. We still need a few more people to help build the raised beds near the north entrance, and any extra hands this Saturday would be greatly appreciated."

say -v "$VOICE_A" -o "$TMP/enroll_raw.aiff" "$ENROLL_TEXT" \
  || fail "say failed to synthesize the enrollment reference"
ffmpeg -y -v error -i "$TMP/enroll_raw.aiff" -ar 16000 -ac 1 -c:a pcm_s16le "$TMP/refs/Alice.wav" \
  || fail "ffmpeg failed to normalize the enrollment reference to 16kHz mono WAV"

echo "enrollment reference: $TMP/refs/Alice.wav"

# ---------------------------------------------------------------------------
# 6. Run the pipeline against the temp voice-refs dir. The repo's real
#    voices/ directory must never be touched.
# ---------------------------------------------------------------------------
echo "-- running whosaid --"

[ -x "$REPO/whosaid" ] || fail "whosaid is not executable: $REPO/whosaid"

REPO_VOICES_BEFORE=""
if [ -d "$REPO/voices" ]; then
  REPO_VOICES_BEFORE="$(ls -la "$REPO/voices" 2>/dev/null || true)"
fi

# Registry isolation: point the speaker registry at a throwaway temp file for the
# WHOLE test. The user's real registry (~/.config/whosaid/speakers.json) must be
# neither read (it would make auto-naming non-deterministic) nor written. Capture
# its checksum up front so we can prove at the end it never changed.
SPEAKER_DB="$TMP/speakers.json"
export WHOSAID_SPEAKER_DB="$SPEAKER_DB"
REAL_DB="$HOME/.config/whosaid/speakers.json"
REAL_DB_BEFORE=""
[ -f "$REAL_DB" ] && REAL_DB_BEFORE="$(shasum "$REAL_DB" | awk '{print $1}')"

# A dotted -n exercises the dot-sanitize: mlx-whisper's writer runs its own
# splitext on the base, so "call.v1" must be sanitized to "call_v1" or every
# output file would be truncated at the dot (and the CLI would report a false
# failure). BASE is the sanitized name every output file should carry.
BASE="call_v1"

mkdir -p "$TMP/out"
RUN_LOG="$TMP/run.log"

set +e
WHOSAID_VOICE_REFS="$TMP/refs" "$REPO/whosaid" "$TMP/dialog.wav" -n "call.v1" --speakers 2 -o "$TMP/out" > "$RUN_LOG" 2>&1
RC=$?
set -e

if [ "$RC" -ne 0 ]; then
  echo "---- whosaid run log ----" >&2
  cat "$RUN_LOG" >&2
  fail "whosaid exited $RC (expected 0)"
fi

if [ -d "$REPO/voices" ]; then
  REPO_VOICES_AFTER="$(ls -la "$REPO/voices" 2>/dev/null || true)"
  [ "$REPO_VOICES_BEFORE" = "$REPO_VOICES_AFTER" ] || fail "the repo's real voices/ directory changed during the test run"
fi

# ---------------------------------------------------------------------------
# 7. Assertions on the output.
# ---------------------------------------------------------------------------
echo "-- checking output --"

TXT="$TMP/out/$BASE.txt"
SPEAKERS="$TMP/out/$BASE.speakers.txt"

# Dotted-name sanitize: outputs must carry the sanitized base (call_v1.*), and NO
# file truncated at the dot (call.*) may exist.
[ -s "$TXT" ] || fail "missing or empty plain transcript: $TXT (dot-sanitize of -n 'call.v1' -> '$BASE' may have failed)"
[ ! -e "$TMP/out/call.txt" ] || fail "found truncated-at-dot output $TMP/out/call.txt — the -n dot-sanitize regressed"
[ -s "$SPEAKERS" ] || fail "missing or empty speaker-labeled transcript: $SPEAKERS"

grep -q 'Alice:' "$SPEAKERS" \
  || fail "'Alice:' label not found in $SPEAKERS (enrollment cosine-match failed to name the enrolled speaker)"

grep -qE 'SPEAKER_[0-9]+' "$SPEAKERS" \
  || fail "no unnamed 'SPEAKER_NN' label found in $SPEAKERS (expected the unenrolled second voice to appear as a raw cluster label)"

TURN_PATTERN='^\[[^]]*\][[:space:]]*[^:]+:'
TURN_COUNT="$(grep -cE "$TURN_PATTERN" "$SPEAKERS" || true)"
[ "$TURN_COUNT" -ge 2 ] || fail "expected at least 2 speaker-turn lines in $SPEAKERS, found $TURN_COUNT"

SPEAKER_LABELS="$(grep -oE "$TURN_PATTERN" "$SPEAKERS" | sed -E 's/^\[[^]]*\][[:space:]]*//; s/:$//' | sort -u | tr '\n' ' ')"

# ---------------------------------------------------------------------------
# 7b. --reuse-asr: re-diarize from the existing whisper json without ASR.
#     The json/txt must be byte- and mtime-identical; speakers.txt must be
#     rewritten (the stale one is removed first, so a newer mtime proves it).
# ---------------------------------------------------------------------------
echo "-- checking --reuse-asr --"

JSON="$TMP/out/$BASE.json"
[ -s "$JSON" ] || fail "missing whisper json for --reuse-asr test: $JSON"
JSON_MT="$(stat -f %m "$JSON")"; TXT_MT="$(stat -f %m "$TXT")"
JSON_SHA="$(shasum "$JSON" | awk '{print $1}')"; TXT_SHA="$(shasum "$TXT" | awk '{print $1}')"
SPK_MT="$(stat -f %m "$SPEAKERS")"
sleep 2  # mtime has 1s resolution; make "newer" observable

REUSE_LOG="$TMP/reuse.log"
set +e
WHOSAID_VOICE_REFS="$TMP/refs" "$REPO/whosaid" "$TMP/dialog.wav" -n "call.v1" --speakers 2 -o "$TMP/out" --reuse-asr > "$REUSE_LOG" 2>&1
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  cat "$REUSE_LOG" >&2
  fail "whosaid --reuse-asr exited $RC (expected 0)"
fi
grep -q 'ASR skipped' "$REUSE_LOG" || fail "--reuse-asr did not log 'ASR skipped'"
[ "$(stat -f %m "$JSON")" = "$JSON_MT" ] || fail "--reuse-asr modified $JSON (mtime changed)"
[ "$(stat -f %m "$TXT")" = "$TXT_MT" ] || fail "--reuse-asr modified $TXT (mtime changed)"
[ "$(shasum "$JSON" | awk '{print $1}')" = "$JSON_SHA" ] || fail "--reuse-asr changed the content of $JSON"
[ "$(shasum "$TXT" | awk '{print $1}')" = "$TXT_SHA" ] || fail "--reuse-asr changed the content of $TXT"
[ -s "$SPEAKERS" ] || fail "--reuse-asr left no speakers.txt: $SPEAKERS"
[ "$(stat -f %m "$SPEAKERS")" -gt "$SPK_MT" ] || fail "--reuse-asr did not freshly rewrite $SPEAKERS (mtime not newer)"

set +e
WHOSAID_VOICE_REFS="$TMP/refs" "$REPO/whosaid" "$TMP/dialog.wav" -n "nonexistent.base" --reuse-asr -o "$TMP/out" > "$TMP/reuse-missing.log" 2>&1
RC=$?
set -e
[ "$RC" -eq 1 ] || fail "--reuse-asr with a missing json exited $RC (expected 1)"
grep -q 'ERROR --reuse-asr' "$TMP/reuse-missing.log" || fail "--reuse-asr with a missing json did not print the ERROR"
[ ! -e "$TMP/out/nonexistent_base.json" ] || fail "--reuse-asr with a missing json ran ASR anyway"

set +e
WHOSAID_VOICE_REFS="$TMP/refs" "$REPO/whosaid" "$TMP/dialog.wav" -n "call.v1" --reuse-asr --no-diarize -o "$TMP/out" > "$TMP/reuse-nodiar.log" 2>&1
RC=$?
set -e
[ "$RC" -eq 1 ] || fail "--reuse-asr --no-diarize exited $RC (expected 1)"
grep -q 'ERROR --reuse-asr' "$TMP/reuse-nodiar.log" || fail "--reuse-asr --no-diarize did not print the ERROR"

echo "--reuse-asr OK"

# ---------------------------------------------------------------------------
# 8. Registry: relabel persists a voiceprint, and a later run auto-names it.
#    Covers `whosaid relabel` (cluster -> name, persisted) and the auto-name
#    reload path. Uses the cached sidecar + a diarize-only reload (no Whisper).
# ---------------------------------------------------------------------------
echo "-- checking registry relabel + auto-name reload --"

UNNAMED="$(grep -oE 'SPEAKER_[0-9]+' "$SPEAKERS" | head -1)"
[ -n "$UNNAMED" ] || fail "could not find an unnamed SPEAKER_NN cluster to relabel"

set +e
"$REPO/whosaid" relabel "$BASE" "$UNNAMED=Bob" -o "$TMP/out" > "$TMP/relabel.log" 2>&1
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  cat "$TMP/relabel.log" >&2
  fail "whosaid relabel exited $RC (expected 0)"
fi

grep -q 'Bob:' "$SPEAKERS" \
  || fail "relabel did not rewrite $SPEAKERS to name '$UNNAMED' as Bob"
if grep -qE "^\[[^]]*\][[:space:]]*$UNNAMED:" "$SPEAKERS"; then
  fail "relabel left the raw '$UNNAMED' label in $SPEAKERS"
fi

[ -s "$SPEAKER_DB" ] || fail "relabel did not create the speaker registry at $SPEAKER_DB"
grep -q '"Bob"' "$SPEAKER_DB" \
  || fail "relabel did not persist Bob's voiceprint into $SPEAKER_DB"

# Reload: re-diarize the SAME dialog reading the temp registry (no Whisper —
# reuse the cached whisper json) and confirm Bob is auto-named from it.
mkdir -p "$TMP/reload"
set +e
uv run --quiet --with "$SHERPA_SPEC" --with numpy python "$REPO/lib/diarize_sherpa.py" \
  "$TMP/dialog.wav" --whisper-json "$TMP/out/$BASE.json" \
  --outdir "$TMP/reload" --name reload --num-speakers 2 \
  > "$TMP/reload.log" 2>&1
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  cat "$TMP/reload.log" >&2
  fail "reload diarization exited $RC (expected 0)"
fi
grep -q 'Bob:' "$TMP/reload/reload.speakers.txt" \
  || fail "auto-name reload failed: Bob was not recovered from the registry in reload.speakers.txt"

echo "registry relabel + reload OK"

# ---------------------------------------------------------------------------
# 8b. Registry-anchored diarization (--expected-speakers, GitHub issue #1 part 4).
#     Diarize-only (reuses the cached whisper json, no Whisper re-run), so this
#     costs one short sherpa pass. Anchors on the enrolled Alice reference and
#     asserts (a) the anchoring path ran, (b) Alice is still named in the
#     transcript, (c) the sidecar's `anchors` credits her with >0 turns, and
#     (d) an unknown name is FATAL and lists the known voices.
# ---------------------------------------------------------------------------
echo "-- checking --expected-speakers (registry-anchored diarization) --"

mkdir -p "$TMP/anchor"
set +e
uv run --quiet --with "$SHERPA_SPEC" --with numpy python "$REPO/lib/diarize_sherpa.py" \
  "$TMP/dialog.wav" --whisper-json "$TMP/out/$BASE.json" \
  --outdir "$TMP/anchor" --name anchored \
  --ref "Alice=$TMP/refs/Alice.wav" --expected-speakers Alice \
  > "$TMP/anchor.out" 2> "$TMP/anchor.log"
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  cat "$TMP/anchor.log" >&2
  fail "anchored diarization exited $RC (expected 0)"
fi

grep -q 'anchored clustering' "$TMP/anchor.log" \
  || { cat "$TMP/anchor.log" >&2; fail "--expected-speakers did NOT take the anchored clustering path"; }

# Anchoring needs per-turn voiceprints. A short clip gets them from one window over the
# whole file (#68); only --no-chunk would reach the whole-file path, and anchoring overrides it.
grep -q 'parallel diarization: 1 chunk(s)' "$TMP/anchor.log" \
  || { cat "$TMP/anchor.log" >&2; fail "--expected-speakers did not force the chunked path on a short file"; }

grep -q 'Alice:' "$TMP/anchor/anchored.speakers.txt" \
  || fail "anchored run did not name Alice in $TMP/anchor/anchored.speakers.txt"

ANCHOR_SIDECAR="$TMP/anchor/anchored.diarization.json"
[ -s "$ANCHOR_SIDECAR" ] || fail "anchored run wrote no sidecar: $ANCHOR_SIDECAR"

ANCHOR_TURNS="$(python3 -c '
import json,sys
d=json.load(open(sys.argv[1]))
a=d.get("anchors")
if not isinstance(a,dict):
    print("NOT-A-DICT:%r"%(a,)); raise SystemExit(0)
e=a.get("Alice")
if not isinstance(e,dict):
    print("NO-ALICE:%r"%(sorted(a),)); raise SystemExit(0)
print("%d %.3f"%(e["turns"], e["mean_cosine"]))' "$ANCHOR_SIDECAR")"
case "$ANCHOR_TURNS" in
  NOT-A-DICT:*|NO-ALICE:*) fail "sidecar $ANCHOR_SIDECAR has no anchors entry for Alice ($ANCHOR_TURNS)" ;;
esac
ANCHOR_N="${ANCHOR_TURNS%% *}"
[ "$ANCHOR_N" -gt 0 ] \
  || fail "sidecar anchors credits Alice with $ANCHOR_N turns, expected > 0"
echo "anchors: Alice claimed $ANCHOR_TURNS (turns, mean cosine)"

grep -q '"pass": "anchor"' "$ANCHOR_SIDECAR" \
  || fail "sidecar $ANCHOR_SIDECAR records no registry_matches entry with pass=anchor"
python3 "$REPO/test/check_sidecar_schema.py" "$ANCHOR_SIDECAR" \
  || fail "anchored sidecar $ANCHOR_SIDECAR failed the registry_matches/source schema check"

# An unknown expected speaker must be FATAL and must list the known names.
set +e
uv run --quiet --with "$SHERPA_SPEC" --with numpy python "$REPO/lib/diarize_sherpa.py" \
  "$TMP/dialog.wav" --whisper-json "$TMP/out/$BASE.json" \
  --outdir "$TMP/anchor" --name bogus \
  --ref "Alice=$TMP/refs/Alice.wav" --expected-speakers Alice,Nobody \
  > "$TMP/anchor_bad.out" 2> "$TMP/anchor_bad.log"
RC_BAD=$?
set -e
[ "$RC_BAD" -ne 0 ] \
  || fail "--expected-speakers Nobody (an unknown voice) exited 0; it must be fatal"
grep -q "unknown voice" "$TMP/anchor_bad.log" \
  || { cat "$TMP/anchor_bad.log" >&2; fail "the unknown --expected-speakers error does not say 'unknown voice'"; }
grep -q "Alice" "$TMP/anchor_bad.log" \
  || { cat "$TMP/anchor_bad.log" >&2; fail "the unknown --expected-speakers error does not list the known names"; }

echo "--expected-speakers OK"

# ---------------------------------------------------------------------------
# 9. Parallel chunked diarization must match the single-pass speaker set.
#    Forces the parallel path on the short clip via an explicit --chunk-seconds
#    and asserts it (a) took the parallel path and (b) recovered the same
#    speaker count as --no-chunk. Diarize-only (reuses the cached whisper json).
# ---------------------------------------------------------------------------
echo "-- checking parallel vs single-pass diarization --"

nspk() {  # num_speakers from the diarizer's final JSON line on stdout (arg: file)
  python3 -c 'import json,sys
data=None
for ln in open(sys.argv[1]):
    ln=ln.strip()
    if ln.startswith("{"):
        try:
            data=json.loads(ln)
        except Exception:
            pass
print(data.get("num_speakers","?") if data else "?")' "$1"
}

mkdir -p "$TMP/nochunk" "$TMP/chunk"
set +e
uv run --quiet --with "$SHERPA_SPEC" --with numpy python "$REPO/lib/diarize_sherpa.py" \
  "$TMP/dialog.wav" --whisper-json "$TMP/out/$BASE.json" \
  --outdir "$TMP/nochunk" --name d --num-speakers 2 --no-chunk \
  > "$TMP/nochunk.out" 2> "$TMP/nochunk.log"
RC_NC=$?
uv run --quiet --with "$SHERPA_SPEC" --with numpy python "$REPO/lib/diarize_sherpa.py" \
  "$TMP/dialog.wav" --whisper-json "$TMP/out/$BASE.json" \
  --outdir "$TMP/chunk" --name d --num-speakers 2 --chunk-seconds 15 --jobs 2 \
  > "$TMP/chunk.out" 2> "$TMP/chunk.log"
RC_CH=$?
set -e
[ "$RC_NC" -eq 0 ] || { cat "$TMP/nochunk.log" >&2; fail "no-chunk diarization exited $RC_NC"; }
[ "$RC_CH" -eq 0 ] || { cat "$TMP/chunk.log" >&2; fail "chunked diarization exited $RC_CH"; }

grep -q 'parallel diarization' "$TMP/chunk.log" \
  || { cat "$TMP/chunk.log" >&2; fail "the --chunk-seconds run did NOT take the parallel path (chunk-gate regressed)"; }

NC_N="$(nspk "$TMP/nochunk.out")"
CH_N="$(nspk "$TMP/chunk.out")"
[ "$NC_N" = "2" ] || fail "no-chunk diarization found $NC_N speakers, expected 2"
[ "$CH_N" = "2" ] || fail "chunked diarization found $CH_N speakers, expected 2"
[ "$NC_N" = "$CH_N" ] || fail "parallel ($CH_N) and single-pass ($NC_N) speaker counts differ"

echo "parallel vs single-pass OK ($CH_N speakers each)"

# ---------------------------------------------------------------------------
# 10. Output-artifact + format coverage. Zero extra cost: assert on the
#     section-6 run's outputs already sitting in "$TMP/out/$BASE.*". Every
#     documented format must exist and be non-empty, the human-facing speaker
#     cards must carry a real per-card header, and the diarization sidecar that
#     `relabel` reloads must be present.
# ---------------------------------------------------------------------------
echo "-- checking output artifacts + formats --"

for ext in srt vtt tsv json rttm; do
  [ -s "$TMP/out/$BASE.$ext" ] \
    || fail "missing or empty .$ext output: $TMP/out/$BASE.$ext (--format all + diarize must emit every format)"
done

CARDS="$TMP/out/$BASE.speaker-cards.txt"
[ -s "$CARDS" ] || fail "missing or empty speaker cards file: $CARDS"
grep -q 'talk time' "$CARDS" \
  || fail "speaker cards $CARDS carry no per-card 'N turns, HH:MM:SS talk time' header (card renderer regressed)"
grep -qE '(Alice|SPEAKER_[0-9]+).*talk time' "$CARDS" \
  || fail "speaker cards $CARDS have no card for a named or SPEAKER_NN cluster"

SIDECAR="$TMP/out/$BASE.diarization.json"
[ -s "$SIDECAR" ] \
  || fail "missing or empty diarization sidecar: $SIDECAR (relabel reloads this cached sidecar)"

# Issue #1 parts 2-3: the sidecar must carry machine-readable per-cluster match
# confidence and the source recording metadata, so a consumer needs no ffprobe.
grep -q '"registry_matches"' "$SIDECAR" \
  || fail "sidecar $SIDECAR has no registry_matches key (per-cluster match confidence regressed)"
grep -q '"source"' "$SIDECAR" \
  || fail "sidecar $SIDECAR has no source key (recording metadata regressed)"
python3 "$REPO/test/check_sidecar_schema.py" "$SIDECAR" \
  || fail "sidecar $SIDECAR failed the registry_matches/source schema check"

echo "output artifacts + formats OK"

# ---------------------------------------------------------------------------
# 11. `whosaid doctor` smoke — no audio, fast. Guards the v1.0.0 doctor
#     surface: it must still report BOTH the active speaker-embedding model
#     line AND the speaker-registry line, and the registry line must reflect
#     the exported temp WHOSAID_SPEAKER_DB (never the user's real registry).
#     rc is not decisive on its own — doctor rightly prints '✗' lines for
#     optional/missing deps — but it is reported in any failure message.
# ---------------------------------------------------------------------------
echo "-- checking doctor report --"

set +e
DOCTOR_OUT="$("$REPO/whosaid" doctor 2>&1)"
DOCTOR_RC=$?
set -e

grep -q 'speaker-embedding model' <<<"$DOCTOR_OUT" \
  || { printf '%s\n' "$DOCTOR_OUT" >&2; fail "doctor (rc=$DOCTOR_RC) did not report the speaker-embedding model line"; }
grep -q 'speaker registry:' <<<"$DOCTOR_OUT" \
  || { printf '%s\n' "$DOCTOR_OUT" >&2; fail "doctor (rc=$DOCTOR_RC) did not report the speaker-registry line"; }
grep -qF "$SPEAKER_DB" <<<"$DOCTOR_OUT" \
  || { printf '%s\n' "$DOCTOR_OUT" >&2; fail "doctor (rc=$DOCTOR_RC) registry line did not reflect the temp WHOSAID_SPEAKER_DB ($SPEAKER_DB)"; }

echo "doctor report OK (rc=$DOCTOR_RC)"

# ---------------------------------------------------------------------------
# 12. `--no-diarize` path — plain transcript only, no speaker attribution.
#     Proves diarization is actually skipped (not merely empty): the plain
#     transcript must be written, and NO .speakers.txt may exist. Fresh outdir
#     so it can't inherit section 6's outputs. Costs one extra Whisper pass on
#     the ~30s clip (acceptable).
# ---------------------------------------------------------------------------
echo "-- checking --no-diarize path --"

mkdir -p "$TMP/plain"
PLAIN_LOG="$TMP/plain.log"
set +e
WHOSAID_VOICE_REFS="$TMP/refs" "$REPO/whosaid" "$TMP/dialog.wav" -n plain --no-diarize -o "$TMP/plain" > "$PLAIN_LOG" 2>&1
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  echo "---- whosaid --no-diarize run log ----" >&2
  cat "$PLAIN_LOG" >&2
  fail "whosaid --no-diarize exited $RC (expected 0)"
fi

[ -s "$TMP/plain/plain.txt" ] \
  || fail "missing or empty plain transcript under --no-diarize: $TMP/plain/plain.txt"
[ ! -e "$TMP/plain/plain.speakers.txt" ] \
  || fail "--no-diarize still produced a speaker-labeled transcript ($TMP/plain/plain.speakers.txt) — diarization was NOT skipped"

echo "--no-diarize path OK"

# ---------------------------------------------------------------------------
# 12b. `whosaid reprocess` — a real ingested workspace, a transcript-only
#      (--no-save) label, then `reprocess --all`. The label must survive, the
#      Whisper json must be untouched, existing action-item ids must be stable,
#      the sidecar must carry the version stamp, and a backup must exist. The
#      action-items hook is a fixed script, so no network or LLM is involved.
# ---------------------------------------------------------------------------
echo "-- checking reprocess --"

export WHOSAID_VOICE_REFS="$TMP/refs"
WS="$TMP/ws"
AI_HOOK="$TMP/ai-hook.sh"
cat > "$AI_HOOK" <<'HOOK'
#!/bin/sh
cat >/dev/null
printf '# Action items\n\n- **Alice:** Draft the quarterly budget proposal for finance\n- **Bob:** Migrate the billing database to the new cluster\n'
HOOK
chmod +x "$AI_HOOK"

RP_LOG="$TMP/reprocess-ingest.log"
set +e
"$REPO/whosaid" ingest "$TMP/dialog.wav" --into "$WS" --speakers 2 --commitments \
  --engine hook --hook "$AI_HOOK" > "$RP_LOG" 2>&1
RC=$?
set -e
[ "$RC" -eq 0 ] || { cat "$RP_LOG" >&2; fail "reprocess section: ingest exited $RC"; }
MEETING="$(ls "$WS" | grep -E '^[0-9]{4}-' | head -n 1)"
[ -n "$MEETING" ] || fail "reprocess section: ingest made no dated meeting folder in $WS"
MF="$WS/$MEETING"
[ -s "$MF/transcript.speakers.txt" ] && [ -s "$MF/transcript.diarization.json" ] \
  || fail "reprocess section: ingest left no speaker transcript/sidecar in $MF"
[ -s "$MF/action-items.md" ] || fail "reprocess section: ingest left no action-items.md"

set +e
"$REPO/whosaid" roll-up "$WS" --action-items > "$TMP/reprocess-rollup.log" 2>&1
RC=$?
set -e
[ "$RC" -eq 0 ] || { cat "$TMP/reprocess-rollup.log" >&2; fail "reprocess section: roll-up exited $RC"; }
[ -s "$WS/_action-items.json" ] || fail "reprocess section: roll-up wrote no _action-items.json"
ids_of() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print("\n".join(sorted(i["id"]+" "+i["text"] for i in d["items"])))' "$1"; }
IDS_BEFORE="$(ids_of "$WS/_action-items.json")"
[ -n "$IDS_BEFORE" ] || fail "reprocess section: the corpus has no action items to track"

# Transcript-only label on one cluster (prefer one still carrying its raw id).
CLUSTER="$(python3 -c '
import json, sys
n = json.load(open(sys.argv[1]))["names"]
raw = [k for k, v in sorted(n.items()) if k == v]
print((raw or sorted(n))[0])' "$MF/transcript.diarization.json")"
set +e
"$REPO/whosaid" relabel "$MF/transcript" "$CLUSTER=Zaphod" --no-save --note "e2e label" > "$TMP/reprocess-relabel.log" 2>&1
RC=$?
set -e
[ "$RC" -eq 0 ] || { cat "$TMP/reprocess-relabel.log" >&2; fail "reprocess section: relabel --no-save exited $RC"; }
grep -q 'Zaphod' "$MF/transcript.speakers.txt" || fail "reprocess section: --no-save label not in speakers.txt before reprocess"

JSON_SHA_BEFORE="$(shasum "$MF/transcript.json" | awk '{print $1}')"
RP_RUN_LOG="$TMP/reprocess-run.log"
set +e
"$REPO/whosaid" reprocess "$WS" --all --speakers 2 --engine hook --hook "$AI_HOOK" > "$RP_RUN_LOG" 2>&1
RC=$?
set -e
if [ "$RC" -ne 0 ]; then
  echo "---- whosaid reprocess log ----" >&2
  cat "$RP_RUN_LOG" >&2
  fail "whosaid reprocess --all exited $RC (expected 0)"
fi
BK="$(ls -d "$WS"/_reprocess-backups/"$MEETING"/*/ 2>/dev/null | head -n 1)"
[ -n "$BK" ] && [ -s "${BK}transcript.speakers.txt" ] && [ -s "${BK}transcript.diarization.json" ] \
  || { cat "$RP_RUN_LOG" >&2; fail "reprocess did not leave a backup under $WS/_reprocess-backups/$MEETING/"; }
grep -q 'Zaphod' "$MF/transcript.speakers.txt" \
  || { cat "$RP_RUN_LOG" >&2; fail "the --no-save label was lost by reprocess"; }
[ "$(shasum "$MF/transcript.json" | awk '{print $1}')" = "$JSON_SHA_BEFORE" ] \
  || fail "reprocess changed the Whisper transcript json"
IDS_AFTER="$(ids_of "$WS/_action-items.json")"
[ "$IDS_AFTER" = "$IDS_BEFORE" ] \
  || { echo "before: $IDS_BEFORE" >&2; echo "after:  $IDS_AFTER" >&2; fail "reprocess changed the action-item ids/texts in _action-items.json"; }
python3 "$REPO/test/check_sidecar_schema.py" "$MF/transcript.diarization.json" > "$TMP/reprocess-schema.log" 2>&1 \
  || { cat "$TMP/reprocess-schema.log" >&2; fail "reprocessed sidecar failed the schema check (whosaid_version?)"; }
python3 -c '
import json, re, sys
v = json.load(open(sys.argv[1])).get("whosaid_version")
want = re.search(r"__version__ = \"([^\"]+)\"", open(sys.argv[2]).read()).group(1)
sys.exit(0 if v == want else 1)' "$MF/transcript.diarization.json" "$REPO/lib/__init__.py" \
  || fail "sidecar whosaid_version does not match lib/__init__.py"

DRY_OUT="$("$REPO/whosaid" reprocess "$WS" --dry-run 2>/dev/null)" || fail "reprocess --dry-run exited non-zero"
grep -q '(0 likely)' <<<"$DRY_OUT" \
  || { printf '%s\n' "$DRY_OUT" >&2; fail "reprocess --dry-run did not report 0 likely after a reprocess"; }

grep -E "^$MEETING: " "$RP_RUN_LOG" || true  # per-meeting summary (temp dir is deleted on PASS)
echo "reprocess OK (cluster $CLUSTER kept 'Zaphod'; $(printf '%s\n' "$IDS_AFTER" | wc -l | tr -d ' ') item id(s) stable)"

# ---------------------------------------------------------------------------
# 13. Isolation proof: the user's REAL registry was never touched.
# ---------------------------------------------------------------------------
REAL_DB_AFTER=""
[ -f "$REAL_DB" ] && REAL_DB_AFTER="$(shasum "$REAL_DB" | awk '{print $1}')"
[ "$REAL_DB_BEFORE" = "$REAL_DB_AFTER" ] \
  || fail "the user's real speaker registry ($REAL_DB) changed during the test — isolation broke"

PASS=1

echo ""
echo "== PASS =="
echo "speaker turns:     $TURN_COUNT"
echo "speakers detected: $SPEAKER_LABELS"
echo "(temp dir $TMP will be removed on exit)"
