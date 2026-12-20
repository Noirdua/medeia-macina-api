from __future__ import annotations

from medeia_api.probe import _normalize_probe_result, _probe_direct_file_info


def test_probe_direct_file_info_detects_known_types():
    info = _probe_direct_file_info("https://example.com/files/clip.MP4?download=1")
    assert info is not None
    assert info["ext"] == "mp4"
    assert info["kind"] == "video"
    assert info["label"] == "clip.MP4"
    assert _probe_direct_file_info("https://example.com/page") is None


def test_normalize_probe_result_sets_defaults():
    result = _normalize_probe_result({"title": "A video"}, "ytdlp", "https://example.com/v")
    assert result["ok"] is True
    assert result["plugin"] == "ytdlp"
    assert result["download_plugin"] == "ytdlp"
    assert result["url"] == "https://example.com/v"
    assert result["formats"] == [] and result["fields"] == []
