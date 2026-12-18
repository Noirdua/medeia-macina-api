from __future__ import annotations

import sys

from medeia_api.server import (
    _mark_warmup_started,
    ensure_started,
    owns_listener,
    stop_running,
    wait_for_shutdown,
)


def main() -> int:
    if "--stop" in sys.argv:
        return stop_running()
    address = ensure_started()
    if not address:
        print("plugin.api.enabled is not set", file=sys.stderr)
        return 1
    if not owns_listener():
        return 0
    _mark_warmup_started()
    wait_for_shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
