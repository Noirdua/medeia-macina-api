from __future__ import annotations

import sys

from medeia_api.server import (
    _local_host,
    _mark_warmup_started,
    ensure_started,
    owns_listener,
    read_settings,
    running_status,
    start_background,
    stop_running,
    wait_for_shutdown,
)

USAGE = """Usage: python -m medeia_api [option]

Options:
  (no option)   Run the API server in the foreground
  --start       Start the API server detached in the background
  --stop        Stop the running API server
  --status      Show whether the API server is running
  -h, --help    Show this help
"""


def _status() -> int:
    data = running_status()
    settings = read_settings()
    host = _local_host(settings)
    port = int(settings.get("port") or 8765)
    if data:
        print(f"Medeia API is running at http://{host}:{port} (pid {data.get('pid', '?')})")
        return 0
    print(f"Medeia API is not running (expected http://{host}:{port}).")
    return 1


def main() -> int:
    args = sys.argv[1:]
    if any(arg in {"-h", "--help"} for arg in args):
        print(USAGE)
        return 0
    if "--stop" in args:
        return stop_running()
    if "--status" in args:
        return _status()
    if "--start" in args:
        return start_background()
    if any(arg in {"--foreground", "--run"} for arg in args):
        args = [arg for arg in args if arg not in {"--foreground", "--run"}]
    if args:
        print(f"Unknown option: {args[0]}\n", file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 2
    address = ensure_started()
    if not address:
        settings = read_settings()
        host = _local_host(settings)
        port = int(settings.get("port") or 8765)
        print(f"Medeia API could not start on http://{host}:{port}. Check Log/medeia-api.log for details.", file=sys.stderr)
        return 1
    if not owns_listener():
        return 0
    _mark_warmup_started()
    wait_for_shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
