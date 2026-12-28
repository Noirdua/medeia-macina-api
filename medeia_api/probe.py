"""URL probing and format enumeration helpers."""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional


def _cookiefile_for(url: str) -> Optional[str]:
    try:
        from medeia_api.cookie_files import cookiefile_for_url

        matched = cookiefile_for_url(url)
        if matched is not None and matched.is_file():
            return str(matched)
    except Exception:
        pass
    try:
        from plugins.ytdlp.tooling import YtDlpTool, usable_cookiefile

        fallback = usable_cookiefile(YtDlpTool({}).resolve_cookiefile())
        if fallback is not None:
            return str(fallback)
    except Exception:
        pass
    return None


def _format_rows(url: str, cookiefile: Optional[str] = None) -> List[Dict[str, Any]]:
    from plugins.ytdlp.tooling import (
        collapse_picker_formats,
        get_selection_format_id,
        is_browseable_format,
        list_formats,
    )

    formats = list_formats(url, no_playlist=True, timeout_seconds=25, cookiefile=cookiefile) or []

    def _num(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return number if number > 0 else 0.0

    def _format_size(item: Dict[str, Any]) -> tuple[float, bool]:
        exact = _num(item.get("filesize"))
        if exact > 0:
            return exact, False
        approx = _num(item.get("filesize_approx"))
        if approx > 0:
            return approx, True
        tbr = _num(item.get("tbr"))
        duration = _num(item.get("_medeia_duration") or item.get("duration"))
        if tbr > 0 and duration > 0:
            return tbr * 1000.0 / 8.0 * duration, True
        return 0.0, False

    audio_choices: List[tuple[float, float, bool]] = []
    for fmt in formats:
        if not isinstance(fmt, dict):
            continue
        if str(fmt.get("vcodec") or "none") == "none" and str(fmt.get("acodec") or "none") != "none":
            audio_size, audio_estimated = _format_size(fmt)
            if audio_size > 0:
                audio_choices.append((
                    _num(fmt.get("abr") or fmt.get("tbr")),
                    audio_size,
                    audio_estimated,
                ))
    best_audio = max(audio_choices, key=lambda item: (item[0], item[1])) if audio_choices else None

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
        size_bytes, size_estimated = _format_size(item)
        if (
            vcodec != "none"
            and acodec == "none"
            and selector_id.endswith("+ba")
            and best_audio is not None
        ):
            size_bytes += best_audio[1]
            size_estimated = size_estimated or best_audio[2]
        rows.append({
            "id": selector_id,
            "ext": str(item.get("ext") or ""),
            "resolution": str(item.get("resolution") or item.get("format_note") or ""),
            "size": int(round(size_bytes)) if size_bytes > 0 else 0,
            "size_estimated": bool(size_estimated and size_bytes > 0),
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


def _probe_plugin_instance(plugin_name: str, config: Any) -> Any:
    """Instantiate a registered plugin without the validate()/dependency gate."""
    try:
        from PluginCore.registry import REGISTRY

        info = REGISTRY.get(plugin_name)
        if info is None:
            return None
        return info.plugin_class(config)
    except Exception:
        return None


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


def _looks_like_playlist_url(url: str) -> bool:
    from urllib.parse import parse_qs, urlparse

    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    youtube = host.endswith(("youtube.com", "youtu.be", "music.youtube.com"))
    if not youtube:
        return False
    if "list" in parse_qs(parsed.query):
        return True
    path = parsed.path.lower()
    return path.startswith("/@") or any(
        part in path for part in ("/playlist", "/channel/", "/c/", "/user/", "/videos", "/streams", "/shorts")
    )


def _entry_page_url(entry: Any, extractor: str) -> str:
    if not isinstance(entry, dict):
        return ""
    for key in ("webpage_url", "original_url", "url"):
        value = str(entry.get(key) or "").strip()
        if value.startswith(("http://", "https://")):
            return value
    entry_id = str(entry.get("id") or "").strip()
    if entry_id and "youtube" in str(extractor or "").lower():
        return f"https://www.youtube.com/watch?v={entry_id}"
    return ""


def _duration_text(value: Any) -> str:
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        return str(value or "").strip()
    if seconds <= 0:
        return ""
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


_PLAYLIST_FORMATS: List[Dict[str, Any]] = [
    {"id": "audio", "label": "Audio only", "kind": "audio", "format": "Audio", "ext": "m4a", "resolution": "best audio", "vcodec": "none", "acodec": "bestaudio"},
    {"id": "360", "label": "Max 360p", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "360p", "height": 360},
    {"id": "480", "label": "Max 480p", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "480p", "height": 480},
    {"id": "720", "label": "Max 720p", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "720p", "height": 720},
    {"id": "1080", "label": "Max 1080p", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "1080p", "height": 1080},
    {"id": "1440", "label": "Max 1440p", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "1440p", "height": 1440},
    {"id": "2160", "label": "Max 2160p", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "2160p", "height": 2160},
    {"id": "best", "label": "Best available", "kind": "video", "format": "Video", "ext": "mp4", "resolution": "best"},
]


def playlist_format_rows() -> List[Dict[str, Any]]:
    return [dict(row) for row in _PLAYLIST_FORMATS]


def _publish_playlist_entries(url: str, info: Dict[str, Any]) -> bool:
    entries = info.get("entries") if isinstance(info.get("entries"), list) else []
    if len(entries) <= 1:
        return False
    from SYS.payload_builders import build_table_result_payload
    from SYS.pipeline_state import set_last_result_table
    from SYS.result_table import Table

    extractor = str(info.get("extractor") or "")
    table = Table(preserve_order=True)
    title = str(info.get("title") or "").strip() or "Playlist"
    table.title = title
    table_type = "youtube" if "youtube" in extractor.lower() else "download-file"
    try:
        table.set_table(table_type)
    except Exception:
        table.table = table_type
    table.set_source_command("download-file", ["-url", url])
    rows: List[Dict[str, Any]] = []
    for idx, entry in enumerate(entries[:200], 1):
        if not isinstance(entry, dict):
            continue
        entry_url = _entry_page_url(entry, extractor)
        if not entry_url:
            continue
        item_title = str(entry.get("title") or f"Item {idx}")
        uploader = str(entry.get("uploader") or entry.get("channel") or info.get("uploader") or "")
        duration = _duration_text(entry.get("duration"))
        action = ["download-file", "-url", entry_url]
        row = build_table_result_payload(
            table="download-file",
            title=item_title,
            detail=uploader,
            columns=[
                ("#", str(idx)),
                ("Title", item_title),
                ("Duration", duration),
                ("Uploader", uploader),
            ],
            selection_args=action[1:],
            selection_action=action,
            media_kind="playlist-item",
            playlist_index=idx,
            url=entry_url,
            target=entry_url,
        )
        rows.append(row)
        table.add_result(row)
    if not rows:
        return False
    set_last_result_table(table, rows)
    return True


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
                config = load_config()
                plugin = get_plugin(plugin_name, config)
                if plugin is None:
                    # get_plugin() hides plugins that are not configured yet or are
                    # missing an optional dependency (e.g. telegram without Telethon
                    # or API credentials). Probing only describes the URL, so still
                    # let such a plugin answer through its probe_url hook.
                    plugin = _probe_plugin_instance(plugin_name, config)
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

    playlist_url = _looks_like_playlist_url(url)
    cookiefile = _cookiefile_for(url)
    formats_state: Dict[str, Any] = {"rows": [], "error": ""}

    def _formats_worker() -> None:
        try:
            formats_state["rows"] = _format_rows(url, cookiefile)
        except Exception as exc:
            formats_state["error"] = str(exc)

    worker = None
    if not playlist_url:
        worker = threading.Thread(target=_formats_worker, daemon=True, name="medeia-probe-formats")
        worker.start()
    info = probe_url(url, no_playlist=not playlist_url, timeout_seconds=40, cookiefile=cookiefile) or {}
    if worker is not None:
        worker.join(timeout=30)
    if not info.get("title") and not info.get("extractor"):
        try:
            retry = probe_url(url, no_playlist=True, timeout_seconds=15, cookiefile=cookiefile) or {}
            if retry.get("title") or retry.get("extractor"):
                info = retry
        except Exception:
            pass
    entries = info.get("entries") if isinstance(info.get("entries"), list) else []
    warning = str(info.get("_error") or formats_state["error"] or "")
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
        elif _probe_playwright_available() and not any(part in str(result.get("warning") or "").lower() for part in ("sign in", "not a bot", "cookies")):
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
            auth_error = any(part in str(result.get("warning") or "").lower() for part in ("sign in", "not a bot", "cookies"))
            if auth_error:
                try:
                    from medeia_api.cookie_files import cookiefile_for_url, cookiefile_has_login

                    matched = cookiefile_for_url(url)
                    if matched is not None and not cookiefile_has_login(matched):
                        result["warning"] = (
                            "YouTube asked for a signed-in session. The installed cookie file is loaded, "
                            "but it has no login cookies (SID, LOGIN_INFO, or __Secure-1PSID). "
                            "Export cookies again while signed in to youtube.com and upload that file."
                        )
                except Exception:
                    pass
            else:
                result["warning"] = "No direct file or media formats detected. You can capture a page screenshot with Playwright."
        elif not result.get("warning"):
            result["warning"] = "No downloadable file or media formats detected for this URL."

    entries = info.get("entries") if isinstance(info.get("entries"), list) else []
    if len(entries) > 1 and _publish_playlist_entries(url, info):
        result["playlist"] = True
        result["entries"] = len(entries)
        result["result_table_ready"] = True
        result["formats"] = playlist_format_rows()
        result["warning"] = f"{len(entries)} playlist videos are listed in the result table. Choose audio-only or a max resolution, then download the playlist or selected rows."
        if str(result.get("plugin") or "") == "playwright":
            result["plugin"] = "ytdlp"
            result["download_plugin"] = "ytdlp"

    return _attach_probe_duplicate_check(result, url)
