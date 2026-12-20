from __future__ import annotations

from medeia_api.config_api import _config_case_get, _config_case_set, _json_schema, _schema_field_is_secret


def test_config_case_get_and_set_are_case_insensitive():
    mapping = {"URL": "http://box", "API": "secret"}
    assert _config_case_get(mapping, "url") == "http://box"
    assert _config_case_get(mapping, "missing", "fallback") == "fallback"
    _config_case_set(mapping, "url", "http://new")
    assert mapping["URL"] == "http://new"
    _config_case_set(mapping, "name", "rpi")
    assert mapping["name"] == "rpi"


def test_schema_cleaning_and_secret_detection():
    schema = _json_schema([
        {"key": "url", "label": "URL", "type": "text"},
        {"key": "api_key", "label": "API key", "type": "text"},
        {"key": "port", "type": "int", "default": 8765},
    ])
    assert [field["key"] for field in schema] == ["url", "api_key", "port"]
    assert _schema_field_is_secret({"key": "api_key"}) is True
    assert _schema_field_is_secret({"key": "url"}) is False
    assert _schema_field_is_secret({"key": "x", "secret": True}) is True
