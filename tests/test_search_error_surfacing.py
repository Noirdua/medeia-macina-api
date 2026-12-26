"""Plugin search failures must surface their real reason instead of a generic exit code."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

import cmdlet.file.search as search_mod
from medeia_api import server

GENERIC = "failed with exit code"


class FakeProvider:
    """Minimal search provider; raises ``error`` from search() when given."""

    preserve_order = False

    def __init__(self, name: str, error: Optional[str] = None, results: Optional[List[Dict[str, Any]]] = None):
        self.name = name
        self.error = error
        self.results = list(results or [])
        self.last_search_total = None

    def extract_query_arguments(self, query):
        return query, {}

    def get_table_title(self, query, filters):
        return f"{self.name}: {query}"

    def get_table_type(self, query, filters):
        return "search"

    def get_table_metadata(self, query, filters):
        return {}

    def get_source_command(self, args_list):
        return "search-file", list(args_list)

    def search(self, query, limit=50, filters=None):
        if self.error:
            raise RuntimeError(self.error)
        return list(self.results)


def _install_fake_plugins(monkeypatch, providers: Dict[str, FakeProvider]) -> None:
    def fake_get(name, cmdlet_name, config=None):
        return providers.get(str(name or "").strip().lower())

    def fake_list(cmdlet_name, config=None):
        return {name: True for name in providers}

    monkeypatch.setattr(search_mod, "get_plugin_for_cmdlet", fake_get)
    monkeypatch.setattr(search_mod, "list_plugins_for_cmdlet", fake_list)


def _search(command: str) -> Dict[str, Any]:
    return server.run_search_command({"command": command})


def test_plugin_search_error_surfaces_exact_message(monkeypatch):
    message = "Hydrus instance 'rpi' is missing an API key. Add it in Plugin Settings."
    _install_fake_plugins(monkeypatch, {"fakehydrus": FakeProvider("fakehydrus", error=message)})

    payload = _search('search-file -plugin fakehydrus "cat"')

    assert payload["ok"] is False
    assert payload["error"] == message
    assert GENERIC not in payload["error"]


def test_plugin_search_success_is_unaffected(monkeypatch):
    rows = [{"title": "cat.png", "hash": "a" * 64}]
    _install_fake_plugins(monkeypatch, {"fakeok": FakeProvider("fakeok", results=rows)})

    payload = _search('search-file -plugin fakeok "cat"')

    assert payload["ok"] is True
    assert not payload.get("error")


def test_unconfigured_hydrusnetwork_surfaces_no_instances_message(monkeypatch):
    from PluginCore.registry import REGISTRY
    from SYS import config as config_mod

    REGISTRY.discover()
    if REGISTRY.get("hydrusnetwork") is None:
        pytest.skip("hydrusnetwork plugin not installed")

    # No plugin.hydrusnetwork instances configured at all.
    monkeypatch.setattr(config_mod, "load_config", lambda *args, **kwargs: {"plugin": {}})

    for plugin_arg in ("hydrusnetwork", "hydrus"):
        payload = _search(f'search-file -plugin {plugin_arg} "cat"')

        assert payload["ok"] is False
        assert payload["error"] == "No Hydrus Network instances are configured. Add one in Plugin Settings."
        assert GENERIC not in payload["error"]


def test_multi_plugin_search_all_failing_returns_failure_errors(monkeypatch):
    _install_fake_plugins(
        monkeypatch,
        {
            "fakea": FakeProvider("fakea", error="fakea backend unreachable"),
            "fakeb": FakeProvider("fakeb", error="fakeb rejected the API key"),
        },
    )

    payload = _search('search-file -plugin "fakea,fakeb" "cat"')

    assert payload["ok"] is False
    assert "fakea backend unreachable" in payload["error"]
    assert "fakeb rejected the API key" in payload["error"]
    assert GENERIC not in payload["error"]
    assert payload.get("message") != "No results found."


def test_multi_plugin_search_partial_failure_keeps_results(monkeypatch):
    _install_fake_plugins(
        monkeypatch,
        {
            "fakea": FakeProvider("fakea", error="fakea backend unreachable"),
            "fakeb": FakeProvider("fakeb", results=[{"title": "cat.png", "hash": "b" * 64}]),
        },
    )

    payload = _search('search-file -plugin "fakea,fakeb" "cat"')

    assert payload["ok"] is True
