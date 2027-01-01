import copy

import pytest

from cmdlet import _shared as sh
from medeia_api.details_relations import normalize_details_relations
from test_details_extras import A, B, TOKEN, _Client, _Hydrus, _get, serve  # noqa: F401


def payload(king=A, duplicates=True):
    groups = []
    if duplicates:
        groups.append({"kind": "duplicates", "label": "Duplicates", "count": 1, "items": [
            {"hash": A, "is_self": True, "is_king": True},
            {"hash": B, "is_self": False, "is_king": False},
        ]})
    groups.append({"kind": "alternates", "label": "Alternates", "count": 1, "items": [
        {"hash": A, "is_self": True, "is_king": True},
        {"hash": B, "is_self": False, "is_king": False, "clip_role": "clip", "clip_label": "Clip · p.76"},
    ]})
    return {"ok": True, "notes": [], "relations": {"supported": True, "king": king, "is_king": True, "groups": groups}}


def test_legacy_alternates_are_normalized_without_changing_cache():
    original = payload(duplicates=False)
    saved = copy.deepcopy(original)
    result = normalize_details_relations(original, A)
    assert original == saved
    rel = result["relations"]
    assert rel["is_king"] is False and rel["king"] == ""
    assert not any(i["is_king"] for i in rel["groups"][0]["items"])
    assert rel["groups"][0]["items"][1]["clip_label"] == "Clip · p.76"


@pytest.mark.parametrize("king", [None, "", "unknown", "f" * 64])
def test_unknown_king(king):
    rel = normalize_details_relations(payload(king=king), A)["relations"]
    assert rel["king"] == "" and rel["is_king"] is False
    assert not any(i["is_king"] for g in rel["groups"] for i in g["items"])


def test_duplicate_king_remains():
    rel = normalize_details_relations(payload(), A)["relations"]
    assert rel["is_king"] is True
    assert rel["groups"][0]["items"][0]["is_king"] is True
    assert rel["groups"][1]["items"][0]["is_king"] is False


def test_endpoint_current_file_without_duplicates_is_not_king(serve, monkeypatch):
    from plugins.hydrusnetwork import details_extras

    details_extras.clear_cache()
    monkeypatch.setattr(_Client, "get_file_relationships", lambda self, h: {
        "file_relationships": {A: {"is_king": True, "king": A, "8": [], "3": [B]}}
    })
    backend = _Hydrus()
    original = backend._client._get

    def get(endpoint, query=None):
        data = original(endpoint, query)
        for item in data["metadata"]:
            if item["hash"] == B:
                item["tags"]["s"]["display_tags"]["0"] += ["clip-of:" + A, "clip-page:76"]
        return data

    backend._client._get = get
    monkeypatch.setattr(sh, "get_preferred_store_backend", lambda *a, **k: (backend, None, None))
    try:
        port = serve()
        status, body = _get(port, f"/details/extras?instance=rpi&hash={A}", TOKEN)
        assert status == 200
        rel = body["relations"]
        assert rel["is_king"] is False and rel["king"] == ""
        items = {i["hash"]: i for i in rel["groups"][0]["items"]}
        assert items[A]["is_self"] is True and items[A]["is_king"] is False
        assert items[B]["clip_label"] == "Clip · p.76"
    finally:
        details_extras.clear_cache()
