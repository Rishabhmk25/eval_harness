"""Docker integration tests for T1.1a container lifecycle."""

from __future__ import annotations

import json
import subprocess
import uuid

import pytest

from harness.sandbox import (
    HARNESS_LABEL_PREFIX,
    ContainerConfig,
    ContainerSandbox,
    ResourceLabels,
)


@pytest.mark.docker
def test_container_lifecycle_labels_and_exception_cleanup() -> None:
    run_id = f"t11a-{uuid.uuid4().hex[:8]}"
    labels = ResourceLabels(
        run_id=run_id,
        role="agent",
        arm_id="react",
        task_key="practice/is_palindrome",
        repeat=0,
        attempt_number=1,
    )
    config = ContainerConfig(
        image="eval-harness-react:base",
        labels=labels,
        name=f"eval-harness-{run_id}",
    )
    container_id: str | None = None

    with pytest.raises(RuntimeError, match="trigger cleanup"):
        with ContainerSandbox(config) as sb:
            container_id = sb.container_id
            assert container_id is not None

            # Verify exec runs as a separate process (not PID 1).
            pid_proc = sb.exec(["python", "-c", "import os; print(os.getpid())"], timeout_s=10.0)
            assert pid_proc.returncode == 0
            assert int(pid_proc.stdout.decode("utf-8").strip()) != 1

            # Verify ownership labels are present on the container.
            inspect = subprocess.run(
                ["docker", "inspect", container_id],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            info = json.loads(inspect.stdout)[0]
            actual_labels = info["Config"]["Labels"]
            for key, value in labels.to_dict().items():
                assert actual_labels.get(key) == value
            assert (
                actual_labels[f"{HARNESS_LABEL_PREFIX}.attempt_key"]
                == f"{run_id}/react/practice/is_palindrome/0/attempt-1"
            )

            raise RuntimeError("trigger cleanup")

    assert container_id is not None
    check = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"id={container_id}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert check.stdout.strip() == ""
