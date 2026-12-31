"""Freeze both packs independently of the original ten-task B1 plan."""

import json
from pathlib import Path

from harness.scorers.tools import ToolSession
from harness.tasks import load_pack
from harness.validate_pack import validate_tool_controls


def test_frozen_m6_packs():
    inventory = json.loads(Path("experiments/m6_inventory.json").read_text())
    for name, count in [("coding", 20), ("tools", 15)]:
        tasks = load_pack(Path("tasks") / name)
        assert len(tasks) == len({t.content_digest for t in tasks}) == count
        assert {t.id: t.task_digest for t in tasks} == inventory[name]
    for prefix in ("api_", "data_"):
        assert sum(key.startswith(prefix) for key in inventory["coding"]) == 5
    for key in inventory["tools"]:
        assert validate_tool_controls(Path("tasks/tools") / key) >= 3


def test_tool_read_is_required_and_mutable_state_is_private():
    directory = Path("tasks/tools/archive_ticket")
    session = ToolSession(directory)
    result = session.invoke_tool("r", "get_value", {"key": "ticket"})
    result["value"].clear()
    assert session.service.final_state()["ticket"]["id"] == 91
    for index, (name, args) in enumerate(session.spec["rejected"]):
        session.invoke_tool(str(index), name, args)
    assert session.service.final_state() == session.spec["expected"]
    assert not session.grade("done").correctness
