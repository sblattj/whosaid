"""`whosaid` console script of the PyPI package (#256).

The full whosaid CLI is the bash launcher at the repo root (`git clone` + `./bootstrap.sh`); it
needs the checkout (app/, ffbuild/, voices/) and is not in the wheel. Without a `whosaid` script
of its own, `uvx --from whosaid==X whosaid ...` quietly ran whatever `whosaid` came first on
PATH, so a check meant to run the published X ran another install. This script makes that
command run X or fail loudly:

  * `decisions`, `topics`, `drafts` are plain Python modules in the package: they run here, the
    same way the launcher execs lib/<name>.py.
  * `--version` prints the package version.
  * anything else exits 2 and says the full CLI comes from the git install.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

PKG_DIR = str(Path(__file__).resolve().parent)
MODULES = ("decisions", "topics", "drafts")


def _version() -> str:
    from . import __version__  # type: ignore[attr-defined]
    return __version__


def _usage(out) -> None:
    print(f"whosaid {_version()} (PyPI package)\n"
          f"This package runs: whosaid {{{','.join(MODULES)}}} ... and the MCP server (whosaid-mcp).\n"
          "The full CLI (transcribe, live, record, relabel, index, ...) is the git install:\n"
          "  git clone https://github.com/sblattj/whosaid && cd whosaid && ./bootstrap.sh", file=out)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        _usage(sys.stdout)
        return 0
    if args[0] in ("--version", "-V", "version"):
        print(f"whosaid {_version()} (pypi)")
        return 0
    if args[0] in MODULES:
        if PKG_DIR not in sys.path:      # the modules import their siblings flat (import live_insights)
            sys.path.insert(0, PKG_DIR)
        mod = importlib.import_module(f"{__package__}.{args[0]}" if __package__ else args[0])
        return int(mod.main(args[1:]) or 0)
    print(f"whosaid: '{args[0]}' is not in the PyPI package.", file=sys.stderr)
    _usage(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
