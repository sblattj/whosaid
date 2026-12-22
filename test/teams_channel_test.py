#!/usr/bin/env python3
"""#317: the newest message of one Teams channel or thread, from the cache. Made-up data only."""
import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import contextlib
import io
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
import teams_channel as ch  # noqa: E402
import teams_channel_target as tct  # noqa: E402

CHAN = "19:aaaa1111@thread.tacv2"
OTHER = "19:bbbb2222@thread.tacv2"
OLD = "19:cccc3333@thread.skype"
ME, BOB = "8:orgid:me", "8:orgid:bob"
T = 1765400000000
R1, R2 = str(T + 1), str(T + 2)


def msg(mid, root=None, conv=CHAN, creator=BOB, content="<p>secret words</p>", **kw):
    return {"conversationId": conv, "id": str(mid), "originalArrivalTime": int(mid), "creator": creator,
            "content": content, "messageType": "RichText/Html", **({"parentMessageId": str(root)} if root else {}), **kw}


def store(*msgs, convs=((CHAN, "Space"), (OTHER, "Topic"))):
    return {"conversations": [{"id": i, "type": t} for i, t in convs], "profiles": [], "account": None,
            "replychains": [{"conversationId": m["conversationId"], "messageMap": {str(k): m}}
                            for k, m in enumerate(msgs)]
            + [{"conversationId": "48:notes", "messageMap": {"n": msg(T - 9, conv="48:notes", creator=ME)}}]}


def usual():
    """Two threads; the newest message of the channel is a reply in the first one."""
    return [msg(R1, R1), msg(R2, R2), msg(T + 5, R2), msg(T + 9, R1, creator=ME), msg(T + 50, T + 50, conv=OTHER)]


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        ldb = self.dir / f"{tc.ORIGIN}.leveldb"
        ldb.mkdir()
        self.file = ldb / "000001.log"
        self.file.write_text("x")
        p = patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": str(self.dir)})
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv, raw=None, error=None):
        out, err = io.StringIO(), io.StringIO()

        def read(path=None):
            if error:
                raise tc.CacheError(error)
            return raw if raw is not None else store(*usual())
        with patch.object(tc, "read_store", read), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ch.main([*argv, "--json"])
        self.assertNotIn("secret", out.getvalue() + err.getvalue())
        return rc, json.loads(out.getvalue()) if out.getvalue() else None

    def newest(self, *argv, **kw):
        return self.run_cli("channel-newest", "--channel", CHAN, *argv, **kw)

    def unknown(self, reason, *argv, **kw):
        rc, r = self.newest(*argv, **kw)
        self.assertEqual((rc, r["ok"], r["state"], r["reason"]), (4, False, "unknown", reason), r)
        self.assertNotIn("messages", r)
        self.assertNotIn("newest", r)


class Newest(Base):
    def test_channel(self):
        rc, r = self.newest()
        self.assertEqual((rc, r["state"], r["total"]), (0, "known", 4))
        self.assertEqual(r["newest"], {"id": str(T + 9), "at": "2025-12-10T20:53:20.009Z", "rootId": R1})
        self.assertEqual([m["id"] for m in r["messages"]], [str(T + 9), str(T + 5), R2, R1])
        self.assertEqual([m["own"] for m in r["messages"]], [True, False, False, False])
        self.assertEqual(set(r["messages"][0]), {"id", "at", "rootId", "own", "hash"})

    def test_one_thread(self):
        rc, r = self.newest("--root", R2)
        self.assertEqual((rc, r["rootId"], r["total"], r["newest"]["id"]), (0, R2, 2, str(T + 5)))

    def test_a_root_with_no_replies_is_known(self):
        rc, r = self.newest("--root", R1, raw=store(msg(R1, R1)))
        self.assertEqual((rc, r["total"], r["newest"]["id"]), (0, 1, R1))

    def test_root_named_by_the_chain_or_the_conversation_id(self):
        raw = store(msg(R1), msg(T + 3, conv=f"{CHAN};messageid={R1}"))
        raw["replychains"][0]["replyChainId"] = R1
        rc, r = self.newest("--root", R1, raw=raw)
        self.assertEqual((rc, r["total"], r["newest"]["id"]), (0, 2, str(T + 3)))

    def test_images_files_and_unknown_types_count_and_joins_deletions_and_pending_do_not(self):
        base = [msg(R1, R1)]
        for m in (msg(T + 7, R1, content=""), msg(T + 7, R1, messageType="RichText/Brand_New")):
            self.assertEqual(self.newest(raw=store(*base, m))[1]["newest"]["id"], str(T + 7))
        for m in (msg(T + 7, R1, messageType="ThreadActivity/AddMember"), msg(T + 7, R1, deletionInfo={"x": 1}),
                  dict(msg(T + 7, R1), id="-1")):
            self.assertEqual(self.newest(raw=store(*base, m))[1]["newest"]["id"], R1)

    def test_hash_follows_an_edit_and_not_a_reaction(self):
        def h(*m):
            return self.newest(raw=store(*m))[1]["messages"][0]["hash"]
        a = msg(R1, R1, version="1")
        self.assertNotEqual(h(a), h(a, dict(a, version="2", content="<p>secret other</p>")))
        self.assertEqual(h(a), h(a, dict(a, version="2", properties={"emotions": [{"key": "like"}]})))

    def test_no_notes_chat_means_own_is_null(self):
        raw = store(*usual())
        raw["replychains"].pop()
        self.assertEqual({m["own"] for m in self.newest(raw=raw)[1]["messages"]}, {None})

    def test_at_most_fifty_with_the_full_total(self):
        rc, r = self.newest(raw=store(*[msg(T + i, T + i) for i in range(1, 61)]))
        self.assertEqual((r["total"], len(r["messages"]), r["newest"]["id"]), (60, 50, str(T + 60)))


class NeverNothingNew(Base):
    def test_stale(self):
        old = time.time() - 3600
        os.utime(self.file, (old, old))
        self.unknown("stale")
        self.assertEqual(self.newest("--max-age", "7200")[0], 0)

    def test_signed_out_or_unreadable(self):
        self.unknown("no_cache", error="the Teams cache holds no chats")

    def test_no_files_and_no_store(self):
        self.file.unlink()
        self.unknown("no_cache")
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": str(self.dir / "none")}):
            self.unknown("no_cache")

    def test_a_file_that_cannot_be_copied(self):
        with patch.object(tc.shutil, "copytree", side_effect=tc.shutil.Error([("a", "b", "denied")])), \
                patch.object(tc.time, "sleep"):
            for argv, want in ((["channel-newest", "--channel", CHAN], "no_cache"), (["target-kind", "--id", OLD], None)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    rc = ch.main([*argv, "--json"])
                self.assertEqual((rc, json.loads(out.getvalue()).get("reason")), (4, want))
            self.assertIsNone(tct.chat_id_refusal(OLD), "an old-style chat is still a chat when the cache can't say")

    def test_nothing_is_left_behind_when_a_copy_fails(self):
        with patch.object(tc.shutil, "copytree", side_effect=OSError("denied")), patch.object(tc.time, "sleep"), \
                tempfile.TemporaryDirectory() as t, patch.object(tempfile, "tempdir", t):
            with self.assertRaises(tc.CacheError):
                tc.read_store(self.dir)
            self.assertEqual(os.listdir(t), [])

    def test_the_age_and_the_messages_are_of_the_same_store(self):
        for o in tc.ORIGINS:
            (self.dir / f"{o}.leveldb").mkdir(exist_ok=True)
            (self.dir / f"{o}.leveldb" / "000001.log").write_text("x")
        asked = []

        def read(path=None):
            asked.append(tc.origin(tc.cache_dir(path)))
            return store(*usual())
        for o in tc.ORIGINS:
            with patch.object(tc, "read_store", read):
                ch.newest(CHAN, path=self.dir / f"{o}.leveldb")
        self.assertEqual(asked, list(tc.ORIGINS))

    def test_a_time_no_clock_can_show(self):
        for m in (msg("1765400000000123", "1765400000000123"), {**msg(R1, R1), "originalArrivalTime": 9e17},
                  {**msg(R1, R1), "originalArrivalTime": 9e21}):
            self.unknown("unclear_thread", raw=store(m))

    def test_channel_not_in_the_cache(self):
        self.unknown("no_channel", raw=store(msg(R1, R1, conv=OTHER), convs=((OTHER, "Space"),)))

    def test_channel_known_with_no_messages(self):
        self.unknown("no_messages", raw=store(msg(R1, R1, conv=OTHER)))

    def test_thread_not_in_the_cache_and_a_reply_is_no_root(self):
        self.unknown("no_thread", "--root", str(T + 77))
        self.unknown("no_thread", "--root", str(T + 5))

    def test_a_message_with_no_or_two_roots_makes_the_thread_unclear(self):
        for m in (msg(T + 20), msg(T + 20, R2, replyChainId=R1)):
            self.unknown("unclear_thread", "--root", R1, raw=store(*usual(), m))
            rc, r = self.newest(raw=store(*usual(), m))  # the whole channel is still known
            self.assertEqual((rc, r["newest"]["id"], r["newest"]["rootId"]), (0, str(T + 20), None))


class Ids(Base):
    def test_bad_arguments(self):
        for argv in (["--channel", "19:x@thread.v2"], ["--channel", "General"], ["--channel", CHAN, "--root", "abc"],
                     ["--channel", CHAN, "--max-age", "nan"], ["--channel", CHAN, "--max-age", "-1"]):
            self.assertEqual(self.run_cli("channel-newest", *argv), (2, None), argv)

    def test_target_kind(self):
        def kind(i, **kw):
            rc, r = self.run_cli("target-kind", "--id", i, **kw)
            return rc, r and r["kind"], r and r["from"]
        self.assertEqual(kind(CHAN), (0, "channel", "id"))
        for i in ("19:a@thread.v2", "19:a_b@unq.gbl.spaces", "48:notes"):
            self.assertEqual(kind(i), (0, "chat", "id"))
        self.assertEqual(kind(OLD, raw=store(convs=((OLD, "Space"),))), (0, "channel", "cache"))
        self.assertEqual(kind(OLD, raw=store(convs=((OLD, "Chat"),))), (0, "chat", "cache"))
        self.assertEqual(kind(OLD), (4, "unknown", None))
        self.assertEqual(kind(OLD, error="signed out"), (4, "unknown", None))
        self.assertEqual(kind("General"), (2, None, None))

    def test_an_old_style_id_needs_the_record(self):
        m = msg(R1, R1, conv=OLD)
        self.assertEqual(self.run_cli("channel-newest", "--channel", OLD, raw=store(m, convs=((OLD, "Topic"),)))[0], 0)
        self.assertEqual(self.run_cli("channel-newest", "--channel", OLD, raw=store(m))[1]["reason"], "no_channel")
        self.assertEqual(self.run_cli("channel-newest", "--channel", OLD, raw=store(m, convs=((OLD, "Chat"),)))[0], 2)


if __name__ == "__main__":
    unittest.main()
