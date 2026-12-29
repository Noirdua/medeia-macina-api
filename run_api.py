#!/usr/bin/env python3
"""Start or manage the Medeia-Macina API service.

The installer creates a `.venv` inside this repository. When this script is run
with a system Python it automatically re-runs itself with that venv interpreter.

Usage:
    python run_api.py            # run the API in the foreground
    python run_api.py --start    # start the API detached in the background
    python run_api.py --status   # check whether the API is running
    python run_api.py --stop     # stop the running API
    python run_api.py --start --host 0.0.0.0  # allow Tailscale/LAN access (saved)
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _venv_python(root: Path) -> Path | None:
    for candidate in (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
        root / ".venv" / "bin" / "python3",
    ):
        if candidate.exists():
            return candidate
    return None


def _reinvoke_in_venv() -> int | None:
    venv_py = _venv_python(ROOT)
    if venv_py is None:
        return None
    try:
        current = Path(sys.executable).resolve()
        target = venv_py.resolve()
    except Exception:
        current = None
        target = None
    if current is not None and target is not None and current == target:
        return None
    return subprocess.call([str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=str(ROOT))


def main() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    from medeia_api.__main__ import main as api_main

    return api_main()


if __name__ == "__main__":
    if _venv_python(ROOT) is not None:
        code = _reinvoke_in_venv()
        raise SystemExit(code if code is not None else main())
    raise SystemExit(main())
