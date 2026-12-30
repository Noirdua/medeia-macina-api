"""Detect and install DjVuLibre, the external dependency used to read DjVu books.

This module uses only the standard library so scripts/bootstrap.py can load it
directly from the installed checkout before the API package is installed.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

TOOLS = ("ddjvu", "djvutxt")
STATE_FILE = Path("data") / "djvulibre-install.json"
SOURCEFORGE = "https://sourceforge.net/projects/djvu/"
WINDOWS_COMMAND = [
    "winget", "install", "--id", "DjVuLibre.DjView", "-e", "--silent",
    "--accept-package-agreements", "--accept-source-agreements",
]
INSTALL_TIMEOUT = 15 * 60

_LOCK = threading.Lock()
_attempted_roots = set()
_installing = False


def _system() -> str:
    return platform.system().lower()


def _log(message: str) -> None:
    try:
        stream = sys.stdout
        if stream is not None:
            stream.write(f"[DjVuLibre] {message}\n")
            stream.flush()
    except Exception:
        pass


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except Exception:
        return False


def _windows_registry() -> Dict[str, List[str]]:
    """Read current Windows PATH and DjVuLibre install folders from the registry.

    The environment of an already running process does not change when an
    installer updates the system environment, so read the registry directly.
    """
    result: Dict[str, List[str]] = {"dirs": [], "paths": []}
    if _system() != "windows":
        return result
    try:
        import winreg  # type: ignore
    except ImportError:
        return result

    def read(hive: Any, key: str, name: str, view: int = 0) -> str:
        try:
            with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                value, _ = winreg.QueryValueEx(handle, name)
                return os.path.expandvars(str(value)) if value else ""
        except OSError:
            return ""

    try:
        for hive, key in (
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            (winreg.HKEY_CURRENT_USER, "Environment"),
        ):
            value = read(hive, key, "Path")
            if value:
                result["paths"].extend(p for p in value.split(";") if p)
        views = [getattr(winreg, "KEY_WOW64_32KEY", 0), getattr(winreg, "KEY_WOW64_64KEY", 0)]
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in views:
                # The official DjVuLibre installer records its folder here.
                key = r"Software\Microsoft\Windows\CurrentVersion\App Paths\djview.exe"
                folder = read(hive, key, "Path", view)
                if not folder:
                    viewer = read(hive, key, "", view)
                    if viewer:
                        folder = str(Path(viewer).parent)
                if folder:
                    result["dirs"].append(folder)
    except Exception:
        pass
    return result


def find_tool(tool: str, registry: Optional[Dict[str, List[str]]] = None) -> Optional[str]:
    """Locate a DjVuLibre tool the same way the foliate reader plugin does."""
    override = os.environ.get("MEDEIA_DJVULIBRE_DIR", "").strip()
    if override:
        for candidate in (Path(override) / tool, Path(override) / f"{tool}.exe"):
            if _is_file(candidate):
                return str(candidate)
    found = shutil.which(tool)
    if found:
        return found
    if _system() == "windows":
        # DjVuLibre.DjView is a 32-bit machine installer:
        # $PROGRAMFILES\DjVuLibre -> C:\Program Files (x86)\DjVuLibre.
        roots = []
        for env in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
            value = os.environ.get(env)
            if value:
                roots.append(Path(value))
        roots.extend([Path(r"C:\Program Files (x86)"), Path(r"C:\Program Files")])
        folders = []
        for root in roots:
            folders.extend([root / "DjVuLibre", root / "Programs" / "DjVuLibre"])
        reg = _windows_registry() if registry is None else registry
        folders.extend(Path(d) for d in reg.get("dirs", []))
        folders.extend(Path(d) for d in reg.get("paths", []) if "djvu" in d.lower())
        for folder in folders:
            for candidate in (folder / f"{tool}.exe", folder / "bin" / f"{tool}.exe"):
                if _is_file(candidate):
                    return str(candidate)
        return None
    for folder in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
        candidate = Path(folder) / tool
        if _is_file(candidate):
            return str(candidate)
    return None


def detect() -> Dict[str, Optional[str]]:
    registry = _windows_registry() if _system() == "windows" else {}
    return {tool: find_tool(tool, registry) for tool in TOOLS}


def _complete(tools: Dict[str, Optional[str]]) -> bool:
    return all(tools.get(tool) for tool in TOOLS)


def refresh_path(tools: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Optional[str]]:
    """Add newly installed tools to this process's PATH; no reboot is needed."""
    tools = detect() if tools is None else tools
    current = os.environ.get("PATH", "")
    entries = current.split(os.pathsep) if current else []

    def norm(value: str) -> str:
        value = value.rstrip("\\/") or value
        return value.lower() if _system() == "windows" else value

    known = {norm(entry) for entry in entries}
    changed = False
    for found in tools.values():
        if not found:
            continue
        folder = str(Path(found).parent)
        if norm(folder) not in known:
            entries.append(folder)
            known.add(norm(folder))
            changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(entries)
    return tools


def _read_state(root: Path) -> Dict[str, Any]:
    path = root / STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"attempted": True}
    except FileNotFoundError:
        return {}
    except Exception:
        # An unreadable marker still means a previous run tried; don't repeat it.
        return {"attempted": True} if path.exists() else {}


def _write_state(root: Path, state: str, error: str = "") -> bool:
    path = root / STATE_FILE
    data = {"attempted": True, "state": state, "platform": _system(), "time": int(time.time())}
    if error:
        data["error"] = error[:1000]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(str(temp), str(path))
        return True
    except Exception as exc:
        _log(f"Could not save the installation record to {path}: {exc}")
        return False


@contextlib.contextmanager
def _process_lock(root: Path):
    """Non-blocking cross-process lock, released by the OS if the process exits."""
    handle = None
    acquired = True
    try:
        path = root / STATE_FILE.parent / "djvulibre-install.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(str(path), "a+b")
    except OSError:
        handle = None
    try:
        if handle is not None:
            try:
                if os.name == "nt":
                    import msvcrt  # type: ignore

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                acquired = False
        yield acquired
    finally:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


def manual_instructions(system: Optional[str] = None) -> str:
    system = system or _system()
    if system == "windows":
        return (
            "Run: winget install --id DjVuLibre.DjView -e "
            f"or download the installer from {SOURCEFORGE}"
        )
    if system == "darwin":
        return f"Install Homebrew from https://brew.sh and run: brew install djvulibre (or see {SOURCEFORGE})"
    return f"Run: sudo apt-get install -y djvulibre-bin (or see {SOURCEFORGE})"


def _run(cmd: List[str], timeout: int = INSTALL_TIMEOUT) -> subprocess.CompletedProcess:
    kwargs: Dict[str, Any] = {}
    if _system() == "windows":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["HOMEBREW_NO_AUTO_UPDATE"] = env.get("HOMEBREW_NO_AUTO_UPDATE", "1")
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=env,
        **kwargs,
    )


class _Unavailable(Exception):
    pass


def _install_command(system: str) -> List[str]:
    if system == "windows":
        if shutil.which("winget"):
            return list(WINDOWS_COMMAND)
        local = os.environ.get("LOCALAPPDATA")
        if local:
            winget = Path(local) / "Microsoft" / "WindowsApps" / "winget.exe"
            if _is_file(winget):
                return [str(winget)] + WINDOWS_COMMAND[1:]
        raise _Unavailable("winget is not available")
    if system == "darwin":
        brew = shutil.which("brew")
        if not brew:
            for candidate in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
                if _is_file(Path(candidate)):
                    brew = candidate
                    break
        if brew:
            return [brew if not shutil.which("brew") else "brew", "install", "djvulibre"]
        raise _Unavailable("Homebrew is not available")
    if system == "linux":
        if not shutil.which("apt-get"):
            raise _Unavailable("apt-get is not available")
        command = ["apt-get", "install", "-y", "djvulibre-bin"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return command
        if shutil.which("sudo"):
            check = _run(["sudo", "-n", "true"], timeout=10)
            if check.returncode == 0:
                return ["sudo", "-n"] + command
        raise _Unavailable("installing requires root or passwordless sudo")
    raise _Unavailable(f"automatic installation is not supported on {system or 'this platform'}")


def status(root: Optional[Path] = None) -> Dict[str, Any]:
    """Return a read-only status; never installs anything."""
    try:
        if root is None:
            from medeia_api.runtime import workspace_root

            root = workspace_root()
        tools = detect()
        state = _read_state(Path(root))
        installed = _complete(tools)
        result: Dict[str, Any] = {
            "installed": installed,
            "status": "installed" if installed else ("installing" if _installing else "missing"),
            "ddjvu": tools.get("ddjvu"),
            "djvutxt": tools.get("djvutxt"),
            "install_attempted": bool(state.get("attempted")),
        }
        if not installed:
            if state.get("error"):
                result["error"] = state["error"]
            result["install_hint"] = manual_instructions()
        return result
    except Exception as exc:
        return {"installed": False, "status": "unknown", "error": str(exc)}


def describe(info: Dict[str, Any]) -> str:
    if info.get("installed"):
        return f"DjVuLibre: installed (ddjvu: {info.get('ddjvu')}; djvutxt: {info.get('djvutxt')})"
    if info.get("status") == "installing":
        return "DjVuLibre: installing"
    return "DjVuLibre: " + str(info.get("status") or "missing")


def ensure_djvulibre(root: Path, force: bool = False) -> Dict[str, Any]:
    """Install DjVuLibre once if needed. Logs failures and never raises."""
    global _installing
    root = Path(root)
    if not _LOCK.acquire(blocking=False):
        return status(root)
    try:
        with _process_lock(root) as acquired:
            tools = detect()
            if _complete(tools):
                refresh_path(tools)
                _log(describe({"installed": True, **tools}))
                return status(root)
            if not acquired:
                _log("DjVuLibre is being installed by another process.")
                return status(root)
            key = str(root)
            if not force and (key in _attempted_roots or _read_state(root).get("attempted")):
                _log(
                    "DjVuLibre: missing; automatic installation was already attempted. "
                    f"{manual_instructions()}. To retry: python run_api.py --install-deps"
                )
                return status(root)

            _attempted_roots.add(key)
            # Record before running so a crash or reboot during installation
            # does not make every later start launch the installer again.
            saved = _write_state(root, "installing")
            _installing = True
            error = ""
            try:
                if not saved and not force:
                    raise _Unavailable("could not record the automatic installation attempt")
                command = _install_command(_system())
                _log("Installing DjVuLibre: " + " ".join(command))
                result = _run(command)
                output = (result.stdout or "").strip()
                if result.returncode != 0:
                    error = f"{command[0]} exited with code {result.returncode}"
                    if output:
                        error += ": " + output[-600:]
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            finally:
                _installing = False

            tools = refresh_path(detect())
            if _complete(tools):
                _write_state(root, "installed")
                _log(describe({"installed": True, **tools}))
            else:
                if not error:
                    missing = ", ".join(tool for tool in TOOLS if not tools.get(tool))
                    error = f"installation finished but could not find {missing}"
                _write_state(root, "failed", error)
                _log(
                    f"DjVuLibre could not be installed automatically ({error}). "
                    f"The API will continue to run; DjVu books need DjVuLibre. "
                    f"{manual_instructions()}. To retry: python run_api.py --install-deps"
                )
    except Exception as exc:
        _log(f"DjVuLibre setup failed ({exc}). The API will continue to run. {manual_instructions()}")
    finally:
        _LOCK.release()
    return status(root)


def record_skipped(root: Path) -> None:
    try:
        _write_state(Path(root), "skipped")
    except Exception:
        pass


def needs_first_install(root: Path) -> bool:
    try:
        root = Path(root)
        if os.environ.get("MEDEIA_NO_AUTO_INSTALL_DJVULIBRE", "").strip().lower() in {"1", "true", "yes"}:
            return False
        return not _read_state(root).get("attempted") and not _complete(detect())
    except Exception:
        return False


def start_background_install() -> Optional[threading.Thread]:
    """Start the first-run check without delaying API startup."""
    try:
        from medeia_api.runtime import workspace_root

        root = workspace_root()

        def worker() -> None:
            try:
                disabled = os.environ.get("MEDEIA_NO_AUTO_INSTALL_DJVULIBRE", "").strip().lower()
                if disabled in {"1", "true", "yes"}:
                    tools = refresh_path(detect())
                    _log(describe({"installed": _complete(tools), **tools}) + " (automatic installation disabled)")
                    return
                ensure_djvulibre(root)
            except Exception as exc:
                _log(f"DjVuLibre setup failed: {exc}")

        thread = threading.Thread(target=worker, name="medeia-djvulibre", daemon=True)
        thread.start()
        return thread
    except Exception as exc:
        _log(f"Could not start DjVuLibre setup: {exc}")
        return None
