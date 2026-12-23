#!/usr/bin/env python3
"""
drafts_sender.py: explicit, opt-in send of ONE staged draft, with an approval record (GitHub issue #250).

The stager (drafts_stager.py) never sends and stays that way: this is a separate module with its own CDP
choke point. Run it through `whosaid drafts send` (which holds the outbox lock); it refuses to run without
$TEAMS_OUTBOX_LOCK naming an existing path.

    drafts_sender.py ID (--approved-by NAME --approval-words "..." --decision-id DID
                         --expect-hash H --expect-thread-id TID [--expect-mentions JSON] | --approval-file F [--snapshot]) [--dry-run] [--tab TARGET] [--cdp-port N] [--ws WS]

OFF BY DEFAULT: nothing happens unless WHOSAID_DRAFTS_SEND=1 is set in the environment (checked first,
dry runs included). With it set, the send still refuses (exit 1, no input dispatched) unless ALL hold:
  - the draft is staged with its current content: state "staged" (staged hash == content hash), verified
    hash == content hash, and the verify gate passes;
  - the approval record is complete: who approved (--approved-by), their quoted words (--approval-words) and
    a decision id (--decision-id), all non-blank, or the same fields in --approval-file
    ({id, hash, threadId, words, by, decision_id}); it must cover this draft, its current content hash
    and its exact recorded Teams thread. A decision id already used for another draft is refused;
  - two or more mentions require the approved list in order; a snapshot receipt also matches the Teams app,
    destination, body and ordered attachments;
  - the draft id has no prior attempt, except one recorded as aborted before a press. An attempt
    with no recorded outcome still blocks sending;
  - the draft has a recorded Teams thread id of a real chat (19:...@thread.v2/.skype,
    19:...@unq.gbl.spaces, 48:notes): a new chat that hasn't been created yet has none, and anything that
    isn't one of those shapes (a preview or placeholder id) is refused;
  - exactly one Teams page has a compose box whose own Send button carries that thread id (the page-wide
    fallback the stager uses is not accepted), and that page is visible;
  - the compose box holds exactly the staged text (whitespace aside: the @mentions in order, then the
    draft as the stager renders it), the same links (hrefs), the same mention names in order, and one
    attachment chip per page (no extra chip, no missing one).
A receipt with a channelTarget (#317, --snapshot only) names a new channel post or a reply to one thread instead
of a chat. teams_channel_target.page_problems must then find nothing wrong: that channel is open, the one text box
is a new post, or the reply box of that thread, and one Post or Reply button names the channel. It is pressed once,
under the same rules, and the message must show up on the right thread. A kind this build has not checked on a real
page (`whosaid drafts targets`) is refused before any page is touched, reason structure_unseen.
It never opens or navigates a tab, and never dispatches a key event or inserted text: its CDP wrapper refuses every
Input.* call except the one mouse press on Send, armed once, and every call that activates a tab. When the page is
hidden and an agent opened its tab, drafts_hidden_tab.py makes it act as visible first (focus emulation, else in front
for at most 5 seconds over a connection of its own), and every check runs after that. Any other hidden page is refused.

Order under the sender's own file lock: re-read the draft, read the compose box again, hit test
the Send button, re-read the send log, append and sync an `attempt` line with the approval record
in <drafts dir>/.send-log.jsonl, save the draft, then press Send once (pressed + released). It then waits (WHOSAID_SENDER_CONFIRM seconds, default 15) for the compose
box to empty and exactly one new message to show up as yours, logs `sent` (with mid when proven) or `unconfirmed` and marks the draft sent
(history event "sent", how "send" or "send-unconfirmed", with the approval). --dry-run runs every check,
dispatches no input and writes nothing (no attempt line, the decision id stays unused).

Output: the last stdout line is JSON {ok, id, result: "sent"|"unconfirmed"|"dry-run"|"not_sent", sent, chat,
thread_id, hash, approval, mid, attempt_at}. not_sent and unconfirmed also carry retry (#291): true only when
re-staging the same draft and sending once more can work (every reason is a Retry); false means stop. Exit 0 sent or dry run passed. Exit 3 with sent=null means
delivery is uncertain and the chat needs checking; exit 3 with sent=true means the press posted two or more
copies (the error says how many) and the chat needs checking. Exit 1 is a refusal before any press, and 2 is
usage. mid is the posted message's Teams id (the n of its content-<n> element, epoch ms, as a string) when
exactly one new message of yours reads as the draft, carries one parseable id and is your last message;
otherwise null. A message of yours that already read as the draft before the press does not count.

With WHOSAID_SEND_REPORT_TAB=1 the JSON also has tab_step {way, failed} once the page's visibility was read: way is
visible, quiet, front or none (never visible, nothing pressed); failed is null, or the step that ended it (quiet, front),
or put-back (the user's tab, app or keyboard focus did not come back, whatever the send did). idle "unread" is added when
the front was taken without knowing whether the user was typing.

FAKE-CDP CONTRACT (ops this module adds; the stager's ops are documented in drafts_stager.py):
  send_targets {}        [{x, y, tid}] Send controls (SEND_GUARD) in the compose footer carrying
                         data-track-thread-id
  compose_state {}       {text: compose innerText, links: [href of links not inside a mention],
                         mentions: [mention element texts, in order], markup: [[tag, text], ...],
                         colors: [[slots, text], ...] as the stager's color_runs op (#283),
                         unexpected: [unstaged elements or styles]} or null without a compose box
  send_hit {x, y, tid}   bool, the element at x,y is (inside) a Send control in the compose footer whose
                         data-track-thread-id is tid
  own_msgs {}            [{text, mid}] your messages, oldest first (the stager's own_msgs plus mid: the n of
                         the one content-<n> element in the message, digits, else null)
  channel_page {}        the stager's op: what is open on a channel page (teams_channel_target.js_page)
  channel_hit {x, y, kind, id}  bool, a press at x,y lands on this kind's Post or Reply button in our compose box, and
                         the button names channel id
  channel_msgs {kind}    [{mid, chain, text}] messages in the pane the target posts to; text null when unreadable
Also used: visibility, footer_chip_names, title (drafts_stager.py). A hidden page adds layout, blur, has_focus,
front_state, ui_window and ui_refocus (drafts_hidden_tab.py).
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
import signal
import sys
import time
import unicodedata
import urllib.request
import uuid
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drafts  # noqa: E402
import drafts_hidden_tab as dht  # noqa: E402
import drafts_stager as ds  # noqa: E402
import teams_channel_target as tct  # noqa: E402

SWITCH = "WHOSAID_DRAFTS_SEND"
APPROVAL_WORDS = ("Use send, send it, send now, send N, send draft N, or send <exact draft ID>. "
                  "You can prefix yes or please and append to <exact staged destination>. "
                  "N is the whole label of the card, with its letter when the approval receipt has one (3b)")
# #318: an outbox card's label: its number, and from the second version on a letter (3, 3b ... 3z, 3z2, 3z3 ...)
CARD_LABEL = r"[1-9][0-9]*(?:[b-z](?:[1-9][0-9]*)?)?"
SEND_CARD = re.compile(r"send (?:draft )?([0-9]+(?:[b-z](?:[1-9][0-9]*)?)?)")
CARDS_IN_WORDS = re.compile(r"(?<!\S)" + SEND_CARD.pattern + r"(?!\S)")
LIKE_A_CARD = re.compile(r"send (?:draft )?[0-9]+[a-z]?[0-9]*(?:\s|$)")
FOLDS_TO_ASCII = re.compile("[\u017f\u212a]")  # long s and the Kelvin sign: casefold makes them s and k
QUOTES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "‛": "'", "´": "'", "`": "'",
                       "“": '"', "”": '"', "‟": '"', "„": '"'})
LOG_REPAIR = ("Stop draft senders and back up .send-log.jsonl in the drafts directory. "
              "Restore the indicated record from a backup or remove that line only if you have "
              "confirmed nothing was pressed. See the send log repair steps in the README")
REAL_THREAD = re.compile(r"^(?:19:[^\s@]+@(?:thread\.(?:v2|skype)|unq\.gbl\.spaces)|48:notes)$")
EXIT_UNCONFIRMED = 3
SNAPSHOT_FIELDS = ("app", "destination", "bodyHash", "attachments", "adapterHash", "body_file")
APPROVAL_HELP = "Pass --expect-hash and --expect-thread-id. Get both from whosaid drafts show ID --json"

_FOOT = ds._FOOTER_JS
JS_SEND_TARGETS = (_FOOT + ds._XY + f"const f=FOOT();if(!f)return [];return [...f.querySelectorAll({json.dumps(ds.SEND_GUARD)})]"
                   ".filter(b=>b.hasAttribute('data-track-thread-id'))"
                   ".map(b=>{const p=xy(b);return p?{...p,tid:b.getAttribute('data-track-thread-id')}:null}).filter(Boolean)")
JS_CHANNEL_PAGE = tct.js_page(ds.EDITOR_SEL, ds.SEND_GUARD)
MARKUP_TAGS, JS_COMPOSE_STATE = ds.MARKUP_TAGS, ds.JS_COMPOSE_STATE
# Your messages with Teams' message id: the body carries an element id content-<n>, n the post time in
# epoch ms (the id the desktop cache stores as message_id). mid is n only when exactly one content-<n> in
# the message parses (digits, a safe integer); otherwise null. Never invented.
JS_OWN_MSGS = ds._OWN + r"""return own().map(m=>{
  const els=[m,...m.querySelectorAll('[id^="content-"]')].filter(e=>/^content-/.test(e.id||''));
  const ids=els.map(e=>(/^content-(\d{1,16})$/.exec(e.id)||[])[1]);
  const ok=ids.length===1 && ids[0] && Number.isSafeInteger(Number(ids[0]));
  return {text:body(m).innerText, mid:ok?ids[0]:null};
})"""
JS_SEND_HIT = (_FOOT + f"const f=FOOT();const e=document.elementFromPoint(A.x,A.y);"
               f"const b=e&&e.closest({json.dumps(ds.SEND_GUARD)});"
               "return !!(f&&b&&f.contains(b)&&b.getAttribute('data-track-thread-id')===A.tid)")


class SendRefused(Exception):
    """retry (#291): re-staging the same draft and sending once more can work (the page, not the draft,
    refused). Default false: stop. reason: a stable tag for a refusal a caller acts on (structure_unseen)."""
    def __init__(self, msg: str, code: int = 1, retry: bool = False, reason: str | None = None):
        super().__init__(msg)
        self.code = code
        self.retry = retry
        self.reason = reason


Retry = ds.Retry  # a refusal reason a re-stage can clear


def retryable(why: list[str]) -> bool:
    return bool(why) and all(isinstance(w, Retry) for w in why)


# ---- send log ------------------------------------------------------------------------------

def log_path():
    return drafts.root() / ".send-log.jsonl"


@contextmanager
def sender_lock():
    # This inode is kept across runs. The kernel releases the lock when the sender exits even if
    # the wrapper has died and another wrapper can reclaim its separate outbox lock.
    with (drafts.root() / ".send.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SendRefused("another draft sender is still running", retry=True) from exc
        yield


def log_prefix(text: str, decoder: json.JSONDecoder, *, approval=True) -> dict:
    """Recover only complete JSON fields before a torn record's first parse error."""
    remaining = text.lstrip().removeprefix("{").lstrip()
    fields = {}
    while remaining.startswith('"'):
        key = None
        try:
            key, end = decoder.raw_decode(remaining)
            if key in fields:
                return {}
            remaining = remaining[end:].lstrip()
            if not remaining.startswith(":"):
                break
            remaining = remaining[1:].lstrip()
            value, end = decoder.raw_decode(remaining)
        except ValueError:
            if approval and key == "approval" and remaining.startswith("{"):
                fields[key] = log_prefix(remaining, decoder, approval=False)
            break
        fields[key] = value
        remaining = remaining[end:].lstrip()
        if not remaining.startswith(","):
            break
        remaining = remaining[1:].lstrip()
    return fields


def log_identity(row: dict) -> tuple[str, str]:
    draft_id = row.get("id")
    approval = row.get("approval")
    decision = row.get("decision_id")
    legacy = approval.get("decision_id") if isinstance(approval, dict) else None
    decision, legacy = (v.strip() if isinstance(v, str) else "" for v in (decision, legacy))
    if decision and legacy and decision != legacy:
        return "", ""
    return draft_id if isinstance(draft_id, str) else "", decision or legacy


def unique_log_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate send log field")
    return fields


def invalid_log_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value}")


def torn_log_record(text: str, error: json.JSONDecodeError, decoder: json.JSONDecoder) -> dict:
    """Scope only a terminal cut in one record. A glued record can start inside a value."""
    if not text.startswith("{"):
        return {}
    if error.pos != len(text):
        if error.msg != "Unterminated string starting at":
            return {}
        try:
            decoder.decode(text[error.pos:] + '"')
        except ValueError:
            return {}
    # Even a syntactically valid nested object could be a whole record appended after a colon.
    # An incomplete nested object also leaves its identity indeterminate.
    for match in re.finditer(r"\{", text[1:]):
        try:
            nested, _ = decoder.raw_decode(text, match.start() + 1)
        except (ValueError, RecursionError):
            return {}
        if "event" in nested or "approval" in nested:
            return {}
    row = log_prefix(text, decoder)
    return row if all(log_identity(row)) else {}


def read_log() -> list[dict]:
    try:
        raw = log_path().read_bytes()
    except FileNotFoundError:
        return []
    try:
        lines = raw.decode("utf-8").removeprefix("\ufeff").split("\n")
    except UnicodeDecodeError as exc:
        line = raw.count(b"\n", 0, exc.start) + 1
        raise SendRefused(f"Invalid UTF-8 in the send log on line {line}. {LOG_REPAIR}") from exc
    decoder = json.JSONDecoder(object_pairs_hook=unique_log_fields, parse_constant=invalid_log_constant)
    out = []
    for number, line in enumerate(lines, 1):
        text = line.strip(" \t\r")
        if not text or not line.removesuffix("\r").strip("\x00"):
            continue
        try:
            row = decoder.decode(text)
        except json.JSONDecodeError as exc:
            row = {**torn_log_record(text, exc, decoder), "_damaged_line": number}
        except (ValueError, RecursionError):
            row = {"_damaged_line": number}
        if not isinstance(row, dict):
            row = {"_damaged_line": number}
        out.append({**row, "_line": number})
    return out


def log_refusals(draft_id: str, decision_id: str, log: list[dict]) -> list[str]:
    why = []
    aborted = {(r.get("id"), r["attempt_id"]) for r in log
               if r.get("event") == "aborted" and "_damaged_line" not in r
               and "approval" not in r
               and isinstance(r.get("id"), str) and isinstance(r.get("attempt_id"), str)}
    for row in log:
        event = row.get("event")
        logged_id, used = log_identity(row)
        damaged = row.get("_damaged_line")
        spliced = event != "attempt" and "approval" in row
        if damaged or spliced or event not in ("attempt", "sent", "unconfirmed", "aborted"):
            if spliced or not damaged or not (logged_id and used) or logged_id == draft_id or used == decision_id:
                why.append(f"the send log contains an unreadable or incomplete attempt on line {row['_line']}. "
                           f"{LOG_REPAIR}")
            continue
        if event != "attempt":
            continue
        if not (logged_id and used):
            why.append(f"the send log contains an unreadable or incomplete attempt on line {row['_line']}. "
                       f"{LOG_REPAIR}")
            continue
        if logged_id == draft_id:
            token = row.get("attempt_id")
            if isinstance(token, str) and (logged_id, token) in aborted:
                continue
            outcomes = [r["event"] for r in log if r.get("id") == draft_id
                        and "_damaged_line" not in r and "approval" not in r
                        and r.get("event") in ("sent", "unconfirmed")]
            outcome = outcomes[-1] if outcomes else "never logged; check the chat"
            repair = (f". For a confirmed pre-press write failure, use line {row['_line']}. {LOG_REPAIR}"
                      if not outcomes else "")
            why.append(f"draft {draft_id} already had a send attempt at {row.get('at')} "
                       f"(outcome: {outcome}); a draft is sent at most once{repair}")
        elif used == decision_id:
            why.append(f"decision id {decision_id!r} already approved the send of draft {logged_id}; "
                       "one decision, one draft")
    return why


def append_log(rec: dict) -> None:
    """Write a distinct JSON line and sync it before dispatch. The caller holds the sender lock."""
    fd = os.open(log_path(), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a+b") as f:
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write((json.dumps(rec) + "\n").encode())
        f.flush()
        os.fsync(f.fileno())


# ---- checks that need no browser ----------------------------------------------------------

def receipt_card(rec: dict) -> dict:
    """The number and label of the card an approval receipt is for, as far as it has them."""
    return {k: rec[k] for k in ("number", "label") if k in rec}


def _read_approval(a) -> dict:
    """The approval record from the flags or --approval-file. Blank fields are refused later."""
    if a.approval_file:
        if any(v is not None for v in (a.approved_by, a.approval_words, a.decision_id,
                                       a.expect_hash, a.expect_thread_id, a.expect_mentions)):
            raise SendRefused("pass --approval-file or the approval flags", 2)
        try:
            rec = json.loads(Path(a.approval_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SendRefused(f"can't read the approval file {a.approval_file}: {exc}", 2)
        if not isinstance(rec, dict):
            raise SendRefused("the approval file must hold one JSON object", 2)
        if rec.get("channelTarget") is not None:  # only read_snapshot checks one; never drop it and send to the chat
            raise SendRefused("the approval names a channelTarget, which only goes with --snapshot", 2)
        appr = {k: rec.get(k) for k in ("by", "words", "decision_id", "hash", "id", "threadId")}
        appr["file"] = os.path.abspath(a.approval_file)
        a.card = receipt_card(rec)  # checked in preflight, not echoed
        if "mentions" in rec:
            appr["mentions"] = rec["mentions"]
        if any(k in rec for k in SNAPSHOT_FIELDS):
            attachments = rec.get("attachments")
            if isinstance(attachments, list) and all(isinstance(x, dict) for x in attachments):
                attachments = [{k: x.get(k) for k in ("name", "hash")} for x in attachments]
            appr.update(app=rec.get("app"), destination=rec.get("destination"),
                        bodyHash=rec.get("bodyHash"), attachments=attachments)
            if "adapterHash" in rec and rec["adapterHash"] != appr["hash"]:
                raise SendRefused("the approval's adapter hash differs from its content hash. Get fresh approval")
        return appr
    appr = {"by": a.approved_by, "words": a.approval_words, "decision_id": a.decision_id,
            "hash": a.expect_hash, "id": a.id, "threadId": a.expect_thread_id}
    if a.expect_mentions is not None:
        try:
            appr["mentions"] = json.loads(a.expect_mentions)
        except ValueError as exc:
            raise SendRefused("--expect-mentions needs a JSON array of names", 2) from exc
    return appr


def approval_from(a) -> dict:
    appr = _read_approval(a)
    if isinstance(appr["decision_id"], str):
        appr["decision_id"] = appr["decision_id"].strip()
    return appr


def approval_mismatches(m: dict, appr: dict, h: str | None) -> list[str]:
    why = []
    if appr.get("id") != m["id"]:
        why.append(f"the approval is for draft {appr.get('id')}, not {m['id']}")
    tid = appr.get("threadId")
    if not isinstance(tid, str) or not REAL_THREAD.fullmatch(tid):
        why.append(f"the approval needs the exact Teams thread id. {APPROVAL_HELP}")
    elif tid != m.get("thread_id"):
        why.append("the draft's Teams thread changed after approval")
    approved_hash = appr.get("hash")
    if not isinstance(approved_hash, str) or not approved_hash.strip():
        why.append(f"the approval needs the exact content hash. {APPROVAL_HELP}")
    elif approved_hash != h:
        why.append("the content changed after approval: the approval is void")
    mentions = m.get("mentions") or []
    if ("mentions" in appr and appr["mentions"] != mentions
            or "mentions" not in appr and len(mentions) > 1):
        why.append("the approval must match the exact mention order. Use --expect-mentions or the receipt's "
                   "mentions from whosaid drafts show ID --json")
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


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value.translate(QUOTES)).casefold().split())


def approval_core(words: str, m: dict) -> str | None:
    """The words normalized, without one leading yes or please and the trailing destination. None for a question."""
    words = normalize(words)
    if words.endswith("?"):
        return None
    suffix = " to " + normalize(m["to"])
    words = words.removesuffix(suffix)
    for prefix in ("yes ", "please "):
        if words.startswith(prefix):
            words = words.removeprefix(prefix)
            break
    return words


def same_card(named: str, label: str) -> bool:
    return named == label or named.isdigit() and (named.lstrip("0") or "0") == label


def words_refusal(words: object, m: dict, card: dict | None = None) -> str | None:
    """Why the words don't approve this send, else None. card: the approval receipt's number and label, as far as it
    has them. The words name one whole label and it must be the card's whole label (#318): 186, 186b and 186c are
    three versions of one draft's text. With no card (the approval flags) there is nothing to compare: a plain
    number passes and a letter is refused."""
    card, label = card or {}, None
    if card:
        number = card.get("number")
        if type(number) is not int:
            return "the receipt's number is missing or not an integer"
        label = card.get("label", str(number))
        if "label" in card and not (isinstance(label, str) and re.fullmatch(CARD_LABEL, label)
                                    and re.match(r"[0-9]+", label)[0] == str(number)):
            return f"the receipt's label {label!r} is not a label of its card number {number}"
    core = approval_core(words, m) if isinstance(words, str) else None
    by_id = core == "send " + normalize(m["id"])
    named = SEND_CARD.fullmatch(core or "")
    if named and not named[1].isdigit() and FOLDS_TO_ASCII.search(words):
        pass
    elif not named:
        # with a card, an id that starts like a label ("187 b") is not told apart from one, so it approves nothing
        if by_id and not (card and LIKE_A_CARD.match(core)) or core in ("send", "send it", "send now"):
            # the id or the destination can hold a "send 187" of its own: any card in the words must be this one
            for other in CARDS_IN_WORDS.findall(normalize(words)) if card else ():
                if not same_card(other, label):
                    return f"the words say send {other}, but the receipt's card is {label}"
            return None
    elif label is None:
        if by_id or named[1].isdigit():
            return None
    elif same_card(named[1], label):
        return None
    else:
        return f"the words say send {named[1]}, but the receipt's card is {label}"
    return f"the approver's words are not a plain approval. {APPROVAL_WORDS}"


def preflight(draft_id: str, appr: dict, ws, log: list[dict], card: dict | None = None) -> tuple[dict, list[str]]:
    """Everything that can be refused before touching a browser. Returns (draft, refusals). card: words_refusal."""
    m = drafts.load(draft_id)
    why: list[str] = []
    for k, label in (("by", "who approved (--approved-by)"), ("words", "the approver's words (--approval-words)"),
                     ("decision_id", "a decision id (--decision-id)")):
        v = appr.get(k)
        if not isinstance(v, str) or not v.strip():
            why.append(f"the approval record needs {label}, non-blank")
    refused = words_refusal(appr.get("words"), m, card)
    if refused:
        why.append(refused)
    st = drafts.state(m)
    h = drafts.content_hash(m) if m.get("status") in drafts.OPEN else None
    if st != "staged":
        reason = f"the draft is {st!r}, not 'staged' with its current content (stage it again, then send)"
        why.append(Retry(reason) if st.startswith("verified") else reason)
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
    elif no := tct.chat_id_refusal(tid):  # once: an old-style id reads the cache each time
        why.append(no)
    elif not REAL_THREAD.match(tid):
        why.append(f"the recorded thread id {tid!r} is not a real chat id (19:...@thread.v2, 19:...@unq.gbl.spaces, "
                   "48:notes); a preview id is refused")
    why.extend(log_refusals(draft_id, appr["decision_id"], log))
    if m.get("status") == "sent":
        why.append("the draft is already sent")
    return m, why


# ---- a fleet outbox snapshot receipt (--snapshot) ------------------------------------------

SNAPSHOT_TEXT = ("id", "hash", "bodyHash", "words", "by", "decision_id", "approval", "version", "app",
                 "destination", "threadId", "body_file")


def _sha_file(path: object) -> str | None:
    try:
        return hashlib.sha256(Path(str(path)).read_bytes()).hexdigest() if isinstance(path, str) and path else None
    except OSError:
        return None


def read_snapshot(draft_id: str, path: str) -> dict:
    """The fleet outbox snapshot receipt at path, checked against the snapshot files it names. Nothing in
    whosaid's draft store is read. Raises SendRefused (exit 1) on any field, hash or file that does not hold."""
    def refuse(msg: str):
        raise SendRefused(f"{msg}. Get fresh approval for this draft and chat")
    try:
        rec = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SendRefused(f"can't read the snapshot receipt {path}: {exc}")
    if not isinstance(rec, dict):
        raise SendRefused("the snapshot receipt must hold one JSON object")
    try:
        channel = tct.parse(rec)
    except tct.TargetError as exc:
        refuse(f"the snapshot receipt: {exc}")
    members = None if channel else snapshot_members(rec, refuse)
    for k in SNAPSHOT_TEXT:
        if (members or channel) and k == "threadId":
            continue  # #315: a chat made by this send has no thread yet; a channel is named by its channelTarget
        if not isinstance(rec.get(k), str) or not rec[k].strip():
            refuse(f"the snapshot receipt has no {k}")
    if type(rec.get("number")) is not int:
        refuse("the snapshot receipt has no number")
    if rec["id"] != draft_id:
        refuse(f"the snapshot receipt is for {rec['id']}, not {draft_id}")
    if rec["app"] != "teams":
        refuse("the snapshot receipt must specify the Teams app")
    no = None if members or channel else tct.chat_id_refusal(rec["threadId"])
    if no:
        refuse(f"the snapshot receipt: {no}")
    if not members and not channel and not REAL_THREAD.fullmatch(rec["threadId"]):
        refuse(f"the snapshot receipt's thread is not a real Teams chat id. {APPROVAL_HELP}")
    refused = words_refusal(rec["words"], {"to": rec["destination"], "id": draft_id}, receipt_card(rec))
    if refused:
        refuse(refused)
    if "adapterHash" in rec and rec["adapterHash"] != rec["hash"]:
        refuse("the approval's adapter hash differs from its content hash")
    mentions = rec.get("mentions", [])
    if not isinstance(mentions, list) or not all(isinstance(x, str) and x.strip() for x in mentions):
        refuse("the snapshot receipt's mentions must be a list of names")
    try:
        raw = Path(rec["body_file"]).read_bytes()
        body = raw.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise SendRefused(f"can't read the snapshot body: {exc}")
    digest = hashlib.sha256(raw).hexdigest()
    if not digest == rec["bodyHash"] == rec["hash"]:
        refuse("the content changed after approval: the snapshot body, bodyHash and hash differ")
    atts = rec.get("attachments", [])
    if not isinstance(atts, list) or not all(isinstance(x, dict) for x in atts):
        refuse("the snapshot receipt's attachments must be a list")
    for x in atts:
        name = x.get("name")
        if not isinstance(name, str) or not name.strip() or os.path.basename(name) != name:
            refuse("a snapshot attachment has no plain file name")
        if not isinstance(x.get("hash"), str) or _sha_file(x.get("path")) != x["hash"]:
            refuse(f"the content changed after approval: attachment {name} does not match its approved hash")
    return {"rec": rec, "file": os.path.abspath(path), "body": body, "mentions": list(mentions),
            "attachments": [{"name": x["name"], "hash": x["hash"]} for x in atts],
            "names": [x["name"] for x in atts], "members": members, "channel": channel}


def snapshot_members(rec: dict, refuse) -> list[str] | None:
    """#315: the members of a chat this send makes (a receipt with members and threadId null or absent), else
    None. Members are single-line names, each once (case aside). A receipt with a threadId is a send into that
    chat whatever its members say: the kit keeps a draft's members once it has found their chat (chatFound), so
    members and a thread is the ordinary existing-chat send, checked and echoed as one. The approval words are
    checked the same way either way."""
    if rec.get("members") is None or rec.get("threadId") is not None:
        return None
    mem = rec["members"]
    if not isinstance(mem, list) or not mem or not all(
            isinstance(x, str) and x.strip() and "\n" not in x and "\r" not in x for x in mem):
        refuse("the snapshot receipt's members must be a non-empty list of names")
    if len({" ".join(x.split()).casefold() for x in mem}) != len(mem):
        refuse("the snapshot receipt's members name someone twice")
    return [" ".join(x.split()) for x in mem]


def snapshot_card(rec: dict) -> dict:
    """The outbox's approval and card, for the send log. In the draft too, so the recheck compares them."""
    return {k: rec[k] for k in ("approval", "number", "version", "label") if k in rec}


def snapshot_draft(snap: dict) -> dict:
    """The draft the sender works on, built from the snapshot only. The attachments' hashes are in it for the recheck."""
    rec, channel = snap["rec"], snap["channel"]
    return {"id": rec["id"], "to": rec["destination"],
            "thread_id": channel["channelId"] if channel else rec.get("threadId"), "mentions": snap["mentions"],
            "pages": snap["names"], "attachments": snap["attachments"], "snapshot": snapshot_card(rec),
            **({"members": snap["members"]} if snap["members"] else {}),
            **({"channelTarget": channel} if channel else {})}


def snapshot_approval(snap: dict) -> dict:
    """The approval echo: the shape a native whosaid receipt carries (see the README's snapshot contract)."""
    rec = snap["rec"]
    appr = {k: rec[k] for k in ("id", "hash", "by", "words", "decision_id")}
    appr.update(decision_id=appr["decision_id"].strip(), file=snap["file"])
    if "mentions" in rec or snap["channel"]:  # the chat binding is echoed whole or not at all
        appr.update(threadId=rec.get("threadId"), app=rec["app"], destination=rec["destination"],
                    bodyHash=rec["bodyHash"], mentions=snap["mentions"], attachments=snap["attachments"])
        if snap["members"]:  # #315: who the new chat is made with is part of the binding
            appr["members"] = snap["members"]
        if snap["channel"]:
            appr["channelTarget"] = snap["channel"]
    return appr


def snapshot_preflight(draft_id: str, snap: dict, log: list[dict]) -> list[str]:
    why = []
    try:
        drafts.load(draft_id)
    except (drafts.DraftsError, OSError, ValueError):
        pass
    else:
        why.append(f"{draft_id} is also a whosaid draft: send it without --snapshot, or use a new id")
    why.extend(log_refusals(draft_id, snap["rec"]["decision_id"].strip(), log))
    return why


def recheck_snapshot(m: dict, appr: dict, want: dict) -> dict:
    """At dispatch: the receipt and its files must still be what was approved."""
    snap = read_snapshot(m["id"], appr["file"])
    if (snapshot_approval(snap) != {k: v for k, v in appr.items() if k != "session"}
            or snapshot_draft(snap) != m or snap["body"] != want["markdown"]):
        raise SendRefused("the snapshot changed during send. Get fresh approval for this draft and chat")
    return m


# ---- what the compose box must hold -------------------------------------------------------

# the compose box as compared: read-only, shared with the stager (drafts_stager, #302)
_html_text, INVISIBLE, squash, mention_name = ds._html_text, ds.INVISIBLE, ds.squash, ds.mention_name
ComposeMarkup, _short_hash, compare = ds.ComposeMarkup, ds._short_hash, ds.compare


def expected(m: dict, appr: dict) -> dict:
    """What the stager put in the box: the mentions (in order), then the rendered draft."""
    mentions = list(m.get("mentions") or [])
    md = appr["body"] if m.get("snapshot") else drafts._draft_text(m)
    pages = list(m.get("pages") or [])
    if "app" in appr and not m.get("snapshot"):
        attachments = [{"name": Path(path).name, "hash": hashlib.sha256(Path(path).read_bytes()).hexdigest()}
                       for path in pages]
        if (hashlib.sha256(md.encode("utf-8")).hexdigest() != appr["bodyHash"]
                or attachments != appr["attachments"]):
            raise SendRefused("the draft body or attachments differ from the approval receipt. "
                              "Get fresh approval for this draft and chat")
    return {**ds.compose_want(md, mentions), "pages": pages, "markdown": md}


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

    async def press(self, x: float, y: float, then: list | None = None) -> None:
        """The one press. then: commands ((method, params, session)) sent in the same burst, right behind it; how they
        end never changes the press. None: the release waits for the press to answer."""
        if self.presses:
            raise ds.StagerError("refusing a second press", 1)
        self.presses += 1
        self.armed = 2
        mouse = [self.s("Input.dispatchMouseEvent", {"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1})
                 for typ in ("mousePressed", "mouseReleased")]
        if then is None:
            try:
                for one in mouse:
                    await one
            finally:
                mouse[1].close()  # never awaited when the press itself failed
        else:
            burst = [asyncio.ensure_future(x) for x in mouse + [self.send(*t) for t in then]]
            for t in burst:
                t.add_done_callback(lambda t: t.cancelled() or t.exception())
            await asyncio.gather(*burst[:2])
            await asyncio.wait(burst, timeout=0.5)
        self.armed = 0


async def _eval_in(c: SenderCDP, sid: str, expr: str):
    r = await c.send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True}, sid)
    if r.get("exceptionDetails"):
        raise ds.StagerError("script error reading the page")
    return (r.get("result") or {}).get("value")


async def find_chat_page(c: SenderCDP, tid: str, want_tab: str | None, port: int | None = None) -> tuple[str, str, dict]:
    """The one Teams page whose compose footer has a Send control carrying tid. Never opens a tab.
    Q849: a --tab that is not on this port, or is on it but is not a Teams page, says which, with the port."""
    tabs = (await c.send("Target.getTargets")).get("targetInfos", [])
    pages = [t for t in tabs if t.get("type") == "page" and ds.IS_TEAMS.search(t.get("url", ""))]
    if want_tab:
        t, why = ds.tab_problem(tabs, want_tab, port)
        if why:
            raise SendRefused(why)
        pages = [t]
    if not pages:
        raise SendRefused("no Teams page is open on this DevTools port; stage the draft first", retry=True)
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
                          f"({seen}); open it (whosaid drafts stage) and send again", retry=True)
    return hits[0]


ALREADY = {"yes": "a message with this text is already there: check the channel",
           "unseen": "it can't be seen here whether the text was already posted: check the channel",
           "elsewhere": "it can't be seen here whether the text was already posted: check the channel",
           "no": "stage it (whosaid drafts stage-file) and send again"}


async def channel_already(read, target: dict, same) -> str:
    """teams_channel_target.already() for one page. read evaluates an expression there."""
    try:
        facts = await read(ds.op("channel_page", JS_CHANNEL_PAGE))
        msgs = await read(ds.op("channel_msgs", tct.JS_MESSAGES, kind=target["kind"]))
    except ds.StagerError:
        return "unseen"
    return tct.already(facts, msgs, target, same)


async def find_channel_page(c: SenderCDP, target: dict, same, want_tab: str | None,
                            port: int | None = None) -> tuple[str, str, dict]:
    """#317: the one Teams page proven to show this channelTarget's compose box (teams_channel_target's
    page_problems is empty), and its one Post or Reply button. Never opens a tab, a channel or a thread.
    When none is, a retry is offered only if a page shows the channel or thread and no page has this text in it or a
    message of the user's that can't be read: posting by
    hand can close the compose box, and staging again would then post it twice."""
    tabs = (await c.send("Target.getTargets")).get("targetInfos", [])
    pages = [t for t in tabs if t.get("type") == "page" and ds.IS_TEAMS.search(t.get("url", ""))]
    if want_tab:
        t, why = ds.tab_problem(tabs, want_tab, port)
        if why:
            raise SendRefused(why)
        pages = [t]
    if not pages:
        raise SendRefused(f"no Teams page is open on this DevTools port; {ALREADY['unseen']}")
    hits, last, found = [], [], set()
    for t in pages:
        sid = (await c.send("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True}))["sessionId"]
        try:
            facts = await _eval_in(c, sid, ds.op("channel_page", JS_CHANNEL_PAGE))
        except ds.StagerError:
            facts = None
        found.add(await channel_already(lambda js: _eval_in(c, sid, js), target, same))
        last = tct.page_problems(facts, target)
        if not last:
            hits.append((t["targetId"], sid, facts["press"][0]))
            continue
        try:
            await c.send("Target.detachFromTarget", {"sessionId": sid})
        except ds.StagerError:
            pass
    if len(hits) != 1:
        seen = f"{len(hits)} pages" if hits else "; ".join(last) if len(pages) == 1 else "none"
        state = next(x for x in ("yes", "unseen", "no", "elsewhere") if x in found)
        raise SendRefused(f"{tct.destination(target)} is not proven to be open for this draft on exactly one Teams page "
                          f"({seen}); {ALREADY[state]}", retry=state == "no")
    return hits[0]


async def channel_messages(c: SenderCDP, target: dict) -> list[dict]:
    return await c.ev(ds.op("channel_msgs", tct.JS_MESSAGES, kind=target["kind"])) or []


async def to_field_in(c: SenderCDP, sid: str) -> dict:
    """The To field of the page in session sid, read the way the stager reads it (drafts_stager.read_to)."""
    f = await _eval_in(c, sid, ds.op("to_field", ds.JS_TO_FIELD)) or {}
    f = f if isinstance(f, dict) else {}
    n = ds.TO_COUNT_RE.search(f"{f.get('text', '')} {f.get('aria', '')}")
    f["count"] = int(n.group(1)) if n else None
    return f


async def find_new_chat_page(c: SenderCDP, members: list[str], want_tab: str | None,
                             port: int | None = None) -> tuple[str, str, dict]:
    """#315: the one Teams page showing a new chat (New message) to exactly MEMBERS: one Send control carrying a
    19:preview- id, and a To field that holds exactly these people (drafts_stager.to_holds_exactly). A page whose
    To field holds them but whose Send control carries a real thread id is the chat they already have: refused,
    since the approval is for a new chat. Never opens a tab."""
    tabs = (await c.send("Target.getTargets")).get("targetInfos", [])
    pages = [t for t in tabs if t.get("type") == "page" and ds.IS_TEAMS.search(t.get("url", ""))]
    if want_tab:
        t, why = ds.tab_problem(tabs, want_tab, port)
        if why:
            raise SendRefused(why)
        pages = [t]
    if not pages:
        raise SendRefused("no Teams page is open on this DevTools port; stage the draft first", retry=True)
    hits, who = [], ", ".join(members)
    for t in pages:
        sid = (await c.send("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True}))["sessionId"]
        try:
            btns = await _eval_in(c, sid, ds.op("send_targets", JS_SEND_TARGETS)) or []
            to = await to_field_in(c, sid) if btns else {}
        except ds.StagerError:
            btns, to = [], {}
        theirs = bool(btns) and ds.to_holds_exactly(to, members)
        previews = [b for b in btns if ds.is_preview(b.get("tid"))]
        if theirs and len(btns) == 1 and not previews:
            raise SendRefused(f"{who} already have a chat (thread {btns[0].get('tid')}), and this approval is for a new "
                              "one. Get approval for that chat by its thread id")
        if theirs and len(btns) == len(previews) == 1:
            hits.append((t["targetId"], sid, previews[0]))
            continue
        try:
            await c.send("Target.detachFromTarget", {"sessionId": sid})
        except ds.StagerError:
            pass
        if previews and len(btns) > 1:
            raise SendRefused(f"the compose box on page {t['targetId']} has {len(btns)} send controls; refusing")
    if len(hits) != 1:
        seen = "none" if not hits else f"{len(hits)} pages"
        raise SendRefused(f"a new chat to exactly {who} is not open on exactly one Teams page ({seen}); stage it "
                          "(whosaid drafts stage-file) and send again", retry=True)
    return hits[0]


async def created_chat(c: SenderCDP, members: list[str], preview: str) -> str | None:
    """#315: after the press, the real thread id the new chat got: the open chat's id once two reads agree, a real
    chat id (REAL_THREAD), never the preview, and for two or more members never a 1:1. None when none shows in
    the confirm window (WHOSAID_SENDER_CONFIRM)."""
    try:
        secs = float(os.environ.get("WHOSAID_SENDER_CONFIRM") or 15)
    except ValueError:
        secs = 15.0
    end, last = time.monotonic() + secs, None
    while True:
        got = await ds.open_thread_id(c)
        ok = (isinstance(got, str) and REAL_THREAD.fullmatch(got) and got != preview and not ds.is_preview(got)
              and not (len(members) >= 2 and ds.is_one_on_one(got)))
        if ok and got == last:
            return got
        last = got if ok else None
        if time.monotonic() >= end:
            return None
        await ds.nap(0.25)


async def run(a, m: dict, want: dict, appr: dict, attempt: dict) -> dict:
    snapshot = bool(m.get("snapshot"))
    members = m.get("members") if snapshot else None  # #315: a chat this send makes
    tid, h = m["thread_id"] if snapshot else appr["threadId"], appr["hash"]
    channel = m.get("channelTarget") if snapshot else None  # #317: a channel post or a reply to one thread
    recheck = recheck_snapshot if snapshot else check_current_draft
    recheck(m, appr, want)
    # Q849: where Send is pressed (the Teams app or a browser page) goes on the sent log row and the draft's
    # history, never on stdout: the receipt's key set is a contract (tafk's whosaid_confirmed wants it exact)
    a.press_surface = "app" if ds.resolve_port(a) else "browser"
    a.press_port = a.cdp_port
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
        tab = None  # the hidden tab's steps; None for a page that was visible

        def same(text: str) -> bool:
            return drafts.same_message(want["markdown"], text)

        async def find_page(only: str | None) -> tuple[str, str, dict]:
            if members:
                return await find_new_chat_page(c, members, only, a.cdp_port)
            if channel:
                return await find_channel_page(c, channel, same, only, a.cdp_port)
            return await find_chat_page(c, tid, only, a.cdp_port)

        attachment_counts = Counter(os.path.basename(path) for path in want["pages"])
        compose_state = ds.op("compose_state", ds.compose_state_js(channel),
                              attachmentCounts=list(attachment_counts.items()))

        async def diff() -> list[str]:
            box = await c.ev(compose_state)
            chips = await c.ev(ds.op("footer_chip_names", ds.JS_FOOTER_CHIP_NAMES))
            return compare(want, box, chips)

        async def stayed_hidden(exc: dht.StepFailed) -> SendRefused:
            return SendRefused(f"the Teams tab stayed hidden (failed step: {exc.step}): {exc.why}"[:199],
                               retry=tab.took or await unsent())  # once in front, it is looked at after the give-back

        async def not_there() -> bool:
            if channel:
                return await channel_already(c.ev, channel, same) == "no"
            seen = await own_matches(c, want["markdown"])
            return not (seen["ids"] or seen["no_id"])

        async def unsent(same_box: bool = True) -> bool:
            """For a hidden tab: the draft did not go out by hand meanwhile, so staging and sending it again can't post
            it twice (#291). same_box: the target must still be open with the draft in its box, since a message sent a
            moment ago may not show yet but has left the box. Unreadable is a no."""
            try:
                async with asyncio.timeout(4):
                    if same_box or tab.took:
                        await find_page(target)
                        if await diff():
                            return False
                    return await not_there()
            except Exception:  # noqa: BLE001
                return False

        async def write(fn, *args) -> bool:
            """A disk write. With the tab in front it runs in a thread, so a slow disk can't hold up the give-back.
            True when the send was told to stop meanwhile; the write is finished either way."""
            if tab:
                return await dht.finished(asyncio.to_thread(fn, *args))
            fn(*args)
            return False

        async def read(fn, *args):
            """A read from disk, off the loop for the same reason."""
            return await asyncio.to_thread(fn, *args) if tab else fn(*args)

        try:
            target, c.session, btn = await find_page(a.tab)
            seen = await c.ev(ds.op("visibility", ds.JS_VISIBILITY)) == "visible"
            a.tab_step = {"way": "visible" if seen else "none", "failed": None}
            if not seen:
                tab = dht.HiddenTab(c, target, ws_url, a.tab_step, drafts.root() / ".front.lock")
                try:
                    await tab.open(a.dry_run)
                except dht.StepFailed as exc:
                    raise await stayed_hidden(exc) from exc
                # the page may have been laid out again: the same page, its button read anew
                try:
                    target, c.session, btn = await find_page(target)
                except SendRefused as exc:
                    # someone is using the tab, and may have sent the draft before leaving the chat
                    raise SendRefused("the Teams tab changed while it woke up: its chat is not open there, ready to send. "
                                      "Look in the chat first, the draft may have been sent by hand",
                                      reason=exc.reason) from exc
            press_tid = btn["id"] if channel else btn["tid"]  # the Send control's own id: the chat's, or a new chat's 19:preview- id

            async def aimed() -> None:
                """Refuse unless Send for the approved target is what is under the pointer."""
                if channel:  # the whole proof again, then what is under the pointer
                    now = await c.ev(ds.op("channel_page", JS_CHANNEL_PAGE))
                    why = tct.page_problems(now, channel)
                    if not why and now["press"] != [btn]:
                        why = ["the button moved"]
                    if why or not await c.ev(ds.op("channel_hit", tct.JS_PRESS_HIT, x=btn["x"], y=btn["y"],
                                                   kind=channel["kind"], id=press_tid)):
                        raise SendRefused("the page no longer shows the approved channel target, or its button is covered ("
                                          + ("; ".join(why) or "another element is under the pointer")
                                          + "). Check the channel and get fresh approval")
                elif not await c.ev(ds.op("send_hit", JS_SEND_HIT, x=btn["x"], y=btn["y"], tid=press_tid)):
                    raise SendRefused("the Send control no longer matches the approved chat or is covered. "
                                      "Check the chat and get fresh approval")
                if members and not ds.to_holds_exactly(await to_field_in(c, c.session), members):
                    raise SendRefused("the new chat's To field no longer holds exactly the approved members. "
                                      "Check the chat and get fresh approval")

            async def refusal_retry(why: list[str]) -> bool:
                # A box that differs because the draft already went out (sent by hand) is never a retry:
                # a re-stage and send would post it twice (#291)
                return retryable(why) and await (unsent(same_box=False) if tab else not_there())

            why = await diff()
            if why:
                raise SendRefused("the compose box is not the staged draft: " + "; ".join(why),
                                  retry=await refusal_retry(why))
            # Your messages that already read as this draft, before the attempt line: a stale copy is not the send.
            before = await channel_messages(c, channel) if channel else await own_matches(c, want["markdown"])
            title = await c.ev(ds.op("title", "return document.title"))
            base = {"id": m["id"], "chat": m["to"], "thread_id": tid, "hash": h, "target": target, "title": title,
                    **({"channelTarget": channel} if channel else {})}
            m = await read(recheck, m, appr, want)
            rec = {"event": "attempt", "id": m["id"], "decision_id": appr["decision_id"],
                   "attempt_id": uuid.uuid4().hex, "at": drafts.now(), "pid": os.getpid(), "chat": m["to"],
                   "thread_id": tid, "hash": h, "approval": appr, **({"members": members} if members else {}),
                   **({"channelTarget": channel} if channel else {})}
            if snapshot:
                rec["snapshot"] = a.snapshot_meta
            else:
                drafts._event(m, "send-attempt", approval=appr, hash=h)
            # Keep the final page checks adjacent to dispatch. All draft reads and hashing are above.
            # Recheck the attempts after the page checks, immediately before writing one.
            why = await diff()
            if why:
                raise SendRefused("the compose box changed: " + "; ".join(why), retry=await refusal_retry(why))
            if tab:
                try:
                    tab.in_time()  # given back already: say so, not that the page changed
                except dht.StepFailed as exc:
                    raise await stayed_hidden(exc) from exc
            await aimed()
            why = log_refusals(m["id"], appr["decision_id"], await read(read_log))
            if why:
                raise SendRefused("; ".join(why))
            if a.dry_run:
                return {**base, "ok": True, "result": "dry-run", "sent": False, "would_press": btn}
            if tab:
                try:
                    await tab.ready()
                except dht.StepFailed as exc:
                    raise await stayed_hidden(exc) from exc
                why = await diff()  # once more: keys typed since the page became visible must not be in the box
                if why:
                    raise SendRefused("the compose box changed: " + "; ".join(why), retry=await refusal_retry(why))
                await aimed()  # the last thing read from the page: the same chat, and its button still there
                tab.aimed_at = time.monotonic()
            stopped = False
            try:
                stopped = await write(append_log, rec)
            except OSError as exc:
                raise SendRefused(f"Could not write the send attempt. Nothing was pressed. {LOG_REPAIR}: {exc}") from exc
            try:
                if not snapshot:
                    stopped = await write(drafts.save, m) or stopped
                check_signalled()  # a signal in the sync steps above only recorded itself: stop before the press
                if stopped:  # cancelled without a signal recorded here
                    raise drafts.SendInterrupted("Interrupted")
                if tab:
                    tab.in_time()
            except (OSError, drafts.SendInterrupted, dht.StepFailed) as exc:
                late = isinstance(exc, dht.StepFailed)
                try:
                    await write(append_log, {
                        "event": "aborted", "id": m["id"], "attempt_id": rec["attempt_id"], "at": drafts.now(),
                        "reason": "out of time before press" if late else "draft save failed before press"})
                except OSError as log_error:
                    raise SendRefused(f"Draft save failed. Nothing was pressed. Restore writable storage. "
                                      f"Remove the attempt with attempt_id {rec['attempt_id']} using the repair "
                                      f"steps. {LOG_REPAIR}: {exc}; could not record the abort: {log_error}") from exc
                if late:
                    raise await stayed_hidden(exc) from exc
                raise SendRefused(f"Draft save failed. Nothing was pressed. The attempt was cleared. "
                                  f"Fix the save error, then retry: {exc}") from exc
            attempt.update(base, attempt_at=rec["at"], approval=appr)
            if tab:
                try:
                    await c.press(btn["x"], btn["y"], tab.after_press())
                finally:
                    await tab.after()
            else:
                await c.press(btn["x"], btn["y"])
            if channel:
                out = await confirm_channel(c, channel, same, compose_state, before)
            else:
                out = await confirm(c, want["markdown"], compose_state, before)
            if members:  # #315: the receipt names the chat the send made, or the send is unconfirmed
                made = await created_chat(c, members, press_tid)
                if made:
                    base["thread_id"] = made
                elif out.get("result") == "sent":
                    out = {**drafts.send_error("Send was pressed and the message showed, but Teams named no id for "
                                               "the new chat", exit_code=EXIT_UNCONFIRMED),
                           **{k: out[k] for k in ("box_emptied", "message_shown", "mid")}}
            return {**base, **out, "attempt_at": rec["at"], "approval": appr}
        except SendRefused as exc:
            if tab and tab.took and exc.retry:
                await tab.give_back()  # first: until then the user can still press Send in it
                exc.retry = tab.step["failed"] != "put-back" and await unsent()
            raise
        finally:
            try:
                if tab:
                    await tab.close()
            finally:
                c.reader.cancel()


def _mid(x: dict) -> str | None:
    """A message's content-<n> id as the page reported it: digits only, else None."""
    mid = x.get("mid")
    return mid if isinstance(mid, str) and re.fullmatch(r"[0-9]{1,16}", mid) else None


async def read_own(c: SenderCDP, text: str) -> tuple[list, list[tuple[int, dict]]]:
    """(your messages oldest first, [(index, message)] of those that read as text)."""
    own = await c.ev(ds.op("own_msgs", JS_OWN_MSGS)) or []
    return own, [(i, x) for i, x in enumerate(own) if drafts.same_message(text, x.get("text") or "")]


async def own_matches(c: SenderCDP, text: str) -> dict:
    """The baseline before the press: ids of your messages that already read as text, and how many have no id."""
    _, hits = await read_own(c, text)
    ids = {_mid(x) for _, x in hits}
    return {"ids": ids - {None}, "no_id": sum(_mid(x) is None for _, x in hits)}


async def confirm(c: SenderCDP, text: str, compose_state: str, before: dict) -> dict:
    """After the press: the box empties and exactly one new message shows up as ours. A message counts as new
    when its content-<n> id was not there before the press; one with no id counts by how many id-less copies
    there were before. mid is that id when the new message is the last of yours; else null."""
    try:
        secs = float(os.environ.get("WHOSAID_SENDER_CONFIRM") or 15)
    except ValueError:
        secs = 15.0
    end = time.monotonic() + secs
    emptied = shown = False
    copies, mid = 0, None
    while True:
        box = await c.ev(compose_state)
        chips = await c.ev(ds.op("footer_chip_names", ds.JS_FOOTER_CHIP_NAMES))
        emptied = (bool(box) and chips == [] and not box["leftover"]
                   and not squash(box["text"]) and not squash(box["rawText"]))
        own, hits = await read_own(c, text)
        fresh = [(i, _mid(x)) for i, x in hits if _mid(x) is not None and _mid(x) not in before["ids"]]
        no_id = max(0, sum(_mid(x) is None for _, x in hits) - before["no_id"])
        copies = len(fresh) + no_id
        last = copies == 1 and len(fresh) == 1 and fresh[0][0] == len(own) - 1
        shown = copies == 1 and (no_id == 1 or last)
        mid = fresh[0][1] if last else None
        if (emptied and shown) or copies > 1 or time.monotonic() >= end:
            break
        await ds.nap(0.25)
    if copies > 1:
        # Delivered, more than once. Never pressed again: the chat needs a person.
        return {"ok": False, "result": "unconfirmed", "sent": True,
                "error": f"Send posted {copies} copies of the message. Check the chat before taking any further action",
                "exit": EXIT_UNCONFIRMED, "retry": False, "box_emptied": emptied, "message_shown": True,
                "mid": None}
    out = {"ok": True, "result": "sent", "sent": True} if emptied and shown else drafts.send_error(
        "The compose box did not empty or the message did not appear", exit_code=EXIT_UNCONFIRMED)
    return {**out, "box_emptied": emptied, "message_shown": shown, "mid": mid if emptied and shown else None}


async def confirm_channel(c: SenderCDP, target: dict, same, compose_state: str, before: list[dict]) -> dict:
    """#317, after the press: the box empties and exactly one new message of the user's own with this text shows on the
    right thread. Someone else's same text is not it, and one that doesn't say whose it is leaves the send unconfirmed.
    New: its id, a time in ms, is later than every id shown before the press and than a minute before it, so an old
    copy that only now scrolls in doesn't count. Same results as confirm()."""
    try:
        secs = float(os.environ.get("WHOSAID_SENDER_CONFIRM") or 15)
    except ValueError:
        secs = 15.0
    ids = {x["mid"] for x in before if _mid(x)} | {str(int((time.time() - 60) * 1000))}
    end = time.monotonic() + secs
    while True:
        box = await c.ev(compose_state)
        chips = await c.ev(ds.op("footer_chip_names", ds.JS_FOOTER_CHIP_NAMES))
        emptied = (bool(box) and chips == [] and not box["leftover"]
                   and not squash(box["text"]) and not squash(box["rawText"]))
        msgs = await channel_messages(c, target)
        got, unsure = (tct.arrived(msgs, target, ids, same, whose) for whose in ((True,), (None,)))
        if (emptied and len(got) == 1 and not unsure) or len(got) > 1 or time.monotonic() >= end:
            break
        await ds.nap(0.25)
    if len(got) > 1:
        label = "Reply" if target["kind"] == "channel-reply" else "Post"
        return {"ok": False, "result": "unconfirmed", "sent": True,
                "error": f"{label} posted {len(got)} copies of the message. Check the channel before taking any further action",
                "exit": EXIT_UNCONFIRMED, "retry": False, "box_emptied": emptied, "message_shown": True, "mid": None}
    ok = emptied and len(got) == 1 and not unsure
    out = {"ok": True, "result": "sent", "sent": True} if ok else drafts.send_error(
        "The compose box did not empty or the message did not appear", exit_code=EXIT_UNCONFIRMED)
    return {**out, "box_emptied": emptied, "message_shown": len(got) == 1, "mid": got[0] if ok else None}


def finish(m: dict, out: dict, appr: dict, surface: str | None = None, port: int | None = None,
           tab_step: dict | None = None) -> None:
    step = {"tab_step": tab_step} if tab_step and tab_step["way"] != "visible" else {}
    ev = "sent" if out["result"] == "sent" else "unconfirmed"
    append_log({"event": ev, "id": m["id"], "at": drafts.now(), "box_emptied": out.get("box_emptied"),
                **({"thread_id": out.get("thread_id")} if m.get("members") else {}),
                "message_shown": out.get("message_shown"), **({"mid": out["mid"]} if out.get("mid") else {}),
                **({"surface": surface, "port": port} if surface else {}), **step,
                **({"via": "snapshot"} if m.get("snapshot") else {})})
    if m.get("snapshot"):
        return
    m = drafts.load(m["id"])
    drafts._mark_sent(m, None, "send" if ev == "sent" else "send-unconfirmed", by=appr.get("by"))
    m["history"][-1]["approval"] = appr
    if surface:
        m["history"][-1]["surface"] = surface
    m["history"][-1].update(step)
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
    p.add_argument("--expect-mentions")
    p.add_argument("--snapshot", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--tab")
    p.add_argument("--cdp-port", type=int, default=None)
    p.add_argument("--ws")
    a = p.parse_args(argv)
    a.app_port = None
    # Q849: the same endpoint order as the stage (app, relaunched app, browser); a dry run (the read-back) only reads,
    # so it never starts or quits the app
    a.relaunch_app = not a.dry_run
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


def snapshot_inputs(a) -> tuple[dict, dict, dict]:
    """(draft, want, approval) for --snapshot: everything from the receipt, nothing from the draft store."""
    if not a.approval_file:
        raise SendRefused("--snapshot needs --approval-file (the snapshot receipt)", 2)
    if any(v is not None for v in (a.approved_by, a.approval_words, a.decision_id,
                                   a.expect_hash, a.expect_thread_id, a.expect_mentions)):
        raise SendRefused("pass --approval-file or the approval flags", 2)
    snap = read_snapshot(a.id, a.approval_file)
    no = tct.refusal(snap["channel"])
    if no:
        raise SendRefused(no, reason=tct.UNSEEN)
    why = snapshot_preflight(a.id, snap, read_log())
    if why:
        raise SendRefused("not sending: " + "; ".join(why))
    m, appr = snapshot_draft(snap), snapshot_approval(snap)
    a.snapshot_meta = snapshot_card(snap["rec"])
    want = expected(m, {**appr, "body": snap["body"]})
    return m, want, appr


_signalled: list[signal.Signals] = []
_signal_raised: list[bool] = []


def check_signalled() -> None:
    """Raise the SendInterrupted a signal stands for, once interruptible() has seen one (#300). Raising it here
    stands in for the task cancel, so the cancel no longer lands on the abort that follows."""
    if _signalled:
        _signal_raised.append(True)
        raise drafts.SendInterrupted(f"Interrupted by {_signalled[0].name}")


async def interruptible(coro):
    """Await coro so SIGTERM, SIGHUP and Ctrl-C stop the send wherever they land (#300). drafts.send_signal_handlers raises
    from the signal handler, which runs in whatever frame is current: inside websockets' data_received (a protocol
    callback) the exception was caught there, so the signal became "browser connection closed" or "sent 1011" or was
    lost and the send went on. Here the handler raises nothing: it records the signal, which run() checks right
    before the press, and cancels the task from the loop (unless that check already raised), which then raises the
    same SendInterrupted. The sender's
    own handlers are put back afterwards."""
    loop, task = asyncio.get_running_loop(), asyncio.current_task()
    sigs = [signal.SIGTERM, signal.SIGHUP]
    if signal.getsignal(signal.SIGINT) != signal.SIG_IGN:  # a job started with & ignores it, and still does
        # asyncio's own handler lets a second Ctrl-C break off the cleanup, with the user's tab still away
        sigs.append(signal.SIGINT)
    before = {sig: signal.getsignal(sig) for sig in sigs}
    _signalled.clear()
    _signal_raised.clear()

    def cancel():
        if not _signal_raised:
            task.cancel()

    def on_signal(signum, _frame):
        if not _signalled:
            _signalled.append(signal.Signals(signum))
            loop.call_soon_threadsafe(cancel)

    for sig in sigs:
        signal.signal(sig, on_signal)
    try:
        return await coro
    except asyncio.CancelledError:
        if _signalled:
            raise drafts.SendInterrupted(f"Interrupted by {_signalled[0].name}") from None
        raise
    finally:
        for sig in sigs:
            signal.signal(sig, before[sig])


def send_locked(a, attempt: dict) -> dict:
    if a.snapshot:
        m, want, appr = snapshot_inputs(a)
    else:
        appr = approval_from(a)
        ws = drafts._stage_ws(a.ws)
        m, why = preflight(a.id, appr, ws, read_log(), getattr(a, "card", None))
        if why:
            raise SendRefused("not sending: " + "; ".join(why), retry=retryable(why))
        want = None
    appr["session"] = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    try:
        out = asyncio.run(interruptible(run(a, m, want if want is not None else expected(m, appr), appr, attempt)))
        if not a.dry_run:
            finish(m, out, appr, getattr(a, "press_surface", None), getattr(a, "press_port", None),
                   getattr(a, "tab_step", None))
        return out
    except (Exception, KeyboardInterrupt) as exc:
        if not attempt:
            raise
        out = {**attempt, **drafts.send_error(str(exc) or type(exc).__name__, exit_code=EXIT_UNCONFIRMED)}
        try:
            finish(m, out, appr, getattr(a, "press_surface", None), getattr(a, "press_port", None),
                   getattr(a, "tab_step", None))
        except Exception as finish_error:
            # The synced attempt is sufficient to block retries even if outcome bookkeeping failed.
            print(f"drafts_sender: could not record unconfirmed outcome: {finish_error}", file=sys.stderr)
        return out


def main(argv: list[str] | None = None) -> int:
    attempt: dict = {}
    a = None
    try:
        if os.environ.get(SWITCH) != "1":
            raise SendRefused(f"sending is off: set {SWITCH}=1 to allow `whosaid drafts send` (off by default)")
        a = parse_args(sys.argv[1:] if argv is None else argv)
        lock = os.environ.get("TEAMS_OUTBOX_LOCK", "")
        if not (lock and os.path.exists(lock)):
            raise SendRefused("refusing to run outside the outbox: TEAMS_OUTBOX_LOCK is unset or missing "
                              "(use `whosaid drafts send`)", 2)
        with drafts.send_signal_handlers(), sender_lock():
            out = send_locked(a, attempt)
    except SystemExit as exc:
        if exc.code:
            print(json.dumps(drafts.send_error("Invalid arguments for drafts send", exit_code=2)))
        return exc.code
    except (Exception, KeyboardInterrupt) as exc:
        code = EXIT_UNCONFIRMED if attempt else exc.code if isinstance(exc, SendRefused) else 1
        retry = not attempt and isinstance(exc, SendRefused) and exc.retry
        out = {**attempt, **drafts.send_error(str(exc) or type(exc).__name__, exit_code=code, retry=retry)}
        if not attempt and getattr(exc, "reason", None):
            out["reason"] = exc.reason
    if os.environ.get("WHOSAID_SEND_REPORT_TAB") == "1" and getattr(a, "tab_step", None):
        out["tab_step"] = a.tab_step  # asked for: the receipt's keys are a contract with its readers
    if out.get("error"):
        print(f"drafts_sender: {out['error']}", file=sys.stderr)
    print(json.dumps(out))
    return out.get("exit", 0)


if __name__ == "__main__":
    sys.exit(main())
