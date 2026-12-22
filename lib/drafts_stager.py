#!/usr/bin/env python3
"""
drafts_stager.py: the built-in stager for `whosaid drafts stage` (GitHub issue #168).

Opens a chat in the Teams web app, pastes draft.md as rich text and attaches pages, without taking the
user's focus (--focus, or WHOSAID_STAGER_FOCUS=1, brings the tab to the front at the end), in a Chromium browser started with --remote-debugging-port (the port `whosaid record
--browser` uses). It NEVER sends: no Enter/Return key event is ever dispatched (one choke point,
CDP.send, raises on it), and no click lands on anything that looks like a send button (click()
hit-tests the point first). Ported from the proven teams-draft stage.ts.

Usage (the contract in lib/drafts.py):
  drafts_stager.py --chat NAME --md FILE [--attach PAGE ...] [--mention NAME ...]
                   [--replace --only-these-attachments] [--new-chat] [--tab ID]
                   [--cdp-port N] [--bypass-outbox] [--app-only]
                   [--replace-if-box-md FILE [--replace-if-box-mention NAME ...] [--replace-if-box-attach FILE ...]]
Port: --cdp-port N, else $WHOSAID_CDP_PORT, else the Teams desktop app's port ($WHOSAID_TEAMS_CDP_PORT,
default 9333) when it answers as Edg/ (app mode: picks the chat window, never opens a tab) and holds the --tab
if one is given (Q1109: a --tab the app doesn't list is the browser's), else $WHOSAID_BROWSER_CDP_PORT or 9222
(browser mode). Q849: a --tab goes to the endpoint that lists it, an explicit port included (a stderr note says so).
With no --tab and the app's port down, the app is first started or relaunched with its port (lib/teams_launch.py:
never while Teams has its mic in use; $WHOSAID_TEAMS_RELAUNCH=0 turns it off, $WHOSAID_TEAMS_RELAUNCH_WAIT bounds
the wait, default 30 s), and a fall to the browser says why on stderr. Refuses (exit 2) unless $TEAMS_OUTBOX_LOCK
names an existing path (`drafts stage` sets it), unless --bypass-outbox.
--app-only (#302): the port must be the Teams desktop app (every fallback to 9222 above, an explicit port
that is not the app, and a --tab the app doesn't list are exit 1 reason no_app); nothing is touched. A down app
port is relaunched first, as above (Q849).
--replace-if-box-md FILE (#302; implies --replace, not with --edit-sent): the earlier stage's body. Right before
clearing, a compose box holding text or chips is read (op compose_state) and compared with FILE as the sender compares a
box with its draft (text, links, mentions and markup; chips need not match; --replace-if-box-mention names the
earlier mentions, --replace-if-box-attach its attachment files). Equal: cleared and staged. Different, or the
read fails: exit 1 reason box_not_ours, nothing cleared, and the message gives only counts and short hashes,
never the box text. An empty box just stages. --replace together with it stays conditional.
--only-these-attachments (needs --replace, else exit 2): after clearing the text, every attachment chip
already in the COMPOSE ROOT is removed (its remove control, a real click, hit-tested to be inside the
root; at most chips+1 clicks, each must lower the count) and 0 must remain (else exit 1) before the
--attach pages go in. The compose root is the nearest ancestor of the editor that also holds the Attach
button; history attachments outside it are never touched. If the root can't be found: a draft without
--attach pages skips the removal with a stderr warning, one with pages exits 1. Without the flag,
existing chips stay. After an upload the chips inside the root must have grown by the number of files
and each file name must show inside the root; "attachments" in the output is the measured chip count.
A global deadline (270s, $WHOSAID_STAGER_DEADLINE) turns a hang into exit 1 "timed out during <step>".
PEOPLE GO THROUGH NEW MESSAGE (Q896): a group NAME ("A, B" / "A, B and C", split_members), or any NAME with
--new-chat, is opened with "New message" (formerly "New chat"): each person is typed in the To picker, the
suggestion whose first line is that name exactly is picked (none: exit 1 "no person named"; several: exit 1
ambiguous) and the To field must then show a chip with it. Teams itself then shows the chat these people
already have (an unnamed group with exactly these members, or the 1:1), else a new one; the stager reads the
open thread id until two reads agree: a real id means the existing chat (the output adds "existing_chat": true
and that "thread_id"), a "19:preview-" id a new one (no thread id reported). The top search box and the rail
are not used for people, so a group with no chat yet is started instead of "no chat named". A --thread-id the
picked chat doesn't carry is a stderr note, not a stop: the To chips name the people. Before clearing and before
pasting, the open thread id must still be the one Teams showed (else exit 1).
--only-new-chat (#315; needs --new-chat, no --thread-id): stage only when Teams shows the people as a new chat
(a 19:preview- id after the To picks); a chat they already have is exit 1 reason chat_exists and no id at all is
exit 1, both before the compose box is touched. The output adds "new_chat": true.
--group-name NAME (needs two or more people): after the chips, presses "Add group name and create a new group
chat" and types NAME into the Group name box, so Teams starts a NEW group even when these people already have
one; an existing (non-preview) chat showing after that is exit 1. The output adds "group_name".
A single NAME without --new-chat (a 1:1 or a titled chat) is looked up in the left rail ("See more" paged
(#226) or a collapsed section opened, #223), then Teams search; when neither has it, it falls back to New
message to NAME as a person instead of giving up (exit 1 only when that fails too).
ONE PERSON, BY ID FIRST (Q1109): a directory-style name "Last, First (Org, Role)" is one person (split_members
never splits inside parentheses and joins "Last" back to "First (...)"), and a --thread-id ending
@unq.gbl.spaces is a 1:1 whatever the label says, so neither goes the group (New message) way. With a thread id
the chat is found by that id first: the rail row carrying it, then (browser mode only; the Teams app is never
navigated) the tab goes to the Teams deep link <teams host>/l/chat/<thread id>/0, which must show that id and
a title naming NAME (the id with another title: exit 1); when it doesn't open the chat, a stderr note and
Teams search by label follow.
--mention NAME (repeatable) makes REAL @mentions. PLACEMENT RULE: mentions go at the START of the
message, in the given order, each followed by one space, before the pasted body. A literal `@NAME` in
the draft text is stripped from the pasted text (html and plain, plus one blank after it) so it isn't
duplicated; so is @FIRST when exactly one --mention has that first name. An @Name left in the prose
(outside code) that no --mention covers is exit 2 before the browser is touched: it would paste as plain
text and nobody would be mentioned. Each mention: type "@NAM" with Input.insertText and the last letter as a real key event (the
picker only filters on key events, #183), wait for the suggestion list, click the
option whose first line is NAME exactly (whitespace normalised; several: exit 1 ambiguous; never Enter),
looking only inside the @ list (#autocomplete-picker-list), never at an option elsewhere on the page, and
clicking only once the point it clicks hits that option (else exit 1 "... is covered", the query taken
back, nothing clicked; #277), then check the compose box gained one mention element. A NAME with a one-letter word ("Ana B") gets a
second query without it ("@Ana") when the full one lists nobody, still picking "Ana B" exactly; the last query
is the first word alone (the first name; one-letter words skipped), since the list can show a person only for
that (#310). Only rows the list shows can be told apart: a NAME found by a shorter query is named on stderr and in the output's
mentions_by_shorter_name, to check before sending. A query that finds nobody is taken back before the next (Escape,
then one Backspace at a time, only while the box still holds some of the query: Teams can drop a key), and the box must then
read as it did before it. The new mention must read NAME. None left: exit 1 "no mention suggestion for NAME", after clearing the compose box (and saying so if it
didn't clear). Mentions are inserted after any --replace clearing and before the paste (why not body
first: the "Why mentions go before the body (#221)" comment in stage()).
HANDS OFF (#221): before its first keystroke in the compose box (or the edit box) the stager prints
"hands off Teams: don't press Enter or Send ..." to stderr and raises a macOS notification (osascript,
best effort; WHOSAID_STAGER_NOTIFY=0 turns it off). Typing mentions takes seconds each, and an Enter or
Send meanwhile sends what is in the box so far. Between mention steps, before a "no mention suggestion",
and before the paste it re-reads the box: fewer mention elements than it inserted, an empty box after
it typed, or a box shorter than the @query just typed into it, stops it with exit 1 "compose box emptied mid-stage; check the chat, it may have been sent",
with no clean-up and no retry hint (staging again would build on top of a sent stub). A box that holds something
else than the stage's own text and @query (someone typed in it) stops it with exit 1 and is left as it is (#310).

--edit-sent --match-file F (#176): edit one of YOUR messages already in the chat instead of composing.
Finds the own message whose text matches F (same rule as `drafts mark-sent --check`; none: exit 1, several:
exit 1 ambiguous), hovers it, clicks its "More options", then the "Edit" menu item, waits for the edit box
(an editor that is not the compose box), clears it and pastes --md. If the edit box reads empty right after
the paste, the edit box inside the message item is re-read for up to 0.8 s (#221); still empty: exit 1
"... check the edit box in Teams: if the new text is there, save it, if not, Esc cancels the edit". It never saves: no Enter, and in this
mode a click on a Done/Save control is refused too. Messages from others after it in the chat view stop
it (exit 1) unless --allow-newer (#209). Not combinable with --attach/--mention/--replace/--new-chat (exit 2). Output: {"sent": false, "saved": false, "edit": true, "chat", "chars", "links"}.

LINK PREVIEWS: Teams web adds an automatic preview card to the compose box when the pasted draft holds a URL,
and the sender then refuses it or sends the card. After the paste and the attachments the stager waits up to
$WHOSAID_STAGER_PREVIEW_WAIT seconds (default 3, scaled by $WHOSAID_STAGER_TIME_SCALE; 0 = look once, no wait) for a
card (none is waited for when the draft has no URL), then presses every "Remove URL Preview" control inside the
compose FOOTER with a real mouse press (hit-tested to still be that control, inside the footer and never inside a
sent message, [data-tid="chat-pane-item"]). Teams can add the card late or re-add one, so after a removal it
looks once more after a short wait. A card still there at the end is exit 1 "a link preview is still in the
compose box". Nothing else is ever pressed by this step.
MENTIONS NEVER PICK AN "ADD SOMEONE" ROW: a --mention NAME that reads like "Add someone to the chat" is exit 2.

Output: the last stdout line is {"sent": false, "chat": <title>, "chars": n, "links": n,
"attachments": n, "mentions": n, "previews_removed": n, "surface": "app"|"browser", "target": <targetId of the
page staged into>}. Errors go to stderr, exit 1; usage errors exit 2. A refusal the caller acts on also prints a
last stdout line {"sent": false, "reason": R}, R one of no_app (--app-only and no app), box_not_empty (a full
box without --replace), box_not_ours (--replace-if-box-md and a box that is not the earlier stage) and chat_exists
(--only-new-chat and a chat these people already have).
"mentions_by_shorter_name": [NAME] is added when the @ list had a mentioned person only for a shorter query (#310).
Runtime dep: websockets (`uv run --with websockets`). Poll intervals scale by
$WHOSAID_STAGER_TIME_SCALE (float, default 1; tests use a small one).

FAKE-CDP CONTRACT (frozen; wave 2 extends it). Every Runtime.evaluate expression starts with
`/*op:NAME*/` followed by `/*args:JSON*/` (the JSON of the op's arguments, "*/" escaped as "*\\/",
so it stays valid JSON). A fake dispatches on NAME. Ops and their return values:
  rail_find    args {name, id, alts, all} {"total": n treeitems in the left rail, "matches": [{x,y,name,id}]: the
                                  RENDERED (non-zero size) row whose tree value ends in "|<id>" (or is id; a row
                                  holding other rows never borrows a child's), else rows whose first line is one
                                  of alts (case and spacing aside; label_alts(name): the member list in any order,
                                  full or first names, Teams' "A and B" short titles), the one named name exactly
                                  winning unless all is true; id = the row's own thread id or null}
  rail_more    {}                 [{x,y,w,label,expanded,page,rows}] the rail's "See more"/"See less" controls
                                  (#223); page = a load-next-page treeitem, rows = the rail's treeitem count (#226)
  title        {}                 document.title (string)
  editor_ready {}                 bool, the compose box exists
  compose_len  {}                 int, trimmed innerText length of the compose box, U+200B/200C/200D/2060/FEFF dropped
  compose_text {}                 string, the compose box's innerText (read around each @query, #310)
  editor_focus {}                 null
  compose_state args {attachmentCounts} the compose box as `drafts send` reads it ({text, links, mentions, markup,
                                  colors, unexpected}); only with --replace-if-box-md and a non-empty box (#302)
  visibility   {}                 document.visibilityState: a "hidden" tab is activated before the rail
                                  click (#174), then the user's front app is put back
                                  (WHOSAID_STAGER_RESTORE_FRONT=0 turns that off)
  editor_select {}                null, selects the compose box contents with a range
  paste        {html, plain}      {"len": int, "links": int} after a synthetic paste event
  search_box   {}                 {x,y} of the search box, or null
  search_find  {name, id, alts}   {"total": n options, "matches": [{x,y,name}]: data-tid holding id, else first line in alts}
  hit_test     {x, y, sel}        bool, true when the element at x,y is (inside) a match of the CSS selector
                                  sel (SEND_GUARD: real send controls only, not the Attach button)
  attach_btn   {}                 {x,y} of the Attach files button, or null
  menu_upload  {}                 {x,y} of the "Upload from this device" menu item, or null
  chip_seen    {name}             LEGACY, unused: page-wide "name appears anywhere" (the old, unsound check)
  caret_end   {}                 null, puts the caret at the end of the draft
  final        {}                 {"len": int, "links": int}
  color_runs   {}                 [[slots, text]] every text node of the compose box outside mentions, slots
                                  "font/highlight" of its nearest palette spans ("/" uncolored); only run when
                                  the draft has text color (#283)
Wave 2 ops:
  root_chip_removers {}           [{x,y}] remove control of each attachment chip INSIDE the compose root
  root_chip_names {}              [str] one text per attachment chip inside the compose root (null: no root)
  footer_chip_names {}            [str] the same, in the compose footer (message-pane-footer), for a chip
                                  that re-renders outside the root once its upload finishes
  in_root      {x, y}             bool, the element at x,y is inside the compose root
  focus_is     {sel}              bool, document.activeElement is (inside) the first match of sel
  chip_removers {}                LEGACY, unused: removers page-wide (the old, over-broad query)
  new_chat_btn {}                 {x,y} of the New chat control, or null
  people_picker {}                {x,y} of the To input, or null
  people_find  {name}             {"total": n, "matches": [{x,y}]} suggestion rows, first line == name
  to_chip      {name}             bool, the To field shows a recipient chip with that name
  group_name_toggle {}            {x,y} of the "Add group name" control in a new message, or null (Q896)
  group_name_box {}               {x,y} of the Group name input, or null
  group_name_value {}             the Group name input's value, or null
  mention_count {}                int, mention elements in the compose box
  last_mention {}                 string, the name of the compose box's last mention ("": none)
  mention_find {name}             {"total": n, "matches": [{x,y}]} like people_find, options inside
                                  #autocomplete-picker-list only (#277)
  mention_hit  {x, y, name}       bool, the element at x,y is (inside) that list's option named name
  preview_find {}                 {"total": n, "xy": [{x,y}]} "Remove URL Preview" controls in the compose footer,
                                  never inside a chat-pane-item (null: none; a fake may omit the op)
  preview_hit  {x, y}             bool, the element at x,y is (inside) such a control
Channel ops (--channel-target, #317; the JavaScript is in teams_channel_target.py):
  channel_page {}                 what is open: channel rows, panes, text boxes, the box's buttons and the channel ids
                                  they carry, the open thread's messages. Read only; page_problems() judges it
  channel_row  {id}               [{x,y,name,team,selected}] the list's rows for that channel id under a team, one
                                  match scrolled into view
  channel_close_replies {}        {open: n, buttons: [{x,y}]} open thread panes and the buttons that close them
  channel_open_replies {root}     {roots: n, buttons: [{x,y}]} the root post, and the button that opens its replies
Wave 3 ops (--edit-sent):
  own_msgs     {}                 [{text}] your messages rendered in the chat, oldest first (the sender's own op adds mid)
  msg_more     {key}              null when none of your messages starts with key, else scrolls it into view and
                                  returns {"at": {x,y} of its body, "more": {x,y} of its "More options" or null}
  menu_item    {label}            {x,y} of the menu item whose first line is label, or null
  newer_others {key}              int, chat items after our message's item with a message and none of ours
                                  (-1 no such message, 0 when the view has no chat items)
  edit_ready   {}                 {"editors": n edit boxes (editors outside the compose root), "text": str}
  edit_len     {}                 int, trimmed text length of the one edit box (-1 when not exactly one)
  edit_select  {}                 null, selects the edit box contents with a range
  edit_paste   {html, plain}      {"len": int, "links": int} after a synthetic paste into the edit box
  edit_color_runs {}              as color_runs, for the edit box (only when the draft has text color)
  edit_check   {}                 {"len": int, "links": int} of the edit box inside the message item (else the one
                                  edit box), re-read after a paste that read empty (#221); len -1 when none
(caret_end also means: the compose box has focus with the caret at its end.)
Other CDP calls: Target.getTargets, setDiscoverTargets, createTarget, attachToTarget, detachFromTarget,
activateTarget, Page.enable/bringToFront/setInterceptFileChooserDialog, DOM.enable/getDocument/
querySelector/setFileInputFiles, Input.dispatchMouseEvent/dispatchKeyEvent/insertText.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html as htmllib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teams_channel_target as tct  # noqa: E402

# Anchored to the URL's host: a Teams URL inside another page's path or query must not match.
IS_TEAMS = re.compile(r"^https://teams\.(cloud\.)?microsoft(\.com)?(:\d+)?/", re.I)
TEAMS_URL = "https://teams.cloud.microsoft/"


# ---- selectors: CHECKED = matched on a signed-in Teams web tab (read-only probe, 2026-11-06);
# UNVERIFIED = still a guess (needs typing or an attachment to appear) ------

# Real send controls only. NOT a substring match: the Attach button is data-tid
# sendMessageCommands-FilePicker and must stay clickable. CHECKED: the real Send button is
# data-tid sendMessageCommands-send, aria-label "Send"; the Attach button does not match.
SEND_TIDS = ("sendMessageCommands-send", "newMessageCommands-send", "send-button")
SEND_GUARD = ",".join([f'[data-tid="{t}"]' for t in SEND_TIDS]
                      + ['[aria-label="Send" i]', '[aria-label^="Send (" i]', '[aria-label^="Send message" i]'])
# PROVEN on real Teams (stage.ts) and CHECKED: the editor, and the Attach button. The compose root is derived from
# these two only: the nearest ancestor of the editor that also contains the Attach button.
EDITOR_SEL = '[data-tid="ckeditor"], [contenteditable=true][role=textbox]'
ATTACH_SEL = '[data-tid=sendMessageCommands-FilePicker],[data-tid=newMessageCommands-FilePicker]'
# One attachment chip, and its remove control inside it. Only ever queried INSIDE the compose root.
# PROVEN on real Teams (2026-11-06): each chip is a role=group (aria-label = file name) directly under
# data-tid=file-well; its remove control is button[aria-label="Remove attachment"]. The rest are UNVERIFIED guesses.
# PROVEN in the Teams desktop app (2026-12-01, #249): a video upload is not a direct child of the file well
# but [data-tid="file-well"] > [data-tid="file-preview-root"] > [data-tid="file-chiclet-<file name>"] (role=group,
# aria-label "100 % uploaded of <name>. 1 of 3 file attachments"), and its remove control is an unlabeled
# button[data-tid="file-chiclet-close"]. Without it a draft with an mp4 failed with "chip never showed up".
CHIP_PROVEN = '[data-tid="file-well"] > [role="group"]'
CHIP_VIDEO = '[data-tid^="file-chiclet-"]:not([data-tid="file-chiclet-close"])'
CHIP_SEL = (CHIP_PROVEN + ',' + CHIP_VIDEO +
            ',[data-tid*="attachment" i],[data-tid*="file-card" i],[data-tid*="file-chip" i]')
CHIP_REMOVE_SEL = ('button[aria-label^="Remove" i],button[aria-label^="Dismiss" i],[data-tid*="remove" i],'
                   '[data-tid="file-chiclet-close"]')
# Your own sent messages, the "More options" control on one, and the Edit menu item (UNVERIFIED:
# Teams web renders own messages with Fluent's ChatMyMessage; the toolbar shows on hover).
OWN_MSG_SEL = '.fui-ChatMyMessage,[data-tid="chat-pane-message"][data-is-mine="true"]'
OWN_BODY_SEL = '[data-tid="chat-pane-message"],.fui-ChatMyMessage__body'
# CHECKED in the Teams desktop app (2026-11-11): Edit is a button on the floating hover toolbar
# ("Reactions and message actions", outside the message's chat-pane-item), next to its "More options";
# the More menu has no Edit. Each message also holds a hidden 4px "More message options" button.
EDIT_BTN_SEL = '[data-tid="message-actions-edit"],button[aria-label="Edit" i]'
MORE_SEL = 'button[aria-label="More options" i],button[aria-label^="More message options" i]'
# Saving an edit. Refused as a click target in --edit-sent mode (UNVERIFIED names).
SAVE_GUARD = '[aria-label="Done" i],[aria-label^="Save" i],[aria-label="Update" i],[data-tid*="save" i]'
# The search box. CHECKED: data-tid AUTOSUGGEST_INPUT, a combobox input.
SEARCH_SEL = ('[data-tid="AUTOSUGGEST_INPUT"],input[role=combobox][aria-label*="Search" i],[role=combobox][aria-label*="Search" i],'
              'input[type=search]')
# The new-chat control. CHECKED: Teams now labels it "New message" (no data-tid); "New chat" matched nothing.
NEW_CHAT_SEL = '[aria-label="New message" i],[aria-label="New chat" i],[data-tid*="new-chat" i]'
# The To / people picker input in a new chat, and a chosen recipient chip in it (UNVERIFIED).
# Verified live 2026-11-10: the To input is itself input[data-tid=people-picker-search].
PEOPLE_PICKER_SEL = ('input[data-tid="people-picker-search"],input[aria-label^="To" i],'
                     '[data-tid*="people-picker" i] input,[role=combobox][aria-label*="To:" i]')
# The To label's aria-label lists the picked people: "To: Ann Lee, Bo Ray" (verified live 2026-11-10).
TO_LABEL_SEL = '[data-tid="people-picker-label-id"]'
# A pick in the desktop app is a bare <span data-tid="people-picker-selected-user-<email>"> holding the name (read live
# 2026-12-03, #263); the pill/persona forms are the older guess, kept.
TO_CHIP_SEL = ('[data-tid^="people-picker-selected-user-" i],'
               '[data-tid*="people-picker" i] [data-tid*="pill" i],[data-tid*="people-picker" i] [data-tid*="persona" i]')
# From the 4th pick on the label's aria-label is blank and it reads "To:" + "Selected 4 users" (live 2026-12-03, #263).
TO_COUNT_RE = re.compile(r"Selected (\d+) users?", re.I)
# A new message's "Add group name and create a new group chat" toggle and the Group name input it reveals.
# CHECKED live 2026-12-01 (Q896): with a name typed, Teams shows a blank 19:preview- chat even when an unnamed
# group with the same members exists; without one it opens that group.
GROUP_NAME_TOGGLE_SEL = '[data-tid="toggle-group-name"],button[aria-label^="Add group name" i]'
GROUP_NAME_SEL = 'input[aria-label="Group name" i]'
# The thread id Teams gives a chat that does not exist yet (New message to people with no chat in common, or a
# named new group). CHECKED live 2026-12-01: "19:preview-<guid>"; it becomes a real chat only when sent.
PREVIEW_PREFIX = "19:preview-"
# Suggestion rows of any open suggestion list (people picker and @mention). Verified live 2026-11-10: the
# @ list is ul#autocomplete-picker-list[role=listbox] > li[role=option], first line the name.
SUGGEST_SEL = "[role=listbox] [role=option]"
# The @mention list itself, and its options. A pick is looked up ONLY in here (#277): a listbox option
# anywhere else on the page (one left by an earlier pick, the rail, another picker) is never a candidate.
MENTION_LIST_SEL = "#autocomplete-picker-list"
MENTION_OPT_SEL = MENTION_LIST_SEL + " [role=option]"
# A real mention element inside the compose box (UNVERIFIED).
MENTION_SEL = '[itemtype*="Mention" i],[data-itemtype="mention"],span.mention,[data-mention]'


class StagerError(Exception):
    """reason: a stable machine-readable tag (#302) for a refusal a caller acts on (no_app, box_not_empty,
    box_not_ours); main() prints it as the last stdout line {"sent": false, "reason": ...}."""

    def __init__(self, msg: str, code: int = 1, reason: str | None = None):
        super().__init__(msg)
        self.code = code
        self.reason = reason


EMPTIED = "compose box emptied mid-stage; check the chat, it may have been sent"
CHANGED = ("the compose box changed while a mention was being typed; it was left as it is, so check it in Teams "
           "before anything else")


class ChatNotFound(StagerError):
    """open_chat found no chat by that name in the rail or Teams search."""


class NoSuchPerson(StagerError):
    """The To picker lists nobody (or several) by that name: NAME may be a titled chat, not people."""


class ComposeEmptied(StagerError):
    """The compose box lost what this stage typed (most likely an Enter or Send from the user, #221). Nothing
    is cleaned up after it and no retry hint goes with it: a retry would stage on top of a sent stub."""

    def __init__(self):
        super().__init__(EMPTIED)


class ComposeChanged(ComposeEmptied):
    """The compose box holds something other than what this stage put there plus its own @query (#310): someone
    typed in it. Left alone like an emptied one, since a clean-up would erase their text."""

    def __init__(self):
        StagerError.__init__(self, CHANGED)


def notify(msg: str) -> None:
    """A macOS notification, best effort: never blocks, never raises. Off with WHOSAID_STAGER_NOTIFY=0 (tests).
    The text goes to osascript as an argument, never into the script source."""
    if sys.platform != "darwin" or os.environ.get("WHOSAID_STAGER_NOTIFY", "1") == "0":
        return
    try:
        subprocess.Popen(["osascript", "-e", "on run argv", "-e",
                          "display notification (item 1 of argv) with title (item 2 of argv)", "-e", "end run",
                          msg, "whosaid stager"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001 - a missing notification must never stop a stage
        pass


def hands_off(what: str) -> None:
    """Tell the user to keep off Teams before the stager types into it (#221): an Enter or Send while it
    types sends whatever is in the box so far."""
    msg = f"hands off Teams: don't press Enter or {what} in Teams until staging finishes"
    print(f"drafts_stager: {msg}", file=sys.stderr, flush=True)
    notify(msg)


def scale() -> float:
    try:
        return float(os.environ.get("WHOSAID_STAGER_TIME_SCALE") or 1)
    except ValueError:
        return 1.0


async def nap(seconds: float) -> None:
    await asyncio.sleep(seconds * scale())


# ---- Teams text color (#283) ------------------------------------------------------------
# Teams' message palette (stored message HTML) and the compose picker's theme colors per slot, read from the
# Teams web client's bundle. The paste filter turns a canonical color into the current theme's picker color,
# so the send check accepts any of a slot's forms; the stager always pastes the canonical one.
TEAMS_FONT_COLORS = {  # slot: (canonical, light theme, dark theme)
    "red": ("#B6424C", "#C4314B", "#E7ADB2"), "orange": ("#CD5937", "#CD5937", "#DA846B"),
    "yellow": ("#FDC030", "#FDC030", "#FEDF95"), "neon": ("#BDCB4C", "#BFD03C", "#E9F77C"),
    "green": ("#2B9B62", "#2B9852", "#A1DABD"), "teal": ("#37797B", "#37797B", "#B5E3E3"),
    "blue": ("#1E53A3", "#1E53A3", "#99B3D4"), "maroon": ("#A5397A", "#A5397A", "#CC87B1"),
}
TEAMS_HIGHLIGHT_COLORS = {  # slot: (canonical, light theme, dark theme, token name)
    "cranberry": ("#DF9299", "#DF9299", "#883B42", "Cranberry"), "pumpkin": ("#F4A593", "#F4A593", "#9C4D3B", "Pumpkin"),
    "marigold": ("#FDD472", "#FDD472", "#72581E", "Marigold"), "forest": ("#E5F18F", "#E5EF93", "#9EA84D", "Forest"),
    "seafoam": ("#82CDA8", "#82CDA8", "#2B7550", "Seafoam"), "lightteal": ("#9DD9DB", "#9DD9DB", "#468183", "LightTeal"),
    "blue": ("#C7D4E8", "#C7D4E8", "#1A50A1", "Blue"), "lilac": ("#EBD3E1", "#E8D3E1", "#522B42", "Lilac"),
}
_COLOR_NAME_SLOTS = {  # plain color names a draft might use, to the slot each reads as (a slot's own name wins)
    "color": {"purple": "maroon", "violet": "maroon", "magenta": "maroon", "fuchsia": "maroon", "pink": "maroon",
              "navy": "blue", "cyan": "teal", "aqua": "teal", "lime": "neon", "olive": "neon", "gold": "yellow",
              "brown": "red", "salmon": "orange"},
    "background-color": {"red": "cranberry", "pink": "cranberry", "maroon": "cranberry", "orange": "pumpkin",
                         "salmon": "pumpkin", "brown": "pumpkin", "yellow": "marigold", "gold": "marigold",
                         "lime": "forest", "olive": "forest", "green": "seafoam", "teal": "lightteal",
                         "cyan": "lightteal", "aqua": "lightteal", "navy": "blue", "lavender": "blue",
                         "purple": "lilac", "violet": "lilac", "magenta": "lilac", "fuchsia": "lilac"},
}


def _hex_of(value: str) -> str | None:
    v = value.strip().lower()
    if m := re.fullmatch(r"#([0-9a-f]{3})", v):
        return "#" + "".join(c * 2 for c in m.group(1)).upper()
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return v.upper()
    if m := re.fullmatch(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", v):
        parts = [int(x) for x in m.groups()]
        return "#" + "".join(f"{x:02X}" for x in parts) if all(x <= 255 for x in parts) else None
    return None


def _lab(hexv: str) -> tuple[float, float, float]:
    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(int(hexv[i:i + 2], 16) / 255) for i in (1, 3, 5))
    x, y, z = ((0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047, 0.2126 * r + 0.7152 * g + 0.0722 * b,
               (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883)

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116
    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def teams_palette_slot(prop: str, value: str) -> str | None:
    """The Teams palette slot a draft's color value maps to: a slot name or any known form of a slot maps
    straight to it, a plain color name to the slot it reads as, another hex or rgb() to the nearest slot (CIE
    Lab; pure #FF0000 sits nearer Teams' orange than its muted red, so a draft says red by name). None: not a
    color we know, or a gray."""
    table = TEAMS_FONT_COLORS if prop == "color" else TEAMS_HIGHLIGHT_COLORS
    name = re.sub(r"[\s_-]", "", value.strip().lower())
    if name in table:
        return name
    if name in _COLOR_NAME_SLOTS[prop]:
        return _COLOR_NAME_SLOTS[prop][name]
    hexv = _hex_of(value)
    if not hexv:
        return None
    for slot, forms in table.items():
        if hexv in forms[:3]:
            return slot
    lab = _lab(hexv)
    if (lab[1] ** 2 + lab[2] ** 2) ** 0.5 < 8:
        return None  # black, white, a gray: no palette slot is near it, so the span stays literal text
    return min(table, key=lambda s: sum((a - b) ** 2 for a, b in zip(lab, _lab(table[s][0]))))


# every form a palette slot takes in the compose box, lowercase hex (and highlight token) -> slot
PALETTE_FORMS = {
    "font": {h.lower(): slot for slot, forms in TEAMS_FONT_COLORS.items() for h in forms},
    "hl": {h.lower(): slot for slot, forms in TEAMS_HIGHLIGHT_COLORS.items() for h in forms[:3]},
    "tokens": {f"var(--colorpalette{forms[3].lower()}background2)": slot
               for slot, forms in TEAMS_HIGHLIGHT_COLORS.items()},
}
# JS shared by the stager's color readback and the sender's compose check: paletteSpan(n, ms) is a span's
# {font, hl} slots when it is a palette span in a form the compose editor shows, else null; colorRuns(e, ms)
# lists e's text nodes outside mentions with their slots.
JS_PALETTE = f"const palette={json.dumps(PALETTE_FORMS)};" + r"""
    // a span holding one Teams palette color and/or highlight, in any form the compose editor shows
    // it (canonical, light or dark theme color, a highlight token), with only the recolor variables and
    // classes the editor pairs with them. Anything else on it, or off the palette, is not one.
    const lookup=(table,key)=>key&&Object.hasOwn(table,key)?table[key]:null;
    const hex=v=>{v=v.trim().toLowerCase();let m=/^#([0-9a-f]{3})$/.exec(v);
      if(m)return '#'+[...m[1]].map(c=>c+c).join('');if(/^#[0-9a-f]{6}$/.test(v))return v;
      m=/^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$/.exec(v);
      return m&&m.slice(1).every(x=>+x<=255)?'#'+m.slice(1).map(x=>(+x).toString(16).padStart(2,'0')).join(''):null;};
    const recolor={'--composeTextDarkColor':['color','compose-text-dark-recolor'],
      '--composeTextContrastColor':['color','compose-text-contrast-recolor'],
      '--composeHighlightDarkBg':['background-color','compose-highlight-dark-recolor'],
      '--composeHighlightContrastBg':['background-color','compose-highlight-contrast-recolor']};
    const paletteSpan=(n,ms)=>{
      if(n.localName!=='span'||n.closest(ms)||[...n.attributes].some(a=>a.name!=='style'&&a.name!=='class'))return null;
      const decls={};
      for(const d of (n.getAttribute('style')||'').split(';')){
        if(!d.trim())continue;
        const i=d.indexOf(':');if(i<0)return null;
        let prop=d.slice(0,i).trim();const value=d.slice(i+1).trim();
        if(!prop.startsWith('--'))prop=prop.toLowerCase();
        if(Object.hasOwn(decls,prop))return null;
        decls[prop]=value;
      }
      const out={font:null,hl:null};
      for(const [prop,value] of Object.entries(decls)){
        if(prop==='color'){out.font=lookup(palette.font,hex(value));if(!out.font)return null;}
        else if(prop==='background-color'){
          out.hl=lookup(palette.hl,hex(value))||lookup(palette.tokens,value.replace(/\s+/g,'').toLowerCase());
          if(!out.hl)return null;}
        else if(!Object.hasOwn(recolor,prop)||!Object.hasOwn(decls,recolor[prop][0])||!hex(value))return null;
      }
      if(!out.font&&!out.hl)return null;
      const classes=[...n.classList], paired=Object.keys(recolor).filter(v=>Object.hasOwn(decls,v)).map(v=>recolor[v][1]);
      if(classes.length!==new Set(classes).size||classes.length!==paired.length||
         paired.some(c=>!classes.includes(c)))return null;
      return out;
    };
    // every text node outside mentions with the slots of its nearest palette spans ("font/highlight", "/" none)
    const colorRuns=(e,ms)=>{
      const out=[], walk=document.createTreeWalker(e,NodeFilter.SHOW_TEXT);
      for(let t=walk.nextNode();t;t=walk.nextNode()){
        if(t.parentElement.closest(ms))continue;
        let font=null, hl=null;
        for(let a=t.parentElement;a&&a!==e;a=a.parentElement){
          const p=paletteSpan(a,ms);
          if(p){font=font||p.font;hl=hl||p.hl;}
        }
        out.push([(font||'')+'/'+(hl||''),t.data]);
      }
      return out;
    };
    """

_RUN_BLANK = re.compile("[\\s\u00a0\u200b\u200c\u200d\u2060\ufeff]+")


def color_runs(pairs) -> list[list[str]]:
    """Colored text runs from [slots, text] pairs: whitespace (and invisible characters) dropped, blank
    text dropped, neighbors with the same slots joined, uncolored text only a break between runs."""
    runs: list[list[str]] = []
    for key, text in pairs or []:
        text = _RUN_BLANK.sub("", text or "")
        if not text:
            continue
        if runs and runs[-1][0] == key:
            runs[-1][1] += text
        else:
            runs.append([key, text])
    return [r for r in runs if r[0] != "/"]


class _HtmlColors(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.stack: list[tuple[str | None, str | None]] = []
        self.pairs: list[list[str]] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag != "span":
            return
        decl = dict(d.split(":", 1) for d in (dict(attrs).get("style") or "").split(";") if ":" in d)
        self.stack.append((PALETTE_FORMS["font"].get((decl.get("color") or "").strip().lower()),
                           PALETTE_FORMS["hl"].get((decl.get("background-color") or "").strip().lower())))

    def handle_endtag(self, tag):
        if tag == "span" and self.stack:
            self.stack.pop()

    def handle_data(self, data):
        font = next((f for f, _ in reversed(self.stack) if f), None)
        hl = next((h for _, h in reversed(self.stack) if h), None)
        self.pairs.append([f"{font or ''}/{hl or ''}", data])


def html_color_runs(html: str) -> list[list[str]]:
    """The colored text runs of HTML the stager renders, as color_runs gives them for the compose box."""
    return color_runs(_HtmlColors(html).pairs)


_SPAN_OPEN = r"<span\s+style\s*=\s*(?:\"([^\"<>]*)\"|'([^'<>]*)')\s*>"
_SPAN = re.compile(_SPAN_OPEN + r"((?:(?!</?span\b).)*?)</span>", re.I | re.S)


def _palette_style(style: str) -> str | None:
    """A draft span's style as Teams' canonical palette style, or None when it is anything but one color
    and/or one highlight."""
    found: dict[str, str] = {}
    for decl in (d for d in style.split(";") if d.strip()):
        prop, sep, value = decl.partition(":")
        prop = prop.strip().lower()
        if not sep or prop not in ("color", "background-color") or prop in found:
            return None
        slot = teams_palette_slot(prop, value)
        if not slot:
            return None
        found[prop] = (TEAMS_FONT_COLORS if prop == "color" else TEAMS_HIGHLIGHT_COLORS)[slot][0]
    if not found:
        return None
    return ";".join(f"{p}:{found[p]}" for p in ("color", "background-color") if p in found)


# ---- markdown to HTML (stdlib only) ----------------------------------------------------

def _inline(text: str, colors: bool = True) -> str:
    source = text
    spans: list[str] = []

    def stash(m: re.Match) -> str:
        if m.group(1) is not None:  # \* \_ \` ...: that character, literal, backslash gone (#290)
            spans.append(htmllib.escape(m.group(1), quote=False))
        else:
            spans.append("<code>" + htmllib.escape(m.group(2), quote=False) + "</code>")
        return f"\x00{len(spans) - 1}\x00"

    # One left-to-right pass, as CommonMark reads it: a backslash before ASCII punctuation escapes it (so \`
    # opens no code span), and inside a code span backslashes stay as typed. A backslash before anything else
    # (C:\Users) stays.
    text = re.sub(r"\\([!-/:-@\[-`{-~])|`([^`]+)`", stash, text)

    # Palette spans (#283): only a span whose style is one Teams palette color and/or highlight, unnested.
    # Its tags become tokens so the text inside still gets escaping, links and emphasis; with any other span
    # tag on the line, every span on it stays literal text.
    tags: list[str] = []

    def color(m: re.Match) -> str:
        style = _palette_style(m.group(1) if m.group(1) is not None else m.group(2))
        if style is None:
            return m.group(0)
        tags.extend((f'<span style="{style}">', "</span>"))
        return f"\x01{len(tags) - 2}\x01{m.group(3)}\x01{len(tags) - 1}\x01"

    colored = _SPAN.sub(color, text) if colors else text
    if tags and not re.search(r"</?span\b", colored, re.I):
        text = colored
    else:
        tags = []
    text = htmllib.escape(text, quote=False)

    def link(m: re.Match) -> str:
        url = htmllib.unescape(m.group(2))
        # Browsers drop leading C0/space and any tab/newline inside the scheme before parsing it.
        probe = re.sub(r"[\t\n\r]", "", re.sub(r"^[\x00-\x20]+", "", url))
        scheme = re.match(r"([A-Za-z][A-Za-z0-9+.\-]*):", probe)
        if scheme and scheme.group(1).lower() not in ("http", "https", "mailto"):
            return m.group(1)  # unsafe scheme: the label as plain text, no <a>
        url = url.strip()
        return f'<a href="{htmllib.escape(url, quote=True)}">{m.group(1)}</a>'

    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])", r"<i>\1</i>", text)
    if tags:
        text = re.sub(r"\x01(\d+)\x01", lambda m: tags[int(m.group(1))], text)
        if not _nests(text):  # a span across a link or emphasis edge: the spans stay literal text
            return _inline(source, colors=False)
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], text)


def _nests(fragment: str) -> bool:
    stack: list[str] = []
    for m in re.finditer(r"<(/?)(span|a|b|i)\b[^>]*>", fragment):
        if not m.group(1):
            stack.append(m.group(2))
        elif not stack or stack.pop() != m.group(2):
            return False
    return not stack


def md_to_html(md: str) -> str:
    out: list[str] = []
    lines = md.replace("\r\n", "\n").split("\n")
    para: list[str] = []
    items: list[str] = []
    list_tag = ""

    def flush_para():
        if para:
            out.append("<p>" + "<br>".join(_inline(x) for x in para) + "</p>")
            para.clear()

    def flush_list():
        nonlocal list_tag
        if items:
            out.append(f"<{list_tag}>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + f"</{list_tag}>")
            items.clear()
        list_tag = ""

    i = 0
    while i < len(lines):
        line = lines[i]
        if re.match(r"^\s*(```|~~~)", line):
            flush_para()
            flush_list()
            fence = re.match(r"^\s*(```|~~~)", line).group(1)
            body: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].lstrip().startswith(fence):
                body.append(lines[i])
                i += 1
            out.append("<pre><code>" + htmllib.escape("\n".join(body), quote=False) + "</code></pre>")
            i += 1
            continue
        h = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        ul = re.match(r"^\s*[-*+]\s+(.*)$", line)
        ol = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if not line.strip():
            flush_para()
            flush_list()
        elif h:
            flush_para()
            flush_list()
            out.append(f"<h{len(h.group(1))}>{_inline(h.group(2))}</h{len(h.group(1))}>")
        elif ul or ol:
            flush_para()
            tag = "ul" if ul else "ol"
            if list_tag and list_tag != tag:
                flush_list()
            list_tag = tag
            items.append((ul or ol).group(1))
        else:
            flush_list()
            para.append(line.strip())
        i += 1
    flush_para()
    flush_list()
    return "".join(out)


# ---- CDP -------------------------------------------------------------------------------

def _is_enter(params: dict) -> bool:
    """True for anything on Input.dispatchKeyEvent that could commit a message: Enter/Return by key, code,
    virtual key code (13/36 as windows; 13/36/76 as native, where 76 is the mac keypad Enter and as a windows code is
    the letter L), a newline in text/unmodifiedText, or ANY editing `commands`."""
    return (str(params.get("key", "")).lower() in ("enter", "return", "\r", "\n")
            or str(params.get("code", "")).lower() in ("enter", "numpadenter")
            or params.get("windowsVirtualKeyCode") in (13, 36)
            or params.get("nativeVirtualKeyCode") in (13, 36, 76)
            or "commands" in params
            or any(c in str(params.get(k, "")) for k in ("text", "unmodifiedText") for c in "\r\n"))


# Which step the flow is in, for the "timed out during <step>" message.
STEP = ["starting"]
LOG: list[str | None] = [None]


def log_path(md: str, env=os.environ) -> str | None:
    """Where the stager logs (#263): $WHOSAID_STAGER_LOG (off/0: nowhere), else stage.log next to a draft's
    draft.md (a folder holding draft.json), else nowhere."""
    v = (env.get("WHOSAID_STAGER_LOG") or "").strip()
    if v.lower() in ("off", "0", "none"):
        return None
    if v:
        return os.path.expanduser(v)
    d = os.path.dirname(os.path.abspath(md))
    return os.path.join(d, "stage.log") if os.path.isfile(os.path.join(d, "draft.json")) else None


def log(msg: str) -> None:
    """One timestamped line in the stager log, best effort (never fails a stage)."""
    if not LOG[0]:
        return
    try:
        with open(LOG[0], "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def step(name: str) -> None:
    STEP[0] = name
    log(f"step {name}")


def deadline() -> float:
    try:
        return float(os.environ.get("WHOSAID_STAGER_DEADLINE") or 270)
    except ValueError:
        return 270.0


# The compose root: nearest ancestor of the editor that also contains the Attach button (null if none).
_ROOT_JS = ("const ROOT=()=>{const ed=ED();if(!ed)return null;"
            f"const has=n=>!!n.querySelector({json.dumps(ATTACH_SEL)})||[...n.querySelectorAll('button')]"
            ".some(b=>/attach files/i.test(b.getAttribute('aria-label')||''));"
            "let n=ed.parentElement;while(n&&n!==document.documentElement){if(has(n))return n;n=n.parentElement}return null};")


def op(_op: str, _body: str, **args) -> str:
    """A Runtime.evaluate expression carrying the fake-CDP marker and its args."""
    a = json.dumps(args).replace("*/", "*\\/")
    return (f"/*op:{_op}*//*args:{a}*/(()=>{{const A={json.dumps(args)};"
            f"const ED=()=>document.querySelector({json.dumps(EDITOR_SEL)});"
            f"{_ROOT_JS}{_body}}})()")


class CDP:
    def __init__(self, ws):
        self.ws = ws
        self.edit_mode = False
        self.seq = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.events: list[dict] = []
        self.session: str | None = None
        self.opened_names: list[str] = []  # rail/search row names open_chat accepted by thread id
        self.channel: dict | None = None  # the channelTarget this run stages to (#317), else a chat
        self.app = False  # the Teams desktop app's port: never navigated (Q1109 deep links are browser mode only)
        self.tab_url = ""  # the Teams tab's URL when it was picked: its origin is where a deep link goes
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                d = json.loads(raw)
                if d.get("id") in self.pending:
                    fut = self.pending.pop(d["id"])
                    if not fut.done():  # a caller that stopped waiting must not end this reader
                        fut.set_result(d)
                elif d.get("method"):
                    self.events.append(d)
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(StagerError("browser connection closed"))

    async def send(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        params = params or {}
        # The single choke point: nothing that reads as Enter/Return ever leaves this process.
        if method == "Input.dispatchKeyEvent" and _is_enter(params):
            raise StagerError("refusing to dispatch an Enter key: this stager never sends", 1)
        if method == "Input.insertText" and ("\n" in params.get("text", "") or "\r" in params.get("text", "")):
            raise StagerError("refusing to insert a newline: this stager never sends", 1)
        self.seq += 1
        seq = self.seq
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = fut
        msg = {"id": seq, "method": method, "params": params}
        if session:
            msg["sessionId"] = session
        await self.ws.send(json.dumps(msg))
        try:
            d = await asyncio.wait_for(fut, 60)
        except (asyncio.TimeoutError, TimeoutError):
            self.pending.pop(seq, None)
            raise StagerError(f"timed out after 60s waiting for the browser to answer {method}")
        if d.get("error"):
            raise StagerError(f"{method}: {d['error'].get('message')}")
        return d.get("result") or {}

    async def s(self, method: str, params: dict | None = None) -> dict:
        return await self.send(method, params, self.session)

    async def ev(self, expression: str):
        r = await self.s("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                              "returnByValue": True})
        if r.get("exceptionDetails"):
            ex = r["exceptionDetails"]
            raise StagerError((ex.get("exception") or {}).get("description") or ex.get("text", "script error"))
        return (r.get("result") or {}).get("value")

    async def type_char(self, ch: str):
        """One printable character as a real keyDown/keyUp pair, so the page's key listeners fire."""
        plain = ch.isascii() and ch.isalnum()
        p = {"key": ch, "code": (("Key" if ch.isalpha() else "Digit") + ch.upper()) if plain else "",
             "windowsVirtualKeyCode": ord(ch.upper()) if plain else 0}
        await self.s("Input.dispatchKeyEvent", {"type": "keyDown", "text": ch, "unmodifiedText": ch, **p})
        await self.s("Input.dispatchKeyEvent", {"type": "keyUp", **p})

    async def key(self, k: str, code: str, vk: int, mod: int = 0):
        for typ in ("keyDown", "keyUp"):
            await self.s("Input.dispatchKeyEvent", {"type": typ, "key": k, "code": code,
                                                     "windowsVirtualKeyCode": vk, "modifiers": mod})

    async def click(self, x: float, y: float):
        """A real mouse press (Teams ignores untrusted JS .click()), after a hit test that refuses send buttons."""
        if await self.ev(op("hit_test", "return !!document.elementFromPoint(A.x,A.y)?.closest(A.sel)",
                            x=x, y=y, sel=SEND_GUARD)):
            raise StagerError("refusing to click a send button: this stager never sends", 1)
        if self.edit_mode and await self.ev(op("hit_test", "return !!document.elementFromPoint(A.x,A.y)?.closest(A.sel)",
                                               x=x, y=y, sel=SAVE_GUARD)):
            raise StagerError("refusing to click a save control: edit-sent never saves the edit", 1)
        if self.channel and await self.ev(op("hit_test", "return !!document.elementFromPoint(A.x,A.y)?.closest(A.sel)",
                                             x=x, y=y, sel=tct.ANY_PRESS)):
            raise StagerError("refusing to click a Post or Reply button: this stager never posts", 1)
        for typ in ("mousePressed", "mouseReleased"):
            await self.s("Input.dispatchMouseEvent", {"type": typ, "x": x, "y": y, "button": "left",
                                                       "clickCount": 1})


# ---- ops ---------------------------------------------------------------------------------

# A row's tree value is its own attribute, or a child's when the row holds no other rows: a "See more" row
# (or any section) that holds rows must not borrow its first child's id (#223, it made one hit look like two).
# Only rendered rows count: a row inside a collapsed section has no size. all=true: every row whose label
# fits (a new-chat lookup counts every chat with the members, #223); else the one named exactly wins.
# Rows with one tree value are one chat shown twice (pinned and recent): the first stays, and is scrolled to.
JS_RAIL = """const items=[...document.querySelectorAll('[role=treeitem]')];
const tid=e=>e.getAttribute('data-fui-tree-item-value')||(e.querySelector('[role=treeitem]')?null:e.querySelector('[data-fui-tree-item-value]')?.getAttribute('data-fui-tree-item-value'));
const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};
const last=v=>(v||'').split('|').pop();const nm=t=>(t||'').replace(/\\s+/g,' ').trim();
const alts=new Set((A.alts||[A.name]).map(a=>nm(a).toLowerCase()));
const byId=A.id?items.filter(e=>vis(e)&&last(tid(e))===A.id):[];
const first=e=>nm(e.innerText.trim().split('\\n')[0]);
const any=byId.length?byId:items.filter(e=>vis(e)&&alts.has(first(e).toLowerCase()));
const ex=(byId.length||A.all)?[]:any.filter(e=>first(e).toLowerCase()===nm(A.name).toLowerCase());
const seen=new Set();const m=(ex.length?ex:any).filter(e=>{const k=last(tid(e));if(!k)return true;if(seen.has(k))return false;seen.add(k);return true});
if(m.length===1)m[0].scrollIntoView({block:'center'});
return {total:items.length,matches:m.map(t=>{const r=t.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2,name:t.innerText.trim().split('\\n')[0].trim(),id:last(tid(t))||null}})}"""
# The rail's "See more" / "See less" controls (#223: older chats are not in the rendered rows). A treeitem,
# button or role=button inside the rail tree whose aria-label or first line is "See more"/"Show more" ("less"
# once open); open = aria-expanded="true" when it has one, else a "less" label. The outermost of nested matches.
# CHECKED on the real Teams desktop app 2026-11-18 (read-only probe, no click): the control is a
# [role=tree] [role=treeitem] whose first line is "See more", w=266, no aria-expanded, and whose
# data-fui-tree-item-value ends in "RecentChats-load-next-page": PAGINATION, not a collapsible section, so
# `page` is true and `rows` is the rail's rendered treeitem count (the signal a click loaded something).
# "See all channels" and "See all your teams" do not match the regex. STILL UNOBSERVED: what a click does (the
# label may stay "See more" with more rows above it, or the control may vanish at the last page), so
# expand_more accepts any of: more rows, the control moved, the control gone. Sections with aria-expanded keep
# the open/close path (never seen on the real app).
JS_RAIL_MORE = """const nm=t=>(t||'').replace(/\\s+/g,' ').trim();
const lab=e=>nm(e.getAttribute('aria-label')||(e.innerText||'').trim().split('\\n')[0]);
const c=[...document.querySelectorAll('[role=tree] [role=treeitem],[role=tree] button,[role=tree] [role=button]')].filter(e=>/^(see|show) (more|less)$/i.test(lab(e)));
const top=c.filter(e=>!c.some(o=>o!==e&&o.contains(e)));
const val=e=>{const t=e.closest('[role=treeitem]')||e;return t.getAttribute('data-fui-tree-item-value')||e.getAttribute('data-fui-tree-item-value')||''};
return top.map(e=>{const r=e.getBoundingClientRect();const x=e.getAttribute('aria-expanded');const tr=e.closest('[role=tree]');
return {x:r.x+r.width/2,y:r.y+r.height/2,w:r.width,label:lab(e),expanded:x?x==='true':/less$/i.test(lab(e)),
page:/-load-next-page$/.test(val(e)),rows:tr?tr.querySelectorAll('[role=treeitem]').length:0}})"""
JS_SEARCH_BOX = ("const b=document.querySelector(" + json.dumps(SEARCH_SEL) + ");"
                 "if(!b)return null;const r=b.getBoundingClientRect();if(!r.width)return null;"
                 "return {x:r.x+r.width/2,y:r.y+r.height/2}")
# CHECKED in the Teams desktop app (2026-11-11): the compose box's Send button carries the open chat's
# thread id (data-track-thread-id="19:...@thread.v2", "48:notes" for the self-chat); rail rows carry theirs
# in data-fui-tree-item-value, and search hits in their data-tid.
JS_OPEN_THREAD_ID = ("const r=ROOT();const b=(r&&r.querySelector('[data-track-thread-id]'))||"
                     "document.querySelector('[data-tid$=\"-send\"][data-track-thread-id]');"
                     "return b?b.getAttribute('data-track-thread-id'):null")
# Every distinct thread id on the page: when the compose box has none of its own, the page-wide fallback
# counts only if it is the one id there (a calling side panel once carried another chat's id).
JS_PAGE_THREAD_IDS = "return [...new Set([...document.querySelectorAll('[data-track-thread-id]')].map(e=>e.getAttribute('data-track-thread-id')))]"
JS_SEARCH_SELECT = ("const b=document.querySelector(A.sel);if(!b)return false;b.focus();"
                    "if(b.select)b.select();else{const r=document.createRange();r.selectNodeContents(b);"
                    "const s=getSelection();s.removeAllRanges();s.addRange(r)}return true")
JS_VISIBILITY = "return document.visibilityState"
JS_FOCUS_IS ="const b=document.querySelector(A.sel);const f=document.activeElement;return !!b&&!!f&&(f===b||b.contains(f))"
JS_SEARCH_FIND = """const o=[...document.querySelectorAll('[role=option]')];
const byId=A.id?o.filter(e=>(e.getAttribute('data-tid')||'').includes(A.id)):[];
const nm=t=>(t||'').replace(/\\s+/g,' ').trim();const alts=new Set((A.alts||[A.name]).map(a=>nm(a).toLowerCase()));
const m=byId.length?byId:o.filter(e=>alts.has(nm(e.innerText.trim().split('\\n')[0]).toLowerCase()));
return {total:o.length,matches:m.map(t=>{const r=t.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2,name:t.innerText.trim().split('\\n')[0].trim()}})}"""
JS_SELECT = """const e=ED();e.focus();const r=document.createRange();r.selectNodeContents(e);
const x=getSelection();x.removeAllRanges();x.addRange(r);return null"""
JS_PASTE = """const e=ED();e.focus();const dt=new DataTransfer();dt.setData('text/html',A.html);dt.setData('text/plain',A.plain);
e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));
return new Promise(r=>setTimeout(()=>r({len:e.innerText.trim().length,links:e.querySelectorAll('a').length}),800))"""
JS_ATTACH_BTN = """return (async()=>{for(let i=0;i<20;i++){const b=document.querySelector('[data-tid=sendMessageCommands-FilePicker],[data-tid=newMessageCommands-FilePicker]')||[...document.querySelectorAll('button')].find(b=>/attach files/i.test(b.getAttribute('aria-label')||''));
if(b){b.scrollIntoView({block:'nearest'});const r=b.getBoundingClientRect();if(r.width)return {x:r.x+r.width/2,y:r.y+r.height/2}}
await new Promise(r=>setTimeout(r,500))}return null})()"""
JS_MENU = """return (async()=>{await new Promise(r=>setTimeout(r,1200));const m=[...document.querySelectorAll('[role=menuitem]')].find(m=>/upload from this device/i.test(m.innerText));
if(!m)return null;const r=m.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2}})()"""
JS_CARET = """const e=ED();e.focus();const r=document.createRange();r.selectNodeContents(e);r.collapse(false);
const x=getSelection();x.removeAllRanges();x.addRange(r);return null"""
# The compose box's length, counted the way _RUN_BLANK sees blank (#295): invisible characters the editor leaves
# behind (U+200B/200C/200D/2060/FEFF; JS trim() keeps all but FEFF) are dropped, then the text is trimmed. Every
# JS_LEN reader compares it with 0 or with another JS_LEN read (insert_mentions adds a typed query's length, and
# a query holds none of them), so both sides always count the same way.
_VISIBLE_LEN = "(t=>(t||'').replace(/[\\u200b\\u200c\\u200d\\u2060\\ufeff]/g,'').trim().length)"
JS_FINAL = "const e=ED();return {len:" + _VISIBLE_LEN + "(e.innerText),links:e.querySelectorAll('a').length}"
JS_COLOR_RUNS = JS_PALETTE + f"return colorRuns(ED(),{json.dumps(MENTION_SEL)})"
JS_LEN = "return " + _VISIBLE_LEN + "(ED()?.innerText)"
JS_TEXT = "return ED()?.innerText||''"
_XY = "const xy=e=>{const r=e.getBoundingClientRect();return r.width?{x:r.x+r.width/2,y:r.y+r.height/2}:null};"
_OPTS = ("const o=[...document.querySelectorAll(" + json.dumps(SUGGEST_SEL) + ")];"
         "const nm=t=>(t||'').replace(/\\s+/g,' ').trim();"
         "const m=o.filter(e=>nm(e.innerText.trim().split('\\n')[0])===nm(A.name));"
         "return {total:o.length,matches:m.map(xy).filter(Boolean)}")
# Chips are only ever looked up INSIDE the compose root (outermost match only, so nested cards count once).
_CHIPS = (f"const root=ROOT();const chips=root?[...root.querySelectorAll({json.dumps(CHIP_SEL)})]"
          f".filter(c=>{{const p=c.parentElement&&c.parentElement.closest({json.dumps(CHIP_SEL)});"
          "return !(p&&root.contains(p)&&p!==root)}):[];")
# root_chip_names: null when the compose root can't be located (callers decide what that means)
JS_ROOT_CHIP_NAMES = (_CHIPS + "if(!root)return null;return chips.map(c=>[c.innerText,c.getAttribute('aria-label'),"
                      "c.getAttribute('title'),...[...c.querySelectorAll('[aria-label],[title]')]"
                      ".map(e=>(e.getAttribute('aria-label')||'')+' '+(e.getAttribute('title')||''))].filter(Boolean).join(' '))")
# footer_chip_names: the same chips, looked up in the compose FOOTER, the editor's nearest
# data-tid="message-pane-footer" ancestor (the compose root and what Teams renders next to it, never the
# chat history; measured 2026-11-19), else the root. A finished upload's card can re-render outside the root.
_FOOTER_JS = "const FOOT=()=>{const ed=ED();return (ed&&ed.closest('[data-tid=\"message-pane-footer\"]'))||ROOT()};"
JS_FOOTER_CHIP_NAMES = _FOOTER_JS + JS_ROOT_CHIP_NAMES.replace("const root=ROOT();", "const root=FOOT();", 1)
assert "const root=FOOT();" in JS_FOOTER_CHIP_NAMES  # the root lookup really was swapped
JS_ROOT_CHIP_REMOVERS = (_CHIPS + _XY + f"return chips.map(c=>c.querySelector({json.dumps(CHIP_REMOVE_SEL)}))"
                         ".filter(Boolean).map(xy).filter(Boolean)")
JS_IN_ROOT = "const r=ROOT();const e=document.elementFromPoint(A.x,A.y);return !!(r&&e&&r.contains(e))"
JS_NEW_CHAT_BTN = _XY + f"const b=document.querySelector({json.dumps(NEW_CHAT_SEL)});return b?xy(b):null"
# CHECKED in the Teams desktop app (2026-11-11): "New message" exists only in the Chat view; on Calendar
# (or any other app) the app bar's Chat button (aria-label "Chat", maybe ", N unread") switches to it.
JS_CHAT_APP_BTN = _XY + ("const b=[...document.querySelectorAll('button,[role=button]')]"
                         ".find(b=>/^chat(,|$)/i.test((b.getAttribute('aria-label')||'').trim()));return b?xy(b):null")
JS_PEOPLE_PICKER = _XY + f"const b=document.querySelector({json.dumps(PEOPLE_PICKER_SEL)});return b?xy(b):null"
# People picker suggestions: first line == name, or for a first name alone ("Ann", as a group's rail label lists
# it) a first line whose first word is it; exact ones flagged, each with its full first line (Q896)
JS_PEOPLE_FIND = _XY + ("const o=[...document.querySelectorAll(" + json.dumps(SUGGEST_SEL) + ")];"
                        "const nm=t=>(t||'').replace(/\\s+/g,' ').trim();const want=nm(A.name).toLowerCase();"
                        "const one=!want.includes(' ');const m=[];for(const e of o){const n=nm(e.innerText.trim().split('\\n')[0]);"
                        "const exact=n.toLowerCase()===want;if(!exact&&!(one&&n.toLowerCase().split(' ')[0]===want))continue;"
                        "const p=xy(e);if(p)m.push({...p,name:n,exact})}return {total:o.length,matches:m}")
JS_GROUP_NAME_TOGGLE = _XY + f"const b=document.querySelector({json.dumps(GROUP_NAME_TOGGLE_SEL)});return b?xy(b):null"
JS_GROUP_NAME_BOX = _XY + f"const b=document.querySelector({json.dumps(GROUP_NAME_SEL)});return b?xy(b):null"
JS_GROUP_NAME_VALUE = f"const b=document.querySelector({json.dumps(GROUP_NAME_SEL)});return b?b.value:null"
JS_TO_CHIP = (f"const l=document.querySelector({json.dumps(TO_LABEL_SEL)})?.getAttribute('aria-label')||'';"
              "if(l.replace(/^To:\\s*/i,'').split(',').map(x=>x.trim()).includes(A.name))return true;"
              f"return [...document.querySelectorAll({json.dumps(TO_CHIP_SEL)})]"
              ".some(e=>e.innerText.trim().split('\\n')[0].trim()===A.name)")
JS_TO_FIELD = ("const nm=t=>(t||'').replace(/\\s+/g,' ').trim();"
               f"const l=document.querySelector({json.dumps(TO_LABEL_SEL)});"
               "const aria=(l&&l.getAttribute('aria-label'))||'',text=l?nm(l.innerText||l.textContent):'';"
               f"const chips=[...new Set([...document.querySelectorAll({json.dumps(TO_CHIP_SEL)})]"
               ".map(e=>nm(((e.innerText||e.textContent)||'').split('\\n')[0])).filter(Boolean))];"
               "const names=aria.replace(/^To:\\s*/i,'').split(',').map(nm).filter(Boolean);"
               "return {aria,text,chips,names}")
# Link preview cards: only controls inside the compose FOOTER, and never inside a sent message.
PREVIEW_REMOVE_SEL = '[aria-label="Remove URL Preview" i]'
SENT_ITEM_SEL = '[data-tid="chat-pane-item"]'
_PREVIEWS = (_FOOTER_JS + "const foot=FOOT();const prev=e=>e.matches(" + json.dumps(PREVIEW_REMOVE_SEL) + ")&&!e.closest("
             + json.dumps(SENT_ITEM_SEL) + ");")
JS_PREVIEW_FIND = (_XY + _PREVIEWS + "if(!foot)return {total:0,xy:[]};const l=[...foot.querySelectorAll("
                   + json.dumps(PREVIEW_REMOVE_SEL) + ")].filter(prev);return {total:l.length,xy:l.map(xy).filter(Boolean)}")
JS_PREVIEW_HIT = (_PREVIEWS + "const e=document.elementFromPoint(A.x,A.y);const b=e&&e.closest("
                  + json.dumps(PREVIEW_REMOVE_SEL) + ");return !!(foot&&b&&prev(b)&&foot.contains(b))")
JS_MENTION_COUNT = f"return (ED()?.querySelectorAll({json.dumps(MENTION_SEL)}).length)||0"
# The last mention's name, read as the sender reads one (mentionText in JS_COMPOSE_STATE): Teams holds one <mention>
# per word of the name.
JS_LAST_MENTION = (f"const n=[...(ED()?.querySelectorAll({json.dumps(MENTION_SEL)})||[])].pop();if(!n)return '';"
                   "const w=[...n.children];return w.length&&w.every(m=>m.localName==='mention')"
                   "?w.map(m=>m.textContent).join(' '):n.innerText")
JS_MENTION_FIND = _XY + _OPTS.replace(json.dumps(SUGGEST_SEL), json.dumps(MENTION_OPT_SEL), 1)
assert json.dumps(MENTION_OPT_SEL) in JS_MENTION_FIND  # the lookup really was scoped to the @ list
# mention_hit: the element at x,y is the @ list option named A.name, or inside it (#277). Anything else there
# (a cover, a stale marker, another list) means a click at x,y would not pick that option.
JS_MENTION_HIT = ("const nm=t=>(t||'').replace(/\\s+/g,' ').trim();const e=document.elementFromPoint(A.x,A.y);"
                  f"const o=e&&e.closest({json.dumps(MENTION_OPT_SEL)});"
                  "return !!(o&&nm(o.innerText.trim().split('\\n')[0])===nm(A.name))")
_OWN = (f"const own=()=>[...document.querySelectorAll({json.dumps(OWN_MSG_SEL)})];"
        f"const body=m=>m.querySelector({json.dumps(OWN_BODY_SEL)})||m;"
        "const norm=t=>(t||'').replace(/\\s+/g,' ').trim();")
# Edit boxes: editors that are not the compose box (no Attach button around them).
# The app keeps the message list and the compose box under one ancestor that holds the Attach button,
# so an editor inside the message list is an edit box outright; elsewhere the walk-up rule decides.
_EDITS = (f"const EDS=()=>[...document.querySelectorAll({json.dumps(EDITOR_SEL)})].filter(e=>{{"
          "if(e.closest('[data-tid=\"chat-pane-item\"],[data-tid=\"message-pane-body\"]'))return true;let n=e.parentElement;"
          f"while(n&&n!==document.documentElement){{if(n.querySelector({json.dumps(ATTACH_SEL)}))return false;"
          "n=n.parentElement}return true});const EE=()=>{const l=EDS();return l.length===1?l[0]:null};"
          # IE: the edit box INSIDE a message item (#221), not the footer compose box; else the one edit box
          "const IE=()=>{const l=EDS().filter(e=>e.closest('[data-tid=\"chat-pane-item\"]'));"
          "return l.length===1?l[0]:EE()};")
JS_OWN_MSGS = _OWN + "return own().map(m=>({text:body(m).innerText}))"
# The message's own Edit / More controls: visible ones only (the hidden 4px button opens nothing),
# inside the message's item, else on a toolbar anchored at the item's top edge (the app's floating
# hover toolbar sits outside the item and follows the pointer, so geometry ties it to this message).
JS_MSG_ACTIONS = (_XY + _OWN + "const m=own().find(m=>norm(body(m).innerText).startsWith(A.key));if(!m)return null;"
                  "const s=m.closest('[data-tid=\"chat-pane-item\"]')||m.parentElement||m;"
                  "body(m).scrollIntoView({block:'center'});const S=s.getBoundingClientRect();"
                  "const vis=e=>{const r=e.getBoundingClientRect();return r.width>=12&&r.height>=12};"
                  "const anchored=e=>{const r=e.getBoundingClientRect();const cy=r.top+r.height/2;"
                  "return !!e.closest('[role=toolbar]')&&Math.abs(cy-S.top)<=40&&r.left<S.right+80};"
                  "const pick=sel=>[...s.querySelectorAll(sel)].find(vis)||[...document.querySelectorAll(sel)]"
                  ".find(e=>!s.contains(e)&&vis(e)&&anchored(e))||null;"
                  f"const ed=pick({json.dumps(EDIT_BTN_SEL)}),mo=pick({json.dumps(MORE_SEL)});"
                  "return {at:xy(body(m)),edit:ed?xy(ed):null,more:mo?xy(mo):null}")
# Messages after ours from someone else (#209): chat items after the one holding our message, that hold a
# message and none of ours. Best effort: 0 when the chat list has no items (the outbox checked ingest too).
JS_NEWER_OTHERS = (_OWN + "const m=own().find(m=>norm(body(m).innerText).startsWith(A.key));if(!m)return -1;"
                   "const items=[...document.querySelectorAll('[data-tid=\"chat-pane-item\"]')];"
                   "const i=items.findIndex(it=>it.contains(m));if(i<0)return 0;"
                   f"return items.slice(i+1).filter(it=>!it.querySelector({json.dumps(OWN_MSG_SEL)})"
                   "&&it.querySelector('[data-tid=\"chat-pane-message\"]')).length")
JS_MENU_ITEM = (_XY + "const m=[...document.querySelectorAll('[role=menuitem]')]"
                ".find(e=>e.innerText.trim().split('\\n')[0].trim()===A.label);return m?xy(m):null")
JS_EDIT_READY = _EDITS + "const l=EDS();return {editors:l.length,text:l.length===1?l[0].innerText:''}"
JS_EDIT_LEN = _EDITS + "const e=EE();return e?e.innerText.trim().length:-1"
JS_EDIT_SELECT = (_EDITS + "const e=EE();e.focus();const r=document.createRange();r.selectNodeContents(e);"
                  "const s=getSelection();s.removeAllRanges();s.addRange(r);return null")
JS_EDIT_PASTE = (_EDITS + "const e=IE();e.focus();const dt=new DataTransfer();dt.setData('text/html',A.html);"
                 "dt.setData('text/plain',A.plain);e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,"
                 "bubbles:true,cancelable:true}));return {len:e.innerText.trim().length,links:e.querySelectorAll('a').length}")
# Re-read after the paste (#221): looked up afresh each time (the app may re-render the editor).
JS_EDIT_COLOR_RUNS = (_EDITS + JS_PALETTE + f"const e=IE();return e?colorRuns(e,{json.dumps(MENTION_SEL)}):[]")
JS_EDIT_CHECK = (_EDITS + "const e=IE();return e?{len:e.innerText.trim().length,links:e.querySelectorAll('a').length}"
                 ":{len:-1,links:0}")


async def has_search_box(c: CDP, tid: str) -> bool:
    """Attach to a candidate, look for the stager's search box, detach again."""
    sid = (await c.send("Target.attachToTarget", {"targetId": tid, "flatten": True}))["sessionId"]
    try:
        r = await c.send("Runtime.evaluate", {"expression": op("search_box", JS_SEARCH_BOX), "awaitPromise": True,
                                              "returnByValue": True}, sid)
        return bool((r.get("result") or {}).get("value"))
    except StagerError:
        return False
    finally:
        try:
            await c.send("Target.detachFromTarget", {"sessionId": sid})
        except StagerError:
            pass


async def find_tab(c: CDP, want: str | None, chat: str | None = None, app: bool = False) -> str:
    """--tab wins. App mode (the Teams desktop app's own port): pick the chat window among the Teams pages,
    never open a tab. Browser mode: the first Teams page, else a new tab."""
    tabs = (await c.send("Target.getTargets")).get("targetInfos", [])
    if want:
        if not any(t["targetId"] == want for t in tabs):
            raise StagerError(f"no tab {want}")
        return want
    pages = [t for t in tabs if t.get("type") == "page" and IS_TEAMS.search(t.get("url", ""))]
    if app:
        chats = [t for t in pages if str(t.get("title", "")).startswith("Chat |")]
        named = [t for t in chats if chat and chat.lower() in str(t.get("title", "")).lower()]
        if named:
            return named[0]["targetId"]
        if chats:
            return chats[0]["targetId"]
        for t in pages:
            if await has_search_box(c, t["targetId"]):
                return t["targetId"]
        raise StagerError("Teams app is up but no chat window found", 1)
    if pages:
        return pages[0]["targetId"]
    # Vivaldi wedges a tab attached in its first milliseconds: wait for its first
    # Target.targetInfoChanged (capped at 2s) before attaching.
    await c.send("Target.setDiscoverTargets", {"discover": True})
    tid = (await c.send("Target.createTarget", {"url": TEAMS_URL}))["targetId"]
    for _ in range(20):
        if any(e["method"] == "Target.targetInfoChanged" and e["params"].get("targetInfo", {}).get("targetId") == tid
               for e in c.events):
            break
        await nap(0.1)
    await c.send("Target.setDiscoverTargets", {"discover": False})
    print("opened a Teams tab", file=sys.stderr)
    return tid


async def type_into(c: CDP, sel: str, text: str, what: str):
    """Input.insertText into the element matching sel, only after checking it really has focus
    (else the text would land in the compose box or nowhere)."""
    if not await c.ev(op("focus_is", JS_FOCUS_IS, sel=sel)):
        raise StagerError(f"couldn't focus the {what}")
    await c.s("Input.insertText", {"text": text})


def title_matches(title: str, chat: str) -> bool:
    """The window title names exactly this chat. Teams titles read "Chat | <name or members> | Microsoft
    Teams"; a 1:1 must show only that person (a substring check once let "Chat | Ann Lee, Bo Chen" pass
    for Bo Chen and the draft landed in the group). A group's rail name ("Ann and Bo Chen") matches a
    title listing the same members ("Ann Lee, Bo Chen"): same count, each a full name or first name."""
    parts = [p.strip() for p in (title or "").split(" | ")]
    if len(parts) >= 2 and parts[-1].lower() == "microsoft teams":
        parts = parts[:-1]  # the web tab adds it; the desktop app's window title is just "Chat | <name>"
    mid = parts[1] if len(parts) >= 2 else parts[0]
    want_s = (chat or "").strip()
    if not want_s:
        return False
    if mid.lower() == want_s.lower():
        return True
    want = [w.strip().lower() for w in re.split(r",\s*|\s+and\s+", want_s) if w.strip()]
    members = [m.strip().lower() for m in mid.split(",") if m.strip()]
    if any(re.search(r"\s\+\d+$", m) for m in members):
        return False  # "Ann Lee, Bo Chen +1": more members than the title lists, so another chat
    if len(want) < 2 or len(members) != len(want):
        return False
    left = list(members)
    for w in want:
        hit = next((m for m in left if m == w or m.startswith(w + " ")), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


def title_names(title: str, chat: str) -> bool:
    """The window title could be CHAT's: title_matches, or a group title cut short with "+N" whose listed
    members all belong to it ("Ann Lee, Bo Chen +1" for "Ann, Bo Chen and Cy Dee"). With a thread id
    the id proves which chat it is; this only refuses a title that names ANOTHER chat ("Chat | Bo Chen"
    while the id says Ann Lee), which once meant the page's id came from somewhere else."""
    if title_matches(title, chat):
        return True
    parts = [p.strip() for p in (title or "").split(" | ")]
    if len(parts) >= 2 and parts[-1].lower() == "microsoft teams":
        parts = parts[:-1]
    raw = (parts[1] if len(parts) >= 2 else parts[0]).strip()
    cut = re.search(r"\s\+\d+$", raw)  # only a title cut short with "+N" may list a subset of the members
    mid = re.sub(r"\s\+\d+$", "", raw).strip().lower()
    want_s = (chat or "").strip().lower()
    if not mid or not want_s:
        return False
    if mid == want_s:
        return True
    if not cut:
        return False
    want = [w.strip() for w in re.split(r",\s*|\s+and\s+", want_s) if w.strip()]
    members = [m.strip() for m in mid.split(",") if m.strip()]
    if len(want) < 2 or len(members) > len(want):
        return False
    left = list(want)
    for m in members:
        hit = next((w for w in left if m == w or m.startswith(w + " ")), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


async def open_thread_id(c: CDP) -> str | None:
    """The open chat's thread id: the compose box's own, else the page's only one (None if several)."""
    got = await c.ev(op("open_thread_id", JS_OPEN_THREAD_ID))
    if got:
        ids = await c.ev(op("page_thread_ids", JS_PAGE_THREAD_IDS))
        if isinstance(ids, list) and len(ids) > 1:
            root_has = await c.ev(op("root_thread_id", "const r=ROOT();const b=r&&r.querySelector('[data-track-thread-id]');"
                                     "return b?b.getAttribute('data-track-thread-id'):null"))
            return root_has  # several ids on the page: only the compose box's own counts
    return got


def names_ok(title: str, names: list[str]) -> bool:
    return any(n and title_names(title, n) for n in names)


def where(title: str, got: str | None, chat: str, thread_id: str | None) -> str:
    """Where the stager is and where it meant to go, for every "stopping" error."""
    meant = chat + (f" (thread {thread_id})" if thread_id else "")
    return f' [open: "{title}"' + (f" (thread {got})" if got else "") + f"; meant: {meant}]"


async def check_open(c: CDP, chat: str, thread_id: str | None) -> str:
    """Right before the compose box is cleared or typed into: the chat that opened is still the one.
    Returns the title. Raises naming what is open instead."""
    title = await c.ev(op("title", "return document.title"))
    got = await open_thread_id(c) if thread_id else None
    if thread_id and got:
        if got != thread_id:
            raise StagerError(f"the open chat's thread id is {got}, not {thread_id} ({chat}); stopping before "
                              "touching the compose box" + where(title, got, chat, thread_id))
        if not names_ok(title, [chat] + list(getattr(c, "opened_names", []))):
            raise StagerError(f'the window title is "{title}", not {chat}, though the thread id matches; '
                              "stopping before touching the compose box" + where(title, got, chat, thread_id))
    elif not any(title_matches(title, n) for n in [chat] + list(getattr(c, "opened_names", []))):
        raise StagerError(f'title is "{title}", not {chat}; stopping before touching the compose box' + where(title, got, chat, thread_id))
    return title


JS_CHANNEL_PAGE = tct.js_page(EDITOR_SEL, SEND_GUARD)


async def check_channel(c: CDP, target: dict, tries: int = 1) -> None:
    """Raise unless the page is proven to show this channelTarget's compose box (#317): teams_channel_target's
    page_problems is empty. tries: re-read this often first, for a pane that is still opening."""
    why = ["the page was not read"]
    for n in range(tries):
        if n:
            await nap(0.5)
        why = tct.page_problems(await c.ev(op("channel_page", JS_CHANNEL_PAGE)), target)
        if not why:
            return
    raise StagerError(f"not sure this is {tct.destination(target)}: {'; '.join(why)}. "
                      "Stopping before touching the compose box")


async def open_channel(c: CDP, target: dict) -> str:
    """Open the channel by its id in the list, then the thread for a reply (or no thread for a new post), and prove
    it. Never searches by name, never scrolls for a thread: what isn't on the page is refused. Returns the title."""
    where_to = tct.destination(target)
    rows = await c.ev(op("channel_row", tct.JS_ROW, id=target["channelId"])) or []
    if len(rows) != 1:
        raise StagerError(f"{where_to} is in Teams' list of channels {len(rows)} times, not once. Show the channel "
                          "in the list (its team unfolded) and stage again")
    if (rows[0]["team"], rows[0]["name"]) != (target["team"], target["channel"]):
        raise StagerError(f"the channel with this id does not read {where_to} in Teams' list. Nothing was opened")
    if not rows[0]["selected"]:
        await nap(0.3)  # it may have scrolled into view
        rows = await c.ev(op("channel_row", tct.JS_ROW, id=target["channelId"])) or []
        if len(rows) != 1:
            raise StagerError(f"{where_to} moved in Teams' list while it was being opened")
        await c.click(rows[0]["x"], rows[0]["y"])
        await nap(1)
    facts = await c.ev(op("channel_page", JS_CHANNEL_PAGE))
    if tct.page_problems(facts, target):
        shut = await c.ev(op("channel_close_replies", tct.JS_CLOSE_REPLIES))
        if shut["open"]:
            if len(shut["buttons"]) != 1:
                raise StagerError("a thread is open and its close button was not found; close it and stage again")
            await c.click(shut["buttons"][0]["x"], shut["buttons"][0]["y"])
            await nap(1)
        if target["kind"] == "channel-reply":
            got = {"roots": 0, "buttons": []}
            for _ in range(10):
                got = await c.ev(op("channel_open_replies", tct.JS_OPEN_REPLIES, root=target["rootId"]))
                if got["roots"]:
                    break
                await nap(0.5)
            if len(got["buttons"]) != 1:
                raise StagerError(f"the thread's root post is not on the page in {where_to}, or has no button that "
                                  "opens its replies. Scroll to it in Teams and stage again")
            await nap(0.3)
            got = await c.ev(op("channel_open_replies", tct.JS_OPEN_REPLIES, root=target["rootId"]))
            if len(got["buttons"]) != 1:
                raise StagerError(f"the thread's root post moved in {where_to} while it was being opened")
            await c.click(got["buttons"][0]["x"], got["buttons"][0]["y"])
    await check_channel(c, target, tries=20)
    return await c.ev(op("title", "return document.title"))


def split_members(chat: str) -> list[str]:
    """The people a group's name lists: "Ann Lee, Bo Chen", "Ann and Bo Chen", "Ann, Bo, and Cy Dee".
    Q1109: a directory-style name "Last, First (Org, Role)" is ONE person: a comma inside parentheses never
    splits, and when the label has parentheses a part without one followed by a part with one ("Lee" then
    "Ann (Org, Role)") is joined back into "Lee, Ann (Org, Role)". Splitting it once sent a 1:1 down the group
    path, where the To picker found "no person named Lee"."""
    text, parts, depth, cur, i = chat or "", [], 0, "", 0
    while i < len(text):
        ch = text[i]
        depth += (ch == "(") - (ch == ")" and depth > 0)
        if depth == 0:
            m = re.match(r",\s*(?:and\s+)?|\s+and\s+", text[i:])
            if m:
                parts.append(cur)
                cur, i = "", i + m.end()
                continue
        cur += ch
        i += 1
    parts.append(cur)
    parts = [w.strip() for w in parts if w.strip()]
    if not any("(" in w for w in parts):
        return parts
    out: list[str] = []
    k = 0
    while k < len(parts):
        if "(" not in parts[k] and k + 1 < len(parts) and "(" in parts[k + 1]:
            out.append(f"{parts[k]}, {parts[k + 1]}")
            k += 2
        else:
            out.append(parts[k])
            k += 1
    return out


def label_alts(chat: str) -> list[str]:
    """Every rail or search label Teams could show for CHAT, CHAT itself first. An untitled group is shown
    by its short title: members in any order, each by full or first name, joined with ", " and a final
    " and " / ", and " ("Ann and Bo Chen" for "Bo Chen, Ann Lee"). A label cut with "+N" is never one: it
    is the group's own id that finds it. These only find candidates; the open chat is checked after."""
    import itertools
    out = [chat]
    ms = split_members(chat)
    if not 2 <= len(ms) <= 4:
        return out
    forms = [sorted({m, m.split()[0]}, key=len, reverse=True) for m in ms]
    for perm in itertools.permutations(range(len(ms))):
        for names in itertools.product(*(forms[i] for i in perm)):
            head, tail = ", ".join(names[:-1]), names[-1]
            for lab in (", ".join(names), f"{head} and {tail}", f"{head}, and {tail}"):
                if lab not in out:
                    out.append(lab)
    return out


def pick_row(matches: list[dict], chat: str, exact: bool = True) -> list[dict]:
    """Of the rows a label matched, the ones named CHAT exactly win (exact=False: none wins, every chat with
    the members counts, #223); otherwise all of them stay (several is "ambiguous")."""
    if not exact:
        return matches
    named = [m for m in matches if (m.get("name") or "").strip().lower() == chat.strip().lower()]
    return named or matches


def search_queries(chat: str) -> list[str]:
    """What to type into Teams search for CHAT: the name itself, then for a group's rail name
    ("Ann and Bo Chen") each member, full names first. Teams search lists an unnamed group chat
    under its members' names, not under the rail name, so a group off the rail is found that way."""
    out = [chat]
    members = split_members(chat)
    if len(members) >= 2:
        for m in sorted(members, key=lambda w: (" " not in w, -len(w))):
            if m not in out:
                out.append(m)
    return out


async def search_type(c: CDP, text: str):
    """Replace whatever the search box holds with TEXT (Teams keeps the last query there, so a bare
    insertText once searched for "<old query><name>")."""
    if not await c.ev(op("search_select", JS_SEARCH_SELECT, sel=SEARCH_SEL)):
        raise StagerError("couldn't focus the search box")
    await type_into(c, SEARCH_SEL, text, "search box")


async def search_clear(c: CDP):
    """Leave the search box empty after a failed search, so the user's next search starts clean."""
    try:
        if await c.ev(op("search_select", JS_SEARCH_SELECT, sel=SEARCH_SEL)):
            await c.key("Backspace", "Backspace", 8)
        await c.key("Escape", "Escape", 27)
    except StagerError:
        pass


async def expand_more(c: CDP, found=None) -> tuple[list[int], bool]:
    """Reveal older rail rows (#223, #226), at most 3 clicks. Two kinds of "See more":
    - a PAGE control (a load-next-page treeitem, what the real app has): a click worked when the rail's treeitem
      count grew, the control moved, or it went; waits ~2 s for that. Nothing changed: stops, never clicking an
      unchanged control twice. Pages are not returned in `opened`: there is nothing to collapse. FOUND, an async
      callable, is checked after each page and ends the paging as soon as it is true.
    - a section with aria-expanded / a "See less" label: opened, its index returned for collapse_more; one that
      doesn't read open after its click ends it.
    Returns the opened section indices and whether it saw a control to click at all (the rail renders lazily:
    no control yet means look again on the next poll)."""
    opened: list[int] = []
    seen = False
    for _ in range(3):
        ms = await c.ev(op("rail_more", JS_RAIL_MORE)) or []
        i = next((k for k, m in enumerate(ms) if not m.get("expanded") and m.get("w")
                  and (m.get("page") or k not in opened)), None)
        if i is None:
            break
        seen = True
        before = ms[i]
        await c.click(before["x"], before["y"])
        if before.get("page"):
            moved = False
            for _ in range(8):
                await nap(0.25)
                now = await c.ev(op("rail_more", JS_RAIL_MORE)) or []
                pages = [m for m in now if m.get("page")]
                if (not pages or pages[0].get("rows", 0) > before.get("rows", 0)
                        or pages[0].get("y") != before.get("y")):
                    moved = True
                    break
            if not moved or (found is not None and await found()):
                break
            continue
        for _ in range(8):
            await nap(0.25)
            now = await c.ev(op("rail_more", JS_RAIL_MORE)) or []
            if i < len(now) and now[i].get("expanded"):
                opened.append(i)
                break
        else:
            break
    return opened, seen


async def collapse_more(c: CDP, opened: list[int]):
    """Put the rail back the way it was: close the See more sections expand_more opened, last first (an
    earlier one closing would move the later ones). Only when no row under them is about to be clicked. A page
    control (load-next-page, #226) is never clicked: loaded pages stay, there is nothing to undo."""
    if not opened:
        return
    ms = await c.ev(op("rail_more", JS_RAIL_MORE)) or []
    for i in sorted(opened, reverse=True):
        if i < len(ms) and ms[i].get("expanded") and ms[i].get("w") and not ms[i].get("page"):
            await c.click(ms[i]["x"], ms[i]["y"])
            await nap(0.25)


async def rail_lookup(c: CDP, chat: str, thread_id: str | None, settle: int, every: bool,
                      wait: int = 30) -> tuple[list[dict], list[int]]:
    """Rows of the left rail that are CHAT: by thread id, else by label (label_alts). Waits up to WAIT polls
    for the rail to render, then SETTLE polls (~1s each) for the row; while the rendered rail has no match it
    looks for a "See more" each poll and uses it the first time one shows (#223): a collapsed section is opened,
    a load-next-page control is clicked up to 3 times, stopping once the row shows (#226). Returns the matches
    and the See more sections it opened (pages loaded are not listed: nothing to collapse)."""
    matches: list[dict] = []
    opened: list[int] = []
    rendered = 0
    tried_more = False
    for _ in range(wait + settle):
        r = await c.ev(op("rail_find", JS_RAIL, name=chat, id=thread_id, alts=label_alts(chat), all=every))
        matches = pick_row(r["matches"], chat, exact=not every)
        if matches:
            break
        if r["total"] > 0:
            if not tried_more:  # each poll until a collapsed See more shows up (it can render after the rows)
                async def found():
                    r2 = await c.ev(op("rail_find", JS_RAIL, name=chat, id=thread_id, alts=label_alts(chat), all=every))
                    return bool(pick_row(r2["matches"], chat, exact=not every))
                opened, tried_more = await expand_more(c, found)
                if opened or tried_more:
                    continue  # read the rail again at once, with the section open / the pages loaded
            rendered += 1
            if rendered >= settle:
                break
        await nap(1)
    return matches, opened


async def search_lookup(c: CDP, chat: str, thread_id: str | None, every: bool) -> tuple[list[dict], list[str]]:
    """Teams search for CHAT: the name, then each member (search_queries), keeping the options whose data-tid
    holds the thread id, else whose first line is a label of CHAT (the member set in any order). Read-only
    apart from the search box itself, which is left empty when nothing matched. Returns matches, queries."""
    box = await c.ev(op("search_box", JS_SEARCH_BOX))
    await c.click(box["x"], box["y"])
    matches: list[dict] = []
    queries = search_queries(chat)
    for q in queries:
        await search_type(c, q)
        last = -1
        for _ in range(20):
            await nap(0.5)
            r = await c.ev(op("search_find", JS_SEARCH_FIND, name=chat, id=thread_id, alts=label_alts(chat)))
            matches = pick_row(r["matches"], chat, exact=not every)
            if matches and len(matches) == last:
                break
            last = len(matches)
        if matches:
            break
    if not matches:
        await search_clear(c)
    return matches, queries


async def open_chat(c: CDP, chat: str, thread_id: str | None = None) -> str:
    """Open CHAT and prove it is the one: with a thread id, the open chat's id must equal it AND the window
    title must not name another chat (it may name CHAT, the row the id found, or a "+1" cut of either; the id
    can switch before the title does, so it waits for both); without one, the title must name exactly this
    chat. The title returned is read once both agree, so the result's "chat" is where the text went.
    A row under a "See more" in the rail counts too (#223): a collapsed section is opened to find it, and
    closed again when the chat isn't there; a load-next-page control (#226) is paged, up to 3 pages."""
    matches, opened = await rail_lookup(c, chat, thread_id, settle=15, every=False)
    source = "left rail"
    if not matches:
        await collapse_more(c, opened)
        if thread_id and not is_preview(thread_id) and not c.app:
            # Q1109: by its id before any label: the rail row with the id was the first try, the deep link is next
            title = await open_deep_link(c, chat, thread_id)
            if title is not None:
                return title
        source = "search"
        if not await c.ev(op("search_box", JS_SEARCH_BOX)):
            raise StagerError(f"no chat named {chat} in the left rail and no search box found (signed in?)")
        matches, queries = await search_lookup(c, chat, thread_id, every=False)
        if not matches:
            tried = ", ".join(f'"{q}"' for q in queries)
            raise ChatNotFound(f"no chat named {chat} (rail or search; searched {tried})")
    if len(matches) > 1:
        raise StagerError(f"ambiguous: {len(matches)} chats named {chat}")
    return await open_match(c, chat, thread_id, matches, source, every=False)


def deep_link(tab_url: str, thread_id: str) -> str:
    """The Teams deep link to the chat THREAD_ID, on the tab's own Teams host (else TEAMS_URL)."""
    m = IS_TEAMS.match(tab_url or "")
    base = m.group(0) if m else TEAMS_URL
    return base.rstrip("/") + "/l/chat/" + urllib.parse.quote(thread_id, safe="") + "/0"


async def open_deep_link(c: CDP, chat: str, thread_id: str) -> str | None:
    """Q1109: open the chat by its thread-id deep link (browser mode; the tab reloads into that chat). Returns
    the window title once the open chat's thread id is THREAD_ID and the title names CHAT; None (a stderr note)
    when the id never shows, so the caller goes on to search. The id showing with a title naming another chat
    is a stop, as in open_match. A 1:1's label ("Last, First (Org, Role)") is never needed to find it this way."""
    url = deep_link(c.tab_url, thread_id)
    step("opening the chat by its deep link")
    try:
        await c.s("Page.navigate", {"url": url})
    except StagerError as exc:
        print(f"drafts_stager: the deep link to {thread_id} didn't open ({exc}); searching for {chat}", file=sys.stderr)
        return None
    title, got = "", None
    for _ in range(60):  # Teams reloads: up to ~30s for the chat to show
        await nap(0.5)
        try:
            title = await c.ev(op("title", "return document.title"))
            got = await open_thread_id(c)
        except StagerError:
            continue  # the page is still loading
        if got == thread_id:
            if names_ok(title, [chat]):
                return title
    if got == thread_id:
        raise StagerError(f'the open chat\'s thread id is {thread_id}, but the window title is "{title}", not '
                          f'{chat}; stopping before touching the compose box (deep link)' + where(title, got, chat, thread_id))
    print(f"drafts_stager: the deep link to {thread_id} didn't open that chat; searching for {chat}", file=sys.stderr)
    return None


async def open_match(c: CDP, chat: str, thread_id: str | None, matches: list[dict], source: str,
                     every: bool = False) -> str:
    """Click the one row (rail) or option (search) found for CHAT and wait until the open chat proves to be
    it (see open_chat). Returns the window title."""
    title = ""
    got = None
    for attempt in range(2):  # the rail can still be scrolling or re-rendering: a click once landed on the next chat
        if source == "left rail":
            matches = await settled_rail_xy(c, chat, matches, thread_id, every)
        await c.click(matches[0]["x"], matches[0]["y"])
        id_ok = False
        # with a thread id the row it found may be named otherwise (the group was renamed since the draft):
        # the title may name that row too, but never a chat that is neither
        c.opened_names = [n for n in [matches[0].get("name")] if n and thread_id]
        for _ in range(20):
            title = await c.ev(op("title", "return document.title"))
            got = await open_thread_id(c) if thread_id else None
            if thread_id and got:
                # the id can switch before the title does: wait for both, so the title returned (and reported
                # as the result's "chat") is the chat's own, and a title naming another chat is not let by
                if got == thread_id:
                    id_ok = True
                    if names_ok(title, [chat] + c.opened_names):
                        return title
            elif title_matches(title, chat):  # no id readable (or none given): the exact title, as without one
                return title
            await nap(0.5)
        if source != "left rail" or id_ok:
            break
    if thread_id and id_ok:
        raise StagerError(f'the open chat\'s thread id is {thread_id}, but the window title is "{title}", not '
                          f'{chat}; stopping before touching the compose box ({source})' + where(title, got, chat, thread_id))
    if thread_id and got and got != thread_id:
        raise StagerError(f'the open chat\'s thread id is {got}, not {thread_id} ({chat}); stopping ({source})' + where(title, got, chat, thread_id))
    raise StagerError(f'title is "{title}", not {chat}; stopping ({source})' + where(title, got if thread_id else None, chat, thread_id))


async def settled_rail_xy(c: CDP, chat: str, matches: list[dict], thread_id: str | None = None,
                          every: bool = False) -> list[dict]:
    """rail_find scrolls the row into view; read its position again until two reads agree (max ~2s)."""
    for _ in range(8):
        await nap(0.25)
        r = await c.ev(op("rail_find", JS_RAIL, name=chat, id=thread_id, alts=label_alts(chat), all=every))
        now = pick_row(r["matches"], chat, exact=not every)
        if len(now) != 1:
            raise StagerError(f"chat {chat} left the rail while scrolling to it ({len(now)} rows match)")
        if abs(now[0]["x"] - matches[0]["x"]) < 1 and abs(now[0]["y"] - matches[0]["y"]) < 1:
            return now
        matches = now
    return matches


async def pick_exact(c: CDP, opname: str, js: str, name: str, none_msg: str, what: str) -> dict:
    """Poll a suggestion list until its exact-name matches settle; return the single match."""
    matches: list[dict] = []
    last = -1
    for _ in range(20):
        await nap(0.5)
        matches = (await c.ev(op(opname, js, name=name)))["matches"]
        if matches and len(matches) == last:
            break
        last = len(matches)
    if not matches:
        raise StagerError(none_msg)
    if len(matches) > 1:
        raise StagerError(f"ambiguous: {len(matches)} {what} named {name}")
    return matches[0]


async def chat_view(c: CDP) -> dict | None:
    """The New message control, after switching Teams to the Chat view when it is on another (Calendar,
    Activity...): the rail's chats and New message exist only there. None when it can't be found."""
    btn = await c.ev(op("new_chat_btn", JS_NEW_CHAT_BTN))
    if not btn:
        app_btn = await c.ev(op("chat_app_btn", JS_CHAT_APP_BTN))
        if app_btn:
            await c.click(app_btn["x"], app_btn["y"])
            for _ in range(20):
                await nap(0.5)
                btn = await c.ev(op("new_chat_btn", JS_NEW_CHAT_BTN))
                if btn:
                    break
    return btn


def is_preview(thread_id: str | None) -> bool:
    """A chat Teams only shows (New message to people with no chat yet, or a named new group): it exists once sent."""
    return bool(thread_id) and str(thread_id).lower().startswith(PREVIEW_PREFIX)


async def new_chat(c: CDP, name: str, group_name: str | None = None) -> tuple[str, str | None]:
    """New message to NAME, or to every person in "First Last, Other Person" or "A, B and C" (split_members,
    #223: "B and C" was once typed into the To picker as one person). Teams itself then shows the chat these
    people already have, or a new one (Q896; resolve_picked tells which). GROUP_NAME: "Add group name", so
    Teams starts a new group even when one with these members exists. Returns (NAME, the thread id shown just
    before the last change: resolve_picked must see the pane move off it)."""
    people = split_members(name)
    stale, reused_to = None, False
    btn = await chat_view(c)
    if not btn:
        raise StagerError("no New chat control found (signed in?)")
    await c.click(btn["x"], btn["y"])
    for i, person in enumerate(people):
        box = None
        for _ in range(20):
            box = await c.ev(op("people_picker", JS_PEOPLE_PICKER))
            if box:
                break
            await nap(0.5)
        if not box:
            raise StagerError("no To field in the new chat")
        before = await read_to(c)
        if i == 0 and to_count(before) and to_holds_exactly(before, people):
            # #296: an earlier run of this stage stopped after its picks and left New message open with exactly
            # these people in To. Picking again would add them twice; the field is already what this run wants.
            log(f"to: already holds exactly {', '.join(people)} from an earlier run; continuing (To field: "
                f"{to_desc(before)})")
            reused_to = True
            break
        if i == 0 and to_count(before):  # picks would add to someone else's list (a retry onto an earlier run's)
            raise StagerError(f"the To field already holds {to_desc(before)} from an earlier run; close that new "
                              "message in Teams (or remove those people) and stage again")
        await c.click(box["x"], box["y"])
        await type_into(c, PEOPLE_PICKER_SEL, person, "To field")
        m = await pick_person(c, person)
        full = m.get("name") or person
        stale = await open_thread_id(c)  # live: after the first chip Teams shows that person's 1:1 for a moment
        await c.click(m["x"], m["y"])
        now = before
        for _ in range(20):
            now = await read_to(c)
            if await c.ev(op("to_chip", JS_TO_CHIP, name=full)) or collapsed_holds(now, before, i + 1):
                break
            await nap(0.5)
        else:
            raise StagerError(f"the To field doesn't show {full}; stopping (To field: {to_desc(now)})")
        log(f"to: picked {full}; To field: {to_desc(now)}")
    last = await read_to(c)
    if to_count(last) != len(people):
        raise StagerError(f"the To field holds {to_count(last)} people, not the {len(people)} picked; stopping "
                          f"(To field: {to_desc(last)})")
    if group_name:
        stale = await open_thread_id(c)
        shown = await c.ev(op("group_name_value", JS_GROUP_NAME_VALUE)) if reused_to else None
        if shown == group_name:
            log(f"group name: already {group_name!r} from an earlier run; continuing")  # #296: never typed twice
        elif shown:
            raise StagerError(f"the Group name box already holds {shown!r} from an earlier run, not {group_name!r}; "
                              "close that new message in Teams and stage again")
        else:
            await set_group_name(c, group_name)
    return name, stale


async def read_to(c: CDP) -> dict:
    """The To field as the page shows it: label aria-label and text, the picked names (chips) and, once Teams
    collapses them, the "Selected N users" count (#263). Logged raw so a misread explains itself."""
    f = await c.ev(op("to_field", JS_TO_FIELD)) or {}
    m = TO_COUNT_RE.search(f"{f.get('text', '')} {f.get('aria', '')}")
    f["count"] = int(m.group(1)) if m else None
    return f


def to_count(f: dict) -> int:
    """People in the To field: the collapsed count when Teams shows one, else the most names any part lists."""
    if f.get("count") is not None:
        return f["count"]
    return max(len(f.get("chips") or []), len(f.get("names") or []))


def to_holds_exactly(f: dict, people: list[str]) -> bool:
    """The To field holds exactly PEOPLE (#296): its count is len(PEOPLE), and every list it shows (the chips,
    the label's names) pairs off one to one with PEOPLE, nobody missing and nobody else. A name matches a person
    the way pick_person picks: the same name, or a one-word person (a first name) as the name's first word. A
    collapsed "Selected N users" field with no names to check is never enough, and the lists must all agree."""
    nm = lambda t: " ".join((t or "").split()).casefold()  # noqa: E731
    want = [nm(p) for p in people]
    shown = [[nm(x) for x in f.get(k) or []] for k in ("chips", "names")]
    shown = [s for s in shown if s]
    if not shown or to_count(f) != len(want):
        return False

    def same(name: str, person: str) -> bool:
        return name == person or (" " not in person and name.split(" ")[0] == person)

    def pairs_off(names: list[str], left: list[str]) -> bool:
        if not names:
            return not left
        return any(same(names[0], p) and pairs_off(names[1:], left[:i] + left[i + 1:]) for i, p in enumerate(left))

    return all(len(s) == len(want) and pairs_off(s, want) for s in shown)


def to_desc(f: dict) -> str:
    return json.dumps({k: f.get(k) for k in ("aria", "text", "chips", "names", "count")}, ensure_ascii=False)


def collapsed_holds(now: dict, before: dict, want: int) -> bool:
    """A pick no name shows for still landed when Teams collapsed the field: "Selected N users" counts exactly the
    WANT picks so far and grew with this click. Never on names alone: a listed name that is wrong still fails."""
    return now.get("count") is not None and now["count"] == want and now["count"] > to_count(before)


async def pick_person(c: CDP, person: str) -> dict:
    """The To picker suggestion for PERSON: the one whose first line is PERSON exactly, else (PERSON a first name
    alone) the only one whose first name it is. None: NoSuchPerson; several: NoSuchPerson ambiguous."""
    matches: list[dict] = []
    last = -1
    for _ in range(20):
        await nap(0.5)
        matches = (await c.ev(op("people_find", JS_PEOPLE_FIND, name=person)))["matches"]
        if matches and len(matches) == last:
            break
        last = len(matches)
    exact = [m for m in matches if m.get("exact", True)]
    pick = exact or matches
    if not pick:
        raise NoSuchPerson(f"no person named {person}")
    if len(pick) > 1:
        raise NoSuchPerson(f"ambiguous: {len(pick)} people named {person}")
    return pick[0]


async def set_group_name(c: CDP, group_name: str):
    """Press "Add group name" and type GROUP_NAME into the Group name box (never Enter)."""
    t = await c.ev(op("group_name_toggle", JS_GROUP_NAME_TOGGLE))
    if not t:
        raise StagerError("no \"Add group name\" control in the new message; stopping")
    await c.click(t["x"], t["y"])
    box = None
    for _ in range(20):
        box = await c.ev(op("group_name_box", JS_GROUP_NAME_BOX))
        if box:
            break
        await nap(0.5)
    if not box:
        raise StagerError("no Group name box after \"Add group name\"; stopping")
    await c.click(box["x"], box["y"])
    await type_into(c, GROUP_NAME_SEL, group_name, "Group name box")
    for _ in range(10):
        if await c.ev(op("group_name_value", JS_GROUP_NAME_VALUE)) == group_name:
            return
        await nap(0.3)
    raise StagerError(f"the Group name box doesn't show {group_name}; stopping")


def is_one_on_one(thread_id: str | None) -> bool:
    """A 1:1 chat's thread id (19:<a>_<b>@unq.gbl.spaces), never a group's."""
    return bool(thread_id) and thread_id.endswith("@unq.gbl.spaces")


async def resolve_picked(c: CDP, people: int, stale: str | None) -> str | None:
    """After the To chips: the thread id of the chat Teams shows for them, once two reads agree (max ~10s).
    A real id is the chat these people already have; a 19:preview- id is a new one (Q896, checked live).
    Checked live 2026-12-01: after the first chip Teams shows that person's 1:1 for a moment before the group,
    so STALE (the id from before the last chip or the group name) and, for two or more people, a 1:1 id are
    never accepted; a pane that keeps one of them stops the stage. None: the page shows no id at all."""
    last, bad = None, None
    for _ in range(20):
        got = await open_thread_id(c)
        # a preview is never someone's chat: Teams may keep one preview id while chips are added, so it is never stale
        if got and ((stale and got == stale and not is_preview(got)) or (people >= 2 and is_one_on_one(got))):
            bad, got = got, None
        elif got and got == last:
            return got
        last = got
        await nap(0.5)
    if last:
        return last
    if bad:
        raise StagerError("after the To picks Teams still shows another chat (a 1:1 or the chat from before); "
                          "stopping before typing")
    return None


async def check_picked(c: CDP, chat: str, picked: str | None):
    """A chat opened with New message is still the one Teams showed for the To chips (same thread id)."""
    if picked:
        now = await open_thread_id(c)
        if now != picked:
            raise StagerError(f"the chat for {chat} changed under the stager (thread id {picked} -> {now}); "
                              "stopping before touching the compose box")


async def clear_compose(c: CDP):
    # Meta+A doesn't select over CDP on macOS: select with a range, then a real Backspace so the
    # editor's own model updates.
    await c.ev(op("editor_focus", "ED().focus();return null"))
    for _ in range(3):
        if await c.ev(op("compose_len", JS_LEN)) <= 0:
            break
        await c.ev(op("editor_select", JS_SELECT))
        await c.key("Backspace", "Backspace", 8)
        await nap(0.4)


async def chip_names(c: CDP) -> list[str] | None:
    """The attachment chips inside the compose root, one text each; None when the root isn't found."""
    return await c.ev(op("root_chip_names", JS_ROOT_CHIP_NAMES))


async def settled_chip_names(c: CDP, tries: int = 12, gap: float = 0.25) -> list[str] | None:
    """chip_names, but a missing root is re-read for ~3s first: right after a clear or a paste Teams
    re-renders the compose area and the editor briefly has no ancestor holding the Attach button."""
    names = await chip_names(c)
    for _ in range(tries):
        if names is not None:
            return names
        await nap(gap)
        names = await chip_names(c)
    return names


async def remove_chips(c: CDP, have_pages: bool):
    """Remove every attachment chip inside the compose root (and nothing outside it). No root: skip with a
    warning when no pages are going in, else fail (the check afterwards would be meaningless)."""
    names = await settled_chip_names(c)
    if names is None:
        if have_pages:
            raise StagerError("couldn't find the compose area to clear its old attachments")
        print("drafts_stager: warning: couldn't find the compose area; leaving old attachments alone",
              file=sys.stderr)
        return
    start = len(names)
    for _ in range(start + 1):  # never more clicks than chips (+1 slack)
        if not names:
            return
        btns = await c.ev(op("root_chip_removers", JS_ROOT_CHIP_REMOVERS))
        if not btns:
            break
        x, y = btns[0]["x"], btns[0]["y"]
        if not await c.ev(op("in_root", JS_IN_ROOT, x=x, y=y)):
            raise StagerError("a remove control is outside the compose box; stopping")
        before = len(names)
        await c.click(x, y)
        for _ in range(10):
            await nap(0.3)
            names = await chip_names(c)
            if names is not None and len(names) < before:
                break
        if names is None:
            names = await settled_chip_names(c)
        if names is None or len(names) >= before:
            raise StagerError("clicking an attachment's remove control didn't remove it")
    if names:
        raise StagerError("couldn't remove the old attachments")


async def mention_list_open(c: CDP, name: str, secs: float = 2.5) -> bool:
    """True once the @ suggestion list shows any option, within secs."""
    for _ in range(int(secs / 0.25)):
        await nap(0.25)
        if (await c.ev(op("mention_find", JS_MENTION_FIND, name=name)))["total"] > 0:
            return True
    return False


# A picker row that adds people to the chat instead of naming one ("Add someone to the chat").
ADD_SOMEONE_RE = re.compile(r"^\s*add\s+(someone|people|a person|members?|participants?)\b", re.I)


def preview_wait() -> float:
    """Seconds to wait for Teams to add a link preview card ($WHOSAID_STAGER_PREVIEW_WAIT, default 3)."""
    try:
        return max(0.0, float(os.environ.get("WHOSAID_STAGER_PREVIEW_WAIT") or 3))
    except ValueError:
        return 3.0


async def remove_link_previews(c: CDP, expect: bool) -> int:
    """Press "Remove URL Preview" on every link preview card in the compose footer; return how many were pressed.
    EXPECT (the draft holds a URL): first wait up to preview_wait() for a card, polling every 0.25 s (scaled).
    Teams adds the card some time after the paste and may add another once the first is gone, so after a removal
    it looks once more after a short wait. A card left at the end raises."""
    async def find() -> dict:
        return (await c.ev(op("preview_find", JS_PREVIEW_FIND))) or {"total": 0, "xy": []}

    seen = await find()
    for _ in range(int(preview_wait() / 0.25) if expect else 0):
        if seen["total"]:
            break
        await nap(0.25)
        seen = await find()
    removed, rechecked = 0, False
    for _ in range(10):
        if not seen["total"]:
            if not removed or rechecked:
                break
            rechecked = True  # the one late look: Teams may add a second card once the first is gone
            await nap(1.0)
            seen = await find()
            continue
        if not seen["xy"] or removed >= 4:  # a control that does nothing is pressed a few times, not forever
            break
        pt = seen["xy"][0]
        if not await c.ev(op("preview_hit", JS_PREVIEW_HIT, x=pt["x"], y=pt["y"])):
            raise StagerError("a link preview's remove control is not inside the compose box; stopping")
        await c.click(pt["x"], pt["y"])
        removed += 1
        await nap(0.5)
        seen = await find()
    seen = await find()
    if seen["total"]:
        raise StagerError("a link preview is still in the compose box; remove it in Teams by hand "
                          "(its Remove URL Preview button) before sending")
    return removed


def mention_queries(name: str) -> list[str]:
    """What to type after @ for NAME, in order: the full name; when it has a one-letter token, like "Ana B", the
    name without those tokens, since the picker finds nothing for a one-letter word; then the first name alone,
    since the picker can list nobody for a full name and still list the person for less of it (#310). The pick
    is always the suggestion named NAME exactly."""
    full = " ".join(name.split())
    short = " ".join(t for t in full.split(" ") if len(t.rstrip(".")) > 1)
    first = (short or full).split(" ")[0].rstrip(",")
    out = [full]
    for q in (short, first if len(first.rstrip(".")) > 1 else ""):
        if q and q not in out:
            out.append(q)
    return out


def box_text(text: str | None) -> str:
    """The compose box's text as the @query steps compare it: invisible characters and final newlines dropped,
    every other whitespace character (Teams writes nbsp after a mention) one plain space."""
    return re.sub(r"\s", " ", re.sub("[\u200b\u200c\u200d\u2060\ufeff]", "", text or "").rstrip("\r\n"))


def typed_query(now: str, base: str, query: str) -> str | None:
    """What of "@"+QUERY the box text NOW holds after BASE, the text before it was typed (both from box_text). Teams
    can drop a key, so "@" plus QUERY with letters missing counts, and so does its last letter up to twice more: it
    is keyed again (type_mention_query), and the Backspace before that can be the dropped one. "": NOW is BASE
    again. None: the box holds something else."""
    if now == base or not (now.strip() or base.strip()):  # an empty box can read as a newline or an nbsp
        return ""
    query = box_text(query)
    for i, ch in enumerate(now):
        if ch == "@" and squash(now[:i]) == squash(base):
            rest = iter(query + query[-1:] * 2)
            return now[i:] if all(x in rest for x in now[i + 1:]) else None
    return None


async def read_box_text(c: CDP) -> str:
    """box_text once two reads in a row agree: a Backspace is counted from it, so never from a stale read."""
    last = None
    for _ in range(10):
        now = box_text(await c.ev(op("compose_text", JS_TEXT)))
        if now == last:
            break
        last = now
        await nap(0.1)
    return now


async def type_mention_query(c: CDP, query: str, name: str, base: str) -> list[dict]:
    """Type @QUERY at the caret and return the exact matches for NAME once the list settles ([] if none). BASE is
    the box's text before it."""
    # The picker only filters on real key events (#183): insert all but the last letter, then key it.
    await c.s("Input.insertText", {"text": "@" + query[:-1]})
    await c.type_char(query[-1])
    # Right after a clear Teams often ignores that first key and no list opens (seen live 6 of 6):
    # Backspace the last letter and key it again, which opens it.
    for _ in range(2):
        if await mention_list_open(c, name):
            break
        typed = typed_query(await read_box_text(c), base, query)
        if not typed:
            break  # the box isn't what was typed: no more keys, take_back_query says why
        # A last letter that never landed has nothing to take back (#310). rstrip: a final space can go unread.
        if typed.rstrip() != ("@" + box_text(query[:-1])).rstrip():
            await c.key("Backspace", "Backspace", 8)
            await nap(0.3)
        await c.type_char(query[-1])
    try:
        return [await pick_exact(c, "mention_find", JS_MENTION_FIND, name, "", "mention suggestions")]
    except StagerError as exc:
        if str(exc).startswith("ambiguous"):
            raise
        return []


async def mention_hit_point(c: CDP, m: dict, name: str, tries: int = 4) -> dict | None:
    """M if the element at its centre is the @ list option named NAME (or inside it), re-reading the option's
    centre between tries in case the list moved; None if something else stays on top of it (#277)."""
    for i in range(tries):
        if await c.ev(op("mention_hit", JS_MENTION_HIT, x=m["x"], y=m["y"], name=name)):
            return m
        if i == tries - 1:
            break
        await nap(0.3)
        now = (await c.ev(op("mention_find", JS_MENTION_FIND, name=name)))["matches"]
        if len(now) != 1:
            return None
        m = now[0]
    return None


async def box_intact(c: CDP, inserted: int, typed: bool, min_len: int = 0) -> bool:
    """False when the compose box lost what this stage put in it (#221): fewer mention elements than were
    inserted, an empty box although something was typed, or (min_len) a box shorter than the text typed
    into it. All reads are ones the flow already trusts."""
    if await c.ev(op("mention_count", JS_MENTION_COUNT)) < inserted:
        return False
    if not typed and min_len <= 0:
        return True
    n = await c.ev(op("compose_len", JS_LEN))
    return n > 0 and n >= min_len


async def watch_box(c: CDP, inserted: int, typed: bool = True, min_len: int = 0):
    if not await box_intact(c, inserted, typed, min_len):
        raise ComposeEmptied()


async def take_back_query(c: CDP, query: str, base: str, inserted: int, min_len: int):
    """Take back the "@"+QUERY this stage typed after BASE, and close the list. One Backspace at a time, each only
    while the box still holds some of the query: Teams can drop a letter, and a Backspace for it ate the space after
    the previous mention (#310). Raises unless the box holds BASE again at the end."""
    now = await read_box_text(c)
    typed = typed_query(now, base, query)
    # First make sure the box still holds what was typed. A box emptied mid-stage (a stub sent) also lists nobody,
    # and blaming the picker would invite a retry on top of it (#221).
    if typed is None or not (typed or base.strip()):
        await watch_box(c, inserted, min_len=min_len)
        raise ComposeChanged()
    await watch_box(c, inserted)
    for typ in ("keyDown", "keyUp"):
        await c.s("Input.dispatchKeyEvent", {"type": typ, "key": "Escape", "code": "Escape",
                                              "windowsVirtualKeyCode": 27})
    now = box_text(await c.ev(op("compose_text", JS_TEXT)))  # the last thing before a Backspace is always a read
    typed = typed_query(now, base, query)
    if typed is None:
        raise ComposeChanged()
    for _ in range(2 * len(query) + 6):  # room for a Backspace Teams dropped
        if not typed:
            return
        await c.key("Backspace", "Backspace", 8)
        was = now
        for _ in range(20):  # wait until it shows: a second one sent on an old read would take one too many
            now = box_text(await c.ev(op("compose_text", JS_TEXT)))
            if now != was:
                break
            await nap(0.1)
        typed = typed_query(now, base, query)
        if typed is None:  # look again before blaming someone: the editor may be half way through a change
            now = await read_box_text(c)
            typed = typed_query(now, base, query)
        if typed is None:
            await watch_box(c, inserted, typed=bool(base.strip()))
            raise ComposeChanged()
    if typed:
        raise StagerError("couldn't take back the typed @ text")


def is_mention_of(pill: str | None, name: str) -> bool:
    """The mention Teams put in reads NAME, exactly as the list lookup matched it."""
    return bool(squash(pill)) and mention_name(pill) == mention_name(name)


async def inserted_mention(c: CDP, name: str) -> str:
    """The text of the mention just put in, once it reads NAME; raises when it reads something else."""
    for _ in range(10):
        pill = await c.ev(op("last_mention", JS_LAST_MENTION)) or ""
        if is_mention_of(pill, name):
            return pill
        await nap(0.2)  # its name can show a moment after the element
    raise StagerError(f"Teams inserted a mention of someone other than {name}" if squash(pill) else
                      f"couldn't read whose mention Teams inserted for {name}")


async def one_match(c: CDP, name: str, reads: int) -> int:
    """How many suggestions are named NAME: the first count that isn't 1, else 1 after READS reads 0.2 s apart."""
    for i in range(reads):
        if i:
            await nap(0.2)
        n = len((await c.ev(op("mention_find", JS_MENTION_FIND, name=name)))["matches"])
        if n != 1:
            break
    return n


async def same_box(c: CDP, inserted: int, expect: str | None) -> str:
    """The box's text, after checking it still holds EXPECT (None: not known yet) and the mentions put in. Text
    someone typed between two steps must not become part of what a later clean-up erases (#310)."""
    await watch_box(c, inserted, typed=inserted > 0)
    base = await read_box_text(c)
    if expect is not None and squash(base) != squash(expect):
        await watch_box(c, inserted, typed=inserted > 0)
        raise ComposeChanged()
    return base


async def insert_mentions(c: CDP, names: list[str]) -> list[str]:
    """Put a real @mention of each name in the box, in order. Returns the names found only by a shorter query."""
    loose: list[str] = []
    expect = None  # what the box must hold between steps, once this stage put something in it
    inserted = 0  # mentions this stage put in the box; a drop below it means the box was emptied (sent?)
    for name in names:
        if ADD_SOMEONE_RE.match(name):
            raise StagerError(f"refusing --mention {name!r}: that is an add-people row, not a person", 2)
        await watch_box(c, inserted, typed=inserted > 0)  # between steps (#221)
        before = await c.ev(op("mention_count", JS_MENTION_COUNT))
        m = None
        for q in mention_queries(name):
            await c.ev(op("caret_end", JS_CARET))
            # "@" + q goes in now: the box must then hold at least base + len(q) chars (one of slack). A stub
            # sent while the query is typed leaves only the retyped last letter, even for the first mention.
            want = await c.ev(op("compose_len", JS_LEN)) + len(q)
            expect = base = await same_box(c, inserted, expect)
            try:
                hits = await type_mention_query(c, q, name, base)
            except StagerError:
                await take_back_query(c, q, base, inserted, want)
                raise
            if hits:
                m = hits[0]
                break
            await take_back_query(c, q, base, inserted, want)  # never leave "@Name" behind as plain text
        if m is None:
            raise StagerError(f"no mention suggestion for {name}")
        # A shorter query lists more people and fills in later, so a namesake may still come: keep looking (#310).
        shorter = q != " ".join(name.split())
        same = await one_match(c, name, 6 if shorter else 1)
        if same == 1:
            m = await mention_hit_point(c, m, name)
            same = await one_match(c, name, 1)
        if m is None or same != 1:  # never click a point that would land on something else (#277), or a guess
            await take_back_query(c, q, base, inserted, want)
            raise StagerError(f"ambiguous: {same} mention suggestions named {name}" if same > 1 else
                              f"the suggestion for {name} is covered at its centre; nothing clicked" if same else
                              f"the suggestion for {name} went away; nothing clicked")
        await c.click(m["x"], m["y"])
        for _ in range(20):
            if await c.ev(op("mention_count", JS_MENTION_COUNT)) == before + 1:
                break
            await nap(0.3)
        else:
            await watch_box(c, inserted)
            raise StagerError(f"picking the suggestion for {name} did not insert a mention")
        pill = await inserted_mention(c, name)  # the list can move under the click (#310)
        await c.ev(op("caret_end", JS_CARET))
        await c.s("Input.insertText", {"text": " "})
        inserted += 1
        await watch_box(c, inserted)  # after each step (#221)
        expect = base + pill + " "
        if shorter:
            loose.append(name)
    await same_box(c, inserted, expect)
    return loose


def _prose_spans(md: str):
    """Yield (line_no, text) for the prose of MD: fenced code blocks and `inline code` left out."""
    fenced = False
    for n, line in enumerate(md.split("\n")):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if not fenced:
            for k, part in enumerate(re.split(r"(`[^`]*`)", line)):
                if k % 2 == 0:
                    yield n, part


# "@" then up to four capitalised words; not after a word, "/", "." or ":" (mail addresses, URLs, @types/x).
_AT_NAME = re.compile(r"(?<![\w@./:])@([^\W\d_][\w'-]*(?:[ \t]+[^\W\d_][\w'-]*){0,3})")


def at_literals(md: str) -> list[list[str]]:
    """Every @Name in the prose of MD (outside code), as its run of capitalised words (["Ann", "Lee", ...]):
    where the name ends is for the resolver to decide against the people it knows."""
    out = []
    for _, text in _prose_spans(md):
        for mt in _AT_NAME.finditer(text):
            words = []
            for w in mt.group(1).split():
                if not w[0].isupper():
                    break
                words.append(w.rstrip("'-"))
            if words:
                out.append(words)
    return out


def _first_name_aliases(names: list[str]) -> dict[str, str]:
    """first name (lowercase) -> the one full name in NAMES with it; first names two names share are left out."""
    firsts: dict[str, list[str]] = {}
    for n in names:
        parts = n.split()
        if len(parts) > 1:
            firsts.setdefault(parts[0].lower(), []).append(n)
    return {f: v[0] for f, v in firsts.items() if len(v) == 1}


def covered_by(words: list[str], names: list[str]) -> str | None:
    """The NAMES entry an @-literal (its words) stands for: a full name its words start with, else, for a
    one-word literal, the one name with that first name. None: the literal would paste as plain text."""
    low = {" ".join(n.split()).lower(): n for n in names}
    for k in range(len(words), 0, -1):
        hit = low.get(" ".join(words[:k]).lower())
        if hit:
            return hit
    return _first_name_aliases(names).get(words[0].lower()) if len(words) == 1 else None


def unlisted_at_literals(md: str, names: list[str]) -> list[str]:
    """The @-literals of MD that no NAMES entry covers, as typed ("@Ann Lee"), in order, once each."""
    out = []
    for words in at_literals(md):
        if covered_by(words, names) is None:
            lit = "@" + " ".join(words)
            if lit not in out:
                out.append(lit)
    return out


def strip_mention_literals(md: str, names: list[str]) -> str:
    """Drop a literal @NAME (and one following blank) from the draft text: the real mention replaces it.
    @First counts too when exactly one NAME has that first name and no other capitalised word follows. Fenced code blocks and `inline code`
    are left alone."""
    forms = sorted({" ".join(n.split()) for n in names if n.strip()}, key=len, reverse=True)
    firsts = [n.split()[0] for n in _first_name_aliases(names).values()]
    out, fenced = [], False
    for line in md.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            out.append(line)
            continue
        if fenced:
            out.append(line)
            continue
        parts = re.split(r"(`[^`]*`)", line)  # odd indexes are inline code spans
        for i in range(0, len(parts), 2):
            for n in forms:
                parts[i] = re.sub(r"(?<!\w)@" + re.escape(n) + r"(?!\w)[ \t]?", "", parts[i])
            for n in firsts:  # @First alone, not @First Other (a different person, left for the check)
                parts[i] = re.sub(r"(?<!\w)@" + re.escape(n) + r"(?!\w)([ \t]?)(?=([ \t]*)(\w?))",
                                  lambda mt: mt.group(0) if mt.group(3)[:1].isupper() else "", parts[i])
        out.append("".join(parts))
    return "\n".join(out)


# ---- the compose box, read-only (#302) ---------------------------------------------------------------
# How a compose box is read (op compose_state) and compared with what a stage puts there. `drafts send` checks
# a box with these before its one press, and --replace-if-box-md before clearing. They live here so the stager
# never imports the sender, the one module that can press Send.

MARKUP_TAGS = {"b": "strong", "strong": "strong", "i": "em", "em": "em", "code": "code", "pre": "pre",
               "ul": "ul", "ol": "ol", "li": "li", **{f"h{n}": f"h{n}" for n in range(1, 7)}}
JS_COMPOSE_STATE = (
    _FOOTER_JS + f"const e=ED();if(!e)return null;const ms={json.dumps(MENTION_SEL)}, tags={json.dumps(MARKUP_TAGS)};"
    + f"const chips={json.dumps(CHIP_SEL)}, controls={json.dumps(ATTACH_SEL + ',' + SEND_GUARD)};"
    + f"const remove={json.dumps(CHIP_REMOVE_SEL)}, sendSel={json.dumps(SEND_GUARD)};"
    + JS_PALETTE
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
    // Teams web's own code block (#319): <pre class="language-x skipProofing" itemid="codeBlockEditor-<uuid>"
    // spellcheck="false"> holding one bare <code> of text and bare <br>. Only that exact shape; a pre with any other
    // class or attribute refuses. Its text is compared exactly (codeText), since squash() drops every space.
    const codeBlockId=/^codeBlockEditor-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
    const teamsCodeBlock=p=>{
      const c=p.firstChild, names=[...p.classList];
      return p.localName==='pre' && p.namespaceURI===htmlNamespace && !p.shadowRoot &&
        p.attributes.length===3 &&
        names.length===2 && names.includes('skipProofing') &&
        names.some(name=>/^language-[A-Za-z0-9_+#.-]+$/.test(name)) &&
        codeBlockId.test(p.getAttribute('itemid')) && p.getAttribute('spellcheck')==='false' &&
        p.childNodes.length===1 && c.localName==='code' && c.namespaceURI===htmlNamespace &&
        c.attributes.length===0 && !c.shadowRoot && [...c.childNodes].every(k=>k.nodeType===Node.TEXT_NODE ||
          (k.localName==='br' && k.namespaceURI===htmlNamespace && k.attributes.length===0));
    };
    const codeText=n=>[...n.childNodes].map(c=>c.nodeType===Node.TEXT_NODE ? c.data :
      c.localName==='br' ? '\n' : c.nodeType===Node.ELEMENT_NODE ? codeText(c) : '').join('');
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
    // Teams' feedback button under its suggested replies; only feedbackButton (in smartItem) lets it through.
    const FEEDBACK='[data-tid="sr-feedback-trigger"]';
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
    // loose text or any other element still refuses. One button has no text (live, 2026-12): the feedback button,
    // exactly a plain span of one or two path-only svg icons beside the suggestions; anywhere else, twice, or opened
    // (aria-expanded, aria-pressed) it refuses.
    const smartReplies = n => n.matches('div[data-tid="smart-replies-renderer"][role="toolbar"]') &&
      !!n.parentElement && !!n.parentElement.closest(GUTTER) && !n.contains(e) && !n.matches(chips) && !extra(n);
    const suggestion = n => n.matches(button) && !n.matches('a,input,'+FEEDBACK+','+controls+','+chips) && !extra(n) &&
      !!n.textContent.trim() && [...n.querySelectorAll('*')].every(d => plainBox(d) && !pictured(d) &&
        !d.shadowRoot && !d.matches(button+','+chips) && !d.hasAttribute('data-tid') && !d.hasAttribute('role'));
    const elementsOnly = n => [...n.childNodes].every(c => blank(c) || c.nodeType===Node.ELEMENT_NODE);
    const svgPart = (n,name,roles) => n.namespaceURI===svgNamespace && n.localName===name && !n.shadowRoot &&
      !n.hasAttribute('data-tid') && roles.includes(n.getAttribute('role'));
    const svgIcon = n => svgPart(n,'svg',[null,'none','presentation']) && !extra(n,false,true) && elementsOnly(n) &&
      n.children.length>0 &&
      [...n.children].every(p => svgPart(p,'path',[null]) && !extra(p) && p.childNodes.length===0);
    const off = (n,name) => [null,'false'].includes(n.getAttribute(name));
    const feedbackButton = n => {
      if (!n.matches('button[role="button"]'+FEEDBACK) || n.matches(controls+','+chips) || extra(n) ||
          !off(n,'aria-expanded') || !off(n,'aria-pressed') || !elementsOnly(n) || n.children.length!==1 ||
          footer.querySelectorAll(FEEDBACK).length!==1) return false;
      // the suggestions sit beside it in one box; a button anywhere else in the toolbar (a popup's) refuses
      const bar=n.closest('[data-tid="smart-replies-renderer"]');
      if ([...bar.querySelectorAll(button)].some(b => b.parentElement!==n.parentElement)) return false;
      const s=n.children[0];
      return s.localName==='span' && untagged(s) && !s.hasAttribute('role') && elementsOnly(s) &&
        s.children.length>0 && s.children.length<=2 && [...s.children].every(svgIcon);
    };
    const smartItem = n => {
      if (blank(n)) return null;
      if (n.nodeType !== Node.ELEMENT_NODE) return n.parentElement;
      if (n.namespaceURI!==htmlNamespace) return n;
      if (tabsterDummy(n) || suggestion(n) || feedbackButton(n)) return null;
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
    // Whatever else let an element through (a chip, the keyboard hint, another button), a feedback button
    // outside the suggested replies toolbar is not Teams' own.
    const strayFeedback = () => [...footer.querySelectorAll(FEEDBACK)].find(n => {
      const bar=n.closest('[data-tid="smart-replies-renderer"]');
      return !e.contains(n) && !(bar && smartReplies(bar));
    });
    const offender=footer && (extra(footer) ? footer : unexpectedChild(footer,outside) || strayFeedback());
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
      const codeBlock=teamsCodeBlock(n);
      // class and style have their own checks here; any other attribute on a pre is not the stager's or Teams'.
      if(tag==='pre' && !codeBlock && [...n.attributes].some(a=>a.name!=='class' && a.name!=='style')){
        unexpected.push('attribute on pre');
      }
      // a div or p would show as its own line without changing codeText
      if(tag==='pre' && [...n.querySelectorAll('*')].some(d=>d.localName!=='code' && d.localName!=='br')){
        unexpected.push('element in pre');
      }
      if(!codeLanguage && !codeBlock && !pspan && !teamsMention(n) &&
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
      .map(a=>a.getAttribute('href')),mentions:ments.map(mentionText),markup,colors,unexpected,leftover,
      code:nodes.filter(n=>n.localName==='pre').map(p=>codeText(p).replace(/\u00a0/g,' '))};
    """)


class Retry(str):
    """A refusal reason a re-stage can clear. A list of reasons is a retry only when every one is."""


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
    got_code, want_code = list(box.get("code") or []), want.get("code") or []
    if got_code != want_code:
        k = next((j for j in range(min(len(got_code), len(want_code))) if got_code[j] != want_code[j]),
                 min(len(got_code), len(want_code)))
        a, b = (x[k] if k < len(x) else "" for x in (want_code, got_code))
        why.append(page(f"code block {k + 1} differs from the staged draft (staged {len(want_code)} block(s), "
                        f"{len(a)} chars sha256 {_short_hash(a)}; box {len(got_code)}, {len(b)} chars "
                        f"sha256 {_short_hash(b)})"))
    got_c, want_c = color_runs(box.get("colors")), want.get("colors") or []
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
            miss = unmatched(want["pages"], chips)
            if miss:
                why.append(Retry(f"no chip for {', '.join(os.path.basename(x) for x in miss)}"))
    return why


def compose_want(md: str, mentions: list[str]) -> dict:
    """What staging md with these picked mentions puts in the compose box, in compare()'s terms: the mentions
    (in order), then the rendered text, its links, formatting and colors."""
    plain = strip_mention_literals(md, mentions).rstrip("\r\n")  # as stage() pastes it
    h = md_to_html(plain)
    links = [htmllib.unescape(x) for x in re.findall(r'<a href="([^"]*)"', h)]
    code = [htmllib.unescape(x).replace("\u00a0", " ") for x in re.findall(r"<pre><code>(.*?)</code></pre>", h, re.S)]
    return {"text": "".join(mentions) + _html_text(h), "links": links, "mentions": list(mentions), "code": code,
            "markup": ComposeMarkup(h).elements, "colors": html_color_runs(h)}



def compose_state_js(target: dict | None = None) -> str:
    """JS_COMPOSE_STATE, or for a channelTarget the same reading with that kind's Post or Reply button in the place
    of Send, and without the chat's allowance for plain text beside Send: in a channel that could be a subject line.
    Everything else in the box is judged alike."""
    if target is None:
        return JS_COMPOSE_STATE
    press, js = tct.PRESS_SEL[target["kind"]], JS_COMPOSE_STATE
    for old, new in ((f"controls={json.dumps(ATTACH_SEL + ',' + SEND_GUARD)};",
                      f"controls={json.dumps(ATTACH_SEL + ',' + press)};"),
                     (f"sendSel={json.dumps(SEND_GUARD)};", f"sendSel={json.dumps(press)};"),
                     ("const sendLabel = n => childless(n)", "const sendLabel = n => false && childless(n)"),
                     ("""'[data-tid*="reply" i]';""", f"""'[data-tid*="reply" i]:not({press})';""")):
        assert js.count(old) == 1
        js = js.replace(old, new)
    return js


async def box_is_ours(c: CDP, a) -> None:
    """--replace-if-box-md (#302): the compose box holds text; return only when it is the earlier stage it names
    (that body as the stager renders it, its --replace-if-box-mention names first), compared the way
    `drafts send` compares a box with a staged draft (text, links, mentions, markup and colors; attachment chips
    are not compared). Anything else, a box that can't be read included, raises reason "box_not_ours" before
    anything is cleared. The message names counts and short hashes only, never the box's text."""
    n = -1
    try:
        with open(a.replace_if_box_md, encoding="utf-8") as fh:
            prev = fh.read()
        want = {**compose_want(prev, list(a.replace_if_box_mention)), "pages": []}
        names = list(Counter(os.path.basename(x) for x in a.replace_if_box_attach).items())
        box = await c.ev(op("compose_state", compose_state_js(c.channel), attachmentCounts=names))
        if isinstance(box, dict):
            n = len(squash(box.get("text")))
        why = compare(want, box, None)
    except StagerError:
        raise
    except Exception as e:  # noqa: BLE001 - fail closed: a box that can't be compared is not ours
        why = [f"the compose box could not be compared ({type(e).__name__})"]
    if why:
        raise StagerError(f"compose box holds {n} chars (whitespace aside) that are not the earlier stage "
                          "(--replace-if-box): " + "; ".join(_redact_reason(w) for w in why) + "; nothing cleared",
                          1, reason="box_not_ours")
    log("replace-if-box: the compose box is the earlier stage; clearing it")


def _redact_reason(w: str) -> str:
    """compare()'s reasons name counts, positions and short hashes, except the 'unexpected elements' one, which
    lists what the page reports (tags, roles, labels): keep only that it had some, never page text."""
    w = str(w)
    if w.startswith("the compose box contains unexpected elements"):
        return "the compose box contains unexpected elements or formatting"
    return w


async def stage(a) -> dict:
    app = resolve_port(a)
    log(f"port {a.cdp_port}, {'app' if app else 'browser'} mode")
    # kit #870: never a final newline in the box (drafts written before held one): it shows as a blank last line
    plain = strip_mention_literals(open(a.md, encoding="utf-8").read(), a.mention).rstrip("\r\n")
    html = md_to_html(plain)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{a.cdp_port}/json/version", timeout=5) as r:
            ws_url = json.load(r)["webSocketDebuggerUrl"]
    except Exception:
        raise StagerError(f"no browser on DevTools port {a.cdp_port}; start one with --remote-debugging-port")
    try:
        from websockets.asyncio.client import connect
    except ImportError:  # older websockets
        from websockets import connect
    step("connecting to the browser")
    async with connect(ws_url, max_size=None, ping_interval=None) as ws:
        c = CDP(ws)
        try:
            step("finding the Teams tab")
            tid = await find_tab(c, a.tab, a.chat, app)
            c.app = app
            c.tab_url = next((t.get("url", "") for t in (await c.send("Target.getTargets")).get("targetInfos", [])
                              if t.get("targetId") == tid), "")
            c.session = (await c.send("Target.attachToTarget", {"targetId": tid, "flatten": True}))["sessionId"]
            step("checking the tab is visible")  # a background tab (document.hidden) ignores rail clicks (#174)
            a.tab_state = await make_visible(c, tid)
            # known: the chat that opened is an existing one, proven by its title or id, so the compose-box
            # checks below apply; a chat started with New message has neither yet (the To chips are its check)
            reused = False
            gname = getattr(a, "group_name", None)
            picked = None  # the thread id Teams showed after the To chips: the chat was opened with New message
            members = split_members(a.chat)
            # a label cut short ("Ann, Bo, +3") names no one in the To picker: its thread id finds it in the rail
            group = len(members) >= 2 and not any(re.fullmatch(r"\+\d+", x) for x in members)
            # Q1109: a 1:1 thread id is one person whatever its label holds: opened by that id, never New message
            group = group and not is_one_on_one(a.thread_id)
            channel = c.channel = getattr(a, "channel_target", None)
            if channel:  # #317: by the channel's id only, never the chat path
                step("opening the channel" if channel["kind"] == "channel-post" else "opening the thread")
                title = await open_channel(c, channel)
            elif (group or a.new_chat or gname) and not a.edit_sent:
                # Q896: people (a group, or a --new-chat 1:1) go through New message and the To picker, never the
                # top search: Teams itself shows the chat these people already have (#223 asked for exactly that),
                # else a new one; --group-name makes it a new group even when one exists
                step("opening the chat with New message")
                try:
                    title, stale = await new_chat(c, a.chat, gname)
                    picked = await resolve_picked(c, len(members), stale) or ""
                except NoSuchPerson as exc:
                    if a.new_chat or gname:
                        raise
                    # "Sales and Marketing" splits like a group but is a titled chat: the rail (then search) has it
                    print(f"drafts_stager: {exc} in the To picker; looking for a chat titled {a.chat}", file=sys.stderr)
                    step("opening the chat")
                    try:
                        title = await open_chat(c, a.chat, a.thread_id)
                    except ChatNotFound as exc2:
                        raise StagerError(f"{exc2}; To picker: {exc}") from None
            else:
                step("opening the chat")
                try:
                    title = await open_chat(c, a.chat, a.thread_id)
                except ChatNotFound as exc:
                    if a.edit_sent:
                        raise
                    # Q896: a person who has no chat in the rail or search yet: New message, not a give-up
                    print(f"drafts_stager: {exc}; starting it with New message", file=sys.stderr)
                    step("opening the chat with New message")
                    try:
                        title, stale = await new_chat(c, a.chat)
                    except StagerError as exc2:
                        raise StagerError(f"{exc}; New message: {exc2}") from None
                    picked = await resolve_picked(c, 1, stale) or ""
            if picked is not None:
                reused = bool(picked) and not is_preview(picked)
                if gname and reused:
                    raise StagerError(f"Teams opened an existing chat although --group-name asked for a new group "
                                      f"({a.chat}); stopping before the compose box")
                if reused and a.thread_id and picked != a.thread_id:
                    print(f"drafts_stager: Teams opened {picked} for {a.chat}, not the cached {a.thread_id}; "
                          "the To chips name the people, so staging there", file=sys.stderr)
                if reused and getattr(a, "only_new_chat", False):
                    raise StagerError(f"{a.chat} already have a chat (thread {picked}), and this draft is for a new "
                                      "one; stopping before the compose box. Send to that chat by its thread id",
                                      1, reason="chat_exists")
                if reused:
                    print(f"drafts_stager: {a.chat} already have a chat; Teams opened it", file=sys.stderr)
            if getattr(a, "only_new_chat", False) and not is_preview(picked):
                raise StagerError(f"Teams showed no new-chat id for {a.chat} after the To picks, so it can't be told "
                                  "that this is a new chat; stopping before the compose box")
            known = picked is None
            if a.edit_sent:
                return await edit_sent(c, a, title, html, plain)

            step("waiting for the compose box")
            for _ in range(20):
                if await c.ev(op("editor_ready", "return !!ED()")):
                    break
                await nap(0.5)
            step("clearing the compose box")
            if channel:
                await check_channel(c, channel)
            elif known:
                title = await check_open(c, a.chat, a.thread_id)
            else:
                await check_picked(c, a.chat, picked)
            existing = await c.ev(op("compose_len", JS_LEN))
            if getattr(a, "replace_if_box_md", None) and (existing > 0 or await settled_chip_names(c)):
                # #302: clear only our own earlier stage, read in this same run right before the clearing. A box
                # with no text but attachment chips is compared too: the implied --only-these-attachments would
                # otherwise remove someone's attachments unchecked
                await box_is_ours(c, a)
            elif existing > 0 and not a.replace:
                md = getattr(a, "md", None) or ""
                did = (os.path.basename(os.path.dirname(md)) if os.path.basename(md) == "draft.md" else "") or "<id>"
                raise StagerError(f"compose box already holds {existing} chars; rerun with "
                                  f"`whosaid drafts stage {did} --replace` to overwrite", reason="box_not_empty")
            hands_off("Send")  # before the first keystroke in the compose box (#221)
            await clear_compose(c)
            if await c.ev(op("compose_len", JS_LEN)) > 0:
                raise StagerError("couldn't clear the compose box; clear it by hand and rerun")
            if a.only_these_attachments:
                step("removing old attachments")
                await remove_chips(c, bool(a.attach))

            # Why mentions go before the body (#221): #221 asked whether the body could go in first, so a stray
            # Enter during the slow mention picks sends less. Not done, for three reasons. (1) The PLACEMENT RULE
            # puts the mentions at the START, and the only caret move proven on the real app is "caret at the
            # end" (JS_CARET); typing "@query" at the start of a pasted rich body, then the space, the retype
            # Backspace and the take_back_query clean-up all at that spot, is unverified, and the mention path
            # already took three live-found fixes (#183, the lazy first key, one-letter names). (2) The body's
            # first block can be a heading, list or code fence, so a mention typed at its start would land
            # inside that block. (3) It wouldn't make Enter harmless: an Enter mid-mention would send the whole
            # body plus a half mention, a stub that looks finished. Instead: the hands-off warning above, and
            # watch_box after every mention step and before the paste, which stops on an emptied box.
            loose = []
            if a.mention:  # after the clearing, so the mentions lead the message
                step("inserting mentions")
                try:
                    loose = await insert_mentions(c, a.mention)
                except ComposeEmptied:
                    raise  # touch nothing: the box may hold what the user typed since, and no retry hint
                except StagerError as exc:
                    left = -1
                    try:
                        await clear_compose(c)  # don't leave a half-typed "@NAME" behind
                        left = await c.ev(op("compose_len", JS_LEN))
                    except StagerError:
                        pass
                    if left != 0:
                        raise StagerError(f"{exc}; the compose box may still hold the typed @ text, clear it in "
                                          "Teams before staging again") from exc
                    raise
                await c.ev(op("caret_end", JS_CARET))
                await watch_box(c, len(a.mention))  # the last mention still there: don't paste into a fresh box

            step("pasting the draft")
            if channel:
                await check_channel(c, channel)
            elif known:
                title = await check_open(c, a.chat, a.thread_id)
            else:
                await check_picked(c, a.chat, picked)
            pasted = await c.ev(op("paste", JS_PASTE, html=html, plain=plain))
            if not pasted or not pasted.get("len"):
                raise StagerError("paste left the compose box empty")
            await check_colors(c, html)

            if a.attach:
                step("attaching pages")
                try:
                    await attach(c, a.attach, app)
                except StagerError as e:  # the paste already happened: say the chat is half-staged
                    raise StagerError(f"{e} (the draft text is already in the compose box, without the "
                                      f"attachment; rerun the stage to replace it)") from None

            if a.focus:  # opt-in: raising the browser takes the user's focus
                step("focusing the tab")
                await bring_to_front(c, tid)
            step("removing link previews")
            previews = await remove_link_previews(c, bool(pasted.get("links")) or "http" in plain)
            await c.ev(op("caret_end", JS_CARET))
            fin = await c.ev(op("final", JS_FINAL))
            measured = max(len(await chip_names(c) or []),  # chips actually in the compose box, not what was asked
                           len(await c.ev(op("footer_chip_names", JS_FOOTER_CHIP_NAMES)) or [])) if a.attach else \
                len(await chip_names(c) or [])
            if channel:
                await check_channel(c, channel)  # still there after the paste and the attachments
            if known:
                title = await c.ev(op("title", "return document.title")) or title  # "chat": where the text is now
            out = {"sent": False, "chat": title, "chars": fin["len"], "links": fin["links"],
                   "attachments": measured, "mentions": len(a.mention), "focused": bool(a.focus),
                   "tab": a.tab_state, "previews_removed": previews,
                   "surface": "app" if app else "browser", "target": tid}  # #302: where it staged
            if loose:
                out["mentions_by_shorter_name"] = loose
                print(f"drafts_stager: Teams' @ list had nobody for the full name of {', '.join(loose)}, only for a "
                      "shorter one, and a long list can leave a namesake out; check it is the right person before "
                      "you send", file=sys.stderr)
            if getattr(a, "only_new_chat", False):
                out["new_chat"] = True  # #315: the open chat is a 19:preview- one, made by the first send
            if reused:
                out["existing_chat"] = True  # New message landed in the chat these people already have
            if channel:
                out.update(thread_id=channel["channelId"], channelTarget=channel)
            elif a.thread_id and known:
                out["thread_id"] = a.thread_id
            elif reused:
                out["thread_id"] = picked  # the real chat Teams opened; a 19:preview- id is never reported
            if gname:
                out["group_name"] = gname
            return out
        finally:
            c.reader.cancel()


async def check_colors(c: CDP, html: str, edit: bool = False) -> None:
    """A draft with text color (#283): the box must hold the same colored text runs, slot for slot. Teams
    drops a pasted color it has no palette slot for in the current theme, and a person who presses Send in
    Teams would post the message without it."""
    want = html_color_runs(html)
    if not want:
        return
    got = color_runs(await c.ev(op("edit_color_runs", JS_EDIT_COLOR_RUNS) if edit else op("color_runs", JS_COLOR_RUNS)))
    if got != want:
        k = next((j for j in range(min(len(got), len(want))) if got[j] != want[j]), min(len(got), len(want)))
        box, then = ("edit box", "Esc cancels the edit") if edit else ("compose box", "clear it in Teams before staging again")
        raise StagerError(f"Teams changed the draft's text color: staged {len(want)} colored run(s), the {box} "
                          f"holds {len(got)}, first difference at run {k + 1}. The draft text is in the {box} "
                          f"without it; {then}")


def _norm_text(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


async def edit_sent(c: CDP, a, title: str, html: str, plain: str) -> dict:
    """Load the new text into Teams' Edit box on our matching sent message. Never saves."""
    from drafts import same_message  # the outbox's own "this chat message is that draft" rule
    c.edit_mode = True
    want = open(a.match_file, encoding="utf-8").read()
    step("finding your message")
    hits: list[dict] = []
    for _ in range(20):
        msgs = await c.ev(op("own_msgs", JS_OWN_MSGS)) or []
        hits = [m for m in msgs if same_message(want, m.get("text") or "")]
        if hits:
            break
        await nap(0.5)
    if not hits:
        raise StagerError(f"no message of yours in {a.chat} matches the sent text (is it loaded in the chat?)")
    if len(hits) > 1:
        raise StagerError(f"ambiguous: {len(hits)} of your messages in {a.chat} match the sent text")
    key = _norm_text(hits[0]["text"])[:60]
    newer = await c.ev(op("newer_others", JS_NEWER_OTHERS, key=key)) or 0
    if newer > 0 and not a.allow_newer:
        raise StagerError(f"{newer} newer message(s) from others after yours in {a.chat}; editing an answered "
                          "message can confuse the thread (--allow-newer to edit anyway)")
    step("opening Edit on it")
    got: dict | None = None
    for _ in range(10):
        got = await c.ev(op("msg_actions", JS_MSG_ACTIONS, key=key))
        if not got or not got.get("at"):
            raise StagerError("that message left the chat view; rerun")
        # hover first, then read: the one floating toolbar may still show for the last message hovered
        await c.s("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": got["at"]["x"], "y": got["at"]["y"]})
        await nap(0.3)
        got = await c.ev(op("msg_actions", JS_MSG_ACTIONS, key=key))
        if got and (got.get("edit") or got.get("more")):
            break
    if not got or not got.get("at"):
        raise StagerError("that message left the chat view; rerun")
    if got.get("edit"):  # the desktop app: an Edit button on the hover toolbar
        await c.click(got["edit"]["x"], got["edit"]["y"])
    else:
        more = got.get("more")
        if not more:
            raise StagerError("no Edit or More options control on that message")
        await c.click(more["x"], more["y"])
        item = None
        for _ in range(10):
            await nap(0.3)
            item = await c.ev(op("menu_item", JS_MENU_ITEM, label="Edit"))
            if item:
                break
        if not item:
            raise StagerError("no Edit item in that message's menu (only your own messages can be edited)")
        await c.click(item["x"], item["y"])
    step("waiting for the edit box")
    ready = {"editors": 0, "text": ""}
    for _ in range(20):
        ready = await c.ev(op("edit_ready", JS_EDIT_READY))
        if ready["editors"] == 1:
            break
        await nap(0.3)
    if ready["editors"] != 1:
        raise StagerError(f"expected one edit box after Edit, found {ready['editors']}")
    if not _norm_text(ready["text"]).startswith(key[:40]):
        raise StagerError("the edit box doesn't hold the message we picked; stopping (press Esc in Teams)")
    step("replacing the text")
    hands_off("click Done")  # an Enter in the edit box saves it half-replaced (#221)
    for _ in range(3):
        if await c.ev(op("edit_len", JS_EDIT_LEN)) <= 0:
            break
        await c.ev(op("edit_select", JS_EDIT_SELECT))
        await c.key("Backspace", "Backspace", 8)
        await nap(0.4)
    if await c.ev(op("edit_len", JS_EDIT_LEN)) != 0:
        raise StagerError("couldn't clear the edit box; press Esc in Teams to cancel the edit")
    res = await c.ev(op("edit_paste", JS_EDIT_PASTE, html=html, plain=plain))
    if not res or (res.get("len") or 0) <= 0:
        # #221: the edit box can show a paste a moment later (a check right after it once read empty while
        # the box held all 276 chars). Re-read the edit box inside the message item for up to 0.8 s, in real
        # time (not nap(): the page's timing doesn't scale with WHOSAID_STAGER_TIME_SCALE).
        loop = asyncio.get_running_loop()
        end = loop.time() + 0.8
        while True:
            await asyncio.sleep(0.1)
            res = await c.ev(op("edit_check", JS_EDIT_CHECK))
            if (res and (res.get("len") or 0) > 0) or loop.time() >= end:
                break
    if not res or (res.get("len") or 0) <= 0:
        raise StagerError("the edit box still looks empty after the paste; check the edit box in Teams: if the "
                          "new text is there, save it, if not, Esc cancels the edit")
    await check_colors(c, html, edit=True)
    return {"sent": False, "saved": False, "edit": True, "chat": title, "chars": res["len"], "links": res["links"]}


def front_app_pid() -> int | None:
    """The frontmost macOS app's pid, else None (off macOS, or WHOSAID_STAGER_RESTORE_FRONT=0). lsappinfo needs
    no Automation consent and answers in a few ms. Best effort: never raises."""
    if sys.platform != "darwin" or os.environ.get("WHOSAID_STAGER_RESTORE_FRONT", "1") == "0":
        return None
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True, timeout=2).stdout.strip()
        if not asn:
            return None
        info = subprocess.run(["lsappinfo", "info", "-only", "pid", asn], capture_output=True, text=True,
                              timeout=2).stdout
        m = re.search(r'"?pid"?\s*=\s*(\d+)', info)
        return int(m.group(1)) if m else None
    except Exception:  # noqa: BLE001 - focus bookkeeping must never stop a stage
        return None


def restore_front_app(pid: int | None) -> bool:
    """Put the app with this pid back in front if another app took the front. True only when osascript
    succeeded AND that app reads as the front again (a System Events denial exits non-zero and changes
    nothing: reporting it as restored would hide exactly the focus theft this exists to undo)."""
    if pid is None or front_app_pid() in (None, pid):
        return False
    try:
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to set frontmost of '
                            f"(first process whose unix id is {int(pid)}) to true"],
                           capture_output=True, timeout=3)
    except Exception:  # noqa: BLE001
        return False
    return r.returncode == 0 and front_app_pid() == pid


async def make_visible(c: CDP, tid: str) -> str:
    """Rail clicks need a visible tab (#174), but raising the browser takes the user's focus. Measured on macOS:
    the Teams app window reports visibilityState "visible" while other apps are in front, so a visible tab is
    left alone ("visible"). A hidden one is activated, then the app that was in front is put back
    ("activated"); if that hides the tab again, it is raised and left in front ("raised")."""
    if await c.ev(op("visibility", JS_VISIBILITY)) == "visible":
        return "visible"
    pid = front_app_pid()
    await bring_to_front(c, tid)
    if not restore_front_app(pid):
        return "raised"
    await nap(0.3)
    if await c.ev(op("visibility", JS_VISIBILITY)) == "visible":
        return "activated"
    await bring_to_front(c, tid)  # the tab needs the front after all: the old behavior
    return "raised"


async def bring_to_front(c: CDP, tid: str):
    await c.send("Target.activateTarget", {"targetId": tid})
    try:
        await c.s("Page.bringToFront")
    except StagerError:
        pass


async def stage_with_deadline(a) -> dict:
    """stage() under one global cap; a hang becomes a clean error naming the step it was in."""
    step("starting")
    try:
        return await asyncio.wait_for(stage(a), deadline())
    except (asyncio.TimeoutError, TimeoutError):
        raise StagerError(f"timed out during {STEP[0]} (global limit {deadline():g}s)")


TEAMS_CONTAINER = os.path.expanduser("~/Library/Containers/com.microsoft.teams2/Data")


def app_stage_dir() -> str | None:
    """Where app mode copies pages before uploading them. The Teams desktop app is sandboxed: a path handed
    over CDP outside its container can't be read, so Teams shows the chip and drops it (proven 2026-11-11;
    a copy under the container's tmp uploads and stays). None when there is no container."""
    d = os.environ.get("WHOSAID_TEAMS_STAGE_DIR")
    if d:
        return d
    return os.path.join(TEAMS_CONTAINER, "tmp", "whosaid-stage") if os.path.isdir(TEAMS_CONTAINER) else None


async def attach(c: CDP, files: list[str], app: bool = False):
    """Upload the files, then prove it: the chips INSIDE the compose root grew by len(files) and each file
    name shows there, and stays. In app mode the upload is a same-named copy inside the Teams sandbox
    (copies older than an hour are pruned on the next run)."""
    root = app_stage_dir() if app else None
    if not root:
        return await _attach(c, files)
    import shutil
    import tempfile
    import time
    os.makedirs(root, exist_ok=True)
    for old in os.listdir(root):  # earlier runs' copies: kept an hour so a slow upload can finish reading
        p = os.path.join(root, old)
        if old.startswith("stage-") and time.time() - os.path.getmtime(p) > 3600:
            shutil.rmtree(p, ignore_errors=True)
    run = tempfile.mkdtemp(prefix="stage-", dir=root)
    copies = []
    for f in files:
        dst = os.path.join(run, os.path.basename(f))
        shutil.copyfile(f, dst)
        copies.append(dst)
    return await _attach(c, copies)


async def _attach(c: CDP, files: list[str]):
    """The file-chooser intercept is always switched off again, even on failure."""
    before = await settled_chip_names(c)
    log(f"attach {[os.path.basename(f) for f in files]}: chips before {before}")
    if before is None:
        raise StagerError("couldn't find the compose area to check the attachments")
    await c.s("Page.enable")
    await c.s("DOM.enable")
    await c.s("Page.setInterceptFileChooserDialog", {"enabled": True})
    try:
        await upload(c, files)
        names: list[str] = []
        for _ in range(40):
            names = await chip_names(c) or []
            if len(names) >= len(before) + len(files) and not unmatched(files, names):
                await chips_stay(c, files, len(before) + len(files))
                return
            await nap(0.5)
        missing = unmatched(files, names)
        log(f"attach: chips now {names}")
        raise StagerError(f"attachment chip for {(missing or files)[0]} never showed up in the compose box "
                          f"(chips {len(before)} -> {len(names)}, wanted +{len(files)})")
    finally:
        try:
            await asyncio.wait_for(c.s("Page.setInterceptFileChooserDialog", {"enabled": False}), 3)
        except Exception:
            pass  # the connection may be gone; nothing more to do


def chip_shows(name: str, text: str) -> bool:
    """The chip text names this file. OneDrive renames an upload whose name is already taken in the chat
    files folder ("page.html" -> "page 3.html", seen 2026-11-11 on a restage), and the chip then shows the
    new name, so a number before the extension still counts as this file."""
    stem, ext = os.path.splitext(name)
    return re.search(re.escape(stem) + r"(?: \d+)?" + re.escape(ext), text) is not None


def unmatched(files: list[str], names: list[str]) -> list[str]:
    """The files no chip names, each chip counted for one file only (exact names claimed first, so
    "a.html" and "a 2.html" in one stage can't share a chip)."""
    left = list(names)
    missing = []
    order = sorted(files, key=lambda f: not any(os.path.basename(f) in n for n in names))
    for f in order:
        base = os.path.basename(f)
        hit = next((n for n in left if base in n), None) or next((n for n in left if chip_shows(base, n)), None)
        if hit is None:
            missing.append(f)
        else:
            left.remove(hit)
    return [f for f in files if f in missing]


async def chips_stay(c: CDP, files: list[str], want: int, reads: int = 6, gap: float = 0.5):
    """A chip seen once is not an attachment: the Teams desktop app shows the chip for a moment and then
    removes it when the upload doesn't land (seen 2026-11-11: gone within 0.3s, no message). Every read
    over ~3s has to still hold WANT chips and one naming each file.
    But a short read is not yet a removal (2026-11-19: the stager said "removed it again" and the page went out
    with the message): it is rechecked in the compose footer, where a finished upload's card can re-render
    outside the root, and only two short reads IN A ROW fail, so one re-render mid-upload is not a failure."""
    def holds(names: list[str] | None) -> bool:
        return names is not None and len(names) >= want and not unmatched(files, names)

    # After the window, a pending single miss gets up to READS more reads for its second answer (None reads
    # don't count either way). Still unanswered then: not proof of a removal, so warn and go on; the
    # measured "attachments" count in the result says what is really there.
    misses, last, i = 0, None, 0
    while misses < 2:
        if i >= reads and not misses:
            return  # every read held
        if i >= 2 * reads:
            print("drafts_stager: warning: one attachment read came up short and the compose box gave no "
                  "second answer; check the attachment count before sending", file=sys.stderr)
            return
        i += 1
        await nap(gap)
        names = await chip_names(c)
        if names is None:
            continue  # the compose root re-rendering, not an answer
        if holds(names) or holds(await c.ev(op("footer_chip_names", JS_FOOTER_CHIP_NAMES))):
            misses = 0
            continue
        misses, last = misses + 1, names
    if misses:
        gone = unmatched(files, last or [])
        name = os.path.basename((gone or files)[0])
        raise StagerError(f"Teams showed the attachment chip for {name}, then removed it again (two reads in "
                          "a row, compose root and footer): the upload didn't land. Check the compose box "
                          "before attaching the page by hand in Teams")


async def upload(c: CDP, files: list[str]):
    async def input_node() -> int:
        doc = await c.s("DOM.getDocument", {"depth": -1, "pierce": True})
        return (await c.s("DOM.querySelector", {"nodeId": doc["root"]["nodeId"],
                                                 "selector": "input[type=file]"})).get("nodeId") or 0

    node = await input_node()
    if node:
        await c.s("DOM.setFileInputFiles", {"nodeId": node, "files": files})
    else:
        # Teams mounts its file input only once the Attach menu is open, and ignores untrusted clicks.
        pin = await c.ev(op("attach_btn", JS_ATTACH_BTN))
        if not pin:
            raise StagerError("no Attach files button in the compose box")
        await c.click(pin["x"], pin["y"])
        box = await c.ev(op("menu_upload", JS_MENU))
        node = await input_node()
        if node:
            await c.s("DOM.setFileInputFiles", {"nodeId": node, "files": files})
        else:
            if not box:
                raise StagerError("Attach menu has no 'Upload from this device'")
            await c.click(box["x"], box["y"])
            fc = None
            for _ in range(20):
                fc = next((e for e in c.events if e["method"] == "Page.fileChooserOpened"), None)
                if fc:
                    break
                await nap(0.25)
            if not fc:
                raise StagerError("couldn't open the attach file chooser")
            await c.s("DOM.setFileInputFiles", {"backendNodeId": fc["params"]["backendNodeId"], "files": files})
        for typ in ("keyDown", "keyUp"):
            await c.s("Input.dispatchKeyEvent", {"type": typ, "key": "Escape", "code": "Escape",
                                                  "windowsVirtualKeyCode": 27})


# ---- CLI ---------------------------------------------------------------------------------

def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="drafts_stager.py", description="Stage a draft in a Teams web chat. Never sends.")
    p.add_argument("--chat", required=True)
    p.add_argument("--md", required=True)
    p.add_argument("--attach", action="append", default=[])
    p.add_argument("--mention", action="append", default=[])
    p.add_argument("--replace", action="store_true")
    p.add_argument("--only-these-attachments", action="store_true")
    p.add_argument("--app-only", action="store_true",
                   help="stage only in the Teams desktop app; refuse (exit 1, reason no_app) when it doesn't answer")
    p.add_argument("--replace-if-box-md", metavar="FILE",
                   help="replace only when the compose box is empty or holds this earlier stage's body (implies "
                        "--replace); else exit 1, reason box_not_ours, nothing cleared")
    p.add_argument("--replace-if-box-mention", metavar="NAME", action="append", default=[],
                   help="a mention of that earlier stage, in order (repeatable; needs --replace-if-box-md)")
    p.add_argument("--replace-if-box-attach", metavar="FILE", action="append", default=[],
                   help="an attachment of that earlier stage: its name may show as a selected file in the box")
    p.add_argument("--new-chat", action="store_true")
    p.add_argument("--only-new-chat", action="store_true",
                   help="with --new-chat: stage only into a chat Teams shows as new (a 19:preview- id); a chat these "
                        "people already have is exit 1, reason chat_exists, before the compose box (#315)")
    p.add_argument("--group-name", help="start a NEW group chat with this name, even when these people already "
                   "have one (Teams' Add group name)")
    p.add_argument("--tab")
    p.add_argument("--thread-id", help="the chat's Teams thread id; the open chat must carry it")
    p.add_argument("--channel-target", metavar="JSON", help="stage a channel post or a reply to one thread, not a "
                   "chat: the channelTarget object of a stage file; --chat is then \"<team> > <channel>\" (#317)")
    p.add_argument("--cdp-port", type=int, default=None)
    p.add_argument("--bypass-outbox", action="store_true")
    p.add_argument("--focus", action="store_true",
                   help="bring the Teams tab to the front when done (default: leave the user's front app alone; "
                        "WHOSAID_STAGER_FOCUS=1 too)")
    p.add_argument("--edit-sent", action="store_true", help="edit your sent message matching --match-file")
    p.add_argument("--match-file", help="text of the sent message to edit (--edit-sent)")
    p.add_argument("--allow-newer", action="store_true",
                   help="--edit-sent: edit even when others posted after the message")
    a = p.parse_args(argv)  # argparse exits 2 on usage errors
    a.app_port = None
    a.relaunch_app = True  # Q849: a down Teams app is started (never during a call) before the browser
    a.focus = a.focus or os.environ.get("WHOSAID_STAGER_FOCUS") == "1"
    a.tab_state = None
    if a.cdp_port is None and os.environ.get("WHOSAID_CDP_PORT"):  # only read the env var when the flag is absent
        raw = os.environ["WHOSAID_CDP_PORT"]
        try:
            a.cdp_port = int(raw)
        except ValueError:
            raise StagerError(f"WHOSAID_CDP_PORT is not a port number: {raw!r}", 2)
    if a.cdp_port is None:  # neither set: the app port is probed in resolve_port()
        raw = os.environ.get("WHOSAID_TEAMS_CDP_PORT") or "9333"
        try:
            a.app_port = int(raw)
        except ValueError:
            raise StagerError(f"WHOSAID_TEAMS_CDP_PORT is not a port number: {raw!r}", 2)
    return a


def probe_browser(port: int, timeout: float = 1.0) -> str | None:
    """The "Browser" string of /json/version on port, or None when nothing answers."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as r:
            return str(json.load(r).get("Browser", ""))
    except Exception:
        return None


def port_target_ids(port: int, timeout: float = 1.0) -> set[str]:
    """The target ids /json/list shows on port (empty when nothing answers)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=timeout) as r:
            return {str(t.get("id")) for t in json.load(r) if isinstance(t, dict)}
    except Exception:
        return set()


def resolve_port(a) -> bool:
    """Settle a.cdp_port; True when it is the Teams desktop app's port (app mode). An explicit port (flag or
    WHOSAID_CDP_PORT) is used as given; it is app mode only when it is the app's port (WHOSAID_TEAMS_CDP_PORT,
    default 9333) and answers as the app (Edg/). --cdp-port 9333 once meant browser mode, so pages weren't copied
    into the app's sandbox and it dropped the chip (#263). Edge itself answers Edg/ too, with the same
    User-Agent, so any other port stays browser mode.
    --app-only (#302): every path that would end in browser mode raises StagerError(reason "no_app") instead,
    before anything connects, so no browser page is ever touched."""
    app = _resolve_port(a)
    if not app and getattr(a, "app_only", False):
        raise StagerError(f"--app-only: the Teams desktop app does not answer as Edg/ on its DevTools port "
                          f"({os.environ.get('WHOSAID_TEAMS_CDP_PORT') or '9333'}) or does not hold the tab; "
                          "nothing touched", 1, reason="no_app")
    return app


BROWSER_PORT_ENV = "WHOSAID_BROWSER_CDP_PORT"  # the browser endpoint the app path falls back to (default 9222)
RELAUNCH_ENV = "WHOSAID_TEAMS_RELAUNCH"  # 0: stage and send never start or relaunch the Teams app (Q849)


def browser_port() -> int:
    """The browser's DevTools port: WHOSAID_BROWSER_CDP_PORT, else 9222."""
    try:
        return int(os.environ.get(BROWSER_PORT_ENV) or "9222")
    except ValueError:
        return 9222


def _app_port() -> int | None:
    try:
        return int(os.environ.get("WHOSAID_TEAMS_CDP_PORT") or "9333")
    except ValueError:
        return None


def tab_problem(targets: list[dict], want: str, port: int | None) -> tuple[dict | None, str | None]:
    """Q849: the --tab target on this endpoint, or why it can't be used: not on this port at all, or on it but not a
    Teams page (another target type, or a URL IS_TEAMS doesn't match). The two used to read alike ("no Teams page")."""
    where = f"DevTools port {port}" if port is not None else "this DevTools port"
    t = next((t for t in targets if t.get("targetId") == want), None)
    if t is None:
        return None, f"no tab {want} on {where}"
    url = str(t.get("url") or "")
    if t.get("type") != "page" or not IS_TEAMS.search(url):
        host = urllib.parse.urlsplit(url).netloc or url[:40] or "no url"
        return None, f"tab {want} on {where} is not a Teams page ({t.get('type')}, {host})"
    return t, None


def relaunch_app(port: int) -> tuple[bool, str]:
    """Q849: the Teams app's DevTools port is down: start Teams with it (lib/teams_launch.py), or quit and relaunch a
    Teams running without it, but only when its mic is verifiably idle (a live call is never dropped; an unreadable
    mic state refuses). (up, what happened)."""
    if os.environ.get(RELAUNCH_ENV, "1") == "0":
        return False, f"{RELAUNCH_ENV}=0"
    try:
        import teams_launch
    except ImportError:
        return False, "teams_launch is not available"
    if not teams_launch.app_installed():
        return False, "the Teams app is not installed"
    try:
        res, _code = teams_launch.run(port, wait=float(os.environ.get("WHOSAID_TEAMS_RELAUNCH_WAIT") or "30"))
    except Exception as exc:  # a failed relaunch falls back like a down app; it never stops the stage by itself
        return False, f"relaunch failed: {exc}"
    action = res.get("action") or "failed"
    if res.get("up"):
        return True, action
    if action in ("launched", "relaunched"):
        return False, f"{action}, but the app did not answer on DevTools port {port} in time"
    return False, "relaunch " + action  # refused: the mic is busy or unreadable (a call may be live)


def _resolve_port(a) -> bool:
    quiet = getattr(a, "app_only", False)  # --app-only never falls back, so it never says "using the browser port"
    tab = getattr(a, "tab", None)
    bport = browser_port()
    if a.cdp_port is not None:
        app_port = _app_port()
        if tab and tab not in port_target_ids(a.cdp_port):
            # Q849: an explicit port that doesn't hold --tab used to stay put and fail the read-back with "no Teams
            # page <tab>" (a read-back sent to the app's port while the stager typed into a browser tab). The tab
            # names its endpoint: use the one that lists it.
            for p in dict.fromkeys(x for x in (app_port, bport) if x is not None and x != a.cdp_port):
                if tab in port_target_ids(p):
                    if not quiet:
                        print(f"tab {tab} is not on DevTools port {a.cdp_port}; using port {p}, which lists it",
                              file=sys.stderr)
                    a.cdp_port = p
                    break
        if app_port is None or a.cdp_port != app_port:
            return False
        b = probe_browser(a.cdp_port)
        return bool(b and b.startswith("Edg/"))
    b = probe_browser(a.app_port)
    if b is None and not tab and getattr(a, "relaunch_app", False):
        # Q849 order for stage and send: the Teams app; if its port is down, start or relaunch it (never during a
        # call); only then the browser. An explicit --tab goes to that tab's endpoint, so it never relaunches.
        up, what = relaunch_app(a.app_port)
        print(f"the Teams app's DevTools port {a.app_port} was down: {what}", file=sys.stderr)
        b = probe_browser(a.app_port) if up else None
    if b is not None and b.startswith("Edg/"):
        if tab and tab not in port_target_ids(a.app_port):
            # Q1109: --tab names a tab of another endpoint (the browser): the app's port would say "no tab"
            if quiet:
                return False
            print(f"tab {tab} is not in the Teams app on port {a.app_port}; using the browser port {bport}",
                  file=sys.stderr)
            a.cdp_port = bport
            return False
        a.cdp_port = a.app_port
        return True
    if quiet:
        return False
    if b is not None:
        print(f"port {a.app_port} is held by {b or 'an unknown program'}, not the Teams app; using the browser port "
              f"{bport}", file=sys.stderr)
    elif not tab:  # Q849: the fall to the browser is never silent
        print(f"no Teams app on DevTools port {a.app_port}; using the browser port {bport}", file=sys.stderr)
    a.cdp_port = bport
    return False


def check_channel_target(a: argparse.Namespace) -> None:
    """--channel-target: parsed in place, refused with anything that belongs to a chat, and refused with reason
    structure_unseen while this build can't use its kind."""
    if a.channel_target is None:
        return
    try:
        rec = {"channelTarget": json.loads(a.channel_target), "destination": a.chat, "threadId": a.thread_id}
        if rec["channelTarget"] is None:
            raise ValueError("channelTarget must be an object")
        a.channel_target = tct.parse(rec)
    except ValueError as exc:
        raise StagerError(f"--channel-target: {exc}", 2)
    if a.edit_sent or a.new_chat or a.only_new_chat or a.group_name is not None:
        raise StagerError("--channel-target can't be combined with --edit-sent, --new-chat, --only-new-chat or "
                          "--group-name", 2)
    no = tct.refusal(a.channel_target)
    if no:
        raise StagerError(no, 1, reason=tct.UNSEEN)


def check_args(a: argparse.Namespace, env=os.environ) -> None:
    """Raise StagerError(code 2) for anything that must not reach the browser."""
    if not a.chat.strip() or "\n" in a.chat or "\r" in a.chat:
        raise StagerError("--chat must be a single-line name", 2)
    for m in a.mention:
        if not m.strip() or "\n" in m or "\r" in m:
            raise StagerError("--mention must be a single-line name", 2)
        if ADD_SOMEONE_RE.match(m):
            raise StagerError(f"refusing --mention {m!r}: that is an add-people row, not a person", 2)
    if not os.path.isfile(a.md):
        raise StagerError(f"--md file not found: {a.md}", 2)
    try:
        with open(a.md, encoding="utf-8") as fh:
            fh.read()
    except UnicodeDecodeError:
        raise StagerError(f"--md file is not valid UTF-8: {a.md}", 2)
    with open(a.md, encoding="utf-8") as fh:
        left = unlisted_at_literals(fh.read(), a.mention)
    if left:  # never paste an @Name as plain text: the person would get no mention
        raise StagerError(f"the text has {', '.join(left)} but no --mention for it: it would paste as plain text "
                          "and nobody gets mentioned. Pass --mention \"Full Name\" (picked from the @ list), or "
                          "put it in `backticks` if it is not a mention", 2)
    for f in a.attach:
        if not os.path.isabs(f) or not os.path.exists(f):
            raise StagerError(f"attach needs an existing absolute path: {f}", 2)
    lock = env.get("TEAMS_OUTBOX_LOCK", "")
    if not a.bypass_outbox and not (lock and os.path.exists(lock)):
        raise StagerError("refusing to run outside the outbox: TEAMS_OUTBOX_LOCK is unset or missing "
                          "(use `whosaid drafts stage`, or --bypass-outbox)", 2)
    if a.edit_sent:
        if not a.match_file or not os.path.isfile(a.match_file):
            raise StagerError("--edit-sent needs --match-file with the sent message's text", 2)
        if a.attach or a.mention or a.replace or a.new_chat:
            raise StagerError("--edit-sent can't be combined with --attach/--mention/--replace/--new-chat", 2)
    elif a.match_file:
        raise StagerError("--match-file only goes with --edit-sent", 2)
    if a.only_new_chat and (not a.new_chat or a.edit_sent or a.thread_id):
        raise StagerError("--only-new-chat needs --new-chat, and goes with neither --edit-sent nor --thread-id", 2)
    if a.group_name is not None:
        a.group_name = a.group_name.strip()
        if not a.group_name or len(split_members(a.chat)) < 2:
            raise StagerError("--group-name needs a name and two or more people in --chat", 2)
        if a.edit_sent:
            raise StagerError("--edit-sent can't be combined with --group-name", 2)
    if a.replace_if_box_md is not None:
        if not os.path.isfile(a.replace_if_box_md):
            raise StagerError(f"--replace-if-box-md file not found: {a.replace_if_box_md}", 2)
        try:
            with open(a.replace_if_box_md, encoding="utf-8") as fh:
                fh.read()
        except UnicodeDecodeError:
            raise StagerError(f"--replace-if-box-md file is not valid UTF-8: {a.replace_if_box_md}", 2)
        if a.edit_sent:
            raise StagerError("--edit-sent can't be combined with --replace-if-box-md", 2)
        for m in a.replace_if_box_mention:
            if not m.strip() or "\n" in m or "\r" in m:
                raise StagerError("--replace-if-box-mention must be a single-line name", 2)
        a.replace = True  # it is a guarded --replace
    elif a.replace_if_box_mention or a.replace_if_box_attach:
        raise StagerError("--replace-if-box-mention/--replace-if-box-attach need --replace-if-box-md", 2)
    if a.only_these_attachments and not a.replace:
        raise StagerError("--only-these-attachments requires --replace", 2)
    if tct.is_channel_id(a.thread_id):
        raise StagerError("--thread-id: that is a Teams channel, not a chat", 2)
    check_channel_target(a)


def main(argv: list[str] | None = None) -> int:
    try:
        a = parse_args(sys.argv[1:] if argv is None else argv)
        LOG[0] = log_path(a.md)
        log(f"start: chat {a.chat!r}, attach {len(a.attach)}, mentions {len(a.mention)}, "
            f"{'replace ' if a.replace else ''}{'new-chat ' if a.new_chat else ''}port {a.cdp_port or 'auto'}")
        check_args(a)
        with open(a.md, encoding="utf-8") as fh:
            staged_text = fh.read()
        res = asyncio.run(stage_with_deadline(a))
    except StagerError as e:
        return fail(str(e), e.code, e.reason)
    except (asyncio.TimeoutError, TimeoutError) as e:
        return fail(f"timed out: {e}")
    except OSError as e:
        return fail(str(e))
    except Exception as e:  # never a traceback: websocket failures, bad values, odd browser replies
        try:
            from websockets.exceptions import WebSocketException
        except ImportError:
            WebSocketException = ()  # type: ignore
        if isinstance(e, UnicodeDecodeError):
            return fail(f"input is not valid UTF-8: {e}", 2)
        if isinstance(e, WebSocketException):
            return fail(f"browser connection failed: {type(e).__name__}: {e}")
        return fail(f"unexpected {type(e).__name__}: {e}")
    log(f"done: {json.dumps(res)}")
    if a.bypass_outbox:
        record_bypass(a.md, staged_text, res)
    print(json.dumps(res))
    return 0


def fail(msg: str, code: int = 1, reason: str | None = None) -> int:
    """Print the error (and where the log is) to stderr and log it; returns CODE. A refusal with a reason
    (#302) also prints {"sent": false, "reason": REASON} as the last stdout line, the stable marker
    `drafts stage-file` maps (the prose stays on stderr)."""
    log(f"failed (exit {code}) during {STEP[0]}: {msg}")
    print(f"drafts_stager: {msg}", file=sys.stderr)
    if LOG[0]:
        print(f"drafts_stager: log: {LOG[0]}", file=sys.stderr)
    if reason:
        print(json.dumps({"sent": False, "reason": reason}), flush=True)
    return code


def record_bypass(md: str, staged_text: str, res: dict) -> None:
    """A --bypass-outbox run is outside `drafts stage`, which records stages: when --md is a draft's draft.md,
    record it on that draft here (#263). Best effort: a failure is a warning, never a failed stage."""
    d = os.path.dirname(os.path.abspath(md))
    if os.path.basename(md) != "draft.md" or not os.path.isfile(os.path.join(d, "draft.json")):
        return
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import drafts
        if os.path.realpath(drafts.ddir(os.path.basename(d))) != os.path.realpath(d):
            return  # a draft folder outside the outbox this whosaid reads
        r = drafts.record_bypass_stage(os.path.basename(d), staged_text, res)
        log(f"recorded on draft {os.path.basename(d)}: {r}")
    except Exception as e:  # noqa: BLE001 - the stage itself worked
        print(f"drafts_stager: warning: staged, but couldn't record it on the draft: {type(e).__name__}: {e}",
              file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
