from __future__ import annotations

from pathlib import Path

from plugins.mpv import pipeline_helper


def test_load_resolved_playback_adds_prepared_subtitles(monkeypatch, tmp_path):
    sub_file = tmp_path / "captions.vtt"
    sub_file.write_text("WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n", encoding="utf-8")
    calls = []

    def fake_send(command, label=""):
        calls.append((label, list(command)))
        return True

    monkeypatch.setattr(pipeline_helper, "_helper_send", fake_send)
    payload = {
        "url": "https://example.com/video.mp4",
        "title": "Example",
        "subtitles": [
            {
                "path": str(sub_file),
                "lang": "en",
                "title": "English",
                "auto": False,
                "selected": True,
            }
        ],
    }
    assert pipeline_helper._load_resolved_playback(payload) is True
    sub_calls = [cmd for label, cmd in calls if label == "ytdlp-sub-add"]
    assert sub_calls == [["sub-add", str(sub_file), "select", "English", "en"]]
    assert ("sub-visibility", ["set_property", "sub-visibility", "yes"]) in calls
    assert ("sub-ass-override", ["set_property", "sub-ass-override", "strip"]) in calls


def test_ytdlp_subtitle_entry_and_language_selection():
    from plugins.ytdlp import ytdlp as YtdlpPlugin

    assert YtdlpPlugin._pick_subtitle_entry([
        {"ext": "json3", "url": "x"}, {"ext": "vtt", "url": "y"},
    ])[0] == "vtt"
    plugin = YtdlpPlugin({})
    picks = plugin._subtitle_language_picks(
        {"fr": [{"ext": "vtt", "url": "fr"}]},
        {"en": [{"ext": "vtt", "url": "en-auto"}]},
    )
    assert [(kind, lang) for kind, lang, _ in picks] == [("auto", "en"), ("manual", "fr")]
    picks = plugin._subtitle_language_picks(
        {"en": [{"ext": "vtt", "url": "en-manual"}]},
        {"en-orig": [{"ext": "vtt", "url": "en-auto"}]},
    )
    assert [(kind, lang) for kind, lang, _ in picks] == [("manual", "en"), ("auto", "en-orig")]
