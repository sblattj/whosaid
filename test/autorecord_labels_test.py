#!/usr/bin/env python3
"""
Offline test: `autorecord install --app` and `install --browser` each own their
LaunchAgent label, so installing one never overwrites, boots out or kills the
other. An app-mode agent an older whosaid wrote under the browser label is moved
by `install --app`.

Every install runs as a subprocess with HOME in a temp dir and a fake
`launchctl` and `pkill` first on PATH, which log their argv and touch nothing.
The launcher app is stamped up to date, so nothing is built.

Run: python3 test/autorecord_labels_test.py
"""
import json
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("WHOSAID_TEST_ROOT") or Path(__file__).resolve().parent.parent)
SCRIPT = ROOT / "lib" / "autorecord.py"
BROWSER_LABEL = "com.whosaid.autorecord"

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


with tempfile.TemporaryDirectory(dir="/tmp") as d:
    d = Path(d)
    home, bindir, apps = d / "home", d / "bin", d / "apps"
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    bindir.mkdir()
    calls = d / "calls.log"
    for tool in ("launchctl", "pkill"):
        # `launchctl print` says "not loaded" so stop_running does not wait.
        (bindir / tool).write_text(f'#!/bin/bash\necho "{tool} $*" >> "{calls}"\n'
                                   f'[ "$1" = print ] && exit 113\nexit 0\n')
        (bindir / tool).chmod(0o755)
    # A launcher that matches the source: install --app reuses it, no swiftc.
    app = apps / "Whosaid Call Recorder.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir(parents=True)
    (app / "Contents" / "MacOS" / "whosaid-call-recorder").write_text("")
    import hashlib
    src = ROOT / "lib" / "autorecord_launcher.swift"
    (app / "Contents" / "Resources" / "launcher.sha").write_text(
        hashlib.sha256(src.read_bytes()).hexdigest()[:16] + "\n")
    env = dict(os.environ, HOME=str(home), PATH=f"{bindir}:{os.environ['PATH']}",
               WHOSAID_AUTORECORD_APP_DIR=str(apps))

    def cli(*args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                              timeout=60, env=env)

    def logged() -> list[str]:
        return calls.read_text().splitlines() if calls.exists() else []

    def plists() -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(agents.glob("*.plist"))}

    def label_of(name: str) -> str:
        return plistlib.loads((agents / name).read_bytes())["Label"]

    rec_b, rec_a = d / "rec-browser", d / "rec-app"
    browser = ["install", "--browser", "--into", str(rec_b), "--whosaid", "/bin/true", "--no-open"]
    app_mode = ["install", "--app", "com.example.meet", "--into", str(rec_a), "--whosaid", "/bin/true", "--no-open"]

    # 1. The two dry runs print different labels.
    lb = plistlib.loads(cli(*browser, "--dry-run").stdout.encode())["Label"]
    la = plistlib.loads(cli(*app_mode, "--dry-run").stdout.encode())["Label"]
    print(f"dry-run labels: browser={lb} app={la}")
    check(lb == BROWSER_LABEL, f"browser agent keeps {BROWSER_LABEL}: {lb}")
    check(la != lb, f"install --app writes its own label, not the browser agent's: {la}")
    check(not plists() and not logged(), "dry runs write nothing and call nothing")

    # 2. Browser installed, then --app: the browser plist is untouched and not booted out.
    r = cli(*browser)
    check(r.returncode == 0, f"install --browser: {r.stderr}")
    before = plists()
    check(list(before) == [f"{BROWSER_LABEL}.plist"], f"one browser plist: {list(before)}")
    calls.unlink(missing_ok=True)
    r = cli(*app_mode)
    check(r.returncode == 0, f"install --app: {r.stderr}")
    after = plists()
    check(after.get(f"{BROWSER_LABEL}.plist") == before[f"{BROWSER_LABEL}.plist"],
          "install --app leaves the browser plist byte for byte")
    check(len(after) == 2, f"two agents installed side by side: {list(after)}")
    app_name = next(n for n in after if n != f"{BROWSER_LABEL}.plist")
    check(label_of(app_name) == la and app_name == f"{la}.plist", f"app plist {app_name} has Label {la}")
    uid = os.getuid()
    check(f"launchctl bootout gui/{uid}/{BROWSER_LABEL}" not in logged(),
          f"install --app never boots out the browser agent: {logged()}")
    check(f"launchctl bootstrap gui/{uid} {agents / app_name}" in logged(), f"app agent bootstrapped: {logged()}")

    # 3. Reinstalling the browser agent never kills the app agent's launcher.
    calls.unlink(missing_ok=True)
    r = cli(*browser)
    check(r.returncode == 0, f"reinstall --browser: {r.stderr}")
    check(not any(l.startswith("pkill ") for l in logged()), f"install --browser kills no launcher: {logged()}")
    check(f"launchctl bootout gui/{uid}/{la}" not in logged(), f"install --browser leaves the app job: {logged()}")
    check(plists()[app_name] == after[app_name], "install --browser leaves the app plist byte for byte")

    # 4. One folder, two agents: refused, nothing written.
    snap = plists()
    r = cli("install", "--browser", "--into", str(rec_a), "--whosaid", "/bin/true", "--no-open")
    check(r.returncode == 2 and "already records into" in r.stderr, f"same --into refused: {r.returncode} {r.stderr}")
    check(plists() == snap, "a refused install writes nothing")

    # 5. status --json lists both; --into picks the agent.
    s = json.loads(cli("status", "--json").stdout)
    check({a["agent"] for a in s.get("agents") or []} == {BROWSER_LABEL, la}, f"status lists both agents: {s.get('agents')}")
    s = json.loads(cli("status", "--json", "--into", str(rec_a)).stdout)
    check(s["mode"] == "app" and s["agent"] == la, f"status --into picks the app agent: {s.get('agent')}")
    r = cli("status")
    check("also installed" in r.stdout, f"plain status names the other agent: {r.stdout}")

    # 6. uninstall --browser removes only the browser agent; bare uninstall removes the rest.
    r = cli("uninstall", "--browser")
    check(r.returncode == 0 and list(plists()) == [app_name], f"uninstall --browser keeps the app agent: {list(plists())}")
    r = cli("uninstall")
    check(r.returncode == 0 and not plists(), f"uninstall removes every agent: {list(plists())}")

    # 7. An app-mode agent an older whosaid wrote under the browser label moves on install --app.
    legacy = {"Label": BROWSER_LABEL,
              "ProgramArguments": ["/usr/bin/open", "-W", "-g", "-a", str(app), "--args", "/bin/true",
                                   "autorecord", "run", "--into", str(rec_a), "--app", "com.example.meet"],
              "EnvironmentVariables": {"PATH": "/usr/bin", "EXAMPLE_KEEP": "1"}}
    with open(agents / f"{BROWSER_LABEL}.plist", "wb") as fh:
        plistlib.dump(legacy, fh)
    s = json.loads(cli("status", "--json").stdout)
    check(s["mode"] == "app", f"an older app install still reads as app mode: {s.get('mode')}")
    calls.unlink(missing_ok=True)
    r = cli(*app_mode)
    check(r.returncode == 0 and "moved the older app-mode agent" in r.stderr, f"legacy moved: {r.stderr}")
    check(list(plists()) == [app_name], f"only the app label is left: {list(plists())}")
    moved = plistlib.loads((agents / app_name).read_bytes())
    check(moved["EnvironmentVariables"].get("EXAMPLE_KEEP") == "1", "the older agent's env carries over")
    check(f"launchctl bootout gui/{uid}/{BROWSER_LABEL}" in logged(), f"the older job was booted out: {logged()}")

print(f"PASS: autorecord_labels_test ({CHECKS} checks)")
