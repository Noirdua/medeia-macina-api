"""Plugin updates must hot-reload package __init__ and submodules without restarting."""
from __future__ import annotations

import importlib
import shutil
import sys
from pathlib import Path

import pytest

from PluginCore import source
from PluginCore.registry import (
    REGISTRY,
    get_plugin,
    get_plugin_class,
    refresh_discovered_plugins,
    refresh_local_plugin,
)


def _write_multi_file_plugin(folder: Path, version: str, behavior: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "helper.py").write_text(
        "def behavior():\n"
        f"    return {behavior!r}\n",
        encoding="utf-8",
    )
    (folder / "__init__.py").write_text(
        "from PluginCore.base import Plugin\n"
        "from .helper import behavior\n"
        "\n"
        "class HotReloadDemo(Plugin):\n"
        '    PLUGIN_NAME = "hotreloaddemo"\n'
        f"    PLUGIN_VERSION = {version!r}\n"
        '    SUPPORTED_CMDLETS = frozenset({"search-file"})\n'
        "\n"
        "    def probe_url(self, url):\n"
        "        return {\"behavior\": behavior(), \"version\": self.PLUGIN_VERSION}\n",
        encoding="utf-8",
    )


def _snapshot():
    cls = get_plugin_class("hotreloaddemo")
    assert cls is not None
    plugin = get_plugin("hotreloaddemo", {})
    assert plugin is not None
    data = plugin.probe_url("https://example.test/item")
    return str(cls.PLUGIN_VERSION), str(data.get("behavior")), str(data.get("version"))


@pytest.fixture()
def installed_demo():
    plugin_dir = Path(__file__).resolve().parents[1] / "plugins" / "hotreloaddemo"
    if plugin_dir.exists():
        shutil.rmtree(plugin_dir)
    _write_multi_file_plugin(plugin_dir, "1.0.0", "old-helper")
    importlib.invalidate_caches()
    refresh_local_plugin("hotreloaddemo")
    try:
        yield plugin_dir
    finally:
        if plugin_dir.exists():
            shutil.rmtree(plugin_dir)
        for mod in list(sys.modules):
            if mod == "plugins.hotreloaddemo" or mod.startswith("plugins.hotreloaddemo."):
                sys.modules.pop(mod, None)
        try:
            REGISTRY.unregister("hotreloaddemo")
        except Exception:
            pass


def test_refresh_local_plugin_reloads_init_and_submodule(installed_demo: Path):
    assert _snapshot() == ("1.0.0", "old-helper", "1.0.0")
    assert "plugins.hotreloaddemo.helper" in sys.modules
    unrelated = sys.modules.get("plugins.archiveorg.ia") or sys.modules.get("json")

    _write_multi_file_plugin(installed_demo, "1.0.2", "new-helper")
    assert refresh_local_plugin("hotreloaddemo") is True

    assert _snapshot() == ("1.0.2", "new-helper", "1.0.2")
    if unrelated is not None:
        assert sys.modules.get(getattr(unrelated, "__name__", "")) is unrelated


def test_catalog_update_and_update_all_reload_submodules(installed_demo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert _snapshot()[1] == "old-helper"
    catalog = tmp_path / "catalog"
    _write_multi_file_plugin(catalog / "hotreloaddemo", "1.0.2", "catalog-helper")
    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed_demo.parent)
    monkeypatch.setattr(source, "_local_dlc_plugin_dir", lambda name: None)
    monkeypatch.setattr(source, "sync_plugin_source", lambda config=None, refresh=False: catalog)
    monkeypatch.setattr(
        source,
        "install_plugin_dependencies",
        lambda dest, progress=None: {"ok": True, "detail": "", "requirements": ["demo-dep"]},
    )

    rows = source.install_from_catalog(["hotreloaddemo"], {}, source_root=catalog)
    assert rows and rows[0]["ok"], rows
    assert rows[0]["status"] == "updated"
    assert _snapshot() == ("1.0.2", "catalog-helper", "1.0.2")

    # Update all goes through the GUI worker, which also calls refresh_discovered_plugins.
    _write_multi_file_plugin(catalog / "hotreloaddemo", "1.0.3", "update-all-helper")
    rows = source.install_from_catalog(["hotreloaddemo"], {}, source_root=catalog, force=True)
    assert rows and rows[0]["status"] == "updated", rows
    refresh_discovered_plugins()
    assert _snapshot() == ("1.0.3", "update-all-helper", "1.0.3")


def test_local_folder_install_reloads_submodules(installed_demo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "hotreloaddemo"
    _write_multi_file_plugin(src, "2.0.0", "local-helper")
    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed_demo.parent)
    monkeypatch.setattr(
        source,
        "install_plugin_dependencies",
        lambda dest, progress=None: {"ok": True, "detail": ""},
    )
    row = source.install_local_plugin_folder(src, force=True)
    assert row["ok"], row
    assert _snapshot() == ("2.0.0", "local-helper", "2.0.0")
