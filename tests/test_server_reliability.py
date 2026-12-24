from __future__ import annotations

import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

import pytest

from medeia_api import server as api_server


@pytest.fixture()
def live_api_server(monkeypatch):
    """Start an ephemeral ThreadingHTTPServer using Handler on 127.0.0.1:0."""
    monkeypatch.setattr(
        api_server,
        "read_settings",
        lambda config=None: {
            "host": "127.0.0.1",
            "port": 0,
            "token": "",
            "url": "",
            "gui_dir": "",
        },
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), api_server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2.0)


def _post_raw(port: int, path: str, body: bytes, *, headers: Dict[str, str] | None = None) -> tuple[int, Dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    try:
        conn.request("POST", path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    finally:
        conn.close()
    parsed = json.loads(raw.decode("utf-8") or "{}")
    return status, parsed


@pytest.mark.parametrize("payload", [b"[]", b'"x"', b"5", b"null", b"true"])
@pytest.mark.parametrize("endpoint", ["/run", "/select", "/history", "/probe"])
def test_non_object_json_body_returns_400(live_api_server, payload, endpoint):
    status, data = _post_raw(live_api_server, endpoint, payload)
    assert status == 400
    assert data["ok"] is False
    assert "JSON object" in data["error"]


def test_oversized_content_length_returns_413(live_api_server, monkeypatch):
    monkeypatch.setattr(api_server, "_MAX_JSON_BODY_BYTES", 64)
    big_body = json.dumps({"command": "x" * 100}).encode("utf-8")
    status, data = _post_raw(live_api_server, "/run", big_body)
    assert status == 413
    assert data["ok"] is False
    assert "too large" in data["error"].lower()


def test_invalid_content_length_returns_400(live_api_server):
    conn = http.client.HTTPConnection("127.0.0.1", live_api_server, timeout=5.0)
    try:
        conn.putrequest("POST", "/run")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", "-5")
        conn.endheaders()
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
    finally:
        conn.close()
    data = json.loads(raw.decode("utf-8") or "{}")
    assert status == 400
    assert data["ok"] is False


def test_selected_row_contexts_waits_for_job_run_lock():
    entered = threading.Event()
    finished = threading.Event()
    result_holder: list[Any] = []

    def _worker():
        entered.set()
        result_holder.append(api_server._selected_row_contexts([]))
        finished.set()

    with api_server._JOB_RUN_LOCK:
        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        assert entered.wait(timeout=1.0)
        # Worker must still be blocked on _JOB_RUN_LOCK while we hold it.
        assert not finished.wait(timeout=0.15)

    assert finished.wait(timeout=2.0)
    t.join(timeout=1.0)
    assert result_holder == [[]]


def test_probe_acquires_job_run_lock(live_api_server, monkeypatch):
    probe_started = threading.Event()
    monkeypatch.setattr(
        api_server,
        "probe",
        lambda url: (probe_started.set(), {"ok": True, "url": url, "result_table_ready": False})[1],
    )
    resp_holder: list[tuple[int, Dict[str, Any]]] = []

    def _req():
        resp_holder.append(
            _post_raw(live_api_server, "/probe", json.dumps({"url": "https://example.com"}).encode("utf-8"))
        )

    with api_server._JOB_RUN_LOCK:
        t = threading.Thread(target=_req, daemon=True)
        t.start()
        assert not probe_started.wait(timeout=0.2)

    assert probe_started.wait(timeout=2.0)
    t.join(timeout=2.0)
    assert resp_holder and resp_holder[0][0] == 200
    assert resp_holder[0][1]["ok"] is True


def test_jobs_load_acquires_job_run_lock(live_api_server, tmp_path, monkeypatch):
    held = tmp_path / "sample.mp4"
    held.write_bytes(b"data")
    monkeypatch.setattr(api_server, "_job_held_files", lambda _job: [held])
    job_id = "test-job-load-lock"
    with api_server._JOBS_LOCK:
        api_server._JOBS[job_id] = {
            "job_id": job_id,
            "number": 99,
            "status": "completed",
            "held_files": [str(held)],
        }
    resp_holder: list[tuple[int, Dict[str, Any]]] = []
    done = threading.Event()

    def _req():
        try:
            resp_holder.append(
                _post_raw(live_api_server, "/jobs/load", json.dumps({"job_id": job_id}).encode("utf-8"))
            )
        finally:
            done.set()

    try:
        with api_server._JOB_RUN_LOCK:
            t = threading.Thread(target=_req, daemon=True)
            t.start()
            assert not done.wait(timeout=0.2)

        assert done.wait(timeout=2.0)
        t.join(timeout=2.0)
        assert resp_holder and resp_holder[0][0] == 200
        assert resp_holder[0][1]["ok"] is True
    finally:
        with api_server._JOBS_LOCK:
            api_server._JOBS.pop(job_id, None)


def test_bootstrap_gui_lookup_includes_lowercase_repo_name():
    bootstrap_path = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap.py"
    text = bootstrap_path.read_text(encoding="utf-8")
    assert '"medeia-macina-gui"' in text
    assert '"medeia-macina-api"' in text
