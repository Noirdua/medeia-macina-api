from __future__ import annotations

from pathlib import Path

from medeia_api import media_playback


def test_media_extension_and_url_detection():
    assert media_playback.is_mpv_media_file(Path("movie.MP4"))
    assert media_playback.is_mpv_media_file(Path("track.flac"))
    assert not media_playback.is_mpv_media_file(Path("cover.png"))
    assert media_playback.is_mpv_media_url("https://example.com/a.mp4?token=1")
    assert media_playback.is_mpv_media_url("http://box:45899/get_files/file?hash=abc")
    assert not media_playback.is_mpv_media_url("https://example.com/page.txt")


def test_play_mpv_url_passes_hydrus_context(monkeypatch):
    captured = {}

    def fake_play(item, *, display_target, replace=False):
        captured["item"] = item
        captured["display_target"] = display_target
        return {"ok": True}

    monkeypatch.setattr(media_playback, "_play_mpv_item", fake_play)
    url = "http://box:45899/get_files/file?hash=ABCDEF"
    result = media_playback.play_mpv_url(url, title="A clip", instance="rpi")
    assert result == {"ok": True}
    assert captured["display_target"] == url
    assert captured["item"] == {
        "path": url,
        "title": "A clip",
        "store": "rpi",
        "hash": "abcdef",
    }


def test_play_mpv_file_rejects_unplayable_url_only_in_url_helper():
    try:
        media_playback.play_mpv_url("https://example.com/file.txt")
    except ValueError as exc:
        assert "mpv-compatible" in str(exc)
    else:
        raise AssertionError("non-media URL should have been rejected")
