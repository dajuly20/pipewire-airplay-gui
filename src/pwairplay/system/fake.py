"""Fakes für Tests: FakeLoop, FakeRunner, FakeAvahi, FakeProc (ohne gi, ohne Systemzugriff)."""

from __future__ import annotations

import heapq
import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pwairplay.errors import AvahiUnavailable, CommandMissing, CommandTimeout, UnexpectedCommand
from pwairplay.model import RaopAnnouncement
from pwairplay.system.command import CommandResult, RaopUnloadGrant, validate_argv
from pwairplay.system.ops import Op
from pwairplay.system.paths import Paths


class _Timer:
    __slots__ = ("cancelled",)

    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeLoop:
    """Loop mit simulierter Zeit. Ohne Arbeit und ohne Timer → RuntimeError statt Hängen."""

    def __init__(self) -> None:
        self.time = 0.0
        self._soon: list[Callable[[], None]] = []
        self._timers: list[tuple[float, int, _Timer, Callable[[], None]]] = []
        self._seq = itertools.count()

    def now(self) -> float:
        return self.time

    def call_soon(self, cb: Callable[[], None]) -> None:
        self._soon.append(cb)

    def call_later(self, delay: float, cb: Callable[[], None]) -> _Timer:
        t = _Timer()
        heapq.heappush(self._timers, (self.time + max(0.0, delay), next(self._seq), t, cb))
        return t

    def iterate(self, deadline: float) -> None:
        if self._soon:
            batch, self._soon = self._soon, []
            for cb in batch:
                cb()
            return
        while self._timers and self._timers[0][2].cancelled:
            heapq.heappop(self._timers)
        if self._timers:
            when, _, timer, cb = heapq.heappop(self._timers)
            if when > deadline:
                heapq.heappush(self._timers, (when, next(self._seq), timer, cb))
                self.time = deadline
                return
            self.time = max(self.time, when)
            cb()
            return
        raise RuntimeError("FakeLoop: nichts mehr zu tun, Op wird nie fertig")


Response = CommandResult | BaseException | Callable[[tuple[str, ...]], CommandResult]


@dataclass
class FakeRunner:
    """Antwortet auf bekannte argv; unbekannte → UnexpectedCommand. Merkt sich alle Aufrufe."""

    responses: dict[tuple[str, ...], Response] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    envs: list[Mapping[str, str] | None] = field(default_factory=list)

    def add(self, argv: Sequence[str], stdout: str = "", *, returncode: int = 0, stderr: str = "") -> None:
        key = tuple(argv)
        self.responses[key] = CommandResult(key, returncode, stdout, stderr)

    def add_error(self, argv: Sequence[str], exc: BaseException) -> None:
        self.responses[tuple(argv)] = exc

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        env: Mapping[str, str] | None = None,
        grant: RaopUnloadGrant | None = None,
    ) -> Op[CommandResult]:
        key = validate_argv(argv) if grant is None else validate_argv(argv, grant=grant)
        self.calls.append(key)
        self.envs.append(env)
        resp = self.responses.get(key)
        if resp is None:
            return Op.failed(UnexpectedCommand(" ".join(key)))
        if isinstance(resp, BaseException):
            return Op.failed(resp)
        if isinstance(resp, CommandResult):
            return Op.resolved(resp)
        return Op.resolved(resp(key))


def missing(command: str) -> CommandMissing:
    return CommandMissing(f"{command}: not found", command=command)


def timeout(command: str) -> CommandTimeout:
    return CommandTimeout(command, command=command)


@dataclass
class FakeAvahi:
    announcements: list[RaopAnnouncement] = field(default_factory=list)
    records: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unavailable: bool = False
    record_calls: list[str] = field(default_factory=list)

    def browse_raop(self, *, timeout: float) -> Op[list[RaopAnnouncement]]:
        if self.unavailable:
            return Op.failed(AvahiUnavailable("org.freedesktop.Avahi hat keinen Besitzer"))
        return Op.resolved(list(self.announcements))

    def host_records(self, hostname: str, *, timeout: float) -> Op[tuple[str, ...]]:
        self.record_calls.append(hostname)
        if self.unavailable:
            return Op.failed(AvahiUnavailable("org.freedesktop.Avahi hat keinen Besitzer"))
        for key, value in self.records.items():
            if key.casefold() == hostname.casefold():
                return Op.resolved(value)
        return Op.resolved(())


@dataclass
class FakeProc:
    cgroups: dict[int, str] = field(default_factory=dict)
    parents: dict[int, int] = field(default_factory=dict)

    def cgroup(self, pid: int) -> str | None:
        return self.cgroups.get(pid)

    def parent(self, pid: int) -> int | None:
        return self.parents.get(pid)


FIXED_NOW = datetime(2026, 12, 5, 16, 30, 0, tzinfo=timezone(timedelta(hours=1)))


def fake_paths(root: Path = Path("/nonexistent/pwairplay-test")) -> Paths:
    return Paths(config_dir=root / "config", state_dir=root / "state", runtime_dir=root / "run")
