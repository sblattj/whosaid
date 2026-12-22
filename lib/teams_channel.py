#!/usr/bin/env python3
"""Read-only: the newest message of one Teams channel, or of one thread in it, from the desktop app's offline
cache (#317). Ids, times and hashes only: never text, names or authors.

  whosaid teams channel-newest --channel ID [--root ID] [--max-age SECONDS] [--json]
  whosaid teams target-kind --id ID [--json]

An answer that can't be given is state "unknown" with a reason and exit 4, never an empty list: a cache that is
missing, old, or doesn't hold the channel or thread says nothing about new messages. This module knows nothing
of drafts or sending.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import teams_cache as tc  # noqa: E402

CHANNEL_ID = re.compile(r"^19:[^\s@;]+@thread\.tacv2$")
EITHER_ID = re.compile(r"^19:[^\s@;]+@thread\.skype$")  # old channels and old group chats share this form
CHAT_ID = re.compile(r"^(?:19:[^\s@;]+@(?:thread\.v2|unq\.gbl\.spaces)|48:notes)$")
MESSAGE_ID = re.compile(r"^[1-9][0-9]{0,15}$")
MAX_AGE = 900  # seconds since Teams last wrote its cache
LIMIT = 50
EXIT_UNKNOWN = 4
# not messages: joins, leaves, renames, call events. Any other type counts, one this list doesn't know included
NOT_MESSAGES = ("ThreadActivity/", "Event/", "Control/")
# Where a record may name its thread's root. Unverified against a live channel: a record that names none, or
# names two different roots, has no known thread (rootId null), and a thread read then says unclear_thread.
ROOT_KEYS = ("rootMessageId", "parentMessageId", "replyChainId")


class Unknown(Exception):
    def __init__(self, reason: str, msg: str):
        super().__init__(msg)
        self.reason = reason


def id_kind(tid: str) -> str | None:
    """chat, channel, or either (thread.skype) from the id alone; None when it is no Teams conversation id."""
    if CHANNEL_ID.match(tid):
        return "channel"
    if CHAT_ID.match(tid):
        return "chat"
    return "either" if EITHER_ID.match(tid) else None


def record_kind(raw: dict, tid: str) -> str | None:
    """What Teams' own conversation record says tid is: channel, chat or None."""
    kinds = {c.get("type") for c in raw.get("conversations") or [] if isinstance(c, dict) and c.get("id") == tid}
    if kinds and kinds <= tc.CHANNEL_KINDS:
        return "channel"
    return "chat" if kinds and kinds <= tc.CHAT_KINDS else None


def target_kind(tid: str, path=None) -> dict:
    """{id, kind: chat|channel|unknown, from: id|cache|None}. Raises ValueError for no Teams id."""
    k = id_kind(tid)
    if k is None:
        raise ValueError("not a Teams conversation id")
    if k != "either":
        return {"id": tid, "kind": k, "from": "id"}
    try:
        got = record_kind(tc.read_store(path), tid)
    except (tc.CacheError, OSError):
        got = None
    return {"id": tid, "kind": got or "unknown", "from": "cache" if got else None}


def _int(v) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _root(m: dict, chain: dict, conv: str) -> str | None:
    """The one root id the records name for this message, else None."""
    got = {str(r[k]) for r in (m, chain) for k in ROOT_KEYS if MESSAGE_ID.match(str(r.get(k) or ""))}
    tail = re.search(r";messageid=(\d+)$", conv)
    if tail:
        got.add(tail.group(1))
    return got.pop() if len(got) == 1 else None


def _deleted(m: dict) -> bool:
    props = m.get("properties") or {}
    return bool(m.get("deletionInfo") or props.get("deletetime") or props.get("deletedTime"))


def _hash(m: dict) -> str:
    """Changes when the content, its files or its cards change. Salted with the id; not with reactions."""
    props = m.get("properties") or {}
    what = [str(m.get("id")), m.get("content") or "", props.get("files"), props.get("cards"), props.get("subject"),
            tc._edit_ms(props)]
    return hashlib.sha256(json.dumps(what, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def channel_messages(raw: dict, channel: str) -> list[dict]:
    """[{id, at, rootId, own, hash}] for the channel's live messages, newest first."""
    best: dict[str, tuple[dict, str | None]] = {}
    notes = set()
    for chain in raw.get("replychains") or []:
        if not isinstance(chain, dict):
            continue
        for m in (chain.get("messageMap") or {}).values():
            if not isinstance(m, dict):
                continue
            conv = str(m.get("conversationId") or chain.get("conversationId") or "")
            if conv == tc.NOTES_ID and m.get("creator"):
                notes.add(m["creator"])
            mid = str(m.get("id") or "")
            if conv.split(";", 1)[0] != channel or mid.startswith("-"):  # -1: still being sent from this app
                continue
            if not MESSAGE_ID.match(mid):
                raise Unknown("unclear_thread", "a message in this channel has an id that can't be ordered")
            root, prev = _root(m, chain, conv), best.get(mid)
            if prev is None or _int(m.get("version")) >= _int(prev[0].get("version")):
                best[mid] = (m, root)
    me = next(iter(notes)) if len(notes) == 1 else None  # only the user writes in their notes chat
    out = []
    for mid, (m, root) in best.items():
        if _deleted(m) or str(m.get("messageType") or "").startswith(NOT_MESSAGES):
            continue
        ms = _int(m.get("originalArrivalTime")) or int(mid)
        try:
            at = datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")
        except (ValueError, OverflowError, OSError):
            raise Unknown("unclear_thread", "a message in this channel has a time that can't be read") from None
        out.append({"id": mid, "at": at.replace("+00:00", "Z"), "rootId": root,
                    "own": m.get("creator") == me if me and m.get("creator") else None, "hash": _hash(m)})
    return sorted(out, key=lambda x: int(x["id"]), reverse=True)


def newest(channel: str, root: str | None = None, max_age: float = MAX_AGE, path=None, now: float | None = None) -> dict:
    """The contract's answer for a channel (root None) or one thread. Raises Unknown when there is none."""
    try:
        d = tc.cache_dir(path)
        written = tc._written(tc._leveldb(d))  # before the copy, so as_of never claims more than was read
        if not written:
            raise Unknown("no_cache", f"no Teams cache with files in {d}")
        raw = tc.read_store(path)  # not d: a path naming one store must read that store
    except tc.CacheError as e:
        raise Unknown("no_cache", str(e)) from None
    except OSError as e:
        raise Unknown("no_cache", f"the Teams cache could not be read: {type(e).__name__}") from None
    age = max(0, int((time.time() if now is None else now) - written))
    as_of = datetime.fromtimestamp(written, timezone.utc).isoformat()[:19] + "Z"
    if age > max_age:
        raise Unknown("stale", f"Teams last wrote its cache at {as_of}, {age} s ago (limit {int(max_age)} s): "
                               "it can't say whether anything is new")
    kind = record_kind(raw, channel)
    if kind == "chat":
        raise ValueError("that id is a chat, not a channel")
    msgs = channel_messages(raw, channel)
    if kind is None and (not msgs or id_kind(channel) != "channel"):
        raise Unknown("no_channel", "the Teams cache doesn't hold this channel (Teams keeps only what it has loaded)")
    if not msgs:
        raise Unknown("no_messages", "the Teams cache knows this channel but holds no messages of it")
    if root is not None:
        if any(m["rootId"] is None and int(m["id"]) >= int(root) for m in msgs):
            raise Unknown("unclear_thread", "a message in this channel can't be tied to a thread, so this thread's "
                                            "newest message isn't certain")
        msgs = [m for m in msgs if m["rootId"] == root]
        if not msgs:
            raise Unknown("no_thread", "the Teams cache holds no message of a thread with this root")
    return {"ok": True, "state": "known", "channelId": channel, "rootId": root, "as_of": as_of, "age_seconds": age,
            "total": len(msgs), "newest": {k: msgs[0][k] for k in ("id", "at", "rootId")}, "messages": msgs[:LIMIT]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="whosaid teams", description=(__doc__ or "").split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("channel-newest", help="newest message of one channel or thread, from the Teams cache")
    n.add_argument("--channel", required=True, help="the channel's id (19:...@thread.tacv2)")
    n.add_argument("--root", help="only the thread under this root message id")
    n.add_argument("--max-age", type=float, default=MAX_AGE,
                   help=f"seconds since Teams last wrote its cache before the answer is unknown (default {MAX_AGE})")
    k = sub.add_parser("target-kind", help="is this id a chat or a channel?")
    k.add_argument("--id", required=True)
    for p in (n, k):
        p.add_argument("--json", action="store_true")
        p.add_argument("--cache", default=None, help="IndexedDB dir, or one .indexeddb.leveldb store in it (default: WHOSAID_TEAMS_CACHE or the Teams app's)")
        p.add_argument("--origin", default=None, help="store to read: teams.microsoft.com or teams.cloud.microsoft")
    a = ap.parse_args(argv)
    if a.origin:
        os.environ["WHOSAID_TEAMS_ORIGIN"] = a.origin
    try:
        if a.cmd == "target-kind":
            res = target_kind(a.id, a.cache)
            print(json.dumps(res) if a.json else res["kind"])
            return EXIT_UNKNOWN if res["kind"] == "unknown" else 0
        if id_kind(a.channel) not in ("channel", "either"):
            raise ValueError("--channel must be a channel id (19:...@thread.tacv2)")
        if a.root is not None and not MESSAGE_ID.match(a.root):
            raise ValueError("--root must be a message id (digits)")
        if not 0 <= a.max_age < float("inf"):
            raise ValueError("--max-age must be a number of seconds, 0 or more")
        res = newest(a.channel, a.root, a.max_age, a.cache)
    except ValueError as e:
        print(f"whosaid teams {a.cmd}: {e}", file=sys.stderr)
        return 2
    except Unknown as e:
        if a.json:
            print(json.dumps({"ok": False, "state": "unknown", "reason": e.reason, "error": str(e)}))
        print(f"whosaid teams {a.cmd}: unknown ({e.reason}): {e}", file=sys.stderr)
        return EXIT_UNKNOWN
    if a.json:
        print(json.dumps(res))
    else:
        print(f"newest {res['newest']['id']} at {res['newest']['at']}, {res['total']} message(s), "
              f"Teams cache as of {res['as_of']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
