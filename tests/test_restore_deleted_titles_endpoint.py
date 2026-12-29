from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from cmdlet import _shared as sh
from medeia_api import server as api_server

TOKEN = "restore-test-token"
PATH = "/maintenance/restore-deleted-titles"


class _HydrusLike:
    STORE_TYPE = "hydrusnetwork"

    def __init__(self):
        self.calls = []

    def restore_deleted_titles(self, *, dry_run=True, sample_limit=50):
        self.calls.append((dry_run, sample_limit))
        out = {"dry_run": dry_run, "count": 2, "samples": [{"hash": "a" * 64, "title": "tarot card meanings 2"}]}
        if not dry_run:
            out.update({"restored": 2, "failed": 0, "failures": []})
        return out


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


def _post(port, body, token=TOKEN, path=PATH):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Medeia-Token"] = token
    conn.request("POST", path, body=json.dumps(body), headers=headers)
    resp = conn.getresponse()
    data = json.loads(resp.read() or b"{}")
    conn.close()
    return resp.status, data


def test_restore_deleted_titles_scan_and_apply(serve, monkeypatch):
    store = _HydrusLike()
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (store, None, None))
    port = serve()
    status, body = _post(port, {"instance": "rpi"})
    assert status == 200 and body["ok"] is True and body["dry_run"] is True
    assert body["count"] == 2 and body["instance"] == "rpi"
    status, body = _post(port, {"instance": "rpi", "dry_run": False})
    assert status == 200 and body["restored"] == 2 and body["dry_run"] is False
    assert store.calls == [(True, 50), (False, 50)]


def test_restore_deleted_titles_errors(serve, monkeypatch):
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (_PlainStore(), None, None))
    port = serve()
    status, body = _post(port, {"instance": "local"})
    assert status == 404 and body["unsupported"] is True

    status, _ = _post(port, {"instance": "local"}, token="")
    assert status == 401

    status, _ = _post(port, {})
    assert status == 400

    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (None, None, None))
    status, _ = _post(port, {"instance": "nope"})
    assert status == 404
