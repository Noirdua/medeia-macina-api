import http.client
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

import pytest

from medeia_api import gui_redirect
from medeia_api import server as api_server

HASH = "d" * 64
LINK = "/?" + urlencode({"details": HASH, "instance": "rpi"})


@pytest.fixture()
def api(monkeypatch):
    gui_redirect.clear_seen()
    settings = {"host": "127.0.0.1", "port": 8765, "token": "secret", "allowed_origins": [], "allowed_hosts": []}
    monkeypatch.setattr(api_server.Handler, "settings", settings)
    server = ThreadingHTTPServer(("127.0.0.1", 0), api_server.Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def get(path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        body = response.read().decode("utf-8", "replace")
        result = response.status, dict(response.getheaders()), body
        conn.close()
        return result

    try:
        yield settings, get, server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        gui_redirect.clear_seen()


def test_configured_gui_redirects_details(api):
    settings, get, _ = api
    settings["gui_url"] = "http://localhost:5174/medeia/"
    status, headers, _ = get(LINK + "&token=secret")
    assert status == 302
    assert headers["Location"] == "http://localhost:5174/medeia/?details=" + HASH + "&instance=rpi"


def test_unknown_gui_shows_link_instead_of_install_page(api):
    _, get, _ = api
    status, headers, body = get(LINK)
    assert status == 404
    assert "Open file details" in body
    assert "http://127.0.0.1:5174/?details=" + HASH in body
    assert "Quick API install" not in body
    status, _, body = get("/")
    assert status == 200
    assert "Quick API install" in body


def test_api_learns_gui_from_reader_and_browser_requests(api):
    _, get, _ = api
    # The fake reader request is enough to record the GUI even without the plugin.
    get("/reader.html?" + urlencode({"gui": "http://localhost:5174/medeia/"}))
    status, headers, _ = get(LINK)
    assert status == 302
    assert headers["Location"] == "http://localhost:5174/medeia/?details=" + HASH + "&instance=rpi"

    get("/status", {"Origin": "http://localhost:5174"})
    assert get(LINK)[1]["Location"].startswith("http://localhost:5174/medeia/")

    gui_redirect.clear_seen()
    get("/status", {"Origin": "http://localhost:6000"})
    assert get(LINK)[1]["Location"] == "http://localhost:6000/?details=" + HASH + "&instance=rpi"


def test_untrusted_gui_is_not_an_open_redirect(api):
    _, get, _ = api
    for bad in ["https://evil.example/", "javascript:alert(1)", "http://user:pass@localhost:5174/"]:
        get("/reader.html?" + urlencode({"gui": bad}))
        get("/status", {"Origin": bad})
        status, headers, body = get(LINK + "&" + urlencode({"gui": bad}))
        assert status == 404
        assert "Location" not in headers
        assert "evil.example" not in body


def test_remote_hosts_use_matching_gui(api):
    settings, get, _ = api
    settings.update(host="0.0.0.0", allowed_origins=["http://localhost:5174", "http://192.168.1.20:5174"])
    # Allowed origins are selected for the host used by the device.
    status, body = gui_redirect.details_response(
        LINK[2:], settings, "192.168.1.20:8765"
    )
    assert status == 302
    assert body == "http://192.168.1.20:5174/?details=" + HASH + "&instance=rpi"

    settings["allowed_origins"] = []
    settings["gui_url"] = "http://localhost:5174"
    status, body = gui_redirect.details_response(LINK[2:], settings, "desktop.tail1234.ts.net:8765")
    assert status == 302
    assert body == "http://desktop.tail1234.ts.net:5174/?details=" + HASH + "&instance=rpi"

    settings["gui_url"] = ""
    settings["host"] = "0.0.0.0"
    get("/status", {"Origin": "http://100.115.180.25:5174"})
    status, body = gui_redirect.details_response(LINK[2:], settings, "100.115.180.25:8765")
    assert status == 302
    assert body.startswith("http://100.115.180.25:5174/")


def test_same_origin_gui_does_not_loop(api):
    settings, get, port = api
    settings["gui_url"] = f"http://127.0.0.1:{port}/"
    status, headers, body = get(LINK)
    assert status == 404
    assert "Location" not in headers
    settings["gui_url"] = f"http://127.0.0.1:{port}/gui/"
    status, headers, _ = get(LINK)
    assert status == 302
    assert headers["Location"].startswith(f"http://127.0.0.1:{port}/gui/?details=")


def test_invalid_details_are_not_redirected(api):
    settings, get, _ = api
    settings["gui_url"] = "http://localhost:5174"
    status, headers, body = get("/?details=%3Cscript%3E")
    assert status == 400
    assert "Location" not in headers
    assert "<script>" not in body


def test_gui_configuration(monkeypatch):
    monkeypatch.delenv("MEDEIA_GUI_URL", raising=False)
    config = {"plugin": {"api": {"gui_origin": "http://localhost:5174"}}}
    assert api_server.read_settings(config)["gui_url"] == "http://localhost:5174"
    config["plugin"]["api"]["gui_url"] = "http://localhost:5174/app/"
    assert api_server.read_settings(config)["gui_url"] == "http://localhost:5174/app/"
    monkeypatch.setenv("MEDEIA_GUI_URL", "http://192.168.1.2:5174")
    assert api_server.read_settings(config)["gui_url"] == "http://192.168.1.2:5174"
