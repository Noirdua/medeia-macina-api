from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from cmdlet import _shared as sh
from medeia_api import server as api_server

TOKEN = "restore-test-token"
PATH = "/maintenance/bulk-tags"


class _HydrusLike:
    STORE_TYPE = "hydrusnetwork"

    def __init__(self):
        self.calls = []

    def bulk_edit_tags(self, *, query, op, tags, new_tag=None, service="my tags", dry_run=True, sample_limit=50):
        self.calls.append((query, op, tuple(tags), new_tag, service, dry_run, sample_limit))
        if query == "bad":
            raise ValueError("bad query")
        out = {"dry_run": dry_run, "matched": 3, "count": 2, "samples": [{"hash": "a" * 64, "title": "t", "before": [], "after": ["x"]}], "tag_services": ["my tags"]}
        if not dry_run:
            out.update({"changed": 2, "failed": 0, "failures": []})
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


def test_bulk_tags_preview_and_apply(serve, monkeypatch):
    store = _HydrusLike()
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (store, None, None))
    port = serve()
    status, body = _post(port, {"instance": "rpi", "query": "title:*tarot*", "op": "add", "tags": ["reviewed"]})
    assert status == 200 and body["ok"] is True and body["dry_run"] is True
    assert body["count"] == 2 and body["instance"] == "rpi"
    status, body = _post(port, {"instance": "rpi", "query": "*", "op": "rename", "tags": "creator:*", "new_tag": "author:", "service": "downloader tags", "dry_run": False})
    assert status == 200 and body["changed"] == 2 and body["dry_run"] is False
    assert store.calls == [
        ("title:*tarot*", "add", ("reviewed",), None, "my tags", True, 50),
        ("*", "rename", ("creator:*",), "author:", "downloader tags", False, 50),
    ]
    status, body = _post(port, {"instance": "rpi", "query": "bad", "op": "add", "tags": ["x"]})
    assert status == 400 and body["error"] == "bad query"


def test_bulk_tags_errors(serve, monkeypatch):
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (_PlainStore(), None, None))
    port = serve()
    status, body = _post(port, {"instance": "local", "query": "*", "op": "add", "tags": ["x"]})
    assert status == 404 and body["unsupported"] is True

    status, _ = _post(port, {"instance": "local", "query": "*", "op": "add", "tags": ["x"]}, token="")
    assert status == 401

    status, _ = _post(port, {"instance": "local", "op": "add", "tags": ["x"]})
    assert status == 400
    status, _ = _post(port, {"instance": "local", "query": "*", "op": "rename", "tags": ["x"]})
    assert status == 400

    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (None, None, None))
    status, _ = _post(port, {"instance": "nope", "query": "*", "op": "add", "tags": ["x"]})
    assert status == 404
