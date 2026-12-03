#!/usr/bin/env python3
"""
Offline test for issue #261: the speaker filter of `search.py query` (and so
whosaid_search speaker=) must find one person in both kinds of workspace folder.

Meeting folders hold transcript.speakers.txt and label a person `Alice_Example`;
Teams chat folders hold teams.speakers.txt and can label the same person
`Alice Example` (space form). Builds a synthetic workspace with one of each,
embeds it with a stub (no Ollama), then asserts that both spellings of the
name, any case, find the turns from both folders in exact, meaning and hybrid
mode, that `_` and `%` in the filter are literal (no LIKE wildcards), and that
`graph.py person` lists both labels for one query.

Run:  python3 test/search_speaker_label_forms_test.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "lib"))
import search  # noqa: E402

PASS = 0


def check(cond: bool, what: str) -> None:
    global PASS
    if not cond:
        print(f"FAIL: {what}", file=sys.stderr)
        sys.exit(1)
    PASS += 1


def fake_embed(_url, _model, texts, _timeout):
    # every turn mentions the budget; a positive constant-ish vector keeps all sims > 0
    return [search.normalize([1.0, (len(t) % 5) / 10.0, 0.1]) for t in texts]


def write_ws(ws: Path) -> None:
    (ws / "2026-01-05-0900").mkdir(parents=True)
    (ws / "2026-01-05-0900" / "transcript.speakers.txt").write_text(
        "[00:00:05] Alice_Example: the meeting budget is approved\n\n"
        "[00:00:20] Bob_Example: meeting budget noted\n\n"
        "[00:00:30] AliceXExample: an impostor budget line\n", encoding="utf-8")
    (ws / "2026-01-06-1000").mkdir(parents=True)
    (ws / "2026-01-06-1000" / "teams.speakers.txt").write_text(
        "# Speaker-labeled transcript: teams\n"
        "# Source: ms-teams-chat (Synthetic Chat), scraped 2026-01-06\n\n"
        "[10:00:00] Alice Example: the chat budget needs a review\n\n"
        "[10:01:00] Alice_Example: second chat budget message\n\n"
        "[10:02:00] Bob_Example: chat budget ok\n\n"
        "[10:03:00] Carol 100%: a budget line with a percent label\n", encoding="utf-8")


def files_for(ws: Path, mode: str, speaker: str) -> list[tuple[str, str]]:
    engine, hits, reason = search.query(ws, "budget", mode=mode, speaker=speaker, k=50)
    check(engine == mode, f"{mode} speaker={speaker!r} ran as {engine} ({reason})")
    return sorted((h.file, h.speaker) for h in hits)


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    try:
        ws = tmp / "ws"
        write_ws(ws)
        search.ollama_up = lambda *a, **k: True
        search.embed_texts = fake_embed
        summary = search.build(ws, embed=True)
        check(summary["segments"] == 7, f"7 segments indexed, got {summary['segments']}")

        want_alice = [("teams.speakers.txt", "Alice Example"),
                      ("teams.speakers.txt", "Alice_Example"),
                      ("transcript.speakers.txt", "Alice_Example")]
        for mode in ("exact", "meaning", "hybrid"):
            for spk in ("Alice_Example", "Alice Example", "alice example", "ALICE_EXAMPLE", "Alice  Example"):
                got = files_for(ws, mode, spk)
                check(got == want_alice, f"{mode} speaker={spk!r} covers meeting and chat folders: {got}")
            got = files_for(ws, mode, "Bob")
            check(got == [("teams.speakers.txt", "Bob_Example"), ("transcript.speakers.txt", "Bob_Example")],
                  f"{mode} first-name substring still covers both folders: {got}")
            got = files_for(ws, mode, "100%")
            check(got == [("teams.speakers.txt", "Carol 100%")], f"{mode} '%' is literal: {got}")
            got = files_for(ws, mode, "Alice_Ex")
            check(("transcript.speakers.txt", "AliceXExample") not in got,
                  f"{mode} '_' is not a one-character wildcard: {got}")

        # CLI path whosaid_search shells (search.py query --speaker --json)
        out = subprocess.run([sys.executable, str(REPO / "lib" / "search.py"), "query", str(ws), "budget",
                              "--mode", "exact", "--speaker", "Alice Example", "--json"],
                             capture_output=True, text=True, check=True).stdout
        check(sorted(h["file"] for h in json.loads(out)) ==
              ["teams.speakers.txt", "teams.speakers.txt", "transcript.speakers.txt"],
              f"CLI --speaker 'Alice Example' covers both folders: {out[:300]}")

        # whosaid_person shells graph.py person: one query lists both labels
        subprocess.run([sys.executable, str(REPO / "lib" / "graph.py"), "build", str(ws)],
                       capture_output=True, text=True, check=True)
        for who in ("Alice_Example", "Alice Example"):
            out = subprocess.run([sys.executable, str(REPO / "lib" / "graph.py"), "person", str(ws), who, "--json"],
                                 capture_output=True, text=True, check=True).stdout
            names = sorted(p["name"] for p in json.loads(out)["people"])
            check("Alice Example" in names and "Alice_Example" in names,
                  f"graph person {who!r} lists both label forms: {names}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"PASS: {PASS} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
