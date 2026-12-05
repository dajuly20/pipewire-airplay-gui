"""MPRIS-Player finden, einem Stream zuordnen und Play/Pause schicken (ADR-0001 Abschnitt 8, ohne gi).

Läuft über ``busctl --user`` am Runner (kein direktes D-Bus in ``control``, ADR-0001 Importregeln).
Zuordnung Stream → Player (Reihenfolge, nur eindeutige Treffer):

1. Prozessbaum: PID des Streams (``application.process.id``) oder einer ihrer Vorfahren = PID des Players
   (Chrome: Audio-Hilfsprozess 740034 → Browser 60246).
2. Programmname: genau ein Player, dessen Prozessname dem ``application.process.binary`` des Streams
   entspricht.

Mehr als ein Kandidat → keiner (Knopf ausgegraut).
"""

from __future__ import annotations

import json
import re
from collections.abc import Generator, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pwairplay.errors import PwairplayError
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import Op, gather, settle, spawn

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

PREFIX = "org.mpris.MediaPlayer2."
OBJECT_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
BUSCTL_TIMEOUT_S = 3.0
LIST_ARGV = ("busctl", "--user", "--no-pager", "--no-legend", "list")
_BUS_NAME_RE = re.compile(r"^org\.mpris\.MediaPlayer2\.[A-Za-z0-9_][A-Za-z0-9_.-]{0,200}$")


@dataclass(frozen=True, slots=True)
class MprisPlayer:
    bus_name: str
    pid: int | None = None
    process: str | None = None
    status: str | None = None  # Playing / Paused / Stopped
    title: str | None = None
    artist: str | None = None

    @property
    def playing(self) -> bool:
        return self.status == "Playing"


def valid_bus_name(name: str) -> bool:
    return bool(_BUS_NAME_RE.match(name))


def parse_busctl_list(text: str) -> list[tuple[str, int | None, str | None]]:
    """``busctl --user list`` → (Name, PID, Prozess) aller MPRIS-Namen (Kopfzeile, falls da, wird übersprungen)."""
    out: list[tuple[str, int | None, str | None]] = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith(PREFIX) or not valid_bus_name(parts[0]):
            continue
        pid = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        proc = parts[2] if len(parts) > 2 and parts[2] != "-" else None
        out.append((parts[0], pid, proc))
    return out


def _variant(obj: Any) -> Any:
    return obj.get("data") if isinstance(obj, dict) and "type" in obj else obj


def parse_properties(text: str) -> tuple[str | None, str | None, str | None]:
    """``busctl --json=short get-property … PlaybackStatus Metadata`` → (Status, Titel, Künstler)."""
    status: str | None = None
    title: str | None = None
    artist: str | None = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        data = obj.get("data")
        if obj.get("type") == "s" and isinstance(data, str):
            status = data
        elif obj.get("type") == "a{sv}" and isinstance(data, dict):
            t = _variant(data.get("xesam:title"))
            if isinstance(t, str) and t.strip():
                title = t.strip()
            a = _variant(data.get("xesam:artist"))
            if isinstance(a, list):
                names = [x for x in a if isinstance(x, str) and x.strip()]
                artist = ", ".join(names) or None
            elif isinstance(a, str) and a.strip():
                artist = a.strip()
    return status, title, artist


def properties_argv(bus_name: str) -> list[str]:
    if not valid_bus_name(bus_name):
        raise ValueError(f"kein MPRIS-Name: {bus_name!r}")
    return [
        "busctl",
        "--user",
        "--json=short",
        "get-property",
        bus_name,
        OBJECT_PATH,
        PLAYER_IFACE,
        "PlaybackStatus",
        "Metadata",
    ]


def play_pause_argv(bus_name: str) -> list[str]:
    if not valid_bus_name(bus_name):
        raise ValueError(f"kein MPRIS-Name: {bus_name!r}")
    return ["busctl", "--user", "call", bus_name, OBJECT_PATH, PLAYER_IFACE, "PlayPause"]


def pause_argv(bus_name: str) -> list[str]:
    if not valid_bus_name(bus_name):
        raise ValueError(f"kein MPRIS-Name: {bus_name!r}")
    return ["busctl", "--user", "call", bus_name, OBJECT_PATH, PLAYER_IFACE, "Pause"]


def list_players(ctx: SystemContext) -> Op[list[MprisPlayer]]:
    """Alle MPRIS-Player mit Status und Titel. Fehler eines einzelnen Players → ohne Status/Titel."""

    def flow() -> Generator[Op[Any], Any, list[MprisPlayer]]:
        res: CommandResult = yield ctx.runner.run(list(LIST_ARGV), timeout=BUSCTL_TIMEOUT_S)
        if not res.ok:
            return []
        names = parse_busctl_list(res.stdout)
        ops = [settle(ctx.runner.run(properties_argv(n), timeout=BUSCTL_TIMEOUT_S)) for n, _p, _c in names]
        results = yield gather(*ops)
        players: list[MprisPlayer] = []
        for (name, pid, proc), op in zip(names, results, strict=True):
            status = title = artist = None
            if op.exception() is None and op.result().ok:
                status, title, artist = parse_properties(op.result().stdout)
            players.append(MprisPlayer(name, pid, proc, status, title, artist))
        return players

    return spawn(flow(), ctx.loop)


def play_pause(ctx: SystemContext, bus_name: str) -> Op[None]:
    """``PlayPause`` an genau diesen Player."""

    def flow() -> Generator[Op[Any], Any, None]:
        res: CommandResult = yield ctx.runner.run(play_pause_argv(bus_name), timeout=BUSCTL_TIMEOUT_S)
        if not res.ok:
            raise PwairplayError(res.stderr.strip()[:300] or f"busctl Exit {res.returncode}")

    return spawn(flow(), ctx.loop)


def pause(ctx: SystemContext, bus_name: str) -> Op[None]:
    """``Pause`` (nicht umschalten) an genau diesen Player."""

    def flow() -> Generator[Op[Any], Any, None]:
        res: CommandResult = yield ctx.runner.run(pause_argv(bus_name), timeout=BUSCTL_TIMEOUT_S)
        if not res.ok:
            raise PwairplayError(res.stderr.strip()[:300] or f"busctl Exit {res.returncode}")

    return spawn(flow(), ctx.loop)


def match_player(
    pid_chain: Sequence[int], binary: str | None, players: Iterable[MprisPlayer]
) -> MprisPlayer | None:
    """Player zu einem Stream: erst Prozessbaum (``pid_chain`` = PID und Vorfahren), dann Programmname.

    Nur eindeutige Treffer; sonst None.
    """
    plist = list(players)
    chain = set(pid_chain)
    by_pid = [p for p in plist if p.pid is not None and p.pid in chain]
    if len(by_pid) == 1:
        return by_pid[0]
    if len(by_pid) > 1:
        return None
    if binary:
        b = binary.rsplit("/", 1)[-1].casefold()
        by_name = [p for p in plist if p.process and p.process.casefold() == b]
        if len(by_name) == 1:
            return by_name[0]
    return None
