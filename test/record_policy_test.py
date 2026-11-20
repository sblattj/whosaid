#!/usr/bin/env python3
"""
Offline test for D155 `--record-policy group-only` and `whosaid autorecord allow-once`
(lib/record_browser.py, lib/autorecord.py).

Fakes only: target lists are dicts, the CDP probe (page_call_info / page_in_call) is
monkeypatched, allow-once runs in a temp HOME. No browser, no CDP socket, no launchctl,
no capture, no audio.

Run: python3 test/record_policy_test.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import autorecord as ar  # noqa: E402
import record_browser as rb  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def rejects(parse, argv):
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parse(argv)
    except SystemExit as e:
        return e.code == 2
    return False


TEAMS = "https://teams.cloud.microsoft/v2/"


def page(tid, title):
    return {"id": tid, "type": "page", "url": TEAMS, "title": title,
            "webSocketDebuggerUrl": f"ws://127.0.0.1:1/devtools/page/{tid}"}


def run_wait(pages_info, argv_extra, max_polls=3):
    """wait_for_call over fake targets. pages_info: [(page, in_call, participants)].
    Returns (page or None, log lines, probe calls). Stops after max_polls polls."""
    a = rb.parse_args(["--out", "/tmp/never.m4a", "--wait-for-call", "--wait-poll-seconds", "0.01", *argv_extra])
    stop = {"sig": None}
    polls = {"n": 0}
    info = {p["id"]: (ic, n) for p, ic, n in pages_info}
    calls = []
    logs = []

    def fake_fetch(_h, _p):
        polls["n"] += 1
        if polls["n"] > max_polls:
            stop["sig"] = 15
        return [p for p, _, _ in pages_info]

    def fake_info(p, sel):
        calls.append(("info", p["id"]))
        return info[p["id"]]

    def fake_in_call(p, sel):
        calls.append(("in_call", p["id"]))
        return info[p["id"]][0]

    saved = rb.fetch_targets, rb.page_call_info, rb.page_in_call, rb.log
    rb.fetch_targets, rb.page_call_info, rb.page_in_call = fake_fetch, fake_info, fake_in_call
    rb.log = logs.append
    try:
        got = rb.wait_for_call(a, stop)
    finally:
        rb.fetch_targets, rb.page_call_info, rb.page_in_call, rb.log = saved
    return got, logs, calls


def grant(path: Path, hours=12.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"until": time.time() + hours * 3600, "set_at": "t"}))


# ---- policy_decision: 2, 3, unknown participants ----
check(rb.policy_decision("group-only", 3) == (True, "3 participants"), "3 participants: recorded")
check(rb.policy_decision("group-only", 7)[0] is True, "7 participants: recorded")
ok, why = rb.policy_decision("group-only", 2)
check(ok is False and "1:1" in why, f"2 participants (1:1): not recorded: {why}")
check(rb.policy_decision("group-only", 1)[0] is False, "1 participant (alone in a meeting): not recorded")
ok, why = rb.policy_decision("group-only", None)
check(ok is False and "unknown" in why, f"unknown count: not recorded: {why}")
# ---- policy all (default) ignores the count entirely ----
for n in (None, 1, 2, 3):
    check(rb.policy_decision("all", n) == (True, "policy all"), f"policy all records {n}")

# ---- wait_for_call, group-only ----
p3 = page("g3", "Sprint planning")
p2 = page("o2", "Sam / Alex weekly sync")  # a 1:1 with a scheduled-meeting title
pu = page("u", "Design review")
got, logs, _ = run_wait([(p3, True, 3)], ["--record-policy", "group-only"])
check(got is p3, "group-only: a 3-person call starts the capture")
got, logs, _ = run_wait([(p2, True, 2)], ["--record-policy", "group-only"])
check(got is None, "group-only: a titled 1:1 is not captured")
skip_lines = [ln for ln in logs if "not capturing" in ln]
check(len(skip_lines) == 1 and "1:1" in skip_lines[0], f"the skip is logged once, not every poll: {logs}")
got, logs, _ = run_wait([(pu, True, None)], ["--record-policy", "group-only"])
check(got is None and any("unknown" in ln for ln in logs), f"group-only: unknown count not captured: {logs}")
got, _, _ = run_wait([(p2, True, 2), (p3, True, 4)], ["--record-policy", "group-only"])
check(got is p3, "group-only: a 1:1 tab is passed over for a group call in another tab")
got, _, _ = run_wait([(p3, False, 5)], ["--record-policy", "group-only"])
check(got is None, "group-only: a tab not in a call is never captured")

# ---- without the flag: exactly today's path (page_in_call, no participant probe) ----
got, logs, calls = run_wait([(p2, True, 2)], [])
check(got is p2, "default: a 1:1 is captured as before")
check(calls and all(c[0] == "in_call" for c in calls), f"default never reads the participant count: {calls}")
check(not any("policy" in ln or "participants" in ln for ln in logs), f"default logs are unchanged: {logs}")
check(rb.parse_args(["--out", "x", "--wait-for-call"]).record_policy == "all", "record_browser default policy is all")

# ---- record_browser flag validation ----
check(rejects(rb.parse_args, ["--out", "x", "--record-policy", "group-only"]), "group-only needs --wait-for-call")
check(rejects(rb.parse_args, ["--out", "x", "--wait-for-call", "--allow-once-file", "/f"]),
      "--allow-once-file needs group-only")
check(rejects(rb.parse_args, ["--out", "x", "--wait-for-call", "--record-policy", "1on1"]), "unknown policy rejected")

# ---- allow-once: the next 1:1 is recorded once, then it resets ----
with tempfile.TemporaryDirectory() as d:
    f = Path(d) / ".autorecord" / "allow-once"
    check(rb.policy_decision("group-only", 2, str(f))[0] is False, "no grant: 1:1 not recorded")
    grant(f)
    check(rb.allow_once_pending(str(f)), "grant pending")
    # A group call does not use the grant up.
    check(rb.policy_decision("group-only", 5, str(f))[0] is True and f.exists(), "a group call leaves the grant")
    # Unknown count does not use it either (and is not recorded).
    check(rb.policy_decision("group-only", None, str(f))[0] is False and f.exists(), "unknown count leaves the grant")
    ok, why = rb.policy_decision("group-only", 2, str(f))
    check(ok is True and "allowed once" in why, f"next 1:1 recorded with the grant: {why}")
    check(not f.exists(), "grant consumed (file removed)")
    check(rb.policy_decision("group-only", 2, str(f))[0] is False, "the 1:1 after that is not recorded (reset)")
    # Expired grant: not used, and cleaned up.
    grant(f, hours=-1)
    check(not rb.allow_once_pending(str(f)), "expired grant is not pending")
    check(rb.policy_decision("group-only", 2, str(f))[0] is False and not f.exists(), "expired grant: no record, removed")
    # Through wait_for_call: two 1:1 polls in a row, only the first starts (grant consumed once).
    grant(f)
    got, logs, _ = run_wait([(p2, True, 2)], ["--record-policy", "group-only", "--allow-once-file", str(f)])
    check(got is p2 and not f.exists(), f"wait_for_call uses the grant for the 1:1: {logs}")
    got, _, _ = run_wait([(p2, True, 2)], ["--record-policy", "group-only", "--allow-once-file", str(f)])
    check(got is None, "the following 1:1 is skipped again")
    # Default policy never touches the grant file.
    grant(f)
    got, _, _ = run_wait([(p2, True, 2)], [])
    check(got is p2 and f.exists(), "policy all leaves an allow-once file alone")

# ---- autorecord: flag reaches record (browser), plist round-trip, default unchanged ----
b = ar.parse_args(["run", "--browser", "--cdp-port", "9333", "--into", "/r", "--whosaid", "/w"])
check(ar.record_argv(b) == ["/w", "record", "--browser", "--wait-for-call", "--cdp-port", "9333",
                            "--into", "/r", "--label", "call"], f"default browser argv unchanged {ar.record_argv(b)}")
g = ar.parse_args(["run", "--browser", "--record-policy", "group-only", "--into", "/r", "--whosaid", "/w"])
check(ar.record_argv(g) == ["/w", "record", "--browser", "--wait-for-call", "--cdp-port", str(g.cdp_port),
                            "--record-policy", "group-only", "--allow-once-file", "/r/.autorecord/allow-once",
                            "--into", "/r", "--label", "call"], f"group-only argv {ar.record_argv(g)}")
gi = ar.parse_args(["install", "--browser", "--record-policy", "group-only", "--into", "/r", "--whosaid", "/w", "--live"])
gp = ar.build_plist(gi, None)["ProgramArguments"]
check("--record-policy" in gp and ar.parse_args(gp[2:]).record_policy == "group-only", f"plist round-trip: {gp}")
di = ar.parse_args(["install", "--browser", "--into", "/r", "--whosaid", "/w", "--live"])
check("--record-policy" not in ar.build_plist(di, None)["ProgramArguments"], "default plist has no --record-policy")
check(rejects(ar.parse_args, ["run", "--app", "com.microsoft.teams2", "--record-policy", "group-only"]),
      "group-only is refused in --app mode (no participant count there)")

# ---- whosaid record (bash) passes the flags through; validation without capture ----
env = dict(os.environ, HOME=tempfile.mkdtemp())
r = subprocess.run(["bash", str(ROOT / "whosaid"), "record", "--record-policy", "group-only"],
                   capture_output=True, text=True, timeout=60, env=env)
check(r.returncode == 2 and "--browser --wait-for-call" in r.stderr, f"record refuses policy without --browser: {r.stderr}")

# ---- autorecord allow-once CLI (temp HOME, no install) ----
with tempfile.TemporaryDirectory() as d:
    rec = Path(d) / "rec"
    env = dict(os.environ, HOME=d)
    cli = [sys.executable, str(ROOT / "lib" / "autorecord.py")]
    r = subprocess.run([*cli, "allow-once", "--into", str(rec)], capture_output=True, text=True, timeout=30, env=env)
    f = rec / ar.ALLOW_ONCE_NAME
    check(r.returncode == 0 and f.exists() and rb.allow_once_pending(str(f)), f"allow-once writes a grant: {r.stderr}")
    data = json.loads(f.read_text())
    check(11.9 * 3600 < data["until"] - time.time() <= 12 * 3600, "default grant lasts 12 h")
    r = subprocess.run([*cli, "allow-once", "--cancel", "--into", str(rec)], capture_output=True, text=True, timeout=30, env=env)
    check(r.returncode == 0 and not f.exists() and "withdrawn" in r.stderr, "--cancel withdraws it")
    check(rejects(ar.parse_args, ["allow-once", "--hours", "0"]), "--hours 0 rejected")
    r = subprocess.run(["bash", str(ROOT / "whosaid"), "autorecord", "allow-once", "--into", str(rec)],
                       capture_output=True, text=True, timeout=60, env=dict(env, WHOSAID_PY=sys.executable))
    check(r.returncode == 0 and f.exists(), f"`whosaid autorecord allow-once` dispatches: {r.returncode} {r.stderr[-300:]}")
    # status: policy keys appear only with a policy (installed config here is absent -> unchanged shape)
    s = ar.status(str(rec))
    check("record_policy" not in s and "allow_once_until" not in s, f"status shape unchanged without a policy: {s}")

print(f"PASS: record_policy_test ({CHECKS} checks)")
