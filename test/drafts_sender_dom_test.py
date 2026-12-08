#!/usr/bin/env python3
"""The sender's own JavaScript against the fixture DOM (#250): stage with the real stager, then
`drafts send` on the same page. No real chat app, no browser.

drafts_sender_test.py checks every refusal against a fake that answers by op name, so the sender's
JS (send targets, compose state, the hit test, the confirm) never runs there. Here it runs in jsdom
through stager_dom_test's bridge (bun + jsdom; skipped loudly without them, WHOSAID_REQUIRE_DOM_TEST=1
fails). The fixture's Send button only records fx.sent; setUp installs what a real send does (the box
empties and the text shows up as your newest message), so the confirm step runs too.

Run: uv run --quiet --with websockets python test/drafts_sender_dom_test.py
"""

import os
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
from stager_dom_test import DomTeams, WHY_NOT, SCRIPT as STAGER  # noqa: E402
import drafts  # noqa: E402
import drafts_sender as dsend  # noqa: E402

SENDER = str(ROOT / "lib" / "drafts_sender.py")
ANN = "19:ann@thread.v2"
TEXT = "the staging hosts are in [the runbook](https://example.com/rb) under **staging**. 👍\n\n- one\n- two\n"
CLAIMS = [{"key": "a", "text": "the hosts are in the runbook", "kind": "code", "verdict": "confirmed",
           "evidence": "docs/runbook.md:3"}]
STAKE = [{"name": "Ann Lee", "speaker": "Ann_Lee", "why": "owns staging", "searched": ["staging hosts"]}]
POSTS = ("(()=>{const s=document.querySelector('[data-tid=\"sendMessageCommands-send\"]');"
         "s.addEventListener('click',()=>{const ed=document.querySelector('#compose [data-tid=\"ckeditor\"]');"
         "const it=document.createElement('div');it.setAttribute('data-tid','chat-pane-item');"
         "it.innerHTML='<div class=\"fui-ChatMyMessage\"><div data-tid=\"chat-pane-message\"></div></div>';"
         "it.querySelector('[data-tid=\"chat-pane-message\"]').textContent=ed.innerText;"
         "document.querySelector('[data-tid=\"message-pane-body\"]').appendChild(it);ed.innerHTML='';});"
         "return true})()")


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class SendAgainstFixtureDom(unittest.TestCase):
    def setUp(self):
        if WHY_NOT:
            self.fail(f"WHOSAID_REQUIRE_DOM_TEST is set but {WHY_NOT}")
        self.tmp = tempfile.TemporaryDirectory(prefix="sender-dom-")
        root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {
            "WHOSAID_DRAFTS_DIR": str(root / "drafts"), "WHOSAID_SESSIONS_DIR": str(root / "sessions"),
            "WHOSAID_DRAFTS_SENDER": f"{sys.executable} {SENDER}", "WHOSAID_DRAFTS_NO_HISTORY": "1",
            "WHOSAID_TEAMS_CACHE": "off", "WHOSAID_WORKSPACE": "", "WHOSAID_SENDER_CONFIRM": "4",
            "WHOSAID_STAGER_TIME_SCALE": "0.02", dsend.SWITCH: "1"})
        self.env.start()
        self.f = DomTeams()
        did = drafts.new("Ann Lee", "staging-hosts", mentions=["Ana B"])["id"]
        drafts.write(did, text=TEXT, claims=CLAIMS, stakeholders=STAKE, docs=[])
        drafts.verify(did, voice="off", reason="test")
        lockd = root / "lock"
        lockd.mkdir()
        r = subprocess.run([sys.executable, STAGER, "--chat", "Ann Lee", "--thread-id", ANN,
                            "--md", str(drafts.ddir(did) / "draft.md"), "--mention", "Ana B", "--cdp-port", str(self.f.port)],
                           capture_output=True, text=True, timeout=90,
                           env={**os.environ, "TEAMS_OUTBOX_LOCK": str(lockd)})
        self.assertEqual(r.returncode, 0, r.stderr)
        m = drafts.load(did)
        m["status"], m["staged_hash"], m["staged_at"] = "staged", drafts.content_hash(m), drafts.now()
        m["thread_id"], m["thread_id_source"] = ANN, "staged"
        drafts.save(m)
        self.assertTrue(self.f.ask({"eval": POSTS})["value"])
        # jsdom reports a hidden page; the sender refuses one (tested in drafts_sender_test), so show it here
        self.assertTrue(self.f.ask({"eval": "(()=>{Object.defineProperty(document,'visibilityState',"
                                            "{get:()=>'visible',configurable:true});return true})()"})["value"])
        self.did, self.staged_calls = did, len(self.f.calls)

    def tearDown(self):
        self.f.close()
        self.env.stop()
        self.tmp.cleanup()

    def send(self, **kw):
        kw = {"approved_by": "Test Approver", "approval_words": "send it", "decision_id": "D-1",
              "expect_hash": drafts.content_hash(drafts.load(self.did)), "expect_thread_id": ANN, **kw}
        return drafts.send(self.did, cdp_port=self.f.port, **kw)

    def inputs(self):
        return [c for c in self.f.calls[self.staged_calls:] if c[0].startswith("Input.")]

    def test_dry_run_passes_on_the_real_dom_and_dispatches_nothing(self):
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)
        self.assertEqual(self.inputs(), [])
        self.assertFalse(self.f.state()["sent"])
        self.assertEqual(drafts.send_log(), [])

    def test_send_presses_the_send_button_once_and_confirms(self):
        r = self.send()
        self.assertEqual(r.get("result"), "sent", r)
        self.assertTrue(self.f.state()["sent"])
        presses = [p for _, p in self.inputs() if p.get("type") == "mousePressed"]
        self.assertEqual(len(presses), 1)
        self.assertEqual((presses[0]["x"], presses[0]["y"]), (920, 905), "the centre of the Send button")
        self.assertFalse([1 for m, _ in self.inputs() if m != "Input.dispatchMouseEvent"], "a non-mouse input")
        self.assertEqual([x["event"] for x in drafts.send_log()], ["attempt", "sent"])
        self.assertEqual(drafts.load(self.did)["status"], "sent")

    def test_one_changed_character_in_the_box_refuses(self):
        self.f.ask({"eval": "(()=>{const p=document.querySelector('#compose [data-tid=\"ckeditor\"] p');"
                            "p.firstChild.data=p.firstChild.data.replace('hosts','host');return true})()"})
        r = self.send()
        self.assertNotEqual(r.get("result"), "sent", r)
        self.assertEqual(self.inputs(), [])
        self.assertFalse(self.f.state()["sent"])

    def test_another_chat_open_refuses(self):
        self.f.ask({"eval": "(()=>{document.querySelector('[data-tid=\"sendMessageCommands-send\"]')"
                            ".setAttribute('data-track-thread-id','19:bo@thread.v2');return true})()"})
        r = self.send()
        self.assertNotEqual(r.get("result"), "sent", r)
        self.assertEqual(self.inputs(), [])
        self.assertFalse(self.f.state()["sent"])

    def test_a_link_target_changed_refuses(self):
        self.f.ask({"eval": "(()=>{document.querySelector('#compose a').setAttribute('href','https://example.com/x');"
                            "return true})()"})
        r = self.send(dry_run=True)
        self.assertNotEqual(r.get("result"), "dry-run", r)
        self.assertEqual(self.inputs(), [])

    def check_unstaged_markup(self, edit):
        r = self.f.ask({"eval": "(()=>{const ed=document.querySelector('#compose [data-tid=ckeditor]');"
                              + edit + ";return true})()"})
        self.assertTrue(r["value"], r)
        r = self.send()
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("unexpected elements or formatting", r["error"])
        self.assertEqual(self.inputs(), [])
        self.assertEqual(drafts.send_log(), [])

    def test_pasted_image_refuses(self):
        self.check_unstaged_markup("ed.querySelector('p').appendChild(document.createElement('img'))")

    def test_struck_text_refuses(self):
        self.check_unstaged_markup("ed.querySelector('p').style.textDecoration='line-through'")

    def test_bold_span_refuses(self):
        self.check_unstaged_markup(
            "const p=ed.querySelector('p'), span=document.createElement('span');"
            "span.style.fontWeight='bold'; span.append(p.firstChild); p.prepend(span)"
        )

    def test_colored_span_refuses(self):
        self.check_unstaged_markup(
            "const p=ed.querySelector('p'), span=document.createElement('span');"
            "span.style.color='red'; span.append(p.firstChild); p.prepend(span)"
        )

    def test_span_styled_by_class_refuses(self):
        self.check_unstaged_markup(
            "const p=ed.querySelector('p'), span=document.createElement('span'), css=document.createElement('style');"
            "css.textContent='p { color: blue; } .fixture-accent { color: red; }'; document.head.append(css);"
            "span.className='fixture-accent'; span.append(p.firstChild); p.prepend(span)"
        )

    def test_bold_paragraph_refuses(self):
        self.check_unstaged_markup("ed.querySelector('p').style.fontWeight='bold'")

    def test_colored_paragraph_refuses(self):
        self.check_unstaged_markup("ed.querySelector('p').style.color='red'")

    def test_colored_link_refuses(self):
        self.check_unstaged_markup("ed.querySelector('a').style.color='red'")

    def test_highlight_class_refuses(self):
        self.check_unstaged_markup(
            "const css=document.createElement('style'); css.textContent='.fixture-highlight{background:yellow}';"
            "document.head.append(css); ed.querySelector('p').className='fixture-highlight'"
        )

    def test_highlight_class_on_mention_refuses(self):
        self.check_unstaged_markup(
            "const css=document.createElement('style'); css.textContent='.fixture-highlight{background:yellow}';"
            "document.head.append(css); ed.querySelector('[itemtype*=Mention]').classList.add('fixture-highlight')"
        )

    def test_subject_outside_editor_refuses(self):
        self.check_unstaged_markup(
            "const subject=document.createElement('input'); subject.value='Fixture subject'; ed.before(subject)"
        )

    def test_unknown_card_outside_compose_root_refuses(self):
        self.check_unstaged_markup(
            "const root=ed.parentElement, footer=document.createElement('div'), card=document.createElement('div');"
            "footer.dataset.tid='message-pane-footer'; root.before(footer); footer.append(root,card);"
            "card.dataset.tid='fixture-card'; card.textContent='Fixture card'"
        )

    def test_reply_card_outside_editor_refuses(self):
        self.check_unstaged_markup(
            "const card=document.createElement('div'); card.dataset.tid='quoted-reply-card';"
            "card.textContent='Fixture quoted reply'; ed.before(card)"
        )


if __name__ == "__main__":
    unittest.main()
