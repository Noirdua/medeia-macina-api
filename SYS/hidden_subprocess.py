from __future__ import annotations

import os
from typing import Any, Dict


def hidden_subprocess_kwargs() -> Dict[str, Any]:
    """Extra Popen kwargs that keep console children hidden on Windows."""
    if os.name != "nt":
        return {}
    import subprocess

    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001))
    startupinfo.wShowWindow = 0
    return {"creationflags": flags, "startupinfo": startupinfo}
