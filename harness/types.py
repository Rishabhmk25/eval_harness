"""Shared records, protocols, and versioned JSON serialization (T1.2.1–T1.2.2)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from harness.sandbox import CommandResult

SCHEMA_VERSION = 1

Outcome = Literal["infra_error", "limit_exceeded", "agent_crash", "passed", "wrong_answer"]
Split = Literal["practice", "development", "heldout"]
VALID_OUTCOMES: frozenset[str] = frozenset(
    {"infra_error", "limit_exceeded", "agent_crash", "passed", "wrong_answer"}
)
VALID_SPLITS: frozenset[str] = frozenset({"practice", "development", "heldout"})
SUPPORTED_SCORERS: frozenset[str] = frozenset({"pytest", "tools"})

__all__ = [
    "SCHEMA_VERSION",
    "SUPPORTED_SCORERS",
    "VALID_OUTCOMES",
    "VALID_SPLITS",
    "Adapter",
    "AgentResult",
    "Arm",
    "Attempt",
    "CallContext",
    "CallEvidence",
    "CommandResult",
    "Event",
    "Grade",
    "LLM",
    "Limits",
    "Outcome",
    "PublicTask",
    "Reply",
    "RunPolicy",
    "Sandbox",
    "Scorer",
    "Split",
    "Submission",
    "Task",
    "TrialContext",
    "UnsupportedSchemaError",
    "Usage",
    "attempt_from_dict",
    "attempt_from_json",
    "attempt_to_dict",
    "attempt_to_json",
]


class UnsupportedSchemaError(ValueError):
    """Raised when serialized JSON carries an unsupported schema version."""


@dataclass(frozen=True)
class RunPolicy:
    split: Split
    max_attempts: int
    max_transport_attempts: int
    max_upstream_requests: int
    max_total_tokens: int
    concurrency: int
    resource_profile: dict[str, Any] = field(default_factory=dict)
    quota_policy: dict[str, Any] = field(default_factory=dict)
    timing_policy: dict[str, Any] = field(default_factory=dict)
    drift_policy: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Limits:
    max_model_calls: int
    max_tokens: int
    active_timeout_s: float
    hard_timeout_s: float
    grade_timeout_s: float


@dataclass(frozen=True)
class PublicTask:
    """Agent-visible task view. Contains no private paths, tests, or reference fixes."""

    task_key: str
    prompt: str
    output_files: tuple[str, ...]
    limits: Limits | None = None
    public_tools: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Task:
    pack: str
    id: str
    split: Split
    prompt: str
    output_files: tuple[str, ...]
    scorer: str
    task_digest: str
    content_digest: str = ""
    limit_overrides: dict[str, Any] | None = None
    expected_tests: tuple[str, ...] | None = None
    is_draft: bool = False

    @property
    def task_key(self) -> str:
        return f"{self.pack}/{self.id}"

    def to_public(
        self,
        *,
        limits: Limits | None = None,
        public_tools: tuple[dict[str, Any], ...] = (),
    ) -> PublicTask:
        return PublicTask(
            task_key=self.task_key,
            prompt=self.prompt,
            output_files=self.output_files,
            limits=limits,
            public_tools=public_tools,
        )


@dataclass(frozen=True)
class Arm:
    id: str
    adapter: str
    image_digest: str
    provider: str
    model: str
    sampling: dict[str, Any]
    prompt_digest: str
    limits: Limits


@dataclass(frozen=True)
class Usage:
    """Usage counts. Unknown values remain ``None`` and are never coerced to zero."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    model_calls: int | None = None
    upstream_requests: int | None = None
    tool_calls: int | None = None
    replay_hits: int | None = None
    source: str | None = None


@dataclass(frozen=True)
class CallEvidence:
    attempt_key: str
    call_id: str
    transmission_index: int
    requested_model: str
    returned_model: str | None = None
    revision: str | None = None
    fingerprint: str | None = None
    finish_reason: str | None = None
    response_utc: str | None = None
    usage_source: str | None = None
    reserved_tokens: int | None = None
    settlement_status: str | None = None
    output_limit: int | None = None
    reasoning_tokens: int | None = None


@dataclass(frozen=True)
class Reply:
    message: dict[str, Any]
    usage: Usage
    evidence: CallEvidence | None = None


@dataclass(frozen=True)
class AgentResult:
    final_answer: str | None
    stop_reason: str
    iterations: int
    usage: Usage
    output_manifest: dict[str, str]
    trace_ref: str | None = None


@dataclass(frozen=True)
class Submission:
    files: dict[str, str]
    final_answer: str | None = None
    tool_events: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Grade:
    correctness: bool | None
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Attempt:
    identity: dict[str, Any]
    schema_version: int = SCHEMA_VERSION
    config_hash: str = ""
    git_commit: str = ""
    timestamps: dict[str, str | None] = field(default_factory=dict)
    durations: dict[str, float | None] = field(default_factory=dict)
    outcome: Outcome | None = None
    reason_code: str | None = None
    correctness: bool | None = None
    within_budget: bool | None = None
    result: AgentResult | None = None
    scorer_evidence: dict[str, Any] | None = None
    error_stage: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != SCHEMA_VERSION:
            raise UnsupportedSchemaError(
                f"Unsupported Attempt schema_version: {self.schema_version} "
                f"(expected {SCHEMA_VERSION})"
            )
        if self.outcome is not None and self.outcome not in VALID_OUTCOMES:
            raise ValueError(f"Invalid outcome: {self.outcome}")


@dataclass(frozen=True)
class Event:
    attempt_key: str
    seq: int
    elapsed_ms: float
    kind: str
    source: str
    call_id: str | None = None
    parent_id: str | None = None
    payload_ref: str | None = None
    summary: str = ""
    argument_hash: str | None = None
    exit_code: int | None = None
    invalid: bool | None = None
    edited: bool | None = None
    tokens: int | None = None


class Sandbox(Protocol):
    def write_file(self, path: str, text: str) -> None: ...
    def read_file(self, path: str) -> str: ...
    def run(self, argv: list[str], timeout_s: float) -> CommandResult: ...


class CallContext(Protocol):
    @property
    def call_id(self) -> str: ...
    @property
    def request_seq(self) -> int: ...


class LLM(Protocol):
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        ctx: CallContext,
    ) -> Reply: ...


class TrialContext(Protocol):
    @property
    def sandbox(self) -> Sandbox: ...
    @property
    def llm(self) -> LLM: ...


class Adapter(Protocol):
    def solve(self, task: PublicTask, ctx: TrialContext) -> AgentResult: ...


class Scorer(Protocol):
    def score(self, task: Task, submission: Submission) -> Grade: ...


def _usage_from_dict(data: Mapping[str, Any]) -> Usage:
    return Usage(
        prompt_tokens=data.get("prompt_tokens"),
        completion_tokens=data.get("completion_tokens"),
        model_calls=data.get("model_calls"),
        upstream_requests=data.get("upstream_requests"),
        tool_calls=data.get("tool_calls"),
        replay_hits=data.get("replay_hits"),
        source=data.get("source"),
    )


def _agent_result_from_dict(data: Mapping[str, Any]) -> AgentResult:
    usage_data = data.get("usage")
    if not isinstance(usage_data, Mapping):
        raise ValueError("AgentResult.usage must be a mapping")
    manifest = data.get("output_manifest", {})
    if not isinstance(manifest, Mapping):
        raise ValueError("AgentResult.output_manifest must be a mapping")
    return AgentResult(
        final_answer=data.get("final_answer"),
        stop_reason=str(data["stop_reason"]),
        iterations=int(data["iterations"]),
        usage=_usage_from_dict(usage_data),
        output_manifest={str(k): str(v) for k, v in manifest.items()},
        trace_ref=data.get("trace_ref"),
    )


def attempt_to_dict(attempt: Attempt) -> dict[str, Any]:
    """Serialize an Attempt dataclass to a versioned JSON-compatible dictionary."""
    return asdict(attempt)


def attempt_to_json(attempt: Attempt) -> str:
    """Serialize an Attempt dataclass to deterministic UTF-8 JSON."""
    return json.dumps(attempt_to_dict(attempt), sort_keys=True, indent=2) + "\n"


def attempt_from_dict(data: Mapping[str, Any]) -> Attempt:
    """Deserialize an Attempt from a dictionary, rejecting unsupported versions."""
    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        raise UnsupportedSchemaError(
            f"Unsupported Attempt schema_version: {version!r} (expected {SCHEMA_VERSION})"
        )
    result_raw = data.get("result")
    result = _agent_result_from_dict(result_raw) if result_raw is not None else None
    outcome = data.get("outcome")
    if outcome is not None and outcome not in VALID_OUTCOMES:
        raise ValueError(f"Invalid outcome: {outcome!r}")
    return Attempt(
        identity=dict(data["identity"]),
        schema_version=SCHEMA_VERSION,
        config_hash=str(data.get("config_hash", "")),
        git_commit=str(data.get("git_commit", "")),
        timestamps=dict(data.get("timestamps", {})),
        durations=dict(data.get("durations", {})),
        outcome=outcome,
        reason_code=data.get("reason_code"),
        correctness=data.get("correctness"),
        within_budget=data.get("within_budget"),
        result=result,
        scorer_evidence=(
            dict(data["scorer_evidence"]) if data.get("scorer_evidence") is not None else None
        ),
        error_stage=data.get("error_stage"),
    )


def attempt_from_json(raw: str) -> Attempt:
    """Deserialize an Attempt from a JSON string."""
    loaded = json.loads(raw)
    if not isinstance(loaded, Mapping):
        raise ValueError("Serialized Attempt must be a JSON object")
    return attempt_from_dict(loaded)
