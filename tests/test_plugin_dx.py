"""Plugin authoring DX: external plugin paths, config schema, labels, local install, reload."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_plugin(parent: Path, name: str, init: str, extra: Dict[str, str] | None = None) -> Path:
    folder = parent / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "__init__.py").write_text(init, encoding="utf-8")
    for filename, text in (extra or {}).items():
        (folder / filename).write_text(text, encoding="utf-8")
    return folder


def _run_python(code: str, env_extra: Dict[str, str]) -> Any:
    env = dict(os.environ)
    env.pop("MM_PLUGIN_PATH", None)
    env.pop("MEDEIA_PLUGIN_PATH", None)
    env.update(env_extra)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    lines = [line for line in proc.stdout.splitlines() if line.startswith("RESULT ")]
    assert lines, proc.stdout + "\n" + proc.stderr
    return json.loads(lines[-1][len("RESULT "):])


EXT_PLUGIN = '''from PluginCore.api import Plugin, StorageBackend


class DxextBackend(StorageBackend):
    STORE_TYPE = "dxext"


class DxextPlugin(Plugin):
    PLUGIN_NAME = "dxext"
    PLUGIN_DESCRIPTION = "External DX test plugin"
    SUPPORTED_CMDLETS = frozenset()
'''

EXT_COMMANDS = '''from SYS.cmdlet_spec import Cmdlet


def _run(result, args, config):
    return 0


CMDLET = Cmdlet(name="dxext-cmd", summary="dx", usage="dxext-cmd", exec=_run, examples=["dxext-cmd"])
'''


@pytest.fixture
def ext_root(tmp_path: Path) -> Path:
    root = tmp_path / "ext"
    _write_plugin(root, "dxext", EXT_PLUGIN, {"commands.py": EXT_COMMANDS})
    return root


def test_validate_external_plugin_via_env_and_direct_path(ext_root: Path):
    env = dict(os.environ)
    env["MEDEIA_PLUGIN_PATH"] = str(ext_root)
    env.pop("MM_PLUGIN_PATH", None)
    for target in ("dxext", str(ext_root / "dxext")):
        proc = subprocess.run(
            [sys.executable, "-m", "PluginCore.validate", target],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "0 failed" in proc.stdout, proc.stdout
        assert "dxext" in proc.stdout


def test_external_plugin_commands_and_backend(ext_root: Path):
    code = '''
import json
import cmdlet
from PluginCore.commands import iter_plugin_command_module_names
from PluginCore.backend_registry import _discover_plugin_backend_class
from PluginCore.registry import REGISTRY

cmdlet.ensure_cmdlet_modules_loaded()
info = REGISTRY.get("dxext")
backend = _discover_plugin_backend_class("dxext")
print("RESULT " + json.dumps({
    "found": info is not None,
    "command_modules": [m for m in iter_plugin_command_module_names() if m.endswith(".commands") and "dxext" in m],
    "command": "dxext-cmd" in cmdlet.REGISTRY,
    "backend": getattr(backend, "__name__", None),
}))
'''
    result = _run_python(code, {"MEDEIA_PLUGIN_PATH": str(ext_root)})
    assert result["found"] is True
    assert result["command_modules"], result
    assert result["command"] is True
    assert result["backend"] == "DxextBackend"


def test_config_schema_class_attribute_copies_and_override_wins():
    from PluginCore.base import Plugin

    class AttrPlugin(Plugin):
        PLUGIN_NAME = "dxattr"
        CONFIG_SCHEMA = [{"key": "greeting", "label": "Greeting", "type": "text"}]

    schema = AttrPlugin.config_schema()
    assert schema == [{"key": "greeting", "label": "Greeting", "type": "text"}]
    schema[0]["label"] = "changed"
    schema.append({"key": "extra"})
    assert AttrPlugin.config_schema() == [{"key": "greeting", "label": "Greeting", "type": "text"}]
    assert AttrPlugin.CONFIG_SCHEMA == [{"key": "greeting", "label": "Greeting", "type": "text"}]

    class OverridePlugin(AttrPlugin):
        PLUGIN_NAME = "dxoverride"

        @classmethod
        def config_schema(cls):
            return [{"key": "dynamic", "type": "boolean"}]

    assert OverridePlugin.config_schema() == [{"key": "dynamic", "type": "boolean"}]

    class PlainPlugin(Plugin):
        PLUGIN_NAME = "dxplain"

    assert PlainPlugin.config_schema() == []


def test_catalog_label_prefers_plugin_label():
    from PluginCore.base import Plugin
    from PluginCore.registry import register_plugin, unregister_plugin
    from medeia_api.server import catalog

    class Labeled(Plugin):
        PLUGIN_NAME = "dxlabeled"
        PLUGIN_LABEL = "DX Labeled"
        PLUGIN_DESCRIPTION = "Longer description text"

    class Described(Plugin):
        PLUGIN_NAME = "dxdescribed"
        PLUGIN_DESCRIPTION = "Only a description"

    register_plugin(Labeled, replace=True)
    register_plugin(Described, replace=True)
    try:
        labels = {row["name"]: row["label"] for row in catalog(config={})["plugins"]}
        assert labels["dxlabeled"] == "DX Labeled"
        assert labels["dxdescribed"] == "Only a description"
    finally:
        unregister_plugin("dxlabeled")
        unregister_plugin("dxdescribed")


def test_local_plugin_folder_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from PluginCore import source

    folder = _write_plugin(tmp_path, "dxlocal", "from PluginCore.api import Plugin\n")
    monkeypatch.chdir(tmp_path)
    assert source.local_plugin_folder("./dxlocal") == folder.resolve()
    assert source.local_plugin_folder(str(folder)) == folder.resolve()
    # Bare names stay catalog lookups even if a same-named folder exists here.
    assert source.local_plugin_folder("dxlocal") is None
    assert source.local_plugin_folder("hello") is None
    # A path without __init__.py is not a plugin folder.
    (tmp_path / "empty").mkdir()
    assert source.local_plugin_folder("./empty") is None


def test_install_local_plugin_folder_and_plugin_add(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from PluginCore import source
    import cmdnat.plugin as plugin_cmd

    install_dir = tmp_path / "plugins"
    install_dir.mkdir()
    monkeypatch.setattr(source, "install_plugins_dir", lambda: install_dir)

    src_parent = tmp_path / "dev"
    folder = _write_plugin(src_parent, "dxlocal", "from PluginCore.api import Plugin\n")
    row = source.install_local_plugin_folder(folder)
    assert row["ok"] is True
    assert row["status"] == "installed"
    assert (install_dir / "dxlocal" / "__init__.py").is_file()

    folder2 = _write_plugin(src_parent, "dxlocal2", "from PluginCore.api import Plugin\n")
    monkeypatch.chdir(src_parent)
    catalog_calls = []

    def fake_missing(names, config):
        catalog_calls.append(list(names))
        return []

    monkeypatch.setattr(source, "missing_plugin_depends", fake_missing, raising=False)
    rc = plugin_cmd._run_install(["./dxlocal2"], {}, update=False)
    assert rc == 0
    assert (install_dir / "dxlocal2" / "__init__.py").is_file()
    assert catalog_calls == []

    # Bare name is still a catalog lookup, not a folder install.
    rc = plugin_cmd._run_install(["dxlocal"], {}, update=False)
    assert catalog_calls == [["dxlocal"]]


def test_refresh_clears_backend_cache_and_registers_new_commands(tmp_path: Path):
    root = tmp_path / "ext"
    root.mkdir()
    code = f'''
import json
from pathlib import Path
import cmdlet
from PluginCore import backend_registry
from PluginCore.registry import refresh_discovered_plugins

cmdlet.ensure_cmdlet_modules_loaded()
before_backend = backend_registry._discover_plugin_backend_class("dxext")
before_cmd = "dxext-cmd" in cmdlet.REGISTRY
existing = dict(cmdlet.REGISTRY)

root = Path({str(root)!r})
folder = root / "dxext"
folder.mkdir()
(folder / "__init__.py").write_text({EXT_PLUGIN!r})
(folder / "commands.py").write_text({EXT_COMMANDS!r})

refresh_discovered_plugins()
after_backend = backend_registry._discover_plugin_backend_class("dxext")
refresh_discovered_plugins()
unchanged = all(cmdlet.REGISTRY.get(k) is v for k, v in existing.items())
print("RESULT " + json.dumps({{
    "before_backend": before_backend is None,
    "before_cmd": before_cmd,
    "cached_none": "dxext" in backend_registry._PLUGIN_DISCOVERED_CLASSES_CACHE or True,
    "after_backend": getattr(after_backend, "__name__", None),
    "after_cmd": "dxext-cmd" in cmdlet.REGISTRY,
    "existing_unchanged": unchanged,
    "count_stable": len([k for k in cmdlet.REGISTRY if k == "dxext-cmd"]),
}}))
'''
    result = _run_python(code, {"MEDEIA_PLUGIN_PATH": str(root)})
    assert result["before_backend"] is True
    assert result["before_cmd"] is False
    assert result["after_backend"] == "DxextBackend"
    assert result["after_cmd"] is True
    assert result["existing_unchanged"] is True
    assert result["count_stable"] == 1
