#!/usr/bin/env python3
"""Cost and right lines of the search, to-do list and chat tools on the made-up workspace.

  uv run --with "mcp[cli]" --with numpy python test/short_answers_eval.py [--json OUT]

Calls the MCP tools with their defaults, so the same file measures any version. Tokens are characters / 4 of the
answer as it goes over the wire (one JSON text, no indent).
"""
from __future__ import annotations

import no_real_teams  # noqa: F401  (first: scratch HOME, closed ports)
import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import short_answers_set as made_up  # noqa: E402


def tokens(answer) -> int:
    return len(json.dumps(answer, ensure_ascii=False, separators=(",", ":"))) // 4


def plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def places(answer: dict, right: list) -> list:
    """The 1-based place of each right line in the hits, None when it is not there."""
    out = []
    for meeting, words in right:
        out.append(next((n for n, h in enumerate(answer.get("hits") or [], 1)
                         if h["meeting"].startswith(meeting) and plain(words) in plain(h["text"])), None))
    return out


def tool_sizes(server) -> dict:
    tools = asyncio.run(server.mcp.list_tools())
    size = {t.name: len(json.dumps(t.model_dump(exclude_none=True, by_alias=True), ensure_ascii=False)) for t in tools}
    listed = server.META_TOOLS + server.GATEWAY_TOOLS
    return {"all": sum(size.values()), "gateway": sum(size[n] for n in listed), "instructions": len(server.SERVER_INSTRUCTIONS),
            **{n: size[n] for n in ("whosaid_search", "whosaid_worklist", "whosaid_teams_live")}}


def measure() -> dict:
    os.environ["WHOSAID_TODAY"] = made_up.TODAY
    import mcp_server as server
    srv, url = made_up.stub_ollama()
    out = {"searches": {}, "tools": tool_sizes(server)}
    with tempfile.TemporaryDirectory(prefix="whosaid-short-") as tmp:
        ws = Path(tmp) / "ws"
        made_up.build(ws, url)
        for s in json.loads(made_up.SEARCHES.read_text())["searches"]:
            t0 = time.perf_counter()
            got = server.whosaid_search(workspace=str(ws), **s["args"])
            assert got.get("ok"), got
            out["searches"][s["id"]] = {"tokens": tokens(got), "hits": len(got["hits"]),
                                        "places": places(got, s["right"]), "seconds": round(time.perf_counter() - t0, 2)}
        got = server.whosaid_worklist(workspace=str(ws))
        assert got.get("ok"), got
        out["worklist"] = {"tokens": tokens(got), "items": len(got["items"]), "total": got["total"],
                           "real_work_in_first_10": sum("(part " in i["text"] for i in got["items"][:10])}
    srv.shutdown()
    out["search_tokens"] = sum(s["tokens"] for s in out["searches"].values())
    out["right_lines"] = sum(len(s["places"]) for s in out["searches"].values())
    out["right_found"] = sum(p is not None for s in out["searches"].values() for p in s["places"])
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", help="also write the numbers here")
    a = ap.parse_args()
    res = measure()
    print(json.dumps(res, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=2) + "\n")
