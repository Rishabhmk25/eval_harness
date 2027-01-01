"""Private, single-writer attempt artifacts. Only record.json commits the attempt."""

import json
import os
import time
import uuid
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING

from harness.events import Redactor
from harness.tasks import validate_output_files, validate_relative_posix_path
from harness.types import Attempt, Event, Grade, Submission, attempt_from_json, attempt_to_json

if TYPE_CHECKING:
    from harness.runner import AttemptIdentity


class ReplayError(RuntimeError):
    """A replay failed at the first mismatched source event."""

    def __init__(self, seq: int, reason: str):
        self.seq = seq
        super().__init__(f"Replay divergence at event {seq}: {reason}")


def _publish(path: Path, data: str, *, mutable: bool = False) -> None:
    temporary = (
        path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        if mutable
        else path.with_suffix(".tmp")
    )
    with temporary.open("x", encoding="utf-8") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


class AttemptWriter:
    def __init__(self, root: Path, identity: "AttemptIdentity", start: float) -> None:
        for name in (identity.run_id, identity.arm_id):
            if "/" in validate_relative_posix_path(name):
                raise ValueError("Expected a single ID component")
        task = validate_relative_posix_path(identity.task_key)
        if task.count("/") != 1 or identity.repeat < 0 or identity.attempt_number < 1:
            raise ValueError("Invalid attempt identity")
        self.redactor = Redactor()
        self.identity = identity
        self.start = start
        self.clock = time.monotonic
        self.seq = 0
        self.closed = False
        self.path = (
            root
            / identity.run_id
            / "trials"
            / identity.arm_id
            / task
            / str(identity.repeat)
            / f"attempt-{identity.attempt_number}"
        )
        self.path.mkdir(mode=0o700, parents=True, exist_ok=False)
        for folder in ("outputs", "requests", "responses"):
            (self.path / folder).mkdir()

    def event(self, event: Event) -> None:
        if self.closed:
            raise RuntimeError("Attempt already committed")
        self.seq += 1
        ordered = replace(
            event,
            attempt_key=self.identity.attempt_key,
            seq=self.seq,
            elapsed_ms=(self.clock() - self.start) * 1000,
        )
        with (self.path / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(asdict(self.redactor.event(ordered)), allow_nan=False) + "\n")
            stream.flush()

    def solver_finished(self) -> None:
        """Replay writers advance the virtual clock to the recorded solver boundary."""

    def stage(self, kind: str) -> None:
        self.event(Event(self.identity.attempt_key, 0, 0, kind, "runner"))

    def outputs(self, submission: Submission) -> None:
        for name in validate_output_files(list(submission.files)):
            target = self.path / "outputs" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(submission.files[name].encode("utf-8"))

    def finish(self, record: Attempt, grade: Grade | None) -> None:
        if self.closed or record.identity != self.identity.to_dict():
            raise ValueError("Attempt already committed or mismatched identity")
        if grade is not None:
            _publish(self.path / "grade.json", json.dumps(asdict(grade), allow_nan=False))
        self.stage(record.outcome or "interrupted")
        self.closed = True
        _publish(self.path / "record.json", attempt_to_json(record))


def load_record(path: Path) -> Attempt | None:
    """A missing commit or truncated event tail leaves the attempt incomplete."""
    record = path / "record.json"
    if not record.exists():
        return None
    events = path / "events.jsonl"
    if not events.exists():
        return None
    last = None
    with events.open("rb") as stream:
        for seq, line in enumerate(stream, 1):
            if not line.endswith(b"\n"):
                return None
            last = json.loads(line)
            if last["seq"] != seq:
                return None
    attempt = attempt_from_json(record.read_text(encoding="utf-8"))
    if last is None or last["kind"] != (attempt.outcome or "interrupted"):
        return None
    return attempt
