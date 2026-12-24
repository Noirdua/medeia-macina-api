from SYS.pipeline_state import (
    restore_result_navigation,
    set_last_result_table,
    set_last_result_table_overlay,
    snapshot_result_navigation,
)
from SYS.pipeline_state import _get_pipeline_state


def test_details_refresh_does_not_add_a_back_step():
    state = _get_pipeline_state()
    state.result_table_history.clear()
    state.result_table_forward.clear()
    state.last_result_table = None
    state.last_result_items = []
    state.last_result_subject = None
    state.display_table = None
    state.display_items = []
    state.display_subject = None

    search = object()
    set_last_result_table(search, ["a", "b"])
    set_last_result_table_overlay(None, ["a"], subject="a")
    before = snapshot_result_navigation()

    set_last_result_table(object(), ["a"])

    restore_result_navigation(before)

    assert state.last_result_table is search
    assert state.last_result_items == ["a", "b"]
    assert state.display_subject == "a"
    assert state.result_table_history == []
