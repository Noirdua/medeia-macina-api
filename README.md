# Medeia-Macina-API

Core engine and HTTP API service for Medeia-Macina.

## Layout

- `run_api.py` — easy launcher for the API service
- `medeia_api/` — standalone API service (`python -m medeia_api`, `medeia-api`)
- `SYS/`, `PluginCore/`, `cmdlet/`, `cmdnat/`, `API/` — core engine, plugins, cmdlets, pipeline, config/DB
- `plugins/` — installed plugin runtime copies (plugin source lives in the separate plugin repo)
- `scripts/bootstrap.py` — main installer (venv, deps, Hydrus extras, optional frontends)
- `docs/` — core and plugin documentation

## Installation

No checkout or manual clone is required. Copy and paste the quick-install command
for your platform; it downloads `scripts/bootstrap.py` from GitHub and runs it
with Python. The installer creates `Medeia-Macina-API` (in the current folder on
Windows, or your home folder on Linux/macOS), builds a `.venv`, installs
dependencies, and completes an API-only install.

**Windows (PowerShell / CMD):**

```powershell
python -c "import urllib.request; exec(compile(urllib.request.urlopen('https://raw.githubusercontent.com/Noirdua/medeia-macina-api/main/scripts/bootstrap.py', timeout=30).read().decode(), 'bootstrap.py', 'exec'))" --frontend api --yes
```

**Linux / macOS:**

```bash
python3 -c "import urllib.request; exec(compile(urllib.request.urlopen('https://raw.githubusercontent.com/Noirdua/medeia-macina-api/main/scripts/bootstrap.py', timeout=30).read().decode(), 'bootstrap.py', 'exec'))" --frontend api --yes
```

To choose the install folder, add `--install-dir "C:\Medeia-Macina-API"` (or any
folder) before `--frontend api`. For the interactive installer menu (API, Web
GUI only, CLI, Hydrus extras, or uninstall), omit `--frontend api --yes`.

Use `--frontend gui --yes` to install only the npm-based web GUI (it connects to
an existing/remote API server); use `--frontend both --yes` for CLI + API + Web
GUI together. `--frontend cli` asks for the CLI install folder first, clones only the CLI
checkout there, creates a CLI `.venv`, and installs only CLI frontend packages
(no API core package or API checkout clone). On launch, the CLI asks for the
Medeia API URL and token and acts as an HTTP shell over that API. Use
`--frontend api` for the backend or `--frontend both` for API + CLI + Web GUI.

The same install instructions are available at the API root page when the API is
running, for example `http://127.0.0.1:8765/`.

### DjVuLibre (DjVu books)

The installer for `--frontend api` and `--frontend both` also installs DjVuLibre,
which converts DjVu books to PDF for the reader and extracts their text. If you
are upgrading an existing install, the API checks for it on its next start and
installs it in the background. The API keeps running if the installation fails.

- **Windows:** `winget install --id DjVuLibre.DjView -e --silent --accept-package-agreements --accept-source-agreements`.
  Windows may ask you to approve the installer. DjVuLibre is usually installed to
  `C:\Program Files (x86)\DjVuLibre\`; the API adds the detected folder to its
  own PATH, so no reboot is needed.
- **Linux (Debian/Ubuntu/Raspberry Pi OS):** `apt-get install -y djvulibre-bin`,
  automatically only when running as root or when `sudo` needs no password.
  Otherwise the log shows the command to run.
- **macOS:** `brew install djvulibre` if Homebrew is available.

Automatic installation is attempted only once. If it fails, install DjVuLibre
manually using the command above or download it from
[SourceForge](https://sourceforge.net/projects/djvu/), then try the book again.
To retry the automatic installation, or to install it yourself at any time:

```bash
python run_api.py --install-deps
```

`python run_api.py --status`, the API's `/status` response, and
`Log/medeia-api.log` show whether DjVuLibre is available. To skip automatic
installation on startup, set `MEDEIA_NO_AUTO_INSTALL_DJVULIBRE=1`; to skip it in
the installer and on later starts, pass `--no-djvulibre` to `scripts/bootstrap.py`.

## Reader details links

The web GUI passes its own address to the book reader, so **Open details** returns to that GUI.
Links to the API root such as `/?details=<sha256>&instance=rpi` redirect to the GUI.
The API remembers allowed GUI addresses from the GUI's requests. To set the address explicitly,
set `MEDEIA_GUI_URL` or `gui_url` in the api plugin settings (the existing `gui_origin` setting also works).
If no GUI address is known, the API shows a small page with a link to the GUI.

## Start the API

Run from this repository after installing. `run_api.py` automatically uses the
repo `.venv` interpreter if it exists.

```bash
python run_api.py            # foreground (Ctrl+C stops it)
python run_api.py --start    # detached background process
python run_api.py --status   # check if it is running
python run_api.py --install-deps  # install or retry DjVuLibre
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


### Connect from a phone, Tailscale, or LAN

The API listens only on the local computer by default. To allow other devices,
stop it and save a network bind host:

```bash
python run_api.py --stop
python run_api.py --start --host 0.0.0.0
```

The setting persists across later starts. Enabling remote access this way
requires an API token. On the other device, open the separately served Web GUI
(for example http://<api-computer-ip>:5174) and enter
http://<api-computer-ip>:8765 as the API URL. Allow the API port through the
firewall if prompted.

When network access is enabled and a token is configured, CORS automatically
allows GUI origins on private LAN addresses, Tailscale addresses, Tailscale
ts.net names, and this computer's own name. Every API request other than a CORS
preflight still requires the token. Add other origins with allowed_origins in
the api plugin settings or the comma-separated MEDEIA_API_ALLOWED_ORIGINS
environment variable. Return to local-only access by stopping the API and
starting it with --start --host 127.0.0.1.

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
