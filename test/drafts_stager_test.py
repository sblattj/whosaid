#!/usr/bin/env python3
"""Offline tests for lib/drafts_stager.py, the built-in Teams web stager (GitHub issue #168).

Run: uv run --quiet --with websockets python test/drafts_stager_test.py
The end-to-end cases drive the real CLI against a fake CDP endpoint (http for /json/version, a
websockets server for the protocol) that keeps a small DOM state keyed on the /*op:NAME*/ markers
(see the docstring of lib/drafts_stager.py), records every CDP call, and in every case checks that
no Enter key and no click on the fake send button ever happened.
"""

import argparse
import contextlib
import http.server
import io
import json
import os
import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import re
import subprocess
import sys
import tempfile
import time
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import drafts  # noqa: E402
import drafts_stager as ds  # noqa: E402
import teams_launch  # noqa: E402

SCRIPT = str(ROOT / "lib" / "drafts_stager.py")

# No test may reach a real Teams: the desktop app (9333) or a browser (9222) may be running here.
# The default app port points at a closed one; tests that want a port set it themselves.
os.environ["WHOSAID_TEAMS_CDP_PORT"] = "9"
os.environ["WHOSAID_STAGER_NOTIFY"] = "0"  # no macOS notification per test run (#221)
os.environ["WHOSAID_STAGER_RESTORE_FRONT"] = "0"  # never read or move the real front app from a test
os.environ.pop("WHOSAID_STAGER_FOCUS", None)
SEND_XY = (900, 900)
OP_RE = re.compile(r"^/\*op:(\w+)\*//\*args:(.*?)\*/")


class MdToHtml(unittest.TestCase):
    def test_paragraphs_and_breaks(self):
        self.assertEqual(ds.md_to_html("one\ntwo\n\nthree"), "<p>one<br>two</p><p>three</p>")

    def test_inline(self):
        h = ds.md_to_html("a **b** and *c* and `d<e>` and [x](https://e.com/?a=1&b=2)")
        self.assertIn("<b>b</b>", h)
        self.assertIn("<i>c</i>", h)
        self.assertIn("<code>d&lt;e&gt;</code>", h)
        self.assertIn('<a href="https://e.com/?a=1&amp;b=2">x</a>', h)

    def test_escapes_html_and_blocks_js_links(self):
        h = ds.md_to_html("<script>x</script> [bad](javascript:alert(1))")
        self.assertNotIn("<script>", h)
        self.assertIn("&lt;script&gt;", h)
        self.assertNotIn("<a ", h)

    def test_link_schemes_allowlist(self):
        for bad in ("\x01javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "vbscript:x",
                    "file:///etc/passwd", "foo:bar"):
            h = ds.md_to_html(f"[label]({bad})")
            self.assertNotIn("<a ", h, bad)
            self.assertNotIn("href", h, bad)
            self.assertIn("label", h, bad)
        for good in ("https://ok", "http://ok/a?b=1", "mailto:a@b.co", "/relative/path", "#anchor", "page.html"):
            self.assertIn('<a href="', ds.md_to_html(f"[label]({good})"), good)
        self.assertIn('<a href="https://ok">label</a>', ds.md_to_html("[label](https://ok)"))

    def test_lists_headings_fences(self):
        h = ds.md_to_html("# Title\n\n- a\n- b *i*\n\n1. one\n2. two\n\n```\nx < y\n**no**\n```\nafter")
        self.assertIn("<h1>Title</h1>", h)
        self.assertIn("<ul><li>a</li><li>b <i>i</i></li></ul>", h)
        self.assertIn("<ol><li>one</li><li>two</li></ol>", h)
        self.assertIn("<pre><code>x &lt; y\n**no**</code></pre>", h)
        self.assertTrue(h.endswith("<p>after</p>"))

    def test_snake_case_and_stars_are_not_italics(self):
        h = ds.md_to_html("snake_case_name and 2 * 3 * 4")
        self.assertNotIn("<i>", h)

    def test_backslash_escapes_are_literal_characters(self):
        """#290: a markdown-escaped \\* posts as a literal *, the backslash gone (CommonMark escapes)."""
        cases = {
            r"- src/\*\*": "<ul><li>src/**</li></ul>",
            r"a \_b\_ c": "<p>a _b_ c</p>",
            r"\*not italic\*": "<p>*not italic*</p>",
            r"\*\*not bold\*\*": "<p>**not bold**</p>",
            r"\`not code\`": "<p>`not code`</p>",
            r"\[x\](https://example.com)": "<p>[x](https://example.com)</p>",
            r"\<b\> \& \#": "<p>&lt;b&gt; &amp; #</p>",
            r"one \\ two": "<p>one \\ two</p>",
            r"\\*kept italic*": "<p>\\<i>kept italic</i></p>",
        }
        for md, want in cases.items():
            self.assertEqual(ds.md_to_html(md), want, md)

    def test_backslash_before_other_characters_stays(self):
        self.assertEqual(ds.md_to_html(r"C:\Users\me and \n and \é"), r"<p>C:\Users\me and \n and \é</p>")
        self.assertEqual(ds.md_to_html("trailing \\"), "<p>trailing \\</p>")

    def test_backslashes_inside_code_stay_as_typed(self):
        self.assertEqual(ds.md_to_html(r"run `ls src/\*\*` now"), r"<p>run <code>ls src/\*\*</code> now</p>")
        self.assertEqual(ds.md_to_html("```\nsrc/\\*\\*\n```"), "<pre><code>src/\\*\\*</code></pre>")
        self.assertEqual(ds.md_to_html(r"`a\` and \*"), r"<p><code>a\</code> and *</p>")

    def test_body_plain_of_an_escaped_body_matches_the_post(self):
        """#290 with #286: drafts posted/arrived expect the text the stager pastes, so src/\\*\\* means src/**."""
        self.assertEqual(drafts.body_plain("- src/\\*\\* and fleet\\_outbox.py"), "src/** and fleet_outbox.py")

    def test_teams_tab_regex_is_anchored_to_the_host(self):
        for u in ("https://teams.cloud.microsoft/v2/", "https://teams.microsoft.com/_#/conversations",
                  "https://TEAMS.microsoft.com/"):
            self.assertTrue(ds.IS_TEAMS.search(u), u)
        for u in ("https://evil.example/?next=https://teams.microsoft.com/", "https://example.com/teams.microsoft.com/",
                  "https://teams.microsoft.com.evil.example/", "http://teams.microsoft.com/"):
            self.assertFalse(ds.IS_TEAMS.search(u), u)

    def test_mention_literal_kept_inside_code(self):
        md = "Hi @Ann Lee look\n`@Ann Lee` stays\n```\n@Ann Lee in a block\n```\nbye @Ann Lee"
        out = ds.strip_mention_literals(md, ["Ann Lee"])
        self.assertEqual(out, "Hi look\n`@Ann Lee` stays\n```\n@Ann Lee in a block\n```\nbye ")


class SplitMembers(unittest.TestCase):
    """Q1109: a "Last, First (Org, Role)" display name is one person, not two or three."""

    def test_groups_still_split(self):
        self.assertEqual(ds.split_members("Ann Lee, Bo Chen"), ["Ann Lee", "Bo Chen"])
        self.assertEqual(ds.split_members("Ann, Bo, and Cy Dee"), ["Ann", "Bo", "Cy Dee"])
        self.assertEqual(ds.split_members("Ann and Bo Chen"), ["Ann", "Bo Chen"])

    def test_last_first_with_a_parenthetical_is_one_person(self):
        self.assertEqual(ds.split_members("Lee, Ann (Org, Role)"), ["Lee, Ann (Org, Role)"])
        self.assertEqual(ds.split_members("Lee, Ann (Org)"), ["Lee, Ann (Org)"])
        self.assertEqual(ds.split_members("Van Dyke, Ann Marie (Org, Role)"), ["Van Dyke, Ann Marie (Org, Role)"])

    def test_a_group_of_last_first_people(self):
        self.assertEqual(ds.split_members("Lee, Ann (Org), Chen, Bo (Org, Role)"),
                         ["Lee, Ann (Org)", "Chen, Bo (Org, Role)"])
        self.assertEqual(ds.split_members("Lee, Ann (Org) and Chen, Bo (Org)"), ["Lee, Ann (Org)", "Chen, Bo (Org)"])

    def test_one_to_one_thread_id(self):
        self.assertTrue(ds.is_one_on_one("19:aaa_bbb@unq.gbl.spaces"))
        self.assertFalse(ds.is_one_on_one("19:abc@thread.v2"))
        self.assertFalse(ds.is_one_on_one(None))


class Args(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="stager168_args_")
        self.md = str(Path(self.tmp.name, "d.md"))
        Path(self.md).write_text("hi")
        self.lock = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, *extra):
        return ds.parse_args(["--chat", "Ann Lee", "--md", self.md, *extra])

    def test_defaults_and_port_env(self):
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "", "WHOSAID_TEAMS_CDP_PORT": ""}):
            a = ds.parse_args(["--chat", "a", "--md", "b"])
            self.assertEqual((a.cdp_port, a.app_port), (None, 9333))  # settled later by resolve_port
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "9444"}):
            self.assertEqual(ds.parse_args(["--chat", "a", "--md", "b"]).cdp_port, 9444)
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "", "WHOSAID_TEAMS_CDP_PORT": "9555"}):
            self.assertEqual(ds.parse_args(["--chat", "a", "--md", "b"]).app_port, 9555)

    def test_an_explicit_port_held_by_the_teams_app_is_app_mode(self):
        """#263: --cdp-port 9333 (the app's port) used to mean browser mode, so pages weren't copied into the
        Teams sandbox first and the app showed the chip, then dropped it."""
        import http.server
        import threading
        for browser, app in (("Edg/157.0.4341.57", True), ("Chrome/150.0", False)):
            class H(http.server.BaseHTTPRequestHandler):
                def do_GET(self, b=browser):
                    body = json.dumps({"Browser": b}).encode()
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *a):
                    pass
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_address[1]
            try:
                with patch.dict(os.environ, {"WHOSAID_TEAMS_CDP_PORT": str(port)}):
                    a = self.args("--cdp-port", str(port))
                    self.assertIs(ds.resolve_port(a), app, browser)
                    self.assertEqual(a.cdp_port, port)
                # Edge on any other port answers Edg/ with the same User-Agent: still browser mode
                with patch.dict(os.environ, {"WHOSAID_TEAMS_CDP_PORT": str(port + 1)}):
                    self.assertIs(ds.resolve_port(self.args("--cdp-port", str(port))), False, browser)
            finally:
                srv.shutdown()

    def test_outbox_gate(self):
        with self.assertRaises(ds.StagerError) as e:
            ds.check_args(self.args(), env={})
        self.assertEqual(e.exception.code, 2)
        self.assertIn("TEAMS_OUTBOX_LOCK", str(e.exception))
        with self.assertRaises(ds.StagerError):
            ds.check_args(self.args(), env={"TEAMS_OUTBOX_LOCK": "/tmp/stager168_nope_xyz"})
        ds.check_args(self.args(), env={"TEAMS_OUTBOX_LOCK": self.lock})
        ds.check_args(self.args("--bypass-outbox"), env={})

    def test_a_channel_is_not_a_thread_id(self):
        env = {"TEAMS_OUTBOX_LOCK": self.lock}
        for extra in ([], ["--edit-sent", "--match-file", self.args().md]):
            with self.subTest(extra), self.assertRaises(ds.StagerError) as e:
                ds.check_args(self.args("--thread-id", "19:general-a@thread.tacv2", *extra), env=env)
            self.assertIn("channel, not a chat", str(e.exception))
            ds.check_args(self.args("--thread-id", "19:ann@thread.v2", *extra), env=env)

    def test_only_these_attachments_needs_replace(self):
        env = {"TEAMS_OUTBOX_LOCK": self.lock}
        with self.assertRaises(ds.StagerError) as e:
            ds.check_args(self.args("--only-these-attachments"), env=env)
        self.assertEqual(e.exception.code, 2)
        self.assertIn("requires --replace", str(e.exception))
        ds.check_args(self.args("--only-these-attachments", "--replace"), env=env)
        ds.check_args(self.args("--mention", "Bob", "--new-chat"), env=env)

    def test_unlisted_at_name_never_pastes_as_plain_text(self):
        env = {"TEAMS_OUTBOX_LOCK": self.lock}
        Path(self.md).write_text("@Wren Sample can you flip it?")
        with self.assertRaises(ds.StagerError) as e:
            ds.check_args(self.args(), env=env)
        self.assertEqual(e.exception.code, 2)
        self.assertIn("@Wren Sample", str(e.exception))
        ds.check_args(self.args("--mention", "Wren Sample"), env=env)
        Path(self.md).write_text("@Wren can you flip it? `@Zed Nobody` and ops@Example.com stay")
        ds.check_args(self.args("--mention", "Wren Sample"), env=env)  # a first name of a listed mention
        with self.assertRaises(ds.StagerError):
            ds.check_args(self.args("--mention", "Wren Sample", "--mention", "Wren Other"), env=env)

    def test_strip_first_name_literal_of_a_mention(self):
        self.assertEqual(ds.strip_mention_literals("@Wren can you flip it, @Wrenna?", ["Wren Sample"]),
                         "can you flip it, @Wrenna?")
        self.assertEqual(ds.strip_mention_literals("@Wren hi", ["Wren Sample", "Wren Other"]), "@Wren hi")

    def test_send_guard_is_narrow(self):
        attach = {"data-tid": "sendMessageCommands-FilePicker", "aria-label": "Attach files"}
        self.assertFalse(css_matches(ds.SEND_GUARD, attach))
        for attrs in ({"data-tid": "sendMessageCommands-send"}, {"data-tid": "send-button"},
                      {"aria-label": "Send"}, {"aria-label": "Send (Ctrl+Enter)"}, {"aria-label": "Send message"}):
            self.assertTrue(css_matches(ds.SEND_GUARD, attrs), attrs)
        self.assertFalse(css_matches(ds.SEND_GUARD, {"aria-label": "Sender info"}))

    def test_strip_mention_literals(self):
        self.assertEqual(ds.strip_mention_literals("Hi @Bob Ray, see @Bob Rays and a@Bob Ray", ["Bob Ray"]),
                         "Hi , see @Bob Rays and a@Bob Ray")

    def test_bad_inputs_are_usage_errors(self):
        env = {"TEAMS_OUTBOX_LOCK": self.lock}
        with self.assertRaises(ds.StagerError) as e:
            ds.check_args(self.args("--attach", "relative.html"), env=env)
        self.assertEqual(e.exception.code, 2)
        a = ds.parse_args(["--chat", "a", "--md", "/tmp/stager168_missing.md"])
        with self.assertRaises(ds.StagerError):
            ds.check_args(a, env=env)

    def test_mentions_validated_before_the_browser(self):
        env = {"TEAMS_OUTBOX_LOCK": self.lock}
        for bad in ("", "   ", "Bob\nRay", "Bob\rRay"):
            with self.assertRaises(ds.StagerError, msg=repr(bad)) as e:
                ds.check_args(self.args("--mention", bad), env=env)
            self.assertEqual(e.exception.code, 2)
        ds.check_args(self.args("--mention", "Bob Ray"), env=env)

    def test_non_utf8_md_is_a_usage_error(self):
        Path(self.md).write_bytes(b"caf\xe9 \xff\xfe")
        with self.assertRaises(ds.StagerError) as e:
            ds.check_args(self.args(), env={"TEAMS_OUTBOX_LOCK": self.lock})
        self.assertEqual(e.exception.code, 2)
        self.assertIn("UTF-8", str(e.exception))

    def test_enter_guard_covers_every_way_to_commit(self):
        for p in ({"type": "keyDown", "commands": ["insertNewline"]}, {"type": "rawKeyDown", "commands": []},
                  {"key": "x", "nativeVirtualKeyCode": 36}, {"key": "x", "nativeVirtualKeyCode": 76},
                  {"key": "x", "unmodifiedText": "\r"}, {"key": "x", "unmodifiedText": "a\n"},
                  {"key": "x", "text": "\r"}):
            self.assertTrue(ds._is_enter(p), p)

    def test_choke_point_writes_nothing_to_the_socket(self):
        """Drive CDP.send itself with a stub websocket: refusal must happen BEFORE any byte is written."""
        import asyncio

        class StubWS:
            def __init__(self):
                self.sent = []
                self.replies = asyncio.Queue()

            async def send(self, data):
                self.sent.append(data)
                self.replies.put_nowait(json.dumps({"id": json.loads(data)["id"], "result": {}}))

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.replies.get()

        async def go():
            ws = StubWS()
            c = ds.CDP(ws)
            refused = [("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter"}),
                       ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "commands": ["insertNewline"]}),
                       ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "nativeVirtualKeyCode": 36}),
                       ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "nativeVirtualKeyCode": 76}),
                       ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "unmodifiedText": "\n"}),
                       ("Input.dispatchKeyEvent", {"type": "char", "key": "a", "text": "\r"}),
                       ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "windowsVirtualKeyCode": 13}),
                       ("Input.insertText", {"text": "a\nb"})]
            try:
                for method, params in refused:
                    with self.assertRaises(ds.StagerError, msg=str((method, params))):
                        await c.send(method, params)
                self.assertEqual(ws.sent, [], "something reached the socket")
            finally:
                c.reader.cancel()

        asyncio.run(go())

    def test_bad_port_env_is_exit_2_not_a_traceback(self):
        env = {k: v for k, v in os.environ.items() if k != "TEAMS_OUTBOX_LOCK"}
        env["WHOSAID_CDP_PORT"] = "not-a-port"
        r = subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", self.md, "--bypass-outbox"],
                           capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("WHOSAID_CDP_PORT", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_bad_app_port_env_is_exit_2_not_a_traceback(self):
        env = {k: v for k, v in os.environ.items() if k not in ("TEAMS_OUTBOX_LOCK", "WHOSAID_CDP_PORT")}
        env["WHOSAID_TEAMS_CDP_PORT"] = "not-a-port"
        r = subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", self.md, "--bypass-outbox"],
                           capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("WHOSAID_TEAMS_CDP_PORT", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_non_utf8_md_via_cli_is_exit_2_not_a_traceback(self):
        Path(self.md).write_bytes(b"\xff\xfe bad")
        env = {k: v for k, v in os.environ.items() if k != "TEAMS_OUTBOX_LOCK"}
        r = subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", self.md, "--bypass-outbox"],
                           capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_enter_guard_key_enter(self):
        self.assertTrue(ds._is_enter({"key": "Enter"}))

    def test_enter_guard_key_return(self):
        self.assertTrue(ds._is_enter({"key": "Return"}))

    def test_enter_guard_key_cr(self):
        self.assertTrue(ds._is_enter({"key": "\r"}))

    def test_enter_guard_key_lf(self):
        self.assertTrue(ds._is_enter({"key": "\n"}))

    def test_enter_guard_code_enter(self):
        self.assertTrue(ds._is_enter({"code": "Enter"}))

    def test_enter_guard_code_keypad_enter(self):
        self.assertTrue(ds._is_enter({"code": "NumpadEnter"}))

    def test_enter_guard_windows_vk_13(self):
        self.assertTrue(ds._is_enter({"windowsVirtualKeyCode": 13}))

    def test_enter_guard_windows_vk_36(self):
        self.assertTrue(ds._is_enter({"windowsVirtualKeyCode": 36}))

    def test_enter_guard_native_vk_13(self):
        self.assertTrue(ds._is_enter({"nativeVirtualKeyCode": 13}))

    def test_enter_guard_native_vk_36(self):
        self.assertTrue(ds._is_enter({"nativeVirtualKeyCode": 36}))

    def test_enter_guard_native_vk_76_keypad(self):
        self.assertTrue(ds._is_enter({"nativeVirtualKeyCode": 76}))

    def test_enter_guard_commands(self):
        self.assertTrue(ds._is_enter({"commands": []}))

    def test_enter_guard_text_cr(self):
        self.assertTrue(ds._is_enter({"text": "\r"}))

    def test_enter_guard_text_lf(self):
        self.assertTrue(ds._is_enter({"text": "\n"}))

    def test_enter_guard_unmodified_text_cr(self):
        self.assertTrue(ds._is_enter({"unmodifiedText": "\r"}))

    def test_enter_guard_unmodified_text_lf(self):
        self.assertTrue(ds._is_enter({"unmodifiedText": "\n"}))

    def test_enter_guard_lets_the_letter_l_through(self):
        self.assertFalse(ds._is_enter({"key": "l", "code": "KeyL", "windowsVirtualKeyCode": 76, "text": "l",
                                       "unmodifiedText": "l"}))

    def test_enter_is_refused_at_the_choke_point(self):
        for p in ({"key": "Enter"}, {"key": "x", "code": "Enter"}, {"key": "Return"},
                  {"key": "x", "windowsVirtualKeyCode": 13}, {"key": "x", "text": "a\n"}):
            self.assertTrue(ds._is_enter(p), p)
        self.assertFalse(ds._is_enter({"key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8}))
        self.assertFalse(ds._is_enter({"key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27}))


def css_matches(selector: str, attrs: dict) -> bool:
    """A tiny CSS matcher for comma lists of [attr], [attr=v], [attr^=v], [attr*=v] with an optional ` i`."""
    for part in selector.split(","):
        m = re.fullmatch(r'\[([\w-]+)(?:([\^*]?=)"([^"]*)"( i)?)?\]', part.strip())
        assert m, f"selector the fake can't read: {part}"
        attr, op_, val, ci = m.groups()
        have = attrs.get(attr)
        if have is None:
            continue
        if op_ is None:
            return True
        h, v = (have.lower(), val.lower()) if ci else (have, val)
        if (op_ == "=" and h == v) or (op_ == "^=" and h.startswith(v)) or (op_ == "*=" and v in h):
            return True
    return False


INVISIBLE_RE = re.compile("[\u200b\u200c\u200d\u2060\ufeff]")


def visible_len(text: str) -> int:
    """What JS_LEN counts: the text with U+200B/200C/200D/2060/FEFF dropped, then trimmed (#295)."""
    return len(INVISIBLE_RE.sub("", text or "").strip())


class FakeTeams:
    """One fake browser: http discovery + websocket CDP over a tiny Teams DOM."""

    def __init__(self, rail=(), search=(), compose="", teams_tab=True, old_chips=(), people=(), mention_dir=(),
                 history=(), no_root=False, remover_noop=False, drop_uploads=False, focus_miss=False,
                 fail_set_files=False, root_flicker=0, hidden=False, own=(), no_edit_item=False, titles=None, mention_lazy=False, targets=None, browser=None,
                 search_groups=None, search_stale="", app_toolbar=False,
                 thread_ids=None, empty_on_query=0, empty_after_mention=0, edit_lag=None, empty_on_key=0,
                 more_rows=None, more_delay=0, page_pages=None, page_mode="grow", picker_chats=None,
                 no_group_toggle=False, deep_links=True):
        from websockets.sync.server import serve
        # Q1109: Page.navigate to a Teams deep link opens the chat whose thread id it names (deep_links=False: it
        # lands nowhere, as on a Teams that shows its launcher page)
        self.deep_links, self.navigated = deep_links, []
        # #221: the user sends a stub mid-stage. empty_on_query=k: the box empties (sent) as the k-th @query is
        # typed, and the @ picker opens no more; empty_after_mention=k: it empties right after the k-th mention's
        # trailing space. Either way the mention elements go too.
        self.empty_on_query, self.empty_after_mention = empty_on_query, empty_after_mention
        # empty_on_key=k: it empties right after the k-th @query's last letter is keyed (picker dead after)
        self.empty_on_key = empty_on_key
        self.queries, self.picker_dead, self.emptied_at, self.stub = 0, False, None, None
        # #310: blind_queries: the @ list lists nobody for these exact queries, though the people are there.
        # lost_keys: (q, k) pairs, the k-th letter keyed in the q-th @query never lands (k=2, 3: the re-keys).
        # lost_backspaces: the same for the k-th Backspace.
        self.blind_queries, self.lost_keys, self.keyed = set(), set(), 0
        self.lost_backspaces, self.backspaced = set(), 0
        # #221: the edit box shows a pasted text only after edit_lag reads of it (-1: never); None = at once
        self.edit_lag, self.edit_pending, self.edit_reads = edit_lag, None, 0
        self.targets, self.browser = targets, browser  # targets: dicts of id/title/url; browser: /json/version Browser
        self.titles = dict(titles or {})  # rail name -> window title, when it isn't "Chat | <name> | ..."
        self.rail, self.search_dir, self.compose = list(rail), list(search), compose
        self.people_dir, self.mention_dir = list(people), list(mention_dir)
        # attachment cards in the chat HISTORY, outside the compose root, each with a Remove/Delete control
        self.history = list(history)
        self.no_root, self.remover_noop, self.drop_uploads = no_root, remover_noop, drop_uploads
        self.focus_miss, self.fail_set_files = focus_miss, fail_set_files
        # after a clear (Backspace) or a paste, the compose root is missing for this many reads (#172)
        self.root_flicker, self.root_gone = root_flicker, 0
        # a background tab (document.hidden): clicks do nothing until the tab is activated
        self.hidden = hidden
        # --edit-sent (#176): our sent messages, hover/menu/edit state
        self.own, self.no_edit_item = list(own), no_edit_item
        # the Teams desktop app: Edit is a button on the hover toolbar, not in the More menu, and every
        # message also carries a hidden 4px "More message options" button that opens nothing
        self.app_toolbar = app_toolbar
        # chat name -> thread id, what the app shows on the compose box's Send button (data-track-thread-id)
        self.thread_ids = dict(thread_ids or {})
        # #223: rows under a collapsed "See more" at the end of the rail, rendered only once it is clicked; the
        # control itself shows up only after more_delay reads of it (the rail renders lazily)
        self.more_rows = None if more_rows is None else list(more_rows)
        self.more_delay, self.more_reads, self.more_open = more_delay, 0, False
        # #226: the real rail's "See more" is a load-next-page treeitem (no aria-expanded). page_pages = the rows each
        # click adds ("grow": the control goes once they run out; "noop": a click changes nothing; "vanish": the
        # control is gone after one click, no rows added)
        self.page_pages = None if page_pages is None else [list(p) for p in page_pages]
        self.page_mode, self.page_clicks, self.page_gone = page_mode, 0, False
        self.hovered = self.more_menu = self.editing = None
        self.edit_text, self.edit_selected, self.edit_saved = "", False, False
        self.newchat_open = self.picker_focus = self.compose_focused = False
        self.picker_typed = self.mention_typed = ""
        self.mention_keyed = False
        # like Teams right after a clear: the first real key after "@..." opens no list (a retype does)
        self.mention_lazy, self.mention_keys = mention_lazy, 0
        self.to_chips: list[str] = []
        # Q896: what Teams shows after New message + the To chips: the chat these people already have (members
        # in any order -> its thread id), else a 19:preview- chat; a typed group name always makes a preview
        self.picker_chats = {frozenset(k.split("|")): v for k, v in (picker_chats or {}).items()}
        self.no_group_toggle = no_group_toggle
        self.group_name_open = self.group_name_focus = False
        self.group_name = ""
        self.mentions: list[str] = []
        # elements with attributes, for the hit test: (x, y) -> attrs
        self.elements = {SEND_XY: {"data-tid": "sendMessageCommands-send", "aria-label": "Send"},
                         self.ATTACH_XY: {"data-tid": "sendMessageCommands-FilePicker",
                                          "aria-label": "Attach files"},
                         self.DONE_XY: {"aria-label": "Done"}}
        self.chat = None
        self.title = "Chat | Microsoft Teams"
        # Teams search keeps the last query in the box, so typing appends to it unless it is cleared first
        self.typed = search_stale
        self.search_sel = False
        # group chats Teams search lists only for a member's name, never for the rail name itself
        self.search_groups = dict(search_groups or {})
        self.search_open = False
        self.selected = False
        self.chips: list[str] = list(old_chips)
        self.menu_open = False
        self.calls: list[tuple[str, dict]] = []
        self.ops: list[str] = []
        self.clicks: list[tuple[float, float]] = []
        self.history_clicked: list[str] = []
        self.teams_tab = teams_tab
        self.srv = serve(self.handler, "127.0.0.1", 0)
        self.ws_port = self.srv.socket.getsockname()[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                doc = {"webSocketDebuggerUrl": f"ws://127.0.0.1:{fake.ws_port}/devtools/browser/x"}
                if fake.browser:
                    doc["Browser"] = fake.browser
                if self.path.startswith("/json/list"):
                    doc = [{"id": t["id"], "type": "page", "title": t["title"], "url": t["url"]}
                           for t in (fake.targets or [{"id": "T1", "title": "", "url": "https://teams.cloud.microsoft/v2/"}])]
                body = json.dumps(doc).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.port = self.http.server_address[1]

    def close(self):
        self.srv.shutdown()
        self.http.shutdown()
        self.http.server_close()

    # geometry
    def rail_xy(self, i):
        return (50, 100 + 40 * i)

    def opt_xy(self, i):
        return (300, 200 + 40 * i)

    SEARCH_XY, ATTACH_XY, MENU_XY = (200, 20), (500, 880), (520, 840)
    MORE_XY = (50, 60)
    EDIT_ITEM_XY, DONE_XY = (740, 500), (760, 560)

    def own_xy(self, i):
        return (650, 100 + 40 * i)

    def more_xy(self, i):
        return (720, 100 + 40 * i)

    def edit_btn_xy(self, i):
        return (690, 100 + 40 * i)

    def hidden_more_xy(self, i):
        return (610, 100 + 40 * i)
    NEWCHAT_XY, PICKER_XY, CHAT_APP_XY = (30, 20), (250, 60), (10, 200)
    GROUP_TOGGLE_XY, GROUP_BOX_XY = (500, 60), (500, 30)
    view = "chat"  # the Teams app shown: "New message" exists only in the Chat view

    def person_xy(self, i):
        return (300, 400 + 40 * i)

    def mention_xy(self, i):
        return (350, 600 + 40 * i)

    def remover_xy(self, i):
        return (600, 700 + 40 * i)

    def history_xy(self, i):
        return (800, 300 + 40 * i)  # the history card's Remove/Delete control, outside the compose root

    def near_history(self, x, y):
        return any(abs(self.history_xy(i)[0] - x) < 20 and abs(self.history_xy(i)[1] - y) < 20
                   for i in range(len(self.history)))

    def people_options(self):
        return [n for n in self.people_dir if self.newchat_open and self.picker_typed and self.picker_typed in n]

    def picked_id(self):
        """The thread id Teams shows for the To chips (Q896)."""
        if self.group_name:
            return "19:preview-named-group"
        got = self.picker_chats.get(frozenset(self.to_chips))
        if not got and len(self.to_chips) == 1:
            got = self.thread_ids.get(self.to_chips[0])
        return got or "19:preview-0000"

    def stub_sent(self):
        """The user pressed Enter mid-stage: what was in the box is sent, the box is empty."""
        self.stub, self.compose, self.mentions, self.mention_typed = self.compose, "", [], ""
        self.emptied_at = len(self.calls)

    def mention_options(self):
        if self.picker_dead:
            return []
        t = self.mention_typed
        if t[1:] in self.blind_queries:
            return []
        return [n for n in self.mention_dir if self.mention_keyed and t.startswith("@") and t[1:] in n]

    def click(self, x, y):
        self.clicks.append((x, y))
        near = lambda p: abs(p[0] - x) < 5 and abs(p[1] - y) < 5  # noqa: E731
        for i in range(len(self.own)):
            if near(self.more_xy(i)) and self.hovered == i:
                self.more_menu = i
        for i in range(len(self.own)):
            if self.app_toolbar and near(self.edit_btn_xy(i)) and self.hovered == i:
                self.editing, self.edit_text = i, self.own[i]
        if near(self.EDIT_ITEM_XY) and self.more_menu is not None:
            self.editing, self.edit_text, self.more_menu = self.more_menu, self.own[self.more_menu], None
        if near(self.DONE_XY):
            self.edit_saved = True
        self.compose_focused = False
        if near(self.CHAT_APP_XY):
            self.view = "chat"
        if near(self.NEWCHAT_XY) and self.view == "chat":
            self.newchat_open = True
        was_picker = self.picker_focus
        self.picker_focus = bool(near(self.PICKER_XY) and self.newchat_open)  # a click elsewhere moves the focus
        self.group_name_focus = False
        if near(self.GROUP_TOGGLE_XY) and self.newchat_open and not self.no_group_toggle:
            self.group_name_open = True
        if near(self.GROUP_BOX_XY) and self.group_name_open:
            self.group_name_focus = True
        for i, n in enumerate(self.people_options()):
            if was_picker and near(self.person_xy(i)):
                self.to_chips.append(n)
                self.chat, self.picker_focus = n, False  # title stays "Chat | Microsoft Teams"
                self.picker_typed = ""  # Teams clears the To input after a pick
        for i, n in enumerate(self.mention_options()):
            if near(self.mention_xy(i)):
                self.mentions.append(n)
                self.compose = self.compose[:len(self.compose) - len(self.mention_typed)] + n  # element replaces "@typed"
                self.mention_typed = ""
        for i in range(len(self.chips)):
            if near(self.remover_xy(i)) and self.chips[i].startswith("old") and not self.remover_noop:
                del self.chips[i]
                break
        for i in range(len(self.history)):
            if near(self.history_xy(i)):
                self.history_clicked.append(self.history[i])
                del self.history[i]
                break
        for i, n in enumerate(self.rail):
            if near(self.rail_xy(i)):
                self.chat, self.title = n, self.titles.get(n, f"Chat | {n} | Microsoft Teams")
        if near(self.MORE_XY) and self.page_pages is not None and not self.page_gone:
            self.page_clicks += 1
            if self.page_mode == "vanish":
                self.page_gone = True
            elif self.page_mode == "grow" and self.page_pages:
                self.rail = self.rail + self.page_pages.pop(0)
                self.page_gone = not self.page_pages
        if near(self.MORE_XY) and self.more_rows is not None and self.more_reads > self.more_delay:
            self.more_open = not self.more_open
            self.rail = self.rail + self.more_rows if self.more_open else [n for n in self.rail if n not in self.more_rows]
        if near(self.SEARCH_XY):
            self.search_open = True
        for i, n in enumerate(self.options()):
            if self.search_open and near(self.opt_xy(i)):
                self.chat, self.title, self.search_open = n, f"Chat | {n} | Microsoft Teams", False
        if near(self.ATTACH_XY):
            self.menu_open = True
        if near(self.MENU_XY) and self.menu_open:
            self.pending_chooser = True
        if near(SEND_XY):
            self.compose = ""  # a send would empty the box; the tests also assert it never happens

    def options(self):
        if not (self.search_open and self.typed):
            return []
        return ([n for n in self.search_dir if self.typed in n]
                + [n for n, members in self.search_groups.items() if self.typed in members])

    def evaluate(self, expr):
        m = OP_RE.match(expr)
        assert m, f"evaluate without an op marker: {expr[:80]}"
        name, args = m.group(1), json.loads(m.group(2))
        self.ops.append(name)
        if name == "open_thread_id":
            if self.newchat_open and self.to_chips:
                return self.picked_id()
            return self.thread_ids.get(self.chat) if self.chat else None
        if name == "rail_find":
            want_id = args.get("id")
            by_id = [i for i, n in enumerate(self.rail) if want_id and self.thread_ids.get(n) == want_id]
            alts = {a.lower() for a in args.get("alts") or [args["name"]]}
            any_ = [i for i, n in enumerate(self.rail) if n.lower() in alts]
            exact = [i for i in any_ if self.rail[i].lower() == args["name"].lower()]
            idx = by_id or (any_ if args.get("all") else exact or any_)  # all: every same-member row (#223)
            hits = [{"x": self.rail_xy(i)[0], "y": self.rail_xy(i)[1], "name": self.rail[i]} for i in idx]
            return {"total": len(self.rail), "matches": hits}
        if name == "rail_more":
            if self.page_pages is not None:
                return [] if self.page_gone else [{"x": self.MORE_XY[0], "y": self.MORE_XY[1], "w": 266, "label": "See more",
                                                   "expanded": False, "page": True, "rows": len(self.rail)}]
            if self.more_rows is None:
                return None
            self.more_reads += 1
            if self.more_reads <= self.more_delay:
                return []
            return [{"x": self.MORE_XY[0], "y": self.MORE_XY[1], "w": 100,
                     "label": "See less" if self.more_open else "See more", "expanded": self.more_open}]
        if name == "title":
            return self.title
        if name == "own_msgs":
            return [{"text": t} for t in self.own] if self.chat else []
        if name == "msg_more":
            norm = lambda t: " ".join(t.split())  # noqa: E731
            i = next((i for i, t in enumerate(self.own) if norm(t).startswith(args["key"])), None)
            if i is None:
                return None
            at = {"x": self.own_xy(i)[0], "y": self.own_xy(i)[1]}
            if self.app_toolbar:  # the old query found the hidden button, hovered or not
                return {"at": at, "more": {"x": self.hidden_more_xy(i)[0], "y": self.hidden_more_xy(i)[1]}}
            return {"at": at, "more": {"x": self.more_xy(i)[0], "y": self.more_xy(i)[1]} if self.hovered == i else None}
        if name == "msg_actions":
            norm = lambda t: " ".join(t.split())  # noqa: E731
            i = next((i for i, t in enumerate(self.own) if norm(t).startswith(args["key"])), None)
            if i is None:
                return None
            xy = lambda p: {"x": p[0], "y": p[1]}  # noqa: E731
            shown = self.hovered == i  # the toolbar shows for the hovered message only
            return {"at": xy(self.own_xy(i)), "more": xy(self.more_xy(i)) if shown else None,
                    "edit": xy(self.edit_btn_xy(i)) if shown and self.app_toolbar else None}
        if name == "menu_item":
            if self.more_menu is not None and args["label"] == "Edit" and not self.no_edit_item and not self.app_toolbar:
                return {"x": self.EDIT_ITEM_XY[0], "y": self.EDIT_ITEM_XY[1]}
            return None
        if name == "edit_ready":
            return {"editors": 1 if self.editing is not None else 0, "text": self.edit_text}
        if name == "edit_len":
            return len(self.edit_text.strip()) if self.editing is not None else -1
        if name == "edit_select":
            self.edit_selected = True
            return None
        if name == "edit_paste":
            self.edit_links = args["html"].count("<a ")
            if self.edit_lag is not None:  # the editor shows the paste only later
                self.edit_pending, self.edit_reads = args["plain"], 0
                return {"len": 0, "links": 0}
            self.edit_text += args["plain"]
            return {"len": len(self.edit_text.strip()), "links": self.edit_links}
        if name == "edit_check":
            if self.edit_pending is not None:
                self.edit_reads += 1
                if self.edit_lag >= 0 and self.edit_reads >= self.edit_lag:
                    self.edit_text, self.edit_pending = self.edit_text + self.edit_pending, None
            if self.editing is None:
                return {"len": -1, "links": 0}
            return {"len": len(self.edit_text.strip()), "links": getattr(self, "edit_links", 0) if self.edit_text.strip() else 0}
        if name == "editor_ready":
            return self.chat is not None
        if name == "compose_len":  # mirrors JS_LEN: invisible characters dropped, then trimmed (#295)
            return visible_len(self.compose)
        if name == "compose_text":
            return self.compose
        if name == "last_mention":
            return self.mentions[-1] if self.mentions else ""
        if name == "editor_select":
            self.selected = True
            return None
        if name in ("editor_focus", "caret_end"):
            self.compose_focused = True
            return None
        if name == "chip_removers":  # LEGACY page-wide query (the old over-broad one): chips AND history
            return ([{"x": self.history_xy(i)[0], "y": self.history_xy(i)[1]} for i in range(len(self.history))]
                    + [{"x": self.remover_xy(i)[0], "y": self.remover_xy(i)[1]}
                       for i, n in enumerate(self.chips) if n.startswith("old")])  # history is above in the DOM
        if name == "root_chip_removers":
            return [{"x": self.remover_xy(i)[0], "y": self.remover_xy(i)[1]}
                    for i, n in enumerate(self.chips) if n.startswith("old")]
        if name == "root_chip_names":
            if self.root_gone > 0:
                self.root_gone -= 1
                return None
            return None if self.no_root else list(self.chips)
        if name == "footer_chip_names":  # the root's chips plus cards rendered next to it in the footer
            return None if self.no_root else list(self.chips) + list(getattr(self, "footer_chips", []))
        if name == "in_root":
            return not self.no_root and not self.near_history(args["x"], args["y"])
        if name == "focus_is":
            if self.focus_miss:
                return False
            if args["sel"] == ds.GROUP_NAME_SEL:
                return self.group_name_focus
            return self.search_open if args["sel"] == ds.SEARCH_SEL else self.picker_focus
        if name == "new_chat_btn":
            return {"x": self.NEWCHAT_XY[0], "y": self.NEWCHAT_XY[1]} if self.view == "chat" else None
        if name == "chat_app_btn":
            return {"x": self.CHAT_APP_XY[0], "y": self.CHAT_APP_XY[1]}
        if name == "people_picker":
            return {"x": self.PICKER_XY[0], "y": self.PICKER_XY[1]} if self.newchat_open else None
        if name == "people_find":
            # mirrors JS_PEOPLE_FIND: exact first line, or a first name alone matching a first line's first word
            opts, want = self.people_options(), " ".join(args["name"].split()).lower()
            out = []
            for i, n in enumerate(opts):
                exact = n.lower() == want
                if exact or (" " not in want and n.lower().split()[0] == want):
                    out.append({"x": self.person_xy(i)[0], "y": self.person_xy(i)[1], "name": n, "exact": exact})
            return {"total": len(opts), "matches": out}
        if name == "to_chip":
            return args["name"] in self.to_chips
        if name == "to_field":  # #263: the To field read; the fake never collapses it
            return {"aria": "", "text": "", "chips": list(self.to_chips), "names": []}
        if name == "group_name_toggle":
            ok = self.newchat_open and not self.no_group_toggle
            return {"x": self.GROUP_TOGGLE_XY[0], "y": self.GROUP_TOGGLE_XY[1]} if ok else None
        if name == "group_name_box":
            return {"x": self.GROUP_BOX_XY[0], "y": self.GROUP_BOX_XY[1]} if self.group_name_open else None
        if name == "group_name_value":
            return self.group_name if self.group_name_open else None
        if name == "mention_count":
            return len(self.mentions)
        if name == "mention_find":
            opts = self.mention_options()
            return {"total": len(opts), "matches": [{"x": self.mention_xy(i)[0], "y": self.mention_xy(i)[1]}
                                                    for i, n in enumerate(opts)
                                                    if n.lower() in {a.lower() for a in args.get("alts") or [args["name"]]}]}
        if name == "mention_hit":  # mirrors JS_MENTION_HIT: x,y is the centre of the @ option named name
            covered = getattr(self, "mention_covered", False)
            return not covered and any(n.lower() == args["name"].lower() and self.mention_xy(i) == (args["x"], args["y"])
                                       for i, n in enumerate(self.mention_options()))
        if name == "paste":
            self.compose += args["plain"]  # at the caret, which is at the end
            self.box_html = args["html"]  # what compose_state renders from (#302)
            self.root_gone = self.root_flicker
            self.pasted_html = args["html"]
            return {"len": len(self.compose.strip()), "links": args["html"].count("<a ")}
        if name == "search_box":
            if self.cur_session == "S0":  # the empty host page has no search box
                return None
            return {"x": self.SEARCH_XY[0], "y": self.SEARCH_XY[1]}
        if name == "search_select":
            self.search_sel = self.search_open
            return self.search_open
        if name == "search_find":
            opts = self.options()
            return {"total": len(opts), "matches": [{"x": self.opt_xy(i)[0], "y": self.opt_xy(i)[1], "name": n}
                                                    for i, n in enumerate(opts)
                                                    if n.lower() in {a.lower() for a in args.get("alts") or [args["name"]]}]}
        if name == "hit_test":
            for xy, attrs in self.elements.items():
                if abs(args["x"] - xy[0]) < 20 and abs(args["y"] - xy[1]) < 20 and css_matches(args["sel"], attrs):
                    return True
            return False
        if name == "attach_btn":
            return {"x": self.ATTACH_XY[0], "y": self.ATTACH_XY[1]}
        if name == "menu_upload":
            return {"x": self.MENU_XY[0], "y": self.MENU_XY[1]} if self.menu_open else None
        if name == "chip_seen":  # LEGACY page-wide check: the name anywhere, history included
            return args["name"] in self.chips or args["name"] in self.history
        if name == "final":
            return {"len": len(self.compose.strip()), "links": getattr(self, "pasted_html", "").count("<a ")}
        if name == "visibility":
            return "hidden" if self.hidden else "visible"
        if name == "compose_state":  # the sender's box read (#302 --replace-if-box): the box as Teams renders it
            if not visible_len(self.compose):
                return {"text": "", "links": [], "mentions": [], "markup": [], "colors": [], "unexpected": []}
            h = getattr(self, "box_html", None)
            if h is None:  # text typed by a person: plain, no links or formatting
                return {"text": self.compose, "links": [], "mentions": list(self.mentions), "markup": [],
                        "colors": [], "unexpected": []}
            return {"text": "".join(self.mentions) + ds._html_text(h),
                    "links": re.findall(r'<a href="([^"]*)"', h), "mentions": list(self.mentions),
                    "markup": ds.ComposeMarkup(h).elements, "colors": [], "unexpected": []}
        return None  # editor_focus, caret_end

    def handler(self, ws):
        try:
            self.serve_conn(ws)
        except Exception as e:  # the stager hangs up on errors; only that is expected
            if "ConnectionClosed" not in type(e).__name__:
                raise

    def serve_conn(self, ws):
        self.pending_chooser = False
        self.cur_session = None
        for raw in ws:
            msg = json.loads(raw)
            method, params = msg["method"], msg.get("params", {})
            self.calls.append((method, params))
            self.cur_session = msg.get("sessionId")
            result: dict = {}
            if method == "Target.getTargets":
                if self.targets is not None:
                    result = {"targetInfos": [{"targetId": t["id"], "type": "page", "title": t["title"], "url": t["url"]}
                                              for t in self.targets]}
                else:
                    result = {"targetInfos": [{"targetId": "T1", "type": "page",
                                               "url": "https://teams.cloud.microsoft/v2/" if self.teams_tab else "https://example.com/"}]}
            elif method == "Target.createTarget":
                result = {"targetId": "T1"}
                self.teams_tab = True
            elif method == "Target.attachToTarget":
                result = {"sessionId": "S" + params["targetId"][1:]}
            elif method == "Target.detachFromTarget":
                pass
            elif method == "Runtime.evaluate":
                result = {"result": {"type": "object", "value": self.evaluate(params["expression"])}}
            elif method in ("Target.activateTarget", "Page.bringToFront"):
                self.hidden = False
            elif method == "Page.navigate":
                # Q1109: a Teams deep link (/l/chat/<thread id>/0) opens the chat with that id, rail or not
                self.navigated.append(params["url"])
                m = re.search(r"/l/chat/([^/?#]+)/0", params["url"])
                tid = urllib.parse.unquote(m.group(1)) if m else None
                hit = next((n for n, t in self.thread_ids.items() if tid and t == tid), None)
                if hit and self.deep_links:
                    self.chat, self.title = hit, self.titles.get(hit, f"Chat | {hit} | Microsoft Teams")
                result = {"frameId": "F1"}
            elif method == "Input.dispatchMouseEvent":
                if params["type"] == "mouseMoved":
                    self.hovered = next((i for i in range(len(self.own)) if abs(self.own_xy(i)[0] - params["x"]) < 5
                                         and abs(self.own_xy(i)[1] - params["y"]) < 5), self.hovered)
                if params["type"] == "mousePressed" and not self.hidden:
                    self.click(params["x"], params["y"])
                    if self.pending_chooser:
                        self.pending_chooser = False
                        ws.send(json.dumps({"method": "Page.fileChooserOpened", "sessionId": "S1",
                                            "params": {"backendNodeId": 77, "mode": "selectMultiple"}}))
            elif method == "Input.dispatchKeyEvent":
                if params.get("key") == "Backspace" and params["type"] == "keyDown" and self.search_sel:
                    self.typed, self.search_sel = "", False
                if params.get("key") == "Backspace" and params["type"] == "keyDown" and self.edit_selected:
                    self.edit_text, self.edit_selected = "", False
                if params.get("key") == "Backspace" and params["type"] == "keyDown" and self.selected:
                    self.compose, self.selected = "", False
                    self.box_html = None
                    self.root_gone = self.root_flicker
                    self.mention_typed, self.mentions = "", []
                elif params.get("key") == "Backspace" and params["type"] == "keyDown" and self.compose_focused:
                    self.backspaced += 1
                    if (self.queries, self.backspaced) not in self.lost_backspaces:
                        self.compose = self.compose[:-1]
                        self.mention_typed = self.mention_typed[:-1]
                lost = False
                if params["type"] == "keyDown" and params.get("text") and self.compose_focused and self.mention_typed:
                    self.keyed += 1
                    lost = (self.queries, self.keyed) in self.lost_keys
                if params["type"] == "keyDown" and params.get("text") and self.compose_focused and not lost:
                    self.compose += params["text"]
                    if (self.empty_on_key and self.mention_typed and self.emptied_at is None
                            and self.queries == self.empty_on_key):
                        self.stub_sent()
                        self.picker_dead = True
                    if self.mention_typed:
                        self.mention_typed += params["text"]
                        self.mention_keys += 1
                        # like Teams, the picker filters only after a real key
                        self.mention_keyed = not self.mention_lazy or self.mention_keys > 1
            elif method == "Input.insertText":
                t = params["text"]
                if self.picker_focus:
                    self.picker_typed += t
                elif self.group_name_focus:
                    self.group_name += t
                elif self.compose_focused:
                    if t.startswith("@"):
                        self.queries += 1
                        if self.empty_on_query and self.queries == self.empty_on_query:
                            self.stub_sent()
                            self.picker_dead = True
                        self.mention_typed, self.mention_keyed, self.mention_keys, self.keyed, self.backspaced = t, False, 0, 0, 0
                    self.compose += t  # the typed text is in the box until a suggestion replaces it
                    if (t == " " and self.empty_after_mention and self.emptied_at is None
                            and len(self.mentions) == self.empty_after_mention):
                        self.stub_sent()
                else:
                    self.typed = t if self.search_sel else self.typed + t  # a selected query is replaced
                    self.search_sel = False
            elif method == "DOM.getDocument":
                result = {"root": {"nodeId": 1}}
            elif method == "DOM.querySelector":
                result = {"nodeId": 0}
            elif method == "DOM.setFileInputFiles":
                if self.fail_set_files:
                    ws.send(json.dumps({"id": msg["id"], "error": {"message": "boom"}}))
                    continue
                if not self.drop_uploads:
                    self.chips += [os.path.basename(f) for f in params["files"]]
            ws.send(json.dumps({"method": "Runtime.consoleAPICalled", "params": {}}))  # event noise
            ws.send(json.dumps({"id": msg["id"], "result": result}))

    # assertions every case shares
    def never_sent(self, tc: unittest.TestCase):
        tc.assertFalse([p for m, p in self.calls if "commands" in p], "an editing command was sent")
        tc.assertFalse([p for m, p in self.calls if m == "Input.insertText" and re.search("[\r\n]", p["text"])],
                       "inserted text holds a newline")
        keys = [p for m, p in self.calls if m == "Input.dispatchKeyEvent"]
        tc.assertFalse([k for k in keys if str(k.get("key", "")).lower() in ("enter", "return")
                        or str(k.get("code", "")).lower() == "enter" or k.get("windowsVirtualKeyCode") == 13],
                       f"an Enter key was dispatched: {keys}")
        tc.assertFalse([c for c in self.clicks if abs(c[0] - SEND_XY[0]) < 20 and abs(c[1] - SEND_XY[1]) < 20],
                       f"the send button was clicked: {self.clicks}")


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="stager168_e2e_")
        self.d = Path(self.tmp.name)
        self.md = self.d / "draft.md"
        self.md.write_text("Hi **Ann**, see [the doc](https://example.com/d).\n\n- one\n- two\n")
        self.page = self.d / "page.html"
        self.page.write_text("<html>x</html>")
        self.lock = self.d / "lock"
        self.lock.mkdir()
        self.fakes: list[FakeTeams] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.tmp.cleanup()

    def fake(self, **kw):
        f = FakeTeams(**kw)
        self.fakes.append(f)
        return f

    def run_stager(self, fake, *extra, lock=True, chat="Ann Lee", env_extra=None):
        env = {k: v for k, v in os.environ.items() if k != "TEAMS_OUTBOX_LOCK"}
        env["WHOSAID_STAGER_TIME_SCALE"] = "0.01"
        env.update(env_extra or {})
        if lock:
            env["TEAMS_OUTBOX_LOCK"] = str(self.lock)
        return subprocess.run([sys.executable, SCRIPT, "--chat", chat, "--md", str(self.md),
                               "--cdp-port", str(fake.port), *extra],
                              capture_output=True, text=True, env=env, timeout=40)

    def test_stage_never_pastes_a_final_newline(self):
        """kit #870: draft.md held a final newline (older drafts still do); the box must not get a blank last line."""
        self.md.write_text("can you add the two DNS records?\n\n")
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.compose, "can you add the two DNS records?")
        f.never_sent(self)

    def test_stage_into_rail_chat(self):
        f = self.fake(rail=["Zed", "Ann Lee", "Bob"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertIs(out["sent"], False)
        self.assertIn("Ann Lee", out["chat"])
        self.assertGreater(out["chars"], 0)
        self.assertEqual((out["links"], out["attachments"]), (1, 0))
        self.assertIn("<b>Ann</b>", f.pasted_html)
        self.assertIn(("Target.attachToTarget", {"targetId": "T1", "flatten": True}), f.calls)
        f.never_sent(self)

    def test_chat_found_only_via_search(self):
        f = self.fake(rail=["Zed"], search=["Ann Lee", "Ann Leeson"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("search_box", f.ops)
        self.assertIn("Ann Lee", f.title)
        f.never_sent(self)

    def test_ambiguous_in_rail_refused(self):
        f = self.fake(rail=["Ann Lee", "Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous: 2 chats named Ann Lee", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_ambiguous_in_search_refused(self):
        f = self.fake(rail=["Zed"], search=["Ann Lee", "Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous: 2 chats named Ann Lee", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_search_box_holding_an_old_query_is_cleared_first(self):
        f = self.fake(rail=["Zed"], search=["Ann Lee"], search_stale="Ann LeeAnn Lee")
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Ann Lee", f.title)
        f.never_sent(self)

    def test_group_chat_not_in_rail_found_by_member_search(self):
        # an older group chat is off the rail, and Teams search lists it only under a member's name
        f = self.fake(rail=["Zed"], search=["Bo Chen"], search_groups={"Ann and Bo Chen": ["Bo Chen", "Ann"]},
                      search_stale="leftover")
        r = self.run_stager(f, chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Ann and Bo Chen")
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertIs(out["sent"], False)
        self.assertGreaterEqual(f.ops.count("search_find"), 2)
        f.never_sent(self)

    def test_group_chat_ambiguous_by_member_search_refused(self):
        f = self.fake(rail=["Zed"])
        # two group chats with the same rail name, both listed under the member's name
        f.options = lambda: ["Ann and Bo Chen", "Ann and Bo Chen"] if f.search_open and f.typed == "Bo Chen" else []
        r = self.run_stager(f, chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous: 2 chats named Ann and Bo Chen", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_chat_not_found_leaves_the_search_box_empty(self):
        f = self.fake(rail=["Zed"], search=["Someone Else"])
        r = self.run_stager(f, chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no chat named Ann and Bo Chen", r.stderr)
        self.assertIn("Bo Chen", r.stderr.split("no chat named Ann and Bo Chen", 1)[1])  # says what it searched
        self.assertEqual(f.typed, "")
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_no_such_chat(self):
        f = self.fake(rail=["Zed"], search=["Someone Else"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_nonempty_compose_refused_then_replaced(self):
        f = self.fake(rail=["Ann Lee"], compose="half-written reply")
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already holds", r.stderr)
        self.assertIn("whosaid drafts stage", r.stderr)
        self.assertIn("--replace", r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertEqual(f.compose, "half-written reply")
        f.never_sent(self)
        r = self.run_stager(f, "--replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Backspace", [p.get("key") for m, p in f.calls if m == "Input.dispatchKeyEvent"])
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        self.assertLess(f.ops.index("editor_select"), f.ops.index("paste"))
        f.never_sent(self)

    def test_attach_one_page(self):
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["attachments"], 1)
        self.assertEqual(f.chips, ["page.html"])
        self.assertIn(("Page.setInterceptFileChooserDialog", {"enabled": True}), f.calls)
        self.assertIn("root_chip_names", f.ops)
        f.never_sent(self)

    def test_chip_selector_matches_real_teams_markup(self):
        # Seen on real Teams 2026-11-06: <div data-tid="file-well"><div role="group" aria-label="<file>">...
        # <button aria-label="Remove attachment">. The old guesses matched none of it, so an attached page
        # read as "never showed up" and the stage failed after the attach had worked.
        self.assertEqual(ds.CHIP_PROVEN, '[data-tid="file-well"] > [role="group"]')
        self.assertTrue(ds.CHIP_SEL.startswith(ds.CHIP_PROVEN + ","))
        self.assertIn(json.dumps(ds.CHIP_SEL), ds.JS_ROOT_CHIP_NAMES)
        self.assertIn(json.dumps(ds.CHIP_SEL), ds.JS_ROOT_CHIP_REMOVERS)
        self.assertIn('button[aria-label^="Remove" i]', ds.CHIP_REMOVE_SEL)  # matches "Remove attachment"

    def test_rail_row_still_moving_is_reread_before_click(self):
        f = self.fake(rail=["Zed", "Ann Lee", "Bob"])
        orig, seen = f.evaluate, []

        def stale_first(e):
            r = orig(e)
            if "op:rail_find" in e and not seen:
                seen.append(1)
                return {"total": r["total"], "matches": [{"x": f.rail_xy(0)[0], "y": f.rail_xy(0)[1]}]}  # mid-scroll
            return r
        f.evaluate = stale_first
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Ann Lee", f.title)
        self.assertNotIn(f.rail_xy(0), f.clicks)  # never clicked where the row used to be
        f.never_sent(self)

    def test_click_on_wrong_rail_chat_is_retried_once(self):
        f = self.fake(rail=["Zed", "Ann Lee", "Bob"])
        orig, misses = f.click, []

        def first_click_slips(x, y):
            if (x, y) == f.rail_xy(1) and not misses:
                misses.append(1)
                return orig(*f.rail_xy(0))  # the list re-rendered under the pointer
            return orig(x, y)
        f.click = first_click_slips
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Ann Lee", f.title)
        self.assertEqual(misses, [1])
        f.never_sent(self)

    def test_click_on_wrong_rail_chat_twice_stops(self):
        f = self.fake(rail=["Zed", "Ann Lee", "Bob"])
        orig = f.click
        f.click = lambda x, y: orig(*f.rail_xy(0)) if (x, y) == f.rail_xy(1) else orig(x, y)
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn('not Ann Lee; stopping (left rail)', r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_attach_chip_never_shows(self):
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate
        f.evaluate = lambda e: [] if "op:root_chip_names" in e else orig(e)
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 1)
        self.assertIn("never showed up", r.stderr)
        f.never_sent(self)

    def test_attach_chip_that_teams_drops_again_is_a_failure(self):
        """The Teams desktop app shows the chip for a moment, then removes it (the upload never lands).
        A chip seen once is not an attachment: it has to stay."""
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate

        def flicker(e):
            out = orig(e)
            if "op:root_chip_names" in e and "page.html" in f.chips:
                f.chips.remove("page.html")  # gone right after this read
            return out
        f.evaluate = flicker
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("removed it again", r.stderr)
        f.never_sent(self)

    def test_finished_upload_card_outside_the_root_is_a_success(self):
        """2026-11-19 false negative: the chip left the compose root once the upload finished, and the page
        went out with the message. A card that re-renders in the compose footer still counts."""
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate
        seen = {"n": 0}

        def moves(e):
            out = orig(e)
            if "op:root_chip_names" in e and "page.html" in f.chips:
                seen["n"] += 1
                if seen["n"] == 2:  # the settle loop saw it once in the root: now it moves to the footer
                    f.chips.remove("page.html")
                    f.footer_chips = ["page.html"]
            return out
        f.evaluate = moves
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("footer_chip_names", f.ops)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["attachments"], 1)
        f.never_sent(self)

    def test_a_short_last_read_with_no_second_answer_is_not_a_removal(self):
        """prxref on #230: a short read near the end of the window followed by None reads (root
        re-rendering) used to raise "two reads in a row" on ONE miss. Now it waits for a second answer,
        and with none it warns instead of failing."""
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate
        state = {"reads": 0}

        def tail(e):
            if "op:root_chip_names" in e and "page.html" in f.chips:
                state["reads"] += 1
                if state["reads"] == 7:  # the settle loop's hit + 5 holding reads, then one short read
                    return []
                if state["reads"] > 7:
                    return None  # no second answer: the root is re-rendering
            if "op:footer_chip_names" in e and state["reads"] == 7:
                return []
            return orig(e)
        f.evaluate = tail
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertNotIn("removed it again", r.stderr)
        self.assertIn("gave no second answer", r.stderr)
        f.never_sent(self)

    def test_one_short_read_mid_upload_is_not_a_removal(self):
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate
        state = {"reads": 0}

        def blink(e):
            if "op:root_chip_names" in e and "page.html" in f.chips:
                state["reads"] += 1
                if state["reads"] == 3:  # one re-render: the chip is missing for this read only
                    return []
            if "op:footer_chip_names" in e and state["reads"] == 3:
                return []
            return orig(e)
        f.evaluate = blink
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chips, ["page.html"])
        f.never_sent(self)

    def test_attach_chip_renamed_by_onedrive_still_counts(self):
        """A page re-uploaded under a name the chat files folder already holds comes back as "page 3.html"
        once the upload lands. That's the upload working, not Teams dropping the chip."""
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate

        def rename(e):
            out = orig(e)
            if "op:root_chip_names" in e and "page.html" in f.chips:
                f.chips[f.chips.index("page.html")] = "page 3.html\nPeople in your organization with the link can view"
            return out
        f.evaluate = rename
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["attachments"], 1)
        f.never_sent(self)

    def test_chip_matching_takes_one_chip_per_file(self):
        self.assertEqual(ds.unmatched(["/a/page.html", "/b/page 2.html"], ["page 2.html"]), ["/a/page.html"])
        self.assertEqual(ds.unmatched(["/a/page.html", "/b/page 2.html"], ["page 2.html", "page 3.html"]), [])
        self.assertEqual(ds.unmatched(["/a/page.html"], ["other.html", "mypage.htm"]), ["/a/page.html"])
        self.assertTrue(ds.chip_shows("page.html", "page 12.html Main actions"))
        self.assertFalse(ds.chip_shows("page.html", "page-12.html"))

    def test_no_outbox_lock_refused_before_touching_the_browser(self):
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f, lock=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn("TEAMS_OUTBOX_LOCK", r.stderr)
        self.assertEqual(f.calls, [])
        r = self.run_stager(f, "--bypass-outbox", lock=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        f.never_sent(self)

    # ---- Teams desktop app (#196): port order and chat-window pick ----
    T0 = {"id": "T0", "title": "Microsoft Teams", "url": "https://teams.microsoft.com/v2/"}
    T1 = {"id": "T1", "title": "Chat | Microsoft Teams", "url": "https://teams.microsoft.com/v2/"}

    def run_port(self, *, app_fake=None, app_port=None, browser_fake=None, env=None, extra=(), chat="Ann Lee"):
        """Run with no --cdp-port: the Teams app port and/or the browser port point at fakes.
        The browser port (closed in tests, no_real_teams) is swapped for the browser fake by a thin wrapper around resolve_port."""
        e = {k: v for k, v in os.environ.items() if k not in ("TEAMS_OUTBOX_LOCK", "WHOSAID_CDP_PORT",
                                                              "WHOSAID_TEAMS_CDP_PORT")}
        e["WHOSAID_STAGER_TIME_SCALE"] = "0.01"
        e["TEAMS_OUTBOX_LOCK"] = str(self.lock)
        if app_fake is not None:
            e["WHOSAID_TEAMS_CDP_PORT"] = str(app_fake.port)
        elif app_port is not None:
            e["WHOSAID_TEAMS_CDP_PORT"] = str(app_port)
        e.update(env or {})
        bp = browser_fake.port if browser_fake else 0
        code = ("import sys,drafts_stager as d\n"
                "o=d.resolve_port\n"
                "def w(a):\n"
                "    r=o(a)\n"
                f"    if a.cdp_port=={no_real_teams.CLOSED_PORT}: a.cdp_port={bp}\n"
                "    return r\n"
                "d.resolve_port=w\n"
                "sys.exit(d.main(sys.argv[1:]))")
        return subprocess.run([sys.executable, "-c", code, "--chat", chat, "--md", str(self.md), *extra],
                              capture_output=True, text=True, env=e, timeout=40, cwd=str(Path(SCRIPT).parent))

    def test_app_mode_skips_empty_host_page(self):
        f = self.fake(rail=["Ann Lee"], targets=[self.T0, self.T1], browser="Edg/150.0")
        r = self.run_port(app_fake=f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(("Target.attachToTarget", {"targetId": "T1", "flatten": True}), f.calls)
        self.assertNotIn(("Target.attachToTarget", {"targetId": "T0", "flatten": True}), f.calls)
        self.assertNotIn("Target.createTarget", [m for m, _ in f.calls])
        f.never_sent(self)

    def test_app_mode_uploads_a_copy_from_inside_the_teams_sandbox(self):
        """The Teams desktop app is sandboxed: it can't read a page outside its container, so it shows the chip
        and drops it. In app mode the stager uploads a same-named copy from the container, then deletes it."""
        stage_dir = self.d / "container" / "whosaid-stage"
        f = self.fake(rail=["Ann Lee"], targets=[self.T0, self.T1], browser="Edg/150.0")
        r = self.run_port(app_fake=f, env={"WHOSAID_TEAMS_STAGE_DIR": str(stage_dir)},
                          extra=("--attach", str(self.page)))
        self.assertEqual(r.returncode, 0, r.stderr)
        sent = [p["files"] for m, p in f.calls if m == "DOM.setFileInputFiles"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(os.path.basename(sent[0][0]), "page.html")
        self.assertTrue(sent[0][0].startswith(str(stage_dir) + os.sep), sent)
        old = stage_dir / "stage-old"
        self.assertEqual(len(list(stage_dir.rglob("page.html"))), 1)  # kept for a slow upload
        old.mkdir()
        os.utime(old, (time.time() - 7200, time.time() - 7200))
        f2 = self.fake(rail=["Ann Lee"], targets=[self.T0, self.T1], browser="Edg/150.0")
        r = self.run_port(app_fake=f2, env={"WHOSAID_TEAMS_STAGE_DIR": str(stage_dir)},
                          extra=("--attach", str(self.page)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())  # copies older than an hour are pruned
        self.assertEqual(f.chips, ["page.html"])
        f.never_sent(self)

    def test_browser_mode_uploads_the_page_itself(self):
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f, "--attach", str(self.page), env_extra={"WHOSAID_TEAMS_STAGE_DIR": str(self.d / "x")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([p["files"] for m, p in f.calls if m == "DOM.setFileInputFiles"], [[str(self.page)]])

    def test_app_mode_prefers_chat_titled_for_the_requested_name(self):
        other = {"id": "T2", "title": "Chat | Zed Q | Microsoft Teams", "url": self.T1["url"]}
        mine = {"id": "T3", "title": "Chat | Ann Lee | Microsoft Teams", "url": self.T1["url"]}
        f = self.fake(rail=["Ann Lee"], targets=[self.T0, other, mine], browser="Edg/150.0")
        r = self.run_port(app_fake=f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(("Target.attachToTarget", {"targetId": "T3", "flatten": True}), f.calls)

    def test_app_mode_with_the_desktop_title_form(self):
        """The real app window title is "Chat | NAME", no "| Microsoft Teams" (checked live 2026-11-10)."""
        other = {"id": "T2", "title": "Chat | Zed Q", "url": self.T1["url"]}
        mine = {"id": "T3", "title": "Chat | Ann Lee", "url": self.T1["url"]}
        f = self.fake(rail=["Ann Lee"], targets=[self.T0, other, mine], browser="Edg/150.0",
                      titles={"Ann Lee": "Chat | Ann Lee"})
        r = self.run_port(app_fake=f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(("Target.attachToTarget", {"targetId": "T3", "flatten": True}), f.calls)
        self.assertIn("paste", f.ops)
        f.never_sent(self)

    def test_app_mode_probes_untitled_candidates_for_the_search_box(self):
        win = {"id": "T1", "title": "Microsoft Teams", "url": self.T1["url"]}  # no "Chat |" prefix
        f = self.fake(rail=["Ann Lee"], targets=[self.T0, win], browser="Edg/150.0")
        r = self.run_port(app_fake=f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(("Target.attachToTarget", {"targetId": "T1", "flatten": True}), f.calls)
        detached = [m for m, _ in f.calls if m == "Target.detachFromTarget"]
        self.assertGreaterEqual(len(detached), 2, "probe sessions were left attached")

    def test_app_mode_with_only_the_host_page_is_exit_1_and_opens_nothing(self):
        f = self.fake(rail=["Ann Lee"], targets=[self.T0], browser="Edg/150.0")
        r = self.run_port(app_fake=f)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("Teams app is up but no chat window found", r.stderr)
        self.assertNotIn("Target.createTarget", [m for m, _ in f.calls])

    def test_browser_mode_without_a_teams_page_still_opens_one(self):
        f = self.fake(rail=["Ann Lee"], teams_tab=False)
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Target.createTarget", [m for m, _ in f.calls])

    def test_browser_mode_with_edge_takes_the_first_teams_page_unchanged(self):
        # an Edg/ browser reached through --cdp-port is NOT app mode: first page wins, no chat-window pick
        f = self.fake(rail=["Ann Lee"], targets=[self.T0, self.T1], browser="Edg/150.0")
        r = self.run_stager(f)
        self.assertNotIn("Teams app is up", r.stderr)
        self.assertIn(("Target.attachToTarget", {"targetId": "T0", "flatten": True}), f.calls)
        self.assertNotIn("Target.detachFromTarget", [m for m, _ in f.calls])

    def test_port_table_app_port_answers_as_edge(self):
        app = self.fake(rail=["Ann Lee"], browser="Edg/150.0")
        br = self.fake(rail=["Ann Lee"])
        r = self.run_port(app_fake=app, browser_fake=br)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(app.calls and not br.calls, "app port first")

    def test_port_table_app_port_answers_as_non_edge(self):
        app = self.fake(rail=["Ann Lee"], browser="Chrome/150.0")
        br = self.fake(rail=["Ann Lee"])
        r = self.run_port(app_fake=app, browser_fake=br)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"port {app.port} is held by Chrome/150.0, not the Teams app; using the browser port", r.stderr)
        self.assertTrue(br.calls and not app.calls, "browser port used")

    def test_port_table_app_port_down(self):
        app = self.fake(rail=["Ann Lee"], browser="Edg/150.0")
        dead = app.port
        app.close()
        br = self.fake(rail=["Ann Lee"])
        r = self.run_port(app_port=dead, browser_fake=br)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(br.calls)
        self.assertNotIn("is held by", r.stderr)

    def test_port_table_explicit_flag_or_env_is_never_probed(self):
        # run the real script (no wrapper) with an Edg/ app fake on the app port: it must stay untouched
        app = self.fake(rail=["Ann Lee"], browser="Edg/150.0", targets=[self.T0])
        for how in ("flag", "env"):
            br = self.fake(rail=["Ann Lee"], targets=[self.T1])
            e = {k: v for k, v in os.environ.items() if k not in ("WHOSAID_CDP_PORT",)}
            e.update({"WHOSAID_STAGER_TIME_SCALE": "0.01", "TEAMS_OUTBOX_LOCK": str(self.lock),
                      "WHOSAID_TEAMS_CDP_PORT": str(app.port)})
            args = ["--cdp-port", str(br.port)] if how == "flag" else []
            if how == "env":
                e["WHOSAID_CDP_PORT"] = str(br.port)
            r = subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", str(self.md), *args],
                               capture_output=True, text=True, env=e, timeout=40)
            self.assertEqual(r.returncode, 0, f"{how}: {r.stderr}")
            self.assertTrue(br.calls, f"{how}: the explicit port was not used")
            self.assertFalse(app.calls, f"{how}: the app port was used")

    # ---- Q1109: a 1:1 labeled "Last, First (Org, Role)" is one person, opened by its thread id first ----
    ONE = "Lee, Ann (Org, Role)"
    ONE_ID = "19:aaa_bbb@unq.gbl.spaces"

    def test_comma_label_1to1_with_its_thread_id_opens_the_chat_not_new_message(self):
        f = self.fake(rail=["Zed", self.ONE], thread_ids={self.ONE: self.ONE_ID}, people=["Ann Lee"])
        r = self.run_stager(f, "--thread-id", self.ONE_ID, chat=self.ONE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("no person named", r.stderr)
        self.assertNotIn(f.NEWCHAT_XY, f.clicks, "a 1:1 never goes through New message")
        self.assertEqual(f.to_chips, [])
        self.assertEqual(f.chat, self.ONE)
        self.assertEqual(f.navigated, [], "the rail row with the id is used before any deep link")
        f.never_sent(self)

    def test_comma_label_1to1_off_the_rail_opens_by_its_deep_link(self):
        f = self.fake(rail=["Zed"], thread_ids={self.ONE: self.ONE_ID}, people=["Ann Lee"])
        r = self.run_stager(f, "--thread-id", self.ONE_ID, chat=self.ONE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(f.navigated), 1, f.navigated)
        self.assertIn("/l/chat/" + urllib.parse.quote(self.ONE_ID, safe=""), f.navigated[0])
        self.assertTrue(f.navigated[0].startswith("https://teams.cloud.microsoft/"), f.navigated[0])
        self.assertNotIn("search_find", f.ops, "no label search once the deep link opened it")
        self.assertNotIn(f.NEWCHAT_XY, f.clicks)
        self.assertEqual(f.chat, self.ONE)
        f.never_sent(self)

    def test_deep_link_that_lands_elsewhere_falls_back_to_search(self):
        f = self.fake(rail=["Zed"], search=[self.ONE], thread_ids={self.ONE: self.ONE_ID}, deep_links=False)
        r = self.run_stager(f, "--thread-id", self.ONE_ID, chat=self.ONE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(f.navigated), 1)
        self.assertIn("search_find", f.ops)
        self.assertEqual(f.chat, self.ONE)
        f.never_sent(self)

    def test_comma_label_1to1_without_a_thread_id_is_one_person(self):
        f = self.fake(rail=["Zed", self.ONE], people=["Ann Lee"])
        r = self.run_stager(f, chat=self.ONE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("no person named", r.stderr)
        self.assertNotIn(f.NEWCHAT_XY, f.clicks)
        self.assertEqual(f.chat, self.ONE)
        f.never_sent(self)

    def test_app_mode_never_navigates_to_a_deep_link(self):
        f = self.fake(rail=["Zed"], search=[self.ONE], thread_ids={self.ONE: self.ONE_ID},
                      targets=[self.T0, self.T1], browser="Edg/150.0")
        r = self.run_port(app_fake=f, extra=("--thread-id", self.ONE_ID), chat=self.ONE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.navigated, [])
        f.never_sent(self)

    def test_tab_on_the_browser_port_wins_over_the_teams_app_port(self):
        # the Teams app answers on its port, but --tab names a tab in the browser: no "no tab", the browser is used
        app = self.fake(rail=["Ann Lee"], browser="Edg/150.0", targets=[self.T0])
        br = self.fake(rail=["Ann Lee"], targets=[{"id": "B7", "title": "Chat | Microsoft Teams",
                                                   "url": "https://teams.cloud.microsoft/v2/"}])
        r = self.run_port(app_fake=app, browser_fake=br, extra=("--tab", "B7"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("no tab", r.stderr)
        self.assertTrue(br.calls and not app.calls, "the tab's own endpoint is used")
        br.never_sent(self)

    def test_tab_in_the_teams_app_keeps_app_mode(self):
        app = self.fake(rail=["Ann Lee"], browser="Edg/150.0", targets=[self.T0, self.T1])
        br = self.fake(rail=["Ann Lee"])
        r = self.run_port(app_fake=app, browser_fake=br, extra=("--tab", "T1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(app.calls and not br.calls)
        app.never_sent(self)

    def test_no_browser(self):
        f = self.fake(rail=["Ann Lee"])
        f.close()
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no browser on DevTools port", r.stderr)

    def test_opens_teams_tab_when_none(self):
        f = self.fake(rail=["Ann Lee"], teams_tab=False)
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Target.createTarget", [m for m, _ in f.calls])
        f.never_sent(self)

    def test_send_button_under_target_is_refused(self):
        f = self.fake(rail=["Ann Lee"])
        f.rail_xy = lambda i: SEND_XY  # the "chat" sits where the send button is
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("never sends", r.stderr)
        f.never_sent(self)

    def test_attach_button_with_send_in_its_tid_still_works(self):
        f = self.fake(rail=["Ann Lee"])
        self.assertEqual(f.elements[f.ATTACH_XY]["data-tid"], "sendMessageCommands-FilePicker")
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f.ATTACH_XY, f.clicks)
        self.assertEqual(f.chips, ["page.html"])
        f.never_sent(self)

    def test_only_these_attachments_removes_old_chips(self):
        f = self.fake(rail=["Ann Lee"], compose="old text", old_chips=["old1.html", "old2.html"])
        r = self.run_stager(f, "--replace", "--only-these-attachments", "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chips, ["page.html"])
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["attachments"], 1)
        self.assertLess(f.ops.index("editor_select"), f.ops.index("root_chip_removers"))
        self.assertLess(f.ops.index("root_chip_names"), f.ops.index("paste"))
        self.assertIn("in_root", f.ops)
        f.never_sent(self)

    def test_old_chips_stay_without_the_flag(self):
        f = self.fake(rail=["Ann Lee"], old_chips=["old1.html"])
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chips, ["old1.html", "page.html"])
        f.never_sent(self)

    def test_only_these_attachments_fails_when_a_chip_will_not_go(self):
        f = self.fake(rail=["Ann Lee"], old_chips=["old1.html", "stuck.html"])  # no remover for "stuck"
        r = self.run_stager(f, "--replace", "--only-these-attachments")
        self.assertEqual(r.returncode, 1)
        self.assertIn("couldn't remove the old attachments", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_only_these_attachments_without_replace_is_usage_error(self):
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f, "--only-these-attachments")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(f.calls, [])

    def test_compose_box_holding_only_invisible_characters_stages_without_replace(self):  # #295
        f = self.fake(rail=["Ann Lee"], compose="\u2060")
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("already holds", r.stderr)
        self.assertIn("paste", f.ops)
        f.never_sent(self)

    def test_compose_box_with_invisible_plus_real_text_still_refuses(self):  # #295
        f = self.fake(rail=["Ann Lee"], compose="\u2060hi")
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already holds 2 chars", r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertEqual(f.compose, "\u2060hi")
        f.never_sent(self)

    def earlier_new_chat(self, to_chips, **kw):
        """#296: Teams as an earlier --new-chat stage left it: the New message pane open, these people in To."""
        f = self.fake(**kw)
        f.newchat_open, f.to_chips = True, list(to_chips)
        return f

    def test_new_chat_rerun_continues_when_to_holds_exactly_the_person(self):  # #296
        f = self.earlier_new_chat(["Ann Lee"], people=["Ann Lee"])
        r = self.run_stager(f, "--new-chat", "--replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("already holds", r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee"])  # not picked twice
        self.assertNotIn("people_find", f.ops)  # nothing picked from the To field
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_new_chat_rerun_without_replace_continues_too(self):  # #296: the To field alone is not a reason to stop
        f = self.earlier_new_chat(["Ann Lee"], people=["Ann Lee"])
        r = self.run_stager(f, "--new-chat")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee"])
        f.never_sent(self)

    def test_new_chat_rerun_two_people_continues_in_any_order(self):  # #296
        f = self.earlier_new_chat(["Bob Ray", "Ann Lee"], people=["Ann Lee", "Bob Ray"])
        r = self.run_stager(f, "--new-chat", chat="Ann Lee, Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(f.to_chips), ["Ann Lee", "Bob Ray"])
        f.never_sent(self)

    def test_new_chat_rerun_still_refuses_someone_else(self):  # #296
        f = self.earlier_new_chat(["Zed Zee"], people=["Ann Lee", "Zed Zee"])
        r = self.run_stager(f, "--new-chat", "--replace")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the To field already holds", r.stderr)
        self.assertEqual(f.to_chips, ["Zed Zee"])
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_new_chat_rerun_still_refuses_extra_people(self):  # #296
        f = self.earlier_new_chat(["Ann Lee", "Zed Zee"], people=["Ann Lee", "Zed Zee"])
        r = self.run_stager(f, "--new-chat", "--replace")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the To field already holds", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_new_chat_rerun_still_refuses_a_missing_person(self):  # #296: Ann in To, draft for Ann and Bob
        f = self.earlier_new_chat(["Ann Lee"], people=["Ann Lee", "Bob Ray"])
        r = self.run_stager(f, "--new-chat", chat="Ann Lee, Bob Ray")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the To field already holds", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_new_chat_group_rerun_keeps_the_group_name_it_already_typed(self):  # #296: never typed twice
        f = self.earlier_new_chat(["Alice Adams", "Bob Brown"], rail=["Zed"], people=["Alice Adams", "Bob Brown"])
        f.group_name_open, f.group_name = True, "Launch crew"
        r = self.run_stager(f, "--group-name", "Launch crew", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.group_name, "Launch crew")
        self.assertNotIn("people_find", f.ops)
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_new_chat_group_rerun_refuses_another_group_name(self):  # #296
        f = self.earlier_new_chat(["Alice Adams", "Bob Brown"], rail=["Zed"], people=["Alice Adams", "Bob Brown"])
        f.group_name_open, f.group_name = True, "Other crew"
        r = self.run_stager(f, "--group-name", "Launch crew", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Group name box already holds", r.stderr)
        self.assertEqual(f.group_name, "Other crew")
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_new_chat(self):
        f = self.fake(people=["Ann Leeson", "Ann Lee"])
        r = self.run_stager(f, "--new-chat")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee"])
        self.assertEqual(f.title, "Chat | Microsoft Teams")  # no NAME in the title: the To chip is the check
        self.assertIn("to_chip", f.ops)
        self.assertNotIn("rail_find", f.ops)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["chat"], "Ann Lee")
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_new_chat_from_the_calendar_view_switches_to_chat_first(self):
        f = self.fake(people=["Ann Lee"])
        f.view = "calendar"
        r = self.run_stager(f, "--new-chat")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee"])
        self.assertLess(f.ops.index("chat_app_btn"), len(f.ops))
        self.assertIn(f.CHAT_APP_XY, f.clicks)
        f.never_sent(self)

    def test_new_chat_with_two_people_picks_each(self):
        f = self.fake(people=["Ann Lee", "Bob Ray", "Bob Rayne"])
        r = self.run_stager(f, "--new-chat", chat="Ann Lee, Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee", "Bob Ray"])
        f.never_sent(self)

    # ---- Q896 (was #223): people go through New message + the To picker; Teams finds their chat ----
    def out(self, r):
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_group_draft_uses_new_message_and_teams_opens_the_chat_they_have(self):
        # the rail has the chat too, but the To picker is what finds it: no rail or top-search lookup
        f = self.fake(rail=["Zed", "Alice and Bob Brown"], people=["Alice Adams", "Bob Brown"],
                      picker_chats={"Alice Adams|Bob Brown": "19:ab@thread.v2"})
        r = self.run_stager(f, chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f.NEWCHAT_XY, f.clicks)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown"])
        self.assertNotIn("rail_find", f.ops)
        self.assertNotIn("search_find", f.ops)
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        out = self.out(r)
        self.assertIs(out.get("existing_chat"), True)
        self.assertEqual(out["thread_id"], "19:ab@thread.v2")
        f.never_sent(self)

    def test_four_people_with_no_chat_start_one_instead_of_giving_up(self):
        # the Q896 give-up: a group draft not in the rail or search used to stop with "no chat named ..."
        people = ["Alice Adams", "Bob Brown", "Carol Cole", "Dan Dee"]
        f = self.fake(rail=["Zed"], people=people)
        r = self.run_stager(f, chat="Alice Adams, Bob Brown, Carol Cole and Dan Dee")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f.NEWCHAT_XY, f.clicks)
        self.assertEqual(f.to_chips, people)
        out = self.out(r)
        self.assertNotIn("existing_chat", out)
        self.assertNotIn("thread_id", out, "a 19:preview- id is never reported")
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    # ---- #315: --only-new-chat, for a fleet outbox draft whose members have no chat yet ----
    def test_only_new_chat_stages_a_chat_that_does_not_exist_yet(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"])
        r = self.run_stager(f, "--new-chat", "--only-new-chat", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown"])
        out = self.out(r)
        self.assertIs(out.get("new_chat"), True)
        self.assertNotIn("existing_chat", out)
        self.assertNotIn("thread_id", out)
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_only_new_chat_refuses_a_chat_they_already_have_before_typing(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"],
                      picker_chats={"Alice Adams|Bob Brown": "19:ab@thread.v2"})
        r = self.run_stager(f, "--new-chat", "--only-new-chat", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.out(r), {"sent": False, "reason": "chat_exists"})
        self.assertIn("already have a chat", r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertEqual(f.compose, "")
        f.never_sent(self)

    def test_only_new_chat_restage_into_the_pane_it_left_continues(self):  # the #296 rerun path, --replace
        f = self.earlier_new_chat(["Alice Adams", "Bob Brown"], people=["Alice Adams", "Bob Brown"])
        r = self.run_stager(f, "--new-chat", "--only-new-chat", "--replace", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIs(self.out(r).get("new_chat"), True)
        self.assertEqual(sorted(f.to_chips), ["Alice Adams", "Bob Brown"])
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_only_new_chat_needs_new_chat(self):
        f = self.fake(people=["Ann Lee"])
        r = self.run_stager(f, "--only-new-chat")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn("paste", f.ops)

    def test_new_chat_three_people_with_and_resolves_to_their_chat(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown", "Carol Cole"],
                      picker_chats={"Alice Adams|Bob Brown|Carol Cole": "19:abc@thread.v2"})
        r = self.run_stager(f, "--new-chat", chat="Alice Adams, Bob Brown and Carol Cole")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown", "Carol Cole"])
        self.assertIs(self.out(r).get("existing_chat"), True)
        f.never_sent(self)

    def test_group_label_with_first_names_picks_each_full_person(self):
        # a rail label lists people by first name ("Ann and Bo Chen"); the picker has the full names
        f = self.fake(rail=["Zed"], people=["Ann Lee", "Bo Chen"], picker_chats={"Ann Lee|Bo Chen": "19:x@thread.v2"})
        r = self.run_stager(f, chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee", "Bo Chen"])
        self.assertIs(self.out(r).get("existing_chat"), True)
        f.never_sent(self)

    def test_first_name_two_people_share_is_ambiguous(self):
        f = self.fake(rail=["Zed"], people=["Ann Lee", "Ann Ray", "Bo Chen"])
        r = self.run_stager(f, chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous: 2 people named Ann", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_titled_chat_that_reads_like_people_falls_back_to_the_rail(self):
        f = self.fake(rail=["Zed", "Sales and Marketing"])
        r = self.run_stager(f, chat="Sales and Marketing")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Sales and Marketing")
        self.assertIn("looking for a chat titled", r.stderr)
        self.assertEqual(f.to_chips, [])
        f.never_sent(self)

    def test_cut_label_with_plus_n_skips_the_picker(self):
        f = self.fake(rail=["Zed", "Ann, Bo, +3"])
        r = self.run_stager(f, chat="Ann, Bo, +3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(f.NEWCHAT_XY, f.clicks)
        f.never_sent(self)

    def test_group_thread_id_that_differs_is_a_note_not_a_stop(self):
        # the To chips prove the people; a cached id for another chat of theirs doesn't stop the stage
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"],
                      picker_chats={"Alice Adams|Bob Brown": "19:ab@thread.v2"})
        r = self.run_stager(f, "--thread-id", "19:old@thread.v2", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("19:old@thread.v2", r.stderr)
        self.assertEqual(self.out(r)["thread_id"], "19:ab@thread.v2")
        f.never_sent(self)

    def test_the_first_persons_1to1_shown_between_chips_is_not_taken_for_the_group(self):
        # live 2026-12-01: after the first chip Teams shows that person's 1:1 for a moment, then the group
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"],
                      thread_ids={"Alice Adams": "19:a_me@unq.gbl.spaces"},
                      picker_chats={"Alice Adams|Bob Brown": "19:ab@thread.v2"})
        r = self.run_stager(f, chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.out(r)["thread_id"], "19:ab@thread.v2")
        f.never_sent(self)

    def test_a_pane_that_stays_on_a_1to1_after_every_chip_stops_before_typing(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"])
        f.picked_id = lambda: "19:a_me@unq.gbl.spaces"
        r = self.run_stager(f, chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("still shows another chat", r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertEqual(f.compose, "")
        f.never_sent(self)

    def test_picked_chat_that_changes_before_the_paste_is_refused(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"],
                      picker_chats={"Alice Adams|Bob Brown": "19:ab@thread.v2"})
        orig = f.evaluate

        def drift(e):
            if "op:open_thread_id" in e and f.ops.count("open_thread_id") >= 4:  # 2 stale reads, 2 resolve reads
                f.picker_chats = {frozenset(["Alice Adams", "Bob Brown"]): "19:other@thread.v2"}
            return orig(e)
        f.evaluate = drift
        r = self.run_stager(f, chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_group_name_starts_a_new_group_even_when_one_exists(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"],
                      picker_chats={"Alice Adams|Bob Brown": "19:ab@thread.v2"})
        r = self.run_stager(f, "--group-name", "Launch crew", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown"])
        self.assertEqual(f.group_name, "Launch crew")
        self.assertIn(f.GROUP_TOGGLE_XY, f.clicks)
        out = self.out(r)
        self.assertEqual(out.get("group_name"), "Launch crew")
        self.assertNotIn("existing_chat", out)
        self.assertNotIn("thread_id", out)
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_group_name_where_teams_still_shows_the_old_chat_is_refused(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"])
        f.picked_id = lambda: "19:ab@thread.v2"
        r = self.run_stager(f, "--group-name", "Launch crew", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("still shows another chat", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_group_name_without_the_add_group_name_control_is_refused(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"], no_group_toggle=True)
        r = self.run_stager(f, "--group-name", "Launch crew", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("Add group name", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_group_name_needs_two_people(self):
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f, "--group-name", "Launch crew")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(f.calls, [])

    def test_blank_group_name_is_a_usage_error(self):
        f = self.fake(rail=["Zed"])
        r = self.run_stager(f, "--group-name", "  ", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(f.calls, [])

    def test_one_person_not_in_rail_or_search_falls_back_to_new_message(self):
        f = self.fake(rail=["Zed"], search=["Someone Else"], people=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Ann Lee"])
        self.assertIn("search_find", f.ops, "the rail and search come first for one name")
        self.assertLess(f.ops.index("search_find"), len(f.ops) - f.ops[::-1].index("people_find"))
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_page_control_pages_are_never_collapsed(self):
        f = self.fake(rail=["Zed"], page_pages=[["Row Two"]], people=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.page_clicks, 1, "one page loaded, then the control went; nothing to put back")
        self.assertEqual(f.clicks.count(f.MORE_XY), 1)
        self.assertIn("Row Two", f.rail)
        f.never_sent(self)

    def test_see_more_is_clicked_once_and_closed_again_when_the_chat_is_not_under_it(self):
        f = self.fake(rail=["Zed"], more_rows=["Cy Dee"], people=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.clicks.count(f.MORE_XY), 2)
        self.assertFalse(f.more_open)
        self.assertLess(f.clicks.index(f.MORE_XY), f.clicks.index(f.NEWCHAT_XY))
        f.never_sent(self)

    # #226: the rail's "See more" is load-next-page pagination, not a section that opens and closes
    def test_page_control_loads_pages_until_the_chat_shows_and_stops_there(self):
        f = self.fake(rail=["Zed"], page_pages=[["Row Two"], ["Ann Lee"], ["Row Four"]])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Ann Lee")
        self.assertEqual(f.page_clicks, 2)
        self.assertNotIn("search_find", f.ops, "found in the rail, no search needed")
        f.never_sent(self)

    def test_page_control_is_not_clicked_more_than_three_times(self):
        f = self.fake(rail=["Zed"], page_pages=[["R2"], ["R3"], ["R4"], ["R5"], ["Ann Lee"]], search=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.page_clicks, 3)
        self.assertIn("search_find", f.ops, "not in the first 4 pages: falls back to search")
        f.never_sent(self)

    def test_page_control_that_changes_nothing_is_clicked_once_then_search_takes_over(self):
        f = self.fake(rail=["Zed"], page_pages=[["Ann Lee"]], page_mode="noop", search=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.page_clicks, 1, "an unchanged control is never clicked twice")
        self.assertIn("search_find", f.ops)
        f.never_sent(self)

    def test_page_control_that_vanishes_after_a_click_ends_paging(self):
        f = self.fake(rail=["Zed"], page_pages=[["Ann Lee"]], page_mode="vanish", search=["Ann Lee"])
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.page_clicks, 1)
        self.assertIn("search_find", f.ops)
        f.never_sent(self)

    def test_collapse_more_never_clicks_a_page_control(self):
        import asyncio

        class C:
            def __init__(self):
                self.clicks = []

            async def ev(self, expr):
                return [{"x": 50, "y": 60, "w": 266, "label": "See more", "expanded": False, "page": True, "rows": 5}]

            async def click(self, x, y):
                self.clicks.append((x, y))

        for opened in ([0], [0, 1]):  # even a stale index that points at a page control
            c = C()
            asyncio.run(ds.collapse_more(c, opened))
            self.assertEqual(c.clicks, [], "a page control has nothing to collapse")
        # and an aria-expanded section that is open still is
        class D(C):
            async def ev(self, expr):
                return [{"x": 50, "y": 60, "w": 100, "label": "See less", "expanded": True}]
        d = D()
        asyncio.run(ds.collapse_more(d, [0]))
        self.assertEqual(d.clicks, [(50, 60)])

    def test_new_chat_with_no_existing_chat_starts_one_as_before(self):
        # control: nothing in the rail or search has these members, so New message and the To picker
        f = self.fake(rail=["Zed", "Alice Adams", "Alice and Cy Dee"], people=["Alice Adams", "Bob Brown"],
                      search=["Alice Adams", "Bob Brown"],
                      search_groups={"Alice, Bob and Cy": ["Alice Adams", "Bob Brown", "Cy Dee"]})
        r = self.run_stager(f, "--new-chat", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f.NEWCHAT_XY, f.clicks)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown"])
        self.assertEqual(f.typed, "", "the search box is left empty after the lookup")
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        self.assertNotIn("existing_chat", json.loads(r.stdout.strip().splitlines()[-1]))
        f.never_sent(self)

    def test_new_chat_three_people_with_and_start_one_with_each_in_the_to_picker(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown", "Carol Cole"])
        r = self.run_stager(f, "--new-chat", chat="Alice Adams, Bob Brown and Carol Cole")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown", "Carol Cole"])
        f.never_sent(self)

    def test_new_chat_with_a_thread_id_not_found_starts_one_without_claiming_the_id(self):
        f = self.fake(rail=["Zed"], people=["Alice Adams", "Bob Brown"])
        r = self.run_stager(f, "--new-chat", "--thread-id", "19:gone@thread.v2", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.to_chips, ["Alice Adams", "Bob Brown"])
        self.assertNotIn("thread_id", json.loads(r.stdout.strip().splitlines()[-1]))
        f.never_sent(self)

    def test_one_to_one_refuses_a_group_window_that_lists_the_person(self):
        f = self.fake(rail=["Ann Lee"], titles={"Ann Lee": "Chat | Cy Dee, Ann Lee | Microsoft Teams"})
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not Ann Lee", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_group_rail_name_matches_its_member_title(self):
        f = self.fake(rail=["Cy and Ann Lee"], titles={"Cy and Ann Lee": "Chat | Cy Dee, Ann Lee | Microsoft Teams"})
        r = self.run_stager(f, chat="Cy and Ann Lee")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("paste", f.ops)
        f.never_sent(self)

    def test_more_members_title_is_another_chat(self):
        """"Chat | Ann Lee, Bo Chen +1" has a third member: without a thread id it is not "Ann and Bo Chen"."""
        f = self.fake(rail=["Ann and Bo Chen"], titles={"Ann and Bo Chen": "Chat | Ann Lee, Bo Chen +1"})
        r = self.run_stager(f, chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not Ann and Bo Chen", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_thread_id_confirms_the_chat_whatever_its_title(self):
        f = self.fake(rail=["Zed", "Ann and Bo Chen"], titles={"Ann and Bo Chen": "Chat | Ann Lee, Bo Chen +1"},
                      thread_ids={"Ann and Bo Chen": "19:abc@thread.v2", "Zed": "19:zed@thread.v2"})
        r = self.run_stager(f, "--thread-id", "19:abc@thread.v2", chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Ann and Bo Chen")
        self.assertIn("open_thread_id", f.ops)
        f.never_sent(self)

    def test_thread_id_found_in_the_rail_under_another_name(self):
        # the rail renamed the group since the draft was written: the id still finds it
        f = self.fake(rail=["Zed", "Ann, Bo and Cy"], thread_ids={"Ann, Bo and Cy": "19:abc@thread.v2"})
        r = self.run_stager(f, "--thread-id", "19:abc@thread.v2", chat="Ann and Bo Chen")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Ann, Bo and Cy")
        f.never_sent(self)

    def test_thread_id_match_with_a_title_naming_another_chat_is_refused_before_the_compose_box(self):
        # the id read matched but the window shows another chat: the id came from elsewhere on the page
        f = self.fake(rail=["Zed Q", "Ann Lee"], titles={"Ann Lee": "Chat | Zed Q"},
                      thread_ids={"Ann Lee": "19:ann@thread.v2", "Zed Q": "19:zed@thread.v2"})
        r = self.run_stager(f, "--thread-id", "19:ann@thread.v2", "--replace", chat="Ann Lee")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn('window title is "Chat | Zed Q", not Ann Lee', r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertNotIn("compose_len", f.ops, "looked at (or cleared) the compose box")
        f.never_sent(self)

    def test_group_found_by_member_set_in_another_order(self):
        # #219: the rail shows Teams' short title, the draft lists the members, the title lists them sorted
        f = self.fake(rail=["Zed", "Alice and Bob Brown"], titles={"Alice and Bob Brown": "Chat | Alice Adams, Bob Brown"})
        r = self.run_stager(f, chat="Bob Brown, Alice Adams")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Alice and Bob Brown")
        f.never_sent(self)

    def test_group_found_by_member_set_via_search(self):
        f = self.fake(rail=["Zed"], search_groups={"Alice and Bob Brown": ["Alice Adams", "Bob Brown"]})
        f.titles = {}
        orig = f.click
        def click(x, y):
            orig(x, y)
            if f.chat == "Alice and Bob Brown":
                f.title = "Chat | Alice Adams, Bob Brown"
        f.click = click
        r = self.run_stager(f, chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Alice and Bob Brown")
        f.never_sent(self)

    def test_custom_group_title_found_by_its_thread_id(self):
        f = self.fake(rail=["Zed", "Launch Plan"], thread_ids={"Launch Plan": "19:grp@thread.v2", "Zed": "19:zed@thread.v2"})
        r = self.run_stager(f, "--thread-id", "19:grp@thread.v2", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Launch Plan")
        f.never_sent(self)

    def test_truncated_rail_label_is_not_a_name_match(self):
        chat = "Alice Adams, Bob Brown, Cara Cole, Dan Diaz, Eve Ellis"
        f = self.fake(rail=["Alice, Bob, Cara, +2"], search=["Someone Else"])
        r = self.run_stager(f, chat=chat)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no chat named", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_truncated_rail_label_found_by_thread_id(self):
        chat = "Alice Adams, Bob Brown, Cara Cole, Dan Diaz, Eve Ellis"
        f = self.fake(rail=["Alice, Bob, Cara, +2"], titles={"Alice, Bob, Cara, +2": "Chat | Alice Adams, Bob Brown +3"},
                      thread_ids={"Alice, Bob, Cara, +2": "19:big@thread.v2"})
        r = self.run_stager(f, "--thread-id", "19:big@thread.v2", chat=chat)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Alice, Bob, Cara, +2")
        f.never_sent(self)

    def test_one_on_one_and_group_with_the_same_person(self):
        rail = ["Alice and Bob Brown", "Bob Brown"]
        titles = {"Alice and Bob Brown": "Chat | Alice Adams, Bob Brown"}
        f = self.fake(rail=rail, titles=titles)
        r = self.run_stager(f, chat="Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chat, "Bob Brown", "a 1:1 draft opened the group")
        g = self.fake(rail=rail, titles=titles)
        r = self.run_stager(g, chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(g.chat, "Alice and Bob Brown", "a group draft opened the 1:1")
        f.never_sent(self)
        g.never_sent(self)

    def test_wrong_chat_open_is_refused_saying_where_it_is_and_where_it_meant_to_go(self):
        # the click lands in the 1:1 although the id is the group's: refuse before the compose box
        f = self.fake(rail=["Bob Brown", "Alice and Bob Brown"],
                      thread_ids={"Bob Brown": "19:dm@unq.gbl.spaces", "Alice and Bob Brown": "19:grp@thread.v2"})
        orig = f.click
        f.click = lambda x, y: orig(*f.rail_xy(0)) if (x, y) == f.rail_xy(1) else orig(x, y)
        r = self.run_stager(f, "--thread-id", "19:grp@thread.v2", "--replace", chat="Alice Adams, Bob Brown")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn('[open: "Chat | Bob Brown | Microsoft Teams" (thread 19:dm@unq.gbl.spaces); '
                      "meant: Alice Adams, Bob Brown (thread 19:grp@thread.v2)]", r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertNotIn("compose_len", f.ops)
        f.never_sent(self)

    def test_label_alts_cover_teams_short_titles(self):
        alts = ds.label_alts("Bob Brown, Alice Adams")
        self.assertEqual(alts[0], "Bob Brown, Alice Adams")
        for lab in ("Alice and Bob Brown", "Alice Adams, Bob Brown", "Bob and Alice"):
            self.assertIn(lab, alts)
        self.assertIn("Alice, Bob, and Cara", ds.label_alts("Cara Cole, Alice Adams, Bob Brown"))
        self.assertEqual(ds.label_alts("Bob Brown"), ["Bob Brown"])
        self.assertFalse([a for a in ds.label_alts("Alice Adams, Bob Brown") if "+" in a])

    def test_thread_id_unreadable_falls_back_to_the_exact_title(self):
        f = self.fake(rail=["Ann Lee"], thread_ids={})
        r = self.run_stager(f, "--thread-id", "19:ann@thread.v2", chat="Ann Lee")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("paste", f.ops)
        f.never_sent(self)

    def test_title_names_takes_a_member_subset_only_from_a_plus_n_title(self):
        tn = ds.title_names
        group = "Ann Lee, Bo Chen and Cy Dee"
        self.assertTrue(tn("Chat | Ann Lee, Bo Chen +1", group))
        self.assertFalse(tn("Chat | Ann Lee", group), "a 1:1 is another chat")
        self.assertFalse(tn("Chat | Ann Lee, Bo Chen | Microsoft Teams", group), "another group")
        self.assertFalse(tn("Chat | Ann Lee, Zed Q +1", group))

    def test_thread_id_mismatch_refused_even_with_the_exact_title(self):
        f = self.fake(rail=["Ann Lee"], thread_ids={"Ann Lee": "19:other@unq.gbl.spaces"})
        r = self.run_stager(f, "--thread-id", "19:want@unq.gbl.spaces")
        self.assertEqual(r.returncode, 1)
        self.assertIn("thread", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_title_matches_rules(self):
        tm = ds.title_matches
        self.assertFalse(tm("Chat | Ann Lee, Bo Chen +1", "Ann and Bo Chen"))
        self.assertFalse(tm("Chat | Ann Lee +2", "Ann Lee"))
        self.assertTrue(tm("Chat | Ann Lee | Microsoft Teams", "Ann Lee"))
        self.assertTrue(tm("Chat | Ann Lee", "Ann Lee"))  # the desktop app's window title
        self.assertFalse(tm("Chat | Cy Dee, Ann Lee", "Ann Lee"))
        self.assertTrue(tm("Chat | Cy Dee, Ann Lee", "Cy and Ann Lee"))
        self.assertFalse(tm("Chat | Cy Dee, Ann Lee | Microsoft Teams", "Ann Lee"))
        self.assertTrue(tm("Chat | Cy Dee, Ann Lee | Microsoft Teams", "Cy and Ann Lee"))
        self.assertTrue(tm("Chat | Cy Dee, Ann Lee | Microsoft Teams", "Ann Lee, Cy Dee"))
        self.assertFalse(tm("Chat | Cy Dee, Ann Lee, Bo Ray | Microsoft Teams", "Cy and Ann Lee"))
        self.assertFalse(tm("Chat | Ann Leeson | Microsoft Teams", "Ann Lee"))
        self.assertTrue(tm("Chat | Release crew | Microsoft Teams", "release crew"))
        self.assertFalse(tm("", "Ann Lee"))

    def test_new_chat_no_such_person(self):
        f = self.fake(people=["Ann Leeson"])
        r = self.run_stager(f, "--new-chat")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no person named Ann Lee", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_new_chat_ambiguous(self):
        f = self.fake(people=["Ann Lee", "Ann Lee"])
        r = self.run_stager(f, "--new-chat")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous: 2 people named Ann Lee", r.stderr)
        self.assertEqual(f.to_chips, [])
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_two_mentions_in_order_then_body(self):
        f = self.fake(rail=["Ann Lee"], compose="old", mention_dir=["Bob Ray", "Bob Rayne", "Cy Dee"])
        r = self.run_stager(f, "--replace", "--mention", "Cy Dee", "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.mentions, ["Cy Dee", "Bob Ray"])
        self.assertTrue(f.compose.startswith("Cy Dee Bob Ray Hi **Ann**"), f.compose)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["mentions"], 2)
        self.assertLess(f.ops.index("editor_select"), f.ops.index("mention_find"))
        self.assertLess(len(f.ops) - 1 - f.ops[::-1].index("mention_find"), f.ops.index("paste"))
        f.never_sent(self)

    def test_mention_list_that_ignores_the_first_key_is_retyped(self):
        """Live: right after a clear the first key opens no @ list; Backspace and the letter again does."""
        f = self.fake(rail=["Ann Lee"], compose="old", mention_dir=["Bob Ray"], mention_lazy=True)
        r = self.run_stager(f, "--replace", "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.mentions, ["Bob Ray"])
        self.assertTrue(f.compose.startswith("Bob Ray Hi **Ann**"), f.compose)
        self.assertNotIn("@", f.compose)
        f.never_sent(self)

    def test_literal_at_name_is_stripped_from_the_body(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Bob Ray"])
        self.md.write_text("Hey @Bob Ray please look at [this](https://example.com/d).\n")
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.compose, "Bob Ray Hey please look at [this](https://example.com/d).")
        self.assertNotIn("@Bob Ray", f.pasted_html)
        self.assertEqual(f.mentions, ["Bob Ray"])
        f.never_sent(self)

    def test_mention_last_letter_is_a_real_key_event(self):
        """#183: the picker ignores a one-shot insertText, so the last letter goes as keyDown/keyUp."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Bob Ray"])
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        inserted = [p["text"] for m, p in f.calls if m == "Input.insertText"]
        self.assertIn("@Bob Ra", inserted)
        self.assertNotIn("@Bob Ray", inserted)
        keys = [(p["type"], p.get("text")) for m, p in f.calls if m == "Input.dispatchKeyEvent" and p.get("key") == "y"]
        self.assertEqual(keys, [("keyDown", "y"), ("keyUp", None)])
        self.assertEqual(f.mentions, ["Bob Ray"])
        f.never_sent(self)

    def test_mention_without_suggestion_refused(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Someone Else"])
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no mention suggestion for Bob Ray", r.stderr)
        self.assertNotIn("paste", f.ops)
        self.assertEqual((f.compose, f.mention_typed), ("", ""))  # the half-typed @ was cleaned up
        f.never_sent(self)

    # ---- #310: a person the @ list shows only for their first name, and a letter Teams drops --------

    def test_a_person_listed_only_by_first_name_is_mentioned(self):
        """Seen live: the @ list had nobody for a full name and listed the person for a shorter query."""
        names = ["Ann One", "Bea Two", "Cy Three", "Dee Fourth"]
        for blind in (set(), {"Dee Fourth"}):  # the control: the same four, listed by full name
            with self.subTest(blind=blind):
                f = self.fake(rail=["Ann Lee"], mention_dir=["Dee Other", *names])
                f.blind_queries = blind
                r = self.run_stager(f, *[a for n in names for a in ("--mention", n)])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(f.mentions, names)
                self.assertTrue(f.compose.startswith("Ann One Bea Two Cy Three Dee Fourth Hi **Ann**"), f.compose)
                self.assertNotIn("@", f.compose)
                f.never_sent(self)

    def test_a_dropped_letter_does_not_cost_the_space_after_the_previous_mention(self):
        """The query's last letter is keyed again when no list opens; when Teams drops that key the box holds one
        letter less than was typed, and one Backspace per typed letter ate the space before the @."""
        for lost in (set(), {(2, 3)}):  # the control: every letter lands
            with self.subTest(lost=lost):
                f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Three", "Dee F"])
                f.blind_queries, f.lost_keys = {"Dee F", "Dee "}, lost  # nor for the text short of its letter
                r = self.run_stager(f, "--mention", "Cy Three", "--mention", "Dee F")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(f.mentions, ["Cy Three", "Dee F"])
                self.assertTrue(f.compose.startswith("Cy Three Dee F Hi **Ann**"), f.compose)
                f.never_sent(self)

    def test_a_dropped_backspace_is_pressed_again(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Three", "Dee Fourth"])
        f.blind_queries = {"Dee Fourth"}
        f.lost_backspaces = {(2, 4), (2, 6)}  # the first two are the re-keys'
        r = self.run_stager(f, "--mention", "Cy Three", "--mention", "Dee Fourth")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(f.compose.startswith("Cy Three Dee Fourth Hi **Ann**"), f.compose)
        f.never_sent(self)

    def assert_nobody_mentioned(self, f, r, why):
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(why, r.stderr)
        self.assertEqual((f.mentions, f.compose), ([], ""))
        self.assertFalse([c for c in f.clicks for i in range(6) if tuple(c) == tuple(f.mention_xy(i))], "clicked a row")
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_two_people_with_the_same_full_name_are_never_guessed_between(self):
        """Both stop: listed by the full name, and listed only by the first name."""
        for blind in (set(), {"Dee Fourth"}):
            with self.subTest(blind=blind):
                f = self.fake(rail=["Ann Lee"], mention_dir=["Dee Fourth", "Dee Other", "Dee Fourth"])
                f.blind_queries = blind
                r = self.run_stager(f, "--mention", "Dee Fourth")
                self.assert_nobody_mentioned(f, r, "ambiguous: 2 mention suggestions named Dee Fourth")

    def test_a_namesake_listed_late_still_stops_it(self):
        """The first-name list fills in: the second Dee Fourth comes after the first one settled."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Dee Fourth"])
        f.blind_queries = {"Dee Fourth"}
        real, reads = f.evaluate, []

        def evaluate(expr):
            if "op:mention_hit" in expr:
                reads.append(1)
                f.mention_dir.append("Dee Fourth")
            return real(expr)
        f.evaluate = evaluate
        r = self.run_stager(f, "--mention", "Dee Fourth")
        self.assertTrue(reads)
        self.assert_nobody_mentioned(f, r, "ambiguous: 2 mention suggestions named Dee Fourth")

    def test_someone_else_with_that_first_name_is_never_picked(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Dee Other", "Dee Fourthly", "dee fourth"])
        r = self.run_stager(f, "--mention", "Dee Fourth")
        self.assert_nobody_mentioned(f, r, "no mention suggestion for Dee Fourth")
        self.assertIn("@De", [p["text"] for m, p in f.calls if m == "Input.insertText"])  # the first name was tried

    def test_a_list_that_moves_under_the_click_stops_it(self):
        """The click lands on the row that took the place of the right one: the new mention's name gives it away."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Dee Fourth", "Dee Other"])
        real = f.click

        def click(x, y):
            if (x, y) == tuple(f.mention_xy(0)):
                f.mention_dir.reverse()
                f.mention_typed = "@Dee"
                f.compose = "@Dee"
            real(x, y)
        f.click = click
        r = self.run_stager(f, "--mention", "Dee Fourth")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Teams inserted a mention of someone other than Dee Fourth", r.stderr)
        self.assertNotIn("Dee Other", r.stderr)
        self.assertEqual((f.mentions, f.compose), ([], ""))
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_text_someone_types_during_a_query_is_never_erased(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Three"])
        real = f.evaluate

        def evaluate(expr):
            if "op:mention_find" in expr and f.queries == 2 and "wait" not in f.compose:
                f.compose += " wait"
            return real(expr)
        f.evaluate = evaluate
        r = self.run_stager(f, "--mention", "Cy Three", "--mention", "Dee Fourth")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the compose box changed while a mention was being typed", r.stderr)
        self.assertEqual(f.compose, "Cy Three @Dee Fourth wait")
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def hook(self, f, fn):
        """Run FN(op name, real) in place of each evaluate of F; real() is the fake's own answer."""
        real = f.evaluate
        f.evaluate = lambda expr: fn(OP_RE.match(expr).group(1), lambda: real(expr))

    def two_mentions(self, f):
        return self.run_stager(f, "--mention", "Cy Three", "--mention", "Dee Fourth")

    def first_name_fake(self, *people, **kw):
        f = self.fake(rail=["Ann Lee"], mention_dir=list(people), **kw)
        f.blind_queries = {"Dee Fourth"}
        return f

    def test_a_name_that_starts_the_right_one_is_not_it(self):
        """The row of "Dee" takes the place of "Dee Fourth" under the click."""
        f = self.first_name_fake("Dee Fourth", "Dee")
        real = f.click

        def click(x, y):
            if (x, y) == tuple(f.mention_xy(0)) and f.mention_options():
                f.mention_dir.reverse()
            real(x, y)
        f.click = click
        r = self.run_stager(f, "--mention", "Dee Fourth")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("someone other than Dee Fourth", r.stderr)
        self.assertEqual((f.mentions, f.compose), ([], ""))
        f.never_sent(self)

    def test_a_person_found_by_first_name_alone_is_named_to_check(self):
        """A list that leaves a namesake out can't be told from one person: the output says so."""
        f = self.first_name_fake("Cy Three", "Dee Fourth")
        r = self.two_mentions(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["mentions_by_shorter_name"], ["Dee Fourth"])
        self.assertIn("check it is the right person before you send", r.stderr)
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Three", "Dee Fourth"])
        r = self.two_mentions(f)
        self.assertNotIn("mentions_by_shorter_name", r.stdout)
        self.assertNotIn("right person", r.stderr)

    def test_a_namesake_that_loads_after_the_list_settled_stops_it(self):
        """No pause before the click would miss it: it shows up on the 6th read of the first-name list."""
        f = self.first_name_fake("Dee Fourth")
        reads = []

        def late(name, real):
            if name == "mention_find" and f.mention_typed == "@Dee":
                reads.append(1)
                if len(reads) == 6:
                    f.mention_dir.append("Dee Fourth")
            return real()
        self.hook(f, late)
        r = self.run_stager(f, "--mention", "Dee Fourth")
        self.assertGreaterEqual(len(reads), 6)
        self.assert_nobody_mentioned(f, r, "ambiguous: 2 mention suggestions named Dee Fourth")

    def test_a_list_that_goes_away_before_the_click_is_not_clicked(self):
        f = self.first_name_fake("Dee Fourth")

        def gone(name, real):
            out = real()
            if name == "mention_hit":
                f.mention_dir.clear()
            return out
        self.hook(f, gone)
        r = self.run_stager(f, "--mention", "Dee Fourth")
        self.assert_nobody_mentioned(f, r, "the suggestion for Dee Fourth went away; nothing clicked")

    def test_a_dropped_backspace_before_the_re_keyed_letter_is_not_someone_typing(self):
        for lost in ({(2, 1)}, {(2, 1), (2, 2)}):
            with self.subTest(lost=lost):
                f = self.first_name_fake("Cy Three", "Dee Fourth")
                f.lost_backspaces = lost
                r = self.two_mentions(f)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(f.compose.startswith("Cy Three Dee Fourth Hi **Ann**"), f.compose)
                f.never_sent(self)

    def test_a_lost_last_letter_is_keyed_again_without_a_backspace(self):
        """The list never opened because the letter never landed: one more key, and the full name is found."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Three", "Dee Fourth"])
        f.lost_keys = {(2, 1)}
        r = self.two_mentions(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(f.compose.startswith("Cy Three Dee Fourth Hi **Ann**"), f.compose)
        self.assertNotIn("mentions_by_shorter_name", r.stdout)

    def test_a_name_with_an_at_sign_is_mentioned(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["@Dee Fourth", "Cy Three"])
        r = self.run_stager(f, "--mention", "@Dee Fourth", "--mention", "Cy Three")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.mentions, ["@Dee Fourth", "Cy Three"])

    def test_text_typed_just_before_the_take_back_is_kept(self):
        f = self.first_name_fake("Cy Three", "Dee Fourth")
        done = []

        def typing(name, real):
            out = real()
            if name == "mention_count" and f.queries == 2 and f.compose.endswith("@Dee Fourth") and not done:
                done.append(1)
                f.compose += " wait"
            return out
        self.hook(f, typing)
        r = self.two_mentions(f)
        self.assertTrue(done)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(f.compose, "Cy Three @Dee Fourth wait")

    def test_a_box_read_that_lags_never_costs_a_character(self):
        for lag in (1, 2, 3):
            with self.subTest(lag=lag):
                f = self.first_name_fake("Cy Three", "Dee Fourth")
                st = {"shown": "", "left": 0}

                def stale(name, real, f=f, st=st, lag=lag):
                    now = real()
                    if name != "compose_text":
                        return now
                    if now != st["shown"] and len(now) < len(st["shown"]) and st["left"] < lag:
                        st["left"] += 1
                        return st["shown"]
                    st.update(shown=now, left=0)
                    return now
                self.hook(f, stale)
                r = self.two_mentions(f)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(f.compose.startswith("Cy Three Dee Fourth Hi **Ann**"), f.compose)

    def test_text_typed_while_a_query_is_taken_back_is_kept(self):
        f = self.first_name_fake("Cy Three", "Dee Fourth")
        done = []

        def typing(name, real):
            if name == "compose_text" and f.queries == 2 and f.compose.endswith("@Dee Fo") and not done:
                done.append(1)
                f.compose += " wait"
            return real()
        self.hook(f, typing)
        r = self.two_mentions(f)
        self.assertTrue(done)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the compose box changed while a mention was being typed", r.stderr)
        self.assertEqual(f.compose, "Cy Three @Dee Fo wait")
        f.never_sent(self)

    def test_text_typed_between_two_mentions_is_kept(self):
        for people in (["Cy Three"], ["Cy Three", "Dee Fourth"]):
            with self.subTest(people=people):
                f = self.fake(rail=["Ann Lee"], mention_dir=people)
                done = []

                def typing(name, real, f=f, done=done):
                    if name == "caret_end" and f.compose == "Cy Three " and not done:
                        done.append(1)
                        f.compose += "my own words "
                    return real()
                self.hook(f, typing)
                r = self.two_mentions(f)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("the compose box changed while a mention was being typed", r.stderr)
                self.assertEqual(f.compose, "Cy Three my own words ")
                self.assertNotIn("paste", f.ops)
                f.never_sent(self)

    def test_a_message_sent_between_two_queries_says_so(self):
        f = self.first_name_fake("Cy Three", "Dee Fourth")
        done = []

        def sent(name, real):
            if name == "caret_end" and f.queries == 2 and f.compose == "Cy Three " and not done:
                done.append(1)
                f.stub_sent()
            return real()
        self.hook(f, sent)
        r = self.two_mentions(f)
        self.assertTrue(done)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("compose box emptied mid-stage", r.stderr)
        self.assertNotIn("paste", f.ops)

    def test_a_mention_whose_name_shows_late_is_waited_for(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Three"])
        reads = []

        def late(name, real):
            if name == "last_mention":
                reads.append(1)
                if len(reads) < 3:
                    return ""
            return real()
        self.hook(f, late)
        r = self.run_stager(f, "--mention", "Cy Three")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(reads), 3)

    def test_an_empty_box_may_read_as_any_blank(self):
        for before, after in (("\u00a0", "\n"), ("\n", "\u00a0"), ("\u2060", "\n\n")):
            with self.subTest(before=before, after=after):
                f = self.first_name_fake("Dee Fourth")

                def blank(name, real, f=f, before=before, after=after):
                    now = real()
                    return now if name != "compose_text" or now else after if f.queries else before
                self.hook(f, blank)
                r = self.run_stager(f, "--mention", "Dee Fourth")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(f.compose.startswith("Dee Fourth Hi **Ann**"), f.compose)

    def test_mention_queries(self):
        for name, want in (("Dee Fourth", ["Dee Fourth", "Dee"]), ("Ana B", ["Ana B", "Ana"]), ("Bob", ["Bob"]),
                           ("Ana B Cole", ["Ana B Cole", "Ana Cole", "Ana"]), ("J. Doe", ["J. Doe", "Doe"]),
                           ("Fourth, Dee", ["Fourth, Dee", "Fourth"]), ("A B", ["A B"])):
            self.assertEqual(ds.mention_queries(name), want)

    def test_typed_query_counts_only_what_the_box_holds(self):
        tq = lambda now, base, q="Dee Fourth": ds.typed_query(ds.box_text(now), ds.box_text(base), q)  # noqa: E731
        self.assertEqual(tq("\u2060Cy\u00a0Three\u00a0@Dee\u00a0Fourt", "\u2060Cy\u00a0Three\u00a0\u2060"), "@Dee Fourt")
        self.assertEqual(tq("@Dee Fourth", "\n"), "@Dee Fourth")  # an empty box can read as a lone newline
        self.assertEqual(tq("@Dee Fourth\n", "\n"), "@Dee Fourth")
        self.assertEqual(tq("Cy Three\u00a0", "Cy Three "), "")
        for now in ("", "Cy Three", "h", "Cy Three @Dee Fourth!", "Bo @Dee Fourth", "Cy Three @Eed"):
            self.assertIsNone(tq(now, "Cy Three "), now)

    def test_covered_mention_option_is_never_clicked(self):
        """#277: the point at the option's centre is not that option (mention_hit false): no click, the
        typed @query is taken back, nothing pasted."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Bob Ray"])
        f.mention_covered = True
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the suggestion for Bob Ray is covered", r.stderr)
        self.assertNotIn(f.mention_xy(0), [tuple(c) for c in f.clicks])
        self.assertEqual(f.mentions, [])
        self.assertNotIn("paste", f.ops)
        self.assertEqual((f.compose, f.mention_typed), ("", ""))
        f.never_sent(self)

    def test_ambiguous_mention_refused(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Bob Ray", "Bob Ray"])
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous: 2 mention suggestions named Bob Ray", r.stderr)
        self.assertEqual(f.mentions, [])
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    # ---- #221: a stub sent mid-stage, and the hands-off warning ----------------------------------

    NO_RETRY = ("no mention suggestion", "staging again", "rerun", "--replace", "may still hold")

    def assert_emptied_mid_stage(self, f, r, mid_query=False):
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("compose box emptied mid-stage; check the chat, it may have been sent", r.stderr)
        for hint in self.NO_RETRY:
            self.assertNotIn(hint, r.stderr, "a retry hint on top of a sent stub")
        self.assertNotIn("paste", f.ops)
        self.assertIsNotNone(f.emptied_at)
        after = f.calls[f.emptied_at:]
        # mid-query, the query itself still gets its last letter (and the retypes); nothing after that: no
        # Escape/Backspace clean-up, no select-all clear, no next @query
        typed = [(m, p.get("key") or p.get("text")) for m, p in after if m in ("Input.insertText", "Input.dispatchKeyEvent")
                 and not (mid_query and (p.get("key") in ("y", "Backspace") and m == "Input.dispatchKeyEvent"))]
        self.assertFalse(typed, f"kept typing into the box after it emptied: {typed}")
        self.assertFalse([p for m, p in after if m == "Runtime.evaluate" and "op:editor_select" in p["expression"]],
                         "cleared the box after it emptied")
        f.never_sent(self)

    def test_box_emptied_while_a_mention_query_is_typed_says_it_may_have_been_sent(self):
        """#221 part 2: the box empties (a stub was sent) and the next @query finds nobody. The old error blamed
        the picker ("no mention suggestion for Bob Ray") and invited a retry on top of the sent stub."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Dee", "Bob Ray", "Al Po"], empty_on_query=2)
        r = self.run_stager(f, "--mention", "Cy Dee", "--mention", "Bob Ray", "--mention", "Al Po")
        self.assert_emptied_mid_stage(f, r, mid_query=True)
        self.assertEqual(f.stub, "Cy Dee ")

    def test_box_emptied_during_the_only_mentions_query_says_it_may_have_been_sent(self):
        """#221: a stub sent while the first (here the only) @query is typed. The retype puts one letter back,
        so neither the mention count nor an empty box shows it; the box being shorter than the query does."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Bob Ray"], empty_on_key=1)
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assert_emptied_mid_stage(f, r, mid_query=True)
        self.assertEqual(f.stub, "@Bob Ray")

    def test_box_emptied_between_mentions_stops_before_the_next_one(self):
        """#221 part 1: the watch between steps. The old code typed the next mention into the empty box,
        pasted the body after it and reported success."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Dee", "Bob Ray"], empty_after_mention=1)
        r = self.run_stager(f, "--mention", "Cy Dee", "--mention", "Bob Ray")
        self.assert_emptied_mid_stage(f, r)
        self.assertEqual(f.mentions, [])
        self.assertEqual(f.compose, "", "typed into the box after it emptied")

    def test_box_emptied_after_the_last_mention_stops_before_the_paste(self):
        f = self.fake(rail=["Ann Lee"], mention_dir=["Cy Dee"], empty_after_mention=1)
        r = self.run_stager(f, "--mention", "Cy Dee")
        self.assert_emptied_mid_stage(f, r)

    def test_hands_off_warning_comes_before_the_first_keystroke_in_the_compose_box(self):
        """#221 part 1: the stager says to keep hands off Teams before it types into the compose box. Run
        in-process so its stderr and the CDP calls land in one ordered list."""
        f = self.fake(rail=["Ann Lee"], compose="old", mention_dir=["Bob Ray"])

        class Rec:
            def write(self, t):
                if t.strip():
                    f.calls.append(("stderr", {"text": t}))
                return len(t)

            def flush(self):
                pass

        env = {"TEAMS_OUTBOX_LOCK": str(self.lock), "WHOSAID_STAGER_TIME_SCALE": "0.01"}
        with patch.dict(os.environ, env), patch.object(sys, "stderr", Rec()), \
                patch.object(ds, "notify", create=True) as note:
            rc = ds.main(["--chat", "Ann Lee", "--md", str(self.md), "--cdp-port", str(f.port),
                          "--replace", "--mention", "Bob Ray"])
        self.assertEqual(rc, 0)
        warn = [i for i, (m, p) in enumerate(f.calls) if m == "stderr" and "hands off" in p["text"].lower()]
        self.assertTrue(warn, f"no hands-off warning on stderr: {[p for m, p in f.calls if m == 'stderr']}")
        self.assertIn("Enter", f.calls[warn[0]][1]["text"])
        first_op = next(i for i, (m, p) in enumerate(f.calls) if m == "Runtime.evaluate"
                        and p["expression"].startswith(("/*op:editor_focus*/", "/*op:editor_select*/", "/*op:caret_end*/")))
        first_key = next(i for i, (m, p) in enumerate(f.calls[first_op:], first_op)
                         if m in ("Input.dispatchKeyEvent", "Input.insertText"))
        self.assertLess(warn[0], first_op, "warned only after touching the compose box")
        self.assertLess(warn[0], first_key)
        note.assert_called_once()
        self.assertIn("Enter", note.call_args[0][0])

    def test_notify_is_an_osascript_argv_and_never_fatal(self):
        with patch.dict(os.environ, {"WHOSAID_STAGER_NOTIFY": "1"}), patch.object(ds.sys, "platform", "darwin"), \
                patch.object(ds.subprocess, "Popen") as po:
            ds.notify('a "quoted" msg')
        argv = po.call_args[0][0]
        self.assertEqual(argv[0], "osascript")
        self.assertIn('a "quoted" msg', argv, "the text goes in as an argument, not into the script")
        self.assertFalse([a for a in argv if "display notification" in a and "quoted" in a])
        with patch.dict(os.environ, {"WHOSAID_STAGER_NOTIFY": "1"}), patch.object(ds.sys, "platform", "darwin"), \
                patch.object(ds.subprocess, "Popen", side_effect=OSError("no osascript")):
            ds.notify("x")  # no raise
        for env, plat in (({"WHOSAID_STAGER_NOTIFY": "0"}, "darwin"), ({"WHOSAID_STAGER_NOTIFY": "1"}, "linux")):
            with patch.dict(os.environ, env), patch.object(ds.sys, "platform", plat), \
                    patch.object(ds.subprocess, "Popen") as po:
                ds.notify("x")
            po.assert_not_called()

    def test_mentions_lead_and_the_body_follows_with_the_reason_written_down(self):
        """#221 asked for body-first; the stager keeps mentions first (PLACEMENT RULE) and says why in the code."""
        f = self.fake(rail=["Ann Lee"], mention_dir=["Bob Ray"])
        r = self.run_stager(f, "--mention", "Bob Ray")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(len(f.ops) - 1 - f.ops[::-1].index("mention_find"), f.ops.index("paste"))
        src = Path(SCRIPT).read_text()
        self.assertIn("Why mentions go before the body (#221)", src)

    # ---- review fixes -------------------------------------------------------------------------

    def test_restage_never_touches_history_attachments(self):
        """M1: history cards (outside the compose root) have Remove/Delete controls; none may be clicked."""
        f = self.fake(rail=["Ann Lee"], compose="old text", old_chips=["old1.html", "old2.html"],
                      history=["hist1.html", "hist2.html"])
        r = self.run_stager(f, "--replace", "--only-these-attachments", "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chips, ["page.html"])
        self.assertEqual(f.history_clicked, [])
        self.assertEqual(f.history, ["hist1.html", "hist2.html"])
        self.assertFalse([c for c in f.clicks if f.near_history(*c)], f.clicks)
        f.never_sent(self)

    def test_remover_outside_the_root_is_never_clicked(self):
        """M1: even if the remover query returned a point outside the root, the hit test refuses it."""
        f = self.fake(rail=["Ann Lee"], old_chips=["old1.html"], history=["hist1.html"])
        orig = f.evaluate
        hx, hy = f.history_xy(0)
        f.evaluate = lambda e: [{"x": hx, "y": hy}] if "op:root_chip_removers" in e else orig(e)
        r = self.run_stager(f, "--replace", "--only-these-attachments")
        self.assertEqual(r.returncode, 1)
        self.assertIn("outside the compose box", r.stderr)
        self.assertEqual(f.history_clicked, [])
        self.assertNotIn("paste", f.ops)

    def test_remove_click_that_does_nothing_fails_after_one_click(self):
        """M1: the count must drop after a click, else exit 1 without clicking again."""
        f = self.fake(rail=["Ann Lee"], old_chips=["old1.html", "old2.html"], remover_noop=True)
        r = self.run_stager(f, "--replace", "--only-these-attachments")
        self.assertEqual(r.returncode, 1)
        self.assertIn("didn't remove it", r.stderr)
        self.assertEqual(len([c for c in f.clicks if abs(c[0] - 600) < 5 and c[1] >= 700]), 1, f.clicks)
        self.assertNotIn("paste", f.ops)

    def test_no_compose_root_text_only_restage_warns_and_goes_on(self):
        """M1: root not found, no pages: skip chip removal with a warning, stage the text."""
        f = self.fake(rail=["Ann Lee"], compose="old", no_root=True, history=["hist1.html"])
        r = self.run_stager(f, "--replace", "--only-these-attachments")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning", r.stderr)
        self.assertEqual(f.history_clicked, [])
        self.assertTrue(f.compose.startswith("Hi **Ann**"))
        f.never_sent(self)

    def test_no_compose_root_with_pages_fails(self):
        f = self.fake(rail=["Ann Lee"], compose="old", no_root=True)
        r = self.run_stager(f, "--replace", "--only-these-attachments", "--attach", str(self.page))
        self.assertEqual(r.returncode, 1)
        self.assertIn("couldn't find the compose area", r.stderr)
        self.assertNotIn("paste", f.ops)
        f.never_sent(self)

    def test_root_missing_for_a_few_reads_after_clear_and_paste_still_stages(self):
        """#172: Teams re-renders the compose area after the clear and the paste; the root comes back."""
        f = self.fake(rail=["Ann Lee"], compose="old", old_chips=["old1.html"], root_flicker=4)
        r = self.run_stager(f, "--replace", "--only-these-attachments", "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.chips, ["page.html"])
        self.assertIn('"attachments": 1', r.stdout)
        f.never_sent(self)

    def test_root_gone_for_good_after_paste_says_text_is_in_the_box(self):
        f = self.fake(rail=["Ann Lee"], root_flicker=10_000)
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 1)
        self.assertIn("couldn't find the compose area to check the attachments", r.stderr)
        self.assertIn("already in the compose box", r.stderr)
        f.never_sent(self)

    def test_background_tab_is_brought_to_front_before_the_rail_click(self):
        """A hidden tab ignores rail clicks; the stager activates it before opening the chat."""
        f = self.fake(rail=["Ann Lee"], hidden=True)
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        methods = [m for m, _ in f.calls]
        self.assertLess(methods.index("Target.activateTarget"), methods.index("Input.dispatchMouseEvent"))
        self.assertEqual(f.chips, ["page.html"])
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["tab"], "raised")
        f.never_sent(self)

    def test_visible_tab_is_never_raised(self):
        """The Teams app window reports "visible" behind other apps: no activate, no bringToFront, no focus theft."""
        f = self.fake(rail=["Ann Lee"])
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        methods = [m for m, _ in f.calls]
        self.assertNotIn("Target.activateTarget", methods)
        self.assertNotIn("Page.bringToFront", methods)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((out["focused"], out["tab"]), (False, "visible"))
        self.assertEqual(f.chips, ["page.html"])
        f.never_sent(self)

    def test_focus_flag_raises_only_at_the_end(self):
        for extra, env in ((["--focus"], None), ([], {"WHOSAID_STAGER_FOCUS": "1"})):
            with self.subTest(extra=extra, env=env):
                f = self.fake(rail=["Ann Lee"])
                r = self.run_stager(f, *extra, env_extra=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                methods = [m for m, _ in f.calls]
                self.assertEqual(methods.count("Target.activateTarget"), 1)
                self.assertGreater(methods.index("Target.activateTarget"),
                                   max(i for i, m in enumerate(methods) if m == "Input.dispatchMouseEvent"))
                self.assertIs(json.loads(r.stdout.strip().splitlines()[-1])["focused"], True)
                f.never_sent(self)


    # ---- --edit-sent (#176) ----
    OWN = ["morning, the build is green again", "so I'll file a follow-up to run the migration once per env",
           "thanks, that works"]

    def edit_run(self, f, sent_text, *extra):
        m = self.d / "match.txt"
        m.write_text(sent_text)
        self.md.write_text("so I filed a follow-up to run the migration once per env\n")
        return self.run_stager(f, "--edit-sent", "--match-file", str(m), *extra)

    def test_edit_sent_loads_new_text_into_that_message_only(self):
        f = self.fake(rail=["Ann Lee"], own=self.OWN)
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.editing, 1)
        self.assertEqual(f.edit_text.strip(), "so I filed a follow-up to run the migration once per env")
        self.assertFalse(f.edit_saved)
        self.assertEqual(f.compose, "")  # the compose box is never touched
        self.assertNotIn("paste", f.ops)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((out["sent"], out["saved"], out["edit"]), (False, False, True))
        f.never_sent(self)

    def test_edit_sent_in_the_desktop_app_uses_the_toolbar_edit_button(self):
        """The app has no Edit in the More menu: it is a hover-toolbar button. The toolbar is showing for
        another message when the run starts, and a hidden 4px More button sits on every message."""
        f = self.fake(rail=["Ann Lee"], own=self.OWN, app_toolbar=True)
        f.hovered = 0
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.editing, 1)
        self.assertEqual(f.edit_text.strip(), "so I filed a follow-up to run the migration once per env")
        self.assertFalse(f.edit_saved)
        self.assertFalse([c for c in f.clicks if abs(c[0] - f.hidden_more_xy(1)[0]) < 5], "clicked the hidden button")
        self.assertFalse([c for c in f.clicks if abs(c[0] - f.edit_btn_xy(0)[0]) < 5 and abs(c[1] - f.edit_btn_xy(0)[1]) < 5],
                         "clicked Edit on another message")
        f.never_sent(self)

    def test_edit_sent_matches_a_lightly_edited_send(self):
        f = self.fake(rail=["Ann Lee"], own=self.OWN)
        r = self.edit_run(f, "so I'll file a follow up to run the migration once per env.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.editing, 1)

    def test_edit_sent_no_matching_message(self):
        f = self.fake(rail=["Ann Lee"], own=self.OWN)
        r = self.edit_run(f, "a message that was never sent in this chat at all, nothing like the others")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no message of yours", r.stderr)
        self.assertIsNone(f.editing)

    def test_edit_sent_ambiguous(self):
        f = self.fake(rail=["Ann Lee"], own=[self.OWN[1], "x", self.OWN[1]])
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 1)
        self.assertIn("ambiguous", r.stderr)
        self.assertIsNone(f.editing)

    def test_edit_sent_without_edit_item_stops(self):
        f = self.fake(rail=["Ann Lee"], own=self.OWN, no_edit_item=True)
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 1)
        self.assertIn("no Edit item", r.stderr)

    def test_edit_sent_refuses_to_click_a_save_control(self):
        """The click guard in edit mode covers Done/Save, so a bad coordinate can't save the edit."""
        f = self.fake(rail=["Ann Lee"], own=self.OWN)
        orig = f.evaluate
        f.evaluate = (lambda e: {"x": f.DONE_XY[0], "y": f.DONE_XY[1]} if "op:menu_item" in e else orig(e))
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 1)
        self.assertIn("refusing to click a save control", r.stderr)
        self.assertFalse(f.edit_saved)

    def test_edit_sent_paste_that_shows_late_in_the_edit_box_is_a_success(self):
        """#221 part 3: the in-message editor shows the pasted text only a moment later (the footer compose box
        stays empty). The old check read once, at once, and said "press Esc", which would discard a good edit."""
        f = self.fake(rail=["Ann Lee"], own=self.OWN, edit_lag=3)
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(f.edit_text.strip(), "so I filed a follow-up to run the migration once per env")
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["chars"], len("so I filed a follow-up to run the migration once per env"))
        self.assertEqual(f.compose, "")
        self.assertFalse(f.edit_saved)
        f.never_sent(self)

    def test_edit_sent_paste_still_empty_says_check_the_edit_box(self):
        f = self.fake(rail=["Ann Lee"], own=self.OWN, edit_lag=-1)
        r = self.edit_run(f, self.OWN[1])
        self.assertEqual(r.returncode, 1)
        self.assertIn("check the edit box", r.stderr)
        self.assertIn("Esc cancels", r.stderr)
        self.assertNotIn("press Esc", r.stderr)
        self.assertGreaterEqual(f.ops.count("edit_check"), 2, "decided without polling the edit box")
        self.assertFalse(f.edit_saved)

    def test_edit_sent_usage_errors(self):
        f = self.fake(rail=["Ann Lee"], own=self.OWN)
        r = self.run_stager(f, "--edit-sent")
        self.assertEqual(r.returncode, 2)
        m = self.d / "match.txt"
        m.write_text("x")
        r = self.run_stager(f, "--edit-sent", "--match-file", str(m), "--attach", str(self.page))
        self.assertEqual(r.returncode, 2)
        r = self.run_stager(f, "--match-file", str(m))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(f.calls, [])

    def test_restage_chip_check_ignores_history(self):
        """M2: the file name is already in the chat history and the upload silently does nothing: exit 1."""
        f = self.fake(rail=["Ann Lee"], history=["page.html"], drop_uploads=True)
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 1)
        self.assertIn("never showed up", r.stderr)
        f.never_sent(self)

    def test_attachments_reported_is_the_measured_chip_count(self):
        f = self.fake(rail=["Ann Lee"], old_chips=["old1.html"])
        r = self.run_stager(f, "--attach", str(self.page))  # old chip stays: 2 in the box
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["attachments"], 2)

    def test_hang_hits_the_global_deadline_naming_the_step(self):
        """M3: one op never answers; the run ends with exit 1 and says which step it was in."""
        import time
        f = self.fake(rail=["Ann Lee"])
        orig = f.evaluate

        def slow(e):
            if "op:paste" in e:
                time.sleep(4)
            return orig(e)

        f.evaluate = slow
        r = self.run_stager(f, env_extra={"WHOSAID_STAGER_DEADLINE": "1.5"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("timed out during pasting the draft", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_file_chooser_intercept_is_switched_off_after_a_failed_attach(self):
        f = self.fake(rail=["Ann Lee"], fail_set_files=True)
        r = self.run_stager(f, "--attach", str(self.page))
        self.assertEqual(r.returncode, 1)
        self.assertIn("boom", r.stderr)
        states = [p["enabled"] for m, p in f.calls if m == "Page.setInterceptFileChooserDialog"]
        self.assertEqual(states, [True, False])
        f.never_sent(self)

    def test_fast_rail_poll_does_not_fall_back_to_search_early(self):
        """m4: the rail shows other rows first; the exact row appears a few polls later."""
        f = self.fake(rail=["Zed", "Ann Lee"], search=["Ann Lee"])
        orig = f.evaluate
        seen = {"n": 0}

        def late(e):
            if "op:rail_find" in e:
                seen["n"] += 1
                if seen["n"] < 4:
                    return {"total": 1, "matches": []}
            return orig(e)

        f.evaluate = late
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("search_box", f.ops)
        f.never_sent(self)

    def test_search_box_focus_miss_types_nothing(self):
        f = self.fake(rail=["Zed"], search=["Ann Lee"], focus_miss=True)
        r = self.run_stager(f)
        self.assertEqual(r.returncode, 1)
        self.assertIn("couldn't focus the search box", r.stderr)
        self.assertEqual([p for m, p in f.calls if m == "Input.insertText"], [])
        self.assertNotIn("paste", f.ops)

    def test_to_field_focus_miss_types_nothing(self):
        f = self.fake(people=["Ann Lee"], focus_miss=True)
        r = self.run_stager(f, "--new-chat")
        self.assertEqual(r.returncode, 1)
        self.assertIn("couldn't focus the To field", r.stderr)
        self.assertEqual([p for m, p in f.calls if m == "Input.insertText"], [])

    def test_bad_mention_exits_2_before_any_browser_call(self):
        f = self.fake(rail=["Ann Lee"], compose="precious")
        r = self.run_stager(f, "--replace", "--mention", "Bob\nRay")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(f.calls, [])
        self.assertEqual(f.compose, "precious")


class ToHoldsExactly(unittest.TestCase):
    """#296: the To field an earlier --new-chat run left is reused only when it holds exactly these people."""

    def f(self, chips=(), aria="", count=None):
        names = [n.strip() for n in re.sub(r"^To:\s*", "", aria).split(",") if n.strip()]
        return {"aria": aria, "text": "", "chips": list(chips), "names": names, "count": count}

    def test_exact_person_from_chips_and_label(self):
        self.assertTrue(ds.to_holds_exactly(self.f(["Ann Lee"], "To: Ann Lee"), ["Ann Lee"]))
        self.assertTrue(ds.to_holds_exactly(self.f(["ann  lee"]), ["Ann Lee"]))

    def test_two_people_any_order(self):
        self.assertTrue(ds.to_holds_exactly(self.f(["Bob Ray", "Ann Lee"], "To: Ann Lee, Bob Ray"), ["Ann Lee", "Bob Ray"]))

    def test_a_first_name_draft_matches_the_full_name_it_picked(self):
        self.assertTrue(ds.to_holds_exactly(self.f(["Ann Lee"]), ["Ann"]))
        self.assertFalse(ds.to_holds_exactly(self.f(["Annie Lee"]), ["Ann"]))

    def test_someone_else_extra_or_missing_people_refuse(self):
        self.assertFalse(ds.to_holds_exactly(self.f(["Zed Zee"]), ["Ann Lee"]))
        self.assertFalse(ds.to_holds_exactly(self.f(["Ann Lee", "Zed Zee"]), ["Ann Lee"]))
        self.assertFalse(ds.to_holds_exactly(self.f(["Ann Lee"]), ["Ann Lee", "Bob Ray"]))
        self.assertFalse(ds.to_holds_exactly(self.f(["Ann Lee", "Ann Lee"]), ["Ann Lee", "Bob Ray"]))

    def test_chips_and_label_must_agree(self):
        self.assertFalse(ds.to_holds_exactly(self.f(["Ann Lee"], "To: Zed Zee"), ["Ann Lee"]))
        self.assertFalse(ds.to_holds_exactly(self.f(["Zed Zee"], "To: Ann Lee"), ["Ann Lee"]))

    def test_a_collapsed_count_with_no_names_is_never_enough(self):
        self.assertFalse(ds.to_holds_exactly(self.f(count=1), ["Ann Lee"]))
        self.assertFalse(ds.to_holds_exactly(self.f(["Ann Lee"], count=2), ["Ann Lee"]))
        self.assertFalse(ds.to_holds_exactly(self.f(), ["Ann Lee"]))


class ComposeLenJs(unittest.TestCase):
    """#295: JS_LEN and JS_FINAL, the real JavaScript, run under bun against a stub editor."""

    CASES = ["", "\u2060", "\u200b\u200c\u200d\u2060\ufeff", " \u2060\n\u00a0\u200b ", "\u2060hi", "hi",
             "half-written reply", "a\u2060b", "\u2060 Ann Lee \u200b"]

    def run_js(self, js: str, texts: list[str]) -> list:
        import shutil
        if not shutil.which("bun"):
            if os.environ.get("WHOSAID_REQUIRE_DOM_TEST") == "1":
                self.fail("bun is not installed (WHOSAID_REQUIRE_DOM_TEST=1)")
            print("SKIP ComposeLenJs: bun is not installed", file=sys.stderr)
            self.skipTest("bun is not installed")
        prog = ("const texts=" + json.dumps(texts) + ";const out=[];for(const t of texts){"
                "const ED=()=>({innerText:t,querySelectorAll:()=>[]});out.push((function(){" + js + "})());}"
                "console.log(JSON.stringify(out))")
        r = subprocess.run(["bun", "-e", prog], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_only_invisible_characters_count_as_empty(self):
        got = self.run_js(ds.JS_LEN, ["\u2060", "\u200b", "\u200c", "\u200d", "\ufeff",
                                      "\u200b\u200c\u200d\u2060\ufeff", " \u2060\n\u00a0\u200b "])
        self.assertEqual(got, [0] * 7)

    def test_invisible_plus_real_text_still_counts(self):
        self.assertEqual(self.run_js(ds.JS_LEN, ["\u2060hi", "a\u2060b", "half-written reply"]), [2, 2, 18])

    def test_final_len_counts_the_same_way(self):
        got = self.run_js(ds.JS_FINAL, ["\u2060", "\u2060hi"])
        self.assertEqual([g["len"] for g in got], [0, 2])

    def test_fake_compose_len_mirrors_js_len(self):
        self.assertEqual(self.run_js(ds.JS_LEN, self.CASES), [visible_len(t) for t in self.CASES])


class BuiltInStager(unittest.TestCase):
    def test_builtin_when_unset_override_when_set(self):
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": ""}):
            argv = drafts.stager()
        self.assertEqual(argv[:6], ["uv", "run", "--quiet", "--with", "websockets", "python"])
        self.assertEqual(argv[6], SCRIPT)
        self.assertTrue(Path(argv[6]).exists())
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "my-stager --flag"}):
            self.assertEqual(drafts.stager(), ["my-stager", "--flag"])



class FrontAppTest(unittest.TestCase):
    """front_app_pid / restore_front_app: lsappinfo to read, System Events to restore, never raising."""

    def fake_run(self, front_pids, calls, osa_rc=0):
        pids = iter(front_pids)

        def run(argv, **kw):
            calls.append(argv)
            out = ""
            if argv[:2] == ["lsappinfo", "front"]:
                out = "ASN:0x0-0x1:\n"
            elif argv[:2] == ["lsappinfo", "info"]:
                out = f"    pid = {next(pids)} !cgsConnection\n"
            elif argv[0] == "osascript":
                return subprocess.CompletedProcess(argv, osa_rc, "", "not allowed" if osa_rc else "")
            return subprocess.CompletedProcess(argv, 0, out, "")
        return run

    def test_a_denied_or_ineffective_restore_is_not_reported_as_restored(self):
        """System Events denied (osascript exits 1), or it exits 0 but the browser stays in front: both False,
        so make_visible says "raised" instead of claiming the user's app is back."""
        for pids, rc in (([99], 1), ([99, 99], 0)):
            calls = []
            with patch.dict(os.environ, {"WHOSAID_STAGER_RESTORE_FRONT": "1"}), patch.object(ds.sys, "platform", "darwin"), \
                    patch.object(ds.subprocess, "run", self.fake_run(pids, calls, osa_rc=rc)):
                self.assertFalse(ds.restore_front_app(4242), (pids, rc))
            self.assertEqual(len([c for c in calls if c[0] == "osascript"]), 1)

    def test_reads_the_front_pid(self):
        calls = []
        with patch.dict(os.environ, {"WHOSAID_STAGER_RESTORE_FRONT": "1"}), patch.object(ds.sys, "platform", "darwin"), \
                patch.object(ds.subprocess, "run", self.fake_run([4242], calls)):
            self.assertEqual(ds.front_app_pid(), 4242)

    def test_off_switch_and_other_platforms_read_nothing(self):
        for env, plat in (({"WHOSAID_STAGER_RESTORE_FRONT": "0"}, "darwin"), ({"WHOSAID_STAGER_RESTORE_FRONT": "1"}, "linux")):
            calls = []
            with patch.dict(os.environ, env), patch.object(ds.sys, "platform", plat), \
                    patch.object(ds.subprocess, "run", self.fake_run([1], calls)):
                self.assertIsNone(ds.front_app_pid())
                self.assertFalse(ds.restore_front_app(7))
            self.assertEqual(calls, [])

    def test_restores_only_when_the_front_changed(self):
        for now, want in ((4242, False), (99, True)):
            calls = []
            with patch.dict(os.environ, {"WHOSAID_STAGER_RESTORE_FRONT": "1"}), patch.object(ds.sys, "platform", "darwin"), \
                    patch.object(ds.subprocess, "run", self.fake_run([now, 4242], calls)):  # 2nd read: after restore
                self.assertIs(ds.restore_front_app(4242), want)
            osa = [c for c in calls if c[0] == "osascript"]
            self.assertEqual(len(osa), 1 if want else 0)
            if want:
                self.assertIn("unix id is 4242", osa[0][-1])

    def test_a_failing_lsappinfo_never_raises(self):
        def boom(*a, **k):
            raise OSError("no lsappinfo")
        with patch.dict(os.environ, {"WHOSAID_STAGER_RESTORE_FRONT": "1"}), patch.object(ds.sys, "platform", "darwin"), \
                patch.object(ds.subprocess, "run", boom):
            self.assertIsNone(ds.front_app_pid())


class MakeVisibleTest(unittest.TestCase):
    """make_visible: visible -> untouched; hidden -> activate + restore, re-raise only if it hid again."""

    class C:
        def __init__(self, vis):
            self.vis, self.sent = list(vis), []

        async def ev(self, expr):
            return self.vis.pop(0)

        async def send(self, method, params=None, session=None):
            self.sent.append(method)
            return {}

        async def s(self, method, params=None):
            self.sent.append(method)
            return {}

    def go(self, vis, restored):
        c = self.C(vis)
        with patch.object(ds, "front_app_pid", lambda: 1), patch.object(ds, "restore_front_app", lambda pid: restored):
            return ds.asyncio.run(ds.make_visible(c, "T1")), c.sent

    def test_visible_is_left_alone(self):
        self.assertEqual(self.go(["visible"], True), ("visible", []))

    def test_hidden_is_activated_then_the_front_app_put_back(self):
        state, sent = self.go(["hidden", "visible"], True)
        self.assertEqual(state, "activated")
        self.assertEqual(sent, ["Target.activateTarget", "Page.bringToFront"])

    def test_hidden_again_after_restore_is_raised(self):
        state, sent = self.go(["hidden", "hidden"], True)
        self.assertEqual(state, "raised")
        self.assertEqual(sent.count("Target.activateTarget"), 2)

    def test_nothing_to_restore_stays_raised(self):
        self.assertEqual(self.go(["hidden"], False)[0], "raised")


class TextColor(unittest.TestCase):
    """#283: a draft's palette spans become Teams' canonical palette spans; anything else stays escaped."""

    def test_names_hex_and_rgb_map_to_the_nearest_palette_slot(self):
        self.assertEqual(ds.md_to_html('<span style="color:red">a</span>'),
                         '<p><span style="color:#B6424C">a</span></p>')
        for value, slot in (("#008000", "#2B9B62"), ("#ff0000", "#CD5937"),  # Lab: pure red is nearest the orange slot
                            ("Red", "#B6424C"), ("rgb(30, 83, 163)", "#1E53A3"),
                            ("#c4314b", "#B6424C"), ("#00f", "#1E53A3"), ("Maroon", "#A5397A")):
            with self.subTest(value):
                self.assertIn(f'style="color:{slot}"', ds.md_to_html(f'<span style="color:{value}">a</span>'))
        self.assertIn('style="background-color:#FDD472"',
                      ds.md_to_html("<span style='background-color: #ffeb3b'>a</span>"))
        # plain names map to the slot they read as, per property: a yellow highlight is marigold
        for prop, name, slot in (("background-color", "yellow", "#FDD472"), ("background-color", "red", "#DF9299"),
                                 ("background-color", "purple", "#EBD3E1"), ("color", "purple", "#A5397A"),
                                 ("color", "navy", "#1E53A3"), ("background-color", "light-teal", "#9DD9DB")):
            with self.subTest(f"{prop} {name}"):
                self.assertIn(f'style="{prop}:{slot}"', ds.md_to_html(f'<span style="{prop}:{name}">a</span>'))
        self.assertIn('style="color:#1E53A3;background-color:#C7D4E8"',
                      ds.md_to_html('<span style="color:blue; background-color:blue">a</span>'))

    def test_inner_markdown_still_renders(self):
        self.assertEqual(ds.md_to_html('x <span style="color:green">**b** [l](https://e.com)</span> y'),
                         '<p>x <span style="color:#2B9B62"><b>b</b> <a href="https://e.com">l</a></span> y</p>')

    def test_anything_else_stays_escaped(self):
        for md in ('<span style="font-weight:bold">a</span>', '<span style="color:red" onclick="x">a</span>',
                   '<span class="c" style="color:red">a</span>', '<span style="color:url(x)">a</span>',
                   '<span style="color:red;color:blue">a</span>', '<span style="color:notacolor">a</span>',
                   '<span style="color:black">a</span>', '<span style="color:lilac">a</span>',
                   '<span style="color:red">a', '<span style="color:#808080">a</span>',
                   '<span style="background-color:white">a</span>', '<span style="color:red"><span style="color:blue">a</span></span>',
                   '<div style="color:red">a</div>'):
            with self.subTest(md):
                h = ds.md_to_html(md)
                self.assertNotIn("<span", h)
                self.assertNotIn("<div", h)
                self.assertIn("&lt;", h)

    def test_spans_in_code_stay_literal(self):
        h = ds.md_to_html('`<span style="color:red">a</span>`\n\n```\n<span style="color:red">b</span>\n```')
        self.assertNotIn("<span", h)
        self.assertEqual(h.count("&lt;span"), 2)



class AppOnlyPort(unittest.TestCase):
    """#302: --app-only never falls back to the browser port; every non-app path is reason no_app."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="stager302_port_")
        self.md = str(Path(self.tmp.name, "d.md"))
        Path(self.md).write_text("hi")
        self.fakes: list[FakeTeams] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.tmp.cleanup()

    def fake(self, **kw):
        f = FakeTeams(**kw)
        self.fakes.append(f)
        return f

    def refused(self, a):
        with self.assertRaises(ds.StagerError) as cm:
            ds.resolve_port(a)
        self.assertEqual((cm.exception.code, cm.exception.reason), (1, "no_app"))
        self.assertNotEqual(a.cdp_port, ds.browser_port(), "fell back to the browser port")

    def test_every_non_app_path_refuses(self):
        app = self.fake(browser="Edg/150.0", targets=[{"id": "T1", "title": "Chat | x", "url": ds.TEAMS_URL}])
        chrome = self.fake(browser="Chrome/150.0")
        dead = self.fake(browser="Edg/150.0")
        dead_port = dead.port
        dead.close()
        self.fakes.remove(dead)
        args = ["--chat", "Ann Lee", "--md", self.md, "--app-only"]
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "", "WHOSAID_TEAMS_CDP_PORT": str(app.port)}):
            self.refused(ds.parse_args(args + ["--cdp-port", str(chrome.port)]))  # an explicit port, not the app
            self.refused(ds.parse_args(args + ["--tab", "T99"]))  # a tab the app doesn't list
            a = ds.parse_args(args + ["--tab", "T1"])  # a tab the app lists: the app
            self.assertIs(ds.resolve_port(a), True)
            self.assertEqual(a.cdp_port, app.port)
        for port in (chrome.port, dead_port):  # a foreign program, or nothing, on the app's port
            with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "", "WHOSAID_TEAMS_CDP_PORT": str(port)}):
                self.refused(ds.parse_args(args))
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": str(chrome.port), "WHOSAID_TEAMS_CDP_PORT": str(app.port)}):
            self.refused(ds.parse_args(args))  # WHOSAID_CDP_PORT naming a browser
        for f in self.fakes:
            self.assertEqual(f.calls, [], "a DevTools socket was opened")

    def test_without_app_only_the_fallback_is_unchanged(self):
        chrome = self.fake(browser="Chrome/150.0")
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "", "WHOSAID_BROWSER_CDP_PORT": "",
                                     "WHOSAID_TEAMS_CDP_PORT": str(chrome.port)}):
            a = ds.parse_args(["--chat", "Ann Lee", "--md", self.md])
            self.assertIs(ds.resolve_port(a), False)
            self.assertEqual(a.cdp_port, 9222)


class EndpointOrderQ849(unittest.TestCase):
    """Q849: stage and send go to the Teams app; a down app is started or relaunched (never during a call) before the
    browser, and that fall is never silent; --tab goes to whichever endpoint lists it, an explicit port included."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="stager849_port_")
        self.md = str(Path(self.tmp.name, "d.md"))
        Path(self.md).write_text("hi")
        self.fakes: list[FakeTeams] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.tmp.cleanup()

    def fake(self, **kw):
        f = FakeTeams(**kw)
        self.fakes.append(f)
        return f

    def dead_port(self) -> int:
        f = FakeTeams(browser="Edg/150.0")
        port = f.port
        f.close()
        return port

    def resolve(self, args, env):
        err = io.StringIO()
        with patch.dict(os.environ, {"WHOSAID_CDP_PORT": "", **env}), contextlib.redirect_stderr(err):
            a = ds.parse_args(["--chat", "Ann Lee", "--md", self.md] + args)
            app = ds.resolve_port(a)
        return a, app, err.getvalue()

    def test_explicit_port_without_the_tab_moves_to_the_endpoint_that_lists_it(self):
        app = self.fake(browser="Edg/150.0", targets=[{"id": "A1", "title": "Chat | x", "url": ds.TEAMS_URL}])
        browser = self.fake(browser="Chrome/150.0", targets=[{"id": "B1", "title": "Chat | x", "url": ds.TEAMS_URL}])
        env = {"WHOSAID_TEAMS_CDP_PORT": str(app.port), "WHOSAID_BROWSER_CDP_PORT": str(browser.port)}
        # the peer's case: the read-back names the app's port, the stager typed into a browser tab
        a, is_app, err = self.resolve(["--cdp-port", str(app.port), "--tab", "B1"], env)
        self.assertEqual((a.cdp_port, is_app), (browser.port, False))
        self.assertIn(f"tab B1 is not on DevTools port {app.port}; using port {browser.port}", err)
        a, is_app, _ = self.resolve(["--tab", "B1"], {**env, "WHOSAID_CDP_PORT": str(app.port)})  # env form
        self.assertEqual((a.cdp_port, is_app), (browser.port, False))
        a, is_app, _ = self.resolve(["--cdp-port", str(browser.port), "--tab", "A1"], env)  # and the other way
        self.assertEqual((a.cdp_port, is_app), (app.port, True))
        a, is_app, _ = self.resolve(["--cdp-port", str(browser.port), "--tab", "B1"], env)  # a tab it lists: as given
        self.assertEqual((a.cdp_port, is_app), (browser.port, False))
        a, is_app, _ = self.resolve(["--cdp-port", str(browser.port), "--tab", "Z9"], env)  # nowhere: as given
        self.assertEqual((a.cdp_port, is_app), (browser.port, False))

    def test_a_down_app_is_relaunched_before_the_browser(self):
        port = self.dead_port()
        ran = []

        def run(p, **kw):
            ran.append(p)
            return {"port": p, "up": True, "action": "relaunched"}, 0
        probe = lambda p, timeout=1.0: "Edg/150.0" if ran else None  # noqa: E731  the app answers once relaunched
        with patch.object(teams_launch, "run", run), patch.object(teams_launch, "app_installed", lambda: True, create=True), \
                patch.object(ds, "probe_browser", probe):
            a, is_app, err = self.resolve([], {"WHOSAID_TEAMS_CDP_PORT": str(port), "WHOSAID_TEAMS_RELAUNCH": "1"})
        self.assertEqual(ran, [port])
        self.assertEqual((a.cdp_port, is_app), (port, True))
        self.assertIn(f"port {port} was down: relaunched", err)

    def test_a_refused_relaunch_falls_to_the_browser_and_says_so(self):
        port = self.dead_port()
        ran = []

        def run(p, **kw):  # teams_launch refuses to quit Teams while its mic is busy (a live call)
            ran.append(p)
            return {"port": p, "up": False, "action": "refused"}, 2
        with patch.object(teams_launch, "run", run), patch.object(teams_launch, "app_installed", lambda: True, create=True):
            a, is_app, err = self.resolve([], {"WHOSAID_TEAMS_CDP_PORT": str(port), "WHOSAID_TEAMS_RELAUNCH": "1",
                                               "WHOSAID_BROWSER_CDP_PORT": "9"})
            self.assertEqual(ran, [port])
            self.assertEqual((a.cdp_port, is_app), (9, False))
            self.assertIn("was down: relaunch refused", err)
            self.assertIn(f"no Teams app on DevTools port {port}; using the browser port 9", err)
            with self.assertRaises(ds.StagerError) as cm:  # --app-only still refuses, after the relaunch try
                self.resolve(["--app-only"], {"WHOSAID_TEAMS_CDP_PORT": str(port), "WHOSAID_TEAMS_RELAUNCH": "1"})
            self.assertEqual(cm.exception.reason, "no_app")
            self.assertEqual(ran, [port, port])

    def test_no_relaunch_with_a_tab_the_switch_off_or_no_app(self):
        port = self.dead_port()
        ran = []
        run = lambda p, **kw: ran.append(p) or ({"up": True, "action": "launched"}, 0)  # noqa: E731
        with patch.object(teams_launch, "run", run), patch.object(teams_launch, "app_installed", lambda: True, create=True):
            env = {"WHOSAID_TEAMS_CDP_PORT": str(port), "WHOSAID_BROWSER_CDP_PORT": "9"}
            a, _, _ = self.resolve(["--tab", "B1"], {**env, "WHOSAID_TEAMS_RELAUNCH": "1"})  # --tab picks its tab
            self.assertEqual(a.cdp_port, 9)
            a, _, err = self.resolve([], {**env, "WHOSAID_TEAMS_RELAUNCH": "0"})
            self.assertEqual(a.cdp_port, 9)
            self.assertIn("WHOSAID_TEAMS_RELAUNCH=0", err)
            # a read-only caller (drafts arrived builds its own args) never starts the app
            with patch.dict(os.environ, {**env, "WHOSAID_TEAMS_RELAUNCH": "1"}):
                ds.resolve_port(argparse.Namespace(cdp_port=None, app_port=port, tab=None))
        with patch.object(teams_launch, "run", run), patch.object(teams_launch, "app_installed", lambda: False, create=True):
            a, _, err = self.resolve([], {**env, "WHOSAID_TEAMS_RELAUNCH": "1"})
            self.assertIn("the Teams app is not installed", err)
        self.assertEqual(ran, [])

    def test_relaunch_app_through_the_real_launcher(self):
        """relaunch_app drives teams_launch.run itself (its OS seams faked): a busy mic never quits Teams, a stopped
        Teams is opened with the port, and an app that never answers is reported as not up."""
        calls = []
        seams = {"probe": lambda p: None, "is_running": lambda: True, "app_installed": lambda: True,
                 "watch_call_state": lambda t=10.0: {"mic": True}, "quit_teams": lambda: calls.append("quit"),
                 "open_teams": lambda p: calls.append(("open", p)), "sleep": lambda s: None, "pages": lambda p: []}
        env = {"WHOSAID_TEAMS_RELAUNCH": "1", "WHOSAID_TEAMS_RELAUNCH_WAIT": "0"}
        with patch.multiple(teams_launch, **seams), patch.dict(os.environ, env):
            self.assertEqual(ds.relaunch_app(9333), (False, "relaunch refused"))
            self.assertEqual(calls, [], "quit or opened Teams during a call")
            with patch.object(teams_launch, "watch_call_state", lambda t=10.0: None):  # unreadable: refuse too
                self.assertEqual(ds.relaunch_app(9333), (False, "relaunch refused"))
            self.assertEqual(calls, [])
            answered = []
            with patch.object(teams_launch, "is_running", lambda: False), \
                    patch.object(teams_launch, "probe", lambda p: "Edg/150.0" if answered else None), \
                    patch.object(teams_launch, "open_teams", lambda p: calls.append(("open", p)) or answered.append(1)):
                self.assertEqual(ds.relaunch_app(9333), (True, "launched"))
            self.assertEqual(calls, [("open", 9333)])
            with patch.object(teams_launch, "is_running", lambda: False):  # opened, never answers
                up, what = ds.relaunch_app(9333)
            self.assertFalse(up)
            self.assertIn("did not answer on DevTools port 9333", what)

    def test_tab_problem_says_absent_or_not_a_teams_page(self):
        targets = [{"targetId": "T1", "type": "page", "url": ds.TEAMS_URL},
                   {"targetId": "T2", "type": "page", "url": "https://teams.live.com/v2/"},
                   {"targetId": "T3", "type": "iframe", "url": ds.TEAMS_URL}]
        self.assertEqual(ds.tab_problem(targets, "T1", 9222)[0]["targetId"], "T1")
        self.assertEqual(ds.tab_problem(targets, "T9", 9333)[1], "no tab T9 on DevTools port 9333")
        self.assertEqual(ds.tab_problem(targets, "T2", 9222)[1],
                         "tab T2 on DevTools port 9222 is not a Teams page (page, teams.live.com)")
        self.assertIn("(iframe, teams.cloud.microsoft)", ds.tab_problem(targets, "T3", 9222)[1])


class StageFile302(unittest.TestCase):
    """#302 end to end: the real `drafts stage-file`, the real stager, fake CDP. The stager's browser fallback
    (closed in tests, no_real_teams) is swapped for a fake by a wrapper around resolve_port."""

    HUMAN = "a reply I am typing by hand"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="stager302_file_")
        self.d = Path(self.tmp.name)
        self.lib = str(Path(SCRIPT).parent)
        self.log = self.d / "stage.log"
        self.fakes: list[FakeTeams] = []
        self.n = 0

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.tmp.cleanup()

    def fake(self, **kw):
        f = FakeTeams(**kw)
        self.fakes.append(f)
        return f

    def stage_json(self, body, mentions=(), attachments=(), with_hash=True, **over) -> Path:
        self.n += 1
        md = self.d / f"body{self.n}.md"
        md.write_text(body, encoding="utf-8")
        rec = {"id": "ob-302", "destination": "Ann Lee", "threadId": "19:7c0de5a1b2c3d4e5@thread.v2",
               "body_file": str(md), "attachments": list(attachments), "mentions": list(mentions)}
        if with_hash:
            rec["bodyHash"] = __import__("hashlib").sha256(md.read_bytes()).hexdigest()
        rec.update(over)
        f = self.d / f"stage{self.n}.json"
        f.write_text(json.dumps(rec))
        return f

    def stage_file(self, *argv, app=None, app_port=None, browser=None, cdp=None):
        """`drafts stage-file` with: app = the Teams app fake (WHOSAID_TEAMS_CDP_PORT), browser = the fake the
        9222 fallback goes to, cdp = an explicit WHOSAID_CDP_PORT fake."""
        wrapper = self.d / "stager-wrapper.py"
        bp = browser.port if browser else 1
        wrapper.write_text("import sys\n"
                           f"sys.path.insert(0, {self.lib!r})\n"
                           "import drafts_stager as d\n"
                           "o = d.resolve_port\n"
                           "def w(a):\n"
                           "    r = o(a)\n"
                           f"    if a.cdp_port == {no_real_teams.CLOSED_PORT}: a.cdp_port = {bp}\n"
                           "    return r\n"
                           "d.resolve_port = w\n"
                           "sys.exit(d.main(sys.argv[1:]))\n")
        env = {k: v for k, v in os.environ.items() if k not in ("TEAMS_OUTBOX_LOCK", "WHOSAID_CDP_PORT")}
        env.update({"WHOSAID_DRAFTS_DIR": str(self.d / "drafts"), "WHOSAID_DRAFTS_NO_HISTORY": "1",
                    "WHOSAID_TEAMS_CACHE": "off", "WHOSAID_WORKSPACE": "", "WHOSAID_STAGER_TIME_SCALE": "0.01",
                    "WHOSAID_STAGER_LOG": str(self.log), "WHOSAID_DRAFTS_STAGER": f"{sys.executable} {wrapper}",
                    "WHOSAID_TEAMS_CDP_PORT": str(app.port if app else (app_port or 1))})
        if cdp is not None:
            env["WHOSAID_CDP_PORT"] = str(cdp.port)
        p = subprocess.run([sys.executable, str(Path(self.lib) / "drafts.py"), "stage-file", *map(str, argv)],
                           capture_output=True, text=True, env=env, timeout=90)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(p.returncode, out["exit"], (p.stderr, out))
        return p, out

    def test_app_only_with_no_app_touches_nothing(self):
        br = self.fake(rail=["Ann Lee"])
        chrome = self.fake(rail=["Ann Lee"], browser="Chrome/150.0")
        sf = self.stage_json("see the **two** records\n")
        for how in ("dead app port", "foreign app port", "explicit browser port"):
            with self.subTest(how):
                kw = {"dead app port": {"app_port": 1}, "foreign app port": {"app": chrome},
                      "explicit browser port": {"cdp": chrome}}[how]
                p, out = self.stage_file(sf, "--app-only", browser=br, **kw)
                self.assertEqual((out["exit"], out["staged"], out.get("reason")), (1, False, "no_app"), out)
                self.assertNotIn('"reason"', out["error"])  # the marker line is not in the prose
                self.assertEqual((br.calls, chrome.calls), ([], []), "a browser page was touched")
        p, out = self.stage_file(sf, browser=br, app_port=1)  # control: without --app-only it falls back and stages
        self.assertEqual((out["exit"], out["staged"], out["surface"], out["target"]), (0, True, "browser", "T1"), out)
        self.assertTrue(br.calls)

    def test_app_mode_names_surface_app_and_the_chat_window(self):
        app = self.fake(rail=["Ann Lee"], browser="Edg/150.0", targets=[
            {"id": "T0", "title": "Microsoft Teams", "url": "https://teams.microsoft.com/v2/"},
            {"id": "T1", "title": "Chat | Microsoft Teams", "url": "https://teams.microsoft.com/v2/"}])
        br = self.fake(rail=["Ann Lee"])
        p, out = self.stage_file(self.stage_json("see the **two** records\n"), "--app-only", app=app, browser=br)
        self.assertEqual((out["exit"], out["staged"], out["surface"], out["target"]), (0, True, "app", "T1"), out)
        self.assertEqual(json.loads(out["stager"])["target"], "T1")
        self.assertEqual(br.calls, [])
        app.never_sent(self)

    def test_a_full_box_is_box_not_empty(self):
        br = self.fake(rail=["Ann Lee"], compose=self.HUMAN)
        p, out = self.stage_file(self.stage_json("see the **two** records\n"), browser=br)
        self.assertEqual((out["exit"], out["staged"], out.get("reason")), (1, False, "box_not_empty"), out)
        self.assertIn("compose box already holds", out["error"])
        self.assertEqual(br.compose, self.HUMAN)
        br.never_sent(self)

    def test_replace_if_box_clears_our_earlier_stage(self):
        br = self.fake(rail=["Ann Lee"], mention_dir=["Ann Lee"])
        prev = self.stage_json("see [the doc](https://example.com/d) for the **two** records\n",
                               mentions=["Ann Lee"])
        p, out = self.stage_file(prev, browser=br)
        self.assertEqual((out["exit"], out["staged"]), (0, True), (p.stderr, out))
        self.assertIn("the doc", br.compose)
        new = self.stage_json("see the doc for the **three** records\n", mentions=["Ann Lee"])
        p, out = self.stage_file(new, "--replace-if-box", prev, browser=br)
        self.assertEqual((out["exit"], out["staged"], out["surface"], out["target"]), (0, True, "browser", "T1"),
                         (p.stderr, out))
        self.assertIn("three", br.compose)
        self.assertNotIn("two", br.compose)
        self.assertIn("compose_state", br.ops)
        self.assertLess(br.ops.index("compose_state"), br.ops.index("editor_select"))  # read, then cleared
        br.never_sent(self)

    def test_replace_if_box_on_an_empty_box_just_stages(self):
        br = self.fake(rail=["Ann Lee"])
        prev = self.stage_json("the old text\n")
        p, out = self.stage_file(self.stage_json("the new text\n"), "--replace-if-box", prev, browser=br)
        self.assertEqual((out["exit"], out["staged"]), (0, True), (p.stderr, out))
        self.assertNotIn("compose_state", br.ops)

    def not_ours(self, *extra, compose=HUMAN, old_chips=()):
        """--replace-if-box over a box that is not the earlier stage: refused, and the box is left as it was."""
        prev = self.stage_json("see the **two** records\n")
        new = self.stage_json("see the **three** records\n")
        br = self.fake(rail=["Ann Lee"], compose=compose, old_chips=old_chips)
        self.log.unlink(missing_ok=True)
        p, out = self.stage_file(new, "--replace-if-box", prev, *extra, browser=br)
        self.assertEqual((out["exit"], out["staged"], out.get("reason")), (1, False, "box_not_ours"), out)
        self.assertEqual((br.compose, br.chips), (compose, list(old_chips)))
        self.assertNotIn("editor_select", br.ops)
        self.assertNotIn("paste", br.ops)
        self.assertNotIn("root_chip_removers", br.ops)
        self.assertFalse([q for m, q in br.calls if m == "Input.dispatchKeyEvent"], "a key was pressed")
        for where, text in (("stdout", p.stdout), ("stderr", p.stderr),
                            ("log", self.log.read_text() if self.log.exists() else "")):
            self.assertNotIn("typing by hand", text, f"the box text leaked into {where}")
        self.assertIn("nothing cleared", out["error"])
        br.never_sent(self)

    def test_replace_if_box_leaves_other_text_alone(self):
        self.not_ours()

    def test_replace_given_with_replace_if_box_stays_conditional(self):
        # --replace does not make --replace-if-box unconditional: PREV's compare still decides
        self.not_ours("--replace")

    def test_replace_if_box_leaves_attachments_in_a_box_without_text_alone(self):
        # no text but someone's attachment chips: still compared (the implied --only-these-attachments
        # would otherwise remove them unchecked)
        self.not_ours(compose="", old_chips=["old-notes.html"])

    def test_replace_if_box_needs_prev_hash(self):
        br = self.fake(rail=["Ann Lee"])
        new = self.stage_json("see the **three** records\n")
        for name, prev in (("no bodyHash", self.stage_json("old\n", with_hash=False)),
                           ("changed body", self.stage_json("old\n", bodyHash="c" * 64))):
            with self.subTest(name):
                p, out = self.stage_file(new, "--replace-if-box", prev, browser=br)
                self.assertEqual((out["exit"], out["staged"]), (2, False), out)
                self.assertIn("bodyHash", out["error"])
        self.assertEqual(br.calls, [])



class FinalNewlineCompareTest(unittest.TestCase):
    """kit #870: a draft staged before the fix held a final newline; `drafts send` and --replace-if-box compare the
    box with compose_want, which must see it as the same message as the trimmed text the stager now pastes."""

    def test_compose_want_ignores_a_final_newline(self):
        md = "Hi **Ann**, see [the doc](https://example.com/d).\n\n- one\n- two"
        self.assertEqual(ds.compose_want(md + "\n", ["Ann Lee"]), ds.compose_want(md, ["Ann Lee"]))

    def test_unclosed_fence_with_a_final_newline(self):
        self.assertEqual(ds.compose_want("Hi\n\n```\ncode\n", [])["code"], ["code"])


if __name__ == "__main__":
    unittest.main()
