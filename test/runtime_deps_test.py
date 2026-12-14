#!/usr/bin/env python3
"""Every third-party import in lib/ has a way onto an installed whosaid (GitHub issue #289).

Run: python3 test/runtime_deps_test.py   (stdlib only)

v1.70.3 shipped `drafts arrived`, which imports websockets, with websockets only in the `test`
dependency group: a PyPI install crashed with ModuleNotFoundError. This scans every import in lib/
(lazy and try/except-guarded ones included, since a guarded import with no fallback still crashes)
and fails on any top-level module that is not stdlib, not a lib/ module, and not covered by one of:
  * a [project] dependency (DIRECT maps a distribution to the import names it provides),
  * a module a declared dependency brings with it (VIA, checked against [project] dependencies),
  * a [project.optional-dependencies] extra (EXTRA, checked against pyproject),
  * a listed reason (OTHER: vendored, or a backport behind a working fallback).
"""

import ast
import re
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "lib"

DIRECT = {  # distribution -> import names
    "mlx-whisper": {"mlx_whisper"},
    "mcp": {"mcp"},
    "numpy": {"numpy"},
    "sherpa-onnx": {"sherpa_onnx"},
    "websockets": {"websockets"},
}
VIA = {  # import name -> the declared distribution that requires it
    "anyio": "mcp",
    "pydantic": "mcp",
    "huggingface_hub": "mlx-whisper",
    "mlx": "mlx-whisper",
}
EXTRA = {"parakeet_mlx": "parakeet"}  # import name -> extra
OTHER = {
    "ccl_chromium_reader": "vendored in lib/vendor",
    "ccl_simplesnappy": "vendored in lib/vendor",
    "tomli": "backport tried only when tomllib is missing; wsconfig.py falls back to None",
}


def dist_name(req: str) -> str:
    return re.split(r"[\s<>=!~\[;(]", req.strip(), maxsplit=1)[0].lower().replace("_", "-")


def third_party_imports() -> dict[str, list[str]]:
    local = {p.stem for p in LIB.rglob("*.py")} | {p.name for p in LIB.rglob("*") if p.is_dir()}
    found: dict[str, list[str]] = {}
    for f in sorted(LIB.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"), str(f))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                top = name.split(".")[0]
                if top in sys.stdlib_module_names or top in local or top == "__future__":
                    continue
                found.setdefault(top, []).append(f"{f.relative_to(ROOT)}:{node.lineno}")
    return found


class RuntimeDeps(unittest.TestCase):
    def setUp(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.deps = {dist_name(d) for d in project["dependencies"]}
        self.extras = set(project.get("optional-dependencies", {}))

    def test_every_third_party_import_has_an_install_path(self):
        covered = {n for dist, names in DIRECT.items() if dist in self.deps for n in names}
        covered |= {n for n, dist in VIA.items() if dist in self.deps}
        covered |= {n for n, extra in EXTRA.items() if extra in self.extras}
        covered |= set(OTHER)
        missing = {m: where for m, where in third_party_imports().items() if m not in covered}
        self.assertEqual(missing, {}, "imported by lib/ but not in [project] dependencies (or an extra or a "
                                      "listed reason); a PyPI install raises ModuleNotFoundError there")

    def test_websockets_is_a_runtime_dependency(self):
        """#289: drafts arrived imports it in-process."""
        self.assertIn("websockets", self.deps)

    def test_the_scan_sees_guarded_lazy_imports(self):
        """The check must see the import that broke: inside a function, under try/except ImportError."""
        self.assertTrue(any(w.startswith("lib/drafts_arrived.py:")
                            for w in third_party_imports().get("websockets", [])))

    def test_tables_name_real_dependencies(self):
        for name, dist in VIA.items():
            self.assertIn(dist, self.deps, f"{name} rides on {dist}, which is no longer a dependency")
        for name, extra in EXTRA.items():
            self.assertIn(extra, self.extras, f"{name} needs extra {extra}, which pyproject no longer has")


if __name__ == "__main__":
    unittest.main()
