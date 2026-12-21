#!/usr/bin/env python3
"""The real stager, --edit-sent, against a fixture DOM (#209). No real Teams, no browser.

test/fixtures/stager-edit-dom/chat.html is a hand-written stand-in for a Teams chat; bridge.mjs runs it
in jsdom (under bun) and this file serves CDP in front of it, so the stager's own JavaScript (message
lookup, the hover toolbar's Edit, the edit box, the paste) runs against a DOM, not against op stubs.

Run: uv run --quiet --with websockets python test/stager_dom_test.py
Needs bun; jsdom is installed once into ~/.cache/whosaid-test-jsdom (WHOSAID_TEST_JSDOM_DIR). Without
them every case is skipped, loudly (WHOSAID_REQUIRE_DOM_TEST=1 turns the skip into a failure).
"""

import http.server
import json
import os
import re
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # Q849: no test may start or quit the real Teams app
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "test" / "fixtures" / "stager-edit-dom"
SCRIPT = str(ROOT / "lib" / "drafts_stager.py")
JSDOM_DIR = Path(os.environ.get("WHOSAID_TEST_JSDOM_DIR") or Path.home() / ".cache" / "whosaid-test-jsdom")
os.environ["WHOSAID_TEAMS_CDP_PORT"] = "9"  # never the real Teams app port
os.environ["WHOSAID_STAGER_NOTIFY"] = "0"  # no macOS notification per test run (#221)


def jsdom_ready() -> str | None:
    """None when bun and jsdom are usable, else why not."""
    if not shutil.which("bun"):
        return "bun is not installed"
    if not (JSDOM_DIR / "node_modules" / "jsdom").is_dir():
        JSDOM_DIR.mkdir(parents=True, exist_ok=True)
        (JSDOM_DIR / "package.json").write_text('{"private":true,"dependencies":{"jsdom":"^26.0.0"}}\n')
        r = subprocess.run(["bun", "install"], cwd=JSDOM_DIR, capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            return f"bun install jsdom failed: {(r.stderr or r.stdout)[-300:]}"
    return None


WHY_NOT = jsdom_ready()
if WHY_NOT:
    print(f"SKIP stager_dom_test: {WHY_NOT}", file=sys.stderr)


class DomTeams:
    """CDP in front of the jsdom bridge: Runtime.evaluate, mouse and keys go to the DOM."""

    def __init__(self, later=False, mode=None, page="chat.html"):
        from websockets.sync.server import serve
        env = {**os.environ, "NODE_PATH": str(JSDOM_DIR / "node_modules")}
        self.p = subprocess.Popen(["bun", str(FIX / "bridge.mjs"), str(FIX / page)] + ([mode] if mode else ["later"] if later else []),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
        self.lock = threading.Lock()
        self.calls: list[tuple[str, dict]] = []
        self.srv = serve(self.handler, "127.0.0.1", 0)
        ws_port = self.srv.socket.getsockname()[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"webSocketDebuggerUrl": f"ws://127.0.0.1:{ws_port}/devtools/browser/x"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def ask(self, q: dict) -> dict:
        with self.lock:
            self.p.stdin.write(json.dumps(q) + "\n")
            self.p.stdin.flush()
            return json.loads(self.p.stdout.readline())

    def state(self) -> dict:
        return self.ask({"state": True})["value"]

    def handler(self, ws):
        try:
            self.serve_conn(ws)
        except Exception as e:  # noqa: BLE001 - the stager hanging up is the normal end
            if "ConnectionClosed" not in type(e).__name__:
                raise

    def serve_conn(self, ws):
        for raw in ws:
            msg = json.loads(raw)
            method, params = msg["method"], msg.get("params", {})
            self.calls.append((method, params))
            result: dict = {}
            if method == "Target.getTargets":
                result = {"targetInfos": [{"targetId": "T1", "type": "page", "title": "Microsoft Teams",
                                           "url": "https://teams.cloud.microsoft/v2/"}]}
            elif method == "Target.attachToTarget":
                result = {"sessionId": "S1"}
            elif method == "Runtime.evaluate":
                r = self.ask({"eval": params["expression"]})
                if "error" in r:
                    result = {"exceptionDetails": {"text": r["error"]}}
                else:
                    result = {"result": {"type": "object", "value": r["value"]}}
            elif method == "Input.dispatchMouseEvent":
                self.ask({"mouse": params})
            elif method == "Input.dispatchKeyEvent":
                self.ask({"key": params})
            elif method == "Input.insertText":
                self.ask({"insert": params["text"]})
            ws.send(json.dumps({"id": msg["id"], "result": result}))

    def close(self):
        self.srv.shutdown()
        self.http.shutdown()
        self.p.stdin.close()
        self.p.wait(timeout=10)


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class EditSentAgainstFixtureDom(unittest.TestCase):
    SENT = "can you add the two DNS records for the staging hosts?"
    NEW = "can you add the two DNS records for the staging hosts? the list is in [the runbook](https://example.com/rb)"

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="stager-dom-")
        d = Path(self.tmp.name)
        self.md, self.match, self.lockd = d / "draft.md", d / "match.txt", d / "lock"
        self.md.write_text(self.NEW + "\n")
        self.match.write_text(self.SENT)
        self.lockd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_stager(self, f, *extra):
        env = {**os.environ, "WHOSAID_STAGER_TIME_SCALE": "0.02", "TEAMS_OUTBOX_LOCK": str(self.lockd)}
        return subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", str(self.md), "--cdp-port",
                               str(f.port), "--edit-sent", "--match-file", str(self.match), *extra],
                              capture_output=True, text=True, env=env, timeout=60)

    def never_saved(self, f, st):
        self.assertFalse(st["saved"], "the edit was saved")
        self.assertFalse(st["sent"], "something was sent")
        keys = [p for m, p in f.calls if m == "Input.dispatchKeyEvent"]
        self.assertFalse([k for k in keys if str(k.get("key", "")).lower() in ("enter", "return")], keys)

    def test_edit_opens_on_that_message_and_holds_the_new_text_with_its_link(self):
        f = DomTeams()
        try:
            r = self.run_stager(f)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((out["edit"], out["saved"], out["sent"], out["links"]), (True, False, False, 1))
        self.assertEqual(st["title"], "Chat | Ann Lee | Microsoft Teams")
        self.assertEqual(st["editing"], 2, "Edit opened on the matching message, not its neighbour")
        self.assertEqual(len(st["edit_html"]), 1)
        self.assertIn('href="https://example.com/rb"', st["edit_html"][0])
        self.assertNotIn("staging hosts?can you", st["edit_html"][0], "the old text was cleared first")
        self.assertEqual(st["compose"], "", "the compose box is never touched")
        self.assertFalse([c for c in st["clicks"] if c[0] == 972], "clicked the hidden 4px More button")
        self.never_saved(f, st)

    def test_a_colored_edit_holds_the_palette_span(self):
        # #283: the correction carries a color; the edit box holds Teams' canonical palette span
        self.md.write_text('can you add the two DNS records for the <span style="color:red">staging hosts</span>?\n')
        f = DomTeams()
        try:
            r = self.run_stager(f)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('<span style="color:#B6424C">staging hosts</span>', st["edit_html"][0])
        self.never_saved(f, st)

    def test_a_color_the_edit_box_drops_stops_it(self):
        self.md.write_text('can you add the two DNS records for the <span style="color:red">staging hosts</span>?\n')
        f = DomTeams()
        try:
            self.assertTrue(f.ask({"eval": "(()=>{document.addEventListener('paste',()=>setTimeout(()=>"
                                           "document.querySelectorAll('[data-tid=ckeditor] span[style]').forEach("
                                           "s=>s.replaceWith(...s.childNodes)),0),true);return true})()"})["value"])
            r = self.run_stager(f)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Teams changed the draft's text color: staged 1 colored run(s), the edit box holds 0", r.stderr)
        self.assertIn("Esc cancels the edit", r.stderr)
        self.assertNotIn("staging hosts", r.stderr)
        self.never_saved(f, st)

    def test_a_paste_the_edit_box_shows_late_is_a_success(self):
        """#221 part 3: the in-message edit box (under chat-pane-item) shows the paste 300 ms later and the
        footer compose box stays empty. The old check read once, at once: "paste left the edit box empty;
        press Esc", for an edit that was right."""
        f = DomTeams(mode="pastelag=1")
        try:
            r = self.run_stager(f)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual((out["edit"], out["saved"], out["links"]), (True, False, 1))
        self.assertGreater(out["chars"], 0)
        self.assertIn('href="https://example.com/rb"', st["edit_html"][0])
        self.assertEqual(st["compose"], "", "the compose box is never touched")
        self.never_saved(f, st)

    def test_a_reply_after_the_message_stops_it_unless_allow_newer(self):
        f = DomTeams(later=True)
        try:
            r = self.run_stager(f)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 1)
        self.assertIn("1 newer message(s) from others", r.stderr)
        self.assertIsNone(st["editing"])
        f = DomTeams(later=True)
        try:
            r = self.run_stager(f, "--allow-newer")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(st["editing"], 2)
        self.never_saved(f, st)

    def test_no_matching_own_message(self):
        self.match.write_text("sure, on it")  # someone else's words: never ours to edit
        f = DomTeams(later=True)
        try:
            r = self.run_stager(f, "--allow-newer")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no message of yours", r.stderr)
        self.assertIsNone(st["editing"])
        self.never_saved(f, st)


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class MentionAgainstFixtureDom(unittest.TestCase):
    """A mention whose last name is one letter: the picker finds nobody for "@Ana B", so the stager
    asks for "@Ana" and picks the suggestion named "Ana B" exactly; a failed mention leaves no text."""

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="stager-dom-")
        d = Path(self.tmp.name)
        self.md, self.lockd = d / "draft.md", d / "lock"
        self.md.write_text("the staging hosts are in [the runbook](https://example.com/rb)\n")
        self.lockd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_stager(self, f, *extra):
        env = {**os.environ, "WHOSAID_STAGER_TIME_SCALE": "0.02", "TEAMS_OUTBOX_LOCK": str(self.lockd)}
        return subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", str(self.md), "--cdp-port",
                               str(f.port), *extra], capture_output=True, text=True, env=env, timeout=90)

    def test_name_ending_in_l_stages(self):
        # 76 is the letter L as a Windows key code, and only the keypad Enter as a mac native one
        f = DomTeams()
        try:
            r = self.run_stager(f, "--mention", "Ana Bell")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((st.get("mentions"), st["sent"]), (["Ana Bell"], False))
        keys = [q for m, q in f.calls if m == "Input.dispatchKeyEvent"]
        self.assertFalse([k for k in keys if k.get("key") in ("Enter", "\n", "\r")])

    def test_one_letter_last_name_is_found_by_first_name_and_picked_exactly(self):
        f = DomTeams()
        try:
            r = self.run_stager(f, "--mention", "Ana B")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(st.get("mentions"), ["Ana B"], "picked Ana B, not Ana Bell")
        self.assertIn('itemtype="http://schema.skype.com/Mention">Ana B</span>', st["compose"])
        self.assertNotIn("@", st["compose"].split("</span>")[-1], "no leftover @ text")
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

    def test_a_failed_mention_leaves_no_typed_text(self):
        f = DomTeams()
        try:
            r = self.run_stager(f, "--mention", "Cy D")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 1)
        self.assertIn("no mention suggestion for Cy D", r.stderr)
        self.assertEqual(st["compose"], "", "the typed @Cy D / @Cy was taken back")
        self.assertFalse(st["list"])
        self.assertFalse(st["sent"])


    def stage(self, mode, name):
        f = DomTeams(mode=mode)
        try:
            r = self.run_stager(f, "--mention", name)
            st = f.state()
        finally:
            f.close()
        return r, st

    def test_a_person_listed_by_first_name_only_after_another_mention(self):
        """#310: the list has nobody for "@Dee Fourth" and a re-keyed letter is lost; "@Dee" lists two Dees. The
        right one is picked and the space after the mention before it stays."""
        f = DomTeams(mode="firstonly=1")
        try:
            r = self.run_stager(f, "--mention", "Ana B", "--mention", "Dee Fourth")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(st.get("lost_key"), "the fixture never dropped the letter")
        self.assertEqual(st.get("mentions"), ["Ana B", "Dee Fourth"])
        text = re.sub(r"<[^>]+>", "", st["compose"]).replace("\u2060", "")
        self.assertTrue(text.startswith("AnaB DeeFourth the staging hosts"), text)
        self.assertFalse(st["sent"])

    def test_a_stale_option_outside_the_list_is_never_clicked(self):
        """#277: a listbox option left outside the @ list by an earlier pick (data-agent-pick), and the only
        option named "Cy D" on the page. The live list never lists Cy D, so nothing may be clicked."""
        r, st = self.stage("stale=1", "Cy D")
        self.assertEqual(st["stale_clicks"], 0, "clicked the stale option outside the @ list")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("no mention suggestion for Cy D", r.stderr)
        self.assertEqual(st["compose"], "", "the typed @Cy D / @Cy was taken back")
        self.assertFalse(st["sent"])

    def test_the_pick_stays_in_the_live_list_next_to_a_stale_option_of_that_name(self):
        """#277 control: a stale "Ana B" outside the list; the stager still picks Ana B from the live list."""
        r, st = self.stage("stale=1", "Ana B")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(st["stale_clicks"], 0, "clicked the stale option outside the @ list")
        self.assertEqual(st.get("mentions"), ["Ana B"])
        self.assertIn('itemtype="http://schema.skype.com/Mention">Ana B</span>', st["compose"])
        self.assertFalse(st["sent"])

    def test_an_option_whose_centre_is_covered_is_not_clicked(self):
        """#277: something else sits over the option's centre, so a click there would never reach it."""
        r, st = self.stage("cover=1", "Ana B")
        self.assertEqual(st["cover_clicks"], 0, "clicked what covers the option")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("covered", r.stderr)
        self.assertIsNone(st.get("mentions"))
        self.assertEqual(st["compose"], "", "the typed @Ana was taken back")
        self.assertFalse(st["sent"])


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class OpenChatAgainstFixtureDom(unittest.TestCase):
    """Staging by thread id: the result names the chat it typed into, and a window title naming another
    chat stops it before the compose box is touched (an id read elsewhere in the page once passed)."""

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="stager-dom-")
        d = Path(self.tmp.name)
        self.md, self.lockd = d / "draft.md", d / "lock"
        self.md.write_text("the staging hosts are in [the runbook](https://example.com/rb)\n")
        self.lockd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_stager(self, f, *extra, chat="Ann Lee", tid="19:ann@thread.v2"):
        env = {**os.environ, "WHOSAID_STAGER_TIME_SCALE": "0.02", "TEAMS_OUTBOX_LOCK": str(self.lockd)}
        return subprocess.run([sys.executable, SCRIPT, "--chat", chat] + (["--thread-id", tid] if tid else [])
                              + ["--md", str(self.md), "--cdp-port", str(f.port), *extra],
                              capture_output=True, text=True, env=env, timeout=90)

    def test_the_result_names_the_chat_it_typed_into_when_the_title_lags_the_id(self):
        f = DomTeams(mode="lag=1")
        try:
            r = self.run_stager(f)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["chat"], "Chat | Ann Lee | Microsoft Teams", "reported a title from before the chat opened")
        self.assertEqual(out["thread_id"], "19:ann@thread.v2")
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

    def test_an_id_outside_the_compose_box_with_another_chats_title_stops_before_typing(self):
        f = DomTeams(mode="stray=1")
        try:
            r = self.run_stager(f, "--replace")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Bo Chen", r.stderr)
        self.assertIn("not Ann Lee", r.stderr)
        self.assertEqual(st["compose"], "<p>the text staged for Bo</p>", "another chat's staged text was replaced")
        self.assertFalse(st["sent"])


    def test_desktop_rail_row_found_by_the_thread_id_at_the_end_of_its_tree_value(self):
        # #219: the desktop app's tree value is "<folder path>|<thread id>"; an exact compare never hit
        f = DomTeams(mode="onegql=1")
        try:
            r = self.run_stager(f, chat="Ann Lee", tid="19:ann@thread.v2")
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["chat"], "Chat | Ann Lee | Microsoft Teams")
        self.assertEqual(out["thread_id"], "19:ann@thread.v2")
        self.assertFalse(st["new_message"])
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

    def test_desktop_group_opens_through_the_to_picker_without_an_id(self):
        # Q896: a group draft goes through New message; Teams shows the chat these people already have
        f = DomTeams(mode="onegql=1")
        try:
            r = self.run_stager(f, chat="Bo Chen, Ann Lee", tid=None)
            st = f.state()
        finally:
            f.close()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(st["new_message"])
        self.assertEqual(st["to"], ["Bo Chen", "Ann Lee"])
        self.assertIs(out.get("existing_chat"), True)
        self.assertEqual(out["thread_id"], "19:grp@thread.v2")
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class ToFieldAgainstFixtureDom(unittest.TestCase):
    """#263: the To field as the desktop app renders it. Picks are bare people-picker-selected-user-<email> spans,
    and from the 4th pick on the label collapses to "Selected N users"; the stager stopped there with "the To field
    doesn't show <name>" while every person was picked."""
    FOUR = "Ann Lee, Bo Chen, Cy Dee and Dee Dee"

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="stager-dom-")
        d = Path(self.tmp.name)
        self.md, self.lockd, self.log = d / "draft.md", d / "lock", d / "stager.log"
        self.md.write_text("the staging hosts are in [the runbook](https://example.com/rb)\n")
        self.lockd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def stage(self, mode, chat, *extra):
        f = DomTeams(mode=mode)
        env = {**os.environ, "WHOSAID_STAGER_TIME_SCALE": "0.02", "TEAMS_OUTBOX_LOCK": str(self.lockd),
               "WHOSAID_STAGER_LOG": str(self.log)}
        try:
            r = subprocess.run([sys.executable, SCRIPT, "--chat", chat, "--md", str(self.md), "--cdp-port",
                                str(f.port), *extra], capture_output=True, text=True, env=env, timeout=120)
            st = f.state()
        finally:
            f.close()
        return r, st

    def test_four_people_stage_although_the_label_collapses_to_selected_4_users(self):
        for mode in ("realto=1", "realto=count"):
            r, st = self.stage(mode, self.FOUR)
            self.assertEqual(r.returncode, 0, (mode, r.stderr))
            self.assertEqual(st["to"], ["Ann Lee", "Bo Chen", "Cy Dee", "Dee Dee"])
            self.assertIn('href="https://example.com/rb"', st["compose"])
            self.assertFalse(st["sent"])

    def test_two_people_are_read_from_the_selected_user_spans(self):
        r, st = self.stage("realto=1", "Ann Lee, Cy Dee")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(st["to"], ["Ann Lee", "Cy Dee"])

    def test_a_to_field_left_from_an_earlier_run_stops_before_any_pick(self):
        r, st = self.stage("realto=1&leftover=1", self.FOUR)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("already holds", r.stderr)
        self.assertIn("Bo Chen", r.stderr)
        self.assertEqual(st["to"], ["Bo Chen"], "picked people into a To field it didn't start")
        self.assertEqual(st["compose"], "")
        self.assertFalse(st["sent"])

    def test_the_stager_logs_its_steps_and_the_raw_to_field_reads(self):
        r, _ = self.stage("realto=1&leftover=1", self.FOUR)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertTrue(self.log.exists(), "no stager log written")
        log = self.log.read_text()
        self.assertIn("step opening the chat with New message", log)
        self.assertIn("Bo Chen", log, "the raw To-field read is not logged")
        self.assertIn("already holds", log, "the error is not in the log")
        self.assertIn(str(self.log), r.stderr, "the error doesn't point at the log")
        r, _ = self.stage("realto=1", self.FOUR)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.log.read_text()
        self.assertIn("Selected 4 users", log, "the To-field reads are not logged")
        self.assertIn('"sent": false', log, "the result line is not logged")


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class SeeMoreAgainstFixtureDom(unittest.TestCase):
    """#223/Q896: a chat Teams keeps under a collapsed "See more" in the rail. A draft to its members goes through
    New message and the To picker, which shows that chat; a one-name stage still finds a row under See more."""

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="stager-dom-")
        d = Path(self.tmp.name)
        self.md, self.lockd = d / "draft.md", d / "lock"
        self.md.write_text("the staging hosts are in [the runbook](https://example.com/rb)\n")
        self.lockd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def stage(self, mode, chat, *extra):
        f = DomTeams(mode=mode)
        env = {**os.environ, "WHOSAID_STAGER_TIME_SCALE": "0.02", "TEAMS_OUTBOX_LOCK": str(self.lockd)}
        try:
            r = subprocess.run([sys.executable, SCRIPT, "--chat", chat, "--md", str(self.md), "--cdp-port",
                                str(f.port), *extra], capture_output=True, text=True, env=env, timeout=120)
            st = f.state()
        finally:
            f.close()
        return r, st

    def test_group_under_a_collapsed_see_more_is_found_by_the_to_picker_without_touching_the_rail(self):
        for mode in ("seemore=1", "seemore=nested"):
            for extra in ((), ("--new-chat",)):
                r, st = self.stage(mode, "Ann Lee, Bo Chen", *extra)
                self.assertEqual(r.returncode, 0, (mode, extra, r.stderr))
                self.assertTrue(st["new_message"])
                self.assertEqual(st["to"], ["Ann Lee", "Bo Chen"])
                self.assertIsNone(st.get("more_clicks"), "a group draft never pages the rail")
                self.assertIs(json.loads(r.stdout.strip().splitlines()[-1]).get("existing_chat"), True)
                self.assertIn('href="https://example.com/rb"', st["compose"])
                self.assertFalse(st["sent"])


    def test_plain_stage_finds_a_row_under_a_collapsed_see_more(self):
        r, st = self.stage("seemore=1", "Cy Dee")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(st["title"], "Chat | Cy Dee | Microsoft Teams")
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

    def test_plain_stage_by_thread_id_under_a_nested_see_more_is_not_ambiguous(self):
        # the See more row has no tree value of its own: it must not borrow its first child's id
        r, st = self.stage("seemore=nested", "Cy Dee", "--thread-id", "19:cy@thread.v2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(st["title"], "Chat | Cy Dee | Microsoft Teams")
        self.assertFalse(st["new_message"])
        self.assertFalse(st["sent"])

    def test_a_pinned_chat_shown_twice_in_the_rail_is_one_chat(self):
        for extra in ((), ("--thread-id", "19:ann@thread.v2")):
            r, st = self.stage("pinned=1", "Ann Lee", *extra)
            self.assertEqual(r.returncode, 0, (extra, r.stderr))
            self.assertEqual(st["title"], "Chat | Ann Lee | Microsoft Teams")
            self.assertFalse(st["sent"])

    def test_group_with_no_chat_yet_is_staged_into_a_new_one(self):
        # the Q896 give-up: nobody has a chat with Ann Lee and Dee Dee, so New message starts one
        r, st = self.stage("seemore=1", "Ann Lee, Dee Dee")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(st["new_message"])
        self.assertEqual(st["to"], ["Ann Lee", "Dee Dee"])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertNotIn("existing_chat", out)
        self.assertNotIn("thread_id", out)
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

    def test_one_name_not_in_the_rail_collapses_see_more_back(self):
        # this page has no search box (as when signed out): that stops it rather than guessing a New message
        r, st = self.stage("seemore=1", "Dee Dee")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("no search box", r.stderr)
        self.assertEqual(st.get("more_clicks"), 2)
        self.assertFalse(st["expanded"], "left the See more section expanded")
        self.assertFalse(st["new_message"])
        self.assertEqual(st["compose"], "")
        self.assertFalse(st["sent"])

@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class LinkPreviewAgainstFixtureDom(unittest.TestCase):
    """Teams adds a link preview card to the compose box when the pasted draft holds a URL. The stager presses
    "Remove URL Preview" on each card in the compose footer (never one inside a sent message), checks none is
    left, and reports previews_removed."""

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="stager-dom-")
        d = Path(self.tmp.name)
        self.md, self.lockd = d / "draft.md", d / "lock"
        self.md.write_text("the staging hosts are in [the runbook](https://example.com/rb)\n")
        self.lockd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def stage(self, mode, *extra):
        f = DomTeams(mode=mode)
        env = {**os.environ, "WHOSAID_STAGER_TIME_SCALE": "0.02", "TEAMS_OUTBOX_LOCK": str(self.lockd)}
        try:
            r = subprocess.run([sys.executable, SCRIPT, "--chat", "Ann Lee", "--md", str(self.md), "--cdp-port",
                                str(f.port), *extra], capture_output=True, text=True, env=env, timeout=120)
            st = f.state()
        finally:
            f.close()
        return r, st

    def test_a_preview_card_is_removed_and_counted(self):
        r, st = self.stage("preview=ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["previews_removed"], 1)
        self.assertEqual((st["preview_clicks"], st["preview_removed"]), (1, 1))
        self.assertNotIn('link-preview', st["compose"])
        self.assertIn('href="https://example.com/rb"', st["compose"])
        self.assertFalse(st["sent"])

    def test_a_card_added_a_moment_after_the_paste_is_still_removed(self):
        r, st = self.stage("preview=late")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["previews_removed"], 1)
        self.assertEqual(st["preview_removed"], 1)

    def test_a_second_card_added_after_the_first_goes_is_removed_too(self):
        r, st = self.stage("preview=again")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["previews_removed"], 2)
        self.assertEqual(st["preview_removed"], 2)

    def test_a_remove_button_that_does_nothing_stops_with_a_message(self):
        r, st = self.stage("preview=stuck")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("a link preview is still in the compose box", r.stderr)
        self.assertGreaterEqual(st["preview_clicks"], 1)
        self.assertEqual(st["preview_removed"], 0)
        self.assertFalse(st["sent"])

    def test_a_sent_messages_own_remove_control_is_never_pressed(self):
        r, st = self.stage("preview=ok&sentpreview=1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["previews_removed"], 1)
        self.assertEqual(st["sent_preview_clicks"], 0, "pressed Remove URL Preview inside a sent message")
        self.assertFalse([c for c in st["clicks"] if c[0] >= 900 and 340 <= c[1] <= 400])

    def test_a_sent_messages_control_alone_is_not_a_preview_in_the_compose_box(self):
        self.md.write_text("no link here, just words\n")
        r, st = self.stage("sentpreview=1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["previews_removed"], 0)
        self.assertEqual(st["sent_preview_clicks"], 0)

    def test_a_draft_without_a_url_removes_nothing(self):
        self.md.write_text("no link here, just words\n")
        r, st = self.stage("preview=ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout.strip().splitlines()[-1])["previews_removed"], 0)
        self.assertEqual(st["preview_clicks"], 0)

    def test_a_mention_never_picks_an_add_someone_row(self):
        for name in ("Add someone to the chat", "add people"):
            r, st = self.stage("addsome=1", "--mention", name)
            self.assertEqual(r.returncode, 2, (name, r.stdout, r.stderr))
            self.assertIn("add-people row", r.stderr)
            self.assertIsNone(st.get("add_someone_clicks"))
            self.assertEqual(st["clicks"], [])


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), WHY_NOT or "")
class RailMoreMarkup(unittest.TestCase):
    """#226: JS_RAIL_MORE against the real Teams desktop markup (probe 2026-11-18): a load-next-page treeitem."""

    def probe(self, html):
        sys.path.insert(0, str(ROOT / "lib"))
        import drafts_stager as ds
        js = ("const {JSDOM}=require('jsdom');const d=new JSDOM(process.argv.at(-1));"
              "global.document=d.window.document;"
              "Object.defineProperty(d.window.HTMLElement.prototype,'innerText',{get(){return this.textContent}});"
              "console.log(JSON.stringify((function(){" + ds.JS_RAIL_MORE + "})()))")
        r = subprocess.run(["bun", "-e", js, html], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "NODE_PATH": str(JSDOM_DIR / "node_modules")})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_load_next_page_treeitem_is_a_page_and_counts_the_rail_rows(self):
        v = "OneGQL_SystemDefinedConversationFolder|a~b~RecentChats-load-next-page"
        out = self.probe('<div role="tree" aria-label="Teams"><div role="treeitem" data-fui-tree-item-value="x|19:1">Ann</div>'
                         f'<div role="treeitem" data-fui-tree-item-value="{v}"><span>See more</span></div>'
                         '<div role="treeitem" data-fui-tree-item-value="OneGQL_Team|19:t@thread.tacv2-see-all-channels">See all channels</div></div>')
        self.assertEqual(len(out), 1, out)
        self.assertEqual((out[0]["label"], out[0]["page"], out[0]["expanded"], out[0]["rows"]), ("See more", True, False, 3))

    def test_a_see_more_without_the_page_value_is_not_a_page(self):
        out = self.probe('<div role="tree"><div role="treeitem" aria-expanded="false" data-fui-tree-item-value="x|sec">See more</div></div>')
        self.assertEqual(len(out), 1, out)
        self.assertFalse(out[0]["page"])


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), WHY_NOT or "")
class VideoChipMarkup(unittest.TestCase):
    """#249: a video upload renders as file-preview-root > file-chiclet-<name> under the file well (Teams desktop
    probe 2026-12-01), not as a direct role=group child. The chip lookup has to count it, or staging a draft
    with an mp4 fails with "chip never showed up" although the file is attached."""

    WELL = ('<div data-tid="file-well">'
            '<div data-tid="file-preview-root"><div data-tid="file-chiclet-clip-a.mp4" role="group" '
            'aria-label="100 % uploaded of clip-a.mp4. 1 of 3 file attachments"><span><span>clip-a.mp4</span></span>'
            '<button></button><button data-tid="file-chiclet-close"></button></div></div>'
            '<div data-tid="file-preview-root"><div data-tid="file-chiclet-clip-b.mp4" role="group" '
            'aria-label="100 % uploaded of clip-b.mp4. 2 of 3 file attachments"><span><span>clip-b.mp4</span></span>'
            '<button></button><button data-tid="file-chiclet-close"></button></div></div>'
            '<div role="group" aria-label="page.html"><span>page.html</span>'
            '<button aria-label="Remove attachment"></button></div></div>')
    COMPOSE = ('<div id="compose"><div data-tid="ckeditor" contenteditable="true" role="textbox"></div>' + WELL +
               '<button data-tid="sendMessageCommands-FilePicker" aria-label="Attach files"></button></div>')

    def probe(self, name, body):
        sys.path.insert(0, str(ROOT / "lib"))
        import drafts_stager as ds
        js = ("const {JSDOM}=require('jsdom');const d=new JSDOM(process.argv.at(-1));"
              "global.document=d.window.document;global.getSelection=()=>d.window.getSelection();"
              "Object.defineProperty(d.window.HTMLElement.prototype,'innerText',{get(){return this.textContent}});"
              "d.window.Element.prototype.getBoundingClientRect=function(){return {x:1,y:1,width:10,height:10}};"
              "console.log(JSON.stringify(" + ds.op(name, body) + "))")
        r = subprocess.run(["bun", "-e", js, self.COMPOSE], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "NODE_PATH": str(JSDOM_DIR / "node_modules")})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout), ds

    def test_video_cards_count_as_chips_next_to_a_document_card(self):
        names, ds = self.probe("root_chip_names", self._js("JS_ROOT_CHIP_NAMES"))
        self.assertEqual(len(names), 3, names)  # the close button inside a video card is not a fourth chip
        self.assertEqual(ds.unmatched(["/x/clip-a.mp4", "/x/clip-b.mp4", "/x/page.html"], names), [])

    def test_the_footer_lookup_counts_them_too(self):
        names, _ = self.probe("footer_chip_names", self._js("JS_FOOTER_CHIP_NAMES"))
        self.assertEqual(len(names), 3, names)

    def test_each_video_card_has_a_remove_control_for_replace(self):
        xy, _ = self.probe("root_chip_removers", self._js("JS_ROOT_CHIP_REMOVERS"))
        self.assertEqual(len(xy), 3, xy)

    @staticmethod
    def _js(attr):
        sys.path.insert(0, str(ROOT / "lib"))
        import drafts_stager as ds
        return getattr(ds, attr)


if __name__ == "__main__":
    unittest.main()
