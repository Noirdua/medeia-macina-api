from __future__ import annotations

from cmdlet._tag_utils import parse_tag_arguments


def test_apostrophe_in_title_does_not_swallow_next_tag():
    parsed = parse_tag_arguments([
        "type:screenshot,title:i don't even know what bro sayin...,testing5"
    ])
    assert parsed == [
        "type:screenshot",
        "title:i don't even know what bro sayin...",
        "testing5",
    ]


def test_quotes_still_preserve_commas_inside_values():
    parsed = parse_tag_arguments(['artist:"A, B",testing5'])
    assert parsed == ['artist:"A, B"', "testing5"]


def test_plain_apostrophe_comma_splits_normally():
    parsed = parse_tag_arguments(["type:clip,title:Seeing in the spirit,testing5"])
    assert parsed == ["type:clip", "title:Seeing in the spirit", "testing5"]


def test_literal_pipe_in_freeform_tag_is_preserved():
    tag = "ocr|<poly><loc_6><loc_10><loc_100><loc_10><loc_100><loc_16><loc_6><loc_16>"
    assert parse_tag_arguments([tag]) == [tag]


def test_namespace_pipe_shorthand_still_expands():
    assert parse_tag_arguments(["artist:A|B|C"]) == ["artist:A", "artist:B", "artist:C"]
