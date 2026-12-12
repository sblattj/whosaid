"""Synthetic tests for lib/voice_lint.py (invented phrases only)."""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lib"))
import voice_lint as V

P = {"max_words": 12, "max_paragraphs": 1, "greeting": r"(hi|hey)\s+\w+",
     "closers": ["see the notes", "cheers!"], "ask_phrases": ["shall i"],
     "banned_words": ["zorp"], "banned_chars": ["~"],
     "groups": {"max_words": "length", "max_paragraphs": "length", "greeting": "shape"}}


class VoiceLint(unittest.TestCase):
    def test_a_color_span_counts_as_its_words(self):
        # #283: the span tags are not words of the message
        r = V.lint('the <span style="color:red; background-color:marigold">staging hosts</span> are up', {"max_words": 5})
        self.assertNotIn("max_words", r["hits"], r)

    def test_empty_profile_hits_nothing(self):
        r = V.lint("Hey Quill, shall I zorp the widget?\n\nCheers!", {})
        self.assertEqual(r["score"], 0)
        self.assertEqual(r["paragraphs"], 2)

    def test_plain_short_reply_is_clean(self):
        r = V.lint("ok the widget build is green now, I'll ship it after lunch", P)
        self.assertEqual(r["score"], 0, r)

    def test_each_rule_fires(self):
        text = ("Hey Quill, the widget build is green and the gadget build is red today.\n\n"
                "Shall I zorp it ~ now? See the notes. Cheers!")
        r = V.lint(text, P)
        self.assertEqual(set(r["hits"]), set(V.RULES), r)
        self.assertEqual(r["score"], 7)
        self.assertEqual(r["by_group"], {"length": 2, "shape": 1})

    def test_links_count_as_their_label(self):
        long = "https://example.invalid/" + "a/" * 50
        r = V.lint(f"see [#12]({long}) and {long} ok", {"max_words": 4})
        self.assertEqual(r["words"], 4)
        self.assertNotIn("max_words", r["hits"])

    def test_whole_word_and_phrase_only(self):
        r = V.lint("the zorpless shallish item", P)
        self.assertNotIn("banned_words", r["hits"])
        self.assertNotIn("ask_phrases", r["hits"])
        r = V.lint("ZORP, shall\n i", P)
        self.assertIn("banned_words", r["hits"])
        self.assertIn("ask_phrases", r["hits"])

    def test_closer_only_in_last_paragraph(self):
        r = V.lint("cheers! first\n\nthen the end", {"closers": ["cheers!"]})
        self.assertNotIn("closers", r["hits"])

    def test_greeting_only_at_start(self):
        r = V.lint("the gadget says hey Quill", P)
        self.assertNotIn("greeting", r["hits"])

    def test_default_profile_flags_a_heads_up_opener(self):
        for t in ("heads up, the build is red on main", "Heads-up: the build is red", "headsup the build is red"):
            self.assertIn("greeting", V.lint(t, V.DEFAULT_PROFILE)["hits"], t)
        for t in ("the build is red, just a heads up", "headsets up front are fine"):
            self.assertNotIn("greeting", V.lint(t, V.DEFAULT_PROFILE)["hits"], t)

    def _greets(self, t):
        return "greeting" in V.lint(t, V.DEFAULT_PROFILE)["hits"]

    def test_flags_can_you_review_opener(self):
        self.assertTrue(self._greets("can you review #12 before standup"))

    def test_flags_could_you_review_opener(self):
        self.assertTrue(self._greets("Could you review the retry change today"))

    def test_flags_please_review_opener(self):
        self.assertTrue(self._greets("Please review the retry change"))

    def test_flags_could_you_take_a_look_opener(self):
        self.assertTrue(self._greets("could you take a look at the flaky test"))

    def test_flags_can_you_take_a_look_opener(self):
        self.assertTrue(self._greets("Can you take a look at the flaky test"))

    def test_flags_fyi_opener(self):
        self.assertTrue(self._greets("FYI: the build is red on main"))

    def test_flags_quick_question_opener(self):
        self.assertTrue(self._greets("Quick question, where do ops tickets go"))

    def test_flags_just_wanted_to_opener(self):
        self.assertTrue(self._greets("just wanted to say the fix is in"))

    def test_flags_just_a_heads_up_opener(self):
        self.assertTrue(self._greets("Just a heads up, the build is red"))

    def test_flags_implied_opener_after_an_addressee(self):
        for t in ("Sam, FYI the build is red", "@Sam can you review #12", "Sam Lee: quick question, where do tickets go"):
            self.assertTrue(self._greets(t), t)

    def test_review_mid_message_is_not_an_opener(self):
        for t in ("the retry change is up, can you review it before standup",
                  "the build is red, fyi", "ok so the review is done", "reviewing it now, quick question later"):
            self.assertFalse(self._greets(t), t)

    def test_cli_fail_over_and_unknown_key(self):
        d = tempfile.mkdtemp()
        prof, msg = os.path.join(d, "p.json"), os.path.join(d, "m.txt")
        json.dump({"banned_words": ["zorp"]}, open(prof, "w"))
        open(msg, "w").write("zorp it")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(V.main(["--profile", prof, "--fail-over", "0", msg]), 1)
        self.assertEqual(json.loads(out.getvalue())["score"], 1)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(V.main(["--profile", prof, msg]), 0)
        json.dump({"max_wordz": 3}, open(prof, "w"))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(V.main(["--profile", prof, msg]), 2)


if __name__ == "__main__":
    unittest.main()
