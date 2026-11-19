#!/usr/bin/env python3
"""
Offline test for lib/record_browser.py (`whosaid record --browser`, issue #118).
Pure functions (target selection, provider table, call-ended tracking, the
ffmpeg finalize command), plus one end-to-end run against a fake CDP endpoint:
a tiny http.server for /json/list and a websockets server answering
Runtime.evaluate with canned results (skipped without ffmpeg/ffprobe). No
browser, no network beyond 127.0.0.1, no audio playback.

Run:
    uv run --quiet --with websockets --with numpy python test/record_browser_test.py
"""

import base64
import http.server
import itertools
import json
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import record_browser as rb  # noqa: E402
import stereo_channels as sc  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def page(tid, url, title="t", type_="page"):
    return {"id": tid, "type": type_, "url": url, "title": title,
            "webSocketDebuggerUrl": f"ws://127.0.0.1:1/devtools/page/{tid}"}


def selection_fails(targets, target):
    try:
        rb.select_target(targets, target)
    except rb.SelectionError as e:
        return e
    return None


# ---- CHANNEL_TAG matches the attribution module ----
check(rb.CHANNEL_TAG == sc.CHANNEL_TAG, "CHANNEL_TAG equals stereo_channels.CHANNEL_TAG")

# ---- provider table ----
teams_sel = '#hangup-button,[data-tid="hangup-main-btn"],[data-tid="call-hangup"]'
check(rb.provider_selector("https://teams.microsoft.com/v2/?meet") == teams_sel, "Teams web")
check(rb.provider_selector("https://meet.google.com/abc-defg-hij") == '[aria-label*="Leave call"]', "Meet")
check(rb.provider_selector("https://us05web.zoom.us/wc/123/start")
      == '.footer__leave-btn,[aria-label*="Leave"]', "Zoom subdomain")
check(rb.provider_selector("https://example.com/teams.microsoft.com") is None, "host only, not path")
check(rb.provider_selector("https://notzoom.us/") is None, "suffix match needs a dot boundary")
check(rb.provider_selector("about:blank") is None, "no host")

# ---- target selection ----
meet = page("AAA", "https://meet.google.com/abc-defg-hij")
news = page("BBB", "https://news.example.com/")
worker = page("CCC", "https://meet.google.com/sw.js", type_="service_worker")
teams = page("DDD", "https://teams.microsoft.com/v2/")
check(rb.select_target([meet, news, worker], None)["id"] == "AAA", "auto-pick the single meeting page")
check(rb.select_target([meet, news], "BBB")["id"] == "BBB", "exact targetId")
check(rb.select_target([meet, news], "news.example")["id"] == "BBB", "URL substring")
e = selection_fails([meet, news], "nomatch")
check(e is not None and {t["id"] for t in e.candidates} == {"AAA", "BBB"}, "0 matches lists all pages")
e = selection_fails([meet, news, teams], "https://")
check(e is not None and len(e.candidates) == 3, ">1 substring matches is an error listing matches")
e = selection_fails([meet, teams], None)
check(e is not None and {t["id"] for t in e.candidates} == {"AAA", "DDD"}, "two meeting tabs need --target")
e = selection_fails([news], None)
check(e is not None and [t["id"] for t in e.candidates] == ["BBB"], "no meeting tab needs --target")
check(selection_fails([worker], "CCC") is not None, "non-page targets are never picked")
check(rb.format_target(meet) == "AAA\tt\thttps://meet.google.com/abc-defg-hij", "list-targets line")

# ---- call tracker ----
t = rb.CallTracker(arm_seconds=60, start=0.0)
check(not any(t.update(False) for _ in range(10)), "never armed: misses never end the call")
check(not t.arm_warning_due(59.0) and t.arm_warning_due(60.0), "arm warning at arm_seconds")
check(not t.arm_warning_due(120.0), "arm warning fires once")
t = rb.CallTracker(arm_seconds=60, start=0.0)
check(not t.update(True) and t.armed, "first hit arms")
check(not t.update(False), "one miss is not the end")
check(not t.update(True), "hit resets the miss count")
check(not t.update(False) and t.update(False), "armed + two consecutive misses = call ended")
check(not t.arm_warning_due(100.0), "no arm warning once armed")

# ---- finalize command ----
check(rb.part_path("/r/2026-10-28-1200.m4a") == "/r/.2026-10-28-1200.m4a.part", "part path")
part = rb.part_path("/r/x.m4a")
check(Path(part).suffix == ".part", "part name has no audio suffix")
cmd = rb.finalize_cmd("/t/c.webm", part, no_mic=False)
check(cmd == ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", "-i", "/t/c.webm",
              "-ac", "2", "-c:a", "aac", "-b:a", "128k", "-metadata", f"comment={sc.CHANNEL_TAG}",
              "-f", "mp4", part], "stereo finalize command")
cmd = rb.finalize_cmd("/t/c.webm", part, no_mic=True)
check(cmd == ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", "-i", "/t/c.webm",
              "-ac", "1", "-c:a", "aac", "-b:a", "96k", "-f", "mp4", part], "no-mic finalize command")
check('window.__whosaidRec.poll("a\\"b")' in rb.poll_js('a"b') and rb.poll_js('x').endswith(': null)'),
      "poll selector is JSON-quoted; a missing recorder polls as null (D120 re-inject)")
cmd = rb.finalize_cmd("/t/c.webm", part, no_mic=True, started="2026-10-29T15:28:00Z")
check(cmd[-5:] == ["-metadata", "creation_time=2026-10-29T15:28:00Z", "-f", "mp4", part],
      "finalize tags creation_time with the capture start")
check(rb.in_call_js('a"b') == '!!document.querySelector("a\\"b")', "in-call probe is JSON-quoted")

# ---- --wait-for-call candidates (#121) ----
ws = {"webSocketDebuggerUrl": "ws://x"}
cands = rb.wait_candidates([page("A", "https://teams.microsoft.com/v2/") | ws,
                            page("B", "https://example.com/") | ws,
                            page("C", "https://meet.google.com/x") | {"webSocketDebuggerUrl": ""},  # skipped
                            page("D", "https://teams.live.com/", type_="iframe") | ws], None, None)
check([c[0]["id"] for c in cands] == ["A"], f"wait probes meeting pages with a websocket only: {cands}")
cands = rb.wait_candidates([page("A", "https://teams.microsoft.com/v2/") | ws,
                            page("B", "https://example.com/room") | ws], "room", "#hang")
check([(c[0]["id"], c[1]) for c in cands] == [("B", "#hang")], "--target and --leave-selector narrow the wait")


# ---- mute gate (D81): the injected JS under node with a stub DOM / Web Audio ----
def run_gate_js(body: str) -> dict:
    """Run install_js-derived JS under node; body ends by printing one JSON object."""
    r = subprocess.run(["node", "-e", body], capture_output=True, text=True, timeout=30)
    check(r.returncode == 0, f"node gate script failed: {r.stderr}")
    return json.loads(r.stdout.strip().splitlines()[-1])


GATE_HARNESS = r"""
const btn = {attrs: {}, getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }};
let present = __PRESENT__;
const timers = [];
globalThis.setInterval = (f, ms) => { timers.push(ms); return 1; };
globalThis.clearInterval = () => {};
globalThis.MutationObserver = class { observe() {} disconnect() {} };
globalThis.document = {
  documentElement: {}, sel: null,
  querySelector(s) { if (s === __SEL__) { this.sel = s; return present ? btn : null; } return null; },
  querySelectorAll() { return []; },
};
const node = () => ({connect() {}, gain: {value: 1}, fftSize: 2048, getFloatTimeDomainData() {}});
globalThis.AudioContext = class { constructor() { this.state = 'running'; }
  createGain() { return node(); } createMediaStreamDestination() { return {stream: {}}; }
  createChannelMerger() { return node(); } createMediaStreamSource() { return node(); }
  createAnalyser() { return node(); } };
globalThis.MediaRecorder = class { constructor() { this.state = 'inactive'; } start() { this.state = 'recording'; } };
globalThis.MediaStream = class {};
Object.defineProperty(globalThis, 'navigator', {configurable: true,
  value: {mediaDevices: {getUserMedia: async () => ({getTracks: () => []})}}});
globalThis.window = globalThis;
(async () => {
  const info = await __INSTALL__;
  const R = window.__whosaidRec;
  const out = {info, timers: timers.filter((ms) => ms !== 200), sel: document.sel, steps: []};  // 200 = D120 level meter
  const step = (label) => {
    if (label === null) delete btn.attrs['aria-label']; else btn.attrs['aria-label'] = label;
    const st = R.poll(null);
    out.steps.push({label, muted: st.muted, gain: R.micGate.gain.value, events: st.muteEvents.map(e => e.muted)});
  };
  for (const l of __LABELS__) step(l);
  btn.attrs['data-state'] = 'mic-off'; delete btn.attrs['aria-label'];
  const st = R.poll(null);
  out.dataState = {muted: st.muted, gain: R.micGate.gain.value};
  console.log(JSON.stringify(out));
})();
"""


def gate_run(present: bool, mic_always: bool = False,
             labels=("Mute mic (Ctrl+Shift+M)", "Unmute mic (Ctrl+Shift+M)", "Unmute", "Mute")) -> dict:
    body = (GATE_HARNESS.replace("__PRESENT__", "true" if present else "false")
            .replace("__SEL__", json.dumps(rb.MUTE_SELECTOR))
            .replace("__LABELS__", json.dumps(list(labels)))
            .replace("__INSTALL__", rb.install_js(False, mic_always).strip()))
    return run_gate_js(body)


js = rb.install_js(False)
check("const micAlways = false;" in js and "__" not in js.replace("__whosaidRec", "").replace("__whosaidHook", ""),
      "install_js substitutes every placeholder (default respects mute)")
check("const micAlways = true;" in rb.install_js(False, True), "install_js(mic_always=True)")
check(rb.MUTE_POLL_MS == 250 and "#microphone-button" in rb.MUTE_SELECTOR
      and '[data-tid="toggle-mute"]' in rb.MUTE_SELECTOR, "mute selector + 250 ms poll")
check(rb.parse_args(["--out", "x.m4a"]).mic_always is False, "--mic-always is off by default")
check(rb.parse_args(["--out", "x.m4a", "--mic-always"]).mic_always is True, "--mic-always parses")
ev = rb.mute_event_line({"t": 1_700_000_003_500, "muted": True}, start_ms=1_700_000_000_000)
check(ev.startswith("mic muted: left channel silenced at ") and ev.endswith("(+3.5s)"), f"mute log line: {ev}")
check("unknown" in rb.mute_event_line({"t": 1, "muted": None}), "unknown mute line")
check("unmuted" in rb.mute_event_line({"t": 1, "muted": False}), "unmute line")
if shutil.which("node"):
    g = gate_run(present=True)
    check(g["timers"] == [250] and g["sel"] == rb.MUTE_SELECTOR, f"gate polls the mic button every 250 ms: {g}")
    check([(s["muted"], s["gain"]) for s in g["steps"]] == [(False, 1), (True, 0), (True, 0), (False, 1)],
          f"unmuted -> gain 1, muted -> gain 0: {g['steps']}")
    check([s["events"] for s in g["steps"]] == [[None, False], [True], [], [False]],
          f"one mute event per transition (install logs the start state, unlabeled = unknown): {g['steps']}")
    check(g["dataState"] == {"muted": True, "gain": 0}, f"data-state=mic-off reads muted: {g['dataState']}")
    g = gate_run(present=False)
    check(all(s["muted"] is None and s["gain"] == 1 for s in g["steps"]),
          f"button missing -> unknown, gain 1 (fail-safe records): {g['steps']}")
    check(g["steps"][0]["events"] == [None] and all(s["events"] == [] for s in g["steps"][1:]),
          "button missing logs one 'unknown' event")
    g = gate_run(present=True, labels=(None, "Camera"))
    check(all(s["muted"] is None and s["gain"] == 1 for s in g["steps"]),
          f"unreadable button -> unknown, gain 1: {g['steps']}")
    g = gate_run(present=True, mic_always=True)
    check(g["timers"] == [] and all(s["gain"] == 1 and s["muted"] is None and s["events"] == [] for s in g["steps"])
          and g["dataState"]["gain"] == 1, f"--mic-always: no poll, gain stays 1 while muted: {g}")
    check(g["info"]["micAlways"] is True, "install reports micAlways")
else:
    print("SKIP: node not found (mute gate JS)")


# ---- fake CDP end to end ----
def fake_cdp(webm_b64, ws_port_box, close_after_drain=False, in_call_forever=False, joins_after=None):
    """Serve canned Runtime.evaluate replies; returns the websockets server.

    joins_after=N: the standalone --wait-for-call probe answers False N times, then True.
    """
    try:
        from websockets.sync.server import serve
    except ImportError:
        check(False, "websockets is a test dependency (pyproject.toml [dependency-groups] test); run "
                     "./test/run_all.sh record_browser or the Run: line in this file's docstring")
    polls = itertools.repeat(True) if in_call_forever else iter([True, True, False, False])
    probes = itertools.chain(itertools.repeat(False, joins_after or 0), itertools.repeat(True))
    sent = {"drain": False}

    def handler(ws):
        for raw in ws:
            msg = json.loads(raw)
            if msg["method"] != "Runtime.evaluate":  # D120: hook registration, queryObjects, release
                ws.send(json.dumps({"id": msg["id"], "result": {}}))
                continue
            expr = msg["params"]["expression"]
            if expr.startswith("typeof ") or "__whosaidHook" in expr and "MediaRecorder" not in expr:
                ws.send(json.dumps({"id": msg["id"], "result": {"result": {"type": "object", "value": None}}}))
                continue
            if expr.startswith("!!document.querySelector("):  # --wait-for-call probe
                value = next(probes)
            elif "MediaRecorder" in expr:  # install (its body also mentions drain/poll)
                value = {"installed": True, "micOk": True, "micError": None}
            elif ".poll(" in expr:
                value = {"inCall": next(polls, False), "remoteStreams": 1, "micOk": True,
                         "muteEvents": [] if sent.get("muted") else [{"t": 1_700_000_000_000, "muted": True}]}
                sent["muted"] = True
            elif ".drain()" in expr:
                value, sent["drain"] = ("" if sent["drain"] else webm_b64), True
            else:  # .stop() hands back whatever was never drained, like the real one
                value, sent["drain"] = ("" if sent["drain"] else webm_b64), True
            ws.send(json.dumps({"method": "Runtime.consoleAPICalled", "params": {}}))  # event noise
            ws.send(json.dumps({"id": msg["id"], "result": {"result": {"type": "object", "value": value}}}))
            if close_after_drain and sent["drain"]:
                ws.close()  # the tab went away mid-call
                return

    srv = serve(handler, "127.0.0.1", 0)
    ws_port_box.append(srv.socket.getsockname()[1])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if shutil.which("ffmpeg") and shutil.which("ffprobe"):
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        src = Path(d, "src.webm")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                        "-ac", "2", "-c:a", "libopus", "-t", "3", str(src)], check=True)
        box = []
        b64 = base64.b64encode(src.read_bytes()).decode()
        wsrv = fake_cdp(b64, box)
        wsrv2 = fake_cdp(b64, box, close_after_drain=True)
        wsrv3 = fake_cdp(b64, box, in_call_forever=True)
        wsrv4 = fake_cdp(b64, box, joins_after=2)
        listing = [page("PAGE1", "https://meet.google.com/abc-defg-hij") |
                   {"webSocketDebuggerUrl": f"ws://127.0.0.1:{box[0]}/devtools/page/PAGE1"},
                   page("PAGE2", "https://example.com/closing") |
                   {"webSocketDebuggerUrl": f"ws://127.0.0.1:{box[1]}/devtools/page/PAGE2"},
                   page("PAGE3", "https://example.com/forever") |
                   {"webSocketDebuggerUrl": f"ws://127.0.0.1:{box[2]}/devtools/page/PAGE3"},
                   page("PAGE4", "https://example.com/lobby") |
                   {"webSocketDebuggerUrl": f"ws://127.0.0.1:{box[3]}/devtools/page/PAGE4"}]

        class Lister(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(listing).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        hsrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Lister)
        threading.Thread(target=hsrv.serve_forever, daemon=True).start()
        port = str(hsrv.server_address[1])
        script = str(ROOT / "lib" / "record_browser.py")
        try:
            r = subprocess.run([sys.executable, script, "--list-targets", "--cdp-port", port],
                               capture_output=True, text=True, timeout=30)
            check(r.returncode == 0 and r.stdout.startswith("PAGE1\t")
                  and len(r.stdout.splitlines()) == 4, f"--list-targets: {r!r}")
            out = Path(d, "rec", "call.m4a")
            r = subprocess.run([sys.executable, script, "--out", str(out), "--cdp-port", port,
                                "--poll-seconds", "0.1", "--drain-seconds", "0.1", "--max-seconds", "30"],
                               capture_output=True, text=True, timeout=60)
            # No --target: auto-picks PAGE1, the only meeting tab (PAGE2 is example.com).
            check(r.returncode == 0, f"fake call exits 0: rc={r.returncode} {r.stderr}")
            check(r.stderr.count("record-browser: stopped: ") == 1
                  and "record-browser: stopped: call-ended" in r.stderr, f"stopped: call-ended once: {r.stderr}")
            check("captured " in r.stderr and str(out) in r.stderr, "captured line names the out path")
            check(r.stderr.count("record-browser: mic muted: left channel silenced at ") == 1
                  and "mic follows meeting mute" in r.stderr, f"mute events from poll are logged once: {r.stderr}")
            check(out.exists() and sc.is_tagged(str(out)), "out file is stereo and tagged")
            check(not Path(rb.part_path(str(out))).exists(), "no .part left behind")
            dur = rb.probe_duration(str(out))
            check(dur is not None and 2.5 < dur < 3.5, f"duration ~3s, got {dur}")
            # SIGINT mid-call (what `whosaid_record_browser stop` sends): exit 0, finalized.
            intr = Path(d, "rec", "intr.m4a")
            p = subprocess.Popen([sys.executable, script, "--out", str(intr), "--cdp-port", port,
                                  "--target", "PAGE3", "--poll-seconds", "0.1", "--drain-seconds", "0.1"],
                                 stderr=subprocess.PIPE, text=True)
            lines = []
            for line in p.stderr:
                lines.append(line)
                if line.startswith("record-browser: recording"):
                    break
            p.send_signal(signal.SIGINT)
            lines += p.stderr.readlines()
            rc = p.wait(timeout=30)
            err = "".join(lines)
            check(rc == 0 and err.count("record-browser: stopped: ") == 1
                  and "record-browser: stopped: interrupted" in err, f"SIGINT exits 0, interrupted: rc={rc} {err}")
            check(intr.exists() and sc.is_tagged(str(intr)), "interrupted capture finalized, stereo and tagged")
            closed = Path(d, "rec", "closed.m4a")
            r = subprocess.run([sys.executable, script, "--out", str(closed), "--cdp-port", port,
                                "--target", "PAGE2", "--no-mic", "--poll-seconds", "0.1", "--reconnect-seconds", "0",
                                "--drain-seconds", "0.1", "--max-seconds", "30"],
                               capture_output=True, text=True, timeout=60)
            check(r.returncode == 3 and "record-browser: stopped: tab-closed" in r.stderr,
                  f"tab closed mid-call exits 3: rc={r.returncode} {r.stderr}")
            check(closed.exists() and not sc.is_tagged(str(closed)), "tab-closed audio finalized, no-mic untagged")
            ch = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=channels", "-of", "csv=p=0",
                                 str(closed)], capture_output=True, text=True).stdout.strip()
            check(ch == "1", f"no-mic file is mono, got {ch!r}")
            r = subprocess.run([sys.executable, script, "--out", str(out), "--cdp-port", "1"],
                               capture_output=True, text=True, timeout=30)
            check(r.returncode == 6, f"unreachable CDP exits 6, got {r.returncode}")
            # --wait-for-call (#121): PAGE4 is in the lobby for 2 probes, then joins.
            waited = Path(d, "rec", "waited.m4a")
            r = subprocess.run([sys.executable, script, "--out", str(waited), "--cdp-port", port,
                                "--wait-for-call", "--wait-poll-seconds", "0.1", "--target", "PAGE4",
                                "--leave-selector", "#hangup", "--poll-seconds", "0.1",
                                "--drain-seconds", "0.1", "--max-seconds", "30"],
                               capture_output=True, text=True, timeout=60)
            check(r.returncode == 0 and "is in a call; starting" in r.stderr
                  and "record-browser: stopped: call-ended" in r.stderr, f"wait then record: rc={r.returncode} {r.stderr}")
            ct = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time",
                                 "-of", "csv=p=0", str(waited)], capture_output=True, text=True).stdout.strip()
            check(waited.exists() and sc.is_tagged(str(waited)) and ct.startswith("20"),
                  f"waited capture is tagged and dated: {ct!r}")
            # Unreachable CDP is a wait state; SIGINT during the wait exits 0 with no file.
            none = Path(d, "rec", "none.m4a")
            p = subprocess.Popen([sys.executable, script, "--out", str(none), "--cdp-port", "1",
                                  "--wait-for-call", "--wait-poll-seconds", "0.1"],
                                 stderr=subprocess.PIPE, text=True)
            lines = []
            for line in p.stderr:
                lines.append(line)
                if "not reachable yet" in line:
                    break
            p.send_signal(signal.SIGINT)
            lines += p.stderr.readlines()
            rc = p.wait(timeout=30)
            err = "".join(lines)
            check(rc == 0 and "stopped while waiting" in err and not none.exists(),
                  f"interrupted wait exits 0, no file: rc={rc} {err}")
            r = subprocess.run([sys.executable, script, "--cdp-port", port], capture_output=True, text=True)
            check(r.returncode == 2, "missing --out exits 2")
        finally:
            hsrv.shutdown()
            wsrv.shutdown()
            wsrv2.shutdown()
            wsrv3.shutdown()
            wsrv4.shutdown()
else:
    print("SKIP: ffmpeg/ffprobe not found (fake CDP end to end)")

print(f"PASS: record_browser_test ({CHECKS} checks)")
