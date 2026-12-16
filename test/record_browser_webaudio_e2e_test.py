#!/usr/bin/env python3
"""
End-to-end test for `record --browser` against a real headless Chromium: the
right channel must carry the tab's call audio whether the page plays it through
an <audio> element (MediaStream srcObject) or through a Web Audio graph with no
element, the way Teams web mixes remote audio (D120): the call mix lands on a
MediaStreamAudioDestinationNode and a second context plays that stream to its
own destination. A call page whose mix is digital silence must trip the
silent-right check. Not covered: audio a page sends only to
AudioContext.destination never passes through a MediaStream, so no in-page tap
can read it.

Each page builds and starts its audio graph on load, before the recorder is
injected, as a meeting tab does by the time `--wait-for-call` sees the call.

Safety: a throwaway Chromium (Playwright's Chrome for Testing, or
$WHOSAID_TEST_CHROME), never the everyday browser or port 9222; --headless=new,
--mute-audio (nothing reaches the speakers; the <audio> control proves capture
still works muted), a fake mic, its own --user-data-dir and port, killed on exit.
Synthetic tones only. Skips (exit 0, SKIP line) when no Chromium is found.

Run: uv run --with websockets python test/record_browser_webaudio_e2e_test.py
"""
import atexit
import glob
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("WHOSAID_TEST_ROOT") or Path(__file__).resolve().parent.parent)
SCRIPT = ROOT / "lib" / "record_browser.py"
CHECK_MARK = "CHECK FAILED silent-right"
SILENT_DB, LOUD_DB = -80.0, -50.0
SECONDS = os.environ.get("WHOSAID_TEST_WEBAUDIO_SECONDS", "25")

CHECKS = 0
FAILED = []


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    print(("PASS: " if cond else "FAIL: ") + msg)
    if not cond:
        FAILED.append(msg)


def find_chrome() -> str | None:
    env = os.environ.get("WHOSAID_TEST_CHROME")
    if env:
        return env if os.access(env, os.X_OK) else None
    pats = [str(Path.home() / "Library/Caches/ms-playwright/chromium-*/chrome-mac*/"
                "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
            str(Path.home() / ".cache/ms-playwright/chromium-*/chrome-linux*/chrome")]
    hits = sorted(h for p in pats for h in glob.glob(p))
    return hits[-1] if hits else None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def right_peak_db(path: Path) -> float | None:
    """Right-channel peak via ffmpeg volumedetect (independent of the code under test)."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                        "pan=mono|c0=c1,volumedetect", "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"max_volume:\s*(\S+) dB", r.stderr)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


HEAD = """<!doctype html><meta charset=utf-8><title>{title}</title>
<button id="hangup">Leave</button><pre id="log"></pre>
<script>
const say = (m) => { document.getElementById('log').textContent += m + '\\n'; };
window.__audio = 'starting';
"""
PAGES = {
    # Teams-shaped Web Audio (D120): the call mix goes to a MediaStreamAudioDestinationNode and a
    # second context plays it to the speakers. No <audio>/<video> element anywhere.
    "webaudio": """
const mixCtx = new AudioContext();
const osc = mixCtx.createOscillator(); osc.frequency.value = 660;
const g = mixCtx.createGain(); g.gain.value = 0.3;
const mix = mixCtx.createMediaStreamDestination();
osc.connect(g); g.connect(mix); osc.start();
const outCtx = new AudioContext();
outCtx.createMediaStreamSource(mix.stream).connect(outCtx.destination);
Promise.all([mixCtx.resume(), outCtx.resume()]).then(() => { window.__audio = outCtx.state; say('webaudio ' + outCtx.state); });
window.__ctx = [mixCtx, outCtx];
""",
    # Control: the same tone through an <audio> element's MediaStream srcObject.
    "element": """
const ctx = new AudioContext();
const osc = ctx.createOscillator(); osc.frequency.value = 660;
const g = ctx.createGain(); g.gain.value = 0.3;
const dest = ctx.createMediaStreamDestination();
osc.connect(g); g.connect(dest); osc.start();
const el = document.createElement('audio'); el.srcObject = dest.stream; document.body.appendChild(el);
Promise.all([ctx.resume(), el.play()]).then(() => { window.__audio = 'running'; say('element playing'); },
                                            (e) => { window.__audio = 'error ' + e; });
""",
    # A live call whose mix is digital silence (gain 0) on an element: the check must fail.
    "silent": """
const ctx = new AudioContext();
const osc = ctx.createOscillator(); const g = ctx.createGain(); g.gain.value = 0;
const dest = ctx.createMediaStreamDestination();
osc.connect(g); g.connect(dest); osc.start();
const el = document.createElement('audio'); el.srcObject = dest.stream; document.body.appendChild(el);
Promise.all([ctx.resume(), el.play()]).then(() => { window.__audio = 'running'; }, (e) => { window.__audio = 'error ' + e; });
""",
}


def main() -> int:
    chrome = find_chrome()
    if not chrome or not shutil.which("ffmpeg"):
        print("SKIP: record_browser_webaudio_e2e_test (no Chromium for testing or no ffmpeg; "
              "set WHOSAID_TEST_CHROME). A skip is not a pass.")
        return 0
    try:
        import websockets  # noqa: F401
    except ImportError:
        print("FAIL: websockets is a test dependency; run ./test/run_all.sh record_browser_webaudio")
        return 1
    tmp = Path(tempfile.mkdtemp(prefix="whosaid-webaudio-", dir="/tmp"))
    atexit.register(shutil.rmtree, tmp, True)
    site = tmp / "site"
    site.mkdir()
    for name, body in PAGES.items():
        (site / f"{name}.html").write_text(HEAD.replace("{title}", f"whosaid-test-{name}") + body + "</script>\n")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(site), **k)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    atexit.register(httpd.shutdown)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    port = free_port()
    assert port != 9222
    args = [chrome, "--headless=new", "--use-mock-keychain", "--password-store=basic",
            f"--user-data-dir={tmp / 'profile'}", f"--remote-debugging-port={port}",
            "--remote-allow-origins=*", "--mute-audio", "--autoplay-policy=no-user-gesture-required",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--no-first-run", "--no-default-browser-check", "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
            "about:blank"]  # headless takes one start URL; the pages open over /json/new
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def kill_chrome():
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait(timeout=10)
    atexit.register(kill_chrome)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))

    deadline = time.monotonic() + 30
    pages = []
    opened = False
    while time.monotonic() < deadline:
        try:
            if not opened:
                for n in PAGES:
                    req = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{base}/{n}.html", method="PUT")
                    urllib.request.urlopen(req, timeout=5).read()
                opened = True
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                pages = [t for t in json.load(r) if t.get("type") == "page" and t.get("url", "").startswith(base)]
            if len(pages) == len(PAGES):
                break
        except OSError:
            pass
        time.sleep(0.3)
    check(len(pages) == len(PAGES), f"headless Chromium opened {len(PAGES)} test pages on port {port}: {len(pages)}")
    if len(pages) != len(PAGES):
        return 1
    # Grant the fake mic to the test origin (no prompt), as a meeting origin already holds it.
    from websockets.sync.client import connect
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as r:
        browser_ws = json.load(r)["webSocketDebuggerUrl"]
    with connect(browser_ws, max_size=None) as ws:
        ws.send(json.dumps({"id": 1, "method": "Browser.grantPermissions",
                            "params": {"origin": base, "permissions": ["audioCapture"]}}))
        reply = json.loads(ws.recv(timeout=10))
    check("error" not in reply, f"fake mic granted to the test origin: {reply}")
    time.sleep(2)  # let each page start its graph before the recorder is injected

    results = {}

    def record(name: str):
        out = tmp / "rec" / f"{name}.m4a"
        r = subprocess.run([sys.executable, str(SCRIPT), "--out", str(out), "--cdp-port", str(port),
                            "--target", f"/{name}.html", "--leave-selector", "#hangup",
                            "--max-seconds", SECONDS, "--poll-seconds", "0.5", "--drain-seconds", "1"],
                           capture_output=True, text=True, timeout=120)
        results[name] = (r, out)

    threads = [threading.Thread(target=record, args=(n,)) for n in PAGES]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    peaks = {}
    for name, (r, out) in results.items():
        check(r.returncode == 0 and out.exists(), f"{name}: recorded, exit 0 (rc {r.returncode}) "
              + ("" if r.returncode == 0 else r.stderr[-600:]))
        peaks[name] = right_peak_db(out) if out.exists() else None
        print(f"  {name}: right channel peak {peaks[name]} dB")

    el = peaks.get("element")
    check(el is not None and el > LOUD_DB,
          f"control: <audio> srcObject audio reaches the right channel under --mute-audio ({el} dB > {LOUD_DB})")
    si = peaks.get("silent")
    check(si is not None and si <= SILENT_DB, f"silent page: right channel is digital silence ({si} dB)")
    has_check = "silent_right_check" in SCRIPT.read_text()
    if has_check:
        check(CHECK_MARK in results["silent"][0].stderr, "silent page: the silent-right check fails")
        check(el is not None and "check passed" in results["element"][0].stderr,
              "control: the silent-right check passes")
    wa = peaks.get("webaudio")
    check(wa is not None and wa > LOUD_DB,
          f"WebAudio page: the element-free call mix reaches the right channel ({wa} dB > {LOUD_DB})")
    if has_check:
        check(wa is not None and "check passed" in results["webaudio"][0].stderr,
              "WebAudio page: the silent-right check passes")

    if FAILED:
        print(f"FAIL: record_browser_webaudio_e2e_test ({len(FAILED)} of {CHECKS} checks failed)")
        return 1
    print(f"PASS: record_browser_webaudio_e2e_test ({CHECKS} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
