"""Docker container lifecycle management for the Agent Eval Harness.

Implements T1.1a: trusted long-lived PID 1 with separate exec'd processes,
ownership labels for recovery, and bounded Docker client calls.

This module intentionally stays independent of ``harness.types`` and
``harness.tasks`` so T1.1 can be developed and tested standalone.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from types import TracebackType
from typing import Protocol

HARNESS_LABEL_PREFIX = "io.eval-harness"
DEFAULT_NAMESPACE = "eval-harness"
DEFAULT_PROJECT_ID = "eval-harness"
DEFAULT_CONTROL_TIMEOUT_S = 30.0
DEFAULT_CLEANUP_GRACE_S = 5.0
DEFAULT_PID1_COMMAND: tuple[str, ...] = ("sleep", "infinity")


class DockerError(RuntimeError):
    """Raised when a Docker control command fails."""

    def __init__(
        self,
        message: str,
        *,
        argv: Sequence[str] = (),
        returncode: int | None = None,
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr = stderr


class DockerTimeoutError(DockerError):
    """Raised when a Docker client call exceeds its timeout bound."""

    def __init__(
        self,
        message: str,
        *,
        argv: Sequence[str] = (),
        timeout_s: float,
    ) -> None:
        super().__init__(message, argv=argv)
        self.timeout_s = timeout_s


@dataclass(frozen=True)
class ResourceLabels:
    """Ownership labels applied to harness containers and networks for recovery."""

    run_id: str
    role: str
    project: str = DEFAULT_PROJECT_ID
    namespace: str = DEFAULT_NAMESPACE
    arm_id: str | None = None
    task_key: str | None = None
    repeat: int | None = None
    attempt_number: int | None = None
    account_alias: str | None = None

    def __post_init__(self) -> None:
        if not self.run_id or not self.run_id.strip():
            raise ValueError("run_id must be non-empty")
        if not self.role or not self.role.strip():
            raise ValueError("role must be non-empty")
        if not self.project or not self.project.strip():
            raise ValueError("project must be non-empty")
        if not self.namespace or not self.namespace.strip():
            raise ValueError("namespace must be non-empty")

    @property
    def trial_key(self) -> str | None:
        if self.arm_id is None or self.task_key is None or self.repeat is None:
            return None
        return f"{self.run_id}/{self.arm_id}/{self.task_key}/{self.repeat}"

    @property
    def attempt_key(self) -> str | None:
        trial = self.trial_key
        if trial is None or self.attempt_number is None:
            return None
        return f"{trial}/attempt-{self.attempt_number}"

    def to_dict(self) -> dict[str, str]:
        labels = {
            f"{self.namespace}.managed": "true",
            f"{HARNESS_LABEL_PREFIX}.namespace": self.namespace,
            f"{HARNESS_LABEL_PREFIX}.project": self.project,
            f"{HARNESS_LABEL_PREFIX}.run_id": self.run_id,
            f"{HARNESS_LABEL_PREFIX}.role": self.role,
        }
        if self.arm_id is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.arm_id"] = self.arm_id
        if self.task_key is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.task_key"] = self.task_key
        if self.repeat is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.repeat"] = str(self.repeat)
        if self.attempt_number is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.attempt_number"] = str(self.attempt_number)
        if (trial := self.trial_key) is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.trial_key"] = trial
        if (attempt := self.attempt_key) is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.attempt_key"] = attempt
        if self.account_alias is not None:
            labels[f"{HARNESS_LABEL_PREFIX}.account_alias"] = self.account_alias
        return labels

    def to_args(self) -> list[str]:
        args: list[str] = []
        for key, value in sorted(self.to_dict().items()):
            args.extend(["--label", f"{key}={value}"])
        return args


class DockerClient(Protocol):
    """Minimal protocol for invoking bounded Docker CLI commands."""

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float | None = None,
        input_bytes: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]: ...


class SubprocessDockerClient:
    """Bounded subprocess-based Docker CLI client."""

    def __init__(
        self,
        *,
        docker_bin: str = "docker",
        default_timeout_s: float = DEFAULT_CONTROL_TIMEOUT_S,
    ) -> None:
        if default_timeout_s <= 0:
            raise ValueError("default_timeout_s must be positive")
        self.docker_bin = docker_bin
        self.default_timeout_s = default_timeout_s

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float | None = None,
        input_bytes: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        effective_timeout = self.default_timeout_s if timeout_s is None else timeout_s
        if effective_timeout <= 0:
            raise ValueError("timeout_s must be positive")
        cmd = [self.docker_bin, *argv]
        try:
            return subprocess.run(
                cmd,
                input=input_bytes,
                capture_output=True,
                timeout=effective_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise DockerTimeoutError(
                f"Docker command timed out after {effective_timeout:.2f}s: {' '.join(cmd)}",
                argv=cmd,
                timeout_s=effective_timeout,
            ) from exc


@dataclass(frozen=True)
class ContainerConfig:
    """Configuration for a lifecycle-managed container."""

    image: str
    labels: ResourceLabels
    control_timeout_s: float = DEFAULT_CONTROL_TIMEOUT_S
    cleanup_grace_s: float = DEFAULT_CLEANUP_GRACE_S
    pid1_command: tuple[str, ...] = DEFAULT_PID1_COMMAND
    name: str | None = None
    extra_run_args: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.image or not self.image.strip():
            raise ValueError("image must be non-empty")
        if self.control_timeout_s <= 0:
            raise ValueError("control_timeout_s must be positive")
        if self.cleanup_grace_s < 0:
            raise ValueError("cleanup_grace_s must be non-negative")
        if not self.pid1_command:
            raise ValueError("pid1_command must be non-empty")


class ContainerSandbox:
    """Manages a container with a trusted long-lived PID 1 and bounded calls."""

    def __init__(
        self,
        config: ContainerConfig,
        *,
        client: DockerClient | None = None,
    ) -> None:
        self.config = config
        self.client: DockerClient = (
            client
            if client is not None
            else SubprocessDockerClient(default_timeout_s=config.control_timeout_s)
        )
        self.container_id: str | None = None

    def _build_start_args(self) -> list[str]:
        args = ["run", "--detach", "--init"]
        if self.config.name is not None:
            args.extend(["--name", self.config.name])
        args.extend(self.config.labels.to_args())
        args.extend(self.config.extra_run_args)
        args.append(self.config.image)
        args.extend(self.config.pid1_command)
        return args

    def start(self) -> str:
        """Start the detached container with a long-lived PID 1."""
        if self.container_id is not None:
            raise RuntimeError(f"Container already started: {self.container_id}")

        args = self._build_start_args()
        proc = self.client.run(args, timeout_s=self.config.control_timeout_s)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            raise DockerError(
                f"Failed to start container ({proc.returncode}): {stderr}",
                argv=args,
                returncode=proc.returncode,
                stderr=stderr,
            )

        container_id = proc.stdout.decode("utf-8", errors="replace").strip()
        if not container_id:
            raise DockerError("Docker run returned empty container ID", argv=args)
        self.container_id = container_id
        return container_id

    def exec(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run a separate process inside the container with a bounded timeout."""
        if self.container_id is None:
            raise RuntimeError("Container is not running")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        exec_args = ["exec", self.container_id, *argv]
        bounded_timeout = timeout_s + self.config.cleanup_grace_s
        return self.client.run(exec_args, timeout_s=bounded_timeout)

    def stop(self) -> None:
        """Force-remove the container using a bounded control call. Idempotent."""
        container_id = self.container_id
        if container_id is None and self.config.name is None:
            return
        target = container_id if container_id is not None else self.config.name
        assert target is not None
        rm_args = ["rm", "--force", target]
        try:
            proc = self.client.run(rm_args, timeout_s=self.config.control_timeout_s)
        except DockerTimeoutError:
            self.container_id = None
            raise
        self.container_id = None
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            if "No such container" in stderr:
                return
            raise DockerError(
                f"Failed to remove container {target} ({proc.returncode}): {stderr}",
                argv=rm_args,
                returncode=proc.returncode,
                stderr=stderr,
            )

    def __enter__(self) -> ContainerSandbox:
        try:
            self.start()
        except BaseException:
            if self.container_id is not None or self.config.name is not None:
                try:
                    self.stop()
                except DockerError:
                    pass
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc is not None:
            try:
                self.stop()
            except DockerError:
                pass
            return
        self.stop()
