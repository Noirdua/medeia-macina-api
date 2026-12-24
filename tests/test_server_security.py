from __future__ import annotations

import http.client
import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from medeia_api import API_CONFIG_SCHEMA
from medeia_api import server as api_server


def _start_server(settings: Dict[str, Any]) -> Tuple[ThreadingHTTPServer, threading.Thread, int]:
    class TestHandler(api_server.Handler):
        pass

    TestHandler.settings = dict(settings)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return httpd, thread, port


def _request(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: Dict[str, str] | None = None,
) -> Tuple[int, Dict[str, str], Dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    req_headers: Dict[str, str] = {}
    if body is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    try:
        conn.putrequest(method, path, skip_host=("Host" in req_headers or "host" in req_headers))
        for k, v in req_headers.items():
            conn.putheader(k, v)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        status = resp.status
    finally:
        conn.close()
    parsed: Dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = {}
    return status, resp_headers, parsed


# ---------------------------------------------------------------------------
# Default bind host
# ---------------------------------------------------------------------------


def test_default_bind_host_is_loopback(monkeypatch) -> None:
    monkeypatch.delenv("MEDEIA_API_HOST", raising=False)
    monkeypatch.delenv("MEDEIA_API_TOKEN", raising=False)
    host_schema = next(item for item in API_CONFIG_SCHEMA if item["key"] == "host")
    assert host_schema["default"] == "127.0.0.1"
    settings = api_server.read_settings({})
    assert settings["host"] == "127.0.0.1"


def test_explicit_bind_host_override_still_works(monkeypatch) -> None:
    monkeypatch.setenv("MEDEIA_API_HOST", "0.0.0.0")
    assert api_server.read_settings({})["host"] == "0.0.0.0"
    assert api_server.read_settings({"plugin": {"api": {"host": "192.168.1.25"}}})["host"] == "192.168.1.25"


# ---------------------------------------------------------------------------
# Bootstrap token generation & default host
# ---------------------------------------------------------------------------


def _run_bootstrap_api_config(root: Path) -> Dict[str, Any]:
    """Execute the _enable_api_plugin_config logic from scripts/bootstrap.py against a temp root."""
    src = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap.py"
    text = src.read_text(encoding="utf-8")
    start = text.index("    def _enable_api_plugin_config(root: Path) -> bool:")
    end = text.index("    installed_cli_dir:", start)
    func_src = "\n".join(line[4:] if line.startswith("    ") else line for line in text[start:end].splitlines())
    ns: Dict[str, Any] = {"Path": Path, "sys": __import__("sys")}
    exec(func_src, ns)
    ok = ns["_enable_api_plugin_config"](root)
    assert ok is True
    with sqlite3.connect(str(root / "medios.db")) as conn:
        row = conn.execute(
            "SELECT document FROM config_plugin WHERE plugin='api' AND instance='default'"
        ).fetchone()
    assert row is not None
    return json.loads(row[0])


def test_bootstrap_generates_strong_token_and_loopback_host(tmp_path: Path) -> None:
    doc = _run_bootstrap_api_config(tmp_path)
    assert doc["host"] == "127.0.0.1"
    assert doc["port"] == 8765
    assert isinstance(doc["token"], str) and len(doc["token"]) >= 32

    # Re-running preserves the existing non-empty token.
    doc_rerun = _run_bootstrap_api_config(tmp_path)
    assert doc_rerun["token"] == doc["token"]


def test_bootstrap_replaces_empty_token_with_generated_token(tmp_path: Path) -> None:
    db_path = tmp_path / "medios.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "CREATE TABLE config_plugin ("
            "plugin TEXT NOT NULL, instance TEXT NOT NULL, document TEXT NOT NULL, "
            "PRIMARY KEY (plugin, instance))"
        )
        conn.execute(
            "INSERT INTO config_plugin (plugin, instance, document) VALUES ('api','default',?)",
            (json.dumps({"host": "0.0.0.0", "port": 8765, "token": ""}),),
        )
        conn.commit()
    doc = _run_bootstrap_api_config(tmp_path)
    assert doc["host"] == "0.0.0.0"  # explicit existing host preserved
    assert isinstance(doc["token"], str) and len(doc["token"]) >= 32


# ---------------------------------------------------------------------------
# Token authentication & query-token scoping
# ---------------------------------------------------------------------------


def test_token_auth_and_query_token_scoping(monkeypatch) -> None:
    secret = "s3cr3t-test-token-value-123456"
    httpd, thread, port = _start_server({"host": "127.0.0.1", "port": 0, "token": secret})
    try:
        # Missing token -> 401
        status, _, _ = _request(port, "GET", "/status")
        assert status == 401

        # Wrong token -> 401
        status, _, _ = _request(port, "GET", "/status", headers={"X-Medeia-Token": "wrong"})
        assert status == 401

        # Valid X-Medeia-Token -> 200
        status, _, data = _request(port, "GET", "/status", headers={"X-Medeia-Token": secret})
        assert status == 200 and data["ok"] is True and data["auth"] is True

        # /token endpoint itself requires valid auth
        status, _, _ = _request(port, "POST", "/token", body=b'{"token":"hijack"}')
        assert status == 401

        # Query ?token= is rejected on normal API GET/POST endpoints
        status, _, _ = _request(port, "GET", f"/status?token={secret}")
        assert status == 401
        status, _, _ = _request(port, "POST", f"/token?token={secret}", body=b'{"token":"hijack"}')
        assert status == 401
        status, _, _ = _request(port, "POST", f"/run?token={secret}", body=b'{"command":"help"}')
        assert status == 401

        # Query ?token= is still accepted on /file and /reader/file (returns 404/400, NOT 401)
        monkeypatch.setattr(api_server, "resolve_view_file", lambda _p: None)
        status, _, _ = _request(port, "GET", f"/file?path=missing.png&token={secret}")
        assert status == 404
        status, _, _ = _request(port, "GET", "/file?path=missing.png&token=wrong")
        assert status == 401
        status, _, _ = _request(port, "GET", f"/reader/file?token={secret}")
        assert status in {400, 404}
        status, _, _ = _request(port, "GET", "/reader/file?token=wrong")
        assert status == 401
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# CORS allowlist
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:5173",
        "http://127.0.0.1:4173",
        "http://[::1]:5173",
        "https://localhost:8443",
    ],
)
def test_cors_allows_loopback_origins(origin: str) -> None:
    httpd, thread, port = _start_server({"host": "127.0.0.1", "port": 0, "token": ""})
    try:
        status, headers, _ = _request(port, "GET", "/status", headers={"Origin": origin})
        assert status == 200
        assert headers.get("access-control-allow-origin") == origin
        assert "origin" in headers.get("vary", "").lower()

        status, headers, _ = _request(port, "OPTIONS", "/run", headers={"Origin": origin})
        assert status == 204
        assert headers.get("access-control-allow-origin") == origin
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


def test_cors_blocks_untrusted_origin() -> None:
    httpd, thread, port = _start_server({"host": "127.0.0.1", "port": 0, "token": ""})
    try:
        status, headers, _ = _request(port, "GET", "/status", headers={"Origin": "https://evil.example"})
        assert status == 200
        assert "access-control-allow-origin" not in headers
        assert "origin" in headers.get("vary", "").lower()

        status, headers, _ = _request(port, "OPTIONS", "/run", headers={"Origin": "https://evil.example"})
        assert status == 403
        assert "access-control-allow-origin" not in headers
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


def test_cors_allows_configured_origin() -> None:
    httpd, thread, port = _start_server(
        {
            "host": "127.0.0.1",
            "port": 0,
            "token": "",
            "allowed_origins": ["http://192.168.1.50:4173"],
        }
    )
    try:
        status, headers, _ = _request(port, "GET", "/status", headers={"Origin": "http://192.168.1.50:4173"})
        assert status == 200
        assert headers.get("access-control-allow-origin") == "http://192.168.1.50:4173"

        status, headers, _ = _request(port, "GET", "/status", headers={"Origin": "http://192.168.1.50:9999"})
        assert status == 200
        assert "access-control-allow-origin" not in headers
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# Host header anti-DNS-rebinding validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method,path", [("GET", "/status"), ("POST", "/run"), ("OPTIONS", "/run")])
def test_host_header_rejects_dns_rebinding(method: str, path: str) -> None:
    httpd, thread, port = _start_server({"host": "127.0.0.1", "port": 0, "token": ""})
    try:
        status, _, data = _request(
            port,
            method,
            path,
            body=b"{}" if method == "POST" else None,
            headers={"Host": f"evil.example:{port}"},
        )
        assert status == 403
        assert data.get("ok") is False
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


@pytest.mark.parametrize("host_header", ["localhost:8765", "127.0.0.1:8765", "[::1]:8765"])
def test_host_header_allows_loopback(host_header: str) -> None:
    httpd, thread, port = _start_server({"host": "127.0.0.1", "port": 0, "token": ""})
    try:
        status, _, data = _request(port, "GET", "/status", headers={"Host": host_header})
        assert status == 200 and data["ok"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


def test_host_header_wildcard_allows_lan_ip_but_rejects_arbitrary_domain() -> None:
    httpd, thread, port = _start_server({"host": "0.0.0.0", "port": 0, "token": ""})
    try:
        status, _, data = _request(port, "GET", "/status", headers={"Host": f"192.168.1.50:{port}"})
        assert status == 200 and data["ok"] is True

        status, _, _ = _request(port, "GET", "/status", headers={"Host": f"evil.example:{port}"})
        assert status == 403
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


def test_host_header_allows_explicit_allowed_hosts() -> None:
    httpd, thread, port = _start_server(
        {"host": "127.0.0.1", "port": 0, "token": "", "allowed_hosts": ["medeia.lan"]}
    )
    try:
        status, _, data = _request(port, "GET", "/status", headers={"Host": f"medeia.lan:{port}"})
        assert status == 200 and data["ok"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)
