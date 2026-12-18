#!/usr/bin/env python3
"""asr_cloud.py: opt-in cloud speech-to-text for machines that can't run the local MLX path.

Off by default. Nothing here runs, and no audio leaves the machine, unless a setting turns it on:

  WHOSAID_CLOUD_ASR=off|fallback|always   (or whosaid.toml [transcribe] cloud = "...")
      off       never (the default)
      fallback  only when local MLX speech-to-text can't run here (not a Mac with Apple
                Silicon, or WHOSAID_LOCAL_ASR=off on a Mac that is too small for it)
      always    every transcribe uses the cloud, even where MLX could run
  --cloud / --local on one run beat the setting (--cloud = always for this run).

Work recordings stay local even with cloud on. A recording counts as work unless it is marked
personal (fail closed): `--personal` on the run, or whosaid.toml [transcribe] recordings =
"personal". `--work`, and a recording of the Teams app (whosaid record --app tags the file),
always count as work. Work recordings go to the cloud only when the separate switch says so:
WHOSAID_CLOUD_ASR_WORK=allow (or whosaid.toml [transcribe] cloud_work = true).

Provider: Deepgram Nova-3, always on the US-only host api.us.deepgram.com with mip_opt_out=true
(zero retention: Deepgram keeps no audio or transcript after the response). The key comes from
DEEPGRAM_API_KEY in the environment; it is never printed, logged or put on a command line.
Audio goes up as 16 kHz mono FLAC chunks of WHOSAID_CLOUD_ASR_CHUNK_SECONDS (default 1200),
each request under a wall-clock deadline with a bounded retry and backoff. The result is written
in the exact formats the local path writes (the same mlx-whisper writers, vendored), so the
local diarizer and everything after it can't tell the difference.

  asr_cloud.py decide <audio> --outdir DIR [--cloud|--local] [--work|--personal]
      prints `local` or `cloud` (exit 0), or exits 4 with the reason the cloud can't be used
  asr_cloud.py transcribe <audio> --outdir DIR --name BASE [--lang en] [--format all]
                          [--initial-prompt TERMS] [--work|--personal]
  asr_cloud.py status [--json]
      the settings and whether a key is present (count-only, never the key)

Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

_LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(_LIB))
sys.path.insert(0, str(_LIB / "vendor"))

MODES = ("off", "fallback", "always")
REFUSED = 4                     # decide/transcribe exit code: cloud not allowed or not possible
# record --app writes `description=whosaid:app=<bundle id or name>`, record --browser writes
# `whosaid:app=browser:<host>`. Any of them naming Teams is a work recording, always.
APP_TAG = "whosaid:app="


def is_teams(app: str) -> bool:
    return "teams" in app.lower()


def log(msg: str) -> None:
    print(f"asr_cloud: {msg}", file=sys.stderr, flush=True)


class Refused(Exception):
    """The cloud must not or can't be used; the message says why and how to change it.
    `code` is the exit status: 4, or 2 for "only MLX could run and this isn't a Mac" (the
    status the launcher's Mac-only check has always used, #313)."""

    def __init__(self, msg: str, code: int = REFUSED):
        super().__init__(msg)
        self.code = code


# ---- settings -------------------------------------------------------------------------------

def _workspace_cfg(outdir: str | None) -> dict:
    """The [transcribe] table of the workspace the output lands in ({} when none)."""
    if not outdir:
        return {}
    try:
        import wsconfig
        ws = wsconfig.find_workspace(Path(outdir).resolve())
        if ws is None:
            return {}
        return dict(wsconfig.load_config(ws).get("transcribe") or {})
    except Exception as err:  # noqa: BLE001  a broken whosaid.toml must not turn the cloud ON
        log(f"could not read whosaid.toml [transcribe] ({type(err).__name__}); using defaults")
        return {}


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() in ("1", "true", "yes", "on", "allow")


@dataclass
class Settings:
    mode: str = "off"
    mode_from: str = "default"
    work_allowed: bool = False
    work_from: str = "default"
    recordings: str = ""          # whosaid.toml [transcribe] recordings: personal | work | ""
    provider: str = "deepgram"


def settings(outdir: str | None, cloud_flag: str | None = None) -> Settings:
    """Run flag > environment > workspace whosaid.toml > default (off)."""
    tcfg = _workspace_cfg(outdir)
    s = Settings()
    env_mode = os.environ.get("WHOSAID_CLOUD_ASR", "").strip().lower()
    if cloud_flag:
        s.mode, s.mode_from = cloud_flag, "flag"
    elif env_mode:
        if env_mode not in MODES:
            raise Refused(f"WHOSAID_CLOUD_ASR={env_mode!r} is not one of {', '.join(MODES)}")
        s.mode, s.mode_from = env_mode, "WHOSAID_CLOUD_ASR"
    elif "cloud" in tcfg:
        ws_mode = str(tcfg["cloud"]).strip().lower()
        if ws_mode not in MODES:
            raise Refused(f"whosaid.toml [transcribe] cloud = {ws_mode!r} is not one of {', '.join(MODES)}")
        s.mode, s.mode_from = ws_mode, "whosaid.toml"
    env_work = os.environ.get("WHOSAID_CLOUD_ASR_WORK", "").strip().lower()
    if env_work:
        if env_work not in ("allow", "deny"):
            raise Refused(f"WHOSAID_CLOUD_ASR_WORK={env_work!r} must be allow or deny")
        s.work_allowed, s.work_from = env_work == "allow", "WHOSAID_CLOUD_ASR_WORK"
    elif "cloud_work" in tcfg:
        s.work_allowed, s.work_from = _truthy(tcfg["cloud_work"]), "whosaid.toml"
    s.recordings = str(tcfg.get("recordings", "")).strip().lower()
    if s.recordings not in ("", "personal", "work"):
        raise Refused(f"whosaid.toml [transcribe] recordings = {s.recordings!r} must be personal or work")
    s.provider = os.environ.get("WHOSAID_CLOUD_ASR_PROVIDER", "deepgram").strip().lower() or "deepgram"
    return s


def local_asr_can_run() -> tuple[bool, str]:
    """MLX needs a Mac with Apple Silicon. WHOSAID_LOCAL_ASR=off says a Mac can't spare it."""
    if os.environ.get("WHOSAID_LOCAL_ASR", "").strip().lower() in ("0", "off", "no", "false"):
        return False, "WHOSAID_LOCAL_ASR=off"
    if platform.system() != "Darwin":
        return False, f"MLX runs only on a Mac; this is {platform.system()}"
    if platform.machine() == "arm64":
        return True, "Mac with Apple Silicon"
    try:  # a Python under Rosetta reports x86_64 on an Apple Silicon Mac
        out = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        if out == "1":
            return True, "Mac with Apple Silicon"
    except (OSError, subprocess.SubprocessError):
        pass
    return False, "MLX needs Apple Silicon; this Mac is Intel"


def recorded_app(audio: str) -> str:
    """The app `whosaid record --app` tagged into the file, lowercased ('' when untagged)."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=description",
                              "-of", "default=nw=1:nk=1", audio],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in out.splitlines():
        line = line.strip()
        if line.startswith(APP_TAG):
            return line[len(APP_TAG):].strip().lower()
    return ""


def recording_kind(audio: str, s: Settings, kind_flag: str | None) -> tuple[str, str]:
    """('work'|'personal', why). Fail closed: unmarked is work; --work and Teams always win."""
    app = recorded_app(audio)
    if is_teams(app):
        return "work", f"a Teams recording ({app})"
    if kind_flag == "work":
        return "work", "--work"
    if kind_flag == "personal":
        return "personal", "--personal"
    if s.recordings == "work":
        return "work", "whosaid.toml [transcribe] recordings = \"work\""
    if s.recordings == "personal":
        return "personal", "whosaid.toml [transcribe] recordings = \"personal\""
    return "work", "not marked personal (pass --personal, or set [transcribe] recordings = \"personal\")"


def decide(audio: str, outdir: str | None, cloud_flag: str | None, kind_flag: str | None,
           env: dict | None = None) -> tuple[str, str]:
    """('local'|'cloud', why). Raises Refused when only the cloud could run and it may not."""
    s = settings(outdir, cloud_flag)
    can_local, local_why = local_asr_can_run()
    if s.mode == "off":
        if not can_local:
            off_mac = platform.system() != "Darwin"
            head = ("whosaid transcribe needs MLX speech-to-text, which runs only on a Mac (Apple "
                    "Silicon)" if off_mac else f"local speech-to-text can't run here ({local_why})")
            raise Refused(f"{head}, and cloud speech-to-text is off ({s.mode_from}). To send "
                          "personal recordings to the cloud, set WHOSAID_CLOUD_ASR=fallback and "
                          "DEEPGRAM_API_KEY (see: whosaid help cloud)", code=2 if off_mac else REFUSED)
        return "local", f"cloud speech-to-text is off ({s.mode_from})"
    if s.mode == "fallback" and can_local:
        return "local", f"local MLX can run ({local_why}); fallback uses the cloud only where it can't"
    kind, kind_why = recording_kind(audio, s, kind_flag)
    if kind == "work" and not s.work_allowed:
        if can_local:
            return "local", f"work recording ({kind_why}) stays local"
        raise Refused(f"{audio}: a work recording ({kind_why}) never goes to the cloud unless "
                      "WHOSAID_CLOUD_ASR_WORK=allow (or [transcribe] cloud_work = true); "
                      f"local speech-to-text can't run here ({local_why})")
    backend = make_backend(s.provider)
    if not backend.key_present():
        if can_local:
            return "local", f"{backend.key_env} is not set"
        raise Refused(f"cloud speech-to-text is on but {backend.key_env} is not set "
                      f"(local can't run here: {local_why})")
    why = (f"cloud {s.mode} ({s.mode_from}); " + ("" if s.mode == "always" else f"{local_why}; ")
           + f"{kind} recording ({kind_why})")
    return "cloud", why


# ---- provider interface ---------------------------------------------------------------------

class Backend:
    """One cloud speech-to-text provider. transcribe_chunk returns whisper-style segments."""
    name = "?"
    key_env = "?"
    host_note = ""

    def key_present(self) -> bool:
        return bool(os.environ.get(self.key_env, "").strip())

    def transcribe_chunk(self, path: Path, lang: str, terms: list[str], timeout: float) -> dict:
        raise NotImplementedError


class HTTPError(Exception):
    def __init__(self, status: int, detail: str, retry_after: float | None = None):
        super().__init__(f"HTTP {status}: {detail}")
        self.status, self.detail, self.retry_after = status, detail, retry_after


def _err_detail(body: bytes) -> str:
    try:
        j = json.loads(body.decode("utf-8", "replace"))
        d = j.get("err_msg") or j.get("message") or j.get("error") or j.get("reason") or ""
        return str(d)[:300]
    except (ValueError, AttributeError):
        return body.decode("utf-8", "replace")[:300]


def _allowed_base(url: str) -> str:
    """Only Deepgram's US host, or a loopback stand-in (tests). Anything else is refused."""
    u = urllib.parse.urlparse(url)
    host = (u.hostname or "").lower()
    if u.scheme == "https" and (host == "api.us.deepgram.com"):
        return url.rstrip("/")
    if u.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return url.rstrip("/")
    raise Refused(f"WHOSAID_CLOUD_ASR_URL={url!r}: only https://api.us.deepgram.com (US-only) "
                  "or a loopback test server is allowed")


class DeepgramBackend(Backend):
    name = "deepgram"
    key_env = "DEEPGRAM_API_KEY"
    host_note = "api.us.deepgram.com, US-only processing, zero retention (mip_opt_out=true)"

    def __init__(self):
        self.base = _allowed_base(os.environ.get("WHOSAID_CLOUD_ASR_URL", "https://api.us.deepgram.com"))
        self.model = os.environ.get("WHOSAID_CLOUD_ASR_MODEL", "nova-3").strip() or "nova-3"

    def url(self, lang: str, terms: list[str]) -> str:
        q = [("model", self.model), ("smart_format", "true"), ("punctuate", "true"),
             ("utterances", "true"), ("mip_opt_out", "true")]
        if lang and lang != "auto":
            q.append(("language", lang))
        else:
            q.append(("detect_language", "true"))
        q += [("keyterm", t) for t in terms[:100]]
        return f"{self.base}/v1/listen?{urllib.parse.urlencode(q)}"

    def transcribe_chunk(self, path: Path, lang: str, terms: list[str], timeout: float) -> dict:
        data = path.read_bytes()
        req = urllib.request.Request(self.url(lang, terms), data=data, method="POST")
        req.add_header("Authorization", "Token " + os.environ[self.key_env].strip())
        req.add_header("Content-Type", "audio/flac")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            ra = e.headers.get("Retry-After") if e.headers else None
            try:
                ra_s = float(ra) if ra else None
            except ValueError:
                ra_s = None
            raise HTTPError(e.code, _err_detail(e.read() or b""), ra_s) from None
        return self.to_whisper(json.loads(body.decode("utf-8")))

    @staticmethod
    def to_whisper(j: dict) -> dict:
        """Deepgram /v1/listen JSON -> {'language', 'segments'} in mlx-whisper's shape."""
        results = j.get("results") or {}
        chan = (results.get("channels") or [{}])[0]
        lang = chan.get("detected_language") or ""
        utts = results.get("utterances")
        if utts is None:  # no utterances: one segment per sentence-ending word or 0.8 s gap
            words = ((chan.get("alternatives") or [{}])[0].get("words")) or []
            utts, cur = [], []
            for w in words:
                if cur and w["start"] - cur[-1]["end"] > 0.8:
                    utts.append(cur); cur = []
                cur.append(w)
                if str(w.get("punctuated_word", "")).endswith((".", "?", "!")):
                    utts.append(cur); cur = []
            if cur:
                utts.append(cur)
            utts = [{"start": u[0]["start"], "end": u[-1]["end"],
                     "transcript": " ".join(x.get("punctuated_word") or x["word"] for x in u),
                     "words": u} for u in utts]
        segs = []
        for u in utts:
            text = str(u.get("transcript", "")).strip()
            if not text:
                continue
            words = [{"word": " " + str(w.get("punctuated_word") or w.get("word", "")),
                      "start": float(w["start"]), "end": float(w["end"]),
                      "probability": float(w.get("confidence", 0.0))}
                     for w in (u.get("words") or [])]
            segs.append({"start": float(u["start"]), "end": float(u["end"]),
                         "text": " " + text, "words": words})
        return {"language": lang, "segments": segs}


BACKENDS = {"deepgram": DeepgramBackend}


def make_backend(name: str) -> Backend:
    cls = BACKENDS.get(name)
    if cls is None:
        raise Refused(f"WHOSAID_CLOUD_ASR_PROVIDER={name!r}: known providers are {', '.join(BACKENDS)}")
    return cls()


# ---- one call: wall-clock deadline + bounded retry ------------------------------------------

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        raise Refused(f"{name} must be a number") from None


def call_with_retry(fn, *, deadline_s: float, attempts: int, backoff_s: float, what: str):
    """Run fn(timeout) in a worker thread under a wall-clock deadline per attempt. Retries
    timeouts, network errors, 408, 429 and 5xx, `attempts` times in all, sleeping backoff_s *
    2**n (+ jitter, or the server's Retry-After up to 60 s). Other HTTP errors fail at once."""
    last: Exception | None = None
    for n in range(attempts):
        box: dict = {}

        def run():
            try:
                box["ok"] = fn(deadline_s)
            except BaseException as e:  # noqa: BLE001  re-raised in the caller's thread
                box["err"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(deadline_s)
        if t.is_alive():
            last = TimeoutError(f"{what}: no answer within {deadline_s:g} s")
        elif "err" in box:
            last = box["err"]
        else:
            return box["ok"]
        retry_after = None
        if isinstance(last, HTTPError):
            if not (last.status in (408, 429) or last.status >= 500):
                raise last
            retry_after = last.retry_after
        elif not isinstance(last, (TimeoutError, urllib.error.URLError, OSError, ConnectionError)):
            raise last
        if n + 1 < attempts:
            wait = min(retry_after, 60.0) if retry_after else backoff_s * (2 ** n) + random.uniform(0, backoff_s / 2)
            log(f"{what}: {last}; retry {n + 2}/{attempts} in {wait:.1f} s")
            time.sleep(wait)
    raise last if last else RuntimeError(what)


def explain(err: Exception, backend: Backend) -> str:
    if isinstance(err, HTTPError):
        if err.status in (401, 403):
            return f"{backend.name} refused the key (HTTP {err.status}): check {backend.key_env}. {err.detail}"
        if err.status == 402:
            return f"{backend.name} says the account is out of credit (HTTP 402). {err.detail}"
        if err.status == 413:
            return f"{backend.name} says a chunk is too large (HTTP 413): lower WHOSAID_CLOUD_ASR_CHUNK_SECONDS. {err.detail}"
        if err.status == 504:
            return (f"{backend.name} timed out on a chunk (HTTP 504, its 10-minute processing limit): "
                    f"lower WHOSAID_CLOUD_ASR_CHUNK_SECONDS. {err.detail}")
        return f"{backend.name} answered HTTP {err.status}. {err.detail}"
    if isinstance(err, TimeoutError):
        return f"{err} (WHOSAID_CLOUD_ASR_TIMEOUT sets the deadline)"
    return f"{type(err).__name__}: {err}"


# ---- audio: duration, chunks ----------------------------------------------------------------

def duration(audio: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", audio], capture_output=True, text=True, timeout=60)
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise Refused(f"{audio}: ffprobe can't read a duration ({out.stderr.strip()[:200]})") from None


def make_chunk(audio: str, start: float, length: float, dest: Path) -> None:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}",
                        "-t", f"{length:.3f}", "-i", audio, "-vn", "-ac", "1", "-ar", "16000",
                        "-c:a", "flac", str(dest)], capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not dest.is_file():
        raise Refused(f"ffmpeg could not cut {audio} at {start:.0f} s: {r.stderr.strip()[:300]}")


def chunk_plan(total: float, chunk_s: float) -> list[tuple[float, float]]:
    if total <= 0:
        return []
    n = max(1, int(-(-total // chunk_s)))
    return [(i * chunk_s, min(chunk_s, total - i * chunk_s)) for i in range(n)]


# ---- result + writers -----------------------------------------------------------------------

def to_result(chunks: list[tuple[float, dict]], lang: str) -> dict:
    """Join chunk results (each with its start offset) into one mlx-whisper result dict."""
    segments, language = [], ""
    for offset, part in chunks:
        language = language or part.get("language") or ""
        for s in part["segments"]:
            seg = {
                "id": len(segments), "seek": 0,
                "start": round(s["start"] + offset, 3), "end": round(s["end"] + offset, 3),
                "text": s["text"], "tokens": [], "temperature": 0.0, "avg_logprob": 0.0,
                "compression_ratio": 0.0, "no_speech_prob": 0.0,
                "words": [{"word": w["word"], "start": round(w["start"] + offset, 3),
                           "end": round(w["end"] + offset, 3), "probability": w["probability"]}
                          for w in s["words"]],
            }
            segments.append(seg)
    text = "".join(s["text"] for s in segments)
    return {"text": text, "segments": segments,
            "language": language or (lang if lang and lang != "auto" else "")}


def write_outputs(result: dict, outdir: str, base: str, fmt: str) -> None:
    from mlx_whisper_writers.writers import get_writer  # vendored, same as the local path
    os.makedirs(outdir, exist_ok=True)
    opts = {"highlight_words": False, "max_line_width": None, "max_line_count": None,
            "max_words_per_line": None}
    get_writer(fmt, outdir)(result, base, opts)


def vocabulary_terms(prompt: str) -> list[str]:
    """--initial-prompt carries the workspace vocabulary as 'a, b, c'; Nova-3 takes keyterms."""
    return [t.strip() for t in (prompt or "").split(",") if t.strip()]


def transcribe(a: argparse.Namespace) -> int:
    if not os.path.isfile(a.audio):
        log(f"file not found: {a.audio}")
        return 1
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            log(f"{tool} not found; cloud speech-to-text needs ffmpeg and ffprobe to cut the audio")
            return 1
    backend: Backend | None = None
    try:
        where, why = decide(a.audio, a.outdir, "always" if a.cloud else None, a.kind)
        if where != "cloud":
            log(f"not sending {a.audio} to the cloud: {why}")
            return REFUSED
        s = settings(a.outdir, "always" if a.cloud else None)
        backend = make_backend(s.provider)
        chunk_s = _env_float("WHOSAID_CLOUD_ASR_CHUNK_SECONDS", 1200.0)
        deadline_s = _env_float("WHOSAID_CLOUD_ASR_TIMEOUT", 660.0)
        attempts = int(_env_float("WHOSAID_CLOUD_ASR_RETRIES", 3.0))
        backoff_s = _env_float("WHOSAID_CLOUD_ASR_BACKOFF", 2.0)
        max_bytes = int(_env_float("WHOSAID_CLOUD_ASR_MAX_BYTES", 1_900_000_000))
        if not (1 <= chunk_s <= 3600):
            raise Refused("WHOSAID_CLOUD_ASR_CHUNK_SECONDS must be between 1 and 3600")
        if deadline_s <= 0 or attempts < 1 or attempts > 10 or backoff_s < 0:
            raise Refused("WHOSAID_CLOUD_ASR_TIMEOUT must be > 0, WHOSAID_CLOUD_ASR_RETRIES 1 to 10, "
                          "WHOSAID_CLOUD_ASR_BACKOFF >= 0")
        total = duration(a.audio)
        plan = chunk_plan(total, chunk_s)
        log(f"{why}")
        log(f"sending {a.audio} ({total:.0f} s) to {backend.name} ({backend.host_note}) "
            f"in {len(plan)} chunk(s) of 16 kHz mono FLAC")
        terms = vocabulary_terms(a.initial_prompt)
        parts: list[tuple[float, dict]] = []
        with tempfile.TemporaryDirectory(prefix="whosaid-cloud-") as td:
            for i, (start, length) in enumerate(plan):
                chunk = Path(td) / f"chunk{i:03d}.flac"
                make_chunk(a.audio, start, length, chunk)
                size = chunk.stat().st_size
                if size > max_bytes:
                    raise Refused(f"chunk {i + 1} is {size} bytes, over the {max_bytes}-byte upload "
                                  "limit: lower WHOSAID_CLOUD_ASR_CHUNK_SECONDS")
                what = f"chunk {i + 1}/{len(plan)}"
                part = call_with_retry(
                    lambda t, c=chunk: backend.transcribe_chunk(c, a.lang, terms, t),
                    deadline_s=deadline_s, attempts=attempts, backoff_s=backoff_s, what=what)
                parts.append((start, part))
                chunk.unlink(missing_ok=True)
        result = to_result(parts, a.lang)
        base = a.name or os.path.splitext(os.path.basename(a.audio))[0]
        write_outputs(result, a.outdir, base, a.format)
    except Refused as e:
        log(str(e))
        return e.code
    except Exception as e:  # noqa: BLE001  one clear line, never the key
        log("cloud speech-to-text failed: " + (explain(e, backend) if backend else str(e)))
        return 1
    log(f"OK provider={backend.name} lang={result.get('language')} chars={len(result['text'])} "
        f"chunks={len(plan)} -> {a.outdir}/{base}.*")
    return 0


def status(as_json: bool, outdir: str | None, doctor: bool = False) -> int:
    try:
        s = settings(outdir)
        backend = make_backend(s.provider)
    except Refused as e:
        log(str(e))
        return REFUSED
    can_local, local_why = local_asr_can_run()
    info = {"mode": s.mode, "mode_from": s.mode_from, "work_allowed": s.work_allowed,
            "work_from": s.work_from, "recordings": s.recordings or "unmarked (counts as work)",
            "provider": backend.name, "host": backend.host_note, "key_env": backend.key_env,
            "key_present": backend.key_present(), "local_can_run": can_local, "local": local_why}
    if doctor:  # one `whosaid doctor` line
        if s.mode == "off":
            print("✓ cloud speech-to-text: off (the default; whosaid help cloud)")
        else:
            mark = "✓" if info["key_present"] else "✗"
            print(f"{mark} cloud speech-to-text: {s.mode} ({s.mode_from}), {backend.name}, "
                  f"{backend.key_env} {'set' if info['key_present'] else 'not set'}, work recordings "
                  f"{'allowed (' + s.work_from + ')' if s.work_allowed else 'stay local'}")
    elif as_json:
        print(json.dumps(info, indent=2))
    else:
        for k, v in info.items():
            print(f"{k:13} {v}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Opt-in cloud speech-to-text (off by default).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def kind_args(p):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--work", dest="kind", action="store_const", const="work")
        g.add_argument("--personal", dest="kind", action="store_const", const="personal")
        p.set_defaults(kind=None)

    d = sub.add_parser("decide")
    d.add_argument("audio")
    d.add_argument("--outdir")
    g = d.add_mutually_exclusive_group()
    g.add_argument("--cloud", dest="flag", action="store_const", const="always")
    g.add_argument("--local", dest="flag", action="store_const", const="off")
    kind_args(d)

    t = sub.add_parser("transcribe")
    t.add_argument("audio")
    t.add_argument("--outdir", default=".")
    t.add_argument("--name", default=None)
    t.add_argument("--lang", default="en")
    t.add_argument("--format", default="all", choices=["txt", "srt", "vtt", "tsv", "json", "all"])
    t.add_argument("--initial-prompt", default="")
    t.add_argument("--model", default=None, help="ignored (the local Whisper model); see WHOSAID_CLOUD_ASR_MODEL")
    t.add_argument("--cloud", action="store_true", help="this run may use the cloud (like always)")
    kind_args(t)

    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    st.add_argument("--doctor", action="store_true", help=argparse.SUPPRESS)
    st.add_argument("--outdir")

    a = ap.parse_args(argv)
    if a.cmd == "decide":
        try:
            where, why = decide(a.audio, a.outdir, a.flag, a.kind)
        except Refused as e:
            log(str(e))
            return e.code
        log(f"speech-to-text: {where} ({why})")
        print(where)
        return 0
    if a.cmd == "transcribe":
        return transcribe(a)
    return status(a.json, a.outdir, a.doctor)


if __name__ == "__main__":
    raise SystemExit(main())
