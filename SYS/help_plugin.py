from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from PluginCore.base import Plugin, SearchResult
from SYS.sidecar import read_sidecar_metadata


class HelpSample(Plugin):
    PLUGIN_NAME = "help"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Practice library for help examples. Not a real store."
    PLUGIN_INTERNAL = True
    SUPPORTED_CMDLETS = frozenset({"search-file"})
    QUERY_ARG_CHOICES = {
        "type": ("text", "image", "audio", "video", "book", "archive", "data"),
        "demo": ("tag", "delete-tag", "reset"),
    }

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> List[SearchResult]:
        from SYS.help_sample import ensure_sample

        filters = filters or {}
        demo = str(filters.get("demo") or "").strip().lower()
        root = ensure_sample(reset=demo == "reset")
        if demo == "tag":
            self._set_tag(root / "sample-note.txt", "source:help", present=True)
        elif demo == "delete-tag":
            self._set_tag(root / "sample-note.txt", "artist:sample", present=False)
        want_type = str(filters.get("type") or "").strip().lower()
        text = str(query or "").strip().lower()
        match_all = not text or text == "*"
        tokens = [] if match_all else text.split()
        tag_filters = [
            f"{key}:{value}".lower()
            for key, value in filters.items()
            if key not in {"type", "demo", "instance", "store"} and str(value or "").strip()
        ]
        results: List[SearchResult] = []
        for path in sorted(root.iterdir()):
            if not path.is_file() or path.name.endswith(".metadata"):
                continue
            _hash, tags, urls = read_sidecar_metadata(path.parent / (path.name + ".metadata"))
            tags = [str(tag) for tag in tags]
            kind = next((tag.split(":", 1)[1] for tag in tags if tag.startswith("type:")), "file")
            if want_type and kind != want_type:
                continue
            haystack = " ".join([path.stem, path.name, *tags, *urls]).lower()
            if tokens and not all(token in haystack for token in tokens):
                continue
            if tag_filters and not all(item in haystack for item in tag_filters):
                continue
            title = next((tag.split(":", 1)[1] for tag in tags if tag.startswith("title:")), path.stem)
            url = next((item for item in urls if item), f"https://example.invalid/help/{path.stem}")
            file_hash = ""
            try:
                from SYS.utils import sha256_file

                file_hash = sha256_file(path)
            except Exception:
                file_hash = ""
            results.append(
                SearchResult(
                    table="help",
                    title=title,
                    path=str(path),
                    detail=path.name,
                    annotations=tags,
                    media_kind=kind,
                    tag=set(tags),
                    columns=[
                        ("Title", title),
                        ("File", path.name),
                        ("Type", kind),
                        ("Tags", ", ".join(tags)),
                    ],
                    full_metadata={
                        "plugin": "help",
                        "store": "help",
                        "instance": "help",
                        "path": str(path),
                        "hash": file_hash,
                        "tags": tags,
                        "title": title,
                        "url": url,
                        "note": "Practice file. .help -reset restores it.",
                    },
                )
            )
            results[-1].hash = file_hash
            results[-1].store = "help"
            results[-1].plugin = "help"
            results[-1].url = url
            if len(results) >= max(1, int(limit)):
                break
        return results

    def selector(self, selected_items, *, ctx, stage_is_last: bool = True, **_kwargs):
        if not stage_is_last or len(selected_items or []) != 1:
            return False
        item = selected_items[0]
        payload = item.to_dict() if hasattr(item, "to_dict") else (dict(item) if isinstance(item, dict) else {})
        if not isinstance(payload, dict):
            return False
        meta = payload.get("full_metadata") if isinstance(payload.get("full_metadata"), dict) else {}
        payload.setdefault("url", meta.get("url") or "https://example.invalid/help/sample")
        payload.setdefault("plugin", "help")
        payload.setdefault("note", meta.get("note") or "Practice file. .help -reset restores it.")
        from SYS.rich_display import render_item_details_panel

        title = str(payload.get("title") or "sample")
        render_item_details_panel(payload, title=f"Help: {title}")
        try:
            if hasattr(ctx, "set_last_result_items_only"):
                ctx.set_last_result_items_only([payload])
        except Exception:
            pass
        return True

    @staticmethod
    def _set_tag(path: Path, tag: str, *, present: bool) -> None:
        sidecar = path.parent / (path.name + ".metadata")
        _hash, tags, _urls = read_sidecar_metadata(sidecar)
        cleaned = [str(item) for item in tags if str(item).lower() != tag.lower()]
        if present:
            cleaned.append(tag)
        lines = ["[tags]", *cleaned]
        sidecar.write_text("\n".join(lines) + "\n", encoding="utf-8")
