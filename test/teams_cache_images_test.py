#!/usr/bin/env python3
"""teams_cache.py inline images: `teams live --json` carries attachments, one per <img>,
with a local copy when the app's CacheStorage holds the image. Synthetic data only."""
from __future__ import annotations

import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import contextlib
import io
import json
import os
import stat
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import teams_cache as tc  # noqa: E402

SELF = "8:orgid:aaaaaaaa-0000-0000-0000-000000000001"
BOB = "8:orgid:bbbbbbbb-0000-0000-0000-000000000002"
DM = "19:aaaaaaaa-0000-0000-0000-000000000001_bbbbbbbb-0000-0000-0000-000000000002@unq.gbl.spaces"
NOW = int(time.time() * 1000)
OBJ = "0-tst-d1-00000000000000000000000000000001"
OBJ2 = "0-tst-d1-00000000000000000000000000000002"
AMS = f"https://example-api.asm.test/v1/objects/{OBJ}/views/imgo"
AMS2 = f"https://example-api.asm.test/v1/objects/{OBJ2}/views/imgo"
HOSTED = "https://graph.example.test/v1.0/chats/x/messages/1/hostedContents/aGM9MQ/$value"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(range(64))
AMS_TYPE = "http://schema.skype.com/AMSImage"


def img(src, itemid=None, alt="image"):
    extra = f' itemid="{itemid}" itemtype="{AMS_TYPE}"' if itemid else ""
    return f'<img src="{src}" alt="{alt}"{extra}>'


def raw():
    t = NOW - 60_000
    m = lambda mid, creator, content: {"conversationId": DM, "id": str(mid), "originalArrivalTime": mid,  # noqa: E731
                                       "creator": creator, "content": content, "messageType": "RichText/Html"}
    return {"conversations": [{"id": DM, "type": "Chat"}, {"id": "48:notes", "type": "StreamOfNotes"}],
            "profiles": [{"mri": SELF, "displayName": "Ann Example"}, {"mri": BOB, "displayName": "Bob Builder"}],
            "replychains": [
                {"conversationId": DM, "messageMap": {
                    "a": m(t + 1, BOB, f"<p>look {img(AMS, OBJ)} and {img(AMS2, OBJ2, 'chart')}</p>"),
                    "b": m(t + 2, SELF, "plain words"),
                    "c": m(t + 3, BOB, img("data:image/png;base64,AAAA")),
                }},
                {"conversationId": "48:notes", "messageMap": {"a": m(t, SELF, "note")}},
            ]}


def cache_entry(key: str, body: bytes, torn: bool = False) -> bytes:
    """One Chromium Simple Cache entry file (<hash>_0) as the service worker writes it."""
    k = key.encode()
    eof = struct.pack("<QIIIi", 0xF4FA6F45970D41D8, 1, 0, 0, 0)
    head = struct.pack("<QIIII", 0xFCFB6D1BA7725C30, 5, len(k), 0, 0)
    meta = b"\x08\x01synthetic-response-metadata"
    return head + k + body + (b"" if torn else eof + meta + struct.pack("<QIIIi", 0xF4FA6F45970D41D8, 3, 0, len(meta), 0))


class HtmlImages(unittest.TestCase):
    def test_refs_in_order(self):
        refs = tc.html_images(f"a {img(AMS, OBJ)} b {img(HOSTED, alt='plan')}")
        self.assertEqual(refs, [{"source_id": OBJ, "url": AMS, "alt": "image"},
                                {"source_id": "aGM9MQ", "url": HOSTED, "alt": "plan"}])

    def test_id_from_src_and_no_bytes(self):
        self.assertEqual(tc.html_images(f'<img src="{AMS}">')[0]["source_id"], OBJ)
        self.assertEqual(tc.html_images(img("data:image/png;base64,AAAA")),
                         [{"source_id": None, "url": None, "alt": "image"}])
        self.assertEqual(tc.html_images("<p>no images</p>"), [])

    def test_text_keeps_placeholder(self):
        self.assertEqual(tc.html_to_text(f"look {img(AMS, OBJ)}"), "look [image]")


class LiveAttachments(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.storage = root / "CacheStorage"
        self.out = root / "c"
        data = tc.decode(raw())
        self.p = patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(data)))
        self.p.start()
        self.env = patch.dict(os.environ, {"WHOSAID_TEAMS_IMAGE_CACHE": str(self.storage),
                                           "WHOSAID_CACHE_DIR": str(self.out)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.p.stop()
        self.tmp.cleanup()

    def put(self, name, key, body, torn=False):
        d = self.storage / "originhash" / "cache-uuid"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(cache_entry(key, body, torn))

    def live_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(tc.main(["live", "--since", "1d", "--json"]), 0)
        return {m["text"]: m for m in json.loads(buf.getvalue())["messages"]}

    def test_cached_image_gets_a_local_copy(self):
        self.put("0000000000000001_0", AMS + "?v=1", PNG)
        rows = self.live_json()
        m = rows["look [image] and [image: chart]"]
        a, b = m["attachments"]
        self.assertEqual(set(a), {"kind", "path", "mime", "size", "source_id", "url", "alt"})
        self.assertEqual((a["kind"], a["mime"], a["size"], a["source_id"], a["url"]),
                         ("image", "image/png", len(PNG), OBJ, AMS))
        p = Path(a["path"])
        self.assertTrue(p.is_absolute())
        self.assertEqual(p.parent, (self.out / "teams-images").resolve())
        self.assertEqual(p.read_bytes(), PNG)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        # the second image is not cached: a ref with no local file claim
        self.assertEqual(b, {"kind": "image", "path": None, "mime": None, "size": None,
                             "source_id": OBJ2, "url": AMS2, "alt": "chart"})
        self.assertNotIn("attachments", rows["plain words"])
        self.assertNotIn("images", m)

    def test_never_bytes_in_json(self):
        rows = self.live_json()
        out = json.dumps(rows)
        self.assertNotIn("data:image", out)
        self.assertEqual(rows["[image]"]["attachments"][0]["url"], None)

    def test_non_image_and_torn_entries_are_not_copied(self):
        self.put("0000000000000001_0", AMS, b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        self.put("0000000000000002_0", AMS2, PNG, torn=True)
        a, b = self.live_json()["look [image] and [image: chart]"]["attachments"]
        self.assertIsNone(a["path"])
        self.assertIsNone(b["path"])
        self.assertFalse((self.out / "teams-images").exists())

    def test_messages_without_images_flag_copies_nothing(self):
        self.put("0000000000000001_0", AMS, PNG)
        r = tc.messages(None, None, 50, None)
        att = next(m for m in r["messages"] if m.get("attachments"))["attachments"]
        self.assertEqual([x["path"] for x in att], [None, None])
        self.assertFalse((self.out / "teams-images").exists())

    def test_sync_records_carry_no_image_refs(self):
        data = tc.load()
        self.assertTrue(any("images" in m for m in data["messages"]))
        seen = {}

        def fake_ingest(path, ws, **kw):
            seen["recs"] = json.loads(Path(path).read_text())["messages"]
            return []
        ws = Path(self.tmp.name) / "ws"
        ws.mkdir()
        import teams_chat
        with patch.object(teams_chat, "ingest", fake_ingest):
            tc.sync(ws, None)
        self.assertTrue(seen["recs"])
        self.assertFalse(any("images" in r or "attachments" in r for r in seen["recs"]))


SHOT = f"https://example-api.asm.test/v1/objects/{OBJ}/views/thumbnail"


def with_files(content, files):
    r = raw()
    r["replychains"] = [{"conversationId": DM, "messageMap": {"f": {
        "conversationId": DM, "id": str(NOW - 1000), "originalArrivalTime": NOW - 1000, "creator": BOB,
        "content": content, "messageType": "RichText/Html", "properties": {"files": files}}}}]
    return r


class AttachedFiles(unittest.TestCase):
    PIC = {"fileName": "plan.PNG", "fileType": "PNG", "objectUrl": "https://files.example.test/plan.png",
           "filePreview": {"previewUrl": SHOT}}
    DOC = {"title": "notes.pdf", "type": "pdf", "filePreview": {}}

    def test_refs_from_json_string_or_list_and_junk(self):
        want = [{"name": "plan.PNG", "type": "png", "preview": {"source_id": OBJ, "url": SHOT, "alt": None}},
                {"name": "notes.pdf", "type": "pdf", "preview": None}]
        self.assertEqual(tc.file_refs({"files": [self.PIC, self.DOC]}), want)
        self.assertEqual(tc.file_refs({"files": json.dumps([self.PIC, self.DOC])}), want)
        for junk in (None, "", "not json", "{}", 7, [None, "x", {}, {"weight": 3}]):
            self.assertEqual(tc.file_refs({"files": junk}), [])

    def test_file_only_message_is_kept(self):
        for files in ([self.DOC], json.dumps([self.DOC])):
            msgs = tc.decode(with_files("", files))["messages"]
            self.assertEqual([m["text"] for m in msgs], ["[file: notes.pdf]"])
        self.assertEqual(tc.decode(with_files("", []))["messages"], [])

    def test_text_is_unchanged_when_there_is_some(self):
        self.assertEqual(tc.decode(with_files("<p>see this</p>", [self.DOC]))["messages"][0]["text"], "see this")

    def test_entries_after_images_with_preview_copy_and_no_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            storage, out = Path(tmp) / "CacheStorage", Path(tmp) / "c"
            d = storage / "o" / "c"
            d.mkdir(parents=True)
            (d / "0000000000000001_0").write_bytes(cache_entry(SHOT, PNG))
            data = tc.decode(with_files(f"<p>a {img(AMS2, OBJ2)}</p>", [self.PIC, self.DOC]))
            with patch.object(tc, "load", lambda *a, **k: data), patch.dict(
                    os.environ, {"WHOSAID_TEAMS_IMAGE_CACHE": str(storage), "WHOSAID_CACHE_DIR": str(out)}):
                m = tc.messages(None, None, 50, None, images=True)["messages"][0]
        self.assertEqual([a["kind"] for a in m["attachments"]], ["image", "file", "file"])
        pic, doc = m["attachments"][1:]
        self.assertEqual((pic["name"], pic["type"], pic["path"], pic["preview"]["mime"]), ("plan.PNG", "png", None, "image/png"))
        self.assertIsNone(doc["preview"])
        self.assertNotIn("files.example.test", json.dumps(m))
        self.assertNotIn("files", m)

    def test_a_file_without_a_usable_name_still_shows(self):
        for f in ({"fileType": "png"}, {"fileName": "  ", "type": "png"}, {"fileName": {"a": 1}, "fileType": "png"},
                  {"fileName": "\u3164\u2800", "fileType": "png"}):
            self.assertEqual([m["text"] for m in tc.decode(with_files("", [f]))["messages"]], ["[file: unnamed file]"], f)

    def test_a_preview_url_is_an_ascii_web_link_or_nothing(self):
        def url(u, **more):
            return tc.file_refs({"files": [{"fileName": "a.pdf", "filePreview": {"previewUrl": u}, **more}]})[0]["preview"]
        self.assertIsNotNone(url(SHOT), "control")
        for bad in ("https://x.test/\ud800", "https://x.test/\u202egnp", "https://x.test/\x9b1m", "https://x.test/a b",
                    "file:///etc/hosts", "data:image/png;base64,AAAA", 7):
            self.assertIsNone(url(bad), repr(bad))
        self.assertIsNone(url(SHOT, objectUrl=SHOT), "the link to the file itself is never given")
        own = "https://sp.test/sites/a/my file.pdf"
        for same in ("https://sp.test/sites/a/my%20file.pdf?web=1", "https://SP.test/sites/a/my%20file.pdf#x"):
            self.assertIsNone(url(same, objectUrl=own), same)
            self.assertIsNone(url(same, fileInfo={"fileUrl": own}), same)
        for same in ("https://sp.test:443/sites/a/my%20file.pdf", "https://sp.test/./sites/b/../a/my%20file.pdf",
                     "https://u:p@sp.test/sites/a/my%20file.pdf", "http://sp.test/sites/a/my%20file.pdf",
                     "https://sp.test//sites/a/my%20file.pdf/", "https://sp.test/sites/a/my%2520file.pdf",
                     "https://sp.test./sites/a/my%20file.pdf", "https://sp.test:80/sites/a/my%20file.pdf"):
            self.assertIsNone(url(same, objectUrl=own), same)
        for broken in ("https://[x/a.png", "https://x.test:9x/a.png", "https:///a.png"):
            self.assertIsNone(url(broken), broken)
        for other in ("https://sp.test/sites/a/thumb.png?f=my%20file.pdf", "https://cdn.test/sites/a/my%20file.pdf",
                      "https://sp.test:8443/sites/a/my%20file.pdf"):
            self.assertIsNotNone(url(other, objectUrl=own), "control")
        self.assertIsNotNone(url(SHOT, objectUrl="https://[x/a.pdf"), "a broken file link hides nothing")
        longest = "https://x.test/" + "a" * (tc.PREVIEW_URL_MAX - 15)
        self.assertIsNotNone(url(longest), "control")
        self.assertIsNone(url(longest + "a"), "one letter too long")

    def test_a_name_with_nothing_to_see_is_unnamed(self):
        for blank in ("\u034f", "\ufe0f", "\u17b4", "\u180b", "\U000e0100", " \u034f \ufe0f"):
            self.assertEqual(tc.clean_file_name(blank), "unnamed file", ascii(blank))
        self.assertEqual(tc.clean_file_name("re\u0301sume\u0301.pdf"), "re\u0301sume\u0301.pdf")

    def test_a_giant_name_is_cut_before_it_is_cleaned(self):
        with patch.object(tc.unicodedata, "category", side_effect=tc.unicodedata.category) as looked:
            got = tc.clean_file_name("a" * 1_000_000 + ".pdf")
        self.assertTrue(got.endswith(".pdf") and len(got) == tc.FILE_NAME_MAX, got)
        self.assertLess(looked.call_count, 20_000)

    def test_odd_text_from_the_store_never_breaks_a_read(self):
        """A half surrogate can't be written as UTF-8: the read must still work, only uncached."""
        r = with_files("<p>note</p>", json.dumps([{"fileName": "a.pdf", "filePreview": {"previewUrl": "https://x.test/\ud800"}}]))
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"WHOSAID_CACHE_DIR": tmp, "WHOSAID_TEAMS_CACHE": tmp}), \
                patch.object(tc, "_leveldb", return_value=Path(tmp)), patch.object(tc, "read_store", return_value=r), \
                patch.object(tc, "_fingerprint", return_value="x", create=True):
            self.assertEqual([m["text"] for m in tc.load(tmp)["messages"]], ["note"])
            with patch.object(tc, "decode", return_value={"messages": [{"text": "\ud800"}], "chats": {}}):
                self.assertEqual(tc.load(tmp, use_cache=True, channels=True)["messages"][0]["text"], "\ud800")

    def test_the_label_of_many_files_is_short(self):
        m = tc.decode(with_files("", [{"fileName": f"{i}.pdf"} for i in range(500)]))["messages"][0]
        self.assertTrue(m["text"].endswith("[file: 19.pdf] and 480 more files"), m["text"][-60:])
        self.assertEqual(len(m["files"]), 500)
        self.assertTrue(tc.file_label([{"name": "a"}] * 21).endswith("[file: a] and 1 more file"))

    def test_plain_live_names_the_files_after_the_text(self):
        data = tc.decode(with_files("<p>see this</p>", [self.DOC, self.PIC]))
        only = tc.decode(with_files("", [self.DOC]))
        for d, want in ((data, "see this [file: notes.pdf] [file: plan.PNG]"), (only, ": [file: notes.pdf]")):
            buf = io.StringIO()
            with patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(d))), contextlib.redirect_stdout(buf):
                tc.main(["live", "--since", "1d"])
            self.assertTrue(buf.getvalue().rstrip().endswith(want), buf.getvalue())
            self.assertEqual(buf.getvalue().count("notes.pdf"), 1)

    def test_a_chat_row_says_its_last_message_is_only_a_file(self):
        for content, want in (("", True), ("<p>hi</p>", None)):
            d = tc.decode(with_files(content, [self.DOC]))
            with patch.object(tc, "load", lambda *a, **k: d):
                self.assertIs(tc.chats()["chats"][0].get("last_file_only"), want)

    # ---- a file name is text someone else typed ----
    def test_a_file_name_is_cleaned_and_capped(self):
        esc, rlo, zw = chr(27), chr(0x202E), chr(0x200B)
        cases = {"a\r\nb\u2028c.pdf": "a b c.pdf", f"x{esc}[31mred{chr(7)}.pdf": "x(31mred.pdf",
                 f"inv{rlo}fdp{zw}.exe": "invfdp.exe", "x](https://a.test) y[1].md": "x)(https://a.test) y(1).md",
                 "caf\u00e9 \u65e5\u672c.txt": "caf\u00e9 \u65e5\u672c.txt"}
        for raw_name, want in cases.items():
            self.assertEqual(tc.file_refs({"files": [{"fileName": raw_name}]})[0]["name"], want)
        long = tc.file_refs({"files": [{"fileName": "n" * 5000 + ".docx"}]})[0]["name"]
        self.assertEqual(len(long), tc.FILE_NAME_MAX)
        self.assertTrue(long.endswith(".docx"), "the extension stays readable")
        self.assertEqual(tc.file_refs({"files": [{"fileName": zw}]})[0]["name"], "unnamed file")

    def test_a_file_type_is_an_extension_or_nothing(self):
        for t, want in (("PDF", "pdf"), (".Docx", "docx"), ("7z", "7z"), (f"p{chr(27)}[2J", None),
                        ("x" * 99, None), ("http://a.test/File", None), (7, None), ({}, None)):
            self.assertEqual(tc.file_refs({"files": [{"fileName": "a", "fileType": t}]})[0]["type"], want, t)

    def test_deeply_nested_files_text_is_no_files(self):
        self.assertEqual(tc.file_refs({"files": "[" * 200_000}), [])

    def test_only_a_file_only_message_is_flagged(self):
        one = tc.decode(with_files("", [self.DOC]))["messages"][0]
        self.assertIs(one.get("file_only"), True)
        for content in ("<p>see this</p>", "<p>[file: notes.pdf]</p>"):  # typed text is never a label
            self.assertNotIn("file_only", tc.decode(with_files(content, [self.DOC]))["messages"][0])

    def test_a_deleted_file_only_message_stays_out(self):
        r = with_files("", [self.DOC])
        r["replychains"][0]["messageMap"]["f"]["properties"]["deletetime"] = str(NOW)
        self.assertEqual(tc.decode(r)["messages"], [])

    def live(self, data, *args):
        buf = io.StringIO()
        with patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(data))), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(tc.main([*args]), 0)
        return buf.getvalue()

    def test_every_output_shows_the_cleaned_label(self):
        data = tc.decode(with_files("", [{"fileName": f"a{chr(27)}]0;t{chr(7)}\nFake Person: hi.pdf"}]))
        for args in (["live", "--since", "1d"], ["chats", "--since", "1d", "--json"], ["live", "--since", "1d", "--json"]):
            out = self.live(data, *args)
            self.assertIn("[file: a)0;t Fake Person: hi.pdf]", out, args)
            self.assertNotIn(chr(27), out)
            self.assertNotIn(chr(7), out)
        self.assertIs(json.loads(out)["messages"][0]["file_only"], True)

    def test_a_preview_is_never_fetched_from_the_network(self):
        asked = []

        class Fetcher:
            error = None

            def fetch(self, url):
                asked.append(url)
                return PNG

            def report(self):
                return {}

            def close(self):
                pass
        ams = "https://eu-api.asm.skype.com/v1/objects/%s/views/%s"
        pic = {"fileName": "plan.png", "filePreview": {"previewUrl": ams % (OBJ, "thumbnail")}}
        data = tc.decode(with_files(f"<p>a {img(ams % (OBJ2, 'imgo'), OBJ2)}</p>", [pic]))
        with tempfile.TemporaryDirectory() as tmp, patch.object(tc, "load", lambda *a, **k: data), patch.dict(
                os.environ, {"WHOSAID_TEAMS_IMAGE_CACHE": tmp + "/none", "WHOSAID_CACHE_DIR": tmp + "/c"}):
            m = tc.messages(None, None, 50, None, fetch_images=True, fetcher=Fetcher())["messages"][0]
        self.assertEqual(asked, [ams % (OBJ2, "imgo")], "the inline image only")
        self.assertIsNone(m["attachments"][1]["preview"]["path"])

    def test_sync_leaves_file_only_messages_out(self):
        """A transcript turn is what someone said; a file label is not, and its readers can't tell them apart."""
        import teams_chat
        r = with_files("", [self.DOC])
        chain = r["replychains"][0]["messageMap"]
        chain["g"] = {**chain["f"], "id": str(NOW - 500), "content": "<p>see this</p>"}
        chain["h"] = {**chain["f"], "id": str(NOW - 400), "properties": {**chain["f"]["properties"], "edittime": NOW}}
        data, seen = tc.decode(r), {}

        def fake_ingest(path, ws, **kw):
            seen["recs"] = json.loads(Path(path).read_text())["messages"]
            return []
        with tempfile.TemporaryDirectory() as ws, patch.object(tc, "load", lambda *a, **k: data), \
                patch.object(teams_chat, "ingest", fake_ingest), \
                patch.object(tc, "workspace_edits", lambda ws: {str(NOW - 400): ("was text", 1)}), \
                patch.object(tc, "workspace_names", lambda ws: ({str(NOW - 400): "Bob Builder"}, {}, {})):
            res = tc.sync(ws, None)
        self.assertEqual([x["text"] for x in seen["recs"]], ["see this"])
        self.assertEqual(res["new_messages"], 1)
        self.assertFalse(any(k in x for x in seen["recs"] for k in ("files", "file_only", "attachments")))


class HttpCachePictures(unittest.TestCase):
    """The new Mac app also keeps chat pictures in its HTTP disk cache: the same entry files, with the page's
    origin in front of the URL in the key."""

    PREFIX = "1/0/_dk_https://teams.example.test https://teams.example.test "

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.idb = root / "WV2Profile_tfw" / "IndexedDB"
        self.sw = root / "WV2Profile_tfw" / "Service Worker" / "CacheStorage" / "o" / "c"
        self.http = root / "Cache_Data"
        self.out = root / "c"
        for d in (self.idb, self.sw, self.http):
            d.mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("WHOSAID_TEAMS_") or k in no_real_teams.GUARD}
        for p in (patch.dict(os.environ, {**env, "WHOSAID_CACHE_DIR": str(self.out)}, clear=True),
                  patch.object(tc, "DEFAULT_CACHE", self.idb),
                  patch.object(tc, "HTTP_IMAGE_CACHE", self.http, create=True)):
            p.start()
            self.addCleanup(p.stop)

    def put(self, n, url, body, torn=False, folder=None, prefix=PREFIX):
        f = (folder or self.http) / f"{n:016x}_0"
        f.write_bytes(cache_entry(prefix + url, body, torn))
        return f

    def look(self, content=None, files=None, **kw):
        """The attachments of one message, from a fresh resolver as each `teams live` run has."""
        data = tc.decode(with_files(content if content is not None else f"<p>a {img(AMS, OBJ)}</p>", files or []))
        with patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(data))):
            return tc.messages(None, None, 50, None, images=True, **kw)["messages"][0]["attachments"]

    def reads(self, fn):
        """(fn(), the entry files whose key was read)."""
        seen, real = [], tc._cache_key
        with patch.object(tc, "_cache_key", lambda f: seen.append(Path(f).name) or real(f)):
            return fn(), seen

    def test_a_picture_is_found_in_the_http_cache(self):
        self.put(1, AMS + "?v=1", PNG)
        a = self.look()[0]
        self.assertEqual((a["mime"], a["size"], a["source_id"]), ("image/png", len(PNG), OBJ))
        self.assertEqual(Path(a["path"]).read_bytes(), PNG)

    def test_a_file_preview_is_found_there_too(self):
        self.put(1, SHOT, PNG)
        got = self.look("", [AttachedFiles.PIC])[0]
        self.assertEqual((got["kind"], got["path"], got["preview"]["mime"]), ("file", None, "image/png"))

    def test_the_service_worker_copy_wins_and_the_folder_is_not_read(self):
        self.put(1, AMS, PNG, folder=self.sw, prefix="")
        self.put(2, AMS, PNG + b"other")
        with patch.object(tc.os, "scandir", side_effect=AssertionError("read the HTTP cache")):
            self.assertEqual(self.look()[0]["size"], len(PNG))

    def test_a_torn_service_worker_copy_falls_through(self):
        self.put(1, AMS, PNG, torn=True, folder=self.sw, prefix="")
        self.put(2, AMS, PNG)
        self.assertEqual(self.look()[0]["size"], len(PNG))

    def test_only_an_object_id_looks_there(self):
        self.put(1, HOSTED, PNG)
        with patch.object(tc.os, "scandir", side_effect=AssertionError("read the HTTP cache")):
            for content in (img(HOSTED), img("data:image/png;base64,AAAA"), img("https://a.example.test/x.png")):
                self.assertIsNone(self.look(content)[0]["path"])

    def test_the_env_override_and_another_store_never_look_there(self):
        self.put(1, AMS, PNG)
        for env in ({"WHOSAID_TEAMS_IMAGE_CACHE": self.tmp.name + "/none"},
                    {"WHOSAID_TEAMS_CACHE": self.tmp.name + "/other/IndexedDB"}):
            with patch.dict(os.environ, env):
                self.assertIsNone(self.look()[0]["path"], env)
        self.assertIsNotNone(self.look()[0]["path"], "control")

    def test_without_images_nothing_is_read(self):
        self.put(1, AMS, PNG)
        data = tc.decode(with_files(img(AMS, OBJ), []))
        with patch.object(tc, "load", lambda *a, **k: data), \
                patch.object(tc.os, "scandir", side_effect=AssertionError("read the HTTP cache")):
            self.assertIsNone(tc.messages(None, None, 50, None)["messages"][0]["attachments"][0]["path"])

    def test_hits_and_misses_are_remembered(self):
        self.put(1, AMS, PNG)
        self.put(2, "https://a.example.test/app.js", b"js")
        both = f"{img(AMS, OBJ)} {img(AMS2, OBJ2)}"
        got, seen = self.reads(lambda: self.look(both))
        self.assertEqual(([bool(a["path"]) for a in got], len(seen)), ([True, False], 2))
        with patch.object(tc.os, "scandir", side_effect=AssertionError("listed again")):
            got, seen = self.reads(lambda: self.look(both))
        self.assertEqual(([bool(a["path"]) for a in got], seen), ([True, False], []))
        self.put(3, AMS2, PNG + b"2")  # a new entry: only it is read
        got, seen = self.reads(lambda: self.look(both))
        self.assertEqual(([bool(a["path"]) for a in got], seen), ([True, True], [f"{3:016x}_0"]))
        self.assertEqual(stat.S_IMODE((self.out / "teams-image-index.json").stat().st_mode), 0o600)

    def test_an_entry_the_app_dropped_is_null(self):
        f = self.put(1, AMS, PNG)
        self.assertIsNotNone(self.look()[0]["path"])
        f.unlink()
        self.assertIsNone(self.look()[0]["path"])

    def test_an_entry_still_being_written_is_tried_again(self):
        f = self.http / f"{1:016x}_0"
        f.write_bytes(b"")
        self.assertIsNone(self.look()[0]["path"])
        f.write_bytes(cache_entry(self.PREFIX + AMS, PNG))  # same folder time: only the file grew
        self.assertIsNotNone(self.look()[0]["path"])

    def test_missing_unreadable_and_broken_are_null(self):
        self.put(1, AMS, PNG, torn=True)
        self.put(2, AMS, b"<svg/>")
        (self.http / f"{3:016x}_0").write_bytes(b"short")
        (self.http / f"{4:016x}_0").write_bytes(b"\xff" * 4096)
        (self.http / f"{5:016x}_0").mkdir()
        os.mkfifo(self.http / f"{6:016x}_0")  # opening one waits for a writer
        self.assertIsNone(self.look()[0]["path"])
        with patch.object(tc.os, "scandir", side_effect=PermissionError("not permitted")):
            (self.http / "touch").write_bytes(b"")
            self.assertIsNone(self.look()[0]["path"])
        with patch.object(tc, "HTTP_IMAGE_CACHE", self.http / "gone"):
            self.assertIsNone(self.look()[0]["path"])
        with patch.object(tc, "HTTP_IMAGE_CACHE", self.http / f"{3:016x}_0"):
            self.assertIsNone(self.look()[0]["path"])

    def test_a_bad_index_file_is_rebuilt(self):
        self.put(1, AMS, PNG)
        self.out.mkdir()
        for junk in ("", "[]", "{", '{"version": 1, "folder": 7, "seen": 3, "objects": [1]}',
                     json.dumps({"version": 1, "folder": str(self.http), "seen": [[]], "objects": {OBJ: 5}}),
                     json.dumps({"version": 1, "folder": str(self.http), "seen": [], "bad": {}, "mtime_ns": 1,
                                 "objects": {OBJ: [[0, "../\0_0"]]}}),
                     json.dumps({"version": 1, "folder": str(self.http), "seen": [], "bad": {}, "mtime_ns": 1,
                                 "objects": {OBJ: [[float("inf"), "a_0"]]}})):
            (self.out / "teams-image-index.json").write_text(junk)
            self.assertIsNotNone(self.look()[0]["path"], junk)
        (self.out / "teams-image-index.json").write_text(json.dumps(
            {"version": 1, "folder": str(self.http), "seen": [1, "a_0"], "bad": {}, "mtime_ns": 1, "objects": {}}))
        with patch.object(tc, "HTTP_SCAN_SECONDS", -1):  # stopped at once: what was read is saved as it is
            self.assertIsNone(self.look()[0]["path"])
        self.assertIsNotNone(self.look()[0]["path"])

    def test_the_best_view_wins(self):
        self.put(1, AMS.replace("imgo", "small"), PNG + b"small")
        self.put(2, AMS, PNG + b"original")
        self.put(3, AMS.replace("imgo", "imgpsh_fullsize_anim"), PNG)
        self.assertEqual(self.look()[0]["size"], len(PNG))

    def test_the_index_forgets_entries_the_app_dropped(self):
        f = self.put(1, AMS, PNG)
        self.look()
        f.unlink()
        self.put(2, "https://a.example.test/app.js", b"js")
        self.look()
        d = json.loads((self.out / "teams-image-index.json").read_text())
        self.assertEqual((d["seen"], d["objects"]), ([f"{2:016x}_0"], {}))

    def test_an_unreadable_entry_is_read_once(self):
        for i in range(5):
            (self.http / f"{i:016x}_0").write_bytes(b"short")
        self.put(9, AMS2, PNG)
        self.assertEqual(len(self.reads(self.look)[1]), 6)
        with patch.object(tc.os, "scandir", side_effect=AssertionError("listed again")):
            self.assertEqual(self.reads(self.look)[1], [])
        self.put(10, AMS, PNG)
        got, seen = self.reads(self.look)
        self.assertEqual((bool(got[0]["path"]), seen), (True, [f"{10:016x}_0"]))

    def test_an_entry_cut_inside_its_key_is_tried_again(self):
        whole = cache_entry(self.PREFIX + AMS, PNG)
        for n, cut in enumerate((24, 40, 106)):
            with self.subTest(cut):
                f = self.http / f"{n + 1:016x}_0"
                f.write_bytes(whole[:cut])
                self.assertIsNone(self.look()[0]["path"])
                f.write_bytes(whole)
                self.assertIsNotNone(self.look()[0]["path"])
                f.unlink()

    def test_an_entry_that_could_not_be_opened_is_tried_again(self):
        """Permission given back, or a passing "too many open files": neither changes the entry's own time."""
        f = self.put(1, AMS, PNG)
        f.chmod(0)
        self.assertIsNone(self.look()[0]["path"])
        self.put(2, "https://a.example.test/app.js", b"js")
        self.assertIsNone(self.look()[0]["path"])
        f.chmod(0o600)
        self.assertIsNotNone(self.look()[0]["path"])

    def test_a_folder_whose_entries_could_not_be_looked_at_is_tried_again(self):
        self.put(1, AMS, PNG)
        self.http.chmod(0o444)  # its names can be listed, nothing more
        try:
            self.assertIsNone(self.look()[0]["path"])
        finally:
            self.http.chmod(0o755)
        self.assertIsNotNone(self.look()[0]["path"])

    def test_one_failed_open_does_not_lose_what_was_known(self):
        self.put(1, AMS, PNG)
        self.assertIsNotNone(self.look()[0]["path"])
        self.put(2, AMS2, PNG + b"2")
        with patch.object(tc, "_cache_key", side_effect=OSError(24, "Too many open files")):
            self.assertIsNotNone(self.look()[0]["path"])
        self.assertIsNotNone(self.look(img(AMS2, OBJ2))[0]["path"])

    def test_the_index_forgets_unreadable_entries_the_app_dropped(self):
        f = self.http / f"{1:016x}_0"
        f.write_bytes(b"short")
        self.look()
        index = self.out / "teams-image-index.json"
        self.assertEqual(list(json.loads(index.read_text())["bad"]), [f.name])
        f.unlink()
        self.look()
        self.assertEqual(json.loads(index.read_text())["bad"], {})

    def test_an_unreadable_service_worker_folder_is_null(self):
        self.put(1, AMS, PNG)
        with patch.object(tc.Path, "is_dir", side_effect=PermissionError("not permitted")):
            self.assertIsNotNone(self.look()[0]["path"])

    def test_a_huge_folder_stops_at_the_limit_and_the_next_run_goes_on(self):
        for i in range(30):
            self.put(i, f"https://a.example.test/{i}.js", b"js")
        with os.scandir(self.http) as entries:  # the picture goes in the entry the folder lists last
            last = [e.name for e in entries][-1]
        self.put(int(last[:-2], 16), AMS, PNG)
        clock, real = [0.0], tc._cache_key

        def slow(f):
            clock[0] += 1
            return real(f)
        runs = 0
        with patch.object(tc, "HTTP_SCAN_SECONDS", 10), patch.object(tc, "_cache_key", slow), \
                patch.object(tc.time, "monotonic", lambda: clock[0]):
            while runs < 9:
                before, runs = clock[0], runs + 1
                found = self.look()[0]["path"]
                self.assertLessEqual(clock[0] - before, 11, "one run stops at the limit")
                if found:
                    break
            self.assertTrue(found, "each run goes on where the last one stopped")
        self.assertIn(runs, (3, 4))


if __name__ == "__main__":
    unittest.main()
