"""Installed-but-unconfigured plugins must not be reported as unknown.

Magnet Downloader posts /tools/run with plugin "alldebrid". When the AllDebrid
API key is missing, get_plugin("alldebrid") returns None because validate()
fails, and the API used to answer "Unknown plugin: alldebrid".
"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from PluginCore.base import Plugin
from PluginCore.registry import REGISTRY, clear_plugin_cache, register_plugin
from medeia_api import config_api


class NeedsKeyPlugin(Plugin):
    PLUGIN_NAME = "needs_key_demo"

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [{"key": "api_key", "label": "API Key", "required": True, "secret": True}]

    def validate(self) -> bool:
        block = (self.config or {}).get("plugin", {}).get("needs_key_demo", {})
        return bool(isinstance(block, dict) and str(block.get("api_key") or "").strip())

    def run_tool(self, tool_id: str, inputs: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "message": "ran"}


@pytest.fixture()
def needs_key_plugin():
    register_plugin(NeedsKeyPlugin, replace=True)
    clear_plugin_cache()
    yield
    clear_plugin_cache()


def _use_config(monkeypatch: pytest.MonkeyPatch, config: Dict[str, Any]) -> None:
    monkeypatch.setattr("SYS.config.load_config", lambda *a, **k: config)
    clear_plugin_cache()


def test_run_tool_reports_missing_setting_for_installed_plugin(needs_key_plugin, monkeypatch):
    _use_config(monkeypatch, {"plugin": {}})
    with pytest.raises(ValueError) as exc:
        config_api.run_plugin_tool({"plugin": "needs_key_demo", "tool": "magnet-downloader"})
    message = str(exc.value)
    assert "Unknown plugin" not in message
    assert "needs_key_demo" in message
    assert "not configured" in message
    assert "api_key" in message
    assert "Plugin Settings" in message


def test_run_tool_reports_unconfigured_alldebrid(monkeypatch):
    if REGISTRY.get("alldebrid") is None:
        pytest.skip("alldebrid plugin is not installed")
    _use_config(monkeypatch, {"plugin": {"alldebrid": {}}})
    with pytest.raises(ValueError) as exc:
        config_api.run_plugin_tool({"plugin": "alldebrid", "tool": "magnet-downloader"})
    message = str(exc.value)
    assert "Unknown plugin" not in message
    assert message.startswith("Plugin 'alldebrid' is not configured")
    assert "api_key" in message


def test_run_tool_still_reports_unknown_plugin(monkeypatch):
    _use_config(monkeypatch, {"plugin": {}})
    with pytest.raises(ValueError, match="Unknown plugin: no_such_plugin_xyz"):
        config_api.run_plugin_tool({"plugin": "no_such_plugin_xyz", "tool": "magnet-downloader"})


def test_run_tool_works_once_configured(needs_key_plugin, monkeypatch):
    _use_config(monkeypatch, {"plugin": {"needs_key_demo": {"api_key": "abc"}}})
    result = config_api.run_plugin_tool({"plugin": "needs_key_demo", "tool": "magnet-downloader"})
    assert result["ok"] is True
    assert result["message"] == "ran"


def test_upload_target_fields_reports_unconfigured_plugin(needs_key_plugin, monkeypatch):
    _use_config(monkeypatch, {"plugin": {}})
    with pytest.raises(ValueError) as exc:
        config_api.upload_target_fields("needs_key_demo")
    assert "not configured" in str(exc.value)
    with pytest.raises(ValueError, match="Unknown plugin: no_such_plugin_xyz"):
        config_api.upload_target_fields("no_such_plugin_xyz")


def test_plugin_http_route_reports_unconfigured_plugin(needs_key_plugin, monkeypatch):
    from medeia_api import server as api_server

    _use_config(monkeypatch, {"plugin": {}})
    status, payload = api_server._dispatch_plugin_http_route("GET", "/plugin/needs_key_demo/ping")
    assert status == 404
    assert "not configured" in payload["error"]
    status, payload = api_server._dispatch_plugin_http_route("GET", "/plugin/no_such_plugin_xyz/ping")
    assert status == 404
    assert payload["error"] == "Unknown plugin: no_such_plugin_xyz"
