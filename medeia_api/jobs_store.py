"""Persistent storage for API pipeline/upload job history."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict


def jobs_history_path() -> Path:
    try:
        from .runtime import workspace_root

        root = Path(workspace_root())
    except Exception:
        root = Path(__file__).resolve().parent.parent
    return root / "data" / "jobs_history.json"


def load_jobs_history() -> Dict[str, Any]:
    path = jobs_history_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_jobs_history(payload: Dict[str, Any]) -> None:
    path = jobs_history_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
