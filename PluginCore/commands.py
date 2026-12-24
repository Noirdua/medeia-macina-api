from __future__ import annotations

import importlib.util
from importlib import import_module
import pkgutil
from typing import Any, Callable, Dict, Iterable, Sequence


CmdletFn = Callable[[Any, Sequence[str], Dict[str, Any]], int]


def iter_command_objects(module: Any) -> list[Any]:
    objects: list[Any] = []

    many = getattr(module, "COMMANDS", None)
    if isinstance(many, (list, tuple)):
        for item in many:
            if item is not None:
                objects.append(item)

    single = getattr(module, "COMMAND", None)
    if single is not None:
        objects.append(single)

    legacy = getattr(module, "CMDLET", None)
    if legacy is not None:
        objects.append(legacy)

    deduped: list[Any] = []
    seen: set[int] = set()
    for item in objects:
        marker = id(item)
        if marker in seen:
            continue
        seen.add(marker)
        deduped.append(item)
    return deduped


def get_primary_command_object(module: Any) -> Any:
    commands = iter_command_objects(module)
    return commands[0] if commands else None


def _register_command_object(
    cmdlet_obj: Any,
    registry: Dict[str, CmdletFn],
    *,
    skip_existing: bool = False,
) -> None:
    run_fn = getattr(cmdlet_obj, "exec", None) if hasattr(cmdlet_obj, "exec") else None
    if not callable(run_fn):
        return

    def _put(key: str) -> None:
        # On refresh, never replace a command that is already registered.
        if skip_existing and key in registry:
            return
        registry[key] = run_fn

    name = getattr(cmdlet_obj, "name", None)
    if name:
        _put(str(name).replace("_", "-").lower())

    aliases: list[str] = []
    if hasattr(cmdlet_obj, "alias") and getattr(cmdlet_obj, "alias"):
        aliases.extend(getattr(cmdlet_obj, "alias") or [])
    if hasattr(cmdlet_obj, "aliases") and getattr(cmdlet_obj, "aliases"):
        aliases.extend(getattr(cmdlet_obj, "aliases") or [])

    for alias in aliases:
        text = str(alias or "").strip()
        if text:
            _put(text.replace("_", "-").lower())


def iter_plugin_command_module_names() -> list[str]:
    try:
        package = import_module("plugins")
    except Exception:
        return []

    package_path = getattr(package, "__path__", None)
    if not package_path:
        return []

    module_names: list[str] = []
    seen: set[str] = set()
    for _, module_name, is_package in pkgutil.iter_modules(package_path):
        if not is_package or module_name.startswith("_"):
            continue
        commands_module = f"plugins.{module_name}.commands"
        try:
            if importlib.util.find_spec(commands_module) is None:
                continue
        except Exception:
            continue
        if commands_module in seen:
            continue
        seen.add(commands_module)
        module_names.append(commands_module)
    for commands_module in _iter_external_plugin_command_module_names():
        if commands_module in seen:
            continue
        seen.add(commands_module)
        module_names.append(commands_module)
    return module_names


def _iter_external_plugin_command_module_names() -> list[str]:
    """``commands`` modules of plugins loaded from MEDEIA_PLUGIN_PATH / MM_PLUGIN_PATH.

    External plugin packages are imported by the plugin registry under a
    synthetic package name, so their ``commands.py`` is addressed as
    ``<synthetic package>.commands`` (relative imports keep working).
    """
    try:
        from PluginCore import registry as plugin_registry
    except Exception:
        return []

    try:
        plugin_registry.REGISTRY.discover()
    except Exception:
        pass

    import sys

    module_names: list[str] = []
    try:
        plugin_dirs = plugin_registry._iter_external_plugin_dirs()
    except Exception:
        return []
    for plugin_dir in plugin_dirs:
        try:
            if plugin_registry.REGISTRY._is_builtin_package_dir(plugin_dir):
                continue
            entries = plugin_registry._iter_external_plugin_entries(plugin_dir)
        except Exception:
            continue
        for module_name, module_path, is_package in entries:
            if not is_package:
                continue
            try:
                if not (module_path.parent / "commands.py").is_file():
                    continue
            except Exception:
                continue
            if module_name not in sys.modules:
                # The registry could not load this plugin (for example an
                # unsupported PLUGIN_API_VERSION); skip its commands too.
                continue
            module_names.append(f"{module_name}.commands")
    return module_names


def register_plugin_commands(
    registry: Dict[str, CmdletFn],
    *,
    skip_existing: bool = False,
) -> None:
    """Register commands from plugin ``commands.py`` modules.

    With ``skip_existing=True`` (used when refreshing), command names and
    aliases that are already registered are left untouched.
    """
    for module_name in iter_plugin_command_module_names():
        try:
            module = import_module(module_name)
            for cmdlet_obj in iter_command_objects(module):
                _register_command_object(cmdlet_obj, registry, skip_existing=skip_existing)
        except Exception as exc:
            import sys

            print(
                f"Error importing plugin command '{module_name}': {exc}",
                file=sys.stderr,
            )
            continue