#!/usr/bin/env python3
"""A live session whose writer exited without the end marker is not "active" (MCP whosaid_live,
`live show`, `live follow`), on made-up session files in a temp folder.

Run: uv run --with numpy python test/live_writer_gone_test.py
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import live  # noqa: E402


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class WriterGone(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.into = Path(t.name)
        self.jl = self.into / live.LIVE_DIR / "20261214-100000.jsonl"
        self.jl.parent.mkdir(parents=True)

    def session(self, **meta):
        m = {"started": time.time() - 60, "ended": False, "updated": time.time(), **meta}
        self.jl.write_text(json.dumps({"meta": m}) + "\n"
                           + json.dumps({"t": 1, "n": 0, "clock": "10:00:01", "who": "them", "text": "hi"}) + "\n")
        live.os.utime(self.jl, (m["updated"], m["updated"]))  # written when it says it was

    def test_the_writer_stamps_its_pid_and_boot(self):
        live.write_session(self.jl.with_suffix(".md"), self.jl, time.time(), [], ended=False)
        meta = live.read_entries(self.jl)[0]
        self.assertEqual(meta["pid"], live.os.getpid())
        self.assertEqual(meta["boot"], live.boot_id())
        self.assertTrue(live.boot_id())
        self.assertTrue(live.latest_session(self.into)["active"])

    def test_a_dead_writer_is_not_active_at_once(self):
        self.session(pid=dead_pid(), boot=live.boot_id())
        r = live.latest_session(self.into)
        self.assertFalse(r["active"], r)
        self.assertFalse(r["ended"])

    def test_a_live_writer_is_active(self):
        self.session(pid=live.os.getpid(), boot=live.boot_id())
        self.assertTrue(live.latest_session(self.into)["active"])

    def test_a_pid_from_another_boot_or_mac_or_an_old_file_falls_back_to_the_window(self):
        for meta in ({"pid": dead_pid(), "boot": "another-boot"}, {}, {"pid": "x", "boot": live.boot_id()},
                     {"pid": dead_pid()}):
            self.session(**meta)
            self.assertTrue(live.latest_session(self.into)["active"], meta)
            self.session(updated=time.time() - live.ACTIVE_WINDOW - 5, **meta)
            self.assertFalse(live.latest_session(self.into)["active"], meta)

    def test_show_says_stale(self):
        self.session(pid=dead_pid(), boot=live.boot_id())
        out = io.StringIO()
        with patch.object(sys, "stdout", out):
            self.assertEqual(live.main(["show", "--into", str(self.into)]), 0)
        self.assertIn("stale)", out.getvalue())

    def test_follow_rides_through_a_restart_of_the_writer(self):
        """autorecord restarts a crashed live run on the same session after 5, 15 or 45 s: the
        follower must not end it in that gap, and must print the restarted writer's lines."""
        self.session(pid=dead_pid(), boot=live.boot_id())
        out, polls = io.StringIO(), []

        def restart(_s):
            polls.append(1)
            if len(polls) == 3:  # the new writer: same session, a live pid, one more line
                m = {"started": time.time() - 60, "ended": False, "updated": time.time(),
                     "pid": live.os.getpid(), "boot": live.boot_id()}
                self.jl.write_text(json.dumps({"meta": m}) + "\n" + "".join(
                    json.dumps({"t": t, "n": n, "clock": "10:00:01", "who": "them", "text": x}) + "\n"
                    for n, (t, x) in enumerate(((1, "hi"), (90, "after restart")))))
        live.follow_stream(self.into, lambda e: True, fmt="jsonl", once=True, poll=0.01,
                           deadline=time.monotonic() + 0.5, out=out, sleep=restart)
        events = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([e.get("text") for e in events if e["event"] == "turn"], ["hi", "after restart"], events)
        self.assertNotIn("ended", [e["event"] for e in events])

    def test_follow_ends_a_session_whose_writer_is_gone(self):
        self.session(pid=dead_pid(), boot=live.boot_id(), updated=time.time() - live.WRITER_GONE_GRACE - 1)
        out = io.StringIO()
        t0 = time.monotonic()
        live.follow_stream(self.into, lambda e: True, fmt="jsonl", once=True, poll=0.01,
                           deadline=time.monotonic() + 5, out=out, sleep=lambda s: None)
        self.assertLess(time.monotonic() - t0, 4)
        events = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([e["event"] for e in events], ["turn", "ended"])
        self.assertTrue(events[-1]["stale"])
        # control: a live writer is still followed until the deadline
        self.session(pid=live.os.getpid(), boot=live.boot_id())
        out = io.StringIO()
        live.follow_stream(self.into, lambda e: True, fmt="jsonl", once=True, poll=0.01,
                           deadline=time.monotonic() + 0.3, out=out, sleep=time.sleep)
        self.assertEqual([json.loads(x)["event"] for x in out.getvalue().splitlines()], ["turn"])


if __name__ == "__main__":
    unittest.main()
