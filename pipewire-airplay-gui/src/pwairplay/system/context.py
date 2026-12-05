"""SystemContext: bündelt alle Adapter (ADR-0001 Abschnitt 3). Ohne gi; ``live()`` lädt gi erst beim Aufruf."""

from __future__ import annotations

import os
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from pwairplay.model import RaopAnnouncement
from pwairplay.system.command import Runner
from pwairplay.system.ops import Loop, Op
from pwairplay.system.paths import Paths
from pwairplay.system.proc import LiveProc, ProcReader


class AvahiClient(Protocol):
    """Avahi-Schnittstelle (live: AvahiDBus, Tests: FakeAvahi)."""

    def browse_raop(self, *, timeout: float) -> Op[list[RaopAnnouncement]]:
        """Alle _raop._tcp-Dienste auflösen, bis AllForNow oder Zeitlimit. AvahiUnavailable, wenn kein Daemon."""
        ...

    def host_records(self, hostname: str, *, timeout: float) -> Op[tuple[str, ...]]:
        """Alle A-Records (IPv4) eines mDNS-Rechnernamens."""
        ...


def _now() -> datetime:
    return datetime.now().astimezone()


@dataclass
class SystemContext:
    runner: Runner
    avahi: AvahiClient
    loop: Loop
    paths: Paths
    proc: ProcReader
    clock: Callable[[], datetime] = _now
    hostname: str = field(default_factory=socket.gethostname)
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))

    @classmethod
    def live(cls) -> SystemContext:
        """Echter Kontext für die CLI: eigener GLib-Kontext, GioRunner, AvahiDBus. Braucht python3-gi."""
        from pwairplay.system.avahi import AvahiDBus
        from pwairplay.system.gloop import GLibLoop
        from pwairplay.system.runner import GioRunner

        loop = GLibLoop.private()
        return cls(
            runner=GioRunner(loop),
            avahi=AvahiDBus(loop),
            loop=loop,
            paths=Paths.from_env(),
            proc=LiveProc(),
        )
