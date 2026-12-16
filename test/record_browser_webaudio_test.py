#!/usr/bin/env python3
"""
Offline test for the D120 additions to lib/record_browser.py:
  - pickWebAudio (the WebAudio call-mix pick) under node with stub nodes: the
    remote mix is picked, the mic graph and the outgoing (sent) graph are not,
    upstream duplicates are dropped, our own context is skipped
  - WebAudioState: when the heap walk runs (element vs WebAudio, silence)
  - SilenceGuard thresholds + once-per-stretch dedupe + re-arm, and the alert hooks
  - the no-join guard: forbidden CDP methods, Join selectors, meeting-join URLs,
    and a source scan that whosaid never navigates/opens tabs/dispatches input
  - call-tab detection: call UI counts, the account-wide "In a call" presence does not
  - reconnect: same target first, else the tab with call UI; never a presence-only tab
  - end to end against a fake CDP: a reload (recorder gone) re-injects, and a
    dropped websocket reconnects to the call tab and keeps recording
No browser, no network beyond 127.0.0.1, no audio playback.

Run:
    uv run --quiet --with websockets --with numpy python test/record_browser_webaudio_test.py
"""

import argparse
import base64
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import record_browser as rb  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


# ---- pickWebAudio under node ----
PICK_HARNESS = r"""
class Track { constructor(id, mic) { this.id = id; this.readyState = 'live'; this.mic = !!mic; }
  getSettings() { return this.mic ? {deviceId: 'd', groupId: 'g', echoCancellation: true} : {deviceId: 'x'}; } }
class MediaStream { constructor(id, tracks) { this.id = id; this.t = tracks; } getAudioTracks() { return this.t; } }
class MediaStreamAudioDestinationNode { constructor(ctx, id) { this.context = ctx; this.stream = new MediaStream(id, [new Track('t-' + id)]); } }
class MediaStreamAudioSourceNode { constructor(ctx, stream) { this.context = ctx; this.mediaStream = stream; } }
class GainNode { constructor(ctx) { this.context = ctx; } }
globalThis.MediaStreamAudioDestinationNode = MediaStreamAudioDestinationNode;
globalThis.MediaStreamAudioSourceNode = MediaStreamAudioSourceNode;
__PICK__
const C = (n) => ({name: n, state: 'running'});
const mk = () => {
  const nodes = [];
  const dest = (c, id) => { const d = new MediaStreamAudioDestinationNode(c, id); nodes.push(d); return d; };
  const src = (c, s) => { nodes.push(new MediaStreamAudioSourceNode(c, s)); };
  return {nodes, dest, src};
};
const out = {};
// A Teams web call graph: remote audio -> c6 -> 788c; c3 mixes 788c + d395 -> cf05;
// c0 = mic + cf05 (echo canceller) -> 2397; c7 -> 97170 sent on the peer connection.
{
  const g = mk(); const own = C('own');
  const c0 = C('c0'), c3 = C('c3'), c6 = C('c6'), c7 = C('c7'), c9 = C('c9');
  const remote = new MediaStream('mainAudio', [new Track('rem')]);
  const mic = new MediaStream('mic', [new Track('mic', true)]);
  g.src(c6, remote); const d788 = g.dest(c6, '788c');
  const d395 = g.dest(c9, 'd395');
  g.src(c3, d788.stream); g.src(c3, d395.stream); const dcf = g.dest(c3, 'cf05');
  g.src(c0, dcf.stream); g.src(c0, mic); g.dest(c0, '2397');
  const dbf = g.dest(C('c8'), 'bfc8'); g.src(c7, dbf.stream); g.dest(c7, '9717');
  g.nodes.push(new GainNode(own)); g.dest(own, 'ownDest');
  g.nodes.push({get context() { throw new TypeError('Illegal invocation'); }});
  out.teams = pickWebAudio(g.nodes, ['t-9717'], own, null).map((x) => x.id);
}
// Element-free tone page: one context, oscillator -> dest. Picked.
{ const g = mk(); g.dest(C('tone'), 'tone'); out.tone = pickWebAudio(g.nodes, [], null, null).map((x) => x.id); }
// Mic-only graph (getUserMedia -> processing -> dest): never picked.
{ const g = mk(); const c = C('m'); g.src(c, new MediaStream('mic', [new Track('m1', true)])); g.dest(c, 'micdest');
  const c2 = C('m2'); g.src(c2, g.nodes[1].stream); g.dest(c2, 'micdest2');
  out.mic = pickWebAudio(g.nodes, [], null, null).map((x) => x.id); }
// Our own getUserMedia stream counts as mic even without capture settings.
{ const g = mk(); const c = C('o'); const s = new MediaStream('own', [new Track('own-mic')]); g.src(c, s); g.dest(c, 'o1');
  out.ownMic = pickWebAudio(g.nodes, [], null, s).map((x) => x.id); }
// Sent destination (the outgoing mix) and everything feeding it: never picked.
{ const g = mk(); const a = C('a'), b = C('b'); const da = g.dest(a, 'up'); g.src(b, da.stream); g.dest(b, 'sent');
  out.sent = pickWebAudio(g.nodes, ['t-sent'], null, null).map((x) => x.id); }
// Ended tracks / closed contexts: skipped.
{ const g = mk(); const d = g.dest(C('e'), 'ended'); d.stream.t[0].readyState = 'ended';
  const cc = C('cl'); cc.state = 'closed'; g.dest(cc, 'closed');
  out.dead = pickWebAudio(g.nodes, [], null, null).map((x) => x.id); }
console.log(JSON.stringify(out));
"""

if shutil.which("node"):
    r = subprocess.run(["node", "-e", PICK_HARNESS.replace("__PICK__", rb.PICK_JS)],
                       capture_output=True, text=True, timeout=30)
    check(r.returncode == 0, f"pick harness ran: {r.stderr}")
    out = json.loads(r.stdout.strip().splitlines()[-1])
    check(out["teams"] == ["cf05"], f"Teams graph: the downstream remote mix only (not mic/AEC, not sent, "
                                    f"not upstream 788c, not our own): {out['teams']}")
    check(out["tone"] == ["tone"], f"element-free WebAudio page is picked: {out}")
    check(out["mic"] == [], f"mic graph and its downstream are never picked: {out}")
    check(out["ownMic"] == [], f"our getUserMedia stream counts as mic: {out}")
    check(out["sent"] == [], f"outgoing (sent) mix and its upstream are never picked: {out}")
    check(out["dead"] == [], f"ended tracks and closed contexts are skipped: {out}")
else:
    print("SKIP: node not found (pickWebAudio)")

js = rb.install_js(False)
check("pickWebAudio" in js and "R.tapWebAudio" in js and "remoteDb" in js, "install_js carries the D120 tap + meter")
check("__PICK_JS__" not in js, "PICK_JS substituted")

# ---- WebAudioState: element audio present and loud -> no walk; no element -> walk, rate-limited ----
w = rb.WebAudioState("auto", scan_s=10, silent_s=8)
check(not w.due(0, True, -20.0), "element audio with signal: no WebAudio walk")
check(w.due(1, False, -20.0), "no element audio: walk")
check(not w.due(5, False, -20.0), "walks are rate-limited to scan_s")
check(w.due(11.5, False, -20.0), "walks again after scan_s")
w = rb.WebAudioState("auto", scan_s=10, silent_s=8)
check(not w.due(0, True, -91.0) and not w.due(7, True, -91.0), "element present but silent: wait silent_s")
check(w.due(8.5, True, -91.0), "element present but silent for silent_s: walk (observed case)")
w = rb.WebAudioState("off")
check(not w.due(0, False, -120.0), "--webaudio off never walks")
w = rb.WebAudioState("on", scan_s=10)
check(w.due(0, True, -10.0), "--webaudio on walks even with element audio")
w = rb.WebAudioState("auto", scan_s=10)
check(not w.due(0, True, -10.0) and w.due(1, True, -10.0, taps=1), "once tapped, keep re-scanning for rebuilt graphs")
w.reset()
check(w.last_scan is None, "reset() clears the scan clock (after a reload)")
# Observed call: tap died with the closed tab; the new tab had element audio with signal,
# so auto mode never re-walked and the remote channel stayed silent. A reconnect forces a walk.
w = rb.WebAudioState("auto", scan_s=10, silent_s=8)
w.reset(force=True)
check(w.due(0, True, -10.0), "after a reconnect: walk at the first poll even with element audio")
check(not w.due(1, True, -10.0), "forced walk is one-shot")

# ---- SilenceGuard ----
g = rb.SilenceGuard(alert_s=60, floor_db=-80, recover_s=10)
evs = [g.update(t, True, -91.0) for t in range(0, 61)]
check(evs.count("alert") == 1 and evs[-1] == "alert", f"alert at 60 s of < -80 dB, not before: {evs.index('alert') if 'alert' in evs else None}")
check(all(g.update(t, True, -91.0) is None for t in range(61, 300)), "deduped: one alert per silent stretch")
check(g.update(300, True, -79.0) is None and g.update(305, True, -30.0) is None, "recovery needs recover_s of signal")
check(g.update(310, True, -30.0) == "recovered", "re-arms after recover_s of signal")
evs = [g.update(t, True, -95.0) for t in range(311, 372)]
check(evs.count("alert") == 1 and g.alerts == 2, "second silent stretch alerts again after re-arm")
g = rb.SilenceGuard(alert_s=60)
check(all(g.update(t, False, -120.0) is None for t in range(0, 200)), "not in a call (no call UI): never alerts")
g = rb.SilenceGuard(alert_s=60)
check(all(g.update(t, True, None) is None for t in range(0, 200)), "unknown level: never alerts")
g = rb.SilenceGuard(alert_s=60)
seq = [g.update(t, True, -90.0 if t % 50 else -20.0) for t in range(0, 300)]
check("alert" not in seq, "brief signal resets the silent stretch")
g = rb.SilenceGuard(alert_s=60)
check(g.update(0, True, -80.0) is None and all(g.update(t, True, -80.0) is None for t in range(1, 100)),
      "exactly -80 dB is not below the floor")

# alert hooks: env override, "off", default discovery, detached argv substitution
os.environ["WHOSAID_ALERT_HOOKS"] = "off"
check(rb.alert_hooks() == [], "WHOSAID_ALERT_HOOKS=off disables hooks")
with tempfile.TemporaryDirectory() as d:
    outf = Path(d, "hook.txt")
    os.environ["WHOSAID_ALERT_HOOKS"] = json.dumps([["/bin/sh", "-c", f'printf "%s|%s" "$0" "$1" >> {outf}',
                                                     "{title}", "{msg}"]])
    n = rb.run_alert_hooks(rb.SILENCE_TITLE, "remote silent", "k1")
    for _ in range(50):
        if outf.exists() and outf.read_text():
            break
        time.sleep(0.1)
    check(n == 1 and outf.read_text() == "whosaid: call capture silent|remote silent",
          f"hook argv gets title and message: {outf.read_text() if outf.exists() else None}")
    home = Path(d, "home")
    (home / "dev/desks/jobs").mkdir(parents=True)
    (home / "dev/desks/bin").mkdir(parents=True)
    for f in ("dev/desks/jobs/urgent-notify", "dev/desks/bin/desk-send"):
        (home / f).write_text("#!/bin/sh\n")
        (home / f).chmod(0o755)
    del os.environ["WHOSAID_ALERT_HOOKS"]
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        hooks = rb.alert_hooks()
    finally:
        os.environ["HOME"] = old_home
    check([h[0].split("/")[-1] for h in hooks] == ["urgent-notify", "desk-send"]
          and "--title" in hooks[0] and hooks[1][1] == "DECISIONS", f"default hooks: urgent-notify + desk-send DECISIONS: {hooks}")
os.environ["WHOSAID_ALERT_HOOKS"] = "off"  # the e2e below must never page anyone

# ---- no-join guard (D117) ----
for m in ("Page.navigate", "Page.reload", "Target.createTarget", "Input.dispatchMouseEvent", "Input.dispatchKeyEvent"):
    s = rb.CDPSession.__new__(rb.CDPSession)
    try:
        s.send(m, {})
        ok = False
    except rb.JoinGuardError:
        ok = True
    check(ok, f"CDPSession refuses {m}")
for bad in ('[data-tid="prejoin-join-button"]', "#join-button", 'button[aria-label*="Rejoin"]',
            '[data-tid="call-button"]', '[data-tid="accept-call"]'):
    try:
        rb.click_js(bad)
        ok = False
    except rb.JoinGuardError:
        ok = True
    check(ok, f"click_js refuses a join control: {bad}")
check("click(" in rb.click_js(rb.provider_selector("https://teams.cloud.microsoft/")),
      "the Teams hang-up selector is allowed (--leave)")
for url in ("https://teams.microsoft.com/l/meetup-join/19%3a", "https://teams.microsoft.com/v2/?meetingjoin=true#/l/message/1",
            "https://teams.microsoft.com/l/call/0/0?users=x"):
    try:
        rb.assert_no_join_url(url)
        ok = False
    except rb.JoinGuardError:
        ok = True
    check(ok, f"meeting-join URL refused: {url}")
check(rb.assert_no_join_url("https://teams.cloud.microsoft/") == "https://teams.cloud.microsoft/", "bare Teams URL allowed")
r = subprocess.run([sys.executable, str(ROOT / "lib/record_browser.py"), "--out", "/tmp/x.m4a",
                    "--leave-selector", "#join-button"], capture_output=True, text=True, timeout=30)
check(r.returncode == 2 and "join" in r.stderr, f"--leave-selector with a Join control exits 2: {r.stderr}")
src = (ROOT / "lib/record_browser.py").read_text()
code = re.sub(r'FORBIDDEN_METHODS = frozenset\(\{.*?\}\)', "", src, flags=re.S)
for needle in ('"Page.navigate"', '"Target.createTarget"', '"Input.dispatch', "window.open(", "location.href =",
               "location.assign(", "/json/new"):
    check(needle not in code, f"record_browser.py never uses {needle} outside the deny list")
check(src.count(".click()") == 1 and "R.click = (sel)" in src, "exactly one click site: R.click (--leave)")
for js_src in (rb.install_js(False), rb.HOOK_JS, rb.TAP_FN):
    check("window.open" not in js_src and "location" not in js_src and ".click()" not in js_src.replace(
        "if (el) el.click()", ""), "injected JS never navigates or clicks (besides --leave)")

# ---- call-tab detection: call UI only, never presence ----
check(not rb.is_call_tab({"hangup": False, "stage": False, "presence": "Your profile, status In a call"}),
      "presence 'In a call' without call UI is NOT a call tab")
check(rb.is_call_tab({"hangup": True, "stage": False, "presence": "Your profile, status In a call"}), "hang-up = call tab")
check(rb.is_call_tab({"hangup": False, "stage": True, "presence": None}), "call stage = call tab")
check(not rb.is_call_tab(None), "unreachable tab is not a call tab")
cp = rb.call_probe_js('#hangup-button')
check("hangup-button" in cp and "calling-stream" in cp and "me-control-avatar-trigger" in cp, "probe reads hang-up, stage, presence")


def pg(tid, url="https://teams.cloud.microsoft/", title="t"):
    return {"id": tid, "type": "page", "url": url, "title": title, "webSocketDebuggerUrl": f"ws://127.0.0.1:1/devtools/page/{tid}"}


probes = {"CHAT": {"hangup": False, "stage": False, "presence": "Your profile, status In a call"},
          "CALL": {"hangup": True, "stage": True, "presence": "Your profile, status In a call"}}
probe = lambda p, sel: probes.get(p["id"])  # noqa: E731
check(rb.find_call_tab([pg("CHAT"), pg("CALL")], probe)["id"] == "CALL", "find_call_tab picks the tab with call UI")
check(rb.find_call_tab([pg("CHAT")], probe) is None, "a presence-only tab is never picked")
check(rb.find_call_tab([pg("CALL", "https://example.com/")], probe) is None, "non-meeting hosts are not probed")

# ---- reconnect ----
a = argparse.Namespace(reconnect_seconds=3, wait_poll_seconds=0.1, leave_selector=None, cdp_host="127.0.0.1", cdp_port=1)
conns = []


def connect(url):
    conns.append(url)
    return f"conn:{url}"


state = {"n": 0}


def fetch_restart():
    state["n"] += 1
    if state["n"] < 3:
        raise OSError("Connection refused")  # CDP browser restarting
    return [pg("CHAT"), pg("CALL")]  # new target ids; the old tab id is gone


got = rb.reconnect(a, pg("OLDTAB"), {"sig": None}, None, fetch=fetch_restart, probe=probe, connect=connect)
check(got and got[1]["id"] == "CALL" and state["n"] >= 3, f"after a Chrome restart: waits, then re-finds the call tab: {got}")
got = rb.reconnect(a, pg("CHAT"), {"sig": None}, None, fetch=lambda: [pg("CHAT"), pg("CALL")], probe=probe, connect=connect)
check(got[1]["id"] == "CHAT", "same target first when it still exists (a reload keeps the id)")
a.reconnect_seconds = 0.5
t0 = time.monotonic()
got = rb.reconnect(a, pg("GONE"), {"sig": None}, None, fetch=lambda: [pg("CHAT")], probe=probe, connect=connect)
check(got is None and time.monotonic() - t0 < 3, "no call tab: gives up after --reconnect-seconds (never opens one)")
got = rb.reconnect(a, pg("GONE"), {"sig": 2}, None, fetch=lambda: [pg("CALL")], probe=probe, connect=connect)
check(got is None, "a signal stops the reconnect")

# ---- end to end: reload re-inject + websocket drop -> reconnect, against a fake CDP ----
if shutil.which("ffmpeg") and shutil.which("ffprobe"):
    from websockets.sync.server import serve

    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        segs = []
        for i, f in enumerate((440, 660, 880)):
            p = Path(d, f"s{i}.webm")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={f}:duration=2",
                            "-ac", "2", "-c:a", "libopus", str(p)], check=True)
            segs.append(base64.b64encode(p.read_bytes()).decode())
        log_ = {"installs": 0, "hooks_new_doc": 0, "methods": [], "polls": 0}
        lock = threading.Lock()

        def handler_factory(kind):
            # kind "A": 1st connection; drops the socket after its 2nd install (after a reload).
            # kind "B": the call tab after the "restart"; ends the call after a few polls.
            st = {"gone": False, "drained": 0, "polls": 0}

            def handler(ws):
                for raw in ws:
                    msg = json.loads(raw)
                    m = msg["method"]
                    with lock:
                        log_["methods"].append(m)
                    val = None
                    if m == "Page.addScriptToEvaluateOnNewDocument":
                        with lock:
                            log_["hooks_new_doc"] += 1
                    elif m == "Runtime.evaluate":
                        e = msg["params"]["expression"]
                        if "me-control-avatar-trigger" in e:  # --call-tabs / reconnect probe
                            val = {"hangup": kind == "B", "stage": kind == "B", "presence": "status In a call"}
                        elif "MediaRecorder" in e:
                            with lock:
                                log_["installs"] += 1
                            st["gone"] = False
                            val = {"installed": True, "micOk": True}
                        elif ".poll(" in e:
                            st["polls"] += 1
                            if kind == "A" and st["polls"] == 2:
                                st["gone"] = True  # simulated reload: window.__whosaidRec vanished
                            if st["gone"]:
                                val = None
                            else:
                                end = kind == "B" and st["polls"] >= 4
                                val = {"inCall": not end, "remoteStreams": 1, "elementAudio": True,
                                       "webTaps": 0, "remoteDb": -20.0, "muteEvents": []}
                        elif ".drain()" in e or ".stop()" in e:
                            if not st["gone"] and st["drained"] < (2 if kind == "A" else 1):
                                val = segs[min(log_["installs"], 3) - 1]
                                st["drained"] += 1
                            else:
                                val = ""
                    ws.send(json.dumps({"id": msg["id"], "result": {"result": {"type": "object", "value": val}}}))
                    if kind == "A" and log_["installs"] >= 2 and st["drained"] >= 2:
                        ws.close()  # the CDP browser went away
                        return
            return handler

        sa = serve(handler_factory("A"), "127.0.0.1", 0)
        sb = serve(handler_factory("B"), "127.0.0.1", 0)
        pa, pb = sa.socket.getsockname()[1], sb.socket.getsockname()[1]
        for s in (sa, sb):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        listing = {"v": [pg("OLD", "https://teams.cloud.microsoft/") | {"webSocketDebuggerUrl": f"ws://127.0.0.1:{pa}/devtools/page/OLD"}]}
        after = [pg("NEWCHAT", "https://teams.cloud.microsoft/") | {"webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/NEWCHAT"},
                 pg("NEWCALL", "https://teams.cloud.microsoft/") | {"webSocketDebuggerUrl": f"ws://127.0.0.1:{pb}/devtools/page/NEWCALL"}]

        class Lister(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(listing["v"]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        hs = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Lister)
        threading.Thread(target=hs.serve_forever, daemon=True).start()
        out = Path(d, "rec", "e2e.m4a")
        # record_browser's probe_page would reach NEWCHAT at port 1 (refused -> None) and NEWCALL
        # via the B server, whose evaluate of the probe returns None (not a poll): so make the
        # listing switch to only NEWCALL reachable; the same-id rule cannot match (OLD is gone).

        def switch():
            while log_["installs"] < 2:
                time.sleep(0.02)
            listing["v"] = after
        threading.Thread(target=switch, daemon=True).start()
        env = dict(os.environ, WHOSAID_ALERT_HOOKS="off")
        r = subprocess.run([sys.executable, str(ROOT / "lib/record_browser.py"), "--out", str(out), "--cdp-port",
                            str(hs.server_address[1]), "--poll-seconds", "0.1", "--drain-seconds", "0.1",
                            "--max-seconds", "40", "--reconnect-seconds", "10", "--wait-poll-seconds", "0.1",
                            "--leave-selector", "#hangup-button"],
                           capture_output=True, text=True, timeout=90, env=env)
        err = r.stderr
        check("re-injecting" in err, f"reload detected and recorder re-injected: {err}")
        check(log_["hooks_new_doc"] >= 2, f"creation hook registered for new documents on each inject: {log_['hooks_new_doc']}")
        check("tab closed or CDP failed" in err and "reconnected to NEWCALL" in err,
              f"dropped websocket -> reconnected to the call tab, not the chat tab: {err}")
        check(r.returncode == 0 and "stopped: call-ended" in err, f"ends on call-ended after reconnect: rc={r.returncode} {err}")
        dur = rb.probe_duration(str(out))
        check(out.exists() and dur is not None and dur > 4.5, f"segments from before and after the drop are kept: {dur}")
        check(not any(m in rb.FORBIDDEN_METHODS for m in log_["methods"]), "no navigation/tab/input CDP calls sent")
        hs.shutdown()
        sa.shutdown()
        sb.shutdown()
else:
    print("SKIP: ffmpeg/ffprobe not found (fake CDP end to end)")

print(f"PASS: record_browser_webaudio_test ({CHECKS} checks)")
