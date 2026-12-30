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
  --install-deps
                Install missing DjVuLibre and exit (also retries a failed attempt)
  --host HOST   Save and use a bind host (0.0.0.0 for Tailscale/LAN,
                127.0.0.1 for this computer only); combines with --start
  -h, --help    Show this help
"""


def _status() -> int:
    data = running_status()
    settings = read_settings()
    host = _local_host(settings)
    port = int(settings.get("port") or 8765)
    if data:
        print(f"Medeia API is running at http://{host}:{port} (pid {data.get('pid', '?')})")
        try:
            info = data.get("djvulibre")
            if isinstance(info, dict):
                from medeia_api.djvulibre import describe

                print(describe(info))
        except Exception:
            pass
        return 0
    print(f"Medeia API is not running (expected http://{host}:{port}).")
    return 1


def _save_bind_host(raw_host: str) -> int:
    import ipaddress
    import re

    from SYS.config import load_config, save_config
    from .config_api import _config_case_set
    from .server import _is_remote_bind

    host = raw_host.strip()
    if host == "*":
        host = "0.0.0.0"
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        ipaddress.ip_address(host)
        valid = True
    except ValueError:
        valid = host.lower() == "localhost" or bool(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host)
        )
    if not valid:
        print(f"Invalid bind host: {raw_host!r}. Use an IP address such as 0.0.0.0 or 127.0.0.1.", file=sys.stderr)
        return 2

    settings = read_settings()
    if running_status():
        if str(settings.get("host") or "") == host:
            return 0
        print(
            "The Medeia API is running. Stop it first with: python run_api.py --stop\n"
            f"Then start it again with: python run_api.py --start --host {host}",
            file=sys.stderr,
        )
        return 1

    if _is_remote_bind({"host": host}) and not str(settings.get("token") or "").strip():
        print(
            "Remote access requires an API token. Set the Token in the api plugin settings first, "
            "or set MEDEIA_API_TOKEN.",
            file=sys.stderr,
        )
        return 1

    config = load_config()
    plugin = config.get("plugin")
    if not isinstance(plugin, dict):
        plugin = {}
        config["plugin"] = plugin
    key = next((k for k in plugin if str(k).lower() == "api"), "api")
    block = plugin.get(key)
    if not isinstance(block, dict):
        block = {}
    _config_case_set(block, "host", host)
    plugin[key] = block
    save_config(config)
    print(f"Saved API bind host: {host}")
    return 0


def _remote_hint() -> None:
    import socket

    from .server import _is_remote_bind

    settings = read_settings()
    if not _is_remote_bind(settings):
        print(
            "Listening locally only. To allow a phone over Tailscale or LAN, stop the API and run: "
            "python run_api.py --start --host 0.0.0.0"
        )
        return
    port = int(settings.get("port") or 8765)
    host = str(settings.get("host") or "")
    print(
        f"Remote access enabled on bind host {host}; connect from other devices to "
        f"the API computer's Tailscale/LAN IP on port {port}."
    )
    addresses = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = str(info[4][0])
            if not addr.startswith("127.") and addr not in addresses:
                addresses.append(addr)
    except OSError:
        pass
    for addr in addresses:
        if host in {"0.0.0.0", "::", "[::]", "*"} or host == addr:
            print(f"  http://{addr}:{port}")


def main() -> int:
    args = sys.argv[1:]
    if any(arg in {"-h", "--help"} for arg in args):
        print(USAGE)
        return 0

    host_option = None
    remaining = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--host":
            if index + 1 >= len(args) or args[index + 1].startswith("--"):
                print("--host requires a value.\n", file=sys.stderr)
                print(USAGE, file=sys.stderr)
                return 2
            host_option = args[index + 1]
            index += 2
            continue
        if arg.startswith("--host="):
            host_option = arg.split("=", 1)[1]
            index += 1
            continue
        remaining.append(arg)
        index += 1
    args = remaining

    if host_option is not None:
        unknown = [arg for arg in args if arg not in {"--start", "--foreground", "--run"}]
        if unknown:
            print(f"--host cannot be combined with {unknown[0]}\n", file=sys.stderr)
            print(USAGE, file=sys.stderr)
            return 2
        result = _save_bind_host(host_option)
        if result:
            return result

    if "--install-deps" in args:
        if args != ["--install-deps"]:
            print("--install-deps cannot be combined with other options.\n", file=sys.stderr)
            print(USAGE, file=sys.stderr)
            return 2
        from medeia_api.djvulibre import ensure_djvulibre
        from medeia_api.runtime import workspace_root

        return 0 if ensure_djvulibre(workspace_root(), force=True).get("installed") else 1
    if "--stop" in args:
        return stop_running()
    if "--status" in args:
        return _status()
    if "--start" in args:
        result = start_background()
        if result == 0:
            _remote_hint()
        return result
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
    try:
        from medeia_api.djvulibre import start_background_install

        start_background_install()
    except Exception as exc:
        print(f"Could not start DjVuLibre setup: {exc}", file=sys.stderr)
    wait_for_shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
