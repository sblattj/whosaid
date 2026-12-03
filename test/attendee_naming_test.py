#!/usr/bin/env python3
"""
Calendar attendees narrow voice candidates and turn low-confidence matches into
suggestions, never names (issue #260).

Synthetic voiceprints only (no models, no audio, no real calendar):
  * a registry voice that is NOT a meeting attendee can't claim a cluster at the
    ordinary ref threshold; it needs the strict absorb bar.
  * an attendee voice still names its cluster at the ordinary threshold.
  * an anonymous cluster gets a suggestion (the attendee without a placed voice),
    and its turns keep SPEAKER_NN in the transcript; the cards and header show it.
  * the calendar lookup picks the event the recording falls in.

Run:
    uv run --with numpy python test/attendee_naming_test.py
"""

import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR / "lib"))

import diarize_sherpa as d  # noqa: E402

CHECKS = 0


def check(cond: bool, msg: str) -> None:
    global CHECKS
    assert cond, msg
    CHECKS += 1


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


def at_cosine(rng, base, s, dim=192):
    """A unit vector at exactly cosine `s` from unit `base`."""
    r = rng.standard_normal(dim)
    r = unit(r - np.dot(r, base) * base)
    return unit(s * base + np.sqrt(1 - s * s) * r)


def world():
    rng = np.random.default_rng(260)
    alice = unit(rng.standard_normal(192))   # the owner, enrolled
    carol = unit(rng.standard_normal(192))   # enrolled, NOT invited
    clusters = {
        "SPEAKER_00": at_cosine(rng, alice, 0.95),  # Alice
        "SPEAKER_01": at_cosine(rng, carol, 0.55),  # Bob (not enrolled), sounds a bit like Carol
    }
    registry = [{"name": "Alice_Liddell", "embedding": alice.tolist()},
                {"name": "Carol_Danvers", "embedding": carol.tolist()}]
    return clusters, registry


def test_without_attendees_the_old_behavior_names_a_stranger():
    # Sanity on the setup: with no calendar, Carol takes Bob's cluster at 0.55 >= 0.50.
    clusters, registry = world()
    names = {sp: sp for sp in clusters}
    d.name_clusters(clusters, 0.50, 0.85, registry, [], names)
    check(names["SPEAKER_00"] == "Alice_Liddell", f"00 should be Alice, got {names}")
    check(names["SPEAKER_01"] == "Carol_Danvers", f"setup: Carol should win without attendees, got {names}")


def test_non_attendee_voice_is_refused_at_ref_threshold():
    clusters, registry = world()
    names = {sp: sp for sp in clusters}
    report: list = []
    d.name_clusters(clusters, 0.50, 0.85, registry, [], names, report=report,
                    attendees=["Alice Liddell", "Bob Builder"])
    check(names["SPEAKER_00"] == "Alice_Liddell", f"attendee Alice still named, got {names}")
    check(names["SPEAKER_01"] == "SPEAKER_01", f"non-attendee Carol must not name 01, got {names}")
    carol = [m for m in report if m["name"] == "Carol_Danvers" and m["cluster"] == "SPEAKER_01"]
    check(carol and not any(m["matched"] for m in carol), f"Carol's record must be unmatched: {carol}")
    check(any(m.get("attendee") is False for m in carol), f"record says Carol is not an attendee: {carol}")


def test_non_attendee_voice_still_names_on_a_strong_match():
    # A calendar can miss someone who joined ad hoc: a near-certain voice match still names.
    rng = np.random.default_rng(7)
    alice = unit(rng.standard_normal(192))
    carol = unit(rng.standard_normal(192))
    clusters = {"SPEAKER_00": at_cosine(rng, alice, 0.95), "SPEAKER_01": at_cosine(rng, carol, 0.93)}
    registry = [{"name": "Alice_Liddell", "embedding": alice.tolist()},
                {"name": "Carol_Danvers", "embedding": carol.tolist()}]
    names = {sp: sp for sp in clusters}
    d.name_clusters(clusters, 0.50, 0.85, registry, [], names, attendees=["Alice Liddell", "Bob Builder"])
    check(names["SPEAKER_01"] == "Carol_Danvers", f"0.93 is strong enough for a non-attendee, got {names}")


def test_unplaced_attendee_becomes_a_suggestion_not_a_name():
    clusters, registry = world()
    names = {sp: sp for sp in clusters}
    attendees = ["Alice Liddell", "Bob Builder"]
    d.name_clusters(clusters, 0.50, 0.85, registry, [], names, attendees=attendees)
    sugg = d.suggest_names(names, clusters, registry, attendees, counted=list(clusters))
    check(names["SPEAKER_01"] == "SPEAKER_01", "a suggestion never renames the cluster")
    check(set(sugg) == {"SPEAKER_01"}, f"only the anonymous cluster gets a suggestion: {sugg}")
    check(sugg["SPEAKER_01"]["name"] == "Bob_Builder", f"suggest the unplaced attendee: {sugg}")
    check("attendee" in sugg["SPEAKER_01"]["why"], f"the why mentions the calendar: {sugg}")


def test_two_unplaced_unenrolled_attendees_list_candidates_without_picking():
    clusters, registry = world()
    names = {sp: sp for sp in clusters}
    attendees = ["Alice Liddell", "Bob Builder", "Dana Scully"]
    d.name_clusters(clusters, 0.50, 0.85, registry, [], names, attendees=attendees)
    sugg = d.suggest_names(names, clusters, registry, attendees, counted=list(clusters))
    s = sugg["SPEAKER_01"]
    check(s["name"] is None, f"two equal candidates: no single pick: {s}")
    check(s["candidates"] == ["Bob_Builder", "Dana_Scully"], f"both listed: {s}")


def test_no_attendees_no_suggestions():
    clusters, registry = world()
    names = {sp: sp for sp in clusters}
    d.name_clusters(clusters, 0.50, 0.85, registry[:1], [], names)
    check(d.suggest_names(names, clusters, registry[:1], None, counted=list(clusters)) == {},
          "no calendar, no guesses")


def test_render_shows_the_suggestion_and_keeps_the_label():
    names = {"SPEAKER_00": "Alice_Liddell", "SPEAKER_01": "SPEAKER_01"}
    segs = [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00"},
            {"start": 5.0, "end": 10.0, "speaker": "SPEAKER_01"}]
    turns = [("SPEAKER_00", 0.0, ["hello there how are you today"]),
             ("SPEAKER_01", 5.0, ["fine thanks the build is green now"])]
    sugg = {"SPEAKER_01": {"name": "Bob_Builder", "candidates": ["Bob_Builder"],
                           "why": "the only calendar attendee without a placed voice"}}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        d.render_outputs(out, "t", segs, ["SPEAKER_00", "SPEAKER_01"], names, turns, 3, "test",
                         suggestions=sugg, attendees=["Alice_Liddell", "Bob_Builder"])
        txt = (out / "t.speakers.txt").read_text()
        cards = (out / "t.speaker-cards.txt").read_text()
    check("# Attendees (calendar): Alice_Liddell, Bob_Builder" in txt, txt)
    check("SPEAKER_01 -> Bob_Builder?" in txt, f"header carries the suggestion: {txt}")
    check("] SPEAKER_01: fine thanks" in txt, "turns keep SPEAKER_NN")
    check("Bob_Builder:" not in txt, "the suggestion never labels a turn")
    check("SPEAKER_01  (UNIDENTIFIED; suggested: Bob_Builder?" in cards, cards)


def test_calendar_event_lookup_picks_the_covering_event():
    def ms(h, m):
        return int(datetime(2026, 1, 5, h, m, tzinfo=timezone.utc).timestamp() * 1000)
    events = [
        {"subject": "standup", "start_ms": ms(9, 0), "end_ms": ms(9, 15), "cancelled": False,
         "organizer": "Alice Liddell", "attendees": [{"name": "Alice Liddell"}, {"name": "Eve Polastri"}]},
        {"subject": "1:1", "start_ms": ms(10, 0), "end_ms": ms(10, 25), "cancelled": False,
         "organizer": "Bob Builder", "attendees": [{"name": "Bob Builder"}, {"name": "Alice Liddell"}]},
        {"subject": "gone", "start_ms": ms(10, 0), "end_ms": ms(11, 0), "cancelled": True,
         "organizer": "Frank Castle", "attendees": [{"name": "Frank Castle"}]},
    ]
    got = d.attendees_at(events, ms(10, 0) + 58_000)
    check(got == ["Bob Builder", "Alice Liddell"], f"the 1:1, organizer included once, cancelled skipped: {got}")
    check(d.attendees_at(events, ms(13, 0)) is None, "no event covers 13:00")
    check(d.recording_time_ms("/x/20260105T100058Z-teams.m4a") == ms(10, 0) + 58_000,
          "UTC stamp in the file name")


def main() -> int:
    tests = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"PASS attendee_naming_test: {len(tests)} tests, {CHECKS} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
