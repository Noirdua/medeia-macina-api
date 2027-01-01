from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from cmdlet import _shared as sh
from medeia_api import server as api_server

TOKEN = "extras-test-token"
A = "a" * 64
B = "b" * 64


class _Client:
    def _get(self, endpoint, query=None):
        hashes = json.loads(query["hashes"])
        out = []
        for h in hashes:
            item = {"hash": h, "ext": ".png", "tags": {"s": {"display_tags": {"0": ["title:pic " + h[0]]}}}}
            if query.get("include_notes") == "true":
                item["notes"] = {"comment": "note text"}
            out.append(item)
        return {"metadata": out}

    def get_file_relationships(self, file_hash):
        return {"file_relationships": {A: {"is_king": True, "king": A, "8": [A, B], "3": [], "0": [], "1": []}}}


class _Hydrus:
    STORE_TYPE = "hydrusnetwork"
    NAME = "rpi"

    def __init__(self):
        self._client = _Client()

    def get_metadata(self, file_hash):
        return {"hash": file_hash, "title": "pic", "ext": ".png"}


class _Plain:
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
    raw = resp.read()
    conn.close()
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        body = raw
    return resp.status, body


def test_details_extras_notes_and_relations(serve, monkeypatch):
    from plugins.hydrusnetwork import details_extras

    details_extras.clear_cache()
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (_Hydrus(), None, None))
    port = serve()
    status, body = _get(port, f"/details/extras?instance=rpi&hash={A}")
    assert status == 200 and body["supported"] is True
    assert body["notes"] == [{"name": "comment", "content": "note text"}]
    groups = body["relations"]["groups"]
    assert groups[0]["kind"] == "duplicates" and groups[0]["count"] == 1
    assert groups[0]["items"][0]["is_king"] is True
    assert body["relations"]["is_king"] is True


def test_details_extras_auth_and_other_backends(serve, monkeypatch):
    port = serve()
    status, _ = _get(port, f"/details/extras?instance=rpi&hash={A}", token="wrong")
    assert status == 401
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (_Plain(), None, None))
    status, body = _get(port, f"/details/extras?instance=local&hash={A}")
    assert status == 200 and body["supported"] is False and body["notes"] == []


def test_details_item_builds_details(serve, monkeypatch):
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (_Hydrus(), None, None))
    port = serve()
    status, body = _get(port, f"/details/item?instance=rpi&hash={B}")
    assert status == 200
    assert body["details"]["target"]["hash"] == B
    status, _ = _get(port, "/details/item?instance=rpi&hash=short")
    assert status == 400
