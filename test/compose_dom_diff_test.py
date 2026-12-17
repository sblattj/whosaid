#!/usr/bin/env python3
"""Teams web vs the Teams desktop app compose box, diffed through the stager's own selectors (#281).

The skeletons are read-only structure probes (no text, no labels, no ids): Teams web from a peer box
(fixtures/compose-dom-diff/web-*.json) and the desktop app (fixtures/teams-desktop-compose/footers.json).
Each is rendered in jsdom and lib/compose_dom.py's selector match runs on it with today's drafts_stager
constants; the diff per pair must equal fixtures/compose-dom-diff/baseline.json, and the editor, Attach and
Send must each match exactly one control on both sides. A compose change on either side (a new capture)
or a selector edit makes this fail with the selector that moved.

Run: uv run --quiet --with websockets python test/compose_dom_diff_test.py
Rewrite the baseline after a reviewed change: WHOSAID_WRITE_COMPOSE_BASELINE=1 (same command).
Needs bun + jsdom like stager_dom_test (skipped loudly without, WHOSAID_REQUIRE_DOM_TEST=1 fails).
"""

import copy
import io
import json
import os
os.environ["WHOSAID_TEAMS_RELAUNCH"] = "0"  # Q849: no test may start or quit the real Teams app
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "lib"))
from stager_dom_test import JSDOM_DIR, WHY_NOT  # noqa: E402
import compose_dom as cd  # noqa: E402
import drafts_stager as ds  # noqa: E402

FIX = HERE / "fixtures" / "compose-dom-diff"
BRIDGE = HERE / "fixtures" / "stager-edit-dom" / "bridge.mjs"
DESKTOP = json.loads((HERE / "fixtures" / "teams-desktop-compose" / "footers.json").read_text())
WEB = {k: json.loads((FIX / f"web-{k}.json").read_text())["tree"] for k in ("expanded", "collapsed")}
# A live capture of the desktop app (whosaid 1.69.0, before "outer"): its Send button sits in a role=toolbar
# whose aria-label is also "Send", so SEND_GUARD matches both (the 2-match parity report, Q907 part 4).
LIVE = json.loads((FIX / "desktop-live-collapsed.json").read_text())
DESKTOP_SRC = {k: f"teams-desktop-compose/footers.json#{k}" for k in DESKTOP}
DESKTOP_SRC["live-collapsed"] = "compose-dom-diff/desktop-live-collapsed.json"
# pair name -> (web skeleton, desktop skeleton)
PAIRS = {"expanded": ("expanded", "draft-with-notice"), "collapsed": ("collapsed", "empty-with-notice"),
         "collapsed-live": ("collapsed", "live-collapsed")}


def web(k):
    return copy.deepcopy(WEB[k])


def desk(k):
    return copy.deepcopy(LIVE["tree"] if k == "live-collapsed" else DESKTOP[k]["tree"])


def find(n, pred):
    if pred(n):
        return n
    for c in n.get("c", []):
        hit = find(c, pred)
        if hit:
            return hit
    return None


class Dom:
    """One jsdom page (the stager DOM test's bridge on a blank page): eval only."""

    def __init__(self):
        env = {**os.environ, "NODE_PATH": str(JSDOM_DIR / "node_modules")}
        self.p = subprocess.Popen(["bun", str(BRIDGE), str(FIX / "blank.html")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, env=env)

    def ev(self, expr):
        self.p.stdin.write(json.dumps({"eval": expr}) + "\n")
        self.p.stdin.flush()
        r = json.loads(self.p.stdout.readline())
        if "error" in r:
            raise AssertionError(r["error"])
        return r.get("value")

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)


@unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), WHY_NOT or "")
class ComposeDomDiff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dom = Dom()

    @classmethod
    def tearDownClass(cls):
        cls.dom.close()

    def side(self, tree, sels=None):
        return {"tree": tree, **self.dom.ev(cd.match_in_dom_js(tree, sels))}

    def pair_diff(self, name, sels=None, w=None, d=None):
        wk, dk = PAIRS[name]
        return cd.diff(self.side(w or web(wk), sels), self.side(d or desk(dk), sels))

    # ---- green: today's selectors on today's skeletons -------------------------------------------------
    def test_every_pair_matches_the_baseline(self):
        if os.environ.get("WHOSAID_WRITE_COMPOSE_BASELINE") == "1":
            out = {"note": "expected web vs desktop compose diff per pair; rewrite only after a reviewed change",
                   "pairs": {n: {"web": f"compose-dom-diff/web-{w}.json", "desktop": DESKTOP_SRC[d],
                                 "expect": {k: v for k, v in self.pair_diff(n).items() if k != "parity"}}
                             for n, (w, d) in PAIRS.items()}}
            (FIX / "baseline.json").write_text(json.dumps(out, indent=1) + "\n")
        base = cd.load_baseline()["pairs"]
        self.assertEqual(sorted(base), sorted(PAIRS))
        for name in PAIRS:
            with self.subTest(name):
                self.assertEqual(cd.check(self.pair_diff(name), base[name]["expect"]), [])

    def test_the_known_difference_is_the_command_prefix(self):
        # the desktop app's collapsed compose uses sendMessageCommands-*, Teams web newMessageCommands-*:
        # the stager's Attach and Send selectors must hold both (that is the point of the diff)
        d = self.pair_diff("collapsed")
        self.assertEqual(d["selectors"]["attach"], {"web": ["newMessageCommands-FilePicker"],
                                                    "desktop": ["sendMessageCommands-FilePicker"]})
        self.assertEqual(d["selectors"]["send"], {"web": ["newMessageCommands-send"],
                                                  "desktop": ["sendMessageCommands-send"]})
        self.assertNotIn("editor", d["selectors"])
        self.assertEqual(d["parity"], [])

    # ---- the Send toolbar wrapper (live desktop capture, Q907 part 4) ----------------------------------------
    def test_the_send_wrapper_is_not_a_second_send(self):
        s = self.side(desk("live-collapsed"))
        self.assertEqual(s["matches"]["send"], ["div[role=toolbar]", "newMessageCommands-send"])
        self.assertEqual(s["outer"]["send"], ["div[role=toolbar]"])
        self.assertEqual(cd.innermost(s, "send"), ["newMessageCommands-send"])
        self.assertEqual(cd.diff(s, s)["parity"], [])

    def test_the_skeleton_matches_like_the_live_page(self):
        # jsdom on the capture's skeleton gives the matches the live page gave, so a rematch is faithful
        self.assertEqual(self.side(desk("live-collapsed"))["matches"], LIVE["matches"])

    def test_control_a_wrapper_around_two_sends_still_fails(self):
        d = desk("live-collapsed")
        box = find(d, lambda n: n.get("role") == "toolbar" and n.get("al") == "Send")
        box["c"].append({"t": "button", "tid": "newMessageCommands-schedule-send", "al": "Send"})
        parity = cd.diff(self.side(web("collapsed")), self.side(d))["parity"]
        self.assertEqual(parity, ["send: 2 matches on desktop (newMessageCommands-schedule-send, "
                                  "newMessageCommands-send), need 1"])

    # ---- control: one skeleton against itself ------------------------------------------------------------
    def test_control_a_skeleton_against_itself_has_no_diff(self):
        for k in WEB:
            with self.subTest(k):
                s = self.side(web(k))
                self.assertEqual(cd.diff(s, s), {"selectors": {}, "parity": [],
                                                 "tids": {"web_only": [], "desktop_only": []}})

    # ---- red: a compose change on either side, or a selector edit ------------------------------------
    def test_a_desktop_send_rename_is_caught(self):
        d = desk("empty-with-notice")
        find(d, lambda n: n.get("tid") == "sendMessageCommands-send")["tid"] = "sendMessageCommands-submit"
        res = self.pair_diff("collapsed", d=d)
        problems = cd.check(res, cd.load_baseline()["pairs"]["collapsed"]["expect"])
        self.assertIn("send: 0 matches on desktop (none), need 1", problems)
        self.assertTrue(any(p.startswith("selector send:") for p in problems), problems)
        self.assertIn("new data-tid desktop only: sendMessageCommands-submit", problems)

    def test_a_web_editor_change_is_caught(self):
        w = web("expanded")
        ed = find(w, lambda n: n.get("tid") == "ckeditor")
        ed.pop("tid")
        ed["role"] = "group"
        problems = cd.check(self.pair_diff("expanded", w=w), cd.load_baseline()["pairs"]["expanded"]["expect"])
        self.assertIn("editor: 0 matches on web (none), need 1", problems)
        self.assertIn('selector editor: was null, now {"web": [], "desktop": ["ckeditor"]}', problems)
        self.assertIn("new data-tid desktop only: ckeditor", problems)

    def test_a_new_control_on_one_side_is_caught(self):
        w = web("collapsed")
        w["c"].append({"t": "button", "tid": "newMessageCommands-schedule-send", "al": "Send"})
        problems = cd.check(self.pair_diff("collapsed", w=w), cd.load_baseline()["pairs"]["collapsed"]["expect"])
        self.assertTrue(any(p.startswith("send: 2 matches on web") for p in problems), problems)
        self.assertIn("new data-tid web only: newMessageCommands-schedule-send", problems)

    def test_a_narrowed_stager_selector_is_caught(self):
        sels = {**cd.selectors(), "attach": "[data-tid=newMessageCommands-FilePicker]"}
        problems = cd.check(self.pair_diff("collapsed", sels=sels), cd.load_baseline()["pairs"]["collapsed"]["expect"])
        self.assertIn("attach: 0 matches on desktop (none), need 1", problems)

    def test_selectors_come_from_the_stager(self):
        with patch.object(ds, "ATTACH_SEL", "[data-tid=nothing]"):
            self.assertEqual(cd.selectors()["attach"], "[data-tid=nothing]")
            self.assertIn("[data-tid=nothing]", cd.capture_js())

    # ---- the capture script: same skeleton back, nothing private --------------------------------------
    def test_capture_reads_back_the_skeleton_and_the_matches(self):
        for name, tree in (("web", web("expanded")), ("desktop", desk("draft-with-notice"))):
            with self.subTest(name):
                self.dom.ev(f"document.body.innerHTML={json.dumps(cd.to_html(tree))};true")
                r = self.dom.ev(cd.capture_js())
                self.assertTrue(r["footer"])
                self.assertTrue(r["editorInFooter"])
                self.assertEqual({k: r[k] for k in ("matches", "outer")},
                                 {k: v for k, v in self.side(tree).items() if k != "tree"})
                self.assertEqual(cd.tids(r["tree"]), cd.tids(tree))

    def test_capture_drops_text_names_and_addresses(self):
        tree = desk("draft-with-notice")
        self.dom.ev(f"document.body.innerHTML={json.dumps(cd.to_html(tree))};"
                    "const ed=document.querySelector('[data-tid=ckeditor]');ed.innerHTML='<p>Fixturesecret plan</p>';"
                    "const f=document.querySelector('[data-tid=message-pane-footer]');"
                    "f.insertAdjacentHTML('beforeend','<div aria-label=\"Chat with Ann Lee\">Ann Lee</div>"
                    "<span data-tid=\"people-picker-selected-user-ann.lee@example.com\">Ann</span>"
                    "<div data-tid=\"file-chiclet-plan for Ann.mp4\" role=\"group\"></div>"
                    "<button data-tid=\"file-chiclet-close\" aria-label=\"Remove attachment\"></button>"
                    "<x-ab12cd34-5678-90ab-cdef-1234567890ab></x-ab12cd34-5678-90ab-cdef-1234567890ab>');true")
        r = self.dom.ev(cd.capture_js())
        s = json.dumps(r)
        for leak in ("Fixturesecret", "Ann", "example.com", "plan for", "@"):
            self.assertNotIn(leak, s)
        self.assertIn('"people-picker-selected-user-*"', s)
        self.assertIn('"file-chiclet-close"', s)
        self.assertIn('"Remove attachment"', s)
        self.assertNotIn('"c"', json.dumps(find(r["tree"], lambda n: n.get("editor"))))

    def test_committed_skeletons_carry_no_text_or_names(self):
        for path in [*FIX.glob("web-*.json"), FIX / "desktop-live-collapsed.json",
                     HERE / "fixtures" / "teams-desktop-compose" / "footers.json"]:
            def walk(n):
                for k, v in n.items():
                    if k == "c":
                        for c in v:
                            walk(c)
                    elif k in ("text", "style", "hidden", "editor"):
                        self.assertIs(v, True, (path.name, k))
                    elif k == "al":
                        self.assertRegex(v, cd.LABEL_OK, path.name)
                    elif k in ("t", "tid", "role", "ce"):
                        self.assertRegex(v, r"^[A-Za-z0-9_ ?*-]{1,60}$", (path.name, k))
                    elif k not in ("unexpected",):
                        self.fail(f"{path.name}: unexpected field {k}")
            data = json.loads(path.read_text())
            for tree in ([data["tree"]] if "tree" in data else [v["tree"] for v in data.values()]):
                walk(tree)


class CaptureReadOnly(unittest.TestCase):
    """capture() over a port, with a fake port: it only ever evaluates, and picks the side from the engine."""

    def fake(self, version, pages, value):
        sent = []

        class Cdp:
            def __init__(self, url):
                self.url = url

            def ev(self, expr):
                sent.append(("Runtime.evaluate", self.url))
                return value(self.url) if callable(value) else value

            def close(self):
                pass

        def http(port, path, timeout=2.0):
            return version if path == "/json/version" else pages
        return Cdp, http, sent

    def test_the_app_is_the_desktop_side_and_only_evaluate_is_sent(self):
        pages = [{"type": "page", "id": "A", "title": "x", "url": "https://teams.cloud.microsoft/v2/",
                  "webSocketDebuggerUrl": "ws://a"}]
        Cdp, http, sent = self.fake({"Browser": "Edg/143.0"}, pages, {"footer": True, "tree": {"t": "div"},
                                                                       "matches": {}, "outer": {}, "editorInFooter": True})
        with patch.object(cd, "http_json", http):
            r = cd.capture(9, cdp=Cdp)
        self.assertEqual((r["side"], r["engine"]), ("desktop", "Edg"))
        self.assertEqual({m for m, _ in sent}, {"Runtime.evaluate"})

    def test_a_browser_only_reads_teams_tabs_and_says_when_no_chat_is_open(self):
        pages = [{"type": "page", "id": "M", "title": "mail", "url": "https://mail.example.com/",
                  "webSocketDebuggerUrl": "ws://m"},
                 {"type": "page", "id": "T", "title": "Teams", "url": "https://teams.cloud.microsoft/",
                  "webSocketDebuggerUrl": "ws://t"}]
        Cdp, http, sent = self.fake({"Browser": "Chrome/150"}, pages, {"footer": False, "editor": False})
        with patch.object(cd, "http_json", http):
            with self.assertRaises(cd.CaptureError) as e:
                cd.capture(9, cdp=Cdp)
        self.assertEqual(sent, [("Runtime.evaluate", "ws://t")])
        self.assertEqual(e.exception.code, 1)
        self.assertIn("capture never clicks", str(e.exception))

    def test_the_default_socket_refuses_everything_but_evaluate(self):
        import teams_live_transcript as tlt
        self.assertEqual(tlt.ReadOnlyCDP.ALLOWED, frozenset({"Runtime.evaluate"}))
        sock = tlt.ReadOnlyCDP.__new__(tlt.ReadOnlyCDP)
        for m in ("Input.dispatchMouseEvent", "Input.insertText", "Page.navigate", "DOM.focus"):
            with self.assertRaises(tlt.LiveError):
                sock.guard(m)


class DiffCli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cd.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def cap(self, d, matches):
        p = Path(d) / f"{len(os.listdir(d))}.json"
        p.write_text(json.dumps({"tree": {"t": "div", "tid": "message-pane-footer"}, "matches": matches,
                                 "outer": {}, "selectors_hash": "x"}))
        return str(p)

    def test_clean_pair_exits_0_and_a_missing_send_exits_1(self):
        one = {"editor": ["ckeditor"], "attach": ["newMessageCommands-FilePicker"], "send": ["newMessageCommands-send"]}
        with tempfile.TemporaryDirectory() as d:
            a, b = self.cap(d, one), self.cap(d, one)
            self.assertEqual(self.run_cli("diff", a, b)[0], 0)
            c = self.cap(d, {**one, "send": []})
            rc, out, _ = self.run_cli("diff", a, c)
            self.assertEqual(rc, 1)
            self.assertIn("PROBLEM  send: 0 matches on desktop (none), need 1", out)

    @unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), WHY_NOT or "")
    def test_the_web_skeleton_diffs_against_the_live_desktop_capture(self):
        # the pair inf's run refused (a bare skeleton) and then failed on send: now it runs and is clean
        rc, out, err = self.run_cli("diff", str(FIX / "web-collapsed.json"), str(FIX / "desktop-live-collapsed.json"))
        self.assertEqual(rc, 0, out + err)
        self.assertIn("OK: no parity problem", out)
        self.assertIn("differs  send: web newMessageCommands-send | desktop div[role=toolbar], newMessageCommands-send",
                      out)
        self.assertIn("web-collapsed.json's skeleton in jsdom", err)
        self.assertIn("desktop-live-collapsed.json's skeleton in jsdom", err)
        self.assertIn("web-collapsed.json carries no aria-labels", err)
        rc, out, _ = self.run_cli("diff", str(FIX / "web-collapsed.json"), str(FIX / "desktop-live-collapsed.json"),
                                  "--expect", "collapsed-live")
        self.assertEqual(rc, 0, out)
        self.assertIn("matches the baseline", out)

    @unittest.skipIf(WHY_NOT and not os.environ.get("WHOSAID_REQUIRE_DOM_TEST"), WHY_NOT or "")
    def test_the_live_capture_against_itself_is_clean(self):
        p = str(FIX / "desktop-live-collapsed.json")
        rc, out, _ = self.run_cli("diff", p, p)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("PROBLEM", out)
        self.assertNotIn("baseline", out)  # no --expect, so no baseline claim

    def test_a_bare_skeleton_without_jsdom_is_bad_usage(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text(json.dumps({"tree": {"t": "div"}}))
            with patch.object(cd, "JSDOM_DIR", Path(d) / "none"):
                rc, _, err = self.run_cli("diff", str(p), str(p))
        self.assertEqual(rc, 2)
        self.assertIn("needs bun and jsdom", err)

    def test_a_file_with_no_tree_is_bad_usage(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text(json.dumps({"matches": {}}))
            rc, _, err = self.run_cli("diff", str(p), str(p))
        self.assertEqual(rc, 2)
        self.assertIn("not a compose capture", err)

    def test_unknown_expect_pair_is_bad_usage(self):
        one = {"editor": ["ckeditor"], "attach": ["a"], "send": ["s"]}
        with tempfile.TemporaryDirectory() as d:
            a = self.cap(d, one)
            rc, _, err = self.run_cli("diff", a, a, "--expect", "nope")
        self.assertEqual(rc, 2)
        self.assertIn("no pair 'nope'", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
