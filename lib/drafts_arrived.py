#!/usr/bin/env python3
"""
drafts_arrived.py: did a sent draft arrive? Read the chat as rendered on the Teams page that is already open on
the DevTools port (the Teams desktop app or Teams in the browser), strictly read-only (GitHub issue #280).

    whosaid drafts arrived --thread TID --since ISO --body-file F [--mention NAME ...] [--mid MID] [--tab T]
                           [--cdp-port N] [--json]
    whosaid drafts arrived ID [--mid MID] [--tab T] [--cdp-port N] [--json]

With a draft ID the thread, body, mentions, since (the last send attempt, else staged_at) and the expected mid
(sent_message.mid, when the send proved one) come from the draft. The draft is never written.

READ-ONLY: it never opens, navigates, activates, raises, scrolls or clicks, and never types. Its CDP wrapper
refuses every method except Target.getTargets, Target.attachToTarget, Target.detachFromTarget and
Runtime.evaluate, and Runtime.evaluate only runs the fixed read expressions in READ_EXPRS. A chat that is not
open on any Teams page is "cannot tell", never "not found": opening it would mark it read.

Output (the last stdout line, JSON) has the shape of `drafts posted`, so a caller of posted can call this
unchanged: {thread_id, since, via: "cdp", result, exit, pages, oldest_rendered, posts: [{mid, message_id, mine,
epoch_ms, at, text, matches}], match: {bodyHash, matched, count, near, unidentified}} plus id with a draft ID
and error when there is one. posts are your messages in the chat whose id (content-<n>, epoch ms) is at or after
since, oldest first. Matching is strict: whitespace, invisible joiners, link targets, list and emphasis markers
and a leading @ on a word are normalized, and the leading mentions the stager types may come first; anything
else at a 0.85 ratio or better goes in near and never counts.

    exit 0  arrived: exactly one of your messages since --since is the body, with a real id (and it is --mid,
            when given)
    exit 1  not found: the chat is open, the rendered messages reach back to --since, and none of yours is it
    exit 3  needs a person: two or more copies, a matching message with no id, or a match that is not --mid
    exit 4  cannot tell: no browser on the port, the chat is not open on any Teams page, or the rendered window
            starts after --since (older messages are not loaded)
    exit 2  usage: bad thread id, --since or body file, unknown draft

FAKE-CDP CONTRACT (ops this module evaluates; the stager's and sender's tests use the same markers):
  open_thread_id {}   the compose box's thread id (drafts_stager JS_OPEN_THREAD_ID), or null
  page_thread_ids {}  every distinct data-track-thread-id on the page
  root_thread_id {}   the thread id inside the compose root only, or null
  own_msgs {}         [{text, mid}] your messages, oldest first (drafts_sender JS_OWN_MSGS)
  rendered_ids {}     [id] the content-<n> ids of every rendered message in the chat (any author)
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import hashlib
import json
import os
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drafts  # noqa: E402
import drafts_sender as dsend  # noqa: E402
import drafts_stager as ds  # noqa: E402

EXIT_ARRIVED, EXIT_NOT_FOUND, EXIT_USAGE, EXIT_PERSON, EXIT_CANNOT_TELL = 0, 1, 2, 3, 4
NEAR_RATIO = 0.85
OP_RE = re.compile(r"^/\*op:(\w+)\*/")

JS_ROOT_THREAD_ID = ("const r=ROOT();const b=r&&r.querySelector('[data-track-thread-id]');"
                     "return b?b.getAttribute('data-track-thread-id'):null")
JS_RENDERED_IDS = ("const r=ROOT()||document;return [...r.querySelectorAll('[id^=\"content-\"]')]"
                   ".map(e=>(/^content-(\\d{1,16})$/.exec(e.id)||[])[1]).filter(Boolean)")
EXPR = {
    "open_thread_id": ds.op("open_thread_id", ds.JS_OPEN_THREAD_ID),
    "page_thread_ids": ds.op("page_thread_ids", ds.JS_PAGE_THREAD_IDS),
    "root_thread_id": ds.op("root_thread_id", JS_ROOT_THREAD_ID),
    "own_msgs": ds.op("own_msgs", dsend.JS_OWN_MSGS),
    "rendered_ids": ds.op("rendered_ids", JS_RENDERED_IDS),
}
READ_EXPRS = frozenset(EXPR.values())
READ_METHODS = frozenset({"Target.getTargets", "Target.attachToTarget", "Target.detachFromTarget",
                          "Runtime.evaluate"})


class ArrivedError(Exception):
    def __init__(self, msg: str, code: int = EXIT_USAGE):
        super().__init__(msg)
        self.code = code


class ReadOnlyCDP(ds.CDP):
    """The stager's CDP client with every write path shut: only READ_METHODS leave this process, and
    Runtime.evaluate only with one of the fixed READ_EXPRS."""

    async def send(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        params = params or {}
        if method not in READ_METHODS:
            raise ArrivedError(f"refusing {method}: drafts arrived only reads", EXIT_CANNOT_TELL)
        if method == "Runtime.evaluate" and params.get("expression") not in READ_EXPRS:
            m = OP_RE.match(params.get("expression") or "")
            raise ArrivedError(f"refusing to evaluate {m.group(1) if m else 'an unnamed script'}: "
                               "drafts arrived only runs its fixed read expressions", EXIT_CANNOT_TELL)
        return await super().send(method, params, session)

    async def click(self, *a, **k):
        raise ArrivedError("refusing a click: drafts arrived only reads", EXIT_CANNOT_TELL)

    async def type_char(self, *a, **k):
        raise ArrivedError("refusing to type: drafts arrived only reads", EXIT_CANNOT_TELL)

    async def key(self, *a, **k):
        raise ArrivedError("refusing a key: drafts arrived only reads", EXIT_CANNOT_TELL)


# ---- matching ------------------------------------------------------------------------------

_AT_WORD = re.compile(r"(^|\s)@(?=\w)")


def key(text: str) -> str:
    """A rendered message's text for strict comparison: readback_norm, minus a " (url)" after a link label and a
    leading @ on a word (the page shows a mention as the name alone)."""
    s = drafts.readback_norm(text)
    s = re.sub(r" \(<?https?://[^\s)]*>?\)", "", s)
    return _AT_WORD.sub(r"\1", s)


def body_keys(markdown: str, mentions: list[str]) -> set[str]:
    """Every form the body may take once rendered: as the stager pastes it, as written (a plain-text paste, #286),
    and with the mentions the stager types first."""
    out = {key(f) for f in drafts.body_forms(markdown)}
    names = [" ".join(n.split()) for n in mentions if n.strip()]
    if names:
        plain = key(drafts.body_plain(ds.strip_mention_literals(markdown, names)))
        out |= {plain, key(" ".join(names) + " " + plain)}
    return {k for k in out if k}


def _mid_ms(mid) -> int | None:
    return int(mid) if isinstance(mid, str) and re.fullmatch(r"[0-9]{1,16}", mid) else None


def judge(own: list[dict], rendered: list[str], keys: set[str], floor: int, want_mid: str | None) -> dict:
    """Pure verdict over what the pages showed. own: [{text, mid}] (deduped), rendered: every content id seen."""
    posts, matched, near, unidentified = [], [], [], 0
    for x in own:
        ms = _mid_ms(x.get("mid"))
        k = key(x.get("text") or "")
        hit = k in keys
        if ms is None:
            unidentified += hit
            continue
        if ms < floor:
            continue
        p = {"mid": str(ms), "message_id": str(ms), "mine": True, "epoch_ms": ms, "at": drafts._iso_z(ms),
             "text": drafts.readback_norm(x.get("text") or ""), "matches": hit}
        posts.append(p)
        if hit:
            matched.append(p["mid"])
        else:
            ratio = max((difflib.SequenceMatcher(None, k, b, autojunk=False).ratio() for b in keys), default=0)
            if ratio >= NEAR_RATIO:
                near.append({"message_id": p["mid"], "ratio": round(ratio, 3)})
    posts.sort(key=lambda p: p["epoch_ms"])
    matched.sort(key=int)
    ids = [int(r) for r in rendered if re.fullmatch(r"[0-9]{1,16}", str(r))]
    oldest = min(ids) if ids else None
    out = {"posts": posts, "oldest_rendered": drafts._iso_z(oldest) if oldest else None,
           "match": {"matched": matched, "count": len(matched), "near": near, "unidentified": unidentified}}
    if len(matched) > 1 or unidentified:
        why = (f"{len(matched)} of your messages since then are this body" if len(matched) > 1
               else "a message of yours reads as this body but carries no message id")
        return {**out, "result": "several", "exit": EXIT_PERSON, "error": why + "; check the chat"}
    if matched:
        if want_mid and matched[0] != str(want_mid):
            return {**out, "result": "mid_mismatch", "exit": EXIT_PERSON,
                    "error": f"the matching message is {matched[0]}, not {want_mid}; check the chat"}
        return {**out, "result": "arrived", "exit": EXIT_ARRIVED}
    if oldest is None or oldest > floor:
        return {**out, "result": "cannot_tell", "exit": EXIT_CANNOT_TELL,
                "error": "the rendered window starts after --since (older messages are not loaded); "
                         "scroll the chat up yourself or check the cache (drafts posted)"}
    return {**out, "result": "not_found", "exit": EXIT_NOT_FOUND}


# ---- reading the page ----------------------------------------------------------------------

async def open_thread_id(c: ReadOnlyCDP) -> str | None:
    """The open chat's thread id: the compose box's own, else the page's only one (None if several). The same
    rule as drafts_stager.open_thread_id, with this module's fixed expressions."""
    got = await c.ev(EXPR["open_thread_id"])
    if got:
        ids = await c.ev(EXPR["page_thread_ids"])
        if isinstance(ids, list) and len(ids) > 1:
            return await c.ev(EXPR["root_thread_id"])
    return got


async def read_chat(port: int, tid: str, want_tab: str | None) -> dict:
    """{pages, own, rendered} from every Teams page whose open chat is tid. Raises ArrivedError(4)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as r:
            ws_url = json.load(r)["webSocketDebuggerUrl"]
    except Exception:
        raise ArrivedError(f"no browser on DevTools port {port}", EXIT_CANNOT_TELL)
    try:
        from websockets.asyncio.client import connect
    except ImportError:  # older websockets
        try:
            from websockets import connect
        except ImportError:  # a whosaid dependency since #289; an env without it gets an answer, not a traceback
            raise ArrivedError("drafts arrived needs the websockets package (pip install 'websockets>=12')",
                               EXIT_CANNOT_TELL)
    async with connect(ws_url, max_size=None, ping_interval=None) as wsock:
        c = ReadOnlyCDP(wsock)
        try:
            tabs = (await c.send("Target.getTargets")).get("targetInfos", [])
            pages = [t for t in tabs if t.get("type") == "page" and ds.IS_TEAMS.search(t.get("url", ""))]
            if want_tab:
                t, why = ds.tab_problem(tabs, want_tab, port)  # Q849: say which, with the port
                if why:
                    raise ArrivedError(why, EXIT_CANNOT_TELL)
                pages = [t]
            if not pages:
                raise ArrivedError("no Teams page is open on this DevTools port", EXIT_CANNOT_TELL)
            seen, own, rendered, hits = {}, [], set(), []
            for t in pages:
                c.session = (await c.send("Target.attachToTarget",
                                          {"targetId": t["targetId"], "flatten": True}))["sessionId"]
                try:
                    try:
                        here = await open_thread_id(c)
                    except ds.StagerError:
                        here = None
                    if here != tid:
                        continue
                    hits.append(t["targetId"])
                    for x in await c.ev(EXPR["own_msgs"]) or []:
                        mid = dsend._mid(x)
                        if mid is None:
                            own.append(x)
                        elif mid not in seen:
                            seen[mid] = x
                            own.append(x)
                    rendered |= set(await c.ev(EXPR["rendered_ids"]) or [])
                finally:
                    try:
                        await c.send("Target.detachFromTarget", {"sessionId": c.session})
                    except (ds.StagerError, ArrivedError):
                        pass
                    c.session = None
            if not hits:
                raise ArrivedError(f"the chat (thread {tid}) is not open on any Teams page; open it yourself and "
                                   "check again (drafts arrived never opens a chat)", EXIT_CANNOT_TELL)
            # an id-less message seen on two pages showing one chat is one message, not two
            ids_less = {}
            for x in own:
                if dsend._mid(x) is None:
                    ids_less.setdefault(key(x.get("text") or ""), x)
            own = [x for x in own if dsend._mid(x) is not None] + list(ids_less.values())
            return {"pages": hits, "own": own, "rendered": sorted(rendered)}
        finally:
            c.reader.cancel()


# ---- inputs --------------------------------------------------------------------------------

def _floor(since: str) -> int:
    try:
        dt = datetime.fromisoformat(since.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ArrivedError(f"--since {since!r}: use an ISO time")
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.timestamp() * 1000)


def from_draft(draft_id: str) -> dict:
    """thread, body, mentions, since and the proven mid of a draft, read only."""
    try:
        m = drafts.load(draft_id)
    except (drafts.DraftsError, OSError, ValueError) as exc:
        raise ArrivedError(f"draft {draft_id}: {exc}")
    tid = m.get("thread_id")
    if not tid or not dsend.REAL_THREAD.match(tid):
        raise ArrivedError(f"draft {draft_id} has no recorded Teams thread id")
    attempts = [h.get("at") for h in m.get("history") or [] if h.get("event") == "send-attempt" and h.get("at")]
    since = attempts[-1] if attempts else m.get("staged_at")
    if not since:
        raise ArrivedError(f"draft {draft_id} was never staged or sent")
    body = drafts._draft_text(m)
    return {"id": m["id"], "thread": tid, "since": since, "body": body, "mentions": list(m.get("mentions") or []),
            "mid": (m.get("sent_message") or {}).get("mid"),
            "bodyHash": hashlib.sha256(body.encode("utf-8")).hexdigest()}


def arrived(draft_id: str | None = None, thread: str | None = None, since: str | None = None,
            body_file: str | os.PathLike | None = None, mentions: list[str] | None = None, mid: str | None = None,
            tab: str | None = None, cdp_port: int | None = None) -> dict:
    """The verdict as a dict with exit; never raises for a usage or reading problem (error says why)."""
    out: dict = {"thread_id": thread, "since": since, "via": "cdp"}
    try:
        if draft_id:
            d = from_draft(draft_id)
            out.update(id=d["id"], thread_id=d["thread"], since=d["since"])
            tid, since, body, mentions = d["thread"], d["since"], d["body"], mentions or d["mentions"]
            mid, bhash = mid or d["mid"], d["bodyHash"]
        else:
            tid = (thread or "").strip()
            if not drafts.STAGE_FILE_THREAD.match(tid):
                raise ArrivedError(f"not a Teams thread id: {thread!r} (they look like 19:...@thread.v2)")
            out["thread_id"] = tid
            if not since:
                raise ArrivedError("--since is required: without it an older copy could pass for this send")
            if body_file is None:
                raise ArrivedError("--body-file is required with --thread")
            try:
                raw = Path(body_file).read_bytes()
                body = raw.decode("utf-8")
            except (OSError, ValueError) as exc:
                raise ArrivedError(f"body file unreadable: {type(exc).__name__}")
            bhash = hashlib.sha256(raw).hexdigest()
            mentions = list(mentions or [])
        floor = _floor(since)
        if mid is not None and _mid_ms(str(mid)) is None:
            raise ArrivedError(f"--mid {mid!r}: a Teams message id is digits")
        keys = body_keys(body, mentions)
        if not keys:
            raise ArrivedError("the body is empty")
        a = argparse.Namespace(cdp_port=cdp_port, app_port=None, tab=tab)  # Q849: the tab picks its endpoint
        if a.cdp_port is None and os.environ.get("WHOSAID_CDP_PORT"):
            try:
                a.cdp_port = int(os.environ["WHOSAID_CDP_PORT"])
            except ValueError:
                raise ArrivedError("WHOSAID_CDP_PORT is not a port number")
        if a.cdp_port is None:
            try:
                a.app_port = int(os.environ.get("WHOSAID_TEAMS_CDP_PORT") or "9333")
            except ValueError:
                raise ArrivedError("WHOSAID_TEAMS_CDP_PORT is not a port number")
        app = ds.resolve_port(a)
        out.update(app="teams-desktop" if app else "browser", port=a.cdp_port)
        seen = asyncio.run(read_chat(a.cdp_port, tid, tab))
        v = judge(seen["own"], seen["rendered"], keys, floor, str(mid) if mid else None)
        v["match"] = {"bodyHash": bhash, **v["match"]}
        if mid:
            v["match"]["mid"] = str(mid)
        return {**out, "pages": seen["pages"], **v}
    except ArrivedError as exc:
        res = "cannot_tell" if exc.code == EXIT_CANNOT_TELL else "error"
        return {**out, "result": res, "exit": exc.code, "error": str(exc), "posts": [],
                "match": {"matched": [], "count": 0, "near": [], "unidentified": 0}}
    except OSError as exc:  # the DevTools socket refused or dropped: the browser went away after /json/version
        return {**out, "result": "cannot_tell", "exit": EXIT_CANNOT_TELL, "error": f"DevTools socket: {exc}",
                "posts": [], "match": {"matched": [], "count": 0, "near": [], "unidentified": 0}}
    except ds.StagerError as exc:
        return {**out, "result": "cannot_tell", "exit": EXIT_CANNOT_TELL, "error": f"reading the page: {exc}",
                "posts": [], "match": {"matched": [], "count": 0, "near": [], "unidentified": 0}}


def run_args(a: argparse.Namespace) -> dict:
    if a.id and a.thread:
        return {"via": "cdp", "result": "error", "exit": EXIT_USAGE, "error": "give a draft id or --thread, not both"}
    if not a.id and not a.thread:
        return {"via": "cdp", "result": "error", "exit": EXIT_USAGE, "error": "give a draft id or --thread"}
    return arrived(a.id, a.thread, a.since, a.body_file, a.mention, a.mid, a.tab, a.cdp_port)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="whosaid drafts arrived")
    drafts.arrived_args(p)
    r = run_args(p.parse_args(argv))
    if r.get("error"):
        print(f"arrived: {r['error']}", file=sys.stderr)
    print(json.dumps(r))
    return int(r["exit"])


if __name__ == "__main__":
    sys.exit(main())
