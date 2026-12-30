from __future__ import annotations

import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import pytest

from medeia_api import server as api_server

TOKEN = "client-play-token"
DATA = bytes(range(256)) * 40  # 10240 bytes


class _Upstream(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).seen.append({k: v for k, v in self.headers.items()})
        rng = self.headers.get("Range")
        body = DATA
        status = 200
        start, end = 0, len(DATA) - 1
        if rng and rng.startswith("bytes="):
            first, _, last = rng[6:].partition("-")
            start = int(first or 0)
            end = int(last) if last else len(DATA) - 1
            body = DATA[start:end + 1]
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def upstream():
    _Upstream.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=2)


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


def _request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=hdrs)
    resp = conn.getresponse()
    payload = resp.read()
    out = (resp.status, {k.lower(): v for k, v in resp.getheaders()}, payload)
    conn.close()
    return out


def test_client_link_returns_plugin_link_without_launching_host_mpv(serve, monkeypatch):
    from medeia_api import media_playback

    def boom(*a, **k):
        raise AssertionError("host mpv must not be launched for client playback")

    monkeypatch.setattr(media_playback, "play_mpv_url", boom)
    port = serve()
    hydrus = "http://127.0.0.1:45869/get_files/file?hash=" + "b" * 64
    status, _, raw = _request(
        port, "POST", "/mpv/client-link",
        body={"path": hydrus, "title": "Tarot", "instance": "rpi", "platform": "ios",
              "base_url": f"http://100.115.180.25:{port}"},
        headers={"X-Medeia-Token": TOKEN},
    )
    payload = json.loads(raw)
    assert status == 200, payload
    assert payload["target"] == "client"
    assert payload["href"].startswith("vlc-x-callback://x-callback-url/stream?url=")
    assert payload["stream_url"].startswith(f"http://100.115.180.25:{port}/media/stream/")
    assert parse_qs(urlparse(payload["stream_url"]).query)["token"] == [TOKEN]

    status, _, raw = _request(port, "POST", "/plugin/mpv/client-link", body={"path": hydrus, "platform": "android"},
                             headers={"X-Medeia-Token": TOKEN})
    assert status == 200 and json.loads(raw)["href"].startswith("intent://")

    status, _, _ = _request(port, "POST", "/mpv/client-link", body={"path": hydrus})
    assert status == 401


def test_stream_local_file_with_query_token_and_range(serve, monkeypatch, tmp_path):
    from medeia_api import media_stream

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(DATA)
    monkeypatch.setattr("medeia_api.file_access.resolve_view_file", lambda raw: clip if raw == str(clip) else None)
    port = serve()
    path = f"/media/stream/My%20clip.mp4?path={quote(str(clip))}&token={TOKEN}"
    status, headers, body = _request(port, "GET", path)
    assert status == 200 and body == DATA
    assert headers["content-type"] == "video/mp4"
    assert "My%20clip.mp4" in headers["content-disposition"]

    status, headers, body = _request(port, "GET", path, headers={"Range": "bytes=100-199"})
    assert status == 206 and body == DATA[100:200]
    assert headers["content-range"] == f"bytes 100-199/{len(DATA)}"

    status, headers, body = _request(port, "HEAD", path)
    assert status == 200 and body == b"" and headers["content-length"] == str(len(DATA))

    status, _, _ = _request(port, "GET", f"/media/stream/x.mp4?path={quote(str(clip))}&token=wrong")
    assert status == 401
    status, _, _ = _request(port, "GET", f"/media/stream/x.mp4?path=/etc/passwd.mp4&token={TOKEN}")
    assert status == 404
    assert media_stream.is_stream_path("/media/stream")


def test_stream_proxies_remote_hydrus_url_with_range(serve, upstream, monkeypatch):
    monkeypatch.setattr(
        "medeia_api.media_stream._hydrus_configs",
        lambda: [("rpi", {"URL": f"http://127.0.0.1:{upstream}", "API": "hk"})],
    )
    port = serve()
    remote = f"http://127.0.0.1:{upstream}/get_files/file?hash={'c' * 64}"
    path = f"/media/stream/remote.mp4?url={quote(remote, safe='')}&instance=rpi&token={TOKEN}"
    status, headers, body = _request(port, "GET", path, headers={"Range": "bytes=10-19"})
    assert status == 206 and body == DATA[10:20]
    assert headers["content-range"] == f"bytes 10-19/{len(DATA)}"
    assert headers["content-type"] == "video/mp4"
    assert _Upstream.seen[-1].get("Hydrus-Client-API-Access-Key") == "hk"
    assert _Upstream.seen[-1].get("Range") == "bytes=10-19"

    status, _, body = _request(port, "GET", path)
    assert status == 200 and body == DATA

    status, _, _ = _request(port, "GET", f"/media/stream/x?url={quote('http://example.com/page.html', safe='')}&token={TOKEN}")
    assert status == 400


@pytest.mark.parametrize("remote", [
    "ftp://example.com/video.mp4",
    "file:///tmp/video.mp4",
    "http://127.0.0.1:9999/video.mp4",
    "http://localhost:9999/video.mp4",
    "http://[::1]:9999/video.mp4",
    "http://[::ffff:127.0.0.1]:9999/video.mp4",
    "http://169.254.169.254/video.mp4",
    "http://[fe80::1]/video.mp4",
    "http://0.0.0.0:9999/video.mp4",
])
def test_stream_refuses_unsafe_proxy_targets(serve, monkeypatch, remote):
    monkeypatch.setattr("medeia_api.media_stream._hydrus_configs", lambda: [])

    def boom(*args, **kwargs):
        raise AssertionError("blocked target must not be fetched")

    monkeypatch.setattr("requests.sessions.Session.get", boom)
    port = serve()
    path = f"/media/stream/x.mp4?url={quote(remote, safe='')}"
    status, _, _ = _request(port, "GET", path)
    assert status == 401
    status, _, raw = _request(port, "GET", path + f"&token={TOKEN}")
    assert status == 400, raw
    status, _, _ = _request(port, "HEAD", path)
    assert status == 401


def test_unconfigured_local_upstream_is_not_fetched(serve, upstream, monkeypatch):
    from medeia_api import media_stream

    monkeypatch.setattr(media_stream, "_hydrus_configs", lambda: [])
    port = serve()
    remote = f"http://127.0.0.1:{upstream}/get_files/file?hash={'c' * 64}"
    status, _, _ = _request(
        port, "GET", f"/media/stream/x.mp4?url={quote(remote, safe='')}&instance=rpi&token={TOKEN}"
    )
    assert status == 400
    assert _Upstream.seen == []

    monkeypatch.setattr(
        media_stream, "_hydrus_configs",
        lambda: [("rpi", {"URL": f"http://127.0.0.1:{upstream}", "API": "hk"})],
    )
    assert media_stream._hydrus_headers(f"https://example.com/get_files/file?hash=abc", "rpi", "abc") == {}
    with pytest.raises(media_stream.ProxyTargetError):
        media_stream._check_proxy_target(f"http://127.0.0.1:{upstream}/other.mp4")


class _FakeResponse:
    def __init__(self, status=200, headers=None, data=b"video"):
        self.status_code = status
        self.headers = headers or {"Content-Type": "video/mp4"}
        self.data = data
        self.raw = None

    def iter_content(self, chunk_size):
        yield self.data

    def close(self):
        pass


def test_public_stream_and_redirects_are_checked(serve, monkeypatch):
    import socket
    from medeia_api import media_stream

    monkeypatch.setattr(media_stream, "_hydrus_configs", lambda: [])
    original = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        addresses = {
            "public.example": "93.184.216.34",
            "cdn.example": "93.184.216.35",
            "internal.example": "127.0.0.1",
        }
        if host in addresses:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addresses[host], port))]
        return original(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    calls = []
    redirect = {"location": "https://cdn.example/signed?id=1"}

    def fetch(self, url, **kwargs):
        calls.append((url, kwargs))
        assert kwargs["allow_redirects"] is False
        if url == "https://public.example/video.mp4":
            return _FakeResponse(302, {"Location": redirect["location"]})
        return _FakeResponse()

    monkeypatch.setattr("requests.sessions.Session.get", fetch)
    port = serve()

    def stream(remote):
        return _request(
            port, "GET",
            f"/media/stream/x.mp4?url={quote(remote, safe='')}&instance=rpi&token={TOKEN}",
        )

    status, _, body = stream("https://public.example/video.mp4")
    assert status == 200 and body == b"video"
    assert [call[0] for call in calls] == [
        "https://public.example/video.mp4", "https://cdn.example/signed?id=1"
    ]
    assert all("Hydrus-Client-API-Access-Key" not in call[1]["headers"] for call in calls)

    for location in ("http://127.0.0.1:9999/video.mp4", "http://internal.example/video.mp4", "file:///tmp/a.mp4"):
        calls.clear()
        redirect["location"] = location
        status, _, raw = stream("https://public.example/video.mp4")
        assert status == 400, raw
        assert len(calls) == 1

    calls.clear()
    status, _, _ = stream("http://internal.example/video.mp4")
    assert status == 400 and calls == []
