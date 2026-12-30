# whosaid

<!-- mcp-name: io.github.sblattj/whosaid -->

Local, speaker-attributed transcription for Apple Silicon — who said what, on your Mac, nothing
leaves the machine.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Platform: macOS Apple Silicon](https://img.shields.io/badge/platform-macOS%20Apple%20Silicon-lightgrey.svg)

![whosaid demo — speaker-attributed transcription on the terminal](docs/demo.gif)

**whosaid** pairs **Whisper** speech-to-text with **speaker diarization** to turn a meeting,
interview, call, or podcast recording into a transcript that says *who spoke when* — running fully
**offline and on-device** on an Apple Silicon Mac, with no cloud service, no API keys, and no Hugging
Face token. Think of it as `whisper` + speaker labels + voice-based speaker recognition, in one
command.

**Example output** (`meeting.speakers.txt`):

```text
[00:00:04] Alice: Thanks for jumping on, I know it's late for you.
[00:00:11] SPEAKER_01: No problem at all, happy to make it work.
[00:00:19] Alice: Let's start with the roadmap for next quarter.
[00:00:27] SPEAKER_01: Sounds good, I've got a few updates on that.
```

## Why whosaid

- **Meetings, interviews, calls, podcasts** — get a transcript where every turn is attributed to a
  person, not just a wall of text.
- **Privacy by construction** — audio, text, and voice embeddings never leave your Mac. The only
  cloud steps are ones you opt into: `[summarizer] engine = "claude"` sends each transcript's text
  to Anthropic to draft action items, and [cloud speech-to-text](#cloud-speech-to-text-opt-in-for-machines-that-cant-run-mlx)
  sends a personal recording's audio to Deepgram on a machine that can't run MLX. Leave them
  unset and nothing is sent.
- **Your name on your own lines** — a one-time ~45s voice enrollment teaches whosaid your voice, so
  your turns read as your name instead of `SPEAKER_00`.
- **Tells you how many people spoke** — the number of distinct speakers is auto-detected and
  reported up front, with per-speaker turn counts and talk time.
- **Speaker cards to identify who's who** — for every speaker, whosaid writes a card of that voice's
  most representative snippets, so you can read a few lines and know who was talking.
- **Remembers people you name** — identify a speaker once with `whosaid relabel`, and their
  voiceprint is saved to a private local registry so they're auto-named in every future transcript.
- **Fast on long recordings** — recordings over ~15 min are diarized in parallel windows and
  stitched back into consistent speakers by voiceprint, so an 80-minute meeting is minutes, not
  tens of minutes, recovering the same speakers as a single-pass run.
- **No accounts, no API keys, no Hugging Face token** — every model comes from an open, ungated
  source.
- **Search everything you have recorded.** `whosaid index` builds a local full-text (and,
  with Ollama, meaning) index over every transcript in a meeting workspace; `whosaid search`
  finds the turn, `whosaid context` shows the minute around it, and `whosaid graph` answers
  who committed to what, when. See [Search your meetings](#search-your-meetings).
- **Hands-free from Voice Memos.** `whosaid watch install` puts a launchd agent on the Voice
  Memos folder (or any folder): stop recording, and a few minutes later the meeting is
  transcribed, summarized, and searchable. See [Hands-free ingest](#hands-free-ingest-whosaid-watch).
- **Usable from an AI agent, too.** `whosaid mcp` exposes transcribe, relabel, doctor, the
  workspace search tools, drafts and Teams tools as MCP tools for Claude Code, Claude Desktop, Kiro,
  and other MCP clients, with the same local-only guarantee as the CLI. By default it lists only 7
  of them (about 8 KB) and reaches the rest through `whosaid_call_tool`; see
  [Tool listing](#tool-listing-whosaid_tool_profile).

## How it compares

**Looking for a MacWhisper, whisperX, or aTrain alternative?** If you want speaker-attributed
transcription that runs fully offline on Apple Silicon and can put real *names* on voices — not just
`SPEAKER_00` labels — that's the gap whosaid fills. Here's how it stacks up:

| | whosaid | whisperX | plain mlx-whisper | cloud transcription APIs |
|---|---|---|---|---|
| Speaker labels | Yes | Yes | No | Varies by provider |
| Names speakers by voice | Yes (enrollment) | No | No | No |
| Remembers speakers across meetings | Yes — persistent local voiceprint registry | No | No | No |
| Runs fully offline | Yes | Partial — needs a gated model download | Yes | No |
| Parallel diarization on long audio | Yes | No | — (no diarization) | Varies by provider |
| Needs an account / token | No | Yes — Hugging Face token for gated pyannote models | No | Yes — API key |
| Install weight | `ffmpeg` + `uv`, ephemeral environments | `torch` + `pyannote` + the full HF stack | `mlx-whisper` only | None (network client only) |

## Quickstart

```bash
git clone https://github.com/sblattj/whosaid && cd whosaid   # get the code
./bootstrap.sh                                                # check deps, download models, install ~/.local/bin/whosaid
whosaid enroll                                                # ~45s reading a printed passage — teaches whosaid your voice
whosaid path/to/meeting.m4a                                   # transcribe + diarize + label -> meeting.speakers.txt (and friends)
```

If `~/.local/bin` is not on your shell's `PATH`, add it or invoke the installed command by its
absolute path. `WHOSAID_INSTALL_DIR=/another/bin ./whosaid install` selects another install
directory. The installed command is a symlink to the checkout, so updating the checkout updates the
command without copying or duplicating the implementation.

whosaid's helper scripts need Python 3.11 or newer, because `whosaid.toml` is read with `tomllib`.
The launcher picks one interpreter: `$WHOSAID_PYTHON` if it is set, otherwise the first of `python3`,
`python3.13`, `python3.12` and `python3.11` on your `PATH` that is 3.11+, otherwise
`uv python find '>=3.11'`. It skips the stock macOS `python3` (3.9) automatically. If no interpreter
qualifies, commands that run Python stop with an error; `uv python install 3.13` fixes that.
`whosaid doctor` shows which interpreter was picked.

Homebrew is optional when `uv`, `ffmpeg`, and `ffprobe` are already installed. The launcher
and watcher search `~/.local/bin`, `~/bin`, and `~/homebrew/bin` as well as the usual system
prefixes. Setup can install a pinned, checksum-verified Apple Silicon `uv` archive into
`~/.local/bin`. Homebrew FFmpeg installation requires a bottle; a nonstandard prefix will not
silently trigger a source build.

For a Mac without Homebrew, or one where no bottle is available, use:

```bash
./bootstrap.sh --build-ffmpeg
```

This builds pinned FFmpeg source into user-local `ffmpeg` and `ffprobe` executables. It needs
Apple's Command Line Tools (`xcode-select --install` if missing), compilation time, and free
disk space, but no administrator-owned install prefix or GPG installation. The source archive
is checked with macOS `shasum` against a checksum verified from FFmpeg's signed release.
Existing usable tools are retained. Setup then warms the Python environments and downloads
the models as usual.

**The PyPI package** (`whosaid` on PyPI, what the MCP registry entry runs) is smaller than the
git install. It ships the MCP server (`whosaid-mcp`) and a `whosaid` script that runs only the
pure-Python subcommands `decisions`, `topics` and `drafts`; `whosaid --version` prints the
package version. Any other subcommand exits 2 and points here, so
`uvx --from whosaid==X whosaid ...` runs version X or fails, never another install on `PATH`
(#256). Transcribing, recording and the rest need the `git clone` + `./bootstrap.sh` install.

**On Linux** (x86_64 or aarch64, WSL 2 Ubuntu included) the PyPI package installs without the
MLX stack: `mlx-whisper` and the `parakeet` extra carry a `sys_platform == 'darwin'` marker, since
MLX runs on Apple's Metal GPU. There `whosaid-mcp` and `whosaid decisions|topics|drafts` work on
transcripts made on a Mac (search, context, meetings, people, live transcripts). Making new
transcripts is Mac only: `whosaid transcribe`, `whosaid live` capture and the MCP
`whosaid_transcribe` tool say so and exit 2 (or return `ok: false`) instead of failing on an
import (#313), unless you turn on
[cloud speech-to-text](#cloud-speech-to-text-opt-in-for-machines-that-cant-run-mlx) for personal
recordings.

### Cloud speech-to-text (opt-in, for machines that can't run MLX)

On Linux, WSL or an Intel Mac, `whosaid transcribe` can send **personal** recordings to
[Deepgram](https://deepgram.com) Nova-3 instead of running Whisper on MLX. It is off by default,
and diarization, voice matching and everything after it still run on your machine. The output
files (`.txt`, `.srt`, `.vtt`, `.tsv`, `.json`) are written by the same writer code the MLX path
uses, so the rest of whosaid can't tell them apart.

```bash
# DEEPGRAM_API_KEY set in your shell's environment (whosaid never prints it)
export WHOSAID_CLOUD_ASR=fallback          # cloud only where MLX can't run; `always`; `off` (default)
whosaid transcribe --personal memo.m4a     # --personal: this recording may leave the machine
```

Or per workspace, in `whosaid.toml`:

```toml
[transcribe]
cloud = "fallback"         # off | fallback | always
recordings = "personal"    # this workspace holds personal recordings
# cloud_work = true        # the separate switch for work recordings (off by default)
```

- **Work recordings stay local.** A recording counts as work unless it is marked personal
  (`--personal`, or `recordings = "personal"`). `--work`, and anything `whosaid record` captured
  from Teams (the app, or a Teams tab in the browser), always count as work. Work recordings go
  to the cloud only with their own switch, `WHOSAID_CLOUD_ASR_WORK=allow` (or `cloud_work = true`).
  Where MLX can run, a refused recording falls back to it; where it can't, whosaid exits 4 and says
  why. Nothing is sent before every check passes.
- **Where MLX can run, the cloud is never picked on its own.** `fallback` only kicks in where MLX
  can't run (or with `WHOSAID_LOCAL_ASR=off`, for a Mac without the memory for it). Use `always`,
  or `--cloud` on one run, to ask for it explicitly; `--local` keeps a run on the machine.
- **What leaves the machine:** only the audio, as 16 kHz mono FLAC chunks of up to 20 minutes,
  plus your `[transcribe] vocabulary` terms (sent as keyterms) and the language. File names,
  speaker names, voiceprints and transcripts never leave. The audio goes to
  `api.us.deepgram.com`, Deepgram's US-only endpoint, with `mip_opt_out=true`, so Deepgram keeps
  no copy of the audio or transcript and does not train on it. No other host is accepted.
- **Limits:** each chunk gets a wall-clock deadline (`WHOSAID_CLOUD_ASR_TIMEOUT`, default 660 s)
  and up to `WHOSAID_CLOUD_ASR_RETRIES` attempts (default 3, backoff doubling from 2 s, only for
  timeouts, network errors, 408, 429 and 5xx). A bad key (401/403), no credit (402) or a chunk
  that is too big (413) fails at once with a plain message.
- **Cost:** Deepgram bills your account per audio minute (pre-recorded Nova-3 is about $0.26 an
  hour of audio on pay-as-you-go as of December 2026).

`whosaid cloud-status` shows what applies in the current folder (the key only as set or not set),
`whosaid doctor` prints one line for it, and `whosaid help cloud` has the full list of settings.

## Commands

| Command | What it does |
|---|---|
| `./bootstrap.sh [--yes] [--build-ffmpeg]` (also `whosaid setup`) | Capability check, dependency install, model pre-download, and command installation. `--build-ffmpeg` selects the verified user-local source build when FFmpeg tools are missing. Idempotent — safe to re-run. |
| `whosaid install [--force]` | Install/update the command symlink in `~/.local/bin` (or `WHOSAID_INSTALL_DIR`). Refuses to replace an unrelated command, and refuses (unless `--force`) to install from a checkout under `/tmp`, `/private/tmp`, `/var/tmp`, or `$TMPDIR` — that symlink would dangle once the OS cleans the temp directory up. |
| `whosaid enroll [Name]` | Records ~45s from the mic reading a printed passage, saves `voices/<Name>.wav`. See [Speaker identity: enrollment clips vs. the registry](#speaker-identity-enrollment-clips-vs-the-registry). |
| `whosaid enroll <Name> --from FILE [--ss T] [--t D\|--to T] [--force]` | Extracts a clip from an existing recording instead of the mic (extract → verify → save, no interaction). `--ss`/`--t`/`--to` accept seconds or `M:SS`/`H:MM:SS`; same ≥15s/non-silent bar as mic enrollment. |
| `whosaid record [--label L]` | Foreground mic capture to `recordings/<timestamp>[-label].m4a`, then transcribes automatically. |
| `whosaid record --app A [--no-mic \| --mic-always] [--label L]` | Capture one app's audio (Zoom, a browser, ...) through ScreenCaptureKit, plus the mic, to a stereo `recordings/<timestamp>[-label].m4a` (left = mic, right = the app), then transcribe it. `A` is a bundle ID, an app name, or a unique part of either; `whosaid record --list-apps` lists them. Needs macOS 15+, Xcode Command Line Tools (a small Swift helper, `lib/record_app.swift`, is built on first use into `~/.cache/whosaid`) and Screen & System Audio Recording permission for your terminal. No virtual audio device. `--no-mic` records the app alone. With Teams (`com.microsoft.teams2`) the left channel is silent while Teams' mic button shows you muted (read through Accessibility, see [Meeting mute in app mode](#meeting-mute-in-app-mode-record---app)); `--mic-always` records it regardless. With `--me NAME` (or `$WHOSAID_OWNER`), the voice heard only on the mic is named NAME and app-side voices never are. If macOS kills the capture it restarts in place. |
| `whosaid record --browser [--cdp-port P] [--target T] [--leave-selector CSS] [--max-seconds N] [--leave] [--no-mic \| --mic-always] [--into DIR] [--label L]` | Record one browser meeting tab (Teams web, Meet, Zoom web) through the Chrome DevTools port to a stereo `.m4a` (left = mic, silent while muted in the meeting unless `--mic-always`; right = the tab). Needs no Screen Recording permission and stops by itself when the call ends. Without `--into` it saves under `recordings/` and transcribes; with `--into DIR` it only saves and prints the path. See [Record a browser meeting tab](#record-a-browser-meeting-tab-no-permissions). |
| `whosaid <audio>… [flags]` | The default command: transcribe + diarize + label one or more audio files. `--reuse-asr` skips Whisper when `<out>/<base>.json` already exists and re-diarizes only (errors if the json is missing; not valid with `--no-diarize`). `whosaid transcribe <audio>…` is the same command written explicitly (matching the `whosaid_transcribe` MCP tool name). |
| `whosaid <audio>… --vocabulary TERM … --correct WRONG=RIGHT …` | Workspace vocabulary (issue #216). Each `--vocabulary TERM` (repeatable) joins into Whisper's initial prompt; each `--correct WRONG=RIGHT` (repeatable, e.g. `--correct "blobser=blob store"`) rewrites a known mishearing over the whole transcript before diarization, on `--reuse-asr` too. The raw text stays in `<base>.json` as each segment's `raw_text`. See [Hands-free ingest](#hands-free-ingest-whosaid-watch). |
| `whosaid relabel <base> SPEAKER_02=Jane …` | Put real names on clusters after reading the speaker cards. Rewrites the transcript + cards and saves each named voiceprint to the local registry for future transcripts — refusing (unless `--force`) to overwrite an existing registry entry the new cluster doesn't match (similarity below the match threshold, default 0.50). No re-transcription. |
| `whosaid relabel <base> SPEAKER_04=Alice --blend` | Average the cluster into Alice's saved print instead of replacing it, to strengthen the print from a new recording. Same similarity guard as a normal relabel. See [Speaker identity: enrollment clips vs. the registry](#speaker-identity-enrollment-clips-vs-the-registry). |
| `whosaid relabel <base> SPEAKER_04=Alice --no-save [--note TEXT]` | Transcript-only label: renames the cluster in the transcript + cards and never writes to the registry. For a speaker the conversation makes obvious but whose cluster is a poor voiceprint — a long mixed cluster saved as that person would degrade their enrolled print. The label is kept in the sidecar (`local_labels`), survives `relabel --auto` and `whosaid samples`, and each card is marked `Alice_Example  (transcript-only label; registry untouched)`. See [Speaker identity: enrollment clips vs. the registry](#speaker-identity-enrollment-clips-vs-the-registry). |
| `whosaid relabel <base> --auto [--forget NAME ...] [--fold-unknown]` | Re-apply naming to an existing transcript with no assignments: re-runs registry matching + the absorb pass over the cached sidecar (and the `voices/` enrollment clips, as `transcribe` does) and rewrites the transcript + cards. Picks up voices enrolled after the transcript was made, and drops auto-assigned names whose registry entry and clip are gone. `--forget NAME` (repeatable) clears NAME from this meeting first; it can come back if NAME is still enrolled and matches. Add `--fold-unknown` to repair anonymous phantom clusters in cached auto-diarization; it requires `--auto` and does not assign an identity. No re-transcription, no re-diarization. In a meeting workspace the base is `transcript`. See [Speaker identity: enrollment clips vs. the registry](#speaker-identity-enrollment-clips-vs-the-registry). |
| `whosaid backfill <ws> [--dry-run]` | Apply current registry names and roles to historical meetings, regenerate commitments, and refresh roll-up, worklists, search, graph, and wiki. Reports conflicts before changing meeting files. |
| `whosaid speakers export --out FILE` | Export the private speaker registry to a new backup file, including voiceprints, roles, and metadata. |
| `whosaid speakers import FILE [--merge\|--overwrite]` | Restore a registry backup. An existing destination requires an explicit conflict policy; `--overwrite` replaces the entire registry. |
| `whosaid samples <base> [-o DIR] [--audio FILE] [--per-speaker N] [--seconds S] [--json]` | Export one short representative WAV per speaker cluster — the longest diarized segment, clamped to `--seconds` (default 8) — so you can listen and confirm an identity before trusting an auto-label or enrolling. Cuts from the sidecar's own `source.path`, or an explicit `--audio FILE` for a sidecar written before that metadata existed. |
| `whosaid ingest <audio>… --into DIR [--action-items] [--engine E] [--index]` | Transcribe a batch into dated meeting folders (idempotent by content hash). `--engine` picks the action-item summarizer, `--index` runs roll-up + index afterwards. See [Meeting workspaces](#meeting-workspaces). |
| `whosaid roll-up <ws> [--action-items] [--refold MEETING[=OLD_MD]]... [--index] [--owner NAME\|me] [--all-owners]` | Rebuild the workspace index (`_INDEX.md`), audit, the deduplicated action-item and dev-commitments corpora, and the owner's ranked `_WORKLIST-<Owner>.md`; `--index` then rebuilds the search index too. `--refold MEETING[=OLD_MD]` (repeatable; implies `--action-items`, not valid with `--rebuild`) re-reads one already-folded meeting's regenerated `action-items.md`: ids, hand-set status and titles survive, owners follow the new speaker labels; `OLD_MD` is the meeting's previous file, so a hand-retitled item re-matches. |
| `whosaid reprocess <ws> [MEETING ...] [--dry-run] [--all] [--no-items] [--speakers N] [--min-speakers N] [--max-speakers N] [--expected-speakers A,B] [--match-threshold X] [--engine E] [--hook CMD]` | Re-diarize meetings an older diarizer got wrong, reusing the existing ASR (`transcribe --reuse-asr`), keeping `--no-save` labels and hand edits, with backups in `<ws>/_reprocess-backups/`. `--dry-run` only reports. See [Upgrading to 1.11](#upgrading-to-111-reprocess-older-meetings). |
| `whosaid commitments <ws> [--owner NAME\|me] [--all-owners] [--json] [-o FILE]` | Print the ranked personal worklist (P1/P2/P3) on demand from the corpora, without a roll-up. See [Dev-commitments](#dev-commitments). |
| `whosaid index <ws> [--no-embed] [--rebuild]` | Build `<ws>/_search.db` (full text, optional embeddings, entity graph) and `<ws>/_WIKI.md`. See [Search your meetings](#search-your-meetings). |
| `whosaid search <ws> "<query>" [--mode exact\|meaning\|hybrid] [--speaker S] [--meeting M] [-k N] [--json]` | Search every speaker-labeled transcript; each hit is a meeting, a timestamp, a speaker, and a snippet. |
| `whosaid context <ws> <meeting> <HH:MM:SS> [--before S] [--after S] [--json]` | The verbatim turns around a moment, for reading a hit in place. |
| `whosaid decisions [ws] <meeting> [--json] [--engine auto\|local\|claude]` | One row per decision in a call with every supporting turn across all visits of its topic, agreed / proposed / contested, and a "split across visits" flag when two visits decide different things. `--live [--follow]` for the call being recorded. See [Decisions of a call](#decisions-of-a-call-whosaid-decisions). |
| `whosaid graph <ws> items\|item AI-NNN\|person [Name]\|prs\|meetings\|speakers\|commitments [--json]` | Entity views: action items with filters, one item's history, a person's commitments and asks, PR mentions, meeting coverage, talk share. `commitments` lists the unified CM table (`--owner`, `--source transcript\|action-items`, `--status` filters) — one model behind the worklist, `whosaid commitments`, and the wiki since #23: the roll-up folds self-owned action-items bullets into the same CM-NNN corpus as the spoken clauses (one item, occurrences from both sources, the bullet's timestamp included), and `graph build` loads that corpus instead of re-parsing the bullets. |
| `whosaid wiki <ws> [--stdout] [-o FILE]` | Regenerate `<ws>/_WIKI.md` from the graph. |
| `whosaid watch run\|install\|uninstall\|status --into <ws>` | Hands-free ingest of new recordings via a launchd agent. See [Hands-free ingest](#hands-free-ingest-whosaid-watch). |
| `whosaid backup <ws> --to TARGET [--tier text,index,audio,state,biometric] [--dry-run]` | Incremental personal backup of a workspace, age-encrypted by default, to a path, `s3://bucket/prefix` or `rclone:REMOTE:path`; `whosaid backup restore TARGET <ws>` brings it back. `backup init` sets it up, `backup verify` / `status` / `gc` keep it honest. See [Back up and share a workspace](#back-up-and-share-a-workspace). |
| `whosaid share <ws> --to TARGET [--meetings A,B] [--since DATE] [--exclude-chat] [--yes]` | Read-only text export for teammates, never voiceprints; `whosaid share pull TARGET <dir>` on their side. See [Back up and share a workspace](#back-up-and-share-a-workspace). |
| `whosaid memos list\|pull\|delete "<title>"\|shortcut-recipe` | Voice Memos helpers that never touch the app's files or database. See [Voice Memos helpers](#voice-memos-helpers-whosaid-memos). |
| `whosaid doctor` | Read-only environment report, including Ollama reachability and the index status of `$WHOSAID_WORKSPACE`, and the default workspace `whosaid mcp` resolves to with its source. |
| `whosaid version` \| `whosaid --version` \| `whosaid -V` | Print the installed version (plus a `git describe` suffix when run from a git checkout). |

### Record a browser meeting tab (no permissions)

`whosaid record --app` needs Screen & System Audio Recording permission for your terminal. A browser meeting can skip that. Start a Chromium-family browser (Chrome, Vivaldi, Edge) with a debugging port, join the meeting in it, then record that one tab:

```bash
# once, when you launch the browser
open -a "Google Chrome" --args --remote-debugging-port=9222

whosaid record --browser                      # port 9222, or $WHOSAID_CDP_PORT
whosaid record --browser --cdp-port 9222 --target teams.microsoft.com
```

- Only that tab is recorded. Left channel is your mic, right channel is the meeting audio. No system sounds, no notifications.
- `--target` is a targetId or a piece of the tab's URL. You need it when more than one tab could match. The error lists the candidates.
- It stops on its own when the call ends. It arms once the hang-up button has been seen, then stops after 2 missed polls. If the button is never seen, use Ctrl-C or `--max-seconds` (default 10800). `--leave-selector CSS` overrides the built-in Teams, Meet and Zoom web selectors. `--leave` clicks hang-up at `--max-seconds`.
- **Mute is respected.** While the meeting's own mic button shows you muted (Teams web: `#microphone-button` / `data-tid="microphone-button"` / `data-tid="toggle-mute"`, read from its `aria-label` "Unmute ..." or `data-state="mic-off"`, every 250 ms), the left channel is recorded as silence. Frames are zeroed, not dropped, so the two channels stay aligned. Each mute change is logged with its time and offset. If the button cannot be found or read, the mic is recorded. `--mic-always` records the mic regardless of mute (also an `autorecord run`/`install` flag, kept in the installed agent). `record --app` reads Teams' native mic button instead; see [Meeting mute in app mode](#meeting-mute-in-app-mode-record---app).
- If the tab is closed mid-call, whatever was already captured is kept.
- `--into DIR` writes `DIR/<timestamp>[-label].m4a` and skips transcription. The file appears only when it is complete, so point it at a `whosaid watch` source folder and the watcher ingests it.
- From an agent, use the `whosaid_record_browser` MCP tool with `action` set to `start`, `status` or `stop`. It runs in the background and needs no terminal.

### Meeting mute in app mode (`record --app`)

There is no web page to read in the native Teams app, and Teams keeps the microphone open while you are muted, so `record --app` reads Teams' own mic button through macOS Accessibility instead:

- Every 250 ms, off the audio thread, it reads the `AXDescription` / `AXTitle` / `AXHelp` of the controls in the `com.microsoft.teams2` windows. A button labelled "Unmute" (optionally followed by a shortcut hint such as "(⌘+Shift+M)", or by "mic") means muted; "Mute ..." means live. "Mute all", "Unmute Jane Doe" (roster entries) and other controls are ignored. Read-only: nothing in Teams is pressed or changed.
- While muted the mic leg is written as zeros of the same length at the same place, so the left and right channels stay aligned. Each change is logged in the same format as `--browser`: `mic muted: left channel silenced at <time> (+<offset>s)`. Under autorecord these lines land in `<into>/.autorecord.log`.
- Fail-safe: no Accessibility grant, no button found, an unknown or localized label, buttons that disagree, or a reading older than 1 s all record the mic. Without the grant the helper logs `mute: unknown (no Accessibility grant; ...)` once per capture and asks macOS to show its Accessibility prompt once per app (`WHOSAID_AX_PROMPT=0` turns the prompt off). Other apps (Zoom, a browser via `--app`) are not read: `mute: unknown (only the Teams mic button is read; ...)`.
- The grant belongs to the app that started the capture: your terminal for `whosaid record --app`, "Whosaid Call Recorder" for `autorecord`. Turn it on under System Settings > Privacy & Security > Accessibility (use + to add `~/Applications/Whosaid Call Recorder.app` if it is not listed).
- Check what the gate sees, read-only: `whosaid record --mute-state --app com.microsoft.teams2` prints `trusted=true|false`, `state=muted|unmuted|unknown` and the labels it found. It runs under your terminal, so it shows the terminal's grant.
- **Teams local API (opt-in, experimental).** Teams for desktop has a "Third-party app API" (Settings > Privacy > Manage API > Enable API) that pushes meeting state over `ws://127.0.0.1:8124`. `whosaid teams pair-api` reads its token from stdin (paste it, input hidden), saves it to `~/.config/whosaid/teams-api-token` (0600) and listens for 15 s to show whether Teams answers. Once a token is stored, `record --app` also listens there, and while the socket is open, Teams' pushed `meetingUpdate.meetingState.isMuted` wins over the Accessibility read, with two fail-safe exceptions: "not in a meeting" falls back to Accessibility, and a pushed "muted" never silences the mic while a fresh Accessibility read says "unmuted" (logged once). `pair-api` exits 0 once Teams pushed a mute state, 3 if the socket opened but nothing came (join a meeting, then `--check`), 4 if nothing answered. whosaid only listens and never sends a command, so it cannot change your call. `whosaid teams pair-api --check` listens again, and `whosaid teams unpair-api` removes the token. **Unverified:** Microsoft does not document this protocol. The port, the URL parameters and the message shapes follow the open-source [teams-monitor](https://github.com/svrooij/teams-monitor) client and were tested only against a fake server. That client completes pairing on its first command, which whosaid never sends. Microsoft also retired a "legacy, non-published" meeting-control integration on 2026-06-30 (MC1266901), so this may not work on your Teams build. Accessibility is the supported path.
- A call muted from start to end leaves a silent mic leg. whosaid then says you were muted (the helper counts the silenced seconds), instead of the "unauthorized microphone" warning. Partly muted calls log how many seconds were silenced.
- `--mic-always` (on `record --app` and `autorecord run|install|setup --app`) records the mic regardless.

### Record every call, unattended: `whosaid autorecord`

`whosaid autorecord` waits for a call, records it, saves it, and waits for the next one. Pair it with `whosaid watch` and every call ends up transcribed in your workspace with no clicks.

```bash
# desktop meeting app (here native Microsoft Teams); needs Screen & System Audio Recording
whosaid autorecord install --app com.microsoft.teams2 --label teams

# or meetings in the browser; needs no permission and no admin rights
whosaid autorecord install --browser --label teams

# transcribe each saved call
whosaid watch install --into ~/meetings --source ~/Recordings --no-fda

whosaid autorecord status        # installed? running? recent log lines (--json for scripts)
whosaid autorecord pause --minutes 60   # skip calls for an hour; `resume` undoes it
whosaid autorecord stop-now      # end the call being recorded now and save it
whosaid autorecord uninstall     # a call in progress is saved first
```

**A new Mac in one command.** After `git clone`, `whosaid autorecord setup` runs `whosaid setup --yes` (dependencies, models), `autorecord install`, then `watch install`, stops at the first failed step, and lists what is left to do by hand (the permission toggle, `whosaid enroll`). `--owner` starts the workspace's `whosaid.toml` with your name; an existing one is left as is. Try it with `--dry-run` first.

```bash
git clone https://github.com/sblattj/whosaid ~/code/whosaid && cd ~/code/whosaid
./whosaid autorecord setup --app com.microsoft.teams2 --label teams \
  --workspace ~/meetings --owner Alice_Example   # or --browser instead of --app
```

- **When it records.** `--app` watches whether the app has the microphone open: it starts when the app opens the mic and stops 30 s (`--idle-seconds`) after it closes it. `--browser` watches meeting tabs (Teams web, Meet, Zoom web) for their hang-up button. Neither reads the screen.
- **Login.** `install` starts it at every login. `--app` builds a small launcher, `~/Applications/Whosaid Call Recorder.app`, and opens System Settings so you can turn it on under Screen & System Audio Recording. That permission belongs to the launcher, which is only rebuilt when whosaid changes it, so re-running `install` with other flags keeps it.
- **Mute.** With `--app com.microsoft.teams2` the left channel is silent while Teams shows you muted, once "Whosaid Call Recorder" also has the Accessibility toggle (System Settings > Privacy & Security > Accessibility; `install` lists it as step 3). Without it the mic is recorded and the log says `mute: unknown (no Accessibility grant; ...)`. `--mic-always` turns the gate off and is kept in the installed agent. See [Meeting mute in app mode](#meeting-mute-in-app-mode-record---app).
- **No admin rights?** If that toggle asks for an admin password, use `--browser` with the meeting on the web. Start the browser with `--remote-debugging-port=9222` (autorecord never launches or changes your browser). An organization policy can turn remote debugging off.
- **Robust by default.** One copy per folder. An app that isn't running or a browser that isn't open yet is a waiting state; other failures back off to 5 minutes and keep trying. Log: `~/Recordings/.autorecord.log`.
- **Live with every call (opt-in).** Add `--live` to `install` or `setup` and each capture also runs `whosaid live`, which starts when the capture starts and stops when it is saved, so the app's Live now and the `whosaid_live` tool follow every call with no extra step. Its log: `~/Recordings/.autorecord/live.log`. If that transcriber dies mid-call, autorecord logs `live transcript failed (exit N)`, restarts it up to 3 times with growing delays (5 s, 15 s, 45 s), and `autorecord status` (and `--json`: `live_state`, `live_exit`, `live_restarts`) and the menu bar show it, while the recording carries on. The app's Recorder page shows whether it is on and the command to turn it on.
- **Environment for the agent.** launchd starts the job with a bare environment, so `install` and `setup` copy the certificate variables from the shell you run them in (`SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `UV_SYSTEM_CERTS`, `UV_NATIVE_TLS`) plus `WHOSAID_BIN` and `WHOSAID_ACTION_ITEMS_HOOK` into the LaunchAgent, same as `watch install`. `--env KEY=VALUE` (repeatable) adds more and wins over the copied ones; values you set earlier survive a reinstall. `--offline` adds `HF_HUB_OFFLINE=1` (plus `TRANSFORMERS_OFFLINE`, telemetry off) so nothing round-trips to huggingface.co. Check with `whosaid autorecord install --dry-run`.
- `whosaid autorecord run` is the same loop in the foreground, for a terminal tab.

### Follow the call as it happens: `whosaid live`

While `record --app` or `autorecord` is capturing a call, `whosaid live` transcribes it as it goes, on this Mac, and keeps a rough transcript you or an agent can read before the call ends.

```bash
whosaid live                 # follow each call being recorded; Ctrl-C to quit
whosaid live show --minutes 5   # the last five minutes of the newest live transcript
whosaid live follow --speaker 'Alice|Bob' --exclude-self --once   # each new line from them, once, until the call ends
whosaid live follow --agent --format jsonl --cursor-file ~/.cache/whosaid/agent.cursor   # events for an agent monitor
```

- **Me vs them, no diarization.** The recording keeps your mic and the meeting app apart, so each line is `me:` or `them:` with the wall-clock time. Your mic also hears the other side through your speakers; mic audio that isn't clearly louder than the app is ignored, so their words aren't repeated as yours.
- **Where it goes.** `~/Recordings/.live/<start>.md` and `.jsonl`, updated every ~20 s (`--chunk-seconds`). Silent stretches are skipped. Model: `whisper-large-v3-turbo` (or `WHOSAID_LIVE_MODEL`).
- **Which account the call belongs to.** The `.jsonl`'s first line carries `meta.account`, set at the first write and unchanged for the whole call; a `live pull` mirror has the same value. It is an email address, an E.164 number or `teams:<tenant uuid>/<user uuid>`, and it never comes from a participant, a title or the transcript. The first of these that gives one is used:
  1. For a recording of the Teams desktop app (`--app com.microsoft.teams2` or `"Microsoft Teams"`): the account signed in there, read from the names of the app's chat databases on disk. The app itself is never contacted.
  2. One line in `~/.config/whosaid/account` (`$XDG_CONFIG_HOME` is respected): your setting for this Mac.
  3. git's `user.email`, read outside any repository. A noreply address is never used.

  Any other app and every browser recording start at step 2. Step 3 is skipped when the git address would be a guess: the Teams app's files are there but can't be read, hold no account or may hold more than one; the setting is there but isn't one valid account; or the recording doesn't say which app it is of. Nothing usable: the field is left out. The Teams files are read in place: nothing is copied or written, at most 64 MB is read per store and try, and the whole read, up to three tries per store, is stopped after 3 s. git gets 1 s. `whosaid live account` prints the value and its step (`--app none` for a browser recording); when the Teams files could not be read it says why: macOS denied access (allow the app running whosaid to access data from other apps, or give it Full Disk Access), the read timed out (a macOS privacy prompt may be waiting), the store is too big, or the files were changing or damaged on every try. A live call whose first lookup came up empty looks again every 30 s, at most 4 more times, and the account is in the file from the first answer on; a restarted `live run` keeps what the file says.
- **Parakeet instead of Whisper (opt-in).** `whosaid live --asr parakeet` (or `WHOSAID_LIVE_ASR=parakeet`; a live run started by `autorecord --live` inherits it from autorecord's environment) transcribes with NVIDIA Parakeet through `parakeet-mlx` (model `mlx-community/parakeet-tdt-0.6b-v2`, or `WHOSAID_LIVE_PARAKEET_MODEL`; `--model` is the chosen backend's model). The launcher adds `parakeet-mlx` to its uv env only when Parakeet is picked; a pip install needs `pip install 'whosaid[parakeet]'`. Whisper stays the default, and the post-call transcript is unchanged.
  - **Why.** On 30 s chunks of synthetic speech Parakeet decoded in about 220 ms vs about 400 ms for turbo, and its word times come for free, so a speaker change inside a line is split at a word without `--split-words`.
  - **Vocabulary boosting.** The workspace's `[transcribe] vocabulary` (`--ws`, else `$WHOSAID_WORKSPACE`) plus each `--vocabulary TERM` is boosted on every chunk, with beam search (beam 5, weight 1.0, `--boost-weight`). Whisper's prompt only reaches its first 30 s window, and live Whisper gets no vocabulary at all. On by default when there are terms: measured on the author's own recordings (numbers not published), weight 1.0 fixed most misspelled terms with very few false insertions, while higher weights inserted far more. Beam search costs speed, about 0.8 s per 30 s chunk instead of about 0.2 s, which is small against the chunk length. With no terms, or `--no-boost` (`WHOSAID_LIVE_BOOST=0`), it decodes greedily.
  - **Bench it on your audio.** `test/asr_bench/bench_asr.py` runs either engine on one recording, writes a whosaid-shaped transcript for `whosaid ab --compare`, and times live-sized chunks (see its docstring).
- **Follow it as it happens.** The `.md` and `.jsonl` are rewritten whole on every update, so do not `tail -F` them (each update replays the call from its first line). `whosaid live follow` prints each new line once instead, line-buffered for a pipe or an agent's background monitor, then an `ended` line when the call is over (`--once` exits there; otherwise it waits for the next call). `--speaker REGEX` (repeatable) matches the live name or role; lines no known voice matched are kept and marked `? (v9, nearest: Bob 0.71)` unless `--named-only`, because one person can show up as a named and an unnamed voice, and a voice that keeps sounding like a known one is noted once (`# v9 may be Bob (0.71)`). A line where the speaker changes mid-segment is split at the change: each side is transcribed again on its own and gets its own voice, and when that can't be done the line is kept whole and marked `(mixed, change at HH:MM:SS)`. With `whosaid live run --split-words` (or `WHOSAID_LIVE_SPLIT_WORDS=1`) Whisper also returns word times and the line is split at the words instead, at some extra decode time. A short reply at a turn boundary ("right", "exactly") is placed by its own voice; one too short to tell is voted again once the next line is known, and stays marked `(mixed, short reply)` if no voice wins. `--format jsonl` gives one object per line with a cursor.
- **Using follow as an agent monitor.** `whosaid live follow --agent` (alias `--events`) prints events instead of raw lines, for an AI agent that watches the call in the background as a copilot. Re-arm recipe: start the monitor with `whosaid live follow --agent --format jsonl --cursor-file ~/.cache/whosaid/agent.cursor --heartbeat 60`, and when the monitor hits its lifetime cap, start the same command again. The cursor file is saved after every event, so the new follower picks up where the old one stopped, with no gap and no duplicate, even if the old one was killed and the `.jsonl` was rewritten in between. (A kill in the instant between printing an event and saving the file prints that one event again.) A missing or empty file (`mktemp`) starts fresh. The `cursor` field on each event is informational here (`<start>:n<N>`, every line up to N emitted, `+K` more); `whosaid_live(since=)` takes the line-mode cursors, not this one. The events:
  - `call_started` / `call_ended`: the session id and the voices so far (`{voice, speaker, lines}`). A call that never said it ended is read once more when a newer one starts, so its last lines come before its `call_ended` (`superseded: true`). The follower then goes on into the next call (`--once` exits instead).
  - `utterance`: `{t, end, clock, speaker, voice, confidence, mixed, text, n, topic, topicLabel, visit}`, one voice's consecutive segments joined while the gap stays under 8 s. It is printed once finished: another voice follows, the call ends, or nothing is written for `--flush-seconds` (default 45). `topic` and `visit` are the live insights topics at that moment.
  - `topic_revisit`: a topic came back after 2+ minutes away. `first` is the first turn of its first visit, `previous` the first turn of the visit before, and `gap` the seconds away. This event waits until the ~45 s chunk that brought the topic back is complete, so it is never a passing guess.
  - `for_me`: a turn from someone else that names you, or that asks "you" a question or a favor ("can you take that") right after you spoke, with `why` (`named` / `question` / `request`) and the 2 utterances `before` it. Your name is `--self NAME` (repeatable), defaulting to the self-roled voice in the speaker registry.
  - `decision`: a row of the [decisions ledger](#decisions-of-a-call-whosaid-decisions) (local engine, the same `d-<seconds>` ids as `<start>.decisions.json`) the first time it is agreed, citing the `proposal` and another voice's `yes`; `decision_status` if it later turns contested.
  - `alive`: with `--heartbeat S`, after S seconds with no event, so the agent can tell "nobody is talking" from "the follower died".
  Plain `follow` takes `--cursor-file` and `--heartbeat` too. A cursor file that is not one is an error (exit 2), never a silent replay.
- **Ask about the meeting.** The `whosaid_live` MCP tool returns the live transcript (or its last N minutes) and whether the call is still going, so an agent can answer "what did they just ask me?" mid-call. It also returns a `cursor`: pass it back as `since` to get only the lines after it, with the same `speaker`, `exclude_self` and `named_only` filters as `live follow`. `whosaid_live_insights` adds the call's topics, rolling summaries and agreed or suggested next steps (the Live page's data), and `whosaid_live_ask` finds the lines that match a question, with their times. whosaid itself sends nothing anywhere; the agent you ask sends the text it reads to its own model.
- **Topics and next steps.** `whosaid live insights follow` turns the newest live transcript into topic buckets, wordgraph nodes, 5-minute summaries and agreed / suggested next steps in `<start>.insights.json`, locally (`live insights build --jsonl F` for one file). `whosaid live ask --question "..."` answers from the live transcript: a search by default, Claude only when the workspace opts in with `[summarizer] engine = "claude"`.
- **AI labels and recap (opt-in, CLOUD).** With `[live]` `ai = "claude"` in `<ws>/whosaid.toml`, `whosaid live insights follow --ws <ws>` (the app passes it) also asks Claude (`claude -p`, Sonnet) for topic labels, a short recap and next steps once per `ai_every` seconds of talk (default 180), at most `ai_max_calls` (40) per call, `ai_timeout` 90 s and `ai_max_tokens` 1500 per call. Each call sends the newest ~24k characters of the transcript plus the local topics to Anthropic, about 9k tokens. Answers land in `<start>.ai.json` and are laid over the local insights; every topic keeps its `localLabel`, and a failed call keeps the last good answer. Remove the line (or set `ai = ""`) to turn it off.
- **Decisions as they happen.** `whosaid decisions --live --follow` keeps a decisions ledger of the call in `<start>.decisions.json` and prints each new decision, status change and "split across visits" flag once. See [Decisions of a call](#decisions-of-a-call-whosaid-decisions).
- It only reads the recording in progress. The full transcript with names and action items still comes from `whosaid watch` after the call.

#### A live explainer page: `whosaid live explain`

A page that explains the call in plain words while it runs: one section per stretch of talk, newest first, each with a time range, a short explanation, a hand-drawn SVG sketch, `S-T:` lines for jargon, open questions, what was asked of you or what you owe, claims tied to who said them, a low-confidence footnote, a **Suggested** box ("my ideas, not said on the call") and a **For you** box whose reply is copied to the clipboard as rich text.

```bash
whosaid live explain serve                 # http://127.0.0.1:8765/ for the newest live call
whosaid live explain add --file s.json     # write a section (JSON on stdin without --file)
whosaid live explain correct 002 --before "on by default" --after "off by default" --quote "no, it is off" --who Ana
whosaid live explain recap --file r.json   # final recap, shown on top once the call ends
whosaid live explain status                # page path, section count, recap, engine
whosaid live export-items 20261116T100000 --format csv   # an ended call's items as rows (read-only)
whosaid live export-items --since 20261101T000000        # every ended call after that stem
whosaid live mark-item 20261116T100000 <row id> --status done --note "sent it"
```

- **Where it goes.** `~/Recordings/.live/<start>.explain/`: `NNN-<slug>.json` and `.html` per section (stable ids like `s-003`), `recap.html`, and a static `index.html` that works opened as a file (it refreshes every 30 s). Sketches are sanitized to an SVG allowlist; the page loads nothing remote.
- **Live push without reflow.** `serve` streams changes over SSE (S-T: server-sent events, one long HTTP response the server keeps writing to). Nothing on the page moves until you click the sticky "↑ N new updates, click to load" button; new sections then grow in over 1.8 s, older ones slide down, and the new one glows.
- **Corrections.** A corrected section loads to the right of the old one with word-level highlights (red strikethrough for removed words, green for added ones, a dashed outline on changed paragraphs) under "corrected version: N changes highlighted"; "replace with the correction" slides the old one out over 2.6 s. The diff runs on the stored HTML, not on the page's own highlights.
- **On the page.** Dark mode by default with a toggle that is remembered, a topic timeline bar, a pinned For-you strip with checkboxes that stay checked, search and filter chips (open questions, my asks, suggestions, corrections), glossary popovers and a phone layout. Glossary terms come from each section's `S-T:` lines, `[live.explain_glossary]` in `<ws>/whosaid.toml`, and `glossary.json` in the explain folder.
- **Phone or another machine (opt-in).** `serve --lan` listens on every interface and prints a URL with a token. The first visit trades the token for an HttpOnly cookie; anything else from the network gets 403. The token is kept in `.token` (mode 600). Off by default: `serve` binds to 127.0.0.1 only.
- **Who writes it.** By default nothing does on its own, and nothing is sent anywhere: an agent writes sections through `whosaid_live_explain_add`, `whosaid_live_explain_correct` and `whosaid_live_explain_recap` (or the `add`/`correct`/`recap` commands). Writing a section copies its For-you reply to the clipboard; pass `--no-copy` (or set `WHOSAID_EXPLAIN_CLIPBOARD=0`) to skip that.
- **AI sections (opt-in, CLOUD).** With `[live]` `explain = "claude"` in `<ws>/whosaid.toml`, `whosaid live explain serve --ws <ws>` sends the newest transcript lines to Claude (`claude -p`) once per `explain_every` seconds of talk (default 240) and writes what comes back as sections. Limits: `explain_max_calls` (30) per call, `explain_timeout` 120 s and `explain_max_tokens` 3000 per call; `explain_model` picks the model. For-you replies are looked up in the local workspace search first. Three failures in a row stop it for that call. Remove the line to turn it off.
- **A recap even without a model.** When a call ends and no recap was written, a deterministic local one is (questions and asks from the sections, agreed decisions from the local ledger; `"derived": true`, no model call). A recap from an agent or the engine is never replaced.
- **Items as rows: `export-items`.** Reads the ended call's sections (top-level arrays only, never `revisions[]`), `recap.json` and `<start>.ai.json`, and prints one row per ask, question, suggestion, decision or next step: a stable id (`<stem>-<kind>-<12 hex of sha1 of the normalized text>`), the section and its time window, the asker, the owner when the text names one (`me` for an ask aimed at you), the closest verbatim line of `<start>.jsonl` with its clock and speaker, and every source it was merged from (near-duplicates within a call become one row). A call still live (`ended: false`) is refused alone and skipped under `--since`. It writes nothing; the MCP tool is `whosaid_live_export_items`.
- **Status overlay.** `mark-item` and the page's For-you checkboxes (when served) write `<start>.explain/items.status.json` (`{"version": 1, "items": {"<row id>": {status, updated, by, note}}}`); export-items reports each row's `status` from it (`open` by default).

#### The call is on another Mac: `whosaid live serve` and `live pull`

When the call (and its audio) runs on one Mac and the tools that read the live transcript run on another, share the live session over a private network (a WireGuard-style mesh, a VPN or the LAN):

```bash
# on the Mac with the call audio
whosaid live token                                  # once: makes ~/.config/whosaid/live-token (mode 600) and prints it
whosaid live serve --bind 100.64.0.5                # live run + serve .live/ read-only on that address, port 8766
whosaid live serve --bind 100.64.0.5 --serve-only   # autorecord or another `live run` already writes the session

# on the reading Mac: put the same token line in ~/.config/whosaid/live-token, then
whosaid live pull --from 100.64.0.5:8766            # mirror into ~/Recordings/.live/; show, follow, MCP and explain just work
```

- **Read-only.** `GET /sessions` lists the sessions (stem, started, updated, ended, lines); `GET /sessions/<stem>?cursor=C&wait=S` returns the lines after `C` (the same cursors `live follow` uses) and the next cursor, holding the request up to `S` seconds (max 30) until a new line arrives. Anything but GET gets 405. Only transcript text and metadata leave the Mac; audio and voiceprints stay where they are.
- **Token and address.** Every request needs `Authorization: Bearer <token>`; a missing or wrong one gets 401 and `pull` exits 2. `serve` binds one address (default 127.0.0.1) and refuses a wildcard (`0.0.0.0`, `::`); without a token file it serves loopback only and refuses any other address. `--token-file` or `WHOSAID_LIVE_TOKEN_FILE` moves the file.
- **The mirror.** `pull` writes `<into>/.live/<stem>.md` and `.jsonl` as an ordinary live session whose meta says `"source": "remote:<url>"` (`live status --json` and the MCP tool report `source`). Line times stay the remote's. After a dropped connection it resumes from its cursor with no repeated line; on each new connection, every `--resync` seconds (default 60) and when the call ends it fetches the whole session again, so a name a voice got later reaches the earlier lines. It then marks the session ended and waits for the next call (`--once` exits; `--session STEM` mirrors just that one).
- **Names.** Speaker naming still runs after the call on the Mac with the audio; live lines keep `me` / `them` and the live voice guesses.
- **It stops after the call (#247).** `--serve-only` exits at the first of: the call it watched ends (`meta.ended`, or a new session that shows up already ended; a session already ended when serve started is the last call, not this one); no session written for `--idle-min` minutes (default 20, `0` = off), which also catches a crashed capture that never marked its session ended; `--max-hours` (default 12). `--keep-serving` keeps it up after the call ends, with idle and max-hours still in force.
- **A public link with Tailscale Funnel.** `whosaid live serve --serve-only --funnel 8443` turns Funnel on for this serve (`tailscale funnel --bg --https=8443 http://127.0.0.1:<port>`) and always runs `tailscale funnel --https=8443 off` on the way out: the call ending, idle, max-hours, Ctrl-C, SIGTERM, SIGHUP or an error. A Funnel run writes a new token to the token file and prints it on stdout (never in the log), so last call's link and token stop working; `--keep-token` reuses the file. It needs the loopback `--bind`, takes Funnel's ports (443, 8443, 10000) and implies `--once`. For a `kill -9` or a crash, `whosaid live funnel-guard` turns Funnel off when the serve that opened it is gone; [contrib/live-funnel-guard](contrib/live-funnel-guard) runs it from launchd every 5 minutes. `WHOSAID_TAILSCALE` points at another tailscale binary.

Protocol (for other clients). Every request sends `Authorization: Bearer <token>` (the one line in the token file); a missing or wrong token gets `401 {"ok": false, "error": ...}`. Only GET is served (405 otherwise). Bodies are JSON.

```text
GET /sessions
200 {"ok": true, "sessions": [{"stem": "20261126T101500", "started": 1795694100.0,
                               "updated": 1795694712.4, "ended": false, "lines": 42}, ...]}
    (started/updated: epoch seconds on the serving Mac; the newest call has the largest stem)

GET /sessions/<stem>[?cursor=<cursor>][&wait=<seconds>]
200 {"ok": true, "stem": "...", "meta": {"started": ..., "ended": false, "updated": ...},
     "entries": [{"n": 42, "t": 611.2, "clock": "10:25:11", "who": "them", "text": "...",
                  "name": "B", "voice": "v1", ...}, ...],
     "cursor": "20261126T101500:n42", "reset": false, "full": false}
404 no such session; 400 a bad stem, cursor or wait
```

- No `cursor`: the whole session (`"full": true`). With `cursor`: only the lines after it, in time order; pass the returned `cursor` on the next call and no line comes twice, even though the files are rewritten whole. `reset: true` means the cursor was not this session's: `entries` is then the whole session.
- `wait` (0 to 30 s, default 0) holds the request until a line arrives, the call ends (`meta.ended`) or the time runs out (then `entries` is `[]` and `cursor` is unchanged).
- Entry keys are those of `<stem>.jsonl`: `n` (the order lines were made in), `t` (seconds since `started`), `clock`, `who` (`me` / `them`) and `text` always; `name`, `role`, `voice`, `confidence` and the rest when the live voice match set them. A later name can land on an earlier line; fetch without a cursor now and then to pick it up.

### One status feed for apps and scripts: `whosaid app-state`

```bash
whosaid app-state --json --workspace ~/meetings   # one snapshot
whosaid app-state --watch 2 --workspace ~/meetings  # a JSON line now and on every change
```

It joins `autorecord status --json`, the watcher's state for the workspace (the same rules as the SwiftBar plugin), `live status --json`, the newest meeting and the count of unnamed voices from the last two weeks into one object, plus a single `menubar.state` (warn, agent-not-loaded, recording-live, recording, paused, ingesting, waiting, done, idle). It is read-only. `whosaid tracking set-status <ws> CM-012 done --note "..."` is the matching write path for marking an item done (see [docs/tracking.md](docs/tracking.md)).

### A native macOS app: `whosaid app`

A menu bar app plus a library window: meetings, live now, action items, your commitments, topics, chats, people, unnamed voices and the recorder, in one vertical sidebar. It is SwiftUI, built with the Command Line Tools only (no Xcode needed), and it reads whosaid the way an agent does: `whosaid mcp` for the library and one `whosaid app-state --watch` for the menu bar.

```bash
whosaid app sign-setup  # once per Mac: a local signing certificate, so updates keep Full Disk Access
whosaid app install     # swift build -c release, then ~/Applications/whosaid.app
whosaid app open
whosaid app test        # swift test for WhosaidKit
whosaid app uninstall
```

![Live now in the app, on a synthetic call](docs/img/app-live-now.png)

The app never records and never asks for Screen & System Audio Recording: `Whosaid Call Recorder.app` keeps that grant. Pick the workspace and the recordings folder in its Settings (or set `WHOSAID_WORKSPACE` / `WHOSAID_RECORDINGS`). With no workspace, or one that is not indexed yet, the window says what to do next. Settings also has "Open at login". Needs macOS 15 and Swift 6.

The menu bar item shows one glyph per state, from `whosaid app-state`: a waveform while idle, a red record dot with the elapsed time while a call is recorded (plus a pencil when `whosaid live` is transcribing it), gears while the last call is transcribed, a check just after, a pause sign while autorecord is paused and a warning triangle when something needs a look. Its panel has Stop and save now, Pause autorecord for 1 hour, the last three meetings, Name N unknown voices, search and Settings.

The library window lists meetings and Teams chats newest first (a call is named by what recorded it, a chat by its chat name). A meeting opens on its transcript, colored per speaker under a talk-time bar, with Summary, Action items and Speakers tabs. ⌘K searches every meeting (`whosaid_search`) and shows the minute around a hit (`whosaid_context`). People lists every named voice with what they own and asked for (`whosaid_person`); Unnamed voices lists the ones still called SPEAKER_NN. If the workspace sits in ~/Desktop or ~/Documents, macOS asks once whether whosaid may read that folder.

A meeting's Speakers tab has one card per voice: turns and talk time, a name field, role chips (self, boss, peer, report, external) and Save, which runs `whosaid relabel` and then `whosaid index` so the name shows up everywhere. An unnamed voice shows the closest enrolled voice that just missed the match ("Sounds like Carol (0.64)"), one click from the name field. Play clip cuts a few seconds of that voice with `whosaid samples` into ~/Library/Caches/whosaid/clips and plays it; the app plays nothing any other way.

My commitments is the ranked worklist for the workspace owner (`whosaid_worklist`): P1 to P3 chips, why each ranks where it does, and a link that opens the meeting at the moment it was said. Above it, "Looks done?" lists later statements that may show an item is finished (`whosaid_tracking_suggestions`), with the quote and why it matched. Nothing changes until you click Mark done, which records one status event with that quote as evidence (`whosaid_set_status`). Action items lists every item from every meeting, with the same Open / Done / All filter.

Live now follows the newest `whosaid live` session in five lanes: the me / them transcript, topic buckets, a wordgraph, 5-minute summaries and next steps (agreed vs suggested). Topics are buckets: when the talk comes back to a subject, its bucket is marked "back 2×" instead of starting a new one, and a fresh one is marked "new". The wordgraph is the balloon graph from jibbr (topic, idea, detail by color; dashed lines join words shared by two topics): drag and throw the balloons, click one to fold its branch, or switch it to full window. The lanes come from `whosaid live insights follow`, a small local engine the app starts only while a call is live; it writes `<start>.insights.json` next to the live transcript. ⌘L opens a narrow floating panel to keep next to the call, with the last lines, the topics and "Ask about this call" (`whosaid live ask`): it searches the live transcript, unless the workspace sets `[summarizer] engine = "claude"`, which sends the transcript to Claude for the answer. With `[live] ai = "claude"` the topic labels, a "So far (AI)" recap and the next steps come from Claude instead (see Live above). The wordgraph page is bundled in the app and can load only its own files: no fetches, and any other navigation is cancelled.

Recorder shows what autorecord is doing (waiting, recording, paused), what it records and into which folder, whether the live transcript and the watcher are on, the last saved call or error and the recent log, with the same Stop and save now, Pause and Resume as the menu bar. It never installs anything itself: when the live transcript is off it shows the `whosaid autorecord install ... --live` command to copy.

![The Recorder page on a fixture](docs/img/app-recorder.png)

Topics rolls up what each meeting was about, across meetings, from `<workspace>/_topics.json`. Topics are ranked by how many meetings they came up in, then by how recently. A topic shows its terms, its own wordgraph and the meetings it came up in, each opening its transcript where the topic starts. Rebuild runs `whosaid topics build`.

![Topics on a fixture workspace](docs/img/app-topics.png)

### Topics across meetings: `whosaid topics build`

```bash
whosaid topics build ~/meetings          # writes ~/meetings/_topics.json
whosaid topics build ~/meetings --chats  # Teams chats and mail too
```

It runs the same local topic clustering as `whosaid live insights` over each meeting's speaker transcript, then merges topics across meetings: same label, or terms that match closely enough. A topic keeps its id as meetings are added, so links to it stay put. Each topic lists its meetings (date, the label it had there, talk time, where it starts), its top terms and a wordgraph. Speaker names are not written to the file. Stdlib only: no model, no network.

### Decisions of a call: `whosaid decisions`

```bash
whosaid decisions ~/meetings 2026-03-02-1000     # one meeting (a unique part of the folder name works)
whosaid decisions path/to/call.speakers.txt      # any speaker transcript
whosaid decisions --live                         # the call being recorded right now
whosaid decisions --live --follow                # print each new decision, status change and flag
```

A call often settles one subject in two places far apart: at minute 11 the date parser stays in the service lib for now, at minute 39 the auth client moves to a separate platform lib. Read one line at a time, the two look like one decision and the first gets lost. The ledger keeps one row per decision, each with every turn that supports it (`[meeting, time, speaker, verbatim text]`, tagged proposal, agree, contest, restate or discuss), across every visit of its topic:

```
Date Parser (3 visits): split across visits; a summary must keep each decision below
  D1 visit 1 [00:11:20] agreed: Let's keep the date parser in the service lib for now, ...
     [00:11:20] Carol_Example (proposal): Let's keep the date parser in the service lib for now, ...
     [00:11:40] Bob_Example (agree): Agreed, the service lib is fine for the date parser ...
  D3 visit 2 [00:39:20] agreed, split from D1: Then let's move the auth client to a separate platform lib, ...
```

- **Topics and visits** come from the live insights clustering (the same as `whosaid topics build`); a topic back after 2+ minutes away is a new visit.
- **Proposals**: a sentence with a decision cue ("let's", "we'll", "we should", "go with", ...) counts only when it still names its subject once the cue, filler, pronouns and generic verbs ("check", "look at", "pull up") are gone: two content terms ("Let's move the cache into the shared library"), or one after a choice or placement cue ("We'll go with Postgres", "The flag can be moved into staging"), or an id (`PROJ-12`, `#31`). Bare agreement like "Alright then, let's just do it." or "Yep, we'll go with that one." is not a proposal.
- **Status**: `agreed` when someone other than the proposer said yes, `contested` when push-back was left standing, else `proposed`.
- **Across visits**: two decisions of one topic on different visits that share few terms are a `split` (the topic is marked "split across visits"); one that repeats the earlier decision with more detail is a `refinement` ("refined across visits"); one that undoes it ("actually", "instead", "let's not") is a `reversal` ("reversed across visits").
- **Live**: `--live` reads the newest `~/Recordings/.live/*.jsonl` (`--into DIR`); `--follow` keeps `<start>.decisions.json` next to it current and prints each change once (`--json`: one event per line; `--once` exits after the call). Ids (`d-<seconds>`) stay put as the call grows. Code that wants the same events calls `decisions.ledger()` and `decisions.changes()` in `lib/decisions.py`.
- **Engines**: local by default (no model, no network). `--engine claude`, or `engine = "claude"` under `[decisions]` or `[summarizer]` in the workspace's `whosaid.toml` (the [action-items opt-in](#the-claude-engine-opt-in-cloud)), sends the transcript to Anthropic in one `claude -p` call; the script keeps only turn numbers that exist and quotes those turns itself, and any failure falls back to the local ledger (`engine_error` says why). `--follow` and the `whosaid_decisions` MCP tool are always local.

### A drafts outbox for agent-written chat messages: `whosaid drafts`

When several AI agents draft chat messages for you, they fight over the one browser tab, you
lose track of which session wrote which draft, and a draft goes stale as the work moves.
`whosaid drafts` keeps them offline until you stage them, one folder per draft under
`~/.drafts/<id>/` (`WHOSAID_DRAFTS_DIR` overrides): `draft.md`, `claims.json` and `draft.json`.
A draft is the plain message by default. Attaching a page (`--page` on `new`, `drafts attach`) is
opt-in, for content that really needs one (a design, a long list of values or steps); a draft with
no page verifies and stages the same way.

```bash
whosaid drafts new --to "Test Person" --topic "dns records"   # --page /abs/page.html: opt-in, see below
whosaid drafts stakeholders ~/meetings --topic "dns records" --repo ~/code/infra --path dns/
whosaid drafts claims <id> --file claims.json --ws ~/meetings   # claims, stakeholders, docs; prints said turns
whosaid drafts text <id> --file draft.md
whosaid drafts verify <id> --ws ~/meetings      # --recap-days N: how far back a recap reply's points are searched
whosaid drafts lint --all                       # the voice lint and the @mention check, read-only
whosaid drafts list                             # state and the session that wrote each one
whosaid drafts merge <into> <from> [<from> ...] --text-file merged.md   # fold rival drafts into one
whosaid drafts stale-check ~/meetings           # stakeholders said something new since verify?
whosaid drafts stage <id>                       # paste it into the Teams chat; nothing is sent
whosaid drafts unstage <id> --reason R          # you cleared the compose box by hand: back to verified
whosaid drafts stage <id> --replace             # the compose box already holds text: overwrite it
whosaid drafts stage <id> --siblings-apart      # other open drafts to this chat are kept apart on purpose (an outbox
                                                # sends each on its own): stage anyway; one already staged still refuses
whosaid drafts stage --all --queue              # every verified draft, oldest first, each in its chat
whosaid drafts mark-sent --check ~/meetings     # staged drafts you have since sent (and edits you saved)
whosaid drafts audit --staged-before 48h        # old staged drafts: sent edited, sent in another chat, or not sent?
whosaid drafts mark-sent <id> --message <mid>   # it went out as that message (edited, or in another chat)
whosaid drafts stage <id> --edit                # a sent draft's verified correction into Teams' Edit box
whosaid drafts html                             # review page of every open draft
```

- **Text color.** `draft.md` takes `**bold**`, `*italic*`, `` `code` ``, fenced code, links, lists and
  headings (a backslash before punctuation, as in `src/\*\*`, pastes that character literally, #290), plus Teams' text color and highlight as an inline span:
  `<span style="color:red">down</span>`, `<span style="background-color:marigold">ready</span>`, or both
  in one style. A value is a palette name (font: red, orange, yellow, neon, green, teal, blue, maroon;
  highlight: cranberry, pumpkin, marigold, forest, seafoam, lightteal, blue, lilac), a plain color name
  (a `yellow` highlight is marigold, `purple` text is maroon), a hex or an `rgb()`, and the stager pastes
  that slot's palette color (a hex goes to the nearest slot in CIE Lab, so a pure `#ff0000` lands on
  orange: say `red`). Any other HTML, a gray, a nested span, one across lines or in code stays literal
  text. After the paste the stager reads the colors back and stops (exit 1) when Teams dropped or
  changed one. `drafts send` accepts exactly those spans inside the editor, in any form Teams shows them
  (light or dark theme color, its recolor classes and variables, a highlight token), and refuses a send
  whose colored text runs differ from the draft's, slot for slot. The forms come from the Teams web
  client's own code and the jsdom suites; a compose box from a live Teams that refuses one is a bug to
  file.
- **Code blocks.** `drafts send` accepts a fenced block as the plain `pre` the stager pastes or as Teams'
  own editor block (language and `skipProofing` classes, `itemid`, `spellcheck="false"`, `<br>` line
  breaks, `&nbsp;` indents), and compares its text exactly: a lost line break or indent refuses.
- **Who wrote it.** `new` records the Claude Code session (`CLAUDE_CODE_SESSION_ID`, joined to
  the session registry for its name, cwd and pid) and a resume command. `show` prints it.
- **Claims first.** Each claim in `claims.json` has a `kind` (code, tech, people, status, said), a
  `verdict` (confirmed, refuted, unverified) and `evidence`. `verify` refuses a draft with an
  unchecked claim, a refuted claim not marked `dropped`, a confirmed claim without evidence, a
  confirmed tech claim without a doc URL, a confirmed claim whose evidence cites a search hit
  with `attribution_uncertain: true` (a turn whose speaker is in doubt, see
  [Short replies at turn boundaries](#short-replies-at-turn-boundaries)), no stakeholders, a
  stakeholder with no searched topics, or an em dash. It stamps a hash of the message, claims and pages; any later edit reads as stale.
- **What someone said cites the turn.** A `said` claim (who said, agreed or decided what) carries
  turn refs, not a paraphrase: `{meeting, t, quote}` for a meeting turn or `{message_id, quote}`
  for a chat or mail message (the index id or the raw Teams id). `verify` resolves each ref through
  the workspace index (`--ws`, else `WHOSAID_WORKSPACE`), takes the turn at exactly that time, and
  fails when the ref does not resolve, when the quote (3 or more words, matched fuzzily so ASR
  noise survives) is not in that turn, when an optional `speaker` on the ref did not say it, when
  every turn it cites is flagged `attribution_uncertain` in the index (a short "yeah, exactly" the
  diarizer split off at a turn boundary but could not place; the ref itself need not carry the
  flag, and one certain turn among the refs is enough), or when the claim cites only a summary (`commitments.md`, a live recap, items). `drafts claims
  <id> --file F --ws WS` prints the resolved turns, so you read the real words before the prose.

  ```json
  {"key": "p1", "kind": "said", "verdict": "confirmed", "text": "Sam asked for the old resolver to stay up",
   "evidence": [{"meeting": "2026-03-02-1000", "t": "00:02:05", "quote": "the old resolver stays up until march"}]}
  ```
- **A reply to a recap answers each point.** When the draft's chat is known by thread id and the
  recipient's newest messages hold a recap ("I heard: A, B, C, D. Does that match your
  understanding?", "to recap", a bullet list), `verify` splits it into points and searches each one
  over the meetings the recipient spoke in during the last `--recap-days` (14; the chat itself never
  counts). Every point then needs a claim with `"point": N` and `"stance"`: `agree` or `disagree` (a
  `said` claim citing the turn) or `skip` (the draft leaves it alone; refused when the draft names the
  point, as in "point 1" or "points 3 and 4", or shares its words). A `disagree` without a resolved
  turn fails, and so does citing the recap message itself. The failure lists the turns behind each
  point, so you see what supports the recipient before you tell them they are wrong; a passing verify
  returns them too (and `whosaid_draft_verify` returns them as `recap.points[].turns` either way).
- **Voice lint.** `verify` also checks the message shape with `lib/voice_lint.py` (plain rules, no
  model). Shape rules (more than one paragraph, a greeting opener like `Hi Sam,`, or an opener the message already implies (`heads up`, `can you review`, `FYI`, `quick question`, `just wanted to`), an `attached
  page` or `Thanks!` closer) fail verify when the workspace's `whosaid.toml` says so; the rest
  (over 47 words, "want me to" asks, banned words and characters) only print warnings. The
  workspace is `--ws`, else `WHOSAID_WORKSPACE`; with none, the default `warn` applies.

  ```toml
  [drafts]
  voice_lint = "enforce"   # enforce | warn (default: every hit is a warning) | off
  [drafts.voice]           # optional: voice_lint.py profile keys over the default
  banned_words = ["synergy"]
  ```

  A real exception gets a per-draft override with a reason, kept in `draft.json` and its history:
  `whosaid drafts verify <id> --voice warn --reason "..."` (`--voice clear` drops it). `lint
  [<id>|--all]` prints what verify would say without stamping anything (exit 1 if one would fail).
- **Who has opinions.** `stakeholders` ranks speakers by search rank on the topics with a
  90-day recency half-life (unnamed `SPEAKER_NN` voices skipped), plus who changed `--path` in
  `--repo` over the last six months. Read what the top people said before claiming what they want.
- **Staging last.** `stage` takes `~/.drafts/.outbox.lock`, refuses stale drafts and a second
  open draft to the same person, then runs the stager (the built-in one, or `WHOSAID_DRAFTS_STAGER`,
  see below) with `--chat NAME --md FILE [--attach PAGE ...]`, plus `--replace
  --only-these-attachments` on a restage, and `TEAMS_OUTBOX_LOCK` set. One draft per run with
  `--all`; `--all --queue` stages every verified draft, oldest first, each into its own chat's
  compose box, and stops at the first stager failure. `mark-sent` and `drop` close a draft (a soft
  delete: `list --all` still shows it).
- **Staging from an agent or the app.** The MCP tool `whosaid_draft_stage` (id, or `all` with an
  optional `queue`, `dry_run`, `replace`) runs the same `stage`, so an agent can stage a draft when
  you ask instead of handing you the command. The app's **Drafts** page (sidebar, Outbox) lists the
  open drafts with a count of ready ones, previews each message and any attached pages, and has
  **Stage in Teams** and **Stage all ready**. None of them sends: the stager never presses Enter or
  a send button, so you read the message in Teams and send it there.
- **Sending, explicitly and once (#250).** Off by default: `whosaid drafts send` and the MCP tool
  `whosaid_draft_send` refuse unless `WHOSAID_DRAFTS_SEND=1` is set where they run. It is a separate
  module (`lib/drafts_sender.py`); the stager's never-send guarantees are untouched. With the switch
  on, `drafts send ID --approved-by NAME --approval-words "..." --decision-id DID --expect-hash H --expect-thread-id TID`
  (or `--approval-file F`, JSON `{id, hash, threadId, words, by, decision_id}`) presses Send once, and refuses,
  with nothing pressed, unless all of these hold: the draft is staged with its current verified
  content and passes the gate; the approval record has the exact content hash and Teams thread ID shown
  with the approved draft (`content_hash` and `thread_id` from `whosaid drafts show ID --json`), and the
  approver, words and decision ID are non-blank. Drafts with multiple mentions also require the
  approved `mentions` array in order from `drafts show ID --json`. Pass it as JSON with
  `--expect-mentions`, as the MCP argument `expect_mentions`, or as `mentions` in the approval file.
  Approval words must use one of these forms:

  - `send`, `send it`, `send now`, `send N`, `send draft N`, or `send <exact draft ID>`. In these forms `N` is a number,
    or the whole label of the outbox card in the approval file (`186b`, `186z2`) when it has a `label`. It must be
    that card's own label: `send 186`, `send 186b` and `send 186c` name three versions of one draft. The approval
    flags and the MCP tool carry no card, so there `N` is a plain number. An approval file that has a `number` or a
    `label` needs `number` as an integer. With such a file, a draft ID that is shaped like a card label, or
    starts with one and a space (`187b`, `187 dns`), can't stand in for another card: use `send` or the card's label.
  - You can prefix one `yes` or `please` and append ` to <exact staged destination>`. For example, `yes send it`
    and, for a draft staged to My notes, `Send 20261201 to my notes`. Matching ignores case and
    differences in whitespace and normalizes quote characters and canonically equivalent Unicode
    spellings. Other phrasing, including a trailing question mark, is refused.

  The trimmed decision ID must never have approved a different draft. The draft must have no
  previous send attempt unless that attempt was recorded as aborted before a press. The recorded thread ID must be a real chat
  (a `19:` chat ID ending in `@thread.v2` or `@unq.gbl.spaces`, for example, or `48:notes`).
  Exactly one visible Teams page must have
  that chat's compose box open, as proven by the thread ID on its Send button. The box must match
  the staged text (whitespace aside), formatting, links, mentions and attachment chips.
  The sender holds its own file lock, verifies the compose box and Send button, then reads the send
  log again. It appends an `attempt` line with the approval to `<drafts dir>/.send-log.jsonl` and
  syncs it before saving the draft and pressing Send once. It then looks for an empty compose box
  and the message posted as yours. A durable attempt blocks retries after a crash. If saving the
  draft fails before the press, the sender reports that nothing was pressed and records an abort
  to let you retry after fixing storage. `--dry-run` runs the checks without input or attempt records.

  The CLI prints a final JSON line. Confirmed sends return exit 0 and `sent: true`, with `mid` set
  to the posted message's id when exactly one new copy is your last message (else `null`). A press
  that posted two or more copies returns exit 3, `sent: true`, `ok: false` and `posted N copies`. Refusals before
  any press return exit 1 or 2, `sent: false` and `result: "not_sent"`, with a boolean `retry` (#291)
  so a caller need not read the `error` prose: `true` means re-stage the same draft (no new approval)
  and send once more can work, since the page refused and not the draft (the chat is not open, the
  Teams page is missing or stayed hidden, the box's text, links, mentions or chips no longer match, the draft
  is verified but not staged, another stage or send holds the lock); `false` means stop, the same
  text, approval or setup is refused again (sending is off, usage, any approval or send-log problem,
  an unexpected element or class in the box, formatting or colors that differ while the text matches,
  an unknown error). A refusal with several reasons is `true` only when every one is. A box that
  differs while one of your messages already reads as the draft (sent by hand) is `false`, so a retry
  never posts it twice (so is any refusal to find the chat or channel again once its hidden tab was woken), and a retry that comes back refused again means stop. Unconfirmed receipts carry `retry: false`. An error after dispatch begins or a missing
  sender result returns exit 3 with `result: "unconfirmed"` and `sent: null`, including if the
  CLI catches SIGTERM or SIGHUP while delivery is uncertain. Check the chat before taking further
  action. A snapshot receipt additionally binds `app: "teams"`, `destination`,
  `bodyHash` (SHA-256 of the UTF-8 draft text), and ordered `attachments`
  (each with `name` and SHA-256 `hash`).

  Staging and sending both need a Teams page (a CDP target of type `page`). A background surface of
  another CDP type (`other`, for example) is never used, by design. The stager brings a hidden Teams
  tab forward. The sender sends from a hidden tab that an agent opened without moving anything on your
  screen, or else with the tab in front for at most 5 seconds; it refuses any other hidden tab. See
  [A hidden Teams tab](docs/fleet-snapshot-send.md#a-hidden-teams-tab).

  **Drafts kept outside this store.** An outbox with its own ledger stages with
  `whosaid drafts stage-file FILE` (JSON `{id, destination, threadId, body_file, attachments, mentions}`;
  stages only) and sends with `whosaid drafts send ID --snapshot --approval-file RECEIPT`, which reads the
  outbox's snapshot receipt, checks the body and attachment hashes again before the press, and never
  touches `~/.drafts`. `stage-file --app-only` stages only into the Teams desktop app (else exit 1,
  `reason: "no_app"`, nothing touched), and `stage-file --replace-if-box PREV` replaces the compose box only
  when it still holds the earlier stage `PREV` (else exit 1, `reason: "box_not_ours"`, nothing cleared; a full
  box without either replace flag is `reason: "box_not_empty"`). A staged result names its `surface` (`app` or
  `browser`) and `target` page id, which `drafts send --tab` takes (#302). A draft for people with no chat yet
  names `members` instead of `threadId` in both the stage file and the receipt: it stages into New message
  (`reason: "chat_exists"` when they already have a chat), and the send makes the chat once and names its new
  `thread_id` in the receipt. `whosaid teams find --members-file F --json` lists the chats you share with those
  people, with their members, from the Teams cache, so an outbox can reuse one instead (#315). A Teams channel post or
  a reply to one thread is named with `channelTarget`; this version refuses both (`reason: "structure_unseen"`)
  because a real channel's compose box has not been checked yet, and `whosaid drafts targets --json` lists what it can
  send to (#317). `whosaid drafts posted --thread T [--since ISO] [--body-file F [--mention NAME ...]]` checks, read-only
  from the Teams cache, whether your own post with that body is in the chat (`--mention` for a post
  staged with picker mentions, which the stager types first, #284). The contract and the
  output are in [docs/fleet-snapshot-send.md](docs/fleet-snapshot-send.md). `whosaid drafts arrived --thread T --since ISO --body-file F`
  (or `arrived ID`) answers the same question from the chat open on the Teams page, over read-only CDP:
  exit 0 arrived with the message id, 1 not found, 3 check the chat, 4 cannot tell (#280).
  `whosaid drafts delivered ID` (or `--thread T --since ISO --body-file F`) waits up to `--wait` seconds
  for either read-back, the app cache first (your self-chat included), then the open Teams page, and returns
  one verdict: `verified`, `message_id`, `server_time`, `source` (app or browser: the surface that
  confirmed it, so a read of the Teams app's own page is `app`), `via` (cache or cdp), `port` or a `reason`;
  exit 0 verified, 3 unconfirmed (#288, #307). A real send's row in the send log records where Send was
  pressed: `surface` (app or browser) and `port`.

  **Repairing the send log**

  1. Stop any running draft senders and pause callers that could start another. Leave `.send.lock`
     in place. The drafts directory is `WHOSAID_DRAFTS_DIR` if set, otherwise `~/.drafts`.
     From that directory, make a backup with `cp -p .send-log.jsonl ".send-log.jsonl.bak.$(date +%Y%m%d%H%M%S)"`.
  2. Locate the line number in the refusal or the `attempt_id` in a draft-save error. Use UTF-8
     and keep one JSON record per line. An unreadable line blocks all sends unless it is a single
     torn record with both IDs intact. In that case it blocks that draft and decision. Restore the
     line from a known complete copy if available. If you have confirmed nothing was pressed, you can remove just
     that line using an editor that preserves the remaining lines. A reported draft-save failure
     before the press is one such case. Keep the backup and all other records.
  3. If the press may have happened, check the chat and retain the attempt record. When you
     can identify the draft and decision, restore a complete attempt record to protect them from
     retry. The minimum record is `{"event":"attempt","id":"DRAFT_ID","decision_id":"DECISION_ID"}`
     with the actual IDs. Keep an ambiguous line in place if you can't establish which attempt it represents.
     Once repaired, use `drafts send` with the original approval arguments and `--dry-run` to verify
     the log and staged draft before resuming callers.
- **Correcting a message you already sent (#209).** A draft marked sent keeps the id of the
  message it went out as. Write the corrected message (`drafts text`, plus `drafts claims` for
  anything new, such as a link), `drafts verify` it like any draft, then `drafts stage <id> --edit`
  (MCP `whosaid_draft_stage(edit=true)`, or **Stage edit in Teams** in the app). The stager finds
  your message in the chat by its id, opens Teams' Edit on it, replaces the text (rich text, links
  kept) and stops: it never presses Enter and never clicks a save, Done or send control, so you
  check the edit and save it in Teams. It refuses a correction that isn't verified or changes
  nothing (a link-only change counts), a message it can't find or that isn't yours, and a message
  someone else answered since (`--allow-newer` to edit anyway; your own later messages only warn).
  A sent draft takes a new text, claims, stakeholders and docs, never pages or mentions (Teams
  can't change those on a sent message). Each staged edit is kept in the draft's `edits[]` (old
  text, new text, revision, `staged_at`), and `mark-sent --check` sets `edited_at` once the chat
  shows the edit: Teams' edit time from the desktop cache, or the new text on that message id.
  `whosaid teams sync` re-ingests a message Teams edited since it was ingested. `drafts edit-sent
  <id>` is an alias with the same gates, plus `--match-file` for a chat that isn't ingested.
- **Sent check and same-name chats.** `mark-sent --check` (and the already-sent check in `stage`)
  also reads a chat whose name is the recipient's plus a `(chat 1a2b3c)` suffix, the name the
  Teams cache gives a second chat with the same title (a group chat named like the 1:1).
- **Merging rivals.** Teams has one compose box per chat, so `stage` refuses a second open draft
  to the same person (`list` shows a `rivals` count per recipient). `drafts merge INTO FROM [FROM ...]`
  folds them into one: claims union by `key` (a key with a different verdict or evidence refuses and
  lists the clashes), stakeholders by `speaker` with their searched topics merged, pages, mentions and
  docs union, and the FROM owners become contributors of INTO. `--text-file` is the merged message;
  without it the texts are joined with a blank line and verify flags the extra paragraphs. Each FROM
  is closed as `dropped` with `merged_into` and a `merged` history event (`list --all` shows it);
  INTO gets `merged_from` (`show` lists it) and is stale until verified again. A FROM owned by another
  live session needs `--force`, like `drop`. `--dry-run` prints the result and clashes and writes
  nothing. MCP: `whosaid_draft_merge(into, from, text?, force?, dry_run?)`.
- **The built-in stager.** When `WHOSAID_DRAFTS_STAGER` is unset, `stage` uses `lib/drafts_stager.py`.
  It needs either the Teams desktop app or a Chromium browser started with `--remote-debugging-port`
  with Teams web signed in (port order below). A draft to two or more people (`"A, B and C"`), or any
  `--new-chat` draft, is opened with **New message**: it picks each person in the To picker and Teams itself
  shows the chat those people already have, else a new one (the stager tells them apart by the thread id and
  reports `"existing_chat": true` for the first). `drafts new --group-name NAME` starts a new group with that
  name even when the people already have one (Teams' **Add group name**). A rerun after a stage that stopped
  early reuses the New message it left open when its To field holds exactly these people (and its Group name
  box, if open, exactly this name); anyone else there still stops it. A compose box holding only invisible
  characters (U+200B, U+200C, U+200D, U+2060, U+FEFF) counts as empty, so it needs no `--replace`. Any other draft opens the chat by
  exact name (left rail, loading up to 3 more pages through the rail's **See more** control when the chat isn't
  among the visible rows, else search), and when neither has it, falls back to **New message** to that person
  instead of giving up. It pastes the draft
  as rich text, attaches any pages listed on the draft (none by default), and with `--replace` clears the box (`--only-these-attachments`
  also removes the attachments already there). Each `--mention NAME` becomes a real @mention at the
  start of the message, in order, before the body; a literal `@NAME` in the text is dropped so it is
  not doubled. When the @ list shows nobody for the full name, the first word of the name is tried alone; the person
  picked is always the one listed under exactly `NAME`, and two people listed under it stop the stage.
  Only the rows the list shows can be checked, so a person found that way is named in a warning
  and in the JSON line (`mentions_by_shorter_name`): check it is the right one before you send.
  It never sends (no Enter, no click on Send), prints a JSON line and leaves the chat
  focused. Keep your hands off Teams while it stages: mentions take seconds each, and an Enter or Send
  from you sends whatever is in the box so far. It says so on stderr and in a macOS notification
  before it types (`WHOSAID_STAGER_NOTIFY=0` turns the notification off), and it re-reads the box
  between steps: an emptied box stops it with `compose box emptied mid-stage; check the chat, it may
  have been sent`, and a box someone typed in during a mention stops it with that text left alone.
  Check the chat then; don't stage the draft again on top of a sent stub. With
  `--edit`, a paste the edit box shows late is re-read for a moment before it counts as failed.
  Set `WHOSAID_DRAFTS_STAGER` to your own command to stage into another chat app.
- **Staging into the Teams desktop app.** The app is a WebView2 (Edge) host, and it only speaks CDP
  when it is started with a debugging port. `whosaid teams launch [--port N] [--check] [--force]
  [--wait S]` quits Teams and relaunches it with `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=N`
  (default 9333) in the background (`open -g`, so it never takes your focus), and refuses while the mic is open (you may be in a call); `--check` only reports
  whether the port answers, `--force` skips the mic check, `--wait S` is how long to wait for the port.
  The same by hand:

  ```bash
  osascript -e 'quit app "Microsoft Teams"'
  open -g -a "Microsoft Teams" --env WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=9333"
  ```

  MCP: `whosaid_teams_launch` (params `port`, `check_only`, `force`). Two ports, so the app and your
  everyday browser can both be up: `WHOSAID_TEAMS_CDP_PORT` is the app's (default 9333) and
  `WHOSAID_CDP_PORT` is an explicit port to use (`--cdp-port N` on `drafts send` beats it). Stage and
  send pick the endpoint in this order:
  1. `--tab ID`: the endpoint that lists that tab. An explicit port is tried first; when it doesn't list
     the tab, the app port and the browser port are tried, with a stderr note (`tab ID is not on DevTools
     port N; using port M`). The read-back (`drafts send --dry-run --tab`) and `drafts arrived --tab`
     follow the same rule.
  2. An explicit port (`--cdp-port`, else `WHOSAID_CDP_PORT`): used as is (app mode when it is the app's
     port and answers as `Edg/`).
  3. The Teams app on its port (default 9333), if it answers as `Edg/` (app mode).
  4. The app's port is down: the stager starts or relaunches the app with its DevTools port
     (`whosaid teams launch`, which never quits Teams while its mic is in use, so never during a call) and
     waits up to `WHOSAID_TEAMS_RELAUNCH_WAIT` seconds (default 30). `WHOSAID_TEAMS_RELAUNCH=0` turns this
     off. `--app-only` also tries the relaunch before it gives up with `no_app`.
  5. The browser on `WHOSAID_BROWSER_CDP_PORT` (default 9222). The fall is never silent: stderr says
     `no Teams app on DevTools port N; using the browser port M`, and why the relaunch didn't happen.
  If the app port answers as something else (a browser you started there), it prints `port N is held by
  <Browser>, not the Teams app; using the browser port`. In app mode the stager picks the chat window
  among the Teams pages (title `Chat | <name>`, else any `Chat |` window, else the page that has the
  search box) and never opens a tab; with no chat window it exits 1 "Teams app is up but no chat window
  found". In browser mode it takes the first Teams page, else opens one, as before. A `--tab` that is
  there but is not a Teams page says so with its port, type and host (`tab T on DevTools port N is not a
  Teams page (page, teams.live.com)`), instead of "no Teams page T".
- **Diffing the Teams web and desktop compose boxes.** The stager drives both, and their compose
  footers differ (an older desktop app build named its collapsed compose controls `sendMessageCommands-*`,
  Teams web `newMessageCommands-*`, which the app uses too since 2026-12; the app adds a notice box). `whosaid teams compose-dom capture
  [--port N] [--target T] [--out F]` reads one open compose footer, read-only: one page socket that
  sends only `Runtime.evaluate`, nothing typed, clicked or focused, and it never opens a chat (with
  none open it exits 1). Port: `--port`, else `WHOSAID_TEAMS_CDP_PORT`, else 9333 (the app); pass
  your browser's port for Teams web. The capture is a skeleton (tag, `data-tid`, role,
  contenteditable and flags per node; no text, nothing inside the editor, aria-labels only for plain
  control names like Send, `data-tid` suffixes that hold an address or a file name cut to `*`, and any word of a control's name that is
  not on the `UI_WORDS` list, a person's, a channel's or an id's part included, printed as `?`) plus
  what each stager selector (`EDITOR_SEL`, `ATTACH_SEL`, `SEND_GUARD`, `CHIP_SEL`,
  `CHIP_REMOVE_SEL`, `MENTION_SEL`, `PREVIEW_REMOVE_SEL`) matches in it, computed in the page.
  `compose-dom capture --channel` reads an open channel or thread instead: the elements around every compose
  box, its controls and each message's attributes, with channel and message ids as `channel#1` and
  `message#2`, so it shows which attributes agree and never an id. A person reads each capture file from start to
  end before it leaves the machine it was made on.
  `whosaid teams compose-dom diff WEB.json DESKTOP.json [--expect PAIR] [--json]` lists each
  selector that matches differently on the two sides and the `data-tid`s only one side has. It exits 1
  when the editor, Attach or Send is not exactly one control on a side (a match that only wraps another,
  like the toolbar labelled "Send" around the Send button, is not counted; #285), or with
  `--expect expanded|collapsed|collapsed-live` when the diff moved from
  `test/fixtures/compose-dom-diff/baseline.json`. A bare skeleton (an older probe with no matches) or a
  capture from before 1.70.1 is matched in jsdom with today's selectors first (needs bun and the DOM
  tests' jsdom; without them it exits 2). `test/compose_dom_diff_test.py`
  runs the same check offline on committed skeletons (Teams web from a peer box, the app from
  `test/fixtures/teams-desktop-compose/footers.json` and a live capture,
  `test/fixtures/compose-dom-diff/desktop-live-collapsed.json`), so a selector edit or a new capture that changes
  either side fails with the selector that moved.
- **The call's live transcript panel as a source (#242).** With live transcription on in a Teams
  call in the desktop app (started by `whosaid teams launch`), `whosaid teams transcript-live --jsonl`
  polls the panel rows (`[data-tid^="transcript-chat-message-"]`) every `--interval` seconds (default 2)
  and prints each row once, deduped by row id: `{"id","at","speaker","text","final"}`. A status change
  prints once as `{"status","at"}` (`ok`, `panel closed`, `window not found`), and a poll that shares no
  row with what was already read prints `{"gap","at","after","before"}`: the list is virtualized, so rows
  that scroll past between polls are lost and the gap says so. The newest row is held until its text
  stops changing (`--no-settle` turns that off); `--once` prints every row in view and exits. It is
  read-only: the CDP wrapper it uses refuses everything but `Runtime.evaluate`. Caveats: `speaker` is
  usually empty (the app shows the author on some rows only), so the recorder's diarization stays the
  source of truth for who said what; the panel closes on a rejoin (status `panel closed`); page ids
  change across rejoins, so the call window is found again on every reconnect, by `--title SUBSTRING`
  or else the page that shows a call, never by a cached id.
  `whosaid teams open-transcript [--title T] [--dry-run]` (MCP: `whosaid_teams_open_transcript`) is
  the one action: it clicks only the control that shows the panel, by exact name from an allow-list
  (`Show transcript`, or the call's `More` menu and its `Record and transcribe` submenu on the way to
  it). Before every click it hit-tests the point and refuses the control there when any of its labels
  matches a deny-list (stop, leave, hang up, mute, unmute, end, turn off, hide, close, start recording,
  camera, share, ...), so Stop transcription, Leave and Mute are never clicked even if a name drifts
  onto them. It never sends a key, and it is refused (exit 3) when the panel is already open, so it
  never toggles it shut. Exit codes: 0 opened, 3 already open, 4 refused by the lists, 5 no call window
  or control, 6 port down. The panel container, the hang-up probe and the control names are unverified
  against a live call (the row selectors are from one).
- **One owner at a time.** Changing a draft another live session owns is refused without
  `--force` (or `force=true` over MCP): ask that session instead. A draft whose session is gone
  is adopted by whoever changes it next.
- **One draft per person.** `new` to someone who already has an open draft joins it: same id,
  you become a contributor who may write it, and your text becomes a new revision. Merge your
  points in instead of starting a rival message. A merged draft may run past the word limit
  (verify skips that warning on it unless `[drafts] always_merge = false`), since you review it
  before sending. `--new` and `--supersedes ID` always make a second draft, and a draft already
  marked sent is never joined.
  `--mention NAME` records who to @mention; it is passed to the stager as `--mention`.
- **Recipients can change in place.** `drafts recipients ID --to "Alice Adams, Bob Brown"
  [--new-chat|--no-new-chat] [--thread-id ID]` (MCP: `whosaid_draft_write` with `to` / `new_chat`)
  moves a draft to other people instead of a new draft plus a close. The draft is stale until the
  next `verify`; the old chat's thread id is dropped (then found again from the Teams cache) unless
  one is passed. It is refused on a sent draft, on a staged one (clear its compose box and `unstage`
  first), and when another open draft already goes to the new recipients (merge instead).
- **Every @Name in the text is a real mention.** `verify` reads each `@Name` in the prose (code spans,
  code blocks, mail addresses and URLs aside) that `mentions[]` doesn't cover and adds the full name
  it resolves to: a chat member by full name (the names in `to`, plus the Teams cache roster of the
  chat), a known person by full name (any cached roster, the enrolled speakers), or the one chat member
  with that first name (`@Wren` in a group with one Wren). Anything else fails verify, naming the
  literal and the fix (`drafts mentions <id> "Full Name"`, or backticks when it isn't a person); two
  members sharing the first name fail too. `lint` reports the same without writing. `stage` rechecks
  and refuses a draft whose text holds an @Name `mentions[]` lacks (one verified before this check:
  re-verify), and the stager itself exits 2 before touching the browser on any leftover @Name, so an
  @mention never pastes as plain text.
- **A mention never garbles the text.** Mentions are typed first and each `@Name` is removed from where it
  stood, so `verify`, `lint`, `stage`, `stage-file` and `drafts send` of a stored draft refuse two shapes and say what to change: a listed
  name that is also in the text as a plain name (it would post twice), and an `@Name` with other words or
  list markup before it (it would be cut out of its sentence). Put the `@Name` at the start, or drop the
  plain name. A plain first name alone is not caught; a listed name that is one word counts wherever that word stands. The text is never changed for you.
- **Every revision kept.** Each text change is saved under `revisions/` with who wrote it.
  `show <id> --rev N` prints one, `diff <id> [--from N --to M]` compares two.
- **Reads the chat first.** With a workspace of ingested chats (`whosaid teams ingest`),
  `stage` prints the last messages with that person and skips a draft that already appears
  there as your message. `mark-sent --check` marks staged drafts sent the same way, and the
  watcher runs that check after every Teams sync, so the outbox closes itself after you send
  (`[drafts] auto_sent_check = false` in `whosaid.toml` turns it off). `drafts new` checks too
  before it joins a staged draft, so a message that already went out is never built on.
  `mark-sent ID` (by hand) still looks the message up in the chat (`--ws`, else
  `WHOSAID_WORKSPACE`) and keeps its id; `mark-sent --check --backfill` records it for older
  drafts closed by hand without one. Sent, dropped and edited events record who did it.
- **A send that was edited or went elsewhere.** The checks above only read the draft's own chat.
  `drafts audit [ID | --staged-before 48h] [--json] [--ws WS]` reads every chat (the ingested
  chats and the Teams desktop cache) for your messages since the draft was first staged and
  scores each against the draft: the whole-text ratio, which sentences were kept or dropped,
  and shared links, `#123` refs, commit shas and code spans. One verdict per draft: `sent`,
  `probably sent, edited`, `sent elsewhere` (with the recipients in that chat and not), or
  `not sent` (the chats searched, your last message in the target chat, and a caveat when the
  cache has no messages in that chat since staging, so a send from another device can't be ruled
  out). A message that is another draft's recorded send (or another staged draft's text, word for word, in
  that draft's chat) is excluded and named. `audit` never
  closes a draft: `mark-sent ID --message MID` records the one you pick, with its chat, and
  refuses another draft's send. `stage` on a `--new-chat` draft whose text already went out in
  some chat refuses unless `--force` (or `--replace`).

`whosaid drafts sweep [ID ...] [--to NAME] [--ws WS] [--offline] [--json]` is the outbox's hygiene
report, read-only (it never adopts, drops or saves). Per open draft:

- **orphaned**: the owner session is gone: no pid, a pid that isn't running, a pid the session
  registry now gives another session, or a process that started after the owner was stamped (pid reuse).
- **fact_stale**: the text or a claim that isn't dropped presumes a PR or ticket is still pending
  ("once #N lands", "#N is open with 2 approvals") when it already merged or closed, or presumes done
  when it is open. PRs are looked up with your `gh` (`gh pr view`, 15 s timeout, once per ref per run);
  a bare `#N` takes the repo of a PR link in the same draft, else `[drafts] default_repo`. Tickets match
  `[drafts] ticket_pattern` and are looked up with `[drafts] ticket_state_cmd` (`{id}` is replaced; it
  prints a state). A ref it can't look up is listed under `unchecked_facts`, never as fresh; `--offline`
  skips every lookup.
- **aged_out**: open longer than `[drafts] open_ttl_days` (default 7) since its last change.
- **rivals**: other open drafts to the same person (case and punctuation folded), why `new` didn't join
  them (`--new`, `--supersedes`, a different spelling, or inferred from history for older drafts), and the
  `whosaid_draft_merge` call (plus the CLI line) that folds them into the newest one.

`new` now records why it didn't join (`join_skipped` on its `new` event), and `stage`'s refusal of a
draft with rivals names the reason and the `whosaid_draft_merge` call.

Agents use the same outbox over MCP: `whosaid_draft_new`, `whosaid_draft_write`,
`whosaid_draft_verify`, `whosaid_draft_close`, `whosaid_drafts`, `whosaid_draft_stakeholders`,
`whosaid_draft_stale`, `whosaid_draft_sent_check`, `whosaid_draft_audit`, `whosaid_draft_sweep`: create, read (with `rev`
and `diff`), update and close. `whosaid_draft_close` takes `message` (the `--message` above). `whosaid_draft_verify` takes `voice` and `reason` for the override and
`recap_days` for a recap reply, and returns `voice_warnings`, `said` (each said claim's resolved
turns) and `recap` (the per-point turns, also on `ok=false`); `whosaid_drafts(action="lint")` is the read-only lint.
`whosaid_draft_stage` stages (and with `edit=true` loads a correction into Teams' Edit box);
`whosaid_draft_send` (off unless the server runs with `WHOSAID_DRAFTS_SEND=1`) presses Send once on
a staged draft, only with the user's approval record (`approved_by`, `approval_words`,
`decision_id`, `expect_hash`, `expect_thread_id`, all required to send).

### Enroll from an existing recording

Already have a clip of the person speaking? Skip the mic and cut a reference straight from it:

```bash
whosaid enroll Alice --from meeting.m4a --ss 3:20 --t 20   # or --to 3:40
```

## Meeting workspaces

One-off transcriptions are files; a recurring meeting series is a corpus. The meeting-workspace
layer gives that corpus a home: every recording is transcribed into a dated folder, each meeting
can carry generated action items and dev commitments, and one roll-up produces the index, the
audit, a living action-item list, and the dev-commitments corpus across all of them — still
entirely offline.

### `whosaid ingest` — a batch into dated folders

```bash
whosaid ingest weekly/*.m4a --into ./meetings --folder-by created \
  --tz America/Los_Angeles --action-items
```

Every file is transcribed with the full set of `whosaid <audio>…` flags passed through, into
`meetings/YYYY-MM-DD-HHMM/`. The timestamp comes from the recording's own container
`creation_time` rendered in `--tz` (default UTC), falling back to the file's mtime — so folder
order reflects when meetings actually happened, not when you got around to copying the files.
Ingest is idempotent by source sha256: re-running a batch never re-transcribes or duplicates a
recording.

With `--action-items`, each meeting also gets an `action-items.md`. Generation is pluggable: the
hook command receives the speaker-labeled transcript on stdin, plus `WHOSAID_SPEAKERS` and
`WHOSAID_TRANSCRIPT_PATH` in its environment, and whatever it writes to stdout becomes the
markdown. Pass it per-run with `--hook CMD`, or set `WHOSAID_ACTION_ITEMS_HOOK` once. With no
hook, a skeleton is written instead and everything stays offline. Example hook — illustrative
only; any command that turns stdin into markdown works:

```bash
#!/bin/sh
# Drafts action items with a local Ollama model.
ollama run llama3.2 "List this meeting's action items as markdown bullets (Owner: task):"
```

You no longer need a hook to get a real draft: `--engine ollama` (or the default `--engine
auto`, which uses Ollama when it is running) turns on the built-in summarizer described in
[Action items drafted by a local model](#action-items-drafted-by-a-local-model); `--engine claude`
is the opt-in cloud alternative. `--engine`
implies `--action-items`. Add `--index` and, once every file is in, ingest runs
`whosaid roll-up <ws> --action-items` and `whosaid index <ws>` for you, so the new meetings are
searchable in the same command:

```bash
whosaid ingest weekly/*.m4a --into ./meetings --engine ollama --index
```

With `--commitments`, each meeting also gets a `commitments.md` — the first-person commitments
*you* made in it (see [Dev-commitments](#dev-commitments)). Roles set once via
`whosaid relabel --role` decide whose cues count: tag your own voice `self` (and your manager
`boss`), and the extractor tracks what you promised, ranking boss-requested items higher.
`--min-words N` tunes the fragment filter for the run (fragments such as "I'll do that" are
dropped; default `[commitments] min_words`, else 2; 0 disables).

### `whosaid roll-up` — index, audit, and the action-item corpus

```bash
whosaid roll-up ./meetings --action-items
```

- **Coverage index** — `_INDEX.md` holds one row per meeting (created date, duration, and whether
  it is transcribed, diarized, and has action items), plus a nothing-missing audit that flags
  orphan directories and stale manifest entries, and a recurring-topics section that surfaces
  themes appearing across meetings. Once any dev commitments exist, a one-line open/total count
  section is appended too. Both output paths are overridable with `-o` and
  `--action-items-out`.
- **Action-item corpus** — with `--action-items`, `_ACTION-ITEMS.md` deduplicates items across
  meetings (by text similarity; threshold `--similarity-threshold`, 0.5–1.0, default 0.82) and
  groups them by owner, then status. Ids are stable (`AI-001`… and never renumber), each item
  carries `first_seen`/`last_seen` dates and its occurrence list, and open/ongoing/resolved
  statuses survive re-runs — so the corpus reads as living history across the series, not a
  per-meeting snapshot. Items can carry a free-form type, rendered in parens after the status,
  and pairs scoring just under the threshold are surfaced in a _Possible duplicates (review)_
  section at the end.
- **Dev-commitments corpus** — each meeting's `commitments.json` (from `ingest
  --commitments`) folds into `_COMMITMENTS.md` automatically whenever any exists: stable
  `CM-NNN` ids that never renumber, the same 0.82 text-similarity dedupe and 0.10 near-miss
  review band, grouped by status then speaker, with `**[boss]**` marking boss-requested items.
  Hand edits in `_COMMITMENTS.md` (mark one `done`, retitle, merge via `(merged CM-NNN)`) fold
  back on the next roll-up, exactly like the action-item corpus. The fold applies the same
  `[commitments] min_words` fragment rule as extraction, so per-meeting files written before
  the filter (or by a hook) never put "I'll do that" into the corpus: skipped entries are
  listed under _Dropped fragments (review)_ and kept in `_commitments.json` as `dropped`;
  `CM` items already in the corpus are never touched.
  Roll-up refolds only the meetings whose commitment inputs changed (`commitments.json`,
  `action-items.md`, `*.speakers.txt`, roles) or that are new or gone, so a small Teams delta
  takes seconds; it logs `refolding N changed commitment folder(s): ...` and, on a long fold,
  `folded N/M commitment folder(s)` every 25 folders. Ids and hand edits stay put, and the
  fields a removed line contributed (cue, boss priority, requester) are re-derived from what
  is left. A `[commitments]` change in `whosaid.toml` still refolds every meeting.
- **Personal worklist** `_WORKLIST-<Owner>.md`: whenever a commitments corpus or owner-attributed
  action items exist, roll-up also writes the owner's open items ranked into P1/P2/P3 (see
  [Dev-commitments](#dev-commitments)). The owner is `--owner NAME`, else the `self`-roled
  speaker, else `[workspace] owner`; `--all-owners` writes one file per participant. It is a
  regenerated view, never reconciled: edit the corpora, not the worklist.

Dedupe is text similarity (difflib, the `--similarity-threshold` above) and, when a local
Ollama answers on `127.0.0.1` with `[search] embed = true`, also embedding cosine: two texts
match when either the difflib ratio or the `[search] embed_model` cosine clears its threshold
(`[commitments] embed_threshold`, default 0.90), so "I'll write the rollout runbook for the
platform team" and "for the platform team write the rollout runbook" fold into one item. No
Ollama, `embed = false`, or a non-loopback URL means difflib only, with one log line saying so.

Roll-up is incremental and append-only by default: re-running with nothing new writes nothing.
`--rebuild` is the escape hatch — it resets the manifest and corpus and regenerates both from the
folders on disk.

State is plain JSON in the workspace directory — `_workspace.json` (the manifest; it points at
the dev-commitments corpus via `commitments_corpus`) and `_action-items.json` (the corpus; it
also records the `similarity_threshold` in effect), plus the parallel `_commitments.json`.
All are safe to read and hand-edit — marking an item `resolved` by hand is the intended way to
close one the extractor phrased wrong. Hand edits made directly in `_ACTION-ITEMS.md` (and,
same contract, `_COMMITMENTS.md`) are folded back on the next roll-up and survive re-runs:
statuses, types, retitles, and `(merged AI-NNN)` merge annotations (the merged item stays at
its id, rendered collapsed as `[merged → AI-NNN]`). Only `--rebuild` discards them. `--index`
runs `whosaid index <ws>` right after the roll-up.

### Upgrading to 1.11: reprocess older meetings

v1.10 fixed two diarizer faults: short fragments inflated the automatic speaker count, and
recordings under 15 minutes ignored `--speakers N` and undercounted. Meetings processed before
that keep their old speaker split, and their action items and commitments inherit it (a phantom
"speaker" owns items, or two people are merged into one). `whosaid reprocess` re-diarizes them
without re-running Whisper.

```bash
whosaid reprocess ./meetings --dry-run     # 1. what would change; touches nothing
whosaid reprocess ./meetings               # 2. re-diarize the flagged meetings (or --all)
$EDITOR ./meetings/_ACTION-ITEMS.md        # 3. review the refolded corpus
```

- **The detector (`--dry-run`).** It reads each meeting's `<base>.diarization.json` and prints
  findings per meeting. `likely`: `brief-fragments` (an auto count that includes a cluster made
  only of turns under 2 s) and `short-hinted-undercount` (audio under 900 s, `--speakers N`
  hinted, fewer than N found), and `bound-pinned` (a `--max-speakers` bound, or `max_speakers`
  in `whosaid.toml`, set a saturated auto count to the bound instead of capping it; fixed in
  v1.11.2). `possible`: `short-whole-file` (audio under 900 s, auto count,
  no count estimate; a v1.10 `--no-chunk` run looks the same) and `ref-order` (two or more
  `--ref` voices matched, which were assigned in argument order before v1.10). Sidecars written
  by v1.11.0 or v1.11.1 are checked for `bound-pinned` only; v1.11.2 or later are never
  flagged. With no `MEETING` and no
  `--all`, `reprocess` takes exactly the meetings with a finding; `MEETING` names (folder
  names) or `--all` override that.
- **No ASR.** Each meeting is re-run as `whosaid transcribe --reuse-asr`, which reuses the
  existing `<base>.json`. Diarization takes seconds to a minute per meeting. Regenerating action items runs
  the summarizer once per meeting, and the `claude` engine is a cloud call per meeting (see
  [The claude engine](#the-claude-engine-opt-in-cloud)); `--engine E` and `--hook CMD` choose
  the summarizer as in `ingest`. `--no-items` skips regenerating action items and commitments.
- **Speaker counts.** The flags a meeting was first diarized with (`--speakers N` or the
  `--min/--max-speakers` bounds, recovered from the sidecar's `detect_mode`) are reused unless
  you pass `--speakers`, `--min-speakers`, `--max-speakers`, or `--expected-speakers`, which
  replace them. Expected-speaker names are not recorded in the sidecar, so they are not
  recovered. `--match-threshold X` sets the registry match threshold.
- **Preserved.** `relabel --no-save` labels carry over to the new clusters by segment overlap.
  A role is never re-applied for a name the registry already knows. Then `reprocess` runs
  `whosaid roll-up <ws> --action-items --refold MEETING=<backup>/action-items.md` for each
  regenerated meeting, so corpus ids (`AI-NNN`/`CM-NNN`), hand-set status, and hand-edited titles
  survive while owners follow the new speaker labels.
- **Backups and restore.** Before touching a meeting, `reprocess` copies its
  `<base>.speakers.txt`, `<base>.speaker-cards.txt`, `<base>.rttm`, `<base>.diarization.json`,
  `action-items.{md,json}`, and `commitments.{md,json}` to
  `<ws>/_reprocess-backups/<meeting>/<UTC timestamp>/`, and restores them itself if a step
  fails. To undo a run you did not want, copy those files back into the meeting folder, then
  run `whosaid roll-up <ws> --refold MEETING` (a plain roll-up skips already-folded meetings). The `_`-prefixed folder is
  skipped by roll-up and workspace scans; delete it when you are satisfied.

On 8 synthetic meetings first processed by v1.8.2 (ground truth known), the total absolute
speaker-count error went from 11 to 6, and the two meetings run with `--speakers N` went from 2
speakers found (of 5 and of 3) to exact. Whisper was skipped in 8 of 8, and a `--no-save` label,
a hand-set `done`, and a hand retitle all survived the refold with ids unchanged.

The MCP tool `whosaid_reprocess` wraps the same command; its `dry_run` defaults to true.

### `whosaid teams ingest` — Microsoft Teams chat, no audio

Many decisions and commitments are made in Teams chat, not in recorded calls. `whosaid teams
ingest` adds a chat export to the same workspace. There is no diarization and no Whisper, because
every message already names its author.

```bash
whosaid teams ingest teams-export.json --into ~/meetings --tz America/Los_Angeles --self Alice_Example
whosaid roll-up ~/meetings --index
```

The input is the output of the browser scraper in
[`contrib/teams-scraper/`](contrib/teams-scraper/README.md). That can be its `raw_by_chat` map,
a flat list or NDJSON of `{chat, author, ts, epoch, text}` records, or the same records with
`timestamp_iso`/`epoch_ms`. The scraper's README also covers how to run it and the Teams web DOM
contract it depends on. Ingest writes one dated folder per chat per local
day (`YYYY-MM-DD-HHMM`, where the time is that day's first message). Each folder holds:

- `teams.speakers.txt`: `[HH:MM:SS] Speaker: text` turns, stamped with the local time of day.
- `teams.diarization.json`: the provenance sidecar. `source.kind` is `"teams-chat"`, and each
  segment keeps the message's exact `epoch_ms`.

Search, the graph, commitments and the worklist all read `teams.speakers.txt` the same way they
read a recording's transcript. A search hit's `file` is `teams.speakers.txt`, and `whosaid graph
<ws> meetings --kind teams-chat` (or the `kind` argument of the `whosaid_meetings` MCP tool)
tells chat days apart from recordings. A folder with no audio takes its `created` time from the
sidecar's `source.creation_time`. The roll-up audit treats it as text-only rather than flagging a
missing transcript.

Map Teams display names to the names you use elsewhere, and give people roles, in `whosaid.toml`:

```toml
[teams.names]
"Doe, Jane (Vendor, consultant)" = "Jane_Example"

[teams.roles]
Jane_Example = "boss"
```

Unmapped authors keep their display name. When a role is not set in `[teams.roles]`, it comes
from the voice registry's role for the same name. `--self NAME` overrides both. Re-ingesting an
overlapping export is safe: messages are deduplicated on `epoch_ms` and merged into the existing
folder, and `--dry-run` shows what would be written.

### `whosaid teams live`: Teams chats live from the desktop app's cache

The new Teams desktop app keeps recent chats in a local Chromium IndexedDB store. whosaid reads a
copy of it, so messages show up seconds after they arrive. There is no network call (nothing to
throttle or rate-limit), no Graph permission and no browser automation. The store only holds what
the app has synced (recent chats and the ones you opened lately), so `teams ingest` of a scraper
export stays the backfill path.

```sh
whosaid teams live                         # newest messages from every chat, last 2 hours
whosaid teams live --chat "release" --since 3d --limit 20
whosaid teams live --since 1w --text "crane order" --from bob   # every message looked at, then the newest 50
whosaid teams chats --since 7d             # conversations, newest first, with the last message
whosaid teams find --members-file m.json --json   # chats you share with these people, with their members
whosaid teams channel-newest --channel 19:...@thread.tacv2 --json   # newest message id and time of one channel
whosaid teams channel-newest --channel 19:...@thread.tacv2 --root 1765300000456 --json   # or of one thread in it
whosaid teams sync ~/meetings --dry-run    # what would land in the workspace
whosaid teams sync ~/meetings              # write cache messages the workspace lacks
whosaid teams cache-status                 # where the cache is, when Teams last wrote it, whether it holds chats
```

`--text` keeps messages that hold all of its words (`order` also finds `orders`, not `border`) and `--from` those by one person (`me` is you). Both look at every
message in the time window before `--limit` (default 50, `0` for all) picks the newest. When messages are left out, a
line such as `SHOWN 50 of 81 messages; 31 OLDER LEFT OUT` stands above and below them (with `--json` it goes to stderr,
and `total` beside `count` says the same).

`--json` on each gives machine output (`teams live` messages carry `account`, the signed-in account
they were read for, as `teams:<tenant>/<user>`; left out when the store doesn't say); `--since` takes `90m`, `2h`, `3d`, `1w` or an ISO time.
Inline images stay `[image]` (or `[image: alt]`) in the text. With `--json`, a message that has some
also carries `attachments` (the plain text output copies the same files but does not list them), one entry per image in message order:
`{"kind": "image", "path", "mime", "size", "source_id", "url", "alt"}`. `source_id` is the image's
AMS object id (or Graph `hostedContents` id) and `url` its https source (`null` for an inline
`data:` image: bytes never go in the JSON). When the app's service worker cache
(`EBWebView/WV2Profile_tfw/Service Worker/CacheStorage`, or `WHOSAID_TEAMS_IMAGE_CACHE`) holds the
image, it is copied read-only to `~/.cache/whosaid/teams-images/<sha256>.<ext>` (mode 600), and
`path`, `mime` (png, jpeg, gif or webp) and `size` describe that copy. Otherwise all three are
`null`, and nothing is fetched from the network unless you ask. The key is left out when a message has no images or files.

On a Mac, an image with an AMS object id that is not there is also looked up in the new Teams app's HTTP disk cache
(`~/Library/Containers/com.microsoft.teams2/.../WV2Profile_tfw/Cache/Cache_Data`), read-only. The first look reads the
header of every entry, 5 seconds at most per run, and remembers which entry holds which image in
`~/.cache/whosaid/teams-image-index.json` (object ids and entry names only), so later runs are fast. A missing or
unreadable folder just leaves `path` at `null`. Setting `WHOSAID_TEAMS_IMAGE_CACHE`, or reading another store than the
Mac app's, turns this second look off.

Each file attached to a message adds one more entry after the images:
`{"kind": "file", "name", "type", "path": null, "mime": null, "size": null, "preview"}`. `type` is the file's
type as Teams gives it, lower case (`pdf`), or `null`. The file itself is not in the app's cache, so `path` is always `null` and no link is given. `preview` is an
image entry like the ones above for the picture Teams shows of it (image files have one), else `null`; it is never
fetched, also not with `--fetch-images`. The name is cleaned first: one line, no control characters, `(` and `)` for
square brackets, 120 characters at most. Plain `teams live` prints `[file: name]` after the text.

A message that is only a file has the text `[file: name]` (the first 20 names) and `"file_only": true`. It counts as a new message for
`whosaid drafts`, but never as a draft's own text, and `teams sync` leaves it out: a file name is not something the
person said, so it stays out of search, commitments and suggested replies.

`--fetch-images` (off by default; `fetch_images=true` on the MCP tool) also fetches each image the
cache lacks through the running Teams app's DevTools port (`whosaid teams launch`; `--port`, else
`WHOSAID_TEAMS_CDP_PORT`, else 9333). It is read-only: one page socket that sends only
`Runtime.evaluate`, which looks in the app's service worker cache and then makes a GET with the
app's own session. Nothing is typed, clicked or sent. Only https URLs on Teams image hosts are
fetched (`WHOSAID_TEAMS_IMAGE_HOSTS`, a comma list, replaces that list), each image in at most
15 s and a run in at most 90 s. A fetched image lands in the same `teams-images` dir under the
same rules, and `--json` adds
`images_fetch: {port, attempted, fetched, failed: [{url, error}], error}` (`error` when the port
or page is out of reach; then every `path` the cache could not fill stays `null`).
`sync` writes the same chat-day folders as `teams ingest` (scraper `teams-local-cache@1`) and
passes only message ids the workspace does not have, so folders an earlier scrape wrote are
merged into, not duplicated. Chat names come from `[teams.chat_names]`, else the folders already
in the workspace (matched by chat id or message id) while that name still fits the chat's real
participants, else the Teams left-rail name (topic, the other person for a 1:1, or the first names
of the group's members from its roster, not only of those who posted). A 1:1's name must name the
other person of its id, and an untitled group with a known roster is never named as one of its
members or by its raw id; when a folder's name fails that, sync renames every folder recording that
chat id (`source.chat_name` and the `# Source:` line) and reports them under `relabeled`:

```toml
[teams]
live_cache = true          # the watcher syncs on every pass, then refreshes the index
live_cache_since = "14d"   # how far back each pass looks (default 14d)

[teams.chat_names]
"19:0123abcd@thread.v2" = "Release room"
```

The first read takes a few seconds (the store is copied, then decoded with the vendored MIT
`ccl_chromium_reader`, see `lib/vendor/README.md`); the decoded result is cached in
`~/.cache/whosaid/teams-live.json` (mode 600) until Teams writes again. `WHOSAID_TEAMS_CACHE`
and `--cache` take a different IndexedDB directory, such as a browser profile's when you use Teams on
the web, or one `.indexeddb.leveldb` store inside it, and a named store is the one read
(`WHOSAID_TEAMS_CACHE=off` disables the cache in `whosaid drafts`). Teams keeps its store under the site it runs at,
`teams.microsoft.com` or `teams.cloud.microsoft` (where Teams web now runs); when you name a directory that
holds both, the one written last is read, and `--origin` or `WHOSAID_TEAMS_ORIGIN` picks one
(`whosaid teams cache-status` says which it read). Signing out of the desktop app empties its chat databases but keeps the store, so
`cache-status` also lists the databases. With no chats it says `ok: false` and `chats: false` and exits 1, and
`teams live` names the cause (signed out, per the app's `app_settings.json`) (#311). Over MCP,
`whosaid_teams_live` reads the same data. `whosaid drafts stage` and `mark-sent --check` also look
at the cache, so a message you sent minutes ago counts before it is ingested. It is your own
data on your own disk, but check your organization's policy before syncing chats into files.

### `whosaid teams calendar`: your Teams calendar from the same cache

The Teams app keeps the calendar weeks it has shown on disk. `whosaid teams calendar` lists your
meetings from there: no network call, no Graph permission, no browser. It reads two stores and
merges them, preferring the first: the Outlook calendar the Teams Calendar tab now embeds (its own
IndexedDB under `WebStorage/<bucket>/`, found through the profile's `QuotaManager`), and the older
`Teams:calendar` store, which stops updating once the app switches to the Outlook calendar. Each
event says which one it came from (`source`), and `sources` reports each store's range.

```sh
whosaid teams calendar                          # today through 7 days on, local times
whosaid teams calendar --next-week              # Monday through Sunday (also --this-week, --from last-week)
whosaid teams calendar --from tomorrow --days 1
whosaid teams calendar --from 2026-11-02 --to 2026-11-07 --q "planning"
whosaid teams calendar --ws ~/meetings --json   # each event lists the recordings made during it
whosaid teams calendar status                   # which weeks the cache holds, when Teams synced
```

It is a window, not the whole calendar: every result carries `covers` (first and last event start
in the cache) and `synced_at`, and an empty day outside that range means unknown, not free. Open
the week in the Teams Calendar tab to pull it in. Times in the store are UTC and are shown in
this Mac's zone. Recurring meetings come one row per occurrence; an occurrence the cache stores
without attendees or body takes them from its series (`attendees_from: "series"`). Cancelled
events and ones shown as Free are hidden unless `--cancelled` / `--free`, and the header says how
many were. `--q` matches the subject, organizer, location or an attendee name. With `--ws` (or
`WHOSAID_WORKSPACE`), `recorded` lists the meeting folders that started from 10 minutes before
an event to its end, which ties a recording to the invite it belongs to. The decoded result is
cached in `~/.cache/whosaid/teams-calendar.json` (mode 600) until Teams writes again. Over MCP,
`whosaid_teams_calendar` reads the same data.

### `whosaid teams ingest-transcript`: Microsoft Teams meeting transcripts, no audio

When Teams has already transcribed a meeting, the Recap page's Transcript panel names every
speaker. `whosaid teams ingest-transcript` adds that transcript to the workspace without the audio.

```bash
whosaid teams ingest-transcript transcript.json --into ~/meetings --tz America/Los_Angeles --self Alice_Example
```

The input is `window.__tt.result` from
[`contrib/teams-scraper/teams-transcript-scraper.js`](contrib/teams-scraper/README.md#meeting-transcripts).
The panel is a virtualized list, so the scraper reads the list's full item array from React
rather than the few rows on screen, and falls back to a scroll-and-harvest pass that puts the
scroll position back. One meeting becomes one folder named from the meeting start
(`YYYY-MM-DD-HHMM`). `teams.speakers.txt` stamps each turn as an offset from the start, like a
recording's transcript, and `teams.diarization.json` has `source.kind` `"teams-transcript"`,
the `transcript_id`, and the Start/Stop events. The start comes from the export's
`meeting.start_iso` or from `--start ISO`. Re-ingest rewrites the folder that already holds the
same `transcript_id`. `[teams.names]`, `[teams.roles]`, `--self` and `--dry-run` work as for chat.

## Search your meetings

A workspace with a dozen meetings is a corpus you cannot reread. `whosaid index` turns it into
something you can query: an exact full-text index over every turn, optional meaning search
through a local embedding model, an entity graph (people, meetings, action items, timestamped
commitments, PR mentions), and a generated wiki. Everything lives in the workspace, everything is
rebuildable, and nothing leaves the machine.

```bash
whosaid index ./meetings                     # build _search.db + _WIKI.md (embeds if Ollama is up)
whosaid index ./meetings --no-embed          # exact search only, no Ollama needed
whosaid search ./meetings "budget"           # every turn that says budget
whosaid search ./meetings "who is blocked" --mode meaning
whosaid search ./meetings '"token exchange"' --speaker Bob_Example --meeting 2026-09-16 -k 5
whosaid context ./meetings 2026-09-16-0900 00:00:06   # the verbatim minute around a hit
whosaid graph ./meetings items --owner Alice_Example --status open
whosaid graph ./meetings item AI-003         # one item: occurrences + timestamped commitments
whosaid graph ./meetings person Bob_Example  # talk share, commitments made, asks received
whosaid graph ./meetings prs | whosaid graph ./meetings meetings | whosaid graph ./meetings speakers
whosaid wiki ./meetings --stdout             # the generated wiki, regenerated from the graph
```

`<ws>` can be left out everywhere: the commands fall back to `$WHOSAID_WORKSPACE`, then to the
current directory when it holds `_workspace.json` or `whosaid.toml`. Any subfolder with a
`*.speakers.txt` counts as a meeting, dated or hand-named, so transcripts you made by hand are
indexed too.

**Three search modes.** `--mode exact` (the default) is SQLite FTS5: words, `"quoted phrases"`,
`AND`/`OR`/`NOT`, and `prefix*`, and it needs nothing but Python. `--mode meaning` embeds the
query with `nomic-embed-text` through Ollama on `127.0.0.1:11434` and returns the nearest turns,
so "who is blocked" finds "I'm stuck until the review lands" with no shared words. `--mode hybrid`
runs both and fuses the rankings, which is usually what you want once the index has embeddings.
Every hit prints the same way, and `--json` gives you one object per hit with the same fields:

```text
$ whosaid search ./meetings "budget"
whosaid: engine: exact
[2026-09-16-0900 @ 00:00:06] Bob_Example: I will review the »budget« spreadsheet before Thursday.
1 hit(s).

$ whosaid context ./meetings 2026-09-16-0900 00:00:06 --before 10 --after 10
whosaid: 2026-09-16-0900: 3 turn(s) between 0s and 16s
[00:00:01] Alice_Example: Let's start with the roadmap for next quarter.
[00:00:06] Bob_Example: I will review the budget spreadsheet before Thursday.
[00:00:14] Alice_Example: Great, and I will send the draft out to the team today.
```

Set Ollama up once if you want meaning search: `brew install ollama && brew services start ollama
&& ollama pull nomic-embed-text`. Without it, `index` skips the embedding pass with a note and
`search` runs exact-only; nothing fails.

**Graph views.** The entity tables are built from reliable signals only: the manifest, the
deduplicated action-item corpus, each meeting's `action-items.md`, and the transcripts
themselves. `items` filters by `--owner`, `--requester`, `--status`, and `--type`; `item AI-NNN`
shows one item's occurrences and every timestamped commitment behind it; `person [Name]` is the
per-owner view (talk share, what they committed to, what they asked others for); `prs` lists
pull-request numbers mentioned in speech or in the notes; `meetings` is coverage per folder; and
`speakers` is talk share across the workspace. Every view takes `--json`.

**The wiki.** `_WIKI.md` is a generated rollup: people, meetings, open items, and PR mentions,
each action item citing the `[meeting @ time]` it was committed at. It is regenerated by `index`
and by `whosaid wiki`, so it never drifts from the data. Edit the corpus, not the wiki.

**Per-workspace settings: `whosaid.toml`.** Optional, next to the transcripts. Every key has a
default; `WHOSAID_OWNER`, `WHOSAID_OLLAMA`, and `WHOSAID_SUMMARIZER_MODEL` override the matching
keys per run.

```toml
[workspace]
owner = "Alice_Example"          # whose action items this workspace tracks
aliases = ["Ali", "Alicia"]      # how the transcript may misspell the owner (default: first name)

[groups]                         # optional, ordered; drives the action-item sections
leadership = ["Bob_Example"]
team = ["Carol_Example", "Dan_Example"]

[summarizer]
engine = "auto"                  # auto | ollama | claude | hook | none (claude: opt-in, cloud)
model = "qwen2.5:14b"
timeout = 900                    # seconds per model call
num_predict = 2048               # max tokens per model reply; caps a runaway generation
think = false                    # thinking models (qwen3, qwen3.x) skip reasoning; much faster
                                 # per model: think = { "qwen3:14b" = true, default = false }
claude_model = "opus"            # engine = "claude": any `claude --model` value
claude_timeout = 900             # seconds for the one claude call
claude_bin = ""                  # path to `claude` (default: WHOSAID_CLAUDE_BIN, PATH, ~/.local/bin)
fallback = "ollama"              # engine = "claude" failed: "ollama" (if it is up) or "none" (skeleton)

[search]
ollama = "http://127.0.0.1:11434"
embed_model = "nomic-embed-text"
embed = true                     # false: exact search only, never contact Ollama

[commitments]                    # optional; ranks _WORKLIST-<Owner>.md. A list you set replaces
boss = []                        # the default list, so omit a key to keep the built-in cues.
deadline_cues = ["today", "tonight", "tomorrow", "eod", "end of day", "this week", "next week"]
blocking_cues = ["blocking", "blocked", "urgent", "asap", "critical", "hotfix", "outage", "prod issue", "release blocker", "customer escalation"]
negators = ["not", "no", "non", "never", "isn't", "won't", "don't", "without", "hardly"]
embed_threshold = 0.90           # cosine at or above this is a duplicate (with [search] embed)
min_words = 2                    # content words a commitment clause needs; 0 keeps every fragment
[commitments.weights]            # score = sum of the signals that fired
boss = 5
blocking = 4
deadline = 4
overdue = 1                      # replaces deadline once a relative deadline has passed
repeat = 2                       # per extra meeting
recent = 1
strong = 1
requested = 1
negative = -3

[watch]
source = ""                      # folder to watch (default: the macOS Voice Memos store)
# speakers = 2                   # exact diarization speaker count (a 1:1-call workspace)
# min_speakers = 2               # lower bound on auto-detected speaker count
# max_speakers = 4               # upper bound (a ceiling for a mixed-size meeting workspace)
# expected_speakers = ["Alice_Example", "Bob_Example"]   # roster, or "Alice_Example,Bob_Example"

[diarize]                        # same four keys, for EVERY ingest into this workspace
# max_speakers = 8               # e.g. a ceiling near the team's real headcount
```

**What `_search.db` is.** One SQLite file in the workspace: an FTS5 table of every turn (meeting,
timestamp, speaker, text), a table of stored embeddings keyed by turn, and the graph tables.
It is a derived artifact. Delete it whenever you like and run `whosaid index` again; `--rebuild`
does the same and also re-embeds every turn.

## Action items drafted by a local model

`whosaid ingest --action-items` can draft each meeting's `action-items.md` with a local model
instead of a hook. `--engine` (or `[summarizer] engine` in `whosaid.toml`) picks how:

| Engine | What happens |
|---|---|
| `auto` (default) | The hook if one is configured, else Ollama if it answers on localhost, else the skeleton. |
| `ollama` | The built-in summarizer below. If Ollama is down or the model is missing, it warns and writes the skeleton (exit 0). |
| `claude` | **Opt-in, cloud.** The transcript text goes to Anthropic. See [The claude engine](#the-claude-engine-opt-in-cloud). `auto` never picks it. |
| `hook` | The `--hook` / `WHOSAID_ACTION_ITEMS_HOOK` command, exactly as before. |
| `none` | The skeleton only (speakers listed, no items). |

The model never gets to invent timestamps or evidence. The script picks the candidate turns
deterministically (every substantive turn by the workspace owner, every turn that names the
owner, plus one model pass over the rest for unnamed asks), then the model reads one turn at a
time (long turns in sentence groups) and answers either `SKIP` or bullets that each carry a short
verbatim quote. Every quote is checked against its turn before it is kept; a mismatch is flagged
rather than dropped silently, and the evidence turns are appended verbatim at the bottom of the
file.

Sections come from your config: one section per `[groups]` entry (asks from leadership, asks
from the team, and so on), team directives from leadership, the owner's own commitments, and an
inferred section for the rest. A team directive is a priority, deadline, process or expectation
that leadership sets for the whole team, such as "from now on every PR needs a linked ticket". It
counts as the owner's item even when the owner is never named and never speaks. Leadership is the
`[groups]` entry named `leadership` plus anyone the transcript role-tags `boss`; without either,
the section is left out. The
file opens with a **DRAFT** banner so a reader knows it has not been reviewed, and ends with an
evidence block of the exact turns each bullet came from. Read the evidence before folding
anything into `_ACTION-ITEMS.md`.

Model choice: the default is `qwen2.5:14b` (`ollama pull qwen2.5:14b`; about a minute for an
hour-long meeting on an M-series Mac). `WHOSAID_SUMMARIZER_MODEL=qwen2.5:7b` is roughly twice as
fast and roughly twice as noisy. Ollama is only ever contacted on `127.0.0.1`.

### The claude engine (opt-in, cloud)

`engine = "claude"` (or `--engine claude`) drafts the same file with Claude through the
[Claude Code](https://claude.com/claude-code) CLI you are already signed in to: one `claude -p`
call per meeting reads the whole transcript and returns the items as JSON. **This sends the
transcript's text to Anthropic.** Audio and voiceprints stay local. Only turn it on for
recordings you may send to a cloud model; `auto` never picks it.

The rest is the local engine's contract: the same sections (the plan decides them, not the
model), the same guards (a team directive from someone outside leadership, or on a sentence that
opens "Sam, ...", is dropped), and the same verification. The speaker and time of every item come
from the transcript turn that holds its quote, a quote no turn holds is flagged ⚠, and the
evidence block lists the verified turns verbatim. The note under the banner names the model and
says the transcript went to Anthropic.

The call is isolated: no tools, no MCP servers, no settings, hooks, skills, or slash commands, no
saved session, an empty temp directory as its cwd, and `ANTHROPIC_API_KEY` /
`ANTHROPIC_AUTH_TOKEN` scrubbed so it runs on your Claude login, not an API key. Model-alias
overrides (`ANTHROPIC_MODEL`, `ANTHROPIC_DEFAULT_OPUS_MODEL`, ...) and a parent Claude Code
session's `CLAUDECODE` / `CLAUDE_CODE_*` variables are dropped too, so `claude_model` alone picks
the model and a run from inside Claude Code matches the watcher's. The binary is
`[summarizer] claude_bin`, else `WHOSAID_CLAUDE_BIN`, else `claude` on `PATH`, else
`~/.local/bin/claude`, so the `whosaid watch` LaunchAgent finds it too. If the call fails, the
engine warns and falls back to the local Ollama engine when `fallback = "ollama"` and Ollama is
up, else writes the skeleton (exit 0). On the six eval fixtures the claude engine scores F1 0.960
in 6 calls, against 0.899 for the same Opus model run through the per-turn pipeline (84 calls) and
0.895 for `qwen3:14b` ([docs/eval.md](docs/eval.md)).

## Hands-free ingest: `whosaid watch`

Record a meeting in Voice Memos, walk away, and have it transcribed, summarized, and searchable a
few minutes after you press stop. `whosaid watch` is a launchd LaunchAgent that watches a folder
(the macOS Voice Memos store by default) and pushes each new recording through
`whosaid ingest --action-items --commitments`, then `roll-up` (which also refreshes the
worklist), then `index`.

```bash
whosaid watch install --into ~/meetings --seed      # install; mark the memos already there as done
whosaid watch install --into ~/meetings --dry-run   # print the plist and every step; change nothing
whosaid watch status  --into ~/meetings             # installed? loaded? last run? (--json too)
whosaid watch run     --into ~/meetings --dry-run   # what WOULD be ingested right now
whosaid watch uninstall --into ~/meetings --purge   # stop the agent, remove state + staging + interpreter
```

How a pass works: every audio file in the source folder that is not yet in
`<ws>/.watch_state.json` and whose mtime has been stable for `[watch] stable_seconds` (default
120) is copied into `<ws>/.watch_staging/` and ingested from there; a file whose mtime is still
moving is treated as still recording or still syncing, and the pass waits (bounded by
`max_wait_seconds`) and rescans. A `.watch.lock` keeps two passes from overlapping. The agent
fires on folder changes (`WatchPaths`) and every `--interval` seconds (default 900) as a safety
net. `--seed` marks the recordings already present as done so an existing library is never
reprocessed. `--source DIR` watches any folder, not just Voice Memos; `--offline` bakes the
Hugging Face offline variables into the agent so a machine with no network access never tries to
fetch; `--env K=V` adds any other environment the agent should carry; `--engine E` on `run` picks
the summarizer. The recordings source and the meeting workspace (transcripts, corpora,
`_search.db`) must be separate folders — never the same directory, never nested inside each
other — or `install`/`run` refuse to start.

**Diarization speaker hints.** The watcher can never ask how many people were actually in the
room, and blind speaker auto-detect can over-split a long call into a pile of phantom speakers
when it should have found two. Set `[watch] speakers = 2` for a workspace that only records 1:1
calls, or `max_speakers` as a ceiling for a workspace with mixed-size meetings; `min_speakers`
and `expected_speakers` (see the `--expected-speakers` flag reference below) are read from the same
block. These are workspace-wide, not per-recording — every ingested recording gets the same
hint — and take effect on the very next pass with no reinstall, since `run` re-reads
`whosaid.toml` each time it runs; `install`'s `--dry-run` summary echoes the hints it would use.
An invalid value (a non-whole-number, `min_speakers` above `max_speakers`, an empty name) makes
both `run` and `install` refuse, naming the bad key.

`[diarize]` takes the same four keys and applies to every `whosaid ingest --into` the workspace
(manual or watcher) and to MCP `whosaid_transcribe` when its output folder sits inside the
workspace. It is a default, not a merge: any speaker flag on the command (including the
watcher's own `[watch]` hints) replaces the whole `[diarize]` set for that run. A bad value
makes ingest, MCP transcribe, `run` and `install` refuse, naming the bad key.

`[transcribe]` is the workspace vocabulary (issue #216), set in `whosaid.toml`, and teaches the workspace its own terms:

```toml
[transcribe]
vocabulary = ["blob store lib", "S3"]

[transcribe.corrections]
blobser = "blob store"
SD = "S3"
```

`vocabulary` is passed to Whisper as its initial prompt, wrapped in an ordinary sentence
(`Hello, and welcome to the meeting. Terms we use: blob store lib, S3.`): Whisper copies its
prompt's style, and on a test clip a bare lowercase term list made the first window lose its
capitals and full stops. Whisper only applies that prompt to
the first ~30 s window (`condition_on_previous_text` stays off to avoid repeat loops), so the
corrections do the rest: they run over the whole transcript, whole words only, longest key
first. A key with a capital letter matches exactly (`SD` never hits `sd`); an all-lowercase key
ignores case. Each corrected segment keeps its original wording as `raw_text` in `<base>.json`,
and a re-run (including `whosaid reprocess`) recomputes from that raw text. Both settings apply
to every `whosaid ingest --into` the workspace and to MCP `whosaid_transcribe` into it, and
add to any `--vocabulary` / `--correct` on the command. A bad value makes ingest, MCP
transcribe and reprocess refuse, naming the key.

Reinstall preserves saved environment settings, including custom tool paths. Current exported
certificate settings and explicit `--env` values can override saved values; `--env` takes final
precedence. On a managed network, the watcher can use the organization's installed macOS trust
roots or its CA bundle without turning off certificate verification:

```bash
whosaid watch install --into ~/meetings --no-fda --env UV_SYSTEM_CERTS=1
# If your organization supplies a PEM bundle instead:
whosaid watch install --into ~/meetings --no-fda \
  --env SSL_CERT_FILE=/path/to/organization-ca.pem --env UV_SYSTEM_CERTS=1
```

The installer also carries exported `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`,
and the legacy `UV_NATIVE_TLS` setting into launchd. Certificate failures retain the original
error and provide this setup guidance. To discard saved environment settings completely,
uninstall the watcher, then install it with the desired settings. Uninstall leaves shared
user-local tools and CA files intact.

**Full Disk Access, scoped to one binary.** The Voice Memos store is TCC-protected: only an
executable you have granted Full Disk Access can read it, and macOS grants that per executable
path. Granting it to your terminal or your everyday Python would privilege everything they run.
So `install` provisions one dedicated, ad-hoc-signed interpreter at
`$HOME/.local/opt/whosaid-watch/bin/whosaid-watch` (named so that is what the FDA list shows),
points the agent at it, and opens the right System Settings pane. That interpreter runs nothing
but the watcher; it copies each recording out of the store and hands the copy to `whosaid`, so
whosaid, `uv`, `ffmpeg`, and the models read an ordinary file and need no grant at all. Adding
that one path is the single manual step. Already granted a binary? `--interpreter PATH` reuses
it instead of provisioning a new one. Several workspaces can coexist: the label defaults to
`com.whosaid.watch.<8 hex of the workspace path>`, or pass `--label`.

Logs land in `<ws>/.watch.log` (launchd captures the watcher's stdout and stderr there).
`uninstall` unloads and removes the agent; `--purge` also removes the dedicated interpreter and
the workspace's `.watch_state.json`, `.watch.lock`, and `.watch_staging/`, never the log.

### No admin rights?

The Full Disk Access toggle asks for an administrator's password — even though `install` scopes
the grant to one dedicated binary — and on a company-managed Mac the Privacy & Security pane may
be hidden entirely, so a standard user often cannot grant it at all. The escape hatch needs no
admin time: `watch` already reads any folder outside `~/Library` with no FDA, and `--no-fda`
makes that the default (it watches `~/Recordings`, creating it if needed, when no `--source` and
no `[watch] source` is set):

```bash
whosaid watch install --into ~/meetings --no-fda   # watches ~/Recordings; no FDA, no admin
```

This mode reuses the launcher's Python and does not create a dedicated copied interpreter.
For Voice Memos FDA installs, the installer selects a Python that supports copied virtual
environments. If only Apple's Command Line Tools Python is available, install a compatible
user-local interpreter with `uv python install 3.12`, then rerun; `--interpreter PATH` still
selects an existing interpreter explicitly.

Three ways to get recordings into that plain folder:

1. **iPhone Shortcut "Record Audio -> Save File" -> Dropbox** (the one fully automatic
   option): in the Shortcuts app, chain the Record Audio and Save File actions with a
   Dropbox folder (say `whosaid`) as the destination, then bind the shortcut to the Action
   Button (Settings > Action Button > Shortcut) or Back Tap (Settings > Accessibility >
   Touch > Back Tap). Recordings sync to `~/Dropbox/whosaid` on the Mac.
2. **QuickTime Player** (built in, nothing to install): File > New Audio Recording, record,
   stop, and save into `~/Recordings`.
3. **Drag and drop**: drag memos out of the Voice Memos app into `~/Recordings`, or from iOS use
   Share > Save to Files > the Dropbox folder. The watcher ingests them on the next pass like
   any other file.

Dropbox beats iCloud Drive here: `~/Dropbox` is a plain folder outside `~/Library`, while iCloud
Drive's on-disk root (`~/Library/Mobile Documents`) is TCC-adjacent and not verifiably readable
without FDA. The same applies to capture apps that sync via iCloud Drive (e.g. Just Press
Record): their files land under `~/Library`, so they cannot feed the no-FDA watcher — an App
Store recorder is only an option if it writes into a folder you choose outside `~/Library`.

The menu bar glyph works on a no-admin setup too, with one expected gap. Every glyph the
SwiftBar plugin (`whosaid watch menubar`) shows except 🔴 REC comes from `watch status --json`
and the workspace's `.watch.log` — no grant needed — so the idle/waiting/ingesting/done/
warn/not-loaded glyphs, the dropdown links and actions, and the transition notifications all
work untouched against a `--no-fda` watcher. 🔴 REC is the exception for two independent
reasons:

- **REC is a Voice-Memos-store signal by design.** "Recording right now" means a store row
  with no synced file and 0 seconds; a plain folder has no in-progress signal, so a
  `--no-fda` watcher never shows REC even with every grant in place — absence of the dot is
  expected, not a failure.
- **SwiftBar itself holds a separate Full Disk Access grant**, admin-gated exactly like the
  watcher's. Without it the plugin's store probe fails silently — the REC dot never appears,
  and the dropdown says so with a red "SwiftBar cannot read the Voice Memos store" line, a
  link to the grant pane, and a relaunch action. Everything else in the menu keeps working.

See [Menu bar glyph](#menu-bar-glyph-whosaid-watch-menubar-swiftbar) for the full story,
including why a fresh grant needs a relaunch.

### Menu bar glyph: `whosaid watch menubar` (SwiftBar)

> Installed the native app (`whosaid app install`)? Its menu bar item is the default and shows the same states plus autorecord, the live transcript, stop-and-save, pause and the last meetings, without SwiftBar or its Full Disk Access grant. The SwiftBar plugin below keeps working as the lightweight option; run one or the other, not both.

`whosaid watch menubar install [--workspace <ws>] [--interval 10s]` symlinks a stdlib-only
SwiftBar plugin (`contrib/swiftbar/whosaid.10s.py`) into SwiftBar's plugin directory, so the
watcher's state lives in your menu bar at a glance; `menubar uninstall` removes it and
`menubar status` reports whether SwiftBar is installed and running and whether the configured
recording source is readable. `whosaid doctor` prints the same report. A watcher using an
ordinary folder, such as `~/Recordings`, does not require a separate Voice Memos access grant.
If SwiftBar has no plugin directory preference, the installer configures `~/.config/swiftbar`
and verifies the preference before linking the plugin. An existing directory preference is
preserved. Refresh or relaunch SwiftBar after installation to load the plugin; a successful
preference write and symlink do not by themselves prove the app has loaded it.

| glyph | meaning |
|---|---|
| 🎙 | idle, watching the store |
| 🔴 REC | a memo is being recorded right now |
| ⏳ 90s | new memo, waiting for the file to settle |
| ⚙️ 3m | transcribing / diarizing / action items (elapsed) |
| ✅ | ingested (held 30 min, then back to idle) |
| ⚠️ | needs a look |
| 🎙✗ | launch agent not loaded |

The dropdown carries the stage log tail, the agent line, links to the workspace, the latest
dated meeting folder, every `_WORKLIST-<Owner>.md`, and `_WIKI.md`, plus actions to follow the
log, kick the watcher now (`launchctl kickstart -k`), and refresh or relaunch SwiftBar.

Two platform notes the plugin cannot fix for you: when Voice Memos is the configured source,
reading its store requires
**SwiftBar itself** to hold Full Disk Access (the watcher's grant is separate — the plugin
shows the pane link and a relaunch action when the probe fails, because a fresh grant only
applies after a relaunch); and on a notched display a new status item can land behind the
notch — `defaults write com.ameba.SwiftBar "NSStatusItem Preferred Position <plugin path>"
-float <n>` plus a relaunch fixes it.

## Voice Memos helpers: `whosaid memos`

```bash
whosaid memos list                          # titles and sync state (reads a COPY of the database)
whosaid memos pull --latest -o ./inbox      # copy the newest recording out of the store
whosaid memos pull --title "Standup" -o .   # or one by exact title
whosaid memos delete "Standup" --yes        # delete through the app's own action
whosaid memos shortcut-recipe               # build (or print how to build) the Shortcut delete uses
```

`delete` never touches `CloudRecordings.db` or the `.m4a` files. It runs the Voice Memos
"Delete Recordings" App Intent through a one-action Shortcut named "Delete Voice Memo", which is
exactly what tapping Delete in the app does: iCloud stays in sync across your devices, the memo
lands in Recently Deleted (restorable for 30 days), and the app's database stays consistent.
Editing the store behind the app's back desyncs iCloud and can corrupt the library, which is why
there is no `--force` path that does. `shortcut-recipe` builds and signs that Shortcut for you
when signing is available; on a Mac with no iCloud account it prints the one-action recipe to
build by hand in the Shortcuts app (`--no-sign` prints the recipe only).

## A/B a setting on your own recording: `whosaid ab`

```bash
whosaid ab standup.m4a --a "--speakers 2" --b "" --same-asr   # one transcription, two diarizations
whosaid ab --compare run-old/ run-new/                        # compare two existing output dirs
```

Runs whosaid twice on a copy of your speaker registry (nothing is learned or ingested) and
reports speaker counts, talk shares, word agreement, the biggest disagreements and name
agreement, with no ground truth needed. Details: [docs/ab-compare.md](docs/ab-compare.md).

## Dev-commitments

A dev-commitment is a first-person promise the **self**-roled speaker made to someone else
("I'll send the migration plan by Friday"). Each meeting's transcript yields a
`commitments.md` + `commitments.json`; roll-up folds those into one living corpus,
`_COMMITMENTS.md` / `_commitments.json` — so "what did I promise across this whole series?"
has a single answer.

Extraction is a stdlib heuristic, no LLM and no network: a clause starting with a first-person
cue (`i'll`, `i will`, `i plan to`, `let me`, `i owe`, …) records the clause; negations
(`i won't`, `i can't`) are kept but flagged `negative`, and question clauses are skipped. Roles
drive it: with roles set only the `self` speaker's cues count, and when the turn before a
commitment was a different speaker asking or directing ("can you…", "please…"), the item
records `requested_by` — priority `high` when that speaker's role is `boss`. A pluggable hook
(`--hook CMD` on the commitments subcommand, or `WHOSAID_COMMITMENTS_HOOK`) can replace the
heuristic; it receives the transcript on stdin plus `WHOSAID_SPEAKERS` and `WHOSAID_ROLES`.

**What gets dropped.** A cue alone is not a commitment: "I'll do that", "I'll check", "I'll
bring that up" carry nothing to act on (the thing promised lives in the previous turn), so
they would only clutter the worklist as rows with no object that never dedupe against the real
item. The extractor therefore requires at least `[commitments] min_words` content words per
clause (default 2), where content words are what is left after removing a stoplist of pronouns
(including the cue itself), determiners, particles, prepositions, auxiliaries and fillers: "I'll
bump the version" has two (`bump`, `version`); "I'll see what I can do" has one; "I'll do that"
has none. One content word is enough when the item has a `requested_by` or names a deadline or
urgency (`today`, `tomorrow`, `this week`, `by Friday`, `urgent`, `blocking`), since the request
supplies the object: after "Can you own the rollout?", "I'll own it" is kept. Clause hygiene
runs first: a stuttered cue collapses ("I'll I'll start investigating that while I" becomes
"I'll start investigating that"), a clause ends at a subordinator (`while`, `because`, `if`,
`when`, `unless`, `until`, `which`, ...: "I can create an Epic if needed" becomes "I can create
an Epic"), and a dangling trailing pronoun or preposition is trimmed. Set `min_words = 0` to
keep every clause, or pass `--min-words N` on `whosaid ingest` for one run.

**Seeing the near misses.** Dropped clauses are reported the way low-similarity merges are:
each meeting's `commitments.md` ends with a _Dropped fragments (review)_ section (`- (Alice_Example)
I'll check @ 00:00:22 (fragment: 1 content word, min 2)`) mirrored as `dropped` in
`commitments.json`, and the extractor logs `dropped N fragment(s) (min_words=2)`. Roll-up
applies the same rule when folding, so older `commitments.json` files never seed fragments into
the corpus; its skips land under _Dropped fragments (review)_ in `_COMMITMENTS.md` and persist
in `_commitments.json`. If a real commitment shows up there, lower `min_words` in
`whosaid.toml` and re-run (`roll-up --rebuild` re-folds every meeting).

The corpus works exactly like the action-item corpus: stable `CM-NNN` ids that never renumber,
the same 0.82 text-similarity dedupe with a 0.10 near-miss review band, and hand edits in
`_COMMITMENTS.md` folded back on the next roll-up. An item's rendered shape:

```text
- **CM-002** [open] (Stephen) 2026-09-14-1802 → 2026-09-21-1802 (2×): **[boss]** update the exec deck
```

### The ranked worklist: `_WORKLIST-<Owner>.md` and `whosaid commitments`

The corpus answers "what did I promise"; the worklist answers "what should I do first". Every
roll-up (and `whosaid commitments <ws>` on demand) takes the union of the owner's commitments
(`CM-NNN`, speaker = owner) and the action items assigned to them (`AI-NNN`, owner matched
case-insensitively with `_`/space interchangeable, plus `[workspace] aliases`), folds the two
sources together when a source pointer or explicit ID reference establishes equivalence
(the item appears once, as `(also AI-012)`),
and ranks what is open. Deterministic, no LLM:

| Tier | Rule |
|---|---|
| **P1** | boss-requested (`priority high`, requester role `boss`, `[commitments] boss`, or a `[groups] leadership` name when no role is recorded), a blocking/urgency cue (`blocking`, `urgent`, `asap`, `hotfix`, `outage`, `prod issue`, `release blocker`, `customer escalation`, …), a deadline cue (`tomorrow`, `eod`, `by Friday`, `next week`, an ISO date, …) that has not already passed, or seen in 3+ meetings |
| **P2** | seen in 2 meetings, requested by anyone, or a strong cue (`i'll own`, `i will`, `i promise`, `i owe`, …) in the latest meeting |
| **P3** | the rest (weak cues such as `i can`, `let me`, `i plan to` earn nothing) |

A negated commitment (`i won't`) is never P1 and carries a penalty. Within a tier the order is
score (sum of the signal weights), then most recent, then id, and every line says why:

```text
- **CM-002** [open] 2026-09-14-1802 → 2026-09-21-1802 (2×) P1 · boss · due=tomorrow · 2 meetings: update the exec deck (also AI-012)
```

Three rules keep the cues honest (GitHub issue #21):

- **Negation.** A cue with a negator in the three words before it, inside the same clause, does
  not fire: "send non-urgent questions to the channel", "not blocking anyone", "no rush", "isn't
  really critical", "won't block us" earn nothing, while "not done yet, this is urgent" still
  does (the comma starts a new clause). The negator list is `[commitments] negators` (default
  `not`, `no`, `non`, `never`, `isn't`, `aren't`, `wasn't`, `won't`, `don't`, `doesn't`, `didn't`,
  `without`, `nothing`, `hardly`, plus the apostrophe-free spellings a transcript may produce).
- **Bare nouns are not emergencies.** `prod`, `production`, `release`, `ship`, `customer(s)` are
  not blocking cues by default: "post it in the release chat" and "shipping version 2.5" are
  plain work. The defaults carry phrases instead (`prod issue`, `production is down`, `release
  blocker`, `blocking the release`, `before we ship`, `customer escalation`, `customer is
  waiting`, …). A workspace where the bare noun really does mean pressure adds it back through
  `[commitments] blocking_cues` (the list you set replaces the default, so include what you keep).
- **Relative deadlines expire.** `today`, `tonight`, `eod`, `tomorrow`, `this week`, `eow`,
  `next week`, `by Friday`, `before the 14th`, `on sept 3`, `by 9/20` and ISO dates resolve
  against the date of the meeting the item was last seen in (`this week` is that week's Friday,
  or the next Friday from a weekend; `next week` the Friday after that; `the 14th` rolls to the
  next month once it has passed). While the resolved date is still ahead the line says
  `due=<cue>` and the deadline counts toward P1; once it is behind today the line says
  `overdue=YYYY-MM-DD`, the small `overdue` weight (default 1) replaces `deadline`, and the item
  is no longer P1 on the deadline alone, so a "today" from two weeks ago sits below this
  morning's real work. Cues with no calendar meaning (`this sprint`, `before the demo`, `before
  the release`) never expire. `WHOSAID_TODAY=YYYY-MM-DD` pins "today" for tests and replays.

Resolved and merged items sit under `## Done / history`. The file is a regenerated view (hand
edits are overwritten on the next run; ids never renumber; the JSON corpora stay the source of
truth), so close or retitle items in `_COMMITMENTS.md` / `_ACTION-ITEMS.md`. The owner is
`--owner NAME`, or `--owner me` (the default): the speaker with role `self` in the newest
meeting's `commitments.json` or `# Role:` header, else `[workspace] owner` / `WHOSAID_OWNER`.
`--all-owners` writes one file per participant. `whosaid commitments <ws> --json` emits
`{owner, generated_from, items: [{id, source, text, status, tier, score, why, first_seen,
last_seen, occurrences, requested_by, negative, …}]}` for scripts and the MCP tool. Cue lists,
boss names, weights, and the embedding threshold are overridable in `whosaid.toml`
`[commitments]` (see the example under [Search your meetings](#search-your-meetings)).

### Evidence, milestones, and leadership priorities

The optional workspace `_tracking.json` ledger records reviewed evidence separately
from generated corpora. Reindexing preserves it. Item, person, and worklist views
use the same status history, milestone state, and accepted ownership. A merged
change can complete a coding milestone while deployment remains unfinished.
Missing evidence never means `not_started`.

```bash
whosaid tracking import ./meetings ./reviewed-events.json
whosaid commitments ./meetings --status delivered --json
whosaid commitments ./meetings --accepted-only --as-of 2020-01-31 --json
whosaid tracking priorities ./meetings --group leadership --as-of 2020-01-31
```

Obligation kinds distinguish explicit commitments, requests, standing directives,
suggestions, and inferred next steps. Acceptance needs attributed evidence;
assignment alone is insufficient. Standing directives and inferred tasks remain
visible separately and do not accrue overdue scores. Exact source pointers can
reconcile a summary item with its extracted commitment without inventing a second
promise. Ambiguous pointers remain separate.

Priority assertions retain the speaker, scope, evidence, and date. An explicit
rank is distinguished from an inferred rank; different leaders' conflicting
assertions stay visible. Requested handoffs remain pending until accepted.
Historical views use event occurrence time and the current configured group
membership, not a reconstruction of the historical organization chart.

Imported messages retain all source citations while confirmed overlapping copies
count once in search results and recurrence scoring. Ambiguous conversation
matches need explicit local aliases. See [message identity](docs/message-identity.md)
and the [tracking event format and examples](docs/tracking.md).

MCP clients can call `whosaid_priorities` and `whosaid_tracking_suggestions`.
Suggestions scan the local index within a deadline and require review before
import; they neither verify external artifacts nor change status automatically.
The existing item/worklist tools accept `kind`, `accepted_only`, and `as_of`.
Every omitted page limit caps the response at 50, including offset-only calls.
Compact rows retain status, kind, acceptance, and evidence availability. Snapshot
tokens and cache freshness cover corpus, ledger, configuration, transcript, and
diarization sidecar content changes, including added and removed sources.
Older caches without source fingerprints remain readable but are marked stale.
Historical queries cannot substitute a current cached answer. Live worklists use
source identity and do not probe or call an embedding model.

## Back up and share a workspace

A workspace is one folder on one disk. `whosaid backup` keeps a copy of it somewhere else, and
`whosaid share` gives teammates a searchable copy of the meetings you choose. Both are off until you
run them; nothing is copied anywhere by default.

**Backup vs. share.** A backup is yours: everything you pick, encrypted before it leaves the
machine, restorable byte for byte. A share is for other people: plain text they can search, with
every voiceprint removed, and only the meetings you allow.

| | `whosaid backup` | `whosaid share` |
|---|---|---|
| Who reads it | you | teammates |
| Encryption | client-side [age](https://age-encryption.org) by default (`--plaintext` opts out) | none: the receiver has to read it |
| Default tiers | text | text |
| Audio | `--tier text,audio` | `--tier text,audio` |
| Voiceprints | only with `--tier biometric` (the registry and the vectors in sidecars), and only encrypted; otherwise stripped | never: stripped and refused |
| Files deleted locally | stay in the backup until `--prune-older-than` | removed from the target on the next run |
| Point in time | dated manifests, newest 30 kept (`--keep`, `restore --at`) | the current selection only |
| Restore | `whosaid backup restore TARGET <ws>` | `whosaid share pull TARGET <dir>` |

**Tiers.**

| Tier | What it holds | Default |
|---|---|---|
| `text` | everything in the workspace that is not below: transcripts (`*.speakers.txt`, `transcript.*`), sidecars (`*.diarization.json`), per-meeting `action-items.*` and `commitments.*`, the roll-ups (`_ACTION-ITEMS`, `_COMMITMENTS`, `_WIKI`, `_INDEX`, `_WORKLIST-*`, `_tracking.json`), Teams chat-day folders, `whosaid.toml` | included |
| `index` | `_search.db` (rebuildable: `whosaid index` on the receiving side) | skipped |
| `audio` | recordings (`.m4a`, `.wav`, `.mp3`, ...) and `<base>.samples/` clips | off, opt-in |
| `state` | the drafts outbox (`WHOSAID_DRAFTS_DIR`, default `~/.drafts`, minus lock and partial files), the watcher's `.watch_state.json`, and a snapshot of the watcher's launchd settings (label, arguments, environment) for every `com.whosaid.*` agent that names this workspace | off; encrypted backups only, never shared |
| `biometric` | the speaker registry (`WHOSAID_SPEAKER_DB`, default `~/.config/whosaid/speakers.json`), which lives outside the workspace, and the per-cluster voiceprints (`cluster_emb`, `centroid`, ...) inside sidecars and `_voice-groups.json` | off; encrypted backups only, never shared |

**Voiceprints follow the biometric tier.** Without `--tier biometric`, a backup strips the
voiceprint keys from every JSON file it sends (the same keys a share strips), so a `text` backup
holds no voice vectors, encrypted or not; the plan says how many files were stripped. A JSON file
that names a voiceprint key but cannot be parsed is skipped with a warning rather than sent
unchecked. Restoring such a backup over a workspace that still has the vectors leaves the local
files alone (a stripped copy of the same sidecar is not a conflict). With `--tier biometric` the
sidecars are backed up whole. Objects written by an older whosaid, before stripping, stay on the
target until no kept manifest names them and `whosaid backup gc` removes them.

The rest of the watcher's working files (`.watch_staging/`, `.watch.log`, other dotfiles) are never
copied.

**Set it up in one step.** `whosaid backup init <ws> --to TARGET` checks that `age` is installed,
creates a daily identity (`~/.config/whosaid/backup.key`, mode 0600) and a recovery identity it
prints once for offline storage (paper, a password manager; it is never written to disk), writes
`[backup]` to `whosaid.toml` with both public keys as recipients and tiers
`text,audio,state,biometric`, then runs a dry run, the first backup and a read-back check of every
object, and only then turns on `interval = "daily"` and `verify = "weekly"`. Pass
`--recovery-recipient age1...` to use a recovery key you already hold.

### `whosaid backup`

```sh
age-keygen -o ~/.config/whosaid/backup.key          # once; prints the public key (age1...)
whosaid backup ~/meetings --to /Volumes/nas/whosaid --recipient age1... --dry-run
whosaid backup ~/meetings --to /Volumes/nas/whosaid --recipient age1...
whosaid backup ~/meetings --to s3://my-bucket/whosaid --recipient age1... --tier text,audio,biometric
whosaid backup restore s3://my-bucket/whosaid ~/meetings-restored --identity ~/.config/whosaid/backup.key
whosaid index ~/meetings-restored
```

- **Encrypted at rest, client-side.** Each file is encrypted with `age` before upload. The
  provider's own encryption is not relied on. `--plaintext` writes a browsable copy instead and is
  refused with `--tier biometric`.
- **Opaque on the target.** The storage host should learn as little as possible, even when it
  already holds a copy of one of your files:
  - Object names are `objects/<HMAC-SHA256(names key, content hash)>.age`, so someone who has the
    same file can't hash it and find it in the backup. The random names key lives inside the
    encrypted manifest (`_whosaid-backup.json.age`, plus the dated copies), which every recipient
    can decrypt, and in `<ws>/.backup/` (mode 0600).
  - Each file is zero-padded to a size bucket before encryption (Padme: at most about 12% larger,
    4 KiB minimum), and so is the manifest, so exact sizes don't show. Restore trims to the
    recorded size and checks the hash.
  - No plaintext file sits next to the objects. The recipient fingerprint is inside the manifest;
    back up with a different key set and every object is re-encrypted under a new names key, so
    restore always needs the newest identity.
  - Still visible: how many objects there are, their bucketed sizes, upload times, the
    `manifests/<UTC stamp>.age` names and the fixed `_whosaid-backup.json.age` name.
  - Backups written before this change keep working: their objects restore as they are, the next
    run re-uploads everything under keyed names, and `whosaid backup gc` removes the old objects
    once no kept manifest names them.
- **Incremental.** Files are hashed (cached by size and mtime in `<ws>/.backup/`), and only content
  the target lacks is uploaded. `--dry-run` prints one `would upload PATH (tier, size)` line per
  file, exactly the set a real run sends, plus totals per tier; `--json` gives the same plan as JSON.
- **Additive.** A meeting deleted locally stays in the backup. `--prune-older-than 1y` (also `90d`,
  `12w`, `6m`) drops meetings dated before the cutoff from the target.
- **Dated manifests.** Every encrypted run also writes `manifests/<UTC stamp>.age` and keeps the
  newest 30 (`--keep N` or `[backup] keep`). `whosaid backup restore ... --at 20261101` restores
  the backup as it was then. A backup run never deletes objects; `whosaid backup gc <ws>
  --identity KEY` decrypts every kept manifest and deletes only objects none of them names, and
  refuses (deleting nothing) if any kept manifest cannot be read. With encrypted backups
  `--prune-older-than` drops the entries from the new manifest and leaves the objects for `gc`
  (`gc --keep 1` removes them now). A plaintext backup keeps one manifest and prunes in place.
- **Verify.** `whosaid backup verify <ws>` reads objects back from the target (20 sampled,
  `--sample 0` for all) and checks their hashes: the ciphertext hash without an identity, the
  plaintext sha256 with `--identity`. It reports every object the manifest names but the target
  lacks, and counts per tier: in the backup, local, and waiting for the next pass. `--full` also
  restores into a temp dir, rebuilds the search index there and runs a search (`--query`,
  `[backup] verify_query`, or a word from a transcript) that must find a hit. It exits 1 on any
  problem.
- **Status.** `whosaid backup status <ws>` prints the last good backup, the last failure, files and
  bytes per tier, the last verify and the last full verify, the dated manifests on the target, and
  any alarm.
- **Restore** verifies every file's sha256 against the manifest. A file in the destination with
  different content is a conflict: restore lists it and stops unless you pass `--force`. Files that
  hold keys or voiceprints (sidecars, `_voice-groups.json`, `whosaid.toml`, the state tier) are
  written 0600. Every restored recording is recorded by content hash in `.watch_state.json`, so the
  watcher does not transcribe the same audio again even when the source file has a new name. The
  state tier puts drafts back in the outbox and saves the watcher settings to
  `<ws>/.backup/restored-watcher.json`, with the old home and workspace paths mapped to the new
  ones; restore never loads a launchd job, it prints the `whosaid watch install` command. A backed-up
  registry is written to `WHOSAID_SPEAKER_DB` when none exists there, or to `--registry-out FILE`.
  That file is a raw registry, not an export: use it as is with `WHOSAID_SPEAKER_DB=FILE`, or merge
  it into yours with `WHOSAID_SPEAKER_DB=FILE whosaid speakers export --out X.json` and then
  `whosaid speakers import X.json --merge`.

**Restore drill (a wiped Mac).** Test this once, with only the recovery identity:

```sh
# a fresh user account (or a new Mac), the recovery identity typed in from paper
whosaid backup restore s3://my-bucket/whosaid ~/meetings --identity ~/recovery.key
whosaid index ~/meetings
whosaid search ~/meetings "a phrase you know was said" --mode exact
whosaid watch install --into ~/meetings --source "..."   # from .backup/restored-watcher.json
```

The search must return hits. `test/backup_test.py` runs this drill on a synthetic workspace (a new
`HOME`, no daily key). Voices: with the biometric tier the registry comes back; without it,
re-enroll from the restored audio (`whosaid enroll --from MEETING/meeting.m4a ...`).

### `whosaid share`

```sh
whosaid share ~/meetings --to /Volumes/team/whosaid-alice --since 2026-10-01 --exclude-chat
#  -> prints the consent notice, what would leave (tiers, file counts, bytes), and exits 3
whosaid share ~/meetings --to /Volumes/team/whosaid-alice --since 2026-10-01 --exclude-chat --yes

# on the teammate's machine
whosaid share pull /Volumes/team/whosaid-alice ~/alice-meetings
whosaid index ~/alice-meetings --no-embed
WHOSAID_WORKSPACE=~/alice-meetings whosaid search "release date"   # and the MCP search tools
```

- **What leaves.** Text tier only unless `--tier text,audio` (or `index`). `--meetings A,B`,
  `--since YYYY-MM-DD` and `--exclude-chat` (Teams chat days) narrow the selection.
- **Voiceprints never leave.** `--tier biometric` is refused. Every shared JSON file has its
  voiceprint keys (`cluster_emb`, `embedding`, `centroid`, ...) stripped, and `_voice-groups.json`
  and `_reprocess-backups/` are never sent. A JSON file that cannot be parsed is skipped rather
  than sent unchecked.
- **Meetings that stay home.** An empty `_noshare` file in a meeting folder keeps it out of every
  share, as does `[share] never = ["2026-09-16-0703"]` in `whosaid.toml`. A `_retired` marker
  file, or a folder moved under `<ws>/_retired/`, is skipped too. Workspace roll-ups mention every
  meeting, so they are only sent when no meeting is held back. Otherwise the teammate rebuilds them
  from the shared meetings (`whosaid index` writes `_WIKI.md`).
- **First run.** The first share to a target prints a one-time notice that recording-consent and
  chat-export rules differ by organization and jurisdiction, then the plan, and sends nothing
  without `--yes`. Check your organization's policy before sharing recordings or chats.
- **A mirror.** Each run makes the target match the current selection: a meeting you later mark
  `_noshare` is deleted from the target. `_whosaid-share.json` on the target records which meetings
  were shared, what was held back (counts only), and a run history. `--prune-older-than` drops old
  meetings from the share.

### Targets

| Target | Form | Notes |
|---|---|---|
| Local disk, NAS mount | `/path` or `file:///path` | Must be outside the workspace. |
| S3-compatible | `s3://bucket/prefix` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (+ `AWS_SESSION_TOKEN`), `AWS_REGION` (default `us-east-1`). For MinIO, Ceph, R2 and other S3-compatible stores set `WHOSAID_S3_ENDPOINT` (or `AWS_ENDPOINT_URL`, or `[backup] s3_endpoint`), which switches to path-style URLs. Signed with SigV4 in the standard library; no boto3. |
| rclone | `rclone:REMOTE:path` | Anything `rclone config` knows: OneDrive, SharePoint, Google Drive, Dropbox, ... Needs the `rclone` binary (`WHOSAID_RCLONE` to point at one). |

### Scheduled backups from the watcher

```toml
[backup]
to = "s3://my-bucket/whosaid"
interval = "daily"            # hourly | daily | weekly | "12h" | "3d"; unset = off
tier = "text,audio,state,biometric"   # tiers for the scheduled pass
recipients = ["age1...daily", "age1...recovery"]   # or WHOSAID_BACKUP_AGE_RECIPIENT; plaintext = true opts out
identity = "~/.config/whosaid/backup.key"   # read by verify and gc
verify = "weekly"             # a read-back check on that schedule (with identity: a full text-tier restore + search)
# keep = 30                   # dated manifests kept on the target
# verify_query = "a phrase"   # what the full verify searches for
# alarms = false              # turn the alarms off
# prune_older_than = "1y"
```

With `interval` and `to` set, each `whosaid watch run` pass (the launchd agent) runs one backup
after ingest once the last backup to that target is older than the interval. A failed backup is
logged to `.watch.log`, recorded for `backup status`, and retried on the next pass; it never blocks
ingest. The pass raises an alarm (a macOS notification and an `ALARM` line in `.watch.log`) when
the last good backup is older than twice the interval, when no full verify has passed in 8 days,
or when `age` is missing. A missing `age` stops the scheduled backup instead of retrying it, and
is reported once, not on every pass; other alarms repeat at most daily while they last.

## Use it from an AI agent (MCP)

whosaid's local, private, GPU transcription and speaker diarization are also exposed as MCP tools,
so any MCP client — Claude Code, Claude Desktop, and others — can call them directly instead of
shelling out to the CLI. Launch is `whosaid mcp`, a stdio server that needs only `uv`, which whosaid
already requires; audio never leaves the machine, exactly as with the CLI.

Add it to your MCP client config:

```json
{
  "mcpServers": {
    "whosaid": { "command": "/ABSOLUTE/PATH/TO/whosaid", "args": ["mcp"] }
  }
}
```

`command` is the path to the `whosaid` script itself — the checkout's `./whosaid`, or the installed
`~/.local/bin/whosaid` symlink.

### Tool listing (`WHOSAID_TOOL_PROFILE`)

whosaid registers 50 tools, and their full `tools/list` is about 85 KB (~21k tokens), which a host
that loads tools eagerly pays before doing anything. So by default (issue #222, the same gateway
shape as cdp-toolkit 3.0) `tools/list` carries only 7: two meta-tools first, then the five tools
most sessions reduce to.

- `whosaid_search_tools {query?, limit?}`: no query returns the catalog by group (name and a
  one-line summary); an exact tool name returns its full description, `inputSchema` and
  annotations; anything else ranks matches by name, group, then description (`limit` 8, max 20).
- `whosaid_call_tool {name, arguments?}`: runs any tool by name through the server's own call
  path, so the result and errors equal a direct call. It refuses to wrap a meta-tool and is
  annotated not read-only, since it can reach the draft writers.
- `whosaid_search`, `whosaid_context`, `whosaid_meetings`, `whosaid_person`, `whosaid_live`.

Every other tool is still registered and still callable directly by name (the macOS app calls
`whosaid_draft_stage` that way); only the listing shrinks. The listing is read once at startup and
never changes during a connection (`listChanged` stays false). Groups: `search` (search, context,
items, item, person, meetings, prs, speakers, decisions), `live` (live, live_insights, live_ask, the
three live_explain writers, live_export_items, record_browser), `drafts` (the fourteen draft tools), `teams` (teams_live,
teams_calendar, teams_launch, teams_open_transcript), `workspace` (workspace_status, worklist, priorities,
tracking_suggestions, set_status), `voices` (transcribe, relabel, list_speakers, doctor,
enroll_from_file, samples, voice_groups, name_voice_group, reprocess).

| `WHOSAID_TOOL_PROFILE` | tools listed | `tools/list` (compact JSON) |
|---|---|---|
| before #222 (v1.42.2) | 43 | 67,798 bytes (~17k tokens) |
| unset or `gateway` (default) | 7 | 7,981 bytes (~2k tokens) |
| `gateway,drafts` | 17 | 25,875 bytes |
| `full` | 45 | 68,729 bytes |

A comma list adds groups to the gateway listing (`gateway,drafts,live`; the five always stay).
`full` lists everything, which also brings back per-tool host allowlists and permission rules
that can't tell tools apart once they go through `whosaid_call_tool`. An unknown group name stops
the server at startup with exit code 2 and a stderr line naming the known groups. The server
instructions shrank from 7,217 to under 2,048 characters (Claude Code's cap); the text they cut
moved, verbatim, into the `whosaid://guide` resource.

```bash
claude mcp add --scope user whosaid -e WHOSAID_TOOL_PROFILE=full -- whosaid mcp
```

| Tool | What it does |
|---|---|
| `whosaid_transcribe` | Transcribes + diarizes an audio file and writes the labeled transcript, speaker cards, and a sidecar for relabeling. |
| `whosaid_relabel` | Names `SPEAKER_NN` clusters and remembers them — saved to the local registry and auto-applied to every future transcript. Optional `roles` ({Name: role}) tags speakers (self/boss/peer/report/external). |
| `whosaid_list_speakers` | Read-only: lists enrolled voices and registry names (with role tags) already known. |
| `whosaid_doctor` | Read-only readiness check — models cached, deps present, mic/audio devices — run this first when a transcribe fails. |
| `whosaid_enroll_from_file` | Enrolls a named voice from an existing audio clip, no mic needed. |
| `whosaid_samples` | Exports one short representative WAV per speaker cluster (longest segment, clamped to `seconds`) so you can listen and confirm an identity before trusting a label. |
| `whosaid_reprocess` | Re-diarizes older meetings in a workspace (wraps `whosaid reprocess`, reusing the existing ASR). Mutating, but `dry_run` defaults to true: it reports the plan and changes nothing until you pass `dry_run=false`. |
| `whosaid_record_browser` | Records a browser meeting tab over the DevTools port. `action` is `start`, `stop` or `status`. Not read-only. Needs a browser started with `--remote-debugging-port`; no Screen Recording permission. Auto-stops when the call ends. |
| `whosaid_draft_new`, `whosaid_draft_write`, `whosaid_draft_verify`, `whosaid_draft_close`, `whosaid_draft_sent_check` | Write a chat draft into the [drafts outbox](#a-drafts-outbox-for-agent-written-chat-messages-whosaid-drafts) with its claims, stakeholders and any opt-in pages, then check the gates; `new` joins the recipient's open draft; `sent_check` marks staged drafts sent from the ingested chat. Not read-only. Local files only; never stages or sends. |
| `whosaid_drafts`, `whosaid_draft_stakeholders`, `whosaid_draft_stale`, `whosaid_draft_audit` | List, show or diff drafts and their revisions; rank who spoke about a topic; find drafts whose stakeholders said something new since verify; audit staged drafts across every chat for an edited or elsewhere send (a verdict, never a close). Read-only. |
| `whosaid_draft_sweep` | Outbox hygiene: orphaned drafts (owner session gone), fact-stale ones (a claim presumes a PR or ticket is pending when it merged or closed; PRs via your `gh`, `offline=true` skips it), drafts open past `open_ttl_days`, and rival drafts to one person with why they weren't joined and the `whosaid_draft_merge` call. Read-only. |
| `whosaid_live_explain_add`, `whosaid_live_explain_correct`, `whosaid_live_explain_recap` | Write a section, a correction or the final recap of the [live explainer page](#a-live-explainer-page-whosaid-live-explain) for the newest live call (or `session`). Local files only; not read-only. |
| `whosaid_live_export_items` | An ended call's explainer as rows (asks, questions, suggestions, decisions, next steps) with stable ids, owner, the verbatim transcript line and every source; `since` for every ended call after a stem; `format="csv"`. See [`export-items`](#a-live-explainer-page-whosaid-live-explain). Read-only. |
| `whosaid_teams_live` | The newest Teams chat messages (or chats, `action="chats"`) read from the Teams desktop app's local cache: offline, nothing to rate-limit, only what the app has synced. `text`, `person` and `chat` look at every message in the window; a `cut_off` line leads the answer when some are missing. Read-only. See [`whosaid teams live`](#whosaid-teams-live-teams-chats-live-from-the-desktop-apps-cache). |
| `whosaid_teams_calendar` | Your Teams meetings in a window (default today plus 7 days) read from the same local cache: subject, times (UTC and local), organizer, attendees, response, join URL, and with a workspace the recordings made during each. Says which weeks the cache covers. Read-only. See [`whosaid teams calendar`](#whosaid-teams-calendar-your-teams-calendar-from-the-same-cache). |

`enroll` and mic/app `record` stay CLI-only. They need an interactive terminal and
Microphone permission. The first `whosaid_transcribe` call downloads ~1.5 GB of models; call
`whosaid_doctor` first to check readiness.

### Workspace search tools (read-only)

The [workspace search](#search-your-meetings) layer is exposed too, so an agent can answer "what
did we decide about the budget" from the transcripts instead of reading them whole. Every tool
takes an optional `workspace` argument and otherwise uses `WHOSAID_WORKSPACE` from the server's
environment, then the workspace of the only installed `whosaid watch` agent (with several agents the
error lists them as `candidates`); successful responses carry `workspace_source` (`argument`,
`WHOSAID_WORKSPACE`, or `watch agent <label>`). There is no current-directory fallback. None of them rebuilds the index: `whosaid
index` (or the watcher) owns writes, and the tools read the index, corpora, and optional tracking ledger.

Search, the worklist and the chat reader answer short, so an agent spends few tokens on them:

- **Short is the default.** A search hit is its words, who, when, where and a score from 0 to 1 (`weak: true` under
  0.5). Empty fields are left out and a long turn is cut to the part that matches. `full=true` gives every field.
- **One size limit for the whole answer:** `max_tokens` (characters / 4; `0` means 2000 when short, no limit when full).
  It cuts at a whole hit, never inside one.
- **Nothing is dropped in silence.** `left_out` (`cut_off` for chats) counts what is missing and names the `offset` or
  the switch that shows it.
- **Narrow a search** with `speaker`, `meeting`, `since` / `until` (`YYYY-MM-DD`), `kind` (`chat` or `call`).
  Mail is neither, and `left_out.other_folders` counts what `kind` could not place. `newest=true` favors recent meetings. `context=N` adds N turns around each hit. `also` takes up to 9
  more searches, answered together with no line twice (`q` says which search found a hit).
- When no line has all the words of an `exact` search, the lines with the most of them come back and `note` says so.
  Quotes, `OR`, `NOT`, `prefix*` and column filters are never loosened.
- A copy of the same chat message in another folder is shown once, with the other folder in `also_in`. The same words
  said twice in calls stay two hits.
- Lines the meeting software posts in a chat by itself ("Recording has started") are counted, and shown with `posts=true`.

`whosaid search` in the terminal, and its `--json`, are unchanged.

| Tool | What it does |
|---|---|
| `whosaid_search` | Turn-level hits (meeting folder, timestamp, speaker, text, score) for one or several queries in `exact`, `meaning`, or `hybrid` mode, narrowed by speaker, meeting, dates and kind. |
| `whosaid_context` | The verbatim turns around one hit, so an agent reads a minute instead of a transcript. |
| `whosaid_decisions` | One meeting's decisions (or, with no `meeting`, the call being recorded), each with every supporting turn across all visits of its topic, a status, and the topic's "split across visits" / refined / reversed flags. Local engine only. |
| `whosaid_items` | Filter by owner, requester, status, type, kind, accepted ownership, or historical date. Numeric ID order, 50 per page by default, with counts, continuation offset, and a snapshot token. Compact rows preserve status and evidence availability. |
| `whosaid_item` | One item with its occurrences and timestamped commitments. |
| `whosaid_person` | A person's talk share, the commitments they made, and the asks they received. |
| `whosaid_meetings` | Every meeting folder with coverage figures. |
| `whosaid_prs` | Pull-request numbers mentioned in speech or in the notes. |
| `whosaid_speakers` | Talk share per speaker across the workspace. |
| `whosaid_workspace_status` | Whether the index exists, how many turns it holds, and whether Ollama is reachable. |
| `whosaid_worklist` | Ranked and reconciled commitments, filterable by tier, kind, status, acceptance and historical date. Short by default: 10 rows, real work before small promises ("I'll let you know"), open items nobody has mentioned for `[tracking] stale_after_days` left out and counted (`old=true` shows them), `since` for items last seen from a day on. `full=true` or `compact=true` gives pages of 50 with nothing left out. No saved item is ever changed. Timeouts include elapsed time and phase; current caches report generation time and freshness. `use_cache=true` reads the cache directly. Historical queries require live reconciliation. |
| `whosaid_priorities` | Current or historical priority assertions, optionally filtered to a configured leadership group, retaining evidence and conflicts. |
| `whosaid_tracking_suggestions` | Bounded local search for later completion evidence. Returns review-required candidates and limitations; never changes status. |

Resources, all reading `WHOSAID_WORKSPACE` (or the single watch agent's workspace): `whosaid://workspace/wiki` (`_WIKI.md`),
`whosaid://workspace/action-items` (`_ACTION-ITEMS.md`), `whosaid://workspace/index`
(`_INDEX.md`), and per meeting `whosaid://workspace/meeting/{folder}/transcript` and
`whosaid://workspace/meeting/{folder}/action-items`.

Register it with the workspace set. Claude Code:

```bash
claude mcp add --scope user whosaid -e WHOSAID_WORKSPACE=$HOME/meetings -- whosaid mcp
```

Kiro (`~/.kiro/settings/mcp.json`) and any client that takes the same JSON shape:

```json
{
  "mcpServers": {
    "whosaid": {
      "command": "whosaid",
      "args": ["mcp"],
      "env": { "WHOSAID_WORKSPACE": "/Users/<you>/meetings" }
    }
  }
}
```

Write the workspace as an absolute path (most clients do not expand `$HOME` inside `env`), and use
the absolute path to the `whosaid` script for `command` if it is not on the client's `PATH`.

### Key flags (on `whosaid <audio>…`)

| Flag | Meaning |
|---|---|
| `-o, --outdir DIR` | Output directory (default: alongside the input file). |
| `-m, --model NAME` | Whisper model to use. |
| `--accurate` | Use the full `large-v3` model (the default; kept for scripts). |
| `--fast` | Use `large-v3-turbo` for this run (faster, less stable on hard audio). |
| `-l, --lang LANG` | Force the transcription language. |
| `-f, --format FMT` | Output format: `txt`, `srt`, `vtt`, `tsv`, `json`, or `all`. |
| `-n, --name NAME` | Override the output base name (single input only; default: derived from the input filename). |
| `--speakers N` | Exact number of speakers. Overrides auto-detect (and any `--min/--max-speakers`). |
| `--min-speakers N` | Lower bound on the auto-detected speaker count. |
| `--max-speakers N` | Upper bound on the auto-detected speaker count; also lowers the hard cap of 20. Use a range when you know roughly who was in the room but not exactly — an estimate that lands on the bound is reported as unreliable rather than shipped as a result. |
| `--expected-speakers A,B,C` | Roster of people you expect in this recording (comma-separated, repeatable). Each name must already be a known voice — an enrolled clip or a registry entry. Clustering is **anchored** to their voiceprints: a turn within `--anchor-threshold` of one of them is pinned to that person, everyone else is clustered into new speakers, and a listed person who never speaks is dropped. This is the flag for a recurring team with varying attendance, where `--speakers N` would merge distinct people. |
| `--anchor-threshold F` | Per-turn cosine required before `--expected-speakers` pins a turn to a known voice. Default `0.70`; turns below it fall through to ordinary clustering rather than taking a low-confidence name. |
| `-j, --jobs N` | Parallel diarization workers for long audio (default: auto, ~cores−2, capped at 8). |
| `--chunk-seconds S` | Window length for parallel diarization (default: auto — about `--jobs` windows, min 300s). |
| `--no-chunk` | Diarize the whole file with sherpa's own clustering (no parallel chunking, no count estimator). |
| `--match-threshold F` | Cosine similarity a known voice must reach before it may claim a cluster (alias `--ref-threshold`). Default `0.50`; a cluster whose best candidate scores below `F` keeps its anonymous `SPEAKER_NN` label rather than taking a low-confidence name. Raise it (e.g. `0.6`) if you see wrong names, lower it to catch more. |
| `--absorb-threshold F` | Cosine similarity at which a *still-unnamed* cluster is folded into a known voice, merging phantom splits of one person. Default `0.85`. Applies to voices *not placed* in this meeting (see `--placed-absorb-threshold`). |
| `--placed-absorb-threshold F` | Lower absorb bar for a voice *already placed* in this meeting (it owns a cluster): a still-unnamed cluster folds into it at cosine `F` when most of its talk time is closest to that voice (seconds-weighted `talk_share` gate, [#77](https://github.com/sblattj/whosaid/issues/77)) and it is closer to that voice's own cluster than to its voiceprint by `0.035` (`sibling_sim`). Needs per-turn voiceprints, so `relabel --auto` and `--no-chunk` fall back to `--absorb-threshold`. Default `0.70`. |
| `--no-diarize` | Skip diarization; write the plain transcript only. |
| `--cloud` / `--local` | Use [cloud speech-to-text](#cloud-speech-to-text-opt-in-for-machines-that-cant-run-mlx) on this run even where MLX can run, or never on this run. |
| `--personal` / `--work` | Mark the recording personal (cloud speech-to-text may take it) or work (stays local unless `WHOSAID_CLOUD_ASR_WORK=allow`). Unmarked counts as work. |

### Environment variables

| Variable | Purpose |
|---|---|
| `WHOSAID_PYTHON` | Python 3.11+ interpreter for the helper scripts (default: auto-detected, see Quickstart). |
| `WHOSAID_MODEL` | Default Whisper model, overridden by `-m`. |
| `WHOSAID_LANG` | Default transcription language, overridden by `-l`. |
| `WHOSAID_VOICE_REFS` | Override the directory of enrollment voice clips (default: `voices/`). |
| `WHOSAID_SPEAKER_DB` | Local speaker registry of named voiceprints (default: `~/.config/whosaid/speakers.json`). Private, never pushed. |
| `WHOSAID_MATCH_THRESHOLD` | Default registry/reference match threshold, overridden by `--match-threshold` (default: `0.50`). |
| `WHOSAID_ABSORB_THRESHOLD` | Default absorb-pass threshold, overridden by `--absorb-threshold` (default: `0.85`). |
| `WHOSAID_PLACED_ABSORB_THRESHOLD` | Default absorb threshold for a voice already placed in the meeting, overridden by `--placed-absorb-threshold` (default: `0.70`; talk-share-gated). |
| `WHOSAID_ANCHOR_THRESHOLD` | Default per-turn anchoring threshold for `--expected-speakers`, overridden by `--anchor-threshold` (default: `0.70`). |
| `DIARIZE_EMB_NAME` | Speaker-embedding model. Default is NeMo `nemo_en_titanet_small.onnx` (English-native, ~2.5× faster than ERes2Net in sherpa's benchmark). Alternatives from the same release: `3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx` (English ERes2Net) or `…_zh-cn_…` for Mandarin. Registry voiceprints are keyed by model, so switching re-enrolls speakers. |
| `WHOSAID_REC_DEVICE` | avfoundation input device used by `record` and `enroll`. |
| `WHOSAID_INSTALL_DIR` | Command install directory used by `whosaid install` (default: `~/.local/bin`). |
| `WHOSAID_ACTION_ITEMS_HOOK` | Default action-items hook for `ingest --action-items` (transcript on stdin, markdown on stdout), overridden by `--hook`. |
| `WHOSAID_WORKSPACE` | Default meeting workspace for `index`, `search`, `context`, `graph`, `wiki`, `watch`, for the index-status line in `whosaid doctor`, and for the read-only workspace tools and resources of `whosaid mcp` (which, when it is unset, use the only installed watch agent's workspace). |
| `WHOSAID_TOOL_PROFILE` | Which tools `whosaid mcp` lists, read once at startup: unset or `gateway` (default: `whosaid_search_tools`, `whosaid_call_tool` and five everyday tools), `full`, or a group list such as `gateway,drafts,live`. Unlisted tools stay callable by name. See [Tool listing](#tool-listing-whosaid_tool_profile). |
| `WHOSAID_OWNER` | Whose action items a workspace tracks; overrides `[workspace] owner` in `whosaid.toml`. |
| `WHOSAID_TODAY` | `YYYY-MM-DD` the worklist treats as today when deciding whether a relative deadline (`today`, `tomorrow`, `by Friday`, …) is overdue, and the MCP item lists when they mark an item stale (default: the clock). |
| `WHOSAID_OLLAMA` | Ollama base URL for embeddings and the built-in summarizer (default: `http://127.0.0.1:11434`). Localhost is the only supported destination. |
| `WHOSAID_SUMMARIZER_MODEL` | Ollama model for `--engine ollama` (default: `qwen2.5:14b`); overrides `[summarizer] model`. |
| `WHOSAID_CLAUDE_BIN` | The `claude` binary for `--engine claude` when `[summarizer] claude_bin` is unset (default: `claude` on `PATH`, else `~/.local/bin/claude`). |
| `WHOSAID_TEAMS_IMAGE_HOSTS` | Comma list of hosts `whosaid teams live --fetch-images` may GET inline images from (subdomains included; default the Teams and Skype image hosts and `graph.microsoft.com`). |
| `WHOSAID_TEAMS_IMAGE_CACHE` | The Teams service worker CacheStorage directory `whosaid teams live --json` and `whosaid_teams_live` look up inline images in (default: `Service Worker/CacheStorage` beside the Teams IndexedDB directory). |
| `WHOSAID_TEAMS_CACHE` | The Teams IndexedDB directory, or one `.indexeddb.leveldb` store inside it (a named store is the one read), that `whosaid teams live/chats/sync/calendar`, `whosaid_teams_live` and `whosaid_teams_calendar` read; `--cache` takes the same (default: the new Teams desktop app's on macOS); `off` keeps `whosaid drafts` from reading it. |
| `WHOSAID_TEAMS_ORIGIN` | Which Teams store in that directory to read: `teams.microsoft.com` or `teams.cloud.microsoft` (default: the store `WHOSAID_TEAMS_CACHE` or `--cache` names, else whichever Teams wrote last). Same as `--origin` on `whosaid teams live/chats/sync/cache-status`. |
| `WHOSAID_BIN` | The `whosaid` command the watcher runs (default: the script that launched `whosaid watch`). |
| `WHOSAID_COMMITMENTS_HOOK` | Default hook for dev-commitments extraction (`ingest --commitments`), overridden per-run by `--hook`. Receives the transcript on stdin plus `WHOSAID_SPEAKERS`/`WHOSAID_ROLES`. |
| `WHOSAID_CLOUD_ASR` | Cloud speech-to-text: `off` (default), `fallback` (only where MLX can't run) or `always`; beats `[transcribe] cloud`. See [Cloud speech-to-text](#cloud-speech-to-text-opt-in-for-machines-that-cant-run-mlx). |
| `WHOSAID_CLOUD_ASR_WORK` | `allow` lets work recordings (unmarked ones included) go to the cloud; `deny` (default) keeps them local. Beats `[transcribe] cloud_work`. |
| `DEEPGRAM_API_KEY` | The Deepgram key cloud speech-to-text sends with each request. Never printed or logged. |
| `WHOSAID_LOCAL_ASR` | `off` treats this Mac as unable to run MLX, so `WHOSAID_CLOUD_ASR=fallback` uses the cloud (for a Mac without the memory for Whisper large-v3). |
| `WHOSAID_CLOUD_ASR_CHUNK_SECONDS`, `WHOSAID_CLOUD_ASR_TIMEOUT`, `WHOSAID_CLOUD_ASR_RETRIES`, `WHOSAID_CLOUD_ASR_MODEL` | Cloud chunk length (default 1200 s), per-request deadline (660 s), attempts per chunk (3) and Deepgram model (`nova-3`). |
| `HF_HOME` | Hugging Face cache location (where the Whisper model lands). |
| `SHERPA_DIARIZE_CACHE` | Diarization model cache location (default: `~/.cache/sherpa-diarization`). |

## Speaker identity: enrollment clips vs. the registry

whosaid has two independent ways to put a name on a `SPEAKER_NN` cluster, and knowing which one
is driving a given label matters — this was GitHub issue #1's other point of confusion.

**1. Enrollment clips (`voices/`, `WHOSAID_VOICE_REFS`).** Every `*.wav`/`*.m4a` file in the
directory is embedded *fresh on every transcribe* and passed to the diarizer as `--ref
Name=path` (the `--ref "$refname=$ref"` loop in the `whosaid` script, run before each diarize
call). Written by `whosaid enroll [Name]` (mic, or `--from FILE` to cut a clip from an existing
recording). Because a clip is re-embedded every run, it survives a `DIARIZE_EMB_NAME` change
with no extra step: the embedding is always current for whichever model is active.

**2. The registry (`~/.config/whosaid/speakers.json`, `WHOSAID_SPEAKER_DB`).** A JSON file of
`{name, model, embedding, added}` records, written once by `whosaid relabel SPEAKER_XX=Name`
(or `--save-speaker` on a transcribe) and reused forever with no re-embedding. Each entry is
keyed by the embedding `model` it was saved under, so switching `DIARIZE_EMB_NAME` silently
orphans every registry entry for the old model — they don't error, they just stop matching —
until you relabel again under the new model.

**Role tags.** A registry entry may carry an optional `"role"` string — the conventional set is
`self`, `boss`, `peer`, `report`, `external`, and free-form lowercase tags are allowed. Set one
with `whosaid relabel <base> --role Karen=boss` (repeatable) or the `roles` map on the MCP
`whosaid_relabel` tool; it is stored on the registry entry, preserved when the voiceprint is
re-saved, and rendered as `# Role: Karen = boss` header lines in `<base>.speakers.txt`, a
`Karen  [boss]` label on the speaker card, and a top-level `"roles"` key in the sidecar.
Roles carry semantics downstream: `self` marks your own voice, and a `boss`-roled speaker's
requests rank higher in action items and the [dev-commitments](#dev-commitments) corpus.

**Apply registry changes to historical meetings.** Relabeling a meeting updates that meeting;
use backfill to bring an existing workspace into line with the current registry:

```bash
whosaid backfill ~/meetings --dry-run   # inspect per-meeting changes and conflicts
whosaid backfill ~/meetings             # apply, then refresh all derived views
```

Backfill works from cached diarization sidecars without transcribing audio again. It preserves
transcript prose and transcript-only labels, updates speaker role headers and cards, and
regenerates heuristic commitments. Conflicting edits to a meeting's commitments are reported
before meeting files are written; reconcile those edits before retrying. Corpus curation,
including edited commitment text and statuses, survives source refresh. Roll-up fingerprints
each meeting's commitment inputs and roles and refolds only the meetings whose fingerprint
changed (or that are new or gone), keeping ids and curation; a `[commitments]` change in
`whosaid.toml` refolds every meeting. Run backfill after changing registry roles to update the
per-meeting inputs as well.

**Back up or move the registry.** Both commands respect `WHOSAID_SPEAKER_DB` and work without
loading a model:

```bash
whosaid speakers export --out ./speakers-backup.json
whosaid speakers import ./speakers-backup.json          # destination must not exist
whosaid speakers import ./speakers-backup.json --merge  # add non-conflicting entries
```

Exports preserve names, model identifiers, embeddings, roles, notes, and other registry metadata
inside a versioned format. Import validates the complete file before writing and refuses merge
conflicts. To deliberately replace every destination entry, use `--overwrite`; this also removes
voices absent from the backup. Export refuses an existing output path. Registry writes are
atomic and backup/import files have owner-only permissions. These files contain private
voiceprints: keep them out of source control and use a private, encrypted transfer when moving
them between machines. Enrollment audio in `voices/` is separate from the registry backup.
For an off-machine copy alongside the workspace, `whosaid backup <ws> --to TARGET --tier
text,biometric --recipient age1...` stores the registry age-encrypted, and `whosaid backup restore`
puts it back (see [Back up and share a workspace](#back-up-and-share-a-workspace)).

**Which one actually names a cluster.** `name_clusters()` (`lib/diarize_sherpa.py`) runs three
passes in order, and a later pass only touches a cluster the earlier ones left unnamed: (1)
registry one-best, (2) `--ref` enrollment clips, (3) absorb (folds a still-unnamed cluster into
a known voice — registry or clip — above `--absorb-threshold`). Passes 1 and 2 both gate on
`--match-threshold` (default `0.50`, env `WHOSAID_MATCH_THRESHOLD`): below it a cluster keeps
its anonymous label rather than take a low-confidence name. Two gates (#77) keep absent voices
out: a registry/ref voice cannot claim a cluster that scores at least as high against a voice
already placed in the meeting (the report records `matched: false` with `blocked_by`), and the
absorb pass may use the lower `--placed-absorb-threshold` (`0.70`) only for an already-placed
voice and only when at least 60% of the cluster's talk time (seconds-weighted) is in turns
closest to that voice (the decision field `talk_share`; the older per-turn `purity` is still
recorded for comparison) and the cluster sits at least `0.035` closer to that voice's own
cluster in this recording than to its voiceprint (`sibling_sim`), which keeps an unenrolled
speaker who merely sounds like an enrolled one anonymous; every other voice still needs
`--absorb-threshold` (`0.85`).

**Inspecting each.** `ls voices/` lists enrollment clips; `whosaid doctor` prints the registry's
voiceprint count and path; the MCP `whosaid_list_speakers` tool lists both at once.
`<base>.diarization.json`'s `registry_matches` records which pass named (or nearly named) every
cluster, so you can tell exactly which mechanism fired — and `whosaid samples <base>` lets you
listen to a clip per cluster to confirm a label before trusting either one.

**Transcript-only labels (`relabel --no-save`).** Naming a cluster doesn't have to mean rewriting the
registry. `whosaid relabel <base> SPEAKER_04=Alice_Example --no-save [--note TEXT]` renames the
cluster in the transcript and cards only and never writes to the registry — what you want when the
conversation makes the speaker obvious but the cluster doesn't represent one clean voice. That is
GitHub issue #19's case: in a 7-person meeting, `SPEAKER_04` was identifiable as Alice from what she
said, but her 176-turn cluster was a mixture of voices, and saving it would have replaced her
enrolled print with a degraded one. The label is stored in the sidecar under `local_labels` (with the
optional `--note` alongside it), so it survives `relabel --auto` and `whosaid samples`, and each
speaker card reads `Alice_Example  (transcript-only label; registry untouched)` so the label's
provenance is never in doubt. Related guard, on the other side of the same decision: the
registry-writing paths (`relabel` with an assignment, `transcribe --save-speaker`) now refuse to
replace an existing print whose similarity to the new cluster is below the match threshold (default
0.50) — pass `--force` to overwrite deliberately, or `--no-save` to label this transcript only.

**Strengthening a print (`relabel --blend`).** A plain relabel replaces the saved print with this
one cluster, so a print built from a 1:1 call can match the same person worse in a group meeting
recorded under different conditions. `whosaid relabel <base> SPEAKER_00=Alice_Example --blend`
averages the cluster into the existing print instead (mean of the two unit vectors, renormalized)
and records the source in the entry's `added` field as `<previous>+blend:<base>`. The similarity
guard above still applies. With no existing print, the cluster is saved as-is.

## How it works

```
 audio file
     |
     v
 MLX Whisper (Metal GPU)  ------------->  <base>.txt / .srt / .vtt / .tsv / .json
     |
     v
 sherpa-onnx diarization (CPU)  -------->  <base>.rttm
     |
     v
 cosine-match vs voices/*.wav  --------->  <base>.speakers.txt
```

Transcription and diarization run as two independent local stages that get merged at the end.
Transcription uses MLX Whisper (the full `large-v3`, `mlx-community/whisper-large-v3-mlx`, by default, or
`large-v3-turbo` with `--fast`) on the Mac's GPU via Metal, through a hallucination-hardened decode
path: the temperature-fallback ladder stays enabled, `condition_on_previous_text` is turned off, and
a hallucination-silence threshold keeps dead air from turning into repeated-token filler. Diarization
runs on the CPU via sherpa-onnx offline diarization: pyannote's `segmentation-3.0` ONNX model finds
who's speaking when, a speaker-embedding model (NeMo TitaNet-small by default, configurable via
`DIARIZE_EMB_NAME`) embeds each turn, and clustering (optionally hinted by
`--speakers N`) groups turns into speakers. Both diarization models are small (~30 MB total), ungated
GitHub releases — no Hugging Face token required — cached locally in `~/.cache/sherpa-diarization/`.

**Rolling back to turbo.** The default moved from `large-v3-turbo` to `large-v3` (steadier WER, about 1.85x
the transcription time on long meetings). To restore turbo, pass `--fast` for one run, or set
`WHOSAID_MODEL=mlx-community/whisper-large-v3-turbo` to make it persistent (`WHOSAID_MODEL` has always
been the default-model override; an explicit `-m`, `--fast` or `--accurate` wins over it).

Finally, every clip in `voices/` — plus every voiceprint in your local registry — is embedded the
same way and matched to a cluster by cosine similarity (a match at or above `--match-threshold`,
default 0.50, names the cluster);
unmatched clusters keep a `SPEAKER_00`-style label. Aside from the one-time model downloads,
everything runs in ephemeral `uv` environments, so there's no persistent Python install left behind
on your machine.

**Tell it who to expect.** When you already know the roster, `--expected-speakers Alice,Bob,Carol`
turns diarization from a guess into a lookup. Every listed name must already be a known voice (an
enrolled clip in `voices/`, or a registry entry), and clustering is then *anchored*: each turn's
voiceprint is compared to each expected person's, a turn at cosine ≥ `--anchor-threshold` (default
`0.70`) is pinned directly to that person, and only the *residual* turns — guests, strangers, and
the occasional turn that scored low — go through the ordinary count estimate and clustering. Anyone
on the list who never speaks is silently dropped, so one roster works for a standing meeting whose
attendance changes week to week. That is the difference from `--speakers N`: an exact count merges
two distinct people the moment fewer than N show up, and auto-detect over-segments and then leaves a
major speaker's averaged cluster unmatched. The threshold sits deliberately high — TitaNet-small
scores same-speaker turns at ~0.90 (p10 ~0.72) against ~0.25 for strangers (p90 ~0.45), and a false
anchor puts a real name on the wrong words, while a missed one merely falls through to clustering
where the absorb pass can still recover it. Each anchor's result (`turns`, `mean_cosine`) lands in
the sidecar under `anchors`, and each anchored cluster in `registry_matches` with `pass: "anchor"`.
Because anchoring needs per-turn voiceprints, this flag forces the chunked diarization path at any
recording length.

**Long recordings run in parallel.** For audio over ~15 minutes, diarization splits into
non-overlapping time windows that are segmented and embedded concurrently across CPU workers, then a
single global clustering pass over every turn's voiceprint recovers speakers that stay consistent
across window boundaries. Because the clustering sees all turns at once, it recovers the same
speakers as a single-pass run while finishing several times faster. Shorter recordings use the same
per-turn clustering over one window, so the speaker-count estimator and `--min-speakers`/`--max-speakers`
work at any length. Pass `--no-chunk` to use sherpa's whole-file clustering instead, or
`--jobs`/`--chunk-seconds` to tune it.

## Output files

| File | Contents |
|---|---|
| `<base>.txt` | Plain transcript. |
| `<base>.srt` | SubRip subtitles. |
| `<base>.vtt` | WebVTT subtitles. |
| `<base>.tsv` | Tab-separated segments with timestamps. |
| `<base>.json` | Full Whisper segment output. |
| `<base>.rttm` | Raw diarization turns, standard RTTM format. |
| `<base>.speakers.txt` | Speaker-labeled transcript: Whisper text merged with diarization turns and enrollment names; carries `# Role: NAME = ROLE` header lines when speakers have role tags. |
| `<base>.speaker-cards.txt` | One card per speaker with turn count, talk time, and representative snippets — read it to identify who each `SPEAKER_NN` is, then name them with `whosaid relabel`. |
| `<base>.diarization.json` | Cached segments + per-cluster voiceprints, so `whosaid relabel` can rename and persist speakers without re-diarizing. Also carries `registry_matches`, `source` (below), and, from v1.11.0, `whosaid_version`, which `whosaid reprocess` uses to skip meetings that need no re-diarization. |
| `<base>.samples/` | Created on demand by `whosaid samples <base>`: one short representative WAV per speaker cluster (`SPEAKER_NN[-Name].wav`), for a quick human listen before trusting an auto-label. |

A meeting workspace (`whosaid ingest --into <ws>`) adds these at the workspace root. Underscored
files are generated and safe to delete; the dotfiles are the watcher's working state.

| File | Contents |
|---|---|
| `<ws>/YYYY-MM-DD-HHMM/` | One meeting: the source audio, `transcript.*` outputs as above, and `action-items.md` / `action-items.json` when requested. |
| `_workspace.json` | The manifest: one entry per ingested meeting with its source sha256 (what makes ingest idempotent). |
| `_INDEX.md` | Coverage index and nothing-missing audit, from `whosaid roll-up`. |
| `_ACTION-ITEMS.md`, `_action-items.json` | The deduplicated action-item corpus and its state (stable `AI-NNN` ids, statuses, occurrences). Hand-editable. |
| `_search.db` | SQLite: FTS5 over every turn, stored embeddings, and the entity graph tables. Rebuilt by `whosaid index`; delete freely. |
| `_WIKI.md` | The generated wiki, regenerated by `whosaid index` and `whosaid wiki`. |
| `whosaid.toml` | Optional per-workspace settings (owner, groups, summarizer, search, watch). The one file here you write by hand. |
| `.watch_state.json`, `.watch.lock`, `.watch_staging/`, `.watch.log` | `whosaid watch` state: recordings already handled, the overlap guard, copies staged out of the Voice Memos store, and the agent's log. |

The sidecar's machine-readable extras, so a consumer never has to scrape stderr or shell out to
`ffprobe`:

| Sidecar key | Contents |
|---|---|
| `registry_matches` | One record per naming decision, **including near-misses**: `{"cluster": "SPEAKER_03", "name": "Alice", "similarity": 0.919, "threshold": 0.5, "matched": true, "pass": "registry"}`. `pass` is `registry`, `ref`, `absorb`, or `anchor`; `matched: false` means that decision did not identify the voice; a registry/ref record refused by the margin gate also carries `blocked_by` (the placed name), and an `absorb` record into an already-placed voice carries `talk_share` (the decision field: seconds-weighted share of the cluster's talk time in turns whose `best` known voice is the candidate and whose `score` is `>= 0.40`; matched when `>= 0.60`; turns weigh 1 each when spans are unavailable), `sibling_sim` (the cluster's best cosine to a cluster the candidate already owns in this meeting; also required: `>= similarity + 0.035`, null when no owner centroid is available, which refuses), `runner_up` / `runner_up_share` (the other known voice winning the most of the cluster's talk time, weighted like `talk_share`; null / 0 when none) and `second_placed` / `second_placed_sim` (the next voice placed in this meeting by centroid cosine; null when none), and `runner_up_any` / `runner_up_any_share` / `runner_up_any_sim` (the same runner-up with the meeting's other anonymous clusters competing too, plus the winning cluster's centroid cosine to the candidate; null when a known voice wins), and `runner_up_placed` / `runner_up_placed_name` / `runner_up_placed_share` / `runner_up_placed_sim` (the same with the clusters already named for other voices competing by their in-meeting centroids; `_name` is the owning voice), and `runner_up_placed_alone` / `_name` / `_share` / `_sim` (the same with ONLY those placed-cluster centroids competing, no voiceprints, so an enrolled voice absent from the meeting can't win), all recorded for blend tuning and not gated ([#77](https://github.com/sblattj/whosaid/issues/77)), and `purity` (recorded for comparison: fraction of the cluster's turns that agree), plus `turns`, the per-turn inputs behind it in time order (`start`, `end`, `score` against the candidate, `best` known voice and its `best_score`, scores to 4 dp, `start`/`end` null when unavailable) so the gate can be tuned offline: `purity` is the share of turns with `score >= threshold` and `best` equal to the record's `name`. After an anonymous fold, `cluster` points to the retained cluster and optional `original_cluster` records which original cluster supplied the similarity evidence. Refreshed by `whosaid relabel --auto`, and also printed in the transcribe JSON line. |
| `source` | Recording provenance: `{"path": "/abs/path.m4a", "duration_seconds": 1834.2, "creation_time": "2026-09-14T18:02:11.000000Z"}`. `creation_time` is the container tag, or `null` when the file carries none. |
| `roles` | Optional — present only when at least one speaker carries a registry role: `{"Karen": "boss"}`. Read by downstream consumers such as the commitments extractor. |
| `uncounted` | `["SPEAKER_NN", ...]` (empty when none): anonymous clusters (no name) with under 1 s of total talk. They are not in `num_speakers`, the speaker cards or the transcript's `# Speakers (N)` header (a `# Uncounted` line names them instead), and they are not workspace attendees; their words stay in the transcript under the `SPEAKER_NN` label and `relabel SPEAKER_NN=Name` still works (a named cluster always counts). `relabel --auto` re-applies the rule to existing meetings. |
| `backchannel` | One record per short reply split off at a turn boundary (issue #216): `{"side": "trailing", "start": 19.94, "end": 21.06, "text": "Exactly, right.", "from": "SPEAKER_00", "to": "SPEAKER_01", "action": "reassigned", "reason": "diarization"}`. `action` is `reassigned`, `kept` or `flagged`; `reason` is `diarization`, `voice` (with `scores`), `voice unclear` or `no voice evidence`. `relabel` replays these decisions, so a rename never re-decides a reply. Empty when none. |
| `attribution_uncertain_turns` | The flagged replies as transcript turns: `{"t_str": "00:00:19", "speaker": "Alice_Example", "text": "Exactly, right.", "candidate": "Bob_Example"}`. Search marks these turns `attribution_uncertain`. Rewritten by `relabel` with the current names. |
| `count_before_fold`, `count_after_fold`, `fold_note` | Physical speaker-cluster counts before and after the anonymous-phantom check, plus a note when it ran. Equal counts and `fold_note: null` mean no fold was applied. These counts do not claim that the remaining speakers were identified. Older sidecars are read as their observed `num_speakers` for both counts. |

In a meeting workspace, `ingest --commitments` additionally writes per-meeting
`commitments.md` / `commitments.json`, which `roll-up` folds into the workspace-level
`_COMMITMENTS.md` / `_commitments.json` corpus — see [Dev-commitments](#dev-commitments).

**Match confidence and the threshold.** Auto-naming only asserts a name when the cluster's cosine
similarity to a known voiceprint reaches `--match-threshold` (default `0.50`); below it the cluster
keeps its `SPEAKER_NN` label — see the `>= ref_threshold` guards in `name_clusters()`
(`lib/diarize_sherpa.py`). The default was raised from `0.40` to `0.50` because on real meeting
audio TitaNet-small produced wrong assertions in the 0.40–0.53 band, while genuine same-speaker
matches score far higher — in the end-to-end test the enrolled reference matches its cluster at
**0.986**, against **0.194** for the nearest stranger, so 0.50 sits in a wide empty gap. Use
`registry_matches` to see exactly how close every near-miss came, then lower the threshold
deliberately if a real speaker is being missed.

### Short replies at turn boundaries

Whisper often glues a quick reply onto the end (or start) of the other speaker's segment:
`...every service imports it. Exactly, right.` all lands on one speaker. When a segment ends
(or begins) with 1 to 3 reply words (`yeah`, `right`, `exactly`, `sure`, `okay`, `mhm` and
similar), set off by sentence punctuation, and another speaker's diarization turn sits within
2 s on that side, the reply is split into its own turn and decided:

1. Its word timestamps fall in the other speaker's diarization turn: **reassigned** to them.
2. Otherwise the two voiceprints vote on the reply's own audio (needs 0.5 s and a 0.10
   cosine margin): **reassigned** or **kept**.
3. No clear vote: the reply stays with the original speaker as its own turn, **flagged**
   `attribution_uncertain`.

Every decision is logged (`diarize: backchannel at 00:00:19 "Exactly, right.": reassigned
(SPEAKER_00 -> SPEAKER_01, diarization)`) and stored in the sidecar's `backchannel` key. A flagged
turn is listed in `attribution_uncertain_turns`, so `whosaid search` hits on it carry
`attribution_uncertain: true` with an empty `assertion_text`, commitments skip it, and a draft's
`verify` refuses a confirmed claim that cites it. Re-run `whosaid <audio> --reuse-asr` to apply
this to an existing transcript.

## Troubleshooting

- **`whosaid: command not found` after it used to work.** `whosaid install` makes
  `~/.local/bin/whosaid` a *symlink* to the checkout — it doesn't copy the implementation. If that
  checkout lived in a temp directory (`/tmp`, `/private/tmp`, `$TMPDIR`, e.g. a clone under
  `/private/tmp/whosaid-latest/`), the OS eventually purges it and the symlink starts pointing at
  nothing, so the shell reports a plain "command not found" with no hint why. `whosaid install`
  (and `./bootstrap.sh`) now refuse to install from a temp-directory checkout in the first place
  unless you pass `--force`. To fix an already-dangling install: clone/move the checkout to a
  stable location (e.g. `~/code/whosaid`) and run `whosaid install` again from there. Because the
  installed symlink itself is what's broken, `whosaid doctor` can't be run by name to confirm this
  — run `./whosaid doctor` from the fresh checkout instead; it reports a `DANGLING` install line
  when it finds this.
- **Enroll/record produces silence.** This is almost always a macOS microphone permission problem:
  go to System Settings → Privacy & Security → Microphone and grant access to your terminal app.
  macOS feeds an unauthorized app *silent zeros* instead of an error, so whosaid detects this by
  checking the captured volume rather than trusting a clean exit code.
- **Doesn't run on my Intel Mac.** MLX is Apple-Silicon-only, so whosaid requires an `arm64` Mac.
- **First run is slow.** The first `./bootstrap.sh` (or first transcribe, if you skip it) downloads
  the Whisper model (~1.5 GB) and the diarization models (~30 MB). Every run after that uses the
  local cache.
- **Long recordings degrade into repeated text.** This is Whisper's well-known
  hallucination/repetition-collapse failure mode, most likely on long or low-signal audio. It's why
  whosaid calls the `mlx-whisper` library directly (`lib/transcribe_mlx.py`) instead of the bare
  CLI: the bare CLI's single-temperature default is exactly the configuration that lets this happen,
  whereas the library call keeps the temperature-fallback ladder, disables conditioning on previous
  text, and applies a hallucination-silence threshold.
- **Speakers show up as `SPEAKER_00` / `SPEAKER_01` instead of a name.** No enrolled voice or
  registry entry matched closely enough. Read `<base>.speaker-cards.txt` to tell who each cluster is,
  then run `whosaid relabel <base> SPEAKER_01=Name` — this labels them and remembers them for next
  time. (Enrollment via `whosaid enroll <Name>` still works too.) Naming uses a cosine-similarity
  threshold (`--match-threshold`, default 0.50), so a short or noisy sample can fall just short of
  it. Check `registry_matches` in `<base>.diarization.json` for the exact similarity of every
  near-miss, then lower the threshold deliberately if a real speaker is being missed.
- **The same person shows up as two speakers (phantom split), or a known voice stays
  `UNIDENTIFIED`.** On long recordings the diarizer can split one voice across several clusters.
  A registry/enrolled voice names its single closest cluster, so the extra clusters used to stay
  unnamed. whosaid now runs an *absorb pass*: any still-unnamed cluster whose voiceprint is within
  `--absorb-threshold` (default 0.85) of a known voice is folded into that person, and the speaker
  cards merge those clusters into one card. To apply this to a transcript you already have, run
  `whosaid relabel <base> --auto` — it re-names from the registry + absorb pass with no
  re-transcription.
- **`relabel --auto` ignored a clip I enrolled, or keeps a name whose voiceprint I deleted.**
  `--auto` now matches the `voices/` enrollment clips (what `whosaid enroll NAME --from FILE`
  saves) the same way `transcribe` does, not just the registry. It also drops a name that an
  automatic pass (registry or absorb) gave a cluster once that name has neither a registry
  entry nor a `voices/` clip, and the freed cluster is re-named to a better match if one exists.
  Names you set yourself (`SPEAKER_NN=Name`, `--no-save` labels) are never auto-dropped; neither
  is a name from a sidecar that predates `registry_matches`, since its source is unknown, nor a
  name a `--ref` clip matched (that clip may live outside `voices/`; use `--forget`).
  `whosaid relabel <base> --auto --forget NAME` (repeatable) clears NAME from this meeting's
  clusters first, even a transcript-only label, then re-runs naming. The registry is untouched, so
  a NAME that is still enrolled and still matches can legitimately come back; delete the voiceprint
  as well if it should stay gone.
- **Distinct people get merged into one speaker (or the count is too low).** The speaker-embedding
  model must match the spoken language. whosaid defaults to an English-native model (NeMo
  TitaNet-small); on English audio the Mandarin-trained model cannot tell similar voices apart and
  collapses them. For
  predominantly Mandarin audio, set `DIARIZE_EMB_NAME` to the `…zh-cn…` model from the same release.
- **The speaker count looks one too high, with a cluster that has ~1 second of speech.** Forcing
  `--speakers N` too high can carve a phantom cluster out of crosstalk. Omit `--speakers` to
  auto-detect, which is usually more accurate.
- **Auto-detect reports far too many speakers on a long recording (it used to always say 20).**
  Fixed in the current version. The speaker count is now estimated by average-linkage
  agglomerative clustering of the per-turn voiceprints, cut at cosine `0.58` (env
  `WHOSAID_COUNT_THRESHOLD`; calibrated against real TitaNet-small embeddings, where
  same-speaker turns measure ~0.90 and different speakers ~0.25). The previous estimator
  compared each turn to a single earlier turn rather than to a cluster, so on any recording
  with real channel variation it kept opening new clusters until it pinned at the hard cap of
  20. The cap is now a **bound, not a target**: if the estimate lands on it, the count is
  reported as untrustworthy — a `WARNING:` line is written into `<base>.speaker-cards.txt` right
  under the count. Suspicious estimates first try stable clustering cuts using turns of at least
  one second, then assign the shorter turns. A short turn whose voiceprint is too far from those
  substantive voices prevents that fallback. `count_estimate` preserves the primary count and recovery evidence;
  `count_warning` explains the action taken or remaining uncertainty. On a problematic fresh auto
  run, whosaid also checks anonymous phantom clusters for repair
  after clustering and records `count_before_fold`, `count_after_fold`, and `fold_note` in the
  sidecar and MCP result. For an existing cached auto sidecar, run
  `whosaid relabel <base> --auto --fold-unknown`; it only merges confident anonymous clusters and
  does not give them names. Cached repairs preserve their original similarity evidence in
  `fold_evidence`, so repeating the command cannot create a chain of merges through averaged
  voices. Named speakers and transcript-only labels are protected. If you know roughly how many
  people were present, pass
  `--min-speakers`/`--max-speakers`; if you know exactly, pass `--speakers N`.
  When the count still saturates and the fallback abstains, the warning ends with
  `Try --max-speakers N`, and the sidecar and MCP result carry the same N as
  `suggested_max_speakers`. N counts the clusters that have at least 3 substantive turns
  at the normal cut. It is only a suggestion: the count itself does not change. To measure
  the estimator on your own recordings, see [docs/count-eval.md](docs/count-eval.md).
  The estimator runs at every recording length. Only `--no-chunk` skips it and uses sherpa's
  own clustering, which takes an exact count only, so a `--min-speakers`/`--max-speakers`
  range there is reported as unenforced unless the two are equal.
- **`whosaid search --mode meaning` says Ollama is unreachable, or `index` skipped embeddings.**
  Meaning and hybrid search need Ollama with `nomic-embed-text` on `127.0.0.1:11434`
  (`brew install ollama && brew services start ollama && ollama pull nomic-embed-text`, or point
  `WHOSAID_OLLAMA` at where it listens). Nothing else breaks: `index` still builds the full-text
  tables and `search` falls back to exact mode, and `whosaid doctor` prints an Ollama line so you
  can see which state you are in. Once Ollama is up, run `whosaid index <ws>` again to embed the
  turns that were skipped.
- **`no search index at <ws>/_search.db; run: whosaid index <ws>`.** Search, context, the graph
  views, and the MCP workspace tools only read the index; none of them builds it. Run
  `whosaid index <ws>` once (and again after adding meetings, or use `ingest --index` /
  `roll-up --index` / the watcher so it stays current). The same message from `whosaid doctor`
  means `WHOSAID_WORKSPACE` points at a workspace that has not been indexed yet.
- **`whosaid watch` never sees new memos, or `watch run` exits 3 with "cannot read the source".**
  The dedicated interpreter does not have Full Disk Access yet. Open System Settings, Privacy &
  Security, Full Disk Access, and add the exact path `whosaid watch install` printed (default
  `$HOME/.local/opt/whosaid-watch/bin/whosaid-watch`), then
  `launchctl kickstart -k gui/$(id -u)/<label>` or just wait for the next interval.
  `whosaid watch status --into <ws>` shows the label and whether the agent is loaded;
  `<ws>/.watch.log` has the pass-by-pass detail. Granting your terminal FDA instead would work but
  privileges everything you run from it, which is exactly what the dedicated binary avoids.

## Testing

`./test/e2e.sh` is a fully offline smoke test: it synthesizes a two-speaker dialog with two macOS
`say` voices, builds a one-clip voice enrollment for one of them, and runs the real transcribe +
diarize + name pipeline against it end to end — then asserts the speaker-labeled transcript names
the enrolled speaker and labels the other speaker distinctly. Run `./bootstrap.sh` once first so the
models are cached locally; the test itself makes no network calls.

`python3 test/decisions_test.py` and `./test/decisions_cli_test.sh` cover `whosaid decisions` (issue #213) on a synthetic call where one topic gets two decisions 28 minutes apart: both rows, each with its own turns, the split flag, agreed / proposed / contested, refinement and reversal, live entries with stable ids, and the Claude engine with a stub client (no process, no network).

`python3 test/live_explain_test.py` covers the live explainer (storage, rendering, the SVG sanitizer, corrections, the server's routes and SSE push, LAN tokens, the CLI and the opt-in engine against a fake client); `python3 test/live_items_test.py` covers export-items, the recap fallback and the status overlay; `bun test test/explain_assets_test.js` covers the page's word diff, load logic and checkbox state. Both are offline and use synthetic sections.

`./test/version_test.sh` is a fast, offline unit test that checks `whosaid version`, `--version`,
and `-V` all print a matching `whosaid X.Y.Z` line and exit 0.

`./test/install_guard_test.sh` covers the temp-directory install guard: refusal without
`--force`, success with it, `install --check-only`, and `whosaid doctor` detecting a dangling
install symlink.

`./test/enroll_from_file_test.sh` covers `whosaid enroll --from` in isolation (time-window parsing,
the 15s/silence floor, and the `--force` overwrite guard) with synthesized `say` audio — no model
download required.

`./test/stereo_channels_test.py` covers the mic-vs-app attribution for `record --app` stereo
files: per-turn sides, splitting mic-only runs out of a merged cluster, owner naming, and tag
detection on a real tagged file.

`./test/record_app_test.sh` covers `whosaid record --app` help text and flag errors, and typechecks
the Swift capture helper when `swiftc` is installed. Capture itself needs a display and a Screen
Recording grant, so it is not exercised.

`./test/samples_test.sh` covers `whosaid samples` (longest-segment picking, the `--seconds` clamp,
`--per-speaker`, naming, output format, and the `source`/`--audio` fallback) against a hand-written
sidecar and synthesized `say` audio — no model download required.

The workspace-search layer has its own offline tests, all against synthetic workspaces with
placeholder speakers and `--no-embed` so Ollama is never contacted:

- `./test/cli_test.sh` checks the launcher: every new command in `whosaid help`, usage hints and
  `--help` paths, then an end-to-end `roll-up`, `index`, `search`, `context`, `graph`, `wiki`,
  `roll-up --index`, `doctor`, and a stub `ingest --index` over a two-meeting workspace.
- `python3 test/backup_test.py` covers `whosaid backup`, `restore` and `share` on a synthetic
  workspace: tier classification, `--dry-run` listing exactly the upload set, incremental passes,
  byte-identical text-tier round trips (plaintext and age), voiceprints stripped without the
  biometric tier and intact with it, the state tier (drafts, watcher state, re-rooted watcher
  settings, 0600 modes), the watcher skipping restored audio by content hash, dated manifests,
  `--at`, `gc` deleting only unreferenced objects, `verify` catching corrupt and missing objects,
  `status` and the alarms (including a missing `age`), `init`, and the wiped-Mac drill (recovery
  identity only, restore, index, search), the `--force` conflict guard, pruning,
  every share exclusion (`_noshare`, `_retired`, `[share] never`, `--since`, `--meetings`,
  `--exclude-chat`), that a share never holds voiceprints, the registry or audio unless asked, and
  that a pulled share answers `whosaid_search` after `whosaid index`. SigV4 is checked against
  AWS's published example and the rclone adapter's commands through a fake runner. Set
  `WHOSAID_TEST_S3_ENDPOINT=http://127.0.0.1:PORT` to a local MinIO or `moto_server` to add the
  S3 round trips; the age tests need `brew install age`.
- `./test/search_test.sh` covers `lib/search.py`: the FTS5 build, exact queries with filters,
  `context`, `speakers`, `status`, and the no-Ollama fallback.
- `python3 test/graph_test.py` covers `lib/graph.py`: the entity tables, each view, and the wiki.
- `uv run --quiet --with websockets python test/stager_dom_test.py` runs the built-in stager's
  `--edit-sent` against a hand-written Teams chat fixture (`test/fixtures/stager-edit-dom/`) in
  jsdom under bun, behind a small CDP server: the stager's own JavaScript finds the message, opens
  Edit from the hover toolbar, replaces the text, and never saves or sends; and `--mention` with a
  one-letter last name against the fixture's @ picker, including a failed mention leaving no text. It needs `bun`; jsdom
  is installed once into `~/.cache/whosaid-test-jsdom`. Without bun it skips with a SKIP line
  (`WHOSAID_REQUIRE_DOM_TEST=1` makes that a failure).
- `python3 test/teams_chat_test.py` covers `whosaid teams ingest`: chat-day folders, turn
  parsing, name and role mapping, idempotent re-ingest, and a CLI ingest → index → search run.
- `node test/teams_scraper_pills_test.js` runs the Teams scraper against a stub DOM (no real
  Teams): a pressed filter pill is cleared before chats are listed, recorded on `__ts.pills`,
  warned about when the chat count changes, and restored at the end (#57).
- `python3 test/teams_manifest_test.py` covers audio-less folders in the roll-up and graph:
  `created` from the sidecar, the `kind` field, and `meetings --kind`.
- `python3 test/rollup_incremental_test.py` covers the incremental commitments refold (#98):
  only changed, new or removed folders refold, ids and curation hold, stripped cues and boss
  priority are re-derived, a `[commitments]` change keeps the full refresh with final-id
  logging, and fold-time review pairs survive.
- `python3 test/action_items_test.py` covers the built-in summarizer with a fake model:
  candidate selection, quote verification, section assignment, and the evidence block.
- `python3 test/eval_test.py` covers the action-item eval harness with fake models: the scorer,
  record and replay, and the reference backend's isolation.
- `./test/watch_test.sh` covers `lib/watch.py` against a temp source folder and a stub
  `whosaid`: the stable-mtime wait, staging, state, `--seed`, `--dry-run`, and the plist.
- `python3 test/mcp_descriptions_test.py` also checks the new read-only workspace tools.

`test/eval/run_eval.py` measures how good the built-in summarizer's drafts are. It runs the
pipeline over synthetic meetings with hand-labeled action items, reports precision, recall and
F1, and records each run so it can be replayed offline. It can also draft the same meetings with a
cloud model for comparison. That backend is opt-in developer tooling that sends only the committed
synthetic fixtures; whosaid itself never calls a cloud model. The recorded baseline is F1 0.717
for the default `qwen2.5:14b` against 0.921 for the Claude `opus` reference, and most of the gap is
precision. See [docs/eval.md](docs/eval.md).

`test/diarize_eval/` measures diarization on synthetic meetings. It assembles fake meetings from
text-to-speech voices with exact ground truth, then scores how many people whosaid found and
who it says spoke each turn, blind, with `--speakers N`, and with enrolled voices. Only the
scripted lines go to the TTS vendors, and only while the voice pool is rendered. The voices are
TTS, not real people. See [docs/diarize-eval.md](docs/diarize-eval.md).

`test/diarize_eval/release_gate.py --whosaid <build>` is the synthetic release gate: 14 fixed
synthetic meetings named through a throwaway speaker registry and `reprocess`, the `run.py`
modes, the live naming eval and a `live serve` / `live pull` round trip, held to the committed
`test/diarize_eval/gate_baseline.json`. Exit 0 pass, 1 regression, 2 cannot run (no voice pool).
See [docs/diarize-eval.md](docs/diarize-eval.md#release-gate-synthetic-fallback).

`test/live_diarize_eval.py` measures the speaker labels `whosaid live` shows during a call
against ground truth and against the retroactive pass on the same synthetic calls (fake
people, clips `test/diarize_eval` already rendered). `--fast` replays recorded Whisper output,
needs no network and prints both passes side by side; one call per real-call failure (a
handoff inside one segment, a short reply at a turn boundary, one person on a near and a far
mic, live and retro disagreeing) and a 42-minute call. `--gate` fails when live is more than
`--max-gap` points under retroactive or worse than the last release tag
(`--baseline-ref last-tag`). `--realtime` plays a call through a loopback capture and `live run`,
only into a virtual loopback device such as BlackHole, never speakers or headphones. See
[docs/live-diarize-eval.md](docs/live-diarize-eval.md).

`./test/roles_test.sh` covers speaker role tags offline: `--role`/`--save-role` validation, role
preservation across registry re-saves, the `# Role:` header lines in `.speakers.txt`, the
sidecar's `roles` key, and the `[role]` card label — no model download required.

`./test/commitments_test.sh` covers the dev-commitments extractor and corpus offline: cue,
negation, and question handling, `self`-role gating, boss-requested priority, the `CM-NNN`
roll-up dedupe and hand-edit reconcile, the semantic dedupe under `WHOSAID_EMBED_FAKE=1`
versus the difflib fallback when the embed server is unreachable, and the fragment filter
(clause hygiene, `min_words` at extraction and at fold, `--min-words`, the `[commitments]
min_words` key, and the dropped-fragments review sections); no model download required.

`./test/worklist_test.sh` covers the ranked worklist offline: every tier rule, ordering, why
strings, owner resolution (`--owner`, `me`, the toml owner, aliases), the CM + AI union and its
cross-source dedupe, `_WORKLIST-<Owner>.md` as a regenerated view, `--all-owners`, `--json`, and
the `whosaid commitments` launcher command.

The client setup and history regressions have focused suites as well:

- `./test/bootstrap_test.sh` exercises the no-Homebrew, required-tool, bottle-failure,
  and checksum-failure paths with isolated tool mocks.
- `python3 test/menubar_test.py` exercises the real plugin and watcher CLI, including
  active versus stopped PIDs, configured-source permissions, and first-run preferences.
- `uv run --with numpy python test/backfill_test.py` exercises historical backfill,
  corpus freshness and curation, dry-run behavior, malformed inputs, and rollback.
- `uv run --with numpy python test/backfill_header_test.py` checks that backfill keeps the
  `# Speakers (N)` header's membership (renames only, uncounted clusters off it) (#233).
- `python3 test/speaker_registry_migration_test.py` exercises private registry
  round trips, validation, conflict policies, permissions, and concurrent creation.

### Running the suites

`./test/run_all.sh` runs every suite (`test/*_test.{py,sh,js}`) with the dependencies it needs
and prints one PASS/FAIL line per file and a summary; `./test/run_all.sh drafts backup` runs only
the files whose names contain those words. Python suites get pyproject.toml's `test` dependency
group (numpy, `mcp[cli]`, websockets), `bun:test` files run under `bun test`, the rest under node.

Each suite can also be run directly; the runner depends on what it imports:

- `*.sh` suites: `./test/<name>.sh`.
- Stdlib-only Python suites (`graph_test.py`, `teams_chat_test.py`, ...):
  `python3 test/<name>.py`.
- numpy suites (`anchor`, `count_eval`, `diarize_absorb`, `diarize_recovery`, `estimate_k`,
  `max_speakers_hint`, `registry_matches`
  import numpy; `local_labels` and `backfill` need it for the CLI they drive):
  `uv run --quiet --with numpy python test/<name>_test.py`.
- MCP suites (`mcp_descriptions_test.py`, `mcp_workspace_tools_test.py`, `mcp_decisions_tool_test.py`,
  `mcp_live_tools_test.py`, and `mcp_gateway_test.py`, which spawns the real server over stdio, import `mcp`):
  `uv run --with "mcp[cli]" python test/<name>.py`.
- Fake-CDP suites (`record_browser_test.py`, `drafts_stager_test.py`, `stager_dom_test.py`) need
  websockets: `uv run --quiet --with websockets --with numpy python test/<name>.py`.
- `explain_assets_test.js` imports `bun:test`: `bun test ./test/explain_assets_test.js`.

Couplings to know before editing code:

- `test/graph_test.py` pins the `meeting` table as row tuples (`SELECT * FROM meeting`), the
  `meetings --json` output, and the `| folder | kind | created | ...` wiki table row, so adding a
  `meetings` column means editing those snapshots.
- A speaker-registry fixture's `model` must be an ONNX basename (`"<name>.onnx"`);
  `_validate_model` in `lib/speaker_registry.py` makes `read_json` reject anything else.
- Shell suites run under `set -o pipefail`, so never pipe a large output into `grep -q`
  (`printf '%s\n' "$OUT" | grep -q ...`): `grep -q` exits at the first match, `printf` dies of
  SIGPIPE and the pipeline fails, so a present needle reads as missing and `assert_not_contains`
  passes when it should fail. Use a here-string: `grep -qF -- "$needle" <<<"$OUT"` (#237).
- macOS has no GNU `timeout`. In-script deadlines use `perl -e 'alarm shift; exec @ARGV' <secs> <cmd>`
  (see `test/enroll_from_file_test.sh`).

## License

MIT — see [LICENSE](LICENSE).
