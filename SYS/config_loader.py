from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from SYS.config import load_config


class ConfigLoader:
    def __init__(self, *, root: Path) -> None:
        self._root = root

    def load_shared(self) -> Dict[str, Any]:
        try:
            return load_config(emit_summary=False)
        except Exception:
            return {}

    def load(self) -> Dict[str, Any]:
        return self.load_shared()
