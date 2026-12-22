#!/usr/bin/env python3
"""teams_cache.py `teams live --fetch-images`: an inline image the app's cache lacks is fetched through
the running app's DevTools port (only Runtime.evaluate, a GET, Teams image hosts only). A fake
DevTools endpoint stands in for Teams: synthetic data only, never a real tenant. Needs websockets."""
from __future__ import annotations

import no_real_teams  # noqa: E402,F401  (first: closes the real Teams and browser ports)
import base64
import contextlib
import http.server
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
sys.path.insert(0, str(HERE))
import teams_cache as tc  # noqa: E402
import teams_cache_images_test as base  # noqa: E402

OTHER = "https://pictures.elsewhere.test/cat.png"
SVG = b"<svg xmlns='http://www.w3.org/2000/svg'/>"


def raw():
    r = base.raw()
    t = base.NOW - 30_000
    r["replychains"][0]["messageMap"]["d"] = {
        "conversationId": base.DM, "id": str(t), "originalArrivalTime": t, "creator": base.BOB,
        "content": f"off site {base.img(OTHER)}", "messageType": "RichText/Html"}
    return r


class FakeTeams:
    """/json/list with one Teams page; its websocket answers Runtime.evaluate by running the fetch
    script's URL through self.reply(url) -> the dict the page script would return."""

    def __init__(self, reply):
        from websockets.sync.server import serve
        self.reply = reply
        self.calls: list[tuple[str, dict]] = []
        self.srv = serve(self.handler, "127.0.0.1", 0)
        ws_port = self.srv.socket.getsockname()[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps([
                    {"id": "w", "type": "service_worker", "url": "https://teams.microsoft.com/sw.js",
                     "webSocketDebuggerUrl": f"ws://127.0.0.1:{ws_port}/devtools/page/w"},
                    {"id": "p", "type": "page", "title": "Chat | Microsoft Teams",
                     "url": "https://teams.microsoft.com/v2/",
                     "webSocketDebuggerUrl": f"ws://127.0.0.1:{ws_port}/devtools/page/p"}]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def handler(self, ws):
        try:
            for msg in ws:
                msg = json.loads(msg)
                self.calls.append((msg["method"], msg.get("params", {})))
                result = {}
                if msg["method"] == "Runtime.evaluate":
                    url = json.loads(re.search(r"const url = (\"[^\"]*\")", msg["params"]["expression"]).group(1))
                    result = {"result": {"type": "object", "value": self.reply(url)}}
                ws.send(json.dumps({"id": msg["id"], "result": result}))
        except Exception as e:  # noqa: BLE001 - client hang-up is the normal end
            if "ConnectionClosed" not in type(e).__name__:
                raise

    def urls(self):
        return [json.loads(re.search(r"const url = (\"[^\"]*\")", p["expression"]).group(1))
                for m, p in self.calls if m == "Runtime.evaluate"]

    def close(self):
        self.srv.shutdown()
        self.http.shutdown()
        self.http.server_close()


def ok(blob, via="fetch"):
    return {"via": via, "status": 200, "data": base64.b64encode(blob).decode()}


class FetchImages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.storage = root / "CacheStorage"
        self.out = root / "c"
        data = tc.decode(raw())
        self.p = patch.object(tc, "load", lambda *a, **k: json.loads(json.dumps(data)))
        self.p.start()
        self.env = patch.dict(os.environ, {"WHOSAID_TEAMS_IMAGE_CACHE": str(self.storage),
                                           "WHOSAID_CACHE_DIR": str(self.out),
                                           "WHOSAID_TEAMS_IMAGE_HOSTS": "asm.test"})
        self.env.start()
        self.fakes: list[FakeTeams] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()
        self.env.stop()
        self.p.stop()
        self.tmp.cleanup()

    def fake(self, reply):
        f = FakeTeams(reply)
        self.fakes.append(f)
        return f

    def live(self, *extra):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(tc.main(["live", "--since", "1d", "--json", *extra]), 0)
        return json.loads(buf.getvalue())

    def rows(self, res):
        return {m["text"]: m for m in res["messages"]}

    def test_uncached_image_is_fetched_through_the_app(self):
        f = self.fake(lambda url: ok(base.PNG) if url == base.AMS2 else {"via": "fetch", "status": 404})
        base.LiveAttachments.put(self, "0000000000000001_0", base.AMS, base.PNG)  # the first one is cached
        res = self.live("--fetch-images", "--port", str(f.port))
        a, b = self.rows(res)["look [image] and [image: chart]"]["attachments"]
        self.assertEqual(set(b), {"kind", "path", "mime", "size", "source_id", "url", "alt"})
        self.assertEqual((b["mime"], b["size"], b["source_id"], b["url"], b["alt"]),
                         ("image/png", len(base.PNG), base.OBJ2, base.AMS2, "chart"))
        p = Path(b["path"])
        self.assertEqual(p.read_bytes(), base.PNG)
        self.assertEqual(p.parent, (self.out / "teams-images").resolve())
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        self.assertIsNotNone(a["path"])
        self.assertEqual(f.urls(), [base.AMS2])  # the cached one is not fetched again
        self.assertEqual({m for m, _ in f.calls}, {"Runtime.evaluate"})  # read-only: nothing typed or clicked
        self.assertEqual(res["images_fetch"], {"port": f.port, "attempted": 1, "fetched": 1, "failed": [],
                                               "error": None})
        self.assertNotIn(base64.b64encode(base.PNG).decode()[:16], json.dumps(res))  # no bytes in the JSON

    def test_off_by_default(self):
        f = self.fake(lambda url: ok(base.PNG))
        with patch.dict(os.environ, {"WHOSAID_TEAMS_CDP_PORT": str(f.port)}):
            res = self.live()
        self.assertEqual(f.calls, [])
        self.assertNotIn("images_fetch", res)
        a, b = self.rows(res)["look [image] and [image: chart]"]["attachments"]
        self.assertEqual((a["path"], b["path"]), (None, None))

    def test_only_teams_image_hosts_are_fetched(self):
        f = self.fake(lambda url: ok(base.PNG))
        res = self.live("--fetch-images", "--port", str(f.port))
        self.assertNotIn(OTHER, f.urls())
        self.assertEqual(sorted(f.urls()), sorted([base.AMS, base.AMS2]))
        self.assertIsNone(self.rows(res)["off site [image]"]["attachments"][0]["path"])
        self.assertFalse(tc.fetchable("http://x.asm.test/a.png"))  # https only
        self.assertFalse(tc.fetchable("https://asm.test.evil.test/a.png"))
        self.assertTrue(tc.fetchable("https://eu.asm.test/v1/objects/1/views/imgo"))

    def test_failures_are_reported_and_leave_path_null(self):
        replies = {base.AMS: {"via": "fetch", "status": 401}, base.AMS2: ok(SVG)}
        f = self.fake(lambda url: replies[url])
        res = self.live("--fetch-images", "--port", str(f.port))
        a, b = self.rows(res)["look [image] and [image: chart]"]["attachments"]
        self.assertEqual((a["path"], b["path"]), (None, None))
        fx = res["images_fetch"]
        self.assertEqual((fx["attempted"], fx["fetched"], fx["error"]), (2, 0, None))
        self.assertEqual(fx["failed"], [{"url": base.AMS, "error": "fetch: HTTP 401"},
                                        {"url": base.AMS2, "error": "not a png, jpeg, gif or webp"}])
        self.assertFalse((self.out / "teams-images").exists())

    def test_port_down_keeps_going(self):
        f = self.fake(lambda url: ok(base.PNG))
        port = f.port
        f.close()
        self.fakes.remove(f)
        res = self.live("--fetch-images", "--port", str(port))
        fx = res["images_fetch"]
        self.assertIn("cannot reach the Teams DevTools port", fx["error"])
        self.assertEqual(fx["attempted"], 0)
        a, b = self.rows(res)["look [image] and [image: chart]"]["attachments"]
        self.assertEqual((a["path"], b["path"]), (None, None))

    def test_the_page_script_is_a_get(self):
        js = tc._JS_FETCH % {"url": json.dumps(base.AMS), "max": 10, "ms": 1000}
        self.assertIn("method: 'GET'", js)
        self.assertIn("caches.match", js)
        for verb in ("POST", "PUT", "DELETE", "click(", "dispatchEvent", "location", ".put("):
            self.assertNotIn(verb, js)


if __name__ == "__main__":
    unittest.main()
