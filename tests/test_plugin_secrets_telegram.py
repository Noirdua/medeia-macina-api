from __future__ import annotations

from SYS import plugin_secrets


def test_plugin_secret_file_roundtrip_is_encrypted(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(plugin_secrets, "plugin_dir_for", lambda name: plugin_dir if name == "demo" else None)

    assert plugin_secrets.save_plugin_secrets("demo", {"default": {"password": "s3cret"}})
    raw = (plugin_dir / "secrets.json").read_text(encoding="utf-8")
    assert "s3cret" not in raw
    assert "$MM_ENC$" in raw
    assert plugin_secrets.load_plugin_secrets("demo") == {"password": "s3cret"}

    assert plugin_secrets.save_plugin_secrets("demo", {})
    assert not (plugin_dir / "secrets.json").exists()


def test_telegram_session_and_auth_kind_are_plugin_local():
    from plugins.telegram import Telegram

    plugin = Telegram({})
    session = plugin._session_file_path()
    assert session.parent == session.parents[0]
    assert session.parent.name == "telegram"
    assert session.parent.parent.name == "plugins"
    assert getattr(Telegram, "PLUGIN_AUTH_KIND", "") == "telegram"
    status = plugin.session_status()
    assert "authorized" in status and "session_file" in status
