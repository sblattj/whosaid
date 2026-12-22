#!/usr/bin/env python3
"""`whosaid teams compose-dom capture` on a channel page keeps structure only (#317).

A made-up channel page plants a person, a team, a channel, message text, message ids, a thread id, a
tenant id and links in every place a capture could pick one up: text, data-tid, role, contenteditable,
aria-label, title, id, class, href, src, style, other attributes, element names, the window title and
the page's address. The capture runs on it through the real capture() and main(), over jsdom, and none
of them may be in what it prints. Three layouts: the box in Teams' own footer, a box with no footer (the
probe then walks up from the editor), and no Attach button near the box (the walk reaches the posts).

Run: uv run --quiet --with websockets python test/compose_dom_channel_privacy_test.py
Needs bun + jsdom like stager_dom_test (skipped loudly without, WHOSAID_REQUIRE_DOM_TEST=1 fails).
"""

import io
import json
import os
import random
import re
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # no test may start or quit the real Teams app
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))
from compose_dom_diff_test import Dom, WHY_NOT  # noqa: E402
import compose_dom as cd  # noqa: E402

MID, ROOT_MID = "1765400000123", "1765300000456"
CHANNEL = "19:0a1b2c3d4e5f60718293a4b5c6d7e8f9@thread.tacv2"
GUID = "ab12cd34-5678-90ab-cdef-1234567890ab"
# every planted value, and the pieces of it that would still give it away
PLANTED = ("Zelda", "Quimby", "zelda", "quimby", "Paper Kites", "PaperKites", "paper-kites", "Kites", "kites",
           "Build notes", "BuildNotes", "build-notes", "Marmalade", "marmalade", MID, ROOT_MID, "17654", "17653",
           CHANNEL, "0a1b2c3d", "tacv2", GUID, "ab12cd34", "1234567890ab", "example.com", "example.org", "http", "@")

BOX = f"""
  <div data-tid="compose-Zelda-Quimby" id="new-message-{CHANNEL}" class="PaperKites" title="Post in Build notes"
       data-track-thread-id="{CHANNEL}" data-reply-chain-id="{ROOT_MID}">
    <div data-tid="ckeditor" contenteditable="true" role="textbox" aria-label="Reply to Zelda Quimby">
      <p data-tid="Marmalade">Marmalade <a href="https://example.com/marmalade">example.com</a></p></div>
    <span data-tid="reply-{ROOT_MID}" role="zelda quimby">Zelda Quimby</span>
    <span data-tid="channel_{GUID}" contenteditable="Marmalade">Paper Kites</span>
    <span data-tid="BuildNotes-reply">Paper Kites</span>
    <span data-tid="author-ZeldaQuimby" aria-label="Zelda Quimby, owner">ZQ</span>
    <span data-tid="{CHANNEL}">Build notes</span>
    <span data-tid="card-0a1b2c3d4e5f60718293a4b5c6d7e8f9" style="background:url(https://example.org/zelda.png)"></span>
    <img src="https://example.org/zelda.png" alt="Zelda Quimby" data-tid="avatar-zelda">
    <a data-tid="https://example.com/marmalade" href="https://example.com/marmalade">link</a>
    <x-zelda-quimby></x-zelda-quimby><build-notes-{MID}></build-notes-{MID}>
    <div data-tid="file-chiclet-Marmalade plan.pdf" role="group"></div>
    <div data-tid="people-picker-selected-user-zelda@example.com">Zelda</div>
    <span data-tid="mention-Zelda" itemtype="http://schema.skype.com/Mention">Zelda</span>
    <button data-tid="newMessageCommands-send" aria-label="Send">Send</button>
    <button data-tid="Quimby-toolbar" aria-label="Post to Build notes">Post</button>
    ATTACH
  </div>"""
ATTACH = '<button data-tid="newMessageCommands-FilePicker" aria-label="Attach files"></button>'
POSTS = f"""
  <div data-tid="channel-pane-viewport">
    <div data-tid="channel-pane-message" data-mid="{MID}" data-reply-chain-id="{ROOT_MID}" id="post-{MID}">
      <span id="author-{MID}" data-tid="post-author-zelda-quimby">Zelda Quimby</span>
      <div id="content-{MID}" data-tid="message-{MID}">Marmalade <a href="https://example.com/x">example.com</a></div>
    </div>
  </div>"""
THREAD = f"""<div data-tid="channel-replies-viewport"><button data-tid="close-l2-view-button">Back</button>
  <div class="fui-ChatMyMessage Zelda" data-mid="{MID}" data-reply-chain-id="{ROOT_MID}" data-is-mine="true"
    data-Zelda="1" title="Zelda Quimby"></div>{BOX.replace("ATTACH", ATTACH)}</div>
  <div role="treeitem" data-item-type="channel" aria-selected="true"
    data-testid="sc-channel-list-item-{CHANNEL}">Build notes</div>"""
PAGES = {
    "footer": f'{POSTS}<div data-tid="message-pane-footer">{BOX.replace("ATTACH", ATTACH)}</div>',
    "no footer": f'{POSTS}<div data-tid="build-notes">{BOX.replace("ATTACH", ATTACH)}</div>',
    "attach far away": f'<div data-tid="PaperKites">{POSTS}{BOX.replace("ATTACH", "")}{ATTACH}</div>',
}


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), WHY_NOT or "")
class ChannelCaptureKeepsStructureOnly(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.dom = Dom()

    @classmethod
    def tearDownClass(cls):
        cls.dom.close()

    def captured(self, html, *extra):
        """What `compose-dom capture` prints for this page: the real main() and capture(), jsdom as the page."""
        self.dom.ev(f"document.title='Build notes | Paper Kites';document.body.innerHTML={json.dumps(html)};true")
        dom = self.dom

        class Cdp:
            def __init__(self, url):
                pass

            def ev(self, expr):
                return dom.ev(expr)

            def close(self):
                pass

        def http(port, path, timeout=2.0):
            return {"Browser": "Edg/143.0"} if path == "/json/version" else [
                {"type": "page", "id": GUID, "title": "Build notes | Paper Kites",
                 "url": f"https://teams.cloud.microsoft/l/channel/{CHANNEL}/", "webSocketDebuggerUrl": "ws://zelda"}]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(cd, "http_json", http), patch.object(cd.capture, "__defaults__", (None, Cdp, False)), \
                redirect_stdout(out), redirect_stderr(err):
            rc = cd.main(["capture", "--port", "9", *extra])
        self.assertEqual(rc, 0, err.getvalue())
        return out.getvalue() + err.getvalue()

    def test_nothing_planted_is_in_the_capture(self):
        for name, html in PAGES.items():
            text = self.captured(html)
            for p in PLANTED:
                with self.subTest(layout=name, planted=p):
                    self.assertNotIn(p, text)

    def test_nothing_planted_is_in_a_channel_capture(self):
        for name, html in {**PAGES, "thread": POSTS + THREAD}.items():
            text = self.captured(html, "--channel")
            for p in PLANTED:
                with self.subTest(layout=name, planted=p):
                    self.assertNotIn(p, text)

    def test_a_channel_capture_shows_which_attributes_agree(self):
        got = json.loads(self.captured(POSTS + THREAD, "--channel"))
        self.assertEqual((got["count"]["channel_pane"], got["count"]["thread_pane"]), (1, 1))
        box = next(n for n in got["boxes"][0]["around"] if (n.get("attrs") or {}).get("data-reply-chain-id"))
        mine = next(m for m in got["messages"] if m["pane"] == "thread")
        self.assertEqual(box["attrs"]["data-reply-chain-id"], mine["attrs"]["data-reply-chain-id"])
        self.assertNotEqual(mine["attrs"]["data-mid"], mine["attrs"]["data-reply-chain-id"])
        self.assertEqual(mine["attrs"]["data-is-mine"], ["true"])
        self.assertEqual(mine["fui"], ["fui-ChatMyMessage"])
        self.assertEqual(box["attrs"]["data-track-thread-id"], got["open_row"][0]["attrs"]["data-?"])
        self.assertIn("Send", [b.get("al") for b in got["boxes"][0]["controls"]])

    def test_words_that_are_also_names_are_not_on_the_list(self):
        self.assertEqual(cd.UI_WORDS & {"rich", "lang", "announcement", "feed", "highlight"}, set())

    def test_a_control_is_kept_whole_but_not_its_words(self):
        tids = ("newMessageCommands-RichStyle", "newMessageCommands-TextHighlightColor", "card-Rich", "Rich-Style",
                "card-RichStyleson", "card-TextHighlightColors", "Highlight-reel")
        page = PAGES["footer"].replace('<x-zelda', "".join(f'<i data-tid="{t}"></i>' for t in tids) + "<x-zelda")
        text = self.captured(page)
        self.assertIn('"newMessageCommands-RichStyle"', text)
        self.assertIn('"newMessageCommands-TextHighlightColor"', text)
        rest = text.replace("newMessageCommands-RichStyle", "").replace("newMessageCommands-TextHighlightColor", "")
        for word in ("Rich", "Highlight", "son"):
            self.assertNotIn(word, rest)

    def test_a_page_with_no_channel_open_is_refused(self):
        with self.assertRaises(AssertionError) as e:
            self.captured('<div data-tid="message-pane-footer"></div>', "--channel")
        self.assertIn("no channel is open", str(e.exception))

    def words_out(self, text):
        """Every word a capture holds, keys and values, split like the mask splits them."""
        out = set()

        def walk(v):
            if isinstance(v, dict):
                for k, x in v.items():
                    walk(k)
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)
            elif isinstance(v, str):
                out.update(w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", v))
        cap = json.loads(text)
        for k in ("captured_at", "selectors_hash"):
            cap.pop(k, None)
        walk(cap)
        return out

    def test_an_attribute_or_value_nobody_listed_is_dropped_by_default(self):
        # invented names and values on every element, seeded so a failure repeats; nothing in the product knows them
        rnd = random.Random(317)
        made = []

        def word():
            made.append("q" + "".join(rnd.choice("bcdfghjkvwxz") for _ in range(9)))
            return made[-1]

        def attrs():
            known = ("data-tid", "data-testid", "role", "contenteditable", "aria-label", "aria-describedby", "title", "id",
                     "class", "name", "href", "src", "style", "value", "placeholder", "alt", "data-mid",
                     "data-reply-chain-id", "data-is-mine", "aria-checked", "data-track-thread-id")
            return (" ".join(f'{a}="{word()}"' for a in known) + f' {word()}="{word()}" data-{word()}="{word()}"'
                    f' aria-{word()}="{word()} {rnd.randrange(10**8, 10**9)}" class="fui-{word()} {word()}"')
        html = "".join(f"<{t} {attrs()}>{word()}</{t}>" for t in ("div", "span", "button", "a", "p", word(), f"x-{word()}"))
        box = (f'<div data-tid="channel-replies-viewport"><div data-tid="message-pane-footer">{html}'
               f'<div data-tid="ckeditor" contenteditable="true" role="textbox" {word()}="{word()}">{html}</div>'
               f'{ATTACH}<div data-item-type="channel" role="treeitem" aria-selected="true" {word()}="{word()}">{word()}</div>'
               "</div></div>")
        envelope = set(re.findall(r"[a-z]+", (
            "side desktop engine edg captured at selectors hash editor in footer tree matches outer channel count boxes "
            "messages named buttons open row title parts address ids around controls attrs tid al ce c t fui unseen off "
            "text hidden style role pane inside label true false attach send chip chip_remove mention preview_remove "
            "channel_pane thread_pane thread_back thread_open post message files span p")))
        allowed = envelope | cd.UI_WORDS | {w for r in cd.ARIA_ROLES for w in (r,)}
        for extra in ((), ("--channel",)):
            with self.subTest(mode=extra or "footer"):
                text = self.captured(box, *extra)
                self.assertEqual([w for w in made if w.lower() in text.lower()], [])
                left = self.words_out(text) - allowed
                self.assertEqual({w for w in left if not re.fullmatch(r"[0-9]", w)}, set())
        self.assertGreater(len(made), 200)

    def test_control_the_page_does_hold_every_planted_value(self):
        # a check that can fail: the same words are found when the page itself is searched
        whole = PAGES["footer"] + "build-notes PaperKites paper-kites"
        for p in PLANTED:
            self.assertIn(p, whole)

    def test_the_structure_is_still_there(self):
        got = self.captured(PAGES["footer"])
        for keep in ('"message-pane-footer"', '"ckeditor"', '"newMessageCommands-send"', '"newMessageCommands-FilePicker"',
                     '"textbox"', '"button"'):
            self.assertIn(keep, got)


if __name__ == "__main__":
    unittest.main(verbosity=2)
