"""Inference client, provider configuration, retry policy, and FakeLLM (T1.5)."""

from __future__ import annotations

import copy
import json
import math
import os
import random
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from harness.budgets import AdmissionJournal, AttemptLimitExceeded
from harness.ratelimit import DailyQuotaExceeded, QuotaError, RateLimiter, TokenReservation
from harness.types import CallContext, CallEvidence, Reply, Usage

_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConfigError(ValueError):
    """Raised when provider configuration or credentials are invalid or missing."""


class LLMError(RuntimeError):
    """Base exception for inference failures."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.retry_after_s = retry_after_s


class TransientLLMError(LLMError):
    """Retryable transport/timeout/429/5xx error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(
            message,
            retryable=True,
            status_code=status_code,
            retry_after_s=retry_after_s,
        )


class PermanentLLMError(LLMError):
    """Non-retryable client or request error (e.g. 400, 401, 403, 404)."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message, retryable=False, status_code=status_code)


class ModelDriftError(LLMError):
    """Raised when a provider returns an unexpected model identity."""


@dataclass(frozen=True)
class ProviderConfig:
    """Non-secret provider settings. Stores only the API key variable name."""

    name: str
    base_url: str
    key_env: str
    rpm: int
    timeout_s: float = 90.0
    tpm: int | None = None
    rpd: int | None = None
    tpd: int | None = None
    reset_timezone: str | None = None


def _resolve_placeholders(value: Any, env: Mapping[str, str], *, field_name: str) -> Any:
    if not isinstance(value, str):
        return value

    def _sub(match: re.Match[str]) -> str:
        var = match.group(1)
        if var not in env or not env[var]:
            raise ConfigError(f"Unresolved placeholder '${{{var}}}' for field {field_name!r}")
        return env[var]

    resolved = _PLACEHOLDER_RE.sub(_sub, value)
    if "${" in resolved:
        raise ConfigError(f"Leftover placeholder in field {field_name!r}")
    return resolved


def _parse_positive_int(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be a positive integer, got bool")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{field_name} must be a positive integer, got {value!r}") from exc
    if parsed <= 0:
        raise ConfigError(f"{field_name} must be positive, got {parsed}")
    return parsed


def _parse_optional_positive_int(
    raw: Mapping[str, Any],
    key: str,
    env: Mapping[str, str],
) -> int | None:
    if key not in raw or raw[key] is None:
        return None
    resolved = _resolve_placeholders(raw[key], env, field_name=key)
    return _parse_positive_int(resolved, field_name=key)


def load_provider_config(
    path: Path,
    provider: str,
    *,
    model: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ProviderConfig:
    """Parse ``config/providers.yaml`` for the selected live provider only."""
    environ = os.environ if env is None else env
    if not path.is_file():
        raise ConfigError(f"Provider config file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping) or not isinstance(data.get("providers"), Mapping):
        raise ConfigError("providers.yaml must contain a top-level 'providers' mapping")
    providers = data["providers"]
    if provider not in providers or not isinstance(providers[provider], Mapping):
        raise ConfigError(f"Provider {provider!r} not found in {path}")
    raw = providers[provider]
    if "model_limits" in raw:
        profiles = raw["model_limits"]
        if (
            not isinstance(profiles, Mapping)
            or not model
            or not isinstance(profiles.get(model), Mapping)
        ):
            raise ConfigError(f"Missing chat quota profile for {provider} model {model!r}")
        profile = profiles[model]
        if set(profile) - {"rpm", "tpm", "rpd", "tpd"}:
            raise ConfigError(f"Unsupported quota field for {model!r}")
        raw = {**raw, **profile}

    base_url = _resolve_placeholders(raw.get("base_url"), environ, field_name="base_url")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ConfigError(f"Provider {provider!r} requires a non-empty base_url")

    key_env = raw.get("key_env")
    if not isinstance(key_env, str) or not key_env.strip():
        raise ConfigError(f"Provider {provider!r} requires a non-empty key_env")

    rpm_raw = _resolve_placeholders(raw.get("rpm"), environ, field_name="rpm")
    rpm = _parse_positive_int(rpm_raw, field_name="rpm")
    rpm_env = raw.get("rpm_env")
    if rpm_env is not None:
        if not isinstance(rpm_env, str) or not rpm_env.strip():
            raise ConfigError("rpm_env must name an environment variable")
        if environ.get(rpm_env):
            rpm = min(rpm, _parse_positive_int(environ[rpm_env], field_name="rpm"))

    timeout_raw = _resolve_placeholders(raw.get("timeout_s", 90.0), environ, field_name="timeout_s")
    if isinstance(timeout_raw, bool):
        raise ConfigError("timeout_s must be a positive number")
    try:
        timeout_s = float(timeout_raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"timeout_s must be a positive number, got {timeout_raw!r}") from exc
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ConfigError(f"timeout_s must be a positive finite number, got {timeout_s}")

    reset_tz = raw.get("reset_timezone")
    if reset_tz is not None and not isinstance(reset_tz, str):
        raise ConfigError("reset_timezone must be a string when set")

    rpd = _parse_optional_positive_int(raw, "rpd", environ)
    tpd = _parse_optional_positive_int(raw, "tpd", environ)
    if rpd is not None or tpd is not None:
        if not reset_tz:
            raise ConfigError("Daily caps require reset_timezone")
        try:
            ZoneInfo(reset_tz)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ConfigError("Invalid reset_timezone") from exc

    return ProviderConfig(
        name=provider,
        base_url=base_url.strip(),
        key_env=key_env.strip(),
        rpm=rpm,
        timeout_s=timeout_s,
        tpm=_parse_optional_positive_int(raw, "tpm", environ),
        rpd=rpd,
        tpd=tpd,
        reset_timezone=reset_tz,
    )


def resolve_provider_api_key(
    config: ProviderConfig,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve the API key from the operator environment without leaking values in errors."""
    environ = os.environ if env is None else env
    value = environ.get(config.key_env)
    if not value or not value.strip():
        raise ConfigError(
            f"Missing credential environment variable {config.key_env!r} "
            f"for provider {config.name!r}"
        )
    return value


@dataclass(frozen=True)
class DriftCheckResult:
    status: str  # "ok" | "revision_missing" | "revision_changed" | "model_mismatch"
    message: str


def check_model_drift(
    requested_model: str,
    evidence: CallEvidence,
    *,
    allowed_models: frozenset[str] = frozenset(),
    previous_revision: str | None = None,
    previous_fingerprint: str | None = None,
) -> DriftCheckResult:
    """Evaluate returned model metadata per section 2.5 drift rules."""
    if evidence.returned_model is not None:
        valid = {requested_model, *allowed_models}
        if evidence.returned_model not in valid:
            return DriftCheckResult(
                status="model_mismatch",
                message=(
                    f"Returned model {evidence.returned_model!r} does not match "
                    f"requested {requested_model!r}"
                ),
            )
    if previous_revision is not None and evidence.revision != previous_revision:
        return DriftCheckResult(
            status="revision_changed",
            message=f"Model revision changed: {previous_revision!r} -> {evidence.revision!r}",
        )
    if previous_fingerprint is not None and evidence.fingerprint != previous_fingerprint:
        return DriftCheckResult(
            status="revision_changed",
            message=(
                f"System fingerprint changed: {previous_fingerprint!r} -> {evidence.fingerprint!r}"
            ),
        )
    if evidence.revision is None and evidence.fingerprint is None:
        return DriftCheckResult(
            status="revision_missing",
            message="Provider omitted revision and fingerprint metadata (unverified)",
        )
    return DriftCheckResult(status="ok", message="Model identity and metadata verified")


@dataclass(frozen=True)
class RetryPolicy:
    """Single retry layer. Initial transmission counts toward ``max_transport_attempts``."""

    max_transport_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0
    jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if self.max_transport_attempts < 1:
            raise ValueError("max_transport_attempts must be >= 1")
        if self.base_delay_s < 0 or self.max_delay_s < 0:
            raise ValueError("retry delays must be non-negative")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be in [0, 1]")

    def compute_delay(
        self,
        attempt_index: int,
        *,
        retry_after_s: float | None = None,
        rng: random.Random | None = None,
    ) -> float:
        """Compute bounded exponential backoff with jitter or honor a retry hint."""
        if retry_after_s is not None and retry_after_s >= 0:
            return min(retry_after_s, self.max_delay_s)
        exp_delay = min(self.base_delay_s * (2 ** (attempt_index - 1)), self.max_delay_s)
        if self.jitter_ratio == 0.0 or exp_delay == 0.0:
            return exp_delay
        generator = rng if rng is not None else random.Random()
        factor = 1.0 + generator.uniform(-self.jitter_ratio, self.jitter_ratio)
        return max(0.0, min(exp_delay * factor, self.max_delay_s))


@dataclass(frozen=True)
class ScopedCallContext:
    """Gateway-authenticated call metadata, kept out of provider payloads."""

    call_id: str
    request_seq: int
    attempt_key: str
    check_active: Callable[[], None] = field(repr=False)


class FakeLLM:
    """Deterministic scripted LLM client for keyless unit and integration tests."""

    def __init__(self, responses: Sequence[Reply | BaseException]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        ctx: CallContext,
    ) -> Reply:
        if isinstance(ctx, ScopedCallContext):
            ctx.check_active()
        self.calls.append(
            {
                "messages": copy.deepcopy(messages),
                "tools": copy.deepcopy(tools),
                "call_id": ctx.call_id,
                "request_seq": ctx.request_seq,
                **({"attempt_key": ctx.attempt_key} if isinstance(ctx, ScopedCallContext) else {}),
            }
        )
        if not self._responses:
            raise RuntimeError("FakeLLM ran out of scripted responses")
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _normalize_response(
    raw: Mapping[str, Any],
    *,
    attempt_key: str,
    call_id: str,
    transmission_index: int,
    requested_model: str,
    output_limit: int | None,
) -> tuple[Reply, CallEvidence]:
    choices = raw.get("choices")
    if not isinstance(choices, Sequence) or not choices:
        raise PermanentLLMError("Provider response missing choices")
    first = choices[0]
    message_raw = first.get("message") if isinstance(first, Mapping) else None
    if not isinstance(message_raw, Mapping):
        raise PermanentLLMError("Provider response missing choices[0].message")
    message: dict[str, Any] = {"role": message_raw.get("role", "assistant")}
    if "content" in message_raw:
        message["content"] = message_raw["content"]
    tool_calls_raw = message_raw.get("tool_calls")
    if tool_calls_raw:
        message["tool_calls"] = [
            {
                "id": tc.get("id"),
                "type": tc.get("type", "function"),
                "function": {
                    "name": tc["function"]["name"],
                    "arguments": tc["function"]["arguments"],
                },
            }
            for tc in tool_calls_raw
            if isinstance(tc, Mapping) and isinstance(tc.get("function"), Mapping)
        ]

    usage_raw = raw.get("usage")
    reasoning_tokens = None
    if isinstance(usage_raw, Mapping):
        details = usage_raw.get("completion_tokens_details")
        if isinstance(details, Mapping):
            count = details.get("reasoning_tokens")
            if type(count) is int and count >= 0:
                reasoning_tokens = count
        prompt_tokens = usage_raw.get("prompt_tokens")
        completion_tokens = usage_raw.get("completion_tokens")
        usage_source = "provider"
    else:
        prompt_tokens = None
        completion_tokens = None
        usage_source = "unavailable"

    evidence = CallEvidence(
        attempt_key=attempt_key,
        call_id=call_id,
        transmission_index=transmission_index,
        requested_model=requested_model,
        returned_model=raw.get("model"),
        revision=raw.get("revision"),
        fingerprint=raw.get("system_fingerprint"),
        finish_reason=first.get("finish_reason"),
        output_limit=output_limit,
        reasoning_tokens=reasoning_tokens,
        response_utc=_utc_now_iso(),
        usage_source=usage_source,
        settlement_status="settled"
        if prompt_tokens is not None and completion_tokens is not None
        else "unresolved",
    )
    usage = Usage(
        prompt_tokens=int(prompt_tokens) if prompt_tokens is not None else None,
        completion_tokens=int(completion_tokens) if completion_tokens is not None else None,
        model_calls=1,
        upstream_requests=transmission_index,
        source=usage_source,
    )
    return Reply(message=message, usage=usage, evidence=evidence), evidence


TransportFn = Callable[[dict[str, Any], float], Mapping[str, Any]]


class OpenAICompatibleLLM:
    """OpenAI-compatible client with SDK retries disabled and one explicit retry layer."""

    def __init__(
        self,
        *,
        model: str,
        attempt_key: str = "local",
        retry_policy: RetryPolicy | None = None,
        allowed_models: frozenset[str] = frozenset(),
        transport: TransportFn | None = None,
        config: ProviderConfig | None = None,
        api_key: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        deadline_monotonic: float | None = None,
        account_limiter: RateLimiter | None = None,
        journal: AdmissionJournal | None = None,
        sampling: Mapping[str, Any] | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self.model = model
        self.attempt_key = attempt_key
        self.retry_policy = retry_policy or RetryPolicy()
        self.allowed_models = allowed_models
        self._transport = transport
        self._config = config
        self._api_key = api_key
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        self._deadline_monotonic = deadline_monotonic
        self._timeout_reason: str | None = None
        self.before_send: Callable[[int], None] | None = None
        self.after_send: Callable[[int, int], None] | None = None
        if account_limiter is not None and (max_output_tokens is None or max_output_tokens <= 0):
            raise ConfigError("Account admission requires a positive output bound")
        if journal and account_limiter is None:
            raise ConfigError("A run journal requires an account owner")
        self._journal = journal
        self._sampling = dict(sampling or {})
        if self._sampling.keys() - {"temperature", "top_p", "seed"}:
            raise ConfigError("Unknown sampling settings")
        self._account_limiter = account_limiter
        self._max_output_tokens = max_output_tokens
        self.call_evidence: list[CallEvidence] = []
        self.drift_events: list[DriftCheckResult] = []
        self._last_revision: str | None = None
        self._last_fingerprint: str | None = None

    def _deadline_error(self) -> Exception:
        if self._timeout_reason:
            return AttemptLimitExceeded(self._timeout_reason)
        return TransientLLMError("Deadline expired or wait exceeds deadline")

    def cap_output(self, maximum: int) -> None:
        self._max_output_tokens = min(maximum, self._max_output_tokens or maximum)

    def set_deadline(self, deadline: float, reason: str) -> None:
        if self._deadline_monotonic is None or deadline <= self._deadline_monotonic:
            self._deadline_monotonic = deadline
            self._timeout_reason = reason

    @property
    def uses_provider_transport(self) -> bool:
        return self._transport is None

    @property
    def gateway_settings(self) -> tuple[str, str | None, dict[str, Any]]:
        """Public dispatch settings used to verify the frozen gateway policy."""
        return self.model, self._config.base_url if self._config else None, dict(self._sampling)

    def _build_default_transport(self) -> TransportFn:
        if self._config is None:
            raise ConfigError("OpenAICompatibleLLM requires either transport or config")
        from openai import OpenAI

        key = self._api_key or resolve_provider_api_key(self._config)
        # Disable SDK retries so RetryPolicy is the single retry layer.
        client = OpenAI(
            base_url=self._config.base_url,
            api_key=key,
            max_retries=0,
            timeout=self._config.timeout_s,
        )

        def _send(payload: dict[str, Any], timeout_s: float) -> Mapping[str, Any]:
            from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError

            try:
                resp = client.chat.completions.create(**payload, timeout=timeout_s)
            except APITimeoutError as exc:
                raise TransientLLMError(f"Provider timeout: {exc}") from exc
            except APIConnectionError as exc:
                raise TransientLLMError(f"Provider connection error: {exc}") from exc
            except RateLimitError as exc:
                raise TransientLLMError(
                    f"Provider rate limit (429): {exc}",
                    status_code=429,
                ) from exc
            except APIStatusError as exc:
                status = getattr(exc, "status_code", None)
                if status is not None and (status == 429 or status >= 500):
                    raise TransientLLMError(
                        f"Provider HTTP {status}: {exc.message}",
                        status_code=status,
                    ) from exc
                raise PermanentLLMError(
                    f"Provider HTTP {status}: {exc.message}",
                    status_code=status,
                ) from exc
            return dict(resp.model_dump())

        return _send

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        ctx: CallContext,
    ) -> Reply:
        scope = ctx if isinstance(ctx, ScopedCallContext) else None
        attempt_key = scope.attempt_key if scope else self.attempt_key
        if self._journal:
            with self._journal.serial(attempt_key):
                return self._chat(messages, tools, ctx, attempt_key)
        return self._chat(messages, tools, ctx, attempt_key)

    def _chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        ctx: CallContext,
        attempt_key: str,
    ) -> Reply:
        scope = ctx if isinstance(ctx, ScopedCallContext) else None
        transport = (
            self._transport if self._transport is not None else self._build_default_transport()
        )
        base_timeout = self._config.timeout_s if self._config is not None else 90.0
        payload: dict[str, Any] = {
            **self._sampling,
            "model": self.model,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools

        if self._max_output_tokens is not None:
            payload["max_tokens"] = self._max_output_tokens
        # Use the smoke client's estimate, including the tool schemas.
        estimate = len(json.dumps(payload)) // 4 + 32
        last_error: LLMError | None = None
        for tx_index in range(1, self.retry_policy.max_transport_attempts + 1):
            if scope:
                scope.check_active()
            if self._journal:
                self._journal.check_identity()
            reservation = None
            if self._account_limiter is not None:
                output = self._max_output_tokens or 0
                if self._journal:
                    output = self._journal.output_cap(attempt_key, ctx.call_id, estimate, output)
                    payload["max_tokens"] = output

                def persist(res: TokenReservation, index: int = tx_index) -> None:
                    if self._journal:
                        self._journal.reserve(
                            res.id,
                            res.reserved_tokens,
                            attempt_key,
                            call_id=ctx.call_id,
                            transmission_index=index,
                        )

                try:
                    reservation = self._account_limiter.acquire(
                        estimated_input_tokens=estimate,
                        max_output_tokens=output,
                        deadline_monotonic=self._deadline_monotonic,
                        on_reserve=persist,
                    )
                except DailyQuotaExceeded:
                    raise
                except QuotaError as exc:
                    if "deadline" in str(exc):
                        raise self._deadline_error() from exc
                    raise PermanentLLMError(str(exc)) from exc
            remaining = (
                self._deadline_monotonic - self._clock()
                if self._deadline_monotonic is not None
                else None
            )
            try:
                # A credential may expire or be revoked during a quota wait.
                if scope:
                    scope.check_active()
                if remaining is not None and remaining <= 0:
                    raise self._deadline_error()
                if self._journal:
                    self._journal.check_identity()
                held = estimate + (self._max_output_tokens or 0)
                if self.before_send:
                    self.before_send(held)
            except (PermissionError, AttemptLimitExceeded, LLMError):
                if self._account_limiter is not None and reservation is not None:
                    self._account_limiter.cancel_before_send(reservation)
                    if self._journal:
                        self._journal.cancel_before_send(reservation.id)
                raise
            timeout_s = min(base_timeout, remaining) if remaining is not None else base_timeout

            try:
                raw = transport(payload, timeout_s)
            except LLMError as exc:
                self.call_evidence.append(
                    CallEvidence(
                        attempt_key=attempt_key,
                        call_id=ctx.call_id,
                        transmission_index=tx_index,
                        requested_model=self.model,
                        response_utc=_utc_now_iso(),
                        settlement_status="error",
                    )
                )
                last_error = exc
                if not exc.retryable or tx_index >= self.retry_policy.max_transport_attempts:
                    raise
                delay = self.retry_policy.compute_delay(
                    tx_index,
                    retry_after_s=exc.retry_after_s,
                    rng=self._rng,
                )
                if self._deadline_monotonic is not None:
                    left = self._deadline_monotonic - self._clock()
                    if delay >= left:
                        raise self._deadline_error() from exc
                self._sleep(delay)
                continue

            reply, evidence = _normalize_response(
                raw,
                attempt_key=attempt_key,
                call_id=ctx.call_id,
                transmission_index=tx_index,
                requested_model=self.model,
                output_limit=payload.get("max_tokens"),
            )
            self.call_evidence.append(evidence)
            drift = check_model_drift(
                self.model,
                evidence,
                allowed_models=self.allowed_models,
                previous_revision=self._last_revision,
                previous_fingerprint=self._last_fingerprint,
            )
            self.drift_events.append(drift)
            if drift.status == "model_mismatch" and self._journal:
                self._journal.pause_identity(attempt_key)
            if self._account_limiter is not None and reservation is not None:
                prompt = reply.usage.prompt_tokens
                completion = reply.usage.completion_tokens
                if prompt is not None and completion is not None:
                    self._account_limiter.reconcile(reservation, actual_tokens=prompt + completion)
                    if self._journal:
                        self._journal.settle(reservation.id, prompt + completion)
            if (
                self.after_send
                and reply.usage.prompt_tokens is not None
                and (reply.usage.completion_tokens is not None)
            ):
                self.after_send(held, reply.usage.prompt_tokens + reply.usage.completion_tokens)
            if drift.status == "model_mismatch":
                raise ModelDriftError(drift.message)
            if evidence.revision is not None and self._last_revision is None:
                self._last_revision = evidence.revision
            if evidence.fingerprint is not None and self._last_fingerprint is None:
                self._last_fingerprint = evidence.fingerprint
            return reply

        assert last_error is not None
        raise last_error
