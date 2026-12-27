from __future__ import annotations

from SYS.result_table import Column, Row, Table
import medeia_api.server as server


def test_table_payload_returns_all_rows_without_100_row_cap(monkeypatch):
    table = Table(title="Hydrus: archive @ rpi")
    table.set_table_metadata({"total_results": 587})
    for idx in range(1, 588):
        table.rows.append(
            Row(
                columns=[
                    Column("Index", str(idx)),
                    Column("Title", f"Lecture {idx}"),
                    Column("Plugin", "hydrusnetwork"),
                    Column("Instance", "rpi"),
                ]
            )
        )

    monkeypatch.setattr("SYS.pipeline_state.get_last_result_table", lambda: table)
    monkeypatch.setattr("SYS.pipeline_state.get_last_result_items", lambda: [])

    payload = server._table_payload()
    assert payload["total"] == 587
    assert len(payload["rows"]) == 587
    assert len(payload["actions"]) == 587
    assert len(payload["row_sources"]) == 587
    assert payload["rows"][0][1] == "Lecture 1"
    assert payload["rows"][-1][1] == "Lecture 587"
