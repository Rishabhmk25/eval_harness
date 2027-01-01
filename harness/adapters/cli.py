"""Containerized CLI adapter launch contract and process result capture (T5.1)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from harness.sandbox import DEFAULT_OUTPUT_LIMIT_CHARS, CommandResult, ContainerSandbox
from harness.types import AgentResult, PublicTask, TrialContext, Usage


@dataclass(frozen=True)
class CLILaunchSpec:
    """Pinned launch contract for a containerized agent CLI."""

    image: str
    argv: tuple[str, ...]
    workdir: str = "/workspace"
    gateway_url: str = ""
    credential_env: str = "OPENAI_API_KEY"
    output_files: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    timeout_s: float = 300.0
    max_output_chars: int = DEFAULT_OUTPUT_LIMIT_CHARS


@dataclass(frozen=True)
class ProcessEvidence:
    """Preserves stop evidence so identical exit codes remain distinguishable."""

    exit_code: int
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    timed_out: bool
    runner_stop_signal: str | None = None
    oom_killed: bool = False


class CLIAdapter:
    """Runs a pinned CLI inside the trial sandbox via gateway URL + scoped credential."""

    def __init__(
        self,
        spec: CLILaunchSpec,
        *,
        scoped_token: str = "",
        oom_probe: Callable[[ContainerSandbox], bool] | None = None,
    ) -> None:
        self.spec = spec
        self.scoped_token = scoped_token
        self._oom_probe = oom_probe

    def build_command(self, task: PublicTask) -> list[str]:
        """Build the explicit argv array passing task prompt and gateway settings."""
        env_pairs = [
            f"OPENAI_BASE_URL={self.spec.gateway_url}",
            f"{self.spec.credential_env}={self.scoped_token}",
            "TASK_PROMPT=" + task.prompt,
        ]
        protected = {
            "OPENAI_BASE_URL",
            "TASK_PROMPT",
            self.spec.credential_env,
            "NVIDIA_API_KEY",
            "GROQ_API_KEY",
            "ANTHROPIC_API_KEY",
            "CEREBRAS_API_KEY",
            "INFERWAY_API_KEY",
        }
        for key, value in sorted(self.spec.env.items()):
            # Never allow caller overrides to inject host keys or override gateway-owned settings.
            if key in protected:
                continue
            env_pairs.append(f"{key}={value}")
        return ["env", *env_pairs, *self.spec.argv]

    def solve(self, task: PublicTask, ctx: TrialContext) -> AgentResult:
        timeout_s = (
            task.limits.active_timeout_s if task.limits is not None else self.spec.timeout_s
        )
        cmd = self.build_command(task)
        res: CommandResult = ctx.sandbox.run(cmd, timeout_s)
        oom = False
        if self._oom_probe is not None and isinstance(ctx.sandbox, ContainerSandbox):
            oom = self._oom_probe(ctx.sandbox)

        evidence = ProcessEvidence(
            exit_code=res.exit_code,
            stdout=res.stdout,
            stderr=res.stderr,
            stdout_truncated=res.stdout_truncated,
            stderr_truncated=res.stderr_truncated,
            timed_out=res.timed_out,
            runner_stop_signal="SIGKILL" if res.timed_out else None,
            oom_killed=oom,
        )
        stop_reason = classify_cli_stop_reason(evidence)
        return AgentResult(
            final_answer=res.stdout.strip() or None,
            stop_reason=stop_reason,
            iterations=1,
            usage=Usage(
                prompt_tokens=None,
                completion_tokens=None,
                model_calls=None,
                upstream_requests=None,
                tool_calls=None,
                replay_hits=None,
                source="unavailable",
            ),
            output_manifest={},
        )


def classify_cli_stop_reason(evidence: ProcessEvidence) -> str:
    """Distinguish timeout, OOM, normal exit, crash, and unexplained 137."""
    if evidence.oom_killed:
        return "agent_memory_limit"
    if evidence.timed_out:
        return "active_timeout"
    if evidence.exit_code == 0:
        return "final_answer"
    if evidence.exit_code in (137, -9):
        return "unknown_termination"
    return "agent_crash"
