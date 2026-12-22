#!/usr/bin/env python3
"""whosaid's PyPI package resolves on Linux, without the Mac-only MLX stack (GitHub issue #313).

Run: python3 test/linux_install_test.py   (stdlib; the resolve checks need uv and the package index)

mlx-whisper (and through it mlx, mlx-metal and torch) and parakeet-mlx only do anything on a Mac:
MLX runs on Apple's Metal GPU. Before the fix they were plain dependencies, so on Linux
`uv pip compile` either failed outright (manylinux_2_17: no mlx wheel) or, on Ubuntu 22.04+
(glibc 2.35+), pulled mlx and torch for nothing. The fix puts `sys_platform == 'darwin'` markers
on them; the Mac resolve stays the same set.

  * static: the Mac-only requirements carry the darwin marker (offline).
  * messages: off a Mac, live, the transcribe helper, the launcher and the MCP transcribe tool
    say MLX is Mac only (sys.platform and uname faked).
  * resolve: uv pip compile for x86_64 and aarch64 Linux (old and new glibc) succeeds and names
    no mlx package; the Apple Silicon resolve still names mlx-whisper and mlx. Skipped when uv
    is missing or the index can't be reached.
"""

import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAC_ONLY = ("mlx-whisper", "parakeet-mlx")
LINUX_TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu",
                 "x86_64-manylinux_2_35", "aarch64-manylinux_2_35")
MAC_TARGET = "aarch64-apple-darwin"
OFFLINE_HINTS = ("Failed to fetch", "dns error", "Could not connect", "failed to lookup address")


def requirements() -> list[str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    reqs = list(project["dependencies"])
    for extra in project.get("optional-dependencies", {}).values():
        reqs += extra
    return reqs


def dist_name(req: str) -> str:
    return re.split(r"[\s<>=!~\[;(]", req.strip(), maxsplit=1)[0].lower().replace("_", "-")


def compile_for(target: str, extras: bool = True) -> subprocess.CompletedProcess:
    cmd = ["uv", "pip", "compile", str(ROOT / "pyproject.toml"), "--python-platform", target,
           "--python-version", "3.12", "--quiet", "--no-header", "--no-annotate"]
    if extras:
        cmd.append("--all-extras")
    return subprocess.run(cmd, capture_output=True, text=True, timeout=300)


def pinned(out: str) -> set[str]:
    return {line.split("==")[0].strip().lower() for line in out.splitlines() if "==" in line}


class MacOnlyMarkers(unittest.TestCase):
    def test_mac_only_requirements_are_marked_darwin(self):
        found = {dist_name(r): r for r in requirements() if dist_name(r) in MAC_ONLY}
        self.assertEqual(set(found), set(MAC_ONLY), "a Mac-only requirement is gone from pyproject")
        for name, req in found.items():
            marker = req.split(";", 1)[1].replace('"', "'").replace(" ", "") if ";" in req else ""
            self.assertIn("sys_platform=='darwin'", marker, f"{name} has no darwin marker: {req!r}")


@unittest.skipUnless(shutil.which("uv"), "uv not on PATH")
class LinuxResolve(unittest.TestCase):
    def run_compile(self, target: str) -> set[str]:
        r = compile_for(target)
        if r.returncode != 0 and any(h in r.stderr for h in OFFLINE_HINTS):
            self.skipTest(f"package index unreachable: {r.stderr.strip()[:200]}")
        self.assertEqual(r.returncode, 0, f"uv pip compile for {target} failed:\n{r.stderr[-1500:]}")
        return pinned(r.stdout)

    def test_linux_targets_resolve_without_mlx(self):
        for target in LINUX_TARGETS:
            with self.subTest(target=target):
                pins = self.run_compile(target)
                self.assertIn("sherpa-onnx", pins)
                self.assertIn("mcp", pins)
                mlx = sorted(p for p in pins if "mlx" in p)
                self.assertEqual(mlx, [], f"{target} resolve pulls Mac-only MLX packages")

    def test_apple_silicon_still_gets_mlx(self):
        pins = self.run_compile(MAC_TARGET)
        for name in ("mlx-whisper", "mlx", "parakeet-mlx"):
            self.assertIn(name, pins)


class MacOnlyMessages(unittest.TestCase):
    """Off a Mac, what needs MLX says so plainly instead of an ImportError."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "lib"))
        import live
        self.live = live
        self.addCleanup(sys.path.remove, str(ROOT / "lib"))

    def test_live_backends_say_mac_only(self):
        with mock.patch.object(sys, "platform", "linux"):
            for make in (lambda: self.live.whisper_transcriber("m"),
                         lambda: self.live.parakeet_transcriber("m")):
                with self.assertRaises(self.live.AsrUnavailable) as cm:
                    make()
                self.assertIn("only on a Mac", str(cm.exception))

    def test_launcher_says_mac_only(self):
        with tempfile.TemporaryDirectory() as d:
            shim = Path(d) / "uname"
            shim.write_text('#!/bin/sh\n[ "$1" = "-s" ] && { echo Linux; exit 0; }\nexec /usr/bin/uname "$@"\n')
            shim.chmod(0o755)
            audio = Path(d) / "a.wav"
            audio.write_bytes(b"")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            for args in (["transcribe", str(audio)], ["live", "--max-hours", "0.001"]):
                with self.subTest(args=args[0]):
                    r = subprocess.run([str(ROOT / "whosaid"), *args], capture_output=True, text=True,
                                       env=env, timeout=60)
                    self.assertEqual(r.returncode, 2, r.stderr)
                    self.assertIn("runs only on a Mac", r.stderr)

    def test_transcribe_helper_says_mac_only(self):
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "a.wav"
            audio.write_bytes(b"")
            code = ("import sys, runpy; sys.platform = 'linux'; "
                    f"sys.argv = ['transcribe_mlx.py', {str(audio)!r}, '--outdir', {d!r}]; "
                    f"runpy.run_path({str(ROOT / 'lib' / 'transcribe_mlx.py')!r}, run_name='__main__')")
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("runs only on a Mac", r.stderr)

    def test_mcp_transcribe_says_mac_only(self):
        try:
            import mcp_server
        except ImportError as err:
            self.skipTest(f"mcp not installed: {err}")
        tool = getattr(mcp_server.whosaid_transcribe, "fn", mcp_server.whosaid_transcribe)
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "a.wav"
            audio.write_bytes(b"")
            # the PyPI package: no launcher to ask
            with mock.patch.object(sys, "platform", "linux"), \
                    mock.patch.object(mcp_server, "WHOSAID", Path(d) / "no-launcher"):
                out = tool(str(audio))
            self.assertFalse(out["ok"])
            self.assertIn("only on a Mac", out["error"])
            # a launcher decides (a faked CLI keeps working off a Mac); its Mac-only line comes through
            cli = Path(d) / "whosaid"
            cli.write_text("#!/bin/sh\necho 'whosaid: ERROR whosaid transcribe needs MLX speech-to-text, "
                           "which runs only on a Mac (Apple Silicon).' >&2\nexit 2\n")
            cli.chmod(0o755)
            with mock.patch.object(sys, "platform", "linux"), mock.patch.object(mcp_server, "WHOSAID", cli):
                out = tool(str(audio), outdir=d)
            self.assertFalse(out["ok"])
            self.assertIn("runs only on a Mac", out["error"])
            # #314: the launcher can use opt-in cloud speech-to-text, so the fix names it
            self.assertEqual(out["fix"], mcp_server._MAC_ONLY_CLI_FIX)


if __name__ == "__main__":
    unittest.main()
