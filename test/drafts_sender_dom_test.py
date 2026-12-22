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
from stager_dom_test import DomTeams, WHY_NOT, SCRIPT as STAGER  # noqa: E402
import drafts  # noqa: E402
import drafts_sender as dsend  # noqa: E402

SENDER = str(ROOT / "lib" / "drafts_sender.py")
ANN = "19:ann@thread.v2"
TEXT = "the staging hosts are in [the runbook](https://example.com/rb) under **staging**. 👍\n\n- one\n- two\n"
# CKEditor's rendered editing DOM, generated with CKEditor 5 (43.0.0) in jsdom.
CKEDITOR = json.loads((HERE / "fixtures" / "stager-edit-dom" / "ckeditor-output.json").read_text())
CLAIMS = [{"key": "a", "text": "the hosts are in the runbook", "kind": "code", "verdict": "confirmed",
           "evidence": "docs/runbook.md:3"}]
STAKE = [{"name": "Ann Lee", "speaker": "Ann_Lee", "why": "owns staging", "searched": ["staging hosts"]}]
POSTED_MID = "1765400000123"  # a made-up epoch-ms message id
RECEIPT_FIELDS = {"id", "chat", "thread_id", "hash", "target", "title", "ok", "result", "sent", "box_emptied",
                  "message_shown", "mid", "attempt_at", "approval", "exit"}
POSTS = ("(()=>{"
         # jsdom lacks computed pseudo-element styles. Feed fixture values through the CSSOM read.
         "const computed=window.getComputedStyle.bind(window);"
         "window.getComputedStyle=(n,pseudo)=>pseudo ? "
         "{content:n.getAttribute('data-fixture-'+pseudo.slice(2))||'none'} : computed(n);"
         "const s=document.querySelector('[data-tid=\"sendMessageCommands-send\"]');"
         "s.addEventListener('click',()=>{const ed=document.querySelector('#compose [data-tid=\"ckeditor\"]');"
         # window.fxPost.ids: the element id of each posted copy (null for none); default one copy whose
         # body carries content-<epoch ms>, as live Teams web renders it
         f"const ids=(window.fxPost||{{}}).ids||['content-{POSTED_MID}'];"
         "for(const id of ids){"
         "const it=document.createElement('div');it.setAttribute('data-tid','chat-pane-item');"
         "it.innerHTML='<div class=\"fui-ChatMyMessage\"><div data-tid=\"chat-pane-message\"></div></div>';"
         "const b=it.querySelector('[data-tid=\"chat-pane-message\"]');b.textContent=ed.innerText;if(id)b.id=id;"
         "document.querySelector('[data-tid=\"message-pane-body\"]').appendChild(it);}ed.innerHTML='';});"
         "return true})()")


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), f"no DOM engine: {WHY_NOT}")
class FixtureSendCase(unittest.TestCase):
    text = TEXT
    mentions = ("Ana B",)
    before_stage = ""  # JS run on the fixture before staging (ed = the editor)
    stage_refuses = False  # the stage must exit 1; self.stage_result holds it and nothing is marked staged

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
        if self.before_stage:
            self.assertTrue(self.f.ask({"eval": "(()=>{const ed=document.querySelector('#compose [data-tid=ckeditor]');"
                                                + self.before_stage + ";return true})()"})["value"])
        did = drafts.new("Ann Lee", "staging-hosts", mentions=list(self.mentions))["id"]
        drafts.write(did, text=self.text, claims=CLAIMS, stakeholders=STAKE, docs=[])
        drafts.verify(did, voice="off", reason="test")
        lockd = root / "lock"
        lockd.mkdir()
        mention_args = [arg for name in self.mentions for arg in ("--mention", name)]
        r = subprocess.run([sys.executable, STAGER, "--chat", "Ann Lee", "--thread-id", ANN,
                            "--md", str(drafts.ddir(did) / "draft.md"), *mention_args, "--cdp-port", str(self.f.port)],
                           capture_output=True, text=True, timeout=90,
                           env={**os.environ, "TEAMS_OUTBOX_LOCK": str(lockd)})
        self.stage_result = r
        if self.stage_refuses:
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            return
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

    def edit_fixture(self, edit):
        r = self.f.ask({"eval": "(()=>{const ed=document.querySelector('#compose [data-tid=ckeditor]');"
                              + edit + ";return true})()"})
        self.assertTrue(r["value"], r)

    def check_unstaged_markup(self, edit, **send_options):
        self.edit_fixture(edit)
        r = self.send(**send_options)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("unexpected elements or formatting", r["error"])
        self.assertEqual(self.inputs(), [])
        self.assertEqual(drafts.send_log(), [])

    def replace_editor_fragment(self, selector, sample):
        self.edit_fixture("const sample=document.createElement('template');"
                          f"sample.innerHTML={json.dumps(CKEDITOR[sample])};"
                          f"ed.querySelector('{selector}').replaceWith(sample.content.querySelector('{selector}'))")

    def show_after_press(self, html):
        self.edit_fixture("document.querySelector('[data-tid=sendMessageCommands-send]')"
                          f".addEventListener('click',()=>{{ed.innerHTML={json.dumps(html)}}})")

    def assert_confirmed_send(self):
        r = self.send()
        self.assertEqual((r["exit"], r["sent"], r.get("box_emptied"), r.get("message_shown")),
                         (0, True, True, True), r)
        self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.inputs()), 1)


class SendAgainstFixtureDom(FixtureSendCase):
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

    def test_word_joiner_teams_puts_before_a_mention_still_sends(self):
        # real Teams puts U+2060 (WORD JOINER) before the name inside the mention element; it renders as nothing
        self.edit_fixture("const m=ed.querySelector('[itemtype*=Mention]'); m.textContent='\\u2060'+m.textContent")
        self.assertEqual(self.f.ask({"eval": "document.querySelector('#compose [itemtype*=Mention]')"
                                             ".textContent.charCodeAt(0)"})["value"], 0x2060)
        r = self.send()
        self.assertEqual(r.get("result"), "sent", r)
        self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.inputs()), 1)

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

    def test_ckeditor_list_item_paragraph(self):
        self.replace_editor_fragment("ul", "list")
        self.assert_confirmed_send()

    def test_ckeditor_placeholder_after_send(self):
        self.show_after_press(CKEDITOR["after_send"])
        self.assert_confirmed_send()

    def test_class_alone_does_not_keep_sent_box_nonempty(self):
        self.show_after_press('<p class="fixture-caret"><br></p>')
        self.assert_confirmed_send()

    def test_image_left_after_press_is_unconfirmed(self):
        self.show_after_press('<p><img alt=""></p>')
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "0"}):
            r = self.send()
        self.assertEqual((r["exit"], r["sent"], r.get("box_emptied"), r.get("message_shown")),
                         (3, None, False, True), r)
        self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.inputs()), 1)

    def test_ckeditor_classes_are_refused_on_other_tags(self):
        for name in ("ck-list-bogus-paragraph", "ck-link_selected", "ck-placeholder", "ck-code_selected",
                     "skipProofing"):
            with self.subTest(name=name):
                self.check_unstaged_markup(f"ed.querySelector('li').className={json.dumps(name)}")

    def test_empty_wrapper_and_icon_button_outside_toolbar_pass(self):
        self.edit_fixture("ed.insertAdjacentHTML('afterend',"
                          " '<section><div><span></span></div></section>"
                          "<button aria-label=\"Fixture picker\"><svg><path></path></svg></button>')")
        self.assert_confirmed_send()

    def test_remove_formatting_allows_only_its_label(self):
        self.edit_fixture(
            "ed.insertAdjacentHTML('afterend', '<button data-fixture-tool "
            "aria-label=\"Remove formatting\"><span>Remove</span> <span>formatting</span>"
            "<svg><path></path></svg></button>')"
        )
        self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")
        self.check_unstaged_markup(
            "document.querySelector('[data-fixture-tool] span').textContent='Quoted text'"
        )

    def test_svg_filter_image_in_toolbar_button_refuses(self):
        self.edit_fixture(
            "ed.insertAdjacentHTML('afterend', '<button aria-label=\"Bold\">"
            "<svg><defs><filter><feGaussianBlur stdDeviation=\"1\"></feGaussianBlur></filter></defs>"
            "<path></path></svg></button>')"
        )
        self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")
        self.check_unstaged_markup(
            "document.querySelector('svg filter').innerHTML='<feImage href=\"fixture.svg\"></feImage>'"
        )

    def test_hidden_file_input_with_opacity_or_clip_passes(self):
        attach = "document.querySelector('[data-tid=sendMessageCommands-FilePicker]')"
        for style in ("opacity:0", "position:absolute;width:1px;height:1px;clip:rect(0px, 1px, 1px, 0px)"):
            with self.subTest(style=style):
                html = f'<input type="file" style="{style}">'
                self.edit_fixture(f"{attach}.innerHTML={json.dumps(html)}")
                result = self.send(dry_run=True)
                self.assertEqual(result.get("result"), "dry-run", result)
        self.check_unstaged_markup(f"{attach}.firstElementChild.style.clip='auto'")

    # Q1169: a zoomed window computes the clipped file input's 1px fractional (0.992647px at devicePixelRatio 1.7),
    # like the Tabster dummy in #297. Within 0.1px of 1px (0.9px to 1.1px) passes; every other condition stays strict.
    def clipped_file_input(self, w, h=None, clip=None, position="absolute"):
        h = h or w
        clip = clip or f"rect(0px, {w}, {h}, 0px)"
        html = f'<input type="file" style="position:{position};width:{w};height:{h};clip:{clip}">'
        return f"document.querySelector('[data-tid=sendMessageCommands-FilePicker]').innerHTML={json.dumps(html)}"

    def test_clipped_file_input_at_a_fractional_size_passes(self):
        for w in ("0.9px", "0.95px", "0.992647px", "1.007353px", "1.05px", "1.1px"):
            with self.subTest(w=w):
                self.edit_fixture(self.clipped_file_input(w))
                result = self.send(dry_run=True)
                self.assertEqual(result.get("result"), "dry-run", result)
        self.edit_fixture(self.clipped_file_input("0.992647px", clip="rect(0px, 0px, 0px, 0px)"))
        self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")

    def test_clipped_file_input_at_a_visible_size_or_unclipped_still_refuses(self):
        cases = {
            "0.5px": self.clipped_file_input("0.5px"),
            "0.8px": self.clipped_file_input("0.8px"),
            "1.2px": self.clipped_file_input("1.2px"),
            "2px": self.clipped_file_input("2px"),
            "20px": self.clipped_file_input("20px"),
            "1px wide 20px high": self.clipped_file_input("0.992647px", h="20px"),
            "clip auto": self.clipped_file_input("0.992647px", clip="auto"),
            "clip 20px": self.clipped_file_input("0.992647px", clip="rect(0px, 20px, 20px, 0px)"),
            "clip offset": self.clipped_file_input("0.992647px", clip="rect(1px, 1px, 1px, 0px)"),
            "static": self.clipped_file_input("0.992647px", position="static"),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                try:
                    self.check_unstaged_markup(edit, dry_run=True)
                finally:
                    self.edit_fixture("document.querySelector('[data-tid=sendMessageCommands-FilePicker]').innerHTML=''")

    def select_fixture_files(self, *groups):
        self.edit_fixture(
            "const button=document.querySelector('[data-tid=sendMessageCommands-FilePicker]');"
            "button.replaceChildren();"
            f"for(const names of {json.dumps(groups)}){{"
            "const input=button.appendChild(document.createElement('input'));"
            "input.type='file';input.multiple=true;input.style.opacity='0';"
            "if(names.length)Object.defineProperty(input,'files',"
            "{value:names.map(name=>new File(['fixture video'],name))});}"
        )

    def test_hidden_input_with_selected_file_refuses_without_staged_attachment(self):
        self.select_fixture_files(["demo.mp4"])
        self.check_unstaged_markup("")

    def test_hidden_input_with_selected_file_passes_with_staged_attachment(self):
        self.stage_fixture_attachment("demo.mp4")
        self.select_fixture_files([])
        self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")
        self.select_fixture_files(["demo.mp4"])
        self.remove_file_well_after_press()
        self.assert_confirmed_send()

    def test_hidden_inputs_cannot_select_unstaged_or_extra_files(self):
        self.stage_fixture_attachment("demo.mp4")
        for groups in ((["other.mp4"],), (["demo.mp4", "other.mp4"],),
                       (["demo.mp4", "demo.mp4"],), (["demo.mp4"], ["demo.mp4"])):
            with self.subTest(groups=groups):
                self.select_fixture_files(*groups)
                self.check_unstaged_markup("", dry_run=True)

    def test_formatting_button_icon_font_passes_but_text_refuses(self):
        self.edit_fixture(
            "ed.insertAdjacentHTML('afterend', '<button aria-label=\"Bold\">"
            "<span data-fixture-before=\"&quot;\ue8d4&quot;\">\ue8d4</span></button>')"
        )
        result = self.send(dry_run=True)
        self.assertEqual(result.get("result"), "dry-run", result)
        self.check_unstaged_markup(
            "document.querySelector('button[aria-label=Bold] span').append('Extra text')"
        )

    def test_outside_refusal_reports_tag_and_role_without_user_values(self):
        self.edit_fixture(
            "ed.insertAdjacentHTML('afterend', '<section><div role=\"searchbox FixtureRole\" "
            "aria-label=\"Fixture name\">Fixture private text</div></section>')"
        )
        result = self.send()
        self.assertEqual((result["exit"], result["sent"], self.inputs()), (1, False, []), result)
        self.assertIn("content outside the editor (tag div, role searchbox)", result["error"])
        self.assertNotIn("Fixture", result["error"])

    def test_outside_refusal_uses_generic_tag_for_unknown_namespace_element(self):
        self.edit_fixture(
            "const node=document.createElementNS('urn:fixture','fixtureName');"
            "node.setAttribute('role','img');ed.after(node)"
        )
        result = self.send()
        self.assertEqual((result["exit"], result["sent"], self.inputs()), (1, False, []), result)
        self.assertIn("content outside the editor (tag element, role img)", result["error"])
        self.assertNotIn("fixtureName", result["error"])

    def test_toolbar_button_with_content_refuses(self):
        self.check_unstaged_markup(
            "ed.insertAdjacentHTML('afterend', '<div role=\"toolbar\"><button>Fixture content</button></div>')"
        )

    def test_file_inside_button_refuses(self):
        self.check_unstaged_markup(
            "document.querySelector('[data-tid=sendMessageCommands-FilePicker]')"
            ".appendChild(document.createElement('img'))"
        )

    def test_real_content_in_known_button_refuses(self):
        attach = "document.querySelector('[data-tid=sendMessageCommands-FilePicker]')"
        for html in ('<input type="file">', '<input type="text" hidden>', '<div role="searchbox"></div>',
                     '<iframe></iframe>', '<video></video>', '<canvas></canvas>',
                     '<div role="img"></div>',
                     '<i data-fixture-before="&quot;Extra text&quot;"></i>'):
            with self.subTest(html=html):
                try:
                    self.check_unstaged_markup(f"{attach}.innerHTML={json.dumps(html)}", dry_run=True)
                finally:
                    self.edit_fixture(f"{attach}.innerHTML=''")
        self.check_unstaged_markup(
            f"const slot={attach}.appendChild(document.createElement('span'));"
            "slot.attachShadow({mode:'open'}).append(document.createElement('input'))"
        )

    def test_ordinary_attach_and_send_button_markup_passes(self):
        selectors = {
            "attach": "[data-tid=sendMessageCommands-FilePicker]",
            "send": "[data-tid=sendMessageCommands-send]",
        }
        cases = (
            ("attach", '<svg><path></path></svg><input type="file" hidden>'),
            ("attach", '<div style="display:none"><input type="file"></div>'),
            ("attach", '<svg><title>Attach</title><path></path></svg>'),
            ("attach", '<svg><use href="#fixture-icon"></use></svg>'),
            ("attach", '<svg><defs><clipPath id="fixture-icon"><path></path></clipPath></defs></svg>'),
            ("send", '<div>Send</div>'),
            ("send", '<span><svg><path></path></svg></span><span>Send</span>'),
            ("send", '<i></i>'),
            ("send", '<svg role="img"><path></path></svg>'),
        )
        for button, html in cases:
            with self.subTest(button=button, html=html):
                target = f"document.querySelector('{selectors[button]}')"
                self.edit_fixture(f"{target}.innerHTML={json.dumps(html)}")
                try:
                    r = self.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                    self.assertEqual(self.inputs(), [])
                finally:
                    self.edit_fixture(f"{target}.innerHTML=''")
        self.assert_confirmed_send()

    def test_ordinary_toolbar_icons_and_empty_pseudo_content_pass(self):
        cases = (
            '<div role="toolbar"><button aria-label="Bold"><svg><g><path></path></g></svg></button></div>',
            '<button aria-label="Emoji"><svg role="img"><path></path></svg></button>',
            '<button aria-label="Emoji"><span data-fixture-before="&quot;\ue8d4&quot;"></span></button>',
            '<button aria-label="Clear all formatting"><svg><path></path></svg></button>',
            '<button aria-label="Remove formatting"><svg><path></path></svg></button>',
            '<div data-fixture-before="&quot;&quot;"></div>',
            '<div data-fixture-before="&quot; &quot;"></div>',
            '<div data-fixture-after="&quot;\u200b&quot;"></div>',
            '<div data-fixture-before="&quot;&quot; / &quot;&quot;"></div>',
        )
        for html in cases:
            with self.subTest(html=html):
                self.edit_fixture("const box=document.createElement('div');box.dataset.fixtureControl='';"
                                  f"box.innerHTML={json.dumps(html)};ed.after(box)")
                try:
                    r = self.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                    self.assertEqual(self.inputs(), [])
                finally:
                    self.edit_fixture("document.querySelector('[data-fixture-control]').remove()")
        self.assert_confirmed_send()

    def test_gradient_decoration_passes_on_footer_wrapper_and_send(self):
        for selector in ("#compose", ".fixture-compose-actions", "[data-tid=sendMessageCommands-send]"):
            with self.subTest(selector=selector):
                target = f"document.querySelector('{selector}')"
                self.edit_fixture(f"{target}.style.backgroundImage='linear-gradient(red, blue)'")
                try:
                    r = self.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                    self.assertEqual(self.inputs(), [])
                finally:
                    self.edit_fixture(f"{target}.style.removeProperty('background-image')")
        self.assert_confirmed_send()

    def test_send_confirms_when_button_gains_normal_decoration(self):
        self.edit_fixture(
            "document.querySelector('[data-tid=sendMessageCommands-send]').addEventListener('click', function(){"
            "this.innerHTML='<svg role=\"img\"><title>Sent</title><path></path></svg>';"
            "this.style.backgroundImage='linear-gradient(red, blue)'})"
        )
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "0"}):
            self.assert_confirmed_send()

    def stage_fixture_attachment(self, name):
        path = Path(self.tmp.name) / name
        path.write_bytes(b"fixture video")
        m = drafts.load(self.did)
        m["pages"] = [str(path)]
        drafts.save(m)
        drafts.verify(self.did, voice="off", reason="test")
        m = drafts.load(self.did)
        m["staged_hash"] = m["verified_hash"]
        drafts.save(m)
        html = (
            '<div data-tid="file-well"><div data-tid="file-preview-root">'
            f'<div role="group" data-tid="file-chiclet-{name}" aria-label="100 % uploaded of {name}">'
            '<button data-tid="file-chiclet-close"></button></div></div></div>'
        )
        self.edit_fixture("document.querySelector('[data-tid=file-well]')?.remove();"
                          f"ed.insertAdjacentHTML('afterend',{json.dumps(html)})")

    def remove_file_well_after_press(self):
        self.edit_fixture(
            "document.querySelector('[data-tid=sendMessageCommands-send]').addEventListener('click',"
            "()=>document.querySelector('[data-tid=file-well]').remove())"
        )

    def test_video_chip_filename_can_contain_remove(self):
        for name in ("demo.mp4", "remove-old-rows.mp4"):
            with self.subTest(name=name):
                self.stage_fixture_attachment(name)
                r = self.send(dry_run=True)
                self.assertEqual(r.get("result"), "dry-run", r)
                self.assertEqual(self.inputs(), [])
        self.remove_file_well_after_press()
        self.assert_confirmed_send()

    def test_outside_content_without_dom_text_refuses(self):
        cases = {
            "background image": '<div style="background-image:url(fixture.png)"></div>',
            "before text": '<div data-fixture-before="&quot;Fixture note&quot;"></div>',
            "after text on button icon": '<button><span data-fixture-after="&quot;Fixture note&quot;"></span></button>',
            "image role": '<div role="img" aria-label="Fixture image"></div>',
            "field role": '<div role="searchbox"></div>',
            "remove label": '<div role="group" aria-label="fixture.pdf"><button aria-label="Remove attachment">'
                            '<svg><path></path></svg></button></div>',
            "remove data-tid counted as a chip": '<button data-tid="remove-attachment"></button>',
            "open shadow root": '<button><span data-shadow-fixture></span></button>',
        }
        for name, html in cases.items():
            with self.subTest(name=name):
                self.edit_fixture("const box=document.createElement('div');box.dataset.fixturePayload='';"
                                  f"box.innerHTML={json.dumps(html)};ed.after(box);"
                                  "box.querySelector('[data-shadow-fixture]')?.attachShadow({mode:'open'});")
                try:
                    self.check_unstaged_markup("", dry_run=True)
                finally:
                    self.edit_fixture("document.querySelector('[data-fixture-payload]').remove()")
        self.assert_confirmed_send()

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


class SelectedLinkAgainstFixtureDom(FixtureSendCase):
    text = "see [the runbook](https://example.com/rb)\n"
    mentions = ()

    def test_ckeditor_selected_link_at_end(self):
        self.replace_editor_fragment("p", "link_at_end")
        self.assert_confirmed_send()


class FencedCodeAgainstFixtureDom(FixtureSendCase):
    text = "Example with a code block and `inline` code.\n\n```\nrun example\n```\n"
    mentions = ()

    def test_ckeditor_language_class_passes_only_on_fenced_code(self):
        for edit in ("ed.querySelector('p code').className='language-plaintext'",
                     "ed.querySelector('pre').className='language-plaintext'",
                     "ed.querySelector('pre code').className='language-plaintext language-extra'",
                     "ed.querySelector('pre code').className='language-plaintext fixture-highlight'"):
            with self.subTest(edit=edit):
                try:
                    r = self.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                    self.edit_fixture(edit)
                    r = self.send()
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn("unexpected elements or formatting", r["error"])
                    self.assertEqual(self.inputs(), [])
                finally:
                    self.edit_fixture("ed.querySelectorAll('pre,code').forEach(n=>n.removeAttribute('class'))")
        self.edit_fixture("ed.querySelector('pre code').className='language-plaintext'")
        self.assert_confirmed_send()


class InlineCodeClassesAgainstFixtureDom(FixtureSendCase):
    """The editor's own classes on inline code: Teams desktop puts skipProofing on every inline code span (read
    from a live compose box, 2026-12), and CKEditor marks the one holding the caret with ck-code_selected (as it
    marks a link with ck-link_selected). Only those, only on inline code, pass; anything else still refuses."""
    text = "run `example`\n"
    mentions = ()

    def test_teams_desktop_skip_proofing_on_inline_code_sends(self):
        self.edit_fixture("ed.querySelector('p code').className='skipProofing'")
        self.assert_confirmed_send()

    def test_ckeditor_selected_code_at_end_sends(self):
        self.replace_editor_fragment("p", "code_at_end")
        self.assert_confirmed_send()

    def test_both_editor_classes_on_inline_code_send(self):
        self.edit_fixture("ed.querySelector('p code').className='skipProofing ck-code_selected'")
        self.assert_confirmed_send()

    def test_other_classes_on_inline_code_still_refuse(self):
        for name in ("fixture-highlight", "skipProofing fixture-highlight", "ck-code_selected fixture-highlight",
                     "ck-link_selected", "skipproofing", "skipProofing-extra",
                     "ck-code_selected ck-code_selected-extra"):
            with self.subTest(name=name):
                try:
                    self.check_unstaged_markup(f"ed.querySelector('p code').className={json.dumps(name)}")
                finally:
                    self.edit_fixture("ed.querySelector('p code').removeAttribute('class')")

    def test_code_classes_on_other_tags_refuse(self):
        for name in ("skipProofing", "ck-code_selected"):
            for edit in (f"ed.querySelector('p').className={json.dumps(name)}",
                         f"const s=document.createElement('span');s.className={json.dumps(name)};"
                         "ed.querySelector('p code').replaceWith(s);s.textContent='example'"):
                with self.subTest(edit=edit):
                    try:
                        self.check_unstaged_markup(edit)
                    finally:
                        self.edit_fixture("ed.innerHTML='<p>run <code>example</code></p>'")
                        self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")


class InlineCodeClassesInFencedBlockAgainstFixtureDom(FixtureSendCase):
    text = "Example with a code block.\n\n```\nrun example\n```\n"
    mentions = ()

    def test_code_classes_inside_a_code_block_refuse(self):
        for name in ("skipProofing", "ck-code_selected", "language-plaintext skipProofing"):
            with self.subTest(name=name):
                try:
                    self.check_unstaged_markup(f"ed.querySelector('pre code').className={json.dumps(name)}")
                finally:
                    self.edit_fixture("ed.querySelector('pre code').removeAttribute('class')")


# Teams web's own code block (shape as reported from live Teams web): a <pre> with its language and skipProofing
# classes, an itemid and spellcheck="false" around a bare <code>; line breaks are <br> and runs of spaces use nbsp.
TEAMS_CODE_BLOCK = (
    "const p=ed.querySelector('pre'), c=p.querySelector('code');"
    "const lines=c.textContent.split('\\n'); c.textContent='';"
    "lines.forEach((line,i)=>{if(i)c.append(document.createElement('br'));"
    "if(line)c.append(line.replace(/  /g,'\\u00a0 ').replace(/^ /,'\\u00a0'))});"
    "p.setAttribute('class','language-plaintext skipProofing');"
    "p.setAttribute('itemid','codeBlockEditor-00000000-0000-4000-8000-000000000000');"
    "p.setAttribute('spellcheck','false')")


class TeamsCodeBlockAgainstFixtureDom(FixtureSendCase):
    text = "Example with a code block.\n\n```\ndef f(x):\n    return x  +  1\n\n\tif x < 2 & y:\ndone\n```\n"
    mentions = ()

    def setUp(self):
        super().setUp()
        self.edit_fixture(TEAMS_CODE_BLOCK)
        self.clean = self.f.ask({"eval": "document.querySelector('#compose [data-tid=ckeditor]').innerHTML"})["value"]

    def refuses(self, cases, reason):
        for name, edit in cases.items():
            with self.subTest(name=name):
                try:
                    self.edit_fixture("const p=ed.querySelector('pre'), c=p.querySelector('code');" + edit)
                    r = self.send()
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn(reason, r["error"])
                    self.assertEqual(self.inputs(), [])
                    self.assertEqual(drafts.send_log(), [])
                finally:
                    self.edit_fixture(f"ed.innerHTML={json.dumps(self.clean)}")
                    self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")

    def test_teams_own_code_block_sends(self):
        self.assertIn("<br>", self.clean)
        self.assertIn("&nbsp;", self.clean)
        self.assert_confirmed_send()

    def test_another_language_passes(self):
        self.edit_fixture("ed.querySelector('pre').className='skipProofing language-c#'")
        self.assert_confirmed_send()

    def test_changed_code_text_refuses(self):
        self.refuses({
            "changed character": "c.firstChild.data='def g(x):'",
            "dropped line": "c.lastChild.previousSibling.remove(); c.lastChild.remove()",
            "dropped blank line": "[...c.querySelectorAll('br')].find(b=>b.nextSibling?.localName==='br').remove()",
            "joined lines": "c.querySelector('br').remove()",
            "extra line break": "c.append(document.createElement('br'))",
            "lost indent": "const t=c.childNodes[2]; t.data=t.data.replace(/^[\\s\\u00a0]+/,'')",
            "shorter indent": "const t=c.childNodes[2]; t.data=t.data.slice(1)",
            "space run collapsed": "const t=c.childNodes[2]; t.data=t.data.replace(/[ \\u00a0]{2}\\+/,' +')",
            "added zero width space": "c.firstChild.data+='\\u200b'",
        }, "code block 1 differs")

    def test_other_shapes_on_the_code_block_refuse(self):
        self.refuses({
            "extra class on pre": "p.classList.add('fixture-highlight')",
            "no skipProofing": "p.className='language-plaintext'",
            "no language": "p.className='skipProofing'",
            "a class that is no language": "p.className='skipProofing fixture-highlight'",
            "two languages": "p.className='language-plaintext language-extra'",
            "other case": "p.className='language-plaintext skipproofing'",
            "another attribute": "p.setAttribute('data-fixture','1')",
            "title": "p.title='fixture'",
            "no itemid": "p.removeAttribute('itemid')",
            "other itemid": "p.setAttribute('itemid','fixture')",
            "other case itemid": "p.setAttribute('itemid',p.getAttribute('itemid').toUpperCase())",
            "no spellcheck": "p.removeAttribute('spellcheck')",
            "spellcheck true": "p.setAttribute('spellcheck','true')",
            "class on code": "c.className='language-plaintext'",
            "attribute on code": "c.setAttribute('data-fixture','1')",
            "attribute on br": "c.querySelector('br').setAttribute('data-fixture','1')",
            "span in code": "c.append(document.createElement('span'))",
            "link in code": "const a=document.createElement('a'); a.href='https://example.com/x';"
                            "a.append(c.firstChild); c.prepend(a)",
            "link without href": "const a=document.createElement('a'); a.append(c.firstChild); c.prepend(a)",
            "script in code": "c.append(document.createElement('script'))",
            "text beside code": "p.append(' ')",
            "second code": "p.append(document.createElement('code'))",
        }, "unexpected elements or formatting")

    def test_elements_in_a_bare_pre_refuse(self):
        # a block element shows as its own line, which the code text would not see
        bare = "[...p.attributes].forEach(a=>p.removeAttribute(a.name)); c.textContent=c.textContent;"
        self.refuses({tag: bare + f"const x=document.createElement('{tag}'); x.append(c.firstChild); c.prepend(x)"
                      for tag in ("div", "p", "span")}, "element in pre")

    def test_attributes_on_a_bare_pre_refuse(self):
        self.refuses({
            "attribute": "[...p.attributes].forEach(a=>p.removeAttribute(a.name)); p.setAttribute('data-fixture','1')",
            "spellcheck alone": "p.removeAttribute('class'); p.removeAttribute('itemid')",
        }, "unexpected elements or formatting")


class PostedMessageIdAgainstFixtureDom(FixtureSendCase):
    """The confirm step proves the send by Teams' own message id: exactly one new message of yours, read as the
    draft, whose body is content-<n> and which is your last message. Then mid is n."""

    def post(self, *ids):
        self.assertTrue(self.f.ask({"eval": f"(()=>{{window.fxPost={{ids:{json.dumps(list(ids))}}};"
                                            "return true})()"})["value"])

    def add_own_copy(self, element_id):
        # an earlier message of yours with the same text as the draft, there before the press
        self.edit_fixture("const it=document.createElement('div');it.setAttribute('data-tid','chat-pane-item');"
                          "it.innerHTML='<div class=\"fui-ChatMyMessage\"><div data-tid=\"chat-pane-message\">"
                          "</div></div>';const b=it.querySelector('[data-tid=chat-pane-message]');"
                          f"b.textContent=ed.innerText;const id={json.dumps(element_id)};if(id)b.id=id;"
                          "document.querySelector('[data-tid=message-pane-body]').appendChild(it)")

    def raw_send(self):
        """The sender's own last stdout line, without the drafts.send wrapper's exit/result check."""
        argv = [sys.executable, SENDER, self.did, "--approved-by", "Test Approver", "--approval-words", "send it",
                "--decision-id", "D-1", "--expect-hash", drafts.content_hash(drafts.load(self.did)),
                "--expect-thread-id", ANN, "--cdp-port", str(self.f.port)]
        p = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                           env={**os.environ, "TEAMS_OUTBOX_LOCK": str(Path(self.tmp.name) / "lock")})
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(p.returncode, out.get("exit", 0), (p.stderr, out))
        return p.returncode, out

    def presses(self):
        return sum(p.get("type") == "mousePressed" for _, p in self.inputs())

    def test_one_copy_gives_its_message_id(self):
        r = self.send()
        self.assertEqual((r["exit"], r["ok"], r["result"], r["sent"], r["mid"]),
                         (0, True, "sent", True, POSTED_MID), r)
        self.assertTrue(r["box_emptied"] and r["message_shown"], r)
        self.assertEqual(set(r), RECEIPT_FIELDS)
        self.assertEqual(self.presses(), 1)
        self.assertEqual([(x["event"], x.get("mid")) for x in drafts.send_log()],
                         [("attempt", None), ("sent", POSTED_MID)])

    def test_two_copies_exit_3_with_the_count_and_no_id(self):
        self.post("content-1765400000201", "content-1765400000202")
        code, out = self.raw_send()
        self.assertEqual((code, out["ok"], out["sent"], out["mid"]), (3, False, True, None), out)
        self.assertIn("posted 2 copies", out["error"])
        self.assertEqual(self.presses(), 1)
        self.assertEqual([x["event"] for x in drafts.send_log()], ["attempt", "unconfirmed"])

    def test_two_copies_through_drafts_send_exit_3(self):
        self.post("content-1765400000201", "content-1765400000202")
        r = self.send()
        self.assertEqual((r["exit"], r["ok"], r["sent"], r.get("mid")), (3, False, True, None), r)
        self.assertIn("posted 2 copies", r["error"])
        self.assertEqual(self.presses(), 1)

    def test_two_copies_without_ids_exit_3(self):
        self.post(None, None)
        code, out = self.raw_send()
        self.assertEqual((code, out["sent"], out["mid"]), (3, True, None), out)
        self.assertIn("posted 2 copies", out["error"])
        self.assertEqual(self.presses(), 1)

    def test_an_identical_message_already_there_does_not_count(self):
        for stale in ("content-1765300000999", None):
            with self.subTest(stale=stale):
                fresh = PostedMessageIdAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.add_own_copy(stale)
                    r = fresh.send()
                    self.assertEqual((r["exit"], r["result"], r["sent"], r["mid"]), (0, "sent", True, POSTED_MID), r)
                    self.assertEqual(fresh.presses(), 1)
                finally:
                    fresh.tearDown()

    def test_only_the_stale_identical_message_is_unconfirmed(self):
        self.add_own_copy("content-1765300000999")
        self.post()  # the press posts nothing
        with patch.dict(os.environ, {"WHOSAID_SENDER_CONFIRM": "0"}):
            r = self.send()
        self.assertEqual((r["exit"], r["sent"], r.get("message_shown"), r.get("mid")), (3, None, False, None), r)
        self.assertEqual(self.presses(), 1)

    def test_a_message_without_a_parseable_id_is_sent_with_mid_null(self):
        # the control case (digits) proves the id path; the others keep the old result: sent, mid null
        for element_id, mid in ((f"content-{POSTED_MID}", POSTED_MID), (None, None), ("content-abc", None),
                                ("content-", None), ("content-12x", None)):
            with self.subTest(element_id=element_id):
                fresh = PostedMessageIdAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.post(element_id)
                    r = fresh.send()
                    self.assertEqual((r["exit"], r["result"], r["sent"], r["mid"]), (0, "sent", True, mid), r)
                    self.assertEqual(set(r), RECEIPT_FIELDS)
                    self.assertEqual(fresh.presses(), 1)
                finally:
                    fresh.tearDown()


# The live Teams compose footer's layout, rebuilt by hand from a structure-only probe (tags, data-tid values,
# inline styles; no text): the editor sits inside message-pane-footer with a gutter, a formatting toolbar,
# helper elements beside it in its viewport, and a bottom toolbar holding the hint text and the Send button.
TEAMS_FOOTER = r"""
const ap=(parent,html)=>{parent.insertAdjacentHTML('beforeend',html);return parent.lastElementChild;};
const compose=document.getElementById('compose');
const send=compose.querySelector('[data-tid=sendMessageCommands-send]');
const pick=compose.querySelector('[data-tid=sendMessageCommands-FilePicker]');
const footer=ap(compose,'<div data-tid="message-pane-footer"></div>');
const inner=ap(footer,'<div data-tid="chat-pane-compose-message-footer"></div>');
ap(inner,'<div style="width: 0px;"></div>');
const gutter=ap(inner,'<div data-tid="chat-pane-gutter-box"><div></div><div><div data-fixture="avatar"></div></div></div>');
const main=ap(inner,'<div></div>');
const top=ap(ap(main,'<div></div>'),'<div></div>');
ap(top,'<div></div>');
const column=ap(ap(top,'<div></div>'),'<div></div>');
ap(column,'<div data-tid="simplified-formatting-toolbar"><div><div>'+
  '<button data-tid="newMessageCommands-InsertHyperlink" aria-label="Insert link"><svg viewBox="0 0 8 8"><path d="M0 0"/></svg></button>'+
  '<div></div><div style="visibility: hidden;"><button data-tid="newMessageCommands-more-options" aria-label="More options">'+
  '<svg viewBox="0 0 8 8"><path d="M0 0"/></svg></button></div></div><div></div></div></div>');
const viewport=ap(ap(column,'<div></div>'),'<div data-tid="compose-editor-viewport"></div>');
viewport.append(ed);
ed.setAttribute('style','overflow:hidden;');
ap(viewport,'<editor-critique-card></editor-critique-card>');
ap(viewport,'<editor-undo-card></editor-undo-card>');
ap(viewport,'<div><style>.fixture-squiggle{color:inherit}</style></div>');
ap(viewport,'<editor-squiggler-0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d></editor-squiggler-0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d>');
const hidden='width: 0px; height: 0px; color: transparent; background: none; overflow: hidden; pointer-events: none;';
ap(viewport,'<editor-aria-handler><div style="'+hidden+'">Fixture announcement</div><div style="'+hidden+'"></div></editor-aria-handler>');
const bottom=ap(main,'<div data-tid="simplified-compose-bottom-toolbar"></div>');
ap(bottom,'<div><div><div data-fixture="hint">Shift+Enter starts a new line.</div><div style="visibility: hidden;">'+
  '<button data-tid="newMessageCommands-more-options" aria-label="More options"><svg viewBox="0 0 8 8"><path d="M0 0"/></svg></button>'+
  '</div></div><div></div></div>');
const tools=ap(bottom,'<div></div>');
tools.append(pick);
const sendBox=ap(ap(bottom,'<div><div></div></div>'),'<div></div>');
sendBox.append(send);
ap(sendBox,'<div></div>');
gutter.querySelector('[data-fixture=avatar]').style.backgroundImage='url("https://example.com/avatar.png")';
"""


class LiveTeamsFooterAgainstFixtureDom(FixtureSendCase):
    """The compose footer as the live Teams web app lays it out: its chrome is not draft content."""

    def setUp(self):
        super().setUp()
        self.edit_fixture(TEAMS_FOOTER)
        self.assertTrue(self.f.ask({"eval": "!!document.querySelector('[data-tid=message-pane-footer] "
                                            "[data-tid=compose-editor-viewport] > [data-tid=ckeditor]')"})["value"])

    def refuses(self, edit, why):
        self.edit_fixture(edit)
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn(why, r["error"])
        self.assertNotIn("Fixture", r["error"])
        self.assertEqual(self.inputs(), [])

    def test_dry_run_passes_with_the_live_footer(self):
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)
        self.assertEqual(self.inputs(), [])

    def test_send_confirms_with_the_live_footer(self):
        self.assert_confirmed_send()

    def test_each_piece_of_chrome_alone_passes(self):
        # one at a time on the plain fixture: the toolbar hint, the gutter avatar, the editor's own style
        pieces = {
            "toolbar hint": "ed.insertAdjacentHTML('afterend','<div data-tid=\"simplified-compose-bottom-toolbar\">"
                            "<div><div>Shift+Enter starts a new line.</div></div></div>')",
            "gutter avatar": "ed.insertAdjacentHTML('afterend','<div data-tid=\"chat-pane-gutter-box\"><div>"
                             "<div style=\"background-image:url(https://example.com/a.png)\"></div></div></div>')",
            "editor overflow": "ed.setAttribute('style','overflow: hidden')",
        }
        for name, edit in pieces.items():
            with self.subTest(name):
                fresh = FixtureSendCase("run")
                fresh.setUp()
                try:
                    fresh.edit_fixture(edit)
                    r = fresh.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                finally:
                    fresh.tearDown()

    def test_real_text_outside_the_editor_still_refuses(self):
        cases = {
            "text beside the editor": ("viewport_text", "document.querySelector('[data-tid=compose-editor-viewport]')"
                                       ".insertAdjacentHTML('beforeend','<div>Fixture leftover text</div>')",
                                       "in compose-editor-viewport"),
            "text in the gutter": ("gutter_text", "document.querySelector('[data-fixture=avatar]').textContent="
                                   "'Fixture leftover text'", "in chat-pane-gutter-box"),
            "text in the formatting toolbar": ("fmt_text", "document.querySelector("
                                               "'[data-tid=simplified-formatting-toolbar] > div > div > div')"
                                               ".textContent='Fixture leftover text'",
                                               "in simplified-formatting-toolbar"),
            "picture in the bottom toolbar": ("bottom_pic", "document.querySelector('[data-fixture=hint]').style"
                                              ".backgroundImage='url(https://example.com/x.png)'",
                                              "in simplified-compose-bottom-toolbar"),
            "image in the bottom toolbar": ("bottom_img", "document.querySelector('[data-fixture=hint]')"
                                            ".append(document.createElement('img'))",
                                            "in simplified-compose-bottom-toolbar"),
            "text in a card": ("card_text", "document.querySelector('editor-critique-card').textContent="
                               "'Fixture leftover text'", "in compose-editor-viewport"),
            "image in the screen-reader region": ("aria_img", "document.querySelector('editor-aria-handler div')"
                                                  ".append(document.createElement('img'))",
                                                  "in compose-editor-viewport"),
            "unknown element beside the editor": ("other_el", "document.querySelector("
                                                  "'[data-tid=compose-editor-viewport]').append("
                                                  "document.createElement('editor-quote-card'))",
                                                  "in compose-editor-viewport"),
            "text before the footer": ("pre_text", "document.querySelector('[data-tid=chat-pane-compose-message-footer]')"
                                       ".insertAdjacentHTML('afterbegin','<div>Fixture leftover text</div>')",
                                       "in chat-pane-compose-message-footer"),
        }
        for name, (_, edit, where) in cases.items():
            with self.subTest(name):
                fresh = LiveTeamsFooterAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.refuses(edit, "content outside the editor")
                    r = fresh.send(dry_run=True)
                    self.assertIn(where, r["error"])
                finally:
                    fresh.tearDown()

    def test_any_other_style_on_the_editor_still_refuses(self):
        for style in ("overflow:hidden;font-weight:bold", "color:red", "overflow:visible"):
            with self.subTest(style):
                fresh = LiveTeamsFooterAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.refuses(f"ed.setAttribute('style',{json.dumps(style)})", "styled div")
                finally:
                    fresh.tearDown()

    def test_a_style_on_a_box_inside_the_editor_still_refuses(self):
        self.refuses("ed.querySelector('p').setAttribute('style','overflow:hidden')", "styled p")



# Teams web as of 2026-12 (structure from a read-only probe, no text): each toolbar button's icon is a plain div
# holding a span role=img that holds only the svg, and a hint block (a button plus a text span) sits after the
# compose column, outside the bottom toolbar. Two layouts: the formatting toolbar expanded (newMessageCommands-*)
# and collapsed (sendMessageCommands-*, no bottom toolbar; a text box sits beside the send button).
ICON_JS = r"""
const ICON='<div class="fx-i"><span role="img" class="fx-i"><svg role="presentation" viewBox="0 0 8 8">'+
  '<path d="M0 0"/><path d="M0 0" style="display: none;"/></svg></span></div>';
const iconize=b=>{b.innerHTML=ICON;};
const HINT_SPANS='<div><div><span>Shift + Enter</span><span>starts a new line.</span></div></div>';
const HINT='<div><div><button aria-label="Select Shift+Enter to open settings">Shift+Enter</button>'+
  '<span>starts a new line</span></div></div>';
"""

ICON_FOOTER = TEAMS_FOOTER + ICON_JS + r"""
document.querySelectorAll('[data-tid=message-pane-footer] button').forEach(iconize);
ap(document.querySelector('[data-tid=simplified-formatting-toolbar]'),'<div role="toolbar">'+
  '<button data-tid="newMessageCommands-discard-draft" aria-label="Discard draft">'+ICON+'</button></div>');
send.nextElementSibling.textContent='Send';
// hidden placeholders in the formatting toolbar, as live: unlabeled, visibility hidden, icon only
ap(document.querySelector('[data-tid=simplified-formatting-toolbar] > div > div'),
  '<button data-tid="newMessageCommands-RemoveFormat" style="visibility: hidden;">'+ICON+'</button>'+
  '<button data-tid="newMessageCommands-RemoveColumnRow" style="visibility: hidden;"><div>'+
  '<svg viewBox="0 0 8 8" style="display: none;"><path d="M0 0"/></svg><svg viewBox="0 0 8 8"><path d="M0 0"/></svg>'+
  '</div></button>');
for (const [tid,label] of [['expand-compose','Hide formatting options'],['UnifiedFunPicker','Emoji'],
    ['popup-semo','Loop components'],['message-extension-flyout-command','Actions and apps']]) {
  pick.insertAdjacentHTML('beforebegin','<button data-tid="newMessageCommands-'+tid+'" aria-label="'+label+'">'+ICON+'</button>');
}
ap(inner,HINT_SPANS);
"""

COLLAPSED_FOOTER = ICON_JS + r"""
const ap=(parent,html)=>{parent.insertAdjacentHTML('beforeend',html);return parent.lastElementChild;};
const compose=document.getElementById('compose');
const send=compose.querySelector('[data-tid=sendMessageCommands-send]');
compose.querySelector('[data-tid=sendMessageCommands-FilePicker]').remove();
const footer=ap(compose,'<div data-tid="message-pane-footer"></div>');
const inner=ap(footer,'<div data-tid="chat-pane-compose-message-footer"></div>');
ap(inner,'<div style="width: 0px;"></div>');
ap(inner,'<div data-tid="chat-pane-gutter-box"></div>');
const column=ap(ap(ap(inner,'<div></div>'),'<div></div>'),'<div></div>');
ap(column,'<div></div>');
const row=ap(ap(column,'<div></div>'),'<div></div>');
ap(ap(row,'<div></div>'),'<div data-tid="compose-editor-viewport"></div>').append(ed);
ed.setAttribute('style','overflow:hidden;');
const bar=ap(row,'<div></div>');
ap(bar,'<div role="toolbar"><button data-tid="sendMessageCommands-expand-compose" aria-label="Show formatting options">'+
  ICON+'</button><div><button data-tid="sendMessageCommands-UnifiedFunPicker" role="button" aria-label="Emoji">'+
  ICON+'</button></div></div>');
const sendBox=ap(ap(bar,'<div role="toolbar"><div></div></div>'),'<div></div>');
iconize(send);
sendBox.append(send);
ap(sendBox,'<div>Send</div>');
ap(inner,HINT);
"""

# A Tabster focus dummy exactly as Fluent's focus library builds one (microsoft/tabster src/DummyInput.ts,
# DummyInput constructor): an empty <i> with tabindex, role=none, data-tabster-dummy, aria-hidden and a 1px fixed,
# near-transparent style. Tabster moves these next to the focused region, so with a page attached one can sit in
# the gutter (#287: "content outside the editor (tag i, role none, in chat-pane-gutter-box)").
TABSTER_DUMMY = (r"const dummy=()=>{const i=document.createElement('i');i.tabIndex=0;i.setAttribute('role','none');"
                 r"i.setAttribute('data-tabster-dummy','');i.setAttribute('aria-hidden','true');const s=i.style;"
                 r"s.position='fixed';s.width=s.height='1px';s.opacity='0.001';s.zIndex='-1';"
                 r"s.setProperty('content-visibility','hidden');s.top='0px';s.left='0px';return i;};"
                 r"const gutter=document.querySelector('[data-tid=chat-pane-gutter-box]');")


class TabsterDummyInFooterAgainstFixtureDom(LiveTeamsFooterAgainstFixtureDom):
    """#287 (page drafts): Teams' focus library puts empty <i> focus dummies in the compose footer. Only that exact
    shape passes; an <i> with anything more (text, a child, a class, a picture, another role or attribute) refuses."""

    def test_a_tabster_dummy_in_the_gutter_passes(self):
        self.edit_fixture(TABSTER_DUMMY + "gutter.prepend(dummy());gutter.append(dummy())")
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)
        self.assertEqual(self.inputs(), [])

    def test_a_tabster_dummy_in_the_gutter_sends(self):
        self.edit_fixture(TABSTER_DUMMY + "gutter.prepend(dummy())")
        self.assert_confirmed_send()

    def test_tabster_dummies_beside_toolbars_and_send_pass(self):
        self.edit_fixture(TABSTER_DUMMY + "document.querySelector('[data-tid=simplified-formatting-toolbar]')"
                          ".prepend(dummy());const b=document.querySelector('[data-tid=simplified-compose-bottom-toolbar]');"
                          "b.prepend(dummy());b.append(dummy());const v=dummy();v.tabIndex=-1;"
                          "document.querySelector('[data-tid=chat-pane-compose-message-footer]').append(v)")
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)

    def test_dummy_look_alikes_still_refuse(self):
        why = "content outside the editor (tag i"
        cases = {
            "text": "d.textContent='Fixture leftover text'",
            "blank text": "d.textContent=' '",
            "a child": "d.append(document.createElement('span'))",
            "a class": "d.className='fixture-icon'",
            "a picture": "d.style.backgroundImage='url(\"https://example.com/i.png\")'",
            "generated text": "d.setAttribute('data-fixture-before','\"Fixture\"')",
            "no dummy marker": "d.removeAttribute('data-tabster-dummy')",
            "not aria-hidden": "d.removeAttribute('aria-hidden')",
            "aria-hidden false": "d.setAttribute('aria-hidden','false')",
            "no role": "d.removeAttribute('role')",
            "another role": "d.setAttribute('role','img')",
            "another attribute": "d.setAttribute('data-tid','fixture-card')",
            "a title": "d.setAttribute('title','Fixture')",
            "an aria label": "d.setAttribute('aria-label','Fixture')",
            "editable": "d.setAttribute('contenteditable','true')",
            "visible": "d.style.opacity='1'",
        }
        for name, edit in cases.items():
            with self.subTest(name):
                fresh = TabsterDummyInFooterAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.edit_fixture(TABSTER_DUMMY + "const d=dummy();gutter.prepend(d);" + edit)
                    r = fresh.send(dry_run=True)
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn(why, r["error"])
                    self.assertNotIn("Fixture", r["error"])
                    self.assertEqual(fresh.inputs(), [])
                finally:
                    fresh.tearDown()

    def test_a_bare_empty_i_still_refuses(self):
        self.refuses("const g=document.querySelector('[data-tid=chat-pane-gutter-box]');"
                     "g.prepend(document.createElement('i'))", "content outside the editor (tag i, role none")

    def test_a_tabster_dummy_inside_the_editor_still_refuses(self):
        self.edit_fixture(TABSTER_DUMMY + "ed.querySelector('p').append(dummy())")
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertEqual(self.inputs(), [])


# Teams' suggested replies (#297): a role=toolbar box in the gutter, three text-only suggestion buttons, and Tabster
# dummies at a fractional computed size (0.992647px: inline 1px, devicePixelRatio 1.7, a zoomed window). Pressing a
# suggestion puts its text in the editor and flags window.fixtureSuggestionPressed.
SUGGESTED = (TABSTER_DUMMY + "const sized=w=>{const d=dummy();d.style.width=d.style.height=w;return d;};"
             "const bar=document.createElement('div');bar.setAttribute('data-tid','smart-replies-renderer');"
             "bar.setAttribute('role','toolbar');bar.setAttribute('aria-label','Suggested replies');"
             "window.fixtureSuggestionPressed=false;bar.append(sized('0.992647px'));"
             "for(const t of ['Sounds good','Thanks!','Will do']){const b=document.createElement('button');"
             "b.setAttribute('aria-label',t);const s=document.createElement('span');s.textContent=t;b.append(s);"
             "b.addEventListener('click',()=>{window.fixtureSuggestionPressed=true;ed.innerHTML='<p>'+t+'</p>'});"
             "bar.append(b);}bar.append(sized('0.992647px'));gutter.append(bar);")


class SuggestedRepliesAndZoomedDummiesAgainstFixtureDom(LiveTeamsFooterAgainstFixtureDom):
    """#297: a zoomed window gives Tabster's 1px dummies a fractional computed size, and Teams' suggested replies
    toolbar holds them. Both are chrome; a suggestion is never pressed, and its text in the editor still refuses."""

    def pressed(self):
        return self.f.ask({"eval": "window.fixtureSuggestionPressed"})["value"]

    def fresh(self, edit):
        case = SuggestedRepliesAndZoomedDummiesAgainstFixtureDom("run")
        case.setUp()
        case.edit_fixture(edit)
        return case

    def test_fractional_dummies_in_the_suggested_replies_toolbar_send(self):
        self.edit_fixture(SUGGESTED)
        self.assertEqual(self.send(dry_run=True).get("result"), "dry-run")
        self.assert_confirmed_send()  # one press, on Send
        self.assertIs(self.pressed(), False)
        self.assertFalse([1 for m, _ in self.inputs() if m != "Input.dispatchMouseEvent"], "a non-mouse input")

    def test_a_focused_suggestion_is_never_pressed(self):
        # Tabster's dummies move focus into the toolbar; the sender sends no keys, so focus there presses nothing
        self.edit_fixture(SUGGESTED + "bar.querySelector('button').focus()")
        self.assert_confirmed_send()
        self.assertIs(self.pressed(), False)
        self.assertFalse([1 for m, _ in self.inputs() if m != "Input.dispatchMouseEvent"], "a non-mouse input")

    def test_a_suggestion_at_the_send_point_refuses_before_any_press(self):
        # control: if a suggestion covered Send, the hit test before the press sees it and nothing is pressed
        self.edit_fixture(SUGGESTED + "const s=bar.querySelector('button span');"
                          "document.elementFromPoint=()=>s")
        r = self.send()
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("the Send control no longer matches the approved chat or is covered", r["error"])
        self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.inputs()), 0)
        self.assertIs(self.pressed(), False)
        self.assertFalse(self.f.state()["sent"])
        self.edit_fixture("document.querySelector('[data-tid=smart-replies-renderer] button').click()")
        self.assertIs(self.pressed(), True, "the pressed flag can trip, so the False checks above can fail")

    def test_dummies_just_above_and_below_1px_pass(self):
        for w in ("0.9px", "0.95px", "0.992647px", "1.007353px", "1.05px", "1.1px"):
            with self.subTest(w):
                case = self.fresh(TABSTER_DUMMY + f"const d=dummy();d.style.width=d.style.height='{w}';gutter.prepend(d)")
                try:
                    r = case.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                finally:
                    case.tearDown()

    def test_a_visible_size_or_text_still_refuses(self):
        why = "content outside the editor (tag i"
        cases = {
            "2px": "const d=dummy();d.style.width=d.style.height='2px';gutter.prepend(d)",
            "20px": "const d=dummy();d.style.width=d.style.height='20px';gutter.prepend(d)",
            "1px wide 20px high": "const d=dummy();d.style.height='20px';gutter.prepend(d)",
            "0.5px": "const d=dummy();d.style.width=d.style.height='0.5px';gutter.prepend(d)",
            "0.8px": "const d=dummy();d.style.width=d.style.height='0.8px';gutter.prepend(d)",
            "1.2px": "const d=dummy();d.style.width=d.style.height='1.2px';gutter.prepend(d)",
            "text": "const d=dummy();d.style.width=d.style.height='0.992647px';d.textContent='Fixture text';"
                    "gutter.prepend(d)",
            "text in the toolbar": "const d=bar.querySelector('i');d.textContent='Fixture text'",
            "20px in the toolbar": "const d=bar.querySelector('i');d.style.width=d.style.height='20px'",
        }
        for name, edit in cases.items():
            with self.subTest(name):
                case = self.fresh((SUGGESTED if "toolbar" in name else TABSTER_DUMMY) + edit)
                try:
                    r = case.send(dry_run=True)
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn(why, r["error"])
                    self.assertNotIn("Fixture", r["error"])
                    self.assertEqual(case.inputs(), [])
                finally:
                    case.tearDown()

    def test_suggested_replies_look_alikes_still_refuse(self):
        cases = {
            "a link in a suggestion": "bar.querySelector('button span').innerHTML='<a href=\"https://example.com\">Fixture</a>'",
            "a picture in a suggestion": "bar.querySelector('button span').style.backgroundImage='url(\"https://example.com/i.png\")'",
            "an image": "bar.append(document.createElement('img'))",
            "a field": "const t=document.createElement('div');t.setAttribute('contenteditable','true');bar.append(t)",
            "loose text": "bar.append('Fixture loose text')",
            "a card": "const c=document.createElement('div');c.setAttribute('data-tid','fixture-card');bar.append(c)",
            "outside the gutter": "document.querySelector('[data-tid=simplified-compose-bottom-toolbar]').append(bar)",
            "another role": "bar.setAttribute('role','group')",
        }
        for name, edit in cases.items():
            with self.subTest(name):
                case = self.fresh(SUGGESTED + edit)
                try:
                    r = case.send(dry_run=True)
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn("content outside the editor", r["error"])
                    self.assertNotIn("Fixture", r["error"])
                    self.assertEqual(case.inputs(), [])
                finally:
                    case.tearDown()

    def test_a_suggestion_text_in_the_compose_box_still_refuses(self):
        self.edit_fixture(SUGGESTED + "ed.innerHTML='<p>Sounds good</p>'")
        r = self.send()
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("the compose box text differs from the staged draft", r["error"])
        self.assertNotIn("content outside the editor", r["error"])
        self.assertEqual(self.inputs(), [])
        self.assertFalse(self.f.state()["sent"])
        self.assertEqual(drafts.send_log(), [])


# Teams' suggested replies with the feedback button (live, 2026-12): the toolbar holds a Tabster dummy, a box with
# three text buttons and a fourth, icon-only button data-tid=sr-feedback-trigger (a plain span holding two svg icons,
# the first display:none), and another dummy. Pressing any of them flags the window.
FEEDBACK = (TABSTER_DUMMY +
    "window.fixtureSuggestionPressed=false;window.fixtureFeedbackPressed=false;"
    "const bar=document.createElement('div');bar.setAttribute('data-tid','smart-replies-renderer');"
    "bar.setAttribute('role','toolbar');const wrap=document.createElement('div');"
    "const row=document.createElement('div');wrap.append(row);"
    "for(const t of ['Sounds good','Thanks!','Will do']){const b=document.createElement('button');"
    "b.textContent=t;b.addEventListener('click',()=>{window.fixtureSuggestionPressed=true;"
    "ed.innerHTML='<p>'+t+'</p>'});row.append(b);}"
    "const fb=document.createElement('button');fb.type='button';fb.className='fui-Button';"
    "fb.setAttribute('data-tid','sr-feedback-trigger');fb.setAttribute('role','button');"
    "fb.setAttribute('aria-label','Give feedback');"
    "fb.innerHTML='<span><svg style=\"display: none;\"><path d=\"M0 0\"></path></svg>"
    "<svg><path d=\"M0 0\"></path></svg></span>';"
    "fb.addEventListener('click',()=>{window.fixtureFeedbackPressed=true});row.append(fb);"
    "bar.append(dummy(),wrap,dummy());gutter.append(bar);")
FEEDBACK_REFUSAL = "content outside the editor (tag button, role button, in chat-pane-gutter-box)"


class SuggestedReplyFeedbackButtonAgainstFixtureDom(LiveTeamsFooterAgainstFixtureDom):
    """Q1457: the feedback button in Teams' suggested replies is chrome, only as captured and only in that toolbar."""

    def flags(self):
        return self.f.ask({"eval": "[window.fixtureSuggestionPressed, window.fixtureFeedbackPressed]"})["value"]

    def test_the_captured_toolbar_sends_and_only_send_is_pressed(self):
        self.edit_fixture(FEEDBACK)
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)
        self.assert_confirmed_send()  # one press
        self.assertEqual(self.flags(), [False, False])
        self.assertFalse([1 for m, _ in self.inputs() if m != "Input.dispatchMouseEvent"], "a non-mouse input")
        self.edit_fixture("document.querySelector('[data-tid=sr-feedback-trigger]').click()")
        self.assertEqual(self.flags(), [False, True], "the flag can trip, so the check above can fail")

    def test_the_captured_toolbar_passes_a_replacing_stage(self):
        self.edit_fixture(FEEDBACK)
        md = str(drafts.ddir(self.did) / "draft.md")
        # the box holds the earlier stage, so the replacing stage has to read it (the only stage step that does)
        self.assertTrue(self.f.ask({"eval": "!!document.querySelector('#compose [data-tid=ckeditor]')"
                                            ".textContent.trim()"})["value"])
        lockd = Path(self.tmp.name) / "lock2"
        lockd.mkdir()
        r = subprocess.run([sys.executable, STAGER, "--chat", "Ann Lee", "--thread-id", ANN, "--md", md,
                            "--mention", "Ana B", "--replace-if-box-md", md, "--replace-if-box-mention", "Ana B",
                            "--cdp-port", str(self.f.port)], capture_output=True, text=True, timeout=90,
                           env={**os.environ, "TEAMS_OUTBOX_LOCK": str(lockd)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.flags(), [False, False])

    def test_feedback_button_look_alikes_still_refuse(self):
        span = "const sp=fb.querySelector('span');"
        cases = {
            "outside the toolbar": "gutter.append(fb)",
            "outside the toolbar, in the bottom toolbar":
                "document.querySelector('[data-tid=simplified-compose-bottom-toolbar]').append(fb)",
            "outside the gutter": "document.querySelector('[data-tid=chat-pane-compose-message-footer]').append(fb)",
            "two of them": "row.append(fb.cloneNode(true))",
            "text in the span": span + "sp.append('Fixture')",
            "text in the button": "fb.append('Fixture')",
            "an image": span + "sp.lastElementChild.replaceWith(document.createElement('img'))",
            "a background picture": span + "sp.style.backgroundImage='url(\"https://example.com/i.png\")'",
            "a link": span + "const a=document.createElement('a');a.href='https://example.com';sp.lastElementChild.replaceWith(a)",
            "a field": span + "sp.lastElementChild.replaceWith(document.createElement('input'))",
            "an editable box": span + "sp.setAttribute('contenteditable','true')",
            "a textbox role": span + "sp.setAttribute('role','textbox')",
            "a file chip": span + "const c=document.createElement('div');c.setAttribute('data-tid','file-chiclet-x');"
                           "sp.lastElementChild.replaceWith(c)",
            "an unknown child": span + "sp.lastElementChild.replaceWith(document.createElement('editor-quote-card'))",
            "a second span": "fb.append(document.createElement('span'))",
            "no span": "fb.replaceChildren(...fb.querySelectorAll('svg'))",
            "an empty span": span + "sp.replaceChildren()",
            "a box in the span": span + "sp.lastElementChild.replaceWith(document.createElement('div'))",
            "svg text": span + "sp.querySelectorAll('svg')[1].append("
                        "document.createElementNS('http://www.w3.org/2000/svg','text'))",
            "svg foreign object": span + "sp.querySelectorAll('svg')[1].append("
                        "document.createElementNS('http://www.w3.org/2000/svg','foreignObject'))",
            "svg image": span + "sp.querySelectorAll('svg')[1].append("
                        "document.createElementNS('http://www.w3.org/2000/svg','image'))",
            "generated text": "fb.setAttribute('data-fixture-before','\"Fixture\"')",
            "no role": "fb.removeAttribute('role')",
            "another role": "fb.setAttribute('role','link')",
            "not a button": "const d=document.createElement('div');for(const a of fb.attributes)"
                            "d.setAttribute(a.name,a.value);d.append(...fb.childNodes);fb.replaceWith(d)",
            "another data-tid": "fb.setAttribute('data-tid','sr-feedback-other')",
            "no data-tid": "fb.removeAttribute('data-tid')",
            "another icon-only button": "const o=fb.cloneNode(true);o.removeAttribute('data-tid');row.append(o)",
            "feedback popup open": "fb.setAttribute('aria-expanded','true')",
            "feedback popup in the toolbar": "const m=document.createElement('div');m.setAttribute('role','dialog');"
                                             "bar.append(m)",
            "feedback popup in the gutter": "const m=document.createElement('div');m.setAttribute('role','dialog');"
                                            "m.innerHTML='<button>Fixture choice</button>';gutter.append(m)",
                    "text instead of the icons": "fb.replaceChildren('Fixture')",
            "labelled Send": "fb.setAttribute('aria-label','Send')",
            "inside a Send-side button": "document.querySelector('[data-tid=sendMessageCommands-FilePicker]')"
                                         ".append(fb)",
            "inside a chip": "const c=document.createElement('div');c.setAttribute('data-tid','file-chiclet-x');"
                             "c.append(fb);gutter.append(c)",
            "childless in the keyboard hint":
                "const h=document.createElement('div');const k=document.createElement('div');h.append(k);"
                "k.append('Enter to send');const m=document.createElement('div');m.textContent='x';"
                "k.replaceChildren(m,fb);fb.replaceChildren('Fixture');"
                "document.querySelector('[data-tid=chat-pane-compose-message-footer]').append(h)",
            "two toolbars": "gutter.append(bar.cloneNode(true))",
            "a div for the span": span + "const d=document.createElement('div');d.append(...sp.childNodes);"
                                  "sp.replaceWith(d);fb.append(document.createElement('span'))",
            "only a div": span + "const d=document.createElement('div');d.append(...sp.childNodes);"
                          "sp.replaceWith(d)",
            "a role on the span": span + "sp.setAttribute('role','link')",
            "three icons": span + "sp.append(sp.lastElementChild.cloneNode(true))",
            "an empty svg": span + "sp.lastElementChild.replaceChildren()",
            "a picture on the svg": span + "sp.lastElementChild.style.backgroundImage="
                                    "'url(\\'https://example.com/i.png\\')'",
            "text in the svg": span + "sp.lastElementChild.append('Fixture')",
            "a picture on the path": span + "sp.querySelector('path').style.backgroundImage="
                                     "'url(\\'https://example.com/i.png\\')'",
            "text in the path": span + "sp.querySelector('path').append('Fixture')",
            "a chip id on the svg": span + "sp.lastElementChild.setAttribute('data-tid','file-chiclet-x')",
            "a control id on the path": span + "sp.querySelector('path').setAttribute('data-tid',"
                                        "'sendMessageCommands-send')",
            "a button role on the svg": span + "sp.lastElementChild.setAttribute('role','link')",
            "a role on the path": span + "sp.querySelector('path').setAttribute('role','link')",
            "expanded in capitals": "fb.setAttribute('aria-expanded','TRUE')",
            "pressed": "fb.setAttribute('aria-pressed','true')",
            "the toolbar inside a chip, outside the gutter":
                "const c=document.createElement('div');c.setAttribute('data-tid','file-chiclet-x');c.append(bar);"
                "document.querySelector('[data-tid=chat-pane-compose-message-footer]').append(c)",
            "icons that are not svg": span + "const x=document.createElement('svg');"
                                      "x.append(document.createElement('path'));sp.lastElementChild.replaceWith(x)",
            "plain popup boxes in the toolbar":
                "const m=document.createElement('div');m.innerHTML='<div><button>Fixture choice</button></div>';"
                "bar.append(m)",
        }
        self.edit_fixture(FEEDBACK + "const f=document.querySelector('[data-tid=message-pane-footer]');"
                          "window.fixtureFooter=f.innerHTML")
        restore = ("const f=document.querySelector('[data-tid=message-pane-footer]');f.innerHTML=window.fixtureFooter;"
                   "const q=s=>document.querySelector(s),gutter=q('[data-tid=chat-pane-gutter-box]'),"
                   "bar=q('[data-tid=smart-replies-renderer]'),fb=q('[data-tid=sr-feedback-trigger]'),"
                   "row=fb.parentElement;")
        for name, edit in cases.items():
            with self.subTest(name):
                self.f.ask({"eval": "(()=>{" + restore.replace("const ", "var ") + "return true})()"})
                control = self.send(dry_run=True)
                self.assertEqual(control.get("result"), "dry-run", control)
                self.assertTrue(self.f.ask({"eval": "(()=>{const ed=document.querySelector("
                                                    "'#compose [data-tid=ckeditor]');" + restore + edit
                                                    + ";return true})()"}).get("value"), name)
                r = self.send(dry_run=True)
                self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                self.assertIn("content outside the editor", r["error"])
                self.assertNotIn("Fixture", r["error"])
        self.assertEqual(self.inputs(), [])

    def test_the_button_left_alone_in_the_toolbar_is_still_teams_own(self):
        # Teams may clear the suggestions and keep the button; refusing then would report a sent message unconfirmed.
        self.edit_fixture(FEEDBACK + "row.querySelectorAll('button:not([data-tid])').forEach(b=>b.remove())")
        r = self.send()
        self.assertEqual((r["exit"], r["sent"]), (0, True), r)

    def test_the_popup_over_send_refuses_before_any_press(self):
        self.edit_fixture(FEEDBACK + "const m=document.createElement('div');document.body.append(m);"
                          "document.elementFromPoint=()=>m")
        r = self.send()
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("the Send control no longer matches the approved chat or is covered", r["error"])
        self.assertEqual(sum(p.get("type") == "mousePressed" for _, p in self.inputs()), 0)

    def test_a_pressed_suggestion_fails_the_text_check(self):
        self.edit_fixture(FEEDBACK + "row.querySelector('button').click()")
        self.assertEqual(self.flags(), [True, False])
        r = self.send()
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("the compose box text differs from the staged draft", r["error"])
        self.assertNotIn("content outside the editor", r["error"])
        self.assertEqual(self.inputs(), [])


# A picked @mention as the Teams compose editor holds it (#287, read-only probe of a live compose box on 1.70.2:
# tags, class names and attribute names only): <readonly class="skipProofing" itemtype=".../Mention"
# spellcheck="false"> holding one <mention aria-label mri type> per word of the name. The fixture's picker puts
# a bare mention span; this rebuilds each into that shape (made-up ids). opts.space puts a space between the
# words, opts.joiner a word joiner before the name.
TEAMS_MENTIONS = r"""
const teamsMentions=(opts={})=>{
  [...ed.querySelectorAll('[itemtype*=Mention]')].forEach((m,k)=>{
    const words=m.textContent.replace(/⁠/g,'').trim().split(/\s+/);
    const r=document.createElement('readonly');
    r.className='skipProofing';
    r.setAttribute('itemtype','http://schema.skype.com/Mention');
    r.setAttribute('spellcheck','false');
    words.forEach((w,i)=>{
      if(i&&opts.space)r.append(' ');
      const p=document.createElement('mention');
      p.setAttribute('aria-label',w);p.setAttribute('mri','8:orgid:fixture-'+k);p.setAttribute('type','person');
      p.textContent=(i===0&&opts.joiner?'⁠':'')+w;
      r.append(p);
    });
    m.replaceWith(r);
  });
};
"""


class TeamsMentionMarkupAgainstFixtureDom(FixtureSendCase):
    """#287 (mention drafts): three picked @mentions in Teams' own compose markup send; anything else in a
    readonly or mention element still refuses."""
    mentions = ("Ana B", "Bo Chen")

    def send(self, **kw):
        return super().send(**{"expect_mentions": list(self.mentions), **kw})

    def teams(self, extra="", **opts):
        self.edit_fixture(TEAMS_MENTIONS + f"teamsMentions({json.dumps(opts)})")
        self.assertEqual(self.f.ask({"eval": "document.querySelectorAll('#compose readonly > mention').length"})
                         ["value"], 4)
        if extra:
            self.edit_fixture(extra)

    def test_teams_mention_markup_passes_dry_run(self):
        self.teams()
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)
        self.assertEqual(self.inputs(), [])

    def test_teams_mention_markup_with_spaces_and_word_joiner_sends(self):
        self.teams(space=True, joiner=True)
        self.assert_confirmed_send()

    def test_teams_mention_markup_sends(self):
        self.teams()
        self.assert_confirmed_send()

    def test_mention_look_alikes_still_refuse(self):
        first = "const r=ed.querySelector('readonly'), p=r.querySelector('mention');"
        cases = {
            "another class on readonly": (first + "r.className='skipProofing fixture-highlight'", "class on readonly"),
            "a lone highlight class on readonly": (first + "r.className='fixture-highlight'", "class on readonly"),
            "readonly not a mention": (first + "r.removeAttribute('itemtype')", "readonly"),
            "readonly editable": (first + "r.setAttribute('contenteditable','true')", "readonly"),
            "readonly with a title": (first + "r.setAttribute('title','Fixture')", "readonly"),
            "readonly styled": (first + "r.setAttribute('style','color:red')", "styled readonly"),
            "readonly holding text": (first + "r.append('Fixture extra')", "readonly"),
            "readonly holding a span": (first + "r.append(document.createElement('span'))", "readonly"),
            "readonly holding a readonly": (first + "r.append(r.cloneNode(true))", "readonly"),
            "class on mention": (first + "p.className='skipProofing'", "class on mention"),
            "mention with a link": (first + "p.setAttribute('href','https://example.com')", "mention"),
            "mention styled": (first + "p.setAttribute('style','font-weight:bold')", "styled mention"),
            "mention holding bold": (first + "const b=document.createElement('b');b.textContent='x';p.append(b)",
                                     "mention"),
            "mention outside a readonly": ("const p=document.createElement('mention');p.textContent='Fixture';"
                                           "ed.querySelector('p').append(p)", "mention"),
            "mention in a plain span": ("const s=document.createElement('span');s.className='skipProofing';"
                                        "s.setAttribute('itemtype','http://schema.skype.com/Mention');"
                                        "s.append(document.createElement('mention'));ed.querySelector('p').append(s)",
                                        "class on span"),
        }
        for name, (edit, why) in cases.items():
            with self.subTest(name):
                fresh = TeamsMentionMarkupAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.teams(edit)
                    r = fresh.send(dry_run=True)
                    self.assertEqual((r["exit"], r["sent"]), (1, False), r)
                    self.assertIn("unexpected elements or formatting", r["error"])
                    self.assertIn(why, r["error"])
                    self.assertNotIn("Fixture", r["error"])
                    self.assertEqual(fresh.inputs(), [])
                finally:
                    fresh.tearDown()

    def test_a_changed_mention_word_refuses(self):
        self.teams("ed.querySelectorAll('readonly mention')[1].textContent='Bella'")
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("mentions differ", r["error"])

    def test_a_dropped_mention_word_refuses(self):
        self.teams("ed.querySelectorAll('readonly mention')[1].remove()")
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("mentions differ", r["error"])


class IconWrappedFooterAgainstFixtureDom(FixtureSendCase):
    """Teams' current compose footer, both layouts: wrapped icons and the hint block are chrome, not draft."""
    layout = ICON_FOOTER

    def setUp(self):
        super().setUp()
        self.edit_fixture(self.layout)
        self.assertTrue(self.f.ask({"eval": "!!document.querySelector('[data-tid=message-pane-footer] "
                                            "[data-tid=compose-editor-viewport] > [data-tid=ckeditor]')"})["value"])

    def refuses(self, edit, why="content outside the editor"):
        self.edit_fixture(edit)
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn(why, r["error"])
        self.assertNotIn("Fixture", r["error"])
        self.assertEqual(self.inputs(), [])

    def test_dry_run_passes(self):
        r = self.send(dry_run=True)
        self.assertEqual(r.get("result"), "dry-run", r)
        self.assertEqual(self.inputs(), [])

    def test_send_confirms(self):
        self.assert_confirmed_send()

    def test_text_in_an_unlabeled_buttons_icon_wrapper_refuses(self):
        self.refuses("document.querySelector('[data-tid$=expand-compose] .fx-i').append('Fixture words')")

    def test_a_picture_on_an_icon_wrapper_refuses(self):
        self.refuses("document.querySelector('[data-tid$=expand-compose] div').style.backgroundImage="
                     "'url(https://example.com/x.png)'")

    def test_an_icon_image_holding_more_than_an_svg_refuses(self):
        for name, extra in {"img": "document.createElement('img')", "link": (
                "Object.assign(document.createElement('a'),{href:'https://example.com/x'})"),
                "text": "'Fixture words'", "span": "document.createElement('span')"}.items():
            with self.subTest(name):
                fresh = type(self)("run")
                fresh.setUp()
                try:
                    fresh.refuses(f"document.querySelector('[data-tid$=expand-compose] span[role=img]').append({extra})")
                finally:
                    fresh.tearDown()

    def test_a_card_named_like_the_discard_button_refuses_unless_it_is_that_button(self):
        self.refuses("document.querySelector('[data-tid=chat-pane-compose-message-footer]').insertAdjacentHTML("
                     "'afterbegin','<div data-tid=\"newMessageCommands-discard-draft\"></div>')")

    def test_a_remove_button_outside_the_formatting_toolbar_refuses(self):
        for tid in ("newMessageCommands-RemoveFormat", "newMessageCommands-RemoveColumnRow"):
            with self.subTest(tid):
                fresh = type(self)("run")
                fresh.setUp()
                try:
                    fresh.refuses("document.querySelector('[data-tid=chat-pane-compose-message-footer]')"
                                  f".insertAdjacentHTML('afterbegin','<div><button data-tid=\"{tid}\"></button></div>')")
                finally:
                    fresh.tearDown()

    def test_text_in_a_toolbar_remove_button_refuses(self):
        self.refuses("document.querySelector('[data-tid$=FilePicker],[data-tid$=expand-compose]').insertAdjacentHTML("
                     "'beforebegin','<div data-tid=\"simplified-formatting-toolbar\"><button "
                     "data-tid=\"newMessageCommands-RemoveFormat\">Fixture words</button></div>')")

    def test_an_icon_image_outside_a_button_refuses(self):
        self.refuses("document.querySelector('[data-tid=chat-pane-compose-message-footer]').insertAdjacentHTML("
                     "'afterbegin','<div><span role=\"img\"><svg viewBox=\"0 0 8 8\"></svg></span></div>')")

    def test_hint_look_alikes_refuse(self):
        hint = "document.querySelector('[data-tid=chat-pane-compose-message-footer]').lastElementChild"
        cases = {
            "loose text in the inner box": f"{hint}.firstElementChild.append('Fixture words')",
            "two buttons": f"{hint}.firstElementChild.append(Object.assign(document.createElement('button'),"
                           "{textContent:'Fixture words'}),Object.assign(document.createElement('button'),"
                           "{textContent:'Fixture words'}))",
            "nested box in the text": f"{hint}.querySelector('span').append(document.createElement('div'))",
            "text loose in the block": f"{hint}.append('Fixture words')",
            "picture on the text": f"{hint}.querySelector('span').style.backgroundImage='url(https://example.com/x.png)'",
            "image in the first piece": f"{hint}.firstElementChild.firstElementChild.append(document.createElement('img'))",
            "a reply quote": f"{hint}.firstElementChild.setAttribute('data-tid','quoted-reply')",
            "the shape inside the column": ("document.querySelector('[data-tid=compose-editor-viewport]')"
                                            ".parentElement.insertAdjacentHTML('beforeend',HINT)"),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                fresh = type(self)("run")
                fresh.setUp()
                try:
                    fresh.refuses(ICON_JS + edit)
                finally:
                    fresh.tearDown()

    def test_text_beside_the_send_button_needs_the_send_button_and_no_markup(self):
        box = "document.querySelector('[data-tid$=send]').nextElementSibling"
        cases = {
            "markup in it": f"{box}.append(document.createElement('b'))",
            "a picture on it": f"{box}.style.backgroundImage='url(https://example.com/x.png)'",
            # beside another toolbar button outside the bottom toolbar (expanded: insert link; collapsed: expand)
            "beside another button": "document.querySelector('[data-tid$=InsertHyperlink],[data-tid$=expand-compose]')"
                                     ".after(Object.assign(document.createElement('div'),{textContent:'Fixture words'}))",
        }
        for name, edit in cases.items():
            with self.subTest(name):
                fresh = type(self)("run")
                fresh.setUp()
                try:
                    fresh.refuses(edit)
                finally:
                    fresh.tearDown()


class CollapsedIconFooterAgainstFixtureDom(IconWrappedFooterAgainstFixtureDom):
    layout = COLLAPSED_FOOTER


# The Teams desktop app's compose footer, rebuilt mechanically from a structure-only probe of the app (#N): tag,
# data-tid, role and flags per node (fixtures/teams-desktop-compose/footers.json; no text, no labels, no ids).
# "unexpected" is what the released check reported on the app for that footer. Text nodes get a fixture word.
DESKTOP = json.loads((HERE / "fixtures" / "teams-desktop-compose" / "footers.json").read_text())
DESKTOP_SQUIGGLER = "editor-squiggler-0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d"  # the probe drops custom element names


def desktop_html(n: dict, svg: bool = False) -> str:
    """One probe node as HTML. The editor becomes a slot the fixture's own editor moves into."""
    if n.get("editor"):
        return '<div data-fixture-editor=""></div>'
    tag = DESKTOP_SQUIGGLER if n["t"] == "?" else n["t"]
    svg = svg or tag == "svg"
    attrs = ""
    if n.get("tid"):
        attrs += f' data-tid="{n["tid"]}"'
    if n.get("role"):
        attrs += f' role="{n["role"]}"'
    if n.get("ce"):
        attrs += f' contenteditable="{n["ce"]}"'
    if not svg and tag != "style" and (n.get("style") or n.get("hidden")):
        attrs += ' style="visibility: hidden;"' if n.get("hidden") else ' style="min-width: 0px;"'
    if tag == "img":
        return f"<img{attrs}>"
    text = ""
    if n.get("text"):
        text = ".fixture-squiggle{color:inherit}" if tag == "style" else "Fixture text"
    # the attachment well's chip is a proven chip (CHIP_PROVEN), never inspected; this draft stages no file
    kids = "" if n.get("tid") == "file-well" else "".join(desktop_html(c, svg) for c in n.get("c", []))
    return f"<{tag}{attrs}>{text}{kids}</{tag}>"


def desktop_footer_js(name: str) -> str:
    """Swap the fixture's compose for the probe's footer: its editor, Send and Attach move into their slots."""
    return ("const compose=document.getElementById('compose');"
            "const send=compose.querySelector('[data-tid=sendMessageCommands-send]');"
            "const pick=compose.querySelector('[data-tid=sendMessageCommands-FilePicker]');"
            f"compose.insertAdjacentHTML('beforeend',{json.dumps(desktop_html(DESKTOP[name]['tree']))});"
            "const footer=compose.lastElementChild;"
            "footer.querySelector('[data-fixture-editor]').replaceWith(ed);"
            "ed.setAttribute('style','overflow:hidden;');"
            "for(const [b,end] of [[send,'MessageCommands-send'],[pick,'MessageCommands-FilePicker']]){"
            "const slot=footer.querySelector('[data-tid$=\"'+end+'\"]');"
            "b.setAttribute('data-tid',slot.getAttribute('data-tid'));slot.replaceWith(b);}")


# The notice box: the compose footer's child right after the gutter (it holds no editor).
NOTICE = "document.querySelector('[data-tid=chat-pane-gutter-box]').nextElementSibling"


class DesktopComposeFooterAgainstFixtureDom(FixtureSendCase):
    """The Teams desktop app's compose footer: its notice box beside the editor is chrome, in that exact spot."""
    footer = "draft-with-notice"

    def setUp(self):
        super().setUp()
        self.edit_fixture(desktop_footer_js(self.footer))
        self.assertTrue(self.f.ask({"eval": "!!document.querySelector('[data-tid=message-pane-footer] "
                                            "[data-tid=compose-editor-viewport] > [data-tid=ckeditor]')"})["value"])

    def fresh(self, footer):
        case = DesktopComposeFooterAgainstFixtureDom("run")
        case.footer = footer
        case.setUp()
        return case

    def refuses(self, edit, why="content outside the editor"):
        self.edit_fixture(edit)
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn(why, r["error"])
        self.assertNotIn("Fixture", r["error"])
        self.assertEqual(self.inputs(), [])
        return r

    def test_every_probed_desktop_footer_passes_dry_run(self):
        # The three with a notice box are what the released check refused on the app; the one without passed.
        for name in DESKTOP:
            with self.subTest(name):
                case = self.fresh(name)
                try:
                    r = case.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", (DESKTOP[name]["unexpected"], r))
                    self.assertEqual(case.inputs(), [])
                finally:
                    case.tearDown()

    def test_send_confirms_when_the_notice_turns_to_its_empty_form(self):
        # On press the box empties, and the notice box goes from the draft form to the empty-box form.
        empty = desktop_html(DESKTOP["empty-with-notice"]["tree"]["c"][0]["c"][2])
        self.edit_fixture("document.querySelector('[data-tid=newMessageCommands-send]').addEventListener('click',"
                          f"()=>{{{NOTICE}.outerHTML={json.dumps(empty)}}})")
        self.assert_confirmed_send()

    def test_notice_shapes_anywhere_else_still_refuse(self):
        notice = f"const box={NOTICE};"
        cases = {
            "notice box before the gutter": notice + "box.parentElement.prepend(box)",
            "notice box after the editor column": notice + "box.parentElement.append(box)",
            "notice box in the gutter": notice + "document.querySelector('[data-tid=chat-pane-gutter-box]').append(box)",
            "notice box beside the editor": notice + "ed.after(box)",
            "notice box in the bottom toolbar": notice + "document.querySelector("
                                                         "'[data-tid=simplified-compose-bottom-toolbar]').append(box)",
            "notice text right under the notice box": notice + "box.prepend(box.querySelector('[role=alert] > div > div'))",
            "notice text one box deeper": notice + "const t=box.querySelector('[role=alert] > div > div');"
                                          "const w=document.createElement('div');t.replaceWith(w);w.append(t)",
            "second notice text": notice + "box.querySelector('[role=alert] > div').append("
                                  "box.querySelector('[role=alert] > div > div').cloneNode(true))",
            "group button before the notice": notice + "box.prepend(box.querySelector('[role=group]'))",
            "second group button": notice + "box.querySelector('[role=group]').after("
                                   "box.querySelector('[role=group]').cloneNode(true))",
            "text in the group box": notice + "box.querySelector('[role=group]').append('Fixture text')",
            "other role on the notice": notice + "box.querySelector('[role=alert]').setAttribute('role','status')",
            "text box after the icon button": notice + "box.insertAdjacentHTML('beforeend','<div>Fixture text</div>')",
        }
        for name, edit in cases.items():
            with self.subTest(name):
                case = self.fresh(self.footer)
                try:
                    case.refuses(edit)
                finally:
                    case.tearDown()

    def test_editor_like_content_in_the_notice_box_still_refuses(self):
        text = f"const box={NOTICE};const t=box.querySelector('[role=alert] > div > div');"
        group = f"const box={NOTICE};const s=box.querySelector('[role=group] button span');"
        cases = {
            "link in the notice": text + "t.insertAdjacentHTML('beforeend','<a href=\"https://example.com\">Fixture</a>')",
            "image in the notice": text + "t.append(document.createElement('img'))",
            "picture on the notice": text + "t.style.backgroundImage='url(https://example.com/x.png)'",
            "editable notice": text + "t.setAttribute('contenteditable','true')",
            "textbox notice": text + "t.setAttribute('role','textbox')",
            "reply card tid on the notice": text + "t.dataset.tid='quoted-reply-card'",
            "reply card tid on the box": f"{NOTICE}.dataset.tid='quoted-reply-card'",
            "bold in the notice": text + "t.insertAdjacentHTML('beforeend','<b>Fixture</b>')",
            "box inside the action": text + "t.querySelector('[role=button]').insertAdjacentHTML('beforeend',"
                                     "'<span>Fixture</span>')",
            "remove action": text + "t.querySelector('[role=button]').setAttribute('aria-label','Remove reply')",
            "image in the group button": group + "s.append(document.createElement('img'))",
            "input in the group button": group + "s.after(document.createElement('input'))",
            "editable group button": group + "s.setAttribute('contenteditable','true')",
            "second text in the group button": group + "s.after(s.cloneNode(true))",
            "generated text on the notice box": f"{NOTICE}.setAttribute('data-fixture-before','\"Fixture\"')",
        }
        for name, edit in cases.items():
            with self.subTest(name):
                case = self.fresh(self.footer)
                try:
                    case.refuses(edit, "unexpected elements or formatting")
                finally:
                    case.tearDown()

    def test_empty_form_notice_text_elsewhere_still_refuses(self):
        case = self.fresh("empty-with-notice")
        try:
            r = case.refuses(f"const box={NOTICE};box.parentElement.append(box)")
            self.assertIn("in chat-pane-compose-message-footer", r["error"])
        finally:
            case.tearDown()

    def test_out_of_office_banner_in_the_notice_box_passes(self):
        # A group chat's out-of-office banner, reported from 1.67.0 with the #278 refusal word for word. It sits in
        # the notice box, so it passes since 1.67.1 in every form the box takes: with its action and group, without
        # its action, without the group, or with neither. The check is structural; the words don't matter to it.
        banner = "3 or more chat members are out of office and may not respond."
        text = f"const box={NOTICE};const t=box.querySelector('[role=alert] > div > div');t.firstChild.textContent={json.dumps(banner)};"
        forms = {
            "with its action and group": text,
            "without its action": text + "t.querySelector('[role=button]').remove()",
            "without the group": text + "box.querySelector('[role=group]').remove()",
            "text only": text + "t.querySelector('[role=button]').remove();box.querySelector('[role=group]').remove()",
        }
        for name, edit in forms.items():
            with self.subTest(name):
                case = self.fresh(self.footer)
                try:
                    case.edit_fixture(edit)
                    r = case.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                    self.assertEqual(case.inputs(), [])
                finally:
                    case.tearDown()
        # The same words in a plain box after the icon button are still content outside the editor, with the error
        # 1.67.0 gave.
        r = self.refuses(f"{NOTICE}.insertAdjacentHTML('beforeend','<div>'+{json.dumps(banner)}+'</div>')")
        self.assertIn("content outside the editor (tag div, role none, in chat-pane-compose-message-footer)", r["error"])


# #283: Teams text color. The draft marks palette spans; the stager pastes Teams' canonical palette hex; the
# compose editor may show the slot in its theme's picker color (light/dark), with recolor classes and CSS
# variables, or a highlight as a var(--colorPalette...) token. The check allows exactly those spans, slot
# for slot with the draft, inside the editor.
COLOR_TEXT = ('the <span style="color:red">staging hosts</span> are '
              '**<span style="background-color:marigold">ready</span>** now\n')
RED_SPAN = "#compose [data-tid=ckeditor] span[style*='B6424C' i]"
HL_SPAN = "#compose [data-tid=ckeditor] span[style*='FDD472' i]"


class TextColorAgainstFixtureDom(FixtureSendCase):
    text = COLOR_TEXT
    mentions = ()

    def box_spans(self):
        return self.f.ask({"eval": "[...document.querySelectorAll('#compose [data-tid=ckeditor] span[style]')]"
                                   ".map(s=>[s.getAttribute('style'),s.textContent])"})["value"]

    def restyle(self, selector, style, extra=""):
        self.edit_fixture(f"const s=document.querySelector({json.dumps(selector)});"
                          f"s.setAttribute('style',{json.dumps(style)});{extra}")

    def refuses(self, edit, why):
        self.edit_fixture(edit)
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn(why, r["error"])
        self.assertEqual(self.inputs(), [])
        return r

    def test_the_stager_pastes_the_canonical_palette_spans(self):
        self.assertEqual(self.box_spans(), [["color:#B6424C", "staging hosts"],
                                            ["background-color:#FDD472", "ready"]])

    def test_canonical_palette_spans_send(self):
        self.assert_confirmed_send()

    def test_the_theme_forms_teams_shows_send(self):
        forms = {
            "light picker colors": ("color:#c4314b", "background-color:#fdd472", ""),
            "dark picker colors with recolor vars": (
                "color:#e7adb2;--composeTextDarkColor:#f1c4c8", "background-color:#72581e",
                "s.className='compose-text-dark-recolor'"),
            "rgb() and a highlight token": ("color: rgb(196, 49, 75);",
                                           "background-color: var(--colorPaletteMarigoldBackground2)", ""),
            "both recolor classes": ("color:#B6424C;--composeTextDarkColor:#e7adb2;--composeTextContrastColor:#ff9aa5",
                                     "background-color:#FDD472;--composeHighlightDarkBg:#72581e",
                                     "s.className='compose-text-dark-recolor compose-text-contrast-recolor'",
                                     "s.className='compose-highlight-dark-recolor'"),
        }
        for name, (font, hl, extra, *hl_extra) in forms.items():
            with self.subTest(name):
                fresh = TextColorAgainstFixtureDom("run")
                fresh.setUp()
                try:
                    fresh.restyle(RED_SPAN, font, extra)
                    fresh.restyle(HL_SPAN, hl, "".join(hl_extra))
                    r = fresh.send(dry_run=True)
                    self.assertEqual(r.get("result"), "dry-run", r)
                finally:
                    fresh.tearDown()

    def test_ckeditor_splitting_a_colored_run_still_sends(self):
        # the editor may split one span in two around other markup; the colored text runs are the same
        self.edit_fixture("const s=document.querySelector(" + json.dumps(RED_SPAN) + ");"
                          "s.innerHTML='staging <span style=\"color:#B6424C\">hosts</span>'")
        self.assert_confirmed_send()

    def test_an_off_palette_color_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(RED_SPAN)}).setAttribute('style','color:#123456')",
                     "styled span")

    def test_a_font_color_used_as_a_highlight_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(HL_SPAN)}).setAttribute('style','background-color:#B6424C')",
                     "styled span")

    def test_another_declaration_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(RED_SPAN)})"
                     ".setAttribute('style','color:#B6424C;font-weight:bold')", "styled span")

    def test_a_recolor_class_without_its_variable_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(RED_SPAN)}).className='compose-text-dark-recolor'",
                     "class on span")

    def test_a_recolor_variable_without_its_class_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(HL_SPAN)})"
                     ".setAttribute('style','background-color:#FDD472;--composeHighlightDarkBg:#72581e')", "styled span")

    def test_a_recolor_variable_without_its_base_color_refuses(self):
        self.refuses(f"const s=document.querySelector({json.dumps(HL_SPAN)});"
                     "s.setAttribute('style','background-color:#FDD472;--composeTextDarkColor:#e7adb2');"
                     "s.className='compose-text-dark-recolor'", "styled span")

    def test_another_class_or_attribute_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(RED_SPAN)}).className='fixture-accent'", "class on span")

    def test_another_attribute_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(RED_SPAN)}).setAttribute('title','x')", "styled span")

    def test_another_palette_slot_refuses(self):
        self.refuses(f"document.querySelector({json.dumps(RED_SPAN)}).setAttribute('style','color:#1E53A3')",
                     "colors differ")

    def test_a_palette_span_the_draft_lacks_refuses(self):
        self.refuses("const p=ed.querySelector('p'), s=document.createElement('span');"
                     "s.setAttribute('style','color:#2B9B62'); s.append(p.lastChild); p.append(s)", "colors differ")

    def test_a_dropped_color_refuses(self):
        self.refuses(f"const s=document.querySelector({json.dumps(RED_SPAN)}); s.replaceWith(...s.childNodes)",
                     "colors differ")

    def test_a_palette_color_on_a_paragraph_refuses(self):
        self.refuses("ed.querySelector('p').setAttribute('style','color:#B6424C')", "styled p")

    def test_a_palette_span_outside_the_editor_refuses(self):
        self.refuses("ed.insertAdjacentHTML('afterend','<div><span style=\"color:#B6424C\">extra</span></div>')",
                     "content outside the editor")


class TextColorDroppedOnPasteAgainstFixtureDom(FixtureSendCase):
    """Teams drops a pasted color it has no slot for: the stage says so instead of staging it uncolored."""
    text = COLOR_TEXT
    mentions = ()
    before_stage = ("ed.addEventListener('paste',()=>setTimeout(()=>ed.querySelectorAll('span[style*=\"FDD472\" i]')"
                    ".forEach(s=>s.replaceWith(...s.childNodes)),0))")
    stage_refuses = True

    def test_the_stage_refuses_and_names_the_runs_not_the_text(self):
        err = self.stage_result.stderr
        self.assertIn("Teams changed the draft's text color: staged 2 colored run(s), the compose box holds 1", err)
        self.assertNotIn("ready", err)
        self.assertNotIn("staging hosts", err)


class TextColorStagedAsIsAgainstFixtureDom(FixtureSendCase):
    """Control for the one above: the same fixture hook that leaves the spans alone stages fine."""
    text = COLOR_TEXT
    mentions = ()
    before_stage = "ed.addEventListener('paste',()=>setTimeout(()=>ed.querySelectorAll('b').forEach(()=>0),0))"

    def test_the_stage_passes_and_the_send_confirms(self):
        self.assertEqual(self.stage_result.returncode, 0, self.stage_result.stderr)
        self.assert_confirmed_send()


class TextColorOnALinkAgainstFixtureDom(FixtureSendCase):
    text = 'see <span style="color:teal">[the runbook](https://example.com/rb)</span>\n'
    mentions = ()

    def test_a_colored_link_sends(self):
        self.assert_confirmed_send()

    def test_a_palette_color_on_the_link_itself_refuses(self):
        self.edit_fixture("ed.querySelector('a').setAttribute('style','color:#37797B')")
        r = self.send(dry_run=True)
        self.assertEqual((r["exit"], r["sent"]), (1, False), r)
        self.assertIn("styled a", r["error"])


if __name__ == "__main__":
    unittest.main()
