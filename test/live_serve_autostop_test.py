#!/usr/bin/env python3
"""
Offline test for #247: `whosaid live serve --serve-only` stops after the call, and a
Tailscale Funnel that `live serve --funnel` opened goes off on every exit.

Before the fix, serve-only slept forever, ignoring --max-hours and --once, and nothing
managed Funnel, so every stop case here hit its hard timeout and failed instead of hanging.

  stop      --max-hours in serve-only; the watched call turning ended; a call that appears
            already ended; a session already ended at start is NOT this run's end; --idle-min
            on a crashed session that never got `ended`; steady writes keep it up;
            --keep-serving outlives the end
  funnel    on then off after the call ends, SIGTERM, SIGINT, SIGHUP, a failed "on" (exit 2,
            off still runs), an exception in the watch loop, the capture path (run=);
            a new token per run on stdout, never in the stderr log; --keep-token;
            refusals: non-loopback --bind, a non-Funnel port
  guard     funnel-guard turns it off for a dead pid, leaves a live one, no-ops without state

A stub tailscale (WHOSAID_TAILSCALE) records its argv; nothing public is opened.
Real HTTP on 127.0.0.1, temp dirs, no audio.

Run: python3 test/live_serve_autostop_test.py
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import live  # noqa: E402
import live_remote as lr  # noqa: E402

CHECKS = 0
HARD = 20.0  # seconds: a run that should stop and doesn't fails here, never hangs the suite


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write(into, stem, ended, n=1, age=0.0):
    d = into / live.LIVE_DIR
    started = time.time() - 600
    entries = [{"n": i, "t": i, "who": "them", "text": f"line {i}", "clock": "00:00:00"} for i in range(n)]
    live.write_session(d / f"{stem}.md", d / f"{stem}.jsonl", started, entries, ended)
    if age:
        old = time.time() - age
        os.utime(d / f"{stem}.jsonl", (old, old))


class Env:
    def __init__(self, fail_on=False):
        self.dir = Path(tempfile.mkdtemp(prefix="autostop-"))
        self.into = self.dir / "rec"
        (self.into / live.LIVE_DIR).mkdir(parents=True)
        self.calls = self.dir / "tailscale.log"
        self.stub = self.dir / "tailscale"
        self.stub.write_text("#!/bin/sh\n"
                             f'echo "$*" >> "{self.calls}"\n'
                             'case "$*" in *--bg*) exit "${STUB_FAIL_ON:-0}";; esac\n'
                             "exit 0\n")
        self.stub.chmod(0o755)
        self.token_file = self.dir / "token"
        self.token_file.write_text("old-token\n")
        self.state = self.dir / "funnel.json"
        self.env = {**os.environ, "WHOSAID_TAILSCALE": str(self.stub), "WHOSAID_LIVE_FUNNEL_STATE": str(self.state),
                    "STUB_FAIL_ON": "1" if fail_on else "0"}
        self.port = free_port()

    def args(self, *extra, fast=True):
        return [sys.executable, str(ROOT / "lib" / "live.py"), "serve", "--serve-only", "--into", str(self.into),
                "--port", str(self.port), "--token-file", str(self.token_file),
                *(["--watch-poll", "0.2"] if fast else []), *extra]

    def start(self, *extra, fast=True):
        return subprocess.Popen(self.args(*extra, fast=fast), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)

    def tail_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def serving(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/sessions", timeout=2):
                return True
        except urllib.error.HTTPError:  # 401 without the token: still up
            return True
        except Exception:  # noqa: BLE001
            return False


def finish(p, timeout=HARD):
    """(rc, elapsed, out, err); a run still alive at `timeout` is killed and returns rc None."""
    t = time.monotonic()
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, time.monotonic() - t, out, err
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        return None, timeout, out, err


def wait_up(e, p):
    for _ in range(100):
        if e.serving() or p.poll() is not None:
            return
        time.sleep(0.1)


# ---------------------------------------------------------------- stop

def test_max_hours():
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = e.start("--max-hours", "0.0005", "--once", fast=False)  # 1.8 s; flags the pre-#247 serve took too
    rc, _, _, err = finish(p)
    check(rc == 0, f"serve-only exits at --max-hours (rc {rc}): {err[-300:]}")
    check("stopping (max-hours)" in err, f"says why: {err[-300:]}")


def test_watched_call_ends():
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = e.start("--idle-min", "0")
    wait_up(e, p)
    time.sleep(0.8)
    check(p.poll() is None, "still serving while the call is live")
    write(e.into, "20260101T100000", ended=True, n=2)
    rc, _, _, err = finish(p)
    check(rc == 0 and "stopping (ended)" in err, f"stops when the watched call ends (rc {rc}): {err[-300:]}")
    check(not e.serving(), "nothing answers after the stop")


def test_old_ended_session_is_not_this_run():
    e = Env()
    write(e.into, "20260101T090000", ended=True)
    p = e.start("--idle-min", "0", "--max-hours", "0.0015")  # 5.4 s
    wait_up(e, p)
    time.sleep(2.0)
    check(p.poll() is None, "a session already ended at start does not stop serve")
    check(e.serving(), "and it answers meanwhile")
    write(e.into, "20260101T100000", ended=True)  # a short call came and went
    rc, _, _, err = finish(p)
    check(rc == 0 and "stopping (ended)" in err, f"a call that appears already ended stops it: {err[-300:]}")


def test_idle_on_crashed_session():
    e = Env()
    write(e.into, "20260101T090000", ended=False, age=7 * 86400)  # a crashed capture, never ended
    p = e.start("--idle-min", "0.03")  # 1.8 s
    wait_up(e, p)
    rc, took, _, err = finish(p)
    check(rc == 0 and "stopping (idle)" in err, f"--idle-min stops a run whose session never ends: {err[-300:]}")
    check(took < 10, f"idle counted from serve start, not 7 days ago, and not never ({took:.1f}s)")


def test_writes_keep_it_up():
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = e.start("--idle-min", "0.03")  # 1.8 s
    wait_up(e, p)
    for i in range(8):  # 4 s of steady writes
        write(e.into, "20260101T100000", ended=False, n=i + 2)
        time.sleep(0.5)
    check(p.poll() is None, "steady writes keep serve up past --idle-min")
    rc, _, _, err = finish(p)
    check(rc == 0 and "stopping (idle)" in err, f"then idle stops it: {err[-300:]}")


def test_keep_serving():
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = e.start("--idle-min", "0", "--keep-serving", "--max-hours", "0.001")  # 3.6 s
    wait_up(e, p)
    write(e.into, "20260101T100000", ended=True, n=2)
    time.sleep(1.5)
    check(p.poll() is None, "--keep-serving outlives the call end")
    rc, _, _, err = finish(p)
    check(rc == 0 and "stopping (max-hours)" in err, f"--max-hours still applies: {err[-300:]}")


# ---------------------------------------------------------------- funnel

def funnel_run(e, *extra):
    return e.start("--funnel", "8443", "--idle-min", "0", *extra)


def check_on_off(e, label):
    calls = e.tail_calls()
    check(calls[:1] == [f"funnel --bg --https=8443 http://127.0.0.1:{e.port}"], f"{label}: funnel on first: {calls}")
    check(calls[-1:] == ["funnel --https=8443 off"], f"{label}: funnel off last: {calls}")
    check(not e.state.exists(), f"{label}: state file gone after off")


def test_funnel_off_after_call():
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = funnel_run(e)
    wait_up(e, p)
    time.sleep(0.5)
    check(e.state.exists() and json.loads(e.state.read_text())["pid"] == p.pid, "state file names the serve pid")
    write(e.into, "20260101T100000", ended=True, n=2)
    rc, _, out, err = finish(p)
    check(rc == 0, f"funnel run ends with the call (rc {rc}): {err[-300:]}")
    check_on_off(e, "call ended")
    tok = out.strip()
    check(len(tok) >= 32 and tok != "old-token", "a new token per run, on stdout")
    check(e.token_file.read_text().strip() == tok, "the token file holds the new token")
    check(tok not in err, "the token never reaches the stderr log")


def test_funnel_off_on_signals():
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        e = Env()
        write(e.into, "20260101T100000", ended=False)
        p = funnel_run(e)
        wait_up(e, p)
        time.sleep(0.5)
        p.send_signal(sig)
        rc, _, _, err = finish(p)
        check(rc == 0, f"{sig.name}: clean exit (rc {rc}): {err[-300:]}")
        check_on_off(e, sig.name)


def test_funnel_on_fails():
    e = Env(fail_on=True)
    write(e.into, "20260101T100000", ended=False)
    rc, _, _, err = finish(funnel_run(e))
    check(rc == 2, f"a failed funnel on exits 2 (rc {rc})")
    check(e.tail_calls()[-1:] == ["funnel --https=8443 off"], f"and still runs off: {e.tail_calls()}")


def test_keep_token():
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = funnel_run(e, "--keep-token")
    wait_up(e, p)
    write(e.into, "20260101T100000", ended=True, n=2)
    rc, _, out, err = finish(p)
    check(rc == 0 and out.strip() == "" and e.token_file.read_text().strip() == "old-token",
          f"--keep-token reuses the token file and prints nothing (rc {rc}): {err[-300:]}")


def test_funnel_refusals():
    e = Env()
    rc, _, _, err = finish(subprocess.Popen(e.args("--funnel", "8443", "--bind", "100.64.0.9"), env=e.env,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    check(rc == 2 and "loopback" in err, f"--funnel refuses a non-loopback bind: {err[-200:]}")
    rc, _, _, err = finish(subprocess.Popen(e.args("--funnel", "8080"), env=e.env,
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    check(rc == 2 and "443" in err, f"--funnel refuses a port Funnel cannot use: {err[-200:]}")
    check(e.tail_calls() == [] and e.token_file.read_text().strip() == "old-token",
          "a refusal runs no tailscale and keeps the token")


def ns(e, **kw):
    base = dict(into=str(e.into), bind="127.0.0.1", port=e.port, token_file=str(e.token_file), funnel=8443,
                keep_token=False, idle_min=0.0, max_hours=1.0, keep_serving=False, watch_poll=0.1)
    return argparse.Namespace(**{**base, **kw})


def in_process(e, fn):
    old = dict(os.environ)
    os.environ.update({"WHOSAID_TAILSCALE": str(e.stub), "WHOSAID_LIVE_FUNNEL_STATE": str(e.state)})
    try:
        return fn()
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_funnel_off_on_exception():
    e = Env()
    real = lr.watch

    def boom(*_a, **_k):
        raise RuntimeError("watch blew up")
    lr.watch = boom
    try:
        raised = False
        try:
            in_process(e, lambda: lr.serve(ns(e)))
        except RuntimeError:
            raised = True
    finally:
        lr.watch = real
    check(raised, "the error still surfaces")
    check_on_off(e, "exception")


def test_funnel_capture_path():
    e = Env()
    rc = in_process(e, lambda: lr.serve(ns(e), run=lambda: 0))
    check(rc == 0, "capture path returns run()'s code")
    check_on_off(e, "capture returned")
    e = Env()

    def crash():
        raise SystemExit(3)
    try:
        in_process(e, lambda: lr.serve(ns(e), run=crash))
    except SystemExit:
        pass
    check_on_off(e, "capture exited")


def test_funnel_implies_once():
    import live as lv
    seen = {}
    real = lr.serve

    def fake(a, run=None):
        seen["once"] = a.once
        return 0
    lr.serve = fake
    try:
        e = Env()
        lv.main(["serve", "--serve-only", "--into", str(e.into), "--funnel", "8443"])
    finally:
        lr.serve = real
    check(seen.get("once") is True, "--funnel implies --once")
    rc = None
    try:
        lv.main(["serve", "--serve-only", "--idle-min", "-1"])
    except SystemExit as err:
        rc = err.code
    check(rc == 2, "--idle-min < 0 is a usage error")


# ---------------------------------------------------------------- guard

def test_funnel_guard():
    e = Env()
    run = lambda: in_process(e, lambda: lr.cmd_funnel_guard(argparse.Namespace()))  # noqa: E731
    check(run() == 0 and e.tail_calls() == [], "no state file: nothing to do")
    e.state.write_text(json.dumps({"pid": os.getpid(), "https": 8443, "port": 1}))
    check(run() == 0 and e.tail_calls() == [] and e.state.exists(), "a live serve pid: leave it alone")
    dead = subprocess.Popen(["true"])
    dead.wait()
    e.state.write_text(json.dumps({"pid": dead.pid, "https": 8443, "port": 1}))
    check(run() == 0, "dead pid: guard succeeds")
    check(e.tail_calls() == ["funnel --https=8443 off"], f"dead pid: funnel off: {e.tail_calls()}")
    check(not e.state.exists(), "dead pid: state file removed")
    # kill -9 of a real funnel serve, then the guard
    e = Env()
    write(e.into, "20260101T100000", ended=False)
    p = funnel_run(e)
    wait_up(e, p)
    time.sleep(0.5)
    p.kill()
    p.communicate()
    check(e.tail_calls() == [f"funnel --bg --https=8443 http://127.0.0.1:{e.port}"], "kill -9 skips the off")
    check(in_process(e, lambda: lr.cmd_funnel_guard(argparse.Namespace())) == 0
          and e.tail_calls()[-1] == "funnel --https=8443 off", "the guard turns it off after kill -9")


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    only = sys.argv[1:]
    for t in tests:
        if only and not any(w in t.__name__ for w in only):
            continue
        t()
        print(f"ok {t.__name__}")
    print(f"PASS live_serve_autostop_test: {CHECKS} checks")
