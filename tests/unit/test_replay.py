import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness.artifacts import AttemptWriter, ReplayError
from harness.cache import RecordingLLM, ReplayLLM, digest, request_digest
from harness.llm import FakeLLM, PermanentLLMError
from harness.planner import plan_experiment
from harness.runner import AttemptIdentity
from harness.types import Reply, Usage


def ctx(n):
    return SimpleNamespace(call_id=str(n), request_seq=n)


@pytest.fixture
def recording(tmp_path):
    arm = plan_experiment(Path("experiments/smoke.yaml")).arms[0]
    source = AttemptIdentity("first", "react", "practice/is_palindrome", 0, 1)
    writer = AttemptWriter(tmp_path, source, 0)
    replies = [
        Reply({"role": "assistant", "content": s}, Usage(5, 7, 1, 1)) for s in ("one", "two")
    ]
    recorder = RecordingLLM(FakeLLM(replies), writer, arm)
    for n in (1, 2):
        recorder.chat([], [], ctx(n))
    replay = AttemptWriter(tmp_path, replace(source, run_id="second"), 0)
    replay.stage("model_request")
    return ReplayLLM(source, writer.path, replay, arm, dispatch=Mock(side_effect=AssertionError))


def test_equal_requests_have_distinct_ordered_replies(recording):
    for n, expected in enumerate(("one", "two"), 1):
        hit = recording.chat([], [], ctx(n))
        assert hit.message["content"] == expected
        assert hit.usage.replay_hits == 1 and hit.usage.upstream_requests == 0
    assert not list(recording.path.rglob("*.tmp"))
    with pytest.raises(ReplayError, match="missing requests"):
        recording.chat([], [], ctx(3))
    recording.dispatch.assert_not_called()


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("repeat", "wrong source"),
        ("prompt", "digest"),
        ("index", "sequence"),
        ("missing", "missing responses"),
        ("bad", "malformed responses"),
        ("usage", "malformed responses"),
        ("tools", "malformed responses"),
    ],
)
def test_no_fallback(recording, change, reason):
    response = recording.path / "responses" / "1.json"
    item = json.loads(response.read_text())
    if change == "repeat":
        recording.source = replace(recording.source, repeat=1)
    elif change == "missing":
        response.unlink()
    elif change == "index":
        item["index"] = 2
        response.write_text(json.dumps(item))
    elif change == "bad":
        response.write_text("{")
    elif change in ("usage", "tools"):
        if change == "usage":
            item["reply"]["usage"]["prompt_tokens"] = -1
        else:
            item["reply"]["message"]["tool_calls"] = [{}]
        item["reply_digest"] = digest(item["reply"])
        response.write_text(json.dumps(item))
    with pytest.raises(ReplayError, match=f"event 1: .*{reason}"):
        recording.chat([{"content": "changed"}] if change == "prompt" else [], [], ctx(1))
    recording.dispatch.assert_not_called()


def test_canonical_keys_array_order_and_errors(recording):
    arm = recording.arm
    assert request_digest(arm, [{"a": 1, "b": 2}], []) == request_digest(
        arm, [{"b": 2, "a": 1}], []
    )
    tools = [{"name": "a"}, {"name": "b"}]
    assert request_digest(arm, [], tools) != request_digest(arm, [], tools[::-1])
    assert request_digest(arm, [], []) != request_digest(
        replace(arm, sampling={"top_p": 1}), [], []
    )
    writer = recording.writer
    recorder = RecordingLLM(FakeLLM([PermanentLLMError("private")]), writer, arm)
    with pytest.raises(PermanentLLMError):
        recorder.chat([], [], ctx(1))
    assert not list((writer.path / "responses").iterdir())
    events = (writer.path / "events.jsonl").read_text()
    assert "model_error" in events and "private" not in events
