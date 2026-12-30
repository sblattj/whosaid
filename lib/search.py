#!/usr/bin/env python3
"""
search.py: full-text and meaning search over a whosaid meeting workspace (issue #14).

Every *.speakers.txt in every immediate subfolder of the workspace (dated or
hand-named, see wsconfig.iter_meetings) is split into speaker turns and indexed
in one SQLite file, <workspace>/_search.db:

  seg   FTS5 (porter unicode61): meeting, source, speaker, t_sec, t_str, line, text
  emb   key -> float32 little-endian unit vector (Ollama embeddings, optional)
  meta  key/value: built_at, embed_model, segments, meetings, speakers, embedded, ...

graph.py owns the entity tables in the same file and reads `seg`; this module
only ever drops or creates seg, emb and meta.

Subcommands (`<ws>` may be omitted anywhere: then $WHOSAID_WORKSPACE, else the
current directory when it holds _workspace.json or whosaid.toml):

  build    <ws> [--no-embed] [--rebuild]
      Rebuild `seg` from the transcripts inside one transaction (readers keep
      seeing the old table until the commit), then embed the segments that
      have no vector yet via Ollama POST /api/embed (search.embed_model,
      default nomic-embed-text). Embedding keys are sha1(meeting|t_str|
      speaker|text), so vectors survive a rebuild and only new turns get
      embedded. Skipped, with a note on stderr and exit 0, when --no-embed,
      search.embed = false in whosaid.toml, or Ollama is not reachable.
      --rebuild drops the vectors too.

  query    <ws> "<query>" [--mode exact|meaning|hybrid] [--speaker S] [--meeting M] [-k N] [--json]
      exact:   FTS5 MATCH over the turn text (phrases in quotes, OR / NOT,
               prefix*), bm25 ranked, snippet with the match between » and «.
      meaning: embed the query, cosine against the stored vectors, top-k.
      hybrid:  reciprocal-rank fusion of both lists; each hit is tagged
               exact, meaning or both.
      meaning/hybrid fall back to exact (stderr: "engine: exact (fallback:
      <reason>)", exit 0) when no vectors exist or Ollama is down.
      --speaker / --meeting are case-insensitive substring filters; --speaker reads '_' as
      a space, so Alice_Example and Alice Example both match either label form (#261).

  context  <ws> <meeting-folder> <HH:MM:SS|MM:SS> [--before 60] [--after 120] [--json]
      The verbatim turns of one meeting inside [at-before, at+after], in time
      order, as "[t_str] Speaker: text" lines. A unique substring of the
      folder name is accepted; an unknown meeting exits 1 and lists the
      known folders.

  speakers <ws> [--json]         turns and meetings per speaker
  status   <ws> [--json]         index counts, embed model, built_at, Ollama reachability

Exit codes: 0 ok, 1 runtime problem (message carries the fix, e.g.
"run: whosaid index <ws>" when the index is missing), 2 usage.

Output: human lines on stdout, diagnostics on stderr prefixed "whosaid: ".
--json prints one JSON document on stdout. Stdlib only; numpy is used for
the cosine pass when importable (WHOSAID_SEARCH_PURE=1 forces the pure
Python path). The only network peer is Ollama on the configured localhost URL.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import itertools
import json
import math
import operator
import os
import re
import sqlite3
import statistics
import sys
import time
import urllib.error
import urllib.request
from array import array
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wsconfig import (  # noqa: E402
    iter_meetings, load_config, log, ollama_up, ollama_url, parse_turns,
    resolve_workspace, search_db, tsec,
)
from message_identity import MessageIndex, app_message_id  # noqa: E402

try:
    import numpy as np  # optional: vectorized cosine over the embedding matrix
except ImportError:  # pragma: no cover
    np = None
if os.environ.get("WHOSAID_SEARCH_PURE"):
    np = None

SCHEMA_VERSION = "1"
EMBED_BATCH = 64            # segments per /api/embed call
EMBED_TIMEOUT_S = 180       # per batch; nomic on Apple Silicon does 64 turns in a few seconds
QUERY_EMBED_TIMEOUT_S = 30
BUSY_TIMEOUT_MS = 5000      # readers wait this long for a build's commit instead of failing
RRF_K = 60                  # reciprocal-rank fusion constant (the usual 60)
CANDIDATES = 100            # per-engine candidate depth feeding the fusion
SNIPPET_TOKENS = 12
TEXT_PREVIEW = 200          # human-readable meaning/hybrid lines truncate the turn here
MODES = ("exact", "meaning", "hybrid")

SEG_DDL = (
    "CREATE VIRTUAL TABLE seg USING fts5("
    "meeting, source, speaker, t_sec UNINDEXED, t_str UNINDEXED, line UNINDEXED, text, "
    "tokenize='porter unicode61')"
)
EMB_DDL = "CREATE TABLE IF NOT EXISTS emb(key TEXT PRIMARY KEY, model TEXT, dim INT, vec BLOB)"
META_DDL = "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)"
SEG_COLS = "rowid, meeting, source, speaker, t_sec, t_str, line, text"


class SearchError(Exception):
    """Runtime problem the user can fix; the message carries the one-line hint. Exit 1."""


@dataclass
class Hit:
    meeting: str
    t_sec: int
    t_str: str
    speaker: str
    text: str
    score: float
    source: str             # exact | meaning | both
    file: str               # the speakers file the turn came from
    line: int
    snippet: str | None     # FTS5 snippet with »match« markers (exact/both only)
    rowid: int = 0
    message_id: str | None = None
    provenance: list[dict] = field(default_factory=list)
    assertion_text: str | None = None
    quoted: bool = False
    attribution_uncertain: bool = False

    def as_json(self) -> dict:
        d = asdict(self)
        d.pop("rowid")
        return d


def annotate_hit(conn: sqlite3.Connection, hit: Hit) -> Hit:
    """Attach source identity without changing the verbatim searchable turn."""
    if not has_table(conn, "seg_message"):
        return hit  # indexes built by an older version remain readable
    row = conn.execute("SELECT message_id, attribution FROM seg_message WHERE rowid=?", (hit.rowid,)).fetchone()
    if row:
        hit.message_id, attribution = row
        values = json.loads(attribution)
        hit.assertion_text = values.get("assertion_text")
        hit.quoted = bool(values.get("quoted"))
        hit.attribution_uncertain = bool(values.get("attribution_uncertain"))
        pointer = conn.execute("SELECT pointers FROM message_provenance WHERE message_id=?", (hit.message_id,)).fetchone()
        hit.provenance = json.loads(pointer[0]) if pointer else []
    return hit


# ---- db plumbing --------------------------------------------------------------------

def seg_key(meeting: str, t_str: str, speaker: str, text: str) -> str:
    """Stable identity of one turn: the embedding cache key across rebuilds."""
    return hashlib.sha1(f"{meeting}|{t_str}|{speaker}|{text}".encode("utf-8")).hexdigest()


def index_hint(ws: Path) -> str:
    return f"no search index at {search_db(ws)}; run: whosaid index {ws}"


def connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db), isolation_level=None, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return conn


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
    return row is not None


def open_index(ws: Path) -> sqlite3.Connection:
    """Read connection to an existing index; SearchError with the index hint otherwise."""
    db = search_db(ws)
    if not db.is_file():
        raise SearchError(index_hint(ws))
    conn = connect(db)
    if not has_table(conn, "seg"):
        conn.close()
        raise SearchError(index_hint(ws))
    return conn


def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    if not has_table(conn, "meta"):
        return {}
    return {k: v for k, v in conn.execute("SELECT key, value FROM meta")}


def set_meta(conn: sqlite3.Connection, **values) -> None:
    conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                     [(k, str(v)) for k, v in values.items()])


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---- vectors ------------------------------------------------------------------------

_sumprod = getattr(math, "sumprod", None)  # Python 3.12+: C-speed dot product


def _dot(a, b) -> float:
    if _sumprod is not None:
        return _sumprod(a, b)
    return sum(map(operator.mul, a, b))


def normalize(vec) -> list[float]:
    n = math.sqrt(_dot(vec, vec)) or 1.0
    return [float(x) / n for x in vec]


def pack_vec(vec) -> bytes:
    a = array("f", vec)
    if sys.byteorder != "little":  # pragma: no cover
        a.byteswap()
    return a.tobytes()


def unpack_vec(blob: bytes) -> array:
    a = array("f")
    a.frombytes(blob)
    if sys.byteorder != "little":  # pragma: no cover
        a.byteswap()
    return a


def embed_texts(url: str, model: str, texts: list[str], timeout: float) -> list[list[float]]:
    """POST {url}/api/embed -> unit-normalized vectors, one per text. SearchError with a hint on failure."""
    if not texts:
        return []
    body = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = urllib.request.Request(f"{url}/api/embed", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("error", "")
        except Exception:  # noqa: BLE001
            pass
        hint = f" (run: ollama pull {model})" if "not found" in detail.lower() or e.code == 404 else ""
        raise SearchError(f"Ollama /api/embed failed: HTTP {e.code} {detail}".rstrip() + hint) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SearchError(f"Ollama not reachable at {url} ({e}); start it or set search.embed = false") from None
    except ValueError as e:
        raise SearchError(f"Ollama /api/embed returned no JSON ({e})") from None
    vecs = data.get("embeddings")
    if not isinstance(vecs, list) or len(vecs) != len(texts):
        raise SearchError(f"Ollama /api/embed returned {0 if not isinstance(vecs, list) else len(vecs)} "
                          f"vectors for {len(texts)} inputs (model {model})")
    return [normalize(v) for v in vecs]


# ---- build --------------------------------------------------------------------------

def collect_segments(ws: Path) -> list[tuple]:
    """(meeting, source, speaker, t_sec, t_str, line, text) for every non-empty turn."""
    rows = []
    for meeting, files in iter_meetings(ws):
        for path in files:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                log(f"WARN skipping unreadable {path.name} in {meeting}: {e}")
                continue
            for t in parse_turns(text):
                if t.text:
                    rows.append((meeting, path.name, t.speaker, t.t_sec, t.t_str, t.line, t.text))
    return rows


def build(ws: Path, embed: bool = True, rebuild: bool = False, cfg: dict | None = None) -> dict:
    """Rebuild seg (one transaction), prune stale vectors, embed the missing ones. Returns the summary."""
    cfg = cfg or load_config(ws)
    if not ws.is_dir():
        raise SearchError(f"workspace not found: {ws}")
    db = search_db(ws)
    rows = collect_segments(ws)
    identities = MessageIndex(ws)
    if not rows:
        log(f"WARN no *.speakers.txt turns under {ws}; the index will be empty")
    model = str(cfg["search"].get("embed_model") or "nomic-embed-text")
    url = ollama_url(cfg)

    conn = connect(db)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DROP TABLE IF EXISTS seg")
            conn.execute(SEG_DDL)
            conn.executemany(
                "INSERT INTO seg(meeting, source, speaker, t_sec, t_str, line, text) VALUES (?,?,?,?,?,?,?)",
                rows,
            )
            conn.execute("DROP TABLE IF EXISTS seg_message")
            conn.execute("DROP TABLE IF EXISTS message_provenance")
            conn.execute("CREATE TABLE seg_message(rowid INTEGER PRIMARY KEY, message_id TEXT, attribution TEXT)")
            conn.execute("CREATE TABLE message_provenance(message_id TEXT PRIMARY KEY, pointers TEXT)")
            for rid, (meeting, source, _speaker, sec, _stamp, line, _text) in enumerate(rows, 1):
                identity = identities.resolve(meeting, t_sec=sec, line=line, source=source)
                if identity:
                    attribution = {k: identity[k] for k in ("assertion_text", "quoted", "attribution_uncertain")}
                    conn.execute("INSERT INTO seg_message VALUES (?,?,?)", (rid, identity["message_id"], json.dumps(attribution)))
            conn.executemany("INSERT INTO message_provenance VALUES (?,?)",
                             [(key, json.dumps(pointers)) for key, pointers in identities.by_id.items()])
            if rebuild:
                conn.execute("DROP TABLE IF EXISTS emb")
            conn.execute(EMB_DDL)
            conn.execute(META_DDL)
            keys = {seg_key(m, ts, spk, txt) for (m, _src, spk, _sec, ts, _ln, txt) in rows}
            # vectors from another model, or for turns that no longer exist, are dead weight
            other = conn.execute("SELECT COUNT(*) FROM emb WHERE model != ?", (model,)).fetchone()[0]
            if other:
                log(f"dropping {other} vector(s) from a different embed model")
                conn.execute("DELETE FROM emb WHERE model != ?", (model,))
            stale = [(k,) for (k,) in conn.execute("SELECT key FROM emb") if k not in keys]
            if stale:
                conn.executemany("DELETE FROM emb WHERE key = ?", stale)
            meetings = len({r[0] for r in rows})
            speakers = len({r[2] for r in rows})
            files = len({(r[0], r[1]) for r in rows})
            have = conn.execute("SELECT COUNT(*) FROM emb").fetchone()[0]
            set_meta(conn, built_at=now_iso(), embed_model=model, segments=len(rows), meetings=meetings,
                     speakers=speakers, source_files=files, embedded=have, ollama=url,
                     schema=SCHEMA_VERSION)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

        summary = {
            "db": str(db), "segments": len(rows), "meetings": meetings, "speakers": speakers,
            "embedded_new": 0, "embedded_total": have, "embed_model": model, "embed": "skipped",
        }
        if not embed:
            summary["embed"] = "skipped (--no-embed)"
            return summary
        if not cfg["search"].get("embed", True):
            summary["embed"] = "skipped (search.embed = false)"
            return summary
        if not ollama_up(url):
            log(f"embeddings skipped: Ollama not reachable at {url} "
                "(start it, or set search.embed = false in whosaid.toml)")
            summary["embed"] = "skipped (Ollama down)"
            return summary

        existing = {k for (k,) in conn.execute("SELECT key FROM emb WHERE model = ?", (model,))}
        todo: dict[str, str] = {}
        for (m, _src, spk, _sec, ts, _ln, txt) in rows:
            k = seg_key(m, ts, spk, txt)
            if k not in existing and k not in todo:
                todo[k] = txt
        items = list(todo.items())
        done = 0
        t0 = time.monotonic()
        tty = sys.stderr.isatty()
        try:
            for i in range(0, len(items), EMBED_BATCH):
                batch = items[i:i + EMBED_BATCH]
                vecs = embed_texts(url, model, [t for _, t in batch], EMBED_TIMEOUT_S)
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "INSERT OR REPLACE INTO emb(key, model, dim, vec) VALUES (?,?,?,?)",
                    [(k, model, len(v), pack_vec(v)) for (k, _t), v in zip(batch, vecs)],
                )
                done += len(batch)
                set_meta(conn, embedded=len(existing) + done, dim=len(vecs[0]) if vecs else "")
                conn.execute("COMMIT")
                if tty and len(items) > EMBED_BATCH:
                    print(f"whosaid: embedding {done}/{len(items)} ...", end="\r", file=sys.stderr, flush=True)
            summary["embed"] = "ok"
        except SearchError as e:
            log(f"embeddings stopped after {done}/{len(items)}: {e}")
            summary["embed"] = f"partial ({e})"
        if tty and len(items) > EMBED_BATCH:
            print(" " * 60, end="\r", file=sys.stderr)
        summary["embedded_new"] = done
        summary["embedded_total"] = conn.execute("SELECT COUNT(*) FROM emb WHERE model = ?", (model,)).fetchone()[0]
        summary["embed_seconds"] = round(time.monotonic() - t0, 1)
        return summary
    finally:
        conn.close()


# ---- query: exact -------------------------------------------------------------------

_WS_RUN = re.compile(r"\s+")


def speaker_key(label: str | None) -> str:
    """A speaker label folded for the --speaker filter: lowercase, '_' read as a space, runs
    of whitespace as one space. Meeting transcripts label a person Alice_Example while Teams
    chat folders can label the same person Alice Example; both fold to 'alice example', so
    either spelling of the filter finds both kinds of folder (#261)."""
    return _WS_RUN.sub(" ", (label or "").replace("_", " ")).strip().lower()


def _filters(conn: sqlite3.Connection, speaker: str | None, meeting: str | None) -> tuple[str, list]:
    where, params = "", []
    if speaker and speaker_key(speaker):
        # a literal substring of the folded label: instr, not LIKE, so '_' and '%' in the
        # filter are never wildcards
        conn.create_function("speaker_key", 1, speaker_key, deterministic=True)
        where += " AND instr(speaker_key(speaker), ?) > 0"
        params.append(speaker_key(speaker))
    if meeting:
        where += " AND meeting LIKE ?"
        params.append(f"%{meeting}%")
    return where, params


def _quote_tokens(q: str) -> str:
    return " ".join('"' + tok.replace('"', '""') + '"' for tok in q.split())


def exact_hits(conn: sqlite3.Connection, q: str, k: int, speaker: str | None = None,
               meeting: str | None = None) -> list[Hit]:
    """FTS5 MATCH on the text column, bm25 order. Tries, in order: the query scoped to the
    text column; the raw query (so callers can use their own column filters and operators);
    the query with every word quoted (so PR-42 or don't never trip the parser)."""
    q = q.strip()
    if not q or k <= 0:
        return []
    where, params = _filters(conn, speaker, meeting)
    sql = (f"SELECT {SEG_COLS}, snippet(seg, 6, '»', '«', '…', {SNIPPET_TOKENS}), bm25(seg) "
           f"FROM seg WHERE seg MATCH ?{where} ORDER BY rank")
    attempts = [f"text : ({q})", q, f"text : ({_quote_tokens(q)})"]
    if "{" in q or re.search(r"\w\s*:", q):
        attempts[0], attempts[1] = attempts[1], attempts[0]   # the caller wrote a column filter: raw first
    for n, match in enumerate(attempts):
        try:
            cursor = conn.execute(sql, [match, *params])
            out, seen = [], set()
            for rid, m, src, spk, sec, ts, ln, txt, snip, bm in cursor:
                hit = annotate_hit(conn, Hit(meeting=m, t_sec=int(sec), t_str=ts, speaker=spk,
                    text=txt, score=round(-float(bm), 4), source="exact", file=src, line=int(ln), snippet=snip, rowid=rid))
                key = hit.message_id or f"row:{rid}"
                if key in seen:
                    continue
                seen.add(key)
                out.append(hit)
                if len(out) >= k:
                    break
        except sqlite3.OperationalError as e:
            # FTS5 parse trouble surfaces as "fts5: syntax error ..." or, for things like
            # PR-42 (a dash reads as a negated column filter), "no such column: 42".
            if "locked" in str(e).lower() or "busy" in str(e).lower():
                raise SearchError(f"exact search failed: {e}; a build may be running, retry") from None
            if n == len(attempts) - 1:
                raise SearchError(f"FTS5 could not parse the query ({e}); quote the phrase") from None
            continue
        if n == len(attempts) - 1:
            log("exact: FTS5 could not parse the query as written; searching for the words themselves")
        break
    return out


# ---- query: meaning -----------------------------------------------------------------

_CACHE: dict = {}   # one entry: (db, built_at, embedded, model) -> (segs, keys, matrix); reused by long-lived callers


def load_segments(conn: sqlite3.Connection) -> list[tuple]:
    return conn.execute(f"SELECT {SEG_COLS} FROM seg ORDER BY rowid").fetchall()


def load_vectors(conn: sqlite3.Connection, db: Path, model: str):
    """(segments aligned with vectors, matrix) for the current index; cached per build within a process.
    The matrix is a numpy (n, dim) float32 array, or a list of array('f') rows without numpy."""
    meta = get_meta(conn)
    ck = (str(db), meta.get("built_at"), meta.get("embedded"), model, np is not None)
    hit = _CACHE.get(ck)
    if hit is not None:
        return hit
    segs = load_segments(conn)
    vec_by_key: dict[str, bytes] = {}
    dim = None
    for key, d, blob in conn.execute("SELECT key, dim, vec FROM emb WHERE model = ?", (model,)):
        if dim is None:
            dim = int(d)
        if int(d) == dim:
            vec_by_key[key] = blob
    aligned, blobs = [], []
    for row in segs:
        _rid, m, _src, spk, _sec, ts, _ln, txt = row
        blob = vec_by_key.get(seg_key(m, ts, spk, txt))
        if blob is not None:
            aligned.append(row)
            blobs.append(blob)
    if np is not None and blobs:
        matrix = np.frombuffer(b"".join(blobs), dtype="<f4").reshape(len(blobs), dim)
    else:
        matrix = [unpack_vec(b) for b in blobs]
    _CACHE.clear()
    _CACHE[ck] = (aligned, matrix)
    return _CACHE[ck]


def _top_indices(sims, n: int) -> list[int]:
    if np is not None and not isinstance(sims, list):
        if len(sims) <= n:
            return [int(i) for i in np.argsort(-sims)]
        part = np.argpartition(-sims, n - 1)[:n]
        return [int(i) for i in part[np.argsort(-sims[part])]]
    return heapq.nlargest(n, range(len(sims)), key=sims.__getitem__)


def cosines(conn: sqlite3.Connection, db: Path, cfg: dict, queries: list[str]) -> tuple[list[tuple], list]:
    """(segments that have a vector, one list of cosines per query). SearchError (callers fall
    back to exact) when there are no vectors or Ollama cannot embed the query."""
    model = str(cfg["search"].get("embed_model") or "nomic-embed-text")
    url = ollama_url(cfg)
    if not has_table(conn, "emb") or \
            conn.execute("SELECT COUNT(*) FROM emb WHERE model = ?", (model,)).fetchone()[0] == 0:
        raise SearchError(f"no embeddings for {model}; run: whosaid index (with Ollama up)")
    if not ollama_up(url):
        raise SearchError(f"Ollama not reachable at {url}")
    segs, matrix = load_vectors(conn, db, model)
    if not segs:
        raise SearchError("no embeddings match the current segments; run: whosaid index")
    vecs = embed_texts(url, model, queries, QUERY_EMBED_TIMEOUT_S)
    if np is not None and not isinstance(matrix, list):
        return segs, [matrix @ np.asarray(v, dtype=np.float32) for v in vecs]
    return segs, [[_dot(v, row) for row in matrix] for v in vecs]


def meaning_hits(conn: sqlite3.Connection, db: Path, cfg: dict, q: str, k: int,
                 speaker: str | None = None, meeting: str | None = None) -> list[Hit]:
    """Cosine top-k over the stored vectors. SearchError when cosines() has none to give."""
    segs, (sims,) = cosines(conn, db, cfg, [q])
    spk_f = speaker_key(speaker) or None
    mtg_f = meeting.lower() if meeting else None
    out: list[Hit] = []
    # over-fetch when filtering, then keep the first k that pass
    want = len(segs) if has_table(conn, "seg_message") else (k if not (spk_f or mtg_f) else min(len(segs), max(k * 20, CANDIDATES)))
    seen = set()
    for i in _top_indices(sims, min(want, len(segs))):
        if sims[i] <= 0:      # descending order: nothing after this is related to the query
            break
        rid, m, src, spk, sec, ts, ln, txt = segs[i]
        if spk_f and spk_f not in speaker_key(spk):
            continue
        if mtg_f and mtg_f not in m.lower():
            continue
        hit = annotate_hit(conn, Hit(meeting=m, t_sec=int(sec), t_str=ts, speaker=spk, text=txt,
                       score=round(float(sims[i]), 4), source="meaning", file=src, line=int(ln),
                       snippet=None, rowid=rid))
        key = hit.message_id or f"row:{rid}"
        if key in seen:
            continue
        seen.add(key)
        out.append(hit)
        if len(out) >= k:
            break
    return out


def hybrid_hits(conn: sqlite3.Connection, db: Path, cfg: dict, q: str, k: int,
                speaker: str | None = None, meeting: str | None = None) -> list[Hit]:
    """Reciprocal-rank fusion of the exact and meaning candidate lists; tags exact/meaning/both."""
    sem = meaning_hits(conn, db, cfg, q, CANDIDATES, speaker, meeting)   # raises -> caller falls back
    ex = exact_hits(conn, q, CANDIDATES, speaker, meeting)
    identity = lambda h: h.message_id or h.rowid
    sem_rank = {identity(h): r for r, h in enumerate(sem)}
    ex_rank = {identity(h): r for r, h in enumerate(ex)}
    by_id = {identity(h): h for h in sem}
    for h in ex:
        if identity(h) in by_id:
            by_id[identity(h)].snippet = h.snippet
        else:
            by_id[identity(h)] = h
    fused = []
    for rid, h in by_id.items():
        score = 0.0
        if rid in sem_rank:
            score += 1.0 / (RRF_K + sem_rank[rid])
        if rid in ex_rank:
            score += 1.0 / (RRF_K + ex_rank[rid])
        h.score = round(score, 5)
        h.source = "both" if rid in sem_rank and rid in ex_rank else ("exact" if rid in ex_rank else "meaning")
        fused.append(h)
    fused.sort(key=lambda h: (-h.score, h.meeting, h.t_sec))
    return fused[:k]


def query(ws: Path, q: str, mode: str = "exact", speaker: str | None = None, meeting: str | None = None,
          k: int = 10, cfg: dict | None = None) -> tuple[str, list[Hit], str | None]:
    """(engine actually used, hits, fallback reason or None). meaning/hybrid degrade to exact."""
    if mode not in MODES:
        raise SearchError(f"unknown mode {mode!r}; use one of {', '.join(MODES)}")
    cfg = cfg or load_config(ws)
    conn = open_index(ws)
    db = search_db(ws)
    try:
        if mode == "exact":
            return "exact", exact_hits(conn, q, k, speaker, meeting), None
        try:
            if mode == "meaning":
                return "meaning", meaning_hits(conn, db, cfg, q, k, speaker, meeting), None
            return "hybrid", hybrid_hits(conn, db, cfg, q, k, speaker, meeting), None
        except SearchError as e:
            return "exact", exact_hits(conn, q, k, speaker, meeting), str(e)
    finally:
        conn.close()


# ---- find: short, narrowed answers for agents -----------------------------------------
# query() above is what `whosaid search` and the library callers use, and stays as it is.
# find() is what the MCP tool calls: the same engines, plus filters, a score that means
# something, no line twice, and a size limit for the whole answer.

STOPWORDS = frozenset(
    "a about after all am an and any are as at be been before being but by can could did do does doing for from "
    "get getting go going had has have having he her him his how i if in into is it its just like make making me most "
    "much my need needs no not now of on or our out over really right said say says she should so some still than "
    "that the their them then there these they thing things think this those to too up us very want was we well "
    "were what when where whether which while who whom why will with would you your".split())
OPERATORS = re.compile(r'["*:(){}^+]|\b(?:AND|OR|NOT|NEAR)\b')
WORD = re.compile(r"\w+")
WEAK_UNDER = 0.5            # score below this: under half of the words and no close meaning
NOISE_UNDER = 0.3           # below this a hit is left for the next page when a strong one was found
TINY_WORDS = 4              # a turn this short says little alone: it is shown with a turn beside it
CLIP_CHARS = 360            # a longer turn is cut to the part that matches (full shows it whole)
CLIP_CONTEXT = 240
JOIN_GAP_S = 120            # turns further apart than this are not one remark
MAIL_KIND = "outlook-mail"
NEWEST_HALF_LIFE_DAYS = 30
MAX_CONTEXT = 10
MIN_CHARS = 600             # an answer with no hits and all its notes fits in this
CHAT_KINDS = ("teams-chat",)
FOLDER_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?!\d)")
# Lines the meeting software posts into a chat by itself. Whole line only, chats only.
_DONE = r"(?:has |have |was |is |are )?(?:now )?(?:started|ended|stopped|ready|available|saved)"
_SUBJECT = r"(?:the )?(?:meeting|call|recording|transcription|transcript|(?:meeting )?recap)"
# A name: no pronoun or "my ...", and no small first letter ("my manager left the call" is a person writing).
_NAME = (r"(?!(?:i|we|you|they|he|she|it|sorry|who|everyone|everybody|someone|just|already|then|so|and"
         r"|my|our|your|his|her|their|its|the|this|that|no|nobody|another)\b)"
         r"(?:(?:van|von|de|del|der|den|di|da|do|dos|das|du|la|le|el|al|bin|ibn|zu|zur|ten|ter|af|av)\b"
         r"|(?:[dl]')?(?-i:(?![a-z]))\w[\w'.-]*)")
AUTO_POST = re.compile(
    rf"(?!the \w+ (?:is|was|has|have|are)\b)(?:{_SUBJECT}(?: (?:for|of) .{{1,200}}?)? {_DONE}(?:[ :,]*(?:\d+ ?(?:h|m|s|hours?|minutes?|mins?|seconds?|secs?)\b[ ,]*)+)?"
    rf"|{_NAME}(?: {_NAME}){{0,4}} (?:joined|left) the (?:meeting|call)"
    rf"|{_NAME}(?: {_NAME}){{0,4}} (?:scheduled|cancell?ed) (?:a|the) meeting(?:: .{{1,200}})?)[.!]?", re.I)


@dataclass
class Row:
    rowid: int
    meeting: str
    source: str
    speaker: str
    t_sec: int
    t_str: str
    line: int
    text: str


def parse_day(value: str | None, name: str) -> str | None:
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise SearchError(f"{name} must be a date like 2026-05-31, got {value!r}") from None


def _real_day(value: str) -> bool:
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def folder_facts(ws: Path, conn: sqlite3.Connection) -> dict[str, tuple[str | None, str | None]]:
    """folder -> (day or None, source kind or None). The day is the folder name's own date, else the
    recording's; the kind comes from the graph's meeting table, else from the folder's sidecar."""
    known = {}
    if has_table(conn, "meeting") and {"created", "kind"} <= {c[1] for c in conn.execute("PRAGMA table_info(meeting)")}:
        known = {f: (c, k) for f, c, k in conn.execute("SELECT folder, created, kind FROM meeting")}
    out = {}
    for folder in known_meetings(conn):
        if folder in known:
            created, kind = known[folder]
        else:
            created = kind = None
            for side in sorted((ws / folder).glob("*.diarization.json")):
                try:
                    src = json.loads(side.read_text(encoding="utf-8")).get("source") or {}
                    created, kind = src.get("creation_time"), src.get("kind")
                    break
                except (OSError, ValueError, AttributeError):
                    continue
        days = [m.group(0) for m in (FOLDER_DATE.match(folder), FOLDER_DATE.match(str(created or ""))) if m]
        out[folder] = (next((d for d in days if _real_day(d)), None), kind if isinstance(kind, str) else None)
    return out


def content_words(q: str) -> list[str]:
    """The words of a plain question that carry its meaning, each once."""
    words = [w.strip("'’\".,;?!-") for w in q.split()]
    words = list(dict.fromkeys(w.lower() for w in words if WORD.search(w)))
    return [w for w in words if w not in STOPWORDS] or words


def _match(conn: sqlite3.Connection, attempts: list[str], where: str, params: list) -> dict[int, tuple[Row, float]]:
    for n, match in enumerate(attempts):
        try:
            rows = conn.execute(f"SELECT {SEG_COLS}, bm25(seg) FROM seg WHERE seg MATCH ?{where} ORDER BY rank",
                                [match, *params]).fetchall()
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() or "busy" in str(e).lower():
                raise SearchError(f"search failed: {e}; a build may be running, retry") from None
            if n == len(attempts) - 1:
                raise SearchError(f"FTS5 could not parse the query ({e}); quote the phrase") from None
            continue
        return {r[0]: (_row(r), -float(r[-1])) for r in rows}
    return {}


def _row(r) -> Row:
    rid, m, src, spk, sec, ts, ln, txt = r[:8]
    return Row(rid, m, src, spk, int(sec), ts, int(ln), txt)


def _rows_by_id(conn: sqlite3.Connection, ids) -> dict[int, Row]:
    ids, out = sorted(ids), {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(f"SELECT {SEG_COLS} FROM seg WHERE rowid IN ({','.join('?' * len(part))})", part):
            out[r[0]] = _row(r)
    return out


def _clip(text: str, words: list[str], limit: int) -> str:
    """The part of a long turn that holds the most query words; says how much was left out."""
    if len(text) <= limit:
        return text
    stems = {w[:max(4, len(w) - 3)] for w in words}
    marks = [(m.start(), next((s for s in stems if m.group(0).lower().startswith(s)), None)) for m in WORD.finditer(text)]
    marks = [(at, s) for at, s in marks if s]
    if not marks:    # a script without spaces: the word sits inside a longer run
        low = text.lower()
        marks = sorted((low.find(s), s) for s in stems if s in low)
    start, best = 0, 0
    for at, _s in marks:
        n = len({s for a, s in marks if at <= a < at + limit - 80})
        if n > best:
            start, best = at, n
    start = min(max(0, start - 60), len(text) - limit)
    if start:
        start = text.find(" ", start, start + 40) + 1 or start    # at a word, unless none is near
    end = start + limit
    if end < len(text):
        space = text.rfind(" ", end - 40, end)
        end = space if space > start else end
    cut = len(text) - (end - start)
    return f"{'… ' if start else ''}{text[start:end]}{' …' if end < len(text) else ''} [{cut} more characters]"


@dataclass
class _Found:
    row: Row
    score: float
    bm: float
    exact: bool
    meaning: bool
    close: float = 0.0      # how near its meaning is, 0 to 1


def _score_one(conn, q: str, mode: str, sims, segs, middle: float, allowed, where: str, params: list) -> tuple[dict, str | None, bool]:
    """rowid -> _Found for one query, a note when the words had to be loosened, and whether more lines
    were close in meaning than are ranked."""
    note, word_share, hits = None, {}, {}
    words = content_words(q)
    if mode != "meaning":
        attempts = [f"text : ({q})", q, f"text : ({_quote_tokens(q)})"]
        if "{" in q or re.search(r"\w\s*:", q):
            attempts[0], attempts[1] = attempts[1], attempts[0]
        plain = not OPERATORS.search(q)
        hits = {i: v for i, v in _match(conn, attempts, where, params).items() if allowed(v[0])}
        word_share = dict.fromkeys(hits, 1.0)
        if plain and words and (mode == "hybrid" or not hits):
            quoted = [_quote_tokens(w) for w in words]
            loose = {i: v for i, v in _match(conn, ["text : (" + " OR ".join(quoted) + ")"], where, params).items()
                     if allowed(v[0])}
            # how many of the words a line has; hybrid counts a rare word for more than a common one
            total = conn.execute("SELECT COUNT(*) FROM seg").fetchone()[0]
            share: dict[int, float] = {}
            whole = 0.0
            for w in quoted:
                ids = [i for (i,) in conn.execute("SELECT rowid FROM seg WHERE seg MATCH ?", [f"text : ({w})"])]
                weight = math.log(1 + total / (len(ids) + 1)) if mode == "hybrid" else 1.0
                whole += weight
                for i in ids:
                    share[i] = share.get(i, 0.0) + weight
            if loose and not hits and sims is None:
                note = "no line has all the words; showing lines with some of them, most words first"
            for i, v in loose.items():
                if i not in hits:
                    hits[i] = v
                    word_share[i] = min(1.0, share.get(i, 0.0) / whole)
    found = {i: _Found(r, word_share[i], bm, True, False) for i, (r, bm) in hits.items()}
    capped = False
    if sims is not None:
        near = 0
        order = _top_indices(sims, len(segs))
        for i in order:
            if sims[i] <= 0:
                break
            row = _row(segs[i])
            if not allowed(row, True):
                continue
            if near >= CANDIDATES:
                capped = True
                break
            near += 1
            hit = found.setdefault(row.rowid, _Found(row, 0.0, 0.0, False, False))
            hit.meaning = True
            close = max(0.0, (float(sims[i]) - middle) / (1 - middle)) if middle < 1 else 0.0
            hit.close = min(1.0, close)
            hit.score = 1 - (1 - hit.score) * (1 - hit.close)
    return found, note, capped


def find(ws: Path, queries: list[str], mode: str = "hybrid", speaker: str | None = None, meeting: str | None = None,
         k: int = 10, offset: int = 0, since: str | None = None, until: str | None = None, kind: str | None = None,
         newest: bool = False, context: int = 0, posts: bool = False, full: bool = False,
         max_chars: int | None = None, cfg: dict | None = None) -> dict:
    """One answer for one or several queries: {"engine", "hits", "left_out"?, "note"?}.

    left_out always says what is not shown: "hits" (and how many of them are weak) with "next", "posts"
    (automatic meeting posts), "undated_meetings" (skipped because since/until cannot place them) and
    "other_folders" (skipped because kind cannot place them: mail, or a chat file without its sidecar)."""
    if mode not in MODES:
        raise SearchError(f"unknown mode {mode!r}; use one of {', '.join(MODES)}")
    places: dict[str, list[int]] = {}    # each search once, with every place the caller wrote it (1 = first)
    for n, q in enumerate(queries, 1):
        if q.strip():
            places.setdefault(q.strip(), []).append(n)
    queries = list(places)
    if not queries:
        raise SearchError("the query is empty")
    since, until = parse_day(since, "since"), parse_day(until, "until")
    if kind not in (None, "chat", "call"):
        raise SearchError(f"kind must be chat or call, got {kind!r}")
    cfg = cfg or load_config(ws)
    conn = open_index(ws)
    try:
        return _find(ws, conn, cfg, queries, list(places.values()), mode, speaker, meeting, k, offset, since, until, kind, newest,
                     min(max(0, context), MAX_CONTEXT), posts, full, max_chars)
    finally:
        conn.close()


def _find(ws, conn, cfg, queries, places, mode, speaker, meeting, k, offset, since, until, kind, newest, around, posts, full,
          max_chars) -> dict:
    facts = folder_facts(ws, conn)
    notes: list[str] = []
    undated, unplaced, folders = set(), set(), set()
    for folder, (day, src_kind) in facts.items():
        if meeting and meeting.lower() not in folder.lower():
            continue
        if day and (since and day < since or until and day > until):
            continue
        if kind:
            if src_kind == MAIL_KIND or src_kind is None and (ws / folder / "teams.speakers.txt").is_file():
                unplaced.add(folder)
                continue
            if (kind == "chat") != (src_kind in CHAT_KINDS):
                continue
        if day is None and (since or until):
            undated.add(folder)
            continue
        folders.add(folder)
    want_speaker = speaker_key(speaker)
    post_ids: set[int] = set()

    def is_post(row: Row) -> bool:
        return facts[row.meeting][1] in CHAT_KINDS and bool(AUTO_POST.fullmatch(row.text.strip()))

    def allowed(row: Row, check_speaker: bool = False) -> bool:
        if row.meeting not in folders or check_speaker and want_speaker and want_speaker not in speaker_key(row.speaker):
            return False
        if not posts and is_post(row):
            post_ids.add(row.rowid)
            return False
        return True

    engine, segs, sims_all, middles = mode, [], [None] * len(queries), [1.0] * len(queries)
    if mode != "exact":
        try:
            segs, sims_all = cosines(conn, search_db(ws), cfg, queries)
            middles = [float(np.median(s)) if np is not None and not isinstance(s, list) else statistics.median(s)
                       for s in sims_all]
        except SearchError as e:
            engine = "exact"
            notes.append(f"searched by words only: {e}")
    where, params = _filters(conn, speaker, None)
    message_ids = dict(conn.execute("SELECT rowid, message_id FROM seg_message")) if has_table(conn, "seg_message") else {}
    last_day = max((d for d, _k in facts.values() if d), default=None)

    def rank_of(f: _Found) -> float:
        if not newest:
            return f.score
        day = facts[f.row.meeting][0]
        age = (date.fromisoformat(last_day) - date.fromisoformat(day)).days if day else None
        return f.score * (0.5 + (0.5 * 0.5 ** (age / NEWEST_HALF_LIFE_DAYS) if age is not None else 0))

    # one ranked list per query, each line once
    lists, by_id, asked, capped = [], {}, {}, False
    for n, q in enumerate(queries):
        # when the vectors are missing, both other modes search by words, any of them
        how = mode if sims_all[n] is not None or mode == "exact" else "hybrid"
        found, note, more = _score_one(conn, q, how, sims_all[n], segs, middles[n], allowed, where, params)
        if note:
            notes.append(note if len(queries) == 1 else f"query {places[n][0]}: {note}")
        capped = capped or more
        top = max((f.bm for f in found.values()), default=0) or 1.0
        # among equal scores: the better word match and the closer meaning, each for half
        ranked = sorted(found.values(), key=lambda f: (-round(rank_of(f), 4), len(f.row.text.split()) <= TINY_WORDS,
                                                       -(f.bm / top + f.close), f.row.rowid))
        lists.append([f.row.rowid for f in ranked])
        for f in ranked:
            asked.setdefault(f.row.rowid, []).extend(places[n])
            old = by_id.get(f.row.rowid)
            if old is None or f.score > old.score:
                by_id[f.row.rowid] = f
    order = list(dict.fromkeys(i for tier in itertools.zip_longest(*lists) for i in tier if i is not None))

    # One message is one hit. The same id is the same message, and two ids are two messages. Without
    # an id on one side, a copied chat has the same
    # person, words, day and clock time in another chat folder; the short answer joins those and names
    # the other folder (also_in). Turns of a call are never joined this way: the same words said twice
    # are two statements.
    app_ids: dict[tuple, dict] = {}

    def ids_of(row: Row) -> set[str]:
        """The app's own ids for this line. The index's id will not do: without one it is made from the
        chat's name, which a copy may have changed."""
        at = (row.meeting, row.source)
        if at not in app_ids:
            app_ids[at] = _app_ids(ws / row.meeting / row.source.replace(".speakers.txt", ".diarization.json"))
        return app_ids[at].get((row.t_sec, " ".join(row.text.split())), set())

    group_ids: dict[int, set[str]] = {}    # line kept -> the app ids of it and of every copy joined to it

    def ids_with(i: int) -> set[str]:
        if i not in group_ids:
            group_ids[i] = set(ids_of(by_id[i].row))
        return group_ids[i]

    def two_messages(i: int, kept_one: int) -> bool:
        """A copy without an id joins, but must not become a bridge between two ids."""
        ours, theirs = ids_with(i), ids_with(kept_one)
        return bool(ours and theirs and not ours & theirs)

    first_of: dict[tuple, list[int]] = {}    # every message kept under an id, or under the same words and second
    same: dict[int, int] = {}
    also_in: dict[int, list[str]] = {}
    kept = []
    for i in order:
        row = by_id[i].row
        day, src_kind = facts[row.meeting]
        keys = [("id", message_ids[i])] if message_ids.get(i) else []
        if not full and day and src_kind in CHAT_KINDS:
            keys.append(("said", row.speaker, " ".join(row.text.split()), day, row.t_sec))
        twin = next((t for key in keys for t in first_of.get(key, ())
                     if key[0] == "id" or by_id[t].row.meeting != row.meeting and not two_messages(i, t)), None)
        for key in keys:
            seen = first_of.setdefault(key, [])
            if (i if twin is None else twin) not in seen:
                seen.append(i if twin is None else twin)
        if twin is None:
            kept.append(i)
        else:
            same[i] = twin
            if i in group_ids:
                ids_with(twin).update(group_ids[i])
            asked[twin] = sorted({*asked[twin], *asked[i]})
            if row.meeting != by_id[twin].row.meeting:
                also_in.setdefault(twin, []).append(row.meeting)

    # a tiny turn goes with the same person's turn right beside it
    boss = {i: i for i in kept}

    def root(i: int) -> int:
        while boss[i] != i:
            i = boss[i]
        return i

    beside: dict[int, Row] = {}
    tiny = [i for i in kept if len(by_id[i].row.text.split()) <= TINY_WORDS]
    if tiny:
        beside = _rows_by_id(conn, {j for i in tiny for j in (i - 1, i + 1)})
    if not full:
        for i in tiny:
            row = by_id[i].row
            for j in (i - 1, i + 1):
                other = beside.get(j)
                if other and (other.meeting, other.source, other.speaker) == (row.meeting, row.source, row.speaker) \
                        and abs(other.t_sec - row.t_sec) <= JOIN_GAP_S and j not in same and (posts or not is_post(other)):
                    boss.setdefault(j, j)
                    boss[root(i)] = root(j)
                    break
    groups: dict[int, list[int]] = {}
    for i in boss:
        groups.setdefault(root(i), []).append(i)
    place = {i: n for n, i in enumerate(kept)}
    merged = sorted((sorted(g) for g in groups.values()), key=lambda g: min(place.get(i, len(kept)) for i in g))

    def best_score(group: list[int]) -> float:
        return max(by_id[i].score for i in group if i in by_id)

    page = merged[offset:offset + k]
    if page and not full and offset == 0 and any(best_score(g) >= WEAK_UNDER for g in page):
        while best_score(page[-1]) < NOISE_UNDER:
            page.pop()
    near_ids = {j for g in page for j in range(g[0] - max(around, 1), g[-1] + max(around, 1) + 1)}
    rows = _rows_by_id(conn, near_ids)
    words = list(dict.fromkeys(w for q in queries for w in content_words(OPERATORS.sub(" ", q))))
    snippets = {}
    if full and mode != "meaning":
        for g in page:
            snippets[g[0]] = _snippet(conn, queries, g[0])

    def line(row: Row) -> str:
        return f"[{row.t_str}] {row.speaker}: {row.text if full else _clip(row.text, words, CLIP_CONTEXT)}"

    def show(group: list[int], shown: set[int], hidden: set[int], with_context: bool) -> dict:
        best = max((by_id[i] for i in group if i in by_id), key=lambda f: f.score)
        first = rows[group[0]]
        score = round(best.score, 2)
        note_hit = annotate_hit(conn, Hit(first.meeting, first.t_sec, first.t_str, first.speaker, first.text,
                                          round(best.score, 4), "both" if best.exact and best.meaning else
                                          "exact" if best.exact else "meaning", first.source, first.line,
                                          snippets.get(first.rowid), first.rowid))
        if full:
            out = note_hit.as_json()
        else:
            out = {"meeting": first.meeting, "t_str": best.row.t_str, "speaker": first.speaker,
                   "text": _clip(" ".join(rows[i].text for i in group), words, CLIP_CHARS), "score": score}
            others = sorted({m for i in group for m in also_in.get(i, [])})
            if others:
                out["also_in"] = others
            for flag in ("quoted", "attribution_uncertain"):
                if getattr(note_hit, flag):
                    out[flag] = True
            day = facts[first.meeting][0]
            if day and not first.meeting.startswith(day):
                out["date"] = day
        if best.score < WEAK_UNDER:
            out["weak"] = True
        if len(queries) > 1:
            out["q"] = sorted({n for i in group for n in asked.get(i, [])})

        def beside_rows(ids):
            return [rows[j] for j in ids if j in rows and rows[j].meeting == first.meeting
                    and rows[j].source == first.source and j not in shown]
        if around and with_context:
            for name, ids in (("before", range(group[0] - around, group[0])), ("after", range(group[-1] + 1, group[-1] + around + 1))):
                turns = beside_rows(ids)
                if not posts:
                    hidden.update(r.rowid for r in turns if is_post(r))
                    turns = [r for r in turns if not is_post(r)]
                if turns:
                    out[name] = [line(r) for r in turns]
                    shown.update(r.rowid for r in turns)
        elif not around and not full and sum(len(rows[i].text.split()) for i in group) <= TINY_WORDS:
            turns = beside_rows([group[0] - 1])
            if turns and not posts and is_post(turns[0]):
                hidden.add(turns[0].rowid)
                turns = []
            if turns:
                out["before"] = [line(turns[0])]
                shown.add(turns[0].rowid)
        return out

    def answer(count: int, with_context: bool = True, extra: str | None = None) -> dict:
        shown, hidden = {i for g in page[:count] for i in g}, set(post_ids)
        out: dict = {"engine": engine, "hits": [show(g, shown, hidden, with_context) for g in page[:count]]}
        left: dict = {}
        rest = merged[offset + count:]
        if rest:
            left["hits"] = len(rest)
            weak = sum(best_score(g) < WEAK_UNDER for g in rest)
            if weak:
                left["weak"] = weak
            left["next"] = f"offset={offset + count}"
        if hidden:
            left["posts"] = len(hidden)
        if undated:
            left["undated_meetings"] = len(undated)
        if unplaced:
            left["other_folders"] = len(unplaced)
        if left:
            out["left_out"] = left
        say = [*notes, *([extra] if extra else [])]
        if capped:
            say.append(f"by meaning only the {CANDIDATES} closest lines are ranked: narrow the search to reach others")
        if offset and offset >= len(merged):
            say.append(f"offset is past the last of {len(merged)} hits")
        if say:
            out["note"] = "; ".join(say)
        return out

    def size(out: dict) -> int:
        return len(json.dumps(out, ensure_ascii=False, separators=(",", ":")))

    count = len(page)
    out = answer(count)
    if max_chars is None:
        return out
    while count > 1 and size(out) > max_chars:
        count -= 1
        out = answer(count)
    if count and size(out) > max_chars and around:
        out = answer(count, False, "the turns around this hit did not fit: raise max_tokens or ask for less context")
    if count and size(out) > max_chars:
        need = size(out) // 4 + 1
        out = answer(0, extra=f"the next hit alone needs about {need} more tokens than none: raise max_tokens"
                     + (" or drop full" if full else ""))
    over = size(out) - max_chars
    if over > 0 and not out["hits"] and out.get("note"):
        out["note"] = "..." + out["note"][over + 3:]    # many queries, a note each: what to do next stands at the end
    return out


def _app_ids(sidecar: Path) -> dict[tuple, set[str]]:
    """(second, text) -> the ids the chat app gave the messages there, from a chat's saved segments."""
    out: dict[tuple, set[str]] = {}
    try:
        for seg in json.loads(sidecar.read_text()).get("segments") or []:
            own = app_message_id(seg) if isinstance(seg, dict) else None
            start = seg.get("start") if own else None
            if isinstance(start, (int, float)) and math.isfinite(start):
                out.setdefault((int(start), " ".join(str(seg.get("text", "")).split())), set()).add(own)
    except (OSError, ValueError, AttributeError, TypeError, OverflowError, RecursionError):
        pass    # a damaged file: what was read before the damage still counts
    return out


def _snippet(conn: sqlite3.Connection, queries: list[str], rowid: int) -> str | None:
    """The »marked« part of a turn for the first query that matches it, as query() shows it."""
    for q in queries:
        tries = [f"text : ({q})", q]
        if not OPERATORS.search(q):
            tries.append("text : (" + " OR ".join(_quote_tokens(w) for w in content_words(q)) + ")")
        for match in tries:
            try:
                row = conn.execute(f"SELECT snippet(seg, 6, '»', '«', '…', {SNIPPET_TOKENS}) FROM seg "
                                   "WHERE seg MATCH ? AND rowid = ?", (match, rowid)).fetchone()
            except sqlite3.OperationalError:
                continue
            if row:
                return row[0]
    return None


# ---- context / speakers / status ----------------------------------------------------

def known_meetings(conn: sqlite3.Connection) -> list[str]:
    return [m for (m,) in conn.execute("SELECT DISTINCT meeting FROM seg ORDER BY meeting")]


def resolve_meeting(conn: sqlite3.Connection, name: str) -> str:
    names = known_meetings(conn)
    if name in names:
        return name
    cands = [n for n in names if name.lower() in n.lower()]
    if len(cands) == 1:
        log(f"context: {name!r} matched meeting {cands[0]}")
        return cands[0]
    listing = ", ".join(names) if names else "(index is empty)"
    if len(cands) > 1:
        raise SearchError(f"meeting {name!r} is ambiguous: {', '.join(cands)}")
    raise SearchError(f"unknown meeting {name!r}; known: {listing}")


def parse_at(tok: str) -> int:
    """'HH:MM:SS', 'MM:SS' or plain seconds -> seconds. ValueError when malformed."""
    tok = tok.strip()
    if not tok or not all(p.isdigit() for p in tok.split(":")) or tok.count(":") > 2:
        raise ValueError(f"expected HH:MM:SS, MM:SS or seconds, got {tok!r}")
    return tsec(tok)


def context(ws: Path, meeting: str, at: int, before: int = 60, after: int = 120) -> tuple[str, list[dict]]:
    conn = open_index(ws)
    try:
        name = resolve_meeting(conn, meeting)
        rows = conn.execute(
            "SELECT t_sec, t_str, speaker, text, line, source FROM seg "
            "WHERE meeting = ? AND t_sec BETWEEN ? AND ? ORDER BY source, t_sec, line",
            (name, max(0, at - before), at + after),
        ).fetchall()
    finally:
        conn.close()
    return name, [{"t_sec": int(s), "t_str": ts, "speaker": spk, "text": txt, "line": int(ln)}
                  for (s, ts, spk, txt, ln, _src) in rows]


def speakers(ws: Path) -> list[dict]:
    conn = open_index(ws)
    try:
        rows = conn.execute(
            "SELECT speaker, COUNT(*) AS n, COUNT(DISTINCT meeting) FROM seg "
            "GROUP BY speaker ORDER BY n DESC, speaker"
        ).fetchall()
    finally:
        conn.close()
    return [{"speaker": s, "turns": int(n), "meetings": int(m)} for (s, n, m) in rows]


def status(ws: Path, cfg: dict | None = None) -> dict:
    """Never raises for a missing index: 'exists' / 'indexed' say so and the CLI exits 1."""
    cfg = cfg or load_config(ws)
    db = search_db(ws)
    model = str(cfg["search"].get("embed_model") or "nomic-embed-text")
    url = ollama_url(cfg)
    out = {
        "workspace": str(ws), "db": str(db), "exists": db.is_file(), "indexed": False,
        "segments": 0, "meetings": 0, "speakers": 0, "embedded": 0, "embed_model": model,
        "embed_enabled": bool(cfg["search"].get("embed", True)), "built_at": None,
        "ollama": url, "ollama_up": ollama_up(url), "dim": None,
    }
    if not out["exists"]:
        return out
    conn = connect(db)
    try:
        if not has_table(conn, "seg"):
            return out
        out["indexed"] = True
        out["segments"] = conn.execute("SELECT COUNT(*) FROM seg").fetchone()[0]
        out["meetings"] = conn.execute("SELECT COUNT(DISTINCT meeting) FROM seg").fetchone()[0]
        out["speakers"] = conn.execute("SELECT COUNT(DISTINCT speaker) FROM seg").fetchone()[0]
        if has_table(conn, "emb"):
            out["embedded"] = conn.execute("SELECT COUNT(*) FROM emb WHERE model = ?", (model,)).fetchone()[0]
            row = conn.execute("SELECT dim FROM emb WHERE model = ? LIMIT 1", (model,)).fetchone()
            out["dim"] = int(row[0]) if row else None
        meta = get_meta(conn)
        out["built_at"] = meta.get("built_at")
        out["indexed_model"] = meta.get("embed_model")
    finally:
        conn.close()
    return out


# ---- CLI ----------------------------------------------------------------------------

def _ws(args: argparse.Namespace) -> Path:
    return resolve_workspace(getattr(args, "ws", None))


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _preview(text: str) -> str:
    return text if len(text) <= TEXT_PREVIEW else text[:TEXT_PREVIEW - 1] + "…"


def cmd_build(args: argparse.Namespace) -> int:
    ws = _ws(args)
    s = build(ws, embed=not args.no_embed, rebuild=args.rebuild)
    line = f"Indexed {s['segments']} segments · {s['meetings']} meetings · {s['speakers']} speakers → {s['db']}"
    if s["embed"] == "ok" or s["embed"].startswith("partial"):
        line += (f"; embedded {s['embedded_new']} new ({s['embedded_total']}/{s['segments']} total, "
                 f"{s['embed_model']}, {s.get('embed_seconds', 0)}s)")
    else:
        line += f"; embeddings {s['embed']}, {s['embedded_total']}/{s['segments']} stored"
    print(line)
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if args.k < 1:
        log("query: -k must be at least 1")
        return 2
    engine, hits, reason = query(ws, args.query, mode=args.mode, speaker=args.speaker,
                                 meeting=args.meeting, k=args.k)
    log(f"engine: {engine}" + (f" (fallback: {reason})" if reason else ""))
    if args.json:
        _dump([h.as_json() for h in hits])
        return 0
    for h in hits:
        where = f"[{h.meeting} @ {h.t_str}] {h.speaker}:"
        if engine == "exact":
            print(f"{where} {h.snippet or _preview(h.text)}")
        elif engine == "meaning":
            print(f"[{h.score:.2f}] {where} {_preview(h.text)}")
        else:
            print(f"[{h.source:7s}] {where} {h.snippet or _preview(h.text)}")
    print(f"{len(hits)} hit(s).")
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    if args.k < 1 or args.offset < 0 or args.context < 0:
        log("find: -k must be at least 1; --offset and --context at least 0")
        return 2
    if args.max_chars is not None and args.max_chars < MIN_CHARS:
        log(f"find: --max-chars must be at least {MIN_CHARS}")
        return 2
    _dump(find(_ws(args), args.q, mode=args.mode, speaker=args.speaker, meeting=args.meeting, k=args.k,
               offset=args.offset, since=args.since, until=args.until, kind=args.kind, newest=args.newest,
               context=args.context, posts=args.posts, full=args.full, max_chars=args.max_chars))
    return 0


def cmd_context(args: argparse.Namespace) -> int:
    ws = _ws(args)
    try:
        at = parse_at(args.at)
    except ValueError as e:
        log(f"context: {e}")
        return 2
    if args.before < 0 or args.after < 0:
        log("context: --before and --after must be >= 0")
        return 2
    name, turns = context(ws, args.meeting, at, before=args.before, after=args.after)
    if args.json:
        _dump(turns)
        return 0
    log(f"{name}: {len(turns)} turn(s) between {max(0, at - args.before)}s and {at + args.after}s")
    for t in turns:
        print(f"[{t['t_str']}] {t['speaker']}: {t['text']}")
    return 0


def cmd_speakers(args: argparse.Namespace) -> int:
    rows = speakers(_ws(args))
    if args.json:
        _dump(rows)
        return 0
    print(f"{'turns':>6}  {'meetings':>8}  speaker")
    for r in rows:
        print(f"{r['turns']:6d}  {r['meetings']:8d}  {r['speaker']}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    ws = _ws(args)
    s = status(ws)
    if args.json:
        _dump(s)
    else:
        print(f"workspace:  {s['workspace']}")
        print(f"db:         {s['db']} ({'present' if s['exists'] else 'missing'})")
        if s["indexed"]:
            print(f"segments:   {s['segments']}")
            print(f"meetings:   {s['meetings']}")
            print(f"speakers:   {s['speakers']}")
            dim = f", dim {s['dim']}" if s.get("dim") else ""
            print(f"embedded:   {s['embedded']}/{s['segments']} ({s['embed_model']}{dim})")
            print(f"built_at:   {s['built_at'] or 'unknown'}")
        print(f"embed:      {'enabled' if s['embed_enabled'] else 'disabled (search.embed = false)'}")
        print(f"ollama:     {s['ollama']} ({'reachable' if s['ollama_up'] else 'not reachable'})")
    if not s["indexed"]:
        log(index_hint(ws))
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="search.py",
        description="whosaid workspace search: FTS5 exact search, Ollama meaning search, "
                    "hybrid fusion, and the turns around a hit (issue #14).",
    )
    sub = p.add_subparsers(dest="command", required=True)
    ws_help = "workspace directory (default: $WHOSAID_WORKSPACE, else the current directory)"

    pb = sub.add_parser("build", help="(re)build _search.db from every *.speakers.txt, then embed new turns")
    pb.add_argument("ws", nargs="?", help=ws_help)
    pb.add_argument("--no-embed", action="store_true", help="skip the Ollama embedding pass")
    pb.add_argument("--rebuild", action="store_true", help="also drop the stored vectors and re-embed everything")
    pb.set_defaults(func=cmd_build)

    pq = sub.add_parser("query", help="search the transcripts")
    pq.add_argument("ws", nargs="?", help=ws_help)
    pq.add_argument("query", help="search text (exact mode takes FTS5 syntax: \"a phrase\", a OR b, NOT c, pre*)")
    pq.add_argument("--mode", choices=MODES, default="exact",
                    help="exact (FTS5), meaning (embeddings), or hybrid (both, fused); default exact")
    pq.add_argument("--speaker", default=None, help="only turns whose speaker label contains this")
    pq.add_argument("--meeting", default=None, help="only turns whose meeting folder contains this")
    pq.add_argument("-k", type=int, default=10, help="max hits (default 10)")
    pq.add_argument("--json", action="store_true", help="JSON array of hits on stdout")
    pq.set_defaults(func=cmd_query)

    pf = sub.add_parser("find", help="the short, narrowed answer the MCP server gives (always JSON)")
    pf.add_argument("ws", nargs="?", help=ws_help)
    pf.add_argument("--q", action="append", required=True, metavar="QUERY", help="search text; repeat for several")
    pf.add_argument("--mode", choices=MODES, default="hybrid")
    pf.add_argument("--speaker", default=None)
    pf.add_argument("--meeting", default=None)
    pf.add_argument("-k", type=int, default=10, help="max hits in the whole answer (default 10)")
    pf.add_argument("--offset", type=int, default=0, help="skip this many hits")
    pf.add_argument("--since", default=None, metavar="DAY", help="only meetings on or after this YYYY-MM-DD")
    pf.add_argument("--until", default=None, metavar="DAY", help="only meetings on or before this YYYY-MM-DD")
    pf.add_argument("--kind", choices=("chat", "call"), default=None)
    pf.add_argument("--newest", action="store_true", help="weigh newer meetings higher")
    pf.add_argument("--context", type=int, default=0, metavar="N", help=f"N turns around each hit (max {MAX_CONTEXT})")
    pf.add_argument("--posts", action="store_true", help="keep automatic meeting posts")
    pf.add_argument("--full", action="store_true", help="every field, whole turns")
    pf.add_argument("--max-chars", type=int, default=None, help=f"size limit of the whole answer (at least {MIN_CHARS})")
    pf.add_argument("--json", action="store_true", help="accepted; the answer is always JSON")
    pf.set_defaults(func=cmd_find)

    pc = sub.add_parser("context", help="verbatim turns around a moment in one meeting")
    pc.add_argument("ws", nargs="?", help=ws_help)
    pc.add_argument("meeting", help="meeting folder name (or a unique substring of it)")
    pc.add_argument("at", help="moment as HH:MM:SS, MM:SS or seconds")
    pc.add_argument("--before", type=int, default=60, help="seconds before the moment (default 60)")
    pc.add_argument("--after", type=int, default=120, help="seconds after the moment (default 120)")
    pc.add_argument("--json", action="store_true", help="JSON array of turns on stdout")
    pc.set_defaults(func=cmd_context)

    ps = sub.add_parser("speakers", help="turns and meetings per speaker")
    ps.add_argument("ws", nargs="?", help=ws_help)
    ps.add_argument("--json", action="store_true")
    ps.set_defaults(func=cmd_speakers)

    pst = sub.add_parser("status", help="index counts, embed model, built_at, Ollama reachability")
    pst.add_argument("ws", nargs="?", help=ws_help)
    pst.add_argument("--json", action="store_true")
    pst.set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except SearchError as e:
        log(str(e))
        return 1
    except sqlite3.OperationalError as e:
        log(f"database error: {e} (if a build is running, retry; else run: whosaid index)")
        return 1
    except KeyboardInterrupt:  # pragma: no cover
        return 130


if __name__ == "__main__":
    sys.exit(main())
