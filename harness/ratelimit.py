"""Single-owner account quotas with an injectable sliding-window clock."""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo


class QuotaError(RuntimeError):
    """Base error for quota and rate-limit failures."""


class AccountBusyError(QuotaError):
    """Another live run owns this provider account."""


class RequestTooLargeError(QuotaError):
    """Raised immediately when a request exceeds the full per-minute token allowance."""


@dataclass
class TokenReservation:
    """Tracks one admitted request's token hold until reconciled with actual usage."""

    id: str
    reserved_tokens: int
    timestamp: float
    settled: bool = False
    actual_tokens: int | None = None
    quota_day: date | None = None

    @property
    def effective_tokens(self) -> int:
        if self.settled and self.actual_tokens is not None:
            return self.actual_tokens
        return self.reserved_tokens


class DailyQuotaExceeded(QuotaError):
    """The next transmission exceeds a daily account allowance."""


class _DailyQuota:
    """One account snapshot, updated only under its host lock and admission mutex."""

    def __init__(
        self,
        path: Path,
        model: str,
        rpd: int | None,
        tpd: int | None,
        reset_timezone: str,
        wall_clock: Callable[[], float],
    ) -> None:
        for cap in (rpd, tpd):
            if cap is not None and (type(cap) is not int or cap <= 0):
                raise ValueError("Daily limits must be positive integers")
        self.path = path
        self.model = model
        self.rpd = rpd
        self.tpd = tpd
        self.zone = ZoneInfo(reset_timezone)
        self.clock = wall_clock
        self.day = self._today()
        self.models: dict[str, dict[str, dict[str, int]]] = {}
        self.failed = False
        if path.exists():
            self._load()

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock(), self.zone).date()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data["version"] != 1 or data["reset_timezone"] != self.zone.key:
                raise ValueError("Incompatible daily quota snapshot")
            self.day = date.fromisoformat(data["date"])
            self.models = data["models"]
            for bucket in self.models.values():
                if (
                    set(bucket) != {"holds", "settled"}
                    or bucket["holds"].keys() & bucket["settled"].keys()
                ):
                    raise ValueError("Invalid daily transmission inventory")
                for entries in bucket.values():
                    if any(type(n) is not int or n < 0 for n in entries.values()):
                        raise ValueError("Invalid daily token count")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise QuotaError("Invalid daily quota snapshot") from exc

    def _save(self) -> None:
        data = {
            "version": 1,
            "reset_timezone": self.zone.key,
            "date": self.day.isoformat(),
            "models": self.models,
        }
        # A failed write invalidates this owner. The previous snapshot stays
        # authoritative until the replacement and directory entry are durable.
        self.failed = True
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent, delete_on_close=False
        ) as stream:
            stream.write(json.dumps(data, separators=(",", ":"), allow_nan=False))
            stream.flush()
            os.fsync(stream.fileno())
            Path(stream.name).replace(self.path)
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        self.failed = False

    def _bucket(self) -> dict[str, dict[str, int]]:
        if self.failed:
            raise QuotaError("Daily quota persistence failed")
        today = self._today()
        if today < self.day:
            raise QuotaError("Daily quota clock moved backwards")
        if today > self.day:
            self.models.clear()
            self.day = today
        return self.models.setdefault(self.model, {"holds": {}, "settled": {}})

    def check(self, tx_id: str, tokens: int) -> None:
        bucket = self._bucket()
        if any(tx_id in entries for entries in bucket.values()):
            raise QuotaError("Duplicate daily reservation ID")
        if self.rpd is not None and sum(map(len, bucket.values())) >= self.rpd:
            raise DailyQuotaExceeded("RPD exhausted")
        used = sum(sum(entries.values()) for entries in bucket.values())
        if self.tpd is not None and used + tokens > self.tpd:
            raise DailyQuotaExceeded("TPD exhausted")

    def reserve(self, reservation: TokenReservation) -> None:
        # check() selected the day for this admission under the same lock.
        reservation.quota_day = self.day
        self.models[self.model]["holds"][reservation.id] = reservation.reserved_tokens
        self._save()

    def settle(self, tx_id: str, actual: int | None, day: date | None) -> None:
        bucket = self._bucket()
        if day is not None and day < self.day:
            return  # A late response belongs to yesterday's allowance.
        if tx_id in bucket["settled"]:
            if bucket["settled"][tx_id] != actual:
                raise QuotaError("Conflicting settlement")
            return
        if tx_id not in bucket["holds"]:
            raise QuotaError("Unknown daily reservation")
        del bucket["holds"][tx_id]
        if actual is not None:
            bucket["settled"][tx_id] = actual
        self._save()


class RateLimiter:
    """Share one instance among all workers in a run."""

    def __init__(
        self,
        *,
        rpm: int,
        tpm: int | None = None,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rpm <= 0:
            raise ValueError(f"rpm must be positive, got {rpm}")
        if tpm is not None and tpm <= 0:
            raise ValueError(f"tpm must be positive when set, got {tpm}")
        if window_s <= 0 or not math.isfinite(window_s):
            raise ValueError(f"window_s must be finite and positive, got {window_s}")
        self.rpm = rpm
        self.tpm = tpm
        self.window_s = window_s
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._owner_pid = os.getpid()
        self._closed = False
        self._daily: _DailyQuota | None = None
        self._requests: deque[TokenReservation] = deque()

    def _prune(self, now: float) -> None:
        while self._requests and self._requests[0].timestamp + self.window_s <= now:
            self._requests.popleft()

    @property
    def active_requests(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return len(self._requests)

    @property
    def active_tokens(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return sum(res.effective_tokens for res in self._requests)

    def _required_tokens(self, estimated_input_tokens: int, max_output_tokens: int) -> int:
        if any(type(n) is not int or n < 0 for n in (estimated_input_tokens, max_output_tokens)):
            raise ValueError("Token estimates must be non-negative integers")
        required = estimated_input_tokens + max_output_tokens
        if self.tpm is not None and required > self.tpm:
            raise RequestTooLargeError(
                f"Request requires {required} tokens, exceeding full TPM allowance {self.tpm}"
            )
        return required

    def _compute_wait(self, now: float, required_tokens: int) -> float:
        wait = 0.0
        if len(self._requests) >= self.rpm:
            wait = self._requests[0].timestamp + self.window_s - now
        if self.tpm is not None:
            excess = sum(r.effective_tokens for r in self._requests) + required_tokens - self.tpm
            if excess > 0:
                for res in self._requests:
                    excess -= res.effective_tokens
                    if excess <= 0:
                        wait = max(wait, res.timestamp + self.window_s - now)
                        break
        return wait

    def acquire(
        self,
        *,
        estimated_input_tokens: int = 0,
        max_output_tokens: int = 0,
        reservation_id: str | None = None,
        on_reserve: Callable[[TokenReservation], None] | None = None,
        blocking: bool = True,
        deadline_monotonic: float | None = None,
    ) -> TokenReservation:
        """Atomically reserve RPM and TPM. A nonblocking denial consumes neither."""
        if os.getpid() != self._owner_pid:
            raise QuotaError("Only the owning process can admit requests")
        required = self._required_tokens(estimated_input_tokens, max_output_tokens)
        tx_id = reservation_id or uuid.uuid4().hex
        while True:
            with self._lock:
                self._check_owner()
                now = self._clock()
                self._prune(now)
                if any(r.id == tx_id for r in self._requests):
                    raise QuotaError("Duplicate active reservation ID")
                if self._daily:
                    self._daily.check(tx_id, required)
                wait = self._compute_wait(now, required)
                if deadline_monotonic is not None and now + wait >= deadline_monotonic:
                    raise QuotaError("Cannot admit request before deadline")
                if wait <= 0:
                    reservation = TokenReservation(tx_id, required, now)
                    if self._daily:
                        self._daily.reserve(reservation)
                    if on_reserve:
                        try:
                            on_reserve(reservation)
                        except BaseException:
                            if self._daily:
                                self._daily.settle(tx_id, None, reservation.quota_day)
                            raise
                    self._requests.append(reservation)
                    return reservation
                if not blocking:
                    raise QuotaError("Minute quota unavailable")
            # Settlement and other admissions must remain possible during a wait.
            self._sleep(wait)

    def cancel_before_send(self, reservation: TokenReservation) -> None:
        """Release both slots only when the transport was never entered."""
        with self._lock:
            self._check_owner()
            for index, active in enumerate(self._requests):
                if active is reservation:
                    if active.settled:
                        raise QuotaError("Cannot cancel settled usage")
                    if self._daily:
                        self._daily.settle(active.id, None, active.quota_day)
                    del self._requests[index]
                    return
            if reservation.settled:
                raise QuotaError("Cannot cancel settled usage")
            if self._daily:
                self._daily.settle(reservation.id, None, reservation.quota_day)

    def _check_owner(self) -> None:
        if self._closed or os.getpid() != self._owner_pid:
            raise QuotaError("Live account ownership has ended")

    def reconcile(self, reservation: TokenReservation | str, *, actual_tokens: int | None) -> None:
        """Settle once by transmission ID, even after minute expiry or restart."""
        if actual_tokens is None:
            return
        if type(actual_tokens) is not int or actual_tokens < 0:
            raise ValueError("actual_tokens must be a non-negative integer")
        tx_id = reservation if isinstance(reservation, str) else reservation.id
        with self._lock:
            self._check_owner()
            now = self._clock()
            self._prune(now)
            active = next((r for r in self._requests if r.id == tx_id), None)
            if isinstance(reservation, TokenReservation):
                if active is not None and active is not reservation:
                    raise QuotaError("Reservation belongs to a different limiter")
                if active is None and not self._daily:
                    if reservation.timestamp + self.window_s <= now:
                        return
                    raise QuotaError("Reservation belongs to a different limiter")
            if active and active.settled and active.actual_tokens != actual_tokens:
                raise QuotaError("Conflicting settlement")
            if self._daily:
                day = reservation.quota_day if isinstance(reservation, TokenReservation) else None
                self._daily.settle(tx_id, actual_tokens, day)
            elif active is None:
                raise QuotaError("Unknown reservation")
            if active:
                active.actual_tokens = actual_tokens
                active.settled = True

    def _close(self) -> float | None:
        with self._lock:
            self._closed = True
            self._prune(self._clock())
            return self._requests[-1].timestamp + self.window_s if self._requests else None


@contextmanager
def live_account(
    account_alias: str,
    *,
    rpm: int,
    tpm: int | None = None,
    cache_dir: Path = Path("cache"),
    rpd: int | None = None,
    tpd: int | None = None,
    reset_timezone: str | None = None,
    model: str | None = None,
    wall_clock: Callable[[], float] = time.time,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[RateLimiter]:
    """Hold a nonblocking host lock for the run, including all probes and retries."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", account_alias):
        raise ValueError("Expected a path-safe account alias")
    limiter = RateLimiter(rpm=rpm, tpm=tpm, clock=clock, sleep=sleep)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"account-{account_alias}.lock"
    # Keep the same inode across owners. Closing the descriptor releases flock.
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AccountBusyError(f"Account {account_alias!r} already has a live run") from exc

        if rpd is not None or tpd is not None:
            if not reset_timezone:
                raise ValueError("Daily caps require reset_timezone")
            limiter._daily = _DailyQuota(
                path.with_suffix(".daily.json"), model or "", rpd, tpd, reset_timezone, wall_clock
            )

        # Retain only the minute cooldown in the lock file. A crash or reboot
        # leaves no trustworthy monotonic deadline, so wait out a whole window.
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        previous = lock.read()
        if previous:
            delay = limiter.window_s
            if previous.startswith(boot + " "):
                delay = float(previous.split()[1]) - clock()
            if delay > 0:
                sleep(delay)

        def mark(state: str) -> None:
            lock.seek(0)
            lock.write(state)
            lock.truncate()
            lock.flush()
            os.fsync(lock.fileno())

        mark("active")
        try:
            yield limiter
        finally:
            deadline = limiter._close()
            mark(f"{boot} {deadline}" if deadline is not None else "")


def call_with_replay_bypass(
    *,
    replay_hit: object | None,
    limiter: RateLimiter,
    dispatch: Callable[[], object],
    estimated_input_tokens: int = 0,
    max_output_tokens: int = 0,
    actual_tokens_fn: Callable[[object], int | None] | None = None,
) -> tuple[object, bool]:
    """Check a trusted replay hit before touching the limiter or upstream.

    Returns ``(reply, from_replay)``. A replay hit performs zero waits,
    zero quota reservations, and zero upstream dispatches.
    """
    if replay_hit is not None:
        return replay_hit, True
    reservation = limiter.acquire(
        estimated_input_tokens=estimated_input_tokens,
        max_output_tokens=max_output_tokens,
    )
    entered = False
    try:
        entered = True
        response = dispatch()
    except BaseException:
        if not entered:
            limiter.cancel_before_send(reservation)
        raise
    actual = actual_tokens_fn(response) if actual_tokens_fn is not None else None
    limiter.reconcile(reservation, actual_tokens=actual)
    return response, False
