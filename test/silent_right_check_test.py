#!/usr/bin/env python3
"""
Offline test for the silent-right check (`record --browser`): a stereo capture of
a call whose right channel (the call mix) is digital silence logs
"CHECK FAILED silent-right", keeps the file, and autorecord's state, status and
the app headline report it. Synthetic tones from ffmpeg lavfi only; nothing is
played.

Run: python3 test/silent_right_check_test.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import app_state  # noqa: E402
import autorecord as ar  # noqa: E402
import record_browser as rb  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


# ---- verdict logic, with a stub level meter ----
check(rb.silent_right_check("x", False, 60.0, peak=lambda p, c: -120.0) == ("skip", None), "no call seen: not judged")
check(rb.silent_right_check("x", True, 2.0, peak=lambda p, c: -120.0) == ("skip", None), "a 2 s capture: not judged")
check(rb.silent_right_check("x", True, 60.0, peak=lambda p, c: None) == ("skip", None), "no level: not judged")
check(rb.silent_right_check("x", True, 60.0, peak=lambda p, c: -91.0) == ("fail", -91.0), "-91 dB right: fail")
check(rb.silent_right_check("x", True, 60.0, peak=lambda p, c: -200.0)[0] == "fail", "digital silence (far below -91 dB): fail")
check(rb.silent_right_check("x", True, 60.0, peak=lambda p, c: -35.0) == ("pass", -35.0), "-35 dB right: pass")
seen = []
rb.silent_right_check("x", True, 60.0, peak=lambda p, c: seen.append(c) or -35.0)
check(seen == [1], f"the right channel (index 1) is measured: {seen}")
check(rb.SILENT_RIGHT_MARK in rb.silent_right_line("/tmp/a.m4a", -91.0)
      and ar.SILENT_RIGHT.search(rb.silent_right_line("/tmp/a.m4a", -91.0)),
      "autorecord recognises the line record_browser prints")

# ---- real files: level meter and finalize ----
if shutil.which("ffmpeg") and shutil.which("ffprobe"):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        d = Path(d)

        def stereo(name: str, right: str) -> Path:
            """6 s webm/opus: left a 440 Hz tone, right `right` (a lavfi source)."""
            out = d / name
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                            "-f", "lavfi", "-i", right, "-filter_complex", "[0:a][1:a]amerge=inputs=2[a]",
                            "-map", "[a]", "-ac", "2", "-c:a", "libopus", "-t", "6", str(out)], check=True)
            return out

        silent = stereo("silent.webm", "anullsrc=r=48000:cl=mono:d=6")
        tone = stereo("tone.webm", "sine=frequency=660:duration=6")
        l_db, r_db = rb.channel_peak_db(str(silent), 0), rb.channel_peak_db(str(silent), 1)
        print(f"silent-right fixture: left {l_db} dB, right {r_db} dB")
        check(l_db is not None and l_db > -30, f"left tone is loud: {l_db}")
        check(r_db is not None and r_db <= rb.SILENT_RIGHT_DB, f"right is digital silence: {r_db}")
        t_db = rb.channel_peak_db(str(tone), 1)
        check(t_db is not None and t_db > -30, f"right tone is loud: {t_db}")
        check(rb.channel_peak_db(str(d / "missing.webm"), 1) is None, "a missing file has no level")

        def run_finalize(webm: Path, out: Path, in_call: bool, no_mic: bool = False) -> tuple[int, str]:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = rb.finalize(str(webm), str(out), no_mic, 6.0, None, in_call=in_call)
            return rc, err.getvalue()

        rc, err = run_finalize(silent, d / "out" / "silent.m4a", True)
        check(rc == rb.EXIT_OK and (d / "out" / "silent.m4a").exists(), f"silent right: file kept, exit 0: {rc}")
        check(rb.SILENT_RIGHT_MARK in err and "silent.m4a" in err, f"silent right during a call: CHECK FAILED: {err}")
        rc, err = run_finalize(tone, d / "out" / "tone.m4a", True)
        check(rc == rb.EXIT_OK and rb.SILENT_RIGHT_MARK not in err and "check passed" in err,
              f"call audio on the right: check passes: {err}")
        rc, err = run_finalize(silent, d / "out" / "nocall.m4a", False)
        check(rb.SILENT_RIGHT_MARK not in err and "check passed" not in err, f"no call seen: no verdict: {err}")
        rc, err = run_finalize(silent, d / "out" / "mono.m4a", True, no_mic=True)
        check(rb.SILENT_RIGHT_MARK not in err, f"--no-mic (mono, no right channel): no verdict: {err}")
else:
    print("SKIP: ffmpeg/ffprobe not found (level meter, finalize)")

# ---- autorecord: the loop records the failed check against the saved file ----
with tempfile.TemporaryDirectory(dir="/tmp") as d:
    d = Path(d)
    rec = d / "rec"
    fake = d / "whosaid"
    # Call 1: the check fails. Call 2: a clean save clears it.
    fake.write_text(f"""#!/bin/bash
n=$(( $(cat {d}/n 2>/dev/null || echo 0) + 1 )); echo $n > {d}/n
echo "record-browser: recording (L=mic, R=tab audio)" >&2
if [[ $n == 1 ]]; then
  echo "record-browser: {rb.SILENT_RIGHT_MARK}: the right channel (call audio) of {rec}/a.m4a is digital silence" >&2
fi
echo "{rec}/$n.m4a"; exit 0
""")
    fake.chmod(0o755)
    env = dict(os.environ, HOME=str(d / "home"), WHOSAID_AUTORECORD_MAX_LOOPS="1",
               WHOSAID_AUTORECORD_DELAY_SCALE="0.001")
    run = [sys.executable, str(ROOT / "lib" / "autorecord.py"), "run", "--browser",
           "--into", str(rec), "--whosaid", str(fake)]
    r = subprocess.run(run, capture_output=True, text=True, timeout=60, env=env)
    sj = json.loads((rec / ar.STATE_NAME).read_text())
    check(r.returncode == 0 and (sj.get("last_check") or {}).get("kind") == "silent-right"
          and sj["last_check"]["path"] == f"{rec}/1.m4a" and sj["last_saved"]["path"] == f"{rec}/1.m4a",
          f"state names the file whose check failed: {sj.get('last_check')} {r.stderr}")
    check(rb.SILENT_RIGHT_MARK in (rec / ar.LOG_NAME).read_text(), "the CHECK FAILED line is in the autorecord log")
    # The app headline (compose) warns while that file is the last one saved.
    idle_w, no_live = {"state": "idle"}, {"ok": False}
    got = app_state.compose({**sj, "state": "waiting"}, idle_w, no_live)
    check(got["state"] == "warn" and "right channel silent" in got["headline"], f"app headline warns: {got}")
    # The log fallback (an older loop with no state file) reads it the same way.
    lines = (rec / ar.LOG_NAME).read_text().splitlines()
    fb = ar.state_from_log(lines)
    check((fb.get("last_check") or {}).get("path") == f"{rec}/1.m4a", f"log fallback sees the failed check: {fb}")
    r = subprocess.run(run, capture_output=True, text=True, timeout=60, env=env)
    sj = json.loads((rec / ar.STATE_NAME).read_text())
    check(sj["last_saved"]["path"] == f"{rec}/2.m4a" and sj.get("last_check") is None,
          f"a clean save clears the failed check: {sj.get('last_check')}")
    check(app_state.compose({**sj, "state": "waiting"}, idle_w, no_live)["state"] != "warn", "and the warning")
    fb = ar.state_from_log((rec / ar.LOG_NAME).read_text().splitlines())
    check(fb.get("last_check") is None, f"log fallback: a later clean save clears it: {fb.get('last_check')}")

print(f"PASS: silent_right_check_test ({CHECKS} checks)")
