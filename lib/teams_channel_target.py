#!/usr/bin/env python3
"""A Teams channel as the place a draft goes: a new post in a channel, or a reply to one thread (#317).

Shared by drafts.py (stage files, `drafts targets`), drafts_stager.py and drafts_sender.py. It names the target,
says whether this build may use it, and reads from a Teams page what is open there. It never clicks, types or
presses. Reading the newest message of a channel is teams_channel.py, which knows nothing about this file.

A target, the same object in a stage file, an approval receipt and a send result:

  "threadId": null,
  "channelTarget": {"kind": "channel-post"|"channel-reply", "team": "Team A", "channel": "General",
                    "channelId": "19:...@thread.tacv2", "rootId": "<the root post's message id>"}   rootId: reply only

threadId stays null so that a whosaid that doesn't know channelTarget refuses the file. destination is exactly
"<team> > <channel>".

PROVEN lists the kinds whose compose box was checked on a real Teams page. It is empty: nobody has captured one yet
(`whosaid teams compose-dom capture --channel`). A kind that isn't in it is refused, reason structure_unseen, before
any page is touched. No flag or environment variable turns it on; the tests set the constant on a page of their own.

What is known about the page, and from where:
  - CHECKED by contrib/teams-scraper/teams-channel-scraper.js (Teams web, 2026-10): the channel rows and their ids,
    the team row around them, the two message panes, data-mid and data-reply-chain-id, the button that opens a
    post's replies and the one that closes them.
  - UNVERIFIED, everything in the UNVERIFIED block below: how a selected row is marked, the Post and Reply buttons,
    the attribute that names the channel on them, and the one that says a message is the user's own.
"""

from __future__ import annotations

import json
import re

CONTRACT = 1
KINDS = ("channel-post", "channel-reply")
PROVEN: frozenset[str] = frozenset()
UNSEEN = "structure_unseen"

CHANNEL_ID = re.compile(r"19:[^\s@]+@thread\.(?:tacv2|skype)")
ROOT_ID = re.compile(r"[1-9][0-9]{12,15}")  # a message id: epoch ms

# ---- UNVERIFIED: guesses until a real channel compose box has been captured --------------------------------
PRESS_SEL = {"channel-post": 'button[aria-label="Post" i]', "channel-reply": 'button[aria-label="Reply" i]'}
PRESS_ID_ATTR = "data-track-thread-id"  # what a chat's Send button carries
SELECTED = 'e.getAttribute("aria-selected")==="true"'
MINE = '({"true":true,"false":false})[m.getAttribute("data-is-mine")]??null'  # a chat's own messages; null = can't tell
# ---- end of UNVERIFIED ---------------------------------------------------------------------------------------

ANY_PRESS = ",".join(PRESS_SEL.values())
ROW_SEL = '[role="treeitem"][data-item-type="channel"]'
TEAM_SEL = '[role="treeitem"][data-item-type="team"]'
POSTS_SEL = '[data-tid="channel-pane-viewport"]'
REPLIES_SEL = '[data-tid="channel-replies-viewport"]'
MSG_SEL = "[data-mid][data-reply-chain-id]"
OPEN_REPLIES_SEL = '[data-tid="response-summary-button"]'
CLOSE_REPLIES_SEL = '[data-tid="close-l2-view-button"]'


class TargetError(ValueError):
    pass


def _name(v: object) -> bool:
    return isinstance(v, str) and bool(v.strip()) and v == " ".join(v.split())


def destination(target: dict) -> str:
    return f"{target['team']} > {target['channel']}"


def parse(rec: dict) -> dict | None:
    """The channelTarget of a stage file or receipt, checked, or None when it has none (absent or null). Raises
    TargetError."""
    if rec.get("channelTarget") is None:
        return None
    t = rec["channelTarget"]
    if not isinstance(t, dict):
        raise TargetError("channelTarget must be an object")
    kind = t.get("kind")
    if kind not in KINDS:
        raise TargetError("channelTarget kind must be channel-post or channel-reply")
    keys = {"kind", "team", "channel", "channelId"} | ({"rootId"} if kind == "channel-reply" else set())
    if set(t) != keys:
        raise TargetError(f"a {kind} channelTarget holds exactly {', '.join(sorted(keys))}")
    if not _name(t["team"]) or not _name(t["channel"]):
        raise TargetError("channelTarget team and channel must be single-line names as Teams shows them")
    if not isinstance(t["channelId"], str) or not CHANNEL_ID.fullmatch(t["channelId"]):
        raise TargetError("channelTarget channelId is not a Teams channel id (19:...@thread.tacv2)")
    if kind == "channel-reply" and not (isinstance(t["rootId"], str) and ROOT_ID.fullmatch(t["rootId"])):
        raise TargetError("channelTarget rootId is not a message id: the root post of the thread")
    if rec.get("threadId") is not None:
        raise TargetError("channelTarget goes with threadId null, never with a chat's thread id")
    if rec.get("members") is not None:
        raise TargetError("channelTarget can't go with members")
    if rec.get("destination") != destination(t):
        raise TargetError(f"destination must be exactly \"{destination(t)}\", the channelTarget's team and channel")
    return dict(t)


def is_channel_id(tid: object) -> bool:
    """A channel by its id alone. thread.skype can be either: see teams_channel.target_kind."""
    return isinstance(tid, str) and tid.strip().endswith("@thread.tacv2")


def chat_id_refusal(tid: object) -> str | None:
    """Why tid can't be a chat's threadId: it is a channel, by the id itself, or for a thread.skype id by Teams'
    own record in the offline cache. None for a chat, and when the cache can't say."""
    if is_channel_id(tid):
        return "that thread id is a Teams channel, not a chat: a channel is named with channelTarget"
    if isinstance(tid, str) and tid.strip().endswith("@thread.skype"):
        import teams_channel
        try:
            if teams_channel.target_kind(tid.strip())["kind"] == "channel":
                return "Teams' cache says that thread id is a channel, not a chat: a channel is named with channelTarget"
        except ValueError:
            pass  # not an id: the caller's own check says so
    return None


def targets() -> dict:
    """What this build can stage and send to, for `drafts targets --json`."""
    return {"contract": CONTRACT, "targets": ["chat", *(k for k in KINDS if k in PROVEN)],
            "unavailable": {k: UNSEEN for k in KINDS if k not in PROVEN}}


def refusal(target: dict | None) -> str | None:
    """Why this build can't use the target, or None. The machine-readable reason is UNSEEN."""
    if target is None or target["kind"] in PROVEN:
        return None
    what = "a new channel post" if target["kind"] == "channel-post" else "a reply in a channel thread"
    return (f"this whosaid can't send {what} yet: Teams' real channel compose box has not been checked. "
            "Nothing was opened or typed. Copy the text and post it by hand")


# ---- what the page shows -------------------------------------------------------------------------------------
# Bodies for drafts_stager.op(), which gives them A (the args), ED() (the first editor) and ROOT() (its compose box).

_COMMON = f"""const nm=t=>(t||'').replace(/\\s+/g,' ').trim();
const first=e=>nm((e.innerText||'').trim().split('\\n')[0]);
const box=e=>e.getBoundingClientRect(), vis=e=>{{const r=box(e);return r.width>0&&r.height>0}};
const mid=e=>{{const r=box(e);return {{x:r.x+r.width/2,y:r.y+r.height/2}}}};
const POSTS={json.dumps(POSTS_SEL)}, REPLIES={json.dumps(REPLIES_SEL)}, MSG={json.dumps(MSG_SEL)};
const has=(n,s)=>n.matches(s)||!!n.querySelector(s);
const shown=s=>[...document.querySelectorAll(s)].filter(vis);
const rows=()=>shown({json.dumps(ROW_SEL)}).map(e=>{{
  const m=/^(sc|favorite)-channel-list-item-(.+)$/.exec(e.getAttribute('data-testid')||'');
  const t=e.parentElement&&e.parentElement.closest({json.dumps(TEAM_SEL)});
  return {{e,id:m?m[2]:null,name:first(e),team:t?first(t):null,selected:{SELECTED}}}}});
"""


def js_page(editor_sel: str, send_guard: str) -> str:
    """channel_page: every fact page_problems() needs, from one read of the page."""
    return _COMMON + f"""
const column=e=>{{let n=e.parentElement;while(n&&n!==document.documentElement){{
  if(has(n,POSTS)||has(n,REPLIES))return n;n=n.parentElement}}return null}};
const pane=e=>{{const n=column(e);if(!n)return null;
  const p=has(n,POSTS), r=has(n,REPLIES);return p&&r?'both':r?'replies':'posts'}};
const eds=shown({json.dumps(editor_sel)});
const root=ROOT(), sel={json.dumps(PRESS_SEL)};
const press=root?[...root.querySelectorAll({json.dumps(ANY_PRESS + "," + send_guard)})].filter(vis).map(b=>({{...mid(b),
  kinds:Object.keys(sel).filter(k=>b.matches(sel[k])),id:b.getAttribute({json.dumps(PRESS_ID_ATTR)})}})):[];
const ids=root?[...root.querySelectorAll('[{PRESS_ID_ATTR}]')].map(b=>b.getAttribute({json.dumps(PRESS_ID_ATTR)})):[];
const replies=shown(REPLIES);
// a field that is filled in or switched on (a subject, "also post to") anywhere in the column the editor is in, inside
// its compose box or not. Not one inside a message, and not a search box: neither is part of what gets posted
const col=eds.length===1?column(eds[0]):null;
const set=e=>e.matches('select')?!!e.value:e.matches('[type=checkbox],[type=radio]')?e.checked:
  e.matches('input,textarea')?!['button','submit','reset','hidden','file','image'].includes(e.type)&&!!nm(e.value):
  e.matches('[aria-checked]')?e.getAttribute('aria-checked')!=='false':!!nm(e.textContent);
const fields=col?[...col.querySelectorAll('input,textarea,select,[role=checkbox],[role=switch],[role=radio],'+
  '[contenteditable]:not([contenteditable=false])')].filter(e=>vis(e)&&!e.contains(eds[0])&&!eds[0].contains(e)&&
  !(e.closest(MSG)&&!e.closest(MSG).contains(eds[0]))&&!e.matches('[type=search],[role=searchbox]')&&
  !e.closest('[role=search]')&&set(e)).length:0;
return {{fields, rows:rows().map(({{e,...r}})=>r), posts:shown(POSTS).length, replies:replies.length,
  editors:eds.length, editorIsOurs:eds.length===1&&eds[0]===ED(), pane:eds.length===1?pane(eds[0]):null,
  box:!!root, press, ids:[...new Set(ids)],
  thread:replies.flatMap(v=>[...v.querySelectorAll(MSG)]).map(m=>({{mid:m.getAttribute('data-mid'),
    chain:m.getAttribute('data-reply-chain-id')}}))}}"""


JS_ROW = _COMMON + """
const m=rows().filter(r=>r.id===A.id&&r.team!==null);
if(m.length===1)m[0].e.scrollIntoView({block:'center'});
return m.map(r=>({...mid(r.e),name:r.name,team:r.team,selected:r.selected}))"""
# the button that opens the root post's replies: only inside the one post whose root message is A.root
JS_OPEN_REPLIES = _COMMON + f"""
const roots=shown(POSTS).flatMap(v=>[...v.querySelectorAll(MSG)]).filter(m=>m.getAttribute('data-mid')===A.root&&
  m.getAttribute('data-reply-chain-id')===A.root);
if(roots.length!==1)return {{roots:roots.length,buttons:[]}};
const post=roots[0].closest('[data-tid="channel-pane-message"]');
const b=post?[...post.querySelectorAll({json.dumps(OPEN_REPLIES_SEL)})].filter(vis):[];
if(b.length===1)b[0].scrollIntoView({{block:'center'}});
return {{roots:1,buttons:b.map(mid)}}"""
JS_CLOSE_REPLIES = _COMMON + f"return {{open:shown(REPLIES).length,buttons:shown({json.dumps(CLOSE_REPLIES_SEL)}).map(mid)}}"
# the element a press at x,y would land on is this kind's button, in our compose box, and names the channel
JS_PRESS_HIT = (f"const root=ROOT(), e=document.elementFromPoint(A.x,A.y), b=e&&e.closest({json.dumps(PRESS_SEL)}[A.kind]);"
                f"return !!(root&&b&&root.contains(b)&&b.getAttribute({json.dumps(PRESS_ID_ATTR)})===A.id)")
# the messages in the pane the target posts to; text is null when the message's own body can't be found, mine is null
# when the message doesn't say whether it is the user's
JS_MESSAGES = _COMMON + "const mine=m=>" + MINE + ";" + """
const panes=shown(A.kind==='channel-reply'?REPLIES:POSTS);
// a message that doesn't carry both its ids (yet) is listed too, as one that can't be read
const bare=panes.flatMap(v=>[...v.querySelectorAll('[data-tid="channel-pane-message"],[data-mid],[data-reply-chain-id],'+
  '[data-is-mine]')]).filter(p=>!has(p,MSG)&&!p.closest(MSG));
return bare.map(()=>({mid:null,chain:null,text:null,mine:null})).concat(panes.flatMap(v=>[...v.querySelectorAll(MSG)]).map(m=>{
  const id=m.getAttribute('data-mid'), b=/^\\d+$/.test(id)?document.getElementById('content-'+id):null;
  return {mid:id,chain:m.getAttribute('data-reply-chain-id'),text:b&&m.contains(b)?b.innerText:null,mine:mine(m)}}))"""


def page_problems(facts: object, target: dict) -> list[str]:
    """Why the page is not proven to be this target's compose box. Empty = the one visible editor is a new post in
    this channel, or a reply to this thread, and exactly one button would post it. Anything missing, doubled or
    unexpected is a problem: there is no fallback."""
    if not isinstance(facts, dict):
        return ["the page could not be read"]
    why, reply = [], target["kind"] == "channel-reply"
    chosen = [r for r in facts["rows"] if r["selected"]]
    if len(chosen) != 1:
        why.append(f"{len(chosen)} channels are marked as open in the list, not one")
    elif chosen[0]["id"] != target["channelId"]:
        why.append("another channel is open")
    elif (chosen[0]["team"], chosen[0]["name"]) != (target["team"], target["channel"]):
        why.append(f"the open channel's row does not read {destination(target)}")
    if facts["editors"] != 1 or not facts["editorIsOurs"]:
        why.append(f"{facts['editors']} text boxes are visible, not one")
    elif not facts["box"]:
        why.append("the text box has no compose box around it")
    if facts["fields"]:
        why.append("another field beside the text box is filled in or switched on, a subject perhaps")
    if reply:
        if facts["replies"] != 1:
            why.append("the thread's replies are not open")
        elif not facts["thread"] or any(m["chain"] != target["rootId"] for m in facts["thread"]):
            why.append("another thread is open")
        elif sum(m["mid"] == target["rootId"] for m in facts["thread"]) != 1:
            why.append("the thread's root post is not shown")
        if facts["editors"] == 1 and facts["pane"] != "replies":
            why.append("the text box is not the open thread's reply box")
    else:
        if facts["replies"]:
            why.append("a thread is open, and this is a new post")
        if facts["posts"] != 1:
            why.append("the channel's posts are not shown")
        if facts["editors"] == 1 and facts["pane"] != "posts":
            why.append("the text box is not the channel's new-post box")
    press = facts["press"]
    if len(press) != 1:
        why.append(f"the compose box has {len(press)} buttons that would post, not one")
    elif press[0]["kinds"] != [target["kind"]]:
        why.append("the compose box's button is not " + ("Reply" if reply else "Post"))
    elif press[0]["id"] != target["channelId"] or facts["ids"] != [target["channelId"]]:
        why.append("the compose box does not name this channel")
    return why


def shows(facts: object, target: dict) -> bool:
    """The page shows the pane this target posts to, whatever its compose box looks like."""
    if not isinstance(facts, dict):
        return False
    if [r["id"] for r in facts["rows"] if r["selected"]] != [target["channelId"]]:
        return False
    if target["kind"] == "channel-post":
        return facts["posts"] == 1
    root = target["rootId"]
    return (facts["replies"] == 1 and all(m["chain"] == root for m in facts["thread"])
            and sum(m["mid"] == root for m in facts["thread"]) == 1)


def already(facts: object, msgs: object, target: dict, same) -> str:
    """Before a press: is this text already in the pane, posted by hand? "yes"; "no"; "elsewhere" when the page doesn't
    show the pane; "unseen" when it holds no message, or one that may be the user's can't be read. Only "no" makes
    sending again safe to offer, so a message's ids don't matter here: the user's same text anywhere in it is "yes"."""
    if not shows(facts, target):
        return "elsewhere"
    if not isinstance(msgs, list) or not msgs:
        return "unseen"
    texts = [m.get("text") for m in msgs if m.get("mine") is not False]
    if any(isinstance(t, str) and same(t) for t in texts):
        return "yes"
    return "no" if all(isinstance(t, str) and t.strip() for t in texts) else "unseen"


def arrived(msgs: object, target: dict, before: set[str], same, mine: tuple = (True,)) -> list[str]:
    """Ids of the messages that are this draft, posted since BEFORE was read (every id then in the pane): newer than
    all of them, on the right chain, with the same text, and the user's own. More or fewer than one is not a
    confirmation. MINE names what a message may say about whose it is: (None,) finds those that don't say."""
    floor = max((int(x) for x in before), default=0)
    out = set()
    for m in msgs if isinstance(msgs, list) else []:
        mid, chain = m.get("mid"), m.get("chain")
        if not isinstance(mid, str) or not ROOT_ID.fullmatch(mid) or int(mid) <= floor:
            continue
        right = chain == target["rootId"] and mid != chain if target["kind"] == "channel-reply" else chain == mid
        if right and any(m.get("mine") is x for x in mine) and isinstance(m.get("text"), str) and same(m["text"]):
            out.add(mid)
    return sorted(out)
