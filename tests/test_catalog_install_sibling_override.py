"""Catalog installs must come from the configured source, not a sibling checkout.

install_from_catalog() used to silently swap in ../Medeia-Macina-Plugin/<name>
when that sibling folder differed from the configured plugin source, while
available_plugins() kept comparing the installed copy against the configured
source. The result was a plugin (e.g. alldebrid) that always showed an update
and never stopped showing one after updating, even at the same version.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from PluginCore import source


def _write_plugin(folder: Path, name: str, marker: str) -> Path:
    target = folder / name
    target.mkdir(parents=True, exist_ok=True)
    (target / "__init__.py").write_text(
        f'PLUGIN_NAME = "{name}"\nPLUGIN_VERSION = "1.0.0"\nSOURCE = "{marker}"\n',
        encoding="utf-8",
    )
    (target / f"{name}.json").write_text(f'{{"source": "{marker}"}}\n', encoding="utf-8")
    return target


@pytest.fixture()
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    # <tmp>/api is the API repo root, so <tmp>/Medeia-Macina-Plugin is the sibling checkout.
    api_root = tmp_path / "api"
    installed = api_root / "plugins"
    installed.mkdir(parents=True)
    catalog = tmp_path / "plugin-source"  # configured source (e.g. .plugin-source clone)
    catalog.mkdir()
    sibling_root = tmp_path / "Medeia-Macina-Plugin"
    sibling_root.mkdir()

    monkeypatch.setattr("PluginCore.registry._repo_root", lambda: api_root)
    monkeypatch.setattr(source, "install_plugins_dir", lambda: installed)
    monkeypatch.setattr(source, "sync_plugin_source", lambda config=None, refresh=False: catalog)
    monkeypatch.setattr(
        source,
        "install_plugin_dependencies",
        lambda dest, progress=None: {"ok": True, "detail": "", "requirements": []},
    )
    monkeypatch.setattr(
        source,
        "prefetch_plugin_dependencies",
        source.prefetch_plugin_dependencies,
    )
    return {"installed": installed, "catalog": catalog, "sibling": sibling_root}


def test_catalog_install_ignores_differing_sibling_checkout(layout, monkeypatch):
    catalog_copy = _write_plugin(layout["catalog"], "alldebrid", "catalog")
    sibling_copy = _write_plugin(layout["sibling"], "alldebrid", "sibling")
    dest = layout["installed"] / "alldebrid"
    shutil.copytree(catalog_copy, dest)
    (dest / "__init__.py").write_text(
        'PLUGIN_NAME = "alldebrid"\nPLUGIN_VERSION = "1.0.0"\nSOURCE = "old"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("PluginCore.lifecycle.installed_plugin_keys", lambda: {"alldebrid"})

    rows = source.install_from_catalog(["alldebrid"], {}, source_root=layout["catalog"])
    assert rows and rows[0]["ok"], rows
    assert rows[0]["status"] == "updated", rows

    assert 'SOURCE = "catalog"' in (dest / "__init__.py").read_text(encoding="utf-8")
    assert (dest / "alldebrid.json").read_text(encoding="utf-8") == (catalog_copy / "alldebrid.json").read_text(encoding="utf-8")
    assert (dest / "alldebrid.json").read_text(encoding="utf-8") != (sibling_copy / "alldebrid.json").read_text(encoding="utf-8")
    assert rows[0]["source"] == str(layout["catalog"])

    after = {row["name"]: row for row in source.available_plugins({}, source_root=layout["catalog"])}
    assert after["alldebrid"]["update_available"] is False, after["alldebrid"]

    # Updating again is a no-op and still does not pull in the sibling copy.
    again = source.install_from_catalog(["alldebrid"], {}, source_root=layout["catalog"])
    assert again[0]["status"] == "current", again
    assert 'SOURCE = "catalog"' in (dest / "__init__.py").read_text(encoding="utf-8")


def test_prefetch_dependencies_reads_configured_source(layout, monkeypatch):
    _write_plugin(layout["catalog"], "alldebrid", "catalog")
    sibling = _write_plugin(layout["sibling"], "alldebrid", "sibling")
    (layout["catalog"] / "alldebrid" / "requirements.txt").write_text("catalog-dep\n", encoding="utf-8")
    (sibling / "requirements.txt").write_text("sibling-dep\n", encoding="utf-8")

    seen: list[str] = []

    import SYS.optional_deps as optional_deps

    monkeypatch.setattr(optional_deps, "missing_requirements", lambda reqs: list(reqs))

    def fake_pip(reqs):
        seen.extend(reqs)
        return True, ""

    monkeypatch.setattr(optional_deps, "_pip_install", fake_pip)

    source.prefetch_plugin_dependencies(["alldebrid"], {}, source_root=layout["catalog"])
    assert "catalog-dep" in seen, seen
    assert "sibling-dep" not in seen, seen
