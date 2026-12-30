# Changelog

All notable changes to whosaid are documented here. This project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) and the format of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- `whosaid_search` can be narrowed and sized by the caller: `since` / `until`, `kind` (`chat` or `call`), `newest`, `context=N` turns around each hit, `offset`, `max_tokens` for the whole answer, and `also` for up to 9 more searches in one call with no line twice.
- `whosaid_worklist` takes `since` (last seen from that day on), `old`, `max_tokens` and `full`.
- `whosaid teams live` takes `--text` and `--from`, and `whosaid_teams_live` takes `text`, `person`, `offset`, `max_tokens` and `full`. The filters look at every message in the time window, not only the newest 50. `--limit 0` shows all.

### Changed
- `whosaid_search`, `whosaid_worklist` and `whosaid_teams_live` answer short by default: only the fields an agent needs, no empty ones, within about 2000 tokens. What is missing is counted, with how to get it. `full=true` gives every field as before, and `compact=true` or `compact=false` on the worklist answers as before. On a made-up workspace, seven searches cost 72% less.
- Search scores run from 0 to 1, and a hit under 0.5 is marked `weak`. The hybrid mode weighs words and meaning together, also for a long question. An `exact` search that no line matches in full shows the lines with the most of its words, and says so.
- Search shows a very short turn together with the turn beside it, shows a chat message saved in two folders once (`also_in` names the other folder), and leaves out lines the meeting software posts by itself (`posts=true` shows them).
- The short worklist shows 10 rows, puts real work before small promises such as "I'll let you know", and leaves out open items not mentioned for `[tracking] stale_after_days`, with their number. No saved item changes.
- `whosaid teams live` says above and below the messages when older ones were left out, for example `SHOWN 50 of 81 messages; 31 OLDER LEFT OUT`.

## [1.80.1] - 2026-12-23

### Fixed
- `whosaid autorecord install` checks the new job file before it stops the running recorder. A setting that can't be written to it (a control character, or bytes that are not UTF-8) is refused by name, without its value, and a full disk or a folder that can't be written no longer leaves the recorder off or its job file half written. If the new file can't be put in place, the old recorder is started again. A job file cut short by an earlier failure is replaced instead of crashing the install, a mistyped `--env` is no longer echoed back, and `whosaid backup` skips such a file instead of failing. (#324)
- The voice memo watcher's status (`whosaid watch status`, the app's menu bar) no longer fails or shows wrong values when its job environment holds bytes that are not UTF-8, or a character such as U+2028. (#324)

## [1.80.0] - 2026-12-22

### Added
- `drafts send` works from a Teams tab that is hidden behind another tab or in a minimized window, when an agent opened that tab with cdp-toolkit. It first makes the page act as visible without moving anything on your screen. If that fails, it waits for a pause in typing and brings the tab forward for at most 5 seconds, then puts your own tab and app back; it does that only when it is certain which tab and keyboard focus to put back. If both fail, nothing is pressed and the error names the failed step. Any other hidden tab is refused, as before. Measured in a headless Vivaldi; a Vivaldi with real windows was not measured, and neither was a real Teams send.
- `WHOSAID_SEND_REPORT_TAB=1` adds `tab_step` to the result of `drafts send`: how the page was visible (`visible`, `quiet`, `front` or `none`) and which step failed. `WHOSAID_FRONT_LOCK` names the lock of the front step.

### Changed
- A `drafts send` that is interrupted asks its sender to stop and gives it 5 seconds before killing it, so your own tab is put back.

### Fixed
- `whosaid autorecord` no longer crashes when a program on the Mac has a byte that is not UTF-8 in its command line. Before, `status` failed, and reinstalling or restarting could stop the recorder and then crash, leaving it off. The process list is now split on newlines only, so a character such as U+2028 inside an argument no longer makes up a launcher. A `ps`, `pkill` or `launchctl print` that is missing, fails or hangs no longer stops a restart part way; `status --json` reports `loaded: null` when launchd can't be asked. (#323)

## [1.79.0] - 2026-12-22

### Added
- `whosaid teams live --json` (and `whosaid_teams_live`) list the files attached to a message: one `{"kind": "file", "name", "type", "preview"}` entry each, after the inline images. `preview` is a local copy of the picture Teams shows for the file when the app has it cached. Neither the file nor its preview is ever fetched, also not with `--fetch-images`. Plain `teams live` names the files after the text. (#322)

### Fixed
- A Teams message that is only an attached file was left out of `teams live`. It now shows as `[file: name]` with `"file_only": true`. The drafts checks count it as a new message in the chat and never take it for a draft's own text. `teams sync` still leaves it out, so it is not in workspace search: a file name is never stored as something a person said. (#322)
- Chat pictures the new Teams app on the Mac keeps only in its HTTP disk cache are now found, so their `path` is no longer `null`. The first look reads the folder's entry headers (5 seconds at most per run) and remembers them; `WHOSAID_TEAMS_IMAGE_CACHE` still names the one place to look. A folder macOS won't let whosaid read now gives `null`, not an error. (#322)

## [1.78.1] - 2026-12-22

### Fixed
- A Teams chat or channel whose suggested replies end in the icon-only feedback button no longer blocks `drafts send` or a replacing stage with `content outside the editor (tag button, role button, in chat-pane-gutter-box)`. Only that button, in the suggestions toolbar, as a plain span of one or two svg icons, is treated as Teams' own. A second one, one marked expanded or pressed, or one holding anything more is refused. So is the button outside that toolbar, including places where it was let through before. Not yet proven on a real Teams send (#321).

## [1.78.0] - 2026-12-21

### Added
- `whosaid teams channel-newest --channel ID [--root ID] [--json]` returns the newest message id and time of one Teams channel, or of one thread in it, from the desktop app's cache. A cache that is missing, too old, or does not hold that channel or thread is reported as unknown with exit 4, never as "no new messages". `whosaid teams target-kind --id ID` says whether an id is a channel or a chat (#317).
- `whosaid teams compose-dom capture --channel` reads the structure of an open Teams channel or thread, with channel and message ids as opaque labels (#317).
- A stage file and a snapshot receipt can name a Teams channel post or a reply to one thread with `channelTarget`. Both are refused for now, with `reason: "structure_unseen"` and no page touched: the staging and sending code has only run on a made-up page, and a real channel's compose box has not been checked. `whosaid drafts targets --json` lists what the installed version can send to (#317).

### Changed
- `drafts stage-file` and `drafts send` take a channel only as a `channelTarget`; a channel's id as `threadId` is refused. `drafts stage` and `drafts stage --edit` refuse a draft whose thread id is a channel (#317).
- `drafts send --approval-file` without `--snapshot` refuses an approval that names a `channelTarget` (#317).
- A calendar read that couldn't copy Teams' own store is no longer saved, so the next read tries that store again (#317).
- `whosaid teams compose-dom capture` keeps only known interface words in a control's name, element name, role and `contenteditable`; anything else prints as `?` (#317).

### Fixed
- A mention of a name ending in L can be staged.
- `drafts send` accepts the code block Teams' own compose editor makes (its `pre` carries language and
  `skipProofing` classes, an `itemid` and `spellcheck="false"`) instead of refusing `class on pre`. Code block
  text is now compared exactly, line breaks and indents included; any other class or attribute on a `pre`
  refuses (fixes #319).
- A draft whose mention would post as a doubled name ("Name Name"), or whose `@Name` sits after other text and would be cut out of the sentence, is now refused before staging, by `verify`, `lint`, the gate and `drafts stage-file`. The reason says what to change; the text is never edited. A first name alone, or a full name with a capitalised word right after it, still passes (#320).
- `drafts send` refused an outbox card whose label has a letter (`send 186b`). It now reads the whole label from the words and compares it with the approval receipt's whole `label` (#318).
- When `WHOSAID_TEAMS_CACHE` or `--cache` names one `.indexeddb.leveldb` store, that store is now the one read, not a newer one beside it.

## [1.77.0] - 2026-12-18

### Added
- A verified draft can go to a new Teams group chat. A fleet outbox stage file and snapshot receipt can name `members` with no `threadId`. `drafts stage-file` then stages into New message to exactly those people and stops with `reason: "chat_exists"` before typing when they already have a chat (the stager's new `--only-new-chat`). `drafts send --snapshot` presses Send once, only on a page whose one Send control carries a new-chat id and whose To field holds exactly the members. Its receipt keeps the same fields, with `thread_id` set to the chat the send made, and the approval echo carries `members`. When no real chat id shows after the send it is exit 3, unconfirmed, never a retry. The approval rules are unchanged: no plain send words, no send. `whosaid teams find --members-file F --json` lists the chats you share with those people, with every member, from the Teams desktop cache (`as_of` is the cache write time), so an outbox can reuse one. An unreadable cache is exit 1, never an empty list (#315).

## [1.76.1] - 2026-12-18

### Fixed
- `test/run_all.sh` ran every suite without its test dependencies when none were read from `pyproject.toml` (no `[dependency-groups] test`, an empty one, or a `python3` before 3.11 with no `tomllib`): its guard counted the `uv run --quiet` array, which always passed. It now counts the deps read and stops with exit 2 and a clear message, and reads the list with uv's own python >= 3.11 instead of the first `python3` on PATH. `test/run_all_test.sh` covers each case (#309).

## [1.76.0] - 2026-12-18

### Added
- Opt-in cloud speech-to-text for machines that can't run the local MLX path (Linux, WSL, an Intel Mac, or a Mac with `WHOSAID_LOCAL_ASR=off`). With `WHOSAID_CLOUD_ASR=fallback` (or `always`, or `[transcribe] cloud` in `whosaid.toml`, or `--cloud` on one run) and `DEEPGRAM_API_KEY` set, `whosaid transcribe` sends the audio to Deepgram Nova-3 on its US-only endpoint `api.us.deepgram.com` with `mip_opt_out=true` (no copy kept), as 16 kHz mono FLAC chunks of up to 20 minutes, and writes the same `.txt/.srt/.vtt/.tsv/.json` files the MLX path writes (its writers, vendored under `lib/vendor/mlx_whisper_writers`). Diarization stays local. It is off by default, and `fallback` never picks the cloud where MLX can run. Work recordings stay local: a recording counts as work unless `--personal` or `[transcribe] recordings = "personal"` marks it personal, and `--work` and Teams recordings (the app or a Teams tab, now tagged by `whosaid record`) always count as work; they go up only with `WHOSAID_CLOUD_ASR_WORK=allow` or `cloud_work = true`. Each request has a wall-clock deadline and a bounded retry with backoff; bad key, no credit and too-large chunk errors are plain. `whosaid cloud-status`, a `whosaid doctor` line and `whosaid help cloud` show the settings (the key only as set or not set). Off a Mac, the MCP `whosaid_transcribe` tool hands the run to the launcher, which applies the same rules, and its Mac-only fix names the cloud setting (#314).

## [1.75.7] - 2026-12-18

### Fixed
- The PyPI package could not install on Linux. On the default target (manylinux_2_17) the resolve failed, since `mlx-whisper` needs `mlx` and `mlx` has no wheel there; on Ubuntu 22.04+ (glibc 2.35+) it resolved but pulled `mlx`, `mlx-whisper`, `torch` and the NVIDIA CUDA wheels, none of which whosaid can use off a Mac. `mlx-whisper` and the `parakeet` extra now carry a `sys_platform == 'darwin'` marker, so Linux (x86_64 and aarch64, WSL 2 Ubuntu included) installs without them, and `whosaid-mcp` and `whosaid decisions|topics|drafts` run there. What needs MLX says it is Mac only instead of failing on an import: `whosaid transcribe` (except `--reuse-asr`) and `whosaid live` capture exit 2, `lib/transcribe_mlx.py` exits 2, the live Whisper and Parakeet backends raise their "unavailable" error, and the MCP `whosaid_transcribe` tool returns `ok: false`. The Apple Silicon resolve is unchanged. `test/linux_install_test.py` resolves for both Linux architectures with uv and checks every Mac-only message (#313).

## [1.75.6] - 2026-12-17

### Fixed
- `teams live`, `teams chats` and `teams sync` failed with "this Teams version stores chats differently" when the Teams desktop app was signed out. Signing out empties the chat databases but keeps the store, and the store format had not changed. The error now gives the real cause: "the Teams desktop app is signed out (app_settings.json lists no active user)", or "signed out or its cache was reset" for a store with no `app_settings.json` beside it. `teams cache-status` used to call such a store ok. It now lists the store's databases, reports `chats` and `databases`, and returns `ok: false` and exits 1 when there are no chat databases (#311).

## [1.75.5] - 2026-12-17

### Fixed
- `drafts stage` stopped with `no mention suggestion for NAME` when Teams' @ list showed nobody for the full name, although it lists the person for the first name. The first word of the name alone is now the last query tried. The pick is still only the suggestion named exactly NAME: two people listed under that name stop the stage, also when the second one shows up late, and the new mention must read NAME after the click. The list can leave a namesake out, so a person found by a shorter name comes back as a warning (from `drafts stage`, `drafts stage-file` and `whosaid_draft_stage`) and in the stager's `mentions_by_shorter_name`, to check before sending (#310).
- A mention query that found nobody was taken back with one Backspace per typed letter. When Teams had dropped a letter, that erased the space after the previous mention ("Cy ThreeDee F"). The stager now presses one Backspace at a time, only while the box still holds some of its query, and checks that the box reads as it did before. Text someone types in the box while mentions go in stops the stage, and the box is left as it is (#310).

## [1.75.4] - 2026-12-16

### Fixed
- A staged message could end in a blank last line: `drafts write` and `drafts merge` stored `draft.md` with an added final newline, and the stager pasted it as the clipboard's plain text. Drafts now hold their text with no final newline (one given is trimmed), and the stager trims a final newline before it pastes, so drafts written before the fix stage clean too. Those older drafts keep their bytes and their verified or staged hash: writing the same text again is a no-op, and `drafts send` compares the box the same way with or without the newline (#308).

## [1.75.3] - 2026-12-16

### Fixed
- `whosaid --version` printed 1.75.1 on v1.75.2: the CLI script's own `WHOSAID_VERSION` was not bumped with `lib/__init__.py` and `server.json`. `test/version_test.sh` now fails when the three disagree (#307).

## [1.75.2] - 2026-12-16

### Fixed
- `drafts delivered` said `"source": "browser"` for a send confirmed on the Teams desktop app's own page (its DevTools port), so an outbox printed "verified via browser" after a send pressed in the app. The read order was already app-first (the app's cache, the app's page, then the browser); only the label was wrong. `source` now names the surface that confirmed it: `app` for the app's cache or its page, `browser` only for a Teams page in the browser (still just those two values). The read-back stays read-only and never starts or relaunches the app (#307).

### Added
- `drafts delivered` reports `via` (`cache` or `cdp`) and `port` (the DevTools port of a CDP read), and prints a stderr line naming the path on a verified read (#307).
- A real send's `sent` row in the send log, and the draft's `sent` history entry, record where Send was pressed: `surface` (`app` or `browser`) and `port`. The stdout send receipt keeps its exact key set (#307).

## [1.75.1] - 2026-12-16

### Fixed
- The read-back after `drafts stage --tab ID` (`drafts send --dry-run --tab ID`) failed with "no Teams page ID" when the port it was given (`--cdp-port`, or `WHOSAID_CDP_PORT`) was the Teams app's while the tab was in the browser: an explicit port was never checked against `--tab`. Stage, send, the read-back and `drafts arrived` now use the endpoint that lists the tab, with a stderr note when that moves them off the given port. A `--tab` that is open but not a Teams page now says so with its port, type and host (#306).
- Stage and send fell to the browser on 9222 as soon as the Teams app's DevTools port was down. The order is now: the app on its port, else start or relaunch the app with its DevTools port (never while Teams has its mic in use, so never during a call), else the browser, with a stderr line saying why. `--app-only` tries the relaunch too before `no_app` (#306).

### Added
- `WHOSAID_TEAMS_RELAUNCH=0` turns the automatic app start/relaunch off; `WHOSAID_TEAMS_RELAUNCH_WAIT` (seconds, default 30) bounds the wait for the app's port; `WHOSAID_BROWSER_CDP_PORT` (default 9222) names the browser fallback port.

## [1.75.0] - 2026-12-16

### Fixed
- `record --browser` recorded silence on the right channel (call audio) for Teams web calls: Teams plays call audio through a Web Audio graph, not a media element. The recorder now taps the page's remote call mix (a `MediaStreamAudioDestinationNode`; never the mic, echo-canceller or outgoing graphs) when no element carries audio or the right channel stays silent, re-scans for rebuilt graphs, and walks again at once after a reconnect. Audio a page sends only to `AudioContext.destination` never passes through a MediaStream and still cannot be tapped (#304).
- `record --browser` stopped for good when the tab reloaded or the CDP browser restarted. It re-injects after a reload and reconnects (`--reconnect-seconds`, default 180) to the same tab, else the tab that shows call UI; segments are joined into one file. `live` keeps following while the recorder reconnects.
- `autorecord install --app` wrote the same launchd label (`com.whosaid.autorecord`) as the browser agent, so installing one mode replaced the other. `--app` now installs `com.whosaid.autorecord.app`; an older app-mode install under the shared label is moved to the new label on `install --app`, and installing both modes into the same `--into` folder is refused (exit 2). `uninstall` takes `--app` or `--browser` (bare `uninstall` removes both), and `status` lists every installed agent (#305).

### Added
- Silent-right check: a `record --browser` capture of at least 5 s taken during a call whose right channel peaks at or below -80 dB logs `CHECK FAILED silent-right <path>`. The file is kept and the exit code stays 0, so `whosaid record` still reports the path; `autorecord status` shows it as `last_check` and the app warns next to the last recording (#304).
- Silence alert: right channel below -80 dB for 60 s during a call (`--silence-alert-seconds`) alerts once per stretch via `WHOSAID_ALERT_HOOKS` (default: desks urgent-notify + desk-send DECISIONS when present).
- No-join guard: the recorder refuses navigation, new-tab and input CDP calls, Join/Call selectors and meeting-join URLs.
- `whosaid live tabs [--json]`: browser tabs that show call UI (hang-up / call stage). The account-wide "In a call" presence does not count.

## [1.74.1] - 2026-12-16

### Fixed
- `whosaid drafts stage --help` (the drafts usage page) and the `lib/drafts.py` usage now list `drafts stage --siblings-apart`, which 1.74.0 added without either (#303).

## [1.74.0] - 2026-12-16

### Added
- `drafts stage --siblings-apart` (#303). By default `drafts stage` refuses a draft while any other open draft goes to the same chat ("other open draft(s) to ... fold them into one"). A caller that keeps such drafts apart on purpose and sends each on its own (the fleet outbox, which approves per draft) passes `--siblings-apart`: open siblings no longer refuse, and a result lists them under `"siblings_apart"` (the CLI names them on stderr, so stdout stays `ID: staged in ...`). A sibling already staged in that chat (same thread, or the same label when either thread is unknown) still refuses, since its text holds the compose box.

### Fixed
- Two drafts whose thread ids are both known and differ are no longer rivals for one compose box only because they share a chat label (#303).
- `drafts stage --tab T` named the endpoint it would use as "Teams app on port 9333" whatever the tab, even when the tab was a browser tab the stager then used on port 9222. The `stager:` line now names the tab and the endpoint it really goes to: "browser on port 9222, tab T (the Teams app on port 9333 does not list it)" or "Teams app on port 9333, tab T" (#303).

## [1.73.0] - 2026-12-16

### Added
- `drafts stage-file --app-only` and `--replace-if-box PREV` (#302). `--app-only` stages only into the Teams desktop app: no app on its DevTools port, an explicit port that isn't the app's, or a `--tab` the app doesn't list is exit 1 with `"reason": "no_app"`, and nothing is touched (no fallback to the browser). `--replace-if-box PREV` takes the stage file of an earlier stage (its `bodyHash` must match its body, else exit 2) and replaces the compose box only when it still holds that stage: right before clearing, the stager reads the box and compares text, links, mentions and formatting the way `drafts send` does (attachment chips aside). A box holding anything else (attachment chips under an empty text included) is exit 1 with `"reason": "box_not_ours"` and is never cleared, even with `--replace`; the error gives only counts and short hashes, never the box text. An empty box just stages. A full box without either replace flag now also says `"reason": "box_not_empty"` (same error text). Every staged result carries `"surface": "app"|"browser"` and `"target"`, the page's DevTools target id, which `drafts send --tab` takes back. The stager prints the reason as a last JSON line (`{"sent": false, "reason": ...}`), so callers never match prose.

### Fixed
- `drafts delivered --wait N` no longer ends with `no_id` on its first poll right after a send pressed in a browser tab (#301). A message sent from a Teams page renders before the server gives it an id, so a match without an id is the normal state for the first seconds; `no_id` is no longer final and polling goes on until `--wait` runs out. The verdict is `no_id` only when the last poll still shows a match without an id; a later poll that sees the id is `verified` (source `browser`). `several` and `mid_mismatch` still stop at once.

## [1.72.4] - 2026-12-15

### Fixed
- `drafts send` stopped by SIGTERM or SIGHUP now always ends as `Interrupted by SIGTERM` (or `SIGHUP`) with exit 3 once Send was pressed (#300). The signal handler used to raise in whatever code was running, and when that was a websockets callback the exception was caught there: the send reported `browser connection closed` or `sent 1011 (internal error)`, or the signal was lost and the send carried on. The handler now only records the signal and cancels the send from the event loop, and a check right before the press keeps the old abort: a signal while the draft saves still ends with `Nothing was pressed. The attempt was cleared`.

## [1.72.3] - 2026-12-15

### Fixed
- `whosaid teams launch` (and `whosaid_teams_launch`) starts the Teams desktop app in the background with `open -g`, so launching it for the drafts stager no longer brings Teams to the front and takes your focus (#298). The stager only needs the DevTools port, not the front window. The SwiftBar menu's unattended SwiftBar relaunch gets `-g` too. Opens that show you something to act on (the System Settings privacy panes, the Shortcuts import, `whosaid app open`, a log or file you clicked) still come to the front on purpose.
- `drafts send` no longer refuses an approved send in a zoomed Teams window over the attach button's hidden file input (#299). A clipped file input is 1px wide and high, but a zoomed window computes it fractional (0.992647px at devicePixelRatio 1.7), and the check wanted exactly `1px`. The same tolerance as the #297 Tabster dummy now applies: a computed width, height and clip right and bottom edge from 0.9px to 1.1px pass. Position must still be absolute or fixed, the clip's top and left still exactly 0, and a selected file still needs its staged attachment; a visible size (0.8px, 1.2px, 2px, 20px), `clip: auto` or a static input still refuses.

## [1.72.2] - 2026-12-15

### Fixed
- `drafts send` no longer refuses an approved send in a zoomed Teams window over `content outside the editor (tag i, role none, ...)` (#297). Tabster's focus dummy (#287) has a 1px inline size, but a zoomed window computes it fractional (0.992647px at devicePixelRatio 1.7), and the check wanted exactly `1px`. A computed width and height from 0.9px to 1.1px now pass; every other condition of the dummy stays as strict, and a visible size (0.8px, 1.2px, 2px, 20px) or any text still refuses.
- `drafts send` no longer refuses over Teams' suggested replies toolbar (#297): a `div` with `data-tid="smart-replies-renderer"` and `role="toolbar"` inside the gutter. A suggestion only goes out when pressed, and the sender presses Send alone after a hit test at its point and sends no keys, while a pressed suggestion's text in the editor fails the text check. Inside the toolbar only Tabster dummies, plain untagged wrapper boxes and buttons holding text-only plain boxes pass; a link, picture, field, card, chip, loose text, any other role, or the same toolbar outside the gutter still refuses. The toolbar's inner shape is modeled, not probed from a live page, so a different live shape still refuses (fails closed).

## [1.72.1] - 2026-12-15

### Fixed
- `drafts stage` no longer refuses a Teams compose box that holds only invisible characters (#295). The box length (`JS_LEN`, and the `chars` in the stage result) now drops U+200B, U+200C, U+200D, U+2060 and U+FEFF before trimming, the same set the color check already treats as blank, so a box the editor left with a lone U+2060 counts as empty and stages without `--replace`. A box with any real text still refuses without `--replace`.
- A `drafts stage --new-chat` rerun after an early stop no longer refuses "the To field already holds ..." when the New message pane an earlier run left open holds exactly the people the draft names (#296): it logs that and goes on without picking them again. Every list the field shows (its chips and its label) must pair off one to one with those people (a first-name-only person matches the full name it picked); someone else, an extra person, a missing person, chips and label that disagree, or a collapsed "Selected N users" field with no names to check still refuses as before. A `--group-name` rerun reuses a Group name box that already holds that exact name instead of typing it twice, and refuses one holding another name.

## [1.72.0] - 2026-12-14

### Added
- A refused `drafts send` (and `whosaid_draft_send`) receipt, `result: "not_sent"`, now carries a boolean `retry` (#291, item 3 of #287), so a caller sending on someone's behalf can tell "re-stage and send again" from "stop" without matching the `error` prose. `true` when the page refused, not the draft: the chat is not open or the Teams page is hidden or missing, the compose box text, links, mentions or chips no longer match, the draft is verified but not staged, or another stage or send holds the lock. `false` for everything the same text, approval or setup hits again: sending off, usage, approval and send-log problems, an unexpected element or class in the box, formatting or colors that differ while the text matches, and any unknown error. Several reasons are `true` only when every one is, and a box that differs while one of your messages already reads as the draft (sent by hand) is `false`, so a retry never posts it twice. `unconfirmed` receipts carry `retry: false`, and a sender result without the field reads as `false`.

## [1.71.5] - 2026-12-15

### Fixed
- A live session whose `live run` process exited without the end marker no longer reports `active: true` (#293). The session file's meta now carries `pid` and `boot` (this boot of this machine), and while that process is gone `whosaid_live` (MCP) says `active: false` and `live show` says stale at once, instead of after the 90 s window. `live follow` ends such a session after 2 quiet minutes rather than 15, which still rides through autorecord's restart of a crashed live run (5, 15, 45 s). A file from an older whosaid, another Mac or another boot falls back to the time window.
- `whosaid live account` says why the Teams app's files could not be read (#293): macOS denied access (allow the app running whosaid to access data from other apps, or Full Disk Access), the read timed out (a macOS privacy prompt may be waiting), the store is too big, or the files were changing or damaged on every try. `live run` no longer settles a call's account on its first lookup alone: a miss is looked up again every 30 s, at most 4 more times, and `meta.account` is in the file from the first answer on. A restarted `live run` still keeps what the file says.

## [1.71.4] - 2026-12-14

### Fixed
- `drafts stage` to a 1:1 whose label is a directory-style name, `Last, First (Org, Role)`, no longer reads it as two or three people and stops with `no person named Last in the To picker` (#292). A comma inside parentheses never splits a name, and `Last` is joined back to `First (...)`, so `Lee, Ann (Org), Chen, Bo (Org)` is still two people.
- A `--thread-id` ending `@unq.gbl.spaces` is a 1:1 whatever its label says, so it never goes through New message. With a thread id the chat is found by that id first: the rail row carrying it, then, in browser mode only, the Teams deep link `/l/chat/<thread id>/0`, which must show that id and a title naming the chat before anything is typed. When the deep link doesn't open it, search by label follows as before.
- A `--tab` that the Teams desktop app's port doesn't list now means browser mode (port 9222). The stager used to take the app's port and stop with `no tab <id>`.

## [1.71.3] - 2026-12-14

### Fixed
- `drafts posted` and `drafts delivered` now match a body that keeps a link in the cache's `label (url)` form, as a body copied from a post's `text` does (#288, found on a live read-back that returned `not_found`). `[label](url)`, `label (url)` and the label alone are one post. Where both sides spell out a link's url they must agree, which is stricter than before: a Markdown link to another url no longer matches a post whose label is the same.

## [1.71.2] - 2026-12-14

### Fixed
- `drafts arrived` no longer crashes with `ModuleNotFoundError: No module named 'websockets'` on a PyPI install (#289). `websockets>=12` is now a runtime dependency (it was only in the `test` group). From the git install, which runs `lib/drafts.py` on plain `python3`, `drafts arrived` and `drafts delivered` re-run themselves under `uv run --with websockets` when the interpreter lacks it, the way `drafts stage` and `drafts send` already run their CDP child (`delivered --no-browser` never does). Without uv the answer is exit 4 naming the package, never a traceback, and a DevTools socket that refuses after `/json/version` is also exit 4 (`cannot_tell`). A new `runtime_deps_test` fails when any third-party import in `lib/` (lazy and guarded ones included) has no declared dependency, extra or listed reason.
- A markdown-escaped character in a draft now posts as that character (#290). `- src/\*\*` pasted as `src/\\` (the second backslash in italics), because the stager's renderer had no backslash escapes and paired the two stars. A backslash before ASCII punctuation (`\*`, `\_`, `` \` ``, `\[`, `\<`, `\\`) now makes it literal and goes away, as CommonMark reads it and as the app's draft preview already showed it; inside code spans and fences backslashes stay as typed, and before anything else (`C:\Users`) the backslash stays. `drafts posted`, `arrived` and `delivered` expect the same text, since their body text comes from the renderer (#286).

## [1.71.1] - 2026-12-14

### Fixed
- `drafts delivered` no longer crashes with a traceback when the browser reader breaks, for example when the `websockets` package is missing and a DevTools port is open (#288). That port counts as unread, its error is kept in `browser.error`, and the cache keeps polling, so the run still ends in one verdict (exit 0 or 3).

## [1.71.0] - 2026-12-14

### Added
- `drafts delivered` (and the MCP tool `whosaid_draft_delivered`) confirms a send landed (#288). It polls until `--wait` (default 60 s): the Teams app's offline cache first, then the chat as rendered on an already open Teams page over the read-only CDP reader of `drafts arrived` (the app's DevTools port, then the browser's). It returns one JSON verdict: `verified`, `message_id`, `server_time` (the server's arrival time, never the client clock), `source` (`app` or `browser`), or a `reason` (`not_found`, `several`, `no_id`, `mid_mismatch`, `cannot_tell`, `usage`). Exit 0 verified, 3 unconfirmed, 2 usage. Read-only end to end.

### Fixed
- `drafts posted --thread 48:notes` can now find a send to your own notes chat (#288). The cache decoder dropped the self-chat with the other `48:` system threads; it now keeps it only when asked (`decode(notes=True)`, `load(notes=True)`), so `teams live`, ingest and the draft audit still hide notes-to-self. The cached decode's key includes the flag. Cached messages also carry `server_ms`.

## [1.70.3] - 2026-12-14

### Fixed
- `drafts send` no longer refuses a staged draft with a page attached over `content outside the editor (tag i, role none, in chat-pane-gutter-box)` (#287). The `<i>` is a focus dummy from Fluent's focus library (Tabster): an empty `<i>` with `tabindex`, `role=none`, `data-tabster-dummy`, `aria-hidden=true` and a 1px, near-transparent inline style, which Tabster moves next to the focused region, so with an attachment chip one lands in the gutter. Only that exact shape passes, anywhere in the compose footer outside the editor. An `<i>` with any other attribute, a class, a child, text, a picture, generated content, another role or full opacity still refuses, and so does a dummy inside the editor.
- `drafts send` no longer refuses a staged draft with @mentions over `class on readonly, readonly, mention, mention` (#287). Teams' compose editor holds a picked mention as `<readonly class="skipProofing" itemtype="http://schema.skype.com/Mention" spellcheck="false">` with one plain-text `<mention aria-label mri type>` per word of the name. Only that shape passes, and its name is its words joined by a space, so it still has to match the approved mentions. A `readonly` with another class, attribute, style, text or element, a `readonly` that is not a mention, and a `<mention>` outside one, with a class, a style or an element inside, still refuse.
- Inline code (`skipProofing` on `<code>`) already passed since #282 and keeps its regression tests.
- The `the draft's chat is not the open chat on exactly one Teams page (none)` refusal after staging another draft is correct and unchanged: staging the second draft opened its chat, and the sender never navigates. Stage the first draft again, then send it.

## [1.70.2] - 2026-12-14

### Fixed
- `drafts posted` and `drafts arrived` now match a post whose text has a literal `_` or `*`, such as `fleet_outbox.py` or `ls *.py` (#286). `body_plain` stripped every `*`, `_` and backtick from the draft, but the post side kept them, so `fleetoutbox.py` never equaled `fleet_outbox.py`. It also let a post with those marks missing pass as the draft.
  - `body_plain` is now the text of the stager's own `md_to_html`, so it can't drift from what the stager pastes. Only real markup loses its marks: `**bold**`, a flanked `*italic*`, `` `code` ``, link labels, palette color spans, and list and heading markers.
  - A `>` at the start of a line and `_x_` stay as written, because the stager has no quote or underscore emphasis and posts them literally.
  - Both verbs also accept the draft exactly as written, for a plain-text paste.
  - `same_message` (mark-sent, the sender, chat history) is unchanged: it drops the same marks from both sides.

## [1.70.1] - 2026-12-14

### Fixed
- `teams compose-dom diff` no longer reports a second Send on the Teams desktop app (#285). A live capture showed the Send button inside a toolbar whose aria-label is also "Send", so `SEND_GUARD` matched both and parity said "send: 2 matches, need 1", even for a capture diffed against itself. A capture now records `outer` (matches that hold another match of the same selector), and parity counts only the innermost ones; two real Send buttons, even in one wrapper, still fail. This was never a wrong press: the stager uses `SEND_GUARD` only to refuse clicks, and the sender presses only when exactly one Send control carries the chat's thread id. `SEND_GUARD` is unchanged.
- `teams compose-dom diff` accepts a bare skeleton (an older structure probe with no matches) and a capture from before `outer`: it matches the skeleton in jsdom with today's selectors (bun plus the DOM tests' jsdom; without them it exits 2) and notes a side that carries no aria-labels. A clean diff without `--expect` no longer says "matches the baseline".

### Added
- A live read-only capture of the Teams desktop app's compose box as a fixture (`test/fixtures/compose-dom-diff/desktop-live-collapsed.json`) and a `collapsed-live` baseline pair against the Teams web collapsed skeleton. The app now names its controls `newMessageCommands-*`, like Teams web; the older desktop probe had `sendMessageCommands-*`.

## [1.70.0] - 2026-12-13

### Added
- `drafts posted --mention NAME` (repeat, in order, the stage file's `mentions`) settles a post staged with picker @mentions straight from the Teams cache (#284). The stager types each mention first and drops the body's `@Name`, so the post never matched the body before and only `drafts arrived` could confirm it, with the chat open. With `--mention`, a post matches the body as written or as the stager posts it, and only when every mention is in it (`@First Last`, or one pill per word); a post missing a mention never matches. The output gains `mentions`. `--mention` needs `--body-file`. Without it nothing changes.

## [1.69.0] - 2026-12-12

### Added
- Teams text color and highlight in drafts (#283). A draft marks a span inline, `<span style="color:red">..</span>` or `background-color:`, with a palette name, a plain color name, a hex or `rgb()`. The stager pastes that slot's color from Teams' message palette (8 font colors, 8 highlights; a hex goes to the nearest slot); any other HTML, a gray, a nested span or one in code stays literal text. After the paste (and in `--edit-sent`) it reads the colors back and stops with exit 1 when Teams dropped or changed one, naming run counts, never the text. `drafts send` allows exactly those spans inside the editor: the slot's canonical, light-theme or dark-theme color, the editor's recolor classes only with their variables, and highlight tokens. The colored text runs in the box must match the draft's, slot for slot. An off-palette color, a font color as a highlight, any other style, attribute or class, color on a paragraph or link, a colored span the draft lacks or a dropped one, and colored content outside the editor still refuse. The allowed compose forms come from the Teams web client's code and the jsdom suites; they have not yet been checked against a live Teams compose box.

### Fixed
- Matching a posted message to its draft (send confirm, `mark-sent --check`, posted detection) and the voice lint's word count ignore a draft's span tags, so a colored draft matches the plain text Teams shows (#283).

## [1.68.0] - 2026-12-11

### Added
- `drafts arrived` and the MCP tool `whosaid_draft_arrived` say whether a sent draft arrived, read from the chat open on the Teams page (desktop app or browser) over read-only CDP (#280). It takes a draft id, or `--thread`, `--since` and `--body-file` like `drafts posted`, and prints the same JSON shape, so an outbox that settles sends from `posted` can call it unchanged. Exit 0 means exactly one of your messages since the send is the body, with its message id; 1 not found; 3 two copies, an id-less match or a different `--mid`; 4 cannot tell (no browser, the chat isn't open, or the loaded messages don't reach back to the send). It never opens, scrolls, clicks or types: its CDP client refuses everything but listing, attaching, detaching and a fixed set of read expressions.

## [1.67.4] - 2026-12-11

### Added
- `whosaid teams compose-dom capture|diff` (#281): a read-only capture of a Teams compose footer (skeleton plus what each stager selector matches, computed in the page; no text, names or ids) and a diff of a Teams web capture against a Teams desktop app capture, selector by selector. Editor, Attach and Send must each match exactly one control on both sides; `--expect` compares with the committed baseline. `test/compose_dom_diff_test.py` runs it offline on committed web and desktop skeletons, so a compose change on either side, or a selector edit, fails with the selector that moved.

## [1.67.3] - 2026-12-11

### Fixed
- `drafts send` accepts inline code in a staged draft (#282). 1.67.2 and earlier refused it with "the compose box contains unexpected elements or formatting: class on code": the Teams desktop app puts `skipProofing` on every inline `<code>` in the compose box, and CKEditor puts `ck-code_selected` on the inline code span holding the caret (as it puts `ck-link_selected` on a link). Exactly those two classes are allowed, on inline `<code>` only; any other class, either one mixed with a foreign class, either one on another tag, or either one on a code block's `<code>` still refuses.

## [1.67.2] - 2026-12-11

### Fixed
- `drafts new --new` (MCP `separate=true`) always makes a separate draft again (#279). Since 1.55.0 (#246), with `[drafts] always_merge` on (the default) it was ignored and the new message was folded into the open draft to the same recipient, even one already delivered by another sender, which then had to be closed by hand. A plain `new` still joins the open draft, `--supersedes` still makes a second one, a draft marked sent is never joined, and `always_merge` now only controls the word-limit skip on merged drafts. The `separate_ignored` result field is gone.

## [1.67.1] - 2026-12-11

### Fixed
- `drafts send` accepts the Teams desktop app's notice box in the compose footer (#278). 1.67.0 refused a send there with "content outside the editor (tag div, role none, in chat-pane-compose-message-footer)". The box is allowed only as the footer's child right after the gutter and right before the editor column, and inside it only the notice (a box, optionally `role="alert"`, around a box around text with at most one text `role="button"` span), then optionally a `role="group"` box holding one plain text button. The rest of the box, its icon button included, goes through the usual checks; the same shapes anywhere else, or with links, images, inputs, editable regions, card or reply ids, formatting, extra boxes, Remove labels or generated text, still refuse.

## [1.67.0] - 2026-12-11

### Fixed
- `drafts send` accepts Teams' current compose footer again (#276). 1.66.0 refused every send on it with "content outside the editor". The check now allows each of these, only in its own place and shape:
  - a button icon wrapped in a plain div around a `span role="img"` that holds only the svg;
  - the keyboard hint block after the compose column (text spans and at most one text button);
  - with the formatting toolbar collapsed, a text label beside the send button;
  - the formatting toolbar's Discard button, whose data-tid contains "card".
  - the formatting toolbar's hidden RemoveFormat and RemoveColumnRow buttons, which are not a chip's remove control.

  Text, pictures, images, links, cards or extra structure anywhere else in the footer still refuse.
- `drafts send` no longer copies the message into a compose-box mismatch refusal (#275). A text mismatch gives the first differing position, both lengths and short hashes. A link mismatch gives counts: staged, in the box, missing, extra. A mention mismatch gives both counts and the first differing mention's position. Before, the error quoted about 30 characters of the draft and listed the link URLs and the mentioned names, and that error lands on stderr and in the result JSON.
- `drafts stage --mention` looks for the suggestion only inside the @ list (`#autocomplete-picker-list`), and clicks only once the point it clicks hits that option (#277). Before, an option anywhere on the page with the same name (one left by an earlier pick, say) could be clicked; now a covered option stops with "is covered", the typed query is taken back, and nothing is clicked.

## [1.66.0] - 2026-12-10

### Added
- `whosaid drafts posted --thread T [--since ISO] [--body-file F] --json` answers "was this posted?" read-only from the Teams desktop cache: your own posts in that thread (`mid`, time, normalized text, `mine: true`) and, with a body file, an exact match per post (`matches`) that tolerates the invisible characters Teams puts around a mention pill. Exit 0 for exactly one match, 1 for none, 3 for more. Another person's post with the same text never counts.
- `drafts send` now proves exactly one copy posted. A matching message already in the chat before the press no longer counts, the receipt's `mid` is the posted message's id (from its `content-<id>` element, the same id the cache uses) when the one new copy is your last message, and two or more new copies return exit 3 with `sent: true` and `posted N copies`. The receipt's field set is unchanged.
- The stager removes Teams' automatic link preview card from the compose box after the paste (`WHOSAID_STAGER_PREVIEW_WAIT`, default 3 s), only inside the compose footer, and exits 1 if one is still there. The stage output adds `previews_removed`.

### Fixed
- `--mention` refuses a name like "Add someone to the chat" before the browser is touched, so the picker can never click the add-people row.

## [1.65.0] - 2026-12-10

### Fixed
- `drafts send` no longer refuses every draft on the current Teams web layout with "content outside the editor (tag div, role none), styled div". Teams' own compose chrome now counts as chrome: the editor's `overflow:hidden` style, the bottom toolbar's hint text, the avatar picture in the gutter, and the editor's helpers beside it (empty cards, the spelling layer, a `<style>`, the hidden screen-reader region). Each is allowed only in that place and shape. Text, pictures or other elements anywhere else outside the editor still refuse. The refusal now names the compose region it found them in (for example `in chat-pane-gutter-box`).
- `test/drafts_test.py` ran only the test classes above its `__main__` block. All of them run now.

### Added
- `whosaid drafts send ID --snapshot --approval-file RECEIPT` sends a draft kept outside whosaid's store, from an outbox's snapshot receipt (`body_file`, `attachments` with paths and hashes, `threadId`, `number`, `version`). It refuses a changed body or attachment hash, before any page read and again right before the press. A confirmed press prints the same receipt fields as a native send, with `mid: null`. The store is never written. See [docs/fleet-snapshot-send.md](docs/fleet-snapshot-send.md).
- `whosaid drafts stage-file FILE` stages such a draft from a JSON stage file (`id, destination, threadId, body_file, attachments, mentions`). An optional `bodyHash` is checked against the body and an optional `app` must be `teams`; other keys are ignored. It uses the built-in stager under the outbox lock with all of its checks, and never sends. Exit 0 means staged (or a dry run); a stage the stager did not prove exits 1.
- Docs: staging and sending need a visible Teams page. A hidden surface (CDP type `other`) is never used.

## [1.64.0] - 2026-12-10

### Fixed
- The Teams cache reader (`whosaid teams live|chats|sync|cache-status|calendar`, `whosaid_teams_live`, and the drafts checks) now finds the `teams.cloud.microsoft` store as well as `teams.microsoft.com`. Teams on the web now runs at `teams.cloud.microsoft`, so a browser profile's IndexedDB directory set in `WHOSAID_TEAMS_CACHE` held only `https_teams.cloud.microsoft_0.indexeddb.leveldb` and the reader said there was no cache. When both stores are there, the one Teams wrote last is read.

### Added
- `--origin teams.microsoft.com|teams.cloud.microsoft` on `whosaid teams live|chats|sync|cache-status`, and `WHOSAID_TEAMS_ORIGIN`, force which store is read. A `WHOSAID_TEAMS_CACHE` that names one `<origin>.leveldb` directory reads that one. `cache-status --json` reports `origin`, and the "no Teams cache" message names both stores it looked for.

## [1.63.0] - 2026-12-10

### Added
- `whosaid teams live --fetch-images` (and `fetch_images` on `whosaid_teams_live`), off by default: an inline image the Teams app's cache lacks is fetched through the running app's DevTools port (`whosaid teams launch`, `--port`), read-only. One page socket sends only `Runtime.evaluate`, which checks the service worker cache and then makes a GET with the app's own session. Only https URLs on Teams image hosts are fetched (`WHOSAID_TEAMS_IMAGE_HOSTS` overrides), with a 15 s limit per image and 90 s per run. The image is copied under the same rules as a cached one (`~/.cache/whosaid/teams-images`, mode 600, png/jpeg/gif/webp checked by its first bytes), and `images_fetch: {port, attempted, fetched, failed, error}` reports what happened. The MCP server now starts with `websockets`.

## [1.62.0] - 2026-12-10

### Added
- `whosaid teams live --json` and `whosaid_teams_live` messages with inline images carry `attachments`: one `{kind: "image", path, mime, size, source_id, url, alt}` per image, in message order, instead of only the literal `[image]` (which the text keeps). `source_id` is the AMS object id or Graph hostedContents id and `url` the https source. When the Teams app's service worker cache holds the image, it is copied read-only to `~/.cache/whosaid/teams-images/<sha256>.<ext>` (mode 600) and `path`, `mime` and `size` describe the copy; otherwise they are null. No bytes or `data:` URLs go in the JSON and nothing is fetched. `WHOSAID_TEAMS_IMAGE_CACHE` points at another CacheStorage directory.

## [1.61.1] - 2026-12-09

### Fixed
- `drafts send` no longer refuses every draft with an @mention: Teams puts an invisible U+2060 (WORD JOINER) before the name in the compose box, and the sender's compare now ignores it in the box text, the formatting and the mention names, like nbsp and the zero-width characters it already ignored. A real changed character or a wrong mention name still refuses.

## [1.61.0] - 2026-12-08

### Added
- A live call file says which account the call belongs to (#270): `meta.account` on the `.jsonl`'s first line, from the first write and unchanged for the whole call, and the same in a `live pull` mirror. It is an email address, an E.164 number or `teams:<tenant>/<user>`: for a recording of the Teams desktop app the account signed in there (read from the app's files on disk), else the line in `~/.config/whosaid/account`, else git's `user.email` (never a noreply address). It is left out when not known. The git address is not used when it would be a guess: the Teams app's files can't be read or may hold several accounts, the setting is unusable, or it isn't known which app was recorded. Other apps and browser recordings never get the Teams account.
- `whosaid live account [--app A|none] [--json]` prints the account a call recorded on this Mac would get and which step it came from (#270).
- `whosaid teams live --json` and `whosaid_teams_live` messages carry `account`, the signed-in account they were read for (#270).

## [1.60.1] - 2026-12-07

### Fixed
- Bind Teams draft send approvals to the staged chat, thread and content (#266, #267). Existing `drafts send` and `whosaid_draft_send` callers must now pass the hash and thread ID. Use `--expect-hash` and `--expect-thread-id` on the CLI with values from `whosaid drafts show ID --json`. Approval files require `hash` and `threadId`. For drafts with more than one mention, pass the staged mention list in order with `--expect-mentions`, the MCP argument `expect_mentions`, or the approval file field `mentions`. Approval words must match one of the exact forms in the README. Old-style calls are refused before Send is pressed.
- Allow at most one press per approval, even if the parent process dies. The send log refuses ambiguous damage and provides repair steps. If Send may have been pressed but delivery cannot be confirmed, the CLI reports an unconfirmed outcome and exits 3 (#267).
- Check the compose box for unexpected formatting, attachments, cards and other content. Normal editor controls, links and fenced code blocks are supported. Attachment selections must match staged filenames and counts. File contents in the compose box are not compared. If Teams keeps a file selected from an earlier send, the next text-only draft can be refused before Send is pressed (#267, #268).

## [1.60.0] - 2026-12-03

### Added
- A draft's recipients can change in place (#259): `whosaid_draft_write` takes `to` and `new_chat`, and the CLI has `whosaid drafts recipients ID [--to "A, B"] [--new-chat|--no-new-chat] [--thread-id ID]`. The change marks the draft stale until the next verify, drops the old chat's thread id unless a new one is passed, and is refused on a sent or staged draft (unstage first) or when another open draft already goes to the new recipients. Drafts whose recipients never change keep the same content hash.

### Fixed
- A `max_speakers` bound (a workspace `[diarize] max_speakers = 8` sets one on every ingest) no longer makes the speaker count worse than no bound. When the auto count saturated and the plateau recovery abstained, the bounded path counted every cluster with 3 or more substantive turns and folded none of them, so a 2-person call came out as 5 speakers with one person split over four labels. It now folds minor same-voice clusters the way the unbounded path does (`absorbed_minor` on the `bounded-substantive-count` fallback, named in the warning); `WHOSAID_COUNT_RECOVERY=legacy` keeps the old count (#262).
- `whosaid search --speaker` (and `whosaid_search speaker=`) reads `_` in a speaker label as a space, so `Alice_Example` and `Alice Example` each find the person's turns in both meeting folders (`transcript.speakers.txt`) and Teams chat folders (`teams.speakers.txt`), in exact, meaning and hybrid mode. `_` and `%` in the filter are no longer SQL wildcards (#261)
- `teams_cache sync` no longer files a chat under a title that names the wrong people (#264). A name inherited from older folders (by chat id or by message-id vote) is kept only while it fits the chat: a 1:1's name must name the other person of its id, and an untitled group with a known roster is never named as just one of its members or by its raw id. Untitled groups are named from their roster, so a group where only one member has posted no longer looks like the 1:1 with them. Folders that record a renamed chat's id are relabeled on the next sync (`source.chat_name` and the `# Source:` line); `[teams.chat_names]` overrides still win.
- An unknown speaker no longer leaves the reader to guess a name. When the recording falls in a Teams/Outlook calendar event, its attendees narrow naming: an enrolled voice that was not invited needs `--absorb-threshold` (0.85) to name a cluster instead of the 0.50 match threshold, and each still-unnamed cluster gets a suggested attendee (the one without a placed voice, or the closest enrolled one, or a candidate list). Suggestions show in the speaker cards (`UNIDENTIFIED; suggested: Bob?`), the speakers.txt header and the sidecar (`attendees`, `suggestions`); turns keep `SPEAKER_NN`. `relabel --auto` applies it to existing folders. `--attendees A,B` overrides the lookup; `--no-calendar` or `WHOSAID_CALENDAR_ATTENDEES=off` turns it off (#260).
- `whosaid teams transcript-live` no longer reports `panel closed` forever when the call window's page outlives the call. When the attached page reads as neither an open panel nor a call, the stream looks for the window again, the same way `--once` does, so it reports `window not found` once the call is gone (#265).
- Drafts stager, new-chat To field: a pick is read from the desktop app's `people-picker-selected-user-*` spans, and from the "Selected N users" count once Teams collapses the field at 4 people, so a correct To field no longer stops the stage with "the To field doesn't show <name>". A To field left over from an earlier run now stops before any pick, naming who it holds, and every failure prints the raw To-field read (#263).
- `drafts stage` and `drafts stage --edit` record the outcome on draft.json as it is after the stager ran, so an edit made while it ran is kept; `staged_hash` is the content that was pasted (#263).
- The stager logs its steps, To-field and attachment reads and the outcome to `stage.log` beside the draft (or `$WHOSAID_STAGER_LOG`; `off` turns it off), and prints the log path with any error (#263).
- `--cdp-port` set to the Teams app's port (9333, or `$WHOSAID_TEAMS_CDP_PORT`) is app mode when the app answers there, so pages are copied into the app's sandbox first and the attachment chip stays (#263).
- A `--bypass-outbox` stage of a draft's `draft.md` is recorded on the draft (status staged, `staged_hash`, a `staged` event with `bypass_outbox`), or as an event only when the draft is closed or draft.md changed meanwhile (#263).

## [1.59.1] - 2026-12-01

### Fixed
- An `@Name` typed in a draft's text is no longer pasted as plain text when the draft has no matching `--mention`. `drafts verify` adds each such name to `mentions[]` when it resolves to a chat member or a known person (full name, or a first name one chat member has), and fails with the literal and the fix otherwise; `drafts lint` reports both without writing; `drafts stage` refuses a draft whose text holds an @Name its mentions lack (re-verify), and the stager exits 2 before touching the browser on any leftover @Name (#257). The stager also drops a literal `@First` when one `--mention` has that first name.

## [1.59.0] - 2026-12-01

### Changed
- `whosaid decisions`: the filler word list that decides whether a cue sentence names its subject uses neutral words only; a few situational words were dropped (#255).

### Added
- The PyPI package ships a `whosaid` console script (#256). `decisions`, `topics` and `drafts` run from the installed package, `whosaid --version` prints the package version, and any other subcommand exits 2 and points to the git install. Before, the wheel had only `whosaid-mcp`, so `uvx --from whosaid==X whosaid ...` quietly ran whatever `whosaid` was first on `PATH`.
- `test/pypi_cli_test.sh`: builds the wheel, installs it ahead of an impostor `whosaid` on `PATH`, and checks `--version`, `decisions` and a launcher-only subcommand.

## [1.58.2] - 2026-12-01

### Fixed
- `whosaid decisions` (local engine, and the live decision events built on it) no longer takes bare agreement for a decision (#255). A sentence with a decision cue ("let's", "we'll", "we should") is a proposal only when it still names its subject once the cue, filler, pro-forms and generic verbs are stripped: two content terms, or one after a choice or placement cue ("go with Postgres", "can be moved into staging"), or an id (`PROJ-12`, `#31`). "Alright then, let's just do it." and "Yep, we'll go with that one." no longer make ledger rows.

## [1.58.1] - 2026-12-01

### Fixed
- `whosaid drafts send` / `whosaid_draft_send` now refuse approval words that don't plainly say send (#250): a bare option letter or decision answer ("A", "901a"), a yes, or a hedged or negated phrase ("don't send", "send if it looks fine", "wait, then send") is not a send for that draft. Nothing is pressed or logged.

### Added
- `test/drafts_sender_dom_test.py`: the sender's own JavaScript (Send targets, compose state, hit test, confirm) runs against the jsdom fixture after a real stage: a dry run dispatches nothing, a send is one mouse press at the Send button's centre and confirms, and a changed character, another chat or a changed link refuses.

## [1.58.0] - 2026-12-01

### Added
- Drafts: an explicit, opt-in send of one staged draft with an approval record (#250). `whosaid drafts send ID --approved-by NAME --approval-words "..." --decision-id DID` (or `--approval-file F`) and the MCP tool `whosaid_draft_send` are off unless `WHOSAID_DRAFTS_SEND=1`. A new module, `lib/drafts_sender.py`, does it; the stager is unchanged and still never sends. The send refuses, with nothing pressed, unless the draft is staged with its current verified content and passes the gate, the approval record is complete and its decision id is unused, the draft never had a send attempt, its recorded thread id is a real chat (a chat not created yet, or any other id shape, is refused), exactly one visible Teams page has that chat's compose box open (the thread id on its Send button), and the box holds exactly the staged text (whitespace aside), links, mentions and chips. Its CDP wrapper refuses every key event, inserted text, tab open, activation and navigation, and allows one armed mouse press. Under the outbox lock it fsyncs an `attempt` line to `<drafts dir>/.send-log.jsonl`, clicks Send once, waits for the box to empty and the message to show up, logs `sent` or `unconfirmed` (exit 3) and marks the draft sent. A draft with an attempt line is never sent again, even after a crash. `--dry-run` runs every check and dispatches no input. `drafts list --json` and `show --json` now carry `content_hash`, `staged_hash`, `staged_at` and `thread_id`, and `list` rows carry `replied_since_staged` (true when someone else posted in the chat since staging, null when not staged or with no workspace).

## [1.57.0] - 2026-12-01

### Fixed
- Staging a draft to two or more people gave up with "no chat named ..." when their group chat wasn't in the left rail or Teams search, and a `--new-chat` group draft searched the rail and the top search bar before it would press New message. Every draft to two or more people (`"A, B and C"`), and every `--new-chat` draft, now goes through **New message** and the To picker: the stager picks each person (a first name alone, as a group's rail label shows it, picks the one person with that first name) and Teams itself shows the chat those people already have, else a new one. The thread id tells them apart: a real one is reported with `"existing_chat": true`, and a new chat's `19:preview-` id is never reported or stored. A cached thread id for another chat of theirs is a note, not a stop, since the To chips prove who it goes to. A chat title that only reads like people ("Sales and Marketing", nobody by those names in the picker) still opens from the rail or search, and a one-name draft that the rail and search don't have falls back to New message instead of giving up (Q896, replaces the #223 lookup).
- After the To picks the stager now waits for the group's own chat: live, Teams shows the first person's 1:1 for a moment after the first chip, and a 1:1 id (or the chat from before the last pick) is never taken for a group; a pane that stays on one stops before typing.
- `whosaid drafts stage ID --replace` (or `--force`, MCP `replace=true`) on a draft already marked staged opens its chat and puts it back. Before, the stage was skipped as "already staged" from the record alone, even when Teams no longer held the text; a plain stage still skips, and now says how to put it back.
- A `19:preview-` thread id a stage once stored as a draft's chat is no longer reused for other drafts to the same people, and `drafts new --thread-id` refuses one.

### Added
- `whosaid drafts new --group-name NAME` (MCP `whosaid_draft_new(group_name=...)`, stager `--group-name`): stage into a new, named group chat even when these people already have one, through Teams' **Add group name** in the new message (Teams shows a blank new chat; the group itself is made when you send, which the stager never does). It needs two or more people, and the stager stops before typing if Teams still shows an existing chat.

## [1.56.3] - 2026-12-01

### Changed
- Drafts: an attached page is opt-in and off by default (#251). A draft is the plain message; `--page` / `drafts attach` add a page only for content that really needs one (a design, a long list of values or steps). The README example, the app's Stage tooltip and the `whosaid_draft_new` / `whosaid_draft_stage` MCP descriptions no longer read as if every draft carries a page. No change to verify or the stager: tests now cover a page-less draft that verifies and stages with no `--attach` (nothing sent), and a restage after detaching the only page that clears the old chip.

## [1.56.2] - 2026-11-30

### Fixed
- Staging a draft with a video attachment (`.mp4`) failed with "attachment chip for <file> never showed up in the compose box" although every file had uploaded. The Teams desktop app renders a video upload as `file-preview-root > [data-tid="file-chiclet-<name>"]` under the file well, which the chip lookup had no pattern for, so only the document cards counted. Video cards now count as chips, and their `file-chiclet-close` button is a remove control, so `--replace` clears them too (#249).

## [1.56.1] - 2026-11-30

### Fixed
- The synthetic release gate (`test/diarize_eval/release_gate.py`) refused to run with any `--state` other than the default: `realistic.py` wrote absolute `enrolled_clip` paths into each blend meeting's `truth.json`, and the gate hashed those bytes, so the corpus fingerprint depended on the build directory. The paths also pointed at the `<set>.tmp` dir the build was renamed from. `realistic.py` now writes `enroll/<voice>.wav` (meeting-relative), `run.py` resolves meeting-relative, pool-relative and old absolute clips, and the gate hashes a canonical `truth.json`. Two builds in different dirs give the same fingerprint. The baseline's `corpus_fp` moves to the canonical hash of the same corpus; its metrics are unchanged (#248).

## [1.56.0] - 2026-11-30

### Fixed
- `whosaid live serve --serve-only` no longer runs forever after the call. It used to sleep in a loop that ignored `--once` and `--max-hours`. Now it stops at the first of: the call it watched ends; no session written for `--idle-min` minutes (new, default 20, `0` = off), which also covers a crashed capture that never marked its session ended; `--max-hours`. `--keep-serving` keeps the old after-the-call behavior, with idle and max-hours still applied. Behavior change: an existing serve-only setup that stayed up across several calls now needs `--keep-serving --idle-min 0` (#247).

### Added
- `whosaid live serve --funnel 443|8443|10000`: turns Tailscale Funnel on for the serve and off again on every exit (call ended, idle, max-hours, Ctrl-C, SIGTERM, SIGHUP, an error). Each Funnel run gets a new token, printed on stdout (`--keep-token` reuses the file). It needs the loopback bind and implies `--once`. `whosaid live funnel-guard` turns Funnel off when the serve that opened it is gone (kill -9, crash), and `contrib/live-funnel-guard` runs it from launchd. `WHOSAID_TAILSCALE` picks the binary (#247).

## [1.55.0] - 2026-11-27

### Changed
- Open drafts to the same person always merge into one: `new` joins the open draft to that recipient even with `--new` / `separate=true` (the result says `separate_ignored`), and verify no longer warns about the word limit on a merged draft (`merged_from` or contributors), since the user reviews the one message before sending. `[drafts] always_merge = false` in whosaid.toml restores a second draft on `--new`; `--supersedes` still makes one (#246).

## [1.54.0] - 2026-11-27

### Added
- `whosaid drafts sweep [ID ...] [--to NAME] [--offline] [--json]` and the MCP tool `whosaid_draft_sweep`: a read-only outbox hygiene report. Per open draft it flags `orphaned` (the owner session is gone, or its pid now belongs to another session or was reused), `fact_stale` (the text or a non-dropped claim presumes a PR or ticket is still pending, e.g. "once #N lands", when it already merged or closed, or the reverse; PRs via `gh pr view`, tickets via `[drafts] ticket_state_cmd`; refs it can't look up are `unchecked_facts`, never fresh), `aged_out` (open past `[drafts] open_ttl_days`, default 7) and `rivals` (other open drafts to the same person, why `new` didn't join them, and the `whosaid_draft_merge` call that folds them). It never adopts, drops or saves (#246).

### Changed
- `new` records why it didn't join an open draft to the same recipient (`join_skipped`: `separate` or `supersedes`, plus the rival ids) on its `new` event. `stage`'s refusal of a draft with rivals now says why they weren't joined (recorded, or inferred from history for older drafts) and returns the `whosaid_draft_merge` call (`merge` in the failed row) next to the CLI line (#246).

## [1.53.0] - 2026-11-26

### Added
- `test/diarize_eval/release_gate.py`: a synthetic release gate for machines without the by-ear meeting corpus. It builds 14 fixed synthetic meetings from the cached TTS voice pool (seeds 7101 to 7103, crosstalk blends included), teaches half the voices to a throwaway registry, then transcribes blind, sets one transcript-only label, and names the clusters with `reprocess --match-threshold 0.7` as the replay does. Each cluster is scored ok, missed, swap, stranger, blend or wrong (`score.score_clusters`). It also runs the `run.py` modes, `live_diarize_eval.py --fast`, and a `live serve` / `live pull` loopback round trip with a right and a wrong token. Results are compared to the committed `test/diarize_eval/gate_baseline.json` with a tolerance per metric (`score.gate_compare`). Exit 0 pass, 1 regression, 2 cannot run. `--write-baseline` refreshes the baseline. docs/diarize-eval.md lists what it covers of the by-ear replay, the red/green runs and v1.52.0's numbers.

## [1.52.0] - 2026-11-26

### Added
- `whosaid live serve` and `whosaid live pull --from HOST:PORT`: share a live session with another Mac over a private network. `serve` runs `live run` (or, with `--serve-only`, serves what is already being written) and answers `GET /sessions` and `GET /sessions/<stem>?cursor=C&wait=S` read-only, with the same cursors `live follow` uses and a long-poll of up to 30 s. It binds one address (default 127.0.0.1, never a wildcard) and needs `Authorization: Bearer <token>` from `~/.config/whosaid/live-token` (`whosaid live token` makes it, mode 600); without a token file it serves loopback only. `pull` mirrors the remote's newest session into the local `.live/` with `"source": "remote:<url>"`, keeps the remote's times, resumes from its cursor after a drop, refetches the whole session for names given later, marks it ended and waits for the next call; a missing or wrong token is a 401 and exit 2. `live status --json` and the MCP live tool report `source`. The README documents the protocol for other clients (#244).

## [1.51.1] - 2026-11-26

### Fixed
- `whosaid app build` builds again on the macOS 27.2 Command Line Tools SDK, which ships no SwiftUI macro plugin (`@State` fails with "plugin for module 'SwiftUIMacros' not found"). It builds on the default SDK (`$SDKROOT`, else xcrun's) and, if that fails, once more on `MacOSX26.5.sdk`, logging which SDK it used; with neither SDK present it says what it looked for. `whosaid app test` does the same and now passes the CLT's swift-testing macro plugin folder, so `@Test` and `#expect` compile under the Command Line Tools (#245).

## [1.51.0] - 2026-11-24

### Added
- `whosaid teams transcript-live [--jsonl]`: the Teams desktop call's live transcript panel as a read-only live source. It polls the panel rows, prints each row once by row id (`{"id","at","speaker","text","final"}`), reports `ok` / `panel closed` / `window not found` once per change and a gap when rows may have scrolled past unread, and finds the call window again on every reconnect instead of caching its page id (#242).
- `whosaid teams open-transcript` and the MCP tool `whosaid_teams_open_transcript`: open that panel and nothing else. Only allow-listed control names are clicked, a deny-list (Stop transcription, Leave, Mute, end, hide, camera...) is checked on the control under the pointer before every click, no key is ever sent, and it refuses when the panel is already open (#242).

## [1.50.1] - 2026-11-23

### Fixed
- An autorecord upgrade that swapped the LaunchAgent without stopping the running Call Recorder app left the old version recording forever. `open -a` hands `--args` only to a new instance, so the new job failed every minute with LaunchServices error -600, or attached to the old instance and waited. `autorecord status` (exit 5, `--json`: `stale_launchers`) and the menu bar now name the older recorder, and `autorecord install` waits for the old launcher to exit before it bootstraps the new job. Note: `ps` shows the job's `open` line with the first character of each argument missing; that is `open` rewriting its own argv, not a broken plist (#240).
- App mode's LaunchAgent now uses `KeepAlive = true`. `open -W` exits 0 however the recorder app ends (quit, crash, SIGTERM), so `KeepAlive {SuccessfulExit: false}` never restarted it (#240). Re-run `whosaid autorecord install` between calls to pick this up.

## [1.50.0] - 2026-11-20

### Changed
- Encrypted backups no longer name objects by their content hash. Names are an HMAC under a random key kept inside the encrypted manifest, so a storage host that already has a copy of one of your files can't confirm it is in the backup. Every recipient can read the key, which leaves room for shared backups (#238).
- Encrypted objects and manifests are zero-padded to Padme size buckets (at most about 12% larger, 4 KiB minimum) before encryption, so exact file sizes don't show. Restore and verify trim to the recorded size (#238).
- The plaintext `_whosaid-backup.recipients` file is gone. The recipient fingerprint moved into the encrypted manifest, and a run deletes the old file. Changing recipients now also rotates the names key (#238).
- Backups written by earlier versions still restore. Their next run re-uploads every object under a keyed name, and `backup gc` removes the old ones. Without local state or `--identity`, a run against an existing encrypted backup now warns that it will upload everything again (#238).
- `<ws>/.backup/` state files are written 0600, since they cache the manifest and its names key (#238).

## [1.49.1] - 2026-11-20

### Fixed
- `whosaid drafts audit`: the "cache has no messages in this chat since DAY" caveat named the UTC day, so an evening message in the Americas showed as the next day; it now names the local day, like the chat-day folders (#237).
- Five test suites that failed on `main` pass again: shell suites no longer lose a `grep -q` match to SIGPIPE under `pipefail` (which could also let `assert_not_contains` pass wrongly), the app network gate recognizes the Drafts page preview's `LocalOnlyNavigation` coordinator, and the audit caveat test no longer depends on the time of day (#237).

### Added
- `./test/run_all.sh` runs every suite with the dependencies it needs and prints one PASS/FAIL line per file; the test-only dependencies (numpy, `mcp[cli]`, websockets) are declared in a `test` dependency group in `pyproject.toml` (#237).

## [1.49.0] - 2026-11-20

### Added
- `whosaid backup init <ws> --to TARGET` sets up a trusted backup in one step: checks `age`, creates a daily identity (0600), prints a recovery identity once for offline storage, writes `[backup]` with both recipients, then runs a dry run, the first backup and a read-back of every object before turning on the daily schedule and a weekly verify (#234).
- A `state` backup tier: the drafts outbox, `.watch_state.json` and a snapshot of the watcher's launchd settings. Encrypted only (#234).
- `whosaid backup verify <ws>` reads objects back from the target and checks their hashes, counts files per tier (backed up, local, waiting), and with `--full` restores into a temp dir and runs a search that must find a hit (#234).
- `whosaid backup status <ws>`: last good backup, last failure, size per tier, last verify and full verify, dated manifests, alarms (#234).
- Dated manifests (`manifests/<UTC>.age`, newest 30 kept, `--keep`), `backup restore --at STAMP`, and `whosaid backup gc`, which deletes only objects that no kept manifest references and refuses if any kept manifest cannot be read (#234).
- The watcher alarms (notification and an `ALARM` line in `.watch.log`) when the last good backup is older than twice the interval, when no full verify passed in 8 days, or when `age` is missing (#234).

### Changed
- A personal backup without the `biometric` tier now strips voiceprint keys (`cluster_emb`, `centroid`, ...) from every JSON file, as a share does, so voice vectors are only backed up when you choose the biometric tier. Restoring a stripped sidecar over a local one that still has its vectors leaves the local file alone (#234).
- `--prune-older-than` on an encrypted backup drops the entries from the new manifest and leaves the objects for `backup gc`, since older kept manifests still name them (#234).
- `backup restore` writes files that hold keys or voiceprints with mode 0600, records every restored recording by content hash so the watcher does not transcribe it again under a new name, and re-roots restored watcher settings to the new home and workspace path; it never loads a launchd job (#234).

### Fixed
- A scheduled backup with `age` missing no longer says "will retry" on every pass: it is recorded as a failure, alarmed once and shown in `backup status` (#234).

## [1.48.2] - 2026-11-20

### Changed
- Docs: the live Parakeet speed and vocabulary-boosting notes now quote only numbers measured on synthetic speech; the boost default is explained without publishing the private benchmark it came from. A test term was renamed. No behavior change.

## [1.48.1] - 2026-11-20

### Fixed
- `whosaid live --asr parakeet` no longer writes words over digital silence (#236). Parakeet makes up a one-word "Yeah." or "Mm-hmm." on stretches of pure zeros, such as the masked mic leg or a re-transcribed sliver. A segment whose own audio is below the -48 dBFS silence floor is now dropped. On the real model, 20 of 30 silent inputs gave a kept line on 1.48.0 and none do now; real speech keeps every word.

## [1.48.0] - 2026-11-20

### Added
- `whosaid live --asr parakeet` (#235): an opt-in NVIDIA Parakeet backend for the live transcript, through `parakeet-mlx` (model `mlx-community/parakeet-tdt-0.6b-v2`). Whisper stays the default for live and batch.
  - **Picking it:** `--asr whisper|parakeet` or `WHOSAID_LIVE_ASR` (the flag wins; a typo is an error, not a silent Whisper run). A live run started by `autorecord --live` inherits the env var from autorecord's environment. `--model` is the chosen backend's model; `WHOSAID_LIVE_MODEL` stays Whisper's and never reaches Parakeet, which reads `WHOSAID_LIVE_PARAKEET_MODEL`.
  - **Install:** the launcher adds `parakeet-mlx==0.7.0` to the live uv env only when Parakeet is picked (`WHOSAID_PARAKEET_SPEC` overrides the pin). For pip installs there is a `whosaid[parakeet]` extra; without the package, `live run` exits 2 naming it.
  - **Vocabulary boosting:** the workspace's `[transcribe] vocabulary` (`--ws`, else `$WHOSAID_WORKSPACE`) plus repeatable `--vocabulary TERM` is boosted on every chunk with beam search (beam 5, `--boost-weight`, default 1.0). On by default when there are terms, because on the author's own recordings (numbers not published) it fixed most misspelled terms with very few false insertions, and beam search still takes well under a second per chunk. `--no-boost` / `WHOSAID_LIVE_BOOST=0` decodes greedily; with no terms it is greedy anyway.
  - **Naming:** Parakeet tokens are merged into Whisper-shaped segments with word times (a new segment at a 0.6 s pause, after a sentence end once 2 s long, or at 12 s), so the live naming path is the same and a speaker change splits at a word.
  - `test/asr_bench/bench_asr.py`: runs Whisper or Parakeet on one recording, writes a whosaid-shaped transcript for `whosaid ab --compare`, scores term spelling and words in silence, and times live-sized chunks.

## [1.47.0] - 2026-11-20

### Added
- Sent checks catch more sends that went out (#229). A staged `--new-chat` group draft learns its new chat's thread id from the Teams desktop cache (the one chat whose roster fits the recipients and that starts after staging, `thread_id_source: "learned"`) and is matched by that id from then on; when several chats fit, nothing is learned and `mark-sent --check` says why. A rewritten send (your first message in the chat within 10 minutes of staging that the text match rejects) is reported under `probably_sent` with its ratio and message id and stays `staged`; `mark-sent ID` confirms it and stores that message, and `stage` warns about it. `drafts list`, the MCP list and the app's Drafts page flag a draft staged longer than `[drafts] stale_staged_hours` (48) with no message of yours in that chat since, suggesting a re-stage or a drop. `drafts new` takes `--ws`.
- `drafts audit [ID|--staged-before 48h] [--json]` and the read-only MCP tool `whosaid_draft_audit` (#232). The sent checks only read a draft's own chat, so a send that was reworded, or posted in a different existing chat, left the draft `staged` for days. `audit` reads every chat in the workspace and the Teams desktop cache for your messages since the draft was first staged and scores each one against it: the whole-text ratio, the sentences kept or dropped, and shared links, `#123` refs, commit shas and code spans.
  - **Verdicts:** `sent` and `probably sent, edited` (in the draft's own chat), `sent elsewhere` (another chat, with the recipients in it and not in it), or `not sent`. A `not sent` lists the chats searched, your last message in the target chat, and a caveat when the cache has no messages in that chat since staging ("can't rule out a send from another device").
  - **Another draft's send:** a message recorded as another draft's `sent_message`, or another staged draft's text word for word in that draft's own chat, is excluded and named ("matches draft X's send"), never offered as evidence. Same-topic messages that share a link or `#ref` but keep none of the draft's sentences don't match.
  - **Confirming stays manual:** `audit` never closes a draft. `mark-sent ID --message MID` (MCP `whosaid_draft_close` `message`) records that message and its chat, and refuses another draft's send or a message no chat holds.
  - **Restage guard:** `stage` on a `--new-chat` draft whose text already went out in some chat refuses, naming the message, unless `--force` (MCP `force=true`) or `--replace`.

### Changed
- `drafts stage` no longer takes your focus. The stager used to raise the browser or Teams app twice per stage (`Target.activateTarget` plus `Page.bringToFront`): once before the chat-list click (#174) and once at the end ("focusing the tab"). On macOS each one brought the app in front of whatever you were using. Now it reads `document.visibilityState` first. The Teams desktop app's chat window reports `visible` even while other apps are in front (measured), so it is left alone. A hidden browser tab is still activated before the click, then the app that was in front is put back (`lsappinfo` to read it, System Events to restore it, the same approach as cdp-toolkit 3.4.0). If the tab hides again after that, the stager raises it as before. The final raise is opt-in now: `--focus` or `WHOSAID_STAGER_FOCUS=1`. The result JSON gains `focused` and `tab` (`visible`, `activated` or `raised`). `WHOSAID_STAGER_RESTORE_FRONT=0` turns the front-app restore off.

### Fixed
- `drafts stage`: no more false "Teams showed the attachment chip ..., then removed it again" for an upload that landed. In the Teams desktop app the stager failed one stage this way, and the page went out with the message anyway. The check failed on the first read that came up short, and it only looked inside the compose root. Now a short read is rechecked in the compose footer (`message-pane-footer`, which never includes the chat history), where a finished upload's card can re-render. Only two short reads in a row count as a removal. A real removal still fails, and the message now says to check the compose box before attaching by hand. `attachments` in the result counts footer cards too.

## [1.46.0] - 2026-11-20

### Added
- The watcher closes sent drafts (#228). Each pass runs the drafts sent check after the recordings and logs every draft it marks sent (`drafts: <id> sent at ...`), so a staged draft that went out no longer stays `staged` until someone runs `mark-sent --check`. After a Teams cache sync it reads only the workspace, where the sync just put the messages. `[drafts] auto_sent_check = false` turns it off. It never raises.
- `mark-sent --check --backfill` (MCP `whosaid_draft_sent_check` `backfill=true`): records the message for sent drafts closed by hand without one, adding a `backfilled` event and changing nothing else.
- A stage-time sent guard (#228). Before `drafts stage` (with or without `--replace`, and through `whosaid_draft_stage`) pastes anything, it syncs the Teams cache into the workspace, then checks the draft and every other draft recorded `staged` in the same chat against it. If one already went out, the stage is refused with `already sent at <time>` and that draft is marked sent with its message id (`how: stage guard`). A dry run reports the same and changes no draft; it still runs the sync. `WHOSAID_TEAMS_CACHE=off` skips the sync, not the check.

### Changed
- `mark-sent ID` and `whosaid_draft_close` `status=sent` look the message up in the chat (`--ws` / `workspace`, else `WHOSAID_WORKSPACE`) and keep `sent_message`, so a later `stage --edit` finds it by id. With no workspace or no match, they close as before.
- `drafts new` runs the sent check on the recipient's staged drafts before joining one: a draft that already went out is closed (`closed_sent` in the result) and the new draft starts fresh.
- `sent`, `dropped`, `edited` and `backfilled` events record `by`: the agent session, or `watcher`.
- The sent match tolerates an edited send (#229's edited-send case). A name expanded into a full-name mention, a link rendered as `label (url)` or left bare, and a sentence added before sending no longer hide a sent draft: when a long draft's body (greeting and mention marks aside) is at least 90% inside one of your messages, it counts. The guard and the sent check both depend on this. A draft that is already in a chat as your message is now refused at stage time instead of skipped.

## [1.45.1] - 2026-11-19

### Fixed
- `whosaid backfill` no longer rewrites a transcript's `# Speakers (N):` header with every cluster in the diarization sidecar (#233).
  - **Before:** the tiny uncounted fragments went into the list too, and N stayed at the old value. One real 87-minute meeting went from 7 names to 110.
  - **Now:** the header keeps its own membership with renames applied. N moves only by the change, since it counts clusters and two clusters can share a name.
  - **No rename:** with nothing renamed, the line is left untouched.
  - **Uncounted clusters:** these stay on the `# Uncounted` line, except one the registry has now named. A named cluster always counts, so it moves to the header and the sidecar's `uncounted` and `num_speakers` follow.

## [1.45.0] - 2026-11-19

### Added
- `whosaid live export-items <stem> [--format json|csv] [--since <stem>]` and the read-only `whosaid_live_export_items` MCP tool (#227). Each ended explainer becomes one row per ask, question, suggestion, decision or next step, with:
  - a stable id (`<stem>-<kind>-<12 hex of sha1(normalized text)>`);
  - section id and time window;
  - asker, plus an owner when the text names one;
  - the closest verbatim transcript line (clock and speaker);
  - every source (`NNN-*.json:asks[i]`, `recap.json:owes[i]`, `<stem>.ai.json:nextSteps[i]`).

  Only top-level arrays are read, never `revisions[]`. An item a correction marked as a mis-hear stays out. Near-duplicates within a call are merged, and each merged row lists all of its sources. Calls whose transcript meta has `ended: false` are skipped. `--since` exports every ended call after the given stem. The MCP tool is listed through `search_tools`; the default listing size is unchanged.
- `<stem>.explain/items.status.json`: an open/done overlay keyed by row id. `whosaid live mark-item STEM ID --status open|done [--note T]` writes it, and so do the served page's checkboxes (POST `/item-status`, token-checked, same-origin only, at most 4 KB). The page reads it back from `/items.json`, so done state survives outside the browser's localStorage. `export-items` merges the status into each row.

### Fixed
- An ended explainer always gets a final recap now (#227). Before, one was written only when the model or an agent sent it. When the call ends with no recap, whosaid writes `recap.json` and `recap.html` marked `"derived": true` from the call's own sections, with no model call: open questions, what the user owes, and agreed decisions. This runs after `add`/`correct`, in `serve` (including a watcher when no engine is configured), at the engine's final pass, and when capture ends. A recap from the engine or an agent is never replaced.

## [1.44.1] - 2026-11-18

### Fixed
- `drafts stage`: the chat list's "See more" in the Teams desktop app loads the next page of recent chats (a `treeitem` whose value ends in `-load-next-page`). It isn't a section that opens (#226). The stager used to wait for it to read open, so it stopped after one extra page. It now loads up to 3 pages, stops once the chat shows, never clicks an unchanged control twice, and has nothing to collapse afterwards. The selector is checked against the real app (2026-11-18). Sections that really expand (`aria-expanded`) still open and close as before.

## [1.44.0] - 2026-11-18

### Changed
- `record --browser` (and `autorecord --browser`) now respects meeting mute by default. The mic goes through a gain node that is set to 0 while the meeting's mic button reads muted (Teams web `#microphone-button` / `data-tid="microphone-button"` / `data-tid="toggle-mute"`: `aria-label` "Unmute ..." or `data-state="mic-off"`), polled every 250 ms plus a DOM observer. Muted frames are zeroed, not dropped, so the left/right timeline stays aligned. Each mute change is logged (`mic muted: left channel silenced at <time> (+<offset>s)`). If the button is missing or unreadable, the mic is recorded (fail-safe).
- `record --app com.microsoft.teams2` (and `autorecord --app`) now respects Teams mute too (#224). The helper reads the native Teams mic button through macOS Accessibility every 250 ms, off the audio thread (`AXDescription`/`AXTitle`/`AXHelp` "Unmute ..." = muted, "Mute ..." = live; "Mute all" and roster entries are ignored), and writes the mic leg as zeros of the same length at the same offset while muted. Mute changes are logged in the browser format and reach `.autorecord.log`. Fail-safe: no Accessibility grant, no button, an unknown or localized label, conflicting buttons, or a reading older than 1 s record the mic; without the grant it logs `mute: unknown (no Accessibility grant; ...)` once and asks macOS for the prompt once per app (`WHOSAID_AX_PROMPT=0` turns that off). Other apps are not read (`mute: unknown`). `autorecord install --app` lists the Accessibility toggle for "Whosaid Call Recorder" as step 3; the launcher is unchanged, so its Screen Recording grant stays.

### Added
- `--mic-always` for `record --browser`, `autorecord run|install|setup --browser` and the `whosaid_record_browser` MCP tool (`mic_always`): record the mic even while muted. `autorecord install` keeps it in the LaunchAgent's arguments. It conflicts with `--no-mic`. It also applies to `record --app` and `autorecord run|install|setup --app` (#224), where it turns off the Teams Accessibility mute gate.
- `whosaid record --mute-state --app A`: read-only, prints whether this terminal has the Accessibility grant and what the app-mode mute gate reads now (`state=muted|unmuted|unknown`, the labels found). The helper also has `--selftest-mute`, an offline test of the gate run by `test/record_app_test.sh`. A call muted throughout is reported as muted (the helper leaves a `mic.muted` count) rather than with the "unauthorized microphone" warning.
- `whosaid teams pair-api [--check] [--listen S]` / `unpair-api` (#224, opt-in, experimental): store the Teams "Third-party app API" token (stdin, `~/.config/whosaid/teams-api-token`, 0600) so `record --app` also listens on the Teams local API (`ws://127.0.0.1:8124`). While connected, its pushed `meetingUpdate.meetingState.isMuted` wins over the Accessibility read, except that "not in a meeting" falls back to Accessibility and a pushed "muted" never beats a fresh Accessibility "unmuted". `pair-api` exits 0 only once Teams pushed a mute state (3 = connected, nothing pushed; 4 = no answer). whosaid never sends a command. The protocol is unverified: it follows the open-source teams-monitor client, is tested only against a fake server, and may be gone after Microsoft's 2026-06-30 retirement of a legacy meeting-control integration (MC1266901).

### Fixed
- `autorecord install` over a running agent could fail with `launchctl bootstrap failed (Bootstrap failed: 5: Input/output error)`: `bootout` returns before launchd drops the job. Install now waits (up to 15 s) until the old job is gone before bootstrapping.
- `test/record_app_test.sh` and `test/record_browser_cli_test.sh` failed at a random check: `assert_contains` piped the help text into `grep -q` under `pipefail`, and `printf` died of SIGPIPE. They read a here-string now.

## [1.43.2] - 2026-11-18

### Fixed
- (#223) Drafts stage: a new-chat draft addressed to a group now opens the chat those members already have, instead of pressing New message and failing in the To picker. Before creating a chat it checks the chat list, opening a collapsed "See more" section if there is one, then searches Teams for the chat name and each member, matching on the set of members, not the title. `drafts stage` also passes the chat's thread id when the Teams cache has exactly one chat with those members. If two chats have the same members it stops with "ambiguous: N chats", and it only presses New message when nothing matches. The output gains `"existing_chat": true` when an existing chat was used. One-person new-chat drafts keep the plain New message path.
- (#223) A plain (not new-chat) stage also opens a collapsed "See more" section when no visible row matches.
- (#223) A new-chat draft to `A, B and C` is now split into three people for the To picker. Before, "B and C" was typed as one name.

## [1.43.1] - 2026-11-17

### Fixed
- (#221) Drafts stager: before typing anything into Teams, it now prints a "hands off Teams: don't press Enter or Send" line and shows a macOS notification (`WHOSAID_STAGER_NOTIFY=0` turns the notification off). `drafts stage` and `stage --edit` print the same heads-up before starting the stager, because the stager's own stderr only appears after it exits. Mentions still go before the body; `stage()` has a comment explaining why.
- (#221) If the compose box empties partway through staging (usually because Enter sent a half-built message), the stager stops with `compose box emptied mid-stage; check the chat, it may have been sent` and gives no retry hint. Before, it failed later with a misleading `no mention suggestion for <name>`, or pasted the body into the fresh box. It checks the box after each mention, before reporting a missing suggestion, and before the paste.
- (#221) `stage --edit` / `edit-sent` no longer reports a correct paste as empty. Before, it checked the in-message edit box immediately after pasting. Now it re-reads that box for up to 0.8 s before deciding. If the box is still empty, the error says to check the edit box and that Esc cancels the edit, instead of a flat "press Esc" that would discard a good edit.

## [1.43.0] - 2026-11-17

### Changed
- (#222) **The MCP server now lists 7 tools by default instead of 43.** `tools/list` was 67,798 bytes (about 17k tokens) and is now 7,981 bytes (about 2k). It lists `whosaid_search_tools` and `whosaid_call_tool` first, then `whosaid_search`, `whosaid_context`, `whosaid_meetings`, `whosaid_person` and `whosaid_live`. Every other tool is still registered and callable by name, directly or through `whosaid_call_tool`, with identical results and errors. The listing is fixed for the life of the server (`listChanged` stays false). If your host has per-tool allow rules, or something reads the listing expecting every tool, set `WHOSAID_TOOL_PROFILE=full` to get the old listing plus the two new tools.
- (#222) Server instructions are down from 7,217 to 1,975 characters, under Claude Code's 2 KB cap. The text that was cut moved verbatim into the `whosaid://guide` resource.

### Added
- (#222) `whosaid_search_tools {query?, limit?}`: with no query it returns a catalog of every tool, grouped (search, live, drafts, teams, workspace, voices), one line each. An exact name returns that tool's full description and input schema. Anything else returns ranked matches.
- (#222) `whosaid_call_tool {name, arguments?}` runs any tool through the SDK's normal call path. It refuses to wrap either meta-tool.
- (#222) `WHOSAID_TOOL_PROFILE`, read once at startup: unset or `gateway` (the default), `full`, or a comma list of groups such as `gateway,drafts`. An unknown group name exits 2 and names the known groups.
- (#222) `test/mcp_gateway_test.py`: starts the real entry point and checks the listing size per profile, that direct and wrapped calls give identical results, that the listing stays the same after calls, and that the group map covers every tool.

## [1.42.2] - 2026-11-16

### Fixed
- `whosaid live` (and `autorecord --browser --live`) never followed a `record --browser` capture: it only looked for `whosaid-record-app.*` folders with `app.wav`/`mic.wav`, while the browser recorder writes one stereo `capture.webm` under `whosaid-browser-*`, so live sat at "no call is being recorded" for the whole call. Live now finds browser captures too and decodes the growing webm with an `ffmpeg -follow` bridge into the same two 16 kHz legs (left = mic = me, right = tab = them; a `--no-mic` capture gives the tab only), in a private temp folder that is removed when the call ends. The recorder's folder is still only read.

## [1.42.1] - 2026-11-16

### Fixed
- (#218) `whosaid live` splits a line where the speaker changes mid-segment: each side is re-transcribed on its own and gets its own voice (kept whole and marked `(mixed, ...)` only when that fails). A short reply at a turn boundary ("right", "exactly") is placed by its own voice and voted again once the next line is known. A far-mic or dial-in voice of an enrolled person is named instead of left as a stranger. On the eval's 5 synthetic calls, live names the right speaker for 92.0% of talk time (76.7% in 1.42.0), splits 97.3% of handoffs (69.4%) and places 68.4% of short replies (3.2%).

### Added
- (#218) `test/live_diarize_eval.py`: scores `whosaid live` speaker labels against the retroactive pass on synthetic calls (ElevenLabs voices, fake names) from recorded Whisper output, so `--fast` needs no network. `--gate --max-gap N --baseline-ref last-tag` fails when live trails retroactive by more than N points or regresses against the last release; it runs in CI on pull requests. `--realtime --device <loopback>` plays a call through a virtual audio device (BlackHole) and scores the real capture; any device that is not a known loopback is refused.

## [1.42.0] - 2026-11-16

### Added
- (#213) `whosaid decisions <meeting>` and the `whosaid_decisions` MCP tool: one ledger per call, one row per decision with every supporting turn across all visits of its topic, flagged `agreed` / `proposed` / `contested`, and topics marked "split across visits" when two visits decide different things. `--live` / `--follow` update it during a call.
- (#214) Drafts: a `said` claim kind whose evidence must be real transcript turns (`{meeting, t, quote}` or `{message_id, quote}`). Verify resolves each ref through the index, fuzzy-matches the quote, and refuses paraphrases and summary-only evidence (commitments, recaps, items). `drafts claims --ws` prints the resolved turns.
- (#215) Drafts verify checks a reply against the recipient's own recap ("I heard: A, B, C..."): it splits the points, searches each in the recipient's recent meetings, requires a claim per point, fails a disagreement with no cited turn, and `whosaid_draft_verify` returns the per-point turns.
- (#216) Workspace vocabulary (`[transcribe] vocabulary`) passed as the Whisper prompt, with mishearing corrections that keep the raw text. Short replies at a turn boundary ("exactly, right") are split out and reassigned to the closer voice or flagged `attribution_uncertain`; the flag reaches search hits, and drafts refuse a confirmed or `said` claim that cites only uncertain turns.
- (#217) `whosaid live follow --agent` (alias `--events`): utterance, `topic_revisit`, `for_me`, `decision`, `call_started` / `call_ended` and `alive` events, a resumable `--cursor-file` that emits every utterance exactly once across restarts, and `--heartbeat`.
- (#220) `whosaid live explain`: a local explainer page for the call being recorded, newest-first sections with sketches, S-T lines and asks for you, pushed over SSE behind a "load updates" button, corrections shown as before/after, final recap. MCP `whosaid_live_explain_add` / `_correct` / `_recap`. Fully local by default; LAN access is opt-in and token-gated.
- (#180) `whosaid backup`, `backup restore`, `share` and `share pull`: tiered, incremental copies of a workspace to a local path, S3-compatible or rclone target, with optional `age` encryption. Shares never include voiceprints or audio unless asked, honor `_noshare` and `_retired`, and the watcher can run backups on a `[backup] interval`.

### Changed
- (#100) `calibrate.py` judges the over-split and blend cosine rows on clusters inside the real by-ear selection window (best absorb 0.70 to 0.85), matching how the real side was measured; all-cluster rows are still printed, unjudged. The realistic roster batch now has 0 of 20 judged metrics outside tolerance.

## [1.41.4] - 2026-11-13

### Fixed
- (#219) A successful stage now keeps the thread id the stager proved it typed into (`thread_id_source: "staged"`, never over a given one), and a draft without an id reuses the one its other drafts to the same recipient agree on, so the next stage finds the chat by id even with the Teams cache off.
- (#219) With a known thread id, a draft's chat history counts an ingested folder or cached message by its recorded chat id alone, so a 1:1 and a group ingest named alike ("Name" / "Name (chat 1a2b3c)") no longer read each other's messages (a false "already sent").

## [1.41.3] - 2026-11-13

### Fixed
- (#219) A draft's chat history (`drafts stage` context, `mark-sent --check`, the sent-edit checks) was read by chat name only, so an untitled group that ingest had filed under its raw thread id or under the one member who had posted showed "0 ingested message(s)" and a sent draft to it never turned `sent`. It now also reads every ingested folder and cached message recorded with the draft's thread id.

## [1.41.2] - 2026-11-13

### Fixed
- (#219) `whosaid drafts stage` could not find an untitled group chat addressed by its members ("no chat named Ann Lee, Bo Chen (rail or search; ...)"), because every step matched one exact string: Teams shows such a group as its short title ("Ann and Bo Chen"), the Teams cache built a chat's members only from who had posted (a group where one person posted looked like the 1:1 with them), and the draft's thread id was looked up by exact name only. Now the cache also keeps each chat's full roster and Teams titles (ingest names are unchanged), a draft's recipient resolves to the one chat whose topic, title or member set it describes (any order, full or unique first names; a single name only ever to the 1:1; several candidates: no id), and the stager matches rail and search rows by those labels.
- (#219) In the Teams desktop app the stager never found a rail row by thread id: the row's tree value is a folder path ending in "|<thread id>", and it compared the whole value. It now compares the last segment.
- (#219) Every "stopping before touching the compose box" error now ends with where the stager is and where it meant to go: `[open: "<title>" (thread <id>); meant: <chat> (thread <id>)]`.

## [1.41.1] - 2026-11-12

### Fixed
- (#211) `whosaid drafts stage` with a thread id reported the window title from before the chat opened as the result's `chat` (a draft for one chat read `"chat": "Chat | <the previous chat>"`), because the open chat's id can switch before the title does. It now waits for both and reports the title of the chat it typed into, plus `thread_id`.
- (#211) The stager trusted a matching thread id even when the window title named another chat, and the id could come from outside the compose box (a page-wide fallback). With `--replace` that would have overwritten the other chat's staged text. Now a title naming a chat that is neither the draft's nor the row the id found stops it before the compose box is read or cleared; with several thread ids on the page only the compose box's own counts; and the chat is checked again right before clearing and before pasting.
- (#211) `mark-sent --check` recorded a correction seen only by its new text (Teams showing no edit time) with `edited_at` set to the message's first-sent time, before the edit was even staged. It is now the time the edit was first seen, and `edited_at_source` says which (`teams` or `seen`).

## [1.41.0] - 2026-11-11

### Added
- `whosaid drafts stage ID --edit` and `whosaid_draft_stage(edit=true)` correct a message you already sent (#209). A sent draft takes a corrected text, claims, stakeholders and docs, is verified like any draft (states `sent, edit drafting` / `sent, edit verified` / `sent, edit staged`), and the stager finds your sent message in the chat by its recorded id, opens Teams' Edit on it and replaces the text with links kept. It never saves: no Enter, no click on a save, Done or send control; you save it in Teams. Refused when the correction isn't verified or changes nothing (a link-only fix counts as a change), the message can't be found or isn't yours, or someone else posted after it (`--allow-newer` / `allow_newer=true` to edit anyway; your own later messages only warn). The stager checks the chat view for later replies too.
- Edit history on the draft: `edits[]` keeps the old and new text, the revision, `staged_at` and `edited_at`. `mark-sent --check` / `whosaid_draft_sent_check` sets `edited_at` once the chat shows the edit (Teams' edit time, or the new text on that message id) and makes it the new baseline.
- `whosaid teams sync` re-ingests a message the Teams desktop cache shows edited since it was ingested, replacing its text in place; segments carry `edited_ms` / `edited_at`, and a chat export record may carry `edited_ms`. The outbox's chat history also overlays a newer edit from the cache.
- The app's Drafts page lists a sent draft with a pending correction and stages it with **Stage edit in Teams**.
- `test/stager_dom_test.py`: the stager's edit path against a hand-written fixture DOM in jsdom (bun), no browser and no Teams.

### Fixed
- `whosaid drafts stage` with a `--mention` whose last name is one letter ("Ana B") failed with "no mention suggestion" and could leave "@Ana B" as plain text in the compose box. The stager now tries the full name, then the name without one-letter words ("@Ana"), and still picks the suggestion named exactly "Ana B" (spaces normalised). A query that finds nobody is taken back before the next one, and a mention that still fails clears the compose box and says so if it couldn't.

### Changed
- `whosaid drafts edit-sent ID` is now an alias of `stage ID --edit`: the correction must be verified first, and the message is found by its id (text match only for drafts sent before ids were recorded). `--match-file` still works for a chat that isn't ingested.
- A sent draft's pages and mentions can't change (Teams can't change them on a sent message); its text, claims, stakeholders and docs can.

## [1.40.1] - 2026-11-11

### Fixed
- `whosaid drafts stage` for a `--new-chat` draft failed with "no New chat control found (signed in?)" when the Teams desktop app was on another view (Calendar, Activity): its New message button exists only in the Chat view. The stager now clicks the app bar's Chat button first and waits for New message.

## [1.40.0] - 2026-11-11

### Added
- Drafts can carry the chat's Teams thread id, for a chat the title can't pin down (a group whose title ends in `+N`): `whosaid drafts new --thread-id 19:...@thread.v2`, `whosaid drafts thread-id ID [TID]` (no TID clears it), and `thread_id` on the MCP `whosaid_draft_new` and `whosaid_draft_write`. Without one, `drafts new` fills it from the Teams desktop cache when exactly one cached chat has the recipient's name (`thread_id_source: "teams cache"`); a `--new-chat` draft gets none. Joining an open draft with a different given thread id is refused.

## [1.39.3] - 2026-11-11

### Fixed
- Attachments in the Teams desktop app, again: a restage failed with "Teams showed the attachment chip for <page>, then removed it again" while the upload had landed. When the chat files folder in OneDrive already holds a file with that name, Teams renames the upload (`page.html` becomes `page 3.html`) and the chip shows the new name, which the exact-name check read as the chip being dropped. A chip now counts for a file when it shows the name or the name with a number before the extension, each chip for one file only, and the chip count has to hold for the whole ~3s check.

## [1.39.2] - 2026-11-10

### Fixed
- Attachments in the Teams desktop app: the app is sandboxed and can't read a page handed to it over DevTools from outside its container, so it showed the chip and dropped it (the web app reads any path). In app mode the stager now uploads a same-named copy from `~/Library/Containers/com.microsoft.teams2/Data/tmp/whosaid-stage/` (`WHOSAID_TEAMS_STAGE_DIR` overrides it); copies older than an hour are pruned on the next run.
- Chat check: the stager is given the chat's Teams thread id (the draft's `thread_id`, else the one chat the Teams desktop cache names like the recipient) and requires the open chat to carry it (`data-track-thread-id` on the compose box's Send button). The sidebar row and search hit are found by that id too. Without an id the title must name exactly the chat, and a title like `Ann Lee, Bo Chen +1` (more members than listed) is another chat.

## [1.39.1] - 2026-11-10

### Fixed
- `drafts edit-sent` in the Teams desktop app: Edit is a button on the floating hover toolbar there, not an item in the More menu, and every message also holds a hidden 4px "More message options" button that opens nothing. The stager now hovers the message, clicks the toolbar's Edit (tied to that message by position), and falls back to the More menu elsewhere. The edit box is found inside the message list, where the app keeps it under the same ancestor as the Attach button.
- Attachments in the Teams desktop app: the app shows the file chip for a moment and then removes it when the upload doesn't land, so the stager reported `attachments: 1` for pages that were never attached. A chip now has to stay for ~3s, and otherwise the stage fails with "Teams showed the attachment chip ..., then removed it again".

## [1.39.0] - 2026-11-10

### Added
- `whosaid teams calendar --next-week` / `--this-week`, and `this-week`, `next-week`, `last-week` as `--from` (and MCP `start`) values: Monday 00:00 local through the next Monday, counted in calendar days so a DST change inside the week doesn't move the end by an hour. (#186)

### Fixed
- `whosaid_teams_calendar` (MCP): a 7-day window is snapped to the following Monday only when it starts at local midnight, so `start=now` with the default 7 days is a plain 7 x 24h window instead of running to midnight a week later.

## [1.38.2] - 2026-11-10

### Fixed
- Async MCP tools (`whosaid_draft_stage`, `whosaid_teams_launch`) returned the text `<coroutine object ...>` instead of running, even with `dry_run=true`: the wrapper that adds `workspace_source` was sync, so the SDK never awaited them. Async tools now get an async wrapper, and a test calls both through the server's `call_tool`.
- Stager search: a group chat that has dropped off the left rail is found again. Teams search lists an unnamed group (rail name `Ann and Bo Chen`) only under its members' names, so after the rail name itself the stager searches each member, full names first, and still opens only an exact rail-name match. The search box is cleared before each query (Teams keeps the last one, so a retry once searched for `<old query><name>`), and left empty when nothing matches.
- `whosaid drafts stage` prints which stager and port it uses (`stager: built-in drafts_stager.py, Teams app on port 9333`, or the `WHOSAID_DRAFTS_STAGER` override), and warns when the override is the browser-only `stage.ts` while the Teams app answers on its port. The MCP result carries the same `stager_info`.

## [1.38.1] - 2026-11-10

### Added
- `whosaid drafts unstage ID [--reason R]`: a staged draft goes back to verified (an `unstaged` history event with the reason) after its compose box was cleared by hand, so the next stage starts fresh.

### Fixed
- Stager title check in the Teams desktop app: its window title is `Chat | NAME`, with no `| Microsoft Teams`, so every app-mode stage stopped at "title is ..., not NAME" after opening the chat.

## [1.38.0] - 2026-11-10

### Added
- `whosaid teams launch [--port N] [--check] [--force] [--wait S]` and the `whosaid_teams_launch` MCP tool: start the Microsoft Teams desktop app with a DevTools port (default 9333, or `WHOSAID_TEAMS_CDP_PORT`) so the stager can drive it. Prints `{port, up, action, browser, pages}`. It refuses when another browser holds the port, and it won't quit a running Teams that's on a call (mic in use) unless you pass `--force`. `--check` only reports. (#196)
- `whosaid drafts stage` can target the Teams desktop app: with no `--cdp-port`, it tries the app port first and uses app mode when that port is Teams (`Edg/`). Otherwise it falls back to the browser on 9222. In app mode it picks the chat window (title `Chat |`, or the page with the search box) and never opens a new tab. (#196)

### Changed
- `drafts stage` port order: `--cdp-port`, then `WHOSAID_CDP_PORT`, then the Teams app port (if it answers as Teams), then 9222. An explicit port (flag or env) skips the app probe and behaves as before.

## [1.37.3] - 2026-11-10

### Changed
- Voice lint: the greeting-opener rule also flags openers the message already implies: "can you review", "could you review", "please review", "can you take a look", "could you take a look", "FYI", "quick question", "just wanted to" and "just a heads up" (any case), at the start of the message or right after a leading addressee ("Sam, FYI ...", "@Sam can you review ..."). The same phrases mid-message are fine.

## [1.37.2] - 2026-11-10

### Fixed
- Stager `--mention`: "no mention suggestion for NAME" right after the compose box was cleared (as `--replace` does). Teams often ignores the first key after a clear and opens no @ list; the stager now waits for the list and, when it stays shut, deletes the last letter and types it again (twice at most). Verified live.

### Changed
- Voice lint: a draft that opens with "heads up" (also "Heads-up:", "headsup") hits the greeting-opener rule. The whole message is the heads up.

## [1.37.1] - 2026-11-10

### Fixed
- Stager: a 1:1 draft could land in a group chat. The chat-title check was a substring match, so a group window titled "Chat | <Other Person>, <Recipient>" passed for the recipient's 1:1. The title's name or member list must now equal the target; a group's rail name ("Ann and Bo Chen") still matches its member title ("Ann Lee, Bo Chen").
- Stager `--new-chat`: "no To field in the new chat". The To input is `input[data-tid=people-picker-search]` (the old selector looked for an input inside it), and the recipient check also reads the To label ("To: Ann Lee, Bo Ray"). Verified live.
- Stager `--new-chat` with several people ("Ann Lee, Bo Ray") picks each one, for a new group chat; it used to search for the whole string as one name.

## [1.37.0] - 2026-11-10

### Added
- `whosaid_draft_stage` MCP tool: stages a verified outbox draft (id), the oldest verified one (`all`), or every verified one in order (`all` + `queue`) into its Teams chat, through the same gated `drafts stage` (outbox lock, stale/rival/already-sent refusals, `--replace` on a restage). It never sends. It runs off the server's event loop, so a stage of up to minutes doesn't block other calls. Agents can now stage a draft when asked instead of handing over a `whosaid drafts stage` command.
- `whosaid drafts stage --all --queue`: every verified draft, oldest first, each into its own chat's compose box; stops at the first stager failure.
- App: a **Drafts** page (sidebar, Outbox; the badge counts ready drafts) previews each open draft's message and attached pages and stages it with **Stage in Teams** or **Stage all ready**. You send in Teams.

### Fixed
- `drafts mark-sent --check` and the already-sent check in `stage` missed a message sent in a chat ingested as `<Name> (chat 1a2b3c)` (a second chat with the recipient's name) and reported "not in the 0 ingested message(s)". Both now read that chat too.
- Menu bar app: when its `whosaid app-state --watch` child exits, the app now drops the last snapshot and starts a new one (backoff 1s to 30s). Before, nothing restarted it and the menu bar kept showing "Recording a call" with a running timer long after the call was saved.
- Live names: one person whose first few lines started several running voices now gets their name on all of them instead of one, with the rest left as "them" (#193). The best-matching voice still takes the name first; another voice shares it only when it is at least 0.75 cosine-similar (`SIBLING`) to that voice, so a different person who merely resembles the same voiceprint stays unnamed. On a real meeting this had left 213 of 312 "them" lines belonging to one person, split across four voices that were 0.87-0.95 similar to each other while different people stayed under 0.35.

## [1.36.2] - 2026-11-09

### Changed
- CI: the prxref PR review runs on `pull_request` instead of `pull_request_target`, which had ended every run in `startup_failure` since 2026-11-09 (#192). It now reviews with Opus 5.5 (`anthropic/claude-opus-5.5` on OpenRouter) unless the `PRXREF_LLM_MODELS` repository variable overrides it.

## [1.36.1] - 2026-11-09

### Fixed
- `whosaid drafts stage` no longer stops at "compose box already holds N chars; rerun with --replace" with no way to rerun (#190). `drafts stage <id> --replace` now exists and overwrites the compose box and its old attachments. A draft merged from a staged draft (`merged_from_staged`, set by `drafts merge`) now replaces automatically, the same as `supersedes`. The stager's error names the command that works.

## [1.36.0] - 2026-11-09

### Added
- `whosaid live follow [--speaker REGEX ...] [--exclude-self] [--named-only] [--poll S] [--format text|jsonl] [--once] [--stale-seconds N]`: prints each new line of the newest live session exactly once, line-buffered for a pipe or an agent's background monitor, then `ended <session>` when the call is over (#187). The cursor is a per-line sequence number `n`, never the clock string, so whole-file rewrites, same-second lines and midnight are safe. Unnamed voices are kept and marked `? (v9, nearest: B 0.71)` unless `--named-only`, with a one-time `# v9 may be B` hint.
- MCP `whosaid_live(since=cursor, speaker=...)` returns only the turns after the cursor plus a new `cursor` (#187).
- Live lines whose segment holds a speaker change are flagged `mixed` with `change_at`. `whosaid live run --split-words` (or `WHOSAID_LIVE_SPLIT_WORDS=1`) asks Whisper for word times and splits them at the change instead. This is off by default because word times cost decode time and switch on the silence-hallucination filter.
- `whosaid drafts merge INTO FROM [FROM ...] [--text-file F] [--dry-run] [--force]` and MCP `whosaid_draft_merge` fold rival open drafts to one recipient into one (#188):
  - claims are unioned by key and it refuses on a clash
  - stakeholders are unioned by speaker
  - pages, mentions and docs are unioned
  - each FROM owner becomes a contributor
  - each FROM is dropped with `merged_into`, and INTO gets `merged_from` and must be verified again
- `whosaid drafts list` shows a `rivals` count, and the `stage` refusal over a rival draft suggests `drafts merge` (#188).

## [1.35.1] - 2026-11-08

### Fixed
- `whosaid drafts stage --mention NAME` no longer fails with "no mention suggestion" for a chat member (#183). The Teams mention picker filters only on real key events, so the stager now inserts `@` plus all but the last letter and sends the last letter as a keyDown/keyUp pair before it waits for the suggestion. A failed mention is still cleaned up with a real Backspace. Note that a self-chat offers no mention picker at all, so a mention there still fails.

## [1.35.0] - 2026-11-08

### Added
- `whosaid teams calendar [--from today|2d|ISO] [--to ISO] [--days N] [--q TEXT] [--cancelled] [--free] [--ws DIR] [--json]`: your meetings read from the Teams desktop app's local cache, offline, with no Graph permission. It merges the Outlook calendar the Teams Calendar tab embeds (`owa-offline-data-*`, in its own storage bucket) with the older `Teams:calendar` database, which goes stale once the app uses the Outlook calendar; each event carries `source` and the result lists each store's range in `sources`. Times are converted from the store's UTC; recurring meetings come one row per occurrence, filling attendees and body from the series when an occurrence lacks them; cancelled and Free events are hidden by default and counted. Each result says which weeks the cache covers and when Teams last synced. With a workspace, each event lists the recorded meeting folders made during it. `whosaid teams calendar status` shows what the cache holds.
- MCP `whosaid_teams_calendar` (read-only): the same events for a window, with `covers`, `synced_at` and `recorded`.

### Changed
- `lib/teams_cache.py`: the store copy, retry and database lookup moved into `read_dbs(reader)`, shared by the chat and calendar readers. `read_store` returns the same shape as before.

## [1.34.1] - 2026-11-06

### Fixed
- `whosaid mcp` workspace tools no longer fail with "no workspace given" when exactly one `whosaid watch` agent is installed (#181). With no `workspace` argument and no `WHOSAID_WORKSPACE`, they use that agent's workspace, and every successful response says where its workspace came from in `workspace_source` (`argument`, `WHOSAID_WORKSPACE` or `watch agent <label>`). With several agents installed the error lists them as `candidates`. `whosaid doctor` prints the resolved default MCP workspace.

## [1.34.0] - 2026-11-06

### Added
- `whosaid drafts edit-sent ID` fixes a message you already sent (#176). Write the corrected text (`drafts text`), then edit-sent finds your message in the chat (the ingested history, or `--match-file`), opens Teams' Edit on it and loads the new text. Like `stage` it never saves: no Enter, and in edit mode a click on a Done/Save control is refused. It refuses when no message of yours matches, when several do, when the text is unchanged, or when draft.md is much longer than what was sent (the edit replaces the whole message; `--allow-longer` overrides). `--dry-run` shows which message it would edit. A verified draft found sent this way is marked sent.
- `lib/voice_lint.py` scores a message draft against a JSON voice profile with plain rules and no model calls: word and paragraph limits, an opening greeting, closing phrases, ask phrases, banned words and characters. Every rule is off unless the profile sets it; the score is the number of rules hit.
- `whosaid drafts verify` runs the voice lint. With `[drafts] voice_lint = "enforce"` in the workspace's `whosaid.toml`, the shape rules (more than one paragraph, a greeting opener, an "attached page" or "Thanks!" closer) fail verify, naming the rule and the line; the length and "want me to" rules only warn. The default is `"warn"` (every hit a warning, nothing refused), so existing workspaces keep verifying; `"off"` skips it, and `[drafts.voice]` merges profile keys over the default. A per-draft override for a real exception, `verify ID --voice warn --reason R`, is kept on the draft with its reason. `whosaid drafts lint [ID|--all]` and `whosaid_drafts(action="lint")` show the result read-only; `whosaid_draft_verify` takes `voice`, `reason` and `workspace` and returns `voice_warnings`. The `whosaid_draft_write` description now says verify runs the voice lint.

### Changed
- A sent draft now takes a new text (`drafts text`, for edit-sent); every other change is still refused.

## [1.33.2] - 2026-11-06

### Fixed
- `drafts stage` brings the Teams tab to the front before opening the chat. A background tab ignored the left-rail click, so the stage stopped with "title is ..., not <chat>" (#174).
- `drafts stage --replace --only-these-attachments` no longer fails while Teams re-renders the compose area after the clear or the paste. The compose root was read once, and a momentary miss was fatal ("couldn't find the compose area ..."); it is now re-read for about 3s first. If the attachment step still fails after the paste, the error says the draft text is already in the box (#172).
- `drafts stage` finds attachment chips with the markup checked on real Teams (each chip is a `role=group` under `data-tid=file-well`), so `--only-these-attachments` and the measured `attachments` count see them.
- `drafts stage`: a left-rail click is made only once the row stops moving, and a click that opened the wrong chat is retried once. A click once landed on the next chat while the rail was still scrolling.

## [1.33.1] - 2026-11-06

### Fixed
- `drafts stage` with `--new-chat`: the built-in stager now presses Teams's "New message" control. It looked for "New chat", which Teams web no longer shows, so a new-chat draft exited 1 with "no New chat control found". The stager's selectors were checked on a signed-in Teams web tab: editor, Attach, Send, the compose area and the search box each match one element (#168).

## [1.33.0] - 2026-11-05

### Added
- `whosaid drafts stage` works with `WHOSAID_DRAFTS_STAGER` unset: a built-in stager (`lib/drafts_stager.py`) drives Teams web in a Chromium browser on the DevTools port (`WHOSAID_CDP_PORT`, default 9222). It opens the chat by exact name from the left rail or the search box (`--new-chat` starts one), pastes the draft as rich text, attaches pages, and turns `--mention` names into real @mentions at the start of the message. On a restage it clears the compose box and only the attachment chips inside it. It never sends: Enter keys and clicks on the send button are refused at one choke point, and the last output line is `{"sent": false, ...}`. It refuses to run outside `drafts stage` (no `TEAMS_OUTBOX_LOCK`) unless `--bypass-outbox` is passed, and gives up after 270s, naming the step. `WHOSAID_DRAFTS_STAGER` stays as an override for other chat apps (#168).

## [1.32.0] - 2026-11-05

### Added
- `whosaid teams live|chats|sync|cache-status`: read Teams chats live from the Teams desktop app's own local cache (Chromium IndexedDB), with no network call, no Graph permission and no browser. `sync` writes new messages into the workspace's chat-day folders (only message ids it lacks; names reuse the existing folders, `[teams.chat_names]` overrides). Decoded with the vendored MIT `ccl_chromium_reader` (`lib/vendor/`); the result is cached until Teams writes again.
- MCP `whosaid_teams_live` (read-only): the newest messages of one chat or all chats, or the chat list, from that cache.
- Watcher: `[teams] live_cache = true` syncs the cache on every pass and refreshes the index when chat messages landed (`live_cache_since`, default 14d).
- `whosaid drafts stage` and `mark-sent --check` also read the cache, so a message sent minutes ago counts before it is ingested (`WHOSAID_TEAMS_CACHE=off` turns that off).

## [1.31.0] - 2026-11-05

### Added
- `whosaid drafts` follow-ups from #165 (folded in from #166):
  - One open draft per recipient: `new` to someone with an open draft joins it as a contributor instead of making a rival; `--new` (MCP `separate=true`) makes a separate draft.
  - Revision history: every text change is kept under `revisions/` with who wrote it; `show --rev N` and `diff --from N --to M` (MCP `whosaid_drafts` `rev`, `action=diff`).
  - `stage` reads the ingested chat with the recipient, prints the last messages and skips a draft that already shows up as your message. `--mention NAME` is recorded and passed to the stager.
  - `mark-sent --check [WS]` and MCP `whosaid_draft_sent_check` mark staged drafts sent once your matching message is in the ingested chat.
  - `whosaid drafts html` writes a review page of open drafts.

## [1.30.0] - 2026-11-05

### Added
- `whosaid drafts`: an offline outbox for chat drafts that AI agents write for you (#165). Each draft is a folder in `~/.drafts/<id>/` that records the agent session that wrote it and how to resume it. `verify` checks claim verdicts, evidence, doc URLs for tech claims, stakeholders and em dashes, and stamps a content hash so later edits read as stale. `stakeholders` ranks who spoke about a topic (search rank with a 90-day recency half-life, plus git authors of the paths). `stale-check` flags drafts whose stakeholders said something new after the verify. `stage` holds a lock, refuses stale and rival drafts, and runs your `WHOSAID_DRAFTS_STAGER` command; nothing is sent. A draft owned by another live session can't be changed without `--force`.
- MCP tools for the outbox: `whosaid_draft_new`, `whosaid_draft_write`, `whosaid_draft_verify`, `whosaid_draft_close` (write) and `whosaid_drafts`, `whosaid_draft_stakeholders`, `whosaid_draft_stale` (read-only). No stage or send tool.

## [1.29.0] - 2026-11-05

### Added
- `whosaid autorecord install` and `setup` take `--env KEY=VALUE` (repeatable) and `--offline` (`HF_HUB_OFFLINE=1`), like `watch install`. Values passed with `--env` are kept on reinstall.

### Fixed
- autorecord on a network with TLS interception: `install` now copies the certificate variables (`SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `UV_SYSTEM_CERTS`, `UV_NATIVE_TLS`) from the installing shell into the LaunchAgent. Before, the plist carried only `PATH`, so the `--live` transcriber died at startup when uv could not verify PyPI (`UnknownIssuer`) (#164).
- A `--live` transcriber that dies mid-call is no longer silent. autorecord logs `live transcript failed (exit N)`, restarts it up to 3 times with backoff (5s, 15s, 45s), and `autorecord status` (and `--json`: `live_state`, `live_exit`, `live_restarts`) shows the failure. `app-state` warns while a call is being recorded. Before, status showed an active session with 0 lines (#162, #164).

## [1.28.2] - 2026-11-05

### Fixed
- Live transcript: a cached Whisper model now loads from the local cache with no network call, and a model that isn't cached is downloaded with retries. mlx_whisper asked the Hub for repo info on every load, so a dropped connection at the first chunk (`ReadError: Broken pipe`) killed `whosaid live run` and the call's live transcript stayed empty, even with the model on disk.

## [1.28.1] - 2026-11-04

### Fixed
- Teams/Outlook ingest: adding a `[teams.names]` mapping after a chat was first ingested now relabels the old messages instead of adding a second copy of each under the mapped name, and removing a mapping relabels them back. Exports without source message IDs key messages on speaker plus body, and the stored speaker is now re-resolved through the sidecar's display names and the current mapping before matching.

## [1.28.0] - 2026-11-03

### Added
- Stale action items: an open item that no meeting has mentioned for `[tracking] stale_after_days` (default 14, by meeting date, 0 turns it off) and that has no tracking event reads as stale. It's a view, never a stored status. `whosaid_items` gains `stale` per item, `stale_count`, a `stale=true|false` filter and `sort="newest"`; the app's Action items page gets a Stale tab, so a backfilled backlog no longer floods Open. The page now reads every page of items, newest first (it stopped at the oldest 500).
- Name a voice once, not once per meeting: `whosaid voices groups <ws>` groups the same unnamed voice across every meeting (average-linkage cosine of the cluster voiceprints, 0.65; clusters under 5 s left out) with how many meetings it spans, its talk time, when it was last heard and the nearest known voice as a hint. `whosaid voices name <ws> <group> <Name> [--role R]` names it everywhere: a new name saves one voiceprint (the largest member's) so later recordings are named on their own, the other meetings get transcript-only labels, a known name never changes its print, and the index is rebuilt once. MCP: `whosaid_voice_groups` and `whosaid_name_voice_group`. The app's Unnamed voices page now lists these groups (play a clip, use the hint, pick a role, name it in all its meetings), and its badge counts groups. Known gap, same as naming one meeting's card: per-meeting action items and commitments keep their SPEAKER_NN owner.

### Changed
- The menu's unknown-voices count goes by the meeting folder's date, not the file's write time, so an imported backlog no longer counts as the last 14 days.

## [1.27.1] - 2026-11-03

### Fixed
- App: Action items showed 0 on a real workspace. Replies over one pipe read (a 500-item page is about 600 KB) were reassembled out of order and dropped; the MCP client now joins chunks in order. A failed load now shows its error instead of an empty list.

## [1.27.0] - 2026-11-03

### Added
- Live names: the live transcript names the people on the other side of the call while it runs. Each line from the meeting app is matched (TitaNet, the same model as diarization) into running voices, and each voice is named from the speaker registry, one voice per name; a name learned later moves back onto that voice's earlier lines. The transcript, summary bullets, next steps, the AI prompt, `whosaid live show` and the MCP live tools show the name (and the app shows its role tag); unknown voices stay "them", and your mic stays "me". It's a live guess: the ingest after the call still decides the names. Measured on four recorded calls: lines from voices the ingest named came out about 98% right. Needs sherpa-onnx in the live env (now pinned in `whosaid live run`); `WHOSAID_LIVE_NAMES=0` turns it off.
- App: hide any of the Live now lanes (Transcript, Topics, Wordgraph, Summaries, Next steps) from the lanes button next to the full-window switch, or View > Live Lanes. The choice is remembered; the last visible lane can't be hidden, and with the wordgraph hidden the other lanes stretch to fill the window.

## [1.26.1] - 2026-11-02

### Fixed
- Live AI: a call's final pass (the recap over the whole call) now runs. The app stopped the follower the moment the call ended, before its last pass, so the sidecar kept `final: false` and the recap missed the last minutes. `whosaid live insights build --ws WS` now makes that pass for an ended session (a no-op without `[live] ai = "claude"` or once it ran), and the app runs it after stopping the follower and when it refreshes a finished session's insights. One pass at a time per session: the follower and `build --ws` share a lock (`<start>.ai.lock`), so they never both call Claude.

## [1.26.0] - 2026-11-02

### Added
- `app/ax-dump.sh <pid> [--text]`: prints a running app's accessibility tree (what VoiceOver reads), so a check can read the UI as text. `AX=1 app/selftest.sh` (and `app/live-shot.sh`) saves it next to each screenshot as `<png>.ax.txt`. Needs the Accessibility grant for the terminal. `app/live-shot.sh` also brings along a `<stem>.ai.json` next to the session.

### Fixed
- Diarization pins `sherpa-onnx==1.13.8` (`SHERPA_SPEC`, overridable with `WHOSAID_SHERPA_SPEC`) in `whosaid`, `bootstrap.sh`, `test/e2e.sh` and `pyproject.toml`. Unpinned, uv picked sherpa-onnx 2.0.1's source upload while its wheels were still inside a uv `exclude-newer` cooldown; the build needs cmake, so every ingest kept its transcript but lost its speakers. 2.0.1 gives byte-identical RTTM on a 34-minute call and a Voice Memo, so the pin changes no output. `test/sherpa_pin_test.py` keeps every call site on the same pin.

## [1.25.0] - 2026-10-30

### Added
- Opt-in AI layer for live insights (CLOUD): with `[live] ai = "claude"` in the workspace, the live follower asks Claude every 3 minutes of talk (at most 40 calls, 90 s and 1500 output tokens each) for topic labels, a short recap and next steps, and the Live page shows them ("So far (AI)"). Off by default and separate from `[summarizer]`. Answers live in `<start>.ai.json`; local labels are kept as `localLabel`; a restart or a failed call waits for new talk instead of calling again, and 3 failures in a row stop the calls for that session.
- `ClaudeCLI(max_tokens=...)` caps output tokens through `CLAUDE_CODE_MAX_OUTPUT_TOKENS`.
- `test/live_quality.py --judge`: Claude (`claude -p`, Sonnet) grades every topic label 1-5 from the topic's own lines and suggests a better one; about 4k tokens per call graded. `ClaudeCLI.tokens` counts the tokens of its calls.

### Changed
- Live topic labels read as topics. A label is now the topic's best phrase or term weighted by how much it reads as a thing: "the build" and capitalized product names ("PR", kept in the transcript's own spelling) score up; verbs, -ly hedges, abstractions ("ability", "Monday") and people (the local speaker registry, or "thanks Zoe") score down. On a 22-call sample a Claude judge rated 22% of labels good (4-5 of 5), up from 17%, and none are names now.

## [1.24.4] - 2026-10-30

### Fixed
- The app no longer loses Full Disk Access (and asks for Desktop access again) after every update. Builds were signed ad hoc, so macOS saw each one as a new app. `whosaid app build` now signs with a local "whosaid local signing" certificate when the login keychain has it, so the grant survives updates; `WHOSAID_SIGN_IDENTITY` overrides it.
- `app/live-shot.sh` runs the app against an empty throwaway workspace, so a screenshot run never reads ~/Desktop.

### Added
- `whosaid app sign-setup`: once per Mac, makes that certificate in the login keychain. `whosaid autorecord setup` lists it next to `whosaid app install`.

## [1.24.3] - 2026-10-30

### Fixed
- Live summaries are whole sentences: one speaker's lines are joined before sentences are picked, leading filler ("So yeah, ...") is dropped, and fragments, run-ons and sentences that stop mid-thought are passed over when a whole one exists.
- Live next steps get the same cleanup, and a short promise inside an unpunctuated run of lines ("i'll just share the link") is still found.
- Topic labels: no more pairs of words that were never said together ("Mind · Pager"), no possessives ("Zoe'S"), and more filler words kept out of labels. This also tidies the Topics library.

### Added
- `test/live_quality.py` scores labels, summaries and next steps over live sessions and a sample of workspace meetings, so a change can be measured before and after.
- `app/live-shot.sh` screenshots the Live now page for a copied session, built by the checkout's own code; `app/selftest.sh` now starts its own copy of the app (`open -n`) instead of reusing one that is already running.

## [1.24.2] - 2026-10-30

### Added
- The macOS app has an icon: two speech bubbles (yellow for me, blue for them) with a waveform, so Cmd+Tab and the Dock stop showing the blank placeholder. `app/Icon/make-icon.sh` redraws `AppIcon.icns` from `app/Icon/draw-icon.swift`.

## [1.24.1] - 2026-10-30

### Fixed

- A finished live session reopened in the app no longer shows insights from an older
  whosaid: `.insights.json` now records the release that built it (`builder`), and the
  app runs `whosaid live insights build --if-stale`, which rebuilds when the file is
  missing, older than the transcript, or from another release, and leaves it alone
  otherwise.

## [1.24.0] - 2026-10-30

### Added

- MCP `whosaid_live_insights`: the call in progress as topics (label, share, terms,
  first/last clock), rolling summaries and agreed or suggested next steps, built
  fresh from the newest live transcript.
- MCP `whosaid_live_ask`: the live transcript lines that best match a question,
  with clock and me/them, optionally within the last N minutes. No model call.

## [1.23.3] - 2026-10-30

### Changed

- whosaid.app shows in the Dock and ⌘Tab while one of its windows (library, Live
  panel, Settings) is open or minimized, and goes back to menu bar only when the
  last one closes. A window buried behind other apps is one ⌘Tab away.

## [1.23.2] - 2026-10-30

### Fixed

- `whosaid live`: the "me" lane no longer fills with made-up lines ("you",
  "the", one phrase looped dozens of times). Only your speech islands are sent
  to Whisper, not 20 s of mostly masked silence; a chunk with under 0.8 s of
  your voice is skipped; segments Whisper itself rates as guesses (average
  log-prob under -1.0, compression ratio over 2.4), known silence phrases and
  repeats of a recent line are dropped.
- `live insights`: a next step needs an action, so "that's what I'll say" or
  "let's do this" no longer count as agreed; sentences cut off mid-thought and
  duplicates are left out. Filler words (guys, whoa, soon, forgot, ...) no
  longer name topics, and a topic without a repeated phrase is named by its
  two strongest terms.
- App wordgraph lane: shows the top 6 topics, lays islands out to the lane's
  shape (a narrow lane gets one column, not a tiny grid) and refits when new
  nodes arrive, so bubbles are no longer cut off at the edge. The full-window
  wordgraph still shows everything.

## [1.23.1] - 2026-10-29

### Fixed

- `whosaid app-state` (and the app's menu bar) no longer warns while the
  watcher sits between runs. It runs on demand (WatchPaths + StartInterval), so
  loaded, not running and exit 0 is normal; only a failed last run warns.

## [1.23.0] - 2026-10-29

### Added

- `whosaid topics build [WS]`: topics across meetings into `<WS>/_topics.json`
  (the live insights clustering per meeting, merged by label or terms, stable ids,
  ranked by meetings then recency, a wordgraph per topic, no speaker names), and
  the macOS app's Topics page: the ranked list, a topic's wordgraph and the
  meetings it came up in, each opening at the transcript. The wordgraph's fit
  keeps less padding in short views.
- `whosaid autorecord install|run|setup --live`: also run `whosaid live` during
  each capture, started when the capture starts and stopped when it is saved
  (off by default; `status --json` reports it). `autorecord setup` now points at
  the macOS app. The app's Recorder page shows autorecord's state, setup, last
  saved call or error and recent log, with stop, pause and resume, and the command
  that turns the live transcript on.
- The macOS app's Live now workspace: five lanes over the newest `whosaid live`
  session (me / them transcript, topic buckets that mark a revisit, the jibbr
  balloon wordgraph, 5-minute summaries, agreed and suggested next steps), a
  full-window wordgraph, and a ⌘L floating panel with "Ask about this call". The
  wordgraph is a bundled offline page in a WKWebView that may load only its own
  files. `test/app_network_gate_test.py` checks that the app has no network API
  and the page no fetch; a Swift test checks a navigation to http is cancelled.
  `app/g7a.sh` replays a synthetic call into a throwaway folder and reports
  latency, topics, fps and CPU.
- `whosaid live insights build|follow` and `whosaid live ask`: a local engine
  for topic buckets, wordgraph nodes, summaries and next steps from a live
  transcript (`<start>.insights.json`), and questions about the call (a search,
  or Claude only with `[summarizer] engine = "claude"`).
- The macOS app's My commitments and Action items pages: the ranked worklist
  with P1 to P3 chips and why strings, every action item with its owner, an
  Open / Done / All filter, links that open the source meeting scrolled to the
  line, and suggested completions with an explicit Mark done that records the
  quote as evidence (`whosaid_set_status`). The app fixture now carries
  commitments and a later "I sent ..." chat line, so the self-test runs the
  Mark done round trip (fixture workspaces only).
- The macOS app's speaker cards: name a voice with a role from a meeting's
  Speakers tab (`whosaid_relabel`, then `whosaid index`), see the closest
  near-miss registry voice for an unnamed one, and play a short clip of it
  (`whosaid_samples`) on click only. `test/app_audio_gate_test.py` checks that
  every audio API sits in one player that only a button calls. The self-test
  names a fixture voice end to end and refuses to unless `WHOSAID_SPEAKER_DB`
  names a throwaway registry.
- The macOS app's library: Meetings and Chats lists (speakers, unnamed voices
  and action items per row), a meeting view with the transcript colored per
  speaker, a talk-time bar and Summary / Action items / Speakers tabs, ⌘K search
  across meetings with the surrounding minute, and People / Unnamed voices pages
  with each person's owned and requested items. `app/fixture.sh` now builds a
  workspace shaped like a real one (dated folders, `transcript.*` files, silent
  audio, a scraped chat, a rolled-up action-item corpus).
- The macOS app's menu bar item: one glyph per `app-state` state (idle,
  waiting, transcribing, done, warn, agent not loaded, recording with the
  elapsed time, recording with the live transcript, saving, paused) and a
  panel with Stop and save now, Pause autorecord for 1 hour / Resume, the last
  three meetings, Name N unknown voices, Search, Open whosaid and Settings. The
  SwiftBar plugin stays as the lightweight option.
- `test/app_state_fixtures.py` builds one real `app-state` snapshot per menu
  bar state from fixture logs and state files; the Swift tests read them.
- `whosaid app build|install|open|uninstall|test`: a native macOS app (SwiftUI,
  Command Line Tools only) with a menu bar item and a library window whose
  vertical sidebar holds Library, People and Recorder. It reads `whosaid mcp`
  and `whosaid app-state --watch`, shows a clear empty state with no workspace,
  an empty one or a missing one, and never records. `app/selftest.sh` and
  `app/fixture.sh` take screenshots of its own window from a made-up workspace.
- `whosaid autorecord status --json` prints one object: installed, loaded,
  running, state (waiting, recording, saving, paused, error, stopped, not-installed),
  since, elapsed, paused_until, last_saved, last_error and whether the pause and
  stop controls are available. The run loop now keeps
  `<into>/.autorecord/state.json` current; an older loop is read from its log.
- `whosaid autorecord pause [--minutes N]` / `resume` skip new calls for a while
  (the call being recorded keeps going), and `whosaid autorecord stop-now` ends
  the call being recorded and saves it while the loop keeps waiting for the
  next one. The loop polls control files and sends the capture one SIGINT.
- `whosaid record` keeps ignoring Ctrl-C after the capture ends until the
  recording is written, so a late Ctrl-C (or a stop-now) no longer kills the
  mux and leaves the audio in a temp folder.
- `whosaid live status [--json]`: the newest live session without its text.
- `whosaid tracking set-status <ws> <AI-NNN|CM-NNN> <status> --note TEXT`
  appends one curated status event (`done` is stored as `delivered`; unknown ids
  are refused), and the `whosaid_set_status` MCP tool does the same.
- `whosaid app-state [--json | --watch SECONDS]`: one read-only snapshot of
  autorecord, the watcher, the live session, the newest meeting and unnamed
  voices, with a composed `menubar.state`, for the macOS app's menu bar.

### Fixed

- `autorecord`: a Ctrl-C or stop-now that was not delivered no longer blocks
  the next one for the same capture.
- `whosaid app build` fails with a message, not a traceback, when swift cannot
  report its build folder.

## [1.22.0] - 2026-10-29

### Added

- `whosaid autorecord setup --app A | --browser --workspace WS [--owner NAME]`
  sets up unattended call recording on a new Mac in one command (#127): `whosaid
  setup --yes` (dependencies, models; `--skip-deps` skips it), `autorecord
  install`, then `watch install --into WS --source <into> --no-fda`. It stops at
  the first failed step and lists what is left to do by hand. `--owner` starts
  `WS/whosaid.toml` with `[workspace] owner` and never edits an existing one;
  `--dry-run` changes nothing.
- `whosaid live` keeps a live transcript of the call being recorded (#131). It
  follows the `record --app` / `autorecord` capture, transcribes new audio about
  every 20 s with MLX Whisper (turbo, loaded once), and writes `me:` / `them:`
  lines with times to `<into>/.live/<start>.md` and `.jsonl`. Both legs are cut
  at one shared quiet point; mic frames not clearly louder than the app (speaker
  bleed) are silenced with the post-call stereo rule; silent chunks and
  no-speech segments are skipped. It only reads the capture. `whosaid live show
  [--minutes N]` and the read-only `whosaid_live` MCP tool return the newest one.

### Fixed

- The macOS app no longer passes a `WHOSAID_*` variable set to "" on to
  whosaid (an empty `WHOSAID_SPEAKER_DB` would have made the current folder the
  voice registry), and the Unnamed voices page says so when every voice has a name.
- `whosaid autorecord run`: a stop (SIGTERM from `launchctl`, or Ctrl-C) that
  landed between starting a `record` child and registering it left that child
  waiting for calls on its own after the loop exited. The loop now interrupts it.

- `record --app --wait-for-call` retries a permission error at capture start up
  to 4 times, 2 s apart, instead of exiting at once (#129). macOS refused one
  capture the moment a call started with the grant on, and `autorecord` then
  lost the first 30 s. The log names the error domain and code; a grant that is
  really missing still exits 5.

## [1.21.0] - 2026-10-29

### Added

- `whosaid autorecord run | install | uninstall | status` records every call
  unattended (#122). `run` loops `record --app A --wait-for-call
  --until-call-ends` or `record --browser --wait-for-call` into a folder
  (default `~/Recordings`), one copy per folder, and never gives up: an app that
  is not running or a browser that is not open yet is a waiting state, a missing
  recording permission logs the fix, other failures back off to 5 minutes.
  `install` starts it at login: `--app` builds a small generic launcher app
  (`~/Applications/Whosaid Call Recorder.app`) that holds the Screen & System
  Audio Recording grant and is rebuilt only when its source changes, so a
  reconfigure keeps the grant; `--browser` needs no grant and runs from a plain
  LaunchAgent. `uninstall` saves a call in progress first.
- `record --app --wait-for-call` looks the app up again once the call starts, so
  an app that restarted during the wait (an update) does not fail the capture.
- `whosaid record --browser --wait-for-call` waits until a meeting tab (Teams
  web, Meet, Zoom web, or `--target` with `--leave-selector`) shows its in-call
  element, then records it and stops when the call ends (#121). A browser that
  is not running yet counts as waiting; Ctrl-C while waiting exits 0 with no
  file. Like `--app`, the file is named and `creation_time`-tagged for when the
  call started. It needs no Screen Recording grant, so it suits Macs without
  admin rights.

## [1.20.0] - 2026-10-29

### Added

- `whosaid record --watch-call --app A [--interval S]` streams the app's mic and speaker
  state as JSON lines (one first, then one per change), so a recorder can offer to start
  when a call begins. Given a bundle ID it needs no Screen Recording and works while the
  app is closed. It never records audio.

## [1.19.1] - 2026-10-29

### Fixed

- `whosaid record` (mic, `--app` and `--browser`) now stops cleanly on SIGTERM.
  Before, SIGTERM from a parent process killed the script and left the capture
  child running until its 3h cap, so no file was ever saved. The script now
  forwards SIGTERM to the child and finishes as it does on Ctrl-C. The `--app`
  helper also treats a second signal within 1 s as the same stop, so a parent
  that signals both the script and its process group still gets the file.

## [1.19.0] - 2026-10-29

### Added

- `whosaid record --app` can run unattended next to `whosaid watch` (#119).
  `--wait-for-call` waits until the app opens the mic, `--until-call-ends` stops
  once none of its processes (the bundle ID and its `<bundle>.*` helpers) has
  used the mic for `--idle-seconds` (default 30), and `--into DIR` saves the file
  for the watcher instead of transcribing. Detection reads Core Audio's
  per-process objects, so it needs no extra permission. For the native Microsoft
  Teams app, `--app com.microsoft.teams2` captures the call even though Teams
  plays and records through a separate helper process.
- `record --app` files carry a `creation_time` tag set to the capture start, so
  the ingested meeting folder is dated when the call began, not when it ended.
- `ingest` accepts `--me` and, when neither it nor `$WHOSAID_OWNER` is set,
  uses the workspace's `[workspace] owner`, so a watched stereo recording names
  the mic-only voice after the owner.

## [1.18.0] - 2026-10-28

### Added

- `whosaid record --browser` records a web meeting tab (Teams web, Google Meet,
  Zoom web, or any page via `--leave-selector`) over the Chrome DevTools protocol
  and stops on its own when the call ends (#118). It records inside the page, so
  it needs no Screen Recording or audio-capture permission. The file is stereo
  (left = your mic, right = the other participants) and tagged like
  `record --app`; `--no-mic` records the tab audio alone. `--into DIR` drops the
  file into a watched folder instead of transcribing. A closed tab keeps what was
  recorded. The MCP server gains `whosaid_record_browser` (start / stop / status).

## [1.17.1] - 2026-10-27

### Fixed

- Outlook scraper exports now keep their `msg_id`, so two messages with the same
  author, clock and text but different source IDs are no longer merged into one
  (#110, #117). Re-importing an export attaches the ID to an older ID-less row
  when exactly one message matches; ambiguous rows are kept for review. Image
  references and uncertain quote attribution survive the upgrade and later imports.

## [1.17.0] - 2026-10-27

### Added

- Evidence-backed status history, corrections, compound milestones, and temporal
  priority assertions in a local ledger preserved across reindexing (#107, #108,
  #111). CLI import and read views share the same reconciliation rules.
- Structured obligation kinds, attributed acceptance, pending versus accepted
  handoffs, and historical item/person/worklist filters (#109, #111).
- Stable imported-message identity, preserved provenance, conservative conversation
  aliases, and quote-aware attribution for search and recurrence scoring (#110).
- Read-only MCP priority and completion-evidence suggestion tools. Suggestions
  require review and have bounded scans and deadlines (#107, #111).

### Fixed

- **Default MCP pages stay bounded (#112).** Omitting `limit` now caps every page at 50,
  including calls with `offset`, for items, meetings, PRs, speakers and worklists.
  Explicit limits retain their requested size. Worklist replies also include
  `next_offset` when more items remain.
- Compact rows include status, kind, acceptance, and evidence availability (#112).
- Corpus, ledger, config, transcript, and diarization sidecar changes invalidate
  cached worklists and paging snapshots, including source additions and removals
  and edits that preserve file timestamps. Older caches without source
  fingerprints are marked stale.
  Historical requests cannot fall back to current cached state (#113).
- Worklist views retain delivered/partial evidence, exclude standing directives
  and inferred tasks from overdue ranking, and include accepted handoff recipients
  in all-owner queries. Summary source pointers preserve obligation origin.
- A sentence that mentions a date no longer loses its text as a quoted reply header
  ("I will send the guide on 1/2/2030 9:30 AM"). The header needs a display name of
  two or more words before the date (#110).
- Refusals with a word between "will" and "not" ("I will definitely not send it",
  "I'll surely never do that") are no longer counted as acceptance (#109).
- `snapshot_token` is never null. A failed read returns a fresh token each time, so
  pagers restart instead of mistaking it for a stable snapshot (#113).
- Items views tolerate a corpus row whose `occurrences` is a count instead of a list,
  and workspace aliases with no workspace owner no longer attach to unowned items
  (#107).

## [1.16.0] - 2026-10-25

### Added

- **`whosaid_items` pages (#112).** New `limit`, `offset` and `compact` parameters; a call
  with neither returns the first 50 items. Replies carry `total`, `omitted` and
  `next_offset`, plus `index_mtime` so a caller can detect a rebuilt index between pages
  and restart at offset 0. Items sort by numeric id (AI-1000 after AI-999). Compact rows
  hold `id`, `text`, `type`, `owner`, `status` and `occurrences`; full detail stays in
  `whosaid_item`. `whosaid_meetings`, `whosaid_prs` and `whosaid_speakers` replies also
  gain `next_offset`.
- **Cached worklist fallback (#113).** The roll-up writes `_WORKLIST-<Owner>.json` (the
  `worklist --json` payload plus the corpora's sha256 and `generated_at`) next to
  `_WORKLIST-<Owner>.md`. On a timeout, `whosaid_worklist` attaches it as `cached` with
  `stale` and `generated_at`; `use_cache=true` returns it without running the ranking.
  `workspace.py worklist` prints `phase: <name>` lines to stderr.

### Fixed

- **`whosaid_worklist` errors say what actually failed (#113).** It no longer answers every
  failure with "run whosaid roll-up ... (builds the corpora)". Errors carry a `category`:
  `missing_corpora` (checked before anything runs; the only case that recommends a
  roll-up), `timeout` (with `elapsed_s`, the `phase` the worklist was in, and a
  phase-specific hint), `exit_<code>`, `bad_json`, `no_cache`.
- **The worklist ranking loop is much faster, with byte-identical output (#113).** Synthetic
  400 commitments x 2000 action items: 19 s to 1.6 s difflib-only, 36 s to 15 s with live
  embeddings.

## [1.15.2] - 2026-10-24

### Fixed

- **`roll-up` refolds only the commitment folders that changed (#98).** A Teams delta that
  touched one `teams.speakers.txt` used to refold the whole commitments corpus (minutes of
  CPU on a few hundred folders, `already folded (skipping)` printed 0 times). Now only
  folders whose fingerprint changed, or that are new or gone, are refolded: their
  occurrences are stripped from every item (merged ones too), the fold re-reads just them,
  and items that lost or gained evidence get their cue, negation, boss priority, requester
  and speaker re-derived from what is left before hand edits are re-applied, so a strong cue
  from a removed line no longer sticks. Ids never move, new items mint from the persisted
  `next_id`, and an uncurated item left with no occurrence is dropped. On a synthetic
  300-folder workspace a one-line delta went from 24.3 s to 5.8 s with the same corpus.
  A `[commitments]` change in `whosaid.toml` (now tracked as `cues_fingerprint`), or a
  corpus written before this release, still takes the full refresh once.
- **Roll-up shows progress and logs final ids.** A long commitments fold prints
  `folded N/M commitment folder(s)` every 25 folders, an incremental run names its changed
  folders, and the full refresh prints its `+`/`=` item lines after ids are restored, so the
  log never names a provisional `CM-` id that does not exist (an item that got its old id
  back logs as kept).
- **Possible-duplicate pairs survive incremental runs.** Fold-time near misses are kept in
  `_commitments.json` (`near_misses`, per meeting), so a pair only the fold sees stays in
  the review section when other folders refold. The all-pairs review pass also skips
  pairs that cannot reach the band before running the full difflib ratio (same output).

## [1.15.1] - 2026-10-23

### Fixed

- **`whosaid record --help` (and `-h`) prints help.** It used to fall through and start a
  mic recording.
- **The `record --app` helper can no longer outlive its run.** Every exit skips the atexit
  handlers that can block with a ScreenCaptureKit connection open, startup gives up after
  20 s with no answer (`$WHOSAID_RECORD_APP_STARTUP_TIMEOUT`), stopping a dead stream waits
  at most 3 s, a signal before capture starts exits at once, and a second Ctrl-C/SIGTERM
  exits hard. A stuck helper (seen once as a `--list` that never exited) held its
  connection, and macOS then cut off every later capture from the same binary at 0.0 s
  with "application connection being interrupted".
- **Stopping runs once.** A second stop request no longer logs "stopped after ..." again or
  races another exit.
- **`--max-seconds` is exact.** The helper used to notice the limit only on its 10 s
  progress tick.

## [1.15.0] - 2026-10-21

### Added

- **Teams chat images.** The Teams chat scraper now copies inline pasted images (through a
  canvas, as PNG data URLs), and `whosaid teams ingest` saves them to
  `<folder>/teams-images/<epoch>-<n>.png` with an `[image: ...]` reference in
  `teams.speakers.txt` and an `images` list on the sidecar segment. Image-only messages are
  kept. `window.__TS_IMAGES = false` keeps the old text-only scrape.

- **`whosaid ab`: compare two settings on your own recording.** Runs the same audio twice
  (`--a "<flags>" --b "<flags>"`, plus `--env-a`/`--env-b K=V`) and writes `ab-report.md` with
  each arm's speaker count, talk shares, word agreement, the largest disagreement spans and
  name agreement. `--same-asr` reuses A's transcript for a diarization-only A/B. Each arm works on a copy
  of the voice registry, so a trial never enrolls anything. `whosaid ab --compare DIR_A DIR_B`
  diffs two finished runs. See `docs/ab-compare.md`.

- **`--fast`** transcribes with whisper large-v3-turbo (the old default).

- **Listed in the MCP registry** as `io.github.sblattj/whosaid` (`server.json`): the PyPI package
  runs as `uvx --from whosaid==<version> whosaid-mcp`. Bump `server.json`'s two versions with each
  release, then `mcp-publisher publish`.

### Changed

- **Transcription defaults to whisper large-v3** (`mlx-community/whisper-large-v3-mlx`). On the
  hard eval set turbo scored 2.4 to 4.2% WER and swung run to run (one meeting 2.6% to 17.2%);
  large-v3 held 1.4%. It is slower and the download is about 3 GB. Roll back per run with
  `--fast`, or everywhere with `WHOSAID_MODEL=mlx-community/whisper-large-v3-turbo`.
  `--accurate` still works and now equals the default. The MCP `accuracy` argument gains
  `"default"` (follows the CLI default) and `"fast"`.

### Fixed

- **A two-person recording no longer splits into 8 to 18 speakers**
  ([#104](https://github.com/sblattj/whosaid/issues/104)). When the auto count saturated at its
  cap, the plateau ladder never settled and diarization ran with k=20. It now applies a
  substantive voice count: clusters with real talk time stay, and minor clusters (under 5% of
  talk) that sound like a larger one fold into it. Stray short turns get uncounted guest labels.
  On the realistic eval meetings DER drops from 27.4% to 18.4%; meetings that never saturate
  are unchanged. Roll back with `WHOSAID_COUNT_RECOVERY=legacy`.

- **Realistic eval meetings no longer report a bogus ~72% WER.** Their turns voice fragments of
  rendered lines but were labelled with the whole line's text, so every ASR model scored the
  same wrong number. `truth.json` now carries `"text_exact": false`, and `score.py` reports no
  WER for it (or for older truth tagged `realistic`).

## [1.14.0] - 2026-10-16

### Added

- **Calibrated realistic eval meetings** ([#80](https://github.com/sblattj/whosaid/issues/80)).
  `test/diarize_eval/realistic.py` now aims turn-taking at what the diarizer outputs (overlap
  4.7% vs real 4%, gap median 0.76 s vs 0.74, 5.74 switches/min vs 5.7), fixes an overlap
  overcount, and adds remote device switches (`--device-switch`, `--enroll-switch`) so a
  speaker's voiceprint drifts like a real one. On a 4-meeting, 3.5 h roster batch calibrate.py
  misses 1 of 20 metrics (was 7 of 21); the over-split cosine is still low (0.65 vs 0.70-0.83).
  The same batch reproduces the #77 failure: v1.12.1 refuses three truth-verified splits that
  v1.13.4 names. Roster similarity is saved in `voice_sim_realistic.json`. Batches cited by
  seed before this change no longer rebuild byte for byte.

- **`runner_up_placed_alone` on placed-voice absorbs** ([#77](https://github.com/sblattj/whosaid/issues/77)).
  `registry_matches` absorb records now also carry `runner_up_placed_alone` / `_name` / `_share` /
  `_sim`: the best already-placed cluster competing on its own, with no voiceprints, so an
  enrolled voice absent from the meeting can no longer win the runner-up and hide the blend
  partner. Recorded only: names are unchanged (44 synthetic blend runs identical to v1.13.4).
  The candidate gate (placed winner sim < 0.0, share >= 0.05) fired on no row, so it did not ship.

- **Outlook mail as a source-tagged corpus.** `contrib/outlook-scraper/outlook-mail-scraper.js`
  walks the Outlook on the web message list (a folder or a search) the way the Teams scraper
  walks the chat rail and emits the same raw_by_chat shape, keyed by thread subject with the
  conversation id as `chat_id`. `whosaid outlook ingest` folds it in as one folder per thread
  per local day: `outlook.speakers.txt` plus a sidecar with `source.kind = "outlook-mail"`.
  `lib/teams_chat.py` gained a `Source` profile (`--source teams|outlook`); `[outlook.names]` /
  `[outlook.roles]` layer over the shared `[teams.*]` map, and the roll-up audit treats both
  text-only kinds alike.

- **Teams meeting transcripts (`whosaid teams ingest-transcript`).** New
  `contrib/teams-scraper/teams-transcript-scraper.js` reads the Recap page's Transcript panel.
  That panel is a virtualized Fluent UI list that mounts only about 30 rows at a time, so the
  scraper reads the list's full `items` array from its React props (no scrolling, no UI change)
  and falls back to stepping the scroller and harvesting every frame, keyed by
  `aria-posinset`, then restoring `scrollTop`. It checks the count against `aria-setsize`.
  `lib/teams_transcript.py` ingests the result into one folder per meeting, with
  offset-stamped `teams.speakers.txt` and a `teams-transcript` sidecar; re-ingest is idempotent
  on `transcript_id`. The roll-up audit treats the new kind as text-only, like `teams-chat`.
  Checked live on a 476-entry transcript (476 of 476 read, 474 turns).

- **`whosaid record --app A`: record one app's audio, plus the mic (#92).** ScreenCaptureKit
  captures only the chosen app (Zoom, a browser tab's audio, ...) with no virtual audio device,
  and the mic rides the same stream (macOS 15+), so both legs share one clock. Saved as stereo
  m4a, left = mic, right = the app, then transcribed as usual. `--no-mic` records the app alone;
  `--list-apps` lists what `--app` accepts. The Swift helper (`lib/record_app.swift`) is built on
  first use and cached by source hash. Each leg is placed by timestamp: gaps are filled with
  silence and a leg running ahead of its timestamps is trimmed, so the two can't drift apart.
  When macOS kills the capture (a display change, sleep) it restarts in place, up to 5 times;
  after that, or on a revoked permission, the audio recorded so far is kept.
- **You vs. them on `record --app` files.** The diarizer reads the two channels: the app channel
  never carries your voice, so speech heard only on the mic is yours. Mic-only runs that the mono
  diarizer merged into an app-side voice are split back out, and with `--me NAME` (or
  `$WHOSAID_OWNER`) the one mic-side cluster is named NAME and no app-side cluster can be. The
  sidecar records each cluster's side under `channels`. Untagged or mono files are unchanged.

### Changed

- **`whosaid_meetings`, `whosaid_prs` and `whosaid_speakers` page their results (#90).** A
  ~300-entry workspace made `whosaid_meetings` return ~82k characters, past the MCP client's
  tool-result limit. All three now take `limit` / `offset` and, with neither, return the first
  50 rows plus `total` / `omitted` and a paging hint (the `whosaid_worklist` pattern from #30).
  `whosaid_meetings` also sorts newest first and adds `since` / `until` (YYYY-MM-DD, inclusive),
  `query` (substring of folder or source name) and `compact` (folder, kind, created, minutes).
  On that workspace the default call drops to ~14k characters (~7k compact).

### Fixed

- **Teams chat scraper no longer harvests a stale client snapshot (#86).** A freshly opened
  Teams tab can still show the previous session's cached rail and threads, so the newest
  messages were silently missed. The scraper now waits for the rail order to stay unchanged
  for 20 s (and for the tab to be at least 30 s old) before it counts or lists chats, and after
  each thread it compares the newest harvested message with the rail row's time: a lagging
  thread is re-harvested once, and one that still lags is listed in `__ts.stale` with a
  `progress.warning`. Pill counts are taken after the readiness wait. All timings are
  `__TS_*` knobs. The README recommends a cutoff of at least the run interval plus 36 h so
  every message is covered by two delta runs (ingest dedups on epoch). The rail row's
  timestamp selector has not been checked against live Teams yet; rows without it skip the
  per-thread check.

## [1.13.4] - 2026-10-07

### Added

- **Placed-cluster runner-up on placed-voice absorb records (#77).** `runner_up_placed` /
  `runner_up_placed_name` / `runner_up_placed_share` / `runner_up_placed_sim` repeat
  `runner_up` with the clusters already named for other voices competing by their in-meeting
  centroids (the candidate's own clusters excluded), so an enrolled blend partner whose
  voiceprint misses the blend turns can still show. Recorded only: on the 26 re-run synthetic
  runs the winner was a true blend partner in 9 of 13 blend rows, but the 4 wrongly named
  blends held shares of 0.00 to 0.17 while true splits reached 0.31.

## [1.13.3] - 2026-10-07

### Added

- **Anonymous-cluster runner-up on placed-voice absorb records (#77).** `runner_up_any` /
  `runner_up_any_share` repeat `runner_up` with the meeting's other anonymous clusters also
  competing for each turn, so an unenrolled blend partner can show; `runner_up_any_sim` is the
  winning cluster's centroid similarity to the candidate. Recorded only: re-run on the 22 blend
  meetings and the earlier split runs, true splits reached a share of 1.00, because the
  anonymous winner was usually another fragment of the candidate (50 of 58 rows). Requiring the
  winner to sit far from the candidate (similarity < 0.40, share >= 0.30) caught 1 of the 3
  wrongly named blends and no split, but that rule was chosen after seeing this data.

### Fixed

- `realistic.py --blends`: the `blend<k>` tag counts the crosstalk episodes actually inserted,
  not the number asked for (an episode that would overrun the meeting end is skipped).

## [1.13.2] - 2026-10-07

### Added

- **Runner-up evidence on placed-voice absorb records (#77).** Each `absorb` record into an
  already-placed voice now carries `runner_up` / `runner_up_share` (the other known voice
  winning the most of the cluster's talk time) and `second_placed` / `second_placed_sim` (the
  next placed voice by centroid), so a blend guard can be tuned offline on real by-ear labels.
  Recorded only: on 22 synthetic blend meetings neither separated blends from real splits.
  A centroid-margin cutoff would have dropped correct names (true splits down to +0.110, one of
  92 s) and caught none of the 3 blends the current gates miss. A runner-up cutoff would have
  caught 1 of the 3, on a 0.03 gap. See docs/diarize-eval.md "Blends (v1.13.2)".
  Known: on the reporter's real replay of v1.13.1, one of 2 blends is still named (it contains
  the candidate's own voice, so the sibling margin passes it), and the sibling margin refuses a
  59 s true split.
- `test/diarize_eval/realistic.py --blends K` inserts K crosstalk episodes per meeting (two
  speakers trading short, overlapping turns), the synthetic blend case #77 asked for.
  `--blends 0` (the default) plans byte-identical meetings.

## [1.13.1] - 2026-10-07

### Fixed

- **An unenrolled speaker no longer takes the name of an enrolled speaker who sounds like them.**
  v1.13.0's talk-share gate (#77) cannot see this case: when the real speaker is not enrolled,
  every turn's best known voice is the lookalike, so the share reads near 1.0. Across the
  held-out val sets and alternate enrolled halves, v1.13.0 named 5 such strangers (9-75 s each)
  after an enrolled lookalike, and val-mixed refs-subset named-wrong time rose from 2.6% to 7.6%.
  The placed-voice absorb now also needs a sibling margin: the cluster must sit at least 0.035
  closer to the candidate's own cluster in this recording than to the candidate's voiceprint
  (`sibling_sim` on the record). A real split of one person on one channel cleared it by
  +0.042 to +0.114 on 11 of 14 true splits; all 5 strangers sat at -0.017 to +0.028. The 3 true
  splits it gives up are short cameo fragments (4-21 s), which now stay anonymous.

### Added

- `test/diarize_eval/run.py --subset-salt S` re-picks which half of each roster is enrolled in
  `refs-subset`, to harvest more unenrolled-lookalike cases from the same meetings.

## [1.13.0] - 2026-10-07

### Fixed

- **A known speaker's second cluster is no longer refused as a blend when its short turns score low (#77).**
  The placed-voice absorb gate counted turns scoring >= 0.70 individually, but per-turn TitaNet
  scores on short turns have a median near 0.5, so on 20 synthetic meetings it refused all 12
  true single-speaker splits (purity 0.00-0.30). The gate now asks whether most of the talk time
  is closest to the candidate: the seconds-weighted share of turns whose best known voice is the
  candidate and score >= 0.40 must be >= 0.60 (`talk_share`; 0.75-1.00 on those 12 splits, about
  0.5 for a half-and-half blend). Short turns are discounted by weighting, not dropped, because
  one true split (48 turns, 76 s) had no turn over 3 s. `purity` is still recorded for comparison.

### Added

- **`registry_matches` absorb records now carry the per-turn inputs behind `purity` (#77).**
  Each placed-voice absorb decision (matched or refused) gains `turns`: one entry per turn in
  time order with `start`, `end`, `score` against the candidate, the turn's `best` known voice
  and its `best_score`, so the purity gate can be tuned offline. No naming decision or
  threshold changes. Records from `relabel --auto` have no per-turn prints and so no `turns`;
  matched records carried forward by a relabel keep theirs.
- **A realistic-meeting profile for the synthetic diarization eval (#80).** `test/diarize_eval/`
  gains a channel model (a near-mic local voice plus remote voices through a codec and playback
  path, mixed to one AAC channel), a planner for 6-10 speaker, 30-120 minute meetings with real
  turn-length, overlap and switch-rate statistics, within-speaker drift, a same-accent roster
  voice pool, and `calibrate.py`, which checks a synthetic set against real-corpus statistics
  (within 20%). It reproduced the #77 refusal on synthetic audio. See `docs/diarize-eval.md`.

Meetings transcribed before this release keep their old naming; re-run
`whosaid reprocess <ws> MEETING` (or `--all`) to apply the new absorb gate.

## [1.12.1] - 2026-10-07

### Fixed

- **A nameless cluster with under 1 s of talk in total no longer counts as a speaker (#69).**
  A named speaker's very short turns ("yeah", clipped one-second turns) used to survive as
  extra `SPEAKER_NN` clusters and inflate the headcount. Their voiceprints are too noisy to
  match anyone (0.09-0.47 against the true speaker), so instead of guessing a name, such a
  cluster is now left out of `num_speakers`, the speaker cards, and the meeting's attendees.
  Its turns keep the `SPEAKER_NN` label in the transcript and RTTM, so the words stay visible
  and a hand `relabel SPEAKER_NN=Name` still works. The transcript header lists them under
  `# Uncounted`, and the sidecar records them in `uncounted`. Named clusters are always
  counted. On 32 synthetic test meetings the exact headcount went from 20 to 23 (refs) and
  20 to 22 (refs-subset), with no change in wrong names. One real guest stopped being
  counted: only 0.6 s of their 2.3 s ended up in a cluster of their own.

### Upgrading

Run `whosaid relabel <base> --auto` on an existing meeting to apply this without
re-diarizing.

## [1.12.0] - 2026-10-07

### Added

- **`whosaid relabel <base> --auto --forget NAME`** (repeatable) clears a name from the
  meeting first, then re-runs naming, so a voice wrongly named can be dropped without
  re-transcribing. The MCP `whosaid_relabel` tool takes the same `forget` list (#77).
- **`--placed-absorb-threshold`** (env `WHOSAID_PLACED_ABSORB_THRESHOLD`, default 0.70): a
  still-unnamed cluster folds into a voice that already has a cluster in this meeting at this
  lower bar, but only when more than half of its turns individually agree (the purity gate,
  recorded as `purity` in `registry_matches`). Voices not in the meeting keep
  `--absorb-threshold` (0.85). It needs per-turn voiceprints, so it applies on the chunked
  transcribe path; `relabel --auto` and `--no-chunk` fall back to 0.85 (#77).

### Fixed

- **An enrolled voice that is not in the meeting can no longer take a cluster that belongs to
  someone already named (#77).** In the registry and `--ref` passes, a claim is refused when
  the cluster scores at least as high against a voice already placed in the meeting; the
  refusal is recorded with `blocked_by` in `registry_matches`.
- **`relabel --auto` now matches against the `voices/` clips** (`enroll --from FILE`), as
  transcribe does, and drops a name it had assigned from the registry or the absorb pass
  when that voiceprint no longer exists. Names you set by hand, and names a `--ref` clip
  matched, are kept (#77).

### Upgrading

Meetings named before 1.12.0 keep their current names. To re-evaluate one with the new rules,
run `whosaid relabel <base> --auto` (add `--forget NAME` for a name you know is wrong), or
re-diarize it with `whosaid reprocess <ws> MEETING` (or `--all`) to get the purity-gated
absorb as well; `reprocess` without names or `--all` only touches meetings its detectors flag.

## [1.11.2] - 2026-10-06

### Fixed

- **A `--max-speakers` bound (or `max_speakers` in `whosaid.toml`) now caps the automatic
  speaker count instead of setting it (#75).** Before, when the primary clustering saturated
  under a bound, recovery was skipped, so every multi-person meeting came out with exactly
  the bound (e.g. 8 speakers for a 4-person call). Now, if the plateau recovery abstains, the
  substantive voice count is applied (`count_estimate.fallback.method` is
  `bounded-substantive-count`), and k stays at the bound only when that many substantive
  voices really are present. `whosaid reprocess --dry-run` flags affected meetings with a new
  `bound-pinned` finding, including sidecars written by v1.11.0 and v1.11.1, so
  `whosaid reprocess <ws>` re-diarizes them.
- **A `reprocess`/`roll-up --refold` no longer burns commitment ids (#74).** A commitments
  refresh re-mints every item before restoring old ids, and items that got no old id kept
  their high fold-time ids, so `next_id` jumped by hundreds (one 590-item corpus went from
  CM-16061 to CM-16573 for 28 new items). New items are now numbered compactly from the
  previous `next_id`, near-miss pairs follow the rename, and an item whose text changed only
  slightly after re-diarization (same meeting, similarity at least 0.85) keeps its old id.
  Ids already burned are not reclaimed.

## [1.11.1] - 2026-10-06

### Fixed

- MCP `whosaid_reprocess` now accepts `expected_speakers` and `match_threshold`, matching `whosaid reprocess --expected-speakers/--match-threshold`.

## [1.11.0] - 2026-10-06

### Added

- **`whosaid reprocess <ws>` re-diarizes older meetings without re-running ASR.** Meetings
  processed before v1.10 keep the old speaker split, and their action items and commitments
  inherit it. `reprocess` reuses each meeting's `<base>.json` (via `transcribe --reuse-asr`),
  carries `relabel --no-save` labels over to the new clusters by segment overlap, reuses the
  speaker-count flags the meeting was first diarized with unless you pass one, never re-applies
  a role for a name the registry already knows, regenerates the per-meeting action items and
  commitments (`--no-items` skips that), then folds the corpora with `roll-up --refold`. Every
  touched file is backed up to `<ws>/_reprocess-backups/<meeting>/<UTC timestamp>/` and restored
  if a step fails. On 8 synthetic meetings first processed by v1.8.2, total absolute
  speaker-count error went from 11 to 6, the two `--speakers N` meetings went from 2 found (of 5
  and of 3) to exact, ASR was skipped in 8 of 8, and a `--no-save` label, a hand-set `done`, and
  a hand retitle all survived with ids unchanged. See the README's "Upgrading to 1.11".
- **`whosaid reprocess --dry-run` is a detector for meetings an older diarizer got wrong.** It
  reads each meeting's `<base>.diarization.json` and reports `likely` (`brief-fragments`,
  `short-hinted-undercount`) or `possible` (`short-whole-file`, `ref-order`) findings, and
  changes nothing. With no `MEETING` and no `--all`, `reprocess` takes only the flagged meetings.
- **`whosaid transcribe ... --reuse-asr`** skips Whisper when `<out>/<base>.json` exists and goes
  straight to diarization. It errors if the json is missing and cannot combine with
  `--no-diarize`.
- **`whosaid roll-up --refold MEETING[=OLD_MD]`** (repeatable; implies `--action-items`, cannot
  combine with `--rebuild`) re-reads one already-folded meeting's regenerated `action-items.md`.
  Corpus ids, hand-set status, and hand titles survive while owners follow the new speaker
  labels; `OLD_MD`, the meeting's previous file, lets a hand-retitled item re-match.
- **MCP tool `whosaid_reprocess`** wraps `whosaid reprocess`; `dry_run` defaults to true.
- **The sidecar `<base>.diarization.json` records `whosaid_version`.** Sidecars from v1.11.0 on
  are current and are never flagged by the reprocess detector.

### Fixed

- **A commitments refresh no longer skips CM ids.** When a meeting's commitment sources or roles
  changed, roll-up re-folded every meeting with fresh ids and mapped them back to the stable ones,
  but left `next_id` past the throwaway ids, so each refresh burned as many ids as the corpus
  held. `next_id` now rewinds to just past the highest live id, never below its old value.

## [1.10.0] - 2026-10-06

### Added

- **Synthetic-meeting diarization eval (`test/diarize_eval/`).** It renders a pool of TTS voices
  (ElevenLabs and OpenAI; only the scripted lines in `lines.json` go to the vendors), assembles
  seeded multi-speaker meetings with exact ground truth, and runs whosaid in four modes: blind,
  `--speakers N`, all voices enrolled, and half enrolled. Each run is isolated from the real
  registry, and the scores cover headcount, DER, per-turn and short-turn accuracy, named
  right/wrong, and WER. `voice_sim.py` measures how separable the pool's voices are to whosaid's
  own embedder, and the report splits meetings with a near-identical voice pair from the rest.
  See `docs/diarize-eval.md`. Tests: `test/diarize_eval_test.py`,
  `test/diarize_count_fixtures_test.py` (real TTS-voice embeddings, counted offline).

### Fixed

- **Short fragments no longer inflate the automatic speaker count (#59).** The count estimator
  now folds each cluster made only of turns under 2 s into the nearest substantive voice when
  they score at least 0.40 cosine. A brief guest with a distinct voice is kept. The #38 fallback
  and the `--max-speakers` hint act on the folded count, and the fallback's threshold ladder
  runs only when the duration filter actually excluded turns. On 32 synthetic meetings, exact
  counts went from 9 to 17 with no hint, and from 6 to 21 with half the voices enrolled.
- **`--speakers N` and the count estimator now work on recordings under 15 minutes (#68).**
  Short audio used sherpa's whole-file clustering, which returned fewer than N speakers on 4
  of 12 meetings and never ran whosaid's estimator. It now takes the per-turn path as one
  window. `--no-chunk` keeps the old path.
- **`--ref` voices are matched best pair first, not in argument order.** A clip given earlier
  could claim a cluster that was a far better match for a later clip, so the later speaker's
  talk went out under the wrong name. #60 had already fixed this for the registry pass. On 33
  held-out synthetic meetings with every voice passed as `--ref`, the other two fixes alone
  raised wrongly named talk time from 7.9% to 19.6%. With this fix it is 4.6%.

## [1.9.0] - 2026-10-06

### Added

- **Saturated auto counts suggest `--max-speakers N` (#59).** When the automatic speaker count
  hits its cap and the duration-filtered fallback abstains, the warning now ends with
  "Try `--max-speakers N`", and the sidecar, the CLI JSON output and both MCP results
  (`whosaid_transcribe`, `whosaid_relabel`) carry `suggested_max_speakers`. N counts voices with
  at least 3 turns of 1 s or longer at the normal cut; no suggestion when the user set a max, the
  fallback fired, or N would reach the cap. Reporting only: the count itself is unchanged.
  Test: `test/max_speakers_hint_test.py`.

- **Speaker-count eval harness (#59).** `WHOSAID_DUMP_EMBEDDINGS=<dir>` saves what the count
  estimator saw (`<base>.npz`), and `test/count_eval/run_count_eval.py` replays the dumps
  against labeled headcounts (error, saturation rate, `--threshold`). The data stays local
  (`test/count_eval/data/` is gitignored). See `docs/count-eval.md`. Test: `test/count_eval_test.py`.

- **Workspace-wide speaker hints: `[diarize]` in `whosaid.toml` (#59).** `[watch]`'s
  `speakers` / `min_speakers` / `max_speakers` / `expected_speakers` only reached watcher
  ingests, so a manual `whosaid ingest` or MCP `whosaid_transcribe` into the same workspace
  still auto-counted (and saturated at 20). `[diarize]` takes the same keys and applies to
  every `ingest --into` the workspace and to MCP transcribe whose output folder is inside it.
  It is a default: any speaker flag on the command (the watcher's `[watch]` hints included)
  replaces it. A bad value makes ingest, MCP transcribe and `watch run`/`install` refuse.
  Tests: `test/workspace_speaker_args_test.py`, `test/mcp_workspace_tools_test.py`.

### Fixed

- **Teams scraper no longer skips chats hidden by a filter pill (#57).** The left-rail pills
  (Unread / Channels / Chats / Meeting chats) are sticky per client, and with "Chats" pressed
  every meeting chat was silently missing from the run. The scraper now clears any pressed pill
  before listing chats, records it on `__ts.pills`, warns in `__ts.progress.warning` when the
  chat count changes, and presses the pill again when it ends. Test:
  `test/teams_scraper_pills_test.js`.

- **MCP `whosaid_transcribe` reports a diarization failure (#56).** A diarizer crash used to
  come back as `ok: true`, `num_speakers: null` and "All speakers named." It now returns
  `ok: false`, `partial: true`, a `diarization_error` with the CLI's reason, and the plain
  transcript path. A run that left only an earlier run's speaker files on disk is caught too
  (listed in `stale_speaker_files`), so an agent never relabels last week's sidecar.
  Test: `test/mcp_workspace_tools_test.py`.

- **Roll-up dedupe no longer drops to difflib on big workspaces.** Every commitment was embedded in
  one `/api/embed` call with a 20 s timeout; around 2,000 texts that call timed out and the whole
  run silently fell back to difflib. Texts now go in batches of 128 (`EMBED_BATCH`), each with
  its own timeout; any failed batch still falls back as before. Test: `test/embed_batch_test.py`.

- **`--max-speakers` / `--min-speakers` now hold on calls under 15 minutes (#59).** Short audio
  took the whole-file path, whose clustering only takes an exact count, so a range was ignored
  with a warning (a 15 min call came back with 42 speakers under `--max-speakers 8`). A range
  now takes the chunked path whenever the audio is long enough to split; it applies to
  `[watch] max_speakers` too. Test: `test/chunk_path_test.py`.

- **A long single turn no longer kills diarization (#56).** The speaker-embedding model crashed
  (ONNX broadcast error) on a ~145 s monologue, and the worker exception dropped every speaker
  label for the meeting. Inputs longer than 30 s (`EMBED_MAX_SECONDS`) are now embedded in equal
  pieces and averaged. Test: `test/long_turn_embed_test.py`.

### Added

- **`relabel --blend` strengthens a voiceprint instead of replacing it.** A relabel used to
  overwrite the saved print with one cluster, so a print taken from a 1:1 call could match the same
  person worse in group meetings. `--blend` averages the cluster into the existing print
  (renormalized) and records `+blend:<base>` in the entry's `added` field; the role tag and the
  similarity guard are kept. Also on `transcribe --save-speaker` and as `blend` on the
  `whosaid_relabel` MCP tool. Tests: `test/local_labels_test.py`, `test/relabel_no_save_test.sh`.

### Fixed

- **Registry naming no longer depends on registry order (#60).** The first naming pass let each
  saved voice take its best free cluster in file order, so a voice listed earlier could claim a
  cluster that matched a later voice far better (0.55 vs 0.85 on a real meeting), pushing the true
  owner onto a weak leftover. Pairs are now ranked by cosine across all voices and assigned
  highest-first (same 0.50 gate, still one cluster per voice; `relabel --auto` included).
  Test: `test/registry_matches_test.py`.

## [1.8.2] - 2026-09-30

### Fixed

- **The workspace `whosaid.toml` is no longer silently ignored under Python older than 3.11**
  (#52). On a stock macOS `python3` (3.9), the launcher dropped the owner, aliases, summarizer
  model and groups. `whosaid` now resolves one interpreter: `$WHOSAID_PYTHON`, otherwise the first
  of `python3`/`python3.13`/`python3.12`/`python3.11` that is 3.11+, otherwise
  `uv python find '>=3.11'`. Every helper runs with it, and if none is found the Python-backed
  commands exit 1 with the fix. `whosaid doctor` prints the chosen interpreter.
  `lib/wsconfig.py` falls back to `tomli`, and its warning now says what is lost. The watcher's
  interpreter probe also skips Pythons older than 3.11. Tests: `test/python_resolve_test.sh`.
- **The "Possible duplicates (review)" renderers can no longer crash a roll-up** (#53). The
  reported `KeyError: 'CM-095'` was fixed at the source in 1.7.1, because `possible_duplicates`
  only emits pairs of live ids. Both `render_commitments_md` and `render_action_items_md` now
  also fall back to the other item's text, or `(text unavailable)`, instead of subscripting,
  so a stale pair can never throw away a finished fold. Regression checks in
  `test/rollup_dupes_test.py`.

### Changed

- `requires-python` is now `>=3.11` (it was `>=3.10`, but `tomllib` needs 3.11), and the 3.10
  classifier is removed.

## [1.8.1] - 2026-09-30

### Fixed

- **`whosaid teams ingest` now reads what the Teams scraper actually emits.** v1.8.0 required
  `epoch_ms`, but the scraper writes `{chat, author, ts, epoch, text}` records grouped into a
  `raw_by_chat` map, so every real export was rejected with `epoch_ms must be an integer`.
  Ingest now accepts `epoch` or `epoch_ms` (falling back to `ts`/`timestamp_iso`), the
  `raw_by_chat` map, a flat list, `{"messages": [...]}`, and NDJSON.

### Added

- `contrib/teams-scraper/teams-chat-scraper.js`, the browser scraper itself (plain page JS,
  driven over CDP or pasted into the console), with run instructions in its README.

## [1.8.0] - 2026-09-30

### Added

- **`whosaid teams ingest <export.json> --into WS [--tz ZONE] [--self NAME] [--dry-run]`**
  adds a Microsoft Teams chat export to the workspace as a source-tagged corpus (#49). It
  writes one dated folder per chat per local day, holding `teams.speakers.txt` and a
  `teams.diarization.json` sidecar with `source.kind = "teams-chat"` and each message's
  `epoch_ms`. Display names map through `[teams.names]` in `whosaid.toml`. Roles come from
  `[teams.roles]` or the voice registry, and `--self` overrides both. Re-ingesting is
  idempotent: messages are deduplicated on `epoch_ms` and merged into the existing folder.
  Tests: `test/teams_chat_test.py`.
- **A `kind` for every meeting** (`teams-chat`, `audio`, or none) in `_workspace.json`, the
  graph's `meeting` table, `whosaid graph <ws> meetings` (with a new `--kind K` filter), the
  wiki's coverage table, and the `whosaid_meetings` MCP tool (new `kind` argument).
- `contrib/teams-scraper/README.md` documents the Teams web DOM contract and the JSON hand-off
  format.

### Changed

- **Audio-less meeting folders take their `created` time from the sidecar's
  `source.creation_time`**, falling back to the folder name. It is no longer the folder name
  alone. The roll-up audit marks a Teams chat folder as text-only instead of flagging a missing
  transcript. Tests: `test/teams_manifest_test.py`.

## [1.7.1] - 2026-09-26

### Fixed

- **`whosaid roll-up` no longer crashes with `KeyError: 'CM-NNN'` after a commitment refresh.**
  When commitment sources or speaker roles change (for example after a relabel), the roll-up
  re-folds every meeting under fresh ids and then restores the stable ids. Near misses recorded
  during that fold kept the fresh ids, so rendering the "Possible duplicates (review)" section
  of `_COMMITMENTS.md` looked up an id that no longer existed. The near misses are now rewritten
  to the restored ids, and `possible_duplicates` drops any pair naming an id the corpus does not
  hold. Regression test: `test/rollup_dupes_test.py`.

## [1.7.0] - 2026-09-24

### Added

- **`whosaid doctor` reports the summarizer engine (issue #46).** Doctor now shows the
  configured `[summarizer] engine`, and for `claude` probes that the binary resolves and a
  `claude -p` call answers under the watcher's launchd-like environment. `whosaid watch install`
  names the engine in its summary and warns that transcripts go to Anthropic when it is "claude".
- **Team directives from leadership.** When leadership sets a priority, deadline, process or
  expectation for the whole team ("from now on every PR needs a linked ticket", "all of you
  finish the security training by the end of the month"), the summarizer now drafts it as the
  owner's item even when the owner is not named and never speaks. Such items get their own
  section, "Team directives from leadership (<names>)", placed before the owner's commitments.
  The roll-up type still contains "leadership", so the worklist ranks them like boss asks.
  Leadership is the `[groups]` entry named `leadership` plus every speaker the transcript
  role-tags `boss`. A team directive on a sentence that opens by naming one other participant
  ("Sam, can you ...") is that person's task and is dropped by the script, whatever the model
  says. Without leadership, the prompts and the layout are unchanged.
- **Opt-in claude engine** (`[summarizer] engine = "claude"` or `--engine claude`, issue #44).
  One isolated `claude -p` call per meeting (Opus by default, `claude_model` to change it) reads
  the whole transcript and returns the items as JSON; whosaid still decides the sections, applies
  the team-directive guards, takes each item's speaker and time from the turn holding its quote,
  flags quotes no turn holds, and appends the verified evidence. **This sends the transcript's
  text to Anthropic**, so it is never the default and `auto` never picks it; the note under the
  banner says so. The call runs with no tools, MCP servers, settings or saved session, in an
  empty temp dir, with `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`, the model-alias overrides
  and a parent Claude Code session's variables scrubbed. On failure it falls
  back to the local Ollama engine (`fallback = "ollama"`, the default, when Ollama is up) or the
  skeleton. New keys `claude_model`, `claude_timeout`, `claude_bin`, `fallback`, and the
  `WHOSAID_CLAUDE_BIN` variable. On the eval fixtures it scores F1 0.960 (precision 0.980, recall 0.941)
  in 6 calls, against 0.899 for Opus through the per-turn pipeline in 84 calls.
- A `claude-engine` eval backend and a committed `claude-engine-opus` recording, replayed by
  `test/eval_test.py` like the others.
- A `team-directives` eval fixture (owner nearly silent, two leadership speakers, 6 directives plus 1 optional)
  and a `directive` gold kind.

### Changed

- The committed eval runs (`claude-cli-opus`, `ollama-qwen3-14b`, `ollama-qwen2.5-14b`) are
  re-recorded on the #42 prompts over six fixtures: F1 0.899, 0.895 and 0.785. The
  `ollama-qwen3-14b-think` and `ollama-qwen3.8-27b` recordings were not re-recorded and are
  removed; their numbers stay in [docs/eval.md](docs/eval.md) as history.

- **`[summarizer] think`, globally or per model.** A bool applies to every model; a table is
  looked up by exact model name, then the name without its tag, then its `default` key:
  `think = { "qwen3:14b" = true, default = false }`. Drafting stats carry the resolved value.
- The eval harness takes `--think on|off`; an `on` run records as `<run>-think`.
- Three recorded eval runs for thinking models (see [docs/eval.md](docs/eval.md)):
  `qwen3:14b` with thinking off (F1 0.821, 159.8 s), the same model with thinking on (F1 0.868,
  1907.8 s), and `qwen3.8:27b` with thinking off (F1 0.844, 355.6 s).

### Fixed

- **`watch install` provisioning checks the codesign return code (issue #31).** A failing
  codesign used to be silently ignored, leaving a half-provisioned agent tree whose unsigned
  interpreter the Full Disk Access grant cannot key to. The return code is now checked, the
  captured stderr is surfaced, the half-provisioned agent tree is removed, and install aborts
  with remediation steps.
- **The Full Disk Access deep-link uses the current macOS form (issue #34).** The pane path now
  lives in one named constant,
  `x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles`,
  shared between `watch install` and the SwiftBar plugin — mirrored, with a sync comment and a
  drift-guard test so the two copies cannot drift.
- Test hygiene: `search_test.sh` scrubs `WHOSAID_WORKSPACE` from the environment of the check
  that must not inherit it, and the `commitments` / `roles` / `workspace` test scripts carry the
  executable bit again.
- A model reply bullet written without its leading `- ` (`**Title.** context "quote"`), which
  `qwen3:14b` often does, is now parsed instead of silently dropped.
- **Thinking models no longer reason before every summarizer call.** The Ollama request now
  always carries `think` (default `false`). Before this, `qwen3` and newer reasoned on each of
  the roughly 70 small calls per meeting, about 12 times slower on the eval, and a long enough
  thought could hit `num_predict` and leave no answer. Reasoning a model leaves inline in its
  reply is stripped before parsing, and a model with no thinking mode gets an actionable hint
  when `think` is on.
- The eval's claude-cli backend no longer inherits `ANTHROPIC_MODEL` /
  `ANTHROPIC_DEFAULT_*_MODEL` or a parent Claude Code session's `CLAUDECODE` / `CLAUDE_CODE_*`
  variables, which could silently remap `--model opus`; the OAuth token and provider selectors
  still pass through. It also reads the resolved model from `modelUsage`, so every cassette
  records `resolved_model` again.

### Documentation

- **The "No admin rights?" section covers the menu bar glyph (issue #32).** SwiftBar holds its
  own admin-gated Full Disk Access grant; without it the plugin degrades gracefully and only the
  🔴 REC indicator goes missing, and plain-folder (`--no-fda`) watchers never show REC
  regardless.

## [1.6.0] - 2026-09-23

### Added

- **An offline eval for the action-item summarizer** (`test/eval/`, documented in
  [docs/eval.md](docs/eval.md)). Five synthetic meetings with hand-labeled action items and
  distractor turns are drafted by the real pipeline and scored for precision, recall, F1 and
  flag rate. Runs are recorded as cassettes and replay offline with a strict score check. The
  recorded baseline is F1 0.717 for the default `qwen2.5:14b` (precision 0.603, recall 0.884)
  against 0.921 for a Claude `opus` reference run (precision 0.891, recall 0.954); most of the
  local model's false positives are asks aimed at someone other than the owner. The reference
  backend drives the Claude Code CLI on a subscription, is opt-in developer tooling that lives
  only under `test/eval/`, and refuses to read anything but the committed synthetic fixtures.
  whosaid itself still never calls a cloud model.
- `action_items.prepare()` and `draft()` take an optional keyword-only `client=`, a model client
  with a `chat(system, user, temperature)` method. With no client, lib builds its own Ollama
  client exactly as before.
- **`[watch]` speaker hints.** `speakers`, `min_speakers`, `max_speakers` and
  `expected_speakers` in a workspace's `whosaid.toml` are passed to every recording the watcher
  ingests, so a workspace that only records 1:1 calls can pin `speakers = 2` instead of relying
  on blind auto-detect. They are re-read on every pass, echoed by `install --dry-run`, and an
  invalid value makes `run` and `install` refuse, naming the key.
- `[summarizer] num_predict` (default 2048): the maximum number of tokens in one Ollama reply.

### Fixed

- **A runaway local-model generation no longer stalls the summarizer for the full timeout.**
  Ollama requests carried no token cap, so a sampled pass that fell into a repetition loop kept
  generating until the 900-second timeout and failed the whole draft. Replies are now capped by
  `[summarizer] num_predict`, and a failure in the inferred-next-steps pass keeps the drafted
  bullets and notes the skip in the draft instead of discarding them.
- **The watcher refuses a workspace that overlaps its recordings folder.** `watch install` and
  `watch run` now stop, before writing anything, when the recordings source and the meeting
  workspace are the same folder or one is inside the other, so transcripts, corpora and
  `_search.db` can no longer land among the recordings being watched.
- **Speaker-count saturation now repairs anonymous phantom clusters (GitHub issue #38).**
  Suspicious auto counts retry stable clustering cuts on substantive turns before accepting
  the cap, then assign short turns using those voices. A distinct short-only voice prevents
  that fallback; unresolved counts remain explicitly uncertain. Exact counts and bounds
  remain enforced.
  Fresh problematic auto diarization records the physical speaker-cluster counts before and after
  the anonymous-phantom check as
  `count_before_fold` / `count_after_fold`, plus `fold_note`, in its sidecar and MCP result.
  Cached auto diarization can receive the same conservative repair with
  `whosaid relabel <base> --auto --fold-unknown`; the flag requires `--auto` and does not assign
  identities to anonymous clusters.
  Original similarity evidence is retained so repeated repairs cannot gradually merge
  distinct voices through averaged centroids. Named and transcript-only labels are protected.

## [1.5.0] - 2026-09-22

### Added

- Speaker registry export/import commands for private backups and migration, with
  validation, explicit conflict handling, atomic writes, and private file permissions.
- An explicit workspace backfill for historical speaker names and roles, including
  a dry run, conflict reporting, regenerated commitments, and refreshed workspace views.

### Fixed

- Watcher setup on Macs using Apple Command Line Tools Python: plain-folder
  `--no-fda` installs reuse the interpreter, and FDA installs select a Python that
  supports a copied interpreter.
- LaunchAgent environment handling for user-local tools and managed-network
  certificate settings, including retention across reinstalls and TLS diagnostics.
- Dependency setup accepts installed tools without requiring Homebrew and checks
  for both `ffmpeg` and `ffprobe`. It can install checksum-verified user-local uv
  and build FFmpeg from a pinned, verified source release. Homebrew installations
  require a bottle and do not silently fall back to compilation.
- SwiftBar probes the configured source, recognizes active watcher processes, and
  preserves multiword launchd states. Plugin installation handles the first-run
  directory preference and reports setup failures accurately.
- Commitment roll-up detects changed source and role inputs in previously folded
  meetings while preserving curated corpus fields.

## [1.4.0] - 2026-09-21

### Added

- **`whosaid_worklist` pagination: `tier`/`limit`/`offset`/`compact` (GitHub issue #30).**
  The full ranked worklist ran ~61k chars in one observed workspace and exceeded the MCP
  tool-result token limit. `tier="P1|P2|P3"` (case-insensitive) filters the ranked list
  first, then `offset` skips, then `limit` caps (the shell's order is preserved);
  `compact=true` keeps only id, source, text, tier, score and why per item; a call with
  neither `limit` nor `offset` now returns the top 50 items (`_WORKLIST_DEFAULT_LIMIT`)
  with `total`, `omitted` and a paging `hint` instead of the whole list.

- **`whosaid watch install --no-fda`: the no-administrator flow.** The macOS Full Disk Access
  toggle is admin-gated (it demands an administrator's password; MDM-managed Macs may hide the
  pane entirely), yet folder mode never needed FDA. `--no-fda` makes that the default: with no
  `--source` and no `[watch] source` it watches `~/Recordings` (created on install, pinned in
  the plist), and it exits 1 if the resolved source still sits under `~/Library`, suggesting
  `~/Recordings` or a Dropbox folder. Non-admin installs print a notice before the FDA
  instructions (record into a plain folder and run `--no-fda` instead), the dry run warns
  non-admins, the watcher's TCC error path points them at `--no-fda`, and the no-FDA success
  path lists the three capture options: an iPhone "Record Audio -> Save File" Shortcut into a
  Dropbox folder (Dropbox because iCloud Drive lives under `~/Library`), QuickTime Player saved
  into `~/Recordings`, or drag-and-drop out of Voice Memos. See the new README
  section "No admin rights?".

- **Action-items hooks receive `WHOSAID_ROLES` (GitHub issue #27).** The external `--hook` /
  `WHOSAID_ACTION_ITEMS_HOOK` engine now runs with `WHOSAID_ROLES` in its environment (compact
  JSON `{name: role}` from the transcript's `# Role:` headers, `{}` when none), matching the
  commitments hook. A bring-your-own summarizer can tell leadership from peers without
  re-deriving roles. Additive and backward compatible: hooks that ignore the variable are
  unchanged.

- **PyPI packaging (`pyproject.toml`).** The `lib/` modules ship as the importable `whosaid`
  package (PEP 621, hatchling; wheel renames `lib/` → `whosaid/`), with a `whosaid-mcp` console
  script that runs the MCP server (`whosaid.mcp_server:main`) and the MCP registry marker
  (`io.github.sblattj/whosaid`) in the README. Runtime deps are declared (`mlx-whisper`,
  `mcp>=2,<3`, `numpy`, `sherpa-onnx`); ffmpeg/uv remain system prerequisites from
  `whosaid setup`, and the full CLI is still installed from a checkout via `whosaid install`.
  The version is single-sourced from `lib/__init__.py` (`__version__`): `pyproject.toml` reads it
  via hatch's dynamic version and `lib/mcp_server.py` imports it, so a release bumps exactly two
  places — `lib/__init__.py` and `WHOSAID_VERSION` in the `whosaid` script (`test/version_test.sh`
  fails if they disagree). `[tool.uv] managed = false` keeps `uv run` in the checkout working
  exactly as before (ephemeral `--with` environments; no project sync, no `.venv`, no lockfile).

## [1.3.0] - 2026-09-18

### Added
- **SwiftBar menu bar plugin: `whosaid watch menubar install` (GitHub issue #24).** Ships
  `contrib/swiftbar/whosaid.10s.py` (stdlib only) and symlinks it into SwiftBar's plugin
  directory (`menubar uninstall` / `menubar status` manage it; `whosaid doctor` reports it).
  The glyph tracks the watcher — 🎙 idle, 🔴 REC, ⏳ syncing, ⚙️ ingesting, ✅ done (30 min),
  ⚠️ needs a look, 🎙✗ agent not loaded — driven ONLY by the watcher's own timestamped stage
  lines (subprocess noise like the diarizer's `chunk 8/8 done:` can never match), reading the
  last ~2 MB of `.watch.log`. The dropdown shows the stage tail, agent line, store-read probes
  (SwiftBar needs its own Full Disk Access; pane link + relaunch action on failure), and opens
  the workspace, the latest dated meeting folder (greatest `YYYY-MM-DD-HHMM` name), each
  `_WORKLIST-<Owner>.md`, and `_WIKI.md`; actions follow the log, kickstart the watcher, and
  relaunch/refresh SwiftBar. macOS notifications fire once per transition. Offline tests:
  `test/menubar_test.py` (72 assertions).

- **One commitment model (GitHub issue #23).** The CM corpus (`_commitments.json`) is now the
  single id authority for commitments from BOTH sources: the roll-up folds self-owned
  action-items bullets (`- **Owner** [Requester HH:MM:SS] text`) into the same CM-NNN items as
  the spoken clauses via the existing TextMatcher — a bullet and its matching clause become one
  item with two occurrences (each carrying `source` `transcript`|`action-items`, meeting, line,
  `t_sec`, owner, requester, requester_role, text, cue, negative) and the bullet's timestamp
  back to the audio. `whosaid graph <ws> commitments [--owner X] [--source S] [--status S]
  [--json]` inspects the merged table; the worklist ranks action-items sightings of self-owned
  items with no input change.

### Changed

- **`graph build` loads the CM corpus instead of re-parsing action-items bullets (GitHub issue
  #23).** The `commitment` table in `_search.db` is now the corpus flattened — one row per
  occurrence with the CM id, source, and status — so `graph person` (one line per item with
  occurrence count and sources), `graph item`, and `_WIKI.md` cite the same rows the worklist
  ranks (`CM-001 meeting@12:01`), and the same spoken promise no longer lives twice with no
  link between the two. Legacy/old-shape corpora load defensively; a missing corpus yields an
  empty table with one log line.

- **`_COMMITMENTS.md` / `_commitments.json` corpus.** Roll-up folds each meeting's
  `commitments.json` into stable `CM-NNN` ids (never renumbered) with the same 0.82 difflib
  dedupe and 0.10 near-miss review band as action items, grouped by status then speaker,
  `**[boss]**` marking boss-requested items; hand edits in the rendered `_COMMITMENTS.md`
  reconcile back on the next run. `_workspace.json` points at the corpus via
  `commitments_corpus` and `_INDEX.md` gains a conditional one-line open/total count.
- **Ranked personal worklist (closes the gap left by GitHub issue #13).** Roll-up writes
  `_WORKLIST-<Owner>.md` whenever a commitments corpus or owner-attributed action items exist:
  the union of the owner's `CM-NNN` commitments and the `AI-NNN` action items assigned to them
  (owner matched case-insensitively, `_`/space interchangeable, plus `[workspace] aliases`;
  an action item restating a commitment folds into it as `(also AI-NNN)`), ranked
  deterministically into `## P1` / `## P2` / `## P3` with a score and a short why per line
  (`P1 · boss · due=tomorrow · 3 meetings`), resolved items under `## Done / history`. P1 =
  boss-requested, a blocking/urgency cue, a deadline cue, or 3+ meetings; P2 = 2 meetings,
  requested by anyone, or a strong cue in the latest meeting; P3 = the rest; negated
  commitments are never P1. The owner is `--owner NAME`, else the `self`-roled speaker, else
  `[workspace] owner`; `--all-owners` writes one file per participant. The file is a
  regenerated view (never reconciled); ids never renumber; the JSON corpora stay the source of
  truth. Cue lists, boss names, weights, and the embedding threshold are overridable under
  `[commitments]` in `whosaid.toml`.
- **`whosaid commitments <ws> [--owner NAME|me] [--all-owners] [--json] [-o FILE]`.** Prints
  the worklist on demand from the corpora without a roll-up (`whosaid worklist` is an alias);
  `--json` emits `{owner, generated_from, items: [{id, source, text, status, tier, score, why,
  first_seen, last_seen, occurrences, requested_by, negative}]}`.
- **Semantic dedupe.** Commitment folding, action-item folding, and the worklist union share
  one matcher: difflib at the corpus threshold OR embedding cosine at `[commitments]
  embed_threshold` (default 0.90) when Ollama answers on a loopback `[search] ollama` URL with
  `[search] embed` on (`[search] embed_model`, one batched `/api/embed` call per run). No
  Ollama, `embed = false`, a non-loopback URL, or any failure falls back to difflib only with
  one log line; `WHOSAID_EMBED_FAKE=1` swaps in a deterministic bag-of-words embedder for tests.
- **Watcher extracts commitments.** `whosaid watch` now runs `ingest --action-items
  --commitments`, so the corpus and the worklist stay current hands-free.
- **Transcript-only labels: `whosaid relabel <base> SPEAKER_04=Alice --no-save [--note TEXT]`
  (GitHub issue #19).** Renames the cluster in the sidecar and re-renders the transcript + speaker
  cards without ever writing to the registry — for the speaker the conversation makes obvious but
  whose cluster is a poor voiceprint (a 176-turn mixed cluster would have degraded Alice's enrolled
  print). The label is stored in the sidecar under `local_labels`, so it survives `relabel --auto`
  and `whosaid samples`, and each card is marked `Alice_Example  (transcript-only label; registry
  untouched)`. The `whosaid_relabel` MCP tool gains `no_save`, `force`, and `note` parameters.

### Changed

- **MCP `whosaid_worklist(workspace, owner="me")`.** A read-only tool returning the
  `whosaid commitments --json` payload, plus worklist guidance in the server instructions and
  the `whosaid://guide` resource.
- **`_commitments.json` items carry `cue`, `negative`, and `requested_by_role`** (additive;
  older corpora load with defaults) so the worklist can rank without re-reading transcripts.
  Folding adopts the first requester and the strongest cue seen for a repeated commitment.
- **`whosaid roll-up` accepts `--owner NAME|me` and `--all-owners`** to pick the worklist owner.

- **MCP server surfaces for roles and commitments.** A `roles` param on `whosaid_relabel`,
  role reporting in `whosaid_list_speakers`, a `roles` key in the `whosaid_transcribe` result,
  and roles + dev-commitments guidance in the server instructions and the `whosaid://guide`
  resource.

### Fixed

- **Commitment fragments ("I'll do that", "I'll check") no longer become items (GitHub issue
  #22).** The heuristic extractor accepted any non-empty cue clause, so a 15-meeting workspace
  carried ten CM items of four words or fewer with nothing to act on, sitting in the worklist as
  P2/P3 rows that could never dedupe against the real item. A clause now needs at least
  `[commitments] min_words` content words (default 2; the tokens left after a stoplist of
  pronouns, determiners, particles, prepositions, auxiliaries and fillers, so "I'll bump the
  version" passes and "I'll see what I can do" does not); one is enough when the item has a
  `requested_by` or names a deadline or urgency, since the request supplies the object. Clause
  hygiene runs first: a stuttered cue collapses ("I'll I'll start investigating that while I"
  becomes "I'll start investigating that"), clauses end at subordinators (`while`, `because`,
  `if`, `when`, `unless`, `until`, `which`, `whereas`, `although`, `though`) as well as
  `and/but/or/so/then`, and a dangling trailing pronoun or preposition is trimmed. Dropped
  clauses are reported like near-miss merges: a _Dropped fragments (review)_ section in each
  meeting's `commitments.md` (mirrored as `dropped` in `commitments.json`) plus a one-line
  `dropped N fragment(s)` log. Roll-up applies the same rule at fold time, so older
  `commitments.json` files never seed fragments into the corpus (skips land under _Dropped
  fragments (review)_ in `_COMMITMENTS.md` and persist as `dropped` in `_commitments.json`);
  existing `CM` items stay untouched. `whosaid ingest --min-words N` and the `commitments`
  subcommand's `--min-words N` / `--ws DIR` override the toml; `min_words = 0` disables the
  filter.

- **Worklist cues ignored negation, treated bare nouns as blocking, and never expired
  relative deadlines (GitHub issue #21).** `cue_hit` now skips a cue that has a negator within
  the three words before it in the same clause, so "send non-urgent questions to the channel",
  "not blocking", "no rush", and "isn't critical" no longer rank P1 with `blocking=urgent`
  ("not done yet, this is urgent" still does: the comma starts a new clause); the negator list
  is the new `[commitments] negators` key. The bare nouns `prod`, `production`, `release`,
  `ship`, `customer`, `customers` leave the default blocking list in favour of phrases (`prod
  issue`, `production is down`, `release blocker`, `blocking the release`, `before we ship`,
  `customer escalation`, `customer is waiting`, …); a workspace can add the nouns back through
  `[commitments] blocking_cues`. Relative deadline cues (`today`, `tomorrow`, `this week`,
  `next week`, `by friday`, `the 14th`, `sept 3`, `9/3`, ISO dates) now resolve against the
  date of the meeting the item was last seen in (`resolve_deadline`); once that date is behind
  today the why column says `overdue=YYYY-MM-DD` instead of `due=today`, the new `overdue`
  weight (default 1) replaces `deadline`, and the item is no longer P1 on the deadline alone.
  Cues with no calendar meaning (`this sprint`, `before the demo`) still never expire.
  `WHOSAID_TODAY=YYYY-MM-DD` pins today for tests and replays.

- **Silent registry replacement on relabel (GitHub issue #19).** Relabeling or `--save-speaker`-ing
  a cluster onto a name already in the registry used to overwrite that person's saved voiceprint
  without warning, even when the new cluster barely resembled it. Replacing an existing print whose
  similarity to the new cluster is below the match threshold (default 0.50) now refuses with
  `matches 'X' current print at 0.NN; replacing it. Pass --force or use --no-save.` unless `--force`
  is passed.

- **MCP `serverInfo.version` was empty (GitHub issue #14).** `whosaid mcp` now passes
  `__version__` to the SDK 2.x server so clients see `1.2.0` instead of an empty string; SDK 1.x,
  which has no such parameter, keeps working unchanged.

- **`whosaid transcribe FILE` was parsed as two input files (GitHub issue #18).** `transcribe` is
  now an explicit alias for the default action: `whosaid transcribe meeting.m4a --speakers 7`
  behaves exactly like `whosaid meeting.m4a --speakers 7`. This also fixes the misleading errors
  `--name only works with a single input` and `file not found: transcribe`. Help and README
  document the alias.

## [1.2.0] - 2026-09-17

### Added

- **Workspace search: `whosaid index` and `whosaid search` (GitHub issue #14).** `whosaid index <ws>`
  builds `<ws>/_search.db` (`lib/search.py`): an SQLite FTS5 table over every turn of every
  `*.speakers.txt` in the workspace, plus, when Ollama answers on `127.0.0.1:11434`, a
  `nomic-embed-text` embedding per turn. `whosaid search <ws> "<query>"` returns turn-level hits
  (`[meeting @ HH:MM:SS] Speaker: snippet`) in `--mode exact` (FTS5 words, phrases, `AND`/`OR`/`NOT`,
  `prefix*`), `--mode meaning` (nearest embeddings), or `--mode hybrid` (fused ranking), with
  `--speaker`, `--meeting`, `-k`, and `--json`. `--no-embed` and a missing Ollama both degrade to
  exact search with a note; nothing fails and nothing leaves the machine. The workspace argument
  falls back to `WHOSAID_WORKSPACE`, then to a current directory that holds `_workspace.json` or
  `whosaid.toml` (`lib/wsconfig.py`).
- **`whosaid context <ws> <meeting> <HH:MM:SS>` (GitHub issue #14).** The verbatim turns around a
  moment (`--before`/`--after` seconds, `--json`), so a search hit can be read in place without
  opening the transcript.
- **Entity graph and `whosaid graph` views (GitHub issues #14 and #13).** `lib/graph.py` derives
  people, meetings, action items, timestamped commitments, and PR mentions into tables in
  `_search.db` from the manifest, the action-item corpus, per-meeting `action-items.md`, and the
  transcripts. Views: `items` (`--owner`, `--requester`, `--status`, `--type`), `item AI-NNN`
  (occurrences and the commitments behind it), `person [Name]` (the per-person view issue #13
  asked for: talk share, commitments made, asks received), `prs`, `meetings`, and `speakers`,
  each with `--json`.
- **Generated wiki: `whosaid wiki` and `<ws>/_WIKI.md` (GitHub issue #14).** A rollup of people,
  meetings, open items, and PR mentions, each item citing the `[meeting @ time]` it was committed
  at. Regenerated by `whosaid index` and `whosaid wiki [--stdout] [-o FILE]`; never hand-edited.
- **Built-in local action-item summarizer, `--engine ollama` (GitHub issue #14).**
  `lib/action_items.py` drafts a meeting's `action-items.md` with a local Ollama model
  (`qwen2.5:14b` by default, `WHOSAID_SUMMARIZER_MODEL` or `[summarizer] model` to change it) and
  no hook script. Candidate turns are picked deterministically (the workspace owner's turns, turns
  naming the owner, one pass over the rest for unnamed asks), the model reads one turn at a time
  and must quote it verbatim, and every quote is verified against its turn before it is kept. The
  file carries a DRAFT banner, sections driven by `[workspace] owner` and `[groups]`, and an
  evidence block of the exact turns. `--engine auto` (the default) uses the hook when one is
  configured, else Ollama when it is up, else the skeleton; `hook` and `none` select the old
  behaviours explicitly, and `ollama` warns and writes the skeleton when Ollama is unreachable.
- **Per-workspace `whosaid.toml` (GitHub issue #14).** Optional settings next to the transcripts:
  `[workspace] owner`/`aliases`/`tz`, ordered `[groups]`, `[summarizer] engine`/`model`/`timeout`,
  `[search] ollama`/`embed_model`/`embed`, and `[watch] source`/`stable_seconds`/
  `max_wait_seconds`/`interval_seconds`, read by `lib/wsconfig.py`; `WHOSAID_WORKSPACE`,
  `WHOSAID_OWNER`, `WHOSAID_OLLAMA`, and `WHOSAID_SUMMARIZER_MODEL` override per run.
- **Hands-free ingest: `whosaid watch` (GitHub issue #14).** `lib/watch.py` is a launchd
  LaunchAgent (`WatchPaths` on the source folder plus a `StartInterval` safety net) that ingests
  every new recording in the macOS Voice Memos store, or any `--source` folder, once its mtime has
  been stable for `stable_seconds`, then runs `roll-up --action-items` and `index`. Recordings are
  copied out of the TCC-protected store into `<ws>/.watch_staging/` first, so only one dedicated,
  ad-hoc-signed interpreter (`~/.local/opt/whosaid-watch/bin/whosaid-watch`, provisioned by
  `install`, reusable with `--interpreter`) ever needs Full Disk Access; whosaid, `uv`, `ffmpeg`,
  and the models read ordinary files. `install --seed` marks an existing library as done,
  `--dry-run` prints every step, `--offline` bakes the Hugging Face offline variables into the
  agent, `status [--json]` reports the agent, `uninstall --purge` removes interpreter, state, lock,
  and staging (never the log). State: `<ws>/.watch_state.json`, `.watch.lock`, `.watch.log`.
- **Voice Memos helpers: `whosaid memos` (GitHub issue #14).** `list` and `pull [--latest|--title]`
  read a copy of the app's database and copy recordings out; `delete "<title>"` runs the Voice
  Memos "Delete Recordings" App Intent through a one-action Shortcut ("Delete Voice Memo"), which
  is what tapping Delete in the app does, so iCloud stays consistent and the memo lands in Recently
  Deleted. `shortcut-recipe` builds that Shortcut, or prints the by-hand recipe when signing is not
  available. The app's database and `.m4a` files are never modified directly.
- **MCP workspace tools and resources (GitHub issue #14).** Nine read-only tools on `whosaid mcp`:
  `whosaid_search`, `whosaid_context`, `whosaid_items`, `whosaid_item`, `whosaid_person`,
  `whosaid_meetings`, `whosaid_prs`, `whosaid_speakers`, and `whosaid_workspace_status`, each
  taking an optional `workspace` and otherwise using `WHOSAID_WORKSPACE`; resources
  `whosaid://workspace/wiki`, `whosaid://workspace/action-items`, `whosaid://workspace/index`,
  and `whosaid://workspace/meeting/{folder}/transcript` and `.../action-items`. None of them
  rebuilds the index. The README shows the `claude mcp add ... -e WHOSAID_WORKSPACE=...` and Kiro
  `mcp.json` registrations.
- **Offline tests for all of the above (GitHub issue #14).** `test/cli_test.sh` (launcher wiring,
  help paths, and an end-to-end index/search/context/graph/wiki/roll-up/doctor/ingest run on a
  synthetic two-meeting workspace), `test/search_test.sh`, `test/graph_test.py`,
  `test/action_items_test.py` (fake model), `test/watch_test.sh` (stub `whosaid`, temp source), and
  `test/mcp_workspace_tools_test.py`; none contacts Ollama or downloads a model.
- **`--expected-speakers` registry-anchored diarization (GitHub issue #1, part 4).** `whosaid <audio> --expected-speakers Alice,Bob` (comma-separated and repeatable; also on `ingest`, and as `expected_speakers` on the `whosaid_transcribe` MCP tool) anchors clustering to the enrolled voiceprints of the people you expect: each turn at cosine ≥ `--anchor-threshold` (default `0.70`, env `WHOSAID_ANCHOR_THRESHOLD`) is pinned to that person, the residual turns are clustered into new speakers as before, and a listed person who never speaks is dropped — so a recurring team with varying attendance no longer needs an exact `--speakers N` (which merges distinct people when fewer show up) or bare auto-detect (which over-segments and then leaves a major speaker unmatched). Unknown names are fatal and list the known voices. Per-anchor results land in the sidecar under `anchors` and in `registry_matches` with `pass: "anchor"`; the flag forces the chunked diarization path at any length, since anchoring needs per-turn voiceprints.
- **Temp-directory install guard (GitHub issue #10).** `whosaid install` (and `./bootstrap.sh`,
  before its multi-minute model downloads) now refuse to install from a checkout under `/tmp`,
  `/private/tmp`, `/var/tmp`, or `$TMPDIR` unless `--force` is given, since the installed symlink
  would silently dangle once the OS cleans that directory up. `whosaid doctor` now also reports a
  dangling or foreign install symlink so a "command not found" regression points at the real cause.
- **Match-threshold flag, machine-readable match confidence, source metadata (GitHub issue #1, parts 2–3).**
  `whosaid <audio> --match-threshold F` (alias `--ref-threshold`, env `WHOSAID_MATCH_THRESHOLD`) now
  passes the registry/reference match gate through from the CLI, `ingest`, `relabel` and the MCP
  tools, and its default is raised from `0.40` to `0.50` — real meeting audio produced wrong
  assertions in the 0.40–0.53 band, while genuine matches score far higher. Clusters below the
  threshold keep their `SPEAKER_NN` label. Every naming decision, near-misses included, is written
  to `<base>.diarization.json` as `registry_matches`
  (`{cluster, name, similarity, threshold, matched, pass}`), refreshed by `relabel --auto`, and the
  sidecar also gains `source` (`path`, `duration_seconds`, `creation_time`) so no separate `ffprobe`
  is needed for per-meeting timestamps.
- **`whosaid enroll --from FILE` (GitHub issue #1, part 1).** Enroll a voice from an existing
  recording instead of the mic: `--ss`/`--t`/`--to` cut a time window (seconds or `M:SS`/`H:MM:SS`),
  the same ≥15s/non-silent check runs on the extracted clip, and `--force` allows overwriting an
  existing `voices/<Name>.wav`.
- **`whosaid samples <base>` and the identity-mechanisms doc (GitHub issue #1, nice-to-haves).**
  `whosaid samples <base> [-o DIR] [--audio FILE] [--per-speaker N] [--seconds S] [--json]` exports
  one short representative WAV per speaker cluster (the longest segment, clamped to `--seconds`,
  default 8) so you can listen and confirm an identity before trusting an auto-label or enrolling —
  replacing the by-hand `ffmpeg` cut issue #1 described. Also exposed as the `whosaid_samples` MCP
  tool. A new README section, "Speaker identity: enrollment clips vs. the registry", documents how
  `WHOSAID_VOICE_REFS` enrollment clips and the speaker registry (`relabel`/`--save-speaker`) differ
  and which one names a given cluster.
- **Meeting workspaces (GitHub issue #2).** A dated, auditable home for a recurring meeting
  series (`lib/workspace.py`): every recording transcribed into a `YYYY-MM-DD-HHMM` folder,
  per-meeting action items, and one roll-up across the whole workspace — still entirely offline.
- **`whosaid ingest` — dated, idempotent batch folders.** Transcribes a batch into folders named
  from each recording's container `creation_time` (rendered in `--tz`, mtime fallback),
  idempotent by source sha256, passing through all transcribe flags.
- **Pluggable action-items hook.** `--hook CMD` (or the `WHOSAID_ACTION_ITEMS_HOOK` environment
  variable) receives the speaker-labeled transcript on stdin plus `WHOSAID_SPEAKERS` /
  `WHOSAID_TRANSCRIPT_PATH`, and its stdout becomes the meeting's `action-items.md`. With no hook
  a skeleton is written instead, so the default stays fully offline.
- **`whosaid roll-up` — coverage index with a nothing-missing audit.** `_INDEX.md` lists one row
  per meeting (created, duration, transcribed/diarized/action-items) and flags orphan directories
  and stale manifest entries, alongside a recurring-topics section.
- **Living, deduplicated action-item corpus.** With `--action-items`, `_ACTION-ITEMS.md` folds
  every meeting's items into stable `AI-001` ids (never renumbered) with `first_seen` /
  `last_seen`, occurrence lists, and open/ongoing/resolved statuses that survive re-runs.
  Incremental and append-only by default (`--rebuild` to reset); state is plain JSON
  (`_workspace.json`, `_action-items.json`) that is safe to hand-edit.
- **`whosaid version` / `--version` (GitHub issue #9).** Prints the installed version (and, from
  a git checkout, a `git describe` suffix); also exposed as the `version` field in the MCP
  `whosaid_doctor` tool's report.

### Changed

- **`whosaid ingest` gains `--engine E` and `--index` (GitHub issue #14).** `--engine
  auto|ollama|hook|none` selects the action-item summarizer and implies `--action-items`;
  `--index` runs `whosaid roll-up <ws> --action-items` and `whosaid index <ws>` after the batch, so
  freshly ingested meetings are searchable from one command. Without `--index`, ingest now ends
  with a `next:` hint naming that roll-up command.
- **`whosaid roll-up` gains `--index` (GitHub issue #14)**, rebuilding `_search.db` and `_WIKI.md`
  right after the roll-up.
- **`whosaid doctor` reports Ollama and the workspace index (GitHub issue #14).** Two new lines:
  whether Ollama answers at `WHOSAID_OLLAMA` (default `http://127.0.0.1:11434`), with the exact-only
  fallback spelled out when it does not, and, when `WHOSAID_WORKSPACE` is set, the workspace's
  index status or the `whosaid index <ws>` fix.
- **`whosaid mcp` reads `WHOSAID_WORKSPACE` (GitHub issue #14)** as the default workspace for the
  new read-only tools and the `whosaid://workspace/...` resources. The existing tools are
  unchanged.
- **`whosaid help`** has new `WORKSPACE SEARCH` and `WATCH` sections, and `-h`/`--help` on any of
  the new subcommands prints just its section.

### Fixed

- **Phantom speaker clusters on long recordings (GitHub issues #5, #6, #7, #8, #11).** Four
  related fixes so a long meeting no longer fragments into duplicate/unidentified speakers:
  - **Absorb pass.** After the registry one-best and `--ref` passes, every still-unnamed cluster
    whose centroid cosine to a known voice (registry entry or `--ref` clip) is `>=`
    `--absorb-threshold` (default `0.85`, env `WHOSAID_ABSORB_THRESHOLD`) is folded into that
    person. A person split across several clusters is named on all of them, and the speaker cards
    now render **one card per name** with the combined turns/talk time (was one card per cluster).
  - **`--ref` no longer double-names.** The `--ref` pass only considers still-unnamed clusters and
    skips any name the registry already assigned, so an enrolled voice plus a registry entry for the
    same person can't produce two cards for them.
  - **Auto speaker-count cap guard.** When farthest-first speaker-count estimation saturates at the
    cap (20), it is re-estimated with progressively lower merge thresholds until the count drops
    below the cap, instead of handing k-means a `k` of 20 that shatters real voices. The
    over-segmentation WARN also now fires when the final count equals the cap.
- **Auto speaker-count estimation (GitHub issue #5, #6 header warning, #1 min/max speakers).**
  Replaces the farthest-first count (and its cap-retry ladder) with average-linkage
  agglomerative clustering of the per-turn voiceprints, cut at cosine `0.58` (env
  `WHOSAID_COUNT_THRESHOLD`), using the nearest-neighbour-chain algorithm so it stays O(n^2):
  1000 turns estimate in **0.009 s**. The cap of 20 is now a **bound, not a target** — an
  estimate that lands on it is treated as a failed estimate rather than a result.
  - Measured on a purpose-built 17.8-minute, 6-voice, 48-turn synthetic meeting (macOS `say`,
    65-72 embedded turns): raw `say` audio is too clean to fragment, so base and new both
    return the true 6. Re-mixed with 8 per-turn channel profiles (band-limiting, room/headset
    EQ, level offsets, pink noise) the true count is still 6, base returns 6, and the new
    estimator returns **6** — an earlier cut of 0.45, calibrated from the 0.6-0.8 same-speaker
    figure quoted in the issue, returned 5 and was corrected by measurement.
  - Real per-turn TitaNet-small similarity through this pipeline is **intra-speaker ~0.90,
    inter-speaker ~0.25** (not the 0.6-0.8 the issue assumes, which is the low tail); k=6 holds
    for any cut in `[0.55, 0.61]` on the channel-varied fixture and `[0.44, 0.61]` on the clean
    one, and 0.58 is the midpoint of the intersection.
  - **`--min-speakers N` / `--max-speakers N`** (issue #1) clamp the auto estimate on
    `whosaid`, the diarizer and the `whosaid_transcribe` MCP tool; `--max-speakers` also lowers
    the cap, `--speakers N` still forces an exact count, and `min > max` is rejected. The
    whole-file (<15 min) path passes an exact count only when `min == max` and otherwise
    reports the range as unenforced, since sherpa's `FastClustering` has no notion of a range.
  - **The count warning now reaches the artifact (issue #6).** When the count is untrustworthy
    a `# WARNING: ...` line is written into `<base>.speaker-cards.txt` directly under the count
    line, and `count_warning` plus a `count_estimate` record (`method`, `threshold`, `k`,
    `raw_k`, `cap`, `min`, `max`, `saturated`) appear in `<base>.diarization.json`, in the JSON
    on stdout, and in the MCP result.
- **Registry entries computed with a different embedding model no longer mis-match** in
  `relabel --auto`: candidate voiceprints are filtered to the sidecar's own embedding model.

### Added

- **`whosaid relabel <base> --auto` — re-apply naming with no re-diarization.** Reloads the cached
  `<base>.diarization.json`, re-runs registry matching + the absorb pass, and rewrites
  `<base>.speakers.txt` / `<base>.speaker-cards.txt` (and the sidecar's names). Picks up voices you
  enrolled after the transcript was made and merges phantom splits. Accepts the meeting-workspace
  layout (`base` = `transcript`). The MCP `whosaid_relabel` tool gains an `auto` parameter.
- **`--absorb-threshold F` transcribe/relabel flag** (env `WHOSAID_ABSORB_THRESHOLD`, default
  `0.85`) controlling the absorb pass above.

## [1.1.0] — 2026-08-18

### Added

- **MCP server (`whosaid mcp`).** A stdio MCP (Model Context Protocol) server (`lib/mcp_server.py`,
  built on the official `mcp` Python SDK's `FastMCP`) exposes whosaid to AI agents. Launched via
  `whosaid mcp`, using the same ephemeral `uv run --with "mcp[cli]"` pattern as the rest of
  whosaid — no persistent install.
- **Five tools**, all prefixed `whosaid_`: `whosaid_transcribe`, `whosaid_relabel`,
  `whosaid_list_speakers` (read-only), `whosaid_doctor` (read-only), and
  `whosaid_enroll_from_file`. Every tool shells the existing `whosaid` CLI rather than
  reimplementing the pipeline, so the MCP surface and the CLI can't drift apart.
- **`whosaid://guide` resource** — an on-demand deep reference (full flag/env list, the long-audio
  parallel path, the cosine-match threshold) an agent can read without it bloating every tool's
  always-loaded description.

## [1.0.2] — 2026-08-18

Documentation-accuracy patch — no change to the transcription or diarization
pipeline. A `/cbm-atlas` architecture audit confirmed the README already matches
the code; the drift was in the design doc, now corrected.

### Documentation

- **`docs/design.md` refreshed to the current architecture.** The default
  speaker-embedding model is corrected to NeMo TitaNet-small (it had named
  3D-Speaker ERes2Net, now listed only as an opt-in `DIARIZE_EMB_NAME`
  alternative). Added the `install` and `relabel` subcommands, the persistent
  local speaker registry, `.speaker-cards.txt`, the `.diarization.json` sidecar,
  and the parallel long-audio path so the doc matches the implementation.
- **README wording tightened.** The long-audio parallel path now says it
  "recovers the same speakers" as a single-pass run rather than "the same
  result" — the whole-file and chunked paths use different clustering algorithms,
  so bit-identical output isn't guaranteed.

### Build

- `bootstrap.sh`'s disk-space check now distinguishes the ~4 GB recommended free
  space from the ~1.5 GB Whisper model download.
- The generated `/cbm-atlas` output directory (`.cbm-atlas/`) is now gitignored.

## [1.0.1] — 2026-08-17

Documentation and test-coverage patch — no change to the transcription or
diarization pipeline.

### Documentation

- **README tuned for discoverability.** An above-the-fold summary now names the
  terms people search for — speaker diarization, Whisper speech-to-text, "who
  spoke when," offline/on-device, voice-based speaker recognition — and the
  comparison section opens with a "MacWhisper / whisperX / aTrain alternative"
  framing.

### Tests

- **Expanded `test/e2e.sh` coverage.** Asserts every output format and artifact
  from a run (`.srt`, `.vtt`, `.tsv`, `.json`, `.rttm`, the speaker-cards file,
  and the `.diarization.json` sidecar); smoke-tests `whosaid doctor`'s
  embedding-model and registry report; and exercises `--no-diarize` (plain
  transcript, no `.speakers.txt`).

## [1.0.0] — 2026-08-17

First stable release. whosaid is local, speaker-attributed transcription for
Apple Silicon: it turns an audio file into a transcript where every turn is
attributed to a person — who said what — with nothing ever leaving your Mac.

### Highlights

- **Speaker-attributed transcripts.** MLX Whisper (Metal GPU) transcribes,
  sherpa-onnx diarization (CPU) finds who spoke when, and the two are merged into
  `<base>.speakers.txt` with per-turn speaker labels and timestamps.
- **Names speakers by voice.** A one-time ~45s enrollment (`whosaid enroll`)
  teaches whosaid your voice, so your turns read as your name instead of
  `SPEAKER_00`.
- **Persistent cross-meeting speaker identity.** Identify someone once with
  `whosaid relabel` and their voiceprint is saved to a private local registry
  (`~/.config/whosaid/speakers.json`), so they are auto-named in every future
  transcript — a persistence most transcription tools don't offer.
- **Tells you how many people spoke.** The distinct-speaker count is
  auto-detected and reported up front, with per-speaker turn counts and talk
  time.
- **Speaker cards.** For each speaker, `<base>.speaker-cards.txt` holds a few
  representative snippets so you can read a couple of lines and know who each
  cluster is — then name them with `whosaid relabel`.
- **Fast on long recordings.** Audio over ~15 min is diarized in parallel time
  windows and stitched back into consistent speakers by a single global
  clustering pass over every turn's voiceprint — several times faster, with the
  same result as a single-pass run.
- **No accounts, no API keys, no Hugging Face token.** Every model comes from an
  open, ungated source and is cached locally after the first download.

### Commands

- `whosaid <audio>…` — transcribe + diarize + label one or more files.
- `whosaid enroll [Name]` — record ~45s and name a voice.
- `whosaid record [--label L]` — capture from the mic, then transcribe.
- `whosaid relabel <base> SPEAKER_02=Name …` — name clusters from the speaker
  cards and persist their voiceprints (no re-transcription).
- `whosaid doctor` — read-only environment / model / registry report.
- `whosaid setup` (`./bootstrap.sh`) — dependency check + model pre-download.
- `whosaid install` — install/update the `~/.local/bin/whosaid` command symlink.

### Notes

- **The default speaker-embedding model is NeMo TitaNet-small** (English-native,
  ~2.5× faster than ERes2Net in sherpa's benchmark). Set `DIARIZE_EMB_NAME` to
  select the ERes2Net (en) or `…zh-cn…` (Mandarin) models from the same release.
- **`--chunk-seconds` is honored at any length.** Auto-chunking still only engages
  past ~15 min, but passing an explicit `--chunk-seconds` forces the parallel
  path on shorter audio too.
- **`whosaid doctor`** reports the active speaker-embedding model and the local
  registry path + voiceprint count.
- **Hallucination-hardened transcription.** whosaid calls the `mlx-whisper`
  library directly with the temperature-fallback ladder enabled,
  `condition_on_previous_text` off, and a hallucination-silence threshold — the
  configuration that avoids Whisper's repetition-collapse on long audio.
- **Output files:** `.txt`, `.srt`, `.vtt`, `.tsv`, `.json` (transcription), plus
  `.rttm`, `.speakers.txt`, `.speaker-cards.txt`, and a `.diarization.json`
  sidecar that makes `relabel` instant.
- **Privacy by construction:** audio, text, and voice embeddings never leave the
  machine; the speaker registry lives outside the repo and is never uploaded.

### Requirements

- An Apple Silicon Mac (MLX runs on the GPU via Metal); macOS.
- `ffmpeg` and `uv` (Homebrew). Python is used only through ephemeral `uv`
  environments — no persistent install is left behind.

[Unreleased]: https://github.com/sblattj/whosaid/compare/v1.9.0...HEAD
[1.9.0]: https://github.com/sblattj/whosaid/releases/tag/v1.9.0
[1.8.2]: https://github.com/sblattj/whosaid/releases/tag/v1.8.2
[1.8.1]: https://github.com/sblattj/whosaid/releases/tag/v1.8.1
[1.8.0]: https://github.com/sblattj/whosaid/releases/tag/v1.8.0
[1.7.1]: https://github.com/sblattj/whosaid/releases/tag/v1.7.1
[1.7.0]: https://github.com/sblattj/whosaid/releases/tag/v1.7.0
[1.6.0]: https://github.com/sblattj/whosaid/releases/tag/v1.6.0
[1.5.0]: https://github.com/sblattj/whosaid/releases/tag/v1.5.0
[1.4.0]: https://github.com/sblattj/whosaid/releases/tag/v1.4.0
[1.3.0]: https://github.com/sblattj/whosaid/releases/tag/v1.3.0
[1.2.0]: https://github.com/sblattj/whosaid/releases/tag/v1.2.0
[1.1.0]: https://github.com/sblattj/whosaid/releases/tag/v1.1.0
[1.0.2]: https://github.com/sblattj/whosaid/releases/tag/v1.0.2
[1.0.1]: https://github.com/sblattj/whosaid/releases/tag/v1.0.1
[1.0.0]: https://github.com/sblattj/whosaid/releases/tag/v1.0.0
