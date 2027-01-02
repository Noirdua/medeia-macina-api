from __future__ import annotations

import http.client
import hmac
import ipaddress
import json
import logging
import os
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

from . import API_CONFIG_SCHEMA, __version__
from .row_helpers import (
    _action_label,
    _hydrus_session_url,
    _plugin_for_store,
    _plugin_profile,
    _raw_url_items,
    _row_action,
    _row_is_browsable,
    _row_plugin,
    _strip_url_keys,
    _url_list,
)
from .config_api import (
    _api_config_entry,
    _apply_plugin_source_fields,
    _config_case_get,
    _config_case_set,
    _json_schema,
    _plugin_config_block,
    _plugin_config_entry,
    _plugin_config_names,
    _plugin_install_update,
    _plugin_install_worker,
    _save_api_config,
    _schema_field_is_secret,
    _test_api_plugin_config,
    available_plugin_catalog,
    plugin_auth_action,
    plugin_config_catalog,
    plugin_install_status,
    plugin_tools_catalog,
    plugin_source_info,
    save_plugin_config,
    run_plugin_tool,
    save_plugin_source,
    start_plugin_install,
    test_plugin_config,
    uninstall_plugins_action,
    update_api_token,
    upload_target_fields,
)
from .file_access import _allowed_media_roots, resolve_view_file
from .table_details import _detail_payload, _details_from_metadata
from .probe import (
    _DIRECT_FILE_EXT_KINDS,
    _attach_probe_duplicate_check,
    _format_rows,
    _normalize_probe_result,
    _probe_direct_file_info,
    _probe_duplicate_check,
    _probe_playwright_available,
    probe,
)
from .job_logs import (
    JobLogStream as _JobLogStream,
    clean_job_logs as _clean_job_logs,
    tail_log_line as _tail_log_line,
)
from .media_playback import (
    _MPV_MEDIA_EXTENSIONS,
    is_mpv_media_file,
    is_mpv_media_url,
    play_mpv_file,
    play_mpv_url,
    wants_replace as wants_mpv_replace,
)
from .runtime import PACKAGE_ROOT, ensure_core_path, workspace_root

ensure_core_path()

try:
    import httpx as _httpx_runtime_probe  # noqa: F401
except ImportError:
    try:
        from SYS.optional_deps import ensure_core_runtime_requirements

        ensure_core_runtime_requirements(("httpx", "requests"))
    except Exception:
        pass

_SERVER: Optional[ThreadingHTTPServer] = None
_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_LATEST_JOB_ID = ""
_JOB_NUMBER_COUNTER = 0
_JOBS_LOCK = threading.Lock()
_JOB_RUN_LOCK = threading.RLock()
_MAX_JSON_BODY_BYTES = 16 * 1024 * 1024
_PIPELINE_EXECUTOR: Any = None
_PIPELINE_LOCK = threading.Lock()
_SHARED_PIPELINE_STATE: Any = None
_PIPELINE_STATE_LOCK = threading.Lock()
_DIALOG_LOCK = threading.Lock()
_LAST_PICK_DIR = ""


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
    host = str(block.get("host") or os.environ.get("MEDEIA_API_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(block.get("port") or os.environ.get("MEDEIA_API_PORT") or 8765)
    except (TypeError, ValueError):
        port = 8765
    raw_url = str(block.get("url") or block.get("api_url") or block.get("base_url") or os.environ.get("MEDEIA_API_URL") or "").strip()
    normalized_url = ""
    if raw_url:
        try:
            from urllib.parse import urlparse, urlunparse

            candidate = raw_url if "://" in raw_url else f"http://{raw_url}"
            parsed = urlparse(candidate)
            if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
                normalized_url = urlunparse((
                    parsed.scheme.lower(),
                    parsed.netloc,
                    (parsed.path or "").rstrip("/"),
                    "",
                    "",
                    "",
                ))
        except Exception:
            normalized_url = ""
    raw_origins = block.get("allowed_origins")
    allowed_origins: List[str] = []
    if isinstance(raw_origins, (list, tuple, set)):
        allowed_origins.extend(str(item or "").strip() for item in raw_origins)
    elif isinstance(raw_origins, str) and raw_origins.strip():
        allowed_origins.extend(part.strip() for part in raw_origins.split(","))
    gui_origin = str(block.get("gui_origin") or "").strip()
    if gui_origin:
        allowed_origins.append(gui_origin)
    env_origins = str(os.environ.get("MEDEIA_API_ALLOWED_ORIGINS") or "").strip()
    if env_origins:
        allowed_origins.extend(part.strip() for part in env_origins.split(","))
    allowed_origins = [origin.rstrip("/") for origin in allowed_origins if origin]

    raw_hosts = block.get("allowed_hosts")
    allowed_hosts: List[str] = []
    if isinstance(raw_hosts, (list, tuple, set)):
        allowed_hosts.extend(str(item or "").strip() for item in raw_hosts)
    elif isinstance(raw_hosts, str) and raw_hosts.strip():
        allowed_hosts.extend(part.strip() for part in raw_hosts.split(","))
    env_hosts = str(os.environ.get("MEDEIA_API_ALLOWED_HOSTS") or "").strip()
    if env_hosts:
        allowed_hosts.extend(part.strip() for part in env_hosts.split(","))
    allowed_hosts = [item.lower().rstrip(".") for item in allowed_hosts if item]

    return {
        "enabled": True,
        "host": host,
        "port": port,
        "token": str(block.get("token") or os.environ.get("MEDEIA_API_TOKEN") or "").strip(),
        "url": normalized_url,
        "allowed_origins": allowed_origins,
        "allowed_hosts": allowed_hosts,
        "gui_url": str(os.environ.get("MEDEIA_GUI_URL") or block.get("gui_url") or gui_origin or "").strip(),
    }


_DEPENDENCY_PACKAGES = (
    ("yt-dlp", "yt_dlp"),
    ("yt-dlp-ejs", "yt_dlp_ejs"),
    ("httpx", "httpx"),
    ("requests", "requests"),
    ("urllib3", "urllib3"),
    ("certifi", "certifi"),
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
    targets: Optional[Dict[str, str]] = None,
) -> None:
    from pathlib import Path
    from SYS import logger as sys_logger
    from SYS import pipeline_state as pipeline_state_mod
    from SYS.cli_syntax import tokenize_command

    job_state = pipeline_state_mod.PipelineState()
    job_state.background_job = True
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
        from SYS.config import default_store_plugin
        resolved_plugin = plugin_name or default_store_plugin()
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
                tokens = ["file", "-add", path, "-plugin", resolved_plugin]
                if instance_name:
                    tokens.extend(["-instance", instance_name])
                query_parts: List[str] = []
                for key, value in (targets or {}).items():
                    key_text = str(key or "").strip()
                    value_text = str(value or "").strip()
                    if not key_text or not value_text:
                        continue
                    if any(ch in value_text for ch in ' \t\r\n,"[]'):
                        value_text = '"' + value_text.replace('"', '') + '"'
                    query_parts.append(f"{key_text}:{value_text}")
                if query_parts:
                    tokens.extend(["-query", ",".join(query_parts)])
                if tags and instance_name:
                    tokens.extend(["|", "metadata", "-add", "-instance", instance_name, "-tag", ",".join(tags)])
                command = " ".join(_quote(tok) if any(ch in tok for ch in ' \t"|') else tok for tok in tokens)
                try:
                    payload = _execute_tokens_payload(tokens, command, use_current_state=True)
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
        _save_jobs_state()


def upload_commit(body: Dict[str, Any]) -> Dict[str, Any]:
    global _LATEST_JOB_ID, _JOB_NUMBER_COUNTER
    _ensure_jobs_loaded()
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
    from SYS.config import default_store_plugin
    _default_store = default_store_plugin()
    plugin_name = str(body.get("plugin") or _default_store).strip() or _default_store
    instance_name = str(body.get("instance") or "").strip()
    raw_targets = body.get("targets") if isinstance(body.get("targets"), dict) else {}
    targets: Dict[str, str] = {
        str(key).strip(): str(value).strip()
        for key, value in raw_targets.items()
        if str(key or "").strip() and str(value or "").strip()
    }
    try:
        field_specs = upload_target_fields(plugin_name, instance_name).get("fields") or []
    except Exception:
        field_specs = []
    for field in field_specs:
        if isinstance(field, dict) and field.get("required") and not targets.get(str(field.get("key") or "")):
            raise ValueError(f"{field.get('label') or field.get('key')} is required for {plugin_name} uploads.")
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
        if len(done_jobs) > _JOB_HISTORY_LIMIT:
            for key in sorted(done_jobs, key=lambda k: _JOBS[k].get("updated") or 0)[: len(done_jobs) - _JOB_HISTORY_LIMIT]:
                _JOBS.pop(key, None)
        _JOB_NUMBER_COUNTER += 1
        job["number"] = _JOB_NUMBER_COUNTER
        _JOBS[job_id] = job
        _LATEST_JOB_ID = job_id
    _save_jobs_state()
    thread = threading.Thread(
        target=_run_upload_job,
        args=(job_id, normalized_paths, plugin_name, instance_name, tags, targets),
        daemon=True,
        name=f"medeia-upload-{job_id}",
    )
    thread.start()
    return _job_snapshot(job_id) or {"ok": True, "job_id": job_id, "number": job["number"]}


def pick_local_path(body: Dict[str, Any]) -> Dict[str, Any]:
    global _LAST_PICK_DIR
    mode = str(body.get("mode") or "file").strip().lower()
    if mode not in {"file", "folder", "save"}:
        raise ValueError("Picker mode must be file, folder, or save.")
    title = str(
        body.get("title")
        or ("Select folder" if mode == "folder" else "Save file" if mode == "save" else "Select file")
    ).strip()
    default_name = str(body.get("default_name") or "").strip()
    default_ext = str(body.get("default_ext") or "").strip()
    initial_raw = str(body.get("initial") or "").strip()
    initial_dir = ""
    initial_file = default_name
    if initial_raw:
        try:
            candidate = Path(initial_raw).expanduser()
            if candidate.is_file():
                candidate = candidate.parent
            if candidate.is_dir():
                initial_dir = str(candidate)
            elif candidate.parent.is_dir():
                initial_dir = str(candidate.parent)
                if mode == "save":
                    initial_file = candidate.name or initial_file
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
                elif mode == "save":
                    selected = filedialog.asksaveasfilename(
                        parent=root,
                        title=title,
                        initialdir=initial_dir or None,
                        initialfile=initial_file or None,
                        defaultextension=default_ext or None,
                        filetypes=[("All files", "*.*")],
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


def _table_payload() -> Dict[str, Any]:
    from SYS.pipeline_state import get_last_result_items, get_last_result_table

    items = list(get_last_result_items() or [])
    stored_items: List[Any] = []
    table = get_last_result_table()
    columns: List[str] = []
    rows: List[List[str]] = []
    actions: List[Dict[str, Any]] = []
    row_plugins: List[str] = []
    row_sources: List[Dict[str, str]] = []
    title = ""
    if table is None:
        return {
            "title": "",
            "columns": columns,
            "rows": rows,
            "actions": actions,
            "total": 0,
            "limit": 0,
            "offset": 0,
            "details": {"capabilities": {"tags": False, "select": "command"}},
            "bulk": {"tags": False, "urls": False},
        }
    title = str(getattr(table, "title", "") or "")
    total: Optional[int] = None
    limit_val: Optional[int] = None
    offset_val: int = 0
    try:
        get_table_metadata = getattr(table, "get_table_metadata", None)
        meta = get_table_metadata() if callable(get_table_metadata) else {}
        if isinstance(meta, dict):
            raw_total = meta.get("total_results")
            if isinstance(raw_total, (int, float)):
                total = max(0, int(raw_total))
            raw_limit = meta.get("limit")
            if isinstance(raw_limit, (int, float)) and int(raw_limit) > 0:
                limit_val = int(raw_limit)
            raw_offset = meta.get("offset")
            if isinstance(raw_offset, (int, float)):
                offset_val = max(0, int(raw_offset))
    except Exception:
        total = None
        limit_val = None
        offset_val = 0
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
        row_instance = ""
        for pair in pairs:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            label = str(pair[0]).strip().lower()
            if label == "plugin" and not row_plugin:
                row_plugin = str(pair[1]).strip()
            elif label in {"instance", "store"} and not row_instance:
                row_instance = str(pair[1]).strip()
        fallback_item = items[index - 1] if index - 1 < len(items) else None
        actions.append(_row_action(table, row, index, fallback_item))
        payload = getattr(row, "payload", None)
        if payload is None and index - 1 < len(items):
            payload = items[index - 1]
        stored_items.append(payload)
        try:
            item_meta = payload if isinstance(payload, dict) else {}
            if not isinstance(item_meta, dict):
                item_meta = {}
            full_meta = getattr(payload, "full_metadata", None)
            if not isinstance(full_meta, dict):
                full_meta = item_meta.get("full_metadata") if isinstance(item_meta.get("full_metadata"), dict) else {}
            if not row_plugin:
                row_plugin = str(
                    getattr(payload, "table", None)
                    or item_meta.get("table")
                    or full_meta.get("provider")
                    or full_meta.get("plugin")
                    or ""
                ).strip()
            if not row_instance:
                row_instance = str(
                    getattr(payload, "store", None)
                    or item_meta.get("store")
                    or item_meta.get("instance")
                    or full_meta.get("store")
                    or full_meta.get("instance")
                    or ""
                ).strip()
        except Exception:
            pass
        row_plugins.append(row_plugin)
        row_sources.append({"plugin": row_plugin, "instance": row_instance})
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
        "total": total if total is not None else len(rows),
        "limit": limit_val if limit_val is not None else len(rows),
        "offset": offset_val,
        "details": details,
        "bulk": {"tags": bulk_tags, "urls": bulk_urls, "delete": bulk_delete},
        "row_sources": row_sources,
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


def _plugin_query_fields(name: str, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    try:
        from PluginCore.registry import plugin_query_field_map

        mapping = plugin_query_field_map(name, config) or {}
    except Exception:
        return []
    try:
        from PluginCore.registry import REGISTRY
        info = REGISTRY.get(str(name or "").strip().lower())
        allowed = getattr(info.plugin_class, "SEARCH_QUERY_FIELD_KEYS", None) if info is not None else None
        if allowed is not None:
            allowed_set = {str(key).strip().lower() for key in allowed}
            mapping = {
                key: value for key, value in mapping.items()
                if str(key).strip().lower() in allowed_set
            }
    except Exception:
        pass
    fields = []
    for key, choices in sorted(mapping.items(), key=lambda item: str(item[0]).lower()):
        if not isinstance(choices, (list, tuple)):
            choices = []
        fields.append({
            "key": str(key),
            "choices": [str(choice) for choice in choices if str(choice or "").strip()],
        })
    return fields


def _plugin_http_routes(plugin_name: str, cls: Any) -> List[Dict[str, str]]:
    """Return normalized HTTP route descriptors declared on a plugin class."""
    routes = getattr(cls, "HTTP_ROUTES", None)
    if not isinstance(routes, dict) or not routes:
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    for raw_key in routes.keys():
        key = str(raw_key or "").strip()
        if not key:
            continue
        parts = key.split(None, 1)
        if len(parts) == 2:
            method = parts[0].strip().upper()
            raw_sub = parts[1].strip()
        else:
            method = "ANY"
            raw_sub = key
        stripped = raw_sub.lstrip("/")
        subpath = "/" + stripped if stripped else "/"
        full_path = f"/plugin/{plugin_name}{subpath}" if subpath != "/" else f"/plugin/{plugin_name}/"
        dedup = (method, full_path)
        if dedup in seen:
            continue
        seen.add(dedup)
        out.append({"method": method, "subpath": subpath, "path": full_path})
    out.sort(key=lambda item: (item["path"], item["method"]))
    return out


def _plugin_catalog_label(cls: Any, name: str) -> str:
    """Display label for /catalog: optional PLUGIN_LABEL, else PLUGIN_DESCRIPTION, else name."""
    for attr in ("PLUGIN_LABEL", "PLUGIN_DESCRIPTION"):
        try:
            value = getattr(cls, attr, "")
        except Exception:
            value = ""
        if isinstance(value, str) and value.strip():
            return value
    return name


def catalog(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from PluginCore.registry import REGISTRY
    from SYS.config import default_store_plugin, load_config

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
        configured = False
        missing_deps = False
        try:
            missing_fn = getattr(cls, "missing_plugin_depends", None)
            missing_deps = bool(missing_fn()) if callable(missing_fn) else False
        except Exception:
            missing_deps = False
        try:
            plugin_obj = cls(config)
            validate_fn = getattr(plugin_obj, "validate", None)
            configured = bool(validate_fn()) if callable(validate_fn) else True
        except Exception:
            configured = False
        plugins.append({
            "name": name,
            "label": _plugin_catalog_label(cls, name),
            "cmdlets": sorted(getattr(info, "supported_cmdlets", []) or []),
            "instances": _plugin_instances(config, name),
            "query_fields": _plugin_query_fields(name, config),
            "supports_tags": bool(_plugin_profile(name).get("tags")),
            "supports_upload": "add-file" in set(getattr(info, "supported_cmdlets", []) or []),
            "supports_search": "search-file" in set(getattr(info, "supported_cmdlets", []) or []),
            "configured": configured,
            "available": bool(configured and not missing_deps),
            "http_routes": _plugin_http_routes(name, cls),
        })
    plugins.sort(key=lambda item: item["name"])
    commands: List[Dict[str, Any]] = []
    try:
        from cmdnat.help import build_command_catalog

        commands = build_command_catalog()
    except Exception:
        commands = []
    return {
        "ok": True,
        "default_store": default_store_plugin(config),
        "actions": list(_ACTIONS),
        "plugins": plugins,
        "commands": commands,
    }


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
        from SYS.config import default_store_plugin
        command += " -plugin " + (plugin or default_store_plugin())
    if instance:
        command += " -instance " + _quote(instance)
    return command


def run_search_command(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.cli_syntax import tokenize_command

    command = str(body.get("command") or "").strip()
    if not command:
        raise ValueError("Search command is required.")
    tokens = tokenize_command(command)
    if not tokens:
        raise ValueError("Search command is required.")
    lowered = [str(token).strip().lower() for token in tokens]
    is_search = "search-file" in lowered or (
        "-search" in lowered and lowered[0].lstrip(".") in {"file"}
    )
    if not is_search or any(str(token) == "|" for token in tokens):
        raise ValueError("Only search commands can be run from the search endpoint.")
    return _execute_tokens_payload(tokens, command)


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
    preserve_navigation: bool = False,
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
        result_message = str(result.get("message") or "").strip()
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
                "message": result_message or ("No results found." if _is_search_command(tokens) else ""),
            }
        else:
            payload = {
                "ok": code == 0,
                "code": code,
                "command": command_text,
                "error": str(result.get("error") or ""),
                **_table_payload(),
            }
            if result_message:
                payload["message"] = result_message
        if not payload["ok"] and not payload["error"]:
            payload["error"] = f"Command failed ({code})"
        return payload

    def _execute_preserving_navigation() -> Dict[str, Any]:
        if not preserve_navigation:
            return _execute_once()
        from SYS.pipeline_state import restore_result_navigation, snapshot_result_navigation

        navigation = snapshot_result_navigation()
        try:
            return _execute_once()
        finally:
            restore_result_navigation(navigation)

    if use_current_state:
        return _execute_preserving_navigation()
    with _JOB_RUN_LOCK:
        with _pipeline_context():
            return _execute_preserving_navigation()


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
        "last_result_message",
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


_JOBS_LOADED = False
_JOB_HISTORY_LIMIT = 100


def _json_safe(value: Any, depth: int = 0) -> Any:
    if depth > 12:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            if str(key).startswith("_"):
                continue
            try:
                result[str(key)] = _json_safe(item, depth + 1)
            except Exception:
                continue
        return result
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item, depth + 1) for item in list(value)[:500]]
    try:
        return str(value)
    except Exception:
        return None


def _job_for_storage(job: Dict[str, Any]) -> Dict[str, Any]:
    keys = (
        "id", "number", "status", "command", "error", "percent", "status_text",
        "stages", "transfers", "downloaded_files", "partial_failure",
        "events", "event_seq", "result", "logs",
        "created", "updated", "started", "finished",
    )
    stored: Dict[str, Any] = {}
    for key in keys:
        if key in job:
            stored[key] = _json_safe(job.get(key))
    logs = stored.get("logs")
    if isinstance(logs, str) and len(logs) > 200_000:
        stored["logs"] = logs[-200_000:]
    events = stored.get("events")
    if isinstance(events, list) and len(events) > 200:
        stored["events"] = events[-200:]
    return stored


def _save_jobs_state() -> None:
    try:
        from . import jobs_store
    except Exception:
        return
    with _JOBS_LOCK:
        stored_jobs = [_job_for_storage(job) for job in _JOBS.values()]
        payload = {
            "version": 1,
            "counter": int(_JOB_NUMBER_COUNTER or 0),
            "latest": str(_LATEST_JOB_ID or ""),
            "saved_at": time.time(),
            "jobs": stored_jobs,
        }
    jobs_store.save_jobs_history(payload)


def _ensure_jobs_loaded() -> None:
    global _JOBS_LOADED, _JOB_NUMBER_COUNTER, _LATEST_JOB_ID
    if _JOBS_LOADED:
        return
    _JOBS_LOADED = True
    try:
        from . import jobs_store

        state = jobs_store.load_jobs_history()
    except Exception:
        state = {}
    if not isinstance(state, dict):
        return
    stored_jobs = state.get("jobs")
    if not isinstance(stored_jobs, list):
        stored_jobs = []
    changed = False
    max_number = 0
    latest_id = str(state.get("latest") or "")
    now = time.time()
    with _JOBS_LOCK:
        for raw in stored_jobs:
            if not isinstance(raw, dict):
                continue
            job_id = str(raw.get("id") or "").strip()
            if not job_id:
                continue
            job = dict(raw)
            job["id"] = job_id
            job.pop("log_stream", None)
            try:
                max_number = max(max_number, int(job.get("number") or 0))
            except Exception:
                pass
            status = str(job.get("status") or "failed").strip().lower()
            if status in {"queued", "running"}:
                job["status"] = "failed"
                job["error"] = "API restarted before this job finished."
                job["status_text"] = "Interrupted by API restart"
                job["updated"] = now
                job["finished"] = job.get("finished") or now
                for stage in job.get("stages") or []:
                    if isinstance(stage, dict) and stage.get("state") in {"queued", "running"}:
                        stage["state"] = "failed"
                        stage["status"] = "Interrupted"
                changed = True
            _JOBS[job_id] = job
        try:
            stored_counter = int(state.get("counter") or 0)
        except Exception:
            stored_counter = 0
        _JOB_NUMBER_COUNTER = max(_JOB_NUMBER_COUNTER, stored_counter, max_number)
        if latest_id and latest_id in _JOBS:
            _LATEST_JOB_ID = latest_id
        elif _JOBS:
            newest = max(
                _JOBS.values(),
                key=lambda item: (float(item.get("updated") or 0), float(item.get("created") or 0)),
            )
            _LATEST_JOB_ID = str(newest.get("id") or "")
    if changed:
        _save_jobs_state()


def _download_output_dir() -> Path:
    from SYS.config import load_config, resolve_output_dir

    return Path(resolve_output_dir(load_config())).resolve()


_JOB_SIDECAR_SUFFIXES = (".metadata", ".notes", ".tag", ".json")


def _is_path_inside(candidate: Path, root: Path) -> bool:
    try:
        cand = candidate.expanduser().resolve()
        base = root.expanduser().resolve()
    except Exception:
        return False
    return cand == base or base in cand.parents


def _local_plugin_storage_roots(config: Optional[Dict[str, Any]] = None) -> List[Path]:
    roots: List[Path] = []
    seen: set[str] = set()
    try:
        from SYS.config import get_local_storage_path, get_plugin_block, load_config
        from SYS.utils import expand_path

        cfg = config if isinstance(config, dict) else load_config()
    except Exception:
        return roots

    def _add(raw: Any) -> None:
        if not raw:
            return
        try:
            resolved = expand_path(str(raw)).resolve()
        except Exception:
            return
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)

    def _collect_from_block(block: Any) -> None:
        if not isinstance(block, dict):
            return
        _add(block.get("path") or block.get("PATH"))
        for value in block.values():
            if isinstance(value, dict):
                _add(value.get("path") or value.get("PATH"))

    # Inspect raw plugin.local first (handles both legacy flat and multi-instance
    # layouts without mutating caller config via _canonicalize_plugin_config).
    raw_plugins = cfg.get("plugin")
    if isinstance(raw_plugins, dict):
        for key, value in raw_plugins.items():
            if str(key or "").strip().lower() in {"local", "filesystem", "fs"}:
                _collect_from_block(value)

    try:
        cfg_copy = dict(cfg)
        if isinstance(raw_plugins, dict):
            cfg_copy["plugin"] = dict(raw_plugins)
        default_local = get_local_storage_path(cfg_copy)
        if default_local is not None:
            _add(default_local)
        _collect_from_block(get_plugin_block(cfg_copy, "local"))
    except Exception:
        pass

    return roots


def _safe_held_path(
    path: Path,
    root: Path,
    *,
    protected_roots: Optional[Sequence[Path]] = None,
) -> Optional[Path]:
    try:
        resolved = path.expanduser().resolve()
        root_resolved = root.expanduser().resolve()
    except Exception:
        return None
    if not resolved.is_file():
        return None
    if resolved == root_resolved or root_resolved not in resolved.parents:
        return None
    roots_to_protect = (
        list(protected_roots)
        if protected_roots is not None
        else _local_plugin_storage_roots()
    )
    for protected in roots_to_protect:
        if _is_path_inside(resolved, protected):
            return None
    return resolved


def _split_pipeline_token_stages(tokens: Sequence[str]) -> List[List[str]]:
    stages: List[List[str]] = []
    current: List[str] = []
    for raw in tokens or []:
        tok = str(raw)
        if tok == "|":
            if current:
                stages.append(current)
                current = []
            continue
        current.append(tok)
    if current:
        stages.append(current)
    return stages


def _pipeline_stage_kind(stage_tokens: Sequence[str]) -> Optional[str]:
    if not stage_tokens:
        return None
    head = str(stage_tokens[0] or "").replace("_", "-").lstrip(".").lower()
    if head in {"download-file", "dl-file", "download-http"}:
        return "download"
    if head in {"add-file", "add"}:
        return "add"
    if head == "file":
        for raw in stage_tokens[1:]:
            tok = str(raw or "").strip().lower()
            if tok in {"-download", "--download", "download"}:
                return "download"
            if tok in {"-add", "--add", "add"}:
                return "add"
    return None


def _stage_has_explicit_destination(stage_tokens: Sequence[str]) -> bool:
    for raw in stage_tokens[1:]:
        tok = str(raw or "").strip().lower()
        if tok in {"-path", "--path", "-storage", "--storage"}:
            return True
        if tok.startswith(("-path=", "--path=", "-storage=", "--storage=")):
            return True
    return False


def _is_managed_download_to_store_pipeline(tokens: Sequence[str]) -> bool:
    stages = _split_pipeline_token_stages(tokens)
    download_indices: List[int] = []
    add_indices: List[int] = []
    for idx, stage in enumerate(stages):
        kind = _pipeline_stage_kind(stage)
        if kind == "download":
            if _stage_has_explicit_destination(stage):
                return False
            download_indices.append(idx)
        elif kind == "add":
            add_indices.append(idx)
    if not download_indices or not add_indices:
        return False
    return any(add_idx > dl_idx for dl_idx in download_indices for add_idx in add_indices)


def _job_candidate_paths(job: Dict[str, Any], root: Path) -> List[Path]:
    candidates: List[Path] = []
    raw_downloaded = job.get("downloaded_files") or []
    if isinstance(raw_downloaded, list):
        for raw in raw_downloaded:
            text = str(raw or "").strip()
            if text:
                candidates.append(Path(text))
    transfers = job.get("transfers") or {}
    items = transfers.values() if isinstance(transfers, dict) else transfers
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("path") or "").strip()
        if raw:
            candidates.append(Path(raw))
        else:
            label = str(item.get("label") or "").strip()
            if label:
                candidates.append(root / label)
    return candidates


def _job_held_files(job: Dict[str, Any]) -> List[Path]:
    status = str(job.get("status") or "").lower()
    stages = [stage for stage in job.get("stages", []) if isinstance(stage, dict)]
    upload_done = any(
        str(stage.get("label") or "").lower() == "upload" and stage.get("state") == "done"
        for stage in stages
    )
    if status == "completed" and upload_done and not bool(job.get("partial_failure")):
        return []
    root = _download_output_dir()
    protected_roots = _local_plugin_storage_roots()
    found: List[Path] = []
    seen = set()
    for candidate in _job_candidate_paths(job, root):
        safe = _safe_held_path(candidate, root, protected_roots=protected_roots)
        if safe is None or str(safe) in seen:
            continue
        seen.add(str(safe))
        found.append(safe)
    return found


def _other_jobs_referenced_paths(exclude_job_id: str, root: Path) -> set[str]:
    referenced: set[str] = set()
    with _JOBS_LOCK:
        other_jobs = [
            dict(other)
            for other_id, other in _JOBS.items()
            if other_id != exclude_job_id and isinstance(other, dict)
        ]
    for other in other_jobs:
        other_status = str(other.get("status") or "").lower()
        if other_status not in {"queued", "running", "failed"} and not bool(other.get("partial_failure")):
            continue
        for candidate in _job_candidate_paths(other, root):
            try:
                referenced.add(str(candidate.expanduser().resolve()))
            except Exception:
                continue
    return referenced


def _cleanup_completed_job_files(
    job_id: str,
    job_snapshot: Dict[str, Any],
    tokens: Sequence[str],
    job_state: Any,
    payload: Dict[str, Any],
) -> int:
    if str(job_snapshot.get("status") or "").lower() != "completed":
        return 0
    if not bool(payload.get("ok")):
        return 0
    try:
        if int(payload.get("code") or 0) != 0:
            return 0
    except Exception:
        return 0
    if str(job_snapshot.get("error") or "").strip() or str(payload.get("error") or "").strip():
        return 0
    if bool(getattr(job_state, "job_download_had_failures", False)):
        return 0
    if bool(getattr(job_state, "job_add_had_failures", False)):
        return 0
    if bool(getattr(job_state, "job_pipeline_cancelled", False)):
        return 0
    if bool(job_snapshot.get("partial_failure")):
        return 0
    if "failed urls (" in str(job_snapshot.get("logs") or "").lower():
        return 0
    stages = [stage for stage in (job_snapshot.get("stages") or []) if isinstance(stage, dict)]
    if any(str(stage.get("state") or "").lower() == "failed" for stage in stages):
        return 0
    if not _is_managed_download_to_store_pipeline(tokens):
        return 0

    try:
        root = _download_output_dir()
    except Exception as exc:
        logger.warning("Completed-job cleanup skipped: could not resolve download output dir: %s", exc)
        return 0
    protected_roots = _local_plugin_storage_roots()

    raw_candidates: List[Path] = []
    recorded = list(getattr(job_state, "job_downloaded_files", []) or [])
    if recorded:
        for raw in recorded:
            text = str(raw or "").strip()
            if text:
                raw_candidates.append(Path(text))
    else:
        transfers = job_snapshot.get("transfers") or {}
        items = transfers.values() if isinstance(transfers, dict) else transfers
        for item in items:
            if not isinstance(item, dict):
                continue
            raw = str(item.get("path") or "").strip()
            if raw:
                raw_candidates.append(Path(raw))
            else:
                label = str(item.get("label") or "").strip()
                if label:
                    raw_candidates.append(root / label)

    if not raw_candidates:
        return 0

    other_job_paths = _other_jobs_referenced_paths(job_id, root)
    removed = 0
    seen: set[str] = set()
    candidate_dirs: set[Path] = set()

    for candidate in raw_candidates:
        safe = _safe_held_path(candidate, root, protected_roots=protected_roots)
        if safe is None:
            continue
        key = str(safe)
        if key in seen or key in other_job_paths:
            continue
        seen.add(key)

        try:
            safe.unlink()
            removed += 1
            candidate_dirs.add(safe.parent)
        except OSError as exc:
            logger.warning("Could not delete completed job file %s: %s", safe, exc)
            continue

        for suffix in _JOB_SIDECAR_SUFFIXES:
            sidecar = safe.parent / f"{safe.name}{suffix}"
            safe_sidecar = _safe_held_path(sidecar, root, protected_roots=protected_roots)
            if safe_sidecar is None or str(safe_sidecar) in other_job_paths:
                continue
            try:
                safe_sidecar.unlink()
            except OSError as exc:
                logger.warning("Could not delete completed job sidecar %s: %s", safe_sidecar, exc)

    # Prune now-empty subfolders created inside the managed download folder, deepest first.
    # Never delete the managed download root itself or any protected local storage root.
    for folder in sorted(candidate_dirs, key=lambda p: len(p.parts), reverse=True):
        current = folder
        while current != root and root in current.parents:
            if any(_is_path_inside(current, prot) for prot in protected_roots):
                break
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent

    return removed


def _delete_held_files(paths: List[Path]) -> int:
    removed = 0
    for path in paths:
        try:
            path.unlink()
            removed += 1
        except Exception:
            continue
    return removed


def _clear_jobs_history() -> Dict[str, Any]:
    global _LATEST_JOB_ID
    _ensure_jobs_loaded()
    with _JOBS_LOCK:
        active_ids = {
            key for key, job in _JOBS.items()
            if str(job.get("status") or "").lower() in {"queued", "running"}
        }
        removed = [key for key in _JOBS.keys() if key not in active_ids]
        held: List[Path] = []
        for key in removed:
            job = _JOBS.get(key) or {}
            held.extend(_job_held_files(job))
            _JOBS.pop(key, None)
        _delete_held_files(held)
        if _LATEST_JOB_ID in removed:
            remaining = [
                job for job in _JOBS.values()
                if str(job.get("status") or "").lower() in {"queued", "running"}
            ]
            if remaining:
                newest = max(remaining, key=lambda item: float(item.get("updated") or 0))
                _LATEST_JOB_ID = str(newest.get("id") or "")
            else:
                _LATEST_JOB_ID = ""
    _save_jobs_state()
    payload = _jobs_list_payload()
    payload["cleared"] = len(removed)
    return payload


def _jobs_list_payload() -> Dict[str, Any]:
    _ensure_jobs_loaded()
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
    _ensure_jobs_loaded()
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
                if not item.get("path"):
                    try:
                        safe = _safe_held_path(_download_output_dir() / str(item.get("label") or ""), _download_output_dir())
                        if safe is not None:
                            item["path"] = str(safe)
                    except Exception:
                        pass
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
    job_state.background_job = True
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
                cleanup_snapshot: Optional[Dict[str, Any]] = None
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["logs"] = _clean_job_logs(log_stream.text())
                        target.pop("log_stream", None)
                        target["result"] = payload
                        target["downloaded_files"] = list(
                            getattr(job_state, "job_downloaded_files", []) or []
                        )
                        ok = bool(payload.get("ok"))
                        had_partial_failure = bool(
                            getattr(job_state, "job_download_had_failures", False)
                            or getattr(job_state, "job_add_had_failures", False)
                            or getattr(job_state, "job_pipeline_cancelled", False)
                            or "failed urls (" in str(target.get("logs") or "").lower()
                        )
                        target["partial_failure"] = bool(ok and had_partial_failure)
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
                            marked_failure = False
                            error_text = str(target.get("error") or "").lower()
                            download_failed = "failed urls" in error_text or "yt-dlp" in error_text or "download failed" in error_text
                            for stage in stages:
                                label = str(stage.get("label") or "").lower()
                                if download_failed and label == "download":
                                    stage["state"] = "failed"
                                    marked_failure = True
                                    continue
                                if stage.get("state") == "done" and not (download_failed and label == "download"):
                                    continue
                                if not marked_failure:
                                    stage["state"] = "failed"
                                    marked_failure = True
                                else:
                                    stage["state"] = "queued"
                                    stage["percent"] = 0
                                    stage["status"] = ""
                        target["finished"] = time.time()
                        target["updated"] = target["finished"]
                        if ok and not target.get("partial_failure"):
                            cleanup_snapshot = {
                                "status": target.get("status"),
                                "error": target.get("error"),
                                "logs": target.get("logs"),
                                "partial_failure": target.get("partial_failure"),
                                "stages": [dict(s) for s in target.get("stages", []) if isinstance(s, dict)],
                                "transfers": {
                                    k: dict(v)
                                    for k, v in (target.get("transfers") or {}).items()
                                    if isinstance(v, dict)
                                },
                                "downloaded_files": list(target.get("downloaded_files") or []),
                            }
                if cleanup_snapshot is not None:
                    try:
                        _cleanup_completed_job_files(
                            job_id,
                            cleanup_snapshot,
                            tokens,
                            job_state,
                            payload,
                        )
                    except Exception as cleanup_exc:
                        logger.warning("Completed-job file cleanup failed for job %s: %s", job_id, cleanup_exc)
            except Exception as exc:
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["logs"] = _clean_job_logs(log_stream.text())
                        target.pop("log_stream", None)
                        target["downloaded_files"] = list(
                            getattr(job_state, "job_downloaded_files", []) or []
                        )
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
        _save_jobs_state()


def _start_job(
    command_text: str,
    tokens: List[str],
    *,
    seed_items: Optional[List[Any]] = None,
    seed_table: Optional[Any] = None,
) -> Dict[str, Any]:
    global _LATEST_JOB_ID, _JOB_NUMBER_COUNTER
    _ensure_jobs_loaded()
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
        "downloaded_files": [],
        "partial_failure": False,
        "events": [],
        "event_seq": 0,
        "result": None,
        "logs": "",
    }
    with _JOBS_LOCK:
        done_jobs = [key for key, value in _JOBS.items() if value.get("status") in {"completed", "failed"}]
        if len(done_jobs) > _JOB_HISTORY_LIMIT:
            for key in sorted(done_jobs, key=lambda k: _JOBS[k].get("updated") or 0)[: len(done_jobs) - _JOB_HISTORY_LIMIT]:
                _JOBS.pop(key, None)
        _JOB_NUMBER_COUNTER += 1
        job["number"] = _JOB_NUMBER_COUNTER
        _JOBS[job_id] = job
        _LATEST_JOB_ID = job_id
    _save_jobs_state()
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
    with _JOB_RUN_LOCK, _pipeline_context():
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


def restore_deleted_titles_payload(body: Dict[str, Any]) -> tuple[int, Dict[str, Any]]:
    """Return (status, payload) for scanning/restoring deleted Hydrus title: tags.

    Body: {"instance": str, "dry_run": bool (default true), "sample_limit": int}.
    dry_run true only scans and previews; false adds the deleted titles back.
    Stores without restore_deleted_titles answer 404 with unsupported: true.
    """
    instance = str(body.get("instance") or body.get("store") or "").strip()
    if not instance:
        return 400, {"ok": False, "error": "Restoring deleted titles needs an instance."}
    raw_dry = body.get("dry_run", True)
    if isinstance(raw_dry, str):
        dry_run = raw_dry.strip().lower() not in ("false", "0", "no")
    else:
        dry_run = bool(raw_dry) if raw_dry is not None else True
    try:
        sample_limit = int(body.get("sample_limit", 50))
    except (TypeError, ValueError):
        sample_limit = 50
    sample_limit = max(0, min(sample_limit, 500))
    try:
        from SYS.config import load_config
        from cmdlet import _shared as sh

        backend, _registry, exc = sh.get_preferred_store_backend(load_config(), instance, suppress_debug=True)
    except Exception as err:  # pragma: no cover - defensive
        return 500, {"ok": False, "error": f"Could not load store '{instance}': {err}"}
    if backend is None:
        detail = f": {exc}" if exc else ""
        return 404, {"ok": False, "error": f"Store '{instance}' is not available{detail}."}
    method = getattr(backend, "restore_deleted_titles", None)
    if not callable(method):
        plugin_name = str(getattr(backend, "STORE_TYPE", "") or instance)
        return 404, {
            "ok": False,
            "unsupported": True,
            "error": f"Restoring deleted titles is not supported by '{plugin_name}'.",
        }
    try:
        result = method(dry_run=dry_run, sample_limit=sample_limit)
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    except Exception as err:
        return 502, {"ok": False, "error": f"Could not restore deleted titles: {err}"}
    if not isinstance(result, dict):
        return 502, {"ok": False, "error": "Store returned no result."}
    payload: Dict[str, Any] = {"ok": True}
    payload.update(result)
    payload.setdefault("instance", instance)
    payload["dry_run"] = dry_run
    return 200, payload


def bulk_tags_payload(body: Dict[str, Any]) -> tuple[int, Dict[str, Any]]:
    """Return (status, payload) for the Hydrus bulk tag editor.

    Body: {"instance": str, "query": str, "op": "add"|"remove"|"rename", "tags": [str] | str,
    "new_tag": str (rename), "service": str (default "my tags"), "dry_run": bool (default true),
    "sample_limit": int}. dry_run true previews; false applies.
    Stores without bulk_edit_tags answer 404 with unsupported: true.
    """
    instance = str(body.get("instance") or body.get("store") or "").strip()
    if not instance:
        return 400, {"ok": False, "error": "Bulk tag edit needs an instance."}
    query = str(body.get("query") or "").strip()
    if not query:
        return 400, {"ok": False, "error": "Bulk tag edit needs a search query. Use * for all files."}
    op = str(body.get("op") or body.get("operation") or "").strip().lower()
    if op not in ("add", "remove", "rename"):
        return 400, {"ok": False, "error": "Operation must be one of: add, remove, rename."}
    tags = body.get("tags")
    if tags is None and body.get("tag") is not None:
        tags = body.get("tag")
    if isinstance(tags, str):
        tags = [tags]
    if not isinstance(tags, list) or not [t for t in tags if str(t or "").strip()]:
        return 400, {"ok": False, "error": "At least one tag is required."}
    tags = [str(t).strip() for t in tags if str(t or "").strip()]
    new_tag = str(body.get("new_tag") or "").strip()
    if op == "rename" and not new_tag:
        return 400, {"ok": False, "error": "Rename needs a new tag."}
    service = str(body.get("service") or "my tags").strip() or "my tags"
    raw_dry = body.get("dry_run", True)
    if isinstance(raw_dry, str):
        dry_run = raw_dry.strip().lower() not in ("false", "0", "no")
    else:
        dry_run = bool(raw_dry) if raw_dry is not None else True
    try:
        sample_limit = int(body.get("sample_limit", 50))
    except (TypeError, ValueError):
        sample_limit = 50
    sample_limit = max(0, min(sample_limit, 500))
    try:
        from SYS.config import load_config
        from cmdlet import _shared as sh

        backend, _registry, exc = sh.get_preferred_store_backend(load_config(), instance, suppress_debug=True)
    except Exception as err:  # pragma: no cover - defensive
        return 500, {"ok": False, "error": f"Could not load store '{instance}': {err}"}
    if backend is None:
        detail = f": {exc}" if exc else ""
        return 404, {"ok": False, "error": f"Store '{instance}' is not available{detail}."}
    method = getattr(backend, "bulk_edit_tags", None)
    if not callable(method):
        plugin_name = str(getattr(backend, "STORE_TYPE", "") or instance)
        return 404, {
            "ok": False,
            "unsupported": True,
            "error": f"Bulk tag editing is not supported by '{plugin_name}'.",
        }
    try:
        result = method(
            query=query,
            op=op,
            tags=tags,
            new_tag=new_tag or None,
            service=service,
            dry_run=dry_run,
            sample_limit=sample_limit,
        )
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    except Exception as err:
        return 502, {"ok": False, "error": f"Bulk tag edit failed: {err}"}
    if not isinstance(result, dict):
        return 502, {"ok": False, "error": "Store returned no result."}
    payload: Dict[str, Any] = {"ok": True}
    payload.update(result)
    payload.setdefault("instance", instance)
    payload["dry_run"] = dry_run
    return 200, payload


def _details_store_backend(instance: str):
    """Resolve a store backend for details extras. Returns (backend, error_response)."""
    try:
        from SYS.config import load_config
        from cmdlet import _shared as sh

        backend, _registry, exc = sh.get_preferred_store_backend(load_config(), instance or None, suppress_debug=True)
    except Exception as err:  # pragma: no cover - defensive
        return None, (500, {"ok": False, "error": f"Could not load store '{instance}': {err}"})
    if backend is None:
        detail = f": {exc}" if exc else ""
        return None, (404, {"ok": False, "error": f"Store '{instance}' is not available{detail}."})
    return backend, None


def details_extras_payload(instance: str, file_hash: str) -> tuple[int, Dict[str, Any]]:
    """Notes and file relationships for the item details page.

    Stores that cannot provide them answer 200 with supported: false so the GUI
    simply hides the sections.
    """
    instance = str(instance or "").strip()
    file_hash = str(file_hash or "").strip().lower()
    if not file_hash:
        return 400, {"ok": False, "error": "Details extras need a hash."}
    backend, error = _details_store_backend(instance)
    if error is not None:
        status, payload = error
        if status == 404:
            return 200, {"ok": True, "supported": False, "notes": [], "relations": {"supported": False, "groups": []}, "reason": payload.get("error")}
        return status, payload
    store_type = str(getattr(backend, "STORE_TYPE", "") or "")
    if store_type and store_type != "hydrusnetwork":
        return 200, {"ok": True, "supported": False, "notes": [], "relations": {"supported": False, "groups": []}}
    try:
        from plugins.hydrusnetwork.details_extras import build_details_extras
    except Exception:
        return 200, {
            "ok": True,
            "supported": False,
            "notes": [],
            "relations": {"supported": False, "groups": []},
            "reason": "Update the hydrusnetwork plugin to show notes and relations.",
        }
    try:
        result = build_details_extras(backend, file_hash, instance)
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    except Exception as err:
        return 502, {"ok": False, "error": f"Could not load notes and relations: {err}"}
    from .details_relations import normalize_details_relations

    result = normalize_details_relations(result, file_hash)
    result.setdefault("instance", instance)
    return 200, result


def details_item_payload(instance: str, file_hash: str) -> tuple[int, Dict[str, Any]]:
    """Build the item details view for a hash (used by links from Relations)."""
    instance = str(instance or "").strip()
    file_hash = str(file_hash or "").strip().lower()
    if len(file_hash) != 64:
        return 400, {"ok": False, "error": "Item details need a 64-character hash."}
    backend, error = _details_store_backend(instance)
    if error is not None:
        return error
    try:
        metadata = backend.get_metadata(file_hash) or {}
    except Exception as err:
        return 502, {"ok": False, "error": f"Could not load item metadata: {err}"}
    if not isinstance(metadata, dict) or not metadata:
        return 404, {"ok": False, "error": "File not found in this store."}
    item = dict(metadata)
    item["hash"] = file_hash
    item["instance"] = instance or str(getattr(backend, "NAME", "") or "")
    item.setdefault("store", item["instance"])
    return 200, _show_item(item, 1)


def debug_metadata_payload(instance: str, file_hash: str) -> tuple[int, Dict[str, Any]]:
    """Return (status, payload) with a store plugin's raw debug metadata for a hash.

    Generic: any store backend that implements debug_metadata(hash) works.
    Stores without it answer 404 with unsupported: true.
    """
    instance = str(instance or "").strip()
    file_hash = str(file_hash or "").strip().lower()
    if not instance or not file_hash:
        return 400, {"ok": False, "error": "Debug metadata needs an instance and a hash."}
    try:
        from SYS.config import load_config
        from cmdlet import _shared as sh

        backend, _registry, exc = sh.get_preferred_store_backend(load_config(), instance, suppress_debug=True)
    except Exception as err:  # pragma: no cover - defensive
        return 500, {"ok": False, "error": f"Could not load store '{instance}': {err}"}
    if backend is None:
        detail = f": {exc}" if exc else ""
        return 404, {"ok": False, "error": f"Store '{instance}' is not available{detail}."}
    method = getattr(backend, "debug_metadata", None)
    if not callable(method):
        plugin_name = str(getattr(backend, "STORE_TYPE", "") or instance)
        return 404, {
            "ok": False,
            "unsupported": True,
            "error": f"Debug metadata is not supported by '{plugin_name}'.",
        }
    try:
        result = method(file_hash)
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    except Exception as err:
        return 502, {"ok": False, "error": f"Could not fetch debug metadata: {err}"}
    if not isinstance(result, dict):
        return 502, {"ok": False, "error": "Store returned no debug metadata."}
    payload: Dict[str, Any] = {"ok": True}
    payload.update(result)
    payload.setdefault("instance", instance)
    payload.setdefault("hash", file_hash)
    return 200, payload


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
    result = _execute_tokens_payload(tokenize_command(command), command, preserve_navigation=True)
    if not result.get("ok"):
        return result
    from SYS.config import default_store_plugin
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": default_store_plugin()}, 1)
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
    result = _execute_tokens_payload(tokenize_command(command), command, preserve_navigation=True)
    if not result.get("ok"):
        return result
    from SYS.config import default_store_plugin
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": default_store_plugin()}, 1)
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


def _prune_payload_identity(payload: Any) -> Optional[tuple[str, str]]:
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if not isinstance(data, dict):
        return None
    full = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
    meta = dict(full)
    meta.update({key: value for key, value in data.items() if value not in (None, "", [])})
    file_hash = str(meta.get("hash") or meta.get("hash_hex") or "").strip().lower()
    instance = str(meta.get("store") or meta.get("instance") or meta.get("Instance") or "").strip().lower()
    if not file_hash:
        return None
    return file_hash, instance


def _prune_shared_result_rows(removed: set[tuple[str, str]]) -> Optional[Dict[str, Any]]:
    if not removed:
        return None
    normalized = {(str(h).strip().lower(), str(i).strip().lower()) for h, i in removed if str(h or "").strip()}
    if not normalized:
        return None
    try:
        with _JOB_RUN_LOCK:
            with _pipeline_context():
                from SYS import pipeline_state as psm

                state = psm._get_pipeline_state()
                table = state.last_result_table or state.display_table
                if table is None or not hasattr(table, "rows"):
                    return None
                rows_list = list(getattr(table, "rows", []) or [])
                items = list(state.last_result_items or [])
                display_items = list(state.display_items or [])
                candidate_items = items if len(items) >= len(rows_list) else display_items
                new_rows: List[Any] = []
                new_items: List[Any] = []
                changed = False
                for idx, row in enumerate(rows_list):
                    payload = getattr(row, "payload", None)
                    if payload is None and idx < len(candidate_items):
                        payload = candidate_items[idx]
                    identity = _prune_payload_identity(payload)
                    if identity is not None:
                        id_hash, id_instance = identity
                        bare_instance = id_instance.split(":", 1)[1] if ":" in id_instance else id_instance
                        if (id_hash, id_instance) in normalized or (id_hash, bare_instance) in normalized:
                            changed = True
                            continue
                    new_rows.append(row)
                    if idx < len(candidate_items):
                        new_items.append(candidate_items[idx])
                if not changed:
                    if state.display_items or state.display_table is not None or state.display_subject is not None:
                        state.display_items = []
                        state.display_table = None
                        state.display_subject = None
                    return None
                removed_count = max(0, len(rows_list) - len(new_rows))
                try:
                    get_meta = getattr(table, "get_table_metadata", None)
                    set_meta = getattr(table, "set_table_metadata", None)
                    if callable(get_meta) and callable(set_meta):
                        meta = get_meta()
                        if isinstance(meta, dict) and isinstance(meta.get("total_results"), (int, float)):
                            meta["total_results"] = max(0, int(meta["total_results"]) - removed_count)
                            set_meta(meta)
                except Exception:
                    pass
                table.rows = new_rows
                state.last_result_table = table
                state.last_result_items = new_items
                state.display_items = []
                state.display_table = None
                state.display_subject = None
                state.last_selection = []
                return _table_payload()
    except Exception:
        return None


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
    deleted_identities: set[tuple[str, str]] = set()
    try:
        from SYS.logger import log as _log

        _log(f"Bulk delete items: rows={raw_indices}")
    except Exception:
        pass
    # Clean note links for the whole selection first, batched per instance, so
    # deleting a clip also removes its entry from the source book's notes.
    cleanup_warnings: List[str] = []
    try:
        from plugins.foliate.delete_cleanup import cleanup_before_delete
    except Exception:
        cleanup_before_delete = None
    if cleanup_before_delete is not None:
        grouped: Dict[str, List[str]] = {}
        for file_hash, instance, plugin_name in identities:
            if plugin_name and plugin_name != "hydrusnetwork":
                continue
            grouped.setdefault(instance, []).append(file_hash)
        for instance, hashes in grouped.items():
            try:
                report = cleanup_before_delete(hashes, instance, delete_clips=bool(body.get("delete_clips")))
                cleanup_warnings.extend(report.get("warnings") or [])
            except Exception as exc:
                cleanup_warnings.append(str(exc))
    for file_hash, instance, plugin_name in identities:
        if plugin_name and not _plugin_profile(plugin_name).get("delete"):
            skipped.append(f"{instance}:{file_hash[:8]}")
            continue
        from SYS.config import default_store_plugin
        name = plugin_name or default_store_plugin(config)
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
                deleted_identities.add((file_hash, instance))
            else:
                failures.append(f"{instance}:{file_hash[:8]}")
        except Exception as exc:
            failures.append(f"{instance}:{file_hash[:8]} ({exc})")
    message = f"Deleted {updated} item(s) permanently (including trash)."
    if skipped:
        message += f" Skipped unsupported: {len(skipped)}."
    if failures:
        message += f" Failed: {len(failures)} ({', '.join(failures[:5])})."
    if cleanup_warnings:
        message += f" Note cleanup warnings: {len(cleanup_warnings)}."
    table_payload = _prune_shared_result_rows(deleted_identities)
    result: Dict[str, Any] = {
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
    if table_payload is not None:
        result.update(table_payload)
        result["message"] = message
        result["ok"] = bool(updated > 0 and not failures)
    return result


def stage_urls(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.url_normalize import normalize_urls

    raw_urls = body.get("urls") if isinstance(body, dict) else None
    if isinstance(raw_urls, str):
        raw_input: Any = raw_urls
    elif isinstance(raw_urls, (list, tuple)):
        raw_input = [str(item) for item in raw_urls]
    else:
        raw_input = []
    urls = normalize_urls(raw_input)
    if not urls:
        raise ValueError("Enter at least one URL to stage.")
    duplicate_check = _probe_duplicate_check(urls)
    matches_by_url: Dict[str, List[Dict[str, Any]]] = {}
    for match in duplicate_check.get("matches") or []:
        if not isinstance(match, dict):
            continue
        original_url = str(match.get("url") or "").strip()
        if original_url:
            matches_by_url.setdefault(original_url, []).append(match)

    from urllib.parse import urlparse
    from PluginCore.registry import match_plugin_name_for_url

    def _check_direct_url_availability(target_url: str) -> Dict[str, Any]:
        try:
            from API.httpx_shared import get_shared_httpx_client

            client = get_shared_httpx_client(timeout=8.0, verify_ssl=False)
            status_code = 0
            try:
                response = client.head(target_url, follow_redirects=True)
                status_code = int(getattr(response, "status_code", 0) or 0)
            except Exception:
                status_code = 0
            if status_code in {0, 403, 405, 501}:
                with client.stream(
                    "GET",
                    target_url,
                    headers={"Range": "bytes=0-0"},
                    follow_redirects=True,
                ) as response:
                    status_code = int(getattr(response, "status_code", 0) or 0)
            if status_code >= 400:
                return {
                    "available": False,
                    "status_code": status_code,
                    "check_error": f"HTTP {status_code}",
                }
            return {"available": True, "status_code": status_code, "check_error": ""}
        except Exception as exc:
            return {"available": False, "status_code": 0, "check_error": str(exc)[:200]}

    playwright_available = _probe_playwright_available()
    entries: List[Dict[str, Any]] = []
    direct_entries: List[Dict[str, Any]] = []
    for index, url in enumerate(urls, 1):
        direct = _probe_direct_file_info(url)
        matched_plugin = ""
        try:
            matched_plugin = str(match_plugin_name_for_url(url) or "").strip()
        except Exception:
            matched_plugin = ""
        if direct is not None:
            host = (urlparse(url).hostname or "").lower()
            tool = "archiveorg" if host.endswith("archive.org") else "direct"
            kind = "direct_file"
            label = str(direct.get("label") or "")
            ext = str(direct.get("ext") or "")
            format_name = str(direct.get("format") or "")
        else:
            tool = matched_plugin or ("playwright" if playwright_available else "")
            kind = "url"
            label = ""
            ext = ""
            format_name = ""
        matches = matches_by_url.get(url, [])
        entry = {
            "index": index,
            "url": url,
            "kind": kind,
            "tool": tool,
            "label": label,
            "ext": ext,
            "format": format_name,
            "duplicate": bool(matches),
            "duplicate_checked": bool(duplicate_check.get("checked")),
            "matches": matches,
            "available": None,
            "status_code": None,
            "check_error": "",
        }
        entries.append(entry)
        if direct is not None:
            direct_entries.append(entry)

    if direct_entries:
        from concurrent import futures as _futures

        with _futures.ThreadPoolExecutor(max_workers=min(8, len(direct_entries))) as executor:
            availability_list = list(executor.map(
                lambda entry: _check_direct_url_availability(str(entry["url"])),
                direct_entries,
            ))
        for entry, availability in zip(direct_entries, availability_list):
            entry.update(availability)
    duplicate_count = sum(1 for entry in entries if entry.get("duplicate"))
    return {
        "ok": True,
        "urls": entries,
        "count": len(entries),
        "duplicate_count": duplicate_count,
        "duplicate_checked": bool(duplicate_check.get("checked")),
        "duplicate_summary": str(duplicate_check.get("summary") or ""),
        "duplicate_error": str(duplicate_check.get("error") or ""),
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
    from SYS.config import default_store_plugin
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": default_store_plugin()}, 1)
    shown["command"] = f"{action} URL(s) on {instance}"
    return shown


def pipe_row(
    index: Optional[int],
    action: str,
    plugin: str,
    instance: str,
    indices: Optional[List[Any]] = None,
    tags: Optional[Any] = None,
    targets: Optional[Any] = None,
    download_format: str = "",
) -> Dict[str, Any]:
    act = str(action or "add").strip().lower()
    if act not in {"add", "scrape", "auto", "autotag", "metadata-auto"}:
        raise ValueError("Unsupported pipe follow-up action.")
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
    if act in {"scrape", "auto", "autotag", "metadata-auto"}:
        if len(selected) == 1:
            selection_token = f"@{selected[0]}"
        else:
            selection_token = "@{" + ",".join(str(value) for value in selected) + "}"
        tokens = [selection_token, "|", "metadata", "-add", "-auto"]
        return _start_job(" ".join(tokens), tokens, seed_items=seed_items)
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
    raw_targets = targets if isinstance(targets, dict) else {}
    target_values: Dict[str, str] = {}
    for key, value in raw_targets.items():
        key_text = str(key or "").strip()
        value_text = str(value or "").strip()
        if key_text and value_text:
            target_values[key_text] = value_text
    try:
        field_payload = upload_target_fields(target_plugin, instance_name)
        target_fields = field_payload.get("fields") if isinstance(field_payload, dict) else []
    except Exception:
        target_fields = []
    if isinstance(target_fields, list):
        for field in target_fields:
            if not isinstance(field, dict) or not field.get("required"):
                continue
            field_key = str(field.get("key") or "").strip()
            if field_key and not target_values.get(field_key):
                label = str(field.get("label") or field_key)
                destination = f"{target_plugin}{' / ' + instance_name if instance_name else ''}"
                raise ValueError(f"{destination} requires '{label}' for upload.")
    # Refuse copying items back into the same plugin instance (duplicate).
    source_items = seed_items or []
    for selected_index in selected:
        if selected_index < 1 or selected_index > len(source_items):
            continue
        item = source_items[selected_index - 1]
        try:
            item_meta = item if isinstance(item, dict) else {}
            full_meta = getattr(item, "full_metadata", None)
            if not isinstance(full_meta, dict):
                full_meta = item_meta.get("full_metadata") if isinstance(item_meta.get("full_metadata"), dict) else {}
            src_plugin = str(
                getattr(item, "table", None)
                or item_meta.get("table")
                or full_meta.get("provider")
                or full_meta.get("plugin")
                or ""
            ).strip()
            src_instance = str(
                getattr(item, "store", None)
                or item_meta.get("store")
                or item_meta.get("instance")
                or full_meta.get("store")
                or full_meta.get("instance")
                or ""
            ).strip()
        except Exception:
            continue
        if not src_plugin or src_plugin.lower() != target_plugin.lower():
            continue
        same_instance = False
        if src_instance and instance_name:
            same_instance = src_instance.lower() == instance_name.lower()
        elif not src_instance and configured_instances and instance_name:
            same_instance = (
                len(configured_instances) == 1
                and configured_instances[0].lower() == instance_name.lower()
            )
        elif not configured_instances and not instance_name:
            same_instance = True
        if same_instance:
            destination = f"{target_plugin}{' / ' + instance_name if instance_name else ''}"
            raise ValueError(
                f"Cannot copy to the same plugin instance ({destination}); choose a different instance."
            )
    if len(selected) == 1:
        selection_token = f"@{selected[0]}"
    else:
        selection_token = "@{" + ",".join(str(value) for value in selected) + "}"
    if act in {"scrape", "auto", "autotag", "metadata-auto"}:
        tokens = [selection_token, "|", "metadata", "-add", "-auto"]
        return _start_job(" ".join(tokens), tokens, seed_items=seed_items)
    tokens = [selection_token, "|", "file", "-add", "-plugin", target_plugin]
    if instance_name:
        tokens.extend(["-instance", instance_name])
    query_parts: List[str] = []
    for key_text, value_text in target_values.items():
        if any(ch in value_text for ch in ' \t\r\n,"[]'):
            value_text = '"' + value_text.replace('"', '') + '"'
        query_parts.append(f"{key_text}:{value_text}")
    chosen_format = str(download_format or "").strip().lower()
    if chosen_format in {"audio", "best", "144", "240", "360", "480", "720", "1080", "1440", "2160"}:
        video_urls: List[str] = []
        for selected_index in selected:
            item = source_items[selected_index - 1] if 0 < selected_index <= len(source_items) else None
            item_meta = item if isinstance(item, dict) else {}
            if str(item_meta.get("media_kind") or "") != "playlist-item":
                video_urls = []
                break
            video_url = str(item_meta.get("url") or item_meta.get("target") or "").strip()
            if not video_url:
                video_urls = []
                break
            video_urls.append(video_url)
        if video_urls:
            tokens = ["file", "-download"]
            for video_url in video_urls:
                tokens.extend(["-url", video_url])
            tokens.extend(["-query", f"format:{chosen_format}", "-plugin", "ytdlp", "|", "file", "-add", "-plugin", target_plugin])
            if instance_name:
                tokens.extend(["-instance", instance_name])
            if query_parts:
                tokens.extend(["-query", ",".join(query_parts)])
            if tag_values:
                metadata_tokens = ["|", "metadata", "-add"]
                if instance_name:
                    metadata_tokens.extend(["-instance", instance_name])
                metadata_tokens.extend(["-tag", ",".join(tag_values)])
                tokens.extend(metadata_tokens)
            return _start_job(" ".join(tokens), tokens, seed_items=seed_items)
    if query_parts:
        tokens.extend(["-query", ",".join(query_parts)])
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
                return _execute_tokens_payload([f"@{index}"], f"browse @{index}")
            if tokens:
                if bool(action.get("needs_destination")):
                    raise ValueError("Choose a destination plugin and instance before downloading.")
                command = str(action.get("command") or f"@{index}")
                return _start_job(command, [f"@{index}"], seed_items=items, seed_table=table)
            raise ValueError("That row has no follow-up action.")


def history_status() -> Dict[str, Any]:
    try:
        with _JOB_RUN_LOCK:
            with _pipeline_context():
                from SYS import pipeline_state as psm

                state = psm._get_pipeline_state()
                return {
                    "ok": True,
                    "can_go_previous": bool(state.result_table_history),
                    "can_go_next": bool(state.result_table_forward),
                }
    except Exception:
        return {"ok": True, "can_go_previous": False, "can_go_next": False}


def _refresh_handler_settings() -> Dict[str, Any]:
    settings = read_settings()
    Handler.settings = settings
    return settings


class _DualStackThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except Exception:
            pass
        super().server_bind()


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", "[::]", "*"})


def _extract_hostname(raw_host: str) -> str:
    text = str(raw_host or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return ""
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return ""
        host = text[1:end]
        rest = text[end + 1 :]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return ""
    else:
        if text.count(":") > 1:
            host = text
        elif ":" in text:
            host, port_part = text.rsplit(":", 1)
            if not port_part.isdigit():
                return ""
        else:
            host = text
    host = host.strip().lower().rstrip(".")
    if not host or "/" in host or "@" in host:
        return ""
    return host


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


def _normalize_origin(origin: str) -> str:
    raw = str(origin or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except Exception:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        return ""
    host = parsed.hostname.lower().rstrip(".")
    if ":" in host:
        host_fmt = f"[{host}]"
    else:
        host_fmt = host
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port is not None:
        return f"{scheme}://{host_fmt}:{port}"
    return f"{scheme}://{host_fmt}"


_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",  # Tailscale
        "169.254.0.0/16",
        "fc00::/7",  # includes Tailscale fd7a:115c:a1e0::/48
        "fe80::/10",
    )
)


def _is_remote_bind(settings: Dict[str, Any]) -> bool:
    bind_host = str(settings.get("host") or "127.0.0.1").strip().lower()
    if bind_host in _WILDCARD_HOSTS:
        return True
    name = _extract_hostname(bind_host)
    if not name or name in _LOOPBACK_HOSTS:
        return False
    try:
        return not ipaddress.ip_address(name).is_loopback
    except ValueError:
        return True


def _is_private_ip(hostname: str) -> bool:
    try:
        addr = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in network for network in _PRIVATE_NETWORKS if network.version == addr.version)


def _local_machine_name() -> str:
    try:
        return socket.gethostname().strip().lower().rstrip(".").split(".", 1)[0]
    except OSError:
        return ""


def _is_own_machine_name(hostname: str) -> bool:
    name = _local_machine_name()
    if not name:
        return False
    if hostname in {name, f"{name}.local"}:
        return True
    # Tailscale MagicDNS: <device>.<tailnet>.ts.net
    labels = hostname.split(".")
    return len(labels) in {3, 4} and labels[0] == name and labels[-2:] == ["ts", "net"] and all(labels)


def _is_allowed_host(host_header: str, settings: Dict[str, Any]) -> bool:
    hostname = _extract_hostname(host_header)
    if not hostname:
        return False
    if hostname in _LOOPBACK_HOSTS:
        return True
    configured_hosts = settings.get("allowed_hosts") or ()
    for item in configured_hosts:
        allowed = _extract_hostname(str(item or ""))
        if allowed and hostname == allowed:
            return True
    for candidate_url in (settings.get("url"), *(settings.get("allowed_origins") or ())):
        if not candidate_url:
            continue
        try:
            parsed = urlparse(str(candidate_url))
            if parsed.hostname and hostname == parsed.hostname.lower().rstrip("."):
                return True
        except Exception:
            continue
    bind_host = str(settings.get("host") or "127.0.0.1").strip().lower()
    if _is_remote_bind(settings) and _is_own_machine_name(hostname):
        return True
    if bind_host in _WILDCARD_HOSTS:
        return _is_ip_literal(hostname)
    bind_norm = _extract_hostname(bind_host)
    return bool(bind_norm and hostname == bind_norm)


def _is_allowed_origin(origin: str, settings: Dict[str, Any]) -> bool:
    normalized = _normalize_origin(origin)
    if not normalized:
        return False
    parsed = urlparse(normalized)
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if hostname in _LOOPBACK_HOSTS:
        return True
    configured = settings.get("allowed_origins") or ()
    for item in configured:
        norm_item = _normalize_origin(str(item or ""))
        if norm_item and normalized == norm_item:
            return True
    gui_origin = str(settings.get("gui_origin") or "").strip()
    if gui_origin:
        norm_gui = _normalize_origin(gui_origin)
        if norm_gui and normalized == norm_gui:
            return True
    bind_host = str(settings.get("host") or "127.0.0.1").strip().lower()
    if bind_host not in _WILDCARD_HOSTS:
        bind_norm = _extract_hostname(bind_host)
        if bind_norm and hostname == bind_norm:
            return True
    # The GUI runs on a separate port. When the API is exposed to the network
    # and protected by a token, allow GUI pages served from Tailscale or LAN.
    # Without a token, CORS remains the only barrier for simple browser reads,
    # so keep the explicit allowlist.
    if _is_remote_bind(settings) and str(settings.get("token") or "").strip():
        raw = urlparse(str(origin or "").strip())
        if raw.username is not None or raw.password is not None:
            return False
        if _is_private_ip(hostname) or _is_own_machine_name(hostname):
            return True
        labels = hostname.split(".")
        if len(labels) in {3, 4} and labels[-2:] == ["ts", "net"] and all(labels):
            return True
        for item in settings.get("allowed_hosts") or ():
            allowed = _extract_hostname(str(item or ""))
            if allowed and hostname == allowed:
                return True
    return False


def _dispatch_plugin_http_route(
    method: str,
    path: str,
    *,
    query: Optional[Dict[str, List[str]]] = None,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Dispatch GET/POST requests for /plugin/<plugin_name>/<subpath>."""
    raw = str(path or "").strip()
    if not raw.startswith("/plugin/"):
        return 404, {"ok": False, "error": "Not found"}
    rest = raw[len("/plugin/"):]
    parts = rest.split("/", 1)
    plugin_name = str(parts[0] or '').strip().lower()
    subpath = "/" + parts[1].lstrip("/") if len(parts) > 1 and parts[1] else "/"
    import re
    if not plugin_name or not re.fullmatch(r'[a-z0-9_.-]+', plugin_name):
        return 404, {"ok": False, "error": "Unknown plugin."}
    from SYS.config import load_config
    from PluginCore.registry import get_plugin
    config = load_config()
    plugin = get_plugin(plugin_name, config)
    if plugin is None:
        from .config_api import plugin_unavailable_error

        return 404, {"ok": False, "error": plugin_unavailable_error(plugin_name, config)}
    handler = getattr(plugin, "handle_http_route", None)
    if not callable(handler):
        return 404, {"ok": False, "error": f"Plugin {plugin_name!r} has no HTTP routes."}
    result = handler(
        method,
        subpath,
        query=query or {},
        body=body or {},
        headers=headers or {},
    )
    if result is None:
        return 404, {"ok": False, "error": f"Unknown route for plugin {plugin_name!r}: {method} {subpath}"}
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return int(result[0]), result[1]
    if isinstance(result, dict):
        return 200, result
    return 500, {"ok": False, "error": "Plugin HTTP route returned an invalid response."}


def _try_plugin_http_route(
    plugin_name: str,
    method: str,
    subpath: str,
    *,
    query: Optional[Dict[str, List[str]]] = None,
    body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Optional[Tuple[int, Dict[str, Any]]]:
    """Try dispatching a legacy route through a plugin's HTTP_ROUTES.

    Returns (status, payload) when the plugin handles the route, or None when
    the plugin is unavailable or does not declare the route (allowing legacy
    fallback).
    """
    from SYS.config import load_config
    from PluginCore.registry import get_plugin

    plugin = get_plugin(plugin_name, load_config())
    if plugin is None:
        return None
    handler = getattr(plugin, "handle_http_route", None)
    if not callable(handler):
        return None
    result = handler(
        method,
        subpath,
        query=query or {},
        body=body or {},
        headers=headers or {},
    )
    if result is None:
        return None
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return int(result[0]), result[1]
    if isinstance(result, dict):
        return 200, result
    return 500, {"ok": False, "error": "Plugin HTTP route returned an invalid response."}


class Handler(BaseHTTPRequestHandler):
    settings: Dict[str, Any] = {}
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _host_allowed(self) -> bool:
        return _is_allowed_host(str(self.headers.get("Host") or ""), self.settings)

    def _remember_gui(self, value: str) -> None:
        from .gui_redirect import remember_gui, request_url

        remember_gui(
            value,
            request_url(str(self.headers.get("Host") or "")),
            lambda origin: _is_allowed_origin(origin, self.settings),
        )

    def _send_cors_headers(
        self,
        *,
        methods: Optional[str] = None,
        headers: Optional[str] = None,
    ) -> None:
        self._cors_sent = True
        self.send_header("Vary", "Origin")
        origin = str(self.headers.get("Origin") or "").strip()
        if origin and _is_allowed_origin(origin, self.settings):
            self._remember_gui(origin)
            self.send_header("Access-Control-Allow-Origin", origin)
            if headers:
                self.send_header("Access-Control-Allow-Headers", headers)
            if methods:
                self.send_header("Access-Control-Allow-Methods", methods)

    def send_response(self, code: int, message: Optional[str] = None) -> None:
        self._response_started = code >= 200
        self._cors_sent = False
        super().send_response(code, message)

    def end_headers(self) -> None:
        if not getattr(self, "_cors_sent", False) and getattr(self, "headers", None) is not None:
            self._send_cors_headers()
        super().end_headers()

    def handle_one_request(self) -> None:
        self._response_started = False
        self._cors_sent = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:
            self.close_connection = True
            logger.exception("Unhandled API request error")
            if not getattr(self, "_response_started", False):
                try:
                    self._send(500, {"ok": False, "error": f"Internal server error: {exc}"})
                    self.wfile.flush()
                except OSError:
                    pass

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = b"" if status == 204 else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_cors_headers(
            headers="content-type, x-medeia-token, authorization, x-token",
            methods="GET, POST, OPTIONS",
        )
        if self.command == "OPTIONS" and status == 204:
            origin = str(self.headers.get("Origin") or "").strip()
            if origin and _is_allowed_origin(origin, self.settings):
                self.send_header("Access-Control-Max-Age", "600")
                if str(self.headers.get("Access-Control-Request-Private-Network") or "").strip().lower() == "true":
                    self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_html(self, html: str, status: int = 200) -> None:
        body = str(html or "").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self._send_cors_headers()
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _authorized(self, *, allow_query_token: bool = False) -> bool:
        token = str(self.settings.get("token") or "")
        if not token:
            return True
        header_token = str(self.headers.get("X-Medeia-Token") or "")
        if header_token and hmac.compare_digest(header_token.encode("utf-8"), token.encode("utf-8")):
            return True
        if allow_query_token:
            try:
                from urllib.parse import parse_qs

                query_token = str((parse_qs(urlparse(self.path).query).get("token") or [""])[0] or "")
                if query_token and hmac.compare_digest(query_token, token):
                    return True
            except Exception:
                return False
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
        self.send_header("Referrer-Policy", "no-referrer")
        self._send_cors_headers(headers="content-type, x-medeia-token")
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
        if not self._host_allowed():
            self._send(403, {"ok": False, "error": "Host not allowed"})
            return
        origin = str(self.headers.get("Origin") or "").strip()
        if origin and not _is_allowed_origin(origin, self.settings):
            self._send(403, {"ok": False, "error": "Origin not allowed"})
            return
        self._send(204, {})

    def do_HEAD(self) -> None:
        # Media players probe stream links with HEAD before playing.
        from .media_stream import is_stream_path

        if is_stream_path(urlparse(self.path).path):
            self.do_GET()
            return
        self.send_error(501, "Unsupported method ('HEAD')")

    def do_GET(self) -> None:
        if not self._host_allowed():
            self._send(403, {"ok": False, "error": "Host not allowed"})
            return
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        from .media_stream import is_stream_path, serve_media_stream
        if is_stream_path(path):
            # Client-device playback links (built by the mpv plugin) carry the
            # token in the query, like /file.
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            serve_media_stream(self, path, parsed_url.query, head_only=self.command == "HEAD")
            return
        if path == "/":
            from .gui_redirect import details_response

            details = details_response(
                parsed_url.query,
                self.settings,
                str(self.headers.get("Host") or ""),
                str(self.headers.get("Referer") or ""),
                secure=str(self.headers.get("X-Forwarded-Proto") or "").lower() == "https",
            )
            if details is not None:
                status, body = details
                if status == 302:
                    location = body.encode("ascii", "ignore").decode("ascii")
                    if location != body:
                        from urllib.parse import quote
                        location = quote(body, safe=":/?&=%#[]@!$'()*+,;~-._")
                    self.send_response(302)
                    self.send_header("Location", location)
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.end_headers()
                else:
                    self._send_html(body, status=status)
                return
        if path in {"/", "/install", "/install/"}:
            try:
                from .landing import render_landing_page

                self._send_html(render_landing_page())
            except Exception as exc:
                self._send(500, {"ok": False, "error": f"Could not render install page: {exc}"})
            return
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
        if path == "/plugins/cookies":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from .cookie_files import list_cookie_files

            self._send(200, {"ok": True, "files": list_cookie_files()})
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
        if path == "/history/status":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, history_status())
            return
        if path == "/tools":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, plugin_tools_catalog())
            return
        if path == "/upload/fields":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs
            params = parse_qs(parsed_url.query)
            plugin_param = (params.get("plugin") or [""])[0]
            instance_param = (params.get("instance") or [""])[0]
            self._send(200, upload_target_fields(plugin_param, instance_param))
            return
        if path == "/file":
            if not self._authorized(allow_query_token=True):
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
        if path in {"/reader.html", "/ebook-reader.js"} or path.startswith("/foliate/"):
            if path == "/reader.html" and parsed_url.query:
                from urllib.parse import parse_qs
                gui = (parse_qs(parsed_url.query).get("gui") or [""])[0]
                if gui:
                    self._remember_gui(gui)
            self._serve_reader_asset(path)
            return
        if path == "/reader/config":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs
            try:
                delegated = _try_plugin_http_route(
                    "foliate",
                    "GET",
                    "/config",
                    query=parse_qs(parsed_url.query),
                    headers={k: v for k, v in self.headers.items()},
                )
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                self._send(500, {"ok": False, "error": str(exc)})
                return
            if delegated is not None:
                self._send(delegated[0], delegated[1])
                return
            from SYS.config import load_config
            try:
                from plugins.foliate.reader_files import reader_settings
            except Exception:
                self._send(404, {"ok": False, "error": "Foliate plugin is not installed."})
                return

            self._send(200, {"ok": True, "settings": reader_settings(load_config())})
            return
        if path == "/reader/djvu-status":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_djvu_status()
            return
        if path == "/reader/djvu-text":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_djvu_text()
            return
        if path == "/reader/bookmarks":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_bookmarks("GET")
            return
        if path == "/reader/file":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs
            try:
                from plugins.foliate.reader_files import (
                    book_mime_for_name,
                    cached_remote_book,
                    is_book_filename,
                    reader_settings,
                )
            except Exception:
                self._send(404, {"ok": False, "error": "Foliate plugin is not installed."})
                return

            params = parse_qs(parsed_url.query)
            raw_path = str((params.get("path") or [""])[0]).strip()
            raw_url = str((params.get("url") or [""])[0]).strip()
            filename_param = str((params.get("filename") or [""])[0]).strip()
            instance_param = str((params.get("instance") or [""])[0]).strip()
            if raw_path:
                target = resolve_view_file(raw_path)
                if target is None:
                    self._send(404, {"ok": False, "error": "File not found or outside allowed media folders."})
                    return
                if not is_book_filename(filename_param or target.name):
                    self._send(400, {"ok": False, "error": "Not a supported ebook file."})
                    return
                if self._serve_reader_djvu_as_pdf(target, filename_param or target.name):
                    return
                self._serve_reader_path(
                    target,
                    content_type=book_mime_for_name(filename_param or target.name),
                    filename=filename_param or target.name,
                    range_header=self.headers.get("Range"),
                )
                return
            if raw_url:
                try:
                    file_path, content_type, filename = cached_remote_book(
                        raw_url,
                        instance=instance_param,
                        filename_hint=filename_param,
                    )
                except ValueError as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                    return
                if self._serve_reader_djvu_as_pdf(file_path, filename_param or filename, content_type):
                    return
                self._serve_reader_path(
                    file_path,
                    content_type=content_type or book_mime_for_name(filename),
                    filename=filename,
                    range_header=self.headers.get("Range"),
                )
                return
            self._send(400, {"ok": False, "error": "Reader request needs a path or url."})
            return
        if path in ("/reader/clips", "/reader/clip"):
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_clips_get(path)
            return
        if path == "/details/delete-preview":
            from urllib.parse import parse_qs
            params = parse_qs(urlparse(self.path).query)
            instance_param = str((params.get("instance") or [""])[0]).strip()
            hashes_param = str((params.get("hashes") or params.get("hash") or [""])[0])
            try:
                from plugins.foliate.delete_cleanup import preview_delete
                self._send(200, preview_delete(hashes=[h for h in hashes_param.split(",") if h.strip()], instance=instance_param))
            except Exception as exc:
                self._send(200, {"ok": True, "available": False, "clips": 0, "books": [], "error": str(exc)})
            return
        if path == "/details/extras":
            # The reader page passes its token in the query string, like /reader/file.
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs

            params = parse_qs(parsed_url.query)
            instance_param = (params.get("instance") or params.get("store") or [""])[0]
            hash_param = (params.get("hash") or params.get("file_hash") or [""])[0]
            status, payload = details_extras_payload(instance_param, hash_param)
            self._send(status, payload)
            return
        if path == "/details/item":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs

            params = parse_qs(parsed_url.query)
            instance_param = (params.get("instance") or params.get("store") or [""])[0]
            hash_param = (params.get("hash") or params.get("file_hash") or [""])[0]
            status, payload = details_item_payload(instance_param, hash_param)
            self._send(status, payload)
            return
        if path == "/details/thumbnail":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs

            params = parse_qs(parsed_url.query)
            instance_param = (params.get("instance") or params.get("store") or [""])[0]
            hash_param = (params.get("hash") or params.get("file_hash") or [""])[0]
            backend, error = _details_store_backend(instance_param)
            if error is not None:
                self._send(error[0], error[1])
                return
            try:
                from plugins.hydrusnetwork.details_extras import fetch_thumbnail
            except Exception:
                self._send(404, {"ok": False, "error": "Thumbnails need an updated hydrusnetwork plugin."})
                return
            try:
                data, content_type = fetch_thumbnail(backend, hash_param)
            except ValueError as err:
                self._send(400, {"ok": False, "error": str(err)})
                return
            except FileNotFoundError as err:
                self._send(404, {"ok": False, "error": str(err)})
                return
            except Exception as err:
                self._send(502, {"ok": False, "error": f"Could not load thumbnail: {err}"})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=600")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/debug-metadata":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs

            params = parse_qs(parsed_url.query)
            instance_param = (params.get("instance") or params.get("store") or [""])[0]
            hash_param = (params.get("hash") or params.get("file_hash") or [""])[0]
            status, payload = debug_metadata_payload(instance_param, hash_param)
            self._send(status, payload)
            return
        if path.startswith("/plugin/"):
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs
            try:
                status, payload = _dispatch_plugin_http_route(
                    "GET",
                    path,
                    query=parse_qs(parsed_url.query),
                    body={},
                    headers={k: v for k, v in self.headers.items()},
                )
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                self._send(500, {"ok": False, "error": str(exc)})
                return
            self._send(status, payload)
            return
        if path != "/status":
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "Bad token"})
            return
        try:
            from medeia_api.djvulibre import status as djvulibre_status

            djvu_info = djvulibre_status()
        except Exception as exc:
            djvu_info = {"installed": False, "status": "unknown", "error": str(exc)}
        self._send(200, {
            "ok": True,
            "configured": True,
            "pid": os.getpid(),
            "auth": bool(str(self.settings.get("token") or "")),
            "versions": _dependency_versions(),
            "djvulibre": djvu_info,
        })

    def _reader_djvu_source(self, params):
        """Resolve the DjVu source for reader requests.

        Returns (source_path, display_name, hints) or sends an error and returns None.
        """
        try:
            from plugins.foliate.reader_files import cached_remote_book, resolve_book_source
        except Exception:
            self._send(404, {"ok": False, "error": "Foliate plugin is not installed."})
            return None
        raw_path = str((params.get("path") or [""])[0]).strip()
        raw_url = str((params.get("url") or [""])[0]).strip()
        filename_param = str((params.get("filename") or [""])[0]).strip()
        instance_param = str((params.get("instance") or [""])[0]).strip()
        hash_param = str((params.get("hash") or [""])[0]).strip()
        if raw_path:
            target = resolve_view_file(raw_path)
            if target is not None:
                return target, filename_param or target.name, (filename_param, raw_path)
            if not hash_param:
                self._send(404, {"ok": False, "error": "File not found or outside allowed media folders."})
                return None
        if raw_url:
            try:
                file_path, content_type, filename = cached_remote_book(
                    raw_url,
                    instance=instance_param,
                    filename_hint=filename_param,
                )
            except ValueError as exc:
                self._send(400, {"ok": False, "error": str(exc)})
                return None
            return file_path, filename_param or filename, (filename_param, filename, raw_url, content_type)
        if hash_param:
            try:
                source = resolve_book_source(file_hash=hash_param, instance=instance_param)
            except ValueError as exc:
                self._send(404, {"ok": False, "error": str(exc)})
                return None
            return source, filename_param or source.name, (filename_param,)
        self._send(400, {"ok": False, "error": "Reader request needs a path, url, or hash."})
        return None

    def _serve_reader_djvu_as_pdf(self, source: Path, display_name: str, *hints: str) -> bool:
        """Serve a DjVu book as a cached PDF for the built-in reader.

        Returns False when the file is not DjVu so normal serving continues.
        """
        try:
            from plugins.foliate.djvu import DjVuError, looks_like_djvu, pdf_filename_for, wait_for_djvu_pdf
        except Exception:
            return False
        if not looks_like_djvu(source, display_name, *hints):
            return False
        try:
            pdf_path = wait_for_djvu_pdf(source)
        except DjVuError as exc:
            self._send(exc.status, {"ok": False, "error": str(exc), "missing_djvulibre": exc.missing_tool})
            return True
        self._serve_reader_path(
            pdf_path,
            content_type="application/pdf",
            filename=pdf_filename_for(display_name),
            range_header=self.headers.get("Range"),
        )
        return True

    def _handle_reader_djvu_status(self) -> None:
        from urllib.parse import parse_qs

        try:
            from plugins.foliate.djvu import DjVuError, looks_like_djvu, prepare_djvu_pdf
        except Exception:
            self._send(404, {"ok": False, "error": "This foliate plugin does not support DjVu yet. Update the foliate plugin."})
            return
        params = parse_qs(urlparse(self.path).query)
        resolved = self._reader_djvu_source(params)
        if resolved is None:
            return
        source, display_name, hints = resolved
        if not looks_like_djvu(source, display_name, *hints):
            self._send(400, {"ok": False, "error": "This file is not a DjVu book."})
            return
        retry = str((params.get("retry") or [""])[0]).strip().lower() in {"1", "true", "yes"}
        try:
            status = prepare_djvu_pdf(source, start=True, retry=retry)
        except DjVuError as exc:
            self._send(exc.status, {"ok": False, "state": "error", "error": str(exc)})
            return
        payload = {
            "ok": status.get("state") != "error",
            "djvu": True,
            "state": status.get("state"),
            "page": int(status.get("page") or 0),
            "pages": int(status.get("pages") or 0),
            "cached": bool(status.get("cached")),
        }
        code = 200
        if status.get("state") == "error":
            payload["error"] = status.get("error")
            payload["missing_djvulibre"] = bool(status.get("missing_tool"))
            code = int(status.get("status") or 500)
        self._send(code, payload)

    def _read_reader_json(self, limit: int):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._send(400, {"ok": False, "error": "Invalid Content-Length header."})
            return None
        if length < 0 or length > limit:
            self._send(413, {"ok": False, "error": "Request body too large."})
            return None
        try:
            body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8") or "{}")
        except Exception as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return None
        if not isinstance(body, dict):
            self._send(400, {"ok": False, "error": "Request body must be a JSON object."})
            return None
        return body


    def _handle_details_notes(self, delete: bool = False) -> None:
        """Set or delete one named Hydrus note from the details page."""
        try:
            from plugins.foliate.details_notes import NotesError, delete_named_note, set_named_note
        except Exception:
            self._send(404, {"ok": False, "error": "This foliate plugin cannot edit notes yet. Update the foliate plugin."})
            return
        body = self._read_reader_json(1024 * 1024)
        if body is None:
            return
        try:
            args = {
                "file_hash": str(body.get("hash") or ""),
                "instance": str(body.get("instance") or ""),
                "name": str(body.get("name") or ""),
            }
            if delete:
                result = delete_named_note(**args)
            else:
                result = set_named_note(**args, text=body.get("text") if body.get("text") is not None else "")
        except NotesError as exc:
            self._send(exc.status, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            self._send(502, {"ok": False, "error": f"Could not update the note ({type(exc).__name__})."})
            return
        self._send(200, result)

    def _handle_reader_clips_save(self) -> None:
        """Upload a reader screen clip (lossless PNG) to Hydrus and link it to the book."""
        try:
            from plugins.foliate.clips import ClipsError, save_clip
        except Exception:
            self._send(404, {"ok": False, "error": "This foliate plugin cannot save screen clips yet. Update the foliate plugin."})
            return
        body = self._read_reader_json(56 * 1024 * 1024)
        if body is None:
            return
        try:
            result = save_clip(
                file_hash=str(body.get("hash") or ""),
                instance=str(body.get("instance") or ""),
                png=body.get("png"),
                title=str(body.get("title") or ""),
                location=str(body.get("location") or ""),
                page=body.get("page") or "",
                fraction=body.get("fraction"),
                region=body.get("region"),
                kind=str(body.get("kind") or ""),
            )
        except ClipsError as exc:
            self._send(exc.status, {"ok": False, "error": str(exc)})
            return
        self._send(200, result)

    def _handle_reader_clips_get(self, path: str) -> None:
        """List a book's screen clips, or serve one clip image."""
        from urllib.parse import parse_qs

        def fail(status: int, message: str) -> None:
            logger.warning("Reader clips request failed: %s", message, exc_info=True)
            if getattr(self, "_response_started", False):
                self.close_connection = True
                return
            self._send(status, {"ok": False, "error": message})

        try:
            from plugins.foliate.clips import ClipsError, clip_image, list_clips
        except Exception:
            fail(404, "This foliate plugin cannot list screen clips yet. Update the foliate plugin.")
            return
        try:
            params = parse_qs(urlparse(self.path).query)
            first = lambda key: str((params.get(key) or [""])[0])
            file_hash = (first("hash") or first("file_hash")).strip()
            instance = (first("instance") or first("store")).strip()
            if path == "/reader/clip":
                opts = {"thumbnail": True} if first("thumbnail").lower() in ("1", "true") else {}
                if first("file_id").strip():
                    opts["file_id"] = first("file_id").strip()
                try:
                    image = clip_image(clip_hash=file_hash, instance=instance, **opts)
                except TypeError:
                    if not opts:
                        raise
                    import inspect
                    if "thumbnail" in inspect.signature(clip_image).parameters:
                        raise
                    image = clip_image(clip_hash=file_hash, instance=instance)
                data = image["data"]
                if isinstance(data, (bytearray, memoryview)):
                    data = bytes(data)
                if not isinstance(data, bytes) or not data:
                    raise ClipsError("Hydrus returned an invalid clip image.", status=502)
                self.send_response(200)
                self.send_header("Content-Type", image["mime"])
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "private, max-age=600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self._send_cors_headers()
                self.end_headers()
                self.wfile.write(data)
                return
            records = None
            raw_records = first("records")
            if raw_records:
                try:
                    records = json.loads(raw_records)
                except ValueError:
                    records = None
            result = list_clips(file_hash=file_hash, instance=instance, records=records)
            self._send(200, result)
        except ClipsError as exc:
            fail(exc.status, str(exc))
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:
            fail(502, f"Could not load the clip ({type(exc).__name__}). See the API log.")

    def _handle_reader_annotations_export(self) -> None:
        """Write the reader's bookmarks, reading notes and highlights as the
        readable Markdown Hydrus note "reading notes". Only that note is written."""
        try:
            from plugins.foliate.bookmarks import BookmarksError, export_annotations
        except Exception:
            self._send(404, {"ok": False, "error": "This foliate plugin cannot export reading notes yet. Update the foliate plugin."})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._send(400, {"ok": False, "error": "Invalid Content-Length header."})
            return
        if length < 0 or length > 4 * 1024 * 1024:
            self._send(413, {"ok": False, "error": "Export body too large."})
            return
        try:
            body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8") or "{}")
        except Exception as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        if not isinstance(body, dict):
            self._send(400, {"ok": False, "error": "Request body must be a JSON object."})
            return
        try:
            result = export_annotations(
                file_hash=str(body.get("hash") or body.get("file_hash") or ""),
                instance=str(body.get("instance") or ""),
                data=body.get("data"),
                title=str(body.get("title") or "")[:300],
            )
        except BookmarksError as exc:
            self._send(exc.status, {"ok": False, "error": str(exc)})
            return
        self._send(200, result)

    def _handle_reader_bookmarks(self, method: str) -> None:
        """Read or save ebook reader bookmarks in the Hydrus note "bookmarks".

        Delegates to the foliate plugin (GET/POST /bookmarks). The reader page is
        served by this API, so it calls this route with the same token it uses
        for /reader/file.
        """
        from urllib.parse import parse_qs

        try:
            from plugins.foliate.bookmarks import BookmarksError, load_bookmarks, save_bookmarks
        except Exception:
            self._send(404, {"ok": False, "error": "This foliate plugin does not support bookmarks yet. Update the foliate plugin."})
            return
        try:
            if method == "GET":
                params = parse_qs(urlparse(self.path).query)
                result = load_bookmarks(
                    file_hash=str((params.get("hash") or params.get("file_hash") or [""])[0]),
                    instance=str((params.get("instance") or [""])[0]),
                )
            else:
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    self._send(400, {"ok": False, "error": "Invalid Content-Length header."})
                    return
                if length < 0 or length > 4 * 1024 * 1024:
                    self._send(413, {"ok": False, "error": "Bookmarks body too large."})
                    return
                try:
                    body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8") or "{}")
                except Exception as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                    return
                if not isinstance(body, dict):
                    self._send(400, {"ok": False, "error": "Request body must be a JSON object."})
                    return
                result = save_bookmarks(
                    file_hash=str(body.get("hash") or body.get("file_hash") or ""),
                    instance=str(body.get("instance") or ""),
                    data=body.get("data"),
                )
        except BookmarksError as exc:
            self._send(exc.status, {"ok": False, "error": str(exc)})
            return
        except Exception as exc:
            self._send(500, {"ok": False, "error": str(exc)})
            return
        self._send(200, result)

    def _handle_reader_djvu_text(self) -> None:
        from urllib.parse import parse_qs

        try:
            from plugins.foliate.djvu import DjVuError, extract_djvu_text, looks_like_djvu
        except Exception:
            self._send(404, {"ok": False, "error": "This foliate plugin does not support DjVu yet. Update the foliate plugin."})
            return
        params = parse_qs(urlparse(self.path).query)
        resolved = self._reader_djvu_source(params)
        if resolved is None:
            return
        source, display_name, hints = resolved
        if not looks_like_djvu(source, display_name, *hints):
            self._send(400, {"ok": False, "error": "This file is not a DjVu book."})
            return
        try:
            self._send(200, extract_djvu_text(source))
        except DjVuError as exc:
            self._send(exc.status, {"ok": False, "error": str(exc), "missing_djvulibre": exc.missing_tool})

    def _serve_reader_path(
        self,
        target: Path,
        *,
        content_type: str,
        filename: str,
        range_header: Optional[str] = None,
    ) -> None:
        from urllib.parse import quote as _url_quote

        try:
            size = int(target.stat().st_size)
        except Exception:
            self._send(404, {"ok": False, "error": "Book file not found."})
            return
        start, end = 0, max(0, size - 1)
        partial = False
        if range_header:
            raw_range = str(range_header).strip()
            if raw_range.lower().startswith("bytes="):
                spec = raw_range[6:].split(",", 1)[0].strip()
                try:
                    if spec.startswith("-"):
                        suffix = int(spec[1:])
                        if suffix > 0:
                            start = max(0, size - suffix)
                            end = size - 1
                            partial = True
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
        length = max(0, end - start + 1)
        safe_name = str(filename or "book").encode("ascii", "replace").decode("ascii")
        safe_name = safe_name.replace('"', "").replace("\r", "").replace("\n", "")
        encoded_name = _url_quote(str(filename or "book"), safe="")
        self.send_response(206 if partial else 200)
        self.send_header("Referrer-Policy", "no-referrer")
        self._send_cors_headers()
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Disposition",
            f'inline; filename="{safe_name}"; filename*=UTF-8\'\'{encoded_name}',
        )
        self.end_headers()
        if length <= 0:
            return
        try:
            with target.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(262144, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception:
            return

    def _serve_reader_asset(self, path: str) -> None:
        from urllib.parse import unquote
        import mimetypes

        try:
            import plugins.foliate as _foliate
            root = (Path(_foliate.__file__).resolve().parent / "web").resolve()
        except Exception:
            self._send(404, {"ok": False, "error": "Foliate plugin is not installed."})
            return
        rel = unquote(str(path or "").lstrip("/"))
        if rel == "reader.html":
            target = root / "reader.html"
        elif rel == "ebook-reader.js":
            target = root / "ebook-reader.js"
        elif rel.startswith("foliate/"):
            try:
                target = (root / rel).resolve()
                if root not in target.parents:
                    self._send(403, {"ok": False, "error": "Forbidden"})
                    return
            except Exception:
                self._send(404, {"ok": False, "error": "Not found"})
                return
        else:
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if not target.is_file():
            self._send(404, {"ok": False, "error": "Not found"})
            return
        suffix = target.suffix.lower()
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".mjs": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json",
            ".wasm": "application/wasm",
        }.get(suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        try:
            data = target.read_bytes()
        except Exception:
            self._send(500, {"ok": False, "error": "Could not read reader asset."})
            return
        self.send_response(200)
        self.send_header("Referrer-Policy", "no-referrer")
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        if not self._host_allowed():
            self._send(403, {"ok": False, "error": "Host not allowed"})
            return
        path = urlparse(self.path).path
        if path not in {
            "/probe",
            "/run",
            "/select",
            "/search",
            "/tags",
            "/tags/preview",
            "/tags/advanced",
            "/title",
            "/urls",
            "/urls/stage",
            "/pipe",
            "/shutdown",
            "/history",
            "/plugins/config",
            "/plugins/cookies",
            "/plugins/source",
            "/plugins/available",
            "/plugins/install",
            "/plugins/uninstall",
            "/plugins/test",
            "/plugins/auth",
            "/tools/run",
            "/ocr/note",
            "/file/delete",
            "/item/delete",
            "/items/delete",
            "/dialog/pick",
            "/upload/stage",
            "/upload/commit",
            "/mpv/play",
            "/mpv/client-link",
            "/jobs/clear",
            "/jobs/load",
            "/token",
            "/maintenance/restore-deleted-titles",
            "/maintenance/bulk-tags",
            "/reader/bookmarks",
            "/reader/annotations/export",
            "/reader/clips",
            "/details/notes",
            "/details/notes/delete",
        } and not path.startswith("/plugin/"):
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if path == "/reader/bookmarks":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_bookmarks("POST")
            return
        if path == "/reader/clips":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_clips_save()
            return
        if path == "/reader/annotations/export":
            if not self._authorized(allow_query_token=True):
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._handle_reader_annotations_export()
            return
        if path in ("/details/notes", "/details/notes/delete"):
            self._handle_details_notes(delete=path.endswith("/delete"))
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "Bad token"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._send(400, {"ok": False, "error": "Invalid Content-Length header."})
            return
        if length < 0:
            self._send(400, {"ok": False, "error": "Invalid Content-Length header."})
            return
        if length > _MAX_JSON_BODY_BYTES:
            self._send(413, {"ok": False, "error": f"Request body too large (limit {_MAX_JSON_BODY_BYTES} bytes)."})
            return
        try:
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        if not isinstance(body, dict):
            self._send(400, {"ok": False, "error": "Request body must be a JSON object."})
            return
        try:
            if path.startswith("/plugin/"):
                from urllib.parse import parse_qs
                parsed_post = urlparse(self.path)
                status, payload = _dispatch_plugin_http_route(
                    "POST",
                    path,
                    query=parse_qs(parsed_post.query),
                    body=body,
                    headers={k: v for k, v in self.headers.items()},
                )
                self._send(status, payload)
                return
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
            if path == "/plugins/cookies":
                from .cookie_files import delete_cookie_file, list_cookie_files, save_cookie_file

                action = str(body.get("action") or "upload").strip().lower()
                if action == "delete":
                    delete_cookie_file(str(body.get("id") or ""))
                    self._send(200, {"ok": True, "files": list_cookie_files()})
                    return
                try:
                    sites = body.get("sites") if isinstance(body.get("sites"), list) else str(body.get("sites") or "").split(",")
                    saved = save_cookie_file(str(body.get("name") or ""), [str(item) for item in sites], str(body.get("content") or ""))
                except ValueError as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                    return
                self._send(200, {"ok": True, "file": saved, "files": list_cookie_files()})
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
            if path == "/plugins/uninstall":
                self._send(200, uninstall_plugins_action(body))
                return
            if path == "/plugins/test":
                self._send(200, test_plugin_config(body))
                return
            if path == "/plugins/auth":
                self._send(200, plugin_auth_action(body))
                return
            if path == "/tools/run":
                self._send(200, run_plugin_tool(body))
                return
            if path == "/ocr/note":
                delegated = _try_plugin_http_route(
                    "ocr",
                    "POST",
                    "/note",
                    body=body,
                    headers={k: v for k, v in self.headers.items()},
                )
                if delegated is not None:
                    self._send(delegated[0], delegated[1])
                    return
                from plugins.ocr import apply_library_ocr

                self._send(200, apply_library_ocr(
                    str(body.get("hash") or ""),
                    str(body.get("instance") or ""),
                    str(body.get("path") or ""),
                    str(body.get("note") or "OCR"),
                ))
                return
            if path == "/jobs/load":
                job_id = str(body.get("job_id") or "").strip()
                with _JOBS_LOCK:
                    job = _JOBS.get(job_id) if job_id else None
                if not job:
                    self._send(404, {"ok": False, "error": "Job not found"})
                    return
                files = _job_held_files(job)
                if not files:
                    self._send(400, {"ok": False, "error": "No downloaded files are still on disk for this job."})
                    return
                from SYS.payload_builders import build_table_result_payload
                from SYS.pipeline_state import set_last_result_table
                from SYS.result_table import Table

                table = Table(title=f"Job #{job.get('number') or ''} downloaded files", preserve_order=True)
                table.set_table("file")
                rows = []
                for path in files:
                    row = build_table_result_payload(
                        table="file",
                        title=path.name,
                        detail=str(path.parent),
                        columns=[("File", path.name), ("Folder", str(path.parent)), ("Size", str(path.stat().st_size))],
                        path=str(path),
                        target=str(path),
                    )
                    rows.append(row)
                    table.add_result(row)
                with _JOB_RUN_LOCK, _pipeline_context():
                    set_last_result_table(table, rows)
                    payload = _table_payload()
                self._send(200, {"ok": True, **payload})
                return
            if path == "/jobs/clear":
                self._send(200, _clear_jobs_history())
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
                with _JOB_RUN_LOCK, _pipeline_context():
                    result = probe(url)
                    if result.get("result_table_ready"):
                        result["result_table"] = _table_payload()
                self._send(200, result)
                return
            if path == "/search":
                self._send(200, run_search_command(body))
                return
            if path == "/maintenance/restore-deleted-titles":
                status, payload = restore_deleted_titles_payload(body)
                self._send(status, payload)
                return
            if path == "/maintenance/bulk-tags":
                status, payload = bulk_tags_payload(body)
                self._send(status, payload)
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
            if path == "/urls/stage":
                self._send(200, stage_urls(body))
                return
            if path == "/file/delete":
                raw_path = str(body.get("path") or "").strip()
                remote_delete = raw_path.lower().startswith(("scp://", "sftp://"))
                instance = str(body.get("instance") or "").strip()
                file_hash = str(body.get("hash") or body.get("file_hash") or "").strip().lower()
                if remote_delete:
                    from SYS.config import load_config
                    from PluginCore.registry import get_plugin

                    plugin = get_plugin("scp", load_config())
                    deleter = getattr(plugin, "delete_file", None)
                    if not callable(deleter):
                        raise ValueError("SCP deletion is unavailable.")
                    if not bool(deleter(raw_path, instance=instance or None)):
                        raise ValueError("Could not delete remote SCP file.")
                    deleted_value = raw_path
                else:
                    target = resolve_view_file(raw_path)
                    if target is None:
                        raise ValueError("File not found or outside allowed media folders.")
                    try:
                        target.unlink()
                    except Exception as exc:
                        raise ValueError(f"Could not delete file: {exc}")
                    deleted_value = str(target)
                message = f"Deleted remote file: {deleted_value}" if remote_delete else f"Deleted file: {deleted_value}"
                response: Dict[str, Any] = {
                    "ok": True,
                    "deleted": deleted_value,
                    "remote": remote_delete,
                    "message": message,
                }
                if file_hash and instance:
                    table_payload = _prune_shared_result_rows({(file_hash, instance)})
                    if table_payload is not None:
                        response.update(table_payload)
                        response["ok"] = True
                        response["deleted"] = deleted_value
                        response["remote"] = remote_delete
                        response["message"] = message
                self._send(200, response)
                return
            if path == "/item/delete":
                from SYS.config import default_store_plugin
                plugin_name = str(body.get("plugin") or default_store_plugin()).strip()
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
                delete_kwargs = {"store_name": instance or None, "reason": "Deleted from Medeia GUI"}
                if body.get("delete_clips"):
                    delete_kwargs["delete_clips"] = True
                try:
                    deleted_ok = bool(deleter(file_hash, **delete_kwargs))
                except TypeError:
                    delete_kwargs.pop("delete_clips", None)
                    deleted_ok = bool(deleter(file_hash, **delete_kwargs))
                if not deleted_ok:
                    raise ValueError("Item deletion failed.")
                message = f"Deleted {plugin_name} item {file_hash[:12]}… (including trash)."
                table_payload = _prune_shared_result_rows({(file_hash, instance)})
                response: Dict[str, Any] = {
                    "ok": True,
                    "deleted": file_hash,
                    "message": message,
                }
                if table_payload is not None:
                    response.update(table_payload)
                    response["ok"] = True
                    response["deleted"] = file_hash
                    response["message"] = message
                self._send(200, response)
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
            if path in ("/mpv/client-link", "/plugin/mpv/client-link"):
                # Ask the mpv plugin for a link that opens the item on the
                # client device instead of launching mpv on this host.
                delegated = _try_plugin_http_route(
                    "mpv",
                    "POST",
                    "/client-link",
                    body=body,
                    headers={k: v for k, v in self.headers.items()},
                )
                if delegated is None:
                    self._send(404, {"ok": False, "error": "The installed mpv plugin cannot build client links. Update the mpv plugin."})
                    return
                self._send(delegated[0], delegated[1])
                return
            if path == "/mpv/play":
                delegated = _try_plugin_http_route(
                    "mpv",
                    "POST",
                    "/play",
                    body=body,
                    headers={k: v for k, v in self.headers.items()},
                )
                if delegated is not None:
                    self._send(delegated[0], delegated[1])
                    return
                raw_target = str(body.get("path") or "").strip()
                if raw_target.lower().startswith(("http://", "https://")):
                    if not is_mpv_media_url(raw_target):
                        self._send(400, {"ok": False, "error": "URL is not an mpv-compatible media URL."})
                        return
                    self._send(200, play_mpv_url(
                        raw_target,
                        title=str(body.get("title") or ""),
                        instance=str(body.get("instance") or body.get("store") or ""),
                        file_hash=str(body.get("hash") or ""),
                        replace=wants_mpv_replace(body),
                    ))
                    return
                target = resolve_view_file(raw_target)
                if target is None:
                    self._send(404, {"ok": False, "error": "File not found or outside allowed media folders."})
                    return
                if not is_mpv_media_file(target):
                    self._send(400, {"ok": False, "error": "Not an mpv-compatible media file."})
                    return
                self._send(200, play_mpv_file(
                    target,
                    title=str(body.get("title") or ""),
                    replace=wants_mpv_replace(body),
                ))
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
                    targets=body.get("targets") if body.get("targets") is not None else body.get("upload_targets"),
                    download_format=str(body.get("format") or ""),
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
    announce_djvu = False
    if not quiet:
        try:
            from medeia_api.djvulibre import needs_first_install

            announce_djvu = needs_first_install(root)
        except Exception:
            pass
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
    deadline = time.time() + 60.0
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
            if announce_djvu:
                notice = "DjVuLibre is missing; the API is installing it automatically in the background."
                if os.name == "nt":
                    notice += " Approve the Windows permission prompt if one appears."
                print(notice + f" See {log_path} for the result.")
        return 0
    if proc.poll() is None:
        if not quiet:
            print(f"Medeia API is still starting (pid {proc.pid}). See {log_path}")
        return 0
    if not quiet:
        print(f"Medeia API did not start. See {log_path}")
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
            marker = "--- starting "
            start_at = text.rfind(marker)
            tail = text[start_at:] if start_at >= 0 else text[-1000:]
            if tail.strip():
                print(tail.strip()[-1000:])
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
    port = int(settings["port"])
    address = f"http://127.0.0.1:{port}"
    with _LOCK:
        if _SERVER is not None:
            return address
        if _api_already_running(port):
            return address
        bind_host = str(settings.get("host") or "127.0.0.1").strip() or "127.0.0.1"
        bind_norm = _extract_hostname(bind_host)
        if (bind_host in _WILDCARD_HOSTS or bind_norm not in _LOOPBACK_HOSTS) and not str(settings.get("token") or "").strip():
            sys.stderr.write(
                f"Warning: Medeia API is binding to non-loopback host '{bind_host}' without an API token configured.\n"
            )
        try:
            if bind_host in {"0.0.0.0", "::", "[::]", "*"}:
                try:
                    httpd = _DualStackThreadingHTTPServer(("::", port), Handler)
                except OSError:
                    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
            else:
                httpd = ThreadingHTTPServer((bind_host, port), Handler)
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
