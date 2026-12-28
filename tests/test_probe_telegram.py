"""Telegram links are probed by the telegram plugin, even when it is not configured."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from medeia_api import probe as probe_mod


class _UnconfiguredTelegram:
    def probe_url(self, url: str) -> Dict[str, Any]:
        return {
            "plugin": "telegram",
            "download_plugin": "telegram",
            "extractor": "Telegram",
            "url": url,
            "formats": [{"id": "telegram:telegram:456", "url": url, "kind": "file"}],
        }


class _Info:
    plugin_class = staticmethod(lambda config: _UnconfiguredTelegram())


@pytest.fixture
def unconfigured(monkeypatch):
    import PluginCore.registry as registry

    monkeypatch.setattr(registry, "match_plugin_name_for_url", lambda url: "telegram")
    monkeypatch.setattr(registry, "get_plugin", lambda name, config=None: None)
    monkeypatch.setattr(registry.REGISTRY, "get", lambda name: _Info() if name == "telegram" else None)
    monkeypatch.setattr(probe_mod, "_probe_duplicate_check", lambda urls: {"checked": False})
    monkeypatch.setattr(probe_mod, "_probe_direct_file_info", lambda url: None)

    import plugins.ytdlp.tooling as tooling

    def _no_ytdlp(*args, **kwargs):
        raise AssertionError("yt-dlp fallback should not run when the plugin probe answers")

    monkeypatch.setattr(tooling, "probe_url", _no_ytdlp)


def test_probe_uses_hook_of_unconfigured_plugin(unconfigured):
    result = probe_mod.probe("https://t.me/telegram/456")
    assert result["plugin"] == "telegram"
    assert result["download_plugin"] == "telegram"
    assert result["formats"][0]["url"] == "https://t.me/telegram/456"


def test_probe_plugin_instance_returns_none_for_unknown_plugin():
    assert probe_mod._probe_plugin_instance("definitely-not-a-plugin", {}) is None
