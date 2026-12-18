from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


def _looks_like_core(path: Optional[Path]) -> bool:
    if path is None:
        return False
    try:
        return (path / "SYS").is_dir() and (path / "PluginCore").is_dir()
    except Exception:
        return False


def find_core_root() -> Optional[Path]:
    if _looks_like_core(PACKAGE_ROOT):
        return PACKAGE_ROOT
    for env_name in ("MEDEIA_ROOT", "MM_ROOT"):
        value = str(os.environ.get(env_name) or "").strip()
        if value:
            candidate = Path(os.path.expandvars(os.path.expanduser(value))).resolve()
            if _looks_like_core(candidate):
                return candidate
    config_path = PACKAGE_ROOT / "api.config.json"
    if config_path.exists():
        try:
            import json

            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("core_root"):
                candidate = Path(str(data["core_root"])).expanduser().resolve()
                if _looks_like_core(candidate):
                    return candidate
        except Exception:
            pass
    cwd = Path.cwd().resolve()
    if _looks_like_core(cwd):
        return cwd
    for base in (PACKAGE_ROOT.parent, PACKAGE_ROOT, cwd.parent, Path.home()):
        for name in ("Medios-Macina", "Medeia-Macina-API"):
            if name == "Medeia-Macina-API":
                continue
            candidate = (base / name).resolve()
            if _looks_like_core(candidate):
                return candidate
    return None


def ensure_core_path() -> Optional[Path]:
    root = find_core_root()
    if root is not None:
        text = str(root)
        if text not in sys.path:
            sys.path.insert(0, text)
        os.environ.setdefault("MEDEIA_ROOT", text)
    return root


def workspace_root() -> Path:
    root = find_core_root()
    return root if root is not None else PACKAGE_ROOT
