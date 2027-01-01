"""Redirect details links on the API origin to the separately served GUI."""
from __future__ import annotations

import html
import re
import threading
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

_LOCK = threading.Lock()
_SEEN: Dict[str, str] = {}
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def normalize_gui(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw or any(ord(c) < 32 or ord(c) == 127 for c in raw) or "\\" in raw:
        return ""
    try:
        p = urlsplit(raw)
        if p.scheme.lower() not in {"http", "https"} or not p.hostname:
            return ""
        if p.username is not None or p.password is not None:
            return ""
        _ = p.port
        path = p.path or "/"
        if not path.endswith("/"):
            if path.rsplit("/", 1)[-1].lower() in {"index.html", "index.htm"}:
                path = path.rsplit("/", 1)[0] + "/"
            else:
                path += "/"
        return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, "", ""))
    except (ValueError, TypeError):
        return ""


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _authority(url: str) -> str:
    try:
        p = urlsplit(url)
        scheme = p.scheme.lower()
        port = p.port or (443 if scheme == "https" else 80)
        return f"{scheme}://{p.hostname}:{port}"
    except ValueError:
        return ""


def _same_host(a: str, b: str) -> bool:
    return bool(a and b) and (a == b or (a in _LOOPBACK and b in _LOOPBACK))


def request_url(host_header: str, secure: bool = False) -> str:
    return normalize_gui(("https" if secure else "http") + "://" + str(host_header or "localhost"))


def remember_gui(value: Any, current: str, allowed: Callable[[str], bool]) -> None:
    gui = normalize_gui(value)
    if not gui:
        return
    p = urlsplit(gui)
    origin = f"{p.scheme}://{p.netloc}"
    if current and _authority(gui) == _authority(current) and p.path in {"", "/"}:
        return
    try:
        if not allowed(origin):
            return
    except Exception:
        return
    with _LOCK:
        # A later Origin header has no path; keep a previously learned subpath.
        if p.path in {"", "/"}:
            existing = _SEEN.pop(origin, None)
            if existing:
                gui = existing
        else:
            _SEEN.pop(origin, None)
        _SEEN[origin] = gui
        while len(_SEEN) > 20:
            _SEEN.pop(next(iter(_SEEN)))


def clear_seen() -> None:
    with _LOCK:
        _SEEN.clear()


def _adapt_loopback(gui: str, current: str) -> str:
    """A configured localhost GUI should use the LAN host when opened remotely."""
    if not gui or not current:
        return gui
    p = urlsplit(gui)
    c = urlsplit(current)
    host = (p.hostname or "").lower()
    current_host = (c.hostname or "").lower()
    if host in _LOOPBACK and current_host and current_host not in _LOOPBACK:
        netloc = f"[{current_host}]" if ":" in current_host else current_host
        if p.port:
            netloc += f":{p.port}"
        return urlunsplit((p.scheme, netloc, p.path, "", ""))
    return gui


def resolve_gui(settings: Dict[str, Any], current: str, referer: str = "") -> str:
    current_host = _host(current)

    def usable(value: Any) -> str:
        gui = normalize_gui(value)
        if not gui:
            return ""
        if _authority(gui) == _authority(current) and urlsplit(gui).path in {"", "/"}:
            return ""
        return gui

    configured = usable(settings.get("gui_url") or settings.get("gui_origin"))
    with _LOCK:
        seen = list(reversed(list(_SEEN.values())))

    if configured:
        # Respect an explicitly configured host, except localhost for remote devices.
        if _host(configured) in _LOOPBACK and current_host not in _LOOPBACK:
            for item in seen:
                if usable(item) and _same_host(_host(item), current_host):
                    return item
            return _adapt_loopback(configured, current)
        # If the same device uses both localhost and LAN, choose a learned GUI
        # address only when the configured address is itself loopback.
        return configured

    allowed = [g for g in (usable(x) for x in (settings.get("allowed_origins") or ())) if g]

    ref = usable(referer)
    if ref:
        ref_origin = _authority(ref)
        for item in [*allowed, *seen]:
            if _authority(item) == ref_origin:
                return item

    for item in seen:
        item = usable(item)
        if item and _same_host(_host(item), current_host):
            return item

    for item in allowed:
        if _same_host(_host(item), current_host):
            return item

    # A configured allowlist with a single GUI is also an explicit destination.
    if len(allowed) == 1:
        return _adapt_loopback(allowed[0], current)

    return ""


def details_response(
    query: str,
    settings: Dict[str, Any],
    host_header: str,
    referer: str = "",
    secure: bool = False,
) -> Optional[Tuple[int, str]]:
    params = parse_qs(query, keep_blank_values=True)
    if "details" not in params:
        return None
    current = request_url(host_header, secure)
    clip_hash = (params.get("details") or [""])[0].strip().lower()
    instance = (params.get("instance") or params.get("store") or [""])[0].strip()
    valid = bool(re.fullmatch(r"[0-9a-f]{64}", clip_hash))
    suffix = ""
    if valid:
        out = {"details": clip_hash}
        if instance:
            out["instance"] = instance
        suffix = "?" + urlencode(out)

    gui = resolve_gui(settings, current, referer)
    if gui and valid:
        return 302, gui + suffix

    if not gui:
        try:
            p = urlsplit(current)
            host = p.hostname or "localhost"
            netloc = f"[{host}]" if ":" in host else host
            suggested = f"http://{netloc}:5174/"
        except ValueError:
            suggested = "http://localhost:5174/"
        link = suggested + suffix
        link_html = f'<p><a class="button" href="{html.escape(link, quote=True)}">Open the Medeia GUI on port 5174</a></p>'
        options = []
        for item in settings.get("allowed_origins") or ():
            g = normalize_gui(item)
            if g and g != suggested:
                options.append(f'<li><a href="{html.escape(g + suffix, quote=True)}">{html.escape(g)}</a></li>')
        if options:
            link_html += "<ul>" + "".join(options) + "</ul>"
        message = "This address belongs to the Medeia API. File details are shown in the Medeia GUI."
    else:
        link_html = f'<p><a class="button" href="{html.escape(gui, quote=True)}">Open the Medeia GUI</a></p>'
        message = "This details link is invalid. Open the Medeia GUI and choose the file there."

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Open file details - Medeia</title>
<style>
body{{margin:0;background:#111318;color:#eef0f4;font-family:system-ui,sans-serif;line-height:1.5}}
main{{max-width:32rem;margin:0 auto;padding:2rem 1rem;overflow-wrap:anywhere}}
a{{color:#a9c7ff}}.button{{display:inline-block;padding:.7rem 1rem;border:1px solid #8aa9dc;border-radius:.5rem;text-decoration:none}}
code{{font-size:.95em}}
</style></head>
<body><main><h1>Open file details</h1><p>{message}</p>{link_html}
<p>To redirect these links automatically, set <code>MEDEIA_GUI_URL</code> to your GUI address and restart the API.</p>
</main></body></html>"""
    return (404 if valid else 400), page
