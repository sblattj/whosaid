#!/usr/bin/env python3
"""
drafts_sender.py: explicit, opt-in send of ONE staged draft, with an approval record (GitHub issue #250).

The stager (drafts_stager.py) never sends and stays that way: this is a separate module with its own CDP
choke point. Run it through `whosaid drafts send` (which holds the outbox lock); it refuses to run without
$TEAMS_OUTBOX_LOCK naming an existing path.

    drafts_sender.py ID (--approved-by NAME --approval-words "..." --decision-id DID
                         --expect-hash H --expect-thread-id TID | --approval-file F) [--dry-run] [--tab TARGET] [--cdp-port N] [--ws WS]

OFF BY DEFAULT: nothing happens unless WHOSAID_DRAFTS_SEND=1 is set in the environment (checked first,
dry runs included). With it set, the send still refuses (exit 1, no input dispatched) unless ALL hold:
  - the draft is staged with its current content: state "staged" (staged hash == content hash), verified
    hash == content hash, and the verify gate passes;
  - the approval record is complete: who approved (--approved-by), their quoted words (--approval-words) and
    a decision id (--decision-id), all non-blank, or the same fields in --approval-file
    ({id, hash, threadId, words, by, decision_id}); it must cover this draft, its current content hash
    and its exact recorded Teams thread. A decision id already used for another draft is refused;
  - a snapshot receipt also matches the Teams app, destination, body, ordered attachments and any mentions;
  - the draft id has never had a send attempt (the send log has no `attempt` line for it, even one whose
    outcome never got written because the process died): at most one send per draft, ever;
  - the draft has a recorded Teams thread id of a real chat (19:...@thread.v2/.skype/.tacv2,
    19:...@unq.gbl.spaces, 48:notes): a new chat that hasn't been created yet has none, and anything that
    isn't one of those shapes (a preview or placeholder id) is refused;
  - exactly one Teams page has a compose box whose own Send button carries that thread id (the page-wide
    fallback the stager uses is not accepted), and that page is visible;
  - the compose box holds exactly the staged text (whitespace aside: the @mentions in order, then the
    draft as the stager renders it), the same links (hrefs), the same mention names in order, and one
    attachment chip per page (no extra chip, no missing one).
It never opens, navigates, activates or raises a tab, and never dispatches a key event or inserted text:
its CDP wrapper refuses every Input.* call except the one mouse press on Send, armed once.

Order under the lock: every check, the compose box read again, a hit test that the point is that Send
button, then an `attempt` line (with the approval record) is appended to the send log
(<drafts dir>/.send-log.jsonl, default ~/.drafts/.send-log.jsonl) and fsynced, then ONE mouse press
(pressed + released) on Send. It then waits (WHOSAID_SENDER_CONFIRM seconds, default 15) for the compose
box to empty and the message to show up as yours, logs `sent` (or `unconfirmed`) and marks the draft sent
(history event "sent", how "send" or "send-unconfirmed", with the approval). --dry-run runs every check,
dispatches no input and writes nothing (no attempt line, the decision id stays unused).

Output: the last stdout line is JSON {ok, id, result: "sent"|"unconfirmed"|"dry-run"|"not_sent", sent, chat,
thread_id, hash, approval, mid, attempt_at}. Exit 0 sent or dry run passed; 3 pressed but unconfirmed
(check the chat; the draft is marked sent and can't be sent again); 1 refused (nothing pressed); 2 usage.

FAKE-CDP CONTRACT (ops this module adds; the stager's ops are documented in drafts_stager.py):
  send_targets {}        [{x, y, tid}] Send controls (SEND_GUARD) in the compose footer carrying
                         data-track-thread-id
  compose_state {}       {text: compose innerText, links: [href of links not inside a mention],
                         mentions: [mention element texts, in order]} or null without a compose box
  send_hit {x, y, tid}   bool, the element at x,y is (inside) a Send control in the compose footer whose
                         data-track-thread-id is tid
Also used: visibility, footer_chip_names, own_msgs, title (drafts_stager.py).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html as htmllib
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drafts  # noqa: E402
import drafts_stager as ds  # noqa: E402

SWITCH = "WHOSAID_DRAFTS_SEND"
# Real chat ids only (fail closed): group/meeting chats, 1:1 chats, the self-chat.
# The approver's quoted words must say send, plainly: a bare option letter ("A", "901a"), a yes, or a
# hedged or negated phrase ("don't send", "send if it looks fine", "wait, then send") is not a send.
SEND_WORD = re.compile(r"\bsend\b", re.I)
NOT_PLAIN = re.compile(r"\b(?:don'?t|do\s+not|never|not|no|stop|wait|hold|later|unless|if|maybe)\b|n't\b", re.I)
REAL_THREAD = re.compile(r"^(?:19:[^\s@]+@(?:thread\.(?:v2|skype|tacv2)|unq\.gbl\.spaces)|48:notes)$")
EXIT_UNCONFIRMED = 3
SNAPSHOT_FIELDS = ("app", "destination", "bodyHash", "attachments", "mentions", "adapterHash", "body_file")

_FOOT = ds._FOOTER_JS
JS_SEND_TARGETS = (_FOOT + ds._XY + f"const f=FOOT();if(!f)return [];return [...f.querySelectorAll({json.dumps(ds.SEND_GUARD)})]"
                   ".filter(b=>b.hasAttribute('data-track-thread-id'))"
                   ".map(b=>{const p=xy(b);return p?{...p,tid:b.getAttribute('data-track-thread-id')}:null}).filter(Boolean)")
JS_COMPOSE_STATE = (f"const e=ED();if(!e)return null;const ms={json.dumps(ds.MENTION_SEL)};"
                    "const ments=[...e.querySelectorAll(ms)];"
                    "return {text:e.innerText,links:[...e.querySelectorAll('a[href]')].filter(a=>!a.closest(ms))"
                    ".map(a=>a.getAttribute('href')),mentions:ments.map(m=>m.innerText)}")
JS_SEND_HIT = (_FOOT + f"const f=FOOT();const e=document.elementFromPoint(A.x,A.y);"
               f"const b=e&&e.closest({json.dumps(ds.SEND_GUARD)});"
               "return !!(f&&b&&f.contains(b)&&b.getAttribute('data-track-thread-id')===A.tid)")


class SendRefused(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


# ---- send log ------------------------------------------------------------------------------

def log_path():
    return drafts.root() / ".send-log.jsonl"


def read_log() -> list[dict]:
    p = log_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue  # a torn last line from a crash still blocks nothing it shouldn't: attempts are whole lines
        if isinstance(d, dict):
            out.append(d)
    return out


def append_log(rec: dict) -> None:
    """One whole JSON line, flushed and fsynced before returning (the attempt line must be on disk
    before the press)."""
    p = log_path()
    fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(rec, sort_keys=True) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


# ---- checks that need no browser ----------------------------------------------------------

def approval_from(a) -> dict:
    """The approval record from the flags or --approval-file. Blank fields are refused later."""
    if a.approval_file:
        if any(v is not None for v in (a.approved_by, a.approval_words, a.decision_id,
                                       a.expect_hash, a.expect_thread_id)):
            raise SendRefused("pass --approval-file or the approval flags", 2)
        try:
            rec = json.loads(Path(a.approval_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SendRefused(f"can't read the approval file {a.approval_file}: {exc}", 2)
        if not isinstance(rec, dict):
            raise SendRefused("the approval file must hold one JSON object", 2)
        appr = {k: rec.get(k) for k in ("by", "words", "decision_id", "hash", "id", "threadId")}
        appr["file"] = os.path.abspath(a.approval_file)
        if any(k in rec for k in SNAPSHOT_FIELDS):
            attachments = rec.get("attachments")
            if isinstance(attachments, list) and all(isinstance(x, dict) for x in attachments):
                attachments = [{k: x.get(k) for k in ("name", "hash")} for x in attachments]
            appr.update(app=rec.get("app"), destination=rec.get("destination"),
                        bodyHash=rec.get("bodyHash"), attachments=attachments)
            if "mentions" in rec:
                appr["mentions"] = rec["mentions"]
            if "adapterHash" in rec and rec["adapterHash"] != appr["hash"]:
                raise SendRefused("the approval's adapter hash differs from its content hash. Get fresh approval")
        return appr
    return {"by": a.approved_by, "words": a.approval_words, "decision_id": a.decision_id,
            "hash": a.expect_hash, "id": a.id, "threadId": a.expect_thread_id}


def approval_mismatches(m: dict, appr: dict, h: str | None) -> list[str]:
    why = []
    if appr.get("id") != m["id"]:
        why.append(f"the approval is for draft {appr.get('id')}, not {m['id']}")
    tid = appr.get("threadId")
    if not isinstance(tid, str) or not REAL_THREAD.fullmatch(tid):
        why.append("the approval needs the exact Teams thread id")
    elif tid != m.get("thread_id"):
        why.append("the draft's Teams thread changed after approval")
    approved_hash = appr.get("hash")
    if not isinstance(approved_hash, str) or not approved_hash.strip():
        why.append("the approval needs the exact content hash")
    elif approved_hash != h:
        why.append("the content changed after approval: the approval is void")
    if "app" in appr:
        if appr["app"] != "teams":
            why.append("the approval receipt must specify the Teams app")
        if appr["destination"] != m.get("to"):
            why.append("the draft destination differs from the approval receipt")
    return [f"{msg}. Get fresh approval for this draft and chat" for msg in why]


def check_current_draft(m: dict, appr: dict, want: dict) -> dict:
    """Reload the draft at dispatch: a write can change draft.json while the sender checks the page."""
    current = drafts.load(m["id"])
    h = drafts.content_hash(current) if current.get("status") in drafts.OPEN else None
    why = approval_mismatches(current, appr, h)
    if why:
        raise SendRefused("; ".join(why))
    if (current.get("status") != "staged" or current.get("staged_hash") != h
            or current.get("verified_hash") != h or current.get("to") != m["to"]
            or (current.get("mentions") or []) != want["mentions"] or current.get("pages") != want["pages"]
            or drafts._draft_text(current) != want["markdown"]):
        raise SendRefused("the staged draft changed during send. Get fresh approval for this draft and chat")
    return current


def preflight(draft_id: str, appr: dict, ws, log: list[dict]) -> tuple[dict, list[str]]:
    """Everything that can be refused before touching a browser. Returns (draft, refusals)."""
    m = drafts.load(draft_id)
    why: list[str] = []
    for k, label in (("by", "who approved (--approved-by)"), ("words", "the approver's words (--approval-words)"),
                     ("decision_id", "a decision id (--decision-id)")):
        v = appr.get(k)
        if not isinstance(v, str) or not v.strip():
            why.append(f"the approval record needs {label}, non-blank")
    w = appr.get("words")
    if isinstance(w, str) and w.strip():
        if not SEND_WORD.search(w):
            why.append(f"the approver's words {w!r} don't say send; only an explicit send for this draft counts")
        elif NOT_PLAIN.search(w):
            why.append(f"the approver's words {w!r} hedge or negate; only a plain, explicit send counts")
    st = drafts.state(m)
    h = drafts.content_hash(m) if m.get("status") in drafts.OPEN else None
    if st != "staged":
        why.append(f"the draft is {st!r}, not 'staged' with its current content (stage it again, then send)")
    elif m.get("verified_hash") != h:
        why.append("the verified hash is not the content hash: verify it again, stage it, then send")
    why.extend(approval_mismatches(m, appr, h))
    if st == "staged":
        errs = drafts.gate(m, ws, said=ws is not None)
        if errs:
            why.append("gate fails: " + "; ".join(errs))
    tid = (m.get("thread_id") or "").strip()
    if not tid:
        why.append("the draft has no recorded Teams thread id (a chat not created yet can't be sent to; "
                   "send it by hand, or stage an existing chat)")
    elif not REAL_THREAD.match(tid):
        why.append(f"the recorded thread id {tid!r} is not a real chat id (19:...@thread.v2, 19:...@unq.gbl.spaces, "
                   "48:notes); a preview id is refused")
    prior = [x for x in log if x.get("id") == draft_id and x.get("event") == "attempt"]
    if prior:
        outs = [x.get("event") for x in log if x.get("id") == draft_id and x.get("event") != "attempt"]
        why.append(f"draft {draft_id} already had a send attempt at {prior[0].get('at')} "
                   f"(outcome: {outs[-1] if outs else 'never logged; check the chat'}); a draft is sent at most once")
    decision_id = appr.get("decision_id")
    did = decision_id.strip() if isinstance(decision_id, str) else ""
    used = [x for x in log if x.get("event") == "attempt" and (x.get("approval") or {}).get("decision_id") == did
            and x.get("id") != draft_id]
    if did and used:
        why.append(f"decision id {did!r} already approved the send of draft {used[0].get('id')}; one decision, one draft")
    if m.get("status") == "sent":
        why.append("the draft is already sent")
    return m, why


# ---- what the compose box must hold -------------------------------------------------------

def _html_text(h: str) -> str:
    h = re.sub(r"<br\s*/?>|</(?:p|li|h\d|pre)>", "\n", h)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", h))


def squash(t: str) -> str:
    """Whitespace aside: every whitespace character (and nbsp/zero-width) removed."""
    return re.sub(r"[\s ​‌‍﻿]+", "", t or "")


def expected(m: dict, appr: dict) -> dict:
    """What the stager put in the box: the mentions (in order), then the rendered draft."""
    mentions = list(m.get("mentions") or [])
    md = drafts._draft_text(m)
    pages = list(m.get("pages") or [])
    if "app" in appr:
        attachments = [{"name": Path(path).name, "hash": hashlib.sha256(Path(path).read_bytes()).hexdigest()}
                       for path in pages]
        if (hashlib.sha256(md.encode("utf-8")).hexdigest() != appr["bodyHash"]
                or attachments != appr["attachments"] or ("mentions" in appr and mentions != appr["mentions"])):
            raise SendRefused("the draft body, attachments or mentions differ from the approval receipt. "
                              "Get fresh approval for this draft and chat")
    plain = ds.strip_mention_literals(md, mentions)
    h = ds.md_to_html(plain)
    links = [htmllib.unescape(x) for x in re.findall(r'<a href="([^"]*)"', h)]
    return {"text": "".join(mentions) + _html_text(h), "links": links, "mentions": mentions,
            "pages": pages, "markdown": md}


def compare(want: dict, box: dict | None, chips: list[str] | None) -> list[str]:
    """Differences between the staged draft and the compose box; [] means identical."""
    if not box:
        return ["no compose box found"]
    why = []
    if squash(box.get("text")) != squash(want["text"]):
        a, b = squash(want["text"]), squash(box.get("text"))
        i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
        why.append(f"the compose box text differs from the staged draft at character {i} "
                   f"(staged {a[max(0, i - 15):i + 15]!r}, box {b[max(0, i - 15):i + 15]!r})")
    if sorted(box.get("links") or []) != sorted(want["links"]):
        why.append(f"links differ: staged {sorted(want['links'])}, box {sorted(box.get('links') or [])}")
    got_m = [re.sub(r"\s+", " ", x).strip().lstrip("@") for x in box.get("mentions") or []]
    if got_m != [re.sub(r"\s+", " ", x).strip() for x in want["mentions"]]:
        why.append(f"mentions differ: staged {want['mentions']}, box {got_m}")
    if chips is None:
        if want["pages"]:
            why.append("can't find the compose box's attachments")
    else:
        if len(chips) != len(want["pages"]):
            why.append(f"attachment chips differ: staged {len(want['pages'])} page(s), box has {len(chips)} chip(s)")
        else:
            miss = ds.unmatched(want["pages"], chips)
            if miss:
                why.append(f"no chip for {', '.join(os.path.basename(x) for x in miss)}")
    return why


# ---- CDP: a stricter choke point than the stager's ----------------------------------------

class SenderCDP(ds.CDP):
    """No key events, no inserted text, no tab opening, activation or navigation, ever. Mouse events only
    while armed by press(), and only the one pressed/released pair."""
    BLOCKED = ("Input.dispatchKeyEvent", "Input.insertText", "Input.imeSetComposition", "Input.dispatchTouchEvent",
               "Input.dispatchDragEvent", "Input.synthesizeTapGesture", "Target.createTarget",
               "Target.activateTarget", "Page.bringToFront", "Page.navigate", "Page.reload")

    def __init__(self, ws):
        super().__init__(ws)
        self.armed = 0
        self.presses = 0

    async def send(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        if method in self.BLOCKED or (method.startswith("Input.") and method != "Input.dispatchMouseEvent"):
            raise ds.StagerError(f"refusing {method}: the sender only ever presses Send once", 1)
        if method == "Input.dispatchMouseEvent":
            if self.armed <= 0:
                raise ds.StagerError("refusing a mouse event outside the one armed press", 1)
            self.armed -= 1
        return await super().send(method, params, session)

    async def press(self, x: float, y: float) -> None:
        if self.presses:
            raise ds.StagerError("refusing a second press", 1)
        self.presses += 1
        self.armed = 2
        for typ in ("mousePressed", "mouseReleased"):
            await self.s("Input.dispatchMouseEvent", {"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1})
        self.armed = 0


async def _eval_in(c: SenderCDP, sid: str, expr: str):
    r = await c.send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True}, sid)
    if r.get("exceptionDetails"):
        raise ds.StagerError("script error reading the page")
    return (r.get("result") or {}).get("value")


async def find_chat_page(c: SenderCDP, tid: str, want_tab: str | None) -> tuple[str, str, dict]:
    """The one Teams page whose compose footer has a Send control carrying tid. Never opens a tab."""
    tabs = (await c.send("Target.getTargets")).get("targetInfos", [])
    pages = [t for t in tabs if t.get("type") == "page" and ds.IS_TEAMS.search(t.get("url", ""))]
    if want_tab:
        pages = [t for t in pages if t["targetId"] == want_tab]
        if not pages:
            raise SendRefused(f"no Teams page {want_tab}")
    if not pages:
        raise SendRefused("no Teams page is open on this DevTools port; stage the draft first")
    hits = []
    for t in pages:
        sid = (await c.send("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True}))["sessionId"]
        try:
            btns = await _eval_in(c, sid, ds.op("send_targets", JS_SEND_TARGETS)) or []
        except ds.StagerError:
            btns = []
        mine = [b for b in btns if b.get("tid") == tid]
        if mine and len(btns) == len(mine) == 1:
            hits.append((t["targetId"], sid, mine[0]))
        else:
            try:
                await c.send("Target.detachFromTarget", {"sessionId": sid})
            except ds.StagerError:
                pass
            if mine:
                raise SendRefused(f"the compose box on page {t['targetId']} has {len(btns)} send controls; refusing")
    if len(hits) != 1:
        seen = "none" if not hits else f"{len(hits)} pages"
        raise SendRefused(f"the draft's chat (thread {tid}) is not the open chat on exactly one Teams page "
                          f"({seen}); open it (whosaid drafts stage) and send again")
    return hits[0]


async def run(a, m: dict, want: dict, appr: dict) -> dict:
    tid, h = appr["threadId"], appr["hash"]
    check_current_draft(m, appr, want)
    ds.resolve_port(a)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{a.cdp_port}/json/version", timeout=5) as r:
            ws_url = json.load(r)["webSocketDebuggerUrl"]
    except Exception:
        raise SendRefused(f"no browser on DevTools port {a.cdp_port}")
    try:
        from websockets.asyncio.client import connect
    except ImportError:  # older websockets
        from websockets import connect
    async with connect(ws_url, max_size=None, ping_interval=None) as wsock:
        c = SenderCDP(wsock)
        try:
            target, c.session, btn = await find_chat_page(c, tid, a.tab)
            if await c.ev(ds.op("visibility", ds.JS_VISIBILITY)) != "visible":
                raise SendRefused("the Teams page is hidden; bring it to the front and send again "
                                  "(the sender never raises it)")

            async def diff() -> list[str]:
                box = await c.ev(ds.op("compose_state", JS_COMPOSE_STATE))
                chips = await c.ev(ds.op("footer_chip_names", ds.JS_FOOTER_CHIP_NAMES))
                return compare(want, box, chips)

            why = await diff()
            if why:
                raise SendRefused("the compose box is not the staged draft: " + "; ".join(why))
            title = await c.ev(ds.op("title", "return document.title"))
            base = {"id": m["id"], "chat": m["to"], "thread_id": tid, "hash": h, "target": target, "title": title}
            # last look, then the attempt line, then one press: nothing awaits the page in between but the hit test
            why = await diff()
            if why:
                raise SendRefused("the compose box changed: " + "; ".join(why))
            if not await c.ev(ds.op("send_hit", JS_SEND_HIT, x=btn["x"], y=btn["y"], tid=tid)):
                raise SendRefused("the Send control no longer matches the approved chat or is covered. "
                                  "Check the chat and get fresh approval")
            m = check_current_draft(m, appr, want)
            if a.dry_run:
                return {**base, "ok": True, "result": "dry-run", "sent": False, "would_press": btn}
            rec = {"event": "attempt", "id": m["id"], "at": drafts.now(), "pid": os.getpid(), "chat": m["to"],
                   "thread_id": tid, "hash": h, "approval": appr}
            append_log(rec)
            drafts._event(m, "send-attempt", approval=appr, hash=h)
            drafts.save(m)
            await c.press(btn["x"], btn["y"])
            out = await confirm(c, want["markdown"])
            return {**base, **out, "attempt_at": rec["at"], "approval": appr}
        finally:
            c.reader.cancel()


async def confirm(c: SenderCDP, text: str) -> dict:
    """After the press: the box empties and the message shows up as ours."""
    try:
        secs = float(os.environ.get("WHOSAID_SENDER_CONFIRM") or 15)
    except ValueError:
        secs = 15.0
    end = time.monotonic() + secs
    emptied = shown = False
    while True:
        box = await c.ev(ds.op("compose_state", JS_COMPOSE_STATE))
        chips = await c.ev(ds.op("footer_chip_names", ds.JS_FOOTER_CHIP_NAMES))
        emptied = bool(box) and not squash(box.get("text")) and not (chips or [])
        own = await c.ev(ds.op("own_msgs", ds.JS_OWN_MSGS)) or []
        shown = any(drafts.same_message(text, x.get("text") or "") for x in own)
        if (emptied and shown) or time.monotonic() >= end:
            break
        await ds.nap(0.25)
    return {"ok": True, "result": "sent" if emptied and shown else "unconfirmed", "sent": emptied and shown,
            "box_emptied": emptied, "message_shown": shown, "mid": None}


def finish(m: dict, out: dict, appr: dict) -> None:
    ev = "sent" if out["result"] == "sent" else "unconfirmed"
    append_log({"event": ev, "id": m["id"], "at": drafts.now(), "box_emptied": out.get("box_emptied"),
                "message_shown": out.get("message_shown")})
    m = drafts.load(m["id"])
    drafts._mark_sent(m, None, "send" if ev == "sent" else "send-unconfirmed", by=appr.get("by"))
    m["history"][-1]["approval"] = appr
    drafts.save(m)


# ---- CLI ---------------------------------------------------------------------------------

def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="drafts_sender.py", description="Send ONE staged draft, with an approval record.")
    p.add_argument("id")
    p.add_argument("--approved-by")
    p.add_argument("--approval-words")
    p.add_argument("--decision-id")
    p.add_argument("--approval-file")
    p.add_argument("--expect-hash")
    p.add_argument("--expect-thread-id")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--tab")
    p.add_argument("--cdp-port", type=int, default=None)
    p.add_argument("--ws")
    a = p.parse_args(argv)
    a.app_port = None
    if a.cdp_port is None and os.environ.get("WHOSAID_CDP_PORT"):
        try:
            a.cdp_port = int(os.environ["WHOSAID_CDP_PORT"])
        except ValueError:
            raise SendRefused("WHOSAID_CDP_PORT is not a port number", 2)
    if a.cdp_port is None:
        try:
            a.app_port = int(os.environ.get("WHOSAID_TEAMS_CDP_PORT") or "9333")
        except ValueError:
            raise SendRefused("WHOSAID_TEAMS_CDP_PORT is not a port number", 2)
    return a


def main(argv: list[str] | None = None) -> int:
    try:
        if os.environ.get(SWITCH) != "1":
            raise SendRefused(f"sending is off: set {SWITCH}=1 to allow `whosaid drafts send` (off by default; "
                              "staging never needs it)")
        a = parse_args(sys.argv[1:] if argv is None else argv)
        lock = os.environ.get("TEAMS_OUTBOX_LOCK", "")
        if not (lock and os.path.exists(lock)):
            raise SendRefused("refusing to run outside the outbox: TEAMS_OUTBOX_LOCK is unset or missing "
                              "(use `whosaid drafts send`)", 2)
        appr = approval_from(a)
        ws = drafts._stage_ws(a.ws)
        m, why = preflight(a.id, appr, ws, read_log())
        if why:
            raise SendRefused("not sending: " + "; ".join(why))
        appr["session"] = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
        out = asyncio.run(run(a, m, expected(m, appr), appr))
        if not a.dry_run:
            finish(m, out, appr)
        print(json.dumps(out))
        return EXIT_UNCONFIRMED if out["result"] == "unconfirmed" else 0
    except SendRefused as e:
        print(f"drafts_sender: {e}", file=sys.stderr)
        print(json.dumps({"ok": False, "sent": False, "result": "not_sent", "error": str(e)}))
        return e.code
    except (drafts.DraftsError, ds.StagerError) as e:
        print(f"drafts_sender: {e}", file=sys.stderr)
        print(json.dumps({"ok": False, "sent": False, "error": str(e)}))
        return 1
    except Exception as e:  # never a traceback
        print(f"drafts_sender: unexpected {type(e).__name__}: {e}", file=sys.stderr)
        print(json.dumps({"ok": False, "sent": False, "error": f"{type(e).__name__}: {e}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
