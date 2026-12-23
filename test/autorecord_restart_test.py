#!/usr/bin/env python3
"""
Offline test for the recorder's stop-then-start path: setup checks and stages the new
job file before it stops the old recorder, and a read of the program list or of launchctl
may go wrong: a byte that is not UTF-8 in some program's command line,
odd line-break characters, a missing tool or one that hangs. launchctl, ps and pkill
are fakes, and anything else is refused, so nothing real is touched.

Run: python3 test/autorecord_restart_test.py
"""
import contextlib
import io
import os
import plistlib
import resource
import signal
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
        self.calls, self.argvs = [], []

    def __call__(self, argv, **kw):
        tool = Path(argv[0]).name
        if tool not in ("launchctl", "ps", "pkill"):
            raise AssertionError(f"refusing to run {argv}")
        name = f"launchctl {argv[1]}" if tool == "launchctl" else tool
        self.calls.append(name)
        self.argvs.append([str(x) for x in argv])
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
        if how == "exits 5":
            rc = 5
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


# ---- setup checks the new job file before it stops the old recorder ----
OLD = b"old job file"
APP_JOB, BROWSER_JOB = ar.plist_path(ar.APP_LABEL), ar.plist_path(ar.LABEL)
BROWSER_ARGV = ["install", "--browser", "--into", str(INTO), "--whosaid", "/bin/true", "--no-open"]
APP_ARGV = ["install", "--app", "com.example.meet", "--into", str(INTO), "--whosaid", "/bin/true", "--no-open"]
SECRET = "hunter2"
BAD = SECRET + "\x01"  # a control character: plistlib cannot write it


def old_job(path=APP_JOB, app=True):
    """Put a readable job file of the given kind in place and return its bytes."""
    args = ar.parse_args(APP_ARGV if app else BROWSER_ARGV)
    data = ar.build_plist(args, APP if app else None)
    data["Label"] = path.stem
    path.write_bytes(plistlib.dumps(data))
    return path.read_bytes()


def install(argv, **kw):
    """Run install over whatever is in LaunchAgents. (rc, fake, what it said)."""
    said = []
    real = ar.ensure_launcher_app, ar.stop_running, sys.platform, ar.log
    ar.ensure_launcher_app = lambda dry: (APP, False)
    stop = real[1]
    ar.stop_running = lambda label=ar.LABEL, **k: stop(label, wait=0.05, sleep=lambda s: None)
    ar.log = said.append
    sys.platform = "darwin"
    try:
        with faked(**kw) as fake:
            rc = ar.cmd_install(ar.parse_args(argv))
    finally:
        ar.ensure_launcher_app, ar.stop_running, sys.platform, ar.log = real
    return rc, fake, "\n".join(said)


def clean():
    for p in ar.LAUNCH_AGENTS.iterdir():
        if p.is_dir():
            p.rmdir()
        else:
            p.chmod(0o600)
            p.unlink()


def untouched(fake):
    assert not [c for c in fake.calls if c in ("launchctl bootout", "launchctl bootstrap", "pkill")], fake.calls


def leftovers(*want):
    have = sorted(p.name for p in ar.LAUNCH_AGENTS.iterdir())
    assert have == sorted(p.name for p in want), have


def refused(argv, setting, job=APP_JOB, app=True, env={}):
    clean()
    before = old_job(job, app)
    os.environ.update(env)  # after the old job is made: it was installed with good values
    try:
        rc, fake, said = install(argv)
    finally:
        for key in env:
            del os.environ[key]
    assert rc != 0, f"install returned {rc}"
    untouched(fake)
    assert job.read_bytes() == before, "the old job file changed"
    leftovers(job)
    assert setting in said, said
    assert SECRET not in said, said


@case("bad --env value: refused by name before anything is stopped")
def _():
    refused(APP_ARGV + ["--env", f"MY_TOKEN={BAD}"], "MY_TOKEN")


@case("non-UTF-8 certificate variable: refused by name before anything is stopped")
def _():
    refused(APP_ARGV, "SSL_CERT_FILE", env={"SSL_CERT_FILE": SECRET + "\udcff"})


@case("bad --target: refused by name before anything is stopped")
def _():
    refused(BROWSER_ARGV + ["--target", BAD], "--target", BROWSER_JOB, app=False)


@case("bad value in a dry run: refused, no traceback")
def _():
    refused(APP_ARGV + ["--env", f"MY_TOKEN={BAD}", "--dry-run"], "MY_TOKEN")


@case("bad value while moving an older app job: the older job stays")
def _():
    refused(APP_ARGV + ["--env", f"MY_TOKEN={BAD}"], "MY_TOKEN", BROWSER_JOB, app=True)


def full_disk(argv, job, app):
    """No file may grow past 100 bytes while install runs, so writing the job file fails."""
    clean()
    before = old_job(job, app)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    was = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (100, hard))
    try:
        rc, fake, _said = install(argv)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, was)
    assert rc != 0, f"install returned {rc}"
    untouched(fake)
    assert job.read_bytes() == before, "the old job file is half written"
    leftovers(job)


@case("job file cannot be written: nothing stopped, old file whole")
def _():
    full_disk(APP_ARGV, APP_JOB, True)


@case("job file cannot be written while moving an older app job: the older job stays")
def _():
    full_disk(APP_ARGV, BROWSER_JOB, True)


@case("LaunchAgents cannot be written: nothing stopped")
def _():
    if os.geteuid() == 0:
        return
    clean()
    before = old_job()
    APP_JOB.chmod(0o400)
    ar.LAUNCH_AGENTS.chmod(0o500)
    try:
        rc, fake, said = install(APP_ARGV)
    finally:
        ar.LAUNCH_AGENTS.chmod(0o755)
    assert rc != 0, f"install returned {rc}"
    untouched(fake)
    assert APP_JOB.read_bytes() == before
    assert str(ar.LAUNCH_AGENTS) in said, said


@case("a folder sits where the job file goes: nothing stopped")
def _():
    clean()
    APP_JOB.mkdir()
    rc, fake, _said = install(APP_ARGV)
    assert rc != 0, f"install returned {rc}"
    untouched(fake)
    leftovers(APP_JOB)


def swap_fails(argv, job, app, **kw):
    """The new file is ready, the old job is stopped, and putting the file in place fails."""
    clean()
    before = old_job(job, app)
    real = os.replace

    def no(*a, **k):
        raise OSError(28, "No space left on device")

    os.replace = no
    try:
        rc, fake, said = install(argv, **kw)
    finally:
        os.replace = real
    assert fake.argvs[fake.calls.index("launchctl bootstrap")][-1] == str(job), fake.argvs
    assert rc != 0, f"install returned {rc}"
    assert job.read_bytes() == before
    leftovers(job)
    assert fake.calls.index("launchctl bootout") < fake.calls.index("launchctl bootstrap"), fake.calls
    return said


@case("new job file cannot be put in place: the old recorder is started again")
def _():
    swap_fails(APP_ARGV, APP_JOB, True)


@case("same, while moving an older app job: the older job is started again")
def _():
    swap_fails(APP_ARGV, BROWSER_JOB, True)


@case("moving an older app job still ends with only the new job file")
def _():
    clean()
    old_job(BROWSER_JOB, app=True)
    rc, fake, _said = install(APP_ARGV)
    assert rc == 0, f"install returned {rc}"
    leftovers(APP_JOB)
    assert "pkill" in fake.calls, fake.calls


@case("browser setup over an older app job still stops the launcher first")
def _():
    clean()
    old_job(BROWSER_JOB, app=True)
    rc, fake, _said = install(BROWSER_ARGV)
    assert rc == 0, f"install returned {rc}"
    assert fake.calls.index("pkill") < fake.calls.index("launchctl bootstrap"), fake.calls


@case("the old recorder cannot be started again either: it says so")
def _():
    said = swap_fails(APP_ARGV, APP_JOB, True, broken={"launchctl bootstrap": "exits 5"})
    assert "could not start" in said, said


@case("first setup and the file cannot be put in place: no claim of an old recorder")
def _():
    clean()
    real = os.replace
    os.replace = lambda *a, **k: (_ for _ in ()).throw(OSError(28, "full"))
    try:
        rc, fake, said = install(APP_ARGV)
    finally:
        os.replace = real
    assert rc != 0 and "old" not in said, said
    assert "launchctl bootstrap" not in fake.calls, fake.calls
    leftovers()


@case("the older job file cannot be removed: the new recorder still starts")
def _():
    clean()
    old_job(BROWSER_JOB, app=True)
    real = Path.unlink

    def no(self, *a, **k):
        if self == BROWSER_JOB:
            raise PermissionError(1, "Operation not permitted")
        return real(self, *a, **k)

    Path.unlink = no
    try:
        rc, fake, said = install(APP_ARGV)
    finally:
        Path.unlink = real
    assert rc == 0 and "launchctl bootstrap" in fake.calls, (rc, fake.calls)
    assert str(BROWSER_JOB) in said, said


for _job, _argv in ((APP_JOB, APP_ARGV), (BROWSER_JOB, BROWSER_ARGV)):
    @case(f"a half-written {_job.stem} job file: setup replaces it")
    def _(job=_job, argv=_argv):
        clean()
        job.write_bytes(plistlib.dumps({"Label": job.stem})[:120])
        rc, _fake, said = install(argv)
        assert rc == 0, f"install returned {rc}"
        assert plistlib.loads(job.read_bytes())["Label"] == job.stem
        assert "pass them again" in said, said


for _name, _ch in (("U+FFFF", "\uffff"), ("U+FFFE", "\ufffe")):
    @case(f"{_name} in --env, which a job file cannot give back: refused")
    def _(ch=_ch):
        refused(APP_ARGV + ["--env", f"MY_TOKEN={SECRET}{ch}"], "MY_TOKEN")


@case("--env without =: refused without showing what was typed")
def _():
    clean()
    try:
        install(APP_ARGV + ["--env", f"MY_TOKEN:{SECRET}"])
    except SystemExit as e:
        assert "KEY=VALUE" in str(e) and SECRET not in str(e), e
    else:
        raise AssertionError("accepted")


@case("a linked job file stays linked and keeps its mode")
def _():
    clean()
    real_file = Path(SCRATCH.name) / "linked.plist"
    real_file.write_bytes(old_job())
    real_file.chmod(0o640)
    APP_JOB.unlink()
    APP_JOB.symlink_to(real_file)
    try:
        rc, _fake, _said = install(APP_ARGV + ["--env", "A=b"])
        assert rc == 0 and APP_JOB.is_symlink(), rc
        assert plistlib.loads(real_file.read_bytes())["EnvironmentVariables"]["A"] == "b"
        assert real_file.stat().st_mode & 0o7777 == 0o640
    finally:
        APP_JOB.unlink()
        real_file.unlink()


@case("backup skips a half-written job file")
def _():
    import backup
    clean()
    WS = Path(SCRATCH.name) / "ws"
    WS.mkdir(exist_ok=True)
    APP_JOB.write_bytes(plistlib.dumps({"Label": "x"})[:120])
    real = backup.launch_agents_dir
    backup.launch_agents_dir = lambda: ar.LAUNCH_AGENTS
    try:
        backup.watcher_snapshot(WS)
    finally:
        backup.launch_agents_dir = real
        clean()


if FAILED:
    print(f"{len(FAILED)} case(s) failed")
    sys.exit(1)
print("all cases passed")
