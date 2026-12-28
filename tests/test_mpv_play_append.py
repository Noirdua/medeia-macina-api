"""'Play with mpv' (/mpv/play) appends to the mpv playlist instead of replacing it."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from medeia_api import media_playback


class FakeCommands:
    def __init__(self, supports_append_play: bool = True):
        self.calls = []
        if supports_append_play:
            def _queue_items(items, clear_first=False, config=None, start_opts=None, wait=True, append_play=False):
                self.calls.append({"items": list(items), "clear_first": clear_first, "append_play": append_play})
                return False
        else:
            def _queue_items(items, clear_first=False, config=None, start_opts=None, wait=True):
                self.calls.append({"items": list(items), "clear_first": clear_first, "append_play": None})
                return False
        self._queue_items = _queue_items


class FakeMPV:
    def __init__(self, *a, **k):
        pass

    def probe(self):
        return {"state": "ok"}


@pytest.fixture()
def fake(monkeypatch):
    def install(supports_append_play: bool = True):
        commands = FakeCommands(supports_append_play)
        mpv_pkg = types.ModuleType("plugins.mpv")
        mpv_pkg.__path__ = []
        commands_mod = types.ModuleType("plugins.mpv.commands")
        commands_mod._queue_items = commands._queue_items
        ipc_mod = types.ModuleType("plugins.mpv.mpv_ipc")
        ipc_mod.MPV = FakeMPV
        mpv_pkg.commands = commands_mod
        mpv_pkg.mpv_ipc = ipc_mod
        monkeypatch.setitem(sys.modules, "plugins.mpv", mpv_pkg)
        monkeypatch.setitem(sys.modules, "plugins.mpv.commands", commands_mod)
        monkeypatch.setitem(sys.modules, "plugins.mpv.mpv_ipc", ipc_mod)
        import SYS.config as sys_config
        monkeypatch.setattr(sys_config, "load_config", lambda: {})
        return commands
    return install


def test_play_file_appends_with_append_play(fake, tmp_path):
    commands = fake()
    target = tmp_path / "clip.mp4"
    target.write_bytes(b"x")
    result = media_playback.play_mpv_file(target, title="Clip")
    assert result["ok"] is True
    assert result["mode"] == "append"
    call = commands.calls[0]
    assert call["clear_first"] is False
    assert call["append_play"] is True
    assert call["items"] == [{"path": str(target), "title": "Clip"}]


def test_play_url_appends_with_append_play(fake):
    commands = fake()
    result = media_playback.play_mpv_url("https://example.com/a.mp4", title="A")
    assert result["mode"] == "append"
    assert commands.calls[0]["clear_first"] is False
    assert commands.calls[0]["append_play"] is True


def test_explicit_replace_keeps_old_behaviour(fake):
    commands = fake()
    result = media_playback.play_mpv_url("https://example.com/a.mp4", replace=True)
    assert result["mode"] == "replace"
    assert commands.calls[0]["clear_first"] is True
    assert commands.calls[0]["append_play"] is False


def test_older_plugin_without_append_play_still_appends(fake):
    commands = fake(supports_append_play=False)
    media_playback.play_mpv_url("https://example.com/a.mp4")
    assert commands.calls[0]["clear_first"] is False
    assert commands.calls[0]["append_play"] is None


def test_multiple_items_are_queued_together_in_order(fake):
    commands = fake()
    items = [{"path": "/m/a.mp4"}, {"path": "/m/b.mp4"}, {"path": "/m/c.mp4"}]
    result = media_playback._play_mpv_items(items, display_target="/m/a.mp4")
    assert result["count"] == 3
    assert commands.calls[0]["items"] == items
    assert commands.calls[0]["clear_first"] is False
    assert commands.calls[0]["append_play"] is True


@pytest.mark.parametrize(
    "body,expected",
    [
        ({}, False),
        ({"path": "a.mp4"}, False),
        ({"replace": False}, False),
        ({"replace": "false"}, False),
        ({"replace": True}, True),
        ({"replace": "true"}, True),
        ({"replace": "1"}, True),
        ({"mode": "replace"}, True),
        ({"mode": "append"}, False),
    ],
)
def test_wants_replace(body, expected):
    assert media_playback.wants_replace(body) is expected


def test_server_fallback_route_passes_replace_flag():
    source = (Path(__file__).resolve().parents[1] / "medeia_api" / "server.py").read_text(encoding="utf-8")
    assert source.count("replace=wants_mpv_replace(body)") == 2
