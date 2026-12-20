from __future__ import annotations

from medeia_api.row_helpers import _action_label, _strip_url_keys, _url_list


def test_action_label_maps_cmdlets():
    assert _action_label(["file", "-search"]) == "Open"
    assert _action_label(["download-file"]) == "Download"
    assert _action_label(["some_new_thing"]) == "Some New Thing"
    assert _action_label([]) == ""


def test_strip_url_keys_removes_access_tokens_only():
    url = "http://box:45899/get_files/file?hash=abc&access_key=secret&x=1"
    cleaned = _strip_url_keys(url)
    assert "secret" not in cleaned
    assert "hash=abc" in cleaned and "x=1" in cleaned


def test_url_list_filters_non_http_and_strips_keys():
    urls = _url_list('["https://example.com/a?api_key=s&x=1", "file:///tmp/a"]')
    assert urls == ["https://example.com/a?x=1"]
