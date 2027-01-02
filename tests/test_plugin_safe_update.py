from __future__ import annotations

import ast
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from typing import Optional

import pytest

from PluginCore import plugin_update as update
from PluginCore import source


def put(root: Path, rel: str, content: str | bytes = "x") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def snapshot(root: Path):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


def windows_lock(path: Path, code: int = 32) -> PermissionError:
    error = PermissionError(13, "[WinError 32] The process cannot access the file because it is being used by another process", str(path))
    error.winerror = code
    return error


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(update, "_sleep", lambda seconds: None)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    catalog = tmp_path / "catalog"
    installed = tmp_path / "installed"
    catalog.mkdir()
    installed.mkdir()
    monkeypatch.setattr(source, "sync_plugin_source", lambda config=None: catalog)
    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed)
    monkeypatch.setattr(source, "install_plugin_dependencies", lambda dest, progress=None: {"ok": True, "detail": ""})
    refreshes = []
    import PluginCore.registry as registry

    monkeypatch.setattr(registry, "refresh_local_plugin", lambda name: refreshes.append(name) or True)
    return types.SimpleNamespace(catalog=catalog, installed=installed, refreshes=refreshes)


def make_plugin(root: Path, name: str = "demo", version: str = "1") -> Path:
    dest = root / name
    put(dest, "__init__.py", f'PLUGIN_NAME = "{name}"\nPLUGIN_VERSION = "{version}"\n')
    put(dest, "engine.py", f'VERSION = "{version}"\n')
    return dest


def test_update_preserves_user_data_and_directory(tmp_path):
    src = make_plugin(tmp_path / "source", "torrent", "2")
    dest = make_plugin(tmp_path / "installed", "torrent", "1")
    inode = dest.stat().st_ino
    user = {
        "incomplete/item/movie.mkv.part": b"partial",
        "incomplete/item/script.py": b"downloaded python",
        "complete/project/__init__.py": b"downloaded package",
        "complete/project/main.py": b"downloaded source",
        "state/aria2.session": b"magnet session",
        "state/aria2.log": b"log",
        "bin/aria2c.exe": b"binary",
        "custom/download/helper.py": b"custom download",
        "data/file.torrent": b"torrent",
        "file.torrent": b"torrent",
        "item.fastresume": b"resume",
        "config.json": b'{"mine": true}',
        "cookies.txt": b"cookies",
        "secrets.json": b"secret",
        "telegram.session": b"session",
        "cache.sqlite": b"database",
        "cache.db": b"database",
        "notes.txt": b"notes",
    }
    user["state/jobs.json"] = json.dumps(
        [{"job_id": "1", "save_path": str(dest / "custom" / "download")}]
    ).encode()
    for name in source._PLUGIN_PRESERVED_NAMES:
        user.setdefault(name, b"preserved")
    for rel, data in user.items():
        put(dest, rel, data)
    # Even if a source checkout supplies defaults, existing user data wins.
    put(src, "secrets.json", "source default")
    put(src, "complete/project/main.py", "source download")

    source._copy_plugin(src, dest)

    assert dest.stat().st_ino == inode
    assert 'VERSION = "2"' in (dest / "engine.py").read_text()
    for rel, data in user.items():
        assert (dest / rel).read_bytes() == data, rel
    assert not source._plugins_differ(src, dest)
    assert not list(dest.parent.glob(".mm-update-*"))


def test_fresh_install_and_single_file_plugin(tmp_path):
    src = make_plugin(tmp_path / "source")
    put(src, "__pycache__/engine.pyc", "cache")
    put(src, ".git/config", "git")
    (src / "empty").mkdir()
    dest = tmp_path / "installed" / "demo"
    source._copy_plugin(src, dest)
    assert (dest / "engine.py").read_text() == (src / "engine.py").read_text()
    assert (dest / "empty").is_dir()
    assert not (dest / "__pycache__").exists()
    assert not (dest / ".git").exists()

    single = put(tmp_path / "source", "single.py", "new")
    target = put(tmp_path / "installed", "single.py", "old")
    source._copy_plugin(single, target)
    assert target.read_text() == "new"


def test_removes_stale_tracked_source_but_keeps_later_user_files(tmp_path):
    src = make_plugin(tmp_path / "source", version="1")
    put(src, "old.py", "old")
    put(src, "web/old.js", "old js")
    put(src, "web/old.png", b"image")
    dest = tmp_path / "installed" / "demo"
    source._copy_plugin(src, dest)
    (src / "old.py").unlink()
    (src / "web/old.js").unlink()
    (src / "web/old.png").unlink()
    put(dest, "my_script.py", "user script")
    put(dest, "my_notes.md", "user notes")

    assert source._plugins_differ(src, dest)
    source._copy_plugin(src, dest)

    assert not (dest / "old.py").exists()
    assert not (dest / "web/old.js").exists()
    assert not (dest / "web/old.png").exists()
    assert (dest / "my_script.py").read_text() == "user script"
    assert (dest / "my_notes.md").read_text() == "user notes"
    assert not source._plugins_differ(src, dest)


def test_legacy_install_removes_stale_python_and_known_assets(tmp_path):
    src = make_plugin(tmp_path / "source", "mpv", "2")
    dest = make_plugin(tmp_path / "installed", "mpv", "1")
    put(dest, "portable_config/scripts/uosc.lua", "old")
    put(dest, "format_probe.py", "old")
    put(dest, "user-settings.json", "{}")
    put(dest, "portable_config/watch_later/custom.py", "user")

    source._copy_plugin(src, dest)

    assert not (dest / "portable_config/scripts/uosc.lua").exists()
    assert not (dest / "format_probe.py").exists()
    assert (dest / "user-settings.json").exists()
    assert (dest / "portable_config/watch_later/custom.py").exists()


@pytest.mark.parametrize("operation", ["replace", "unlink"])
@pytest.mark.parametrize("installer", ["catalog", "local"])
def test_locked_file_rolls_back_and_reports_error(env, monkeypatch, operation, installer):
    src = make_plugin(env.catalog, version="2")
    put(src, "new/added.py", "new")
    dest = make_plugin(env.installed, version="1")
    put(dest, "obsolete.py", "obsolete")
    put(dest, "data/user.sqlite", b"user data")
    before = snapshot(dest)

    if operation == "replace":
        original = os.replace
        locked = dest / "engine.py"

        def fail(a, b):
            if Path(b) == locked:
                raise windows_lock(locked)
            return original(a, b)

        monkeypatch.setattr(update.os, "replace", fail)
    else:
        original_unlink = os.unlink
        locked = dest / "obsolete.py"

        def fail_unlink(path, *args, **kwargs):
            if Path(path) == locked:
                raise windows_lock(locked, 5)
            return original_unlink(path, *args, **kwargs)

        monkeypatch.setattr(update.os, "unlink", fail_unlink)

    if installer == "catalog":
        row = source.install_from_catalog(["demo"], {}, source_root=env.catalog, force=True)[0]
    else:
        row = source.install_local_plugin_folder(src, force=True)

    assert row["ok"] is False
    assert row["status"] == "fail"
    assert str(locked) in row["detail"]
    assert "python run_api.py --stop" in row["detail"]
    assert snapshot(dest) == before
    assert not (dest / "new").exists()
    assert not list(env.installed.glob(".mm-update-*"))


@pytest.mark.parametrize("operation", ["replace", "unlink"])
def test_retry_succeeds_after_temporary_lock(tmp_path, monkeypatch, operation):
    src = make_plugin(tmp_path / "source", version="2")
    dest = make_plugin(tmp_path / "installed", version="1")
    put(dest, "obsolete.py", "obsolete")
    delays = []
    monkeypatch.setattr(update, "_sleep", delays.append)
    calls = []
    if operation == "replace":
        original = os.replace

        def flaky(a, b):
            if Path(b) == dest / "engine.py":
                calls.append(1)
                if len(calls) <= 2:
                    raise windows_lock(Path(b))
            return original(a, b)

        monkeypatch.setattr(update.os, "replace", flaky)
    else:
        original_unlink = os.unlink

        def flaky_unlink(path, *args, **kwargs):
            if Path(path) == dest / "obsolete.py":
                calls.append(1)
                if len(calls) <= 2:
                    raise windows_lock(Path(path))
            return original_unlink(path, *args, **kwargs)

        monkeypatch.setattr(update.os, "unlink", flaky_unlink)

    source._copy_plugin(src, dest)
    assert len(calls) == 3
    assert delays == [0.1, 0.2]
    assert 'VERSION = "2"' in (dest / "engine.py").read_text()
    assert not (dest / "obsolete.py").exists()


def test_staging_failure_changes_nothing(tmp_path, monkeypatch):
    src = make_plugin(tmp_path / "source", version="2")
    dest = make_plugin(tmp_path / "installed", version="1")
    before = snapshot(dest)
    original = shutil.copy2

    def fail(a, b, *args, **kwargs):
        if Path(a) == src / "engine.py":
            raise OSError(28, "No space left on device")
        return original(a, b, *args, **kwargs)

    monkeypatch.setattr(update.shutil, "copy2", fail)
    with pytest.raises(update.PluginUpdateError, match="No space left"):
        source._copy_plugin(src, dest)
    assert snapshot(dest) == before


def test_rebuilds_partially_deleted_torrent_plugin(env):
    src = make_plugin(env.catalog, "torrent", "2")
    put(src, "requirements.txt", "requests\n")
    dest = env.installed / "torrent"
    put(dest, "complete/movie/movie.mkv", b"movie")
    put(dest, "state/aria2.session", b"session")
    row = source.install_from_catalog(["torrent"], {}, source_root=env.catalog)[0]
    assert row["ok"], row
    assert (dest / "__init__.py").is_file()
    assert (dest / "engine.py").is_file()
    assert (dest / "requirements.txt").is_file()
    assert (dest / "complete/movie/movie.mkv").read_bytes() == b"movie"
    assert (dest / "state/aria2.session").read_bytes() == b"session"


@pytest.mark.parametrize("fail_update", [False, True])
def test_loaded_plugin_hook_runs_before_update_and_plugin_reloads(env, monkeypatch, fail_update):
    src = make_plugin(env.catalog, version="2")
    dest = make_plugin(env.installed, version="1")
    events = []
    module = types.ModuleType("plugins.demo")
    module.__file__ = str(dest / "__init__.py")

    def before_update():
        events.append(("stop", (dest / "engine.py").read_text()))

    module.before_update = before_update
    module.after_update = lambda: events.append(("after", None))
    monkeypatch.setitem(sys.modules, "plugins.demo", module)
    import PluginCore.registry as registry

    def refresh(name):
        events.append(("refresh", name))
        return True

    monkeypatch.setattr(registry, "refresh_local_plugin", refresh)
    if fail_update:
        original = os.replace

        def fail(a, b):
            if Path(b) == dest / "engine.py":
                raise windows_lock(Path(b))
            return original(a, b)

        monkeypatch.setattr(update.os, "replace", fail)

    row = source.install_from_catalog(["demo"], {}, source_root=env.catalog, force=True)[0]
    assert row["ok"] is (not fail_update), row
    assert events[0] == ("stop", 'VERSION = "1"\n')
    assert ("refresh", "demo") in events
    assert events[-1] == ("after", None)


@pytest.mark.parametrize("fail_update", [False, True])
def test_legacy_torrent_engine_is_stopped_saved_and_restarted(env, monkeypatch, fail_update):
    src = make_plugin(env.catalog, "torrent", "2")
    put(src, "engine.py", "VALUE = 2\n")
    dest = make_plugin(env.installed, "torrent", "1")
    events = []

    class Process:
        alive = True

        def poll(self):
            return None if self.alive else 0

        def wait(self, timeout=None):
            self.alive = False
            return 0

    process = Process()

    class Rpc:
        def call(self, method, params, timeout=None):
            events.append(method)

    engine = types.SimpleNamespace(
        _stop=threading.Event(),
        _thread=None,
        _rpc=Rpc(),
        _process=process,
        _restored=True,
        _persist=lambda: events.append("persist"),
        _shutdown_process=lambda: None,
    )
    module = types.ModuleType("plugins.torrent.engine")
    module.__file__ = str(dest / "engine.py")
    module._ENGINE = engine
    module.get_engine = lambda: events.append("restart")
    monkeypatch.setitem(sys.modules, "plugins.torrent.engine", module)

    if fail_update:
        original = os.replace

        def fail(a, b):
            if Path(b) == dest / "__init__.py":
                raise windows_lock(Path(b))
            return original(a, b)

        monkeypatch.setattr(update.os, "replace", fail)

    row = source.install_from_catalog(["torrent"], {}, source_root=env.catalog, force=True)[0]
    assert row["ok"] is (not fail_update), row
    assert events == ["persist", "aria2.saveSession", "aria2.shutdown", "restart"]
    assert not process.alive
    assert module._ENGINE is None


def test_clone_source_replaces_cache_only_after_success(tmp_path, monkeypatch):
    dest = tmp_path / "cache"
    put(dest, "old.txt", "old")

    def failed_git(args, cwd=None):
        raise RuntimeError("network failure")

    monkeypatch.setattr(source, "_run_git", failed_git)
    with pytest.raises(RuntimeError, match="network failure"):
        source._clone_source("https://example.invalid/repo", dest, "main")
    assert (dest / "old.txt").read_text() == "old"

    def successful_git(args, cwd=None):
        put(Path(args[-1]), "new.txt", "new")
        return ""

    monkeypatch.setattr(source, "_run_git", successful_git)
    original = os.replace

    def locked(a, b):
        if Path(a) == dest:
            raise windows_lock(dest)
        return original(a, b)

    monkeypatch.setattr(update.os, "replace", locked)
    with pytest.raises(update.PluginUpdateError, match="run_api.py --stop"):
        source._clone_source("https://example.invalid/repo", dest, "main")
    assert (dest / "old.txt").read_text() == "old"

    monkeypatch.setattr(update.os, "replace", original)
    source._clone_source("https://example.invalid/repo", dest, "main")
    assert snapshot(dest) == {"new.txt": b"new"}
    assert not list(tmp_path.glob(".mm-clone-*"))


def _bootstrap_prepare():
    path = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_prepare_component_dir"
    )
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {
        "Path": Path,
        "Optional": Optional,
        "os": os,
        "shutil": shutil,
        "tempfile": tempfile,
        "sys": sys,
        "time": time,
        "run": lambda *args, **kwargs: None,
    }
    exec(compile(module, str(path), "exec"), namespace)
    return namespace["_prepare_component_dir"]


def test_bootstrap_copy_preserves_existing_data_and_cleans_failed_copy(tmp_path, monkeypatch):
    prepare = _bootstrap_prepare()
    src = tmp_path / "source"
    put(src, "file.txt", "source")
    dest = tmp_path / "dest"
    put(dest, "user.txt", "user")
    assert prepare("component", "local", str(src), dest, lambda p: False) is None
    assert snapshot(dest) == {"user.txt": b"user"}

    shutil.rmtree(dest)
    original = shutil.copytree

    def fail(*args, **kwargs):
        raise OSError("copy failed")

    monkeypatch.setattr(shutil, "copytree", fail)
    assert prepare("component", "local", str(src), dest, lambda p: False) is None
    assert not dest.exists()
    assert not list(tmp_path.glob(".mm-bootstrap-*"))

    monkeypatch.setattr(shutil, "copytree", original)
    dest.mkdir()
    assert prepare("component", "local", str(src), dest, lambda p: False) == dest
    assert snapshot(dest) == {"file.txt": b"source"}
