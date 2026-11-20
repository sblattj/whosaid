#!/usr/bin/env python3
"""
record_browser.py: record a browser meeting tab over the Chrome DevTools
Protocol, for `whosaid record --browser` (GitHub issue #118).

`whosaid record --app` needs the Screen & System Audio Recording grant for the
terminal app, which agent and headless sessions rarely have. A meeting running
in a Chrome started with --remote-debugging-port needs no grant: this script
connects to the tab's CDP websocket and injects a small recorder into the page.

  - left  = the local mic, via getUserMedia (the meeting origin already holds
            mic permission, so there is no prompt). It goes through a gain
            node that is set to 0 while the meeting's own mic button reads
            muted (MUTE_SELECTOR, polled every 250 ms), so a muted aside is
            recorded as silence and the L/R timeline stays aligned. A missing
            button records the mic (fail-safe). --mic-always skips the gate.
  - right = every <audio>/<video> element whose srcObject is a MediaStream,
            mixed into one bus and re-scanned on each poll (meeting apps swap
            elements mid-call), plus (D120) the page's WebAudio call mix:
            Teams web plays call audio through a WebAudio graph with no live
            element, so with --webaudio auto (default) the right channel also
            taps the page's MediaStreamAudioDestinationNode that carries the
            remote mix once no element carries audio or the right channel stays
            below SILENT_DB for WEBAUDIO_SILENT_S. Nodes are found with
            Runtime.queryObjects and with a creation hook (this document and,
            via Page.addScriptToEvaluateOnNewDocument, every reload). The pick
            (pickWebAudio) never takes the mic: a destination whose context has
            a getUserMedia source (or is fed from one, transitively) or whose
            track is sent on an RTCPeerConnection is excluded, and of the rest
            only the most downstream mixes are tapped (no double audio).

D120 durability: a reload / SPA navigation that drops window.__whosaidRec is
seen on the next poll and the recorder is re-injected (the webm gets a new
segment; ffmpeg reads the concatenation). A dropped CDP websocket (tab closed,
lad Chrome restarted) is retried for --reconnect-seconds: the same target if it
still exists, else any meeting tab that shows call UI (the hang-up control, never
the account-wide "In a call" presence). While recording, <tmpdir>/alive is
touched every loop so `whosaid live` keeps following through a reconnect.

D120 silence guard: while the call UI shows, a right channel below SILENT_DB for
--silence-alert-seconds logs one warning and runs the alert hooks once (urgent-
notify + desk-send DECISIONS by default, WHOSAID_ALERT_HOOKS overrides, "off"
disables); it re-arms after the level recovers.

D117 no-join guard: whosaid never joins a call. CDPSession refuses navigation,
tab creation and synthetic input; the only click is --leave on a hang-up
selector, and a selector or URL that looks like Join/Call is refused.
`--call-tabs [--json]` (`whosaid live tabs`) lists the tabs that show call UI.

A MediaRecorder writes webm/opus in 1 s slices. Chunks are drained over
Runtime.evaluate as base64 every --drain-seconds and appended to a temp .webm,
so a tab crash loses only the undrained tail. The tab is polled for a
provider-specific "in call" element (the hang-up button); once seen, two
consecutive misses mean the call ended. Finalize converts the webm with ffmpeg
to a sibling temp name that has no audio suffix, then os.replace()s it onto
--out, so `whosaid watch` never picks up a half-written file. The stereo file
carries the same comment tag `record --app` writes (lib/stereo_channels.py
CHANNEL_TAG), so mic-vs-app attribution works on it unchanged.

Usage:
  record_browser.py --out PATH.m4a [--cdp-host 127.0.0.1] [--cdp-port 9222]
                    [--target TARGETID|URL-SUBSTRING] [--leave-selector CSS]
                    [--max-seconds N] [--no-mic | --mic-always] [--leave]
                    [--poll-seconds 2] [--drain-seconds 2] [--arm-seconds 60]
                    [--wait-for-call [--wait-poll-seconds 4]]
  record_browser.py --list-targets [--cdp-host H] [--cdp-port P]

--wait-for-call (#121) first waits, polling every --wait-poll-seconds, until a
page on a known meeting host (or the --target match) shows its in-call
element; an unreachable CDP endpoint counts as "not yet" (the browser may not
be open). A signal during the wait exits 0 with no file.

Exit codes: 0 finalized (call-ended / max-seconds / interrupted); 2 usage;
3 tab closed or CDP failed mid-run, drained audio finalized to --out;
6 cannot reach CDP or target selection failed; 7 nothing captured (no --out).

Runtime deps: stdlib + websockets (`uv run --with websockets`), ffmpeg/ffprobe.
"""

from __future__ import annotations

import argparse
import base64
import itertools
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

# Must equal stereo_channels.CHANNEL_TAG. Not imported: that module pulls numpy,
# and this script runs with websockets only. The test asserts they match.
CHANNEL_TAG = "whosaid:channels=mic,app"

EXIT_OK, EXIT_USAGE, EXIT_TAB_CLOSED, EXIT_NO_CDP, EXIT_EMPTY = 0, 2, 3, 6, 7
STOP_REASONS = ("call-ended", "max-seconds", "interrupted", "tab-closed")

# Host suffix -> CSS for an element that only exists while in a call (the
# hang-up control). Matched on the URL's host, as a suffix, so subdomains such
# as us05web.zoom.us hit the Zoom row.
PROVIDERS = (
    ("teams.microsoft.com", '#hangup-button,[data-tid="hangup-main-btn"],[data-tid="call-hangup"]'),
    ("teams.live.com", '#hangup-button,[data-tid="hangup-main-btn"],[data-tid="call-hangup"]'),
    ("teams.cloud.microsoft", '#hangup-button,[data-tid="hangup-main-btn"],[data-tid="call-hangup"]'),
    ("meet.google.com", '[aria-label*="Leave call"]'),
    ("zoom.us", '.footer__leave-btn,[aria-label*="Leave"]'),
)

# The meeting's own mic toggle. Teams web v2 renders it as
# <button id="microphone-button" data-tid="microphone-button" aria-label="Mute mic (Ctrl+Shift+M)">
# and flips the label to "Unmute mic (...)" (data-state "mic" -> "mic-off" on builds that set
# it) while muted; data-tid="toggle-mute" is the older client. Muted = data-state mic-off or
# the word "unmute" in aria-label/title; unmuted = data-state mic/mic-on or the word "mute".
# Anything else (no button, no label) is unknown and the mic is recorded (fail-safe).
MUTE_SELECTOR = '#microphone-button,[data-tid="microphone-button"],[data-tid="toggle-mute"]'
# How often the injected gate re-reads the button (ms). Worst-case leak at a mute edge.
MUTE_POLL_MS = 250

# Consecutive polls without the in-call element that count as "call ended".
MISSES_TO_END = 2
# Per-message CDP reply deadline; a wedged page then takes the tab-closed path.
CDP_TIMEOUT = 30.0

# D120: call UI that is NOT the hang-up button (Teams web v2 call stage). Used by
# --call-tabs only. The account presence "In a call" is NOT call UI: it shows in
# every Teams tab of the profile while any of them is in a call.
STAGE_SELECTOR = '[data-tid="calling-stream"],[data-tid="modern-stage-wrapper"],[data-tid="call-duration"]'
PRESENCE_SELECTOR = '[data-tid="me-control-avatar-trigger"]'

# D120 WebAudio tap (Teams web plays call audio through a WebAudio graph, not an
# <audio> element). --webaudio auto engages it when no element carries live audio
# or the remote channel stays below SILENT_DB for WEBAUDIO_SILENT_S seconds.
SILENT_DB = -80.0
WEBAUDIO_SILENT_S = 8.0
WEBAUDIO_SCAN_S = 10.0
QO_GROUP = "whosaid-webaudio"

# D120 durability: after a reload / reconnect, call-UI misses are ignored this long.
RELOAD_GRACE_S = 90.0

# D120 silence guard: remote below SILENT_DB this long while the call UI shows.
SILENCE_ALERT_S = 60.0
SILENCE_TITLE = "whosaid: call capture silent"

# D117/D120 no-join guard. whosaid never joins a call: it never navigates, never
# opens a URL or a tab, and the only element it may click is a hang-up control.
FORBIDDEN_CLICK = ("join", "rejoin", "call-button", "meetup", "dial", "start-call", "answer", "accept")
FORBIDDEN_URL = ("/l/meetup-join/", "meetingjoin=", "/l/call/", "launchagent=join")
FORBIDDEN_METHODS = frozenset({
    "Page.navigate", "Page.reload", "Page.navigateToHistoryEntry", "Target.createTarget",
    "Input.dispatchMouseEvent", "Input.dispatchTouchEvent", "Input.dispatchKeyEvent", "Input.insertText",
})


class JoinGuardError(ValueError):
    """A click or URL that could join a call (D117)."""


def assert_no_join_selector(selector: str) -> str:
    s = (selector or "").lower()
    bad = [w for w in FORBIDDEN_CLICK if w in s]
    if bad:
        raise JoinGuardError(f"refusing selector {selector!r}: looks like a join/call control ({bad[0]})")
    return selector


def assert_no_join_url(url: str) -> str:
    u = (url or "").lower()
    bad = [w for w in FORBIDDEN_URL if w in u]
    if bad:
        raise JoinGuardError(f"refusing URL {url!r}: a meeting-join link ({bad[0]})")
    return url


def log(msg: str) -> None:
    print(f"record-browser: {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------- targets

class SelectionError(Exception):
    """Target selection failed; .candidates holds the pages to list."""

    def __init__(self, msg: str, candidates: list[dict]):
        super().__init__(msg)
        self.candidates = candidates


def fetch_targets(host: str, port: int, timeout: float = 5.0) -> list[dict]:
    """GET /json/list. Raises OSError (URLError included) when CDP is unreachable."""
    with urllib.request.urlopen(f"http://{host}:{port}/json/list", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def pages_only(targets: list[dict]) -> list[dict]:
    return [t for t in targets if t.get("type") == "page"]


def format_target(t: dict) -> str:
    """One --list-targets line: id<TAB>title<TAB>url."""
    return f"{t.get('id', '')}\t{t.get('title', '')}\t{t.get('url', '')}"


def provider_selector(url: str) -> str | None:
    """In-call selector for a meeting URL, or None for an unknown host."""
    host = (urlparse(url).hostname or "").lower()
    for suffix, sel in PROVIDERS:
        if host == suffix or host.endswith("." + suffix):
            return sel
    return None


def select_target(targets: list[dict], target: str | None) -> dict:
    """Pick one page target.

    --target matches an exact targetId first, else a URL substring. Without
    --target, the single page on a known meeting host is picked. Anything that
    does not end in exactly one page raises SelectionError.
    """
    pages = pages_only(targets)
    if target:
        exact = [p for p in pages if p.get("id") == target]
        if exact:
            return exact[0]
        hits = [p for p in pages if target in p.get("url", "")]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise SelectionError(f"no page target matches {target!r}", pages)
        raise SelectionError(f"{len(hits)} page targets match {target!r}; be more specific", hits)
    meetings = [p for p in pages if provider_selector(p.get("url", ""))]
    if len(meetings) == 1:
        return meetings[0]
    if not meetings:
        raise SelectionError("no meeting tab found (Teams/Meet/Zoom web); pass --target", pages)
    raise SelectionError(f"{len(meetings)} meeting tabs open; pass --target", meetings)


# ---------------------------------------------------------- call tracking

class CallTracker:
    """Call-ended detection from per-poll "in call" observations.

    Arms on the first poll that sees the in-call element. Once armed,
    MISSES_TO_END consecutive misses mean the call ended; a hit resets the
    count. Before arming, misses mean nothing (the user may still be in the
    lobby), and arm_warning_due() fires once after arm_seconds.
    """

    def __init__(self, arm_seconds: float, start: float):
        self.arm_seconds = arm_seconds
        self.start = start
        self.armed = False
        self.misses = 0
        self.warned = False

    def update(self, in_call: bool) -> bool:
        """Feed one poll result; True when the call has ended."""
        if in_call:
            self.armed = True
            self.misses = 0
            return False
        if not self.armed:
            return False
        self.misses += 1
        return self.misses >= MISSES_TO_END

    def arm_warning_due(self, now: float) -> bool:
        """True exactly once, if still unarmed arm_seconds after start."""
        if self.armed or self.warned or now - self.start < self.arm_seconds:
            return False
        self.warned = True
        return True


# ------------------------------------------------------------- finalize

def part_path(out: str) -> str:
    """Sibling temp name with no audio suffix: dir/.name.m4a.part."""
    d, name = os.path.split(os.path.abspath(out))
    return os.path.join(d, f".{name}.part")


def finalize_cmd(webm: str, part: str, no_mic: bool, started: str | None = None) -> list[str]:
    """ffmpeg argv: webm -> m4a at `part`. -f mp4 since `part` ends in .part.

    `started` (UTC ISO 8601) becomes the creation_time tag, which dates the
    meeting folder on ingest; without it ingest falls back to the mtime.
    """
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", "-i", webm]
    if no_mic:
        cmd += ["-ac", "1", "-c:a", "aac", "-b:a", "96k"]
    else:
        cmd += ["-ac", "2", "-c:a", "aac", "-b:a", "128k", "-metadata", f"comment={CHANNEL_TAG}"]
    if started:
        cmd += ["-metadata", f"creation_time={started}"]
    return cmd + ["-f", "mp4", part]


def probe_duration(path: str) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", path], capture_output=True, text=True,
                             timeout=30).stdout.strip()
        return float(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ---------------------------------------------------------------- CDP

class CDPError(Exception):
    """The websocket dropped, timed out, or Runtime.evaluate failed."""


class CDPSession:
    """Minimal request/response CDP client; events are read and dropped."""

    def __init__(self, ws_url: str):
        from websockets.sync.client import connect  # deferred: --list-targets needs no websockets
        try:
            # max_size=None: a final stop() can return several MB of base64.
            # __enter__ is the context-manager form websockets >= 17.1 expects
            # (no legacy warning); close() below is its exit.
            self.ws = connect(ws_url, max_size=None, open_timeout=10).__enter__()
        except Exception as e:  # noqa: BLE001 - any connect failure is "no CDP"
            raise CDPError(f"cannot open {ws_url}: {e}") from e
        self.ids = itertools.count(1)

    def send(self, method: str, params: dict | None = None, timeout: float = CDP_TIMEOUT) -> dict:
        if method in FORBIDDEN_METHODS:  # D117: never navigate, open a tab or synthesize input
            raise JoinGuardError(f"refusing CDP {method}: whosaid never navigates, opens tabs or clicks")
        msg_id = next(self.ids)
        deadline = time.monotonic() + timeout
        try:
            self.ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise CDPError(f"{method}: no reply in {timeout:.0f}s")
                msg = json.loads(self.ws.recv(timeout=left))
                if msg.get("id") == msg_id:  # frames without our id are events
                    break
        except CDPError:
            raise
        except Exception as e:  # noqa: BLE001 - ConnectionClosed, TimeoutError, bad JSON
            raise CDPError(f"{method}: {type(e).__name__}: {e}") from e
        if "error" in msg:
            raise CDPError(f"{method}: {msg['error'].get('message', msg['error'])}")
        return msg.get("result", {})

    def evaluate(self, expression: str):
        """Runtime.evaluate returning the JS value; page exceptions raise CDPError."""
        res = self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                             "awaitPromise": True, "userGesture": True})
        if "exceptionDetails" in res:
            ex = res["exceptionDetails"]
            text = (ex.get("exception") or {}).get("description") or ex.get("text", "exception")
            raise CDPError(f"page exception: {text}")
        return (res.get("result") or {}).get("value")

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------- injected JS

# Installs window.__whosaidRec once (a second run returns the existing state, so
# a reconnect never starts a second MediaRecorder). __NO_MIC__, __MIC_ALWAYS__,
# __MUTE_SELECTOR__, __MUTE_POLL_MS__ and __MUTE_GATE__ are substituted.

# The mute gate as standalone JS, so a test can run it under node with stub buttons.
#   muteState(btn): true = muted, false = unmuted, null = no button (unknown)
#   micGain(state, micAlways): 0 only when muted and not --mic-always; unknown records (1)
MUTE_GATE_JS = r"""
const muteState = (btn) => {
  if (!btn) return null;
  const label = (btn.getAttribute('aria-label') || btn.getAttribute('title') || '').trim().toLowerCase();
  const dstate = (btn.getAttribute('data-state') || '').toLowerCase();
  if (dstate === 'mic-off' || /\bunmute\b/.test(label)) return true;
  if (dstate === 'mic' || dstate === 'mic-on' || /\bmute\b/.test(label)) return false;
  return null;  // a button we cannot read counts as unknown: record (fail-safe)
};
const micGain = (state, micAlways) => (!micAlways && state === true) ? 0 : 1;
"""

# D120: which of the page's WebAudio MediaStreamAudioDestinationNodes carry the
# remote call mix. Standalone so a test runs it under node with stub nodes.
#   nodes: the page's AudioNodes; sent: track ids sent on an RTCPeerConnection;
#   ownCtx: our recorder's context (skipped); ownMic: our getUserMedia stream.
# A context is "mic" when one of its MediaStreamAudioSourceNodes plays a capture
# track (getUserMedia settings carry echoCancellation/groupId) or a track made by
# a mic context (transitively). A context is "outgoing" when one of its
# destination tracks is sent on a peer connection, or it feeds an outgoing one.
# Candidates: live destination streams of contexts that are neither; of those,
# only the most downstream (a candidate feeding another candidate's context is
# dropped, so the same audio is never tapped twice).
PICK_JS = r"""
const pickWebAudio = (nodes, sent, ownCtx, ownMic) => {
  const has = (n) => typeof globalThis[n] === 'function';
  const isDest = (x) => has('MediaStreamAudioDestinationNode') && x instanceof MediaStreamAudioDestinationNode;
  const isSrc = (x) => has('MediaStreamAudioSourceNode') && x instanceof MediaStreamAudioSourceNode;
  const sentIds = new Set(sent || []);
  const ownMicIds = new Set(ownMic ? ownMic.getAudioTracks().map((t) => t.id) : []);
  const isMicTrack = (t) => {
    if (ownMicIds.has(t.id)) return true;
    try { const s = t.getSettings ? t.getSettings() : {}; return ('echoCancellation' in s) || !!s.groupId; }
    catch (e) { return false; }
  };
  const ctxs = new Map();
  for (const n of nodes) {
    let c; try { c = n.context; } catch (e) { continue; }  // prototype objects throw
    if (!c || c === ownCtx) continue;
    if (!ctxs.has(c)) ctxs.set(c, {srcs: [], dests: []});
    const g = ctxs.get(c);
    try {
      if (isSrc(n)) { for (const t of n.mediaStream.getAudioTracks()) if (!g.srcs.includes(t)) g.srcs.push(t); }
      else if (isDest(n) && !g.dests.includes(n)) g.dests.push(n);
    } catch (e) {}
  }
  const destCtx = new Map();  // track id -> the context that made it
  for (const [c, g] of ctxs) for (const d of g.dests) for (const t of d.stream.getAudioTracks()) destCtx.set(t.id, c);
  const mic = new Set(), out = new Set();
  for (const [c, g] of ctxs) if (g.dests.some((d) => d.stream.getAudioTracks().some((t) => sentIds.has(t.id)))) out.add(c);
  for (let changed = true; changed;) {
    changed = false;
    for (const [c, g] of ctxs) {
      if (!mic.has(c) && g.srcs.some((t) => isMicTrack(t) || mic.has(destCtx.get(t.id)))) { mic.add(c); changed = true; }
      if (out.has(c)) for (const t of g.srcs) { const up = destCtx.get(t.id); if (up && !out.has(up)) { out.add(up); changed = true; } }
    }
  }
  const cands = [];
  for (const [c, g] of ctxs) {
    if (mic.has(c) || out.has(c) || c.state === 'closed') continue;
    for (const d of g.dests) {
      const tr = d.stream.getAudioTracks().filter((t) => t.readyState === 'live');
      if (!tr.length || tr.some((t) => sentIds.has(t.id))) continue;
      cands.push({id: d.stream.id, stream: d.stream, ctx: c, tracks: tr.map((t) => t.id)});
    }
  }
  const candCtx = new Set(cands.map((x) => x.ctx));
  return cands.filter((x) => ![...ctxs].some(([c, g]) => c !== x.ctx && candCtx.has(c)
                                                && g.srcs.some((t) => x.tracks.includes(t.id))));
};
"""

# D120: creation hook. Runs in this document and (Page.addScriptToEvaluateOnNewDocument)
# in every later one, so nodes a reloaded Teams makes are seen without a heap walk.
# Wraps only factory methods and returns the very objects they made.
HOOK_JS = r"""
(() => {
  if (window.__whosaidHook) return true;
  const H = {nodes: [], sent: new Set()};
  const alive = (x) => { try { return x.context.state !== 'closed'; } catch (e) { return false; } };
  const keep = (n) => { H.nodes.push(n); if (H.nodes.length > 400) H.nodes = H.nodes.filter(alive).slice(-400); return n; };
  H.list = () => H.nodes.filter(alive);
  const wrap = (P, m, after) => {
    const orig = P && P[m];
    if (typeof orig !== 'function') return;
    P[m] = function (...a) { const r = orig.apply(this, a); try { after(r, a); } catch (e) {} return r; };
  };
  const AC = window.AudioContext && window.AudioContext.prototype;
  wrap(AC, 'createMediaStreamDestination', (r) => keep(r));
  wrap(AC, 'createMediaStreamSource', (r) => keep(r));
  const PC = window.RTCPeerConnection && window.RTCPeerConnection.prototype;
  wrap(PC, 'addTrack', (r, a) => { if (a[0] && a[0].id) H.sent.add(a[0].id); });
  wrap(PC, 'addTransceiver', (r, a) => { if (a[0] && a[0].id) H.sent.add(a[0].id); });
  const SN = window.RTCRtpSender && window.RTCRtpSender.prototype;
  wrap(SN, 'replaceTrack', (r, a) => { if (a[0] && a[0].id) H.sent.add(a[0].id); });
  Object.defineProperty(window, '__whosaidHook', {value: H, configurable: true});
  return true;
})()
"""

# Runtime.callFunctionOn body; `this` = the AudioNode heap array, arg = the RTCPeerConnection array.
TAP_FN = r"""function (pcs) {
  const R = window.__whosaidRec;
  if (!R || !R.tapWebAudio) return null;
  const sent = new Set();
  for (const pc of pcs || []) { try { for (const s of pc.getSenders()) if (s.track) sent.add(s.track.id); } catch (e) {} }
  const H = window.__whosaidHook;
  if (H) for (const id of H.sent) sent.add(id);
  const nodes = [...this, ...(H ? H.list() : [])];
  return R.tapWebAudio(nodes, [...sent]);
}"""

INSTALL_JS = r"""
(async () => {
  const noMic = __NO_MIC__;
  const micAlways = __MIC_ALWAYS__;
  __MUTE_GATE__
  __PICK_JS__
  if (window.__whosaidRec) return {installed: false, micOk: window.__whosaidRec.micOk,
                                   micError: window.__whosaidRec.micError};
  const R = {chunks: [], streams: new Set(), micOk: false, micError: null, micStream: null,
             muted: null, muteEvents: [], muteTimer: null, muteObs: null};
  window.__whosaidRec = R;
  const ctx = new AudioContext();
  if (ctx.state === 'suspended') { try { await ctx.resume(); } catch (e) {} }
  R.ctx = ctx;
  R.remote = ctx.createGain();
  const dest = ctx.createMediaStreamDestination();
  if (noMic) {
    R.remote.connect(dest);
  } else {
    // Merger inputs downmix to mono: input 0 = left = mic, input 1 = right = remote.
    const merger = ctx.createChannelMerger(2);
    R.remote.connect(merger, 0, 1);
    merger.connect(dest);
    // Mic -> gate -> left. The gate zeroes frames while muted (never drops them).
    R.micGate = ctx.createGain();
    R.micGate.connect(merger, 0, 0);
    let first = true;
    R.applyMute = () => {
      if (micAlways) return null;  // gate stays open; mute is not read or logged
      const st = muteState(document.querySelector('__MUTE_SELECTOR__'));
      R.micGate.gain.value = micGain(st, micAlways);
      if (first || st !== R.muted) R.muteEvents.push({t: Date.now(), muted: st});
      first = false;
      R.muted = st;
      return st;
    };
    R.applyMute();
    if (!micAlways) {
      R.muteTimer = setInterval(R.applyMute, __MUTE_POLL_MS__);
      // Timers throttle in background tabs; attribute changes still fire at once.
      try {
        R.muteObs = new MutationObserver(() => R.applyMute());
        R.muteObs.observe(document.documentElement, {subtree: true, childList: true,
                                                     attributes: true,
                                                     attributeFilter: ['aria-label', 'data-state', 'title']});
      } catch (e) {}
    }
    // An unanswered permission prompt never settles, so race it: after 8s record
    // with a silent left channel, and wire the mic in if it is granted later.
    const gum = navigator.mediaDevices.getUserMedia({audio: true}).then((s) => {
      R.micStream = s;
      ctx.createMediaStreamSource(s).connect(R.micGate);
      R.micOk = true; R.micError = null;
    }, (e) => {
      R.micError = String(e && (e.name || e.message) || e);  // left stays silent
    });
    await Promise.race([gum, new Promise((r) => setTimeout(() => {
      if (!R.micOk && !R.micError) R.micError = 'no answer to the mic permission prompt after 8s';
      r();
    }, 8000))]);
  }
  // Connect every element's MediaStream with audio once (keyed by stream id).
  R.scan = () => {
    for (const el of document.querySelectorAll('audio, video')) {
      const s = el.srcObject;
      if (!(s instanceof MediaStream) || !s.getAudioTracks().length || R.streams.has(s.id)) continue;
      try { ctx.createMediaStreamSource(s).connect(R.remote); R.streams.add(s.id); } catch (e) {}
    }
    return R.streams.size;
  };
  R.scan();
  // D120: right-channel level meter (dBFS of the remote bus) for the silence logic.
  R.meter = ctx.createAnalyser();
  R.meter.fftSize = 2048;
  R.remote.connect(R.meter);
  R.meterBuf = new Float32Array(R.meter.fftSize);
  R.peak = 0;
  R.meterTimer = setInterval(() => {
    R.meter.getFloatTimeDomainData(R.meterBuf);
    let s = 0; for (const x of R.meterBuf) s += x * x;
    R.peak = Math.max(R.peak, Math.sqrt(s / R.meterBuf.length));
  }, 200);
  R.level = () => {  // RMS since the last call, in dBFS (-120 floor); resets the peak
    const p = R.peak; R.peak = 0;
    return p > 1e-6 ? Math.max(-120, 20 * Math.log10(p)) : -120;
  };
  // D120: WebAudio tap. Element streams with a live, unmuted audio track count as "has element audio".
  R.webTaps = new Map();  // dest stream id -> source node into R.remote
  R.webMode = 'off';
  R.elementAudio = () => {
    for (const el of document.querySelectorAll('audio, video')) {
      const s = el.srcObject;
      if (s instanceof MediaStream && s.getAudioTracks().some((t) => t.readyState === 'live')) return true;
    }
    return false;
  };
  // nodes: an array of the page's AudioNodes (from queryObjects and/or the creation hook).
  R.tapWebAudio = (nodes, pcs) => {
    const picks = pickWebAudio(nodes || [], pcs || [], ctx, R.micStream);
    const added = [];
    for (const p of picks) {
      if (R.webTaps.has(p.id)) continue;
      try { const src = ctx.createMediaStreamSource(p.stream); src.connect(R.remote); R.webTaps.set(p.id, src); added.push(p.id); } catch (e) {}
    }
    // Drop taps whose track ended (Teams rebuilds its graph on device change).
    for (const [id, src] of R.webTaps) {
      const live = src.mediaStream.getAudioTracks().some((t) => t.readyState === 'live');
      if (!live) { try { src.disconnect(); } catch (e) {} R.webTaps.delete(id); }
    }
    return {added, taps: [...R.webTaps.keys()], candidates: picks.length};
  };
  R.hooked = () => (window.__whosaidHook ? window.__whosaidHook.list() : []);
  const mr = new MediaRecorder(dest.stream, {mimeType: 'audio/webm;codecs=opus'});
  mr.ondataavailable = (ev) => { if (ev.data && ev.data.size) R.chunks.push(ev.data); };
  R.mr = mr;
  mr.start(1000);  // 1s slices: a closed tab loses at most ~1 slice + 1 drain
  // Queued chunks as one base64 string ('' when none); the queue is cleared.
  R.drain = async () => {
    const parts = R.chunks.splice(0);
    if (!parts.length) return '';
    const url = await new Promise((ok, bad) => {
      const fr = new FileReader();
      fr.onload = () => ok(fr.result);
      fr.onerror = () => bad(fr.error);
      fr.readAsDataURL(new Blob(parts));
    });
    return url.slice(url.indexOf(',') + 1);
  };
  R.poll = (sel) => ({
    muted: R.applyMute ? R.applyMute() : null,  // also a backstop for a throttled timer
    muteEvents: R.muteEvents.splice(0),
    inCall: sel ? !!document.querySelector(sel) : null,
    remoteStreams: R.scan(),
    elementAudio: R.elementAudio(),
    webTaps: R.webTaps.size,
    remoteDb: R.level(),
    micOk: R.micOk,
    micError: R.micError,
    recorder: R.mr.state,
  });
  // The only click whosaid makes: --leave on a hang-up control (never Join; D117).
  R.click = (sel) => { const el = sel && document.querySelector(sel); if (el) el.click(); return !!el; };
  // Stop after the final dataavailable (onstop follows it), release the mic,
  // close the context, and hand back whatever is still queued.
  R.stop = async () => {
    if (R.mr.state !== 'inactive') {
      await new Promise((ok) => { R.mr.onstop = ok; R.mr.stop(); });
    }
    if (R.muteTimer) clearInterval(R.muteTimer);
    if (R.meterTimer) clearInterval(R.meterTimer);
    if (R.muteObs) R.muteObs.disconnect();
    if (R.micStream) R.micStream.getTracks().forEach((t) => t.stop());
    try { await R.ctx.close(); } catch (e) {}
    const rest = await R.drain();
    delete window.__whosaidRec;
    return rest;
  };
  return {installed: true, micOk: R.micOk, micError: R.micError, micAlways, muted: R.muted};
})()
"""


def install_js(no_mic: bool, mic_always: bool = False) -> str:
    return (INSTALL_JS.replace("__MUTE_GATE__", MUTE_GATE_JS.strip())
            .replace("__PICK_JS__", PICK_JS.strip())
            .replace("__NO_MIC__", "true" if no_mic else "false")
            .replace("__MIC_ALWAYS__", "true" if mic_always else "false")
            .replace("__MUTE_SELECTOR__", MUTE_SELECTOR)
            .replace("__MUTE_POLL_MS__", str(MUTE_POLL_MS)))


def mute_event_line(ev: dict, start_ms: float | None = None) -> str:
    """One log line for a mute transition from the injected gate.

    ev = {"t": epoch ms, "muted": true|false|null}. start_ms (epoch ms of the
    capture start) adds the offset into the recording.
    """
    t = ev.get("t")
    when, off = "?", ""
    if isinstance(t, (int, float)):
        when = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t / 1000)) + f".{int(t % 1000):03d}"
        if start_ms:
            off = f" (+{max(0.0, t - start_ms) / 1000:.1f}s)"
    state = {True: "muted: left channel silenced",
             False: "unmuted: recording the mic",
             None: "mute state unknown (no mic button): recording the mic"}.get(ev.get("muted"), "?")
    return f"mic {state} at {when}{off}"


def in_call_js(selector: str) -> str:
    """Standalone in-call probe for --wait-for-call (no recorder injected yet)."""
    return f"!!document.querySelector({json.dumps(selector)})"


def poll_js(selector: str | None) -> str:
    # null when the recorder is gone (reload / SPA navigation): the caller re-injects.
    return f"(window.__whosaidRec ? window.__whosaidRec.poll({json.dumps(selector)}) : null)"


DRAIN_JS = "(window.__whosaidRec ? window.__whosaidRec.drain() : '')"
STOP_JS = "(window.__whosaidRec ? window.__whosaidRec.stop() : '')"


def click_js(selector: str) -> str:
    assert_no_join_selector(selector)
    return f"window.__whosaidRec.click({json.dumps(selector)})"


def call_probe_js(hangup: str | None) -> str:
    """Read-only call-UI probe for --call-tabs: hang-up control, call stage, presence text."""
    return ("(() => { const q = (s) => !!(s && document.querySelector(s));"
            f" const p = document.querySelector({json.dumps(PRESENCE_SELECTOR)});"
            f" return {{hangup: q({json.dumps(hangup)}), stage: q({json.dumps(STAGE_SELECTOR)}),"
            " presence: p ? (p.getAttribute('aria-label') || '') : null}; })()")


def is_call_tab(probe: dict | None) -> bool:
    """A tab is in a call only when it shows call UI (hang-up control or call stage).
    The profile presence "In a call" is account-wide and never counts (D117/D120)."""
    return bool(probe and (probe.get("hangup") or probe.get("stage")))


def webaudio_scan(cdp: "CDPSession") -> dict | None:
    """Heap-walk the page's AudioNodes (+ peer connections) and tap the remote mixes.
    None when the page has no recorder or the walk is unsupported."""
    def proto(expr: str) -> str | None:
        r = cdp.send("Runtime.evaluate", {"expression": f"typeof {expr.split('.')[0]} === 'function' ? {expr} : null",
                                          "objectGroup": QO_GROUP})
        return ((r or {}).get("result") or {}).get("objectId")

    try:
        an = proto("AudioNode.prototype")
        if not an:
            return None
        nodes = ((cdp.send("Runtime.queryObjects", {"prototypeObjectId": an, "objectGroup": QO_GROUP})
                  or {}).get("objects") or {}).get("objectId")
        if not nodes:
            return None
        args = []
        pp = proto("RTCPeerConnection.prototype")
        if pp:
            pcs = ((cdp.send("Runtime.queryObjects", {"prototypeObjectId": pp, "objectGroup": QO_GROUP})
                    or {}).get("objects") or {}).get("objectId")
            if pcs:
                args = [{"objectId": pcs}]
        res = cdp.send("Runtime.callFunctionOn", {"objectId": nodes, "functionDeclaration": TAP_FN,
                                                  "arguments": args, "returnByValue": True,
                                                  "awaitPromise": True}) or {}
        if "exceptionDetails" in res:
            raise CDPError(f"page exception: {res['exceptionDetails'].get('text', 'exception')}")
        return (res.get("result") or {}).get("value")
    finally:
        try:
            cdp.send("Runtime.releaseObjectGroup", {"objectGroup": QO_GROUP}, timeout=5)
        except CDPError:
            pass


# ------------------------------------------------------------ silence guard

class SilenceGuard:
    """One alert when the right channel stays below SILENT_DB for alert_s while
    the call UI shows. Re-arms after recover_s of signal. Unknown levels (None)
    and polls outside a call reset the silent stretch without alerting."""

    def __init__(self, alert_s: float = SILENCE_ALERT_S, floor_db: float = SILENT_DB, recover_s: float = 10.0):
        self.alert_s, self.floor_db, self.recover_s = alert_s, floor_db, recover_s
        self.silent_since: float | None = None
        self.loud_since: float | None = None
        self.fired = False
        self.alerts = 0

    def update(self, now: float, in_call: bool, db: float | None) -> str | None:
        """'alert' once per silent stretch, 'recovered' when re-armed, else None."""
        if db is None or not in_call:
            self.silent_since = None
            return None
        if db < self.floor_db:
            self.loud_since = None
            if self.silent_since is None:
                self.silent_since = now
            if not self.fired and now - self.silent_since >= self.alert_s:
                self.fired = True
                self.alerts += 1
                return "alert"
            return None
        self.silent_since = None
        if self.fired:
            if self.loud_since is None:
                self.loud_since = now
            if now - self.loud_since >= self.recover_s:
                self.fired = False
                self.loud_since = None
                return "recovered"
        return None


def alert_hooks() -> list[list[str]]:
    """argv templates run on a silence alert ({title}, {msg} substituted).
    WHOSAID_ALERT_HOOKS: a JSON list of argv lists, or "off". Default: the desk
    harness notifier and a DECISIONS desk message, when those tools exist."""
    env = os.environ.get("WHOSAID_ALERT_HOOKS")
    if env is not None:
        if env.strip().lower() in ("", "off", "none", "0"):
            return []
        try:
            hooks = json.loads(env)
            return [list(map(str, h)) for h in hooks if isinstance(h, list) and h]
        except ValueError:
            log(f"warning: WHOSAID_ALERT_HOOKS is not JSON; no alert hooks")
            return []
    home = os.path.expanduser("~")
    out = []
    un = os.path.join(home, "dev/desks/jobs/urgent-notify")
    if os.access(un, os.X_OK):
        out.append([un, "--title", "{title}", "--msg", "{msg}", "--key", "{key}"])
    ds = os.path.join(home, "dev/desks/bin/desk-send")
    if os.access(ds, os.X_OK):
        out.append([ds, "DECISIONS", "{title}: {msg}"])
    return out


def run_alert_hooks(title: str, msg: str, key: str) -> int:
    """Start every hook detached (never blocks the recorder); returns how many started."""
    home = os.path.expanduser("~")
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([os.path.join(home, ".bun/bin"), os.path.join(home, "homebrew/bin"),
                                   "/opt/homebrew/bin", env.get("PATH", "/usr/bin:/bin")])
    env.setdefault("DESK_NAME", "whosaid")
    n = 0
    for h in alert_hooks():
        argv = [a.replace("{title}", title).replace("{msg}", msg).replace("{key}", key) for a in h]
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=env, start_new_session=True)
            n += 1
        except OSError as e:
            log(f"warning: alert hook {argv[0]} failed: {e}")
    return n


# ---------------------------------------------------------------- main

def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="record_browser.py",
                                description="Record a browser meeting tab over CDP.")
    p.add_argument("--out")
    p.add_argument("--list-targets", action="store_true")
    p.add_argument("--cdp-host", default="127.0.0.1")
    p.add_argument("--cdp-port", type=int, default=9222)
    p.add_argument("--target")
    p.add_argument("--leave-selector")
    p.add_argument("--max-seconds", type=float, default=10800)
    p.add_argument("--no-mic", action="store_true")
    p.add_argument("--mic-always", action="store_true",
                   help="record the mic even while the meeting shows it muted")
    p.add_argument("--leave", action="store_true")
    # Floats so tests can run the loop fast.
    p.add_argument("--poll-seconds", type=float, default=2.0)
    p.add_argument("--drain-seconds", type=float, default=2.0)
    p.add_argument("--arm-seconds", type=float, default=60.0)
    p.add_argument("--wait-for-call", action="store_true")
    p.add_argument("--wait-poll-seconds", type=float, default=4.0)
    p.add_argument("--webaudio", choices=("auto", "on", "off"), default="auto",
                   help="tap the page's WebAudio call mix (auto: when no element carries audio or R is silent)")
    p.add_argument("--reconnect-seconds", type=float, default=180.0,
                   help="after a dropped CDP connection, retry this long (0 = stop at once, the old behavior)")
    p.add_argument("--silence-alert-seconds", type=float, default=SILENCE_ALERT_S,
                   help=f"alert once when R stays below {SILENT_DB:.0f} dB this long in a call")
    p.add_argument("--record-policy", choices=RECORD_POLICIES, default="all",
                   help="with --wait-for-call: group-only records only calls with 3+ participants "
                        "(a 1:1 or an unreadable count is skipped)")
    p.add_argument("--allow-once-file",
                   help="group-only: a pending grant here lets the next 1:1 be recorded once (consumed)")
    p.add_argument("--participants", action="store_true",
                   help="--call-tabs: also read each call tab's participant count (read-only)")
    p.add_argument("--call-tabs", action="store_true", help="list tabs that show call UI, then exit (read-only)")
    p.add_argument("--json", action="store_true", help="--call-tabs: JSON output")
    a = p.parse_args(argv)
    if not a.list_targets and not a.call_tabs and not a.out:
        p.error("--out is required (or --list-targets / --call-tabs)")
    if a.reconnect_seconds < 0 or a.silence_alert_seconds <= 0:
        p.error("--reconnect-seconds must be >= 0 and --silence-alert-seconds > 0")
    if a.leave_selector:
        try:
            assert_no_join_selector(a.leave_selector)
        except JoinGuardError as e:
            p.error(str(e))
    if a.target:
        try:
            assert_no_join_url(a.target)
        except JoinGuardError as e:
            p.error(str(e))
    if min(a.poll_seconds, a.drain_seconds, a.max_seconds, a.wait_poll_seconds) <= 0:
        p.error("--poll-seconds, --drain-seconds, --max-seconds and --wait-poll-seconds must be > 0")
    if a.no_mic and a.mic_always:
        p.error("--no-mic and --mic-always conflict")
    if a.wait_for_call and a.list_targets:
        p.error("--wait-for-call does not apply to --list-targets")
    if a.record_policy != "all" and not a.wait_for_call:
        p.error("--record-policy group-only needs --wait-for-call")
    if a.allow_once_file and a.record_policy == "all":
        p.error("--allow-once-file only applies with --record-policy group-only")
    return a


EBML_MAGIC = b"\x1a\x45\xdf\xa3"


def split_segments(webm: str) -> list[str]:
    """A capture.webm that holds several recorder segments (D120 re-inject after a
    reload/reconnect starts a new EBML document) -> one file per segment. ffmpeg reads
    only part of concatenated EBML documents, so each is decoded on its own."""
    data = open(webm, "rb").read()
    cuts, i = [], data.find(EBML_MAGIC)
    while i >= 0:
        if b"webm" in data[i:i + 64]:  # a real header carries DocType "webm"; skip look-alike audio bytes
            cuts.append(i)
        i = data.find(EBML_MAGIC, i + 1)
    if len(cuts) <= 1:
        return [webm]
    if cuts[0] != 0:
        cuts.insert(0, 0)
    paths = []
    for n, (a, b) in enumerate(zip(cuts, cuts[1:] + [len(data)])):
        p = f"{webm}.seg{n}.webm"
        with open(p, "wb") as f:
            f.write(data[a:b])
        paths.append(p)
    return paths


def flatten(webm: str, wav: str) -> int:
    """Decode every segment to 48 kHz stereo WAV and concatenate them -> wav. Returns segments joined (0 = failed)."""
    segs = split_segments(webm)
    wavs = []
    for p in segs:
        w = p + ".wav"
        rc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", p, "-ar", "48000",
                             "-ac", "2", "-c:a", "pcm_s16le", "-f", "wav", w], stdin=subprocess.DEVNULL).returncode
        if rc == 0 and os.path.exists(w) and os.path.getsize(w) > 44:
            wavs.append(w)
    if not wavs:
        return 0
    lst = wav + ".txt"
    with open(lst, "w") as f:
        f.writelines(f"file '{w}'\n" for w in wavs)
    rc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
                         "-i", lst, "-c", "copy", wav], stdin=subprocess.DEVNULL).returncode
    for p in [lst] + wavs + [p for p in segs if p != webm]:
        try:
            os.remove(p)
        except OSError:
            pass
    return len(wavs) if rc == 0 else 0


def finalize(webm: str, out: str, no_mic: bool, elapsed: float, started: str | None = None,
             segments: int = 1) -> int:
    """webm -> --out via a .part sibling. Returns the exit code for "no file"."""
    if not os.path.exists(webm) or os.path.getsize(webm) == 0:
        log("nothing captured; no file written")
        return EXIT_EMPTY
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    part = part_path(out)
    src = webm
    if segments > 1:
        flat = webm + ".flat.wav"
        n = flatten(webm, flat)
        if n:
            src = flat
            log(f"joined {n} recorder segments")
        else:
            log("warning: could not join recorder segments; converting as is")
    rc = subprocess.run(finalize_cmd(src, part, no_mic, started), stdin=subprocess.DEVNULL).returncode
    if rc != 0 or not os.path.exists(part) or os.path.getsize(part) == 0:
        if os.path.exists(part):
            os.remove(part)
        # Keep the raw capture so nothing is lost; the caller's tmpdir cleanup skips it.
        keep = os.path.join(os.path.dirname(os.path.abspath(out)),
                            f".{os.path.basename(out)}.webm.part")
        shutil.move(webm, keep)
        log(f"ffmpeg failed (rc {rc}); raw capture kept at {keep}")
        return EXIT_EMPTY
    os.replace(part, out)
    dur = probe_duration(out) or elapsed
    log(f"captured {dur:.0f}s -> {os.path.abspath(out)}")
    return EXIT_OK


def wait_candidates(targets: list[dict], target: str | None, leave_selector: str | None) -> list[tuple[dict, str]]:
    """(page, in-call selector) pairs --wait-for-call probes on one poll."""
    out = []
    for p in pages_only(targets):
        url = p.get("url", "")
        if target and not (p.get("id") == target or target in url):
            continue
        sel = leave_selector or provider_selector(url)
        if sel and p.get("webSocketDebuggerUrl"):
            out.append((p, sel))
    return out


def page_in_call(page: dict, selector: str) -> bool:
    """One short CDP session: does the page show its in-call element right now?"""
    try:
        cdp = CDPSession(page["webSocketDebuggerUrl"])
    except CDPError:
        return False
    try:
        return bool(cdp.evaluate(in_call_js(selector)))
    except CDPError:
        return False
    finally:
        cdp.close()


# ------------------------------------------------------- D120 durability

ALIVE_NAME = "alive"  # touched every loop: `whosaid live` keeps following through a reconnect


def touch(path: str) -> None:
    try:
        with open(path, "a"):
            pass
        os.utime(path, None)
    except OSError:
        pass


def inject(cdp: "CDPSession", a: argparse.Namespace) -> dict:
    """Creation hook (this document + every new one), then the recorder. Idempotent."""
    if a.webaudio != "off":
        try:
            cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": HOOK_JS})
        except CDPError as e:
            log(f"warning: cannot register the WebAudio hook for reloads ({e})")
        try:
            cdp.evaluate(HOOK_JS)
        except CDPError as e:
            log(f"warning: WebAudio hook failed ({e})")
    return cdp.evaluate(install_js(a.no_mic, a.mic_always)) or {}


class WebAudioState:
    """When to heap-walk for the page's WebAudio call mix.

    auto: once no <audio>/<video> carries live audio, or the right channel has
    been below SILENT_DB for WEBAUDIO_SILENT_S; then every WEBAUDIO_SCAN_S while
    either holds (new nodes, rebuilt graphs). on: every WEBAUDIO_SCAN_S. off: never.
    """

    def __init__(self, mode: str = "auto", scan_s: float = WEBAUDIO_SCAN_S, silent_s: float = WEBAUDIO_SILENT_S):
        self.mode, self.scan_s, self.silent_s = mode, scan_s, silent_s
        self.reset()

    def reset(self, force: bool = False) -> None:
        self.last_scan: float | None = None
        self.silent_since: float | None = None
        self.force = force  # after a reconnect: scan at the first poll, the new tab's graph is unknown

    def due(self, now: float, element_audio: bool, db: float | None, taps: int = 0) -> bool:
        if self.mode == "off":
            return False
        if getattr(self, "force", False):
            self.force = False
            self.last_scan = now
            return True
        if db is not None and db < SILENT_DB:
            if self.silent_since is None:
                self.silent_since = now
        else:
            self.silent_since = None
        silent = self.silent_since is not None and now - self.silent_since >= self.silent_s
        want = self.mode == "on" or not element_audio or silent or taps > 0
        if not want:
            return False
        if self.last_scan is not None and now - self.last_scan < self.scan_s:
            return False
        self.last_scan = now
        return True


def find_call_tab(targets: list[dict], probe, leave_selector: str | None = None) -> dict | None:
    """The meeting page that shows call UI. probe(page, hangup_sel) -> call_probe_js dict."""
    for p in pages_only(targets):
        sel = leave_selector or provider_selector(p.get("url", ""))
        if not sel or not p.get("webSocketDebuggerUrl"):
            continue
        if is_call_tab(probe(p, sel)):
            return p
    return None


def probe_page(page: dict, hangup: str | None) -> dict | None:
    try:
        cdp = CDPSession(page["webSocketDebuggerUrl"])
    except (CDPError, KeyError):
        return None
    try:
        return cdp.evaluate(call_probe_js(hangup))
    except CDPError:
        return None
    finally:
        cdp.close()


def reconnect(a: argparse.Namespace, page: dict, stop: dict, alive: str | None = None,
              fetch=None, probe=None, connect=None) -> tuple["CDPSession", dict] | None:
    """After a dropped websocket: the same target if it is back, else the meeting tab
    that shows call UI (a restarted lad Chrome has new target ids). Never opens a tab.
    None after --reconnect-seconds or a signal."""
    fetch = fetch or (lambda: fetch_targets(a.cdp_host, a.cdp_port))
    probe = probe or probe_page
    connect = connect or CDPSession
    deadline = time.monotonic() + a.reconnect_seconds
    log(f"reconnecting for up to {a.reconnect_seconds:.0f}s (same tab, else the tab in a call)")
    while stop["sig"] is None and time.monotonic() < deadline:
        if alive:
            touch(alive)
        try:
            targets = fetch()
        except (OSError, ValueError):
            targets = []
        same = [p for p in pages_only(targets) if p.get("id") == page.get("id") and p.get("webSocketDebuggerUrl")]
        cand = same[0] if same else find_call_tab(targets, probe, a.leave_selector)
        if cand:
            try:
                c = connect(cand["webSocketDebuggerUrl"])
                log(f"reconnected to {cand.get('id')}: {cand.get('title', '')}")
                return c, cand
            except CDPError as e:
                log(f"reconnect to {cand.get('id')} failed: {e}")
        end = time.monotonic() + min(2.0, a.wait_poll_seconds)
        while stop["sig"] is None and time.monotonic() < end:
            time.sleep(0.1)
    log("gave up reconnecting")
    return None


def cmd_call_tabs(a: argparse.Namespace) -> int:
    """`whosaid live tabs`: every page with its call-UI probe. Read-only."""
    try:
        targets = fetch_targets(a.cdp_host, a.cdp_port)
    except (OSError, ValueError) as e:
        out = {"ok": False, "error": f"CDP at {a.cdp_host}:{a.cdp_port} not reachable ({e})", "tabs": [], "in_call": []}
        print(json.dumps(out, indent=1) if a.json else f"live tabs: {out['error']}")
        return EXIT_NO_CDP
    tabs = []
    for p in pages_only(targets):
        sel = provider_selector(p.get("url", ""))
        pr = probe_page(p, sel) if sel else None
        row = {"id": p.get("id"), "title": p.get("title", ""), "url": p.get("url", ""),
               "meeting_host": bool(sel), "hangup": bool(pr and pr.get("hangup")),
               "stage": bool(pr and pr.get("stage")), "presence": (pr or {}).get("presence"),
               "in_call": is_call_tab(pr)}
        if getattr(a, "participants", False) and row["in_call"]:
            row["participants"] = page_call_info(p, sel)[1]  # read-only; None = unknown
        tabs.append(row)
    out = {"ok": True, "tabs": tabs, "in_call": [t["id"] for t in tabs if t["in_call"]],
           "note": "in_call = the tab shows call UI (hang-up control or call stage); the profile "
                   "presence 'In a call' is account-wide and does not count"}
    if a.json:
        print(json.dumps(out, indent=1))
    else:
        for t in tabs:
            mark = "IN CALL" if t["in_call"] else ("-" if t["meeting_host"] else " ")
            extra = f"\tparticipants={t['participants']}" if "participants" in t else ""
            print(f"{mark:7}\t{t['id']}\t{t['title'][:60]}\t{t['url'][:80]}{extra}")
        print(f"{len(out['in_call'])} tab(s) in a call")
    return EXIT_OK


# ------------------------------------------------------- D155 record policy
#
# --record-policy all (default): any call the tab shows is recorded (unchanged).
# --record-policy group-only: record only a call with 3+ participants. 2 is a 1:1 and
# is skipped whatever the tab/meeting title says; an unreadable count is skipped too.
# --allow-once-file F (written by `whosaid autorecord allow-once`): the next 1:1 is
# recorded once; the file is consumed (removed) at that moment.

RECORD_POLICIES = ("all", "group-only")
GROUP_MIN = 3

# Participant count, read only from the call's own People/roster control and the open
# roster panel (never the chat list, whose "N people" labels would miscount a 1:1).
# The number includes the user. null = unknown (-> not recorded under group-only).
PARTICIPANTS_JS = r"""(() => {
  const re = /(\d+)\s*(participants?|people|attendees?)/i;
  const nums = [];
  const btns = document.querySelectorAll('#roster-button,[data-tid="roster-button"],[data-tid="calling-roster-button"],[data-tid="call-roster-button"]');
  for (const el of btns) {
    const t = (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.textContent || '');
    const m = t.match(re) || (el.textContent || '').match(/\b(\d{1,4})\b/);
    if (m) nums.push(parseInt(m[1], 10));
  }
  const items = document.querySelectorAll('[data-tid^="participantsInCall-"] [role="treeitem"][data-cid="roster-participant"],[data-cid="roster-participant"]');
  if (items.length) nums.push(items.length);
  const ok = nums.filter((n) => Number.isFinite(n) && n > 0);
  return ok.length ? Math.max(...ok) : null;
})()"""


def call_info_js(selector: str) -> str:
    """In-call probe plus participant count for --record-policy group-only."""
    return (f"(() => ({{in_call: !!document.querySelector({json.dumps(selector)}),"
            f" participants: {PARTICIPANTS_JS}}}))()")


def page_call_info(page: dict, selector: str) -> tuple[bool, int | None]:
    """One short CDP session: (in call?, participant count or None)."""
    try:
        cdp = CDPSession(page["webSocketDebuggerUrl"])
    except CDPError:
        return False, None
    try:
        r = cdp.evaluate(call_info_js(selector)) or {}
    except CDPError:
        return False, None
    finally:
        cdp.close()
    n = r.get("participants") if isinstance(r, dict) else None
    n = int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0 else None
    return bool(isinstance(r, dict) and r.get("in_call")), n


def allow_once_pending(path: str | None, now: float | None = None) -> bool:
    """True while an unexpired allow-once file exists (no side effects)."""
    if not path:
        return False
    try:
        data = json.loads(open(path).read())
    except (OSError, ValueError):
        return False
    until = data.get("until") if isinstance(data, dict) else None
    return isinstance(until, (int, float)) and until > (time.time() if now is None else now)


def consume_allow_once(path: str | None, now: float | None = None) -> bool:
    """Use the allow-once grant: True (and the file is gone) if one was pending.
    An expired file is removed and counts as no grant. Atomic: one taker wins."""
    if not path or not os.path.exists(path):
        return False
    pending = allow_once_pending(path, now)
    taken = f"{path}.{os.getpid()}.taken"
    try:
        os.replace(path, taken)
    except OSError:
        return False  # someone else took it
    try:
        os.unlink(taken)
    except OSError:
        pass
    return pending


def policy_decision(policy: str, participants: int | None, allow_once: str | None = None,
                    now: float | None = None) -> tuple[bool, str]:
    """(record?, reason). group-only consumes the allow-once grant only for a 1:1."""
    if policy != "group-only":
        return True, "policy all"
    if participants is None:
        return False, "participant count unknown"
    if participants >= GROUP_MIN:
        return True, f"{participants} participants"
    if consume_allow_once(allow_once, now):
        return True, f"{participants} participants (1:1), allowed once by `whosaid autorecord allow-once`"
    return False, f"{participants} participants (1:1)"


def wait_for_call(a: argparse.Namespace, stop: dict) -> dict | None:
    """Block until a meeting page is in a call; None if a signal arrived first."""
    log(f"waiting for a meeting tab to join a call (CDP port {a.cdp_port}); Ctrl-C to give up.")
    policy = getattr(a, "record_policy", "all") or "all"
    if policy != "all":
        log(f"record policy {policy}: only calls with {GROUP_MIN}+ participants are captured.")
    skipped: dict[str, str] = {}  # page id -> last skip reason logged (one line per change)
    cdp_down = False
    while stop["sig"] is None:
        try:
            targets = fetch_targets(a.cdp_host, a.cdp_port)
            if cdp_down:
                log(f"CDP at {a.cdp_host}:{a.cdp_port} is reachable again.")
            cdp_down = False
        except (OSError, ValueError) as e:
            if not cdp_down:
                log(f"CDP at {a.cdp_host}:{a.cdp_port} is not reachable yet ({e}); still waiting. "
                    f"The browser needs --remote-debugging-port={a.cdp_port}.")
            cdp_down = True
            targets = []
        for page, sel in wait_candidates(targets, a.target, a.leave_selector):
            if stop["sig"] is not None:
                break
            if policy == "all":
                if page_in_call(page, sel):
                    log(f"{page.get('title', '') or page.get('url', '')} is in a call; starting.")
                    return page
                continue
            in_call, n = page_call_info(page, sel)
            pid = page.get("id") or page.get("url", "")
            if not in_call:
                skipped.pop(pid, None)
                continue
            ok, why = policy_decision(policy, n, getattr(a, "allow_once_file", None))
            name = page.get('title', '') or page.get('url', '')
            if ok:
                log(f"{name} is in a call ({why}); starting.")
                return page
            if skipped.get(pid) != why:
                skipped[pid] = why
                log(f"{name} is in a call; not capturing it: {why} (record policy {policy}).")
        deadline = time.monotonic() + a.wait_poll_seconds
        while stop["sig"] is None and time.monotonic() < deadline:
            time.sleep(0.1)
    return None


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)

    stop = {"sig": None}

    def on_signal(signum, _frame):
        stop["sig"] = signum  # checked by the loops; never raise mid-I/O

    if a.call_tabs:
        return cmd_call_tabs(a)

    if a.wait_for_call:
        signal.signal(signal.SIGINT, on_signal)
        signal.signal(signal.SIGTERM, on_signal)
        found = wait_for_call(a, stop)
        if found is None:
            log("stopped while waiting for a call; nothing recorded.")
            return EXIT_OK
        # Re-read the target list so the page's websocket URL is current.
        a.target = found.get("id")

    try:
        targets = fetch_targets(a.cdp_host, a.cdp_port)
    except (OSError, ValueError) as e:
        log(f"cannot reach CDP at {a.cdp_host}:{a.cdp_port} ({e}); start the browser "
            f"with --remote-debugging-port={a.cdp_port}")
        return EXIT_NO_CDP

    if a.list_targets:
        for t in pages_only(targets):
            print(format_target(t))
        return EXIT_OK

    try:
        page = select_target(targets, a.target)
    except SelectionError as e:
        log(str(e))
        for t in e.candidates:
            print(format_target(t), file=sys.stderr)
        return EXIT_NO_CDP
    ws_url = page.get("webSocketDebuggerUrl")
    if not ws_url:
        log(f"target {page.get('id')} has no webSocketDebuggerUrl (another debugger attached?)")
        return EXIT_NO_CDP

    selector = a.leave_selector or provider_selector(page.get("url", ""))
    log(f"target {page.get('id')}: {page.get('title', '')} <{page.get('url', '')}>")
    if not selector:
        log("no in-call selector for this host (pass --leave-selector); "
            "stop with Ctrl-C or --max-seconds")

    try:
        cdp = CDPSession(ws_url)
    except CDPError as e:
        log(str(e))
        return EXIT_NO_CDP

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    tmpdir = tempfile.mkdtemp(prefix="whosaid-browser-")
    webm = os.path.join(tmpdir, "capture.webm")
    alive = os.path.join(tmpdir, ALIVE_NAME)
    start = time.monotonic()
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    reason = None
    sess = {"cdp": cdp, "page": page}
    try:
        start_ms = time.time() * 1000
        try:
            info = inject(cdp, a)
        except CDPError as e:
            log(f"recorder injection failed: {e}")
            return EXIT_NO_CDP
        if not a.no_mic and not info.get("micOk"):
            log(f"warning: mic unavailable ({info.get('micError')}); left channel will be silent")
        log("recording" + (" (no mic)" if a.no_mic else " (L=mic, R=tab audio)"))
        if not a.no_mic:
            log("mic always on (--mic-always): meeting mute is ignored" if a.mic_always
                else "mic follows meeting mute: silenced while muted")

        tracker = CallTracker(a.arm_seconds, start)
        if a.wait_for_call:
            tracker.armed = True  # the wait already saw the in-call element
        guard = SilenceGuard(a.silence_alert_seconds)
        wa = WebAudioState(a.webaudio)
        grace_until = 0.0
        segments = 1
        streams_seen = 0
        stream_warned = False
        next_poll = next_drain = start
        with open(webm, "ab") as fh:
            def drain(js: str) -> None:
                data = sess["cdp"].evaluate(js)
                if data:
                    fh.write(base64.b64decode(data))
                    fh.flush()

            while True:
                try:
                    while True:
                        now = time.monotonic()
                        touch(alive)
                        if stop["sig"] is not None:
                            reason = "interrupted"
                            break
                        if now - start >= a.max_seconds:
                            reason = "max-seconds"
                            if a.leave and selector:
                                clicked = sess["cdp"].evaluate(click_js(selector))
                                log("left the call" if clicked else "warning: --leave: in-call element not found")
                            break
                        if now >= next_poll:
                            next_poll = now + a.poll_seconds
                            st = sess["cdp"].evaluate(poll_js(selector))
                            if st is None:  # reload / SPA navigation dropped the recorder
                                log("recorder gone from the page (reload or navigation); re-injecting")
                                inject(sess["cdp"], a)
                                segments += 1
                                wa.reset()
                                grace_until = now + RELOAD_GRACE_S
                                continue
                            for ev in st.get("muteEvents") or []:
                                log(mute_event_line(ev, start_ms))
                            streams_seen = max(streams_seen, int(st.get("remoteStreams") or 0))
                            in_call = bool(st.get("inCall"))
                            if in_call:
                                grace_until = 0.0  # call UI is back: a later hang-up ends the call as usual
                            if selector and (in_call or now >= grace_until) and tracker.update(in_call):
                                reason = "call-ended"
                                break
                            if selector and tracker.arm_warning_due(now):
                                log(f"warning: in-call element not seen in {a.arm_seconds:.0f}s; "
                                    "auto-stop is off, stop with Ctrl-C or --max-seconds")
                            db = st.get("remoteDb")
                            db = float(db) if isinstance(db, (int, float)) else None
                            if wa.due(now, bool(st.get("elementAudio")), db, int(st.get("webTaps") or 0)):
                                try:
                                    res = webaudio_scan(sess["cdp"])
                                except JoinGuardError:
                                    raise
                                except CDPError as e:
                                    if "page exception" not in str(e):
                                        raise
                                    res = None
                                    log(f"warning: WebAudio scan failed: {e}")
                                if res and res.get("added"):
                                    log(f"WebAudio tap: right channel now also records the page's call mix "
                                        f"({', '.join(x[:8] for x in res['added'])}; {len(res.get('taps') or [])} tap(s))")
                                    streams_seen += len(res["added"])
                            ev = guard.update(now, bool(selector) and in_call, db)
                            if ev == "alert":
                                msg = (f"remote channel below {SILENT_DB:.0f} dB for {a.silence_alert_seconds:.0f}s "
                                       f"while in a call (tab {sess['page'].get('id', '')[:8]}, "
                                       f"{int(st.get('webTaps') or 0)} WebAudio tap(s), "
                                       f"element audio {'yes' if st.get('elementAudio') else 'no'})")
                                log(f"warning: {SILENCE_TITLE}: {msg}")
                                n = run_alert_hooks(SILENCE_TITLE, msg, f"whosaid-silent-{started}")
                                log(f"silence alert sent to {n} hook(s); next alert only after the level recovers")
                            elif ev == "recovered":
                                log("remote channel has audio again; silence alert re-armed")
                            if not stream_warned and not streams_seen and now - start >= a.arm_seconds:
                                stream_warned = True
                                log("warning: no <audio>/<video> MediaStream or WebAudio call mix found in "
                                    "the tab yet; the right channel may be silent")
                        if now >= next_drain:
                            next_drain = now + a.drain_seconds
                            drain(DRAIN_JS)
                        time.sleep(max(0.05, min(next_poll, next_drain) - time.monotonic()))
                    # Normal stop: flush the recorder. A failure here keeps the reason's
                    # exit code; everything drained so far is still finalized.
                    try:
                        drain(STOP_JS)
                    except CDPError as e:
                        log(f"warning: final flush failed ({e}); keeping drained audio")
                    break
                except CDPError as e:
                    log(f"tab closed or CDP failed: {e}")
                    sess["cdp"].close()
                    got = reconnect(a, sess["page"], stop, alive) if a.reconnect_seconds > 0 else None
                    if got is None:
                        reason = "interrupted" if stop["sig"] is not None else "tab-closed"
                        break
                    sess["cdp"], sess["page"] = got
                    try:
                        info2 = inject(sess["cdp"], a)
                        if info2.get("installed", True):
                            segments += 1
                    except CDPError as e2:
                        log(f"re-injection failed after reconnect: {e2}")
                        reason = "tab-closed"
                        break
                    wa.reset(force=True)
                    sel2 = a.leave_selector or provider_selector(sess["page"].get("url", ""))
                    selector = sel2 or selector
                    grace_until = time.monotonic() + RELOAD_GRACE_S
                    next_poll = next_drain = time.monotonic()
        sess["cdp"].close()
        log(f"stopped: {reason}")
        rc = finalize(webm, a.out, a.no_mic, time.monotonic() - start, started, segments)
        if rc != EXIT_OK:
            return rc
        return EXIT_TAB_CLOSED if reason == "tab-closed" else EXIT_OK
    finally:
        sess["cdp"].close()
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
