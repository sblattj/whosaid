#!/usr/bin/env python3
"""
live.py: a live transcript of the call being recorded (`whosaid live`, issue #131).

  run    Follow the active `record --app` or `record --browser` capture (autorecord
         included): every --chunk-seconds read the new audio from its growing
         mic.wav and app.wav (a browser capture's capture.webm is decoded into
         those two legs by an ffmpeg -follow bridge),
         transcribe it locally with MLX Whisper, or NVIDIA Parakeet with --asr parakeet
         (#235; the model loads once), and append
         "me:" / "them:" lines with wall-clock times to
         <into>/.live/<start>.md and <start>.jsonl. Keeps following until the
         capture ends, then waits for the next one (--once: exit instead).
  show   Print the newest live transcript, or its last --minutes N.
  follow Print each new line of the newest live transcript once, as it is written,
         then `ended` (#187). The files are rewritten whole each update, so it reads
         the .jsonl with a cursor (see "follow" below), never tails the .md.

Left/right are known, so "me" (your mic) and "them" (the meeting app) need no
diarization; names come from the normal post-call pipeline, which this does not
change. The mic also hears the other side through the speakers, so mic frames
not clearly louder than the app are silenced first (the post-call rule). Silent chunks and no-speech segments are skipped (Whisper invents
"Thank you." from silence), and chunks are cut at the quietest moment near the
boundary so words are not split. The capture folder is only ever read: files are
opened read-only and kept open, so audio written just before the recorder
deletes the folder is still read.

Reading (latest_session, read_entries) is stdlib only, for the MCP server;
following needs numpy and mlx-whisper (`whosaid live` runs it under uv).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

RATE = 16_000            # record_app.swift writes 16 kHz mono 16-bit PCM per leg
BYTES_PER_SEC = RATE * 2
LEGS = (("mic", "me"), ("app", "them"))
LIVE_DIR = ".live"
DEFAULT_INTO = Path.home() / "Recordings"
DEFAULT_MODEL = "mlx-community/whisper-large-v3-turbo"
ASR_BACKENDS = ("whisper", "parakeet")  # --asr / WHOSAID_LIVE_ASR (#235); whisper stays the default
DEFAULT_PARAKEET_MODEL = "mlx-community/parakeet-tdt-0.6b-v2"  # v3 (multilingual) is worse on English
BOOST_BEAM = 5           # word boosting needs beam search; 5 is what the #235 benchmark measured
BOOST_WEIGHT = 1.0       # #235: higher weights fixed slightly more terms but inserted far more false ones
PARAKEET_SEG_GAP = 0.6   # a pause this long starts a new Parakeet segment
PARAKEET_SEG_MAX = 12.0  # and no segment runs longer than this (Whisper-sized, for naming)
RMS_FLOOR = 0.004        # about -48 dBFS: below it a chunk is silence, not sent to Whisper
NO_SPEECH_MAX = 0.6      # segments Whisper itself rates as probably silence are dropped
LOGPROB_MIN = -1.0       # Whisper's own fallback bar: a lower average log-prob is a guess
COMPRESSION_MAX = 2.4    # Whisper's own fallback bar: text this repetitive is a loop
MIN_LOCAL_SECONDS = 0.8  # a mic chunk with less of your own voice than this is not sent
MIN_PLACE_SECONDS = 0.6  # a line shorter than this is embedded with the speech around it (speech_island)
GAP_KEEP = 0.3           # silence kept between your speech islands once the rest is cut out
REPEAT_WINDOW = 4        # the same short text as one of a leg's last few lines is a loop
# what Whisper says to silence and noise; never kept on its own
HALLUCINATIONS = frozenset({"you", "thank you", "thanks", "thank you so much", "thanks for watching",
                            "thank you for watching", "the", "bye", "i", "s", "so", "and", "to", "a"})
ENDED_AFTER = 20.0       # no growth on any leg for this long = the capture is over
ACTIVE_WINDOW = 90.0     # a session written within this many seconds counts as live
ACCOUNT_RETRY_SECONDS = 30.0  # a call's account not known yet: look again this often during the call
ACCOUNT_TRIES = 4             # ... at most this many more times
LOCAL_MARGIN_DB = 15.0   # same bleed rule as stereo_channels.py (mic this far over the app = you)
SILENCE_DB = -60.0


def log(msg: str) -> None:
    print(f"{datetime.now():%H:%M:%S} live: {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- capture discovery

BROWSER_WEBM = "capture.webm"  # record_browser.py: one stereo webm/opus, L = mic, R = tab audio
ALIVE_NAME = "alive"           # record_browser.py heartbeat (D120): equals record_browser.ALIVE_NAME
ALIVE_FRESH = 10.0             # a heartbeat this recent means the recorder still runs


def capture_dirs() -> list[Path]:
    """Recorder temp folders: `record --app` (whosaid-record-app.*, two WAV legs) and
    `record --browser` (whosaid-browser-*, one growing capture.webm)."""
    tmp = os.environ.get("TMPDIR") or "/tmp"
    pats = ("whosaid-record-app.*", "whosaid-browser-*")
    return [Path(p) for pat in pats for p in glob.glob(os.path.join(tmp, pat)) if os.path.isdir(p)]


def is_browser_capture(d: Path) -> bool:
    return (d / BROWSER_WEBM).exists() and not (d / "app.wav").exists()


def active_capture(fresh: float = 15.0) -> Path | None:
    """The newest recorder temp folder whose audio grew in the last `fresh` seconds."""
    now = time.time()
    best, best_m = None, 0.0
    for d in capture_dirs():
        for name in ("app.wav", "mic.wav", BROWSER_WEBM):
            try:
                m = (d / name).stat().st_mtime
            except OSError:
                continue
            if now - m <= fresh and m > best_m:
                best, best_m = d, m
    return best


def data_offset(head: bytes) -> int | None:
    """Byte offset of the PCM data in a WAV that may still be written: the RIFF
    and data sizes are placeholders until the writer closes it, so walk the
    chunks (fmt, FLLR padding, ...) to the 'data' id instead of trusting them."""
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    pos = 12
    while pos + 8 <= len(head):
        cid, size = head[pos:pos + 4], int.from_bytes(head[pos + 4:pos + 8], "little")
        if cid == b"data":
            return pos + 8
        pos += 8 + size + (size & 1)
    return None


class Leg:
    """One growing WAV, read incrementally from a read-only handle."""

    def __init__(self, path: Path, speaker: str):
        self.path, self.speaker = path, speaker
        self.fh = None
        self.offset: int | None = None
        self.read_bytes = 0       # PCM bytes consumed so far
        self.pending = b""        # PCM not yet transcribed
        self.pending_start = 0    # sample index of pending[0]
        self.last_growth = time.monotonic()

    def poll(self) -> int:
        """Read whatever was appended; returns the number of new bytes."""
        if self.fh is None:
            try:
                self.fh = open(self.path, "rb")
            except OSError:
                return 0
        if self.offset is None:
            self.fh.seek(0)
            self.offset = data_offset(self.fh.read(65536))
            if self.offset is None:
                return 0
        self.fh.seek(self.offset + self.read_bytes)
        new = self.fh.read()
        new = new[: len(new) - (len(new) % 2)]  # whole samples only
        if new:
            self.read_bytes += len(new)
            self.pending += new
            self.last_growth = time.monotonic()
        return len(new)

    def close(self) -> None:
        if self.fh:
            self.fh.close()
            self.fh = None


# ---------------------------------------------------------------- chunking + ASR

def quiet_cut(samples, search: int) -> int:
    """Index in the last `search` samples where a 200 ms window is quietest."""
    import numpy as np
    n = len(samples)
    lo = max(0, n - search)
    win = RATE // 5
    best, best_e = n, None
    for start in range(lo, n - win, win // 2):
        e = float(np.mean(samples[start:start + win] ** 2))
        if best_e is None or e < best_e:
            best, best_e = start + win // 2, e
    return best


def take_chunks(legs: list[Leg], chunk_seconds: float, final: bool) -> dict | None:
    """{speaker: (start_sample, float32 samples)} for every open leg, cut at one
    shared point (both legs share a timeline), or None when not enough is buffered."""
    import numpy as np
    open_legs = [leg for leg in legs if leg.offset is not None]
    if not open_legs:
        return None
    sizes = [len(leg.pending) // 2 for leg in open_legs]
    have = min(sizes)
    if final or max(sizes) - have > 2 * chunk_seconds * RATE:  # a stalled leg must not hold up the other
        have = max(sizes)
    if have == 0 or (not final and have < chunk_seconds * RATE):
        return None
    arrs = {leg.speaker: np.frombuffer(leg.pending[: have * 2], dtype="<i2").astype(np.float32) / 32768.0
            for leg in open_legs}
    if final:
        cut = have
    else:
        mix = np.zeros(have, dtype=np.float32)
        for a in arrs.values():
            mix[: len(a)] += a
        cut = quiet_cut(mix, search=4 * RATE)
    out = {}
    for leg in open_legs:
        a = arrs[leg.speaker][:cut]
        out[leg.speaker] = (leg.pending_start, a)
        leg.pending = leg.pending[len(a) * 2:]
        leg.pending_start += len(a)
    return out


def mask_bleed(mic, app):
    """The mic with every 100 ms frame zeroed unless it is clearly the local voice.

    The mic also hears the other side through the speakers. Same rule as the
    post-call stereo attribution (stereo_channels.py): a frame is local only when
    the mic is LOCAL_MARGIN_DB louder than the app; one frame of padding on each
    side keeps word edges."""
    import numpy as np
    if app is None or not len(app):
        return mic
    app = np.pad(app, (0, max(0, len(mic) - len(app))))[: len(mic)]
    frame = RATE // 10
    n = (len(mic) + frame - 1) // frame
    local = np.zeros(n, dtype=bool)
    for i in range(n):
        m, r = mic[i * frame:(i + 1) * frame], app[i * frame:(i + 1) * frame]
        local[i] = db(m) >= SILENCE_DB and db(m) - db(r) >= LOCAL_MARGIN_DB
    keep = local.copy()
    keep[1:] |= local[:-1]
    keep[:-1] |= local[1:]
    out = mic.copy()
    for i in np.flatnonzero(~keep):
        out[i * frame:(i + 1) * frame] = 0.0
    return out


def compact(samples, keep: float = GAP_KEEP):
    """Cut every all-zero stretch longer than `keep` seconds down to `keep` seconds.

    The masked mic is mostly zeros with short islands of your voice; 20 s of that
    makes Whisper invent words and loop. Returns the shorter samples and the runs
    [(compact_start, original_start, length)] that map a time back."""
    import numpy as np
    n, k = len(samples), int(keep * RATE)
    nz = np.flatnonzero(samples)
    if not len(nz):
        return samples[:0], []
    runs, parts, pos = [], [], 0
    gaps = np.flatnonzero(np.diff(nz) > k)
    starts = np.concatenate(([nz[0]], nz[gaps + 1]))
    ends = np.concatenate((nz[gaps], [nz[-1]])) + 1
    for a, b in zip(starts, ends):
        a, b = max(0, a - k // 2), min(n, b + k // 2)
        if parts and a < runs[-1][1] + runs[-1][2]:
            a = runs[-1][1] + runs[-1][2]
        if b <= a:
            continue
        runs.append((pos, int(a), int(b - a)))
        parts.append(samples[a:b])
        pos += b - a
    return np.concatenate(parts), runs


def original_time(runs, t: float) -> float:
    """Seconds in the compacted samples -> seconds in the original chunk."""
    x = t * RATE
    for cs, os_, ln in runs:
        if x < cs + ln:
            return (os_ + max(0.0, x - cs)) / RATE
    cs, os_, ln = runs[-1]
    return (os_ + ln) / RATE


def norm_text(text: str) -> str:
    return " ".join("".join(c for c in text.lower() if c.isalnum() or c in " '").split())


def keep_segment(seg: dict) -> bool:
    """False for what Whisper produces from silence, noise or a decoding loop."""
    text = norm_text(seg.get("text") or "")
    if sum(c.isalpha() for c in text) < 2 or text in HALLUCINATIONS:
        return False
    if float(seg.get("no_speech_prob") or 0) > NO_SPEECH_MAX:
        return False
    if seg.get("avg_logprob") is not None and float(seg["avg_logprob"]) < LOGPROB_MIN:
        return False
    if seg.get("compression_ratio") is not None and float(seg["compression_ratio"]) > COMPRESSION_MAX:
        return False
    return True


def repeated(entries: list[dict], who: str, text: str) -> bool:
    """The same short text as one of this leg's last few lines: a decoding loop."""
    key = norm_text(text)
    if len(key.split()) > 8:
        return False
    recent = [e for e in entries[-4 * REPEAT_WINDOW:] if e["who"] == who][-REPEAT_WINDOW:]
    return any(norm_text(e["text"]) == key for e in recent)


def transcribe_chunks(chunks: dict, transcribe, prior: list[dict], voices=None) -> list[dict]:
    """New {t, who, text} lines from one cut of both legs. Your mic has the other
    side's bleed masked out and only your speech islands are sent. With `voices`
    (live_voices.Voices), each "them" line also gets the running voice it sounds like."""
    import numpy as np
    out: list[dict] = []
    for who, (start, samples) in chunks.items():
        runs = None
        if who == "me":
            samples = mask_bleed(samples, chunks.get("them", (0, None))[1])
            if np.count_nonzero(samples) < MIN_LOCAL_SECONDS * RATE:
                continue
            samples, runs = compact(samples)
        if rms(samples) < RMS_FLOOR:
            continue
        for seg in transcribe(samples):
            text = (seg.get("text") or "").strip()
            if not keep_segment(seg) or repeated(prior + out, who, text):
                continue
            off = float(seg.get("start") or 0)
            t = start / RATE + (original_time(runs, off) if runs else off)
            if voices is None or who != "them":
                out.append({"t": round(t, 2), "who": who, "text": text})
                continue
            out.extend(placed_lines(seg, text, off, start / RATE, samples, voices, transcribe))
    return out


def split_words(seg: dict, at: float) -> list[tuple[float, float, str]] | None:
    """The segment's words cut at `at` (seconds, the segment's own clock) into two
    (start, end, text) parts, or None without word times or when a side has no words."""
    words = [w for w in (seg.get("words") or []) if (w.get("word") or "").strip()]
    if len(words) < 2:
        return None
    i = next((j for j, w in enumerate(words) if (float(w["start"]) + float(w["end"])) / 2 >= at), len(words))
    if i in (0, len(words)):
        return None
    parts = [(float(ws[0]["start"]), float(ws[-1]["end"]), "".join(w["word"] for w in ws).strip())
             for ws in (words[:i], words[i:])]
    return parts if all(sum(c.isalpha() for c in p[2]) >= 2 for p in parts) else None


def backchannel_cut(seg: dict, text: str, seg_samples) -> tuple[str, str, str, float] | None:
    """(side, reply, rest, cut) when the segment starts or ends with a short reply set off by
    sentence punctuation ("Agreed. Can somebody...", "...after the break. Exactly."), using
    #216's backchannel words; cut is seconds into the segment, from word times or else the
    quietest moment between the reply and the rest."""
    import numpy as np
    from diarize_sherpa import BACKCHANNEL_MAX_WORDS, BACKCHANNEL_WORDS, _bc_norm, _ends_sentence
    tokens = text.split()
    dur = len(seg_samples) / RATE
    if len(tokens) < 2 or dur < 1.0:
        return None
    words = [w for w in (seg.get("words") or []) if (w.get("word") or "").strip()]
    off = float(seg.get("start") or 0)
    for side in ("leading", "trailing"):
        seq = tokens if side == "leading" else tokens[::-1]
        k = 0
        while k < len(seq) and _bc_norm(seq[k]) in BACKCHANNEL_WORDS:
            k += 1
        if not 1 <= k <= BACKCHANNEL_MAX_WORDS or k >= len(tokens):
            continue
        if side == "leading":
            reply, rest = tokens[:k], tokens[k:]
            if not _ends_sentence(reply[-1]):
                continue
        else:
            reply, rest = tokens[-k:], tokens[:-k]
            if not _ends_sentence(rest[-1]):
                continue
        if len(words) == len(tokens):  # word times line up with the text: cut between the words
            w = words[k - 1] if side == "leading" else words[-k - 1]
            nxt = words[k] if side == "leading" else words[-k]
            cut = (float(w["end"]) + float(nxt["start"])) / 2 - off
        else:
            win = RATE // 25  # 40 ms
            lo, hi = (0.25, min(1.6, dur - 0.5)) if side == "leading" else (max(0.5, dur - 1.6), dur - 0.25)
            if hi <= lo:
                continue
            e = [(float(np.abs(seg_samples[i:i + win]).mean()), i + win // 2)
                 for i in range(int(lo * RATE), int(hi * RATE) - win, win // 2)]
            if not e:
                continue
            cut = min(e)[1] / RATE
        if 0.2 <= cut <= dur - 0.2:
            return side, " ".join(reply), " ".join(rest), cut
    return None


def placed_lines(seg: dict, text: str, off: float, base: float, samples, voices, transcribe=None) -> list[dict]:
    """One "them" segment as line(s) with their running voice (#187). A speaker change
    inside the segment splits it at the nearest word when Whisper gave word times, else
    each side is transcribed again on its own (#218); only when that fails is the line kept
    whole, placed on its longer side and marked mixed_why="change" with change_at (seconds
    since the call start). A short reply at either end ("Agreed. ...") is split off when it
    sounds like another running voice (#216's boundary backchannels, live); a short line
    no voice clearly wins is marked mixed_why="short reply"."""
    end = float(seg.get("end") or off)
    seg_samples = samples[int(off * RATE):int(end * RATE)]

    def place(e: dict, part) -> dict:
        try:
            if len(part) < MIN_PLACE_SECONDS * RATE:
                part = speech_island(samples, int(round((e["t"] - base) * RATE)), len(part))
            try:
                v = voices.place(part, key=(e["t"], e["text"]))
            except TypeError:  # a Voices without short-line keys
                v = voices.place(part)
            if v:
                e["voice"] = v
            if getattr(voices, "last_close", False) is True:
                e["mixed_why"] = "close voices"
            elif getattr(voices, "last_short", False) is True:
                e["mixed_why"] = "short reply"
        except Exception as err:  # noqa: BLE001  a name is never worth the transcript
            log(f"live names: {err}")
        return e

    def two(parts) -> list[dict] | None:
        """Lines for [(start, end, text)] parts (segment clock), or None when both sides
        are one running voice (a false change)."""
        lines = [place({"t": round(base + a, 2), "who": "them", "text": words},
                       samples[int(a * RATE):int(b * RATE)]) for a, b, words in parts]
        if lines[0].get("voice") and lines[0].get("voice") == lines[1].get("voice"):
            return None
        return lines

    cp = None
    finder = getattr(voices, "change_point", None)
    if finder is not None:
        try:
            cp = finder(seg_samples)
        except Exception as err:  # noqa: BLE001
            log(f"live speaker change: {err}")
    if cp is None:
        try:
            bc = backchannel_cut(seg, text, seg_samples)
        except Exception as err:  # noqa: BLE001
            log(f"live backchannel: {err}")
            bc = None
        if bc:
            side, reply, rest, cut = bc
            parts = [(off, off + cut, reply), (off + cut, end, rest)] if side == "leading" else \
                [(off, off + cut, rest), (off + cut, end, reply)]
            lines = two(parts)
            if lines:
                return lines
        return [place({"t": round(base + off, 2), "who": "them", "text": text}, seg_samples)]
    parts = split_words(seg, off + cp)
    if parts:
        lines = two(parts)
        return lines if lines else [place({"t": round(base + off, 2), "who": "them", "text": text}, seg_samples)]
    pieces = retranscribed(seg_samples, off, cp, transcribe, finder) if transcribe is not None else None
    if pieces == []:  # one side has no words: the change was a breath or noise, not a person
        return [place({"t": round(base + off, 2), "who": "them", "text": text}, seg_samples)]
    if pieces:
        lines = [place({"t": round(base + a, 2), "who": "them", "text": words},
                       samples[int(a * RATE):int(b * RATE)]) for a, b, words in pieces]
        if len({ln.get("voice") for ln in lines}) > 1 or not lines[0].get("voice"):
            return lines
        return [place({"t": round(base + off, 2), "who": "them", "text": text}, seg_samples)]  # one voice: a false change
    cut = int(cp * RATE)
    longer = seg_samples[:cut] if cut >= len(seg_samples) - cut else seg_samples[cut:]
    e = place({"t": round(base + off, 2), "who": "them", "text": text}, longer)
    e["mixed_why"] = "change"
    e["change_at"] = round(base + off + cp, 2)
    return [e]


def retranscribed(seg_samples, off: float, cp: float, transcribe, finder=None,
                  depth: int = 5) -> list[tuple[float, float, str]] | None:
    """A segment with a speaker change at cp as (start, end, text) pieces (segment clock),
    each transcribed on its own: without word times the text can't be cut at the change.
    A piece holding another change is split again (a long segment can pass between three
    people), up to `depth` levels while a piece is 3 s or longer. [] when fewer than two
    pieces hold words (no real change), None when transcription failed."""
    def cuts(a: int, b: int, at: float | None, level: int) -> list[tuple[int, int]]:
        if at is None and finder is not None and level < depth and b - a >= 3 * RATE:
            try:
                at = finder(seg_samples[a:b])
            except Exception:  # noqa: BLE001
                at = None
        if at is None:
            return [(a, b)]
        m = a + int(at * RATE)
        return cuts(a, m, None, level + 1) + cuts(m, b, None, level + 1)
    out = []
    for a, b in cuts(0, len(seg_samples), cp, 1):
        try:
            got = transcribe(seg_samples[a:b])
        except Exception as err:  # noqa: BLE001
            log(f"live re-transcribe: {err}")
            return None
        text = " ".join((g.get("text") or "").strip() for g in got if keep_segment(g)).strip()
        if sum(c.isalpha() for c in text) < 2:
            continue  # a sliver with no words: its neighbours keep the text
        out.append((off + a / RATE, off + b / RATE, text))
    return out if len(out) >= 2 else []


def speech_island(samples, at: int, n: int, reach: float = 0.4):
    """The speech around a short segment [at, at+n): Whisper's timestamps for a one-word
    reply often clip it to a few hundred ms, too little to embed. Grows the span while
    20 ms frames stay above a tenth of its loudest frame, at most `reach` s each side."""
    import numpy as np
    fr = RATE // 50
    seg = samples[at:at + n]
    if len(seg) < fr:
        return seg
    peak = float(np.abs(seg).max()) or 1.0
    floor = 0.1 * peak

    def loud(i: int) -> bool:
        x = samples[i:i + fr]
        return len(x) == fr and float(np.abs(x).mean()) * 3 >= floor
    a, b = at, at + n
    lim = int(reach * RATE)
    while a - fr >= max(0, at - lim) and loud(a - fr):
        a -= fr
    while b + fr <= min(len(samples), at + n + lim) and loud(b):
        b += fr
    return samples[a:b]


def db(x) -> float:
    import numpy as np
    if not len(x):
        return -120.0
    v = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
    return 20.0 * np.log10(v) if v > 1e-6 else -120.0


def rms(samples) -> float:
    import numpy as np
    return float(np.sqrt(np.mean(samples ** 2))) if len(samples) else 0.0


MODEL_FETCH_TRIES = 3
MODEL_FETCH_BACKOFF = 5.0  # seconds, doubled per retry


def resolve_model(model: str, download=None, sleep=time.sleep) -> str:
    """A local folder for `model`. A path is used as is; a Hub repo id comes from
    the local cache with no network call, and only a model that isn't cached is
    downloaded, with retries. Without this, mlx_whisper asks the Hub for repo info
    on every load, so a flaky network (a proxy dropping the connection) killed the
    live transcript at its first chunk even though the model was on disk."""
    if Path(model).expanduser().exists():
        return str(Path(model).expanduser())
    if download is None:
        from huggingface_hub import snapshot_download as download
    try:
        return download(repo_id=model, local_files_only=True)
    except Exception:  # noqa: BLE001  not cached (or a partial cache): fetch it below
        pass
    for i in range(MODEL_FETCH_TRIES):
        try:
            return download(repo_id=model)
        except Exception as err:  # noqa: BLE001
            if i == MODEL_FETCH_TRIES - 1:
                raise
            wait = MODEL_FETCH_BACKOFF * 2 ** i
            log(f"model {model}: download failed ({err}); retrying in {wait:.0f}s")
            sleep(wait)
    raise RuntimeError("unreachable")


def mac_only_asr(what: str) -> str:
    """The message for a speech-to-text backend asked for off a Mac (#313): MLX runs on
    Apple's Metal GPU, and pyproject installs mlx-whisper and parakeet-mlx on macOS only."""
    return (f"{what} needs MLX speech-to-text, which runs only on a Mac (Apple Silicon); "
            f"on {sys.platform} whosaid reads, searches and serves transcripts made on a Mac, "
            "but can't make new ones")


def whisper_transcriber(model: str, words: bool = False):
    """words=True asks Whisper for word times so a speaker change can split a segment
    in two (--split-words / WHOSAID_LIVE_SPLIT_WORDS=1). Off by default: it costs decode
    time and switches on hallucination_silence_threshold, which changes live output.
    Without it a segment holding a change is kept whole and flagged mixed."""
    if sys.platform != "darwin":
        raise AsrUnavailable(mac_only_asr("live transcription (Whisper)"))
    try:
        import mlx_whisper
    except ImportError as err:
        raise AsrUnavailable(f"live transcription needs mlx-whisper ({err}): pip install whosaid, or "
                             "run the whosaid launcher, which adds it with uv") from err
    if words:
        import encoder_reuse
        encoder_reuse.install()
    path = resolve_model(model)

    def run(samples) -> list[dict]:
        r = mlx_whisper.transcribe(samples, path_or_hf_repo=path, language="en", verbose=None,
                                   condition_on_previous_text=False, hallucination_silence_threshold=2.0,
                                   word_timestamps=words)
        return r.get("segments") or []
    return run


class AsrUnavailable(RuntimeError):
    """The chosen live ASR backend can't load (its package isn't installed)."""


def parakeet_words(tokens) -> list[dict]:
    """Parakeet's SentencePiece tokens merged into Whisper-style words: a token starting
    with a space opens a word (" Ku" "ber" "netes" -> " Kubernetes"), its times span its
    tokens, and its probability is its least confident token."""
    words: list[dict] = []
    for t in tokens:
        txt = t.text
        if not txt:
            continue
        if words and not txt.startswith(" "):
            w = words[-1]
            w["word"] += txt
            w["end"] = round(float(t.end), 3)
            w["probability"] = min(w["probability"], float(t.confidence))
        else:
            words.append({"word": txt if txt.startswith(" ") else " " + txt,
                          "start": round(float(t.start), 3), "end": round(float(t.end), 3),
                          "probability": float(t.confidence)})
    return [w for w in words if w["word"].strip()]


def parakeet_segments(words: list[dict], gap: float = PARAKEET_SEG_GAP,
                      max_s: float = PARAKEET_SEG_MAX) -> list[dict]:
    """Whisper-shaped segments ({start, end, text, words}) from Parakeet words: cut at a
    pause >= gap, after sentence punctuation once a segment is 2 s long, or at max_s, so
    the live naming path (voices, speaker-change splits) sees what it sees from Whisper."""
    segs, cur = [], []
    for w in words:
        if cur:
            long_enough = w["start"] - cur[0]["start"] >= 2.0
            if (w["start"] - cur[-1]["end"] >= gap
                    or (long_enough and cur[-1]["word"].rstrip().endswith((".", "?", "!")))
                    or w["end"] - cur[0]["start"] > max_s):
                segs.append(cur)
                cur = []
        cur.append(w)
    if cur:
        segs.append(cur)
    return [{"start": s[0]["start"], "end": s[-1]["end"],
             "text": "".join(w["word"] for w in s).strip(), "words": s} for s in segs]


def parakeet_transcriber(model: str, terms=(), boost: bool = True, weight: float = BOOST_WEIGHT):
    """NVIDIA Parakeet (parakeet-mlx) for live chunks (#235). Word times always come with
    it. With terms and boost on, every chunk decodes with beam search and the terms boosted
    (Whisper's prompt only reaches its first 30 s window; this reaches every chunk); with
    no terms, or boost off, it decodes greedily, the fastest path."""
    if sys.platform != "darwin":
        raise AsrUnavailable(mac_only_asr("--asr parakeet"))
    try:
        import mlx.core as mx
        from parakeet_mlx import Beam, DecodingConfig, Greedy, boost as pboost, from_pretrained
        from parakeet_mlx.audio import get_logmel
    except ImportError as err:
        raise AsrUnavailable(
            f"--asr parakeet needs parakeet-mlx ({err}): pip install 'whosaid[parakeet]', or run "
            "the whosaid launcher, which adds it with uv") from err
    m = from_pretrained(resolve_model(model))
    terms = list(dict.fromkeys(t for t in terms if t)) if boost else []
    if terms:
        booster = pboost.lift(pboost.words({t: weight for t in terms}), m.vocabulary)
        dec = DecodingConfig(decoding=Beam(beam_size=BOOST_BEAM, booster=booster))
    else:
        dec = DecodingConfig(decoding=Greedy())
    min_len = RATE // 10  # under 0.1 s there is no word to find, and tiny inputs can't be framed

    def run(samples) -> list[dict]:
        if samples is None or len(samples) < min_len:
            return []
        import numpy as np
        x = np.asarray(samples, dtype=np.float32)
        if rms(x) < RMS_FLOOR:
            return []
        mel = get_logmel(mx.array(x), m.preprocessor_config)
        res = m.generate(mel, decoding_config=dec)
        return [s for s in parakeet_segments(parakeet_words(res[0].tokens)) if voiced(x, s)] if res else []
    return run


def voiced(samples, seg: dict, pad: float = 0.05) -> bool:
    """Is there sound under this segment? Parakeet invents "Yeah." / "Mm-hmm." over digital
    silence (the masked mic leg, a re-transcribed sliver): drop a segment whose own span sits
    below RMS_FLOOR, the same silence floor the chunk gate uses (#236)."""
    a = max(0, int((seg["start"] - pad) * RATE))
    b = min(len(samples), int((seg["end"] + pad) * RATE))
    return b > a and rms(samples[a:b]) >= RMS_FLOOR


def asr_model(a: argparse.Namespace) -> str:
    """The model for the chosen backend: an explicit --model, else the backend's env var
    (WHOSAID_LIVE_MODEL is Whisper's, WHOSAID_LIVE_PARAKEET_MODEL Parakeet's), else its
    default. A Whisper id set in WHOSAID_LIVE_MODEL never reaches Parakeet."""
    if a.model:
        return a.model
    if a.asr == "parakeet":
        return os.environ.get("WHOSAID_LIVE_PARAKEET_MODEL") or DEFAULT_PARAKEET_MODEL
    return os.environ.get("WHOSAID_LIVE_MODEL") or DEFAULT_MODEL


def live_vocabulary(a: argparse.Namespace) -> list[str]:
    """Terms to boost: the workspace's [transcribe] vocabulary (--ws, else $WHOSAID_WORKSPACE;
    never the cwd, live runs from anywhere), then each --vocabulary, deduped in order. A
    broken [transcribe] table is logged and skipped: the transcript matters more."""
    terms: list[str] = []
    ws = (a.ws or "").strip()
    if ws:
        try:
            import wsconfig
            args, err = wsconfig.workspace_transcribe_args(Path(ws).expanduser())
            if err:
                log(f"vocabulary: {err}; ignoring the workspace's [transcribe]")
            else:
                terms += [args[i + 1] for i in range(len(args) - 1) if args[i] == "--vocabulary"]
        except Exception as err:  # noqa: BLE001
            log(f"vocabulary: {ws}: {err}")
    terms += [t.strip() for t in (a.vocabulary or []) if t and t.strip()]
    return list(dict.fromkeys(terms))


def make_transcriber(a: argparse.Namespace):
    """The live transcriber for --asr: Whisper (default) or Parakeet."""
    model = asr_model(a)
    if a.asr == "parakeet":
        terms = live_vocabulary(a)
        return parakeet_transcriber(model, terms, boost=a.boost, weight=a.boost_weight)
    return whisper_transcriber(model, words=a.split_words)


# ---------------------------------------------------------------- output

def session_paths(into: Path, started: float) -> tuple[Path, Path]:
    stem = datetime.fromtimestamp(started).strftime("%Y%m%dT%H%M%S")
    d = into / LIVE_DIR
    return d / f"{stem}.md", d / f"{stem}.jsonl"


def speaker(e: dict) -> str:
    """"me" for your mic; for the other side the name its voice matched, else "them"."""
    return e["who"] if e["who"] == "me" else e.get("name") or e["who"]


def fmt_line(e: dict) -> str:
    return f"[{e['clock']}] {speaker(e)}: {e['text']}"


_BOOT: list = []


def boot_id() -> str | None:
    """This boot of this machine, so a session's pid is only checked where it means that process:
    another Mac (a synced folder) or a reboot has another one. macOS: kern.boottime; Linux: boot_id."""
    if not _BOOT:
        v = None
        try:
            v = Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
        except OSError:
            try:
                out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True,
                                     timeout=2).stdout
                v = "".join(out.split(" } ")[0].split()) or None  # "{ sec = N, usec = M }"
            except (OSError, subprocess.SubprocessError):
                pass
        _BOOT.append(v)
    return _BOOT[0]


def writer_alive(meta: dict) -> bool:
    """False only when the session's writer is known to be gone: its pid, on this boot of this
    machine, is no longer running. A file without them (older whosaid, another Mac) says nothing."""
    pid, boot = meta.get("pid"), meta.get("boot")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not boot or boot != boot_id():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # EPERM: running, as someone else
        pass
    return True


def write_session(md: Path, jl: Path, started: float, entries: list[dict], ended: bool,
                  extra: dict | None = None) -> None:
    md.parent.mkdir(parents=True, exist_ok=True)
    entries.sort(key=lambda e: e["t"])
    head = (f"# Live transcript, call started {datetime.fromtimestamp(started):%Y-%m-%d %H:%M:%S}\n"
            "me = your mic, them = the meeting app; names are a live guess from known voices. "
            "The full transcript with names comes after the call.\n" + ("\n(call ended)\n" if ended else "\n"))
    tmp = md.with_suffix(".md.tmp")
    tmp.write_text(head + "\n".join(fmt_line(e) for e in entries) + "\n")
    os.replace(tmp, md)
    tmp = jl.with_suffix(".jsonl.tmp")
    meta = {"started": started, "ended": ended, "updated": time.time(), "pid": os.getpid(),
            "boot": boot_id(), **(extra or {})}
    tmp.write_text(json.dumps({"meta": meta}) + "\n" + "".join(json.dumps(e) + "\n" for e in entries))
    os.replace(tmp, jl)


# ---------------------------------------------------------------- follow one capture

def webm_channels(webm: Path) -> int:
    """Channel count of the browser capture: 2 (mic + tab) or 1 (--no-mic)."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                              "stream=channels", "-of", "csv=p=0", str(webm)],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        return int(out.splitlines()[0]) if out else 2
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return 2


def bridge_cmd(webm: Path, out: Path, channels: int = 2) -> list[str]:
    """ffmpeg argv that decodes the growing browser webm (-follow keeps reading
    as the recorder appends) into the two 16 kHz mono legs follow() reads:
    left = mic -> mic.wav, right = tab audio -> app.wav. A mono (--no-mic)
    capture has only the tab, so only app.wav is written."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "error", "-y",
           "-follow", "1", "-i", f"file:{webm}"]
    pcm = ["-c:a", "pcm_s16le", "-flush_packets", "1"]
    if channels < 2:
        return cmd + ["-ac", "1", "-ar", str(RATE)] + pcm + [str(out / "app.wav")]
    graph = (f"[0:a]pan=mono|c0=c1,aresample={RATE}[app];"
             f"[0:a]pan=mono|c0=c0,aresample={RATE}[mic]")
    return cmd + ["-filter_complex", graph,
                  "-map", "[app]", *pcm, str(out / "app.wav"),
                  "-map", "[mic]", *pcm, str(out / "mic.wav")]


def follow_browser(capture: Path, into: Path, transcribe, chunk_seconds: float = 20.0,
                   poll_seconds: float = 2.0, stop=lambda: False, ended_after: float = ENDED_AFTER,
                   voices=None, popen=subprocess.Popen, account=None) -> Path | None:
    """Follow a `record --browser` capture: bridge its webm into WAV legs in a
    private temp folder (never named like a recorder folder, so discovery does
    not pick it up twice), follow those, then stop ffmpeg and remove the bridge.
    The capture folder itself is only read."""
    webm = capture / BROWSER_WEBM
    try:
        st = webm.stat()
    except OSError:
        return None
    started = getattr(st, "st_birthtime", st.st_mtime)
    bridge = Path(tempfile.mkdtemp(prefix="whosaid-live-bridge-"))
    proc = None
    try:
        proc = popen(bridge_cmd(webm, bridge, webm_channels(webm)),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 30
        while not (bridge / "app.wav").exists() and time.monotonic() < deadline:
            if proc.poll() is not None or stop():
                log(f"browser capture bridge failed (ffmpeg exit {proc.poll()})")
                return None
            time.sleep(0.2)
        log(f"browser capture {capture}: decoding {webm.name} live")
        return follow(bridge, into, transcribe, chunk_seconds, poll_seconds, stop, ended_after,
                      voices, started=started, label=capture, account=account,
                      alive=lambda: recorder_alive(capture))
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(bridge, ignore_errors=True)


def recorder_alive(capture: Path, fresh: float = ALIVE_FRESH) -> bool:
    """record_browser.py touches <capture>/alive every loop, also while it reconnects
    after a reload or a CDP browser restart (D120): the call is not over yet."""
    try:
        return time.time() - (capture / ALIVE_NAME).stat().st_mtime <= fresh
    except OSError:
        return False


def follow(capture: Path, into: Path, transcribe, chunk_seconds: float = 20.0,
           poll_seconds: float = 2.0, stop=lambda: False, ended_after: float = ENDED_AFTER,
           voices=None, started: float | None = None, label: Path | None = None,
           account=None, alive=lambda: False) -> Path | None:
    """account: capture folder -> the account the call belongs to or None (call_account.for_capture)."""
    if is_browser_capture(capture):
        return follow_browser(capture, into, transcribe, chunk_seconds, poll_seconds, stop,
                              ended_after, voices, account=account)
    legs = [Leg(capture / f"{name}.wav", who) for name, who in LEGS]
    for name in ("app.wav", "mic.wav"):
        if started is not None:
            break
        try:
            st = (capture / name).stat()
            started = getattr(st, "st_birthtime", st.st_mtime)
            break
        except OSError:
            continue
    if started is None:
        return None
    md, jl = session_paths(into, started)
    entries: list[dict] = []
    log(f"following {label or capture} -> {md}")
    for leg in legs:
        leg.poll()  # hold the audio open before the account lookup, however short the call is
    restarted = jl.exists()  # live was restarted on this call: what the file says stays
    extra = session_account(jl, label or capture, account)
    tries, looked = 0, time.monotonic()
    write_session(md, jl, started, entries, ended=False, extra=extra)
    while True:
        if (account is not None and not restarted and "account" not in extra and tries < ACCOUNT_TRIES
                and time.monotonic() - looked >= ACCOUNT_RETRY_SECONDS):
            tries, looked = tries + 1, time.monotonic()
            extra = session_account(None, label or capture, account)  # the start may just have been busy
            if extra:
                write_session(md, jl, started, entries, ended=False, extra=extra)
        grew = sum(leg.poll() for leg in legs)
        quiet_for = time.monotonic() - max(leg.last_growth for leg in legs)
        final = stop() or (grew == 0 and quiet_for >= ended_after and not alive())
        added = 0
        while (chunks := take_chunks(legs, chunk_seconds, final)) is not None:
            for e in transcribe_chunks(chunks, transcribe, entries, voices):
                e["clock"] = datetime.fromtimestamp(started + e["t"]).strftime("%H:%M:%S")
                e["n"] = len(entries)  # the order lines were made in: the follow cursor (#187)
                entries.append(e)
                added += 1
        if added and voices is not None:
            voices.annotate(entries)  # a voice named later gets its earlier lines back
        if added or final:
            write_session(md, jl, started, entries, ended=final, extra=extra)
        if final:
            finish_explainer(jl)
            for leg in legs:
                leg.close()
            log(f"capture over; {len(entries)} line(s) in {md}")
            return md
        time.sleep(poll_seconds)


def session_account(jl: Path | None, capture: Path, account) -> dict:
    """{"account": ...} for the session's meta, or {}. Settled once per call: when this call's
    file is already there (live was restarted), what it says stays, no account included.
    jl None: look it up again (follow does, a few times, while this call's is not known yet)."""
    if account is None:
        return {}
    import call_account
    try:
        value = call_account.normalize(read_entries(jl)[0].get("account") if jl and jl.exists() else account(capture))
    except Exception as err:  # noqa: BLE001  the transcript is what matters here
        log(f"call account: not known ({type(err).__name__})")
        return {}
    return {"account": value} if value else {}


def finish_explainer(jl: Path) -> bool:
    """The call ended: its live explainer (if any) gets a recap.json even when no producer
    wrote one (live_explain.ensure_recap, a local fallback, #227). Never fails capture."""
    name = jl.name[: -len(".jsonl")] if jl.name.endswith(".jsonl") else jl.stem
    d = jl.with_name(name + ".explain")
    if not d.is_dir():
        return False
    try:
        import live_explain
        return live_explain.ensure_recap(d)
    except Exception as err:  # noqa: BLE001  the transcript is what matters here
        log(f"explainer recap for {name}: {err}")
        return False


# ---------------------------------------------------------------- reading (stdlib)

def sessions(into: Path) -> list[Path]:
    return sorted((into / LIVE_DIR).glob("*.jsonl"))


def read_entries(jl: Path) -> tuple[dict, list[dict]]:
    meta, entries = {}, []
    for line in jl.read_text().splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if "meta" in obj:
            meta = obj["meta"]
        else:
            entries.append(obj)
    return meta, entries


def stamp(ts: object) -> str | None:
    """RFC 3339 local time with its offset, or None when the meta has no time."""
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds") if ts else None
    except (TypeError, ValueError, OSError):
        return None


def latest_session(into: Path, minutes: float | None = None, since: str | float | None = None,
                   keep=None) -> dict:
    """The newest live transcript: started, active, path, lines (last N minutes) and a
    `cursor`. With `since` (a cursor or a bare t), only the lines after it, plus `turns`
    (the entries) and `reset` (the cursor was from an earlier call: this is all of the
    newest). `keep` (turn_filter) filters the lines; the cursor still moves past the
    ones it drops. Raises ValueError for a malformed `since`."""
    found = sessions(into)
    if not found:  # the same keys as a found session, so readers need no special case
        return {"ok": False, "error": f"no live transcript under {into / LIVE_DIR}",
                "hint": "start one with `whosaid live` while a call is being recorded",
                "path": None, "started": None, "active": False, "ended": False, "lines": 0,
                "updated": None, "jsonl": None, "cursor": None}
    jl = found[-1]
    cur = parse_cursor(since) if since is not None else None
    meta, entries = read_entries(jl)
    active = (not meta.get("ended") and time.time() - float(meta.get("updated") or 0) < ACTIVE_WINDOW
              and writer_alive(meta))
    new, cursor, reset = turns_after(entries, jl.stem, cur)
    picked = [e for e, _ in new] if cur is not None else entries
    if minutes and picked:
        last = entries[-1]["t"]
        picked = [e for e in picked if e["t"] >= last - minutes * 60]
    if keep is not None:
        picked = [e for e in picked if keep(e)]
    out = {
        "ok": True,
        "path": str(jl.with_suffix(".md")),
        "started": stamp(meta.get("started")),
        "active": active,
        "ended": bool(meta.get("ended")),
        "lines": len(picked),
        "updated": stamp(meta.get("updated")),
        "jsonl": str(jl),
        "cursor": cursor,
        "source": meta.get("source") or "local",  # "remote:<url>" for a `live pull` mirror (#244)
    }
    if cur is None and keep is None:
        out["transcript"] = "\n".join(fmt_line(e) for e in picked)
        return out
    started = meta.get("started")
    out["transcript"] = "\n".join(follow_line(e, started, marked=keep is not None) for e in picked)
    out["turns"] = [{k: e[k] for k in TURN_KEYS if k in e} for e in picked]
    if cur is not None:
        out["reset"] = reset
    return out


# ---------------------------------------------------------------- follow (#187), stdlib
#
# The .md and .jsonl are rewritten whole on every update (write_session), so they cannot
# be tailed, and voices.annotate can rename earlier lines. A cursor names a place in one
# session's lines that survives both:
#   "<stem>:n<N>"      the writer numbers each line in the order it was made ("n"); the
#                      lines after the cursor are those with n > N. A line a lagging leg
#                      sorts in before the newest one still has a higher n.
#   "<stem>:t<T>:<K>"  for a .jsonl written before "n" existed: the lines with t > T, plus
#                      those at exactly t == T after the first K (same-second lines).
#   "<T>"              a bare t (seconds since the call started): the lines with t > T.
# t is seconds since the call started, never the clock string, so a call crossing
# midnight or two lines in one second need nothing special. A cursor from another
# session (a new call started) means: everything in the newest one.

TURN_KEYS = ("n", "t", "clock", "who", "name", "role", "voice", "confidence", "nearest", "mixed",
             "mixed_why", "change_at", "text")
HINT_MIN = 0.45     # an unnamed voice this close (cosine) to a known one is worth a `v9 may be B`
HINT_AFTER = 2      # ...once it has said this many lines
WRITER_GONE_GRACE = 120.0  # autorecord restarts a crashed live run within 45 s (+ model load): follow waits this long
STALE_SECONDS = 900.0  # a session not ended and not written for this long: its writer is gone


def parse_cursor(since) -> dict:
    """{"stem", "n"} | {"stem", "t", "k"} | {"t", "k": None} from a cursor or a bare t."""
    if isinstance(since, (int, float)) and not isinstance(since, bool):
        return {"t": float(since), "k": None}
    s = str(since).strip()
    try:
        return {"t": float(s), "k": None}
    except ValueError:
        pass
    stem, sep, rest = s.partition(":")
    if sep and stem:
        try:
            if rest.startswith("n") and rest[1:].removeprefix("-").isdigit():
                return {"stem": stem, "n": int(rest[1:])}
            if rest.startswith("t"):
                t, sep2, k = rest[1:].partition(":")
                if sep2 and k.isdigit():
                    return {"stem": stem, "t": float(t), "k": int(k)}
        except ValueError:
            pass
    raise ValueError(f"not a live cursor: {since!r} (want <stem>:n<N>, <stem>:t<T>:<K> or a t value)")


def turns_after(entries: list[dict], stem: str, cur: dict | None) -> tuple[list[tuple[dict, str]], str, bool]:
    """The lines after `cur` in file (time) order, each with the cursor just past it, the
    cursor past every line, and whether `cur` belonged to another session."""
    reset = False
    if cur is not None and cur.get("stem") not in (None, stem):
        cur, reset = None, True
    seq = bool(entries) and all(isinstance(e.get("n"), int) for e in entries)
    if cur is None and not entries:  # `live run` writes an empty session first: start on the sequence
        return [], f"{stem}:n-1", reset
    if cur is not None and "n" in cur and entries and not seq:
        cur, reset = None, True  # a sequence cursor on a file without numbers: start over
    out: list[tuple[dict, str]] = []
    if (cur is None and seq) or (cur is not None and "n" in cur):
        top = run = cur["n"] if cur is not None else -1
        for e in entries:
            if e["n"] > top:
                run = max(run, e["n"])  # past every line emitted so far, even one sorted in earlier
                out.append((e, f"{stem}:n{run}"))
        best = max([top] + [e["n"] for e in entries])
        return out, f"{stem}:n{best}", reset
    T = cur["t"] if cur is not None else None
    K = cur["k"] if cur is not None else 0
    same: dict[float, int] = {}
    for e in entries:
        t = float(e["t"])
        same[t] = same.get(t, 0) + 1
        if T is None or t > T or (t == T and K is not None and same[t] > K):
            out.append((e, f"{stem}:t{t!r}:{same[t]}"))
    if entries:
        last = float(entries[-1]["t"])
        end = f"{stem}:t{last!r}:{same[last]}"
        if T is not None and last < T:
            end = f"{stem}:t{T!r}:{K if K is not None else 0}"
    else:
        end = f"{stem}:t{T!r}:{K if K is not None else 0}" if T is not None else f"{stem}:t-1.0:0"
    return out, end, reset


def _compile(patterns) -> list:
    import re
    out = []
    for p in patterns or []:
        try:
            out.append(re.compile(p, re.IGNORECASE))
        except re.error as err:
            raise ValueError(f"bad --speaker regex {p!r}: {err}") from None
    return out


def named(e: dict) -> bool:
    """A line whose speaker is known: your mic, or a "them" line a voice put a name on."""
    return e.get("who") == "me" or bool(e.get("name"))


def turn_filter(speakers=None, exclude_self: bool = False, named_only: bool = False):
    """A predicate over lines. --speaker REGEX (any of them, case-insensitive) matches
    the live name or role ("me" for your own lines). Unnamed "them" lines are kept
    unless named_only: one person can be split over a named and an unnamed voice, and
    dropping the unnamed one loses what they said. Raises ValueError for a bad regex."""
    pats = _compile(speakers)

    def keep(e: dict) -> bool:
        if exclude_self and e.get("who") == "me":
            return False
        if not named(e):
            return not named_only
        if not pats:
            return True
        hay = [e.get("name") or "", e.get("role") or "", "me" if e.get("who") == "me" else ""]
        return any(p.search(h) for p in pats for h in hay if h)
    keep.patterns = pats
    return keep


def _clock_at(started, t) -> str:
    try:
        return datetime.fromtimestamp(float(started) + float(t)).strftime("%H:%M:%S")
    except (TypeError, ValueError, OSError):
        return f"+{float(t):.0f}s"


def follow_label(e: dict, started=None, marked: bool = True) -> str:
    """Who said a line, for follow: the name, "me", or a marked unknown
    ("? (v9, nearest: B 0.71)"); a mixed line says why."""
    if e.get("who") == "me":
        who = "me"
    elif e.get("name"):
        who = e["name"]
    elif e.get("voice") or marked:
        bits = [e.get("voice") or "them"]
        if e.get("nearest"):
            bits[0] += f", nearest: {e['nearest']} {float(e.get('confidence') or 0):.2f}"
        who = f"? ({bits[0]})"
    else:
        who = "them"
    if e.get("mixed"):
        why = e.get("mixed_why")
        if e.get("change_at") is not None:
            why = f"change at {_clock_at(started, e['change_at'])}"
        elif not why:
            why = f"low confidence {float(e.get('confidence') or 0):.2f}"
        who += f" (mixed, {why})"
    return who


def follow_line(e: dict, started=None, marked: bool = True) -> str:
    clock = e.get("clock") or _clock_at(started, e["t"])
    return f"[{clock}] {follow_label(e, started, marked)}: {e['text']}"


class Notes:
    """One-time notes while following a session: `v9 may be B` for an unnamed voice
    that keeps sounding like a known one, `v9 is now B` when a voice that was shown
    unnamed gets a name (its earlier lines were already printed as "?")."""

    def __init__(self, keep):
        self.keep, self.close, self.hinted, self.shown_unnamed, self.renamed = keep, {}, set(), set(), set()

    def _wanted(self, name: str) -> bool:
        pats = getattr(self.keep, "patterns", None)
        return not pats or any(p.search(name) for p in pats)

    def scan(self, entries: list[dict]) -> list[dict]:
        out = []
        for e in entries:
            v = e.get("voice")
            if not v or e.get("who") == "me":
                continue
            if e.get("name") and v in self.shown_unnamed and v not in self.renamed and self._wanted(e["name"]):
                self.renamed.add(v)
                out.append({"event": "renamed", "voice": v, "name": e["name"]})
        return out

    def see(self, e: dict, shown: bool = True) -> list[dict]:
        """Notes due once `e` (just emitted, or filtered out: shown=False) is seen."""
        v = e.get("voice")
        if not v or e.get("who") == "me" or e.get("name"):
            return []
        if shown:
            self.shown_unnamed.add(v)
        near, score = e.get("nearest"), float(e.get("confidence") or 0)
        if not near or score < HINT_MIN or v in self.hinted:
            return []
        self.close[v] = self.close.get(v, 0) + 1
        if self.close[v] < HINT_AFTER or not self._wanted(near):
            return []
        self.hinted.add(v)
        return [{"event": "hint", "voice": v, "may_be": near, "score": round(score, 2)}]


def note_text(n: dict) -> str:
    if n["event"] == "hint":
        return f"# {n['voice']} may be {n['may_be']} ({n['score']:.2f})"
    return f"# {n['voice']} is now {n['name']}"


def load_follow_cursor(path) -> tuple:
    """(stem, cursor, done) saved by a plain `follow --cursor-file`; (None, None, False) if none."""
    if not path or not Path(path).exists() or not Path(path).read_text().strip():
        return None, None, False    # none yet, or an empty file (`mktemp`): start fresh
    try:
        obj = json.loads(Path(path).read_text())
        if not isinstance(obj, dict) or "agent" in obj or "version" in obj:
            raise ValueError("an --agent cursor file; plain follow keeps its own")
        cur = obj.get("cursor")
        if cur is not None:
            parse_cursor(cur)
        return obj.get("session") or None, cur, bool(obj.get("done"))
    except ValueError as err:
        raise ValueError(f"cursor file {path}: {err}") from None


def save_follow_cursor(path, stem, cursor, done: bool) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"session": stem, "cursor": cursor, "done": done}) + "\n")
    os.replace(tmp, path)


def follow_stream(into: Path, keep, fmt: str = "text", once: bool = False, poll: float = 5.0,
                  stale_seconds: float = STALE_SECONDS, deadline: float | None = None,
                  out=None, sleep=time.sleep, cursor_file: Path | None = None,
                  heartbeat: float | None = None, now=time.time) -> int:
    """Print each new line of the newest live session once, as it is written; an `ended`
    line when the call is over (meta ended, or no write for stale_seconds), then exit
    (once) or wait for the next session. cursor_file: resume from (and save after each
    line) {"session", "cursor", "done"} (#217); heartbeat: an `alive` line after that many
    quiet seconds. Returns 0; ValueError for a cursor file that is not one."""
    out = out or sys.stdout
    last = {"at": now()}

    def emit(text: str, obj: dict) -> None:
        print(json.dumps(obj) if fmt == "jsonl" else text, file=out, flush=True)
        last["at"] = now()
        if cursor_file and obj["event"] != "alive":
            save_follow_cursor(cursor_file, obj.get("session"), obj.get("cursor"), obj["event"] == "ended")

    stem, cursor, done = load_follow_cursor(cursor_file)
    notes = Notes(keep)
    while deadline is None or time.monotonic() < deadline:
        if heartbeat and now() - last["at"] >= heartbeat:
            emit(f"# alive {cursor or ''}".rstrip(), {"event": "alive", "session": stem, "cursor": cursor,
                                                       "at": round(now(), 3)})
        found = sessions(into)
        jl = found[-1] if found else None
        if jl is not None and jl.stem != stem:
            if stem is not None and not done:  # a new call started before the old one said so
                emit(f"ended {stem} (a newer call started)", {"event": "ended", "session": stem,
                                                              "cursor": cursor, "superseded": True})
                if once:
                    return 0
            stem, cursor, done, notes = jl.stem, None, False, Notes(keep)
            log(f"following {jl}")
        if jl is None or done:
            sleep(poll)
            continue
        try:
            meta, entries = read_entries(jl)
            mtime = jl.stat().st_mtime
        except (OSError, ValueError):  # replaced or removed between listing and reading
            sleep(poll)
            continue
        started = meta.get("started")
        before = cursor
        new, cursor, _ = turns_after(entries, stem, parse_cursor(cursor) if cursor else None)
        for n in notes.scan(entries):  # about lines already printed: resuming from it must not skip the new ones
            emit(note_text(n), dict(n, session=stem, cursor=before))
        for e, c in new:
            shown = keep(e)
            if shown:
                obj = {"event": "turn", "session": stem, "cursor": c,
                       **{k: e[k] for k in TURN_KEYS if k in e}}
                emit(follow_line(e, started, marked=bool(getattr(keep, "patterns", None))), obj)
            for n in notes.see(e, shown):
                emit(note_text(n), dict(n, session=stem, cursor=c))
        idle = time.time() - max(float(meta.get("updated") or 0), mtime)
        gone = not meta.get("ended") and idle >= WRITER_GONE_GRACE and not writer_alive(meta)
        if meta.get("ended") or idle >= stale_seconds or gone:
            stale = not meta.get("ended")
            why = "the writer exited without ending it" if gone else f"no update for {idle:.0f}s"
            emit(f"ended {stem}" + (f" (stale: {why})" if stale else ""),
                 {"event": "ended", "session": stem, "cursor": cursor, "stale": stale})
            done = True
            if once:
                return 0
            continue
        sleep(poll)
    return 0


# ---------------------------------------------------------------- CLI

def cmd_run(a: argparse.Namespace) -> int:
    into = Path(a.into).expanduser()
    state = {"stop": False}

    def on_signal(_s, _f):
        state["stop"] = True
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    try:
        transcribe = make_transcriber(a)
    except AsrUnavailable as err:
        log(str(err))
        return 2
    import call_account
    import live_voices
    deadline = time.monotonic() + a.max_hours * 3600
    done: set[Path] = set()
    detail = ""
    if a.asr == "parakeet":
        n = len(live_vocabulary(a)) if a.boost else 0
        detail = f", {n} boosted term(s) at weight {a.boost_weight:g}" if n else ", greedy (no boost)"
    log(f"asr {a.asr}, model {asr_model(a)}{detail}; waiting for a call being recorded (Ctrl-C to quit)")
    waiting_logged = False
    if a.capture and not Path(a.capture).is_dir():
        log(f"no capture at {a.capture}")
        return 1
    while not state["stop"] and time.monotonic() < deadline:
        cap = Path(a.capture) if a.capture else active_capture()
        if cap and cap not in done:
            follow(cap, into, transcribe, a.chunk_seconds, stop=lambda: state["stop"],
                   voices=live_voices.load(log),  # per call: fresh voices, the registry as it is now
                   account=lambda c: call_account.for_capture(c, log, browser=is_browser_capture(c)))
            done.add(cap)
            waiting_logged = False
            if a.once or a.capture:
                return 0
            continue
        if not waiting_logged:
            log("no call is being recorded; waiting")
            waiting_logged = True
        time.sleep(3)
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    r = latest_session(Path(a.into).expanduser(), a.minutes)
    if not r["ok"]:
        print(f"live: {r['error']}; {r['hint']}", file=sys.stderr)
        return 1
    state = "live" if r["active"] else ("ended" if r["ended"] else "stale")
    print(f"# {r['path']} (started {r['started']}, {state})")
    print(r["transcript"])
    return 0


def cmd_follow(a: argparse.Namespace) -> int:
    """`live follow`: the newest session's new lines as they are written (#187)."""
    try:
        keep = turn_filter(a.speaker, a.exclude_self, a.named_only)
    except ValueError as err:
        print(f"live follow: {err}", file=sys.stderr)
        return 2
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(line_buffering=True)  # one line at a time into a pipe
        except (AttributeError, ValueError, OSError):
            pass
    deadline = time.monotonic() + a.max_hours * 3600
    cf = Path(a.cursor_file).expanduser() if a.cursor_file else None
    try:
        if a.agent:
            import live_agent  # lazily: plain follow stays as it was
            return live_agent.follow_agent(Path(a.into).expanduser(), a.format, a.once, a.poll, a.stale_seconds,
                                           deadline, cursor_file=cf, heartbeat=a.heartbeat, self_names=a.self_name,
                                           flush_seconds=a.flush_seconds)
        return follow_stream(Path(a.into).expanduser(), keep, a.format, a.once, a.poll,
                             a.stale_seconds, deadline, cursor_file=cf, heartbeat=a.heartbeat)
    except ValueError as err:
        print(f"live follow: {err}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, BrokenPipeError):
        return 0


def cmd_status(a: argparse.Namespace) -> int:
    """`live status --json`: the newest session without its text; always exit 0."""
    r = latest_session(Path(a.into).expanduser())
    r.pop("transcript", None)
    if a.json:
        print(json.dumps(r, indent=1))
    elif r["ok"]:
        print(f"live: {'live' if r['active'] else ('ended' if r['ended'] else 'stale')}, {r['lines']} line(s), "
              f"started {r['started']}, updated {r['updated']}: {r['path']}")
    else:
        print(f"live: {r['error']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="whosaid live")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    sv = sub.add_parser("serve", help="run, and serve this Mac's live sessions read-only to another Mac (#244)")
    for q in (p, r, sv):
        q.add_argument("--into", default=str(DEFAULT_INTO), help="recordings folder (default ~/Recordings)")
    for q in (r, sv):
        q.add_argument("--asr", default=os.environ.get("WHOSAID_LIVE_ASR") or "whisper",
                       help="speech-to-text backend: whisper (default) or parakeet (needs parakeet-mlx; "
                       "env WHOSAID_LIVE_ASR)")
        q.add_argument("--model", default=None,
                       help=f"model for the chosen --asr (whisper: WHOSAID_LIVE_MODEL or {DEFAULT_MODEL}; "
                       f"parakeet: WHOSAID_LIVE_PARAKEET_MODEL or {DEFAULT_PARAKEET_MODEL})")
        q.add_argument("--ws", default=os.environ.get("WHOSAID_WORKSPACE") or None, help="workspace whose whosaid.toml [transcribe] vocabulary parakeet boosts "
                       "(default $WHOSAID_WORKSPACE)")
        q.add_argument("--vocabulary", action="append", metavar="TERM",
                       help="a term parakeet should spell right (repeatable; added to the workspace's)")
        q.add_argument("--no-boost", dest="boost", action="store_false",
                       default=os.environ.get("WHOSAID_LIVE_BOOST", "1") != "0",
                       help="parakeet: greedy decoding, vocabulary ignored (env WHOSAID_LIVE_BOOST=0)")
        q.add_argument("--boost-weight", default=os.environ.get("WHOSAID_LIVE_BOOST_WEIGHT") or str(BOOST_WEIGHT),
                       help=f"parakeet: how hard each term is boosted (default {BOOST_WEIGHT:g}; "
                       "env WHOSAID_LIVE_BOOST_WEIGHT)")
        q.add_argument("--chunk-seconds", type=float, default=20.0)
        q.add_argument("--split-words", action="store_true",
                       default=os.environ.get("WHOSAID_LIVE_SPLIT_WORDS") == "1",
                       help="ask Whisper for word times and split a segment at a speaker change "
                            "(slower; off: the segment is flagged mixed)")
        q.add_argument("--capture", help="follow this recorder temp folder instead of finding it")
        q.add_argument("--once", action="store_true", help="exit after one call")
        q.add_argument("--max-hours", type=float, default=12.0)
    import live_remote  # stdlib; serve / pull / token (#244)
    live_remote.add_serve_args(sv)
    pl = sub.add_parser("pull", help="mirror a `live serve` Mac's sessions into this one's .live/ (#244)")
    pl.add_argument("--into", default=str(DEFAULT_INTO), help="recordings folder (default ~/Recordings)")
    live_remote.add_pull_args(pl)
    sub.add_parser("funnel-guard", help="turn Tailscale Funnel off if the live serve that opened it is gone "
                   "(for a launchd job; #247)")
    tk = sub.add_parser("token", help="create (or print) the live serve token file (#244)")
    tk.add_argument("--token-file")
    s = sub.add_parser("show")
    s.add_argument("--into", default=str(DEFAULT_INTO))
    s.add_argument("--minutes", type=float)
    t = sub.add_parser("status")
    t.add_argument("--into", default=str(DEFAULT_INTO))
    t.add_argument("--json", action="store_true")
    f = sub.add_parser("follow", help="print each new line of the newest live transcript once",
                       description="Print each new line of the newest live transcript once, as it is "
                       "written, and an `ended` line when the call is over. Reads the .jsonl with a "
                       "cursor that survives the file being rewritten; never tail the .md.")
    f.add_argument("--into", default=str(DEFAULT_INTO), help="recordings folder (default ~/Recordings)")
    f.add_argument("--speaker", action="append", metavar="REGEX",
                   help="only lines whose live name or role matches (case-insensitive; repeatable). "
                   "Unnamed lines are kept and marked '? (v9, nearest: B 0.71)'")
    f.add_argument("--exclude-self", action="store_true", help="drop your own mic lines")
    f.add_argument("--named-only", action="store_true", help="drop lines no known voice was matched to")
    f.add_argument("--poll", type=float, default=5.0, help="seconds between reads (default 5)")
    f.add_argument("--format", choices=("text", "jsonl"), default="text")
    f.add_argument("--once", action="store_true", help="exit 0 after the call ends (an `ended` line)")
    f.add_argument("--stale-seconds", type=float, default=STALE_SECONDS,
                   help=f"a session not written for this long is over (default {STALE_SECONDS:.0f})")
    f.add_argument("--max-hours", type=float, default=12.0)
    f.add_argument("--agent", "--events", dest="agent", action="store_true",
                   help="events for an agent monitor instead of lines: utterance, topic_revisit, for_me, "
                   "decision, call_started / call_ended (#217)")
    f.add_argument("--cursor-file", metavar="PATH",
                   help="save the place after each event and resume from it on restart (no gap, no duplicate)")
    f.add_argument("--heartbeat", type=float, metavar="S", help="an `alive` event after S quiet seconds")
    f.add_argument("--self", dest="self_name", action="append", metavar="NAME",
                   help="--agent: your name for for_me (repeatable; default: the registry's self-roled voice)")
    f.add_argument("--flush-seconds", type=float, metavar="S", default=45.0,
                   help="--agent: the file not written for S seconds finishes the last utterance (default 45)")
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("run", "serve", "pull", "token", "funnel-guard", "show", "status", "follow", "-h", "--help"):
        argv.insert(0, "run")  # bare `whosaid live [flags]` means run
    a = p.parse_args(argv)
    if a.cmd == "follow":
        if a.poll <= 0:
            p.error("--poll must be > 0")
        if a.heartbeat is not None and a.heartbeat <= 0:
            p.error("--heartbeat must be > 0")
        if a.agent and a.speaker or a.agent and (a.exclude_self or a.named_only):
            p.error("--agent emits every voice; --speaker, --exclude-self and --named-only are for line mode")
        return cmd_follow(a)
    if a.cmd == "show":
        return cmd_show(a)
    if a.cmd == "status":
        return cmd_status(a)
    if a.cmd == "pull":
        if a.wait < 0 or a.resync <= 0:
            p.error("--wait must be >= 0 and --resync > 0")
        return live_remote.cmd_pull(a)
    if a.cmd == "token":
        return live_remote.cmd_token(a)
    if a.cmd == "funnel-guard":
        return live_remote.cmd_funnel_guard(a)
    if a.cmd == "serve":
        if a.idle_min < 0:
            p.error("--idle-min must be >= 0 (0 = off)")
        if a.funnel:
            a.once = True  # a public feed lives for one call (#247)
    if a.cmd == "serve" and a.serve_only:
        return live_remote.cmd_serve_only(a)
    if a.chunk_seconds < 5:
        p.error("--chunk-seconds must be >= 5")
    if a.asr not in ASR_BACKENDS:  # argparse choices skip env defaults: check here
        p.error(f"--asr / WHOSAID_LIVE_ASR must be one of {', '.join(ASR_BACKENDS)} (got {a.asr!r})")
    try:
        a.boost_weight = float(a.boost_weight)
    except ValueError:
        p.error(f"--boost-weight / WHOSAID_LIVE_BOOST_WEIGHT must be a number (got {a.boost_weight!r})")
    if not a.boost_weight > 0:
        p.error("--boost-weight must be > 0")
    a.model = asr_model(a)  # resolved now, like the other env defaults
    if a.cmd == "serve":
        return live_remote.serve(a, run=lambda: cmd_run(a))
    return cmd_run(a)


if __name__ == "__main__":
    sys.exit(main())
