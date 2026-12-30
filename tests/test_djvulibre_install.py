import ast
import importlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from medeia_api import djvulibre as dj


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "api"
    root.mkdir()
    programs = tmp_path / "Program Files (x86)"
    programs.mkdir()
    state = {
        "root": root,
        "system": "windows",
        "programs": programs,
        "on_path": {},
        "managers": {"winget", "apt-get", "sudo", "brew"},
        "calls": [],
        "kwargs": [],
        "uid": 1000,
        "sudo": 0,
        "returncode": 0,
        "error": None,
        "installs": True,
        "bin": tmp_path / "unix-bin",
    }
    (root / "data").mkdir()
    monkeypatch.setattr(dj.platform, "system", lambda: state["system"])
    monkeypatch.setattr(dj, "_attempted_roots", set())
    monkeypatch.setattr(dj, "_installing", False)
    monkeypatch.setattr(dj, "_windows_registry", lambda: state.get("registry", {"dirs": [], "paths": []}))
    monkeypatch.setenv("PATH", str(tmp_path / "initial-bin"))
    monkeypatch.setenv("ProgramFiles(x86)", str(programs))
    for name in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path / name.replace("(", "").replace(")", "")))
    monkeypatch.delenv("MEDEIA_DJVULIBRE_DIR", raising=False)
    monkeypatch.delenv("MEDEIA_NO_AUTO_INSTALL_DJVULIBRE", raising=False)
    monkeypatch.setattr(dj.os, "geteuid", lambda: state["uid"], raising=False)

    original_is_file = dj._is_file

    def is_file(path):
        if str(path).startswith(("/usr/bin/", "/usr/local/bin/", "/opt/homebrew/bin/")):
            return False
        return original_is_file(path)

    monkeypatch.setattr(dj, "_is_file", is_file)

    def which(name, *args, **kwargs):
        if name in dj.TOOLS:
            if name in state["on_path"]:
                return state["on_path"][name]
            for folder in os.environ.get("PATH", "").split(os.pathsep):
                for candidate in (Path(folder) / name, Path(folder) / (name + ".exe")):
                    if candidate.is_file():
                        return str(candidate)
            return None
        return f"/mock/{name}" if name in state["managers"] else None

    def install():
        folder = programs / "DjVuLibre" if state["system"] == "windows" else state["bin"]
        folder.mkdir(parents=True, exist_ok=True)
        for tool in dj.TOOLS:
            path = folder / (tool + ".exe" if state["system"] == "windows" else tool)
            path.write_text("")
            if state["system"] != "windows":
                state["on_path"][tool] = str(path)

    def run(cmd, **kwargs):
        state["calls"].append(list(cmd))
        state["kwargs"].append(kwargs)
        if cmd[:2] == ["sudo", "-n"] and cmd[2:] == ["true"]:
            return subprocess.CompletedProcess(cmd, state["sudo"], stdout="")
        if state["error"] is not None:
            raise state["error"]
        if state["returncode"] == 0 and state["installs"]:
            install()
        return subprocess.CompletedProcess(cmd, state["returncode"], stdout="installer output")

    monkeypatch.setattr(dj.shutil, "which", which)
    monkeypatch.setattr(dj.subprocess, "run", run)
    state["install"] = install
    return state


@pytest.mark.parametrize("system", ["windows", "linux", "darwin"])
def test_existing_path_tools_skip_install(env, system):
    env["system"] = system
    env["on_path"] = {tool: str(env["root"] / tool) for tool in dj.TOOLS}
    result = dj.ensure_djvulibre(env["root"])
    assert result["installed"] is True
    assert env["calls"] == []
    assert not (env["root"] / dj.STATE_FILE).exists()


def test_windows_detects_program_files_and_updates_path(env, monkeypatch):
    folder = Path(os.environ["ProgramFiles"]) / "DjVuLibre"
    folder.mkdir(parents=True)
    for tool in dj.TOOLS:
        (folder / f"{tool}.exe").write_text("")
    assert dj.ensure_djvulibre(env["root"])["ddjvu"] == str(folder / "ddjvu.exe")
    assert env["calls"] == []
    assert str(folder) in os.environ["PATH"].split(os.pathsep)
    before = os.environ["PATH"]
    dj.refresh_path()
    assert os.environ["PATH"] == before


def test_windows_registry_custom_location(env):
    folder = env["root"] / "custom djvu"
    folder.mkdir()
    for tool in dj.TOOLS:
        (folder / f"{tool}.exe").write_text("")
    env["registry"] = {"dirs": [str(folder)], "paths": []}
    assert dj.ensure_djvulibre(env["root"])["installed"]
    assert env["calls"] == []
    assert dj.shutil.which("ddjvu") == str(folder / "ddjvu.exe")


def test_windows_installs_with_winget(env):
    result = dj.ensure_djvulibre(env["root"])
    assert env["calls"] == [[
        "winget", "install", "--id", "DjVuLibre.DjView", "-e", "--silent",
        "--accept-package-agreements", "--accept-source-agreements",
    ]]
    folder = env["programs"] / "DjVuLibre"
    assert result["installed"] is True
    assert result["ddjvu"] == str(folder / "ddjvu.exe")
    assert result["djvutxt"] == str(folder / "djvutxt.exe")
    assert str(folder) in os.environ["PATH"].split(os.pathsep)
    kwargs = env["kwargs"][0]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] > 0
    assert kwargs["creationflags"] == 0x08000000
    saved = json.loads((env["root"] / dj.STATE_FILE).read_text())
    assert saved["attempted"] is True and saved["state"] == "installed"


def test_partial_install_triggers_installer(env):
    env["on_path"] = {"ddjvu": str(env["root"] / "ddjvu.exe")}
    assert dj.ensure_djvulibre(env["root"])["installed"]
    assert len(env["calls"]) == 1


@pytest.mark.parametrize("uid,sudo,expected", [
    (0, 1, ["apt-get", "install", "-y", "djvulibre-bin"]),
    (1000, 0, ["sudo", "-n", "apt-get", "install", "-y", "djvulibre-bin"]),
])
def test_linux_installs_noninteractively(env, uid, sudo, expected):
    env.update(system="linux", uid=uid, sudo=sudo)
    assert dj.ensure_djvulibre(env["root"])["installed"]
    assert env["calls"][-1] == expected
    if uid == 0:
        assert env["calls"] == [expected]
    else:
        assert env["calls"][0] == ["sudo", "-n", "true"]


@pytest.mark.parametrize("has_sudo", [True, False])
def test_linux_without_privileges_only_prints_command(env, capsys, has_sudo):
    env.update(system="linux", sudo=1)
    if not has_sudo:
        env["managers"].remove("sudo")
    result = dj.ensure_djvulibre(env["root"])
    assert not result["installed"]
    assert env["calls"] == ([["sudo", "-n", "true"]] if has_sudo else [])
    assert "sudo apt-get install -y djvulibre-bin" in capsys.readouterr().out


def test_macos_installs_with_brew(env):
    env["system"] = "darwin"
    assert dj.ensure_djvulibre(env["root"])["installed"]
    assert env["calls"] == [["brew", "install", "djvulibre"]]


@pytest.mark.parametrize("system,hint", [
    ("windows", "winget install --id DjVuLibre.DjView -e"),
    ("linux", "sudo apt-get install -y djvulibre-bin"),
    ("darwin", "brew install djvulibre"),
])
def test_missing_package_manager_prints_manual_instructions(env, capsys, system, hint):
    env.update(system=system, managers=set())
    result = dj.ensure_djvulibre(env["root"])
    assert result["installed"] is False
    assert env["calls"] == []
    output = capsys.readouterr().out
    assert hint in output and "sourceforge.net/projects/djvu" in output


@pytest.mark.parametrize("failure", ["exit", "timeout", "oserror", "not_found"])
def test_failure_is_recorded_and_only_manual_retry_reinstalls(env, capsys, monkeypatch, failure):
    env["installs"] = False
    if failure == "exit":
        env["returncode"] = 1
    elif failure == "timeout":
        env["error"] = subprocess.TimeoutExpired("winget", 900)
    elif failure == "oserror":
        env["error"] = OSError("cannot start")
    result = dj.ensure_djvulibre(env["root"])
    assert result["installed"] is False
    assert result["status"] == "missing"
    assert len(env["calls"]) == 1
    output = capsys.readouterr().out
    assert "winget install --id DjVuLibre.DjView -e" in output
    assert "https://sourceforge.net/projects/djvu/" in output

    # Simulate a new process: only the persisted marker remains.
    monkeypatch.setattr(dj, "_attempted_roots", set())
    dj.ensure_djvulibre(env["root"])
    assert len(env["calls"]) == 1

    env.update(error=None, returncode=0, installs=True)
    assert dj.ensure_djvulibre(env["root"], force=True)["installed"]
    assert len(env["calls"]) == 2


def test_unwritable_marker_does_not_start_repeated_install(env, monkeypatch):
    monkeypatch.setattr(dj, "_write_state", lambda *a, **k: False)
    assert not dj.ensure_djvulibre(env["root"])["installed"]
    assert not dj.ensure_djvulibre(env["root"])["installed"]
    assert env["calls"] == []


def test_background_install_does_not_block_startup(env, monkeypatch):
    from medeia_api import runtime

    monkeypatch.setattr(runtime, "workspace_root", lambda: env["root"])
    release = threading.Event()
    entered = threading.Event()
    original = dj._run

    def slow(cmd, **kwargs):
        entered.set()
        release.wait(5)
        return original(cmd, **kwargs)

    monkeypatch.setattr(dj, "_run", slow)
    thread = dj.start_background_install()
    try:
        assert entered.wait(5)
        assert thread.is_alive() and thread.daemon
        assert dj.status(env["root"])["status"] == "installing"
    finally:
        release.set()
        thread.join(5)
    assert dj.status(env["root"])["installed"]


def test_disabled_background_install(env, monkeypatch):
    from medeia_api import runtime

    monkeypatch.setattr(runtime, "workspace_root", lambda: env["root"])
    monkeypatch.setenv("MEDEIA_NO_AUTO_INSTALL_DJVULIBRE", "1")
    dj.start_background_install().join(5)
    assert env["calls"] == []
    assert not dj.needs_first_install(env["root"])


def _bootstrap_function():
    source = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_install_djvulibre")
    namespace = {"Path": Path, "sys": sys}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), "exec"), namespace)
    return namespace["_install_djvulibre"]


def test_bootstrap_uses_shared_installer(env, monkeypatch):
    repo = Path(__file__).resolve().parents[1]
    helper = env["root"] / "medeia_api" / "djvulibre.py"
    helper.parent.mkdir()
    # Stub the loaded helper: the real shared module is covered by the tests above.
    helper.write_text(
        "from pathlib import Path\n"
        "def ensure_djvulibre(root):\n"
        "    (Path(root) / 'installed').write_text('yes')\n"
        "def detect():\n"
        "    return {'ddjvu': None, 'djvutxt': None}\n"
        "def record_skipped(root):\n"
        "    from medeia_api import djvulibre\n"
        "    djvulibre.record_skipped(root)\n",
        encoding="utf-8",
    )
    assert (repo / "medeia_api" / "djvulibre.py").is_file()
    install = _bootstrap_function()
    install(env["root"])
    assert (env["root"] / "installed").read_text() == "yes"
    install(env["root"], skip=True)
    assert not dj.ensure_djvulibre(env["root"])["installed"]
    assert env["calls"] == []


def test_bootstrap_djvu_failure_does_not_fail_install(tmp_path, capsys):
    _bootstrap_function()(tmp_path)
    assert "Continuing installation" in capsys.readouterr().err


def test_cli_install_deps_retries_without_starting_server(env, monkeypatch, capsys):
    from medeia_api import runtime

    cli = importlib.import_module("medeia_api.__main__")
    monkeypatch.setattr(runtime, "workspace_root", lambda: env["root"])
    monkeypatch.setattr(cli, "ensure_started", lambda: pytest.fail("server should not start"))
    dj.record_skipped(env["root"])
    monkeypatch.setattr(sys, "argv", ["run_api.py", "--install-deps"])
    assert cli.main() == 0
    assert len(env["calls"]) == 1
    monkeypatch.setattr(sys, "argv", ["run_api.py", "--install-deps", "--start"])
    assert cli.main() == 2


@pytest.mark.parametrize("owner", [True, False])
def test_cli_server_start_schedules_install_and_survives_errors(env, monkeypatch, owner):
    cli = importlib.import_module("medeia_api.__main__")
    started = []
    monkeypatch.setattr(sys, "argv", ["run_api.py"])
    monkeypatch.setattr(cli, "ensure_started", lambda: "http://127.0.0.1:8765")
    monkeypatch.setattr(cli, "owns_listener", lambda: owner)
    monkeypatch.setattr(cli, "_mark_warmup_started", lambda: None)
    monkeypatch.setattr(cli, "wait_for_shutdown", lambda: started.append("serving"))

    def start():
        started.append("djvu")
        raise RuntimeError("boom")

    monkeypatch.setattr(dj, "start_background_install", start)
    assert cli.main() == 0
    assert started == (["djvu", "serving"] if owner else [])


def test_status_endpoint_reports_djvulibre(env, monkeypatch):
    import http.client
    from http.server import ThreadingHTTPServer
    from medeia_api import runtime, server

    monkeypatch.setattr(runtime, "workspace_root", lambda: env["root"])
    monkeypatch.setattr(server.Handler, "_authorized", lambda self: True)
    monkeypatch.setattr(server.Handler, "settings", {}, raising=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        def get():
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            try:
                conn.request("GET", "/status")
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()

        code, body = get()
        assert code == 200
        assert body["djvulibre"]["installed"] is False
        assert env["calls"] == []
        env["install"]()
        code, body = get()
        assert code == 200
        assert body["djvulibre"]["installed"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
