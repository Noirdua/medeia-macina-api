"""available_plugins(): installed vs available versions and update_available."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict

import pytest

from PluginCore import source


def _plugin(folder: Path, name: str, version: str, extra: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "__init__.py").write_text(
        f'PLUGIN_NAME = "{name}"\nPLUGIN_VERSION = "{version}"\n{extra}',
        encoding="utf-8",
    )
    return target


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Path]:
    catalog = tmp_path / "catalog"
    installed = tmp_path / "installed"
    catalog.mkdir()
    installed.mkdir()
    monkeypatch.setattr(source, "sync_plugin_source", lambda config=None: catalog)
    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed)
    monkeypatch.setattr(source, "_local_dlc_plugin_dir", lambda name: None)
    return {"catalog": catalog, "installed": installed}


def _rows(installed_keys):
    from PluginCore import lifecycle

    return installed_keys


def _by_name(rows):
    return {row["name"]: row for row in rows}


def test_not_installed(env, monkeypatch):
    _plugin(env["catalog"], "alpha", "2026-12-25.1")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: set())
    row = _by_name(source.available_plugins({}))["alpha"]
    assert row["installed"] is False
    assert row["version"] == "2026-12-25.1"
    assert row["available_version"] == "2026-12-25.1"
    assert row["installed_version"] == ""
    assert row["update_available"] is False


def test_installed_identical(env, monkeypatch):
    src = _plugin(env["catalog"], "mpv", "2026-12-25.1", "X = 1\n")
    shutil.copytree(src, env["installed"] / "mpv")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"mpv"})
    row = _by_name(source.available_plugins({}))["mpv"]
    assert row["installed"] is True
    assert row["version"] == "2026-12-25.1"
    assert row["available_version"] == "2026-12-25.1"
    assert row["installed_version"] == "2026-12-25.1"
    assert row["update_available"] is False


def test_installed_older_version(env, monkeypatch):
    _plugin(env["catalog"], "mpv", "2026-12-25.1")
    _plugin(env["installed"], "mpv", "2026-12-22.1")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"mpv"})
    row = _by_name(source.available_plugins({}))["mpv"]
    assert row["installed"] is True
    assert row["version"] == "2026-12-25.1"
    assert row["available_version"] == "2026-12-25.1"
    assert row["installed_version"] == "2026-12-22.1"
    assert row["update_available"] is True


def test_same_version_changed_fingerprint(env, monkeypatch):
    _plugin(env["catalog"], "mpv", "2026-12-25.1", "VALUE = 'new'\n")
    _plugin(env["installed"], "mpv", "2026-12-25.1", "VALUE = 'old'\n")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"mpv"})
    row = _by_name(source.available_plugins({}))["mpv"]
    assert row["installed"] is True
    assert row["installed_version"] == row["available_version"] == "2026-12-25.1"
    assert row["update_available"] is True


def test_installed_version_read_from_local_copy_not_catalog(env, monkeypatch):
    _plugin(env["catalog"], "mpv", "2026-12-25.1")
    _plugin(env["installed"], "mpv", "2026-12-22.1")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"mpv"})
    row = _by_name(source.available_plugins({}))["mpv"]
    assert row["version"] == "2026-12-25.1"
    assert row["installed_version"] == "2026-12-22.1"
