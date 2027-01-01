from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from medeia_api import server as api_server

HASH = "c" * 64


class FakeBackend:
    def __init__(self):
        self.notes = {"text": "saved text"}

    def get_note(self, file_hash):
        return dict(self.notes)

    def set_note(self, file_hash, name, text):
        self.notes[name] = text
        return True


class FakeHydrus:
    def __init__(self, backend):
        self.backend = backend

    def resolve_backend(self, instance):
        return instance or "rpi", self.backend


@pytest.fixture()
def api(monkeypatch):
    backend = FakeBackend()
    fake = FakeHydrus(backend)
    import PluginCore.registry as registry

    original = registry.get_plugin

    def get_plugin(name, config=None):
        if name == "hydrusnetwork":
            return fake
        return original(name, config)

    monkeypatch.setattr(registry, "get_plugin", get_plugin)
    monkeypatch.setitem(api_server.Handler.settings, "token", "secret")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), api_server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1], backend
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=hdrs)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = raw
    return resp.status, payload


def test_bookmarks_round_trip_through_hydrus_note(api):
    port, backend = api
    status, payload = _request(port, "GET", f"/reader/bookmarks?hash={HASH}&instance=rpi&token=secret")
    assert status == 200 and payload["available"] is True and payload["data"]["bookmarks"] == []

    state = {
        "version": 1,
        "bookmarks": [{"id": "a", "location": "epubcfi(/6/4)", "label": "Chapter 1 - hello", "created": "2026-12-31T10:00:00Z", "updated": "2026-12-31T10:00:00Z"}],
        "position": {"location": "epubcfi(/6/6)", "fraction": 0.4, "updated": "2026-12-31T10:05:00Z"},
    }
    status, payload = _request(port, "POST", "/reader/bookmarks", {"hash": HASH, "instance": "rpi", "data": state}, {"X-Medeia-Token": "secret"})
    assert status == 200 and payload["saved"] is True
    assert json.loads(backend.notes["bookmarks"])["bookmarks"][0]["id"] == "a"
    assert backend.notes["text"] == "saved text"

    status, payload = _request(port, "GET", f"/reader/bookmarks?hash={HASH}&token=secret")
    assert payload["data"]["position"]["location"] == "epubcfi(/6/6)"

    # Plugin route works too.
    status, payload = _request(port, "GET", f"/plugin/foliate/bookmarks?hash={HASH}", headers={"X-Medeia-Token": "secret"})
    assert status == 200 and payload["data"]["bookmarks"][0]["label"] == "Chapter 1 - hello"


def test_bookmarks_requires_token_and_valid_hash(api):
    port, _ = api
    status, _ = _request(port, "GET", f"/reader/bookmarks?hash={HASH}&token=wrong")
    assert status == 401
    status, _ = _request(port, "POST", "/reader/bookmarks", {"hash": HASH, "data": {}})
    assert status == 401
    status, payload = _request(port, "GET", "/reader/bookmarks?hash=bad&token=secret")
    assert status == 400 and payload["ok"] is False


def test_reader_page_serves_bookmarks_ui(api):
    port, _ = api
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", "/reader.html")
    html = conn.getresponse().read().decode()
    conn.request("GET", "/ebook-reader.js")
    js = conn.getresponse().read().decode()
    conn.request("GET", "/foliate/bookmarks.js")
    resp = conn.getresponse()
    module_status = resp.status
    resp.read()
    conn.close()
    assert 'id="bookmarks-panel"' in html and 'id="bookmark-toggle"' in html
    assert "/reader/bookmarks" in js
    assert module_status == 200
