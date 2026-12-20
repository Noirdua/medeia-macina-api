from __future__ import annotations

from medeia_api.job_logs import JobLogStream, clean_job_logs, tail_log_line


def test_job_log_stream_is_bounded_and_cleanable():
    stream = JobLogStream(limit=64)
    stream.write("abc\n")
    stream.write("\x1b[31mdefghi\x1b[0m")
    assert stream.text().endswith("defghi\x1b[0m")
    cleaned = clean_job_logs(stream.text())
    assert "\x1b" not in cleaned
    assert cleaned == "abc\ndefghi"

    bounded = JobLogStream(limit=5)
    bounded.write("1234567890")
    assert bounded.text() == "67890"


def test_tail_log_line_prefers_error_and_ignores_panel_metadata():
    log = (
        "┌─ panel ─┐\n"
        "│body_length 12│\n"
        "url https://example.com\n"
        "plain message\n"
        "Download failed: network unreachable\n"
    )
    assert tail_log_line(log) == "Download failed: network unreachable"


def test_pipeline_executor_consumes_stop_request():
    from SYS.pipeline_executor import PipelineExecutor

    class DummyCtx:
        def __init__(self, request):
            self.request = request
            self.cleared = False

        def get_pipeline_stop(self):
            return self.request

        def clear_pipeline_stop(self):
            self.cleared = True

    executor = PipelineExecutor()
    ctx = DummyCtx({"reason": "duplicate-url cancelled", "exit_code": 0})
    status, error, code = executor._consume_pipeline_stop(ctx, "file")
    assert (status, error, code) == ("completed", "", 0)
    assert ctx.cleared

    ctx = DummyCtx({"reason": "bad state", "exit_code": 7})
    status, error, code = executor._consume_pipeline_stop(ctx, "file")
    assert status == "failed" and error == "bad state" and code == 7

    ctx = DummyCtx(None)
    assert executor._consume_pipeline_stop(ctx, "file") == (None, "", 0)
