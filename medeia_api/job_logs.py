"""Per-job log capture and cleanup helpers used by the HTTP job runner."""

from __future__ import annotations

import re
import threading
from typing import Any, List


class JobLogStream:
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


def clean_job_logs(text: str) -> str:
    cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(text or ""))
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned.strip()


def tail_log_line(text: str) -> str:
    ansi = re.compile(r"\x1b\[[0-9;]*m")
    panel_chars = set("│┃┌┐└┘─━┏┓┗┛┣┫┳┻╋")
    ignored_prefixes = {
        "body_length", "body_preview", "content_length", "content_type",
        "elapsed", "status", "method", "url", "params", "data", "json",
        "content", "files", "attempt", "headers", "verify", "follow_redirects",
        "args", "has_piped_input", "output_dir", "remaining_urls", "piped_items",
        "token_count", "command", "plugin", "instance", "query", "limit",
        "filters", "table", "results", "output", "skipped",
    }
    priority_tokens = (
        "failed", "error", "exception", "not found", "no valid files",
        "no files", "invalid", "cannot", "could not", "denied", "missing",
    )
    candidates: List[str] = []
    for raw in str(text or "").splitlines():
        cleaned = ansi.sub("", raw).strip()
        if not cleaned:
            continue
        if any(ch in panel_chars for ch in cleaned):
            continue
        candidates.append(cleaned[:240])
    for line in reversed(candidates):
        lower = line.lower()
        if any(token in lower for token in priority_tokens):
            return line
    for line in reversed(candidates):
        head = line.split(None, 1)[0].lower() if line.split() else ""
        if head in ignored_prefixes:
            continue
        return line
    return ""
