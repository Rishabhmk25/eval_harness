"""Run the public schemas through the real ReAct boundary with scripted replies."""

import json
import uuid
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from harness.adapters.react import ReActAdapter
from harness.llm import FakeLLM
from harness.runner import AttemptIdentity, run_single_attempt
from harness.sandbox import ContainerConfig, ContainerSandbox
from harness.tasks import load_pack
from harness.types import Reply, Usage

pytestmark = pytest.mark.docker


def test_pack_controls():
    root = Path("tasks/tools")
    categories = Counter()
    for task in load_pack(root):
        folder = root / task.id
        scenario = yaml.safe_load((folder / "hidden/scenario.yaml").read_text())
        categories[scenario["category"]] += 1
        schemas = json.loads((folder / "starter/tools.json").read_text())
        for calls, expected in [
            *((c, True) for c in scenario["accepted"]),
            (scenario["rejected"], False),
        ]:
            replies = []
            for index, (name, args) in enumerate(calls):
                fn = {"name": name, "arguments": json.dumps(args)}
                call = {"id": str(index), "type": "function", "function": fn}
                replies.append(Reply({"role": "assistant", "tool_calls": [call]}, Usage()))
            replies.append(Reply({"role": "assistant", "content": scenario["answer"]}, Usage()))
            llm = FakeLLM(replies)
            identity = AttemptIdentity(uuid.uuid4().hex, "react", task.task_key, 0, 1)
            execution = run_single_attempt(
                identity,
                task,
                folder,
                ReActAdapter(),
                llm,
                lambda labels: ContainerSandbox(ContainerConfig("eval-harness-react:base", labels)),
                Mock(),
            )
            assert execution.grade.correctness is expected, task.task_key
            assert llm.calls[0]["tools"] == schemas
            assert len(llm.calls) == len(calls) + 1
    assert categories == {"argument": 10, "workflow": 5}
