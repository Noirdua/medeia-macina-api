from __future__ import annotations

import importlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from SYS.hidden_subprocess import hidden_subprocess_kwargs
from SYS.logger import log
from SYS.rich_display import stdout_console


def windowless_python(python_exe: Any) -> str:
    """Prefer ``pythonw.exe`` for background Python children on Windows.

    A venv's ``python.exe`` is the ``venvlauncher`` redirector, which starts the
    real base ``python.exe`` with creation flags 0. When the redirector itself
    has no console (the API runs under ``pythonw`` after ``run_api.py --start``,
    and the child is started with CREATE_NO_WINDOW), that base interpreter gets
    a brand-new *visible* console window that flashes and closes. The venv's
    ``pythonw.exe`` is the windowed redirector and starts the windowed base
    ``pythonw.exe``, which never allocates a console. Output is still captured
    through pipes.
    """
    text = str(python_exe)
    if os.name != "nt":
        return text
    # Pure string handling: works regardless of the pathlib flavour.
    head, tail = os.path.split(text)
    if tail.lower() == "python.exe":
        candidate = os.path.join(head, "pythonw.exe") if head else "pythonw.exe"
        try:
            if os.path.isfile(candidate):
                return candidate
        except Exception:
            pass
    return text


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", str(name or "")).lower()


def requirement_satisfied(requirement: str, site_dir: Optional[Path] = None) -> bool:
    """Return True when an installed distribution already satisfies ``requirement``.

    Checked in-process with ``importlib.metadata`` so no pip subprocess is
    spawned. Unknown requirements (URLs, local paths, VCS) return False so pip
    still handles them.
    """
    text = str(requirement or "").strip()
    if not text or text.startswith(("#", "-")):
        return False
    if "://" in text or " @ " in text or text.startswith((".", "/", "\\")):
        return False

    distributions = None
    if site_dir is not None:
        try:
            distributions = list(importlib.metadata.distributions(path=[str(site_dir)]))
        except Exception:
            distributions = None

    def _version(name: str) -> Optional[str]:
        if distributions is not None:
            wanted = _normalize_dist_name(name)
            for dist in distributions:
                try:
                    dist_name = str(dist.metadata["Name"] or "")
                except Exception:
                    continue
                if _normalize_dist_name(dist_name) == wanted:
                    return str(dist.version)
            return None
        try:
            return importlib.metadata.version(name)
        except Exception:
            return None

    try:
        from packaging.requirements import Requirement
    except Exception:
        Requirement = None  # type: ignore[assignment]

    if Requirement is None:
        # Conservative fallback: only bare names without specifiers/markers.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", text):
            return False
        return _version(text) is not None
    try:
        req = Requirement(text)
    except Exception:
        return False
    try:
        if req.marker is not None and not req.marker.evaluate():
            return True  # does not apply to this environment
    except Exception:
        return False
    installed = _version(req.name)
    if installed is None:
        return False
    if req.specifier:
        try:
            if not req.specifier.contains(installed, prereleases=True):
                return False
        except Exception:
            return False
    for extra in sorted(req.extras or []):
        try:
            deps = importlib.metadata.requires(req.name) or []
        except Exception:
            return False
        for dep in deps:
            try:
                dep_req = Requirement(dep)
            except Exception:
                continue
            marker = dep_req.marker
            if marker is None or "extra" not in str(marker):
                continue
            try:
                if not marker.evaluate({"extra": extra}):
                    continue
            except Exception:
                return False
            if not requirement_satisfied(dep, site_dir):
                return False
    return True


def missing_requirements(requirements: List[str], site_dir: Optional[Path] = None) -> List[str]:
    """Requirements not already satisfied, de-duplicated, original order kept."""
    missing: List[str] = []
    seen: set = set()
    for raw in requirements or []:
        text = str(raw or "").strip()
        if not text or text.startswith("#"):
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        if not requirement_satisfied(text, site_dir):
            missing.append(text)
    return missing


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in {"1", "true", "yes", "on"}:
        return True
    if s in {"0", "false", "no", "off"}:
        return False
    return default


def _is_pytest() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _try_import(module: str) -> bool:
    try:
        importlib.import_module(module)
        return True
    except Exception:
        return False


_FLORENCEVISION_DEPENDENCIES: List[Tuple[str, str]] = [
    ("transformers", "transformers>=4.45.0"),
    ("torch", "torch>=2.4.0"),
    ("PIL", "Pillow>=10.0.0"),
    ("einops", "einops>=0.8.0"),
    ("timm", "timm>=1.0.0"),
]

_PROVIDER_DEPENDENCIES: Dict[str, List[Tuple[str, str]]] = {
    "telegram": [
        ("telethon", "telethon>=1.36.0"),
        ("cryptg", "cryptg"),
    ],
    "soulseek": [("aioslsk", "aioslsk>=1.6.0")],
}

def florencevision_missing_modules() -> List[str]:
    return [
        requirement
        for import_name, requirement in _FLORENCEVISION_DEPENDENCIES
        if not _try_import(import_name)
    ]


def _provider_missing_modules(config: Dict[str, Any]) -> Dict[str, List[str]]:
    missing: Dict[str, List[str]] = {}
    plugin_cfg = (config or {}).get("plugin")
    if not isinstance(plugin_cfg, dict):
        return missing

    for provider_name, requirements in _PROVIDER_DEPENDENCIES.items():
        block = plugin_cfg.get(provider_name)
        if not isinstance(block, dict) or not block:
            continue
        missing_for_provider = [
            requirement
            for import_name, requirement in requirements
            if not _try_import(import_name)
        ]
        if missing_for_provider:
            missing[provider_name] = missing_for_provider
    return missing


def _workspace_root_for_plugins() -> Path:
    try:
        from medeia_api.runtime import workspace_root

        return Path(workspace_root()).resolve()
    except Exception:
        return Path(__file__).resolve().parents[1]


def _venv_python_path(root: Path) -> Optional[Path]:
    candidates = [
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
        root / ".venv" / "bin" / "python3",
        root / "venv" / "Scripts" / "python.exe",
        root / "venv" / "bin" / "python",
        root / "venv" / "bin" / "python3",
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except Exception:
            continue
    return None


def _venv_site_packages(venv_python: Path) -> Optional[Path]:
    root = venv_python.parent.parent
    candidates: List[Path] = []
    if os.name == "nt":
        candidates.append(root / "Lib" / "site-packages")
    else:
        candidates.append(
            root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
        )
        try:
            candidates.extend(sorted((root / "lib").glob("python*/site-packages")))
        except Exception:
            pass
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate
        except Exception:
            continue
    return None


def _ensure_venv_pip(venv_python: Path) -> None:
    try:
        probe = subprocess.run(
            [windowless_python(venv_python), "-m", "pip", "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
            **hidden_subprocess_kwargs(),
        )
        if probe.returncode == 0:
            return
    except Exception:
        pass
    try:
        subprocess.run(
            [windowless_python(venv_python), "-m", "ensurepip", "--upgrade"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            **hidden_subprocess_kwargs(),
        )
    except Exception:
        pass


def _core_requirements_file(root: Optional[Path] = None) -> Optional[Path]:
    base = root if root is not None else _workspace_root_for_plugins()
    for candidate in (
        base / "scripts" / "requirements.txt",
        Path(__file__).resolve().parents[1] / "scripts" / "requirements.txt",
    ):
        try:
            if candidate.is_file():
                return candidate
        except Exception:
            continue
    return None


def _install_core_requirements(python_exe: str, site_dir: Optional[Path]) -> Tuple[bool, str]:
    req_file = _core_requirements_file()
    if req_file is not None:
        cmd = [
            windowless_python(python_exe), "-m", "pip", "install",
            "--disable-pip-version-check", "--no-cache-dir",
            "-r", str(req_file),
        ]
    else:
        cmd = [
            windowless_python(python_exe), "-m", "pip", "install",
            "--disable-pip-version-check", "--no-cache-dir",
            "httpx>=0.25.0", "requests>=2.31.0",
        ]
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
            **hidden_subprocess_kwargs(),
        )
        if proc.returncode == 0:
            _make_site_packages_visible(site_dir)
            importlib.invalidate_caches()
            return True, proc.stdout.strip() or "Core requirements installed"
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return False, out.strip() or f"core pip exited with code {proc.returncode}"
    except Exception as exc:
        return False, str(exc)


def _python_has_modules(python_exe: str, modules: Tuple[str, ...]) -> bool:
    try:
        same = os.path.normcase(os.path.abspath(str(python_exe))) == os.path.normcase(
            os.path.abspath(str(sys.executable))
        )
    except Exception:
        same = Path(str(python_exe)) == Path(sys.executable)
    if same:
        for module in modules:
            try:
                importlib.import_module(module)
            except Exception:
                return False
        return True
    check = "; ".join(f"import {module}" for module in modules)
    try:
        proc = subprocess.run(
            [windowless_python(python_exe), "-c", check],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
            **hidden_subprocess_kwargs(),
        )
        return proc.returncode == 0
    except Exception:
        return False


def ensure_core_runtime_requirements(modules: Tuple[str, ...] = ("httpx", "requests")) -> Tuple[bool, str]:
    """Make core/plugin-shared runtime modules (notably httpx) importable.

    Checks the current interpreter and the managed workspace virtualenv; if a
    module is missing, installs the core requirements into a managed venv and
    exposes that venv's site-packages to the running API process.
    """
    need = tuple(str(module or "").strip() for module in modules if str(module or "").strip())
    if not need:
        return True, ""
    if _python_has_modules(sys.executable, need):
        return True, ""
    try:
        python_exe, site_dir = _plugin_pip_python()
    except Exception as exc:
        return False, str(exc)
    if _python_has_modules(python_exe, need):
        _make_site_packages_visible(site_dir)
        importlib.invalidate_caches()
        return True, ""
    ok, detail = _install_core_requirements(python_exe, site_dir)
    if ok and not _python_has_modules(sys.executable, need):
        _make_site_packages_visible(site_dir)
    return ok, detail


def _create_workspace_venv(root: Path) -> Optional[Path]:
    venv_dir = root / ".venv"
    try:
        venv_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [windowless_python(sys.executable), "-m", "venv", str(venv_dir)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            **hidden_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            return None
        venv_python = _venv_python_path(root)
        if venv_python is not None:
            _ensure_venv_pip(venv_python)
            _install_core_requirements(str(venv_python), _venv_site_packages(venv_python))
        return venv_python
    except Exception:
        return None


def _plugin_pip_python() -> Tuple[str, Optional[Path]]:
    """Choose a writable Python environment for plugin dependencies.

    When the API is already running from a virtualenv, use its interpreter.
    If it is running from an externally managed/system Python, reuse (or create)
    the workspace .venv and expose its site-packages to the current process so
    plugin imports work without requiring --break-system-packages.
    """
    try:
        in_venv = sys.prefix != sys.base_prefix or bool(os.environ.get("VIRTUAL_ENV"))
    except Exception:
        in_venv = False
    if in_venv:
        return sys.executable, _venv_site_packages(Path(sys.executable))
    root = _workspace_root_for_plugins()
    venv_python = _venv_python_path(root)
    if venv_python is None:
        venv_python = _create_workspace_venv(root)
    if venv_python is not None:
        return str(venv_python), _venv_site_packages(venv_python)
    return sys.executable, None


def plugin_dependency_python() -> str:
    python_exe, _site_dir = _plugin_pip_python()
    return python_exe


def _make_site_packages_visible(site_dir: Optional[Path]) -> None:
    if site_dir is None:
        return
    try:
        text = str(site_dir)
        if text and text not in sys.path:
            sys.path.append(text)
    except Exception:
        pass


def _pip_install(requirements: List[str]) -> Tuple[bool, str]:
    if not requirements:
        return True, "No requirements"

    try:
        ensure_core_runtime_requirements(("httpx", "requests"))
    except Exception:
        pass
    python_exe, site_dir = _plugin_pip_python()
    # Don't spawn pip (a venv python redirector plus its children) when every
    # requested requirement is already installed and satisfies its specifier.
    pending = missing_requirements(list(requirements))
    if not pending:
        _make_site_packages_visible(site_dir)
        return True, "Already satisfied: " + ", ".join(requirements)
    cmd = [windowless_python(python_exe), "-m", "pip", "install", "--upgrade", *pending]
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            **hidden_subprocess_kwargs(),
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0:
            _make_site_packages_visible(site_dir)
            importlib.invalidate_caches()
            return True, proc.stdout.strip() or "Installed"
        detail = out.strip() or f"pip exited with code {proc.returncode}"
        if "externally-managed-environment" in detail or "PEP 668" in detail:
            detail = (
                detail
                + "\n\nThe API is running under an externally managed system Python and no local .venv could be prepared. "
                + "Start the API from the installer's virtualenv (for example .venv/bin/python run_api.py --start) "
                + "or install the python3-venv/python3-full package so plugins can use a local virtualenv."
            )
        return False, detail
    except Exception as exc:
        return False, str(exc)


def _install_requirements(label: str, requirements: List[str]) -> None:
    if not requirements:
        return

    names = ", ".join(requirements)
    status_text = f"Installing {label} dependencies: {names}"
    try:
        with stdout_console().status(status_text, spinner="dots"):
            ok, detail = _pip_install(requirements)
    except Exception:
        log(f"[startup] {label} dependencies missing ({names}). Attempting auto-install...")
        ok, detail = _pip_install(requirements)

    if ok:
        log(f"[startup] {label} dependency install OK")
    else:
        log(f"[startup] {label} dependency auto-install failed. {detail}")


def deno_available() -> bool:
    if shutil.which("deno"):
        return True
    home = Path.home()
    candidates = [
        home / ".deno" / "bin" / ("deno.exe" if os.name == "nt" else "deno"),
        home / ".deno" / "bin" / "deno",
    ]
    return any(path.is_file() for path in candidates)


def ensure_deno(version: Optional[str] = None) -> Tuple[bool, str]:
    if deno_available():
        return True, "deno already installed"
    system = platform.system().lower()
    try:
        if system == "windows":
            if version:
                ver = version if str(version).startswith("v") else f"v{version}"
                ps_cmd = f"iwr https://deno.land/x/install/install.ps1 -useb | iex; Install-Deno -Version {ver}"
            else:
                ps_cmd = "iwr https://deno.land/x/install/install.ps1 -useb | iex"
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    ps_cmd,
                ],
                check=False,
                capture_output=True,
                text=True,
                **hidden_subprocess_kwargs(),
            )
        else:
            if version:
                ver = version if str(version).startswith("v") else f"v{version}"
                cmd = f"curl -fsSL https://deno.land/install.sh | sh -s {ver}"
            else:
                cmd = "curl -fsSL https://deno.land/install.sh | sh"
            proc = subprocess.run(
                ["sh", "-c", cmd],
                check=False,
                capture_output=True,
                text=True,
                **hidden_subprocess_kwargs(),
            )
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or "deno install failed").strip()
        if deno_available():
            return True, "deno installed"
        return False, "deno installed but not on PATH (add ~/.deno/bin)"
    except Exception as exc:
        return False, str(exc)


def maybe_auto_install_configured_tools(config: Dict[str, Any]) -> None:
    """Best-effort dependency auto-installer for configured plugins.

    This is intentionally conservative:
    - Only acts when a configuration block is present/enabled.
    - Skips under pytest.

    Current supported features: FlorenceVision, Telegram, Soulseek
    """
    if _is_pytest():
        return

    plugin_cfg = (config or {}).get("plugin")
    fv = plugin_cfg.get("florencevision") if isinstance(plugin_cfg, dict) else None
    if isinstance(fv, dict) and _as_bool(fv.get("enabled"), False):
        auto_install = _as_bool(fv.get("auto_install"), True)
        if auto_install:
            missing = florencevision_missing_modules()
            if missing:
                _install_requirements("FlorenceVision", missing)

    provider_missing = _provider_missing_modules(config)
    for provider_name, requirements in provider_missing.items():
        label = f"{provider_name.title()} plugin"
        _install_requirements(label, requirements)


__all__ = ["maybe_auto_install_configured_tools", "florencevision_missing_modules"]
