from __future__ import annotations

from medeia_api.table_details import _details_from_metadata


def test_details_from_metadata_orders_fields_and_builds_links():
    meta = {
        "Title": "A title",
        "Plugin": "hydrusnetwork",
        "Hash": "abc123",
        "Url": "https://example.com/watch?v=1",
        "Path": "https://hydrus.local/get_files/file?hash=abc123",
        "Ext": "mp4",
    }
    details = _details_from_metadata(meta, "My Item")
    labels = [field["label"] for field in details["fields"]]
    assert details["title"] == "My Item"
    assert labels[:4] == ["Plugin", "Path", "Hash", "Title"]
    url_field = next(field for field in details["fields"] if field["label"] == "Url")
    assert url_field["value"] == "https://example.com/watch?v=1"
    path_field = next(field for field in details["fields"] if field["label"] == "Path")
    assert path_field["value"] == "https://hydrus.local/get_files/file?hash=abc123"
    assert details["target"] == {
        "hash": "abc123",
        "instance": "",
        "plugin": "hydrusnetwork",
    }
