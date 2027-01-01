from __future__ import annotations

import base64
import hashlib
import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from medeia_api import server as api_server

HASH = "c" * 64


class FakeBackend:
    def __init__(self):
        self.notes = {HASH: {"text": "saved text"}}
        self.tags = {}
        self.files = {}
        self.rels = []
        self._client = self

    def get_note(self, file_hash):
        return dict(self.notes.get(file_hash, {}))

    def set_note(self, file_hash, name, text):
        self.notes.setdefault(file_hash, {})[name] = text
        return True

    def add_tags_bulk(self, items, service_name=None):
        for h, tags in items:
            self.tags.setdefault(h, []).extend(tags)
        return True

    def add_file(self, path):
        data = Path(path).read_bytes()
        h = hashlib.sha256(data).hexdigest()
        self.files[h] = data
        return {"hash": h, "status": 1}

    def search_files(self, tags, **kw):
        return {"hashes": [h for h, t in self.tags.items() if tags[0] in t]}

    def set_relationship(self, a, b, rel):
        self.rels.append((a, b, rel))
        return {}

    def get_file(self, h, **kw):
        folder = Path(self.tmp) / (h + ".png")
        if h in self.files:
            folder.write_bytes(self.files[h])
            return folder
        return None


class FakeHydrus:
    def __init__(self, backend):
        self.backend = backend

    def resolve_backend(self, instance):
        return instance or "rpi", self.backend


@pytest.fixture()
def api(monkeypatch, tmp_path):
    backend = FakeBackend()
    backend.tmp = tmp_path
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
    ctype = resp.getheader("Content-Type")
    conn.close()
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = raw
    return resp.status, payload, ctype


def test_annotations_saved_in_bookmarks_note_and_exported(api):
    port, backend = api
    state = {
        "version": 2,
        "bookmarks": [],
        "deleted": {},
        "annotations": [{"id": "n1", "type": "note", "location": "epubcfi(/6/2)", "text": "Hello", "created": "2026-12-31T10:00:00Z", "updated": "2026-12-31T10:00:00Z"}],
    }
    status, payload, _ = _request(port, "POST", "/reader/bookmarks", {"hash": HASH, "instance": "rpi", "data": state}, {"X-Medeia-Token": "secret"})
    assert status == 200 and payload["data"]["annotations"][0]["id"] == "n1"
    # An older reader saving without annotations must not drop them.
    status, payload, _ = _request(port, "POST", "/reader/bookmarks", {"hash": HASH, "data": {"version": 1, "bookmarks": [], "deleted": {}, "position": None}}, {"X-Medeia-Token": "secret"})
    assert [a["id"] for a in payload["data"]["annotations"]] == ["n1"]
    status, payload, _ = _request(port, "POST", "/reader/annotations/export?token=secret", {"hash": HASH, "title": "Book"})
    assert status == 200 and payload["saved"] is True
    assert "Hello" in backend.notes[HASH]["reading notes"]
    assert backend.notes[HASH]["text"] == "saved text"


def test_screen_clip_upload_list_and_image(api):
    port, backend = api
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"clip").decode()
    status, payload, _ = _request(port, "POST", "/reader/clips", {"hash": HASH, "instance": "rpi", "png": png, "title": "Sample", "page": "2"}, {"X-Medeia-Token": "secret"})
    assert status == 200 and payload["available"] is True
    clip = payload["hash"]
    assert payload["related"] is True
    assert backend.rels == [(clip, HASH, 3)]
    status, payload, _ = _request(port, "GET", f"/reader/clips?hash={HASH}&instance=rpi&token=secret")
    assert status == 200 and [c["hash"] for c in payload["clips"]] == [clip]
    status, data, ctype = _request(port, "GET", f"/reader/clip?hash={clip}&instance=rpi&token=secret")
    assert status == 200 and ctype == "image/png" and data.startswith(b"\x89PNG")
    status, _, _ = _request(port, "GET", f"/reader/clips?hash={HASH}")
    assert status == 401


def test_reader_serves_notes_and_clip_modules(api):
    port, _ = api
    for path in ("/foliate/reader-notes.js", "/foliate/reader-clips.js", "/foliate/screen-clip.js"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 200, path
