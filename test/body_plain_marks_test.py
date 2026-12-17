#!/usr/bin/env python3
"""body_plain keeps literal _ and * (#286): a draft naming fleet_outbox.py or ls *.py matches its post, in
`drafts posted` (Teams cache) and `drafts arrived` (rendered page). Made-up data only."""

import io
import json
import os
import sys
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # Q849: no test may start or quit the real Teams app
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import drafts  # noqa: E402
import drafts_arrived as da  # noqa: E402
import drafts_stager as ds  # noqa: E402
import teams_cache as tc  # noqa: E402

ME = "8:orgid:aaaaaaaa-0000-0000-0000-00000000000a"
BOB = "8:orgid:bbbbbbbb-0000-0000-0000-00000000000b"
THREAD = "19:5c3f0a1b2d4e6f88@thread.v2"
T0 = 1_760_000_000_000
MENTION = '<span itemtype="http://schema.skype.com/Mention">⁠{}</span>'

GLOB = "the fix is in fleet_outbox.py, run ls *.py to see it"
CORPUS = [
    GLOB,
    "snake_case_name and 2 * 3 * 4",
    "see **the plan** and *this* in fleet_outbox.py, then `ls *.py`",
    "__init__.py and *.md and a_b_c",
    "# Head\n\n- one_two\n- three *it*\n\n1. x * y\n2. [the PR](https://example.test/pr/7) _z_",
    "a line\nanother_line *with* emphasis\n\nnext para",
    "```\nls *.py\nfleet_outbox.py\n```\nafter_code",
    'the <span style="color:red">st_ag*ing</span> hosts',
]


def cache_text(html: str) -> str:
    """What the Teams cache reads back for a post of this HTML, keyed as posted() keys a post."""
    return drafts._post_key(tc._parse_html(html)[0])


def msg(mid, creator, html):
    return {"conversationId": THREAD, "id": str(mid), "originalArrivalTime": mid, "creator": creator,
            "content": html, "messageType": "RichText/Html"}


def make_data(*rows):
    chains = [{"conversationId": THREAD, "messageMap": {str(i): msg(mid, who, html)}}
              for i, (mid, who, html) in enumerate(rows)]
    raw = {"conversations": [{"id": THREAD, "type": "Chat"}], "replychains": chains,
           "profiles": [{"mri": ME, "displayName": "Ann Example"}, {"mri": BOB, "displayName": "Bob Builder"}]}
    return tc.decode(raw)


class BodyPlain(unittest.TestCase):
    def test_literal_underscore_and_star_are_kept(self):
        self.assertEqual(drafts.body_plain(GLOB), GLOB)
        self.assertEqual(drafts.body_plain("snake_case_name and 2 * 3 * 4"), "snake_case_name and 2 * 3 * 4")

    def test_real_emphasis_and_code_lose_their_marks(self):
        self.assertEqual(drafts.body_plain("see **the plan** and *this* in fleet_outbox.py, then `ls *.py`"),
                         "see the plan and this in fleet_outbox.py, then ls *.py")

    def test_parity_with_what_the_stager_pastes_as_the_cache_reads_it(self):
        for md in CORPUS:
            with self.subTest(md=md):
                self.assertEqual(drafts.body_plain(md), cache_text(ds.md_to_html(md)))


class Posted(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.body = Path(self.tmp.name) / "body.md"

    def posted(self, md, *rows, mentions=None):
        self.body.write_text(md, encoding="utf-8")
        return drafts.posted(THREAD, body_file=self.body, data=make_data(*rows), mentions=mentions)

    def test_stager_paste_with_underscore_and_glob_matches(self):
        for md in CORPUS:
            with self.subTest(md=md):
                r = self.posted(md, (T0 + 1, ME, ds.md_to_html(md)))
                self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 1)]), r)

    def test_plain_text_paste_as_written_matches(self):
        md = "see **the plan** in fleet_outbox.py"
        r = self.posted(md, (T0 + 1, ME, "<p>" + md + "</p>"))
        self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 1)]), r)

    def test_control_marks_dropped_post_is_not_this_body(self):
        r = self.posted(GLOB, (T0 + 1, ME, "<p>the fix is in fleetoutbox.py, run ls .py to see it</p>"))
        self.assertEqual((r["exit"], r["match"]["matched"]), (1, []), r)

    def test_control_another_authors_post_never_counts(self):
        r = self.posted(GLOB, (T0, ME, "<p>an older note</p>"), (T0 + 1, BOB, ds.md_to_html(GLOB)))
        self.assertEqual(r["self"]["name"], "Ann Example", r)
        self.assertEqual((r["exit"], r["match"]["matched"]), (1, []), r)

    def test_mention_post_with_underscore_matches(self):
        md = "@Bob Builder please check fleet_outbox.py and ls *.py"
        html = "<p>" + MENTION.format("Bob Builder") + " please check fleet_outbox.py and ls *.py</p>"
        r = self.posted(md, (T0 + 1, ME, html), mentions=["Bob Builder"])
        self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 1)]), r)

    def test_cli_exit_code(self):
        self.body.write_text(GLOB, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with patch("teams_cache.load", return_value=make_data((T0 + 1, ME, ds.md_to_html(GLOB)))), \
                redirect_stdout(out), redirect_stderr(err):
            code = drafts.main(["posted", "--thread", THREAD, "--body-file", str(self.body), "--json"])
        r = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual((code, r["match"]["matched"]), (0, [str(T0 + 1)]), r)


class Arrived(unittest.TestCase):
    """drafts arrived compares the rendered page's text (no markup, no marks) against body_keys."""

    def judge(self, md, text, mentions=()):
        own = [{"text": text, "mid": str(T0 + 5)}]
        return da.judge(own, [str(T0 - 60_000), str(T0 + 5)], da.body_keys(md, list(mentions)), T0, None)

    def test_rendered_underscore_and_glob_arrive(self):
        r = self.judge(GLOB, GLOB)
        self.assertEqual((r["result"], r["match"]["matched"]), ("arrived", [str(T0 + 5)]), r)

    def test_emphasis_rendered_without_marks_arrives(self):
        r = self.judge("see **the plan** in fleet_outbox.py", "see the plan in fleet_outbox.py")
        self.assertEqual(r["result"], "arrived", r)

    def test_mention_and_underscore_arrive(self):
        r = self.judge("@Bob Builder check fleet_outbox.py", "Bob Builder check fleet_outbox.py", ["Bob Builder"])
        self.assertEqual(r["result"], "arrived", r)

    def test_control_marks_dropped_text_is_not_found(self):
        r = self.judge(GLOB, "the fix is in fleetoutbox.py, run ls .py to see it")
        self.assertEqual(r["result"], "not_found", r)


if __name__ == "__main__":
    unittest.main()
