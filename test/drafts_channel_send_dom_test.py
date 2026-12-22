#!/usr/bin/env python3
"""Staging and sending to a Teams channel (#317) on a made-up page: the real stager and sender JavaScript in jsdom,
through `stage-file` and `drafts send --snapshot`. No real Teams, no browser.

test/fixtures/stager-edit-dom/channel.html stands in for the channel page. Its compose box is a guess, so these
cases show what the code does on a page like that, never that the real page is like that: the build refuses real
channels (teams_channel_target.PROVEN is empty) and the cases below turn that on for their own processes only.

Run: uv run --quiet --with websockets python test/drafts_channel_send_dom_test.py
"""

import asyncio
import hashlib
import json
import os
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # Q849: no test may start or quit the real Teams app
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "lib"))
from stager_dom_test import DomTeams, WHY_NOT  # noqa: E402
import drafts  # noqa: E402
import drafts_sender as dsend  # noqa: E402
import teams_channel_target as tct  # noqa: E402

TEXT = "the staging hosts are in [the runbook](https://example.com/rb) under **staging**\n\n- one\n- two\n"
GENERAL, BUILDS, OTHER = "19:general-a@thread.tacv2", "19:builds-a@thread.tacv2", "19:general-b@thread.tacv2"
ROOT_POST, OTHER_POST, QUIET_POST = "1765400000001", "1765400100001", "1765400200001"
POST = {"kind": "channel-post", "team": "Team A", "channel": "General", "channelId": GENERAL}
REPLY = {**POST, "kind": "channel-reply", "rootId": ROOT_POST}
# a confirmed send prints exactly these: a chat's fields (docs/fleet-snapshot-send.md) and channelTarget
SENT_KEYS = {"id", "chat", "thread_id", "hash", "target", "title", "ok", "result", "sent", "box_emptied",
             "message_shown", "mid", "attempt_at", "approval", "exit", "channelTarget"}
# a script of ours in a process that treats both kinds as checked; `whosaid` itself has no such switch
WRAPPER = """import sys
sys.path.insert(0, {lib!r})
import teams_channel_target as tct
tct.PROVEN = frozenset(tct.KINDS)
import {module} as m
sys.exit(m.main(sys.argv[1:]))
"""


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class ChannelCase(unittest.TestCase):
    proven = True

    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="channel-dom-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {"WHOSAID_DRAFTS_DIR": str(self.root / "drafts"), "WHOSAID_SESSIONS_DIR": str(self.root / "sessions"),
               "WHOSAID_DRAFTS_NO_HISTORY": "1", "WHOSAID_TEAMS_CACHE": "off", "WHOSAID_WORKSPACE": "",
               "WHOSAID_SENDER_CONFIRM": "2", "WHOSAID_STAGER_TIME_SCALE": "0.02", dsend.SWITCH: "1"}
        self.scripts = {}
        for module in ("drafts_stager", "drafts_sender"):
            script = ROOT / "lib" / f"{module}.py"
            if self.proven:
                script = self.root / f"run_{module}.py"
                script.write_text(WRAPPER.format(lib=str(ROOT / "lib"), module=module))
            self.scripts[module] = f"{sys.executable} {script}"
        env["WHOSAID_DRAFTS_SENDER"] = self.scripts["drafts_sender"]
        for p in [patch.dict(os.environ, env)] + ([patch.object(tct, "PROVEN", frozenset(tct.KINDS))] if self.proven else []):
            p.start()
            self.addCleanup(p.stop)
        self.f = None

    def page(self, mode="ok=1"):
        self.f = DomTeams(page="channel.html", mode=mode)
        self.addCleanup(self.f.close)
        os.environ["WHOSAID_DRAFTS_STAGER"] = f"{self.scripts['drafts_stager']} --cdp-port {self.f.port}"
        return self.f

    def js(self, code):
        r = self.f.ask({"eval": "(()=>{const ed=document.querySelector('#compose [data-tid=ckeditor]'),fx=window.__fx;"
                                + code + ";return true})()"})
        self.assertTrue(r.get("value"), r)

    def record(self, target, **over):
        d = self.root / "ob-7f3a"
        d.mkdir(exist_ok=True)
        (d / "body").write_text(TEXT, encoding="utf-8")
        h = hashlib.sha256(TEXT.encode()).hexdigest()
        return {"id": "ob-7f3a", "app": "teams", "destination": "Team A > General", "threadId": None,
                "channelTarget": target, "body_file": str(d / "body"), "bodyHash": h, "mentions": [],
                "attachments": [], **over}

    def stage(self, target, **over):
        f = self.root / "stage.json"
        f.write_text(json.dumps(self.record(target, **over)))
        return drafts.stage_file(f)

    def receipt(self, target, **over):
        rec = self.record(target)
        rec.update({"hash": rec["bodyHash"], "words": "send 4", "by": "Fixture Approver",
                    "decision_id": "fixture-decision-1", "at": "2026-01-01T00:00:00Z", "approval": "a" * 12,
                    "number": 4, "version": "b" * 12, **over})
        f = self.root / "approval.json"
        f.write_text(json.dumps(rec))
        return f

    def send(self, target, *extra, receipt=None, **over):
        p = subprocess.run([str(ROOT / "whosaid"), "drafts", "send", "ob-7f3a", "--snapshot", "--approval-file",
                            str(receipt or self.receipt(target, **over)), "--cdp-port", str(self.f.port), *extra],
                           env={**os.environ, "WHOSAID_PYTHON": sys.executable}, capture_output=True, text=True,
                           timeout=90)
        self.assertTrue(p.stdout.strip(), p.stderr)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(p.returncode, out["exit"], (p.stderr, out))
        return out

    def presses(self):
        return self.f.state()["presses"]

    def ready(self, target, mode="ok=1"):
        (drafts.root() / ".send-log.jsonl").unlink(missing_ok=True)  # an earlier case's send must not refuse this one
        self.page(mode)
        out = self.stage(target)
        self.assertTrue(out["staged"], out)
        self.assertEqual(self.presses(), [], "staging pressed something")
        self.mark = len(self.f.calls)

    def refused(self, out, says=None):
        self.assertEqual((out["exit"], out["sent"]), (1, False), out)
        self.assertEqual(self.presses(), [])
        self.assertEqual([c for c in self.f.calls[self.mark:] if c[0].startswith("Input.")], [], "the page was touched")
        if says:
            self.assertIn(says, out["error"])


class Sends(ChannelCase):
    def check(self, target, label, thread):
        self.ready(target)
        out = self.send(target)
        self.assertEqual((out["exit"], out["result"], out["sent"]), (0, "sent", True), out)
        self.assertEqual(set(out), SENT_KEYS)
        presses = self.presses()
        self.assertEqual([(p["label"], p["channel"], p["thread"]) for p in presses], [(label, GENERAL, thread)])
        self.assertIn("the staging hosts are in", presses[0]["text"])
        self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.f.calls[self.mark:]), 1)
        self.assertEqual((out["thread_id"], out["channelTarget"]), (GENERAL, target))
        self.assertEqual((out["approval"]["threadId"], out["approval"]["channelTarget"]), (None, target))
        self.assertGreater(int(out["mid"]), 1765400000000)
        self.assertEqual([x["event"] for x in drafts.send_log()], ["attempt", "sent"])
        again = self.send(target)
        self.assertEqual((again["exit"], again["sent"]), (1, False), again)
        self.assertEqual(len(self.presses()), 1, "a second send pressed again")

    def test_a_new_post_is_posted_once(self):
        self.check(POST, "Post", None)

    def test_a_reply_is_posted_once(self):
        self.check(REPLY, "Reply", ROOT_POST)

    def test_a_dry_run_presses_nothing(self):
        for target in (POST, REPLY):
            with self.subTest(target["kind"]):
                self.ready(target)
                out = self.send(target, "--dry-run")
                self.assertEqual((out["exit"], out["result"]), (0, "dry-run"), out)
                self.assertTrue(out["ok"] and out["hash"] and out["target"], out)
                self.assertEqual((self.presses(), drafts.send_log()), ([], []))


# Teams' suggested replies with the icon-only feedback button (Q1457), in a gutter beside the channel's box.
FEEDBACK = ("ed.insertAdjacentHTML('afterend','<div data-tid=\"chat-pane-gutter-box\">"
            "<div data-tid=\"smart-replies-renderer\" role=\"toolbar\"><div><div><button>Sounds good</button>"
            "<button data-tid=\"sr-feedback-trigger\" role=\"button\"><span><svg><path></path></svg></span></button>"
            "</div></div></div></div>')")


class SuggestedReplyFeedbackButton(ChannelCase):
    def test_a_post_and_a_reply_with_the_feedback_button_are_sent(self):
        for target in (POST, REPLY):
            with self.subTest(target["kind"]):
                self.ready(target)
                self.js(FEEDBACK)
                out = self.send(target)
                self.assertEqual((out["exit"], out["result"]), (0, "sent"), out)
                self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.f.calls[self.mark:]), 1)

    def test_the_feedback_button_outside_the_toolbar_refuses(self):
        self.ready(POST)
        self.js(FEEDBACK + ";const g=document.querySelector('[data-tid=chat-pane-gutter-box]');"
                "g.append(g.querySelector('[data-tid=sr-feedback-trigger]'))")
        self.refused(self.send(POST), "unexpected elements or formatting")


class SendRefusals(ChannelCase):
    def test_a_reply_box_is_not_a_new_post(self):
        self.ready(REPLY)
        self.refused(self.send(POST), "a thread is open")

    def test_a_new_post_box_is_not_a_reply(self):
        self.ready(POST)
        self.refused(self.send(REPLY), "replies are not open")

    def test_the_page_moving_between_post_and_reply_after_staging(self):
        self.ready(POST)
        self.js(f"fx.openThread('{ROOT_POST}')")
        self.refused(self.send(POST), "a thread is open")
        self.js("fx.openThread(null)")
        self.assertEqual(self.send(POST, "--dry-run")["exit"], 0, "the control: back on the right box")

    def test_another_channel(self):
        for other in (BUILDS, OTHER):
            with self.subTest(other):
                self.ready(POST)
                self.js(f"const t=ed.innerHTML;fx.openChannel('{other}');ed.innerHTML=t")
                self.refused(self.send(POST), "another channel is open")

    def test_another_thread(self):
        self.ready(REPLY)
        self.js(f"fx.openThread('{OTHER_POST}')")
        self.refused(self.send(REPLY), "another thread is open")

    def test_changed_text(self):
        for target in (POST, REPLY):
            for name, edit in {
                    "a letter": "ed.querySelector('p').firstChild.data=ed.querySelector('p').firstChild.data.replace('hosts','host')",
                    "a link": "ed.querySelector('a').setAttribute('href','https://example.com/x')",
                    "an image": "ed.querySelector('p').appendChild(document.createElement('img'))",
                    "empty": "ed.innerHTML=''"}.items():
                with self.subTest(kind=target["kind"], change=name):
                    self.ready(target)
                    self.js(edit)
                    self.refused(self.send(target), "not the staged draft")

    UNSURE = {
        "no channel marked open": "document.querySelectorAll('[aria-selected]').forEach(r=>r.setAttribute('aria-selected','false'))",
        "two channels marked open": "document.querySelectorAll('[aria-selected]').forEach(r=>r.setAttribute('aria-selected','true'))",
        "renamed channel": "document.querySelector('[aria-selected=true]').textContent='Generals'",
        "a second text box": "const e=document.createElement('div');e.setAttribute('role','textbox');"
                             "e.setAttribute('contenteditable','true');e.setAttribute('data-rect','0,650,90,30');document.body.append(e)",
        "a subject line": "const s=document.createElement('div');s.textContent='a subject';ed.before(s)",
        "a subject field above the box": "const s=document.createElement('input');s.value='a subject';"
                                         "s.setAttribute('data-rect','210,705,100,4');document.querySelector('#compose').before(s)",
        "a second button": "const b=[...document.querySelectorAll('#compose button')].pop();b.after(b.cloneNode(true))",
        "a chat's Send beside it": "const b=document.createElement('button');b.setAttribute('aria-label','Send');"
                                   "b.setAttribute('data-rect','600,950,40,20');document.querySelector('#compose').append(b)",
        "the button names no channel": "[...document.querySelectorAll('#compose button')].pop().removeAttribute('data-track-thread-id')",
        "the button names another": f"[...document.querySelectorAll('#compose button')].pop().setAttribute('data-track-thread-id','{BUILDS}')",
        "the button is covered": "const b=[...document.querySelectorAll('#compose button')].pop(),r=b.getAttribute('data-rect').split(',').map(Number);"
                                 "const c=document.createElement('div');c.setAttribute('data-rect',[r[0]+20,r[1]+5,20,20].join());document.body.append(c)",
        "hidden page": "Object.defineProperty(document,'visibilityState',{get:()=>'hidden'})",
    }

    def test_a_page_it_is_not_sure_about(self):
        for target in (POST, REPLY):
            for name, edit in self.UNSURE.items():
                with self.subTest(kind=target["kind"], page=name):
                    self.ready(target)
                    self.js(edit)
                    self.refused(self.send(target))

    def test_a_receipt_that_does_not_hold_together(self):
        self.ready(REPLY)
        for name, (target, over) in {
                "a chat id beside it": (REPLY, {"threadId": "19:ann@thread.v2"}),
                "the channel as a chat": (None, {"threadId": GENERAL}),
                "a post with a root": ({**REPLY, "kind": "channel-post"}, {}),
                "a reply without one": ({k: v for k, v in REPLY.items() if k != "rootId"}, {}),
                "destination differs": (REPLY, {"destination": "Team A > Builds"}),
                "a chat id as the channel": ({**REPLY, "channelId": "19:ann@thread.v2"}, {}),
                "members too": (REPLY, {"members": ["Ann Lee"]}),
                "words for another card": (REPLY, {"words": "send 5"}),
                "words that are not a send": (REPLY, {"words": "yes"}),
                "body hash differs": (REPLY, {"bodyHash": "c" * 64})}.items():
            with self.subTest(name):
                n = len(self.f.calls)
                self.refused(self.send(target, **over))
                self.assertEqual(len(self.f.calls), n, "the page was read before the refusal")
        self.assertEqual(self.send(REPLY, "--dry-run")["exit"], 0, "the control: the receipt itself is good")

    def change_before(self, op, nth, edit):
        """Run edit on the page just before the sender's nth call of op."""
        ask, seen = self.f.ask, []

        def hooked(q):
            if f"/*op:{op}*/" in q.get("eval", ""):
                seen.append(op)
                if len(seen) == nth:
                    self.f.ask = ask
                    self.js(edit)
            return ask(q)
        self.f.ask = hooked

    def test_the_page_changes_while_it_is_sending(self):
        cover = ("const b=[...document.querySelectorAll('#compose button')].pop(),c=document.createElement('div');"
                 "const r=b.getAttribute('data-rect').split(',').map(Number);"
                 "c.setAttribute('data-rect',[r[0]+20,r[1]+5,20,20].join());document.body.append(c)")
        for name, target, op, nth, edit in (
                ("a thread opens", POST, "channel_page", 2, f"fx.openThread('{ROOT_POST}')"),
                ("the thread closes", REPLY, "channel_page", 2, "fx.openThread(null)"),
                ("another thread opens", REPLY, "channel_page", 2, f"fx.openThread('{OTHER_POST}')"),
                ("another channel opens", POST, "channel_page", 2, f"fx.openChannel('{BUILDS}')"),
                ("the text changes", REPLY, "compose_state", 2, "ed.querySelector('p').firstChild.data+='!'"),
                ("the button is covered", POST, "channel_hit", 1, cover)):
            with self.subTest(name):
                self.ready(target)
                self.change_before(op, nth, edit)
                self.refused(self.send(target))
                self.assertEqual(self.f.ask.__name__, "ask", "the page never changed: the case tested nothing")

    def test_the_receipt_changes_while_it_is_sending(self):
        other = self.root / "other.html"
        other.write_text("<html>other</html>")
        attachment = [{"name": "page.html", "path": str(other), "hash": hashlib.sha256(other.read_bytes()).hexdigest()}]
        for change in ({"attachments": attachment}, {"words": "send"}, {"channelTarget": {**REPLY, "rootId": OTHER_POST}}, {}):
            with self.subTest(list(change)):
                self.ready(REPLY)
                ask, changed = self.f.ask, []

                def hooked(q):
                    if "/*op:title*/" in q.get("eval", "") and not changed:
                        changed.append(self.receipt(REPLY, **change))
                    return ask(q)
                self.f.ask = hooked
                out = self.send(REPLY)
                self.assertTrue(changed)
                if change:
                    self.refused(out, "changed during send")
                else:  # the control: the same receipt written again
                    self.assertEqual(out["exit"], 0, out)

    def test_an_attachment_changed_while_it_is_sending(self):
        # the approved file is in the box; the receipt then names other bytes under the same name
        chip = ("const w=document.createElement('div'),g=document.createElement('div');w.setAttribute('data-tid','file-well');"
                "g.setAttribute('role','group');g.setAttribute('aria-label','page.html');w.append(g);ed.after(w);"
                "[...document.querySelectorAll('#compose button')].pop().addEventListener('click',()=>w.remove())")
        page = self.root / "page.html"

        def receipt(target, text, mentions):
            page.write_text(text)
            over = {"attachments": [{"name": "page.html", "path": str(page),
                                     "hash": hashlib.sha256(page.read_bytes()).hexdigest()}]}
            f = self.receipt(target, **over)
            if not mentions:  # a receipt may leave them out
                rec = json.loads(f.read_text())
                del rec["mentions"]
                f.write_text(json.dumps(rec))
            return f

        for target in (POST, REPLY):
            for mentions in (True, False):
                for text in ("<html>other</html>", "<html>approved</html>"):
                    with self.subTest(kind=target["kind"], mentions=mentions, text=text):
                        self.ready(target)
                        self.js(chip)
                        ask, changed = self.f.ask, []

                        def hooked(q):
                            if "/*op:title*/" in q.get("eval", "") and not changed:
                                changed.append(receipt(target, text, mentions))
                            return ask(q)
                        self.f.ask = hooked
                        f = receipt(target, "<html>approved</html>", mentions)
                        out = self.send(target, receipt=f)
                        self.assertTrue(changed)
                        if "other" in text:
                            self.refused(out, "changed during send")
                        else:  # the control: the same file written again
                            self.assertEqual((out["exit"], out["sent"]), (0, True), out)

    def test_not_confirmed(self):
        for target in (POST, REPLY):
            for mode in ("stuck=1", "lost=1", "twice=1") + (("far=1",) if target is REPLY else ()):
                with self.subTest(kind=target["kind"], mode=mode):
                    self.ready(target, mode)
                    out = self.send(target)
                    self.assertEqual((out["exit"], out["result"], out["mid"]), (3, "unconfirmed", None), out)
                    if mode == "twice=1":  # the chat's fields and words, #317
                        self.assertEqual((out["ok"], out["sent"]), (False, True))
                        self.assertIn("posted 2 copies", out["error"])
                        self.assertEqual(set(out), SENT_KEYS | {"error", "retry"})
                    self.assertEqual(len(self.presses()), 1)
                    self.assertEqual(self.send(target)["exit"], 1, "sent again after an unconfirmed press")
                    self.assertEqual(len(self.presses()), 1)

    def test_someone_elses_same_text_is_not_this_send(self):
        for target in (POST, REPLY):
            with self.subTest(kind=target["kind"], case="theirs and ours"):
                self.ready(target, "mate=1")
                out = self.send(target)
                self.assertEqual((out["exit"], out["result"]), (0, "sent"), out)
            with self.subTest(kind=target["kind"], case="only theirs"):
                self.ready(target, "mate=1&lost=1")
                out = self.send(target)
                self.assertEqual((out["exit"], out["result"], out["mid"], out["message_shown"]),
                                 (3, "unconfirmed", None, False), out)
            with self.subTest(kind=target["kind"], case="the page doesn't say whose"):
                self.ready(target, "noauthor=1")
                out = self.send(target)
                self.assertEqual((out["exit"], out["result"], out["mid"]), (3, "unconfirmed", None), out)
                self.assertEqual(len(self.presses()), 1)

    def test_a_retry_is_offered_only_when_the_text_is_seen_not_to_be_there(self):
        gone = ";document.querySelector('#compose').remove()"
        hide = ";Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>'hidden'})"
        blank = ";document.querySelectorAll('[id^=content-]').forEach(e=>e.removeAttribute('id'))"
        mine = "document.querySelectorAll('[data-mid][data-is-mine=true]').forEach(e=>%s)"
        empty = ";" + mine % "{e.firstChild.textContent=''}"
        noids = ";" + mine % "{e.removeAttribute('data-mid');e.firstChild.removeAttribute('id')}"
        chain = ";" + mine % "e.setAttribute('data-reply-chain-id','')"
        for target in (POST, REPLY):
            for name, js, retry in (
                    ("by hand, then hidden", "fx.byHand()" + hide, False),
                    ("hidden, nothing posted", hide, True),
                    ("by hand, then its text can't be read", "fx.byHand()" + blank + gone, False),
                    ("by hand, then its text is blank", "fx.byHand()" + empty + gone, False),
                    ("by hand, its message has no ids yet", "fx.byHand()" + noids + gone, False),
                    ("by hand, its chain is another", "fx.byHand()" + chain + gone, False),
                    ("the pane holds no message", ";document.querySelectorAll('[data-mid]').forEach(e=>e.remove())" + gone, False),
                    ("by hand, then another channel", f"fx.byHand();fx.openChannel('{OTHER}')", False),
                    ("another channel, nothing seen", f"fx.openChannel('{OTHER}')", False)):
                with self.subTest(kind=target["kind"], case=name):
                    self.ready(target)
                    self.js(js)
                    out = self.send(target)
                    self.assertEqual((out["exit"], out["sent"], out["retry"]), (1, False, retry), out)
                    self.assertEqual([c for c in self.f.calls[self.mark:] if c[0].startswith("Input.")], [])
        with self.subTest("the same text in another channel is not called already there"):
            self.ready(POST)
            self.js(f"fx.openChannel('{OTHER}');fx.byHand()")
            self.assertNotIn("already there", self.send(POST)["error"])

    def test_another_field_that_is_filled_in_or_on(self):
        put = "document.querySelector('#posts-col').insertAdjacentHTML('beforeend', %s)"
        at = 'data-rect="210,660,100,20"'
        for html, sends in (
                (f'<div contenteditable="true" {at}>a subject</div>', False),
                (f'<input type="checkbox" checked {at}>', False),
                (f'<div role="switch" aria-checked="true" {at}></div>', False),
                (f'<select {at}><option value="all">everyone</option></select>', False),
                (f'<textarea {at}>a subject</textarea>', False),
                (f'<div contenteditable="true" {at}></div><input type="checkbox" {at}><input {at}>', True),
                (f'<input type="search" value="find me" {at}><input role="searchbox" value="find me" {at}>', True)):
            with self.subTest(html):
                self.ready(POST)
                self.js(put % json.dumps(html))
                out = self.send(POST)
                if sends:
                    self.assertEqual(out["exit"], 0, out)
                else:
                    self.refused(out, "another field")

    def test_posted_by_hand_is_never_a_retry(self):
        gone = ";document.querySelector('#compose').remove()"
        for target in (POST, REPLY):
            for name, mode, then in (("the box is empty", "ok=1", ""), ("the box is gone", "ok=1", gone),
                                     ("the page doesn't say whose", "noauthor=1", gone)):
                with self.subTest(kind=target["kind"], case=name):
                    self.ready(target, mode)
                    self.js("fx.byHand()" + then)
                    out = self.send(target)
                    self.assertEqual((out["exit"], out["sent"], out["retry"]), (1, False, False), out)
                    self.assertEqual([c for c in self.f.calls[self.mark:] if c[0].startswith("Input.")], [])
            with self.subTest(kind=target["kind"], case="control: nothing was posted"):
                self.ready(target)
                self.js("document.querySelector('#compose').remove()")
                self.assertTrue(self.send(target)["retry"])


class Arrived(unittest.TestCase):
    """Which messages count as the one just sent. NEW is newer than every message that was there before."""
    NEW, NEWER = "1765400900001", "1765400900002"
    before = {ROOT_POST, OTHER_POST}

    def got(self, target, *msgs):
        return tct.arrived([{"mid": m, "chain": c, "text": t, "mine": (mine or [True])[0]} for m, c, t, *mine in msgs],
                           target, self.before, lambda t: t == "hello")

    def test_only_your_own_message_counts(self):
        for mine in (False, None, "true"):
            self.assertEqual(self.got(REPLY, (self.NEW, ROOT_POST, "hello", mine)), [], mine)

    def test_a_reply_counts_only_in_its_thread(self):
        self.assertEqual(self.got(REPLY, (self.NEW, ROOT_POST, "hello")), [self.NEW])
        self.assertEqual(self.got(REPLY, (self.NEW, OTHER_POST, "hello")), [], "a reply in another thread")
        self.assertEqual(self.got(REPLY, (self.NEW, self.NEW, "hello")), [], "a new post")

    def test_a_post_counts_only_as_a_new_thread(self):
        self.assertEqual(self.got(POST, (self.NEW, self.NEW, "hello")), [self.NEW])
        self.assertEqual(self.got(POST, (self.NEW, ROOT_POST, "hello")), [], "a reply")

    def test_old_different_and_unreadable_messages_do_not_count(self):
        self.assertEqual(self.got(REPLY, (OTHER_POST, ROOT_POST, "hello")), [], "it was there before")
        self.assertEqual(self.got(REPLY, (self.NEW, ROOT_POST, "hello!")), [], "other text")
        self.assertEqual(self.got(REPLY, (self.NEW, ROOT_POST, None), ("", ROOT_POST, "hello"), (None, ROOT_POST, "hello")), [])

    def test_one_page_that_cannot_be_read_rules_out_a_retry(self):
        def found(*states):
            left = list(states)

            class Page:
                async def send(self, method, params=None, session=None):
                    if method == "Target.getTargets":
                        return {"targetInfos": [{"type": "page", "url": "https://teams.microsoft.com/v2/",
                                                 "targetId": str(i)} for i in range(len(states))]}
                    return {"sessionId": "s"}

            async def already(*_):
                return left.pop(0)

            async def no_facts(*_):
                return None
            with patch.object(dsend, "channel_already", already), patch.object(dsend, "_eval_in", no_facts), \
                    self.assertRaises(dsend.SendRefused) as e:
                asyncio.run(dsend.find_channel_page(Page(), POST, None, None))
            return e.exception.retry
        self.assertTrue(found("no"))
        self.assertTrue(found("elsewhere", "no"), "a page on another channel says nothing")
        for states in (("no", "unseen"), ("unseen", "no"), ("no", "yes"), ("elsewhere",)):
            self.assertFalse(found(*states), states)

    def test_two_copies_are_both_reported(self):
        self.assertEqual(self.got(REPLY, (self.NEW, ROOT_POST, "hello"), (self.NEWER, ROOT_POST, "hello")),
                         [self.NEW, self.NEWER])


class Staging(ChannelCase):
    def not_staged(self, out, says=None, box=""):
        self.assertEqual((out["exit"], out["staged"]), (1, False), out)
        st = self.f.state()
        self.assertEqual((st["presses"], st["compose"]), ([], box))
        if says:
            self.assertIn(says, out["error"])

    def test_it_opens_the_channel_and_closes_a_thread_for_a_new_post(self):
        self.page()
        self.js(f"fx.openChannel('{GENERAL}');fx.openThread('{OTHER_POST}')")
        out = self.stage(POST)
        self.assertEqual((out["exit"], out["thread_id"], out["channelTarget"]), (0, GENERAL, POST), out)
        self.assertEqual(self.presses(), [])

    def test_it_moves_from_another_thread_to_the_right_one(self):
        self.page()
        self.js(f"fx.openChannel('{GENERAL}');fx.openThread('{OTHER_POST}')")
        out = self.stage(REPLY)
        self.assertEqual((out["exit"], out["channelTarget"]), (0, REPLY), out)
        self.assertEqual(self.send(REPLY, "--dry-run")["exit"], 0)

    def test_a_post_without_replies(self):
        self.page()
        out = self.stage({**REPLY, "rootId": QUIET_POST})
        self.assertTrue(out["staged"], out)

    def test_what_is_not_there_is_not_staged(self):
        for name, target, dest in (
                ("no such channel", {**POST, "channelId": "19:gone@thread.tacv2"}, "Team A > General"),
                ("the id reads another name", {**POST, "channelId": BUILDS}, "Team A > General"),
                ("the same name in another team", {**POST, "channelId": OTHER}, "Team A > General"),
                ("no such thread", {**REPLY, "rootId": "1765400999999"}, "Team A > General"),
                ("a reply named as the root", {**REPLY, "rootId": "1765400000002"}, "Team A > General")):
            with self.subTest(name):
                self.page()
                self.not_staged(self.stage(target, destination=dest))

    def test_an_unsure_page_is_not_staged(self):
        for target in (POST, REPLY):
            for mode in ("extra=1", "noid=1", "both=1"):
                with self.subTest(kind=target["kind"], mode=mode):
                    self.page(mode)
                    self.not_staged(self.stage(target), "not sure this is")

    def test_someone_elses_text_stays(self):
        self.page()
        self.js(f"fx.openChannel('{GENERAL}');ed.innerHTML='<p>half a thought</p>'")
        self.not_staged(self.stage(POST), box="<p>half a thought</p>")


class NotCheckedOnARealPage(ChannelCase):
    """The build as it ships: no channel is staged or sent to, and the page is never read."""
    proven = False

    def test_stage_and_send_refuse_before_any_page_call(self):
        for target in (POST, REPLY):
            with self.subTest(target["kind"]):
                self.page()
                self.mark = 0
                out = self.stage(target)
                self.assertEqual((out["exit"], out["staged"], out["reason"]), (1, False, "structure_unseen"), out)
                out = self.send(target)
                self.refused(out)
                self.assertEqual(out["reason"], "structure_unseen")
                p = subprocess.run([*self.scripts["drafts_stager"].split(), "--chat", "Team A > General", "--channel-target",
                                    json.dumps(target), "--md", str(self.root / "ob-7f3a" / "body"),
                                    "--cdp-port", str(self.f.port)], capture_output=True, text=True, timeout=60,
                                   env={**os.environ, "TEAMS_OUTBOX_LOCK": str(self.root)})
                self.assertEqual((p.returncode, json.loads(p.stdout.splitlines()[-1])["reason"]), (1, "structure_unseen"))
                self.assertEqual(self.f.calls, [])

    def test_the_stager_refuses_a_null_channel_target(self):
        self.page()
        body = self.root / "body.md"
        body.write_text(TEXT)
        p = subprocess.run([*self.scripts["drafts_stager"].split(), "--chat", "Ann Lee", "--thread-id",
                            "19:7c0de5a1b2c3d4e5@thread.v2", "--channel-target", "null", "--md", str(body),
                            "--cdp-port", str(self.f.port)], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "TEAMS_OUTBOX_LOCK": str(self.root)})
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("--channel-target: channelTarget must be an object", p.stdout + p.stderr)
        self.assertEqual(self.f.calls, [])

    def test_drafts_targets_says_so(self):
        p = subprocess.run([str(ROOT / "whosaid"), "drafts", "targets", "--json"], capture_output=True, text=True,
                           env={**os.environ, "WHOSAID_PYTHON": sys.executable}, timeout=60)
        self.assertEqual(json.loads(p.stdout), {"contract": 1, "targets": ["chat"], "unavailable": {
            "channel-post": "structure_unseen", "channel-reply": "structure_unseen"}})

    def test_a_channel_id_is_not_a_chat(self):
        self.page()
        out = self.stage(None, threadId=GENERAL)
        self.assertFalse(out["staged"], out)
        self.assertIn("a Teams channel, not a chat", out["error"])
        self.assertEqual(self.f.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
