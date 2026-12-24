# Medeia Macina Plugin Guide & Tutorial

This guide shows how to write a Medeia Macina plugin from scratch. It is written
for the split **API + GUI + CLI** architecture and the versioned plugin SDK
(`PluginCore.api`, `PLUGIN_API_VERSION = 1`).

- [How plugins work](#how-plugins-work)
- [5-minute quickstart: `greeter`](#5-minute-quickstart-greeter)
- [Step-by-step tutorial](#step-by-step-tutorial)
- [Validation, testing & local install](#validation-testing--local-install)
- [Checklist](#checklist)
- [Reference](#reference)

---

## How plugins work

Medeia Macina is split into three parts:

| Part | Repository | Role |
| --- | --- | --- |
| **API** | `medeia-macina-api` | Loads plugins, runs commands and pipelines, serves HTTP |
| **CLI** | `Medeia-Macina` (CLI) | Interactive shell / REPL that talks to the API over HTTP |
| **GUI** | `medeia-macina-gui` | Desktop UI that talks to the same API |

A plugin is **one folder** containing an `__init__.py` with a `Plugin`
subclass:

```
medeia-macina-api/
  plugins/
    greeter/
      __init__.py      # required: the Plugin subclass
      commands.py      # optional: extra CLI commands
      helper.py        # optional: your own modules
```

You can also keep plugins outside the repo and point the API at their parent
directory with `MEDEIA_PLUGIN_PATH` (a path list; `MM_PLUGIN_PATH` is also
accepted).

Write the plugin once and it works everywhere:

- The **API** discovers every plugin folder at startup and advertises it in
  `GET /catalog` (name, version, capabilities, tools, custom HTTP routes).
- The **CLI** uses the catalog, so `file -search -plugin <name>`, `.plugin`,
  `.config`, and your custom commands work without CLI changes.
- The **GUI** reads the same catalog, so search sources, settings forms
  (`config_schema()`), tools (`PLUGIN_TOOLS`), and routes show up
  automatically.

Two things to know:

- **Reload:** plugins installed with `.plugin -add` (including from a local
  folder) are picked up by the running API without a restart: the plugin
  refresh re-scans plugin folders, clears cached storage-backend lookups, and
  registers new `commands.py` commands (commands that are already registered
  are left unchanged). If you copy or edit plugin files by hand, restart the
  API server so the changed code is loaded.
- **API auth:** when the server has a token configured, every request (including
  plugin routes) must send it in the `X-Medeia-Token` header.

Import plugin-facing symbols from the stable SDK boundary, `PluginCore.api`,
not from internal `SYS.*` modules:

```python
from PluginCore.api import (
    PLUGIN_API_VERSION,
    Plugin,
    SearchResult,
    StorageBackend,
    config,
    default_store_plugin,
    get_backend,
    get_plugin,
    http,
    logger,
    pipeline_context,
    utils,
)
```

Set `PLUGIN_API_VERSION = 1` on your class (the base class already defaults to
`1`). Unsupported versions are rejected by the loader and by
`python -m PluginCore.validate`.

---

## 5-minute quickstart: `greeter`

A minimal plugin is about 18 lines. Create
`medeia-macina-api/plugins/greeter/__init__.py`:

```python
from PluginCore.api import PLUGIN_API_VERSION, Plugin, SearchResult


class Greeter(Plugin):
    PLUGIN_NAME = "greeter"
    PLUGIN_VERSION = "0.1.0"
    PLUGIN_AUTHOR = "You"
    PLUGIN_DESCRIPTION = "Greets people and shows them in the result table."
    PLUGIN_API_VERSION = PLUGIN_API_VERSION
    SUPPORTED_CMDLETS = frozenset({"search-file"})

    def search(self, query, limit=50, filters=None, **kwargs):
        name = (query or "").strip() or "world"
        results = [
            SearchResult(table="greeter", title=f"Hello, {name}!", path=f"greeter:{name}/{i}")
            for i in range(1, 4)
        ]
        return results[: max(0, int(limit))]
```

`PLUGIN_NAME` must equal the folder name. `SUPPORTED_CMDLETS` lists what the
plugin implements; `"search-file"` requires a `search()` method.

**1. Validate it** (from the `medeia-macina-api` root):

```bash
python -m PluginCore.validate plugins/greeter
```

**2. Restart the API** so it loads the new plugin:

```bash
python run_api.py
```

**3. Use it.**

From the CLI:

```
file -search -plugin greeter Audrion
```

Or over HTTP (`POST /search` runs a search command; add
`-H "X-Medeia-Token: $TOKEN"` if the server requires a token):

```bash
curl -s http://127.0.0.1:8765/search \
  -H "Content-Type: application/json" \
  -d '{"command": "file -search -plugin greeter Audrion"}'
```

Check that the API sees it:

```bash
curl -s http://127.0.0.1:8765/catalog
```

That's it: one folder, one class, and the CLI and GUI both pick it up.

---

## Step-by-step tutorial

Each step adds one capability. The running examples are `greeter` and a
small download plugin, `quotebox`.

### 1. Configuration & credentials

Declare settings either as a **`CONFIG_SCHEMA = [...]` class attribute** or by
overriding the **`config_schema(cls)` classmethod** (use the classmethod when
the schema is dynamic). If a plugin overrides `config_schema()`, that
classmethod wins; otherwise the default implementation returns copies of the
dicts in `CONFIG_SCHEMA`.

```python
class Greeter(Plugin):
    ...
    CONFIG_SCHEMA = [
        {"key": "greeting", "label": "Greeting", "type": "text", "default": "Hello"},
        {"key": "api_key", "label": "API Key", "type": "secret",
         "secret": True, "required": False},
    ]
```

The same schema written as a classmethod:

```python
class Greeter(Plugin):
    ...
    @classmethod
    def config_schema(cls):
        return [
            {"key": "greeting", "label": "Greeting", "type": "text", "default": "Hello"},
            {"key": "api_key", "label": "API Key", "type": "secret",
             "secret": True, "required": False},
        ]

    def greeting(self):
        return str(self.plugin_setting("greeting", default="Hello"))
```

Each field is a dict with `key`, `label`, and `type` (`text`, `boolean`,
`integer`, `float`, `path`, `secret`, `multiline`), plus optional
`default`, `required`, `secret`, `choices`, `placeholder`, `group`,
and `help`. The CLI (`.config`) and GUI build the settings form from this
schema automatically.

Read saved values with `self.plugin_setting("key", default=...)`, which looks
in `plugin.<name>` first and then the top-level config.

Other configuration attributes:

- `MULTI_INSTANCE = True` for plugins that support several named accounts or
  endpoints (for example home/work). Config then lives at
  `plugin.<name>.<instance>`.
- `PLUGIN_AUTH_KIND = "telegram"` (or another kind) when the plugin needs a
  plugin-specific login/verification flow in the settings UI. Leave it empty
  for ordinary key/token settings.
- `CONFIG_HELP`: text shown in `.config` explaining how to get a key.
- `PLUGIN_LABEL`: optional short display name used as the plugin's `label` in
  `GET /catalog` (and therefore in the CLI/GUI). When it is not set, the label
  falls back to `PLUGIN_DESCRIPTION`, then to the plugin name.
- `validate(self) -> bool`: return `True` when the plugin is configured and
  usable. **Return a `bool`**; `python -m PluginCore.validate` warns if it
  returns anything else (for example an `(ok, message)` tuple).

```python
def validate(self) -> bool:
    return bool(self.plugin_setting("api_key", default=""))
```

The default `validate()` simply checks that required schema fields and
`PLUGIN_DEPENDS` are present.

### 2. Search & browsing

```python
class QuoteBox(Plugin):
    PLUGIN_NAME = "quotebox"
    SUPPORTED_CMDLETS = frozenset({"search-file", "download-file"})

    def search(self, query, limit=50, filters=None, **kwargs):
        base = str(self.plugin_setting("base_url", default="https://quotes.example.com")).rstrip("/")
        try:
            response = http.HTTPClient(timeout=10).get(f"{base}/search", params={"q": query})
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            logger.debug(f"quotebox search failed: {exc}")
            return []
        out = []
        for item in (data or {}).get("results", [])[: max(0, int(limit))]:
            out.append(SearchResult(table="quotebox", title=item["text"], path=item["url"],
                                    columns=[("Author", item.get("author", ""))]))
        return out
```

- `SUPPORTED_CMDLETS` must list `"search-file"` for `search()` to be used.
- `SearchResult` fields: `table` (your table name), `title`, `path`
  (URL or identifier used later by `download()`), `media_kind`, `columns`
  (extra `(name, value)` pairs shown in the table), `full_metadata`
  (plugin data passed to later stages), `annotations`/`tag`.
- Respect `limit` and keep `search()` tolerant of timeouts and bad responses;
  return `[]` on failure.
- `QUERY_ARG_CHOICES` declares `-query` fields offered by completion, e.g.
  `{"artist": (), "album": ("lp", "ep")}`. An empty tuple still offers
  `artist:`.

### 3. Downloading files

Implement `download(self, result, output_dir) -> Optional[Path]` and list
`"download-file"` in `SUPPORTED_CMDLETS`. Use
`http.download_direct_file(...)` for plain HTTP downloads.

```python
from pathlib import Path
from typing import Optional

from PluginCore.api import SearchResult, http

def download(self, result: SearchResult, output_dir: Path) -> Optional[Path]:
    url = str(getattr(result, "path", "") or "")
    if not url.startswith(("http://", "https://")):
        return None
    downloaded = http.download_direct_file(url, Path(output_dir))
    return Path(downloaded.path) if downloaded is not None else None
```

> **Return a path, not the download result.** `download_direct_file()` returns
> a `DownloadMediaResult` object (or `None` on failure). `download()` must
> return the file path: `downloaded.path`. Older versions of this guide
> returned the `DownloadMediaResult` directly, which is wrong.

Then `file -search -plugin quotebox love | @1 | file -download` calls your
`download()`.

### 4. URL matching & auto-stages

```python
class QuoteBox(Plugin):
    ...
    URL_DOMAINS = ("quotes.example.com",)
    TABLE_AUTO_STAGES = {"quotebox": ["download-file"]}
```

- `URL_DOMAINS` lets pasted links from those hosts be routed to your plugin.
  Use `URL = ("magnet:",)` for scheme prefixes.
- `TABLE_AUTO_STAGES` tells the CLI what to do when a user selects `@N` from
  your table, e.g. append `download-file`. Only name tables and cmdlets your
  plugin implements.

### 5. Pipeline context

`pipeline_context` from `PluginCore.api` is the stable way to talk to the
running pipeline:

```python
from PluginCore.api import pipeline_context

pipeline_context.set_result_message("Unlocked 3 links.")   # message shown to the user
items = pipeline_context.get_last_result_items()            # rows from the previous stage
pipeline_context.set_last_result_table(table)               # show a follow-up table
pipeline_context.store_value("myplugin.token", token)       # share data between stages
token = pipeline_context.load_value("myplugin.token")
```

It also exposes progress, emitted items, stage context, and pipeline stop
helpers. Use it instead of importing `SYS.pipeline_state` directly.

### 6. GUI Tools

Declare tools with `PLUGIN_TOOLS` and implement `run_tool()`:

```python
PLUGIN_TOOLS = (
    {
        "id": "greet",
        "label": "Greet someone",
        "description": "Build a greeting.",
        "submit_label": "Greet",
        "fields": [{"key": "name", "label": "Name", "type": "text", "required": True}],
    },
)

def run_tool(self, tool_id, inputs):
    if tool_id != "greet":
        raise ValueError(f"Unknown tool: {tool_id}")
    name = str((inputs or {}).get("name") or "world").strip()
    return {"ok": True, "message": f"{self.greeting()}, {name}!"}
```

Tools are listed in `GET /tools` and shown in the GUI automatically. Run one
with `POST /tools/run`:

```bash
curl -s http://127.0.0.1:8765/tools/run -H "Content-Type: application/json" \
  -d '{"plugin": "greeter", "tool": "greet", "inputs": {"name": "Audrion"}}'
```

### 7. Custom HTTP routes

Plugins can add JSON endpoints without touching `medeia_api/server.py`:

```python
HTTP_ROUTES = {"GET /hello": "http_hello", "POST /echo": "http_echo"}

def http_hello(self, request):
    who = (request["query"].get("name") or ["world"])[0]
    return {"ok": True, "message": f"{self.greeting()}, {who}!"}

def http_echo(self, request):
    return 201, {"ok": True, "body": request["body"]}
```

- Each key is `"<METHOD> /<subpath>"` and maps to a handler method name.
- Routes are served at `/plugin/<name>/<subpath>`, e.g.
  `GET /plugin/greeter/hello?name=Audrion`.
- A handler receives `request` (with `query`, `body`, ...) and returns a
  dict (status 200) or a `(status, dict)` tuple.
- Routes are advertised in `/catalog`, and they are automatically protected by
  the API's Host validation, CORS allowlist, token check, and body limits. Send
  `X-Medeia-Token` like any other API call.

```bash
curl -s "http://127.0.0.1:8765/plugin/greeter/hello?name=Audrion" -H "X-Medeia-Token: $TOKEN"
```

### 8. Custom CLI commands

Extra commands (anything other than `file -search` / `file -download`) go in
`commands.py` next to `__init__.py`. Each command is a `Cmdlet` with
`summary`, `usage`, `examples`, and `detail` so `.help <command>` works.

```python
# plugins/greeter/commands.py
from SYS.cmdlet_spec import Cmdlet, CmdletArg
from PluginCore.api import pipeline_context


def _run(result, args, kwargs):
    name = " ".join(args).strip() or "world"
    pipeline_context.set_result_message(f"Hello, {name}!")
    return 0


CMDLET = Cmdlet(
    name="greet",
    summary="Print a greeting",
    usage="greet [name]",
    examples=["greet", "greet Audrion"],
    detail=["Provided by the greeter plugin."],
    arg=[CmdletArg("name", type="string", description="Who to greet")],
)
CMDLET.exec = _run
COMMANDS = [CMDLET]
```

> **Use `pipeline_context.set_result_message()` for output.** Commands run
> inside the API server, so `print()` and `logger.log()` only write to the
> server log; the CLI user never sees them. `set_result_message()` sends the
> text back to the CLI/GUI.

Then install the plugin (`.plugin -add greeter` or `.plugin -add ./greeter`); `greet Audrion` prints `Hello, Audrion!`.

`commands.py` works both for plugins installed under
`medeia-macina-api/plugins/` (loaded as `plugins.<name>.commands`) and for
plugins loaded from a directory on `MEDEIA_PLUGIN_PATH` / `MM_PLUGIN_PATH`.
Use relative imports (for example `from .helper import TEXT`) for your own
modules.

### 9. Dependencies

**Your own modules:** use relative imports so the plugin works wherever it is
installed:

```python
from .helper import normalize_name
```

**Third-party packages:** list them in `PLUGIN_REQUIRES` (or
`requirements.txt`) so `.plugin -add` / `.plugin -update` can install them,
and import them lazily inside the method that needs them so plugin discovery
never fails when the package is missing:

```python
PLUGIN_REQUIRES = ("beautifulsoup4",)

def search(self, query, limit=50, filters=None, **kwargs):
    from bs4 import BeautifulSoup   # lazy import
    ...
```

**Other plugins:** declare them in `PLUGIN_DEPENDS` and get them at runtime
with `get_plugin()`:

```python
from PluginCore.api import get_plugin

PLUGIN_DEPENDS = ("playwright",)

def screenshot(self, url):
    pw = get_plugin("playwright", self.config)
    ...
```

`.plugin -install` offers to install missing dependencies first.

### 10. Storage backends

If your plugin stores files (a library, a remote server, a local folder), it
can provide a storage backend. See `StorageBackend` (exported from
`PluginCore.api`, defined in `PluginCore/backend_base.py`) and the backend
registry in `PluginCore/backend_registry.py`. The default store is
`hydrusnetwork` unless `general.default_store` (or `MEDEIA_DEFAULT_STORE`)
says otherwise; resolve it with `PluginCore.api.default_store_plugin()`.

---

## Validation, testing & local install

### Validate

From the `medeia-macina-api` root:

```bash
python -m PluginCore.validate                    # all installed plugins
python -m PluginCore.validate plugins/greeter    # one plugin
```

The checker verifies the folder layout (`<name>/__init__.py`), that the class
subclasses `Plugin`, `PLUGIN_NAME`, the API version, that
`SUPPORTED_CMDLETS` match implemented methods, `config_schema()`, auto-stages,
and command help in `commands.py`. It exits non-zero on failure.

Plugins kept outside the repo validate the same way. Pass the plugin folder
directly, or set `MEDEIA_PLUGIN_PATH` (or `MM_PLUGIN_PATH`) to its parent
directory and validate by name:

```bash
python -m PluginCore.validate /path/to/my-plugins/greeter
MEDEIA_PLUGIN_PATH=/path/to/my-plugins python -m PluginCore.validate greeter
```

Storage backends defined by plugins on `MEDEIA_PLUGIN_PATH` are discovered by
the backend registry too.

### Install from a local folder

`.plugin -add` accepts a path to a plugin folder (one that contains
`__init__.py`) and copies it into `medeia-macina-api/plugins/<folder name>`:

```
.plugin -add /path/to/myplugin
.plugin -add ./myplugin          # relative to the current directory
.plugin -add ~/dev/myplugin
```

A bare name (`.plugin -add greeter`) is still looked up in the plugin catalog
or the configured source. To install a folder in the current directory by
name, prefix it with `./`. You can also point the plugin source at the
folder's **parent** directory and add it by name:

```
.plugin -source /path/to/my-plugins      # parent dir that contains greeter/
.plugin -add greeter
```

After installing, the running API refreshes its plugin list, so the new plugin
and its commands are available without restarting the server.

### Test with pytest

A small test can import your plugin class directly:

```python
# tests/test_plugin_greeter.py
from plugins.greeter import Greeter


def test_greeter_search():
    results = Greeter({}).search("Audrion", limit=2)
    assert len(results) == 2
    assert results[0].title == "Hello, Audrion!"


def test_greeter_respects_zero_limit():
    assert Greeter({}).search("Audrion", limit=0) == []
```

```bash
python -m pytest -q tests/test_plugin_greeter.py
```

For plugins that call HTTP APIs, mock `http.HTTPClient` or run a tiny local
server. For `download()`, use `tmp_path` and assert the returned path exists.

### Install from the plugin catalog

Published plugins live in the
[Medeia-Macina-Plugin](https://github.com/Noirdua/Medeia-Macina-Plugin) catalog:

```
.plugin -available
.plugin -add <name>
.plugin -update
.plugin -remove <name>
```

---

## Checklist

- [ ] `plugins/<name>/__init__.py` with a `Plugin` subclass; `PLUGIN_NAME` equals the folder name.
- [ ] `PLUGIN_VERSION`, `PLUGIN_AUTHOR`, `PLUGIN_DESCRIPTION`, `PLUGIN_API_VERSION = 1`.
- [ ] Imports come from `PluginCore.api`; own modules use relative imports.
- [ ] `SUPPORTED_CMDLETS` lists only what you implement.
- [ ] Settings declared with `CONFIG_SCHEMA = [...]` or `config_schema()`; `validate()` returns `bool`.
- [ ] `download()` returns a `Path` (use `result.path` from `download_direct_file`).
- [ ] Custom commands in `commands.py` report output with `pipeline_context.set_result_message()`.
- [ ] `python -m PluginCore.validate plugins/<name>` (or the path to your plugin folder) passes.
- [ ] Installed with `.plugin -add <name>` or `.plugin -add /path/to/<name>`; restart the API only if you copied or edited files by hand.

## Reference

- `PluginCore/api.py`: the versioned SDK boundary.
- `PluginCore/base.py`: `Plugin` and `SearchResult`.
- `PluginCore/backend_base.py`: `StorageBackend`.
- `plugins/README.md`: the `plugins/` install directory.
- Existing plugins in the [Medeia-Macina-Plugin](https://github.com/Noirdua/Medeia-Macina-Plugin) catalog show real-world patterns (`hello` is a small starter template).
