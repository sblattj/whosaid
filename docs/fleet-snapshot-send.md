# Staging and sending a draft kept outside whosaid's store

An outbox can keep its drafts in its own ledger instead of `~/.drafts`. It can still stage and send them
through whosaid's Teams stager and sender. The flow has two commands:

1. `whosaid drafts stage-file FILE` stages the draft into its chat. It never sends.
2. `whosaid drafts send ID --snapshot --approval-file RECEIPT` presses Send once, after a person has approved
   that exact content.

Neither command reads or writes whosaid's draft store. Both refuse an id that is also a whosaid draft.

## Both need a visible Teams page

Staging and sending work only on a Teams page that is open in a browser or in the Teams app with a
DevTools port. In CDP terms that is a target of type `page`. A target of any other type, for example
the type `other` that a hidden or background surface reports, is never used. This is by design.

- The stager picks a Teams `page` target. A hidden tab ignores clicks in the chat list, so the stager
  brings it forward first and then gives focus back to the app you were using.
- The sender never raises or activates anything. When its Teams page is hidden it refuses with "the
  Teams page is hidden". It needs exactly one visible Teams page whose Send button carries the chat's
  thread id.

## 1. Stage: `whosaid drafts stage-file FILE [--dry-run] [--replace] [--tab TARGET]`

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
- `threadId` must be a real chat id: `19:...@thread.v2|thread.skype|thread.tacv2|unq.gbl.spaces`, or
  `48:notes`. A `19:preview-...` id is refused.
- `body_file` must be an absolute path to a non-empty UTF-8 file. The text is markdown, as in a whosaid draft.
- `attachments` lists absolute paths to the **original** files. Teams names each chip after the uploaded
  file, and the sender matches chips by name, so a copy with another name won't match.
- `mentions` lists the full names to @mention, in order. An `@Name` in the body with no matching entry
  is refused (it would paste as plain text).
- `app` (optional) must be `teams`. `bodyHash` (optional) must be the SHA-256 of `body_file`'s bytes;
  a mismatch is refused, since the body changed after the stage file was written. Other keys are ignored.

The command runs the built-in stager (`lib/drafts_stager.py`) under the outbox lock
(`TEAMS_OUTBOX_LOCK`), with every check it runs for any draft:

- the tab and the chat (opened by `threadId`, checked by title or id);
- the paste;
- the attachments.

`--replace` overwrites text already in the compose box and drops old attachments. `--dry-run` checks
the file and prints the stager command without running it.

It prints one JSON line:
`{id, to, thread_id, bodyHash, staged, exit, result?, stager?, would_run?, error?}`. `bodyHash` is the
SHA-256 of the body file's bytes, the same value the receipt's `bodyHash` must carry. The exit codes are:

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
| `number` | integer; when `words` is `send N`, `N` must equal it |
| `approval`, `version` | non-blank |
| `app` | `teams` |
| `destination` | the chat name |
| `threadId` | a real chat id, as above; the Send button must carry it |
| `body_file` | absolute path to the approved body |
| `attachments` | `[{name, hash, path}]`: `name` is a plain file name (the chip name), `hash` the SHA-256 of `path`'s bytes |
| `mentions` | optional; a list of names, in order |

When any field is missing or wrong, or the body or an attachment changed after approval, the sender
refuses with exit 1 and reads no page. It also refuses when the decision id already approved another
send, or when the id already has a send attempt. Then it runs the same compose-box checks as for any
draft: the text, the formatting, the links, the mentions and the attachment chips must match. It
reads the receipt again just before the press and refuses if anything changed. It presses Send
once. It records `attempt` and `sent` (or `unconfirmed`) lines in `<drafts dir>/.send-log.jsonl`,
with `snapshot: {approval, number, version}` on the attempt.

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

## Was it posted? (`drafts posted`)

A read-only check from the Teams desktop app's offline cache. It opens no browser and never types or
sends.

```
whosaid drafts posted --thread THREAD_ID [--since ISO] [--body-file FILE] [--json]
```

It prints one JSON object: `{thread_id, since, self: {name}, posts: [...], match?, exit, error?}`.
`posts` holds only your own posts in that thread at or after `since`, oldest first. Each post is
`{mid, message_id, mine: true, epoch_ms, at, text}`. Another person's post never appears, even with the
same text.

`text` is the plain text Teams stores, normalized: U+2060, U+200B to U+200D and U+FEFF removed, U+00A0
turned into a space, whitespace runs collapsed, trimmed, case kept. A link reads `label (url)`.

With `--body-file`, the Markdown body gets the same treatment (a link becomes its label, emphasis and
list markers go) and each post gains `matches: true|false`. The ` (url)` after a link label is ignored
for the compare. `match` is `{bodyHash, matched: [mid], count, near: [{message_id, ratio}]}`. A near
miss (ratio 0.85 or more) is listed and never counts. Mentions read `@Name` in the cache, so the body
needs the same `@Name`.

Exit codes: without `--body-file`, 0. With it: 0 for exactly one match, 1 for none, 3 for two or more.
2 for a usage error, a bad thread id, an unreadable body file or a missing cache.
