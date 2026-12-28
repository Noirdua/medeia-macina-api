from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

import pytest

from medeia_api import jobs_store, server
from SYS import pipeline_state as ps_mod


@pytest.fixture
def isolated_job_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    managed_dir = (tmp_path / "managed_downloads").resolve()
    managed_dir.mkdir(parents=True, exist_ok=True)
    local_store_default = (tmp_path / "local_library_default").resolve()
    local_store_default.mkdir(parents=True, exist_ok=True)
    local_store_books = (tmp_path / "local_library_books").resolve()
    local_store_books.mkdir(parents=True, exist_ok=True)
    history_file = tmp_path / "data" / "jobs_history.json"

    fake_config: Dict[str, Any] = {
        "download_path_default": str(managed_dir),
        "plugin": {
            "local": {
                "default": {"path": str(local_store_default)},
                "books": {"path": str(local_store_books)},
            }
        },
    }

    monkeypatch.setattr(server, "_download_output_dir", lambda: managed_dir)
    monkeypatch.setattr(
        server,
        "_local_plugin_storage_roots",
        lambda config=None: [local_store_default, local_store_books],
    )
    monkeypatch.setattr(jobs_store, "jobs_history_path", lambda: history_file)
    monkeypatch.setattr(server, "_JOBS", {})
    monkeypatch.setattr(server, "_JOBS_LOADED", True)
    monkeypatch.setattr(server, "_LATEST_JOB_ID", "")
    monkeypatch.setattr(server, "_JOB_NUMBER_COUNTER", 0)

    return {
        "managed_dir": managed_dir,
        "local_store_default": local_store_default,
        "local_store_books": local_store_books,
        "history_file": history_file,
        "config": fake_config,
    }


def _register_job(job_id: str, command: str, tokens: List[str], number: int = 1) -> Dict[str, Any]:
    job = {
        "id": job_id,
        "number": number,
        "status": "queued",
        "command": command,
        "error": "",
        "percent": 0,
        "status_text": "Queued",
        "created": 1.0,
        "updated": 1.0,
        "started": None,
        "finished": None,
        "stages": [
            {"index": 0, "label": "Download", "status": "", "percent": 0, "done": 0, "total": 0, "state": "queued"},
            {"index": 1, "label": "Upload", "status": "", "percent": 0, "done": 0, "total": 0, "state": "queued"},
        ],
        "transfers": {},
        "downloaded_files": [],
        "partial_failure": False,
        "events": [],
        "event_seq": 0,
        "result": None,
        "logs": "",
    }
    server._JOBS[job_id] = job
    server._LATEST_JOB_ID = job_id
    server._JOB_NUMBER_COUNTER = max(server._JOB_NUMBER_COUNTER, number)
    return job


def test_clean_completed_download_add_pipeline_deletes_files_sidecars_and_empty_subfolders(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    managed = isolated_job_env["managed_dir"]
    history_file = isolated_job_env["history_file"]

    # Root file + sidecars
    top_file = managed / "clip.mp4"
    top_file.write_bytes(b"video-data")
    top_meta = managed / "clip.mp4.metadata"
    top_meta.write_text("hash: abc", encoding="utf-8")
    top_tag = managed / "clip.mp4.tag"
    top_tag.write_text("title:clip", encoding="utf-8")
    top_notes = managed / "clip.mp4.notes"
    top_notes.write_text("note", encoding="utf-8")
    top_json = managed / "clip.mp4.json"
    top_json.write_text("{}", encoding="utf-8")

    # Archive.org-style nested subfolder file + sidecar
    ia_dir = managed / "archive_identifier" / "nested"
    ia_dir.mkdir(parents=True, exist_ok=True)
    ia_file = ia_dir / "book.pdf"
    ia_file.write_bytes(b"%PDF-1.4")
    ia_meta = ia_dir / "book.pdf.metadata"
    ia_meta.write_text("meta", encoding="utf-8")

    # Unrelated file in managed root must stay untouched
    unrelated = managed / "unrelated.txt"
    unrelated.write_text("keep me", encoding="utf-8")

    tokens = ["file", "-download", "-url", "https://example.com/item", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-clean", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(top_file)
        ps_mod.record_job_downloaded_file(ia_file)
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-clean", tokens, command, seed_items=None)

    # Downloaded files, sidecars, and empty subfolders are gone
    assert not top_file.exists()
    assert not top_meta.exists()
    assert not top_tag.exists()
    assert not top_notes.exists()
    assert not top_json.exists()
    assert not ia_file.exists()
    assert not ia_meta.exists()
    assert not ia_dir.exists()
    assert not (managed / "archive_identifier").exists()

    # Managed download folder itself and unrelated file remain intact
    assert managed.is_dir()
    assert unrelated.exists()

    # Job history and logs remain intact
    assert server._JOBS["job-clean"]["status"] == "completed"
    assert "[job #1] started:" in server._JOBS["job-clean"]["logs"]
    assert history_file.exists()
    saved = json.loads(history_file.read_text(encoding="utf-8"))
    assert any(j["id"] == "job-clean" and j["status"] == "completed" for j in saved["jobs"])


def test_failed_job_keeps_files_and_job_held_files_finds_subfolder_files(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    managed = isolated_job_env["managed_dir"]
    ia_dir = managed / "ia_item_123"
    ia_dir.mkdir(parents=True, exist_ok=True)
    ia_file = ia_dir / "scan.pdf"
    ia_file.write_bytes(b"pdf-bytes")

    tokens = ["file", "-download", "-url", "https://archive.org/details/ia_item_123", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-fail", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(ia_file)
        return {"ok": False, "code": 1, "error": "Upload failed", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-fail", tokens, command, seed_items=None)

    assert ia_file.exists()
    assert server._JOBS["job-fail"]["status"] == "failed"
    held = server._job_held_files(server._JOBS["job-fail"])
    assert held == [ia_file.resolve()]


def test_partial_add_failure_keeps_files_and_exposes_held_files(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    managed = isolated_job_env["managed_dir"]
    f1 = managed / "a.jpg"
    f2 = managed / "b.jpg"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")

    tokens = ["file", "-download", "-url", "https://example.com/gallery", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-partial-add", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(f1)
        ps_mod.record_job_downloaded_file(f2)
        ps_mod.mark_job_add_failure()
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-partial-add", tokens, command, seed_items=None)

    assert f1.exists() and f2.exists()
    assert server._JOBS["job-partial-add"]["partial_failure"] is True
    held = server._job_held_files(server._JOBS["job-partial-add"])
    assert set(held) == {f1.resolve(), f2.resolve()}


def test_failed_urls_download_partial_failure_keeps_files(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    managed = isolated_job_env["managed_dir"]
    f1 = managed / "good.pdf"
    f1.write_bytes(b"ok")

    tokens = ["file", "-download", "-url", "https://example.com/1", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-failed-urls", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(f1)
        ps_mod.mark_job_download_failure()
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-failed-urls", tokens, command, seed_items=None)

    assert f1.exists()
    assert server._JOBS["job-failed-urls"]["partial_failure"] is True


def test_cancelled_pipeline_keeps_files(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    managed = isolated_job_env["managed_dir"]
    f1 = managed / "dup.mp4"
    f1.write_bytes(b"dup")

    tokens = ["file", "-download", "-url", "https://example.com/dup", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-cancel", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(f1)
        ps_mod.request_pipeline_stop(reason="duplicate-url cancelled", exit_code=0)
        ps_mod.clear_pipeline_stop()
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-cancel", tokens, command, seed_items=None)

    assert f1.exists()
    assert server._JOBS["job-cancel"]["partial_failure"] is True


@pytest.mark.parametrize(
    "tokens",
    [
        # Plain download with no add stage
        ["file", "-download", "-url", "https://example.com/file.pdf"],
        ["download-file", "-url", "https://example.com/file.pdf"],
        # Explicit -path on download stage
        ["file", "-download", "-url", "https://example.com/file.pdf", "-path", "/tmp/custom", "|", "file", "-add", "-plugin", "hydrusnetwork"],
        ["file", "-download", "-url", "https://example.com/file.pdf", "--path=/tmp/custom", "|", "file", "-add", "-plugin", "hydrusnetwork"],
        # Explicit -storage on download stage
        ["file", "-download", "-url", "https://example.com/file.pdf", "-storage", "archive", "|", "file", "-add", "-plugin", "hydrusnetwork"],
        # Direct add of a user local file (no download stage)
        ["file", "-add", "-path", "/tmp/my_file.pdf", "-plugin", "hydrusnetwork"],
    ],
)
def test_non_eligible_pipelines_never_delete_files(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch, tokens: List[str]
):
    managed = isolated_job_env["managed_dir"]
    f1 = managed / "keep.pdf"
    f1.write_bytes(b"keep")

    command = " ".join(tokens)
    _register_job("job-keep", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(f1)
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-keep", tokens, command, seed_items=None)

    assert f1.exists()


def test_local_plugin_storage_folder_is_never_deleted(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    # Even if managed download dir overlaps with a local plugin storage root,
    # files inside any local plugin storage folder must never be deleted.
    local_books = isolated_job_env["local_store_books"]
    monkeypatch.setattr(server, "_download_output_dir", lambda: local_books.parent)

    stored_file = local_books / "my_book.pdf"
    stored_file.write_bytes(b"important library file")

    tokens = ["file", "-download", "-url", "https://example.com/book", "|", "file", "-add", "-plugin", "local"]
    command = " ".join(tokens)
    _register_job("job-local-protect", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(stored_file)
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-local-protect", tokens, command, seed_items=None)

    assert stored_file.exists()


def test_concurrent_job_owned_files_are_not_deleted(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch
):
    managed = isolated_job_env["managed_dir"]
    shared_dir = managed / "shared_folder"
    shared_dir.mkdir(parents=True, exist_ok=True)
    job1_file = shared_dir / "job1.pdf"
    job2_file = shared_dir / "job2.pdf"
    overlap_file = shared_dir / "overlap.pdf"
    job1_file.write_bytes(b"1")
    job2_file.write_bytes(b"2")
    overlap_file.write_bytes(b"overlap")

    # Another running job references job2_file and overlap_file
    other = _register_job("job-running", "file -download | file -add", ["file", "-download", "|", "file", "-add"], number=2)
    other["status"] = "running"
    other["downloaded_files"] = [str(job2_file), str(overlap_file)]

    tokens = ["file", "-download", "-url", "https://example.com/1", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-done", command, tokens, number=1)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(job1_file)
        ps_mod.record_job_downloaded_file(overlap_file)
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    server._run_job("job-done", tokens, command, seed_items=None)

    # Only job1's exclusive file was deleted; job2's file, overlap_file, and non-empty shared_dir remain
    assert not job1_file.exists()
    assert job2_file.exists()
    assert overlap_file.exists()
    assert shared_dir.is_dir()


def test_windows_file_lock_permission_error_logs_warning_and_keeps_job_completed(
    isolated_job_env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    managed = isolated_job_env["managed_dir"]
    locked_file = managed / "locked.mp4"
    locked_file.write_bytes(b"locked")

    tokens = ["file", "-download", "-url", "https://example.com/locked", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    command = " ".join(tokens)
    _register_job("job-locked", command, tokens)

    def fake_exec(_tokens, _cmd, use_current_state=True):
        ps_mod.record_job_downloaded_file(locked_file)
        return {"ok": True, "code": 0, "error": "", "command": _cmd}

    real_unlink = Path.unlink

    def flaky_unlink(self: Path, *args, **kwargs):
        if self.resolve() == locked_file.resolve():
            raise PermissionError("WinError 32: file is being used by another process")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(server, "_execute_tokens_payload", fake_exec)
    monkeypatch.setattr(Path, "unlink", flaky_unlink)

    with caplog.at_level(logging.WARNING, logger="medeia_api.server"):
        server._run_job("job-locked", tokens, command, seed_items=None)

    assert server._JOBS["job-locked"]["status"] == "completed"
    assert locked_file.exists()
    assert any("Could not delete completed job file" in rec.message for rec in caplog.records)


def test_download_cmdlet_does_not_record_explicit_local_source_or_explicit_path(
    tmp_path: Path,
):
    from cmdlet.file.download_core import Download_File

    dl = Download_File()
    user_file = tmp_path / "user_own.pdf"
    user_file.write_bytes(b"user-data")

    state = ps_mod.PipelineState()
    with ps_mod.use_pipeline_state(state):
        # Local source flag must not be recorded
        dl._current_run_explicit_destination = False
        dl._record_download_item({"path": str(user_file), "_local_source": True})
        assert state.job_downloaded_files == []

        # Explicit -path / -storage run must not be recorded
        dl._current_run_explicit_destination = True
        dl._record_download_item({"path": str(user_file)})
        assert state.job_downloaded_files == []

        # Normal managed download IS recorded
        dl._current_run_explicit_destination = False
        dl._record_download_item({"path": str(user_file)})
        assert state.job_downloaded_files == [str(user_file)]


def test_local_plugin_storage_roots_detects_single_and_multi_instance(tmp_path: Path):
    single_dir = (tmp_path / "single_local").resolve()
    single_dir.mkdir()
    single_cfg = {"plugin": {"local": {"path": str(single_dir)}}}
    assert server._local_plugin_storage_roots(single_cfg) == [single_dir]

    multi_a = (tmp_path / "multi_a").resolve()
    multi_b = (tmp_path / "multi_b").resolve()
    multi_a.mkdir()
    multi_b.mkdir()
    multi_cfg = {
        "plugin": {
            "local": {
                "default": {"path": str(multi_a)},
                "archive": {"path": str(multi_b)},
            }
        }
    }
    assert set(server._local_plugin_storage_roots(multi_cfg)) == {multi_a, multi_b}


def test_is_managed_download_to_store_pipeline_variants():
    assert server._is_managed_download_to_store_pipeline(
        ["@1", "|", "file", "-download", "|", "file", "-add", "-plugin", "hydrusnetwork"]
    )
    assert server._is_managed_download_to_store_pipeline(
        ["download-file", "-url", "https://example.com/a.pdf", "|", "add-file", "-plugin", "hydrusnetwork"]
    )
    assert not server._is_managed_download_to_store_pipeline(
        ["file", "-add", "-plugin", "hydrusnetwork", "|", "file", "-download"]
    )
