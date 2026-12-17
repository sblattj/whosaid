#!/usr/bin/env python3
"""
drafts_delivered.py: did a send land? One verdict from a read-back, waiting up to N seconds (GitHub issue #288).

    whosaid drafts delivered ID [--wait SECONDS] [--interval SECONDS] [--no-browser] [--cdp-port N] [--json]
    whosaid drafts delivered --thread TID --since ISO --body-file F [--mention NAME ...] [--mid MID] [...]

Each poll reads the Teams desktop app's offline cache first (`drafts posted`, the self-chat 48:notes included),
then, when the cache did not confirm it, the chat as rendered on a Teams page that is already open, over the
read-only CDP reader of `drafts arrived` (#280): the Teams app's DevTools port, then the browser's (the same
app-first order as stage and send, Q849; a read-back never starts or relaunches the app: a fresh app has no chat
open and this reader never opens one). The first confirmed read wins. Polls repeat every --interval (default
3 s) until --wait (default 60 s) runs out, since the
cache syncs lazily. With a draft ID the thread, body, mentions, since and the expected mid come from the draft,
which is never written.

READ-ONLY: nothing is typed, clicked, opened, navigated, activated or scrolled. A chat that is not open on any
Teams page cannot be confirmed from the browser; that is "cannot_tell", never "not_found".

Output (the last stdout line, JSON):
    {verified, message_id, server_time, source, via, port, reason, thread_id, since, id?, waited_seconds,
     attempts, app, browser, exit, error?}
  verified      true only when exactly one of your own posts at or after since is the body, with a real id (and
                it is --mid, when given)
  message_id    the Teams message id (digits), null unless verified
  server_time   ISO UTC on the server's clock (its arrival time, else the id it assigned), null unless verified
  source        the surface that confirmed it: "app" (the Teams desktop app: its cache, or its page on its DevTools
                port) or "browser" (a Teams page in the browser), null unless verified. Before Q849 a read of the
                app's own page said "browser".
  via           "cache" (the app's offline cache) or "cdp" (the rendered page over CDP), null unless verified
  port          the DevTools port of the confirming CDP read, null for the cache or unless verified
  reason        null when verified, else one of: not_found (a source read the chat and the post is not there),
                several (two or more matching copies), no_id (the last poll still saw a match without a message
                id: polling goes on through --wait first, #301), mid_mismatch (the match is not --mid), cannot_tell (no cache and no open page could be read), usage
  app, browser  the last `drafts posted` / `drafts arrived` result from each source (browser null when unread)

    exit 0  verified
    exit 3  unconfirmed (any reason but usage)
    exit 2  usage: a draft id and --thread, neither, a bad thread id, --since or body file, an unknown draft
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drafts  # noqa: E402
import drafts_arrived as darr  # noqa: E402

EXIT_VERIFIED, EXIT_USAGE, EXIT_UNCONFIRMED = 0, 2, 3
REASONS = ("not_found", "several", "no_id", "mid_mismatch", "cannot_tell", "usage")
DEFAULT_WAIT, DEFAULT_INTERVAL = 60.0, 3.0


class Usage(Exception):
    pass


def default_ports() -> list[int]:
    """The Teams app's DevTools port, then the browser's (WHOSAID_CDP_PORT, else CDP_BASE's port, else 9222)."""
    out: list[int] = []
    for raw in (os.environ.get("WHOSAID_TEAMS_CDP_PORT") or "9333",
                os.environ.get("WHOSAID_CDP_PORT") or (urlparse(os.environ.get("CDP_BASE") or "").port or "9222")):
        try:
            p = int(raw)
        except ValueError:
            raise Usage(f"not a port number: {raw!r}")
        if p not in out:
            out.append(p)
    return out


def _iso(ms) -> str | None:
    try:
        return drafts._iso_z(int(ms)) if ms else None
    except (TypeError, ValueError):
        return None


def _inputs(draft_id, thread, since, body_file, mentions, mid) -> dict:
    """thread, since, body text, mentions and mid, checked. Raises Usage."""
    if draft_id and thread:
        raise Usage("give a draft id or --thread, not both")
    if not draft_id and not thread:
        raise Usage("give a draft id or --thread")
    if draft_id:
        try:
            d = darr.from_draft(draft_id)
        except darr.ArrivedError as exc:
            raise Usage(str(exc))
        return {"id": d["id"], "thread": d["thread"], "since": d["since"], "body": d["body"],
                "mentions": list(mentions or d["mentions"]), "mid": mid or d["mid"]}
    tid = (thread or "").strip()
    if not drafts.STAGE_FILE_THREAD.match(tid):
        raise Usage(f"not a Teams thread id: {thread!r} (they look like 19:...@thread.v2, or 48:notes)")
    if not since:
        raise Usage("--since is required: without it an older copy could pass for this send")
    try:
        darr._floor(since)
    except darr.ArrivedError as exc:
        raise Usage(str(exc))
    if body_file is None:
        raise Usage("--body-file is required with --thread")
    try:
        body = Path(body_file).read_bytes().decode("utf-8")
    except (OSError, ValueError) as exc:
        raise Usage(f"body file unreadable: {type(exc).__name__}")
    if not body.strip():
        raise Usage("the body is empty")
    return {"id": None, "thread": tid, "since": since, "body": body, "body_file": str(body_file),
            "mentions": list(mentions or []), "mid": mid}


def _from_app(r: dict, want_mid: str | None) -> tuple[str, dict | None]:
    """(state, post) from a `drafts posted` result: verified, several, mid_mismatch, not_found, or unread."""
    if r.get("exit") == 2:
        return "unread", None
    matched = (r.get("match") or {}).get("matched") or []
    if len(matched) > 1:
        return "several", None
    if not matched:
        return "not_found", None
    post = next(p for p in r.get("posts") or [] if str(p.get("message_id")) == str(matched[0]))
    if want_mid and str(post["message_id"]) != str(want_mid):
        return "mid_mismatch", None
    return "verified", post


def _from_browser(r: dict) -> str:
    """verified, several, no_id, mid_mismatch, not_found or unread from a `drafts arrived` result."""
    res = r.get("result")
    if res == "arrived":
        return "verified"
    if res == "several":
        m = r.get("match") or {}
        return "several" if (m.get("count") or 0) > 1 else "no_id"
    if res in ("mid_mismatch", "not_found"):
        return res
    return "unread"


def delivered(draft_id: str | None = None, thread: str | None = None, since: str | None = None,
              body_file: str | os.PathLike | None = None, mentions: list[str] | None = None, mid: str | None = None,
              wait: float = DEFAULT_WAIT, interval: float = DEFAULT_INTERVAL, browser: bool = True,
              ports: list[int] | None = None, cdp_port: int | None = None, sleep=time.sleep,
              clock=time.monotonic) -> dict:
    """The verdict as a dict with exit; never raises for a usage or reading problem (error says why)."""
    out: dict = {"verified": False, "message_id": None, "server_time": None, "source": None, "via": None,
                 "port": None, "reason": None,
                 "thread_id": thread, "since": since, "waited_seconds": 0.0, "attempts": 0,
                 "app": None, "browser": None}
    if draft_id:
        out["id"] = draft_id
    try:
        x = _inputs(draft_id, thread, since, body_file, mentions, mid)
        if x["mid"] is not None and darr._mid_ms(str(x["mid"])) is None:
            raise Usage(f"--mid {x['mid']!r}: a Teams message id is digits")
        if ports is None:
            ports = [cdp_port] if cdp_port is not None else default_ports()
        wait, interval = max(0.0, float(wait)), max(0.1, float(interval))
    except (Usage, ValueError, TypeError) as exc:
        return {**out, "reason": "usage", "exit": EXIT_USAGE, "error": str(exc)}
    out.update(thread_id=x["thread"], since=x["since"])
    want_mid = str(x["mid"]) if x["mid"] else None
    max_attempts = 1 + math.ceil(wait / interval)
    start = clock()
    final = None  # a state no later poll can change: verified, several, mid_mismatch
    # no_id is not final (#301): a message sent from a Teams page renders before the server gives it an id, so a
    # match without an id on one poll is the normal state for the first seconds; it is the verdict only when the
    # last poll still shows it.
    while True:
        out["attempts"] += 1
        read = []  # what each source said this poll
        app = drafts.posted(x["thread"], x["since"], mentions=x["mentions"], body_text=x["body"])
        out["app"] = {k: app.get(k) for k in ("exit", "match", "posts", "error") if k in app}
        state, post = _from_app(app, want_mid)
        read.append(state)
        if state == "verified":
            ms = post.get("server_ms") or int(post["message_id"])
            final = state
            out.update(verified=True, message_id=str(post["message_id"]), server_time=_iso(ms), source="app",
                       via="cache")
        elif state in ("several", "mid_mismatch"):
            final = state
        if final is None and browser:
            for port in ports:
                try:
                    b = (darr.arrived(draft_id=x["id"], mid=want_mid, cdp_port=port) if x["id"] else
                         darr.arrived(thread=x["thread"], since=x["since"], body_file=x["body_file"],
                                      mentions=x["mentions"], mid=want_mid, cdp_port=port))
                except Exception as e:  # a reader that breaks (e.g. no websockets package) is an unread source
                    b = {"result": "cannot_tell", "exit": 4, "port": port, "error": f"{type(e).__name__}: {e}"}
                bstate = _from_browser(b)
                if out["browser"] is None or bstate != "unread":
                    out["browser"] = {k: b.get(k) for k in ("result", "exit", "app", "port", "pages", "match",
                                                            "oldest_rendered", "error") if k in b}
                read.append(bstate)
                if bstate == "verified":
                    mm = b["match"]["matched"][0]
                    final = bstate
                    # Q849: the surface is the endpoint that answered, not "CDP means browser": a read on the Teams
                    # app's own page (its DevTools port, answering as the app) is the app
                    out.update(verified=True, message_id=str(mm), server_time=_iso(mm),
                               source="app" if b.get("app") == "teams-desktop" else "browser", via="cdp",
                               port=b.get("port", port))
                    break
                if bstate != "unread":
                    if bstate not in ("not_found", "no_id"):
                        final = bstate
                    break
        if final or out["attempts"] >= max_attempts or clock() - start >= wait:
            break
        sleep(min(interval, max(0.0, wait - (clock() - start))))
    out["waited_seconds"] = round(clock() - start, 1)
    if out["verified"]:
        return {**out, "exit": EXIT_VERIFIED}
    reason = final or ("no_id" if "no_id" in read else "not_found" if "not_found" in read else "cannot_tell")
    why = {"not_found": "the chat was read and the post is not there",
           "several": "two or more of your messages since then are this body; check the chat",
           "no_id": "a message of yours reads as this body but carries no message id; check the chat",
           "mid_mismatch": f"the matching message is not {want_mid}; check the chat",
           "cannot_tell": "no Teams cache could be read and the chat is not open on any Teams page"}[reason]
    return {**out, "reason": reason, "exit": EXIT_UNCONFIRMED, "error": why}


def run_args(a: argparse.Namespace) -> dict:
    return delivered(a.id, a.thread, a.since, a.body_file, a.mention, a.mid, a.wait, a.interval,
                     not a.no_browser, cdp_port=a.cdp_port)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="whosaid drafts delivered")
    drafts.delivered_args(p)
    r = run_args(p.parse_args(argv))
    if r.get("error"):
        print(f"delivered: {r['error']}", file=sys.stderr)
    elif r.get("verified"):
        where = f"{r['via']}, DevTools port {r['port']}" if r.get("port") else r.get("via")
        print(f"delivered: verified via {r['source']} ({where}), message {r['message_id']}", file=sys.stderr)
    print(json.dumps(r))
    return int(r["exit"])


if __name__ == "__main__":
    sys.exit(main())
