#!/usr/bin/env python3
"""call_account.py and meta.account in the live files, on made-up accounts and a synthetic Teams
store (real LevelDB bytes, written here). HOME, git config and the store all point at temp folders.

Run: uv run --with numpy python test/call_account_test.py
"""
from __future__ import annotations

import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import json
import logging
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import call_account as ca  # noqa: E402
import live  # noqa: E402
import live_voices  # noqa: E402

T1, U1, U2 = (f"00000000-0000-0000-0000-00000000000{n}" for n in (1, 2, 3))
A1, A2 = f"teams:{T1}/{U1}", f"teams:{T1}/{U2}"
TEAMS = "com.microsoft.teams2"
logging.disable(logging.WARNING)  # the reader warns about each damaged log made here


# ---- a LevelDB store with database-name keys ----

def varint(n: int) -> bytes:
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def name_key(name: str) -> bytes:
    origin = "https_teams.microsoft.com_0@1"
    return ca.DB_NAME_KEY + b"".join(varint(len(s)) + s.encode("utf-16-be") for s in (origin, name))


def log_file(rows) -> bytes:
    """rows: (name, live)"""
    batch = struct.pack("<QI", 100, len(rows))
    for name, alive in rows:
        k = name_key(name)
        batch += bytes([alive]) + varint(len(k)) + k + (varint(1) + b"\x01" if alive else b"")
    assert len(batch) < 32000
    return struct.pack("<IHB", 0, len(batch), 1) + batch


def table_file(names, per_block=99) -> bytes:
    def block(entries):
        body, restarts = b"", []
        for k, v in entries:
            restarts.append(len(body))
            body += varint(0) + varint(len(k)) + varint(len(v)) + k + v
        return body + b"".join(struct.pack("<I", r) for r in restarts) + struct.pack("<I", len(restarts))

    out, index = b"", []
    later = (b"\x00\x01\x00\x00\x05" + struct.pack("<Q", 9 << 8 | 1), b"x")
    rows = [(name_key(n) + struct.pack("<Q", 5 << 8 | 1), b"\x01") for n in sorted(names)]
    for entries in [*(rows[i:i + per_block] for i in range(0, len(rows), per_block)), [later]]:
        b = block(entries)
        index.append((entries[-1][0], varint(len(out)) + varint(len(b))))
        out += b + b"\0" * 5
    b = block(index)
    handle = varint(len(out)) + varint(len(b))
    out += b + b"\0" * 5
    return out + (varint(0) + varint(0) + handle).ljust(40, b"\0") + struct.pack("<Q", 0xdb4775248b80fb57)


def db(user, manager="conversation-manager", tenant=T1):
    return f"Teams:{manager}:react-web-client:{tenant}:{user}:en-us"


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.idb = self.d / "IndexedDB"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "XDG_"))}
        env.update(HOME=str(self.d), XDG_CONFIG_HOME=str(self.d / "cfg"), GIT_CONFIG_NOSYSTEM="1",
                   WHOSAID_TEAMS_CACHE=str(self.idb))
        p = patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def store(self, names=(), log=()):
        s = self.idb / "https_teams.microsoft.com_0.indexeddb.leveldb"
        s.mkdir(parents=True, exist_ok=True)
        if names:
            (s / "000005.ldb").write_bytes(table_file(names))
        (s / "000007.log").write_bytes(log_file(log) if log else b"")
        return s

    def setting(self, text):
        p = ca.setting_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def git(self, email):
        (self.d / ".gitconfig").write_text(f"[user]\n\temail = {email}\n")


class Forms(unittest.TestCase):
    def test_normalize(self):
        for raw, want in ((" Pat@Example.com\n", "pat@example.com"), ("+15550100", "+15550100"),
                          (A1.upper().replace("TEAMS", "teams"), A1), ("pat@localhost", None), ("pat@-x.com", None),
                          ("a..b@example.com", None), ("pat@example.com\nsam@example.com", None), ("", None),
                          ("Pat", None), ("teams:x/y", None), ("pät@example.com", None), (None, None),
                          (["pat@example.com"], None), ("a" * 10000 + "@example.com", None), ("a\ud800@example.com", None)):
            self.assertEqual(ca.normalize(raw), want, raw)

    def test_db_name(self):
        self.assertEqual(ca.from_db_name(db(U1)), ("conversation-manager", A1))
        self.assertEqual(ca.from_db_name(db(f"8:orgid:{U1}")), ("conversation-manager", A1))
        for n in ("Teams:conversation-manager", "Teams:x:y:z:w:en-us", "", None):
            self.assertIsNone(ca.from_db_name(n))


class Order(Base):
    def test_teams_then_setting_then_git(self):
        self.store([db(U1), db(U1, "replychain-manager")])
        self.setting("set@example.com\n")
        self.git("git@example.com")
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))
        self.assertEqual(ca.resolve("Microsoft Teams\n"), (A1, "teams"))
        for other in ("us.zoom.xos", ca.NO_APP, "", None):  # not a Teams recording: never the Teams account
            self.assertEqual(ca.resolve(other), ("set@example.com", "setting"))
        ca.setting_path().unlink()
        for other in ("us.zoom.xos", ca.NO_APP):
            self.assertEqual(ca.resolve(other), ("git@example.com", "git"))
        for unknown in ("", None):  # it may have been Teams
            self.assertIsNone(ca.resolve(unknown)[0])
        (self.d / ".gitconfig").unlink()
        self.assertEqual(ca.resolve(ca.NO_APP), (None, "none"))

    def only_the_setting(self, why):
        """A Teams recording with git set: no account, and the setting still counts."""
        v, step = ca.resolve(TEAMS)
        self.assertIsNone(v)
        self.assertIn(why, step)
        self.setting("set@example.com")
        self.assertEqual(ca.resolve(TEAMS), ("set@example.com", "setting"))
        ca.setting_path().unlink()

    def test_git_only_when_there_are_no_teams_files(self):
        self.git("git@example.com")
        self.assertEqual(ca.resolve(TEAMS), ("git@example.com", "git"))
        s = self.store()
        self.only_the_setting("no account")
        s = self.store([db(U1)])
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))
        good = (s / "000005.ldb").read_bytes()
        for bad in (b"not a table" * 20, good[:-9], good[60:], b""):
            (s / "000005.ldb").write_bytes(bad)
            self.only_the_setting("could not be read")
        (s / "000005.ldb").write_bytes(b"not a table" * 20)
        self.only_the_setting("changing or damaged")  # which way it failed, so it can be fixed
        (s / "000005.ldb").write_bytes(good)
        for folder in (s, self.idb):
            folder.chmod(0)  # no permission is not "no Teams"
            try:
                self.only_the_setting("could not be read")
                self.only_the_setting("macOS denied access")
            finally:
                folder.chmod(0o700)
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))

    def test_a_damaged_log_is_never_the_older_account(self):
        s = self.store([db(U1)], log=[(db(U2), 1)])
        whole = (s / "000007.log").read_bytes()
        self.assertEqual(ca.read_teams()["accounts"], [A1, A2])
        for cut in range(1, len(whole)):
            (s / "000007.log").write_bytes(whole[:cut])
            with patch.object(ca.time, "sleep"), self.assertRaises(ca.Unreadable, msg=cut):
                ca.read_teams()
        for at, b in ((6, 9), (4, 1), (7 + 12, 7)):  # record type, record length, entry tag
            (s / "000007.log").write_bytes(whole[:at] + bytes([b]) + whole[at + 1:])
            with patch.object(ca.time, "sleep"), self.assertRaises(ca.Unreadable, msg=at):
                ca.read_teams()
        self.git("git@example.com")
        self.only_the_setting("could not be read")

    def test_files_that_come_and_go_during_the_read(self):
        s = self.store([db(U1)])
        real, calls = ca._read_names, []

        def busy(times):
            def read(files):
                calls.append(1)
                got = real(files)
                if len(calls) <= times:
                    (s / f"0000{10 + len(list(s.iterdir()))}.ldb").write_bytes(table_file([db(U2)]))
                return got
            return read
        with patch.object(ca, "_read_names", busy(1)):
            self.assertEqual(ca.read_teams()["accounts"], [A1, A2])  # read again, with the new file
        calls.clear()
        with patch.object(ca, "_read_names", busy(99)), self.assertRaises(ca.Unreadable):
            ca.read_teams()

    def test_a_log_that_changes_size_during_the_read(self):
        one, two = log_file([(db(U1), 1)]), log_file([(db(U2), 1)])
        log = self.store() / "000007.log"
        real = os.fstat

        def then(data):
            def fstat(fd):
                st = real(fd)
                log.write_bytes(data)  # right after its size was taken
                return st
            return patch.object(ca.os, "fstat", fstat)
        log.write_bytes(one + two)
        self.assertEqual(sorted(ca._read_names([log])), sorted([db(U1), db(U2)]))  # control
        with then(one), self.assertRaisesRegex(ca.Unreadable, "shorter"):
            ca._read_names([log])
        log.write_bytes(one)
        with then(one + two):
            self.assertEqual(ca._read_names([log]), [db(U1)])  # as it was at the start
        self.assertEqual(len(ca._read_names([log])), 2)

    def test_a_second_account_in_a_later_block_of_the_table(self):
        s = self.store([db(U1)])
        self.assertEqual(ca.read_teams()["accounts"], [A1])
        for per_block in (1, 2):
            (s / "000005.ldb").write_bytes(table_file([db(U1, "a-manager"), db(U1), db(U2)], per_block))
            self.assertEqual(ca.read_teams()["accounts"], [A1, A2])

    def test_every_profile_and_every_store_is_read(self):
        os.environ.pop("WHOSAID_TEAMS_CACHE")
        self.git("git@example.com")
        root = self.d / "Library/Containers/com.microsoft.teams2/Data/Library/Application Support/Microsoft/MSTeams/EBWebView"
        self.assertEqual(ca.resolve(TEAMS), ("git@example.com", "git"))

        def put(profile, host, user):
            s = root / profile / "IndexedDB" / f"https_{host}_0.indexeddb.leveldb"
            s.mkdir(parents=True)
            (s / "000005.ldb").write_bytes(table_file([db(user)]))
            return s
        put("A", "teams.microsoft.com", U1)
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))
        for profile, host in (("B", "teams.microsoft.com"), ("A", "teams.live.com")):
            s = put(profile, host, U2)
            self.only_the_setting("more than one")
            (s / "000005.ldb").unlink()
            s.rmdir()
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))

    def test_several_accounts_use_the_setting_but_never_git(self):
        self.git("git@example.com")
        for names in ([db(U1), db(U2)], [db(U1), "Teams:conversation-manager:new-shape"],
                      [db(U1), db(U2, "calendar")], [db(U2, "calendar")]):  # the last two: no chats for U2
            self.store(names)
            self.only_the_setting("more than one")

    def test_the_log_is_newer_than_the_table(self):
        self.store([db(U1)], log=[(db(U1), 0), (db(U2), 1)])  # signed out, then in as someone else
        self.assertEqual(ca.resolve(TEAMS), (A2, "teams"))

    def test_the_same_ids_the_other_way_round_are_the_same_account(self):
        self.store([db(U1), db(U1, "calendar"), db(T1, "some-other-manager", tenant=U1), "Teams:short", "other"])
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))

    def test_git_is_read_outside_any_repo_and_never_noreply(self):
        repo = self.d / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "repo@example.com"], check=True)
        self.git("git@example.com")
        old = os.getcwd()
        os.chdir(repo)
        try:
            other = self.d / "other"
            other.write_text("[user]\n\temail = other@example.com\n")
            for env in ({"GIT_DIR": str(repo / ".git")}, {"GIT_CONFIG_GLOBAL": str(other)}, {"GIT_CONFIG": str(other)},
                        {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.email", "GIT_CONFIG_VALUE_0": "other@example.com"},
                        {"GIT_CONFIG_PARAMETERS": "'user.email'='other@example.com'"}):
                with patch.dict(os.environ, env):
                    self.assertEqual(ca.git_account(), "git@example.com", env)
        finally:
            os.chdir(old)
        for bad in ("1+pat@users.noreply.github.com", "noreply@example.com", "no-reply@example.com", "pat@localhost",
                    "p@no-reply.example.com", "donotreply@example.com", "do-not-reply@example.com", "no_reply@example.com",
                    "noreply+pat@example.com"):
            self.git(bad)
            self.assertIsNone(ca.git_account(), bad)
        self.git("reply@example.com")
        self.assertEqual(ca.git_account(), "reply@example.com")

    def test_a_setting_that_is_there_but_unusable_is_not_known_never_git(self):
        self.git("git@example.com")
        p = ca.setting_path()
        self.setting("")
        for raw in (b"", b"Pat Secret", b"a@example.com\nb@example.com\n", b"# mine\na@example.com\n", b"\xff\xfea",
                    b"a@example.com" + b" " * ca.SETTING_BYTES):
            p.write_bytes(raw)
            v, step = ca.resolve(ca.NO_APP)
            self.assertIsNone(v, raw[:30])
            self.assertIn("setting is not", step)
        for raw in (b"\xef\xbb\xbfSet@example.com\r\n", b"set@example.com\n\n"):
            p.write_bytes(raw)
            self.assertEqual(ca.resolve(ca.NO_APP), ("set@example.com", "setting"))
        p.unlink()
        for make in (p.mkdir, lambda: os.mkfifo(p)):  # a FIFO would block a plain open
            make()
            self.assertIsNone(ca.resolve(ca.NO_APP)[0])
            (p.rmdir if p.is_dir() else p.unlink)()
        self.setting("Pat Secret")
        r = subprocess.run([str(ROOT / "whosaid"), "live", "account", "--app", "none", "--json"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIsNone(json.loads(r.stdout)["account"])
        self.assertNotIn("Secret", r.stdout + r.stderr)


class Limits(Base):
    def gone(self, pid):
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.05)
        return False

    def test_a_stuck_teams_read_is_cut_off_and_git_is_not_used(self):
        self.git("git@example.com")
        os.mkfifo(self.store([db(U1)]) / "000009.log")  # opening it never returns
        t0 = time.monotonic()
        v, step = ca.resolve(TEAMS)
        self.assertLess(time.monotonic() - t0, 6)
        self.assertIsNone(v)
        self.assertIn("could not be read", step)
        self.assertIn("timed out", step)

    def test_a_too_big_store_says_so(self):
        self.store([db(U1)], log=[(db(U1), 1)] * 20)
        with patch.object(ca, "MAX_BYTES", 10), patch.object(ca.time, "sleep"):
            got = ca.read_teams_report()  # what the child prints
        self.assertEqual(got, {"error": "too big"})
        with patch.object(ca, "run_limited", lambda *a, **k: json.dumps(got)):
            v, why = ca.teams_account()
        self.assertIsNone(v)
        self.assertIn("could not be read: the store is too big", why)
        self.assertEqual(ca.read_teams_report()["accounts"], [A1])  # control

    def test_the_cli_json_says_why(self):
        s = self.store([db(U1)])
        s.chmod(0)
        try:
            r = subprocess.run([str(ROOT / "whosaid"), "live", "account", "--json"], capture_output=True, text=True)
        finally:
            s.chmod(0o700)
        self.assertEqual(r.returncode, 1)
        got = json.loads(r.stdout)
        self.assertIsNone(got["account"])
        self.assertIn("macOS denied access", got["from"])

    def test_a_stuck_git_is_cut_off_with_everything_it_started(self):
        fake = self.d / "bin" / "git"
        fake.parent.mkdir()
        fake.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > '{self.d}/pid'\nwait\n")
        fake.chmod(0o755)
        t0 = time.monotonic()
        with patch.dict(os.environ, {"PATH": f"{fake.parent}:{os.environ['PATH']}"}), patch.object(ca, "GIT_SECONDS", 2.0):
            self.assertIsNone(ca.git_account())
        self.assertLess(time.monotonic() - t0, 5)
        self.assertTrue(self.gone(int((self.d / "pid").read_text())))
        self.assertLessEqual(ca.GIT_SECONDS, 1.0)

    def test_a_child_that_cannot_be_killed_does_not_hold_up_the_call(self):
        t0 = time.monotonic()
        with patch.object(ca.os, "killpg"):
            self.assertIsNone(ca.run_limited(["sleep", "8"], 0.3))
            self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(ca.run_limited([sys.executable, "-c", "print('ok')"], 10), "ok\n")  # control

    def test_a_step_never_reads_the_callers_stdin(self):
        r, w = os.pipe()
        os.write(w, b"typed")
        saved = os.dup(0)
        os.dup2(r, 0)
        try:
            self.assertEqual(ca.run_limited(["head", "-c", "5"], 10), "")
        finally:
            os.dup2(saved, 0)
            for fd in (r, w, saved):
                os.close(fd)

    def test_nothing_is_written_and_a_big_store_is_not_read(self):
        s = self.store([db(U1)], log=[(db(U1), 1)] * 20)  # the log is bigger than the table
        tmp = self.d / "tmp"
        tmp.mkdir()
        tmp.chmod(0o500)  # a copy made here would fail
        before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in s.iterdir()}
        with patch.dict(os.environ, {"TMPDIR": str(tmp)}):
            self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))
        self.assertEqual(before, {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in s.iterdir()})
        self.assertLessEqual(ca.MAX_BYTES, 64 << 20)
        log = (s / "000007.log").stat().st_size
        for limit in (log - 1, log + 10):  # the log alone is too big, then the table's blocks on top of it
            with patch.object(ca, "MAX_BYTES", limit), patch.object(ca.time, "sleep"), self.assertRaises(ca.Unreadable):
                ca.read_teams()
        self.assertEqual(ca.read_teams()["accounts"], [A1])

    def test_for_capture_never_raises_and_never_logs_the_value(self):
        lines = []
        self.git("git@example.com")
        self.assertIsNone(ca.for_capture(self.d / "gone", lines.append))  # app.id is gone: it may have been Teams
        self.assertEqual(ca.for_capture(self.d / "gone", lines.append, browser=True), "git@example.com")
        with patch.object(ca, "resolve", side_effect=RuntimeError("git@example.com")):
            self.assertIsNone(ca.for_capture(self.d, lines.append))
        self.assertEqual(len(lines), 3)
        self.assertNotIn("example.com", " ".join(lines))


class LiveFile(Base):
    """Through `whosaid live run --capture`, with a stand-in transcriber."""

    def run_live(self, app, name="whosaid-record-app.X", during=None):
        cap, into = self.d / name, self.d / f"rec-{name}"
        cap.mkdir(exist_ok=True)
        fmt = struct.pack("<HHIIHH", 1, 1, live.RATE, live.RATE * 2, 2, 16)
        wav = b"RIFF\0\0\0\0WAVEfmt " + struct.pack("<I", 16) + fmt + b"data\0\0\0\0"
        for leg in ("mic.wav", "app.wav"):
            (cap / leg).write_bytes(wav + struct.pack("<h", 8000) * live.RATE * 2)
        if app:
            (cap / ca.APP_ID_FILE).write_text(app + "\n")
        metas, real, follow = [], live.write_session, live.follow

        def spy(md, jl, *a, **k):
            real(md, jl, *a, **k)
            metas.append(live.read_entries(jl)[0])
            if during:
                during()
        with patch.object(live, "make_transcriber", lambda a: lambda s: [{"start": 0.1, "text": "hi", "no_speech_prob": 0}]), \
                patch.object(live, "write_session", spy), patch.object(live_voices, "load", lambda log: None), \
                patch.object(live, "follow", lambda *a, **k: follow(*a, poll_seconds=0.05, ended_after=0.3, **k)):
            self.assertEqual(live.main(["run", "--capture", str(cap), "--into", str(into)]), 0)
        self.assertGreaterEqual(len(metas), 2)
        self.assertTrue(metas[-1]["ended"])
        return metas

    def test_from_the_first_write_and_unchanged_when_the_mac_changes(self):
        self.store([db(U1)])
        metas = self.run_live(TEAMS, during=lambda: self.store([db(U2)]))
        self.assertEqual([m.get("account") for m in metas], [A1] * len(metas))
        # live restarted on the same capture: the file's value stays, although Teams now says U2
        self.assertEqual(ca.resolve(TEAMS)[0], A2)
        self.assertEqual({m.get("account") for m in self.run_live(TEAMS)}, {A1})

    def test_not_teams_and_not_known(self):
        self.store([db(U1)])
        self.assertTrue(all("account" not in m for m in self.run_live("us.zoom.xos", "whosaid-record-app.Z")))
        self.git("git@example.com")
        # a restart: the file says "not known", and that stays
        self.assertTrue(all("account" not in m for m in self.run_live("us.zoom.xos", "whosaid-record-app.Z")))
        self.assertEqual({m.get("account") for m in self.run_live("us.zoom.xos", "whosaid-record-app.Y")}, {"git@example.com"})
        self.assertTrue(all("account" not in m for m in self.run_live(None, "whosaid-record-app.N")))

    def test_a_lookup_that_failed_at_the_start_is_tried_again_during_the_call(self):
        """The first lookup runs while the call is starting (Teams busy, the Mac loaded): a miss
        there is tried again on a later write, and the account is in the file from then on."""
        self.store([db(U1)])
        real, calls = ca.for_capture, []

        def flaky(c, *a, **k):
            calls.append(1)
            return None if len(calls) == 1 else real(c, *a, **k)
        with patch.object(ca, "for_capture", flaky), patch.object(live, "ACCOUNT_RETRY_SECONDS", 0):
            metas = self.run_live(TEAMS, during=lambda: time.sleep(0.05))
        self.assertIsNone(metas[0].get("account"))
        self.assertEqual(metas[-1].get("account"), A1)
        self.assertLessEqual(len(calls), 1 + live.ACCOUNT_TRIES)
        # once known it stays, and a restart keeps what the file says
        self.assertEqual({m.get("account") for m in self.run_live(TEAMS)}, {A1})

    def test_retries_are_bounded(self):
        calls = []
        with patch.object(live, "ACCOUNT_RETRY_SECONDS", 0):
            self.run_live("us.zoom.xos", "whosaid-record-app.R", during=lambda: time.sleep(0.05))
            cap = self.d / "whosaid-record-app.Q"
            cap.mkdir()
            fmt = struct.pack("<HHIIHH", 1, 1, live.RATE, live.RATE * 2, 2, 16)
            wav = b"RIFF\0\0\0\0WAVEfmt " + struct.pack("<I", 16) + fmt + b"data\0\0\0\0"
            for leg in ("mic.wav", "app.wav"):
                (cap / leg).write_bytes(wav + struct.pack("<h", 8000) * live.RATE * 10)
            live.follow(cap, self.d / "rec-q", lambda s: [{"start": 0.1, "text": "hi", "no_speech_prob": 0}],
                        chunk_seconds=1, poll_seconds=0.01, ended_after=0.3, account=lambda c: calls.append(1))
        self.assertEqual(len(calls), 1 + live.ACCOUNT_TRIES)

    def test_a_value_already_in_the_file_is_checked(self):
        jl = self.d / "x.jsonl"
        for value, want in ((A1, {"account": A1}), (["x"], {}), ("x" * 10000, {}), ("a\u0007@example.com", {})):
            jl.write_text(json.dumps({"meta": {"started": 1, "account": value}}) + "\n")
            self.assertEqual(live.session_account(jl, self.d, lambda c: A2), want)

    def test_a_browser_recording_carries_the_account(self):
        cap = self.d / "whosaid-browser-x"
        cap.mkdir()
        (cap / live.BROWSER_WEBM).write_bytes(b"x")
        seen = {}
        with patch.object(live, "follow_browser", lambda c, *a, **k: seen.update(v=k["account"](c))), \
                patch.object(live, "make_transcriber", lambda a: None), patch.object(live_voices, "load", lambda log: None):
            self.git("git@example.com")
            live.main(["run", "--capture", str(cap), "--into", str(self.d / "rec")])
        self.assertEqual(seen, {"v": "git@example.com"})

    def test_the_audio_is_held_open_before_the_lookup(self):
        cap = self.d / "whosaid-record-app.E"
        cap.mkdir()
        fmt = struct.pack("<HHIIHH", 1, 1, live.RATE, live.RATE * 2, 2, 16)
        wav = b"RIFF\0\0\0\0WAVEfmt " + struct.pack("<I", 16) + fmt + b"data\0\0\0\0"
        for leg in ("mic.wav", "app.wav"):
            (cap / leg).write_bytes(wav + struct.pack("<h", 8000) * live.RATE * 2)

        def slow_lookup(c):  # a short call: the recorder is done and gone before the answer
            for leg in ("mic.wav", "app.wav"):
                (c / leg).unlink()
        md = live.follow(cap, self.d / "rec", lambda s: [{"start": 0.1, "text": "hi there", "no_speech_prob": 0}],
                         poll_seconds=0.05, ended_after=0.3, account=slow_lookup)
        self.assertIn("hi there", md.read_text())


if __name__ == "__main__":
    unittest.main()
