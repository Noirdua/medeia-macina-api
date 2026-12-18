# Medeia-Macina-API

Core engine and HTTP API service for Medeia-Macina.

## Layout

- `medeia_api/` — standalone API service (`python -m medeia_api`, `medeia-api`)
- `SYS/`, `PluginCore/`, `cmdlet/`, `cmdnat/`, `API/` — core engine, plugins, cmdlets, pipeline, config/DB
- `plugins/` — installed plugin runtime copies (plugin source lives in the separate plugin repo)
- `scripts/bootstrap.py` — main installer (venv, deps, Hydrus extras, optional frontends)
- `docs/` — core and plugin documentation

## Frontends

- `api` — API service only
- `gui` — API + Web GUI (`Medeia-Gui`)
- `cli` — CLI frontend (`Medios-Macina` checkout installed editable)
- `both` — CLI + API + GUI

Examples:

```bash
python scripts/bootstrap.py --frontend api
python scripts/bootstrap.py --frontend gui
python scripts/bootstrap.py --frontend cli
```

Interactive extras include HydrusNetwork, Hydrus Web GUI, Medeia API, and Medeia GUI + API.
