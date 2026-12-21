"""Result-row action and URL formatting helpers."""

from __future__ import annotations

import http.client
import json
import time
from typing import Any, Dict, List


_PROFILE_CACHE: Dict[str, Dict[str, Any]] = {}
_HYDRUS_SESSION_CACHE: Dict[tuple[str, str], tuple[str, float]] = {}


def _action_label(tokens: List[str]) -> str:
    if not tokens:
        return ""
    name = str(tokens[0] or "").strip().lstrip(".").lower()
    labels = {
        "get-metadata": "Details",
        "metadata": "Details",
        "download-file": "Download",
        "add-file": "Add",
        "search-file": "Search",
        "file": "Open",
    }
    if name in labels:
        return labels[name]
    return name.replace("-", " ").replace("_", " ").title()


def _plugin_profile(name: str) -> Dict[str, Any]:
    fallback = {"select": "command", "tags": False, "urls": False, "delete": False}
    if not name:
        return fallback
    cached = _PROFILE_CACHE.get(name)
    if cached is not None:
        return cached
    try:
        from PluginCore.registry import get_plugin, get_plugin_capabilities
        from SYS.config import load_config

        cfg = load_config()
        plugin = get_plugin(name, cfg)
        profile = getattr(plugin, "api_profile", None)
        data = profile() if callable(profile) else None
        caps = get_plugin_capabilities(name, cfg)
        if isinstance(data, dict):
            result = {
                "select": str(data.get("select") or "command"),
                "tags": bool(data.get("tags")),
                "urls": bool(data.get("urls") or getattr(plugin, "supports_url_association", False)),
                "delete": bool(data.get("delete") or getattr(plugin, "delete_hash", None)),
                "delete_file": bool(caps.get("supports_delete_file")),
            }
            _PROFILE_CACHE[name] = result
            return result
    except Exception:
        return fallback
    return fallback


def _plugin_for_store(store: Any) -> str:
    text = str(store or "").strip()
    if not text:
        return ""
    if text.lower() == "local":
        return "local"
    try:
        from SYS.config import load_config

        plugin_cfg = load_config().get("plugin")
        if isinstance(plugin_cfg, dict):
            for name, block in plugin_cfg.items():
                if not isinstance(block, dict):
                    continue
                for key, value in block.items():
                    if not isinstance(value, dict):
                        continue
                    names = {
                        str(value.get("NAME") or key).strip().lower(),
                        str(key).strip().lower(),
                    }
                    if text.lower() in names:
                        return str(name)
    except Exception:
        pass
    return ""


def _row_plugin(row: Any, table: Any, fallback_item: Any = None) -> str:
    payload = getattr(row, "payload", None)
    if payload is None:
        payload = fallback_item
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if isinstance(data, dict):
        meta = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
        extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
        plugin = str(
            data.get("plugin")
            or data.get("prov")
            or data.get("source")
            or data.get("table")
            or meta.get("plugin")
            or extra.get("plugin")
            or extra.get("source")
            or ""
        ).strip()
        if plugin:
            return plugin
        for store_value in (
            data.get("store"),
            data.get("instance"),
            meta.get("store"),
            meta.get("instance"),
            extra.get("store"),
            extra.get("instance"),
        ):
            mapped = _plugin_for_store(store_value)
            if mapped:
                return mapped
    return str(getattr(table, "table", "") or "").split(".", 1)[0]


def _row_is_browsable(row: Any, fallback_item: Any = None) -> bool:
    payload = getattr(row, "payload", None) if row is not None else None
    if payload is None:
        payload = fallback_item
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if not isinstance(data, dict):
        return False
    full = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
    for source in (data, full, meta, extra):
        for key in ("browse", "browsable", "expandable"):
            if source.get(key):
                return True
    return False


def _row_action(table: Any, row: Any, index: int, fallback_item: Any = None) -> Dict[str, Any]:
    explicit_tokens: List[str] = []
    action = getattr(row, "selection_action", None)
    if isinstance(action, (list, tuple)) and action:
        explicit_tokens = [str(part) for part in action if part is not None]
    if not explicit_tokens:
        payload = getattr(row, "payload", None)
        data = payload.to_dict() if hasattr(payload, "to_dict") else payload
        if isinstance(data, dict):
            candidate = data.get("_selection_action")
            if isinstance(candidate, (list, tuple)) and candidate:
                explicit_tokens = [str(part) for part in candidate if part is not None]
    auto_tokens: List[str] = []
    if not explicit_tokens:
        try:
            from PluginCore.registry import selection_auto_stage_for_table

            auto = selection_auto_stage_for_table(str(getattr(table, "table", "") or ""))
            if isinstance(auto, (list, tuple)) and auto:
                auto_tokens = [str(part) for part in auto if part is not None]
        except Exception:
            auto_tokens = []
    tokens = explicit_tokens or auto_tokens
    plugin = _row_plugin(row, table, fallback_item)
    profile = _plugin_profile(plugin)
    if _row_is_browsable(row, fallback_item):
        return {
            "label": "Browse",
            "command": f"@{index}",
            "tokens": [],
            "view": "browse",
            "tags": False,
            "plugin": plugin,
            "pipe": False,
            "auto_stage": False,
            "needs_destination": False,
        }
    pipe = False
    auto_stage = False
    needs_destination = False
    if profile.get("select") == "item":
        label = "Details"
        command = f"@{index}"
    elif tokens:
        label = _action_label(tokens) or "Open"
        command = " ".join(tokens)
        auto_stage = not explicit_tokens
        head = str(tokens[0]).replace("_", "-").strip().lower()
        flags = {str(part).strip().lower() for part in tokens[1:]}
        needs_destination = head == "download-file" or (
            head == "file" and ("-download" in flags or "--download" in flags)
        )
        if needs_destination:
            label = "Download…"
    else:
        pipe = True
        label = "Add…"
        command = f"@{index}"
    return {
        "label": label,
        "command": command,
        "tokens": tokens,
        "view": profile.get("select") or "command",
        "tags": bool(profile.get("tags")),
        "plugin": plugin,
        "pipe": pipe,
        "auto_stage": auto_stage,
        "needs_destination": needs_destination,
    }


_HYDRUS_SESSION_CACHE: Dict[tuple[str, str], tuple[str, float]] = {}


def _raw_url_items(value: Any) -> List[str]:
    import ast

    raw_items: List[str] = []
    if isinstance(value, (list, tuple)):
        raw_items = [str(item).strip() for item in value if str(item or "").strip()]
    else:
        text = str(value or "").strip()
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = ast.literal_eval(text)
            except Exception:
                parsed = None
            if isinstance(parsed, (list, tuple)):
                raw_items = [str(item).strip() for item in parsed if str(item or "").strip()]
        elif text:
            raw_items = [text]
    return [item for item in raw_items if item.lower().startswith(("http://", "https://"))]


def _strip_url_keys(url: str) -> str:
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(url)
    query = [
        (key, val)
        for key, val in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in {"hydrus-client-api-access-key", "access_key", "api_key"}
    ]
    return urlunparse(parsed._replace(query=urlencode(query)))


def _hydrus_session_url(raw_url: str) -> str:
    """Swap a Hydrus access key in a URL for a short-lived session key."""
    import ssl
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(raw_url)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    access_key = ""
    clean_pairs = []
    for key, value in pairs:
        if key.lower() in {"hydrus-client-api-access-key", "access_key", "api_key"}:
            access_key = access_key or str(value or "")
        else:
            clean_pairs.append((key, value))
    clean_url = urlunparse(parsed._replace(query=urlencode(clean_pairs)))
    if not access_key or parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return clean_url
    base = f"{parsed.scheme}://{parsed.netloc}"
    cache_key = (base, access_key)
    now = time.time()
    cached = _HYDRUS_SESSION_CACHE.get(cache_key)
    session_key = ""
    if cached and cached[1] > now:
        session_key = cached[0]
    else:
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if parsed.scheme == "https":
                conn = http.client.HTTPSConnection(
                    parsed.hostname, port, timeout=2.0, context=ssl._create_unverified_context()
                )
            else:
                conn = http.client.HTTPConnection(parsed.hostname, port, timeout=2.0)
            try:
                conn.request("GET", "/session_key", headers={"Hydrus-Client-API-Access-Key": access_key})
                response = conn.getresponse()
                raw = response.read()
                status = response.status
            finally:
                conn.close()
            if status == 200:
                data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
                if isinstance(data, dict):
                    session_key = str(data.get("session_key") or "")
        except Exception:
            session_key = ""
        if session_key:
            _HYDRUS_SESSION_CACHE[cache_key] = (session_key, now + 1800)
    if session_key:
        clean_pairs.append(("Hydrus-Client-API-Session-Key", session_key))
        return urlunparse(parsed._replace(query=urlencode(clean_pairs)))
    clean_pairs.append(("Hydrus-Client-API-Access-Key", access_key))
    return urlunparse(parsed._replace(query=urlencode(clean_pairs)))


def _url_list(value: Any) -> List[str]:
    return [_strip_url_keys(item) for item in _raw_url_items(value)]
