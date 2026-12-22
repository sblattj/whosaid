#!/usr/bin/env python3
"""Cloud speech-to-text (lib/asr_cloud.py) through the real `whosaid transcribe` entry point.

A loopback HTTP server stands in for Deepgram; no request ever leaves the machine and no real
recording is used (the clips are sine tones made here with ffmpeg). A stub `uv` first on PATH
records any attempt to start the local MLX path and fails, so a test can tell "went local"
from "went to the cloud" without loading a model. HOME and XDG_CONFIG_HOME point at temp dirs.

Run: uv run python test/asr_cloud_test.py
"""
from __future__ import annotations

import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import importlib.util
import io
import json
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
WHOSAID = ROOT / "whosaid"
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "lib" / "vendor"))

FAKE_KEY = "fake-key-0123456789abcdef-never-real"
TEAMS = "com.microsoft.teams2"
TEAMS_WEB = "browser:teams.microsoft.com"

# A Deepgram /v1/listen answer with two utterances (the shape its docs show).
DG_ANSWER = {
    "metadata": {"request_id": "test"},
    "results": {
        "channels": [{"detected_language": "en", "alternatives": [{"transcript": "Hello there. How are you?"}]}],
        "utterances": [
            {"start": 0.1, "end": 0.9, "transcript": "Hello there.", "confidence": 0.9, "channel": 0,
             "words": [{"word": "hello", "start": 0.1, "end": 0.4, "confidence": 0.98, "punctuated_word": "Hello"},
                       {"word": "there", "start": 0.45, "end": 0.9, "confidence": 0.97, "punctuated_word": "there."}]},
            {"start": 1.2, "end": 1.9, "transcript": "How are you?", "confidence": 0.9, "channel": 0,
             "words": [{"word": "how", "start": 1.2, "end": 1.4, "confidence": 0.99, "punctuated_word": "How"},
                       {"word": "are", "start": 1.4, "end": 1.6, "confidence": 0.95, "punctuated_word": "are"},
                       {"word": "you", "start": 1.6, "end": 1.9, "confidence": 0.96, "punctuated_word": "you?"}]},
        ],
    },
}


def expected_result(offset: float = 0.0, first_id: int = 0) -> list[dict]:
    """The mlx-whisper-shaped segments the local path would write for DG_ANSWER (by hand)."""
    def w(word, s, e, p):
        return {"word": word, "start": round(s + offset, 3), "end": round(e + offset, 3), "probability": p}
    base = dict(seek=0, tokens=[], temperature=0.0, avg_logprob=0.0, compression_ratio=0.0, no_speech_prob=0.0)
    return [
        dict(id=first_id, start=round(0.1 + offset, 3), end=round(0.9 + offset, 3), text=" Hello there.",
             words=[w(" Hello", 0.1, 0.4, 0.98), w(" there.", 0.45, 0.9, 0.97)], **base),
        dict(id=first_id + 1, start=round(1.2 + offset, 3), end=round(1.9 + offset, 3), text=" How are you?",
             words=[w(" How", 1.2, 1.4, 0.99), w(" are", 1.4, 1.6, 0.95), w(" you?", 1.6, 1.9, 0.96)], **base),
    ]


class FakeDeepgram:
    """Loopback stand-in. `plan` is a list of (status, body, sleep_s) answers, the last repeated."""

    def __init__(self, plan=None):
        self.plan = plan or [(200, DG_ANSWER, 0.0)]
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                outer.requests.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                       "ctype": self.headers.get("Content-Type"), "bytes": len(body),
                                       "flac": body[:4] == b"fLaC"})
                status, answer, sleep_s = outer.plan[min(len(outer.requests) - 1, len(outer.plan) - 1)]
                if sleep_s:
                    time.sleep(sleep_s)
                data = json.dumps(answer).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def tone(path: Path, seconds: float = 2.0, app: str | None = None) -> Path:
    meta = ["-metadata", f"description=whosaid:app={app}"] if app else []
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=f=440:d={seconds}", *meta, "-c:a", "aac", str(path)], check=True)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.d = Path(self.td.name)
        (self.d / "home").mkdir()
        (self.d / "cfg").mkdir()
        self.stub = self.d / "stub"
        self.stub.mkdir()
        self.uv_log = self.d / "uv-calls.txt"
        # stub uv: records the call; `uv run ... transcribe_mlx.py` (local MLX) fails at once
        (self.stub / "uv").write_text(
            "#!/bin/sh\n"
            f"echo \"$*\" >> '{self.uv_log}'\n"
            "case \"$*\" in *transcribe_mlx.py*) echo 'stub uv: local MLX path started' >&2; exit 97 ;; esac\n"
            f"exec '{sys.executable}' -c 'import sys; sys.exit(98)'\n")
        (self.stub / "uv").chmod(0o755)
        self.server = FakeDeepgram()
        self.out = self.d / "out"
        self.out.mkdir()
        self.audio = tone(self.d / "clip.m4a")

    def tearDown(self):
        self.server.close()
        self.td.cleanup()

    def env(self, **kw) -> dict:
        e = {k: v for k, v in os.environ.items()
             if not k.startswith(("WHOSAID_", "DEEPGRAM_")) and k not in ("HOME", "XDG_CONFIG_HOME")}
        e.update(HOME=str(self.d / "home"), XDG_CONFIG_HOME=str(self.d / "cfg"),
                 PATH=f"{self.stub}:{os.environ.get('PATH', '')}", WHOSAID_PYTHON=sys.executable,
                 WHOSAID_CLOUD_ASR_URL=self.server.url, WHOSAID_CLOUD_ASR_BACKOFF="0")
        e.update({k: v for k, v in kw.items() if v is not None})
        return e

    def run_whosaid(self, *args, timeout=120, **env) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(WHOSAID), "transcribe", str(self.audio), "-o", str(self.out),
                               "--no-diarize", *args], env=self.env(**env), capture_output=True,
                              text=True, timeout=timeout)

    def local_started(self) -> bool:
        return self.uv_log.exists() and "transcribe_mlx.py" in self.uv_log.read_text()

    def assertNoKey(self, r):
        self.assertNotIn(FAKE_KEY, r.stdout + r.stderr, "the key must never be printed")


class CloudOn(Base):
    def test_cloud_writes_the_same_files_the_local_path_writes(self):
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 1)
        req = self.server.requests[0]
        self.assertTrue(req["path"].startswith("/v1/listen?"), req["path"])
        for q in ("model=nova-3", "mip_opt_out=true", "utterances=true", "language=en"):
            self.assertIn(q, req["path"])
        self.assertEqual(req["auth"], f"Token {FAKE_KEY}")
        self.assertTrue(req["flac"] and req["ctype"] == "audio/flac", req)
        self.assertFalse(self.local_started())
        self.assertNoKey(r)
        res = json.loads((self.out / "clip.json").read_text())
        self.assertEqual(res["segments"], expected_result())
        self.assertEqual(res["text"], " Hello there. How are you?")
        self.assertEqual(res["language"], "en")
        # every format, rendered by the same writer code the local path uses
        from mlx_whisper_writers.writers import get_writer
        ref = self.d / "ref"
        ref.mkdir()
        get_writer("all", str(ref))(res, "clip", {"highlight_words": False, "max_line_width": None,
                                                   "max_line_count": None, "max_words_per_line": None})
        for ext in ("txt", "srt", "vtt", "tsv", "json"):
            self.assertEqual((self.out / f"clip.{ext}").read_text(), (ref / f"clip.{ext}").read_text(), ext)
        self.assertEqual((self.out / "clip.txt").read_text(), "Hello there.\nHow are you?\n")
        self.assertIn("00:00:00,100 --> 00:00:00,900\nHello there.", (self.out / "clip.srt").read_text())

    def test_cloud_flag_on_one_run(self):
        r = self.run_whosaid("--cloud", "--personal", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 1)

    def test_fallback_uses_cloud_where_local_cannot_run(self):
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="fallback", WHOSAID_LOCAL_ASR="off",
                             DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 1)

    def test_workspace_toml_turns_it_on_and_marks_personal(self):
        (self.out / "whosaid.toml").write_text('[transcribe]\ncloud = "always"\nrecordings = "personal"\n')
        r = self.run_whosaid(DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 1)

    def test_work_recording_goes_up_only_with_the_work_switch(self):
        r = self.run_whosaid("--work", WHOSAID_CLOUD_ASR="always", WHOSAID_CLOUD_ASR_WORK="allow",
                             DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 1)

    def test_long_audio_goes_up_in_chunks_with_shifted_times(self):
        self.audio = tone(self.d / "long.m4a", seconds=6.5)
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", DEEPGRAM_API_KEY=FAKE_KEY,
                             WHOSAID_CLOUD_ASR_CHUNK_SECONDS="3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 3)
        segs = json.loads((self.out / "long.json").read_text())["segments"]
        self.assertEqual(segs, expected_result(0.0, 0) + expected_result(3.0, 2) + expected_result(6.0, 4))

    def test_a_server_error_is_retried_then_succeeds(self):
        self.server.plan = [(503, {"err_msg": "busy"}, 0.0), (200, DG_ANSWER, 0.0)]
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.server.requests), 2)
        self.assertIn("retry 2/3", r.stderr)


class NothingLeaves(Base):
    """Every case where no byte may go to the cloud."""

    def assertNothingSent(self, r):
        self.assertEqual(self.server.requests, [], r.stderr)
        self.assertNoKey(r)

    def test_off_by_default(self):
        r = self.run_whosaid("--personal", DEEPGRAM_API_KEY=FAKE_KEY, WHOSAID_LOCAL_ASR="off")
        self.assertNothingSent(r)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("WHOSAID_CLOUD_ASR", r.stderr, "the error says how to turn cloud on")

    def test_off_with_local_able_goes_local(self):
        r = self.run_whosaid("--personal", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)
        if platform.system() == "Darwin" and platform.machine() == "arm64":
            self.assertTrue(self.local_started(), r.stderr)

    def test_local_flag_beats_the_setting(self):
        r = self.run_whosaid("--local", "--personal", WHOSAID_CLOUD_ASR="always", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)

    def test_unmarked_recording_counts_as_work(self):
        r = self.run_whosaid(WHOSAID_CLOUD_ASR="always", WHOSAID_LOCAL_ASR="off", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("--personal", r.stderr)

    def test_work_flag_without_the_work_switch(self):
        r = self.run_whosaid("--work", WHOSAID_CLOUD_ASR="always", WHOSAID_LOCAL_ASR="off",
                             DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("WHOSAID_CLOUD_ASR_WORK", r.stderr)

    def test_teams_recording_is_work_even_marked_personal(self):
        self.audio = tone(self.d / "teams.m4a", app=TEAMS)
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", WHOSAID_LOCAL_ASR="off",
                             DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)
        self.assertIn("Teams", r.stderr)

    def test_teams_web_recording_is_work(self):
        self.audio = tone(self.d / "web.m4a", app=TEAMS_WEB)
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", WHOSAID_LOCAL_ASR="off",
                             DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)

    def test_workspace_marked_work_beats_nothing_but_the_switch(self):
        (self.out / "whosaid.toml").write_text('[transcribe]\ncloud = "always"\nrecordings = "work"\n')
        r = self.run_whosaid(WHOSAID_LOCAL_ASR="off", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)

    def test_fallback_where_local_can_run_stays_local(self):
        if not (platform.system() == "Darwin" and platform.machine() == "arm64"):
            self.skipTest("needs a Mac with Apple Silicon (unit test below covers it everywhere)")
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="fallback", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertNothingSent(r)
        self.assertTrue(self.local_started(), r.stderr)

    def test_no_key_is_a_clear_error(self):
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", WHOSAID_LOCAL_ASR="off")
        self.assertNothingSent(r)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertIn("DEEPGRAM_API_KEY is not set", r.stderr)

    def test_only_the_us_host_or_loopback(self):
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", WHOSAID_LOCAL_ASR="off",
                             DEEPGRAM_API_KEY=FAKE_KEY, WHOSAID_CLOUD_ASR_URL="https://api.deepgram.com")
        self.assertNothingSent(r)
        self.assertIn("US-only", r.stderr)

    def test_bad_key_fails_once_with_a_clear_error(self):
        self.server.plan = [(401, {"err_msg": "Invalid credentials."}, 0.0)]
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", DEEPGRAM_API_KEY=FAKE_KEY)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(len(self.server.requests), 1, "a 401 is not retried")
        self.assertIn("refused the key (HTTP 401)", r.stderr)
        self.assertNoKey(r)
        self.assertFalse((self.out / "clip.txt").exists())

    def test_a_hung_server_hits_the_deadline_and_the_retry_bound(self):
        self.server.plan = [(200, DG_ANSWER, 5.0)]
        t0 = time.monotonic()
        r = self.run_whosaid("--personal", WHOSAID_CLOUD_ASR="always", DEEPGRAM_API_KEY=FAKE_KEY,
                             WHOSAID_CLOUD_ASR_TIMEOUT="0.5", WHOSAID_CLOUD_ASR_RETRIES="2")
        took = time.monotonic() - t0
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(len(self.server.requests), 2)
        self.assertIn("no answer within 0.5 s", r.stderr)
        self.assertLess(took, 30)


class Decide(unittest.TestCase):
    """The policy in-process, with the platform patched, so every row runs on every machine."""

    def setUp(self):
        import asr_cloud
        self.m = asr_cloud
        self.td = tempfile.TemporaryDirectory()
        self.audio = tone(Path(self.td.name) / "c.m4a", seconds=0.5)
        self.env = patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                           if not k.startswith(("WHOSAID_", "DEEPGRAM_")) or k in no_real_teams.GUARD},
                              clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.td.cleanup()

    def on(self, system, machine):
        return patch.multiple(self.m.platform, system=lambda: system, machine=lambda: machine)

    def test_table(self):
        mac, linux = ("Darwin", "arm64"), ("Linux", "x86_64")
        os.environ["DEEPGRAM_API_KEY"] = FAKE_KEY
        rows = [  # (machine, mode, kind flag, work switch, expected)
            (mac, None, "personal", None, "local"),
            (mac, "fallback", "personal", None, "local"),      # Stephen's M5 Max: never cloud unless asked
            (mac, "always", "personal", None, "cloud"),
            (mac, "always", "work", None, "local"),             # work stays local where local runs
            (mac, "always", None, None, "local"),               # unmarked = work
            (linux, None, "personal", None, "refused"),         # off: says how to turn cloud on
            (linux, "fallback", "personal", None, "cloud"),
            (linux, "fallback", None, None, "refused"),
            (linux, "fallback", "work", "allow", "cloud"),
            (linux, "always", "work", "deny", "refused"),
        ]
        for machine, mode, kind, work, want in rows:
            with self.subTest(machine=machine, mode=mode, kind=kind, work=work):
                for k in ("WHOSAID_CLOUD_ASR", "WHOSAID_CLOUD_ASR_WORK"):
                    os.environ.pop(k, None)
                if mode:
                    os.environ["WHOSAID_CLOUD_ASR"] = mode
                if work:
                    os.environ["WHOSAID_CLOUD_ASR_WORK"] = work
                with self.on(*machine), patch.object(self.m.subprocess, "run", wraps=subprocess.run):
                    try:
                        got = self.m.decide(str(self.audio), self.td.name, None, kind)[0]
                    except self.m.Refused:
                        got = "refused"
                self.assertEqual(got, want)

    def test_intel_mac_cannot_run_local(self):
        with self.on("Darwin", "x86_64"), patch.object(self.m.subprocess, "run",
                                                         return_value=subprocess.CompletedProcess([], 0, "0\n", "")):
            self.assertFalse(self.m.local_asr_can_run()[0])

    def test_bad_setting_is_an_error_not_on(self):
        os.environ["WHOSAID_CLOUD_ASR"] = "yes"
        with self.assertRaises(self.m.Refused):
            self.m.settings(None)

    def test_status_never_prints_the_key(self):
        os.environ["DEEPGRAM_API_KEY"] = FAKE_KEY
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            self.assertEqual(self.m.status(True, None), 0)
        info = json.loads(buf.getvalue())
        self.assertTrue(info["key_present"])
        self.assertEqual(info["mode"], "off")
        self.assertNotIn(FAKE_KEY, buf.getvalue())


class SameWriters(unittest.TestCase):
    def test_vendored_writers_match_mlx_whisper(self):
        """Where mlx-whisper is installed (a Mac), its writers and the vendored copy render the
        same bytes for the same result."""
        if importlib.util.find_spec("mlx_whisper") is None:
            self.skipTest("mlx-whisper not installed here (Linux, or no Mac extras)")
        from mlx_whisper.writers import get_writer as upstream
        from mlx_whisper_writers.writers import get_writer as vendored
        res = {"text": " Hello there. How are you?", "segments": expected_result(), "language": "en"}
        opts = {"highlight_words": False, "max_line_width": None, "max_line_count": None, "max_words_per_line": None}
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            upstream("all", a)(res, "x", opts)
            vendored("all", b)(res, "x", opts)
            for ext in ("txt", "srt", "vtt", "tsv", "json"):
                self.assertEqual(Path(a, f"x.{ext}").read_bytes(), Path(b, f"x.{ext}").read_bytes(), ext)


class RecordTagsTheApp(unittest.TestCase):
    def test_record_app_tags_the_bundle_id_into_both_joins(self):
        src = WHOSAID.read_text()
        start = src.index("record_app_audio() {")
        body = src[start:src.index("\n}\n", start)]
        self.assertEqual(body.count('-metadata description="whosaid:app=$app"'), 2, "both ffmpeg joins tag the app")


class BrowserTagsTheSource(unittest.TestCase):
    def test_a_teams_tab_recording_is_tagged(self):
        import record_browser as rb
        tag = rb.source_tag("https://teams.microsoft.com/v2/?meetingjoin=true")
        self.assertEqual(tag, "whosaid:app=browser:teams.microsoft.com")
        cmd = rb.finalize_cmd("/t/c.webm", "/t/.c.m4a.part", no_mic=False, source=tag)
        self.assertIn(f"description={tag}", cmd)
        self.assertNotIn("description=", " ".join(rb.finalize_cmd("/t/c.webm", "/t/p", no_mic=True)))
        self.assertIsNone(rb.source_tag(""))


class McpGuard(unittest.TestCase):
    def setUp(self):
        try:
            import mcp_server
        except ImportError as err:
            self.skipTest(f"mcp not installed: {err}")
        self.mod = mcp_server
        self.tool = getattr(mcp_server.whosaid_transcribe, "fn", mcp_server.whosaid_transcribe)
        self.env = patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                           if not k.startswith(("WHOSAID_", "DEEPGRAM_")) or k in no_real_teams.GUARD},
                              clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_no_launcher_off_mac_says_mac_only(self):
        # the PyPI package has no launcher, so no cloud path either: plain Mac-only fix
        with tempfile.TemporaryDirectory() as d, patch.object(sys, "platform", "linux"), \
                patch.object(self.mod, "WHOSAID", Path(d) / "no-launcher"):
            os.environ["WHOSAID_CLOUD_ASR"] = "fallback"
            out = self.tool("/no/such.wav")
        self.assertIn("only on a Mac", out["error"])
        self.assertEqual(out["fix"], self.mod._MAC_ONLY_FIX)

    def test_with_a_launcher_off_mac_the_cli_decides(self):
        # with the launcher present the CLI applies the cloud and work-recording rules
        with tempfile.TemporaryDirectory() as d, patch.object(sys, "platform", "linux"):
            cli = Path(d) / "whosaid"
            cli.write_text("#!/bin/sh\nexit 0\n")
            cli.chmod(0o755)
            with patch.object(self.mod, "WHOSAID", cli):
                out = self.tool("/no/such.wav")
        self.assertIn("audio file not found", out["error"])

    def test_cli_mac_only_line_names_the_cloud_setting(self):
        self.assertIn("WHOSAID_CLOUD_ASR=fallback", self.mod._MAC_ONLY_CLI_FIX)
        self.assertIn("whosaid help cloud", self.mod._MAC_ONLY_CLI_FIX)


if __name__ == "__main__":
    unittest.main()
