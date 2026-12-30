#!/usr/bin/env python3
"""The made-up workspace behind the short-answer tests and numbers.

Everything here is invented: people, meetings, chats and to-do items. build(ws) writes about 70 calls and 60
chat days (roughly 4,000 turns) over six months, the way whosaid writes them (chat days go through the real
teams_chat ingest), then builds the real index. Meaning search talks to stub_ollama(), whose vectors are word
bags with a shared constant part, so unrelated lines still look somewhat alike, as they do with a real model.
The random part has a fixed seed, so every build gives the same text.
"""
from __future__ import annotations

import json
import random
import re
import subprocess
import sys
import threading
import zlib
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / "test" / "fixtures" / "short_answers"
SEARCHES = FIXTURES / "searches.json"
TODAY = "2026-06-25"
PEOPLE = ["Alice_Example", "Bob_Example", "Carol_Example", "Dana_Example", "Eli_Example", "Farah_Example",
          "Speaker_3", "Speaker_7"]
OWNER = "Alice_Example"

SENTENCES = [
    "I looked at the storage numbers last night and they are roughly where we expected them to be",
    "the team wants to see the new layout before we decide anything about the menu",
    "we can move that ticket to the next sprint if nobody objects",
    "my worry is that the audit asks for logs we no longer keep",
    "the build was red this morning because of a flaky network test",
    "let's keep the bucket names short, people type them by hand",
    "I would rather fix the import first and then talk about the export",
    "the page is slow on old phones and fine everywhere else",
    "can somebody check whether the vendor answered our mail",
    "that change went out before the holiday and nobody complained",
    "the search box still loses focus when you paste a long line",
    "there is a new version of the library but the notes are thin",
    "we should write down who is going to be on call in the summer",
    "the refund screen shows the old total until you reload it",
    "I think the queue is the right place for this, not a cron job",
    "the numbers in the report were from the wrong week",
    "it starts fine and then the second worker never picks anything up",
    "the design has three states and we built two of them",
    "the certificate page in the admin tool needs a clearer title",
    "making the table sortable took longer than the table itself",
    "we agreed on the short name, the long one did not fit the button",
    "right now the most common question is where the settings went",
    "I can show the draft on Thursday if the data is ready by then",
    "nobody has touched that service since the spring and it shows",
    "the new storage class is cheaper but slower to read back",
    "a checklist would help, people forget the last step every time",
]
FRAGMENTS = ["Yeah.", "Right.", "Okay.", "Mm-hmm.", "Sure, sure.", "Got it.", "The export?", "On the cache.", "Exactly."]
PROMISES = ["I will let you know.", "I'll post it.", "I'll get back to you on that.", "I'll check.", "I'll send it over."]
WORK = [
    "I'll write the migration that splits the orders table by region",
    "I will rebuild the importer so it survives a half written file",
    "I'll add the missing index to the audit log and measure it",
    "I will replace the old login page with the shared one",
    "I'll move the image resize step out of the web server",
    "I will document how to restore a backup from the cold store",
    "I'll make the retry job stop after five attempts",
    "I will split the billing tests so they run in parallel",
]

# (folder, seconds into the call, speaker, words); a turn split in two sits on two rows
CALL_LINES = [
    ("2026-04-21-1000", 610, "Bob_Example", "I would start with a canary at five percent and watch the error rate for a day."),
    ("2026-05-12-1000", 900, "Carol_Example", "Bluegreen costs us a second cluster, so I am not a fan for the small services."),
    ("2026-05-19-1000", 1210, "Dana_Example", "I will own the rollback checklist and walk everyone through it on Thursday."),
    ("2026-05-26-1000", 1500, "Eli_Example", "We decided the nightly export moves to the new storage bucket after the audit, not before."),
    ("2026-06-02-1000", 700, "Bob_Example", "The feature freeze starts on the twenty second and ends after the holiday."),
    ("2026-06-02-1000", 760, "Alice_Example", "Farah will renew the signing certificate a week before the freeze, so nobody has to do it over the holiday."),
    ("2026-06-09-1400", 300, "Dana_Example", "The rollback checklist now covers the database step too."),
    ("2026-06-16-1000", 420, "Eli_Example", "The export is writing to the new bucket every night since Monday, no failures so far."),
    ("2026-06-23-1000", 500, "Carol_Example", "For search latency the thing that matters now is the cold cache, everything else is noise."),
    ("2026-06-23-1000", 980, "Bob_Example", "Invoice rounding is wrong for refunds only, the normal invoices are fine."),
]
# (local minute, chat, author, words, has a source id)
CHAT_LINES = [
    ("2026-06-10 09:12", "Docs Room", "Farah Example", "is the feature freeze also for the docs site?", True),
    ("2026-06-17 09:31", "Billing Room", "Dana Example", "the invoice rounding fix is in review, two people please", True),
    ("2026-06-24 09:05", "Search Room", "Carol Example", "search page latency is back under half a second with the warm cache", True),
]
POSTS = ["Meeting started", "Meeting ended 32m 10s", "Recording is ready", "Transcription has started",
         "The recording for Weekly invoice rounding review is ready",
         "Carol Example scheduled a meeting: search page latency review",
         "The meeting recap for Nightly export storage bucket sync is available"]


def _stamp(sec: int) -> str:
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _call_days() -> list[str]:
    days, d = [], date(2026, 1, 6)
    while d <= date(2026, 6, 24):
        days.append(f"{d.isoformat()}-1000")
        if d.day % 2:
            days.append(f"{d.isoformat()}-1400")
        d += timedelta(days=7 if len(days) % 3 else 3)
    return sorted({*days, *(f for f, *_ in CALL_LINES)})


def write_calls(ws: Path, rng: random.Random) -> list[str]:
    folders = _call_days()
    for folder in folders:
        rows, sec = [], 5
        while sec < 1500:
            if rng.random() < 0.22:
                rows.append((sec, rng.choice(PEOPLE), rng.choice(FRAGMENTS)))
                sec += rng.randint(2, 5)
                continue
            words = ". ".join(s[0].upper() + s[1:] for s in rng.sample(SENTENCES, rng.choice([1, 1, 2, 2, 3, 5]))) + "."
            rows.append((sec, rng.choice(PEOPLE), words))
            sec += max(6, len(words.split()) // 2)
        rows += [(s, who, words) for f, s, who, words in CALL_LINES if f == folder]
        rows.sort(key=lambda r: r[0])
        d = ws / folder
        d.mkdir()
        (d / "meeting.speakers.txt").write_text("\n\n".join(f"[{_stamp(s)}] {w}: {t}" for s, w, t in rows) + "\n")
        (d / "meeting.diarization.json").write_text(json.dumps({"source": {
            "path": "meeting.m4a", "creation_time": f"{folder[:10]}T{folder[11:13]}:{folder[13:15]}:00Z",
            "duration_seconds": 1500}, "segments": []}))
    # one hand-named folder without a date
    d = ws / "kickoff-notes"
    d.mkdir()
    (d / "meeting.speakers.txt").write_text("[00:00:04] Eli_Example: A canary is a must for the first release of the new service.\n")
    return folders


def write_chats(ws: Path, rng: random.Random) -> None:
    sys.path.insert(0, str(REPO / "lib"))
    import teams_chat
    recs = []

    def add(when: datetime, chat: str, author: str, text: str, with_id: bool = True) -> None:
        ms = int(when.timestamp() * 1000)
        recs.append({"chat": chat, "chat_id": "19:" + chat.lower().replace(" ", "-") + "@thread.v2", "author": author,
                     "epoch_ms": ms, "text": text, **({"message_id": str(ms)} if with_id else {})})

    rooms = ["Billing Room", "Docs Room", "Search Room", "Release Room"]
    planted = {(w[:10], c) for w, c, *_ in CHAT_LINES}
    day = datetime(2026, 1, 7, tzinfo=timezone.utc)
    while day <= datetime(2026, 6, 24, 23, tzinfo=timezone.utc):
        room = rooms[day.toordinal() // 3 % 4]
        if (day.date().isoformat(), room) not in planted:
            at = day.replace(hour=13)
            for _ in range(rng.randint(6, 16)):
                at += timedelta(seconds=rng.randint(40, 900))
                who = rng.choice(PEOPLE[:6]).replace("_", " ")
                if rng.random() < 0.2:
                    add(at, room, who, rng.choice(POSTS))
                elif rng.random() < 0.25:
                    add(at, room, who, rng.choice(FRAGMENTS).lower())
                else:
                    add(at, room, who, rng.choice(SENTENCES))
        day += timedelta(days=3)
    for when, room, who, text, with_id in CHAT_LINES:
        at = datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        add(at, room, who, text, with_id)
        add(at + timedelta(minutes=3), room, "Bob Example", "thanks, looking now")
        add(at + timedelta(minutes=9), room, "Bob Example", rng.choice(POSTS))
    export = ws.parent / "export.json"
    export.write_text(json.dumps(recs))
    teams_chat.ingest(export, ws, tz_flag="UTC", now=datetime(2026, 6, 25, tzinfo=timezone.utc))
    # an older copy of the billing chat day, saved before message ids were kept
    src = ws / "2026-06-17-0931"
    copy = ws / "2026-06-17-0931-2"
    copy.mkdir()
    (copy / "teams.speakers.txt").write_text((src / "teams.speakers.txt").read_text())
    side = json.loads((src / "teams.diarization.json").read_text())
    for seg in side["segments"]:
        for key in ("message_id", "msg_id", "id"):
            seg.pop(key, None)
    side["source"]["chat_id"] = None
    side["source"]["chat_name"] = "Billing Room (old copy)"
    (copy / "teams.diarization.json").write_text(json.dumps(side))


def write_todo(ws: Path, rng: random.Random, folders: list[str]) -> None:
    """About 240 open items: one in five is real work, the rest are small promises; most are months old."""
    items = []
    for n in range(240):
        real = n % 5 == 0
        folder = folders[(n * 7) % len(folders)] if n % 8 else folders[-1 - n // 8 % 4]
        text = f"{WORK[n // 5 % len(WORK)]} (part {n // 5 + 1})." if real else PROMISES[n % len(PROMISES)]
        if not real and n % 3 == 0:
            text = text[:-1] + " by Friday."
        items.append({"id": f"CM-{n + 1:03d}", "text": text, "speaker": OWNER, "status": "open",
                      "priority": "high" if n % 6 == 1 else "normal", "requested_by": "Bob_Example" if n % 6 == 1 else "",
                      "first_seen": folder, "last_seen": folder, "cue": "i'll",
                      "occurrences": [{"source": "transcript", "meeting": folder, "line": n + 1, "t_sec": 30 + n,
                                       "owner": OWNER, "text": text}]})
    (ws / "_commitments.json").write_text(json.dumps({"next_id": 241, "items": items, "folded_meetings": folders}))


# ---- stub model ---------------------------------------------------------------------------
SAME = {"decide": "decid", "decided": "decid", "moving": "move", "moves": "move", "nightly": "night",
        "renewal": "renew", "better": "faster", "making": "make"}
DIM = 512


def embed(text: str) -> list[float]:
    v = [0.0] * DIM
    words = [SAME.get(w, w.rstrip("s")) for w in re.findall(r"[a-z0-9]+", text.lower())]
    for w in words:
        v[1 + zlib.crc32(w.encode()) % (DIM - 1)] += 0.4 if len(w) < 4 else 1.0
    v[0] = max(1.0, sum(x * x for x in v)) ** 0.5   # the part every line shares: cosine of about 0.5 for strangers
    return v


class _Stub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({"models": []})

    def do_POST(self):
        got = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self._send({"embeddings": [embed(t) for t in got.get("input") or []]})


def stub_ollama() -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def build(ws: Path, ollama: str) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20260625)
    (ws / "whosaid.toml").write_text(f'[workspace]\nowner = "{OWNER}"\ntz = "UTC"\n[search]\nollama = "{ollama}"\n'
                                     'embed_model = "stub-embed"\n')
    folders = write_calls(ws, rng)
    write_chats(ws, rng)
    write_todo(ws, rng, folders)
    for script in ("search.py", "graph.py"):
        subprocess.run([sys.executable, str(REPO / "lib" / script), "build", str(ws)], check=True, capture_output=True)
