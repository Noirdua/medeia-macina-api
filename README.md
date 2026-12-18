# Medeia-Macina-API

Main installer and HTTP API service for the Medeia-Macina stack.

- `medeia_api/` — standalone API package (`python -m medeia_api`, `medeia-api`)
- `scripts/bootstrap.py` — main installer, with frontend options:
  - `cli` — CLI frontend only (`mm` launcher + REPL)
  - `api` — API service only
  - `gui` — API + Web GUI
  - `both` — CLI + API + Web GUI

The API needs the Medios-Macina core backend for pipeline/cmdlet/plugin execution.
By default the installer looks for a sibling `Medios-Macina` checkout, or uses
`MEDEIA_ROOT` / `MM_CORE_REPO`; pass `--repo-url` to clone it.

Examples:

```bash
python scripts/bootstrap.py --frontend api
python scripts/bootstrap.py --frontend gui
python scripts/bootstrap.py --frontend cli
```

Extras are available from the interactive menu (HydrusNetwork, Hydrus Web GUI,
Medeia API, Medeia GUI + API).
# medeia-macina-api
