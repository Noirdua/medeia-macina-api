from __future__ import annotations

from pathlib import Path

import pytest

from SYS import pipeline as pipeline_ctx
from SYS import pipeline_state as pipeline_state_mod
from SYS.result_table import Table


def test_result_table_selection_is_disabled_in_background_job():
    state = pipeline_state_mod.PipelineState()
    state.background_job = True
    token = pipeline_state_mod._CTX_STATE.set(state)
    try:
        assert pipeline_ctx.is_background_job() is True
        table = Table("Background")
        assert table.select_interactive("Select") is None
        assert table.select_option("missing") is None
    finally:
        pipeline_state_mod._CTX_STATE.reset(token)


def test_playwright_stdin_interactive_false_in_background_job():
    from plugins.playwright import screenshot

    state = pipeline_state_mod.PipelineState()
    state.background_job = True
    token = pipeline_state_mod._CTX_STATE.set(state)
    try:
        assert screenshot._stdin_interactive() is False
    finally:
        pipeline_state_mod._CTX_STATE.reset(token)


def test_api_plugin_copies_match_plugin_source():
    api_root = Path(__file__).resolve().parents[1]
    api_plugins = api_root / "plugins"
    source_plugins = api_root.parent / "Medeia-Macina-Plugin"
    if not source_plugins.is_dir():
        pytest.skip("sibling Medeia-Macina-Plugin checkout not present")
    mismatches = []
    for path in api_plugins.rglob("*.py"):
        rel = path.relative_to(api_plugins)
        if "__pycache__" in rel.parts:
            continue
        source = source_plugins / rel
        if source.exists() and path.read_bytes() != source.read_bytes():
            mismatches.append(str(rel))
    assert not mismatches, f"Plugin copies out of sync with source: {mismatches}"
