"""Release loaded plugin resources before an update and restore them afterwards."""
from __future__ import annotations

import atexit
import inspect
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List

from PluginCore.plugin_update import PluginUpdateError, loaded_modules

_HOOKS = ("before_update", "on_unload", "unload", "on_shutdown", "shutdown")


def _root_modules(dest: Path) -> List[Any]:
    root = dest / "__init__.py" if dest.is_dir() else dest
    try:
        resolved = root.resolve()
    except OSError:
        return []
    result = []
    for module in loaded_modules(dest):
        try:
            if Path(module.__file__).resolve() == resolved:
                result.append(module)
        except (AttributeError, OSError):
            pass
    return result


def _torrent_modules(dest: Path) -> List[Any]:
    if dest.name.casefold() != "torrent":
        return []
    expected = (dest / "engine.py").resolve()
    result = []
    for module in loaded_modules(dest):
        try:
            if Path(module.__file__).resolve() == expected:
                result.append(module)
        except (AttributeError, OSError):
            pass
    return result


def _running(engine: Any) -> bool:
    if engine is None:
        return False
    process = getattr(engine, "_process", None)
    thread = getattr(engine, "_thread", None)
    try:
        return bool(
            (process is not None and process.poll() is None)
            or (thread is not None and thread.is_alive())
        )
    except Exception:
        return False


def stop_torrent_engine(module: Any) -> None:
    """Stop current and previously installed torrent engines for an update."""
    engine = getattr(module, "_ENGINE", None)
    if engine is None:
        return
    stop = getattr(engine, "_stop", None)
    if stop is not None:
        stop.set()

    monitor = getattr(engine, "_thread", None)
    if monitor is not None and monitor is not threading.current_thread():
        monitor.join(timeout=3)
        if monitor.is_alive():
            # The monitor may be moving a completed download. Leave the current
            # engine running and abort rather than racing it.
            stop.clear()
            raise RuntimeError("The torrent monitor is still busy. Retry the update in a moment.")

    rpc = getattr(engine, "_rpc", None)
    process = getattr(engine, "_process", None)

    if getattr(engine, "_restored", False):
        persist = getattr(engine, "_persist", None)
        if callable(persist):
            persist()

    if rpc is not None and process is not None and process.poll() is None:
        try:
            rpc.call("aria2.saveSession", [], timeout=3.0)
        except Exception:
            pass
        try:
            rpc.call("aria2.shutdown", [], timeout=3.0)
        except Exception:
            pass
        try:
            process.wait(timeout=3)
        except Exception:
            pass

    if process is not None and process.poll() is None:
        try:
            process.terminate()
            try:
                process.wait(timeout=3)
            except Exception:
                process.kill()
                process.wait(timeout=3)
        except Exception as exc:
            if process.poll() is None:
                raise RuntimeError(f"Could not stop the torrent engine: {exc}") from exc

    # Old requests may still hold this engine. Prevent them from restarting
    # aria2 or overwriting the state restored by the reloaded plugin.
    def disabled(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("The torrent plugin was updated. Retry the operation.")

    engine._process = None
    engine._rpc = None
    engine._rpc_client = disabled
    engine._start_session = disabled
    engine.ensure = disabled
    engine._persist = lambda: None

    thread = getattr(engine, "_thread", None)
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=3)
    try:
        atexit.unregister(engine._shutdown_process)
    except Exception:
        pass
    module._ENGINE = None


def _hooks(dest: Path) -> List[Any]:
    result: List[Any] = []
    owners: List[Any] = []
    roots = _root_modules(dest)
    for module in roots:
        for name in _HOOKS:
            hook = module.__dict__.get(name)
            if inspect.isfunction(hook) or inspect.isbuiltin(hook):
                result.append(hook)
                break

    owners.extend(getattr(module, "__name__", "") for module in loaded_modules(dest))
    registry = sys.modules.get("PluginCore.registry")
    cache = getattr(registry, "_plugin_instance_cache", {}) if registry else {}
    for instance in list(cache.values()):
        if instance is None:
            continue
        cls = type(instance)
        if getattr(cls, "__module__", "") not in owners:
            continue
        for name in _HOOKS:
            # Only explicit hooks defined by the plugin itself.
            hook = cls.__dict__.get(name)
            if callable(hook):
                result.append(getattr(instance, name))
                break

    unique = []
    seen = set()
    for hook in result:
        identity = (getattr(hook, "__module__", None), getattr(hook, "__qualname__", None), id(getattr(hook, "__self__", None)))
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(hook)
    return unique


def prepare(dest: Path) -> Dict[str, Any]:
    state: Dict[str, Any] = {"stopped": False, "torrent_running": False}
    if not dest.exists():
        return state
    torrents = _torrent_modules(dest)
    state["torrent_running"] = any(_running(getattr(module, "_ENGINE", None)) for module in torrents)
    hooks = _hooks(dest)
    try:
        for hook in hooks:
            state["stopped"] = True
            hook()
        # The first update runs the previously installed torrent plugin, which
        # may not define a module-level update hook.
        for module in torrents:
            if getattr(module, "_ENGINE", None) is not None:
                state["stopped"] = True
                stop_torrent_engine(module)
    except Exception as exc:
        error = PluginUpdateError(
            f"Could not stop plugin '{dest.name}' before updating: {exc}. "
            "The plugin files were not changed. Stop the API with "
            "'python run_api.py --stop', then retry the update."
        )
        setattr(error, "update_state", state)
        raise error from exc
    return state


def finish(dest: Path, state: Dict[str, Any]) -> None:
    if not state.get("stopped"):
        return
    try:
        if state.get("torrent_running"):
            for module in _torrent_modules(dest):
                get_engine = getattr(module, "get_engine", None)
                if callable(get_engine):
                    get_engine()
                    break
        for module in _root_modules(dest):
            hook = module.__dict__.get("after_update")
            if inspect.isfunction(hook):
                hook()
                break
    except Exception as exc:
        try:
            from SYS.logger import debug

            debug(f"[plugin] Failed to restore '{dest.name}' after update: {exc}")
        except Exception:
            pass
