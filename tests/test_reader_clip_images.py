from __future__ import annotations

import base64
import http.client
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from medeia_api import server as api_server
from plugins.hydrusnetwork.api import HydrusNetwork

CLIP = "d" * 64
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
JPEG = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"thumbnail" + bytes([0xFF, 0xD9])


@pytest.fixture()
def hydrus(monkeypatch):
    state = {"mode": "ok", "requests": [], "instances": []}

    class HydrusHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            state["requests"].append({
                "path": u.path,
                "query": q,
                "key": self.headers.get("Hydrus-Client-API-Access-Key"),
                "session": self.headers.get("Hydrus-Client-API-Session-Key"),
            })
            status, body, ctype = 200, b"", "application/octet-stream"
            mode = state["mode"]
            session = self.headers.get("Hydrus-Client-API-Session-Key")
            if session == "expired":
                status, body, ctype = 419, b"Session expired", "text/plain"
            elif self.headers.get("Hydrus-Client-API-Access-Key") != "hydrus-test-key" and session != "session-ok":
                status, body, ctype = 403, b"Forbidden", "text/plain"
            elif mode == "error":
                status, body, ctype = 500, b"Hydrus error", "text/plain"
            elif mode == "invalid":
                status, body, ctype = 200, b'{"error": "unexpected"}', "application/json"
            elif q.get("hash") != [CLIP] or mode == "missing":
                status, body, ctype = 404, b"Not found", "text/plain"
            elif u.path == "/get_files/file":
                body, ctype = PNG, "image/png"
            elif u.path == "/get_files/thumbnail":
                if mode == "no-thumbnail":
                    status, body, ctype = 404, b"No thumbnail", "text/plain"
                else:
                    body, ctype = JPEG, "image/jpeg"
            else:
                status = 404
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), HydrusHandler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    url = "http://127.0.0.1:" + str(server.server_address[1])
    client = HydrusNetwork(url=url, access_key="hydrus-test-key")

    class RemoteBackend:
        _client = client

        def get_file(self, file_hash, **kwargs):
            # A remote Hydrus returns a browser URL instead of a local path.
            return url + "/get_files/file?hash=" + file_hash + "&Hydrus-Client-API-Access-Key=hydrus-test-key"

    backend = RemoteBackend()

    def resolve(instance=""):
        state["instances"].append(instance)
        return backend if instance in ("", "rpi") else None

    import plugins.foliate.bookmarks as bookmarks
    monkeypatch.setattr(bookmarks, "_hydrus_backend", resolve)
    monkeypatch.setitem(api_server.Handler.settings, "token", "secret")
    api = ThreadingHTTPServer(("127.0.0.1", 0), api_server.Handler)
    threading.Thread(target=api.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    state["port"] = api.server_address[1]
    state["client"] = client
    state["backend"] = backend
    
    try:
        yield state
    finally:
        api.shutdown()
        api.server_close()
        server.shutdown()
        server.server_close()

def get(state, query):
    conn = http.client.HTTPConnection("127.0.0.1", state["port"], timeout=30)
    conn.request("GET", "/reader/clip?" + query)
    resp = conn.getresponse()
    body = resp.read()
    headers = dict((k.lower(), v) for k, v in resp.getheaders())
    conn.close()
    return resp.status, body, headers


def test_serves_binary_png(hydrus):
    status, body, headers = get(hydrus, f"hash={CLIP}&instance=rpi&token=secret")
    assert status == 200
    assert body == PNG
    assert headers["content-type"] == "image/png"
    assert int(headers["content-length"]) == len(PNG)
    # The Medeia token is never forwarded to Hydrus.
    assert hydrus["requests"][-1]["key"] == "hydrus-test-key"
    assert hydrus["requests"][-1]["query"] == {"hash": [CLIP]}


def test_serves_thumbnail_and_store_alias(hydrus):
    status, body, headers = get(hydrus, f"file_hash={CLIP}&store=rpi&token=secret&thumbnail=1")
    assert status == 200
    assert body == JPEG
    assert headers["content-type"] == "image/jpeg"
    status, body, _ = get(hydrus, f"hash={CLIP}&token=secret")
    assert status == 200 and body == PNG


@pytest.mark.parametrize("mode,expected", [("missing", 404), ("error", 502), ("invalid", 502)])
def test_hydrus_errors_return_json(hydrus, mode, expected, caplog):
    hydrus["mode"] = mode
    status, body, headers = get(hydrus, f"hash={CLIP}&instance=rpi&token=secret")
    assert status == expected
    assert headers["content-type"].startswith("application/json")
    payload = json.loads(body)
    assert payload["ok"] is False and payload["error"]
    assert b"hydrus-test-key" not in body
    assert any(r.exc_info for r in caplog.records)


def test_bad_requests_and_unexpected_errors(hydrus, caplog):
    assert get(hydrus, f"hash={CLIP}&instance=rpi")[0] == 401
    assert get(hydrus, "hash=bad&token=secret")[0] == 400
    assert get(hydrus, f"hash={CLIP}&instance=unknown&token=secret")[0] == 404

    def broken():
        raise RuntimeError("backend broke")

    type(hydrus["backend"])._client = property(lambda self: broken())
    try:
        status, body, headers = get(hydrus, f"hash={CLIP}&instance=rpi&token=secret")
    finally:
        type(hydrus["backend"])._client = hydrus["client"]
    assert status == 502
    assert json.loads(body)["ok"] is False
    assert any(r.exc_info for r in caplog.records)
