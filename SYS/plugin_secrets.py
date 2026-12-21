"""Per-plugin secret storage inside each plugin's folder.

Secret values are encrypted with the existing config crypto helpers and kept in
``plugins/<plugin>/secrets.json`` instead of the root database so plugin
credentials travel with their plugin and the root config stays clean.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from SYS.config_crypto import _ENCRYPTED_PREFIX, decrypt_config_value, decrypt_value, encrypt_value, is_secret_key

SECRETS_FILENAME = "secrets.json"


def plugins_root() -> Path:
    return Path(__file__).resolve().parents[1] / "plugins"


def plugin_dir_for(plugin_name: str) -> Optional[Path]:
    name = str(plugin_name or "").strip()
    if not name:
        return None
    root = plugins_root()
    candidates = [root / name, root / name.lower(), root / name.replace("-", "_").lower()]
    seen = set()
    for candidate in candidates:
        try:
            key = str(candidate).lower()
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_dir() and (candidate / "__init__.py").is_file():
                return candidate
        except Exception:
            continue
    return None


def _secrets_path(plugin_name: str) -> Optional[Path]:
    plugin_dir = plugin_dir_for(plugin_name)
    if plugin_dir is None:
        return None
    return plugin_dir / SECRETS_FILENAME


def _read_secret_file(plugin_name: str) -> Dict[str, Dict[str, str]]:
    path = _secrets_path(plugin_name)
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("instances"), dict):
        raw = data["instances"]
    elif isinstance(data, dict):
        raw = {"default": data}
    else:
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for instance, values in raw.items():
        if not isinstance(values, dict):
            continue
        inst_name = str(instance or "default")
        clean: Dict[str, str] = {}
        for key, value in values.items():
            if isinstance(value, str) and value:
                clean[str(key)] = value
        if clean:
            out[inst_name] = clean
    return out


def load_plugin_secrets(plugin_name: str, instance: str = "default") -> Dict[str, str]:
    raw = _read_secret_file(plugin_name)
    values = raw.get(str(instance or "default")) or {}
    out: Dict[str, str] = {}
    for key, value in values.items():
        try:
            out[key] = decrypt_value(value)
        except Exception:
            out[key] = value
    return out


def save_plugin_secrets(plugin_name: str, instances: Dict[str, Dict[str, Any]]) -> bool:
    path = _secrets_path(plugin_name)
    if path is None:
        return False
    clean: Dict[str, Dict[str, str]] = {}
    for instance, values in (instances or {}).items():
        if not isinstance(values, dict):
            continue
        entry: Dict[str, str] = {}
        for key, value in values.items():
            if value is None:
                continue
            text = value if isinstance(value, str) else json.dumps(value)
            if not text:
                continue
            entry[str(key)] = encrypt_value(text)
        if entry:
            clean[str(instance or "default")] = entry
    try:
        if not clean:
            if path.exists():
                path.unlink()
            return True
        data = {"version": 1, "instances": clean}
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        try:
            path.chmod(0o600)
        except Exception:
            pass
        return True
    except Exception:
        return False


def migrate_plugin_secrets_from_db(conn) -> List[str]:
    """Move secret values out of config_plugin rows into per-plugin files."""
    migrated: List[str] = []
    try:
        rows = conn.execute("SELECT plugin, instance, document FROM config_plugin").fetchall()
    except Exception:
        return migrated
    grouped: Dict[str, Dict[str, Dict[str, str]]] = {}
    for plugin, instance, document in rows:
        plugin_name = str(plugin or "").strip()
        instance_name = str(instance or "").strip() or "default"
        if not plugin_name or plugin_dir_for(plugin_name) is None:
            continue
        if isinstance(document, str):
            try:
                doc = json.loads(document)
            except Exception:
                continue
        elif isinstance(document, dict):
            doc = dict(document)
        else:
            continue
        if not isinstance(doc, dict):
            continue
        changed = False
        secrets_for_row: Dict[str, str] = {}
        for key in list(doc.keys()):
            key_text = str(key)
            if not is_secret_key(plugin_name, key_text):
                continue
            value = doc.get(key)
            if value in (None, ""):
                continue
            plain = value
            if isinstance(value, str):
                if value.startswith(_ENCRYPTED_PREFIX):
                    decrypted = decrypt_config_value(value, "plugin", plugin_name, key_text)
                    if not decrypted or str(decrypted).startswith(_ENCRYPTED_PREFIX):
                        # Keep undecryptable legacy values untouched for manual recovery.
                        continue
                    plain = decrypted
            if isinstance(plain, str) and plain:
                secrets_for_row[key_text] = plain
                doc.pop(key, None)
                changed = True
        if secrets_for_row:
            grouped.setdefault(plugin_name, {}).setdefault(instance_name, {}).update(secrets_for_row)
        if changed:
            conn.execute(
                "UPDATE config_plugin SET document = ? WHERE plugin = ? AND instance = ?",
                (json.dumps(doc, ensure_ascii=False), plugin, instance),
            )
    for plugin_name, instances in grouped.items():
        if save_plugin_secrets(plugin_name, instances):
            migrated.append(plugin_name)
    return migrated
