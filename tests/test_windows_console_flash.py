from __future__ import annotations

import subprocess
from types import SimpleNamespace
from pathlib import Path
from typing import Any, Dict, List

import pytest

from SYS import optional_deps

import os

def _nt_os_proxy():
    """os-module stand-in reporting Windows without breaking pathlib on Linux."""
    proxy = SimpleNamespace(**{k: getattr(os, k) for k in dir(os) if not k.startswith("__")})
    proxy.name = "nt"
    return proxy


CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008


class _FakeStartupInfo:
    def __init__(self) -> None:
        self.dwFlags = 0
        self.wShowWindow = None


def test_start_background_uses_create_no_window_not_detached(monkeypatch, tmp_path):
    from medeia_api import server

    calls: List[Dict[str, Any]] = []

    class _Proc:
        pid = 1234

    def fake_popen(args, **kwargs):
        calls.append({"args": list(args), **kwargs})
        return _Proc()

    monkeypatch.setattr(server, "running_status", lambda *a, **k: {"pid": 1} if calls else None)
    monkeypatch.setattr(server, "read_settings", lambda *a, **k: {"host": "127.0.0.1", "port": 8765})
    monkeypatch.setattr(server, "workspace_root", lambda: tmp_path)
    monkeypatch.setattr(server, "os", _nt_os_proxy())
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(subprocess, "STARTUPINFO", _FakeStartupInfo, raising=False)
    monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
    monkeypatch.setattr(server.time, "sleep", lambda *_: None)

    assert server.start_background(quiet=True) == 0
    assert len(calls) == 1
    flags = int(calls[0].get("creationflags") or 0)
    assert flags & CREATE_NO_WINDOW
    assert flags & CREATE_NEW_PROCESS_GROUP
    assert not flags & DETACHED_PROCESS
    startupinfo = calls[0].get("startupinfo")
    assert startupinfo is not None and startupinfo.wShowWindow == 0
    assert calls[0]["stdin"] == subprocess.DEVNULL


def test_windowless_python_prefers_pythonw_on_windows(monkeypatch, tmp_path):
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "python.exe").write_bytes(b"")
    monkeypatch.setattr(optional_deps, "os", _nt_os_proxy())
    # No pythonw next to it: unchanged.
    assert optional_deps.windowless_python(scripts / "python.exe") == str(scripts / "python.exe")
    (scripts / "pythonw.exe").write_bytes(b"")
    assert optional_deps.windowless_python(scripts / "python.exe") == str(scripts / "pythonw.exe")
    assert optional_deps.windowless_python(scripts / "pythonw.exe") == str(scripts / "pythonw.exe")
    posix = _nt_os_proxy()
    posix.name = "posix"
    monkeypatch.setattr(optional_deps, "os", posix)
    assert optional_deps.windowless_python(scripts / "python.exe") == str(scripts / "python.exe")


def test_requirement_satisfied_checks_installed_versions():
    assert optional_deps.requirement_satisfied("pytest")
    assert optional_deps.requirement_satisfied("pytest>=1.0")
    assert not optional_deps.requirement_satisfied("pytest>=99999")
    assert not optional_deps.requirement_satisfied("medeia-definitely-not-installed-xyz")
    assert not optional_deps.requirement_satisfied("git+https://example.invalid/repo.git")
    assert optional_deps.missing_requirements(
        ["pytest", "pytest", "PYTEST", "medeia-definitely-not-installed-xyz"]
    ) == ["medeia-definitely-not-installed-xyz"]


def test_pip_install_skipped_when_requirements_satisfied(monkeypatch):
    spawned: List[List[str]] = []

    def fake_run(cmd, *args, **kwargs):
        spawned.append(list(cmd))
        raise AssertionError("pip should not be spawned")

    monkeypatch.setattr(optional_deps.subprocess, "run", fake_run)
    monkeypatch.setattr(optional_deps, "ensure_core_runtime_requirements", lambda *a, **k: (True, ""))
    monkeypatch.setattr(optional_deps, "_plugin_pip_python", lambda: ("python", None))
    ok, detail = optional_deps._pip_install(["pytest>=1.0", "httpx>=0.25.0"])
    assert ok
    assert "Already satisfied" in detail
    assert spawned == []


def test_pip_install_runs_only_for_missing_requirements(monkeypatch):
    spawned: List[List[str]] = []

    class _Done:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(cmd, *args, **kwargs):
        spawned.append([str(c) for c in cmd])
        return _Done()

    monkeypatch.setattr(optional_deps.subprocess, "run", fake_run)
    monkeypatch.setattr(optional_deps, "ensure_core_runtime_requirements", lambda *a, **k: (True, ""))
    monkeypatch.setattr(optional_deps, "_plugin_pip_python", lambda: ("python", None))
    ok, _detail = optional_deps._pip_install(["pytest>=1.0", "medeia-definitely-not-installed-xyz>=1"])
    assert ok
    assert len(spawned) == 1
    assert "medeia-definitely-not-installed-xyz>=1" in spawned[0]
    assert "pytest>=1.0" not in spawned[0]


def _make_plugin(root: Path, name: str, requirements: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text(
        f'PLUGIN_VERSION = "1.0.0"\nPLUGIN_REQUIRES = ()\n',
        encoding="utf-8",
    )
    (folder / "requirements.txt").write_text(requirements, encoding="utf-8")


def test_prefetch_batches_and_deduplicates_missing_requirements(monkeypatch, tmp_path):
    from PluginCore import source

    catalog = tmp_path / "catalog"
    installed = tmp_path / "installed"
    installed.mkdir()
    _make_plugin(catalog, "alpha", "medeia-missing-a>=1\nshared-missing>=2\npytest\n")
    _make_plugin(catalog, "beta", "medeia-missing-b\nshared-missing>=2\n")
    _make_plugin(catalog, "gamma", "pytest>=1\n")

    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed)
    monkeypatch.setattr(source, "_local_dlc_plugin_dir", lambda name: None)

    pip_calls: List[List[str]] = []

    def fake_pip(reqs):
        pip_calls.append(list(reqs))
        return True, "Installed"

    monkeypatch.setattr(optional_deps, "_pip_install", fake_pip)

    result = source.prefetch_plugin_dependencies(
        ["alpha", "beta", "gamma"], source_root=catalog, force=True
    )
    assert result["ok"]
    assert len(pip_calls) == 1
    assert pip_calls[0] == ["medeia-missing-a>=1", "shared-missing>=2", "medeia-missing-b"]


def test_prefetch_spawns_nothing_when_all_satisfied(monkeypatch, tmp_path):
    from PluginCore import source

    catalog = tmp_path / "catalog"
    installed = tmp_path / "installed"
    installed.mkdir()
    _make_plugin(catalog, "gamma", "pytest>=1\nhttpx\n")
    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed)
    monkeypatch.setattr(source, "_local_dlc_plugin_dir", lambda name: None)

    def fake_pip(reqs):
        raise AssertionError("pip should not run")

    monkeypatch.setattr(optional_deps, "_pip_install", fake_pip)
    result = source.prefetch_plugin_dependencies(["gamma"], source_root=catalog, force=True)
    assert result["ok"]
    assert result["requirements"] == []


def test_install_worker_prefetches_for_batch(monkeypatch):
    from medeia_api import config_api
    from PluginCore import source

    events: List[str] = []
    monkeypatch.setattr(source, "sync_plugin_source", lambda *a, **k: Path("."))
    monkeypatch.setattr(
        source,
        "prefetch_plugin_dependencies",
        lambda names, *a, **k: events.append("prefetch:" + ",".join(names)) or {"ok": True},
    )
    monkeypatch.setattr(
        source,
        "install_from_catalog",
        lambda names, *a, **k: events.append("install:" + ",".join(names)) or [{"name": names[0], "ok": True}],
    )
    monkeypatch.setattr(source, "available_plugins", lambda *a, **k: [])
    monkeypatch.setattr(config_api, "plugin_config_catalog", lambda: {"plugins": []})

    config_api._plugin_install_worker(["alpha", "beta"], True)
    assert events[0] == "prefetch:alpha,beta"
    assert events[1:] == ["install:alpha", "install:beta"]

    events.clear()
    config_api._plugin_install_worker(["alpha"], True)
    assert events == ["install:alpha"]
