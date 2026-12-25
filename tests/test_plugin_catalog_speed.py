"""Fast, source-driven plugin update detection, update_reason, sync caching, batch install."""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Dict

import pytest

from PluginCore import source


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
    return {"catalog": catalog, "installed": installed}


def _rows():
    return {row["name"]: row for row in source.available_plugins({})}


def test_runtime_files_in_dest_do_not_flag_update(env, monkeypatch):
    src = _plugin(env["catalog"], "mpv", "1.0.0", "X = 1\n")
    (src / "main.lua").write_text("print('hi')\n", encoding="utf-8")
    dest = env["installed"] / "mpv"
    shutil.copytree(src, dest)
    # Runtime / user files created after install.
    (dest / "mpv.exe").write_bytes(b"MZ" + b"\0" * 1024)
    (dest / "yt-dlp").write_bytes(b"\0" * 1024)
    (dest / "bin").mkdir()
    (dest / "bin" / "ffmpeg").write_bytes(b"\0" * 2048)
    (dest / "watch_later").mkdir()
    (dest / "watch_later" / "ABC123").write_text("start=1", encoding="utf-8")
    (dest / "cookies.txt").write_text("cookie", encoding="utf-8")
    (dest / "debug.log").write_text("log", encoding="utf-8")
    (dest / "medeia-store-cache.json").write_text("{}", encoding="utf-8")
    (dest / "__pycache__").mkdir()
    (dest / "__pycache__" / "__init__.cpython-313.pyc").write_bytes(b"\0")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"mpv"})
    row = _rows()["mpv"]
    assert row["update_available"] is False
    assert row["update_reason"] == ""
    assert source._plugins_differ(src, dest) is False


def test_large_runtime_binary_is_not_read(env, monkeypatch):
    src = _plugin(env["catalog"], "big", "1.0.0")
    dest = env["installed"] / "big"
    shutil.copytree(src, dest)
    blob = dest / "runtime-download.bin"
    with blob.open("wb") as handle:
        handle.truncate(64 * 1024 * 1024)  # sparse 64 MB runtime file
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"big"})
    start = time.perf_counter()
    row = _rows()["big"]
    assert time.perf_counter() - start < 1.0
    assert row["update_available"] is False


def test_changed_source_file_and_deleted_source_file_flag_files_update(env, monkeypatch):
    src = _plugin(env["catalog"], "alpha", "1.0.0")
    (src / "helper.py").write_text("A = 1\n", encoding="utf-8")
    dest = env["installed"] / "alpha"
    shutil.copytree(src, dest)
    (dest / "helper.py").write_text("A = 2\n", encoding="utf-8")
    other = _plugin(env["catalog"], "beta", "1.0.0")
    dest_other = env["installed"] / "beta"
    shutil.copytree(other, dest_other)
    (dest_other / "removed.py").write_text("gone = True\n", encoding="utf-8")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"alpha", "beta"})
    rows = _rows()
    assert rows["alpha"]["update_available"] is True
    assert rows["alpha"]["update_reason"] == "files"
    assert rows["beta"]["update_available"] is True
    assert rows["beta"]["update_reason"] == "files"


def test_missing_source_file_in_dest_flags_update(env, monkeypatch):
    src = _plugin(env["catalog"], "alpha", "1.0.0")
    dest = env["installed"] / "alpha"
    shutil.copytree(src, dest)
    (src / "new_feature.lua").write_text("return 1\n", encoding="utf-8")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"alpha"})
    assert _rows()["alpha"]["update_reason"] == "files"


def test_crlf_only_difference_is_not_an_update(env, monkeypatch):
    src = _plugin(env["catalog"], "alpha", "1.0.0")
    (src / "script.lua").write_bytes(b"local a = 1\nreturn a\n")
    dest = env["installed"] / "alpha"
    shutil.copytree(src, dest)
    (dest / "script.lua").write_bytes(b"local a = 1\r\nreturn a\r\n")
    (dest / "__init__.py").write_bytes((src / "__init__.py").read_bytes().replace(b"\n", b"\r\n"))
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"alpha"})
    assert _rows()["alpha"]["update_available"] is False


def test_update_reason_version(env, monkeypatch):
    _plugin(env["catalog"], "mpv", "2026-12-25.1")
    _plugin(env["installed"], "mpv", "2026-12-22.1")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"mpv"})
    row = _rows()["mpv"]
    assert row["update_available"] is True
    assert row["update_reason"] == "version"


def test_update_reason_empty_when_not_installed(env, monkeypatch):
    _plugin(env["catalog"], "alpha", "1.0.0")
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: set())
    row = _rows()["alpha"]
    assert row["update_available"] is False
    assert row["update_reason"] == ""


def test_install_treats_runtime_files_as_current(env):
    src = _plugin(env["catalog"], "alpha", "1.0.0")
    dest = env["installed"] / "alpha"
    shutil.copytree(src, dest)
    (dest / "runtime.exe").write_bytes(b"MZ")
    results = source.install_from_catalog(["alpha"], {}, source_root=env["catalog"])
    assert results[0]["status"] == "current"
    assert (dest / "runtime.exe").exists()


def test_sync_plugin_source_reuses_recent_sync(tmp_path, monkeypatch):
    calls = []
    root = tmp_path / "src"
    root.mkdir()

    def fake(config=None):
        calls.append(1)
        return root

    monkeypatch.setattr(source, "_sync_plugin_source_uncached", fake)
    monkeypatch.setattr(source, "plugin_source_url", lambda config=None: "https://example.invalid/p.git")
    monkeypatch.setattr(source, "plugin_source_branch", lambda config=None: "main")
    source.invalidate_plugin_source_sync()
    source.sync_plugin_source({})
    source.sync_plugin_source({})
    assert len(calls) == 1
    source.sync_plugin_source({}, refresh=True)
    assert len(calls) == 2
    source.invalidate_plugin_source_sync()


def test_batch_names_install_via_api(env, monkeypatch):
    from medeia_api import config_api

    for name in ("alpha", "beta", "gamma"):
        _plugin(env["catalog"], name, "1.0.0")
    monkeypatch.setattr(source, "sync_plugin_source", lambda config=None, **kw: env["catalog"])
    monkeypatch.setattr(config_api, "load_config", lambda *a, **k: {}, raising=False)
    started = config_api.start_plugin_install({"names": ["alpha", "beta", "gamma"], "force": True})
    assert started["total"] == 3
    deadline = time.time() + 20
    status = config_api.plugin_install_status()
    while status.get("running") and time.time() < deadline:
        time.sleep(0.05)
        status = config_api.plugin_install_status()
    assert status.get("running") is False
    assert sorted(row["name"] for row in status["results"]) == ["alpha", "beta", "gamma"]
    assert all(row["ok"] for row in status["results"])
    for name in ("alpha", "beta", "gamma"):
        assert (env["installed"] / name / "__init__.py").exists()
    assert {row["name"] for row in status["available"]} >= {"alpha", "beta", "gamma"}
