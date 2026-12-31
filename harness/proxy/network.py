"""Runner-owned Docker networking and private gateway supervision."""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from harness.artifacts import AttemptWriter, _publish
from harness.budgets import (
    AdmissionJournal,
    AttemptLimitExceeded,
    RecoveryError,
    RunCeilingExceeded,
)
from harness.cache import decode_reply
from harness.llm import LLMError, ModelDriftError, PermanentLLMError, ProviderConfig
from harness.proxy.control import listen, rpc
from harness.ratelimit import DailyQuotaExceeded
from harness.recovery import docker, own_run, run_lock
from harness.runner import AttemptIdentity
from harness.sandbox import (
    _PROFILES,
    HARNESS_LABEL_PREFIX,
    ContainerConfig,
    ContainerSandbox,
    DockerClient,
    ResourceLabels,
    SubprocessDockerClient,
)
from harness.types import Attempt, CallContext, Limits, Reply, RunPolicy

OWNER = HARNESS_LABEL_PREFIX + ".session"


def _control_dir(owner: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", owner):
        raise RecoveryError("Invalid gateway session")
    return Path(tempfile.gettempdir()) / f"eval-control-{owner}"


def cleanup_gateway(directory: Path, client: DockerClient) -> None:
    """Under exclusive run ownership, reconcile even partially created resources."""
    path = directory / "gateway.json"
    if not path.exists():
        return
    state = json.loads(path.read_text())
    run = directory.name
    owner = state["owner"]
    alias = state["alias"]
    if state["run_id"] != run or not owner or not alias:
        raise RecoveryError("Ambiguous gateway owner")
    filters = [
        "--filter",
        f"label={OWNER}={owner}",
        "--filter",
        f"label={HARNESS_LABEL_PREFIX}.run_id={run}",
    ]
    control = _control_dir(owner)
    agents = [AttemptIdentity(**ident) for ident in state["attempts"]]
    for kind, ls, roles in (
        (
            "container",
            ["ps", "-aq", "--no-trunc"],
            [ResourceLabels(run, "gateway", account_alias=alias), *(a.to_labels() for a in agents)],
        ),
        (
            "network",
            ["network", "ls", "-q", "--no-trunc"],
            [
                ResourceLabels(run, "egress", account_alias=alias),
                *(a.to_labels(role="internal") for a in agents),
            ],
        ),
    ):
        for resource in docker(client, ls + filters).splitlines():
            data = json.loads(docker(client, [kind, "inspect", resource]))[0]
            labels = data["Config"]["Labels"] if kind == "container" else data["Labels"]
            if labels.get(OWNER) != owner or not any(
                role.to_dict().items() <= labels.items() for role in roles
            ):
                raise RecoveryError("Ambiguous gateway resource")
            if kind == "network" and data.get("Containers"):
                raise RecoveryError("Network has unverified peers")
            args = ["rm", "-f"] if kind == "container" else ["network", "rm"]
            docker(client, [*args, resource])
    # A hard runner exit also abandons the two private Unix socket files.
    if control.exists():
        if control.is_symlink() or control.stat().st_uid != os.getuid():
            raise RecoveryError("Ambiguous control directory")
        for name in ("runner.sock", "gateway.sock", "relay.sock"):
            path = control / name
            if path.is_socket() and not path.is_symlink():
                path.unlink()
        control.rmdir()


@dataclass(frozen=True)
class Endpoint:
    agent: ContainerSandbox
    network: str
    ip: str
    url: str
    token: str = field(repr=False)


class HostRelay:
    """Attempt-scoped client for trusted built-in adapters. No provider key in workspaces."""

    def __init__(self, run: GatewayRun, identity: AttemptIdentity, limits: Limits):
        self.run = run
        self.identity = identity
        self.limits = limits
        self.deadline = 0.0
        self.reason = "hard_timeout"

    def set_deadline(self, deadline: float, reason: str) -> None:
        self.deadline, self.reason = deadline, reason

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], ctx: CallContext
    ) -> Reply:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise AttemptLimitExceeded(self.reason)
        self.run.journal.check_identity()
        try:
            response = rpc(
                self.run.control / "relay.sock",
                "chat",
                timeout_s=remaining + 2,
                deadline=self.deadline,
                reason=self.reason,
                identity=self.identity.to_dict(),
                limits=asdict(self.limits),
                call_id=ctx.call_id,
                index=ctx.request_seq,
                body={"model": self.run.state["model"], "messages": messages, "tools": tools},
            )
        except OSError as exc:
            raise RecoveryError("Gateway relay unavailable") from exc
        error = response.get("error")
        if error == "ModelDriftError":
            raise ModelDriftError("Unexpected provider model")
        if error == "PermanentLLMError":
            raise PermanentLLMError("Provider rejected gateway request")
        if error == "AttemptLimitExceeded":
            raise AttemptLimitExceeded(response["reason"])
        if error == "RunCeilingExceeded":
            raise RunCeilingExceeded("Run ceiling reached")
        if error == "DailyQuotaExceeded":
            raise DailyQuotaExceeded("Daily quota reached")
        if error:
            raise LLMError("Gateway provider request failed")
        return decode_reply(response["reply"])


class GatewayRun:
    def __init__(
        self,
        directory: Path,
        client: DockerClient,
        control: Path,
        state: dict[str, Any],
        journal: AdmissionJournal,
    ):
        self.directory = directory
        self.client = client
        self.control = control
        self.state = state
        self.journal = journal
        self.active: dict[str, AttemptWriter] = {}
        self.failed = False
        self._lock = threading.RLock()
        self.gateway = ""
        self.egress = ""

    def _save(self) -> None:
        _publish(self.directory / "gateway.json", json.dumps(self.state), mutable=True)

    def _labels(self, labels: ResourceLabels) -> list[str]:
        return labels.to_args() + ["--label", f"{OWNER}={self.state['owner']}"]

    def _network(self, labels: ResourceLabels, *, internal: bool) -> str:
        args = ["network", "create", "--driver", "bridge", *self._labels(labels)]
        if internal:
            args += ["--internal", "--opt", "com.docker.network.bridge.gateway_mode_ipv4=isolated"]
        return docker(self.client, [*args, "eval-" + secrets.token_hex(12)])

    def _start(self, cache: Path) -> None:
        self._save()
        alias = self.state["alias"]
        run = self.directory.name
        self.egress = self._network(
            ResourceLabels(run, "egress", account_alias=alias), internal=False
        )
        args = _PROFILES["gateway"].run_args()
        args[args.index("--network") + 1] = self.egress
        if os.getuid() != 0:
            args[args.index("--user") + 1] = f"{os.getuid()}:{os.getgid()}"
        self.gateway = docker(
            self.client,
            [
                "run",
                "-d",
                *args,
                *self._labels(ResourceLabels(run, "gateway", account_alias=alias)),
                "--sysctl",
                "net.ipv4.ip_forward=0",
                "--sysctl",
                "net.ipv6.conf.all.forwarding=0",
                "-v",
                f"{self.control}:/control:Z",
                "-v",
                f"{cache.resolve()}:/cache:z",
                self.state["image"],
            ],
        )
        # Allow the previous owner’s 60-second crash cooldown plus Docker setup.
        deadline = time.monotonic() + 95
        while not (self.control / "gateway.sock").exists():
            if (
                time.monotonic() >= deadline
                or docker(self.client, ["inspect", "--format", "{{.State.Running}}", self.gateway])
                != "true"
            ):
                raise RecoveryError("Gateway failed to start")
            time.sleep(0.05)
        self.check_health()

    def check_health(self) -> None:
        with self._lock:
            self._check_health()

    def _check_health(self) -> None:
        if self.failed:
            raise RecoveryError("Gateway unavailable")
        try:
            if self.journal.failed or not rpc(self.control / "gateway.sock", "health"):
                raise RecoveryError("Gateway accounting failed")
        except (OSError, RecoveryError) as exc:
            self.failed = True
            for writer in self.active.values():
                if not writer.closed:
                    writer.finish(
                        Attempt(
                            writer.identity.to_dict(),
                            config_hash=self.state["config_hash"],
                            outcome="infra_error",
                            reason_code="gateway_unavailable",
                            error_stage="solve",
                        ),
                        None,
                    )
            raise RecoveryError("Gateway unavailable") from exc

    @contextmanager
    def attempt(
        self, writer: AttemptWriter, limits: Limits, *, image: str = "eval-harness-react:base"
    ) -> Iterator[Endpoint]:
        with self._lock:
            self.check_health()
            identity = writer.identity
            key = identity.attempt_key
            if (
                identity.run_id != self.directory.name
                or identity.to_dict() in self.state["attempts"]
            ):
                raise RecoveryError("Invalid or reused gateway attempt")
            self.state["attempts"].append(identity.to_dict())
            self._save()
            self.active[key] = writer
        try:
            with ExitStack() as stack:
                net = self._network(identity.to_labels(role="internal"), internal=True)
                stack.callback(docker, self.client, ["network", "rm", net])
                docker(self.client, ["network", "connect", net, self.gateway])
                stack.callback(self._disconnect, net)
                self.check_health()
                agent = ContainerSandbox(
                    ContainerConfig(image, identity.to_labels()), client=self.client
                )
                args = agent._build_start_args()
                args[args.index("--network") + 1] = net
                args[2:2] = ["--label", f"{OWNER}={self.state['owner']}"]
                agent.container_id = docker(self.client, args)
                stack.callback(agent.stop)
                peers = json.loads(docker(self.client, ["network", "inspect", net]))[0][
                    "Containers"
                ]
                if set(peers) != {self.gateway, agent.container_id}:
                    raise RecoveryError("Unexpected internal network membership")
                ip = peers[agent.container_id]["IPv4Address"].split("/")[0]
                host = peers[self.gateway]["IPv4Address"].split("/")[0]
                token = rpc(
                    self.control / "gateway.sock",
                    "issue",
                    identity=identity.to_dict(),
                    limits=asdict(limits),
                    ip=ip,
                )
                try:
                    yield Endpoint(agent, net, ip, f"http://{host}:8080/v1/chat/completions", token)
                finally:
                    self.check_health()
                    rpc(self.control / "gateway.sock", "revoke", identity=identity.to_dict())
                    if not writer.closed and key in self.journal.limit_failures:
                        writer.finish(
                            Attempt(
                                identity.to_dict(),
                                config_hash=self.state["config_hash"],
                                outcome="limit_exceeded",
                                reason_code=self.journal.limit_failures[key],
                                within_budget=False,
                                error_stage="solve",
                            ),
                            None,
                        )
        finally:
            with self._lock:
                del self.active[key]

    def _disconnect(self, net: str) -> None:
        if not self.failed:
            docker(self.client, ["network", "disconnect", net, self.gateway])
        else:
            docker(self.client, ["rm", "-f", self.gateway])


@contextmanager
def gateway_run(
    directory: Path,
    policy: RunPolicy,
    provider: ProviderConfig,
    *,
    model: str,
    account_alias: str,
    config_hash: str,
    cache_dir: Path = Path("cache"),
    sampling: dict[str, Any] | None = None,
    max_output_tokens: int = 1024,
    fixture: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    api_key: str | None = None,
    resume: bool = False,
    owned: bool = False,
    image: str = "eval-harness-gateway:base",
) -> Iterator[GatewayRun]:
    """Supervise one gateway, with runner-owned durable storage and no published ports."""
    client = SubprocessDockerClient()
    if not fixture and not api_key:
        raise ValueError("Explicit provider key or fixture required")
    config = {
        "image": image,
        "policy": asdict(policy),
        "provider": asdict(provider),
        "model": model,
        "alias": account_alias,
        "sampling": sampling or {},
        "output": max_output_tokens,
        "fixture": fixture is not None,
        "config_hash": config_hash,
        "run_id": directory.name,
    }
    with (
        nullcontext() if owned else run_lock(directory, resume=resume),
        nullcontext() if owned else own_run(directory, [], client, inventory=resume),
    ):
        state: dict[str, Any] = {**config, "owner": secrets.token_hex(16), "attempts": []}
        if resume:
            previous = json.loads((directory / "gateway.json").read_text())
            if any(previous[k] != v for k, v in config.items()):
                raise RecoveryError("Changed gateway configuration")
            state["attempts"] = previous["attempts"]
        journal = AdmissionJournal(directory, policy, resume=resume)

        def dispatch(msg: dict[str, Any]) -> Any:
            if msg["action"] == "bootstrap":
                return {
                    **config,
                    "key": api_key,
                    "entries": [json.loads(line) for line in journal.path.read_text().splitlines()],
                }
            if msg["action"] == "append":
                journal.acknowledge(msg["entry"])
                return True
            if msg["action"] == "fixture" and fixture:
                return fixture(msg["payload"])
            raise RecoveryError("Unexpected gateway operation")

        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        control = _control_dir(state["owner"])
        control.mkdir(mode=0o700)
        run = GatewayRun(directory, client, control, state, journal)
        try:
            with listen(control / "runner.sock", dispatch):
                run._start(cache_dir)
                yield run
        finally:
            cleanup_gateway(directory, client)
