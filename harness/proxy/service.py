"""Single-process gateway entry point. Control traffic stays on the private mount."""

from __future__ import annotations

import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from harness.budgets import AttemptLimitExceeded, RunCeilingExceeded
from harness.llm import LLMError, ProviderConfig, ScopedCallContext
from harness.proxy.accounting import gateway_account
from harness.proxy.control import listen, rpc
from harness.proxy.server import RequestPolicy, create_gateway_server
from harness.ratelimit import DailyQuotaExceeded
from harness.runner import AttemptIdentity
from harness.types import Limits, RunPolicy

CONTROL = Path("/control")
RUNNER = CONTROL / "runner.sock"


def main() -> None:
    if Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() != "0":
        raise RuntimeError("Gateway forwarding enabled")
    cfg = rpc(RUNNER, "bootstrap")
    provider = ProviderConfig(**cfg["provider"])
    if cfg.get("key"):
        os.environ[provider.key_env] = cfg.pop("key")

    def fixture(payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        return dict(rpc(RUNNER, "fixture", payload=payload))

    with gateway_account(
        Path("/tmp"),
        RunPolicy(**cfg["policy"]),
        provider,
        account_alias=cfg["alias"],
        model=cfg["model"],
        max_output_tokens=cfg["output"],
        cache_dir=Path("/cache"),
        transport=fixture if cfg["fixture"] else None,
    ) as owner:
        journal = owner.journal
        for entry in cfg["entries"][1:]:
            journal.acknowledge(entry)

        def persist(entry: dict[str, Any]) -> None:
            rpc(RUNNER, "append", entry=entry)

        journal.persist = persist
        policy = RequestPolicy(cfg["model"], upstream=provider.base_url, **cfg["sampling"])
        with create_gateway_server(owner, policy=policy, host="0.0.0.0", port=8080) as server:

            def dispatch(msg: dict[str, Any]) -> Any:
                if msg["action"] == "health":
                    return (
                        not journal.failed
                        and Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() == "0"
                    )
                identity = AttemptIdentity(**msg["identity"])
                if msg["action"] == "revoke":
                    server.credentials.revoke(identity)
                    return True
                if msg["action"] != "issue" or journal.failed:
                    raise ValueError("Unknown operation or failed journal")
                limits = Limits(**msg["limits"])
                return server.credentials.issue(
                    identity,
                    peer_ip=msg["ip"],
                    limits=limits,
                    ttl_s=min(900, limits.hard_timeout_s),
                )

            def relay(msg: dict[str, Any]) -> Any:
                # Only the trusted runner shares this mount. No HTTP client can set limits.
                if msg["action"] != "chat":
                    raise ValueError("Unknown relay operation")
                identity = AttemptIdentity(**msg["identity"])
                if identity.run_id != cfg["run_id"]:
                    raise ValueError("Wrong run")
                key = identity.attempt_key
                journal.register(key, Limits(**msg["limits"]))
                policy.validate(msg["body"])
                deadline = msg["deadline"]
                reason = msg["reason"]

                def check() -> None:
                    if time.monotonic() >= deadline:
                        raise AttemptLimitExceeded(reason)

                ctx = ScopedCallContext(msg["call_id"], msg["index"], key, check)
                client = owner.client(policy.sampling, attempt_key=key)
                client.set_deadline(deadline, reason)
                try:
                    reply = client.chat(msg["body"]["messages"], msg["body"]["tools"], ctx)
                except (
                    LLMError,
                    AttemptLimitExceeded,
                    RunCeilingExceeded,
                    DailyQuotaExceeded,
                ) as e:
                    return {
                        "error": type(e).__name__,
                        "reason": str(e) if isinstance(e, AttemptLimitExceeded) else "",
                    }
                return {"reply": asdict(reply)}

            with listen(CONTROL / "relay.sock", relay), listen(CONTROL / "gateway.sock", dispatch):
                server.serve_forever()


if __name__ == "__main__":
    main()
