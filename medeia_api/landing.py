"""Public install/landing page served at the API root."""

from __future__ import annotations

import html
import os


BOOTSTRAP_URL = (
    os.environ.get("MM_BOOTSTRAP_URL")
    or "https://raw.githubusercontent.com/Noirdua/medeia-macina-api/main/scripts/bootstrap.py"
)
REPO_URL = "https://github.com/Noirdua/medeia-macina-api"


def _quick_command(python_cmd: str) -> str:
    return (
        f"{python_cmd} -c \"import urllib.request; exec(compile("
        f"urllib.request.urlopen('{BOOTSTRAP_URL}', timeout=30).read().decode(), "
        f"'bootstrap.py', 'exec'))\" --frontend api --yes"
    )


def _interactive_command(python_cmd: str) -> str:
    return (
        f"{python_cmd} -c \"import urllib.request; exec(compile("
        f"urllib.request.urlopen('{BOOTSTRAP_URL}', timeout=30).read().decode(), "
        f"'bootstrap.py', 'exec'))\""
    )


def render_landing_page() -> str:
    win_quick = html.escape(_quick_command("python"))
    posix_quick = html.escape(_quick_command("python3"))
    win_interactive = html.escape(_interactive_command("python"))
    posix_interactive = html.escape(_interactive_command("python3"))
    repo_link = html.escape(REPO_URL, quote=True)
    bootstrap_link = html.escape(
        "https://github.com/Noirdua/medeia-macina-api/blob/main/scripts/bootstrap.py",
        quote=True,
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Medeia-Macina API — Install</title>
<style>
  :root {{
    color-scheme: dark;
    --bg: #0b0d12;
    --panel: #141923;
    --panel-2: #0e131c;
    --border: #283244;
    --text: #e8edf6;
    --muted: #9aa8bd;
    --accent: #7cc4ff;
    --accent-2: #b99cff;
    --ok: #65d6a6;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    background:
      radial-gradient(900px 500px at 15% -10%, rgba(124, 196, 255, .16), transparent 60%),
      radial-gradient(800px 500px at 100% 0%, rgba(185, 156, 255, .13), transparent 60%),
      var(--bg);
    color: var(--text);
    font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    line-height: 1.55;
  }}
  main {{ max-width: 980px; margin: 0 auto; padding: 42px 20px 64px; }}
  header {{ margin-bottom: 28px; }}
  .eyebrow {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 4px 10px;
    border: 1px solid var(--border);
    border-radius: 999px;
    color: var(--muted);
    font-size: 12px;
    letter-spacing: .08em;
    text-transform: uppercase;
  }}
  h1 {{
    margin: 14px 0 8px;
    font-size: clamp(30px, 5vw, 46px);
    line-height: 1.08;
    letter-spacing: -0.02em;
  }}
  h1 span {{
    background: linear-gradient(90deg, var(--accent), var(--accent-2));
    -webkit-background-clip: text;
    background-clip: text;
    color: transparent;
  }}
  p.lede {{ margin: 0; max-width: 720px; color: var(--muted); font-size: 16px; }}
  .card {{
    margin-top: 18px;
    padding: 20px;
    border: 1px solid var(--border);
    border-radius: 16px;
    background: rgba(20, 25, 35, .86);
    box-shadow: 0 18px 50px rgba(0, 0, 0, .22);
  }}
  .card h2 {{ margin: 0 0 6px; font-size: 18px; }}
  .card p {{ margin: 0 0 12px; color: var(--muted); font-size: 14px; }}
  .platforms {{
    display: inline-flex;
    gap: 6px;
    padding: 4px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--panel-2);
    margin-bottom: 12px;
  }}
  .platforms button {{
    border: 0;
    background: transparent;
    color: var(--muted);
    padding: 7px 12px;
    border-radius: 7px;
    font: inherit;
    font-size: 13px;
    cursor: pointer;
  }}
  .platforms button.active {{
    background: #223047;
    color: var(--text);
  }}
  .platform-panel {{ display: none; }}
  .platform-panel.active {{ display: block; }}
  .command {{
    display: flex;
    gap: 10px;
    align-items: stretch;
    margin: 10px 0 14px;
  }}
  pre {{
    flex: 1;
    min-width: 0;
    margin: 0;
    padding: 12px 14px;
    overflow-x: auto;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: #070a0f;
    color: #d7e6ff;
    font: 12.5px/1.55 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  button.copy {{
    flex: 0 0 auto;
    align-self: flex-start;
    padding: 9px 12px;
    border: 1px solid var(--border);
    border-radius: 9px;
    background: #1c2637;
    color: var(--text);
    font: inherit;
    font-size: 13px;
    cursor: pointer;
  }}
  button.copy:hover {{ border-color: var(--accent); }}
  button.copy.copied {{ color: var(--ok); border-color: var(--ok); }}
  .label {{
    margin: 10px 0 0;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: .06em;
    text-transform: uppercase;
    color: var(--muted);
  }}
  .hint {{ font-size: 13px; color: var(--muted); margin: 0 0 8px; }}
  .options {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 10px;
    margin-top: 12px;
  }}
  .option {{
    padding: 12px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--panel-2);
    font-size: 13px;
    color: var(--muted);
  }}
  .option code {{ color: var(--text); }}
  .option strong {{ display: block; color: var(--text); margin-bottom: 2px; }}
  footer {{
    margin-top: 22px;
    color: var(--muted);
    font-size: 13px;
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
  }}
  a {{ color: var(--accent); text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
<main>
  <header>
    <div class="eyebrow">Medeia-Macina</div>
    <h1>Install the <span>API</span> in one paste.</h1>
    <p class="lede">
      No manual download or clone needed. These commands fetch the official
      <code>bootstrap.py</code> from GitHub and run it with Python; the installer
      creates a virtual environment, installs dependencies, and sets up the API.
      Requires Python 3.9+ and Git on PATH.
    </p>
  </header>

  <section class="card">
    <h2>Quick API install</h2>
    <p>
      Installs an API-only setup non-interactively. By default it creates
      <code>Medeia-Macina-API</code> in your current folder on Windows or your home folder on Linux/macOS.
      Add <code>--install-dir "…"</code> before <code>--frontend api</code> to choose a folder.
    </p>
    <div class="platforms" role="tablist" aria-label="Operating system">
      <button type="button" class="active" data-platform="windows" role="tab">Windows</button>
      <button type="button" data-platform="posix" role="tab">Linux / macOS</button>
    </div>
    <div class="platform-panel active" data-platform-panel="windows">
      <div class="command">
        <pre id="cmd-win-quick">{win_quick}</pre>
        <button type="button" class="copy" data-copy="cmd-win-quick">Copy</button>
      </div>
      <div class="command">
        <pre id="cmd-win-interactive">{win_interactive}</pre>
        <button type="button" class="copy" data-copy="cmd-win-interactive">Copy interactive</button>
      </div>
    </div>
    <div class="platform-panel" data-platform-panel="posix">
      <div class="command">
        <pre id="cmd-posix-quick">{posix_quick}</pre>
        <button type="button" class="copy" data-copy="cmd-posix-quick">Copy</button>
      </div>
      <div class="command">
        <pre id="cmd-posix-interactive">{posix_interactive}</pre>
        <button type="button" class="copy" data-copy="cmd-posix-interactive">Copy interactive</button>
      </div>
    </div>
    <p class="hint">
      The interactive command opens the installer menu so you can choose API, Web GUI only,
      CLI, Hydrus extras, or a custom install location. The quick command uses
      <code>--frontend api --yes</code> to skip prompts.
    </p>
    <div class="options">
      <div class="option"><strong>API only</strong><code>--frontend api --yes</code></div>
      <div class="option"><strong>Web GUI only (npm)</strong><code>--frontend gui --yes</code></div>
      <div class="option"><strong>CLI + API + Web GUI</strong><code>--frontend both --yes</code></div>
      <div class="option"><strong>CLI frontend</strong><code>--frontend cli</code> (prompts for CLI location, clones only CLI, frontend-only venv; connects to API over HTTP)</div>
      <div class="option"><strong>Custom destination</strong><code>--install-dir "C:\\Medeia-Macina-API"</code></div>
    </div>
  </section>

  <section class="card">
    <h2>After installing</h2>
    <p>Start the API from the installed folder:</p>
    <div class="command">
      <pre id="cmd-start">python run_api.py --start</pre>
      <button type="button" class="copy" data-copy="cmd-start">Copy</button>
    </div>
    <p class="hint">
      The default API address is <code>http://127.0.0.1:8765</code>. Use
      <code>python run_api.py --status</code> or <code>--stop</code> to manage the service.
    </p>
  </section>

  <footer>
    <a href="{repo_link}">GitHub repository</a>
    <a href="{bootstrap_link}">scripts/bootstrap.py</a>
    <span>API page · Medeia-Macina</span>
  </footer>
</main>
<script>
  (function () {{
    var buttons = document.querySelectorAll('.platforms button');
    buttons.forEach(function (button) {{
      button.addEventListener('click', function () {{
        var platform = button.getAttribute('data-platform');
        buttons.forEach(function (item) {{ item.classList.toggle('active', item === button); }});
        document.querySelectorAll('.platform-panel').forEach(function (panel) {{
          panel.classList.toggle('active', panel.getAttribute('data-platform-panel') === platform);
        }});
      }});
    }});
    document.querySelectorAll('button.copy').forEach(function (button) {{
      button.addEventListener('click', function () {{
        var target = document.getElementById(button.getAttribute('data-copy'));
        if (!target) return;
        var text = target.textContent || '';
        var done = function () {{
          var previous = button.textContent;
          button.textContent = 'Copied';
          button.classList.add('copied');
          window.setTimeout(function () {{
            button.textContent = previous;
            button.classList.remove('copied');
          }}, 1500);
        }};
        if (navigator.clipboard && window.isSecureContext) {{
          navigator.clipboard.writeText(text).then(done).catch(fallback);
        }} else {{
          fallback();
        }}
        function fallback() {{
          var area = document.createElement('textarea');
          area.value = text;
          area.style.position = 'fixed';
          area.style.opacity = '0';
          document.body.appendChild(area);
          area.select();
          try {{ document.execCommand('copy'); done(); }} catch (err) {{}}
          document.body.removeChild(area);
        }}
      }});
    }});
  }})();
</script>
</body>
</html>
"""
