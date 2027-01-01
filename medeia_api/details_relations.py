"""Normalize relationship data returned by current and older Hydrus plugins."""
from typing import Any, Dict


def _hash(value: Any) -> str:
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if len(text) == 64 and all(c in "0123456789abcdef" for c in text) else ""


def normalize_details_relations(result: Dict[str, Any], file_hash: str) -> Dict[str, Any]:
    relations = result.get("relations")
    if not isinstance(relations, dict):
        return result
    groups = relations.get("groups")
    if not isinstance(groups, list):
        groups = []

    king = _hash(relations.get("king"))
    valid_king = ""
    for group in groups:
        if not isinstance(group, dict) or group.get("kind") != "duplicates":
            continue
        items = group.get("items") or []
        if not isinstance(items, list):
            continue
        members = {_hash(item.get("hash")) for item in items if isinstance(item, dict)} - {""}
        if king and king in members and any(h != file_hash for h in members):
            valid_king = king

    normalized_groups = []
    for group in groups:
        if not isinstance(group, dict):
            normalized_groups.append(group)
            continue
        copy = dict(group)
        items = group.get("items")
        if isinstance(items, list):
            copy["items"] = [
                dict(item, is_king=bool(valid_king and group.get("kind") == "duplicates" and _hash(item.get("hash")) == valid_king))
                if isinstance(item, dict) else item
                for item in items
            ]
        normalized_groups.append(copy)

    normalized = dict(relations)
    normalized.update({
        "king": valid_king,
        "is_king": bool(valid_king and valid_king == file_hash),
        "groups": normalized_groups,
    })
    out = dict(result)
    out["relations"] = normalized
    return out
