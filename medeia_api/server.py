from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import API_CONFIG_SCHEMA, __version__
from .runtime import PACKAGE_ROOT, ensure_core_path, workspace_root

ensure_core_path()

_SERVER: Optional[ThreadingHTTPServer] = None
_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_LATEST_JOB_ID = ""
_JOB_NUMBER_COUNTER = 0
_JOBS_LOCK = threading.Lock()
_JOB_RUN_LOCK = threading.RLock()
_PIPELINE_EXECUTOR: Any = None
_PIPELINE_LOCK = threading.Lock()
_PROFILE_CACHE: Dict[str, Dict[str, Any]] = {}
_SHARED_PIPELINE_STATE: Any = None
_PIPELINE_STATE_LOCK = threading.Lock()
_PLUGIN_INSTALL_LOCK = threading.Lock()
_DIALOG_LOCK = threading.Lock()
_LAST_PICK_DIR = ""
_PLUGIN_INSTALL_STATE: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "completed": 0,
    "current": "",
    "phase": "",
    "results": [],
    "available": [],
    "plugins": [],
    "error": "",
    "install_ok": True,
    "started": 0.0,
    "finished": 0.0,
}


class _JobLogStream:
    """Bounded per-job log capture stream that also mirrors to the server log."""

    def __init__(self, limit: int = 24000, mirror: Any = None) -> None:
        self._limit = limit
        self._mirror = mirror
        self._chunks: List[str] = []
        self._size = 0
        self._lock = threading.Lock()

    def write(self, text: Any) -> int:
        value = str(text or "")
        if not value:
            return 0
        if self._mirror is not None:
            try:
                self._mirror.write(value)
            except Exception:
                pass
        with self._lock:
            self._chunks.append(value)
            self._size += len(value)
            while self._size > self._limit and len(self._chunks) > 1:
                removed = self._chunks.pop(0)
                self._size -= len(removed)
            if self._size > self._limit:
                self._chunks = [self._chunks[-1][-self._limit:]]
                self._size = len(self._chunks[0])
        return len(value)

    def flush(self) -> None:
        if self._mirror is not None:
            try:
                self._mirror.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False

    def text(self) -> str:
        with self._lock:
            return "".join(self._chunks)


def _clean_job_logs(text: str) -> str:
    import re

    cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(text or ""))
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned.strip()


def _tail_log_line(text: str) -> str:
    border = "│┃┌┐└┘─━┏┓┗┛┣┫┳┻╋ "
    for raw in reversed(str(text or "").splitlines()):
        line = raw.strip()
        if not line:
            continue
        if line[0] in border:
            line = line.strip(border)
            if not line:
                continue
        return line[:240]
    return ""


def _pipeline_context():
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        global _SHARED_PIPELINE_STATE
        from SYS import pipeline_state

        with _PIPELINE_STATE_LOCK:
            if _SHARED_PIPELINE_STATE is None:
                _SHARED_PIPELINE_STATE = pipeline_state.get_pipeline_state()
            state = _SHARED_PIPELINE_STATE
        with pipeline_state.use_pipeline_state(state) as active:
            yield active

    return _ctx()


def read_settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if config is None:
        from SYS.config import load_config

        config = load_config()
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    block = plugin.get("api") if isinstance(plugin, dict) else {}
    if not isinstance(block, dict):
        block = {}
    enabled = str(block.get("enabled", os.environ.get("MEDEIA_API", ""))).strip().lower()
    host = str(block.get("host") or os.environ.get("MEDEIA_API_HOST") or "0.0.0.0").strip() or "0.0.0.0"
    try:
        port = int(block.get("port") or os.environ.get("MEDEIA_API_PORT") or 8765)
    except (TypeError, ValueError):
        port = 8765
    frontend = str(block.get("frontend", "true")).strip().lower()
    return {
        "enabled": enabled in {"1", "true", "yes", "on"},
        "host": host,
        "port": port,
        "token": str(block.get("token") or os.environ.get("MEDEIA_API_TOKEN") or "").strip(),
        "instance": str(block.get("instance") or "rpi").strip() or "rpi",
        "frontend": frontend in {"1", "true", "yes", "on"},
    }


_DEPENDENCY_PACKAGES = (
    ("yt-dlp", "yt_dlp"),
    ("yt-dlp-ejs", "yt_dlp_ejs"),
    ("httpx", "httpx"),
    ("requests", "requests"),
    ("urllib3", "urllib3"),
    ("certifi", "certifi"),
    ("rich", "rich"),
    ("typer", "typer"),
    ("prompt-toolkit", "prompt_toolkit"),
    ("textual", "textual"),
    ("pypdf", "pypdf"),
    ("mutagen", "mutagen"),
    ("Pillow", "PIL"),
    ("lxml", "lxml"),
    ("tqdm", "tqdm"),
    ("python-dateutil", "dateutil"),
    ("pycryptodome", "Crypto"),
    ("zstandard", "zstandard"),
    ("ffmpeg-python", "ffmpeg"),
    ("curl-cffi", "curl_cffi"),
    ("playwright", "playwright"),
    ("beautifulsoup4", "bs4"),
    ("cloudscraper", "cloudscraper"),
    ("aiohttp", "aiohttp"),
    ("cbor2", "cbor2"),
)


def _dependency_versions() -> Dict[str, str]:
    import importlib.metadata
    import platform

    versions: Dict[str, str] = {
        "python": platform.python_version(),
        "medeia-api": __version__,
    }
    try:
        versions["medeia-macina"] = importlib.metadata.version("medeia-macina")
    except Exception:
        pass
    for distribution, module_name in _DEPENDENCY_PACKAGES:
        value = ""
        try:
            value = str(importlib.metadata.version(distribution))
        except Exception:
            value = ""
        if not value:
            try:
                module = __import__(module_name)
                value = str(getattr(module, "__version__", "") or "")
            except Exception:
                value = ""
        if value:
            versions[distribution] = value
    try:
        from PluginCore.registry import REGISTRY

        for info in REGISTRY.iter_plugins():
            name = str(getattr(info, "canonical_name", "") or "").strip()
            version = str(getattr(info.plugin_class, "PLUGIN_VERSION", "") or "").strip()
            if name and version:
                versions[f"plugin:{name}"] = version
    except Exception:
        pass
    return versions


def _instances(config: Dict[str, Any]) -> List[str]:
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    hydrus = plugin.get("hydrusnetwork") if isinstance(plugin, dict) else {}
    if not isinstance(hydrus, dict):
        return []
    names = []
    for key, value in hydrus.items():
        if isinstance(value, dict):
            names.append(str(value.get("NAME") or key))
    return names


def _format_rows(url: str) -> List[Dict[str, Any]]:
    from plugins.ytdlp.tooling import (
        collapse_picker_formats,
        get_selection_format_id,
        is_browseable_format,
        list_formats,
    )

    formats = list_formats(url, no_playlist=True, timeout_seconds=25) or []
    rows: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in collapse_picker_formats(formats, include_audio_only=True):
        if not isinstance(item, dict):
            continue
        if not is_browseable_format(item, include_audio_only=True):
            continue
        format_id = str(item.get("format_id") or "")
        selector_id = get_selection_format_id(item) or format_id
        if not selector_id or selector_id in seen_ids:
            continue
        seen_ids.add(selector_id)
        vcodec = str(item.get("vcodec") or "none")
        acodec = str(item.get("acodec") or "none")
        if vcodec == "none" and acodec != "none":
            kind = "audio"
        elif vcodec != "none" and acodec != "none":
            kind = "muxed"
        elif vcodec != "none":
            kind = "video"
        else:
            kind = "other"
        height = item.get("height")
        if not isinstance(height, (int, float)):
            resolution_text = str(item.get("resolution") or item.get("format_note") or "")
            import re

            match = re.search(r"(\d{3,5})x(\d{3,5})", resolution_text)
            height = int(match.group(2)) if match else 0
        rows.append({
            "id": selector_id,
            "ext": str(item.get("ext") or ""),
            "resolution": str(item.get("resolution") or item.get("format_note") or ""),
            "size": int(item.get("filesize") or item.get("filesize_approx") or 0),
            "vcodec": vcodec,
            "acodec": acodec,
            "kind": kind,
            "height": int(height or 0),
            "abr": float(item.get("abr") or 0),
        })
        if len(rows) >= 200:
            break
    return rows


_DIRECT_FILE_EXT_KINDS = {
    "pdf": "text", "epub": "text", "mobi": "text", "azw3": "text", "txt": "text",
    "doc": "text", "docx": "text", "rtf": "text", "odt": "text", "djvu": "text",
    "cbz": "text", "cbr": "text", "html": "text", "htm": "text", "md": "text",
    "csv": "text", "json": "text", "xml": "text", "xls": "text", "xlsx": "text",
    "ppt": "text", "pptx": "text",
    "jpg": "image", "jpeg": "image", "png": "image", "gif": "image", "webp": "image",
    "tif": "image", "tiff": "image", "bmp": "image", "svg": "image", "avif": "image",
    "mp3": "audio", "wav": "audio", "flac": "audio", "ogg": "audio", "opus": "audio",
    "m4a": "audio", "aac": "audio", "aiff": "audio", "wma": "audio",
    "mp4": "video", "mkv": "video", "webm": "video", "avi": "video", "mov": "video",
    "wmv": "video", "flv": "video", "m4v": "video", "mpg": "video", "mpeg": "video",
    "ts": "video", "ogv": "video",
    "zip": "file", "rar": "file", "7z": "file", "tar": "file", "gz": "file",
    "bz2": "file", "xz": "file", "iso": "file",
}


def _probe_direct_file_info(url: str) -> Optional[Dict[str, Any]]:
    from urllib.parse import unquote, urlparse

    raw = str(url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return None
    try:
        parsed = urlparse(raw)
        path = unquote(parsed.path or "").rstrip("/")
        filename = path.rsplit("/", 1)[-1].strip()
    except Exception:
        return None
    if not filename or "." not in filename:
        return None
    ext = filename.rsplit(".", 1)[-1].strip().lower()
    kind = _DIRECT_FILE_EXT_KINDS.get(ext)
    if not kind:
        return None
    type_label = f"{ext.upper()} file"
    return {
        "id": "__direct__",
        "label": filename,
        "url": raw,
        "format": type_label,
        "ext": ext,
        "size": 0,
        "kind": kind,
        "type_label": type_label,
        "resolution": "",
        "vcodec": "",
        "acodec": "",
        "source": "direct URL",
    }


def _probe_playwright_available() -> bool:
    try:
        from PluginCore.registry import get_plugin
        from SYS.config import load_config

        plugin = get_plugin("playwright", load_config())
        return plugin is not None
    except Exception:
        return False


def _normalize_probe_result(data: Dict[str, Any], plugin_name: str, url: str) -> Dict[str, Any]:
    result = dict(data)
    result.setdefault("ok", True)
    result["plugin"] = str(result.get("plugin") or plugin_name)
    result.setdefault("download_plugin", result["plugin"])
    result.setdefault("title", "")
    result.setdefault("extractor", "")
    result.setdefault("uploader", "")
    result.setdefault("duration", 0)
    result.setdefault("url", url)
    result.setdefault("playlist", False)
    result.setdefault("entries", 0)
    result.setdefault("formats", [])
    result.setdefault("fields", [])
    result.setdefault("options", [])
    result.setdefault("editions", [])
    result.setdefault("warning", "")
    return result


def _probe_duplicate_check(raw_urls: List[str]) -> Dict[str, Any]:
    urls: List[str] = []
    for raw in raw_urls:
        text = str(raw or "").strip()
        lowered = text.lower()
        if text and lowered.startswith(("http://", "https://")) and text not in urls:
            urls.append(text)
    if not urls:
        return {
            "checked": False,
            "duplicate": False,
            "count": 0,
            "matches": [],
            "urls": [],
            "summary": "No HTTP(S) URL to check.",
        }
    try:
        from SYS.config import load_config
        from cmdlet import _shared as sh
        from cmdlet.file.download import Download_File, _init_storage

        config = load_config()
        init_storage = getattr(Download_File, "_init_storage", None) or _init_storage
        storage, hydrus_available = init_storage(config)
        if storage is None:
            return {
                "checked": False,
                "duplicate": False,
                "count": 0,
                "matches": [],
                "urls": urls,
                "summary": "Storage is unavailable.",
            }
        refs_by_url = Download_File._collect_existing_url_match_refs_for_urls(
            storage,
            urls,
            hydrus_available=hydrus_available,
            config=config,
        )
        matches: List[Dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for original_url, refs in (refs_by_url or {}).items():
            for ref in refs or []:
                if not isinstance(ref, dict):
                    continue
                backend_name = str(ref.get("backend_name") or "").strip()
                normalized_hash = sh.normalize_hash(str(ref.get("hash") or ""))
                backend = ref.get("backend")
                if ref.get("is_exact") and normalized_hash:
                    candidate = Download_File._fetch_duplicate_metadata_for_hash(
                        backend,
                        backend_name=backend_name,
                        file_hash=normalized_hash,
                    )
                else:
                    item = ref.get("item")
                    candidate = dict(item) if isinstance(item, dict) else {"hash": normalized_hash or "", "store": backend_name}
                if not isinstance(candidate, dict):
                    candidate = {}
                if normalized_hash:
                    candidate.setdefault("hash", normalized_hash)
                candidate.setdefault("store", backend_name)
                row = Download_File._build_duplicate_display_row(
                    candidate,
                    backend_name=backend_name,
                    original_url=original_url,
                )
                meta = row.get("full_metadata") if isinstance(row.get("full_metadata"), dict) else {}
                title = str(
                    meta.get("title")
                    or meta.get("Title")
                    or row.get("title")
                    or row.get("Title")
                    or ""
                )
                key = (backend_name.lower(), normalized_hash or title)
                if key in seen:
                    continue
                seen.add(key)
                matches.append({
                    "title": title,
                    "store": backend_name,
                    "instance": backend_name,
                    "hash": normalized_hash or str(meta.get("hash") or row.get("hash") or ""),
                    "ext": str(meta.get("ext") or row.get("ext") or ""),
                    "size": meta.get("size_bytes") or meta.get("size") or row.get("size_bytes") or row.get("size") or 0,
                    "url": original_url,
                    "plugin": str(meta.get("plugin") or getattr(backend, "STORE_TYPE", "") or ""),
                })
        duplicate = bool(matches)
        summary = (
            f"Already in storage ({len(matches)} match{'es' if len(matches) != 1 else ''})."
            if duplicate
            else "Not found in configured storage."
        )
        return {
            "checked": True,
            "duplicate": duplicate,
            "count": len(matches),
            "matches": matches,
            "urls": urls,
            "summary": summary,
        }
    except Exception as exc:
        return {
            "checked": False,
            "duplicate": False,
            "count": 0,
            "matches": [],
            "urls": urls,
            "error": str(exc),
            "summary": "Duplicate check failed.",
        }


def _attach_probe_duplicate_check(result: Dict[str, Any], url: str) -> Dict[str, Any]:
    result["duplicate_check"] = _probe_duplicate_check([url, str(result.get("url") or "")])
    return result


def probe(url: str) -> Dict[str, Any]:
    direct_info = _probe_direct_file_info(url)
    if direct_info is not None:
        from urllib.parse import urlparse

        host = (urlparse(str(url)).hostname or "").lower()
        is_archive = host.endswith("archive.org")
        tool_plugin = "archiveorg" if is_archive else "direct"
        label = str(direct_info.get("label") or "").strip()
        title = label.rsplit(".", 1)[0] if "." in label else label
        result = _normalize_probe_result(
            {
                "ok": True,
                "plugin": tool_plugin,
                "download_plugin": "archiveorg" if is_archive else "",
                "title": title,
                "extractor": "Direct file",
                "uploader": "",
                "duration": 0,
                "url": str(url),
                "playlist": False,
                "entries": 0,
                "formats": [direct_info],
                "fields": [],
                "warning": "",
            },
            tool_plugin,
            url,
        )
        return _attach_probe_duplicate_check(result, url)

    plugin_name = ""
    try:
        from PluginCore.registry import get_plugin, match_plugin_name_for_url
        from SYS.config import load_config

        plugin_name = str(match_plugin_name_for_url(url) or "").strip()
        if plugin_name and plugin_name.lower() not in {"ytdlp", "yt-dlp"}:
            try:
                plugin = get_plugin(plugin_name, load_config())
                hook = getattr(plugin, "probe_url", None)
                if callable(hook):
                    data = hook(url)
                    if isinstance(data, dict):
                        return _attach_probe_duplicate_check(
                            _normalize_probe_result(data, plugin_name, url),
                            url,
                        )
            except Exception as exc:
                return _attach_probe_duplicate_check(
                    _normalize_probe_result(
                        {
                            "ok": True,
                            "title": "",
                            "extractor": plugin_name,
                            "url": url,
                            "formats": [],
                            "fields": [],
                            "warning": f"{plugin_name} probe failed: {exc}",
                        },
                        plugin_name,
                        url,
                    ),
                    url,
                )
    except Exception:
        pass

    from plugins.ytdlp.tooling import probe_url

    formats_state: Dict[str, Any] = {"rows": [], "error": ""}

    def _formats_worker() -> None:
        try:
            formats_state["rows"] = _format_rows(url)
        except Exception as exc:
            formats_state["error"] = str(exc)

    worker = threading.Thread(target=_formats_worker, daemon=True, name="medeia-probe-formats")
    worker.start()
    info = probe_url(url, no_playlist=True, timeout_seconds=40) or {}
    worker.join(timeout=30)
    if not info.get("title") and not info.get("extractor"):
        try:
            retry = probe_url(url, no_playlist=True, timeout_seconds=15) or {}
            if retry.get("title") or retry.get("extractor"):
                info = retry
        except Exception:
            pass
    entries = info.get("entries") if isinstance(info.get("entries"), list) else []
    warning = formats_state["error"]
    if not info.get("title") and not info.get("extractor") and plugin_name:
        warning = warning or f"{plugin_name} did not return probe metadata for this URL."
    result = _normalize_probe_result(
        {
            "ok": True,
            "plugin": "ytdlp",
            "download_plugin": "ytdlp",
            "title": info.get("title") or "",
            "extractor": info.get("extractor") or "",
            "uploader": info.get("uploader") or "",
            "duration": info.get("duration") or 0,
            "url": info.get("webpage_url") or url,
            "playlist": bool(entries),
            "entries": len(entries),
            "formats": formats_state["rows"],
            "fields": [],
            "warning": warning,
        },
        "ytdlp",
        url,
    )

    if not result.get("formats"):
        direct_info = _probe_direct_file_info(url)
        if direct_info:
            result["formats"] = [direct_info]
            result["extractor"] = "Direct file"
            if not result.get("title"):
                result["title"] = str(direct_info.get("label") or "")
            if str(plugin_name or "").lower() == "archiveorg":
                result["plugin"] = "archiveorg"
                result["download_plugin"] = "archiveorg"
            else:
                result["plugin"] = "direct"
                result["download_plugin"] = ""
            result["warning"] = ""
        elif _probe_playwright_available():
            result["formats"] = [{
                "id": "__screenshot__",
                "label": "Capture page screenshot (Playwright)",
                "url": url,
                "format": "Screenshot",
                "ext": "webp",
                "size": 0,
                "kind": "screenshot",
                "type_label": "Screenshot",
                "resolution": "full page",
                "vcodec": "",
                "acodec": "",
                "source": "playwright",
            }]
            result["plugin"] = "playwright"
            result["download_plugin"] = "playwright"
            if str(result.get("extractor") or "").strip().lower() in {"", "generic"}:
                result["extractor"] = "Web page"
            result["warning"] = "No direct file or media formats detected. You can capture a page screenshot with Playwright."
        elif not result.get("warning"):
            result["warning"] = "No downloadable file or media formats detected for this URL."

    return _attach_probe_duplicate_check(result, url)


def _action_label(tokens: List[str]) -> str:
    if not tokens:
        return ""
    name = str(tokens[0] or "").strip().lstrip(".").lower()
    labels = {
        "get-metadata": "Details",
        "metadata": "Details",
        "download-file": "Download",
        "add-file": "Add",
        "search-file": "Search",
        "file": "Open",
    }
    if name in labels:
        return labels[name]
    return name.replace("-", " ").replace("_", " ").title()


def _plugin_profile(name: str) -> Dict[str, Any]:
    fallback = {"select": "command", "tags": False, "urls": False, "delete": False}
    if not name:
        return fallback
    cached = _PROFILE_CACHE.get(name)
    if cached is not None:
        return cached
    try:
        from PluginCore.registry import get_plugin
        from SYS.config import load_config

        plugin = get_plugin(name, load_config())
        profile = getattr(plugin, "api_profile", None)
        data = profile() if callable(profile) else None
        if isinstance(data, dict):
            result = {
                "select": str(data.get("select") or "command"),
                "tags": bool(data.get("tags")),
                "urls": bool(data.get("urls") or getattr(plugin, "supports_url_association", False)),
                "delete": bool(data.get("delete") or getattr(plugin, "delete_hash", None)),
            }
            _PROFILE_CACHE[name] = result
            return result
    except Exception:
        return fallback
    return fallback


def _plugin_for_store(store: Any) -> str:
    text = str(store or "").strip()
    if not text:
        return ""
    if text.lower() == "local":
        return "local"
    try:
        from SYS.config import load_config

        plugin_cfg = load_config().get("plugin")
        if isinstance(plugin_cfg, dict):
            for name, block in plugin_cfg.items():
                if not isinstance(block, dict):
                    continue
                for key, value in block.items():
                    if not isinstance(value, dict):
                        continue
                    names = {
                        str(value.get("NAME") or key).strip().lower(),
                        str(key).strip().lower(),
                    }
                    if text.lower() in names:
                        return str(name)
    except Exception:
        pass
    return ""


def _row_plugin(row: Any, table: Any, fallback_item: Any = None) -> str:
    payload = getattr(row, "payload", None)
    if payload is None:
        payload = fallback_item
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if isinstance(data, dict):
        meta = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
        extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
        plugin = str(
            data.get("plugin")
            or data.get("prov")
            or data.get("source")
            or data.get("table")
            or meta.get("plugin")
            or extra.get("plugin")
            or extra.get("source")
            or ""
        ).strip()
        if plugin:
            return plugin
        for store_value in (
            data.get("store"),
            data.get("instance"),
            meta.get("store"),
            meta.get("instance"),
            extra.get("store"),
            extra.get("instance"),
        ):
            mapped = _plugin_for_store(store_value)
            if mapped:
                return mapped
    return str(getattr(table, "table", "") or "").split(".", 1)[0]


def _row_is_browsable(row: Any, fallback_item: Any = None) -> bool:
    payload = getattr(row, "payload", None) if row is not None else None
    if payload is None:
        payload = fallback_item
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if not isinstance(data, dict):
        return False
    full = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
    for source in (data, full, meta, extra):
        for key in ("browse", "browsable", "expandable"):
            if source.get(key):
                return True
    return False


def _row_action(table: Any, row: Any, index: int, fallback_item: Any = None) -> Dict[str, Any]:
    explicit_tokens: List[str] = []
    action = getattr(row, "selection_action", None)
    if isinstance(action, (list, tuple)) and action:
        explicit_tokens = [str(part) for part in action if part is not None]
    if not explicit_tokens:
        payload = getattr(row, "payload", None)
        data = payload.to_dict() if hasattr(payload, "to_dict") else payload
        if isinstance(data, dict):
            candidate = data.get("_selection_action")
            if isinstance(candidate, (list, tuple)) and candidate:
                explicit_tokens = [str(part) for part in candidate if part is not None]
    auto_tokens: List[str] = []
    if not explicit_tokens:
        try:
            from PluginCore.registry import selection_auto_stage_for_table

            auto = selection_auto_stage_for_table(str(getattr(table, "table", "") or ""))
            if isinstance(auto, (list, tuple)) and auto:
                auto_tokens = [str(part) for part in auto if part is not None]
        except Exception:
            auto_tokens = []
    tokens = explicit_tokens or auto_tokens
    plugin = _row_plugin(row, table, fallback_item)
    profile = _plugin_profile(plugin)
    if _row_is_browsable(row, fallback_item):
        return {
            "label": "Browse",
            "command": f"@{index}",
            "tokens": [],
            "view": "browse",
            "tags": False,
            "plugin": plugin,
            "pipe": False,
            "auto_stage": False,
            "needs_destination": False,
        }
    pipe = False
    auto_stage = False
    needs_destination = False
    if profile.get("select") == "item":
        label = "Details"
        command = f"@{index}"
    elif tokens:
        label = _action_label(tokens) or "Open"
        command = " ".join(tokens)
        auto_stage = not explicit_tokens
        head = str(tokens[0]).replace("_", "-").strip().lower()
        flags = {str(part).strip().lower() for part in tokens[1:]}
        needs_destination = head == "download-file" or (
            head == "file" and ("-download" in flags or "--download" in flags)
        )
        if needs_destination:
            label = "Download…"
    else:
        pipe = True
        label = "Add…"
        command = f"@{index}"
    return {
        "label": label,
        "command": command,
        "tokens": tokens,
        "view": profile.get("select") or "command",
        "tags": bool(profile.get("tags")),
        "plugin": plugin,
        "pipe": pipe,
        "auto_stage": auto_stage,
        "needs_destination": needs_destination,
    }


_HYDRUS_SESSION_CACHE: Dict[tuple[str, str], tuple[str, float]] = {}


def _raw_url_items(value: Any) -> List[str]:
    import ast

    raw_items: List[str] = []
    if isinstance(value, (list, tuple)):
        raw_items = [str(item).strip() for item in value if str(item or "").strip()]
    else:
        text = str(value or "").strip()
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = ast.literal_eval(text)
            except Exception:
                parsed = None
            if isinstance(parsed, (list, tuple)):
                raw_items = [str(item).strip() for item in parsed if str(item or "").strip()]
        elif text:
            raw_items = [text]
    return [item for item in raw_items if item.lower().startswith(("http://", "https://"))]


def _strip_url_keys(url: str) -> str:
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(url)
    query = [
        (key, val)
        for key, val in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in {"hydrus-client-api-access-key", "access_key", "api_key"}
    ]
    return urlunparse(parsed._replace(query=urlencode(query)))


def _hydrus_session_url(raw_url: str) -> str:
    """Swap a Hydrus access key in a URL for a short-lived session key."""
    import ssl
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(raw_url)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    access_key = ""
    clean_pairs = []
    for key, value in pairs:
        if key.lower() in {"hydrus-client-api-access-key", "access_key", "api_key"}:
            access_key = access_key or str(value or "")
        else:
            clean_pairs.append((key, value))
    clean_url = urlunparse(parsed._replace(query=urlencode(clean_pairs)))
    if not access_key or parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return clean_url
    base = f"{parsed.scheme}://{parsed.netloc}"
    cache_key = (base, access_key)
    now = time.time()
    cached = _HYDRUS_SESSION_CACHE.get(cache_key)
    session_key = ""
    if cached and cached[1] > now:
        session_key = cached[0]
    else:
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if parsed.scheme == "https":
                conn = http.client.HTTPSConnection(
                    parsed.hostname, port, timeout=2.0, context=ssl._create_unverified_context()
                )
            else:
                conn = http.client.HTTPConnection(parsed.hostname, port, timeout=2.0)
            try:
                conn.request("GET", "/session_key", headers={"Hydrus-Client-API-Access-Key": access_key})
                response = conn.getresponse()
                raw = response.read()
                status = response.status
            finally:
                conn.close()
            if status == 200:
                data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
                if isinstance(data, dict):
                    session_key = str(data.get("session_key") or "")
        except Exception:
            session_key = ""
        if session_key:
            _HYDRUS_SESSION_CACHE[cache_key] = (session_key, now + 1800)
    if session_key:
        clean_pairs.append(("Hydrus-Client-API-Session-Key", session_key))
        return urlunparse(parsed._replace(query=urlencode(clean_pairs)))
    clean_pairs.append(("Hydrus-Client-API-Access-Key", access_key))
    return urlunparse(parsed._replace(query=urlencode(clean_pairs)))


def _url_list(value: Any) -> List[str]:
    return [_strip_url_keys(item) for item in _raw_url_items(value)]


def stage_upload(body: Dict[str, Any]) -> Dict[str, Any]:
    from concurrent import futures as _futures
    from pathlib import Path
    from SYS.config import load_config
    from SYS.utils import sha256_file
    from SYS.utils_constant import ALL_SUPPORTED_EXTENSIONS
    from cmdlet import _shared as sh

    raw_path = str(body.get("path") or "").strip().strip('"')
    if not raw_path:
        raise ValueError("Choose a file or folder first.")
    target = Path(raw_path).expanduser()
    if not target.exists():
        raise ValueError(f"Path not found: {target}")
    plugin_name = str(body.get("plugin") or "").strip()
    instance_name = str(body.get("instance") or "").strip()
    supported = {str(ext).lower() for ext in ALL_SUPPORTED_EXTENSIONS}

    skipped_unsupported = 0
    if target.is_file():
        candidates = [target]
    elif target.is_dir():
        candidates = []
        for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if not item.is_file():
                continue
            if item.suffix.lower() in supported:
                candidates.append(item)
            else:
                skipped_unsupported += 1
    else:
        raise ValueError("Path is neither a file nor a folder.")
    if not candidates:
        raise ValueError("No supported files were found in that folder.")
    truncated = False
    if len(candidates) > 1000:
        candidates = candidates[:1000]
        truncated = True

    def _hash_file(path: Path) -> tuple[Path, int, str]:
        try:
            size = int(path.stat().st_size)
        except Exception:
            size = 0
        try:
            digest = sha256_file(path)
        except Exception:
            digest = ""
        return path, size, str(digest or "").lower()

    with _futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(candidates)))) as executor:
        file_infos = list(executor.map(_hash_file, candidates))

    backend = None
    duplicate_error = ""
    try:
        config = load_config()
        target_name = instance_name or plugin_name
        if target_name:
            backend, _registry, _exc = sh.get_preferred_store_backend(config, target_name, suppress_debug=True)
    except Exception as exc:
        duplicate_error = str(exc)
    duplicate_checked = bool(backend is not None and callable(getattr(backend, "has_file", None)))
    in_store: Dict[str, bool] = {}
    if duplicate_checked and backend is not None:
        hashes = [digest for _path, _size, digest in file_infos if digest]

        def _exists(digest: str) -> tuple[str, bool]:
            try:
                return digest, bool(backend.has_file(digest))
            except Exception:
                return digest, False

        if hashes:
            with _futures.ThreadPoolExecutor(max_workers=min(8, len(hashes))) as executor:
                for digest, exists in executor.map(_exists, hashes):
                    in_store[digest] = exists

    hash_counts: Dict[str, int] = {}
    for _path, _size, digest in file_infos:
        if digest:
            hash_counts[digest] = hash_counts.get(digest, 0) + 1

    files: List[Dict[str, Any]] = []
    for index, (path, size, digest) in enumerate(file_infos, 1):
        suffix = path.suffix.lower()
        ext = suffix.lstrip(".")
        try:
            relative = str(path.relative_to(target)) if target.is_dir() else path.name
        except Exception:
            relative = path.name
        dup_store = bool(in_store.get(digest, False)) if digest else False
        dup_selection = bool(digest and hash_counts.get(digest, 0) > 1)
        files.append({
            "index": index,
            "path": str(path.resolve()),
            "name": path.name,
            "relative_path": relative,
            "ext": ext,
            "size": int(size or 0),
            "hash": digest,
            "supported": suffix in supported,
            "duplicate_in_store": dup_store,
            "duplicate_in_selection": dup_selection,
            "duplicate": bool(dup_store or dup_selection),
            "duplicate_checked": duplicate_checked,
        })

    duplicate_count = sum(1 for item in files if item.get("duplicate"))
    return {
        "ok": True,
        "path": str(target.resolve()),
        "kind": "folder" if target.is_dir() else "file",
        "plugin": plugin_name,
        "instance": instance_name,
        "files": files,
        "count": len(files),
        "duplicate_count": duplicate_count,
        "duplicate_checked": duplicate_checked,
        "duplicate_error": duplicate_error,
        "skipped_unsupported": skipped_unsupported,
        "truncated": truncated,
    }


def _run_upload_job(
    job_id: str,
    paths: List[str],
    plugin_name: str,
    instance_name: str,
    tags: Optional[List[str]] = None,
) -> None:
    from pathlib import Path
    from SYS import logger as sys_logger
    from SYS import pipeline_state as pipeline_state_mod
    from SYS.cli_syntax import tokenize_command

    job_state = pipeline_state_mod.PipelineState()
    state_token = pipeline_state_mod._CTX_STATE.set(job_state)
    log_stream: Any = None
    previous_log_stream: Any = None
    job_number: Any = None
    try:
        with _JOBS_LOCK:
            target = _JOBS.get(job_id)
            if target is not None:
                target["status"] = "running"
                target["started"] = time.time()
                target["status_text"] = f"Uploading 0/{len(paths)}"
                target["log_stream"] = _JobLogStream(mirror=sys.stdout)
                log_stream = target["log_stream"]
                previous_log_stream = sys_logger.get_thread_stream()
                job_number = target.get("number")
        if log_stream is not None:
            sys_logger.set_thread_stream(log_stream)
            if job_number is not None:
                try:
                    log_stream.write(f"[job #{job_number}] started: upload {len(paths)} file(s)\n")
                    log_stream.flush()
                except Exception:
                    pass

        uploaded = 0
        failures: List[str] = []
        resolved_plugin = plugin_name or "hydrusnetwork"
        from SYS.result_table import Row, Table

        combined_table = Table(title="Upload", preserve_order=True)
        combined_items: List[Any] = []
        with pipeline_state_mod.use_pipeline_state(job_state):
            for index, path in enumerate(paths, 1):
                name = Path(path).name
                percent = int(round(((index - 1) / max(1, len(paths))) * 100))
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["percent"] = percent
                        target["status_text"] = f"Uploading {index}/{len(paths)}: {name}"
                        for stage in target.get("stages", []):
                            stage["state"] = "running"
                            stage["status"] = name
                            stage["percent"] = percent
                            stage["done"] = index - 1
                            stage["total"] = len(paths)
                command = f"file -add {_quote(path)} -plugin {_quote(resolved_plugin)}"
                if instance_name:
                    command += f" -instance {_quote(instance_name)}"
                if tags and instance_name:
                    command += f" | metadata -add -instance {_quote(instance_name)} -tag {_quote(','.join(tags))}"
                try:
                    payload = _execute_tokens_payload(tokenize_command(command), command, use_current_state=True)
                except Exception as exc:
                    payload = {"ok": False, "error": str(exc)}
                if payload.get("ok"):
                    uploaded += 1
                    try:
                        from SYS.pipeline_state import get_last_result_items as _get_last_items

                        step_items = list(_get_last_items() or [])
                        if not step_items:
                            step_items = list(getattr(job_state, "last_result_items", []) or [])
                        if not step_items:
                            step_items = list(getattr(job_state, "display_items", []) or [])
                        step_rows = list(payload.get("rows") or [])
                        step_columns = list(payload.get("columns") or [])
                        if not step_rows and step_items:
                            temp_table = Table(title="Upload", preserve_order=True)
                            for step_item in step_items:
                                temp_table.add_result(step_item)
                            if temp_table.rows:
                                step_columns = [col.name for col in temp_table.rows[0].columns]
                                step_rows = [[col.value for col in trow.columns] for trow in temp_table.rows]
                        for row_offset, row_values in enumerate(step_rows):
                            row = Row()
                            for col_name, value in zip(step_columns, row_values):
                                row.add_column(col_name, value)
                            step_item = step_items[row_offset] if row_offset < len(step_items) else None
                            row.payload = step_item
                            combined_table.rows.append(row)
                            combined_items.append(step_item)
                    except Exception:
                        pass
                else:
                    failures.append(f"{name}: {payload.get('error') or 'upload failed'}")

        ok = bool(not failures and uploaded == len(paths))
        message = f"Uploaded {uploaded}/{len(paths)} file(s)."
        if failures:
            message += f" Failed: {'; '.join(failures[:5])}"
        table_payload: Dict[str, Any] = {
            "title": "Upload",
            "columns": [],
            "rows": [],
            "actions": [],
            "details": {"capabilities": {"tags": False, "select": "command"}},
            "bulk": {"tags": False, "urls": False, "delete": False},
        }
        if combined_table.rows or combined_items:
            try:
                with pipeline_state_mod.use_pipeline_state(job_state):
                    pipeline_state_mod.set_last_result_table(combined_table, combined_items, subject=None)
                    table_payload = _table_payload()
            except Exception:
                pass
        final_payload = {
            **table_payload,
            "ok": ok,
            "code": 0 if ok else 1,
            "command": f"upload {len(paths)} file(s)",
            "error": "; ".join(failures),
            "message": message,
            "empty": not bool(table_payload.get("rows")),
        }
        with _JOBS_LOCK:
            target = _JOBS.get(job_id)
            if target is not None:
                if log_stream is not None:
                    target["logs"] = _clean_job_logs(log_stream.text())
                target.pop("log_stream", None)
                target["result"] = final_payload
                target["status"] = "completed" if ok else "failed"
                target["error"] = "" if ok else "; ".join(failures)
                target["status_text"] = "Completed" if ok else (target["error"] or "Failed")
                target["percent"] = 100 if ok else min(99, int(target.get("percent") or 0))
                for stage in target.get("stages", []):
                    stage["state"] = "done" if ok else "failed"
                    stage["percent"] = 100 if ok else int(stage.get("percent") or 0)
                    stage["status"] = message
                if log_stream is not None and job_number is not None:
                    try:
                        log_stream.write(f"[job #{job_number}] {'completed' if ok else 'failed'}\n")
                        log_stream.flush()
                    except Exception:
                        pass
                target["finished"] = time.time()
                target["updated"] = target["finished"]
    except Exception as exc:
        with _JOBS_LOCK:
            target = _JOBS.get(job_id)
            if target is not None:
                if log_stream is not None:
                    target["logs"] = _clean_job_logs(log_stream.text())
                target.pop("log_stream", None)
                target["status"] = "failed"
                target["error"] = str(exc)
                target["status_text"] = str(exc)
                if log_stream is not None and job_number is not None:
                    try:
                        log_stream.write(f"[job #{job_number}] failed: {exc}\n")
                        log_stream.flush()
                    except Exception:
                        pass
                target["finished"] = time.time()
                target["updated"] = target["finished"]
    finally:
        try:
            if previous_log_stream is not None:
                sys_logger.set_thread_stream(previous_log_stream)
        except Exception:
            pass
        try:
            pipeline_state_mod._CTX_STATE.reset(state_token)
        except Exception:
            pass
        with _JOBS_LOCK:
            is_latest = job_id == _LATEST_JOB_ID
        if is_latest:
            _adopt_job_pipeline_state(job_state)


def upload_commit(body: Dict[str, Any]) -> Dict[str, Any]:
    global _LATEST_JOB_ID, _JOB_NUMBER_COUNTER
    from pathlib import Path

    raw_paths = body.get("paths")
    if isinstance(raw_paths, str):
        raw_paths = [raw_paths]
    paths = [str(path).strip() for path in (raw_paths or []) if str(path or "").strip()]
    if not paths:
        raise ValueError("Select at least one file to upload.")
    if len(paths) > 1000:
        raise ValueError("Too many files selected at once.")
    normalized_paths: List[str] = []
    for raw_path in paths:
        candidate = Path(raw_path).expanduser()
        if not candidate.is_file():
            raise ValueError(f"File not found: {raw_path}")
        normalized_paths.append(str(candidate.resolve()))
    plugin_name = str(body.get("plugin") or "hydrusnetwork").strip() or "hydrusnetwork"
    instance_name = str(body.get("instance") or "").strip()
    tags = _parse_tag_input(body.get("tags")) if body.get("tags") else []
    if tags and not instance_name:
        raise ValueError("Select a destination instance before applying tags.")
    if tags:
        for tag in tags:
            if tag.lower().startswith("title:") and not tag.split(":", 1)[1].strip():
                raise ValueError("Title cannot be empty.")

    now = time.time()
    job_id = uuid.uuid4().hex[:12]
    command_text = f"upload {len(normalized_paths)} file(s)"
    job = {
        "id": job_id,
        "number": 0,
        "status": "queued",
        "command": command_text,
        "error": "",
        "percent": 0,
        "status_text": "Queued",
        "created": now,
        "updated": now,
        "started": None,
        "finished": None,
        "stages": [{
            "index": 0,
            "label": "Upload",
            "status": "",
            "percent": 0,
            "done": 0,
            "total": len(normalized_paths),
            "state": "queued",
        }],
        "transfers": {},
        "events": [],
        "event_seq": 0,
        "result": None,
        "logs": "",
    }
    with _JOBS_LOCK:
        done_jobs = [key for key, value in _JOBS.items() if value.get("status") in {"completed", "failed"}]
        if len(done_jobs) > 20:
            for key in sorted(done_jobs, key=lambda k: _JOBS[k].get("updated") or 0)[: len(done_jobs) - 20]:
                _JOBS.pop(key, None)
        _JOB_NUMBER_COUNTER += 1
        job["number"] = _JOB_NUMBER_COUNTER
        _JOBS[job_id] = job
        _LATEST_JOB_ID = job_id
    thread = threading.Thread(
        target=_run_upload_job,
        args=(job_id, normalized_paths, plugin_name, instance_name, tags),
        daemon=True,
        name=f"medeia-upload-{job_id}",
    )
    thread.start()
    return _job_snapshot(job_id) or {"ok": True, "job_id": job_id, "number": job["number"]}


def pick_local_path(body: Dict[str, Any]) -> Dict[str, Any]:
    global _LAST_PICK_DIR
    mode = str(body.get("mode") or "file").strip().lower()
    if mode not in {"file", "folder"}:
        raise ValueError("Picker mode must be file or folder.")
    title = str(body.get("title") or ("Select folder" if mode == "folder" else "Select file")).strip()
    initial_raw = str(body.get("initial") or "").strip()
    initial_dir = ""
    if initial_raw:
        try:
            candidate = Path(initial_raw).expanduser()
            if candidate.is_file():
                candidate = candidate.parent
            if candidate.is_dir():
                initial_dir = str(candidate)
        except Exception:
            initial_dir = ""
    if not initial_dir and _LAST_PICK_DIR and Path(_LAST_PICK_DIR).is_dir():
        initial_dir = _LAST_PICK_DIR
    with _DIALOG_LOCK:
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            try:
                root.attributes("-topmost", True)
            except Exception:
                pass
            try:
                if mode == "folder":
                    selected = filedialog.askdirectory(
                        parent=root,
                        title=title,
                        initialdir=initial_dir or None,
                        mustexist=True,
                    )
                else:
                    selected = filedialog.askopenfilename(
                        parent=root,
                        title=title,
                        initialdir=initial_dir or None,
                        filetypes=[("All files", "*.*")],
                    )
            finally:
                try:
                    root.destroy()
                except Exception:
                    pass
        except Exception as exc:
            raise ValueError(f"Could not open native picker: {exc}")
    selected_text = str(selected or "").strip()
    if not selected_text:
        return {"ok": True, "cancelled": True, "path": ""}
    try:
        selected_path = Path(selected_text)
        _LAST_PICK_DIR = str(selected_path if selected_path.is_dir() else selected_path.parent)
    except Exception:
        pass
    return {"ok": True, "cancelled": False, "path": selected_text}


def _details_from_metadata(meta: Dict[str, Any], title: str = "Item Details") -> Dict[str, Any]:
    ordered_labels = ("Plugin", "Instance", "Path", "Hash", "Title", "Url", "Size", "Ext")
    field_by_label: Dict[str, Dict[str, Any]] = {}
    links: List[Dict[str, str]] = []
    local_file_path = ""
    for label in ordered_labels:
        value = None
        for key, candidate in meta.items():
            if str(key).lower() == label.lower() and candidate not in (None, ""):
                value = candidate
                break
        if value is None:
            continue
        if label.lower() == "url":
            links = [
                {"href": _hydrus_session_url(raw), "label": _strip_url_keys(raw)}
                for raw in _raw_url_items(value)
            ]
            if links:
                field_by_label["Url"] = {
                    "label": "Url",
                    "value": links[0]["href"],
                    "href": links[0]["href"],
                    "links": links,
                }
            continue
        if label.lower() == "path" and str(value).startswith("hydrus://"):
            continue
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(part) for part in value if str(part or "").strip())
        if label.lower() == "path" and str(value).lower().startswith(("http://", "https://")):
            raw_path = str(value)
            field_by_label[label] = {
                "label": label,
                "value": _strip_url_keys(raw_path),
                "href": _hydrus_session_url(raw_path),
            }
            continue
        field_by_label[label] = {"label": label, "value": str(value)}
        if label.lower() == "path":
            candidate_path = resolve_view_file(value)
            if candidate_path is not None:
                local_file_path = str(candidate_path)

    extras_by_after: Dict[str, List[Dict[str, Any]]] = {}
    existing_labels = {key.lower() for key in field_by_label}
    for extra in meta.get("_detail_extras") or []:
        if isinstance(extra, dict):
            extra_label = extra.get("label") or extra.get("name")
            extra_value = extra.get("value")
            extra_after = extra.get("after") or "Hash"
        elif isinstance(extra, (list, tuple)) and len(extra) >= 2:
            extra_label, extra_value = extra[0], extra[1]
            extra_after = extra[2] if len(extra) > 2 else "Hash"
        else:
            continue
        if extra_label is None or extra_value in (None, ""):
            continue
        label_text = str(extra_label).strip()
        if not label_text or label_text.lower() in existing_labels:
            continue
        existing_labels.add(label_text.lower())
        if isinstance(extra_value, (list, tuple)):
            extra_value = ", ".join(str(part) for part in extra_value if str(part or "").strip())
        extras_by_after.setdefault(str(extra_after or "Hash").lower(), []).append(
            {"label": label_text, "value": str(extra_value)}
        )

    fields: List[Dict[str, Any]] = []
    for label in ordered_labels:
        field = field_by_label.get(label)
        if field is not None:
            fields.append(field)
        for extra in extras_by_after.pop(label.lower(), []):
            fields.append(extra)
    for remaining in extras_by_after.values():
        fields.extend(remaining)

    raw_tags = meta.get("Tags") or meta.get("tags") or meta.get("tag") or []
    if isinstance(raw_tags, str):
        tag_items = [raw_tags] if raw_tags.strip() else []
    elif isinstance(raw_tags, (list, tuple, set)):
        tag_items = [str(tag) for tag in raw_tags if str(tag or "").strip()]
    else:
        tag_items = []
    tags = [tag for tag in tag_items if not tag.strip().lower().startswith("title:")]
    namespace_tags: List[str] = []
    freeform_tags: List[str] = []
    try:
        from SYS.result_table import _partition_detail_tags

        namespace_tags, freeform_tags = _partition_detail_tags(tags)
    except Exception:
        if isinstance(tags, (list, tuple)):
            freeform_tags = [str(tag) for tag in tags]
    grouped: Dict[str, List[str]] = {}
    for tag in namespace_tags:
        namespace, _sep, value = str(tag).partition(":")
        grouped.setdefault(namespace, []).append(value)
    plugin_name = ""
    for key, value in meta.items():
        if str(key).lower() == "plugin" and value:
            plugin_name = str(value).strip()
            break
    profile = _plugin_profile(plugin_name) if plugin_name else {"tags": True, "urls": False}
    return {
        "title": title,
        "fields": fields,
        "links": links,
        "tag_groups": [{"namespace": key, "values": values} for key, values in grouped.items()],
        "tags": freeform_tags,
        "namespace_tags": [],
        "freeform_tags": [],
        "target": {
            "hash": str(meta.get("Hash") or meta.get("hash") or meta.get("hash_hex") or ""),
            "instance": str(meta.get("Instance") or meta.get("instance") or meta.get("store") or ""),
            "plugin": plugin_name,
        },
        "capabilities": {
            "tags": bool(profile.get("tags", True)),
            "urls": bool(profile.get("urls")),
            "title": bool(profile.get("tags", True)),
            "delete_file": bool(local_file_path),
            "delete_item": bool(profile.get("delete")) and bool(plugin_name) and bool(meta.get("Hash") or meta.get("hash") or meta.get("hash_hex")),
            "delete_plugin": plugin_name if profile.get("delete") else "",
            "file_path": local_file_path,
            "select": "item",
        },
    }


def _detail_payload(table: Any, items: Optional[List[Any]] = None) -> Dict[str, Any]:
    meta = getattr(table, "item_metadata", None) if table is not None else None
    if isinstance(meta, dict) and meta:
        return _details_from_metadata(meta, str(getattr(table, "detail_title", "") or "Item Details"))
    for item in items or []:
        try:
            from SYS.result_table import extract_item_metadata

            extracted = extract_item_metadata(item)
        except Exception:
            extracted = {}
        if extracted:
            return _details_from_metadata(extracted, "Item Details")
    return {}


def _table_payload() -> Dict[str, Any]:
    from SYS.pipeline_state import get_last_result_items, get_last_result_table

    items = list(get_last_result_items() or [])
    stored_items: List[Any] = []
    table = get_last_result_table()
    columns: List[str] = []
    rows: List[List[str]] = []
    actions: List[Dict[str, Any]] = []
    row_plugins: List[str] = []
    title = ""
    if table is None:
        return {
            "title": "",
            "columns": columns,
            "rows": rows,
            "actions": actions,
            "details": {"capabilities": {"tags": False, "select": "command"}},
            "bulk": {"tags": False, "urls": False},
        }
    title = str(getattr(table, "title", "") or "")
    for index, row in enumerate(getattr(table, "rows", []) or [], 1):
        pairs = row.to_list() if hasattr(row, "to_list") else None
        if pairs is None and isinstance(row, dict):
            pairs = row.get("columns")
        if not isinstance(pairs, list):
            continue
        if not columns:
            columns = [str(pair[0]) for pair in pairs if isinstance(pair, (list, tuple)) and pair]
        rows.append([str(pair[1] if isinstance(pair, (list, tuple)) and len(pair) > 1 else "") for pair in pairs])
        row_plugin = ""
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            if str(pair[0]).strip().lower() == "plugin":
                row_plugin = str(pair[1]).strip()
                break
        row_plugins.append(row_plugin)
        fallback_item = items[index - 1] if index - 1 < len(items) else None
        actions.append(_row_action(table, row, index, fallback_item))
        payload = getattr(row, "payload", None)
        if payload is None and index - 1 < len(items):
            payload = items[index - 1]
        stored_items.append(payload)
        if len(rows) >= 100:
            break
    public = []
    for action in actions:
        public.append({
            "label": action.get("label") or "Open",
            "command": action.get("command") or "",
            "pipe": bool(action.get("pipe")),
            "view": action.get("view") or "command",
            "auto_stage": bool(action.get("auto_stage")),
            "needs_destination": bool(action.get("needs_destination")),
        })
    details: Dict[str, Any] = {"capabilities": {"tags": False, "select": "command"}}
    view_item = any(action.get("view") == "item" for action in actions)
    if view_item and len(stored_items) == 1:
        candidate = _detail_payload(table, items[:1])
        if stored_items[0] is not None:
            try:
                shown = _show_item(stored_items[0], 1).get("details") or {}
                if shown.get("fields"):
                    candidate = shown
            except Exception:
                pass
        if candidate:
            details = candidate
    bulk_tags = False
    bulk_urls = False
    bulk_delete = False
    for plugin_name in set(name for name in row_plugins if name):
        profile = _plugin_profile(plugin_name)
        bulk_tags = bulk_tags or bool(profile.get("tags"))
        bulk_urls = bulk_urls or bool(profile.get("urls"))
        bulk_delete = bulk_delete or bool(profile.get("delete"))
    return {
        "title": title,
        "columns": columns,
        "rows": rows,
        "actions": public,
        "details": details,
        "bulk": {"tags": bulk_tags, "urls": bulk_urls, "delete": bulk_delete},
    }


_ACTIONS = (
    {"id": "search", "flag": "-search", "label": "Search", "needs": ["query"]},
    {"id": "download", "flag": "-download", "label": "Download", "needs": ["url"]},
    {"id": "add", "flag": "-add", "label": "Upload", "needs": ["path", "plugin"]},
)


def _quote(value: str) -> str:
    return '"' + str(value or "").replace('"', "") + '"'


def _plugin_instances(config: Dict[str, Any], name: str) -> List[str]:
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    block = plugin.get(name) if isinstance(plugin, dict) else {}
    if not isinstance(block, dict):
        return []
    names = []
    for key, value in block.items():
        if isinstance(value, dict):
            names.append(str(value.get("NAME") or key))
    return names


def _allowed_media_roots() -> List[Path]:
    roots: List[Path] = []
    try:
        from SYS.config import expand_path, get_local_storage_path, load_config, resolve_output_dir

        config = load_config()
        try:
            roots.append(Path(resolve_output_dir(config)).resolve())
        except Exception:
            pass
        try:
            local_root = get_local_storage_path(config)
            if local_root:
                roots.append(Path(local_root).resolve())
        except Exception:
            pass
        plugin_section = config.get("plugin") if isinstance(config, dict) else {}
        local_block = plugin_section.get("local") if isinstance(plugin_section, dict) else {}
        if isinstance(local_block, dict):
            for key, value in local_block.items():
                if isinstance(value, dict):
                    raw_path = value.get("path") or value.get("PATH")
                    if raw_path:
                        try:
                            roots.append(Path(expand_path(str(raw_path))).resolve())
                        except Exception:
                            pass
                elif str(key).lower() in {"path", "dir"} and isinstance(value, str):
                    try:
                        roots.append(Path(expand_path(value)).resolve())
                    except Exception:
                        pass
    except Exception:
        pass
    unique: List[Path] = []
    for root in roots:
        if root not in unique:
            unique.append(root)
    return unique


def resolve_view_file(raw_path: Any) -> Optional[Path]:
    text = str(raw_path or "").strip().strip('"')
    if not text:
        return None
    try:
        target = Path(text).expanduser().resolve()
    except Exception:
        return None
    if not target.is_file():
        return None
    for root in _allowed_media_roots():
        try:
            if target == root or root in target.parents:
                return target
        except Exception:
            continue
    return None


def _plugin_query_fields(name: str, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    try:
        from PluginCore.registry import plugin_query_field_map

        mapping = plugin_query_field_map(name, config) or {}
    except Exception:
        return []
    fields = []
    for key, choices in sorted(mapping.items(), key=lambda item: str(item[0]).lower()):
        if not isinstance(choices, (list, tuple)):
            choices = []
        fields.append({
            "key": str(key),
            "choices": [str(choice) for choice in choices if str(choice or "").strip()],
        })
    return fields


def catalog(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from PluginCore.registry import REGISTRY
    from SYS.config import load_config

    if config is None:
        config = load_config()
    plugins = []
    seen = set()
    for info in REGISTRY.iter_plugins():
        name = str(getattr(info, "canonical_name", "") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        cls = info.plugin_class
        plugins.append({
            "name": name,
            "label": str(getattr(cls, "PLUGIN_DESCRIPTION", "") or name),
            "cmdlets": sorted(getattr(info, "supported_cmdlets", []) or []),
            "instances": _plugin_instances(config, name),
            "query_fields": _plugin_query_fields(name, config),
            "supports_tags": bool(_plugin_profile(name).get("tags")),
        })
    plugins.sort(key=lambda item: item["name"])
    commands: List[Dict[str, Any]] = []
    try:
        from cmdnat.help import build_command_catalog

        commands = build_command_catalog()
    except Exception:
        commands = []
    return {"ok": True, "actions": list(_ACTIONS), "plugins": plugins, "commands": commands}


_SENSITIVE_CONFIG_KEYS = {
    "api",
    "api_key",
    "password",
    "token",
    "access_token",
    "secret_key",
}


def _config_case_get(mapping: Any, key: str, default: Any = None) -> Any:
    if not isinstance(mapping, dict):
        return default
    wanted = str(key or "").strip().lower()
    for existing, value in mapping.items():
        if str(existing or "").strip().lower() == wanted:
            return value
    return default


def _config_case_set(mapping: Dict[str, Any], key: str, value: Any) -> None:
    wanted = str(key or "").strip().lower()
    for existing in list(mapping.keys()):
        if str(existing or "").strip().lower() == wanted:
            mapping[existing] = value
            return
    mapping[key] = value


def _schema_field_is_secret(field: Dict[str, Any]) -> bool:
    key = str(field.get("key") or "").strip().lower()
    kind = str(field.get("type") or "").strip().lower()
    return bool(field.get("secret")) or kind == "secret" or key in _SENSITIVE_CONFIG_KEYS


def _plugin_config_names(info: Any) -> List[str]:
    cls = info.plugin_class
    names = [str(info.canonical_name or "").strip()]
    names.append(str(getattr(cls, "PLUGIN_NAME", "") or "").strip())
    names.extend(str(alias or "").strip() for alias in (getattr(cls, "PLUGIN_ALIASES", ()) or ()))
    names.extend(str(alias or "").strip() for alias in (getattr(info, "alias_names", ()) or ()))
    seen = set()
    result = []
    for name in names:
        low = name.lower()
        if not name or low in seen:
            continue
        seen.add(low)
        result.append(name)
    return result


def _plugin_config_block(plugin_section: Dict[str, Any], names: List[str]) -> Tuple[Optional[str], Dict[str, Any]]:
    folded = {str(key).lower(): key for key in plugin_section.keys()}
    for name in names:
        key = folded.get(name.lower())
        if key is not None and isinstance(plugin_section.get(key), dict):
            return key, dict(plugin_section[key])
    for name in names:
        key = folded.get(name.lower())
        if key is not None:
            return key, {}
    return None, {}


def _json_schema(schema: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fields: List[Dict[str, Any]] = []
    for field in schema or []:
        if not isinstance(field, dict):
            continue
        cleaned: Dict[str, Any] = {}
        for key in (
            "key", "label", "type", "default", "required", "secret",
            "choices", "placeholder", "help", "group",
        ):
            if key not in field or field.get(key) is None:
                continue
            value = field[key]
            if key == "choices":
                if isinstance(value, (list, tuple)):
                    cleaned[key] = [
                        str(item) for item in value
                        if isinstance(item, (str, int, float, bool))
                    ]
                elif isinstance(value, (str, int, float, bool)):
                    cleaned[key] = [str(value)]
                continue
            if key == "default" and not isinstance(value, (str, int, float, bool, list, dict)):
                continue
            if isinstance(value, (str, int, float, bool)):
                cleaned[key] = value
            elif key == "default" and isinstance(value, list):
                cleaned[key] = [str(item) for item in value]
        fields.append(cleaned)
    return fields


def _plugin_config_entry(info: Any, config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from SYS.plugin_config import get_plugin_schema
    from SYS.config import normalize_multi_instance_plugin_block

    name = str(info.canonical_name or "").strip()
    schema = _json_schema(get_plugin_schema(name))
    if not name or not schema:
        return None
    multi = bool(getattr(info, "is_multi_instance", False))
    plugin_section = config.get("plugin") if isinstance(config, dict) else {}
    if not isinstance(plugin_section, dict):
        plugin_section = {}
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    label = name
    helper = ""
    description = str(getattr(info.plugin_class, "PLUGIN_DESCRIPTION", "") or "")
    try:
        plugin_obj = info.plugin_class(config)
        label = str(getattr(plugin_obj, "label", label) or label)
        helper_fn = getattr(plugin_obj, "config_helper_text", None)
        if callable(helper_fn):
            helper = str(helper_fn() or "")
    except Exception:
        pass

    def values_from(source: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, bool]]:
        values: Dict[str, Any] = {}
        secret_set: Dict[str, bool] = {}
        for field in schema:
            key = str(field.get("key") or "")
            raw = _config_case_get(source, key, None)
            if raw is None:
                raw = field.get("default", "")
            if _schema_field_is_secret(field):
                secret_set[key] = bool(raw not in (None, ""))
                values[key] = ""
            else:
                values[key] = raw if raw is not None else ""
        return values, secret_set

    if multi:
        schema_keys = {str(field.get("key") or "").strip().lower() for field in schema}
        try:
            normalized = normalize_multi_instance_plugin_block(name, raw_block, schema_keys=schema_keys)
        except Exception:
            normalized = {}
        instances = []
        for instance_name in sorted(normalized, key=lambda value: str(value).lower()):
            source = normalized.get(instance_name)
            if not isinstance(source, dict):
                continue
            values, secret_set = values_from(source)
            instances.append({
                "name": str(instance_name),
                "values": values,
                "secret_set": secret_set,
            })
        return {
            "name": name,
            "label": label,
            "description": description,
            "helper": helper,
            "multi_instance": True,
            "schema": schema,
            "instances": instances,
            "config_key": str(block_key or ""),
        }
    values, secret_set = values_from(raw_block)
    return {
        "name": name,
        "label": label,
        "description": description,
        "helper": helper,
        "multi_instance": False,
        "schema": schema,
        "values": values,
        "secret_set": secret_set,
        "config_key": str(block_key or ""),
    }


def _api_config_entry(config: Dict[str, Any]) -> Dict[str, Any]:
    schema = _json_schema(list(API_CONFIG_SCHEMA))
    plugin_section = config.get("plugin") if isinstance(config, dict) else {}
    if not isinstance(plugin_section, dict):
        plugin_section = {}
    block_key = None
    raw_block: Dict[str, Any] = {}
    for key, value in plugin_section.items():
        if str(key).lower() == "api" and isinstance(value, dict):
            block_key = key
            raw_block = dict(value)
            break
    values: Dict[str, Any] = {}
    secret_set: Dict[str, bool] = {}
    for field in schema:
        key = str(field.get("key") or "")
        raw = _config_case_get(raw_block, key, None)
        if raw is None:
            raw = field.get("default", "")
        if _schema_field_is_secret(field):
            secret_set[key] = bool(raw not in (None, ""))
            values[key] = ""
        else:
            values[key] = raw if raw is not None else ""
    return {
        "name": "api",
        "label": "Medeia API",
        "description": "HTTP API service for Medeia-Macina.",
        "helper": "Changes apply live where possible; host/port changes need an API restart.",
        "multi_instance": False,
        "schema": schema,
        "values": values,
        "secret_set": secret_set,
        "config_key": str(block_key or ""),
    }


def _save_api_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config, save_config

    action = str(body.get("action") or "save").strip().lower()
    if action != "save":
        raise ValueError("The API plugin does not use instances.")
    schema_by_key = {str(field.get("key") or "").strip().lower(): field for field in API_CONFIG_SCHEMA}
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    block_key = None
    for key in plugin_section.keys():
        if str(key).lower() == "api":
            block_key = key
            break
    block = plugin_section.get(block_key) if block_key is not None else {}
    if not isinstance(block, dict):
        block = {}
    for raw_key, raw_value in values.items():
        field = schema_by_key.get(str(raw_key or "").strip().lower())
        if not field:
            continue
        key = str(field.get("key") or "")
        if _schema_field_is_secret(field):
            if raw_value is not None and str(raw_value) != "":
                _config_case_set(block, key, str(raw_value))
            continue
        kind = str(field.get("type") or "text").strip().lower()
        if kind == "bool":
            value: Any = raw_value if isinstance(raw_value, bool) else str(raw_value or "").strip().lower() in {"1", "true", "yes", "on"}
        elif kind == "int":
            try:
                value = int(raw_value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field.get('label') or key} must be a whole number.") from exc
        else:
            value = "" if raw_value is None else str(raw_value)
        _config_case_set(block, key, value)
    plugin_section[block_key or "api"] = block
    save_config(config)
    _refresh_handler_settings()
    return {"ok": True, "plugin": _api_config_entry(load_config())}


def plugin_source_info() -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.source import plugin_source_branch, plugin_source_url

    config = load_config()
    return {
        "ok": True,
        "source": plugin_source_url(config),
        "branch": plugin_source_branch(config),
    }


def _apply_plugin_source_fields(config: Dict[str, Any], body: Dict[str, Any]) -> bool:
    from SYS.config import save_config

    changed = False
    if "source" in body:
        config["plugin_source"] = str(body.get("source") or "").strip()
        changed = True
    if "branch" in body:
        branch = str(body.get("branch") or "").strip()
        config["plugin_source_branch"] = branch or "main"
        changed = True
    if changed:
        save_config(config)
    return changed


def save_plugin_source(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config

    config = load_config()
    _apply_plugin_source_fields(config, body)
    return plugin_source_info()


def available_plugin_catalog(body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.source import available_plugins

    body = body if isinstance(body, dict) else {}
    config = load_config()
    _apply_plugin_source_fields(config, body)
    config = load_config()
    rows = available_plugins(config)
    result = plugin_source_info()
    result["plugins"] = rows
    return result


def _plugin_install_update(**updates: Any) -> None:
    with _PLUGIN_INSTALL_LOCK:
        _PLUGIN_INSTALL_STATE.update(updates)


def plugin_install_status() -> Dict[str, Any]:
    import copy

    with _PLUGIN_INSTALL_LOCK:
        snapshot = copy.deepcopy(_PLUGIN_INSTALL_STATE)
    snapshot["ok"] = True
    return snapshot


def _plugin_install_worker(names: List[str], force: bool) -> None:
    import copy

    from SYS.config import load_config
    from PluginCore.source import available_plugins, install_from_catalog, sync_plugin_source

    results: List[Dict[str, Any]] = []
    all_ok = True
    try:
        config = load_config()
        root = sync_plugin_source(config)
        _plugin_install_update(phase="Plugin repository synced.")
        for index, name in enumerate(names):
            _plugin_install_update(current=name, phase=f"Installing {name}...", completed=index)

            def progress(message: str, _name: str = name) -> None:
                _plugin_install_update(current=_name, phase=str(message or f"Installing {_name}..."))

            try:
                rows = install_from_catalog(
                    [name],
                    config,
                    source_root=root,
                    force=force,
                    progress=progress,
                )
            except Exception as exc:
                rows = [
                    {
                        "name": name,
                        "ok": False,
                        "status": "fail",
                        "from": "",
                        "to": "",
                        "source": "",
                        "detail": str(exc),
                    }
                ]
            if not rows or not all(bool(row.get("ok")) for row in rows):
                all_ok = False
            results.extend(rows)
            try:
                from PluginCore.registry import refresh_discovered_plugins

                refresh_discovered_plugins()
            except Exception:
                pass
            _plugin_install_update(
                results=copy.deepcopy(results),
                completed=index + 1,
                phase=f"Finished {name}.",
            )
        try:
            available = available_plugins(config)
        except Exception:
            available = []
        try:
            plugins = plugin_config_catalog().get("plugins", [])
        except Exception:
            plugins = []
        _plugin_install_update(
            running=False,
            total=len(names),
            completed=len(names),
            current="",
            phase="Complete." if all_ok else "Finished with errors.",
            results=copy.deepcopy(results),
            available=copy.deepcopy(available),
            plugins=copy.deepcopy(plugins),
            install_ok=bool(all_ok),
            error="",
            finished=time.time(),
        )
    except Exception as exc:
        _plugin_install_update(
            running=False,
            current="",
            phase="Failed.",
            error=str(exc),
            results=copy.deepcopy(results),
            install_ok=False,
            finished=time.time(),
        )


def start_plugin_install(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config

    body = body if isinstance(body, dict) else {}
    raw_names = body.get("names")
    if isinstance(raw_names, str):
        raw_names = [raw_names]
    names: List[str] = []
    seen: set[str] = set()
    for item in raw_names if isinstance(raw_names, (list, tuple)) else []:
        name = str(item or "").strip()
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    if not names:
        raise ValueError("Choose at least one plugin to install.")
    if len(names) > 100:
        raise ValueError("Too many plugins requested at once.")
    config = load_config()
    _apply_plugin_source_fields(config, body)
    with _PLUGIN_INSTALL_LOCK:
        if _PLUGIN_INSTALL_STATE.get("running"):
            raise ValueError("Another plugin installation is already running.")
        _PLUGIN_INSTALL_STATE.clear()
        _PLUGIN_INSTALL_STATE.update({
            "running": True,
            "total": len(names),
            "completed": 0,
            "current": names[0],
            "phase": f"Starting installation for {names[0]}...",
            "results": [],
            "available": [],
            "plugins": [],
            "error": "",
            "install_ok": True,
            "started": time.time(),
            "finished": 0.0,
        })
        thread = threading.Thread(
            target=_plugin_install_worker,
            args=(list(names), bool(body.get("force"))),
            name="medeia-plugin-install",
            daemon=True,
        )
        thread.start()
    snapshot = plugin_install_status()
    snapshot["started_request"] = True
    return snapshot


def _test_api_plugin_config(values: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config

    config = load_config()
    entry = _api_config_entry(config)
    merged = dict(entry.get("values") or {})
    for raw_key, raw_value in values.items():
        key = str(raw_key or "").strip().lower()
        for existing in list(merged.keys()):
            if str(existing).strip().lower() == key:
                merged[existing] = raw_value
                break
        else:
            merged[key] = raw_value
    host = str(merged.get("host") or "").strip()
    port_raw = merged.get("port")
    try:
        port = int(port_raw)
    except (TypeError, ValueError):
        port = 0
    enabled = bool(merged.get("enabled"))
    errors = []
    if not host:
        errors.append("Host is required.")
    if port < 1 or port > 65535:
        errors.append("Port must be between 1 and 65535.")
    if not enabled:
        errors.append("API plugin is not enabled.")
    if errors:
        return {"ok": False, "plugin": "api", "status": "error", "detail": " ".join(errors)}
    return {
        "ok": True,
        "plugin": "api",
        "status": "ok",
        "detail": f"API settings look valid (http://{host}:{port}/status).",
    }


def test_plugin_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.registry import REGISTRY

    body = body if isinstance(body, dict) else {}
    plugin_name = str(body.get("plugin") or "").strip()
    if not plugin_name:
        raise ValueError("Plugin name is required.")
    instance = str(body.get("instance") or "").strip() or None
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    if plugin_name.lower() == "api":
        return _test_api_plugin_config(values)
    info = REGISTRY.get(plugin_name)
    if info is None:
        raise ValueError(f"Unknown plugin: {plugin_name}")
    try:
        plugin_obj = info.plugin_class(load_config())
        tester = getattr(plugin_obj, "test_connection", None)
        if callable(tester):
            try:
                result = tester(instance=instance, values=values)
            except TypeError:
                result = tester()
        else:
            result = plugin_obj.test_connection(instance=instance, values=values)
    except Exception as exc:
        result = {"ok": False, "detail": str(exc)}
    if isinstance(result, bool):
        result = {"ok": result}
    if not isinstance(result, dict):
        result = {"ok": False, "detail": str(result or "Connection test failed.")}
    normalized = dict(result)
    normalized["ok"] = bool(normalized.get("ok"))
    normalized.setdefault("plugin", str(info.canonical_name or plugin_name))
    normalized.setdefault("status", "ok" if normalized["ok"] else "error")
    normalized.setdefault("detail", "Connection successful." if normalized["ok"] else "Connection failed.")
    if instance:
        normalized.setdefault("instance", instance)
    return normalized


def plugin_config_catalog() -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.registry import REGISTRY

    config = load_config()
    entries = []
    for info in REGISTRY.iter_plugins():
        try:
            entry = _plugin_config_entry(info, config)
        except Exception:
            entry = None
        if entry:
            entries.append(entry)
    entries.append(_api_config_entry(config))
    entries.sort(key=lambda item: str(item.get("name") or "").lower())
    return {"ok": True, "plugins": entries}


def save_plugin_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import (
        load_config,
        normalize_multi_instance_plugin_block,
        save_config,
    )
    from SYS.plugin_config import get_plugin_schema
    from PluginCore.registry import REGISTRY

    action = str(body.get("action") or "save").strip().lower()
    if action not in {"save", "delete_instance"}:
        raise ValueError("Unknown plugin config action.")
    plugin_name = str(body.get("plugin") or "").strip()
    if not plugin_name:
        raise ValueError("Plugin name is required.")
    if plugin_name.lower() == "api":
        return _save_api_config(body)
    info = REGISTRY.get(plugin_name)
    if info is None:
        raise ValueError(f"Unknown plugin: {plugin_name}")
    schema = _json_schema(get_plugin_schema(info.canonical_name))
    if not schema:
        raise ValueError(f"Plugin '{info.canonical_name}' has no configurable settings.")
    schema_by_key = {str(field.get("key") or "").strip().lower(): field for field in schema}
    schema_keys = set(schema_by_key)
    multi = bool(getattr(info, "is_multi_instance", False))
    instance_name = str(body.get("instance") or "").strip()

    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    block_key = block_key or str(info.canonical_name).lower()
    if not isinstance(raw_block, dict):
        raw_block = {}

    if action == "delete_instance":
        if not multi:
            raise ValueError("This plugin does not use instances.")
        if not instance_name:
            raise ValueError("Instance name is required.")
        normalized = normalize_multi_instance_plugin_block(
            info.canonical_name, raw_block, schema_keys=schema_keys
        )
        existing_key = next(
            (key for key in normalized if str(key).lower() == instance_name.lower()),
            None,
        )
        if existing_key is None:
            raise ValueError(f"Instance '{instance_name}' was not found.")
        normalized.pop(existing_key, None)
        if normalized:
            plugin_section[block_key] = normalized
        else:
            plugin_section.pop(block_key, None)
        save_config(config)
        try:
            if str(info.canonical_name or "").lower() == "api":
                _refresh_handler_settings()
        except Exception:
            pass
        return {"ok": True, "plugin": _plugin_config_entry(info, load_config())}

    values = body.get("values") if isinstance(body.get("values"), dict) else {}

    def apply_values(target: Dict[str, Any]) -> None:
        for raw_key, raw_value in values.items():
            field = schema_by_key.get(str(raw_key or "").strip().lower())
            if not field:
                continue
            key = str(field.get("key") or "")
            if _schema_field_is_secret(field):
                if raw_value is None or str(raw_value) == "":
                    continue
                _config_case_set(target, key, str(raw_value))
                continue
            kind = str(field.get("type") or "text").strip().lower()
            if kind == "boolean":
                if isinstance(raw_value, bool):
                    value: Any = raw_value
                else:
                    value = str(raw_value or "").strip().lower() in {"1", "true", "yes", "on"}
            elif kind in {"integer", "int"}:
                if raw_value in (None, ""):
                    value = field.get("default", "") or ""
                else:
                    try:
                        value = int(raw_value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{field.get('label') or key} must be a whole number.") from exc
            elif kind == "float":
                if raw_value in (None, ""):
                    value = ""
                else:
                    try:
                        value = float(raw_value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{field.get('label') or key} must be a number.") from exc
            else:
                value = "" if raw_value is None else str(raw_value)
            if field.get("required") and (value is None or str(value).strip() == ""):
                raise ValueError(f"{field.get('label') or key} is required.")
            _config_case_set(target, key, value)

    if multi:
        if not instance_name:
            raise ValueError("Instance name is required.")
        normalized = normalize_multi_instance_plugin_block(
            info.canonical_name, raw_block, schema_keys=schema_keys
        )
        existing_key = next(
            (key for key in normalized if str(key).lower() == instance_name.lower()),
            None,
        )
        target_name = existing_key or instance_name
        target = dict(normalized.get(target_name) or {})
        apply_values(target)
        if _config_case_get(target, "NAME") in (None, ""):
            _config_case_set(target, "NAME", target_name)
        normalized[target_name] = target
        plugin_section[block_key] = normalized
    else:
        target = dict(raw_block)
        apply_values(target)
        plugin_section[block_key] = target

    save_config(config)
    try:
        if str(info.canonical_name or "").lower() == "api":
            _refresh_handler_settings()
    except Exception:
        pass
    return {"ok": True, "plugin": _plugin_config_entry(info, load_config())}


def update_api_token(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config, save_config

    raw_token = str(body.get("token") or "").strip()
    if "\n" in raw_token or "\r" in raw_token:
        raise ValueError("Token must be a single line.")
    if len(raw_token) > 512:
        raise ValueError("Token is too long.")
    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    api_block = plugin_section.get("api")
    if not isinstance(api_block, dict):
        api_block = {}
    _config_case_set(api_block, "token", raw_token)
    plugin_section["api"] = api_block
    save_config(config)
    _refresh_handler_settings()
    return {"ok": True, "token": raw_token, "auth": bool(raw_token)}


def build_command(body: Dict[str, Any]) -> str:
    action = str(body.get("action") or "").strip().lower()
    plugin = str(body.get("plugin") or "").strip()
    instance = str(body.get("instance") or "").strip()
    query = str(body.get("query") or "").strip()
    url = str(body.get("url") or "").strip()
    known = {item["id"] for item in _ACTIONS}
    if action not in known:
        raise ValueError("Choose search, download, or add.")
    if action == "search" and not query:
        raise ValueError("Search needs a query.")
    if action in {"download", "add"} and not url.lower().startswith(("http://", "https://")):
        raise ValueError("Download and add need an http(s) URL.")
    if action == "search":
        command = "file -search " + _quote(query)
    elif action == "download":
        command = "file -download -url " + _quote(url)
    else:
        command = "file -download -url " + _quote(url) + " | file -add"
    if plugin and action != "add":
        command += " -plugin " + plugin
    elif action == "add":
        command += " -plugin " + (plugin or "hydrusnetwork")
    if instance:
        command += " -instance " + _quote(instance)
    return command


def _preview_pipe_labels(tokens: List[str]) -> List[str]:
    from SYS.pipeline_executor import PipelineExecutor

    groups: List[List[str]] = []
    current: List[str] = []
    for token in tokens or []:
        if str(token) == "|":
            if current:
                groups.append(current)
                current = []
            continue
        current.append(str(token))
    if current:
        groups.append(current)
    labels: List[str] = []
    for group in groups:
        if not group:
            continue
        name = group[0].replace("_", "-").lstrip(".").lower()
        if name == "@" or name.startswith("@"):
            continue
        try:
            label = PipelineExecutor._stage_progress_label(group) or name
        except Exception:
            label = name
        labels.append(str(label))
    return labels


def _get_pipeline_executor() -> Any:
    global _PIPELINE_EXECUTOR
    if _PIPELINE_EXECUTOR is not None:
        return _PIPELINE_EXECUTOR
    with _PIPELINE_LOCK:
        if _PIPELINE_EXECUTOR is None:
            ensure_core_path()
            from SYS.pipeline_executor import PipelineExecutor

            _PIPELINE_EXECUTOR = PipelineExecutor()
    return _PIPELINE_EXECUTOR


def warm_runtime() -> None:
    """Load the pipeline and cmdlet modules ahead of the first request."""
    try:
        _get_pipeline_executor()
    except Exception:
        pass
    try:
        import cmdlet

        cmdlet.ensure_cmdlet_modules_loaded()
    except Exception:
        pass
    try:
        from PluginCore.registry import REGISTRY

        REGISTRY.discover()
    except Exception:
        pass


def _is_search_command(tokens: List[str]) -> bool:
    if not tokens:
        return False
    head = str(tokens[0]).replace("_", "-").strip().lower()
    if head == "search-file":
        return True
    if head == "file":
        flags = {str(token).strip().lower() for token in tokens[1:]}
        return "-search" in flags or "--search" in flags
    return False


def _execute_tokens_payload(
    tokens: List[str],
    command_text: str,
    *,
    use_current_state: bool = False,
) -> Dict[str, Any]:
    from SYS.pipeline_state import (
        get_display_table,
        get_last_execution_result,
        get_last_result_table,
    )

    def _execute_once() -> Dict[str, Any]:
        before_table = get_last_result_table()
        before_display = get_display_table()
        executor = _get_pipeline_executor()
        try:
            code = int(executor.execute_tokens(list(tokens)) or 0)
        except SystemExit as exc:
            code = int(exc.code or 0) if isinstance(exc.code, int) else 1
        result = get_last_execution_result()
        changed = (
            get_last_result_table() is not before_table
            or get_display_table() is not before_display
        )
        if code == 0 and not changed:
            payload = {
                "ok": True,
                "code": 0,
                "command": command_text,
                "error": "",
                "title": "",
                "columns": [],
                "rows": [],
                "actions": [],
                "details": {"capabilities": {"tags": False, "select": "command"}},
                "empty": True,
                "message": "No results found." if _is_search_command(tokens) else "",
            }
        else:
            payload = {
                "ok": code == 0,
                "code": code,
                "command": command_text,
                "error": str(result.get("error") or ""),
                **_table_payload(),
            }
        if not payload["ok"] and not payload["error"]:
            payload["error"] = f"Command failed ({code})"
        return payload

    if use_current_state:
        return _execute_once()
    with _JOB_RUN_LOCK:
        with _pipeline_context():
            return _execute_once()


def _adopt_job_pipeline_state(job_state: Any) -> None:
    """Copy completed background job state into the shared interactive pipeline state."""
    global _SHARED_PIPELINE_STATE
    from SYS import pipeline_state as pipeline_state_mod

    with _PIPELINE_STATE_LOCK:
        if _SHARED_PIPELINE_STATE is None:
            _SHARED_PIPELINE_STATE = pipeline_state_mod.PipelineState()
        shared = _SHARED_PIPELINE_STATE
    attrs = (
        "last_result_table",
        "last_result_items",
        "last_result_subject",
        "display_table",
        "display_items",
        "display_subject",
        "last_selection",
        "current_stage_table",
        "last_execution_result",
        "result_table_history",
        "result_table_forward",
        "pipeline_values",
        "last_search_query",
    )
    with _JOB_RUN_LOCK:
        for attr in attrs:
            try:
                setattr(shared, attr, getattr(job_state, attr))
            except Exception:
                pass


def _jobs_list_payload() -> Dict[str, Any]:
    with _JOBS_LOCK:
        ordered = sorted(
            _JOBS.values(),
            key=lambda item: (float(item.get("updated") or 0), float(item.get("created") or 0)),
            reverse=True,
        )[:50]
        jobs = []
        for job in ordered:
            jobs.append({
                "job_id": str(job.get("id") or ""),
                "number": job.get("number"),
                "status": str(job.get("status") or ""),
                "command": str(job.get("command") or ""),
                "error": str(job.get("error") or ""),
                "percent": int(job.get("percent") or 0),
                "status_text": str(job.get("status_text") or ""),
                "stages": [dict(stage) for stage in job.get("stages", []) if isinstance(stage, dict)],
                "transfers": [
                    dict(item) for item in (job.get("transfers") or {}).values() if isinstance(item, dict)
                ],
                "created": job.get("created"),
                "updated": job.get("updated"),
                "started": job.get("started"),
                "finished": job.get("finished"),
            })
    return {"ok": True, "jobs": jobs}


def _job_snapshot(job_id: str, *, since: int = 0) -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return None
        stages = [dict(stage) for stage in job.get("stages", []) if isinstance(stage, dict)]
        transfers = [
            dict(item)
            for item in (job.get("transfers") or {}).values()
            if isinstance(item, dict)
        ]
        events = [
            dict(item)
            for item in job.get("events", [])
            if isinstance(item, dict) and int(item.get("seq") or 0) > since
        ]
        log_text = str(job.get("logs") or "")
        stream = job.get("log_stream")
        if stream is not None:
            try:
                live = _clean_job_logs(stream.text())
                if live:
                    log_text = live
            except Exception:
                pass
        return {
            "ok": True,
            "job_id": job["id"],
            "number": job.get("number"),
            "status": job["status"],
            "command": job.get("command") or "",
            "error": job.get("error") or "",
            "percent": int(job.get("percent") or 0),
            "status_text": job.get("status_text") or "",
            "stages": stages,
            "transfers": transfers,
            "events": events,
            "event_seq": int(job.get("event_seq") or 0),
            "created": job.get("created"),
            "updated": job.get("updated"),
            "result": job.get("result"),
            "logs": log_text,
        }


def _update_job_from_event(job: Dict[str, Any], payload: Dict[str, Any]) -> None:
    if not isinstance(payload, dict):
        return
    event = str(payload.get("event") or "")
    stages = job.setdefault("stages", [])
    label = str(payload.get("pipe_label") or "")
    index: Optional[int] = None
    raw_index = payload.get("pipe_index")
    if raw_index is not None:
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            index = None
    if index is None and len(stages) == 1 and event in {
        "pipe-begin", "pipe-percent", "pipe-emit", "pipe-finish", "status"
    }:
        index = 0
    if index is not None:
        while len(stages) <= index:
            stages.append({
                "index": len(stages),
                "label": label or f"Stage {len(stages) + 1}",
                "status": "",
                "percent": 0,
                "done": 0,
                "total": 0,
                "state": "queued",
            })
        stage = stages[index]
        if label:
            stage["label"] = label
        if event == "pipe-begin":
            stage["state"] = "running"
            stage["percent"] = 0
            stage["done"] = 0
            stage["total"] = int(payload.get("total_items") or 1)
            job["status_text"] = stage["label"]
        elif event == "pipe-percent":
            pct = max(0, min(100, int(payload.get("percent") or 0)))
            stage["percent"] = pct
            stage["state"] = "done" if pct >= 100 else "running"
        elif event == "status":
            text = str(payload.get("text") or "").strip()
            stage["status"] = text
            stage["state"] = "running"
            if text:
                job["status_text"] = text
        elif event == "pipe-emit":
            done = int(payload.get("completed") or (int(stage.get("done") or 0) + 1))
            total = int(payload.get("total") or stage.get("total") or 1)
            stage["done"] = done
            stage["total"] = total
            stage["percent"] = max(0, min(100, int(round(done * 100 / max(1, total)))))
        elif event == "pipe-finish":
            stage["state"] = "done"
            stage["percent"] = 100
            stage["status"] = ""
    if event in {"transfer-begin", "transfer", "transfer-finish"}:
        key = str(payload.get("label") or "transfer")
        transfers = job.setdefault("transfers", {})
        if event == "transfer-begin":
            transfers[key] = {
                "label": key,
                "completed": 0,
                "total": int(payload.get("total") or 0),
                "percent": 0,
                "state": "running",
            }
        else:
            item = transfers.setdefault(key, {
                "label": key,
                "completed": 0,
                "total": 0,
                "percent": 0,
                "state": "running",
            })
            if payload.get("completed") is not None:
                item["completed"] = int(payload.get("completed") or 0)
            if payload.get("total"):
                item["total"] = int(payload.get("total") or 0)
            if item.get("total"):
                item["percent"] = max(0, min(100, int(round(item["completed"] * 100 / item["total"]))))
            elif payload.get("percent") is not None:
                item["percent"] = max(0, min(100, int(payload.get("percent") or 0)))
            if event == "transfer-finish":
                item["state"] = "done"
                item["percent"] = 100
    if stages:
        job["percent"] = int(round(sum(float(stage.get("percent") or 0) for stage in stages) / len(stages)))
    elif payload.get("percent") is not None:
        job["percent"] = max(0, min(100, int(payload.get("percent") or 0)))
    job["updated"] = time.time()


def _run_job(
    job_id: str,
    tokens: List[str],
    command_text: str,
    seed_items: Optional[List[Any]],
    seed_table: Optional[Any] = None,
) -> None:
    from SYS import pipeline_state as pipeline_state_mod

    job_state = pipeline_state_mod.PipelineState()
    state_token = pipeline_state_mod._CTX_STATE.set(job_state)
    try:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if not job:
                return
            job["status"] = "running"
            job["started"] = time.time()
            job["updated"] = job["started"]
            if str(job.get("status_text") or "") in {"", "Queued"}:
                job["status_text"] = "Starting…"
        from SYS import pipeline as pipeline_ctx
        from SYS import logger as sys_logger

        log_stream = _JobLogStream(mirror=sys.stdout)
        previous_log_stream = sys_logger.get_thread_stream()
        sys_logger.set_thread_stream(log_stream)
        with _JOBS_LOCK:
            target = _JOBS.get(job_id)
            if target is not None:
                target["log_stream"] = log_stream
                job_number = target.get("number")
            else:
                job_number = None
        if job_number is not None:
            try:
                log_stream.write(f"[job #{job_number}] started: {command_text}\n")
                log_stream.flush()
            except Exception:
                pass

        def on_event(payload: Dict[str, Any]) -> None:
            with _JOBS_LOCK:
                target = _JOBS.get(job_id)
                if target is not None:
                    event = dict(payload) if isinstance(payload, dict) else {"event": "event"}
                    seq = int(target.get("event_seq") or 0) + 1
                    target["event_seq"] = seq
                    event["seq"] = seq
                    _update_job_from_event(target, event)
                    events = target.setdefault("events", [])
                    events.append(event)
                    if len(events) > 200:
                        del events[:-200]
                    target["result"] = None

        with pipeline_state_mod.use_pipeline_state(job_state):
            try:
                if hasattr(pipeline_ctx, "set_progress_event_callback"):
                    pipeline_ctx.set_progress_event_callback(on_event)
                if seed_table is not None:
                    try:
                        pipeline_state_mod.set_last_result_table(seed_table, list(seed_items or []))
                        pipeline_state_mod.set_current_stage_table(seed_table)
                    except Exception:
                        pass
                elif seed_items is not None:
                    try:
                        pipeline_state_mod.set_last_result_items_only(list(seed_items))
                    except Exception:
                        pass
                payload = _execute_tokens_payload(tokens, command_text, use_current_state=True)
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["logs"] = _clean_job_logs(log_stream.text())
                        target.pop("log_stream", None)
                        target["result"] = payload
                        ok = bool(payload.get("ok"))
                        target["status"] = "completed" if ok else "failed"
                        error_text = "" if ok else str(payload.get("error") or "Command failed")
                        if not ok:
                            tail_line = _tail_log_line(target.get("logs") or "")
                            if tail_line and tail_line.lower() not in error_text.lower():
                                error_text = f"{error_text}: {tail_line}"
                        if job_number is not None:
                            try:
                                state_word = "completed" if ok else "failed"
                                log_stream.write(f"[job #{job_number}] {state_word}\n")
                                log_stream.flush()
                            except Exception:
                                pass
                        target["error"] = error_text
                        target["status_text"] = "Completed" if ok else (target["error"] or "Failed")
                        stages = target.get("stages", [])
                        if ok:
                            target["percent"] = 100
                            for stage in stages:
                                stage["state"] = "done"
                                stage["percent"] = 100
                                stage["status"] = ""
                        else:
                            target["percent"] = min(99, int(target.get("percent") or 0))
                            for stage in stages:
                                if stage.get("state") != "done":
                                    stage["state"] = "failed"
                            if stages and stages[-1].get("state") == "done":
                                stages[-1]["state"] = "failed"
                        target["finished"] = time.time()
                        target["updated"] = target["finished"]
            except Exception as exc:
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["logs"] = _clean_job_logs(log_stream.text())
                        target.pop("log_stream", None)
                        target["status"] = "failed"
                        target["error"] = str(exc)
                        target["status_text"] = str(exc)
                        if job_number is not None:
                            try:
                                log_stream.write(f"[job #{job_number}] failed: {exc}\n")
                                log_stream.flush()
                            except Exception:
                                pass
                        target["finished"] = time.time()
                        target["updated"] = target["finished"]
            finally:
                try:
                    if hasattr(pipeline_ctx, "set_progress_event_callback"):
                        pipeline_ctx.set_progress_event_callback(None)
                except Exception:
                    pass
                try:
                    with _JOBS_LOCK:
                        target = _JOBS.get(job_id)
                        if target is not None:
                            if not target.get("logs"):
                                target["logs"] = _clean_job_logs(log_stream.text())
                            target.pop("log_stream", None)
                except Exception:
                    pass
                try:
                    sys_logger.set_thread_stream(previous_log_stream)
                except Exception:
                    pass
    finally:
        try:
            pipeline_state_mod._CTX_STATE.reset(state_token)
        except Exception:
            pass
        with _JOBS_LOCK:
            is_latest = job_id == _LATEST_JOB_ID
        if is_latest:
            _adopt_job_pipeline_state(job_state)


def _start_job(
    command_text: str,
    tokens: List[str],
    *,
    seed_items: Optional[List[Any]] = None,
    seed_table: Optional[Any] = None,
) -> Dict[str, Any]:
    global _LATEST_JOB_ID, _JOB_NUMBER_COUNTER
    labels = _preview_pipe_labels(tokens)
    now = time.time()
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "number": 0,
        "status": "queued",
        "command": command_text,
        "error": "",
        "percent": 0,
        "status_text": "Queued",
        "created": now,
        "updated": now,
        "started": None,
        "finished": None,
        "stages": [
            {
                "index": index,
                "label": label,
                "status": "",
                "percent": 0,
                "done": 0,
                "total": 0,
                "state": "queued",
            }
            for index, label in enumerate(labels)
        ],
        "transfers": {},
        "events": [],
        "event_seq": 0,
        "result": None,
        "logs": "",
    }
    with _JOBS_LOCK:
        done_jobs = [key for key, value in _JOBS.items() if value.get("status") in {"completed", "failed"}]
        if len(done_jobs) > 20:
            for key in sorted(done_jobs, key=lambda k: _JOBS[k].get("updated") or 0)[: len(done_jobs) - 20]:
                _JOBS.pop(key, None)
        _JOB_NUMBER_COUNTER += 1
        job["number"] = _JOB_NUMBER_COUNTER
        _JOBS[job_id] = job
        _LATEST_JOB_ID = job_id
    thread = threading.Thread(
        target=_run_job,
        args=(
            job_id,
            list(tokens),
            command_text,
            list(seed_items) if seed_items is not None else None,
            seed_table,
        ),
        daemon=True,
        name=f"medeia-job-{job_id}",
    )
    thread.start()
    snapshot = _job_snapshot(job_id) or {"ok": True, "job_id": job_id}
    return snapshot


def _allowed_command_heads() -> set[str]:
    import cmdlet

    try:
        cmdlet.ensure_cmdlet_modules_loaded()
    except Exception:
        pass
    return {str(name).replace("_", "-").lower() for name in cmdlet.REGISTRY.keys()}


def _validate_tokens_head(tokens: List[str]) -> None:
    head = str(tokens[0]) if tokens else ""
    if not head:
        raise ValueError("Empty command.")
    normalized = head.replace("_", "-").lower()
    bare = normalized.lstrip(".")
    if not head.startswith("@") and normalized not in _allowed_command_heads() and bare not in _allowed_command_heads():
        raise ValueError(f"Unknown Medeia command: {head}")


def run_pipeline(command: str = "", *, tokens: Optional[List[str]] = None) -> Dict[str, Any]:
    from SYS.cli_syntax import tokenize_command

    if tokens is not None:
        token_list = [str(token) for token in tokens if token is not None and str(token) != ""]
        _validate_tokens_head(token_list)
        text = str(command or "").strip() or " ".join(token_list)
        return _start_job(text, token_list)
    text = str(command or "").strip()
    head = text.split()[0] if text else ""
    _validate_tokens_head([head] if head else [])
    return _start_job(text, tokenize_command(text))


def _show_item(item: Any, index: int) -> Dict[str, Any]:
    from SYS.result_table import extract_item_metadata

    payload = item if isinstance(item, dict) else {}
    to_dict = getattr(item, "to_dict", None)
    if not payload and callable(to_dict):
        try:
            maybe = to_dict()
            if isinstance(maybe, dict):
                payload = maybe
        except Exception:
            payload = {}
    enriched = dict(payload)
    nested = enriched.get("full_metadata") or enriched.get("metadata")
    if isinstance(nested, dict):
        for key, value in nested.items():
            enriched.setdefault(key, value)
    file_hash = str(enriched.get("hash") or enriched.get("hash_hex") or "").strip()
    instance = str(enriched.get("instance") or enriched.get("store") or "").strip()
    if file_hash and instance:
        try:
            from SYS.config import load_config
            from cmdlet import _shared as sh

            backend, _registry, _exc = sh.get_preferred_store_backend(load_config(), instance, suppress_debug=True)
            if backend is not None:
                metadata = backend.get_metadata(file_hash) or {}
                if isinstance(metadata, dict):
                    for key in ("path", "url", "title", "name", "ext", "mime", "file_id", "width", "height", "duration_ms"):
                        value = metadata.get(key)
                        if value in (None, "", []):
                            continue
                        enriched[key] = value
                    if metadata.get("size_bytes") or metadata.get("size"):
                        enriched["size_bytes"] = metadata.get("size_bytes") or metadata.get("size")
                get_tag = getattr(backend, "get_tag", None)
                if callable(get_tag):
                    backend_tags, _source = get_tag(file_hash, config=load_config())
                    tags = [str(tag) for tag in (backend_tags or []) if str(tag or "").strip()]
                    if tags:
                        enriched["tag"] = tags
                enriched["plugin"] = str(getattr(backend, "STORE_TYPE", "") or enriched.get("plugin") or "")
                enriched["instance"] = instance
        except Exception:
            pass
    details = _details_from_metadata(extract_item_metadata(enriched), f"#{index} Item Details")
    return {
        "ok": True,
        "code": 0,
        "command": f"@{index}",
        "error": "",
        "title": details.get("title") or "Item Details",
        "columns": [],
        "rows": [],
        "actions": [],
        "details": details,
    }


def _selected_row_contexts(indices: List[Any]) -> List[Dict[str, Any]]:
    from SYS.pipeline_state import get_last_result_items, get_last_result_table

    contexts: List[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    with _pipeline_context():
        table = get_last_result_table()
        rows = list(getattr(table, "rows", []) or []) if table is not None else []
        items = list(get_last_result_items() or [])
        for raw_index in indices:
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if index < 1 or index > len(rows):
                raise ValueError(f"Row {index} is not available.")
            row = rows[index - 1]
            item = getattr(row, "payload", None)
            if item is None and index - 1 < len(items):
                item = items[index - 1]
            data: Dict[str, Any] = {}
            to_dict = getattr(item, "to_dict", None)
            if callable(to_dict):
                try:
                    maybe = to_dict()
                    if isinstance(maybe, dict):
                        data = maybe
                except Exception:
                    data = {}
            elif isinstance(item, dict):
                data = dict(item)
            full = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
            meta = dict(full)
            meta.update({key: value for key, value in data.items() if value not in (None, "")})
            file_hash = str(meta.get("hash") or meta.get("hash_hex") or "").strip()
            instance = str(meta.get("store") or meta.get("instance") or meta.get("Instance") or "").strip()
            plugin = str(meta.get("provider") or meta.get("plugin") or meta.get("Plugin") or "").strip()
            if not file_hash or not instance:
                raise ValueError(f"Row {index} cannot be edited in bulk.")
            key = (file_hash, instance)
            if key in seen:
                continue
            seen.add(key)
            contexts.append({
                "index": index,
                "hash": file_hash,
                "instance": instance,
                "plugin": plugin,
                "item": item,
                "data": data,
                "meta": meta,
                "title": str(data.get("title") or meta.get("title") or meta.get("name") or "").strip(),
            })
    return contexts


def _selected_row_identities(indices: List[Any]) -> List[tuple[str, str, str]]:
    return [
        (str(ctx["hash"]), str(ctx["instance"]), str(ctx["plugin"]))
        for ctx in _selected_row_contexts(indices)
    ]


def _backend_existing_tags(backend: Any, file_hash: str, config: Any) -> List[str]:
    getter = getattr(backend, "get_tag", None)
    if not callable(getter):
        return []
    try:
        try:
            raw_tags = getter(file_hash, config=config)
        except TypeError:
            raw_tags = getter(file_hash)
    except Exception:
        return []
    if isinstance(raw_tags, tuple) and raw_tags:
        raw_tags = raw_tags[0]
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    if not isinstance(raw_tags, (list, tuple, set)):
        return []
    return [str(tag).strip() for tag in raw_tags if str(tag or "").strip()]


def _evaluate_advanced_templates(
    action: str,
    indices: List[Any],
    templates: List[str],
) -> List[Dict[str, Any]]:
    from SYS.config import load_config
    from cmdlet import _shared as sh
    from cmdlet._tag_utils import render_tag_value_templates

    contexts = _selected_row_contexts(indices)
    if not contexts:
        raise ValueError("Select at least one row.")
    config = load_config()
    backends: Dict[str, Any] = {}
    results: List[Dict[str, Any]] = []
    for ctx in contexts:
        instance = str(ctx["instance"])
        if instance not in backends:
            backend, _registry, _exc = sh.get_preferred_store_backend(config, instance, suppress_debug=True)
            backends[instance] = backend
        backend = backends[instance]
        if backend is None:
            results.append({
                "index": ctx["index"],
                "hash": ctx["hash"],
                "instance": instance,
                "title": ctx["title"],
                "before": [],
                "after": [],
                "added": [],
                "removed": [],
                "resolved": [],
                "unresolved": [f"{instance}: not configured"],
            })
            continue
        existing = _backend_existing_tags(backend, str(ctx["hash"]), config)
        item_for_render = ctx.get("item")
        if item_for_render is None:
            item_for_render = ctx.get("data") or {}
        resolved, unresolved = render_tag_value_templates(
            templates,
            existing_tags=existing,
            result=item_for_render,
            row_index=int(ctx["index"]),
        )
        if action == "add":
            invalid_title = [
                tag for tag in resolved
                if tag.lower().startswith("title:") and not tag.split(":", 1)[1].strip()
            ]
            if invalid_title:
                resolved = [tag for tag in resolved if tag not in invalid_title]
                unresolved = list(unresolved) + ["Title cannot be empty."]
        else:
            title_tags = [tag for tag in resolved if tag.lower().startswith("title:")]
            resolved = [tag for tag in resolved if not tag.lower().startswith("title:")]
            if title_tags:
                unresolved = list(unresolved) + ["Title tags cannot be deleted; rename with a non-empty title: tag."]
        if action == "add":
            after = list(existing)
            overwrite_namespaces = {
                tag.split(":", 1)[0].strip().lower()
                for tag in resolved
                if ":" in tag and tag.split(":", 1)[0].strip()
            }
            if overwrite_namespaces:
                after = [
                    tag for tag in after
                    if not (
                        ":" in tag
                        and tag.split(":", 1)[0].strip().lower() in overwrite_namespaces
                    )
                ]
            existing_lower = {tag.lower() for tag in after}
            for tag in resolved:
                if tag.lower() not in existing_lower:
                    after.append(tag)
                    existing_lower.add(tag.lower())
        else:
            resolved_lower = {tag.lower() for tag in resolved}
            after = [tag for tag in existing if tag.lower() not in resolved_lower]
        before = list(existing)
        before_lower = {tag.lower() for tag in before}
        after_lower = {tag.lower() for tag in after}
        results.append({
            "index": ctx["index"],
            "hash": ctx["hash"],
            "instance": instance,
            "title": ctx["title"],
            "before": before,
            "after": after,
            "added": [tag for tag in after if tag.lower() not in before_lower],
            "removed": [tag for tag in before if tag.lower() not in after_lower],
            "resolved": resolved,
            "unresolved": list(unresolved),
        })
    return results


def preview_advanced_tags(body: Dict[str, Any]) -> Dict[str, Any]:
    action = str(body.get("action") or "add").strip().lower()
    if action not in {"add", "delete"}:
        raise ValueError("Advanced tag action must be add or delete.")
    templates = _parse_tag_templates(body.get("templates"))
    if not templates:
        raise ValueError("Enter at least one tag template.")
    indices = body.get("indices") if isinstance(body.get("indices"), list) else []
    if not indices:
        raise ValueError("Select at least one row.")
    items = _evaluate_advanced_templates(action, indices, templates)
    return {
        "ok": True,
        "action": action,
        "templates": templates,
        "items": items,
    }


def apply_advanced_tags(body: Dict[str, Any]) -> Dict[str, Any]:
    action = str(body.get("action") or "add").strip().lower()
    if action not in {"add", "delete"}:
        raise ValueError("Advanced tag action must be add or delete.")
    templates = _parse_tag_templates(body.get("templates"))
    if not templates:
        raise ValueError("Enter at least one tag template.")
    indices = body.get("indices") if isinstance(body.get("indices"), list) else []
    if not indices:
        raise ValueError("Select at least one row.")
    contexts = _selected_row_contexts(indices)
    if not contexts:
        raise ValueError("Select at least one row.")
    from SYS.config import load_config
    from cmdlet import _shared as sh

    config = load_config()
    backends: Dict[str, Any] = {}
    updated = 0
    skipped: List[str] = []
    failures: List[str] = []
    evaluated = _evaluate_advanced_templates(action, indices, templates)
    by_key = {(ctx["instance"], ctx["hash"]): ctx for ctx in contexts}
    try:
        from SYS.logger import log as _log

        _log(f"Bulk advanced tag {action}: rows={indices} templates={templates}")
    except Exception:
        pass
    for item in evaluated:
        file_hash = str(item.get("hash") or "")
        instance = str(item.get("instance") or "")
        resolved = list(item.get("resolved") or [])
        if not resolved:
            skipped.append(f"{instance}:{file_hash[:8]}")
            continue
        ctx = by_key.get((instance, file_hash))
        plugin_name = str((ctx or {}).get("plugin") or "")
        if plugin_name and not _plugin_profile(plugin_name).get("tags"):
            skipped.append(f"{instance}:{file_hash[:8]}")
            continue
        if instance not in backends:
            backend, _registry, _exc = sh.get_preferred_store_backend(config, instance, suppress_debug=True)
            backends[instance] = backend
        backend = backends[instance]
        if backend is None:
            failures.append(f"{instance}: not configured")
            continue
        try:
            method = getattr(backend, "add_tag" if action == "add" else "delete_tag", None)
            if not callable(method):
                failures.append(f"{instance}: tag mutation unsupported")
                continue
            try:
                ok = bool(method(file_hash, resolved, config=config))
            except TypeError:
                ok = bool(method(file_hash, resolved))
            if ok:
                updated += 1
            else:
                failures.append(f"{instance}:{file_hash[:8]}")
        except Exception as exc:
            failures.append(f"{instance}:{file_hash[:8]} ({exc})")
    message = f"{'Added' if action == 'add' else 'Removed'} template tags on {updated} item(s)."
    if skipped:
        message += f" Skipped: {len(skipped)}."
    if failures:
        message += f" Failed: {len(failures)} ({', '.join(failures[:5])})."
    return {
        "ok": bool(updated > 0 and not failures),
        "updated": updated,
        "failed": failures,
        "skipped": skipped,
        "message": message,
        "title": f"Advanced tag {action}",
        "columns": [],
        "rows": [],
        "actions": [],
        "error": "" if not failures else message,
    }


def _bulk_edit_tags(
    action: str,
    indices: List[Any],
    tags: List[str],
    old: str,
    new: str,
) -> Dict[str, Any]:
    identities = _selected_row_identities(indices)
    if not identities:
        raise ValueError("Select at least one row.")
    from SYS.config import load_config
    from cmdlet import _shared as sh

    config = load_config()
    backends: Dict[str, Any] = {}
    updated = 0
    skipped: List[str] = []
    failures: List[str] = []

    def _backend(instance: str) -> Any:
        if instance in backends:
            return backends[instance]
        backend, _registry, _exc = sh.get_preferred_store_backend(config, instance, suppress_debug=True)
        backends[instance] = backend
        return backend

    try:
        from SYS.logger import log as _log

        _log(f"Bulk tag {action}: rows={indices} tags={','.join(tags or [old, new])}")
    except Exception:
        pass

    for file_hash, instance, plugin in identities:
        if plugin and not _plugin_profile(plugin).get("tags"):
            skipped.append(f"{instance}:{file_hash[:8]}")
            continue
        backend = _backend(instance)
        if backend is None:
            failures.append(f"{instance}: not configured")
            continue
        try:
            if action == "add":
                try:
                    ok = bool(backend.add_tag(file_hash, tags, config=config))
                except TypeError:
                    ok = bool(backend.add_tag(file_hash, tags))
            elif action == "delete":
                try:
                    ok = bool(backend.delete_tag(file_hash, tags, config=config))
                except TypeError:
                    ok = bool(backend.delete_tag(file_hash, tags))
            else:
                try:
                    removed = bool(backend.delete_tag(file_hash, [old], config=config))
                except TypeError:
                    removed = bool(backend.delete_tag(file_hash, [old]))
                try:
                    added = bool(backend.add_tag(file_hash, [new], config=config)) if removed else False
                except TypeError:
                    added = bool(backend.add_tag(file_hash, [new])) if removed else False
                ok = bool(removed and added)
            if ok:
                updated += 1
            else:
                failures.append(f"{instance}:{file_hash[:8]}")
        except Exception as exc:
            failures.append(f"{instance}:{file_hash[:8]} ({exc})")

    message = f"{action.title()} tag on {updated} item(s)."
    if skipped:
        message += f" Skipped unsupported: {len(skipped)}."
    if failures:
        message += f" Failed: {len(failures)} ({', '.join(failures[:5])})."
    return {
        "ok": bool(updated > 0 and not failures),
        "updated": updated,
        "failed": failures,
        "skipped": skipped,
        "message": message,
        "title": f"Bulk tag {action}",
        "columns": [],
        "rows": [],
        "actions": [],
        "error": "" if not failures else message,
    }


def _split_top_level_tag_commas(text: str) -> List[str]:
    """Split tag input on commas outside quotes and function parentheses."""
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    quote = ""
    escaped = False
    for ch in str(text or ""):
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if quote:
            buf.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            continue
        if ch in "([{":
            depth += 1
            buf.append(ch)
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            buf.append(ch)
            continue
        if ch == "," and depth == 0:
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
            continue
        buf.append(ch)
    piece = "".join(buf).strip()
    if piece:
        parts.append(piece)
    return parts


def _unquote_tag_value(token: str) -> str:
    text = str(token or "").strip()
    if ":" not in text:
        return text
    namespace, value = text.split(":", 1)
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ("'", '"'):
        inner = stripped[1:-1]
        # Only strip wrapper quotes when the quoted value is the entire token value.
        if inner.count(stripped[0]) == 0:
            return f"{namespace}:{inner}"
    return f"{namespace}:{stripped}" if stripped else f"{namespace}:"


def _parse_tag_input(raw_tags: Any) -> List[str]:
    items = raw_tags if isinstance(raw_tags, (list, tuple)) else [raw_tags]
    out: List[str] = []
    seen: set[str] = set()
    for item in items:
        for piece in _split_top_level_tag_commas(str(item or "")):
            normalized = _unquote_tag_value(piece)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            out.append(normalized)
    return out


def _parse_tag_templates(raw_templates: Any) -> List[str]:
    lines: List[str] = []
    if isinstance(raw_templates, str):
        lines = raw_templates.splitlines()
    elif isinstance(raw_templates, (list, tuple)):
        for item in raw_templates:
            if isinstance(item, str):
                lines.extend(item.splitlines())
            else:
                lines.extend(str(item or "").splitlines())
    out: List[str] = []
    seen: set[str] = set()
    for line in lines:
        for piece in _split_top_level_tag_commas(line):
            normalized = _unquote_tag_value(piece)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            out.append(normalized)
    return out


def _validate_title_tag_edit(action: str, tags: List[str], old: str = "", new: str = "") -> None:
    if action == "delete":
        if any(tag.lower().startswith("title:") for tag in tags):
            raise ValueError("Title tags cannot be deleted; rename the title with a non-empty title: tag instead.")
        return
    if action == "replace":
        if old.lower().startswith("title:") and not new.lower().startswith("title:"):
            raise ValueError("Title tags cannot be removed; replace with a non-empty title: tag.")
        if new.lower().startswith("title:") and not new.split(":", 1)[1].strip():
            raise ValueError("Title cannot be empty.")
        return
    if action == "add":
        for tag in tags:
            if tag.lower().startswith("title:") and not tag.split(":", 1)[1].strip():
                raise ValueError("Title cannot be empty.")


def edit_tags(body: Dict[str, Any]) -> Dict[str, Any]:
    action = str(body.get("action") or "").strip().lower()
    file_hash = str(body.get("hash") or "").strip()
    instance = str(body.get("instance") or "").strip()
    raw_tags = body.get("tags") if body.get("tags") is not None else body.get("tag")
    clean = _parse_tag_input(raw_tags)
    if action not in {"add", "delete", "replace"}:
        raise ValueError("Tag action must be add, delete, or replace.")
    raw_indices = body.get("indices")
    if isinstance(raw_indices, list) and raw_indices:
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or (clean[0] if clean else "")).strip()
        if action == "replace":
            if not old or not new:
                raise ValueError("Replace needs the old tag and the new tag.")
            _validate_title_tag_edit(action, [new], old=old, new=new)
            return _bulk_edit_tags(action, raw_indices, [new], old, new)
        if not clean:
            raise ValueError("Enter a tag.")
        _validate_title_tag_edit(action, clean)
        return _bulk_edit_tags(action, raw_indices, clean, "", "")
    if not file_hash or not instance:
        raise ValueError("Tag edit needs a hash and instance.")
    if action == "replace":
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or (clean[0] if clean else "")).strip()
        if not old or not new:
            raise ValueError("Replace needs the old tag and the new tag.")
        _validate_title_tag_edit(action, [new], old=old, new=new)
        if old.lower().startswith("title:") and new.lower().startswith("title:"):
            return edit_tags({"action": "add", "hash": file_hash, "instance": instance, "tags": [new]})
        removed = edit_tags({"action": "delete", "hash": file_hash, "instance": instance, "tags": [old]})
        if not removed.get("ok"):
            return removed
        return edit_tags({"action": "add", "hash": file_hash, "instance": instance, "tags": [new]})
    if not clean:
        raise ValueError("Enter a tag.")
    _validate_title_tag_edit(action, clean)
    flag = "-add" if action == "add" else "-delete"
    command = "metadata %s -instance %s -query %s %s" % (
        flag,
        _quote(instance),
        _quote("hash:%s" % file_hash),
        _quote(",".join(clean)),
    )
    from SYS.cli_syntax import tokenize_command

    try:
        from SYS.logger import log as _log

        _log(f"Tag {action}: instance={instance} hash={file_hash} tags={','.join(clean)}")
    except Exception:
        pass
    result = _execute_tokens_payload(tokenize_command(command), command)
    if not result.get("ok"):
        return result
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": "hydrusnetwork"}, 1)
    shown["command"] = command
    return shown


def edit_title(body: Dict[str, Any]) -> Dict[str, Any]:
    file_hash = str(body.get("hash") or "").strip()
    instance = str(body.get("instance") or "").strip()
    raw_title = body.get("title") if body.get("title") is not None else body.get("value")
    title = str(raw_title or "").strip()
    if title.lower().startswith("title:"):
        title = title.split(":", 1)[1].strip()
    if not file_hash or not instance:
        raise ValueError("Title edit needs a hash and instance.")
    if not title:
        raise ValueError("Title cannot be empty.")
    command = "metadata -add -instance %s -query %s %s" % (
        _quote(instance),
        _quote("hash:%s" % file_hash),
        _quote("title:%s" % title),
    )
    from SYS.cli_syntax import tokenize_command

    try:
        from SYS.logger import log as _log

        _log(f"Title edit: instance={instance} hash={file_hash} title={title}")
    except Exception:
        pass
    result = _execute_tokens_payload(tokenize_command(command), command)
    if not result.get("ok"):
        return result
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": "hydrusnetwork"}, 1)
    shown["command"] = command
    return shown


def _resolve_known_url_for_mutation(instance: str, file_hash: str, url: str) -> str:
    try:
        from SYS.config import load_config
        from cmdlet import _shared as sh

        backend, _registry, _exc = sh.get_preferred_store_backend(load_config(), instance, suppress_debug=True)
        if backend is None:
            return url
        metadata = backend.get_metadata(file_hash) or {}
        if not isinstance(metadata, dict):
            return url
        raw_urls = _raw_url_items(metadata.get("url"))
        target = _strip_url_keys(url)
        for raw in raw_urls:
            if raw == url or _strip_url_keys(raw) == target:
                return raw
    except Exception:
        pass
    return url


def _bulk_edit_urls(
    action: str,
    indices: List[Any],
    urls: List[str],
    old: str,
    new: str,
) -> Dict[str, Any]:
    identities = _selected_row_identities(indices)
    if not identities:
        raise ValueError("Select at least one row.")
    from SYS.config import load_config
    from cmdlet import _shared as sh

    config = load_config()
    backends: Dict[str, Any] = {}
    updated = 0
    skipped: List[str] = []
    failures: List[str] = []

    def _backend(instance: str) -> Any:
        if instance in backends:
            return backends[instance]
        backend, _registry, _exc = sh.get_preferred_store_backend(config, instance, suppress_debug=True)
        backends[instance] = backend
        return backend

    try:
        from SYS.logger import log as _log

        _log(f"Bulk URL {action}: rows={indices} urls={','.join(_strip_url_keys(url) for url in (urls or [old, new]))}")
    except Exception:
        pass

    for file_hash, instance, plugin_name in identities:
        if plugin_name and not _plugin_profile(plugin_name).get("urls"):
            skipped.append(f"{instance}:{file_hash[:8]}")
            continue
        backend = _backend(instance)
        if backend is None:
            failures.append(f"{instance}: not configured")
            continue
        try:
            if action == "add":
                try:
                    ok = bool(backend.add_url(file_hash, urls, config=config))
                except TypeError:
                    ok = bool(backend.add_url(file_hash, urls))
            elif action == "delete":
                mutation_urls = [_resolve_known_url_for_mutation(instance, file_hash, url) for url in urls]
                try:
                    ok = bool(backend.delete_url(file_hash, mutation_urls, config=config))
                except TypeError:
                    ok = bool(backend.delete_url(file_hash, mutation_urls))
            else:
                mutation_old = _resolve_known_url_for_mutation(instance, file_hash, old)
                try:
                    removed = bool(backend.delete_url(file_hash, [mutation_old], config=config))
                except TypeError:
                    removed = bool(backend.delete_url(file_hash, [mutation_old]))
                try:
                    added = bool(backend.add_url(file_hash, [new], config=config)) if removed else False
                except TypeError:
                    added = bool(backend.add_url(file_hash, [new])) if removed else False
                ok = bool(removed and added)
            if ok:
                updated += 1
            else:
                failures.append(f"{instance}:{file_hash[:8]}")
        except Exception as exc:
            failures.append(f"{instance}:{file_hash[:8]} ({exc})")

    message = f"{action.title()} URL on {updated} item(s)."
    if skipped:
        message += f" Skipped unsupported: {len(skipped)}."
    if failures:
        message += f" Failed: {len(failures)} ({', '.join(failures[:5])})."
    return {
        "ok": bool(updated > 0 and not failures),
        "updated": updated,
        "failed": failures,
        "skipped": skipped,
        "message": message,
        "title": f"Bulk URL {action}",
        "columns": [],
        "rows": [],
        "actions": [],
        "error": "" if not failures else message,
    }


def delete_items(body: Dict[str, Any]) -> Dict[str, Any]:
    raw_indices = body.get("indices") if isinstance(body, dict) else None
    if not isinstance(raw_indices, list) or not raw_indices:
        raise ValueError("Select at least one row to delete.")
    identities = _selected_row_identities(raw_indices)
    if not identities:
        raise ValueError("Select at least one row to delete.")
    from SYS.config import load_config
    from PluginCore.registry import get_plugin

    config = load_config()
    plugins: Dict[str, Any] = {}
    updated = 0
    skipped: List[str] = []
    failures: List[str] = []
    try:
        from SYS.logger import log as _log

        _log(f"Bulk delete items: rows={raw_indices}")
    except Exception:
        pass
    for file_hash, instance, plugin_name in identities:
        if plugin_name and not _plugin_profile(plugin_name).get("delete"):
            skipped.append(f"{instance}:{file_hash[:8]}")
            continue
        name = plugin_name or "hydrusnetwork"
        plugin_obj = plugins.get(name)
        if plugin_obj is None:
            try:
                plugin_obj = get_plugin(name, config)
            except Exception as exc:
                failures.append(f"{name}: {exc}")
                continue
            plugins[name] = plugin_obj
        deleter = getattr(plugin_obj, "delete_hash", None)
        if not callable(deleter):
            failures.append(f"{name}: delete unsupported")
            continue
        try:
            ok = bool(deleter(file_hash, store_name=instance or None, reason="Deleted from Medeia GUI (bulk)"))
            if ok:
                updated += 1
            else:
                failures.append(f"{instance}:{file_hash[:8]}")
        except Exception as exc:
            failures.append(f"{instance}:{file_hash[:8]} ({exc})")
    message = f"Deleted {updated} item(s) permanently (including trash)."
    if skipped:
        message += f" Skipped unsupported: {len(skipped)}."
    if failures:
        message += f" Failed: {len(failures)} ({', '.join(failures[:5])})."
    return {
        "ok": bool(updated > 0 and not failures),
        "updated": updated,
        "failed": failures,
        "skipped": skipped,
        "message": message,
        "title": "Bulk delete",
        "columns": [],
        "rows": [],
        "actions": [],
        "error": "" if not failures else message,
    }


def edit_urls(body: Dict[str, Any]) -> Dict[str, Any]:
    action = str(body.get("action") or "").strip().lower()
    file_hash = str(body.get("hash") or "").strip()
    instance = str(body.get("instance") or "").strip()
    raw_urls = body.get("urls") if body.get("urls") is not None else body.get("url")
    if isinstance(raw_urls, str):
        raw_urls = [raw_urls]
    clean = [str(url).strip() for url in (raw_urls or []) if str(url or "").strip()]
    if action not in {"add", "delete", "replace"}:
        raise ValueError("URL action must be add, delete, or replace.")
    raw_indices = body.get("indices")
    if isinstance(raw_indices, list) and raw_indices:
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or (clean[0] if clean else "")).strip()
        if action == "replace":
            if not old or not new:
                raise ValueError("Replace needs the old URL and the new URL.")
            return _bulk_edit_urls(action, raw_indices, [new], old, new)
        if not clean:
            raise ValueError("Enter a URL.")
        for url in clean:
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError(f"Invalid URL: {url}")
        return _bulk_edit_urls(action, raw_indices, clean, "", "")
    if not file_hash or not instance:
        raise ValueError("URL edit needs a hash and instance.")
    if action == "replace":
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or (clean[0] if clean else "")).strip()
        if not old or not new:
            raise ValueError("Replace needs the old URL and the new URL.")
        remote = edit_urls({"action": "delete", "hash": file_hash, "instance": instance, "urls": [old]})
        if not remote.get("ok"):
            return remote
        return edit_urls({"action": "add", "hash": file_hash, "instance": instance, "urls": [new]})
    if not clean:
        raise ValueError("Enter a URL.")
    for url in clean:
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError(f"Invalid URL: {url}")
    try:
        from SYS.logger import log as _log

        _log(f"URL {action}: instance={instance} hash={file_hash} urls={','.join(_strip_url_keys(url) for url in clean)}")
    except Exception:
        pass
    from SYS.config import load_config
    from cmdlet import _shared as sh

    config = load_config()
    backend, _registry, _exc = sh.get_preferred_store_backend(config, instance, suppress_debug=True)
    if backend is None:
        raise ValueError(f"Instance '{instance}' is not configured.")
    try:
        if action == "add":
            ok = bool(backend.add_url(file_hash, clean, config=config))
        else:
            mutation_urls = [_resolve_known_url_for_mutation(instance, file_hash, url) for url in clean]
            ok = bool(backend.delete_url(file_hash, mutation_urls, config=config))
    except TypeError:
        if action == "add":
            ok = bool(backend.add_url(file_hash, clean))
        else:
            mutation_urls = [_resolve_known_url_for_mutation(instance, file_hash, url) for url in clean]
            ok = bool(backend.delete_url(file_hash, mutation_urls))
    if not ok:
        raise ValueError(f"URL {action} failed.")
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": "hydrusnetwork"}, 1)
    shown["command"] = f"{action} URL(s) on {instance}"
    return shown


def pipe_row(
    index: Optional[int],
    action: str,
    plugin: str,
    instance: str,
    indices: Optional[List[Any]] = None,
    tags: Optional[Any] = None,
) -> Dict[str, Any]:
    act = str(action or "add").strip().lower()
    if act != "add":
        raise ValueError("Only add is supported as a pipe follow-up.")
    raw_indices = indices if isinstance(indices, list) and indices else [index]
    selected: List[int] = []
    for raw in raw_indices:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value >= 1 and value not in selected:
            selected.append(value)
    if not selected:
        raise ValueError("Choose at least one row from the current table.")
    selected.sort()
    seed_items: Optional[List[Any]] = None
    with _JOB_RUN_LOCK:
        with _pipeline_context():
            from SYS.pipeline_state import get_last_result_items, get_last_result_table

            table = get_last_result_table()
            items = list(get_last_result_items() or [])
            row_count = len(getattr(table, "rows", []) or []) if table is not None else 0
            max_rows = max(row_count, len(items))
            if any(value > max_rows for value in selected):
                raise ValueError("Choose rows from the current table.")
            seed_items = items[:] if items else None
    target_plugin = str(plugin or "").strip()
    instance_name = str(instance or "").strip()
    if not target_plugin:
        raise ValueError("Choose a destination plugin.")
    configured_instances: List[str] = []
    try:
        from SYS.config import load_config

        configured_instances = _plugin_instances(load_config(), target_plugin)
    except Exception:
        configured_instances = []
    if configured_instances and not instance_name:
        raise ValueError("Choose a destination instance.")
    tag_values: List[str] = []
    raw_tags = tags if isinstance(tags, list) else (str(tags or "").split(",") if tags else [])
    for raw_tag in raw_tags:
        for part in str(raw_tag or "").split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in tag_values:
                tag_values.append(cleaned)
    if tag_values and not _plugin_profile(target_plugin).get("tags"):
        raise ValueError(f"Plugin '{target_plugin}' does not support tags.")
    if len(selected) == 1:
        selection_token = f"@{selected[0]}"
    else:
        selection_token = "@{" + ",".join(str(value) for value in selected) + "}"
    tokens = [selection_token, "|", "file", "-add", "-plugin", target_plugin]
    if instance_name:
        tokens.extend(["-instance", instance_name])
    if tag_values:
        metadata_tokens = ["|", "metadata", "-add"]
        if instance_name:
            metadata_tokens.extend(["-instance", instance_name])
        metadata_tokens.extend(["-tag", ",".join(tag_values)])
        tokens.extend(metadata_tokens)
    return _start_job(" ".join(tokens), tokens, seed_items=seed_items)


def select_row(index: int) -> Dict[str, Any]:
    with _JOB_RUN_LOCK:
        with _pipeline_context():
            from SYS.pipeline_state import get_last_result_items, get_last_result_table

            table = get_last_result_table()
            items = list(get_last_result_items() or [])
            rows = getattr(table, "rows", []) or [] if table is not None else []
            if index < 1 or index > max(len(rows), len(items)):
                raise ValueError("Choose a row from the current table.")
            row = rows[index - 1] if index <= len(rows) else None
            item = getattr(row, "payload", None) if row is not None else None
            if item is None and index - 1 < len(items):
                item = items[index - 1]
            action = _row_action(table, row, index, item) if table is not None and row is not None else {}
            tokens = list(action.get("tokens") or []) if isinstance(action, dict) else []
            view = str(action.get("view") or "") if isinstance(action, dict) else ""
            if item is not None and view == "item":
                try:
                    from SYS import pipeline_state as _pipeline_state_mod

                    _pipeline_state_mod.set_last_result_table_overlay(None, [item], subject=item)
                except Exception:
                    pass
                return _show_item(item, index)
            if view == "browse":
                return _start_job(
                    f"browse @{index}",
                    [f"@{index}"],
                    seed_items=items,
                    seed_table=table,
                )
            if tokens:
                if bool(action.get("needs_destination")):
                    raise ValueError("Choose a destination plugin and instance before downloading.")
                command = str(action.get("command") or f"@{index}")
                return _start_job(command, [f"@{index}"], seed_items=items, seed_table=table)
            raise ValueError("That row has no follow-up action.")


def _refresh_handler_settings() -> Dict[str, Any]:
    settings = read_settings()
    Handler.settings = settings
    return settings


class Handler(BaseHTTPRequestHandler):
    settings: Dict[str, Any] = {}
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = b"" if status == 204 else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-medeia-token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _authorized(self) -> bool:
        token = str(self.settings.get("token") or "")
        if not token:
            return True
        if self.headers.get("X-Medeia-Token", "") == token:
            return True
        try:
            from urllib.parse import parse_qs

            query_token = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
            return query_token == token
        except Exception:
            return False

    def _send_file(self, target: Path) -> None:
        import mimetypes
        from urllib.parse import quote

        size = target.stat().st_size
        start = 0
        end = max(0, size - 1)
        status = 200
        range_header = str(self.headers.get("Range") or "").strip()
        if range_header.lower().startswith("bytes=") and size > 0:
            spec = range_header.split("=", 1)[1].split(",", 1)[0].strip()
            try:
                if spec.startswith("-"):
                    suffix = int(spec[1:])
                    start = max(0, size - suffix)
                else:
                    parts = spec.split("-", 1)
                    start = int(parts[0] or 0)
                    if len(parts) > 1 and parts[1]:
                        end = min(size - 1, int(parts[1]))
                if start <= end < size:
                    status = 206
                else:
                    start = 0
                    end = max(0, size - 1)
            except Exception:
                start = 0
                end = max(0, size - 1)
        length = (end - start + 1) if size > 0 else 0
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header(
            "Content-Disposition",
            f"inline; filename*=UTF-8''{quote(target.name)}",
        )
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-medeia-token")
        self.end_headers()
        with open(target, "rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_OPTIONS(self) -> None:
        self._send(204, {})

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path.startswith("/job/"):
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            since = 0
            try:
                from urllib.parse import parse_qs

                raw_since = (parse_qs(parsed_url.query).get("since") or ["0"])[0]
                since = max(0, int(raw_since or 0))
            except Exception:
                since = 0
            snapshot = _job_snapshot(path.split("/", 2)[2], since=since)
            if snapshot is None:
                self._send(404, {"ok": False, "error": "Unknown job."})
                return
            self._send(200, snapshot)
            return
        if path == "/jobs":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, _jobs_list_payload())
            return
        if path == "/catalog":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, catalog())
            return
        if path == "/plugins/config":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, plugin_config_catalog())
            return
        if path == "/plugins/source":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, plugin_source_info())
            return
        if path == "/plugins/available":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            try:
                from urllib.parse import parse_qs

                params = parse_qs(parsed_url.query)
                body = {}
                if "source" in params:
                    body["source"] = (params.get("source") or [""])[0]
                if "branch" in params:
                    body["branch"] = (params.get("branch") or [""])[0]
                self._send(200, available_plugin_catalog(body))
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send(500, {"ok": False, "error": str(exc)})
            return
        if path == "/plugins/install/status":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, plugin_install_status())
            return
        if path == "/file":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs

            raw_path = (parse_qs(parsed_url.query).get("path") or [""])[0]
            target = resolve_view_file(raw_path)
            if target is None:
                self._send(404, {"ok": False, "error": "File not found or outside allowed media folders."})
                return
            self._send_file(target)
            return
        if path != "/status":
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "Bad token"})
            return
        from SYS.config import load_config

        config = load_config()
        self._send(200, {
            "ok": True,
            "configured": True,
            "pid": os.getpid(),
            "instance": self.settings.get("instance") or "rpi",
            "instances": _instances(config),
            "auth": bool(str(self.settings.get("token") or "")),
            "versions": _dependency_versions(),
        })

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {
            "/probe",
            "/run",
            "/select",
            "/tags",
            "/tags/preview",
            "/tags/advanced",
            "/title",
            "/urls",
            "/pipe",
            "/shutdown",
            "/history",
            "/plugins/config",
            "/plugins/source",
            "/plugins/available",
            "/plugins/install",
            "/plugins/test",
            "/file/delete",
            "/item/delete",
            "/items/delete",
            "/dialog/pick",
            "/upload/stage",
            "/upload/commit",
            "/token",
        }:
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "Bad token"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        try:
            if path == "/history":
                direction = str(body.get("direction") or "").strip().lower()
                if direction not in {"previous", "prev", "next"}:
                    raise ValueError("History direction must be previous or next.")
                with _JOB_RUN_LOCK:
                    with _pipeline_context():
                        from SYS import pipeline as pipeline_ctx

                        if direction == "next":
                            found = bool(pipeline_ctx.restore_next_result_table())
                        else:
                            found = bool(pipeline_ctx.restore_previous_result_table())
                        if not found:
                            self._send(200, {"ok": True, "found": False})
                            return
                        self._send(200, {"ok": True, "found": True, **_table_payload()})
                        return
            if path == "/plugins/config":
                self._send(200, save_plugin_config(body))
                return
            if path == "/plugins/source":
                self._send(200, save_plugin_source(body))
                return
            if path == "/plugins/available":
                self._send(200, available_plugin_catalog(body))
                return
            if path == "/plugins/install":
                self._send(200, start_plugin_install(body))
                return
            if path == "/plugins/test":
                self._send(200, test_plugin_config(body))
                return
            if path == "/token":
                self._send(200, update_api_token(body))
                return
            if path == "/shutdown":
                self.close_connection = True
                self._send(200, {"ok": True, "status": "shutting_down"})
                request_shutdown()
                return
            if path == "/probe":
                url = str(body.get("url") or "").strip()
                if not url.lower().startswith(("http://", "https://")):
                    self._send(400, {"ok": False, "error": "URL must be http(s)."})
                    return
                self._send(200, probe(url))
                return
            if path == "/tags":
                self._send(200, edit_tags(body))
                return
            if path == "/tags/preview":
                self._send(200, preview_advanced_tags(body))
                return
            if path == "/tags/advanced":
                self._send(200, apply_advanced_tags(body))
                return
            if path == "/title":
                self._send(200, edit_title(body))
                return
            if path == "/urls":
                self._send(200, edit_urls(body))
                return
            if path == "/file/delete":
                raw_path = str(body.get("path") or "").strip()
                target = resolve_view_file(raw_path)
                if target is None:
                    raise ValueError("File not found or outside allowed media folders.")
                try:
                    target.unlink()
                except Exception as exc:
                    raise ValueError(f"Could not delete file: {exc}")
                self._send(200, {"ok": True, "deleted": str(target)})
                return
            if path == "/item/delete":
                plugin_name = str(body.get("plugin") or "hydrusnetwork").strip()
                file_hash = str(body.get("hash") or "").strip()
                instance = str(body.get("instance") or "").strip()
                if not plugin_name or not file_hash or not instance:
                    raise ValueError("Delete item needs plugin, hash, and instance.")
                from SYS.config import load_config
                from PluginCore.registry import get_plugin

                plugin = get_plugin(plugin_name, load_config())
                deleter = getattr(plugin, "delete_hash", None)
                if not callable(deleter):
                    raise ValueError(f"{plugin_name} does not support deletion.")
                try:
                    from SYS.logger import log as _log

                    _log(f"Delete item: plugin={plugin_name} instance={instance} hash={file_hash}")
                except Exception:
                    pass
                if not bool(deleter(file_hash, store_name=instance or None, reason="Deleted from Medeia GUI")):
                    raise ValueError("Item deletion failed.")
                self._send(200, {
                    "ok": True,
                    "deleted": file_hash,
                    "message": f"Deleted {plugin_name} item {file_hash[:12]}… (including trash).",
                })
                return
            if path == "/items/delete":
                self._send(200, delete_items(body))
                return
            if path == "/dialog/pick":
                self._send(200, pick_local_path(body))
                return
            if path == "/upload/stage":
                self._send(200, stage_upload(body))
                return
            if path == "/upload/commit":
                self._send(200, upload_commit(body))
                return
            if path == "/pipe":
                indices_value = body.get("indices") if isinstance(body.get("indices"), list) else None
                index_value = body.get("index")
                self._send(200, pipe_row(
                    int(index_value) if index_value not in (None, "") else None,
                    str(body.get("action") or "add"),
                    str(body.get("plugin") or ""),
                    str(body.get("instance") or ""),
                    indices=indices_value,
                    tags=body.get("tags"),
                ))
                return
            if path == "/select":
                self._send(200, select_row(int(body.get("index") or 0)))
                return
            tokens = body.get("tokens") if isinstance(body.get("tokens"), list) else None
            command = str(body.get("command") or "").strip()
            if not command and tokens is None:
                command = build_command(body)
            self._send(200, run_pipeline(command, tokens=tokens))
        except ValueError as exc:
            self._send(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send(500, {"ok": False, "error": str(exc)})


def _api_already_running(port: int) -> bool:
    import socket

    sock = socket.socket()
    sock.settimeout(0.3)
    try:
        sock.connect(("127.0.0.1", int(port)))
    except Exception:
        return False
    finally:
        sock.close()
    return True


def owns_listener() -> bool:
    return _SERVER is not None


_SHUTDOWN_EVENT = threading.Event()
_SHUTDOWN_LOCK = threading.Lock()
_SHUTTING_DOWN = False


def wait_for_shutdown(timeout: Optional[float] = None) -> bool:
    return _SHUTDOWN_EVENT.wait(timeout)


def _perform_shutdown() -> None:
    global _SERVER, _SHUTTING_DOWN
    httpd = _SERVER
    _SERVER = None
    if httpd is not None:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
    _SHUTDOWN_EVENT.set()
    with _SHUTDOWN_LOCK:
        _SHUTTING_DOWN = False


def request_shutdown() -> None:
    global _SHUTTING_DOWN
    with _SHUTDOWN_LOCK:
        if _SHUTTING_DOWN:
            return
        _SHUTTING_DOWN = True

    def _worker() -> None:
        time.sleep(0.05)
        _perform_shutdown()

    threading.Thread(target=_worker, name="medeia-api-shutdown", daemon=True).start()


def _install_hidden_subprocesses() -> None:
    """Keep console child processes hidden when the API runs under pythonw on Windows."""
    if os.name != "nt":
        return
    import subprocess

    if getattr(subprocess, "_medeia_hidden_popen", False):
        return
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    original_popen = subprocess.Popen

    class HiddenPopen(original_popen):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            flags = int(kwargs.get("creationflags") or 0)
            if not (flags & (detached | new_console)):
                flags |= create_no_window
            kwargs["creationflags"] = flags
            if "startupinfo" not in kwargs:
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0
                kwargs["startupinfo"] = startupinfo
            super().__init__(*args, **kwargs)

    subprocess.Popen = HiddenPopen
    subprocess._medeia_hidden_popen = True


def _local_host(settings: Dict[str, Any]) -> str:
    host = str(settings.get("host") or "").strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    return host


def running_status(timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    import http.client

    settings = read_settings()
    host = _local_host(settings)
    port = int(settings.get("port") or 8765)
    headers: Dict[str, str] = {}
    token = str(settings.get("token") or "")
    if token:
        headers["X-Medeia-Token"] = token
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", "/status", headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
    except Exception:
        return None
    if response.status != 200:
        return None
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def stop_running() -> int:
    import http.client

    settings = read_settings()
    host = _local_host(settings)
    port = int(settings.get("port") or 8765)
    headers = {"Content-Type": "application/json"}
    token = str(settings.get("token") or "")
    if token:
        headers["X-Medeia-Token"] = token
    try:
        conn = http.client.HTTPConnection(host, port, timeout=3)
        conn.request("POST", "/shutdown", body=b"{}", headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
    except Exception as exc:
        print(f"No Medeia API is listening on {host}:{port} ({exc})")
        return 1
    if response.status != 200:
        detail = raw.decode("utf-8", errors="replace")
        print(f"Stop failed ({response.status}): {detail}")
        return 1
    print(f"Medeia API on {host}:{port} stopped.")
    return 0


def start_background(*, quiet: bool = False) -> int:
    """Launch ``python -m medeia_api`` detached, without a console window."""
    import subprocess
    import sys

    settings = read_settings()
    if not settings.get("enabled"):
        if not quiet:
            print("Medeia API plugin is disabled. Set plugin.api.enabled true first (.config).")
        return 1
    existing = running_status()
    if existing:
        if not quiet:
            host = _local_host(settings)
            port = int(settings.get("port") or 8765)
            print(f"Medeia API already running at http://{host}:{port} (pid {existing.get('pid', '?')})")
        return 0
    root = workspace_root()
    log_dir = root / "Log"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "medeia-api.log"
    env = os.environ.copy()
    env["MEDEIA_ROOT"] = str(root)
    existing_pythonpath = env.get("PYTHONPATH", "")
    python_paths = [str(root), str(PACKAGE_ROOT)]
    if existing_pythonpath:
        python_paths.append(existing_pythonpath)
    env["PYTHONPATH"] = os.pathsep.join(python_paths)
    log_file = open(log_path, "a", encoding="utf-8")
    try:
        log_file.write(f"\n--- starting {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        log_file.flush()
        launcher = sys.executable
        if os.name == "nt":
            pythonw = Path(launcher).with_name("pythonw.exe")
            if pythonw.exists():
                launcher = str(pythonw)
        kwargs: Dict[str, Any] = {
            "cwd": str(root),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": log_file,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            kwargs["startupinfo"] = startupinfo
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen([launcher, "-m", "medeia_api"], **kwargs)
    except Exception as exc:
        if not quiet:
            print(f"Could not start Medeia API: {exc}")
        return 1
    finally:
        try:
            log_file.close()
        except Exception:
            pass
    deadline = time.time() + 15.0
    data: Optional[Dict[str, Any]] = None
    while time.time() < deadline:
        time.sleep(0.25)
        data = running_status(timeout=0.5)
        if data:
            break
        if proc.poll() is not None:
            data = running_status(timeout=0.5)
            break
    if data:
        if not quiet:
            host = _local_host(settings)
            port = int(settings.get("port") or 8765)
            print(f"Medeia API started at http://{host}:{port} (pid {data.get('pid', proc.pid)})")
            print(f"Log: {log_path}")
        return 0
    if not quiet:
        print(f"Medeia API did not start. See {log_path}")
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1000:]
            if tail.strip():
                print(tail.strip())
        except Exception:
            pass
    return 1


_WARMUP_STARTED = False
_WARMUP_LOCK = threading.Lock()


def _mark_warmup_started() -> None:
    global _WARMUP_STARTED
    with _WARMUP_LOCK:
        if _WARMUP_STARTED:
            return
        _WARMUP_STARTED = True
    threading.Thread(target=warm_runtime, name="medeia-warmup", daemon=True).start()


def ensure_started(config: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Start the API unless this port already has one.

    A second ``mm`` window or ``python -m medeia_api`` must not bind another
    server. The first listener keeps the result tables the page selects from.
    """
    global _SERVER
    settings = read_settings(config)
    if not settings["enabled"]:
        return None
    port = int(settings["port"])
    address = f"http://127.0.0.1:{port}"
    with _LOCK:
        if _SERVER is not None:
            return address
        if _api_already_running(port):
            return address
        try:
            httpd = ThreadingHTTPServer((settings["host"], port), Handler)
        except OSError as exc:
            if _api_already_running(port):
                return address
            raise RuntimeError("API bind failed: %s" % exc) from exc
        _SHUTDOWN_EVENT.clear()
        _install_hidden_subprocesses()
        Handler.settings = settings
        thread = threading.Thread(target=httpd.serve_forever, name="medeia-api", daemon=True)
        thread.start()
        _SERVER = httpd
    return address
