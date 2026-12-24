from medeia_api.probe import _entry_page_url, _publish_playlist_entries, playlist_format_rows
from SYS.pipeline_state import get_last_result_items, get_last_result_table


def test_playlist_probe_publishes_video_rows():
    published = _publish_playlist_entries(
        "https://www.youtube.com/playlist?list=abc",
        {
            "title": "True Light tapes",
            "extractor": "youtube:tab",
            "uploader": "annmarie",
            "entries": [
                {"id": "aaaaaaaaaaa", "title": "First"},
                {"id": "bbbbbbbbbbb", "title": "Second", "duration": 75, "uploader": "host"},
            ],
        },
    )
    assert published is True
    table = get_last_result_table()
    items = list(get_last_result_items() or [])
    assert table is not None
    assert len(getattr(table, "rows", []) or []) == 2
    assert items[0]["url"] == "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    assert items[1]["url"] == "https://www.youtube.com/watch?v=bbbbbbbbbbb"
    assert _entry_page_url({"webpage_url": "https://youtu.be/xyz"}, "youtube") == "https://youtu.be/xyz"
    format_ids = [row["id"] for row in playlist_format_rows()]
    assert "audio" in format_ids and "720" in format_ids


def test_repeated_download_url_flags_are_kept():
    from SYS.cmdlet_spec import parse_cmdlet_args
    from cmdlet.file.download_core import Download_File

    parsed = parse_cmdlet_args(
        [
            "-url", "https://www.youtube.com/watch?v=OD9Fk8WcS2Q",
            "-url", "https://www.youtube.com/watch?v=lQZmZ63jhxk",
            "-query", "format:audio",
        ],
        Download_File(),
    )
    assert parsed["url"] == [
        "https://www.youtube.com/watch?v=OD9Fk8WcS2Q",
        "https://www.youtube.com/watch?v=lQZmZ63jhxk",
    ]
