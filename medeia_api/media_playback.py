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


def _queue_for_play(mpv_commands: Any, items: list, *, replace: bool, config: Any) -> bool:
    """Queue items for "Play with mpv".

    Default: append to the running mpv playlist with mpv's append-play flag,
    so whatever is currently playing is not interrupted and an idle mpv starts
    playing the new item. When mpv is not running, the plugin launches it and
    plays the items in order. replace=True keeps the old behaviour of
    replacing the current playlist.
    """
    import inspect

    kwargs: Dict[str, Any] = {
        "clear_first": bool(replace),
        "config": config,
        "start_opts": {},
        "wait": False,
    }
    if not replace:
        try:
            params = inspect.signature(mpv_commands._queue_items).parameters
            supports_append_play = "append_play" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            supports_append_play = False
        if supports_append_play:
            # Older mpv plugin versions only know plain "append"; they still
            # append instead of replacing, they just may not auto-start when idle.
            kwargs["append_play"] = True
    return bool(mpv_commands._queue_items(items, **kwargs))


def _play_mpv_items(items: list, *, display_target: str, replace: bool = False) -> Dict[str, Any]:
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
    started = _queue_for_play(mpv_commands, items, replace=replace, config=load_config())
    probe = MPV().probe()
    if probe.get("state") != "ok":
        raise ValueError(f"mpv did not start or answer on IPC ({probe.get('state')})")
    first = items[0] if items else {}
    result: Dict[str, Any] = {
        "ok": True,
        "started": started,
        "path": display_target,
        "title": str(first.get("title") or Path(display_target).name),
        "mode": "replace" if replace else "append",
    }
    if len(items) > 1:
        result["count"] = len(items)
    return result


def _play_mpv_item(item: Dict[str, Any], *, display_target: str, replace: bool = False) -> Dict[str, Any]:
    return _play_mpv_items([item], display_target=display_target, replace=replace)


def play_mpv_file(target: Path, *, title: str = "", replace: bool = False) -> Dict[str, Any]:
    """Open a validated local media file in the shared Medeia mpv player.

    Appends to the mpv playlist unless replace is True.
    """
    clean_title = str(title or "").strip()
    item: Dict[str, Any] = {"path": str(target)}
    if clean_title:
        item["title"] = clean_title
    return _play_mpv_item(item, display_target=str(target), replace=replace)


def play_mpv_url(
    url: str,
    *,
    title: str = "",
    instance: str = "",
    file_hash: str = "",
    replace: bool = False,
) -> Dict[str, Any]:
    """Open a media URL (e.g. a Hydrus get_files/file URL) in the shared mpv player.

    Appends to the mpv playlist unless replace is True.
    """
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
    return _play_mpv_item(item, display_target=text, replace=replace)


def wants_replace(body: Dict[str, Any]) -> bool:
    """True when a /mpv/play request explicitly asks to replace the playlist."""
    if not isinstance(body, dict):
        return False
    value = body.get("replace")
    if isinstance(value, str):
        if value.strip().lower() in ("1", "true", "yes", "on"):
            return True
    elif value:
        return True
    return str(body.get("mode") or "").strip().lower() == "replace"
