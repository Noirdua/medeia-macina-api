from __future__ import annotations

from pathlib import Path
from typing import Any, Dict


_MPV_MEDIA_EXTENSIONS = frozenset({
    "mp4", "m4v", "webm", "mkv", "mov", "avi", "flv", "wmv", "mpg", "mpeg",
    "ts", "m2ts", "3gp", "ogv", "m3u8", "mpd", "m3u", "pls",
    "mp3", "m4a", "aac", "flac", "ogg", "oga", "opus", "wav", "wma",
    "aiff", "ape", "mka",
})


def is_mpv_media_file(target: Path) -> bool:
    try:
        return target.suffix.lower().lstrip(".") in _MPV_MEDIA_EXTENSIONS
    except Exception:
        return False


def is_mpv_media_url(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        return False
    try:
        from urllib.parse import urlparse

        parsed = urlparse(text)
        path = (parsed.path or "").lower()
        if path.endswith("/get_files/file"):
            return True
        suffix = Path(path).suffix.lower().lstrip(".")
        return bool(suffix and suffix in _MPV_MEDIA_EXTENSIONS)
    except Exception:
        return False


def _play_mpv_item(item: Dict[str, Any], *, display_target: str) -> Dict[str, Any]:
    try:
        from SYS.config import load_config
        from plugins.mpv import commands as mpv_commands
        from plugins.mpv.mpv_ipc import MPV
    except Exception as exc:
        raise ValueError(f"mpv plugin unavailable: {exc}")
    try:
        MPV(check_mpv=True)
    except Exception as exc:
        raise ValueError(f"mpv unavailable: {exc}")
    started = bool(mpv_commands._queue_items(
        [item],
        clear_first=True,
        config=load_config(),
        start_opts={},
        wait=False,
    ))
    probe = MPV().probe()
    if probe.get("state") != "ok":
        raise ValueError(f"mpv did not start or answer on IPC ({probe.get('state')})")
    return {
        "ok": True,
        "started": started,
        "path": display_target,
        "title": str(item.get("title") or Path(display_target).name),
    }


def play_mpv_file(target: Path, *, title: str = "") -> Dict[str, Any]:
    """Open a validated local media file in the shared Medeia mpv player."""
    clean_title = str(title or "").strip()
    item: Dict[str, Any] = {"path": str(target)}
    if clean_title:
        item["title"] = clean_title
    return _play_mpv_item(item, display_target=str(target))


def play_mpv_url(
    url: str,
    *,
    title: str = "",
    instance: str = "",
    file_hash: str = "",
) -> Dict[str, Any]:
    """Open a media URL (e.g. a Hydrus get_files/file URL) in the shared mpv player."""
    text = str(url or "").strip()
    if not is_mpv_media_url(text):
        raise ValueError("URL is not an mpv-compatible media URL.")
    clean_title = str(title or "").strip()
    store = str(instance or "").strip()
    hash_value = str(file_hash or "").strip().lower()
    if not hash_value:
        try:
            from urllib.parse import parse_qs, urlparse

            parsed = urlparse(text)
            if (parsed.path or "").lower().endswith("/get_files/file"):
                hash_value = str((parse_qs(parsed.query).get("hash") or [""])[0]).strip().lower()
        except Exception:
            hash_value = ""
    item: Dict[str, Any] = {"path": text}
    if clean_title:
        item["title"] = clean_title
    if store:
        item["store"] = store
    if hash_value:
        item["hash"] = hash_value
    return _play_mpv_item(item, display_target=text)
