"""Unit tests for T3.3.1 central event ordering and T3.3.2 trace coverage."""

from __future__ import annotations

import pytest

from harness.events import EventLog, argument_digest


def test_central_ordering_across_sources_and_matched_call_ids() -> None:
    now = [0.0]

    def clock() -> float:
        now[0] += 0.01
        return now[0]

    log = EventLog("att-1", clock=clock)
    log.emit(kind="setup", source="runner", summary="staged starter")
    log.record_model(
        call_id="call-1",
        source="gateway",
        summary="chat completion",
        prompt_tokens=100,
        completion_tokens=20,
        transmission_index=1,
    )
    log.record_wait(duration_s=1.2, reason="rpm", call_id="call-1")
    log.record_retry(attempt=2, reason="429", call_id="call-1")
    log.record_tool(
        call_id="tc-1",
        name="write_file",
        arguments={"path": "solution.py", "text": "x=1"},
        status="ok",
        parent_id="call-1",
    )
    log.record_edit(path="solution.py", content_digest="sha256:abc", call_id="tc-1")
    log.record_grade(correctness=True, reason="passed")

    assert [e.seq for e in log.events] == [1, 2, 3, 4, 5, 6, 7]
    assert [e.source for e in log.events] == [
        "runner",
        "gateway",
        "gateway",
        "gateway",
        "adapter",
        "adapter",
        "grader",
    ]
    assert {e.call_id for e in log.events if e.source == "gateway"} == {"call-1"}
    assert "sha256:" in log.events[4].summary
    assert argument_digest({"b": 1, "a": 2}) == argument_digest({"a": 2, "b": 1})


def test_rejects_invalid_event_source() -> None:
    log = EventLog("att-1")
    with pytest.raises(ValueError, match="Invalid event source"):
        log.emit(kind="weird", source="untrusted")


def test_sensitive_trace_keeps_gaps_and_truncation(tmp_path, monkeypatch):
    import json
    from dataclasses import asdict, replace

    from harness.artifacts import AttemptWriter
    from harness.events import read_trace
    from harness.runner import AttemptIdentity

    secret = "seeded-private-value"
    collected = []
    log = EventLog("trace", secrets=[secret], sink=collected.append)
    first = log.emit(
        kind="retry",
        source="gateway",
        summary=f"retry {secret}",
        payload_ref=f"private/{secret}",
        call_id="c1",
    )
    assert secret not in repr((first, log.events, collected))
    assert first.summary == "retry [REDACTED]"
    monkeypatch.setenv("TEST_API_KEY", secret)
    writer = AttemptWriter(tmp_path, AttemptIdentity("r", "react", "practice/task", 0, 1), 0)
    writer.event(replace(first, summary=f"error {secret} Authorization: Bearer abc123"))
    path = writer.path / "events.jsonl"
    saved = path.read_text()
    assert secret not in saved and "abc123" not in saved
    assert "Authorization" not in saved
    with path.open("a") as stream:
        stream.write(
            json.dumps(asdict(replace(first, seq=3, summary='{"api_key":"private"}'))) + "\n"
        )
        stream.write('{"seq":4,"summary":"' + secret)
    trace = read_trace(path)
    assert [e.seq for e in trace.events] == [1, 3]
    assert trace.issues == ("missing events 2–2", "truncated record at line 3")
    assert secret not in repr(trace) and 'private"' not in trace.events[1].summary
    assert read_trace(tmp_path / "absent").issues == ("missing event log",)
