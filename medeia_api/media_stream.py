"""Stream media to a client device for "Play with mpv" on phones/other computers.

The mpv plugin builds client links that point at ``/media/stream/<filename>``.
Local files are served from the allowed media folders (same rules as ``/file``);
remote items (Hydrus ``get_files/file`` URLs, direct media URLs) are proxied with
Range support so the client only needs to reach the Medeia API, and Hydrus API
keys stay on the server.
"""

from __future__ import annotations

import ipaddress
import mimetypes
import socket
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

STREAM_PREFIX = "/media/stream"


def is_stream_path(path: str) -> bool:
    return path == STREAM_PREFIX or path.startswith(STREAM_PREFIX + "/")


def filename_from_path(path: str) -> str:
    if not path.startswith(STREAM_PREFIX + "/"):
        return ""
    return unquote(path[len(STREAM_PREFIX) + 1:]).strip()


def _hydrus_configs():
    try:
        from SYS.config import load_config

        block = (load_config().get("plugin") or {}).get("hydrusnetwork") or {}
    except Exception:
        return []
    if not isinstance(block, dict):
        return []
    return [(str(name).strip().lower(), cfg) for name, cfg in block.items() if isinstance(cfg, dict)]


def _cfg_key(cfg: Dict[str, Any]) -> str:
    return str(cfg.get("API") or cfg.get("api_key") or cfg.get("api") or "").strip()


def _origin(parsed) -> Tuple[str, str, int]:
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    return scheme, host, port


def _is_loopback_name(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _matching_hydrus(url: str, instance: str = "") -> Optional[Dict[str, Any]]:
    """Return the configured Hydrus instance only when this URL is its file endpoint."""
    try:
        parsed = urlparse(url)
        target = _origin(parsed)
        matches = []
        for name, cfg in _hydrus_configs():
            base = str(cfg.get("URL") or cfg.get("url") or "").strip().rstrip("/")
            if not base:
                continue
            configured = urlparse(base)
            origin = _origin(configured)
            if origin[0] not in ("http", "https") or not origin[1]:
                continue
            same_origin = target == origin
            # Some stored file URLs use another loopback alias for the same port.
            loopback_alias = (
                target[0] == origin[0]
                and target[2] == origin[2]
                and _is_loopback_name(target[1])
                and _is_loopback_name(origin[1])
            )
            expected_path = configured.path.rstrip("/") + "/get_files/file"
            if (same_origin or loopback_alias) and parsed.path == expected_path:
                if instance and name == str(instance).strip().lower():
                    return cfg
                matches.append(cfg)
        return matches[0] if matches else None
    except (ValueError, TypeError):
        return None


def _hydrus_headers(url: str, instance: str, file_hash: str) -> Dict[str, str]:
    """Hydrus access key header, sent only to the configured Hydrus file endpoint."""
    cfg = _matching_hydrus(url, instance)
    if cfg is not None and _cfg_key(cfg):
        return {"Hydrus-Client-API-Access-Key": _cfg_key(cfg)}
    return {}


def _blocked_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None and _blocked_address(str(ip.sixtofour)):
            return True
        elif ip.teredo is not None:
            if any(_blocked_address(str(part)) for part in ip.teredo):
                return True
    return bool(
        ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or (isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("0.0.0.0/8"))
    )


class ProxyTargetError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _check_proxy_target(url: str) -> None:
    try:
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in url) or "\\" in url:
            raise ValueError("invalid characters")
        parsed = urlparse(url)
        scheme, host, port = _origin(parsed)
        if scheme not in ("http", "https") or not parsed.netloc or not host:
            raise ProxyTargetError("Only http(s) media URLs can be streamed.")
        if parsed.username is not None or parsed.password is not None:
            raise ProxyTargetError("Media URLs containing credentials cannot be streamed.")
        if not 0 < port <= 65535:
            raise ValueError("invalid port")
    except ProxyTargetError:
        raise
    except ValueError as exc:
        raise ProxyTargetError("Invalid media URL.") from exc

    if _matching_hydrus(url) is not None:
        return
    if host == "localhost" or host.endswith(".localhost"):
        raise ProxyTargetError("Local network targets must be a configured Hydrus instance.")
    try:
        addresses = {str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError) as exc:
        try:
            literal_blocked = _blocked_address(host)
        except ValueError:
            literal_blocked = False
        if literal_blocked:
            raise ProxyTargetError("Local network targets must be a configured Hydrus instance.") from exc
        raise ProxyTargetError("Could not resolve the media source.", 502) from exc
    if not addresses:
        raise ProxyTargetError("Could not resolve the media source.", 502)
    try:
        blocked = any(_blocked_address(address) for address in addresses)
    except ValueError as exc:
        raise ProxyTargetError("Invalid media source address.") from exc
    if blocked:
        raise ProxyTargetError("Local network targets must be a configured Hydrus instance.")


def _url_allowed(url: str) -> Tuple[bool, str]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False, "Invalid media URL."
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False, "Only http(s) media URLs can be streamed."
    try:
        from medeia_api.media_playback import is_mpv_media_url
    except Exception:
        return False, "Media playback helpers unavailable."
    if not is_mpv_media_url(url):
        return False, "URL is not an mpv-compatible media URL."
    return True, ""


def serve_media_stream(handler: Any, path: str, query: str, *, head_only: bool = False) -> None:
    params = parse_qs(query or "")
    raw_path = str((params.get("path") or [""])[0]).strip()
    raw_url = str((params.get("url") or [""])[0]).strip()
    instance = str((params.get("instance") or [""])[0]).strip()
    file_hash = str((params.get("hash") or [""])[0]).strip().lower()
    filename = filename_from_path(path)
    range_header = str(handler.headers.get("Range") or "").strip()

    if raw_path:
        from medeia_api.file_access import resolve_view_file
        from medeia_api.media_playback import is_mpv_media_file

        target = resolve_view_file(raw_path)
        if target is None:
            handler._send(404, {"ok": False, "error": "File not found or outside allowed media folders."})
            return
        if not is_mpv_media_file(target):
            handler._send(400, {"ok": False, "error": "Not an mpv-compatible media file."})
            return
        _serve_local(handler, target, filename or target.name, range_header, head_only=head_only)
        return

    if raw_url:
        ok, error = _url_allowed(raw_url)
        if not ok:
            handler._send(400, {"ok": False, "error": error})
            return
        _proxy_remote(
            handler,
            raw_url,
            instance=instance,
            file_hash=file_hash,
            filename=filename,
            range_header=range_header,
            head_only=head_only,
        )
        return

    handler._send(400, {"ok": False, "error": "Stream request needs a path or url."})


def _content_type_for(name: str, upstream: str = "") -> str:
    upstream = str(upstream or "").split(";", 1)[0].strip()
    if upstream and upstream != "application/octet-stream":
        return upstream
    guessed = mimetypes.guess_type(name or "")[0]
    return guessed or upstream or "application/octet-stream"


def _disposition(filename: str) -> str:
    from urllib.parse import quote

    name = str(filename or "media")
    safe = name.encode("ascii", "replace").decode("ascii").replace('"', "").replace("\r", "").replace("\n", "")
    return f"inline; filename=\"{safe}\"; filename*=UTF-8''{quote(name, safe='')}"


def _parse_range(range_header: str, size: int) -> Tuple[int, int, bool]:
    start, end, partial = 0, max(0, size - 1), False
    if range_header.lower().startswith("bytes=") and size > 0:
        spec = range_header[6:].split(",", 1)[0].strip()
        try:
            if spec.startswith("-"):
                suffix = int(spec[1:])
                if suffix > 0:
                    start, end, partial = max(0, size - suffix), size - 1, True
            elif "-" in spec:
                first, last = spec.split("-", 1)
                start = int(first) if first.strip() else 0
                end = int(last) if last.strip() else size - 1
                end = min(end, size - 1)
                partial = start <= end and start < size
        except Exception:
            partial = False
    if not partial:
        start, end = 0, max(0, size - 1)
    return start, end, partial


def _serve_local(handler: Any, target: Path, filename: str, range_header: str, *, head_only: bool) -> None:
    size = target.stat().st_size
    start, end, partial = _parse_range(range_header, size)
    length = max(0, end - start + 1) if size > 0 else 0
    handler.close_connection = True
    handler.send_response(206 if partial else 200)
    handler.send_header("Content-Type", _content_type_for(filename or target.name))
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    if partial:
        handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
    handler.send_header("Content-Disposition", _disposition(filename or target.name))
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Cache-Control", "no-store")
    handler._send_cors_headers(headers="content-type, x-medeia-token, range")
    handler.end_headers()
    if head_only or length <= 0:
        return
    try:
        with open(target, "rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(262144, remaining))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return


def _proxy_remote(
    handler: Any,
    url: str,
    *,
    instance: str,
    file_hash: str,
    filename: str,
    range_header: str,
    head_only: bool,
) -> None:
    import requests

    headers = {"User-Agent": "Medeia-Macina media stream/1.0", "Accept-Encoding": "identity"}
    if (urlparse(url).path or "").lower().endswith("/get_files/file"):
        headers.update(_hydrus_headers(url, instance, file_hash))
    if range_header:
        headers["Range"] = range_header
    session = requests.Session()
    try:
        current = url
        for hop in range(6):
            _check_proxy_target(current)
            hop_headers = dict(headers)
            if hop:
                hop_headers.pop("Hydrus-Client-API-Access-Key", None)
                hop_headers.update(_hydrus_headers(current, instance, file_hash))
            upstream = session.get(
                current, headers=hop_headers, stream=True, timeout=(15.0, 60.0), allow_redirects=False
            )
            if upstream.status_code in (301, 302, 303, 307, 308) and upstream.headers.get("Location"):
                location = upstream.headers["Location"]
                upstream.close()
                current = urljoin(current, location)
                continue
            if _matching_hydrus(current) is None:
                try:
                    raw = upstream.raw
                    connection = getattr(raw, "_connection", None)
                    sock = getattr(connection, "sock", None)
                    if sock is None:
                        fp = getattr(getattr(raw, "_fp", None), "fp", None)
                        sock = getattr(getattr(fp, "raw", None), "_sock", None)
                    peer = sock.getpeername()[0] if sock is not None else None
                    if peer and _blocked_address(str(peer)):
                        raise ProxyTargetError("Local network targets must be a configured Hydrus instance.")
                except ProxyTargetError:
                    upstream.close()
                    raise
                except (OSError, ValueError, TypeError):
                    pass
            break
        else:
            raise ProxyTargetError("Media source redirected too many times.", 502)
    except ProxyTargetError as exc:
        session.close()
        handler._send(exc.status, {"ok": False, "error": str(exc)})
        return
    except Exception as exc:
        session.close()
        handler._send(502, {"ok": False, "error": f"Could not fetch media: {exc}"})
        return
    try:
        if upstream.status_code not in (200, 206):
            code = upstream.status_code
            handler._send(code if 400 <= code < 500 and code not in (401, 403) else 502, {
                "ok": False,
                "error": f"Media source returned HTTP {code}.",
            })
            return
        status = 206 if upstream.status_code == 206 else 200
        handler.close_connection = True
        handler.send_response(status)
        handler.send_header("Content-Type", _content_type_for(filename, upstream.headers.get("Content-Type", "")))
        for name in ("Content-Length", "Content-Range"):
            value = upstream.headers.get(name)
            if value:
                handler.send_header(name, value)
        handler.send_header("Accept-Ranges", upstream.headers.get("Accept-Ranges") or "bytes")
        handler.send_header("Content-Disposition", _disposition(filename or Path(urlparse(url).path).name or "media"))
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.send_header("Cache-Control", "no-store")
        handler._send_cors_headers(headers="content-type, x-medeia-token, range")
        handler.end_headers()
        if head_only:
            return
        try:
            for chunk in upstream.iter_content(chunk_size=262144):
                if chunk:
                    handler.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
    finally:
        upstream.close()
        session.close()
