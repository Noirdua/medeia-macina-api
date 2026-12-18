# Medeia-Macina-API

Core engine and HTTP API service for Medeia-Macina.

## Layout

- `run_api.py` — easy launcher for the API service
- `medeia_api/` — standalone API service (`python -m medeia_api`, `medeia-api`)
- `SYS/`, `PluginCore/`, `cmdlet/`, `cmdnat/`, `API/` — core engine, plugins, cmdlets, pipeline, config/DB
- `plugins/` — installed plugin runtime copies (plugin source lives in the separate plugin repo)
- `scripts/bootstrap.py` — main installer (venv, deps, Hydrus extras, optional frontends)
- `docs/` — core and plugin documentation

## Start the API

Run from this repository after installing. `run_api.py` automatically uses the
repo `.venv` interpreter if it exists.

```bash
python run_api.py            # foreground (Ctrl+C stops it)
python run_api.py --start    # detached background process
python run_api.py --status   # check if it is running
python run_api.py --stop     # stop the background process
```

Equivalents using the venv interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m medeia_api --start
.\.venv\Scripts\python.exe -m medeia_api --status
.\.venv\Scripts\python.exe -m medeia_api --stop
```

```bash
./.venv/bin/python -m medeia_api --start
```

The default endpoint is `http://127.0.0.1:8765` (configurable via the `api`
plugin settings in `medios.db` / `/plugins/config`). The installer enables the
API plugin automatically; API-only installs do not need the CLI or GUI.

## Frontends

- `api` — API service only
- `gui` — API + Web GUI (`Medeia-Macina-Gui`)
- `cli` — CLI frontend (`Medeia-Macina-CLI` checkout installed editable)
- `both` — CLI + API + GUI

Interactive installs ask where each component should be installed; non-interactive
runs use `--medeia-api-dest`, `--medeia-cli-dest`, and `--medeia-gui-dest`.

Examples:

```bash
python scripts/bootstrap.py --frontend api
python scripts/bootstrap.py --frontend gui
python scripts/bootstrap.py --frontend cli
```

Interactive extras include HydrusNetwork, Hydrus Web GUI, Medeia CLI Frontend, and Medeia GUI Frontend.
