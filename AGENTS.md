# Agent notes — Medeia-Macina-API

This repo is the core engine and HTTP API service for Medeia-Macina.

## Layout

| Path | Role |
|---|---|
| `run_api.py` | Easy API launcher (`--start`, `--status`, `--stop`, or foreground) |
| `medeia_api/` | HTTP API service (`server.py`, `client.py`, `runtime.py`, `__main__.py`) |
| `SYS/` | Config, SQLite, pipeline executor/state, result tables, logging, utils |
| `PluginCore/` | Plugin loading, `Plugin`/`SearchResult`, backend registry |
| `cmdlet/` | User commands (`file -search`, `file -add`, metadata, etc.) |
| `cmdnat/` | Native/internal commands (`.config`, status, help) |
| `API/` | Shared HTTP clients (`HTTP.py`, `httpx_shared.py`) |
| `plugins/` | Installed plugin runtime copies; source lives in the plugin repo |
| `scripts/bootstrap.py` | Main installer (venv, deps, Hydrus extras, optional CLI/GUI frontends) |
| `design/` | CLI/API presentation assets |
| `docs/` | Core and plugin documentation |

## Frontends

- **CLI frontend** lives in the separate `Medios-Macina` repo (`CLI.py`, `scripts/cli_entry.py`).
- **Web GUI** lives in `Medeia-Gui`.
- The CLI and GUI talk to the API service; `medeia_api.client` is the shared Python client.

## Runtime data

`medios.db`, `logs.db`, `.config_key`, `Log/`, and `config_backups/` live in this repo (gitignored).
Plugin credentials can be exported with `SYS.config.load_config()` / `plugin_config_export.json` (gitignored).

## Installer

```bash
python scripts/bootstrap.py --frontend api|gui|cli|both
```

`api` installs only the core API service; `gui` adds Medeia-Gui; `cli` installs the CLI frontend; `both` installs everything.

## Conventions

- Keep core logic in this repo; do not duplicate it in frontends.
- Plugin source of truth is the DLC plugin repo; `plugins/` here is runtime-installed state.
- One result-table stack: `SYS.result_table.Table`.
- Tests: `python -m pytest tests/... -o addopts=`.
