"""Import this first in every test that loads the drafts code: nothing such a test starts can reach a real Teams,
a real browser, or the real drafts.

The stagers find Teams by port, and fall back from the desktop app (9333) to the browser on 9222. A test that
forgets its fake would drive whatever answers there. So every default port points at a closed one here, and HOME and
the drafts folder are scratch folders. A test that wants a fake still names the fake's port itself."""

import atexit
import os
import shutil
import socket
import tempfile
from pathlib import Path

CLOSED_PORT = "9"
REAL_HOME = Path.home()  # for a test that checks the real files were left alone

with socket.socket() as s:
    s.settimeout(2)
    if s.connect_ex(("127.0.0.1", int(CLOSED_PORT))) == 0:
        raise SystemExit(f"port {CLOSED_PORT} is open on this machine: the draft tests need it closed")

# uv, and the jsdom folder, stay where they are; only what the code under test writes moves
os.environ.setdefault("UV_CACHE_DIR", str(REAL_HOME / ".cache" / "uv"))
os.environ.setdefault("UV_PYTHON_INSTALL_DIR", str(REAL_HOME / ".local" / "share" / "uv" / "python"))
os.environ.setdefault("WHOSAID_TEST_JSDOM_DIR", str(REAL_HOME / ".cache" / "whosaid-test-jsdom"))

SCRATCH = Path(tempfile.mkdtemp(prefix="whosaid-test-home-"))
atexit.register(shutil.rmtree, SCRATCH, ignore_errors=True)
os.environ.update({
    "HOME": str(SCRATCH),
    "WHOSAID_DRAFTS_DIR": str(SCRATCH / ".drafts"),
    "WHOSAID_TEAMS_RELAUNCH": "0",  # Q849: no test may start or quit the real Teams app
    "WHOSAID_TEAMS_CDP_PORT": CLOSED_PORT,
    "WHOSAID_BROWSER_CDP_PORT": CLOSED_PORT,  # where the stagers go when the app does not answer
    "WHOSAID_CDP_PORT": CLOSED_PORT,
    "CDP_BASE": f"http://127.0.0.1:{CLOSED_PORT}",
})
