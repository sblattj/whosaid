#!/usr/bin/env python3
"""Short, narrowed answers of whosaid_search, whosaid_worklist and whosaid_teams_live.

The frozen made-up workspace (short_answers_set.py) checks cost and right lines; a tiny one checks each
rule by itself. Every call goes through the MCP functions and the real scripts.

    uv run --with "mcp[cli]" --with numpy python test/short_answers_test.py
"""
from __future__ import annotations

import no_real_teams  # noqa: F401  (first: scratch HOME, closed ports)
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "lib"))
import mcp_server as server  # noqa: E402
import search  # noqa: E402
import short_answers_eval as numbers  # noqa: E402
import short_answers_set as made_up  # noqa: E402
import teams_cache  # noqa: E402

OLD_HIT = {"meeting", "t_sec", "t_str", "speaker", "text", "score", "source", "file", "line", "snippet", "message_id",
           "provenance", "assertion_text", "quoted", "attribution_uncertain"}


def lines(answer) -> list[str]:
    return [h["text"] for h in answer["hits"]]


class Frozen(unittest.TestCase):
    """The seven searches: at most 40% of the old cost, and no right line lost."""

    @classmethod
    def setUpClass(cls):
        cls.now = numbers.measure()
        cls.before = json.loads((made_up.FIXTURES / "before.json").read_text())

    def test_the_set_is_the_frozen_one(self):
        for row in (made_up.FIXTURES / "FROZEN.sha256").read_text().splitlines():
            want, name = row.split()
            self.assertEqual(hashlib.sha256((REPO / name).read_bytes()).hexdigest(), want, name)

    def test_cost_and_right_lines(self):
        self.assertLessEqual(self.now["search_tokens"], 0.4 * self.before["search_tokens"])
        for name, old in self.before["searches"].items():
            self.assertEqual(len(old["places"]), len(self.now["searches"][name]["places"]), name)
            for then, now in zip(old["places"], self.now["searches"][name]["places"]):
                if then is not None:
                    self.assertIsNotNone(now, f"{name}: a line found before is gone")
        self.assertGreater(self.now["right_found"], self.before["right_found"])

    def test_worklist_cost_and_real_work(self):
        self.assertLessEqual(self.now["worklist"]["tokens"], 0.1 * self.before["worklist"]["tokens"])
        self.assertGreater(self.now["worklist"]["real_work_in_first_10"], self.before["worklist"]["real_work_in_first_10"])

    def test_tool_descriptions_grow_little(self):
        for part in ("all", "gateway"):
            self.assertLessEqual(self.now["tools"][part], 1.1 * self.before["tools"][part], part)


def call(ws: Path, folder: str, turns: list[tuple[int, str, str]], kind: str | None = None, name: str = "meeting") -> None:
    d = ws / folder
    d.mkdir()
    (d / f"{name}.speakers.txt").write_text("\n".join(
        f"[{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}] {who}: {text}" for s, who, text in turns) + "\n")
    source = {"path": "x.m4a"} if kind is None else {"kind": kind, "chat_name": folder}
    if re.match(r"\d{4}-", folder):
        source["creation_time"] = f"{folder[:10]}T09:00:00Z"
    (d / f"{name}.diarization.json").write_text(json.dumps({"source": source, "segments": []}))


class Search(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="whosaid-short-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.ws = ws = Path(cls.tmp.name) / "ws"
        ws.mkdir()
        cls.srv, url = made_up.stub_ollama()
        cls.addClassCleanup(cls.srv.shutdown)
        (ws / "whosaid.toml").write_text(f'[workspace]\nowner = "Alice_Example"\ntz = "UTC"\n[search]\n'
                                         f'ollama = "{url}"\nembed_model = "stub-embed"\n')
        call(ws, "2026-01-10-0900", [
            (1, "Bob_Example", "The parser budget is two weeks and not a day more."),
            (9, "Alice_Example", "Fine by me."),
            (12, "Bob_Example", "The turbine."),
            (15, "Bob_Example", "It needs a new bearing before anyone starts it again."),
            (20, "Carol_Example", "Which part?"),
            (22, "Alice_Example", "The gearbox."),
        ])
        call(ws, "2026-03-10-0900", [
            (1, "Carol_Example", "The parser budget is gone, we spent it in one week."),
            (30, "Bob_Example", "Filler " + "words and more words " * 60 + "then the zeppelin lands " + "and more words " * 60),
        ])
        call(ws, "2026-05-10-0900", [
            (0, "Dana Example", "parser budget numbers are in the sheet now"),
            (60, "Dana Example", "Meeting started"),
            (90, "Dana Example", "The recording for parser budget review is ready"),
            (120, "Bob Example", "the recording is ready whenever you want to cut it"),
        ], kind="teams-chat", name="teams")
        call(ws, "2026-05-10-0900-copy", [(0, "Dana Example", "parser budget numbers are in the sheet now")],
             kind="teams-chat", name="teams")
        call(ws, "hand-named", [(1, "Eli_Example", "Someone said the parser budget was a guess.")])
        for script in ("search.py", "graph.py"):
            subprocess.run([sys.executable, str(REPO / "lib" / script), "build", str(ws)], check=True, capture_output=True)

    def find(self, query, **kw) -> dict:
        out = server.whosaid_search(query, workspace=str(self.ws), **kw)
        self.assertTrue(out.get("ok"), out)
        return out

    def test_short_hit_has_words_who_when_where_score_and_nothing_empty(self):
        got = self.find("parser budget", mode="exact")["hits"]
        self.assertEqual(len(got), 4)
        for h in got:
            self.assertLessEqual({"meeting", "t_str", "speaker", "text", "score"}, set(h))
            self.assertLessEqual(set(h), {"meeting", "t_str", "speaker", "text", "score", "weak", "before", "date", "also_in"})
            self.assertTrue(all(v not in (None, "", [], {}) for v in h.values()), h)

    def test_full_hit_has_every_field_of_before(self):
        for mode in ("exact", "meaning", "hybrid"):
            got = self.find("parser budget", mode=mode, full=True)["hits"]
            self.assertTrue(got, mode)
            for h in got:
                self.assertLessEqual(OLD_HIT, set(h), mode)
        h = self.find("zeppelin", full=True, mode="exact")["hits"][0]
        self.assertGreater(len(h["text"]), 2000)
        self.assertIn("»zeppelin«", h["snippet"])

    def test_since_and_until(self):
        got = self.find("parser budget", mode="exact", since="2026-03-10", until="2026-03-31")
        self.assertEqual([h["meeting"] for h in got["hits"]], ["2026-03-10-0900"])
        self.assertEqual(got["left_out"], {"undated_meetings": 1})
        self.assertFalse(server.whosaid_search("x", workspace=str(self.ws), since="last week")["ok"])
        self.assertIn("invalid since", server.whosaid_search("x", workspace=str(self.ws), since="2026-13-01")["error"])

    def test_kind(self):
        chat = self.find("parser budget", mode="exact", kind="chat")
        self.assertEqual([h["speaker"] for h in chat["hits"]], ["Dana Example"])
        calls = self.find("parser budget", mode="exact", kind="call")
        self.assertEqual({h["speaker"] for h in calls["hits"]}, {"Bob_Example", "Carol_Example", "Eli_Example"})
        self.assertFalse(server.whosaid_search("x", workspace=str(self.ws), kind="mail")["ok"])

    def test_speaker_with_the_other_filters(self):
        got = self.find("parser budget", speaker="bob example", since="2026-01-01", kind="call", mode="exact")
        self.assertEqual([(h["meeting"], h["speaker"]) for h in got["hits"]], [("2026-01-10-0900", "Bob_Example")])

    def test_newest_first_only_when_asked(self):
        plain = self.find("parser budget", mode="exact", kind="call")
        newest = self.find("parser budget", mode="exact", kind="call", newest=True)
        self.assertEqual([h["meeting"] for h in newest["hits"]], ["2026-03-10-0900", "2026-01-10-0900", "hand-named"])
        self.assertEqual({h["text"]: h["score"] for h in plain["hits"]}, {h["text"]: h["score"] for h in newest["hits"]})

    def test_exact_falls_back_to_some_of_the_words_and_says_so(self):
        got = self.find("bearing for the parser budget weeks", mode="exact")
        self.assertIn("no line has all the words", got["note"])
        self.assertTrue(lines(got)[0].startswith("The parser budget is two weeks"))
        scores = [h["score"] for h in got["hits"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertNotIn("note", self.find("parser budget", mode="exact"))

    def test_operators_work_as_before(self):
        self.assertEqual(self.find('"budget parser"', mode="exact")["hits"], [])
        self.assertEqual(len(self.find("bearing OR zeppelin", mode="exact")["hits"]), 2)
        kept = lines(self.find("parser NOT gone", mode="exact"))
        self.assertTrue(kept)
        self.assertTrue(all("gone" not in t for t in kept))
        self.assertEqual(self.find("speaker : eli", mode="exact")["hits"][0]["speaker"], "Eli_Example")
        self.assertEqual(len(self.find("zepp*", mode="exact")["hits"]), 1)
        self.assertTrue(self.find("what's PR-42 (draft", mode="exact")["ok"])

    def test_hybrid_uses_both_for_a_long_question(self):
        h = self.find("does anyone know how much of the parser budget is left for two weeks", full=True)["hits"][0]
        self.assertEqual(h["source"], "both")

    def test_weak_and_strong_hits_are_told_apart(self):
        got = self.find("parser budget weeks", mode="exact", k=10)
        self.assertNotIn("weak", got["hits"][0])
        loose = self.find("bearing parser gondola harbour", mode="exact")["hits"]
        self.assertTrue(loose and all(h["weak"] and h["score"] < 0.5 for h in loose))

    def test_no_message_twice(self):
        got = self.find("parser budget numbers sheet", mode="exact")["hits"]
        self.assertEqual([h.get("also_in") for h in got if "numbers" in h["text"]], [["2026-05-10-0900-copy"]])

    def test_tiny_turns_are_shown_with_the_turn_beside_them(self):
        got = self.find("turbine", mode="exact")["hits"]
        self.assertEqual([h["text"] for h in got], ["The turbine. It needs a new bearing before anyone starts it again."])
        got = self.find("gearbox", mode="exact")["hits"][0]
        self.assertEqual((got["text"], got["before"]), ("The gearbox.", ["[00:00:20] Carol_Example: Which part?"]))

    def test_automatic_posts_are_left_out_and_counted(self):
        got = self.find("recording ready", mode="exact")
        self.assertEqual(lines(got), ["the recording is ready whenever you want to cut it"])
        self.assertEqual(got["left_out"]["posts"], 1)
        self.assertEqual(len(self.find("recording ready", mode="exact", posts=True)["hits"]), 2)

    def test_context_shows_no_line_twice(self):
        got = self.find("parser OR turbine", mode="exact", meeting="2026-01-10-0900", context=2)
        said = [t.split(": ", 1)[1] for h in got["hits"] for t in h.get("before", []) + h.get("after", [])] + lines(got)
        self.assertEqual(len(said), len(set(said)))
        self.assertTrue(any("Fine by me." in t for t in said))

    def test_several_searches_share_one_answer(self):
        got = self.find("parser budget", also=["zeppelin", "budget parser"], mode="exact")
        self.assertEqual(len(lines(got)), len(set(lines(got))))
        self.assertEqual({n for h in got["hits"] for n in h["q"]}, {1, 2, 3})
        again = self.find("parser budget", also=["parser budget", "", "zeppelin"], mode="exact")["hits"]
        self.assertEqual({tuple(h["q"]) for h in again}, {(1, 2), (4,)}, "numbered as the caller wrote them")
        self.assertEqual(got["hits"][1]["q"], [2], "each search gets its best line early")

    def test_size_limit_cuts_at_a_whole_hit_and_says_how_to_go_on(self):
        every = self.find("parser OR budget OR words OR ready OR bearing", mode="exact", posts=True)
        seen, offset = [], 0
        for _ in range(20):
            got = self.find("parser OR budget OR words OR ready OR bearing", mode="exact", posts=True, max_tokens=400, offset=offset)
            self.assertLessEqual(numbers.tokens(got), 400)
            seen += lines(got)
            if "left_out" not in got:
                break
            self.assertEqual(got["left_out"]["hits"], len(every["hits"]) - len(seen))
            offset = int(got["left_out"]["next"].split("=")[1])
        self.assertEqual(seen, lines(every))
        self.assertGreater(offset, 0)
        self.assertFalse(server.whosaid_search("x", workspace=str(self.ws), max_tokens=50)["ok"])

    def test_a_hit_too_big_for_the_limit_is_named(self):
        got = self.find("zeppelin", mode="exact", full=True, max_tokens=400)
        self.assertEqual(got["hits"], [])
        self.assertIn("raise max_tokens", got["note"])
        self.assertEqual(got["left_out"]["hits"], 1)

    def test_a_long_turn_is_cut_to_the_part_that_matches(self):
        text = self.find("zeppelin", mode="exact")["hits"][0]["text"]
        self.assertIn("zeppelin lands", text)
        self.assertRegex(text, r"\[\d+ more characters\]$")
        self.assertLess(len(text), 420)

    def test_hits_that_fit_nothing_wait_for_page_two(self):
        self.assertEqual((search.NOISE_UNDER, search.WEAK_UNDER), (0.3, 0.5))
        rows = [("bearing one two three four", 1.0), ("half of it is here now", 0.4), ("far away from all of it", 0.2)]
        found = {n: search._Found(search.Row(n, "2026-01-10-0900", "", "A", n * 500, "x", n, t), v, 0, True, False)
                 for n, (t, v) in enumerate(rows, 1)}
        real = search._rows_by_id
        with patch.object(search, "_score_one", lambda *a: (found, None, False)), \
                patch.object(search, "_rows_by_id", lambda c, ids: {**real(c, ids), **{n: f.row for n, f in found.items()}}):
            short = search.find(self.ws, ["x"], mode="exact")
            full = search.find(self.ws, ["x"], mode="exact", full=True)
        self.assertEqual([h["score"] for h in short["hits"]], [1.0, 0.4])
        self.assertEqual(short["left_out"], {"hits": 1, "weak": 1, "next": "offset=2"})
        self.assertEqual(len(full["hits"]), 3, "full, which the app asks for, holds nothing back")

    def test_newest_weighs_a_line_of_two_months_ago_well_under_a_new_one(self):
        rows = [("2026-01-10-0900", 1.0), ("2026-05-10-0900", 0.75), ("2026-05-10-0900", 0.5)]
        found = {n: search._Found(search.Row(n, m, "", "A", n * 500, "x", n, f"one two three four five {n}"), v, 0, True, False)
                 for n, (m, v) in enumerate(rows, 1)}
        real = search._rows_by_id
        with patch.object(search, "_score_one", lambda *a: (found, None, False)), \
                patch.object(search, "_rows_by_id", lambda c, ids: {**real(c, ids), **{n: f.row for n, f in found.items()}}):
            for newest, want in ((False, [1.0, 0.75, 0.5]), (True, [0.75, 1.0, 0.5])):
                got = search.find(self.ws, ["x"], mode="exact", newest=newest)
                self.assertEqual([h["score"] for h in got["hits"]], want)

    def test_also_takes_one_search_or_several(self):
        want = self.find("bearing", also=["zeppelin"], mode="exact")["hits"]
        self.assertEqual({n for h in want for n in h["q"]}, {1, 2})
        self.assertEqual(self.find("bearing", also="zeppelin", mode="exact")["hits"], want)

    def test_advice_never_denies_a_real_hit(self):
        for kw in ({"offset": 9}, {"full": True, "max_tokens": 400}):
            tmp = tempfile.TemporaryDirectory(prefix="whosaid-short-")
            self.addCleanup(tmp.cleanup)
            ws = Path(tmp.name)
            (ws / "whosaid.toml").write_text('[workspace]\nowner = "A"\ntz = "UTC"\n[search]\nembed = false\n')
            call(ws, "2026-01-05-0900", [(0, "Ann", "Recording has started"),
                                         (600, "Bob", "the recording of the crane " + "swings over the dock " * 120)],
                 "teams-chat", "teams")
            subprocess.run([sys.executable, str(REPO / "lib/search.py"), "build", str(ws)], check=True, capture_output=True)
            got = server.whosaid_search("recording", workspace=str(ws), mode="exact", **kw)
            self.assertEqual((got["hits"], got["left_out"]["posts"]), ([], 1))
            self.assertNotIn("only automatic", got.get("next_step", ""))
            self.assertIn("max_tokens" if "full" in kw else "past the last of 1", got["note"])

    def test_context_stays_in_its_meeting_and_a_missing_one_is_named(self):
        got = self.find("bearing", mode="exact", context=10)["hits"][0]
        around = " ".join(got.get("before", []) + got.get("after", []))
        self.assertIn("Fine by me.", around)
        self.assertNotIn("we spent it in one week", around)
        self.assertNotIn("gone", around)
        def chars(out):
            return len(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
        ask = {"mode": "exact", "full": True}
        alone = chars(search.find(self.ws, ["bearing"], **ask))
        whole = chars(search.find(self.ws, ["bearing"], context=10, **ask))
        self.assertGreater(whole - alone, 200)
        got = search.find(self.ws, ["bearing"], context=10, max_chars=whole - 20, **ask)
        self.assertEqual(len(got["hits"]), 1)
        self.assertNotIn("before", got["hits"][0])
        self.assertIn("ask for less context", got["note"])
        self.assertLessEqual(chars(got), whole - 20)
        got = search.find(self.ws, ["bearing"], max_chars=alone - 20, **ask)
        self.assertEqual(got["hits"], [])
        self.assertIn("raise max_tokens", got["note"])
        self.assertEqual(got["left_out"]["hits"], 1)

    def test_offset_past_the_end_says_so(self):
        got = self.find("bearing", mode="exact", offset=9)
        self.assertEqual((got["hits"], got["note"]), ([], "offset is past the last of 1 hits"))

    def test_common_words_left_out_of_an_exact_search_are_named(self):
        self.assertIn("no line has all the words", self.find("what about the bearing", mode="exact")["note"])

    def test_a_word_that_reads_as_json_is_still_a_search(self):
        import asyncio
        if not hasattr(server.mcp, "call_tool") or not hasattr(server.mcp, "_lowlevel_server"):
            self.skipTest("needs the real SDK")
        for word in ("null", "2026", '["a"]'):
            res = asyncio.run(server.mcp.call_tool("whosaid_search", {"query": word, "workspace": str(self.ws), "mode": "exact"}))
            self.assertIn('"ok"', str(res.content[0].text), word)
            self.assertNotIn("validation", str(res).lower())

    def test_without_the_model_it_searches_by_words_and_says_so(self):
        toml = self.ws / "whosaid.toml"
        saved = toml.read_text()
        self.addCleanup(toml.write_text, saved)
        toml.write_text(re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:9", saved))
        got = self.find("parser budget weeks left")
        self.assertIn("by words only", got["note"])
        self.assertTrue(got["hits"])

    def test_the_apps_call_and_the_cli_keep_their_fields(self):
        """The app reads these from the exact call it makes; `whosaid search --json` is unchanged."""
        swift = (REPO / "app/Sources/WhosaidApp/Model.swift").read_text()
        for tool in ("whosaid_search", "whosaid_worklist"):
            calls = re.findall(rf'mcp\.call\("{tool}", \[(.*?)\], timeout', swift)
            self.assertTrue(calls, tool)
            self.assertEqual(len(calls), swift.count(f'"{tool}"'), "a call this check does not see")
            for made in calls:
                self.assertIn('"full": .bool(true)', made)
        got = self.find("parser budget", k=25, full=True, posts=True)
        self.assertTrue(all({"meeting", "t_str", "t_sec", "speaker", "text"} <= set(h) for h in got["hits"]))
        cli = subprocess.run([sys.executable, str(REPO / "lib/search.py"), "query", str(self.ws), "parser budget", "--json"],
                             capture_output=True, text=True, check=True)
        self.assertEqual({frozenset(h) for h in json.loads(cli.stdout)}, {frozenset(OLD_HIT)})


class Statements(unittest.TestCase):
    """What must not be joined, hidden or misplaced."""

    def build(self, *folders, graph=True) -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="whosaid-short-")
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name)
        (ws / "whosaid.toml").write_text('[workspace]\nowner = "Alice_Example"\ntz = "UTC"\n[search]\nembed = false\n')
        for folder, turns, *more in folders:
            call(ws, folder, turns, *more)
        self.index(ws, graph)
        return ws

    def index(self, ws: Path, graph=True) -> None:
        for script in ("search.py", "graph.py")[:1 + graph]:
            subprocess.run([sys.executable, str(REPO / "lib" / script), "build", str(ws)], check=True, capture_output=True)

    def find(self, ws, query, **kw) -> dict:
        out = server.whosaid_search(query, workspace=str(ws), **{"mode": "exact", **kw})
        self.assertTrue(out.get("ok"), out)
        return out

    def test_the_same_words_said_twice_are_two_statements(self):
        said = "I have to drop off for another meeting now."
        cancel = "We should cancel the contract with the vendor."
        ws = self.build(("2026-01-05-0900", [(5, "Speaker_1", said)]),
                        ("2026-01-05-1400", [(5, "Speaker_1", said), (900, "Speaker_1", said)]),
                        ("alpha-notes", [(5, "Speaker_1", cancel)]), ("beta-notes", [(5, "Speaker_1", cancel)]),
                        ("2026-02-01-0900", [(5, "Bob", cancel)], "teams-chat", "teams"),
                        ("2026-02-02-0900", [(5, "Bob", cancel)], "teams-chat", "teams"),
                        ("2026-02-02-1000", [(5, "Ann", cancel), (60, "Bob", cancel)], "teams-chat", "teams"))
        self.assertEqual(len(self.find(ws, "another meeting")["hits"]), 3)
        self.assertEqual(len(self.find(ws, "cancel vendor")["hits"]), 6)

    def test_two_ids_are_two_messages_and_undated_chats_stay_apart(self):
        said = [(5, "Bob", "please move the harbour crane before noon")]
        ws = self.build(*[(f, said, "teams-chat", "teams") for f in ("2026-02-01-0900", "2026-02-01-1000", "dock", "yard")])
        self.assertEqual(sorted(len(h.get("also_in", [])) for h in self.find(ws, "harbour crane")["hits"]), [0, 0, 1])
        for ids, hits in ((("1", None), 3), (("1", "2"), 4), (("1", "1"), 3)):    # the app's own ids decide
            for folder, own in zip(("2026-02-01-0900", "2026-02-01-1000"), ids):
                seg = {"start": 5, "end": 6, "speaker": "Bob", "text": said[0][2], "epoch_ms": 5, "mid": own}
                (ws / folder / "teams.diarization.json").write_text(json.dumps(
                    {"source": {"kind": "teams-chat", "chat_name": folder, "creation_time": "2026-02-01T09:00:00Z"}, "segments": [seg]}))
            self.index(ws)
            self.assertEqual(len(self.find(ws, "harbour crane")["hits"]), hits, ids)

    def test_a_copy_is_compared_with_every_message_kept(self):
        said = [(5, "Bob", "please move the harbour crane before noon")]
        folders = ("2026-02-01-0900", "2026-02-01-1000", "2026-02-01-1100")
        ws = self.build(*[(f, said, "teams-chat", "teams") for f in folders])
        for ids in (("1", "2", "2"), ("1", "2", "1"), ("1", "1", "2"), (None, "1", "2"), ("1", None, "2")):
            for folder, own in zip(folders, ids):
                (ws / folder / "teams.diarization.json").write_text(json.dumps({
                    "source": {"kind": "teams-chat", "chat_name": folder, "creation_time": "2026-02-01T09:00:00Z"},
                    "segments": [{"start": 5, "end": 6, "speaker": "Bob", "text": said[0][2], "epoch_ms": 5, "mid": own}]}))
            self.index(ws)
            got = self.find(ws, "harbour crane")["hits"]
            self.assertEqual(sorted(len(h.get("also_in", [])) for h in got), [0, 1], ids)

    def test_many_notes_keep_to_the_limit_too(self):
        ws = self.build(("2026-01-05-0900", [(300 * n, "Ann", f"the crane number{n} is stuck again") for n in range(10)]))
        asks = [f"crane number{n} zeppelin{n}" for n in range(10)]
        whole = search.find(ws, asks, mode="exact")
        self.assertGreater(len(whole["note"]), search.MIN_CHARS)
        got = search.find(ws, asks, mode="exact", max_chars=search.MIN_CHARS)
        self.assertLessEqual(len(json.dumps(got, ensure_ascii=False, separators=(",", ":"))), search.MIN_CHARS)
        self.assertTrue(got["note"].startswith("..."))
        self.assertIn("raise max_tokens", got["note"])

    def test_a_damaged_chat_file_never_fails_a_search(self):
        said = [(5, "Bob", "please move the harbour crane before noon")]
        ws = self.build(*[(f, said, "teams-chat", "teams") for f in ("2026-02-01-0900", "2026-02-01-1000")])
        good = '{"start": 5, "mid": "%s", "text": "please move the harbour crane before noon"}'
        side = [ws / f / "teams.diarization.json" for f in ("2026-02-01-0900", "2026-02-01-1000")]
        side[0].write_text('{"segments": [' + good % "a" + "]}")
        for start in ("NaN", "Infinity", "1e999"):
            side[1].write_text('{"segments": [{"start": %s, "mid": "x", "text": "t"}, %s]}' % (start, good % "b"))
            self.assertEqual(len(self.find(ws, "harbour crane")["hits"]), 2, start)
        for text in ('{"segments": 5}', '{"segments": true}', "[" * 200000, "[]", "null", "", "{"):
            side[1].write_text(text)
            self.assertEqual(self.find(ws, "harbour crane")["hits"][0]["also_in"], ["2026-02-01-1000"], text[:20])
        side[1].unlink()
        self.assertEqual(len(self.find(ws, "harbour crane", full=True)["hits"]), 2)

    def test_kind_comes_before_undated(self):
        said = [(5, "Bob", "please move the harbour crane before noon")]
        ws = self.build(("2026-02-01-0900", said, "teams-chat", "teams"), ("dock", said, "teams-chat", "teams"),
                        ("hand-named", said), ("2026-01-01-mail", said, "outlook-mail"), ("2026-02-02-mail", said, "outlook-mail"))
        got = self.find(ws, "harbour crane", kind="chat", since="2026-01-15")
        self.assertEqual(len(got["hits"]), 1)
        self.assertEqual(got["left_out"], {"undated_meetings": 1, "other_folders": 1})

    def test_a_joined_turn_has_the_time_of_the_line_that_matched(self):
        ws = self.build(("2026-01-05-0900", [(0, "Ann", "Can someone look at the order today please"), (10, "Ann", "crane approved")]))
        got = self.find(ws, "approved")["hits"]
        self.assertEqual([(h["t_str"], h["text"]) for h in got],
                         [("00:00:10", "Can someone look at the order today please crane approved")])

    def test_kind_counts_what_it_cannot_place(self):
        turns = [(5, "Ann", "the harbour crane is stuck again today")]
        for graph in (True, False):
            ws = self.build(("2026-01-01-call", turns), ("2026-01-02-chat", turns, "teams-chat", "teams"),
                            ("2026-01-03-chat", turns, "teams-chat", "teams"), ("2026-01-04-mail", turns, "outlook-mail"),
                            graph=False)
            (ws / "2026-01-03-chat/teams.diarization.json").unlink()
            self.index(ws, graph)
            for kind, folder in (("chat", "2026-01-02-chat"), ("call", "2026-01-01-call")):
                got = self.find(ws, "harbour crane", kind=kind)
                self.assertEqual([h["meeting"] for h in got["hits"]], [folder])
                self.assertEqual(got["left_out"], {"other_folders": 2})

    def test_a_short_reply_hours_later_keeps_its_own_time(self):
        ws = self.build(("2026-01-05-0900", [(0, "Ann", "Can someone look at the crane order today please"),
                                             (25200, "Ann", "crane approved"), (25210, "Ann", "it ships on monday then with the rest")],
                         "teams-chat", "teams"))
        got = self.find(ws, "approved")["hits"][0]
        self.assertEqual(got["t_str"], "07:00:00")
        self.assertTrue(got["text"].startswith("crane approved it ships"), got)

    def test_people_are_not_automatic_posts(self):
        ws = self.build(("2026-01-05-0900", [(0, "Ann", "Sorry I left the meeting"), (300, "Bob", "the recording is ready"),
                                             (600, "Cat", "Recording has started"), (900, "Cat", "Bob Example joined the meeting")],
                         "teams-chat", "teams"))
        self.assertEqual(len(self.find(ws, "meeting")["hits"]), 1)
        self.assertEqual(self.find(ws, "recording ready")["hits"][0]["speaker"], "Bob")
        got = self.find(ws, "started")
        self.assertEqual(got["left_out"], {"posts": 1})
        self.assertIn("posts=true", got["next_step"])

    def test_a_message_that_only_looks_like_a_post_stays(self):
        said = ["My manager left the call.", "our client joined the meeting", "The Vendor left the call", "sales guy left the call"]
        ws = self.build(("2026-01-05-0900", [(300 * n, "Ann", t) for n, t in enumerate(said)]
                         + [(3000, "Cat", "Ludwig van Example left the call")], "teams-chat", "teams"))
        got = self.find(ws, "left OR joined")
        self.assertEqual({h["text"] for h in got["hits"]}, set(said))
        self.assertEqual(got["left_out"], {"posts": 1})

    def test_real_names_in_automatic_posts(self):
        for name in ("Maria dos Santos", "Karl zu Example", "Peter ten Hag", "Omar ibn Said", "Vincent d'Angelo", "An Nguyen",
                     "A. Example", "Eli_Example", "王小明"):
            self.assertTrue(search.AUTO_POST.fullmatch(f"{name} left the call"), name)

    def test_a_short_hit_counts_the_post_before_it(self):
        ws = self.build(("2026-01-05-0900", [(0, "Cat", "Recording has started"), (10, "Ann", "crane approved")], "teams-chat", "teams"))
        got = self.find(ws, "approved")
        self.assertNotIn("before", got["hits"][0])
        self.assertEqual(got["left_out"], {"posts": 1})

    def test_the_full_answer_keeps_to_its_limit(self):
        ws = self.build(("2026-01-05-0900", [(300 * n, "Ann", "the crane is stuck " + "x" * n) for n in range(60)]))
        for tokens in range(400, 900, 7):
            got = self.find(ws, "crane", full=True, k=10, max_tokens=tokens)
            self.assertLessEqual(server._answer_chars(got), tokens * 4)

    def test_turns_around_a_hit_hide_automatic_posts_too(self):
        ws = self.build(("2026-01-05-0900", [(0, "Ann", "the first crane is here today"), (300, "Cat", "Recording has started"),
                                             (600, "Bob", "the harbour gate is stuck again")], "teams-chat", "teams"))
        got = self.find(ws, "harbour", context=2)
        self.assertEqual(len(got["hits"][0]["before"]), 1)
        self.assertIn("the first crane is here today", got["hits"][0]["before"][0])
        self.assertEqual(got["left_out"], {"posts": 1})
        got = self.find(ws, "harbour", context=2, posts=True)
        self.assertEqual(len(got["hits"][0]["before"]), 2)

    def test_the_command_refuses_a_limit_nothing_fits_in(self):
        ws = self.build(("2026-01-05-0900", [(0, "Ann", "the crane " + "is stuck " * 300)]))
        def run(limit):
            return subprocess.run([sys.executable, str(REPO / "lib/search.py"), "find", str(ws), "--q=crane", "--mode=exact",
                                   "--full", f"--max-chars={limit}"], capture_output=True, text=True)
        self.assertEqual(run(100).returncode, 2)
        got = run(search.MIN_CHARS)
        self.assertEqual(json.loads(got.stdout)["hits"], [])
        self.assertLessEqual(len(got.stdout.strip()), search.MIN_CHARS)

    def test_odd_dates_and_an_old_index(self):
        turns = [(5, "Ann", "the harbour crane is stuck again today")]
        ws = self.build(("2026-13-45-0900", turns), ("2026-01-02-0900", turns))
        self.assertEqual(len(self.find(ws, "crane", newest=True)["hits"]), 2)
        import sqlite3
        db = sqlite3.connect(search.search_db(ws))
        db.executescript("CREATE TABLE m2 AS SELECT folder, created FROM meeting; DROP TABLE meeting; ALTER TABLE m2 RENAME TO meeting;")
        db.close()
        self.assertEqual(len(self.find(ws, "crane", kind="call")["hits"]), 2)

    def test_meaning_keeps_to_the_speaker_and_names_its_limit(self):
        srv, url = made_up.stub_ollama()
        self.addCleanup(srv.shutdown)
        ws = self.build(("2026-01-05-0900", [(n * 200, "Ann" if n % 2 else "Bob", f"the harbour crane number {n} is stuck")
                                             for n in range(240)]))
        (ws / "whosaid.toml").write_text(f'[workspace]\nowner = "A"\ntz = "UTC"\n[search]\nollama = "{url}"\nembed_model = "stub-embed"\n')
        self.index(ws)
        got = self.find(ws, "harbour crane", mode="meaning", speaker="ann", k=100)
        self.assertEqual({h["speaker"] for h in got["hits"]}, {"Ann"})
        last = self.find(ws, "harbour crane", mode="meaning", offset=95)
        self.assertNotIn("left_out", last)
        self.assertIn("only the 100 closest", self.find(ws, "harbour crane", mode="meaning")["note"], "page one says it too")
        self.assertIn("only the 100 closest", last["note"])

    def test_clip(self):
        for text, word in (("設計" * 275 + "橋梁" + "設計" * 50, "橋梁"),
                           ("Please read the turbine https://example.test/" + "a1/" * 150 + "gondola/" + "b2/" * 60 + " tail", "gondola")):
            cut = search._clip(text, [word], 360)
            self.assertIn(word, cut)
            left = int(re.search(r"\[(\d+) more characters\]$", cut).group(1))
            shown = re.sub(r"^… | …? ?\[\d+ more characters\]$", "", cut)
            self.assertEqual(left + len(shown), len(text))
            self.assertGreater(len(shown), 300)


class Worklist(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="whosaid-short-")
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        (self.ws / "whosaid.toml").write_text('[workspace]\nowner = "Alice_Example"\ntz = "UTC"\n[tracking]\nstale_after_days = 14\n')
        rows = [("2026-06-20-1000", "I'll let you know."), ("2026-06-20-1000", "I will rewrite the importer."),
                ("2026-06-21-1000", "I'll post it by Friday."), ("2026-02-01-1000", "I'll split the billing tests."),
                *[("2026-06-22-1000", f"I'll fix chart number {n}.") for n in range(12)]]
        items = [{"id": f"CM-{n:03d}", "text": text, "speaker": "Alice_Example", "status": "open", "first_seen": day,
                  "last_seen": day, "cue": "i'll", "priority": "high" if n == 1 else "normal",
                  "occurrences": [{"source": "transcript", "meeting": day, "line": n, "t_sec": n,
                                   "owner": "Alice_Example", "text": text}]} for n, (day, text) in enumerate(rows, 1)]
        self.corpus = self.ws / "_commitments.json"
        self.corpus.write_text(json.dumps({"next_id": 99, "items": items, "folded_meetings": sorted({d for d, _ in rows})}))
        env = patch.dict(os.environ, {"WHOSAID_TODAY": "2026-06-25"})
        env.start()
        self.addCleanup(env.stop)

    def todo(self, **kw) -> dict:
        saved = self.corpus.read_bytes()
        out = server.whosaid_worklist(workspace=str(self.ws), **kw)
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(self.corpus.read_bytes(), saved, "showing a list must not change it")
        return out

    def test_short_by_default(self):
        got = self.todo()
        self.assertEqual((got["count"], got["total"]), (10, 15))
        self.assertEqual(got["generated_from"], "4 meetings")
        self.assertEqual((got["left_out"]["items"], got["left_out"]["next"]), (5, "offset=10"))
        self.assertTrue(got["left_out"]["old"].startswith("1 open, not mentioned since 2026-06-11"))
        self.assertTrue(all(v not in (None, "", [], {}) for i in got["items"] for v in i.values()))
        self.assertNotIn("CM-004", json.dumps(got))
        token = got["snapshot_token"]
        self.assertEqual(token, self.todo(offset=10)["snapshot_token"])
        self.corpus.write_text(self.corpus.read_text() + "\n")
        self.assertNotEqual(token, self.todo(offset=10)["snapshot_token"], "a list that changed between pages shows")

    def test_real_work_comes_before_small_promises(self):
        ids = [i["id"] for i in self.todo(limit=50)["items"]]
        self.assertEqual(set(ids[-2:]), {"CM-001", "CM-003"})
        small = {i["id"] for i in self.todo(limit=50)["items"] if i.get("small")}
        self.assertEqual(small, {"CM-001", "CM-003"})

    def test_old_items_are_marked_when_asked_for(self):
        got = self.todo(old=True, limit=50)
        self.assertEqual([i["id"] for i in got["items"] if i.get("old")], ["CM-004"])
        self.assertNotIn("left_out", got)

    def test_since_is_about_last_seen(self):
        self.assertEqual(self.todo(since="2026-06-22")["total"], 12)
        self.assertEqual(self.todo(since="2026-01-01")["total"], 16)
        self.assertEqual(self.todo(since="2026-06-22", full=True)["total"], 12)
        for bad in ("May", "2026-13-01", "2026-02-30"):
            self.assertFalse(server.whosaid_worklist(workspace=str(self.ws), since=bad)["ok"], bad)

    def test_since_names_undated_items(self):
        corpus = json.loads(self.corpus.read_text())
        for item in corpus["items"][:3]:
            item["last_seen"] = item["first_seen"] = ""
        self.corpus.write_text(json.dumps(corpus))
        for kw in ({}, {"full": True}, {"compact": True}):
            self.assertEqual(self.todo(since="2026-06-22", **kw)["left_out"]["undated"], 3, kw)
            counts = [self.todo(since="2026-06-22", tier=t, **kw).get("left_out", {}).get("undated", 0) for t in ("P1", "P2", "P3")]
            self.assertEqual(sum(counts), 3, kw)

    def test_a_page_cut_by_size_has_a_token_and_a_too_big_item_a_note(self):
        got = self.todo(limit=15, max_tokens=400)
        self.assertLess(got["count"], 15)
        self.assertIn("snapshot_token", got)
        corpus = json.loads(self.corpus.read_text())
        for item in corpus["items"]:
            item["text"] = "rewrite the importer " * 200
        self.corpus.write_text(json.dumps(corpus))
        got = self.todo(max_tokens=400)
        self.assertEqual(got["items"], [])
        self.assertIn("raise it", got["note"])
        self.assertGreater(got["left_out"]["items"], 0)

    def test_paging_shows_every_item_once(self):
        ids, offset = [], 0
        while True:
            got = self.todo(offset=offset, max_tokens=400)
            self.assertLessEqual(numbers.tokens(got), 400)
            ids += [i["id"] for i in got["items"]]
            if "next" not in got.get("left_out", {}):
                break
            self.assertGreater(got["count"], 0, "a page that does not move on")
            self.assertEqual(got["left_out"]["next"], f"offset={offset + got['count']}")
            offset += got["count"]
        self.assertEqual((len(ids), len(set(ids))), (15, 15))

    def test_the_cached_list_in_a_timeout_keeps_to_the_limit(self):
        data = json.loads(subprocess.run([sys.executable, str(REPO / "lib/workspace.py"), "worklist", str(self.ws), "--owner",
                                          "me", "--json"], capture_output=True, text=True, check=True).stdout)
        meta = {"generated_at": "2026-06-24T10:00:00Z", "stale": False}
        for tokens in range(500, 1500, 50):
            for kw in ({}, {"full": True}):
                late = {"ok": False, "category": "timeout", "error": "timed out", "phase": "rank", "hint": ""}
                with patch.object(server, "_run_ws", lambda *a, **k: (None, late)), \
                        patch.object(server, "_worklist_cache", lambda *a: ((data, meta), None)):
                    got = server.whosaid_worklist(workspace=str(self.ws), max_tokens=tokens, **kw)
                self.assertIn("items", got["cached"])
                self.assertLessEqual(server._answer_chars(got), tokens * 4, kw)

    def test_full_and_compact_answer_as_before(self):
        raw = json.loads(subprocess.run([sys.executable, str(REPO / "lib/workspace.py"), "worklist", str(self.ws), "--owner",
                                         "me", "--json"], capture_output=True, text=True, check=True).stdout)
        for kw in ({"full": True}, {"compact": False}, {"full": True, "limit": 500}):
            got = self.todo(**kw)
            self.assertEqual(got["items"], raw["items"], kw)
            self.assertEqual(got["generated_from"], raw["generated_from"])
            self.assertIn("snapshot_token", got)
        got = self.todo(compact=True)
        self.assertEqual({frozenset(i) for i in got["items"]}, {frozenset(server._WORKLIST_COMPACT_KEYS)})
        self.assertEqual(got["count"], 16)
        cut = self.todo(full=True, max_tokens=2000)
        self.assertLess(cut["count"], 16)
        self.assertEqual((cut["omitted"], cut["next_offset"]), (16 - cut["count"], cut["count"]))


class TeamsLive(unittest.TestCase):
    def setUp(self):
        now = int(time.time() * 1000)
        people = [("Bob Builder", False), ("Ann Example", True), ("Cat_Coder", False)]
        self.messages = [{"chat_id": "19:a", "author": people[n % 3][0], "self": people[n % 3][1], "text": f"note {n}",
                          "epoch_ms": now - (81 - n) * 1000, "message_id": str(n), "file_only": False} for n in range(81)]
        self.messages[2]["text"] = "the Harbor crane is fixed"
        data = {"messages": self.messages, "chats": {"19:a": {}}, "self": {"name": "Ann Example"}, "account": None,
                "cache": "x", "read_at": "x", "read_seconds": 0, "cached": True}
        for name, value in (("load", lambda *a, **k: data), ("name_chats", lambda *a: {"19:a": "Dock"}),
                            ("image_cache_storage", lambda *a: None), ("http_image_cache", lambda *a: None)):
            p = patch.object(teams_cache, name, value)
            p.start()
            self.addCleanup(p.stop)

    def live(self, **kw) -> dict:
        got = server.whosaid_teams_live(**kw)
        self.assertTrue(got["ok"], got)
        return got

    def test_filters_look_at_every_message(self):
        got = self.live(text="CRANE harbor", limit=5)
        self.assertEqual([m["text"] for m in got["messages"]], ["the Harbor crane is fixed"])
        self.assertNotIn("cut_off", got)
        self.assertEqual(self.live(person="cat coder", limit=5)["total"], 27)
        self.assertEqual({m["author"] for m in self.live(person="me")["messages"]}, {"Ann Example"})

    def test_text_matches_from_the_start_of_a_word(self):
        for n, said in ((3, "crane border"), (4, "two crane orders"), (5, "see (order) for crane #42"), (6, "起重机订单")):
            self.messages[n]["text"] = said
        self.assertEqual([m["text"] for m in self.live(text="crane order")["messages"]],
                         ["two crane orders", "see (order) for crane #42"])
        self.assertEqual(self.live(text="#42")["total"], 1)
        said = "调用API接口 在Teams里 my_order_id PR42 20MB"
        self.messages[7]["text"] = said
        for word in ("api", "teams", "order_id", "42", "mb", "pr42 order"):
            self.assertIn(said, [m["text"] for m in self.live(text=word)["messages"]], word)
        self.messages[8]["text"] = "le coéquipier et l'équipe"
        self.messages[9]["text"] = "le coéquipier"
        self.assertEqual([m["text"] for m in self.live(text="équip")["messages"]], ["le coéquipier et l'équipe"])
        self.messages[10]["text"] = "předškolní złorder"
        self.assertEqual(self.live(text="škol")["total"], 0)
        self.assertEqual(self.live(text="złor")["total"], 1)
        for word in ("rder", "0mb"):
            self.assertNotIn(said, [m["text"] for m in self.live(text=word)["messages"]], word)
        self.assertEqual(self.live(text="订单")["total"], 1)

    def test_the_size_limit_covers_chat_names_and_the_image_report(self):
        for n, m in enumerate(self.messages):
            m["chat_id"] = f"19:{n}"
        names = {f"19:{n}": f"Chat about dock number {n}" for n in range(81)}
        report = {"port": 9333, "attempted": 40, "fetched": 0, "error": "e" * 900,
                  "failed": [{"url": "https://example.com/" + "u" * 300, "error": "no"}] * 40}
        real = teams_cache.messages
        with patch.object(teams_cache, "name_chats", lambda *a: names), \
                patch.object(teams_cache, "messages", lambda *a, **k: {**real(*a, **k), "images_fetch": report}):
            for kw in ({}, {"full": True}):
                got = self.live(max_tokens=400, **kw)
                self.assertLessEqual(numbers.tokens(got), 400, kw)
                self.assertEqual(got["images_fetch"]["failed_left_out"], 38)
                self.assertEqual(got["chats"], sorted({m["chat"] for m in got["messages"]}))
            self.assertGreater(self.live(max_tokens=400)["count"], 0)
            self.assertEqual(self.live(full=True)["images_fetch"], report)

    def test_a_cut_answer_says_so_first(self):
        got = self.live()
        self.assertEqual(list(got)[:2], ["ok", "cut_off"])
        self.assertIn("SHOWN 50 of 81 messages; 31 OLDER LEFT OUT", got["cut_off"])
        rest = self.live(offset=50)
        self.assertEqual(rest["count"], 31)
        self.assertEqual({m["text"] for m in got["messages"] + rest["messages"]}, {m["text"] for m in self.messages})
        self.assertNotIn("cut_off", self.live(limit=500))

    def test_short_and_full(self):
        self.assertEqual(set(self.live()["messages"][0]) - {"self"}, {"at", "author", "text"})
        full = self.live(full=True)
        self.assertLessEqual({"chat", "chat_id", "author", "self", "at", "epoch_ms", "message_id", "text"}, set(full["messages"][0]))
        self.assertLessEqual({"self", "read_at", "cached", "total", "count", "chats"}, set(full))
        small = self.live(max_tokens=400)
        self.assertLessEqual(numbers.tokens(small), 400)
        self.assertEqual(small["messages"][-1]["text"], "note 80", "the newest stay")
        self.assertIn(f"SHOWN {small['count']} of 81", small["cut_off"])

    def test_a_long_message_says_how_much_is_cut(self):
        self.messages[80]["text"] = "x" * 1500
        self.assertTrue(self.live()["messages"][-1]["text"].endswith("[500 more characters, full=true]"))
        self.assertEqual(len(self.live(full=True)["messages"][-1]["text"]), 1500)
        self.messages[80]["text"] = "crane " + "x " * 1500 + "the crane order is late" + " y" * 800
        got = self.live(text="crane order")["messages"][-1]["text"]
        self.assertIn("the crane order is late", got, "the part that matched is shown")
        self.assertIn(f"[{len(self.messages[80]['text']) - 1000} more characters", got)
        self.messages[80]["text"] = "an apple a day " * 1500 + "the crane is here" + " and all is well" * 200
        t0 = time.perf_counter()
        self.assertIn("the crane is here", self.live(text="a crane")["messages"][-1]["text"], "a common word hides no rare one")
        self.assertLess(time.perf_counter() - t0, 1)

    def test_chats_are_sized_and_filtered_too(self):
        rows = [{"chat": f"Dock {n}", "chat_id": f"19:{n}", "kind": "chat", "messages": 1, "members": [], "last_at": "x",
                 "last_from": "Bob", "last_text": "y" * 120} for n in range(200)]
        with patch.object(teams_cache, "chats", lambda *a: {"ok": True, "self": "Ann", "count": 200, "chats": rows}):
            seen, offset = [], 0
            while offset < 200:
                got = self.live(action="chats", offset=offset)
                self.assertGreater(got["count"], 0)
                self.assertLessEqual(numbers.tokens(got), 2000)
                self.assertIn(f"SHOWN {got['count']} of 200 chats", got["cut_off"])
                seen += [c["chat_id"] for c in got["chats"]]
                offset += got["count"]
            self.assertEqual(seen, [c["chat_id"] for c in rows])
            self.assertEqual(self.live(action="chats", full=True)["chats"], rows)
            self.assertEqual(self.live(action="chats", chat="dock 77")["total"], 1)
            self.assertFalse(server.whosaid_teams_live(action="chats", text="zebra")["ok"])

    def cli(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = teams_cache.main(["live", *args])
        return code, out.getvalue(), err.getvalue()

    def test_command_line(self):
        _, out, _ = self.cli()
        rows = out.splitlines()
        self.assertIn("SHOWN 50 of 81", rows[1])
        self.assertIn("SHOWN 50 of 81", rows[-1])
        self.assertRegex(rows[2], r"^\d\d-\d\d \d\d:\d\d  .+: note \d+$")
        _, out, _ = self.cli("--text", "crane", "--from", "cat")
        self.assertIn("the Harbor crane", out)
        self.assertNotIn("SHOWN", out)
        code, _, err = self.cli("--text", "nothing like it")
        self.assertEqual(code, 1)
        self.assertIn("with 'nothing like it'", err)
        _, out, err = self.cli("--json")
        self.assertEqual(json.loads(out)["total"], 81)
        self.assertIn("SHOWN 50 of 81", err)


if __name__ == "__main__":
    unittest.main()
