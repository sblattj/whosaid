#!/usr/bin/env python3
"""
Offline test for #248: the synthetic release gate's corpus fingerprint depends only on the
corpus, never on the --state directory it was built in.

Before the fix, realistic.py wrote each blend speaker's enrolled_clip as an absolute path
(inside the <set>.tmp dir the build is renamed from), and release_gate hashed truth.json raw,
so the same corpus built under two --state dirs got two fingerprints and the gate refused to
run anywhere but the default path. This test plants the same tiny corpus (index.json,
truth.json, audio.wav per meeting, in SETS layout) under two state dirs, with absolute
enrolled_clip paths in the old style, and calls build_corpus on each (a built set is reused,
so nothing renders). The fingerprints must match each other and the meeting-relative form's.
It also checks that run.py finds an enrolled clip from each form: meeting-relative
(realistic.py now), pool-relative (build.py) and an old absolute path into a renamed .tmp dir.

Run: python3 test/release_gate_fingerprint_test.py
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "test", "diarize_eval"))
import release_gate as g  # noqa: E402
import run as runpy_eval  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)


def plant(state, pool, style):
    """The same 1-meeting-per-set corpus under state/corpus/<pool fp>; style: abs | rel."""
    root = os.path.join(state, "corpus", g.sha_file(pool)[:12])
    for s in g.SETS:
        mid = "m-%s-000" % s["set"]
        d = os.path.join(root, s["set"], mid)
        os.makedirs(os.path.join(d, "enroll"), exist_ok=True)
        with open(os.path.join(d, "audio.wav"), "wb") as f:
            f.write(b"RIFF" + b"\0" * 40)
        with open(os.path.join(d, "enroll", "v1.wav"), "wb") as f:
            f.write(b"clip")
        if s["tool"] == "build":
            clip = "voices/v1/enroll.wav"  # build.py: pool-relative
        elif style == "abs":  # the old realistic.py: absolute, inside the <set>.tmp build dir
            clip = os.path.join(root, s["set"] + ".tmp", mid, "enroll", "v1.wav")
        else:
            clip = "enroll/v1.wav"
        truth = {"schema": 1, "id": mid, "seed": 1, "speakers": [{"name": "A", "voice": "v1", "enrolled_clip": clip}],
                 "turns": [{"speaker": "A", "start": 0.0, "end": 1.0, "text": "hi"}]}
        with open(os.path.join(d, "truth.json"), "w") as f:
            json.dump(truth, f, indent=1)
        with open(os.path.join(root, s["set"], "index.json"), "w") as f:
            json.dump({"meetings": [{"id": mid}]}, f)
    return root


def test_fingerprint_ignores_state_dir():
    with tempfile.TemporaryDirectory() as td:
        pool = os.path.join(td, "pool.json")
        with open(pool, "w") as f:
            f.write('{"voices": {}}')
        fps = {}
        for name, style in (("state-one", "abs"), ("somewhere/else/state-two", "abs"), ("state-rel", "rel")):
            st = os.path.join(td, name)
            plant(st, pool, style)
            _, _, fp, meetings = g.build_corpus(st, pool)
            fps[name] = fp
            check(len(meetings) == len(g.SETS), f"{name}: one meeting per set read back")
        check(fps["state-one"] == fps["somewhere/else/state-two"],
              f"same corpus, two --state dirs: one fingerprint ({fps['state-one'][:12]} vs "
              f"{fps['somewhere/else/state-two'][:12]})")
        check(fps["state-one"] == fps["state-rel"], "old absolute paths and the meeting-relative form hash the same")


def test_fingerprint_still_sees_changes():
    with tempfile.TemporaryDirectory() as td:
        pool = os.path.join(td, "pool.json")
        with open(pool, "w") as f:
            f.write('{"voices": {}}')
        a = os.path.join(td, "a")
        root = plant(a, pool, "rel")
        before = g.build_corpus(a, pool)[2]
        tp = os.path.join(root, g.SETS[-1]["set"], "m-%s-000" % g.SETS[-1]["set"], "truth.json")
        with open(tp) as f:
            t = json.load(f)
        t["turns"][0]["end"] = 1.5
        with open(tp, "w") as f:
            json.dump(t, f)
        check(g.build_corpus(a, pool)[2] != before, "a changed turn changes the fingerprint")
        t["speakers"][0]["enrolled_clip"] = "enroll/v2.wav"
        with open(tp, "w") as f:
            json.dump(t, f)
        check(g.build_corpus(a, pool)[2] != before, "a different enrolled clip changes the fingerprint")


def test_run_py_finds_the_clip():
    with tempfile.TemporaryDirectory() as td:
        pool_root = os.path.join(td, "pool")
        mdir = os.path.join(td, "blend", "m1")
        os.makedirs(os.path.join(mdir, "enroll"))
        os.makedirs(os.path.join(pool_root, "voices", "v1"))
        local = os.path.join(mdir, "enroll", "v1.wav")
        pooled = os.path.join(pool_root, "voices", "v1", "enroll.wav")
        for p in (local, pooled):
            open(p, "wb").close()
        f = runpy_eval.enrolled_clip_path
        check(f("enroll/v1.wav", mdir, pool_root) == local, "meeting-relative clip: the meeting's enroll/")
        check(f("voices/v1/enroll.wav", mdir, pool_root) == pooled, "pool-relative clip: the pool")
        stale = os.path.join(td, "blend.tmp", "m1", "enroll", "v1.wav")
        check(f(stale, mdir, pool_root) == local, "an old absolute path into a renamed .tmp dir: the meeting's copy")
        check(f(local, mdir, pool_root) == local, "an absolute path that exists is used as is")


if __name__ == "__main__":
    for t in (test_fingerprint_ignores_state_dir, test_fingerprint_still_sees_changes, test_run_py_finds_the_clip):
        t()
        print(f"ok {t.__name__}")
    print(f"PASS release_gate_fingerprint_test: {CHECKS} checks")
