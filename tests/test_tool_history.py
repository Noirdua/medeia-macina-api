from __future__ import annotations

from PluginCore.base import Plugin


class HistoryPlugin(Plugin):
    PLUGIN_NAME = "history-test"


def test_tool_history_roundtrip(tmp_path, monkeypatch):
    plugin = HistoryPlugin()
    history_file = tmp_path / "tool_history.json"
    monkeypatch.setattr(plugin, "_tool_history_path", lambda: history_file)

    plugin.append_tool_history("one", {"summary": "first"})
    plugin.append_tool_history("two", {"summary": "second"})
    plugin.append_tool_history("one", {"summary": "third"})

    one = plugin.get_tool_history("one")
    assert [item["summary"] for item in one] == ["third", "first"]
    assert all(item["tool"] == "one" for item in one)
    assert [item["summary"] for item in plugin.get_tool_history("two")] == ["second"]

    plugin.clear_tool_history("one")
    assert plugin.get_tool_history("one") == []
    assert len(plugin.get_tool_history("two")) == 1
    plugin.clear_tool_history()
    assert plugin.get_tool_history() == []
