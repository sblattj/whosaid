#!/usr/bin/env python3
"""Offline tests for lib/drafts.py, the drafts outbox (GitHub issues #165 and #166)."""

import hashlib
import json
import os
import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import drafts  # noqa: E402
import search  # noqa: E402
import teams_channel_target  # noqa: E402

GOOD_CLAIMS = {
    "claims": [
        {"key": "a", "text": "two records are needed", "kind": "code", "verdict": "confirmed",
         "evidence": "infra/dns.tf:12"},
        {"key": "b", "text": "the provider supports wildcards", "kind": "tech", "verdict": "confirmed",
         "evidence": "https://example.com/docs/wildcards"},
        {"key": "c", "text": "an old plan", "kind": "people", "verdict": "refuted", "dropped": True,
         "evidence": "meeting 2026-01-05 00:07"},
    ],
    "stakeholders": [{"name": "Test Person", "speaker": "Test_Person", "why": "owns dns",
                      "searched": ["dns records"]}],
    "docs": [],
}


class DraftsBase(unittest.TestCase):
    # Most tests build rival drafts with separate=True (a second draft always, #279). Pinned off so the
    # word-limit checks see unmerged drafts; AlwaysMergeTest sets None: the real config.
    ALWAYS_MERGE = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="whosaid-drafts-")
        self.root = Path(self.tmp.name)
        self.page = self.root / "page.html"
        self.page.write_text("<html>x</html>")
        self.stager_log = self.root / "stager.log"
        stager = self.root / "fake-stager.py"
        stager.write_text(
            "import json, os, sys\n"
            f"open({str(self.stager_log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], "
            "'lock': os.environ.get('TEAMS_OUTBOX_LOCK')}) + '\\n')\n"
            "print('{\"sent\": false}')\n")
        self.env = patch.dict(os.environ, {
            "WHOSAID_DRAFTS_DIR": str(self.root / "drafts"),
            "WHOSAID_SESSIONS_DIR": str(self.root / "sessions"),
            "WHOSAID_DRAFTS_STAGER": f"{sys.executable} {stager}",
            "CLAUDE_CODE_SESSION_ID": "sess-1111",
            "WHOSAID_DRAFTS_NO_HISTORY": "1",
            "WHOSAID_TEAMS_CACHE": "off",
            "WHOSAID_WORKSPACE": "",
            # never probe a real Teams app on this machine: stage reports which stager and port it uses
            "WHOSAID_TEAMS_CDP_PORT": "1",
            "WHOSAID_CDP_PORT": "",
        })
        self.env.start()
        # the MCP tools fall back to the installed watcher's workspace: never this machine's real one
        self.agents = patch("watch.installed_agent_workspaces", return_value=[])
        self.agents.start()
        self.merge_pin = patch("drafts.always_merge", return_value=self.ALWAYS_MERGE) \
            if self.ALWAYS_MERGE is not None else None
        if self.merge_pin:
            self.merge_pin.start()
        (self.root / "sessions").mkdir()
        (self.root / "sessions" / "1.json").write_text(json.dumps(
            {"sessionId": "sess-1111", "name": "worker-a", "pid": os.getpid(), "cwd": "/repo/a"}))

    def tearDown(self):
        if self.merge_pin:
            self.merge_pin.stop()
        self.agents.stop()
        self.env.stop()
        self.tmp.cleanup()

    def picked_port(self, argv, env):
        """The port the real stager would use for this command, without connecting to a browser."""
        i = next(k for k, a in enumerate(argv) if a.endswith("drafts_stager.py"))
        code = ("import sys, drafts_stager as d\n"
                "a = d.parse_args(sys.argv[1:])\n"
                "d.resolve_port(a)\n"
                "print(a.cdp_port)")
        r = subprocess.run([sys.executable, "-c", code, *argv[i + 1:]], capture_output=True, text=True, env=env,
                           cwd=Path(drafts.__file__).parent, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return int(r.stdout.split()[-1])

    def assert_closed(self, port):
        import socket
        self.assertNotIn(port, (9222, 9333))
        with socket.socket() as s:
            s.settimeout(2)
            self.assertNotEqual(s.connect_ex(("127.0.0.1", port)), 0, f"port {port} is open")

    def stager_calls(self):
        if not self.stager_log.exists():
            return []
        return [json.loads(x) for x in self.stager_log.read_text().splitlines()]

    def ready(self, to="Test Person", topic="dns records", **kw):
        r = drafts.new(to, topic, [str(self.page)], **kw)
        drafts.write(r["id"], text="Hi, can you add the two DNS records?", **GOOD_CLAIMS)
        drafts.verify(r["id"])
        return r["id"]


class VoiceLintVerifyTest(DraftsBase):
    """verify runs lib/voice_lint.py: shape rules (B) fail under enforce, the rest only warn."""

    TEMPLATE = ("Hi Quill, the widget build needs two flags.\n\n"
                "Steps are in the attached page. Thanks!")

    def ws(self, body: str) -> Path:
        ws = self.root / "ws"
        ws.mkdir(exist_ok=True)
        (ws / "whosaid.toml").write_text(body)
        os.environ["WHOSAID_WORKSPACE"] = str(ws)
        return ws

    def draft(self, text: str) -> str:
        did = drafts.new("Quill Example", "widget flags", [str(self.page)])["id"]
        drafts.write(did, text=text, **GOOD_CLAIMS)
        return did

    def test_default_warns_and_verifies(self):
        did = self.draft(self.TEMPLATE)
        r = drafts.verify(did)
        self.assertEqual(r["voice_lint"], "warn")
        self.assertEqual({w.split(":")[0] for w in r["voice_warnings"]},
                         {"voice B max_paragraphs", "voice B greeting", "voice B closers"})
        self.assertEqual(drafts.state(drafts.load(did)), "verified")

    def test_enforce_fails_each_shape_rule_with_its_line(self):
        self.ws('[drafts]\nvoice_lint = "enforce"\n')
        did = self.draft(self.TEMPLATE)
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(did)
        msg = str(cm.exception)
        self.assertIn('voice B max_paragraphs: 2 paragraphs > 1, second paragraph starts "Steps are in', msg)
        self.assertIn('voice B greeting: opens with a greeting, at "Hi Quill, the widget', msg)
        self.assertIn('voice B closers: closer "attached page", "thanks!", at "Steps are in', msg)
        self.assertIn(f"whosaid drafts verify {did} --voice warn --reason R", msg)
        self.assertEqual(drafts.state(drafts.load(did)), "drafting")

    def test_enforce_passes_one_paragraph_and_only_warns_on_group_a(self):
        self.ws('[drafts]\nvoice_lint = "enforce"\n')
        long = "the widget build needs two flags and " + "a gadget " * 30 + "so want me to file them?"
        did = self.draft(long)
        r = drafts.verify(did)
        self.assertEqual(r["voice_lint"], "enforce")
        rules = {w.split(":")[0] for w in r["voice_warnings"]}
        self.assertEqual(rules, {"voice A max_words", "voice A ask_phrases"})

    def test_off_skips_and_bad_mode_is_refused(self):
        self.ws('[drafts]\nvoice_lint = "off"\n')
        did = self.draft(self.TEMPLATE)
        self.assertEqual(drafts.verify(did)["voice_warnings"], [])
        self.ws('[drafts]\nvoice_lint = "strict"\n')
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(did)
        self.assertIn("enforce, warn, off", str(cm.exception))

    def test_profile_override_from_toml(self):
        self.ws('[drafts]\nvoice_lint = "enforce"\n[drafts.voice]\nbanned_words = ["zorp"]\n'
                'groups = { banned_words = "B" }\n')
        did = self.draft("please zorp the widget today")
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(did)
        self.assertIn('voice B banned_words: "zorp", at "please zorp the widget today"', str(cm.exception))
        self.ws('[drafts.voice]\nmax_wordz = 3\n')
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(did)
        self.assertIn("unknown [drafts.voice] keys: max_wordz", str(cm.exception))

    def test_per_draft_override_needs_a_reason_and_is_logged(self):
        self.ws('[drafts]\nvoice_lint = "enforce"\n')
        did = self.draft(self.TEMPLATE)
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(did, voice="warn")
        self.assertIn("needs --reason", str(cm.exception))
        r = drafts.verify(did, voice="warn", reason="a formal note the recipient asked for")
        self.assertEqual(r["voice_lint"], "warn")
        m = drafts.load(did)
        self.assertEqual(m["voice_lint"]["reason"], "a formal note the recipient asked for")
        self.assertIn("voice_lint", [h["event"] for h in m["history"]])
        drafts.write(did, text=self.TEMPLATE + " Again.")
        drafts.verify(did)  # the override stays across edits
        with self.assertRaises(drafts.DraftsError):  # cleared: the toml's enforce applies again
            drafts.verify(did, voice="clear")
        self.assertNotIn("voice_lint", drafts.load(did))

    def test_lint_reads_only(self):
        self.ws('[drafts]\nvoice_lint = "enforce"\n')
        bad, good = self.draft(self.TEMPLATE), drafts.new("Wren Example", "gadget")["id"]
        drafts.write(good, text="can you flip the gadget flag today?", **GOOD_CLAIMS)
        before = {d: (drafts.ddir(d) / "draft.json").read_bytes() for d in (bad, good)}
        r = drafts.lint(all_open=True)
        self.assertEqual(r["would_fail"], 1)
        self.assertEqual({d["id"]: d["would_fail"] for d in r["drafts"]}, {bad: True, good: False})
        self.assertEqual(before, {d: (drafts.ddir(d) / "draft.json").read_bytes() for d in (bad, good)})
        from contextlib import redirect_stdout
        import io
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(drafts.main(["lint", good]), 0)
            self.assertEqual(drafts.main(["lint", "--all"]), 1)
        self.assertIn(f"{bad}  FAIL  voice lint enforce", out.getvalue())

    def test_cli_verify_prints_warnings_and_takes_override(self):
        did = self.draft(self.TEMPLATE)
        from contextlib import redirect_stderr, redirect_stdout
        import io
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(drafts.main(["verify", did]), 0)
        self.assertIn("warning: voice B greeting", err.getvalue())
        self.ws('[drafts]\nvoice_lint = "enforce"\n')
        drafts.write(did, text=self.TEMPLATE + " Again.")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(drafts.main(["verify", did]), 1)
            self.assertEqual(drafts.main(["verify", did, "--voice", "off", "--reason", "one-off"]), 0)


class OutboxTest(DraftsBase):
    def test_owner_recorded_from_session_registry(self):
        m = drafts.load(drafts.new("Test Person", "dns")["id"])
        self.assertEqual(m["owner"]["sessionId"], "sess-1111")
        self.assertEqual(m["owner"]["name"], "worker-a")
        self.assertEqual(m["owner"]["cwd"], "/repo/a")
        self.assertIn("claude --resume sess-1111", m["owner"]["resume"])
        self.assertTrue(drafts.summary(m)["owner_live"])
        self.assertEqual([d["id"] for d in drafts.listing(mine=True)], [m["id"]])

    def test_verify_gates(self):
        did = drafts.new("Test Person", "dns", [str(self.page)])["id"]
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(did)
        for want in ("draft.md missing", "no claims", "stakeholders[] empty"):
            self.assertIn(want, str(e.exception))
        bad = json.loads(json.dumps(GOOD_CLAIMS))
        bad["claims"][1]["evidence"] = "I remember it"
        bad["claims"][2]["dropped"] = False
        bad["claims"][0]["verdict"] = "probably"
        bad["stakeholders"][0]["searched"] = []
        drafts.write(did, text="Hi \u2014 there", **bad)
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(did)
        msg = str(e.exception)
        for want in ("em dash", "verdict must be", "refuted but not marked dropped", "needs a doc URL",
                     "no whosaid topics searched"):
            self.assertIn(want, msg)
        drafts.write(did, text="Hi there", **GOOD_CLAIMS)
        self.assertEqual(drafts.verify(did)["confirmed"], 2)
        self.assertEqual(drafts.state(drafts.load(did)), "verified")

    def test_verify_refuses_evidence_with_uncertain_speaker(self):
        """#216: a search hit flagged attribution_uncertain is not anyone's agreement."""
        did = drafts.new("Test Person", "dns", [str(self.page)])["id"]
        claims = json.loads(json.dumps(GOOD_CLAIMS))
        hit = {"meeting": "2026-01-05_sync", "t_str": "00:00:04", "speaker": "Alice_Example",
               "text": "Exactly, right.", "attribution_uncertain": True}
        claims["claims"][0]["evidence"] = [hit]
        drafts.write(did, text="Hi there", **claims)
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(did)
        self.assertIn("speaker is uncertain", str(e.exception))
        claims["claims"][0]["evidence"] = [{**hit, "attribution_uncertain": False}]
        drafts.write(did, text="Hi there", **claims)
        self.assertEqual(drafts.verify(did)["confirmed"], 2)

    def test_edit_after_verify_is_stale_and_stage_refuses(self):
        did = self.ready()
        with open(drafts.ddir(did) / "draft.md", "a") as f:
            f.write("one more line\n")
        self.assertEqual(drafts.state(drafts.load(did)), "stale, edited after verify")
        r = drafts.stage([did])
        self.assertEqual(r["staged"], [])
        self.assertIn("re-verify", r["failed"][0]["why"])
        self.assertEqual(self.stager_calls(), [])

    def test_page_edit_makes_it_stale(self):
        did = self.ready()
        self.page.write_text("<html>changed</html>")
        self.assertTrue(drafts.state(drafts.load(did)).startswith("stale"))

    def test_rival_draft_blocks_stage_until_dropped(self):
        did = self.ready()
        other = drafts.new("Test Person", "other", separate=True)
        self.assertIn("open draft(s) to Test Person", other["note"])
        self.assertNotEqual(other["id"], did)
        self.assertIn("other open draft", drafts.stage([did], dry_run=True)["failed"][0]["why"])
        drafts.close(other["id"], "dropped", "dup")
        self.assertEqual(len(drafts.stage([did], dry_run=True)["would_run"]), 1)

    def test_a_staged_draft_restages_into_its_chat_with_replace_or_force(self):
        # the record says staged, but Teams may no longer hold it (cleared, or another chat open): a plain stage
        # skips and says how, replace or force reopens the chat and puts it back
        did = self.ready()
        drafts.stage([did])
        n = len(self.stager_calls())
        skip = drafts.stage([did])["skipped"][0]
        self.assertIn("--replace", skip["why"])
        self.assertEqual(len(self.stager_calls()), n)
        for kw in ({"replace": True}, {"force": True}):
            r = drafts.stage([did], **kw)
            self.assertEqual([x["id"] for x in r["staged"]], [did], (kw, r))
            self.assertIn("--replace", self.stager_calls()[-1]["argv"])
        self.assertEqual(len(self.stager_calls()), n + 2)

    def test_stage_runs_stager_with_lock_then_restage_replaces(self):
        did = self.ready()
        r = drafts.stage([did])
        self.assertEqual([s["id"] for s in r["staged"]], [did])
        call = self.stager_calls()[0]
        self.assertEqual(call["argv"][:2], ["--chat", "Test Person"])
        self.assertIn("--attach", call["argv"])
        self.assertNotIn("--replace", call["argv"])
        self.assertTrue(call["lock"].endswith(".outbox.lock"))
        self.assertFalse((drafts.root() / ".outbox.lock").exists(), "lock released")
        self.assertEqual(drafts.state(drafts.load(did)), "staged")
        self.assertEqual(drafts.stage([did])["skipped"][0]["id"], did)
        drafts.write(did, text="Hi, revised.")
        drafts.verify(did)
        self.assertEqual(drafts.state(drafts.load(did)), "verified, changed since staged")
        drafts.stage([did])
        self.assertIn("--replace", self.stager_calls()[-1]["argv"])
        self.assertIn("--only-these-attachments", self.stager_calls()[-1]["argv"])

    def test_a_draft_without_a_page_verifies_and_stages_with_no_attach(self):
        """#251: a page is opt-in. A plain message verifies and stages with no --attach, and nothing is sent."""
        did = drafts.new("Test Person", "dns records")["id"]
        self.assertEqual(drafts.load(did)["pages"], [])
        drafts.write(did, text="we need two DNS records, where do ops tickets like this go?", **GOOD_CLAIMS)
        self.assertEqual(drafts.verify(did)["confirmed"], 2)
        self.assertEqual(drafts.state(drafts.load(did)), "verified")
        self.assertEqual(len(drafts.stage([did], dry_run=True)["would_run"]), 1)
        self.assertEqual(self.stager_calls(), [], "a dry run runs no stager")
        r = drafts.stage([did])
        self.assertEqual([s["id"] for s in r["staged"]], [did])
        call = self.stager_calls()[-1]
        self.assertEqual(call["argv"][:2], ["--chat", "Test Person"])
        self.assertNotIn("--attach", call["argv"])
        self.assertEqual(drafts.state(drafts.load(did)), "staged")
        self.assertNotEqual(drafts.load(did)["status"], "sent", "staging never sends")

    def test_detaching_the_only_page_restages_without_attach_and_clears_the_old_chip(self):
        """#251: dropping the page from a staged draft restages with --only-these-attachments and no --attach,
        so the stager removes the page chip it put in the compose box."""
        did = self.ready()
        drafts.stage([did])
        self.assertIn("--attach", self.stager_calls()[-1]["argv"])
        drafts.write(did, remove_pages=[str(self.page)])
        self.assertEqual(drafts.load(did)["pages"], [])
        drafts.verify(did)
        self.assertEqual(drafts.state(drafts.load(did)), "verified, changed since staged")
        drafts.stage([did])
        argv = self.stager_calls()[-1]["argv"]
        self.assertNotIn("--attach", argv)
        self.assertIn("--replace", argv)
        self.assertIn("--only-these-attachments", argv)

    def test_supersedes_marks_old_and_replaces(self):
        old = self.ready()
        drafts.stage([old])
        new = self.ready(topic="dns v2", supersedes=old)
        drafts.stage([new])
        self.assertEqual(drafts.load(old)["status"], "superseded")
        self.assertIn("--replace", self.stager_calls()[-1]["argv"])

    def test_replace_flag_passes_replace_for_a_never_staged_draft(self):
        did = self.ready()
        plain = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertNotIn("--replace", plain)
        self.assertNotIn("--only-these-attachments", plain)
        argv = drafts.stage([did], dry_run=True, replace=True)["would_run"][0]["argv"]
        self.assertIn("--replace", argv)
        self.assertIn("--only-these-attachments", argv)
        drafts.stage([did], replace=True)
        self.assertIn("--replace", self.stager_calls()[-1]["argv"])

    def test_cli_stage_accepts_replace(self):
        did = self.ready()
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        out = subprocess.run([sys.executable, str(lib), "stage", did, "--replace"],
                             capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("unrecognized", out.stderr)
        self.assertIn("--replace", self.stager_calls()[-1]["argv"])

    def test_merged_from_a_staged_draft_replaces_on_stage(self):
        """#190: old draft staged, folded into a new one and dropped: the compose box still holds its text."""
        old = self.ready()
        drafts.stage([old])
        new = drafts.new("Test Person", "dns again", [str(self.page)], separate=True)["id"]
        drafts.merge(new, [old], text="Merged message.", force=True)
        self.assertEqual(drafts.load(old)["status"], "dropped")
        drafts.write(new, text="Merged message.", **GOOD_CLAIMS)
        drafts.verify(new)
        merged = next(e for e in drafts.load(new)["history"] if e["event"] == "merged")
        self.assertEqual(merged["staged_from"], [old])
        drafts.stage([new])
        argv = self.stager_calls()[-1]["argv"]
        self.assertIn("--replace", argv)
        self.assertIn("--only-these-attachments", argv)

    def test_merged_from_an_unstaged_draft_does_not_replace(self):
        old = self.ready()
        new = drafts.new("Test Person", "dns again", [str(self.page)], separate=True)["id"]
        drafts.merge(new, [old], text="Merged message.", force=True)
        drafts.write(new, text="Merged message.", **GOOD_CLAIMS)
        drafts.verify(new)
        drafts.stage([new])
        self.assertNotIn("--replace", self.stager_calls()[-1]["argv"])

    def test_live_lock_refuses_and_dead_lock_is_reclaimed(self):
        did = self.ready()
        lk = drafts.root() / ".outbox.lock"
        lk.mkdir()
        (lk / "owner.json").write_text(json.dumps({"pid": os.getpid(), "at": "now", "what": "test"}))
        with self.assertRaises(drafts.DraftsError):
            drafts.stage([did])
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        (lk / "owner.json").write_text(json.dumps({"pid": dead.pid, "at": "then", "what": "old"}))
        self.assertEqual(len(drafts.stage([did])["staged"]), 1)

    def test_lock_without_owner_file_is_held_while_young(self):
        did = self.ready()
        lk = drafts.root() / ".outbox.lock"
        lk.mkdir()
        with self.assertRaises(drafts.DraftsError):
            drafts.stage([did])
        old = time.time() - 60
        os.utime(lk, (old, old))
        self.assertEqual(len(drafts.stage([did])["staged"]), 1)
        self.assertEqual([p.name for p in drafts.root().iterdir() if p.name.startswith(".outbox")], [])

    def test_release_leaves_someone_elses_lock(self):
        lk = drafts.root() / ".outbox.lock"
        lk.mkdir()
        (lk / "owner.json").write_text(json.dumps({"pid": os.getpid() + 999999, "at": "x", "what": "other"}))
        drafts.release_lock()
        self.assertTrue(lk.exists())

    def test_git_timeout_is_a_drafts_error(self):
        with patch.object(drafts.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 30)):
            with self.assertRaises(drafts.DraftsError) as e:
                drafts.git_authors(str(self.root), [])
        self.assertIn("over 30s", str(e.exception))

    def test_stage_all_does_one_per_run(self):
        a = self.ready(to="Person One")
        b = self.ready(to="Person Two")
        r = drafts.stage(all_ready=True)
        self.assertEqual(len(r["staged"]), 1)
        self.assertIn("run stage --all again", r["note"])
        r2 = drafts.stage(all_ready=True)
        self.assertEqual({s["id"] for s in r["staged"] + r2["staged"]}, {a, b})

    def test_no_stager_configured(self):
        did = self.ready()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": ""}):
            r = drafts.stage([did], dry_run=True)  # unset: the built-in stager (#168)
        self.assertIn("drafts_stager.py", r["would_run"][0]["argv"][6])

    def test_stager_failure_is_recorded_not_staged(self):
        did = self.ready()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": f"{sys.executable} -c 'import sys; sys.exit(4)'"}):
            r = drafts.stage([did])
        self.assertIn("stager exit 4", r["failed"][0]["why"])
        self.assertEqual(drafts.load(did)["status"], "verified")

    def test_stager_failure_why_drops_the_hands_off_line(self):
        """#221: the stager's hands-off heads-up is not part of the error a failure records."""
        did = self.ready()
        code = ("import sys; print('drafts_stager: hands off Teams: do not press Enter or Send in Teams until "
                "staging finishes', file=sys.stderr); print('drafts_stager: the real error', file=sys.stderr); sys.exit(1)")
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": f"{sys.executable} -c \"{code}\""}):
            r = drafts.stage([did])
        why = r["failed"][0]["why"]
        self.assertEqual(why, "stager exit 1: drafts_stager: the real error")
        self.assertNotIn("hands off", drafts.load(did)["history"][-1].get("err", "hands off?"))

    def test_detach_page(self):
        did = self.ready()
        drafts.write(did, remove_pages=[str(self.page)])
        self.assertEqual(drafts.load(did)["pages"], [])
        self.assertTrue(drafts.state(drafts.load(did)).startswith("stale"))
        with self.assertRaises(drafts.DraftsError):
            drafts.write(did, remove_pages=[str(self.page)])

    def test_other_live_session_refused_without_force(self):
        did = self.ready()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-2222"}):
            for fn in (lambda **k: drafts.write(did, text="hijack", **k), lambda **k: drafts.verify(did, **k),
                       lambda **k: drafts.close(did, "dropped", **k)):
                with self.assertRaises(drafts.DraftsError) as e:
                    fn()
                self.assertIn("belongs to live session", str(e.exception))
            drafts.write(did, text="forced", force=True)
        self.assertEqual(drafts.load(did)["owner"]["sessionId"], "sess-1111", "force keeps the live owner")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            drafts.write(did, text="the user at a terminal")

    def test_gone_owner_is_adopted(self):
        did = self.ready()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        m = drafts.load(did)
        m["owner"]["pid"] = dead.pid
        drafts.save(m)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-3333"}):
            drafts.write(did, text="picked up")
        m = drafts.load(did)
        self.assertEqual(m["owner"]["sessionId"], "sess-3333")
        self.assertIn("adopted", [h["event"] for h in m["history"]])

    def test_close_is_soft_and_final(self):
        did = self.ready()
        drafts.close(did, "sent")
        self.assertEqual(drafts.listing(), [])
        self.assertEqual([d["state"] for d in drafts.listing(include_closed=True)], ["sent"])
        dropped = self.ready(to="Other Person")
        drafts.close(dropped, "dropped")
        for fn in (lambda: drafts.write(dropped, text="x"), lambda: drafts.write(did, pages=[str(self.page)]),
                   lambda: drafts.close(did, "dropped"),
                   lambda: drafts.close(drafts.new("A B", "t")["id"], "deleted")):
            with self.assertRaises(drafts.DraftsError):
                fn()

    def test_unstage_returns_a_staged_draft_to_verified(self):
        did = self.ready()
        with self.assertRaises(drafts.DraftsError):
            drafts.unstage(did)  # verified, not staged
        drafts.stage([did])
        self.assertEqual(drafts.state(drafts.load(did)), "staged")
        r = drafts.unstage(did, "cleared from Teams web")
        m = drafts.load(did)
        self.assertEqual((r["state"], m["status"]), ("verified", "verified"))
        self.assertNotIn("staged_at", m)
        self.assertEqual((m["history"][-1]["event"], m["history"][-1]["why"]), ("unstaged", "cleared from Teams web"))
        drafts.stage([did])  # restage starts fresh: the box was cleared, so no --replace
        self.assertNotIn("--replace", self.stager_calls()[-1]["argv"])
        self.assertEqual(drafts.main(["unstage", did, "--reason", "r"]), 0)

    def test_bad_ids_refused(self):
        for bad in ("../x", ".outbox.lock", ""):
            with self.assertRaises(drafts.DraftsError):
                drafts.load(bad)

    def test_cli_list_and_show(self):
        did = self.ready()
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        out = subprocess.run([sys.executable, str(lib), "list"], capture_output=True, text=True, env=os.environ)
        self.assertIn(did, out.stdout)
        self.assertIn("worker-a", out.stdout)
        out = subprocess.run([sys.executable, str(lib), "show", did, "--json"], capture_output=True, text=True,
                             env=os.environ)
        self.assertEqual(json.loads(out.stdout)["gate"], [])


class StakeholdersTest(DraftsBase):
    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()
        (self.ws / "whosaid.toml").write_text("[search]\nembed = false\n")
        today = datetime.now()
        self.meet(today - timedelta(days=400), "Old_Voice", "the dns records migration plan is mine")
        self.meet(today - timedelta(days=3), "Test_Person", "dns records need a wildcard for staging")
        self.meet(today - timedelta(days=2), "SPEAKER_03", "dns records again")
        search.build(self.ws, embed=False)

    def meet(self, when, speaker, text):
        folder = self.ws / when.strftime("%Y-%m-%d-%H%M")
        folder.mkdir()
        (folder / "call.speakers.txt").write_text(f"[00:01:00] {speaker}: {text}\n")

    def test_ranks_recent_named_speakers(self):
        r = drafts.stakeholders(self.ws, ["dns records"])
        names = [p["speaker"] for p in r["stakeholders"]]
        self.assertEqual(names[0], "Test_Person")
        self.assertIn("Old_Voice", names)
        self.assertNotIn("SPEAKER_03", names)
        self.assertEqual(r["stakeholders"][0]["newest"]["text"][:8], "dns reco")
        self.assertEqual(drafts.stakeholders(self.ws, ["dns records"], exclude=["Test Person"])
                         ["stakeholders"][0]["speaker"], "Old_Voice")

    def test_git_authors_matched_to_speakers(self):
        repo = self.root / "repo"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "Test Person", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "Test Person", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "dns.tf").write_text("x")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "dns"], check=True, env=env)
        r = drafts.stakeholders(self.ws, ["dns records"], repo=str(repo), paths=["dns.tf"])
        top = r["stakeholders"][0]
        self.assertEqual(top["speaker"], "Test_Person")
        self.assertEqual(top["git_commits"], 1)

    def test_stale_check_flags_newer_statements(self):
        did = self.ready()
        self.assertEqual(drafts.stale_check(self.ws)["maybe_stale"], [])
        m = drafts.load(did)
        m["verified_at"] = (datetime.now().astimezone() - timedelta(days=10)).isoformat()
        drafts.save(m)
        hit = drafts.stale_check(self.ws)["maybe_stale"]
        self.assertEqual(hit[0]["id"], did)
        self.assertEqual(hit[0]["new_statements"][0]["speaker"], "Test_Person")


class ExtrasTest(DraftsBase):
    """#166: revisions, one draft per recipient, mentions, review page."""

    def session(self, sid, name, pid=None):
        (self.root / "sessions" / f"{sid}.json").write_text(json.dumps(
            {"sessionId": sid, "name": name, "pid": pid or os.getpid(), "cwd": f"/repo/{name}"}))

    def test_second_session_joins_the_open_draft_and_writes_a_revision(self):
        did = self.ready()
        self.session("sess-2222", "worker-b")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-2222"}):
            r = drafts.new("Test Person", "dns follow-up")
            self.assertTrue(r["joined"])
            self.assertEqual(r["id"], did)
            drafts.write(did, text="Hi, can you add the two DNS records today?")
        m = drafts.load(did)
        self.assertEqual(m["owner"]["sessionId"], "sess-1111", "the first writer stays the owner")
        self.assertEqual([c["name"] for c in m["contributors"]], ["worker-b"])
        self.assertEqual([r["by"]["name"] for r in m["revisions"]], ["worker-a", "worker-b"])
        self.assertTrue(drafts.state(m).startswith("stale"))
        self.assertEqual(len([d for d in drafts.all_drafts() if d["status"] in drafts.OPEN]), 1)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-3333"}):
            with self.assertRaises(drafts.DraftsError):
                drafts.write(did, text="not joined")

    def test_new_flag_makes_a_second_draft(self):
        did = self.ready()
        r = drafts.new("Test Person", "other", separate=True)
        self.assertFalse(r["joined"])
        self.assertNotEqual(r["id"], did)

    def test_revisions_show_and_diff(self):
        did = drafts.new("Test Person", "t")["id"]
        for t in ("one\n", "one\ntwo\n", "one\ntwo\n", "one\nthree\n"):
            drafts.write(did, text=t)
        m = drafts.load(did)
        self.assertEqual(len(m["revisions"]), 3, "an unchanged write keeps no revision")
        self.assertEqual(drafts.show(did, rev=1)["text"], "one")
        d = drafts.diff(did)
        self.assertEqual((d["from"], d["to"]), (2, 3))
        self.assertIn("-two", d["diff"])
        self.assertIn("+three", d["diff"])
        self.assertIn("+two", drafts.diff(did, 1, 2)["diff"])
        with self.assertRaises(drafts.DraftsError):
            drafts.show(did, rev=9)

    def test_draft_from_before_revisions_gets_rev_1(self):
        did = drafts.new("Test Person", "t")["id"]
        (drafts.ddir(did) / "draft.md").write_text("old text\n")
        m = drafts.load(did)
        m.pop("revisions")
        drafts.save(m)
        self.assertEqual(drafts.summary(drafts.load(did))["revisions"], 1)
        self.assertEqual(drafts.show(did, rev=1)["text"], "old text\n")
        drafts.write(did, text="new text\n")
        m = drafts.load(did)
        self.assertEqual(len(m["revisions"]), 2)
        self.assertIn("-old text", drafts.diff(did)["diff"])

    def test_hash_without_mentions_matches_the_prototype(self):
        did = self.ready()
        m = drafts.load(did)
        h = hashlib.sha256()
        d = drafts.ddir(did)
        for f in [str(d / "draft.md"), str(d / "claims.json"), *m["pages"]]:
            h.update(f.encode() + b"\0" + Path(f).read_bytes() + b"\0")
        self.assertEqual(drafts.content_hash(m), h.hexdigest()[:16])

    def test_mentions_are_staged_and_count_as_content(self):
        did = self.ready()
        drafts.write(did, mentions=["Other Person"])
        self.assertTrue(drafts.state(drafts.load(did)).startswith("stale"), "a mention change needs re-verify")
        drafts.verify(did)
        argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--mention") + 1], "Other Person")

    def test_html_review_page(self):
        did = self.ready()
        drafts.write(did, text="Hi <b>there</b>, records?")
        r = drafts.html_page(str(self.root / "out" / "review.html"))
        page = Path(r["path"]).read_text()
        self.assertEqual(r["drafts"], 1)
        self.assertIn("Test Person", page)
        self.assertIn("&lt;b&gt;there", page, "draft text is escaped")
        self.assertIn("worker-a", page)
        self.assertNotIn("\u2014", page)


class ChatHistoryTest(DraftsBase):
    """#166: stage reads the ingested chat first; mark-sent --check finds the sent message."""

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def chat(self, messages, chat="Test Person", when=None, chat_id=None):
        when = when or datetime.now()
        folder = self.ws / when.strftime("%Y-%m-%d-%H%M")
        folder.mkdir(exist_ok=True)
        segs = [{"start": 0, "end": 0, "speaker": spk, "epoch_ms": int(t.timestamp() * 1000), "mid": f"m{i}",
                 "text": text} for i, (t, spk, text) in enumerate(messages)]
        (folder / "teams.diarization.json").write_text(json.dumps({
            "base": "teams", "source": {"kind": "teams-chat", "chat_name": chat, "day": when.strftime("%Y-%m-%d"),
                                        **({"chat_id": chat_id} if chat_id else {})},
            "names": {}, "roles": {"Me_Self": "self"}, "segments": segs}))

    def test_stage_reports_the_chat_and_skips_a_draft_already_sent(self):
        did = self.ready()
        later = datetime.now() + timedelta(seconds=5)
        self.chat([(later - timedelta(minutes=3), "Test_Person", "morning, any news on dns?")])
        r = drafts.stage([did], ws=self.ws)
        ctx = r["context"][did]
        self.assertEqual(ctx["ingested"], 1)
        self.assertFalse(ctx["recent"][0]["self"])
        self.assertIsNone(ctx["already_sent"])
        self.assertEqual(len(r["staged"]), 1)
        drafts.write(did, text="Hi, can you add the two DNS records? Thanks")
        drafts.verify(did)
        self.chat([(later, "Me_Self", "Hi, can you add the two **DNS records**? thanks"),
                   (later + timedelta(seconds=30), "Test_Person", "sure")])
        r = drafts.stage([did], ws=self.ws)
        self.assertIn("already sent at", r["failed"][0]["why"])  # refused and marked sent since #228
        self.assertEqual(drafts.load(did)["status"], "sent")
        self.assertTrue(r["context"][did]["reply_since_ours"])
        self.assertEqual(len(self.stager_calls()), 1, "no second paste of a sent message")

    def test_group_ingested_under_its_raw_id_is_found_by_thread_id(self):
        # #219: ingest named an untitled group by its id; the draft lists the members
        did = self.ready(to="Alice Adams, Bob Brown", thread_id="19:grp@thread.v2")
        later = datetime.now() + timedelta(seconds=5)
        self.chat([(later - timedelta(minutes=3), "Bob_Brown", "morning both")],
                  chat="19:grp@thread.v2", chat_id="19:grp@thread.v2")
        self.chat([(later - timedelta(minutes=2), "Other_Person", "unrelated")], chat="Other Chat",
                  chat_id="19:other@thread.v2", when=datetime.now() - timedelta(minutes=1))
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual(r["context"][did]["ingested"], 1)
        self.chat([(later, "Me_Self", "Hi, can you add the two DNS records?")],
                  chat="19:grp@thread.v2", chat_id="19:grp@thread.v2")
        self.assertEqual([x["id"] for x in drafts.sent_check(self.ws)["sent"]], [did])

    def test_a_one_on_one_never_reads_the_group_named_like_it(self):
        # ingest gave the group the person's name and the 1:1 the suffix: by id, each reads only its own
        did = self.ready(to="Bob Brown", thread_id="19:dm@unq.gbl.spaces")
        later = datetime.now() + timedelta(seconds=5)
        self.chat([(later - timedelta(minutes=3), "Bob_Brown", "in the 1:1")], chat="Bob Brown (chat 1a2b3c)",
                  chat_id="19:dm@unq.gbl.spaces")
        self.chat([(later - timedelta(minutes=2), "Me_Self", "Hi, can you add the two DNS records?")],
                  chat="Bob Brown", chat_id="19:grp@thread.v2", when=datetime.now() - timedelta(minutes=1))
        ctx = drafts.stage([did], ws=self.ws)["context"][did]
        self.assertEqual(ctx["ingested"], 1)
        self.assertEqual(ctx["recent"][0]["text"], "in the 1:1")
        self.assertIsNone(ctx["already_sent"], "the group's message counted as this 1:1 draft sent")

    # ---- stage --edit / edit-sent (#176, #209) ----
    def edit_env(self):
        return patch.dict(os.environ, {"WHOSAID_DRAFTS_EDIT_STAGER": os.environ["WHOSAID_DRAFTS_STAGER"]})

    SENT = "Hi, can you add the two DNS records?"

    def sent_draft(self, extra=()):
        """A draft staged, then found in the chat as our message m0 (plus extra later messages)."""
        did = self.ready()
        drafts.stage([did], ws=self.ws)
        t = datetime.now() + timedelta(seconds=5)
        self.chat([(t, "Me_Self", self.SENT)] + [(t + timedelta(seconds=10 * (i + 1)), spk, txt)
                                                for i, (spk, txt) in enumerate(extra)])
        self.assertEqual([x["id"] for x in drafts.sent_check(self.ws)["sent"]], [did])
        return did

    def rewrite_chat(self, text, edited_ms=None, speaker="Me_Self"):
        """The chat-day folder again, with message m0 as Teams now shows it."""
        sc = next(self.ws.glob("*/teams.diarization.json"))
        data = json.loads(sc.read_text())
        seg = data["segments"][0]
        seg.update(text=text, speaker=speaker)
        if edited_ms:
            seg["edited_ms"] = edited_ms
        sc.write_text(json.dumps(data))

    def test_the_edit_path_cannot_reach_a_real_browser(self):
        """No fake stager named: the edit path starts the real one, and the port that one picks must be closed."""
        did = self.sent_draft()
        drafts.write(did, text="Hi, can you add the two [DNS records](https://example.com/dns)?",
                     claims=GOOD_CLAIMS["claims"] + [{"key": "d", "text": "the dns page", "kind": "code",
                                                      "verdict": "confirmed", "evidence": "docs/dns.md"}])
        drafts.verify(did)
        ran, real = [], subprocess.run

        def run(argv, *a, **kw):
            if any(str(x).endswith("drafts_stager.py") for x in argv):
                ran.append((argv, kw["env"]))
                return subprocess.CompletedProcess(argv, 1, "", "not started: a test")
            return real(argv, *a, **kw)
        with patch.object(drafts.subprocess, "run", side_effect=run):
            drafts.stage([did], ws=self.ws, edit=True)
        self.assertEqual(len(ran), 1, "the edit path did not start the built-in stager")
        self.assert_closed(self.picked_port(*ran[0]))

    def test_edit_flow_write_verify_stage_then_sent_check_sees_it_saved(self):
        did = self.sent_draft()
        m = drafts.load(did)
        self.assertEqual(drafts.state(m), "sent")
        self.assertEqual(m["sent_message"]["mid"], "m0")
        self.assertEqual(m["sent_text"].strip(), self.SENT)
        with self.assertRaisesRegex(drafts.DraftsError, "sent and unchanged"):
            drafts.verify(did)
        # the motivating case: the same words, now with a link
        new = "Hi, can you add the two [DNS records](https://example.com/dns)?"
        claims = GOOD_CLAIMS["claims"] + [{"key": "d", "text": "the dns page", "kind": "code",
                                           "verdict": "confirmed", "evidence": "docs/dns.md"}]
        drafts.write(did, text=new, claims=claims)
        with self.assertRaises(drafts.DraftsError):
            drafts.write(did, pages=[str(self.page)])  # attachments can't change on a sent message
        with self.assertRaises(drafts.DraftsError):
            drafts.write(did, mentions=["Someone"])
        self.assertEqual(drafts.state(drafts.load(did)), "sent, edit drafting")
        self.assertIn(did, [r["id"] for r in drafts.listing()], "a pending edit is open work")
        with self.edit_env():
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("not verified", r["failed"][0]["why"])
            self.assertEqual(drafts.verify(did)["state"], "sent, edit verified")
            r = drafts.stage([did], ws=self.ws, edit=True)
        self.assertEqual(r["failed"], [])
        self.assertEqual(r["staged"][0]["sent_message"]["mid"], "m0")
        call = self.stager_calls()[-1]
        argv = call["argv"]
        self.assertIn("--edit-sent", argv)
        self.assertNotIn("--attach", argv)
        self.assertEqual(Path(argv[argv.index("--match-file") + 1]).read_text(), self.SENT)
        self.assertTrue(call["lock"])
        m = drafts.load(did)
        self.assertEqual(drafts.state(m), "sent, edit staged")
        e = m["edits"][0]
        self.assertEqual((e["n"], e["mid"], e["from_text"], e["edited_at"]), (1, "m0", self.SENT, None))
        self.assertIn("[DNS records](https://example.com/dns)", e["to_text"])
        # not saved in Teams yet: the chat still holds the old text
        r = drafts.sent_check(self.ws)
        self.assertEqual(r["edited"], [])
        self.assertEqual(r["edit_not_seen"][0]["id"], did)
        # saved: ingest shows Teams' edit time on m0 (a link-only edit reads the same as plain text)
        edited = int(time.time() * 1000) + 60_000
        self.rewrite_chat("Hi, can you add the two DNS records?", edited_ms=edited)
        r = drafts.sent_check(self.ws)
        self.assertEqual([x["id"] for x in r["edited"]], [did])
        m = drafts.load(did)
        self.assertTrue(m["edits"][0]["edited_at"].endswith("Z"))
        self.assertEqual(m["edits"][0]["edited_at_source"], "teams")
        self.assertEqual(drafts.state(m), "sent", "the saved edit is the new baseline")
        self.assertNotIn(did, [x["id"] for x in drafts.listing()])
        self.assertIn("edited", [h["event"] for h in m["history"]])
        self.assertEqual(drafts.sent_check(self.ws)["edited"], [], "recorded once")
        self.assertEqual(drafts.summary(m)["edits"][0]["n"], 1)

    def test_sent_check_sees_an_edit_by_its_new_text(self):
        did = self.sent_draft()
        drafts.write(did, text="Hi, can you add the two DNS records today?")
        drafts.verify(did)
        with self.edit_env():
            drafts.stage([did], ws=self.ws, edit=True)
        self.rewrite_chat("Hi, can you add the two DNS records today?")
        self.assertEqual(len(drafts.sent_check(self.ws)["edited"]), 1)
        e = drafts.load(did)["edits"][-1]
        # seen by its text only: when it was seen, never the message's first-sent time (before the staging)
        self.assertGreaterEqual(e["edited_at"], e["staged_at"])
        self.assertEqual(e["edited_at_source"], "seen")

    def test_edit_refusals(self):
        with self.edit_env():
            did = self.ready()
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("not sent", r["failed"][0]["why"])
            did = self.sent_draft()
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("sent and unchanged", r["failed"][0]["why"])
            # a claims-only change is pending but changes nothing in the message
            drafts.write(did, docs=[{"url": "https://example.com/x", "what": "x"}])
            drafts.verify(did)
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("same as the sent message", r["failed"][0]["why"])
            drafts.write(did, text=self.SENT + "\n\nAlso a second paragraph that was never sent, which the "
                         "edit must not add to the message at all.\n\nPage attached.")
            drafts.verify(did)
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("much longer than the sent message", r["failed"][0]["why"])
            r = drafts.stage([did], ws=self.ws, edit=True, allow_longer=True, dry_run=True)
            self.assertIn("--edit-sent", r["would_run"][0]["argv"])
            with patch.object(drafts, "chat_thread_id", lambda *a: "19:general-a@thread.tacv2"):
                r = drafts.stage([did], ws=self.ws, edit=True, allow_longer=True)
            self.assertIn("channel, not a chat", r["failed"][0]["why"])
            with self.assertRaisesRegex(drafts.DraftsError, "one draft id"):
                drafts.stage(all_ready=True, edit=True)
        self.assertEqual(len(self.stager_calls()), 1, "only the normal stage ran the stager")

    def corrected(self, did):
        drafts.write(did, text="Hi, can you add the two DNS records today?")
        drafts.verify(did)

    def test_edit_refuses_a_message_that_is_gone_or_not_yours(self):
        with self.edit_env():
            did = self.sent_draft()
            self.corrected(did)
            self.rewrite_chat(self.SENT, speaker="Test_Person")
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("not you", r["failed"][0]["why"])
            m = drafts.load(did)
            m["sent_message"]["mid"] = "m-gone"
            drafts.save(m)
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("can't find the sent message", r["failed"][0]["why"])
            self.assertIn("m-gone", r["failed"][0]["why"])
            r = drafts.stage([did], ws=None, edit=True)
        self.assertEqual(len(self.stager_calls()), 1)

    def test_edit_refuses_when_others_replied_unless_allow_newer(self):
        with self.edit_env():
            did = self.sent_draft(extra=[("Test_Person", "sure, on it")])
            self.corrected(did)
            r = drafts.stage([did], ws=self.ws, edit=True)
            why = r["failed"][0]["why"]
            self.assertIn("1 newer message(s)", why)
            self.assertIn("Test_Person", why)
            self.assertIn("allow-newer", why)
            r = drafts.stage([did], ws=self.ws, edit=True, allow_newer=True)
        self.assertEqual(r["failed"], [])
        self.assertIn("newer message(s) from others", r["warnings"][0])
        self.assertIn("--allow-newer", self.stager_calls()[-1]["argv"])

    def test_edit_only_warns_for_your_own_later_messages(self):
        with self.edit_env():
            did = self.sent_draft(extra=[("Me_Self", "one more thing, the TTL can stay at the default")])
            self.corrected(did)
            r = drafts.stage([did], ws=self.ws, edit=True)
        self.assertEqual(r["failed"], [])
        self.assertIn("you posted 1 message(s) after", r["warnings"][0])
        self.assertNotIn("--allow-newer", self.stager_calls()[-1]["argv"])

    def test_edit_sent_alias_runs_the_same_gates(self):
        did = self.sent_draft()
        drafts.write(did, text="Hi, can you add the two DNS records today?")
        with self.edit_env():
            with self.assertRaisesRegex(drafts.DraftsError, "not verified"):
                drafts.edit_sent(did, ws=self.ws)
            drafts.verify(did)
            r = drafts.edit_sent(did, ws=self.ws)
            self.assertEqual(r["sent_message"]["mid"], "m0")
            r = drafts.edit_sent(did, dry_run=True, match_file=str(self.page), allow_longer=True)
            self.assertIn("--edit-sent", r["would_run"])
            self.assertIn("not checked", r["warnings"][0])

    def test_a_draft_sent_by_hand_is_marked_sent_and_its_correction_needs_a_verify(self):
        did = self.ready()
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", self.SENT)])
        drafts.write(did, text="Hi, can you add the two DNS records today?")  # stale, never staged
        with self.edit_env():
            r = drafts.stage([did], ws=self.ws, edit=True)
            self.assertIn("not verified", r["failed"][0]["why"])
            m = drafts.load(did)
            self.assertEqual((m["status"], m["sent_message"]["mid"]), ("sent", "m0"))
            self.assertEqual(drafts.state(m), "sent, edit drafting")
            drafts.verify(did)
            r = drafts.stage([did], ws=self.ws, edit=True)
        self.assertEqual(r["failed"], [])
        self.assertEqual(drafts.load(did)["edits"][0]["from_text"], self.SENT)

    def test_a_sent_draft_from_before_edits_is_still_just_sent_and_can_be_corrected(self):
        did = self.sent_draft()
        m = drafts.load(did)
        for k in ("sent_edit_hash", "sent_text"):
            m.pop(k)
        drafts.save(m)
        self.assertEqual(drafts.state(drafts.load(did)), "sent")
        self.page.write_text("<html>the page changed after sending</html>")
        self.assertEqual(drafts.state(drafts.load(did)), "sent", "pages are not part of an edit")
        time.sleep(0.01)
        drafts.write(did, text="Hi, can you add the two DNS records today?")
        self.assertEqual(drafts.state(drafts.load(did)), "sent, edit drafting")
        drafts.verify(did)
        with self.edit_env():
            self.assertEqual(drafts.stage([did], ws=self.ws, edit=True)["failed"], [])
            self.assertEqual(drafts.state(drafts.load(did)), "sent, edit staged")
            self.assertIn(did, [r["id"] for r in drafts.listing()])
            time.sleep(0.01)
            drafts.write(did, text="Hi, can you add the two DNS records today, please?")
            drafts.verify(did)
            self.assertEqual(drafts.stage([did], ws=self.ws, edit=True)["failed"], [], "a second correction stages")
        self.assertEqual([e["n"] for e in drafts.show(did)["edits"]], [1, 2])
        self.assertIn("please", drafts.show(did)["edits"][1]["to_text"])

    def test_a_dry_run_records_nothing(self):
        did = self.ready()
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", self.SENT)])
        before = drafts.load(did)
        drafts.stage([did], ws=self.ws, edit=True, dry_run=True)
        self.assertEqual(drafts.load(did), before)

    def test_paragraph_match_for_a_draft_without_a_message_id(self):
        did = self.ready()
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self",
                    "sounds good, so I'll file a follow-up to move the job and drop the manual step")])
        drafts.write(did, text="first part.\n\nsounds good, so I filed a follow-up to move the job and drop "
                               "the manual step\n\nlast part")
        self.assertIsNotNone(drafts.sent_text(self.ws, drafts.load(did)))
        self.assertFalse(drafts.edit_match("an unrelated note about lunch plans today", "sounds good, so I'll "
                                           "file a follow-up to move the job and drop the manual step"))

    def test_the_teams_cache_shows_an_edit_before_it_is_ingested(self):
        did = self.sent_draft()
        live = [{"epoch_ms": 0, "at": "", "speaker": "Me_Self", "self": True, "text": "edited in the app",
                 "mid": "m0", "folder": "(teams cache)", "edited_ms": 123}]
        with patch.object(drafts, "_live_chat_messages", return_value=live):
            msgs = drafts.chat_messages(self.ws, "Test Person")
        self.assertEqual([(x["mid"], x["text"], x["edited_ms"]) for x in msgs], [("m0", "edited in the app", 123)])
        self.assertTrue(did)

    def test_sent_check_marks_only_what_appears(self):
        did = self.ready()
        other = self.ready(to="Second Person", topic="other")
        drafts.stage([did], ws=self.ws)
        drafts.stage([other], ws=self.ws)
        r = drafts.sent_check(self.ws)
        self.assertEqual(r["sent"], [])
        self.assertEqual(len(r["still_staged"]), 2)
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", "Hi, can you add the two DNS records?")])
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", "an unrelated note")], chat="Second Person",
                  when=datetime.now() + timedelta(minutes=1))
        r = drafts.sent_check(self.ws)
        self.assertEqual([s["id"] for s in r["sent"]], [did])
        self.assertEqual(drafts.load(did)["status"], "sent")
        self.assertEqual(drafts.load(did)["sent_message"]["mid"], "m0")
        self.assertEqual(drafts.load(other)["status"], "staged")

    def test_sent_check_finds_the_message_in_a_suffixed_same_name_chat(self):
        did = self.ready()
        drafts.stage([did], ws=self.ws)
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", "Hi, can you add the two DNS records? thx")],
                  chat="Test Person (chat 2b3c4d)")
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", "Hi, can you add the two DNS records?")],
                  chat="Test Personality", when=datetime.now() + timedelta(minutes=1))
        r = drafts.sent_check(self.ws)
        self.assertEqual([s["id"] for s in r["sent"]], [did])
        self.assertTrue(drafts.same_chat("Test Person (chat 2b3c4d)", "test person"))
        self.assertFalse(drafts.same_chat("Test Personality", "Test Person"))
        self.assertFalse(drafts.same_chat("Test Person (chat zz)", "Test Person"))

    def test_their_message_is_not_ours(self):
        did = self.ready()
        drafts.stage([did], ws=self.ws)
        self.chat([(datetime.now() + timedelta(seconds=5), "Test_Person", "Hi, can you add the two DNS records?")])
        self.assertEqual(drafts.sent_check(self.ws)["sent"], [])

    def test_cli_mark_sent_check_and_diff(self):
        did = self.ready()
        drafts.stage([did], ws=self.ws)
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", "Hi, can you add the two DNS records?")])
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        out = subprocess.run([sys.executable, str(lib), "mark-sent", "--check", str(self.ws)],
                             capture_output=True, text=True, env=os.environ)
        self.assertIn(f"{did}: sent at", out.stdout, out.stderr)
        out = subprocess.run([sys.executable, str(lib), "diff", did], capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out.stderr)


class SentTrackingTest(DraftsBase):
    """#228: the watcher closes sent drafts, by-hand closes keep the message, backfill, actor on events."""

    chat = ChatHistoryTest.chat

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def sent_out(self, text="Hi, can you add the two DNS records?", chat="Test Person"):
        self.chat([(datetime.now() + timedelta(seconds=5), "Me_Self", text)], chat=chat)

    def staged(self, **kw):
        did = self.ready(**kw)
        drafts.stage([did], ws=self.ws)
        self.assertEqual(drafts.load(did)["status"], "staged")
        return did

    def test_mark_sent_by_hand_keeps_the_message_the_chat_holds(self):
        did = self.staged()
        self.sent_out()
        r = drafts.close(did, "sent", ws=self.ws)
        m = drafts.load(did)
        self.assertEqual(m["sent_message"]["mid"], "m0")
        self.assertEqual(r["sent_message"]["mid"], "m0")
        ev = m["history"][-1]
        self.assertEqual((ev["event"], ev["how"], ev["by"]), ("sent", "by hand", "sess-1111"))

    def test_mark_sent_by_hand_reads_the_default_workspace(self):
        did = self.staged()
        self.sent_out()
        with patch.dict(os.environ, {"WHOSAID_WORKSPACE": str(self.ws)}):
            drafts.close(did, "sent")
        self.assertEqual(drafts.load(did)["sent_message"]["mid"], "m0")

    def test_mark_sent_by_hand_without_a_workspace_or_message_closes_as_before(self):
        did = self.staged()
        drafts.close(did, "sent")
        self.assertEqual(drafts.load(did)["status"], "sent")
        self.assertIsNone(drafts.load(did).get("sent_message"))
        other = self.staged(to="Second Person")
        drafts.close(other, "sent", ws=self.ws)  # nothing in that chat
        self.assertEqual(drafts.load(other)["status"], "sent")
        self.assertIsNone(drafts.load(other).get("sent_message"))

    def test_backfill_records_the_message_and_changes_nothing_else(self):
        did = self.staged()
        drafts.close(did, "sent")  # by hand, before the chat was synced
        before = drafts.load(did)
        self.sent_out()
        self.assertNotIn("backfilled", drafts.sent_check(self.ws), "only with backfill")
        self.assertIsNone(drafts.load(did).get("sent_message"))
        r = drafts.sent_check(self.ws, backfill=True)
        self.assertEqual([x["id"] for x in r["backfilled"]], [did])
        m = drafts.load(did)
        self.assertEqual(m["sent_message"]["mid"], "m0")
        for k in ("status", "sent_edit_hash", "sent_text", "staged_at"):
            self.assertEqual(m.get(k), before.get(k), k)
        self.assertEqual(m["history"][:-1], before["history"])
        self.assertEqual((m["history"][-1]["event"], m["history"][-1]["by"]), ("backfilled", "sess-1111"))
        self.assertEqual(drafts.sent_check(self.ws, backfill=True)["backfilled"], [], "once")

    def test_backfill_reports_a_message_it_cannot_find(self):
        did = self.staged()
        drafts.close(did, "sent")
        r = drafts.sent_check(self.ws, backfill=True)
        self.assertEqual(r["backfilled"], [])
        self.assertEqual([x["id"] for x in r["not_found"]], [did])
        self.assertEqual(drafts.load(did)["history"][-1]["event"], "sent")

    def test_cli_backfill_and_by_hand_message(self):
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        did = self.staged()
        drafts.close(did, "sent")
        self.sent_out()
        out = subprocess.run([sys.executable, str(lib), "mark-sent", "--check", str(self.ws), "--backfill"],
                             capture_output=True, text=True, env=os.environ)
        self.assertIn(f"{did}: backfilled", out.stdout, out.stderr)
        other = self.staged(to="Second Person")
        self.sent_out(chat="Second Person")
        out = subprocess.run([sys.executable, str(lib), "mark-sent", other, "--ws", str(self.ws)],
                             capture_output=True, text=True, env=os.environ)
        self.assertIn(f"{other}: sent (message at", out.stdout, out.stderr)
        out = subprocess.run([sys.executable, str(lib), "mark-sent", other, "--backfill"],
                             capture_output=True, text=True, env=os.environ)
        self.assertNotEqual(out.returncode, 0)

    def test_new_closes_a_staged_draft_that_already_went_out_instead_of_joining_it(self):
        did = self.staged()
        self.sent_out()
        with patch.dict(os.environ, {"WHOSAID_WORKSPACE": str(self.ws)}):
            r = drafts.new("Test Person", "follow up", [str(self.page)])
        self.assertFalse(r["joined"])
        self.assertNotEqual(r["id"], did)
        self.assertEqual(r["closed_sent"], [did])
        self.assertEqual(drafts.load(did)["status"], "sent")
        self.assertEqual(drafts.load(did)["sent_message"]["mid"], "m0")

    def test_new_still_joins_a_staged_draft_that_has_not_gone_out(self):
        did = self.staged()
        with patch.dict(os.environ, {"WHOSAID_WORKSPACE": str(self.ws)}):
            r = drafts.new("Test Person", "follow up", [str(self.page)])
        self.assertTrue(r["joined"])
        self.assertEqual(r["id"], did)
        self.assertEqual(drafts.load(did)["status"], "staged")

    def test_new_reports_a_closed_rival_when_it_joins_another_open_draft(self):
        # review of #231: the join path dropped closed_sent
        did = self.staged()
        other = self.ready(topic="second ask", separate=True)
        self.assertNotEqual(other, did)
        self.sent_out()
        with patch.dict(os.environ, {"WHOSAID_WORKSPACE": str(self.ws)}):
            r = drafts.new("Test Person", "follow up", [str(self.page)])
        self.assertTrue(r["joined"])
        self.assertEqual(r["id"], other)
        self.assertEqual(r["closed_sent"], [did])
        self.assertEqual(drafts.load(did)["status"], "sent")

    EDITED_DRAFT = ("Alex, that link broke because the guide moved, not because of access: it's now "
                    "[setup guide](https://example.com/docs/setup-guide.md) on main. PDF, HTML and a short video "
                    "are attached, all checked with fresh clones, including how to stop the approval prompts")
    # sent edited three ways: the name became a full-name mention, the link rendered as "label (url)",
    # and a sentence was added at the end
    EDITED_SENT = ("@Alex Rivera Stone, that link broke because the guide moved, not because of access: it's now "
                   "setup guide (https://example.com/docs/setup-guide.md) on main. PDF, HTML and a short video "
                   "are attached, all checked with fresh clones, including how to stop the approval prompts, "
                   "@Everyone, prefer the html, it is most readable. Watch the video.")

    def test_an_edited_send_still_matches(self):
        # #229 edited-send case: the old matcher scored this 0.845 and missed it
        self.assertTrue(drafts.same_message(self.EDITED_DRAFT, self.EDITED_SENT))
        self.assertTrue(drafts.same_message(self.EDITED_DRAFT, self.EDITED_SENT.replace(
            "setup guide (https://example.com/docs/setup-guide.md)", "https://example.com/docs/setup-guide.md")))

    def test_a_colored_draft_matches_its_plain_posted_text(self):
        # #283: the chat shows a color span's text, never its tags
        draft = 'the <span style="color:red">staging hosts</span> are <span style=\'background-color:#FDD472\'>ready</span>'
        self.assertTrue(drafts.same_message(draft, "the staging hosts are ready"))
        self.assertFalse(drafts.same_message(draft, "the prod hosts are down"))

    def test_a_different_message_in_the_same_chat_does_not_match(self):
        other = ("Alex, the release notes are up now: the guide covers installing from a fresh clone, the "
                 "video is short, and the approval prompts section moved to the end of the page")
        self.assertFalse(drafts.same_message(self.EDITED_DRAFT, other))
        self.assertFalse(drafts.same_message("Alex, thanks!", "@Alex Rivera Stone, thanks! see you at 3"))

    def _sent_edited(self, did):
        drafts.write(did, text=self.EDITED_DRAFT, **GOOD_CLAIMS)
        drafts.verify(did)

    def test_stage_refuses_a_draft_that_already_went_out_and_marks_it_sent(self):
        did = self.ready()
        self._sent_edited(did)
        self.sent_out(text=self.EDITED_SENT)
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual(r["staged"], [])
        self.assertIn("already sent at", r["failed"][0]["why"])
        m = drafts.load(did)
        self.assertEqual(m["status"], "sent")
        self.assertEqual(m["sent_message"]["mid"], "m0")
        self.assertEqual(m["history"][-1]["how"], "stage guard")

    def test_stage_replace_refuses_when_the_staged_draft_went_out(self):
        did = self.staged()
        drafts.write(did, text="Hi, can you add the two DNS records? One more line.", **GOOD_CLAIMS)
        drafts.verify(did)
        self.sent_out()  # the staged text went out before the change
        r = drafts.stage([did], ws=self.ws, replace=True)
        self.assertEqual(r["staged"], [])
        self.assertIn("already sent at", r["failed"][0]["why"])
        self.assertEqual(drafts.load(did)["status"], "sent")

    def test_stage_refuses_when_another_staged_draft_in_the_chat_went_out(self):
        first = self.staged()
        second = self.ready(topic="second ask", separate=True)
        drafts.write(second, text="And one more: the wildcard cert for the same zone, please.", **GOOD_CLAIMS)
        drafts.verify(second)
        self.sent_out()
        r = drafts.stage([second], ws=self.ws)
        self.assertEqual(r["staged"], [])
        why = r["failed"][0]["why"]
        self.assertIn("already sent at", why)
        self.assertIn(first, why)
        self.assertEqual(drafts.load(first)["status"], "sent")
        self.assertEqual(drafts.load(first)["sent_message"]["mid"], "m0")
        self.assertEqual(drafts.load(second)["status"], "verified")

    def test_stage_syncs_teams_before_the_check(self):
        import teams_cache
        did = self.ready()
        calls = []
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": "auto"}), \
                patch.object(teams_cache, "sync", side_effect=lambda ws, **kw: calls.append(ws) or {}):
            drafts.stage([did], ws=self.ws, dry_run=True)
        self.assertEqual([Path(c) for c in calls], [Path(self.ws)])

    def test_stage_dry_run_reports_but_records_nothing(self):
        did = self.ready()
        self._sent_edited(did)
        self.sent_out(text=self.EDITED_SENT)
        r = drafts.stage([did], ws=self.ws, dry_run=True)
        self.assertIn("already sent at", r["failed"][0]["why"])
        self.assertEqual(drafts.load(did)["status"], "verified")

    def test_cli_drop_still_works(self):
        # review of #231: the shared mark-sent/drop branch read a flag only mark-sent has
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        did = self.ready()
        out = subprocess.run([sys.executable, str(lib), "drop", did, "--reason", "answered"],
                             capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"{did}: dropped", out.stdout)
        self.assertEqual(drafts.load(did)["status"], "dropped")

    def test_a_failed_lookup_still_closes_and_says_why(self):
        did = self.staged()
        with patch.object(drafts, "find_sent", side_effect=OSError("chat unreadable")):
            r = drafts.close(did, "sent", ws=self.ws)
        m = drafts.load(did)
        self.assertEqual(m["status"], "sent")
        self.assertIn("chat unreadable", r["lookup_error"])
        self.assertIn("chat unreadable", m["history"][-1]["lookup_error"])

    def test_cli_mark_sent_prints_a_failed_lookup(self):
        # review of #231: the CLI printed a failed lookup like a clean close
        import contextlib
        import io
        did = self.staged()
        err = io.StringIO()
        with patch.object(drafts, "find_sent", side_effect=OSError("chat unreadable")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(drafts.main(["mark-sent", did, "--ws", str(self.ws)]), 0)
        self.assertIn("chat lookup failed (OSError: chat unreadable)", err.getvalue())
        self.assertIn("--backfill", err.getvalue())

    def test_new_reports_a_failed_sent_check_and_joins(self):
        did = self.staged()
        real = drafts.sent_check
        with patch.dict(os.environ, {"WHOSAID_WORKSPACE": str(self.ws)}), \
                patch.object(drafts, "sent_check", side_effect=OSError("chat unreadable")):
            r = drafts.new("Test Person", "follow up", [str(self.page)])
        self.assertTrue(r["joined"])
        self.assertEqual(r["id"], did)
        self.assertEqual(r["sent_check_errors"][0]["id"], did)
        self.assertIn("chat unreadable", r["sent_check_errors"][0]["error"])
        self.assertIs(drafts.sent_check, real)

    def test_dropped_events_carry_the_actor(self):
        did = self.ready()
        drafts.close(did, "dropped", "answered elsewhere")
        ev = drafts.load(did)["history"][-1]
        self.assertEqual((ev["event"], ev["by"]), ("dropped", "sess-1111"))

    def test_watcher_pass_closes_a_sent_draft(self):
        import watch
        did = self.staged()
        self.sent_out()
        self.assertEqual(watch.drafts_sent_pass(self.ws, {"drafts": {"auto_sent_check": False}}, False), 0)
        self.assertEqual(watch.drafts_sent_pass(self.ws, {}, True), 0, "dry run writes nothing")
        self.assertEqual(drafts.load(did)["status"], "staged")
        src = self.root / "recordings"
        src.mkdir()
        logs = []
        with patch.object(watch, "teams_live_sync", return_value=0), patch.object(watch, "tlog", logs.append):
            self.assertEqual(watch.watch_pass(self.ws, src, {}, "whosaid", None, False, True, False), 0)
        m = drafts.load(did)
        self.assertEqual(m["status"], "sent")
        self.assertEqual(m["sent_message"]["mid"], "m0")
        self.assertEqual((m["history"][-1]["how"], m["history"][-1]["by"]), ("check", "watcher"))
        self.assertTrue(any(f"drafts: {did} sent at" in x for x in logs), logs)

    def test_watcher_check_reads_only_the_workspace_after_a_cache_sync(self):
        import watch
        seen = []

        def spy(ws, **kw):
            seen.append(os.environ.get("WHOSAID_TEAMS_CACHE"))
            return {"sent": [], "edited": []}
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": "auto"}), patch.object(drafts, "sent_check", spy):
            watch.drafts_sent_pass(self.ws, {"teams": {"live_cache": True}}, False)
            watch.drafts_sent_pass(self.ws, {}, False)
            self.assertEqual(os.environ["WHOSAID_TEAMS_CACHE"], "auto", "restored")
        self.assertEqual(seen, ["off", "auto"])

    def test_watcher_runs_the_check_even_when_the_recordings_pass_raises(self):
        import watch
        calls = []
        with patch.object(watch, "teams_live_sync", return_value=0), \
                patch.object(watch, "_recordings_pass", side_effect=PermissionError("no access")), \
                patch.object(watch, "drafts_sent_pass", lambda *a: calls.append(a) or 0):
            with self.assertRaises(PermissionError):
                watch.watch_pass(self.ws, self.root, {}, "whosaid", None, False, True, False)
        self.assertEqual(len(calls), 1)

    def test_watcher_pass_never_raises_on_an_outbox_problem(self):
        import watch
        logs = []
        with patch.object(drafts, "sent_check", side_effect=OSError("disk gone")), \
                patch.object(watch, "tlog", logs.append):
            self.assertEqual(watch.drafts_sent_pass(self.ws, {}, False), 0)
        self.assertTrue(any("sent check skipped" in x for x in logs), logs)


class SentCheckGapsTest(DraftsBase):
    """#229: a new group chat's id is learned from the Teams cache, a rewritten send is reported as
    probably_sent (never closed by itself), and old staged drafts with no message of yours are stale."""

    SENT = ChatHistoryTest.SENT
    chat = ChatHistoryTest.chat
    GROUP = "Alice Adams, Bob Brown"
    REWRITE = "hey, would you add both of the DNS entries for staging when you get a sec?"

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def staged(self, to="Test Person", topic="dns records", **kw):
        did = self.ready(to=to, topic=topic, **kw)
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual([s["id"] for s in r["staged"]], [did], r)
        return did, datetime.fromisoformat(drafts.load(did)["staged_at"].replace("Z", "+00:00")).astimezone()

    def backdate(self, did, hours):
        """staged HOURS ago: staged_at moves back, and so does the returned local datetime."""
        from datetime import timezone
        m = drafts.load(did)
        t = datetime.now(timezone.utc) - timedelta(hours=hours)
        m["staged_at"] = t.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        drafts.save(m)
        return t.astimezone().replace(tzinfo=None)

    def cache(self, rosters, messages):
        import teams_cache
        return [patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}),
                patch.object(teams_cache, "_leveldb", return_value=self.root),
                patch.object(teams_cache, "load", return_value={"rosters": rosters, "messages": messages}),
                patch.object(teams_cache, "name_chats", return_value={}),
                patch.object(teams_cache, "messages", return_value={"messages": []})]

    def with_cache(self, rosters, messages, fn):
        ps = self.cache(rosters, messages)
        for p in ps:
            p.start()
        try:
            return fn()
        finally:
            for p in ps:
                p.stop()

    @staticmethod
    def ms(t):
        return int(t.timestamp() * 1000)

    # ---- 1. new group chats: the thread id is learned ----
    def test_a_sent_new_group_chat_draft_is_closed_through_the_learned_thread_id(self):
        did, at = self.staged(to=self.GROUP, new_chat=True)
        members = {"members": ["Alice Adams", "Bob Brown"]}
        rosters = {"19:old@thread.v2": dict(members), "19:new@thread.v2": dict(members),
                   "19:dm@unq.gbl.spaces": {"members": ["Bob Brown"], "one_on_one": True}}
        cached = [{"chat_id": "19:old@thread.v2", "epoch_ms": self.ms(at - timedelta(days=3))},
                  {"chat_id": "19:new@thread.v2", "epoch_ms": self.ms(at + timedelta(seconds=40))},
                  {"chat_id": "19:dm@unq.gbl.spaces", "epoch_ms": self.ms(at + timedelta(seconds=50))}]
        # the cache shows the new chat; ingest has not caught up yet: learned, saved, still staged
        r = self.with_cache(rosters, cached, lambda: drafts.sent_check(self.ws))
        m = drafts.load(did)
        self.assertEqual((m.get("thread_id"), m.get("thread_id_source")), ("19:new@thread.v2", "learned"), r)
        self.assertEqual(m["status"], "staged")
        self.assertIn({"id": did, "thread_id": "19:new@thread.v2"}, r.get("learned") or [])
        # ingest names the untitled group after the member who posted: only the id can match it
        self.chat([(at + timedelta(seconds=40), "Me_Self", self.SENT)], chat="Bob Brown (chat 1a2b3c)",
                  chat_id="19:new@thread.v2", when=at + timedelta(minutes=1))
        self.chat([(at + timedelta(seconds=45), "Me_Self", self.SENT)], chat="Bob Brown",
                  chat_id="19:other@thread.v2", when=at + timedelta(minutes=2))
        r = drafts.sent_check(self.ws)  # cache off now: the stored id alone does it
        self.assertEqual([s["id"] for s in r["sent"]], [did], r)
        m = drafts.load(did)
        self.assertEqual((m["status"], m["sent_message"]["mid"]), ("sent", "m0"))
        self.assertEqual(m["sent_message"]["folder"], (at + timedelta(minutes=1)).strftime("%Y-%m-%d-%H%M"))

    def test_several_new_chats_that_fit_learn_nothing_and_say_why(self):
        did, at = self.staged(to=self.GROUP, new_chat=True)
        members = {"members": ["Alice Adams", "Bob Brown"]}
        rosters = {"19:a@thread.v2": dict(members), "19:b@thread.v2": dict(members)}
        cached = [{"chat_id": "19:a@thread.v2", "epoch_ms": self.ms(at + timedelta(seconds=30))},
                  {"chat_id": "19:b@thread.v2", "epoch_ms": self.ms(at + timedelta(seconds=60))}]
        self.chat([(at + timedelta(seconds=30), "Me_Self", self.SENT)], chat="Bob Brown (chat 1a2b3c)",
                  chat_id="19:a@thread.v2", when=at + timedelta(minutes=1))
        r = self.with_cache(rosters, cached, lambda: drafts.sent_check(self.ws))
        m = drafts.load(did)
        self.assertNotIn("thread_id", m)
        self.assertEqual(m["status"], "staged")
        self.assertEqual(r["sent"], [])
        refused = [x for x in r.get("not_learned") or [] if x["id"] == did]
        self.assertEqual(len(refused), 1, r)
        self.assertEqual(sorted(refused[0]["candidates"]), ["19:a@thread.v2", "19:b@thread.v2"])
        self.assertIn("2 chats", refused[0]["why"])

    def test_a_group_chat_created_before_staging_is_not_learned(self):
        did, at = self.staged(to=self.GROUP, new_chat=True)
        rosters = {"19:old@thread.v2": {"members": ["Alice Adams", "Bob Brown"]}}
        cached = [{"chat_id": "19:old@thread.v2", "epoch_ms": self.ms(at - timedelta(hours=2))},
                  {"chat_id": "19:old@thread.v2", "epoch_ms": self.ms(at + timedelta(seconds=30))}]
        r = self.with_cache(rosters, cached, lambda: drafts.sent_check(self.ws))
        self.assertNotIn("thread_id", drafts.load(did))
        self.assertEqual(r.get("learned") or [], [])

    # ---- 2. a rewritten send: probably_sent, never closed by itself ----
    def test_a_rewritten_send_is_probably_sent_and_stays_staged_until_mark_sent(self):
        did, at = self.staged()
        self.chat([(at + timedelta(seconds=90), "Me_Self", self.REWRITE)], when=at + timedelta(minutes=1))
        r = drafts.sent_check(self.ws)
        self.assertEqual(r["sent"], [])
        prob = [x for x in r.get("probably_sent") or [] if x["id"] == did]
        self.assertEqual(len(prob), 1, r)
        self.assertEqual(prob[0]["mid"], "m0")
        self.assertTrue(0 < prob[0]["ratio"] < 0.85, prob[0])
        self.assertEqual(drafts.load(did)["status"], "staged")
        self.assertEqual(drafts.sent_check(self.ws)["sent"], [], "a second check closed it on its own")
        # the watcher only logs it
        import contextlib
        import io
        import watch
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            watch.drafts_sent_pass(self.ws, {}, False)
        self.assertIn("probably sent", err.getvalue())
        self.assertEqual(drafts.load(did)["status"], "staged")
        # mark-sent ID confirms it and keeps that message
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        out = subprocess.run([sys.executable, str(lib), "mark-sent", "--check", str(self.ws)],
                             capture_output=True, text=True, env=os.environ)
        self.assertIn(f"{did}: probably sent", out.stdout, out.stderr)
        drafts.close(did, "sent", "rewrote it", ws=self.ws)
        m = drafts.load(did)
        self.assertEqual((m["status"], (m.get("sent_message") or {}).get("mid")), ("sent", "m0"))

    def test_probably_sent_needs_the_first_own_message_soon_after_staging(self):
        late, at = self.staged()
        self.chat([(at + timedelta(minutes=25), "Me_Self", self.REWRITE)], when=at + timedelta(minutes=1))
        early, at2 = self.staged(to="Second Person", topic="other")
        self.chat([(at2 - timedelta(minutes=2), "Me_Self", self.REWRITE)], chat="Second Person",
                  when=at2 + timedelta(minutes=2))
        theirs, at3 = self.staged(to="Third Person", topic="third")
        self.chat([(at3 + timedelta(seconds=30), "Third_Person", self.REWRITE)], chat="Third Person",
                  when=at3 + timedelta(minutes=3))
        r = drafts.sent_check(self.ws)
        self.assertEqual(r.get("probably_sent"), [], r)
        self.assertEqual({x["id"] for x in r["still_staged"]}, {late, early, theirs})

    def test_restaging_after_a_rewritten_send_warns_and_still_stages(self):
        did, at = self.staged()
        self.chat([(at + timedelta(seconds=60), "Me_Self", self.REWRITE)], when=at + timedelta(minutes=1))
        drafts.write(did, text="Hi, can you add the two DNS records? The staging ones.")
        drafts.verify(did)
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual([s["id"] for s in r["staged"]], [did], r)
        self.assertTrue(any("probably sent" in w and "m0" in w for w in r.get("warnings") or []), r)
        self.assertEqual(r["context"][did].get("probably_sent", {}).get("mid"), "m0")

    # ---- 3. stale staged drafts ----
    def rows(self, **kw):
        return {r["id"]: r for r in drafts.listing(**kw)}

    def test_list_says_whether_they_replied_since_staging(self):
        theirs, at = self.staged()
        self.chat([(at + timedelta(minutes=5), "Test_Person", "any update on the records?")],
                  when=at + timedelta(minutes=6))
        mine, at2 = self.staged(to="Second Person", topic="other")
        self.chat([(at2 + timedelta(minutes=5), "Me_Self", "one more thing")], chat="Second Person",
                  when=at2 + timedelta(minutes=8))  # its own chat-day folder (one folder per minute)
        os.environ["WHOSAID_WORKSPACE"] = str(self.ws)
        rows = self.rows()
        self.assertIs(rows[theirs]["replied_since_staged"], True, rows[theirs])
        self.assertIs(rows[mine]["replied_since_staged"], False, rows[mine])
        os.environ["WHOSAID_WORKSPACE"] = ""
        self.assertIsNone(self.rows()[theirs]["replied_since_staged"], "no workspace: unknown, not false")

    def test_list_marks_an_old_staged_draft_without_a_message_of_yours_as_stale(self):
        quiet, _ = self.staged()
        self.backdate(quiet, 49)
        replied, _ = self.staged(to="Second Person", topic="other")
        t = self.backdate(replied, 49)
        self.chat([(t + timedelta(hours=1), "Me_Self", "something else entirely, later")], chat="Second Person",
                  when=t + timedelta(hours=1))
        young, _ = self.staged(to="Third Person", topic="third")
        self.backdate(young, 47)
        os.environ["WHOSAID_WORKSPACE"] = str(self.ws)
        rows = self.rows()
        self.assertTrue(rows[quiet].get("stale_staged"), rows[quiet])
        self.assertGreaterEqual(rows[quiet]["stale_staged"]["hours"], 49)
        self.assertTrue(rows[quiet]["stale_staged"]["chat_checked"])
        self.assertFalse(rows[replied].get("stale_staged"), rows[replied])
        self.assertFalse(rows[young].get("stale_staged"), rows[young])
        self.assertEqual(rows[quiet]["state"], "staged", "the state itself is unchanged")
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        out = subprocess.run([sys.executable, str(lib), "list"], capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out.stderr)
        block = out.stdout.split(quiet, 1)[1].split("\n2", 1)[0]
        self.assertIn("stale: staged 49h ago", block)
        self.assertNotIn("stale: staged", out.stdout.split(replied, 1)[1].split("\n2", 1)[0])

    def test_stale_staged_hours_is_configurable(self):
        did, _ = self.staged()
        self.backdate(did, 30)
        os.environ["WHOSAID_WORKSPACE"] = str(self.ws)
        self.assertFalse(self.rows()[did].get("stale_staged"))
        (self.ws / "whosaid.toml").write_text("[drafts]\nstale_staged_hours = 24\n")
        self.assertTrue(self.rows()[did].get("stale_staged"))
        import wsconfig
        self.assertEqual(wsconfig.DEFAULTS["drafts"].get("stale_staged_hours"), 48)
        self.assertIn("stale_staged_hours", wsconfig.__doc__)

    def test_mcp_list_flags_stale_through_the_watchers_workspace(self):
        try:
            import mcp_server
        except ModuleNotFoundError as e:
            self.skipTest(f"needs the mcp SDK: {e}")
        did, _ = self.staged()
        self.backdate(did, 49)
        with patch("watch.installed_agent_workspaces", return_value=[("agent", self.ws)]):
            out = mcp_server.whosaid_drafts(action="list")
        self.assertTrue(out["ok"], out)
        row = next(r for r in out["drafts"] if r["id"] == did)
        self.assertTrue(row.get("stale_staged"), row)
        self.assertTrue(row["stale_staged"]["chat_checked"], row)

    # ---- drafts new from MCP and the CLI: the #228 close runs there too ----
    def test_mcp_draft_new_closes_a_sent_staged_draft_through_the_watchers_workspace(self):
        try:
            import mcp_server
        except ModuleNotFoundError as e:
            self.skipTest(f"needs the mcp SDK: {e}")
        old, at = self.staged()
        self.chat([(at + timedelta(seconds=5), "Me_Self", self.SENT)], when=at + timedelta(minutes=1))
        with patch("watch.installed_agent_workspaces", return_value=[("agent", self.ws)]):
            r = mcp_server.whosaid_draft_new(to="Test Person", topic="next topic")
        self.assertTrue(r["ok"], r)
        self.assertFalse(r["joined"], "joined a draft that already went out")
        self.assertEqual((drafts.load(old)["status"], drafts.load(old)["sent_message"]["mid"]), ("sent", "m0"))

    def test_cli_new_takes_ws_and_closes_a_sent_staged_draft(self):
        old, at = self.staged()
        self.chat([(at + timedelta(seconds=5), "Me_Self", self.SENT)], when=at + timedelta(minutes=1))
        lib = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"
        subprocess.run([sys.executable, str(lib), "new", "--to", "Test Person", "--topic", "next", "--ws",
                        str(self.ws)], capture_output=True, text=True, env=os.environ)
        self.assertEqual(drafts.load(old)["status"], "sent")


class FileOnlyMessageTest(DraftsBase):
    """A Teams message that is only a file is a new message in the chat, and never a draft's own text."""

    LABEL = "[file: dns records.pdf]"
    TID = "19:dm@unq.gbl.spaces"

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()

    def staged(self, text=LABEL, hours=0, slug="dns records"):
        """A staged draft whose text reads just like the label, so only the flag can tell them apart."""
        from datetime import timezone
        did = drafts.new("Test Person", slug, [str(self.page)], thread_id=self.TID)["id"]
        drafts.write(did, text=text, **GOOD_CLAIMS)
        drafts.verify(did)
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual([x["id"] for x in r["staged"]], [did], r)
        m = drafts.load(did)
        m["staged_at"] = (datetime.now(timezone.utc) - timedelta(hours=hours, seconds=30)).isoformat(
            timespec="milliseconds").replace("+00:00", "Z")
        drafts.save(m)
        return did

    def live(self, rows, fn):
        """fn() with ROWS (self, text, file_only) in the Teams cache, a second apart, just now."""
        import teams_cache
        now = int(datetime.now().timestamp() * 1000) - 20_000
        msgs = [{"chat_id": self.TID, "chat": "Test Person", "author": "Me Self" if mine else "Test Person",
                 "self": mine, "epoch_ms": now + i * 1000, "at": f"t{i}", "message_id": f"f{i}", "text": text,
                 **({"file_only": True} if only else {})} for i, (mine, text, only) in enumerate(rows)]
        data = {"messages": msgs, "chats": {}, "self": {"name": "Me Self"},
                "rosters": {self.TID: {"members": ["Test Person"], "one_on_one": True}}}
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}), \
                patch.object(teams_cache, "_leveldb", return_value=self.root), \
                patch.object(teams_cache, "load", return_value=data), \
                patch.object(teams_cache, "name_chats", return_value={self.TID: "Test Person"}), \
                patch.object(teams_cache, "messages", return_value={"messages": msgs}):
            return fn()

    def test_the_audit_says_when_your_last_message_is_only_a_file(self):
        did = self.staged(text="can you add the two DNS records?")
        for only in (True, False):
            r = self.live([(True, self.LABEL, only)], lambda: drafts.audit(self.ws, did))
            last = r["drafts"][0]["last_own_in_target"]
            self.assertEqual((last["text"], last.get("file_only", False)), (self.LABEL, only), r)

    def test_control_the_same_text_typed_is_the_draft(self):
        did = self.staged()
        r = self.live([(True, self.LABEL, False)], lambda: drafts.sent_check(self.ws))
        self.assertEqual([x["id"] for x in r["sent"]], [did], r)

    def test_a_file_never_marks_a_draft_sent(self):
        did = self.staged()
        r = self.live([(True, self.LABEL, True)], lambda: drafts.sent_check(self.ws))
        self.assertEqual((r["sent"], r["probably_sent"]), ([], []), r)
        self.assertEqual(drafts.load(did)["status"], "staged")

    def test_a_file_never_matches_in_the_guard_the_context_or_the_text_lookups(self):
        did = self.staged()
        m = drafts.load(did)

        def look():
            return (drafts._stage_sent_guard(self.ws, m, True), drafts.chat_context(self.ws, m)["already_sent"],
                    drafts.sent_text(self.ws, m), drafts.find_sent(self.ws, m)[0],
                    drafts.audit(self.ws, did)["drafts"][0].get("message"))
        self.assertEqual(self.live([(True, self.LABEL, True)], look), (None,) * 5)
        self.assertTrue(all(self.live([(True, self.LABEL, False)], look)), "control: typed text matches in each")

    def test_a_file_before_the_text_does_not_hide_a_rewritten_send(self):
        self.staged("Hi, can you add the two DNS records for the staging hosts today?")
        rows = [(True, self.LABEL, True), (True, "hey, could you put both DNS records in for staging today", False)]
        r = self.live(rows, lambda: drafts.sent_check(self.ws))
        self.assertEqual([x["mid"] for x in r["probably_sent"]], ["f1"], r)

    def test_a_file_counts_as_a_new_message(self):
        did = self.staged("Hi, can you add the two DNS records?", hours=60)
        m = drafts.load(did)
        self.assertIsNotNone(self.live([], lambda: drafts.stale_staged(m, self.ws, 48)))
        self.assertIsNone(self.live([(True, self.LABEL, True)], lambda: drafts.stale_staged(m, self.ws, 48)))
        self.assertIs(self.live([], lambda: drafts.replied_since_staged(m, self.ws)), False)
        self.assertIs(self.live([(False, self.LABEL, True)], lambda: drafts.replied_since_staged(m, self.ws)), True)
        ctx = self.live([(True, "hello", False), (False, self.LABEL, True)], lambda: drafts.chat_context(self.ws, m))
        self.assertTrue(ctx["reply_since_ours"])
        self.assertEqual(ctx["recent"][-1]["text"], self.LABEL)

    def test_an_edit_down_to_only_a_file_carries_the_flag(self):
        now = datetime.now()
        folder = self.ws / now.strftime("%Y-%m-%d-%H%M")
        folder.mkdir()
        (folder / "teams.diarization.json").write_text(json.dumps({
            "base": "teams", "source": {"kind": "teams-chat", "chat_name": "Test Person"}, "names": {},
            "roles": {"Me_Self": "self"}, "segments": [{"start": 0, "end": 0, "speaker": "Me_Self", "mid": "m0",
                                                       "epoch_ms": int(now.timestamp() * 1000), "text": "words"}]}))
        row = {"epoch_ms": 0, "at": "", "speaker": "Me_Self", "self": True, "text": self.LABEL, "mid": "m0",
               "folder": "(teams cache)", "edited_ms": 5}
        for flag in ({"file_only": True}, {}):
            with patch.object(drafts, "_live_chat_messages", return_value=[{**row, **flag}]):
                got = drafts.chat_messages(self.ws, "Test Person")
            self.assertEqual([bool(x.get("file_only")) for x in got], [bool(flag)])

    # ---- the message was looked up by its id, not by its text ----
    SENT = "Hi, can you add the two DNS records for the staging hosts today?"

    def sent_as_f0(self, new=None, slug="dns records"):
        """A draft sent as message f0; NEW: a verified correction of it."""
        did = self.staged(self.SENT, slug=slug)
        self.assertEqual(len(self.live([(True, self.SENT, False)], lambda: drafts.sent_check(self.ws))["sent"]), 1)
        if new:
            drafts.write(did, text=new, **GOOD_CLAIMS)
            drafts.verify(did)
        return did

    def test_closing_by_message_id_never_keeps_the_label_as_the_sent_text(self):
        for only in (True, False):
            did = self.staged(self.SENT, slug=f"dns {only}")
            self.live([(True, self.LABEL, only)], lambda: drafts.close(did, "sent", ws=self.ws, message="f0"))
            m = drafts.load(did)
            self.assertEqual((m["status"], m["sent_message"]["mid"]), ("sent", "f0"))
            self.assertEqual(m.get("sent_text") == self.LABEL, not only, "control: typed text is kept")
            m["sent_message"]["mid"] = None  # free the id for the control
            drafts.save(m)

    def test_an_edit_down_to_only_a_file_is_not_the_correction(self):
        for only in (True, False):
            did = self.sent_as_f0(slug=f"dns {only}")
            m = drafts.load(did)
            new = self.SENT.replace("today", "this week")
            m["edits"] = [{"n": 1, "mid": "f0", "staged_at": drafts.now(), "from_text": self.SENT, "to_text": new,
                           "hash": drafts.edit_hash(m)}]
            before, res = m.get("sent_text"), {"edited": [], "edit_not_seen": []}
            x = {"mid": "f0", "text": self.LABEL if only else new, "edited_ms": int(datetime.now().timestamp() * 1000),
                 **({"file_only": True} if only else {})}
            with patch.object(drafts, "draft_chat_messages", return_value=[x]):
                drafts._check_edit(self.ws, m, res)
            self.assertEqual((len(res["edited"]), len(res["edit_not_seen"])), (0, 1) if only else (1, 0), res)
            if only:
                self.assertEqual((m.get("sent_text"), m["edits"][0].get("seen_text")), (before, None))
            m["sent_message"]["mid"] = None
            drafts.save(m)

    def test_a_correction_is_never_staged_onto_a_message_that_is_only_a_file(self):
        did = self.sent_as_f0(self.SENT.replace("today", "this week"))
        fake = {"WHOSAID_DRAFTS_EDIT_STAGER": os.environ["WHOSAID_DRAFTS_STAGER"]}  # never the real one
        for only in (True, False):
            with patch.dict(os.environ, fake):
                r = self.live([(True, self.LABEL if only else self.SENT, only)], lambda: drafts.stage(
                    [did], ws=self.ws, edit=True, allow_longer=True, dry_run=True))
            why = " ".join(x["why"] for x in r["failed"])
            self.assertEqual("only a file" in why, only, r)

    def test_recent_messages_carry_the_flag(self):
        m = drafts.load(self.staged(self.SENT))
        ctx = self.live([(False, "hello", False), (False, self.LABEL, True)], lambda: drafts.chat_context(self.ws, m))
        self.assertEqual([x.get("file_only") for x in ctx["recent"]], [None, True])

    def test_a_file_is_never_a_recap(self):
        name = "[file: my takeaways - 1. add the dns records 2. move the job over.pdf]"
        did = self.staged("Hi, can you add the two DNS records?")
        m = drafts.load(did)
        text = "My takeaways:\n1. add the dns records\n2. move the nightly job over"
        self.assertIsNotNone(self.live([(False, text, False)], lambda: drafts.find_recap(self.ws, m)), "control")
        with patch.object(drafts, "recap_points", return_value=["a b", "c d"]):
            self.assertIsNone(self.live([(False, name, True)], lambda: drafts.find_recap(self.ws, m)))


class AuditTest(DraftsBase):
    """#232: `drafts audit` searches every chat for a send that was edited or went to another chat, with
    one verdict per draft and its evidence; it never closes a draft. stage refuses a new-chat draft whose
    text already went out somewhere; mark-sent --message records the chosen message."""

    GROUP = "Alice Adams, Bob Brown"
    TEXT = ("Hi both, the staging DNS fix is merged in #412, see [the runbook](https://example.com/runbook/dns). "
            "Can one of you add the two records today? I'll watch the deploy after lunch.")
    # prefix added, the link rendered as "label (url)", the last sentence dropped
    REWORDED = ("quick one: the staging DNS fix is merged in #412, see the runbook "
                "(https://example.com/runbook/dns). Can one of you add the two records today?")
    LIB = Path(__file__).resolve().parents[1] / "lib" / "drafts.py"

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.minute = 0

    def chat(self, chat, rows, chat_id=None, when=None):
        """One ingested chat-day folder: rows of (datetime, speaker, text, mid); every chat its own folder."""
        self.minute += 1
        when = when or (datetime.now() + timedelta(minutes=self.minute))
        folder = self.ws / when.strftime("%Y-%m-%d-%H%M")
        folder.mkdir()
        segs = [{"start": 0, "end": 0, "speaker": spk, "epoch_ms": int(t.timestamp() * 1000), "mid": mid,
                 "text": text} for t, spk, text, mid in rows]
        (folder / "teams.diarization.json").write_text(json.dumps({
            "base": "teams", "source": {"kind": "teams-chat", "chat_name": chat, "day": when.strftime("%Y-%m-%d"),
                                        **({"chat_id": chat_id} if chat_id else {})},
            "names": {}, "roles": {"Me_Self": "self"}, "segments": segs}))

    def draft(self, to, topic, text=None, **kw):
        did = drafts.new(to, topic, [str(self.page)], **kw)["id"]
        drafts.write(did, text=text or self.TEXT, **GOOD_CLAIMS)
        drafts.verify(did)
        return did

    def staged(self, to, topic, text=None, **kw):
        did = self.draft(to, topic, text, **kw)
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual([s["id"] for s in r["staged"]], [did], r)
        return did, datetime.fromisoformat(drafts.load(did)["staged_at"].replace("Z", "+00:00")).astimezone()

    def verdict(self, did, **kw):
        r = drafts.audit(self.ws, did, **kw)
        rows = [d for d in r["drafts"] if d["id"] == did]
        self.assertEqual(len(rows), 1, r)
        return rows[0]

    # ---- the Done-when cases ----
    def test_a_reworded_send_in_another_chat_with_some_recipients_is_sent_elsewhere(self):
        did, at = self.staged(self.GROUP, "dns fix", new_chat=True)
        self.chat("Bob Brown", [(at - timedelta(days=2), "Bob_Brown", "lunch on friday?", "dm0"),
                                (at + timedelta(minutes=3), "Me_Self", self.REWORDED, "dm1"),
                                (at + timedelta(minutes=5), "Bob_Brown", "on it", "dm2")],
                  chat_id="19:dm@unq.gbl.spaces")
        before = (drafts.ddir(did) / "draft.json").read_bytes()
        v = self.verdict(did)
        self.assertEqual(v["verdict"], "sent elsewhere", v)
        self.assertEqual(v["message"]["mid"], "dm1")
        self.assertEqual(v["message"]["chat"], "Bob Brown")
        self.assertEqual(v["recipients_in"], ["Bob Brown"])
        self.assertEqual(v["recipients_not_in"], ["Alice Adams"])
        self.assertTrue(v["edited"])
        self.assertTrue(any("watch the deploy" in s for s in v["dropped"]), v)
        self.assertTrue(any("two records today" in s for s in v["kept"]), v)
        self.assertIn("#412", v["shared_tokens"])
        self.assertIn("https://example.com/runbook/dns", v["shared_tokens"])
        self.assertIn(f"mark-sent {did} --message dm1", v["confirm"])
        self.assertEqual(drafts.load(did)["status"], "staged", "audit closed the draft")
        self.assertEqual((drafts.ddir(did) / "draft.json").read_bytes(), before, "audit wrote the draft")

    def test_a_look_alike_that_is_another_drafts_send_is_excluded_and_named(self):
        other, at = self.staged("Carol Chen", "carol dns", text=self.TEXT.replace("Hi both", "Hi Carol"))
        self.chat("Carol Chen", [(at + timedelta(minutes=1), "Me_Self",
                                  self.TEXT.replace("Hi both", "Hi Carol"), "c1")])
        drafts.close(other, "sent", ws=self.ws)
        self.assertEqual(drafts.load(other)["sent_message"]["mid"], "c1")
        did, _ = self.staged("Dana Diaz", "dana dns")
        v = self.verdict(did)
        self.assertEqual(v["verdict"], "not sent", v)
        ex = [x for x in v["excluded"] if x["mid"] == "c1"]
        self.assertEqual(len(ex), 1, v)
        self.assertEqual(ex[0]["draft"], other)
        self.assertIn(f"matches draft {other}'s send", ex[0]["why"])
        self.assertIsNone(v.get("message"))
        with self.assertRaises(drafts.DraftsError) as cm:  # the hand-close false positive of the issue
            drafts.close(did, "sent", ws=self.ws, message="c1")
        self.assertIn(other, str(cm.exception))
        self.assertEqual(drafts.load(did)["status"], "staged")

    def test_not_sent_lists_the_chats_searched_and_the_cache_caveat(self):
        old = datetime.now() - timedelta(days=60)
        self.chat("Test Person", [(old, "Test_Person", "ping", "t0")], when=old)
        did, at = self.staged("Test Person", "dns fix")
        self.chat("Other Chat", [(at + timedelta(minutes=2), "Me_Self", "unrelated: lunch at noon works", "o1")],
                  chat_id="19:other@thread.v2")
        v = self.verdict(did)
        self.assertEqual(v["verdict"], "not sent", v)
        self.assertIn("Other Chat", v["chats_searched"])
        self.assertIn("Test Person", v["chats_searched"])
        self.assertIsNone(v["last_own_in_target"])
        cav = v["coverage"]["caveat"] or ""
        self.assertIn("no messages in this chat since", cav)
        self.assertIn(old.strftime("%Y-%m-%d"), cav)
        self.assertIn("can't rule out a send from another device", cav)
        self.assertIn("Teams cache", " ".join(v["coverage"].get("notes") or []), "cache off is a caveat too")
        self.assertEqual(drafts.load(did)["status"], "staged")
        # an own message in the target chat after staging is the last own message, and lifts the caveat
        self.chat("Test Person", [(at + timedelta(minutes=4), "Me_Self", "also, see you at 3", "t1")])
        v = self.verdict(did)
        self.assertEqual(v["verdict"], "not sent", v)
        self.assertEqual(v["last_own_in_target"]["mid"], "t1")
        self.assertIsNone(v["coverage"]["caveat"], v["coverage"])

    def test_cache_caveat_day_is_the_local_day_not_utc(self):
        """#237: 21:00 Pacific is the next day in UTC; the caveat names the local day the chat folder has."""
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/Los_Angeles"
        time.tzset()
        try:
            old = (datetime.now() - timedelta(days=60)).replace(hour=21, minute=0, second=0, microsecond=0)
            self.chat("Test Person", [(old, "Test_Person", "ping", "t0")], when=old)
            did, _ = self.staged("Test Person", "dns fix")
            cav = self.verdict(did)["coverage"]["caveat"] or ""
            self.assertIn(f"since {old:%Y-%m-%d}:", cav)
            self.assertNotIn(f"since {old + timedelta(days=1):%Y-%m-%d}:", cav)
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()

    def test_sent_and_probably_sent_edited_in_the_target_chat(self):
        did, at = self.staged("Test Person", "dns fix")
        self.chat("Test Person", [(at + timedelta(minutes=1), "Me_Self", self.TEXT, "t1")])
        v = self.verdict(did)
        self.assertEqual((v["verdict"], v["message"]["mid"]), ("sent", "t1"), v)
        self.assertEqual(drafts.load(did)["status"], "staged", "audit never closes")
        did2, at2 = self.staged("Second Person", "dns fix two")
        self.chat("Second Person", [(at2 + timedelta(minutes=1), "Me_Self", self.REWORDED, "s1")])
        v = self.verdict(did2)
        self.assertEqual((v["verdict"], v["message"]["mid"]), ("probably sent, edited", "s1"), v)
        self.assertTrue(0 < v["ratio"] < 1, v)
        self.assertTrue(v["dropped"], v)

    def test_cache_messages_are_searched_and_name_the_chat_and_roster(self):
        import teams_cache
        did, at = self.staged(self.GROUP, "dns fix", new_chat=True)
        cached = [{"chat_id": "19:dm@unq.gbl.spaces", "author": "Me Self", "self": True,
                   "epoch_ms": int((at + timedelta(minutes=3)).timestamp() * 1000), "text": self.REWORDED,
                   "message_id": "1763650000000"}]
        rosters = {"19:dm@unq.gbl.spaces": {"members": ["Bob Brown"], "one_on_one": True}}
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}), \
                patch.object(teams_cache, "_leveldb", return_value=self.root), \
                patch.object(teams_cache, "load", return_value={"rosters": rosters, "messages": cached}), \
                patch.object(teams_cache, "name_chats", return_value={"19:dm@unq.gbl.spaces": "Bob Brown"}):
            v = self.verdict(did)
        self.assertEqual((v["verdict"], v["message"]["mid"]), ("sent elsewhere", "1763650000000"), v)
        self.assertEqual(v["message"]["chat"], "Bob Brown")
        self.assertEqual((v["recipients_in"], v["recipients_not_in"]), (["Bob Brown"], ["Alice Adams"]))

    def test_stage_refuses_a_new_chat_draft_whose_text_already_went_out(self):
        did = self.draft(self.GROUP, "dns fix", new_chat=True)
        soon = datetime.now() + timedelta(seconds=30)
        self.chat("Bob Brown (chat 1a2b3c)", [(soon, "Me_Self", self.TEXT, "g1")], chat_id="19:grp@thread.v2")
        r = drafts.stage([did], ws=self.ws, dry_run=True)
        self.assertEqual([f["id"] for f in r["failed"]], [did], r)
        self.assertIn("g1", r["failed"][0]["why"])
        self.assertIn("--force", r["failed"][0]["why"])
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual(r["staged"], [], r)
        self.assertEqual(self.stager_calls(), [], "staged over a message that already went out")
        self.assertEqual(drafts.load(did)["status"], "verified", "the guard only refuses, it marks nothing")
        r = drafts.stage([did], ws=self.ws, dry_run=True, replace=True)
        self.assertEqual(r["failed"], [], r)
        r = drafts.stage([did], ws=self.ws, force=True)
        self.assertEqual([s["id"] for s in r["staged"]], [did], r)
        out = subprocess.run([sys.executable, str(self.LIB), "stage", did, "--force", "--dry-run", "--ws",
                              str(self.ws)], capture_output=True, text=True, env=os.environ)
        self.assertNotIn("unrecognized", out.stderr)

    def test_restage_of_a_new_chat_draft_after_a_send_in_an_existing_chat_refuses(self):
        did, at = self.staged(self.GROUP, "dns fix", new_chat=True)
        self.chat("Bob Brown (chat 1a2b3c)", [(at + timedelta(minutes=2), "Me_Self", self.TEXT, "g1")],
                  chat_id="19:grp@thread.v2")
        drafts.write(did, text=self.TEXT + " Thanks.")
        drafts.verify(did)
        r = drafts.stage([did], ws=self.ws)
        self.assertEqual([f["id"] for f in r["failed"]], [did], r)
        self.assertIn("g1", r["failed"][0]["why"])
        self.assertEqual(len(self.stager_calls()), 1, "a second paste after the send")
        out = subprocess.run([sys.executable, str(self.LIB), "stage", did, "--ws", str(self.ws)],
                             capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 1, out)
        self.assertIn("--force", out.stderr)

    def test_mark_sent_message_stores_that_message(self):
        did, at = self.staged(self.GROUP, "dns fix", new_chat=True)
        self.chat("Bob Brown", [(at + timedelta(minutes=3), "Me_Self", self.REWORDED, "dm1")],
                  chat_id="19:dm@unq.gbl.spaces")
        with self.assertRaises(drafts.DraftsError):  # a message the workspace doesn't hold
            drafts.close(did, "sent", ws=self.ws, message="nope")
        self.assertEqual(drafts.load(did)["status"], "staged")
        r = drafts.close(did, "sent", "rewrote it, sent to Bob", ws=self.ws, message="dm1")
        m = drafts.load(did)
        self.assertEqual((m["status"], m["sent_message"]["mid"]), ("sent", "dm1"), m)
        self.assertEqual(m["sent_message"]["chat"], "Bob Brown")
        self.assertEqual(m["sent_message"]["chat_id"], "19:dm@unq.gbl.spaces")
        self.assertEqual(r["sent_message"]["mid"], "dm1")
        self.assertEqual(m["sent_text"], self.REWORDED, "the edit baseline is what went out")
        self.assertEqual(drafts.state(m), "sent")
        did2, at2 = self.staged("Test Person", "cli")
        self.chat("Other Chat", [(at2 + timedelta(minutes=1), "Me_Self", self.REWORDED, "o9")])
        out = subprocess.run([sys.executable, str(self.LIB), "mark-sent", did2, "--message", "o9", "--ws",
                              str(self.ws)], capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual(drafts.load(did2)["sent_message"]["mid"], "o9")

    # ---- selection, CLI and MCP ----
    def test_audit_selects_staged_drafts_and_staged_before(self):
        young, _ = self.staged("Test Person", "young")
        old, _ = self.staged("Second Person", "old")
        m = drafts.load(old)
        from datetime import timezone
        m["staged_at"] = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat(timespec="seconds")[:19] + "Z"
        drafts.save(m)
        self.assertEqual({d["id"] for d in drafts.audit(self.ws)["drafts"]}, {young, old})
        self.assertEqual([d["id"] for d in drafts.audit(self.ws, staged_before="48h")["drafts"]], [old])
        out = subprocess.run([sys.executable, str(self.LIB), "audit", "--staged-before", "48h", "--json", "--ws",
                              str(self.ws)], capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out)
        self.assertEqual([d["id"] for d in json.loads(out.stdout)["drafts"]], [old])
        out = subprocess.run([sys.executable, str(self.LIB), "audit", young, "--ws", str(self.ws)],
                             capture_output=True, text=True, env=os.environ)
        self.assertEqual(out.returncode, 0, out)
        self.assertIn(f"{young}: not sent", out.stdout)

    def test_mcp_audit_and_close_with_message(self):
        try:
            import mcp_server
        except ModuleNotFoundError as e:
            self.skipTest(f"needs the mcp SDK: {e}")
        did, at = self.staged(self.GROUP, "dns fix", new_chat=True)
        self.chat("Bob Brown", [(at + timedelta(minutes=3), "Me_Self", self.REWORDED, "dm1")],
                  chat_id="19:dm@unq.gbl.spaces")
        out = mcp_server.whosaid_draft_audit(id=did, workspace=str(self.ws))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["drafts"][0]["verdict"], "sent elsewhere")
        self.assertEqual(drafts.load(did)["status"], "staged")
        out = mcp_server.whosaid_draft_close(id=did, status="sent", workspace=str(self.ws), message="dm1")
        self.assertTrue(out["ok"], out)
        self.assertEqual(drafts.load(did)["sent_message"]["mid"], "dm1")

    def test_mcp_stage_force_bypasses_the_new_chat_guard(self):
        try:
            import asyncio
            import mcp_server
        except ModuleNotFoundError as e:
            self.skipTest(f"needs the mcp SDK: {e}")
        did = self.draft(self.GROUP, "dns fix", new_chat=True)
        self.chat("Bob Brown (chat 1a2b3c)", [(datetime.now() + timedelta(seconds=30), "Me_Self", self.TEXT, "g1")],
                  chat_id="19:grp@thread.v2")
        out = asyncio.run(mcp_server.whosaid_draft_stage(id=did, dry_run=True, workspace=str(self.ws)))
        self.assertEqual([f["id"] for f in out["failed"]], [did], out)
        self.assertIn("force=true", out["failed"][0]["why"])
        out = asyncio.run(mcp_server.whosaid_draft_stage(id=did, dry_run=True, force=True, workspace=str(self.ws)))
        self.assertEqual(out["failed"], [], out)

    # ---- false positives ----
    def test_same_topic_messages_with_the_same_link_or_ref_are_not_matches(self):
        # measured near misses: ratio 0.4 to 0.6 with a shared link or #ref, no draft sentence kept
        for t in ["Can one of you review #412 when you get a chance? I'll be out after lunch.",
                  "the staging deploy is done, see https://example.com/runbook/dns for the dns part; records look fine",
                  "Hi both, the staging cert renewal is merged in #418. Can one of you rotate the keys today?",
                  "can you two add the dns records today? the fix is in"]:
            self.assertIsNone(drafts.audit_score([self.TEXT], t)["tier"], t)
        self.assertEqual(drafts.audit_score([self.TEXT], self.REWORDED)["tier"], "strong")
        did, at = self.staged(self.GROUP, "dns fix", new_chat=True)
        self.chat("Ops Room", [(at + timedelta(minutes=2), "Me_Self",
                                "Can one of you review #412 when you get a chance? I'll be out after lunch.", "n1")],
                  chat_id="19:ops@thread.v2")
        self.assertEqual(self.verdict(did)["verdict"], "not sent")
        r = drafts.stage([did], ws=self.ws, dry_run=True, replace=False)
        self.assertNotIn("n1", json.dumps(r["failed"]), "the guard took a same-topic message for the send")

    def test_a_sibling_staged_drafts_send_in_its_own_chat_is_excluded_and_named(self):
        sib, at = self.staged("Carol Chen", "carol dns")  # the same text, not marked sent yet
        self.chat("Carol Chen", [(at + timedelta(minutes=1), "Me_Self", self.TEXT, "c1")])
        did, _ = self.staged("Dana Diaz", "dana dns")
        v = self.verdict(did)
        self.assertEqual(v["verdict"], "not sent", v)
        ex = [x for x in v["excluded"] if x["mid"] == "c1"]
        self.assertEqual([x["draft"] for x in ex], [sib], v)
        self.assertIn(f"matches draft {sib}'s send", ex[0]["why"])
        self.assertEqual(self.verdict(sib)["verdict"], "sent", "the sibling still sees its own send")

    def test_a_new_chat_draft_without_a_thread_id_targets_the_chat_by_name(self):
        did, at = self.staged("Test Person", "dns fix", new_chat=True)
        self.assertFalse(drafts.load(did).get("thread_id_source"))
        self.chat("Test Person", [(at + timedelta(minutes=1), "Me_Self", self.TEXT, "t1")])
        v = self.verdict(did)
        self.assertEqual((v["verdict"], v["message"]["mid"]), ("sent", "t1"), v)


class MergeTest(DraftsBase):
    """#188: drafts merge folds rival open drafts to one recipient into one."""

    def session(self, sid, name):
        (self.root / "sessions" / f"{sid}.json").write_text(json.dumps(
            {"sessionId": sid, "name": name, "pid": os.getpid(), "cwd": f"/repo/{name}"}))

    def make_pair(self):
        """A (worker-a, verified) and B (worker-b, verified), both to Test Person, sharing claim b."""
        a = self.ready()
        self.session("sess-2222", "worker-b")
        self.page2 = self.root / "page2.html"
        self.page2.write_text("<html>y</html>")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-2222"}):
            b = drafts.new("Test Person", "wildcards", [str(self.page), str(self.page2)], separate=True,
                           mentions=["Other Person"])["id"]
            drafts.write(b, text="Also, wildcards work.", claims=[
                GOOD_CLAIMS["claims"][1],
                {"key": "d", "text": "a new claim", "kind": "status", "verdict": "unverified"}],
                stakeholders=[{"name": "Test Person", "speaker": "Test_Person", "why": "owns dns",
                               "searched": ["wildcards", "dns records"]},
                              {"name": "Other Person", "speaker": "Other_Person", "why": "reviews",
                               "searched": ["review"]}],
                docs=[{"url": "https://example.com/d", "what": "doc"}])
            drafts.verify(b)
        return a, b

    def merge(self, *a, **k):
        return drafts.merge(*a, **k)

    def test_counts_are_sums_minus_duplicates_and_text_is_kept(self):
        a, b = self.make_pair()
        before_a, before_b = drafts.claims_of(drafts.load(a)), drafts.claims_of(drafts.load(b))
        self.assertEqual((len(before_a["claims"]), len(before_b["claims"])), (3, 2))
        r = self.merge(a, [b], text="One merged message.", force=True)
        c = drafts.claims_of(drafts.load(a))
        self.assertEqual(len(c["claims"]), 3 + 2 - 1)
        self.assertEqual({k["key"] for k in c["claims"]}, {"a", "b", "c", "d"})
        self.assertEqual(len(c["stakeholders"]), 1 + 2 - 1)
        tp = next(x for x in c["stakeholders"] if x["speaker"] == "Test_Person")
        self.assertEqual(tp["searched"], ["dns records", "wildcards"], "searched lists merge without duplicates")
        self.assertEqual(len(drafts.load(a)["pages"]), 1 + 2 - 1)
        self.assertEqual(drafts.load(a)["mentions"], ["Other Person"])
        self.assertEqual(c["docs"], [{"url": "https://example.com/d", "what": "doc"}])
        self.assertEqual(drafts.show(a)["text"], "One merged message.")
        self.assertEqual((len(r["claims"]), len(r["stakeholders"]), len(r["pages"])), (4, 2, 2))

    def test_from_owner_becomes_contributor_and_from_is_dropped(self):
        a, b = self.make_pair()
        self.merge(a, [b], text="Merged.", force=True)
        m = drafts.load(a)
        self.assertEqual([c["sessionId"] for c in m["contributors"]], ["sess-2222"])
        self.assertEqual(m["merged_from"], [b])
        self.assertEqual([e["event"] for e in m["history"]][-1], "merged")
        fb = drafts.load(b)
        self.assertEqual((fb["status"], fb["merged_into"]), ("dropped", a))
        self.assertEqual([e["event"] for e in fb["history"]][-2:], ["dropped", "merged"])
        self.assertEqual(fb["history"][-1]["merged_into"], a)

    def test_from_owned_by_another_live_session_needs_force(self):
        a, b = self.make_pair()
        with self.assertRaises(drafts.DraftsError) as e:
            self.merge(a, [b], text="Merged.")
        self.assertIn("belongs to live session", str(e.exception))
        self.assertEqual(drafts.load(b)["status"], "verified", "a refused merge writes nothing")
        self.assertEqual(drafts.load(a).get("merged_from"), None)
        self.merge(a, [b], text="Merged.", force=True)
        self.assertEqual(drafts.load(b)["status"], "dropped")
        # the same rule as drop: the user at a terminal (no session) needs no force
        a2, b2 = self.make_pair_again()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}):
            self.merge(a2, [b2], text="Merged.")
        self.assertEqual(drafts.load(b2)["status"], "dropped")

    def make_pair_again(self):
        for d in drafts.all_drafts():
            if d["status"] in drafts.OPEN:
                drafts.close(d["id"], "dropped", force=True)
        a = self.ready(to="Test Person", topic="again")
        b = drafts.new("Test Person", "again two", separate=True)["id"]
        drafts.write(b, text="more", **GOOD_CLAIMS)
        return a, b

    def test_into_goes_stale_then_stage_works_after_reverify(self):
        a, b = self.make_pair()
        self.assertEqual(drafts.state(drafts.load(a)), "verified")
        self.merge(a, [b], text="One merged message.", force=True)
        self.assertTrue(drafts.state(drafts.load(a)).startswith("stale"))
        r = drafts.stage([a])
        self.assertEqual(r["staged"], [])
        self.assertIn("stale", r["failed"][0]["why"])
        drafts.verify(a)
        r = drafts.stage([a])
        self.assertEqual([x["id"] for x in r["staged"]], [a], r)
        self.assertEqual(len(self.stager_calls()), 1)

    def test_into_goes_stale_even_when_nothing_changes(self):
        a = self.ready()
        b = drafts.new("Test Person", "same", separate=True)["id"]
        drafts.write(b, text="x", **GOOD_CLAIMS)
        drafts.write(b, pages=[str(self.page)])
        text = drafts.show(a)["text"]
        self.merge(a, [b], text=text)
        self.assertTrue(drafts.state(drafts.load(a)).startswith("stale"))
        drafts.verify(a)
        self.assertEqual(drafts.state(drafts.load(a)), "verified")

    def test_stage_refusal_suggests_merge_and_list_counts_rivals(self):
        a, b = self.make_pair()
        r = drafts.stage([a])
        self.assertIn(f"whosaid drafts merge {a} {b}", r["failed"][0]["why"])
        rows = {x["id"]: x for x in drafts.listing()}
        self.assertEqual((rows[a]["rivals"], rows[b]["rivals"]), (1, 1))
        other = self.ready(to="Someone Else", topic="solo")
        self.assertEqual({x["id"]: x for x in drafts.listing()}[other]["rivals"], 0)
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            drafts.main(["list"])
        self.assertIn("rivals: 1", out.getvalue())

    def test_show_lists_merged_from_and_list_all_shows_merged_into(self):
        import io
        from contextlib import redirect_stdout
        a, b = self.make_pair()
        self.merge(a, [b], text="Merged.", force=True)
        out = io.StringIO()
        with redirect_stdout(out):
            drafts.main(["show", a])
        self.assertIn(f"merged_from: {b}", out.getvalue())
        rows = {x["id"]: x for x in drafts.listing(include_closed=True)}
        self.assertEqual((rows[b]["state"], rows[b]["merged_into"]), ("dropped", a))
        self.assertNotIn(b, {x["id"] for x in drafts.listing()})
        out = io.StringIO()
        with redirect_stdout(out):
            drafts.main(["list", "--all"])
        self.assertIn(f"merged_into: {a}", out.getvalue())
        self.assertEqual(drafts.show(a)["merged_from"], [b])

    def test_clash_on_a_key_refuses_and_lists_it(self):
        a, b = self.make_pair()
        c = drafts.claims_of(drafts.load(b))
        c["claims"][0] = {**c["claims"][0], "evidence": "https://example.com/other"}
        drafts.write(b, claims=c["claims"], force=True)
        with self.assertRaises(drafts.DraftsError) as e:
            self.merge(a, [b], text="Merged.", force=True)
        self.assertIn("clashes", str(e.exception))
        self.assertIn("b:", str(e.exception))
        self.assertIn(drafts.load(b)["status"], drafts.OPEN)
        self.assertEqual(drafts.load(a).get("merged_from"), None)
        v = drafts.claims_of(drafts.load(b))
        v["claims"][0] = {**v["claims"][0], "evidence": GOOD_CLAIMS["claims"][1]["evidence"], "verdict": "unverified"}
        drafts.write(b, claims=v["claims"], force=True)
        dry = self.merge(a, [b], force=True, dry_run=True)
        self.assertEqual([x["key"] for x in dry["clashes"]], ["b"])

    def test_dry_run_writes_nothing(self):
        a, b = self.make_pair()
        snap = {p.relative_to(self.root): p.read_bytes() for p in (self.root / "drafts").rglob("*") if p.is_file()}
        r = self.merge(a, [b], text="x", force=True, dry_run=True)
        self.assertTrue(r["dry_run"])
        self.assertEqual((len(r["claims"]), len(r["stakeholders"]), len(r["pages"]), r["clashes"]), (4, 2, 2, []))
        after = {p.relative_to(self.root): p.read_bytes() for p in (self.root / "drafts").rglob("*") if p.is_file()}
        self.assertEqual(snap, after)
        self.assertEqual(drafts.state(drafts.load(a)), "verified")
        self.assertEqual(drafts.load(b)["status"], "verified")

    def test_without_text_the_texts_are_joined_and_verify_flags_paragraphs(self):
        a, b = self.make_pair()
        r = self.merge(a, [b], force=True)
        self.assertTrue(r["text_joined"])
        self.assertEqual(drafts.show(a)["text"], "Hi, can you add the two DNS records?\n\nAlso, wildcards work.")
        v = drafts.verify(a)
        self.assertTrue(any("max_paragraphs" in w for w in v["voice_warnings"]), v["voice_warnings"])
        self.assertTrue(any("joined" in w for w in v["voice_warnings"]), v["voice_warnings"])
        d = self.root / "ws"
        d.mkdir()
        (d / "whosaid.toml").write_text('[drafts]\nvoice_lint = "enforce"\n')
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(a, ws=str(d))
        self.assertIn("max_paragraphs", str(e.exception))
        drafts.write(a, text="One short message.")
        v = drafts.verify(a, ws=str(d))
        self.assertEqual(v["voice_warnings"], [])

    def test_refusals(self):
        a, b = self.make_pair()
        other = self.ready(to="Someone Else", topic="solo")
        with self.assertRaises(drafts.DraftsError) as e:
            self.merge(a, [other], force=True)
        self.assertIn("same recipient", str(e.exception))
        with self.assertRaises(drafts.DraftsError):
            self.merge(a, [a])
        with self.assertRaises(drafts.DraftsError):
            self.merge(a, [])
        drafts.close(b, "dropped", force=True)
        with self.assertRaises(drafts.DraftsError) as e:
            self.merge(a, [b], force=True)
        self.assertIn("only open drafts", str(e.exception))

    def test_cli_merge_dry_run_and_real(self):
        import io
        from contextlib import redirect_stdout
        a, b = self.make_pair()
        tf = self.root / "merged.md"
        tf.write_text("A merged note.\n")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = drafts.main(["merge", a, b, "--text-file", str(tf), "--dry-run", "--force"])
        self.assertEqual(rc, 0)
        self.assertIn("would merge", out.getvalue())
        self.assertEqual(drafts.load(b)["status"], "verified")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = drafts.main(["merge", a, b, "--text-file", str(tf), "--force"])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("4 claim(s), 2 stakeholder(s), 2 page(s)", out.getvalue())
        self.assertEqual(drafts.show(a)["text"], "A merged note.")



class FakeDevTools:
    """/json/version on a local port, answering like a browser (Browser: Edg/... is the Teams app)."""

    def __init__(self, browser, targets=()):
        import http.server
        import threading

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                listed = [{"id": t, "type": "page"} for t in targets]
                body = json.dumps(listed if self.path.startswith("/json/list") else {"Browser": browser}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class StagerChoiceTest(DraftsBase):
    """stage says which stager and port it uses, and warns when an override would miss the Teams app."""

    def app(self, browser="Edg/150.0.0.0"):
        f = FakeDevTools(browser)
        self.addCleanup(f.close)
        return f.port

    def test_builtin_stager_reports_the_teams_app_port(self):
        did = self.ready()
        port = self.app()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            r = drafts.stage([did], dry_run=True)
        info = r["stager_info"]
        self.assertEqual(info["kind"], "built-in")
        self.assertIn(f"Teams app on port {port}", info["target"])
        self.assertNotIn("warning", info)

    def test_builtin_stager_without_the_app_reports_the_browser_port(self):
        did = self.ready()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_BROWSER_CDP_PORT": ""}):
            r = drafts.stage([did], dry_run=True)
        self.assertIn("browser on port 9222", r["stager_info"]["target"])
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_CDP_PORT": "9555"}):
            r = drafts.stage([did], dry_run=True)
        self.assertIn("browser on port 9555", r["stager_info"]["target"])

    def test_override_is_named_and_stage_ts_warns_when_the_app_answers(self):
        did = self.ready()
        r = drafts.stage([did], dry_run=True)
        info = r["stager_info"]
        self.assertEqual(info["kind"], "override")
        self.assertIn("WHOSAID_DRAFTS_STAGER", info["stager"])
        self.assertNotIn("warning", info)
        port = self.app()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "bun /skills/x/stage.ts",
                                     "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            r = drafts.stage([did], dry_run=True)
        self.assertIn("stage.ts", r["stager_info"]["warning"])
        self.assertIn("env -u WHOSAID_DRAFTS_STAGER", r["stager_info"]["warning"])
        not_app = self.app("Chrome/150.0.0.0")
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "bun /skills/x/stage.ts",
                                     "WHOSAID_TEAMS_CDP_PORT": str(not_app)}):
            r = drafts.stage([did], dry_run=True)
        self.assertNotIn("warning", r["stager_info"])

    def test_cli_prints_the_stager_and_the_warning(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        did = self.ready()
        port = self.app()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "bun /skills/x/stage.ts",
                                     "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                drafts.main(["stage", did, "--dry-run"])
        self.assertIn("stager: WHOSAID_DRAFTS_STAGER=bun /skills/x/stage.ts", err.getvalue())
        self.assertIn("warning:", err.getvalue())
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                drafts.main(["stage", did, "--dry-run"])
        self.assertIn(f"stager: built-in drafts_stager.py, Teams app on port {port}", err.getvalue())


class ThreadIdTest(DraftsBase):
    """stage passes the chat's thread id so the stager can tell two chats with one title apart."""

    def test_draft_thread_id_is_passed(self):
        did = self.ready()
        m = drafts.load(did)
        m["thread_id"] = "19:abc@thread.v2"
        drafts.save(m)
        r = drafts.stage([did], dry_run=True)
        argv = r["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--thread-id") + 1], "19:abc@thread.v2")

    def test_cache_names_one_chat(self):
        did = self.ready(to="Ann and Bo Chen")
        import teams_cache
        names = {"19:abc@thread.v2": "Ann and Bo Chen", "19:zzz@thread.v2": "Someone Else"}
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}), \
                patch.object(teams_cache, "_leveldb", return_value=self.root), \
                patch.object(teams_cache, "load", return_value={}), \
                patch.object(teams_cache, "name_chats", return_value=names):
            r = drafts.stage([did], dry_run=True)
            argv = r["would_run"][0]["argv"]
            self.assertEqual(argv[argv.index("--thread-id") + 1], "19:abc@thread.v2")
            names["19:dup@thread.v2"] = "ann and bo chen"  # two chats with that name: no id, title check
            r = drafts.stage([did], dry_run=True)
            self.assertNotIn("--thread-id", r["would_run"][0]["argv"])

    def test_no_cache_no_thread_id(self):
        did = self.ready()
        r = drafts.stage([did], dry_run=True)
        self.assertNotIn("--thread-id", r["would_run"][0]["argv"])

    def test_new_takes_a_thread_id(self):
        did = self.ready(to="Ann and Bo Chen", thread_id="19:grp@thread.v2")
        m = drafts.load(did)
        self.assertEqual((m["thread_id"], m["thread_id_source"]), ("19:grp@thread.v2", "given"))
        argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--thread-id") + 1], "19:grp@thread.v2")

    # ---- Q896: group_name (a new group even when one exists) and 19:preview- ids ----
    def test_group_name_is_stored_and_passed_to_the_stager(self):
        did = self.ready(to="Alice Adams, Bob Brown", group_name="Launch crew")
        self.assertEqual(drafts.load(did)["group_name"], "Launch crew")
        argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--group-name") + 1], "Launch crew")
        self.assertNotIn("--thread-id", argv, "a new group has no thread id yet")

    def test_group_name_needs_two_or_more_people(self):
        with self.assertRaises(drafts.DraftsError):
            drafts.new("Ann Lee", "dns records", [str(self.page)], group_name="Launch crew")

    def test_group_name_skips_a_thread_id_other_drafts_learned(self):
        old = self.ready(to="Alice Adams, Bob Brown", topic="older")
        m = drafts.load(old)
        m["thread_id"], m["thread_id_source"] = "19:ab@thread.v2", "staged"
        drafts.save(m)
        did = self.ready(to="Alice Adams, Bob Brown", topic="new group", group_name="Launch crew")  # joins the open draft
        argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertNotIn("--thread-id", argv)

    def test_preview_thread_id_is_refused_given_and_never_reused(self):
        with self.assertRaises(drafts.DraftsError):
            drafts.new("Alice Adams, Bob Brown", "dns records", [str(self.page)], thread_id="19:preview-1234")
        old = self.ready(to="Alice Adams, Bob Brown", topic="older")
        m = drafts.load(old)
        m["thread_id"], m["thread_id_source"] = "19:preview-1234", "staged"  # what an older stage stored
        drafts.save(m)
        self.assertNotIn("--thread-id", drafts.stage([old], dry_run=True)["would_run"][0]["argv"])
        self.assertIsNone(drafts._thread_id_from_other_drafts({"id": "x", "to": "Alice Adams, Bob Brown"}))

    def cache(self, names, rosters):
        import teams_cache
        return [patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}),
                patch.object(teams_cache, "_leveldb", return_value=self.root),
                patch.object(teams_cache, "load", return_value={"rosters": rosters}),
                patch.object(teams_cache, "name_chats", return_value=names)]

    def test_new_chat_group_draft_passes_the_member_set_thread_id(self):
        # #223: a new-chat draft to a group that already exists gets that group's id, so the stager opens it
        did = self.ready(to="Bob Brown, Alice Adams", new_chat=True)
        names = {"19:grp@thread.v2": "19:grp@thread.v2", "19:dm@unq.gbl.spaces": "Bob Brown"}
        rosters = {"19:grp@thread.v2": {"members": ["Alice Adams", "Bob Brown"]},
                   "19:dm@unq.gbl.spaces": {"members": ["Bob Brown"], "one_on_one": True}}
        ps = self.cache(names, rosters)
        for p in ps:
            p.start()
        try:
            argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        finally:
            for p in ps:
                p.stop()
        self.assertIn("--new-chat", argv)
        self.assertEqual(argv[argv.index("--thread-id") + 1], "19:grp@thread.v2")

    def test_new_chat_one_on_one_draft_passes_no_thread_id(self):
        # a 1:1 new chat keeps the New message path (Teams itself reuses the 1:1): no lookup, no id
        did = self.ready(to="Bob Brown", new_chat=True)
        names = {"19:dm@unq.gbl.spaces": "Bob Brown"}
        rosters = {"19:dm@unq.gbl.spaces": {"members": ["Bob Brown"], "one_on_one": True}}
        ps = self.cache(names, rosters)
        for p in ps:
            p.start()
        try:
            argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        finally:
            for p in ps:
                p.stop()
        self.assertIn("--new-chat", argv)
        self.assertNotIn("--thread-id", argv)

    def test_bad_thread_id_is_refused(self):
        for bad in ("Ann and Bo", "19:a b@thread.v2", "no-colon"):
            with self.assertRaises(drafts.DraftsError):
                drafts.new("Ann", "t", thread_id=bad)

    def test_member_list_resolves_an_untitled_group_by_roster(self):
        # #219: ingest named the group by its raw id (no member had posted yet), the rail shows
        # "Alice and Bob Brown", and the draft lists the members in another order
        names = {"19:grp@thread.v2": "19:grp@thread.v2", "19:dm@unq.gbl.spaces": "Bob Brown"}
        rosters = {"19:grp@thread.v2": {"members": ["Alice Adams", "Bob Brown"], "short_title": "Alice and Bob Brown"},
                   "19:dm@unq.gbl.spaces": {"members": ["Bob Brown"], "one_on_one": True}}
        for to in ("Bob Brown, Alice Adams", "Alice Adams, Bob Brown", "Alice and Bob Brown"):
            self.assertEqual(drafts.resolve_chat_id(to, names, rosters), "19:grp@thread.v2", to)

    def test_custom_group_title_resolves_by_members_and_by_title(self):
        names = {"19:grp@thread.v2": "Launch Plan"}
        rosters = {"19:grp@thread.v2": {"topic": "Launch Plan", "members": ["Alice Adams", "Bob Brown"]}}
        self.assertEqual(drafts.resolve_chat_id("Alice Adams, Bob Brown", names, rosters), "19:grp@thread.v2")
        self.assertEqual(drafts.resolve_chat_id("Launch Plan", names, rosters), "19:grp@thread.v2")

    def test_one_on_one_never_takes_the_id_of_a_group_named_like_it(self):
        # only Bob has posted in the group, so ingest named it "Bob Brown" and the 1:1 got the suffix
        names = {"19:grp@thread.v2": "Bob Brown", "19:dm@unq.gbl.spaces": "Bob Brown (chat 1a2b3c)"}
        rosters = {"19:grp@thread.v2": {"members": ["Alice Adams", "Bob Brown"]},
                   "19:dm@unq.gbl.spaces": {"members": ["Bob Brown"], "one_on_one": True}}
        self.assertEqual(drafts.resolve_chat_id("Bob Brown", names, rosters), "19:dm@unq.gbl.spaces")

    def test_two_groups_with_one_member_set_get_no_id(self):
        rosters = {"19:a@thread.v2": {"members": ["Alice Adams", "Bob Brown"]},
                   "19:b@thread.v2": {"members": ["Bob Brown", "Alice Adams"]}}
        self.assertIsNone(drafts.resolve_chat_id("Alice Adams, Bob Brown", {}, rosters))

    def test_a_users_own_alias_still_resolves(self):
        names = {"19:grp@thread.v2": "the launch chat"}
        rosters = {"19:grp@thread.v2": {"members": ["Alice Adams", "Bob Brown"]}}
        self.assertEqual(drafts.resolve_chat_id("the launch chat", names, rosters), "19:grp@thread.v2")

    def staging_stager(self, tid):
        """The fake stager reports the chat it typed into, like the real one."""
        stager = self.root / "fake-stager-tid.py"
        stager.write_text("import json\nprint(json.dumps({'sent': False, 'thread_id': %r}))\n" % tid)
        return patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": f"{sys.executable} {stager}"})

    def test_a_stage_keeps_the_thread_id_it_typed_into(self):
        # #219: with the cache off the next stage still knows the chat by id, not by text
        did = self.ready(to="Alice Adams, Bob Brown")
        with self.staging_stager("19:grp@thread.v2"):
            self.assertEqual(len(drafts.stage([did])["staged"]), 1)
        m = drafts.load(did)
        self.assertEqual((m["thread_id"], m["thread_id_source"]), ("19:grp@thread.v2", "staged"))
        drafts.write(did, text="Hi, can you add the two DNS records? Thanks")
        drafts.verify(did)
        argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--thread-id") + 1], "19:grp@thread.v2")

    def test_a_given_thread_id_is_not_overwritten_by_a_stage(self):
        did = self.ready(to="Alice Adams, Bob Brown", thread_id="19:given@thread.v2")
        with self.staging_stager("19:other@thread.v2"):
            drafts.stage([did])
        self.assertEqual(drafts.load(did)["thread_id"], "19:given@thread.v2")

    def test_a_channel_id_is_not_staged_as_a_chat(self):
        did = self.ready(to="General", thread_id="19:general-a@thread.tacv2")
        for dry in (True, False):
            with patch.object(drafts.subprocess, "run", side_effect=AssertionError("the stager ran")):
                r = drafts.stage([did], dry_run=dry)
            self.assertEqual((r["staged"], r.get("would_run", [])), ([], []))
            self.assertIn("channel, not a chat", r["failed"][0]["why"])

    def test_a_new_draft_reuses_the_id_other_drafts_to_that_chat_agree_on(self):
        a = self.ready(to="Alice Adams, Bob Brown")
        with self.staging_stager("19:grp@thread.v2"):
            drafts.stage([a])
        b = self.ready(to="alice adams, bob brown", topic="second", separate=True)
        argv = drafts.stage([b], dry_run=True)["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--thread-id") + 1], "19:grp@thread.v2")
        c = self.ready(to="Alice Adams, Bob Brown", topic="third", thread_id="19:another@thread.v2", separate=True)
        self.assertTrue(c)
        d = self.ready(to="Alice Adams, Bob Brown", topic="fourth", separate=True)
        self.assertIsNone(drafts.chat_thread_id(drafts.load(d), None), "two drafts disagree on the id: no guess")

    def test_new_fills_the_thread_id_from_one_cached_chat(self):
        import teams_cache
        names = {"19:abc@thread.v2": "Ann and Bo Chen", "19:zzz@thread.v2": "Someone Else"}
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}), \
                patch.object(teams_cache, "_leveldb", return_value=self.root), \
                patch.object(teams_cache, "load", return_value={}), \
                patch.object(teams_cache, "name_chats", return_value=names):
            r = drafts.new("Ann and Bo Chen", "t")
            self.assertEqual(r["thread_id"], "19:abc@thread.v2")
            self.assertEqual(drafts.load(r["id"])["thread_id_source"], "teams cache")
            names["19:dup@thread.v2"] = "Ann and Bo Chen"
            r2 = drafts.new("Ann and Bo Chen", "t2", separate=True)
            self.assertIsNone(r2["thread_id"])  # two chats with that name: none, stage checks the title
            r3 = drafts.new("Someone Else", "t3", new_chat=True)
            self.assertIsNone(r3["thread_id"])  # a new chat has no thread yet

    def test_write_and_cli_set_and_clear_the_thread_id(self):
        import io
        from contextlib import redirect_stdout
        did = self.ready()
        drafts.write(did, thread_id="19:x@thread.v2")
        self.assertEqual(drafts.load(did)["thread_id"], "19:x@thread.v2")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(drafts.main(["thread-id", did, "19:y@thread.v2"]), 0)
        self.assertEqual(drafts.load(did)["thread_id"], "19:y@thread.v2")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(drafts.main(["thread-id", did]), 0)
        self.assertNotIn("thread_id", drafts.load(did))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(drafts.main(["new", "--to", "Ann", "--topic", "t", "--thread-id", "19:z@thread.v2"]), 0)
        self.assertEqual([d["thread_id"] for d in drafts.all_drafts() if d["to"] == "Ann"], ["19:z@thread.v2"])

    def test_joining_with_another_thread_id_is_refused(self):
        drafts.new("Ann", "t", thread_id="19:a@thread.v2")
        with self.assertRaises(drafts.DraftsError):
            drafts.new("Ann", "t2", thread_id="19:b@thread.v2")

    def test_mcp_new_and_write_pass_the_thread_id(self):
        import mcp_server
        r = mcp_server.whosaid_draft_new(to="Ann", topic="t", thread_id="19:m@thread.v2")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["thread_id"], "19:m@thread.v2")
        r = mcp_server.whosaid_draft_write(id=r["id"], thread_id="")
        self.assertTrue(r["ok"], r)
        self.assertNotIn("thread_id", drafts.load(r["id"]))


class McpStageTest(DraftsBase):
    """whosaid_draft_stage: the MCP path runs the same gated drafts.stage, one draft, never sends."""

    def call(self, **kw):
        import asyncio
        import mcp_server
        return asyncio.run(mcp_server.whosaid_draft_stage(**kw))

    def mcp_call(self, name, args):
        """Through the server's own call_tool, the path an MCP client takes; the result serialized
        whatever its shape (SDK 1.x tuple or list, 2.x CallToolResult)."""
        import asyncio
        import mcp_server
        out = asyncio.run(mcp_server.mcp.call_tool(name, args))
        return json.dumps(out, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o))

    def test_async_tools_run_through_the_mcp_layer(self):
        """An async tool behind the workspace_source wrapper must still be awaited: it once came back
        as the text "<coroutine object whosaid_draft_stage ...>" and never ran."""
        import inspect
        import mcp_server
        self.assertTrue(inspect.iscoroutinefunction(mcp_server.whosaid_draft_stage))
        self.assertTrue(inspect.iscoroutinefunction(mcp_server.whosaid_teams_launch))
        did = self.ready()
        text = self.mcp_call("whosaid_draft_stage", {"id": did, "dry_run": True})
        self.assertNotIn("coroutine object", text)
        self.assertIn("would_run", text)
        self.assertIn(did, text)
        done = subprocess.CompletedProcess(["whosaid"], 0, '{"port": 1, "up": true, "action": "none"}\n', "")
        with patch.object(mcp_server, "_run_cli", return_value=done) as run:
            text = self.mcp_call("whosaid_teams_launch", {"check_only": True})
        self.assertNotIn("coroutine object", text)
        self.assertIn('action', text)
        self.assertIn('none', text)
        self.assertEqual(run.call_args[0][0], ["teams", "launch", "--check"])

    def test_edit_goes_through_the_same_gates(self):
        self.assertFalse(self.call(id="x", edit=True, replace=True)["ok"])
        self.assertFalse(self.call(all=True, edit=True)["ok"])
        self.assertFalse(self.call(id="x", allow_newer=True)["ok"])
        did = self.ready()
        r = self.call(id=did, edit=True, dry_run=True)
        self.assertTrue(r["ok"])
        self.assertTrue(r["edit"])
        self.assertIn("not sent", r["failed"][0]["why"])
        self.assertEqual(self.stager_calls(), [])

    def test_dry_run_changes_nothing(self):
        did = self.ready()
        r = self.call(id=did, dry_run=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["would_run"][0]["id"], did)
        self.assertEqual(self.stager_calls(), [])
        self.assertEqual(drafts.state(drafts.load(did)), "verified")

    def test_a_mention_found_by_a_shorter_name_is_a_warning(self):
        """The stager's stderr is dropped when it succeeds, so its check-this-person line must come back as a
        warning from every way in (#310); a stage with every full name found has none."""
        line = {"sent": False, "chars": 9, "mentions_by_shorter_name": ["Dee Fourth"]}
        f = self.root / "loose-stager.py"
        f.write_text(f"print({json.dumps(line)!r})\n")
        self.assertNotIn("warnings", self.call(id=self.ready()))
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": f"{sys.executable} {f}"}):
            did = self.ready(to="Second Person", topic="other")
            r = self.call(id=did)
            self.assertEqual([s["id"] for s in r["staged"]], [did])
            [w] = r["warnings"]
            self.assertIn("Dee Fourth", w)
            self.assertIn("check it is the right person", w)
            did = self.ready(to="Third Person", topic="third")
            p = subprocess.run([sys.executable, str(Path(drafts.__file__)), "stage", did],
                               capture_output=True, text=True, timeout=60, env=os.environ.copy())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"warning: {did}: Teams' @ list had nobody for the full name of Dee Fourth", p.stderr)

    def test_stages_one_verified_draft_and_refuses_a_stale_one(self):
        did = self.ready()
        r = self.call(id=did)
        self.assertTrue(r["ok"])
        self.assertEqual([s["id"] for s in r["staged"]], [did])
        self.assertEqual(drafts.state(drafts.load(did)), "staged")
        drafts.write(did, text="Hi, revised but not verified.")
        r = self.call(id=did)
        self.assertEqual(r["staged"], [])
        self.assertIn("re-verify", r["failed"][0]["why"])
        self.assertEqual(len(self.stager_calls()), 1)

    def test_all_stages_one_and_queue_stages_every_verified_draft_oldest_first(self):
        a = self.ready()
        b = self.ready(to="Second Person", topic="other")
        c = self.ready(to="Third Person", topic="third")
        r = self.call(all=True)
        self.assertEqual([s["id"] for s in r["staged"]], [a])
        self.assertIn("--queue", r["note"])
        r = self.call(all=True, queue=True)
        self.assertEqual([s["id"] for s in r["staged"]], [b, c])
        self.assertEqual([x["argv"][1] for x in self.stager_calls()], ["Test Person", "Second Person", "Third Person"])
        self.assertEqual(self.call(all=True, queue=True)["staged"], [])

    def test_bad_argument_mixes_are_refused(self):
        self.assertFalse(self.call()["ok"])
        self.assertFalse(self.call(id="x", all=True)["ok"])
        self.assertFalse(self.call(id="x", queue=True)["ok"])

    def test_unknown_id_is_an_error_not_a_crash(self):
        r = self.call(id="no-such-draft")
        self.assertFalse(r["ok"])

SAID_MEETING = "2026-03-02-1000"
SAID_TURNS = (
    "[00:01:00] Test_Person: the staging cluster still needs the two dns records before friday\n"
    "[00:01:20] Other_Voice: I can take the wildcard cert once the records exist\n"
    "[00:02:05] Test_Person: and point one in my list is that the old resolver stays up until march\n"
)


def said_claims(evidence, **extra):
    """GOOD_CLAIMS plus one confirmed said claim with the given evidence."""
    return {**GOOD_CLAIMS, "claims": GOOD_CLAIMS["claims"] + [
        {"key": "s", "text": "Test Person said staging still needs the dns records", "kind": "said",
         "verdict": "confirmed", "evidence": evidence, **extra}]}


class SaidClaimTest(DraftsBase):
    """#214: a said claim cites a real turn {meeting, t, quote} or message id, never a summary."""

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        (self.ws / SAID_MEETING).mkdir(parents=True)
        (self.ws / "whosaid.toml").write_text("[search]\nembed = false\n")
        (self.ws / SAID_MEETING / "call.speakers.txt").write_text(SAID_TURNS)
        chat = self.ws / "2026-03-03-0900"
        chat.mkdir()
        (chat / "teams.speakers.txt").write_text("[00:00:00] Test_Person: ok to ship the resolver change on monday\n")
        (chat / "teams.diarization.json").write_text(json.dumps({
            "base": "teams", "source": {"kind": "teams-chat", "chat_name": "Test Person", "day": "2026-03-03",
                                        "chat_id": "19:dm@unq.gbl.spaces"},
            "names": {}, "roles": {}, "segments": [
                {"start": 0, "end": 0, "speaker": "Test_Person", "epoch_ms": 1772528400000, "mid": "1772528400123",
                 "text": "ok to ship the resolver change on monday"}]}))
        search.build(self.ws, embed=False)
        self.did = drafts.new("Test Person", "dns records", [str(self.page)])["id"]
        drafts.write(self.did, text="Staging still needs the two DNS records, so I will add them today.")

    def claims(self, evidence, **extra):
        drafts.write(self.did, **said_claims(evidence, **extra))

    def fails(self, needle):
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(self.did, ws=self.ws)
        self.assertIn(needle, str(cm.exception))
        return str(cm.exception)

    def test_done_when_paraphrase_and_summary_fail_and_a_real_turn_passes(self):
        # the #214 acceptance case: same claim, three kinds of evidence
        self.claims("on the call Test Person said staging needs dns first")
        self.fails("said claim s: evidence must cite transcript turns")
        self.claims(["commitments.md"])
        self.fails("said claim s: cites only a summary (commitments.md)")
        self.claims([{"file": "live recap"}])
        self.fails("said claim s: cites only a summary")
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00",
                      "quote": "staging needs dns records sorted out first"}])  # paraphrase, not the words
        self.fails("quote not found in that turn")
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00",
                      "quote": "the staging cluster still need the two dns record"}])  # ASR-ish noise passes
        r = drafts.verify(self.did, ws=self.ws)
        self.assertEqual(r["confirmed"], 3)
        self.assertEqual(r["said"][0]["turns"][0]["speaker"], "Test_Person")

    def test_ref_that_does_not_resolve_fails(self):
        self.claims([{"meeting": "2026-09-09-0900", "t": "00:01:00", "quote": "the staging cluster"}])
        self.fails("unknown meeting")
        self.claims([{"meeting": SAID_MEETING, "t": "00:07:00", "quote": "the staging cluster"}])
        self.fails("no turn at 00:07:00")
        self.claims([{"meeting": SAID_MEETING, "t": "1:00", "quote": "the staging cluster still needs"}])
        self.assertEqual(drafts.verify(self.did, ws=self.ws)["said"][0]["turns"][0]["t_str"], "00:01:00")
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:20", "quote": "the staging cluster still needs"}])
        self.fails("quote not found in that turn")  # the neighbouring turn's words never count

    def test_a_quote_is_required_and_must_be_more_than_a_word(self):
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00"}])
        self.fails("needs the quoted words")
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00", "quote": "dns"}])
        self.fails("quote too short")
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00"}], quote="still needs the two dns records")
        drafts.verify(self.did, ws=self.ws)  # a claim-level quote covers its refs

    def test_speaker_on_the_ref_must_match_the_turn(self):
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00", "speaker": "Other Voice",
                      "quote": "the staging cluster still needs"}])
        self.fails("spoken by Test_Person, not Other Voice")

    def test_teams_message_ids_resolve(self):
        self.claims([{"message_id": "1772528400123", "quote": "ok to ship the resolver change"}])
        r = drafts.verify(self.did, ws=self.ws)
        self.assertEqual(r["said"][0]["turns"][0]["meeting"], "2026-03-03-0900")
        conn = search.open_index(self.ws)
        mid = conn.execute("SELECT m.message_id FROM seg_message m JOIN seg s ON s.rowid = m.rowid "
                           "WHERE s.meeting = '2026-03-03-0900'").fetchone()[0]
        conn.close()
        self.claims([{"message_id": mid, "quote": "ok to ship the resolver change"}])
        drafts.verify(self.did, ws=self.ws)
        self.claims([{"message_id": "no-such-message", "quote": "ok to ship the resolver change"}])
        self.fails("message no-such-message not found")

    def test_no_workspace_fails_and_unconfirmed_said_claims_are_not_resolved(self):
        self.claims([{"meeting": SAID_MEETING, "t": "00:01:00", "quote": "the staging cluster still needs"}])
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(self.did)
        self.assertIn("needs a workspace", str(cm.exception))
        with patch.dict(os.environ, {"WHOSAID_WORKSPACE": str(self.ws)}):
            drafts.verify(self.did)
        c = said_claims("a guess")
        c["claims"][-1]["verdict"] = "unverified"
        drafts.write(self.did, **c)
        drafts.verify(self.did)  # nothing to resolve: an unverified claim makes no statement

    def test_cli_claims_prints_the_resolved_turns(self):
        import io
        from contextlib import redirect_stdout
        f = self.root / "claims.json"
        f.write_text(json.dumps(said_claims([{"meeting": SAID_MEETING, "t": "00:02:05",
                                              "quote": "the old resolver stays up until march"}])))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(drafts.main(["claims", self.did, "--file", str(f), "--ws", str(self.ws)]), 0)
        self.assertIn(f"said s: [{SAID_MEETING} @ 00:02:05] Test_Person: and point one in my list is that the old "
                      "resolver stays up until march", out.getvalue())
        f.write_text(json.dumps(said_claims(["commitments.md"])))
        out = io.StringIO()
        with redirect_stdout(out):
            drafts.main(["claims", self.did, "--file", str(f), "--ws", str(self.ws)])
        self.assertIn("said s: cites only a summary", out.getvalue())

    def test_a_flagged_backchannel_is_nobodys_agreement(self):
        """#214 x #216: a said claim whose only cited turn is a short reply the diarizer could not
        place (attribution_uncertain in the meeting sidecar, hence in the index) fails verify, even
        though the ref carries no flag of its own; citing a certain turn as well passes."""
        bc = self.ws / "2026-03-04-1000"
        bc.mkdir()
        turns = [("00:00:10", 10, "Other_Voice", "we keep the old resolver up until march and cut over after"),
                 ("00:00:14", 14, "Test_Person", "Yeah, exactly, right.")]
        (bc / "call.speakers.txt").write_text("".join(f"[{t}] {s}: {x}\n" for t, _sec, s, x in turns))
        (bc / "call.diarization.json").write_text(json.dumps({
            "base": "call", "names": {}, "source": {"kind": "audio"},
            "segments": [{"start": sec, "end": sec + 3, "speaker": s, "text": x} for _t, sec, s, x in turns],
            "attribution_uncertain_turns": [{"t_str": "00:00:14", "speaker": "Test_Person",
                                             "text": "Yeah, exactly, right."}]}))
        search.build(self.ws, embed=False)
        backchannel = {"meeting": "2026-03-04-1000", "t": "00:00:14", "quote": "yeah exactly right"}
        self.claims([backchannel])
        self.fails("said claim s: only cites turns whose speaker is uncertain")
        certain = {"meeting": SAID_MEETING, "t": "00:02:05", "quote": "the old resolver stays up until march"}
        self.claims([backchannel, certain])
        r = drafts.verify(self.did, ws=self.ws)
        flags = {t["t_str"]: t.get("attribution_uncertain", False) for t in r["said"][0]["turns"]}
        self.assertEqual(flags, {"00:00:14": True, "00:02:05": False})
        self.claims([certain])
        drafts.verify(self.did, ws=self.ws)

RECAP = ("I heard: the old resolver stays up until march, staging needs two dns records, the wildcard cert "
         "waits for the records, and the rollout starts on monday. Does that match your understanding?")
RECAP_TID = "19:dm@unq.gbl.spaces"


class RecapTest(DraftsBase):
    """#215: a reply to the recipient's own recap answers it point by point, each with real turns."""

    def setUp(self):
        super().setUp()
        self.ws = self.root / "ws"
        self.ws.mkdir()
        (self.ws / "whosaid.toml").write_text("[search]\nembed = false\n")
        now = datetime.now()
        self.call_folder = (now - timedelta(days=3)).strftime("%Y-%m-%d-%H%M")
        self.meet(self.call_folder, [
            "[00:01:00] Test_Person: we agreed the old resolver stays up until march so nothing breaks",
            "[00:02:00] Other_Voice: staging needs two dns records before the cutover",
            "[00:03:00] Test_Person: the wildcard cert waits until the records exist",
            "[00:04:00] Other_Voice: the rollout starts on monday after the freeze"])
        self.other_folder = (now - timedelta(days=2)).strftime("%Y-%m-%d-%H%M")
        self.meet(self.other_folder, ["[00:00:30] Third_Voice: the old resolver can go away this week, march is too late"])
        self.meet((now - timedelta(days=40)).strftime("%Y-%m-%d-%H%M"),
                  ["[00:00:10] Test_Person: the old resolver stays up for now"])  # outside the window
        self.chat_folder = now.strftime("%Y-%m-%d-%H%M")
        t0 = int((now - timedelta(minutes=30)).timestamp() * 1000)
        msgs = [("Me_Self", "can you recap what we decided on the dns call?", "r1", 0),
                ("Test_Person", RECAP, "r2", 1)]
        d = self.ws / self.chat_folder
        d.mkdir()
        (d / "teams.speakers.txt").write_text("".join(f"[00:00:0{i}] {s}: {t}\n" for s, t, _m, i in msgs))
        (d / "teams.diarization.json").write_text(json.dumps({
            "base": "teams", "source": {"kind": "teams-chat", "chat_name": "Test Person",
                                        "day": now.strftime("%Y-%m-%d"), "chat_id": RECAP_TID},
            "names": {}, "roles": {"Me_Self": "self"}, "segments": [
                {"start": i, "end": i, "speaker": s, "epoch_ms": t0 + i * 60000, "mid": mid, "text": t}
                for s, t, mid, i in msgs]}))
        search.build(self.ws, embed=False)
        self.did = drafts.new("Test Person", "dns records", [str(self.page)], thread_id=RECAP_TID)["id"]
        drafts.write(self.did, text="Points 3 and 4 match, but point 1 does not: the old resolver goes away this week.")

    def meet(self, folder, lines):
        (self.ws / folder).mkdir()
        (self.ws / folder / "call.speakers.txt").write_text("\n".join(lines) + "\n")

    def claims(self, *point_claims):
        drafts.write(self.did, **{**GOOD_CLAIMS, "claims": GOOD_CLAIMS["claims"] + list(point_claims)})

    def point(self, n, stance, evidence=None, verdict="confirmed", kind="said"):
        return {"key": f"p{n}", "text": f"point {n}", "kind": kind, "point": n, "stance": stance,
                "verdict": verdict, **({"evidence": evidence} if evidence is not None else {})}

    def rest(self):
        return [self.point(2, "skip", "not addressed", kind="status"),
                self.point(3, "agree", [{"meeting": self.call_folder, "t": "00:03:00", "quote": "the wildcard cert waits"}]),
                self.point(4, "agree", [{"meeting": self.call_folder, "t": "00:04:00", "quote": "the rollout starts on monday"}])]

    def fails(self, *needles):
        with self.assertRaises(drafts.DraftsError) as cm:
            drafts.verify(self.did, ws=self.ws)
        for n in needles:
            self.assertIn(n, str(cm.exception))
        return cm.exception

    def test_done_when_disagree_on_point_1_fails_until_it_cites_a_real_turn(self):
        # no claim per point at all: every point is listed, and point 1 surfaces the turn behind it
        e = self.fails('recap point 1 "the old resolver stays up until march": no claim answers it',
                       'recap point 4 "the rollout starts on monday"',
                       f"[{self.call_folder} @ 00:01:00] Test_Person: we agreed the old resolver stays up until march")
        pts = e.detail["recap"]["points"]
        self.assertEqual(len(pts), 4)
        self.assertEqual((pts[0]["turns"][0]["meeting"], pts[0]["turns"][0]["t_str"]), (self.call_folder, "00:01:00"))
        self.assertNotIn(self.chat_folder, [t["meeting"] for p in pts for t in p["turns"]],
                         "the recap message is never the turn behind its own point")
        self.assertNotIn("00:00:10", [t["t_str"] for t in pts[0]["turns"]], "meetings older than the window are skipped")
        # disagree with a paraphrase: still fails, and still shows the supporting turn
        self.claims(self.point(1, "disagree", "I remember it differently"), *self.rest())
        self.fails("recap point 1", "disagrees without a cited turn", "said claim p1: evidence must cite transcript turns",
                   f"[{self.call_folder} @ 00:01:00] Test_Person")
        # citing the recipient's own recap message is not a turn behind the point
        self.claims(self.point(1, "disagree", [{"message_id": "r2", "quote": "the old resolver stays up until march"}]),
                    *self.rest())
        self.fails("recap point 1", "cites the recipient's own recap")
        # skipping a point the draft text answers is not a way out
        self.claims(self.point(1, "skip", "not addressed", kind="status"), *self.rest())
        self.fails("recap point 1", "skip, but the draft talks about point 1")
        # a real turn: verify passes and still reports the turn that supports the recipient
        self.claims(self.point(1, "disagree", [{"meeting": self.other_folder, "t": "00:00:30",
                                                "quote": "the old resolver can go away this week"}]), *self.rest())
        r = drafts.verify(self.did, ws=self.ws)
        p1 = r["recap"]["points"][0]
        self.assertEqual((p1["stance"], p1["claims"]), ("disagree", ["p1"]))
        self.assertEqual(p1["turns"][0]["t_str"], "00:01:00")
        self.assertEqual(p1["turns"][0]["meeting"], self.call_folder)

    def test_the_supporting_turn_survives_many_matches_outside_the_window(self):
        old = datetime.now() - timedelta(days=60)
        for i in range(70):  # older and unattended meetings full of the point's words
            self.meet((old - timedelta(hours=i)).strftime("%Y-%m-%d-%H%M"),
                      [f"[00:00:{i % 60:02d}] {'Test_Person' if i % 2 else 'Fourth_Voice'}: the old resolver stays "
                       "up until march, the old resolver stays up until march"])
        search.build(self.ws, embed=False)
        e = self.fails("recap point 1")
        t = e.detail["recap"]["points"][0]["turns"][0]
        self.assertEqual((t["meeting"], t["t_str"]), (self.call_folder, "00:01:00"))

    def test_mentions_point(self):
        d = "Points 3 and 4 match, but point 1 does not: the old resolver goes away this week."
        self.assertEqual([n for n in range(1, 5) if drafts._mentions_point(d, n, "x y")], [1, 3, 4])
        self.assertTrue(drafts._mentions_point("On the first point, no.", 1, "x y"))
        self.assertTrue(drafts._mentions_point("The wildcard cert can go first.", 3, "the wildcard cert waits for the records"))

    def test_an_agreement_must_be_a_said_claim_and_stance_must_be_known(self):
        self.claims(self.point(1, "agree", "matches", kind="status"), *self.rest())
        self.fails("recap point 1", "agree needs a said claim")
        self.claims(self.point(1, "maybe", [{"meeting": self.call_folder, "t": "00:01:00",
                                             "quote": "the old resolver stays up"}]), *self.rest())
        self.fails("recap point 1", "stance must be agree, disagree or skip")

    def test_no_recap_no_thread_or_no_workspace_is_a_no_op(self):
        drafts.write(self.did, **GOOD_CLAIMS)
        self.assertIsNone(drafts.verify(self.did)["recap"])  # no workspace
        other = drafts.new("Second Person", "dns records", [str(self.page)])["id"]
        drafts.write(other, text="Points 3 and 4 match.", **GOOD_CLAIMS)
        self.assertIsNone(drafts.verify(other, ws=self.ws)["recap"])  # no thread id, no chat
        sc = self.ws / self.chat_folder / "teams.diarization.json"
        data = json.loads(sc.read_text())
        data["segments"][1]["text"] = "the old resolver stays up until march"
        sc.write_text(json.dumps(data))
        drafts.write(self.did, text="Points 3 and 4 match, but point 1 does not.")
        self.assertIsNone(drafts.verify(self.did, ws=self.ws)["recap"])  # their message is not a recap

    def test_an_older_recap_answered_already_is_not_checked_again(self):
        sc = self.ws / self.chat_folder / "teams.diarization.json"
        data = json.loads(sc.read_text())
        data["segments"].append({"start": 2, "end": 2, "speaker": "Me_Self", "mid": "r3", "text": "yes it all matches",
                                 "epoch_ms": data["segments"][1]["epoch_ms"] + 60000})
        sc.write_text(json.dumps(data))
        drafts.write(self.did, **GOOD_CLAIMS)
        self.assertIsNone(drafts.verify(self.did, ws=self.ws)["recap"])

    def test_points_split_from_lists_and_numbers(self):
        self.assertEqual(drafts.recap_points(RECAP), ["the old resolver stays up until march",
                                                      "staging needs two dns records",
                                                      "the wildcard cert waits for the records",
                                                      "the rollout starts on monday"])
        self.assertEqual(drafts.recap_points("To recap:\n- one thing here\n- second thing there\nDid I get that right?"),
                         ["one thing here", "second thing there"])
        self.assertEqual(drafts.recap_points("My understanding is 1) alpha goes first 2) beta waits; does that match?"),
                         ["alpha goes first", "beta waits"])

    def test_cli_verify_prints_the_turns(self):
        import io
        from contextlib import redirect_stderr
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(drafts.main(["verify", self.did, "--ws", str(self.ws)]), 1)
        self.assertIn(f"[{self.call_folder} @ 00:01:00] Test_Person", err.getvalue())

    def test_mcp_verify_returns_the_point_turns_on_failure(self):
        import asyncio
        import inspect
        try:
            import mcp_server
        except ModuleNotFoundError as e:
            self.skipTest(f"needs the mcp SDK: {e}")
        out = mcp_server.whosaid_draft_verify(id=self.did, workspace=str(self.ws))
        out = asyncio.run(out) if inspect.isawaitable(out) else out
        self.assertFalse(out["ok"])
        self.assertEqual(out["recap"]["points"][0]["turns"][0]["t_str"], "00:01:00")
        self.assertIn("no claim answers it", out["error"])


class SweepTest(DraftsBase):
    """drafts sweep (#246): orphaned owners, fact-stale PR/ticket claims, age-out, rivals and the merge hint.
    Read-only throughout; synthetic drafts, a fake session registry and a fake PR-state function."""

    REPO = "example-org/widget"

    def pr_state(self, states):
        calls = []

        def f(repo, n):
            calls.append((repo, n))
            return states[(repo, n)]
        f.calls = calls
        return f

    def gone_owner(self, did, pid=999_999_9):
        m = drafts.load(did)
        m["owner"] = {**m["owner"], "sessionId": "sess-dead", "name": "old-lane", "pid": pid}
        drafts.save(m)

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in (self.root / "drafts").rglob("*") if p.is_file()}

    def test_orphaned_when_the_owner_pid_is_gone(self):
        did = self.ready()
        self.assertIsNone(drafts.sweep(offline=True)["drafts"][0]["orphaned"])
        self.gone_owner(did)
        o = drafts.sweep(offline=True)["drafts"][0]["orphaned"]
        self.assertIn("not running", o["why"])
        self.assertIn("old-lane", o["owner_line"])

    def test_orphaned_when_the_pid_now_belongs_to_another_session(self):
        did = self.ready()
        m = drafts.load(did)
        m["owner"]["sessionId"] = "sess-older"  # same live pid (this test process), another session
        drafts.save(m)
        o = drafts.sweep(offline=True)["drafts"][0]["orphaned"]
        self.assertIn("now belongs to session sess-111", o["why"])

    def test_orphaned_when_the_pid_was_reused_after_the_owner_was_stamped(self):
        did = self.ready()
        m = drafts.load(did)
        m["owner"]["sessionId"] = "sess-elsewhere"
        drafts.save(m)
        (self.root / "sessions" / "1.json").unlink()
        later = datetime.now().astimezone() + timedelta(hours=1)
        with patch.object(drafts, "_proc_started", return_value=later):
            self.assertIn("reused", drafts.sweep(offline=True)["drafts"][0]["orphaned"]["why"])
        with patch.object(drafts, "_proc_started", return_value=later - timedelta(days=2)):
            self.assertIsNone(drafts.sweep(offline=True)["drafts"][0]["orphaned"])

    def test_fact_stale_once_a_pr_merged_and_dropped_claims_are_skipped(self):
        did = self.ready()
        url = f"https://github.com/{self.REPO}/pull"
        drafts.write(did, text=f"[#12]({url}/12) has two approvals, so once it lands we can close the ticket "
                               f"since [#11]({url}/11) is already on main\n")
        c = drafts.claims_of(drafts.load(did))
        c["claims"] += [{"key": "pr12", "text": "#12 is open with 2 approvals", "kind": "status",
                         "verdict": "confirmed", "evidence": "gh pr view 12"},
                        {"key": "old", "text": "#13 is still open", "kind": "status", "verdict": "confirmed",
                         "evidence": "x", "dropped": True}]
        drafts.write(did, claims=c["claims"], stakeholders=c["stakeholders"])
        f = self.pr_state({(self.REPO, 12): {"state": "MERGED", "at": "2026-01-03T00:00:00Z"},
                           (self.REPO, 11): {"state": "MERGED", "at": "2026-01-01T00:00:00Z"}})
        r = drafts.sweep(pr_state=f)["drafts"][0]
        stale = {(x["where"], x["ref"]) for x in r["fact_stale"]}
        self.assertEqual(stale, {("text", f"{self.REPO}#12"), ("claim pr12", f"{self.REPO}#12")})
        self.assertIn(("text", f"{self.REPO}#11"), {(x["where"], x["ref"]) for x in r["fresh_facts"]})
        self.assertNotIn(13, [n for _, n in f.calls])  # the dropped claim is never looked up
        self.assertEqual(len(f.calls), 2, "one lookup per ref (cached)")
        self.assertIn("fact_stale", r["flags"])

    def test_still_open_pr_is_fresh_and_a_failed_lookup_is_unchecked(self):
        did = self.ready()
        drafts.write(did, text=f"once https://github.com/{self.REPO}/pull/5 lands I'll close it\n")
        fresh = drafts.sweep(pr_state=self.pr_state({(self.REPO, 5): {"state": "OPEN"}}))["drafts"][0]
        self.assertEqual(fresh["fact_stale"], [])

        def boom(repo, n):
            raise drafts.DraftsError("no network")
        r = drafts.sweep(pr_state=boom)["drafts"][0]
        self.assertEqual(r["fact_stale"], [])
        self.assertIn("no network", r["unchecked_facts"][0]["why"])
        self.assertEqual(drafts.sweep(offline=True)["drafts"][0]["unchecked_facts"], [{"why": "offline"}])

    def test_bare_pr_needs_a_repo_and_tickets_need_a_resolver(self):
        did = self.ready()
        drafts.write(did, text="once #7 lands, TKT-4242 can go to done\n")
        r = drafts.sweep(pr_state=self.pr_state({}))["drafts"][0]
        whys = {x["ref"]: x["why"] for x in r["unchecked_facts"]}
        self.assertIn("default_repo", whys["#7"])
        self.assertIn("ticket_state_cmd", whys["TKT-4242"])
        ws = self.root / "ws"
        ws.mkdir()
        resolver = self.root / "ticket.py"
        resolver.write_text("import sys; print('Done' if sys.argv[1] == 'TKT-4242' else 'Active')\n")
        (ws / "whosaid.toml").write_text(f'[drafts]\ndefault_repo = "{self.REPO}"\n'
                                         f'ticket_state_cmd = "{sys.executable} {resolver} {{id}}"\n')
        r = drafts.sweep(ws=ws, pr_state=self.pr_state({(self.REPO, 7): {"state": "CLOSED"}}))["drafts"][0]
        self.assertEqual({x["ref"] for x in r["fact_stale"]}, {f"{self.REPO}#7", "TKT-4242"})

    def test_aged_out_after_the_ttl_and_the_ttl_is_configurable(self):
        self.ready()
        later = time.time() * 1000 + 8 * 86_400_000
        self.assertIsNotNone(drafts.sweep(offline=True, now_ms=later)["drafts"][0]["aged_out"])
        self.assertIsNone(drafts.sweep(offline=True)["drafts"][0]["aged_out"])
        ws = self.root / "ws"
        ws.mkdir()
        (ws / "whosaid.toml").write_text("[drafts]\nopen_ttl_days = 10\n")
        self.assertIsNone(drafts.sweep(ws=ws, offline=True, now_ms=later)["drafts"][0]["aged_out"])

    def test_rivals_say_why_join_did_not_happen_and_give_the_merge_call(self):
        a = self.ready()
        b = drafts.new("Test Person", "second", separate=True)["id"]
        self.assertEqual(drafts.load(b)["history"][0]["join_skipped"], "separate")
        r = drafts.sweep(offline=True)
        g = r["rival_groups"][0]
        self.assertEqual((g["into"], g["from"]), (b, [a]))
        self.assertEqual(g["merge"], {"tool": "whosaid_draft_merge", "arguments": {"into": b, "from": [a]}})
        self.assertIn("--new", g["why_not_joined"][b])
        self.assertEqual(r["counts"]["rivals"], 2)

    def test_why_not_joined_is_inferred_for_drafts_made_before_it_was_recorded(self):
        a = self.ready()
        drafts.new("Test Person", "joins first")  # joins a: a "joined" event by this session
        b = drafts.new("Test Person", "then separate", separate=True)["id"]
        m = drafts.load(b)
        m["history"][0].pop("join_skipped")
        drafts.save(m)
        why = drafts.rival_groups()[0]["why_not_joined"][b]
        self.assertIn(f"joined {a}", why)
        self.assertIn("separate", why)

    def test_stage_refusal_offers_the_mcp_merge_and_says_why(self):
        a = self.ready()
        b = drafts.new("Test Person", "second", separate=True)["id"]
        drafts.write(b, text="Can you add the records?", **GOOD_CLAIMS)
        drafts.write(b, pages=[str(self.page)])
        drafts.verify(b)
        f = drafts.stage([b])["failed"][0]
        self.assertIn("whosaid_draft_merge", f["why"])
        self.assertIn("--new", f["why"])
        self.assertEqual(f["merge"], {"tool": "whosaid_draft_merge", "arguments": {"into": b, "from": [a]}})
        self.assertEqual(self.stager_calls(), [])

    def test_sweep_is_read_only_and_filters(self):
        a = self.ready()
        self.gone_owner(a)
        other = self.ready(to="Someone Else", topic="solo")
        before = self.snapshot()
        r = drafts.sweep(to="test person", offline=True)
        self.assertEqual([d["id"] for d in r["drafts"]], [a])
        self.assertEqual([d["id"] for d in drafts.sweep([other], offline=True)["drafts"]], [other])
        with self.assertRaises(drafts.DraftsError):
            drafts.sweep(["nope"], offline=True)
        self.assertEqual(self.snapshot(), before, "sweep never writes (no adopt, no save)")
        self.assertEqual(drafts.load(a)["owner"]["sessionId"], "sess-dead")

    def test_cli_sweep_prints_flags_and_json(self):
        import io
        from contextlib import redirect_stdout
        a = self.ready()
        self.gone_owner(a)
        drafts.new("Test Person", "second", separate=True)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(drafts.main(["sweep", "--offline"]), 0)
        self.assertIn("orphaned: owner pid", out.getvalue())
        self.assertIn("whosaid_draft_merge", out.getvalue())
        self.assertIn("read-only, nothing changed", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            drafts.main(["sweep", "--offline", "--json"])
        self.assertTrue(json.loads(out.getvalue())["read_only"])

    def test_mcp_sweep_tool(self):
        try:
            import asyncio
            import inspect
            import mcp_server
        except ModuleNotFoundError as e:
            self.skipTest(f"needs the mcp SDK: {e}")
        a = self.ready()
        self.gone_owner(a)
        out = mcp_server.whosaid_draft_sweep(offline=True)
        out = asyncio.run(out) if inspect.isawaitable(out) else out
        self.assertTrue(out["ok"])
        self.assertEqual(out["counts"]["orphaned"], 1)


class AtMentionsTest(DraftsBase):
    """An @Name typed in the text must be a real mention: verify adds what it can resolve (a chat member,
    or a known person by full name) to mentions[], fails on the rest; lint reports both; stage rechecks."""

    def draft(self, to: str, text: str, mentions=None) -> str:
        self.n = getattr(self, "n", 0) + 1
        did = drafts.new(to, f"widget flags {self.n}", mentions=mentions, separate=True)["id"]
        drafts.write(did, text=text, **GOOD_CLAIMS)
        return did

    def test_one_on_one_full_name_is_added(self):
        did = self.draft("Quill Example", "@Quill Example can you flip the widget flag today?")
        r = drafts.verify(did)
        self.assertEqual(drafts.load(did)["mentions"], ["Quill Example"])
        self.assertEqual(r["mentions_added"], ["Quill Example"])
        self.assertEqual(drafts.state(drafts.load(did)), "verified")

    def test_group_chat_first_name_is_added_as_full_name(self):
        did = self.draft("Quill Example, Wren Sample, Ivo Tester", "@Wren can you flip the widget flag today?")
        drafts.verify(did)
        self.assertEqual(drafts.load(did)["mentions"], ["Wren Sample"])
        drafts.stage([did])
        argv = self.stager_calls()[-1]["argv"]
        self.assertEqual(argv[argv.index("--mention") + 1], "Wren Sample")

    def test_group_chat_ambiguous_first_name_fails(self):
        did = self.draft("Wren Sample, Wren Other, Ivo Tester", "@Wren can you flip the widget flag today?")
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(did)
        msg = str(e.exception)
        self.assertIn("@Wren", msg)
        self.assertIn("Wren Sample", msg)
        self.assertIn("Wren Other", msg)
        self.assertEqual(drafts.load(did)["mentions"], [])

    def test_unknown_name_fails_verify_with_the_fix(self):
        did = self.draft("Quill Example, Wren Sample", "@Zed Nobody can you flip the widget flag today?")
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(did)
        msg = str(e.exception)
        self.assertIn("@Zed Nobody", msg)
        self.assertIn(f"whosaid drafts mentions {did}", msg)
        self.assertNotEqual(drafts.state(drafts.load(did)), "verified")

    def test_known_person_outside_the_chat_by_full_name(self):
        did = self.draft("Quill Example", "@Ivo Tester can you check the widget flag too?")
        with patch("drafts._known_people", return_value=["Ivo Tester", "Wren Sample"]):
            drafts.verify(did)
        self.assertEqual(drafts.load(did)["mentions"], ["Ivo Tester"])
        did2 = self.draft("Quill Example", "@Ivo can you check the widget flag too?")
        with patch("drafts._known_people", return_value=["Ivo Tester"]), self.assertRaises(drafts.DraftsError):
            drafts.verify(did2)  # a first name alone resolves only among the chat's members

    def test_listed_mention_and_non_mentions_are_left_alone(self):
        did = self.draft("Quill Example", "@Quill can you flip it? mail ops@Example.com, `@Zed Nobody` stays\n"
                         "```\n@Zed Nobody in a block\n```\nsee https://example.com/@Zed", mentions=["Quill Example"])
        r = drafts.verify(did)
        self.assertEqual(drafts.load(did)["mentions"], ["Quill Example"])
        self.assertEqual(r["mentions_added"], [])

    def test_lint_reports_without_writing(self):
        good = self.draft("Quill Example, Wren Sample", "@Wren can you flip the widget flag?")
        bad = self.draft("Quill Example, Wren Sample", "@Zed Nobody can you flip the widget flag?")
        before = {d: (drafts.ddir(d) / "draft.json").read_bytes() for d in (good, bad)}
        r = drafts.lint(all_open=True)
        rows = {d["id"]: d for d in r["drafts"]}
        self.assertEqual(rows[good]["mentions_would_add"], ["Wren Sample"])
        self.assertFalse(rows[good]["would_fail"])
        self.assertTrue(rows[bad]["would_fail"])
        self.assertTrue(any("@Zed Nobody" in e for e in rows[bad]["errors"]), rows[bad])
        self.assertEqual(before, {d: (drafts.ddir(d) / "draft.json").read_bytes() for d in (good, bad)})

    def test_stage_refuses_a_draft_verified_without_its_mention(self):
        """A draft stamped before this check (mentions=[] with @Name in the text) never reaches the stager."""
        did = self.draft("Quill Example, Wren Sample", "@Wren can you flip the widget flag today?")
        with patch("drafts.mention_check", return_value={"add": [], "errors": [], "uncovered": []}):
            drafts.verify(did)
        self.assertEqual(drafts.load(did)["mentions"], [])
        r = drafts.stage([did])
        self.assertEqual(r["staged"], [])
        self.assertIn("@Wren", r["failed"][0]["why"])
        self.assertIn("re-verify", r["failed"][0]["why"])
        self.assertEqual(self.stager_calls(), [])

    def test_roster_member_from_the_teams_cache(self):
        did = self.draft("Widget Team", "@Ivo can you flip the widget flag today?")
        with patch("drafts._chat_members", return_value=["Ivo Tester", "Quill Example"]):
            drafts.verify(did)
        self.assertEqual(drafts.load(did)["mentions"], ["Ivo Tester"])



class GarbledMentionTest(DraftsBase):
    """Mentions are typed first and only removed @tokens leave the text: a listed name that also stands as
    plain text would post twice, and an @Name after other words would be cut out of its sentence. Both are
    refused, on the gate, verify and lint, and on the outbox's stage-file path. The text is never changed."""

    NAMES = ["Wren Sample"]
    DOUBLED = ["Wren Sample, can you flip the flag?", "the notes Wren Sample wrote are in",
               "wren sample, please look", "@wren sample can you look?", "**Wren Sample** please look",
               "- for Wren Sample: the flag\n- done", "Wren Sample's flag is on"]
    MOVED = ["the notes @Wren Sample wrote are in", "the flag is on @Wren Sample", "hey @Wren can you look?",
             "@Wren Sample hi, the note @Wren wrote is in", "today:\n- @Wren Sample flips the flag",
             "- @Wren Sample: flip the flag", "the flag is on.\n\n@Wren Sample can you check?",
             "cc:@Wren Sample please look", "done.@Wren Sample can you check?",
             "see [@Wren Sample](https://example.com/n)", "run `curl https://example.com/a`, @Wren Sample, then `make`"]
    FINE = ["@Wren Sample can you flip the flag?", "@Wren can you flip the flag?",
            "\n@Wren Sample, can you flip the flag?", "@Wren Sample today:\n- flip the flag\n- tell me",
            "@Wren Sample the notes Wren Sample wrote are in", "@Wren Sample run `Wren Sample` now",
            "run `@Wren Sample` now", "```\nWren Sample @Wren Sample\n```\nthe flag is on",
            "see [Wren Sample notes](https://example.com/n)", "see https://example.com/@Wren",
            "Wren Other can flip it", "ask Wren Sample Junior to flip it", "ask Old Wren Sample to flip it",
            "Wren Samples are in", "the flag is on", "@Wren Sample open `https://example.com/a` and type `@Wren Sample`"]
    TWO = ["Quill Example", "Wren Sample"]
    TWO_FINE = ["@Quill Example @Wren Sample can you look?", "@Quill, @Wren can you look?"]
    TWO_MOVED = "@Quill Example and @Wren Sample can you look?"

    def stage_record(self, md, names=None, name="s", **extra):
        body, sf = self.root / f"{name}.md", self.root / f"{name}.json"
        body.write_text(md)
        rec = {"id": "x1", "destination": "Wren Sample", "threadId": "19:grp@thread.v2", "body_file": str(body),
               "mentions": list(self.NAMES if names is None else names), **extra}
        if rec["threadId"] is None:
            del rec["threadId"]
        sf.write_text(json.dumps(rec))
        return sf

    def kit(self, md, names=None, **extra):
        return drafts.stage_file(self.stage_record(md, names), dry_run=True, **extra)

    def draft(self, text, names=None):
        self.n = getattr(self, "n", 0) + 1
        did = drafts.new("Wren Sample, Quill Example", f"flags {self.n}", separate=True,
                         mentions=list(self.NAMES if names is None else names))["id"]
        drafts.write(did, text=text, **GOOD_CLAIMS)
        return did

    def check_refused(self, md, say, names=None):
        r = self.kit(md, names)
        self.assertEqual((r["exit"], r["staged"]), (2, False), (md, r))
        self.assertIn(say, r["error"], md)
        did = self.draft(md, names)
        errs = [e for e in drafts.gate(drafts.load(did)) if say in e]
        self.assertTrue(errs, md)
        row = drafts.lint(did)["drafts"][0]
        self.assertTrue(row["would_fail"] and any(say in e for e in row["errors"]), (md, row))
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.verify(did)
        self.assertIn(say, str(e.exception), md)
        self.assertEqual((drafts.ddir(did) / "draft.md").read_text(), md, "the text is never changed")

    def check_passes(self, md, names=None):
        r = self.kit(md, names)
        self.assertEqual(r["exit"], 0, (md, r))
        did = self.draft(md, names)
        drafts.verify(did)
        self.assertEqual(drafts.state(drafts.load(did)), "verified", md)

    def test_plain_listed_name_is_refused(self):
        for md in self.DOUBLED:
            with self.subTest(md=md):
                self.check_refused(md, "say the name twice")

    def test_at_name_after_other_words_is_refused(self):
        for md in self.MOVED:
            with self.subTest(md=md):
                self.check_refused(md, "cut out of")
        self.check_refused(self.TWO_MOVED, "cut out of", self.TWO)

    def test_drafts_that_post_as_written_pass(self):
        for md in self.FINE:
            with self.subTest(md=md):
                self.check_passes(md)
        for md in self.TWO_FINE:
            with self.subTest(md=md):
                self.check_passes(md, self.TWO)
        self.check_passes("Wren Sample wrote it", [])

    def test_a_name_that_starts_in_lower_case(self):
        for name in ("jan de sample", "van der Sample, Jan"):
            with self.subTest(name):
                self.check_passes(f"@{name} can you look? {name} wrote it", [name])
                self.check_refused(f"{name} can you look?", "say the name twice", [name])
        self.check_passes("@jan can you look? jan de sample wrote it", ["jan de sample"])
        # a token is one listed name's: a shared first name, or a longer listed name, stands for no shorter one
        self.check_refused("@jan can you look? jan de sample wrote it", "say the name twice",
                           ["jan de sample", "jan example"])
        self.check_refused("@jan de sample can you look? jan de wrote it", "say the name twice",
                           ["jan de sample", "jan de"])

    def test_name_verify_would_add_is_judged_by_lint(self):
        did = self.draft("the notes @Wren wrote are in", [])
        row = drafts.lint(did)["drafts"][0]
        self.assertTrue(any("cut out of" in e for e in row["errors"]), row)

    def test_stage_refuses_a_draft_verified_before_this_check(self):
        for md, say in (("Wren Sample, can you look?", "say the name twice"),
                        ("the flag is on @Wren Sample", "cut out of")):
            with self.subTest(md=md):
                did = self.draft(md)
                with patch("drafts.mention_check", return_value={"add": [], "errors": [], "uncovered": []}):
                    drafts.verify(did)
                r = drafts.stage([did])
                self.assertEqual(r["staged"], [])
                self.assertIn(say, r["failed"][0]["why"])
                self.assertEqual(self.stager_calls(), [])

    def test_channel_draft(self):
        for md, ok in (("@Wren Sample the flag is on", True), ("Wren Sample, the flag is on", False)):
            sf = self.stage_record(md, threadId=None, channelTarget={
                "kind": "channel-post", "team": "Widget Team", "channel": "Flags", "channelId": "19:chan@thread.tacv2"},
                destination=teams_channel_target.destination(
                {"team": "Widget Team", "channel": "Flags"}))
            if ok:
                self.assertEqual(drafts.read_stage_file(sf)["mentions"], self.NAMES)
            else:
                with self.assertRaisesRegex(drafts.DraftsError, "say the name twice"):
                    drafts.read_stage_file(sf)

    def test_a_doubled_box_staged_before_can_be_replaced(self):
        old = self.stage_record("Wren Sample, can you look?", name="old")
        rec = json.loads(old.read_text())
        rec["bodyHash"] = hashlib.sha256(Path(rec["body_file"]).read_bytes()).hexdigest()
        old.write_text(json.dumps(rec))
        r = self.kit("@Wren Sample can you look?", replace_if_box=old)
        self.assertEqual(r["exit"], 0, r)
        self.assertIn("--replace-if-box-md", r["would_run"])


class RecipientsTest(DraftsBase):
    """#259: write changes a draft's recipients (to, new_chat) in place; the draft is unverified until verified again."""

    def test_to_change_makes_a_verified_draft_stale_until_verified(self):
        did = self.ready(to="Alice Adams")
        self.assertEqual(drafts.state(drafts.load(did)), "verified")
        r = drafts.write(did, to="Alice Adams, Bob Brown")
        m = drafts.load(did)
        self.assertEqual(m["to"], "Alice Adams, Bob Brown")
        self.assertEqual(r["state"], "stale, edited after verify")
        ev = [h for h in m["history"] if h["event"] == "recipients"]
        self.assertEqual(ev[-1]["from"], {"to": "Alice Adams", "new_chat": False})
        self.assertEqual(drafts.verify(did)["state"], "verified")
        self.assertEqual(drafts.state(drafts.load(did)), "verified")

    def test_staged_draft_must_be_unstaged_before_a_recipient_change(self):
        did = self.ready(to="Alice Adams")
        drafts.stage([did])
        self.assertEqual(drafts.load(did)["status"], "staged")
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.write(did, to="Bob Brown")
        self.assertIn("unstage", str(e.exception))
        self.assertEqual(drafts.load(did)["to"], "Alice Adams")
        drafts.unstage(did)
        drafts.write(did, to="Bob Brown")
        drafts.verify(did)
        argv = drafts.stage([did], dry_run=True)["would_run"][0]["argv"]
        self.assertEqual(argv[argv.index("--chat") + 1], "Bob Brown")
        self.assertNotIn("--replace", argv, "a fresh stage into the new chat, not a replace")

    def test_cache_finds_the_new_chats_thread_id(self):
        did = self.ready(to="Alice Adams")
        import teams_cache
        names = {"19:ab@thread.v2": "Alice Adams and Bob Brown", "19:a@thread.v2": "Alice Adams"}
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CACHE": ""}), \
                patch.object(teams_cache, "_leveldb", return_value=self.root), \
                patch.object(teams_cache, "load", return_value={}), \
                patch.object(teams_cache, "name_chats", return_value=names):
            drafts.write(did, to="Alice Adams and Bob Brown")
        m = drafts.load(did)
        self.assertEqual((m.get("thread_id"), m.get("thread_id_source")), ("19:ab@thread.v2", "teams cache"))

    def test_new_chat_change_makes_it_stale_and_changing_back_restores(self):
        did = self.ready(to="Alice Adams")
        drafts.write(did, new_chat=True)
        m = drafts.load(did)
        self.assertTrue(m["new_chat"])
        self.assertEqual(drafts.state(m), "stale, edited after verify")
        drafts.write(did, new_chat=False)
        self.assertEqual(drafts.state(drafts.load(did)), "verified", "the verified recipients again")

    def test_same_recipients_change_nothing(self):
        did = self.ready(to="Alice Adams")
        before = drafts.content_hash(drafts.load(did))
        drafts.write(did, to="  Alice Adams ", new_chat=False)
        m = drafts.load(did)
        self.assertEqual(drafts.content_hash(m), before)
        self.assertNotIn("recipients", [h["event"] for h in m["history"]])

    def test_old_chats_thread_id_is_dropped_unless_a_new_one_is_passed(self):
        did = self.ready(to="Alice Adams", thread_id="19:old@thread.v2")
        drafts.write(did, to="Alice Adams, Bob Brown")
        self.assertNotIn("thread_id", drafts.load(did))
        drafts.write(did, to="Alice Adams, Bob Brown, Cy Cole", thread_id="19:new@thread.v2")
        m = drafts.load(did)
        self.assertEqual((m["thread_id"], m["thread_id_source"]), ("19:new@thread.v2", "given"))

    def test_new_chat_drops_the_thread_id(self):
        did = self.ready(to="Alice Adams", thread_id="19:old@thread.v2")
        drafts.write(did, new_chat=True)
        self.assertNotIn("thread_id", drafts.load(did))

    def test_refused_when_another_open_draft_goes_to_the_new_recipients(self):
        a = self.ready(to="Alice Adams")
        drafts.new("Bob Brown", "other ask")
        with self.assertRaises(drafts.DraftsError) as e:
            drafts.write(a, to="Bob Brown")
        self.assertIn("merge", str(e.exception))
        self.assertEqual(drafts.load(a)["to"], "Alice Adams")

    def test_empty_to_and_group_name_rules(self):
        a = self.ready(to="Alice Adams, Bob Brown", group_name="Launch crew")
        with self.assertRaises(drafts.DraftsError):
            drafts.write(a, to="  ")
        with self.assertRaises(drafts.DraftsError):
            drafts.write(a, to="Alice Adams")  # a named new group needs two or more people
        self.assertEqual(drafts.load(a)["to"], "Alice Adams, Bob Brown")

    def test_sent_draft_refuses_a_recipient_change(self):
        did = self.ready(to="Alice Adams")
        m = drafts.load(did)
        m["status"] = "sent"
        drafts.save(m)
        with self.assertRaises(drafts.DraftsError):
            drafts.write(did, to="Bob Brown")

    def test_unchanged_draft_hash_is_unchanged(self):
        did = self.ready(to="Alice Adams")
        m = drafts.load(did)
        self.assertNotIn("recipients_original", m)
        h = hashlib.sha256()
        d = drafts.ddir(did)
        for f in [str(d / "draft.md"), str(d / "claims.json"), *m.get("pages", [])]:
            h.update(f.encode() + b"\0" + Path(f).read_bytes() + b"\0")
        self.assertEqual(drafts.content_hash(m), h.hexdigest()[:16])

    def test_cli_recipients(self):
        did = self.ready(to="Alice Adams")
        self.assertEqual(drafts.main(["recipients", did, "--to", "Alice Adams, Bob Brown", "--new-chat"]), 0)
        m = drafts.load(did)
        self.assertEqual((m["to"], m["new_chat"]), ("Alice Adams, Bob Brown", True))
        self.assertEqual(drafts.main(["recipients", did, "--no-new-chat"]), 0)
        self.assertFalse(drafts.load(did)["new_chat"])

    def test_mcp_write_takes_to_and_new_chat(self):
        did = self.ready(to="Alice Adams")
        import mcp_server
        r = mcp_server.whosaid_draft_write(id=did, to="Alice Adams, Bob Brown", new_chat=True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["state"], "stale, edited after verify")
        self.assertIn("to = the recipients", mcp_server._DESC_DRAFT_WRITE)


class AlwaysMergeTest(DraftsBase):
    """#246: new joins the open draft to the same person; #279: separate/--new always makes a second one."""
    ALWAYS_MERGE = None

    def _ws(self, body):
        ws = self.root / "ws"
        ws.mkdir(exist_ok=True)
        (ws / "whosaid.toml").write_text(body)
        return ws

    def test_new_flag_always_makes_a_separate_draft(self):
        # Q907: separate/--new makes its own draft even with always_merge on (the default); the open one is untouched
        a = drafts.new("Test Person", "first ask")["id"]
        before = drafts.load(a)
        r = drafts.new("Test Person", "second ask", separate=True)
        self.assertFalse(r["joined"])
        self.assertNotEqual(r["id"], a)
        self.assertNotIn("separate_ignored", r)
        self.assertIn(a, r["note"])  # says which open draft it did not join
        after = drafts.load(a)
        self.assertEqual(after.get("contributors"), before.get("contributors"))
        self.assertFalse([e for e in after["history"] if e["event"] == "joined"])
        self.assertEqual(len([d for d in drafts.all_drafts() if d["status"] in drafts.OPEN]), 2)
        self.assertTrue(drafts.always_merge(None))

    def test_new_flag_makes_a_separate_draft_with_always_merge_false_too(self):
        ws = self._ws("[drafts]\nalways_merge = false\n")
        a = drafts.new("Test Person", "first ask")["id"]
        r = drafts.new("Test Person", "second ask", separate=True, ws=ws)
        self.assertFalse(r["joined"])
        self.assertNotEqual(r["id"], a)
        self.assertFalse(drafts.always_merge(ws))

    def test_plain_new_still_joins_the_open_draft(self):
        # control: without --new the open draft to the same person is joined, as before
        a = drafts.new("Test Person", "first ask")["id"]
        r = drafts.new("Test Person", "second ask")
        self.assertTrue(r["joined"])
        self.assertEqual(r["id"], a)
        self.assertEqual(len([d for d in drafts.all_drafts() if d["status"] in drafts.OPEN]), 1)

    def test_a_sent_draft_is_never_joined(self):
        # Q907: a draft marked sent is closed; neither new nor new --new builds on it
        for to, separate in (("Test Person", False), ("Other Person", True)):
            a = drafts.new(to, "first ask")["id"]
            m = drafts.load(a)
            drafts._mark_sent(m, None, "by hand")
            drafts.save(m)
            r = drafts.new(to, "next ask", separate=separate)
            self.assertFalse(r["joined"], separate)
            self.assertNotEqual(r["id"], a)
            after = drafts.load(a)
            self.assertEqual(after["status"], "sent")
            self.assertFalse([e for e in after["history"] if e["event"] == "joined"])

    def test_supersedes_still_makes_a_second_draft(self):
        a = drafts.new("Test Person", "first ask")["id"]
        r = drafts.new("Test Person", "replacement", supersedes=a, separate=True)
        self.assertFalse(r["joined"])

    def test_merged_draft_skips_the_word_limit_warning_only(self):
        a = drafts.new("Test Person", "first ask")["id"]
        long = " ".join(["word"] * 60) + ", want me to do it?"
        m = drafts.load(a)
        (drafts.ddir(a) / "draft.md").write_text(long)
        self.assertTrue(any("max_words" in w for w in drafts.voice_check(m)["warnings"]))
        m["merged_from"] = ["20260101-0000-test-person-x"]
        v = drafts.voice_check(m)
        self.assertFalse(any("max_words" in w for w in v["warnings"]))
        self.assertTrue(any("max_words" in x for x in v["skipped"]))
        self.assertTrue(any("ask_phrases" in w for w in v["warnings"]), v)
        with patch("drafts.always_merge", return_value=False):
            self.assertTrue(any("max_words" in w for w in drafts.voice_check(m)["warnings"]))


class StageRecordTest(DraftsBase):
    """#263: a stage records its outcome on draft.json as it is AFTER the stager ran, so an edit made meanwhile
    survives; a --bypass-outbox stager run records the stage too."""

    def stager_that_edits(self, code: int) -> str:
        """A stager that edits the draft's draft.json mid-run (like another session would), then exits CODE."""
        s = self.root / f"editing-stager-{code}.py"
        s.write_text(
            "import json, sys\n"
            "md = sys.argv[sys.argv.index('--md') + 1]\n"
            "p = md[:-len('draft.md')] + 'draft.json'\n"
            "m = json.load(open(p)); m['topic'] = 'edited while staging'\n"
            "m.setdefault('history', []).append({'at': 'x', 'event': 'written'})\n"
            "open(p, 'w').write(json.dumps(m))\n"
            + ("print('drafts_stager: boom', file=sys.stderr); sys.exit(1)\n" if code else "print('{\"sent\": false}')\n"))
        return f"{sys.executable} {s}"

    def test_failed_stage_keeps_an_edit_made_while_the_stager_ran(self):
        did = self.ready()
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": self.stager_that_edits(1)}):
            r = drafts.stage([did])
        self.assertIn("boom", r["failed"][0]["why"])
        m = drafts.load(did)
        self.assertEqual(m["topic"], "edited while staging", "the failed stage rewrote draft.json from its old copy")
        self.assertEqual([e["event"] for e in m["history"]][-2:], ["written", "stage-failed"])
        self.assertEqual(m["status"], "verified")

    def test_staged_draft_keeps_an_edit_made_while_the_stager_ran(self):
        did = self.ready()
        want = drafts.content_hash(drafts.load(did))
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": self.stager_that_edits(0)}):
            r = drafts.stage([did])
        self.assertEqual(len(r["staged"]), 1, r)
        m = drafts.load(did)
        self.assertEqual(m["topic"], "edited while staging")
        self.assertEqual((m["status"], m["staged_hash"]), ("staged", want))

    def run_bypass(self, did, result=None):
        import asyncio
        import drafts_stager as ds

        async def fake(a):
            return result or {"sent": False, "chat": "Chat | Test Person", "chars": 10}
        with patch.object(ds, "stage_with_deadline", fake), patch.dict(os.environ, {"WHOSAID_STAGER_LOG": ""}):
            return ds.main(["--chat", "Test Person", "--md", str(drafts.ddir(did) / "draft.md"), "--bypass-outbox"])

    def test_bypass_outbox_stage_is_recorded_on_the_draft(self):
        did = self.ready()
        want = drafts.content_hash(drafts.load(did))
        self.assertEqual(self.run_bypass(did), 0)
        m = drafts.load(did)
        self.assertEqual((m["status"], m["staged_hash"]), ("staged", want))
        self.assertEqual(m["history"][-1]["event"], "staged")
        self.assertTrue(m["history"][-1].get("bypass_outbox"))

    def test_bypass_outbox_stage_of_a_file_outside_the_drafts_dir_records_nothing(self):
        import drafts_stager as ds
        md = self.root / "loose.md"
        md.write_text("hi there")

        async def fake(a):
            return {"sent": False}
        with patch.object(ds, "stage_with_deadline", fake), patch.dict(os.environ, {"WHOSAID_STAGER_LOG": ""}):
            self.assertEqual(ds.main(["--chat", "Test Person", "--md", str(md), "--bypass-outbox"]), 0)


class StageFileTest(DraftsBase):
    """`drafts stage-file FILE`: stage a draft kept outside this store (an outbox's own ledger)."""

    TID = "19:7c0de5a1b2c3d4e5@thread.v2"

    def setUp(self):
        super().setUp()
        self.fake_stager('{"sent": false, "chat": "Chat | Ann Lee", "chars": 35}')

    def fake_stager(self, line, code=0):
        f = self.root / "fake-file-stager.py"
        f.write_text("import json, os, sys\n"
                     f"open({str(self.stager_log)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], "
                     "'lock': os.environ.get('TEAMS_OUTBOX_LOCK')}) + '\\n')\n"
                     f"print({line!r})\nsys.exit({code})\n")
        os.environ["WHOSAID_DRAFTS_STAGER"] = f"{sys.executable} {f}"

    def stage_file(self, **over) -> Path:
        body = self.root / "body.md"
        body.write_text("see the doc for the **two** records\n", encoding="utf-8")
        rec = {"id": "ob-3e1d", "destination": "Ann Lee", "threadId": self.TID, "body_file": str(body),
               "attachments": [str(self.page)], "mentions": ["Ann Lee"]}
        rec.update(over)
        f = self.root / "stage.json"
        f.write_text(json.dumps(rec))
        return f

    def cli(self, *argv):
        p = subprocess.run([sys.executable, str(Path(drafts.__file__)), "stage-file", *argv],
                           capture_output=True, text=True, timeout=60, env=os.environ.copy())
        out = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(p.returncode, out["exit"], (p.stderr, out))
        return out

    def calls(self):
        return [json.loads(x) for x in self.stager_log.read_text().splitlines()] if self.stager_log.exists() else []

    def test_dry_run_shows_the_stager_command_and_runs_nothing(self):
        out = self.cli(str(self.stage_file()), "--dry-run")
        self.assertEqual((out["exit"], out["result"], out["staged"]), (0, "dry-run", False), out)
        argv = out["would_run"]
        tail = argv[argv.index("--chat"):]
        self.assertEqual(tail, ["--chat", "Ann Lee", "--thread-id", self.TID, "--md", str(self.root / "body.md"),
                                "--attach", str(self.page), "--mention", "Ann Lee"])
        self.assertEqual(out["bodyHash"], hashlib.sha256((self.root / "body.md").read_bytes()).hexdigest())
        self.assertEqual(self.calls(), [])
        self.assertFalse(drafts.ddir("ob-3e1d").exists())

    def test_a_null_channel_target_is_a_chat(self):
        for over in ({}, {"threadId": None, "members": ["Ann Lee", "Bo Park"], "destination": "Ann Lee, Bo Park"}):
            with self.subTest(list(over)):
                plain = self.cli(str(self.stage_file(**over)), "--dry-run")
                self.assertEqual((plain["exit"], plain["result"]), (0, "dry-run"), plain)
                self.assertEqual(self.cli(str(self.stage_file(**over, channelTarget=None)), "--dry-run"), plain)

    def test_stages_under_the_outbox_lock_and_never_writes_the_store(self):
        out = self.cli(str(self.stage_file()), "--replace")
        self.assertEqual((out["exit"], out["staged"]), (0, True), out)
        [call] = self.calls()
        self.assertTrue(call["lock"], "the stager ran without TEAMS_OUTBOX_LOCK")
        self.assertEqual(call["argv"][-2:], ["--replace", "--only-these-attachments"])
        self.assertNotIn("--bypass-outbox", call["argv"])
        self.assertFalse(drafts.ddir("ob-3e1d").exists())
        self.assertFalse(drafts._lock_path().exists(), "the lock was left behind")

    def test_a_mention_found_by_a_shorter_name_is_a_warning(self):
        self.assertNotIn("warnings", self.cli(str(self.stage_file())))
        self.fake_stager('{"sent": false, "chars": 35, "mentions_by_shorter_name": ["Ann Lee"]}')
        [w] = self.cli(str(self.stage_file()))["warnings"]
        self.assertIn("full name of Ann Lee", w)

    def test_bad_stage_files_refuse_before_the_stager(self):
        missing = self.root / "gone.md"
        latin = self.root / "latin.md"
        latin.write_bytes(b"caf\xe9")
        cases = {
            "body changed after the stage file": ({"bodyHash": "c" * 64}, "does not match bodyHash"),
            "other app": ({"app": "mail"}, "app is not teams"),
            "missing body_file": ({"body_file": str(missing)}, "body_file unreadable"),
            "body_file is a directory": ({"body_file": str(self.root)}, "body_file unreadable"),
            "body_file not utf-8": ({"body_file": str(latin)}, "not valid UTF-8"),
            "relative body_file": ({"body_file": "body.md"}, "absolute"),
            "no thread": ({"threadId": ""}, "threadId"),
            "preview thread": ({"threadId": "19:preview-0a1b"}, "real Teams chat id"),
            "relative attachment": ({"attachments": ["page.html"]}, "attachments"),
            "missing attachment": ({"attachments": [str(missing)]}, "attachments"),
            "bad mention": ({"mentions": ["Ann\nLee"]}, "mentions"),
        }
        for name, (over, why) in cases.items():
            with self.subTest(name):
                out = self.cli(str(self.stage_file(**over)))
                self.assertEqual((out["exit"], out["staged"]), (2, False), out)
                self.assertIn(why, out["error"])
        out = self.cli(str(self.root / "no-such-stage.json"))
        self.assertEqual((out["exit"], out["staged"]), (2, False), out)
        self.assertEqual(self.calls(), [])

    # ---- #315: a stage file for a chat that doesn't exist yet names its members, no thread ----
    def test_members_and_no_thread_open_new_message_to_exactly_them(self):
        out = self.cli(str(self.stage_file(threadId=None, destination="Ann Lee and Bo Chen",
                                           members=["Ann Lee", "Bo Chen"])), "--dry-run")
        self.assertEqual((out["exit"], out["result"]), (0, "dry-run"), out)
        argv = out["would_run"]
        tail = argv[argv.index("--chat"):]
        self.assertEqual(tail[:6], ["--chat", "Ann Lee, Bo Chen", "--new-chat", "--only-new-chat", "--md",
                                    str(self.root / "body.md")])
        self.assertNotIn("--thread-id", argv)
        self.assertEqual((out["thread_id"], out["members"]), (None, ["Ann Lee", "Bo Chen"]))

    def test_a_new_chat_stage_needs_the_stagers_word_that_the_chat_is_new(self):
        sf = str(self.stage_file(threadId=None, members=["Ann Lee", "Bo Chen"]))
        out = self.cli(sf)  # the fake stager staged but did not say new_chat
        self.assertEqual((out["exit"], out["staged"]), (1, False), out)
        self.assertIn("new chat", out["error"])
        self.fake_stager('{"sent": false, "chat": "Chat", "chars": 35, "new_chat": true}')
        out = self.cli(sf)
        self.assertEqual((out["exit"], out["staged"], out["new_chat"]), (0, True, True), out)
        [_, call] = self.calls()
        self.assertIn("--only-new-chat", call["argv"])

    def test_members_with_a_thread_stage_into_that_thread_as_before(self):
        # the kit keeps a draft's members once it has found their chat (chatFound): that is an existing-chat stage
        plain = self.cli(str(self.stage_file()), "--dry-run")
        out = self.cli(str(self.stage_file(members=["Ann Lee"])), "--dry-run")
        self.assertEqual(out, plain)
        self.assertNotIn("--only-new-chat", out["would_run"])

    def test_a_chat_they_already_have_is_reason_chat_exists(self):
        self.fake_stager('{"sent": false, "reason": "chat_exists"}', code=1)
        out = self.cli(str(self.stage_file(threadId=None, members=["Ann Lee", "Bo Chen"])))
        self.assertEqual((out["exit"], out["staged"], out.get("reason")), (1, False, "chat_exists"), out)

    def test_bad_members_refuse_before_the_stager(self):
        cases = {
            "empty members": ({"threadId": None, "members": []}, "members"),
            "blank member": ({"threadId": None, "members": ["Ann Lee", " "]}, "members"),
            "a member twice": ({"threadId": None, "members": ["Ann Lee", "ann lee"]}, "twice"),
            "a name the To picker would split": ({"threadId": None, "members": ["Lee, Ann", "Bo Chen"]}, "split"),
            "no thread, no members": ({"threadId": None}, "threadId"),
        }
        for name, (over, why) in cases.items():
            with self.subTest(name):
                out = self.cli(str(self.stage_file(**over)))
                self.assertEqual((out["exit"], out["staged"]), (2, False), out)
                self.assertIn(why, out["error"])
        self.assertEqual(self.calls(), [])

    def test_kit_keys_pass_and_unknown_keys_are_ignored(self):
        body_hash = hashlib.sha256("see the doc for the **two** records\n".encode()).hexdigest()
        out = self.cli(str(self.stage_file(app="teams", bodyHash=body_hash, note="x", extra={"a": 1})))
        self.assertEqual((out["exit"], out["staged"], out["bodyHash"]), (0, True, body_hash), out)

    def test_exit_0_needs_proof_of_a_stage(self):
        for name, line in (("no result line", ""), ("not json", "done"), ("nothing pasted", '{"sent": false, "chars": 0}'),
                           ("no chars", '{"sent": false}'), ("says sent", '{"sent": true, "chars": 9}')):
            with self.subTest(name):
                self.fake_stager(line)
                out = self.cli(str(self.stage_file()))
                self.assertEqual((out["exit"], out["staged"]), (1, False), out)
                self.assertIn("not staged", out["error"])

    def test_an_id_that_is_a_store_draft_refuses(self):
        did = drafts.new("Ann Lee", "staging-hosts")["id"]
        out = self.cli(str(self.stage_file(id=did)))
        self.assertEqual((out["exit"], out["staged"]), (1, False), out)
        self.assertIn("also a whosaid draft", out["error"])
        self.assertEqual(self.calls(), [])

    def test_a_stager_failure_is_reported(self):
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": f"{sys.executable} -c 'import sys; sys.exit(4)'"}):
            out = self.cli(str(self.stage_file()))
        self.assertEqual((out["exit"], out["staged"]), (1, False), out)
        self.assertIn("stager exit 4", out["error"])

    def prev_stage(self, body="the earlier stage\n", **over) -> Path:
        """An earlier stage's file, as --replace-if-box PREV takes it (#302)."""
        b = self.root / "prev.md"
        b.write_text(body, encoding="utf-8")
        rec = {"id": "ob-3e1d", "destination": "Ann Lee", "threadId": self.TID, "body_file": str(b),
               "bodyHash": hashlib.sha256(b.read_bytes()).hexdigest(), "attachments": [str(self.page)],
               "mentions": ["Ann Lee", "Bo Ray"]}
        rec.update(over)
        f = self.root / "prev.json"
        f.write_text(json.dumps(rec))
        return f

    def test_app_only_and_replace_if_box_reach_the_stager(self):  # #302
        prev = self.prev_stage()
        out = self.cli(str(self.stage_file()), "--replace-if-box", str(prev), "--app-only", "--tab", "T7")
        self.assertEqual((out["exit"], out["staged"]), (0, True), out)
        [call] = self.calls()
        argv = call["argv"]
        tail = argv[argv.index("--replace"):]
        self.assertEqual(tail, ["--replace", "--only-these-attachments", "--replace-if-box-md", str(self.root / "prev.md"),
                                "--replace-if-box-mention", "Ann Lee", "--replace-if-box-mention", "Bo Ray",
                                "--replace-if-box-attach", str(self.page), "--app-only", "--tab", "T7"])
        out = self.cli(str(self.stage_file()), "--app-only", "--dry-run")
        self.assertIn("--app-only", out["would_run"])
        self.assertNotIn("--replace", out["would_run"])

    def test_replace_if_box_prev_must_match_its_body_hash(self):  # #302
        cases = {"body changed": {"bodyHash": "c" * 64}, "no bodyHash": {"bodyHash": None},
                 "relative body": {"body_file": "prev.md"}, "bad mention": {"mentions": ["Ann\nLee"]}}
        for name, over in cases.items():
            with self.subTest(name):
                prev = self.prev_stage()
                rec = json.loads(prev.read_text())
                rec.update(over)
                rec = {k: v for k, v in rec.items() if v is not None}
                prev.write_text(json.dumps(rec))
                out = self.cli(str(self.stage_file()), "--replace-if-box", str(prev))
                self.assertEqual((out["exit"], out["staged"]), (2, False), out)
                self.assertIn("--replace-if-box", out["error"])
        missing = self.cli(str(self.stage_file()), "--replace-if-box", str(self.root / "gone.json"))
        self.assertEqual(missing["exit"], 2, missing)
        self.assertEqual(self.calls(), [])

    def test_a_stager_reason_marker_becomes_the_reason(self):  # #302
        for reason in ("no_app", "box_not_empty", "box_not_ours"):
            with self.subTest(reason):
                self.fake_stager('{"sent": false, "reason": "%s"}' % reason, code=1)
                out = self.cli(str(self.stage_file()))
                self.assertEqual((out["exit"], out["staged"], out["reason"]), (1, False, reason), out)
                self.assertNotIn('"reason"', out["error"])
        for name, line in (("unknown marker", '{"sent": false, "reason": "other"}'), ("prose only", "box_not_ours")):
            with self.subTest(name):
                self.fake_stager(line, code=1)
                out = self.cli(str(self.stage_file()))
                self.assertEqual((out["exit"], out["staged"]), (1, False), out)
                self.assertNotIn("reason", out)

    def test_staged_result_carries_surface_and_target(self):  # #302
        self.fake_stager('{"sent": false, "chat": "Chat | Ann Lee", "chars": 35, "surface": "app", "target": "T7"}')
        out = self.cli(str(self.stage_file()))
        self.assertEqual((out["exit"], out["staged"], out["surface"], out["target"]), (0, True, "app", "T7"), out)


class SiblingsApartTest(DraftsBase):
    """#303: a caller that keeps sibling drafts to one chat apart (tmux-agent-fleet-kit's outbox) stages one of them
    with --siblings-apart; only a sibling that is staged, and so holds the compose box, still refuses. Rivals are
    scoped by the exact thread: two known, different thread ids are two chats."""

    T1 = "19:aaaa1111@thread.v2"
    T2 = "19:bbbb2222@thread.v2"

    def pair(self, t1=T1, t2=T1):
        a = self.ready(to="Group Chat", thread_id=t1)
        b = drafts.new("Group Chat", "other", [str(self.page)], separate=True, thread_id=t2)["id"]
        drafts.write(b, text="A second note for the same chat.", **GOOD_CLAIMS)
        drafts.verify(b)
        self.assertNotEqual(a, b)
        return a, b

    def test_same_thread_sibling_still_refuses_by_default(self):
        a, b = self.pair()
        r = drafts.stage([a])
        self.assertEqual(r["staged"], [])
        self.assertIn("other open draft", r["failed"][0]["why"])
        self.assertEqual(self.stager_calls(), [])

    def test_siblings_apart_stages_with_an_open_sibling_in_the_same_exact_thread(self):
        a, b = self.pair()
        r = drafts.stage([a], siblings_apart=True)
        self.assertEqual([x["id"] for x in r["staged"]], [a], r)
        self.assertEqual(len(self.stager_calls()), 1)
        self.assertEqual(drafts.load(a)["status"], "staged")
        self.assertNotEqual(drafts.load(b)["status"], "staged")
        self.assertEqual(r["siblings_apart"], {a: [b]})

    def test_siblings_apart_still_refuses_a_staged_sibling(self):
        a, b = self.pair()
        self.assertEqual(len(drafts.stage([b], siblings_apart=True)["staged"]), 1)
        n = len(self.stager_calls())
        r = drafts.stage([a], siblings_apart=True)
        self.assertEqual(r["staged"], [])
        self.assertIn(b, r["failed"][0]["why"])
        self.assertIn("staged", r["failed"][0]["why"])
        self.assertEqual(len(self.stager_calls()), n)

    def test_cli_siblings_apart_flag(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        a, b = self.pair()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            drafts.main(["stage", a, "--siblings-apart"])
        self.assertIn(f"{a}: staged", out.getvalue())
        self.assertEqual(drafts.load(a)["status"], "staged")

    def test_two_different_exact_threads_with_one_label_are_not_rivals(self):
        a, b = self.pair(self.T1, self.T2)
        r = drafts.stage([a], dry_run=True)
        self.assertEqual(r["failed"], [], r)
        self.assertEqual(len(r["would_run"]), 1)

    def test_a_sibling_with_no_thread_id_is_still_a_rival_by_label(self):
        a = self.ready(to="Group Chat", thread_id=self.T1)
        b = drafts.new("Group Chat", "other", [str(self.page)], separate=True)["id"]
        self.assertIn(b, drafts.stage([a], dry_run=True)["failed"][0]["why"])


    def test_usage_pages_list_siblings_apart(self):
        """#303: the drafts usage page (`whosaid drafts stage --help`) and the module docstring list every stage
        flag; v1.74.0 shipped --siblings-apart without either."""
        import subprocess
        root = Path(__file__).resolve().parent.parent
        out = subprocess.run([str(root / "whosaid"), "drafts", "stage", "--help"], capture_output=True, text=True,
                             timeout=60).stdout
        stage = [l for l in out.splitlines() if "whosaid drafts stage ID|--all" in l]
        self.assertEqual(len(stage), 1, out)
        self.assertIn("[--siblings-apart]", stage[0])
        doc = [l for l in drafts.__doc__.splitlines() if "whosaid drafts stage ID|--all" in l]
        self.assertTrue(doc and "[--siblings-apart]" in doc[0], doc)


class StagerInfoTabTest(DraftsBase):
    """#303: with --tab, stage reports the endpoint the stager really uses (drafts_stager._resolve_port, Q1109): the
    Teams app only when the app lists that tab, else the browser."""

    def app(self, targets):
        f = FakeDevTools("Edg/150.0.0.0", targets)
        self.addCleanup(f.close)
        return f.port

    def test_a_browser_tab_is_reported_as_the_browser_not_the_app(self):
        did = self.ready()
        port = self.app(["APPTAB01"])
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            r = drafts.stage([did], dry_run=True, tab="BROWSERTAB9")
        target = r["stager_info"]["target"]
        self.assertTrue(target.startswith(f"browser on port {no_real_teams.CLOSED_PORT}, tab BROWSERTAB9"), target)

    def test_an_app_tab_is_reported_as_the_app(self):
        did = self.ready()
        port = self.app(["APPTAB01"])
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            r = drafts.stage([did], dry_run=True, tab="APPTAB01")
        self.assertIn(f"Teams app on port {port}", r["stager_info"]["target"])
        self.assertIn("APPTAB01", r["stager_info"]["target"])

    def test_cli_prints_the_browser_for_a_browser_tab(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        did = self.ready()
        port = self.app(["APPTAB01"])
        with patch.dict(os.environ, {"WHOSAID_DRAFTS_STAGER": "", "WHOSAID_TEAMS_CDP_PORT": str(port)}):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                drafts.main(["stage", did, "--dry-run", "--tab", "BROWSERTAB9"])
        self.assertNotIn("drafts_stager.py, Teams app on port", err.getvalue())
        self.assertIn(f"stager: built-in drafts_stager.py, browser on port {no_real_teams.CLOSED_PORT}, tab BROWSERTAB9", err.getvalue())



class NoRealTeamsTest(DraftsBase):
    """A review snippet built on DraftsBase staged an edit, and the real stager fell back to the browser on 9222.
    Whatever stager a draft test starts, the port it picks must be a closed one."""

    PORTS = ("WHOSAID_TEAMS_CDP_PORT", "WHOSAID_BROWSER_CDP_PORT", "WHOSAID_CDP_PORT")

    def test_every_default_port_is_closed(self):
        for name in self.PORTS:
            with self.subTest(name):
                port = os.environ.get(name)
                if name == "WHOSAID_CDP_PORT" and port == "":  # DraftsBase blanks it: the two others decide
                    continue
                self.assertTrue(port, f"{name} is not set: the code would use its real default")
                self.assert_closed(int(port))
        self.assertEqual(os.environ["CDP_BASE"], f"http://127.0.0.1:{no_real_teams.CLOSED_PORT}")

    def test_home_and_the_drafts_folder_are_scratch(self):
        self.assertNotEqual(Path.home(), no_real_teams.REAL_HOME)
        self.assertNotIn(no_real_teams.REAL_HOME / ".drafts", [drafts.root(), *drafts.root().parents])

    def test_every_test_that_loads_the_drafts_code_imports_the_guard_first(self):
        import ast
        import re
        code = re.compile(r"drafts\w*|teams_cache|compose_dom|mcp_server|teams_calendar|teams_channel|call_account")
        # these reach the Teams calendar through a subprocess, which their own imports do not show
        indirect = {"local_labels_test.py", "relabel_auto_refs_test.py"}
        missing = []
        for f in sorted(Path(__file__).parent.glob("*_test.py")):
            tree = ast.parse(f.read_text())

            def names(n):
                return [a.name for a in n.names] if isinstance(n, ast.Import) else \
                    [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            loads = [n.lineno for n in ast.walk(tree) if any(code.fullmatch(x) for x in names(n))]
            guard = [n.lineno for n in tree.body if "no_real_teams" in names(n)]  # a real import, not text
            if (loads or f.name in indirect) and not (guard and guard[0] < min(loads, default=10**9)):
                missing.append(f.name)
        self.assertEqual(missing, [])


class NoTrailingNewlineTest(DraftsBase):
    """kit #870: a sent message ended in a blank line; drafts held their text with an added final newline."""

    def md(self, did):
        return (drafts.ddir(did) / "draft.md").read_text()

    def test_write_holds_the_text_without_a_final_newline(self):
        did = drafts.new("Test Person", "dns records", [str(self.page)])["id"]
        drafts.write(did, text="can you add the two DNS records?")
        self.assertEqual(self.md(did), "can you add the two DNS records?")

    def test_write_trims_final_newlines_it_is_given(self):
        did = drafts.new("Test Person", "dns records", [str(self.page)])["id"]
        drafts.write(did, text="can you add the two DNS records?\n\n")
        self.assertEqual(self.md(did), "can you add the two DNS records?")

    def test_merge_holds_the_joined_text_without_a_final_newline(self):
        a = self.ready()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-1111"}):
            b = drafts.new("Test Person", "wildcards", [str(self.page)], separate=True)["id"]
            drafts.write(b, text="Also, wildcards work.")
        drafts.merge(a, [b], force=True)
        self.assertFalse(self.md(a).endswith("\n"), repr(self.md(a)))

    def test_an_old_verified_draft_rewritten_with_the_same_text_stays_verified(self):
        did = self.ready()
        md = drafts.ddir(did) / "draft.md"
        md.write_text("Hi, can you add the two DNS records?\n")  # as drafts held it before the fix
        m = drafts.load(did)
        m["verified_hash"] = drafts.content_hash(m)
        drafts.save(m)
        drafts.write(did, text="Hi, can you add the two DNS records?\n")
        self.assertEqual(md.read_text(), "Hi, can you add the two DNS records?\n")  # bytes untouched
        self.assertEqual(drafts.state(drafts.load(did)), "verified")


if __name__ == "__main__":
    unittest.main()
