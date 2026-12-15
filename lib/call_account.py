#!/usr/bin/env python3
"""
call_account.py: which account a recorded call belongs to (`meta.account` in a live call file).

The account signed in where the call was recorded, as an email address, an E.164 number or
teams:<tenant uuid>/<user uuid>. Never taken from a participant, a title or the transcript.
In this order, the first that gives one:

  teams    only for a recording of the Teams desktop app: the account in the names of the
           app's chat databases on disk. Read in place, into memory; nothing is copied or
           written, and the app is never contacted.
  setting  one line in ${XDG_CONFIG_HOME:-~/.config}/whosaid/account
  git      git's user.email, read outside any repository; never a noreply address. Only when
           nothing points to another account: not a Teams recording, or no Teams files at all.
           Teams files that can't be read or hold several accounts, an unusable setting, or a
           recording that doesn't say which app it is of: git would be a guess, so it is skipped.

Nothing usable: None, and the call file has no account, which is better than a wrong one.
Values are never logged. Stdlib only.

  whosaid live account [--app A] [--json]   what this Mac would use, and from which step
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

_LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(_LIB))

APP_ID_FILE = "app.id"   # record_app.swift writes the app's bundle id here when capture starts
NO_APP = "none"          # a recording that is not of an app (record --browser)
TEAMS_APPS = frozenset({"com.microsoft.teams2", "microsoft teams"})
TEAMS_SECONDS = 3.0
GIT_SECONDS = 1.0
MAX_BYTES = 64 << 20      # read from one Teams store; a store that needs more is not readable
SETTING_BYTES = 4096
CHAT_DBS = frozenset({"conversation-manager", "replychain-manager"})
DB_NAME_KEY = b"\x00\x00\x00\x00\xc9"  # IndexedDB global metadata: one key per database name
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_TEAMS = re.compile(f"teams:{_UUID}/{_UUID}")
_PHONE = re.compile(r"\+[1-9][0-9]{1,14}")
_EMAIL = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9.-]+")
_DB_NAME = re.compile(rf"Teams:([^:]+):[^:]+:({_UUID}):(?:8:orgid:)?({_UUID}):[^:]*", re.IGNORECASE)


# ---- the three forms -------------------------------------------------------------------

def normalize(value: object) -> str | None:
    """The account in its canonical form, or None when it is not one of the three."""
    if not isinstance(value, str) or not value.isascii():
        return None
    v = value.strip().lower()
    if _PHONE.fullmatch(v) or _TEAMS.fullmatch(v):
        return v
    if len(v) > 254 or not _EMAIL.fullmatch(v):
        return None
    local, domain = v.split("@")
    labels = domain.split(".")
    if len(labels) < 2 or not all(local.split(".")) or any(
            not x or x.startswith("-") or x.endswith("-") for x in labels):
        return None
    return v


def is_noreply(email: str) -> bool:
    local, _, domain = email.lower().partition("@")
    return any(re.sub(r"[-_.]", "", x) in ("noreply", "donotreply") for x in (*local.split("+"), *domain.split(".")))


def from_db_name(name: str) -> tuple[str, str] | None:
    """(database, teams:<tenant>/<user>) from Teams:<database>:<client>:<tenant>:<user>:<locale>."""
    m = _DB_NAME.fullmatch(name or "")
    return (m.group(1), f"teams:{m.group(2)}/{m.group(3)}".lower()) if m else None


# ---- teams: names of the app's databases --------------------------------------------------

class Unreadable(Exception):
    """A Teams store is there, but what it says can't be trusted."""


def _ls(d: Path) -> list[Path]:
    """What is in a folder; [] only when it is not there. No permission is an error, not "nothing"."""
    try:
        with os.scandir(d) as it:
            return sorted(Path(e.path) for e in it)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _read_names(files: list[Path]) -> list[str]:
    sys.path.insert(0, str(_LIB / "vendor"))
    from ccl_chromium_reader.storage_formats import ccl_leveldb as ldb  # vendored, MIT
    newest: dict[bytes, tuple[int, bool]] = {}
    left = MAX_BYTES

    def spend(n: int) -> None:
        nonlocal left
        left -= n
        if left < 0:
            raise Unreadable("too big")

    class Table(ldb.LdbFile):
        def _read_block(self, handle):
            spend(handle.length)
            return super()._read_block(handle)

    class Log(ldb.LogFile):
        def _get_raw_blocks(self):
            size = os.fstat(self._f.fileno()).st_size  # Teams may be appending: stop where it is now
            spend(size)
            self._f.seek(0)
            block = b""
            while size > 0 and (block := self._f.read(min(size, self.LOG_BLOCK_SIZE))):
                size -= len(block)
                yield block
            if size:
                raise Unreadable("log got shorter")
            if 0 < len(block) < self.LOG_BLOCK_SIZE:  # a record header cut short reads as padding
                pos = 0
                while len(block) - pos >= self.LOG_ENTRY_HEADER_SIZE:
                    pos += self.LOG_ENTRY_HEADER_SIZE + struct.unpack_from("<H", block, pos + 4)[0]
                if pos < len(block):
                    raise Unreadable("log cut short")

    def see(r) -> None:
        k = r.user_key
        if k.startswith(DB_NAME_KEY) and (k not in newest or r.seq > newest[k][0]):
            newest[k] = (r.seq, r.state == ldb.KeyState.Live)

    for f in files:
        if f.suffix == ".log":
            t = Log(f)
            for r in t:
                see(r)
            if t.damage:
                raise Unreadable("damaged log")
        else:
            t = Table(f)
            for last_key, handle in t._index:  # the names sort first: only their blocks are read
                for e in t._read_block(handle):
                    see(ldb.Record.ldb_record(e.key, e.value, f, 0, False))
                if last_key[:4] != DB_NAME_KEY[:4]:
                    break
        t.close()
    names = []
    for key, (_, alive) in newest.items():
        if alive:
            with io.BytesIO(key[len(DB_NAME_KEY):]) as b:
                b.read(ldb.read_le_varint(b) * 2)  # the origin
                names.append(b.read(ldb.read_le_varint(b) * 2).decode("utf-16-be"))
    return names


def db_names(leveldb: Path) -> list[str]:
    """The live database names of one IndexedDB store, read in place. Teams may be writing to it:
    a read that found damage, or during which files came or went, is tried again, then Unreadable."""
    def files() -> list[Path]:
        return [f for f in _ls(leveldb) if f.suffix in (".ldb", ".sst", ".log")]

    why = "changing or damaged"
    for attempt in range(3):
        if attempt:
            time.sleep(0.1)
        try:
            before = files()
            names = _read_names(before)
            if files() == before:
                return names
        except PermissionError:
            raise
        except Unreadable as err:
            why = "too big" if str(err) == "too big" else why
        except Exception:  # noqa: BLE001  whatever a half-written file makes the reader do
            pass
    raise Unreadable(why)


def teams_stores() -> list[Path]:
    """Every Teams store of the desktop app (one per app profile), or the one WHOSAID_TEAMS_CACHE names."""
    import teams_cache as tc
    d = tc.cache_dir()
    if os.environ.get("WHOSAID_TEAMS_CACHE"):
        one = tc._leveldb(d)
        return [p for p in _ls(one.parent) if p == one]
    return [s for profile in _ls(d.parent.parent) for s in _ls(profile / "IndexedDB")
            if s.name.startswith("https_teams.") and s.name.endswith(".indexeddb.leveldb")]


def read_teams() -> dict:
    """{"stores": n, "accounts": [...], "unknown": bool}. accounts: from the chat databases.
    unknown: a chat database whose name has another shape, or another database of an account
    that has no chats here. Some databases name the user first and the tenant second, so the same
    two ids the other way round are the same account."""
    stores = teams_stores()
    accounts, others, unknown = set(), set(), False
    for store in stores:
        for name in db_names(store):
            parts = name.split(":")
            if parts[0] != "Teams" or len(parts) < 2:
                continue
            got = from_db_name(name)
            if parts[1] not in CHAT_DBS:
                if got:
                    others.add(got[1])
            elif got:
                accounts.add(got[1])
            else:
                unknown = True

    def ids(account: str) -> frozenset:
        return frozenset(account.removeprefix("teams:").split("/"))
    if {ids(a) for a in others} - {ids(a) for a in accounts}:
        unknown = True
    return {"stores": len(stores), "accounts": sorted(accounts), "unknown": unknown}


# ---- time limits -------------------------------------------------------------------------

def run_limited(argv: list[str], seconds: float, env: dict | None = None, cwd: str | None = None) -> str | None:
    """stdout of argv, or None on any failure or after `seconds`, when it and everything it started
    are killed. The wait is on a daemon thread, so even a child stuck in a system call (a privacy
    prompt) cannot hold up the caller."""
    box: dict = {}

    def work() -> None:
        try:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, cwd=cwd, env=env, start_new_session=True)
            try:
                out, _ = p.communicate(timeout=seconds)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                p.stdout.close()
                return
            if p.returncode == 0:
                box["out"] = out.decode("utf-8")
        except Exception:  # noqa: BLE001  not known
            pass

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(seconds + 0.5)
    return box.get("out")


# ---- the steps ---------------------------------------------------------------------------

UNREAD = "the Teams app's files could not be read"
UNREAD_WHY = {
    "denied": "macOS denied access; allow the app running whosaid to access data from other apps "
              "(System Settings > Privacy & Security > App Management or Full Disk Access)",
    "too big": "the store is too big to read in place",
    "changing or damaged": "the files were changing or damaged on every try; try again",
}


def read_teams_report() -> dict:
    """read_teams(), or {"error": why} for a store that could not be read: never raises."""
    try:
        return read_teams()
    except PermissionError:
        return {"error": "denied"}
    except Unreadable as err:
        return {"error": str(err) if str(err) in UNREAD_WHY else "changing or damaged"}
    except Exception:  # noqa: BLE001  the caller says it could not be read
        return {"error": "changing or damaged"}


def teams_account() -> tuple[str | None, str]:
    """(account, "") for the one account the Teams app holds; (None, "") when there are no Teams files
    on this Mac; else (None, why not)."""
    out = run_limited([sys.executable, str(_LIB / "call_account.py"), "--read-teams"], TEAMS_SECONDS)
    if out is None:
        return None, (f"{UNREAD}: timed out after {TEAMS_SECONDS:g}s; a macOS privacy prompt may be waiting "
                      "for the app running whosaid")
    try:
        got = json.loads(out)
        if "error" in got:
            return None, f"{UNREAD}: {UNREAD_WHY.get(got['error'], UNREAD_WHY['changing or damaged'])}"
        stores, accounts, unknown = got["stores"], got["accounts"], got["unknown"]
    except (ValueError, KeyError, TypeError):
        return None, UNREAD
    if len(accounts) == 1 and not unknown:
        return normalize(accounts[0]), ""
    if accounts or unknown:
        return None, "Teams may hold more than one account"
    return None, "no account in the Teams app's files" if stores else ""


def setting_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "whosaid" / "account"


def setting_account() -> tuple[str | None, str]:
    """(account, "") from the setting, (None, "") when there is none, else (None, why not)."""
    v = None
    try:
        p = setting_path()
        if stat.S_ISREG(p.stat().st_mode):
            with open(p, "rb") as f:
                raw = f.read(SETTING_BYTES + 1)
            if len(raw) <= SETTING_BYTES:
                v = normalize(raw.decode("utf-8-sig"))
    except (FileNotFoundError, NotADirectoryError):
        return None, ""
    except (OSError, ValueError):
        pass
    return v, "" if v else "the account setting is not one email, +number or teams:<tenant>/<user>"


def git_account() -> str | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    v = normalize(run_limited(["git", "config", "--get", "user.email"], GIT_SECONDS, env=env, cwd="/"))
    return v if v and "@" in v and not is_noreply(v) else None


def resolve(app: str | None) -> tuple[str | None, str]:
    """(account, the step it came from) for a recording of `app`: a bundle id or name, NO_APP for a
    browser recording, or None when it isn't known which app was recorded."""
    app = (app or "").strip().lower()
    why = "" if app else "not known which app was recorded"
    if app in TEAMS_APPS:
        v, why = teams_account()
        if v:
            return v, "teams"
    v, bad = setting_account()
    if v:
        return v, "setting"
    if why or bad:  # some account is meant, and git's may be another one
        return None, f"none ({'; '.join(x for x in (why, bad) if x)})"
    v = git_account()
    return (v, "git") if v else (None, "none")


def for_capture(capture: Path, log=lambda _m: None, browser: bool = False) -> str | None:
    """The account for one recorder capture folder. Never raises."""
    try:
        app = NO_APP
        if not browser:
            try:
                with open(capture / APP_ID_FILE, "rb") as f:
                    app = f.read(1024).decode("utf-8")
            except (OSError, ValueError):
                app = None
        v, step = resolve(app)
        log(f"call account: {step}")
        return v
    except Exception as err:  # noqa: BLE001  the transcript is what matters
        log(f"call account: not known ({type(err).__name__})")
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="whosaid live account",
                                 description="Print the account a call recorded on this Mac would get. Read-only.")
    ap.add_argument("--app", default="com.microsoft.teams2",
                    help="the recorded app (default com.microsoft.teams2); 'none' for a browser recording")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--read-teams", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.read_teams:
        signal.alarm(int(TEAMS_SECONDS) + 2)  # ends on its own when the caller is gone
        print(json.dumps(read_teams_report()))
        return 0
    v, step = resolve(a.app)
    if a.json:
        print(json.dumps({"account": v, "from": step}))
    else:
        print(f"{v or 'not known'}  (from: {step})")
    return 0 if v else 1


if __name__ == "__main__":
    sys.exit(main())
