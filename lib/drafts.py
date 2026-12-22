#!/usr/bin/env python3
"""
Drafts outbox (GitHub issue #165): chat drafts that wait offline, carry the agent session
that wrote them, get their claims checked before the prose is written, and reach Teams only
when the user stages them.

    whosaid drafts new --to "First Last" --topic <slug> [--page /abs/page.html ...] [--supersedes ID] [--new-chat]
    whosaid drafts recipients ID [--to "A, B"] [--new-chat|--no-new-chat] [--thread-id ID]   unverified until verify
    whosaid drafts text ID (--file draft.md | -)          write the message
    whosaid drafts claims ID --file claims.json [--ws WS] write {claims, stakeholders, docs}; prints said turns
    whosaid drafts attach|detach ID /abs/page.html
    whosaid drafts verify ID [--voice warn|off|enforce|clear --reason R] [--ws WS] [--recap-days N]
                                                          check the gates and voice lint, stamp a content hash
    whosaid drafts lint [ID|--all] [--ws WS] [--json]     the voice lint alone, read-only
    whosaid drafts list [--all] [--mine] [--json]
    whosaid drafts show ID [--json]
    whosaid drafts stakeholders [WS] --topic T [--topic T2] [--repo DIR --path P ...] [--json]
    whosaid drafts stale-check [WS] [ID] [--json]         new statements since each draft was verified
    whosaid drafts stage ID|--all [--dry-run] [--tab TARGET] [--ws WS] [--force] [--siblings-apart]
    whosaid drafts stage-file FILE [--dry-run] [--replace | --replace-if-box PREV] [--app-only] [--tab TARGET]
    whosaid drafts posted --thread TID [--since ISO] [--body-file F [--mention NAME ...]] [--json]   read-only: your own posts in a thread
    whosaid drafts arrived (ID | --thread TID --since ISO --body-file F [--mention NAME]) [--mid MID] [--json]
                                                          read-only CDP: did the sent draft arrive (#280)
    whosaid drafts delivered (ID | --thread TID --since ISO --body-file F [--mention NAME]) [--mid MID] [--wait S]
                             [--interval S] [--no-browser] [--cdp-port N] [--json]
                                                          read-only: did a send land? app cache, then CDP (#288)
    whosaid drafts send ID (--approved-by NAME --approval-words "..." --decision-id DID
                         --expect-hash H --expect-thread-id TID | --approval-file F [--snapshot])
                       [--dry-run] [--tab TARGET]
                                                          off unless WHOSAID_DRAFTS_SEND=1: press Send once on a
                                                          staged draft, with an approval record (#250)
    whosaid drafts merge INTO FROM [FROM ...] [--text-file F] [--dry-run] [--force]   fold rival drafts into one
    whosaid drafts sweep [ID ...] [--to NAME] [--ws WS] [--offline] [--json]
                                                          read-only hygiene: orphaned, fact-stale, aged out, rivals
    whosaid drafts mark-sent ID [--ws WS] [--message MID] | mark-sent --check [WS] [--backfill] | drop ID [--reason R]
    whosaid drafts audit [ID|--staged-before 48h] [--ws WS] [--json]
                                                          every chat searched for a send that was edited or
                                                          went elsewhere: a verdict per draft, never a close
    whosaid drafts show ID --rev N | diff ID [--from N --to M]
    whosaid drafts html [--out PATH] [--all]              one review page of the open drafts

One open draft per recipient: `new` to someone who already has an open draft joins that draft
(the caller becomes a contributor and its text a new revision) unless --new. Every text write
keeps a revision (revisions/NNN.md) with the session that wrote it. Changes by a live session
that is neither the owner nor a contributor are refused without --force (ask that session
instead); a draft whose session is gone is adopted by whoever changes it. Closing is a soft delete.

History (#166): stage reads the newest ingested messages of the target chat (teams ingest) and
reports them, skipping a draft that already appears there as your message; mark-sent --check
marks staged drafts sent once they show up in the ingested chat.

A draft is a folder, ~/.drafts/<id>/ (WHOSAID_DRAFTS_DIR overrides): draft.md, claims.json,
draft.json. Pages stay where they were written and are referenced by absolute path.

Verify gates: draft.md exists with no em dash; every claim has a verdict (confirmed, refuted,
unverified); a refuted claim is marked dropped; a confirmed claim has evidence and a tech claim
cites a URL; at least one stakeholder, each with the topics searched. Verify hashes the message,
claims and pages; any later edit reads as stale until verified again.

Said claims (#214): kind "said" (who said, agreed or decided what) needs evidence that is a list of
turn refs, {meeting, t, quote} or {message_id, quote} (the index id or the raw Teams mid). Verify
resolves each ref through the workspace index (--ws, else WHOSAID_WORKSPACE), the exact turn at that
time, and fails when it does not resolve, when the quote (3+ words, fuzzy so ASR noise survives) is
not in that turn, or when the claim cites only a paraphrase or a summary (commitments.md, a recap,
items). `drafts claims ID --file F --ws WS` prints the resolved turns, so the real words come first.

Recap replies (#215): when the draft's chat thread id is known and the recipient's newest messages
(since our own last one before the draft) hold a recap ("I heard: A, B, C, D. Does that match your
understanding?", "to recap", a bullet list), verify splits it into points, searches each one over the
meetings the recipient spoke in during the last --recap-days (14; the chat itself never counts), and
requires a claim per point with `point: N` and `stance` agree|disagree|skip (skip is refused when the
draft text names the point or shares its words). Agree and disagree are
said claims; a disagree fails without a resolved turn, and the recap message is never a turn behind
its own point. The per-point turns come back from verify (and on failure in DraftsError.detail, which
the MCP tool returns), so the author fixes the draft against what was actually said.

Voice lint (lib/voice_lint.py, DEFAULT_PROFILE): verify also checks the message shape. Group B
(more than one paragraph, a greeting opener like "Hi Sam", or an implied one like "heads up", "can you review" or "FYI", an "attached page" or "Thanks!"
closer) fails verify when the workspace's whosaid.toml sets [drafts] voice_lint = "enforce";
group A (over the word limit, "want me to" asks, banned words and characters) only warns.
"warn" (the default, also with no workspace) reports every hit as a warning; "off" skips it.
[drafts.voice] in whosaid.toml merges over the default profile. The workspace is --ws, else
WHOSAID_WORKSPACE (never the cwd). A real exception gets a per-draft override with a reason:
`verify ID --voice warn --reason R` (kept in draft.json and its history; --voice clear drops it).

Staging is the only step that drives a browser. It holds ~/.drafts/.outbox.lock, refuses stale
drafts and rival open drafts to the same recipient, then runs the stager command from
WHOSAID_DRAFTS_STAGER, or the built-in Teams web stager (lib/drafts_stager.py, a browser on the
DevTools port) when that is unset (argv: --chat NAME --md FILE [--attach PAGE ...] [--mention NAME ...]
[--replace --only-these-attachments] [--new-chat] [--tab ID]) with TEAMS_OUTBOX_LOCK set.
Turning --mention names into real @mentions is the stager's job. Nothing is sent.
Endpoint (stage and send, Q849): --tab goes to whichever DevTools port lists it; else the Teams app
(WHOSAID_TEAMS_CDP_PORT, 9333), else the app started or relaunched with that port (never while its mic is in
use; WHOSAID_TEAMS_RELAUNCH=0 off, WHOSAID_TEAMS_RELAUNCH_WAIT seconds, default 30), else the browser
(WHOSAID_BROWSER_CDP_PORT, 9222), with a stderr line saying why.

Stdlib only; stakeholders and stale-check read the workspace search index (search.py).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import importlib.util
import html as htmllib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

OPEN = ("drafting", "verified", "staged")
VERDICTS = ("confirmed", "refuted", "unverified")
KINDS = ("code", "tech", "people", "status", "said")
# evidence that names one of these is a summary of what was said, never the words themselves (#214)
SUMMARY_REF = re.compile(r"commitments\.md|_wiki\.md|action[-_ ]?items?|items\.json|\brecap\b|summary|insights|"
                         r"worklist|obligations", re.I)
QUOTE_MIN_WORDS = 3
QUOTE_RATIO = 0.8
UNNAMED = re.compile(r"^SPEAKER_\d+$")
EM_DASH = "\u2014"
VOICE_MODES = ("enforce", "warn", "off")


class DraftsError(Exception):
    """A refused request: bad id, failed gate, held lock, missing stager. detail: structured data
    for the caller (verify's per-point recap turns), merged into the MCP error payload."""

    def __init__(self, msg: str = "", detail: dict | None = None):
        super().__init__(msg)
        self.detail = detail or {}


# ---- storage -----------------------------------------------------------------------

def root() -> Path:
    r = Path(os.environ.get("WHOSAID_DRAFTS_DIR") or Path.home() / ".drafts").expanduser()
    r.mkdir(parents=True, exist_ok=True)
    return r


def ddir(draft_id: str) -> Path:
    if not draft_id or "/" in draft_id or draft_id.startswith("."):
        raise DraftsError(f"bad draft id {draft_id!r}")
    return root() / draft_id


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _read_json(p: Path, default=None):
    return json.loads(p.read_text()) if p.exists() else default


def load(draft_id: str) -> dict:
    m = _read_json(ddir(draft_id) / "draft.json")
    if not m:
        raise DraftsError(f"no draft {draft_id}")
    return m


def save(m: dict) -> None:
    p = ddir(m["id"]) / "draft.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(m, indent=2) + "\n")
    tmp.replace(p)


def all_drafts() -> list[dict]:
    return [load(d.name) for d in sorted(root().iterdir()) if (d / "draft.json").exists()]


def slug(s: str) -> str:
    return re.sub(r"^-|-$", "", re.sub(r"[^a-z0-9]+", "-", s.lower()))[:40]


def alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


# ---- owner -------------------------------------------------------------------------

def owner(session_id: str | None = None) -> dict:
    """The agent session that is writing: env plus the Claude Code session registry."""
    sid = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    rec: dict = {}
    sd = Path(os.environ.get("WHOSAID_SESSIONS_DIR") or Path.home() / ".claude" / "sessions")
    if sid and sd.is_dir():
        for f in sd.glob("*.json"):
            try:
                r = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(r, dict) and r.get("sessionId") == sid:
                rec = r
                break
    cwd = rec.get("cwd") or os.getcwd()
    pid = rec.get("pid") or (os.environ.get("CLAUDE_PID") if not session_id else None)
    return {
        "sessionId": sid, "name": rec.get("name"), "pid": int(pid) if pid else None, "cwd": cwd,
        "jobId": rec.get("jobId"), "agent": os.environ.get("AI_AGENT"),
        "resume": f"cd {json.dumps(cwd)} && claude --resume {sid}" if sid else None,
    }


def owner_line(o: dict) -> str:
    sid = (o.get("sessionId") or "no-session")[:8]
    return f"{o.get('name') or '(unnamed)'} {sid} {'live' if alive(o.get('pid')) else 'gone'}"


# ---- hash, state, gates ------------------------------------------------------------

def content_hash(m: dict) -> str:
    """sha256 over (path, bytes) of draft.md, claims.json and each page; same as the prototype."""
    h = hashlib.sha256()
    d = ddir(m["id"])
    for f in [str(d / "draft.md"), str(d / "claims.json"), *m.get("pages", [])]:
        p = Path(f)
        h.update(f.encode() + b"\0" + (p.read_bytes() if p.exists() else b"MISSING") + b"\0")
    # Mentions are staged too, so they count; drafts without any hash exactly as before.
    if m.get("mentions"):
        h.update(b"mentions\0" + json.dumps(sorted(m["mentions"])).encode() + b"\0")
    # #259: recipients count once write changed them away from the ones the draft started with
    if m.get("recipients_original") and _recipients(m) != m["recipients_original"]:
        h.update(b"recipients\0" + json.dumps(_recipients(m)).encode() + b"\0")
    return h.hexdigest()[:16]


def _recipients(m: dict) -> dict:
    return {"to": m.get("to") or "", "new_chat": bool(m.get("new_chat"))}


def state(m: dict) -> str:
    if m["status"] == "sent":
        return edit_state(m)
    if m["status"] not in OPEN:
        return m["status"]
    h = content_hash(m)
    if m["status"] == "staged" and m.get("staged_hash") == h:
        return "staged"
    if m.get("verified_hash") == h:
        return "verified, changed since staged" if m["status"] == "staged" else "verified"
    return "stale, edited after verify" if m.get("verified_hash") else "drafting"


# ---- edits of a sent message (#209) -------------------------------------------------
# A sent draft takes a revised text (and its claims), is verified again, and `stage --edit` loads it
# into Teams' Edit box on the sent message; the user saves. sent_hash is the content as it went out
# (or as the last edit that landed left it); anything else is a pending edit. Pages are not part of
# an edit (Teams can't change a sent message's attachments), so the edit hash leaves them out.

def edit_hash(m: dict) -> str:
    h = hashlib.sha256(b"edit\0")
    d = ddir(m["id"])
    for f in (d / "draft.md", d / "claims.json"):
        h.update(f.name.encode() + b"\0" + (f.read_bytes() if f.exists() else b"MISSING") + b"\0")
    h.update(json.dumps(sorted(m.get("mentions") or [])).encode())
    return h.hexdigest()[:16]


def _changed_since_sent(m: dict, h: str) -> bool:
    if m.get("sent_edit_hash"):
        return h != m["sent_edit_hash"]
    # sent before #209: pending when the text has a revision newer than the sent event
    sent_at = max((e.get("at") or "" for e in m.get("history") or [] if e.get("event") in ("sent", "edit-staged")),
                  default="")
    revs = m.get("revisions") or []
    return bool(sent_at and revs and (revs[-1].get("at") or "") > sent_at)


def edit_state(m: dict) -> str:
    """sent, or for a sent draft whose text or claims moved on: sent, edit drafting | edit verified | edit staged."""
    h = edit_hash(m)
    if not _changed_since_sent(m, h):
        return "sent"
    if m.get("edit_staged_hash") == h:
        return "sent, edit staged"
    if m.get("edit_verified_hash") == h:
        return "sent, edit verified"
    return "sent, edit drafting"


def edit_pending(m: dict) -> bool:
    return m["status"] == "sent" and edit_state(m) != "sent"


def _actor(by: str | None = None) -> str | None:
    """Who closes or edits a draft (#228): the given name (e.g. "watcher"), else the agent session."""
    return by or os.environ.get("CLAUDE_CODE_SESSION_ID") or None


def _mark_sent(m: dict, hit: dict | None, how: str, by: str | None = None) -> None:
    """status sent, with the message it went out as and the baseline later edits compare against."""
    m["status"] = "sent"
    if hit:
        m["sent_message"] = {k: hit.get(k) for k in ("at", "mid", "folder")}
    m["sent_edit_hash"] = edit_hash(m)
    m["sent_text"] = _draft_text(m)
    _event(m, "sent", how=how, message=m.get("sent_message"), by=_actor(by))


def _plain_links(s: str) -> str:
    """_plain plus the link targets, so an edit that only adds or fixes a link counts as a change."""
    urls = set(re.findall(r"\]\((\S+?)\)", s or "")) | set(re.findall(r"https?://[^\s)\]>]+", s or ""))
    return _plain(s) + " " + " ".join(sorted(urls))


def claims_of(m: dict) -> dict:
    return _read_json(ddir(m["id"]) / "claims.json", {"claims": [], "stakeholders": [], "docs": []})


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", (s or "").lower())


def quote_score(quote: str, text: str) -> float:
    """How well QUOTE appears in TEXT, 0..1: 1.0 for the words in order, else the best ratio of the
    quote against any window of the turn about its length (survives ASR noise: a dropped or misheard
    word), so a short quote inside a long turn is not diluted by the rest of the turn."""
    q, t = _words(quote), _words(text)
    if not q or not t:
        return 0.0
    qs = " ".join(q)
    if f" {qs} " in f" {' '.join(t)} ":
        return 1.0
    best = 0.0
    for size in range(max(1, len(q) - 2), len(q) + 3):
        for i in range(0, max(1, len(t) - size + 1)):
            best = max(best, difflib.SequenceMatcher(None, qs, " ".join(t[i:i + size]), autojunk=False).ratio())
    return round(best, 3)


def _hms(sec: int) -> str:
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _turn_ref(r) -> bool:
    return isinstance(r, dict) and bool(r.get("message_id") or r.get("mid") or (r.get("meeting") and
                                        (r.get("t") is not None or r.get("t_sec") is not None)))


def _summary_label(r) -> str | None:
    """The summary a non-turn evidence item names (commitments.md, a live recap, items), else None."""
    if isinstance(r, dict):
        r = " ".join(str(v) for k, v in r.items() if k in ("file", "path", "source", "summary", "ref", "kind"))
    r = str(r or "").strip()
    return r if r and SUMMARY_REF.search(r) else None


def _sidecar_message(ws: Path, mid: str) -> dict | None:
    """A chat or mail message by its raw source id (the Teams mid) from the ingested sidecars."""
    from message_identity import TEXT_KINDS
    try:
        folders = sorted((p for p in Path(ws).iterdir() if p.is_dir()), reverse=True)
    except OSError:
        return None
    for f in folders:
        for sc in f.glob("*.diarization.json"):
            try:
                data = json.loads(sc.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or (data.get("source") or {}).get("kind") not in TEXT_KINDS:
                continue
            for seg in data.get("segments") or []:
                if isinstance(seg, dict) and mid in (str(seg.get("mid") or ""), str(seg.get("message_id") or "")):
                    sec = int(seg.get("start") or 0)
                    return {"meeting": f.name, "t_sec": sec, "t_str": _hms(sec), "speaker": seg.get("speaker") or "",
                            "text": seg.get("text") or "", "message_id": mid,
                            "attribution_uncertain": bool(seg.get("attribution_uncertain"))}
    return None


def _uncertain(conn, rowid: int) -> bool:
    """#216: the index row's attribution_uncertain flag, the same source search hits read
    (search.annotate_hit): a short reply the diarizer split off at a turn boundary but could not place."""
    import search
    if not search.has_table(conn, "seg_message"):
        return False
    row = conn.execute("SELECT attribution FROM seg_message WHERE rowid = ?", (rowid,)).fetchone()
    try:
        return bool(row and json.loads(row[0] or "{}").get("attribution_uncertain"))
    except (ValueError, AttributeError):
        return False


def _resolve_ref(conn, ws: Path, ref: dict) -> tuple[list[dict], str | None]:
    """The candidate turns REF points at (by meeting + time, or by message id), or an error. Each turn
    carries attribution_uncertain (#216) from the index, so a said claim never rests on one alone."""
    import search
    mid = str(ref.get("message_id") or ref.get("mid") or "")
    if mid:
        rows = []
        if search.has_table(conn, "seg_message"):
            rows = conn.execute("SELECT s.meeting, s.t_sec, s.t_str, s.speaker, s.text, s.rowid FROM seg_message m "
                                "JOIN seg s ON s.rowid = m.rowid WHERE m.message_id = ?", (mid,)).fetchall()
        turns = [{"meeting": a, "t_sec": int(b), "t_str": c, "speaker": d, "text": e, "message_id": mid,
                  "attribution_uncertain": _uncertain(conn, rid)} for a, b, c, d, e, rid in rows]
        if not turns:
            hit = _sidecar_message(ws, mid)
            turns = [hit] if hit else []
        return (turns, None) if turns else ([], f"message {mid} not found in the workspace (ingested chats or mail)")
    try:
        name = search.resolve_meeting(conn, str(ref["meeting"]))
    except search.SearchError as e:
        return [], str(e).split("; known:")[0]
    try:
        sec = int(ref["t_sec"]) if ref.get("t_sec") is not None else search.parse_at(str(ref["t"]))
    except (ValueError, TypeError) as e:
        return [], f"bad time in {ref}: {e}"
    rows = conn.execute("SELECT meeting, t_sec, t_str, speaker, text, rowid FROM seg WHERE meeting = ? AND t_sec = ?",
                        (name, sec)).fetchall()
    if not rows:
        return [], f"no turn at {_hms(sec)} in {name}"
    return [{"meeting": a, "t_sec": int(b), "t_str": c, "speaker": d, "text": e,
             "attribution_uncertain": _uncertain(conn, rid)} for a, b, c, d, e, rid in rows], None


def said_check(claims: dict, ws=None) -> dict:
    """#214: every confirmed said claim cites real turns. Each turn ref ({meeting, t, quote} or
    {message_id, quote}) must resolve through the workspace index, and its quote (or the claim's) must
    appear in that turn, fuzzily. A claim citing only a summary (commitments.md, a recap, items) or a
    paraphrase fails. Returns {errors: ["said claim K: ..."], said: [{key, text, turns, errors}]}."""
    out = {"errors": [], "said": []}
    todo = [k for k in claims.get("claims") or [] if k.get("kind") == "said" and k.get("verdict") == "confirmed"]
    if not todo:
        return out
    wsp = _voice_ws(ws)
    conn, why = None, None
    if wsp is None:
        why = "needs a workspace (--ws or WHOSAID_WORKSPACE) to resolve its turns"
    else:
        import search
        try:
            conn = search.open_index(wsp)
        except search.SearchError as e:
            why = str(e)
    try:
        for k in todo:
            kid = k.get("key") or (k.get("text") or "")[:40]
            row = {"key": kid, "text": k.get("text"), "point": k.get("point"), "turns": [], "errors": []}
            out["said"].append(row)
            ev = k.get("evidence")
            ev = ev if isinstance(ev, list) else [ev] if ev else []
            refs = [r for r in ev if _turn_ref(r)]
            if not refs:
                labels = [x for x in (_summary_label(r) for r in ev) if x]
                row["errors"].append(f"cites only a summary ({', '.join(labels)}), not a turn: cite "
                                     "{meeting, t, quote} or {message_id, quote}" if labels else
                                     "evidence must cite transcript turns [{meeting, t, quote}] or Teams message ids "
                                     "[{message_id, quote}], not a paraphrase")
            elif why:
                row["errors"].append(why)
            for r in refs if not why else []:
                where = r.get("message_id") or r.get("mid") or f"{r.get('meeting')} @ {r.get('t', r.get('t_sec'))}"
                quote = (r.get("quote") or k.get("quote") or "").strip()
                if not quote:
                    row["errors"].append(f"{where}: needs the quoted words (quote), so verify can find them in the turn")
                    continue
                if len(_words(quote)) < QUOTE_MIN_WORDS:
                    row["errors"].append(f"{where}: quote too short ({QUOTE_MIN_WORDS}+ words), it could match anything")
                    continue
                turns, err = _resolve_ref(conn, wsp, r)
                if err:
                    row["errors"].append(f"{where}: {err}")
                    continue
                best = max(turns, key=lambda t: quote_score(quote, t["text"]))
                score = quote_score(quote, best["text"])
                said = f"[{best['meeting']} @ {best['t_str']}] {best['speaker']}: {best['text']}"
                if score < QUOTE_RATIO:
                    row["errors"].append(f"{where}: quote not found in that turn ({score:.2f} < {QUOTE_RATIO}); "
                                         f"it says {said[:300]}")
                    continue
                if r.get("speaker") and _norm(str(r["speaker"])) != _norm(best["speaker"] or ""):
                    row["errors"].append(f"{where}: spoken by {best['speaker']}, not {r['speaker']}")
                    continue
                row["turns"].append({**best, "quote": quote, "score": score})
            if row["turns"] and all(t.get("attribution_uncertain") for t in row["turns"]):
                row["errors"].append("only cites turns whose speaker is uncertain (attribution_uncertain: a short "
                                     "reply split off at a turn boundary, " + ", ".join(
                                         f"{t['meeting']} @ {t['t_str']}" for t in row["turns"]) +
                                     "); a yes nobody can place is not their agreement: cite a turn whose "
                                     "speaker is certain, or mark the claim unverified")
            out["errors"] += [f"said claim {kid}: {e}" for e in row["errors"]]
    finally:
        if conn is not None:
            conn.close()
    return out


# ---- recap replies (#215): answer the recipient's own recap point by point ------------------

RECAP_RE = re.compile(r"\bI heard\b|\b(?:does|did) (?:that|this|it) (?:match|sound right)|\bmatch(?:es)? your "
                      r"understanding|\bto recap\b|^\s*recap\b|\bmy understanding is\b|\bdid I get (?:that|this|it) "
                      r"right|\bmy takeaways?\b", re.I | re.M)
_RECAP_LEAD = re.compile(r"^.*?(?:\bI heard|\bto recap|^\s*recap|\bmy understanding is|\bmy takeaways?(?: (?:are|is|were))?)"
                         r"(?:\s+(?:that|was|is))?\s*[:,-]?\s*", re.I | re.S)
_RECAP_ASK = re.compile(r"\b(?:does|did) (?:that|this|it) (?:match|sound right)|\bmatch(?:es)? your understanding|"
                        r"\bdid I get (?:that|this|it) right|\banything I missed\b|\bcorrect me\b", re.I)
_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\(?\d+[.)])\s+")
STANCES = ("agree", "disagree", "skip")
STOP = set("a an and are as at be been but by did do does for from had has have i if in is it its me my of "
           "on or our so that the their them then there they this to was we were what when which who will "
           "with you your heard recap understanding match".split())


def _drop_asks(s: str) -> str:
    """The recap without its question ("Does that match your understanding?"), sentence by sentence."""
    parts = re.split(r"(?<=[.?!;])\s+", s.strip())
    keep = []
    for p in parts:
        m = _RECAP_ASK.search(p)
        if m:
            p = p[:m.start()]
        keep.append(p)
    return " ".join(x for x in keep if x.strip()).strip()


def recap_points(text: str) -> list[str]:
    """The points of a recap message: its bullet or numbered lines, else inline 1) 2) numbering, else
    the list after "I heard" / "to recap" split on semicolons or commas (and a final "and")."""
    lines = [x for x in (text or "").splitlines() if x.strip()]
    items = [_BULLET.sub("", x).strip() for x in lines if _BULLET.match(x)]
    if len(items) < 2:
        flat = _drop_asks(_RECAP_LEAD.sub("", " ".join(x.strip() for x in lines), count=1))
        nums = re.split(r"(?:^|\s)\(?\d+[.)]\s+", flat)
        if len(nums) >= 3:
            items = nums[1:]
        else:
            body = flat
            items = re.split(r"\s*;\s*", body) if ";" in body else re.split(r",\s*", body)
            if len(items) >= 2:
                items[-1] = re.sub(r"^and\s+", "", items[-1].strip())
            elif len(items) == 1:
                items = re.split(r"\s+and\s+", items[0])
    out = []
    for x in items:
        x = _drop_asks(x).strip().rstrip(".;,:!?").strip()
        x = re.sub(r"^(?:and|also|then)\s+", "", x, flags=re.I)
        if len(_words(x)) >= 2:
            out.append(x)
    return out


def find_recap(ws: Path, m: dict) -> dict | None:
    """The recipient's newest recap message in the draft's chat, when the thread id is known and it
    came after our own last message before the draft (an answered recap is not asked again)."""
    if m.get("new_chat") or not chat_thread_id(m, ws):
        return None
    msgs = draft_chat_messages(ws, m)
    created = _ms(m.get("created_at")) or int(time.time() * 1000)
    ours = [x["epoch_ms"] for x in msgs if x["self"] and x["epoch_ms"] < created]
    since = max(ours) if ours else -1
    theirs = [x for x in msgs if not x["self"] and not x.get("file_only") and x["epoch_ms"] > since and RECAP_RE.search(x["text"] or "")]
    for x in reversed(theirs):
        pts = recap_points(x["text"])
        if len(pts) >= 2:
            return {**{k: x[k] for k in ("at", "speaker", "mid", "folder", "text", "epoch_ms")}, "points": pts,
                    "chat_folders": sorted({y["folder"] for y in msgs})}
    return None


def _is_recap(text: str, recap: dict) -> bool:
    a, b = _plain(text), _plain(recap.get("text") or "")
    return bool(a) and (a == b or (len(a) >= 20 and a in b))


def _point_query(point: str) -> str:
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(_words(point)) if w not in STOP and len(w) > 2)


def _attended(conn, speaker: str, days: int) -> set[str]:
    """Meetings in the last DAYS where SPEAKER has a turn (the index knows who spoke, not who listened)."""
    floor = datetime.now().astimezone() - timedelta(days=days)
    rows = conn.execute("SELECT DISTINCT meeting FROM seg WHERE lower(speaker) = lower(?)", (speaker,)).fetchall()
    return {mt for (mt,) in rows if (_meeting_time(mt) or floor) >= floor}


def _point_turns(wsp: Path, q: str, meetings: set[str], rc: dict, k: int) -> list[dict]:
    """The top K turns for one point, searched inside each attended meeting (FTS5 OR over the point's
    content words) and merged best first: a global search filtered afterwards loses the supporting
    turn once older or unattended meetings fill its result list."""
    if not q or not meetings:
        return []
    import search
    try:
        conn = search.open_index(wsp)
    except search.SearchError:
        return []
    hits = []
    try:
        for mt in sorted(meetings):
            try:
                hits += [h for h in search.exact_hits(conn, q, k * 3, meeting=mt)
                         if h.meeting == mt and not _is_recap(h.text, rc)]  # meeting= is a substring filter
            except search.SearchError:
                continue
    finally:
        conn.close()
    hits.sort(key=lambda h: (-h.score, h.meeting, h.t_sec))
    return [{"meeting": h.meeting, "t_str": h.t_str, "speaker": h.speaker, "text": h.text} for h in hits[:k]]


_NUM_WORDS = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth"}


def _mentions_point(draft: str, n: int, point: str) -> bool:
    """The draft text refers to recap point N: by number ("point 1", "points 3 and 4", "#1", "the
    first point") or by sharing two or more of its content words."""
    d = (draft or "").lower()
    if re.search(rf"\bpoints?\s+(?:\d+\s*(?:,|and|&|or)\s*)*{n}\b", d) or re.search(rf"(?:^|\s)#{n}\b", d):
        return True
    if n in _NUM_WORDS and re.search(rf"\b{_NUM_WORDS[n]} (?:point|one)\b", d):
        return True
    words = {w for w in _words(point) if w not in STOP and len(w) > 3}
    return len(words & set(_words(draft))) >= 2


def recap_check(ws, m: dict, said: dict, days: int = 14, k: int = 3) -> dict:
    """#215: the draft replies in a chat whose newest message from the recipient is a recap ("I heard:
    A, B, C, D. Does that match?"). Each point gets the top turns from meetings the recipient spoke in
    over the last DAYS, and needs a claim {point: N, stance: agree|disagree|skip}: agree and disagree
    are said claims, a disagree must cite a resolved turn, and the recap message never counts as one.
    Returns {recap: None | {...points: [{n, text, turns, claims, stance}]}, errors}."""
    wsp = _voice_ws(ws)
    if wsp is None:
        return {"recap": None, "errors": []}
    try:
        rc = find_recap(wsp, m)
    except Exception:  # noqa: BLE001 - an unreadable chat is no recap, never a crash
        rc = None
    if not rc:
        return {"recap": None, "errors": []}
    import search
    try:
        conn = search.open_index(wsp)
    except search.SearchError:
        conn = None
    try:
        # the chat being answered is not where its points were made: its days never count as meetings
        meetings = (_attended(conn, rc["speaker"], days) - set(rc["chat_folders"])) if conn else set()
    finally:
        if conn is not None:
            conn.close()
    claims = [x for x in claims_of(m).get("claims") or [] if not x.get("dropped")]
    resolved = {x["key"]: x for x in said.get("said") or []}
    draft_text = _draft_text(m)
    points, errs = [], []
    for n, text in enumerate(rc["points"], 1):
        turns = _point_turns(wsp, _point_query(text), meetings, rc, k)
        mine = [x for x in claims if str(x.get("point")) == str(n)]
        stance = next((x.get("stance") for x in mine if x.get("stance")), None)
        row = {"n": n, "text": text, "turns": turns, "claims": [x.get("key") for x in mine], "stance": stance}
        points.append(row)
        why = []
        if not mine:
            why.append(f"no claim answers it: add a said claim with point {n} and stance agree|disagree "
                       "(stance skip when the draft leaves it alone)")
        for x in mine:
            kid = x.get("key") or (x.get("text") or "")[:40]
            st = x.get("stance")
            if st not in STANCES:
                why.append(f"claim {kid}: stance must be agree, disagree or skip")
                continue
            if st == "skip":
                if _mentions_point(draft_text, n, text):
                    why.append(f"claim {kid}: skip, but the draft talks about point {n}: agree or disagree with a said claim")
                continue
            if x.get("kind") != "said":
                why.append(f"claim {kid}: {st} needs a said claim (kind said) citing the turn")
                continue
            got = resolved.get(kid) or {}
            if any(_is_recap(t["text"], rc) for t in got.get("turns") or []):
                why.append(f"claim {kid}: cites the recipient's own recap, not a turn behind it")
            elif st == "disagree" and (x.get("verdict") != "confirmed" or not got.get("turns") or got.get("errors")):
                why.append(f"claim {kid}: disagrees without a cited turn")
        if why:
            shown = "; turns behind the point: " + " | ".join(
                f"[{t['meeting']} @ {t['t_str']}] {t['speaker']}: {t['text'][:200]}" for t in turns) if turns else \
                "; no turn found for it in the recipient's meetings of the last {days} days".format(days=days)
            errs.append(f'recap point {n} "{text}": ' + "; ".join(why) + shown)
    recap = {"from": rc["speaker"], "at": rc["at"], "mid": rc["mid"], "folder": rc["folder"], "text": rc["text"],
             "days": days, "points": points}
    return {"recap": recap, "errors": errs}


def _cites_uncertain(evidence) -> bool:
    """True when claim evidence includes a whosaid hit flagged attribution_uncertain (#216):
    a "yes" whose speaker the transcript could not place is nobody's agreement."""
    if isinstance(evidence, dict):
        return evidence.get("attribution_uncertain") is True or any(_cites_uncertain(v) for v in evidence.values())
    if isinstance(evidence, list):
        return any(_cites_uncertain(v) for v in evidence)
    return False


def gate(m: dict, ws=None, said: bool = True) -> list[str]:
    """Every open gate. said=False skips resolving said claims' turns (stage and edit without a
    workspace: the verify stamp already covers them)."""
    return _gate(m, ws, said)[0]


def _gate(m: dict, ws=None, check_said: bool = True) -> tuple[list[str], dict]:
    d = ddir(m["id"])
    errs: list[str] = []
    md = d / "draft.md"
    if not md.exists():
        errs.append("draft.md missing")
    elif EM_DASH in md.read_text():
        errs.append("draft.md has an em dash")
    elif m["status"] != "sent":  # an edit can't add mentions
        mc = mention_check(m, ws)
        errs += [f"the text has {lit} but mentions[] doesn't list it: re-verify (whosaid drafts verify {m['id']}) "
                 f"to add {name}" for lit, name in mc.get("pending") or []]
        errs += mc.get("errors") or []
    for p in m.get("pages", []) if m["status"] != "sent" else []:  # an edit can't change attachments
        if not Path(p).exists():
            errs.append(f"page missing: {p}")
    c = _read_json(d / "claims.json")
    if c is None:
        return errs + ["claims.json missing"], {"errors": [], "said": []}
    claims = c.get("claims") or []
    if not claims:
        errs.append("claims.json has no claims")
    for k in claims:
        kid = k.get("key") or (k.get("text") or "")[:40]
        v = k.get("verdict")
        if v not in VERDICTS:
            errs.append(f"claim {kid}: verdict must be confirmed|refuted|unverified")
        if v == "refuted" and not k.get("dropped"):
            errs.append(f"claim {kid}: refuted but not marked dropped from the draft")
        if v == "confirmed" and not k.get("evidence"):
            errs.append(f"claim {kid}: confirmed without evidence")
        if k.get("kind") == "tech" and v == "confirmed" and not re.search(r"https?://", json.dumps(k.get("evidence"))):
            errs.append(f"claim {kid}: tech claim needs a doc URL in evidence")
        if v == "confirmed" and _cites_uncertain(k.get("evidence")):
            errs.append(f"claim {kid}: confirmed on a turn whose speaker is uncertain (attribution_uncertain, "
                        f"e.g. a short reply split off at a turn boundary); cite another turn or mark it unverified")
    sh = c.get("stakeholders") or []
    if not sh:
        errs.append("stakeholders[] empty: who has opinions on this, and what did whosaid say")
    for s in sh:
        if not s.get("searched"):
            errs.append(f"stakeholder {s.get('name')}: no whosaid topics searched")
    said = said_check(c, ws) if check_said else {"errors": [], "said": []}
    return errs + said["errors"], said


def _event(m: dict, event: str, **kw) -> None:
    m.setdefault("history", []).append({"at": now(), "event": event, **kw})
    m["updated_at"] = now()


# ---- operations (CLI and MCP share these) ------------------------------------------

def _who(o: dict) -> dict:
    return {"sessionId": o.get("sessionId"), "name": o.get("name")}


def new(to: str, topic: str, pages: list[str] | None = None, supersedes: str | None = None,
        new_chat: bool = False, owner_session: str | None = None, mentions: list[str] | None = None,
        separate: bool = False, thread_id: str | None = None, ws=None, group_name: str | None = None) -> dict:
    """Start a draft, or join the open draft to the same recipient (one compose box per chat).

    ws = the workspace whose chats show what already went out (else WHOSAID_WORKSPACE): staged drafts to
    this recipient that it shows as sent are closed first, so the new message starts fresh (#228).

    supersedes makes a second draft instead of joining; so does separate=True (CLI --new), always (#279):
    without either, an open draft to the same recipient is joined (#246), the merged message may run past
    the word limit, and the user reviews it before sending. A sent draft is never joined. thread_id = the
    chat's Teams thread id; without one (and not new_chat) it is filled from the Teams desktop cache
    when exactly one cached chat carries the recipient's name."""
    to, topic = (to or "").strip(), (topic or "").strip()
    if not to:
        raise DraftsError('need the recipient, exactly as the chat list shows the name ("First Last")')
    if not topic:
        raise DraftsError("need a topic")
    pages = list(pages or [])
    for p in pages:
        if not os.path.isabs(p):
            raise DraftsError(f"page needs an absolute path: {p}")
    mentions = [x.strip() for x in mentions or [] if x and x.strip()]
    thread_id = check_thread_id(thread_id)
    group_name = check_group_name(group_name, to)
    if supersedes:
        load(supersedes)
    me = owner(owner_session)
    clash = [d for d in all_drafts() if d["status"] in OPEN and d["to"] == to and d["id"] != supersedes]
    closed, check_errors = _close_sent_rivals(clash, ws)
    if closed:  # #228: a staged draft that already went out is closed, never built on
        clash = [d for d in clash if d["id"] not in closed]
    if clash and not separate and not supersedes:
        joined = _join(max(clash, key=lambda d: d.get("updated_at") or ""), me, topic, pages, mentions, new_chat,
                       thread_id, group_name)
        if closed:
            joined["closed_sent"] = closed
        if check_errors:
            joined["sent_check_errors"] = check_errors
        return joined
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    draft_id = f"{ts}-{slug(to)}-{slug(topic)}"
    d = ddir(draft_id)
    if (d / "draft.json").exists():
        raise DraftsError(f"{draft_id} exists; edit it instead")
    d.mkdir(parents=True, exist_ok=True)
    m = {"id": draft_id, "to": to, "topic": topic, "status": "drafting", "new_chat": bool(new_chat),
         "pages": pages, "mentions": mentions, "supersedes": supersedes, "owner": me, "contributors": [],
         "revisions": [], "created_at": now(), "updated_at": now(),
         "verified_hash": None, "staged_hash": None, "history": [{"at": now(), "event": "new", "by": me["sessionId"]}]}
    if clash:  # #246: why this did not join the open rival(s), for stage's refusal and the sweep
        m["history"][0].update(join_skipped="supersedes" if supersedes else "separate", rivals=[c["id"] for c in clash])
    if group_name:  # Q896: a new group even when these people already have one
        m["group_name"] = group_name
    if thread_id:
        m["thread_id"], m["thread_id_source"] = thread_id, "given"
    elif not new_chat and not group_name:
        found = chat_thread_id(m, _voice_ws())
        if found:
            m["thread_id"], m["thread_id_source"] = found, "teams cache"
    save(m)
    (d / "claims.json").write_text(json.dumps({"claims": [], "stakeholders": [], "docs": []}, indent=2) + "\n")
    out = {"id": draft_id, "path": str(d), "joined": False, "thread_id": m.get("thread_id"),
           "next": "write claims and stakeholders, verify them, then the text"}
    if closed:
        out["closed_sent"] = closed
    if check_errors:
        out["sent_check_errors"] = check_errors
    if clash:
        out["note"] = (f"open draft(s) to {to} already: " + ", ".join(f"{c['id']} [{owner_line(c['owner'])}]" for c in clash)
                       + ". Teams has one compose box per chat: stage refuses both until one is dropped or merged (drafts merge)"
                       + (", or this one supersedes it." if not supersedes else "."))
    return out


def _close_sent_rivals(clash: list[dict], ws=None) -> tuple[list[str], list[dict]]:
    """(ids of the staged drafts in CLASH that the chat (WHOSAID_WORKSPACE) shows already went out, now marked
    sent; the checks that failed). No workspace: nothing checked, and new joins as before. A failed check is
    reported in new's result and on stderr, never raised. ws: the workspace (else WHOSAID_WORKSPACE)."""
    ws = _voice_ws(ws)
    staged = [d for d in clash if d["status"] == "staged"]
    if ws is None or not staged:
        return [], []
    closed, errors = [], []
    for d in staged:
        try:
            if sent_check(ws, d["id"])["sent"]:
                closed.append(d["id"])
        except Exception as e:  # noqa: BLE001 - reported below, never a reason new fails
            errors.append({"id": d["id"], "error": f"{type(e).__name__}: {e}"})
            print(f"whosaid drafts: sent check of {d['id']} failed ({e}); it may already be sent: "
                  "run mark-sent --check before staging", file=sys.stderr)
    return closed, errors


def is_preview_id(tid: str | None) -> bool:
    """Teams' id for a chat that exists only once sent ("19:preview-<guid>", Q896): never a draft's thread id."""
    return bool(tid) and str(tid).strip().lower().startswith("19:preview-")


def check_group_name(group_name: str | None, to: str) -> str | None:
    """A new group's name (Teams' "Add group name", Q896): only for two or more people."""
    group_name = (group_name or "").strip()
    if not group_name:
        return None
    if not _is_group(to):
        raise DraftsError("group_name starts a new group chat: --to needs two or more people")
    return group_name


def check_thread_id(tid: str | None) -> str | None:
    """A Teams thread id ("19:...@thread.v2", "48:notes"): one token with a colon. None/"" is none."""
    tid = (tid or "").strip()
    if not tid:
        return None
    if re.search(r"\s", tid) or ":" not in tid:
        raise DraftsError(f"not a Teams thread id: {tid!r} (they look like 19:...@thread.v2)")
    if is_preview_id(tid):
        raise DraftsError(f"{tid} is a chat Teams only previews (it exists once sent); leave the thread id out")
    return tid


def _join(m: dict, me: dict, topic: str, pages: list[str], mentions: list[str], new_chat: bool,
          thread_id: str | None = None, group_name: str | None = None) -> dict:
    """A second session's `new` to the same recipient: add it as a contributor of the open draft."""
    sid = me.get("sessionId")
    o = m.get("owner") or {}
    contributors = m.setdefault("contributors", [])
    if sid and sid != o.get("sessionId") and all(c.get("sessionId") != sid for c in contributors):
        contributors.append({**me, "joined_at": now()})
    for p in pages:
        if p not in m["pages"]:
            m["pages"].append(p)
    for x in mentions:
        if x not in m.setdefault("mentions", []):
            m["mentions"].append(x)
    m["new_chat"] = bool(m.get("new_chat") or new_chat)
    if group_name and group_name != m.get("group_name"):
        if m.get("group_name"):
            raise DraftsError(f"{m['id']} already starts the group \"{m['group_name']}\", not \"{group_name}\"")
        m["group_name"] = group_name
    if thread_id and thread_id != m.get("thread_id"):
        if m.get("thread_id") and m.get("thread_id_source") not in ("teams cache", "staged"):
            raise DraftsError(f"{m['id']} already goes to thread {m['thread_id']}, not {thread_id}; "
                              "change it with write/thread-id if that one is wrong")
        m["thread_id"], m["thread_id_source"] = thread_id, "given"
    _event(m, "joined", by=sid, topic=topic)
    save(m)
    return {"id": m["id"], "path": str(ddir(m["id"])), "joined": True, "owner_line": owner_line(o),
            "note": (f"{m['to']} already has open draft {m['id']} (owner {owner_line(o)}, topic {m.get('topic')}); "
                     "you joined it. Read it (show), then write: your text becomes a new revision. "
                     "Only supersedes or separate/--new makes a second draft."),
            "next": "show the draft, merge your points into its text and claims, write, verify"}


def _contributor(m: dict, sid: str) -> bool:
    return any(c.get("sessionId") == sid for c in m.get("contributors") or [])


def guard(m: dict, force: bool = False) -> None:
    """Refuse a change by a live session that is neither the owner nor a contributor, unless forced.

    No session in the environment means the user at a terminal: allowed. A draft whose owner is gone
    is adopted by the session changing it, so `show` points at the session that can still be resumed.
    """
    me = os.environ.get("CLAUDE_CODE_SESSION_ID")
    o = m.get("owner") or {}
    if not me or o.get("sessionId") in (None, me):
        return
    if _contributor(m, me) and alive(o.get("pid")):
        return
    if alive(o.get("pid")) and not force:
        raise DraftsError(f"{m['id']} belongs to live session {owner_line(o)}; ask it to make the change "
                          f"(SendMessage to {o.get('name') or o.get('sessionId')}), or pass force")
    if not alive(o.get("pid")):
        _event(m, "adopted", by=me, previous=o.get("sessionId"))
        m["owner"] = owner()


def _rev_path(draft_id: str, n: int) -> Path:
    return ddir(draft_id) / "revisions" / f"{n:03d}.md"


def revisions(m: dict) -> list[dict]:
    """Revision records, oldest first. A draft written before revisions existed has its current
    draft.md as revision 1 (virtual until the next write saves it)."""
    revs = list(m.get("revisions") or [])
    if not revs and (ddir(m["id"]) / "draft.md").exists():
        revs = [{"n": 1, "at": m.get("updated_at"), "by": _who(m.get("owner") or {}), "virtual": True}]
    return revs


def revision_text(m: dict, n: int) -> str:
    revs = revisions(m)
    if not 1 <= n <= len(revs):
        raise DraftsError(f"{m['id']} has revisions 1..{len(revs)}" if revs else f"{m['id']} has no text yet")
    if revs[n - 1].get("virtual"):
        return (ddir(m["id"]) / "draft.md").read_text()
    return _rev_path(m["id"], n).read_text()


def _save_revision(m: dict, text: str, by: dict, at: str | None = None) -> None:
    revs = m.setdefault("revisions", [])
    n = len(revs) + 1
    p = _rev_path(m["id"], n)
    p.parent.mkdir(exist_ok=True)
    p.write_text(text)
    revs.append({"n": n, "at": at or now(), "by": by, "chars": len(text)})


def diff(draft_id: str, a: int | None = None, b: int | None = None) -> dict:
    """Unified diff between two revisions; default the previous one against the newest."""
    m = load(draft_id)
    revs = revisions(m)
    if not revs:
        raise DraftsError(f"{draft_id} has no text yet")
    b = b or len(revs)
    a = a or max(1, b - 1)
    ta, tb = revision_text(m, a), revision_text(m, b)
    ra, rb = revs[a - 1], revs[b - 1]

    def label(n, r):
        by = r.get("by") or {}
        return f"rev {n} {(r.get('at') or '')[:16]} {by.get('name') or (by.get('sessionId') or 'user')[:8]}"
    lines = list(difflib.unified_diff(ta.splitlines(keepends=True), tb.splitlines(keepends=True),
                                      label(a, ra), label(b, rb)))
    return {"id": draft_id, "from": a, "to": b, "from_by": ra.get("by"), "to_by": rb.get("by"),
            "diff": "".join(lines), "same": ta == tb}


def write(draft_id: str, text: str | None = None, claims: list | None = None, stakeholders: list | None = None,
          docs: list | None = None, pages: list[str] | None = None, remove_pages: list[str] | None = None,
          force: bool = False, mentions: list[str] | None = None, thread_id: str | None = None,
          to: str | None = None, new_chat: bool | None = None) -> dict:
    """Replace the message text, mentions and/or the claims parts that are passed; add or remove pages.
    A changed text is kept as a new revision, tagged with the writing session. thread_id sets the
    chat's Teams thread id ("" clears it). to / new_chat change the recipients (#259): the draft reads
    as stale until verified again, and the old chat's thread id is dropped unless thread_id is passed."""
    m = load(draft_id)
    # a sent draft takes a corrected text and its claims (for stage --edit, #209); Teams can't change a
    # sent message's attachments or mentions, so nothing else
    edit_only = (mentions is None and not pages and not remove_pages and thread_id is None
                 and to is None and new_chat is None)
    if m["status"] not in OPEN and not (m["status"] == "sent" and edit_only):
        raise DraftsError(f"{draft_id} is {m['status']}" + (
            " (a sent draft takes only a corrected text, claims, stakeholders and docs, for stage --edit)"
            if m["status"] == "sent" else ""))
    guard(m, force)
    d = ddir(draft_id)
    moved = _set_recipients(m, to, new_chat)
    for p in remove_pages or []:
        if p not in m["pages"]:
            raise DraftsError(f"not attached: {p} (attached: {', '.join(m['pages']) or 'none'})")
        m["pages"].remove(p)
    if mentions is not None:
        m["mentions"] = [x.strip() for x in mentions if x and x.strip()]
    if thread_id is not None:
        tid = check_thread_id(thread_id)
        if tid:
            m["thread_id"], m["thread_id_source"] = tid, "given"
        else:
            m.pop("thread_id", None)
            m.pop("thread_id_source", None)
    elif moved and not m["new_chat"] and not m.get("group_name"):  # the new chat's id, as new() finds it
        found = chat_thread_id(m, _voice_ws())
        if found:
            m["thread_id"], m["thread_id_source"] = found, "teams cache"
    if text is not None:
        # kit #870: hold the text as given, with no final newline (it pasted as a blank last line). A draft written
        # before keeps its bytes (and so its verified hash) when the same text is written again.
        text = text.rstrip("\r\n")
        md = d / "draft.md"
        old = md.read_text() if md.exists() else None
        if old is None or old.rstrip("\r\n") != text:
            if old is not None and not m.get("revisions"):
                _save_revision(m, old, _who(m.get("owner") or {}), m.get("updated_at"))
            md.write_text(text)
            _save_revision(m, text, _who(owner()) if os.environ.get("CLAUDE_CODE_SESSION_ID")
                           else {"sessionId": None, "name": "user"})
            m.pop("merge_text_joined", None)
    if claims is not None or stakeholders is not None or docs is not None:
        c = claims_of(m)
        for key, val in (("claims", claims), ("stakeholders", stakeholders), ("docs", docs)):
            if val is not None:
                if not isinstance(val, list):
                    raise DraftsError(f"{key} must be a list")
                c[key] = val
        (d / "claims.json").write_text(json.dumps(c, indent=2) + "\n")
    for p in pages or []:
        if not os.path.isabs(p) or not Path(p).exists():
            raise DraftsError(f"not an existing absolute path: {p}")
        if p not in m["pages"]:
            m["pages"].append(p)
    _event(m, "written")
    save(m)
    return {"id": draft_id, "state": state(m), "gate": gate(m)}


# ---- @mentions typed in the text: every @Name must be a real mention ------------------------

def _set_recipients(m: dict, to: str | None, new_chat: bool | None) -> bool:
    """#259: change TO and/or NEW_CHAT in place. True when they changed: the old chat's thread id is
    dropped and the content hash moves, so the draft is unverified until the next verify."""
    old = _recipients(m)
    want = dict(old)
    if to is not None:
        want["to"] = to.strip()
        if not want["to"]:
            raise DraftsError('need the recipient, exactly as the chat list shows the name ("First Last")')
    if new_chat is not None:
        want["new_chat"] = bool(new_chat)
    if want == old:
        return False
    if m["status"] == "staged":  # its text sits in the old chat's compose box; the next stage would --replace
        raise DraftsError(f"{m['id']} is staged in {old['to']}: clear that compose box and run drafts unstage "
                          f"{m['id']} first, then change the recipients")
    if want["to"] != old["to"]:
        check_group_name(m.get("group_name"), want["to"])
        clash = [d["id"] for d in all_drafts()
                 if d["status"] in OPEN and d["to"] == want["to"] and d["id"] != m["id"]]
        if clash:
            raise DraftsError(f"{want['to']} already has open draft(s) {', '.join(clash)}; Teams has one compose box "
                              f"per chat: merge them (drafts merge) instead of moving {m['id']} there")
    m.setdefault("recipients_original", old)
    m["to"], m["new_chat"] = want["to"], want["new_chat"]
    m.pop("thread_id", None)
    m.pop("thread_id_source", None)
    _event(m, "recipients", **{"from": old, "to": want})
    return True


def _chat_members(m: dict, ws=None) -> list[str]:
    """The people in the draft's chat: the names TO lists, plus the Teams desktop cache roster of its chat."""
    out = list(_people(m.get("to") or ""))
    if (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() in ("off", "0", "none"):
        return out
    try:
        import teams_cache
        if not teams_cache._leveldb(teams_cache.cache_dir()).is_dir():
            return out
        tid = chat_thread_id(m, Path(ws) if ws else None)
        roster = (teams_cache.load().get("rosters") or {}).get(tid) or {} if tid else {}
    except Exception:  # noqa: BLE001 - the cache is a bonus, never a reason to fail
        return out
    return out + [x for x in roster.get("members") or [] if x and not x.startswith("8:") and x not in out]


def _known_people(ws=None) -> list[str]:
    """Full names whosaid knows beyond the chat: every Teams cache roster and the enrolled speakers."""
    out: list[str] = []
    if (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() not in ("off", "0", "none"):
        try:
            import teams_cache
            if teams_cache._leveldb(teams_cache.cache_dir()).is_dir():
                for r in (teams_cache.load().get("rosters") or {}).values():
                    out += [x for x in r.get("members") or [] if x and not x.startswith("8:")]
        except Exception:  # noqa: BLE001
            pass
    try:
        import speaker_registry
        p = speaker_registry.registry_path()
        if p.is_file():
            out += [str(e.get("name") or "").replace("_", " ") for e in json.loads(p.read_text()).get("speakers") or []]
    except Exception:  # noqa: BLE001
        pass
    return [n for n in dict.fromkeys(" ".join(x.split()) for x in out) if len(n.split()) > 1]


def _resolve_at(words: list[str], members: list[str], known) -> tuple[str | None, str]:
    """(full name, "") for an @-literal's words, else (None, why). A chat member by full name, then a known
    person by full name, then (a one-word literal) the one chat member with that first name; a first name
    alone never reaches beyond the chat."""
    def full(pool, min_words=1):
        low = {" ".join(n.split()).lower(): n for n in pool}
        for k in range(len(words), min_words - 1, -1):
            if low.get(" ".join(words[:k]).lower()):
                return low[" ".join(words[:k]).lower()]
        return None
    hit = full(members) or (full(known(), 2) if len(words) > 1 else None)
    if hit:
        return hit, ""
    same = [n for n in members if len(words) == 1 and len(n.split()) > 1
            and n.split()[0].lower() == words[0].lower()]
    if len(same) == 1:
        return same[0], ""
    if same:
        return None, f"could be {' or '.join(same)}: write the full name"
    return None, "no chat member or known person has that name"


def doubled_mentions(md: str, names: list[str]) -> list[str]:
    """The listed names that no @token stands for but whose full name stays in the text. The stager types every
    listed mention first and removes only @tokens, so such a post reads "Name Name, ...". Code, links and URLs
    are not looked at, nor a longer name: a capitalised word right after ("Ann Lee Smith"), or right before and
    mid sentence ("ask Mary Ann Lee"). A draft is refused only when the doubling is certain, so a first name
    alone is not looked for, and "Ann Lee Please look" reads as a longer name and passes."""
    import drafts_stager as ds
    tokened = {ds.covered_by(words, names) for words in ds.at_literals(md)}
    # at_literals sees capitalised names only; the stager also removes "@jan de vries", so look for its forms too
    forms = {" ".join(n.split()): (n, "") for n in names if n.strip()}
    for n in ds._first_name_aliases(names).values():
        forms.setdefault(n.split()[0], (n, r"(?![ \t]*[A-Z])"))
    if forms:
        token = re.compile(r"(?<!\w)@(" + "|".join(re.escape(f) + r"(?!\w)" + forms[f][1] for f in
                                                   sorted(forms, key=len, reverse=True)) + ")")
        tokened |= {forms[f][0] for _, text in ds._prose_spans(md) for f in token.findall(text)}
    left = "`".join(text for _, text in ds._prose_spans(ds.strip_mention_literals(md, names)))
    left = re.sub(r"!?\[[^\]]*\]\([^)]*\)|\bhttps?://\S+", "`", left)
    out = []
    for n in names:
        if n in tokened or not n.split():
            continue
        pat = r"(?<![^\W_])" + r"[ \t]+".join(map(re.escape, n.split())) + r"(?![^\W_]|-\w)"
        for mt in re.finditer(pat, left, re.I):
            longer_after = re.match(r"[ \t]+(?!I\b)[A-Z]", left[mt.end():])
            longer_before = re.search(r"[a-z0-9,][ \t]+(?!I[ \t])[A-Z][\w'-]*[ \t]+$", left[:mt.start()])
            if not longer_after and not longer_before:
                out.append(n)
                break
    return out


def moved_mentions(md: str, names: list[str]) -> list[str]:
    """The listed names with an @token that has words or markup before it. The stager types mentions first and
    takes the token out where it stood, so it would be cut out of its sentence or list. What counts as a token
    is what the stager removes; a URL is not looked at."""
    import drafts_stager as ds
    forms = [" ".join(n.split()) for n in names if n.strip()] + [n.split()[0] for n in
                                                                 ds._first_name_aliases(names).values()]
    rest = md.lstrip()
    if forms:  # step over the run of mentions that opens the text
        lead = re.compile("@(?:" + "|".join(map(re.escape, sorted(forms, key=len, reverse=True))) + r")(?!\w)")
        while mt := lead.match(rest):
            rest = rest[mt.end():].lstrip(" \t\r\n,")
    rest = re.sub(r"(?<=\]\()[^)\s]*|\bhttps?://[^\s)\]`]+", "u", rest)
    if ds.strip_mention_literals(rest, names) == rest:
        return []
    return [n for n in names if ds.strip_mention_literals(rest, [n]) != rest]


def garbled_mention_errors(md: str, names: list[str]) -> list[str]:
    """Why staging md with these mentions would garble it, one plain reason each. The text is never changed."""
    return [f"{n} is a mention and is also in the text as a plain name, so the message would say the name twice "
            f"(mentions go first): put @{n} at the start, or drop the plain name"
            for n in doubled_mentions(md, names)] + [
            f"@{n} comes after other text, and staging types mentions first, so it would be cut out of the "
            f"sentence: put @{n} at the start" for n in moved_mentions(md, names)]


def mention_check(m: dict, ws=None) -> dict:
    """The @Names in draft.md (prose, outside code) that mentions[] doesn't cover. add: the full names they
    resolve to (verify adds them); pending: (literal, name) for those; errors: the ones nothing resolves,
    and the mentions that would garble the text (garbled_mention_errors)."""
    import drafts_stager as ds
    listed = list(m.get("mentions") or [])
    out: dict = {"add": [], "pending": [], "errors": [], "uncovered": []}
    members, known_cache = None, []

    def known():
        if not known_cache:
            known_cache.append(_known_people(ws))
        return known_cache[0]
    for words in ds.at_literals(_draft_text(m)):
        lit = "@" + " ".join(words)
        if ds.covered_by(words, listed + out["add"]) or lit in out["uncovered"]:
            continue
        out["uncovered"].append(lit)
        if members is None:
            members = _chat_members(m, ws)
        name, why = _resolve_at(words, members, known)
        if name:
            out["add"].append(name)
            out["pending"].append((lit, name))
        else:
            out["errors"].append(
                f"{lit} is in the text but is not a mention ({why}), so it would paste as plain text: add it with "
                f"whosaid drafts mentions {m['id']} \"Full Name\" (that sets the whole list, so repeat any already "
                "there), or put it in `backticks` if it is not a person")
    out["errors"] += garbled_mention_errors(_draft_text(m), listed + out["add"])
    return out


# ---- voice lint: the message shape, from lib/voice_lint.py ----------------------------

def _voice_ws(ws=None) -> Path | None:
    """--ws, else WHOSAID_WORKSPACE; never the cwd. None: no workspace, the defaults apply."""
    raw = str(ws or "").strip() or os.environ.get("WHOSAID_WORKSPACE", "").strip()
    return Path(raw).expanduser() if raw else None


def voice_settings(ws=None) -> dict:
    """{mode, profile, source}: [drafts] voice_lint and [drafts.voice] of the workspace's whosaid.toml."""
    import voice_lint
    wsp = _voice_ws(ws)
    mode, over, source = "warn", {}, "default"
    if wsp is not None and (wsp / "whosaid.toml").is_file():
        from wsconfig import load_config
        d = load_config(wsp).get("drafts") or {}
        mode = str(d.get("voice_lint") or "warn").strip().lower()
        over = d.get("voice") or {}
        source = str(wsp / "whosaid.toml")
    if mode not in VOICE_MODES:
        raise DraftsError(f"{source}: [drafts] voice_lint = {mode!r}; use one of {', '.join(VOICE_MODES)}")
    if not isinstance(over, dict):
        raise DraftsError(f"{source}: [drafts.voice] must be a table")
    unknown = set(over) - set(voice_lint.RULES) - {"groups"}
    if unknown:
        raise DraftsError(f"{source}: unknown [drafts.voice] keys: {', '.join(sorted(unknown))}")
    profile = {**voice_lint.DEFAULT_PROFILE, **over,
               "groups": {**voice_lint.DEFAULT_PROFILE["groups"], **(over.get("groups") or {})}}
    return {"mode": mode, "profile": profile, "source": source}


def _hit_text(hit) -> str:
    return ", ".join(f'"{x}"' for x in hit) if isinstance(hit, list) else str(hit)


def voice_check(m: dict, ws=None) -> dict:
    """Lint draft.md. errors: group B hits under enforce (verify refuses); warnings: the rest."""
    import voice_lint
    cfg = voice_settings(ws)
    ov = m.get("voice_lint") or {}
    mode = ov.get("mode") or cfg["mode"]
    out = {"mode": mode, "source": "draft override" if ov.get("mode") else cfg["source"],
           "override": ov or None, "errors": [], "warnings": [], "hits": {}}
    md = ddir(m["id"]) / "draft.md"
    if mode == "off" or not md.exists():
        return out
    r = voice_lint.lint(md.read_text(), cfg["profile"])
    out["hits"] = r["hits"]
    groups = cfg["profile"].get("groups") or {}
    merged = bool(m.get("merged_from") or m.get("contributors")) and always_merge(ws)
    for rule, hit in r["hits"].items():
        if rule == "max_words" and merged:  # #246: one merged message per person may run long
            out.setdefault("skipped", []).append(f"voice max_words: {_hit_text(hit)}, not applied to a merged draft")
            continue
        g = groups.get(rule) or "A"
        line = r["where"].get(rule)
        what = {"greeting": "opens with a greeting", "closers": f"closer {_hit_text(hit)}"}.get(rule, _hit_text(hit))
        at = "second paragraph starts" if rule == "max_paragraphs" else "at"
        msg = f"voice {g} {rule}: {what}" + (f', {at} "{line}"' if line else "")
        (out["errors"] if g == "B" and mode == "enforce" else out["warnings"]).append(msg)
    return out


def lint(draft_id: str | None = None, all_open: bool = False, ws=None) -> dict:
    """The voice lint plus the @mention check, for one draft or every open one; reads only, stamps nothing."""
    if not draft_id and not all_open:
        raise DraftsError("lint needs an id or --all")
    rows = [load(draft_id)] if draft_id else [m for m in all_drafts() if m["status"] in OPEN]
    out = []
    for m in rows:
        v = voice_check(m, ws)
        mc = mention_check(m, ws) if m["status"] != "sent" else {}
        errors = v["errors"] + (mc.get("errors") or [])
        warnings = v["warnings"] + [f"{lit} is not in mentions[] yet: verify adds {name}"
                                    for lit, name in mc.get("pending") or []]
        out.append({"id": m["id"], "to": m["to"], "state": state(m), "would_fail": bool(errors),
                    **{k: v[k] for k in ("mode", "source", "override")}, "errors": errors, "warnings": warnings,
                    "mentions_would_add": mc.get("add") or []})
    return {"drafts": out, "would_fail": sum(1 for r in out if r["would_fail"])}


def set_voice_override(m: dict, mode: str, reason: str | None) -> None:
    """Per-draft voice lint mode for a real exception; a reason is required, clear drops it."""
    if mode == "clear":
        if m.pop("voice_lint", None) is not None:
            _event(m, "voice_lint", mode="clear", by=os.environ.get("CLAUDE_CODE_SESSION_ID"))
        return
    if mode not in VOICE_MODES:
        raise DraftsError(f"--voice {mode!r}: use one of {', '.join(VOICE_MODES)} or clear")
    if not (reason or "").strip():
        raise DraftsError("a voice lint override needs --reason: why this draft is an exception")
    m["voice_lint"] = {"mode": mode, "reason": reason.strip(), "at": now(),
                       "by": os.environ.get("CLAUDE_CODE_SESSION_ID")}
    _event(m, "voice_lint", mode=mode, reason=reason.strip(), by=os.environ.get("CLAUDE_CODE_SESSION_ID"))


def verify(draft_id: str, force: bool = False, voice: str | None = None, reason: str | None = None,
           ws=None, recap_days: int = 14) -> dict:
    m = load(draft_id)
    editing = m["status"] == "sent"
    if editing and not edit_pending(m):
        raise DraftsError(f"{draft_id} is sent and unchanged; to correct the sent message write the new text "
                          "first (drafts text), then verify and stage --edit")
    if m["status"] not in OPEN and not editing:
        raise DraftsError(f"{draft_id} is {m['status']}")
    guard(m, force)
    if voice:
        set_voice_override(m, voice, reason)
        save(m)
    added = [] if editing else mention_check(m, ws).get("add") or []
    if added:  # an @Name typed in the text becomes a real mention (the stager puts mentions first)
        m["mentions"] = list(m.get("mentions") or []) + added
        _event(m, "mentions-added", names=added, by=os.environ.get("CLAUDE_CODE_SESSION_ID"))
        save(m)
    errs, said = _gate(m, ws)
    rc = recap_check(ws, m, said, days=recap_days)
    errs += rc["errors"]
    v = voice_check(m, ws)
    if m.get("merge_text_joined"):
        v["warnings"].append("merged text is still the joined drafts: rewrite it as one message (drafts text)")
    if errs or v["errors"]:
        msg = "not verified:\n  - " + "\n  - ".join(errs + v["errors"])
        if v["errors"]:
            msg += (f"\n  voice lint is enforced ({v['source']}): rewrite as one short paragraph with no "
                    f"greeting or closer line, or for a real exception: whosaid drafts verify {draft_id} "
                    "--voice warn --reason R")
        raise DraftsError(msg, detail={"recap": rc["recap"], "said": said["said"]})
    if editing:
        m["edit_verified_hash"], m["edit_verified_at"] = edit_hash(m), now()
    else:
        m["verified_hash"] = content_hash(m)
        m["verified_at"] = now()
    if m["status"] == "drafting":
        m["status"] = "verified"
    _event(m, "verified", hash=m.get("edit_verified_hash") if editing else m["verified_hash"], edit=editing or None,
           by=os.environ.get("CLAUDE_CODE_SESSION_ID"), voice_lint=v["mode"], voice_warnings=len(v["warnings"]))
    save(m)
    c = claims_of(m)
    n = {v_: sum(1 for k in c["claims"] if k.get("verdict") == v_) for v_ in VERDICTS}
    return {"id": draft_id, "state": state(m) if editing else "verified", **n, "stakeholders": len(c.get("stakeholders") or []),
            "voice_lint": v["mode"], "voice_warnings": v["warnings"], "said": said["said"], "recap": rc["recap"],
            "mentions_added": added}


def summary(m: dict) -> dict:
    return {"id": m["id"], "to": m["to"], "topic": m.get("topic"), "state": state(m), "owner": m["owner"],
            "owner_line": owner_line(m["owner"]), "owner_live": alive(m["owner"].get("pid")),
            "updated_at": m["updated_at"], "supersedes": m.get("supersedes"), "pages": m.get("pages", []),
            "mentions": m.get("mentions") or [], "revisions": len(revisions(m)),
            "contributors": [_who(c) for c in m.get("contributors") or []],
            "sent_message": m.get("sent_message"), "merged_from": m.get("merged_from") or [],
            "merged_into": m.get("merged_into"),
            # what an approval binds to (#250): the content it approves, as staged, and the chat it goes to
            "content_hash": content_hash(m), "staged_hash": m.get("staged_hash"), "staged_at": m.get("staged_at"),
            "thread_id": m.get("thread_id"),
            "edits": [{k: e.get(k) for k in ("n", "staged_at", "edited_at", "mid", "rev")} for e in m.get("edits") or []]}


STALE_STAGED_HOURS = 48


def stale_staged_hours(ws=None) -> float:
    """[drafts] stale_staged_hours of the workspace's whosaid.toml (default 48); a bad value is the default."""
    wsp = _voice_ws(ws)
    if wsp is None or not (wsp / "whosaid.toml").is_file():
        return STALE_STAGED_HOURS
    try:
        from wsconfig import load_config
        v = float((load_config(wsp).get("drafts") or {}).get("stale_staged_hours", STALE_STAGED_HOURS))
    except Exception:  # noqa: BLE001 - a listing never fails on a config value
        return STALE_STAGED_HOURS
    return v if v > 0 else STALE_STAGED_HOURS


def stale_staged(m: dict, ws: Path | None, hours: float) -> dict | None:
    """A staged draft left open: staged more than HOURS ago and, when there is a workspace, no message of
    yours in its chat since staging (sent or not, anything you posted there counts as you having
    moved on). {hours, staged_at, chat_checked, hint}, else None. Read-only: nothing is learned or saved.
    No workspace: age alone, chat_checked false."""
    staged = _ms(m.get("staged_at"))
    if m["status"] != "staged" or not staged:
        return None
    age_h = (time.time() * 1000 - staged) / 3_600_000
    if age_h <= hours:
        return None
    checked = False
    if ws is not None and ws.is_dir():
        try:
            if any(x["self"] and x["epoch_ms"] >= staged for x in draft_chat_messages(ws, m, since_ms=staged)):
                return None
            checked = True
        except Exception:  # noqa: BLE001 - a chat that can't be read leaves the age alone
            checked = False
    where = f"no message of yours in {m['to']} since" if checked else "the chat was not checked (no workspace)"
    return {"hours": int(age_h), "staged_at": m["staged_at"], "chat_checked": checked,
            "hint": f"staged {int(age_h)}h ago, {where}; re-stage it (whosaid drafts stage {m['id']}), "
                    f"or drop it (whosaid drafts drop {m['id']})"}


def replied_since_staged(m: dict, ws: Path | None) -> bool | None:
    """A staged draft's chat got a message from someone else since staging (the draft may need a rethink
    before it goes out). None when not staged, with no workspace, or when the chat can't be read."""
    staged = _ms(m.get("staged_at"))
    if m["status"] != "staged" or not staged or ws is None or not ws.is_dir():
        return None
    try:
        return any(not x["self"] and x["epoch_ms"] >= staged for x in draft_chat_messages(ws, m, since_ms=staged))
    except Exception:  # noqa: BLE001 - a listing never fails on an unreadable chat
        return None

def listing(include_closed: bool = False, mine: bool = False, session_id: str | None = None,
            ws=None) -> list[dict]:
    """Outbox rows (summary + rivals + stale_staged). ws (else WHOSAID_WORKSPACE) lets stale_staged look
    for a message of yours in the chat since staging."""
    sid = session_id or os.environ.get("CLAUDE_CODE_SESSION_ID")
    if mine and not sid:
        raise DraftsError("mine needs a Claude Code session (CLAUDE_CODE_SESSION_ID)")
    # a sent draft with a pending edit is open work too
    rows = [m for m in all_drafts() if include_closed or m["status"] in OPEN or edit_pending(m)]
    if mine:
        rows = [m for m in rows if m["owner"].get("sessionId") == sid]
    open_to: dict[str, int] = {}
    for m in all_drafts():
        if m["status"] in OPEN:
            open_to[m["to"]] = open_to.get(m["to"], 0) + 1
    wsp = _voice_ws(ws)
    hours = stale_staged_hours(wsp)
    out = []
    for m in rows:
        r = summary(m)
        r["rivals"] = open_to.get(m["to"], 1) - 1 if m["status"] in OPEN else 0
        r["stale_staged"] = stale_staged(m, wsp, hours)
        r["replied_since_staged"] = replied_since_staged(m, wsp)
        out.append(r)
    return out


def show(draft_id: str, rev: int | None = None) -> dict:
    """The draft as it is now; rev=N swaps in the text of revision N (oldest is 1)."""
    m = load(draft_id)
    md = ddir(draft_id) / "draft.md"
    text = revision_text(m, rev) if rev else (md.read_text() if md.exists() else None)
    return {**summary(m), "text": text, "rev": rev or len(revisions(m)) or None,
            "revision_log": revisions(m), "claims": claims_of(m), "gate": gate(m), "history": m.get("history", []),
            "edits": m.get("edits") or []}


def close(draft_id: str, status: str, reason: str | None = None, force: bool = False,
          ws: Path | str | None = None, message: str | None = None) -> dict:
    """Soft delete: sent or dropped. The folder and its history stay; list --all still shows it.
    Sent by hand still looks for the message in the chat (WS, else WHOSAID_WORKSPACE) and keeps it (#228).
    message: the id of the message it went out as, in any chat (an edited or elsewhere send, #232): that
    message is recorded, with its chat; refused when it is another draft's send or, with a workspace, in
    no chat the workspace or the Teams cache holds."""
    if status not in ("sent", "dropped"):
        raise DraftsError("status must be sent or dropped")
    if message and status != "sent":
        raise DraftsError("--message goes with mark-sent")
    m = load(draft_id)
    if m["status"] not in OPEN:
        raise DraftsError(f"{draft_id} is already {m['status']}")
    guard(m, force)
    out: dict = {"id": draft_id, "status": status}
    if status == "sent" and message:
        mid = str(message).strip()
        other = _claimed(draft_id).get(mid)
        if other:
            raise DraftsError(f"message {mid} is draft {other}'s send ({load(other)['to']}); it is not evidence for "
                              f"{draft_id}. whosaid drafts audit {draft_id} lists this draft's candidates")
        wsp = _voice_ws(ws)
        x = _message_by_id(wsp, m, mid) if wsp is not None else None
        if wsp is not None and x is None:
            raise DraftsError(f"message {mid} is in no chat of {wsp} or the Teams cache; check the id (whosaid "
                              f"drafts audit {draft_id} lists candidates) or ingest the chat first")
        if x is None:  # no workspace: the id alone; a Teams message id is its epoch ms
            at = (datetime.fromtimestamp(int(mid) / 1000, timezone.utc).isoformat()[:19] + "Z"
                  if re.fullmatch(r"1\d{12}", mid) else None)
            x = {"mid": mid, "at": at, "folder": None}
        _mark_sent(m, x, "by hand")
        m["sent_message"].update({k: x.get(k) for k in ("chat", "chat_id") if x.get(k)})
        if x.get("text") and not x.get("file_only") and _plain_links(x["text"]) != _plain_links(_draft_text(m)):
            m["sent_text"] = x["text"]  # what went out is the baseline a later edit diffs against
        m["history"][-1].update(reason=reason, message=m["sent_message"])
        out["sent_message"] = m["sent_message"]
        save(m)
        return out
    if status == "sent":
        wsp = _voice_ws(ws)
        hit, err = _find_quietly(wsp, m)
        if hit is None and err is None and wsp is not None:
            try:  # a rewritten send (#229): closing it by hand is the confirmation
                hit = probably_sent(wsp, m)
            except Exception:  # noqa: BLE001 - the lookup is a bonus, never a reason to refuse a close
                hit = None
        _mark_sent(m, hit, "by hand")
        m["history"][-1]["reason"] = reason
        out["sent_message"] = m.get("sent_message")
        if err:  # closed anyway; the result and history say the lookup failed, so --backfill can fix it
            out["lookup_error"] = m["history"][-1]["lookup_error"] = err
    else:
        m["status"] = status
        _event(m, status, reason=reason, by=_actor())
    save(m)
    return out


def _find_quietly(ws: Path | None, m: dict) -> tuple[dict | None, str | None]:
    """(find_sent's message or None, the read error or None). No workspace is (None, None). A lookup never
    blocks a close: the caller reports the error instead of raising it."""
    if ws is None:
        return None, None
    try:
        return find_sent(ws, m)[0], None
    except Exception as e:  # noqa: BLE001 - reported to the caller, never raised
        return None, f"{type(e).__name__}: {e}"


def unstage(draft_id: str, reason: str | None = None) -> dict:
    """Back from staged to verified, for a compose box someone cleared by hand: the next stage starts
    fresh (no --replace). Only the bookkeeping changes; the chat is not touched."""
    m = load(draft_id)
    if m["status"] != "staged":
        raise DraftsError(f"{draft_id} is {state(m)}, not staged")
    m["status"] = "verified"
    m.pop("staged_hash", None)
    m.pop("staged_at", None)
    _event(m, "unstaged", why=reason, by=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    save(m)
    return {"id": draft_id, "status": m["status"], "state": state(m)}


def _claim_id(k: dict) -> str:
    return k.get("key") or (k.get("text") or "")[:40]


def _same_json(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _merge_parts(parts: list[dict]) -> tuple[dict, list[dict]]:
    """Union the claims.json parts of several drafts (first draft wins on fields). Returns the merged
    {claims, stakeholders, docs} and the claim clashes (same key, different verdict or evidence)."""
    claims: dict[str, dict] = {}
    clashes: list[dict] = []
    stakeholders: dict[str, dict] = {}
    docs: list = []
    for part in parts:
        for k in part.get("claims") or []:
            kid = _claim_id(k)
            have = claims.get(kid)
            if have is None:
                claims[kid] = k
            elif have.get("verdict") != k.get("verdict") or not _same_json(have.get("evidence"), k.get("evidence")):
                clashes.append({"key": kid, "kept": {"verdict": have.get("verdict"), "evidence": have.get("evidence")},
                                "other": {"verdict": k.get("verdict"), "evidence": k.get("evidence")}})
        for s in part.get("stakeholders") or []:
            sid = s.get("speaker") or s.get("name") or ""
            have = stakeholders.get(sid)
            if have is None:
                stakeholders[sid] = {**s, "searched": list(s.get("searched") or [])}
                continue
            for t in s.get("searched") or []:
                if t not in have["searched"]:
                    have["searched"].append(t)
            for f, v in s.items():
                if f != "searched" and not have.get(f) and v:
                    have[f] = v
        for d in part.get("docs") or []:
            if not any(_same_json(d, x) for x in docs):
                docs.append(d)
    return {"claims": list(claims.values()), "stakeholders": list(stakeholders.values()), "docs": docs}, clashes


def merge(into: str, froms: list[str], text: str | None = None, force: bool = False,
          dry_run: bool = False) -> dict:
    """Fold open drafts to the same recipient into INTO (one compose box per chat).

    Claims union by key (a different verdict or evidence on one key refuses), stakeholders by speaker
    with their searched topics merged, pages, mentions and docs union, the FROM owners become INTO
    contributors. text is the merged message; without it the texts are joined with a blank line and
    verify flags the extra paragraphs. Each FROM is closed as dropped with merged_into; INTO gets
    merged_from and goes stale. dry_run computes the same result and writes nothing."""
    froms = list(dict.fromkeys(froms or []))
    if not froms:
        raise DraftsError("merge needs at least one FROM draft id")
    if into in froms:
        raise DraftsError(f"{into} cannot be merged into itself")
    m = load(into)
    srcs = [load(f) for f in froms]
    for d in [m, *srcs]:
        if d["status"] not in OPEN:
            raise DraftsError(f"{d['id']} is {d['status']}; only open drafts merge")
    odd = [d["id"] + " -> " + d["to"] for d in srcs if d["to"] != m["to"]]
    if odd:
        raise DraftsError(f"all drafts must go to the same recipient ({into} -> {m['to']}); differs: "
                          + ", ".join(odd))
    guard(m, force)
    for d in srcs:
        guard(d, force)
    parts = [claims_of(d) for d in [m, *srcs]]
    merged, clashes = _merge_parts(parts)
    pages = list(m.get("pages") or [])
    mentions = list(m.get("mentions") or [])
    for d in srcs:
        pages += [p for p in d.get("pages") or [] if p not in pages]
        mentions += [x for x in d.get("mentions") or [] if x not in mentions]
    texts = []
    for d in [m, *srcs]:
        f = ddir(d["id"]) / "draft.md"
        if f.exists() and f.read_text().strip():
            texts.append(f.read_text().strip())
    joined = text is None
    new_text = (text if text is not None else "\n\n".join(texts)).rstrip("\r\n") if (text or texts) else None
    plan = {"into": into, "from": froms, "to": m["to"], "claims": merged["claims"],
            "stakeholders": merged["stakeholders"], "docs": merged["docs"], "pages": pages,
            "mentions": mentions, "clashes": clashes, "text": new_text, "text_joined": joined and len(texts) > 1}
    if dry_run:
        return {**plan, "dry_run": True}
    if clashes:
        raise DraftsError("claim clashes (same key, different verdict or evidence); fix one draft first:\n  - "
                          + "\n  - ".join(f"{c['key']}: {c['kept']} vs {c['other']}" for c in clashes))
    d = ddir(into)
    was_verified = bool(m.get("verified_hash"))
    (d / "claims.json").write_text(json.dumps(merged, indent=2) + "\n")
    m["pages"], m["mentions"] = pages, mentions
    m["new_chat"] = bool(m.get("new_chat") or any(s.get("new_chat") for s in srcs))
    if not m.get("group_name"):
        gn = next((x["group_name"] for x in srcs if x.get("group_name")), None)
        if gn:
            m["group_name"] = gn
    if new_text is not None:
        md = d / "draft.md"
        old = md.read_text() if md.exists() else None
        if old is None or old.rstrip("\r\n") != new_text:
            if old is not None and not m.get("revisions"):
                _save_revision(m, old, _who(m.get("owner") or {}), m.get("updated_at"))
            md.write_text(new_text)
            _save_revision(m, new_text, _who(owner()) if os.environ.get("CLAUDE_CODE_SESSION_ID")
                           else {"sessionId": None, "name": "user"})
    if plan["text_joined"]:
        m["merge_text_joined"] = True
    else:
        m.pop("merge_text_joined", None)
    me = os.environ.get("CLAUDE_CODE_SESSION_ID")
    o = m.get("owner") or {}
    contributors = m.setdefault("contributors", [])
    for s in srcs:
        so = s.get("owner") or {}
        sid = so.get("sessionId")
        if sid and sid != o.get("sessionId") and all(c.get("sessionId") != sid for c in contributors):
            contributors.append({**so, "joined_at": now()})
    m["merged_from"] = list(dict.fromkeys([*(m.get("merged_from") or []), *froms]))
    # A staged FROM left its text in the compose box and is dropped below: remember it so stage replaces.
    staged_from = [s["id"] for s in srcs if s["status"] == "staged" or s.get("merged_from_staged")]
    if staged_from:
        m["merged_from_staged"] = True
    _event(m, "merged", by=me, merged_from=froms, staged_from=staged_from)
    if was_verified and content_hash(m) == m["verified_hash"]:
        m["verified_hash"] = "merged"  # nothing changed in the bytes, but the merge must be verified again
    save(m)
    for s in srcs:
        s["status"] = "dropped"
        s["merged_into"] = into
        _event(s, "dropped", reason=f"merged into {into}")
        _event(s, "merged", by=me, merged_into=into)
        save(s)
    return {**plan, "dry_run": False, "state": state(load(into)), "gate": gate(load(into))}


# ---- chat history: what is already in the chat, and was it sent (#166) -----------------

CHAT_SIDECAR = "teams.diarization.json"
CHAT_KIND = "teams-chat"


def _plain(s: str) -> str:
    """Markdown or chat text to comparable plain text: link labels kept, markup and case dropped."""
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s or "")
    s = re.sub(r"</?span\b[^>]*>", "", s, flags=re.I)  # a draft's color spans (#283) post as plain text
    s = re.sub(r"^\s*(?:[-+*]|\d+\.)\s+", "", s, flags=re.M)
    s = re.sub(r"[*_`>#~]", "", s)
    s = re.sub(r"\(\s*<?https?://[^\s)]*>?\s*\)", "", s)  # Teams renders [label](url) as "label (url)"
    s = re.sub(r"https?://\S+", "", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _body(s: str) -> str:
    """_plain without mention marks and without a short greeting before the first comma ("Alex," vs
    "@Alex Rivera Stone,"): what is left is the part the user rarely edits."""
    return re.sub(r"^[^,.:;!?]{1,40},\s*", "", _plain(s).replace("@", ""))


def same_message(draft_text: str, chat_text: str) -> bool:
    """The chat message is this draft as sent. The user may have fixed a typo or two, expanded a name into
    a full-name mention, had a link rendered as "label (url)", or added a sentence before sending (#229):
    a long draft whose body is nearly all inside the message counts too."""
    a, b = _plain(draft_text), _plain(chat_text)
    if not a or not b:
        return False
    if a == b or (len(a) >= 40 and (a[:80] in b or b[:80] in a)):
        return True
    if difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.85:
        return True
    x, y = _body(draft_text), _body(chat_text)
    if len(x) < 60 or len(y) > 3 * len(x):
        return False
    if x in y:
        return True
    sm = difflib.SequenceMatcher(None, x, y, autojunk=False)
    return sum(bl.size for bl in sm.get_matching_blocks() if bl.size >= 4) / len(x) >= 0.9


def _is_draft_text(draft_text: str, x: dict) -> bool:
    """same_message against a chat message, never true for one that is only a file: its text is a label."""
    return not x.get("file_only") and same_message(draft_text, x["text"])


def _self_speakers(sidecar: dict) -> set[str]:
    roles = sidecar.get("roles") or {}
    mine = {s for s, r in roles.items() if r == "self"}
    if not mine:
        try:
            import teams_chat
            mine = {s for s, r in teams_chat.registry_roles().items() if r == "self"}
        except Exception:  # noqa: BLE001 - no registry: nothing counts as ours
            mine = set()
    return mine


_CHAT_SUFFIX = re.compile(r"\s+\(chat [0-9a-f]{4,}\)$")


def same_chat(name: str, chat: str) -> bool:
    """name is the chat, or the chat with the short suffix teams_cache gives a second chat of that
    name ("Name (chat 1a2b3c)", e.g. a group chat titled like the 1:1)."""
    n, want = (name or "").strip().lower(), (chat or "").strip().lower()
    return bool(want) and (n == want or _CHAT_SUFFIX.sub("", n) == want)


def chat_messages(ws: Path, chat: str, since_ms: int | None = None, days: int = 14,
                  thread_id: str | None = None) -> list[dict]:
    """Ingested messages of one chat (chat name case-insensitive, or that name with a "(chat 1a2b3c)"
    suffix, or, given THREAD_ID, any folder recorded with that chat id: ingest can name an untitled
    group by its raw id or by the one member who had posted, #219), oldest first.

    Folders are YYYY-MM-DD-HHMM chat-days, so only the last `days` (or since since_ms) are read."""
    floor_ms = since_ms if since_ms is not None else int((time.time() - days * 86400) * 1000)
    floor_day = datetime.fromtimestamp(floor_ms / 1000).strftime("%Y-%m-%d")
    out: list[dict] = []
    try:
        folders = sorted((p for p in Path(ws).iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}", p.name)),
                         reverse=True)
    except OSError:
        return []
    for f in folders:
        if f.name[:10] < floor_day:
            break
        sc = f / CHAT_SIDECAR
        if not sc.is_file():
            continue
        try:
            data = json.loads(sc.read_text())
        except (OSError, ValueError):
            continue
        src = data.get("source") or {}
        if src.get("kind") != CHAT_KIND:
            continue
        # a folder that records its chat id counts by id alone once the draft's id is known: a 1:1 and a
        # group named alike ("Name" / "Name (chat 1a2b3c)") must not read each other's messages
        if thread_id and src.get("chat_id"):
            if src["chat_id"] != thread_id:
                continue
        elif not same_chat(src.get("chat_name") or "", chat):
            continue
        mine = _self_speakers(data)
        for seg in data.get("segments") or []:
            ms = seg.get("epoch_ms")
            if not isinstance(ms, int) or ms < floor_ms:
                continue
            out.append({"epoch_ms": ms, "at": datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()[:19] + "Z",
                        "speaker": seg.get("speaker"), "self": seg.get("speaker") in mine,
                        "text": seg.get("text") or "", "mid": seg.get("mid") or seg.get("message_id"),
                        "folder": f.name, "edited_ms": seg.get("edited_ms")})
    by_mid = {str(m["mid"]): m for m in out if m.get("mid")}
    for x in _live_chat_messages(ws, chat, floor_ms, thread_id):
        old = by_mid.get(str(x["mid"]))
        if old is None:
            out.append(x)
        elif x.get("edited_ms") and (x["edited_ms"] > (old.get("edited_ms") or 0)):
            old.update(text=x["text"], edited_ms=x["edited_ms"], file_only=bool(x.get("file_only")))  # edited after the last ingest
    return sorted(out, key=lambda x: x["epoch_ms"])


def _live_chat_messages(ws: Path, chat: str, floor_ms: int, thread_id: str | None = None) -> list[dict]:
    """Messages of the chat still only in the Teams desktop app's local cache (not ingested yet).
    Empty when there is no cache; WHOSAID_TEAMS_CACHE=off turns it off."""
    if (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() in ("off", "0", "none"):
        return []
    try:
        import teams_cache
        if not teams_cache._leveldb(teams_cache.cache_dir()).is_dir():
            return []
        if thread_id:  # the chat by its id alone, whatever ingest calls it
            rows = [m for m in teams_cache.messages(thread_id, floor_ms, None, Path(ws)).get("messages") or []
                    if m.get("chat_id") == thread_id]
        else:
            rows = [m for m in teams_cache.messages(chat, floor_ms, None, Path(ws)).get("messages") or []
                    if same_chat(m.get("chat", ""), chat)]
    except Exception:  # noqa: BLE001 - the cache is a bonus, never a reason to fail
        return []
    return [{"epoch_ms": m["epoch_ms"], "at": m["at"], "speaker": m["author"].replace(" ", "_"),
             "self": m["self"], "text": m["text"], "mid": m["message_id"], "folder": "(teams cache)",
             "edited_ms": m.get("edited_ms"), **({"file_only": True} if m.get("file_only") else {})}
            for m in sorted(rows, key=lambda m: m["epoch_ms"])]


def draft_chat_messages(ws: Path, m: dict, since_ms: int | None = None) -> list[dict]:
    """chat_messages for a draft's chat: by its name and, when known, its thread id. A new-chat draft
    has no chat to look up before it is sent: only an id learned after staging (or given) counts (#229)."""
    if m.get("new_chat"):
        tid = str(m["thread_id"]) if m.get("thread_id") and m.get("thread_id_source") in ("learned", "given") else None
    else:
        tid = chat_thread_id(m, ws)
    return chat_messages(ws, m["to"], since_ms=since_ms, thread_id=tid)


def _is_group(to: str) -> bool:
    """TO lists two or more people ("A, B", "A and B", "A, B and C"), the stager's split_members rule."""
    return len([w for w in re.split(r",\s*(?:and\s+)?|\s+and\s+", to or "") if w.strip()]) >= 2


def chat_thread_id(m: dict, ws: Path | None) -> str | None:
    """The Teams thread id of the draft's chat: the draft's own thread_id, else the one chat the Teams
    desktop app's cache names like the draft's recipient. None when there is no cache or the name is
    not exactly one chat (the stager then checks the title instead)."""
    if m.get("group_name"):
        return None  # Q896: a named new group has no chat yet; never steer it into the existing one
    if m.get("thread_id") and not is_preview_id(m["thread_id"]):
        return str(m["thread_id"])
    if (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() in ("off", "0", "none"):
        return _thread_id_from_other_drafts(m)
    try:
        import teams_cache
        if not teams_cache._leveldb(teams_cache.cache_dir()).is_dir():
            return None
        data = teams_cache.load()
        names = teams_cache.name_chats(data, Path(ws) if ws else None)
    except Exception:  # noqa: BLE001 - the cache is a bonus, never a reason to fail
        return _thread_id_from_other_drafts(m)
    return resolve_chat_id(m.get("to") or "", names, data.get("rosters") or {}) or _thread_id_from_other_drafts(m)


def _chat_id_refusal(tid: str | None) -> str | None:
    """Why a draft can't be staged into tid: it is a channel (#317). None for a chat or no id."""
    import teams_channel_target as tct
    return tct.chat_id_refusal(tid)


def _thread_id_from_other_drafts(m: dict) -> str | None:
    """The thread id other drafts to the same recipient were given or staged into, when they all agree."""
    want = (m.get("to") or "").strip().lower()
    if not want:
        return None
    try:
        ids = {str(x["thread_id"]) for x in all_drafts() if x.get("id") != m.get("id") and not x.get("new_chat")
               and (x.get("to") or "").strip().lower() == want and x.get("thread_id")
               and not is_preview_id(x.get("thread_id"))
               and x.get("thread_id_source") in ("given", "staged")}
    except Exception:  # noqa: BLE001
        return None
    return ids.pop() if len(ids) == 1 else None


def resolve_chat_id(to: str, names: dict[str, str], rosters: dict[str, dict]) -> str | None:
    """The one chat id TO means, else None (the stager then checks the title instead).
    1. A chat ingest names TO that its roster fits, or the only one ingest names TO when no roster fits
       TO at all (an alias of the user's own). A group where one person posted is named like the 1:1
       with them, so a 1:1 draft goes to the chat whose roster fits, never to that group.
    2. Else the one chat whose topic, Teams title or member set TO describes (members in any order,
       full or unique first names): an untitled group is never named by a member list anywhere else.
    Several candidates: None, never a guess."""
    import teams_cache
    want = (to or "").strip().lower()
    if not want:
        return None
    ids = [cid for cid, n in names.items() if (n or "").strip().lower() == want]
    hits = [cid for cid, r in rosters.items() if teams_cache.roster_fits(r, to)]
    fit = [cid for cid in ids if cid in hits]
    if len(fit) == 1:
        return fit[0]
    if len(ids) == 1 and not hits:
        return ids[0]  # a name of the user's own ([teams.chat_names]) that no roster contradicts
    if len(ids) > 1:
        return None
    return hits[0] if len(hits) == 1 else None


def _ms(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _draft_text(m: dict) -> str:
    md = ddir(m["id"]) / "draft.md"
    return md.read_text() if md.exists() else ""


def chat_context(ws: Path, m: dict, n: int = 5) -> dict:
    """What the target chat already holds: the newest n ingested messages, our last one, whether
    they replied since, and whether this draft already appears there as ours (already sent)."""
    msgs = draft_chat_messages(ws, m)
    created = _ms(m.get("created_at")) or 0
    sent = next((x for x in reversed(msgs) if x["self"] and x["epoch_ms"] >= created - 300_000
                 and _is_draft_text(_draft_text(m), x)), None)
    ours = next((x for x in reversed(msgs) if x["self"]), None)
    prob = None if sent else probably_sent(ws, m, msgs)
    return {"chat": m["to"], "ingested": len(msgs), "newest_at": msgs[-1]["at"] if msgs else None,
            "recent": [{k: x[k] for k in ("at", "speaker", "self")} | {"text": x["text"][:200],
                        **({"file_only": True} if x.get("file_only") else {})} for x in msgs[-n:]],
            "ours_last_at": ours["at"] if ours else None,
            "reply_since_ours": bool(ours and any(not x["self"] for x in msgs if x["epoch_ms"] > ours["epoch_ms"])),
            "already_sent": {k: sent[k] for k in ("at", "mid", "folder")} if sent else None,
            "probably_sent": prob}


# A rewritten send (#229): the staged text sits in the compose box, so the first message of yours in
# that chat soon after staging is most likely it, even when same_message says no. Never closes a
# draft by itself: sent_check reports it, `mark-sent ID` confirms it. The timing carries the signal;
# the ratio (same metric as same_message) is shown for whoever confirms and only drops one-word noise.
PROBABLY_SENT_WINDOW_MS = 10 * 60_000
PROBABLY_SENT_MIN_RATIO = 0.2


def probably_sent(ws: Path | None, m: dict, msgs: list[dict] | None = None) -> dict | None:
    """{at, mid, folder, ratio, text}: the first own message (a file alone is not one) in the draft's chat at or after staged_at,
    within PROBABLY_SENT_WINDOW_MS of it, that same_message rejects. None without a workspace, a
    staged_at, or such a message."""
    staged = _ms(m.get("staged_at"))
    if ws is None or not staged:
        return None
    if msgs is None:
        msgs = draft_chat_messages(ws, m, since_ms=staged)
    first = next((x for x in msgs if x["self"] and not x.get("file_only") and x["epoch_ms"] >= staged), None)
    if first is None or first["epoch_ms"] > staged + PROBABLY_SENT_WINDOW_MS:
        return None
    text = _draft_text(m)
    if same_message(text, first["text"]):
        return None
    ratio = difflib.SequenceMatcher(None, _plain(text), _plain(first["text"]), autojunk=False).ratio()
    if ratio < PROBABLY_SENT_MIN_RATIO:
        return None
    return {**{k: first.get(k) for k in ("at", "mid", "folder")}, "ratio": round(ratio, 2),
            "minutes_after_staging": round((first["epoch_ms"] - staged) / 60_000, 1), "text": first["text"][:200]}


def _learn_thread_id(ws: Path, m: dict, res: dict) -> None:
    """A staged new-chat group draft has no thread id: Teams makes the chat on send, and ingest names an
    untitled group after a member who posted (or by its id), never "A, B". Learn it from the Teams
    desktop cache: the one cached chat whose roster fits the recipients (teams_cache.roster_fits) and
    whose earliest cached message is at or after staged_at (the cache records no creation time).
    Stored as thread_id_source "learned"; matching is by that id from then on. Several fit: nothing is
    learned and res["not_learned"] says why. No cache: nothing."""
    if not m.get("new_chat") or not _is_group(m.get("to") or "") or m.get("thread_id"):
        return
    staged = _ms(m.get("staged_at"))
    if not staged or (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() in ("off", "0", "none"):
        return
    try:
        import teams_cache
        if not teams_cache._leveldb(teams_cache.cache_dir()).is_dir():
            return
        data = teams_cache.load()
    except Exception:  # noqa: BLE001 - the cache is a bonus, never a reason to fail
        return
    first: dict[str, int] = {}
    for x in data.get("messages") or []:
        cid, ms = x.get("chat_id"), x.get("epoch_ms")
        if cid and isinstance(ms, int):
            first[cid] = min(ms, first.get(cid, ms))
    fits = sorted(cid for cid, r in (data.get("rosters") or {}).items()
                  if teams_cache.roster_fits(r, m["to"]) and first.get(cid, -1) >= staged)
    if len(fits) == 1:
        m["thread_id"], m["thread_id_source"] = fits[0], "learned"
        _event(m, "thread_learned", thread_id=fits[0], by=_actor())
        save(m)
        res["learned"].append({"id": m["id"], "thread_id": fits[0]})
    elif len(fits) > 1:
        res["not_learned"].append({"id": m["id"], "to": m["to"], "candidates": fits,
                                   "why": f"{len(fits)} chats with {m['to']} were created after staging, so "
                                          "nothing was learned; set the right one with whosaid drafts write "
                                          f"{m['id']} --thread-id ID"})


def sent_check(ws: Path, draft_id: str | None = None, backfill: bool = False, by: str | None = None) -> dict:
    """Mark staged drafts sent once the ingested chat shows them as our message after staging, and staged
    edits saved once the sent message (by id) holds the new text or Teams marks it edited.
    backfill: also give sent drafts that have no recorded message (closed by hand) the one the chat holds,
    changing nothing else (#228). by: who runs the check ("watcher"), else the agent session."""
    def wanted(m: dict) -> bool:
        return m["status"] == "staged" or _edit_open(m) or (backfill and _needs_backfill(m))
    todo = [load(draft_id)] if draft_id else [m for m in all_drafts() if wanted(m)]
    res: dict = {"sent": [], "still_staged": [], "edited": [], "edit_not_seen": [], "probably_sent": [],
                 "learned": [], "not_learned": [],
                 "note": "a draft stays staged until its chat is ingested again (whosaid teams ingest)"}
    if backfill:
        res["backfilled"], res["not_found"] = [], []
    for m in todo:
        if _edit_open(m):
            _check_edit(ws, m, res, by)
            continue
        if backfill and _needs_backfill(m):
            _backfill(ws, m, res, by)
            continue
        if m["status"] != "staged":
            res["still_staged"].append({"id": m["id"], "why": f"is {m['status']}, not staged"})
            continue
        _learn_thread_id(ws, m, res)
        since = (_ms(m.get("staged_at")) or _ms(m.get("created_at")) or 0) - 300_000
        msgs = draft_chat_messages(ws, m, since_ms=since)
        hit = next((x for x in msgs if x["self"] and _is_draft_text(_draft_text(m), x)), None)
        prob = None if hit else probably_sent(ws, m, msgs)
        if prob:  # reported, never closed: `mark-sent ID` confirms it and stores this message
            res["probably_sent"].append({"id": m["id"], "to": m["to"], **prob,
                                         "confirm": f"whosaid drafts mark-sent {m['id']}"})
            continue
        if not hit:
            res["still_staged"].append({"id": m["id"], "to": m["to"], "why": f"not in the {len(msgs)} ingested "
                                        f"message(s) of {m['to']} since staging"})
            continue
        _mark_sent(m, hit, "check", by)
        save(m)
        res["sent"].append({"id": m["id"], "to": m["to"], **m["sent_message"]})
    return res


def _needs_backfill(m: dict) -> bool:
    return m["status"] == "sent" and not (m.get("sent_message") or {}).get("mid")


def _backfill(ws: Path, m: dict, res: dict, by: str | None) -> None:
    """The message a draft closed by hand went out as, recorded; status, text and edit baseline untouched."""
    hit, err = _find_quietly(ws, m)
    if not hit or not hit.get("mid"):
        res["not_found"].append({"id": m["id"], "to": m["to"], **({"error": err} if err else {})})
        return
    m["sent_message"] = {k: hit.get(k) for k in ("at", "mid", "folder")}
    _event(m, "backfilled", message=m["sent_message"], by=_actor(by))
    save(m)
    res["backfilled"].append({"id": m["id"], "to": m["to"], **m["sent_message"]})


def _edit_open(m: dict) -> bool:
    """A staged edit the chat hasn't shown saved yet."""
    e = (m.get("edits") or [None])[-1]
    return m["status"] == "sent" and bool(e) and not e.get("edited_at")


def _check_edit(ws: Path, m: dict, res: dict, by: str | None = None) -> None:
    e = m["edits"][-1]
    since = (_ms((m.get("sent_message") or {}).get("at")) or _ms(e.get("staged_at")) or 0) - 300_000
    x = next((x for x in draft_chat_messages(ws, m, since_ms=since) if e.get("mid") and str(x.get("mid")) == str(e["mid"])),
             None)
    staged_ms = _ms(e.get("staged_at")) or 0
    if x is None:
        res["edit_not_seen"].append({"id": m["id"], "to": m["to"], "why": f"message {e.get('mid')} is not in the "
                                     f"ingested {m['to']} chat"})
        return
    if x.get("file_only"):  # edited down to only a file: that is not the correction, and its label isn't typed text
        res["edit_not_seen"].append({"id": m["id"], "to": m["to"], "why": "the message now holds only a file, no text"})
        return
    # Teams' edit time is the proof; without one, the new text (and not the old) in that message
    flagged = bool(x.get("edited_ms")) and x["edited_ms"] >= staged_ms - 60_000
    def near(a: str) -> float:
        return difflib.SequenceMatcher(None, _plain(a), _plain(x["text"]), autojunk=False).ratio()
    by_text = (_plain(e["to_text"]) != _plain(e["from_text"]) and _is_draft_text(e["to_text"], x)
               and near(e["to_text"]) > near(e["from_text"]))
    if not (flagged or by_text):
        res["edit_not_seen"].append({"id": m["id"], "to": m["to"], "why": "the message still holds the old text "
                                     "(not saved in Teams yet, or the chat not ingested since)"})
        return
    # Teams' own edit time when it flagged this edit; seen by its text only, the time it was first seen here
    # (the message's own "at" is when it was first SENT, before the edit was even staged)
    e["edited_at"] = (datetime.fromtimestamp(x["edited_ms"] / 1000, timezone.utc).isoformat()[:19] + "Z"
                      if flagged else now())
    e["edited_at_source"] = "teams" if flagged else "seen"
    e["seen_text"] = x["text"]
    if e.get("hash") == edit_hash(m):  # the outbox still holds what was saved: that is the new baseline
        m["sent_edit_hash"], m["sent_text"] = e["hash"], e["to_text"]
    _event(m, "edited", n=e["n"], mid=e.get("mid"), edited_at=e["edited_at"], by=_actor(by))
    save(m)
    res["edited"].append({"id": m["id"], "to": m["to"], "n": e["n"], "mid": e.get("mid"), "edited_at": e["edited_at"]})


# ---- review page ------------------------------------------------------------------------

# ---- audit: a send that was edited or went to another chat (#232) -------------------------
# The same-chat checks above (sent_check, probably_sent) never look outside the draft's own chat. audit
# reads every chat (the workspace's ingested chat-days and the Teams desktop cache) for your own messages
# since the draft was first staged and scores each against the draft. Read-only: it never closes a draft
# (mark-sent ID --message MID confirms one), never learns a thread id, never saves.
#
# Score: the whole-text ratio (same metric as same_message), the share of the draft's sentences found
# nearly whole in the message (kept vs dropped), and the draft's distinctive tokens (links, #123 refs,
# commit shas, code spans) the message repeats. _plain drops links, so the ratio alone is loose: same-topic
# messages with the same link score 0.4 to 0.6 with no sentence in common (measured), so the tiers lean on
# the sentences kept:
#   exact     same_message says yes
#   strong    kept share >= 0.5, or ratio >= 0.75, or a shared token and kept share >= 0.3
#   moderate  kept share >= 0.3, or ratio >= 0.5 with a shared token or any sentence kept; counts only in
#             the target chat or a chat holding a recipient (no timing signal across chats)
# The restage guard takes exact and strong only.
AUDIT_KEPT = 0.8  # a draft sentence is kept when this share of it is inside the message
AUDIT_SLACK_MS = 300_000
_TIERS = {"exact": 3, "strong": 2, "moderate": 1}
_TOKEN_RES = (re.compile(r"https?://[^\s)\]>]+"),
              re.compile(r"(?<![\w#&])#\d{2,}\b"),
              re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"),
              re.compile(r"`([^`\n]{3,})`"))


def _cache_off() -> bool:
    return (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() in ("off", "0", "none")


def distinctive_tokens(text: str) -> list[str]:
    """Links, PR or issue refs (#123), commit shas and code spans of a draft's raw markdown, in order."""
    out: list[str] = []
    for rx in _TOKEN_RES:
        for x in rx.finditer(text or ""):
            t = (x.group(1) if rx.groups else x.group(0)).rstrip(".,;:!?").strip()
            if t and t not in out:
                out.append(t)
    return out


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", _plain(text)) if len(s) >= 8]


def _covered(s: str, b: str) -> float:
    if s in b:
        return 1.0
    sm = difflib.SequenceMatcher(None, s, b, autojunk=False)
    return sum(bl.size for bl in sm.get_matching_blocks() if bl.size >= 4) / len(s)


def audit_score(texts: list[str], msg_text: str) -> dict | None:
    """The best score of any of TEXTS (a draft's current text and revisions) against one chat message:
    {tier, ratio, kept_share, kept, dropped, shared_tokens}; tier None when it is no match at all."""
    best = None
    b = _plain(msg_text)
    low = (msg_text or "").lower()
    for t in texts:
        a = _plain(t)
        if not a or not b:
            continue
        ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
        sents = _sentences(t)
        kept = [s for s in sents if _covered(s, b) >= AUDIT_KEPT]
        share = sum(len(s) for s in kept) / (sum(len(s) for s in sents) or 1)
        shared = [k for k in distinctive_tokens(t) if k.lower() in low]
        top = max(ratio, share)
        if same_message(t, msg_text):
            tier = "exact"
        elif share >= 0.5 or ratio >= 0.75 or (shared and share >= 0.3):
            tier = "strong"
        elif share >= 0.3 or (ratio >= 0.5 and (shared or share > 0)):
            tier = "moderate"
        else:
            tier = None
        s = {"tier": tier, "ratio": round(ratio, 2), "kept_share": round(share, 2), "kept": kept,
             "dropped": [x for x in sents if x not in kept], "shared_tokens": shared}
        if best is None or (_TIERS.get(tier, 0), top) > (_TIERS.get(best["tier"], 0),
                                                         max(best["ratio"], best["kept_share"])):
            best = s
    return best


def _chat_key(chat_id: str | None, name: str) -> str:
    return chat_id or "name:" + (name or "").strip().lower()


def _people(name: str) -> list[str]:
    """The people a chat name lists, minus a raw thread id and the "(chat 1a2b3c)" suffix."""
    n = _CHAT_SUFFIX.sub("", name or "").strip()
    if not n or n.startswith("19:"):
        return []
    return [w.strip() for w in re.split(r",\s*(?:and\s+)?|\s+and\s+", n) if w.strip()]


def all_chat_messages(ws: Path, since_ms: int) -> dict:
    """Every chat the workspace and the Teams desktop cache hold, for audit: {messages, chats, notes}.
    messages: each message since since_ms, with chat (name), chat_key, chat_id; chats: chat_key -> {name,
    chat_id, members (set), newest_ms (any author, the cache's whole history; the workspace's from the
    folders read)}; notes: what could not be read. The cache is a bonus: no cache or a read error is a note."""
    floor_day = datetime.fromtimestamp(since_ms / 1000).strftime("%Y-%m-%d")
    msgs: list[dict] = []
    chats: dict[str, dict] = {}
    notes: list[str] = []

    def chat(key: str, name: str, cid: str | None) -> dict:
        c = chats.setdefault(key, {"name": name, "chat_id": cid, "members": set(), "newest_ms": 0})
        c["members"].update(_people(name))
        return c
    try:
        folders = sorted((p for p in Path(ws).iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}", p.name)),
                         reverse=True)
    except OSError:
        folders = []
        notes.append(f"workspace {ws} could not be read")
    for f in folders:
        if f.name[:10] < floor_day:
            break
        sc = f / CHAT_SIDECAR
        if not sc.is_file():
            continue
        try:
            data = json.loads(sc.read_text())
        except (OSError, ValueError):
            continue
        src = data.get("source") or {}
        if src.get("kind") != CHAT_KIND:
            continue
        name, cid = src.get("chat_name") or "", src.get("chat_id") or None
        key = _chat_key(cid, name)
        c = chat(key, name, cid)
        mine = _self_speakers(data)
        for seg in data.get("segments") or []:
            ms = seg.get("epoch_ms")
            if not isinstance(ms, int):
                continue
            spk = seg.get("speaker") or ""
            if spk and spk not in mine:
                c["members"].add(spk.replace("_", " "))
            c["newest_ms"] = max(c["newest_ms"], ms)
            if ms < since_ms:
                continue
            msgs.append({"epoch_ms": ms, "at": datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()[:19] + "Z",
                         "speaker": spk, "self": spk in mine, "text": seg.get("text") or "",
                         "mid": seg.get("mid") or seg.get("message_id"), "folder": f.name, "chat": name,
                         "chat_id": cid, "chat_key": key})
    seen = {str(x["mid"]) for x in msgs if x.get("mid")}
    if _cache_off():
        notes.append("Teams cache not read (WHOSAID_TEAMS_CACHE=off): only ingested chats were searched")
        return {"messages": sorted(msgs, key=lambda x: x["epoch_ms"]), "chats": chats, "notes": notes}
    try:
        import teams_cache
        if not teams_cache._leveldb(teams_cache.cache_dir()).is_dir():
            raise FileNotFoundError("no Teams desktop cache on this machine")
        data = teams_cache.load()
        try:
            names = teams_cache.name_chats(data, Path(ws)) or {}
        except Exception:  # noqa: BLE001 - names are a bonus too
            names = {}
    except Exception as e:  # noqa: BLE001 - the cache is a bonus, never a reason to fail
        notes.append(f"Teams cache not read ({type(e).__name__}: {e}): only ingested chats were searched")
        return {"messages": sorted(msgs, key=lambda x: x["epoch_ms"]), "chats": chats, "notes": notes}
    by_name = {c["name"].strip().lower(): k for k, c in chats.items() if k.startswith("name:")}
    rosters = data.get("rosters") or {}
    for x in data.get("messages") or []:
        cid, ms = x.get("chat_id"), x.get("epoch_ms")
        if not cid or not isinstance(ms, int):
            continue
        name = names.get(cid) or ((data.get("chats") or {}).get(cid) or {}).get("name") or cid
        key = cid if cid in chats else by_name.get(name.strip().lower(), cid)
        c = chat(key, name, cid)
        c["chat_id"] = c["chat_id"] or cid
        c["members"].update((rosters.get(cid) or {}).get("members") or [])
        c["newest_ms"] = max(c["newest_ms"], ms)
        mid = x.get("message_id")
        if ms < since_ms or (mid and str(mid) in seen):
            continue
        seen.add(str(mid))
        msgs.append({"epoch_ms": ms, "at": datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()[:19] + "Z",
                     "speaker": (x.get("author") or "").replace(" ", "_"), "self": bool(x.get("self")),
                     "text": x.get("text") or "", "mid": mid, "folder": "(teams cache)", "chat": c["name"],
                     "chat_id": cid, "chat_key": key, **({"file_only": True} if x.get("file_only") else {})})
    return {"messages": sorted(msgs, key=lambda x: x["epoch_ms"]), "chats": chats, "notes": notes}


def _audit_floor(m: dict) -> int:
    """Where audit starts reading: the first time the draft was staged (a restage moves staged_at past a
    send made after the first stage), else its creation, minus a little slack."""
    firsts = [_ms(e.get("at")) for e in m.get("history") or [] if e.get("event") == "staged"]
    t = min([x for x in firsts if x] or [_ms(m.get("staged_at")) or _ms(m.get("created_at")) or 0])
    return t - AUDIT_SLACK_MS


def _target(m: dict, ws: Path):
    """(thread id or None, predicate chat -> is the draft's own chat), the chat draft_chat_messages reads:
    by thread id when known (a new-chat draft: only a learned or given one), else by name."""
    if m.get("new_chat"):
        tid = str(m["thread_id"]) if m.get("thread_id") and m.get("thread_id_source") in ("learned", "given") else None
    else:
        try:
            tid = chat_thread_id(m, ws)
        except Exception:  # noqa: BLE001
            tid = None

    def is_target(c: dict) -> bool:
        if tid and c.get("chat_id"):
            return c["chat_id"] == tid
        return same_chat(c.get("name") or "", m["to"])
    return tid, is_target


def _who_is_in(to: str, members) -> tuple[list[str], list[str]]:
    """(recipients of TO in the chat, recipients not in it), by full name or a unique first name."""
    have = [x.strip().lower() for x in members if x]
    rin, rout = [], []
    for r in _people(to) or [to]:
        w = r.strip().lower()
        hit = w in have or len([h for h in have if h.startswith(w + " ") or w.startswith(h + " ")]) == 1
        (rin if hit else rout).append(r)
    return rin, rout


def _claimed(exclude_id: str) -> dict[str, str]:
    """message id -> the other draft whose recorded send it is."""
    out = {}
    for d in all_drafts():
        mid = (d.get("sent_message") or {}).get("mid")
        if mid and d["id"] != exclude_id:
            out[str(mid)] = d["id"]
    return out


def _sibling_send(pool: dict, ws: Path, m: dict, x: dict, c: dict) -> dict | None:
    """Another staged draft (or one sent without a recorded message) whose own chat is X's chat and which X
    is, word for word: X is that draft's send, not evidence for M. Targets are memoized on the pool."""
    memo = pool.setdefault("_sibs", None)
    if memo is None:
        memo = pool["_sibs"] = []
        for d in all_drafts():
            if d["id"] == m["id"] or not (d["status"] == "staged" or (d["status"] == "sent" and not
                                                                     (d.get("sent_message") or {}).get("mid"))):
                continue
            try:
                memo.append((d, _target(d, ws)[1], _draft_text(d)))
            except Exception:  # noqa: BLE001
                continue
    for d, is_target, text in memo:
        if d["id"] != m["id"] and is_target(c) and text.strip() and same_message(text, x["text"]):
            return d
    return None


def _newest_older(ws: Path, is_target, before_day: str) -> int | None:
    """The newest message of the target chat in workspace folders older than before_day (newest first)."""
    try:
        folders = sorted((p for p in Path(ws).iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}", p.name)
                          and p.name[:10] < before_day), reverse=True)
    except OSError:
        return None
    for f in folders:
        try:
            data = json.loads((f / CHAT_SIDECAR).read_text())
        except (OSError, ValueError):
            continue
        src = data.get("source") or {}
        if src.get("kind") != CHAT_KIND or not is_target({"name": src.get("chat_name"), "chat_id": src.get("chat_id")}):
            continue
        ms = [s["epoch_ms"] for s in data.get("segments") or [] if isinstance(s.get("epoch_ms"), int)]
        if ms:
            return max(ms)
    return None


def _day(ms: int) -> str:
    """Local calendar day, like chat-day folders (teams_chat.local_dt) and the audit floor (#237)."""
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d")


def audit_one(ws: Path, m: dict, pool: dict, tiers: tuple[str, ...] = ("exact", "strong", "moderate")) -> dict:
    """One draft's verdict against POOL (all_chat_messages): sent | probably sent, edited | sent elsewhere |
    not sent, with the message, its score, the recipients in that chat, and what was excluded."""
    floor = _audit_floor(m)
    staged = _ms(m.get("staged_at")) or floor + AUDIT_SLACK_MS
    texts = [_draft_text(m)] + [revision_text(m, r["n"]) for r in revisions(m)]
    texts = [t for i, t in enumerate(texts) if t.strip() and t not in texts[:i]]
    tid, is_target = _target(m, ws)
    claimed = _claimed(m["id"])
    chats = pool["chats"]
    cands, excluded = [], []
    for x in pool["messages"]:
        if not x["self"] or x.get("file_only") or x["epoch_ms"] < floor:
            continue
        sc = audit_score(texts, x["text"])
        if not sc or sc["tier"] not in tiers:
            continue
        c = chats.get(x["chat_key"]) or {"name": x["chat"], "chat_id": x["chat_id"], "members": set()}
        msg = {k: x.get(k) for k in ("mid", "at", "chat", "chat_id", "folder")} | {"text": x["text"][:300]}
        other = claimed.get(str(x.get("mid")))
        if other:  # another draft's recorded send is never evidence for this one
            excluded.append({**msg, "draft": other, "why": f"matches draft {other}'s send"})
            continue
        sib = None if is_target(c) else _sibling_send(pool, ws, m, x, c)
        if sib:  # word for word another staged draft, in that draft's own chat: its send, not recorded yet
            excluded.append({**msg, "draft": sib["id"], "why": f"matches draft {sib['id']}'s send (in its chat, "
                             f"{sib['status']}; mark-sent --check records it)"})
            continue
        here = is_target(c)
        rin, rout = _who_is_in(m["to"], c["members"])
        if sc["tier"] == "moderate" and not here and not rin:
            continue
        cands.append({"x": x, "msg": msg, "score": sc, "here": here, "rin": rin, "rout": rout})
    row: dict = {"id": m["id"], "to": m["to"], "status": m["status"], "staged_at": m.get("staged_at"),
                 "new_chat": bool(m.get("new_chat")), "excluded": excluded}
    if cands:
        # the draft's own chat wins when it holds a strong match; then tier, then the closer text
        best = max(cands, key=lambda k: (k["here"] and _TIERS[k["score"]["tier"]] >= 2,
                                         _TIERS[k["score"]["tier"]], k["here"],
                                         max(k["score"]["ratio"], k["score"]["kept_share"]), k["x"]["epoch_ms"]))
        sc = best["score"]
        exact = sc["tier"] == "exact"
        row["verdict"] = ("sent" if exact else "probably sent, edited") if best["here"] else "sent elsewhere"
        row.update(message=best["msg"], edited=not exact, tier=sc["tier"], ratio=sc["ratio"],
                   kept_share=sc["kept_share"], kept=sc["kept"], dropped=sc["dropped"],
                   shared_tokens=sc["shared_tokens"], recipients_in=best["rin"], recipients_not_in=best["rout"],
                   minutes_after_staging=round((best["x"]["epoch_ms"] - staged) / 60_000, 1),
                   others=[{**k["msg"], "tier": k["score"]["tier"]} for k in cands if k is not best][:5],
                   confirm=f"whosaid drafts mark-sent {m['id']} --message {best['msg']['mid']}")
        return row
    # not sent: what was searched, our last message in the target chat, and how much the cache holds
    searched = {c["name"] for k, c in chats.items()
                if any(x["chat_key"] == k and x["epoch_ms"] >= floor for x in pool["messages"])}
    targets = [c for c in chats.values() if is_target(c)]
    has_target = bool(tid) or not m.get("new_chat") or bool(targets)
    if has_target:
        searched.add(m["to"])
    own = [x for x in pool["messages"] if x["self"] and x["epoch_ms"] >= floor
           and is_target(chats.get(x["chat_key"]) or {"name": x["chat"], "chat_id": x["chat_id"]})]
    newest = max([c["newest_ms"] for c in targets] or [0]) or None
    if has_target and not newest:
        newest = _newest_older(ws, is_target, datetime.fromtimestamp(floor / 1000).strftime("%Y-%m-%d"))
    if not has_target:
        caveat = ("a new chat with no thread id learned yet: there is no target chat to read, so a send that "
                  "started a new chat can't be ruled out until it is ingested")
    elif newest and newest >= staged:
        caveat = None
    elif newest:
        caveat = (f"cache has no messages in this chat since {_day(newest)}: can't rule out a send from another "
                  "device")
    else:
        caveat = "cache has no messages in this chat at all: can't rule out a send from another device"
    row.update(verdict="not sent", message=None, chats_searched=sorted(searched),
               last_own_in_target={k: own[-1].get(k) for k in ("mid", "at", "chat", "folder")} | {
                   "text": own[-1]["text"][:200]} | (
                       {"file_only": True} if own[-1].get("file_only") else {}) if own else None,
               coverage={"target": m["to"] if has_target else None, "thread_id": tid,
                         "newest_at": (datetime.fromtimestamp(newest / 1000, timezone.utc).isoformat()[:19] + "Z")
                         if newest else None, "caveat": caveat, "notes": pool["notes"]})
    return row


def _hours(s) -> float | None:
    """48, "48h", "2d", "90m" -> hours."""
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return float(s)
    x = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([mhd]?)\s*", str(s).lower())
    if not x:
        raise DraftsError(f"--staged-before {s!r}: use a number of hours or 90m, 48h, 2d")
    return float(x.group(1)) * {"m": 1 / 60, "h": 1, "d": 24, "": 1}[x.group(2)]


def audit(ws: Path, draft_id: str | None = None, staged_before=None) -> dict:
    """Search every chat for each draft's send (#232): DRAFT_ID (any status), else every staged draft,
    those staged more than STAGED_BEFORE ago (48, "48h", "2d") when given. Read-only: never closes a
    draft. Returns {drafts: [one verdict row each], notes}."""
    h = _hours(staged_before)
    if draft_id:
        todo = [load(draft_id)]
    else:
        cut = None if h is None else time.time() * 1000 - h * 3_600_000
        todo = [m for m in all_drafts() if m["status"] == "staged"
                and (cut is None or (_ms(m.get("staged_at")) or 0) < cut)]
    if not todo:
        return {"drafts": [], "notes": [], "note": "no staged drafts" + (f" staged over {staged_before} ago" if h else "")}
    pool = all_chat_messages(Path(ws), min(_audit_floor(m) for m in todo))
    return {"drafts": [audit_one(Path(ws), m, pool) for m in todo], "notes": pool["notes"]}


def _new_chat_sent_guard(wsp: Path, m: dict) -> dict | None:
    """Before staging a new-chat draft: its text already went out in some chat (exact or strong match,
    never another draft's send), so a new chat would send it twice. That audit row, else None."""
    try:
        pool = all_chat_messages(wsp, _audit_floor(m))
        row = audit_one(wsp, m, pool, tiers=("exact", "strong"))
    except Exception:  # noqa: BLE001 - a guard that can't read the chats stages as before
        return None
    return row if row.get("message") else None


def _message_by_id(wsp: Path, m: dict, mid: str) -> dict | None:
    """The message MID in any chat the workspace or the cache holds since a day before the draft was made."""
    since = min(_audit_floor(m), (_ms(m.get("created_at")) or 0) - AUDIT_SLACK_MS) - 86_400_000
    return next((x for x in all_chat_messages(wsp, since)["messages"] if str(x.get("mid")) == str(mid)), None)


def html_page(out: str | None = None, include_closed: bool = False) -> dict:
    """One self-contained page listing the drafts: recipient, state, owner, last update, text."""
    rows = [m for m in all_drafts() if include_closed or m["status"] in OPEN]
    esc = htmllib.escape
    cards = []
    for m in sorted(rows, key=lambda d: d.get("updated_at") or "", reverse=True):
        s = summary(m)
        pages = "".join(f'<li><a href="file://{esc(p)}">{esc(Path(p).name)}</a></li>' for p in s["pages"])
        extra = []
        if s["mentions"]:
            extra.append("mentions: " + esc(", ".join(s["mentions"])))
        if s["contributors"]:
            extra.append("also written by: " + esc(", ".join(c.get("name") or (c.get("sessionId") or "?")[:8]
                                                              for c in s["contributors"])))
        cards.append(
            f'<section class="d"><h2>{esc(s["to"])} <span class="st">{esc(s["state"])}</span></h2>'
            f'<p class="meta">{esc(s["id"])} &middot; owner {esc(s["owner_line"])} &middot; updated '
            f'{esc((s["updated_at"] or "")[:16].replace("T", " "))} &middot; rev {s["revisions"]}'
            + "".join(f" &middot; {x}" for x in extra) + "</p>"
            f'<pre>{esc(_draft_text(m)) or "(no text yet)"}</pre>'
            + (f"<ul>{pages}</ul>" if pages else "")
            + f'<p class="cmd">whosaid drafts show {esc(s["id"])}</p></section>')
    body = "".join(cards) or "<p>The outbox is empty.</p>"
    doc = ("<!doctype html><html><head><meta charset=utf-8><title>Drafts outbox: open drafts</title><style>"
           "body{font:15px/1.45 system-ui,sans-serif;max-width:860px;margin:2em auto;padding:0 1em;color:#222}"
           ".d{border:1px solid #ddd;border-radius:8px;padding:.6em 1em;margin:1em 0}"
           "h2{font-size:1.1em;margin:.2em 0}.st{font-weight:normal;font-size:.85em;background:#eef;"
           "border-radius:4px;padding:1px 6px}.meta,.cmd{color:#666;font-size:.85em}.cmd{font-family:monospace}"
           "pre{white-space:pre-wrap;background:#fafafa;padding:.6em;border-radius:6px}"
           f"</style></head><body><h1>Drafts outbox</h1><p class=meta>{len(rows)} draft(s), "
           f"written {esc(now()[:16].replace('T', ' '))} UTC</p>{body}</body></html>\n")
    path = Path(out).expanduser() if out else root() / "outbox.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc)
    return {"path": str(path), "drafts": len(rows)}


# ---- stakeholders and staleness (the whosaid part) ----------------------------------

def _meeting_time(folder: str) -> datetime | None:
    """Meeting folders are YYYY-MM-DD-HHMM[-n] in local time."""
    mt = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:-(\d{2})(\d{2}))?", folder or "")
    if not mt:
        return None
    y, mo, d, hh, mm = mt.groups()
    return datetime(int(y), int(mo), int(d), int(hh or 0), int(mm or 0)).astimezone()


def _search(ws: Path, q: str, k: int, speaker: str | None = None):
    import search
    engine, hits, _fallback = search.query(ws, q, mode="hybrid", speaker=speaker, k=k)
    return engine, hits


def _norm(name: str) -> str:
    return re.sub(r"[^a-z ]", "", name.replace("_", " ").lower()).strip()


def git_authors(repo: str, paths: list[str], since: str = "6 months ago") -> dict[str, int]:
    try:
        out = subprocess.run(["git", "-C", repo, "log", f"--since={since}", "--format=%an", "--", *(paths or ["."])],
                             capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise DraftsError(f"git log in {repo} took over 30s; narrow --path or leave out --repo") from None
    except OSError as exc:
        raise DraftsError(f"git log in {repo} could not run: {exc}") from None
    if out.returncode != 0:
        raise DraftsError(f"git log failed in {repo}: {out.stderr.strip()[:200]}")
    counts: dict[str, int] = {}
    for a in out.stdout.splitlines():
        if a.strip():
            counts[a.strip()] = counts.get(a.strip(), 0) + 1
    return counts


def stakeholders(ws: Path, topics: list[str], repo: str | None = None, paths: list[str] | None = None,
                 k: int = 25, exclude: list[str] | None = None, half_life_days: float = 90.0) -> dict:
    """Rank who has spoken about these topics (search rank x recency), plus who changed the files."""
    topics = [t.strip() for t in topics if t and t.strip()]
    if not topics:
        raise DraftsError("need at least one topic")
    skip = {_norm(x) for x in exclude or []}
    now_dt = datetime.now().astimezone()
    people: dict[str, dict] = {}
    engines = set()
    for t in topics:
        engine, hits = _search(ws, t, k)
        engines.add(engine)
        # Reciprocal rank, not h.score: exact, meaning and hybrid hits score on different
        # scales (exact can be 0.0), but every engine returns best first.
        for rank, h in enumerate(hits):
            spk = h.speaker or ""
            if not spk or UNNAMED.match(spk) or _norm(spk) in skip:
                continue
            when = _meeting_time(h.meeting)
            age = max(0.0, (now_dt - when).total_seconds() / 86400) if when else 365.0
            w = 1.0 / (rank + 1) * 0.5 ** (age / half_life_days)
            p = people.setdefault(spk, {"speaker": spk, "weight": 0.0, "hits": 0, "topics": [], "newest": None,
                                        "git_commits": 0})
            p["weight"] += w
            p["hits"] += 1
            if t not in p["topics"]:
                p["topics"].append(t)
            if p["newest"] is None or h.meeting > p["newest"]["meeting"]:
                p["newest"] = {"meeting": h.meeting, "t_str": h.t_str, "text": (h.text or "")[:200]}
    authors: dict[str, int] = {}
    if repo:
        authors = git_authors(repo, paths or [])
        known = {_norm(s): s for s in people}
        import search
        try:
            conn = search.open_index(ws)
            try:
                for (s,) in conn.execute("SELECT DISTINCT speaker FROM seg"):
                    known.setdefault(_norm(s or ""), s)
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - an unreadable index only loses the git match
            pass
        for a, n in authors.items():
            na = _norm(a)
            if not na or na in skip:
                continue
            spk = known.get(na) or next((s for kn, s in known.items() if kn and (kn.startswith(na) or na.startswith(kn))), None)
            key = spk or a
            p = people.setdefault(key, {"speaker": spk, "weight": 0.0, "hits": 0, "topics": [], "newest": None,
                                        "git_commits": 0})
            p["git_commits"] += n
            p.setdefault("git_author", a)
    total_commits = sum(authors.values()) or 1
    for p in people.values():
        p["score"] = round(p["weight"] + 2.0 * p["git_commits"] / total_commits, 4)
        p["weight"] = round(p["weight"], 4)
        name = p.get("speaker") or p.get("git_author")
        why = []
        if p["hits"]:
            why.append(f"{p['hits']} hit(s) on {', '.join(p['topics'])}")
        if p["git_commits"]:
            why.append(f"{p['git_commits']} of {total_commits} commits on the paths")
        p["name"] = (name or "").replace("_", " ")
        p["why"] = "; ".join(why)
    ranked = sorted(people.values(), key=lambda p: -p["score"])
    return {"topics": topics, "engine": "/".join(sorted(engines)), "stakeholders": ranked,
            "next": "add the people who matter to the draft's stakeholders[] with the topics you searched"}


# ---- outbox hygiene sweep (#246) -------------------------------------------------------
# Read-only: never adopts, drops or saves. Per open draft it reports an owner session that is gone
# (orphaned), claims and text that presume a PR or ticket is still pending (or already done) when its
# real state says otherwise (fact_stale), drafts open past [drafts] open_ttl_days (aged_out), and the
# rival group to the same recipient with why `new` did not join them and the merge call that folds them.

OPEN_TTL_DAYS = 7.0
FACT_TIMEOUT_S = 15
_PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
_MD_LINK = re.compile(r"\[([^\]\n]{1,80})\]\((\S+?)\)")
_PR_BARE = re.compile(r"(?<![\w/&#])#(\d{1,6})\b")
_TICKET_DEFAULT = r"\b[A-Z][A-Z0-9]{1,9}[#-]\d{2,}\b"
_PENDING_HINT = re.compile(
    r"\bonce\b|\bwhen\b[^.;]*\b(?:lands?|merges?|goes in)\b|\bafter\b[^.;]*\blands?\b|\bis open\b|\bstill open\b|"
    r"\bopen with\b|\bapprovals?\b|\bwaiting\b|\bpending\b|\bneeds? (?:a |another )?review|\bready to merge\b|"
    r"\bto land\b|\blands\b|\bmerges\b|\bnot (?:yet )?merged\b|\bunmerged\b|\bcan go to done\b|\bcan (?:be )?close|\bto close\b|"
    r"\bin progress\b|\bstill (?:needs|waiting)\b|\bblocked\b", re.I)
_DONE_HINT = re.compile(r"\balready\b|\bmerged\b|\blanded\b|\bis (?:on|in) (?:develop|main|master|release|prod)\b|"
                        r"\bis done\b|\bclosed\b|\bresolved\b|\bshipped\b", re.I)


def open_ttl_days(ws=None) -> float:
    """[drafts] open_ttl_days of the workspace's whosaid.toml (default 7); a bad value is the default."""
    wsp = _voice_ws(ws)
    if wsp is None or not (wsp / "whosaid.toml").is_file():
        return OPEN_TTL_DAYS
    try:
        from wsconfig import load_config
        v = float((load_config(wsp).get("drafts") or {}).get("open_ttl_days", OPEN_TTL_DAYS))
    except Exception:  # noqa: BLE001 - a sweep never fails on a config value
        return OPEN_TTL_DAYS
    return v if v > 0 else OPEN_TTL_DAYS


def always_merge(ws=None) -> bool:
    """[drafts] always_merge (default true, #246): verify skips the word-limit warning on a merged draft.
    It never overrides separate/--new, which always makes a second draft (#279)."""
    v = _drafts_cfg(ws).get("always_merge", True)
    return v if isinstance(v, bool) else str(v).strip().lower() not in ("false", "0", "no", "off")


def _drafts_cfg(ws=None) -> dict:
    wsp = _voice_ws(ws)
    if wsp is None or not (wsp / "whosaid.toml").is_file():
        return {}
    try:
        from wsconfig import load_config
        return dict(load_config(wsp).get("drafts") or {})
    except Exception:  # noqa: BLE001
        return {}


def _proc_started(pid: int) -> datetime | None:
    """When process PID started (ps lstart, local time), else None."""
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                             timeout=5).stdout.strip()
        return datetime.strptime(" ".join(out.split()), "%a %b %d %H:%M:%S %Y").astimezone() if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _session_records() -> list[dict]:
    sd = Path(os.environ.get("WHOSAID_SESSIONS_DIR") or Path.home() / ".claude" / "sessions")
    out = []
    for f in sd.glob("*.json") if sd.is_dir() else []:
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(r, dict):
            out.append(r)
    return out


def _owner_since(m: dict) -> str | None:
    """When the current owner was stamped: the last adoption, else creation."""
    at = [e.get("at") for e in m.get("history") or [] if e.get("event") == "adopted" and e.get("at")]
    return at[-1] if at else m.get("created_at")


def orphaned(m: dict, records: list[dict] | None = None) -> dict | None:
    """{why, owner_line, live_contributors} when no live session owns M, else None. Gone means: no pid,
    a pid that is not running, a pid the session registry now gives another session, or a pid whose
    process started after the owner was stamped (the pid was reused). A draft made at a terminal (no
    session) is never orphaned."""
    o = m.get("owner") or {}
    sid, pid = o.get("sessionId"), o.get("pid")
    if not sid:
        return None
    records = _session_records() if records is None else records
    why = None
    if not pid:
        why = "no pid was recorded for the owner session"
    elif not alive(pid):
        why = f"owner pid {pid} is not running"
    else:
        other = next((r for r in records if str(r.get("pid")) == str(pid) and r.get("sessionId")
                      and r.get("sessionId") != sid), None)
        if other:
            why = f"pid {pid} now belongs to session {(other.get('sessionId') or '')[:8]} ({other.get('name') or 'unnamed'})"
        else:
            started, since = _proc_started(pid), _ms(_owner_since(m))
            if started and since and started.timestamp() * 1000 > since + 60_000:
                why = f"pid {pid} was reused: that process started {started.isoformat()[:16]}, after the owner was stamped"
    if why is None:
        return None
    live = [_who(c) for c in m.get("contributors") or [] if alive(c.get("pid"))]
    return {"why": why, "owner_line": owner_line(o), "resume": o.get("resume"), "live_contributors": live,
            "hint": "nobody will update it: adopt it by changing it (write/merge), or drop it"}


def gh_pr_state(repo: str, n: int) -> dict:
    """{state: OPEN|MERGED|CLOSED, at} from `gh pr view` (the user's gh login), bounded by FACT_TIMEOUT_S."""
    p = subprocess.run(["gh", "pr", "view", str(n), "-R", repo, "--json", "state,mergedAt,closedAt"],
                       capture_output=True, text=True, timeout=FACT_TIMEOUT_S)
    if p.returncode != 0:
        raise DraftsError((p.stderr or p.stdout).strip()[:200] or f"gh exited {p.returncode}")
    r = json.loads(p.stdout)
    return {"state": r.get("state"), "at": r.get("mergedAt") or r.get("closedAt")}


def _ticket_state(cmd: str, tid: str) -> dict:
    """[drafts] ticket_state_cmd with {id}: prints a state word (or JSON {state}); done/closed/resolved/removed
    read as done."""
    p = subprocess.run(shlex.split(cmd.replace("{id}", shlex.quote(tid))), capture_output=True, text=True,
                       timeout=FACT_TIMEOUT_S)
    if p.returncode != 0:
        raise DraftsError((p.stderr or p.stdout).strip()[:200] or f"exited {p.returncode}")
    out = p.stdout.strip()
    try:
        st = str(json.loads(out).get("state") or "")
    except (ValueError, AttributeError):
        st = out.splitlines()[0] if out else ""
    return {"state": st, "done": bool(re.search(r"done|closed|resolved|removed|complete", st, re.I))}


def _ref_spans(text: str, ticket_re) -> list[tuple[str, str, int, int]]:
    """(kind, ref, start, end) of each PR or ticket ref in TEXT, in order. kind pr refs are repo#N or #N."""
    spans = []
    for x in _MD_LINK.finditer(text):  # a markdown link is one ref, label and url together
        u, t, b = _PR_URL.fullmatch(x.group(2)), ticket_re.search(x.group(1)) if ticket_re else None, \
            _PR_BARE.search(x.group(1))
        if u:
            spans.append(("pr", f"{u.group(1)}#{u.group(2)}", x.start(), x.end()))
        elif t:
            spans.append(("ticket", t.group(0), x.start(), x.end()))
        elif b:
            spans.append(("pr", f"#{b.group(1)}", x.start(), x.end()))
    taken = [(s, e) for _, _, s, e in spans]
    for x in _PR_URL.finditer(text):
        if not any(s <= x.start() < e for s, e in taken):
            spans.append(("pr", f"{x.group(1)}#{x.group(2)}", x.start(), x.end()))
            taken.append((x.start(), x.end()))
    for x in ticket_re.finditer(text) if ticket_re else []:
        if not any(s <= x.start() < e for s, e in taken):
            spans.append(("ticket", x.group(0), x.start(), x.end()))
            taken.append((x.start(), x.end()))
    for x in _PR_BARE.finditer(text):
        if not any(s <= x.start() < e for s, e in taken):
            spans.append(("pr", f"#{x.group(1)}", x.start(), x.end()))
    return sorted(spans, key=lambda s: s[2])


def _hint(win: str) -> str | None:
    p, d = _PENDING_HINT.search(win), _DONE_HINT.search(win)
    if p and d:  # both: the first one wins
        return "pending" if p.start() <= d.start() else "done"
    return "pending" if p else "done" if d else None


def _presumes(text: str, spans: list, i: int) -> str | None:
    """'pending' or 'done': what the words around ref I presume. First the words after it up to the next
    ref or the sentence end ("#N is open", "#N is already on develop"), then the words before it back to
    the previous ref or the sentence start ("once #N lands"), then the whole sentence."""
    _, _, s, e = spans[i]
    start = max(text.rfind(". ", 0, s) + 1, text.rfind("\n", 0, s) + 1, 0)
    ends = [x for x in (text.find(". ", e), text.find("\n", e)) if x >= 0]
    end = min(ends) if ends else len(text)
    after = text[e:min(end, spans[i + 1][2] if i + 1 < len(spans) else end)]
    before = text[max(start, spans[i - 1][3] if i else 0):s]
    for win in (after, before, text[start:end]):
        h = _hint(win)
        if h:
            return h
    return None


def fact_check(m: dict, pr_state=None, ticket_cmd: str | None = None, ticket_pattern: str | None = None,
               default_repo: str | None = None, cache: dict | None = None) -> dict:
    """{stale: [...], unchecked: [...], fresh: [...]} for M's text and its non-dropped claims. Each PR or
    ticket ref the words presume pending (or done) is looked up; a mismatch with the real state is stale.
    A bare #N takes the repo of a PR URL with the same number in the draft, else of the only repo its PR
    URLs name, else default_repo; with none it is unchecked. pr_state(repo, n) -> {state, at}."""
    pr_state = pr_state or gh_pr_state
    cache = {} if cache is None else cache
    ticket_re = re.compile(ticket_pattern or _TICKET_DEFAULT)
    md = ddir(m["id"]) / "draft.md"
    sources = [("text", md.read_text() if md.exists() else "")]
    for k in claims_of(m).get("claims") or []:
        if not k.get("dropped") and k.get("verdict") != "refuted":
            sources.append((f"claim {_claim_id(k)}", k.get("text") or ""))
    all_text = "\n".join(t for _, t in sources)
    url_repos = {}
    for x in _PR_URL.finditer(all_text):
        url_repos.setdefault(x.group(2), x.group(1))
    repos = set(url_repos.values())
    out: dict = {"stale": [], "unchecked": [], "fresh": []}
    seen: set = set()
    for where, text in sources:
        spans = _ref_spans(text, ticket_re)
        for i, (kind, ref, _s, _e) in enumerate(spans):
            pre = _presumes(text, spans, i)
            if pre is None:
                continue
            row = {"where": where, "ref": ref, "presumes": pre}
            try:
                if kind == "pr":
                    repo, n = ref.split("#")
                    repo = repo or url_repos.get(n) or (next(iter(repos)) if len(repos) == 1 else default_repo)
                    if not repo:
                        if (where, ref) in seen:
                            continue
                        seen.add((where, ref))
                        out["unchecked"].append({**row, "why": "no repo for a bare #N (set [drafts] default_repo)"})
                        continue
                    key = f"{repo}#{n}"
                    if key not in cache:
                        cache[key] = pr_state(repo, int(n))
                    real = cache[key]
                    st = (real.get("state") or "").upper()
                    row.update(ref=key, state=st, at=real.get("at"))
                    done = st in ("MERGED", "CLOSED")
                else:
                    if not ticket_cmd:
                        if (where, ref) in seen:
                            continue
                        seen.add((where, ref))
                        out["unchecked"].append({**row, "why": "no [drafts] ticket_state_cmd"})
                        continue
                    if ref not in cache:
                        cache[ref] = _ticket_state(ticket_cmd, ref)
                    real = cache[ref]
                    row.update(state=real["state"])
                    done = real["done"]
            except Exception as e:  # noqa: BLE001 - a lookup that fails is unchecked, never fresh
                out["unchecked"].append({**row, "why": f"{type(e).__name__}: {e}"[:200]})
                continue
            if (where, row["ref"]) in seen:
                continue
            seen.add((where, row["ref"]))
            if (pre == "pending") == done:
                row["why"] = (f"{where} presumes {row['ref']} is still pending, but it is {row['state'].lower()}"
                              + (f" since {row['at'][:10]}" if row.get("at") else "")) if pre == "pending" else \
                             f"{where} presumes {row['ref']} is done, but it is {row['state'].lower()}"
                out["stale"].append(row)
            else:
                out["fresh"].append(row)
    return out


def aged_out(m: dict, days: float, now_ms: float | None = None) -> dict | None:
    """{days, updated_at, hint} when open draft M was last changed more than DAYS ago, else None."""
    if m["status"] not in OPEN:
        return None
    up = _ms(m.get("updated_at") or m.get("created_at"))
    if not up:
        return None
    age = ((now_ms or time.time() * 1000) - up) / 86_400_000
    if age <= days:
        return None
    return {"days": round(age, 1), "updated_at": m.get("updated_at"), "ttl_days": days,
            "hint": f"open {round(age, 1)} days since its last change (ttl {days:g}); re-verify it if it still "
                    f"holds, or drop it (whosaid drafts drop {m['id']})"}


def why_not_joined(m: dict, rivals: list[dict]) -> str:
    """Why `new` started M instead of joining an open rival to the same recipient (#246)."""
    ev = next((e for e in m.get("history") or [] if e.get("event") == "new"), {})
    if ev.get("join_skipped") == "separate":
        return "it was started with --new (separate=true), which skips the join"
    if ev.get("join_skipped") == "supersedes" or m.get("supersedes"):
        return f"it supersedes {m.get('supersedes')}, which skips the join"
    made = _ms(m.get("created_at"))
    older = [r for r in rivals if (_ms(r.get("created_at")) or 0) < (made or 0)]
    if not older:
        return "it is the oldest of the group: the others should have joined it"
    for r in older:
        if r["to"] != m["to"]:
            return f"the recipient is spelled differently ({m['to']!r} vs {r['to']!r}), so new did not match {r['id']}"
        sid = (m.get("owner") or {}).get("sessionId")
        j = [e for e in r.get("history") or [] if e.get("event") == "joined" and e.get("by") == sid
             and made and _ms(e.get("at")) and 0 <= made - _ms(e.get("at")) <= 600_000]
        if j:
            secs = int((made - _ms(j[-1]["at"])) / 1000)
            return (f"its session joined {r['id']} (topic {j[-1].get('topic')}) and then started a separate draft "
                    f"{secs}s later, so --new (separate) was passed")
    return ("an older open draft to the same recipient existed when it was made, so new was passed --new "
            "(separate) or the draft predates join; not recorded before #246")


def _one_chat(d: dict, m: dict, by_thread: bool = False) -> bool:
    """d and m go to one chat, one compose box (#303): the same label, unless both thread ids are known and
    differ (two chats that share a name). by_thread: the same known thread id is one chat whatever the labels."""
    td, tm = d.get("thread_id"), m.get("thread_id")
    if td and tm and td != tm:
        return False
    if by_thread and td and tm:
        return True
    return d["to"] == m["to"]


def rival_groups(drafts_: list[dict] | None = None) -> list[dict]:
    """Open drafts grouped by recipient (case and punctuation folded), groups of two or more, each with the
    draft to keep (the newest), why each other one did not join, and the merge call."""
    by: dict[str, list[dict]] = {}
    for m in drafts_ if drafts_ is not None else all_drafts():
        if m["status"] in OPEN:
            by.setdefault(_norm(m["to"]) or m["to"], []).append(m)
    out = []
    for group in by.values():
        if len(group) < 2:
            continue
        group = sorted(group, key=lambda d: d.get("created_at") or "")
        into = group[-1]
        froms = [d["id"] for d in group[:-1]]
        out.append({"to": into["to"], "ids": [d["id"] for d in group], "into": into["id"], "from": froms,
                    "why_not_joined": {d["id"]: why_not_joined(d, [x for x in group if x is not d]) for d in group[1:]},
                    "merge": {"tool": "whosaid_draft_merge", "arguments": {"into": into["id"], "from": froms}},
                    "cli": f"whosaid drafts merge {into['id']} {' '.join(froms)} --text-file merged.md"})
    return out


def rival_hint(m: dict, rival_ids: list[str]) -> str:
    """The stage refusal's text for rivals: the merge call (MCP and CLI) and why join didn't happen."""
    group = [m, *[load(i) for i in rival_ids]]
    g = next((x for x in rival_groups(group) if m["id"] in x["ids"]), None)
    why = "; ".join(f"{i}: {w}" for i, w in (g or {}).get("why_not_joined", {}).items())
    froms = [i for i in rival_ids]
    return (f"other open draft(s) to {m['to']}: {', '.join(rival_ids)}. Teams has one compose box per chat, so fold "
            f"them into one: whosaid_draft_merge {{\"into\": \"{m['id']}\", \"from\": {json.dumps(froms)}}} "
            f"(CLI: whosaid drafts merge {m['id']} {' '.join(froms)} --text-file merged.md), then verify"
            + (f". Why they were not joined: {why}" if why else ""))


def sweep(ids: list[str] | None = None, to: str | None = None, ws=None, offline: bool = False,
          pr_state=None, now_ms: float | None = None) -> dict:
    """Outbox hygiene, read-only (#246): every open draft (or IDS, or those to TO) with orphaned,
    fact_stale (and the refs it could not check), aged_out and its rival group. offline skips the PR and
    ticket lookups (all refs unchecked). Nothing is adopted, dropped or saved."""
    cfg = _drafts_cfg(ws)
    ttl = open_ttl_days(ws)
    every = all_drafts()
    rows = [m for m in every if m["status"] in OPEN]
    if ids:
        want = set(ids)
        missing = want - {m["id"] for m in every}
        if missing:
            raise DraftsError(f"no such draft: {', '.join(sorted(missing))}")
        rows = [m for m in every if m["id"] in want]
    if to:
        rows = [m for m in rows if _norm(m["to"]) == _norm(to)]
    groups = rival_groups(every)
    records = _session_records()
    cache: dict = {}
    out = []
    for m in rows:
        r = {"id": m["id"], "to": m["to"], "topic": m.get("topic"), "state": state(m),
             "updated_at": m.get("updated_at"), "orphaned": orphaned(m, records), "aged_out": aged_out(m, ttl, now_ms)}
        if offline:
            r["fact_stale"], r["unchecked_facts"] = [], [{"why": "offline"}]
        else:
            fc = fact_check(m, pr_state, cfg.get("ticket_state_cmd"), cfg.get("ticket_pattern"),
                            cfg.get("default_repo"), cache)
            r["fact_stale"], r["unchecked_facts"], r["fresh_facts"] = fc["stale"], fc["unchecked"], fc["fresh"]
        g = next((x for x in groups if m["id"] in x["ids"]), None)
        r["rivals"] = {"group": g["ids"], "merge": g["merge"], "why_not_joined": g["why_not_joined"].get(m["id"])} \
            if g else None
        r["flags"] = [f for f in ("orphaned", "fact_stale", "aged_out", "rivals") if r.get(f)]
        out.append(r)
    keep = {i for r in out for i in ((r["rivals"] or {}).get("group") or [])}
    return {"drafts": out, "rival_groups": [g for g in groups if set(g["ids"]) & keep or not (ids or to)],
            "counts": {f: sum(1 for r in out if r.get(f)) for f in ("orphaned", "fact_stale", "aged_out", "rivals")},
            "ttl_days": ttl, "offline": offline, "read_only": True}


def stale_check(ws: Path, draft_id: str | None = None, k: int = 10) -> dict:
    """Open verified drafts with statements, by a stakeholder on a searched topic, newer than the verify."""
    drafts = [load(draft_id)] if draft_id else [m for m in all_drafts() if m["status"] in OPEN]
    out = []
    for m in drafts:
        if not m.get("verified_at"):
            continue
        since = datetime.fromisoformat(m["verified_at"].replace("Z", "+00:00"))
        c = claims_of(m)
        found = []
        for s in c.get("stakeholders") or []:
            spk = s.get("speaker") or (s.get("name") or "").replace(" ", "_")
            for t in s.get("searched") or []:
                _engine, hits = _search(ws, t, k, speaker=spk or None)
                for h in hits:
                    when = _meeting_time(h.meeting)
                    if when and when > since:
                        found.append({"stakeholder": s.get("name"), "topic": t, "meeting": h.meeting,
                                      "t_str": h.t_str, "speaker": h.speaker, "text": (h.text or "")[:200]})
        if found:
            out.append({"id": m["id"], "to": m["to"], "owner_line": owner_line(m["owner"]),
                        "verified_at": m["verified_at"], "new_statements": found})
    return {"maybe_stale": out, "checked": len(drafts),
            "next": "for each, have the owning session read the new statements (whosaid_context) and re-verify"}


# ---- staging -----------------------------------------------------------------------

def _lock_path() -> Path:
    return root() / ".outbox.lock"


def acquire_lock(what: str) -> Path:
    """mkdir is the lock. A stale one (dead pid) is moved aside with one rename, so two processes
    reclaiming it at once can't both win: the loser's rename or mkdir fails and it reports the lock."""
    lk = _lock_path()
    try:
        lk.mkdir()
    except FileExistsError:
        holder = _held_by(lk)
        if holder is not None:
            raise DraftsError(f"outbox locked by pid {holder.get('pid')} ({holder.get('what')}) since {holder.get('at')}")
        aside = lk.with_name(f".outbox.lock.stale-{os.getpid()}-{os.urandom(3).hex()}")
        try:
            lk.rename(aside)
            lk.mkdir()
        except (FileNotFoundError, FileExistsError, OSError):
            raise DraftsError("outbox lock was just taken by another stage; try again") from None
        shutil.rmtree(aside, ignore_errors=True)
    (lk / "owner.json").write_text(json.dumps({"pid": os.getpid(), "at": now(), "what": what}))
    return lk


def _held_by(lk: Path) -> dict | None:
    """The live holder of an existing lock, or None when it is stale. A lock without owner.json is
    taken as held for 10 seconds: its creator may not have written the file yet."""
    try:
        holder = _read_json(lk / "owner.json", None)
    except (OSError, ValueError):
        holder = None
    if holder is None:
        try:
            young = time.time() - lk.stat().st_mtime < 10
        except FileNotFoundError:
            return None
        return {"pid": "?", "what": "starting", "at": "just now"} if young else None
    return holder if alive(holder.get("pid")) else None


def release_lock() -> None:
    """Remove the lock only if this process holds it."""
    lk = _lock_path()
    try:
        holder = _read_json(lk / "owner.json", {}) or {}
    except (OSError, ValueError):
        return
    if holder.get("pid") == os.getpid():
        shutil.rmtree(lk, ignore_errors=True)


def _stager_msg(r: subprocess.CompletedProcess) -> str:
    """The stager's error text for a failure record: its stderr and stdout, minus the hands-off heads-up
    (#221), which was news while it ran and would only push the real error out of the 500 chars."""
    lines = [x for x in ((r.stderr or "") + (r.stdout or "")).splitlines()
             if not x.startswith("drafts_stager: hands off Teams") and not _stager_reason(x)]
    return "\n".join(lines).strip()[:500]


def _stage_sync(wsp: Path) -> dict:
    """Fold new Teams messages into the workspace before the stage-time sent check, so a message sent a
    minute ago is seen. WHOSAID_TEAMS_CACHE=off skips it; never raises."""
    if (os.environ.get("WHOSAID_TEAMS_CACHE") or "").strip().lower() in ("off", "0", "none"):
        return {"skipped": "WHOSAID_TEAMS_CACHE=off"}
    try:
        import teams_cache
        r = teams_cache.sync(wsp, since_ms=teams_cache.parse_since("2d")) or {}
        return {"new_messages": r.get("new_messages", 0)}
    except Exception as e:  # noqa: BLE001 - no cache or no app: check what the workspace has
        return {"skipped": f"{type(e).__name__}: {e}"}


def _stage_sent_guard(wsp: Path, m: dict, dry_run: bool) -> dict | None:
    """Before staging M: M, and every other draft recorded staged in the same chat, checked against the
    chat. The first that went out is marked sent with its message (unless dry_run) and returned."""
    rivals = [d for d in all_drafts() if d["id"] != m["id"] and d["status"] == "staged"
              and (d["to"] == m["to"] or same_chat(d["to"], m["to"]))]
    for d in [m, *rivals]:
        since = (_ms(d.get("staged_at")) or _ms(d.get("created_at")) or 0) - 300_000
        texts = [_draft_text(d)]
        if d["status"] == "staged":  # the chat may hold an earlier revision: the one that was staged
            texts += [revision_text(d, r["n"]) for r in revisions(d)]
        hit = next((x for x in reversed(draft_chat_messages(wsp, d, since_ms=since))
                    if x["self"] and any(t.strip() and _is_draft_text(t, x) for t in texts)), None)
        if not hit:
            continue
        if not dry_run:
            _mark_sent(d, hit, "stage guard")
            if _plain_links(_draft_text(d)) != _plain_links(hit["text"]):  # sent edited, or changed after
                d["sent_edit_hash"], d["sent_text"] = "unknown", hit["text"]
            save(d)
        return {"id": d["id"], **{k: hit.get(k) for k in ("at", "mid", "folder")}}
    return None


def record_bypass_stage(draft_id: str, staged_text: str, out: dict | None = None) -> str:
    """The stager ran with --bypass-outbox (outside stage) and pasted STAGED_TEXT from this draft's draft.md:
    record it the way stage() does (#263), on draft.json as it is now. Marked staged only while the draft is
    open and draft.md still holds that text; otherwise just an event. Returns what it recorded."""
    m = load(draft_id)
    md = ddir(draft_id) / "draft.md"
    tail = json.dumps(out or {})[-500:]
    if m["status"] not in OPEN:
        _event(m, "staged-outside-outbox", bypass_outbox=True, note=f"draft is {m['status']}", out=tail)
        kind = "event only: draft is " + m["status"]
    elif (md.read_text() if md.exists() else None) != staged_text:
        _event(m, "staged-outside-outbox", bypass_outbox=True, note="draft.md changed while staging", out=tail)
        kind = "event only: draft.md changed while staging"
    else:
        m["status"], m["staged_hash"], m["staged_at"] = "staged", content_hash(m), now()
        _event(m, "staged", bypass_outbox=True, out=tail)
        kind = "staged"
    save(m)
    return kind


# A chat a draft can be staged into and sent to. A channel (thread.tacv2) is not one: channelTarget names it (#317)
STAGE_FILE_THREAD = re.compile(r"^(?:19:[^\s@]+@(?:thread\.(?:v2|skype)|unq\.gbl\.spaces)|48:notes)$")
# What the read-only checks (posted, arrived, delivered) take: those and a channel's id
READ_THREAD = re.compile(r"^(?:19:[^\s@]+@(?:thread\.(?:v2|skype|tacv2)|unq\.gbl\.spaces)|48:notes)$")


# ---- posted: was this draft posted? (offline Teams cache, read-only) ----------------------

_READBACK_DROP = dict.fromkeys(map(ord, "⁠​‌‍﻿"))
_NEAR_RATIO = 0.85


def readback_norm(text: str) -> str:
    """Comparable text for reading a post back: drop U+2060, U+200B, U+200C, U+200D, U+FEFF, turn U+00A0
    into a space, collapse every whitespace run to one space, strip. Case and punctuation are kept."""
    s = (text or "").translate(_READBACK_DROP).replace(" ", " ")
    return re.sub(r"\s+", " ", s).strip()


def body_plain(markdown: str, keep_urls: bool = False) -> str:
    """A markdown body as the cache shows it once the stager posts it: the text of drafts_stager.md_to_html (the HTML
    the stager pastes), then readback_norm; keep_urls writes each link as the cache does, "label (url)" (#288). So
    only what the stager renders as markup loses its marks (**bold**, *italic*, `code`, a link's label, a palette
    color span, list and heading markers); a literal _ or * stays
    (fleet_outbox.py, ls *.py, #286). Case is kept. (The cache renders a link as "label (url)"; posted() compares
    both sides with that " (url)" split off by _link_split and the urls checked apart, #288.)"""
    import drafts_stager
    h = re.sub(r"<br\s*/?>|</(?:p|li|h\d|pre)>", "\n", drafts_stager.md_to_html(markdown or ""))
    if keep_urls:  # each link the stager pastes, as the cache shows it: "label (url)" (#288)
        h = re.sub(r'<a\s[^>]*?href="(https?://[^"]*)"[^>]*>(.*?)</a>', r"\2 (\1)", h, flags=re.S)
    return readback_norm(htmllib.unescape(re.sub(r"<[^>]+>", "", h)))


def body_forms(markdown: str) -> set[str]:
    """The texts a faithful post of this body has: as the stager pastes it (body_plain), and as written (a
    plain-text paste of the markdown, marks and all)."""
    return {k for k in (body_plain(markdown), readback_norm(markdown or "")) if k}


_CACHE_LINK = re.compile(r" \(<?(https?://[^\s)>]*)>?\)")


def _link_split(text: str) -> tuple[str, dict[int, str]]:
    """Text as the cache shows it, split into the text with each " (url)" after a link label dropped, and those
    urls by where they sat in that text. So [label](url), "label (url)" and label alone share one text (#288)."""
    parts, urls, at = [], {}, 0
    for x in _CACHE_LINK.finditer(text):
        parts.append(text[at:x.start()])
        urls[sum(map(len, parts))] = x.group(1).rstrip("/")
        at = x.end()
    parts.append(text[at:])
    return "".join(parts), urls


def _same_links(a: dict[int, str], b: dict[int, str]) -> bool:
    """Links both sides spell out are the same url; a label without its url on one side is no conflict."""
    return all(a[i] == b[i] for i in a.keys() & b.keys())


def _post_key(text: str) -> str:
    """A cached post's text for matching: readback_norm, minus the " (url)" the cache adds after a link label."""
    return _link_split(readback_norm(text))[0]


def _body_links(markdown: str) -> list[tuple[str, dict[int, str]]]:
    """The (text, urls) a faithful post of this body has: as the stager pastes it with each link the way the cache
    shows ("label (url)") so a url the body names is kept for the comparison, plus the markdown as written."""
    forms = {body_plain(markdown, keep_urls=True), readback_norm(markdown or "")}
    return [_link_split(f) for f in forms if f]


def _iso_z(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()[:19] + "Z"


_AT_WORD = re.compile(r"(^|\s)@(?=\w)")


def _mention_present(post: str, name: str) -> bool:
    """A mention of name is in a cached post: @First Last, or one pill per word (@First @Last)."""
    words = name.split()
    return bool(re.search(r"(?<!\w)@" + r"\s+@?".join(map(re.escape, words)) + r"(?!\w)", post))


def _mention_keys(markdown: str, names: list[str]) -> set[str]:
    """The forms a body sent with these mentions can take, @ dropped from word starts: as written, and as the
    stager posts it (each mention typed first, then the body without its @Name literals)."""
    import drafts_stager
    plain = body_plain(drafts_stager.strip_mention_literals(markdown, names), keep_urls=True)  # urls kept, #288
    return {k for k in (_AT_WORD.sub(r"\1", body_plain(markdown, keep_urls=True)),
                        _AT_WORD.sub(r"\1", " ".join(names) + " " + plain)) if k}


def posted(thread_id: str, since: str | None = None, body_file: str | os.PathLike | None = None,
           data: dict | None = None, mentions: list[str] | None = None, body_text: str | None = None) -> dict:
    """The signed-in user's own recent posts in one thread, read from the offline Teams cache (data is a
    teams_cache.decode()-shaped dict, None reads the cache); with body_file, which of them are that body.
    mentions (#284): the names the stager typed first, in order; then a post matches the body as written or as
    the stager posts it, and only when every mention is in it. Never types or sends. exit: no body 0; with a
    body 0 one match, 1 none, 3 several; 2 on a usage error, a bad thread id or --since, an unreadable body
    file, mentions without a body, or no cache (then "error" says why). body_text: the body itself instead of
    body_file. The self-chat (48:notes) is read too (#288), which other cache readers hide."""
    out: dict = {"thread_id": thread_id, "since": since or None}
    names = [" ".join(n.split()) for n in mentions or [] if n and n.strip()]
    if names:
        out["mentions"] = names

    def fail(msg: str) -> dict:
        return {**out, "error": msg, "exit": 2}

    if names and body_file is None and body_text is None:
        return fail("--mention needs --body-file: a mention only changes how the body is matched")

    tid = (thread_id or "").strip()
    if not READ_THREAD.match(tid):
        return fail(f"not a Teams thread id: {thread_id!r} (they look like 19:...@thread.v2)")
    out["thread_id"] = tid
    floor = 0
    if since:
        try:
            dt = datetime.fromisoformat(since.strip().replace("Z", "+00:00"))
        except ValueError:
            return fail(f"--since {since!r}: use an ISO time")
        if dt.tzinfo is None:
            dt = dt.astimezone()
        floor = int(dt.timestamp() * 1000)
    body = bhash = None
    if body_text is not None:
        md, raw = body_text, body_text.encode("utf-8")
        body = body_plain(md)
        bhash = hashlib.sha256(raw).hexdigest()
    elif body_file is not None:
        try:
            raw = Path(body_file).read_bytes()
            md = raw.decode("utf-8")
            body = body_plain(md)
        except (OSError, ValueError) as exc:
            return fail(f"body file unreadable: {type(exc).__name__}")
        bhash = hashlib.sha256(raw).hexdigest()
    if data is None:
        import teams_cache
        try:
            data = teams_cache.load(notes=tid == teams_cache.NOTES_ID)
        except teams_cache.CacheError as exc:
            return fail(str(exc))
    rows = sorted((m for m in data.get("messages") or []
                   if m.get("chat_id") == tid and m.get("self") and int(m.get("epoch_ms") or 0) >= floor),
                  key=lambda m: (int(m["epoch_ms"]), str(m.get("message_id"))))
    out["self"] = {"name": (data.get("self") or {}).get("name")}
    out["posts"] = [{"mid": str(m.get("message_id")), "message_id": m.get("message_id"), "mine": True,
                     "epoch_ms": int(m["epoch_ms"]),
                     "server_ms": m.get("server_ms"), "at": _iso_z(int(m["epoch_ms"])), "text": readback_norm(m.get("text") or ""),
                     **({"file_only": True} if m.get("file_only") else {})} for m in rows]
    if body is None:
        return {**out, "exit": 0}
    matched, near = [], []
    keys = [_link_split(k) for k in _mention_keys(md, names)] if names else None
    forms = _body_links(md)
    body = _link_split(body)[0]
    for m, p in zip(rows, out["posts"]):
        if m.get("file_only"):  # its text is a label, never the body
            p["matches"] = False
            continue
        key, links = _link_split(readback_norm(m.get("text") or ""))
        if keys is None:
            p["matches"] = any(key == f and _same_links(links, u) for f, u in forms)
        else:
            bare, bare_links = _link_split(_AT_WORD.sub(r"\1", readback_norm(m.get("text") or "")))
            p["matches"] = (any(bare == k and _same_links(bare_links, u) for k, u in keys)
                            and all(_mention_present(key, n) for n in names))
        if p["matches"]:
            matched.append(p["message_id"])
        else:
            ratio = difflib.SequenceMatcher(None, key, body).ratio()
            if ratio >= _NEAR_RATIO:
                near.append({"message_id": p["message_id"], "ratio": round(ratio, 3)})
    out["match"] = {"bodyHash": bhash, "matched": matched, "count": len(matched), "near": near}
    return {**out, "exit": 0 if len(matched) == 1 else 1 if not matched else 3}


def arrived_args(p: argparse.ArgumentParser) -> None:
    """`drafts arrived` arguments (lib/drafts_arrived.py, #280); here so other verbs never import the CDP code."""
    p.add_argument("id", nargs="?", help="a draft id (thread, body, mentions and since come from it)")
    p.add_argument("--thread", help="Teams thread id (19:...@thread.v2)")
    p.add_argument("--since", help="ISO time of the send; only your messages at or after it count")
    p.add_argument("--body-file", help="the markdown body that was sent")
    p.add_argument("--mention", action="append", default=[], help="a name the stager typed as a mention first")
    p.add_argument("--mid", help="the message id the send reported; the match must be it")
    p.add_argument("--tab", help="only this DevTools target id")
    p.add_argument("--cdp-port", type=int, default=None)
    p.add_argument("--json", action="store_true", help="accepted; the output is always JSON")


def delivered_args(p: argparse.ArgumentParser) -> None:
    """`drafts delivered` arguments (lib/drafts_delivered.py, #288); here so other verbs never import the CDP code."""
    p.add_argument("id", nargs="?", help="a draft id (thread, body, mentions and since come from it)")
    p.add_argument("--thread", help="Teams thread id (19:...@thread.v2, or 48:notes for your own notes)")
    p.add_argument("--since", help="ISO time of the send; only your messages at or after it count")
    p.add_argument("--body-file", help="the markdown body that was sent")
    p.add_argument("--mention", action="append", default=[], help="a name the stager typed as a mention first")
    p.add_argument("--mid", help="the message id the send reported; the match must be it")
    p.add_argument("--wait", type=float, default=60.0, help="seconds to keep polling (default 60)")
    p.add_argument("--interval", type=float, default=3.0, help="seconds between polls (default 3)")
    p.add_argument("--no-browser", action="store_true", help="read the app cache only")
    p.add_argument("--cdp-port", type=int, default=None, help="only this DevTools port for the browser read")
    p.add_argument("--json", action="store_true", help="accepted; the output is always JSON")


def under_uv_with_websockets(module: str, rest: list[str]) -> list[str]:
    """argv that runs lib/MODULE.py REST under uv with websockets, for an interpreter without it (#289)."""
    return ["uv", "run", "--quiet", "--with", "websockets>=12", "python",
            str(Path(__file__).resolve().parent / f"{module}.py"), *rest]


def reexec_without_websockets(module: str, verb: str, argv: list[str]) -> None:
    """The git launcher runs this file on plain python3. stage and send already run their CDP child under uv;
    arrived and delivered read CDP in-process, so without websockets they re-run themselves there (#289).
    Returns when websockets is importable or uv is missing (the verb then answers cannot-tell)."""
    if importlib.util.find_spec("websockets") is None and shutil.which("uv"):
        os.execvp("uv", under_uv_with_websockets(module, argv[argv.index(verb) + 1:]))


def read_stage_file(path: str | os.PathLike) -> dict:
    """A stage file from an outbox outside this store: {id, destination, threadId, body_file,
    attachments: [absolute paths of the original files], mentions: [names]}, or for a chat that doesn't exist
    yet (#315) members: [names] in place of threadId (see stage_file_members), or for a channel (#317)
    channelTarget with threadId null (see teams_channel_target.parse); optionally app ("teams") and
    bodyHash (sha256 of body_file's bytes, checked when present). Other keys are ignored. Raises DraftsError
    on anything that must not reach the browser; returns it checked, with bodyHash computed."""
    try:
        rec = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DraftsError(f"stage file unreadable: {type(exc).__name__}") from None
    if not isinstance(rec, dict):
        raise DraftsError("stage file is not a JSON object")
    import teams_channel_target as tct
    try:
        channel = tct.parse(rec)
    except tct.TargetError as exc:
        raise DraftsError(f"stage file: {exc}") from None
    members = None if channel else stage_file_members(rec)
    for k in ("id", "destination", "body_file") + (() if members or channel else ("threadId",)):
        v = rec.get(k)
        if not isinstance(v, str) or not v.strip() or "\n" in v or "\r" in v:
            raise DraftsError(f"stage file needs a single-line {k}")
    if not members and not channel:
        no = tct.chat_id_refusal(rec["threadId"])
        if no:
            raise DraftsError(f"stage file threadId: {no}")
        if not STAGE_FILE_THREAD.match(rec["threadId"].strip()):
            raise DraftsError("stage file threadId is not a real Teams chat id")
    body = Path(rec["body_file"])
    if not body.is_absolute():
        raise DraftsError("stage file body_file must be an absolute path")
    try:
        raw = body.read_bytes()
        raw.decode("utf-8")
    except OSError as exc:
        raise DraftsError(f"body_file unreadable: {type(exc).__name__}") from None
    except UnicodeDecodeError:
        raise DraftsError("body_file is not valid UTF-8") from None
    if not raw.strip():
        raise DraftsError("body_file is empty")
    got = hashlib.sha256(raw).hexdigest()
    if "bodyHash" in rec and rec["bodyHash"] != got:
        raise DraftsError("body_file does not match bodyHash: the content changed after the stage file was written")
    if "app" in rec and rec["app"] != "teams":
        raise DraftsError("stage file app is not teams")
    atts, ments = rec.get("attachments", []), rec.get("mentions", [])
    if not isinstance(atts, list) or not all(isinstance(a, str) and os.path.isabs(a) and os.path.isfile(a)
                                             for a in atts):
        raise DraftsError("stage file attachments must be a list of absolute paths to existing files")
    if not isinstance(ments, list) or not all(isinstance(x, str) and x.strip() and "\n" not in x for x in ments):
        raise DraftsError("stage file mentions must be a list of single-line names")
    garbled = garbled_mention_errors(raw.decode("utf-8"), ments)  # this path skips the gate
    if garbled:
        raise DraftsError("; ".join(garbled))
    return {"id": rec["id"].strip(), "destination": rec["destination"].strip(),
            "threadId": None if members or channel else rec["threadId"].strip(), "members": members,
            "channelTarget": channel,
            "body_file": str(body), "attachments": list(atts), "mentions": list(ments),
            "bodyHash": got}


def stage_file_members(rec: dict) -> list[str] | None:
    """#315: the members of a stage file for a chat that doesn't exist yet, or None for a chat named by its
    threadId. Members are a list of single-line names, each once, that the stager's To picker reads back as the
    same list, with threadId null or absent. A stage file with a threadId stages into that chat whatever its
    members say (the kit keeps a draft's members once it has found their chat). Raises DraftsError."""
    if rec.get("members") is None or rec.get("threadId") is not None:
        return None
    mem = rec["members"]
    if not isinstance(mem, list) or not mem or not all(
            isinstance(x, str) and x.strip() and "\n" not in x and "\r" not in x for x in mem):
        raise DraftsError("stage file members must be a non-empty list of single-line names")
    mem = [x.strip() for x in mem]
    if len({x.casefold() for x in mem}) != len(mem):
        raise DraftsError("stage file members names someone twice")
    import drafts_stager as ds
    if ds.split_members(", ".join(mem)) != mem:
        raise DraftsError("stage file members has a name the To picker would split into two people")
    return mem


def read_prev_stage_file(path: str | os.PathLike) -> dict:
    """The stage file of an earlier stage of a draft, for --replace-if-box (#302): {body_file, bodyHash,
    mentions, attachments}. Only what the box compare needs is checked: a readable UTF-8 absolute body_file whose
    sha256 is its bodyHash (required), mentions as single-line names, attachments as a list of paths (their
    names only; the files need not exist any more). Raises DraftsError."""
    try:
        rec = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DraftsError(f"--replace-if-box stage file unreadable: {type(exc).__name__}") from None
    if not isinstance(rec, dict):
        raise DraftsError("--replace-if-box stage file is not a JSON object")
    bf, want = rec.get("body_file"), rec.get("bodyHash")
    if not isinstance(bf, str) or not os.path.isabs(bf):
        raise DraftsError("--replace-if-box stage file body_file must be an absolute path")
    if not isinstance(want, str) or not re.fullmatch(r"[0-9a-f]{64}", want):
        raise DraftsError("--replace-if-box stage file needs its bodyHash (sha256 of body_file)")
    try:
        raw = Path(bf).read_bytes()
        raw.decode("utf-8")
    except OSError as exc:
        raise DraftsError(f"--replace-if-box body_file unreadable: {type(exc).__name__}") from None
    except UnicodeDecodeError:
        raise DraftsError("--replace-if-box body_file is not valid UTF-8") from None
    if hashlib.sha256(raw).hexdigest() != want:
        raise DraftsError("--replace-if-box body_file does not match its bodyHash: it changed after that stage")
    atts, ments = rec.get("attachments", []), rec.get("mentions", [])
    if not isinstance(atts, list) or not all(isinstance(a, str) and a.strip() and "\n" not in a for a in atts):
        raise DraftsError("--replace-if-box stage file attachments must be a list of paths")
    if not isinstance(ments, list) or not all(isinstance(x, str) and x.strip() and "\n" not in x for x in ments):
        raise DraftsError("--replace-if-box stage file mentions must be a list of single-line names")
    return {"body_file": bf, "bodyHash": want, "mentions": list(ments), "attachments": list(atts)}


# Machine-readable refusals the built-in stager tags (#302): its last stdout line is {"sent": false, "reason": R}
STAGER_REASONS = ("no_app", "box_not_empty", "box_not_ours", "chat_exists", "structure_unseen")


def _stager_reason(stdout: str) -> str | None:
    """The reason marker on the stager's last stdout line, or None."""
    tail = (stdout or "").strip().splitlines()[-1:]
    try:
        res = json.loads(tail[0]) if tail else None
    except ValueError:
        return None
    if isinstance(res, dict) and res.get("sent") is False and res.get("reason") in STAGER_REASONS:
        return res["reason"]
    return None


def stage_file(path: str | os.PathLike, dry_run: bool = False, tab: str | None = None,
               replace: bool = False, app_only: bool = False,
               replace_if_box: str | os.PathLike | None = None) -> dict:
    """Stage one draft that lives outside this store (an outbox's own ledger) from a stage file: open its chat
    by thread id, paste the body, attach the files, under the outbox lock with every stager check (a visible
    tab, the right chat). Never sends and never writes the store. The send that follows is
    `drafts send ID --snapshot --approval-file F` (docs/fleet-snapshot-send.md).
    app_only (#302): stage only in the Teams desktop app; when it does not answer, reason "no_app", nothing
    touched. replace_if_box (#302): the stage file of an earlier stage of this draft; implies replace, but the
    stager clears the box only when it is empty or holds that stage (else reason "box_not_ours").
    Returns {id, staged, exit, bodyHash, ...}: exit 0 staged (staged: true, with surface "app"|"browser" and
    target, the CDP target id) or dry-run (result "dry-run"), 1 refused, failed or not proven staged (reason
    no_app, box_not_empty or box_not_ours when the stager names one), 2 bad file. A channelTarget (#317) whose
    kind this build can't use yet (`drafts targets`) is exit 1, reason structure_unseen, before any page is touched."""
    try:
        sf = read_stage_file(path)
        prev = read_prev_stage_file(replace_if_box) if replace_if_box is not None else None
    except DraftsError as exc:
        return {"id": None, "staged": False, "exit": 2, "error": str(exc)}
    out = {"id": sf["id"], "to": sf["destination"], "thread_id": sf["threadId"], "bodyHash": sf["bodyHash"],
           **({"members": sf["members"]} if sf["members"] else {})}
    channel = sf["channelTarget"]
    if channel:
        import teams_channel_target as tct
        out.update(thread_id=channel["channelId"], channelTarget=channel)
        no = tct.refusal(channel)
        if no:
            return {**out, "staged": False, "exit": 1, "reason": tct.UNSEEN, "error": no}
    if (ddir(sf["id"]) / "draft.json").exists():
        return {**out, "staged": False, "exit": 1, "error": f"{sf['id']} is also a whosaid draft: stage it with "
                "`whosaid drafts stage`, or use a new id"}
    if sf["members"]:  # #315: New message to exactly these people; a chat they already have is chat_exists
        argv = ["--chat", ", ".join(sf["members"]), "--new-chat", "--only-new-chat", "--md", sf["body_file"]]
    elif channel:
        argv = ["--chat", sf["destination"], "--channel-target", json.dumps(channel), "--md", sf["body_file"]]
    else:
        argv = ["--chat", sf["destination"], "--thread-id", sf["threadId"], "--md", sf["body_file"]]
    for a in sf["attachments"]:
        argv += ["--attach", a]
    for x in sf["mentions"]:
        argv += ["--mention", x]
    if replace or prev:
        argv += ["--replace", "--only-these-attachments"]
    if prev:
        argv += ["--replace-if-box-md", prev["body_file"]]
        for x in prev["mentions"]:
            argv += ["--replace-if-box-mention", x]
        for x in prev["attachments"]:
            argv += ["--replace-if-box-attach", x]
    if app_only:
        argv += ["--app-only"]
    if tab:
        argv += ["--tab", tab]
    cmd = stager()
    if dry_run:
        return {**out, "staged": False, "exit": 0, "result": "dry-run", "would_run": cmd + argv}
    try:
        acquire_lock(f"stage-file {sf['id']}")
    except DraftsError as exc:
        return {**out, "staged": False, "exit": 1, "error": str(exc)}
    try:
        env = {**os.environ, "TEAMS_OUTBOX_LOCK": str(_lock_path())}
        print(f"{sf['id']}: staging into {sf['destination']}; hands off the chat app (no Enter, no Send) until it "
              "finishes", file=sys.stderr, flush=True)
        try:
            r = subprocess.run(cmd + argv, capture_output=True, text=True, env=env, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            r = subprocess.CompletedProcess(cmd, 1, "", str(exc))
    finally:
        release_lock()
    tail = (r.stdout or "").strip().splitlines()[-1:] or [""]
    if r.returncode != 0:
        fail = {**out, "staged": False, "exit": 1, "error": f"stager exit {r.returncode}: {_stager_msg(r)}"}
        reason = _stager_reason(r.stdout)
        if reason:
            fail["reason"] = reason
        return fail
    try:  # exit 0 means staged only with the stager's proof: its result line, text in the box, nothing sent
        res = json.loads(tail[0])
    except ValueError:
        res = None
    if not isinstance(res, dict) or res.get("sent") is not False or not isinstance(res.get("chars"), int) \
            or res["chars"] <= 0:
        return {**out, "staged": False, "exit": 1, "stager": tail[0],
                "error": "the stager exited 0 without a result showing the text in the compose box: not staged"}
    if sf["members"] and res.get("new_chat") is not True:
        return {**out, "staged": False, "exit": 1, "stager": tail[0],
                "error": "the stager did not say the open chat is a new chat for these members: not staged"}
    if channel and res.get("channelTarget") != channel:
        return {**out, "staged": False, "exit": 1, "stager": tail[0],
                "error": "the stager did not say it staged into this channel target: not staged"}
    warn = mention_warning(sf["id"], res)
    # where it staged (#302); a WHOSAID_DRAFTS_STAGER that doesn't say gives null
    return {**out, "staged": True, "exit": 0, "result": "staged", "surface": res.get("surface"),
            "target": res.get("target"), "stager": tail[0], **({"new_chat": True} if sf["members"] else {}),
            **({"warnings": [warn]} if warn else {})}


def mention_warning(draft_id: str, res: object) -> str | None:
    """The check-this-person line for a stager result with mentions_by_shorter_name (#310), or None. The
    stager's own stderr is captured and dropped when it succeeds, so the warning goes out from here."""
    names = res.get("mentions_by_shorter_name") if isinstance(res, dict) else None
    if not isinstance(names, list) or not names:
        return None
    return (f"{draft_id}: Teams' @ list had nobody for the full name of {', '.join(map(str, names))}, only for a "
            "shorter one, and it can leave a namesake out: check it is the right person before you send")


def stager() -> list[str]:
    """WHOSAID_DRAFTS_STAGER when set (any chat app), else the built-in Teams web stager."""
    cmd = os.environ.get("WHOSAID_DRAFTS_STAGER", "").strip()
    if not cmd:
        return ["uv", "run", "--quiet", "--with", "websockets", "python",
                str(Path(__file__).resolve().parent / "drafts_stager.py")]
    return shlex.split(cmd)


def _devtools_browser(port: int, timeout: float = 1.0) -> str | None:
    """The "Browser" string /json/version reports on port, or None when nothing answers."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return str(json.load(r).get("Browser", ""))
    except Exception:
        return None


def _devtools_target_ids(port: int, timeout: float = 1.0) -> set[str]:
    """The target ids /json/list shows on port (empty when nothing answers), as drafts_stager.port_target_ids."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=timeout) as r:
            return {str(t.get("id")) for t in json.load(r) if isinstance(t, dict)}
    except Exception:
        return set()


def stager_info(tab: str | None = None) -> dict:
    """Which stager stage runs and where it lands, the way the built-in stager picks its port: an
    explicit WHOSAID_CDP_PORT is a browser; else the Teams app when its port (WHOSAID_TEAMS_CDP_PORT,
    default 9333) answers as Edg/ and, with --tab, lists that tab (drafts_stager._resolve_port, Q1109); else
    the browser on 9222. An override that is the browser-only stage.ts while the app answers gets a
    warning: its drafts would go to the browser, not the app. #303: --tab is named in the target."""
    cmd = os.environ.get("WHOSAID_DRAFTS_STAGER", "").strip()
    raw_app = os.environ.get("WHOSAID_TEAMS_CDP_PORT") or "9333"
    try:
        app_port = int(raw_app)
    except ValueError:
        app_port = None
    explicit = (os.environ.get("WHOSAID_CDP_PORT") or "").strip()
    app_up = False
    if not explicit and app_port is not None:
        app_up = (_devtools_browser(app_port) or "").startswith("Edg/")
    if cmd:
        info = {"kind": "override", "stager": f"WHOSAID_DRAFTS_STAGER={cmd}", "target": "chosen by the override"}
        if "stage.ts" in cmd and app_up:
            info["warning"] = (f"WHOSAID_DRAFTS_STAGER points at stage.ts (browser only) while the Teams app answers "
                               f"on port {app_port}; drafts go to the browser, not the app. Unset it to use the "
                               f"built-in stager: env -u WHOSAID_DRAFTS_STAGER whosaid drafts stage ...")
        return info
    if explicit:
        target = f"browser on port {explicit} (WHOSAID_CDP_PORT)" + (f", tab {tab}" if tab else "")
    elif app_up and tab and tab not in _devtools_target_ids(app_port):
        target = (f"browser on port {os.environ.get('WHOSAID_BROWSER_CDP_PORT') or '9222'}, tab {tab} "
                  f"(the Teams app on port {app_port} does not list it)")
    elif app_up:
        target = f"Teams app on port {app_port}" + (f", tab {tab}" if tab else "")
    else:
        bport = os.environ.get("WHOSAID_BROWSER_CDP_PORT") or "9222"
        relaunch = (not tab and app_port is not None and os.environ.get("WHOSAID_TEAMS_RELAUNCH", "1") != "0")
        target = (f"browser on port {bport}" + (f", tab {tab}" if tab else "")
                  + (f" (no Teams app on port {app_port}" + ("; stage first tries to start or relaunch it"
                                                            if relaunch else "") + ")"
                     if app_port is not None else ""))
    return {"kind": "built-in", "stager": "built-in drafts_stager.py", "target": target}


def _stage_ws(ws) -> Path | None:
    """The workspace whose ingested chats stage reads; None (history not checked) when there is none."""
    if ws:
        return Path(ws).expanduser()
    if os.environ.get("WHOSAID_DRAFTS_NO_HISTORY"):
        return None
    try:
        return _ws(None)
    except SystemExit:
        return None


def stage(ids: list[str] | None = None, all_ready: bool = False, dry_run: bool = False,
          tab: str | None = None, ws: str | os.PathLike | None = None, replace: bool = False,
          queue: bool = False, edit: bool = False, allow_newer: bool = False, allow_longer: bool = False,
          force: bool = False, siblings_apart: bool = False) -> dict:
    """Stage drafts into their chats; never sends. One per run unless queue: each lands in its own chat's
    compose box, so queue stages them all, oldest first, and stops at the first stager failure.
    A new-chat draft whose text already went out in some chat is refused unless replace or force (#232).
    edit: load a sent draft's verified correction into Teams' Edit box on that message instead (one id;
    never saves). Returns the usual shape, with the edit in staged[0] (sent_message, warnings).
    Other open drafts to the same chat (same label, unless both thread ids are known and differ) refuse the
    stage with the merge hint. siblings_apart (#303), for a caller that keeps them apart on purpose (the
    tmux-agent-fleet-kit outbox approves and sends each one on its own): they don't refuse, and are listed in
    siblings_apart; one that is staged still refuses, since it holds that chat's compose box."""
    if edit:
        if all_ready or len(ids or []) != 1:
            raise DraftsError("stage --edit takes one draft id")
        try:
            r = _stage_edit(ids[0], dry_run, tab, _stage_ws(ws), None, allow_longer, allow_newer)
        except DraftsError as exc:
            return {"staged": [], "skipped": [], "failed": [{"id": ids[0], "why": str(exc)}], "edit": True}
        out = {"staged": [], "skipped": [], "failed": [], "edit": True, "warnings": r.get("warnings") or []}
        if dry_run:
            out["would_run"] = [{"id": ids[0], "argv": r["would_run"], "sent_message": r["sent_message"]}]
        else:
            out["staged"] = [{k: r[k] for k in ("id", "to", "stager", "sent_message")}]
            out["note"] = r["note"]
        return out
    if all_ready:
        ready = [m for m in all_drafts() if m["status"] in OPEN and state(m).startswith("verified")]
        ids = [m["id"] for m in sorted(ready, key=lambda m: m.get("updated_at") or "")]
    ids = ids or []
    if not ids:
        return {"staged": [], "skipped": [], "failed": [], "note": "nothing verified and unstaged"}
    cmd = stager()
    wsp = _stage_ws(ws)
    if not dry_run:
        acquire_lock(" ".join(["stage", *ids]))
    res: dict = {"staged": [], "skipped": [], "failed": [], "would_run": [], "context": {},
                 "stager_info": stager_info(tab)}
    if wsp is None:
        res["history_note"] = "no workspace (WHOSAID_WORKSPACE or --ws): the chat history was not checked"
    else:
        res["teams_sync"] = _stage_sync(wsp)
    try:
        for draft_id in ids:
            m = load(draft_id)
            st, errs = state(m), gate(m, wsp, said=wsp is not None)
            if m["status"] not in OPEN:
                res["failed"].append({"id": draft_id, "why": f"is {m['status']}"})
                continue
            gone = _stage_sent_guard(wsp, m, dry_run) if wsp is not None else None
            if gone:  # never stage over a message that already went out (#228)
                res["context"][draft_id] = chat_context(wsp, m)
                who = "it" if gone["id"] == draft_id else f"staged draft {gone['id']} in the same chat"
                res["failed"].append({"id": draft_id, "sent": gone, "why": f"already sent at {gone['at']}: {who} "
                                      f"is in {m['to']} as your message"
                                      + ("" if dry_run else f"; marked {gone['id']} sent")})
                continue
            if st == "staged" and not (replace or force):
                # bookkeeping only: Teams may no longer hold it (cleared, or another chat open); replace or force
                # opens the chat and puts it back
                res["skipped"].append({"id": draft_id, "why": "already staged with this content; stage it with "
                                       "--replace (MCP replace=true) to open its chat and put it back"})
                continue
            if not (st.startswith("verified") or st == "staged"):
                res["failed"].append({"id": draft_id, "why": f"{st}; owner {owner_line(m['owner'])} must re-verify"})
                continue
            if errs:
                res["failed"].append({"id": draft_id, "why": "gate fails: " + "; ".join(errs)})
                continue
            others = [d for d in all_drafts() if d["id"] != draft_id and d["status"] in OPEN
                      and d["id"] != m.get("supersedes")]
            rivals = [d["id"] for d in others if _one_chat(d, m)]
            if siblings_apart:
                staged = [d["id"] for d in others if d["status"] == "staged" and _one_chat(d, m, by_thread=True)]
                if staged:
                    res["failed"].append({"id": draft_id, "rivals": staged, "why": (
                        f"sibling draft(s) {', '.join(staged)} staged in {m['to']}: that chat's compose box holds "
                        "it. Send it, or clear the box and stage it again later, before staging this one")})
                    continue
                if rivals:
                    res.setdefault("siblings_apart", {})[draft_id] = rivals
                    rivals = []
            if rivals:
                res["failed"].append({"id": draft_id, "rivals": rivals, "why": rival_hint(m, rivals),
                                      "merge": {"tool": "whosaid_draft_merge",
                                                "arguments": {"into": draft_id, "from": rivals}}})
                continue
            if wsp is not None and m.get("new_chat") and not (replace or force):
                el = _new_chat_sent_guard(wsp, m)
                if el:  # a new chat would send it a second time (#232); refused, nothing marked
                    x = el["message"]
                    res["failed"].append({"id": draft_id, "sent_elsewhere": el, "why": (
                        f"probably already sent: your message {x['mid']} in {x['chat']} at {x['at']} "
                        f"({el['verdict']}, ratio {el['ratio']}); a new chat would send it twice. Check it with "
                        f"whosaid drafts audit {draft_id}; mark-sent {draft_id} --message {x['mid']} if that was "
                        "it, or stage with --force (MCP force=true) or --replace to stage anyway")})
                    continue
            if wsp is not None:
                ctx = chat_context(wsp, m)
                res["context"][draft_id] = ctx
                if ctx["already_sent"]:
                    res["skipped"].append({"id": draft_id, "why": f"already in {m['to']} as your message at "
                                           f"{ctx['already_sent']['at']}; run mark-sent --check, or edit "
                                           "that message in the chat instead"})
                    continue
                p = ctx.get("probably_sent")
                if p:  # a guess, not proof: warn and stage anyway (the stager never sends)
                    res.setdefault("warnings", []).append(
                        f"{draft_id}: probably sent already, rewritten: your message {p['mid']} in {m['to']} at "
                        f"{p['at']}, {p['minutes_after_staging']} min after the last stage (ratio {p['ratio']}); "
                        f"if that was this draft, clear the compose box and run whosaid drafts mark-sent {draft_id}")
            sup = load(m["supersedes"]) if m.get("supersedes") else None
            prev = (replace or m["status"] == "staged" or bool(sup and sup["status"] == "staged")
                    or bool(m.get("merged_from_staged")))
            argv = ["--chat", m["to"], "--md", str(ddir(draft_id) / "draft.md")]
            for p in m.get("pages", []):
                argv += ["--attach", p]
            for x in m.get("mentions") or []:
                argv += ["--mention", x]
            if prev:
                argv += ["--replace", "--only-these-attachments"]
            if m.get("new_chat"):
                argv += ["--new-chat"]
            if m.get("group_name"):
                argv += ["--group-name", m["group_name"]]
            if tab:
                argv += ["--tab", tab]
            # a new-chat draft to a group passes the id of the chat those members already have, when the cache
            # knows exactly one, so the stager opens it instead of starting a duplicate (#223); a 1:1 doesn't
            tid = chat_thread_id(m, wsp) if (not m.get("new_chat") or _is_group(m["to"])) else None
            no = _chat_id_refusal(tid)
            if no:
                res["failed"].append({"id": draft_id, "why": no})
                continue
            if tid:
                argv += ["--thread-id", tid]
            if dry_run:
                res["would_run"].append({"id": draft_id, "argv": cmd + argv})
                continue
            env = {**os.environ, "TEAMS_OUTBOX_LOCK": str(_lock_path())}
            staged_hash = content_hash(m)  # what goes into Teams: read before the stager runs, not after
            # The stager's own stderr is captured until it exits, so the heads-up goes out from here (#221).
            print(f"{draft_id}: staging into {m['to']}; hands off the chat app (no Enter, no Send) until it "
                  "finishes", file=sys.stderr, flush=True)
            try:
                r = subprocess.run(cmd + argv, capture_output=True, text=True, env=env, timeout=300)
            except (OSError, subprocess.TimeoutExpired) as exc:
                r = subprocess.CompletedProcess(cmd, 1, "", str(exc))
            tail = (r.stdout or "").strip().splitlines()[-1:] or [""]
            # The stager can run minutes; draft.json may have been edited meanwhile (#263): record the outcome on
            # the draft as it is now, never by saving the copy loaded before the run.
            m = load(draft_id)
            if r.returncode != 0:
                msg = _stager_msg(r)
                _event(m, "stage-failed", err=msg)
                save(m)
                res["failed"].append({"id": draft_id, "why": f"stager exit {r.returncode}: {msg}"})
                break
            m["status"], m["staged_hash"], m["staged_at"] = "staged", staged_hash, now()
            try:  # the stager proved this id is the chat it typed into: keep it for the next stage (#219)
                out = json.loads(tail[0]) if tail[0].startswith("{") else {}
            except ValueError:
                out = {}
            got = out.get("thread_id")
            warn = mention_warning(draft_id, out)
            if warn:
                res.setdefault("warnings", []).append(warn)
            if got and not is_preview_id(got) and not m.get("new_chat") and not m.get("group_name") \
                    and m.get("thread_id_source") != "given":
                m["thread_id"], m["thread_id_source"] = str(got), "staged"
            _event(m, "staged", out=(r.stdout or "")[-500:])
            save(m)
            sup = load(sup["id"]) if sup else None
            if sup and sup["status"] in OPEN:
                sup["status"] = "superseded"
                _event(sup, "superseded", by=draft_id)
                save(sup)
            res["staged"].append({"id": draft_id, "to": m["to"], "stager": tail[0]})
            # The stager focuses the chat it staged: one per run, so the user sends or edits it first.
            if len(ids) > 1 and not queue:
                res["note"] = f"staged 1 of {len(ids)}; run stage --all again for the next (or --queue for all)"
                break
    finally:
        if not dry_run:
            release_lock()
    if not dry_run:
        res.pop("would_run")
    return res


# ---- send (#250): explicit, opt-in, once per draft, with an approval record --------------------

SEND_SWITCH = "WHOSAID_DRAFTS_SEND"


def sender() -> list[str]:
    """WHOSAID_DRAFTS_SENDER when set (tests), else the built-in Teams sender."""
    cmd = os.environ.get("WHOSAID_DRAFTS_SENDER", "").strip()
    if not cmd:
        return ["uv", "run", "--quiet", "--with", "websockets", "python",
                str(Path(__file__).resolve().parent / "drafts_sender.py")]
    return shlex.split(cmd)


def send_log(draft_id: str | None = None) -> list[dict]:
    """The append-only send log (<drafts dir>/.send-log.jsonl), optionally one draft's lines."""
    p = root() / ".send-log.jsonl"
    out = []
    if p.exists():
        for line in p.read_bytes().split(b"\n"):
            try:
                d = json.loads(line.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(d, dict) and (draft_id is None or d.get("id") == draft_id):
                out.append(d)
    return out


def send_error(error: str, *, exit_code: int = 1, draft_id: str | None = None, retry: bool = False) -> dict:
    """A refusal receipt. retry (#291): true only when re-staging the same draft (no new approval) and sending
    once more can work; false means stop, the same text, approval or setup is refused again. An unconfirmed
    receipt is never a retry."""
    scope = {"id": draft_id} if draft_id is not None else {}
    if exit_code == 3:
        return {**scope, "ok": False, "sent": None, "result": "unconfirmed",
                "error": f"{error}. Delivery is unconfirmed. Check the chat before taking any further action",
                "exit": 3, "retry": False}
    return {**scope, "ok": False, "sent": False, "result": "not_sent", "error": error, "exit": exit_code,
            "retry": retry is True}


class SendInterrupted(Exception):
    pass


@contextmanager
def send_signal_handlers():
    def interrupt(signum, _frame):
        raise SendInterrupted(f"Interrupted by {signal.Signals(signum).name}")

    handlers = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for sig, previous in handlers.items():
            signal.signal(sig, previous)


def send(draft_id: str, approved_by: str | None = None, approval_words: str | None = None,
         decision_id: str | None = None, approval_file: str | None = None, expect_hash: str | None = None,
         dry_run: bool = False, tab: str | None = None, cdp_port: int | None = None,
         ws: str | os.PathLike | None = None, *, expect_thread_id: str | None = None,
         expect_mentions: list[str] | None = None, snapshot: bool = False) -> dict:
    """Run the sender under the outbox lock. Exit 1 means no input, 2 means usage, and 3 means delivery unclear.
    snapshot: send the fleet outbox snapshot receipt in approval_file, not a draft from this store."""
    if os.environ.get(SEND_SWITCH) != "1":
        return send_error(f"sending is off: set {SEND_SWITCH}=1 to allow it (off by default)", draft_id=draft_id)
    if not snapshot:
        try:
            load(draft_id)
        except (DraftsError, OSError, ValueError) as exc:
            return send_error(str(exc), draft_id=draft_id)

    argv = [draft_id]
    for flag, v in (("--approved-by", approved_by), ("--approval-words", approval_words),
                    ("--decision-id", decision_id), ("--approval-file", approval_file),
                    ("--expect-hash", expect_hash), ("--expect-thread-id", expect_thread_id),
                    ("--expect-mentions", json.dumps(expect_mentions) if expect_mentions is not None else None),
                    ("--tab", tab), ("--ws", str(ws) if ws else None),
                    ("--cdp-port", str(cdp_port) if cdp_port else None)):
        if v is not None:
            argv += [flag, v]
    if snapshot:
        argv.append("--snapshot")
    if dry_run:
        argv.append("--dry-run")
    try:
        acquire_lock(f"send {draft_id}" + (" --dry-run" if dry_run else ""))
    except DraftsError as exc:  # another stage or send holds the outbox: it frees up
        return send_error(str(exc), draft_id=draft_id, retry=True)
    except (OSError, ValueError) as exc:
        return send_error(str(exc), draft_id=draft_id)

    try:
        env = {**os.environ, "TEAMS_OUTBOX_LOCK": str(_lock_path())}
        try:
            child = subprocess.Popen(sender() + argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        except (OSError, ValueError) as exc:
            return send_error(str(exc), draft_id=draft_id)
        with child:
            try:
                stdout, stderr = child.communicate(timeout=300)
            except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt, SendInterrupted) as exc:
                # The launcher can have an orphaned child. An empty log does not prove no dispatch.
                # Asked to stop first: the sender may still have to put the user's own tab back in front.
                child.terminate()
                end = time.monotonic() + 5
                while child.poll() is None and time.monotonic() < end:
                    try:
                        child.wait(timeout=max(0.0, end - time.monotonic()))
                    except (subprocess.TimeoutExpired, KeyboardInterrupt, SendInterrupted):
                        pass  # a second Ctrl-C doesn't cut that short
                if child.poll() is None:
                    child.kill()
                reason = str(exc) if isinstance(exc, SendInterrupted) else "The sender stopped without a delivery result"
                return send_error(reason, exit_code=1 if dry_run else 3, draft_id=draft_id)
    finally:
        release_lock()

    lines = stdout.splitlines()
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    # Require the sender's structured acknowledgement before asserting a definite refusal. A killed
    # child (including through an intermediate launcher) may have pressed Send and written no JSON.
    results = {0: ("dry-run", False) if dry_run else ("sent", True),
               1: ("not_sent", False), 2: ("not_sent", False), 3: ("unconfirmed", None)}
    expected = results.get(child.returncode)
    if (not isinstance(out, dict) or "sent" not in out or expected is None
            or out.get("result") != expected[0]
            # exit 3 with sent true: the press posted more than one copy (delivered, but not cleanly)
            or not (out["sent"] is expected[1] or (child.returncode == 3 and out["sent"] is True))
            or out.get("ok") is not (child.returncode == 0)):
        reason = f"The sender exited without a reliable result (exit {child.returncode})"
        detail = stderr.decode(errors="replace").strip()[-500:]
        return send_error(f"{reason}: {detail}" if detail else reason, exit_code=1 if dry_run else 3,
                          draft_id=draft_id)
    # retry is the sender's own true, never a guess: a sender without the field reads as stop (#291)
    return {**out, "exit": child.returncode, "id": draft_id,
            **({"retry": out.get("retry") is True and out["result"] == "not_sent"}
               if out["result"] in ("not_sent", "unconfirmed") else {})}


def edit_match(text: str, chat_text: str, ratio: float = 0.75) -> bool:
    """Looser than same_message, for a corrected text: the chat message is the draft, or one paragraph
    of it, give or take the correction."""
    if same_message(text, chat_text):
        return True
    b = _plain(chat_text)
    if len(b) < 20:
        return False
    parts = [text] + [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    return any(difflib.SequenceMatcher(None, _plain(p), b, autojunk=False).ratio() >= ratio for p in parts)


def sent_text(ws: Path | None, m: dict) -> dict | None:
    """Our message in the chat that is this draft as sent: matched against every revision, newest message first."""
    if ws is None:
        return None
    since = (_ms(m.get("staged_at")) or _ms(m.get("created_at")) or 0) - 300_000
    texts = [revision_text(m, r["n"]) for r in revisions(m)] or [_draft_text(m)]
    for x in reversed(draft_chat_messages(ws, m, since_ms=since)):
        if x["self"] and not x.get("file_only") and any(edit_match(t, x["text"]) for t in texts if t.strip()):
            return x
    return None


def find_sent(ws: Path | None, m: dict) -> tuple[dict | None, list[dict]]:
    """(the message this draft went out as, the chat messages after it). By the recorded message id; a
    draft sent before ids were recorded (or marked sent by hand) falls back to the text match."""
    if ws is None:
        return None, []
    sm = m.get("sent_message") or {}
    since = (_ms(sm.get("at")) or _ms(m.get("staged_at")) or _ms(m.get("created_at")) or 0) - 300_000
    msgs = draft_chat_messages(ws, m, since_ms=since)
    if sm.get("mid"):
        hit = next((x for x in msgs if str(x.get("mid")) == str(sm["mid"])), None)
    else:
        hit = sent_text(ws, m)
        hit = next((x for x in msgs if x.get("mid") and x.get("mid") == (hit or {}).get("mid")), hit)
    if hit is None:
        return None, []
    return hit, [x for x in msgs if x["epoch_ms"] > hit["epoch_ms"]]


def _stage_edit(draft_id: str, dry_run: bool, tab: str | None, wsp: Path | None, match_file: str | None,
                allow_longer: bool, allow_newer: bool) -> dict:
    """Load a verified correction of a sent draft into Teams' Edit box on that message (#176, #209).
    The stager never saves the edit: the user checks it and saves it in Teams."""
    m = load(draft_id)
    if m["status"] in OPEN:
        hit = sent_text(wsp, m)  # sent by hand without mark-sent: found in the chat, so it went out
        if not hit:
            raise DraftsError(f"{draft_id} is {state(m)}, not sent; stage it the normal way")
        # it went out as that message; the baseline is what the chat holds, so a correction already in
        # draft.md is a pending edit (and needs its own verify)
        unchanged = _plain_links(_draft_text(m)) == _plain_links(hit["text"])
        _mark_sent(m, hit, "found in chat by stage --edit")
        if not unchanged:
            m["sent_edit_hash"], m["sent_text"] = "unknown", hit["text"]
        if not dry_run:  # a dry run reports, it records nothing
            save(m)
    if m["status"] != "sent":
        raise DraftsError(f"{draft_id} is {m['status']}")
    st = edit_state(m)
    if st == "sent":
        raise DraftsError(f"{draft_id} is sent and unchanged; write the corrected text first (drafts text)")
    if st == "sent, edit drafting":
        raise DraftsError(f"{draft_id}: the correction is not verified; owner {owner_line(m['owner'])} must "
                          "verify it (drafts verify)")
    errs = gate(m, wsp, said=wsp is not None)
    if errs:
        raise DraftsError("gate fails: " + "; ".join(errs))
    new = _draft_text(m).strip()
    warnings: list[str] = []
    if match_file:  # the chat isn't ingested: the user hands over the sent text, so nothing else can be checked
        old, where, after = Path(match_file).expanduser().read_text(), {"from": "--match-file"}, []
        warnings.append("--match-file: the message's id, author and later messages were not checked")
    else:
        if wsp is None:
            raise DraftsError("no workspace (WHOSAID_WORKSPACE or --ws) to find the sent message in")
        hit, after = find_sent(wsp, m)
        if hit is None:
            sm = m.get("sent_message") or {}
            raise DraftsError(f"can't find the sent message in the ingested {m['to']} chat"
                              + (f" (id {sm['mid']})" if sm.get("mid") else "")
                              + "; ingest the chat again (whosaid teams sync), or pass --match-file with the sent text")
        if not hit["self"]:
            raise DraftsError(f"message {hit.get('mid')} in {m['to']} is by {hit.get('speaker')}, not you: "
                              "only your own messages can be edited")
        if hit.get("file_only"):
            raise DraftsError(f"message {hit.get('mid')} in {m['to']} is only a file now, with no text to correct; "
                              "send a new message instead")
        old, where = hit["text"], {k: hit.get(k) for k in ("at", "mid", "folder")}
        others = [x for x in after if not x["self"]]
        if others and not allow_newer:
            last = others[-1]
            raise DraftsError(f"{len(others)} newer message(s) in {m['to']} since yours, the last by "
                              f"{last.get('speaker')} at {last['at']}: \"{last['text'][:80]}\". Editing a message "
                              "people already answered can confuse the thread; send a follow-up instead, or pass "
                              "--allow-newer (allow_newer=true) to edit anyway")
        if others:
            warnings.append(f"{len(others)} newer message(s) from others since yours (--allow-newer)")
        mine = [x for x in after if x["self"]]
        if mine:
            warnings.append(f"you posted {len(mine)} message(s) after this one; the edit changes the older message")
    base = m.get("sent_text") or old
    if _plain_links(base) == _plain_links(new) or _plain_links(old) == _plain_links(new):
        raise DraftsError("draft.md is the same as the sent message; write the corrected text first")
    # The edit replaces the whole message: a draft of which only a part was sent would add the rest.
    if not allow_longer and len(_plain(new)) > 1.5 * len(_plain(old)) + 40:
        raise DraftsError(f"draft.md ({len(_plain(new))} chars) is much longer than the sent message "
                          f"({len(_plain(old))} chars), and the edit replaces the whole message; write only the "
                          "corrected message (drafts text), or pass --allow-longer")
    matchf = ddir(draft_id) / ".edit-match.txt"
    argv = [*stager_builtin(), "--chat", m["to"], "--md", str(ddir(draft_id) / "draft.md"),
            "--edit-sent", "--match-file", str(matchf)]
    if allow_newer:
        argv += ["--allow-newer"]
    tid = chat_thread_id(m, wsp)
    no = _chat_id_refusal(tid)
    if no:
        raise DraftsError(no)
    if tid:
        argv += ["--thread-id", tid]
    if tab:
        argv += ["--tab", tab]
    res: dict = {"id": draft_id, "to": m["to"], "sent_message": where, "warnings": warnings}
    if dry_run:
        return res | {"would_run": argv}
    matchf.write_text(old)
    h, to_text = edit_hash(m), _draft_text(m)  # what goes into the Edit box, read before the stager runs
    acquire_lock(f"stage --edit {draft_id}")
    try:
        env = {**os.environ, "TEAMS_OUTBOX_LOCK": str(_lock_path())}
        print(f"{draft_id}: loading the edit in {m['to']}; hands off Teams (no Enter, no Done) until it finishes",
              file=sys.stderr, flush=True)
        try:
            r = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            r = subprocess.CompletedProcess(argv, 1, "", str(exc))
    finally:
        release_lock()
    m = load(draft_id)  # edits made while the stager ran are kept (#263)
    if r.returncode != 0:
        msg = _stager_msg(r)
        _event(m, "edit-failed", err=msg)
        save(m)
        raise DraftsError(f"stager exit {r.returncode}: {msg}")
    # sent before #209 (no baseline hash): pin one now, or the edit-staged event would read as "unchanged"
    m.setdefault("sent_edit_hash", "unknown")
    edits = m.setdefault("edits", [])
    edits.append({"n": len(edits) + 1, "staged_at": now(),
                  "mid": where.get("mid") or (m.get("sent_message") or {}).get("mid"), "rev": len(revisions(m)),
                  "from_text": old, "to_text": to_text, "hash": h, "edited_at": None})
    m["edit_staged_hash"] = h
    _event(m, "edit-staged", n=len(edits), message=where, out=(r.stdout or "")[-300:])
    save(m)
    return res | {"stager": ((r.stdout or "").strip().splitlines() or [""])[-1],
                  "note": "the new text is in Teams' Edit box on your message; check it and save it in Teams"}


def edit_sent(draft_id: str, dry_run: bool = False, tab: str | None = None, ws: str | os.PathLike | None = None,
              match_file: str | None = None, allow_longer: bool = False, allow_newer: bool = False) -> dict:
    """`drafts edit-sent ID`: an alias of `drafts stage ID --edit` (same gates, #209)."""
    return _stage_edit(draft_id, dry_run, tab, _stage_ws(ws), match_file, allow_longer, allow_newer)


def stager_builtin() -> list[str]:
    """Edit-sent uses the built-in Teams web stager (WHOSAID_DRAFTS_STAGER has no edit mode);
    WHOSAID_DRAFTS_EDIT_STAGER overrides it (tests, other chat apps)."""
    cmd = os.environ.get("WHOSAID_DRAFTS_EDIT_STAGER", "").strip()
    if cmd:
        return shlex.split(cmd)
    return ["uv", "run", "--quiet", "--with", "websockets", "python",
            str(Path(__file__).resolve().parent / "drafts_stager.py")]


# ---- CLI ---------------------------------------------------------------------------

def _ws(arg: str | None) -> Path:
    from wsconfig import resolve_workspace
    return resolve_workspace(arg)


def _print_rows(rows: list[dict]) -> None:
    if not rows:
        print("outbox empty")
    for r in rows:
        extra = f"   supersedes: {r['supersedes']}" if r.get("supersedes") else ""
        if r.get("rivals"):
            extra += f"   rivals: {r['rivals']}"
        if r.get("merged_into"):
            extra += f"   merged_into: {r['merged_into']}"
        if r.get("merged_from"):
            extra += f"   merged_from: {', '.join(r['merged_from'])}"
        print(f"{r['id']}\n   to: {r['to']}   state: {r['state']}   owner: {r['owner_line']}   "
              f"updated: {r['updated_at'][5:16]}{extra}")
        if r.get("stale_staged"):
            print(f"   stale: {r['stale_staged']['hint']}")


def _print_audit(d: dict) -> None:
    """One audit verdict, for people: the verdict line, then its evidence."""
    x = d.get("message") or {}
    print(f"{d['id']}: {d['verdict']}   (to {d['to']}, staged {(d.get('staged_at') or '?')[:16]})")
    if x:
        print(f"   message {x['mid']} in {x['chat']} at {x['at']}, {d['minutes_after_staging']} min after staging; "
              f"ratio {d['ratio']}, {int(d['kept_share'] * 100)}% of the sentences kept")
        if d["verdict"] == "sent elsewhere":
            print(f"   recipients in that chat: {', '.join(d['recipients_in']) or 'none'}; not in it: "
                  f"{', '.join(d['recipients_not_in']) or 'none'}")
        for s in d.get("dropped") or []:
            print(f"   dropped: {s[:120]}")
        if d.get("shared_tokens"):
            print(f"   shared: {', '.join(d['shared_tokens'])}")
        print(f"   stays {d['status']}; if that was it: {d['confirm']}")
    else:
        print(f"   searched {len(d['chats_searched'])} chat(s): {', '.join(d['chats_searched'])[:300]}")
        lo = d.get("last_own_in_target")
        print("   last own message in the target chat since staging: "
              + (f"{lo['at']} {lo['text'][:80]}" if lo else "none"))
        if d["coverage"].get("caveat"):
            print(f"   caveat: {d['coverage']['caveat']}")
    for e in d.get("excluded") or []:
        print(f"   excluded {e['mid']} in {e['chat']}: {e['why']}")


def _print_sweep(r: dict) -> None:
    for d in r["drafts"]:
        print(f"{d['id']}  {d['state']}  to {d['to']}  flags: {', '.join(d['flags']) or 'none'}")
        if d["orphaned"]:
            print(f"   orphaned: {d['orphaned']['why']} [{d['orphaned']['owner_line']}]")
        for f in d["fact_stale"]:
            print(f"   fact-stale: {f['why']}")
        for f in d["unchecked_facts"]:
            print(f"   unchecked: {f.get('ref') or ''} {f['why']}".rstrip())
        if d["aged_out"]:
            print(f"   aged out: {d['aged_out']['hint']}")
        if d["rivals"]:
            print(f"   rivals: {len(d['rivals']['group']) - 1} other open draft(s) to {d['to']}"
                  + (f"; not joined because {d['rivals']['why_not_joined']}" if d["rivals"]["why_not_joined"] else ""))
    for g in r["rival_groups"]:
        print(f"merge {g['to']}: whosaid_draft_merge {json.dumps(g['merge']['arguments'])}\n   cli: {g['cli']}")
    c = r["counts"]
    print(f"{len(r['drafts'])} open draft(s): {c['orphaned']} orphaned, {c['fact_stale']} fact-stale, "
          f"{c['aged_out']} aged out (ttl {r['ttl_days']:g}d), {c['rivals']} with rivals; read-only, nothing changed")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="whosaid drafts", description="Offline outbox for verified chat drafts.")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("new")
    a.add_argument("--to", required=True)
    a.add_argument("--topic", required=True)
    a.add_argument("--page", action="append", default=[])
    a.add_argument("--supersedes")
    a.add_argument("--new-chat", action="store_true")
    a.add_argument("--group-name", help="start a NEW group chat with this name even when these people already "
                   "have one (Teams' Add group name); needs two or more people in --to")
    a.add_argument("--thread-id", help="the chat's Teams thread id (19:...@thread.v2); default: from the "
                   "Teams cache when exactly one chat has the recipient's name")
    a.add_argument("--mention", action="append", default=[], help="a name to @mention when staged")
    a.add_argument("--new", action="store_true", dest="separate",
                   help="a second draft even if the recipient has an open one (stage refuses both until one is "
                        "dropped or merged)")
    a.add_argument("--ws", help="workspace whose chats show staged drafts to this recipient already sent; "
                   "those are closed first (default WHOSAID_WORKSPACE)")
    force = "change a draft another live session owns"
    a = sub.add_parser("text")
    a.add_argument("id")
    a.add_argument("--file", required=True, help="markdown file, or - for stdin")
    a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("claims")
    a.add_argument("id")
    a.add_argument("--file", required=True, help="JSON {claims, stakeholders, docs}, or - for stdin")
    a.add_argument("--force", action="store_true", help=force)
    a.add_argument("--ws", help="workspace whose index resolves said claims' turns (default WHOSAID_WORKSPACE)")
    for name in ("attach", "detach"):
        a = sub.add_parser(name)
        a.add_argument("id")
        a.add_argument("page")
        a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("mentions", help="set the names to @mention (none clears them)")
    a.add_argument("id")
    a.add_argument("names", nargs="*")
    a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("thread-id", help="set the chat's Teams thread id (none clears it)")
    a.add_argument("id")
    a.add_argument("thread_id", nargs="?", default="")
    a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("recipients", help="change who the draft goes to (#259); it is unverified until verified again")
    a.add_argument("id")
    a.add_argument("--to", help='the recipients, exactly as the chat list shows them ("First Last", "A, B and C")')
    a.add_argument("--new-chat", action=argparse.BooleanOptionalAction, default=None,
                   help="start a new chat (--no-new-chat: the existing one)")
    a.add_argument("--thread-id", help="the new chat's Teams thread id; default: dropped, then from the Teams cache")
    a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("verify")
    a.add_argument("id")
    a.add_argument("--force", action="store_true", help=force)
    a.add_argument("--voice", choices=(*VOICE_MODES, "clear"),
                   help="per-draft voice lint mode for a real exception (needs --reason); clear drops it")
    a.add_argument("--reason", help="why this draft is an exception to the voice lint")
    a.add_argument("--ws", help="workspace whose whosaid.toml [drafts] voice_lint applies and whose index and "
                   "chats said claims and recap replies are checked against (default WHOSAID_WORKSPACE)")
    a.add_argument("--recap-days", type=int, default=14,
                   help="a recap reply's points are searched in the recipient's meetings of the last N days (14)")
    a = sub.add_parser("lint", help="the voice lint alone, read-only")
    a.add_argument("id", nargs="?")
    a.add_argument("--all", action="store_true", help="every open draft")
    a.add_argument("--ws", help="workspace whose whosaid.toml [drafts] voice_lint applies (default WHOSAID_WORKSPACE)")
    a.add_argument("--json", action="store_true")
    sub.add_parser("path").add_argument("id")
    stale_ws = ("workspace whose chats show whether a staged draft is stale: staged over [drafts] "
                "stale_staged_hours (48) ago with no message of yours since (default WHOSAID_WORKSPACE)")
    a = sub.add_parser("list")
    a.add_argument("--all", action="store_true")
    a.add_argument("--mine", action="store_true")
    a.add_argument("--json", action="store_true")
    a.add_argument("--ws", help=stale_ws)
    a = sub.add_parser("mine")
    a.add_argument("--json", action="store_true")
    a.add_argument("--ws", help=stale_ws)
    a = sub.add_parser("show")
    a.add_argument("id")
    a.add_argument("--rev", type=int, help="the text of revision N (1 is the oldest)")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("diff")
    a.add_argument("id")
    a.add_argument("--from", type=int, dest="rev_from")
    a.add_argument("--to", type=int, dest="rev_to")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("html")
    a.add_argument("--out", help="default: <drafts dir>/outbox.html")
    a.add_argument("--all", action="store_true", help="include sent, dropped and superseded")
    a = sub.add_parser("stakeholders")
    a.add_argument("ws", nargs="?")
    a.add_argument("--topic", action="append", required=True)
    a.add_argument("--repo")
    a.add_argument("--path", action="append", default=[])
    a.add_argument("--exclude", action="append", default=[], help="a name to leave out (yourself)")
    a.add_argument("-k", type=int, default=25)
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("stale-check")
    a.add_argument("ws", nargs="?")
    a.add_argument("id", nargs="?")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("stage")
    a.add_argument("id", nargs="?")
    a.add_argument("--all", action="store_true")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--tab")
    a.add_argument("--siblings-apart", action="store_true",
                   help="other open drafts to this chat are kept apart on purpose (an outbox that sends each one "
                        "on its own): they don't refuse the stage; a staged one still does (#303)")
    a.add_argument("--replace", action="store_true",
                   help="overwrite text already in the compose box and drop its old attachments")
    a.add_argument("--ws", help="workspace with the ingested chats (default WHOSAID_WORKSPACE)")
    a.add_argument("--queue", action="store_true", help="with --all: stage every verified draft, oldest first")
    a.add_argument("--edit", action="store_true",
                   help="a sent draft: load its verified correction into Teams' Edit box on the sent message "
                        "(never saves; you save it in Teams)")
    a.add_argument("--allow-newer", action="store_true",
                   help="with --edit: edit even though others posted after your message")
    a.add_argument("--allow-longer", action="store_true",
                   help="with --edit: the new text may be much longer than the sent one")
    a.add_argument("--force", action="store_true",
                   help="stage a new-chat draft even though its text already went out in some chat")
    a = sub.add_parser("stage-file", help="stage one draft kept outside this store from a stage file (JSON: id, "
                                          "destination, threadId or channelTarget, body_file, attachments, mentions); never "
                                          "sends")
    a.add_argument("file")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--tab")
    a.add_argument("--replace", action="store_true",
                   help="overwrite text already in the compose box and drop its old attachments")
    a.add_argument("--replace-if-box", metavar="PREV",
                   help="PREV: the stage file of an earlier stage of this draft (same schema, bodyHash required). "
                        "Like --replace, but in the same stager run the compose box is read right before the "
                        "clearing: empty or PREV's text, links and mentions (compared as drafts send does) is "
                        "cleared and staged; anything else is exit 1, reason box_not_ours, nothing cleared")
    a.add_argument("--app-only", action="store_true",
                   help="stage only in the Teams desktop app; when it doesn't answer: exit 1, reason no_app, "
                        "nothing touched (no browser fallback)")
    a = sub.add_parser("targets", help="what this whosaid can stage and send to: chat, channel-post, channel-reply, "
                                       "and why not for the rest. Describes the build, touches nothing")
    a.add_argument("--json", action="store_true", help="accepted; the output is always JSON")
    a = sub.add_parser("posted", help="read-only: your own recent posts in a thread, from the offline Teams cache; "
                                      "with --body-file, which of them are that body (exit 0 one, 1 none, 3 several)")
    a.add_argument("--thread", required=True, help="Teams thread id (19:...@thread.v2)")
    a.add_argument("--since", help="only posts at or after this ISO time")
    a.add_argument("--body-file", help="a markdown body to match against the posts")
    a.add_argument("--mention", action="append", default=[],
                   help="a name the stager typed as a mention first (repeat, in order); a post matches only with it")
    a.add_argument("--json", action="store_true", help="accepted; the output is always JSON")
    a = sub.add_parser("arrived", help="read-only: did a sent draft arrive, read from the chat open on the Teams page "
                                       "over CDP (exit 0 arrived, 1 not found, 3 needs a person, 4 cannot tell)")
    arrived_args(a)
    a = sub.add_parser("delivered", help="read-only: did a send land? waits up to --wait for the read-back from the "
                                         "app cache (self-chat included), then the open Teams page over CDP; one "
                                         "verdict with message id and server time (exit 0 verified, 3 unconfirmed)")
    delivered_args(a)
    a = sub.add_parser("send", help="off unless WHOSAID_DRAFTS_SEND=1: press Send once on a staged draft, with an "
                                    "approval record (who, their words, a decision id); at most once per draft")
    a.add_argument("id")
    a.add_argument("--approved-by", help="who approved this send")
    a.add_argument("--approval-words", help="their words, quoted")
    a.add_argument("--decision-id", help="the decision that approved it (one decision, one draft)")
    a.add_argument("--approval-file", help="JSON {id, hash, threadId, words, by, decision_id} instead of approval flags")
    a.add_argument("--expect-hash", help="approved content hash (required without --approval-file)")
    a.add_argument("--expect-thread-id", help="approved Teams thread id (required without --approval-file)")
    a.add_argument("--expect-mentions", help="approved ordered JSON mentions array (required for multiple mentions)")
    a.add_argument("--snapshot", action="store_true",
                   help="send the fleet outbox snapshot receipt in --approval-file (its body_file, attachments and "
                        "threadId or channelTarget), not a draft from this outbox")
    a.add_argument("--dry-run", action="store_true", help="every check, no input dispatched, nothing logged")
    a.add_argument("--tab")
    a.add_argument("--cdp-port", type=int)
    a.add_argument("--ws", help="workspace with the ingested chats (default WHOSAID_WORKSPACE)")
    a = sub.add_parser("edit-sent", help="alias of stage ID --edit (plus --match-file for a chat not ingested)")
    a.add_argument("id")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--tab")
    a.add_argument("--ws", help="workspace with the ingested chats (default WHOSAID_WORKSPACE)")
    a.add_argument("--match-file", help="text of the sent message, when it isn't ingested yet")
    a.add_argument("--allow-longer", action="store_true", help="the new text may be much longer than the sent one")
    a.add_argument("--allow-newer", action="store_true", help="edit even though others posted after your message")
    a = sub.add_parser("mark-sent")
    a.add_argument("id", nargs="?", help="a draft id, or with --check an optional workspace")
    a.add_argument("--check", action="store_true", help="mark staged drafts sent that show up in the ingested chat")
    a.add_argument("--backfill", action="store_true",
                   help="with --check: also record the message for sent drafts closed by hand without one")
    a.add_argument("--ws")
    a.add_argument("--reason")
    a.add_argument("--message", metavar="MID",
                   help="the id of the message it went out as, in any chat (an edited or elsewhere send)")
    a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("audit", help="search every chat for each staged draft's send: a verdict and its "
                       "evidence; read-only, never closes a draft")
    a.add_argument("id", nargs="?")
    a.add_argument("--staged-before", metavar="AGE", help="only drafts staged more than AGE ago (48h, 2d, 90m)")
    a.add_argument("--ws", help="workspace with the ingested chats (default WHOSAID_WORKSPACE)")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("merge", help="fold open drafts to the same recipient into one")
    a.add_argument("into")
    a.add_argument("from_ids", nargs="+", metavar="from")
    a.add_argument("--text-file", help="the merged message (markdown, or - for stdin); default: the texts joined")
    a.add_argument("--dry-run", action="store_true", help="print the merged result and clashes, write nothing")
    a.add_argument("--force", action="store_true", help=force)
    a = sub.add_parser("sweep", help="outbox hygiene, read-only: orphaned owners, fact-stale PR/ticket claims, "
                       "drafts open past [drafts] open_ttl_days, rival drafts to one recipient and the merge call")
    a.add_argument("ids", nargs="*", metavar="id")
    a.add_argument("--to", help="only drafts to this recipient")
    a.add_argument("--ws", help="workspace whose whosaid.toml [drafts] sets open_ttl_days, default_repo, "
                   "ticket_pattern and ticket_state_cmd (default WHOSAID_WORKSPACE)")
    a.add_argument("--offline", action="store_true", help="skip the PR (gh) and ticket lookups")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("unstage", help="staged back to verified, after the compose box was cleared by hand")
    a.add_argument("id")
    a.add_argument("--reason")
    a = sub.add_parser("drop")
    a.add_argument("id")
    a.add_argument("--reason")
    a.add_argument("--force", action="store_true", help=force)
    return p


def _read_arg_file(f: str) -> str:
    return sys.stdin.read() if f == "-" else Path(f).read_text()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        if exc.code and argv[:1] == ["send"]:
            print(json.dumps(send_error("Invalid arguments for drafts send", exit_code=2)))
        raise
    try:
        c = args.cmd
        if c == "new":
            r = new(args.to, args.topic, args.page, args.supersedes, args.new_chat,
                    mentions=args.mention, separate=args.separate, thread_id=args.thread_id, ws=args.ws,
                    group_name=args.group_name)
            print(json.dumps({k: v for k, v in r.items() if k != "note"}, indent=2))
            if r.get("note"):
                print(f"note: {r['note']}", file=sys.stderr)
        elif c == "text":
            r = write(args.id, text=_read_arg_file(args.file), force=args.force)
            print(f"{r['id']}: {r['state']}")
        elif c == "claims":
            data = json.loads(_read_arg_file(args.file))
            r = write(args.id, claims=data.get("claims", []), stakeholders=data.get("stakeholders", []),
                      docs=data.get("docs", []), force=args.force)
            print(f"{r['id']}: {r['state']}; gate: {len(gate(load(args.id), args.ws))} open")
            for k in said_check(claims_of(load(args.id)), args.ws)["said"]:  # the real words, before the prose
                for t in k["turns"]:
                    print(f"  said {k['key']}: [{t['meeting']} @ {t['t_str']}] {t['speaker']}: {t['text']}")
                for e in k["errors"]:
                    print(f"  said {k['key']}: {e}")
        elif c in ("attach", "detach"):
            page = os.path.abspath(os.path.expanduser(args.page))
            key = "pages" if c == "attach" else "remove_pages"
            write(args.id, force=args.force, **{key: [page]})
            print("\n".join(load(args.id)["pages"]) or "(no pages)")
        elif c == "mentions":
            write(args.id, mentions=args.names, force=args.force)
            print(", ".join(load(args.id).get("mentions") or []) or "(no mentions)")
        elif c == "recipients":
            if args.to is None and args.new_chat is None:
                raise DraftsError("pass --to and/or --new-chat/--no-new-chat")
            r = write(args.id, to=args.to, new_chat=args.new_chat, thread_id=args.thread_id, force=args.force)
            m = load(args.id)
            print(f"{m['id']}: to {m['to']}{' (new chat)' if m.get('new_chat') else ''}; {r['state']}")
        elif c == "thread-id":
            write(args.id, thread_id=args.thread_id, force=args.force)
            print(load(args.id).get("thread_id") or "(no thread id: the stager checks the chat title)")
        elif c == "verify":
            r = verify(args.id, force=args.force, voice=args.voice, reason=args.reason, ws=args.ws,
                       recap_days=args.recap_days)
            print(f"verified {r['id']}: {r['confirmed']} confirmed, {r['unverified']} unverified, "
                  f"{r['refuted']} refuted and dropped, {r['stakeholders']} stakeholder(s)")
            for p in (r["recap"] or {}).get("points") or []:
                print(f"  recap point {p['n']} ({p['stance']}): {p['text']}")
                for t in p["turns"]:
                    print(f"    [{t['meeting']} @ {t['t_str']}] {t['speaker']}: {t['text'][:200]}")
            for w in r["voice_warnings"]:
                print(f"warning: {w}", file=sys.stderr)
            if r.get("mentions_added"):
                print(f"mentions added from the text: {', '.join(r['mentions_added'])} (staged as real @mentions "
                      "at the start of the message)")
        elif c == "lint":
            r = lint(args.id, all_open=args.all, ws=args.ws)
            if args.json:
                print(json.dumps(r, indent=2))
            for d in [] if args.json else r["drafts"]:
                verdict = "FAIL" if d["would_fail"] else "ok"
                print(f"{d['id']}  {verdict}  voice lint {d['mode']} ({d['source']})")
                for e in d["errors"]:
                    print(f"   error: {e}")
                for w in d["warnings"]:
                    print(f"   warning: {w}")
            return 1 if r["would_fail"] else 0
        elif c == "path":
            print(ddir(load(args.id)["id"]))
        elif c in ("list", "mine"):
            rows = listing(include_closed=getattr(args, "all", False), mine=c == "mine" or args.mine, ws=args.ws)
            print(json.dumps(rows, indent=2)) if args.json else _print_rows(rows)
        elif c == "sweep":
            r = sweep(args.ids, args.to, args.ws, args.offline)
            print(json.dumps(r, indent=2)) if args.json else _print_sweep(r)
        elif c == "show":
            s = show(args.id, args.rev)
            if args.json:
                print(json.dumps(s, indent=2))
            else:
                o = s["owner"]
                print(f"# {s['id']}\nto: {s['to']}\nstate: {s['state']}\npages: {', '.join(s['pages']) or '(none)'}")
                if s["mentions"]:
                    print(f"mentions: {', '.join(s['mentions'])}")
                if s["merged_from"]:
                    print(f"merged_from: {', '.join(s['merged_from'])}")
                if s["merged_into"]:
                    print(f"merged_into: {s['merged_into']}")
                for k in s["contributors"]:
                    print(f"contributor: {k.get('name') or '(unnamed)'} {(k.get('sessionId') or '')[:8]}")
                if s["revisions"]:
                    by = (s["revision_log"][(s["rev"] or 1) - 1].get("by") or {})
                    print(f"revision: {s['rev']} of {s['revisions']} (by {by.get('name') or (by.get('sessionId') or 'user')[:8]})")
                print(f"owner: {s['owner_line']}\n  cwd: {o.get('cwd')}\n  resume: {o.get('resume') or '(not made from Claude Code)'}")
                if o.get("name"):
                    print(f'  from another Claude session: SendMessage to "{o["name"]}"')
                print(f"\n--- draft.md\n{(s['text'] or '(missing)').rstrip(chr(10))}\n--- claims")
                for k in s["claims"].get("claims", []):
                    print(f"  [{k.get('verdict') or '?'}{', dropped' if k.get('dropped') else ''}] ({k.get('kind') or '?'}) {k.get('text')}")
                for st in s["claims"].get("stakeholders", []):
                    print(f"  stakeholder {st.get('name')}: {st.get('why') or ''}; searched: {' | '.join(st.get('searched') or [])}")
                if s["gate"]:
                    print("--- gate\n  - " + "\n  - ".join(s["gate"]))
        elif c == "diff":
            r = diff(args.id, args.rev_from, args.rev_to)
            if args.json:
                print(json.dumps(r, indent=2))
            else:
                print(r["diff"] or f"rev {r['from']} and rev {r['to']} are the same")
        elif c == "html":
            r = html_page(args.out, args.all)
            print(f"{r['path']} ({r['drafts']} draft(s))")
        elif c == "stakeholders":
            r = stakeholders(_ws(args.ws), args.topic, args.repo, args.path, args.k, args.exclude)
            if args.json:
                print(json.dumps(r, indent=2))
            else:
                for p in r["stakeholders"][:15]:
                    nw = p["newest"]
                    print(f"{p['score']:>7.3f}  {p['name']}  ({p['why']})"
                          + (f"\n         newest: {nw['meeting']} {nw['t_str']} {nw['text'][:90]}" if nw else ""))
        elif c == "stale-check":
            r = stale_check(_ws(args.ws), args.id)
            if args.json:
                print(json.dumps(r, indent=2))
            elif not r["maybe_stale"]:
                print(f"no new statements since verify ({r['checked']} draft(s) checked)")
            else:
                for d in r["maybe_stale"]:
                    print(f"{d['id']} (to {d['to']}, owner {d['owner_line']}), verified {d['verified_at'][:16]}")
                    for f in d["new_statements"]:
                        print(f"   {f['meeting']} {f['t_str']} {f['speaker']} on '{f['topic']}': {f['text'][:100]}")
        elif c == "edit-sent":
            r = edit_sent(args.id, args.dry_run, args.tab, args.ws, args.match_file, args.allow_longer,
                          args.allow_newer)
            for w in r.get("warnings") or []:
                print(f"warning: {w}", file=sys.stderr)
            if "would_run" in r:
                print(f"{r['id']}: would edit your message in {r['to']} ({r['sent_message']}): "
                      + " ".join(shlex.quote(x) for x in r["would_run"]))
            else:
                print(f"{r['id']}: {r['note']}. {r['stager']}")
        elif c == "send":
            try:
                mentions = json.loads(args.expect_mentions) if args.expect_mentions is not None else None
                if args.expect_mentions is not None and not isinstance(mentions, list):
                    raise ValueError
            except ValueError:
                r = send_error("--expect-mentions needs a JSON array of names", exit_code=2)
            else:
                try:
                    with send_signal_handlers():
                        r = send(args.id, args.approved_by, args.approval_words, args.decision_id, args.approval_file,
                                 args.expect_hash, args.dry_run, args.tab, args.cdp_port, args.ws,
                                 expect_thread_id=args.expect_thread_id, expect_mentions=mentions,
                                 snapshot=args.snapshot)
                except SendInterrupted as exc:
                    r = send_error(str(exc), exit_code=1 if args.dry_run else 3, draft_id=args.id)
            if r.get("error"):
                print(f"send: {r['error']}", file=sys.stderr)
            print(json.dumps(r))
            return int(r["exit"])
        elif c == "posted":
            r = posted(args.thread, args.since, args.body_file, mentions=args.mention)
            if r.get("error"):
                print(f"posted: {r['error']}", file=sys.stderr)
            print(json.dumps(r))
            return int(r["exit"])
        elif c == "arrived":
            reexec_without_websockets("drafts_arrived", "arrived", argv)
            import drafts_arrived
            r = drafts_arrived.run_args(args)
            if r.get("error"):
                print(f"arrived: {r['error']}", file=sys.stderr)
            print(json.dumps(r))
            return int(r["exit"])
        elif c == "delivered":
            if not args.no_browser:
                reexec_without_websockets("drafts_delivered", "delivered", argv)
            import drafts_delivered
            r = drafts_delivered.run_args(args)
            if r.get("error"):
                print(f"delivered: {r['error']}", file=sys.stderr)
            print(json.dumps(r))
            return int(r["exit"])
        elif c == "targets":
            import teams_channel_target
            print(json.dumps(teams_channel_target.targets()))
            return 0
        elif c == "stage-file":
            r = stage_file(args.file, args.dry_run, args.tab, args.replace, args.app_only, args.replace_if_box)
            if r.get("error"):
                print(f"stage-file: {r['error']}", file=sys.stderr)
            for w in r.get("warnings") or []:
                print(f"warning: {w}", file=sys.stderr)
            print(json.dumps(r))
            return int(r["exit"])
        elif c == "stage":
            if not args.all and not args.id:
                raise DraftsError("need an id or --all")
            if args.queue and not args.all:
                raise DraftsError("--queue needs --all")
            if (args.allow_newer or args.allow_longer) and not args.edit:
                raise DraftsError("--allow-newer/--allow-longer go with --edit")
            if args.edit and (args.all or args.replace or args.force):
                raise DraftsError("--edit takes one draft id (no --all, --replace, --force)")
            r = stage([args.id] if args.id else None, args.all, args.dry_run, args.tab, args.ws, args.replace,
                      queue=args.queue, edit=args.edit, allow_newer=args.allow_newer, allow_longer=args.allow_longer,
                      force=args.force, siblings_apart=args.siblings_apart)
            for w in r.get("warnings") or []:
                print(f"warning: {w}", file=sys.stderr)
            si = r.get("stager_info")
            if si:
                print(f"stager: {si['stager']}" + (f", {si['target']}" if si["kind"] == "built-in" else ""),
                      file=sys.stderr)
                if si.get("warning"):
                    print(f"warning: {si['warning']}", file=sys.stderr)
            for did, ctx in r.get("context", {}).items():
                print(f"{did}: {ctx['chat']} has {ctx['ingested']} ingested message(s) in 14 days"
                      + (f", newest {ctx['newest_at'][:16]}" if ctx["newest_at"] else ""))
                for x in ctx["recent"]:
                    print(f"   {x['at'][5:16]} {'you' if x['self'] else x['speaker']}: {x['text'][:100]}")
                if ctx["reply_since_ours"]:
                    print("   they replied after your last message")
            if r.get("history_note"):
                print(r["history_note"], file=sys.stderr)
            for did, sib in (r.get("siblings_apart") or {}).items():
                print(f"{did}: {len(sib)} other open draft(s) to this chat kept apart (--siblings-apart): "
                      f"{', '.join(sib)}", file=sys.stderr)
            for s in r.get("would_run", []):
                print(f"{s['id']}: would run {' '.join(shlex.quote(x) for x in s['argv'])}")
            for s in r["staged"]:
                print(f"{s['id']}: {'edit staged on your message' if r.get('edit') else 'staged'} in {s['to']}. "
                      f"{s['stager']}")
            for s in r["skipped"]:
                print(f"{s['id']}: skip, {s['why']}")
            for s in r["failed"]:
                print(f"{s['id']}: {s['why']}", file=sys.stderr)
            if r.get("note"):
                print(r["note"])
            return 1 if r["failed"] else 0
        elif c == "audit":
            r = audit(_ws(args.ws), args.id, args.staged_before)
            if args.json:
                print(json.dumps(r, indent=2))
                return 0
            for d in r["drafts"]:
                _print_audit(d)
            if not r["drafts"]:
                print(r.get("note") or "no staged drafts")
            for n in r.get("notes") or []:
                print(f"note: {n}", file=sys.stderr)
        elif c == "mark-sent" and args.check:
            r = sent_check(_ws(args.ws or args.id), backfill=args.backfill)
            for s in r.get("backfilled", []):
                print(f"{s['id']}: backfilled, went out at {s['at']} (found in {s['folder']})")
            for s in r.get("not_found", []):
                print(f"{s['id']}: sent, its message not found in the chat"
                      + (f" (lookup failed: {s['error']})" if s.get("error") else ""))
            for s in r["sent"]:
                print(f"{s['id']}: sent at {s['at']} (found in {s['folder']})")
            for s in r["still_staged"]:
                print(f"{s['id']}: still staged, {s['why']}")
            for s in r["edited"]:
                print(f"{s['id']}: edit {s['n']} saved in Teams at {s['edited_at']}")
            for s in r["edit_not_seen"]:
                print(f"{s['id']}: edit staged, not seen saved yet: {s['why']}")
            for s in r.get("learned", []):
                print(f"{s['id']}: learned the new chat's thread id {s['thread_id']}")
            for s in r.get("not_learned", []):
                print(f"{s['id']}: {s['why']} ({', '.join(s['candidates'])})")
            for s in r.get("probably_sent", []):
                print(f"{s['id']}: probably sent, rewritten: your message {s['mid']} at {s['at']}, "
                      f"{s['minutes_after_staging']} min after staging (ratio {s['ratio']}); stays staged, "
                      f"confirm with {s['confirm']}")
            if not any(r.get(k) for k in ("sent", "still_staged", "edited", "edit_not_seen", "backfilled", "not_found",
                                          "probably_sent", "learned", "not_learned")):
                print("no staged drafts")
            elif r["still_staged"]:
                print(r["note"])
        elif c == "merge":
            r = merge(args.into, args.from_ids, _read_arg_file(args.text_file) if args.text_file else None,
                      force=args.force, dry_run=args.dry_run)
            verb = "would merge" if r["dry_run"] else "merged"
            print(f"{verb} {', '.join(r['from'])} into {r['into']} (to {r['to']}): {len(r['claims'])} claim(s), "
                  f"{len(r['stakeholders'])} stakeholder(s), {len(r['pages'])} page(s), "
                  f"{len(r['mentions'])} mention(s), {len(r['docs'])} doc(s)")
            if r["dry_run"]:
                for k in r["claims"]:
                    print(f"  claim [{k.get('verdict') or '?'}] {_claim_id(k)}")
                for st in r["stakeholders"]:
                    print(f"  stakeholder {st.get('name')}; searched: {' | '.join(st.get('searched') or [])}")
                for pg in r["pages"]:
                    print(f"  page {pg}")
                for cl in r["clashes"]:
                    print(f"  CLASH {cl['key']}: {cl['kept']} vs {cl['other']}", file=sys.stderr)
                return 1 if r["clashes"] else 0
            if r["text_joined"]:
                print("text: the drafts' texts are joined with blank lines; rewrite them as one message "
                      "(drafts text), then verify")
            print(f"{r['into']}: {r['state']}; verify it again before stage")
        elif c == "unstage":
            r = unstage(args.id, args.reason)
            print(f"{r['id']}: {r['state']}")
        elif c in ("mark-sent", "drop"):
            if not args.id:
                raise DraftsError("need a draft id (or mark-sent --check)")
            if getattr(args, "backfill", False):  # mark-sent only; drop has no --backfill
                raise DraftsError("--backfill goes with --check")
            r = close(args.id, "sent" if c == "mark-sent" else "dropped", args.reason, force=args.force,
                      ws=getattr(args, "ws", None), message=getattr(args, "message", None))
            sm = r.get("sent_message") or {}
            print(f"{r['id']}: {r['status']}" + (f" (message at {sm['at']})" if sm.get("at") else "")
                  + (f" (message {sm['mid']} in {sm['chat']})" if sm.get("chat") else ""))
            if r.get("lookup_error"):
                print(f"whosaid drafts: closed, but the chat lookup failed ({r['lookup_error']}); "
                      "run mark-sent --check --backfill later to record the message", file=sys.stderr)
    except DraftsError as e:
        print(f"whosaid drafts: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
