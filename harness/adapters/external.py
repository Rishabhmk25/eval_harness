"""External agent gateway-routed launch contract (T5.3)."""

from __future__ import annotations

from dataclasses import dataclass

from harness.adapters.cli import CLILaunchSpec

_FORBIDDEN_ENV_KEYS = frozenset(
    {
        "CEREBRAS_API_KEY",
        "INFERWAY_API_KEY",
        "NVIDIA_API_KEY",
        "GROQ_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "LITELLM_API_KEY",
        "OPENROUTER_API_KEY",
        "MSWEA_FALLBACK_MODEL",
    }
)


@dataclass(frozen=True)
class ExternalAdapterConfig:
    name: str
    image: str
    argv: tuple[str, ...]
    gateway_url: str
    pinned_version: str
    telemetry_disabled: bool = True
    streaming_disabled: bool = True
    fallback_disabled: bool = True


def build_external_launch_spec(
    config: ExternalAdapterConfig,
    *,
    output_files: tuple[str, ...],
    env_overrides: dict[str, str] | None = None,
) -> CLILaunchSpec:
    """Build a gateway-only ``CLILaunchSpec`` rejecting direct provider keys and fallbacks."""
    if not config.gateway_url.startswith(("http://", "https://")):
        raise ValueError(f"External adapter requires a gateway URL, got {config.gateway_url!r}")
    if not (config.telemetry_disabled and config.streaming_disabled and config.fallback_disabled):
        raise ValueError(
            "External adapter must disable telemetry, streaming, and fallback inference paths"
        )

    sanitized_env: dict[str, str] = {
        "LITELLM_TELEMETRY": "false",
        "DO_NOT_TRACK": "1",
        "MSWEA_NO_STREAM": "1",
        "MSWEA_DISABLE_FALLBACK": "1",
    }
    if env_overrides:
        leaked = sorted(set(env_overrides) & _FORBIDDEN_ENV_KEYS)
        if leaked:
            raise ValueError(
                f"Direct provider/fallback environment variables are forbidden: {leaked}"
            )
        protected = sorted(set(env_overrides) & set(sanitized_env))
        if protected:
            raise ValueError(
                f"Cannot override disabled telemetry/streaming/fallback settings: {protected}"
            )
        sanitized_env.update(env_overrides)

    return CLILaunchSpec(
        image=config.image,
        argv=config.argv,
        workdir="/workspace",
        gateway_url=config.gateway_url,
        credential_env="OPENAI_API_KEY",
        output_files=output_files,
        env=sanitized_env,
    )
