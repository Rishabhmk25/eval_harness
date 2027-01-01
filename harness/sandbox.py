"""Docker container lifecycle and offline isolation for the Agent Eval Harness.

Use a trusted long-lived PID 1 with separate exec'd processes, fixed role
limits, ownership labels for recovery, and bounded Docker client calls.

This module intentionally stays independent of ``harness.types`` and
``harness.tasks`` so T1.1 can be developed and tested standalone.
"""

from __future__ import annotations

import io
import math
import subprocess
import tarfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import wraps
from pathlib import PurePosixPath
from types import TracebackType
from typing import IO, Protocol

FILE_LIMIT = 1024 * 1024
REPORT_LIMIT = 8 * FILE_LIMIT
DEFAULT_OUTPUT_LIMIT_CHARS = 4_000
_MAX_STREAM_BYTES = 1024 * 1024  # Hard cap for UTF-8 bytes kept in memory per stream
_MARKER_PREFIX = b"\0harness-exit:"
_MARKER_TAIL_BYTES = 64
TRANSFER_HELPER = "/opt/harness/transfer.py"
DEADLINE_HELPER = "/opt/harness/deadline.py"
HARNESS_LABEL_PREFIX = "io.eval-harness"
DEFAULT_NAMESPACE = "eval-harness"
DEFAULT_PROJECT_ID = "eval-harness"
DEFAULT_CONTROL_TIMEOUT_S = 30.0
DEFAULT_CLEANUP_GRACE_S = 5.0
DEFAULT_PID1_COMMAND: tuple[str, ...] = ("sleep", "infinity")


@dataclass(frozen=True)
class _ResourceProfile:
    memory_mib: int
    pids: int
    tmpfs_mib: tuple[tuple[str, int], ...]

    def run_args(self) -> list[str]:
        memory = f"{self.memory_mib}m"
        args = [
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--user",
            "1000:1000",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            "1",
            "--memory",
            memory,
            # Docker's swap limit includes RAM. Equal limits disable swap.
            "--memory-swap",
            memory,
            "--pids-limit",
            str(self.pids),
        ]
        for path, size in self.tmpfs_mib:
            mode = "1777" if path == "/tmp" else "0700"
            options = f"rw,nosuid,nodev,size={size}m,uid=1000,gid=1000,mode={mode}"
            args.extend(["--tmpfs", f"{path}:{options}"])
        return args


_WORKSPACE_MOUNTS = (("/workspace", 256), ("/tmp", 64))
_PROFILES = {
    "agent": _ResourceProfile(2048, 256, _WORKSPACE_MOUNTS),
    "grader": _ResourceProfile(1024, 128, (*_WORKSPACE_MOUNTS, ("/reports", 16))),
    "gateway": _ResourceProfile(512, 128, (("/tmp", 32),)),
}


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

    def run_bounded(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        max_chars: int = DEFAULT_OUTPUT_LIMIT_CHARS,
    ) -> tuple[int, bytes, int, bool, bytes, int, bool, bytes]:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if max_chars <= 0:
            raise ValueError("max_chars must be positive")
        return _run_bounded_subprocess(
            [self.docker_bin, *argv],
            timeout_s=timeout_s,
            max_chars=max_chars,
        )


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
        if self.image.startswith("-"):
            raise ValueError("image cannot be a Docker option")
        if self.labels.role not in _PROFILES:
            raise ValueError(f"Unsupported sandbox role: {self.labels.role}")
        if self.extra_run_args:
            raise ValueError("extra_run_args cannot override sandbox isolation")
        if self.control_timeout_s <= 0:
            raise ValueError("control_timeout_s must be positive")
        if self.cleanup_grace_s < 0:
            raise ValueError("cleanup_grace_s must be non-negative")
        if not self.pid1_command:
            raise ValueError("pid1_command must be non-empty")


@dataclass(frozen=True)
class CommandResult:
    """Bounded command execution result with truncation metadata."""

    exit_code: int
    stdout: str
    stderr: str
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    timed_out: bool = False


def _drain_stream(
    stream: IO[bytes] | None,
    cap_bytes: int,
    *,
    keep_tail_bytes: int = 0,
) -> tuple[bytes, int, bool, bytes]:
    """Read a binary stream to EOF keeping at most ``cap_bytes`` plus an optional tail."""
    if stream is None:
        return b"", 0, False, b""
    kept = bytearray()
    tail = bytearray()
    total = 0
    truncated = False
    chunk_size = 65_536
    try:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if len(kept) < cap_bytes:
                remaining = cap_bytes - len(kept)
                kept.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    truncated = True
            else:
                truncated = True
            if keep_tail_bytes > 0:
                if len(chunk) >= keep_tail_bytes:
                    tail = bytearray(chunk[-keep_tail_bytes:])
                else:
                    tail.extend(chunk)
                    if len(tail) > keep_tail_bytes:
                        del tail[:-keep_tail_bytes]
    finally:
        stream.close()
    return bytes(kept), total, truncated, bytes(tail)


def _decode_bounded(data: bytes, max_chars: int, already_truncated: bool) -> tuple[str, bool]:
    text = data.decode("utf-8", errors="replace")
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, already_truncated


def _extract_exit_marker(
    stderr_kept: bytes,
    stderr_tail: bytes,
    stderr_truncated: bool,
) -> tuple[bytes, bool, bytes]:
    """Split ``\\0harness-exit:<status>`` from stderr without keeping unbounded bytes."""
    if not stderr_truncated:
        head, marker, status = stderr_kept.rpartition(_MARKER_PREFIX)
        if marker:
            return head, bool(marker), status
        return stderr_kept, False, b""
    # When truncated, check the small preserved tail buffer first.
    _, marker, status = stderr_tail.rpartition(_MARKER_PREFIX)
    if marker:
        return stderr_kept, True, status
    head, marker, status = stderr_kept.rpartition(_MARKER_PREFIX)
    if marker:
        return head, True, status
    return stderr_kept, False, b""


def _run_bounded_subprocess(
    cmd: Sequence[str],
    *,
    timeout_s: float,
    max_chars: int,
    keep_stderr_tail_bytes: int = _MARKER_TAIL_BYTES,
) -> tuple[int, bytes, int, bool, bytes, int, bool, bytes]:
    """Run ``cmd`` draining stdout and stderr concurrently with bounded memory."""
    cap_bytes = min(_MAX_STREAM_BYTES, max(max_chars * 4, 4096))
    proc = subprocess.Popen(
        list(cmd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_result: list[tuple[bytes, int, bool, bytes]] = []
    err_result: list[tuple[bytes, int, bool, bytes]] = []

    def _read_out() -> None:
        out_result.append(_drain_stream(proc.stdout, cap_bytes))

    def _read_err() -> None:
        err_result.append(
            _drain_stream(proc.stderr, cap_bytes, keep_tail_bytes=keep_stderr_tail_bytes)
        )

    t_out = threading.Thread(target=_read_out, daemon=True)
    t_err = threading.Thread(target=_read_err, daemon=True)
    t_out.start()
    t_err.start()
    try:
        returncode = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass
        t_out.join(timeout=2.0)
        t_err.join(timeout=2.0)
        raise DockerTimeoutError(
            f"Docker command timed out after {timeout_s:.2f}s: {' '.join(cmd)}",
            argv=cmd,
            timeout_s=timeout_s,
        ) from exc

    t_out.join(timeout=5.0)
    t_err.join(timeout=5.0)
    stdout_kept, stdout_total, stdout_trunc, _ = (
        out_result[0] if out_result else (b"", 0, False, b"")
    )
    stderr_kept, stderr_total, stderr_trunc, stderr_tail = (
        err_result[0] if err_result else (b"", 0, False, b"")
    )
    return (
        returncode,
        stdout_kept,
        stdout_total,
        stdout_trunc,
        stderr_kept,
        stderr_total,
        stderr_trunc,
        stderr_tail,
    )


class CommandProcess(subprocess.CompletedProcess[bytes]):
    """Keep an enforced deadline distinguishable from a voluntary exit 124."""

    timed_out: bool


class BoundedDockerClient(Protocol):
    """Optional extension for clients that drain command output with bounded memory."""

    def run_bounded(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        max_chars: int = DEFAULT_OUTPUT_LIMIT_CHARS,
    ) -> tuple[int, bytes, int, bool, bytes, int, bool, bytes]: ...


def _exclusive[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """Serialize command dispatch and workspace access within a worker."""

    @wraps(method)
    def locked(*args: P.args, **kwargs: P.kwargs) -> T:
        worker = args[0]
        assert isinstance(worker, ContainerSandbox)
        with worker._lock:
            return method(*args, **kwargs)

    return locked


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
        self.remaining: Callable[[], float] | None = None
        self.container_id: str | None = None
        self._pending_cleanup: str | None = None
        self._lock = threading.RLock()

    def _build_start_args(self) -> list[str]:
        args = ["run", "--detach", "--init"]
        if self.config.name is not None:
            args.extend(["--name", self.config.name])
        args.extend(self.config.labels.to_args())
        args.extend(_PROFILES[self.config.labels.role].run_args())
        args.append(self.config.image)
        args.extend(self.config.pid1_command)
        return args

    @_exclusive
    def start(self) -> str:
        """Start the detached container with a long-lived PID 1."""
        if self.container_id is not None:
            raise RuntimeError(f"Container already started: {self.container_id}")

        args = self._build_start_args()
        try:
            proc = self.client.run(args, timeout_s=self.config.control_timeout_s)
        except (DockerTimeoutError, KeyboardInterrupt, SystemExit):
            # An interrupted run may have created a container without returning its ID.
            if self.config.name is not None:
                try:
                    self.stop()
                except DockerError:
                    pass
            raise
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
        # Docker can return success while warning that a limit was discarded.
        # Refuse the container before any workload is dispatched.
        if b"WARNING:" in proc.stderr.upper():
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            self.stop()
            raise DockerError(
                f"Docker warned during sandbox setup: {stderr}", argv=args, stderr=stderr
            )
        return container_id

    @_exclusive
    def exec(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
    ) -> CommandProcess:
        """Return command output only after the worker confirms cleanup."""
        if self.container_id is None:
            raise RuntimeError("Container is not running")
        if not argv:
            raise ValueError("argv must be non-empty")
        bounded_timeout = timeout_s + self.config.cleanup_grace_s
        if timeout_s <= 0 or not math.isfinite(bounded_timeout):
            raise ValueError("timeout_s must be positive and the deadline finite")
        exec_args = [
            "exec",
            self.container_id,
            "/usr/local/bin/python",
            "-I",
            DEADLINE_HELPER,
            str(timeout_s),
            str(self.config.cleanup_grace_s),
            *argv,
        ]
        try:
            proc = self.client.run(exec_args, timeout_s=bounded_timeout)
            stderr, marker, status = proc.stderr.rpartition(b"\0harness-exit:")
            timed_out = status == b"timeout"
            valid_code = len(status) <= 3 and status.isdigit() and int(status) <= 255
            if proc.returncode or not marker or not (timed_out or valid_code):
                raise DockerError(
                    "Worker did not confirm command cleanup",
                    argv=exec_args,
                    returncode=proc.returncode,
                    stderr=proc.stderr.decode(errors="replace"),
                )
        except BaseException:
            # A lost Docker connection can leave the command running. Invalidate
            # the workspace even if the daemon also fails to remove it.
            self.stop()
            raise
        result = CommandProcess(proc.args, 124 if timed_out else int(status), proc.stdout, stderr)
        result.timed_out = timed_out
        return result

    @_exclusive
    def run(
        self,
        argv: Sequence[str],
        timeout_s: float,
        *,
        max_output_chars: int = DEFAULT_OUTPUT_LIMIT_CHARS,
    ) -> CommandResult:
        """Run a command inside the container draining both streams with bounded memory."""
        if self.container_id is None:
            raise RuntimeError("Container is not running")
        if not argv:
            raise ValueError("argv must be non-empty")
        if max_output_chars <= 0:
            raise ValueError("max_output_chars must be positive")
        bounded_timeout = timeout_s + self.config.cleanup_grace_s
        if timeout_s <= 0 or not math.isfinite(bounded_timeout):
            raise ValueError("timeout_s must be positive and the deadline finite")
        exec_args = [
            "exec",
            self.container_id,
            "/usr/local/bin/python",
            "-I",
            DEADLINE_HELPER,
            str(timeout_s),
            str(self.config.cleanup_grace_s),
            *argv,
        ]
        try:
            bounded_fn = getattr(self.client, "run_bounded", None)
            if callable(bounded_fn):
                (
                    returncode,
                    stdout_kept,
                    stdout_total,
                    stdout_trunc,
                    stderr_kept,
                    stderr_total,
                    stderr_trunc,
                    stderr_tail,
                ) = bounded_fn(
                    exec_args,
                    timeout_s=bounded_timeout,
                    max_chars=max_output_chars,
                )
            else:
                proc = self.client.run(exec_args, timeout_s=bounded_timeout)
                returncode = proc.returncode
                stdout_kept = proc.stdout
                stdout_total = len(proc.stdout)
                stdout_trunc = False
                stderr_kept = proc.stderr
                stderr_total = len(proc.stderr)
                stderr_trunc = False
                stderr_tail = proc.stderr[-_MARKER_TAIL_BYTES:]

            clean_stderr, has_marker, status = _extract_exit_marker(
                stderr_kept,
                stderr_tail,
                stderr_trunc,
            )
            marker_bytes = (len(_MARKER_PREFIX) + len(status)) if has_marker else 0
            stderr_payload_bytes = max(0, stderr_total - marker_bytes)
            timed_out = status == b"timeout"
            valid_code = len(status) <= 3 and status.isdigit() and int(status) <= 255
            if returncode or not has_marker or not (timed_out or valid_code):
                raise DockerError(
                    "Worker did not confirm command cleanup",
                    argv=exec_args,
                    returncode=returncode,
                    stderr=stderr_kept.decode(errors="replace"),
                )
        except BaseException:
            self.stop()
            raise

        stdout_text, out_truncated = _decode_bounded(stdout_kept, max_output_chars, stdout_trunc)
        stderr_text, err_truncated = _decode_bounded(clean_stderr, max_output_chars, stderr_trunc)
        return CommandResult(
            exit_code=124 if timed_out else int(status),
            stdout=stdout_text,
            stderr=stderr_text,
            stdout_truncated=out_truncated,
            stderr_truncated=err_truncated,
            stdout_bytes=stdout_total,
            stderr_bytes=stderr_payload_bytes,
            timed_out=timed_out,
        )

    @contextmanager
    def collecting(self) -> Iterator[None]:
        """Wait for supervised commands to reap all writers and retire the workspace."""
        with self._lock:
            if self.container_id is None or self.config.labels.role != "agent":
                raise RuntimeError("Collection requires a running agent")
            try:
                yield
            finally:
                self.stop()

    @_exclusive
    def _transfer(
        self, command: Sequence[str], data: bytes | None = None, *, limit: int = FILE_LIMIT
    ) -> bytes:
        if self.container_id is None:
            raise RuntimeError("Container is not running")
        args = ["exec", *(["-i"] if data is not None else []), self.container_id, *command]
        timeout = self.config.control_timeout_s
        if self.remaining:
            timeout = min(timeout, self.remaining())
        result = self.client.run(args, input_bytes=data, timeout_s=timeout)
        if result.returncode:
            stderr = result.stderr.decode(errors="replace").strip()
            raise DockerError(
                f"Transfer failed ({result.returncode}): {stderr}",
                argv=args,
                returncode=result.returncode,
                stderr=stderr,
            )
        if len(result.stdout) > limit:
            raise DockerError("Transfer exceeds file limit", argv=args)
        return result.stdout

    @staticmethod
    def _validate_path(path: str) -> None:
        if "\x00" in path or "\\" in path or any(p in ("", ".", "..") for p in path.split("/")):
            raise ValueError("Expected a canonical relative workspace path")

    def stage_files(self, files: Mapping[str, bytes]) -> None:
        """Populate a fresh workspace from trusted starter files before agent execution."""
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w|") as archive:
            # Give the workspace and implicit directories the same stable timestamp
            # as starter files, so listing the initial workspace is reproducible.
            directories: set[PurePosixPath] = set()
            for path in files:
                self._validate_path(path)
                directories.update(PurePosixPath(path).parents)
            for directory in sorted(directories):
                entry = tarfile.TarInfo(str(directory))
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o700 if str(directory) == "." else 0o755
                archive.addfile(entry)
            for path, content in files.items():
                entry = tarfile.TarInfo(path)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        self._transfer(
            ["tar", "--delay-directory-restore", "-x", "-C", "/workspace", "-f", "-"],
            buffer.getvalue(),
        )

    def read_grade_report(self) -> bytes:
        if self.config.labels.role != "grader":
            raise ValueError("Report collection requires a grader")
        return self._transfer(
            ["/usr/local/bin/python", "-I", TRANSFER_HELPER, "report", "grade.xml"],
            limit=REPORT_LIMIT,
        )

    def read_bytes(self, path: str) -> bytes:
        self._validate_path(path)
        return self._transfer(["/usr/local/bin/python", "-I", TRANSFER_HELPER, "read", path])

    def write_bytes(self, path: str, data: bytes) -> None:
        self._validate_path(path)
        if len(data) > FILE_LIMIT:
            raise ValueError("Write exceeds file limit")
        self._transfer(["/usr/local/bin/python", "-I", TRANSFER_HELPER, "write", path], data)

    def read_file(self, path: str) -> str:
        return self.read_bytes(path).decode("utf-8")

    def write_file(self, path: str, text: str) -> None:
        self.write_bytes(path, text.encode("utf-8"))

    @_exclusive
    def stop(self) -> None:
        """Force-remove the container using a bounded control call. Idempotent."""
        target = self.container_id or self._pending_cleanup or self.config.name
        if target is None:
            return
        rm_args = ["rm", "--force", target]
        self.container_id = None
        self._pending_cleanup = target
        proc = self.client.run(rm_args, timeout_s=self.config.control_timeout_s)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            if "No such container" in stderr:
                self._pending_cleanup = None
                return
            raise DockerError(
                f"Failed to remove container {target} ({proc.returncode}): {stderr}",
                argv=rm_args,
                returncode=proc.returncode,
                stderr=stderr,
            )
        self._pending_cleanup = None

    def __enter__(self) -> ContainerSandbox:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self.container_id is None:
            return
        if exc is not None:
            try:
                self.stop()
            except DockerError:
                pass
            return
        self.stop()


def self_check(*, image: str = "eval-harness-react:base") -> bool:
    """Verify offline sandbox isolation against a controlled host TCP fixture and clean up."""
    import socket
    import uuid

    run_id = f"self-check-{uuid.uuid4().hex[:8]}"
    labels = ResourceLabels(run_id=run_id, role="agent")
    config = ContainerConfig(
        image=image,
        labels=labels,
        name=f"eval-harness-{run_id}",
    )
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        probe = (
            "import socket, sys\n"
            f"port = {port}\n"
            "try:\n"
            "    s = socket.create_connection(('127.0.0.1', port), timeout=1.0)\n"
            "    s.close()\n"
            "    sys.exit(1)\n"
            "except OSError:\n"
            "    print('egress_blocked')\n"
        )
        with ContainerSandbox(config) as sb:
            res = sb.run(["python", "-I", "-c", probe], timeout_s=5.0)
            if res.exit_code != 0 or "egress_blocked" not in res.stdout:
                raise RuntimeError(
                    f"Sandbox egress check failed (exit={res.exit_code}): {res.stderr}"
                )
        return True
    finally:
        server.close()


if __name__ == "__main__":
    ok = self_check()
    if ok:
        print("harness.sandbox self-check passed: egress blocked and container cleaned up")
