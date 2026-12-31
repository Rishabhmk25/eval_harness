"""Durable transmission holds for a single locked live run."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

from harness.artifacts import _publish
from harness.types import RunPolicy


class RunCeilingExceeded(RuntimeError):
    """A shared run ceiling prevents another transmission."""


class RecoveryError(RuntimeError):
    """Runner state cannot be safely reconciled."""


class AdmissionJournal:
    def __init__(self, directory: Path, policy: RunPolicy, *, resume: bool) -> None:
        self.path = directory / "admission.jsonl"
        # A separate durable head detects loss of even a whole, valid JSONL suffix.
        self.head = directory / "admission.head"
        self.checksum = hashlib.sha256()
        self.policy = policy
        self.lock = threading.Lock()
        self.logical_calls: dict[tuple[str, str], int] = {}
        self.holds: dict[str, int] = {}
        self.settled: dict[str, int] = {}
        self.cancelled: set[str] = set()
        self.failed = False
        self.seq = 0
        if resume:
            if not self.path.is_file():
                raise RecoveryError("Missing live admission journal")
            with self.path.open("rb") as stream:
                for line in stream:
                    if not line.endswith(b"\n"):
                        raise RecoveryError("Truncated live admission journal")
                    try:
                        entry = json.loads(line)
                        self._apply(entry)
                        self.checksum.update(line)
                    except (ValueError, TypeError, KeyError) as exc:
                        raise RecoveryError("Malformed live admission journal") from exc
            if not self.seq:
                raise RecoveryError("Empty live admission journal")
            if not self.head.is_file() or self.head.read_text() != self.checksum.hexdigest():
                raise RecoveryError("Damaged admission journal or missing head")
        else:
            self.path.touch(exist_ok=False)
            self._append({"action": "open"})

    def _apply(self, entry: dict[str, Any]) -> None:
        if entry["seq"] != self.seq + 1:
            raise RecoveryError("Out-of-order admission journal")
        action = entry["action"]
        if self.seq == 0:
            if action != "open":
                raise RecoveryError("Missing journal header")
        elif action == "logical_call":
            key = (entry["attempt_key"], entry["call_id"])
            if not all(isinstance(part, str) and part for part in key) or key in self.logical_calls:
                raise RecoveryError("Invalid or duplicate logical call")
            self.logical_calls[key] = 0
        else:
            tx = entry["transmission_id"]
            tokens = entry["tokens"]
            if not isinstance(tx, str) or not tx or type(tokens) is not int or tokens < 0:
                raise RecoveryError("Unbounded or invalid live reservation")
            if action == "reserve":
                if tx in self.holds or tx in self.settled or tx in self.cancelled or tokens == 0:
                    raise RecoveryError("Duplicate or unbounded reservation")
                if "call_id" in entry:
                    key = (entry["attempt_key"], entry["call_id"])
                    index = entry["transmission_index"]
                    if (
                        key not in self.logical_calls
                        or type(index) is not int
                        or index != self.logical_calls[key] + 1
                        or index > self.policy.max_transport_attempts
                    ):
                        raise RecoveryError("Invalid logical call transmission")
                    self.logical_calls[key] = index
                self.holds[tx] = tokens
            elif action == "settle" and tx in self.holds:
                self.settled[tx] = tokens
                del self.holds[tx]
            elif action == "cancel" and tx in self.holds and tokens == 0:
                self.cancelled.add(tx)
                del self.holds[tx]
            else:
                raise RecoveryError("Invalid reservation transition")
        self.seq += 1

    def _append(self, entry: dict[str, Any]) -> None:
        self.failed = True
        entry["seq"] = self.seq + 1
        self._apply(entry)
        line = (json.dumps(entry, allow_nan=False) + "\n").encode()
        with self.path.open("ab") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        self.checksum.update(line)
        _publish(self.head, self.checksum.hexdigest(), mutable=True)
        self.failed = False

    def _ceiling(self, required: int) -> str | None:
        if self.failed:
            raise RecoveryError("Admission journal unavailable")
        if len(self.holds) + len(self.settled) >= self.policy.max_upstream_requests:
            return "max_upstream_requests"
        if (
            sum(self.holds.values()) + sum(self.settled.values()) + required
            > self.policy.max_total_tokens
        ):
            return "max_total_tokens"
        return None

    def ceiling(self) -> str | None:
        with self.lock:
            return self._ceiling(1)

    def reserve(
        self,
        tx: str,
        tokens: int,
        attempt_key: str,
        *,
        call_id: str | None = None,
        transmission_index: int = 1,
    ) -> None:
        """Journal a logical call once, then its individual sends under the same lock."""
        with self.lock:
            reason = self._ceiling(tokens)
            if reason:
                raise RunCeilingExceeded(reason)
            entry: dict[str, Any] = {
                "action": "reserve",
                "transmission_id": tx,
                "tokens": tokens,
                "attempt_key": attempt_key,
            }
            if call_id is not None:
                if transmission_index == 1:
                    self._append(
                        {"action": "logical_call", "attempt_key": attempt_key, "call_id": call_id}
                    )
                entry.update(call_id=call_id, transmission_index=transmission_index)
            self._append(entry)

    def settle(self, tx: str, tokens: int) -> None:
        with self.lock:
            if self.failed:
                raise RecoveryError("Admission journal unavailable")
            if self.settled.get(tx) != tokens:
                self._append({"action": "settle", "transmission_id": tx, "tokens": tokens})

    def cancel_before_send(self, tx: str) -> None:
        with self.lock:
            if self.failed:
                raise RecoveryError("Admission journal unavailable")
            self._append({"action": "cancel", "transmission_id": tx, "tokens": 0})
