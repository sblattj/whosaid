#!/usr/bin/env python3
"""
diarize_sherpa.py: fully local speaker diarization + speaker-labeled transcripts.

Runs sherpa-onnx offline speaker diarization (pyannote segmentation-3.0 ONNX +
a configurable speaker-embedding model — NeMo TitaNet-small by default, see the
DIARIZE_EMB_NAME env var; ungated GitHub-release models, CPU) over an audio
file, optionally names the anonymous clusters by matching them against reference
voice clips (enrollment), and merges the result with an MLX-Whisper .json transcript
into a speaker-labeled transcript (<base>.speakers.txt) plus an RTTM file.

Everything stays LOCAL: no audio, text, or embeddings leave the machine.

Invoked by the `whosaid` CLI via:
  uv run --with sherpa-onnx==1.13.8 --with numpy python diarize_sherpa.py <audio> \
      [--whisper-json X.json] [--outdir DIR] [--name BASE] [--num-speakers N] \
      [--ref Name=clip.m4a ...] [--match-threshold 0.50]

Or, to pre-download/verify the models without any audio (used by `whosaid setup`):
  uv run --quiet --with sherpa-onnx==1.13.8 --with numpy python diarize_sherpa.py --ensure-models-only

Models are cached under ~/.cache/sherpa-diarization/ on first use (~30 MB).
"""

import argparse
import concurrent.futures
import json
import math
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

import numpy as np

CACHE = Path(os.environ.get("SHERPA_DIARIZE_CACHE", Path.home() / ".cache" / "sherpa-diarization"))
SEG_TAR_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
SEG_MODEL = CACHE / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
# Embedding model for speaker clustering. Default is NeMo TitaNet-small (English-native): in
# sherpa's own benchmark it runs ~2.5x faster than the 3D-Speaker ERes2Net models (RTF 0.11 vs
# 0.30) and separates English voices at least as cleanly. Alternatives from the same release:
#   3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx      (English ERes2Net)
#   3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx  (Mandarin — set for zh audio)
# Voiceprints in the registry are keyed by this model name, so switching models re-enrolls speakers.
EMB_NAME = os.environ.get(
    "DIARIZE_EMB_NAME", "nemo_en_titanet_small.onnx"
)
# The release tag really is misspelled upstream; try both spellings.
EMB_URLS = [
    f"https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/{EMB_NAME}",
    f"https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongnition-models/{EMB_NAME}",
]
EMB_MODEL = CACHE / EMB_NAME

SAMPLE_RATE = 16000
EMBED_MAX_SECONDS = 30.0  # longest single input to the speaker-embedding model (#56)

# ---- local speaker registry -------------------------------------------------
# Persisted voiceprints (name -> embedding) so a person you identify ONCE is
# auto-named in every future transcript. This is private, derived data: it lives
# OUTSIDE the repo by default (never pushed to public sblattj/whosaid). Override
# with WHOSAID_SPEAKER_DB. The model name is stored alongside each embedding
# because cosine similarity is only meaningful within the same embedding model.
SPEAKER_DB = Path(
    os.environ.get("WHOSAID_SPEAKER_DB", Path.home() / ".config" / "whosaid" / "speakers.json")
)


def log(msg: str) -> None:
    print(f"diarize: {msg}", file=sys.stderr)


def emb_friendly(name: str) -> str:
    """Human-readable label for the active speaker-embedding model (transcript headers)."""
    known = {
        "nemo_en_titanet_small.onnx": "NeMo TitaNet-small",
        "3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx": "3D-Speaker ERes2Net (en)",
        "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx": "3D-Speaker ERes2Net (zh-cn)",
    }
    return known.get(name, name)


# Conventional per-speaker role tags for downstream consumers (e.g. ranking
# action items: boss > self > others). Free-form lowercase tags are allowed —
# this tuple documents the conventional set, it is not a whitelist.
VALID_ROLES = ("self", "boss", "peer", "report", "external")


def normalize_role(role: str) -> str:
    """Normalize a role tag for storage: lowercase + strip; "" means no role."""
    return role.strip().lower()


def _registry_entry(name: str, model: str, embedding: list, added: str,
                    old: dict | None = None, role: str | None = None) -> dict:
    """Build a registry speaker entry, preserving unknown keys (e.g. "role")
    from `old` when overwriting the same (name, model) speaker, then applying
    `role` if given (an empty string removes the "role" key; None leaves it)."""
    entry = {"name": name, "model": model, "embedding": embedding, "added": added}
    if old:
        entry.update({k: v for k, v in old.items() if k not in entry})
    if role is not None:
        if role:
            entry["role"] = role
        else:
            entry.pop("role", None)
    return entry


def load_registry() -> dict:
    """Return {"speakers": [{"name","model","embedding":[...],"added",
    optional "role": str}...]}. The schema is tolerant: unknown keys are kept,
    and a speaker with no "role" simply has none (no migration needed)."""
    try:
        data = json.loads(SPEAKER_DB.read_text())
        if isinstance(data, dict) and isinstance(data.get("speakers"), list):
            return data
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        log(f"WARN speaker registry unreadable ({e}); starting empty")
    return {"speakers": []}


def save_registry(reg: dict) -> None:
    SPEAKER_DB.parent.mkdir(parents=True, exist_ok=True)
    tmp = SPEAKER_DB.with_suffix(".json.part")
    tmp.write_text(json.dumps(reg, indent=2))
    tmp.rename(SPEAKER_DB)


def registry_entries_for_model(reg: dict) -> list:
    """Only embeddings computed with the CURRENT embedding model are comparable."""
    return [s for s in reg.get("speakers", []) if s.get("model") == EMB_NAME and s.get("embedding")]


def fetch(url: str, dest: Path) -> bool:
    try:
        log(f"downloading {url.rsplit('/', 1)[-1]} ...")
        tmp = dest.with_suffix(dest.suffix + ".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.rename(dest)
        return True
    except Exception as e:  # noqa: BLE001
        log(f"WARN download failed ({e})")
        return False


def ensure_models() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    if not SEG_MODEL.exists():
        tar_path = CACHE / "seg.tar.bz2"
        if not fetch(SEG_TAR_URL, tar_path):
            sys.exit("diarize: FATAL could not download the segmentation model")
        with tarfile.open(tar_path, "r:bz2") as tf:
            tf.extractall(CACHE)
        tar_path.unlink()
    else:
        log(f"segmentation model already cached at {SEG_MODEL}")
    if not EMB_MODEL.exists():
        if not any(fetch(u, EMB_MODEL) for u in EMB_URLS):
            sys.exit("diarize: FATAL could not download the embedding model")
    else:
        log(f"embedding model already cached at {EMB_MODEL}")


def load_audio(path: str, start: float | None = None, dur: float | None = None) -> np.ndarray:
    """Decode any ffmpeg-readable audio to mono float32 @16k. No soundfile/librosa needed."""
    cmd = ["ffmpeg", "-v", "error"]
    if start is not None:
        cmd += ["-ss", str(start)]
    cmd += ["-i", path]
    if dur is not None:
        cmd += ["-t", str(dur)]
    cmd += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1"]
    out = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype=np.float32)


def hms(t: float) -> str:
    t = int(t)
    return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}"


def probe_duration(path: str) -> float:
    """Audio duration in seconds via ffprobe (cheap; avoids decoding the whole file)."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path], capture_output=True, text=True, check=True).stdout.strip()
        return float(out)
    except Exception:  # noqa: BLE001
        return 0.0


def probe_creation_time(path: str) -> str | None:
    """Container creation_time tag via ffprobe, as an ISO-8601 string (None if absent).

    Same ffprobe invocation as lib/workspace.py's probe_creation_time(), which owns
    the parsing/normalisation used for folder naming; here the raw tag is enough.
    """
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def whosaid_version() -> str | None:
    """The release this diarizer ships in, read from lib/__init__.py by path.
    This file runs as a script (`uv run python lib/diarize_sherpa.py`), so the
    `lib` package is not importable. `whosaid reprocess` uses the stamp to tell
    current sidecars from pre-1.10 ones."""
    import re
    try:
        text = (Path(__file__).resolve().parent / "__init__.py").read_text()
    except OSError:
        return None
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else None


def source_metadata(path: str) -> dict:
    """Recording provenance for the sidecar: absolute path, duration, creation time.

    Saves consumers an out-of-band ffprobe call to derive per-meeting timestamps.
    """
    return {
        "path": str(Path(path).resolve()),
        "duration_seconds": round(probe_duration(path), 3) or None,
        "creation_time": probe_creation_time(path),
    }


def wants_chunked(args, total_dur: float, chunk_seconds: float, jobs: int) -> bool:
    """Chunked (parallel windows) vs whole-file diarization.

    Auto-chunk only long audio (>15 min), but honor an EXPLICIT --chunk-seconds at any
    length. A speaker range (--min/--max-speakers without an exact count) also takes the
    chunked path when the audio is long enough to split: whole-file FastClustering takes
    only an exact count, so it would ignore the bound (#59: a 15 min call came back with
    42 speakers under --max-speakers 8)."""
    explicit_chunk = bool(args.chunk_seconds and args.chunk_seconds > 0)
    bounded = (args.num_speakers < 0 and bool(args.min_speakers or args.max_speakers)
               and not (args.min_speakers and args.min_speakers == args.max_speakers))
    return ((not args.no_chunk) and jobs > 1 and 0 < chunk_seconds < total_dur
            and (total_dur > 900.0 or explicit_chunk or bounded))


def make_diar_config(num_speakers: int):
    """Build the sherpa diarization config. Imported lazily so worker processes can call it."""
    import sherpa_onnx
    return sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(SEG_MODEL)),
        ),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMB_MODEL)),
        clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers, threshold=0.5),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )


def make_embed(ex):
    """Return an embed(wave)->unit-vector closure over a sherpa embedding extractor."""
    def embed_one(wave: np.ndarray) -> np.ndarray:
        st = ex.create_stream()
        st.accept_waveform(SAMPLE_RATE, wave)
        st.input_finished()
        v = np.array(ex.compute(st), dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    def embed(wave: np.ndarray) -> np.ndarray:
        # The embedding model crashes on very long input (#56: a ~145 s monologue hit an
        # ONNX broadcast error and killed the whole diarization). Embed long waves in
        # equal pieces of at most EMBED_MAX_SECONDS and average the unit vectors (duration-weighted).
        step = int(EMBED_MAX_SECONDS * SAMPLE_RATE)
        if len(wave) <= step:
            return embed_one(wave)
        pieces = np.array_split(wave, -(-len(wave) // step))  # equal pieces, none above step
        v = sum(len(p) * embed_one(p) for p in pieces)
        return v / (np.linalg.norm(v) + 1e-9)
    return embed


def cluster_embeddings(samples: np.ndarray, segs: list, embed, key: str = "speaker") -> dict:
    """One embedding per cluster, from up to ~40s of that cluster's longest turns.
    `segs` times must be relative to `samples` (window-local for a chunk)."""
    out = {}
    for cid in sorted({s[key] for s in segs}):
        turns = sorted((s for s in segs if s[key] == cid),
                       key=lambda s: s["end"] - s["start"], reverse=True)
        chunks, total = [], 0.0
        for t in turns:
            d = min(t["end"] - t["start"], 40.0 - total)
            if d <= 0.5:
                continue
            chunks.append(samples[int(t["start"] * SAMPLE_RATE):int((t["start"] + d) * SAMPLE_RATE)])
            total += d
            if total >= 40.0:
                break
        if chunks:
            out[cid] = embed(np.concatenate(chunks))
    return out


def diarize_window(payload: tuple) -> list:
    """Worker (own process): segment one [start, start+dur) window and embed each turn.

    Returns global-time segments, each with a per-turn voiceprint (`emb`) when the turn
    is long enough to embed. We deliberately do NOT trust the per-chunk cluster ids —
    identities are recovered globally in cluster_segments() so speakers stay consistent
    across chunk boundaries."""
    audio_path, start, dur = payload
    import sherpa_onnx  # re-imported per process (spawn)
    samples = load_audio(audio_path, start=start, dur=dur)
    if samples.size == 0:
        return []
    result = sherpa_onnx.OfflineSpeakerDiarization(make_diar_config(-1)).process(samples).sort_by_start_time()
    if len(result) == 0:
        return []
    ex = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMB_MODEL)))
    embed = make_embed(ex)
    out = []
    for s in result:
        seg = {"start": float(s.start) + start, "end": float(s.end) + start}
        if s.end - s.start >= 0.5:
            wave = samples[int(s.start * SAMPLE_RATE):int(s.end * SAMPLE_RATE)]
            if wave.size > 0:
                seg["emb"] = embed(wave).tolist()
        out.append(seg)
    return out


def _cos(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / ((np.linalg.norm(a) + 1e-9) * (np.linalg.norm(b) + 1e-9)))


# Upper bound on the auto-detected speaker count. It is a BOUND, not a target:
# an estimate that lands on the cap is treated as a FAILED estimate (the run
# still proceeds, but `saturated` is set, the WARN fires and the count warning
# is written into the speaker cards) rather than as a result. See GitHub #5.
SPEAKER_CAP = 20

# Same-speaker cosine cut for the agglomerative count estimate, calibrated
# against REAL TitaNet-small per-turn embeddings.
#
# With AVERAGE linkage the distance between two groups converges to the MEAN
# pairwise similarity between them, so the usable cut is between mean-intra and
# mean-inter, and the robust choice is the midpoint of the band over which the
# true count holds.
#
# Measured (not assumed) on two 17.8-minute 6-voice fixtures put through this
# exact pipeline — 65 and 72 embedded turns, 192-dim embeddings:
#   intra-speaker cosine  mean 0.902 (p10 0.815) / mean 0.891 (p10 0.721)
#   inter-speaker cosine  mean 0.252 (p90 0.452) / mean 0.256 (p90 0.454)
# k == 6 (the true count) holds for a cut in [0.55, 0.61] on the harder
# channel-varied fixture and [0.44, 0.61] on the clean one; 0.58 is the
# midpoint of the intersection.
#
# NB issue #5 states same-speaker turns sit at 0.6-0.8. That is NOT what this
# model produces on this path: per-turn intra-speaker similarity measures ~0.90,
# with the 0.6-0.8 range being roughly the p10 tail. A cut calibrated to the
# quoted 0.6-0.8 lands near 0.45 and OVER-merges — it returned 5 speakers for 6
# on the channel-varied fixture, which is how this number was corrected.
AGGLOM_THRESHOLD = float(os.environ.get("WHOSAID_COUNT_THRESHOLD", "0.58"))

# A cluster none of whose turns reaches SUBSTANTIVE_TURN_SECONDS is not, by
# itself, evidence of another speaker: a TitaNet-small print of a sub-2 s turn
# is noisy enough that the same voice's "yeah"/"right" scatter into clusters of
# their own. Measured on 32 synthetic meetings (test/diarize_eval, 2-6 TTS
# voices, 1-3 min): most extra clusters the 0.58 cut minted were made only of
# turns under 2 s, and the estimate was right on 6/32. Such a cluster is folded
# into the nearest substantive voice when its centroid reaches BRIEF_VOICE_GATE
# against it, and is KEPT as a cluster when it is far from every one, so a
# brief guest with a distinct voice keeps their words (and a SPEAKER_NN label to
# hand-relabel) instead of being merged into somebody else. Same-voice
# fragments sat mostly at cosine 0.40-0.70 to their own voice, brief distinct
# guests at 0.23-0.38. With the fold the estimate was right on 21/32. Whether a
# kept brief cluster also counts toward the headcount is a separate decision,
# made by UNCOUNTED_MAX_TALK_SECONDS below: under 1 s of total talk it does not.
SUBSTANTIVE_TURN_SECONDS = 2.0
BRIEF_VOICE_GATE = 0.40

# An ANONYMOUS cluster (still its SPEAKER_NN label: no registry/ref/absorb name,
# no hand or local label) whose total talk time across all its turns is strictly
# under this many seconds is UNCOUNTED: its turns, words and SPEAKER_NN label stay
# in the segments, transcript and RTTM (so `relabel SPEAKER_NN=Name` still works
# and nothing said is lost), but it is left out of the headcount (`num_speakers`),
# the speaker cards, the transcript's "# Speakers (N)" header and the attendee
# list, and it is listed in the sidecar's `uncounted`. A named cluster is never
# uncounted, however short. Why a talk-time cut and not a similarity fold: the
# stray fragments of a present speaker ("yeah", clipped 1 s turns) score only
# 0.09-0.47 against that speaker, so no similarity threshold can fold them.
# Measured on 32 synthetic meetings (refs and refs-subset modes, v1.12.0
# outputs): hiding anonymous clusters under 1.0 s removes 5 (refs) / 4
# (refs-subset) stray fragments of present speakers and hides 1 / 3 clusters
# that were the only trace of a real one-line guest; exact headcount 20 -> 23 /
# 20 -> 22 of 32. A 2.0 s cut hid 13 / 12 fragments but also 3 / 6 real guests
# (20 -> 22 / 20 -> 21), so the cut stays at 1.0 s. If every cluster would be
# uncounted (a clip that is all brief), none is, so the headcount is never 0.
#
# GUEST labels (count_estimate["guest_labels"]) are uncounted whatever their
# talk. The substantive-count recovery mints one per sub-1 s turn far from every
# voice (cluster_estimated); none of them can hold an embedded turn >= 1 s. Their
# talk can still pass 1.0 s once un-embedded sub-0.5 s fragments inherit the
# nearest embedded label in time: on a real 2-person recording three of them
# reached 1.15-1.37 s that way and the headcount came out 5. A guest label that
# gets a name is counted, like any named cluster.
UNCOUNTED_MAX_TALK_SECONDS = 1.0


def uncounted_clusters(segs: list, names: dict, speakers: list | None = None,
                       always=None) -> list:
    """Sorted anonymous SPEAKER_NN labels whose total talk is under
    UNCOUNTED_MAX_TALK_SECONDS, plus anonymous labels in `always` (guest labels
    of the substantive-count recovery) whatever their talk. Talk is rounded to
    the RTTM's millisecond so a cluster of exactly 1.0 s (e.g. 5.3 - 4.3) is
    counted despite float error."""
    if speakers is None:
        speakers = sorted({s["speaker"] for s in segs})
    always = set(always or ())
    talk = {sp: 0.0 for sp in speakers}
    for s in segs:
        talk[s["speaker"]] = talk.get(s["speaker"], 0.0) + (s["end"] - s["start"])
    out = sorted(sp for sp in speakers
                 if names.get(sp, sp) == sp
                 and (sp in always or round(talk[sp], 3) < UNCOUNTED_MAX_TALK_SECONDS))
    return [] if len(out) >= len(speakers) else out


def fold_brief_clusters(X: np.ndarray, labels: np.ndarray, durations) -> tuple:
    """Fold clusters made only of short turns into the nearest substantive voice.

    Returns (labels renumbered 0..k-1, {"primary_k", "folded", "kept_brief"}).
    A no-op when no cluster has a substantive turn (nothing to fold into)."""
    duration = np.asarray(durations, dtype=float)
    k = int(labels.max()) + 1 if len(labels) else 0
    sub = [c for c in range(k) if np.any(duration[labels == c] >= SUBSTANTIVE_TURN_SECONDS)]
    info = {"primary_k": k, "folded": 0, "kept_brief": 0}
    if not sub or len(sub) == k:
        return labels, info
    C = np.array([X[labels == c].sum(axis=0) for c in sub])
    C /= np.linalg.norm(C, axis=1, keepdims=True) + 1e-9
    out = labels.copy()
    for c in range(k):
        if c in sub:
            continue
        v = X[labels == c].sum(axis=0)
        sims = (v / (np.linalg.norm(v) + 1e-9)) @ C.T
        if float(sims.max()) >= BRIEF_VOICE_GATE:
            out[labels == c] = sub[int(np.argmax(sims))]
            info["folded"] += 1
        else:
            info["kept_brief"] += 1
    _, out = np.unique(out, return_inverse=True)
    return out.astype(int), info


def _average_linkage_merges(D: np.ndarray) -> list:
    """Full average-linkage (UPGMA) dendrogram over a square distance matrix.

    Uses the nearest-neighbour-chain algorithm, which is exact for average
    linkage (a reducible Lance-Williams method) and runs in O(n^2) time with
    O(n^2) memory — the naive "rescan the whole matrix per merge" loop is
    O(n^3) and would not survive the ~700 turns of a 52-minute meeting.

    Returns [(height, a, b), ...] where `a` and `b` are the row indices of the
    two groups merged at cosine distance `height`. The surviving row is `a`.
    Because average linkage is monotone the list can be cut by height in any
    order, so `_cut_merges` just unions every merge below the cut.
    """
    n = D.shape[0]
    D = np.array(D, dtype=np.float64, copy=True)
    np.fill_diagonal(D, np.inf)
    size = np.ones(n)
    dead = np.zeros(n, dtype=bool)
    merges: list = []
    chain: list = []
    for _ in range(n - 1):
        if not chain:
            chain = [int(np.flatnonzero(~dead)[0])]
        while True:
            a = chain[-1]
            row = D[a]
            b = int(np.argmin(row))
            # Prefer the previous chain link on ties, or an exact-tie pair can
            # chase each other forever without ever forming a reciprocal pair.
            if len(chain) >= 2 and row[chain[-2]] <= row[b]:
                b = chain[-2]
            if len(chain) >= 2 and b == chain[-2]:
                break
            chain.append(b)
        height = float(D[chain[-1], chain[-2]])
        b = chain.pop()
        a = chain.pop()
        merges.append((height, a, b))
        na, nb = size[a], size[b]
        newrow = (na * D[a] + nb * D[b]) / (na + nb)   # Lance-Williams, average linkage
        newrow[a] = np.inf
        newrow[b] = np.inf
        D[a] = newrow
        D[:, a] = newrow
        D[b, :] = np.inf
        D[:, b] = np.inf
        size[a] = na + nb
        dead[b] = True
    return merges


def _cut_merges(n: int, merges: list, cutoff: float) -> np.ndarray:
    """Flat labels from a dendrogram, keeping every merge below `cutoff`."""
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for height, a, b in merges:
        if height < cutoff:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
    order: dict = {}
    labels = np.empty(n, dtype=int)
    for i in range(n):
        r = find(i)
        if r not in order:
            order[r] = len(order)
        labels[i] = order[r]
    return labels


def agglomerative_labels(X: np.ndarray, thresh: float = AGGLOM_THRESHOLD) -> np.ndarray:
    """Average-linkage clustering of unit-norm embeddings, cut at cosine `thresh`."""
    n = len(X)
    if n <= 1:
        return np.zeros(n, dtype=int)
    D = 1.0 - (np.asarray(X, dtype=np.float32) @ np.asarray(X, dtype=np.float32).T)
    return _cut_merges(n, _average_linkage_merges(D), 1.0 - thresh)


SUGGEST_MIN_MEMBERS = 3   # the fallback's own "supported cluster" size


def suggest_max_speakers(R: np.ndarray, merges: list, thresh: float, cap: int,
                         min_speakers: int = 0):
    """A `--max-speakers N` hint for a saturated estimate whose recovery abstained (#59).

    N = the number of clusters with >= SUGGEST_MIN_MEMBERS substantive turns
    (>= 1.0 s, the rows of `R`) at the calibrated cut `thresh` (the ladder's top
    rung), raised to max(2, min_speakers). None when N would be >= `cap`.

    Why this definition:
    - Substantive turns only: the saturation in #59 (raw_k 44-356) comes from
      short noisy turns that each open a singleton cluster; the recovery ladder
      already restricts itself to the same >= 1.0 s pool.
    - >= 3 members: the fallback's own support test (`sizes >= 3`) for a cluster
      being a voice rather than an isolated long noisy turn.
    - The calibrated cut, NOT the lowest ladder rung (thresh - 0.18): measured on
      the synthetic 6-voice fixture in the calibrated regime (intra ~0.90, inter
      ~0.25; test/estimate_k_test.py turns(6, 30, seed=9)), the 0.40 rung merges
      two distinct voices into one, so it would hint 5 for 6 people. The ladder
      only trusts a lower rung when two rungs agree (a plateau); a lone rung has
      no such check. The hint is a --max-speakers BOUND, and the two errors are
      not symmetric: a hint that is too high leaves extra anonymous clusters,
      which the fold pass repairs, while a hint that is too low merges real people
      and cannot be undone. So it errs high.
    - It is NOT applied: recovery abstained because a brief distinct voice may
      exist (#59 proposal 3 keeps that guard), so the human decides.
    - No clamp down to cap - 1: when the substantive voices alone reach the cap,
      nothing says the meeting has fewer people, and a hint of cap - 1 would ask
      the user to merge real voices (25 distinct voices would get "19"; 6 voices
      against a cap of 6 would get "5"). Saying nothing is the honest answer.
    - Raised to 2 (fewer is not a conversation) and to an explicit
      --min-speakers, because main() rejects --max-speakers below --min-speakers.
    Deterministic: average linkage + a fixed cut, no randomness."""
    lab = _cut_merges(len(R), merges, 1.0 - thresh)
    sizes = np.bincount(lab)
    count = max(int((sizes >= SUGGEST_MIN_MEMBERS).sum()), 2, int(min_speakers or 0))
    return count if count < int(cap) else None


# Substantive voice count, APPLIED (not just hinted) when the auto count
# saturates, the plateau recovery abstains and the caller set no --max-speakers.
# That is exactly the case where today's output is already flagged untrustworthy:
# k pinned at the cap of 20, spherical k-means then cuts the meeting into slivers.
#
# Measured on a real 28.6-minute 2-person recording (244 embedded turns, 202 of
# them >= 1 s): the 0.58 cut gave raw_k 73, the brief fold 28, k 20; the ladder on
# >= 1 s turns gave 38/27/18/13 (no plateau). At the calibrated cut, the clusters
# with >= SUGGEST_MIN_MEMBERS reliable turns had 109, 39, 7 and 6 members (talk
# 834 s, 509 s, 12 s, 13 s). The two big ones are the two people (centroid cosine
# 0.36). The 7- and 6-member clusters score 0.79 and 0.70 against the first person
# and 0.27 / 0.19 against the second: the same voice in another register, kept
# out of the brief fold only because each holds one turn >= 2 s. So
# suggest_max_speakers said 4 for 2 people.
#
# The fix absorbs a MINOR cluster (under MINOR_TALK_SHARE of the kept clusters'
# total talk) into the most similar cluster with MORE talk when their centroid
# cosine reaches MINOR_ABSORB_GATE. 0.60 sits in the empty band between a
# stranger's per-turn p90 (~0.45) and the same person's p10 (~0.72) measured for
# AGGLOM_THRESHOLD, and these are centroids, which separate more cleanly than
# turns. A distinct third voice survives either way: it is not minor when it
# holds >= 5% of the talk, and a minor one far from everyone stays a voice.
# Rollback: WHOSAID_COUNT_RECOVERY=legacy restores the hint-only behavior
# (suggested_max reported, k left at the bound). Read at call time.
MINOR_TALK_SHARE = 0.05
MINOR_ABSORB_GATE = 0.60


def count_recovery_mode() -> str:
    """'legacy' when env WHOSAID_COUNT_RECOVERY=legacy, else 'substantive'.

    Read through a function (not at import time) so tests can flip the env var."""
    raw = os.environ.get("WHOSAID_COUNT_RECOVERY", "").strip().lower()
    return "legacy" if raw == "legacy" else "substantive"


def substantive_voice_count(R: np.ndarray, Rdur, merges: list, thresh: float, cap: int,
                            min_speakers: int = 0) -> tuple:
    """(count, absorbed_minor) of real voices among the substantive turns `R`.

    Cut at `thresh`, keep clusters with >= SUGGEST_MIN_MEMBERS members, then
    repeatedly absorb the minor cluster with the least talk into the most similar
    kept cluster with more talk when their centroid cosine >= MINOR_ABSORB_GATE.
    count is raised to max(2, min_speakers) and is None when it would be >= cap
    (as in suggest_max_speakers, the substantive voices alone reaching the cap
    say nothing about a smaller meeting). Deterministic: no randomness."""
    lab = _cut_merges(len(R), merges, 1.0 - thresh)
    Rdur = np.asarray(Rdur, dtype=float)
    sizes = np.bincount(lab)
    kept = [c for c in range(len(sizes)) if sizes[c] >= SUGGEST_MIN_MEMBERS]
    sums = {c: R[lab == c].sum(axis=0).astype(np.float64) for c in kept}
    talk = {c: float(Rdur[lab == c].sum()) for c in kept}
    total = sum(talk.values())
    absorbed = 0
    stuck: set = set()
    while True:
        minors = sorted((c for c in sums if c not in stuck and total > 0
                         and talk[c] < MINOR_TALK_SHARE * total), key=lambda c: (talk[c], c))
        if not minors:
            break
        c = minors[0]
        larger = [o for o in sums if o != c and talk[o] > talk[c]]
        v = sums[c] / (np.linalg.norm(sums[c]) + 1e-9)
        best, best_sim = None, -2.0
        for o in larger:
            sim = float(v @ (sums[o] / (np.linalg.norm(sums[o]) + 1e-9)))
            if sim > best_sim:
                best, best_sim = o, sim
        if best is None or best_sim < MINOR_ABSORB_GATE:
            stuck.add(c)
            continue
        sums[best] = sums[best] + sums.pop(c)
        talk[best] += talk.pop(c)
        absorbed += 1
    count = max(len(sums), 2, int(min_speakers or 0))
    return (count if count < int(cap) else None), absorbed


def dump_estimate_inputs(base: str | None, X: np.ndarray, durations, est: dict,
                         suffix: str = "") -> None:
    """Save what estimate_speakers saw to $WHOSAID_DUMP_EMBEDDINGS/<base><suffix>.npz.

    Opt-in and off by default: the count-eval harness (test/count_eval/) re-runs
    the estimator on these offline against labeled headcounts. Voiceprints are
    private, so the files stay wherever the user points the variable. Read at
    call time, like default_anchor_threshold, so tests can flip it."""
    out_dir = os.environ.get("WHOSAID_DUMP_EMBEDDINGS", "").strip()
    if not out_dir or not base:
        return
    path = Path(out_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    target = path / f"{base}{suffix}.npz"
    np.savez(target, X=np.asarray(X, dtype=np.float32),
             durations=np.asarray(durations, dtype=np.float64),
             raw_k=np.int64(est["raw_k"]), threshold=np.float64(est["threshold"]),
             cap=np.int64(est["cap"]), min_speakers=np.int64(est.get("min") or 0),
             max_speakers=np.int64(est.get("max") or 0))
    log(f"count eval: dumped {len(X)} turn embeddings -> {target}")


def estimate_speakers(X: np.ndarray, thresh: float = AGGLOM_THRESHOLD,
                      cap: int = SPEAKER_CAP, min_speakers: int = 0,
                      max_speakers: int = 0, durations=None) -> dict:
    """Estimate the speaker count by agglomerative clustering of per-turn voiceprints.

    The old farthest-first pass opened a new center whenever a turn's similarity
    to every existing center fell below a threshold. That is order-dependent and
    compares each turn to a SINGLE turn, so on real meeting audio — where
    same-speaker turns sit at 0.6-0.8 depending on channel and prosody — it kept
    minting centers until it pinned at the cap on every long recording (#5).
    Average linkage instead compares GROUP means, which is exactly the quantity
    that separates cleanly, and needs no cap to terminate.

    `cap` (and `max_speakers`, which lowers it) is a bound only. `saturated`
    retains the primary result even when the duration-filtered plateau recovery
    succeeds. Recovery fits substantive turns and requires excluded short turns
    to resemble them; a distinct brief voice makes it abstain.

    When the result is saturated, recovery abstains and the caller set no
    `max_speakers`, the substantive voice count (substantive_voice_count, which
    also absorbs minor same-voice clusters) is applied as k, recorded as fallback
    method "substantive-count", and `suggested_max` is None. With env
    WHOSAID_COUNT_RECOVERY=legacy, or when those voices alone reach the cap, k
    stays at the bound and `suggested_max` carries a `--max-speakers N` hint (#59;
    see suggest_max_speakers), reporting only: `k` and `labels` ignore it.

    When the caller DID set `max_speakers` (#75), the bound caps the estimate and
    never sets it: if the primary saturates at the bound and the plateau
    abstains, the substantive voice count (suggest_max_speakers against the
    bound) is applied as k, recorded as fallback method
    "bounded-substantive-count". If the substantive voices alone reach the bound,
    k stays at the bound. `suggested_max` stays None in that path.

    Returns {"method", "threshold", "k", "raw_k", "cap", "min", "max",
             "saturated", "labels", "fallback", "suggested_max"}.
    """
    labels = agglomerative_labels(X, thresh)
    raw_k = int(labels.max()) + 1 if len(labels) else 0
    eff_cap = min(cap, max_speakers) if max_speakers and max_speakers > 0 else cap
    saturated = raw_k >= eff_cap
    brief = None
    if durations is not None and raw_k > 1:
        labels, brief = fold_brief_clusters(X, labels, durations)
        if brief["folded"]:
            log(f"speaker-count: folded {brief['folded']} short-turn-only cluster(s) into "
                f"substantive voices ({raw_k} -> {int(labels.max()) + 1})")
    k = min(int(labels.max()) + 1 if len(labels) else 0, eff_cap)
    fallback = None
    suggested = None   # reporting only (#59); never feeds back into k or the labels
    # Duration filtering is only a recovery path, never the normal estimator.
    # A stable cut on substantive turns is evidence for a count; a smaller cap
    # alone is not. Keep the primary result and saturation for auditability.
    # Judged on the folded count: once the brief fold has explained the extra
    # clusters there is nothing left for the plateau to recover (on a 6-voice
    # synthetic meeting it otherwise collapsed a correct 6 to 2).
    if durations is not None and (saturated or k > max(3, len(X) // 4)):
        duration = np.asarray(durations, dtype=float)
        reliable = np.flatnonzero(duration >= 1.0)
        if len(reliable) >= 10:
            R = X[reliable]
            merges = _average_linkage_merges(1.0 - R @ R.T)
            ladder = []
            chosen = None
            # If the filter excluded nothing, the ladder merely re-cuts the same
            # turns at looser thresholds: that is not recovery, and on a 15-turn
            # 6-voice meeting it merged six voices into two.
            cuts = (thresh, thresh - 0.06, thresh - 0.12, thresh - 0.18) if len(reliable) < len(X) else ()
            for cut in cuts:
                lab = _cut_merges(len(R), merges, 1.0 - cut)
                count = int(lab.max()) + 1
                ladder.append(count)
                if len(ladder) >= 2 and count == ladder[-2] and count < k and count < eff_cap:
                    # Do not collapse into a count supported only by isolated
                    # long noisy turns. Brief distinct guests can still survive
                    # as clusters; require most, not all, turns to be supported.
                    sizes = np.bincount(lab)
                    centers = np.array([R[lab == c].sum(axis=0) for c in range(count)])
                    centers /= np.linalg.norm(centers, axis=1, keepdims=True) + 1e-9
                    short = X[duration < 1.0]
                    # A brief guest must not disappear merely for being brief.
                    # If even one excluded voice is far from all substantive
                    # voices, abstain: embeddings alone cannot call it noise.
                    explained_short = (not len(short) or
                                       bool(np.all(np.max(short @ centers.T, axis=1) >= 0.40)))
                    if int(sizes[sizes >= 3].sum()) >= 0.9 * len(R) and explained_short:
                        chosen = count
                        break
            if chosen is not None:
                k = chosen
                fallback = {"method": "duration-filtered-plateau", "k": chosen,
                            "reliable_turns": int(len(reliable)),
                            "excluded_short_turns": int(len(X) - len(reliable)),
                            "counts": ladder, "threshold": round(float(cut), 4)}
            elif saturated and k >= eff_cap:
                if max_speakers and max_speakers > 0:
                    # #75: a bound caps the estimate, it never sets it. The primary
                    # saturated and the plateau abstained, so count the substantive
                    # voices against the BOUND (None = they alone reach it: k stays).
                    # #262: the same minor same-voice absorb as the unbounded path,
                    # or a bound (a workspace max_speakers = 8) made a 2-person call
                    # come out as 5. Legacy keeps the #75 count with no absorb.
                    absorbed = None
                    if count_recovery_mode() == "legacy":
                        n_sub = suggest_max_speakers(R, merges, thresh, eff_cap, min_speakers)
                    else:
                        n_sub, absorbed = substantive_voice_count(
                            R, duration[reliable], merges, thresh, eff_cap, min_speakers)
                    if n_sub is not None:
                        k = n_sub
                        fallback = {"method": "bounded-substantive-count", "k": int(n_sub),
                                    "reliable_turns": int(len(reliable)),
                                    "excluded_short_turns": int(len(X) - len(reliable)),
                                    "bound": int(eff_cap)}
                        if absorbed is not None:
                            fallback["absorbed_minor"] = int(absorbed)
                else:
                    n_sub = None
                    if count_recovery_mode() != "legacy":
                        # The output is already flagged untrustworthy here, so apply
                        # the substantive voice count rather than only hinting it
                        # (see MINOR_ABSORB_GATE). None = the voices alone reach the
                        # cap: fall through to the hint, which is then None too.
                        n_sub, absorbed = substantive_voice_count(
                            R, duration[reliable], merges, thresh, cap, min_speakers)
                    if n_sub is not None and n_sub < k:
                        k = n_sub
                        fallback = {"method": "substantive-count", "k": int(n_sub),
                                    "reliable_turns": int(len(reliable)),
                                    "excluded_short_turns": int(len(X) - len(reliable)),
                                    "absorbed_minor": int(absorbed)}
                    else:
                        suggested = suggest_max_speakers(R, merges, thresh, cap, min_speakers)
    if min_speakers and min_speakers > 0:
        k = max(k, min_speakers)
    k = max(1, min(k, len(X)))
    if fallback:
        log(f"speaker-count recovery: primary {raw_k} -> stable substantive count {k}")
    elif saturated and k >= eff_cap:
        log(f"WARN speaker-count estimate hit the bound of {eff_cap} "
            f"(agglomerative at cosine {thresh:.2f} found {raw_k}); the count is NOT trustworthy"
            + (f"; try --max-speakers {suggested}" if suggested else ""))
    return {
        "method": "agglomerative",
        "threshold": round(float(thresh), 4),
        "k": int(k),
        "raw_k": int(raw_k),
        "cap": int(cap),
        "min": int(min_speakers) if min_speakers and min_speakers > 0 else None,
        "max": int(max_speakers) if max_speakers and max_speakers > 0 else None,
        "saturated": bool(saturated),
        "labels": labels,
        "fallback": fallback,
        "suggested_max": suggested,
        "brief_fold": brief,
    }


def cluster_estimated(X, estimate, durations, guest_out: list | None = None):
    """Fit recovered counts on reliable turns, then assign every original turn.

    `guest_out`, when a list, receives the label ids minted for far-away brief
    turns on the substantive-count path (always uncounted: uncounted_clusters)."""
    if estimate.get("fallback"):
        reliable = np.flatnonzero(np.asarray(durations) >= 1.0)
        R = X[reliable]
        if estimate["k"] > len(R):
            # Explicit lower bounds outrank duration filtering.
            return spherical_kmeans(X, estimate["k"])
        labs = spherical_kmeans(R, min(estimate["k"], len(R)))
        centers = np.array([R[labs == c].sum(axis=0) for c in sorted(set(labs))])
        centers /= np.linalg.norm(centers, axis=1, keepdims=True) + 1e-9
        sims = X @ centers.T
        out = np.argmax(sims, axis=1)
        if estimate["fallback"].get("method") == "substantive-count":
            # Guest preservation: a sub-1 s turn far from every substantive voice
            # gets a label of its own instead of being pinned onto someone else.
            # Such a label is always uncounted (cluster_segments records it in
            # estimate["guest_labels"]), so it keeps its words without
            # inflating the headcount.
            far = np.flatnonzero((np.asarray(durations) < 1.0)
                                 & (np.max(sims, axis=1) < BRIEF_VOICE_GATE))
            for j, i in enumerate(far):
                out[i] = len(centers) + j
                if guest_out is not None:
                    guest_out.append(int(out[i]))
        return out
    return spherical_kmeans(X, estimate["k"])


def estimate_k(X: np.ndarray, thresh: float = AGGLOM_THRESHOLD,
               cap: int = SPEAKER_CAP) -> int:
    """Speaker count only; see estimate_speakers for the full estimate record."""
    return estimate_speakers(X, thresh=thresh, cap=cap)["k"]


def spherical_kmeans(X: np.ndarray, k: int, iters: int = 100, restarts: int = 8) -> np.ndarray:
    """Cluster unit-norm embeddings on cosine similarity (k-means++ init, best of `restarts`)."""
    n = len(X)
    if k >= n:
        return np.arange(n)
    rng = np.random.default_rng(0)
    best_labels, best_score = None, -1e18
    for _ in range(restarts):
        centers = [X[rng.integers(n)]]
        for _ in range(1, k):
            sims = np.max(X @ np.array(centers).T, axis=1)
            d2 = np.clip(1.0 - sims, 0, None) ** 2
            total = d2.sum()
            centers.append(X[rng.integers(n) if total < 1e-12 else rng.choice(n, p=d2 / total)])
        C = np.array(centers, dtype=np.float32)
        labels = np.zeros(n, dtype=int)
        for _ in range(iters):
            new_labels = np.argmax(X @ C.T, axis=1)
            if np.array_equal(new_labels, labels) and _ > 0:
                break
            labels = new_labels
            for j in range(k):
                m = X[labels == j]
                if len(m):
                    v = m.sum(axis=0)
                    C[j] = v / (np.linalg.norm(v) + 1e-9)
                else:
                    C[j] = X[rng.integers(n)]
        score = float(np.sum(np.max(X @ C.T, axis=1)))
        if score > best_score:
            best_score, best_labels = score, labels
    return best_labels


# Cosine a single TURN must reach against an ENROLLED voiceprint before that turn
# is pinned to that person's cluster (`--expected-speakers`, GitHub issue #1 part 4).
#
# This gate sits on the SAME per-turn quantity the count estimator was calibrated
# against, measured on real TitaNet-small embeddings through this exact pipeline
# (two 17.8-minute 6-voice fixtures, 65 and 72 embedded turns, 192-dim):
#   intra-speaker cosine  mean 0.902 (p10 0.815) / mean 0.891 (p10 0.721)
#   inter-speaker cosine  mean 0.252 (p90 0.452) / mean 0.256 (p90 0.454)
# so the empty band between a stranger's p90 (~0.45) and the same person's p10
# (~0.72) is roughly [0.46, 0.72]. 0.70 sits at the TOP of that band, just under
# the intra-speaker p10, and that asymmetry is deliberate: this is not the count
# cut (AGGLOM_THRESHOLD 0.58, which compares GROUP means, where the midpoint is
# right) but a per-turn IDENTITY assertion, where the two errors are not
# symmetric. A false anchor writes a real person's name onto someone else's
# words and is invisible in the output; a missed anchor merely drops the turn
# into the residual pool, where the ordinary estimator + the absorb pass still
# have a chance to recover it. So we buy precision with recall: at 0.70 roughly
# the bottom decile of genuine same-speaker turns falls through to the residual
# clustering, while a stranger would have to score ~5 sigma above their mean to
# be pinned. Raise it if you see a name on the wrong turns; lower it (towards
# ~0.55) on channel-varied audio where one person's turns score low.
DEFAULT_ANCHOR_THRESHOLD = 0.70


def default_anchor_threshold() -> float:
    """argparse default for --anchor-threshold: env WHOSAID_ANCHOR_THRESHOLD wins.

    Read through a function (not at import time) so tests can flip the env var
    and observe the new default without reloading the module.
    """
    raw = os.environ.get("WHOSAID_ANCHOR_THRESHOLD", "")
    try:
        return float(raw) if raw.strip() else DEFAULT_ANCHOR_THRESHOLD
    except ValueError:
        return DEFAULT_ANCHOR_THRESHOLD


def cluster_segments(all_segments: list, num_speakers: int, min_speakers: int = 0,
                     max_speakers: int = 0, anchors: list | None = None,
                     anchor_threshold: float | None = None,
                     dump_base: str | None = None,
                     turn_out: dict | None = None,
                     span_out: dict | None = None) -> tuple:
    """Assign every segment a global speaker by clustering ALL per-turn voiceprints at
    once — a global view that matches whole-file quality even though the segmentation
    ran chunk-by-chunk.

    Returns (segments with SPEAKER_NN, {SPEAKER_NN: centroid}, speakers, estimate,
    anchor_info), where `estimate` is the estimate_speakers record (minus its label
    array) or None when the count came from an explicit --num-speakers.

    `anchors` (GitHub issue #1 part 4) is a list of (name, embedding) for the people
    named by --expected-speakers. When given, clustering is ANCHORED: every embedded
    turn is compared to each anchor voiceprint, a turn whose best anchor cosine is
    >= `anchor_threshold` is pinned to that anchor's cluster, and only the RESIDUAL
    turns go through the ordinary estimator + k-means (so min/max/cap bound the
    number of UNKNOWN speakers, not the total). An anchor that received zero turns
    is dropped — that person did not attend — which is exactly the failure mode an
    exact --num-speakers has on a varying-attendance roster.

    `anchor_info` is None on the unanchored path; otherwise
    {"threshold", "anchored": {SPEAKER_NN: name}, "names": {name: {turns, mean_cosine}}}.

    `dump_base` names the opt-in WHOSAID_DUMP_EMBEDDINGS file (dump_estimate_inputs);
    it has no effect on the result.

    `turn_out`, when a dict, is filled with {SPEAKER_NN: [unit per-turn embedding]}
    so name_clusters' purity gate can see the turns behind each centroid.
    `span_out`, when a dict, is filled with {SPEAKER_NN: [(start, end), ...]} parallel
    to `turn_out` row for row, so the gate's per-turn inputs can be recorded."""
    embedded = [s for s in all_segments if s.get("emb")]
    if not embedded:
        return [], {}, [], None, None
    X = np.array([s["emb"] for s in embedded], dtype=np.float32)
    X = X / (np.linalg.norm(X, axis=1, keepdims=True) + 1e-9)
    durations = np.array([s["end"] - s["start"] for s in embedded])
    estimate = None
    anchor_info = None
    guests: list = []   # internal cluster ids of substantive-count guest labels

    if anchors:
        if anchor_threshold is None:
            anchor_threshold = default_anchor_threshold()
        # Clamp into the only range where a cosine gate means anything. A value
        # outside [-1, 1] would either pin every turn or none, silently.
        anchor_threshold = float(min(1.0, max(-1.0, float(anchor_threshold))))
        A = np.array([a[1] for a in anchors], dtype=np.float32)
        A = A / (np.linalg.norm(A, axis=1, keepdims=True) + 1e-9)
        sims = X @ A.T                       # (turns, anchors)
        best_a = np.argmax(sims, axis=1)
        best_s = sims[np.arange(len(X)), best_a]
        pinned = best_s >= anchor_threshold

        n_anchor = len(anchors)
        cid = np.full(len(X), -1, dtype=int)
        cid[pinned] = best_a[pinned]         # anchor clusters occupy ids 0..n_anchor-1
        residual = np.flatnonzero(~pinned)
        log(f"anchored clustering: {len(embedded)} embedded turns, "
            f"{int(pinned.sum())} pinned to {len(set(best_a[pinned].tolist()))} of "
            f"{n_anchor} expected speaker(s) at cosine >= {anchor_threshold:.2f}, "
            f"{len(residual)} residual")

        if len(residual):
            Xr = X[residual]
            active = len(set(best_a[pinned].tolist()))
            if num_speakers and num_speakers > 0:
                # An exact total still means the total. Whatever the anchors did
                # not claim is the residual budget (at least one cluster, since
                # there are residual turns to put somewhere).
                k_res = max(1, num_speakers - active)
            else:
                est = estimate_speakers(Xr, min_speakers=min_speakers,
                                        max_speakers=max_speakers, durations=durations[residual])
                dump_estimate_inputs(dump_base, Xr, durations[residual], est, suffix="-residual")
                k_res = est["k"]
                estimate = {p: est[p] for p in est if p != "labels"}
                estimate["anchored"] = True
                estimate["anchors_active"] = int(active)
                estimate["residual_turns"] = int(len(residual))
            k_res = max(1, min(k_res, len(residual)))
            log(f"  residual clustering: {len(residual)} turn(s) -> {k_res} new speaker(s)")
            rguests: list = []
            rlabels = (cluster_estimated(Xr, est, durations[residual], guest_out=rguests)
                       if estimate is not None else spherical_kmeans(Xr, k_res))
            guests = [n_anchor + g for g in rguests]
            for i, lab in zip(residual, rlabels):
                cid[i] = n_anchor + int(lab)

        for s, c in zip(embedded, cid):
            s["_c"] = int(c)
        # Anchor clusters that took zero turns simply never appear in `cid`, so
        # they drop out of the talk-time ordering below with no extra work.
        anchor_stats = {}
        for j, (name, _e) in enumerate(anchors):
            rows = np.flatnonzero(cid == j)
            if not len(rows):
                log(f"  expected speaker '{name}' claimed no turns — dropped (did not attend)")
                continue
            anchor_stats[name] = {"turns": int(len(rows)),
                                  "mean_cosine": round(float(best_s[rows].mean()), 6)}
        anchor_info = {"threshold": anchor_threshold, "names": anchor_stats,
                       "cluster_of": {j: anchors[j][0] for j in range(n_anchor)
                                      if anchors[j][0] in anchor_stats}}
    else:
        if num_speakers and num_speakers > 0:
            k = num_speakers
        else:
            est = estimate_speakers(X, min_speakers=min_speakers, max_speakers=max_speakers,
                                    durations=durations)
            dump_estimate_inputs(dump_base, X, durations, est)
            k = est["k"]
            estimate = {p: est[p] for p in est if p != "labels"}
        k = max(1, min(k, len(embedded)))
        # The agglomerative pass gives the COUNT; spherical k-means still does the
        # ASSIGNMENT. On the synthetic fixtures both label every turn correctly
        # (purity 1.000 each, test/estimate_k_test.py), so k-means is kept: it is
        # the path --num-speakers already takes, so auto and hinted runs stay
        # identical given the same k, and its reassignment step recovers turns that
        # average linkage chained into a neighbour.
        log(f"global clustering: {len(embedded)} embedded turns -> {k} speaker(s)")
        labels = (cluster_estimated(X, est, durations, guest_out=guests) if estimate is not None
                  else spherical_kmeans(X, k))
        for s, lab in zip(embedded, labels):
            s["_c"] = int(lab)

    # Segments too short to embed inherit the label of the nearest embedded turn in time.
    mids = np.array([0.5 * (s["start"] + s["end"]) for s in embedded])
    emb_labels = np.array([s["_c"] for s in embedded])
    for s in all_segments:
        if "_c" not in s:
            s["_c"] = int(emb_labels[int(np.argmin(np.abs(mids - 0.5 * (s["start"] + s["end"]))))])

    talk = {}
    for s in all_segments:
        talk[s["_c"]] = talk.get(s["_c"], 0.0) + (s["end"] - s["start"])
    order = sorted(talk, key=lambda c: talk[c], reverse=True)  # biggest talker -> SPEAKER_00
    relabel = {c: f"SPEAKER_{i:02d}" for i, c in enumerate(order)}

    cluster_emb = {}
    for c in order:
        idx = [i for i, s in enumerate(embedded) if s["_c"] == c]
        rows = X[idx]
        v = rows.sum(axis=0)
        cluster_emb[relabel[c]] = v / (np.linalg.norm(v) + 1e-9)
        if turn_out is not None:
            turn_out[relabel[c]] = [r for r in rows]
        if span_out is not None:
            span_out[relabel[c]] = [(float(embedded[i]["start"]), float(embedded[i]["end"]))
                                    for i in idx]

    segs = [{"start": s["start"], "end": s["end"], "speaker": relabel[s["_c"]]} for s in all_segments]
    segs.sort(key=lambda s: s["start"])
    if estimate is not None and guests:
        # Persisted in the sidecar's count_estimate so relabel keeps them uncounted.
        estimate["guest_labels"] = sorted(relabel[c] for c in set(guests) if c in relabel)

    if anchor_info is not None:
        # Map the internal anchor cluster ids onto the SPEAKER_NN labels the rest
        # of the pipeline speaks, so main() can pre-seed `names` before naming runs.
        anchor_info["anchored"] = {relabel[c]: name
                                   for c, name in anchor_info.pop("cluster_of").items()
                                   if c in relabel}
        for sp, name in anchor_info["anchored"].items():
            log(f"  anchor: {sp} -> {name} "
                f"({anchor_info['names'][name]['turns']} turns, "
                f"mean cosine {anchor_info['names'][name]['mean_cosine']:.3f})")

    return segs, cluster_emb, sorted(cluster_emb), estimate, anchor_info


def diarize_parallel(audio: str, total_dur: float, num_speakers: int, jobs: int,
                     chunk_seconds: float, min_speakers: int = 0,
                     max_speakers: int = 0, anchors: list | None = None,
                     anchor_threshold: float | None = None,
                     dump_base: str | None = None,
                     turn_out: dict | None = None,
                     span_out: dict | None = None) -> tuple:
    """Split the audio into windows, segment+embed them concurrently, then cluster
    globally. Returns (segments, {SPEAKER_NN: embedding}, speakers, estimate, anchor_info).

    `n_chunks == 1` is a supported degenerate case: a single window covering the
    whole file. That is how --expected-speakers reaches short recordings, whose
    default path (sherpa FastClustering) has no place to apply an anchor."""
    n_chunks = max(1, math.ceil(total_dur / chunk_seconds))
    bounds = [(i * chunk_seconds, min(chunk_seconds, total_dur - i * chunk_seconds))
              for i in range(n_chunks)]
    log(f"parallel diarization: {n_chunks} chunk(s) of ~{chunk_seconds:.0f}s across {jobs} job(s)")
    payloads = [(audio, start, dur) for start, dur in bounds if dur > 0.5]
    per_chunk = [None] * len(payloads)
    with concurrent.futures.ProcessPoolExecutor(max_workers=jobs) as pool:
        futs = {pool.submit(diarize_window, p): idx for idx, p in enumerate(payloads)}
        for fut in concurrent.futures.as_completed(futs):
            idx = futs[fut]
            segs = fut.result()
            per_chunk[idx] = segs
            log(f"  chunk {idx + 1}/{len(payloads)} done: {len(segs)} turns "
                f"({sum(1 for s in segs if s.get('emb'))} embedded)")
    all_segments = [s for chunk in per_chunk if chunk for s in chunk]
    return cluster_segments(all_segments, num_speakers, min_speakers, max_speakers,
                            anchors=anchors, anchor_threshold=anchor_threshold,
                            dump_base=dump_base, turn_out=turn_out,
                            span_out=span_out)


# ---- boundary backchannels (#216) ----------------------------------------------
# Whisper segments often run across a speaker change, so a short reply from the
# NEXT speaker ("Exactly, right.") ends up glued onto the previous speaker's line
# and segment-level assignment hands it to the wrong person. build_turns checks
# the 1-3 words at either end of each segment: when they are all backchannel words,
# set off by sentence punctuation, and another voice speaks within
# BACKCHANNEL_GAP_SECONDS on that side, the reply becomes its own turn. It is then
# reassigned when the diarization covers its words with the other voice, or when
# its voiceprint is clearly closer to the other speaker (voice_vote); otherwise it
# keeps its speaker and is flagged attribution_uncertain, so no consumer cites it
# as that person's agreement. The long turn it came from is never flagged.
BACKCHANNEL_WORDS = frozenset({
    "yeah", "yes", "yep", "yup", "yea", "right", "exactly", "agreed", "sure", "okay", "ok",
    "correct", "true", "totally", "absolutely", "definitely", "indeed", "precisely",
    "mhm", "mm-hm", "mm-hmm", "uh-huh", "great", "perfect", "cool", "nice",
})
BACKCHANNEL_MAX_WORDS = 3
BACKCHANNEL_GAP_SECONDS = 2.0      # the other voice must speak this close to the reply
BACKCHANNEL_MIN_EMBED_SECONDS = 0.5  # shorter spans are not embedded (same floor as diarize_window)
BACKCHANNEL_MARGIN = 0.10          # cosine lead one voice needs over the other to decide


def _bc_norm(token: str) -> str:
    return re.sub(r"^\W+|\W+$", "", token.lower())


def _ends_sentence(token: str) -> bool:
    return bool(re.search(r"[.?!]['\")\]]*$", token))


def make_voice_vote(audio: str, cluster_emb: dict, embed=None, margin: float = BACKCHANNEL_MARGIN):
    """vote(start, end, current, other) -> the closer cluster id, or None when the
    span is too short to embed, a voiceprint is missing, or the margin is too small.
    The scores of the last call are kept on vote.last for the sidecar record."""
    state: dict = {}

    def vote(start: float, end: float, current: str, other: str):
        vote.last = None
        if end - start < BACKCHANNEL_MIN_EMBED_SECONDS:
            vote.last = {"skipped": "too short to embed"}
            return None
        a, b = cluster_emb.get(current), cluster_emb.get(other)
        if a is None or b is None:
            vote.last = {"skipped": "no voiceprint"}
            return None
        try:
            if "fn" not in state:
                state["fn"] = embed or make_ref_embedder()
            v = state["fn"](load_audio(audio, start=start, dur=end - start))
        except Exception as e:  # never fatal: an undecided reply is flagged instead
            log(f"WARN backchannel voice check failed at {hms(start)}: {e}")
            vote.last = {"skipped": "embedding failed"}
            return None
        sa, sb = _cos(v, np.asarray(a)), _cos(v, np.asarray(b))
        vote.last = {"current": round(sa, 4), "other": round(sb, 4)}
        if sb - sa >= margin:
            return other
        if sa - sb >= margin:
            return current
        return None
    vote.last = None
    return vote


def build_turns(segs: list, whisper_json: str | None, *, voice_vote=None, stored: list | None = None,
                decisions_out: dict | None = None) -> list:
    """Merge diarization segments with a whisper .json into (speaker, start, [texts]) turns.

    Boundary backchannels are split out as described above. `stored` replays the
    decisions of an earlier run (a relabel has no audio to embed); every decision
    made is written to decisions_out["backchannel"] for the sidecar."""
    turns = []
    decisions: list = []
    if decisions_out is not None:
        decisions_out["backchannel"] = decisions
    if not whisper_json:
        return turns
    wj = json.loads(Path(whisper_json).read_text())
    replay = {(round(float(x.get("start", 0)), 3), x.get("text")): x
              for x in (stored or []) if isinstance(x, dict)}

    def overlaps(a: float, b: float) -> dict:
        out = {}
        for s in segs:
            ov = min(b, s["end"]) - max(a, s["start"])
            if ov > 0:
                out[s["speaker"]] = out.get(s["speaker"], 0.0) + ov
        return out

    def speaker_for(a: float, b: float) -> str:
        ov = overlaps(a, b)
        if ov:
            return max(ov, key=ov.get)
        mid = (a + b) / 2  # no overlap (silence-gap segment): nearest turn wins
        nearest = min(segs, key=lambda s: min(abs(mid - s["start"]), abs(mid - s["end"])))
        return nearest["speaker"]

    def other_voice(sp: str, a: float, b: float, side: str) -> str | None:
        """The nearest other speaker's segment on that side of the reply, if close enough."""
        best = None
        for s in segs:
            if s["speaker"] == sp:
                continue
            if side == "trailing":
                gap = s["start"] - b
                ok = s["end"] > a and gap <= BACKCHANNEL_GAP_SECONDS
            else:
                gap = a - s["end"]
                ok = s["start"] < b and gap <= BACKCHANNEL_GAP_SECONDS
            if ok and (best is None or abs(gap) < best[0]):
                best = (abs(gap), s["speaker"])
        return best[1] if best else None

    def backchannel(w: dict, sp: str, txt: str):
        """[(speaker, start, text, sealed)] pieces for one whisper segment, or None."""
        words = [x for x in (w.get("words") or []) if str(x.get("word", "")).strip()]
        tokens = txt.split()
        if len(words) < 2 or len(tokens) < 2:
            return None
        norm_w = [_bc_norm(x["word"]) for x in words]
        for side in ("trailing", "leading"):
            seq = norm_w[::-1] if side == "trailing" else norm_w
            k = 0
            while k < len(seq) and seq[k] in BACKCHANNEL_WORDS:
                k += 1
            if not 1 <= k <= BACKCHANNEL_MAX_WORDS or k >= len(words) or k >= len(tokens):
                continue
            if side == "trailing":
                bc_tok, rest_tok, bc_words = tokens[-k:], tokens[:-k], words[-k:]
                if not _ends_sentence(rest_tok[-1]):
                    continue
            else:
                bc_tok, rest_tok, bc_words = tokens[:k], tokens[k:], words[:k]
                if not _ends_sentence(bc_tok[-1]):
                    continue
            if [_bc_norm(t) for t in bc_tok] != [_bc_norm(x["word"]) for x in bc_words]:
                continue  # the text no longer lines up with the word timings
            a, b = float(bc_words[0]["start"]), float(bc_words[-1]["end"])
            other = other_voice(sp, a, b, side)
            if other is None:
                continue
            bc_text = " ".join(bc_tok)
            rec = {"side": side, "start": round(a, 3), "end": round(b, 3), "text": bc_text,
                   "from": sp, "to": other}
            ov = overlaps(a, b)
            prior = replay.get((rec["start"], bc_text))
            if ov and max(ov, key=ov.get) == other:
                rec.update(action="reassigned", reason="diarization")
            elif prior and prior.get("from") == sp and prior.get("to") == other \
                    and prior.get("action") in ("reassigned", "kept", "flagged"):
                rec.update(action=prior["action"], reason=prior.get("reason", "stored"))
                if "scores" in prior:
                    rec["scores"] = prior["scores"]
            elif voice_vote is not None:
                winner = voice_vote(a, b, sp, other)
                scores = getattr(voice_vote, "last", None)
                if scores:
                    rec["scores"] = scores
                if winner == other:
                    rec.update(action="reassigned", reason="voice")
                elif winner == sp:
                    rec.update(action="kept", reason="voice")
                else:
                    rec.update(action="flagged", reason="voice unclear")
            else:
                rec.update(action="flagged", reason="no voice evidence")
            decisions.append(rec)
            if rec["action"] == "kept":
                return None
            rest_text = " ".join(rest_tok)
            rest_start = float(w["start"]) if side == "trailing" else float(words[k]["start"])
            bc_piece = (other, a, bc_text, False) if rec["action"] == "reassigned" else (sp, a, bc_text, True)
            rest_piece = (sp, rest_start, rest_text, False)
            return [rest_piece, bc_piece] if side == "trailing" else [bc_piece, rest_piece]
        return None

    sealed = False  # the last turn is a flagged reply: nothing merges into it
    for w in wj.get("segments", []):
        txt = (w.get("text") or "").strip()
        if not txt:
            continue
        sp = speaker_for(w["start"], w["end"])
        pieces = backchannel(w, sp, txt) or [(sp, w["start"], txt, False)]
        for psp, pstart, ptxt, pseal in pieces:
            if turns and turns[-1][0] == psp and not sealed and not pseal:
                turns[-1][2].append(ptxt)
            else:
                turns.append((psp, pstart, [ptxt]))
            sealed = pseal
    return turns


def uncertain_turns(turns: list, decisions: list, names: dict) -> list:
    """Sidecar records of the turns a flagged backchannel became, keyed the way the
    speaker transcript prints them ([t_str] + text), for search and evidence filters."""
    out = []
    for rec in decisions or []:
        if rec.get("action") != "flagged":
            continue
        for sp, start, texts in turns:
            if round(float(start), 3) == rec["start"] and " ".join(texts) == rec["text"]:
                out.append({"t_str": hms(start), "speaker": names.get(sp, sp), "text": rec["text"],
                            "candidate": names.get(rec["to"], rec["to"])})
                break
    return out


def render_outputs(outdir: Path, base: str, segs: list, speakers: list, names: dict,
                   turns: list, snippets_n: int, detect_mode: str,
                   emb_name: str = EMB_NAME, count_warning: str | None = None,
                   roles: dict | None = None, local_names: set | None = None,
                   uncounted: list | None = None, suggestions: dict | None = None,
                   attendees: list | None = None) -> None:
    """Write RTTM, the speaker-labeled transcript, and the human-facing speaker cards.

    `attendees` (calendar) and `suggestions` (suggest_names) only add header lines and a
    card note (#260); a suggested name never labels a turn or the RTTM."""
    suggestions = suggestions or {}

    def hint(sp: str) -> str:
        sg = suggestions.get(sp)
        if not sg:
            return ""
        who = f"{sg['name']}?" if sg.get("name") else "one of " + ", ".join(sg["candidates"])
        return f"{who} ({sg['why']})"
    talk = {sp: 0.0 for sp in speakers}
    nturns = {sp: 0 for sp in speakers}
    for s in segs:
        talk[s["speaker"]] += s["end"] - s["start"]
        nturns[s["speaker"]] += 1
    # Uncounted clusters keep their SPEAKER_NN label on every turn and in the RTTM
    # but are not attendees: left out of the header count/list and the cards.
    hidden = set(uncounted or [])
    counted = [sp for sp in speakers if sp not in hidden]

    rttm_path = outdir / f"{base}.rttm"
    with open(rttm_path, "w") as f:
        for s in segs:
            f.write(f"SPEAKER {base} 1 {s['start']:.3f} {s['end'] - s['start']:.3f} "
                    f"<NA> <NA> {names[s['speaker']]} <NA> <NA>\n")
    log(f"wrote {rttm_path}")

    if turns:
        out_path = outdir / f"{base}.speakers.txt"
        with open(out_path, "w") as f:
            f.write(f"# Speaker-labeled transcript: {base}\n")
            f.write(f"# Diarization: sherpa-onnx (pyannote segmentation-3.0 + "
                    f"{emb_friendly(emb_name)}), local.\n")
            f.write(f"# Speakers ({len(counted)}): "
                    f"{', '.join(sorted({names[sp] for sp in counted}))}\n")
            if hidden:  # their turns below keep the SPEAKER_NN (= unknown speaker) label
                f.write(f"# Uncounted (under {UNCOUNTED_MAX_TALK_SECONDS:g} s of talk, "
                        f"not in the headcount): {', '.join(sorted(hidden))}\n")
            if roles:  # per-speaker role tags (registry "role"); one line each
                for nm in sorted(roles):
                    f.write(f"# Role: {nm} = {roles[nm]}\n")
            if attendees:
                f.write(f"# Attendees (calendar): {', '.join(person_label(a) for a in attendees)}\n")
            shown = [sp for sp in counted if hint(sp)]
            if shown:  # #260: a likely name for the reader, never a label on the turns below
                f.write("# Suggested names (unconfirmed; turns keep SPEAKER_NN): "
                        + "; ".join(f"{sp} -> {hint(sp)}" for sp in shown) + "\n")
            f.write("\n")
            for sp, start, texts in turns:
                f.write(f"[{hms(start)}] {names[sp]}: {' '.join(texts)}\n\n")
        log(f"wrote {out_path} ({len(turns)} speaker turns)")

    if snippets_n <= 0:
        return
    # Group cards by FINAL speaker name so a person split across several clusters
    # (e.g. absorbed SPEAKER_04 + SPEAKER_07 -> Matt) shows as ONE card with the
    # combined turns/talk time. Unidentified clusters stay one card each.
    def final_name(sp: str) -> str:
        return names[sp] if names.get(sp, sp) != sp else sp

    groups = []        # final names in talk-time order (speakers is biggest-talker first)
    members = {}       # final name -> [cluster ids]
    for sp in counted:
        fn = final_name(sp)
        if fn not in members:
            members[fn] = []
            groups.append(fn)
        members[fn].append(sp)
    snippets = {fn: [] for fn in groups}
    for sp, start, texts in turns:
        joined = " ".join(texts).strip()
        if len(joined.split()) >= 4 and sp not in hidden:  # skip "yeah", "mm-hm" backchannel
            snippets[final_name(sp)].append((start, joined))
    cards_path = outdir / f"{base}.speaker-cards.txt"
    lines = [f"# Speaker cards: {base}",
             f"# {len(groups)} speaker(s) ({detect_mode}). "
             f"Read the snippets, then persist names with:"]
    # #6: an unreliable count must be visible to whoever reads THIS file, not
    # only to whoever was watching the log when the run happened.
    if count_warning:
        lines.append(f"# WARNING: {count_warning}")
    lines += [f"#   whosaid relabel {base} SPEAKER_XX=Name [SPEAKER_YY=Name ...]", ""]
    for fn in groups:
        clusters = members[fn]
        g_turns = sum(nturns[sp] for sp in clusters)
        g_talk = sum(talk[sp] for sp in clusters)
        role_tag = f"  [{roles[fn]}]" if roles and fn in roles else ""
        if fn in clusters:            # unnamed: final name IS the cluster id
            label = (f"{fn}  (UNIDENTIFIED; suggested: {hint(fn)})" if hint(fn)
                     else f"{fn}  (UNIDENTIFIED)")
        elif fn in (local_names or set()):
            label = f"{fn}{role_tag}  (transcript-only label; registry untouched)"
        elif len(clusters) > 1:
            label = f"{fn}{role_tag}  ({', '.join(clusters)})"
        else:
            label = f"{fn}{role_tag}"
        lines.append("=" * 60)
        lines.append(f"{label}   —   {g_turns} turns, {hms(g_talk)} talk time")
        lines.append("=" * 60)
        picks = sorted(snippets[fn], key=lambda x: len(x[1]), reverse=True)[:snippets_n]
        picks.sort(key=lambda x: x[0])
        if not picks:
            lines.append("  (no substantive snippets — mostly short backchannel)")
        for start, quote in picks:
            q = quote if len(quote) <= 280 else quote[:277] + "..."
            lines.append(f"  [{hms(start)}] \"{q}\"")
        lines.append("")
    cards_path.write_text("\n".join(lines) + "\n")
    log(f"wrote {cards_path}")
    for ln in lines:  # echo to stderr so the human sees it right after the run
        print(ln, file=sys.stderr)


DEFAULT_REF_THRESHOLD = 0.50


def default_ref_threshold() -> float:
    """argparse default for --ref-threshold: env WHOSAID_MATCH_THRESHOLD wins.

    Read through a function (not at import time) so tests can flip the env var
    and observe the new default without reloading the module.
    """
    raw = os.environ.get("WHOSAID_MATCH_THRESHOLD", "")
    try:
        return float(raw) if raw.strip() else DEFAULT_REF_THRESHOLD
    except ValueError:
        return DEFAULT_REF_THRESHOLD


DEFAULT_PLACED_ABSORB_THRESHOLD = 0.70
# Placed absorb (#77): share of talk time that must be closest to the candidate voice.
PLACED_ABSORB_MIN_SHARE = 0.60
# Placed absorb (#77): a turn only counts toward that share if it scores at least this vs the candidate.
PLACED_ABSORB_TURN_FLOOR = 0.40
# Placed absorb: the cluster must sit at least this much closer to the candidate's own
# cluster in this recording than to the candidate's voiceprint (sibling margin).
PLACED_ABSORB_SIBLING_MARGIN = 0.035


# ---- meeting attendees from the calendar (#260) ---------------------------------------------
# The calendar says who was invited. That narrows which enrolled voices may name a cluster
# (name_clusters `attendees`) and lets an anonymous cluster carry a SUGGESTION: an attendee
# with no placed voice. A suggestion is shown in the cards, the speakers.txt header and the
# sidecar; it never labels a turn, so a reader sees "probably Bob" instead of guessing.

RECORDING_STAMP_RE = re.compile(r"(\d{8}T\d{6}Z)")
# An enrolled attendee scoring at least this against an anonymous cluster is preferred over
# an unenrolled one when several attendees are unplaced. Below the naming bar on purpose:
# it only orders suggestions.
SUGGEST_MIN_SIM = 0.40
# How early a recording may start before the event (same lead as teams_calendar).
ATTENDEE_LEAD_MIN = 10


def person_key(name: str) -> str:
    """Compare form of a person's name: 'Bob Builder', 'bob_builder' -> 'bob builder'."""
    return " ".join(str(name).replace("_", " ").split()).casefold()


def person_label(name: str) -> str:
    """Label form used for speakers (registry style): 'Bob Builder' -> 'Bob_Builder'."""
    return "_".join(str(name).replace("_", " ").split())


def recording_time_ms(audio: str, creation_time: str | None = None) -> int | None:
    """When the recording started, epoch ms: the UTC stamp whosaid record puts in the file
    name (20260105T100058Z-teams.m4a), else the container creation_time, else None."""
    from datetime import datetime, timezone
    m = RECORDING_STAMP_RE.search(Path(audio).name)
    if m:
        dt = datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    if creation_time:
        try:
            dt = datetime.fromisoformat(creation_time.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    return None


def attendees_at(events: list, t_ms: int) -> list | None:
    """Attendee names (organizer included, each once, invite order) of the event the
    recording started in: start - ATTENDEE_LEAD_MIN <= t < end, cancelled skipped, the
    nearest start winning a tie. None when no event covers t."""
    lead = ATTENDEE_LEAD_MIN * 60000
    hits = [ev for ev in events if not ev.get("cancelled")
            and ev["start_ms"] - lead <= t_ms < max(ev["end_ms"], ev["start_ms"] + 60000)]
    if not hits:
        return None
    ev = min(hits, key=lambda e: abs(e["start_ms"] - t_ms))
    out, seen = [], set()
    for nm in [a.get("name") for a in ev.get("attendees") or []] + [ev.get("organizer")]:
        if nm and person_key(nm) not in seen:
            seen.add(person_key(nm))
            out.append(nm)
    return out or None


def calendar_attendees(audio: str, creation_time: str | None = None) -> list | None:
    """Attendees of the calendar event this recording falls in, from the local Teams/Outlook
    calendar cache (teams_calendar). None when the time is unknown, there's no cache, no
    event matches, or WHOSAID_CALENDAR_ATTENDEES=off. Never raises: naming works without it."""
    if os.environ.get("WHOSAID_CALENDAR_ATTENDEES", "").strip().lower() in ("0", "off", "no", "false"):
        return None
    t_ms = recording_time_ms(audio, creation_time)
    if t_ms is None:
        return None
    try:
        try:
            import teams_calendar
        except ImportError:  # installed as the whosaid package
            from . import teams_calendar
        events = teams_calendar.load().get("events") or []
    except Exception as e:  # no cache, unreadable store: name without the calendar
        log(f"calendar attendees: not available ({type(e).__name__})")
        return None
    return attendees_at(events, t_ms)


def meeting_attendees(args, audio: str, creation_time: str | None = None,
                      stored: list | None = None) -> list | None:
    """--attendees wins, then attendees already stored in the sidecar, then the calendar."""
    given = [n.strip() for spec in (getattr(args, "attendees", None) or []) for n in spec.split(",")
             if n.strip()]
    if given:
        return given
    if stored:
        return list(stored)
    if getattr(args, "no_calendar", False) or not audio:
        return None
    got = calendar_attendees(audio, creation_time)
    if got:
        log(f"calendar attendees: {', '.join(got)}")
    return got


def suggest_names(names: dict, cluster_emb: dict, registry_entries: list,
                  attendees: list | None, counted: list | None = None) -> dict:
    """{SPEAKER_NN: {"name", "candidates", "why", "similarity"?}} for anonymous clusters.

    Candidates are the attendees whose voice is NOT placed in this meeting. One candidate:
    it is the suggestion. Several: an enrolled one scoring >= SUGGEST_MIN_SIM against the
    cluster (best first) is suggested; otherwise `name` is None and all are listed. No
    attendees, or every attendee placed: no suggestion (a voice that was not invited is
    never suggested). Suggestions never change `names`."""
    if not attendees:
        return {}
    placed = {person_key(nm) for sp, nm in names.items() if nm != sp}
    cands = [person_label(a) for a in attendees if person_key(a) not in placed]
    if not cands:
        return {}

    def unit(v):
        v = np.asarray(v, dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)
    prints = {}
    for e in registry_entries or []:
        k = person_key(e["name"])
        if any(person_key(c) == k for c in cands):
            prints.setdefault(k, []).append(unit(e["embedding"]))
    out = {}
    for sp in (counted if counted is not None else list(cluster_emb)):
        if names.get(sp, sp) != sp or sp not in cluster_emb:
            continue
        ce = unit(cluster_emb[sp])
        scored = sorted(((max(float(np.dot(ce, v)) for v in prints[person_key(c)]), c)
                         for c in cands if person_key(c) in prints), reverse=True)
        if len(cands) == 1:
            rec = {"name": cands[0], "candidates": cands,
                   "why": "the only calendar attendee without a placed voice"}
        elif scored and scored[0][0] >= SUGGEST_MIN_SIM:
            rec = {"name": scored[0][1], "candidates": cands,
                   "why": "closest enrolled calendar attendee, below the naming bar"}
        else:
            rec = {"name": None, "candidates": cands,
                   "why": "calendar attendees without a placed voice"}
        sims = {c: round(s, 4) for s, c in scored}
        if rec["name"] in sims:
            rec["similarity"] = sims[rec["name"]]
        out[sp] = rec
    return out


def name_clusters(cluster_emb: dict, ref_threshold: float, absorb_threshold: float,
                  registry_entries: list, ref_voices: list | None = None,
                  names: dict | None = None, report: list | None = None,
                  placed_absorb_threshold: float = DEFAULT_PLACED_ABSORB_THRESHOLD,
                  turn_emb: dict | None = None,
                  turn_spans: dict | None = None,
                  attendees: list | None = None) -> dict:
    """Assign real names to anonymous clusters in three passes and return the
    {SPEAKER_NN: name-or-self} map. Shared by the transcribe path and
    `relabel --auto` so both name clusters identically.

    Passes (each only touches STILL-UNNAMED clusters, so earlier/explicit names win):
      1. registry one-best — each known voiceprint claims at most one cluster at
         cosine >= ref_threshold (default 0.50), assigned best-pair-first across
         all voices so registry order never decides a contested cluster. A claim is
         refused when the cluster scores at least as high against a voice ALREADY
         PLACED in this meeting (margin gate, #77).
      2. --ref clips — each reference voice claims at most one cluster (>= ref_threshold),
         assigned best-pair-first across all refs so argument order never decides a
         contested cluster; a ref whose name the registry already assigned is skipped,
         so one person never lands on two cards. Same margin gate as pass 1.
      3. absorb — every cluster still unnamed whose centroid cosine to ANY known
         voice (registry entries AND --ref voices) is >= absorb_threshold takes
         that name. Multiple clusters may share a name; the cards merge them.
         Into a voice ALREADY PLACED in this meeting the bar drops to
         placed_absorb_threshold, but only when `turn_emb` is given and the purity
         gate passes (see below).

    Ref-threshold rationale (0.50 default, raised from 0.40 for GitHub issue #1):
    on real meeting audio TitaNet-small asserted wrong names in the 0.40-0.53 band,
    while a genuine same-speaker match scores far higher -- the end-to-end test's
    enrolled reference matches its cluster at 0.986, against 0.194 for the nearest
    stranger, so 0.50 sits in a wide empty gap rather than near a real match.

    Margin gate (#77): an enrolled voice that is NOT in the meeting used to grab a
    leftover cluster that really belonged to a speaker already placed. On 43 real
    recordings those false matches scored 0.52-0.66 against the absent voice, while
    the best OTHER registry voice scored up to 0.86 (often 0.70+); genuine matches
    scored 0.89-1.00 with the best other at 0.45-0.50. So (voice V, cluster C) at
    similarity s is rejected when C scores >= s against a placed voice, and the
    report records it (matched False, `blocked_by` = the placed name).

    Absorb-threshold rationale (0.85 default): same-speaker TitaNet-small centroids
    measured 0.90-0.95 across window splits, while distinct speakers stayed <= 0.73,
    so 0.85 folds phantom splits back together without swallowing real strangers.
    That bar is kept for any voice NOT placed in this meeting: lowering it there
    would recreate the sink-voice bug through this pass.

    Placed-absorb threshold (0.70 default, #77): checked by ear, 21 of the 23 unnamed
    clusters whose best candidate scored 0.70-0.85 were single-speaker splits of
    that candidate (down to 0.701); the other 2 blended two speakers, and the top
    scorer (0.836) was one of them, so score alone cannot tell a split from a blend.
    Hence the talk-share gate: at least PLACED_ABSORB_MIN_SHARE (0.60) of the cluster's
    talk time must sit in turns (`turn_emb`) whose best known voice is the candidate
    AND that score >= PLACED_ABSORB_TURN_FLOOR (0.40) against it. Turns are weighted
    by seconds (end - start from `turn_spans`; count weighting when spans are absent),
    so a few long, clear turns outvote many short noisy ones. The first gate (#77,
    fraction of turns scoring >= 0.70 individually and best-matching the candidate)
    refused all 12 true single-speaker splits in 20 synthetic meetings (purity
    0.00-0.30) because per-turn TitaNet scores on short turns have a median near 0.5.
    On those same 12 splits the talk share ranged 0.75-1.00, while a blend (half the
    turns best-matching another voice) lands near 0.5. The issue also suggested
    ignoring turns shorter than 3 s; that is deliberately NOT done, because one true
    split (48 turns, 76 s) had no turn >= 3 s at all. Seconds-weighting already
    discounts short turns without discarding a cluster made only of them. The
    decision records `talk_share` (the decision field) and still records the old
    `purity` for comparison.

    Sibling margin (v1.13.1): talk share cannot see an UNENROLLED speaker who
    sounds like a placed one. Every turn's best known voice is then the placed
    candidate, so the share reads near 1.0, and v1.13.0 named 5 such strangers
    (9-75 s each) after the lookalike in 3 x 5 synthetic refs-subset runs. A real
    split is a piece of the same person on the same channel, so its centroid sits
    clearly closer to the candidate's own cluster(s) in this recording than to the
    candidate's out-of-session voiceprint: sibling - similarity was +0.042 to
    +0.114 on 11 of 14 true splits, and -0.017 to +0.028 on all 5 strangers. So
    the absorb also needs sibling >= similarity + PLACED_ABSORB_SIBLING_MARGIN
    (0.035); the record carries `sibling_sim`. The 3 true splits it gives up are
    short cameo fragments (4-21 s) that stay anonymous rather than risk a wrong
    name.

    Runner-up fields (v1.13.2, #77 blends): the record also carries `runner_up` /
    `runner_up_share` (the other known voice winning the most talk time, weighted
    like talk_share) and `second_placed` / `second_placed_sim` (the next placed
    voice by centroid). Both are recorded only, not gated. On 22 synthetic
    meetings with crosstalk blends (`realistic.py --blends`), the share and
    sibling gates already refused 9 of 13 blend decisions (refs and refs-subset
    runs). The other 4 named 3 clusters wrongly; for them the
    centroid margin sim - second_placed_sim was +0.314 and +0.400 (or absent: the
    partner was unenrolled), while true splits named today went down to +0.110.
    The runner-up share was 0.17, 0.00 and 0.00, against up to 0.14 on true
    splits. Turns inside a blend are mixed too, so they rarely name the
    partner. A gate on either would cost real names for little or no gain;
    the fields are there to tune one on real data.

    `runner_up_any` / `runner_up_any_share` / `runner_up_any_sim` (v1.13.3, #77)
    repeat runner_up with the meeting's other anonymous clusters competing too,
    so an unenrolled blend partner can show; `_sim` is the winning cluster's
    centroid similarity to the candidate (None when a known voice wins). Also
    recorded only: on the same runs an anonymous winner was usually another
    fragment of the candidate (50 of 58 rows where the winner's best voice was
    the candidate), and true splits reached share 1.00.

    `runner_up_placed` / `_name` / `_share` / `_sim` (v1.13.4, #77) do the same
    with the clusters already named for OTHER voices competing by their
    in-meeting centroids (the candidate's own clusters excluded), so an enrolled
    blend partner whose voiceprint misses the blend turns can still show. `_name`
    is the voice owning the winning cluster (or the known voice itself), `_sim`
    the winning cluster's centroid similarity to the candidate (None when a known
    voice wins). Also recorded only: on the same runs the winner was a true blend
    partner in 9 of 13 blend rows, but named blends held shares of 0.00-0.17
    while true splits reached 0.31. `runner_up_placed_alone` / `_name` / `_share` /
    `_sim` repeat it with ONLY those placed-cluster centroids competing (no
    voiceprints), so an enrolled voice absent from the meeting cannot win and hide
    how the best placed cluster did; recorded only. With no `turn_emb` (the `relabel --auto` sidecar keeps
    only centroids) the low bar does not apply and absorb_threshold is used.

    Clusters whose best candidate stays BELOW the gate keep their anonymous
    SPEAKER_NN label (see the `>= ref_threshold` guards below) — a low-confidence
    voiceprint never takes a real name.

    `registry_entries` : list of {"name","embedding"} for the active model.
    `ref_voices`       : list of (name, embedding) already-embedded --ref clips.
    `report`           : optional list; every candidate decision (matched AND
                         near-miss) is appended as a dict with keys
                         cluster/name/similarity/threshold/matched/pass, so the
                         caller can persist machine-readable match confidence.
                         Passing it is optional, keeping positional callers working.
    `turn_emb`         : optional {SPEAKER_NN: [per-turn embedding, ...]} for the
                         purity gate; absent => placed absorb falls back to
                         absorb_threshold.
    `attendees`        : optional meeting attendee names from the calendar (#260). When
                         given, a registry voice that is NOT an attendee needs
                         max(ref_threshold, absorb_threshold) in pass 1 instead of
                         ref_threshold, so an uninvited voice can't take a stranger's
                         cluster on a middling score, while a near-certain match (someone
                         who joined without an invite) still names. Records carry
                         `attendee: True|False`. --ref clips are explicit and unaffected.
    `turn_spans`       : optional {SPEAKER_NN: [(start, end), ...]} parallel to
                         `turn_emb`; when given, absorb records that computed a purity
                         also carry `turns`, the per-turn inputs behind it (start, end,
                         score vs the candidate, best known voice and its score), so the
                         gate can be tuned offline. Never affects a decision.
    """
    ref_voices = ref_voices or []
    if report is None:
        report = []

    def record(cluster, name, similarity, threshold, matched, which, **extra):
        report.append({"cluster": cluster, "name": name,
                       "similarity": round(float(similarity), 6),
                       "threshold": float(threshold),
                       "matched": bool(matched), "pass": which, **extra})
    if names is None:
        names = {sp: sp for sp in cluster_emb}

    def unit(v):
        v = np.asarray(v, dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    known = [(e["name"], unit(e["embedding"])) for e in registry_entries]
    invited = {person_key(a) for a in attendees} if attendees else None

    def gate(voice):
        """Pass-1 bar for `voice`, plus record fields saying whether it was invited."""
        if invited is None:
            return ref_threshold, {}
        if person_key(voice) in invited:
            return ref_threshold, {"attendee": True}
        return max(ref_threshold, absorb_threshold), {"attendee": False}

    def blocker(cluster, voice, sim):
        """Margin gate: the placed voice (other than `voice`) this cluster scores at
        least `sim` against, or None. A placed voice is represented by every print we
        hold for it (registry, --ref) and the centroid of each cluster it owns."""
        ce = unit(cluster_emb[cluster])
        best, best_sim = None, None
        placed_names = {nm for sp, nm in names.items() if nm != sp and nm != voice}
        for nm in sorted(placed_names):
            vecs = [k for n, k in known if n == nm]
            vecs += [unit(k) for n, k in ref_voices if n == nm]
            vecs += [unit(cluster_emb[sp]) for sp, v in names.items()
                     if v == nm and sp != cluster and sp in cluster_emb]
            for v in vecs:
                sc = float(np.dot(ce, v))
                if sc >= sim and (best_sim is None or sc > best_sim):
                    best, best_sim = nm, sc
        return best

    # Pass 1: registry one-best, assigned globally best-first. Every (voiceprint,
    # free cluster) pair is ranked by cosine and claimed highest-first, so a voice
    # can't grab a cluster that is a far better match for another voice just
    # because it sits earlier in the registry (#60: a 0.55 match beat a 0.85 one).
    # A voice that ALREADY owns a cluster (an explicit relabel spec, or a name kept
    # from a prior run in relabel --auto) is skipped here: extending one person onto
    # extra clusters is the absorb pass's job, gated at the far stricter
    # absorb_threshold, so the looser ref gate can't annex a second, low-confidence
    # cluster to someone who is already placed.
    assigned = {names[sp] for sp in names if names.get(sp, sp) != sp}
    registry_named = set()
    free = [sp for sp in cluster_emb if names.get(sp, sp) == sp]
    pending = [(n, k) for n, k in known if n not in assigned]
    sims = {(n, sp): float(np.dot(k, unit(cluster_emb[sp]))) for n, k in pending for sp in free}
    blocked_pairs = set()
    for (entry_name, best), sim in sorted(sims.items(), key=lambda kv: -kv[1]):
        if sim < ref_threshold:
            break
        if entry_name in assigned or names.get(best, best) != best:
            continue
        bar, inv = gate(entry_name)
        if sim < bar:  # an uninvited voice below the strict bar (#260): left for the near-miss record
            continue
        by = blocker(best, entry_name, sim)
        if by is not None:
            blocked_pairs.add((entry_name, best))
            record(best, entry_name, sim, bar, False, "registry", blocked_by=by, **inv)
            log(f"  registry: {best} -/-> {entry_name} (sim {sim:.3f}) blocked: "
                f"scores at least as high against {by}, already placed")
            continue
        record(best, entry_name, sim, bar, True, "registry", **inv)
        names[best] = entry_name
        assigned.add(entry_name)
        registry_named.add(entry_name)
        log(f"  registry: {best} -> {entry_name} (sim {sim:.3f})")
    for entry_name, _ in pending:
        if entry_name in assigned:
            continue
        left = {sp: v for (n, sp), v in sims.items() if n == entry_name
                and names.get(sp, sp) == sp and (n, sp) not in blocked_pairs}
        if not left:
            continue
        best = max(left, key=left.get)
        bar, inv = gate(entry_name)
        record(best, entry_name, left[best], bar, False, "registry", **inv)
        log(f"  registry: {entry_name} best {best} sim {left[best]:.3f} "
            f"< {bar}{'' if inv.get('attendee', True) else ' (not an attendee)'}, left unnamed")

    # Pass 2: --ref clips (still-unnamed only; skip a name the registry already used),
    # assigned globally best-first like pass 1. Taking refs in argument order let a
    # weaker ref claim a cluster that was a far better match for a later one: two
    # similar voices merged into one cluster, Marin took it at 0.76 before Nova
    # (0.93) was considered, and Nova's whole talk time went out under Marin's name.
    ref_sims = {}
    for ref_name, remb in ref_voices:
        remb = unit(remb)
        allsims = {sp: float(np.dot(remb, unit(e))) for sp, e in cluster_emb.items()}
        log(f"ref {ref_name}: " + ", ".join(f"{sp}={v:.3f}" for sp, v in sorted(allsims.items())))
        if ref_name in registry_named:
            log(f"ref {ref_name}: already named by registry, skipping")
            continue
        for sp, v in allsims.items():
            ref_sims[(ref_name, sp)] = max(v, ref_sims.get((ref_name, sp), -1.0))
    placed = set()
    ref_blocked = set()
    for (ref_name, best), sim in sorted(ref_sims.items(), key=lambda kv: -kv[1]):
        if sim < ref_threshold:
            break
        if ref_name in placed or names.get(best, best) != best:
            continue
        by = blocker(best, ref_name, sim)
        if by is not None:
            ref_blocked.add((ref_name, best))
            record(best, ref_name, sim, ref_threshold, False, "ref", blocked_by=by)
            log(f"  ref: {best} -/-> {ref_name} (sim {sim:.3f}) blocked: "
                f"scores at least as high against {by}, already placed")
            continue
        record(best, ref_name, sim, ref_threshold, True, "ref")
        names[best] = ref_name
        placed.add(ref_name)
        log(f"  ref: {best} -> {ref_name} (sim {sim:.3f})")
    for ref_name in dict.fromkeys(n for n, _ in ref_voices):
        if ref_name in placed or ref_name in registry_named:
            continue
        left = {sp: v for (n, sp), v in ref_sims.items() if n == ref_name
                and names.get(sp, sp) == sp and (n, sp) not in ref_blocked}
        if not left:
            continue
        best = max(left, key=left.get)
        record(best, ref_name, left[best], ref_threshold, False, "ref")
        log(f"WARN ref {ref_name}: best similarity {left[best]:.3f} < {ref_threshold}, cluster left unnamed")

    # Pass 3: absorb phantom splits into the nearest known voice. "Placed" is
    # snapshotted here so the result never depends on cluster iteration order.
    placed_now = {nm for sp, nm in names.items() if nm != sp}
    anon_now = [sp for sp in cluster_emb if names.get(sp, sp) == sp]
    owner_clusters: dict = {}
    placed_clusters: dict = {}
    for sp, nm in names.items():
        if nm != sp and sp in cluster_emb:
            owner_clusters.setdefault(nm, []).append(sp)
            placed_clusters[sp] = nm
    voice_vecs: dict = {}
    for n, k in known:
        voice_vecs.setdefault(n, []).append(k)
    for n, k in ref_voices:
        voice_vecs.setdefault(n, []).append(unit(k))

    def purity_of(sp, cand):
        """Fraction of sp's turns that score >= placed_absorb_threshold against `cand`
        AND have `cand` as their best known voice; None when no turns are available."""
        rows = (turn_emb or {}).get(sp)
        if rows is None or len(rows) == 0:
            return None
        ok = 0
        for t in rows:
            t = unit(t)
            per = {n: max(float(np.dot(t, v)) for v in vs) for n, vs in voice_vecs.items()}
            if per[cand] >= placed_absorb_threshold and max(per, key=per.get) == cand:
                ok += 1
        return ok / len(rows)

    def talk_share(sp, cand):
        """Seconds-weighted fraction of sp's talk time in turns whose best known voice
        is `cand` and whose score vs `cand` is >= PLACED_ABSORB_TURN_FLOOR. Weights are
        end - start from turn_spans when they match the turns one-to-one, else every
        turn weighs 1. None when no turns are available (same as purity_of)."""
        rows = (turn_emb or {}).get(sp)
        if rows is None or len(rows) == 0:
            return None
        spans = (turn_spans or {}).get(sp)
        weights = [1.0] * len(rows)
        if spans is not None and len(spans) == len(rows):
            w = [float(b) - float(a) for a, b in spans]
            if sum(w) > 0:
                weights = w
        total = sum(weights)
        got = 0.0
        for t, w in zip(rows, weights):
            t = unit(t)
            per = {n: max(float(np.dot(t, v)) for v in vs) for n, vs in voice_vecs.items()}
            if per[cand] >= PLACED_ABSORB_TURN_FLOOR and max(per, key=per.get) == cand:
                got += w
        return got / total

    def runner_up(sp, cand, extra=None, only_extra=False):
        """(name, share) of the OTHER known voice holding the most of sp's talk time:
        seconds-weighted share of turns whose best known voice is that voice and score
        >= PLACED_ABSORB_TURN_FLOOR against it, weighted exactly like talk_share.
        `extra` ({label: [unit vectors]}) adds more contenders, e.g. the meeting's
        anonymous cluster centroids. `only_extra` drops the known voiceprints so only
        `extra` competes (an absent enrolled voice can then never win). (None, 0.0)
        when no other voice wins any turn, nothing competes, or no turns are available."""
        if only_extra:
            contenders = dict(extra or {})
        else:
            contenders = voice_vecs if not extra else {**voice_vecs, **extra}
        rows = (turn_emb or {}).get(sp)
        if rows is None or len(rows) == 0 or not contenders:
            return None, 0.0
        spans = (turn_spans or {}).get(sp)
        weights = [1.0] * len(rows)
        if spans is not None and len(spans) == len(rows):
            w = [float(b) - float(a) for a, b in spans]
            if sum(w) > 0:
                weights = w
        total = sum(weights)
        by: dict = {}
        for t, w in zip(rows, weights):
            t = unit(t)
            per = {n: max(float(np.dot(t, v)) for v in vs) for n, vs in contenders.items()}
            best = max(per, key=per.get)
            if best != cand and per[best] >= PLACED_ABSORB_TURN_FLOOR:
                by[best] = by.get(best, 0.0) + w
        if not by:
            return None, 0.0
        ru = max(sorted(by), key=by.get)
        return ru, by[ru] / total

    def turn_rows(sp, cand):
        """Per-turn inputs behind purity_of(sp, cand), in time order; start/end are
        None when no spans were handed in. Mirrors purity_of's scoring exactly."""
        rows = (turn_emb or {}).get(sp) or []
        spans = (turn_spans or {}).get(sp)
        if spans is not None and len(spans) != len(rows):
            spans = None  # misaligned spans would pin times on the wrong turns
        out = []
        for i, t in enumerate(rows):
            t = unit(t)
            per = {n: max(float(np.dot(t, v)) for v in vs) for n, vs in voice_vecs.items()}
            best = max(per, key=per.get)
            sp_i = spans[i] if spans is not None and i < len(spans) else (None, None)
            out.append({"start": None if sp_i[0] is None else round(float(sp_i[0]), 3),
                        "end": None if sp_i[1] is None else round(float(sp_i[1]), 3),
                        "score": round(per[cand], 4),
                        "best": best, "best_score": round(per[best], 4)})
        if spans is not None:
            out.sort(key=lambda r: (r["start"] is None, r["start"] or 0.0))
        return out

    for sp, e in cluster_emb.items():
        if names.get(sp, sp) != sp:
            continue
        ce = unit(e)
        cands = {n: float(np.dot(ce, k)) for n, k in known}
        for n, k in ref_voices:
            cands[n] = max(cands.get(n, -1.0), float(np.dot(ce, unit(k))))
        if not cands:
            continue
        bn = max(cands, key=cands.get)
        if cands[bn] >= absorb_threshold:
            record(sp, bn, cands[bn], absorb_threshold, True, "absorb")
            names[sp] = bn
            log(f"  absorb: {sp} -> {bn} (sim {cands[bn]:.3f})")
            continue
        # Below the strict bar: only a voice already placed in this meeting may take
        # the cluster at the lower bar, and only if most of its turns agree.
        pc = {n: v for n, v in cands.items() if n in placed_now}
        pb = max(pc, key=pc.get) if pc else None
        if pb is not None and pc[pb] >= placed_absorb_threshold:
            purity = purity_of(sp, pb)
            share = talk_share(sp, pb)
            if purity is not None and share is not None:
                # Closest centroid of a cluster the candidate already owns here; None
                # (refuse) when no owner centroid is available to compare against.
                sib = max((float(np.dot(ce, unit(cluster_emb[o])))
                           for o in owner_clusters.get(pb, ()) if o != sp), default=None)
                sib_ok = sib is not None and sib >= pc[pb] + PLACED_ABSORB_SIBLING_MARGIN
                # Runner-up evidence, recorded only (#77 blends; see the docstring):
                # neither field separated synthetic blends from real splits.
                second = max((n for n in pc if n != pb), key=pc.get, default=None)
                ru, ru_share = runner_up(sp, pb)
                # Same, but the meeting's other anonymous clusters also compete, so an
                # unenrolled partner in a blend can show up (#77, recorded only).
                rua, rua_share = runner_up(sp, pb, {o: [unit(cluster_emb[o])]
                                                    for o in anon_now if o != sp})
                # An anonymous winner is usually another fragment of the candidate
                # itself; its centroid similarity to the candidate tells them apart.
                rua_sim = None
                if rua in cluster_emb:
                    rua_sim = max(float(np.dot(unit(cluster_emb[rua]), v)) for v in voice_vecs[pb])
                # Same again with the clusters already named for OTHER voices competing
                # by their in-meeting centroids, so an enrolled partner whose voiceprint
                # misses the blend turns can still show (#77, recorded only).
                rup, rup_share = runner_up(sp, pb, {o: [unit(cluster_emb[o])]
                                                    for o, nm in placed_clusters.items()
                                                    if nm != pb and o != sp})
                rup_sim = None
                if rup in placed_clusters:
                    rup_sim = max(float(np.dot(unit(cluster_emb[rup]), v)) for v in voice_vecs[pb])
                # The best placed cluster on its own: only the other voices' placed
                # cluster centroids compete, no voiceprints, so an enrolled voice absent
                # from this meeting cannot mask the blend partner (#77, recorded only).
                rupa, rupa_share = runner_up(sp, pb, {o: [unit(cluster_emb[o])]
                                                      for o, nm in placed_clusters.items()
                                                      if nm != pb and o != sp}, only_extra=True)
                rupa_sim = None
                if rupa is not None:
                    rupa_sim = max(float(np.dot(unit(cluster_emb[rupa]), v)) for v in voice_vecs[pb])
                matched = share >= PLACED_ABSORB_MIN_SHARE and sib_ok
                record(sp, pb, pc[pb], placed_absorb_threshold, matched, "absorb",
                       purity=round(purity, 4), talk_share=round(share, 4),
                       sibling_sim=None if sib is None else round(sib, 4),
                       runner_up=ru, runner_up_share=round(ru_share, 4),
                       runner_up_any=rua, runner_up_any_share=round(rua_share, 4),
                       runner_up_any_sim=None if rua_sim is None else round(rua_sim, 4),
                       runner_up_placed=rup,
                       runner_up_placed_name=placed_clusters.get(rup, rup),
                       runner_up_placed_share=round(rup_share, 4),
                       runner_up_placed_sim=None if rup_sim is None else round(rup_sim, 4),
                       runner_up_placed_alone=rupa,
                       runner_up_placed_alone_name=placed_clusters.get(rupa),
                       runner_up_placed_alone_share=round(rupa_share, 4),
                       runner_up_placed_alone_sim=None if rupa_sim is None else round(rupa_sim, 4),
                       second_placed=second,
                       second_placed_sim=None if second is None else round(pc[second], 4),
                       turns=turn_rows(sp, pb))
                if matched:
                    names[sp] = pb
                    log(f"  absorb: {sp} -> {pb} (sim {pc[pb]:.3f}, placed voice, "
                        f"talk share {share:.2f}, sibling {sib:.3f})")
                elif share < PLACED_ABSORB_MIN_SHARE:
                    log(f"  absorb: {sp} -/-> {pb} (sim {pc[pb]:.3f}) refused: talk share "
                        f"{share:.2f} < {PLACED_ABSORB_MIN_SHARE:.2f}, looks like a blend")
                else:
                    log(f"  absorb: {sp} -/-> {pb} (sim {pc[pb]:.3f}) refused: sibling "
                        + ("n/a" if sib is None else f"{sib:.3f}")
                        + f" < sim + {PLACED_ABSORB_SIBLING_MARGIN}, may be an unenrolled "
                        f"lookalike")
                continue
        record(sp, bn, cands[bn], absorb_threshold, False, "absorb")
    return names


def fold_unknown_clusters(segs, cluster_emb, names, *, protected=(), minimum=1, evidence=None):
    """Conservatively fold anonymous splits; never infer identity from size alone.

    Original centroids provide complete-link evidence for substantive merges;
    tiny fragments may attach to a substantive voice at cosine >=0.50 with a
    0.15 margin over other voices. No step updates the matching references.
    Local/named clusters cannot be sources or destinations. A short guest with a
    distinct voice therefore survives even if it is a single turn. Centroids are
    duration-weighted approximations because old sidecars lack per-turn prints.
    """
    speakers = sorted({s["speaker"] for s in segs})
    talk = {sp: sum(max(0., s["end"] - s["start"]) for s in segs if s["speaker"] == sp)
            for sp in speakers}
    anonymous = [sp for sp in speakers if names.get(sp, sp) == sp
                 and sp not in protected and sp in cluster_emb]
    nturns = {sp: sum(s["speaker"] == sp for s in segs) for sp in speakers}
    if evidence is None:
        evidence = {}
    for sp in anonymous:
        evidence.setdefault(sp, [{"embedding": np.asarray(cluster_emb[sp]).tolist(),
                                  "talk": talk[sp], "turns": nturns[sp]}])
    def original_prints(members, substantive=False):
        records = [record for sp in members for record in evidence[sp]]
        if substantive:
            supported = [r for r in records if r["talk"] >= 30 or
                         (r["turns"] >= 5 and r["talk"] / r["turns"] >= 1.0)]
            records = supported or records
        return [np.asarray(r["embedding"]) / (np.linalg.norm(r["embedding"]) + 1e-9)
                for r in records]
    groups = {sp: [sp] for sp in anonymous}
    def group_records(sp):
        return [record for member in groups[sp] for record in evidence[member]]
    def group_support(sp):
        records = group_records(sp)
        return sum(r["talk"] for r in records), sum(r["turns"] for r in records)
    def group_reference(sp):
        # Use an original member print, never a recomputed centroid. The same
        # group representation survives serialization and additional rounds.
        v = np.asarray(max(group_records(sp), key=lambda r: r["talk"])["embedding"])
        return v / (np.linalg.norm(v) + 1e-9)
    mapping = {sp: sp for sp in speakers}
    # Prefer retaining the substantive cluster ID, making repeat runs stable.
    # Removing a competing phantom can unlock another merge. Settle those
    # decisions now, always against the same original prints, so a repeated
    # cached repair cannot discover an order-dependent extra merge.
    previous_size = -1
    while previous_size != len(groups):
        previous_size = len(groups)
        for source in sorted(groups, key=lambda sp: (group_support(sp)[0], sp)):
            if source not in groups or len(set(mapping.values())) <= minimum:
                continue
            source_talk, source_turns = group_support(source)
            candidates = []
            for target in groups:
                target_talk, target_turns = group_support(target)
                if target == source or (target_talk, target) <= (source_talk, source):
                    continue
                tiny_source = source_talk < 30.0 and (source_turns < 5 or source_talk / source_turns < 1.0)
                substantive_target = target_talk >= 20.0 and target_turns >= 5
                if tiny_source and substantive_target:
                    # The retained substantive print remains the reference, so a
                    # sequence of short noisy turns cannot pull it toward a guest.
                    similarity = min(float(a @ group_reference(target)) for a in original_prints(groups[source]))
                    gate = 0.50
                else:
                    left = original_prints(groups[source], substantive=True)
                    right = original_prints(groups[target], substantive=True)
                    similarity = min(float(a @ b) for a in left for b in right)
                    gate = 0.85
                candidates.append((similarity, target, gate))
            candidates.sort(reverse=True)
            if not candidates:
                continue
            best, target, gate = candidates[0]
            # Equivalent destinations are splits of the same voice, not competing
            # identities. Only a distinct destination makes this assignment ambiguous.
            runner_up = max((score for score, other, other_gate in candidates[1:]
                             if (other_gate < 0.85 or score >= other_gate)
                             and float(group_reference(target) @ group_reference(other)) < 0.85), default=-1.)
            # Named/local voices are protected destinations, but still compete:
            # a fragment closer to a known voice cannot be annexed by an unknown.
            for sp in speakers:
                if sp not in anonymous and sp in cluster_emb:
                    v = np.asarray(cluster_emb[sp])
                    v = v / (np.linalg.norm(v) + 1e-9)
                    runner_up = max(runner_up, max(float(a @ v) for a in original_prints(groups[source])))
            # Similarity evidence is required even for tiny clusters. Ambiguous near-ties
            # remain visible rather than arbitrarily assigning another person's turn.
            if best < gate or best - runner_up < (0.15 if gate < 0.85 else 0.05):
                continue
            for sp in groups[source]:
                mapping[sp] = target
            groups[target].extend(groups.pop(source))
    kept = sorted(set(mapping.values()))
    merged_emb = dict(cluster_emb)
    for target in kept:
        members = [sp for sp in speakers if mapping[sp] == target and sp in cluster_emb]
        if len(members) > 1:
            v = sum(np.asarray(cluster_emb[sp]) * max(talk[sp], 1e-6) for sp in members)
            merged_emb[target] = v / (np.linalg.norm(v) + 1e-9)
    merged_emb = {sp: merged_emb[sp] for sp in kept if sp in merged_emb}
    result = [dict(s, speaker=mapping[s["speaker"]]) for s in segs]
    retained_evidence = {target: [record for sp in members for record in evidence[sp]]
                         for target, members in groups.items()}
    evidence.clear()
    evidence.update(retained_evidence)
    removed = len(speakers) - len(kept)
    note = (f"Folded {removed} anonymous cluster(s): {len(speakers)} -> {len(kept)} "
            "using conservative voice similarity; distinct or ambiguous voices retained."
            if removed else "Unknown-cluster fold checked; no confident merges; ambiguous voices retained.")
    return result, merged_emb, {sp: names.get(sp, sp) for sp in kept}, note


def remap_fold_matches(matches, original_segments, folded_segments):
    """Keep the original match evidence while pointing at active cluster IDs."""
    mapping = {old["speaker"]: new["speaker"]
               for old, new in zip(original_segments, folded_segments)}
    for match in matches:
        old = match.get("cluster")
        if old in mapping and mapping[old] != old:
            match.setdefault("original_cluster", old)
            match["cluster"] = mapping[old]


def max_speakers_hint(estimate) -> str:
    """' Try `--max-speakers N`.' for an estimate carrying a #59 suggestion, else ''.

    .get() because sidecars written before #59 carry no suggested_max key."""
    n = (estimate or {}).get("suggested_max")
    return f" Try `--max-speakers {n}`." if n else ""


def count_recovery_warning(estimate, before, after, fold_note=None):
    """Describe recovery without pretending that a saturated primary was reliable."""
    parts = []
    if estimate and estimate.get("fallback"):
        f = estimate["fallback"]
        folding = (f" (folding {f['absorbed_minor']} minor same-voice cluster(s))"
                   if "absorbed_minor" in f else "")
        how = (f"the bound of {f['bound']} was only a cap, and counting substantive voices{folding} "
               f"gave {f['k']} from "
               if f.get("method") == "bounded-substantive-count" else
               f"the count saturated, so counting substantive voices (folding "
               f"{f.get('absorbed_minor', 0)} minor same-voice cluster(s)) gave {f['k']} from "
               if f.get("method") == "substantive-count" else
               f"duration-filtered stable cuts estimated {f['k']} from ")
        parts.append(f"Auto count recovery: primary found {estimate['raw_k']} clusters; "
                     f"{how}"
                     f"{f['reliable_turns']} substantive turns. "
                     + (f"Explicit bounds required fitting all turns at k={estimate['k']}. "
                        if estimate['k'] > f['reliable_turns'] else
                        f"{f['excluded_short_turns']} short turns assigned afterwards. ")
                     + "Short-only voices remain uncertain.")
    elif estimate and estimate.get("saturated"):
        parts.append(f"Auto count remains UNRELIABLE: primary found {estimate['raw_k']} clusters "
                     f"at its bound; {after} is not a verified speaker count."
                     + max_speakers_hint(estimate))
    if fold_note:
        parts.append(fold_note)
    if estimate and estimate.get("min") and estimate.get("fallback"):
        parts.append(f"Requested minimum {estimate['min']} remains enforced.")
    return " ".join(parts) or None


def save_print_guarded(reg: dict, cluster: str, person: str, emb_vec, emb_model: str,
                       base: str, ref_threshold: float, force: bool,
                       blend: bool = False) -> None:
    """Replace person's registry print with this cluster's embedding (#19).

    Refuses the replacement when the cluster barely matches the print it is
    about to overwrite (cosine < ref_threshold) — that is how a clean print
    gets swapped for a mixed cluster. --force overrides; --no-save avoids
    this path entirely.

    With blend=True an existing print is averaged with the cluster instead of
    replaced (mean of the two unit vectors, renormalized), so a recording made
    under new conditions widens the print rather than overwriting it. The same
    guard applies; with no existing print the cluster is saved as-is.
    """
    cur = next((s for s in reg.get("speakers", [])
                if s.get("name") == person and s.get("model") == emb_model
                and s.get("embedding")), None)
    def unit(v):
        v = np.asarray(v, dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)
    if not force and cur is not None:
        sim = float(np.dot(unit(emb_vec), unit(cur["embedding"])))
        if sim < ref_threshold:
            sys.exit(f"diarize: FATAL registry: {cluster} matches '{person}' current print "
                     f"at {sim:.2f}; replacing it. Pass --force or use --no-save.")
    reg["speakers"] = [s for s in reg.get("speakers", [])
                       if not (s.get("name") == person and s.get("model") == emb_model)]
    # _registry_entry preserves unknown keys (e.g. "role") from the entry the
    # guard inspected, so a guarded re-save never drops a role tag.
    added = base
    if blend and cur is not None:
        emb_vec = unit(unit(cur["embedding"]) + unit(emb_vec))
        added = f"{cur.get('added', '')}+blend:{base}"
    reg["speakers"].append(_registry_entry(person, emb_model, emb_vec.tolist(), added, old=cur))
    verb = "blended" if blend and cur is not None else "saved"
    log(f"registry: {verb} {cluster} as '{person}' -> {SPEAKER_DB}")


def make_ref_embedder():
    """Lazy embed(wave)->unit-vector over the active embedding model, for --ref
    clips. The extractor is built on first use, so a run with no refs never loads
    the model. Shared by the transcribe path and `relabel --auto`."""
    state: dict = {}

    def embed(wave: np.ndarray) -> np.ndarray:
        if "fn" not in state:
            import sherpa_onnx  # deferred: uv provides it
            ex = sherpa_onnx.SpeakerEmbeddingExtractor(
                sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMB_MODEL)))
            state["fn"] = make_embed(ex)
        return state["fn"](wave)
    return embed


def load_ref_voices(specs: list, embed) -> list:
    """Embed `NAME=CLIP` --ref specs into the [(name, embedding)] list that
    name_clusters takes. Shared by transcribe and `relabel --auto`."""
    voices = []
    for spec in specs:
        if "=" not in spec:
            sys.exit(f"diarize: FATAL bad --ref (want NAME=CLIP): {spec}")
        ref_name, ref_path = spec.split("=", 1)
        voices.append((ref_name, embed(load_audio(ref_path))))
    return voices


# Naming passes whose result is derived from enrollment state (the registry or a
# voices/ clip), so it can go stale when that state is deleted. `anchor` is not
# here: an anchored name came from an explicit --expected-speakers request.
DERIVED_PASSES = ("registry", "ref", "absorb")


def orphaned_auto_names(names: dict, prior_matches: list, local_labels: dict,
                        protected: set, registry_names: set, ref_names: set) -> dict:
    """{cluster: name} for names an automatic pass gave a cluster whose enrollment
    has since vanished (no registry entry for the model AND no voices/ ref).

    Provenance comes from the sidecar's `registry_matches` (a matched record of a
    DERIVED_PASSES pass for that exact cluster+name). A name with no such record
    (an explicit relabel spec, a local label, an anchor, or a sidecar written
    before registry_matches existed) is never dropped: its provenance is not
    recoverable, so it is kept. Neither is a name any `ref` pass matched in this
    sidecar: a `transcribe --ref NAME=/any/path` clip need not live in voices/,
    so its absence there proves nothing (`--forget NAME` clears it on request).
    """
    derived = {(m.get("cluster"), m.get("name")) for m in prior_matches
               if m.get("matched") and m.get("pass") in DERIVED_PASSES}
    anchored = {(m.get("cluster"), m.get("name")) for m in prior_matches
                if m.get("matched") and m.get("pass") == "anchor"}
    ref_matched = {m.get("name") for m in prior_matches
                   if m.get("matched") and m.get("pass") == "ref"}
    out = {}
    for cluster, name in names.items():
        if name == cluster or cluster in local_labels or cluster in protected:
            continue
        if name in ref_matched:
            continue
        if (cluster, name) not in derived or (cluster, name) in anchored:
            continue
        if name in registry_names or name in ref_names:
            continue
        out[cluster] = name
    return out


def do_relabel(args) -> None:
    """Apply new cluster->name assignments from a cached sidecar, persist voiceprints
    to the registry, and re-render the transcript + cards. No re-diarization."""
    sidecar = Path(args.relabel)
    data = json.loads(sidecar.read_text())
    base = data["base"]
    outdir = Path(args.outdir) if args.outdir else sidecar.parent
    outdir.mkdir(parents=True, exist_ok=True)
    segs = data["segments"]
    speakers = sorted({s["speaker"] for s in segs})
    names = dict(data.get("names", {sp: sp for sp in speakers}))
    cluster_emb = {sp: np.array(v, dtype=np.float32) for sp, v in data.get("cluster_emb", {}).items()}
    emb_model = data.get("emb_model", EMB_NAME)

    reg = load_registry()
    explicit_roles: dict[str, str] = {}  # --save-role targets (sidecar even w/o entry)
    local_labels = dict(data.get("local_labels", {}))
    wrote_registry = False

    # --forget NAME (with --auto): clear NAME from every cluster of THIS meeting before
    # naming, even a transcript-only label. Runs before the explicit specs below, so a
    # CLUSTER=NAME in the same command still wins. It never edits the registry, and
    # the --auto pass then re-evaluates the freed clusters normally: a NAME that still
    # matches an enrolled voice can legitimately come back.
    forgotten: set = set()
    for forget_name in (getattr(args, "forget", None) or []):
        hit = [sp for sp, nm in names.items() if nm == forget_name and nm != sp]
        if not hit:
            log(f"WARN relabel: --forget {forget_name}: no cluster carries that name")
        for sp in hit:
            names[sp] = sp
            local_labels.pop(sp, None)
            forgotten.add(sp)
            log(f"relabel: forgot '{forget_name}' on {sp}")
    explicit_clusters = {spec.split("=", 1)[0].strip() for spec in args.save_speaker if "=" in spec}
    for spec in args.save_speaker:
        if "=" not in spec:
            sys.exit(f"diarize: FATAL bad relabel spec (want CLUSTER=NAME): {spec}")
        cluster, person = (x.strip() for x in spec.split("=", 1))
        if cluster not in speakers:
            sys.exit(f"diarize: FATAL relabel: unknown cluster '{cluster}' (have: {', '.join(speakers)})")
        names[cluster] = person
        if getattr(args, "no_save", False):
            local_labels[cluster] = {"name": person, "note": getattr(args, "note", None)}
            log(f"relabel: labeled {cluster} as '{person}' (transcript-only; registry untouched)")
        elif cluster in cluster_emb:
            save_print_guarded(reg, cluster, person, cluster_emb[cluster], emb_model, base,
                               args.ref_threshold, getattr(args, "force", False),
                               getattr(args, "blend", False))
            local_labels.pop(cluster, None)
            wrote_registry = True
        else:
            log(f"WARN relabel: no voiceprint cached for {cluster}; renamed in transcript but not persisted")
    if wrote_registry:
        save_registry(reg)

    # ---- --save-role NAME=ROLE: tag speakers in the registry (and the sidecar
    # below) so downstream agents can rank action items (boss > self > others).
    role_touched = False
    for spec in args.save_role:
        name, _, role = spec.partition("=")  # format validated in main()
        name, role = name.strip(), normalize_role(role)
        entry = next((s for s in reg.get("speakers", [])
                      if s.get("name") == name and s.get("model") == emb_model), None)
        if entry is None:
            if name not in names.values():
                print(json.dumps({
                    "relabeled": True,
                    "error": f"--save-role: no saved speaker '{name}' for model "
                             f"{emb_model} (not in the registry and not assigned in "
                             f"this run). Save the voiceprint first, e.g. "
                             f"--save-speaker CLUSTER={name}",
                }))
                return
        else:
            if role:
                entry["role"] = role
            else:
                entry.pop("role", None)
            role_touched = True
        if role:
            explicit_roles[name] = role
    if role_touched:
        save_registry(reg)

    # --auto: re-run registry matching + absorb over the cached voiceprints, so a
    # sidecar produced before names were enrolled (or before the absorb pass
    # existed) picks them up with no re-diarization. Explicit CLUSTER=NAME specs
    # above already won (name_clusters only fills STILL-UNNAMED clusters).
    detect_mode = f"{len(speakers)} speakers (relabel)"
    if getattr(args, "auto", False):
        detect_mode = f"{len(speakers)} speakers (relabel --auto)"
        reg = load_registry()
        registry_entries = [] if args.no_registry else [
            s for s in reg.get("speakers", [])
            if s.get("model") == emb_model and s.get("embedding")]
        if registry_entries:
            log(f"registry: matching against {len(registry_entries)} known voice(s) [{emb_model}]")
        # voices/ clips (`enroll --from FILE`) are refs, not registry entries; the
        # launcher passes them as --ref exactly like transcribe does.
        ref_voices = load_ref_voices(args.ref, make_ref_embedder()) if args.ref else []
        if ref_voices:
            log(f"refs: matching against {len(ref_voices)} voices/ clip(s)")
        prior = [m for m in (data.get("registry_matches") or [])
                 if m.get("cluster") not in forgotten]
        if not args.no_registry:  # without the registry we cannot tell what is gone
            gone = orphaned_auto_names(
                names, prior, local_labels, explicit_clusters,
                {e["name"] for e in registry_entries}, {n for n, _ in ref_voices})
            for sp, nm in gone.items():
                names[sp] = sp
                log(f"relabel: dropped '{nm}' on {sp} (no registry entry or voices/ clip "
                    f"for it any more)")
        registry_matches: list = []
        # No turn_emb here: the sidecar keeps only centroids, so the purity gate
        # cannot run and placed absorb falls back to --absorb-threshold (#77).
        attendees = meeting_attendees(args, (data.get("source") or {}).get("path") or "",
                                      (data.get("source") or {}).get("creation_time"),
                                      stored=data.get("attendees"))
        data["attendees"] = attendees
        name_clusters(cluster_emb, args.ref_threshold, args.absorb_threshold,
                      registry_entries, ref_voices, names, report=registry_matches,
                      placed_absorb_threshold=args.placed_absorb_threshold,
                      attendees=attendees)
        # name_clusters only reports THIS run's decisions; keep the earlier matched
        # records for names that survived untouched, so the next --auto still knows
        # which names came from which pass (the provenance the drop rule reads).
        fresh = {m["cluster"] for m in registry_matches if m.get("matched")}
        registry_matches += [m for m in prior
                             if m.get("matched") and m.get("cluster") not in fresh
                             and names.get(m.get("cluster")) == m.get("name")]
        data["registry_matches"] = registry_matches

    before_fold = len(speakers)
    fold_note = None
    if getattr(args, "fold_unknown", False):
        est = data.get("count_estimate") or {}
        minimum = (est.get("min") or 1) + (est.get("anchors_active") or 0)
        original_segments = segs
        fold_evidence = data.setdefault("fold_evidence", {})
        segs, cluster_emb, names, fold_note = fold_unknown_clusters(
            segs, cluster_emb, names, protected=local_labels, minimum=minimum, evidence=fold_evidence)
        remap_fold_matches(data.get("registry_matches", []), original_segments, segs)
        speakers = sorted({s["speaker"] for s in segs})
        data.update(segments=segs, cluster_emb={sp: v.tolist() for sp, v in cluster_emb.items()},
                    num_speakers=len(speakers), count_before_fold=before_fold,
                    count_after_fold=len(speakers), fold_note=fold_note)
        data["count_warning"] = count_recovery_warning(est, before_fold, len(speakers), fold_note)
        detect_mode = f"{len(speakers)} speakers (relabel --auto; fold {before_fold} -> {len(speakers)})"
        data["detect_mode"] = detect_mode

    # Final roles for the sidecar + rendering: explicit --save-role tags plus the
    # registry role of every name this run ended up using (covers --auto naming).
    roles: dict[str, str] = dict(explicit_roles)
    for nm in set(names.values()) | set(explicit_roles):
        if nm in roles:
            continue
        entry = next((s for s in reg.get("speakers", [])
                      if s.get("name") == nm and s.get("model") == emb_model and s.get("role")),
                     None)
        if entry:
            roles[nm] = entry["role"]

    ce = data.get("count_estimate")   # a dict, or a bare count / None in older sidecars
    uncounted = uncounted_clusters(segs, names, speakers,
                                   always=ce.get("guest_labels") if isinstance(ce, dict) else None)
    num_counted = len(speakers) - len(uncounted)
    data["num_speakers"] = num_counted
    data["uncounted"] = uncounted
    data["names"] = names
    if roles:
        data["roles"] = roles
    else:
        data.pop("roles", None)  # never leave a stale roles map behind
    data["local_labels"] = local_labels
    attendees = data.get("attendees")
    suggestions = suggest_names(names, cluster_emb,
                                [] if args.no_registry else
                                [x for x in load_registry().get("speakers", [])
                                 if x.get("model") == emb_model and x.get("embedding")],
                                attendees, counted=[sp for sp in speakers if sp not in uncounted])
    data["suggestions"] = suggestions
    # #216: replay the transcribe run's backchannel decisions (no audio here).
    bc: dict = {}
    turns = build_turns(segs, data.get("whisper_json"), stored=data.get("backchannel"), decisions_out=bc)
    if turns:
        data["backchannel"] = bc["backchannel"]
        data["attribution_uncertain_turns"] = uncertain_turns(turns, bc["backchannel"], names)
    sidecar.write_text(json.dumps(data, indent=2))
    render_outputs(outdir, base, segs, speakers, names, turns, args.snippets,
                   detect_mode, emb_name=emb_model,
                   count_warning=data.get("count_warning"), roles=roles or None,
                   local_names={v["name"] for v in local_labels.values()},
                   uncounted=uncounted, suggestions=suggestions, attendees=attendees)
    print(json.dumps({"num_speakers": num_counted, "uncounted": uncounted,
                      "clusters": names, "relabeled": True,
                      "count_estimate": data.get("count_estimate"),
                      "count_warning": data.get("count_warning"),
                      "suggested_max_speakers": data.get("suggested_max_speakers"),
                      "count_before_fold": data.get("count_before_fold", before_fold),
                      "count_after_fold": data.get("count_after_fold", len(speakers)),
                      "fold_note": data.get("fold_note")}))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", nargs="?", help="audio file to diarize (omit with --ensure-models-only)")
    ap.add_argument("--whisper-json", help="MLX-Whisper .json output to merge with")
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--name", default=None)
    ap.add_argument("--num-speakers", type=int, default=-1, help="-1 = auto-detect")
    ap.add_argument("--min-speakers", type=int, default=0, metavar="N",
                    help="lower bound for the auto-detected count (0 = no bound). "
                         "Ignored when --num-speakers gives an exact count.")
    ap.add_argument("--max-speakers", type=int, default=0, metavar="N",
                    help=f"upper bound for the auto-detected count (0 = no bound); also "
                         f"lowers the hard cap of {SPEAKER_CAP}. Ignored when "
                         f"--num-speakers gives an exact count.")
    ap.add_argument("--expected-speakers", action="append", default=[], metavar="NAME[,NAME...]",
                    help="names of people expected in this recording (comma-separated and/or "
                         "repeatable). Each must already be a known voice — a registry entry "
                         "for the active embedding model, or a --ref NAME. Clustering is then "
                         "ANCHORED: every turn within --anchor-threshold of one of these "
                         "voiceprints is pinned to that person, and only the remaining turns "
                         "are clustered into new speakers. A listed person who never speaks "
                         "is dropped, so a varying-attendance roster needs no exact count.")
    ap.add_argument("--me", default=os.environ.get("WHOSAID_OWNER") or None, metavar="NAME",
                    help="your name, for `whosaid record --app` stereo files: the one cluster "
                         "heard only on the mic is named NAME and app-side clusters can never "
                         "be NAME (default: $WHOSAID_OWNER; no effect on other inputs)")
    ap.add_argument("--anchor-threshold", type=float, default=default_anchor_threshold(),
                    help=f"min per-turn cosine for --expected-speakers to pin a turn to a known "
                         f"voice. Default {DEFAULT_ANCHOR_THRESHOLD:.2f}; env "
                         f"WHOSAID_ANCHOR_THRESHOLD. Turns below it fall through to ordinary "
                         f"clustering rather than taking a low-confidence name.")
    ap.add_argument("--ref", action="append", default=[], metavar="NAME=CLIP",
                    help="reference voice clip for naming a cluster (repeatable)")
    ap.add_argument("--ref-threshold", "--match-threshold", dest="ref_threshold",
                    type=float, default=default_ref_threshold(),
                    help="min cosine similarity to accept a registry/--ref match. "
                         "A cluster whose best candidate scores below it keeps its "
                         "anonymous SPEAKER_NN label. Default 0.50; "
                         "env WHOSAID_MATCH_THRESHOLD.")
    ap.add_argument("--absorb-threshold", type=float,
                    default=float(os.environ.get("WHOSAID_ABSORB_THRESHOLD", "0.85")),
                    help="min cosine similarity for a still-unnamed cluster to be absorbed "
                         "into a known voice (registry or --ref), so phantom splits of one "
                         "person merge into that person. Default 0.85; env WHOSAID_ABSORB_THRESHOLD. "
                         "Applies to voices NOT placed in this meeting; see --placed-absorb-threshold.")
    ap.add_argument("--placed-absorb-threshold", type=float,
                    default=float(os.environ.get("WHOSAID_PLACED_ABSORB_THRESHOLD",
                                                 str(DEFAULT_PLACED_ABSORB_THRESHOLD))),
                    help="lower absorb bar for a voice ALREADY PLACED in this meeting (it owns "
                         "a cluster): a still-unnamed cluster folds into it at this cosine when "
                         "most of its talk time is closest to that voice (talk-share gate, #77). Needs per-turn "
                         "voiceprints (transcribe, chunked path); `relabel --auto` and --no-chunk "
                         "fall back to --absorb-threshold. Default 0.70; env "
                         "WHOSAID_PLACED_ABSORB_THRESHOLD.")
    ap.add_argument("--auto", action="store_true",
                    help="with --relabel: re-run registry matching + the absorb pass over the "
                         "sidecar's cached voiceprints (no CLUSTER=NAME needed, no re-diarization)")
    ap.add_argument("--forget", action="append", default=[], metavar="NAME",
                    help="with --relabel --auto (repeatable): clear NAME from this meeting's "
                         "clusters before re-naming. The registry is untouched, so a NAME that "
                         "is still enrolled and still matches can come back.")
    ap.add_argument("--fold-unknown", action="store_true",
                    help="with --relabel --auto: conservatively merge similar anonymous cached clusters")
    ap.add_argument("--save-speaker", action="append", default=[], metavar="CLUSTER=NAME",
                    help="persist a cluster's voiceprint under NAME in the local registry "
                         "(e.g. SPEAKER_02=Jane). Repeatable. Names it here and in future runs.")
    ap.add_argument("--save-role", action="append", default=[], metavar="NAME=ROLE",
                    help=f"tag a saved speaker with a role (e.g. --save-role Karen=boss; "
                         f"repeatable; with --relabel). Conventional roles: "
                         f"{', '.join(VALID_ROLES)} — free-form lowercase tags allowed; "
                         f"an empty ROLE removes the tag. The speaker must already be "
                         f"in the registry (or be saved via --save-speaker in the same run).")
    ap.add_argument("--no-save", action="store_true",
                    help="with --save-speaker/--relabel: label the cluster in the sidecar and "
                         "outputs only; never write the speaker registry")
    ap.add_argument("--force", action="store_true",
                    help="with --save-speaker/--relabel: replace a registry print even when "
                         "the new cluster's similarity to it is below the match threshold")
    ap.add_argument("--blend", action="store_true",
                    help="with --save-speaker/--relabel: average the cluster into the existing "
                         "registry print instead of replacing it (same similarity guard)")
    ap.add_argument("--note", default=None, metavar="TEXT",
                    help="with --no-save: short provenance note stored with each local label")
    ap.add_argument("--attendees", action="append", default=[], metavar="NAME[,NAME...]",
                    help="the meeting's attendees (comma-separated and/or repeatable). Default: "
                         "looked up in the local Teams/Outlook calendar cache by the recording's "
                         "start time. An enrolled voice that is not an attendee then needs "
                         "--absorb-threshold to name a cluster, and an unnamed cluster gets a "
                         "suggested attendee (never a name). #260")
    ap.add_argument("--no-calendar", action="store_true",
                    help="don't look up attendees in the calendar (also WHOSAID_CALENDAR_ATTENDEES=off)")
    ap.add_argument("--no-registry", action="store_true",
                    help="do not auto-name clusters from the local speaker registry")
    ap.add_argument("--snippets", type=int, default=3,
                    help="representative snippets to show per speaker in the cards file (0=off)")
    ap.add_argument("--jobs", type=int, default=0,
                    help="parallel diarization workers for long audio (0=auto)")
    ap.add_argument("--chunk-seconds", type=float, default=0.0,
                    help="window length for parallel diarization (0=auto by --jobs; only long audio)")
    ap.add_argument("--no-chunk", action="store_true",
                    help="use sherpa's whole-file FastClustering instead of whosaid's per-turn "
                         "clustering (no count estimator; a count range is not enforced)")
    ap.add_argument("--relabel", metavar="SIDECAR.diarization.json",
                    help="apply CLUSTER=NAME assignments (via --save-speaker) to a cached "
                         "diarization sidecar and re-render outputs; no re-diarization")
    ap.add_argument("--ensure-models-only", action="store_true",
                    help="download/verify the sherpa models then exit; no audio needed")
    args = ap.parse_args()
    if args.fold_unknown and not (args.relabel and args.auto):
        ap.error("--fold-unknown requires --relabel --auto")

    if args.forget and not (args.relabel and args.auto):
        ap.error("--forget requires --relabel --auto")

    for spec in args.save_role:
        if "=" not in spec:
            ap.error(f"--save-role wants NAME=ROLE (got {spec!r})")
    if args.save_role and not args.relabel:
        ap.error("--save-role works with --relabel (tag speakers when re-rendering "
                 "a cached sidecar)")

    if args.ensure_models_only:
        ensure_models()
        log("models ready")
        return

    if args.relabel:
        do_relabel(args)
        return

    if not args.audio:
        ap.error("the following arguments are required: audio (unless --ensure-models-only is given)")

    import sherpa_onnx  # deferred: uv provides it

    ensure_models()

    outdir = Path(args.outdir or Path(args.audio).parent)
    outdir.mkdir(parents=True, exist_ok=True)
    base = args.name or Path(args.audio).stem

    if args.min_speakers < 0 or args.max_speakers < 0:
        sys.exit("diarize: FATAL --min-speakers/--max-speakers must be >= 0 (0 = no bound)")
    if args.min_speakers and args.max_speakers and args.min_speakers > args.max_speakers:
        sys.exit(f"diarize: FATAL --min-speakers {args.min_speakers} is greater than "
                 f"--max-speakers {args.max_speakers}; the range is empty")

    bound_note = ""
    if args.num_speakers < 0 and (args.min_speakers or args.max_speakers):
        lo = args.min_speakers or 1
        hi = args.max_speakers or SPEAKER_CAP
        bound_note = f", bounded {lo}-{hi}"
    detect_mode = (f"auto-detected{bound_note}" if args.num_speakers < 0
                   else f"as hinted (--num-speakers {args.num_speakers})")

    # Decide whether to diarize the whole file at once or split it into windows and
    # diarize them in parallel (much faster on long recordings — the feedback loop
    # goes from ~10 min to a couple of minutes).
    total_dur = probe_duration(args.audio)
    jobs = args.jobs if args.jobs and args.jobs > 0 else max(1, min((os.cpu_count() or 2) - 2, 8))
    if args.chunk_seconds and args.chunk_seconds > 0:
        chunk_seconds = args.chunk_seconds
    else:  # auto: ~`jobs` windows, but never shorter than 300s (keeps enough voice per chunk)
        chunk_seconds = max(300.0, float(math.ceil(total_dur / jobs))) if total_dur else 0.0
    use_chunk = wants_chunked(args, total_dur, chunk_seconds, jobs)
    if not use_chunk and not args.no_chunk and total_dur > 0:
        # Short audio still goes through whosaid's own per-turn clustering, as ONE
        # window over the whole file: same segmentation, but the count comes from
        # the calibrated estimator and an exact --speakers N is honoured. sherpa's
        # whole-file FastClustering (still reachable with --no-chunk) returned
        # fewer clusters than an exact num_clusters on synthetic 2-4 voice
        # meetings (3 asked, 2 returned), and its blind count was right on 1 of 4.
        use_chunk = True
        chunk_seconds = max(total_dur, 1.0)

    # Lazy embedder for --ref clip matching (the chunked path builds no in-main extractor).
    ref_embed = make_ref_embedder()

    # ---- known voices, loaded BEFORE clustering so --expected-speakers can anchor it.
    # (Naming used to embed --ref clips only afterwards; anchoring needs the
    # voiceprints in hand while the turns are still being assigned.)
    registry_entries = [] if args.no_registry else registry_entries_for_model(load_registry())
    if registry_entries:
        log(f"registry: matching against {len(registry_entries)} known voice(s) [{EMB_NAME}]")

    ref_voices = load_ref_voices(args.ref, ref_embed)

    # ---- --expected-speakers: resolve each name to a known voiceprint (issue #1 part 4).
    expected = [n.strip() for spec in args.expected_speakers
                for n in spec.split(",") if n.strip()]
    anchors = []
    if expected:
        known = {}
        for e in registry_entries:
            known.setdefault(e["name"], np.asarray(e["embedding"], dtype=np.float32))
        for rname, remb in ref_voices:  # a --ref clip wins: it is this recording's own audio
            known[rname] = np.asarray(remb, dtype=np.float32)
        if not known:
            sys.exit("diarize: FATAL --expected-speakers needs known voices, but none are "
                     f"available (no --ref clips and no registry entries for {EMB_NAME}"
                     f"{'; --no-registry is set' if args.no_registry else ''}). "
                     "Enroll a voice first (whosaid enroll) or pass --ref NAME=CLIP.")
        seen, missing = set(), []
        for name in expected:
            if name in seen:
                continue
            seen.add(name)
            if name not in known:
                missing.append(name)
            else:
                anchors.append((name, known[name]))
        if missing:
            sys.exit(f"diarize: FATAL --expected-speakers: unknown voice(s) "
                     f"{', '.join(repr(m) for m in missing)}. Known names for {EMB_NAME}: "
                     f"{', '.join(sorted(known)) if known else '(none)'}")
        if args.anchor_threshold < -1.0 or args.anchor_threshold > 1.0:
            sys.exit(f"diarize: FATAL --anchor-threshold {args.anchor_threshold} is outside "
                     f"[-1, 1]; it is a cosine similarity")
        log(f"expected speakers: {', '.join(n for n, _ in anchors)} "
            f"(anchoring at cosine >= {args.anchor_threshold:.2f})")
        detect_mode += ", registry-anchored"
        if not use_chunk:
            # Anchoring works on PER-TURN voiceprints, which only the chunked path
            # produces; the whole-file path hands clustering to sherpa's own
            # FastClustering, which has no hook for a prior. One window over the
            # whole file gives identical segmentation with per-turn embeddings.
            use_chunk = True
            chunk_seconds = max(total_dur, 1.0)
            log("--expected-speakers: using the chunked diarization path (one window over the "
                "whole file) — anchoring needs per-turn voiceprints, which sherpa's "
                "whole-file FastClustering does not expose")

    count_estimate = None
    anchor_info = None
    turn_emb: dict = {}  # per-turn prints for the purity gate; chunked path only
    turn_spans: dict = {}  # (start, end) per turn_emb row, recorded with the gate's inputs
    if use_chunk:
        log(f"audio {total_dur:.0f}s -> parallel diarization")
        segs, cluster_emb, speakers, count_estimate, anchor_info = diarize_parallel(
            args.audio, total_dur, args.num_speakers, jobs, chunk_seconds,
            args.min_speakers, args.max_speakers,
            anchors=anchors or None, anchor_threshold=args.anchor_threshold,
            dump_base=base, turn_out=turn_emb, span_out=turn_spans)
    else:
        samples = load_audio(args.audio)
        log(f"audio loaded: {len(samples) / SAMPLE_RATE:.0f}s (whole-file diarization)")
        # The whole-file path hands the count to sherpa's own FastClustering,
        # which takes an EXACT num_clusters or nothing — it has no notion of a
        # range. A degenerate range (min == max) is therefore the only bound we
        # can honour here; anything wider is announced as unenforced rather than
        # silently ignored. Only --no-chunk reaches this path; every other run
        # uses the per-turn path and its agglomerative estimator.
        whole_file_k = args.num_speakers
        if whole_file_k < 0 and args.min_speakers and args.min_speakers == args.max_speakers:
            whole_file_k = args.min_speakers
            log(f"whole-file diarization: --min-speakers == --max-speakers, "
                f"using an exact count of {whole_file_k}")
        elif whole_file_k < 0 and (args.min_speakers or args.max_speakers):
            log("WARN --min-speakers/--max-speakers are not enforced on the whole-file "
                "path (sherpa FastClustering takes an exact count only); pass equal "
                "min/max for an exact count, or drop --no-chunk.")
        config = make_diar_config(whole_file_k)
        if not config.validate():
            sys.exit("diarize: FATAL invalid config (model files missing?)")
        result = sherpa_onnx.OfflineSpeakerDiarization(config).process(samples).sort_by_start_time()
        segs = [{"start": s.start, "end": s.end, "speaker": f"SPEAKER_{s.speaker:02d}"} for s in result]
        speakers = sorted({s["speaker"] for s in segs})
        ex = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMB_MODEL)))
        cluster_emb = cluster_embeddings(samples, segs, make_embed(ex), key="speaker")

    if not segs:
        sys.exit("diarize: FATAL diarization produced zero segments")

    log("=" * 56)
    log(f"SPEAKERS DETECTED: {len(speakers)} ({detect_mode})")
    log("=" * 56)

    # per-speaker talk time, for the headline and the snippet cards below
    talk = {sp: 0.0 for sp in speakers}
    for s in segs:
        talk[s["speaker"]] += s["end"] - s["start"]
    for sp in speakers:
        log(f"  {sp}: {len([s for s in segs if s['speaker'] == sp])} turns, {hms(talk[sp])} talk time")
    log(f"{len(segs)} turns total")

    # Over-segmentation guard: auto-detect (FastClustering) can shatter a long
    # recording into dozens of phantom clusters. If the count looks implausible,
    # say so loudly and tell the user the one-flag fix rather than silently
    # emitting a 100-speaker transcript.
    count_warning = None
    if args.num_speakers < 0:
        tiny = [sp for sp in speakers if talk[sp] < 5.0]
        saturated = bool(count_estimate and count_estimate.get("saturated"))
        if count_estimate and count_estimate.get("fallback"):
            count_warning = count_recovery_warning(count_estimate, len(speakers), len(speakers))
        elif saturated:
            eff_cap = count_estimate["max"] or count_estimate["cap"]
            count_warning = (
                f"speaker count is UNRELIABLE — the auto estimate hit its bound of "
                f"{eff_cap} (agglomerative at cosine {count_estimate['threshold']:.2f} "
                f"found {count_estimate['raw_k']} clusters), so {len(speakers)} is a "
                f"bound, not a measurement. Re-run with a known count "
                f"(--speakers N) or a range (--min-speakers/--max-speakers)."
                + max_speakers_hint(count_estimate))
        elif (len(speakers) > 12
                or (len(speakers) >= 6 and len(tiny) >= len(speakers) / 2)):
            count_warning = (
                f"speaker count may be UNRELIABLE — auto-detect found {len(speakers)} "
                f"speakers, {len(tiny)} of them with under 5s of speech, which usually "
                f"means over-segmentation on long or mixed audio. Re-run with a known "
                f"count (--speakers N) or a range (--min-speakers/--max-speakers).")
        if count_warning:
            log("!" * 56)
            for part in count_warning.split(". "):
                log(f"WARN {part.strip().rstrip('.')}.")
            log("!" * 56)

    names = {sp: sp for sp in speakers}

    # ---- name clusters: anchors (pre-seeded) -> registry one-best -> --ref -> absorb.
    # The last three passes live in name_clusters() so `relabel --auto` names identically;
    # anchored clusters are seeded into `names` FIRST, and since every pass only touches
    # still-unnamed clusters the anchor wins, while the absorb pass can still fold a
    # residual phantom split of the same person into them.
    registry_matches: list = []
    if anchor_info:
        for sp, name in anchor_info["anchored"].items():
            if sp in names:
                names[sp] = name
                stat = anchor_info["names"][name]
                registry_matches.append({
                    "cluster": sp, "name": name,
                    "similarity": float(stat["mean_cosine"]),
                    "threshold": float(anchor_info["threshold"]),
                    "matched": True, "pass": "anchor", "turns": int(stat["turns"]),
                })

    attendees = meeting_attendees(args, args.audio, probe_creation_time(args.audio))
    name_clusters(cluster_emb, args.ref_threshold, args.absorb_threshold,
                  registry_entries, ref_voices, names, report=registry_matches,
                  placed_absorb_threshold=args.placed_absorb_threshold,
                  turn_emb=turn_emb or None, turn_spans=turn_spans or None,
                  attendees=attendees)

    # ---- persist identified speakers to the local registry (--save-speaker) ----
    local_labels: dict = {}
    if args.save_speaker:
        reg = load_registry()
        wrote_registry = False
        for spec in args.save_speaker:
            if "=" not in spec:
                sys.exit(f"diarize: FATAL bad --save-speaker (want CLUSTER=NAME): {spec}")
            cluster, person = spec.split("=", 1)
            cluster, person = cluster.strip(), person.strip()
            if cluster not in cluster_emb:
                sys.exit(f"diarize: FATAL --save-speaker: no voiceprint for cluster '{cluster}' "
                         f"(have: {', '.join(sorted(cluster_emb))})")
            if getattr(args, "no_save", False):
                names[cluster] = person
                local_labels[cluster] = {"name": person, "note": getattr(args, "note", None)}
                log(f"relabel: labeled {cluster} as '{person}' (transcript-only; registry untouched)")
                continue
            save_print_guarded(reg, cluster, person, cluster_emb[cluster], EMB_NAME, base,
                               args.ref_threshold, getattr(args, "force", False),
                               getattr(args, "blend", False))
            names[cluster] = person
            local_labels.pop(cluster, None)
            wrote_registry = True
        if wrote_registry:
            save_registry(reg)

    count_before_fold = len(speakers)
    fold_note = None
    fold_evidence = {}
    tiny = sum(1 for sp in speakers if talk[sp] < 30.0 or
               sum(s["speaker"] == sp for s in segs) < 5)
    if args.num_speakers < 0 and ((count_estimate and count_estimate.get("saturated"))
                                 or (len(speakers) >= 4 and tiny > len(speakers) / 2)):
        minimum = max(1, args.min_speakers) + (count_estimate or {}).get("anchors_active", 0)
        original_segments = segs
        segs, cluster_emb, names, fold_note = fold_unknown_clusters(
            segs, cluster_emb, names, protected=local_labels, minimum=minimum, evidence=fold_evidence)
        remap_fold_matches(registry_matches, original_segments, segs)
        speakers = sorted({s["speaker"] for s in segs})
        detect_mode += f", fold {count_before_fold} -> {len(speakers)}"
    count_after_fold = len(speakers)
    recovery_warning = count_recovery_warning(count_estimate, count_before_fold, count_after_fold, fold_note)
    if recovery_warning:
        count_warning = recovery_warning

    # ---- mic vs app sides for `whosaid record --app` stereo files (#92) ----
    try:
        import stereo_channels
    except ImportError:  # installed as the whosaid package
        from . import stereo_channels
    segs, channels = stereo_channels.attribute(args.audio, segs, names, args.me, log=log)
    if channels and channels["moved"]:
        # A cluster created for the local voice has no voiceprint yet, so relabel
        # can name it in the transcript but can't save it to the registry.
        speakers = sorted({s["speaker"] for s in segs})

    # ---- per-speaker roles (registry "role" tags) for rendering + the sidecar ----
    roles: dict[str, str] = {}
    if not args.no_registry:
        reg_now = load_registry()
        for nm in set(names.values()):
            entry = next((s for s in reg_now.get("speakers", [])
                          if s.get("name") == nm and s.get("model") == EMB_NAME and s.get("role")),
                         None)
            if entry:
                roles[nm] = entry["role"]

    # ---- nameless clusters with under UNCOUNTED_MAX_TALK_SECONDS of talk (#69) ----
    uncounted = uncounted_clusters(segs, names, speakers,
                                   always=(count_estimate or {}).get("guest_labels"))
    num_counted = len(speakers) - len(uncounted)
    suggestions = suggest_names(names, cluster_emb, registry_entries, attendees,
                                counted=[sp for sp in speakers if sp not in uncounted])

    # ---- render RTTM + speaker-labeled transcript + snippet cards ----
    bc: dict = {}
    turns = build_turns(segs, args.whisper_json, decisions_out=bc,
                        voice_vote=make_voice_vote(args.audio, cluster_emb))
    for rec in bc["backchannel"]:
        log(f"backchannel at {hms(rec['start'])} \"{rec['text']}\": {rec['action']} "
            f"({names.get(rec['from'], rec['from'])} -> {names.get(rec['to'], rec['to'])}, {rec['reason']})")
    render_outputs(outdir, base, segs, speakers, names, turns, args.snippets, detect_mode,
                   count_warning=count_warning, roles=roles or None,
                   local_names={v["name"] for v in local_labels.values()},
                   uncounted=uncounted, suggestions=suggestions, attendees=attendees)

    # ---- sidecar: segments + voiceprints so `whosaid relabel` is instant later ----
    sidecar = outdir / f"{base}.diarization.json"
    # #59: a structured copy of the "Try --max-speakers N" hint for MCP callers.
    suggested_max_speakers = (count_estimate or {}).get("suggested_max")
    sidecar_data = {
        "base": base,
        "whosaid_version": whosaid_version(),
        "emb_model": EMB_NAME,
        "num_speakers": num_counted,
        "uncounted": uncounted,
        "names": names,
        "local_labels": local_labels,
        "channels": channels,
        "fold_evidence": fold_evidence,
        "registry_matches": registry_matches,
        "attendees": attendees,
        "suggestions": suggestions,
        "source": source_metadata(args.audio),
        "detect_mode": detect_mode,
        "count_warning": count_warning,
        "count_estimate": count_estimate,
        "suggested_max_speakers": suggested_max_speakers,
        "count_before_fold": count_before_fold,
        "count_after_fold": count_after_fold,
        "fold_note": fold_note,
        "anchors": (anchor_info["names"] if anchor_info else None),
        "segments": segs,
        "backchannel": bc["backchannel"],
        "attribution_uncertain_turns": uncertain_turns(turns, bc["backchannel"], names),
        "cluster_emb": {sp: cluster_emb[sp].tolist() for sp in cluster_emb},
        "whisper_json": str(Path(args.whisper_json).resolve()) if args.whisper_json else None,
    }
    if roles:  # omit the key entirely when no speaker carries a role
        sidecar_data["roles"] = roles
    sidecar.write_text(json.dumps(sidecar_data, indent=2))

    print(json.dumps({
        "num_speakers": num_counted,
        "uncounted": uncounted,
        "detect_mode": detect_mode,
        "count_warning": count_warning,
        "count_estimate": count_estimate,
        "suggested_max_speakers": suggested_max_speakers,
        "count_before_fold": count_before_fold,
        "count_after_fold": count_after_fold,
        "fold_note": fold_note,
        "anchors": (anchor_info["names"] if anchor_info else None),
        "speakers": [names[sp] for sp in speakers],
        "clusters": {sp: names[sp] for sp in speakers},
        "suggestions": suggestions,
        "registry_matches": registry_matches,
        "source": source_metadata(args.audio),
        "turns": len(segs),
    }))


if __name__ == "__main__":
    main()
