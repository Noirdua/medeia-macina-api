from __future__ import annotations

import ast
import hashlib
import os
import sys
import shutil
import threading
import time
import stat
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from SYS.hidden_subprocess import hidden_subprocess_kwargs

DEFAULT_PLUGIN_SOURCE = "https://github.com/Noirdua/Medeia-Macina-Plugin.git"
DEFAULT_PLUGIN_SOURCE_BRANCH = "main"


def _sibling_plugin_source() -> Optional[Path]:
    try:
        from PluginCore.registry import _repo_root

        parent = _repo_root().parent
    except Exception:
        return None
    for name in (
        "Medeia-Macina-Plugin",
        "Medios-Macina-Plugin",
        "medeia-macina-plugin",
    ):
        candidate = parent / name
        try:
            if candidate.is_dir() and any(candidate.iterdir()):
                return candidate.resolve()
        except Exception:
            continue
    return None


def plugin_source_url(config: Optional[Dict[str, Any]] = None) -> str:
    import os

    for env_name in ("MM_PLUGIN_SOURCE", "MEDEIA_PLUGIN_SOURCE"):
        raw = str(os.environ.get(env_name, "") or "").strip()
        if raw:
            return raw
    if isinstance(config, dict):
        raw = str(config.get("plugin_source") or "").strip()
        if raw:
            return raw
    sibling = _sibling_plugin_source()
    if sibling is not None:
        return str(sibling)
    return DEFAULT_PLUGIN_SOURCE


def plugin_source_branch(config: Optional[Dict[str, Any]] = None) -> str:
    import os

    for env_name in ("MM_PLUGIN_SOURCE_BRANCH", "MEDEIA_PLUGIN_SOURCE_BRANCH"):
        raw = str(os.environ.get(env_name, "") or "").strip()
        if raw:
            return raw
    if isinstance(config, dict):
        raw = str(config.get("plugin_source_branch") or "").strip()
        if raw:
            return raw
    return DEFAULT_PLUGIN_SOURCE_BRANCH


def plugin_source_cache_dir() -> Path:
    from PluginCore.registry import _repo_root

    return _repo_root() / ".plugin-source"


def install_plugins_dir() -> Path:
    from PluginCore.registry import _repo_root

    path = _repo_root() / "plugins"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _git() -> str:
    git = shutil.which("git")
    if not git:
        raise RuntimeError("git is required to install plugins from a source repository")
    return git


# Network git calls (pull/fetch/clone) must never hang the plugin catalog forever
# (offline machine, captive portal, credential prompt). Seconds.
GIT_NETWORK_TIMEOUT = 20.0
_GIT_NETWORK_COMMANDS = {"pull", "fetch", "clone", "ls-remote"}


def _run_git(args: Sequence[str], *, cwd: Optional[Path] = None) -> str:
    timeout = None
    if args and str(args[0]) in _GIT_NETWORK_COMMANDS:
        timeout = GIT_NETWORK_TIMEOUT
    env = dict(os.environ)
    # Never block waiting for interactive credentials / host-key prompts.
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GCM_INTERACTIVE", "never")
    try:
        completed = subprocess.run(
            [_git(), *[str(part) for part in args]],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            **hidden_subprocess_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"git {' '.join(str(a) for a in args)} timed out after {int(timeout or 0)}s"
        ) from exc
    if completed.returncode != 0:
        detail = str(completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(detail or f"git {' '.join(str(a) for a in args)} failed")
    return str(completed.stdout or "")


def _remote_url(cache: Path) -> str:
    try:
        return _run_git(["remote", "get-url", "origin"], cwd=cache).strip()
    except Exception:
        return ""


def _urls_match(left: str, right: str) -> bool:
    def _norm(value: str) -> str:
        text = str(value or "").strip().rstrip("/")
        if text.endswith(".git"):
            text = text[:-4]
        parsed = urlparse(text)
        host = str(parsed.netloc or "").lower()
        path = str(parsed.path or "").lower()
        return f"{host}{path}"

    return _norm(left) == _norm(right) and bool(_norm(left))


def _as_local_source(raw: str) -> Optional[Path]:
    text = str(raw or "").strip()
    if not text or "://" in text:
        return None
    try:
        path = Path(text).expanduser()
        if path.exists() and path.is_dir():
            return path.resolve()
    except Exception:
        return None
    return None


def _cache_has_commit(cache: Path) -> bool:
    try:
        _run_git(["rev-parse", "--verify", "HEAD"], cwd=cache)
        return True
    except Exception:
        return False


def _reset_cache_to_origin(cache: Path, branch: str) -> None:
    _run_git(["fetch", "--depth", "1", "origin", branch], cwd=cache)
    _run_git(["checkout", "-B", branch, "FETCH_HEAD"], cwd=cache)


def _rmtree(path: Path) -> None:
    def _onerror(func: Any, name: str, _exc: Any) -> None:
        try:
            os.chmod(name, stat.S_IWRITE)
            func(name)
        except Exception:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=_onerror)


def _clone_source_into(url: str, dest: Path, branch: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    requested = str(branch or "").strip()
    try:
        if requested:
            _run_git(["clone", "--depth", "1", "--branch", requested, url, str(dest)])
        else:
            _run_git(["clone", "--depth", "1", url, str(dest)])
        return
    except Exception as exc:
        if not requested:
            raise
        _rmtree(dest)
        try:
            _run_git(["clone", "--depth", "1", url, str(dest)])
        except Exception:
            raise exc
        actual = ""
        try:
            actual = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=dest).strip()
        except Exception:
            actual = ""
        if actual and actual not in {requested, "HEAD"}:
            _rmtree(dest)
            raise RuntimeError(
                f"Plugin source branch {requested!r} was not cloned (got {actual!r})"
            ) from exc


def _clone_source(url: str, dest: Path, branch: str) -> None:
    """Clone the source cache separately and replace the old cache only on success."""
    import tempfile
    from PluginCore import plugin_update as update

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    transaction = Path(tempfile.mkdtemp(prefix=".mm-clone-", dir=str(dest.parent)))
    fresh = transaction / "new"
    backup = transaction / "old"
    retained = False
    try:
        _clone_source_into(url, fresh, branch)
        had_dest = update.exists(dest)
        try:
            if had_dest:
                update.retry_fs(os.replace, dest, backup, path=dest)
            try:
                update.retry_fs(os.replace, fresh, dest, path=dest)
            except BaseException:
                if had_dest:
                    try:
                        update.retry_fs(os.replace, backup, dest, path=dest)
                    except BaseException as rollback_exc:
                        retained = True
                        raise update.PluginUpdateError(
                            f"Could not restore plugin source cache '{dest}': {rollback_exc}. "
                            f"The previous cache is in '{backup}'."
                        ) from rollback_exc
                raise
        except OSError as exc:
            if isinstance(exc, update.PluginUpdateError):
                raise
            if update.is_lock_error(exc):
                raise update.PluginUpdateError(
                    update.locked_message(dest, exc) + " The previous source cache was kept."
                ) from exc
            raise
    finally:
        if not retained:
            update.cleanup(transaction)


# Reuse a recently synced plugin source instead of hitting the network again.
PLUGIN_SOURCE_SYNC_TTL = 60.0
_SYNC_STATE_LOCK = threading.Lock()
_SYNC_STATE: Dict[str, Any] = {"key": None, "root": None, "at": 0.0}


def invalidate_plugin_source_sync() -> None:
    with _SYNC_STATE_LOCK:
        _SYNC_STATE.update({"key": None, "root": None, "at": 0.0})


def sync_plugin_source(
    config: Optional[Dict[str, Any]] = None,
    *,
    refresh: bool = False,
    max_age: Optional[float] = None,
) -> Path:
    """Sync the plugin source repository and return its root.

    ``refresh=True`` always contacts the remote (explicit "Load plugins").
    Otherwise a sync younger than ``max_age`` seconds (default
    ``PLUGIN_SOURCE_SYNC_TTL``) for the same source/branch is reused, so
    repeated catalog reads don't each run ``git pull`` / ``git fetch``.
    """
    key = (str(plugin_source_url(config) or ""), str(plugin_source_branch(config) or ""))
    ttl = PLUGIN_SOURCE_SYNC_TTL if max_age is None else float(max_age)
    if not refresh and ttl > 0:
        with _SYNC_STATE_LOCK:
            root = _SYNC_STATE.get("root")
            if (
                _SYNC_STATE.get("key") == key
                and isinstance(root, Path)
                and root.exists()
                and (time.monotonic() - float(_SYNC_STATE.get("at") or 0.0)) < ttl
            ):
                return root
    root = _sync_plugin_source_uncached(config)
    with _SYNC_STATE_LOCK:
        _SYNC_STATE.update({"key": key, "root": root, "at": time.monotonic()})
    return root


def _sync_plugin_source_uncached(config: Optional[Dict[str, Any]] = None) -> Path:
    url = plugin_source_url(config)
    if not str(url or "").strip():
        raise RuntimeError(
            "No plugin source configured. Set it with .plugin -source <folder-or-git-url> "
            "or MM_PLUGIN_SOURCE."
        )
    local = _as_local_source(url)
    if local is not None:
        if (local / ".git").exists():
            try:
                _run_git(["pull", "--ff-only"], cwd=local)
            except Exception as exc:
                try:
                    from SYS.logger import debug

                    debug(f"plugin source pull skipped: {exc}")
                except Exception:
                    pass
        return local
    branch = plugin_source_branch(config)
    cache = plugin_source_cache_dir()
    cache.parent.mkdir(parents=True, exist_ok=True)
    git_dir = cache / ".git"
    if git_dir.exists() and _urls_match(_remote_url(cache), url) and _cache_has_commit(cache):
        try:
            _reset_cache_to_origin(cache, branch)
            return cache
        except Exception as exc:
            # Offline / slow network: keep using the last synced copy instead of
            # deleting it and re-cloning (which fails too and leaves no catalog).
            try:
                from SYS.logger import debug

                debug(f"plugin source fetch skipped, using cached copy: {exc}")
            except Exception:
                pass
            return cache
    _clone_source(url, cache, branch)
    return cache


def catalog_root(source_root: Path) -> Path:
    nested = source_root / "plugins"
    try:
        if nested.is_dir() and any(nested.iterdir()):
            return nested
    except Exception:
        pass
    return source_root


def _literal_text(node: ast.AST) -> str:
    try:
        value = ast.literal_eval(node)
    except Exception:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(str(part).strip() for part in value if str(part).strip())
    return str(value or "").strip()


def _assign_meta(node: ast.AST, mapping: Dict[str, str], dest: Dict[str, str]) -> None:
    name = ""
    value_node: Optional[ast.AST] = None
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        name = node.targets[0].id
        value_node = node.value
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        name = node.target.id
        value_node = node.value
    key = mapping.get(name)
    if not key or value_node is None:
        return
    text = _literal_text(value_node)
    if text:
        dest[key] = text


def _docstring_summary(node: ast.AST) -> str:
    raw = ast.get_docstring(node) or ""
    for line in raw.splitlines():
        text = line.strip()
        if text:
            return text
    return ""


def read_plugin_metadata(path: Path) -> Dict[str, str]:
    """Read PLUGIN_VERSION / DESCRIPTION / AUTHOR without importing the plugin."""
    meta = {"version": "", "description": "", "author": ""}
    target = path / "__init__.py" if path.is_dir() else path
    try:
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
    except Exception:
        return meta
    mapping = {
        "PLUGIN_VERSION": "version",
        "PLUGIN_DESCRIPTION": "description",
        "PLUGIN_AUTHOR": "author",
    }
    for node in tree.body:
        _assign_meta(node, mapping, meta)
    class_docs: List[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        class_meta = {"version": "", "description": "", "author": ""}
        for child in node.body:
            _assign_meta(child, mapping, class_meta)
        for key, value in class_meta.items():
            if value and not meta[key]:
                meta[key] = value
        summary = _docstring_summary(node)
        if summary:
            class_docs.append(summary)
    if not meta["description"]:
        meta["description"] = next(iter(class_docs), "") or _docstring_summary(tree)
    return meta


def read_plugin_requires(path: Path) -> List[str]:
    reqs: List[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        if isinstance(raw, (list, tuple)):
            for item in raw:
                _add(item)
            return
        text = str(raw or "").strip()
        if not text or text.startswith("#") or text in seen:
            return
        seen.add(text)
        reqs.append(text)

    target = path / "__init__.py" if path.is_dir() else path
    try:
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            name_node = node.targets[0]
            if not isinstance(name_node, ast.Name) or name_node.id != "PLUGIN_REQUIRES":
                continue
            try:
                _add(ast.literal_eval(node.value))
            except Exception:
                continue
    except Exception:
        pass
    req_file = path / "requirements.txt" if path.is_dir() else path.with_name("requirements.txt")
    try:
        if req_file.is_file():
            for line in req_file.read_text(encoding="utf-8").splitlines():
                _add(line)
    except Exception:
        pass
    return reqs


def read_plugin_system_requires(path: Path) -> List[str]:
    reqs: List[str] = []
    target = path / "__init__.py" if path.is_dir() else path
    try:
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            name_node = node.targets[0]
            if not isinstance(name_node, ast.Name) or name_node.id != "PLUGIN_SYSTEM_REQUIRES":
                continue
            try:
                value = ast.literal_eval(node.value)
            except Exception:
                continue
            items = value if isinstance(value, (list, tuple)) else [value]
            for item in items:
                text = str(item or "").strip().lower()
                if text and text not in reqs:
                    reqs.append(text)
    except Exception:
        pass
    pip_reqs = " ".join(read_plugin_requires(path)).lower()
    if "yt-dlp-ejs" in pip_reqs and "deno" not in reqs:
        reqs.append("deno")
    return reqs


def read_plugin_depends(path: Path) -> List[str]:
    deps: List[str] = []
    target = path / "__init__.py" if path.is_dir() else path
    try:
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            name_node = node.targets[0]
            if not isinstance(name_node, ast.Name) or name_node.id != "PLUGIN_DEPENDS":
                continue
            try:
                value = ast.literal_eval(node.value)
            except Exception:
                continue
            items = value if isinstance(value, (list, tuple)) else [value]
            for item in items:
                text = str(item or "").strip().lower()
                if text and text not in deps:
                    deps.append(text)
    except Exception:
        pass
    return deps


def missing_plugin_depends(
    names: Sequence[str],
    config: Optional[Dict[str, Any]] = None,
    *,
    source_root: Optional[Path] = None,
) -> List[str]:
    from PluginCore.lifecycle import installed_plugin_keys

    root = source_root if source_root is not None else sync_plugin_source(config)
    catalog = {name.lower(): path for name, path in list_catalog_plugins(root)}
    installed = {key.lower() for key in installed_plugin_keys()}
    wanted = [str(n or "").strip().lower() for n in names if str(n or "").strip()]
    missing: List[str] = []
    seen = set(wanted)
    for name in list(wanted):
        src = catalog.get(name)
        if src is None:
            continue
        for dep in read_plugin_depends(src):
            if dep in seen or dep in installed:
                continue
            seen.add(dep)
            missing.append(dep)
    return missing


def _run_playwright_browser_install() -> subprocess.CompletedProcess:
    kwargs = {
        "check": False,
        "capture_output": True,
        "text": True,
        **hidden_subprocess_kwargs(),
    }
    try:
        from playwright._impl._driver import compute_driver_executable, get_driver_env

        driver_executable, driver_cli = compute_driver_executable()
        return subprocess.run(
            [str(driver_executable), str(driver_cli), "install", "chromium"],
            env=get_driver_env(),
            **kwargs,
        )
    except Exception:
        try:
            from SYS.optional_deps import plugin_dependency_python

            from SYS.optional_deps import windowless_python

            python_exe = windowless_python(plugin_dependency_python())
        except Exception:
            python_exe = sys.executable
        return subprocess.run(
            [python_exe, "-m", "playwright", "install", "chromium"],
            **kwargs,
        )


def prefetch_plugin_dependencies(
    names: Sequence[str],
    config: Optional[Dict[str, Any]] = None,
    *,
    source_root: Optional[Path] = None,
    force: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Install missing Python requirements for a batch of plugins in one pip call.

    Used by multi-plugin installs/updates ("Update all"). Requirements of every
    plugin that will actually be copied are collected and de-duplicated, already
    satisfied ones are dropped in-process, and the rest are installed with a
    single ``pip`` subprocess instead of one per plugin. The per-plugin
    ``install_plugin_dependencies`` afterwards then finds everything satisfied
    and spawns nothing.
    """
    try:
        root = source_root if source_root is not None else sync_plugin_source(config)
        catalog = {name.lower(): path for name, path in list_catalog_plugins(root)}
    except Exception as exc:
        return {"ok": False, "detail": str(exc), "requirements": []}
    dest_root = install_plugins_dir()
    collected: List[str] = []
    for raw in names:
        name = str(raw or "").strip()
        if not name:
            continue
        src = catalog.get(name.lower())
        if src is None:
            continue
        dest = dest_root / src.name
        existed = dest.exists()
        same = existed and not force and not _plugins_differ(src, dest)
        if same:
            continue
        collected.extend(read_plugin_requires(src))
    if not collected:
        return {"ok": True, "detail": "", "requirements": []}
    from SYS.optional_deps import _pip_install, missing_requirements

    missing = missing_requirements(collected)
    if not missing:
        return {"ok": True, "detail": "", "requirements": []}
    if progress is not None:
        try:
            progress("Installing Python requirements: " + ", ".join(missing))
        except Exception:
            pass
    ok, detail = _pip_install(missing)
    return {"ok": ok, "detail": detail, "requirements": missing}


def install_plugin_dependencies(
    plugin_path: Path,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    requirements = read_plugin_requires(plugin_path)
    system_requires = read_plugin_system_requires(plugin_path)
    if not requirements and not system_requires:
        return {"ok": True, "detail": ""}
    from SYS.optional_deps import _pip_install

    def emit(message: str) -> None:
        if progress is None:
            return
        try:
            progress(str(message))
        except Exception:
            pass

    ok, detail = True, ""
    if requirements:
        emit(f"Installing Python requirements for {plugin_path.name}...")
        ok, detail = _pip_install(requirements)
    extra = ""
    joined = " ".join(requirements).lower()
    for tool in system_requires:
        if tool == "deno":
            from SYS.optional_deps import ensure_deno

            emit("Installing Deno runtime...")
            deno_ok, deno_detail = ensure_deno()
            extra += f"; {deno_detail}"
            if not deno_ok:
                ok = False
                detail = (detail + "\n" + deno_detail).strip()
    if ok and "playwright" in joined:
        emit("Installing Playwright Chromium browser (download may take a few minutes)...")
        try:
            proc = _run_playwright_browser_install()
            if proc.returncode != 0:
                extra = " (playwright browsers failed)"
                ok = False
                detail = (detail + "\n" + (proc.stderr or proc.stdout or "")).strip()
        except Exception as exc:
            extra = f" (playwright install error: {exc})"
            ok = False
    return {
        "ok": ok,
        "detail": ("deps: " + ", ".join(requirements) + extra) if ok else (detail or "pip failed"),
        "requirements": requirements,
    }


def list_catalog_plugins(source_root: Path) -> List[Tuple[str, Path]]:
    root = catalog_root(source_root)
    entries: List[Tuple[str, Path]] = []
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except Exception:
        return entries
    for child in children:
        name = str(child.name or "").strip()
        if not name or name.startswith(".") or name.startswith("_"):
            continue
        if name.lower() in {"readme.md", "readme.txt", "license", "license.md"}:
            continue
        if child.is_dir() and (child / "__init__.py").exists():
            entries.append((child.name, child))
        elif child.is_file() and child.suffix.lower() == ".py" and child.stem != "__init__":
            entries.append((child.stem, child))
    return entries


_FINGERPRINT_SKIP_PARTS = {"__pycache__", ".git", ".pytest_cache", "watch_later", "shadercache"}
_FINGERPRINT_SKIP_SUFFIX = {
    ".pyc", ".pyo", ".pyd", ".dll", ".so", ".dylib", ".exe", ".log", ".session",
}
# Files _copy_plugin preserves across updates (user/runtime state).
_PLUGIN_PRESERVED_NAMES = {
    "medeia-store-cache.json",
    "medeia-selected-store.json",
    "medeia-vo-mode.json",
    "medeia-last-page-url.json",
    "cookies.txt",
    "splash.png",
    # Encrypted plugin credentials (SYS/plugin_secrets.py). Deleting this on
    # update drops API keys, e.g. Hydrus then silently returns no results.
    "secrets.json",
}
# Extensions that belong to plugin source code/assets. A dest-only file with one
# of these (and not ignored) means the source deleted it -> update.
_PLUGIN_SOURCE_SUFFIXES = {
    ".py", ".pyi", ".lua", ".conf", ".json", ".js", ".mjs", ".cjs", ".css", ".html",
    ".md", ".txt", ".yml", ".yaml", ".toml", ".ini", ".cmd", ".ps1", ".sh", ".xml",
    ".svg", ".ttf", ".otf", ".pfb", ".bcmap", ".png", ".glsl", ".hook",
}
_PLUGIN_TEXT_SUFFIXES = {
    ".py", ".pyi", ".lua", ".conf", ".json", ".js", ".mjs", ".cjs", ".css", ".html",
    ".md", ".txt", ".yml", ".yaml", ".toml", ".ini", ".cmd", ".ps1", ".sh", ".xml",
    ".svg", ".glsl",
}


def _is_preserved_plugin_file(name: str) -> bool:
    lower = name.lower()
    if lower in _PLUGIN_PRESERVED_NAMES:
        return True
    if lower.endswith(".session"):
        return True
    return "cookie" in lower and lower.endswith((".txt", ".cookies"))


def _fingerprint_skip(rel: Path) -> bool:
    if rel.as_posix() == ".medeia-plugin-files.json":
        return True
    if any(part in _FINGERPRINT_SKIP_PARTS for part in rel.parts):
        return True
    if _is_preserved_plugin_file(rel.name):
        return True
    return rel.suffix.lower() in _FINGERPRINT_SKIP_SUFFIX - {".session"}


def _fingerprint_bytes(path: Path) -> bytes:
    data = path.read_bytes()
    # Ignore CRLF/LF differences (e.g. git autocrlf checkouts on Windows).
    if path.suffix.lower() in _PLUGIN_TEXT_SUFFIXES and b"\r\n" in data:
        data = data.replace(b"\r\n", b"\n")
    return data


def _plugin_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    if path.is_file():
        files = [path]
        root = path.parent
    elif path.is_dir():
        files = sorted(
            child
            for child in path.rglob("*")
            if child.is_file() and not _fingerprint_skip(child.relative_to(path))
        )
        root = path
    else:
        return ""
    for file_path in files:
        try:
            rel = file_path.relative_to(root).as_posix().encode("utf-8")
            digest.update(rel)
            digest.update(_fingerprint_bytes(file_path))
        except Exception:
            continue
    return digest.hexdigest()[:12]


def _plugins_differ(src: Path, dest: Path) -> bool:
    """Return True when the installed copy ``dest`` is out of date vs catalog ``src``.

    Driven by the catalog: every non-ignored file in ``src`` must exist in
    ``dest`` with identical content. Files that exist only in ``dest`` count
    only when they look like plugin source files (tracked extensions), so
    user/runtime files that plugins create after install (downloaded binaries
    such as mpv.exe / yt-dlp, caches, logs, cookies, watch_later, ...) never
    cause a false "update available" and are never hashed.
    """
    if src.is_file() or dest.is_file():
        if not (src.is_file() and dest.is_file()):
            return True
        try:
            return _fingerprint_bytes(src) != _fingerprint_bytes(dest)
        except Exception:
            return _plugin_fingerprint(src) != _plugin_fingerprint(dest)
    if not src.is_dir() or not dest.is_dir():
        return True
    from PluginCore import plugin_update as update

    protection = update.Protection(dest)
    src_files: Dict[str, Path] = {}
    source_files, _ = update.scan_source(src)
    for rel_text, child in source_files.items():
        rel = Path(rel_text)
        if _fingerprint_skip(rel):
            continue
        if protection.directory(rel):
            continue
        dest_file = dest / rel
        if protection.file(rel) and dest_file.exists():
            continue
        src_files[rel_text] = child
    for rel_text, src_file in src_files.items():
        dest_file = dest / rel_text
        if not dest_file.is_file():
            return True
        try:
            if src_file.stat().st_size != dest_file.stat().st_size:
                # Sizes can differ only by CRLF; fall through to content compare
                # for text files.
                if src_file.suffix.lower() not in _PLUGIN_TEXT_SUFFIXES:
                    return True
            if _fingerprint_bytes(src_file) != _fingerprint_bytes(dest_file):
                return True
        except Exception:
            return True
    manifest = update.read_manifest(dest)
    try:
        installed = update.scan_installed(dest, protection)
    except OSError:
        return True
    source_keys = {update.key(Path(rel)) for rel in source_files}
    for rel_text in installed:
        rel = Path(rel_text)
        if update.key(rel) in source_keys or _fingerprint_skip(rel):
            continue
        if update.is_stale(dest, rel, manifest, protection):
            return True
    return False


def _copy_plugin(src: Path, dest: Path) -> None:
    """Install or update plugin source in place without deleting user data."""
    from PluginCore.plugin_update import copy_plugin

    copy_plugin(src, dest)


def _install_and_reload(
    src: Path,
    dest: Path,
    refresh: Callable[[str], bool],
    *,
    local: bool = False,
    progress: Optional[Callable[[str], None]] = None,
    emit: Optional[Callable[[str], None]] = None,
    name: str = "",
) -> Dict[str, Any]:
    from PluginCore.plugin_update import UPDATE_LOCK
    from PluginCore.plugin_update_lifecycle import finish, prepare

    with UPDATE_LOCK:
        state: Dict[str, Any] = {}
        copied = False
        key = dest.name if local else (src.stem if src.is_file() else src.name)
        try:
            try:
                state = prepare(dest)
            except Exception as exc:
                state = getattr(exc, "update_state", {}) or {}
                raise
            _copy_plugin(src, dest)
            copied = True
            key = dest.name if local else (dest.stem if dest.is_file() else dest.name)
            refresh(key)
            if emit is not None:
                emit(f"Installing dependencies for {name}...")
            deps = install_plugin_dependencies(dest, progress=progress)
            # Dependencies are installed after the first reload. Re-import so
            # newly installed packages are visible and a plugin that failed
            # to import before its requirements existed gets loaded now.
            try:
                import importlib

                importlib.invalidate_caches()
            except Exception:
                pass
            if deps.get("requirements"):
                try:
                    second = prepare(dest)
                except Exception as exc:
                    second = getattr(exc, "update_state", {}) or {}
                    for field in ("stopped", "torrent_running"):
                        state[field] = bool(state.get(field) or second.get(field))
                    raise
                for field in ("stopped", "torrent_running"):
                    state[field] = bool(state.get(field) or second.get(field))
                refresh(key)
            return deps
        except BaseException:
            if not copied and state.get("stopped"):
                try:
                    refresh(dest.stem if dest.is_file() else dest.name)
                except Exception:
                    pass
            raise
        finally:
            if state:
                if copied:
                    finish(dest, state)
                elif state.get("stopped"):
                    finish(dest, state)


def _local_source_differs_hint(plugin_name: str, dest_fp: str) -> str:
    try:
        from PluginCore.registry import _repo_root

        sibling = _repo_root().parent / "Medeia-Macina-Plugin"
    except Exception:
        return ""
    try:
        local_plugin = sibling / plugin_name
        if not sibling.is_dir() or not local_plugin.exists():
            return ""
        if _plugin_fingerprint(local_plugin) == dest_fp:
            return ""
        return f"local {sibling} differs — .plugin -source {sibling}"
    except Exception:
        return ""


def local_plugin_folder(raw: Any) -> Optional[Path]:
    """Return the resolved folder when ``raw`` is a path to a local plugin folder.

    A local plugin folder is an existing directory that contains ``__init__.py``
    and is not the install directory (``plugins/``) itself. Plain plugin names
    return ``None`` so catalog installs keep their existing behavior.
    """
    text = str(raw or "").strip().strip('"')
    if not text:
        return None
    looks_like_path = (
        os.sep in text
        or (os.altsep is not None and os.altsep in text)
        or text.startswith(("~", "."))
    )
    try:
        path = Path(text).expanduser()
        if not path.is_dir():
            return None
        if not looks_like_path:
            # Bare names stay catalog lookups (".plugin -add hello"); use
            # "./hello" to install a folder from the current directory.
            return None
        if not (path / "__init__.py").is_file():
            return None
        resolved = path.resolve()
        if resolved == install_plugins_dir().resolve():
            return None
        return resolved
    except Exception:
        return None


def install_local_plugin_folder(
    folder: Path,
    *,
    force: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Copy a local plugin folder into ``plugins/<folder name>``."""
    from PluginCore.registry import refresh_local_plugin

    src = Path(folder).resolve()
    name = src.name
    dest_root = install_plugins_dir()
    dest = dest_root / name
    src_meta = read_plugin_metadata(src)
    src_ver = str(src_meta.get("version") or "").strip()
    if dest.exists() and dest.resolve() == src:
        return {
            "name": name,
            "ok": True,
            "status": "current",
            "from": src_ver,
            "to": src_ver,
            "detail": "already installed at this path",
            "source": str(src),
        }
    try:
        if dest.exists() and dest_root.resolve() in src.parents:
            raise ValueError(f"{src} is inside the plugins install directory")
    except ValueError:
        raise
    except Exception:
        pass
    dest_meta = read_plugin_metadata(dest) if dest.exists() else {}
    dest_ver = str(dest_meta.get("version") or "").strip()
    existed = dest.exists()
    src_fp = _plugin_fingerprint(src)
    dest_fp = _plugin_fingerprint(dest) if existed else ""
    same = existed and not force and not _plugins_differ(src, dest)
    try:
        deps: Dict[str, Any] = {"ok": True, "detail": ""}
        if not same:
            deps = _install_and_reload(
                src, dest, refresh_local_plugin, local=True, progress=progress
            )
        if not existed:
            status = "installed"
            detail = f"installed {src_ver or 'ok'}"
        elif same:
            status = "current"
            detail = f"already up to date fp={src_fp}"
        else:
            status = "updated"
            detail = f"files changed fp={dest_fp}->{src_fp}"
        if deps.get("detail"):
            detail = f"{detail}; {deps['detail']}"
        return {
            "name": name,
            "ok": bool(deps.get("ok", True)),
            "status": status if deps.get("ok", True) else "deps-fail",
            "from": dest_ver,
            "to": src_ver or dest_ver,
            "detail": f"{detail} [{src}]",
            "source": str(src),
        }
    except Exception as exc:
        return {
            "name": name,
            "ok": False,
            "status": "fail",
            "from": dest_ver,
            "to": src_ver,
            "detail": str(exc),
            "source": str(src),
        }


def install_from_catalog(
    names: Sequence[str],
    config: Optional[Dict[str, Any]] = None,
    *,
    source_root: Optional[Path] = None,
    force: bool = False,
    progress: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    from PluginCore.registry import refresh_local_plugin

    def emit(message: str) -> None:
        if progress is None:
            return
        try:
            progress(str(message))
        except Exception:
            pass

    root = source_root if source_root is not None else sync_plugin_source(config)
    source_label = str(root)
    catalog = {name.lower(): path for name, path in list_catalog_plugins(root)}
    dest_root = install_plugins_dir()
    results: List[Dict[str, Any]] = []
    for raw in names:
        name = str(raw or "").strip()
        if not name:
            continue
        emit(f"Preparing {name}...")
        src = catalog.get(name.lower())
        from_label = source_label
        if src is None:
            results.append(
                {
                    "name": name,
                    "ok": False,
                    "status": "missing",
                    "from": "",
                    "to": "",
                    "detail": "not in plugin source",
                }
            )
            continue
        dest = dest_root / (src.name if src.is_dir() else src.name)
        src_meta = read_plugin_metadata(src)
        dest_meta = read_plugin_metadata(dest) if dest.exists() else {}
        src_ver = str(src_meta.get("version") or "").strip()
        dest_ver = str(dest_meta.get("version") or "").strip()
        existed = dest.exists()
        src_fp = _plugin_fingerprint(src)
        dest_fp = _plugin_fingerprint(dest) if existed else ""
        same = existed and not force and not _plugins_differ(src, dest)
        try:
            deps: Dict[str, Any] = {"ok": True, "detail": ""}
            if not same:
                deps = _install_and_reload(
                    src,
                    dest,
                    refresh_local_plugin,
                    progress=progress,
                    emit=emit,
                    name=name,
                )
            if not existed:
                status = "installed"
                detail = f"installed {src_ver or 'ok'}"
            elif same:
                status = "current"
                detail = f"already up to date fp={src_fp}"
                local_hint = _local_source_differs_hint(src.name, dest_fp)
                if local_hint:
                    detail = f"{detail}; {local_hint}"
            else:
                status = "updated"
                if dest_ver and src_ver and dest_ver != src_ver:
                    detail = f"{dest_ver} → {src_ver}"
                elif src_ver:
                    detail = f"updated to {src_ver}"
                else:
                    detail = f"files changed fp={dest_fp}->{src_fp}"
            if deps.get("detail"):
                detail = f"{detail}; {deps['detail']}"
            results.append(
                {
                    "name": name,
                    "ok": bool(deps.get("ok", True)),
                    "status": status if deps.get("ok", True) else "deps-fail",
                    "from": dest_ver,
                    "to": src_ver or dest_ver,
                    "detail": f"{detail} [{from_label}]",
                    "source": from_label,
                }
            )
        except Exception as exc:
            results.append(
                {
                    "name": name,
                    "ok": False,
                    "status": "fail",
                    "from": dest_ver,
                    "to": src_ver,
                    "detail": str(exc),
                }
            )
    return results


def available_plugins(
    config: Optional[Dict[str, Any]] = None,
    *,
    source_root: Optional[Path] = None,
    refresh: bool = False,
) -> List[Dict[str, Any]]:
    from PluginCore.lifecycle import installed_plugin_keys

    if source_root is not None:
        root = source_root
    elif refresh:
        root = sync_plugin_source(config, refresh=True)
    else:
        root = sync_plugin_source(config)
    installed = installed_plugin_keys()
    dest_root = install_plugins_dir()
    rows: List[Dict[str, Any]] = []
    for name, path in list_catalog_plugins(root):
        kind = "package" if path.is_dir() else "module"
        meta = read_plugin_metadata(path)
        is_installed = name.lower() in installed
        available_version = str(meta.get("version") or "")
        installed_version = ""
        update_available = False
        update_reason = ""
        if is_installed:
            dest = _installed_plugin_path(dest_root, name, path)
            if dest is not None and dest.exists():
                installed_version = str(read_plugin_metadata(dest).get("version") or "")
                try:
                    differs = _plugins_differ(path, dest)
                except Exception:
                    differs = False
            else:
                differs = True
            update_available = installed_version != available_version or differs
            if installed_version != available_version:
                update_reason = "version"
            elif differs:
                update_reason = "files"
        rows.append(
            {
                "name": name,
                "kind": kind,
                "installed": name.lower() in installed,
                "path": str(path),
                "version": meta.get("version") or "",
                "available_version": available_version,
                "installed_version": installed_version,
                "update_available": bool(is_installed and update_available),
                "update_reason": update_reason if is_installed and update_available else "",
                "author": meta.get("author") or "",
                "description": meta.get("description") or "",
            }
        )
    return rows


def _installed_plugin_path(dest_root: Path, name: str, catalog_path: Path) -> Optional[Path]:
    """Locate the locally installed copy of a catalog plugin (package dir or module file)."""
    candidates: List[Path] = []
    if catalog_path.is_dir():
        candidates.append(dest_root / catalog_path.name)
        candidates.append(dest_root / f"{name}.py")
    else:
        candidates.append(dest_root / catalog_path.name)
        candidates.append(dest_root / name)
    candidates.append(dest_root / name)
    candidates.append(dest_root / f"{name}.py")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    # Case-insensitive fallback (Windows installs are case-insensitive).
    try:
        wanted = {name.lower(), f"{name.lower()}.py"}
        for child in dest_root.iterdir():
            if child.name.lower() in wanted:
                return child
    except Exception:
        pass
    return None
