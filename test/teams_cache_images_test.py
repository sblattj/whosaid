#!/usr/bin/env python3
"""teams_cache.py inline images: `teams live --json` carries attachments, one per <img>,
with a local copy when the app's CacheStorage holds the image. Synthetic data only."""
from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
