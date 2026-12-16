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
Also used: visibility, footer_chip_names, title (drafts_stager.py).
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import html as htmllib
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
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drafts  # noqa: E402
import drafts_stager as ds  # noqa: E402

SWITCH = "WHOSAID_DRAFTS_SEND"
APPROVAL_WORDS = ("Use send, send it, send now, send N, send draft N, or send <exact draft ID>. "
                  "You can prefix yes or please and append to <exact staged destination>")
QUOTES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "‛": "'", "´": "'", "`": "'",
                       "“": '"', "”": '"', "‟": '"', "„": '"'})
LOG_REPAIR = ("Stop draft senders and back up .send-log.jsonl in the drafts directory. "
              "Restore the indicated record from a backup or remove that line only if you have "
              "confirmed nothing was pressed. See the send log repair steps in the README")
REAL_THREAD = re.compile(r"^(?:19:[^\s@]+@(?:thread\.(?:v2|skype|tacv2)|unq\.gbl\.spaces)|48:notes)$")
EXIT_UNCONFIRMED = 3
SNAPSHOT_FIELDS = ("app", "destination", "bodyHash", "attachments", "adapterHash", "body_file")
APPROVAL_HELP = "Pass --expect-hash and --expect-thread-id. Get both from whosaid drafts show ID --json"

_FOOT = ds._FOOTER_JS
JS_SEND_TARGETS = (_FOOT + ds._XY + f"const f=FOOT();if(!f)return [];return [...f.querySelectorAll({json.dumps(ds.SEND_GUARD)})]"
                   ".filter(b=>b.hasAttribute('data-track-thread-id'))"
                   ".map(b=>{const p=xy(b);return p?{...p,tid:b.getAttribute('data-track-thread-id')}:null}).filter(Boolean)")
MARKUP_TAGS = {"b": "strong", "strong": "strong", "i": "em", "em": "em", "code": "code", "pre": "pre",
               "ul": "ul", "ol": "ol", "li": "li", **{f"h{n}": f"h{n}" for n in range(1, 7)}}
JS_COMPOSE_STATE = (
    _FOOT + f"const e=ED();if(!e)return null;const ms={json.dumps(ds.MENTION_SEL)}, tags={json.dumps(MARKUP_TAGS)};"
    + f"const chips={json.dumps(ds.CHIP_SEL)}, controls={json.dumps(ds.ATTACH_SEL + ',' + ds.SEND_GUARD)};"
    + f"const remove={json.dumps(ds.CHIP_REMOVE_SEL)}, sendSel={json.dumps(ds.SEND_GUARD)};"
    + ds.JS_PALETTE
    + r"""
    const nodes=[...e.querySelectorAll('*')], ments=nodes.filter(n=>n.matches(ms));
    const neutral=new Set(['p','div','span','br','a']), markup=[], unexpected=[];
    // A picked @mention as Teams' compose editor holds it (#287, read-only probe of a live compose box, 2026-12):
    // <readonly class="skipProofing" itemtype="http://schema.skype.com/Mention" spellcheck="false"> holding one
    // <mention aria-label mri type> per word of the name, each plain text. Only that shape: any other attribute,
    // class, style, element or text in either refuses as before. Its name is its words joined by a space.
    const mentionType='http://schema.skype.com/Mention';
    const hasOnly=(n,names)=>[...n.attributes].every(a=>names.includes(a.name));
    const invisibleText=c=>c.nodeType===Node.TEXT_NODE && !c.textContent.replace(/[\s​⁠﻿]/g,'');
    const pillWord=m=>m.localName==='mention' && m.namespaceURI==='http://www.w3.org/1999/xhtml' &&
      hasOnly(m,['aria-label','mri','type']) && m.children.length===0 && !m.shadowRoot &&
      [...m.childNodes].every(c=>c.nodeType===Node.TEXT_NODE) && !!m.textContent.replace(/[\s\u200b\u2060\ufeff]/g,'');
    const teamsMention=r=>r.localName==='readonly' && r.namespaceURI==='http://www.w3.org/1999/xhtml' &&
      hasOnly(r,['class','itemtype','spellcheck']) && r.getAttribute('itemtype')===mentionType &&
      [...r.classList].every(name=>name==='skipProofing') && [null,'false'].includes(r.getAttribute('spellcheck')) &&
      !r.shadowRoot && !(r.parentElement && r.parentElement.closest(ms)) && r.children.length>0 &&
      [...r.childNodes].every(c=>invisibleText(c) || (c.nodeType===Node.ELEMENT_NODE && pillWord(c)));
    const teamsPill=n=>n.localName==='mention' && !!n.parentElement && teamsMention(n.parentElement) && pillWord(n);
    const mentionText=n=>teamsMention(n) ? [...n.children].map(m=>m.textContent).join(' ') : n.innerText;
    // The editor's own classes, each only on its tag. CKEditor's ck-link_selected and ck-code_selected mark the link
    // or inline code holding the caret (a draft that ends in one is staged that way); Teams desktop puts
    // skipProofing on every inline code span (read from a live compose box, 2026-12). Code gets them only outside
    // a code block.
    const editorClasses={span:['ck-list-bogus-paragraph'],a:['ck-link_selected'],p:['ck-placeholder'],
      code:['ck-code_selected','skipProofing']};
    const editorClass=(n,name)=>Object.hasOwn(editorClasses,n.localName) && editorClasses[n.localName].includes(name) &&
      !(n.localName==='code' && n.closest('pre'));
    const htmlNamespace='http://www.w3.org/1999/xhtml', svgNamespace='http://www.w3.org/2000/svg';
    const footer=FOOT();
    const fields=['textbox','searchbox','combobox','listbox','checkbox','radio','slider','spinbutton','switch'];
    const payload='[contenteditable],' +
      fields.map(role=>`[role~="${role}" i]`).join(',') + ',' +
      // "discard-draft" (the formatting toolbar's Discard button, live 2026-12) holds "card" but is no card
      '[data-tid*="subject" i],[data-tid*="card" i]:not(button[data-tid$="MessageCommands-discard-draft"]),' +
      '[data-tid*="reply" i]';
    const button='button,[role~="button" i]';
    const normalizeLabel=text=>text.trim().replace(/\s+/g,' ').toLowerCase();
    const labels=n=>[n.getAttribute('aria-label'),n.title,n.textContent].map(
      label=>normalizeLabel(label||''));
    const formatLabel='remove formatting';
    const iconLabels=new Set(['emoji','bold','italic','underline','strikethrough','clear all formatting',
      'font color','highlight','bulleted list','numbered list','insert link','blockquote','code block']);
    const formatting=n=>n.matches(button) &&
      labels(n).find(label=>label)===formatLabel &&
      !labels(n).slice(0,2).some(label=>/^remove\b/.test(label) && label!==formatLabel) &&
      !/remove(?![\s_-]*formatting)/i.test(n.getAttribute('data-tid')||'');
    // The formatting toolbar's own RemoveFormat and RemoveColumnRow buttons (live 2026-12: unlabeled, hidden) clear
    // formatting or a table row; they are not a chip's remove control. Their content is still checked as an icon.
    const toolbarRemove=n=>n.matches('button[data-tid$="MessageCommands-RemoveFormat"],' +
      'button[data-tid$="MessageCommands-RemoveColumnRow"]') && !!n.closest('[data-tid="simplified-formatting-toolbar"]');
    const removes=n=>!formatting(n) && !toolbarRemove(n) &&
      (n.matches(remove) || (n.matches(button) && labels(n).some(label=>/^remove\b/.test(label))));
    const generatedText = (n,pseudo,icons) => {
      const content=(getComputedStyle(n,pseudo).content||'').trim();
      if (!content || content==='none' || content==='normal') return false;
      // Chromium can serialize a quoted string with a separate accessibility label after a slash.
      const quoted=content.match(/^(['"])(.*?)\1(?:\s*\/\s*(['"]).*?\3)?$/s);
      if (!quoted) return true;
      const text=quoted[2].replace(/[\s\p{Cf}]/gu,'');
      // Private-use glyphs can serve as icons in controls. Other generated text is still content.
      return !!text && !(icons && /^\p{Co}+$/u.test(text));
    };
    const pictured = n => /\b(?:url|image-set)\s*\(/i.test(getComputedStyle(n).backgroundImage||'');
    const extraBesidesPicture = (n,icons=false,buttonSvg=false) =>
      !!n.shadowRoot || n.matches(payload) || removes(n) || (!buttonSvg && n.matches('[role~="img" i]')) ||
      ['::before','::after'].some(pseudo=>generatedText(n,pseudo,icons));
    const extra = (n,icons=false,buttonSvg=false) => extraBesidesPicture(n,icons,buttonSvg) || pictured(n);
    const blank = n => n.nodeType === Node.COMMENT_NODE ||
      (n.nodeType === Node.TEXT_NODE && !n.textContent.trim());
    // A selection can be present before its chip appears. Count it across all controls.
    const attachmentCounts=new Map(A.attachmentCounts);
    const allowedFileInput = n => {
      if (!n.matches('input[type="file" i]')) return false;
      const css=getComputedStyle(n);
      // 1px, but a zoomed window computes it fractional (0.992647px at devicePixelRatio 1.7, Q1169, as #297): within
      // 0.1px of 1px (0.9px to 1.1px) passes, a visible size never does. The clip's 1px edges get the same tolerance;
      // its top and left stay exactly 0.
      const onePx=v=>/^\d*\.?\d+px$/.test(v) && parseFloat(v)>=0.9 && parseFloat(v)<=1.1;
      const zero=v=>/^0(?:px)?$/.test(v);
      const rect=/^rect\(([^,()]+),\s*([^,()]+),\s*([^,()]+),\s*([^,()]+)\)$/.exec(css.clip);
      const clipped=['absolute','fixed'].includes(css.position) && onePx(css.width) && onePx(css.height) &&
        !!rect && zero(rect[1]) && (zero(rect[2]) || onePx(rect[2])) && (zero(rect[3]) || onePx(rect[3])) &&
        zero(rect[4]);
      if (!(css.opacity==='0' || clipped || ['hidden','collapse'].includes(css.visibility) || hiddenByDisplay(n))) {
        return false;
      }
      for (const file of n.files || []) {
        const count=attachmentCounts.get(file.name);
        if (!count) return false;
        attachmentCounts.set(file.name,count-1);
      }
      return true;
    };
    function hiddenByDisplay(n) {
      for (let node=n; node; node=node.parentElement) {
        if (getComputedStyle(node).display==='none') return true;
      }
      return false;
    }
    const unexpectedChild = (n, inspect) => {
      for (const child of n.childNodes) {
        const offender=inspect(child);
        if (offender) return offender;
      }
      return null;
    };
    // A button's icon as Teams draws it (live, 2026-12): a text-free span role=img that holds only svg elements.
    const iconImage = n => n.matches('span[role~="img" i]') && textFree(n) && n.children.length>0 &&
      [...n.childNodes].every(c => blank(c) || (c.namespaceURI===svgNamespace && c.localName==='svg'));
    const buttonContent = (n,labeled,icons,formatText) => {
      if (n.nodeType===Node.COMMENT_NODE) return null;
      if (n.nodeType===Node.TEXT_NODE) {
        const parent=n.parentElement;
        if (parent.matches('svg title,svg desc')) {
          return formatText && !blank(n) && normalizeLabel(n.textContent)!==formatLabel ? parent : null;
        }
        if (icons && parent.matches('span') && /^\p{Co}+$/u.test(n.textContent.trim())) return null;
        if (formatText) formatText.push(n.textContent);
        return labeled || blank(n) ? null : parent;
      }
      if (n.nodeType!==Node.ELEMENT_NODE) return n.parentElement;
      if (n.namespaceURI!==htmlNamespace && n.namespaceURI!==svgNamespace) return n;
      if (extra(n,icons,n.matches('svg') || iconImage(n))) return n;
      if (n.matches('input,select,textarea')) return labeled && !formatText && allowedFileInput(n) ? null : n;
      if (n.matches('img,image,iframe,frame,canvas,video,audio,embed,object,svg text,foreignObject,' +
          'script,style,template,a[href]') || n.localName.toLowerCase()==='feimage') return n;
      // Teams wraps a button's icon in a plain div; text in it still refuses below, as in a span.
      if (!labeled && !n.matches('span,div,svg,svg *')) return n;
      return unexpectedChild(n,child=>buttonContent(child,labeled,icons,formatText));
    };
    // Teams chrome around the editor that is never sent (seen on a live compose footer): the bottom toolbar's
    // hint text ("Shift+Enter starts a new line."), the gutter's avatar picture, and the editor's own helpers
    // beside it in the viewport (an empty card, a spelling layer, a <style>, a hidden screen-reader region).
    // Each is allowed only in that exact place and shape; anything else there still refuses.
    const BOTTOM='[data-tid="simplified-compose-bottom-toolbar"]', GUTTER='[data-tid="chat-pane-gutter-box"]';
    const VIEWPORT='[data-tid="compose-editor-viewport"]', HINT_PARENT='[data-tid="chat-pane-compose-message-footer"]';
    const helperTag=/^editor-(?:critique-card|undo-card|aria-handler|squiggler-[0-9a-f-]+)$/;
    const textFree = n => !n.textContent.trim();
    const plainBox = n => n.nodeType===Node.ELEMENT_NODE && n.namespaceURI===htmlNamespace &&
      n.matches('div,span') && !extraBesidesPicture(n);
    // A helper's own subtree (and its open shadow root, if any): text-free plain boxes only, no picture.
    const quietTree = root => [...root.querySelectorAll('*')].every(d =>
      (d.matches('style,slot') && !d.closest('svg')) || (plainBox(d) && !pictured(d))) && textFree(root);
    const editorHelper = n => {
      if (!helperTag.test(n.localName) || !n.parentElement || !n.parentElement.matches(VIEWPORT) ||
          !e.parentElement || e.parentElement!==n.parentElement || n.matches(payload) || removes(n) ||
          n.matches('[role~="img" i]') || pictured(n)) return false;
      if (n.shadowRoot && !quietTree(n.shadowRoot)) return false;
      if (n.localName==='editor-aria-handler') {
        // Its live regions hold announcement text (never sent): plain boxes with text only, nothing nested.
        return [...n.childNodes].every(c => blank(c) ||
          (plainBox(c) && !pictured(c) && !c.shadowRoot && c.children.length===0));
      }
      return quietTree(n);
    };
    const viewportStyle = n => n.matches('div') && n.parentElement && n.parentElement.matches(VIEWPORT) &&
      n.parentElement===e.parentElement && !extra(n) && n.children.length>0 &&
      [...n.childNodes].every(c => blank(c) || (c.nodeType===Node.ELEMENT_NODE && c.localName==='style'));
    const gutterPicture = n => n.closest(GUTTER) && plainBox(n) && pictured(n) && textFree(n) &&
      [...n.querySelectorAll('*')].every(plainBox);
    const childless = n => plainBox(n) && !pictured(n) && n.children.length===0;
    const sendLabel = n => childless(n) && !!n.parentElement &&
      [...n.parentElement.children].some(s => s!==n && s.matches(sendSel));
    // The keyboard hint after the compose column (live, 2026-12): a direct child box of the compose footer whose only
    // child box holds text-only plain boxes and at most one text-only button (not a control), nothing else.
    const hintBlock = n => {
      const box=n.children[0];
      if (!n.parentElement || !n.parentElement.matches(HINT_PARENT) || n.contains(e) || n.matches(payload) ||
          !n.matches('div') || !plainBox(n) || pictured(n) || n.children.length!==1 ||
          ![...n.childNodes].every(c => c===box || blank(c)) ||
          !box.matches('div') || !plainBox(box) || pictured(box) || box.matches(payload)) return false;
      const kids=[...box.children], buttons=kids.filter(k => k.matches(button));
      return kids.length>0 && buttons.length<=1 &&
        buttons.every(b => b.localName==='button' && b.children.length===0 && !b.matches(controls) && !extra(b)) &&
        [...box.childNodes].every(c => blank(c) || (c.nodeType===Node.ELEMENT_NODE && kids.includes(c))) &&
        kids.every(k => buttons.includes(k) || childless(k));
    };
    // The Teams desktop app's notice box (probed 2026-12, #278): the compose footer's child right after the gutter and
    // right before the box holding the editor. It always opens with a notice: a box (no role, or role=alert) > a box
    // > a text box, plain text plus at most one text-only role=button span. With a draft a group follows it: a
    // role=group box > one plain button > one text-only span. Only those two, in that order, are let through here;
    // the rest of the box (its dismiss icon button, anything else) goes through the usual checks.
    const untagged = n => n.nodeType===Node.ELEMENT_NODE && plainBox(n) && !pictured(n) && !n.shadowRoot &&
      !n.hasAttribute('data-tid') && !n.matches(controls);
    const textOnly = n => untagged(n) && n.children.length===0 && !textFree(n);
    const onlyChild = n => {
      const kids=[...n.childNodes].filter(c => !blank(c));
      return kids.length===1 && kids[0].nodeType===Node.ELEMENT_NODE ? kids[0] : null;
    };
    const noticeBox = n => n.matches('div') && untagged(n) && n.parentElement && n.parentElement.matches(HINT_PARENT) &&
      !n.contains(e) && !!n.previousElementSibling && n.previousElementSibling.matches(GUTTER) &&
      !!n.nextElementSibling && n.nextElementSibling.contains(e);
    const noticeText = n => n.matches('div') && untagged(n) && !textFree(n) &&
      [...n.childNodes].filter(c => c.nodeType===Node.ELEMENT_NODE).every((c,i) => i===0 &&
        c.matches('span[role="button"]') && textOnly(c));
    const notice = n => {
      const role=n.getAttribute('role');
      const inner=n.matches('div') && untagged(n) && (role===null || role==='alert') && onlyChild(n);
      const text=inner && inner.matches('div') && untagged(inner) && !inner.hasAttribute('role') && onlyChild(inner);
      return !!text && noticeText(text) && !text.hasAttribute('role');
    };
    const noticeGroup = n => {
      const b=n.matches('div[role="group"]') && untagged(n) && onlyChild(n);
      const s=b && b.localName==='button' && !b.hasAttribute('role') && !extra(b) && !b.matches(controls) &&
        !b.hasAttribute('data-tid') && onlyChild(b);
      return !!s && s.localName==='span' && !s.hasAttribute('role') && textOnly(s);
    };
    const noticeItem = n => {
      if (n.nodeType===Node.ELEMENT_NODE && n.parentElement) {
        const box=n.parentElement;
        if (n===box.firstElementChild && notice(n)) return null;
        if (n.previousElementSibling===box.firstElementChild && notice(box.firstElementChild) && noticeGroup(n)) {
          return null;
        }
      }
      return outside(n);
    };
    // A focus dummy from Fluent's focus library, Tabster (#287): it builds an empty <i> with tabindex, role=none,
    // data-tabster-dummy, aria-hidden=true and a 1px, near-transparent inline style (microsoft/tabster
    // src/DummyInput.ts), and moves it next to the focused region, so with a page attached one lands in the gutter.
    // Only that exact shape, empty and outside the editor, is chrome; any other attribute, a class, a child, text,
    // a picture or generated content still refuses.
    const dummyAttrs=new Set(['tabindex','role','data-tabster-dummy','aria-hidden','style']);
    const tabsterDummy = n => {
      if (n.localName!=='i' || n.namespaceURI!==htmlNamespace || n.childNodes.length>0 || !!n.shadowRoot ||
          [...n.attributes].some(a=>!dummyAttrs.has(a.name)) || !n.hasAttribute('data-tabster-dummy') ||
          n.getAttribute('role')!=='none' || n.getAttribute('aria-hidden')!=='true' ||
          !/^-?[01]$/.test(n.getAttribute('tabindex')||'') || extra(n)) return false;
      // 1px inline, but a zoomed window computes it fractional (0.992647px at devicePixelRatio 1.7, #297): within
      // 0.1px of 1px (0.9px to 1.1px) passes, a visible size never does.
      const css=getComputedStyle(n), opacity=parseFloat(css.opacity);
      const onePx=v=>/^\d*\.?\d+px$/.test(v) && parseFloat(v)>=0.9 && parseFloat(v)<=1.1;
      return opacity>=0 && opacity<=0.01 && onePx(css.width) && onePx(css.height);
    };
    // Teams' suggested replies (#297): a role=toolbar box with data-tid smart-replies-renderer, in the gutter. A
    // suggestion goes out only when pressed: the sender presses Send alone, and a pressed suggestion's text lands in
    // the editor, where the text check compares it with the draft. Inside the toolbar only Tabster dummies, plain
    // wrapper boxes and suggestion buttons holding text-only plain boxes pass; a link, picture, field, card, chip,
    // loose text or any other element still refuses.
    const smartReplies = n => n.matches('div[data-tid="smart-replies-renderer"][role="toolbar"]') &&
      !!n.parentElement && !!n.parentElement.closest(GUTTER) && !n.contains(e) && !n.matches(chips) && !extra(n);
    const suggestion = n => n.matches(button) && !n.matches('a,input,'+controls+','+chips) && !extra(n) &&
      !!n.textContent.trim() && [...n.querySelectorAll('*')].every(d => plainBox(d) && !pictured(d) &&
        !d.shadowRoot && !d.matches(button+','+chips) && !d.hasAttribute('data-tid') && !d.hasAttribute('role'));
    const smartItem = n => {
      if (blank(n)) return null;
      if (n.nodeType !== Node.ELEMENT_NODE) return n.parentElement;
      if (n.namespaceURI!==htmlNamespace) return n;
      if (tabsterDummy(n) || suggestion(n)) return null;
      if (n.matches('div,span') && untagged(n) && !n.hasAttribute('role')) return unexpectedChild(n,smartItem);
      return n;
    };
    // Inspect layout containers even beside the compose root. A toolbar can also hold draft content.
    const outside = n => {
      if (n === e || blank(n)) return null;
      if (n.nodeType === Node.TEXT_NODE) {
        const parent=n.parentElement;
        // hint text in the bottom toolbar: plain text in a plain box, never in a control
        if (parent && parent.closest(BOTTOM) && plainBox(parent) && !pictured(parent)) return null;
        // a text label beside the send button (the collapsed compose has no bottom toolbar)
        return parent && sendLabel(parent) ? null : parent;
      }
      if (n.nodeType !== Node.ELEMENT_NODE) return n.parentElement;
      if (n.namespaceURI!==htmlNamespace) return n;
      if (tabsterDummy(n)) return null;
      if (smartReplies(n)) return unexpectedChild(n,smartItem);
      if (editorHelper(n) || viewportStyle(n)) return null;
      if (gutterPicture(n) || hintBlock(n)) return null;
      if (noticeBox(n)) return unexpectedChild(n,noticeItem);
      // Chip IDs may include the filename. A standalone attachment control is not a chip.
      if (n.matches(chips) && !n.matches(button+',input,a')) return null;
      if (n.matches(button)) {
        const formatText=formatting(n) ? [] : null;
        const labeled=n.matches(controls) || formatText!==null;
        const names=labels(n);
        const icons=labeled || names.includes('emoji') || iconLabels.has(names.find(label=>label));
        if (extra(n,icons)) return n;
        const offender=unexpectedChild(n,child=>buttonContent(child,labeled,icons,formatText));
        const text=formatText && normalizeLabel(formatText.join(''));
        return offender || (text && text!==formatLabel ? n : null);
      }
      if (extra(n)) return n;
      if (n.matches('div,span,section,form')) {
        return unexpectedChild(n,outside);
      }
      return n;
    };
    const offender=footer && (extra(footer) ? footer : unexpectedChild(footer,outside));
    const outsideContent=!footer || !!offender;
    if(!footer){
      unexpected.push('content outside the editor (footer unavailable)');
    }else if(offender){
      // Never echo arbitrary attribute values or custom element names into the refusal.
      const outsideTags=new Set(['a','audio','button','canvas','circle','defs','desc','div','embed',
        'feImage','fieldset','filter','foreignObject','form','frame','g','i','iframe','image','img',
        'input','label','line','math','object','option','p','path','rect','script','section','select',
        'span','style','svg','symbol','template','text','textarea','title','use','video']);
      const tag=outsideTags.has(offender.localName) ? offender.localName : 'element';
      const roles=new Set([...fields,'alert','article','button','dialog','document','form','group',
        'heading','img','link','list','listitem','menu','menuitem','none','note','option','presentation',
        'region','status','tab','table','tabpanel','toolbar','tooltip']);
      const role=(offender.getAttribute('role')||'').toLowerCase().split(/\s+/).find(r=>roles.has(r));
      // where it sits, from a fixed list of Teams' own compose regions (never the page's own values)
      const regions=['compose-editor-viewport','simplified-formatting-toolbar','simplified-compose-bottom-toolbar',
        'chat-pane-gutter-box','chat-pane-compose-message-footer','message-pane-footer'];
      const where=regions.find(t=>offender.closest('[data-tid="'+t+'"]'));
      unexpected.push('content outside the editor (tag '+tag+', role '+(role||'none')+
        (where ? ', in '+where : '')+')');
    }
    for(const n of [e,...nodes]){
      const tag=n.localName, style=getComputedStyle(n), mention=n.closest(ms);
      const pspan=n===e?null:paletteSpan(n,ms);
      if((style.textDecorationLine+' '+style.textDecoration).includes('line-through')){
        unexpected.push('strikethrough');
      }
      const inline=(n.getAttribute('style')||'').trim();
      // Teams sets overflow:hidden on the editor itself; that one style, on that element, is chrome.
      if(inline && !pspan && !(n===e && inline.toLowerCase().replace(/\s+/g,'').replace(/;$/,'')==='overflow:hidden')){
        unexpected.push('styled '+tag);
      }
      if(n===e)continue;
      const codeLanguage=tag==='code' && n.parentElement.localName==='pre' &&
        n.classList.length===1 && /^language-.+$/.test(n.classList[0]);
      if(!codeLanguage && !pspan && !teamsMention(n) &&
         [...n.classList].some(name=>!editorClass(n,name) && !(n===mention && name==='mention'))){
        unexpected.push('class on '+tag);
      }
      if(!mention && !pspan && neutral.has(tag) && tag!=='a'){
        const parentStyle=getComputedStyle(n.parentElement);
        if(['fontWeight','fontStyle','color'].some(
            key=>style[key] && parentStyle[key] && style[key]!==parentStyle[key])){
          unexpected.push('styled '+tag);
        }
      }
      if(!neutral.has(tag)&&!Object.hasOwn(tags,tag)&&!teamsMention(n)&&!teamsPill(n)){
        unexpected.push(tag);
      }else if(Object.hasOwn(tags,tag)&&!n.closest(ms)){
        markup.push([tags[tag],n.textContent]);
      }
      if(n.hidden||style.display==='none'||style.visibility==='hidden'||
         (n.getAttribute('contenteditable')==='false'&&!n.closest(ms))){
        unexpected.push('hidden or embedded '+tag);
      }
    }
    const leftover=outsideContent || ments.length>0 || nodes.some(n=>n.matches('a[href]') ||
      (!neutral.has(n.localName) && !Object.hasOwn(tags,n.localName)));
    const colors=colorRuns(e,ms);
    return {text:e.innerText,rawText:e.textContent,links:nodes.filter(a=>a.matches('a[href]')&&!a.closest(ms))
      .map(a=>a.getAttribute('href')),mentions:ments.map(mentionText),markup,colors,unexpected,leftover};
    """)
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
    refused). Default false: stop."""
    def __init__(self, msg: str, code: int = 1, retry: bool = False):
        super().__init__(msg)
        self.code = code
        self.retry = retry


class Retry(str):
    """A refusal reason a re-stage can clear. A list of reasons is a retry only when every one is."""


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
        appr = {k: rec.get(k) for k in ("by", "words", "decision_id", "hash", "id", "threadId")}
        appr["file"] = os.path.abspath(a.approval_file)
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


def plain_approval(words: str, m: dict) -> bool:
    def normalize(value: str) -> str:
        return " ".join(unicodedata.normalize("NFC", value.translate(QUOTES)).casefold().split())

    words = normalize(words)
    if words.endswith("?"):
        return False
    suffix = " to " + normalize(m["to"])
    words = words.removesuffix(suffix)
    for prefix in ("yes ", "please "):
        if words.startswith(prefix):
            words = words.removeprefix(prefix)
            break
    return (words in ("send", "send it", "send now", "send " + normalize(m["id"]))
            or re.fullmatch(r"send (?:draft )?[0-9]+", words) is not None)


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
    if not isinstance(w, str) or not plain_approval(w, m):
        why.append(f"the approver's words are not a plain approval. {APPROVAL_WORDS}")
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
    elif not REAL_THREAD.match(tid):
        why.append(f"the recorded thread id {tid!r} is not a real chat id (19:...@thread.v2, 19:...@unq.gbl.spaces, "
                   "48:notes); a preview id is refused")
    why.extend(log_refusals(draft_id, appr["decision_id"], log))
    if m.get("status") == "sent":
        why.append("the draft is already sent")
    return m, why


# ---- a fleet outbox snapshot receipt (--snapshot) ------------------------------------------

SEND_N = re.compile(r"(?:^|\s)send (?:draft )?([0-9]+)(?:\s|$)")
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
    for k in SNAPSHOT_TEXT:
        if not isinstance(rec.get(k), str) or not rec[k].strip():
            refuse(f"the snapshot receipt has no {k}")
    if type(rec.get("number")) is not int:
        refuse("the snapshot receipt has no number")
    if rec["id"] != draft_id:
        refuse(f"the snapshot receipt is for {rec['id']}, not {draft_id}")
    if rec["app"] != "teams":
        refuse("the snapshot receipt must specify the Teams app")
    if not REAL_THREAD.fullmatch(rec["threadId"]):
        refuse(f"the snapshot receipt's thread is not a real Teams chat id. {APPROVAL_HELP}")
    words = rec["words"]
    if not plain_approval(words, {"to": rec["destination"], "id": draft_id}):
        raise SendRefused(f"the approver's words are not a plain approval. {APPROVAL_WORDS}")
    n = SEND_N.search(" ".join(words.translate(QUOTES).casefold().split()))
    if n and int(n.group(1)) != rec["number"]:
        refuse(f"the words say send {n.group(1)}, but the receipt is number {rec['number']}")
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
            "names": [x["name"] for x in atts]}


def snapshot_draft(snap: dict) -> dict:
    """The draft the sender works on, built from the snapshot only."""
    rec = snap["rec"]
    return {"id": rec["id"], "to": rec["destination"], "thread_id": rec["threadId"], "mentions": snap["mentions"],
            "pages": snap["names"], "snapshot": True}


def snapshot_approval(snap: dict) -> dict:
    """The approval echo: the shape a native whosaid receipt carries (see the README's snapshot contract)."""
    rec = snap["rec"]
    appr = {k: rec[k] for k in ("id", "hash", "by", "words", "decision_id")}
    appr.update(decision_id=appr["decision_id"].strip(), file=snap["file"])
    if "mentions" in rec:  # the chat binding is echoed whole or not at all
        appr.update(threadId=rec["threadId"], app=rec["app"], destination=rec["destination"],
                    bodyHash=rec["bodyHash"], mentions=snap["mentions"], attachments=snap["attachments"])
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

def _html_text(h: str) -> str:
    h = re.sub(r"<br\s*/?>|</(?:p|li|h\d|pre)>", "\n", h)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", h))


# characters Teams' compose box carries that render as nothing: nbsp, zero-width space/non-joiner/joiner,
# word joiner (Teams puts U+2060 before a mention's name) and BOM
INVISIBLE = "\u00a0\u200b\u200c\u200d\u2060\ufeff"


def squash(t: str) -> str:
    """Whitespace aside: every whitespace character (and nbsp/zero-width/word joiner) removed."""
    return re.sub(rf"[\s{INVISIBLE}]+", "", t or "")


def mention_name(t: str) -> str:
    """A mention's name as compared: invisible characters gone, whitespace runs one space, no leading @."""
    return re.sub(r"\s+", " ", re.sub(f"[{INVISIBLE[1:]}]", "", t or "")).strip().lstrip("@").strip()


class ComposeMarkup(HTMLParser):
    """Canonical formatting from the HTML the stager renders, in document order."""

    def __init__(self, html: str):
        super().__init__()
        self.stack: list[tuple[str, list]] = []
        self.elements: list[list] = []
        self.feed(html)
        self.close()
        for element in self.elements:
            element[1] = squash(element[1])

    def handle_starttag(self, tag, attrs):
        if tag in MARKUP_TAGS:
            element = [MARKUP_TAGS[tag], ""]
            self.stack.append((tag, element))
            self.elements.append(element)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_data(self, data):
        for _, element in self.stack:
            element[1] += data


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
    plain = ds.strip_mention_literals(md, mentions)
    h = ds.md_to_html(plain)
    links = [htmllib.unescape(x) for x in re.findall(r'<a href="([^"]*)"', h)]
    return {"text": "".join(mentions) + _html_text(h), "links": links, "mentions": mentions,
            "pages": pages, "markdown": md, "markup": ComposeMarkup(h).elements,
            "colors": ds.html_color_runs(h)}


def _short_hash(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()[:12]


def compare(want: dict, box: dict | None, chips: list[str] | None) -> list[str]:
    """Differences between the staged draft and the compose box; [] means identical."""
    if not box:
        return [Retry("no compose box found")]
    why = []
    # Formatting that differs only because the text changed (the box was cleared or typed in) is the page's,
    # so a re-stage can clear it; with the same text it is how the box renders the draft, every time (#291).
    page = Retry if squash(box.get("text")) != squash(want["text"]) else str
    if box.get("unexpected"):
        why.append("the compose box contains unexpected elements or formatting: " + ", ".join(box["unexpected"]))
    if [[tag, squash(text)] for tag, text in box["markup"]] != want["markup"]:
        why.append(page("the compose box formatting differs from the staged draft"))
    got_c, want_c = ds.color_runs(box.get("colors")), want.get("colors") or []
    if got_c != want_c:
        k = next((j for j in range(min(len(got_c), len(want_c))) if got_c[j] != want_c[j]),
                 min(len(got_c), len(want_c)))
        why.append(page(f"text colors differ: staged {len(want_c)} colored run(s), box {len(got_c)}, "
                        f"first difference at run {k + 1}"))
    # A refusal reaches logs, an outbox and relays, so it names the mismatch (counts, the first differing
    # position, short hashes of the whitespace-free text) and never the draft's text, links or mentioned people.
    if squash(box.get("text")) != squash(want["text"]):
        a, b = squash(want["text"]), squash(box.get("text"))
        i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
        why.append(Retry(f"the compose box text differs from the staged draft at character {i} "
                         f"(staged {len(a)} chars sha256 {_short_hash(a)}, box {len(b)} chars sha256 {_short_hash(b)})"))
    got_l, want_l = sorted(box.get("links") or []), sorted(want["links"])
    if got_l != want_l:
        missing = sum((Counter(want_l) - Counter(got_l)).values())
        extra = sum((Counter(got_l) - Counter(want_l)).values())
        why.append(Retry(f"links differ: staged {len(want_l)}, box {len(got_l)} "
                         f"({missing} staged link(s) not in the box, {extra} box link(s) not staged)"))
    got_m = [mention_name(x) for x in box.get("mentions") or []]
    want_m = [mention_name(x) for x in want["mentions"]]
    if got_m != want_m:
        k = next((j for j in range(min(len(got_m), len(want_m))) if got_m[j] != want_m[j]),
                 min(len(got_m), len(want_m)))
        why.append(Retry(f"mentions differ: staged {len(want_m)}, box {len(got_m)}, "
                         f"first difference at mention {k + 1}"))
    if chips is None:
        if want["pages"]:
            why.append(Retry("can't find the compose box's attachments"))
    else:
        if len(chips) != len(want["pages"]):
            why.append(Retry(f"attachment chips differ: staged {len(want['pages'])} page(s), "
                             f"box has {len(chips)} chip(s)"))
        else:
            miss = ds.unmatched(want["pages"], chips)
            if miss:
                why.append(Retry(f"no chip for {', '.join(os.path.basename(x) for x in miss)}"))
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


async def run(a, m: dict, want: dict, appr: dict, attempt: dict) -> dict:
    snapshot = bool(m.get("snapshot"))
    tid, h = m["thread_id"] if snapshot else appr["threadId"], appr["hash"]
    recheck = recheck_snapshot if snapshot else check_current_draft
    recheck(m, appr, want)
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
                                  "(the sender never raises it)", retry=True)

            attachment_counts = Counter(os.path.basename(path) for path in want["pages"])
            compose_state = ds.op("compose_state", JS_COMPOSE_STATE, attachmentCounts=list(attachment_counts.items()))

            async def diff() -> list[str]:
                box = await c.ev(compose_state)
                chips = await c.ev(ds.op("footer_chip_names", ds.JS_FOOTER_CHIP_NAMES))
                return compare(want, box, chips)

            async def refusal_retry(why: list[str]) -> bool:
                # A box that differs because the draft already went out (sent by hand) is never a retry:
                # a re-stage and send would post it twice (#291)
                if not retryable(why):
                    return False
                seen = await own_matches(c, want["markdown"])
                return not (seen["ids"] or seen["no_id"])

            why = await diff()
            if why:
                raise SendRefused("the compose box is not the staged draft: " + "; ".join(why),
                                  retry=await refusal_retry(why))
            # Your messages that already read as this draft, before the attempt line: a stale copy is not the send.
            before = await own_matches(c, want["markdown"])
            title = await c.ev(ds.op("title", "return document.title"))
            base ={"id": m["id"], "chat": m["to"], "thread_id": tid, "hash": h, "target": target, "title": title}
            m = recheck(m, appr, want)
            rec = {"event": "attempt", "id": m["id"], "decision_id": appr["decision_id"],
                   "attempt_id": uuid.uuid4().hex, "at": drafts.now(), "pid": os.getpid(), "chat": m["to"],
                   "thread_id": tid, "hash": h, "approval": appr}
            if snapshot:
                rec["snapshot"] = a.snapshot_meta
            else:
                drafts._event(m, "send-attempt", approval=appr, hash=h)
            # Keep the final page checks adjacent to dispatch. All draft reads and hashing are above.
            # Recheck the attempts after the page checks, immediately before writing one.
            why = await diff()
            if why:
                raise SendRefused("the compose box changed: " + "; ".join(why), retry=await refusal_retry(why))
            if not await c.ev(ds.op("send_hit", JS_SEND_HIT, x=btn["x"], y=btn["y"], tid=tid)):
                raise SendRefused("the Send control no longer matches the approved chat or is covered. "
                                  "Check the chat and get fresh approval")
            why = log_refusals(m["id"], appr["decision_id"], read_log())
            if why:
                raise SendRefused("; ".join(why))
            if a.dry_run:
                return {**base, "ok": True, "result": "dry-run", "sent": False, "would_press": btn}
            try:
                append_log(rec)
            except OSError as exc:
                raise SendRefused(f"Could not write the send attempt. Nothing was pressed. {LOG_REPAIR}: {exc}") from exc
            try:
                if not snapshot:
                    drafts.save(m)
                check_signalled()  # a signal in the sync steps above only recorded itself: stop before the press
            except (OSError, drafts.SendInterrupted) as exc:
                try:
                    append_log({"event": "aborted", "id": m["id"], "attempt_id": rec["attempt_id"],
                                "at": drafts.now(), "reason": "draft save failed before press"})
                except OSError as log_error:
                    raise SendRefused(f"Draft save failed. Nothing was pressed. Restore writable storage. "
                                      f"Remove the attempt with attempt_id {rec['attempt_id']} using the repair "
                                      f"steps. {LOG_REPAIR}: {exc}; could not record the abort: {log_error}") from exc
                raise SendRefused(f"Draft save failed. Nothing was pressed. The attempt was cleared. "
                                  f"Fix the save error, then retry: {exc}") from exc
            attempt.update(base, attempt_at=rec["at"], approval=appr)
            await c.press(btn["x"], btn["y"])
            out = await confirm(c, want["markdown"], compose_state, before)
            return {**base, **out, "attempt_at": rec["at"], "approval": appr}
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


def finish(m: dict, out: dict, appr: dict) -> None:
    ev = "sent" if out["result"] == "sent" else "unconfirmed"
    append_log({"event": ev, "id": m["id"], "at": drafts.now(), "box_emptied": out.get("box_emptied"),
                "message_shown": out.get("message_shown"), **({"mid": out["mid"]} if out.get("mid") else {}),
                **({"via": "snapshot"} if m.get("snapshot") else {})})
    if m.get("snapshot"):
        return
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
    p.add_argument("--expect-mentions")
    p.add_argument("--snapshot", action="store_true")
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


def snapshot_inputs(a) -> tuple[dict, dict, dict]:
    """(draft, want, approval) for --snapshot: everything from the receipt, nothing from the draft store."""
    if not a.approval_file:
        raise SendRefused("--snapshot needs --approval-file (the snapshot receipt)", 2)
    if any(v is not None for v in (a.approved_by, a.approval_words, a.decision_id,
                                   a.expect_hash, a.expect_thread_id, a.expect_mentions)):
        raise SendRefused("pass --approval-file or the approval flags", 2)
    snap = read_snapshot(a.id, a.approval_file)
    why = snapshot_preflight(a.id, snap, read_log())
    if why:
        raise SendRefused("not sending: " + "; ".join(why))
    m, appr = snapshot_draft(snap), snapshot_approval(snap)
    a.snapshot_meta = {k: snap["rec"][k] for k in ("approval", "number", "version")}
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
    """Await coro so SIGTERM and SIGHUP stop the send wherever they land (#300). drafts.send_signal_handlers raises
    from the signal handler, which runs in whatever frame is current: inside websockets' data_received (a protocol
    callback) the exception was caught there, so the signal became "browser connection closed" or "sent 1011" or was
    lost and the send went on. Here the handler raises nothing: it records the signal, which run() checks right
    before the press, and cancels the task from the loop (unless that check already raised), which then raises the
    same SendInterrupted. The sender's
    own handlers are put back afterwards."""
    loop, task = asyncio.get_running_loop(), asyncio.current_task()
    sigs = (signal.SIGTERM, signal.SIGHUP)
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
        m, why = preflight(a.id, appr, ws, read_log())
        if why:
            raise SendRefused("not sending: " + "; ".join(why), retry=retryable(why))
        want = None
    appr["session"] = os.environ.get("CLAUDE_CODE_SESSION_ID") or None
    try:
        out = asyncio.run(interruptible(run(a, m, want if want is not None else expected(m, appr), appr, attempt)))
        if not a.dry_run:
            finish(m, out, appr)
        return out
    except (Exception, KeyboardInterrupt) as exc:
        if not attempt:
            raise
        out = {**attempt, **drafts.send_error(str(exc) or type(exc).__name__, exit_code=EXIT_UNCONFIRMED)}
        try:
            finish(m, out, appr)
        except Exception as finish_error:
            # The synced attempt is sufficient to block retries even if outcome bookkeeping failed.
            print(f"drafts_sender: could not record unconfirmed outcome: {finish_error}", file=sys.stderr)
        return out


def main(argv: list[str] | None = None) -> int:
    attempt: dict = {}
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
    if out.get("error"):
        print(f"drafts_sender: {out['error']}", file=sys.stderr)
    print(json.dumps(out))
    return out.get("exit", 0)


if __name__ == "__main__":
    sys.exit(main())
