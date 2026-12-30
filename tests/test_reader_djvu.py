from __future__ import annotations

import http.client
import json
import shutil
import threading
import time
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from medeia_api import server as api_server

SAMPLE = Path("/tmp/djvu-text-sample.djvu")


@pytest.fixture()
def api(tmp_path, monkeypatch):
    if not SAMPLE.is_file():
        pytest.skip("sample DjVu missing")
    books = tmp_path / "books"
    books.mkdir()
    shutil.copy(SAMPLE, books / "tarot book.djvu")
    (books / "notes.txt").write_text("not a book")
    monkeypatch.setattr(api_server, "resolve_view_file", lambda raw: (books / Path(str(raw)).name) if (books / Path(str(raw)).name).is_file() else None)
    from plugins.foliate import djvu

    monkeypatch.setattr(djvu.tempfile, "gettempdir", lambda: str(tmp_path / "cache"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), api_server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1], books
    finally:
        httpd.shutdown()
        httpd.server_close()


def _get(port, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    out = (resp.status, {k.lower(): v for k, v in resp.getheaders()}, data)
    conn.close()
    return out


def test_djvu_status_converts_and_reader_serves_pdf(api):
    port, books = api
    q = urllib.parse.urlencode({"path": str(books / "tarot book.djvu")})
    deadline = time.time() + 60
    while True:
        status, _, body = _get(port, f"/reader/djvu-status?{q}&retry=1")
        payload = json.loads(body)
        if payload.get("state") != "converting" or time.time() > deadline:
            break
        time.sleep(0.2)
    if not shutil.which("ddjvu"):
        assert payload["state"] == "error"
        assert "DjVuLibre" in payload["error"]
        return
    assert status == 200, payload
    assert payload["state"] == "ready"
    status, headers, body = _get(port, f"/reader/file?{q}&filename=tarot%20book.djvu")
    assert status == 200
    assert headers["content-type"] == "application/pdf"
    assert "tarot book.pdf" in headers["content-disposition"]
    assert body.startswith(b"%PDF")
    status, headers, part = _get(port, f"/reader/file?{q}", headers={"Range": "bytes=0-3"})
    assert status == 206 and part == b"%PDF"


def test_djvu_text_endpoint(api):
    port, books = api
    q = urllib.parse.urlencode({"path": str(books / "tarot book.djvu")})
    status, _, body = _get(port, f"/reader/djvu-text?{q}")
    payload = json.loads(body)
    if not shutil.which("djvutxt"):
        assert status == 501 and "DjVuLibre" in payload["error"]
        return
    assert status == 200
    assert "Hello DjVu text layer" in payload["text"]


def test_djvu_endpoints_reject_non_djvu_and_missing(api):
    port, books = api
    q = urllib.parse.urlencode({"path": str(books / "notes.txt")})
    status, _, body = _get(port, f"/reader/djvu-text?{q}")
    assert status == 400
    status, _, body = _get(port, "/reader/djvu-status?" + urllib.parse.urlencode({"path": str(books / "nope.djvu")}))
    assert status == 404


def test_regular_pdf_books_still_served_unchanged(api):
    port, books = api
    (books / "plain.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    q = urllib.parse.urlencode({"path": str(books / "plain.pdf")})
    status, headers, body = _get(port, f"/reader/file?{q}")
    assert status == 200
    assert headers["content-type"] == "application/pdf"
    assert body == b"%PDF-1.4\n%%EOF\n"
