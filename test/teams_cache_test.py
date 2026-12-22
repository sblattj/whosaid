#!/usr/bin/env python3
"""teams_cache.py: decoding, naming and sync, on synthetic records only (no real cache read).

Set WHOSAID_TEAMS_CACHE_IT=1 to also smoke-read this Mac's real Teams cache (prints counts only).
"""
from __future__ import annotations

import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import teams_cache as tc  # noqa: E402
import watch  # noqa: E402

SELF = "8:orgid:aaaaaaaa-0000-0000-0000-000000000001"
BOB = "8:orgid:bbbbbbbb-0000-0000-0000-000000000002"
CAT = "8:orgid:cccccccc-0000-0000-0000-000000000003"
DM = "19:aaaaaaaa-0000-0000-0000-000000000001_bbbbbbbb-0000-0000-0000-000000000002@unq.gbl.spaces"
GROUP = "19:0123456789abcdef@thread.v2"
TOPIC = "19:fedcba9876543210@thread.v2"
NOW = int(time.time() * 1000)


def msg(cid, mid, creator, content, mtype="RichText/Html", **kw):
    return {"conversationId": cid, "id": str(mid), "originalArrivalTime": mid, "creator": creator,
            "content": content, "messageType": mtype, **kw}


def raw_fixture():
    t = NOW - 3_600_000
    chains = [
        {"conversationId": DM, "messageMap": {
            "a": msg(DM, t + 1, BOB, "<p>hi <span itemtype=\"http://schema.skype.com/Mention\">Ann</span></p>"),
            "b": msg(DM, t + 2, SELF, "on it, see <a href=\"https://example.test/pr/7\">the PR</a>"),
            "c": msg(DM, "-1", SELF, "pending copy"),
            "d": msg(DM, t + 3, BOB, "", "ThreadActivity/AddMember"),
            "e": msg(DM, t + 4, BOB, "gone", deletionInfo={"deleteTime": 1}),
            "f": msg(DM, t + 5, BOB, "Text body &amp; more", "Text"),
        }},
        {"conversationId": GROUP, "messageMap": {
            "a": msg(GROUP, t + 10, BOB, "<div>line one</div><div>line two<br>three</div>"),
            "b": msg(GROUP, t + 11, CAT, "<img alt=\"smile\" src=\"x\"> ok"),
            "c": msg(GROUP, t + 12, SELF, "me too"),
        }},
        {"conversationId": TOPIC, "messageMap": {
            "a": msg(TOPIC, t + 20, CAT, "release is out"),
        }},
        {"conversationId": "48:notes", "messageMap": {
            "a": msg("48:notes", t + 30, SELF, "note to self"),
        }},
        {"conversationId": "19:chan@thread.tacv2", "messageMap": {
            "a": msg("19:chan@thread.tacv2", t + 40, CAT, "channel post"),
        }},
    ]
    convs = [{"id": DM, "type": "Chat"}, {"id": GROUP, "type": "Chat"},
             {"id": TOPIC, "type": "Chat", "threadProperties": {"topic": "Release Room"}},
             {"id": "48:notes", "type": "StreamOfNotes"}, {"id": "19:chan@thread.tacv2", "type": "Space"}]
    profiles = [{"mri": SELF, "displayName": "Ann Example"}, {"mri": BOB, "displayName": "Bob Builder"},
                {"mri": CAT, "displayName": "Cat Coder"}]
    return {"conversations": convs, "replychains": chains, "profiles": profiles}


class HtmlToText(unittest.TestCase):
    def test_blocks_mentions_links_images(self):
        self.assertEqual(tc.html_to_text("<p>a</p><p>b<br>c</p>"), "a\n\nb\nc")
        self.assertEqual(tc.html_to_text('<span itemtype="http://schema.skype.com/Mention">Bob</span> hi'), "@Bob hi")
        self.assertEqual(tc.html_to_text('<a href="https://x.test/1">PR</a>'), "PR (https://x.test/1)")
        self.assertEqual(tc.html_to_text('<a href="https://x.test/1">https://x.test/1</a>'), "https://x.test/1")
        self.assertEqual(tc.html_to_text('<img alt="party">'), "[image: party]")
        self.assertEqual(tc.html_to_text("a&nbsp;b\r\n\r\n\r\nc​"), "a b\n\nc")
        self.assertEqual(tc.html_to_text("x &amp; y", "Text"), "x & y")

    def test_reply_quote(self):
        out = tc.html_to_text('<blockquote itemtype="http://schema.skype.com/Reply">old</blockquote><p>new</p>')
        self.assertIn("> old", out)
        self.assertTrue(out.endswith("new"))


class Decode(unittest.TestCase):
    def setUp(self):
        self.d = tc.decode(raw_fixture())

    def test_self_from_notes(self):
        self.assertEqual(self.d["self"], {"mri": SELF, "name": "Ann Example"})

    def test_filters(self):
        texts = [m["text"] for m in self.d["messages"]]
        self.assertNotIn("pending copy", texts)
        self.assertNotIn("gone", texts)
        self.assertNotIn("note to self", texts)
        self.assertNotIn("channel post", texts)
        self.assertIn("Text body & more", texts)
        self.assertEqual(len(texts), 7)
        self.assertEqual([m["epoch_ms"] for m in self.d["messages"]], sorted(m["epoch_ms"] for m in self.d["messages"]))

    def test_channels_opt_in(self):
        d = tc.decode(raw_fixture(), channels=True)
        self.assertIn("channel post", [m["text"] for m in d["messages"]])

    def test_names(self):
        c = self.d["chats"]
        self.assertEqual(c[DM]["name"], "Bob Builder")
        self.assertEqual(c[GROUP]["name"], "Bob, Cat")
        self.assertEqual(c[TOPIC]["name"], "Release Room")
        me = [m for m in self.d["messages"] if m["self"]]
        self.assertEqual({m["author"] for m in me}, {"Ann Example"})

    def test_self_without_notes_is_most_present(self):
        raw = raw_fixture()
        raw["replychains"] = [c for c in raw["replychains"] if c["conversationId"] != "48:notes"]
        dm2 = "19:aaaaaaaa-0000-0000-0000-000000000001_cccccccc-0000-0000-0000-000000000003@unq.gbl.spaces"
        raw["conversations"].append({"id": dm2, "type": "Chat"})
        raw["replychains"].append({"conversationId": dm2, "messageMap": {"a": msg(dm2, NOW - 10, CAT, "ping")}})
        self.assertEqual(tc.decode(raw)["self"]["mri"], SELF)

    def test_newer_version_wins(self):
        raw = raw_fixture()
        m = dict(raw["replychains"][2]["messageMap"]["a"], content="edited", version="2")
        raw["replychains"].append({"conversationId": TOPIC, "messageMap": {"a": m}})
        self.assertIn("edited", [x["text"] for x in tc.decode(raw)["messages"]])


class Rosters(unittest.TestCase):
    """#219: a chat's full roster comes from the conversation record, not from who has posted."""

    def raw(self):
        raw = raw_fixture()
        quiet = "19:quietgroup@thread.v2"  # Bob and Cat are in it, only Bob has posted
        raw["conversations"].append({"id": quiet, "type": "Chat",
                                     "members": [{"id": SELF}, {"id": BOB}, {"id": CAT}],
                                     "chatTitle": {"shortTitle": "Bob and Cat Coder",
                                                   "longTitle": "Ann Example, Bob Builder, Cat Coder"}})
        raw["replychains"].append({"conversationId": quiet, "messageMap": {"a": msg(quiet, NOW - 5, BOB, "hey both")}})
        for c in raw["conversations"]:
            if c["id"] == DM:
                c["members"] = [{"id": SELF}, {"id": BOB}]
        return raw, quiet

    def test_roster_lists_every_member_but_self_and_keeps_chat_names(self):
        raw, quiet = self.raw()
        d = tc.decode(raw)
        self.assertEqual(d["chats"][quiet]["members"], ["Bob Builder"])  # ingest naming unchanged
        r = d["rosters"][quiet]
        self.assertEqual(r["members"], ["Bob Builder", "Cat Coder"])
        self.assertEqual((r["short_title"], r["one_on_one"]), ("Bob and Cat Coder", False))
        self.assertTrue(d["rosters"][DM]["one_on_one"])
        self.assertNotIn("48:notes", d["rosters"])
        self.assertNotIn("19:chan@thread.tacv2", d["rosters"])

    def test_roster_fits_member_order_first_names_and_the_one_on_one(self):
        raw, quiet = self.raw()
        rs = tc.decode(raw)["rosters"]
        fits = lambda name: sorted(c for c, r in rs.items() if tc.roster_fits(r, name))  # noqa: E731
        self.assertEqual(fits("Cat Coder, Bob Builder"), [quiet])
        self.assertEqual(fits("Bob and Cat Coder"), [quiet])
        self.assertEqual(fits("Bob, Cat"), [quiet])
        self.assertEqual(fits("Bob Builder"), [DM], "a group where only Bob posted is not the 1:1 with Bob")
        self.assertEqual(fits("Bob Builder, Cat Coder, Dan Dee"), [])
        self.assertEqual(fits("Release Room"), [TOPIC])

    def test_same_people_refuses_an_ambiguous_first_name(self):
        self.assertFalse(tc.same_people(["Bob", "Cat Coder"], ["Bob Builder", "Bob Baker"]))
        self.assertTrue(tc.same_people(["Bob Baker", "Bob Builder"], ["Bob Builder", "Bob Baker"]))


class WithWorkspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ws = root / "ws"
        self.ws.mkdir()
        self.data = tc.decode(raw_fixture())
        self.p = patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(self.data)))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def sidecar(self, folder, chat_name, mids, chat_id=None):
        d = self.ws / folder
        d.mkdir()
        segs = [{"start": 0, "end": 0, "speaker": "Bob_Builder", "epoch_ms": int(m), "mid": str(m), "text": "x"}
                for m in mids]
        (d / "teams.diarization.json").write_text(json.dumps({
            "source": {"kind": "teams-chat", "chat_name": chat_name, "chat_id": chat_id},
            "segments": segs, "roles": {}}))

    def test_name_vote_and_override(self):
        g = next(m for m in self.data["messages"] if m["chat_id"] == GROUP)
        self.sidecar("2026-01-01-0900", "Bob, Cat, +1", [g["message_id"]])
        (self.ws / "whosaid.toml").write_text(f'[teams.chat_names]\n"{TOPIC}" = "Releases"\n')
        names = tc.name_chats(self.data, self.ws)
        self.assertEqual(names[GROUP], "Bob, Cat, +1")
        self.assertEqual(names[TOPIC], "Releases")
        self.assertEqual(names[DM], "Bob Builder")

    def test_messages_filter(self):
        r = tc.messages("bob", None, 50, None)
        self.assertEqual(r["chats"], ["Bob Builder", "Bob, Cat"])
        r = tc.messages("Bob Builder", None, 2, None, exact=True)
        self.assertEqual((r["total"], r["count"]), (3, 2))
        self.assertEqual(tc.messages(DM, None, 50, None)["total"], 3)

    def test_chats(self):
        r = tc.chats(None, None)
        self.assertEqual(r["chats"][0]["chat"], "Release Room")
        dm = next(c for c in r["chats"] if c["chat_id"] == DM)
        self.assertEqual((dm["messages"], dm["last_from"]), (3, "Bob Builder"))

    def test_sync_only_new_and_idempotent(self):
        with patch.dict(os.environ, {"TZ": "UTC"}):
            first = tc.sync(self.ws, None, tz="UTC")
            self.assertEqual(first["new_messages"], 7)
            folders = sorted(p.name for p in self.ws.iterdir() if p.is_dir())
            self.assertEqual(len(folders), 3)
            sc = json.loads(next(self.ws.glob("*/teams.diarization.json")).read_text())
            self.assertEqual(sc["source"]["scraper"], tc.SCRAPER)
            self.assertEqual(tc.sync(self.ws, None, tz="UTC")["new_messages"], 0)

    def test_same_name_chats_do_not_share_a_folder(self):
        # a second 1:1 with someone else also called "Bob Builder", same day as DM
        dm2 = "19:aaaaaaaa-0000-0000-0000-000000000001_dddddddd-0000-0000-0000-000000000004@unq.gbl.spaces"
        raw = raw_fixture()
        raw["profiles"].append({"mri": "8:orgid:dddddddd-0000-0000-0000-000000000004", "displayName": "Bob Builder"})
        raw["conversations"].append({"id": dm2, "type": "Chat"})
        dm_first = next(m for m in raw["replychains"][0]["messageMap"].values() if m["creator"] == BOB)
        raw["replychains"].append({"conversationId": dm2, "messageMap": {
            "a": msg(dm2, dm_first["originalArrivalTime"] + 500, "8:orgid:dddddddd-0000-0000-0000-000000000004",
                     "other bob here")}})
        self.data = tc.decode(raw)
        # a scraper folder (no chat id) already holds one DM message under the shared name
        self.sidecar("2020-01-01-0000", "Bob Builder", [dm_first["id"]])
        sc = self.ws / "2020-01-01-0000" / "teams.diarization.json"
        d = json.loads(sc.read_text())
        day = tc.datetime.fromtimestamp(dm_first["originalArrivalTime"] / 1000, tc.timezone.utc).strftime("%Y-%m-%d")
        d["source"]["day"] = day
        sc.write_text(json.dumps(d))
        names = tc.name_chats(self.data, self.ws)
        self.assertEqual(names[DM], "Bob Builder")
        self.assertTrue(names[dm2].startswith("Bob Builder (chat "), names[dm2])
        tc.sync(self.ws, None, tz="UTC")
        merged = json.loads(sc.read_text())
        self.assertNotIn("other bob here", [x["text"] for x in merged["segments"]])
        other = [json.loads(p.read_text()) for p in self.ws.glob("*/teams.diarization.json")
                 if json.loads(p.read_text())["source"].get("chat_id") == dm2]
        self.assertEqual(len(other), 1)

    def test_drafts_history_merges_unseen_cache_messages(self):
        import drafts
        dm_msgs = [m for m in self.data["messages"] if m["chat_id"] == DM]
        self.sidecar("2099-01-01-0000", "Bob Builder", [dm_msgs[0]["message_id"]])
        sc = self.ws / "2099-01-01-0000" / "teams.diarization.json"
        d = json.loads(sc.read_text())
        d["segments"][0]["epoch_ms"] = dm_msgs[0]["epoch_ms"]
        sc.write_text(json.dumps(d))
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}), \
                patch.object(tc, "_leveldb", lambda d: Path(self.tmp.name)):
            got = drafts.chat_messages(self.ws, "Bob Builder", since_ms=0)
        self.assertEqual([g["mid"] for g in got], [m["message_id"] for m in dm_msgs])
        self.assertEqual(got[0]["folder"], "2099-01-01-0000")
        self.assertEqual({g["folder"] for g in got[1:]}, {"(teams cache)"})
        self.assertTrue(next(g for g in got if g["text"].startswith("on it"))["self"])
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": "off"}):
            self.assertEqual(len(drafts.chat_messages(self.ws, "Bob Builder", since_ms=0)), 1)

    def test_sync_reingests_a_message_edited_since_and_keeps_its_edit_time(self):
        """#209: a known message id comes in again once Teams edited it; the folder holds the new text."""
        with patch.dict(os.environ, {"TZ": "UTC"}):
            tc.sync(self.ws, None, tz="UTC")
            mine = next(m for m in self.data["messages"] if m["chat_id"] == DM and m["self"])
            edited = int(time.time() * 1000) + 60_000  # after the folder was written
            raw = raw_fixture()
            m = raw["replychains"][0]["messageMap"]["b"]
            m.update(content="on it, see <a href=\"https://example.test/pr/8\">the fixed PR</a>",
                     version=str(edited), properties={"edittime": str(edited)})
            self.data = tc.decode(raw)
            self.assertEqual(next(x for x in self.data["messages"] if x["message_id"] == mine["message_id"])
                             ["edited_ms"], edited)
            r = tc.sync(self.ws, None, tz="UTC")
            self.assertEqual((r["new_messages"], r["edited_messages"]), (1, 1))
            segs = [s for p in self.ws.glob("*/teams.diarization.json")
                    for s in json.loads(p.read_text())["segments"] if s["mid"] == mine["message_id"]]
            self.assertEqual(len(segs), 1, "replaced in place, not added")
            self.assertIn("the fixed PR", segs[0]["text"])
            self.assertEqual(segs[0]["edited_ms"], edited)
            self.assertTrue(segs[0]["edited_at"].endswith("Z"))
            self.assertEqual(tc.sync(self.ws, None, tz="UTC")["new_messages"], 0, "once per edit")
            # an edit older than the folder's capture is already in its text: no re-ingest
            m.update(version=str(edited + 1), properties={"edittime": str(mine["epoch_ms"] + 1000)},
                     content="an older edit the scraper already captured")
            self.data = tc.decode(raw)
            self.assertEqual(tc.sync(self.ws, None, tz="UTC")["new_messages"], 0)

    def test_dry_run_writes_nothing(self):
        r = tc.sync(self.ws, None, dry_run=True, tz="UTC")
        self.assertEqual(r["new_messages"], 7)
        self.assertEqual([p for p in self.ws.iterdir() if p.is_dir()], [])

    def test_watch_hook_off_by_default(self):
        self.assertEqual(watch.teams_live_sync(self.ws, {}, False), 0)
        self.assertEqual([p for p in self.ws.iterdir() if p.is_dir()], [])
        self.assertEqual(watch.teams_live_sync(self.ws, {"teams": {"live_cache": True, "live_cache_since": "3650d"}},
                                               False), 7)


class Plumbing(unittest.TestCase):
    def test_parse_since(self):
        now = time.time() * 1000
        self.assertAlmostEqual(tc.parse_since("2h"), now - 7_200_000, delta=5000)
        self.assertAlmostEqual(tc.parse_since("90m"), now - 5_400_000, delta=5000)
        self.assertEqual(tc.parse_since("2026-01-02T00:00:00Z"), 1767312000000)
        with self.assertRaises(tc.CacheError):
            tc.parse_since("yesterday")

    def test_missing_cache(self):
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": "/nonexistent/whosaid-test"}):
            self.assertFalse(tc.status()["ok"])
            with self.assertRaises(tc.CacheError):
                tc.load()

    def test_cache_keyed_on_fingerprint(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "IndexedDB"
            ldb = d / f"{tc.ORIGIN}.leveldb"
            ldb.mkdir(parents=True)
            (ldb / "000001.log").write_text("x")
            calls = []

            def fake_read(path=None):
                calls.append(1)
                return raw_fixture()
            with patch.dict(os.environ, {"WHOSAID_CACHE_DIR": str(Path(t) / "c")}), \
                    patch.object(tc, "read_store", fake_read):
                self.assertFalse(tc.load(d)["cached"])
                self.assertTrue(tc.load(d)["cached"])
                (ldb / "000001.log").write_text("xy")
                self.assertFalse(tc.load(d)["cached"])
                self.assertEqual(len(calls), 2)
                self.assertEqual(oct((Path(t) / "c" / "teams-live.json").stat().st_mode & 0o777), "0o600")

    def test_messages_carry_the_account_they_were_read_for(self):
        acct = "teams:00000000-0000-0000-0000-000000000001/00000000-0000-0000-0000-000000000002"
        for want in (acct, None):
            with tempfile.TemporaryDirectory() as t:
                d = Path(t) / "IndexedDB"
                (d / f"{tc.ORIGIN}.leveldb").mkdir(parents=True)
                with patch.dict(os.environ, {"WHOSAID_CACHE_DIR": str(Path(t) / "c"), "WHOSAID_TEAMS_CACHE": str(d)}), \
                        patch.object(tc, "read_store", lambda path=None: {**raw_fixture(), "account": want}):
                    for _ in range(2):  # fresh, then from the cache file
                        rows = tc.messages()["messages"]
                        self.assertTrue(rows)
                        self.assertEqual({m.get("account") for m in rows}, {want})
                        self.assertEqual(any("account" in m for m in rows), want is not None)

    def test_read_store_takes_the_account_from_the_database_it_reads(self):
        sys.path.insert(0, str(Path(tc.__file__).parent / "vendor"))
        from ccl_chromium_reader import ccl_chromium_indexeddb as idb
        t, u1, u2 = (f"00000000-0000-0000-0000-00000000000{n}" for n in (1, 2, 3))

        def account(*names):
            class Store:
                def __init__(self, *_a):
                    self.database_ids = [type("D", (), {"name": n, "dbid_no": i})() for i, n in enumerate((*names, "Teams:conversation-manager:x"))]

                def __getitem__(self, _n):
                    return type("Db", (), {"object_store_names": [], "__contains__": lambda s, x: False})()

                def close(self):
                    pass
            with tempfile.TemporaryDirectory() as d, patch.object(idb, "WrappedIndexDB", Store):
                (Path(d) / f"{tc.ORIGIN}.leveldb").mkdir()
                return tc.read_store(d)["account"]
        name = "Teams:replychain-manager:react-web-client:{}:{}:en-us"
        self.assertEqual(account(name.format(t, u1)), f"teams:{t}/{u1}")
        self.assertEqual(account(name.format(t, u2), name.format(t, u1)), f"teams:{t}/{u2}")  # the one it reads
        self.assertIsNone(account("Teams:replychain-manager:another-shape"))

    def test_cache_dir_accepts_leveldb_path(self):
        p = f"/x/IndexedDB/{tc.ORIGIN}.leveldb"
        self.assertEqual(str(tc.cache_dir(p)), "/x/IndexedDB")


def words_store():
    """A WrappedIndexDB stand-in that serves fixture.json from the store dir it is handed."""
    def records(rows):
        return [type("R", (), {"value": r, "key": type("K", (), {"value": "k"})()})() for r in rows]

    class Db:
        def __init__(self, stores):
            self.stores, self.object_store_names = stores, list(stores)

        def __getitem__(self, name):
            return type("S", (), {"iterate_records": lambda _s: records(self.stores[name])})()

    class Store:
        def __init__(self, ldb, _blob):
            self.dbs = json.loads((Path(ldb) / "fixture.json").read_text())
            self.database_ids = [type("D", (), {"name": f"Teams:{n}:x", "dbid_no": n})() for n in self.dbs]

        def __getitem__(self, name):
            return Db(self.dbs[name])
    return Store


class NamedStore(unittest.TestCase):
    """A cache given as one <origin>.leveldb path is the store read, however newer the one beside it is."""

    THREAD = "19:4b2e9f0a1c3d5e77@thread.v2"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {"WHOSAID_CACHE_DIR": str(self.root / "c")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("WHOSAID_TEAMS_ORIGIN", None)
        os.environ.pop("WHOSAID_TEAMS_CACHE", None)
        reader = patch.object(_idb(), "WrappedIndexDB", words_store())
        reader.start()
        self.addCleanup(reader.stop)
        self.d = self.root / "IndexedDB"
        self.classic = self.store(self.d, CLASSIC, "classic words", 600)
        self.cloud = self.store(self.d, CLOUD, "cloud words", 60)

    def store(self, parent, origin, words, age):
        ldb = parent / f"{origin}.leveldb"
        ldb.mkdir(parents=True)
        t = self.THREAD
        sent = int((time.time() - age) * 1000)
        msg = {"conversationId": t, "id": str(sent), "originalArrivalTime": sent, "creator": SELF,
               "content": words, "messageType": "Text", "version": str(sent)}
        dbs = {"replychain-manager": {"replychains": [{"conversationId": t, "messageMap": {"a": msg}}]},
               "conversation-manager": {"conversations": [
                   {"id": t, "type": "Chat", "threadProperties": {"topic": "Team A"},
                    "members": [{"id": SELF}, {"id": BOB}]}]},
               "profiles": {"profiles": [{"mri": BOB, "displayName": words}]},
               "calendar": {"calendar": [{"objectId": "E1", "subject": words, "startTime": "2026-11-09T15:30:00",
                                          "endTime": "2026-11-09T16:00:00"}], "calendar-internal-data": []}}
        f = ldb / "fixture.json"
        f.write_text(json.dumps(dbs))
        os.utime(f, (time.time() - age,) * 2)
        return ldb

    def words(self, path=None):
        return [m["text"] for m in tc.load(path)["messages"]]

    def named(self, ldb):
        return patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": str(ldb)})

    def test_live_reads_the_named_store(self):
        with self.named(self.classic):
            self.assertEqual([m["text"] for m in tc.messages()["messages"]], ["classic words"])
        self.assertEqual([m["text"] for m in tc.messages(path=str(self.classic))["messages"]], ["classic words"])

    def test_calendar_reads_the_named_store(self):
        import teams_calendar
        with self.named(self.classic):
            got = teams_calendar.load()
        self.assertEqual([e["subject"] for e in got["events"]], ["classic words"])
        self.assertEqual(got["sources"]["teams"]["store"], str(self.classic))
        got = teams_calendar.load(str(self.classic), use_cache=False)
        self.assertEqual([e["subject"] for e in got["events"]], ["classic words"])

    def test_find_reads_the_named_store(self):
        with self.named(self.classic):
            self.assertEqual([c["thread"] for c in tc.find(["classic words"])["chats"]], [self.THREAD])
        self.assertEqual(tc.find(["cloud words"], path=str(self.classic))["chats"], [])

    def test_sync_reads_the_named_store(self):
        ws = self.root / "ws"
        ws.mkdir()
        with self.named(self.classic):
            self.assertEqual(tc.sync(ws, None, tz="UTC")["new_messages"], 1)
        wrote = "".join(f.read_text() for f in ws.glob("*/*") if f.is_file())
        self.assertIn("classic words", wrote)
        self.assertNotIn("cloud words", wrote)

    def test_call_account_lists_only_the_named_store(self):
        import call_account
        with self.named(self.classic):
            self.assertEqual(call_account.teams_stores(), [self.classic])

    def test_posted_reads_the_named_store(self):
        import drafts
        with self.named(self.classic):
            got = drafts.posted(self.THREAD)
        self.assertEqual([p["text"] for p in got["posts"]], ["classic words"])

    def test_the_dir_cache_dir_returned_keeps_the_named_store(self):
        # the calls channel-newest makes: cache_dir, then _leveldb and read_store on the dir it returned
        d = tc.cache_dir(str(self.classic))
        self.assertEqual(tc._leveldb(tc.cache_dir(d)), self.classic)
        chain = tc.read_store(d)["replychains"][0]
        self.assertEqual(chain["messageMap"]["a"]["content"], "classic words")
        self.assertEqual(tc.status(str(self.classic))["origin"], "teams.microsoft.com")

    def test_naming_the_parent_after_a_store_reads_the_newest(self):
        self.words(str(self.classic))
        self.assertEqual(self.words(str(self.d)), ["cloud words"])
        self.assertEqual(self.words(self.d), ["cloud words"])
        with self.named(self.classic):
            self.words()
        with self.named(self.d):
            self.assertEqual(self.words(), ["cloud words"])

    def test_two_named_stores_each_give_their_own(self):
        other = self.root / "Other" / "IndexedDB"
        other_classic = self.store(other, CLASSIC, "other newer words", 60)
        other_cloud = self.store(other, CLOUD, "other older words", 600)
        first, second = tc.cache_dir(str(self.classic)), tc.cache_dir(str(other_cloud))
        same_dir = tc.cache_dir(str(self.cloud))
        self.assertEqual([tc._leveldb(x) for x in (first, second, same_dir)],
                         [self.classic, other_cloud, self.cloud])
        self.assertEqual(self.words(str(other_classic)), ["other newer words"])
        self.assertEqual(self.words(str(other_cloud)), ["other older words"])
        self.assertEqual(self.words(str(self.classic)), ["classic words"])

    def test_the_origin_override_wins_over_a_named_store(self):
        with patch.dict(os.environ, {"WHOSAID_TEAMS_ORIGIN": "teams.cloud.microsoft"}):
            self.assertEqual(self.words(str(self.classic)), ["cloud words"])
        # forced to the older store, so only the override can pick it
        with patch.dict(os.environ, {"WHOSAID_TEAMS_ORIGIN": "teams.microsoft.com"}):
            self.assertEqual(self.words(str(self.cloud)), ["classic words"])

    def test_data_saved_under_the_named_key_before_the_fix_is_not_reused(self):
        d = tc.cache_dir(str(self.classic))
        old = tc.fingerprint(d) + ":rosters1:account1:images1:server1"  # the key 1.77.0 wrote
        saved = tc._cache_file()
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({"fingerprint": old, "data": {"messages": [{"text": "cloud words"}]}}))
        self.assertEqual(self.words(str(self.classic)), ["classic words"])


class NamesMatchParticipants(unittest.TestCase):
    """#264: a chat's folder title names its real participants: a 1:1 never keeps an inherited name for someone
    else, and an untitled group is named from its roster, not for the one member who happened to post."""

    QUIET = "19:quietgroup@thread.v2"  # Ann, Bob and Cat; only Bob has posted
    SILENT = "19:silentgroup@thread.v2"  # Ann, Bob and Cat; only Ann has posted

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        raw = raw_fixture()
        for cid, who, t in ((self.QUIET, BOB, NOW - 5), (self.SILENT, SELF, NOW - 6)):
            raw["conversations"].append({"id": cid, "type": "Chat",
                                         "members": [{"id": SELF}, {"id": BOB}, {"id": CAT}]})
            raw["replychains"].append({"conversationId": cid, "messageMap": {"a": msg(cid, t, who, "hey")}})
        self.data = tc.decode(raw)
        self.p = patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(self.data)))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def mids(self, cid):
        return [m["message_id"] for m in self.data["messages"] if m["chat_id"] == cid]

    def sidecar(self, folder, chat_name, mids, chat_id=None):
        d = self.ws / folder
        d.mkdir()
        segs = [{"start": 0, "end": 0, "speaker": "Bob_Builder", "mid": str(m), "text": "x"} for m in mids]
        (d / "teams.diarization.json").write_text(json.dumps({
            "source": {"kind": "teams-chat", "chat_name": chat_name, "chat_id": chat_id, "day": "2020-01-01"},
            "segments": segs, "roles": {}}))
        (d / "teams.speakers.txt").write_text(f"# Source: ms-teams-chat ({chat_name}), scraped 2020-01-01\n")
        return d

    def test_one_on_one_drops_a_pinned_name_for_someone_else(self):
        self.sidecar("2020-01-01-0900", "1:1 Ann/Cat", self.mids(DM)[:1], chat_id=DM)
        self.assertEqual(tc.name_chats(self.data, self.ws)[DM], "Bob Builder")

    def test_one_on_one_drops_a_voted_name_for_someone_else(self):
        self.sidecar("2020-01-01-0900", "1:1 Ann/Cat", self.mids(DM)[:1])  # an old scraper folder, no chat id
        self.assertEqual(tc.name_chats(self.data, self.ws)[DM], "Bob Builder")

    def test_one_on_one_keeps_an_inherited_name_that_names_the_other_person(self):
        self.sidecar("2020-01-01-0900", "Bob (work)", self.mids(DM)[:1], chat_id=DM)
        self.assertEqual(tc.name_chats(self.data, self.ws)[DM], "Bob (work)")

    def test_override_still_wins(self):
        (self.ws / "whosaid.toml").write_text(f'[teams.chat_names]\n"{DM}" = "Cat\'s old phone"\n')
        self.assertEqual(tc.name_chats(self.data, self.ws)[DM], "Cat's old phone")

    def test_untitled_group_is_named_from_its_roster(self):
        names = tc.name_chats(self.data, self.ws)
        self.assertEqual(names[self.QUIET], "Bob, Cat")
        self.assertEqual(names[DM], "Bob Builder", "the 1:1 keeps the bare person name")

    def test_group_where_only_self_posted_is_not_named_by_its_id(self):
        self.assertNotEqual(tc.name_chats(self.data, self.ws)[self.SILENT], self.SILENT)

    def test_group_drops_an_inherited_single_person_name(self):
        self.sidecar("2020-01-01-0900", "Bob Builder", self.mids(self.QUIET), chat_id=self.QUIET)
        self.sidecar("2020-01-01-0901", f"{self.SILENT}", self.mids(self.SILENT), chat_id=self.SILENT)
        names = tc.name_chats(self.data, self.ws)
        self.assertEqual(names[self.QUIET], "Bob, Cat")
        self.assertNotEqual(names[self.SILENT], self.SILENT)
        self.assertEqual(names[DM], "Bob Builder")

    def test_group_drops_a_suffixed_single_person_name(self):
        self.sidecar("2020-01-01-0900", "Bob Builder (chat 1a2b3c)", self.mids(self.QUIET), chat_id=self.QUIET)
        self.assertEqual(tc.name_chats(self.data, self.ws)[self.QUIET], "Bob, Cat")

    def test_group_without_a_roster_keeps_its_inherited_name(self):
        g = self.mids(GROUP)  # the fixture's GROUP has no members[] record
        self.sidecar("2020-01-01-0900", "Bob Builder", g[:1], chat_id=GROUP)
        self.assertEqual(tc.name_chats(self.data, self.ws)[GROUP], "Bob Builder")

    def test_sync_relabels_id_matched_folders_only(self):
        wrong = self.sidecar("2020-01-01-0900", "1:1 Ann/Cat", self.mids(DM)[:1], chat_id=DM)
        no_id = self.sidecar("2020-01-01-0901", "1:1 Ann/Cat", [])
        with patch.dict(os.environ, {"TZ": "UTC"}):
            tc.sync(self.ws, None, tz="UTC")
        src = json.loads((wrong / "teams.diarization.json").read_text())["source"]
        self.assertEqual(src["chat_name"], "Bob Builder")
        self.assertIn("(Bob Builder)", (wrong / "teams.speakers.txt").read_text())
        self.assertEqual(json.loads((no_id / "teams.diarization.json").read_text())["source"]["chat_name"],
                         "1:1 Ann/Cat")
        titles = {json.loads(p.read_text())["source"]["chat_name"] for p in self.ws.glob("*/teams.diarization.json")
                  if json.loads(p.read_text())["source"].get("chat_id") == DM}
        self.assertEqual(titles, {"Bob Builder"})


CLASSIC = "https_teams.microsoft.com_0.indexeddb"
CLOUD = "https_teams.cloud.microsoft_0.indexeddb"


class Origins(unittest.TestCase):
    """Teams web now runs at teams.cloud.microsoft, so a browser profile's IndexedDB dir may hold that origin's
    store, the old teams.microsoft.com one, or both. The reader finds either, takes the one written last, and
    WHOSAID_TEAMS_ORIGIN (or --origin) forces one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "IndexedDB"
        self.d.mkdir()
        self.env = patch.dict(os.environ, {"WHOSAID_CACHE_DIR": str(Path(self.tmp.name) / "c")})
        self.env.start()
        os.environ.pop("WHOSAID_TEAMS_ORIGIN", None)
        os.environ.pop("WHOSAID_TEAMS_CACHE", None)
        self.reader = patch.object(_idb(), "WrappedIndexDB", fake_store(*CHAT_DBS))  # status() lists the dbs
        self.reader.start()

    def tearDown(self):
        self.reader.stop()
        self.env.stop()
        self.tmp.cleanup()

    def store(self, origin, age):
        """One origin's store, last written `age` seconds ago."""
        ldb = self.d / f"{origin}.leveldb"
        ldb.mkdir(exist_ok=True)
        f = ldb / "000003.log"
        f.write_text(origin)
        t = time.time() - age
        os.utime(f, (t, t))
        return ldb

    def read_path(self, path=None):
        """The leveldb dir read_store hands the decoder (a fake that records it)."""
        sys.path.insert(0, str(Path(tc.__file__).parent / "vendor"))
        from ccl_chromium_reader import ccl_chromium_indexeddb as idb
        seen = []

        class Store:
            def __init__(self, ldb, blob):
                seen.append((Path(ldb).name, Path(blob).name))
                self.database_ids = [type("D", (), {"name": n, "dbid_no": i})() for i, n in
                                     enumerate(("Teams:replychain-manager:x", "Teams:conversation-manager:x"))]

            def __getitem__(self, _n):
                return type("Db", (), {"object_store_names": []})()
        with patch.object(idb, "WrappedIndexDB", Store):
            tc.read_store(path if path is not None else self.d)
        return seen[-1]

    def test_cloud_origin_only(self):
        self.store(CLOUD, 10)
        st = tc.status(self.d)
        self.assertTrue(st["ok"], st)
        self.assertEqual(st["origin"], "teams.cloud.microsoft")
        self.assertEqual(self.read_path(), (f"{CLOUD}.leveldb", f"{CLOUD}.blob"))

    def test_classic_origin_only(self):
        self.store(CLASSIC, 10)
        self.assertEqual(tc.status(self.d)["origin"], "teams.microsoft.com")
        self.assertEqual(self.read_path(), (f"{CLASSIC}.leveldb", f"{CLASSIC}.blob"))

    def test_both_the_one_written_last_wins(self):
        self.store(CLASSIC, 3600)
        self.store(CLOUD, 10)
        self.assertEqual(self.read_path()[0], f"{CLOUD}.leveldb")
        self.store(CLASSIC, 1)
        self.assertEqual(self.read_path()[0], f"{CLASSIC}.leveldb")
        self.assertEqual(tc.status(self.d)["origin"], "teams.microsoft.com")

    def test_override_forces_an_origin(self):
        self.store(CLASSIC, 3600)
        self.store(CLOUD, 10)
        for value in ("teams.microsoft.com", CLASSIC, "https://teams.microsoft.com"):
            with patch.dict(os.environ, {"WHOSAID_TEAMS_ORIGIN": value}):
                self.assertEqual(self.read_path()[0], f"{CLASSIC}.leveldb", value)
        with patch.dict(os.environ, {"WHOSAID_TEAMS_ORIGIN": "teams.cloud.microsoft"}):
            self.store(CLASSIC, 1)
            self.assertEqual(self.read_path()[0], f"{CLOUD}.leveldb")

    def test_forced_origin_that_is_missing_is_not_swapped_for_the_other(self):
        self.store(CLASSIC, 10)
        with patch.dict(os.environ, {"WHOSAID_TEAMS_ORIGIN": "teams.cloud.microsoft"}):
            self.assertFalse(tc.status(self.d)["ok"])
            with self.assertRaises(tc.CacheError):
                tc.read_store(self.d)

    def test_cli_origin_flag_sets_the_override(self):
        self.store(CLASSIC, 3600)
        self.store(CLOUD, 10)
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": str(self.d)}):
            import contextlib
            import io
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(tc.main(["status", "--json", "--origin", "teams.microsoft.com"]), 0)
            self.assertEqual(json.loads(out.getvalue())["origin"], "teams.microsoft.com")

    def test_a_leveldb_path_pins_its_origin(self):
        self.store(CLASSIC, 3600)
        self.store(CLOUD, 10)
        self.assertEqual(self.read_path(str(self.d / f"{CLASSIC}.leveldb"))[0], f"{CLASSIC}.leveldb")
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": str(self.d / f"{CLASSIC}.leveldb")}):
            self.assertEqual(tc.status()["origin"], "teams.microsoft.com")

    def test_no_origin(self):
        st = tc.status(self.d)
        self.assertFalse(st["ok"])
        self.assertIn("teams.cloud.microsoft", st["error"])
        with self.assertRaises(tc.CacheError):
            tc.read_store(self.d)

    def test_fingerprint_follows_the_chosen_origin(self):
        self.store(CLOUD, 10)
        before = tc.fingerprint(self.d)
        (self.d / f"{CLOUD}.leveldb" / "000003.log").write_text("more")
        self.assertNotEqual(tc.fingerprint(self.d), before)


def fake_store(*names):
    """A WrappedIndexDB stand-in whose store holds databases with these names and no rows."""
    class Store:
        def __init__(self, _ldb, _blob):
            self.database_ids = [type("D", (), {"name": n, "dbid_no": i})() for i, n in enumerate(names)]

        def __getitem__(self, _n):
            return type("Db", (), {"object_store_names": []})()
    return Store


CHAT_DBS = ("Teams:replychain-manager:x", "Teams:conversation-manager:x")
# What the desktop app's store held after it was signed out (#311): service worker, fluid and telemetry
# databases, no chats.
SIGNED_OUT_DBS = ("teams-service-worker-v2", "teams-service-worker-telemetry-v2", "fluidDriverCache",
                  "fluidCodeLoaderCache", "skypexspaces-8:defaultOid:anon.prod.x.undefined.1",
                  "Teams:telemetry-instrumentation-offline-storage_1_teams.events.data.microsoft.com")


def _idb():
    sys.path.insert(0, str(Path(tc.__file__).parent / "vendor"))
    from ccl_chromium_reader import ccl_chromium_indexeddb as idb
    return idb


class NoChats(unittest.TestCase):
    """A signed-out (or reset) desktop app keeps its store but empties it: no replychain-manager or
    conversation-manager database. cache-status must not call that ok, and live must say why (#311)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name) / "MSTeams"
        self.settings = root / "app_settings.json"
        self.d = root / "EBWebView" / "WV2Profile_tfw" / "IndexedDB"
        ldb = self.d / f"{CLASSIC}.leveldb"
        ldb.mkdir(parents=True)
        (ldb / "000003.log").write_text("x")
        self.env = patch.dict(os.environ, {"WHOSAID_CACHE_DIR": str(Path(self.tmp.name) / "c")})
        self.env.start()
        os.environ.pop("WHOSAID_TEAMS_ORIGIN", None)
        os.environ.pop("WHOSAID_TEAMS_CACHE", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_status_is_not_ok_without_chat_databases(self):
        with patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS)):
            st = tc.status(self.d)
        self.assertFalse(st["ok"], st)
        self.assertIs(st["chats"], False)
        self.assertIn("no chats", st["error"])
        self.assertIn("sign in", st["hint"])

    def test_status_is_ok_with_chat_databases(self):
        with patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS, *CHAT_DBS)):
            st = tc.status(self.d)
        self.assertTrue(st["ok"], st)
        self.assertIs(st["chats"], True)

    def test_live_names_the_signed_out_app(self):
        self.settings.write_text(json.dumps({"active_users": [], "theme": "x"}))
        with patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS)):
            with self.assertRaises(tc.CacheError) as e:
                tc.load(self.d, use_cache=False)
            st = tc.status(self.d)
        msg = str(e.exception)
        self.assertIn("signed out", msg)
        self.assertNotIn("stores chats differently", msg)
        self.assertIn("signed out", st["error"])

    def test_without_app_settings_it_says_signed_out_or_reset(self):
        with patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS)):
            with self.assertRaises(tc.CacheError) as e:
                tc.read_store(self.d)
        self.assertIn("signed out or", str(e.exception))

    def test_a_signed_in_app_with_no_chats_yet_is_not_called_signed_out(self):
        self.settings.write_text(json.dumps({"active_users": [{"id": "x"}]}))
        with patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS)):
            with self.assertRaises(tc.CacheError) as e:
                tc.read_store(self.d)
        self.assertNotIn("is signed out", str(e.exception))

    def test_settings_without_a_user_list_are_unknown(self):
        for body in ({}, {"active_users": None}, {"active_users": "x"}, []):
            self.settings.write_text(json.dumps(body))
            with patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS)):
                with self.assertRaises(tc.CacheError) as e:
                    tc.read_store(self.d)
            self.assertIn("signed out or its cache was reset", str(e.exception), body)

    def test_cli_status_exits_1(self):
        import contextlib
        import io
        out = io.StringIO()
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": str(self.d)}), \
                patch.object(_idb(), "WrappedIndexDB", fake_store(*SIGNED_OUT_DBS)), contextlib.redirect_stdout(out):
            self.assertEqual(tc.main(["status", "--json"]), 1)
        self.assertIs(json.loads(out.getvalue())["chats"], False)


class FindByMembers(unittest.TestCase):
    """#315: `teams find --members-file F` lists the chats some people are in, each with every member but you,
    so the fleet outbox can tell "no chat yet" from "these people already have one". An unreadable cache is an
    error, never an empty list."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "IndexedDB"
        ldb = self.d / f"{tc.ORIGIN}.leveldb"
        ldb.mkdir(parents=True)
        (ldb / "000001.log").write_text("x")
        os.utime(ldb / "000001.log", (1767312000, 1767312000))  # 2026-01-02T00:00:00Z
        self.env = patch.dict(os.environ, {"WHOSAID_CACHE_DIR": str(Path(self.tmp.name) / "c"),
                                           "WHOSAID_TEAMS_CACHE": str(self.d)})
        self.env.start()
        os.environ.pop("WHOSAID_TEAMS_ORIGIN", None)
        raw = raw_fixture()
        self.quiet, self.big = "19:quietgroup@thread.v2", "19:biggroup@thread.v2"
        dan = "8:orgid:dddddddd-0000-0000-0000-000000000004"
        raw["conversations"] += [
            {"id": self.quiet, "type": "Chat", "members": [{"id": SELF}, {"id": BOB}, {"id": CAT}]},
            # Dan has no profile: his raw id stays, so this 3-person chat never reads as Bob and Cat's
            {"id": self.big, "type": "Chat", "members": [{"id": SELF}, {"id": BOB}, {"id": CAT}, {"id": dan}]}]
        for c in raw["conversations"]:
            if c["id"] == DM:
                c["members"] = [{"id": SELF}, {"id": BOB}]
        self.raw, self.dan = raw, dan
        self.read = patch.object(tc, "read_store", lambda path=None: self.raw)
        self.read.start()

    def tearDown(self):
        self.read.stop()
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, members, *extra):
        import contextlib
        import io
        f = Path(self.tmp.name) / "members.json"
        f.write_text(json.dumps(members))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tc.main(["find", "--members-file", str(f), "--json", *extra])
        return rc, out.getvalue(), err.getvalue()

    def test_lists_every_chat_they_are_in_with_its_members(self):
        rc, out, _ = self.run_cli(["Bob Builder", "cat coder"])
        self.assertEqual(rc, 0)
        got = json.loads(out)
        self.assertEqual(got["as_of"], "2026-01-02T00:00:00Z")
        rows = {r["thread"]: r["members"] for r in got["chats"]}
        self.assertEqual(rows, {self.quiet: ["Bob Builder", "Cat Coder"],
                                self.big: sorted(["Bob Builder", "Cat Coder", self.dan])})
        self.assertNotIn(DM, rows, "Bob's 1:1 does not have Cat in it")
        self.assertNotIn("Ann Example", json.dumps(got), "you are never listed as a member")

    def test_one_person_finds_their_one_on_one(self):
        rc, out, _ = self.run_cli(["Bob Builder"])
        self.assertEqual(rc, 0)
        rows = {r["thread"]: r["members"] for r in json.loads(out)["chats"]}
        self.assertEqual(rows[DM], ["Bob Builder"])

    def test_nobody_known_is_an_empty_list(self):
        rc, out, _ = self.run_cli(["Eve Nobody"])
        self.assertEqual((rc, json.loads(out)["chats"]), (0, []))

    def test_an_unreadable_cache_fails_instead_of_listing_nothing(self):
        self.read.stop()
        self.read = patch.object(tc, "read_store", side_effect=tc.CacheError("the Teams cache holds no chats"))
        self.read.start()
        rc, out, err = self.run_cli(["Bob Builder"], "--no-cache")
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("no chats", err)
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": "/nonexistent/whosaid-test"}):
            rc, out, _ = self.run_cli(["Bob Builder"])
        self.assertEqual((rc, out), (1, ""))

    def test_a_bad_members_file_is_a_usage_error(self):
        for bad in ([], "Bob", [""], ["Bob", 3], {"members": ["Bob"]}):
            rc, out, _ = self.run_cli(bad)
            self.assertEqual((rc, out), (2, ""), bad)


@unittest.skipUnless(os.environ.get("WHOSAID_TEAMS_CACHE_IT") == "1", "set WHOSAID_TEAMS_CACHE_IT=1 to read the real cache")
class RealCache(unittest.TestCase):
    def test_reads(self):
        d = tc.decode(tc.read_store(no_real_teams.REAL_TEAMS_CACHE))
        print(f"\n  real cache: {len(d['messages'])} messages, {len(d['chats'])} chats")
        self.assertTrue(d["self"]["mri"])


if __name__ == "__main__":
    unittest.main()
