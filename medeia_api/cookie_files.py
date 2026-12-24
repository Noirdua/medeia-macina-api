"""Named Netscape cookie files for yt-dlp, one per site."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


def cookies_dir() -> Path:
    try:
        import plugins.ytdlp as ytdlp_pkg

        plugin_dir = Path(ytdlp_pkg.__file__).resolve().parent
    except Exception:
        plugin_dir = Path(__file__).resolve().parent.parent / "plugins" / "ytdlp"
    path = plugin_dir / "cookies"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().lower()).strip("-._")
    return text[:80] or "cookies"


def _domains_from_netscape(text: str) -> List[str]:
    found: List[str] = []
    seen = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0].lstrip(".").lower()
        if domain and domain not in seen:
            seen.add(domain)
            found.append(domain)
    return found


def netscape_cookie_text(content: str) -> str:
    text = str(content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("Cookie file is empty.")
    if not _domains_from_netscape(text):
        raise ValueError("Cookie file is not a Netscape cookies.txt. Export cookies as Netscape format.")
    if not text.startswith("#"):
        text = "# Netscape HTTP Cookie File\n" + text
    return text + "\n"


def cookiefile_has_login(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return False
    names = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split("\t")
        if len(parts) >= 6:
            names.add(parts[5])
    return bool(names.intersection({"SID", "HSID", "SSID", "LOGIN_INFO", "__Secure-1PSID", "__Secure-1PAPISID", "SAPISID"}))


def list_cookie_files() -> List[Dict[str, Any]]:
    root = cookies_dir()
    rows: List[Dict[str, Any]] = []
    for path in sorted(root.glob("*.txt")):
        meta_path = path.with_suffix(".json")
        meta: Dict[str, Any] = {}
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}
        sites = meta.get("sites") if isinstance(meta.get("sites"), list) else []
        rows.append({
            "id": path.stem,
            "name": str(meta.get("name") or path.stem),
            "sites": [str(item) for item in sites if str(item).strip()],
            "bytes": path.stat().st_size,
            "signed_in": cookiefile_has_login(path),
        })
    return rows


def save_cookie_file(name: str, sites: List[str], content: str) -> Dict[str, Any]:
    text = netscape_cookie_text(content)
    detected = _domains_from_netscape(text)
    clean_sites = []
    for item in list(sites or []) + detected:
        site = str(item or "").strip().lower().lstrip(".")
        if site and site not in clean_sites:
            clean_sites.append(site)
    label = str(name or "").strip() or (clean_sites[0] if clean_sites else "cookies")
    file_id = _slug(label)
    root = cookies_dir()
    path = root / f"{file_id}.txt"
    path.write_text(text, encoding="utf-8")
    meta = {"name": label, "sites": clean_sites}
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {"id": file_id, "name": label, "sites": clean_sites, "bytes": path.stat().st_size}


def delete_cookie_file(file_id: str) -> bool:
    slug = _slug(file_id)
    root = cookies_dir()
    removed = False
    for suffix in (".txt", ".json"):
        path = root / f"{slug}{suffix}"
        if path.is_file():
            path.unlink()
            removed = True
    return removed


def cookiefile_for_url(url: str) -> Optional[Path]:
    host = ""
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    best: Optional[Path] = None
    best_len = -1
    for row in list_cookie_files():
        sites = [str(site).lower().lstrip(".") for site in row.get("sites") or []]
        for site in sites:
            if host in {"youtu.be", "youtube.com", "music.youtube.com"} and site in {"youtu.be", "youtube.com", "music.youtube.com"}:
                if len(site) > best_len:
                    best = cookies_dir() / f"{row['id']}.txt"
                    best_len = len(site)
                continue
            if host == site or (site and host.endswith("." + site)):
                if len(site) > best_len:
                    best = cookies_dir() / f"{row['id']}.txt"
                    best_len = len(site)
    if best is not None and best.is_file():
        return best
    return None
