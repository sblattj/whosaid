#!/usr/bin/env python3
"""Offline tests for a send whose Teams tab is hidden (lib/drafts_hidden_tab.py).

Run: uv run --quiet --with "mcp[cli]>=2,<3" --with "websockets>=12" python test/drafts_hidden_tab_test.py

The real sender runs against a made-up browser: windows with a tab in front, focus emulation that belongs to one
connection, a page that is laid out again once it is visible, and a keyboard that a press can take. Nothing here
reaches a real browser: every port is a fake's, and the commands that read the Mac's front app and idle time are stubs.
"""

import asyncio
import json
import os
import signal
import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import drafts_sender_test as base  # noqa: E402
from drafts_sender_test import BOX_TEXT, OP_RE, SEND_XY, FakeTeams, SendBase, drafts  # noqa: E402
import drafts_hidden_tab as dht  # noqa: E402
import drafts_stager as ds  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STALE_XY = (700, 900)  # where Send is until the page has been laid out again
UI = "chrome-extension://mpognobbkildjkofajifpdfhcoklimli/window.html"
AGENT, HIS, OTHER = "T1", "T2", "T3"
MAC = sys.platform == "darwin"


class Browser(FakeTeams):
    """T1: the agent's Teams tab. T2: the user's tab, in front in the same window. T3: a tab in a second window."""

    def __init__(self, minimized=False, emulation=True, vivaldi=False, ui_ready=True, settle=0.5, activate=True,
                 front=HIS, **kw):
        self.lock = threading.RLock()
        self.front, self.minimized, self.emulation = front, minimized, emulation
        self.vivaldi, self.ui_ready, self.settle_secs, self.can_activate = vivaldi, ui_ready, settle, activate
        self.emulating: set = set()  # connections that hold emulation on T1
        self.emulated = 0
        self.keyboard = front
        self.shown_at: float | None = None
        self.moves: list[tuple[float, str]] = []
        self.press_front: str | None = None
        self.press_at = 0.0
        self.press_tid = None
        self.press_emulated = False
        self.slow: dict[str, float] = {}  # op or method -> seconds
        self.on_op: dict = {}
        self.refocus_works = True
        self.off_works, self.off_at, self.off_lag = True, 0.0, 0.02  # still reads visible that long after "off"
        self.browser_known = True
        self.minimized_reads_visible = False
        self.pid = 111  # the browser is the front app, unless a test says otherwise
        self.top = 1  # the window on top
        self.awake: str | None = None  # a hidden tab another agent keeps awake with focus emulation
        self.awake_window = 1
        self.held: set[str] = set()  # tabs another client is attached to
        self.sessions: set = set()  # (connection, tab) of the sender's own sessions
        self.shows_his = True  # False: a window behind others, whose front tab reads hidden
        self.asleep: list[str] = []  # hibernated tabs: in a window, and no answer from the page
        super().__init__(**kw)

    # hidden is worked out here, never set
    @property
    def hidden(self):
        return not ((self.front == AGENT and not self.minimized) or bool(self.emulating))

    @hidden.setter
    def hidden(self, _):
        pass

    def note(self):
        self.shown_at = None if self.hidden else self.shown_at or time.monotonic()

    @property
    def send_xy(self):
        settled = self.shown_at is not None and time.monotonic() - self.shown_at >= self.settle_secs
        return SEND_XY if settled else STALE_XY

    def handler(self, ws):
        me = id(ws)
        send_lock = threading.Lock()

        def answer(msg):
            method = msg["method"]
            op = OP_RE.match(msg.get("params", {}).get("expression", ""))
            time.sleep(self.slow.get(op.group(1) if op else method, 0))
            with self.lock:
                out = self.act(msg, me)
            try:
                with send_lock:
                    ws.send(json.dumps({"id": msg["id"], **out}))
            except Exception:  # noqa: BLE001 - the client has gone
                pass
            if self.disconnect_on_press and self.sent:
                ws.close()

        try:
            for raw in ws:
                msg = json.loads(raw)
                op = OP_RE.match(msg.get("params", {}).get("expression", ""))
                if op and msg.get("sessionId", "")[1:] in self.asleep:
                    continue
                if self.slow.get(op.group(1) if op else msg["method"]):
                    threading.Thread(target=answer, args=(msg,), daemon=True).start()
                else:
                    answer(msg)
        except Exception as e:  # noqa: BLE001
            if "ConnectionClosed" not in type(e).__name__:
                raise
        finally:
            with self.lock:
                self.emulating.discard(me)  # the browser ends emulation with its connection
                self.sessions = {s for s in self.sessions if s[0] != me}
                self.note()

    def act(self, msg, me) -> dict:
        method, params, sid = msg["method"], msg.get("params", {}), msg.get("sessionId")
        self.calls.append((method, params))
        if method.startswith("Input."):
            self.inputs.append((method, params))
            if params.get("type") == "mousePressed":
                self.press_at, self.press_tid = time.monotonic(), self.tid
                self.press_front, self.press_emulated = self.front, bool(self.emulating)
                if self.vivaldi and self.front != AGENT:
                    self.keyboard = AGENT
                if (params["x"], params["y"]) == self.send_xy and not self.hidden:
                    self.press_send()
            return {"result": {}}
        if method == "Target.getTargets":
            held = self.held | {self.awake} | {t for _, t in self.sessions}
            page = lambda t, url: {"targetId": t, "type": "page", "url": url, "title": t, "attached": t in held}  # noqa: E731
            rows = [page(AGENT, self.url), page(HIS, "https://example.com/his"), page(OTHER, "https://example.com/o")]
            rows += [page(self.awake, "https://example.com/agent2")] if self.awake else []
            rows += [page(t, "https://example.com/asleep") for t in self.asleep]
            return {"result": {"targetInfos": rows + ([{"targetId": "U1", "type": "app", "url": UI}] if self.vivaldi else [])}}
        if method == "Target.attachToTarget":
            self.sessions.add((me, params["targetId"]))
            return {"result": {"sessionId": "S" + params["targetId"]}}
        if method == "Target.detachFromTarget":
            self.sessions.discard((me, params["sessionId"][1:]))
            return {"result": {}}
        if method == "Browser.getWindowForTarget":
            other = params["targetId"] == OTHER
            if params["targetId"] == self.awake:
                return {"result": {"windowId": self.awake_window, "bounds": {
                    "windowState": "minimized" if self.awake_window == 3 else "normal"}}}
            return {"result": {"windowId": 2 if other else 1, "bounds": {
                "windowState": "minimized" if self.minimized and not other else "normal"}}}
        if method == "SystemInfo.getProcessInfo":
            return {"result": {"processInfo": [{"type": "renderer", "id": 5}, {"type": "browser" if self.browser_known else "gpu", "id": self.pid}]}}
        if method == "Emulation.setFocusEmulationEnabled":
            if params["enabled"]:
                self.emulated += 1
                if self.emulation:
                    self.emulating.add(me)
            elif not self.off_works:
                return {"error": {"message": "no"}}
            else:
                self.emulating.discard(me)
                self.off_at = time.monotonic()
            self.note()
            return {"result": {}}
        if method == "Target.activateTarget":
            self.moves.append((time.monotonic(), params["targetId"]))
            if self.can_activate:
                self.top = {OTHER: 2, self.awake: self.awake_window}.get(params["targetId"], 1)
                self.keyboard = params["targetId"]
                if self.top == 1:
                    self.front = self.keyboard
            self.note()
            return {"result": {}}
        if method == "Runtime.evaluate":
            return {"result": {"result": {"type": "object", "value": self.evaluate(params["expression"], sid)}}}
        return {"result": {}}

    def evaluate(self, expr, session):
        m = OP_RE.match(expr)
        op, args = m.group(1), json.loads(m.group(2).replace("*\\/", "*/"))
        if op in self.on_op:
            self.on_op[op](self)
        tab = (session or "S" + AGENT)[1:]
        if tab == self.awake:
            return {"front_state": ["visible", True], "visibility": "visible", "has_focus": True}.get(op)
        shown = tab == self.front and (not self.minimized or self.minimized_reads_visible) or tab == OTHER
        shown = shown and (tab != HIS or self.shows_his)
        if op == "front_state":
            return ["visible" if shown else "hidden", tab == self.keyboard]
        if op == "visibility" and tab != AGENT:
            return "visible" if shown else "hidden"
        if op == "visibility" and time.monotonic() - self.off_at < self.off_lag:
            return "visible"
        if op == "layout":
            return json.dumps(self.send_xy)
        if op == "blur":
            return True
        if op == "has_focus":
            return tab == self.keyboard or tab == AGENT and bool(self.emulating)
        if op == "ui_window":
            return {"has": True, "n": 2, "ready": self.ui_ready}
        if op == "ui_refocus":
            if self.refocus_works:
                self.keyboard = self.front
            return True
        if op == "send_targets":
            return [{"x": self.send_xy[0], "y": self.send_xy[1], "tid": self.tid}] if tab == AGENT else []
        if op == "send_hit":
            return (args["x"], args["y"]) == self.send_xy and args["tid"] == self.tid
        return super().evaluate(expr, "S1" if tab == AGENT else "S2")


class Hidden(SendBase):
    def setUp(self):
        super().setUp()
        bin_ = self.root / "bin"
        bin_.mkdir()
        self.input_at = self.root / "last-input"  # the time of the last keyboard or mouse input
        self.input_at.write_text("0")
        self.app = self.root / "front-app"
        self.app.write_text("111")
        stub = {"ioreg": f"import time;t=float(open({str(self.input_at)!r}).read());"
                         "print('\"HIDIdleTime\" = %d'%(max(0,time.time()-t)*1e9))",
                "lsappinfo": f"import sys;print('ASN:0x0-0x1:' if sys.argv[1]=='front' else "
                             f"'\"pid\"='+open({str(self.app)!r}).read())",
                "osascript": f"import re,sys;open({str(self.app)!r},'w').write(re.search(r'id is (\\d+)',sys.argv[-1]).group(1))"}
        for name, code in stub.items():
            (bin_ / name).write_text(f"#!{sys.executable}\n{code}\n")
            (bin_ / name).chmod(0o755)
        self.origins = self.root / "origins"
        self.origins.mkdir()
        self.more = patch.dict(os.environ, {
            "PATH": f"{bin_}:{os.environ['PATH']}", "CDP_ARTIFACT_DIR": str(self.origins),
            "WHOSAID_SEND_REPORT_TAB": "1", "WHOSAID_FRONT_LOCK": str(self.root / "fg.lock"),
            "WHOSAID_STAGER_RESTORE_FRONT": "1", "WHOSAID_BROWSER_CDP_PORT": "9", "CDP_BASE": "http://127.0.0.1:9"})
        self.more.start()
        self.origin()

    def tearDown(self):
        self.more.stop()
        super().tearDown()

    def origin(self, target=AGENT, **over):
        rec = {"backend": "chrome", "targetId": target, "openedBy": "server", **over}
        (self.origins / f"origin-chrome-{target}.json").write_text(json.dumps(rec))

    def browser(self, **kw) -> Browser:
        f = Browser(**kw)
        self.fakes.append(f)
        return f

    def steps(self, out, way, failed=None):
        got = dict(out.get("tab_step") or {})
        if not MAC:
            got.pop("idle", None)
        self.assertEqual(got, {"way": way, "failed": failed}, out)

    def back(self, f):
        """The user's screen is as it was, and nothing is left on."""
        end = time.monotonic() + 3
        while f.emulating and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual((f.front, f.emulating, f.keyboard), (HIS, set(), HIS))
        self.assertEqual(self.app.read_text(), "111")
        self.assertFalse((self.root / "fg.lock").exists())

    def patched(self, code):
        """Run the senders of this test with code executed first."""
        (self.root / "sitecustomize.py").write_text(f"import os,sys,time;sys.path.insert(0,{str(ROOT / 'lib')!r})\n{code}\n")
        return patch.dict(os.environ, {"PYTHONPATH": str(self.root)})

    def popen(self, f, did, cli=False, **kw):
        m = drafts.load(did)
        cmd = [str(ROOT / "whosaid"), "drafts", "send"] if cli else [sys.executable, base.SENDER]
        env = {} if cli else {"TEAMS_OUTBOX_LOCK": str(self.root)}
        kw.setdefault("preexec_fn", lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))  # also when run with & itself
        return subprocess.Popen([*cmd, did, "--approved-by", "a", "--approval-words", "send it", "--decision-id", f"D-{did}",
                                 "--expect-hash", drafts.content_hash(m), "--expect-thread-id", m["thread_id"],
                                 "--cdp-port", str(f.port)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env={**os.environ, "WHOSAID_PYTHON": sys.executable, **env}, **kw)

    def not_sent(self, out, f, step, why):
        self.assertEqual((out["exit"], out["result"], out["sent"]), (1, "not_sent", False), out)
        self.assertTrue(out["error"].startswith(f"the Teams tab stayed hidden (failed step: {step}): "), out)
        self.assertIn(why, out["error"])
        self.assertLess(len(out["error"]), 200)
        f.no_input(self)
        self.assertFalse([r for r in self.log() if r["event"] in ("sent", "unconfirmed")])


class Quiet(Hidden):
    def test_another_tab_in_front(self):
        f = self.browser()
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["result"]), (0, "sent"), out)
        self.steps(out, "quiet")
        f.one_press(self)
        self.assertEqual((f.press_front, f.press_emulated, f.moves), (HIS, True, []))
        self.back(f)
        self.assertEqual([r.get("tab_step") for r in self.log()], [None, {"way": "quiet", "failed": None}])

    def test_minimized_window(self):
        f = self.browser(minimized=True)
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["result"]), (0, "sent"), out)
        self.steps(out, "quiet")
        f.one_press(self)
        self.assertEqual(f.moves, [])

    def test_the_keyboard_comes_back_with_the_press(self):
        f = self.browser(vivaldi=True)
        out = self.send(f, self.staged())
        self.steps(out, "quiet")
        f.one_press(self)
        names = [m if m != "Runtime.evaluate" else OP_RE.match(p["expression"]).group(1) for m, p in f.calls]
        at = [i for i, n in enumerate(names) if n == "Input.dispatchMouseEvent"]
        self.assertEqual(names[at[1] + 1], "ui_refocus", names[at[0]:at[1] + 4])
        self.back(f)

    def test_the_keyboard_does_not_come_back(self):
        for name, over in (("lag", {}), ("long lag", {"off_lag": 0.4}), ("off fails", {"off_works": False})):
            with self.subTest(name):
                f = self.browser(vivaldi=True)
                f.refocus_works = False
                f.__dict__.update(over)
                out = self.send(f, self.staged(to=name), decision=name)
                self.assertEqual((out["exit"], out["sent"]), (0, True), out)
                self.steps(out, "quiet", "put-back")
                f.one_press(self)

    def test_text_typed_into_the_box_meanwhile_is_not_sent(self):
        f = self.browser()
        seen = []

        def typed(fake):
            seen.append(1)
            if len(seen) == 3:  # after both of the send's own comparisons
                fake.text = BOX_TEXT + "x"
        f.on_op["compose_state"] = typed
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("compose box changed", out["error"])
        f.no_input(self)
        self.assertEqual(self.log(), [])
        self.back(f)

    def test_another_chat_opens_while_the_page_wakes(self):
        f = self.browser()
        f.on_op["layout"] = lambda fake: setattr(fake, "tid", base.OTHER_TID)
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("Look in the chat first", out["error"])
        self.assertNotIn("send again", out["error"])
        self.assertIs(out["retry"], False, "the draft may have been sent by hand before the chat was left")
        self.steps(out, "quiet")
        f.no_input(self)
        self.back(f)

    def test_failure_after_the_press_never_presses_again(self):
        for how in ("disconnect", "never shows"):
            with self.subTest(how):
                f = self.browser(sends_ok=how == "disconnect")
                f.disconnect_on_press = how == "disconnect"
                out = self.send(f, self.staged(to=how), decision=how)
                self.assertEqual((out["exit"], out["result"], out["retry"]), (3, "unconfirmed", False), out)
                self.steps(out, "quiet")
                self.assertEqual(f.sent, 1)
                self.assertEqual(f.moves, [], "no focus step after the press")
                self.back(f)

    def test_he_opens_the_tab_while_the_send_is_confirmed(self):
        f = self.browser(vivaldi=True, sends_ok=False)
        real = f.press_send

        def press():
            real()
            threading.Timer(0.5, lambda: f.__dict__.update(front=AGENT, keyboard=AGENT)).start()
        f.press_send = press
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "2"}):
            out = self.send(f, self.staged())
        self.assertEqual((out["exit"], f.front), (3, AGENT), out)
        self.steps(out, "quiet")

    def test_emulation_is_off_after_a_refusal(self):
        f = self.browser(text=BOX_TEXT + "x")
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 1, out)
        self.steps(out, "quiet")
        self.assertIn(("Emulation.setFocusEmulationEnabled", {"enabled": False}), f.calls)
        self.back(f)

    def test_a_tab_no_agent_opened_is_left_alone(self):
        for name, over in (("no record", None), ("another tab's record", {"targetId": "T9"}),
                           ("not a tab the toolkit opened", {"openedBy": "user"})):
            with self.subTest(name):
                path = self.origins / f"origin-chrome-{AGENT}.json"
                path.unlink() if over is None else self.origin(**over)
                f = self.browser()
                out = self.send(f, self.staged(to=name))
                self.not_sent(out, f, "quiet", "no agent opened this tab")
                self.steps(out, "none", "quiet")
                self.assertIs(out["retry"], True)
                self.assertEqual((f.emulated, f.moves), (0, []))

    def test_visible_page_is_as_before(self):
        (self.origins / f"origin-chrome-{AGENT}.json").unlink()
        f = self.browser(front=AGENT, settle=0)
        f.shown_at = 1.0
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.steps(out, "visible")
        self.assertEqual((f.emulated, f.moves), (0, []))
        self.assertNotIn("tab_step", self.log()[-1])

    def test_keys_are_todays_unless_asked(self):
        with patch.dict(os.environ, {"WHOSAID_SEND_REPORT_TAB": ""}):
            plain = self.send(self.browser(), self.staged(to="a"))
        asked = self.send(self.browser(), self.staged(to="b"), decision="D-2")
        self.assertEqual(set(asked) - set(plain), {"tab_step"})
        self.assertEqual(set(plain) - set(asked), set())

    def test_nothing_on_stderr_after_a_good_send(self):
        for f in (self.browser(vivaldi=True), self.browser(emulation=False)):
            did = self.staged(to=f"n{f.port}")
            m = drafts.load(did)
            p = subprocess.run([sys.executable, base.SENDER, did, "--approved-by", "a", "--approval-words", "send it",
                                "--decision-id", f"D{f.port}", "--expect-hash", drafts.content_hash(m),
                                "--expect-thread-id", m["thread_id"], "--cdp-port", str(f.port)],
                               capture_output=True, text=True, timeout=60,
                               env={**os.environ, "TEAMS_OUTBOX_LOCK": str(self.root)})
            self.assertEqual((p.returncode, p.stderr), (0, ""), p.stdout)

    def test_dry_run(self):
        did = self.staged()
        f = self.browser()
        out = self.send(f, did, dry_run=True)
        self.assertEqual((out["exit"], out["result"]), (0, "dry-run"), out)
        self.steps(out, "quiet")
        self.back(f)
        f = self.browser(emulation=False)
        out = self.send(f, did, dry_run=True)
        self.assertEqual((out["exit"], out["result"], f.moves), (0, "dry-run", []), out)
        self.steps(out, "none", "quiet")
        self.assertEqual(self.log(), [])


class LastLook(Hidden):
    """What changes after the send's own checks, on both ways: nothing is pressed."""

    def both(self, change, op="compose_state", nth=3):
        for emulation in (True, False):
            with self.subTest(emulation=emulation):
                f, seen = self.browser(emulation=emulation), []

                def hook(fake, seen=seen):
                    seen.append(1)
                    if len(seen) == nth:
                        change(fake)
                f.on_op[op] = hook
                out = self.send(f, self.staged(to=f"e{emulation}"), decision=f"D{emulation}")
                self.assertGreaterEqual(len(seen), nth)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                f.no_input(self)
                self.assertEqual([r for r in self.log() if r["event"] != "aborted"], [])
                self.back(f)
                yield out

    def test_another_chat_with_the_same_text(self):
        for out in self.both(lambda f: setattr(f, "tid", base.OTHER_TID)):
            self.assertIn("no longer matches the approved chat", out["error"])

    def test_the_button_moved(self):
        for out in self.both(lambda f: setattr(f, "settle_secs", 1e9)):
            self.assertIn("no longer matches the approved chat", out["error"])

    def test_another_chat_and_its_own_text_at_the_last_visibility_read(self):
        def change(f):
            if sum("op:compose_state" in p.get("expression", "") for _, p in f.calls) == 2:
                f.tid, f.text = base.OTHER_TID, "another chat's own draft"
        for emulation in (True, False):
            with self.subTest(emulation=emulation):
                f = self.browser(emulation=emulation)
                f.on_op["visibility"] = change
                out = self.send(f, self.staged(to=f"v{emulation}"), decision=f"D{emulation}")
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertEqual(f.tid, base.OTHER_TID)
                f.no_input(self)
                self.back(f)

    def test_the_page_reads_hidden_again(self):
        f = self.browser()
        f.on_op["title"] = lambda fake: fake.emulating.clear()
        out = self.send(f, self.staged())
        self.not_sent(out, f, "quiet", "read hidden again before the press")
        self.back(f)

    def test_a_slow_disk(self):
        for emulation, secs, step in ((True, 1, "quiet"), (False, 7, "front")):
            with self.subTest(step), self.patched(f"_f=os.fsync\ndef s(fd):\n time.sleep({secs}); return _f(fd)\nos.fsync=s"):
                f = self.browser(emulation=emulation)
                out = self.send(f, self.staged(to=step), decision=step)
                self.not_sent(out, f, step, "took ")
                self.steps(out, step, step)
                self.assertEqual([r["event"] for r in self.log()][-2:], ["attempt", "aborted"])
                if f.moves:
                    self.assertLess(f.moves[1][0] - f.moves[0][0], 5)
                self.back(f)

    def test_stopped_while_the_attempt_is_written(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig), self.patched(
                    f"_f=os.fsync\ndef s(fd):\n open({str(self.root / 'writing')!r},'w').close(); time.sleep(.4); return _f(fd)\n"
                    "os.fsync=s\nimport drafts_hidden_tab as d;d.AIM_SECS=9"):
                (self.root / "writing").unlink(missing_ok=True)
                f = self.browser()
                p = self.popen(f, self.staged(to=str(sig)))
                end = time.monotonic() + 20
                while not (self.root / "writing").exists() and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertTrue((self.root / "writing").exists())
                p.send_signal(sig)
                out, err = p.communicate(timeout=20)
                self.assertEqual(p.returncode, 1, out + err)
                self.assertIn(f"Interrupted by {sig.name}", out)
                f.no_input(self)
                self.assertEqual([r["event"] for r in self.log()][-2:], ["attempt", "aborted"])
                self.back(f)


class Front(Hidden):
    def test_front_when_quiet_does_not_work(self):
        f = self.browser(emulation=False)
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["result"]), (0, "sent"), out)
        self.steps(out, "front")
        f.one_press(self)
        self.assertEqual(f.press_front, AGENT)
        self.assertEqual([t for _, t in f.moves], [AGENT, HIS])
        self.assertLess(f.moves[1][0] - f.moves[0][0], 5)
        names = [OP_RE.match(p["expression"]).group(1) if "expression" in p else m for m, p in f.calls]
        self.assertIn("blur", names[:names.index("Target.activateTarget")], "the cursor leaves the box first")
        self.back(f)

    def test_his_tab_does_not_wait_for_the_confirmation(self):
        f = self.browser(emulation=False, sends_ok=False)
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "3"}):
            self.send(f, self.staged())
        self.assertLess(f.moves[1][0] - f.press_at, 0.5)

    def test_the_second_connection_is_closed(self):
        class Closing(Browser):
            n = 0

            def handler(self, ws):
                self.n += 1
                return ws.close() if self.n == 2 else super().handler(ws)
        f = Closing(emulation=False)
        self.fakes.append(f)
        out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "")
        self.steps(out, "none", "front")
        self.back(f)

    def test_the_keyboard_stays_in_the_agents_tab(self):
        class Keeps(Browser):
            def act(self, msg, me):
                out = super().act(msg, me)
                if msg["method"] == "Target.activateTarget":
                    self.keyboard = AGENT
                return out
        f = Keeps(emulation=False)
        self.fakes.append(f)
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.steps(out, "front", "put-back")

    @unittest.skipUnless(MAC, "idle time is read on macOS only")
    def test_idle_time_that_can_be_read_only_once_is_said(self):
        once = self.root / "once"
        (self.root / "bin" / "ioreg").write_text(
            f"#!/bin/sh\n[ -e {once} ] && exit 1\ntouch {once}\necho '\"HIDIdleTime\" = 9000000000'\n")
        out = self.send(self.browser(emulation=False), self.staged())
        self.assertEqual(out["tab_step"], {"way": "front", "failed": None, "idle": "unread"}, out)

    def sent_by_hand(self, f, why):
        did = self.staged(to=why)
        out = self.send(f, did, decision=why)
        self.assertEqual((out["exit"], out["sent"], f.sent), (1, False, 1), out)
        self.assertIn(why, out["error"])
        self.assertIs(out["retry"], False, "staging and sending again would post it twice")
        f.no_input(self)
        self.back(f)

    def test_sent_by_hand_while_the_page_wakes(self):
        f = self.browser(emulation=False)
        f.slow["layout"] = 9
        real = f.act

        def act(msg, me):
            if msg["method"] == "Target.activateTarget" and msg["params"]["targetId"] == AGENT:
                threading.Timer(1.5, f.press_send).start()
            return real(msg, me)
        f.act = act
        self.sent_by_hand(f, "still read hidden in front")

    @unittest.skipUnless(MAC, "idle time is read on macOS only")
    def test_sent_by_hand_right_after_the_checks(self):
        f = self.browser(emulation=False)

        def hand(fake):
            if not fake.sent:
                fake.press_send()
                self.input_at.write_text(str(time.time()))
        f.on_op["send_hit"] = hand
        self.sent_by_hand(f, "you were typing")

    def test_sent_by_hand_while_the_log_is_written(self):
        with self.patched("_f=os.fsync\ndef s(fd):\n time.sleep(.7); return _f(fd)\nos.fsync=s"):
            f, n = self.browser(emulation=False), []

            def hand(fake):
                n.append(1)
                if len(n) == 2:
                    threading.Timer(0.3, fake.press_send).start()
            f.on_op["send_hit"] = hand
            self.sent_by_hand(f, "took too long")

    def test_sent_by_hand_then_another_chat(self):
        f = self.browser(emulation=False)

        def hand(fake):
            if not fake.sent:
                fake.press_send()
                fake.tid, fake.own = base.OTHER_TID, []
        f.on_op["layout"] = hand
        self.sent_by_hand(f, "Look in the chat first")

    def test_sent_by_hand_then_something_else_typed(self):
        """The sent message shows late, and the box holds the next one already."""
        f = self.browser(emulation=False)

        def hand(fake):
            if not fake.sent:
                fake.sent, fake.text, fake.links, fake.mentions, fake.chips = 1, "thanks", [], [], []
        f.on_op["layout"] = hand
        self.sent_by_hand(f, "compose box")

    def test_sent_by_hand_and_not_shown_yet(self):
        f = self.browser(emulation=False)
        f.slow["layout"] = 9
        real = f.act

        def act(msg, me):
            if msg["method"] == "Target.activateTarget" and msg["params"]["targetId"] == AGENT:
                f.sent, f.text, f.links, f.mentions, f.chips = 1, "", [], [], []
            return real(msg, me)
        f.act = act
        self.sent_by_hand(f, "still read hidden in front")

    def test_sent_by_hand_at_the_very_end_of_the_front(self):
        """Whether it was sent is looked at once the user can't press Send there any more."""
        f = self.browser(emulation=False)
        f.slow["layout"] = 9
        real = f.act

        def act(msg, me):
            if msg["method"] == "Target.activateTarget" and msg["params"]["targetId"] == HIS:
                f.press_send()
            return real(msg, me)
        f.act = act
        self.sent_by_hand(f, "still read hidden in front")

    def test_no_retry_while_the_tab_is_still_in_front(self):
        f = self.browser(emulation=False)
        f.slow["layout"] = 9
        real = f.act

        def act(msg, me):
            out = real(msg, me)
            if msg["method"] == "Target.activateTarget":
                f.can_activate = False
            return out
        f.act = act
        out = self.send(f, self.staged())
        self.steps(out, "none", "put-back")
        self.assertEqual((out["exit"], out["retry"], f.front), (1, False, AGENT), out)
        f.no_input(self)

    def refused_unmoved(self, f, why):
        out = self.send(f, self.staged(to=why), decision=why)
        self.not_sent(out, f, "front", why)
        self.steps(out, "none", "front")
        self.assertEqual(f.moves, [])
        self.assertFalse((self.root / "fg.lock").exists())

    def test_the_keyboard_is_in_no_page(self):
        """The address bar, a new tab or a panel, in the other window."""
        f = self.browser(emulation=False)
        f.keyboard, f.top = None, 2
        self.refused_unmoved(f, "could not tell where the keyboard was")

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_another_app_has_the_keyboard(self):
        f = self.browser(emulation=False)
        f.keyboard = None
        f.awake, f.awake_window = "T4", 3  # its focus is not the user's
        f.pid = 222
        f.on_op["layout"] = lambda fake: self.app.write_text("222")
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.steps(out, "front")
        self.assertEqual(([t for _, t in f.moves], f.front, self.app.read_text()), ([AGENT, HIS], HIS, "111"))

    def silent(self, f, tab):
        real = f.evaluate

        def evaluate(expr, session):
            if session == "S" + tab and "op:front_state" in expr:
                f.lock.release()
                time.sleep(2)
                f.lock.acquire()
            return real(expr, session)
        f.evaluate = evaluate

    def test_a_tab_that_does_not_answer(self):
        f = self.browser(emulation=False)
        f.keyboard, f.top = OTHER, 2
        self.silent(f, OTHER)
        self.refused_unmoved(f, "could not tell where the keyboard was")
        f = self.browser(emulation=False)
        self.silent(f, HIS)
        self.refused_unmoved(f, "could not tell which tab was in front")
        for silent, pid, why in ((HIS, 111, "which tab was in front"), (HIS, 222, "which tab was in front, so"),
                                 (OTHER, 111, "where the keyboard was")):
            with self.subTest(silent=silent, pid=pid):  # what does answer is a tab another agent keeps awake
                f = self.browser(emulation=False)
                f.awake, f.awake_window, f.keyboard, f.pid = "T4", 1 if silent == HIS else 4, silent, pid
                f.asleep = [silent]
                out = self.send(f, self.staged(to=f"{silent}{pid}"), decision=f"{silent}{pid}")
                self.not_sent(out, f, "front", why)
                self.assertEqual(f.moves, [])

    def test_only_a_tab_another_agent_keeps_awake_answers(self):
        for case in ("keyboard in the address bar", "his window reads hidden"):
            with self.subTest(case):
                f = self.browser(emulation=False)
                if case.startswith("keyboard"):
                    f.awake, f.awake_window, f.keyboard, why = "T4", 4, None, "where the keyboard was"
                else:
                    f.awake, f.pid, f.shows_his, why = "T4", 222, False, "which tab was in front"
                out = self.send(f, self.staged(to=case), decision=case)
                self.not_sent(out, f, "front", why)
                self.assertEqual(f.moves, [])

    def test_his_own_tab_with_another_client_on_it(self):
        for tab, why in ((HIS, "which tab was in front"), (OTHER, "where the keyboard was")):
            with self.subTest(tab):
                f = self.browser(emulation=False)
                f.held, f.keyboard = {tab}, tab
                out = self.send(f, self.staged(to=tab), decision=tab)
                self.not_sent(out, f, "front", why)
                self.assertEqual(f.moves, [])

    def test_a_client_that_leaves_or_comes_while_we_look(self):
        for case, before, after in (("leaves", {HIS}, set()), ("comes", set(), {HIS})):
            with self.subTest(case):
                f = self.browser(emulation=False)
                f.held = before
                f.on_op["front_state"] = lambda fake, after=after: setattr(fake, "held", after)
                out = self.send(f, self.staged(to=case), decision=case)
                self.not_sent(out, f, "front", "which tab was in front")
                self.assertEqual(f.moves, [])

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_he_goes_to_another_app_meanwhile(self):
        for was in ("111", "444"):  # the browser, or another app
            with self.subTest(was=was):
                self.app.write_text(was)
                self.input_at.write_text("0")
                f = self.browser(emulation=False)
                real = f.act

                def act(msg, me, f=f, real=real):
                    if msg["method"] == "Target.activateTarget":
                        self.app.write_text("111")  # the browser takes the front with each switch
                    return real(msg, me)
                f.act = act

                def go(fake):
                    fake.on_op.pop("own_msgs", None)
                    self.app.write_text("333")
                    self.input_at.write_text(str(time.time()))
                f.on_op["own_msgs"] = go
                out = self.send(f, self.staged(to=was), decision=was)
                self.not_sent(out, f, "front", "typing")
                self.steps(out, "front", "front")
                self.assertEqual((self.app.read_text(), f.front), ("333", HIS))

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_he_goes_to_another_app_right_after_his_tab_is_back(self):
        for late in (0.02, 0.2):
            with self.subTest(late=late):
                self.app.write_text("444")
                f = self.browser(emulation=False)
                real = f.act

                def act(msg, me, real=real, late=late):
                    if msg["method"] == "Target.activateTarget" and msg["params"]["targetId"] == HIS:
                        threading.Timer(late, lambda: self.app.write_text("333")).start()
                    return real(msg, me)
                f.act = act
                out = self.send(f, self.staged(to=str(late)), decision=str(late))
                time.sleep(0.4)
                self.assertEqual((out["exit"], self.app.read_text(), f.front), (0, "333", HIS), out)
                self.steps(out, "front")

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_the_browser_process_is_not_known(self):
        f = self.browser(emulation=False)
        f.browser_known = False
        self.refused_unmoved(f, "could not tell whether the browser was in front")

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_the_browser_takes_the_front_late(self):
        self.app.write_text("444")
        f = self.browser(emulation=False)
        real = f.act

        def act(msg, me):
            if msg["method"] == "Target.activateTarget":
                threading.Timer(0.2, lambda: self.app.write_text("111")).start()
            return real(msg, me)
        f.act, f.slow["layout"] = act, 1
        p = self.popen(f, self.staged())
        end = time.monotonic() + 20
        while not f.moves and time.monotonic() < end:
            time.sleep(0.005)
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=20)
        time.sleep(0.4)
        self.assertEqual(self.app.read_text(), "444", out + err)
        f.no_input(self)

    def test_he_looks_at_a_tab_an_agent_opened(self):
        f = self.browser(emulation=False)
        self.origin(HIS)
        f.asleep = ["Z1"]
        out = self.send(f, self.staged())
        self.steps(out, "front")
        self.back(f)

    def test_hibernated_tabs_change_nothing(self):
        f = self.browser(emulation=False)
        f.asleep = [f"Z{i}" for i in range(80)]
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.steps(out, "front")
        self.back(f)

    def test_a_tab_another_agent_keeps_awake(self):
        for window, pid, why in ((1, 111, "which tab was in front"), (1, 222, "which tab was in front, so"),
                                 (2, 111, "where the keyboard was"), (3, 111, "where the keyboard was, so")):
            for keyboard in (HIS, None):
                with self.subTest(window=window, pid=pid, keyboard=keyboard):
                    f = self.browser(emulation=False)
                    f.awake, f.awake_window, f.pid, f.keyboard = "T4", window, pid, keyboard
                    out = self.send(f, self.staged(to=f"{window}{pid}{keyboard}"), decision=f"{window}{pid}{keyboard}")
                    self.not_sent(out, f, "front", why)
                    self.assertEqual(f.moves, [])

    def test_the_keyboard_was_in_another_window(self):
        f = self.browser(emulation=False)
        f.keyboard, f.top = OTHER, 2
        out = self.send(f, self.staged())
        self.steps(out, "front")
        self.assertEqual((f.keyboard, f.front, f.top), (OTHER, HIS, 2))

        class Loses(Browser):
            def act(self, msg, me):
                out = super().act(msg, me)
                if msg["method"] == "Target.activateTarget":
                    self.keyboard = HIS
                return out
        f = Loses(emulation=False)
        self.fakes.append(f)
        f.keyboard = OTHER
        out = self.send(f, self.staged(to="loses"), decision="D-2")
        self.assertEqual(out["exit"], 0, out)
        self.steps(out, "front", "put-back")

    def test_a_slow_read_of_the_draft_cannot_hold_the_front(self):
        with self.patched("import drafts\n_o,n=drafts.load,[0]\ndef l(*a,**k):\n n[0]+=1\n if n[0]==3: time.sleep(7)\n"
                          " return _o(*a,**k)\ndrafts.load=l"):
            f = self.browser(emulation=False)
            out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "took longer than")
        self.assertLess(f.moves[1][0] - f.moves[0][0], 5)
        self.back(f)

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_an_app_that_comes_back_late_is_said(self):
        path = self.root / "bin" / "osascript"
        path.write_text(path.read_text().replace("import re,sys;", "import re,sys,time;time.sleep(2.7);"))
        f = self.browser(emulation=False)
        f.slow["title"] = 9
        f.pid = 222
        f.on_op["layout"] = lambda fake: self.app.write_text("222")
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 1, out)
        self.steps(out, "front", "put-back")
        self.back(f)

    def test_a_stop_while_everything_is_put_back(self):
        """After a good send, a stop signal can't leave emulation on or the result unsaid."""
        with self.patched("import drafts_hidden_tab as d\n_c=d.HiddenTab._close\nasync def c(self):\n"
                          f" open({str(self.root / 'closing')!r},'w').close(); await d.asyncio.sleep(1); await _c(self)\n"
                          f" open({str(self.root / 'closed')!r},'w').close()\nd.HiddenTab._close=c"):
            f = self.browser()
            p = self.popen(f, self.staged())
            end = time.monotonic() + 20
            while not (self.root / "closing").exists() and time.monotonic() < end:
                time.sleep(0.01)
            p.send_signal(signal.SIGTERM)
            out, err = p.communicate(timeout=20)
        self.assertTrue((self.root / "closed").exists(), out + err)
        self.assertEqual((p.returncode, json.loads(out)["sent"]), (0, True), out + err)
        self.back(f)

    @unittest.skipUnless(MAC, "zsh and bash start a job with & that way")
    def test_a_job_that_ignores_ctrl_c_still_does(self):
        f = self.browser()
        p = self.popen(f, self.staged(), preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
        end = time.monotonic() + 20
        while not f.emulated and time.monotonic() < end:
            time.sleep(0.01)
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=20)
        self.assertEqual((p.returncode, json.loads(out)["sent"]), (0, True), out + err)

    def slow_back(self, f):
        """The browser takes the front app, and each tab switch takes a moment."""
        f.pid = 222
        f.on_op["layout"] = lambda fake: self.app.write_text("222")
        f.slow["Target.activateTarget"] = 0.3

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_a_stop_during_the_give_back_does_not_cut_it_short(self):
        f, seen = self.browser(emulation=False), []
        self.slow_back(f)

        def typed(fake):
            seen.append(1)
            if len(seen) == 2:
                fake.text = BOX_TEXT + "x"
        f.on_op["compose_state"] = typed
        p = self.popen(f, self.staged())
        end = time.monotonic() + 20
        while len(seen) < 2 and time.monotonic() < end:
            time.sleep(0.005)
        time.sleep(0.15)
        p.send_signal(signal.SIGTERM)
        out, _ = p.communicate(timeout=20)
        self.assertEqual(json.loads(out)["tab_step"]["failed"], None, out)
        f.no_input(self)
        self.back(f)

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_ctrl_c_puts_his_tab_and_app_back(self):
        f = self.browser(emulation=False)
        self.slow_back(f)
        f.slow["title"] = 9
        p = self.popen(f, self.staged(), cli=True, start_new_session=True)
        end = time.monotonic() + 20
        while not f.moves and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(1.2)
        for _ in range(3):  # pressed again and again
            os.killpg(p.pid, signal.SIGINT)
            time.sleep(0.15)
        out, err = p.communicate(timeout=20)
        self.assertEqual(json.loads(out)["exit"], 3, out + err)  # what the launcher says of any sender it stopped
        self.assertNotIn("Traceback", err)
        f.no_input(self)
        self.back(f)

    def test_front_when_the_keyboard_could_not_be_given_back(self):
        f = self.browser(vivaldi=True, ui_ready=False)
        out = self.send(f, self.staged())
        self.steps(out, "front")
        f.one_press(self)
        self.assertEqual((f.press_front, f.emulated > 0), (AGENT, True))
        self.back(f)

    def test_no_focus_possible(self):
        f = self.browser(emulation=False, activate=False)
        out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "still read hidden in front")
        self.steps(out, "none", "front")
        self.assertIs(out["retry"], True)
        self.assertEqual(self.log(), [])
        self.back(f)

    def test_a_slow_check_cannot_hold_the_front(self):
        f = self.browser(emulation=False)
        f.slow["title"] = 9
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertEqual([t for _, t in f.moves], [AGENT, HIS])
        self.assertLess(f.moves[1][0] - f.moves[0][0], 5)
        f.no_input(self)
        self.steps(out, "front", "front")
        self.back(f)

    def test_his_tab_does_not_come_back(self):
        f = self.browser(emulation=False)
        f.slow["Target.activateTarget"] = 0.05
        f.on_op["own_msgs"] = lambda fake: setattr(fake, "can_activate", False)
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["sent"]), (0, True), out)
        self.steps(out, "front", "put-back")
        f.one_press(self)

    @unittest.skipUnless(MAC, "the front app is read on macOS only")
    def test_his_app_comes_back(self):
        f = self.browser(emulation=False)
        f.pid = 222
        f.on_op["layout"] = lambda fake: self.app.write_text("222")  # the browser took the front
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.steps(out, "front")
        self.back(f)

    @unittest.skipUnless(MAC, "idle time is read on macOS only")
    def test_waits_until_he_stops_typing(self):
        f = self.browser(emulation=False)
        until = time.time() + 6
        stop = threading.Event()

        def typing():
            while time.time() < until and not stop.is_set():
                self.input_at.write_text(str(time.time()))
                time.sleep(0.1)
        self.input_at.write_text(str(time.time()))
        t = threading.Thread(target=typing)
        t.start()
        out = self.send(f, self.staged())
        stop.set()
        t.join()
        self.assertEqual(out["exit"], 0, out)
        self.assertGreaterEqual(f.moves[0][0] - time.monotonic() + time.time(), until + 1.5)

    @unittest.skipUnless(MAC, "idle time is read on macOS only")
    def test_input_while_looking_waits_again(self):
        f = self.browser(emulation=False)
        at = []

        def key(fake):
            if not at:
                at.append(time.monotonic())
                self.input_at.write_text(str(time.time()))
        f.on_op["front_state"] = key
        out = self.send(f, self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.assertGreaterEqual(f.moves[0][0] - at[0], 1.9)
        f.one_press(self)
        self.back(f)

    @unittest.skipUnless(MAC, "idle time is read on macOS only")
    def test_still_typing(self):
        f = self.browser(emulation=False)
        self.input_at.write_text(str(time.time() + 3600))
        with patch.dict(os.environ, {"PYTHONPATH": str(self.root)}):
            (self.root / "sitecustomize.py").write_text(
                f"import sys;sys.path.insert(0,{str(ROOT / 'lib')!r})\nimport drafts_hidden_tab as d;d.IDLE_WAIT=2\n")
            out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "not sent, you were typing")
        self.assertIs(out["retry"], True)
        self.assertEqual(f.moves, [])

    @unittest.skipUnless(MAC, "idle time is read on macOS only")
    def test_typing_while_in_front(self):
        f = self.browser(emulation=False)
        f.on_op["own_msgs"] = lambda fake: self.input_at.write_text(str(time.time()))
        out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "not sent, you were typing")
        self.steps(out, "front", "front")
        self.back(f)

    def test_idle_time_that_cannot_be_read_is_said(self):
        (self.root / "bin" / "ioreg").write_text("#!/bin/sh\nexit 1\n")
        out = self.send(self.browser(emulation=False), self.staged())
        self.assertEqual(out["exit"], 0, out)
        self.assertEqual(out["tab_step"], {"way": "front", "failed": None, "idle": "unread"})

    def test_nothing_known_in_front(self):
        f = self.browser(emulation=False, minimized=True)
        out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "could not tell which tab was in front")
        self.assertEqual(f.moves, [])
        self.back(f)

    def test_a_minimized_window_is_never_taken(self):
        f = self.browser(emulation=False, minimized=True)
        f.minimized_reads_visible = True  # a headless Vivaldi does this
        out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "minimized")
        self.assertEqual(f.moves, [])
        self.back(f)

    def test_one_foreground_job_at_a_time(self):
        lock = self.root / "fg.lock"
        lock.mkdir()
        (lock / "owner").write_text(f"another job\n{time.time()}\n")
        f = self.browser(emulation=False)
        out = self.send(f, self.staged())
        self.not_sent(out, f, "front", "another job is using the front")
        self.assertEqual(f.moves, [])
        self.assertIn("another job", (lock / "owner").read_text())
        (lock / "owner").write_text(f"a killed job\n{time.time() - 121}\n")
        out = self.send(f, self.staged(to="again"))
        self.assertEqual(out["exit"], 0, out)
        self.back(f)

    def test_failure_after_the_press_never_presses_again(self):
        f = self.browser(emulation=False, sends_ok=False)
        out = self.send(f, self.staged())
        self.assertEqual((out["exit"], out["result"], out["retry"]), (3, "unconfirmed", False), out)
        self.assertEqual((f.sent, [t for _, t in f.moves]), (1, [AGENT, HIS]))
        self.back(f)

    def test_stopping_the_send_puts_his_tab_back(self):
        f = self.browser(emulation=False)
        f.slow["title"] = 9
        did = self.staged()
        m = drafts.load(did)
        p = subprocess.Popen([str(ROOT / "whosaid"), "drafts", "send", did, "--approved-by", "a", "--approval-words",
                              "send it", "--decision-id", "D-1", "--expect-hash", drafts.content_hash(m),
                              "--expect-thread-id", m["thread_id"], "--cdp-port", str(f.port)],
                             env={**os.environ, "WHOSAID_PYTHON": sys.executable}, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
        end = time.monotonic() + 20
        while not f.moves and time.monotonic() < end:
            time.sleep(0.05)
        time.sleep(0.3)
        p.send_signal(signal.SIGTERM)
        p.communicate(timeout=20)
        self.assertEqual([t for _, t in f.moves], [AGENT, HIS])
        self.assertLess(f.moves[1][0] - f.moves[0][0], 3)
        f.no_input(self)
        self.back(f)


class Lock(Hidden):
    def test_two_jobs_find_the_same_stale_lock(self):
        path = self.root / "race.lock"
        path.mkdir()
        (path / "owner").write_text(f"a killed job\n{time.time() - 500}\n")
        a, b = dht.FrontLock(path), dht.FrontLock(path)
        b.owner = f"b\n{time.time()}\n"
        age, took = b._age, []

        def late():
            got = age()
            took.append(a.take())
            return got
        b._age = late
        b.take, a.take = b._take, a._take  # as another tool sharing the lock does it
        took.append(b.take())
        self.assertEqual(took, [True, False])
        self.assertEqual((path / "owner").read_text(), a.owner)

    def test_many_jobs_find_the_same_stale_lock(self):
        for n in range(60):
            path = self.root / f"many{n}.lock"
            path.mkdir()
            (path / "owner").write_text(f"a killed job\n{time.time() - 500}\n")
            jobs, took, go = [dht.FrontLock(path) for _ in range(8)], [], threading.Barrier(8)
            for i, j in enumerate(jobs):
                j.owner = f"{i}\n{time.time()}\n"

            def run(j, go=go, took=took):
                go.wait()
                if j.take():
                    took.append(j.owner)
            threads = [threading.Thread(target=run, args=(j,)) for j in jobs]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(took, [(path / "owner").read_text()])
            self.assertEqual([p.name for p in self.root.glob(f"many{n}.lock.*")], [f"many{n}.lock.takeover"])


class Reader(unittest.TestCase):
    def test_a_late_answer_does_not_end_the_connection(self):
        class Socket:
            def __init__(self):
                self.q = asyncio.Queue()

            async def send(self, raw):
                d = json.loads(raw)
                asyncio.get_running_loop().call_later(0.2 if d["method"] == "slow" else 0, self.q.put_nowait,
                                                      json.dumps({"id": d["id"], "result": {"m": d["method"]}}))

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.q.get()

        async def go():
            c = ds.CDP(Socket())
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(c.send("slow"), 0.05)
            await asyncio.sleep(0.3)
            got = await asyncio.wait_for(c.send("next"), 2)
            c.reader.cancel()
            return got
        self.assertEqual(asyncio.run(go()), {"m": "next"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
