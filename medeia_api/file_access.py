"""Allowed media roots and safe local-file resolution."""

from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional


def _allowed_media_roots() -> List[Path]:
    roots: List[Path] = []
    try:
        from SYS.config import expand_path, get_local_storage_path, load_config, resolve_output_dir

        config = load_config()
        try:
            roots.append(Path(resolve_output_dir(config)).resolve())
        except Exception:
            pass
        try:
            local_root = get_local_storage_path(config)
            if local_root:
                roots.append(Path(local_root).resolve())
        except Exception:
            pass
        plugin_section = config.get("plugin") if isinstance(config, dict) else {}
        local_block = plugin_section.get("local") if isinstance(plugin_section, dict) else {}
        if isinstance(local_block, dict):
            for key, value in local_block.items():
                if isinstance(value, dict):
                    raw_path = value.get("path") or value.get("PATH")
                    if raw_path:
                        try:
                            roots.append(Path(expand_path(str(raw_path))).resolve())
                        except Exception:
                            pass
                elif str(key).lower() in {"path", "dir"} and isinstance(value, str):
                    try:
                        roots.append(Path(expand_path(value)).resolve())
                    except Exception:
                        pass
    except Exception:
        pass
    unique: List[Path] = []
    for root in roots:
        if root not in unique:
            unique.append(root)
    return unique


def resolve_view_file(raw_path: Any) -> Optional[Path]:
    text = str(raw_path or "").strip().strip('"')
    if not text:
        return None
    try:
        target = Path(text).expanduser().resolve()
    except Exception:
        return None
    if not target.is_file():
        return None
    for root in _allowed_media_roots():
        try:
            if target == root or root in target.parents:
                return target
        except Exception:
            continue
    return None
