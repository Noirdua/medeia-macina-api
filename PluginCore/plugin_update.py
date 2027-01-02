"""Transactional, in-place plugin installation that preserves user data."""
from __future__ import annotations

import errno
import fnmatch
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

MANIFEST = ".medeia-plugin-files.json"
UPDATE_LOCK = threading.RLock()
RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8)

# Files removed before installed plugins recorded a manifest. Remote plugin
# catalogs are shallow clones, so their git history cannot supply this list.
LEGACY_REMOVED_FILES: Dict[str, Set[str]] = {
    "mpv": set([
        "format_probe.py",
        "portable_config/scripts/uosc.lua",
        "portable_config/scripts/uosc/fonts/uosc_icons.otf",
        "portable_config/scripts/uosc/fonts/uosc_textures.ttf",
        "portable_config/scripts/uosc/scripts/uosc/bin/ziggy-darwin",
        "portable_config/scripts/uosc/scripts/uosc/bin/ziggy-linux",
        "portable_config/scripts/uosc/scripts/uosc/bin/ziggy-windows.exe",
        "portable_config/scripts/uosc/scripts/uosc/char-conv/zh.json",
        "portable_config/scripts/uosc/scripts/uosc/elements/BufferingIndicator.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Button.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Controls.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Curtain.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/CycleButton.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Element.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Elements.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/ManagedButton.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Menu.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/PauseIndicator.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Speed.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Timeline.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/TopBar.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Updater.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/Volume.lua",
        "portable_config/scripts/uosc/scripts/uosc/elements/WindowBorder.lua",
        "portable_config/scripts/uosc/scripts/uosc/intl/de.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/es.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/fr.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/pl.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/ro.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/ru.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/tr.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/uk.json",
        "portable_config/scripts/uosc/scripts/uosc/intl/zh-hans.json",
        "portable_config/scripts/uosc/scripts/uosc/lib/ass.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/buttons.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/char_conv.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/cursor.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/fzy.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/intl.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/menus.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/std.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/text.lua",
        "portable_config/scripts/uosc/scripts/uosc/lib/utils.lua",
        "portable_config/scripts/uosc/scripts/uosc/main.lua",
        "portable_config/scripts/uosc/uosc.conf"
    ]),
}

_DATA_SUFFIXES = (
    ".torrent", ".fastresume", ".resume", ".session", ".aria2",
    ".db", ".sqlite", ".sqlite3", ".db-wal", ".db-shm", ".db-journal",
    ".sqlite-wal", ".sqlite-shm", ".sqlite3-wal", ".sqlite3-shm",
)
_SECRET_NAMES = {".env", "secrets.json", "credentials.json", "token.json", "tokens.json"}
_COMMON_DATA_DIRS = {"watch_later", "shadercache"}
_TORRENT_DATA_DIRS = {"incomplete", "complete", "state", "bin"}


class PluginUpdateError(OSError):
    """A plugin update failed and, when possible, was rolled back."""


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def is_lock_error(exc: BaseException) -> bool:
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "winerror", None) in {5, 32, 33, 1224}:
        return True
    return isinstance(exc, PermissionError) or exc.errno in {
        errno.EACCES, errno.EPERM, errno.EBUSY, errno.ETXTBSY,
    }


def locked_message(path: Path, exc: BaseException) -> str:
    return (
        f"Could not update '{path}': the file may be locked or not writable ({exc}). "
        "Stop the API with 'python run_api.py --stop' and close any other program "
        "using this file, then retry the update."
    )


def retry_fs(
    func: Callable[..., Any],
    *args: Any,
    path: Path,
    writable: bool = False,
) -> Any:
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return func(*args)
        except OSError as exc:
            if isinstance(exc, PluginUpdateError) or not is_lock_error(exc):
                raise
            if attempt >= len(RETRY_DELAYS):
                raise
            if writable and os.name == "nt":
                try:
                    if path.exists() and not path.is_symlink():
                        mode = path.stat().st_mode
                        if not mode & stat.S_IWRITE:
                            os.chmod(path, mode | stat.S_IWRITE)
                except OSError:
                    pass
            _sleep(RETRY_DELAYS[attempt])


def is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    # Windows junctions and symbolic links are reparse points.
    return getattr(info, "st_reparse_tag", 0) in {0xA0000003, 0xA000000C}


def exists(path: Path) -> bool:
    return os.path.lexists(str(path))


def key(rel: Any) -> str:
    text = rel.as_posix() if isinstance(rel, Path) else str(rel)
    return text.casefold() if os.name == "nt" else text


def ignored(rel: Path) -> bool:
    return any(part in {".git", "__pycache__"} for part in rel.parts) or fnmatch.fnmatch(
        rel.name, "*.pyc"
    )


def cleanup(path: Path) -> None:
    def fix(func: Any, name: str, _exc: Any) -> None:
        try:
            os.chmod(name, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            func(name)
        except Exception:
            pass

    try:
        if path.is_dir() and not is_link(path):
            shutil.rmtree(path, onerror=fix)
        elif exists(path):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            os.unlink(path)
    except OSError:
        pass


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


class Protection:
    def __init__(self, dest: Path) -> None:
        from PluginCore import source

        self.dest = dest
        self.is_torrent = dest.name.casefold() == "torrent"
        self.source = source
        self.custom: List[Path] = []
        if self.is_torrent:
            self._load_torrent_paths()

    def _add_custom(self, value: Any) -> None:
        if not value:
            return
        try:
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                path = Path(os.path.abspath(path))
            # Use lexical paths as well as resolved paths to avoid requiring
            # that a previously configured directory still exists.
            for candidate, root in (
                (Path(os.path.abspath(path)), Path(os.path.abspath(self.dest))),
                (path.resolve(), self.dest.resolve()),
            ):
                if candidate != root and _within(candidate, root):
                    rel = candidate.relative_to(root)
                    if rel not in self.custom:
                        self.custom.append(rel)
        except (OSError, ValueError, RuntimeError):
            pass

    def _load_torrent_paths(self) -> None:
        try:
            rows = json.loads((self.dest / "state" / "jobs.json").read_text(encoding="utf-8"))
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        self._add_custom(row.get("save_path"))
        except (OSError, ValueError):
            pass
        try:
            cfg_module = sys.modules.get("SYS.config")
            cfg = getattr(cfg_module, "_CONFIG_CACHE", {}) if cfg_module else {}
            block = (cfg.get("plugin") or {}).get("torrent") or {}
            if isinstance(block, dict):
                blocks = [block]
                if isinstance(block.get("default"), dict):
                    blocks.append(block["default"])
                for settings in blocks:
                    self._add_custom(settings.get("incomplete_dir"))
                    self._add_custom(settings.get("complete_dir"))
        except (AttributeError, TypeError):
            pass
        for module in loaded_modules(self.dest):
            engine = getattr(module, "__dict__", {}).get("_ENGINE")
            if engine is not None:
                self._add_custom(getattr(engine, "_incomplete", None))
                self._add_custom(getattr(engine, "_complete", None))
                self._add_custom(getattr(engine, "_state", None))

    def directory(self, rel: Path) -> bool:
        parts = [part.casefold() for part in rel.parts]
        if not parts:
            return False
        if self.is_torrent and parts[0] in _TORRENT_DATA_DIRS:
            return True
        if any(part in _COMMON_DATA_DIRS for part in parts):
            return True
        k = key(rel)
        for custom in self.custom:
            c = key(custom)
            if k == c or k.startswith(c + "/"):
                return True
        return False

    def file(self, rel: Path) -> bool:
        if self.directory(rel):
            return True
        name = rel.name.casefold()
        if self.source._is_preserved_plugin_file(rel.name):
            return True
        if name in _SECRET_NAMES or name.startswith(".env."):
            return True
        return name.endswith(_DATA_SUFFIXES)


def loaded_modules(dest: Path) -> List[Any]:
    try:
        root = dest.resolve()
    except OSError:
        return []
    result = []
    seen: Set[int] = set()
    absolute_dest = Path(os.path.abspath(dest))
    dest_is_dir = dest.is_dir()
    link_cache: Dict[Path, Path] = {}
    for module in list(sys.modules.values()):
        if module is None or id(module) in seen:
            continue
        try:
            filename = getattr(module, "__dict__", {}).get("__file__")
            if not filename:
                continue
            lexical = Path(os.path.abspath(str(filename)))
            if lexical != root and lexical != absolute_dest and not _within(lexical, root) and not _within(lexical, absolute_dest):
                # Still detect modules loaded through a linked parent path.
                parent = lexical.parent
                if parent not in link_cache:
                    try:
                        link_cache[parent] = parent.resolve()
                    except (OSError, RuntimeError):
                        link_cache[parent] = parent
                resolved_parent = link_cache[parent]
                candidate = resolved_parent / lexical.name
                if candidate != root and not _within(candidate, root):
                    continue
            path = Path(filename).resolve()
            if path == root or (dest_is_dir and _within(path, root)):
                result.append(module)
                seen.add(id(module))
        except (OSError, ValueError, RuntimeError, TypeError):
            continue
    return result


def read_manifest(dest: Path) -> Optional[Set[str]]:
    path = dest / MANIFEST
    try:
        if is_link(path):
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            return None
        result: Set[str] = set()
        for item in files:
            if not isinstance(item, str) or not item or "\\" in item or ":" in item:
                return None
            p = PurePosixPath(item)
            if p.is_absolute() or ".." in p.parts:
                return None
            result.add(p.as_posix())
        return result
    except (OSError, ValueError):
        return None


def plugin_name(path: Path) -> str:
    return path.name.casefold()


def is_stale(
    dest: Path,
    rel: Path,
    manifest: Optional[Set[str]],
    protection: Protection,
    name: Optional[str] = None,
) -> bool:
    if rel.as_posix() == MANIFEST or protection.file(rel):
        return False
    if ignored(rel):
        return False
    if manifest is not None:
        return rel.as_posix() in manifest
    # Installations from older API versions have no manifest.
    if rel.suffix.lower() in {".py", ".pyi"}:
        return True
    return rel.as_posix() in LEGACY_REMOVED_FILES.get((name or dest.name).casefold(), set())


def scan_source(src: Path) -> Tuple[Dict[str, Path], List[Path]]:
    files: Dict[str, Path] = {}
    dirs: List[Path] = []

    def fail(exc: OSError) -> None:
        raise exc

    for current, dirnames, filenames in os.walk(src, onerror=fail, followlinks=False):
        base = Path(current)
        dirnames[:] = sorted(d for d in dirnames if not ignored((base / d).relative_to(src)))
        for d in list(dirnames):
            path = base / d
            rel = path.relative_to(src)
            if is_link(path):
                # shutil.copytree follows directory links; copy their contents
                # without allowing a cycle to recurse indefinitely.
                dirnames.remove(d)
                _scan_linked_dir(src, path, rel, files, dirs, {src.resolve()})
            else:
                dirs.append(rel)
        for filename in sorted(filenames):
            path = base / filename
            rel = path.relative_to(src)
            if ignored(rel) or rel.as_posix() == MANIFEST:
                continue
            files[rel.as_posix()] = path
    return files, dirs


def _scan_linked_dir(
    src: Path,
    base: Path,
    rel: Path,
    files: Dict[str, Path],
    dirs: List[Path],
    seen: Set[Path],
) -> None:
    resolved = base.resolve()
    if resolved in seen:
        raise PluginUpdateError(f"Symbolic link cycle in plugin source: '{base}'")
    seen = set(seen)
    seen.add(resolved)
    dirs.append(rel)
    for child in sorted(base.iterdir()):
        child_rel = rel / child.name
        if ignored(child_rel):
            continue
        if child.is_dir():
            _scan_linked_dir(src, child, child_rel, files, dirs, seen)
        else:
            files[child_rel.as_posix()] = child


def scan_installed(dest: Path, protection: Protection) -> Dict[str, Path]:
    files: Dict[str, Path] = {}
    if not dest.is_dir():
        return files

    def fail(exc: OSError) -> None:
        raise exc

    for current, dirnames, filenames in os.walk(dest, onerror=fail, followlinks=False):
        base = Path(current)
        kept = []
        for d in dirnames:
            path = base / d
            rel = path.relative_to(dest)
            if ignored(rel) or protection.directory(rel) or is_link(path):
                continue
            kept.append(d)
        dirnames[:] = kept
        for filename in filenames:
            path = base / filename
            rel = path.relative_to(dest)
            if ignored(rel) or is_link(path):
                continue
            files[rel.as_posix()] = path
    return files


def _same_content(a: Path, b: Path) -> bool:
    import filecmp

    try:
        return a.is_file() and b.is_file() and not is_link(b) and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _check_parents(dest: Path, target: Path, removable_files: Set[Path]) -> None:
    """Reject links and user-data conflicts before changing the installation."""
    if target == dest:
        return
    rel = target.relative_to(dest)
    current = dest
    for part in rel.parts[:-1]:
        current = current / part
        if not exists(current):
            continue
        if is_link(current):
            raise PluginUpdateError(f"Cannot update plugin through a symbolic link: '{current}'")
        if not current.is_dir() and current not in removable_files:
            raise PluginUpdateError(
                f"Cannot update plugin: '{current}' is a file where a directory is needed."
            )


def copy_plugin(src: Path, dest: Path) -> None:
    with UPDATE_LOCK:
        _copy_plugin(Path(src), Path(dest))


def _copy_plugin(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not exists(src):
        raise FileNotFoundError(str(src))
    if exists(dest):
        if src.resolve() == dest.resolve():
            return
        if is_link(dest):
            raise PluginUpdateError(f"Cannot update plugin through a symbolic link: '{dest}'")

    single = src.is_file()
    if single:
        if exists(dest) and dest.is_dir():
            raise PluginUpdateError(
                f"Cannot replace plugin directory '{dest}' with a file. Existing files were kept."
            )
    else:
        if exists(dest) and not dest.is_dir():
            raise PluginUpdateError(
                f"Cannot replace plugin file '{dest}' with a directory. Existing files were kept."
            )
        src_resolved, dest_resolved = src.resolve(), dest.resolve()
        if _within(dest_resolved, src_resolved) or _within(src_resolved, dest_resolved):
            raise PluginUpdateError(f"Cannot copy overlapping plugin directories: '{src}' and '{dest}'")

    # Give the transaction a short name beside the plugin so replacements stay
    # on the same filesystem. Failed rollback keeps it for manual recovery.
    transaction: Optional[Path] = None
    journal: List[Dict[str, Any]] = []
    retained = False
    active = dest
    try:
        if single:
            writes: List[Tuple[Path, Path]] = [] if _same_content(src, dest) else [(src, dest)]
            stale: List[Path] = []
            dirs: List[Path] = []
            manifest_data: Optional[bytes] = None
        else:
            protection = Protection(dest)
            source_files, source_dirs = scan_source(src)
            old_manifest = read_manifest(dest) if dest.is_dir() else None
            installed = scan_installed(dest, protection)
            source_keys = {key(Path(rel)) for rel in source_files}
            writes = []
            tracked: List[str] = []
            for rel_text, source_file in source_files.items():
                rel = Path(rel_text)
                target = dest / rel
                if protection.file(rel):
                    # Runtime torrent data belongs only to the installed copy.
                    if protection.directory(rel):
                        continue
                    if exists(target):
                        continue
                    # Install a missing default, but never claim user data as
                    # removable plugin source.
                else:
                    tracked.append(rel_text)
                if not _same_content(source_file, target):
                    writes.append((source_file, target))

            stale = []
            for rel_text, installed_file in installed.items():
                rel = Path(rel_text)
                if key(rel) in source_keys:
                    continue
                if is_stale(dest, rel, old_manifest, protection):
                    stale.append(installed_file)
            dirs = [dest] + [
                dest / rel for rel in source_dirs if not protection.directory(rel)
            ]
            manifest_data = (
                json.dumps({"version": 1, "files": sorted(tracked)}, indent=2) + "\n"
            ).encode("utf-8")

        removable = set(stale)
        remove_dirs: List[Path] = []
        for target in (
            [target for _, target in writes]
            + stale
            + dirs
            + ([dest / MANIFEST] if not single else [])
        ):
            if not single:
                _check_parents(dest, target, removable)

        if not single and exists(dest / MANIFEST):
            mp = dest / MANIFEST
            if is_link(mp) or not mp.is_file():
                raise PluginUpdateError(f"Cannot write plugin manifest: '{mp}'")

        for _, target in writes:
            if single:
                continue
            if exists(target) and (is_link(target) or target.is_dir()):
                if is_link(target):
                    raise PluginUpdateError(
                        f"Cannot overwrite symbolic link '{target}'. Existing files were kept."
                    )
                # A source directory may become a file only if it contains
                # nothing but obsolete plugin source.
                descendants = list(target.rglob("*"))
                if not descendants and target.is_dir():
                    raise PluginUpdateError(
                        f"Cannot replace existing directory '{target}' with a file. Existing files were kept."
                    )
                for child in descendants:
                    if is_link(child) or (not child.is_dir() and child not in removable):
                        raise PluginUpdateError(
                            f"Cannot replace '{target}': it contains user data. Existing files were kept."
                        )
                for child in descendants:
                    if child.is_dir():
                        remove_dirs.append(child)
                remove_dirs.append(target)
        for directory in dirs:
            if exists(directory) and is_link(directory):
                raise PluginUpdateError(f"Cannot update plugin through a symbolic link: '{directory}'")

        transaction = Path(
            tempfile.mkdtemp(prefix=".mm-update-", dir=str(dest.parent))
        )
        staged: List[Tuple[Path, Path]] = []
        backups: Dict[Path, Path] = {}
        modes: Dict[Path, int] = {}

        # Stage and back up every file before applying any change.
        for index, (source_file, target) in enumerate(writes):
            active = source_file
            temp = transaction / f"n{index}"
            retry_fs(shutil.copy2, source_file, temp, path=source_file)
            staged.append((temp, target))

        if manifest_data is not None:
            mp = dest / MANIFEST
            try:
                unchanged = mp.is_file() and mp.read_bytes() == manifest_data
            except OSError:
                unchanged = False
            if not unchanged:
                temp = transaction / "manifest"
                active = mp
                temp.write_bytes(manifest_data)
                staged.append((temp, mp))

        targets = list(stale) + [target for _, target in staged]
        for index, target in enumerate(targets):
            active = target
            if exists(target) and target.is_file() and not is_link(target):
                backup = transaction / f"b{index}"
                retry_fs(shutil.copy2, target, backup, path=target)
                backups[target] = backup
                modes[target] = target.stat().st_mode

        # Record backup locations in case rollback itself fails.
        (transaction / "recovery.json").write_text(
            json.dumps(
                {str(target): backup.name for target, backup in backups.items()},
                indent=2,
            ),
            encoding="utf-8",
        )

        def apply(target: Path, action: str, operation: Callable[[], Any]) -> None:
            nonlocal active
            active = target
            entry = {"target": target, "action": action}
            journal.append(entry)
            try:
                retry_fs(operation, path=target, writable=True)
            except Exception:
                journal.pop()
                raise

        def make_dir(directory: Path) -> None:
            if directory.exists():
                return
            if directory != dest and directory.parent != directory:
                make_dir(directory.parent)
            apply(directory, "mkdir", lambda: directory.mkdir(exist_ok=True))

        for target in stale:
            apply(target, "file", lambda target=target: os.unlink(target))

        for directory in sorted(set(remove_dirs), key=lambda p: len(p.parts), reverse=True):
            apply(directory, "rmdir", lambda directory=directory: directory.rmdir())

        for directory in dirs:
            # Create missing directories the same way copytree(dirs_exist_ok=True)
            # does: existing directories and all their contents remain.
            make_dir(directory)

        for temp, target in staged:
            if not single:
                make_dir(target.parent)
            apply(target, "file", lambda temp=temp, target=target: os.replace(temp, target))

    except BaseException as exc:
        rollback_errors: List[str] = []
        for entry in reversed(journal):
            target = entry["target"]
            action = entry["action"]
            try:
                if action == "mkdir":
                    if target.is_dir():
                        # Do not remove a directory containing files created
                        # concurrently by another process.
                        try:
                            target.rmdir()
                        except OSError:
                            if any(target.iterdir()):
                                continue
                            raise
                elif action == "rmdir":
                    target.mkdir(parents=True, exist_ok=True)
                elif target in backups:
                    if exists(target) and not is_link(target):
                        try:
                            if not target.stat().st_mode & stat.S_IWRITE:
                                os.chmod(target, target.stat().st_mode | stat.S_IWRITE)
                        except OSError:
                            pass
                    backup = backups[target]
                    retry_fs(os.replace, backup, target, path=target, writable=True)
                    try:
                        os.chmod(target, stat.S_IMODE(modes[target]))
                    except OSError:
                        pass
                elif exists(target):
                    retry_fs(os.unlink, target, path=target, writable=True)
            except Exception as rollback_exc:
                rollback_errors.append(f"'{target}': {rollback_exc}")

        if isinstance(exc, KeyboardInterrupt) or isinstance(exc, SystemExit):
            if rollback_errors:
                retained = True
            raise
        if isinstance(exc, PluginUpdateError) and not journal:
            raise
        if is_lock_error(exc):
            # The failing operation may name a different file, for example a
            # parent directory. Prefer the target recorded by the transaction.
            message = locked_message(active, exc)
        else:
            message = f"Could not update plugin '{dest.name}' at '{active}': {exc}."
        if rollback_errors:
            retained = True
            message += (
                " Some files could not be restored automatically: "
                + "; ".join(rollback_errors)
                + f". Recovery copies are in '{transaction}'."
            )
        else:
            message += " The previous plugin files and user data were kept."
        raise PluginUpdateError(message) from exc
    finally:
        if transaction is not None and not retained:
            cleanup(transaction)
