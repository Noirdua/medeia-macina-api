"""Plugin/API configuration catalog, save, and install helpers."""

from __future__ import annotations

import copy
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import API_CONFIG_SCHEMA


_PLUGIN_INSTALL_LOCK = threading.Lock()
_PLUGIN_INSTALL_STATE: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "completed": 0,
    "current": "",
    "phase": "",
    "results": [],
    "available": [],
    "plugins": [],
    "error": "",
    "install_ok": True,
    "started": 0.0,
    "finished": 0.0,
}


def _call_refresh_handler_settings() -> Dict[str, Any]:
    try:
        from medeia_api import server as _server
        return _server._refresh_handler_settings()
    except Exception:
        return {}


_SENSITIVE_CONFIG_KEYS = {
    "api",
    "api_key",
    "password",
    "token",
    "access_token",
    "secret_key",
}


def _config_case_get(mapping: Any, key: str, default: Any = None) -> Any:
    if not isinstance(mapping, dict):
        return default
    wanted = str(key or "").strip().lower()
    for existing, value in mapping.items():
        if str(existing or "").strip().lower() == wanted:
            return value
    return default


def _config_case_set(mapping: Dict[str, Any], key: str, value: Any) -> None:
    wanted = str(key or "").strip().lower()
    for existing in list(mapping.keys()):
        if str(existing or "").strip().lower() == wanted:
            mapping[existing] = value
            return
    mapping[key] = value


def _schema_field_is_secret(field: Dict[str, Any]) -> bool:
    key = str(field.get("key") or "").strip().lower()
    kind = str(field.get("type") or "").strip().lower()
    return bool(field.get("secret")) or kind == "secret" or key in _SENSITIVE_CONFIG_KEYS


def _plugin_config_names(info: Any) -> List[str]:
    cls = info.plugin_class
    names = [str(info.canonical_name or "").strip()]
    names.append(str(getattr(cls, "PLUGIN_NAME", "") or "").strip())
    names.extend(str(alias or "").strip() for alias in (getattr(cls, "PLUGIN_ALIASES", ()) or ()))
    names.extend(str(alias or "").strip() for alias in (getattr(info, "alias_names", ()) or ()))
    seen = set()
    result = []
    for name in names:
        low = name.lower()
        if not name or low in seen:
            continue
        seen.add(low)
        result.append(name)
    return result


def _plugin_config_block(plugin_section: Dict[str, Any], names: List[str]) -> Tuple[Optional[str], Dict[str, Any]]:
    folded = {str(key).lower(): key for key in plugin_section.keys()}
    for name in names:
        key = folded.get(name.lower())
        if key is not None and isinstance(plugin_section.get(key), dict):
            return key, dict(plugin_section[key])
    for name in names:
        key = folded.get(name.lower())
        if key is not None:
            return key, {}
    return None, {}


def _json_schema(schema: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fields: List[Dict[str, Any]] = []
    for field in schema or []:
        if not isinstance(field, dict):
            continue
        cleaned: Dict[str, Any] = {}
        for key in (
            "key", "label", "type", "default", "required", "secret",
            "choices", "placeholder", "help", "group",
        ):
            if key not in field or field.get(key) is None:
                continue
            value = field[key]
            if key == "choices":
                if isinstance(value, (list, tuple)):
                    cleaned[key] = [
                        str(item) for item in value
                        if isinstance(item, (str, int, float, bool))
                    ]
                elif isinstance(value, (str, int, float, bool)):
                    cleaned[key] = [str(value)]
                continue
            if key == "default" and not isinstance(value, (str, int, float, bool, list, dict)):
                continue
            if isinstance(value, (str, int, float, bool)):
                cleaned[key] = value
            elif key == "default" and isinstance(value, list):
                cleaned[key] = [str(item) for item in value]
        fields.append(cleaned)
    return fields


def _plugin_config_entry(info: Any, config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from SYS.plugin_config import get_plugin_schema
    from SYS.config import normalize_multi_instance_plugin_block

    name = str(info.canonical_name or "").strip()
    schema = _json_schema(get_plugin_schema(name))
    if not name or not schema:
        return None
    multi = bool(getattr(info, "is_multi_instance", False))
    plugin_section = config.get("plugin") if isinstance(config, dict) else {}
    if not isinstance(plugin_section, dict):
        plugin_section = {}
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    label = name
    helper = ""
    description = str(getattr(info.plugin_class, "PLUGIN_DESCRIPTION", "") or "")
    # Version of the locally installed plugin (never the catalog/GitHub version).
    installed_version = str(getattr(info.plugin_class, "PLUGIN_VERSION", "") or "").strip()
    auth_info: Optional[Dict[str, Any]] = None
    try:
        plugin_obj = info.plugin_class(config)
        label = str(getattr(plugin_obj, "label", label) or label)
        helper_fn = getattr(plugin_obj, "config_helper_text", None)
        if callable(helper_fn):
            helper = str(helper_fn() or "")
        status_fn = getattr(plugin_obj, "session_status", None)
        if callable(status_fn):
            auth_status = status_fn()
            if isinstance(auth_status, dict):
                auth_info = {
                    "kind": str(getattr(info.plugin_class, "PLUGIN_AUTH_KIND", "") or "generic"),
                    "status": auth_status,
                }
    except Exception:
        pass

    def values_from(source: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, bool]]:
        values: Dict[str, Any] = {}
        secret_set: Dict[str, bool] = {}
        for field in schema:
            key = str(field.get("key") or "")
            raw = _config_case_get(source, key, None)
            if raw is None:
                raw = field.get("default", "")
            if _schema_field_is_secret(field):
                secret_set[key] = bool(raw not in (None, ""))
                values[key] = ""
            else:
                values[key] = raw if raw is not None else ""
        return values, secret_set

    if multi:
        schema_keys = {str(field.get("key") or "").strip().lower() for field in schema}
        try:
            normalized = normalize_multi_instance_plugin_block(name, raw_block, schema_keys=schema_keys)
        except Exception:
            normalized = {}
        instances = []
        for instance_name in sorted(normalized, key=lambda value: str(value).lower()):
            source = normalized.get(instance_name)
            if not isinstance(source, dict):
                continue
            values, secret_set = values_from(source)
            instances.append({
                "name": str(instance_name),
                "values": values,
                "secret_set": secret_set,
            })
        return {
            "name": name,
            "label": label,
            "description": description,
            "helper": helper,
            "multi_instance": True,
            "schema": schema,
            "instances": instances,
            "config_key": str(block_key or ""),
            "auth": auth_info,
            "version": installed_version,
        }
    values, secret_set = values_from(raw_block)
    return {
        "name": name,
        "label": label,
        "description": description,
        "helper": helper,
        "multi_instance": False,
        "schema": schema,
        "values": values,
        "secret_set": secret_set,
        "config_key": str(block_key or ""),
        "auth": auth_info,
        "version": installed_version,
    }


def _api_config_entry(config: Dict[str, Any]) -> Dict[str, Any]:
    schema = _json_schema(list(API_CONFIG_SCHEMA))
    plugin_section = config.get("plugin") if isinstance(config, dict) else {}
    if not isinstance(plugin_section, dict):
        plugin_section = {}
    block_key = None
    raw_block: Dict[str, Any] = {}
    for key, value in plugin_section.items():
        if str(key).lower() == "api" and isinstance(value, dict):
            block_key = key
            raw_block = dict(value)
            break
    values: Dict[str, Any] = {}
    secret_set: Dict[str, bool] = {}
    for field in schema:
        key = str(field.get("key") or "")
        raw = _config_case_get(raw_block, key, None)
        if raw is None:
            raw = field.get("default", "")
        if _schema_field_is_secret(field):
            secret_set[key] = bool(raw not in (None, ""))
            values[key] = ""
        else:
            values[key] = raw if raw is not None else ""
    return {
        "name": "api",
        "label": "Medeia API",
        "description": "HTTP API service for Medeia-Macina (always enabled as the core service).",
        "helper": "Host and port changes need an API restart. Plugin-specific instances are configured in each plugin, not here.",
        "multi_instance": False,
        "schema": schema,
        "values": values,
        "secret_set": secret_set,
        "config_key": str(block_key or ""),
    }


def _save_api_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config, save_config

    action = str(body.get("action") or "save").strip().lower()
    if action != "save":
        raise ValueError("The API plugin does not use instances.")
    schema_by_key = {str(field.get("key") or "").strip().lower(): field for field in API_CONFIG_SCHEMA}
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    block_key = None
    for key in plugin_section.keys():
        if str(key).lower() == "api":
            block_key = key
            break
    block = plugin_section.get(block_key) if block_key is not None else {}
    if not isinstance(block, dict):
        block = {}
    for raw_key, raw_value in values.items():
        field = schema_by_key.get(str(raw_key or "").strip().lower())
        if not field:
            continue
        key = str(field.get("key") or "")
        if _schema_field_is_secret(field):
            if raw_value is not None and str(raw_value) != "":
                _config_case_set(block, key, str(raw_value))
            continue
        kind = str(field.get("type") or "text").strip().lower()
        if kind == "bool":
            value: Any = raw_value if isinstance(raw_value, bool) else str(raw_value or "").strip().lower() in {"1", "true", "yes", "on"}
        elif kind == "int":
            try:
                value = int(raw_value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field.get('label') or key} must be a whole number.") from exc
        else:
            value = "" if raw_value is None else str(raw_value)
        _config_case_set(block, key, value)
    plugin_section[block_key or "api"] = block
    save_config(config)
    _call_refresh_handler_settings()
    return {"ok": True, "plugin": _api_config_entry(load_config())}


def plugin_source_info() -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.source import plugin_source_branch, plugin_source_url

    config = load_config()
    return {
        "ok": True,
        "source": plugin_source_url(config),
        "branch": plugin_source_branch(config),
    }


def _apply_plugin_source_fields(config: Dict[str, Any], body: Dict[str, Any]) -> bool:
    from SYS.config import save_config

    changed = False
    if "source" in body:
        config["plugin_source"] = str(body.get("source") or "").strip()
        changed = True
    if "branch" in body:
        branch = str(body.get("branch") or "").strip()
        config["plugin_source_branch"] = branch or "main"
        changed = True
    if changed:
        save_config(config)
    return changed


def save_plugin_source(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config

    config = load_config()
    _apply_plugin_source_fields(config, body)
    return plugin_source_info()


def available_plugin_catalog(body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.source import available_plugins

    body = body if isinstance(body, dict) else {}
    config = load_config()
    _apply_plugin_source_fields(config, body)
    config = load_config()
    # Explicit "Load plugins" (refresh=true) always contacts the remote; other
    # catalog reads reuse a sync from the last minute.
    refresh = str(body.get("refresh", "")).strip().lower() in {"1", "true", "yes", "on"} or body.get("refresh") is True
    rows = available_plugins(config, refresh=refresh)
    result = plugin_source_info()
    result["plugins"] = rows
    return result


def _plugin_install_update(**updates: Any) -> None:
    with _PLUGIN_INSTALL_LOCK:
        _PLUGIN_INSTALL_STATE.update(updates)


def plugin_install_status() -> Dict[str, Any]:
    import copy

    with _PLUGIN_INSTALL_LOCK:
        snapshot = copy.deepcopy(_PLUGIN_INSTALL_STATE)
    snapshot["ok"] = True
    return snapshot


def _plugin_install_worker(names: List[str], force: bool) -> None:
    import copy

    from SYS.config import load_config
    from PluginCore.source import (
        available_plugins,
        install_from_catalog,
        prefetch_plugin_dependencies,
        sync_plugin_source,
    )

    results: List[Dict[str, Any]] = []
    all_ok = True
    try:
        config = load_config()
        # Update/install uses the latest remote state.
        root = sync_plugin_source(config, refresh=True)
        _plugin_install_update(phase="Plugin repository synced.")
        if len(names) > 1:
            # Batch (e.g. "Update all"): install every missing Python
            # requirement once instead of running pip for each plugin.
            try:
                prefetch_plugin_dependencies(
                    list(names),
                    config,
                    source_root=root,
                    force=force,
                    progress=lambda message: _plugin_install_update(phase=str(message)),
                )
            except Exception:
                pass
        for index, name in enumerate(names):
            _plugin_install_update(current=name, phase=f"Installing {name}...", completed=index)

            def progress(message: str, _name: str = name) -> None:
                _plugin_install_update(current=_name, phase=str(message or f"Installing {_name}..."))

            try:
                rows = install_from_catalog(
                    [name],
                    config,
                    source_root=root,
                    force=force,
                    progress=progress,
                )
            except Exception as exc:
                rows = [
                    {
                        "name": name,
                        "ok": False,
                        "status": "fail",
                        "from": "",
                        "to": "",
                        "source": "",
                        "detail": str(exc),
                    }
                ]
            if not rows or not all(bool(row.get("ok")) for row in rows):
                all_ok = False
            results.extend(rows)
            try:
                from PluginCore.registry import refresh_discovered_plugins

                refresh_discovered_plugins()
            except Exception:
                pass
            _plugin_install_update(
                results=copy.deepcopy(results),
                completed=index + 1,
                phase=f"Finished {name}.",
            )
        try:
            # Reuse the copy synced at the start of this job (no second git fetch).
            available = available_plugins(config, source_root=root)
        except Exception:
            available = []
        try:
            plugins = plugin_config_catalog().get("plugins", [])
        except Exception:
            plugins = []
        _plugin_install_update(
            running=False,
            total=len(names),
            completed=len(names),
            current="",
            phase="Complete." if all_ok else "Finished with errors.",
            results=copy.deepcopy(results),
            available=copy.deepcopy(available),
            plugins=copy.deepcopy(plugins),
            install_ok=bool(all_ok),
            error="",
            finished=time.time(),
        )
    except Exception as exc:
        _plugin_install_update(
            running=False,
            current="",
            phase="Failed.",
            error=str(exc),
            results=copy.deepcopy(results),
            install_ok=False,
            finished=time.time(),
        )


def start_plugin_install(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config

    body = body if isinstance(body, dict) else {}
    raw_names = body.get("names")
    if isinstance(raw_names, str):
        raw_names = [raw_names]
    names: List[str] = []
    seen: set[str] = set()
    for item in raw_names if isinstance(raw_names, (list, tuple)) else []:
        name = str(item or "").strip()
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    if not names:
        raise ValueError("Choose at least one plugin to install.")
    if len(names) > 100:
        raise ValueError("Too many plugins requested at once.")
    config = load_config()
    _apply_plugin_source_fields(config, body)
    with _PLUGIN_INSTALL_LOCK:
        if _PLUGIN_INSTALL_STATE.get("running"):
            raise ValueError("Another plugin installation is already running.")
        _PLUGIN_INSTALL_STATE.clear()
        _PLUGIN_INSTALL_STATE.update({
            "running": True,
            "total": len(names),
            "completed": 0,
            "current": names[0],
            "phase": f"Starting installation for {names[0]}...",
            "results": [],
            "available": [],
            "plugins": [],
            "error": "",
            "install_ok": True,
            "started": time.time(),
            "finished": 0.0,
        })
        thread = threading.Thread(
            target=_plugin_install_worker,
            args=(list(names), bool(body.get("force"))),
            name="medeia-plugin-install",
            daemon=True,
        )
        thread.start()
    snapshot = plugin_install_status()
    snapshot["started_request"] = True
    return snapshot


def _test_api_plugin_config(values: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config

    config = load_config()
    entry = _api_config_entry(config)
    merged = dict(entry.get("values") or {})
    for raw_key, raw_value in values.items():
        key = str(raw_key or "").strip().lower()
        for existing in list(merged.keys()):
            if str(existing).strip().lower() == key:
                merged[existing] = raw_value
                break
        else:
            merged[key] = raw_value
    host = str(merged.get("host") or "").strip()
    port_raw = merged.get("port")
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        port = 0
    enabled = bool(merged.get("enabled"))
    errors = []
    if not host:
        errors.append("Host is required.")
    if port < 1 or port > 65535:
        errors.append("Port must be between 1 and 65535.")
    if not enabled:
        errors.append("API plugin is not enabled.")
    if errors:
        return {"ok": False, "plugin": "api", "status": "error", "detail": " ".join(errors)}
    return {
        "ok": True,
        "plugin": "api",
        "status": "ok",
        "detail": f"API settings look valid (http://{host}:{port}/status).",
    }


def test_plugin_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.registry import REGISTRY

    body = body if isinstance(body, dict) else {}
    plugin_name = str(body.get("plugin") or "").strip()
    if not plugin_name:
        raise ValueError("Plugin name is required.")
    instance = str(body.get("instance") or "").strip() or None
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    if plugin_name.lower() == "api":
        return _test_api_plugin_config(values)
    info = REGISTRY.get(plugin_name)
    if info is None:
        raise ValueError(f"Unknown plugin: {plugin_name}")
    try:
        plugin_obj = info.plugin_class(load_config())
        tester = getattr(plugin_obj, "test_connection", None)
        if callable(tester):
            try:
                result = tester(instance=instance, values=values)
            except TypeError:
                result = tester()
        else:
            result = plugin_obj.test_connection(instance=instance, values=values)
    except Exception as exc:
        result = {"ok": False, "detail": str(exc)}
    if isinstance(result, bool):
        result = {"ok": result}
    if not isinstance(result, dict):
        result = {"ok": False, "detail": str(result or "Connection test failed.")}
    normalized = dict(result)
    normalized["ok"] = bool(normalized.get("ok"))
    normalized.setdefault("plugin", str(info.canonical_name or plugin_name))
    normalized.setdefault("status", "ok" if normalized["ok"] else "error")
    normalized.setdefault("detail", "Connection successful." if normalized["ok"] else "Connection failed.")
    if instance:
        normalized.setdefault("instance", instance)
    return normalized


def plugin_config_catalog() -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.registry import REGISTRY

    config = load_config()
    entries = []
    for info in REGISTRY.iter_plugins():
        try:
            entry = _plugin_config_entry(info, config)
        except Exception:
            entry = None
        if entry:
            entries.append(entry)
    entries.append(_api_config_entry(config))
    entries.sort(key=lambda item: str(item.get("name") or "").lower())
    return {"ok": True, "plugins": entries}


def save_plugin_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import (
        load_config,
        normalize_multi_instance_plugin_block,
        save_config,
    )
    from SYS.plugin_config import get_plugin_schema
    from PluginCore.registry import REGISTRY

    action = str(body.get("action") or "save").strip().lower()
    if action not in {"save", "delete_instance"}:
        raise ValueError("Unknown plugin config action.")
    plugin_name = str(body.get("plugin") or "").strip()
    if not plugin_name:
        raise ValueError("Plugin name is required.")
    if plugin_name.lower() == "api":
        return _save_api_config(body)
    info = REGISTRY.get(plugin_name)
    if info is None:
        raise ValueError(f"Unknown plugin: {plugin_name}")
    schema = _json_schema(get_plugin_schema(info.canonical_name))
    if not schema:
        raise ValueError(f"Plugin '{info.canonical_name}' has no configurable settings.")
    schema_by_key = {str(field.get("key") or "").strip().lower(): field for field in schema}
    schema_keys = set(schema_by_key)
    multi = bool(getattr(info, "is_multi_instance", False))
    instance_name = str(body.get("instance") or "").strip()

    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    block_key = block_key or str(info.canonical_name).lower()
    if not isinstance(raw_block, dict):
        raw_block = {}

    if action == "delete_instance":
        if not multi:
            raise ValueError("This plugin does not use instances.")
        if not instance_name:
            raise ValueError("Instance name is required.")
        normalized = normalize_multi_instance_plugin_block(
            info.canonical_name, raw_block, schema_keys=schema_keys
        )
        existing_key = next(
            (key for key in normalized if str(key).lower() == instance_name.lower()),
            None,
        )
        if existing_key is None:
            raise ValueError(f"Instance '{instance_name}' was not found.")
        normalized.pop(existing_key, None)
        if normalized:
            plugin_section[block_key] = normalized
        else:
            plugin_section.pop(block_key, None)
        save_config(config)
        try:
            if str(info.canonical_name or "").lower() == "api":
                _call_refresh_handler_settings()
        except Exception:
            pass
        return {"ok": True, "plugin": _plugin_config_entry(info, load_config())}

    values = body.get("values") if isinstance(body.get("values"), dict) else {}

    def apply_values(target: Dict[str, Any]) -> None:
        for raw_key, raw_value in values.items():
            field = schema_by_key.get(str(raw_key or "").strip().lower())
            if not field:
                continue
            key = str(field.get("key") or "")
            if _schema_field_is_secret(field):
                if raw_value is None or str(raw_value) == "":
                    continue
                _config_case_set(target, key, str(raw_value))
                continue
            kind = str(field.get("type") or "text").strip().lower()
            if kind == "boolean":
                if isinstance(raw_value, bool):
                    value: Any = raw_value
                else:
                    value = str(raw_value or "").strip().lower() in {"1", "true", "yes", "on"}
            elif kind in {"integer", "int"}:
                if raw_value in (None, ""):
                    value = field.get("default", "") or ""
                else:
                    try:
                        value = int(raw_value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{field.get('label') or key} must be a whole number.") from exc
            elif kind == "float":
                if raw_value in (None, ""):
                    value = ""
                else:
                    try:
                        value = float(raw_value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{field.get('label') or key} must be a number.") from exc
            else:
                value = "" if raw_value is None else str(raw_value)
            if field.get("required") and (value is None or str(value).strip() == ""):
                raise ValueError(f"{field.get('label') or key} is required.")
            _config_case_set(target, key, value)

    if multi:
        if not instance_name:
            raise ValueError("Instance name is required.")
        normalized = normalize_multi_instance_plugin_block(
            info.canonical_name, raw_block, schema_keys=schema_keys
        )
        existing_key = next(
            (key for key in normalized if str(key).lower() == instance_name.lower()),
            None,
        )
        target_name = existing_key or instance_name
        target = dict(normalized.get(target_name) or {})
        apply_values(target)
        if _config_case_get(target, "NAME") in (None, ""):
            _config_case_set(target, "NAME", target_name)
        normalized[target_name] = target
        plugin_section[block_key] = normalized
    else:
        target = dict(raw_block)
        apply_values(target)
        plugin_section[block_key] = target

    save_config(config)
    try:
        if str(info.canonical_name or "").lower() == "api":
            _call_refresh_handler_settings()
    except Exception:
        pass
    return {"ok": True, "plugin": _plugin_config_entry(info, load_config())}


def update_api_token(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config, save_config

    raw_token = str(body.get("token") or "").strip()
    if "\n" in raw_token or "\r" in raw_token:
        raise ValueError("Token must be a single line.")
    if len(raw_token) > 512:
        raise ValueError("Token is too long.")
    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    api_block = plugin_section.get("api")
    if not isinstance(api_block, dict):
        api_block = {}
    _config_case_set(api_block, "token", raw_token)
    plugin_section["api"] = api_block
    save_config(config)
    _call_refresh_handler_settings()
    return {"ok": True, "token": raw_token, "auth": bool(raw_token)}


def plugin_tools_catalog(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from PluginCore.registry import REGISTRY
    from SYS.config import load_config

    if config is None:
        config = load_config()
    tools: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for info in REGISTRY.iter_plugins():
        name = str(getattr(info, "canonical_name", "") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        cls = info.plugin_class
        specs = getattr(cls, "PLUGIN_TOOLS", ()) or ()
        if not specs:
            continue
        plugin_label = name
        try:
            plugin_obj = cls(config)
            plugin_label = str(getattr(plugin_obj, "label", name) or name)
        except Exception:
            pass
        for raw in specs:
            if not isinstance(raw, dict):
                continue
            tool_id = str(raw.get("id") or "").strip()
            if not tool_id:
                continue
            fields: List[Dict[str, Any]] = []
            for field in raw.get("fields") or ():
                if not isinstance(field, dict):
                    continue
                key = str(field.get("key") or "").strip()
                if not key:
                    continue
                fields.append({
                    "key": key,
                    "label": str(field.get("label") or key),
                    "type": str(field.get("type") or "text"),
                    "required": bool(field.get("required")),
                    "placeholder": str(field.get("placeholder") or ""),
                    "help": str(field.get("help") or ""),
                    "default": field.get("default", ""),
                    "choices": [str(c) for c in (field.get("choices") or [])],
                })
            extra: Dict[str, Any] = {}
            history_enabled = bool(raw.get("history"))
            history_entries: List[Dict[str, Any]] = []
            try:
                plugin_obj = cls(config)
                extra_fn = getattr(plugin_obj, "tool_extra", None)
                if callable(extra_fn):
                    extra_val = extra_fn(tool_id)
                    if isinstance(extra_val, dict):
                        extra = extra_val
                if history_enabled:
                    hist_fn = getattr(plugin_obj, "get_tool_history", None)
                    if callable(hist_fn):
                        hist_val = hist_fn(tool_id, 25)
                        if isinstance(hist_val, list):
                            history_entries = [item for item in hist_val if isinstance(item, dict)]
            except Exception:
                pass
            tool_entry: Dict[str, Any] = {
                "plugin": name,
                "plugin_label": plugin_label,
                "id": tool_id,
                "label": str(raw.get("label") or tool_id),
                "description": str(raw.get("description") or ""),
                "submit_label": str(raw.get("submit_label") or "Run"),
                "fields": fields,
                "history": history_enabled,
                "history_entries": history_entries,
            }
            ui_kind = str(raw.get("ui") or "").strip()
            if ui_kind:
                tool_entry["ui"] = ui_kind
            hosters = extra.get("hosters")
            if isinstance(hosters, list):
                tool_entry["hosters"] = [str(item) for item in hosters if str(item or '').strip()]
            tools.append(tool_entry)
    tools.sort(key=lambda item: (str(item.get("plugin_label") or "").lower(), str(item.get("label") or "").lower()))
    return {"ok": True, "tools": tools}


def plugin_unavailable_error(plugin_name: str, config: Optional[Dict[str, Any]] = None) -> str:
    """Explain why ``get_plugin(plugin_name)`` returned ``None``.

    ``get_plugin`` returns ``None`` both for plugins that are not installed and
    for installed plugins that fail ``validate()`` (for example a missing API
    key in ``plugins/<name>/secrets.json``). Only the former is an unknown
    plugin; the latter gets an actionable "not configured" message.
    """
    from PluginCore.registry import REGISTRY

    name = str(plugin_name or "").strip()
    try:
        info = REGISTRY.get(name)
    except Exception:
        info = None
    if info is None:
        return f"Unknown plugin: {name}"
    label = str(getattr(info, "canonical_name", "") or name)
    plugin_class = info.plugin_class
    try:
        missing_depends = [str(item) for item in (plugin_class.missing_plugin_depends() or []) if str(item)]
    except Exception:
        missing_depends = []
    if missing_depends:
        needed = ", ".join(missing_depends)
        return (
            f"Plugin '{label}' is installed but unavailable because it requires {needed}. "
            f"Install the missing dependency and try again."
        )
    missing: List[str] = []
    try:
        plugin_obj = plugin_class(config if isinstance(config, dict) else {})
        missing = [
            str(field.get("key") or "").strip()
            for field in (plugin_obj.missing_required_config() or [])
            if isinstance(field, dict) and str(field.get("key") or "").strip()
        ]
    except Exception:
        missing = []
    if missing:
        noun = "setting" if len(missing) == 1 else "settings"
        return (
            f"Plugin '{label}' is not configured (missing required {noun}: {', '.join(missing)}). "
            "Configure it in Plugin Settings."
        )
    return (
        f"Plugin '{label}' is installed but not configured. "
        "Check its settings/API key in Plugin Settings."
    )


def run_plugin_tool(body: Dict[str, Any]) -> Dict[str, Any]:
    from PluginCore.registry import get_plugin
    from SYS.config import load_config

    plugin_name = str((body or {}).get("plugin") or "").strip()
    tool_id = str((body or {}).get("tool") or "").strip()
    inputs = (body or {}).get("inputs") if isinstance((body or {}).get("inputs"), dict) else {}
    if not plugin_name or not tool_id:
        raise ValueError("Tool request needs plugin and tool ids.")
    config = load_config()
    plugin = get_plugin(plugin_name, config)
    if plugin is None:
        raise ValueError(plugin_unavailable_error(plugin_name, config))
    runner = getattr(plugin, "run_tool", None)
    if not callable(runner):
        raise ValueError(f"{plugin_name} does not provide tools.")
    result = runner(tool_id, inputs)
    if not isinstance(result, dict):
        result = {"message": str(result)}
    result.setdefault("ok", True)
    result.setdefault("tool", tool_id)
    result.setdefault("plugin", plugin_name)
    return result


def upload_target_fields(plugin_name: str, instance_name: str = "") -> Dict[str, Any]:
    from PluginCore.registry import get_plugin
    from SYS.config import load_config

    name = str(plugin_name or "").strip()
    instance = str(instance_name or "").strip()
    if not name:
        raise ValueError("Upload target request needs a plugin name.")
    config = load_config()
    plugin = get_plugin(name, config)
    if plugin is None:
        raise ValueError(plugin_unavailable_error(name, config))
    specs = getattr(plugin, "UPLOAD_TARGET_FIELDS", ()) or ()
    fields: List[Dict[str, Any]] = []
    for raw in specs:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or "").strip()
        if not key:
            continue
        choices: List[str] = [str(c) for c in (raw.get("choices") or [])]
        fields.append({
            "key": key,
            "label": str(raw.get("label") or key),
            "type": str(raw.get("type") or "text"),
            "required": bool(raw.get("required")),
            "placeholder": str(raw.get("placeholder") or ""),
            "help": str(raw.get("help") or ""),
            "default": raw.get("default", ""),
            "choices": choices,
        })
    if fields:
        try:
            options_fn = getattr(plugin, "upload_target_options", None)
            options = options_fn(instance or None) if callable(options_fn) else {}
            if isinstance(options, dict):
                for field in fields:
                    opts = options.get(field["key"])
                    if isinstance(opts, (list, tuple)):
                        merged = list(field.get("choices") or [])
                        for opt in opts:
                            text = str(opt or "").strip()
                            if text and text not in merged:
                                merged.append(text)
                        field["choices"] = merged
        except Exception:
            pass
    return {"ok": True, "plugin": name, "instance": instance, "fields": fields}


def _plugin_config_with_value_overrides(
    info: Any,
    schema: List[Dict[str, Any]],
    config: Dict[str, Any],
    instance: Optional[str],
    values: Dict[str, Any],
) -> Dict[str, Any]:
    import copy
    from SYS.config import normalize_multi_instance_plugin_block

    cfg = copy.deepcopy(config)
    plugin_section = cfg.setdefault("plugin", {})
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    block_key = block_key or str(info.canonical_name).lower()
    raw_block = dict(raw_block) if isinstance(raw_block, dict) else {}
    schema_by_key = {str(field.get("key") or "").strip().lower(): field for field in schema}
    multi = bool(getattr(info, "is_multi_instance", False))
    if multi:
        schema_keys = set(schema_by_key)
        normalized = normalize_multi_instance_plugin_block(info.canonical_name, raw_block, schema_keys=schema_keys)
        target_name = str(instance or "").strip() or next(iter(normalized.keys()), "")
        target = dict(normalized.get(target_name) or {})
    else:
        normalized = None
        target_name = ""
        target = raw_block
    for raw_key, raw_value in (values or {}).items():
        field = schema_by_key.get(str(raw_key or "").strip().lower())
        if not field:
            continue
        key = str(field.get("key") or "")
        if _schema_field_is_secret(field):
            if raw_value is None or str(raw_value) == "":
                continue
            _config_case_set(target, key, str(raw_value))
            continue
        kind = str(field.get("type") or "text").strip().lower()
        if kind == "boolean":
            if isinstance(raw_value, bool):
                parsed: Any = raw_value
            else:
                parsed = str(raw_value or "").strip().lower() in {"1", "true", "yes", "on"}
        elif kind in {"integer", "int"}:
            try:
                parsed = int(raw_value) if raw_value not in (None, "") else field.get("default", "")
            except (TypeError, ValueError):
                parsed = raw_value
        elif kind == "float":
            try:
                parsed = float(raw_value) if raw_value not in (None, "") else ""
            except (TypeError, ValueError):
                parsed = raw_value
        else:
            parsed = "" if raw_value is None else str(raw_value)
        _config_case_set(target, key, parsed)
    if multi:
        if target_name:
            normalized[target_name] = target
        plugin_section[block_key] = normalized or {}
    else:
        plugin_section[block_key] = target
    return cfg


def plugin_auth_action(body: Dict[str, Any]) -> Dict[str, Any]:
    from PluginCore.registry import REGISTRY
    from SYS.config import load_config
    from SYS.plugin_config import get_plugin_schema

    body = body if isinstance(body, dict) else {}
    plugin_name = str(body.get("plugin") or "").strip()
    action = str(body.get("action") or "status").strip().lower()
    if not plugin_name:
        raise ValueError("Plugin name is required.")
    info = REGISTRY.get(plugin_name)
    if info is None:
        raise ValueError(f"Unknown plugin: {plugin_name}")
    instance = str(body.get("instance") or "").strip() or None
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    schema = _json_schema(get_plugin_schema(info.canonical_name))
    cfg = load_config()
    if values:
        cfg = _plugin_config_with_value_overrides(info, schema, cfg, instance, values)
    plugin_obj = info.plugin_class(cfg)
    if not callable(getattr(plugin_obj, "session_status", None)):
        raise ValueError(f"{info.canonical_name} does not support session verification.")
    try:
        if action == "status":
            result = plugin_obj.session_status()
        elif action == "start_phone":
            phone = str(body.get("phone") or "").strip()
            result = plugin_obj.start_phone_login(phone, force_sms=bool(body.get("force_sms")))
        elif action == "verify_phone":
            result = plugin_obj.verify_phone_login(
                str(body.get("code") or ""),
                password=str(body.get("password") or ""),
            )
        elif action == "login_bot":
            result = plugin_obj.login_with_bot_token(str(body.get("bot_token") or ""))
        elif action == "logout":
            result = plugin_obj.logout_session()
        else:
            raise ValueError(f"Unknown session action: {action}")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(result, dict):
        result = {"detail": str(result or "")}
    result.setdefault("ok", True)
    result.setdefault("plugin", str(info.canonical_name or plugin_name))
    result.setdefault("action", action)
    try:
        result.setdefault("auth", plugin_obj.session_status())
    except Exception:
        pass
    return result


def uninstall_plugins_action(body: Dict[str, Any]) -> Dict[str, Any]:
    from PluginCore.lifecycle import uninstall_plugins
    from PluginCore.registry import unregister_plugin
    from SYS.config import load_config

    body = body if isinstance(body, dict) else {}
    raw_names = body.get("names")
    if isinstance(raw_names, str):
        raw_names = [raw_names]
    names: List[str] = []
    seen: set[str] = set()
    for item in raw_names if isinstance(raw_names, (list, tuple)) else []:
        name = str(item or "").strip()
        key = name.lower()
        if not name or key in seen:
            continue
        if key in {"api", "help"}:
            raise ValueError(f"Plugin '{name}' cannot be uninstalled.")
        seen.add(key)
        names.append(name)
    if not names:
        raise ValueError("Choose a plugin to uninstall.")

    from PluginCore.registry import REGISTRY

    registered_names: Dict[str, bool] = {}
    for name in names:
        try:
            registered_names[name] = REGISTRY.get(name) is not None
        except Exception:
            registered_names[name] = False
    config = load_config()
    results = uninstall_plugins(config, names, delete_files=True)
    normalized_results: List[Dict[str, Any]] = []
    removed_any = False
    for row in results:
        name = str(row.get("name") or "")
        files_removed = bool(row.get("files"))
        config_removed = bool(row.get("config"))
        was_registered = bool(registered_names.get(name)) or bool(registered_names.get(name.lower()))
        removed_plugin = files_removed or config_removed or was_registered
        if removed_plugin:
            unregister_plugin(name)
            removed_any = True
        detail = str(row.get("detail") or "")
        if removed_plugin and not files_removed and not config_removed:
            detail = "removed from running registry (files already absent)"
        elif not removed_plugin:
            detail = detail or "Plugin is not installed."
        normalized_results.append({
            "name": name,
            "ok": bool(removed_plugin),
            "files": files_removed,
            "config": config_removed,
            "status": "uninstalled" if removed_plugin else "missing",
            "detail": detail,
        })
    if not removed_any:
        detail = normalized_results[0]["detail"] if normalized_results else "Plugin is not installed."
        raise ValueError(detail or "Plugin is not installed.")
    return {"ok": True, "results": normalized_results}
