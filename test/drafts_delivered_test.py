#!/usr/bin/env python3
"""Offline tests for `whosaid drafts delivered` (GitHub issue #288): did a sent draft land, read back from the
Teams app cache (self-chat included) and, when the cache does not confirm it, from the chat open on a Teams page
over the read-only CDP reader of #280. Made-up data only.

Run: uv run --quiet --with "mcp[cli]>=2,<3" --with "websockets>=12" python test/drafts_delivered_test.py

The cache side goes through the real teams_cache.load() and decode() (only read_store, the LevelDB reader, is
replaced by a raw replychain dict), so the self-chat skip in decode() is what the tests exercise. The browser side
is the fake DevTools endpoint from drafts_arrived_test, which records every CDP method a case sends.
"""

import json
import os
import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "test"))
import drafts  # noqa: E402
import teams_cache as tc  # noqa: E402
from drafts_arrived_test import FakeTeams, page  # noqa: E402  (also points the default CDP ports at port 9)
from mcp_gateway_test import Server, payload  # noqa: E402

DRAFTS_PY = str(ROOT / "lib" / "drafts.py")
REAL_OUTBOX = (no_real_teams.REAL_HOME / ".drafts").resolve()
ME = "8:orgid:aaaaaaaa-0000-0000-0000-00000000000a"
BOB = "8:orgid:bbbbbbbb-0000-0000-0000-00000000000b"
NOTES = "48:notes"
GROUP = "19:4b2e9f0a1c3d5e77@thread.v2"
T0 = 1_760_000_000_000  # a fixed made-up instant (epoch ms)
SINCE = datetime.fromtimestamp(T0 / 1000, timezone.utc).isoformat()[:19] + "Z"
BODY_MD = "the **two** records are in, see [the doc](https://example.com/d).\n"
POSTED_HTML = '<p>the two records are in, see <a href="https://example.com/d">the doc</a>.</p>'
OWN_TEXT = "the two records are in, see the doc."


def msg(cid, mid, creator, content, arrival=None):
    return {"conversationId": cid, "id": str(mid), "originalArrivalTime": str(mid if arrival is None else arrival),
            "clientArrivalTime": str(mid - 400), "creator": creator, "content": content,
            "messageType": "RichText/Html"}


def raw_store(*rows):
    """A read_store()-shaped dict: rows are (chat, mid, creator, html[, arrival])."""
    chains = [{"conversationId": r[0], "messageMap": {str(i): msg(*r)}} for i, r in enumerate(rows)]
    return {"conversations": [{"id": NOTES, "type": "StreamOfNotes"}, {"id": GROUP, "type": "Chat"}],
            "replychains": [{"conversationId": GROUP, "messageMap": {"g": msg(GROUP, T0 - 90_000, BOB, "<p>hi</p>")}},
                            *chains],
            "profiles": [{"mri": ME, "displayName": "Ann Example"}, {"mri": BOB, "displayName": "Bob Builder"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="whosaid-delivered288-")
        self.root = Path(self.tmp.name)
        self.body = self.root / "body.md"
        self.body.write_text(BODY_MD, encoding="utf-8")
        self.idb = self.root / "IndexedDB"
        self.ldb = self.idb / "https_teams.microsoft.com_0.indexeddb.leveldb"
        self.ldb.mkdir(parents=True)
        (self.ldb / "000001.log").write_text("0")
        self.env = patch.dict(os.environ, {
            "WHOSAID_DRAFTS_DIR": str(self.root / "drafts"),
            "WHOSAID_SESSIONS_DIR": str(self.root / "sessions"),
            "WHOSAID_CACHE_DIR": str(self.root / "cache"),
            "WHOSAID_TEAMS_CACHE": str(self.idb),
            "CLAUDE_CODE_SESSION_ID": "sess-288",
            "WHOSAID_DRAFTS_NO_HISTORY": "1",
            "WHOSAID_WORKSPACE": "",
        })
        self.env.start()
        self.assertNotEqual(drafts.root().resolve(), REAL_OUTBOX)
        self.stores: list[dict] = []
        self.reads = 0
        self.fakes: list[FakeTeams] = []
        self.between_polls = None  # a callable the sleep runs: a page that changes between two polls

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.env.stop()
        self.tmp.cleanup()

    def read_store(self, path=None):
        """The cache as Teams left it at this read: the next store in the list, the last one from then on."""
        self.reads += 1
        return self.stores[min(self.reads, len(self.stores)) - 1]

    def tick(self, _seconds):
        """The sleep between polls: Teams writes to the cache meanwhile (a new file changes the fingerprint)."""
        (self.ldb / f"{self.reads + 2:06d}.log").write_text(str(self.reads))
        if self.between_polls:
            self.between_polls()

    def fake(self, *pages) -> FakeTeams:
        f = FakeTeams(list(pages))
        self.fakes.append(f)
        return f

    def delivered(self, *stores, thread=NOTES, ports=None, wait=6, mid=None, browser=True):
        import drafts_delivered
        self.stores = list(stores)
        with patch.object(tc, "read_store", self.read_store):
            return drafts_delivered.delivered(thread=thread, since=SINCE, body_file=str(self.body), mid=mid,
                                              wait=wait, interval=1, browser=browser, ports=ports or [9],
                                              sleep=self.tick)


class SelfChatCache(Base):
    def test_posted_reads_a_self_chat_post_back_through_the_decoder(self):
        self.stores = [raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML))]
        with patch.object(tc, "read_store", self.read_store):
            r = drafts.posted(NOTES, SINCE, self.body)
        self.assertEqual(r["exit"], 0, r)
        self.assertEqual(r["match"]["matched"], [str(T0 + 5_000)])
        self.assertEqual(r["posts"][0]["at"], drafts._iso_z(T0 + 5_000))

    def test_other_readers_still_hide_the_self_chat(self):
        d = tc.decode(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)))
        self.assertFalse([m for m in d["messages"] if m["chat_id"] == NOTES])
        self.assertNotIn(NOTES, d["chats"])
        self.assertTrue([m for m in tc.decode(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), notes=True)["messages"]
                         if m["chat_id"] == NOTES and m["self"]])

    def test_the_notes_decode_does_not_reuse_a_decode_without_notes(self):
        self.stores = [raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML))]
        with patch.object(tc, "read_store", self.read_store):
            tc.load()  # cached without notes under the same store fingerprint
            r = drafts.posted(NOTES, SINCE, self.body)
        self.assertEqual(r["exit"], 0, r)


class Delivered(Base):
    def test_app_confirms_with_id_and_server_time(self):
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML, T0 + 5_123)))
        self.assertTrue(r["verified"], r)
        self.assertEqual((r["source"], r["message_id"], r["reason"], r["exit"]), ("app", str(T0 + 5_000), None, 0))
        self.assertEqual(r["server_time"], drafts._iso_z(T0 + 5_123))  # server arrival, not the client clock
        self.assertIsNone(r["browser"])

    def test_a_body_in_the_caches_link_form_confirms(self):
        self.body.write_text("the two records are in, see the doc (https://example.com/d).\n", encoding="utf-8")
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), browser=False)
        self.assertEqual((r["verified"], r["source"], r["message_id"], r["exit"]), (True, "app", str(T0 + 5_000), 0), r)

    def test_a_body_with_another_url_is_not_found(self):
        self.body.write_text("the two records are in, see the doc (https://example.com/other).\n", encoding="utf-8")
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), browser=False, wait=0)
        self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "not_found", 3), r)

    def test_waits_for_the_cache_to_catch_up(self):
        r = self.delivered(raw_store(), raw_store(), raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), browser=False)
        self.assertTrue(r["verified"], r)
        self.assertEqual((r["source"], r["attempts"]), ("app", 3))

    def test_browser_confirms_when_the_cache_misses(self):
        f = self.fake(page(tid=NOTES, own=[(OWN_TEXT, T0 + 7_000)]))
        r = self.delivered(raw_store(), ports=[9, f.port])
        self.assertTrue(r["verified"], r)
        self.assertEqual((r["source"], r["message_id"], r["exit"]), ("browser", str(T0 + 7_000), 0))
        self.assertEqual(r["server_time"], drafts._iso_z(T0 + 7_000))
        self.assertEqual(r["app"]["exit"], 1)
        f.read_only(self)

    def test_a_read_on_the_teams_app_page_is_source_app(self):
        """Q849: a send pressed in the Teams app and read back from the app's page (its DevTools port, not the
        browser's) said 'verified via browser'. source names the surface; via says cache or cdp."""
        app = self.fake(page(tid=NOTES, own=[(OWN_TEXT, T0 + 7_000)]))
        app.browser = "Edg/150.0"
        browser = self.fake(page(tid=NOTES, own=[(OWN_TEXT, T0 + 7_000)]))
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CDP_PORT": str(app.port)}):
            r = self.delivered(raw_store(), ports=[app.port, browser.port])
        self.assertTrue(r["verified"], r)
        self.assertEqual((r["source"], r.get("via"), r.get("port")), ("app", "cdp", app.port), r)
        self.assertTrue(app.calls, "the app's page was not read")
        self.assertEqual(browser.calls, [], "the browser was read while the app confirmed it")
        app.read_only(self)

    def test_a_read_on_a_browser_page_is_source_browser_with_its_port(self):
        f = self.fake(page(tid=NOTES, own=[(OWN_TEXT, T0 + 7_000)]))
        r = self.delivered(raw_store(), ports=[9, f.port])
        self.assertEqual((r["source"], r.get("via"), r.get("port")), ("browser", "cdp", f.port), r)

    def test_a_cache_read_is_source_app_via_cache(self):
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), browser=False)
        self.assertEqual((r["source"], r.get("via"), r.get("port")), ("app", "cache", None), r)

    def test_not_found_after_the_wait(self):
        f = self.fake(page(tid=NOTES, own=[("something else", T0 + 7_000)]))
        r = self.delivered(raw_store((NOTES, T0 + 6_000, ME, "<p>another note</p>")), ports=[f.port], wait=2)
        self.assertFalse(r["verified"])
        self.assertEqual((r["reason"], r["exit"], r["message_id"], r["source"]), ("not_found", 3, None, None))
        self.assertGreaterEqual(r["attempts"], 2)
        f.read_only(self)

    def test_an_older_copy_before_since_does_not_count(self):
        r = self.delivered(raw_store((NOTES, T0 - 60_000, ME, POSTED_HTML)), wait=1, browser=False)
        self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "not_found", 3))

    def test_several_copies_stop_at_once(self):
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML), (NOTES, T0 + 9_000, ME, POSTED_HTML)))
        self.assertEqual((r["verified"], r["reason"], r["exit"], r["attempts"]), (False, "several", 3, 1))

    def test_mid_mismatch(self):
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), mid=str(T0 + 4_000))
        self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "mid_mismatch", 3))
        r = self.delivered(raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), mid=str(T0 + 5_000))
        self.assertTrue(r["verified"], r)

    def test_a_message_without_an_id_needs_a_person(self):
        """A match that never gets an id still ends no_id, but only once the wait has run out (#301)."""
        f = self.fake(page(tid=NOTES, own=[(OWN_TEXT, None)], rendered=[T0 - 60_000]))
        r = self.delivered(raw_store(), ports=[f.port], wait=2)
        self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "no_id", 3))
        self.assertGreaterEqual(r["attempts"], 2, r)  # it kept polling: main stopped at 1
        f.read_only(self)

    def test_no_id_on_the_first_poll_waits_for_the_id(self):
        """A message just sent from a Teams page renders before the server gives it an id (#301)."""
        f = self.fake(page(tid=NOTES, own=[(OWN_TEXT, None)], rendered=[T0 - 60_000]))
        self.between_polls = lambda: f.pages.__setitem__(0, page(tid=NOTES, own=[(OWN_TEXT, T0 + 7_000)]))
        r = self.delivered(raw_store(), ports=[f.port])
        self.assertEqual((r["verified"], r["source"], r["attempts"], r["message_id"], r["exit"]),
                         (True, "browser", 2, str(T0 + 7_000), 0), r)
        f.read_only(self)

    def test_an_id_that_vanishes_again_is_not_no_id(self):
        """no_id is reported only when the LAST poll still saw a match without an id (#301)."""
        f = self.fake(page(tid=NOTES, own=[(OWN_TEXT, None)], rendered=[T0 - 60_000]))
        self.between_polls = lambda: f.pages.__setitem__(0, page(tid=NOTES, own=[("something else", T0 + 7_000)]))
        r = self.delivered(raw_store(), ports=[f.port], wait=2)
        self.assertEqual((r["verified"], r["reason"]), (False, "not_found"), r)
        self.assertGreaterEqual(r["attempts"], 2, r)

    def test_cannot_tell_with_no_cache_and_no_page(self):
        os.environ["WHOSAID_TEAMS_CACHE"] = str(self.root / "nowhere")
        f = self.fake(page(tid=GROUP, own=[(OWN_TEXT, T0 + 7_000)]))  # another chat is open: never navigated to
        r = self.delivered(ports=[9, f.port], wait=1)
        self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "cannot_tell", 3))
        self.assertIn("no Teams cache", r["app"]["error"])
        f.read_only(self)

    def test_a_browser_reader_that_breaks_is_an_unread_source(self):
        """A missing websockets package (or any reader error) must not crash the verdict: unread, with the error."""
        import drafts_delivered
        boom = ModuleNotFoundError("No module named 'websockets'")
        with patch.object(drafts_delivered.darr, "arrived", side_effect=boom):
            r = self.delivered(raw_store(), wait=1)  # the cache was read and has no copy
            self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "not_found", 3), r)
            self.assertIn("websockets", r["browser"]["error"])
            r = self.delivered(raw_store(), raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML)), wait=3)
            self.assertEqual((r["verified"], r["source"], r["exit"]), (True, "app", 0), r)  # the cache still confirms later

    def test_a_group_chat_works_the_same(self):
        r = self.delivered(raw_store((GROUP, T0 + 5_000, ME, POSTED_HTML), (NOTES, T0 - 500_000, ME, "<p>old</p>")),
                           thread=GROUP)  # a note-to-self is how the decoder knows who you are
        self.assertEqual((r["verified"], r["source"]), (True, "app"))


class Cli(Base):
    def run_cli(self, *argv):
        p = subprocess.run([sys.executable, DRAFTS_PY, "delivered", *argv, "--json"], capture_output=True, text=True,
                           timeout=60, env={**os.environ, "WHOSAID_TEAMS_CACHE": str(self.root / "nowhere")})
        lines = [x for x in p.stdout.splitlines() if x.strip()]
        self.assertTrue(lines, f"no stdout (rc {p.returncode}): {p.stderr}")
        return p.returncode, json.loads(lines[-1])

    def test_usage(self):
        rc, r = self.run_cli("--thread", NOTES, "--body-file", str(self.body))
        self.assertEqual((rc, r["reason"], r["verified"]), (2, "usage", False))
        self.assertIn("--since", r["error"])
        rc, r = self.run_cli("--thread", "not-a-thread", "--since", SINCE, "--body-file", str(self.body))
        self.assertEqual((rc, r["reason"]), (2, "usage"))
        rc, r = self.run_cli()
        self.assertEqual((rc, r["reason"]), (2, "usage"))

    def test_unconfirmed_exit_3_from_the_real_entry_point(self):
        rc, r = self.run_cli("--thread", NOTES, "--since", SINCE, "--body-file", str(self.body), "--wait", "0",
                             "--cdp-port", "9")
        self.assertEqual((rc, r["verified"], r["reason"], r["source"], r["message_id"]),
                         (3, False, "cannot_tell", None, None))
        for k in ("server_time", "thread_id", "since", "waited_seconds", "attempts", "app", "browser"):
            self.assertIn(k, r)

    def test_no_websockets_package_is_still_a_verdict(self):
        shadow = self.root / "shadow" / "websockets"
        shadow.mkdir(parents=True)
        (shadow / "__init__.py").write_text("raise ModuleNotFoundError(\"No module named 'websockets'\")\n")
        f = self.fake(page(tid=NOTES, own=[(OWN_TEXT, T0 + 7_000)]))  # a live DevTools port, so the reader gets as far as the import
        p = subprocess.run([sys.executable, DRAFTS_PY, "delivered", "--thread", NOTES, "--since", SINCE,
                            "--body-file", str(self.body), "--wait", "0", "--cdp-port", str(f.port), "--json"],
                           capture_output=True, text=True, timeout=60,
                           env={**os.environ, "WHOSAID_TEAMS_CACHE": str(self.root / "nowhere"),
                                "PYTHONPATH": str(shadow.parent)})
        self.assertNotIn("Traceback", p.stderr)
        r = json.loads([x for x in p.stdout.splitlines() if x.strip()][-1])
        self.assertEqual((p.returncode, r["verified"], r["reason"]), (3, False, "cannot_tell"))
        self.assertIn("websockets", r["browser"]["error"])

    def test_draft_id(self):
        did = drafts.new("Ann Example", "notes-test")["id"]
        drafts.write(did, text=BODY_MD)
        m = drafts.load(did)
        m["status"], m["staged_at"], m["thread_id"] = "sent", SINCE, NOTES
        drafts.save(m)
        before = drafts.ddir(did).joinpath("draft.json").read_bytes()
        import drafts_delivered
        self.stores = [raw_store((NOTES, T0 + 5_000, ME, POSTED_HTML))]
        with patch.object(tc, "read_store", self.read_store):
            r = drafts_delivered.delivered(draft_id=did, wait=0, browser=False, sleep=self.tick)
        self.assertTrue(r["verified"], r)
        self.assertEqual((r["id"], r["thread_id"], r["since"]), (did, NOTES, SINCE))
        self.assertEqual(drafts.ddir(did).joinpath("draft.json").read_bytes(), before)  # read only


class Mcp(Base):
    def test_tool_returns_the_contract(self):
        env = {**os.environ, "WHOSAID_WORKSPACE": str(self.root), "WHOSAID_TEAMS_CACHE": str(self.root / "nowhere")}
        server = Server(env, "full")
        try:
            r = payload(server.call("whosaid_draft_delivered", {"thread": NOTES, "since": SINCE,
                                                                "body_file": str(self.body), "wait": 0,
                                                                "browser": False}))
            self.assertEqual((r["verified"], r["reason"], r["exit"], r["source"]), (False, "cannot_tell", 3, None), r)
            r = payload(server.call("whosaid_draft_delivered", {"thread": NOTES, "id": "x"}))
            self.assertEqual((r["verified"], r["reason"], r["exit"]), (False, "usage", 2), r)
        finally:
            server.close()
            server.p.stdin.close()
            server.p.stdout.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
