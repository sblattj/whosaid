#!/usr/bin/env python3
"""One encoder pass per window with word times on, and no torch in the speech-to-text environment.

Run: python3 test/encoder_reuse_test.py
With the real mlx-whisper too (Mac):
     uv run --with-requirements lib/transcribe_mlx.py python test/encoder_reuse_test.py

If RealPackage fails after an mlx-whisper bump: compare the four files in encoder_reuse.FILES with
the last checked release. transcribe() must still pass one and the same mel object to model.decode()
and to add_word_timestamps(), find_alignment() must use it only for forward_with_cross_qk(), and
decode() must still return the encoder output as audio_features. Then add the new fingerprint.
"""
import contextlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import encoder_reuse  # noqa: E402

HELPER = ROOT / "lib" / "transcribe_mlx.py"
PIN = re.search(r'^# dependencies = \["(mlx-whisper==([0-9.]+))"\]$', HELPER.read_text(), re.M)


class Mel:
    """An array stand-in: a shape and what it holds. mel[None, :] adds a batch dimension."""
    def __init__(self, shape, holds):
        self.shape, self.holds, self.ndim = shape, holds, len(shape)

    def __getitem__(self, _):
        return Mel((1, *self.shape), self.holds)


def fake_package(folder: Path) -> dict:
    """mlx_whisper with the call shape of 0.4.3 and an encoder that counts its calls."""
    pkg = types.ModuleType("mlx_whisper")
    pkg.__file__ = str(folder / "__init__.py")
    pkg.__path__ = [str(folder)]
    whisper, timing = types.ModuleType("mlx_whisper.whisper"), types.ModuleType("mlx_whisper.timing")

    class Whisper:
        dims = types.SimpleNamespace(n_audio_ctx=1500, n_audio_state=1280)

        def __init__(self):
            self.encoded = []

        def encoder(self, mel):
            self.encoded.append(mel.holds)
            return Mel((*mel.shape[:-2], 1500, 1280), f"features of {mel.holds}")

        def decoder(self, tokens, features):
            return f"logits {features.holds}", None, f"qk {features.holds}"

        def decode(self, mel, options=None):
            return types.SimpleNamespace(audio_features=self.encoder(mel))

        def forward_with_cross_qk(self, mel, tokens):
            logits, _, qk = self.decoder(tokens, self.encoder(mel))
            return logits, qk

    timing.find_alignment = lambda model, tokenizer, text_tokens, mel, num_frames: \
        model.forward_with_cross_qk(mel[None, :], text_tokens) if text_tokens else []
    whisper.Whisper, pkg.whisper, pkg.timing = Whisper, whisper, timing
    return {"mlx_whisper": pkg, "mlx_whisper.whisper": whisper, "mlx_whisper.timing": timing}


class Counts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        for f in encoder_reuse.FILES:
            (folder / f).write_text(f)
        self.mods = fake_package(folder)
        for p in (mock.patch.dict(sys.modules, self.mods),
                  mock.patch.dict(encoder_reuse.CHECKED, {encoder_reuse.fingerprint(folder): "test"})):
            p.start()
            self.addCleanup(p.stop)
        self.folder = folder
        self.model = self.mods["mlx_whisper.whisper"].Whisper()

    def window(self, name, tokens=(1,), decodes=1):
        mel = Mel((3000, 128), name)
        for _ in range(decodes):
            self.model.decode(mel, None)
        return self.align(mel, tokens)

    def align(self, mel, tokens=(1,)):
        return self.mods["mlx_whisper.timing"].find_alignment(self.model, None, list(tokens), mel, 3000)

    def test_one_pass_per_window_same_numbers(self):
        stock = [self.window(n) for n in "ab"]
        self.assertEqual(self.model.encoded, ["a", "a", "b", "b"])  # the slow way this replaces
        self.model.encoded.clear()
        self.assertTrue(encoder_reuse.install())
        self.assertEqual([self.window(n) for n in "ab"], stock)
        self.assertEqual(self.model.encoded, ["a", "b"])

    def test_install_twice_wraps_once(self):
        encoder_reuse.install()
        align = self.mods["mlx_whisper.timing"].find_alignment
        self.assertTrue(encoder_reuse.install())
        self.assertIs(self.mods["mlx_whisper.timing"].find_alignment, align)

    def test_never_another_windows_output(self):
        encoder_reuse.install()
        self.model.decode(Mel((3000, 128), "a"), None)
        self.assertEqual(self.align(Mel((3000, 128), "b")), ("logits features of b", "qk features of b"))
        self.assertEqual(self.model.encoded, ["a", "b"])

    def test_retries_and_windows_without_text(self):
        encoder_reuse.install()
        self.window("a", decodes=3)  # temperature retries: one pass each, none for the word times
        self.assertEqual(self.window("b", tokens=()), [])
        self.assertEqual(self.window("c"), ("logits features of c", "qk features of c"))
        self.assertEqual(self.model.encoded, ["a", "a", "a", "b", "c"])

    def test_unknown_release_warns_and_stays_stock(self):
        (self.folder / "timing.py").write_text("changed upstream")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertFalse(encoder_reuse.install())
        self.assertIn("WARNING", err.getvalue())
        self.window("a")
        self.assertEqual(self.model.encoded, ["a", "a"])

    def test_release_without_the_patched_function_warns_too(self):
        (self.folder / "timing.py").write_text("changed upstream")
        del self.mods["mlx_whisper.timing"].find_alignment
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(encoder_reuse.install())

    def test_live_turns_it_on_for_word_times_only(self):
        import live
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(encoder_reuse, "install") as install:
            live.whisper_transcriber(str(self.folder))
            install.assert_not_called()
            live.whisper_transcriber(str(self.folder), words=True)
            install.assert_called_once_with()


@unittest.skipUnless(importlib.util.find_spec("mlx_whisper"), "needs the real mlx-whisper")
class RealPackage(unittest.TestCase):
    def test_installed_release_is_a_checked_one(self):
        folder = Path(importlib.util.find_spec("mlx_whisper").origin).parent
        self.assertIn(encoder_reuse.fingerprint(folder), encoder_reuse.CHECKED)

    def test_runs_without_loading_torch(self):  # true with torch installed too (PyPI on a Mac)
        code = "import sys, mlx_whisper, mlx_whisper.timing; sys.exit('torch' in sys.modules)"
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 0)


class Environment(unittest.TestCase):
    def test_pin_is_checked_and_the_same_everywhere(self):
        self.assertTrue(PIN, "lib/transcribe_mlx.py's header must pin mlx-whisper")
        self.assertIn(PIN.group(2), encoder_reuse.CHECKED.values())
        self.assertEqual(re.findall(r"mlx-whisper==[0-9.]+", (ROOT / "lib/mlx_env.sh").read_text()), [PIN.group(1)])

    def test_nothing_else_asks_uv_for_mlx_whisper(self):
        for f in ("whosaid", "bootstrap.sh"):
            text = (ROOT / f).read_text()
            self.assertNotRegex(text, r"--with[ =][\"']?mlx-whisper", f"{f}: a plain --with brings torch back")
            self.assertIn('"${MLX_ENV[@]}"', text)
        self.assertIn("\nMLX_ENV=()", (ROOT / "whosaid").read_text(), "a caller's MLX_ENV must not reach uv")

    def flags(self, version, repo="/r"):
        with tempfile.TemporaryDirectory() as d:
            uv = Path(d) / "uv"
            uv.write_text(f"#!/bin/sh\necho '{version}'\n")
            uv.chmod(0o755)
            r = subprocess.run(["/bin/bash", "-euc", 'PATH="$1:$PATH"; REPO_DIR=$3; source "$2"; echo "${MLX_ENV[@]}"',
                                "-", d, str(ROOT / "lib/mlx_env.sh"), repo], capture_output=True, text=True, check=True)
        return r.stdout.strip(), r.stderr

    def test_flags_per_uv_version(self):
        for v in ("uv 0.9.0", "uv 0.12.17 (Homebrew 2026-09-18)", "uv 1.0.0", ""):
            self.assertEqual(self.flags(v), ("--with-requirements /r/lib/transcribe_mlx.py", ""), v)
        for v in ("uv 0.8.24 (abc 2025-10-06)", "uv 0.5.0"):
            out, err = self.flags(v)
            self.assertEqual(out, f"--with {PIN.group(1)}", v)
            self.assertIn("torch", err)
        self.assertEqual(self.flags("uv 0.12.17", "/a,b")[0], f"--with {PIN.group(1)}")  # uv splits at a comma

    @unittest.skipUnless(shutil.which("uv"), "uv not on PATH")
    def test_resolved_without_torch(self):
        r = subprocess.run(["uv", "pip", "compile", str(HELPER), "--python-platform", "aarch64-apple-darwin",
                            "--python-version", "3.12", "--quiet", "--no-header", "--no-annotate"],
                           capture_output=True, text=True, timeout=300)
        if r.returncode and re.search(r"error sending request|dns error|Could not connect|network|offline", r.stderr, re.I):
            self.skipTest(f"package index unreachable: {r.stderr.strip()[:200]}")
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        names = {line.split("==")[0] for line in r.stdout.splitlines() if "==" in line}
        self.assertIn("mlx-whisper", names)
        self.assertNotIn("torch", names)


if __name__ == "__main__":
    unittest.main()
