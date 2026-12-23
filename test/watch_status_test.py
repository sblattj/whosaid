#!/usr/bin/env python3
"""
Offline test for the voice memo watcher's status when `launchctl print` holds an odd
character: a byte that is not UTF-8 or an odd line break, both of which can sit in the
job's environment. launchctl is a fake and anything else is refused.

Run: python3 test/watch_status_test.py
"""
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(os.environ.get("WHOSAID_LIB") or ROOT / "lib")))
import app_state  # noqa: E402
import watch  # noqa: E402

WS = HOME / "meetings"
WS.mkdir()
LABEL = watch.default_label(WS)
assert str(watch.plist_path(LABEL)).startswith(str(HOME)), "LaunchAgents is not in the scratch HOME"
watch.plist_path(LABEL).write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": ["x", "run", "--into", str(WS)]}))

REAL = b"\tstate = not running\n\tlast exit code = 0\n"
CASES = {"a byte that is not UTF-8": b"\tenvironment = {\n\t\tNOTE => \xff\xfe\n\t}\n"}
for name, ch in (("U+2028", "\u2028"), ("U+2029", "\u2029"), ("U+0085", "\x85"), ("form feed", "\x0c"), ("carriage return", "\r")):
    CASES[name] = f"\t\tNOTE => a{ch}state = running{ch}pid = 909{ch}last exit code = 7\n".encode()

FAILED = []
whole = watch.plist_path(LABEL).read_bytes()
watch.plist_path(LABEL).write_bytes(whole[:120])
try:
    assert watch.read_plist(LABEL) is None
    print("ok    watcher reads a half-written job file as absent")
except BaseException as e:
    FAILED.append("half-written")
    print(f"FAIL  watcher reads a half-written job file as absent: {type(e).__name__}: {e}"[:300])
watch.plist_path(LABEL).write_bytes(whole)

for name, odd in CASES.items():
    def fake(argv, odd=odd, **kw):
        if Path(argv[0]).name != "launchctl" or argv[1] != "print":
            raise AssertionError(f"refusing to run {argv}")
        out = REAL + odd
        if kw.get("text"):
            out = out.decode("utf-8", kw.get("errors") or "strict").replace("\r\n", "\n").replace("\r", "\n")
        return subprocess.CompletedProcess(argv, 0, out, "" if kw.get("text") else b"")

    real = subprocess.run
    subprocess.run = fake
    try:
        s = app_state.watch_state(WS)
        got = (s["loaded"], s["running"], s["last_exit_status"])
        assert got == (True, False, 0), got
        assert watch.launchctl_status(LABEL) == (True, None, 0, "not running"), watch.launchctl_status(LABEL)
        print(f"ok    watcher status with {name}")
    except BaseException as e:  # one verdict per case, a crash included
        FAILED.append(name)
        print(f"FAIL  watcher status with {name}: {type(e).__name__}: {e}"[:300])
    finally:
        subprocess.run = real

if FAILED:
    print(f"{len(FAILED)} case(s) failed")
    sys.exit(1)
print("all cases passed")
