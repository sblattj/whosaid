# Staging and sending a draft kept outside whosaid's store

An outbox can keep its drafts in its own ledger instead of `~/.drafts`. It can still stage and send them
through whosaid's Teams stager and sender. The flow has two commands:

1. `whosaid drafts stage-file FILE` stages the draft into its chat. It never sends.
2. `whosaid drafts send ID --snapshot --approval-file RECEIPT` presses Send once, after a person has approved
   that exact content.

Neither command reads or writes whosaid's draft store. Both refuse an id that is also a whosaid draft.

## Both need a Teams page

Staging and sending work only on a Teams page that is open in a browser or in the Teams app with a
DevTools port. In CDP terms that is a target of type `page`. A target of any other type, for example
the type `other` that a hidden or background surface reports, is never used. This is by design.

- The stager picks a Teams `page` target. A hidden tab ignores clicks in the chat list, so the stager
  brings it forward first and then gives focus back to the app you were using.
- The sender needs exactly one Teams page whose Send button carries the chat's thread id. When that page
  is hidden, see [A hidden Teams tab](#a-hidden-teams-tab).

### A hidden Teams tab

A send works from a tab that is behind another tab or in a minimized window, when an agent opened that tab
with cdp-toolkit (its origin record in `CDP_ARTIFACT_DIR`, default `/tmp/cdp-toolkit`, says so). Any other
hidden tab is yours: it is left alone and the send is refused. The steps, in order:

1. **quiet**: focus emulation makes the page act as if it were in front. Nothing moves on your screen, and
   it is turned off again after the send or the refusal. In Vivaldi a mouse press in a hidden tab takes the
   keyboard from the tab in front, so the command that gives it back goes out right behind the press.
2. **front**, only when the quiet step failed: once the keyboard and mouse have been still for 2 seconds
   (macOS; waited for at most 30 seconds), the tab comes forward for at most 5 seconds, then your own tab and
   app come back. Input while it is in front stops the send before the press. A minimized window is never
   brought forward. Nothing is brought forward either unless it is certain what to put back: which tab was in
   front in that window and, when the browser is the front app, which tab had the keyboard. With the keyboard in
   the address bar or a panel, two tabs side by side in that window, or another debugging client attached to one
   of those tabs (an agent at work in it, or its developer tools open), the send is refused.
   If you switch to another app meanwhile, that app stays in front. With another app in front, the order of the
   browser's own windows may change.
3. Neither worked: nothing is pressed, and the error names the step, for example
   `the Teams tab stayed hidden (failed step: front): not sent, you were typing: the keyboard or mouse was in use`.

Every check of the chat, the box, the approval and the Send button runs after the page is visible. The chat, the
box and the button are read once more right before the attempt is logged, and when writing that log takes more
than half a second the send is refused, since the page may have changed. No step
here runs again after the press, so none can lead to a second one. `--dry-run` tries only the quiet step.

You can press Send yourself while the tab is in front. So a refusal after that says `retry: true` only when,
with your tab back, the same chat is still open, its box still holds the draft, and the message is not in the
chat.

- `WHOSAID_SEND_REPORT_TAB=1` adds `tab_step` to the JSON result:
  `{"way": "visible" | "quiet" | "front" | "none", "failed": null | "quiet" | "front" | "put-back"}`. `put-back`
  means your tab, app or keyboard focus may not have come back, or came back after more than 5 seconds; it says nothing about the message. `idle: "unread"`
  is added when the tab was brought forward without knowing whether you were typing (always so on Linux). A
  refusal before the page was looked at has no `tab_step`.
- `WHOSAID_FRONT_LOCK=PATH` is the lock directory of the front step (default: `.front.lock` in the drafts
  folder), so another tool that brings tabs forward can share it.

Measured in a headless Vivaldi, where the quiet way left the front tab without the keyboard for about
0.3 ms. A Vivaldi with real windows was not measured.

## 1. Stage: `whosaid drafts stage-file FILE [--dry-run] [--replace | --replace-if-box PREV] [--app-only] [--tab TARGET]`

`FILE` is JSON:

```json
{
  "id": "ob-7f3a",
  "destination": "Ann Lee",
  "threadId": "19:5e1f0a9c2b7d4e33@thread.v2",
  "body_file": "/abs/path/body.md",
  "attachments": ["/abs/path/original-name.html"],
  "mentions": ["Ann Lee"]
}
```

- `id`, `destination`, `threadId` and `body_file` are required single-line strings.
- `threadId` must be a real chat id: `19:...@thread.v2|thread.skype|unq.gbl.spaces`, or `48:notes`. A
  `19:preview-...` id is refused, and so is a channel's id: see [A channel](#a-channel).
- `body_file` must be an absolute path to a non-empty UTF-8 file. The text is markdown, as in a whosaid draft.
- `attachments` lists absolute paths to the **original** files. Teams names each chip after the uploaded
  file, and the sender matches chips by name, so a copy with another name won't match.
- `mentions` lists the full names to @mention, in order. An `@Name` in the body with no matching entry
  is refused (it would paste as plain text).
- For a chat that doesn't exist yet, give `members` (the people to make it with, each once, as the To picker
  shows them; never you) with `threadId` `null` or absent. A stage file with a real `threadId` stages into that
  chat whatever its `members` say (the kit keeps a draft's members once it has found their chat). See
  [A new chat](#a-new-chat).
- For a channel, give `channelTarget` with `threadId` `null` or absent. See [A channel](#a-channel).
- `app` (optional) must be `teams`. `bodyHash` (optional) must be the SHA-256 of `body_file`'s bytes;
  a mismatch is refused, since the body changed after the stage file was written. Other keys are ignored.

The command runs the built-in stager (`lib/drafts_stager.py`) under the outbox lock
(`TEAMS_OUTBOX_LOCK`), with every check it runs for any draft:

- the tab and the chat (opened by `threadId`, checked by title or id);
- the paste;
- the attachments.

`--replace` overwrites text already in the compose box and drops old attachments. `--dry-run` checks
the file and prints the stager command without running it.

`--app-only` stages only into the Teams desktop app: when the app's DevTools port
(`WHOSAID_TEAMS_CDP_PORT`, default 9333) doesn't answer as the app, an explicit port isn't the app's, or
`--tab` names a tab the app doesn't list, it exits 1 with `reason: "no_app"` and touches nothing (no
fallback to the browser port). When the app's port is down it first tries to start or relaunch the app
with its DevTools port (never while Teams has its mic in use; `WHOSAID_TEAMS_RELAUNCH=0` turns it off),
and only then gives up.

`--replace-if-box PREV` replaces only your own earlier stage. `PREV` is that stage's file (same schema; its
`bodyHash` is required and must match its `body_file`, else exit 2). It implies `--replace`, but
conditionally: right before clearing, a compose box holding text or attachment chips is read and compared with `PREV`'s body and
mentions the way `drafts send` compares a box with its draft (text, links, mentions, formatting; the
attachment chips need not match). Equal: the box is cleared and the new file staged. Different: exit 1
with `reason: "box_not_ours"`, nothing cleared; the error gives only counts and short hashes, never the
box text. An empty box just stages. `--replace` given as well doesn't make it unconditional.

It prints one JSON line:
`{id, to, thread_id, bodyHash, staged, exit, result?, surface?, target?, stager?, would_run?, error?, reason?}`.
`bodyHash` is the SHA-256 of the body file's bytes, the same value the receipt's `bodyHash` must carry.
A staged result carries `surface` (`"app"` or `"browser"`) and `target`, the DevTools target id of the page
it staged into (in the app, the app's chat window). Pass that id to `drafts send --tab`: a tab the app lists
is sent through the app. A refusal the caller acts on carries a stable `reason`:

- `no_app`: `--app-only` and no Teams desktop app (nothing touched).
- `box_not_empty`: the compose box already holds text and neither `--replace` nor `--replace-if-box` was given.
- `box_not_ours`: `--replace-if-box PREV` and the box holds something other than `PREV` (nothing cleared).
- `chat_exists`: a stage file with `members`, and these people already have a chat (nothing typed).
- `structure_unseen`: a `channelTarget` of a kind this version can't use yet (no page touched). `drafts send`
  gives the same `reason`.

The exit codes are:

- 0: staged (`staged: true`), or a dry run (`result: "dry-run"`, `staged: false`). A real stage
  exits 0 only when the stager proved it: a result line with `sent: false` and the text in the compose box.
- 1: refused, the stager failed, or the stager gave no proof of a stage (`error` says why).
- 2: the stage file is unreadable or invalid.

## 2. Send: `whosaid drafts send ID --snapshot --approval-file RECEIPT [--dry-run] [--tab TARGET]`

Sending is off unless `WHOSAID_DRAFTS_SEND=1`. `RECEIPT` is the outbox's snapshot receipt:

| field | rule |
|---|---|
| `id` | equals `ID` |
| `hash` | the approved content hash; equals `bodyHash` unless `adapterHash` is present, in which case it equals `adapterHash` |
| `bodyHash` | SHA-256 of `body_file`'s bytes, checked when the receipt is read and again right before the press |
| `words`, `by`, `decision_id` | the approver's words, name and decision id. `words` must be a plain send: `send`, `send it`, `send now`, `send N`, `send draft N`, `send <id>`, optionally `yes`/`please` before and ` to <destination>` after |
| `number` | integer; the card's number |
| `label` | optional; the card's whole label: `number`, then for a later version of the card a letter `b` to `z` and maybe a number (`186`, `186b`, `186z2`), lower case. Any other value is refused. When `words` is `send N`, `N` must be this whole label (case ignored, and leading zeros ignored when it is a plain number); without a `label`, `N` must equal `number`. An `<id>` that is shaped like another card's label, or starts with one and a space (`187b`, `187 dns`), is refused |
| `approval`, `version` | non-blank |
| `app` | `teams` |
| `destination` | the chat name |
| `threadId` | a real chat id, as above; the Send button must carry it. `null` or absent with `members` or `channelTarget` |
| `channelTarget` | optional, for a channel post or a reply to one thread (#317); `null` or absent for a chat: see [A channel](#a-channel) |
| `members` | optional, for a chat this send makes (#315): a non-empty list of names, each once. With a real `threadId` it is ignored: an ordinary send into that chat, with the same receipt and echo |
| `body_file` | absolute path to the approved body |
| `attachments` | `[{name, hash, path}]`: `name` is a plain file name (the chip name), `hash` the SHA-256 of `path`'s bytes |
| `mentions` | optional; a list of names, in order |

When any field is missing or wrong, or the body or an attachment changed after approval, the sender
refuses with exit 1 and reads no page. It also refuses when the decision id already approved another
send, or when the id already has a send attempt. Then it runs the same compose-box checks as for any
draft: the text, the formatting, the links, the mentions and the attachment chips must match. It
reads the receipt again just before the press and refuses if anything changed. It presses Send
once. It records `attempt` and `sent` (or `unconfirmed`) lines in `<drafts dir>/.send-log.jsonl`,
with `snapshot: {approval, number, version}`, and `label` when the receipt has one, on the attempt.

### Output

The last stdout line is JSON. A confirmed press prints exactly these fields:

```
id, chat, thread_id, hash, target, title, ok, result, sent, box_emptied, message_shown, mid,
attempt_at, approval, exit
```

The values are `ok: true`, `result: "sent"`, `sent: true`, `box_emptied: true`, `message_shown: true`
and `exit: 0`. A confirmed press counts as delivered because the box emptied and exactly one new
copy of your message showed up in the chat. `mid` (a string) is that message's id, read from its
`content-<id>` element, when the copy is your last message and has exactly one such id; it is the same
id the Teams cache calls `message_id`. Otherwise `mid` is `null`. A matching message that was already
in the chat before the press never counts.

`approval` echoes the receipt: `{id, hash, by, words, decision_id, file, session}`. `file` is the
receipt's absolute path and `session` is the calling agent session, when known. When the receipt
has `mentions`, the echo also carries `threadId, app, destination, bodyHash, mentions,
attachments: [{name, hash}]`.

The other results:

- a refusal before any press: exit 1 or 2, `sent: false`;
- a press that couldn't be confirmed: exit 3, `result: "unconfirmed"`, `sent: null`. Check the chat
  before doing anything else.
- a press that posted more than one copy: exit 3, `result: "unconfirmed"`, `ok: false`, `sent: true`,
  `mid: null`, and `error` says `posted N copies`. Nothing is pressed again.

## A new chat

A draft for people who have no chat together yet (#315) names them instead of a thread. Find out first
whether they have one, so you send there rather than make a second chat:

```
whosaid teams find --members-file MEMBERS.json --json
```

`MEMBERS.json` is a JSON list of names (`["Ann Lee", "Bo Chen"]`). The command reads the Teams desktop app's
offline cache, read-only, and prints `{"as_of": "<UTC, with Z>", "chats": [{"thread", "members"}]}`: every
chat you are in whose members include all of those names (case aside), each with all its other members (never
you; a member the cache has no name for keeps their raw id). `as_of` is when the cache was last written. A
chat whose members are exactly the names is the one to reuse. No match is `"chats": []`, exit 0. An
unreadable cache (no store, a signed-out app, no chats) is exit 1 with nothing on stdout, never an empty
list, so a caller can't read "no chat" into a cache it couldn't read. A bad members file is exit 2.

With no chat to reuse:

1. **Stage** with a stage file that has `members` and no `threadId`. `stage-file` runs the stager with
   `--new-chat --only-new-chat`: New message, the To picker picks each member, and the stager goes on only
   when Teams shows a new chat (a `19:preview-` id). When Teams opens a chat these people already have, it
   stops before the compose box with `reason: "chat_exists"`. A staged result adds `members` and
   `new_chat: true`, and its `thread_id` is `null`.
2. **Send** with a receipt that has `members` and `threadId: null`. The approval rules are the same: the
   words must be a plain send, the hashes must hold, one decision sends once. The sender looks for exactly
   one Teams page whose single Send control carries a `19:preview-` id and whose To field holds exactly the
   members, nobody missing and nobody else. When the To field holds them but the Send control carries a
   real thread id, they already have a chat and it refuses. It checks the To field again right before the
   press, and presses once.
3. **Receipt.** After the press it waits (the confirm window, `WHOSAID_SENDER_CONFIRM`) for the chat's real
   thread id: two agreeing reads of a real id, never the preview, and for two or more members never a 1:1.
   A confirmed send prints the same fields as above, with `thread_id` set to the **new** chat's id, and the
   `approval` echo carries `threadId: null` and `members`. The send log's `attempt` line has `members` and
   `thread_id: null`; its `sent` line has the new `thread_id`. When the message showed but no real id did,
   the send is exit 3, `result: "unconfirmed"`, `retry: false`: it was likely made, so never send it again;
   find the chat with `teams find`.

The tests drive a fake Teams page. What a real New message pane does after Send (that its Send control
carries a preview id, and that the open chat then shows the real one) was seen by the stager live, not by
the sender: the first live new-chat send is the human's own.

## A channel

**Not available yet.** whosaid can name a channel post or a reply to one thread (#317), and the staging and
sending code for it is written, but it has only ever run on a made-up page. Nobody has captured a real channel's
compose box, so this version refuses both kinds with exit 1 and `reason: "structure_unseen"`, before it touches
any page. No flag turns it on. Ask the installed version what it can do:

```
whosaid drafts targets --json
{"contract": 1, "targets": ["chat"],
 "unavailable": {"channel-post": "structure_unseen", "channel-reply": "structure_unseen"}}
```

Treat a failure, an unknown command, another `contract` or a missing kind as "can't", and offer the text to copy.

The stage file and the receipt name the place with the same object:

```json
{
  "destination": "Team A > General",
  "threadId": null,
  "channelTarget": {
    "kind": "channel-reply",
    "team": "Team A",
    "channel": "General",
    "channelId": "19:0123abcd@thread.tacv2",
    "rootId": "1765400000123"
  }
}
```

- `kind` is `channel-post` (a new post) or `channel-reply` (a reply to one thread). `rootId`, the message id of the
  thread's first post, goes with a reply only. No other keys.
- `destination` is exactly `<team> > <channel>`. `members` can't go with it.
- A channel's id is never a `threadId`. `whosaid teams target-kind --id ID` says which an id is.

What the code does on a page it can use:

1. **Stage** opens the channel by its id in Teams' list, never by a name search, then the thread for a reply. It
   does not scroll to look for a thread. It won't click a Post or Reply button.
2. **Send** needs exactly one page that proves all of this: the one channel marked open is `channelId` and reads
   `team` and `channel`; one text box is visible, with no other field beside it filled in or switched on (a subject);
   it is the channel's new-post box, or the reply box of the thread `rootId`; and one button would post it, a Post
   or a Reply to match `kind`, naming the channel. Then the compose-box checks of any draft, and the whole proof
   once more right before it presses the button once.
   Anything missing, doubled or unexpected is a refusal with nothing pressed. A refusal says
   `retry: true` only when the page shows the channel or thread and the text is not among its loaded messages,
   all of them readable.
   Posted by hand already, or not possible to see: `retry: false`, so look in the channel first.
3. **Result.** Sent means the box emptied and exactly one new message of yours with this text showed up: a new
   post, or a message in that thread. Someone else's message with the same words doesn't count, and if the page
   doesn't say whose a matching message is, the send is not confirmed. The fields are the ones above plus
   `channelTarget`; `thread_id` is `channelId` and `mid` the new message's id. `approval` echoes `threadId: null` and
   `channelTarget`. Not confirmed is exit 3: check the channel, and never send it again.

The approval rules are those of a chat: the same words, hashes, card number and label, and one decision sends once.

A kind becomes available in a version that has checked it against a real page's structure. To capture that
structure, with the channel or thread open:

```
whosaid teams compose-dom capture --channel --out FILE
```

It is read-only and leaves out message text, names and ids. **A person reads each capture file from start to end
before it leaves the machine it was made on.** A file that shows anything recognizable stays there.

## Was it posted? (`drafts posted`)

A read-only check from the Teams desktop app's offline cache. It opens no browser and never types or
sends.

```
whosaid drafts posted --thread THREAD_ID [--since ISO] [--body-file FILE [--mention NAME ...]] [--json]
```

It prints one JSON object: `{thread_id, since, self: {name}, posts: [...], match?, exit, error?}`.
`posts` holds only your own posts in that thread at or after `since`, oldest first. Each post is
`{mid, message_id, mine: true, epoch_ms, at, text}`. Another person's post never appears, even with the
same text.

`text` is the plain text Teams stores, normalized: U+2060, U+200B to U+200D and U+FEFF removed, U+00A0
turned into a space, whitespace runs collapsed, trimmed, case kept. A link reads `label (url)`.

With `--body-file`, the Markdown body gets the same treatment, as the stager's own renderer pastes it (a
link becomes its label; `**bold**`, `*italic*`, code marks and list markers go; a literal `_` or `*`, as in
`fleet_outbox.py` or `ls *.py`, stays, #286; an escaped `\*` or `\_` is that literal character, #290). The body exactly as written (a plain-text paste) also counts,
and each post gains `matches: true|false`. A link counts the same in any of its three forms: the
Markdown `[label](url)`, the cache's `label (url)` and the label alone (#288), so a body copied from a
post's `text` matches it. Where both the body and the post spell out a link's url, the urls must agree:
a body with another url for that label is not the post. `match` is `{bodyHash, matched: [mid], count, near: [{message_id, ratio}]}`. A near
miss (ratio 0.85 or more) is listed and never counts. Mentions read `@Name` in the cache, so the body
needs the same `@Name`.

`--mention NAME` (repeat it, in the order the stager typed them, the same names as the stage file's
`mentions`, #284) is for a post staged with picker mentions. The stager types each mention first and drops
the body's `@Name` literal, so the post reads `@Name rest of the body`. With `--mention`, a post matches the
body as written or that stager form, and only when every mention is in it (`@First Last`, or one pill per
word, `@First @Last`); a post without the mention never matches. The output gains `mentions: [names]`.
`--mention` needs `--body-file` (exit 2 without it). Without `--mention` nothing changes.

Exit codes: without `--body-file`, 0. With it: 0 for exactly one match, 1 for none, 3 for two or more.
2 for a usage error (`--mention` without `--body-file` too), a bad thread id, an unreadable body file or a missing cache.

## Did it arrive? (`drafts arrived`)

A read-only check of the chat as it is rendered on the Teams page already open on the DevTools port:
the Teams desktop app (port 9333) or Teams in the browser (9222). Use it when the send ended
`unconfirmed`, or when the desktop cache (`drafts posted`) has not caught up or does not exist because
Teams runs in a browser tab.

```
whosaid drafts arrived --thread THREAD_ID --since ISO --body-file FILE [--mention NAME ...] [--mid MID] [--json]
whosaid drafts arrived DRAFT_ID [--mid MID] [--json]
```

It never opens, navigates, activates, raises, scrolls, clicks or types. Its CDP client lets through only
target listing, attach, detach and a fixed set of read expressions; anything else is refused before it
reaches the browser. A chat that is not open on any Teams page is "cannot tell", never "not found",
because opening it would mark it read.

The output has the `drafts posted` shape, so a caller of `posted` can call it unchanged:
`{thread_id, since, via: "cdp", result, exit, pages, oldest_rendered, posts: [...], match, error?}`.
Each post is `{mid, message_id, mine: true, epoch_ms, at, text, matches}`. `posts` holds only your
messages with a message id at or after `since`. `match` is `{bodyHash, matched: [mid], count,
near: [{message_id, ratio}], unidentified}`.

Matching is strict. Both sides are normalized the same way as `posted` (joiners, U+00A0, whitespace,
link targets, list and emphasis markers), and a leading `@` on a word is dropped, since the page shows a
mention as the name alone. The mentions the stager types before the body (`--mention`, or the draft's
own list) may come first. A near miss is listed in `near` and never counts.

| exit | result | means |
|---|---|---|
| 0 | `arrived` | exactly one of your messages since `--since` is the body, with a real id (and it is `--mid`, when given) |
| 1 | `not_found` | the chat is open, the rendered messages reach back to `--since`, and none of yours is the body |
| 3 | `several`, `mid_mismatch` | two or more copies, a matching message with no id, or the match is not `--mid`: check the chat |
| 4 | `cannot_tell` | no browser on the port, the chat is not open on any Teams page, or the rendered window starts after `--since` |
| 2 | `error` | a bad thread id, `--since` or body file, or an unknown draft |

`--since` is required with `--thread`: without it an older identical message could pass for this send.
With a draft id, the thread, body, mentions, `since` (the last send attempt, else `staged_at`) and the
expected mid (`sent_message.mid`, when the send proved one) come from the draft, and the draft is never
written. The MCP tool `whosaid_draft_arrived` takes the same arguments.

For a fleet outbox, `adapter.posted` can point at it as is, with exit 4 read as "the chat couldn't be
checked": `["whosaid", "drafts", "arrived", "--thread", "{thread}", "--since", "{since}", "--body-file",
"{body_file}", "--json"]`.

## Did the send land? (`drafts delivered`)

One verdict for an outbox that records sends: waits for the read-back and says whether the message landed,
with its message id and server time (#288). Run it right after `drafts send`.

```
whosaid drafts delivered DRAFT_ID [--wait SECONDS] [--interval SECONDS] [--no-browser] [--cdp-port N] [--json]
whosaid drafts delivered --thread THREAD_ID --since ISO --body-file FILE [--mention NAME ...] [--mid MID] [--wait SECONDS] ...
```

Each poll (every `--interval`, default 3 s, until `--wait`, default 60 s) reads the Teams desktop app's
offline cache first (the `posted` match, your self-chat `48:notes` included), then, if the cache did not
confirm it, the chat as rendered on a Teams page that is already open (the `arrived` reader): the Teams app's
DevTools port, then the browser's (`WHOSAID_CDP_PORT`, else the port in `CDP_BASE`, else 9222). The first
confirmed read wins; the cache syncs lazily, so a send often shows up on a later poll. `--no-browser`
reads the cache only; `--cdp-port` reads only that port.

It is read-only end to end: no typing, clicking, navigation, activation or scrolling. A chat that is not
open on any Teams page cannot be confirmed from the browser, which stays `cannot_tell`.

Only `posted` and `delivered` read the self-chat: `teams live`, ingest and the draft audit still hide it.

Output (the last stdout line):

```json
{"verified": true, "message_id": "1765740000000", "server_time": "2026-12-14T20:00:00Z", "source": "app",
 "via": "cache", "port": null, "reason": null, "thread_id": "48:notes", "since": "2026-12-14T19:59:58Z", "waited_seconds": 3.1,
 "attempts": 2, "app": {"exit": 0, "match": {}, "posts": []}, "browser": null, "exit": 0}
```

- `verified`: exactly one of your own posts at or after `since` is the body, with a real id (and it is
  `--mid`, when given).
- `message_id`: the Teams message id; `server_time`: ISO UTC on the server's clock (its arrival time,
  else the id it assigned, which is epoch ms), never the client's; `source`: the surface that confirmed it, `app` (the Teams desktop app: its
  cache, or its own page on its DevTools port) or `browser` (a Teams page in the browser); `via`: `cache` or
  `cdp`; `port`: the DevTools port of a `cdp` read, else null. All are null unless verified. Before 1.75.2 a
  read of the app's own page said `browser` (#307). The read-back never starts or relaunches the app: a fresh
  app has no chat open, and this reader never opens one.
- `reason`: null when verified, else `not_found` (a source read the chat and the post is not there),
  `several` (two or more copies), `no_id` (the last poll still saw a match with no message id), `mid_mismatch`, `cannot_tell`
  (no cache and no open page could be read) or `usage`.
- `app` and `browser`: the evidence from each source: the last `posted` result, and the most telling
  `arrived` result across the ports (a match beats an unread port; `browser` is null when the cache
  confirmed it first). A browser reader that breaks, for example with no `websockets` package, is an
  unread port with its `error`, never a crash.

| exit | means |
|---|---|
| 0 | verified |
| 3 | unconfirmed: `reason` says why (`several` and `mid_mismatch` stop at once; the others, `no_id` included, wait out `--wait`) |
| 2 | usage: a draft id and `--thread`, neither, a bad thread id, `--since` or body file, an unknown draft |

`--since` is required with `--thread`. With a draft id the thread, body, mentions, `since` and expected
mid come from the draft, which is never written. The MCP tool `whosaid_draft_delivered` takes the same
arguments (`wait`, `interval`, `browser`).
