#!/usr/bin/env python3
"""Offline tests for `whosaid drafts arrived` (GitHub issue #280): did a sent draft arrive, read from the Teams
page already open on the DevTools port, strictly read-only. Made-up data only.

Run: uv run --quiet --with "mcp[cli]>=2,<3" --with "websockets>=12" python test/drafts_arrived_test.py

Cases drive the real CLI (lib/drafts.py arrived, what `whosaid drafts arrived` execs) against a fake CDP endpoint
(HTTP /json/version plus a WebSocket server). The fake answers /*op:NAME*/ markers and records every method, so
each case can assert that nothing but listing, attaching, detaching and the named read ops reached the page.
"""

import asyncio
import http.server
import json
import os
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # Q849: no test may start or quit the real Teams app
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import drafts  # noqa: E402
from mcp_gateway_test import Server, payload  # noqa: E402

DRAFTS_PY = str(ROOT / "lib" / "drafts.py")
REAL_OUTBOX = Path("~/.drafts").expanduser().resolve()
# never a real Teams app (9333) or browser (9222): the default ports point at a closed one
os.environ["WHOSAID_TEAMS_CDP_PORT"] = "9"
os.environ["WHOSAID_CDP_PORT"] = "9"

OP_RE = re.compile(r"^/\*op:(\w+)\*//\*args:(.*?)\*/")
TID = "19:abc123def@thread.v2"
OTHER_TID = "19:other-fixture@thread.v2"
T0 = 1_760_000_000_000  # a fixed made-up instant (epoch ms)
SINCE = datetime.fromtimestamp(T0 / 1000, timezone.utc).isoformat()[:19] + "Z"
MD = "see [the doc](https://example.com/d) for the **two** records.\n\n- one\n- two\n"
# what Teams renders for MD sent with a leading mention of Ann Lee: innerText, not markdown
OWN_TEXT = "Ann Lee see the doc for the two records.\none\ntwo"
CLAIMS = {
    "claims": [{"key": "a", "text": "two records are needed", "kind": "code", "verdict": "confirmed",
                "evidence": "infra/dns.tf:12"}],
    "stakeholders": [{"name": "Ann Lee", "speaker": "Ann_Lee", "why": "owns dns", "searched": ["dns records"]}],
    "docs": [],
}
READ_METHODS = {"Target.getTargets", "Target.attachToTarget", "Target.detachFromTarget", "Runtime.evaluate"}
READ_OPS = {"open_thread_id", "page_thread_ids", "root_thread_id", "own_msgs", "rendered_ids"}


class FakeTeams:
    """Teams pages on one DevTools port. pages: [{tid, own: [{text, mid}], rendered: [ids]}]."""

    def __init__(self, pages):
        from websockets.sync.server import serve
        self.pages = pages
        self.browser = "Chrome/140"  # "Edg/..." on WHOSAID_TEAMS_CDP_PORT makes it answer as the Teams app
        self.calls: list[tuple[str, dict]] = []
        self.ops: list[str] = []
        self.srv = serve(self.handler, "127.0.0.1", 0)
        self.ws_port = self.srv.socket.getsockname()[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                doc = {"webSocketDebuggerUrl": f"ws://127.0.0.1:{fake.ws_port}/devtools/browser/x",
                       "Browser": fake.browser}
                if self.path.startswith("/json/list"):  # Q849: --tab finds its endpoint by these ids
                    doc = [{"id": f"T{i + 1}", "type": "page"} for i in range(len(fake.pages))] + [{"id": "X1"}]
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
                if method == "Target.getTargets":
                    result = {"targetInfos": [{"targetId": f"T{i + 1}", "type": "page",
                                               "url": "https://teams.cloud.microsoft/v2/",
                                               "title": "Chat | Microsoft Teams"} for i in range(len(self.pages))]
                              + [{"targetId": "X1", "type": "page", "url": "https://example.com/", "title": "other"}]}
                elif method == "Target.attachToTarget":
                    if params["targetId"] == "X1":
                        raise AssertionError("attached to a non-Teams page")
                    result = {"sessionId": "S" + params["targetId"][1:]}
                elif method == "Runtime.evaluate":
                    result = {"result": {"type": "object", "value": self.evaluate(params["expression"],
                                                                                    msg.get("sessionId"))}}
                ws.send(json.dumps({"id": msg["id"], "result": result}))
        except Exception as e:  # the client hangs up when it is done
            if "ConnectionClosed" not in type(e).__name__:
                raise

    def evaluate(self, expr, session):
        m = OP_RE.match(expr)
        if not m:
            raise AssertionError(f"evaluate without an op marker: {expr[:80]}")
        op = m.group(1)
        self.ops.append(op)
        page = self.pages[int(session[1:]) - 1]
        if op in ("open_thread_id", "root_thread_id"):
            return page["tid"]
        if op == "page_thread_ids":
            return [page["tid"]] if page["tid"] else []
        if op == "own_msgs":
            return [dict(x) for x in page.get("own", [])]
        if op == "rendered_ids":
            return [str(x) for x in page.get("rendered", [])]
        raise AssertionError(f"unexpected op {op}")

    def read_only(self, tc):
        methods = {m for m, _ in self.calls}
        tc.assertTrue(methods <= READ_METHODS, f"non-read CDP methods: {methods - READ_METHODS}")
        tc.assertTrue(set(self.ops) <= READ_OPS, f"unexpected ops: {set(self.ops) - READ_OPS}")
        tc.assertFalse(any(m.startswith("Input.") for m, _ in self.calls))


def page(tid=TID, own=(), rendered=None):
    own = [{"text": t, "mid": None if mid is None else str(mid)} for t, mid in own]
    if rendered is None:
        rendered = [T0 - 60_000] + [x["mid"] for x in own if x["mid"]]
    return {"tid": tid, "own": own, "rendered": rendered}


class ArrivedBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="whosaid-arrived280-")
        self.root = Path(self.tmp.name)
        self.body = self.root / "body.md"
        self.body.write_text(MD, encoding="utf-8")
        self.env = patch.dict(os.environ, {
            "WHOSAID_DRAFTS_DIR": str(self.root / "drafts"),
            "WHOSAID_SESSIONS_DIR": str(self.root / "sessions"),
            "CLAUDE_CODE_SESSION_ID": "sess-280",
            "WHOSAID_DRAFTS_NO_HISTORY": "1",
            "WHOSAID_TEAMS_CACHE": "off",
            "WHOSAID_WORKSPACE": "",
        })
        self.env.start()
        self.assertTrue(str(drafts.root().resolve()).startswith(str(self.root.resolve())), drafts.root())
        self.assertNotEqual(drafts.root().resolve(), REAL_OUTBOX)
        self.fakes: list[FakeTeams] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.env.stop()
        self.tmp.cleanup()

    def fake(self, *pages) -> FakeTeams:
        f = FakeTeams(list(pages))
        self.fakes.append(f)
        return f

    def cli(self, fake, *argv) -> tuple[int, dict]:
        port = fake.port if fake else 9
        self.assertNotIn(port, (9222, 9333))
        p = subprocess.run([sys.executable, DRAFTS_PY, "arrived", *argv, "--cdp-port", str(port), "--json"],
                           capture_output=True, text=True, timeout=60, env=os.environ.copy())
        lines = [x for x in p.stdout.splitlines() if x.strip()]
        self.assertTrue(lines, f"no stdout (rc {p.returncode}): {p.stderr}")
        return p.returncode, json.loads(lines[-1])

    def thread(self, fake, *extra, body=None, since=SINCE, mention=("Ann Lee",)):
        argv = ["--thread", TID, "--since", since, "--body-file", str(body or self.body)]
        for n in mention:
            argv += ["--mention", n]
        return self.cli(fake, *argv, *extra)


class TabEndpointQ849(ArrivedBase):
    def test_tab_on_another_endpoint_is_read_there(self):
        """Q849: --tab picks its endpoint; a port named for the app that doesn't hold it moves to the one that does."""
        app = self.fake()  # up, no Teams pages
        browser = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        with patch.dict(os.environ, {"WHOSAID_BROWSER_CDP_PORT": str(browser.port)}):
            rc, r = self.thread(app, "--tab", "T1")
        self.assertEqual((rc, r["result"], r.get("port")), (0, "arrived", browser.port), r)
        app.read_only(self)
        browser.read_only(self)

    def test_tab_missing_names_the_port(self):
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        rc, r = self.thread(f, "--tab", "T9")
        self.assertIn(f"no tab T9 on DevTools port {f.port}", json.dumps(r))


class Arrived(ArrivedBase):
    def test_arrived_reports_the_one_matching_own_message_with_its_id(self):
        f = self.fake(page(own=[("an older note", T0 - 30_000), (OWN_TEXT, T0 + 5)]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["exit"], r["result"], r["via"]), (0, 0, "arrived", "cdp"), r)
        self.assertEqual((r["match"]["matched"], r["match"]["count"]), ([str(T0 + 5)], 1), r)
        hit = [p for p in r["posts"] if p["mid"] == str(T0 + 5)]
        self.assertEqual(len(hit), 1, r)
        self.assertEqual((hit[0]["mine"], hit[0]["matches"], hit[0]["epoch_ms"]), (True, True, T0 + 5))
        self.assertEqual(hit[0]["at"], drafts._iso_z(T0 + 5))
        self.assertEqual(r["thread_id"], TID)
        f.read_only(self)

    def test_kit_contract_a_posted_consumer_settles_on_it(self):
        """The fleet outbox settles a send from `posted`-shaped output: exit 0, match.matched[0] names one post that
        is mine and matches, with an id and at >= since. The same reader must settle on `arrived`."""
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        rc, r = self.thread(f)
        self.assertEqual(rc, 0, r)
        posts = [p for p in r["posts"] if p.get("mid") == r["match"]["matched"][0]]
        self.assertEqual(len(posts), 1)
        p = posts[0]
        at = datetime.fromisoformat(p["at"].replace("Z", "+00:00"))
        self.assertTrue(p["mine"] is True and p["matches"] is True and re.fullmatch(r"\d+", p["mid"])
                        and at >= datetime.fromisoformat(SINCE.replace("Z", "+00:00")), p)

    def test_control_different_text_is_not_found(self):
        f = self.fake(page(own=[("Ann Lee see the doc for the three records.\none\ntwo", T0 + 5)]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["result"], r["match"]["matched"]), (1, "not_found", []), r)
        self.assertEqual([n["message_id"] for n in r["match"]["near"]], [str(T0 + 5)], r)
        f.read_only(self)

    def test_control_another_chat_open_cannot_tell(self):
        f = self.fake(page(tid=OTHER_TID, own=[(OWN_TEXT, T0 + 5)]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["result"]), (4, "cannot_tell"), r)
        self.assertIn("not open", r["error"])
        f.read_only(self)

    def test_control_identical_copy_older_than_since_does_not_count(self):
        f = self.fake(page(own=[(OWN_TEXT, T0 - 10)], rendered=[T0 - 60_000, T0 - 10]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["result"], r["match"]["matched"]), (1, "not_found", []), r)
        self.assertEqual(r["posts"], [], r)

    def test_rendered_window_after_since_cannot_tell_but_a_match_still_counts(self):
        f = self.fake(page(own=[("something else", T0 + 900)], rendered=[T0 + 900]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["result"]), (4, "cannot_tell"), r)
        self.assertIn("window", r["error"])
        f2 = self.fake(page(own=[(OWN_TEXT, T0 + 900)], rendered=[T0 + 900]))
        rc, r = self.thread(f2)
        self.assertEqual((rc, r["result"]), (0, "arrived"), r)

    def test_two_copies_exit_3(self):
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5), (OWN_TEXT, T0 + 9)]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["result"], r["match"]["count"]), (3, "several", 2), r)

    def test_a_matching_message_without_an_id_exit_3(self):
        f = self.fake(page(own=[(OWN_TEXT, None)], rendered=[T0 - 60_000]))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["result"], r["match"]["unidentified"]), (3, "several", 1), r)

    def test_mid_given_must_be_the_match(self):
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        rc, r = self.thread(f, "--mid", str(T0 + 5))
        self.assertEqual((rc, r["result"]), (0, "arrived"), r)
        rc, r = self.thread(f, "--mid", str(T0 + 7))
        self.assertEqual((rc, r["result"]), (3, "mid_mismatch"), r)

    def test_same_chat_on_two_pages_is_one_message(self):
        p = page(own=[(OWN_TEXT, T0 + 5)])
        f = self.fake(p, dict(p))
        rc, r = self.thread(f)
        self.assertEqual((rc, r["match"]["matched"]), (0, [str(T0 + 5)]), r)
        self.assertEqual(len(r["pages"]), 2, r)

    def test_mention_literal_and_link_in_body_without_mention_list(self):
        self.body.write_text("@Ann Lee " + MD, encoding="utf-8")
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        rc, r = self.thread(f, mention=())
        self.assertEqual((rc, r["result"]), (0, "arrived"), r)

    def test_no_browser_cannot_tell(self):
        rc, r = self.thread(None)
        self.assertEqual((rc, r["result"]), (4, "cannot_tell"), r)

    def test_usage_errors_exit_2(self):
        rc, r = self.cli(None, "--thread", "not a thread", "--since", SINCE, "--body-file", str(self.body))
        self.assertEqual(rc, 2, r)
        rc, r = self.cli(None, "--thread", TID, "--body-file", str(self.body))
        self.assertEqual(rc, 2, r)
        self.assertIn("--since", r["error"])
        rc, r = self.cli(None, "--thread", TID, "--since", "nonsense", "--body-file", str(self.body))
        self.assertEqual(rc, 2, r)
        rc, r = self.cli(None, "--thread", TID, "--since", SINCE, "--body-file", str(self.root / "missing.md"))
        self.assertEqual(rc, 2, r)


class ArrivedDraft(ArrivedBase):
    def sent_draft(self, mid=None) -> str:
        page_file = self.root / "page.html"
        page_file.write_text("<html>x</html>")
        did = drafts.new("Ann Lee", "dns-records", pages=[str(page_file)], mentions=["Ann Lee"])["id"]
        drafts.write(did, text=MD, claims=CLAIMS["claims"], stakeholders=CLAIMS["stakeholders"], docs=[])
        drafts.verify(did, voice="off", reason="test")
        m = drafts.load(did)
        m["status"], m["staged_hash"], m["staged_at"] = "staged", drafts.content_hash(m), SINCE
        m["thread_id"], m["thread_id_source"] = TID, "staged"
        drafts._event(m, "send-attempt", hash=m["staged_hash"])
        m["history"][-1]["at"] = drafts._iso_z(T0 + 1)
        m["status"] = "sent"
        if mid:
            m["sent_message"] = {"at": drafts._iso_z(int(mid)), "mid": str(mid), "folder": None}
        drafts.save(m)
        return did

    def test_draft_id_takes_thread_body_mentions_and_since_from_the_draft(self):
        did = self.sent_draft()
        before = drafts.ddir(did).joinpath("draft.json").read_bytes()
        f = self.fake(page(own=[(OWN_TEXT, T0 - 5), (OWN_TEXT, T0 + 5)]))
        rc, r = self.cli(f, did)
        self.assertEqual((rc, r["result"], r["match"]["matched"], r["id"]), (0, "arrived", [str(T0 + 5)], did), r)
        self.assertEqual(r["since"], drafts._iso_z(T0 + 1))
        self.assertEqual(drafts.ddir(did).joinpath("draft.json").read_bytes(), before, "arrived wrote to the draft")
        f.read_only(self)

    def test_draft_id_with_recorded_mid_checks_that_mid(self):
        did = self.sent_draft(mid=T0 + 7)
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        rc, r = self.cli(f, did)
        self.assertEqual((rc, r["result"]), (3, "mid_mismatch"), r)

    def test_unknown_draft_exit_2(self):
        rc, r = self.cli(None, "no-such-draft")
        self.assertEqual(rc, 2, r)


class ArrivedMcp(ArrivedBase):
    def test_mcp_tool_reads_the_same_verdict(self):
        f = self.fake(page(own=[(OWN_TEXT, T0 + 5)]))
        env = {**os.environ, "WHOSAID_WORKSPACE": str(self.root), "WHOSAID_CDP_PORT": str(f.port)}
        server = Server(env, "full")
        try:
            r = payload(server.call("whosaid_draft_arrived", {"thread": TID, "since": SINCE,
                                                              "body_file": str(self.body), "mentions": ["Ann Lee"]}))
            self.assertEqual((r["ok"], r["exit"], r["result"], r["match"]["matched"]),
                             (True, 0, "arrived", [str(T0 + 5)]), r)
            r = payload(server.call("whosaid_draft_arrived", {"thread": TID, "id": "x"}))
            self.assertEqual((r["ok"], r["exit"]), (False, 2), r)
        finally:
            server.close()
            server.p.stdin.close()
            server.p.stdout.close()
        f.read_only(self)


class ReadOnlyRail(unittest.TestCase):
    def test_wrapper_refuses_anything_but_reads(self):
        import drafts_arrived as da

        class WS:
            def __init__(self):
                self.sent = []

            async def send(self, raw):
                self.sent.append(json.loads(raw))

            def __aiter__(self):
                return self

            async def __anext__(self):
                await asyncio.sleep(3600)

        async def go():
            ws = WS()
            c = da.ReadOnlyCDP(ws)
            try:
                for method, params in (("Input.dispatchMouseEvent", {"type": "mousePressed"}),
                                       ("Input.insertText", {"text": "x"}), ("Target.activateTarget", {}),
                                       ("Page.navigate", {"url": "https://example.com"}),
                                       ("Page.bringToFront", {}), ("Target.createTarget", {}),
                                       ("Runtime.evaluate", {"expression": "document.body.click()"}),
                                       ("Runtime.evaluate", {"expression": "/*op:send_hit*//*args:{}*/1"})):
                    with self.assertRaises(da.ArrivedError, msg=method):
                        await c.send(method, params)
                for name in ("click", "type_char", "key"):
                    with self.assertRaises(da.ArrivedError, msg=name):
                        await getattr(c, name)(1, 2) if name == "click" else await getattr(c, name)("a", "KeyA", 65) \
                            if name == "key" else await c.type_char("a")
                self.assertEqual(ws.sent, [], "a refused call reached the socket")
            finally:
                c.reader.cancel()

        asyncio.run(go())


class WithoutWebsockets(unittest.TestCase):
    """#289: the git launcher runs lib/drafts.py on plain python3, which may lack websockets."""

    def test_arrived_reruns_itself_under_uv_with_websockets(self):
        calls = []

        def execvp(file, args):
            calls.append((file, args))
            raise SystemExit(0)

        argv = ["arrived", "--thread", TID, "--since", "2026-01-01T00:00:00Z", "--cdp-port", "9"]
        with patch("importlib.util.find_spec", return_value=None), \
                patch("shutil.which", return_value="/usr/bin/uv"), patch("os.execvp", execvp):
            with self.assertRaises(SystemExit):
                drafts.main(argv)
        self.assertEqual(calls, [("uv", ["uv", "run", "--quiet", "--with", "websockets>=12", "python",
                                         str(ROOT / "lib" / "drafts_arrived.py"), *argv[1:]])])

    def test_delivered_reruns_itself_under_uv_unless_app_cache_only(self):
        calls = []

        def execvp(file, args):
            calls.append((file, args))
            raise SystemExit(0)

        argv = ["delivered", "--thread", TID, "--since", "2026-01-01T00:00:00Z", "--wait", "0"]
        with patch("importlib.util.find_spec", return_value=None), \
                patch("shutil.which", return_value="/usr/bin/uv"), patch("os.execvp", execvp):
            with self.assertRaises(SystemExit):
                drafts.main(argv)
            self.assertEqual(calls, [("uv", ["uv", "run", "--quiet", "--with", "websockets>=12", "python",
                                             str(ROOT / "lib" / "drafts_delivered.py"), *argv[1:]])])
            calls.clear()
            with patch("drafts_delivered.run_args", return_value={"exit": 1}), patch("sys.stdout"):
                self.assertEqual(drafts.main([*argv, "--no-browser"]), 1)
        self.assertEqual(calls, [])  # app cache only: no CDP, so no re-exec

    def test_arrived_runs_in_process_when_websockets_is_there(self):
        with tempfile.TemporaryDirectory() as d:
            body = Path(d) / "body.md"
            body.write_text("hi\n")
            with patch("os.execvp", side_effect=AssertionError("re-exec with websockets present")), \
                    patch("sys.stdout"), patch("sys.stderr"):
                code = drafts.main(["arrived", "--thread", TID, "--since", "2026-01-01T00:00:00Z",
                                    "--body-file", str(body), "--cdp-port", "9"])
        self.assertEqual(code, 4)  # no browser on port 9: cannot tell, answered in-process

    def test_a_refused_devtools_socket_is_cannot_tell(self):
        srv = self._version_server()
        try:
            with tempfile.TemporaryDirectory() as d:
                body = Path(d) / "body.md"
                body.write_text("hi\n")
                r = subprocess.run([sys.executable, DRAFTS_PY, "arrived", "--thread", TID, "--since",
                                    "2026-01-01T00:00:00Z", "--body-file", str(body),
                                    "--cdp-port", str(srv.server_address[1])], capture_output=True, text=True)
        finally:
            srv.shutdown()
        self.assertNotIn("Traceback", r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["exit"], out["result"]), (4, "cannot_tell"))
        self.assertIn("DevTools socket", out["error"])

    @staticmethod
    def _version_server():
        class Version(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                b = json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:9/devtools/browser/x"}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Version)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def test_no_websockets_and_no_uv_is_an_answer_not_a_traceback(self):
        import drafts_arrived

        srv = self._version_server()
        try:
            with patch.dict(sys.modules, {"websockets": None, "websockets.asyncio": None,
                                          "websockets.asyncio.client": None}):
                with self.assertRaises(drafts_arrived.ArrivedError) as cm:
                    asyncio.run(drafts_arrived.read_chat(srv.server_address[1], TID, None))
        finally:
            srv.shutdown()
        self.assertIn("websockets", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
