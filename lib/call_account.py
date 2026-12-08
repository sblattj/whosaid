#!/usr/bin/env python3
"""
call_account.py: which account a recorded call belongs to (`meta.account` in a live call file).

The account signed in where the call was recorded, as an email address, an E.164 number or
teams:<tenant uuid>/<user uuid>. Never taken from a participant, a title or the transcript.
In this order, the first that gives one:

  teams    only for a recording of the Teams desktop app: the account in the names of the
           app's chat databases on disk. Names only, from a copy; the app is never contacted.
  setting  one line in ${XDG_CONFIG_HOME:-~/.config}/whosaid/account
  git      git's user.email, read outside any repository; never a noreply address. Skipped
           when Teams holds several accounts: it would be a guess.

Nothing usable: None, and the call file has no account. Every step has a time limit and every
failure means "not known". Values are never logged. Stdlib only.

  whosaid live account [--app A] [--json]   what this Mac would use, and from which step
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

_LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(_LIB))

APP_ID_FILE = "app.id"   # `record --app A` writes A here, in its temp capture folder
TEAMS_APPS = frozenset({"com.microsoft.teams2", "microsoft teams"})
TEAMS_SECONDS = 3.0
GIT_SECONDS = 1.0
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
    return "noreply" in domain.split(".") or local.split("+")[-1] in ("noreply", "no-reply")


def from_db_name(name: str) -> tuple[str, str] | None:
    """(database, teams:<tenant>/<user>) from Teams:<database>:<client>:<tenant>:<user>:<locale>."""
    m = _DB_NAME.fullmatch(name or "")
    return (m.group(1), f"teams:{m.group(2)}/{m.group(3)}".lower()) if m else None


# ---- teams: names of the app's databases --------------------------------------------------

def db_names(leveldb: Path) -> list[str]:
    """The live database names of one IndexedDB store, from a copy. Reads only the blocks that
    hold them (they sort first in every table), so a big store takes a fraction of a second."""
    sys.path.insert(0, str(_LIB / "vendor"))
    from ccl_chromium_reader.storage_formats import ccl_leveldb as ldb  # vendored, MIT
    newest: dict[bytes, tuple[int, bool]] = {}

    def see(r) -> None:
        k = r.user_key
        if k.startswith(DB_NAME_KEY) and (k not in newest or r.seq > newest[k][0]):
            newest[k] = (r.seq, r.state == ldb.KeyState.Live)

    tmp = Path(tempfile.mkdtemp(prefix="whosaid-account-"))
    try:
        snap = tmp / "db"
        shutil.copytree(leveldb, snap, ignore=shutil.ignore_patterns("LOCK"))
        for f in sorted(snap.iterdir()):
            if f.suffix in (".ldb", ".sst"):
                t = ldb.LdbFile(f)
                try:
                    for last_key, handle in t._index:
                        for e in t._read_block(handle):
                            see(ldb.Record.ldb_record(e.key, e.value, f, 0, False))
                        if last_key[:4] != DB_NAME_KEY[:4]:
                            break
                finally:
                    t.close()
            elif f.suffix == ".log":
                t = ldb.LogFile(f)
                try:
                    for r in t:
                        see(r)
                finally:
                    t.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    names = []
    for key, (_, alive) in newest.items():
        if alive:
            with io.BytesIO(key[len(DB_NAME_KEY):]) as b:
                b.read(ldb.read_le_varint(b) * 2)  # the origin
                names.append(b.read(ldb.read_le_varint(b) * 2).decode("utf-16-be"))
    return names


def teams_stores() -> list[Path]:
    """Every Teams store of the desktop app (one per app profile), or the one WHOSAID_TEAMS_CACHE names."""
    import teams_cache as tc
    d = tc.cache_dir()
    if os.environ.get("WHOSAID_TEAMS_CACHE"):
        return [p for p in (tc._leveldb(d),) if p.is_dir()]
    return sorted(p for p in d.parent.parent.glob("*/IndexedDB/https_teams.*.indexeddb.leveldb") if p.is_dir())


def read_teams() -> dict:
    """{"accounts": [...], "unknown": bool}: unknown is a chat database whose name has another shape."""
    accounts, unknown = set(), False
    for store in teams_stores():
        for name in db_names(store):
            parts = name.split(":")
            if parts[0] != "Teams" or len(parts) < 2 or parts[1] not in CHAT_DBS:
                continue
            got = from_db_name(name)
            if got:
                accounts.add(got[1])
            else:
                unknown = True
    return {"accounts": sorted(accounts), "unknown": unknown}


# ---- time limits -------------------------------------------------------------------------

def run_limited(argv: list[str], seconds: float, env: dict | None = None, cwd: str | None = None) -> str | None:
    """stdout of argv, or None on any failure or after `seconds`. The wait is on a daemon thread,
    so even a child stuck in a system call (a privacy prompt) cannot hold up the caller. The child's
    temp folder is ours, so a copy it was making is removed when it is killed."""
    box: dict = {}

    def work() -> None:
        try:
            tmp = tempfile.mkdtemp(prefix="whosaid-account-")
            try:
                r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=seconds, cwd=cwd,
                                   env={**(os.environ if env is None else env), "TMPDIR": tmp})
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            if r.returncode == 0:
                box["out"] = r.stdout.decode("utf-8")
        except Exception:  # noqa: BLE001  not known
            pass

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(seconds + 0.5)
    return box.get("out")


# ---- the steps ---------------------------------------------------------------------------

def teams_account() -> tuple[str | None, bool]:
    """(account, ambiguous): the one account the Teams app holds."""
    out = run_limited([sys.executable, str(_LIB / "call_account.py"), "--read-teams"], TEAMS_SECONDS)
    try:
        got = json.loads(out or "{}")
        accounts, unknown = got["accounts"], got["unknown"]
    except (ValueError, KeyError, TypeError):
        return None, False
    if len(accounts) == 1 and not unknown:
        return normalize(accounts[0]), False
    return None, bool(accounts or unknown)


def setting_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "whosaid" / "account"


def setting_account() -> str | None:
    try:
        p = setting_path()
        if not p.is_file():
            return None
        v = normalize(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        v = None
    if v is None:
        print("whosaid: the account setting is not an email, a +number or teams:<tenant>/<user>; ignored",
              file=sys.stderr)
    return v


def git_account() -> str | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    v = normalize(run_limited(["git", "config", "--get", "user.email"], GIT_SECONDS, env=env, cwd="/"))
    return v if v and "@" in v and not is_noreply(v) else None


def is_teams(app: str | None) -> bool:
    return (app or "").strip().lower() in TEAMS_APPS


def resolve(app: str | None) -> tuple[str | None, str]:
    """(account, the step it came from) for a recording of `app` (None: not an app recording)."""
    ambiguous = False
    if is_teams(app):
        v, ambiguous = teams_account()
        if v:
            return v, "teams"
    v = setting_account()
    if v:
        return v, "setting"
    if ambiguous:
        return None, "none (Teams holds more than one account and there is no setting)"
    v = git_account()
    return (v, "git") if v else (None, "none")


def for_capture(capture: Path, log=lambda _m: None) -> str | None:
    """The account for one recorder capture folder. Never raises."""
    try:
        try:
            app = (capture / APP_ID_FILE).read_text(encoding="utf-8")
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
        print(json.dumps(read_teams()))
        return 0
    v, step = resolve(a.app)
    if a.json:
        print(json.dumps({"account": v, "from": step}))
    else:
        print(f"{v or 'not known'}  (from: {step})")
    return 0 if v else 1


if __name__ == "__main__":
    sys.exit(main())
