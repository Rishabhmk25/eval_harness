"""Collection must wait for active writers and propagate infrastructure errors."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.sandbox import ContainerConfig, ContainerSandbox, DockerError, ResourceLabels
from harness.scorers.coding import collect_submission
from harness.tasks import load_task

TASK = load_task(Path("tasks/practice/is_palindrome"))


def test_collection_waits_for_writer_and_removes_agent() -> None:
    client = Mock()
    writing = threading.Event()
    release = threading.Event()
    collecting = threading.Event()
    operations = []

    def run(args: list[str], **kwargs: object) -> Mock:
        operations.append(args[0])
        if args[-1] == "writer":
            writing.set()
            assert release.wait(5)
            return Mock(returncode=0, stdout=b"", stderr=b"\0harness-exit:0")
        return Mock(returncode=0, stdout=b"complete", stderr=b"")

    client.run.side_effect = run
    config = ContainerConfig(image="test", labels=ResourceLabels(run_id="r", role="agent"))
    with ContainerSandbox(config, client=client) as agent, ThreadPoolExecutor(2) as pool:

        def collect() -> None:
            collecting.set()
            assert collect_submission(TASK, agent).files == {"solution.py": "complete"}

        writer = pool.submit(agent.exec, ["writer"], timeout_s=5)
        assert writing.wait(5)
        reader = pool.submit(collect)
        try:
            assert collecting.wait(5)
            assert operations == ["run", "exec"]
        finally:
            release.set()
        writer.result()
        reader.result()
    assert operations == ["run", "exec", "exec", "rm"]


def test_daemon_failure_aborts_collection() -> None:
    client = Mock()
    client.run.side_effect = [
        Mock(returncode=0, stdout=b"cid", stderr=b""),
        DockerError("daemon unavailable", returncode=125),
        Mock(returncode=0),
    ]
    config = ContainerConfig(image="test", labels=ResourceLabels(run_id="r", role="agent"))
    with ContainerSandbox(config, client=client) as agent:
        with pytest.raises(DockerError, match="daemon unavailable"):
            collect_submission(TASK, agent)
        assert agent.container_id is None
