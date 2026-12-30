#!/usr/bin/env python3
"""
teams_cache.py: read Microsoft Teams chats live from the desktop app's own local cache.

The new Teams desktop app (and Teams in Edge/WebView2) keeps recent chats in a Chromium
IndexedDB store on disk. Reading a copy of that store gives messages seconds after they
arrive, with no network call (nothing to throttle or rate-limit), no Graph permission and
no browser automation. It only holds what the app has synced: recent chats and the ones
you opened, not full history, so `whosaid teams ingest` of a scraper export stays the
backfill path.

  python3 lib/teams_cache.py live  [--chat NAME] [--since 2h|3d|ISO] [--limit N] [--ws WS] [--json]
  python3 lib/teams_cache.py chats [--since 7d] [--ws WS] [--json]
  python3 lib/teams_cache.py sync  WS [--since 14d] [--dry-run] [--json]
  python3 lib/teams_cache.py status [--json]

live reads the newest messages (all chats, or one chat by name, case-insensitive
substring). chats lists conversations with their last message. sync writes the new
messages into a workspace through the same ingest as `whosaid teams ingest` (one folder
per chat-day, source.kind teams-chat, scraper teams-local-cache@1), passing only message
ids the workspace does not have yet, so folders an earlier scrape wrote are left alone
unless something is new. status says where the cache is and how fresh it is.

Cache location: WHOSAID_TEAMS_CACHE (the IndexedDB directory, or one
https_teams.<host>_0.indexeddb.leveldb inside it), else the macOS new-Teams path
~/Library/Containers/com.microsoft.teams2/.../EBWebView/WV2Profile_tfw/IndexedDB.
Teams keeps its store under the origin it runs at: teams.microsoft.com, or teams.cloud.microsoft
(where Teams web now runs). When the directory holds both, the one written last is read;
WHOSAID_TEAMS_ORIGIN (or --origin) forces one, and a leveldb path names its own.
The store is copied to a temp dir before reading (Teams holds a lock on it and keeps
writing); the decoded result is kept in ~/.cache/whosaid/teams-live.json keyed on the
store's file sizes and mtimes, so repeat reads while nothing changed are instant.

Chat names follow the Teams left rail: the topic when the chat has one, the other
person for a 1:1, otherwise the members' first names. With a workspace, a chat whose
messages are already ingested keeps the name those folders use (matched by message id),
and [teams.chat_names] "<chat id>" = "Name" in whosaid.toml overrides both.

Inline images stay "[image]" in the text; `live --json` adds attachments per message
(source_id, url, alt, and a local copy's path/mime/size when the app's service worker
CacheStorage or, on the Mac, its HTTP disk cache holds the image; see ImageResolver).

Decoding uses the vendored MIT ccl_chromium_reader (lib/vendor/README.md). Stdlib only.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import html
import json
import os
import posixpath
import re
import shutil
import struct
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

_LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(_LIB))
import call_account  # noqa: E402

ORIGIN = "https_teams.microsoft.com_0.indexeddb"  # the desktop app's origin, and the default
ORIGINS = (ORIGIN, "https_teams.cloud.microsoft_0.indexeddb")  # Teams web now runs at teams.cloud.microsoft
DEFAULT_CACHE = (Path.home() / "Library/Containers/com.microsoft.teams2/Data/Library/Application Support"
                 / "Microsoft/MSTeams/EBWebView/WV2Profile_tfw/IndexedDB")
# The new Mac app's HTTP disk cache: chat pictures its service worker never stored are often here
HTTP_IMAGE_CACHE = (Path.home() / "Library/Containers/com.microsoft.teams2/Data/Library/Caches/Microsoft/MSTeams"
                    / "EBWebView/WV2Profile_tfw/Cache/Cache_Data")
SCRAPER = "teams-local-cache@1"
CACHE_VERSION = 2  # 2: messages carry edited_ms (#209)
TEXT_TYPES = frozenset({"RichText/Html", "Text", "RichText", "RichText/Media_Card"})
CHAT_KINDS = frozenset({"Chat", "Meeting"})
CHANNEL_KINDS = frozenset({"Space", "Thread", "Topic"})
NOTES_ID = "48:notes"  # the self-chat
SKIP_IDS = ("48:notes", "48:notifications", "48:calllogs", "48:mentions", "48:drafts")
MENTION = "http://schema.skype.com/Mention"
REPLY = "http://schema.skype.com/Reply"


class CacheError(Exception):
    """The Teams cache is missing, unreadable or in a shape this reader does not know."""


class CopyError(CacheError):
    """The store's files could not be copied."""


# ---- where and how fresh -------------------------------------------------------------

class _CacheDir(type(Path())):
    """An IndexedDB dir as cache_dir() returns it. It carries the store a <origin>.leveldb path named, so passing
    it back to cache_dir() keeps that choice, while the same folder named afresh carries none."""

    pinned: str | None = None


def cache_dir(path: str | os.PathLike | None = None) -> Path:
    """The IndexedDB directory holding <origin>.leveldb (see origin())."""
    raw = path or os.environ.get("WHOSAID_TEAMS_CACHE") or DEFAULT_CACHE
    if isinstance(raw, _CacheDir) and not raw.name.endswith(".indexeddb.leveldb"):
        return raw
    p = _CacheDir(os.path.expanduser(str(raw)))
    if p.name.endswith(".indexeddb.leveldb"):
        d = p.parent
        d.pinned = p.name[: -len(".leveldb")]
        return d
    return p


def _origin_name(value: str) -> str:
    """WHOSAID_TEAMS_ORIGIN as a store name: teams.cloud.microsoft, https://teams.cloud.microsoft
    and https_teams.cloud.microsoft_0.indexeddb all mean https_teams.cloud.microsoft_0.indexeddb."""
    v = value.strip().rstrip("/")
    if v.endswith(".leveldb"):
        v = v[: -len(".leveldb")]
    if v.startswith("https_") and v.endswith(".indexeddb"):
        return v
    host = v.split("://", 1)[-1]
    return f"https_{host}_0.indexeddb"


def _written(ldb: Path) -> float:
    """When Teams last wrote a store: its newest file's mtime (0 when it has none)."""
    try:
        return max((f.stat().st_mtime for f in ldb.iterdir() if f.is_file() and f.name != "LOCK"), default=0)
    except OSError:
        return 0


def origin(d: Path) -> str:
    """The store name (https_<host>_0.indexeddb) to read in IndexedDB dir d.

    WHOSAID_TEAMS_ORIGIN forces one, then a cache given as a <origin>.leveldb path keeps its own;
    otherwise, of the known origins present, the one written last (the desktop app's when none is)."""
    forced = os.environ.get("WHOSAID_TEAMS_ORIGIN")
    if forced:
        return _origin_name(forced)
    pinned = getattr(d, "pinned", None)
    if pinned:
        return pinned
    present = [o for o in ORIGINS if (d / f"{o}.leveldb").is_dir()]
    if not present:
        return ORIGIN
    return max(present, key=lambda o: _written(d / f"{o}.leveldb"))


def _host(o: str) -> str:
    return o.removeprefix("https_").removesuffix("_0.indexeddb")


def _leveldb(d: Path) -> Path:
    return d / f"{origin(d)}.leveldb"


def _missing(d: Path) -> str:
    """The 'no Teams cache' message, naming every origin looked for."""
    if os.environ.get("WHOSAID_TEAMS_ORIGIN") or getattr(d, "pinned", None):
        return f"no Teams cache at {_leveldb(d)}"
    return f"no Teams cache in {d} (looked for {' and '.join(f'{o}.leveldb' for o in ORIGINS)})"


def fingerprint(d: Path) -> str:
    """Changes whenever Teams writes: names, sizes and mtimes of the store's files."""
    h = hashlib.sha256(str(CACHE_VERSION).encode())
    o = origin(d)
    for sub in (d / f"{o}.leveldb", d / f"{o}.blob"):
        if not sub.is_dir():
            continue
        for f in sorted(sub.rglob("*")):
            if f.is_file() and f.name != "LOCK":
                st = f.stat()
                h.update(f"{f.relative_to(d)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


CHAT_DBS = ("replychain-manager", "conversation-manager")


def signed_out(d: Path) -> bool | None:
    """True when the desktop app's app_settings.json (MSTeams/, three levels above its IndexedDB dir) lists
    no active user; None when there is no such file (a browser profile, a copied store) or it holds no user list."""
    try:
        users = json.loads((d.parent.parent.parent / "app_settings.json").read_text()).get("active_users")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(users, list):  # no user list at all says nothing either way
        return None
    return not users


def no_chats_error(d: Path, dbs) -> str:
    """Why a store with no chat databases has none. Signing out of Teams empties its store but keeps the
    service worker and telemetry databases, so the store looks fresh while holding nothing to read."""
    missing = " / ".join(n for n in CHAT_DBS if n not in dbs)
    out = signed_out(d)
    why = ("the Teams desktop app is signed out (app_settings.json lists no active user)" if out
           else "Teams has not synced any chats into it yet" if out is False
           else "Teams is signed out or its cache was reset")
    return f"the Teams cache holds no chats (no {missing} database): {why}"


def status(path=None) -> dict:
    d = cache_dir(path)
    ldb = _leveldb(d)
    if not ldb.is_dir():
        return {"ok": False, "cache": str(d), "error": _missing(d),
                "hint": "install and sign in to the new Teams desktop app, or set WHOSAID_TEAMS_CACHE "
                        "(and WHOSAID_TEAMS_ORIGIN to pick teams.microsoft.com or teams.cloud.microsoft)"}
    files = [f for f in ldb.iterdir() if f.is_file()]
    newest = max((f.stat().st_mtime for f in files), default=0)
    res = {"ok": True, "cache": str(d), "origin": _host(ldb.name.removesuffix(".leveldb")), "files": len(files),
           "bytes": sum(f.stat().st_size for f in files),
           "written_at": datetime.fromtimestamp(newest, timezone.utc).isoformat()[:19] + "Z",
           "written_seconds_ago": int(time.time() - newest)}
    try:  # a signed-out app keeps a fresh store with no chats in it, so freshness alone is not ok (#311)
        dbs = read_dbs(lambda dbs, _rows: set(dbs), d)
    except CacheError as e:
        return {**res, "ok": False, "chats": None, "error": str(e),
                "hint": "retry in a moment; Teams may be mid-write"}
    res["chats"] = all(n in dbs for n in CHAT_DBS)
    res["databases"] = len(dbs)
    if not res["chats"]:
        res.update(ok=False, error=no_chats_error(d, dbs),
                   hint="sign in to the Teams desktop app and open a chat, or point WHOSAID_TEAMS_CACHE "
                        "at a store that holds chats")
    return res


# ---- reading the IndexedDB store -------------------------------------------------------

def _plain(v):
    """Decoded IndexedDB values to JSON-safe plain data (undefined -> None, bytes -> str)."""
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, (bytes, bytearray)):
        try:  # V8 writes one-byte strings as Latin-1, two-byte ones as UTF-16
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(v).decode("latin-1")
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if type(v).__name__ in ("_Undefined", "Undefined"):
        return None
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)


def _snapshot(d: Path, o: str) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="whosaid-teams-"))
    try:
        for sub in (f"{o}.leveldb", f"{o}.blob"):
            src = d / sub
            if src.is_dir():
                shutil.copytree(src, tmp / sub, ignore=shutil.ignore_patterns("LOCK"))
    except OSError as e:  # shutil.Error is one: a file vanished mid-copy, or can't be read
        shutil.rmtree(tmp, ignore_errors=True)
        raise CopyError(f"could not copy the Teams cache: {type(e).__name__}") from None
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return tmp


def read_dbs(reader, path=None):
    """Call reader(dbs, rows) on a fresh copy of the store and return what it returns.

    dbs is the set of Teams database names in the store ("replychain-manager", "calendar", ...);
    rows(db, store) lists one object store's decoded records ([] when the db or store is absent;
    with keys=True, (key, value) pairs); rows.accounts maps a database
    to the account in its name. A torn copy (Teams mid-write) is retried once.
    """
    d = cache_dir(path)
    if not _leveldb(d).is_dir():
        raise CacheError(f"{_missing(d)} (set WHOSAID_TEAMS_CACHE)")
    o = origin(d)
    sys.path.insert(0, str(_LIB / "vendor"))
    from ccl_chromium_reader import ccl_chromium_indexeddb as idb  # vendored, MIT
    last: Exception | None = None
    for attempt in range(2):  # Teams may be mid-write when we copy; a second copy settles it
        try:
            snap = _snapshot(d, o)
        except CopyError:
            if attempt:
                raise
            time.sleep(0.5)
            continue
        try:
            w = idb.WrappedIndexDB(str(snap / f"{o}.leveldb"), str(snap / f"{o}.blob"))
            dbs: dict[str, int] = {}
            accounts: dict[str, str] = {}  # whose database each one is, from its name
            for x in w.database_ids:
                parts = (x.name or "").split(":")
                if len(parts) > 1 and parts[0] == "Teams":
                    if parts[1] not in dbs:
                        dbs[parts[1]] = x.dbid_no
                        got = call_account.from_db_name(x.name)
                        if got:
                            accounts[parts[1]] = got[1]

            def rows(db: str, store: str, keys: bool = False) -> list:
                if db not in dbs:
                    return []
                h = w[dbs[db]]
                if store not in h.object_store_names:
                    return []
                recs = (r for r in h[store].iterate_records() if r.value is not None)
                if keys:
                    return [(_plain(r.key.value), _plain(r.value)) for r in recs]
                return [_plain(r.value) for r in recs]

            rows.accounts = accounts
            return reader(set(dbs), rows)
        except CacheError:
            raise
        except Exception as e:  # noqa: BLE001 - a torn copy surfaces as any decode error
            last = e
            time.sleep(0.5)
        finally:
            shutil.rmtree(snap, ignore_errors=True)
    raise CacheError(f"could not decode the Teams cache: {last}")


def read_store(path=None) -> dict:
    """Raw conversations, reply chains and profiles from a copy of the store."""
    def chats(dbs, rows):
        if not all(n in dbs for n in CHAT_DBS):
            raise CacheError(no_chats_error(cache_dir(path), dbs))
        return {"conversations": rows("conversation-manager", "conversations"),
                "replychains": rows("replychain-manager", "replychains")
                + rows("replychain-manager", "replychains-2"),
                "profiles": rows("profiles", "profiles"),
                "account": rows.accounts.get("replychain-manager")}
    return read_dbs(chats, path)


# ---- message HTML to text ------------------------------------------------------------

class _Text(HTMLParser):
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "pre", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[tuple[str, str]] = []  # (tag, role) for mention / reply spans
        self.href: list[str | None] = []
        self.link_text: list[list[str]] = []
        self.images: list[dict] = []  # one ref per <img>, in order: {source_id, url, alt}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        role = a.get("itemtype") or ""
        if tag == "br":
            self.out.append("\n")
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag == "img":
            alt = (a.get("alt") or "").strip()
            self.out.append(f"[image: {alt}]" if alt and alt.lower() != "image" else "[image]")
            self.images.append(image_ref(a))
        if tag == "blockquote" and role == REPLY:
            self.out.append("\n> ")
        if role == MENTION:
            self.out.append("@")
        if tag == "a":
            self.href.append(a.get("href"))
            self.link_text.append([])
        self.stack.append((tag, role))

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            href, text = self.href.pop(), "".join(self.link_text.pop()).strip()
            if href and text and href.rstrip("/") != text.rstrip("/") and not href.startswith("mailto:"):
                self.out.append(f" ({href})")
        if tag in self.BLOCK or tag == "blockquote":
            self.out.append("\n")
        while self.stack:
            t, _ = self.stack.pop()
            if t == tag:
                break

    def handle_data(self, data):
        self.out.append(data)
        for t in self.link_text:
            t.append(data)


_OBJECT_ID_RE = re.compile(r"/objects/([^/?#]+)")
_HOSTED_ID_RE = re.compile(r"/hostedContents/([^/?#]+)")


def image_ref(attrs: dict) -> dict:
    """{source_id, url, alt} for one inline <img>: the AMS object id (itemid, else from an
    .../objects/<id>/views/... src) or a Graph hostedContents id, and the https src.
    A data: or relative src gives url None: never bytes in the JSON."""
    src = (attrs.get("src") or "").strip()
    url = src if src.lower().startswith(("https://", "http://")) else None
    sid = (attrs.get("itemid") or "").strip() or None
    if not sid and url:
        m = _OBJECT_ID_RE.search(url) or _HOSTED_ID_RE.search(url)
        sid = m.group(1) if m else None
    alt = (attrs.get("alt") or "").strip() or None
    return {"source_id": sid, "url": url, "alt": alt}


def _parse_html(content: str, message_type: str = "RichText/Html") -> tuple[str, list[dict]]:
    """(plain text, inline image refs) for one message body."""
    if not content:
        return "", []
    if message_type == "Text" and "<" not in content:
        return html.unescape(content).strip(), []
    p = _Text()
    try:
        p.feed(content)
        p.close()
        text = "".join(p.out)
    except Exception:  # noqa: BLE001 - malformed markup: keep the visible characters
        text = re.sub(r"<[^>]+>", " ", html.unescape(content))
    text = text.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip(), p.images


def html_to_text(content: str, message_type: str = "RichText/Html") -> str:
    return _parse_html(content, message_type)[0]


FILE_NAME_MAX = 120
FILE_LABELS = 20  # files named in one label; the rest are counted
_BLANK_LETTERS = str.maketrans("", "", "\u115f\u1160\u2800\u3164\uffa0")  # letters and symbols that show as nothing


def clean_file_name(name: str) -> str:
    """A file name safe to print and to put in a "[file: name]" label: it is whatever its sender typed. One line,
    no control or invisible direction characters, round brackets for square ones, the middle cut when too long."""
    if len(name) > 4096:
        name = name[:2048] + name[-2048:]
    s = " ".join(name.translate(_BLANK_LETTERS).split())
    s = "".join(c for c in s if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    s = " ".join(s.replace("[", "(").replace("]", ")").split())
    if len(s) > FILE_NAME_MAX:
        s = s[:FILE_NAME_MAX - 13] + "\u2026" + s[-12:]
    return s if any(unicodedata.category(c)[0] not in "MZ" for c in s) else "unnamed file"  # marks alone show nothing


def file_label(files: list[dict]) -> str:
    """"[file: name] [file: name]", for a message's files."""
    more = len(files) - FILE_LABELS
    return " ".join(f"[file: {f['name']}]" for f in files[:FILE_LABELS]) + (
        f" and {more} more file{'s' if more > 1 else ''}" if more > 0 else "")


PREVIEW_URL_MAX = 2048


def _bare_url(url) -> tuple | None:
    """(host, port, path) of a link, spelled one way, to tell whether two name the same file: no scheme, sign-in
    name, usual port, query, fragment, letter case, escapes or dot segments. None when it is not a usable link."""
    try:
        u = urlsplit(url)
        host, port = (u.hostname or "").rstrip("."), u.port
    except (ValueError, TypeError, AttributeError):
        return None
    if not isinstance(url, str) or not host:
        return None
    path = u.path
    for _ in range(4):  # escapes of escapes
        path = unquote(path)
    return host, None if port in (80, 443) else port, posixpath.normpath("/" + path.lstrip("/")).casefold()


def file_refs(props: dict) -> list[dict]:
    """The files attached to one message (properties.files, a JSON string or a list), in order:
    {name (cleaned), type (the extension, lower case, or None), preview (an image ref, or None)}. Never a link to
    the file."""
    files = props.get("files")
    if isinstance(files, str):
        try:
            files = json.loads(files)
        except (ValueError, RecursionError):
            return []
    out = []
    for f in files if isinstance(files, list) else []:
        if not isinstance(f, dict):
            continue
        info = f.get("fileInfo") if isinstance(f.get("fileInfo"), dict) else {}
        links = [d.get(k) for d in (f, info) for k in ("objectUrl", "fileUrl", "shareUrl")]
        name = next((n for n in (f.get("fileName"), f.get("title")) if isinstance(n, str) and n.strip()), "")
        if not (name or f.get("fileType") or f.get("type") or any(links)):
            continue
        ext = f.get("fileType") or f.get("type")
        ext = ext.lower().lstrip(".") if isinstance(ext, str) else ""
        shot = f.get("filePreview")
        url = shot.get("previewUrl") if isinstance(shot, dict) else None
        if (not isinstance(url, str) or len(url) > PREVIEW_URL_MAX or not re.fullmatch(r"https?://[!-~]+", url)
                or (bare := _bare_url(url)) is None or bare in map(_bare_url, links)):
            url = None  # printed as is, so short plain ASCII; and never the file's own link
        out.append({"name": clean_file_name(name), "type": ext if re.fullmatch(r"[a-z0-9_+-]{1,12}", ext) else None,
                    "preview": image_ref({"src": url, "alt": None}) if url else None})
    return out


def html_images(content: str, message_type: str = "RichText/Html") -> list[dict]:
    """The inline image refs of one message body, in order ([] when it has none)."""
    return _parse_html(content, message_type)[1]


# ---- decoding records into chats and messages -----------------------------------------

def _first(*vals):
    for v in vals:
        if v not in (None, ""):
            return v
    return None


def _oid(mri: str) -> str:
    return mri.rsplit(":", 1)[-1] if mri else ""


def _first_name(name: str) -> str:
    return (name or "").split()[0] if (name or "").split() else name


def _edit_ms(props: dict) -> int | None:
    """When the message was last edited (the app keeps it as a ms-epoch string), else None."""
    for k in ("edittime", "editedTime"):
        try:
            v = int(float(props.get(k) or 0))
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return None


def decode(raw: dict, channels: bool = False, notes: bool = False) -> dict:
    """{self, chats, messages} from read_store() output. Pure: tests feed it plain dicts.

    notes keeps the self-chat (48:notes), which is skipped otherwise.
    messages: {chat_id, author, author_mri, self, epoch_ms, server_ms (server arrival, else the id), message_id,
              text, edited, edited_ms,
              images (inline image refs {source_id, url, alt}, only when the message has some),
              files (attached files {name, type, preview}, only when the message has some),
              file_only (True, only on a message that is nothing but files: its text is our "[file: name]" label,
              not something the author typed)}
    chats:    {id: {id, kind, topic, members: [names], name (left-rail guess), last_ms}}
    """
    kinds = CHAT_KINDS | (CHANNEL_KINDS if channels else frozenset())
    convs = {c.get("id"): c for c in raw.get("conversations") or [] if isinstance(c, dict) and c.get("id")}
    names: dict[str, str] = {}
    for p in raw.get("profiles") or []:
        if isinstance(p, dict) and p.get("mri") and p.get("displayName"):
            names[p["mri"]] = p["displayName"]
    msgs: dict[tuple[str, str], dict] = {}
    for chain in raw.get("replychains") or []:
        for m in ((chain or {}).get("messageMap") or {}).values():
            if not isinstance(m, dict):
                continue
            creator = m.get("creator") or ""
            dn = _first(m.get("imDisplayName"), m.get("fromDisplayNameInToken"))
            if creator and dn:
                names.setdefault(creator, dn)
            cid = m.get("conversationId") or chain.get("conversationId")
            mid = str(m.get("id") or "")
            if not cid or not mid or mid.startswith("-"):  # -1: a send still pending; the server copy follows
                continue
            key = (cid, mid)
            prev = msgs.get(key)
            if prev is None or str(m.get("version") or "") >= str(prev.get("version") or ""):
                msgs[key] = m
    # self: the author of notes-to-self, else whoever writes in the most conversations
    note_authors = [m.get("creator") for (cid, _), m in msgs.items() if cid == "48:notes" and m.get("creator")]
    presence: dict[str, set] = {}
    for (cid, _), m in msgs.items():
        kind = (convs.get(cid) or {}).get("type")
        if m.get("creator") and not cid.startswith("48:") and kind not in CHANNEL_KINDS:
            presence.setdefault(m["creator"], set()).add(cid)
    for cid in convs:  # a 1:1 id names both people: 19:<oid>_<oid>@unq.gbl.spaces
        if cid.endswith("@unq.gbl.spaces"):
            for o in cid.split(":", 1)[-1].split("@", 1)[0].split("_"):
                for k in presence:
                    if _oid(k) == o:
                        presence[k].add("pair:" + cid)
    self_mri = note_authors[0] if note_authors else (max(presence, key=lambda k: len(presence[k])) if presence else "")
    me = {"mri": self_mri, "name": names.get(self_mri, "")}

    chats: dict[str, dict] = {}
    out = []
    for (cid, mid), m in msgs.items():
        self_chat = notes and cid == NOTES_ID  # notes-to-self, only for a read-back of a send there (#288)
        if cid.startswith(SKIP_IDS) and not self_chat:
            continue
        conv = convs.get(cid) or {}
        kind = conv.get("type") or ("Chat" if cid.endswith("@unq.gbl.spaces") else "")
        if kind and kind not in kinds and not self_chat:
            continue
        if (m.get("messageType") or "") not in TEXT_TYPES:
            continue
        props = m.get("properties") or {}
        if m.get("deletionInfo") or props.get("deletetime") or props.get("deletedTime"):
            continue
        text, images = _parse_html(m.get("content") or "", m.get("messageType") or "")
        files = file_refs(props)
        file_only = not text and bool(files)
        if file_only:
            text = file_label(files)
        if not text:
            continue
        try:
            ms = int(float(_first(m.get("originalArrivalTime"), m.get("clientArrivalTime"), mid) or 0))
        except (TypeError, ValueError):
            continue
        try:  # the server's clock only: its arrival time, else the id it assigned (epoch ms); never the client's
            server_ms = int(float(_first(m.get("originalArrivalTime"), mid) or 0)) or None
        except (TypeError, ValueError):
            server_ms = None
        creator = m.get("creator") or ""
        author = names.get(creator) or _first(m.get("imDisplayName"), m.get("fromDisplayNameInToken")) or "Unknown"
        out.append({"chat_id": cid, "author": author, "author_mri": creator, "self": bool(creator) and creator == self_mri,
                    "epoch_ms": ms, "server_ms": server_ms, "message_id": mid, "text": text,
                    "edited": bool(props.get("edittime") or props.get("editedTime")),
                    "edited_ms": _edit_ms(props), **({"images": images} if images else {}),
                    **({"files": files} if files else {}), **({"file_only": True} if file_only else {})})
        c = chats.setdefault(cid, {"id": cid, "kind": kind or "Chat",
                                   "topic": ((conv.get("threadProperties") or {}).get("topic") or "").strip(),
                                   "members": set(), "last_ms": 0})
        if creator and creator != self_mri:
            c["members"].add(creator)
        c["last_ms"] = max(c["last_ms"], ms)
    for cid, c in chats.items():
        if cid.endswith("@unq.gbl.spaces") and ":" in cid:  # 1:1: 19:<oid>_<oid>@unq.gbl.spaces
            pair = cid.split(":", 1)[1].split("@", 1)[0].split("_")
            other = [o for o in pair if o and o != _oid(self_mri)]
            for o in other:
                c["members"].add(next((k for k in names if _oid(k) == o), f"8:orgid:{o}"))
        member_names = sorted(names.get(k) or k for k in c["members"])
        c["members"] = member_names
        c["name"] = rail_name(c)
    out.sort(key=lambda x: (x["epoch_ms"], x["message_id"]))
    return {"self": me, "chats": chats, "messages": out, "rosters": rosters(convs, names, self_mri)}


def rosters(convs: dict, names: dict, self_mri: str) -> dict:
    """chat id -> {id, topic, members, short_title, long_title, one_on_one} for every plain chat the
    store knows, from the conversation record itself: members[] and Teams' own titles. Unlike "chats"
    (built from cached messages, so a group where one person has posted looks like a 1:1 with them),
    this is the full roster, the user excluded. Ingest names stay on "chats"; this is for finding a chat."""
    out = {}
    me = _oid(self_mri) if self_mri else ""
    for cid, conv in convs.items():
        kind = conv.get("type") or ("Chat" if str(cid).endswith("@unq.gbl.spaces") else "")
        if kind != "Chat" or str(cid).startswith(SKIP_IDS):
            continue
        ct = conv.get("chatTitle") if isinstance(conv.get("chatTitle"), dict) else {}
        avatars = {a.get("mri"): a.get("displayName") for a in ct.get("avatarUsersInfo") or []
                   if isinstance(a, dict) and a.get("mri") and a.get("displayName")}
        members = []
        for x in conv.get("members") or []:
            mri = x.get("id") if isinstance(x, dict) else x if isinstance(x, str) else None
            if not mri or mri == self_mri or (me and _oid(mri) == me):
                continue
            members.append(names.get(mri) or avatars.get(mri) or mri)
        out[cid] = {"id": cid, "topic": ((conv.get("threadProperties") or {}).get("topic") or "").strip(),
                    "members": sorted(members), "short_title": (ct.get("shortTitle") or "").strip(),
                    "long_title": (ct.get("longTitle") or "").strip(),
                    "one_on_one": str(cid).endswith("@unq.gbl.spaces")}
    return out


def split_members(name: str) -> list[str]:
    """The people a chat name lists: "Ann Lee, Bo Chen", "Ann and Bo Chen", "Ann, Bo, and Cy Dee"."""
    return [w.strip() for w in re.split(r",\s*(?:and\s+)?|\s+and\s+", name or "") if w.strip()]


def same_people(want: list[str], members: list[str]) -> bool:
    """WANT names exactly MEMBERS, in any order: one each, by full name or (when only one member has it)
    first name."""
    if not want or len(want) != len(members):
        return False
    left = [m.lower() for m in members]
    for w in (x.lower() for x in want):
        hits = [m for m in left if m == w] or [m for m in left if m.startswith(w + " ")]
        if len(hits) != 1:
            return False
        left.remove(hits[0])
    return True


def roster_fits(r: dict | None, name: str) -> bool:
    """NAME (a draft's recipient) describes this chat: its topic or a Teams title, or for an untitled chat
    its member set (one person: the 1:1 only, never a group where only they posted)."""
    if not r:
        return False
    n = (name or "").strip().lower()
    if not n:
        return False
    if r.get("topic") and r["topic"].lower() == n:
        return True
    want = split_members(name)
    if len(want) == 1:
        return bool(r.get("one_on_one")) and same_people(want, r.get("members") or [])
    if r.get("one_on_one"):
        return False
    if (r.get("short_title") or "").lower() == n and "+" not in n:
        return True
    return same_people(want, r.get("members") or [])


def rail_name(chat: dict) -> str:
    """The left-rail label: topic, else the other person (1:1), else members' first names."""
    if chat.get("topic"):
        return chat["topic"]
    members = [m for m in chat.get("members") or [] if not m.startswith("8:")]
    if len(members) == 1:
        return members[0]
    if members:
        return ", ".join(_first_name(m) for m in members)
    return chat.get("id", "")


# ---- cached load ---------------------------------------------------------------------

def _cache_file() -> Path:
    base = os.environ.get("WHOSAID_CACHE_DIR") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "whosaid")
    return Path(base) / "teams-live.json"


def load(path=None, channels: bool = False, use_cache: bool = True, notes: bool = False) -> dict:
    """decode(read_store()) with a cache keyed on the store's fingerprint. notes keeps the self-chat (48:notes),
    which every other reader hides; only a read-back of a send there asks for it (#288)."""
    d = cache_dir(path)
    if not _leveldb(d).is_dir():
        raise CacheError(f"{_missing(d)} (set WHOSAID_TEAMS_CACHE)")
    fp = fingerprint(d) + (":channels" if channels else "") + (":notes" if notes else "") + ":rosters1:account1:images1:files1:server1:named1"  # bump when decode()'s output grows
    cf = _cache_file()
    if use_cache:
        try:
            got = json.loads(cf.read_text())
            if got.get("fingerprint") == fp:
                got["data"]["cached"] = True
                return got["data"]
        except (OSError, ValueError, KeyError):
            pass
    t0 = time.time()
    raw = read_store(d)
    data = decode(raw, channels=channels, notes=notes)
    data["account"] = raw.get("account")  # the signed-in account these messages were read for
    data["chats"] = {k: v for k, v in data["chats"].items()}
    data["read_seconds"] = round(time.time() - t0, 1)
    data["read_at"] = datetime.now(timezone.utc).isoformat()[:19] + "Z"
    data["cache"] = str(d)
    data["cached"] = False
    if use_cache:
        try:
            cf.parent.mkdir(parents=True, exist_ok=True)
            tmp = cf.with_suffix(".tmp")
            # errors: a half surrogate from the store has no UTF-8 form, and must not fail the read
            tmp.write_text(json.dumps({"fingerprint": fp, "data": data}, ensure_ascii=False), encoding="utf-8",
                           errors="replace")
            os.chmod(tmp, 0o600)
            tmp.replace(cf)
        except OSError:
            pass
    return data


# ---- inline images: refs to local files -------------------------------------------------
#
# The app's service worker keeps fetched responses in Chromium CacheStorage, one Simple
# Cache entry file (<hash>_0) per request: a 24-byte header (magic, version, key length,
# key hash), the request URL as the key, then the response body (stream 1) up to an EOF
# record. An inline image the app has shown may sit there under its AMS URL
# (.../objects/<id>/views/imgo). The new Mac app's HTTP disk cache holds the same kind of
# files, more of them (HttpImageIndex). We read those files and copy the body out; Teams' own
# files are never written, and nothing is fetched from the network.

_SC_MAGIC = 0xFCFB6D1BA7725C30
_SC_EOF = struct.pack("<Q", 0xF4FA6F45970D41D8)
_SC_HEADER = 24
IMAGE_MAX_BYTES = 25 * 1024 * 1024
_SNIFF = ((b"\x89PNG\r\n\x1a\n", "image/png", "png"), (b"\xff\xd8\xff", "image/jpeg", "jpg"),
          (b"GIF87a", "image/gif", "gif"), (b"GIF89a", "image/gif", "gif"))


def sniff_image(blob: bytes) -> tuple[str, str] | None:
    """(mime, ext) from the first bytes, for png/jpeg/gif/webp only; None otherwise (no SVG)."""
    for magic, mime, ext in _SNIFF:
        if blob.startswith(magic):
            return mime, ext
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def image_cache_storage(path=None) -> Path:
    """The app's CacheStorage dir: WHOSAID_TEAMS_IMAGE_CACHE, else beside the IndexedDB dir."""
    env = os.environ.get("WHOSAID_TEAMS_IMAGE_CACHE")
    if env:
        return Path(os.path.expanduser(env))
    return cache_dir(path).parent / "Service Worker" / "CacheStorage"


def http_image_cache(path=None) -> Path | None:
    """The app's HTTP disk cache, the second place to look for a picture. None when WHOSAID_TEAMS_IMAGE_CACHE names
    the one place to look, or when the messages come from another store than the Mac app's own."""
    if os.environ.get("WHOSAID_TEAMS_IMAGE_CACHE") or str(cache_dir(path)) != str(DEFAULT_CACHE):
        return None
    return HTTP_IMAGE_CACHE


def images_out_dir() -> Path:
    """Where copied images go: ~/.cache/whosaid/teams-images (INBOX's allowed dir)."""
    return _cache_file().parent / "teams-images"


def _cache_key(f: Path) -> str | None:
    """The key of one Simple Cache entry, or None when its header is torn. OSError when it can't be read."""
    with open(f, "rb") as fh:
        head = fh.read(_SC_HEADER)
        if len(head) < _SC_HEADER:
            return None
        magic, _ver, klen, _kh = struct.unpack_from("<QIII", head)
        if magic != _SC_MAGIC or not 0 < klen < 16384:
            return None
        key = fh.read(klen)
        return key.decode("utf-8", "replace") if len(key) == klen else None  # cut short: still being written


def _cache_body(f: Path) -> bytes | None:
    """The response body of one Simple Cache entry, or None when torn or too big."""
    try:
        if f.stat().st_size > IMAGE_MAX_BYTES + 65536:
            return None
        b = f.read_bytes()
    except OSError:
        return None
    if len(b) < _SC_HEADER or struct.unpack_from("<Q", b)[0] != _SC_MAGIC:
        return None
    start = _SC_HEADER + struct.unpack_from("<I", b, 12)[0]
    end = b.find(_SC_EOF, start)
    return b[start:end] if end > start else None


IMAGE_FETCH_HOSTS = ("teams.microsoft.com", "teams.cloud.microsoft", "teams.live.com", "asm.skype.com",
                     "graph.microsoft.com")
IMAGE_FETCH_SECONDS = 15  # one image's fetch in the page
IMAGE_FETCH_BUDGET = 90   # every fetch of one run


def fetch_hosts() -> tuple[str, ...]:
    """Hosts --fetch-images may GET from: WHOSAID_TEAMS_IMAGE_HOSTS (comma list), else Teams' own."""
    env = os.environ.get("WHOSAID_TEAMS_IMAGE_HOSTS", "").strip()
    return tuple(h.strip().lower().lstrip(".") for h in env.split(",") if h.strip()) if env else IMAGE_FETCH_HOSTS


def fetchable(url: str | None) -> bool:
    """An https URL on a Teams image host: a message body can name any src, so nothing else is fetched."""
    try:
        u = urlsplit(url or "")
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and bool(host) and any(host == h or host.endswith("." + h) for h in fetch_hosts())


# Runs in the Teams page: the service worker's cache first, then a GET with the page's own session.
# It returns base64 for the bytes and never navigates, clicks, types or posts.
_JS_FETCH = r"""(async () => {
  const url = %(url)s, max = %(max)d;
  const read = async (r, via) => {
    if (!r) return null;
    if (!r.ok) return {via, status: r.status};
    const b = await r.blob();
    if (b.size > max) return {via, status: r.status, error: 'too big: ' + b.size + ' bytes'};
    const d = await new Promise((ok, no) => {
      const f = new FileReader(); f.onload = () => ok(f.result); f.onerror = () => no(f.error); f.readAsDataURL(b);
    });
    return {via, status: r.status, data: String(d).split(',')[1] || ''};
  };
  try {
    const hit = await read(await caches.match(url, {ignoreSearch: true}), 'cache');
    if (hit && hit.data !== undefined) return hit;
  } catch (e) {}
  const ac = new AbortController(), t = setTimeout(() => ac.abort(), %(ms)d);
  try { return await read(await fetch(url, {method: 'GET', credentials: 'include', signal: ac.signal}), 'fetch'); }
  catch (e) { return {via: 'fetch', error: String((e && e.message) || e)}; }
  finally { clearTimeout(t); }
})()"""


class TeamsFetcher:
    """Fetches an image through the running Teams app's DevTools port, read-only: one page socket that
    sends only Runtime.evaluate (teams_live_transcript.ReadOnlyCDP), a GET per image, nothing typed."""

    def __init__(self, port: int, cdp_class=None, budget: float = IMAGE_FETCH_BUDGET):
        self.port, self.cdp_class = port, cdp_class
        self.deadline = time.monotonic() + budget
        self.cdp = None
        self.error: str | None = None  # set once the port or page is out of reach: no more tries
        self.attempted = self.fetched = 0
        self.failed: list[dict] = []

    def _connect(self):
        import teams_live_transcript as tlt
        try:
            cls = self.cdp_class or tlt.ReadOnlyCDP
            pages = [p for p in tlt.http_json(self.port, "/json/list")
                     if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
            pages.sort(key=lambda p: 0 if fetchable(p.get("url")) or "teams" in (p.get("url") or "") else 1)
            if not pages:
                raise tlt.LiveError(f"no page on the Teams DevTools port {self.port}", 6)
            self.cdp = cls(pages[0]["webSocketDebuggerUrl"], timeout=IMAGE_FETCH_SECONDS + 5)
        except tlt.LiveError as e:
            self.error = str(e)
        except ImportError as e:  # websockets: `whosaid teams live` adds it with uv
            self.error = f"--fetch-images needs the websockets package ({e}); run it as `whosaid teams live`"

    def fetch(self, url: str) -> bytes | None:
        if self.error:
            return None
        if time.monotonic() > self.deadline:
            self.failed.append({"url": url, "error": "skipped: this run's fetch time is used up"})
            return None
        if self.cdp is None:
            self._connect()
            if self.error:
                return None
        self.attempted += 1
        import base64
        import teams_live_transcript as tlt
        try:
            r = self.cdp.ev(_JS_FETCH % {"url": json.dumps(url), "max": IMAGE_MAX_BYTES,
                                         "ms": IMAGE_FETCH_SECONDS * 1000})
        except tlt.LiveError as e:
            self.failed.append({"url": url, "error": str(e)})
            return None
        if not isinstance(r, dict) or r.get("data") is None:
            r = r if isinstance(r, dict) else {}
            why = r.get("error") or (f"HTTP {r['status']}" if r.get("status") else "no reply")
            self.failed.append({"url": url, "error": f"{r.get('via', 'fetch')}: {why}"})
            return None
        try:
            blob = base64.b64decode(r["data"], validate=True)
        except (ValueError, TypeError):
            self.failed.append({"url": url, "error": "bad base64 from the page"})
            return None
        if not sniff_image(blob):
            self.failed.append({"url": url, "error": "not a png, jpeg, gif or webp"})
            return None
        self.fetched += 1
        return blob

    def report(self) -> dict:
        return {"port": self.port, "attempted": self.attempted, "fetched": self.fetched,
                "failed": self.failed, "error": self.error}

    def close(self) -> None:
        if self.cdp is not None:
            self.cdp.close()
            self.cdp = None


HTTP_SCAN_SECONDS = 5  # reading new entry headers in the HTTP disk cache, per run
_INDEX_VERSION = 1
_ENTRY_RE = re.compile(r"[0-9A-Za-z]+_0")


def _view_rank(url: str) -> int:
    """The full-size view first, then the original, then whatever was cached."""
    return 0 if "imgpsh_fullsize" in url else 1 if url.endswith("/imgo") else 2


class HttpImageIndex:
    """Which entry files of the app's HTTP disk cache hold which AMS object, read-only toward Teams.

    The folder holds thousands of entries named by a hash of their key, so an entry's header is read once and
    remembered (object ids and entry names only) in ~/.cache/whosaid/teams-image-index.json. While the folder's
    mtime stands, a hit or a miss needs no listing; after a change only names not seen before are read. An entry
    with a torn header is kept with its mtime and read again only when that changes; one that could not be opened
    is not remembered, so the next run tries it again. One run
    spends at most HTTP_SCAN_SECONDS on it, keeps what it learned, and the next run goes on from there."""

    def __init__(self, folder: Path, index: Path):
        self.folder, self.index = folder, index
        self._objects: dict[str, list] | None = None

    def _load(self) -> tuple[set[str], dict[str, int], dict[str, list], int | None]:
        """(names read, unreadable names and their mtime, object id to [view rank, name], the folder's mtime)"""
        try:
            d = json.loads(self.index.read_text())
            if d["version"] == _INDEX_VERSION and d["folder"] == str(self.folder):
                objects = {str(k): [[int(r), str(n)] for r, n in v] for k, v in d["objects"].items()}
                if all(_ENTRY_RE.fullmatch(n) for v in objects.values() for _, n in v) and \
                        all(isinstance(n, str) for n in d["seen"]):
                    return set(d["seen"]), {str(n): int(t) for n, t in d["bad"].items()}, objects, d["mtime_ns"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            pass
        return set(), {}, {}, None

    def _save(self, seen: set[str], bad: dict[str, int], objects: dict[str, list], mtime_ns: int | None) -> None:
        tmp = None
        try:
            self.index.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.index.parent, prefix=".img-index-")  # mode 0600
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": _INDEX_VERSION, "folder": str(self.folder), "mtime_ns": mtime_ns,
                           "seen": sorted(seen), "bad": bad, "objects": objects}, fh)
            os.replace(tmp, self.index)
        except (OSError, ValueError):
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _bad_unchanged(self, bad: dict[str, int]) -> bool:
        try:
            return all(os.lstat(self.folder / n).st_mtime_ns == t for n, t in bad.items())
        except (OSError, ValueError):
            return False

    def _scan(self) -> dict[str, list]:
        seen, bad, objects, known_mtime = self._load()
        deadline = time.monotonic() + HTTP_SCAN_SECONDS
        listed: set[str] = set()
        done = False  # every entry listed
        retry = False  # an entry could not be looked at: no permission, too many open files
        try:
            mtime = os.stat(self.folder).st_mtime_ns  # before the listing: a later change shows next time
            if mtime == known_mtime and self._bad_unchanged(bad):
                return objects
            with os.scandir(self.folder) as entries:
                for e in entries:
                    if time.monotonic() > deadline:
                        break
                    if not _ENTRY_RE.fullmatch(e.name):
                        continue
                    listed.add(e.name)
                    if e.name in seen:
                        continue
                    try:
                        at = e.stat(follow_symlinks=False).st_mtime_ns  # before the read
                        if bad.get(e.name) == at:
                            continue
                        key = _cache_key(Path(e.path)) if e.is_file(follow_symlinks=False) else None
                    except FileNotFoundError:  # the app dropped it meanwhile
                        listed.discard(e.name)
                        continue
                    except OSError:
                        bad.pop(e.name, None)
                        retry = True
                        continue
                    if key is None:  # torn, or still being written
                        bad[e.name] = at
                        continue
                    bad.pop(e.name, None)
                    seen.add(e.name)
                    url = key.rsplit(" ", 1)[-1].split("?", 1)[0]  # the page's origin comes first
                    m = _OBJECT_ID_RE.search(url)
                    if m:
                        objects.setdefault(m.group(1), []).append([_view_rank(url), e.name])
                else:
                    done = True
        except OSError:  # no folder, or no permission to read it
            return objects
        if done:  # forget entries the app dropped
            seen &= listed
            bad = {n: t for n, t in bad.items() if n in listed}
            objects = {k: kept for k, v in objects.items() if (kept := [x for x in v if x[1] in listed])}
        self._save(seen, bad, objects, mtime if done and not retry else None)
        return objects

    def files(self, source_id: str) -> list[Path]:
        """The entry files of one object, best view first ([] when there is none)."""
        if self._objects is None:
            self._objects = self._scan()
        return [self.folder / n for _, n in sorted(self._objects.get(source_id) or [])]


class ImageResolver:
    """Finds an inline image in the app's cache and copies it out, read-only toward Teams: the service worker's
    CacheStorage first, then (http, for an image with an AMS object id) the HTTP disk cache. With a
    fetcher, an image both lack is fetched through the running app instead."""

    def __init__(self, storage: Path | None, out: Path, fetcher: TeamsFetcher | None = None,
                 http: HttpImageIndex | None = None):
        self.storage, self.out, self.fetcher, self.http = storage, out, fetcher, http
        self._keys: list[tuple[str, Path]] | None = None

    def keys(self) -> list[tuple[str, Path]]:
        if self._keys is None:
            self._keys = []
            try:
                found = sorted(self.storage.glob("*/*/*_0")) if self.storage is not None and self.storage.is_dir() else []
            except OSError:  # no permission to read it: the same as not there
                found = []
            if found:
                for f in found:
                    try:
                        k = _cache_key(f)
                    except OSError:
                        continue
                    if k:
                        self._keys.append((k.split("?", 1)[0], f))
        return self._keys

    def find(self, ref: dict) -> Path | None:
        sid, url = ref.get("source_id"), ref.get("url")
        hits = []
        for k, f in self.keys():
            if (sid and (f"/objects/{sid}/" in k or f"/hostedContents/{sid}/" in k)) or (url and k == url.split("?", 1)[0]):
                hits.append((k, f))
        hits.sort(key=lambda h: (_view_rank(h[0]), h[0]))
        return hits[0][1] if hits else None

    def store(self, blob: bytes) -> tuple[Path, str] | None:
        """Write blob to out/<sha256>.<ext> (0600, atomically); (path, mime), or None when not an image."""
        kind = sniff_image(blob) if blob else None
        if not kind or len(blob) > IMAGE_MAX_BYTES:
            return None
        mime, ext = kind
        dest = self.out / f"{hashlib.sha256(blob).hexdigest()}.{ext}"
        try:
            if not dest.is_file() or dest.stat().st_size != len(blob):
                self.out.mkdir(parents=True, exist_ok=True)
                os.chmod(self.out, 0o700)
                fd, tmp = tempfile.mkstemp(dir=self.out, prefix=".img-")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(blob)
                os.chmod(tmp, 0o600)
                os.replace(tmp, dest)
        except OSError:
            return None
        return dest, mime

    def resolve(self, ref: dict, fetch: bool = True) -> dict:
        """The attachments entry of one ref. fetch=False: from disk only, even with a fetcher."""
        entry = {"kind": "image", "path": None, "mime": None, "size": None,
                 "source_id": ref.get("source_id"), "url": ref.get("url"), "alt": ref.get("alt")}
        if not (ref.get("source_id") or ref.get("url")):
            return entry
        f = self.find(ref)
        blob = _cache_body(f) if f else None
        got = self.store(blob) if blob else None
        if got is None and self.http is not None and ref.get("source_id") and not _HOSTED_ID_RE.search(ref.get("url") or ""):
            for f in self.http.files(ref["source_id"]):
                blob = _cache_body(f)
                got = self.store(blob) if blob else None
                if got is not None:
                    break
        if got is None and fetch and self.fetcher is not None and fetchable(ref.get("url")):
            blob = self.fetcher.fetch(ref["url"])
            got = self.store(blob) if blob else None
        if got is None:
            return entry
        dest, mime = got
        entry.update(path=str(dest.resolve()), mime=mime, size=len(blob))
        return entry


def attachments(refs: list[dict], resolver: ImageResolver) -> list[dict]:
    """INBOX's attachments field for one message's image refs, in message order."""
    return [resolver.resolve(r) for r in refs]


def file_attachments(files: list[dict], resolver: ImageResolver) -> list[dict]:
    """One entry per attached file. The file itself is not in the app's cache, so path, mime and size stay None;
    preview is the picture the app shows for it (an image entry, like an inline image's), or None. It is only looked
    up on disk: --fetch-images is for pictures in the text, never for anything of an attached file."""
    return [{"kind": "file", "name": f["name"], "type": f["type"], "path": None, "mime": None, "size": None,
             "preview": resolver.resolve(f["preview"], fetch=False) if f.get("preview") else None} for f in files]


# ---- naming chats against a workspace --------------------------------------------------

def workspace_names(ws: Path | None) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """(message id -> chat name, chat id -> chat name, [teams.chat_names] overrides)."""
    by_mid: dict[str, str] = {}
    by_cid: dict[str, str] = {}
    overrides: dict[str, str] = {}
    if not ws or not Path(ws).is_dir():
        return by_mid, by_cid, overrides
    try:
        import wsconfig
        t = (wsconfig.load_config(Path(ws)).get("teams") or {})
        overrides = {str(k): str(v) for k, v in (t.get("chat_names") or {}).items()}
    except Exception:  # noqa: BLE001 - a broken toml must not stop a read
        pass
    for sc in Path(ws).glob("*/teams.diarization.json"):
        try:
            data = json.loads(sc.read_text())
        except (OSError, ValueError):
            continue
        src = data.get("source") or {}
        if src.get("kind") != "teams-chat" or not src.get("chat_name"):
            continue
        if src.get("chat_id"):
            by_cid.setdefault(src["chat_id"], src["chat_name"])
        for seg in data.get("segments") or []:
            mid = str(seg.get("mid") or seg.get("message_id") or "")
            if mid:
                by_mid[mid] = src["chat_name"]
    return by_mid, by_cid, overrides


def workspace_edits(ws: Path | None) -> dict[str, tuple[str, int]]:
    """message id -> (ingested text, the newest of its edited_ms and its folder's scraped_at, in ms),
    over the workspace's Teams chat folders: an edit older than that is already in the text."""
    out: dict[str, tuple[str, int]] = {}
    if not ws or not Path(ws).is_dir():
        return out
    for sc in Path(ws).glob("*/teams.diarization.json"):
        try:
            data = json.loads(sc.read_text())
        except (OSError, ValueError):
            continue
        src = data.get("source") or {}
        if src.get("kind") != "teams-chat":
            continue
        try:
            seen = int(datetime.fromisoformat(str(src.get("scraped_at")).replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            seen = 0
        for seg in data.get("segments") or []:
            mid = str(seg.get("mid") or seg.get("message_id") or "")
            if mid:
                out[mid] = (str(seg.get("text") or ""), max(int(seg.get("edited_ms") or 0), seen))
    return out


def _edited_since(m: dict, known: tuple[str, int] | None) -> bool:
    """The cache holds an edit of an ingested message that the workspace doesn't have yet."""
    if not known or not m.get("edited_ms"):
        return False
    text, seen = known
    return m["edited_ms"] > seen and m["text"] != text


_DEDUPE_SUFFIX = re.compile(r"\s+\([a-z]+ [0-9a-f]{6}\)$")  # "Name (chat 1a2b3c)", added below


def _named(people) -> list[str]:
    return [m for m in people or [] if m and not str(m).startswith("8:")]


def _guess(c: dict, roster: dict | None) -> str:
    """The rail guess, but an untitled group is named from its roster (#264): built from cached messages
    alone, a group where only Bob has posted would be named "Bob Builder", like the 1:1 with Bob, and one
    where nobody else has posted would get its raw id."""
    if c.get("topic") or str(c.get("id", "")).endswith("@unq.gbl.spaces") or not _named((roster or {}).get("members")):
        return c.get("name") or c.get("id", "")
    return rail_name({"id": c.get("id", ""), "members": sorted(set(_named(roster["members"])) | set(_named(c.get("members"))))})


def _fits(cid: str, c: dict, roster: dict | None, name: str) -> bool:
    """An inherited name (a folder's, or the one its messages vote for) still describes the chat's real
    participants (#264). A 1:1 id names both people, so its name must name the other one; an untitled group
    with a known roster is never named as just one of its members, or by its raw id. When the participants
    can't be told (an unresolved id, no roster), the inherited name stands."""
    if not name:
        return False
    if name == cid or re.fullmatch(r"\d+:\S+@(?:thread\.\w+|unq\.gbl\.spaces)", name):  # a raw chat id
        return False
    if cid.endswith("@unq.gbl.spaces"):
        other = _named(c.get("members"))
        if not other:
            return True
        return any(re.search(r"(?<!\w)" + re.escape(w.lower()) + r"(?!\w)", name.lower())
                   for o in other for w in (o, _first_name(o)))
    members = _named((roster or {}).get("members"))
    if c.get("topic") or len(members) < 2:
        return True
    return _DEDUPE_SUFFIX.sub("", name) not in members


def _name_chats(data: dict, ws: Path | None) -> tuple[dict[str, str], set[str]]:
    """(chat id -> name, the chat ids whose name a workspace folder records but no longer fits)."""
    by_mid, by_cid, overrides = workspace_names(ws)
    rosters_ = data.get("rosters") or {}
    votes: dict[str, dict[str, int]] = {}
    for m in data["messages"]:
        n = by_mid.get(m["message_id"])
        if n:
            v = votes.setdefault(m["chat_id"], {})
            v[n] = v.get(n, 0) + 1
    out: dict[str, str] = {}
    pinned = set()  # names set by an override or a folder that records this chat id
    stale = set()  # a folder records this chat id under a name that names the wrong people
    for cid, c in data["chats"].items():
        r = rosters_.get(cid)
        fits = lambda n: _fits(cid, c, r, n)  # noqa: E731
        good_votes = {n: k for n, k in (votes.get(cid) or {}).items() if fits(n)}
        if cid in overrides:
            out[cid] = overrides[cid]
            pinned.add(cid)
        elif cid in by_cid and fits(by_cid[cid]):
            out[cid] = by_cid[cid]
            pinned.add(cid)
        elif good_votes:
            out[cid] = max(good_votes.items(), key=lambda kv: kv[1])[0]
        else:
            out[cid] = _guess(c, r) or cid
        if cid in by_cid and cid not in pinned:
            stale.add(cid)
        votes[cid] = good_votes
    # Two chats with one name (two people called the same, a meeting chat titled like a 1:1) would
    # land in each other's name-only folders. The chat that owns the name keeps it: pinned, else the
    # one whose messages the workspace already files under it, else the most recent. The others get
    # a short, stable suffix ("Name (chat 1a2b3c)").
    by_name: dict[str, list[str]] = {}
    for cid, n in out.items():
        by_name.setdefault(n, []).append(cid)
    for n, cids in by_name.items():
        if len(cids) < 2:
            continue
        owner = max(cids, key=lambda k: (k in pinned, votes.get(k, {}).get(n, 0),
                                         data["chats"][k].get("last_ms", 0)))
        for cid in cids:
            if cid != owner and cid not in pinned:
                kind = (data["chats"][cid].get("kind") or "chat").lower()
                out[cid] = f"{n} ({kind} {hashlib.sha1(cid.encode()).hexdigest()[:6]})"
    return out, stale


def name_chats(data: dict, ws: Path | None) -> dict[str, str]:
    """chat id -> the name to use: override, then the name the workspace already uses (while it still names
    the real participants), then the rail guess."""
    return _name_chats(data, ws)[0]


# ---- queries ---------------------------------------------------------------------------

def parse_since(s: str | None, default: str = "2h") -> int:
    """'90m', '2h', '3d', '1w' or an ISO time -> epoch ms."""
    s = (s or default).strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhdw])", s)
    if m:
        mult = {"m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)]
        return int((time.time() - float(m.group(1)) * mult) * 1000)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise CacheError(f"--since {s!r}: use 90m, 2h, 3d, 1w or an ISO time") from None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.timestamp() * 1000)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()[:19] + "Z"


def _meta(data: dict) -> dict:
    return {k: data.get(k) for k in ("cache", "read_at", "read_seconds", "cached")}


def text_words(text: str | None) -> list[re.Pattern]:
    """The words of a text filter, each matching from the start of a word in lower-case text.

    "order" finds "orders" and "my_order", not "border"; "42" finds "PR42", not "142". Only a Latin letter
    before a letter, or a digit before a digit, means the word began earlier."""
    return [re.compile((r"(?<![a-zà-öø-ɏ])" if re.match("[a-zà-öø-ɏ]", w) else "(?<![0-9])" if "0" <= w[0] <= "9" else "")
                       + re.escape(w)) for w in (text or "").lower().split()]


def messages(chat: str | None = None, since_ms: int | None = None, limit: int | None = 50,
             ws: Path | None = None, exact: bool = False, path=None, channels: bool = False,
             images: bool = False, fetch_images: bool = False, port: int | None = None,
             fetcher: TeamsFetcher | None = None, *, text: str | None = None, person: str | None = None,
             offset: int = 0) -> dict:
    """Newest messages, oldest first, optionally of chats whose name matches `chat`.

    text keeps messages that hold all of its words (or longer words that start with them), person those by an author whose name contains it ("me" and
    "you" are the account's own); both look at every message in the window, before limit cuts to the newest.
    offset skips that many of the newest, to read on where a cut answer stopped.

    A message with inline images carries attachments: [{kind, path, mime, size, source_id,
    url, alt}], one per image in order, then one {kind: 'file', name, type, preview} per attached file
    (its path is always None; preview is an image entry or None). With images=True an image the app has cached is
    copied to images_out_dir() and path/mime/size describe that file; else they are None.
    fetch_images=True (implies images) also fetches an image the cache lacks through the running
    Teams app's DevTools port (read-only GET, Teams hosts only) and adds images_fetch:
    {port, attempted, fetched, failed: [{url, error}], error}."""
    data = load(path, channels=channels)
    cname = name_chats(data, ws)
    want = (chat or "").strip().lower()
    rows = []
    words = text_words(text)
    who = " ".join((person or "").replace("_", " ").lower().split())
    if fetch_images and fetcher is None:
        import teams_live_transcript as tlt
        fetcher = TeamsFetcher(port if port is not None else tlt.resolve_port(None))
    look = images or fetch_images
    http = http_image_cache(path) if look else None
    resolver = ImageResolver(image_cache_storage(path) if look else None, images_out_dir(),
                             fetcher if fetch_images else None,
                             HttpImageIndex(http, _cache_file().parent / "teams-image-index.json") if http else None)
    for m in data["messages"]:
        if since_ms is not None and m["epoch_ms"] < since_ms:
            continue
        n = cname.get(m["chat_id"], m["chat_id"])
        if want and not ((n.lower() == want) if exact else (want in n.lower() or want == m["chat_id"].lower())):
            continue
        if words and not all(w.search(m["text"].lower()) for w in words):
            continue
        if who and not (m["self"] if who in ("me", "you") else
                        who in " ".join((m["author"] or "").replace("_", " ").lower().split())):
            continue
        rows.append({**m, "chat": n, "at": _iso(m["epoch_ms"]),
                     **({"account": data["account"]} if data.get("account") else {})})
    total = len(rows)
    if offset:
        rows = rows[:-int(offset)]
    if limit:
        rows = rows[-int(limit):]
    try:
        for r in rows:  # only the rows returned: copy images out of the app's cache for these alone
            found = attachments(r.pop("images", None) or [], resolver)
            found += file_attachments(r.pop("files", None) or [], resolver)
            if found:
                r["attachments"] = found
    finally:
        if resolver.fetcher is not None:
            resolver.fetcher.close()
    newest = max((m["epoch_ms"] for m in data["messages"]), default=0)
    res = {"ok": True, **_meta(data), "self": data["self"].get("name"),
           "newest_message_at": _iso(newest) if newest else None,
           "chats": sorted({r["chat"] for r in rows}), "total": total, "count": len(rows), "messages": rows}
    if resolver.fetcher is not None:
        res["images_fetch"] = resolver.fetcher.report()
    return res


def chats(since_ms: int | None = None, ws: Path | None = None, path=None, channels: bool = False) -> dict:
    data = load(path, channels=channels)
    cname = name_chats(data, ws)
    count: dict[str, int] = {}
    last: dict[str, dict] = {}
    for m in data["messages"]:
        if since_ms is not None and m["epoch_ms"] < since_ms:
            continue
        count[m["chat_id"]] = count.get(m["chat_id"], 0) + 1
        last[m["chat_id"]] = m
    rows = []
    for cid, n in count.items():
        c, lm = data["chats"].get(cid, {}), last[cid]
        rows.append({"chat": cname.get(cid, cid), "chat_id": cid, "kind": c.get("kind"), "messages": n,
                     "members": c.get("members", []), "last_at": _iso(lm["epoch_ms"]),
                     "last_from": "you" if lm["self"] else lm["author"], "last_text": lm["text"][:120],
                     **({"last_file_only": True} if lm.get("file_only") else {}),
                     "_ms": lm["epoch_ms"]})
    rows.sort(key=lambda r: r.pop("_ms"), reverse=True)
    return {"ok": True, **_meta(data), "self": data["self"].get("name"), "count": len(rows), "chats": rows}


def relabel_folders(ws: Path, names: dict[str, str], dry_run: bool = False) -> list[dict]:
    """Give the chat-day folders that record one of these chat ids its corrected name (#264): source.chat_name
    and the "# Source:" line of teams.speakers.txt. Folders without a chat id are never touched."""
    out: list[dict] = []
    if not names:
        return out
    for sc in sorted(Path(ws).glob("*/teams.diarization.json")):
        try:
            data = json.loads(sc.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        src = data.get("source") or {}
        cid, old = src.get("chat_id"), src.get("chat_name")
        if src.get("kind") != "teams-chat" or cid not in names or not old or old == names[cid]:
            continue
        out.append({"folder": sc.parent.name, "chat_id": cid, "from": old, "to": names[cid]})
        if dry_run:
            continue
        src["chat_name"] = names[cid]
        sc.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        sp = sc.parent / "teams.speakers.txt"
        try:
            lines = sp.read_text(encoding="utf-8").split("\n")
        except OSError:
            continue
        for i, line in enumerate(lines):
            if line.startswith("# Source:") and f"({old})" in line:
                lines[i] = line.replace(f"({old})", f"({names[cid]})", 1)
                break
        sp.write_text("\n".join(lines), encoding="utf-8")
    return out


def sync(ws: str | os.PathLike, since_ms: int | None = None, dry_run: bool = False, path=None,
         channels: bool = False, tz: str | None = None) -> dict:
    """Ingest cache messages the workspace does not have yet (by message id) into chat-day folders.

    A message that is only a file is left out: a transcript turn is something a person said, and search,
    commitments and suggested replies read these folders as such. `live` shows it."""
    import teams_chat
    ws = Path(ws).expanduser()
    if not ws.is_dir():
        raise CacheError(f"workspace {ws} is not a directory")
    data = load(path, channels=channels)
    cname, stale = _name_chats(data, ws)
    relabeled = relabel_folders(ws, {cid: cname[cid] for cid in stale}, dry_run=dry_run)
    have, _, _ = workspace_names(ws)
    edits = workspace_edits(ws)
    # new ids, plus known ones edited since they were ingested (#209): re-ingest replaces the text by id
    new = [m for m in data["messages"] if not m.get("file_only") and (since_ms is None or m["epoch_ms"] >= since_ms)
           and (m["message_id"] not in have or _edited_since(m, edits.get(m["message_id"])))]
    res = {"ok": True, **_meta(data), "workspace": str(ws), "new_messages": len(new), "folders": [],
           "dry_run": dry_run, "relabeled": relabeled}
    if not new:
        return res
    res["edited_messages"] = sum(1 for m in new if m["message_id"] in have)
    records = [{"chat": cname.get(m["chat_id"], m["chat_id"]), "chat_id": m["chat_id"], "author": m["author"],
                "epoch_ms": m["epoch_ms"], "message_id": m["message_id"], "text": m["text"],
                **({"edited_ms": m["edited_ms"]} if m.get("edited_ms") else {})} for m in new]
    src = dataclasses.replace(teams_chat.TEAMS, scraper=SCRAPER)
    fd, tmp = tempfile.mkstemp(prefix="whosaid-teams-sync-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"messages": records}, f, ensure_ascii=False)
        res["folders"] = teams_chat.ingest(tmp, ws, tz_flag=tz, self_name=data["self"].get("name") or None,
                                           dry_run=dry_run, src=src)
    finally:
        os.unlink(tmp)
    return res


def find(members: list[str], path=None, use_cache: bool = True) -> dict:
    """#315: the chats MEMBERS are all in (case aside), each with every member but you, for the fleet outbox's
    replies.teams.find: {"as_of": when Teams last wrote the store, "chats": [{"thread", "members"}]}. From the
    conversation records (rosters), so a chat where only some have posted still lists everyone; a member with no
    name keeps the raw id, so a chat with someone more never reads as one with exactly MEMBERS. The caller picks
    the exact match. An unreadable or empty store raises CacheError: an empty list only ever means no such chat."""
    d = cache_dir(path)
    data = load(d, use_cache=use_cache)
    written = _written(_leveldb(d))
    if not written:
        raise CacheError(f"the Teams cache at {d} has no files, so it can't say up to when it is complete")
    want = {m.casefold() for m in members}
    rows = []
    for cid, r in sorted((data.get("rosters") or {}).items()):
        have = list(r.get("members") or [])
        if want <= {x.casefold() for x in have}:
            rows.append({"thread": cid, "members": have})
    return {"as_of": datetime.fromtimestamp(written, timezone.utc).isoformat()[:19] + "Z", "chats": rows}


def read_members_file(path: str) -> list[str]:
    """A JSON list of one or more member names (non-blank strings); raises ValueError otherwise."""
    with open(path, encoding="utf-8") as f:
        got = json.load(f)
    if not isinstance(got, list) or not got or not all(isinstance(x, str) and x.strip() for x in got):
        raise ValueError("the members file must hold a JSON list of one or more names")
    return [x.strip() for x in got]


# ---- CLI -------------------------------------------------------------------------------

def cut_off(total: int, count: int, offset: int = 0, how: str = "") -> str | None:
    """The line that says messages are missing from an answer, None when it holds all of them."""
    if total - offset - count <= 0 and not offset:
        return None
    older = max(0, total - offset - count)
    say = f"SHOWN {count} of {total} messages"
    if offset:
        say += f"; {min(offset, total)} newer skipped"
    if older:
        say += f"; {older} OLDER LEFT OUT{how}"
    return say


def _print_messages(res: dict, cut: str | None = None) -> None:
    age = "cached" if res.get("cached") else f"read in {res.get('read_seconds')}s"
    print(f"# Teams cache: newest message {res.get('newest_message_at')}, {age}; "
          f"{res['count']} of {res['total']} message(s)")
    if cut:
        print(f"# {cut}")
    by_chat = len(res["chats"]) > 1
    for m in res["messages"]:
        local = datetime.fromtimestamp(m["epoch_ms"] / 1000).strftime("%m-%d %H:%M")
        who = "you" if m["self"] else m["author"]
        head = f"{local}  [{m['chat']}] {who}" if by_chat else f"{local}  {who}"
        text = m["text"].replace("\n", "\n" + " " * 13)
        files = [a for a in m.get("attachments") or [] if a["kind"] == "file"]
        if files and not m.get("file_only"):
            text += " " + file_label(files)
        print(f"{head}: {text}")
    if cut:
        print(f"# {cut}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="whosaid teams", description=__doc__.split("\n\n")[1].strip())
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("live", help="newest messages from the local Teams cache")
    pl.add_argument("--chat", help="chat name (case-insensitive substring) or chat id")
    pl.add_argument("--since", default=None, help="90m, 2h, 3d, 1w or ISO (default 2h; 14d with --chat)")
    pl.add_argument("--limit", type=int, default=50, help="how many of the newest to show (default 50, 0 = all)")
    pl.add_argument("--text", default=None, help="only messages that hold all of these words, or words that start with them")
    pl.add_argument("--from", dest="person", default=None, metavar="NAME",
                    help="only messages by this person (part of the name; me = you)")
    pl.add_argument("--fetch-images", action="store_true",
                    help="fetch inline images the app's cache lacks through the running Teams app's "
                         "DevTools port (read-only GET; start it with `whosaid teams launch`)")
    pl.add_argument("--port", default=None, help="DevTools port for --fetch-images (default "
                    "$WHOSAID_TEAMS_CDP_PORT, else 9333)")
    pc = sub.add_parser("chats", help="conversations in the cache with their last message")
    pc.add_argument("--since", default="7d")
    ps = sub.add_parser("sync", help="ingest new cache messages into a workspace")
    ps.add_argument("ws", nargs="?", default=os.environ.get("WHOSAID_WORKSPACE"))
    ps.add_argument("--since", default="14d")
    ps.add_argument("--dry-run", action="store_true")
    ps.add_argument("--tz", default=None)
    sub.add_parser("status", help="where the cache is and when Teams last wrote it")
    pf = sub.add_parser("find", help="the chats some people are all in, with every member but you (#315)")
    pf.add_argument("--members-file", required=True, help="a JSON list of names, as the chat lists them")
    pf.add_argument("--no-cache", action="store_true", help="read the store again, not whosaid's copy of it")
    for p in sub.choices.values():
        if not any(a.dest == "json" for a in p._actions):
            p.add_argument("--json", action="store_true")
        if p in (pl, pc, ps, pf):
            p.add_argument("--cache", default=None, help="IndexedDB dir, or one .indexeddb.leveldb store in it (default: WHOSAID_TEAMS_CACHE or the Teams app's)")
            p.add_argument("--channels", action="store_true", help="include team channel posts")
        p.add_argument("--origin", default=None,
                       help="store to read: teams.microsoft.com or teams.cloud.microsoft (default: WHOSAID_TEAMS_ORIGIN, "
                            "else whichever was written last)")
        if p in (pl, pc) and not any(a.dest == "ws" for a in p._actions):
            p.add_argument("--ws", default=os.environ.get("WHOSAID_WORKSPACE"),
                           help="workspace whose ingested chat names to reuse")
    a = ap.parse_args(argv)
    if a.origin:
        os.environ["WHOSAID_TEAMS_ORIGIN"] = a.origin
    try:
        if a.cmd == "status":
            res = status()
            if a.json:
                print(json.dumps(res, indent=2))
            elif res["ok"]:
                print(f"{res['cache']}\n  {res['files']} files, {res['bytes'] // 1024} KB, "
                      f"last written {res['written_at']} ({res['written_seconds_ago']}s ago)")
            else:
                print(f"{res['error']}\n  {res['hint']}", file=sys.stderr)
            return 0 if res["ok"] else 1
        if a.cmd == "find":
            try:
                members = read_members_file(a.members_file)
            except (OSError, ValueError) as e:
                print(f"whosaid teams find: --members-file: {e}", file=sys.stderr)
                return 2
            res = find(members, path=a.cache, use_cache=not a.no_cache)
            if a.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                print(f"# Teams cache as of {res['as_of']}: {len(res['chats'])} chat(s)")
                for r in res["chats"]:
                    print(f"{r['thread']}  {', '.join(r['members'])}")
            return 0
        ws = Path(a.ws).expanduser() if getattr(a, "ws", None) else None
        if a.cmd == "live":
            since = parse_since(a.since, "14d" if a.chat else "2h")
            port = None
            if a.fetch_images:
                import teams_live_transcript as tlt
                try:
                    port = tlt.resolve_port(a.port)
                except tlt.LiveError as e:
                    print(f"whosaid teams live: {e}", file=sys.stderr)
                    return 2
            res = messages(a.chat, since, a.limit, ws, path=a.cache, channels=a.channels, images=True,
                           fetch_images=a.fetch_images, port=port, text=a.text, person=a.person)
            cut = cut_off(res["total"], res["count"], how=": --limit 0 shows all; --text, --from or --chat narrow it")
            fx = res.get("images_fetch")
            if fx and not a.json and (fx["error"] or fx["failed"]):
                print(f"whosaid teams live: --fetch-images: {fx['error'] or str(len(fx['failed'])) + ' image(s) not fetched'}",
                      file=sys.stderr)
            if a.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
                if cut:
                    print(f"whosaid teams live: {cut}", file=sys.stderr)
            elif (a.chat or a.text or a.person) and not res["messages"]:
                asked = [f"in a chat matching {a.chat!r}"] if a.chat else []
                asked += [f"from {a.person!r}"] if a.person else []
                asked += [f"with {a.text!r}"] if a.text else []
                print(f"no messages {' '.join(asked)} since {_iso(since)} "
                      "(see `whosaid teams chats`)", file=sys.stderr)
                return 1
            else:
                _print_messages(res, cut)
            return 0
        if a.cmd == "chats":
            res = chats(parse_since(a.since, "7d"), ws, path=a.cache, channels=a.channels)
            if a.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                for r in res["chats"]:
                    print(f"{r['last_at'][:16]}  {r['chat']}  ({r['messages']} msg, last: {r['last_from']})")
            return 0
        if a.cmd == "sync":
            if not ws:
                print("whosaid teams sync: need a workspace (WS or WHOSAID_WORKSPACE)", file=sys.stderr)
                return 2
            res = sync(ws, parse_since(a.since, "14d"), a.dry_run, path=a.cache, channels=a.channels, tz=a.tz)
            if a.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                verb = "would write" if a.dry_run else "wrote"
                print(f"{res['new_messages']} new message(s); {verb} {len(res['folders'])} chat-day folder(s)")
                for r in res["folders"]:
                    print(f"  {r['folder']}  {r['chat']}  {r['total']} messages ({r['new']} new)")
            return 0
    except CacheError as e:
        print(f"whosaid teams {a.cmd}: {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
