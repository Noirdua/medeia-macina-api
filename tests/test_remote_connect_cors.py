from __future__ import annotations

import copy
import http.client
import json
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

from medeia_api import server as api_server

TOKEN = "remote-test-token"


@pytest.fixture
def serve():
    servers = []

    def start(**overrides):
        class TestHandler(api_server.Handler):
            pass

        settings = {"host": "0.0.0.0", "port": 0, "token": TOKEN}
        settings.update(overrides)
        TestHandler.settings = settings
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


def request(port, method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}
    finally:
        conn.close()


@pytest.mark.parametrize(
    "origin,host",
    [
        ("http://100.115.180.25:5173", "100.115.180.25:8765"),
        ("http://100.115.180.25:5174", "100.64.0.10:8765"),
        ("http://192.168.1.50:8000", "192.168.1.50:8765"),
        ("http://10.0.0.8:5174", "10.0.0.8:8765"),
        ("http://172.16.4.2:5174", "172.16.4.2:8765"),
        ("http://[fd7a:115c:a1e0::1]:5174", "[fd7a:115c:a1e0::1]:8765"),
        ("https://desktop.tail1234.ts.net", "127.0.0.1:8765"),
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_private_origin_preflight_needs_no_token(serve, origin, host, method):
    port = serve()
    status, headers = request(port, "OPTIONS", "/status", {
        "Origin": origin,
        "Host": host,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": "content-type,x-medeia-token",
        "Access-Control-Request-Private-Network": "true",
    })
    assert status == 204
    assert headers["access-control-allow-origin"] == origin
    allowed = {h.strip().lower() for h in headers["access-control-allow-headers"].split(",")}
    assert {"content-type", "x-medeia-token"} <= allowed
    assert method in headers["access-control-allow-methods"]
    assert headers["access-control-max-age"] == "600"
    assert headers["access-control-allow-private-network"] == "true"
    assert "access-control-allow-credentials" not in headers
    assert "origin" in headers["vary"].lower()


@pytest.mark.parametrize("token_header", [None, "wrong", "tökén"])
@pytest.mark.parametrize("method,path", [
    ("GET", "/status"),
    ("GET", "/catalog"),
    ("POST", "/run"),
    ("POST", "/token"),
])
def test_remote_requests_still_require_token_and_401_has_cors(serve, method, path, token_header):
    port = serve()
    origin = "http://100.115.180.25:5174"
    headers = {"Origin": origin, "Host": "100.115.180.25:8765"}
    if token_header is not None:
        headers["X-Medeia-Token"] = token_header
    body = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        body = json.dumps({"command": "help", "token": "other"})
    status, response = request(port, method, path, headers, body)
    assert status == 401
    assert response["access-control-allow-origin"] == origin


def test_valid_token_and_error_responses_have_cors(serve, monkeypatch):
    port = serve()
    origin = "http://192.168.1.50:8000"
    headers = {"Origin": origin, "Host": "192.168.1.50:8765", "X-Medeia-Token": TOKEN}
    monkeypatch.setattr(api_server, "_dependency_versions", lambda: {})
    status, response = request(port, "GET", "/status", headers)
    assert status == 200
    assert response["access-control-allow-origin"] == origin

    status, response = request(port, "GET", "/does-not-exist", headers)
    assert status == 404
    assert response["access-control-allow-origin"] == origin

    def fail():
        raise RuntimeError("catalog failed")

    monkeypatch.setattr(api_server, "catalog", fail)
    status, response = request(port, "GET", "/catalog", headers)
    assert status == 500
    assert response["access-control-allow-origin"] == origin

    status, response = request(port, "PUT", "/status", headers)
    assert status == 501
    assert response["access-control-allow-origin"] == origin


@pytest.mark.parametrize("origin", [
    "https://evil.example",
    "null",
    "file://",
    "http://8.8.8.8:5174",
    "http://100.115.180.25.evil.example",
    "http://ts.net.evil.example",
    "http://user@192.168.1.50:5174",
])
def test_untrusted_remote_origins_remain_blocked(serve, origin):
    port = serve()
    status, headers = request(port, "OPTIONS", "/status", {
        "Origin": origin,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Private-Network": "true",
    })
    assert status == 403
    assert "access-control-allow-origin" not in headers
    assert "access-control-allow-private-network" not in headers


@pytest.mark.parametrize("settings", [
    {"host": "127.0.0.1", "token": TOKEN},
    {"host": "0.0.0.0", "token": ""},
])
def test_private_origins_not_automatically_allowed_when_local_or_unauthenticated(serve, settings):
    port = serve(**settings)
    status, headers = request(port, "OPTIONS", "/status", {"Origin": "http://192.168.1.50:5174"})
    assert status == 403
    assert "access-control-allow-origin" not in headers


def test_own_tailscale_and_local_hostnames(serve, monkeypatch):
    monkeypatch.setattr(api_server.socket, "gethostname", lambda: "DESKTOP")
    port = serve()
    origin = "http://desktop.tail1234.ts.net:5174"
    for host in ["desktop:8765", "desktop.local:8765", "desktop.tail1234.ts.net:8765"]:
        status, headers = request(port, "OPTIONS", "/status", {"Origin": origin, "Host": host})
        assert status == 204
        assert headers["access-control-allow-origin"] == origin
    status, _ = request(port, "OPTIONS", "/status", {"Origin": origin, "Host": "evil.example:8765"})
    assert status == 403


@pytest.fixture
def cli_config(monkeypatch):
    from SYS import config
    import importlib

    cli = importlib.import_module("medeia_api.__main__")
    state = {"doc": {"plugin": {"api": {"host": "127.0.0.1", "port": 8765, "token": TOKEN}}}, "running": False}
    monkeypatch.setattr(config, "load_config", lambda *a, **k: copy.deepcopy(state["doc"]))

    def save(doc):
        state["doc"] = copy.deepcopy(doc)
        return 1

    monkeypatch.setattr(config, "save_config", save)
    monkeypatch.setattr(api_server, "read_settings", lambda cfg=None: dict(state["doc"]["plugin"]["api"]))
    monkeypatch.setattr(cli, "read_settings", lambda: dict(state["doc"]["plugin"]["api"]))
    import medeia_api.server
    # _save_bind_host reads settings through the module's imported name.
    monkeypatch.setattr(cli, "running_status", lambda: {"ok": True} if state["running"] else None)
    started = []
    monkeypatch.setattr(cli, "start_background", lambda: started.append(True) or 0)
    return cli, state, started


def run_cli(cli, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["run_api.py", *args])
    return cli.main()


def test_cli_host_option_persists(cli_config, monkeypatch):
    cli, state, started = cli_config
    assert run_cli(cli, monkeypatch, "--start", "--host", "0.0.0.0") == 0
    assert state["doc"]["plugin"]["api"] == {"host": "0.0.0.0", "port": 8765, "token": TOKEN}
    assert started == [True]
    assert run_cli(cli, monkeypatch, "--host=127.0.0.1", "--start") == 0
    assert state["doc"]["plugin"]["api"]["host"] == "127.0.0.1"


def test_cli_host_option_rejects_unsafe_or_invalid_changes(cli_config, monkeypatch):
    cli, state, started = cli_config
    for args in [
        ("--start", "--host"),
        ("--start", "--host", "http://0.0.0.0"),
        ("--stop", "--host", "0.0.0.0"),
    ]:
        assert run_cli(cli, monkeypatch, *args) != 0

    state["running"] = True
    assert run_cli(cli, monkeypatch, "--start", "--host", "0.0.0.0") != 0
    state["running"] = False
    state["doc"]["plugin"]["api"]["token"] = ""
    assert run_cli(cli, monkeypatch, "--start", "--host", "0.0.0.0") != 0
    assert state["doc"]["plugin"]["api"]["host"] == "127.0.0.1"
    assert started == []
