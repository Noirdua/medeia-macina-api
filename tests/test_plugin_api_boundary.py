from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

import pytest

from PluginCore import api as plugin_api
from PluginCore.base import Plugin
from PluginCore.registry import PluginRegistry, get_plugin, register_plugin, unregister_plugin
from PluginCore.validate import validate_entry
from SYS.config import default_store_plugin
from SYS.pipeline_state import new_pipeline_state
from medeia_api import server as api_server


def test_plugin_api_exports_and_version_helpers():
    assert plugin_api.PLUGIN_API_VERSION == 1
    assert 1 in plugin_api.SUPPORTED_PLUGIN_API_VERSIONS
    assert plugin_api.is_supported_plugin_api_version(1) is True
    assert plugin_api.is_supported_plugin_api_version(2) is False
    assert plugin_api.is_supported_plugin_api_version(0) is False
    assert plugin_api.is_supported_plugin_api_version(True) is False
    assert plugin_api.is_supported_plugin_api_version("1") is False
    assert plugin_api.is_supported_plugin_api_version(None) is False

    for name in (
        "Plugin",
        "SearchResult",
        "BackendBase",
        "StorageBackend",
        "get_plugin",
        "list_plugins",
        "get_backend",
        "default_store_plugin",
        "logger",
        "config",
        "utils",
        "http",
        "metadata",
        "models",
        "rich_display",
        "PipelineContext",
        "pipeline_context",
    ):
        assert hasattr(plugin_api, name), f'Missing export: {name}'


def test_pipeline_context_facade_roundtrip():
    with new_pipeline_state():
        plugin_api.pipeline_context.store_value("k1", {"v": 42})
        assert plugin_api.pipeline_context.get_value("k1") == {"v": 42}
        assert plugin_api.pipeline_context.load_value("k1") == {"v": 42}
        assert plugin_api.pipeline_context.get_value("missing", "fallback") == "fallback"

        plugin_api.pipeline_context.set_search_query("cat")
        assert plugin_api.pipeline_context.get_search_query() == "cat"

        plugin_api.pipeline_context.set_result_message("done")
        assert plugin_api.pipeline_context.get_result_message() == "done"

        plugin_api.pipeline_context.set_pending_pipeline_tail([['file', '-add']], 'search')
        assert plugin_api.pipeline_context.get_pending_pipeline_tail() == [['file', '-add']]
        plugin_api.pipeline_context.clear_pending_pipeline_tail()
        assert not plugin_api.pipeline_context.get_pending_pipeline_tail()

        plugin_api.pipeline_context.set_background_job(True)
        assert plugin_api.pipeline_context.is_background_job() is True


def test_registry_accepts_v1_and_rejects_unsupported_api_version():
    reg = PluginRegistry("plugins")

    class GoodPlugin(Plugin):
        PLUGIN_NAME = "good_v1"
        PLUGIN_API_VERSION = 1

    class FuturePlugin(Plugin):
        PLUGIN_NAME = "future_v99"
        PLUGIN_API_VERSION = 99

    class BadTypePlugin(Plugin):
        PLUGIN_NAME = "bad_bool"
        PLUGIN_API_VERSION = True  # type: ignore[assignment]

    info = reg.register(GoodPlugin)
    assert info.canonical_name == "good_v1"

    with pytest.raises(ValueError, match="Unsupported PLUGIN_API_VERSION"):
        reg.register(FuturePlugin)

    with pytest.raises(ValueError, match="Unsupported PLUGIN_API_VERSION"):
        reg.register(BadTypePlugin)


def test_validate_entry_checks_api_version_and_optional_dependency(tmp_path: Path):
    bad_dir = tmp_path / 'bad_ver'
    bad_dir.mkdir()
    (bad_dir / '__init__.py').write_text(
        "from PluginCore.base import Plugin\n"
        "class BadVer(Plugin):\n"
        "    PLUGIN_NAME = 'bad_ver'\n"
        "    PLUGIN_API_VERSION = 2\n"
        "    def validate(self): return True\n",
        encoding="utf-8",
    )
    report = validate_entry('bad_ver', bad_dir)
    assert not report.ok
    assert any(i.code == 'api_version' and i.level == 'error' for i in report.issues)

    opt_dir = tmp_path / 'opt_dep'
    opt_dir.mkdir()
    (opt_dir / '__init__.py').write_text(
        "import definitely_not_installed_pkg_xyz\n"
        "from PluginCore.base import Plugin\n"
        "class OptDep(Plugin):\n"
        "    PLUGIN_NAME = 'opt_dep'\n"
        "    PLUGIN_REQUIRES = ('definitely-not-installed-pkg-xyz',)\n",
        encoding="utf-8",
    )
    opt_report = validate_entry('opt_dep', opt_dir)
    assert opt_report.ok
    assert any(i.code == 'optional_dependency' and i.level == 'warning' for i in opt_report.issues)


def test_default_store_plugin_resolution(monkeypatch):
    monkeypatch.delenv("MEDEIA_DEFAULT_STORE", raising=False)
    assert default_store_plugin({}) == "hydrusnetwork"
    assert default_store_plugin({"default_store": "local"}) == "local"
    assert default_store_plugin({"general": {"default_store": "Matrix"}, "default_store": "local"}) == "matrix"
    monkeypatch.setenv("MEDEIA_DEFAULT_STORE", "ftp")
    assert default_store_plugin({"general": {"default_store": "local"}}) == "ftp"


def _start_test_server(token: str = 'secret-token'):
    class _Handler(api_server.Handler):
        settings = {'host': '127.0.0.1', 'port': 0, 'token': token}
        def log_message(self, format: str, *args: Any) -> None:
            return

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f'http://127.0.0.1:{port}'


def _http_json(url: str, *, method: str = 'GET', token: str | None = None, body: Any = None):
    headers: Dict[str, str] = {}
    if token is not None:
        headers['X-Medeia-Token'] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode('utf-8'))


def test_plugin_http_routes_dispatch_and_auth():
    class DemoRoutePlugin(Plugin):
        PLUGIN_NAME = "demo_http_route"
        PLUGIN_API_VERSION = 1
        HTTP_ROUTES = {
            "GET /ping": "http_ping",
            "POST /echo": "http_echo",
        }

        def validate(self) -> bool:
            return True

        def http_ping(self, request: Dict[str, Any]):
            return {"ok": True, "pong": True, "q": request["query"].get("a", [])}

        def http_echo(self, request: Dict[str, Any]):
            return 201, {"ok": True, "echo": request["body"]}

    register_plugin(DemoRoutePlugin, replace=True)
    httpd, base_url = _start_test_server(token='route-secret')
    try:
        # Auth enforced on GET and POST
        st, payload = _http_json(f'{base_url}/plugin/demo_http_route/ping')
        assert st == 401
        st, payload = _http_json(f'{base_url}/plugin/demo_http_route/echo', method='POST', body={'x': 1})
        assert st == 401

        # Authorized GET
        st, payload = _http_json(f'{base_url}/plugin/demo_http_route/ping?a=1', token='route-secret')
        assert st == 200
        assert payload == {'ok': True, 'pong': True, 'q': ['1']}

        # Authorized POST
        st, payload = _http_json(
            f'{base_url}/plugin/demo_http_route/echo',
            method='POST',
            token='route-secret',
            body={'hello': 'world'},
        )
        assert st == 201
        assert payload == {'ok': True, 'echo': {'hello': 'world'}}

        # Non-object JSON body rejected with 400
        st, payload = _http_json(
            f'{base_url}/plugin/demo_http_route/echo',
            method='POST',
            token='route-secret',
            body=[1, 2, 3],
        )
        assert st == 400

        # Unknown route on known plugin -> 404
        st, payload = _http_json(f'{base_url}/plugin/demo_http_route/nope', token='route-secret')
        assert st == 404

        # Unknown plugin -> 404
        st, payload = _http_json(f'{base_url}/plugin/no_such_plugin_xyz/ping', token='route-secret')
        assert st == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
        unregister_plugin('demo_http_route')
def test_catalog_exposes_default_store_and_plugin_http_routes(monkeypatch):
    from PluginCore.api import Plugin
    from PluginCore.registry import register_plugin, unregister_plugin
    from medeia_api.server import catalog

    class CatalogRoutePlugin(Plugin):
        PLUGIN_NAME = "demo_catalog_routes"
        PLUGIN_API_VERSION = 1
        HTTP_ROUTES = {
            "POST note": "handle_note",
            "GET /config": "handle_config",
        }

        def validate(self) -> bool:
            return True

        def handle_note(self, request):
            return {"ok": True}

        def handle_config(self, request):
            return {"ok": True}

    register_plugin(CatalogRoutePlugin, replace=True)
    monkeypatch.setenv("MEDEIA_DEFAULT_STORE", "customstore")
    try:
        payload = catalog(config={})
        assert payload["ok"] is True
        assert payload["default_store"] == "customstore"
        entry = next(p for p in payload["plugins"] if p["name"] == "demo_catalog_routes")
        assert entry["http_routes"] == [
            {"method": "GET", "subpath": "/config", "path": "/plugin/demo_catalog_routes/config"},
            {"method": "POST", "subpath": "/note", "path": "/plugin/demo_catalog_routes/note"},
        ]
    finally:
        unregister_plugin("demo_catalog_routes")


def test_legacy_routes_delegate_to_plugin_http_routes_with_fallback(monkeypatch):
    import sys
    import types
    from PluginCore.api import Plugin
    from PluginCore.registry import get_plugin_class, register_plugin, unregister_plugin

    saved = {
        name: get_plugin_class(name)
        for name in ("ocr", "mpv", "foliate")
    }

    class FakeOcr(Plugin):
        PLUGIN_NAME = "ocr"
        PLUGIN_API_VERSION = 1
        HTTP_ROUTES = {"POST /note": "http_note"}

        def validate(self) -> bool:
            return True

        def http_note(self, request):
            return 200, {"ok": True, "delegated": "ocr", "body": request["body"]}

    class FakeMpv(Plugin):
        PLUGIN_NAME = "mpv"
        PLUGIN_API_VERSION = 1
        HTTP_ROUTES = {"POST /play": "http_play"}

        def validate(self) -> bool:
            return True

        def http_play(self, request):
            return 200, {"ok": True, "delegated": "mpv", "path": request["body"].get("path")}

    class FakeFoliate(Plugin):
        PLUGIN_NAME = "foliate"
        PLUGIN_API_VERSION = 1
        HTTP_ROUTES = {"GET /config": "http_config"}

        def validate(self) -> bool:
            return True

        def http_config(self, request):
            return 200, {"ok": True, "delegated": "foliate", "settings": {"theme": "sepia"}}

    register_plugin(FakeOcr, replace=True)
    register_plugin(FakeMpv, replace=True)
    register_plugin(FakeFoliate, replace=True)
    httpd, base_url = _start_test_server(token="delegate-secret")
    try:
        st, payload = _http_json(
            f"{base_url}/ocr/note",
            method="POST",
            token="delegate-secret",
            body={"hash": "abc", "note": "OCR"},
        )
        assert st == 200 and payload["delegated"] == "ocr" and payload["body"]["hash"] == "abc"

        st, payload = _http_json(
            f"{base_url}/mpv/play",
            method="POST",
            token="delegate-secret",
            body={"path": "https://example.com/a.mp4"},
        )
        assert st == 200 and payload["delegated"] == "mpv" and payload["path"] == "https://example.com/a.mp4"

        st, payload = _http_json(
            f"{base_url}/reader/config",
            token="delegate-secret",
        )
        assert st == 200 and payload["delegated"] == "foliate" and payload["settings"] == {"theme": "sepia"}

        # Fallback when an older plugin without HTTP_ROUTES is registered
        class LegacyOcr(Plugin):
            PLUGIN_NAME = "ocr"
            PLUGIN_API_VERSION = 1

            def validate(self) -> bool:
                return True

        unregister_plugin("ocr")
        register_plugin(LegacyOcr, replace=True)
        fake_mod = types.ModuleType("plugins.ocr")
        fake_mod.apply_library_ocr = lambda h, inst, path, note: {
            "ok": True,
            "fallback": True,
            "hash": h,
            "note": note,
        }
        monkeypatch.setitem(sys.modules, "plugins.ocr", fake_mod)
        st, payload = _http_json(
            f"{base_url}/ocr/note",
            method="POST",
            token="delegate-secret",
            body={"hash": "deadbeef", "note": "Legacy"},
        )
        assert st == 200 and payload == {"ok": True, "fallback": True, "hash": "deadbeef", "note": "Legacy"}
    finally:
        httpd.shutdown()
        httpd.server_close()
        for name in ("ocr", "mpv", "foliate"):
            unregister_plugin(name)
            cls = saved.get(name)
            if cls is not None:
                register_plugin(cls, replace=True)


def test_cmdlet_uses_configured_default_store_plugin(monkeypatch):
    from cmdlet.metadata import tag_add

    monkeypatch.setenv("MEDEIA_DEFAULT_STORE", "mycustomstore")
    row = tag_add._file_result_row({"hash": "abcd", "store": "s1", "tag": ["a:b"]})
    assert row["plugin"] == "mycustomstore"
