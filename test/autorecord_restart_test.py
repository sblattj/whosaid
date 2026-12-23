#!/usr/bin/env python3
"""
Offline test for the recorder's stop-then-start path when a read of the program list
or of launchctl goes wrong: a byte that is not UTF-8 in some program's command line,
odd line-break characters, a missing tool or one that hangs. launchctl, ps and pkill
are fakes, and anything else is refused, so nothing real is touched.

Run: python3 test/autorecord_restart_test.py
"""
import contextlib
import io
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

SCRATCH = tempfile.TemporaryDirectory()
HOME = Path(SCRATCH.name) / "home"
(HOME / "Library" / "LaunchAgents").mkdir(parents=True)
os.environ["HOME"] = str(HOME)
os.environ["WHOSAID_AUTORECORD_APP_DIR"] = str(HOME / "Applications")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(os.environ.get("AUTORECORD_LIB") or ROOT / "lib")))
import autorecord as ar  # noqa: E402

assert str(ar.plist_path(ar.APP_LABEL)).startswith(str(HOME)), "LaunchAgents is not in the scratch HOME"

FAILED = []


def case(name):
    def run(fn):
        try:
            fn()
            print(f"ok    {name}")
        except BaseException as e:  # one verdict per case, a crash included
            FAILED.append(name)
            print(f"FAIL  {name}: {type(e).__name__}: {e}"[:300])
        return fn
    return run


APP = HOME / "Applications" / "Whosaid Call Recorder.app"
MARK = f"{APP}/Contents/MacOS/whosaid-call-recorder"
INTO = HOME / "rec"
PLAIN = b"  1 /sbin/launchd\n"
ODD_BYTE = PLAIN + b"  501 /usr/local/bin/tool --name \xff\xfe\n"
ARGS = ar.parse_args(["install", "--app", "com.example.meet", "--into", str(INTO), "--whosaid", "/bin/true",
                      "--no-open"])
JOB = ar.build_plist(ARGS, APP)["ProgramArguments"]
OURS = f"  202 {MARK} {' '.join(ar.launcher_args(JOB))}\n".encode()
# macOS ps passes U+2028 and U+2029 through under a UTF-8 locale; the rest it escapes today, and they
# are here to hold the parser to newlines only.
# Some other program whose argument holds a line-break character and then text shaped like a launcher line.
FORGED = {name: PLAIN + f"  501 /usr/local/bin/tool --note a{ch}909 {MARK} run\n".encode()
          for name, ch in (("U+2028", "\u2028"), ("U+2029", "\u2029"), ("U+0085", "\x85"),
                           ("carriage return", "\r"), ("form feed", "\x0c"))}


class Fake:
    """Stands in for subprocess.run. Holds bytes and decodes them the way the real one does."""

    def __init__(self, ps=PLAIN, printed=b"", loaded=False, broken=()):
        self.ps, self.printed, self.loaded, self.broken = ps, printed, loaded, dict(broken)
        self.calls = []

    def __call__(self, argv, **kw):
        tool = Path(argv[0]).name
        if tool not in ("launchctl", "ps", "pkill"):
            raise AssertionError(f"refusing to run {argv}")
        name = f"launchctl {argv[1]}" if tool == "launchctl" else tool
        self.calls.append(name)
        how = self.broken.get(name)
        if how == "missing":
            raise FileNotFoundError(argv[0])
        if how == "hangs":
            if not kw.get("timeout"):
                raise AssertionError(f"{name} would hang for ever: no timeout")
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        out = self.ps if tool == "ps" else self.printed if name == "launchctl print" else b""
        rc = (0 if self.loaded else 113) if name == "launchctl print" else 0
        if how == "exits 1":
            rc, out = 1, b""
        err = b""
        if kw.get("text") or kw.get("encoding") or kw.get("universal_newlines"):
            def dec(b):
                return b.decode("utf-8", kw.get("errors") or "strict").replace("\r\n", "\n").replace("\r", "\n")
            out, err = dec(out), dec(err)
        return subprocess.CompletedProcess(argv, rc, out, err)


@contextlib.contextmanager
def faked(**kw):
    fake, real = Fake(**kw), ar.subprocess.run
    ar.subprocess.run = fake
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            yield fake
    finally:
        ar.subprocess.run = real


def install_over_running_job():
    """An app agent is installed; install it again (what a restart or an update does)."""
    ar.plist_path(ar.APP_LABEL).write_bytes(plistlib.dumps(ar.build_plist(ARGS, APP)))
    real = ar.ensure_launcher_app, ar.stop_running, sys.platform
    ar.ensure_launcher_app = lambda dry: (APP, False)
    stop = real[1]
    ar.stop_running = lambda label=ar.LABEL, **kw: stop(label, wait=0.05, sleep=lambda s: None)
    sys.platform = "darwin"
    try:
        return ar.cmd_install(ARGS)
    finally:
        ar.ensure_launcher_app, ar.stop_running, sys.platform = real


def starts_again(**kw):
    with faked(**kw) as fake:
        rc = install_over_running_job()
    assert rc == 0, f"install returned {rc}"
    assert "launchctl bootstrap" in fake.calls, f"stopped and never started: {fake.calls}"
    assert fake.calls.index("launchctl bootout") < fake.calls.index("launchctl bootstrap"), fake.calls


def status(**kw):
    ar.plist_path(ar.APP_LABEL).write_bytes(plistlib.dumps(ar.build_plist(ARGS, APP)))
    real = sys.platform
    sys.platform = "darwin"
    try:
        with faked(**kw):
            return ar.status()
    finally:
        sys.platform = real


# ---- an odd byte or odd line break in some other program's command line ----
@case("0xff in ps: stop then start still starts")
def _():
    starts_again(ps=ODD_BYTE)


@case("0xff in ps: status still reports, and finds a stale launcher beside it")
def _():
    s = status(ps=ODD_BYTE + f"  303 {MARK} /old/whosaid autorecord run\n".encode() + OURS)
    assert [x["pid"] for x in s["stale_launchers"]] == [303], s["stale_launchers"]


@case("0xff through a real child process (a throwaway ps on PATH)")
def _():
    bindir = Path(SCRATCH.name) / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "out").write_bytes(ODD_BYTE + OURS)
    (bindir / "ps").write_text(f'#!/bin/sh\ncat "{bindir / "out"}"\n')
    (bindir / "ps").chmod(0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{bindir}:{path}"
    try:
        assert [x["pid"] for x in ar.running_launchers()] == [202]
    finally:
        os.environ["PATH"] = path


for _name, _ps in FORGED.items():
    @case(f"{_name} in an argument makes no extra launcher")
    def _(ps=_ps):
        with faked(ps=ps):
            found = ar.running_launchers()
        assert 909 not in [x["pid"] for x in found], found

    @case(f"{_name}: stop does not report a launcher still running")
    def _(ps=_ps):
        said = []
        real = ar.log
        ar.log = said.append
        try:
            with faked(ps=ps):
                ar.stop_running(ar.APP_LABEL, wait=0.05, sleep=lambda s: None)
        finally:
            ar.log = real
        # 501 itself names the launcher path, so it matches as before; 909 is not a program.
        assert not any("909" in m for m in said), said


# ---- a read that fails, is missing or times out ----
for _tool in ("ps", "pkill", "launchctl print"):
    for _how in ("missing", "hangs"):
        @case(f"{_tool} {_how}: stop then start still starts")
        def _(tool=_tool, how=_how):
            starts_again(broken={tool: how})


@case("0xff in launchctl print while waiting: stop then start still starts")
def _():
    starts_again(printed=b"environment = \xff\n", loaded=True)


@case("0xff in launchctl print: status still reports the job loaded")
def _():
    assert status(printed=b"environment = \xff\n", loaded=True)["loaded"] is True


@case("launchctl print hangs: status reports, loaded unknown")
def _():
    s = status(broken={"launchctl print": "hangs"})
    assert s["installed"] is True and s["loaded"] is None, s


@case("ps hangs: status reports, with no stale launcher claimed")
def _():
    assert status(broken={"ps": "hangs"})["stale_launchers"] == []


def waits(tool):
    """A read that fails says nothing about the job or launcher: keep waiting out the window."""
    naps = []
    with faked(broken={tool: "missing"}):
        ar.stop_running(ar.APP_LABEL, wait=0.05, sleep=naps.append)
    assert naps, f"an unreadable {tool} was taken for 'gone'"


@case("ps unreadable: stop waits instead of assuming the launcher exited")
def _():
    waits("ps")


@case("ps exits 1: stop waits instead of assuming the launcher exited")
def _():
    naps = []
    with faked(broken={"ps": "exits 1"}):
        ar.stop_running(ar.APP_LABEL, wait=0.05, sleep=naps.append)
    assert naps, "a failed ps was taken for 'no launcher'"


@case("launchctl print unreadable: stop waits instead of assuming the job is gone")
def _():
    waits("launchctl print")


if FAILED:
    print(f"{len(FAILED)} case(s) failed")
    sys.exit(1)
print("all cases passed")
