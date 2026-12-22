#!/usr/bin/env python3
"""Teams web vs the Teams desktop app: diff the two compose boxes the stager drives (#281).

    whosaid teams compose-dom capture [--channel] [--port N] [--target TEXT] [--out FILE]
    whosaid teams compose-dom diff WEB.json DESKTOP.json [--expect PAIR] [--json]

capture reads one compose footer (data-tid=message-pane-footer, else the stager's compose root) over a
DevTools port, read-only: one page socket that sends only Runtime.evaluate, and the script only reads the
DOM. Nothing is typed, clicked, focused or sent. Port: --port, else $WHOSAID_TEAMS_CDP_PORT, else 9333 (the
Teams app; use 9222 or your browser's port for Teams web). It prints a capture: the footer's skeleton
(tag, data-tid, role, contenteditable and flags per node; no text, no ids, no names; inside the editor
nothing) plus what each stager selector matches in it, computed in the page with today's selectors.

capture --channel reads an open Teams channel or thread the same way: for every compose box the elements around it
and its controls, for each message its attributes. A channel or message id reads as "channel#1" or "message#2", so
it shows which attributes agree and never the id. Both captures keep only words on UI_WORDS in a control's name; any
other word, a person's or a channel's name included, reads "?".

diff compares a Teams web capture with a desktop one, selector by selector (EDITOR_SEL, ATTACH_SEL,
SEND_GUARD, CHIP_SEL...: the constants in drafts_stager.py, never copies). A selector that matches
different controls on the two sides is listed; the editor, the Attach button and the Send button must
match exactly one control on each side (parity), whatever their data-tid; a match that only wraps another
match (Teams' Send toolbar, aria-label "Send", around the Send button) is not counted. A bare skeleton (an
older structure probe with no matches) or a capture from before whosaid 1.70.1 is matched in jsdom with
today's selectors first (needs bun and the DOM tests' jsdom). --expect PAIR also compares the
diff with that pair's expected diff in test/fixtures/compose-dom-diff/baseline.json, so a compose change
on either side (or a selector edit) shows up as a difference from the baseline.
Exit 0 = clean, 1 = parity problem or a difference from the baseline, 2 = bad usage, 6 = port or page down.

test/compose_dom_diff_test.py runs the same selectors on the committed skeletons in jsdom.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import drafts_stager as ds  # noqa: E402

DEFAULT_PORT = 9333
BASELINE = HERE.parent / "test" / "fixtures" / "compose-dom-diff" / "baseline.json"
# The controls each side must have exactly one of, whatever data-tid prefix Teams gives them there.
SINGLE = ("editor", "attach", "send")
# aria-labels kept in a capture: only the plain control names the stager's selectors look for. Any other
# label (a chat or person name, a file name) is dropped.
LABEL_OK = re.compile(r"^(send|attach files|remove attachment|remove url preview|dismiss|more options|emoji|"
                      r"discard draft|(show|hide) formatting options)$", re.I)
# data-tids that carry a person's address or a file name after a fixed prefix: the suffix is dropped.
TID_SUFFIX = ("people-picker-selected-user-", "file-chiclet-")
# A live capture keeps only the words of a data-tid (or element name) that are on this list: Teams can build one
# from a person, a team, a channel or a message id, and nothing in the name itself says which part that is. Any
# other word, and any number of two or more digits, becomes "?" ("reply-1765400000123" reads "reply-?"). A new
# Teams control therefore shows up with a "?" in it: add its word here once a person has looked at it. Keep words
# that are also common names off the list; a control that needs one goes in UI_NAMES whole.
UI_WORDS = frozenset("""
a actions activity add all app area attach attachment author avatar background bar block body bold bottom
box bubble bulleted button cancel card channel channels chat chiclet ck ckeditor close code collapse collapsed color
column command commands compose container content conversation count create delete delivery dialog discard dismiss div
draft drafts edit editor emoji enter expand expanded extension favorite fields file flyout focus font footer
format formatting forward fun gif group gutter header hidden hide horizontal hyperlink icon image in indent
inline input insert italic item l label layout left link list loop main mention mentions menu message messages meta more
my name new notice notification numbered open options out outdent overflow pane panel people picker placeholder
popup post posts preview quote react reactions readonly recipient redo remove replies reply response right role
root row rule sc scroll search section selected semo send share show side simplified size slot start sticker strike
style subject submit summary surface tab table tabs team teams text thread title toggle tooltip toolbar top tree type
underline undo unified url user users video view viewport well window wrapper
alt aria autocomplete busy chain checked class contenteditable controls current data describedby dir disabled expandedby
flowto fui has haspopup height href id is itemid itemscope itemtype keyshortcuts labelledby level live mid mine
modal multiline orientation owns parent posinset pressed ref required roledescription self setsize skip
spellcheck src tabindex tid track value valuemax valuemin valuenow width
""".split())
UI_NAMES = ("RichStyle", "TextHighlightColor")  # kept only as written here, never their words alone
ARIA_ROLES = frozenset("""
alert application article banner button cell checkbox columnheader combobox complementary contentinfo dialog document
feed figure form grid gridcell group heading img link list listbox listitem log main menu menubar menuitem
menuitemcheckbox menuitemradio navigation none note option presentation progressbar radio radiogroup region row rowgroup
scrollbar search searchbox separator slider spinbutton status switch tab table tablist tabpanel textbox timer toolbar
tooltip tree treegrid treeitem
""".split())


def selectors() -> dict[str, str]:
    """The stager's compose selectors, by name (read from drafts_stager at call time)."""
    return {"editor": ds.EDITOR_SEL, "attach": ds.ATTACH_SEL, "send": ds.SEND_GUARD, "chip": ds.CHIP_SEL,
            "chip_remove": ds.CHIP_REMOVE_SEL, "mention": ds.MENTION_SEL, "preview_remove": ds.PREVIEW_REMOVE_SEL}


def selectors_hash(sels: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(sels, sort_keys=True).encode()).hexdigest()[:12]


# keep: {words, names, roles} for a live page, null for a committed skeleton (nothing private in it). maskName keeps the
# separators and the known words; cleanTag is an HTML element's own name, or the masked name of a made-up one.
MASK_JS = r"""const maskName=v=>keep?v.replace(/(?:""" + "|".join(UI_NAMES) + r""")(?![A-Za-z])|[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+|[^A-Za-z0-9_*-]+/g,w=>
  /^[0-9]$/.test(w)||keep.names.includes(w)||keep.words.includes(w.toLowerCase())?w:'?').replace(/\?{2,}/g,'?'):v;
const cleanTag=n=>keep&&(n.localName.includes('-')||Object.prototype.toString.call(n)==='[object HTMLUnknownElement]')
  ?maskName(n.localName):n.localName;
const cleanRole=n=>{const r=n.getAttribute('role');
  return r&&/^[a-z ]{1,40}$/.test(r)&&(!keep||r.split(' ').every(w=>!w||keep.roles.includes(w)))?r:(r?'?':null);};
"""

# What a selector matches, as signatures: the data-tid, else tag plus role. The root counts too. outer: the
# matches that hold another match of the same selector (Teams wraps the Send button in a toolbar whose
# aria-label is also "Send"); parity counts only the innermost controls.
MATCH_FN = r"""((root,sels,suffix,keep)=>{
""" + MASK_JS + r"""const tid=n=>{let t=n.getAttribute('data-tid');if(!t)return null;
  for(const p of suffix){if(t.startsWith(p)&&t!==p+'close')return p+'*';}
  return /^[A-Za-z0-9_-]{1,60}$/.test(t)?maskName(t):'?';};
const sig=n=>{const t=tid(n);const r=cleanRole(n);
  return t||(cleanTag(n)+(r&&r!=='?'?'[role='+r+']':''));};
const out={},outer={};
for(const [k,s] of Object.entries(sels)){
  const m=[...(root.matches(s)?[root]:[]),...root.querySelectorAll(s)];
  out[k]=m.map(sig).sort();
  outer[k]=m.filter(n=>m.some(o=>o!==n&&n.contains(o))).map(sig).sort();
}
return {matches:out,outer};})"""

# The skeleton walk: whosaid's structure probe (#276/#278), plus the allowed aria-labels; empty flags omitted.
WALK_FN = r"""((f,e,labelOk,suffix,keep)=>{
""" + MASK_JS + r"""const ok=(v,re)=>v&&re.test(v)?v:(v?'?':null);
const tidOf=n=>{let t=n.getAttribute('data-tid');if(!t)return null;
  for(const p of suffix){if(t.startsWith(p)&&t!==p+'close')return p+'*';}
  return /^[A-Za-z0-9_-]{1,60}$/.test(t)?maskName(t):(t?'?':null);};
const walk=(n,d)=>{
  const o={t:ok(cleanTag(n),/^[a-z?][a-z0-9?-]{0,40}$/)};
  const set=(k,v)=>{if(v)o[k]=v;};
  set('tid',tidOf(n));set('role',cleanRole(n));
  set('ce',ok(n.getAttribute('contenteditable'),/^(true|false|plaintext-only)$/i));
  const al=n.getAttribute('aria-label');set('al',al&&new RegExp(labelOk,'i').test(al)?al:null);
  set('style',n.hasAttribute('style'));
  set('text',[...n.childNodes].some(c=>c.nodeType===3&&c.textContent.trim()));
  set('hidden',n.hidden||getComputedStyle(n).display==='none');
  if(n===e){o.editor=true;return o;}
  if(d<40&&n.children.length)o.c=[...n.children].map(c=>walk(c,d+1));
  return o;};
return walk(f,0);})"""


# The plain names a channel's compose controls may have. Kept only when the whole label or button text is one of these.
CHANNEL_LABEL_OK = re.compile(r"^(post|reply|send|update|start a post|start a new post|start a conversation|new post|"
                              r"new conversation|post in channel|add a subject|reply in thread|open thread|close thread|"
                              r"back|attach files|more options)$", re.I)
# What a channel page is known to hold (contrib/teams-scraper): counted, so a capture says what was open.
CHANNEL_MARKS = {"channel_pane": '[data-tid="channel-pane-viewport"]', "post": '[data-tid="channel-pane-message"]',
                 "thread_pane": '[data-tid="channel-replies-viewport"]',
                 "thread_back": '[data-tid="close-l2-view-button"]',
                 "thread_open": '[data-tid="response-summary-button"]'}

# --channel: every editor on the page with the elements around it, what carries a channel or message id, and the
# attributes of each message. An id is never printed: the first channel id seen reads "channel#1", the next different
# one "channel#2", a message id "message#1", so a capture shows WHICH attributes agree, not what they hold.
CHANNEL_FN = r"""((edSel,marks,labelOk,suffix,keep)=>{
""" + MASK_JS + r"""const ok=new RegExp(labelOk,'i');const seen={channel:[],message:[]};
const label=(kind,v)=>{let i=seen[kind].indexOf(v);if(i<0){seen[kind].push(v);i=seen[kind].length-1;}return kind+'#'+(i+1);};
const ids=v=>[...(v.match(/19:[^@\s\/|;"]+@thread\.[a-z0-9]+/gi)||[]).map(x=>label('channel',x)),
  ...(v.match(/(?<![0-9a-f])1[0-9]{12}(?![0-9a-f])/gi)||[]).map(x=>label('message',x))];
const tid=n=>{const t=n.getAttribute('data-tid');if(!t)return null;
  for(const p of suffix){if(t.startsWith(p)&&t!==p+'close')return p+'*';}
  return /^[A-Za-z0-9_-]{1,60}$/.test(t)?maskName(t):'?';};
const plain=v=>{const t=(v||'').replace(/\s+/g,' ').trim();return ok.test(t)?t:null;};
const one=n=>{const o={t:cleanTag(n)};const set=(k,v)=>{if(v&&(!Array.isArray(v)||v.length))o[k]=v;};
  set('tid',tid(n));set('role',cleanRole(n));set('al',plain(n.getAttribute('aria-label')));
  if(n.matches('button,[role=button]')){set('label',plain(n.innerText||n.textContent));
    set('off',n.disabled===true||n.getAttribute('aria-disabled')==='true');}
  const at={};for(const a of n.attributes){if(['data-tid','role','style','class'].includes(a.name))continue;
    const k=maskName(a.name);const got=ids(a.value);
    at[k]=[...new Set([...(at[k]||[]),...(got.length?got:/^(true|false)$/.test(a.value)?[a.value]:[])])];}
  if(Object.keys(at).length)o.attrs=at;
  set('fui',[...n.classList].filter(c=>/^fui-/.test(c)).map(maskName));
  const r=n.getBoundingClientRect();set('unseen',!(r.width>0&&r.height>0));return o;};
const up=n=>{const l=[];for(let p=n;p&&p!==document.documentElement;p=p.parentElement)l.push(one(p));return l;};
const count={};for(const [k,s] of Object.entries(marks))count[k]=document.querySelectorAll(s).length;
const boxes=[...document.querySelectorAll(edSel)].map(e=>{
  let r=e.parentElement;while(r&&r.parentElement&&r.parentElement!==document.body&&
    !r.querySelector('button,[role=button]'))r=r.parentElement;
  let wide=r;for(let i=0;i<6&&wide&&wide.parentElement&&wide.parentElement!==document.body;i++){
    if(wide.parentElement.querySelectorAll(edSel).length>1)break;wide=wide.parentElement;}
  return {around:up(e),controls:wide?[...wide.querySelectorAll('button,[role=button],input,[role=textbox]')]
    .filter(n=>n!==e).slice(0,150).map(one):[]};});
const messages=[...document.querySelectorAll('[data-mid],[data-reply-chain-id]')].slice(0,40).map(m=>({
  ...one(m),pane:m.closest(marks.thread_pane)?'thread':m.closest(marks.channel_pane)?'channel':null,
  inside:[...m.querySelectorAll('*')].filter(n=>[...n.attributes].some(a=>ids(a.value).length||/mine|self/i.test(a.name))||
    /my-?message/i.test(n.getAttribute('class')||'')).slice(0,20).map(one)}));
const start=[...document.querySelectorAll('button,[role=button]')].filter(b=>plain(b.getAttribute('aria-label'))||
  plain(b.innerText||b.textContent)).slice(0,40).map(one);
const rows=[...document.querySelectorAll('[role=treeitem][data-item-type="channel"]')]
  .filter(n=>n.getAttribute('aria-selected')==='true'||n.getAttribute('aria-current')).slice(0,3).map(one);
return {channel:true,count,boxes,messages,named_buttons:start,open_row:rows,
  title_parts:document.title.split(' | ').length,address_ids:ids(location.href.replace(/%3A/gi,':').replace(/%40/g,'@'))};})"""


def channel_js() -> str:
    """One read-only expression: the channel page's structure around each compose box, ids as opaque labels."""
    keep = json.dumps({"words": sorted(UI_WORDS), "names": UI_NAMES, "roles": sorted(ARIA_ROLES)})
    return (f"{CHANNEL_FN}({json.dumps(ds.EDITOR_SEL)},{json.dumps(CHANNEL_MARKS)},"
            f"{json.dumps(CHANNEL_LABEL_OK.pattern)},{json.dumps(list(TID_SUFFIX))},{keep})")


def capture_js(sels: dict[str, str] | None = None) -> str:
    """One read-only expression: the compose footer's skeleton and the selector matches, or footer false."""
    sels = sels or selectors()
    label_ok = LABEL_OK.pattern
    keep = json.dumps({"words": sorted(UI_WORDS), "names": UI_NAMES, "roles": sorted(ARIA_ROLES)})
    return ("(()=>{"
            f"const ED=()=>document.querySelector({json.dumps(ds.EDITOR_SEL)});"
            f"const AT={json.dumps(ds.ATTACH_SEL)};"
            "const ROOT=()=>{const ed=ED();if(!ed)return null;let n=ed.parentElement;"
            "while(n&&n!==document.documentElement){if(n.querySelector(AT))return n;n=n.parentElement}return null};"
            "const e=ED();const f=(e&&e.closest('[data-tid=\"message-pane-footer\"]'))||ROOT();"
            "if(!f)return {footer:false,editor:!!e};"
            f"return {{footer:true,editorInFooter:!!(e&&f.contains(e)),"
            f"tree:{WALK_FN}(f,e,{json.dumps(label_ok)},{json.dumps(list(TID_SUFFIX))},{keep}),"
            f"...{MATCH_FN}(f,{json.dumps(sels)},{json.dumps(list(TID_SUFFIX))},{keep})}};"
            "})()")


# ---- skeletons as HTML (for jsdom) --------------------------------------------------------------------
def compact(n: dict) -> dict:
    """A probe node with only the fields a skeleton keeps (drops class counts, shadow flags, editor tags)."""
    o = {"t": n.get("t")}
    for k in ("tid", "role", "ce", "al", "style", "text", "hidden", "editor"):
        if n.get(k):
            o[k] = n[k]
    if n.get("c") and not n.get("editor"):
        o["c"] = [compact(c) for c in n["c"]]
    return o


def to_html(n: dict) -> str:
    """One skeleton node as HTML. '?' (a name the probe would not keep) becomes x-unknown."""
    tag = "x-unknown" if n.get("t") in (None, "?") else n["t"]
    a = ""
    for k, attr in (("tid", "data-tid"), ("role", "role"), ("ce", "contenteditable"), ("al", "aria-label")):
        v = n.get(k)
        if v and v != "?":
            a += f' {attr}="{v}"'
    if n.get("hidden"):
        a += ' style="display: none;"'
    elif n.get("style"):
        a += ' style="min-width: 0px;"'
    kids = "".join(to_html(c) for c in n.get("c", []))
    return f"<{tag}{a}>{kids}</{tag}>"


def match_in_dom_js(tree: dict, sels: dict[str, str] | None = None) -> str:
    """For a DOM with no Teams: render the skeleton into the body and run the selectors on it.
    The value is {"matches": {name: [signatures]}, "outer": {name: [signatures of matches holding another]}}."""
    return (f"(()=>{{document.body.innerHTML={json.dumps(to_html(tree))};"
            f"return {MATCH_FN}(document.body.firstElementChild,{json.dumps(sels or selectors())},"
            f"{json.dumps(list(TID_SUFFIX))},null);}})()")


# ---- the diff -------------------------------------------------------------------------------------------
def tids(n: dict, out: set | None = None) -> set:
    out = set() if out is None else out
    if n.get("tid"):
        out.add(n["tid"])
    for c in n.get("c", []):
        tids(c, out)
    return out


def innermost(cap: dict, k: str) -> list[str]:
    """The matches of selector k that hold no other match of it: the controls themselves, not a wrapper."""
    m = list(cap["matches"].get(k, []))
    for o in cap.get("outer", {}).get(k, []):
        m.remove(o)
    return m


def diff(web: dict, desktop: dict) -> dict:
    """web and desktop: {"tree", "matches", "outer"}. Selectors that match differently, parity, data-tids on one side.
    Parity counts the innermost matches: a wrapper around the one Send button (same aria-label) is not a second Send."""
    sel, parity = {}, []
    names = sorted(set(web["matches"]) | set(desktop["matches"]))
    for k in names:
        a, b = web["matches"].get(k, []), desktop["matches"].get(k, [])
        if a != b:
            sel[k] = {"web": a, "desktop": b}
        if k in SINGLE:
            for side, cap in (("web", web), ("desktop", desktop)):
                m = innermost(cap, k)
                if len(m) != 1:
                    parity.append(f"{k}: {len(m)} matches on {side} ({', '.join(m) or 'none'}), need 1")
    tw, td = tids(web["tree"]), tids(desktop["tree"])
    return {"selectors": sel, "parity": parity,
            "tids": {"web_only": sorted(tw - td), "desktop_only": sorted(td - tw)}}


def check(d: dict, expect: dict | None = None) -> list[str]:
    """Problems: every parity line, and with an expected diff every way this diff differs from it."""
    out = list(d["parity"])
    if expect is None:
        return out
    want = expect.get("selectors", {})
    for k in sorted(set(d["selectors"]) | set(want)):
        got = d["selectors"].get(k)
        if got != want.get(k):
            out.append(f"selector {k}: was {json.dumps(want.get(k))}, now {json.dumps(got)}")
    for side in ("web_only", "desktop_only"):
        a, b = set(expect.get("tids", {}).get(side, [])), set(d["tids"][side])
        if b - a:
            out.append(f"new data-tid {side.replace('_', ' ')}: {', '.join(sorted(b - a))}")
        if a - b:
            out.append(f"gone data-tid {side.replace('_', ' ')}: {', '.join(sorted(a - b))}")
    return out


# ---- skeletons with no matches: match them in jsdom ----------------------------------------------------------
JSDOM_DIR = Path(os.environ.get("WHOSAID_TEST_JSDOM_DIR") or Path.home() / ".cache" / "whosaid-test-jsdom")
BRIDGE = HERE.parent / "test" / "fixtures" / "stager-edit-dom" / "bridge.mjs"
BLANK = HERE.parent / "test" / "fixtures" / "compose-dom-diff" / "blank.html"


def rematch(trees: list[dict], sels: dict[str, str] | None = None, timeout: float = 60) -> list[dict]:
    """Run today's selectors on skeletons in jsdom (bun plus the DOM tests' jsdom), one result per tree.
    For a bare skeleton (an older structure probe) or a capture made before "outer" was recorded."""
    import shutil
    import subprocess
    if not shutil.which("bun") or not (JSDOM_DIR / "node_modules" / "jsdom").is_dir() or not BRIDGE.is_file():
        raise CaptureError("matching a skeleton needs bun and jsdom (the DOM tests' copy in "
                           "$WHOSAID_TEST_JSDOM_DIR or ~/.cache/whosaid-test-jsdom); install them, or capture again", 2)
    env = {**os.environ, "NODE_PATH": str(JSDOM_DIR / "node_modules")}
    stdin = "".join(json.dumps({"eval": match_in_dom_js(t, sels)}) + "\n" for t in trees)
    try:
        r = subprocess.run(["bun", str(BRIDGE), str(BLANK)], input=stdin, capture_output=True, text=True,
                           env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CaptureError(f"jsdom did not answer in {timeout:.0f}s", 2) from None
    out = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
    if len(out) != len(trees) or any("error" in o for o in out):
        raise CaptureError(f"jsdom could not match the skeleton: {(r.stderr or str(out))[-300:]}", 2)
    return [o["value"] for o in out]


def has_labels(n: dict) -> bool:
    return bool(n.get("al")) or any(has_labels(c) for c in n.get("c", []))


def load_baseline(path: Path = BASELINE) -> dict:
    return json.loads(path.read_text())


# ---- capture over a DevTools port -----------------------------------------------------------------------
class CaptureError(Exception):
    def __init__(self, msg: str, code: int = 6):
        super().__init__(msg)
        self.code = code


def http_json(port: int, path: str, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:  # noqa: BLE001 - any failure is "port down"
        raise CaptureError(f"cannot reach the DevTools port {port}: {e}") from e


def read_only_cdp(ws_url: str):
    """The transcript source's socket: it refuses every method but Runtime.evaluate."""
    import teams_live_transcript as tlt
    return tlt.ReadOnlyCDP(ws_url)


def capture(port: int, target: str | None = None, cdp=read_only_cdp, channel: bool = False) -> dict:
    """The first Teams page on the port whose compose footer reads back; channel=True: the first one that shows a
    channel, with or without an open box. Read-only."""
    ver = http_json(port, "/json/version") or {}
    engine = "Edg" if "Edg/" in (ver.get("User-Agent") or "") + (ver.get("Browser") or "") else "Chrome"
    pages = [p for p in http_json(port, "/json/list") if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    if engine != "Edg":  # a browser: only Teams tabs
        pages = [p for p in pages if ds.IS_TEAMS.match(p.get("url") or "")]
    if target:
        pages = [p for p in pages if target in (p.get("id") or "") or target.lower() in (p.get("title") or "").lower()]
    if not pages:
        raise CaptureError(f"no Teams page on port {port}" + (f" matching {target!r}" if target else ""))
    sels = selectors()
    expr = channel_js() if channel else capture_js(sels)
    seen = 0
    for p in pages:
        try:
            c = cdp(p["webSocketDebuggerUrl"])
        except Exception:  # noqa: BLE001 - a page that won't open is skipped
            continue
        try:
            r = c.ev(expr)
        except Exception:  # noqa: BLE001
            r = None
        finally:
            c.close()
        seen += 1
        if channel:
            count = r.get("count") if isinstance(r, dict) else None
            if count and (count.get("channel_pane") or count.get("thread_pane")):
                return {"side": "desktop" if engine == "Edg" else "web", "engine": engine,
                        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **r}
            continue
        if isinstance(r, dict) and r.get("footer"):
            return {"side": "desktop" if engine == "Edg" else "web", "engine": engine,
                    "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "selectors_hash": selectors_hash(sels), "editorInFooter": r.get("editorInFooter"),
                    "tree": r["tree"], "matches": r["matches"], "outer": r["outer"]}
    if channel:
        raise CaptureError(f"no channel is open in {seen} Teams page(s) on port {port}: open one first "
                           "(capture never clicks)", 1)
    raise CaptureError(f"no open compose box in {seen} Teams page(s) on port {port}: open a chat first "
                       "(capture never clicks)", 1)


def resolve_port(arg) -> int:
    v = arg if arg is not None else os.environ.get("WHOSAID_TEAMS_CDP_PORT") or DEFAULT_PORT
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise CaptureError(f"bad port {v!r}", 2) from None
    if not 0 < n < 65536:
        raise CaptureError(f"bad port {n}", 2)
    return n


def format_report(d: dict, problems: list[str], expect: bool = False) -> str:
    lines = []
    for k, v in d["selectors"].items():
        lines.append(f"differs  {k}: web {', '.join(v['web']) or 'none'} | desktop {', '.join(v['desktop']) or 'none'}")
    for side in ("web_only", "desktop_only"):
        if d["tids"][side]:
            lines.append(f"only {side.split('_')[0]:8} {', '.join(d['tids'][side])}")
    lines += [f"PROBLEM  {p}" for p in problems]
    lines.append("OK: no parity problem" + (", matches the baseline" if expect else "") if not problems
                 else f"FAIL: {len(problems)} problem(s)")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="whosaid teams compose-dom", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture", help="read one compose footer, read-only")
    c.add_argument("--port")
    c.add_argument("--target", help="a page id or a title substring")
    c.add_argument("--channel", action="store_true", help="read a channel page: every compose box and what is around it, "
                   "ids as opaque labels")
    c.add_argument("--out", help="write the capture here (else stdout)")
    d = sub.add_parser("diff", help="diff a web capture with a desktop capture")
    d.add_argument("web")
    d.add_argument("desktop")
    d.add_argument("--expect", help="a pair name in baseline.json")
    d.add_argument("--baseline", default=str(BASELINE))
    d.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "capture":
            cap = capture(resolve_port(a.port), a.target, channel=a.channel)
            text = json.dumps(cap, indent=1)
            if a.out:
                Path(a.out).write_text(text + "\n")
                print(f"compose-dom: {cap['side']} capture written to {a.out}", file=sys.stderr)
            else:
                print(text)
            return 0
        caps = []
        for f in (a.web, a.desktop):
            cap = json.loads(Path(f).read_text())
            if not isinstance(cap, dict) or not isinstance(cap.get("tree"), dict):
                raise CaptureError(f"{f} is not a compose capture (no tree)", 2)
            caps.append(cap)
        # A bare skeleton (no matches) or a capture from before whosaid recorded "outer": match its skeleton in
        # jsdom with today's selectors. A live capture's own matches are kept when it has both.
        todo = [i for i, c in enumerate(caps) if "matches" not in c or "outer" not in c]
        if todo:
            for i, m in zip(todo, rematch([caps[i]["tree"] for i in todo])):
                caps[i] = {**caps[i], **m, "selectors_hash": selectors_hash(selectors())}
                f = (a.web, a.desktop)[i]
                print(f"compose-dom: note: matched {f}'s skeleton in jsdom with today's selectors", file=sys.stderr)
        for f, cap in zip((a.web, a.desktop), caps):
            if not has_labels(cap["tree"]):
                print(f"compose-dom: note: {f} carries no aria-labels (an older structure probe), so the "
                      "selectors' aria-label arms cannot match on it", file=sys.stderr)
        if caps[0].get("selectors_hash") != caps[1].get("selectors_hash"):
            print("compose-dom: note: the two captures ran different stager selectors", file=sys.stderr)
        res = diff(*caps)
        expect = None
        if a.expect:
            pairs = load_baseline(Path(a.baseline)).get("pairs", {})
            if a.expect not in pairs:
                raise CaptureError(f"no pair {a.expect!r} in {a.baseline} (have: {', '.join(pairs)})", 2)
            expect = pairs[a.expect]["expect"]
        problems = check(res, expect)
        print(json.dumps({**res, "problems": problems}, indent=1) if a.json else format_report(res, problems, expect is not None))
        return 1 if problems else 0
    except CaptureError as e:
        print(f"compose-dom: {e}", file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
