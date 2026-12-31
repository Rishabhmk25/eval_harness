"""Single account owner shared by all attempts in a gateway run."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.budgets import AdmissionJournal
from harness.llm import OpenAICompatibleLLM, ProviderConfig, RetryPolicy, TransportFn
from harness.ratelimit import RateLimiter, live_account
from harness.types import RunPolicy


@dataclass(frozen=True)
class GatewayAccounting:
    provider: ProviderConfig
    model: str
    max_output_tokens: int
    limiter: RateLimiter
    journal: AdmissionJournal
    transport: TransportFn | None
    sleep: Callable[[float], None]

    def client(
        self,
        sampling: Mapping[str, Any],
        *,
        attempt_key: str = "local",
        deadline_monotonic: float | None = None,
    ) -> OpenAICompatibleLLM:
        return OpenAICompatibleLLM(
            model=self.model,
            config=self.provider,
            sampling=sampling,
            account_limiter=self.limiter,
            journal=self.journal,
            max_output_tokens=self.max_output_tokens,
            retry_policy=RetryPolicy(self.journal.policy.max_transport_attempts),
            transport=self.transport,
            sleep=self.sleep,
            attempt_key=attempt_key,
            deadline_monotonic=deadline_monotonic,
        )


@contextmanager
def gateway_account(
    directory: Path,
    policy: RunPolicy,
    provider: ProviderConfig,
    *,
    account_alias: str,
    model: str,
    max_output_tokens: int,
    resume: bool = False,
    cache_dir: Path = Path("cache"),
    transport: TransportFn | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[GatewayAccounting]:
    """Hold the account lock through journal recovery, inference and final settlement."""
    if not 1 <= policy.max_transport_attempts <= 4 or max_output_tokens <= 0:
        raise ValueError("Invalid gateway transmission or output cap")
    with live_account(
        account_alias,
        rpm=provider.rpm,
        tpm=provider.tpm,
        rpd=provider.rpd,
        tpd=provider.tpd,
        reset_timezone=provider.reset_timezone,
        model=model,
        cache_dir=cache_dir,
    ) as limiter:
        journal = AdmissionJournal(directory, policy, resume=resume)
        yield GatewayAccounting(
            provider, model, max_output_tokens, limiter, journal, transport, sleep
        )
