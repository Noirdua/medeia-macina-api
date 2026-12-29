from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from cmdlet import _shared as sh
from medeia_api import server as api_server

TOKEN = "debug-test-token"
FILE_HASH = "b" * 64


class _HydrusLike:
    STORE_TYPE = "hydrusnetwork"

    def __init__(self):
        self.calls = []

    def debug_metadata(self, file_hash):
        self.calls.append(file_hash)
        return {
            "hash": file_hash,
            "plugin": "hydrusnetwork",
            "metadata": {"metadata": [{"hash": file_hash, "tags": {"svc": {"storage_tags": {"0": ["title:x"]}}}}]},
        }


class _PlainStore:
    STORE_TYPE = "local"


@pytest.fixture
def serve():
    servers = []

    def start():
        class TestHandler(api_server.Handler):
            pass

        TestHandler.settings = {"host": "127.0.0.1", "port": 0, "token": TOKEN}
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        servers.append((httpd, thread))
        return httpd.server_address[1]

    yield start
    for httpd, thread in servers:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def _get(port, path, token=TOKEN):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"X-Medeia-Token": token} if token else {}
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    body = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, body


def test_debug_metadata_returns_plugin_raw_json(serve, monkeypatch):
    store = _HydrusLike()
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (store, None, None))
    port = serve()
    status, body = _get(port, f"/debug-metadata?instance=hydrus_main&hash={FILE_HASH.upper()}")
    assert status == 200
    assert body["ok"] is True
    assert body["instance"] == "hydrus_main"
    assert body["metadata"]["metadata"][0]["tags"]["svc"]["storage_tags"]["0"] == ["title:x"]
    assert store.calls == [FILE_HASH]


def test_debug_metadata_unsupported_auth_and_missing_params(serve, monkeypatch):
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (_PlainStore(), None, None))
    port = serve()
    status, body = _get(port, f"/debug-metadata?instance=local&hash={FILE_HASH}")
    assert status == 404
    assert body["unsupported"] is True

    status, _ = _get(port, f"/debug-metadata?instance=local&hash={FILE_HASH}", token="")
    assert status == 401

    status, body = _get(port, "/debug-metadata?instance=local")
    assert status == 400

    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (None, None, None))
    status, body = _get(port, f"/debug-metadata?instance=nope&hash={FILE_HASH}")
    assert status == 404
