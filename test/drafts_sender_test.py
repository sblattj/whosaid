#!/usr/bin/env python3
"""Offline tests for lib/drafts_sender.py and `whosaid drafts send` (GitHub issue #250).

Run: uv run --quiet --with "mcp[cli]>=2,<3" --with "websockets>=12" python test/drafts_sender_test.py

Send cases drive the real sender subprocess against a fake CDP endpoint (HTTP /json/version and a
WebSocket server). The fake keeps compose-box state keyed on /*op:NAME*/ markers and records every
Input.* call. Tests point WHOSAID_DRAFTS_DIR at a temp dir and all sends target local fake endpoints.
"""

import asyncio
import hashlib
import http.server
import json
import os
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # Q849: no test may start or quit the real Teams app
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import drafts  # noqa: E402
import drafts_sender as dsend  # noqa: E402
from mcp_gateway_test import Server, payload  # noqa: E402

SENDER = str(ROOT / "lib" / "drafts_sender.py")
REAL_OUTBOX = Path("~/.drafts").expanduser().resolve()
# never a real Teams app (9333) or browser (9222): the default ports point at a closed one
os.environ["WHOSAID_TEAMS_CDP_PORT"] = "9"
os.environ["WHOSAID_CDP_PORT"] = "9"
os.environ.pop(dsend.SWITCH, None)

OP_RE = re.compile(r"^/\*op:(\w+)\*//\*args:(.*?)\*/")
TID = "19:abc123def@thread.v2"
OTHER_TID = "19:other-fixture@thread.v2"
SEND_XY = (900, 900)
# drafts hold their text with no final newline (#308)
MD = "see [the doc](https://example.com/d) for the **two** records.\n\n- one\n- two"
# what Teams shows in the compose box once the stager typed MD with the mention: innerText, not markdown
BOX_TEXT = "Ann Lee see the doc for the two records.\none\ntwo"
OWN_TEXT = "Ann Lee see the doc for the two records.\none\ntwo"
CLAIMS = {
    "claims": [{"key": "a", "text": "two records are needed", "kind": "code", "verdict": "confirmed",
                "evidence": "infra/dns.tf:12"}],
    "stakeholders": [{"name": "Ann Lee", "speaker": "Ann_Lee", "why": "owns dns", "searched": ["dns records"]}],
    "docs": [],
}


class FakeTeams:
    """One fake Teams page: a compose box, its Send button (carrying a thread id), chips, own messages."""

    def __init__(self, tid=TID, text=BOX_TEXT, links=("https://example.com/d",), mentions=("Ann Lee",),
                 chips=("page.html",), hidden=False, extra_send=False, sends_ok=True, pages=1, url=None):
        from websockets.sync.server import serve
        self.tid, self.text, self.links, self.mentions = tid, text, list(links), list(mentions)
        self.chips, self.hidden, self.extra_send, self.sends_ok = list(chips), hidden, extra_send, sends_ok
        self.pages = pages
        self.to_field: dict | None = None  # #315: the To field of a New message pane (chips, names, label)
        self.made: str | None = None  # #315: the real thread id a new chat gets once Send makes it
        self.browser = "Chrome/140"  # "Edg/..." makes it answer as the Teams desktop app (#302)
        self.unexpected: list[str] = []  # unstaged elements or styles the box reports (#291)
        self.copies = 1  # messages one press posts (#291: two is a delivered-twice receipt)
        self.url = url or "https://teams.cloud.microsoft/v2/"
        self.own: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self.inputs: list[tuple[str, dict]] = []
        self.sent = 0
        self.disconnect_on_press = False
        self.srv = serve(self.handler, "127.0.0.1", 0)
        self.ws_port = self.srv.socket.getsockname()[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                doc = {"webSocketDebuggerUrl": f"ws://127.0.0.1:{fake.ws_port}/devtools/browser/x",
                       "Browser": fake.browser}
                if self.path.startswith("/json/list"):
                    doc = [{"id": f"T{i + 1}", "type": "page", "url": fake.url,
                            "title": "Chat | Ann Lee | Microsoft Teams"} for i in range(fake.pages)]
                body = json.dumps(doc).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.port = self.http.server_address[1]

    def close(self):
        self.srv.shutdown()
        self.http.shutdown()
        self.http.server_close()

    def handler(self, ws):
        try:
            for raw in ws:
                msg = json.loads(raw)
                method, params = msg["method"], msg.get("params", {})
                self.calls.append((method, params))
                result: dict = {}
                if method.startswith("Input."):
                    self.inputs.append((method, params))
                    if (method == "Input.dispatchMouseEvent" and params.get("type") == "mousePressed"
                            and (params["x"], params["y"]) == SEND_XY and not self.hidden):
                        self.press_send()
                        if self.disconnect_on_press:
                            return
                elif method == "Target.getTargets":
                    result = {"targetInfos": [{"targetId": f"T{i + 1}", "type": "page", "url": self.url,
                                               "title": "Chat | Ann Lee | Microsoft Teams"} for i in range(self.pages)]}
                elif method == "Target.attachToTarget":
                    result = {"sessionId": "S" + params["targetId"][1:]}
                elif method == "Runtime.evaluate":
                    result = {"result": {"type": "object", "value": self.evaluate(params["expression"],
                                                                                    msg.get("sessionId"))}}
                ws.send(json.dumps({"id": msg["id"], "result": result}))
        except Exception as e:  # the client hangs up when it is done
            if "ConnectionClosed" not in type(e).__name__:
                raise

    def press_send(self):
        self.sent += 1
        if self.made:
            self.tid, self.to_field = self.made, None
        if self.sends_ok:
            self.own.extend({"text": OWN_TEXT} for _ in range(self.copies))
            self.text, self.links, self.mentions, self.chips = "", [], [], []

    def evaluate(self, expr, session):
        m = OP_RE.match(expr)
        if not m:
            raise AssertionError(f"evaluate without an op marker: {expr[:80]}")
        op, args = m.group(1), json.loads(m.group(2).replace("*\\/", "*/"))
        first = session in (None, "S1")  # only the first page holds the chat; others have no compose box
        if op == "send_targets":
            if not first:
                return []
            out = [{"x": SEND_XY[0], "y": SEND_XY[1], "tid": self.tid}]
            if self.extra_send:
                out.append({"x": 10, "y": 10, "tid": self.tid})
            return out
        if op == "visibility":
            return "hidden" if self.hidden else "visible"
        if op == "compose_state":
            return {"text": self.text, "rawText": self.text, "leftover": False,
                    "links": list(self.links), "mentions": list(self.mentions),
                    "markup": [["strong", "two"], ["ul", "onetwo"], ["li", "one"], ["li", "two"]]
                    if self.text else [], "unexpected": list(self.unexpected)}
        if op == "footer_chip_names":
            return list(self.chips)
        if op == "title":
            return "Chat | Ann Lee | Microsoft Teams"
        if op == "send_hit":
            return (args["x"], args["y"]) == SEND_XY and args["tid"] == self.tid
        if op == "own_msgs":
            return list(self.own)
        if op == "to_field":
            return dict(self.to_field) if first and self.to_field else {}
        if op in ("open_thread_id", "root_thread_id"):
            return self.tid if first else None
        if op == "page_thread_ids":
            return [self.tid] if first else []
        raise AssertionError(f"unexpected op {op}")

    def no_input(self, tc):
        tc.assertEqual(self.inputs, [], f"input was dispatched: {self.inputs}")

    def one_press(self, tc):
        tc.assertEqual([p["type"] for _, p in self.inputs], ["mousePressed", "mouseReleased"], self.inputs)
        tc.assertTrue(all(m == "Input.dispatchMouseEvent" and (p["x"], p["y"]) == SEND_XY for m, p in self.inputs))
        tc.assertEqual(self.sent, 1)


class SendBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="whosaid-send250-")
        self.root = Path(self.tmp.name)
        self.page = self.root / "page.html"
        self.page.write_text("<html>x</html>")
        self.env = patch.dict(os.environ, {
            "WHOSAID_DRAFTS_DIR": str(self.root / "drafts"),
            "WHOSAID_SESSIONS_DIR": str(self.root / "sessions"),
            "WHOSAID_DRAFTS_SENDER": f"{sys.executable} {SENDER}",
            "CLAUDE_CODE_SESSION_ID": "sess-250",
            "WHOSAID_DRAFTS_NO_HISTORY": "1",
            "WHOSAID_TEAMS_CACHE": "off",
            "WHOSAID_WORKSPACE": "",
            "WHOSAID_SENDER_CONFIRM": "2",
            dsend.SWITCH: "1",
        })
        self.env.start()
        # the safety rails every case stands on: a temp outbox, never ~/.drafts, and no real port
        self.assertTrue(str(drafts.root().resolve()).startswith(str(self.root.resolve())), drafts.root())
        self.assertNotEqual(drafts.root().resolve(), REAL_OUTBOX)
        self.assertEqual(os.environ["WHOSAID_TEAMS_CDP_PORT"], "9")
        self.fakes: list[FakeTeams] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.env.stop()
        self.tmp.cleanup()

    def fake(self, **kw) -> FakeTeams:
        f = FakeTeams(**kw)
        self.fakes.append(f)
        return f

    def staged(self, tid=TID, to="Ann Lee", mentions=("Ann Lee",), draft_id=None) -> str:
        """A draft verified and recorded staged into chat tid, as `drafts stage` leaves it."""
        r = drafts.new(to, "dns-records", pages=[str(self.page)], mentions=list(mentions))
        did = r["id"]
        if draft_id is not None:
            m = drafts.load(did)
            drafts.ddir(did).rename(drafts.ddir(draft_id))
            m["id"] = did = draft_id
            drafts.save(m)
        drafts.write(did, text=MD, claims=CLAIMS["claims"], stakeholders=CLAIMS["stakeholders"], docs=[])
        v = drafts.verify(did, voice="off", reason="test")
        self.assertTrue(v.get("verified") or drafts.state(drafts.load(did)) == "verified", v)
        m = drafts.load(did)
        m["status"], m["staged_hash"], m["staged_at"] = "staged", drafts.content_hash(m), drafts.now()
        if tid is not None:
            m["thread_id"], m["thread_id_source"] = tid, "staged"
        drafts.save(m)
        self.assertEqual(drafts.state(m), "staged")
        return did

    def send(self, fake, did, by="Test Approver", words="yes send it", decision="D-1", **kw) -> dict:
        port = fake.port if fake else 9
        self.assertNotIn(port, (9222, 9333))
        m = drafts.load(did)
        kw.setdefault("expect_hash", drafts.content_hash(m))
        kw.setdefault("expect_thread_id", m.get("thread_id"))
        return drafts.send(did, approved_by=by, approval_words=words, decision_id=decision, cdp_port=port, **kw)

    def log(self) -> list[dict]:
        return drafts.send_log()


class Refusals(SendBase):
    def test_switch_off_by_default(self):
        did = self.staged()
        f = self.fake()
        with patch.dict(os.environ, {dsend.SWITCH: ""}):
            out = self.send(f, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("sending is off", out["error"])
        self.assertEqual(f.calls, [])
        self.assertEqual(self.log(), [])

    def test_sender_script_checks_the_switch_itself(self):
        did = self.staged()
        f = self.fake()
        env = {k: v for k, v in os.environ.items() if k != dsend.SWITCH}
        env["TEAMS_OUTBOX_LOCK"] = str(self.root)
        r = subprocess.run([sys.executable, SENDER, did, "--approved-by", "a", "--approval-words", "b",
                            "--decision-id", "c", "--cdp-port", str(f.port)], capture_output=True, text=True,
                           env=env, timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("sending is off", r.stderr)
        self.assertEqual(f.calls, [])

    def test_sender_needs_the_outbox_lock(self):
        did = self.staged()
        f = self.fake()
        env = {k: v for k, v in os.environ.items() if k != "TEAMS_OUTBOX_LOCK"}
        r = subprocess.run([sys.executable, SENDER, did, "--approved-by", "a", "--approval-words", "b",
                            "--decision-id", "c", "--cdp-port", str(f.port)], capture_output=True, text=True,
                           env=env, timeout=30)
        self.assertEqual(r.returncode, 2)
        self.assertIn("TEAMS_OUTBOX_LOCK", r.stderr)
        self.assertEqual(f.calls, [])

    def test_one_changed_character(self):
        did = self.staged()
        f = self.fake(text=BOX_TEXT.replace("two records", "two recordz"))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("text differs", r["error"])
        f.no_input(self)
        self.assertEqual(self.log(), [])
        self.assertEqual(drafts.state(drafts.load(did)), "staged")

    def test_whitespace_aside_is_the_same(self):
        did = self.staged()
        f = self.fake(text="Ann Lee  see the doc for the two records.\n\n one\n two\n")
        r = self.send(f, did, dry_run=True)
        self.assertEqual(r["exit"], 0, r)
        f.no_input(self)

    def test_word_joiner_teams_puts_before_a_mention_is_the_same(self):
        # Teams puts U+2060 (WORD JOINER) before a mention's name, in the box text and in the mention element;
        # it is invisible, so the box still holds the staged draft and the send goes through
        did = self.staged()
        f = self.fake(text="⁠" + BOX_TEXT, mentions=("@⁠Ann Lee",))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 0, r)
        f.one_press(self)

    def test_word_joiner_does_not_hide_a_real_change(self):
        did = self.staged()
        f = self.fake(text="⁠" + BOX_TEXT.replace("two records", "two recordz"), mentions=("@⁠Ann Lee",))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("text differs", r["error"])
        self.assertNotIn("mentions differ", r["error"])
        f.no_input(self)

    def test_word_joiner_does_not_hide_a_wrong_mention(self):
        did = self.staged()
        f = self.fake(text="⁠" + BOX_TEXT, mentions=("@⁠Ann Leee",))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("mentions differ", r["error"])
        f.no_input(self)

    def test_extra_chip(self):
        did = self.staged()
        f = self.fake(chips=("page.html", "old.html"))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("attachment chips differ", r["error"])
        f.no_input(self)

    def test_missing_chip(self):
        did = self.staged()
        f = self.fake(chips=())
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("attachment chips differ", r["error"])
        f.no_input(self)

    def test_other_chip_name(self):
        did = self.staged()
        f = self.fake(chips=("other.html",))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("no chip for page.html", r["error"])
        f.no_input(self)

    def test_changed_link(self):
        did = self.staged()
        f = self.fake(links=("https://example.com/other",))
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("links differ", r["error"])
        f.no_input(self)

    def test_missing_mention(self):
        did = self.staged()
        f = self.fake(mentions=(), text=BOX_TEXT)
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("mentions differ", r["error"])
        f.no_input(self)

    def test_wrong_thread_id(self):
        did = self.staged()
        f = self.fake(tid="19:someoneelse@thread.v2")
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("is not the open chat", r["error"])
        f.no_input(self)

    def test_preview_thread_id(self):
        for i, tid in enumerate(("19:preview-abc", "new-chat:Ann Lee", "8:orgid:abc", "19:abc@thread.v2x")):
            with self.subTest(tid=tid):
                did = self.staged(tid=tid, to=f"Person {i}")
                f = self.fake(tid=tid)
                r = self.send(f, did)
                self.assertEqual(r["exit"], 1, r)
                self.assertIn("not a real chat id", r["error"])
                self.assertEqual(f.calls, [], "refused before touching the browser")

    def test_no_thread_id_new_chat(self):
        did = self.staged(tid=None)
        f = self.fake()
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("no recorded Teams thread id", r["error"])
        self.assertEqual(f.calls, [])

    def test_blank_approval_fields(self):
        did = self.staged()
        f = self.fake()
        for kw, want in (({"by": "  "}, "who approved"), ({"words": ""}, "approver's words"),
                         ({"decision": "\t"}, "decision id")):
            with self.subTest(kw=kw):
                r = self.send(f, did, **kw)
                self.assertEqual(r["exit"], 1, r)
                self.assertIn(want, r["error"])
        self.assertEqual(f.calls, [])
        self.assertEqual(self.log(), [])

    def test_plain_approval_forms(self):
        did = self.staged(to="My notes")
        fake = self.fake()
        for words in ("send", "send it", "send now", "send 3", "send 20261201", "send draft 3",
                      "yes send it", "please send", "Send 20261201 to my notes", "SEND",
                      "  PLEASE \t SEND  DRAFT  3\n to    MY NOTES ", f"send {did}",
                      f"yes send {did} to My notes"):
            with self.subTest(words=words):
                r = self.send(fake, did, words=words, dry_run=True)
                self.assertEqual((r["result"], r["sent"], r["exit"]), ("dry-run", False, 0), r)
        fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_approval_with_exact_draft_id_and_destination(self):
        fake = self.fake()
        for topic, to, destination in (("notes-after-standup", "Hold Music Team", "Hold Music Team"),
                                       ("wait-list", "Wait List", "wait list"),
                                       ("if-cfg", "Fixture O’Neil", "Fixture O´tHER"),
                                       ("quote-test", "Fixture “Docs”", 'fixture "docs"')):
            with self.subTest(topic=topic):
                did = self.staged(to=to, draft_id=f"20261208-0420-{topic}")
                for words in (f"send {did}", f"send {did} to {to}"):
                    self.assertEqual(self.send(fake, did, words=words, dry_run=True)["exit"], 0, words)
                words = f"send 3 to {destination}"
                r = self.send(fake, did, words=words, dry_run=True)
                self.assertEqual(r["exit"], 1 if topic == "if-cfg" else 0, r)
                if topic == "if-cfg":
                    r = self.send(fake, did, words="send now to Fixture O´Neil", dry_run=True)
                    self.assertEqual(r["exit"], 0, r)
                for words in (f"send {did}-extra", f"send draft {did}", f"send 3 to the {to} chat"):
                    self.assertEqual(self.send(fake, did, words=words, dry_run=True)["exit"], 1, words)
        fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_canonically_equivalent_destination(self):
        fake = self.fake()
        for stored, spoken in (("Café Fixture", "Cafe\u0301 Fixture"),
                               ("Cafe\u0301 Other", "Café Other")):
            with self.subTest(destination=stored):
                did = self.staged(to=stored)
                out = self.send(fake, did, words=f"send it to {spoken}", dry_run=True)
                self.assertEqual((out["exit"], out["result"]), (0, "dry-run"), out)
                out = self.send(fake, did, words=f"send it to {spoken}?", dry_run=True)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        fake.no_input(self)

    def test_question_mark_refuses_even_after_exact_destination(self):
        did = self.staged(to="Fixture Questions?")
        fake = self.fake()
        self.assertEqual(self.send(fake, did, words="send it", dry_run=True)["exit"], 0)
        out = self.send(fake, did, words="send it to Fixture Questions?")
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_not_staged_with_current_content(self):
        did = self.staged()
        (drafts.ddir(did) / "draft.md").write_text(MD + "\nmore\n")
        f = self.fake()
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("not 'staged'", r["error"])
        self.assertEqual(f.calls, [])

    def test_expect_hash_mismatch(self):
        did = self.staged()
        f = self.fake()
        r = self.send(f, did, expect_hash="0" * 16)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("the approval is void", r["error"])
        self.assertEqual(f.calls, [])

    def test_hidden_page(self):
        did = self.staged()
        f = self.fake(hidden=True)
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("hidden", r["error"])
        f.no_input(self)
        self.assertFalse([m for m, _ in f.calls if m in ("Target.activateTarget", "Page.bringToFront")])

    def test_two_send_controls(self):
        did = self.staged()
        f = self.fake(extra_send=True)
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        f.no_input(self)

    def test_no_teams_page(self):
        did = self.staged()
        f = self.fake(url="https://example.com/")
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("no Teams page", r["error"])
        f.no_input(self)
        self.assertFalse([m for m, _ in f.calls if m == "Target.createTarget"])

    def test_second_send_refused(self):
        did = self.staged()
        f = self.fake()
        self.assertEqual(self.send(f, did)["exit"], 0)
        g = self.fake()
        m = drafts.load(did)  # even put back to staged by hand, the log still says it went once
        m["status"] = "staged"
        drafts.save(m)
        r = self.send(g, did, decision="D-2")
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("already had a send attempt", r["error"])
        self.assertEqual(g.calls, [])

    def test_crash_after_attempt_line(self):
        did = self.staged()
        f = self.fake()
        log = drafts.root() / ".send-log.jsonl"
        # the process died right after fsyncing its attempt line: no outcome, maybe a torn line after it
        log.write_text(json.dumps({"event": "attempt", "id": did, "at": "2026-12-01T00:00:00Z",
                                   "approval": {"decision_id": "D-0"}}) + "\n" + '{"event": "se')
        r = self.send(f, did)
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("already had a send attempt", r["error"])
        self.assertIn("never logged", r["error"])
        self.assertEqual(f.calls, [])

    def test_crash_between_attempt_and_press_is_still_once(self):
        """A real crash: the sender writes the attempt line, then dies before pressing (a refused press
        stands in for the kill). The draft can never be sent again."""
        did = self.staged()
        f = self.fake()
        if True:
            r = subprocess.run(
                [sys.executable, "-c",
                 "import os, sys; sys.path.insert(0, sys.argv[1]); import drafts_sender as s\n"
                 "async def boom(self, x, y): os._exit(9)\n"
                 "s.SenderCDP.press = boom\n"
                 "sys.exit(s.main(sys.argv[2:]))",
                 str(ROOT / "lib"), did, "--approved-by", "a", "--approval-words", "send it", "--decision-id", "D-9",
                 "--expect-hash", drafts.content_hash(drafts.load(did)), "--expect-thread-id", TID,
                 "--cdp-port", str(f.port)],
                capture_output=True, text=True, timeout=30,
                env={**os.environ, "TEAMS_OUTBOX_LOCK": str(self.root)})
        self.assertEqual(r.returncode, 9, r.stderr)
        f.no_input(self)
        self.assertEqual([x["event"] for x in self.log()], ["attempt"])
        g = self.fake()
        r = self.send(g, did, decision="D-10")
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("already had a send attempt", r["error"])
        self.assertEqual(g.calls, [])

    def test_decision_id_reused_for_another_draft(self):
        a = self.staged()
        f = self.fake()
        self.assertEqual(self.send(f, a, decision="D-7")["exit"], 0)
        b = self.staged(to="Bob Ray")
        g = self.fake()
        r = self.send(g, b, decision="D-7")
        self.assertEqual(r["exit"], 1, r)
        self.assertIn("already approved the send of draft", r["error"])
        self.assertEqual(g.calls, [])

    def test_late_compose_change_refuses(self):
        did = self.staged()
        fake = self.fake()
        evaluate = fake.evaluate

        def changed(expr, session):
            if expr.startswith("/*op:title*/"):
                fake.text += " extra text"
            return evaluate(expr, session)

        fake.evaluate = changed
        out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("compose box changed", out["error"])
        fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_other_approval_words_refuse(self):
        did = self.staged(to="My notes")
        fake = self.fake()
        for words in (
            "A", "901a", "yes", "sending later", "wait, then send", "no, send nothing",
            "don't send", "don’t send", "don´t send", "don`t send", "dont send", "do not send",
            "DO NOT SEND", "do not send it", "cancel the send", "send it tomorrow", "tomorrow",
            "send after Bob replies", "send if", "send if ok", "send if it looks fine", "send once",
            "send once approved", "send when", "send when ready", "not yet", "not yet, send later",
            "send later", "should I send?", "send?", "shall I send it?", "can you send it?", "send now?",
            "send it... or not", "never mind, send it", "send it, actually no", "hmm, send?",
            "send it eventually", "send it soon", "send it in a bit", "send it in an hour",
            "send it tmrw", "send it at noon", "send on Friday", "send it on 12/9", "hold off, send it",
            "send it pending review", "pending", "don't  send", "do n't send", "no send",
            "send it, unless Bob objects", "send it except the link", "maybe send", "I'd send it",
            "I would not send it", "send it - wait", "wait", "send it next week", "send it in 5 minutes",
            "send at 3 pm", "send it Monday", "Send it.", "yes, send it!", "send it please", "send it now",
            "send now please", "ok send it", "go ahead and send it", "send 1 👍", "send it, thanks",
            "yes please send", "send it to Ann", "send it to Bob, not Ann Lee", "send it to my notes?",
        ):
            with self.subTest(words=words):
                out = self.send(fake, did, words=words, dry_run=True)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertIn("Use send, send it, send now, send N, send draft N", out["error"])
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.log(), [])

    def test_decision_id_is_normalized_before_logging_and_reuse(self):
        first, second = self.staged(), self.staged(to="Fixture Other")
        good = self.fake()
        self.assertEqual(self.send(good, first, decision="  D-7  ")["exit"], 0)
        good.one_press(self)
        self.assertEqual(self.log()[0]["approval"]["decision_id"], "D-7")
        fake = self.fake()
        out = self.send(fake, second, decision="D-7")
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("already approved", out["error"])
        fake.no_input(self)

    def test_ambiguous_torn_log_refuses(self):
        did = self.staged()
        (drafts.root() / ".send-log.jsonl").write_text('{"event": "attempt", "id":')
        fake = self.fake()
        out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("unreadable or incomplete attempt on line 1", out["error"])
        fake.no_input(self)

    def test_torn_log_scopes_refusals_to_draft_or_decision(self):
        first = self.staged()
        log = drafts.root() / ".send-log.jsonl"
        for i, prefix in enumerate((
            f'{{"event":"attempt","id":"{first}","decision_id":"D-1","approval":',
            f'{{"approval":{{"decision_id":"D-1"}},"event":"attempt","id":"{first}","pid":',
            f'{{"event":"sent","id":"{first}","decision_id":"D-1","mess',
        )):
            with self.subTest(prefix=prefix):
                other = self.staged(to=f"Fixture Other {i}")
                log.write_bytes(b"\n\x00\n" + prefix.encode())
                fake = self.fake()
                for did, decision in ((first, "D-2"), (other, "D-1")):
                    r = self.send(fake, did, decision=decision, dry_run=True)
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn("line 3", r["error"])
                    self.assertIn("back up .send-log.jsonl", r["error"])
                self.assertEqual(fake.calls, [])
                self.assertEqual(self.send(fake, other, decision="D-2")["exit"], 0)
                fake.one_press(self)
                rows = log.read_bytes().split(b"\n")
                self.assertEqual(json.loads(rows[3])["event"], "attempt")
                self.assertEqual(json.loads(rows[4])["event"], "sent")
                # A normal row after the torn one still protects its decision.
                r = self.send(fake, first, decision="D-2", dry_run=True)
                self.assertIn("already approved", r["error"])

    def test_complete_log_record_without_newline_stays_separate(self):
        did = self.staged()
        log = drafts.root() / ".send-log.jsonl"
        log.write_text(json.dumps({"id": "previous", "event": "sent"}))
        fake = self.fake()
        self.assertEqual(self.send(fake, did)["exit"], 0)
        fake.one_press(self)
        self.assertEqual([json.loads(line)["event"] for line in log.read_text().splitlines()],
                         ["sent", "attempt", "sent"])


class Sends(SendBase):
    def test_dry_run_dispatches_nothing_and_logs_nothing(self):
        did = self.staged()
        f = self.fake()
        r = self.send(f, did, dry_run=True)
        self.assertEqual((r["exit"], r["result"], r["sent"]), (0, "dry-run", False), r)
        f.no_input(self)
        self.assertEqual(self.log(), [])
        self.assertFalse((drafts.root() / ".send-log.jsonl").exists())
        self.assertEqual(drafts.state(drafts.load(did)), "staged")
        g = self.fake()  # the decision id stays unused: the real send with it goes through
        self.assertEqual(self.send(g, did)["exit"], 0)

    def test_exactly_one_press_on_send(self):
        did = self.staged()
        f = self.fake()
        r = self.send(f, did)
        self.assertEqual((r["exit"], r["result"], r["sent"]), (0, "sent", True), r)
        f.one_press(self)
        self.assertFalse([m for m, _ in f.calls if m in ("Input.dispatchKeyEvent", "Input.insertText",
                                                         "Target.createTarget", "Target.activateTarget",
                                                         "Page.bringToFront", "Page.navigate")])
        ev = [x["event"] for x in self.log()]
        self.assertEqual(ev, ["attempt", "sent"])
        att = self.log()[0]
        self.assertEqual(att["approval"]["by"], "Test Approver")
        self.assertEqual(att["approval"]["words"], "yes send it")
        self.assertEqual(att["approval"]["decision_id"], "D-1")
        self.assertEqual(att["thread_id"], TID)
        m = drafts.load(did)
        self.assertEqual(m["status"], "sent")
        sent = [e for e in m["history"] if e["event"] == "sent"][-1]
        self.assertEqual(sent["how"], "send")
        self.assertEqual(sent["approval"]["decision_id"], "D-1")
        self.assertIn("mid", r)  # tafk reads mid|message_id|messageId from the last line

    def test_the_press_surface_is_on_the_sent_row_not_the_receipt(self):
        """Q849: the sent row and the draft history say where Send was pressed (the Teams app or a browser page,
        with the port); the stdout receipt keeps its exact key set, which tafk checks."""
        did = self.staged(draft_id="d-browser-surface")  # renamed so the second draft can take the same name
        f = self.fake()
        r = self.send(f, did)
        self.assertEqual(r["exit"], 0, r)
        self.assertNotIn("surface", r)
        sent = [x for x in self.log() if x["event"] == "sent"][-1]
        self.assertEqual((sent.get("surface"), sent.get("port")), ("browser", f.port), sent)
        did2 = self.staged()
        g = self.fake()
        g.browser = "Edg/150.0"
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CDP_PORT": str(g.port)}):
            r = self.send(g, did2, decision="D-2")
        self.assertEqual(r["exit"], 0, r)
        sent = [x for x in self.log() if x["event"] == "sent"][-1]
        self.assertEqual((sent["id"], sent.get("surface"), sent.get("port")), (did2, "app", g.port), sent)
        hist = [e for e in drafts.load(did2)["history"] if e["event"] == "sent"][-1]
        self.assertEqual(hist.get("surface"), "app", hist)
        h = self.fake()  # a sent row with surface still blocks a resend of the same draft
        self.assertEqual(self.send(h, did2, decision="D-3")["exit"], 1)
        h.no_input(self)

    def test_attempt_line_is_on_disk_before_the_press(self):
        did = self.staged()
        f = self.fake()
        seen = {}
        orig = f.press_send

        def press():
            seen["log"] = (drafts.root() / ".send-log.jsonl").read_text()
            orig()
        f.press_send = press
        self.assertEqual(self.send(f, did)["exit"], 0)
        self.assertIn('"event": "attempt"', seen["log"])
        self.assertNotIn('"event": "sent"', seen["log"])

    def test_unconfirmed(self):
        did = self.staged()
        f = self.fake(sends_ok=False)
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "0.3"}):
            r = self.send(f, did)
        self.assertEqual((r["exit"], r["result"], r["sent"]), (3, "unconfirmed", None), r)
        f.one_press(self)
        self.assertEqual([x["event"] for x in self.log()], ["attempt", "unconfirmed"])
        m = drafts.load(did)
        self.assertEqual(m["status"], "sent")
        self.assertEqual([e for e in m["history"] if e["event"] == "sent"][-1]["how"], "send-unconfirmed")

    def fault_in_sender(self, code):
        script = self.root / "sender.py"
        script.write_text(f"import sys\nsys.path.insert(0, {str(ROOT / 'lib')!r})\n"
                          + "import drafts_sender as sender\n" + code + "\nsys.exit(sender.main())\n")
        return patch.dict(os.environ, {"WHOSAID_DRAFTS_SENDER": shlex.join([sys.executable, str(script)])})

    def assert_unconfirmed(self, out, did, fake):
        self.assertEqual(fake.sent, 1)
        self.assertEqual([p["type"] for _, p in fake.inputs].count("mousePressed"), 1)
        self.assertEqual(drafts.send_log(did)[0]["event"], "attempt")
        self.assertEqual((out["exit"], out.get("result"), out["sent"]), (3, "unconfirmed", None), out)

    def test_connection_lost_after_press(self):
        did = self.staged()
        fake = self.fake()
        fake.disconnect_on_press = True
        self.assert_unconfirmed(self.send(fake, did), did, fake)

    def test_outcome_log_write_fails_after_press(self):
        did = self.staged()
        fake = self.fake()
        with self.fault_in_sender("""
append = sender.append_log
def fail_outcome(record):
    if record["event"] != "attempt":
        raise OSError("fixture: cannot write outcome")
    append(record)
sender.append_log = fail_outcome
"""):
            out = self.send(fake, did)
        self.assert_unconfirmed(out, did, fake)
        self.assertEqual([row["event"] for row in self.log()], ["attempt"])
        self.assertIn("cannot write outcome", out["error"])

    def test_failed_save_clears_only_its_own_attempt_before_press(self):
        did = self.staged()
        fake = self.fake()
        with self.fault_in_sender("""
def fail_save(draft):
    raise OSError("fixture: cannot save draft")
sender.drafts.save = fail_save
"""):
            out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("Draft save failed. Nothing was pressed. The attempt was cleared", out["error"])
        fake.no_input(self)
        attempt, abort = self.log()
        self.assertEqual((attempt["event"], abort["event"]), ("attempt", "aborted"))
        self.assertEqual(attempt["attempt_id"], abort["attempt_id"])
        other = self.staged(to="Fixture Other")
        out = self.send(fake, other)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("already approved the send of draft", out["error"])
        fake.no_input(self)
        self.assertEqual(self.send(fake, did)["exit"], 0)
        fake.one_press(self)

    def test_failed_save_and_abort_give_manual_repair_steps(self):
        did = self.staged()
        fake = self.fake()
        with self.fault_in_sender("""
append = sender.append_log
def fail_abort(record):
    if record["event"] == "aborted":
        raise OSError("fixture: cannot record abort")
    append(record)
def fail_save(draft):
    raise OSError("fixture: cannot save draft")
sender.append_log = fail_abort
sender.drafts.save = fail_save
"""):
            out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("Draft save failed. Nothing was pressed", out["error"])
        self.assertIn(self.log()[0]["attempt_id"], out["error"])
        self.assertIn("back up .send-log.jsonl", out["error"])
        self.assertNotIn("check the chat", out["error"])
        fake.no_input(self)

    def test_signal_during_save_aborts_before_press(self):
        # #300: a real SIGTERM or SIGHUP while the draft saves (sync code inside the loop) stops the send before the
        # press, records the abort and says nothing was pressed, as a save error does.
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name):
                did = self.staged(to=f"Fixture {sig.name}")
                fake = self.fake()
                before = len(self.log())
                with self.fault_in_sender(f"""
import os, signal
def signal_save(draft):
    os.kill(os.getpid(), signal.{sig.name})
sender.drafts.save = signal_save
"""):
                    out = self.send(fake, did, decision=f"D-{sig.name}")
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertIn(f"Interrupted by {sig.name}", out["error"])
                self.assertIn("Nothing was pressed. The attempt was cleared", out["error"])
                fake.no_input(self)
                attempt, abort = self.log()[before:]
                self.assertEqual((attempt["event"], abort["event"]), ("attempt", "aborted"))
                self.assertEqual(attempt["attempt_id"], abort["attempt_id"])

    def test_term_and_hup_emit_json_for_wrapper_and_child(self):
        for direct in (False, True):
            for sig in (signal.SIGTERM, signal.SIGHUP):
                with self.subTest(direct=direct, sig=sig):
                    did = self.staged(to=f"Fixture {int(direct)} {sig.name}")
                    fake = self.fake(sends_ok=False)
                    lock = self.root / "fixture-parent-lock"
                    lock.touch()
                    cmd = ([sys.executable, SENDER] if direct else [str(ROOT / "whosaid"), "drafts", "send"])
                    cmd += [did, "--approved-by", "Tester", "--approval-words", "send it",
                            "--decision-id", f"D-{int(direct)}-{sig.name}",
                            "--expect-hash", drafts.content_hash(drafts.load(did)), "--expect-thread-id", TID,
                            "--cdp-port", str(fake.port)]
                    press = fake.press_send
                    reached = threading.Event()

                    def mark_pressed():
                        press()
                        reached.set()

                    fake.press_send = mark_pressed
                    env = {**os.environ, "WHOSAID_PYTHON": sys.executable, "TEAMS_OUTBOX_LOCK": str(lock),
                           "WHOSAID_SENDER_CONFIRM": "30"}
                    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as p:
                        try:
                            self.assertTrue(reached.wait(15), "the fake did not receive the press")
                            os.kill(p.pid, sig)
                            stdout, stderr = p.communicate(timeout=15)
                        finally:
                            if p.poll() is None:
                                p.kill()
                        self.assertEqual(p.returncode, 3, (stdout, stderr))
                    lines = stdout.splitlines()
                    self.assertEqual(len(lines), 1, stdout)
                    out = json.loads(lines[0])
                    self.assertIn(sig.name, out["error"])
                    self.assert_unconfirmed(out, did, fake)

    def test_child_killed_after_press(self):
        did = self.staged()
        fake = self.fake()
        press = fake.press_send

        def kill_after_press():
            press()
            os.kill(drafts.send_log(did)[0]["pid"], signal.SIGKILL)

        fake.press_send = kill_after_press
        self.assert_unconfirmed(self.send(fake, did), did, fake)

    def test_damaged_send_log_cannot_hide_a_press_or_reuse_its_decision(self):
        did, other = self.staged(), self.staged(to="Fixture Other")
        original = self.fake(sends_ok=False)
        press = original.press_send

        def kill_after_press():
            press()
            os.kill(self.log()[0]["pid"], signal.SIGKILL)

        original.press_send = kill_after_press
        self.assert_unconfirmed(self.send(original, did), did, original)
        staged = drafts.load(did)
        self.assertEqual(staged["status"], "staged")
        other_staged = drafts.load(other)
        log = drafts.root() / ".send-log.jsonl"
        good = log.read_bytes()
        legacy_attempt = json.loads(good)
        del legacy_attempt["attempt_id"], legacy_attempt["decision_id"]
        legacy = json.dumps(legacy_attempt, sort_keys=True).encode() + b"\n"
        other_attempt = b'{"event":"attempt","id":"unrelated","decision_id":"D-Z",'
        tail = b'{"event":"sent","id":"unrelated"'
        cases = (
            ("untouched", good, False),
            ("leading BOM", b"\xef\xbb\xbf" + good, False),
            ("UTF-16", good.decode().encode("utf-16"), True),
            ("NUL prefix", b"\0" * 8 + good, True),
            ("first byte damaged", b"\xff" + good[1:], True),
            ("first byte missing", good[1:], True),
            ("comma joined", tail + b"}," + good, True),
            ("joined after torn attempt", other_attempt + b'"pi' + legacy, True),
            ("joined after torn sent", tail + b',"mess' + legacy, True),
            ("joined after torn aborted", b'{"event":"aborted","id":"unrelated","at":' + legacy, True),
            ("joined inside a value", other_attempt + b'"unexpected_value":' + legacy, True),
            ("joined without separator", tail + b"}" + good, True),
            ("torn in event", good[:12], True),
            ("torn in id", good[:good.index(b'"id"') + 12], True),
            ("torn after decision", good[:good.index(b'"attempt_id"')], False),
            ("CRLF", good.replace(b"\n", b"\r\n"), False),
            *((f"spliced {event}", json.dumps({**legacy_attempt, "event": event}).encode() + b"\n", True)
              for event in ("sent", "unconfirmed", "aborted")),
        )
        for damage, raw, blocks_everyone in cases:
            with self.subTest(damage=damage):
                for draft, decision in ((did, "D-1"), (other, "D-1")):
                    with self.subTest(draft=draft):
                        log.write_bytes(raw)
                        drafts.save(staged)
                        drafts.save(other_staged)
                        fake = self.fake()
                        out = self.send(fake, draft, decision=decision)
                        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                        fake.no_input(self)
                log.write_bytes(raw)
                drafts.save(other_staged)
                fake = self.fake()
                out = self.send(fake, other, decision="D-2", dry_run=True)
                self.assertEqual(out["exit"], 1 if blocks_everyone else 0, out)
                if blocks_everyone:
                    self.assertIn("back up .send-log.jsonl", out["error"])
                fake.no_input(self)

    def test_fsync_failure_retry_has_repair_steps(self):
        did = self.staged()
        fake = self.fake()
        with self.fault_in_sender("""
def fail_fsync(_fd):
    raise OSError("fixture: fsync failed")
sender.os.fsync = fail_fsync
"""):
            out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("Nothing was pressed", out["error"])
        self.assertIn("fsync failed", out["error"])
        self.assertEqual([r["event"] for r in self.log()], ["attempt"])
        out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("line 1", out["error"])
        self.assertIn("back up .send-log.jsonl", out["error"])
        fake.no_input(self)
        (drafts.root() / ".send-log.jsonl").write_bytes(b"")
        self.assertEqual(self.send(fake, did)["exit"], 0)
        fake.one_press(self)

    def test_wrapper_timeout_after_press(self):
        did = self.staged()
        fake = self.fake()
        pressed = threading.Event()
        press = fake.press_send

        def mark_pressed():
            press()
            pressed.set()

        fake.press_send = mark_pressed
        popen = subprocess.Popen

        def with_timeout(*args, **kwargs):
            child = popen(*args, **kwargs)

            def communicate(input=None, timeout=None):
                if not pressed.wait(15):
                    raise AssertionError("the fake did not receive the press")
                raise subprocess.TimeoutExpired(child.args, timeout)

            child.communicate = communicate
            return child

        with patch.object(drafts.subprocess, "Popen", side_effect=with_timeout):
            out = self.send(fake, did)
        self.assert_unconfirmed(out, did, fake)

    def test_live_sender_lock_survives_wrapper_kill(self):
        did = self.staged()
        first = self.fake()
        reached, release, pressed = threading.Event(), threading.Event(), threading.Event()
        evaluate = first.evaluate
        press = first.press_send

        def pause_at_title(expr, session):
            if expr.startswith("/*op:title*/"):
                reached.set()
                release.wait(25)
            return evaluate(expr, session)

        def mark_pressed():
            press()
            pressed.set()

        first.evaluate, first.press_send = pause_at_title, mark_pressed
        h = drafts.content_hash(drafts.load(did))
        cmd = [sys.executable, str(ROOT / "lib" / "drafts.py"), "send", did, "--approved-by", "Tester",
               "--approval-words", "send it", "--decision-id", "D-1", "--expect-hash", h,
               "--expect-thread-id", TID, "--cdp-port", str(first.port)]
        parent = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.assertTrue(reached.wait(15), "the sender child did not reach the fake")
            parent.kill()
            parent.wait(timeout=15)
            second = self.fake()
            out = self.send(second, did)
            second.no_input(self)
            self.assertEqual((out["exit"], out["sent"]), (1, False), out)
            self.assertIn("another draft sender", out["error"])
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=15)
            release.set()
            pressed.wait(15)
        self.assertTrue(pressed.is_set(), "the original sender did not press")
        self.assertEqual(first.sent + second.sent, 1)

    def test_slow_reads_precede_final_page_checks(self):
        did = self.staged()
        fake = self.fake()
        trace = self.root / "order"
        evaluate = fake.evaluate
        press = fake.press_send

        def note(operation):
            with trace.open("a") as f:
                f.write(operation + "\n")

        def record_eval(expr, session):
            note(OP_RE.match(expr).group(1))
            return evaluate(expr, session)

        def record_press():
            note("press")
            press()

        fake.evaluate, fake.press_send = record_eval, record_press
        with self.fault_in_sender(f"""
def trace(name):
    original = getattr(sender, name)
    def record(*args):
        with open({str(trace)!r}, "a") as stream:
            stream.write(name + "\\n")
        return original(*args)
    setattr(sender, name, record)
for name in ("check_current_draft", "read_log", "append_log"):
    trace(name)
"""):
            out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (0, True), out)
        operations = trace.read_text().splitlines()
        self.assertEqual(operations[operations.index("title") + 1:operations.index("press")],
                         ["check_current_draft", "compose_state", "footer_chip_names", "send_hit",
                          "read_log", "append_log"], operations)
        fake.one_press(self)

    def test_attempt_added_during_final_button_check_refuses(self):
        did = self.staged()
        fake = self.fake()
        evaluate = fake.evaluate

        def add_attempt(expr, session):
            if expr.startswith("/*op:send_hit*/"):
                dsend.append_log({"event": "attempt", "id": did, "decision_id": "D-1"})
            return evaluate(expr, session)

        fake.evaluate = add_attempt
        out = self.send(fake, did)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("already had a send attempt", out["error"])
        fake.no_input(self)
        self.assertEqual(len(self.log()), 1)

    def test_current_draft_rechecks_stamps_and_payload(self):
        did = self.staged()
        initial = drafts.load(did)
        h = drafts.content_hash(initial)
        appr = {"id": did, "hash": h, "threadId": TID}
        want = {"markdown": MD, "pages": initial["pages"], "mentions": initial["mentions"]}
        self.assertEqual(dsend.check_current_draft(initial, appr, want), initial)
        # Hold digest constant so this exercises the independent dispatch checks, even for covered fields.
        for key, value in (("status", "verified"), ("staged_hash", ""), ("verified_hash", ""),
                           ("to", "Fixture Changed"), ("mentions", []), ("pages", []), ("markdown", "new")):
            with self.subTest(key=key):
                current = {**initial, key: value}
                with (patch.object(drafts, "load", return_value=current),
                      patch.object(drafts, "content_hash", return_value=h),
                      patch.object(drafts, "_draft_text", return_value=current.get("markdown", MD))):
                    with self.assertRaisesRegex(dsend.SendRefused, "staged draft changed during send"):
                        dsend.check_current_draft(initial, appr, want)

    def test_approval_file(self):
        did = self.staged()
        h = drafts.content_hash(drafts.load(did))
        good = self.root / "ok.json"
        good.write_text(json.dumps({"id": did, "hash": h, "threadId": TID,
                                    "words": "send it", "by": "Test Approver", "decision_id": "D-5"}))
        bad_hash = self.root / "bad.json"
        bad_hash.write_text(json.dumps({"id": did, "hash": "f" * 16, "words": "w", "by": "b", "decision_id": "D-6"}))
        bad_id = self.root / "badid.json"
        bad_id.write_text(json.dumps({"id": "other", "hash": h, "words": "w", "by": "b", "decision_id": "D-6"}))
        f = self.fake()
        for p, want in ((bad_hash, "the approval is void"), (bad_id, "the approval is for draft other")):
            with self.subTest(p=p.name):
                r = drafts.send(did, approval_file=str(p), cdp_port=f.port)
                self.assertEqual(r["exit"], 1, r)
                self.assertIn(want, r["error"])
        chan = self.root / "chan.json"
        chan.write_text(json.dumps({**json.loads(good.read_text()), "channelTarget": {"kind": "channel-post"}}))
        r = drafts.send(did, approval_file=str(chan), cdp_port=f.port)
        self.assertNotEqual(r["exit"], 0, r)
        self.assertIn("channelTarget", r["error"])
        self.assertEqual(f.calls, [])
        good.write_text(json.dumps({**json.loads(good.read_text()), "channelTarget": None}))  # null names none
        r = drafts.send(did, approval_file=str(good), cdp_port=f.port)
        self.assertEqual(r["exit"], 0, r)
        f.one_press(self)
        self.assertEqual(self.log()[0]["approval"]["decision_id"], "D-5")

    def test_cli_last_line_is_json(self):
        did = self.staged()
        f = self.fake()
        r = subprocess.run([sys.executable, str(ROOT / "lib" / "drafts.py"), "send", did, "--approved-by", "S",
                            "--approval-words", "send it", "--decision-id", "D-11",
                            "--expect-hash", drafts.content_hash(drafts.load(did)), "--expect-thread-id", TID,
                            "--cdp-port", str(f.port),
                            "--dry-run"], capture_output=True, text=True, timeout=60, env=dict(os.environ))
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["result"], "dry-run")
        f.no_input(self)

    def test_summary_carries_what_an_approval_binds_to(self):
        did = self.staged()
        s = drafts.summary(drafts.load(did))
        self.assertEqual(s["content_hash"], drafts.content_hash(drafts.load(did)))
        self.assertEqual(s["staged_hash"], s["content_hash"])
        self.assertEqual(s["thread_id"], TID)
        self.assertTrue(s["staged_at"])


class ApprovalBinding(SendBase):
    def cli(self, did, fake, approved_hash=None, approved_thread=None, receipt=None, mentions=None):
        env = {**os.environ, "WHOSAID_PYTHON": sys.executable}
        argv = [str(ROOT / "whosaid"), "drafts", "send", did, "--cdp-port", str(fake.port)]
        if receipt:
            argv += ["--approval-file", str(receipt)]
        else:
            argv += ["--approved-by", "Fixture Operator", "--approval-words", "send it",
                     "--decision-id", f"fixture-{did}", "--expect-hash", approved_hash]
            if approved_thread is not None:
                argv += ["--expect-thread-id", approved_thread]
            if mentions is not None:
                argv += ["--expect-mentions", json.dumps(mentions)]
        result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)
        out = json.loads(result.stdout)
        self.assertEqual(result.returncode, out["exit"], result.stderr)
        return out

    def mcp(self, did, fake, approved_hash, approved_thread, mentions=None):
        env = {**os.environ, "WHOSAID_WORKSPACE": str(self.root), "WHOSAID_CDP_PORT": str(fake.port)}
        args = {"id": did, "approved_by": "Fixture Operator", "approval_words": "send it",
                "decision_id": f"fixture-{did}", "expect_hash": approved_hash}
        if approved_thread is not None:
            args["expect_thread_id"] = approved_thread
        if mentions is not None:
            args["expect_mentions"] = mentions
        server = Server(env, "full")
        try:
            return payload(server.call("whosaid_draft_send", args))
        finally:
            server.close()
            server.p.stdin.close()
            server.p.stdout.close()

    def check_cases(self, dispatch):
        for scenario, refusal in (
            ("unchanged", None),
            ("changed_chat", "thread changed"),
            ("changed_content", "content changed"),
            ("changed_during_send", "thread changed"),
            ("browser_chat_changed_during_send", "no longer matches the approved chat"),
            ("old_approval", "approval needs the exact Teams thread id"),
        ):
            with self.subTest(scenario=scenario):
                did = self.staged(to=f"Fixture Chat {scenario}")
                approved_hash = drafts.content_hash(drafts.load(did))
                fake = self.fake(tid=OTHER_TID if scenario == "changed_chat" else TID)
                if scenario == "changed_chat":
                    drafts.write(did, thread_id=OTHER_TID, force=True)
                    self.assertEqual(drafts.content_hash(drafts.load(did)), approved_hash)
                if scenario == "changed_content":
                    drafts.write(did, text=MD + "\nA fresh line.", force=True)
                    drafts.verify(did, voice="off", reason="test")
                    m = drafts.load(did)
                    m["status"], m["staged_hash"] = "staged", drafts.content_hash(m)
                    drafts.save(m)
                    self.assertEqual(drafts.state(m), "staged")
                    self.assertNotEqual(m["staged_hash"], approved_hash)
                if scenario in ("changed_during_send", "browser_chat_changed_during_send"):
                    original = fake.evaluate

                    def change_at_hit(expr, session):
                        if scenario == "changed_during_send" and expr.startswith("/*op:title*/"):
                            drafts.write(did, thread_id=OTHER_TID, force=True)
                        elif scenario == "browser_chat_changed_during_send" and expr.startswith("/*op:send_hit*/"):
                            fake.tid = OTHER_TID
                        return original(expr, session)

                    fake.evaluate = change_at_hit
                out = dispatch(did, fake, approved_hash, None if scenario == "old_approval" else TID)
                if refusal:
                    self.assertEqual((out["exit"], out["ok"], out["sent"]), (1, False, False), out)
                    self.assertIn(refusal, out["error"])
                    self.assertIn("fresh approval", out["error"])
                    if scenario == "old_approval":
                        for clue in ("--expect-hash", "--expect-thread-id", "drafts show ID --json"):
                            self.assertIn(clue, out["error"])
                    self.assertEqual(drafts.send_log(did), [])
                    fake.no_input(self)
                    self.assertEqual(fake.sent, 0)
                    if "during_send" in scenario:
                        op = "title" if scenario == "changed_during_send" else "send_hit"
                        self.assertTrue(any(f"/*op:{op}*/" in args.get("expression", "") for _, args in fake.calls))
                    else:
                        self.assertFalse(fake.calls)
                else:
                    self.assertEqual((out["exit"], out["ok"], out["sent"]), (0, True, True), out)
                    self.assertEqual(out["thread_id"], TID)
                    fake.one_press(self)
                    self.assertEqual(drafts.send_log(did)[0]["approval"]["threadId"], TID)
                print(f"{dispatch.__name__} {scenario}: {out['result']}, sends={fake.sent}")

    def test_cli_approval_binding(self):
        self.check_cases(self.cli)

    def test_mcp_approval_binding(self):
        self.check_cases(self.mcp)

    def test_cli_snapshot_receipt_checks_payload(self):
        did = self.staged()
        fake = self.fake()
        m = drafts.load(did)
        h = drafts.content_hash(m)
        receipt = self.root / "approval.json"
        approved = {"id": did, "hash": h, "adapterHash": h, "threadId": TID, "words": "send it",
                    "by": "Fixture Operator", "decision_id": "fixture-decision", "app": "teams",
                    "destination": m["to"], "bodyHash": hashlib.sha256(MD.encode()).hexdigest(),
                    "mentions": m["mentions"], "attachments": [
                        {"name": self.page.name, "hash": hashlib.sha256(self.page.read_bytes()).hexdigest()}]}
        for field, value in (("app", "other"), ("destination", "Other Fixture"), ("bodyHash", "a" * 64),
                             ("adapterHash", "f" * 16), ("attachments", []), ("mentions", []),
                             ("attachments", [{**approved["attachments"][0], "hash": "f" * 64}]),
                             ("attachments", [{**approved["attachments"][0], "name": "other.html"}])):
            with self.subTest(field=field):
                receipt.write_text(json.dumps({**approved, field: value}))
                out = self.cli(did, fake, receipt=receipt)
                self.assertEqual((out["exit"], out["ok"], out["sent"]), (1, False, False), out)
                self.assertIn("fresh approval", out["error"])
                self.assertFalse(fake.calls)
                self.assertFalse(self.log())
                print(f"cli receipt {field} mismatch: {out['result']}, sends={fake.sent}")
        receipt.write_text(json.dumps({k: v for k, v in approved.items() if k != "threadId"}))
        out = self.cli(did, fake, receipt=receipt)
        self.assertEqual((out["exit"], out["sent"], fake.sent), (1, False, 0), out)
        self.assertIn("fresh approval", out["error"])
        self.assertFalse(fake.calls)
        print(f"cli receipt old approval: {out['result']}, sends={fake.sent}")
        receipt.write_text(json.dumps(approved))
        out = self.cli(did, fake, receipt=receipt)
        self.assertEqual((out["exit"], out["sent"]), (0, True), out)
        fake.one_press(self)
        print(f"cli receipt unchanged: {out['result']}, sends={fake.sent}")

    def test_mention_order_is_required_on_cli_mcp_and_receipt(self):
        mentions = ["Ann Lee", "Fixture Person"]
        for dispatch in (self.cli, self.mcp):
            with self.subTest(dispatch=dispatch.__name__):
                did = self.staged(mentions=mentions, to=f"Fixture {dispatch.__name__}")
                h = drafts.content_hash(drafts.load(did))
                fake = self.fake(text="Fixture Person " + BOX_TEXT, mentions=mentions[::-1])
                original = drafts.load(did)
                drafts.save({**original, "mentions": mentions[::-1]})
                self.assertEqual(drafts.content_hash(drafts.load(did)), h)
                for args in ({}, {"mentions": mentions}):
                    out = dispatch(did, fake, h, TID, **args)
                    self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                    self.assertIn("exact mention order", out["error"])
                    fake.no_input(self)
                if dispatch == self.cli:
                    receipt = self.root / "order.json"
                    receipt.write_text(json.dumps({"id": did, "hash": h, "threadId": TID, "words": "send it",
                                                   "by": "Operator", "decision_id": "D-order", "mentions": mentions}))
                    out = self.cli(did, fake, receipt=receipt)
                    self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                    self.assertIn("exact mention order", out["error"])
                    fake.no_input(self)
                out = dispatch(did, fake, h, TID, mentions=mentions[::-1])
                self.assertEqual((out["exit"], out["sent"]), (0, True), out)
                fake.one_press(self)

    def test_cli_usage_refusal_has_json(self):
        p = subprocess.run([str(ROOT / "whosaid"), "drafts", "send", "--invalid"],
                           env={**os.environ, "WHOSAID_PYTHON": sys.executable},
                           capture_output=True, text=True, timeout=15)
        out = json.loads(p.stdout)
        self.assertEqual((p.returncode, out["exit"], out["sent"]), (2, 2, False), p.stderr)

    def test_cli_environment_and_lock_refusals_have_json(self):
        did = self.staged()
        env = {**os.environ, "WHOSAID_PYTHON": sys.executable}
        commands = [("fixture-missing", env, "no draft"),
                    (did, {**env, dsend.SWITCH: ""}, "sending is off"),
                    (did, env, "outbox locked")]
        drafts.acquire_lock("fixture stage")
        try:
            for current_id, child_env, error in commands:
                proc = subprocess.run([str(ROOT / "whosaid"), "drafts", "send", current_id],
                                      env=child_env, capture_output=True, text=True, timeout=15)
                out = json.loads(proc.stdout)
                self.assertEqual((proc.returncode, out["exit"], out["sent"]), (1, 1, False), out)
                self.assertIn(error, out["error"])
        finally:
            drafts.release_lock()


class RetryField(SendBase):
    """#291: every not_sent receipt carries a boolean retry. true: re-stage the same draft (no new approval)
    and send once more can work. false: stop, the same staged text, approval or setup is refused again."""

    def retry(self, r, want):
        self.assertEqual((r["result"], r["sent"]), ("not_sent", False), r)
        self.assertIs(r.get("retry"), want, r)

    def test_empty_box_already_sent_by_hand_is_stop(self):
        did = self.staged()
        f = self.fake(text="", links=(), mentions=(), chips=())
        f.own.append({"text": OWN_TEXT})
        r = self.send(f, did)
        self.assertIn("text differs", r["error"])
        self.retry(r, False)

    def test_empty_box_not_yet_sent_is_retry(self):
        did = self.staged()
        self.retry(self.send(self.fake(text="", links=(), mentions=(), chips=()), did), True)

    def test_unknown_tab_is_stop(self):
        did = self.staged()
        self.retry(self.send(self.fake(), did, tab="T99"), False)

    def test_posted_copies_is_never_retry(self):
        did = self.staged()
        f = self.fake()
        f.copies = 2
        r = self.send(f, did)
        self.assertEqual((r["result"], r["sent"]), ("unconfirmed", True), r)
        self.assertIs(r.get("retry"), False, r)

    def test_formatting_with_the_same_text_is_stop_and_with_changed_text_is_retry(self):
        want = {"text": "Ann Lee bold", "links": [], "mentions": [], "pages": [], "markup": [["strong", "AnnLeebold"]]}
        box = {"text": "Ann Lee bold", "links": [], "mentions": [], "markup": [], "unexpected": []}
        self.assertFalse(dsend.retryable(dsend.compare(want, box, [])))
        self.assertTrue(dsend.retryable(dsend.compare(want, {**box, "text": "Ann Lee"}, [])))

    def test_switch_off_is_stop(self):
        did = self.staged()
        with patch.dict(os.environ, {dsend.SWITCH: ""}):
            self.retry(self.send(self.fake(), did), False)

    def test_hidden_page_is_retry(self):
        did = self.staged()
        self.retry(self.send(self.fake(hidden=True), did), True)

    def test_changed_box_text_is_retry(self):
        did = self.staged()
        self.retry(self.send(self.fake(text=BOX_TEXT.replace("two records", "two recordz")), did), True)

    def test_missing_chip_is_retry(self):
        did = self.staged()
        self.retry(self.send(self.fake(chips=()), did), True)

    def test_unexpected_class_is_stop(self):
        did = self.staged()
        f = self.fake()
        f.unexpected = ["class on code"]
        r = self.send(f, did)
        self.assertIn("unexpected elements or formatting", r["error"])
        self.retry(r, False)

    def test_a_stop_reason_beside_a_retry_reason_is_stop(self):
        did = self.staged()
        f = self.fake(text=BOX_TEXT.replace("two records", "two recordz"))
        f.unexpected = ["class on code"]
        self.retry(self.send(f, did), False)

    def test_approval_mismatch_is_stop(self):
        did = self.staged()
        self.retry(self.send(self.fake(), did, expect_hash="0" * 16), False)

    def test_verified_not_staged_is_retry(self):
        did = self.staged()
        m = drafts.load(did)
        m["status"] = "verified"
        drafts.save(m)
        r = self.send(self.fake(), did)
        self.assertIn("not 'staged'", r["error"])
        self.retry(r, True)

    def test_edited_after_verify_is_stop(self):
        did = self.staged()
        (drafts.ddir(did) / "draft.md").write_text(MD + "\nmore\n")
        self.retry(self.send(self.fake(), did), False)

    def test_chat_not_open_is_retry(self):
        did = self.staged()
        self.retry(self.send(self.fake(tid=OTHER_TID), did), True)

    def test_no_teams_page_is_retry(self):
        did = self.staged()
        self.retry(self.send(self.fake(url="https://example.com/"), did), True)

    def test_two_send_controls_is_stop(self):
        did = self.staged()
        self.retry(self.send(self.fake(extra_send=True), did), False)

    def test_outbox_lock_busy_is_retry(self):
        did = self.staged()
        drafts.acquire_lock("fixture stage")
        try:
            r = self.send(self.fake(), did)
        finally:
            drafts.release_lock()
        self.assertIn("outbox locked", r["error"])
        self.retry(r, True)

    def test_second_send_is_stop(self):
        did = self.staged()
        self.assertEqual(self.send(self.fake(), did)["exit"], 0)
        m = drafts.load(did)
        m["status"] = "staged"
        drafts.save(m)
        self.retry(self.send(self.fake(), did, decision="D-2"), False)

    def test_unknown_draft_is_stop(self):
        self.retry(drafts.send("fixture-missing", approved_by="a", approval_words="send it", decision_id="d"), False)

    def test_dry_run_refusal_carries_it_too(self):
        did = self.staged()
        self.retry(self.send(self.fake(hidden=True), did, dry_run=True), True)

    def test_unconfirmed_is_never_retry(self):
        did = self.staged()
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "0.3"}):
            r = self.send(self.fake(sends_ok=False), did)
        self.assertEqual(r["result"], "unconfirmed", r)
        self.assertIs(r.get("retry"), False, r)

    def test_a_sender_without_the_field_reads_as_stop(self):
        did = self.staged()
        script = self.root / "old_sender.py"
        script.write_text('import json, sys\nprint(json.dumps({"ok": False, "result": "not_sent", "sent": False, '
                          '"error": "x", "retry": "yes"}))\nsys.exit(1)\n')
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_SENDER": shlex.join([sys.executable, str(script)])}):
            self.retry(self.send(self.fake(), did), False)

    def test_mcp_refusal_carries_it(self):
        did = self.staged()
        out = ApprovalBinding.mcp(self, did, self.fake(hidden=True), drafts.content_hash(drafts.load(did)), TID)
        self.retry(out, True)

    def test_cli_and_usage_refusals_carry_it(self):
        did = self.staged()
        env = {**os.environ, "WHOSAID_PYTHON": sys.executable}
        for argv, want in ((["drafts", "send", "--invalid"], False),
                           (["drafts", "send", did, "--approved-by", "a", "--approval-words", "send it",
                             "--decision-id", "d", "--expect-hash", drafts.content_hash(drafts.load(did)),
                             "--expect-thread-id", TID, "--cdp-port", str(self.fake(hidden=True).port)], True)):
            p = subprocess.run([str(ROOT / "whosaid"), *argv], env=env, capture_output=True, text=True, timeout=60)
            out = json.loads(p.stdout.strip().splitlines()[-1])
            self.assertIs(out.get("retry"), want, (argv[:3], out, p.stderr[-300:]))


# The receipt fields a confirmed native send prints (what an outbox reading the receipt checks), and the
# approval echo it binds. A snapshot send must print exactly this shape (mid null here: the fake page gives no message id).
RECEIPT_FIELDS = {"id", "chat", "thread_id", "hash", "target", "title", "ok", "result", "sent", "box_emptied",
                  "message_shown", "mid", "attempt_at", "approval", "exit"}
SNAP_TID = "19:5e1f0a9c2b7d4e33@thread.v2"


class SnapshotReceipt(SendBase):
    """`drafts send ID --snapshot --approval-file F`: an outbox snapshot receipt (body file, attachment files,
    thread) sent without any draft in this store."""

    def snapshot(self, draft_id="ob-7f3a", body=MD, mentions=("Ann Lee",), number=4, **over) -> Path:
        d = self.root / f"send-{draft_id}"
        d.mkdir(exist_ok=True)
        (d / "body").write_text(body, encoding="utf-8")
        (d / "attachment-0").write_bytes(self.page.read_bytes())
        h = hashlib.sha256(body.encode()).hexdigest()
        rec = {"id": draft_id, "hash": h, "bodyHash": h, "words": f"send {number}", "by": "Fixture Approver",
               "decision_id": "fixture-decision-1", "at": "2026-01-01T00:00:00Z", "approval": "a" * 12,
               "number": number, "version": "b" * 12, "app": "teams", "destination": "Ann Lee",
               "threadId": SNAP_TID, "body_file": str(d / "body"),
               "attachments": [{"name": "page.html", "hash": hashlib.sha256(self.page.read_bytes()).hexdigest(),
                                "path": str(d / "attachment-0")}]}
        if mentions is not None:
            rec["mentions"] = list(mentions)
        rec.update(over)
        receipt = d / "approval.json"
        receipt.write_text(json.dumps(rec))
        return receipt

    def cli(self, draft_id, receipt, fake, *extra):
        env = {**os.environ, "WHOSAID_PYTHON": sys.executable}
        p = subprocess.run([str(ROOT / "whosaid"), "drafts", "send", draft_id, "--snapshot", "--approval-file",
                            str(receipt), "--cdp-port", str(fake.port), *extra],
                           env=env, capture_output=True, text=True, timeout=60)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(p.returncode, out["exit"], (p.stderr, out))
        return out

    def no_store(self, draft_id):
        self.assertFalse(drafts.ddir(draft_id).exists(), "a snapshot send wrote the draft store")

    def test_dry_run_passes_from_the_receipt_alone(self):
        fake = self.fake(tid=SNAP_TID)
        out = self.cli("ob-7f3a", self.snapshot(), fake, "--dry-run")
        self.assertEqual((out["exit"], out["result"], out["sent"]), (0, "dry-run", False), out)
        fake.no_input(self)
        self.assertEqual(self.log(), [])
        self.no_store("ob-7f3a")

    def test_a_null_channel_target_is_a_chat(self):
        fake = self.fake(tid=SNAP_TID)
        plain = self.cli("ob-7f3a", self.snapshot(), fake, "--dry-run")
        self.assertEqual((plain["exit"], plain["result"]), (0, "dry-run"), plain)
        null = self.cli("ob-7f3a", self.snapshot(channelTarget=None), fake, "--dry-run")
        self.assertEqual(null, plain)
        fake.no_input(self)

    def test_dry_run_with_the_app_target_stage_file_gave_stays_in_the_app(self):
        # #302: stage-file --app-only reports {"surface": "app", "target": <the app page id>}; the kit passes that
        # id back as `drafts send --tab`. With no explicit port, resolve_port sends a tab the app lists to the app.
        fake = self.fake(tid=SNAP_TID, pages=2)
        fake.browser = "Edg/150.0"
        env = {k: v for k, v in os.environ.items() if k != "WHOSAID_CDP_PORT"}
        env.update({"WHOSAID_PYTHON": sys.executable, "WHOSAID_TEAMS_CDP_PORT": str(fake.port)})
        p = subprocess.run([str(ROOT / "whosaid"), "drafts", "send", "ob-7f3a", "--snapshot", "--approval-file",
                            str(self.snapshot()), "--tab", "T1", "--dry-run"],
                           env=env, capture_output=True, text=True, timeout=60)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((p.returncode, out["exit"], out["result"], out.get("target")), (0, 0, "dry-run", "T1"),
                         (p.stderr, out))
        self.assertTrue(fake.calls, "the send never reached the app's port")
        fake.no_input(self)

    def test_changed_hash_or_receipt_refuses_before_any_page_read(self):
        cases = {
            "body edited after approval": lambda r: Path(r).parent.joinpath("body").write_text(MD + "x"),
            "hash changed": {"hash": "c" * 64},
            "bodyHash changed": {"bodyHash": "c" * 64},
            "attachment bytes changed": lambda r: Path(r).parent.joinpath("attachment-0").write_bytes(b"other"),
            "attachment hash changed": {"attachments": [{"name": "page.html", "hash": "c" * 64,
                                                         "path": "attachment-0"}]},
            "send N is not the receipt number": {"words": "send 9"},
            "words not a plain send": {"words": "send it?"},
            "other id": {"id": "ob-other"},
            "other app": {"app": "mail"},
            "not a real chat id": {"threadId": "19:preview"},
            "no number": {"number": "4"},
            "no version": {"version": ""},
            "no approval id": {"approval": None},
        }
        for name, change in cases.items():
            with self.subTest(name):
                fake = self.fake(tid=SNAP_TID)
                if callable(change):
                    receipt = self.snapshot()
                    change(receipt)
                else:
                    receipt = self.snapshot(**change)
                out = self.cli("ob-7f3a", receipt, fake)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertEqual(fake.calls, [], "the page was read before the refusal")
                self.assertEqual(self.log(), [])
        self.no_store("ob-7f3a")

    PLAIN, CARD, LABEL = "not a plain approval", "but the receipt's card is", "the receipt's label"
    # #318: (the receipt's number and label, or no label), the words that approve it, the words that don't and why
    CARDS = (
        ({"number": 186, "label": "186b"},
         ("send 186b", "send draft 186b", "SEND 186B", "yes send 186b", "please send 186b to Ann Lee",
          "send", "send it", "send now", "send ob-7f3a"),
         {"send 186": CARD, "send draft 186": CARD, "send 187b": CARD, "send 186c": CARD, "send 186b2": CARD,
          "send 0186b": CARD, "yes send 186 to Ann Lee": CARD,
          "send 186a": PLAIN, "send 186 b": PLAIN, "send 186b and 187": PLAIN, "send 186b send 187": PLAIN,
          "send 186 send 186b": PLAIN, "send 186bb": PLAIN, "send 186b?": PLAIN, "send 186b.": PLAIN,
          "send 186b to Bo Chen": PLAIN, "don't send 186b": PLAIN, "186b": PLAIN, "yes": PLAIN, "b": PLAIN, "send <id>": PLAIN}),
        ({"number": 186, "label": "186z2"}, ("send 186z2", "Send Draft 186Z2"),
         {"send 186z": CARD, "send 186": CARD, "send 186z3": CARD, "send 186z22": CARD, "send 186b2": CARD,
          "send 186z02": PLAIN, "send 186z 2": PLAIN}),
        ({"number": 186, "label": "186"}, ("send 186", "send draft 186", "send it", "send 0186"),
         {"send 186b": CARD, "send 187": CARD, "send 186a": PLAIN, "send 18 6": PLAIN}),
        ({"number": 186}, ("send 186", "send draft 186", "send it", "send 0186"),
         {"send 186b": CARD, "send 186z2": CARD, "send 187": CARD, "send 186a": PLAIN}),
        *(({"number": 186, "label": label}, (),
           dict.fromkeys(("send 186", "send 186b", "send 187b", "send it"), "the receipt's label"))
          for label in ("187b", "187", "86b", "0186b", "186a", "186B", "186 b", "186bb", "186b\n", "b", "", None, 186,
                        ["186b"])),
    )

    def test_send_card_names_the_whole_label(self):
        for card, passes, refusals in self.CARDS:
            for words in passes:
                with self.subTest(card=card, words=words, want="approved"):
                    snap = dsend.read_snapshot("ob-7f3a", str(self.snapshot(**card, words=words)))
                    self.assertEqual(snap["rec"]["words"], words)
            for words, why in refusals.items():
                with self.subTest(card=card, words=words, want="refused"):
                    with self.assertRaises(dsend.SendRefused) as refused:
                        dsend.read_snapshot("ob-7f3a", str(self.snapshot(**card, words=words)))
                    self.assertIn(why, str(refused.exception))

    def test_a_draft_id_that_reads_as_a_label_is_checked_as_one(self):
        for words, label, ok in (("send 187b", "187b", True), ("send 187b", "188b", False)):
            with self.subTest(label=label):
                receipt = self.snapshot(draft_id="187b", number=int(label[:3]), label=label, words=words)
                if ok:
                    dsend.read_snapshot("187b", str(receipt))
                else:
                    with self.assertRaisesRegex(dsend.SendRefused, self.CARD):
                        dsend.read_snapshot("187b", str(receipt))

    def test_a_draft_id_that_starts_like_a_label_approves_no_card(self):
        for draft_id, card, ok in (("187 b", {"number": 186, "label": "186b"}, False),
                                   ("187 x", {"number": 4}, False), ("186a", {"number": 186, "label": "186b"}, False),
                                   ("186b and 187", {"number": 186, "label": "186b"}, False),
                                   ("draft 187 b", {"number": 186, "label": "186b"}, False),
                                   ("187b2 x", {"number": 186, "label": "186b"}, False),
                                   ("20261201-1200-dns", {"number": 186, "label": "186b"}, True)):
            with self.subTest(draft_id=draft_id, card=card):
                refused = dsend.words_refusal(f"send {draft_id}", {"id": draft_id, "to": "Ann Lee"}, card)
                self.assertIsNone(refused) if ok else self.assertIn(self.PLAIN, refused)
        with self.assertRaisesRegex(dsend.SendRefused, self.PLAIN):
            dsend.read_snapshot("187 b", str(self.snapshot("187 b", number=186, label="186b", words="send 187 b")))

    def test_a_card_named_inside_the_id_or_the_destination_must_be_this_card(self):
        plain, lettered = {"number": 186}, {"number": 186, "label": "186b"}
        for words, draft_id, to, card, why in (
                ("send x send 187", "x send 187", "Ann Lee", plain, self.CARD),
                ("send x send 187", "x send 187", "Ann Lee", lettered, self.CARD),
                ("send x send 186c", "x send 186c", "Ann Lee", lettered, self.CARD),
                ("send x send 186", "x send 186", "Ann Lee", plain, None),
                ("send it to Team send 187", "ob-7f3a", "Team send 187", plain, self.CARD),
                ("send to Team send draft 187", "ob-7f3a", "Team send draft 187", lettered, self.CARD),
                ("send 186 to Team send 187", "ob-7f3a", "Team send 187", plain, None),
                ("send 186b to Team send 187", "ob-7f3a", "Team send 187", lettered, None),
                ("send x send 186 to Team send 187", "x send 186", "Team send 187", plain, self.CARD),
                ("send x send 187 to Team send 186", "x send 187", "Team send 186", plain, self.CARD),
                ("Send It to Team  SEND  187", "ob-7f3a", "Team  SEND  187", plain, self.CARD),
                ("send 187b", "187b", "Ann Lee", None, None),
                ("send it to Team send 187", "ob-7f3a", "Team send 187", None, None)):
            with self.subTest(words=words, card=card):
                refused = dsend.words_refusal(words, {"id": draft_id, "to": to}, card)
                self.assertIsNone(refused) if why is None else self.assertIn(why, refused or "sent")

    def test_only_ascii_letters_and_any_length_of_number_are_read(self):
        m = {"id": "ob-7f3a", "to": "Ann Lee"}
        for words, label, why in (("send 186s", "186s", None), ("send 186\u017f", "186s", self.PLAIN),
                                  ("send 186k", "186k", None), ("send 186\u212a", "186k", self.PLAIN),
                                  ("send \uff11\uff18\uff16b", "186b", self.PLAIN),
                                  ("send " + "9" * 5000, "186", self.CARD), ("send 000186", "186", None)):
            with self.subTest(words=words[:12], label=label):
                refused = dsend.words_refusal(words, m, {"number": 186, "label": label})
                self.assertIsNone(refused) if why is None else self.assertIn(why, refused)
        self.assertIsNone(dsend.words_refusal("send 0", m, {"number": 0}))

    def test_lettered_card_sends_once_and_another_label_reads_no_page(self):
        fake = self.fake(tid=SNAP_TID)
        for words in ("send 186", "send 186c"):
            out = self.cli("ob-7f3a", self.snapshot(number=186, label="186b", words=words), fake)
            self.assertEqual((out["exit"], out["sent"]), (1, False), out)
            self.assertIn(self.CARD, out["error"])
        self.assertEqual((fake.calls, self.log()), ([], []))
        receipt = self.snapshot(number=186, label="186b", words="send 186b")
        out = self.cli("ob-7f3a", receipt, fake)
        self.assertEqual((out["exit"], out["sent"], out["approval"]["words"]), (0, True, "send 186b"), out)
        self.assertNotIn("label", out["approval"])  # the outbox compares the echo key by key
        fake.one_press(self)
        self.assertEqual(self.log()[0]["snapshot"],
                         {"approval": "a" * 12, "number": 186, "version": "b" * 12, "label": "186b"})

    def test_the_outbox_read_back_receipt_still_reads(self):
        # an outbox reads the box back before any approval: bare "send", number 0, no label, and only a dry run
        fake = self.fake(tid=SNAP_TID)
        out = self.cli("ob-7f3a", self.snapshot(number=0, words="send", by="readback", version="readback"), fake,
                       "--dry-run")
        self.assertEqual((out["exit"], out["result"]), (0, "dry-run"), out)
        fake.no_input(self)

    def test_approval_file_of_a_store_draft_names_the_whole_label(self):
        # the same receipt without --snapshot: the draft is in this store, the card is still the receipt's
        did = self.staged(to="My notes", mentions=())
        m = drafts.load(did)
        rec = {"id": did, "hash": drafts.content_hash(m), "threadId": m["thread_id"], "by": "Test Approver",
               "decision_id": "D-318"}
        fake = self.fake(mentions=(), text=BOX_TEXT.removeprefix("Ann Lee "))
        receipt = self.root / "store-approval.json"
        for card, words, why in (
                ({"number": 186, "label": "186b"}, "send 186b", None),
                ({"number": 186, "label": "186b"}, "send it", None),
                ({"number": 186, "label": "186"}, "send 186", None),
                ({"number": 186}, "send 186", None),
                ({}, "send 186", None),
                ({"number": 186, "label": "186b"}, "send 186", self.CARD),
                ({"number": 186, "label": "186b"}, "send 186c", self.CARD),
                ({"number": 186, "label": "186b"}, "send 186a", self.PLAIN),
                ({"number": 186, "label": "186"}, "send 186b", self.CARD),
                ({"number": 186}, "send 186b", self.CARD),
                ({"number": 186}, "send 187", self.CARD),
                ({"number": 186, "label": "187b"}, "send 187b", self.LABEL),
                ({"label": "186b"}, "send 186b", "the receipt's number"),
                ({"number": "186"}, "send 186", "the receipt's number"),
                ({"number": True}, "send it", "the receipt's number"),
                ({}, "send 186b", self.PLAIN)):
            with self.subTest(card=card, words=words):
                receipt.write_text(json.dumps({**rec, **card, "words": words}))
                out = drafts.send(did, approval_file=str(receipt), dry_run=True, cdp_port=fake.port)
                self.assertEqual(out["exit"], 1 if why else 0, out)
                if why:
                    self.assertIn(why, out["error"])
        fake.no_input(self)

    def test_the_approval_flags_name_no_letter(self):
        did = self.staged(to="My notes")
        fake = self.fake()
        for words in ("send 186b", "send draft 186b", "send 186z2"):
            with self.subTest(words=words):
                out = self.send(fake, did, words=words, dry_run=True)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertIn(self.PLAIN, out["error"])
        self.assertEqual(fake.calls, [])

    def test_an_id_that_is_also_a_store_draft_refuses(self):
        did = self.staged()
        fake = self.fake(tid=SNAP_TID)
        out = self.cli(did, self.snapshot(draft_id=did), fake)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("also a whosaid draft", out["error"])
        self.assertEqual(fake.calls, [])

    def test_snapshot_changed_during_send_refuses(self):
        receipt = self.snapshot()
        snap = dsend.read_snapshot("ob-7f3a", str(receipt))
        m, appr = dsend.snapshot_draft(snap), dsend.snapshot_approval(snap)
        want = dsend.expected(m, {**appr, "body": snap["body"]})
        self.assertEqual(dsend.recheck_snapshot(m, appr, want), m)
        receipt.parent.joinpath("body").write_text(MD + "x")
        with self.assertRaisesRegex(dsend.SendRefused, "content changed after approval"):
            dsend.recheck_snapshot(m, appr, want)

    def test_another_card_in_the_receipt_during_send_refuses(self):
        first = {"number": 186, "label": "186b", "words": "send it"}
        for change in ({"label": "186c"}, {"number": 187, "label": "187b"}, {"version": "c" * 12},
                       {"approval": "c" * 12}, {"words": "send now"}):
            with self.subTest(change=change):
                snap = dsend.read_snapshot("ob-7f3a", str(self.snapshot(**first)))
                m, appr = dsend.snapshot_draft(snap), dsend.snapshot_approval(snap)
                want = dsend.expected(m, {**appr, "body": snap["body"]})
                self.assertEqual(dsend.recheck_snapshot(m, appr, want), m)
                self.snapshot(**{**first, **change})
                with self.assertRaisesRegex(dsend.SendRefused, "changed during send"):
                    dsend.recheck_snapshot(m, appr, want)

    def test_a_receipt_changed_while_the_page_is_checked_presses_nothing(self):
        # the whole CLI send: the receipt changes after its first read, once the sender is on the page
        card = {"number": 186, "label": "186b", "words": "send it"}
        other = self.root / "other.html"
        other.write_text("<html>other</html>")
        attachment = [{"name": "page.html", "path": str(other), "hash": hashlib.sha256(other.read_bytes()).hexdigest()}]
        for change, mentions in (({"label": "186c"}, ("Ann Lee",)), ({"words": "send now"}, ("Ann Lee",)),
                                 ({"attachments": attachment}, ("Ann Lee",)), ({"attachments": attachment}, None),
                                 ({}, None)):
            with self.subTest(change=list(change), mentions=mentions):
                fake = self.fake(tid=SNAP_TID, text=BOX_TEXT if mentions else BOX_TEXT.removeprefix("Ann Lee "),
                                 mentions=mentions or ())
                receipt = self.snapshot(mentions=mentions, **card)
                original, changed = fake.evaluate, []

                def change_at_title(expr, session):
                    if expr.startswith("/*op:title*/") and not changed:
                        changed.append(self.snapshot(mentions=mentions, **{**card, **change}))
                    return original(expr, session)

                fake.evaluate = change_at_title
                out = self.cli("ob-7f3a", receipt, fake)
                self.assertTrue(changed)
                if change:
                    self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                    self.assertIn("changed during send", out["error"])
                    fake.no_input(self)
                    self.assertEqual(self.log(), [])
                else:  # the control: the same receipt written again still sends
                    self.assertEqual((out["exit"], out["sent"]), (0, True), out)
                    fake.one_press(self)

    def test_confirmed_press_without_message_id_is_sent_with_the_native_receipt_shape(self):
        for mentions, box in ((("Ann Lee",), BOX_TEXT), (None, BOX_TEXT.removeprefix("Ann Lee "))):
            with self.subTest(mentions=mentions):
                draft_id = "ob-7f3a" if mentions else "ob-9c4e"
                fake = self.fake(tid=SNAP_TID, text=box, mentions=mentions or ())
                receipt = self.snapshot(draft_id=draft_id, mentions=mentions, decision_id=f"fixture-{draft_id}")
                out = self.cli(draft_id, receipt, fake)
                self.assertEqual(out["exit"], 0, out)
                fake.one_press(self)
                self.assertEqual(set(out), RECEIPT_FIELDS)
                self.assertEqual((out["exit"], out["ok"], out["result"], out["sent"], out["mid"]),
                                 (0, True, "sent", True, None), out)
                self.assertTrue(out["box_emptied"] and out["message_shown"], out)
                rec = json.loads(receipt.read_text())
                self.assertEqual((out["id"], out["chat"], out["thread_id"], out["hash"]),
                                 (draft_id, rec["destination"], rec["threadId"], rec["hash"]))
                echo = {k: rec[k] for k in ("id", "hash", "by", "words", "decision_id")}
                echo.update(file=os.path.abspath(receipt), session="sess-250")
                if mentions:
                    echo.update({k: rec[k] for k in ("threadId", "app", "destination", "bodyHash", "mentions")},
                                attachments=[{k: x[k] for k in ("name", "hash")} for x in rec["attachments"]])
                self.assertEqual(out["approval"], echo)
                log = [x for x in self.log() if x["id"] == draft_id]
                self.assertEqual([x["event"] for x in log], ["attempt", "sent"])
                self.assertEqual(log[0]["snapshot"], {k: rec[k] for k in ("approval", "number", "version")})
                self.no_store(draft_id)
                again = self.cli(draft_id, receipt, self.fake(tid=SNAP_TID))
                self.assertEqual((again["exit"], again["sent"]), (1, False), again)

    def test_press_not_confirmed_is_unclear(self):
        fake = self.fake(tid=SNAP_TID, sends_ok=False)
        out = self.cli("ob-7f3a", self.snapshot(), fake)
        fake.one_press(self)
        self.assertEqual((out["exit"], out["result"], out["sent"]), (3, "unconfirmed", None), out)
        self.assertEqual([x["event"] for x in self.log()], ["attempt", "unconfirmed"])
        self.no_store("ob-7f3a")


PREVIEW_TID = "19:preview-0a1b2c3d"
MADE_TID = "19:9a8b7c6d5e4f3a2b@thread.v2"
TO_BOTH = {"aria": "", "text": "", "chips": ["Ann Lee", "Bo Chen"], "names": []}


class NewChatSend(SendBase):
    """#315: a snapshot receipt with members and no threadId: Send makes the chat, once, and the receipt names it."""

    snapshot, cli, no_store = SnapshotReceipt.snapshot, SnapshotReceipt.cli, SnapshotReceipt.no_store

    def new_chat(self, **over):
        return self.snapshot(**{"threadId": None, "members": ["Ann Lee", "Bo Chen"],
                                "destination": "Ann Lee and Bo Chen", **over})

    def pane(self, to=TO_BOTH, tid=PREVIEW_TID, made=MADE_TID, **kw):
        f = self.fake(tid=tid, **kw)
        f.to_field, f.made = (dict(to) if to else None), made
        return f

    def test_a_new_chat_send_presses_once_and_names_the_chat_it_made(self):
        fake = self.pane()
        receipt = self.new_chat()
        out = self.cli("ob-7f3a", receipt, fake)
        self.assertEqual(out["exit"], 0, out)
        fake.one_press(self)
        self.assertEqual(set(out), RECEIPT_FIELDS, "a new chat keeps the receipt's key set")
        self.assertEqual((out["ok"], out["result"], out["sent"], out["thread_id"], out["chat"]),
                         (True, "sent", True, MADE_TID, "Ann Lee and Bo Chen"), out)
        rec = json.loads(receipt.read_text())
        echo = {k: rec[k] for k in ("id", "hash", "by", "words", "decision_id")}
        echo.update(file=os.path.abspath(receipt), session="sess-250", threadId=None, app="teams",
                    destination="Ann Lee and Bo Chen", bodyHash=rec["bodyHash"], mentions=["Ann Lee"],
                    members=["Ann Lee", "Bo Chen"],
                    attachments=[{k: x[k] for k in ("name", "hash")} for x in rec["attachments"]])
        self.assertEqual(out["approval"], echo)
        log = [x for x in self.log() if x["id"] == "ob-7f3a"]
        self.assertEqual([x["event"] for x in log], ["attempt", "sent"])
        self.assertEqual((log[0]["thread_id"], log[0]["members"]), (None, ["Ann Lee", "Bo Chen"]))
        self.assertEqual(log[1]["thread_id"], MADE_TID)
        self.no_store("ob-7f3a")
        again = self.cli("ob-7f3a", receipt, self.pane())
        self.assertEqual((again["exit"], again["sent"]), (1, False), again)

    def test_dry_run_reads_the_new_chat_pane_and_presses_nothing(self):
        fake = self.pane()
        out = self.cli("ob-7f3a", self.new_chat(), fake, "--dry-run")
        self.assertEqual((out["exit"], out["result"], out["sent"], out["thread_id"]), (0, "dry-run", False, None), out)
        fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_no_plain_send_words_means_no_press_for_a_new_chat(self):
        for words in ("send it?", "ok", "sure, go ahead", "don't send"):
            with self.subTest(words=words):
                fake = self.pane()
                out = self.cli("ob-7f3a", self.new_chat(words=words), fake)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertEqual(fake.calls, [], "the page was read before the refusal")
                fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_bad_members_refuse_before_any_page_read(self):
        cases = {
            "empty members": {"members": []},
            "a blank member": {"members": ["Ann Lee", " "]},
            "a member twice": {"members": ["Ann Lee", "ann lee"]},
            "not a list": {"members": "Ann Lee, Bo Chen"},
        }
        for name, over in cases.items():
            with self.subTest(name):
                fake = self.pane()
                out = self.cli("ob-7f3a", self.new_chat(**over), fake)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                self.assertEqual(fake.calls, [], "the page was read before the refusal")
        self.assertEqual(self.log(), [])

    def test_members_with_a_thread_send_into_that_thread_as_before(self):
        # the kit keeps a draft's members once it has found their chat (chatFound): an ordinary existing-chat send,
        # with the receipt and approval echo it gets without members (whosaid_confirmed compares the echo exactly)
        outs = []
        for did, extra in (("ob-5e6f", {}), ("ob-7a8b", {"members": ["Ann Lee"]})):
            fake = self.fake(tid=SNAP_TID)
            out = self.cli(did, self.snapshot(draft_id=did, decision_id="fixture-" + did, **extra), fake)
            self.assertEqual((out["exit"], out["thread_id"]), (0, SNAP_TID), out)
            fake.one_press(self)
            self.assertNotIn("members", out["approval"])
            outs.append({k: v for k, v in out.items() if k not in ("id", "attempt_at", "approval")})
        self.assertEqual(outs[0], outs[1])
        self.assertNotIn("members", [x for x in self.log() if x["event"] == "attempt"][-1])

    def test_a_preview_thread_with_members_still_refuses(self):
        fake = self.pane()
        out = self.cli("ob-7f3a", self.new_chat(threadId=PREVIEW_TID), fake)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertEqual(fake.calls, [])

    def test_a_to_field_with_other_people_refuses(self):
        for name, to in (("someone else", {**TO_BOTH, "chips": ["Ann Lee", "Cy Dee"]}),
                         ("one missing", {**TO_BOTH, "chips": ["Ann Lee"]}),
                         ("one extra", {**TO_BOTH, "chips": ["Ann Lee", "Bo Chen", "Cy Dee"]}),
                         ("no To field", None)):
            with self.subTest(name):
                fake = self.pane(to=to)
                out = self.cli("ob-7f3a", self.new_chat(decision_id=f"fixture-{len(name)}"), fake)
                self.assertEqual((out["exit"], out["sent"]), (1, False), out)
                fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_members_who_already_have_a_chat_refuse_before_the_press(self):
        fake = self.pane(tid=SNAP_TID)  # Teams opened the chat these two already have
        out = self.cli("ob-7f3a", self.new_chat(), fake)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertIn("already have a chat", out["error"])
        self.assertIn(SNAP_TID, out["error"])
        fake.no_input(self)
        self.assertEqual(self.log(), [])

    def test_a_receipt_for_an_existing_thread_never_sends_into_a_new_chat_pane(self):
        fake = self.pane()  # the pane is a new chat, the receipt names a thread
        out = self.cli("ob-7f3a", self.snapshot(), fake)
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        fake.no_input(self)

    def test_no_new_chat_id_after_the_send_is_unconfirmed_never_a_retry(self):
        for did, made in (("ob-1a2b", None), ("ob-3c4d", "19:a1_b2@unq.gbl.spaces")):  # a preview still; a 1:1
            with self.subTest(made=made):
                fake = self.pane(made=made)
                out = self.cli(did, self.new_chat(draft_id=did, decision_id=f"fixture-{did}"), fake)
                fake.one_press(self)
                self.assertEqual((out["exit"], out["result"], out["retry"]), (3, "unconfirmed", False), out)
                self.assertIn("new chat", out["error"])
                self.assertEqual(self.log()[-1]["event"], "unconfirmed")


class TabEndpointQ849(SendBase):
    """Q849: the read-back (send --dry-run --tab) goes to the endpoint that lists the tab, even when its port was
    named for the Teams app; a tab that is there but is not a Teams page says so, with the port."""

    def readback(self, browser_url=None):
        app = self.fake(pages=0)  # the Teams app: up, but it doesn't hold the tab
        app.browser = "Edg/150.0"
        browser = self.fake(url=browser_url) if browser_url else self.fake()  # the browser tab T1 the stager typed into
        did = self.staged()
        m = drafts.load(did)
        with patch.dict(os.environ, {"WHOSAID_BROWSER_CDP_PORT": str(browser.port)}):
            r = drafts.send(did, approved_by="Test Approver", approval_words="yes send it", decision_id="D-1",
                            expect_hash=drafts.content_hash(m), expect_thread_id=m["thread_id"], dry_run=True,
                            tab="T1", cdp_port=app.port)
        for f in (app, browser):
            f.no_input(self)
        return r, app, browser

    def test_readback_named_for_the_app_reads_the_browser_tab(self):
        r, app, browser = self.readback()
        self.assertEqual((r.get("ok"), r.get("result"), r.get("target")), (True, "dry-run", "T1"), r)
        self.assertEqual(app.calls, [], "the app's DevTools socket was opened")
        self.assertEqual(self.log(), [])

    def test_a_dry_run_never_relaunches_the_app(self):
        self.assertFalse(dsend.parse_args(["x", "--dry-run"]).relaunch_app)
        self.assertTrue(dsend.parse_args(["x"]).relaunch_app)

    def test_a_tab_that_is_not_a_teams_page_names_port_and_host(self):
        r, _app, browser = self.readback(browser_url="https://teams.live.com/v2/")
        self.assertFalse(r.get("ok"), r)
        self.assertIn(f"tab T1 on DevTools port {browser.port} is not a Teams page (page, teams.live.com)", r["error"])


class ChokePoint(unittest.TestCase):
    """SenderCDP refuses every input but the one armed press, before anything leaves the process."""

    class WS:
        def __init__(self):
            self.out = []

        async def send(self, raw):
            self.out.append(json.loads(raw))

        def __aiter__(self):
            return self

        async def __anext__(self):
            import asyncio
            await asyncio.sleep(3600)

    def run_async(self, coro_fn):
        import asyncio

        async def go():
            ws = self.WS()
            c = dsend.SenderCDP(ws)
            try:
                return await coro_fn(c), ws
            finally:
                c.reader.cancel()
        return asyncio.run(go())

    def test_refuses_keys_text_and_unarmed_mouse(self):
        for method, params in (("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a"}),
                               ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter"}),
                               ("Input.insertText", {"text": "hi"}),
                               ("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 1, "y": 1}),
                               ("Target.createTarget", {"url": "https://teams.microsoft.com/"}),
                               ("Target.activateTarget", {"targetId": "T1"}),
                               ("Page.navigate", {"url": "https://x"})):
            with self.subTest(method=method, params=params):
                async def call(c):
                    with self.assertRaises(dsend.ds.StagerError):
                        await c.send(method, params)
                _, ws = self.run_async(call)
                self.assertEqual(ws.out, [])

    def test_second_press_refused(self):
        async def twice(c):
            c.send_orig = None
            # press() arms exactly two mouse events; answer them without a browser
            async def fake_send(method, params=None, session=None):
                if method == "Input.dispatchMouseEvent":
                    if c.armed <= 0:
                        raise dsend.ds.StagerError("unarmed")
                    c.armed -= 1
                return {}
            c.s = lambda m, p=None: fake_send(m, p)
            await c.press(5, 5)
            with self.assertRaises(dsend.ds.StagerError):
                await c.press(5, 5)
            return c.armed
        armed, _ = self.run_async(twice)
        self.assertEqual(armed, 0)


class StagerUntouched(unittest.TestCase):
    def test_stager_still_refuses_send(self):
        import drafts_stager as ds
        self.assertTrue(ds.SEND_GUARD)
        self.assertNotIn("drafts_sender", Path(ds.__file__).read_text())


class WordJoinerCompare(unittest.TestCase):
    """compare() directly: the U+2060 Teams puts before a mention's name, inside a formatted element too."""

    def want(self):
        return {"text": "Ann Lee bold", "links": [], "mentions": ["Ann Lee"], "pages": [],
                "markup": [["strong", "AnnLeebold"]]}

    def box(self, text):
        return {"text": text, "links": [], "mentions": ["@\u2060Ann Lee"], "markup": [["strong", text]],
                "unexpected": []}

    def test_word_joiner_inside_a_bold_mention_is_the_same(self):
        self.assertEqual(dsend.compare(self.want(), self.box("\u2060Ann Lee bold"), []), [])

    def test_word_joiner_inside_bold_does_not_hide_a_change(self):
        why = dsend.compare(self.want(), self.box("\u2060Ann Lee bald"), [])
        self.assertIn("the compose box formatting differs from the staged draft", why)
        self.assertTrue(any("text differs" in w for w in why), why)


class CompareKeepsMessageTextOut(unittest.TestCase):
    """A refusal reaches logs, an outbox and relays: it names the mismatch (counts, the first differing
    position, short hashes), never the draft's text, its links or the people it mentions."""

    SECRET = "zqxsecretwordzqx"
    URL = "https://example.com/private-zqx"
    NAME = "Zqx Person"

    def want(self):
        return {"text": self.NAME + " the " + self.SECRET + " plan", "links": [self.URL], "mentions": [self.NAME],
                "pages": [], "markup": []}

    def box(self, **kw):
        b = {"text": self.NAME + " the " + self.SECRET + " plam", "links": [self.URL + "x"],
             "mentions": ["Other Zqx"], "markup": [], "unexpected": []}
        b.update(kw)
        return b

    def test_mismatch_reasons_carry_no_message_content(self):
        why = dsend.compare(self.want(), self.box(), [])
        joined = "; ".join(why)
        for part in ("text differs", "links differ", "mentions differ"):
            self.assertIn(part, joined)
        for leak in (self.SECRET, "secret", "plan", "plam", "example.com", "private", "Zqx", "Other"):
            self.assertNotIn(leak, joined)

    def test_text_mismatch_names_position_lengths_and_hashes(self):
        why = [w for w in dsend.compare(self.want(), self.box(links=[self.URL], mentions=[self.NAME]), [])]
        self.assertEqual(len(why), 1, why)
        want_sq, box_sq = dsend.squash(self.want()["text"]), dsend.squash(self.box()["text"])
        self.assertIn(f"at character {len(want_sq) - 1}", why[0])
        self.assertIn(f"staged {len(want_sq)} chars", why[0])
        self.assertIn(f"box {len(box_sq)} chars", why[0])
        self.assertIn(hashlib.sha256(want_sq.encode()).hexdigest()[:12], why[0])
        self.assertIn(hashlib.sha256(box_sq.encode()).hexdigest()[:12], why[0])

    def test_identical_box_still_passes(self):
        b = self.box(text=self.want()["text"], links=[self.URL], mentions=[self.NAME])
        self.assertEqual(dsend.compare(self.want(), b, []), [])


class SignalInsideALoopCallback(unittest.TestCase):
    """#300: SIGTERM or SIGHUP during the send must end it as "Interrupted by SIG...", wherever it lands. A Python
    signal handler that raises runs in whatever frame is current; inside websockets' data_received (an asyncio
    protocol callback) the exception was caught there, so the signal was lost or became "browser connection
    closed" / "sent 1011 (internal error)". Here a loop callback delivers the signal and swallows any exception,
    as that callback does, so the case is the same every run."""

    def interrupted_send(self, sig):
        async def fake_run(a, m, want, appr, attempt):
            loop = asyncio.get_running_loop()

            def callback_that_swallows():  # like a protocol callback catching what runs inside it
                try:
                    os.kill(os.getpid(), sig)
                except BaseException:
                    pass

            loop.call_soon(callback_that_swallows)
            await asyncio.sleep(2)
            return {"ok": True, "result": "sent", "sent": True}

        a = type("A", (), {"snapshot": False, "ws": None, "id": "D-1", "dry_run": False})()
        attempt = {"id": "D-1", "attempt_id": "at-1"}
        finished = []
        with patch.object(dsend, "approval_from", return_value={}), \
                patch.object(dsend, "preflight", return_value=({"id": "D-1"}, [])), \
                patch.object(dsend, "expected", return_value={}), \
                patch.object(dsend.drafts, "_stage_ws", return_value=None), \
                patch.object(dsend, "read_log", return_value=[]), \
                patch.object(dsend, "finish", side_effect=lambda m, out, appr, *_: finished.append(out)), \
                patch.object(dsend, "run", fake_run):
            before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
            with drafts.send_signal_handlers():
                out = dsend.send_locked(a, attempt)
                # the sender's own handlers are back once the loop is gone, so a signal in finish() still reports
                self.assertNotIn(signal.getsignal(signal.SIGTERM), (signal.SIG_DFL, signal.SIG_IGN, None))
            self.assertEqual({s: signal.getsignal(s) for s in before}, before)
        return out, finished

    def test_a_signal_inside_a_loop_callback_interrupts_the_send(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name):
                out, finished = self.interrupted_send(sig)
                self.assertEqual(out.get("exit"), dsend.EXIT_UNCONFIRMED, out)
                self.assertFalse(out.get("ok"), out)
                self.assertIn(f"Interrupted by {sig.name}", out.get("error", ""), out)
                self.assertEqual(finished, [out], "the unconfirmed outcome is recorded once")


if __name__ == "__main__":
    unittest.main()
