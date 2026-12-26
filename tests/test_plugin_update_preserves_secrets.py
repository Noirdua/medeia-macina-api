"""Plugin updates must keep plugins/<name>/secrets.json (encrypted API keys)."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict

import pytest

from PluginCore import source

SECRETS = '{"version": 1, "instances": {"rpi": {"API": "$MM_ENC$abc"}}}'


def _plugin(folder: Path, name: str, version: str, extra: str = "") -> Path:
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
    monkeypatch.setattr(source, "install_plugin_dependencies", lambda dest, progress=None: {"ok": True, "detail": ""})
    monkeypatch.setattr(source, "refresh_local_plugin", lambda name: True, raising=False)
    return {"catalog": catalog, "installed": installed}


def test_copy_plugin_keeps_secrets_json(tmp_path: Path):
    src = _plugin(tmp_path / "src", "hydrusnetwork", "1.0.0", "X = 2\n")
    dest = _plugin(tmp_path / "dst", "hydrusnetwork", "1.0.0")
    (dest / "secrets.json").write_text(SECRETS, encoding="utf-8")
    source._copy_plugin(src, dest)
    assert (dest / "secrets.json").read_text(encoding="utf-8") == SECRETS
    assert "X = 2" in (dest / "__init__.py").read_text(encoding="utf-8")


def test_force_update_from_catalog_keeps_secrets_json(env):
    _plugin(env["catalog"], "hydrusnetwork", "1.0.0", "X = 2\n")
    dest = env["installed"] / "hydrusnetwork"
    shutil.copytree(env["catalog"] / "hydrusnetwork", dest)
    (dest / "secrets.json").write_text(SECRETS, encoding="utf-8")
    rows = source.install_from_catalog(["hydrusnetwork"], {}, force=True)
    assert rows and rows[0]["ok"], rows
    assert (dest / "secrets.json").is_file()
    assert (dest / "secrets.json").read_text(encoding="utf-8") == SECRETS


def test_secrets_json_does_not_flag_update(env, monkeypatch):
    src = _plugin(env["catalog"], "hydrusnetwork", "1.0.0")
    dest = env["installed"] / "hydrusnetwork"
    shutil.copytree(src, dest)
    (dest / "secrets.json").write_text(SECRETS, encoding="utf-8")
    assert source._plugins_differ(src, dest) is False
