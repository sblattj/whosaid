#!/usr/bin/env python3
"""whosaid_live_insights / whosaid_live_ask over a synthetic live session."""
import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
import live  # noqa: E402
import mcp_server  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


LINES = [
    ("them", "Morning, let's start with the release plan for the mobile build."),
    ("me", "The mobile build passed the smoke tests yesterday."),
    ("them", "Great, then the release plan needs a date for the mobile build."),
    ("me", "I'll update the release notes and send them to the team today."),
    ("them", "Next, the billing export keeps timing out on large accounts."),
    ("me", "The billing export times out after thirty seconds on large accounts."),
    ("them", "Let's raise the billing export timeout and add paging."),
    ("me", "Maybe we could cache the billing export too?"),
]

with tempfile.TemporaryDirectory() as d:
    into = Path(d)
    out = mcp_server.whosaid_live_insights(recordings=d)
    check(out["ok"] is False and out["hint"], f"no session: ok=false with a hint: {out}")
    out = mcp_server.whosaid_live_ask("billing", recordings=d)
    check(out["ok"] is False and out["hint"], f"ask, no session: {out}")

    jl = into / live.LIVE_DIR / "20261030T150000.jsonl"
    jl.parent.mkdir()
    now = time.time()
    rows = [json.dumps({"meta": {"started": now - 600, "ended": False, "updated": now}})]
    for i, (who, text) in enumerate(LINES):
        t = i * 60
        rows.append(json.dumps({"t": t, "clock": time.strftime("%H:%M:%S", time.localtime(now - 600 + t)),
                                "who": who, "text": text}))
    jl.write_text("\n".join(rows) + "\n")

    out = mcp_server.whosaid_live_insights(recordings=d)
    check(out["ok"] and out["active"] and out["lines"] == len(LINES), f"insights header: {out}")
    check("transcript" not in out and "nodes" not in out, "insights drops the transcript and wordgraph nodes")
    check(out["topics"] and all({"label", "share", "terms", "first", "last"} <= set(t) for t in out["topics"]),
          f"topics shape: {out['topics']}")
    check(all(len(t["first"]) == 8 for t in out["topics"]), "topic clocks are HH:MM:SS")
    check(out["summaries"] and out["summaries"][0]["bullets"], f"summaries: {out['summaries']}")
    kinds = {(n["kind"], n["who"]) for n in out["next_steps"]}
    check(("agreed", "me") in kinds, f"the 'I'll update ... send' line is an agreed next step: {out['next_steps']}")
    check(all(isinstance(n["topic"], str) and n["topic"] for n in out["next_steps"]), "next steps carry a topic label")

    out = mcp_server.whosaid_live_ask("billing export timeout", recordings=d)
    check(out["ok"] and out["matches"], f"ask finds matches: {out}")
    check("billing" in out["matches"][0]["text"].lower() and out["matches"][0]["clock"], "best match is about billing")
    check("t" not in out["matches"][0] and "mode" not in out, "ask returns clock, not raw offsets or mode")
    out = mcp_server.whosaid_live_ask("mobile build", minutes=2, recordings=d)
    check(out["ok"] and not any("mobile" in m["text"].lower() for m in out["matches"]),
          f"minutes limits the search window: {out}")
    check(mcp_server.whosaid_live_ask("  ", recordings=d)["ok"] is False, "empty question refused")
    check(mcp_server.whosaid_live_ask("x", minutes=0, recordings=d)["ok"] is False, "minutes <= 0 refused")

    # ---- whosaid_live(since=cursor) (#187): only newer lines and a new cursor ----
    def write(ents, ended=False):
        live.write_session(jl.with_suffix(".md"), jl, now - 600, list(ents), ended)

    ents = [{"t": float(i * 10), "n": i, "who": "them", "voice": "v1", "name": "Alice", "text": f"point {i}",
             "clock": time.strftime("%H:%M:%S", time.localtime(now - 600 + i * 10))} for i in range(3)]
    write(ents)
    first = mcp_server.whosaid_live(recordings=d)
    check(first["ok"] and first["cursor"] == f"{jl.stem}:n2" and first["lines"] == 3,
          f"a snapshot carries a cursor: {first.get('cursor')}")
    ents[0]["name"] = "Alice"  # the rewrite: names move, two new lines (one in the same second)
    ents += [dict(ents[2], n=3, text="same second", voice="v2", name="Bob"),
             dict(ents[2], n=4, t=40.0, text="later", voice="v2", name="Bob")]
    write(ents)
    nxt = mcp_server.whosaid_live(since=first["cursor"], recordings=d)
    check([t["text"] for t in nxt["turns"]] == ["same second", "later"] and nxt["lines"] == 2,
          f"since=cursor: only the newer lines: {nxt}")
    check(nxt["cursor"] == f"{jl.stem}:n4" and nxt["reset"] is False and "later" in nxt["transcript"]
          and "point 0" not in nxt["transcript"], f"a new cursor, no overlap: {nxt}")
    again = mcp_server.whosaid_live(since=nxt["cursor"], recordings=d)
    check(again["ok"] and again["turns"] == [] and again["cursor"] == nxt["cursor"], f"nothing new: {again}")
    by_t = mcp_server.whosaid_live(since="20", recordings=d)
    check([t["text"] for t in by_t["turns"]] == ["later"], f"since=a bare t: lines after it: {by_t['turns']}")
    bob = mcp_server.whosaid_live(since=first["cursor"], speaker="^bob$", recordings=d)
    check([t["name"] for t in bob["turns"]] == ["Bob", "Bob"], f"speaker filter with since: {bob['turns']}")
    al = mcp_server.whosaid_live(since=first["cursor"], speaker="alice", recordings=d)
    check(al["turns"] == [] and al["cursor"] == nxt["cursor"], "filtered-out lines still move the cursor")
    bad = mcp_server.whosaid_live(since="what", recordings=d)
    check(bad["ok"] is False and bad["hint"], f"a bad cursor: ok=false with a hint: {bad}")
    check(mcp_server.whosaid_live(speaker="(", recordings=d)["ok"] is False, "a bad speaker regex refused")
    newer = into / live.LIVE_DIR / "20261030T160000.jsonl"
    live.write_session(newer.with_suffix(".md"), newer, now, [dict(ents[0], n=0, text="new call")], False)
    nc = mcp_server.whosaid_live(since=nxt["cursor"], recordings=d)
    check(nc["reset"] is True and [t["text"] for t in nc["turns"]] == ["new call"]
          and nc["cursor"] == "20261030T160000:n0", f"a cursor from the previous call: all of the new one: {nc}")

# ---- live explainer writers (#220)
import os  # noqa: E402
os.environ["WHOSAID_EXPLAIN_CLIPBOARD"] = "0"
with tempfile.TemporaryDirectory() as d:
    out = mcp_server.whosaid_live_explain_add("x", recordings=d)
    check(out["ok"] is False and out["hint"], f"explain_add, no session: {out}")
    into = Path(d)
    jl = into / live.LIVE_DIR / "20261116T090000.jsonl"
    jl.parent.mkdir()
    jl.write_text(json.dumps({"meta": {"started": time.time() - 600, "ended": False, "updated": time.time()}}) + "\n")
    out = mcp_server.whosaid_live_explain_add(
        "Paging the export", explain=["Ben wants pages of 500 rows."], from_t="0", to_t="300",
        sketch='<svg viewBox="0 0 100 40"><rect x="5" y="5" width="40" height="30" stroke="currentColor" fill="none"/></svg>',
        claims=[{"who": "Ben", "text": "pages of 500 rows"}], questions=["Is 500 enough?"],
        suggested=["Measure the slowest account first."], recordings=d)
    check(out["ok"] and out["id"] == "001" and Path(out["file"]).is_file(), f"explain_add: {out}")
    bad = mcp_server.whosaid_live_explain_add("y", sketch="<svg><script>1</script></svg>", recordings=d)
    check(bad["ok"] is False and "not allowed" in bad["error"], f"unsafe sketch refused: {bad}")
    cor = mcp_server.whosaid_live_explain_correct("001", before="pages of 500 rows", after="pages of 1000 rows",
                                                  quote="make that a thousand", who="Ben", at="120",
                                                  changes={"claims": [{"who": "Ben", "text": "pages of 1000 rows"}]},
                                                  recordings=d)
    frag = Path(out["file"]).read_text()
    check(cor["ok"] and cor["rev"] == 2 and "<s>pages of 500 rows</s>" in frag and "make that a thousand" in frag,
          f"explain_correct: {cor}")
    check(mcp_server.whosaid_live_explain_correct("042", before="a", after="b", recordings=d)["ok"] is False,
          "unknown id refused")
    rc = mcp_server.whosaid_live_explain_recap(decisions=["Use pages of 1000"], recordings=d)
    check(rc["ok"] and 'id="s-recap"' in (jl.with_name("20261116T090000.explain") / "index.html").read_text(),
          f"explain_recap: {rc}")
    check(mcp_server.whosaid_live_explain_recap(recordings=d)["ok"] is False, "empty recap refused")

# ---- export-items (#227): read-only rows of an ended explainer stem
with tempfile.TemporaryDirectory() as d:
    into = Path(d)
    jl = into / live.LIVE_DIR / "20261116T090000.jsonl"
    jl.parent.mkdir()
    started = time.time() - 600
    jl.write_text(json.dumps({"meta": {"started": started, "ended": False, "updated": time.time()}}) + "\n"
                  + json.dumps({"n": 0, "t": 30.0, "who": "them", "name": "Ana", "clock": "10:00:30",
                                "text": "Can you share the load test numbers by Friday?"}) + "\n")
    mcp_server.whosaid_live_explain_add("Numbers", from_t="0", to_t="120",
                                        asks=[{"who": "Ana", "text": "can you share the load test numbers by Friday?"}],
                                        questions=["Is 500 enough?"], recordings=d)
    live_out = mcp_server.whosaid_live_export_items(session="20261116T090000", recordings=d)
    check(live_out["ok"] is False and "ended" in live_out["error"] and live_out["hint"],
          f"export_items refuses a call still in progress: {live_out}")
    jl.write_text(jl.read_text().replace('"ended": false', '"ended": true'))
    out = mcp_server.whosaid_live_export_items(session="20261116T090000", recordings=d)
    check(out["ok"] and out["stems"] == ["20261116T090000"], f"export_items: {out}")
    ask = [r for r in out["rows"] if r["kind"] == "ask"]
    check(len(ask) == 1 and ask[0]["quote"]["speaker"] == "Ana" and ask[0]["quote"]["clock"] == "10:00:30"
          and ask[0]["owner"] == "me" and ask[0]["sources"][0].endswith(".json:asks[0]"), f"export_items ask row: {ask}")
    check(not (into / live.LIVE_DIR / "20261116T090000.explain" / "items.status.json").exists(),
          "export_items writes no overlay")
    csv_out = mcp_server.whosaid_live_export_items(session="20261116T090000", format="csv", recordings=d)
    check(csv_out["ok"] and csv_out["csv"].splitlines()[0].startswith("id,stem,kind"), f"export_items csv: {csv_out}")
    since = mcp_server.whosaid_live_export_items(since="20261101T000000", recordings=d)
    check(since["ok"] and since["stems"] == ["20261116T090000"], f"export_items since: {since}")
    check(mcp_server.whosaid_live_export_items(recordings=d)["ok"] is False, "export_items needs session or since")

print(f"PASS: mcp_live_tools_test ({CHECKS} checks)")
