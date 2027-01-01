"""Centralized event ordering and structured trace coverage (T3.3)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

from harness.types import Event

VALID_EVENT_SOURCES: frozenset[str] = frozenset({"runner", "gateway", "grader", "adapter"})


_CREDENTIAL = re.compile(
    r"""(?ix)(["']?(?:[\w-]*api[_-]?key|[\w-]*token|password|secret|authorization|
        proxy-authorization|cookie|set-cookie)["']?\s*[:=]\s*)
        (?:bearer\s+|basic\s+)?(?:"[^"]*"|'[^']*'|[^\s,;&}]+)"""
)
_TOKEN = re.compile(r"(?i)\b(?:bearer\s+|sk-|gsk_|nvapi-|ghp_)[a-z0-9._~+/=-]+")
_HEADER = re.compile(r"(?im)\b(?:(?:proxy-)?authorization|(?:set-)?cookie):[^\r\n]*")


class Redactor:
    """Scrub configured credentials and recognizable authentication fields."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        values = set(secrets)
        values.update(
            value
            for name, value in os.environ.items()
            if name.endswith(("_API_KEY", "_TOKEN", "_PASSWORD", "_SECRET"))
        )
        self.values = sorted(filter(None, values), key=len, reverse=True)

    def clean(self, value: str) -> str:
        for secret in self.values:
            value = value.replace(secret, "[REDACTED]")
        value = _HEADER.sub("[REDACTED]", value)
        value = _CREDENTIAL.sub(r"\1[REDACTED]", value)
        return _TOKEN.sub("[REDACTED]", value)

    def event(self, event: Event) -> Event:
        updates: dict[str, Any] = {}
        for field in fields(event):
            value = getattr(event, field.name)
            if isinstance(value, str):
                updates[field.name] = self.clean(value)
        return replace(event, **updates)


@dataclass(frozen=True)
class Trace:
    events: tuple[Event, ...]
    issues: tuple[str, ...]


def read_trace(path: Path, *, secrets: Iterable[str] = ()) -> Trace:
    """Read surviving events for inspection without renumbering or echoing bad rows."""
    redact = Redactor(secrets)
    events = []
    issues = []
    expected = 1
    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return Trace((), ("missing event log",))
    with stream:
        for line_no, line in enumerate(stream, 1):
            if not line.endswith(b"\n"):
                issues.append(f"truncated record at line {line_no}")
                break
            try:
                event = Event(**json.loads(line))
                if type(event.seq) is not int or event.seq < 1:
                    raise ValueError
            except (TypeError, ValueError):
                issues.append(f"invalid record at line {line_no}")
                continue
            if event.seq > expected:
                issues.append(f"missing events {expected}–{event.seq - 1}")
            elif event.seq < expected:
                issues.append(f"out-of-order event {event.seq}")
            expected = max(expected, event.seq + 1)
            events.append(redact.event(event))
    if not events:
        issues.append("no complete events")
    return Trace(tuple(events), tuple(issues))


def argument_digest(arguments: Any) -> str:
    """Return a canonical SHA-256 digest of tool arguments."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class EventLog:
    """Thread-safe event collector assigning monotonic sequence numbers centrally."""

    def __init__(
        self,
        attempt_key: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        secrets: Iterable[str] = (),
        sink: Callable[[Event], None] | None = None,
    ) -> None:
        self.attempt_key = attempt_key
        self.redactor = Redactor(secrets)
        self._clock = clock
        self._sink = sink
        self._start = clock()
        self._seq = 0
        self._lock = threading.Lock()
        self.events: list[Event] = []

    def emit(
        self,
        *,
        kind: str,
        source: str,
        summary: str = "",
        call_id: str | None = None,
        parent_id: str | None = None,
        payload_ref: str | None = None,
    ) -> Event:
        if source not in VALID_EVENT_SOURCES:
            raise ValueError(
                f"Invalid event source {source!r}; expected one of {sorted(VALID_EVENT_SOURCES)}"
            )
        with self._lock:
            self._seq += 1
            elapsed_ms = max(0.0, (self._clock() - self._start) * 1000.0)
            event = Event(
                attempt_key=self.attempt_key,
                seq=self._seq,
                elapsed_ms=elapsed_ms,
                kind=kind,
                source=source,
                call_id=call_id,
                parent_id=parent_id,
                payload_ref=payload_ref,
                summary=summary,
            )
            event = self.redactor.event(event)
            self.events.append(event)
            if self._sink is not None:
                self._sink(event)
        return event

    def record_model(
        self,
        *,
        call_id: str,
        source: str = "gateway",
        summary: str,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        transmission_index: int = 1,
    ) -> Event:
        detail = f"{summary} tx={transmission_index} tokens=({prompt_tokens},{completion_tokens})"
        return self.emit(kind="model_call", source=source, call_id=call_id, summary=detail)

    def record_tool(
        self,
        *,
        call_id: str,
        name: str,
        arguments: Any,
        status: str,
        parent_id: str | None = None,
    ) -> Event:
        digest = argument_digest(arguments)
        return self.emit(
            kind="tool_call",
            source="adapter",
            call_id=call_id,
            parent_id=parent_id,
            summary=f"{name} args={digest} status={status}",
        )

    def record_edit(self, *, path: str, content_digest: str, call_id: str | None = None) -> Event:
        return self.emit(
            kind="edit",
            source="adapter",
            call_id=call_id,
            summary=f"edit {path} digest={content_digest}",
        )

    def record_wait(self, *, duration_s: float, reason: str, call_id: str | None = None) -> Event:
        return self.emit(
            kind="wait",
            source="gateway",
            call_id=call_id,
            summary=f"wait {duration_s:.3f}s reason={reason}",
        )

    def record_retry(self, *, attempt: int, reason: str, call_id: str | None = None) -> Event:
        return self.emit(
            kind="retry",
            source="gateway",
            call_id=call_id,
            summary=f"retry #{attempt} reason={reason}",
        )

    def record_grade(self, *, correctness: bool | None, reason: str) -> Event:
        return self.emit(
            kind="grade",
            source="grader",
            summary=f"correctness={correctness} reason={reason}",
        )
