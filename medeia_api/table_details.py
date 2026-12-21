"""Item detail payload construction from metadata."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .file_access import resolve_view_file
from .row_helpers import _hydrus_session_url, _plugin_profile, _raw_url_items, _strip_url_keys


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
            "delete_file": bool(local_file_path) or bool(profile.get("delete_file")),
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
