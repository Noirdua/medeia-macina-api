from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from cmdlet.file.search import (
    search_file,
    _extract_limit_from_query,
    _extract_offset_from_query,
)
from medeia_api import server as api_server


def test_extract_offset_from_query():
    q, off, is_set = _extract_offset_from_query("person:manly p hall offset:50")
    assert q == "person:manly p hall"
    assert off == 50
    assert is_set is True

    q2, off2, is_set2 = _extract_offset_from_query("person:manly p hall,title:*cell* limit:50 offset=100")
    q2, lim2, lim_set2 = _extract_limit_from_query(q2)
    assert q2 == "person:manly p hall,title:*cell*"
    assert off2 == 100
    assert is_set2 is True
    assert lim2 == 50
    assert lim_set2 is True

    q3, off3, is_set3 = _extract_offset_from_query("person:manly p hall")
    assert q3 == "person:manly p hall"
    assert off3 == 0
    assert is_set3 is False


def test_table_payload_exposes_limit_and_offset(monkeypatch: pytest.MonkeyPatch):
    class _FakeRow:
        def __init__(self, idx: int) -> None:
            self.payload = {"title": f"Item {idx}", "table": "hydrusnetwork", "store": "rpi"}

        def to_list(self):
            return [("Title", self.payload["title"]), ("Plugin", "hydrusnetwork")]

    class _FakeTable:
        title = "Hydrus: person:manly p hall @ *"
        rows = [_FakeRow(i) for i in range(51, 101)]

        def get_table_metadata(self) -> Dict[str, Any]:
            return {"total_results": 587, "limit": 50, "offset": 50}

    monkeypatch.setattr("SYS.pipeline_state.get_last_result_table", lambda: _FakeTable())
    monkeypatch.setattr("SYS.pipeline_state.get_last_result_items", lambda: [])
    monkeypatch.setattr(api_server, "_row_action", lambda table, row, index, item: {"label": "Open", "command": "", "view": "command"})

    payload = api_server._table_payload()
    assert payload["total"] == 587
    assert payload["limit"] == 50
    assert payload["offset"] == 50
    assert len(payload["rows"]) == 50


def test_table_payload_empty_table_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("SYS.pipeline_state.get_last_result_table", lambda: None)
    monkeypatch.setattr("SYS.pipeline_state.get_last_result_items", lambda: [])
    payload = api_server._table_payload()
    assert payload["total"] == 0
    assert payload["limit"] == 0
    assert payload["offset"] == 0


def test_run_plugin_search_passes_offset_and_sets_table_meta(monkeypatch: pytest.MonkeyPatch):
    captured: Dict[str, Any] = {}

    class _FakeProvider:
        preserve_order = True
        last_search_total = 120

        def extract_query_arguments(self, query: str):
            return query, {}

        def get_table_title(self, query: str, filters=None):
            return f"Fake: {query}"

        def get_table_type(self, query: str, filters=None):
            return "fake"

        def get_table_metadata(self, query: str, filters=None):
            return {}

        def get_source_command(self, args_list):
            return "file", args_list

        def search(self, query: str, limit: int = 50, filters=None, offset: int = 0):
            captured["call"] = (query, limit, offset)
            return [{"title": f"Row {i}", "url": f"https://example.invalid/{i}"} for i in range(offset, offset + 2)]

    class _FakeTable:
        def __init__(self) -> None:
            self._meta: Dict[str, Any] = {}
            self.rows: List[Any] = []

        def set_table_metadata(self, meta: Dict[str, Any]) -> None:
            self._meta = dict(meta)

        def get_table_metadata(self) -> Dict[str, Any]:
            return dict(self._meta)

        def add_result(self, item: Any) -> None:
            self.rows.append(item)

    fake_table = _FakeTable()

    monkeypatch.setattr("cmdlet.file.search.list_plugins_for_cmdlet", lambda cmd, cfg: {"hydrusnetwork": True})
    monkeypatch.setattr("cmdlet.file.search.get_plugin_for_cmdlet", lambda name, cmd, cfg: _FakeProvider())
    monkeypatch.setattr("SYS.rich_display.prepare_result_table", lambda *a, **kw: fake_table)
    monkeypatch.setattr("cmdlet.file.search.publish_result_table", lambda *a, **kw: None)
    monkeypatch.setattr("cmdlet.file.search.insert_worker", lambda *a, **kw: None)
    monkeypatch.setattr("cmdlet.file.search.update_worker", lambda *a, **kw: None)
    monkeypatch.setattr("cmdlet.file.search.append_worker_stdout", lambda *a, **kw: None)

    cmd = search_file()
    rc = cmd._run_plugin_search(
        plugin_name="hydrusnetwork",
        instance_name=None,
        all_instances=False,
        query="person:manly p hall",
        limit=50,
        limit_set=True,
        open_id=None,
        args_list=[],
        refresh_mode=False,
        config={},
        offset=50,
    )
    assert rc == 0
    assert captured["call"] == ("person:manly p hall", 50, 50)
    assert fake_table.get_table_metadata()["total_results"] == 120
    assert fake_table.get_table_metadata()["limit"] == 50
    assert fake_table.get_table_metadata()["offset"] == 50


def test_run_plugin_search_offset_fallback_for_legacy_provider(monkeypatch: pytest.MonkeyPatch):
    class _LegacyProvider:
        preserve_order = True
        last_search_total = 10

        def extract_query_arguments(self, query: str):
            return query, {}

        def get_table_title(self, query: str, filters=None):
            return f"Legacy: {query}"

        def get_table_type(self, query: str, filters=None):
            return "legacy"

        def get_table_metadata(self, query: str, filters=None):
            return {}

        def get_source_command(self, args_list):
            return "file", args_list

        def search(self, query: str, limit: int = 50, filters=None):
            return [{"title": f"Item {i}"} for i in range(min(limit, 10))]

    class _FakeTable:
        def __init__(self) -> None:
            self._meta: Dict[str, Any] = {}
            self.rows: List[Any] = []

        def set_table_metadata(self, meta: Dict[str, Any]) -> None:
            self._meta = dict(meta)

        def get_table_metadata(self) -> Dict[str, Any]:
            return dict(self._meta)

        def add_result(self, item: Any) -> None:
            self.rows.append(item)

    fake_table = _FakeTable()

    monkeypatch.setattr("cmdlet.file.search.list_plugins_for_cmdlet", lambda cmd, cfg: {"legacy": True})
    monkeypatch.setattr("cmdlet.file.search.get_plugin_for_cmdlet", lambda name, cmd, cfg: _LegacyProvider())
    monkeypatch.setattr("SYS.rich_display.prepare_result_table", lambda *a, **kw: fake_table)
    monkeypatch.setattr("cmdlet.file.search.publish_result_table", lambda *a, **kw: None)
    monkeypatch.setattr("cmdlet.file.search.insert_worker", lambda *a, **kw: None)
    monkeypatch.setattr("cmdlet.file.search.update_worker", lambda *a, **kw: None)
    monkeypatch.setattr("cmdlet.file.search.append_worker_stdout", lambda *a, **kw: None)

    cmd = search_file()
    rc = cmd._run_plugin_search(
        plugin_name="legacy",
        instance_name=None,
        all_instances=False,
        query="cats",
        limit=3,
        limit_set=True,
        open_id=None,
        args_list=[],
        refresh_mode=False,
        config={},
        offset=4,
    )
    assert rc == 0
    assert [r["title"] for r in fake_table.rows] == ["Item 4", "Item 5", "Item 6"]
    assert fake_table.get_table_metadata()["offset"] == 4
    assert fake_table.get_table_metadata()["limit"] == 3
