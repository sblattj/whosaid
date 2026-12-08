#!/usr/bin/env python3
"""call_account.py and meta.account in the live files, on made-up accounts and a synthetic Teams
store (real LevelDB bytes, written here). HOME, git config and the store all point at temp folders.

Run: uv run --with numpy python test/call_account_test.py
"""
from __future__ import annotations

import json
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


def table_file(names) -> bytes:
    def block(entries):
        body, restarts = b"", []
        for k, v in entries:
            restarts.append(len(body))
            body += varint(0) + varint(len(k)) + varint(len(v)) + k + v
        return body + b"".join(struct.pack("<I", r) for r in restarts) + struct.pack("<I", len(restarts))

    out, index = b"", []
    later = (b"\x00\x01\x00\x00\x05" + struct.pack("<Q", 9 << 8 | 1), b"x")
    for entries in ([(name_key(n) + struct.pack("<Q", 5 << 8 | 1), b"\x01") for n in sorted(names)], [later]):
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
                          ("Pat", None), ("teams:x/y", None), ("pät@example.com", None), (None, None)):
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
        for other in ("us.zoom.xos", "", None):  # not a Teams recording: never the Teams account
            self.assertEqual(ca.resolve(other), ("set@example.com", "setting"))
        ca.setting_path().unlink()
        self.assertEqual(ca.resolve(None), ("git@example.com", "git"))
        (self.d / ".gitconfig").unlink()
        self.assertEqual(ca.resolve(None), (None, "none"))

    def test_unreadable_store_goes_on_to_setting_and_git(self):
        s = self.store([db(U1)])
        self.git("git@example.com")
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))
        (s / "000005.ldb").write_bytes(b"not a table" * 20)
        self.assertEqual(ca.resolve(TEAMS), ("git@example.com", "git"))
        self.setting("set@example.com")
        self.assertEqual(ca.resolve(TEAMS), ("set@example.com", "setting"))

    def test_several_accounts_use_the_setting_but_never_git(self):
        self.git("git@example.com")
        for names in ([db(U1), db(U2)], [db(U1), "Teams:conversation-manager:new-shape"]):
            self.store(names)
            v, step = ca.resolve(TEAMS)
            self.assertIsNone(v)
            self.assertIn("more than one", step)
            self.setting("set@example.com")
            self.assertEqual(ca.resolve(TEAMS), ("set@example.com", "setting"))
            ca.setting_path().unlink()

    def test_the_log_is_newer_than_the_table(self):
        self.store([db(U1)], log=[(db(U1), 0), (db(U2), 1)])  # signed out, then in as someone else
        self.assertEqual(ca.resolve(TEAMS), (A2, "teams"))

    def test_other_databases_do_not_count(self):
        self.store([db(U1), db(T1, "some-other-manager", tenant=U1)])
        self.assertEqual(ca.resolve(TEAMS), (A1, "teams"))

    def test_git_is_read_outside_any_repo_and_never_noreply(self):
        repo = self.d / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "repo@example.com"], check=True)
        self.git("git@example.com")
        old = os.getcwd()
        os.chdir(repo)
        try:
            with patch.dict(os.environ, {"GIT_DIR": str(repo / ".git")}):
                self.assertEqual(ca.git_account(), "git@example.com")
        finally:
            os.chdir(old)
        for bad in ("1+pat@users.noreply.github.com", "noreply@example.com", "no-reply@example.com", "pat@localhost"):
            self.git(bad)
            self.assertIsNone(ca.git_account(), bad)

    def test_bad_setting_is_skipped_and_not_shown(self):
        self.setting("Pat Secret")
        self.git("git@example.com")
        r = subprocess.run([str(ROOT / "whosaid"), "live", "account", "--app", "none", "--json"],
                           capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout), {"account": "git@example.com", "from": "git"})
        self.assertIn("setting is not", r.stderr)
        self.assertNotIn("Secret", r.stderr)


class Limits(Base):
    def test_a_stuck_step_is_cut_off_and_its_temp_folder_removed(self):
        mark = self.d / "where"
        code = ("import os,time,pathlib; t=os.environ['TMPDIR']; pathlib.Path(t,'copy').write_text('x');"
                f"pathlib.Path({str(mark)!r}).write_text(t); time.sleep(60)")
        t0 = time.monotonic()
        self.assertIsNone(ca.run_limited([sys.executable, "-c", code], 1.0))
        self.assertLess(time.monotonic() - t0, 3)
        self.assertFalse(Path(mark.read_text()).exists())
        self.assertEqual(ca.run_limited([sys.executable, "-c", "print('ok')"], 10), "ok\n")  # control

    def test_for_capture_never_raises_and_never_logs_the_value(self):
        lines = []
        self.git("git@example.com")
        self.assertEqual(ca.for_capture(self.d / "gone", lines.append), "git@example.com")
        with patch.object(ca, "resolve", side_effect=RuntimeError("git@example.com")):
            self.assertIsNone(ca.for_capture(self.d, lines.append))
        self.assertEqual(len(lines), 2)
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
        self.assertEqual({m.get("account") for m in self.run_live(None, "whosaid-record-app.N")}, {"git@example.com"})


if __name__ == "__main__":
    unittest.main()
