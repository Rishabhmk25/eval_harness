"""Run-local bearer credentials issued and revoked by the trusted runner."""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import TYPE_CHECKING

from harness.llm import ScopedCallContext
from harness.tasks import validate_relative_posix_path
from harness.types import Limits

if TYPE_CHECKING:
    from harness.runner import AttemptIdentity


class CredentialError(PermissionError):
    """A request has no active credential for this attempt and peer."""


@dataclass(frozen=True)
class _Grant:
    attempt_key: str
    peer_ip: str
    expires_at: float


class AttemptCredentials:
    """One active credential per attempt. Rotation keeps the attempt's call sequence."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        register: Callable[[str, Limits], None] | None = None,
    ) -> None:
        self._clock = clock
        self._register = register
        self._lock = threading.Lock()
        self._run_id: str | None = None
        self._grants: dict[bytes, _Grant] = {}
        self._current: dict[str, bytes] = {}
        self._sequences: dict[str, int] = {}

    def issue(
        self,
        identity: AttemptIdentity,
        *,
        peer_ip: str = "127.0.0.1",
        ttl_s: float = 300,
        limits: Limits | None = None,
    ) -> str:
        """Return the token once. Only its digest stays in the gateway."""
        if type(ttl_s) not in (int, float) or not 0 < ttl_s <= 900:
            raise ValueError("Credential lifetime must be in (0, 900] seconds")
        if (
            "/" in validate_relative_posix_path(identity.run_id)
            or "/" in validate_relative_posix_path(identity.arm_id)
            or validate_relative_posix_path(identity.task_key).count("/") != 1
            or identity.repeat < 0
            or identity.attempt_number < 1
        ):
            raise ValueError("Invalid attempt identity")
        peer = str(ip_address(peer_ip))
        key = identity.attempt_key
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).digest()
        with self._lock:
            if self._run_id is not None and self._run_id != identity.run_id:
                raise ValueError("Credential belongs to another run")
            if self._register:
                self._register(key, limits or Limits(10, 30000, 300, 900, 30))
            self._run_id = identity.run_id
            self._remove(key)
            self._grants[digest] = _Grant(key, peer, self._clock() + ttl_s)
            self._current[key] = digest
        return token

    def _remove(self, key: str) -> None:
        digest = self._current.pop(key, None)
        if digest is not None:
            del self._grants[digest]

    def revoke(self, identity: AttemptIdentity) -> None:
        with self._lock:
            self._remove(identity.attempt_key)

    def _active(self, digest: bytes) -> _Grant:
        grant = self._grants.get(digest)
        if grant is None:
            raise CredentialError
        if self._clock() >= grant.expires_at:
            self._remove(grant.attempt_key)
            raise CredentialError
        return grant

    def authorize(
        self, authorization: str, peer_ip: str, claimed_attempt: str | None = None
    ) -> ScopedCallContext:
        """Use only the server binding for attribution. An optional claim must agree."""
        match = re.fullmatch(r"Bearer +([A-Za-z0-9_-]{43})", authorization, re.ASCII | re.I)
        if not match:
            raise CredentialError
        digest = hashlib.sha256(match[1].encode()).digest()
        with self._lock:
            grant = self._active(digest)
            key = grant.attempt_key
            if grant.peer_ip != peer_ip or (claimed_attempt is not None and claimed_attempt != key):
                raise CredentialError
            seq = self._sequences.get(key, 0) + 1
            self._sequences[key] = seq

        def check_active() -> None:
            with self._lock:
                self._active(digest)

        return ScopedCallContext(f"gw-{uuid.uuid4().hex}", seq, key, check_active)
