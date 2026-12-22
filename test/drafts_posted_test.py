#!/usr/bin/env python3
"""Offline tests for `whosaid drafts posted`: was this draft posted, read from the Teams cache (made-up data only)."""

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
import teams_cache as tc  # noqa: E402

ME = "8:orgid:aaaaaaaa-0000-0000-0000-00000000000a"
BOB = "8:orgid:bbbbbbbb-0000-0000-0000-00000000000b"
THREAD = "19:4b2e9f0a1c3d5e77@thread.v2"
OTHER = "19:9a8b7c6d5e4f3a21@thread.v2"
T0 = 1_760_000_000_000  # a fixed made-up instant
MENTION = '<span itemtype="http://schema.skype.com/Mention">⁠Bob Builder</span>'
BODY_MD = ("Hi @Bob Builder, please read **the plan** at [the PR](https://example.test/pr/7).\n\n"
           "- second point stays\n")
POSTED_HTML = ('<p>Hi ' + MENTION + ', please read the plan at <a href="https://example.test/pr/7">the PR</a>.</p>'
               "<p>second point stays</p>")


def msg(cid, mid, creator, content):
    return {"conversationId": cid, "id": str(mid), "originalArrivalTime": mid, "creator": creator,
            "content": content, "messageType": "RichText/Html"}


def make_data(extra=()):
    rows = [(THREAD, T0 + 1, ME, POSTED_HTML),
            *extra]
    chains = [{"conversationId": c, "messageMap": {str(i): msg(c, mid, who, html)}}
              for i, (c, mid, who, html) in enumerate(rows)]
    raw = {"conversations": [{"id": THREAD, "type": "Chat"}, {"id": OTHER, "type": "Chat"}],
           "replychains": chains,
           "profiles": [{"mri": ME, "displayName": "Ann Example"}, {"mri": BOB, "displayName": "Bob Builder"}]}
    return tc.decode(raw)


class PostedBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.body = Path(self.tmp.name) / "body.md"
        self.body.write_text(BODY_MD, encoding="utf-8")


class PostedTest(PostedBase):
    def test_helpers(self):
        self.assertEqual(drafts.readback_norm(" a⁠b​‌‍﻿ c \n\t d "), "ab c d")
        self.assertEqual(drafts.readback_norm("Keep, CASE."), "Keep, CASE.")
        self.assertEqual(drafts.body_plain("# Head\n> quoted *it* `x` _y_\n1. one\n[a](http://x.test/1) b"),
                         "Head > quoted it x _y_ one a b")  # the stager has no quote or _ emphasis (#286)
        self.assertEqual(drafts.body_plain('the <span style="color:red">staging</SPAN> hosts'), "the staging hosts")

    def test_a_file_only_post_is_listed_but_never_the_body(self):
        data = make_data()
        data["messages"][0].update(text="[file: plan.pdf]", file_only=True)
        r = drafts.posted(THREAD, body_text="[file: plan.pdf]", data=data)
        self.assertEqual((r["exit"], r["match"]["matched"], r["match"]["near"]), (1, [], []), r)
        self.assertEqual((r["posts"][0]["text"], r["posts"][0]["file_only"], r["posts"][0]["matches"]),
                         ("[file: plan.pdf]", True, False))
        del data["messages"][0]["file_only"]
        self.assertEqual(drafts.posted(THREAD, body_text="[file: plan.pdf]", data=data)["exit"], 0, "control: typed")

    def test_own_post_matches_despite_word_joiner_and_nbsp(self):
        r = drafts.posted(THREAD, body_file=self.body, data=make_data())
        self.assertEqual((r["exit"], r["match"]["matched"], r["match"]["count"]), (0, ["%d" % (T0 + 1)], 1), r)
        self.assertEqual(r["self"], {"name": "Ann Example"})
        self.assertEqual(r["posts"][0]["text"],
                         "Hi @Bob Builder, please read the plan at the PR (https://example.test/pr/7). second point stays")
        self.assertEqual(r["posts"][0]["at"], "2025-10-09T08:53:20Z")
        self.assertEqual(r["match"]["bodyHash"], __import__("hashlib").sha256(self.body.read_bytes()).hexdigest())
        self.assertEqual(r["match"]["near"], [])
        self.assertEqual([(x["mid"], x["mine"], x["matches"]) for x in r["posts"]], [("%d" % (T0 + 1), True, True)])

    def test_no_body_lists_posts_and_exits_0_even_with_none(self):
        r = drafts.posted(THREAD, data=make_data())
        self.assertEqual((r["exit"], len(r["posts"]), "match" in r, r["since"]), (0, 1, False, None))
        r = drafts.posted(THREAD, data=make_data(), since="2030-01-01T00:00:00Z")
        self.assertEqual((r["exit"], r["posts"]), (0, []))

    def test_near_miss_is_listed_and_not_matched(self):
        near = POSTED_HTML.replace("second point stays", "second point remains")
        r = drafts.posted(THREAD, body_file=self.body, data=make_data([(THREAD, T0 + 5, ME, near)]))
        self.assertEqual(r["match"]["count"], 1, r)
        self.assertEqual([n["message_id"] for n in r["match"]["near"]], [str(T0 + 5)])
        self.assertGreaterEqual(r["match"]["near"][0]["ratio"], 0.85)
        self.assertNotIn(str(T0 + 5), r["match"]["matched"])
        only_near = make_data([(THREAD, T0 + 5, ME, near)])
        only_near["messages"] = [m for m in only_near["messages"] if m["message_id"] != str(T0 + 1)]
        r = drafts.posted(THREAD, body_file=self.body, data=only_near)
        self.assertEqual((r["exit"], r["match"]["matched"]), (1, []), r)

    def test_another_authors_identical_post_never_counts(self):
        data = make_data([(THREAD, T0 + 9, BOB, POSTED_HTML)])
        self.assertEqual(sum(1 for m in data["messages"] if m["chat_id"] == THREAD), 2)
        r = drafts.posted(THREAD, body_file=self.body, data=data)
        self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 1)]), r)
        self.assertEqual([p["message_id"] for p in r["posts"]], [str(T0 + 1)])

    def test_since_excludes_older_posts(self):
        data = make_data([(THREAD, T0 + 60_000, ME, "later own post")])
        r = drafts.posted(THREAD, since="2025-10-09T08:54:00Z", data=data)
        self.assertEqual([p["text"] for p in r["posts"]], ["later own post"])
        self.assertEqual(r["since"], "2025-10-09T08:54:00Z")

    def test_other_thread_excluded(self):
        data = make_data([(OTHER, T0 + 7, ME, POSTED_HTML)])
        r = drafts.posted(THREAD, data=data)
        self.assertEqual([p["message_id"] for p in r["posts"]], [str(T0 + 1)])
        r = drafts.posted(OTHER, body_file=self.body, data=data)
        self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 7)]))

    def test_two_identical_own_posts_exit_3_sorted_oldest_first(self):
        r = drafts.posted(THREAD, body_file=self.body, data=make_data([(THREAD, T0 - 5, ME, POSTED_HTML)]))
        self.assertEqual((r["exit"], r["match"]["count"]), (3, 2), r)
        self.assertEqual([p["epoch_ms"] for p in r["posts"]], [T0 - 5, T0 + 1])

    def test_no_match_exit_1(self):
        self.body.write_text("something nobody posted\n")
        r = drafts.posted(THREAD, body_file=self.body, data=make_data())
        self.assertEqual((r["exit"], r["match"]["matched"], r["match"]["count"]), (1, [], 0))

    def test_usage_errors_exit_2(self):
        data = make_data()
        for kw in ({"body_file": Path(self.tmp.name) / "missing.md"}, {"since": "nonsense"}):
            r = drafts.posted(THREAD, data=data, **kw)
            self.assertEqual(r["exit"], 2, r)
            self.assertTrue(r["error"])
        r = drafts.posted("not a thread", data=data)
        self.assertEqual(r["exit"], 2, r)
        bad = Path(self.tmp.name) / "bad.bin"
        bad.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(drafts.posted(THREAD, body_file=bad, data=data)["exit"], 2)

    def test_missing_cache_exit_2(self):
        with patch.object(tc, "load", side_effect=tc.CacheError("no Teams cache here")):
            r = drafts.posted(THREAD)
        self.assertEqual((r["exit"], r["error"]), (2, "no Teams cache here"))


def pill(name: str) -> str:
    return '<span itemtype="http://schema.skype.com/Mention">\u2060' + name + '</span>'


class PostedMentionTest(PostedBase):
    """--mention (#284): the stager types each mention first, then the body without its @Name literal."""
    MD = "ping @Bob Builder about [the plan](https://example.test/plan)\n"
    STAGED = "<p>" + pill("Bob Builder") + ' ping about <a href="https://example.test/plan">the plan</a></p>'

    def only(self, *posts):
        data = make_data([(THREAD, T0 + 10 + i, ME, html) for i, html in enumerate(posts)])
        data["messages"] = [m for m in data["messages"] if m["message_id"] != str(T0 + 1)]
        return data

    def test_stager_form_matches_only_with_the_mention(self):
        self.body.write_text(self.MD, encoding="utf-8")
        data = self.only(self.STAGED)
        r = drafts.posted(THREAD, body_file=self.body, data=data)
        self.assertEqual((r["exit"], "mentions" in r), (1, False), r)  # unchanged without --mention
        r = drafts.posted(THREAD, body_file=self.body, data=data, mentions=["Bob Builder"])
        self.assertEqual((r["exit"], r["match"]["matched"], r["mentions"]), (0, [str(T0 + 10)], ["Bob Builder"]), r)

    def test_post_missing_the_mention_never_matches(self):
        self.body.write_text(self.MD, encoding="utf-8")
        bare = '<p>ping about <a href="https://example.test/plan">the plan</a></p>'
        typed = '<p>Bob Builder ping about <a href="https://example.test/plan">the plan</a></p>'  # no pill, no @
        for html in (bare, typed):
            r = drafts.posted(THREAD, body_file=self.body, data=self.only(html), mentions=["Bob Builder"])
            self.assertEqual((r["exit"], r["match"]["matched"]), (1, []), (html, r))

    def test_body_as_written_still_matches_with_the_mention(self):
        r = drafts.posted(THREAD, body_file=self.body, data=make_data(), mentions=["Bob Builder"])
        self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 1)]), r)

    def test_body_without_literal_and_two_mentions_in_order(self):
        self.body.write_text("please look at the plan\n", encoding="utf-8")
        both = "<p>" + pill("Bob Builder") + " " + pill("Cy Dee") + " please look at the plan</p>"
        one = "<p>" + pill("Bob Builder") + " please look at the plan</p>"
        r = drafts.posted(THREAD, body_file=self.body, data=self.only(both), mentions=["Bob Builder", "Cy Dee"])
        self.assertEqual((r["exit"], r["match"]["matched"]), (0, [str(T0 + 10)]), r)
        r = drafts.posted(THREAD, body_file=self.body, data=self.only(one), mentions=["Bob Builder", "Cy Dee"])
        self.assertEqual(r["exit"], 1, r)  # Cy Dee's mention is missing
        plain = "<p>please look at the plan</p>"
        r = drafts.posted(THREAD, body_file=self.body, data=self.only(plain), mentions=["Bob Builder"])
        self.assertEqual(r["exit"], 1, r)

    def test_a_pill_split_per_word_still_counts(self):
        self.body.write_text(self.MD, encoding="utf-8")
        split = ("<p>" + pill("Bob") + " " + pill("Builder") +
                 ' ping about <a href="https://example.test/plan">the plan</a></p>')
        r = drafts.posted(THREAD, body_file=self.body, data=self.only(split), mentions=["Bob  Builder", " "])
        self.assertEqual((r["exit"], r["mentions"]), (0, ["Bob Builder"]), r)

    def test_mention_needs_a_body_file(self):
        r = drafts.posted(THREAD, data=make_data(), mentions=["Bob Builder"])
        self.assertEqual(r["exit"], 2, r)
        self.assertIn("--body-file", r["error"])


class LinkFormsTest(PostedBase):
    """The cache shows a link as "label (url)" (#288, found on a live read-back): a body that keeps that form, the
    markdown [label](url) and the label alone are one post; a different url, label or text is still not it."""
    HTML = '<p>see <a href="https://example.test/d">the doc</a> and <a href="https://example.test/e">the log</a> now</p>'

    def match(self, body, html=None):
        self.body.write_text(body, encoding="utf-8")
        r = drafts.posted(OTHER, body_file=self.body, data=make_data([(OTHER, T0 + 20, ME, html or self.HTML)]))
        return r["exit"], r["match"]["matched"]

    def test_every_link_form_of_the_body_matches(self):
        for body in ("see [the doc](https://example.test/d) and [the log](https://example.test/e) now\n",
                     "see the doc (https://example.test/d) and the log (https://example.test/e) now\n",
                     "see the doc and the log now\n",
                     "see [the doc](https://example.test/d) and the log (https://example.test/e) now\n",
                     "see the doc (<https://example.test/d>) and the log (https://example.test/e) now\n"):
            with self.subTest(body=body):
                self.assertEqual(self.match(body), (0, [str(T0 + 20)]))

    def test_a_post_with_the_label_alone_matches_a_body_with_the_url(self):
        self.assertEqual(self.match("see the doc (https://example.test/d) now\n", "<p>see the doc now</p>"),
                         (0, [str(T0 + 20)]))

    def test_look_alikes_still_refuse(self):
        for body in ("see the doc (https://example.test/x) and the log (https://example.test/e) now\n",
                     "see [the doc](https://example.test/x) and [the log](https://example.test/e) now\n",
                     "see the doc (https://example.test/e) and the log (https://example.test/d) now\n",
                     "see the docs (https://example.test/d) and the log (https://example.test/e) now\n",
                     "see the doc (https://example.test/d) and the log (https://example.test/e) now!\n",
                     "see the doc https://example.test/d and the log https://example.test/e now\n",
                     "see the doc and the log (https://example.test/x) now\n"):
            with self.subTest(body=body):
                self.assertEqual(self.match(body), (1, []))

    def test_a_link_in_code_or_escaped_stays_literal_text(self):
        html = r"<p>run <code>[a](https://example.test/1)</code> and [b](https://example.test/2) now</p>"
        self.assertEqual(self.match("run `[a](https://example.test/1)` and \\[b](https://example.test/2) now\n", html),
                         (0, [str(T0 + 20)]))

    def test_with_a_mention_the_url_still_has_to_agree(self):
        html = "<p>" + pill("Bob Builder") + ' ping about <a href="https://example.test/plan">the plan</a></p>'
        for body, want in (("ping @Bob Builder about the plan (https://example.test/plan)\n", 0),
                           ("ping @Bob Builder about [the plan](https://example.test/other)\n", 1)):
            with self.subTest(body=body):
                self.body.write_text(body, encoding="utf-8")
                r = drafts.posted(OTHER, body_file=self.body, mentions=["Bob Builder"],
                                  data=make_data([(OTHER, T0 + 20, ME, html)]))
                self.assertEqual(r["exit"], want, r)


class PostedCliTest(PostedBase):
    def run_main(self, *argv, data=None, err=None):
        out, e = io.StringIO(), io.StringIO()
        load = patch.object(tc, "load", return_value=data) if err is None else patch.object(tc, "load", side_effect=err)
        with load, redirect_stdout(out), redirect_stderr(e):
            code = drafts.main(["posted", *argv])
        return code, json.loads(out.getvalue().strip().splitlines()[-1]), e.getvalue()

    def test_cli_match_json_and_exit_code(self):
        code, out, _ = self.run_main("--thread", THREAD, "--body-file", str(self.body), "--json", data=make_data())
        self.assertEqual((code, out["exit"], out["match"]["matched"]), (0, 0, [str(T0 + 1)]))
        self.assertEqual(sorted(out), ["exit", "match", "posts", "self", "since", "thread_id"])

    def test_cli_no_match_exit_1_and_missing_cache_exit_2(self):
        self.body.write_text("never posted\n")
        code, out, _ = self.run_main("--thread", THREAD, "--body-file", str(self.body), data=make_data())
        self.assertEqual((code, out["exit"]), (1, 1))
        code, out, stderr = self.run_main("--thread", THREAD, err=tc.CacheError("no cache"))
        self.assertEqual((code, out["exit"], out["error"]), (2, 2, "no cache"))
        self.assertIn("posted: no cache", stderr)

    def test_cli_mention_repeats_in_order(self):
        self.body.write_text("please look at the plan\n", encoding="utf-8")
        html = "<p>" + pill("Bob Builder") + " " + pill("Cy Dee") + " please look at the plan</p>"
        data = make_data([(THREAD, T0 + 10, ME, html)])
        code, out, _ = self.run_main("--thread", THREAD, "--body-file", str(self.body), "--mention", "Bob Builder",
                                     "--mention", "Cy Dee", data=data)
        self.assertEqual((code, out["match"]["matched"], out["mentions"]), (0, [str(T0 + 10)], ["Bob Builder", "Cy Dee"]))
        code, out, _ = self.run_main("--thread", THREAD, "--body-file", str(self.body), "--mention", "Cy Dee",
                                     "--mention", "Bob Builder", data=data)
        self.assertEqual(code, 1, out)  # the stager types them in the order given


if __name__ == "__main__":
    unittest.main()
