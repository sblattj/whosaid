#!/usr/bin/env python3
"""
Offline test for lib/live.py (`whosaid live`, issue #131): the in-progress WAV
header walk, chunking at quiet points, the silence gate, following two growing
legs (me = mic, them = app) to the end of a capture, and the reader the MCP tool
uses. A stand-in transcriber replaces Whisper; no model, no audio playback.

Run: uv run --with numpy python test/live_test.py
"""
import json
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import live  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def header(fllr: bool = True) -> bytes:
    """A WAV header as a writer leaves it mid-recording: placeholder sizes, an
    FLLR padding chunk before 'data' (so the data offset is not 44)."""
    fmt = struct.pack("<HHIIHH", 1, 1, live.RATE, live.RATE * 2, 2, 16)
    out = b"RIFF" + struct.pack("<I", 0) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
    if fllr:
        out += b"FLLR" + struct.pack("<I", 30) + b"\0" * 30
    return out + b"data" + struct.pack("<I", 0)


def pcm(seconds: float, loud: bool) -> bytes:
    n = int(seconds * live.RATE)
    if not loud:
        return np.zeros(n, dtype="<i2").tobytes()
    t = np.arange(n) / live.RATE
    return (np.sin(2 * np.pi * 220 * t) * 8000).astype("<i2").tobytes()


# ---- header walk ----
h = header()
check(live.data_offset(h) == len(h), f"data offset found past FLLR: {live.data_offset(h)} vs {len(h)}")
check(live.data_offset(header(fllr=False)) == 44, "plain header: 44")
check(live.data_offset(b"junk" * 10) is None, "not a WAV: None")

# ---- chunking: both legs cut at one shared quiet point ----
def leg_with(speaker, data):
    leg = live.Leg(Path("/nonexistent"), speaker)
    leg.offset, leg.pending = 44, data
    return leg


mic = leg_with("me", pcm(18, True) + pcm(0.6, False) + pcm(3, True))
app = leg_with("them", pcm(21.6, False))
check(live.take_chunks([mic, app], 30, final=False) is None, "under chunk length: wait")
got = live.take_chunks([mic, app], 20, final=False)
cut = len(got["me"][1]) / live.RATE
check(got["me"][0] == 0 and 18.0 <= cut <= 18.6, f"cut lands in the quiet gap: {cut:.2f}s")
check(len(got["them"][1]) == len(got["me"][1]), "the app leg is cut at the same point")
check(mic.pending_start == app.pending_start == len(got["me"][1]), "remainders keep their sample position")
rest = live.take_chunks([mic, app], 20, final=True)
check(len(rest["me"][1]) + len(got["me"][1]) == int(21.6 * live.RATE), "final flush takes the rest")
check(live.take_chunks([mic, app], 20, final=True) is None, "nothing left after the flush")
check(live.rms(np.zeros(100, dtype=np.float32)) < live.RMS_FLOOR, "silence is under the floor")

# ---- bleed: the other side heard through the speakers is not 'me' ----
loud = np.frombuffer(pcm(2, True), dtype="<i2").astype(np.float32) / 32768.0
bleed = live.mask_bleed(loud * 0.05, loud)            # mic = app 26 dB down: speaker bleed
check(live.rms(bleed) < live.RMS_FLOOR, "speaker bleed on the mic is silenced")
own = live.mask_bleed(loud, np.zeros_like(loud))      # app silent: the local voice
check(np.array_equal(own, loud), "the local voice is kept")

# ---- speech islands: the masked mic is cut down to your voice ----
tone = np.frombuffer(pcm(1, True), dtype="<i2").astype(np.float32) / 32768.0
gap = np.zeros(5 * live.RATE, dtype=np.float32)
sparse = np.concatenate([gap, tone, gap, tone, gap])           # 2 s of voice in 17 s
small, runs = live.compact(sparse)
check(2 * live.RATE <= len(small) <= 3 * live.RATE, f"long silences cut down: {len(small) / live.RATE:.2f}s")
check(abs(live.original_time(runs, 0.2) - 5.05) < 0.11, f"time maps back: {live.original_time(runs, 0.2):.2f}")
check(abs(live.original_time(runs, len(small) / live.RATE - 0.2) - 11.8) < 0.2, "second island maps back")
check(live.compact(np.zeros(100, dtype=np.float32))[1] == [], "all silence: nothing left")

# ---- Whisper's guesses are dropped ----
ok = {"text": " We ship the fix on Friday.", "no_speech_prob": 0.05, "avg_logprob": -0.3, "compression_ratio": 1.2}
check(live.keep_segment(ok), "a confident line is kept")
for bad, why in ((dict(ok, text=" you"), "'you' alone"), (dict(ok, text=" Thank you."), "'Thank you.' alone"),
                 (dict(ok, text=" ."), "punctuation only"), (dict(ok, avg_logprob=-1.4), "a low-confidence guess"),
                 (dict(ok, compression_ratio=3.1), "a decoding loop"), (dict(ok, no_speech_prob=0.9), "no speech")):
    check(not live.keep_segment(bad), f"dropped: {why}")
prior = [{"t": i, "who": "me", "text": "I have a call."} for i in range(2)]
check(live.repeated(prior, "me", "I have a call"), "the same short line again is a loop")
check(not live.repeated(prior, "them", "I have a call."), "the other leg saying it is not")

# a mic chunk with only a blip of your voice is not sent at all
blip = np.concatenate([np.zeros(10 * live.RATE, dtype=np.float32), tone[: live.RATE // 4]])
sent = []
live.transcribe_chunks({"me": (0, blip), "them": (0, np.zeros_like(blip))},
                       lambda x: sent.append(len(x)) or [], [])
check(sent == [], "a quarter second of mic is not sent to Whisper")

# ---- follow a capture: mic speaks, app is silent, then the capture ends ----
calls = []


def fake_transcribe(samples):
    calls.append(len(samples))
    return [{"start": 0.5, "text": f" said {len(calls)}", "no_speech_prob": 0.01},
            {"start": 1.0, "text": " Thank you.", "no_speech_prob": 0.9}]


with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    cap, into = d / "whosaid-record-app.X", d / "rec"
    cap.mkdir()
    for name in ("mic.wav", "app.wav"):
        (cap / name).write_bytes(header())

    def writer():
        for _ in range(3):
            with open(cap / "mic.wav", "ab") as fh:
                fh.write(pcm(4, True) + pcm(0.5, False))
            with open(cap / "app.wav", "ab") as fh:
                fh.write(pcm(4.5, False))
            time.sleep(0.15)

    th = threading.Thread(target=writer)
    th.start()
    md = live.follow(cap, into, fake_transcribe, chunk_seconds=5, poll_seconds=0.05, ended_after=0.8)
    th.join()
    check(md is not None and md.exists(), "follow returns the transcript path")
    text = md.read_text()
    check("me: said" in text, f"mic speech is 'me': {text}")
    check("them:" not in text, "a silent app leg adds nothing (no Whisper call, no phantom lines)")
    check("Thank you." not in text, "no-speech segments are dropped")
    check("(call ended)" in text, "the end is marked")
    check(12 * live.RATE <= sum(calls) < 13.5 * live.RATE,
          f"all 12 s of mic speech sent once, the silences between cut short: {sum(calls)}")
    meta, entries = live.read_entries(md.with_suffix(".jsonl"))
    check(meta["ended"] is True and all(e["who"] == "me" for e in entries), "jsonl meta + entries")
    check(entries == sorted(entries, key=lambda e: e["t"]), "lines in time order")
    check(sorted(e["n"] for e in entries) == list(range(len(entries))),
          f"each line is numbered once, in the order it was made (the follow cursor): {entries}")
    check(list(cap.iterdir()) and (cap / "mic.wav").exists(), "the capture folder is left untouched")

    # ---- reader (MCP tool + `live show`) ----
    r = live.latest_session(into)
    check(r["ok"] and r["ended"] and not r["active"] and "me: said" in r["transcript"], f"latest_session: {r}")
    jl = md.with_suffix(".jsonl")
    lines = [json.dumps({"meta": {"started": time.time(), "ended": False, "updated": time.time()}})]
    lines += [json.dumps({"t": t, "clock": "00:00:00", "who": "them", "text": f"at {t}"}) for t in (0, 300, 600)]
    jl.write_text("\n".join(lines) + "\n")
    r = live.latest_session(into, minutes=6)
    check(r["active"] and r["lines"] == 2 and "at 0" not in r["transcript"], f"last N minutes, live: {r}")
    check(not live.latest_session(d / "none")["ok"], "no session: ok=false with a hint")

# ---- browser capture (#record --browser): discovered, bridged from webm, cleaned up ----
import shutil as _sh  # noqa: E402
import subprocess as _sp  # noqa: E402

with tempfile.TemporaryDirectory() as d:
    d = Path(d)
    old_tmp = live.os.environ.get("TMPDIR")
    live.os.environ["TMPDIR"] = str(d)
    try:
        app_dir, br = d / "whosaid-record-app.A", d / "whosaid-browser-abc"
        app_dir.mkdir(); br.mkdir()
        (br / "capture.webm").write_bytes(b"\x1aE\xdf\xa3")
        check(set(live.capture_dirs()) == {app_dir, br}, f"both recorder kinds found: {live.capture_dirs()}")
        check(live.is_browser_capture(br) and not live.is_browser_capture(app_dir), "browser capture told apart")
        check(live.active_capture() == br, "a fresh webm is the active capture")
    finally:
        if old_tmp is None:
            live.os.environ.pop("TMPDIR", None)
        else:
            live.os.environ["TMPDIR"] = old_tmp

argv = live.bridge_cmd(Path("/c/capture.webm"), Path("/b"), 2)
check(argv[argv.index("-follow") + 1] == "1" and "file:/c/capture.webm" in argv, f"ffmpeg follows the growing webm: {argv}")
check("pan=mono|c0=c1" in argv[argv.index("-filter_complex") + 1] and argv.index("/b/app.wav") < argv.index("/b/mic.wav"),
      "right channel (tab) -> app.wav, left (mic) -> mic.wav")
mono = live.bridge_cmd(Path("/c/capture.webm"), Path("/b"), 1)
check("/b/app.wav" in mono and "/b/mic.wav" not in mono, "--no-mic capture: tab only, as app.wav")

if _sh.which("ffmpeg"):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        br, into = d / "whosaid-browser-xyz", d / "rec"
        br.mkdir()
        # 6 s stereo webm/opus: left (mic) = tone, right (tab) = silence
        _sp.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                 "-f", "lavfi", "-i", "sine=f=220:d=6:sample_rate=48000",
                 "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=6",
                 "-filter_complex", "[0:a][1:a]amerge=inputs=2[a]", "-map", "[a]", "-t", "6",
                 "-c:a", "libopus", str(br / "capture.webm")], check=True)
        check(live.webm_channels(br / "capture.webm") == 2, "stereo browser capture probed")
        seen, bridges = [], []
        real_popen = live.subprocess.Popen

        def spy_popen(argv, **kw):
            bridges.append(Path(argv[-1]).parent)
            return real_popen(argv, **kw)

        def tx(samples):
            seen.append(len(samples))
            return [{"start": 0.2, "text": " hello from the mic", "no_speech_prob": 0.01}]

        md = live.follow_browser(br, into, tx, chunk_seconds=3, poll_seconds=0.05,
                                 ended_after=1.5, popen=spy_popen)
        check(md is not None and "me: hello from the mic" in md.read_text(), f"browser mic leg transcribed as me: {md and md.read_text()}")
        check("them:" not in md.read_text(), "silent tab leg adds nothing")
        check(bridges and not bridges[0].exists(), "bridge folder removed after the call")
        check((br / "capture.webm").exists(), "the recorder's webm is left untouched")
        check(not bridges[0].name.startswith(("whosaid-record-app.", "whosaid-browser-")),
              "bridge folder is never mistaken for a recorder capture")

# ---- live status --json (macOS app): newest session, no text, exit 0 ----
import contextlib, io  # noqa: E402
with tempfile.TemporaryDirectory() as d:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = live.main(["status", "--json", "--into", d])
    r = json.loads(buf.getvalue())
    check(rc == 0 and r["ok"] is False and "hint" in r, f"status --json with no session: {r}")
    jl = Path(d) / live.LIVE_DIR / "20261029T150000.jsonl"
    jl.parent.mkdir()
    now = time.time()
    jl.write_text(json.dumps({"meta": {"started": now - 60, "ended": False, "updated": now}}) + "\n"
                  + json.dumps({"t": 1, "clock": "00:00:01", "who": "me", "text": "hello"}) + "\n")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = live.main(["status", "--json", "--into", d])
    r = json.loads(buf.getvalue())
    check(rc == 0 and r["ok"] and r["active"] and r["lines"] == 1 and "transcript" not in r
          and r["jsonl"].endswith(".jsonl") and r["updated"], f"status --json, live session: {r}")

# ---- live status: a quiet transcript stays active while the recorder still runs (observed stall) ----
with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as tmp:
    import os  # noqa: E402
    old_tmp = os.environ.get("TMPDIR")
    os.environ["TMPDIR"] = tmp
    try:
        jl = Path(d) / live.LIVE_DIR / "20261119T110454.jsonl"
        jl.parent.mkdir()
        old = time.time() - 600
        jl.write_text(json.dumps({"meta": {"started": old - 60, "ended": False, "updated": old}}) + "\n")
        check(not live.latest_session(Path(d))["active"], "stale transcript, no recorder: not active")
        cap = Path(tmp) / "whosaid-browser-abc"
        cap.mkdir()
        (cap / live.ALIVE_NAME).touch()
        check(live.latest_session(Path(d))["active"], "stale transcript but recorder heartbeat fresh: active")
        os.utime(cap / live.ALIVE_NAME, (old, old))
        check(not live.latest_session(Path(d))["active"], "old heartbeat: not active")
    finally:
        if old_tmp is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old_tmp

# ---- follow: a transcriber slower than real time never falls more than MAX_BEHIND_S behind ----
legs = [live.Leg(Path("/x/mic.wav"), "me"), live.Leg(Path("/x/app.wav"), "them")]
for leg, secs in zip(legs, (300, 290)):
    leg.offset, leg.pending_start = 44, 1000
    leg.pending = b"\x01\x00" * int(secs * live.RATE)
check(live.catch_up(legs, 20.0) == 300.0, "backlog over the cap is reported")
check(len(legs[0].pending) // 2 == 20 * live.RATE and legs[0].pending_start == 1000 + 280 * live.RATE,
      f"longest leg keeps the newest 20 s: {len(legs[0].pending) // 2}")
check(legs[1].pending_start == legs[0].pending_start and len(legs[1].pending) // 2 == 10 * live.RATE,
      "both legs cut at one shared point")
check(live.catch_up(legs, 20.0) == 0.0, "under the cap: nothing cut")
# ---- decoder loop guard: a model whose decode never advances is cut, the chunk yields nothing ----
class LoopModel:
    passes = 0

    def decode(self, *a, **k):
        LoopModel.passes += 1
        return "seg"


lm = LoopModel()


def looping(samples):
    while True:  # mlx_whisper's seek += 0 case: the same window decoded forever
        lm.decode()


def fine(samples):
    lm.decode()
    return [{"text": "ok"}]


guard = live.bounded(fine, lambda: lm)
check(guard(np.zeros(20 * live.RATE, dtype=np.float32)) == [{"text": "ok"}], "guard passes a normal call through")
guard = live.bounded(looping, lambda: lm)
LoopModel.passes = 0
check(guard(np.zeros(20 * live.RATE, dtype=np.float32)) == [], "endless decode loop is cut: chunk yields no lines")
check(LoopModel.passes == live.decode_budget(20 * live.RATE), f"cut right after the budget: {LoopModel.passes}")
check(guard(np.zeros(20 * live.RATE, dtype=np.float32)) == [], "the guard re-arms for the next chunk")
check(live.decode_budget(20 * live.RATE) < live.decode_budget(70 * live.RATE), "budget grows with windows")
check(live.FALLBACK_TEMPS[0] == 0.0 and len(live.FALLBACK_TEMPS) <= 2, f"live Whisper fallback bounded: {live.FALLBACK_TEMPS}")

# ---- model: cached repo loads with no network; a flaky fetch is retried ----
calls = []


def cached(repo_id, local_files_only=False):
    calls.append(local_files_only)
    if not local_files_only:
        raise AssertionError("network used for a cached model")
    return "/cache/" + repo_id


check(live.resolve_model("org/m", download=cached) == "/cache/org/m" and calls == [True],
      f"cached model resolves offline: {calls}")

calls, waits = [], []


def flaky(repo_id, local_files_only=False):
    calls.append(local_files_only)
    if local_files_only:
        raise FileNotFoundError("not cached")
    if calls.count(False) < 2:
        raise ConnectionError("Broken pipe")
    return "/fresh/" + repo_id


check(live.resolve_model("org/m", download=flaky, sleep=waits.append) == "/fresh/org/m"
      and calls == [True, False, False] and waits == [live.MODEL_FETCH_BACKOFF],
      f"uncached model retries a dropped download: {calls} {waits}")


def down(repo_id, local_files_only=False):
    raise ConnectionError("Broken pipe")


try:
    live.resolve_model("org/m", download=down, sleep=lambda s: None)
    check(False, "a download that never works should raise")
except ConnectionError:
    check(True, "gives up after MODEL_FETCH_TRIES")
with tempfile.TemporaryDirectory() as d:
    check(live.resolve_model(d, download=down) == d, "a local path is used as is")

# ---- CLI: bare `whosaid live --flags` means run; a missing --capture fails ----
live.cmd_run = lambda a: ("run", a.once, a.capture)
check(live.main(["--once", "--capture", "/x"]) == ("run", True, "/x"), "bare flags parse as run")
check(live.main([]) == ("run", False, None), "no args = run")

print(f"PASS: live_test ({CHECKS} checks)")
