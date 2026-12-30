from __future__ import annotations

import copy
from contextlib import contextmanager
from pathlib import Path

import pytest

from medeia_api import jobs_store, server
from SYS import config as sys_config
from tests.test_completed_job_file_cleanup import _register_job


@pytest.fixture
def job_env(tmp_path, monkeypatch):
    managed = tmp_path / "downloads"
    library = tmp_path / "library"
    managed.mkdir()
    library.mkdir()
    cfg = {
        "download_path_default": str(managed),
        "plugin": {"local": {"default": {"path": str(library)}}},
    }
    monkeypatch.setattr(sys_config, "_CONFIG_CACHE", copy.deepcopy(cfg))
    monkeypatch.setattr(server, "_download_output_dir", lambda: managed)
    monkeypatch.setattr(server, "_local_plugin_storage_roots", lambda config=None: [library])
    monkeypatch.setattr(jobs_store, "jobs_history_path", lambda: tmp_path / "jobs_history.json")
    monkeypatch.setattr(server, "_JOBS", {})
    monkeypatch.setattr(server, "_JOBS_LOADED", True)
    monkeypatch.setattr(server, "_LATEST_JOB_ID", "")
    monkeypatch.setattr(server, "_JOB_NUMBER_COUNTER", 0)

    from SYS.pipeline_executor import PipelineExecutor

    monkeypatch.setattr(
        server,
        "_PIPELINE_EXECUTOR",
        PipelineExecutor(config_loader=type("L", (), {"load": lambda self: copy.deepcopy(cfg)})()),
    )
    return managed, library, cfg


@pytest.mark.parametrize(
    "mode",
    ["alldebrid", "silent", "duplicates", "duplicates-silent", "direct-export"],
)
def test_multi_url_download_and_local_add_reports_every_file(job_env, monkeypatch, mode):
    managed, library, cfg = job_env
    from API.HTTP import HTTPClient
    from cmdlet.file import download_core

    names = ["one.txt", "two.txt", "three.txt"]
    files = {
        "one.txt": b"first file",
        "two.txt": b"second file content",
        "three.txt": b"third file, a little longer",
    }
    duplicates = mode.startswith("duplicates")
    if duplicates:
        urls = [f"https://example.invalid/folder{i}/same.txt" for i in range(3)]
        by_url = dict(zip(urls, (files[name] for name in names)))
        expected = [
            ("same.txt", len(files["one.txt"])),
            ("same (2).txt", len(files["two.txt"])),
            ("same (3).txt", len(files["three.txt"])),
        ]
    else:
        urls = [f"https://example.invalid/folder/{name}" for name in names]
        by_url = {url: files[name] for url, name in zip(urls, names)}
        expected = [(name, len(files[name])) for name in names]

    class Provider:
        def download_url(self, url, output_dir, **kwargs):
            output = library if mode == "direct-export" else Path(output_dir)
            if duplicates:
                # Same filename from different folders: keep each download separate.
                output = output / str(url).rsplit("/", 2)[-2]

            output.mkdir(parents=True, exist_ok=True)
            path = output / str(url).rsplit("/", 1)[-1]
            path.write_bytes(by_url[str(url)])
            progress = kwargs.get("progress")
            if mode == "duplicates" and progress is not None:
                size = len(by_url[str(url)])
                progress.begin_transfer(label=path.name, total=size)
                progress.update_transfer(label=path.name, completed=size, total=size)
                progress.finish_transfer(label=path.name)
            return path

    if mode == "alldebrid":
        from PluginCore.registry import get_plugin

        cfg["plugin"]["alldebrid"] = {"api_key": "test-key"}
        real = get_plugin("alldebrid", cfg)
        mod = __import__(type(real).__module__, fromlist=["x"])
        monkeypatch.setattr(mod, "_get_debrid_api_key", lambda config: "test-key")
        api_mod = __import__(mod.__name__ + ".api", fromlist=["x"])

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def resolve_unlock_link(self, target, **kwargs):
                return str(target).replace("/folder/", "/unlocked/")

        class Resp:
            def __init__(self, data):
                self.data = data
                self.headers = {"content-length": str(len(data))}

            def raise_for_status(self):
                pass

            def iter_bytes(self, *args):
                yield self.data

        @contextmanager
        def stream(self, method, url, **kwargs):
            yield Resp(files[str(url).rsplit("/", 1)[-1]])

        monkeypatch.setattr(api_mod, "AllDebridClient", FakeClient)
        monkeypatch.setattr(HTTPClient, "_request_stream", stream)
        load_provider = lambda name, config=None: get_plugin(name, config)
    else:
        load_provider = lambda name, config=None: Provider()

    monkeypatch.setattr(
        download_core.Download_File,
        "_load_provider_registry",
        staticmethod(
            lambda: {
                "get_plugin": load_provider,
                "match_plugin_name_for_url": lambda url: "alldebrid",
            }
        ),
    )

    if mode == "direct-export":
        from cmdlet.file.add_core import Add_File

        original = Add_File._resolve_source

        def resolve_into_library(*args, **kwargs):
            media_path, file_hash, temp_dir = original(*args, **kwargs)
            pipe_obj = args[2] if len(args) > 2 else kwargs["pipe_obj"]
            pipe_obj.extra = dict(pipe_obj.extra or {})
            pipe_obj.extra["_direct_export_download"] = True
            return media_path, file_hash, temp_dir

        monkeypatch.setattr(Add_File, "_resolve_source", staticmethod(resolve_into_library))

    tokens = ["file", "-download"]
    for url in urls:
        tokens += ["-url", url]
    tokens += ["|", "file", "-add", "-plugin", "local", "-instance", str(library)]
    command = " ".join(tokens)
    _register_job("multi", command, tokens)
    server._run_job("multi", tokens, command, seed_items=None)
    job = server._JOBS["multi"]

    assert job["status"] == "completed", job.get("error")
    transfers = list(job["transfers"].values())
    assert [(t["label"], t["total"]) for t in transfers] == expected
    for transfer in transfers:
        assert transfer["state"] == "done"
        assert transfer["percent"] == 100
        assert transfer["completed"] == transfer["total"]

    download, upload = job["stages"]
    assert (download["done"], download["total"], download["state"]) == (3, 3, "done")
    assert (upload["done"], upload["total"], upload["state"]) == (3, 3, "done")
    assert download["percent"] == upload["percent"] == 100

    upload_events = [
        event
        for event in job["events"]
        if event.get("pipe_index") == 1 and event.get("event") in {"pipe-emit", "pipe-finish"}
    ]
    assert [e["completed"] for e in upload_events if e["event"] == "pipe-emit"] == [1, 2, 3]
    assert upload_events
    assert all(e["total"] == 3 and e["completed"] <= 3 for e in upload_events)

    events = job["events"]
    last_upload = max(
        i for i, e in enumerate(events) if e.get("pipe_index") == 1 and e.get("event") == "pipe-emit"
    )
    assert not any(
        e.get("pipe_index") == 1
        and (
            e.get("event") == "pipe-finish"
            or (e.get("event") == "pipe-percent" and e.get("percent") == 100)
        )
        for e in events[:last_upload]
    )

    statuses = [e["text"] for e in events if e.get("event") == "status" and e.get("pipe_index") == 1]
    for index, (label, _) in enumerate(expected, 1):
        matching = [text for text in statuses if text.startswith(f"local: file {index}/3 · writing metadata for ")]
        assert matching, statuses

    saved = [p for p in library.rglob("*") if p.is_file() and not p.name.endswith(".metadata")]
    assert sorted(p.read_bytes() for p in saved if p.read_bytes() in files.values()) == sorted(files.values())
    if mode != "direct-export":
        assert not [p for p in managed.rglob("*") if p.is_file() and p.name in {*names, "same.txt"}]


@pytest.mark.parametrize("headless", [False, True])
def test_terminal_render_stops_only_interactive_progress(monkeypatch, headless):
    from SYS import models
    from SYS import pipeline as ctx
    from cmdlet.file import add_storage

    class TerminalProgress:
        def __init__(self):
            self.calls = []

        def finish_pipe(self, index, force_complete=False):
            self.calls.append(("finish", index, force_complete))

        def stop(self):
            self.calls.append(("stop",))

    events = []
    progress = models.HeadlessPipelineProgress(["upload"]) if headless else TerminalProgress()
    if headless:
        progress.set_event_callback(events.append)
        progress.begin_pipe(0, total_items=3)
    stage = models.PipelineStageContext(stage_index=0, total_stages=1, pipe_index=0)
    current = {"progress": progress}
    monkeypatch.setattr(ctx, "get_live_progress", lambda: current["progress"])
    monkeypatch.setattr(ctx, "set_live_progress", lambda value: current.update(progress=value))
    monkeypatch.setattr(ctx, "get_stage_context", lambda: stage)
    displayed = []
    from cmdlet import _shared

    monkeypatch.setattr(_shared, "display_and_persist_items", lambda items, **kwargs: displayed.extend(items))

    add_storage._emit_pipe_object(models.PipeObject(hash="abc", store="local", path="one.txt"))

    assert len(displayed) == 1
    if headless:
        assert current["progress"] is progress
        assert not any(e["event"] == "pipe-finish" for e in events)
    else:
        assert current["progress"] is None
        assert progress.calls == [("finish", 0, True), ("stop",)]
