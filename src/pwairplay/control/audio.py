"""Standardausgang setzen, Streams verschieben, Lautstärke mit Deckel (ADR-0001 Abschnitt 8, ohne gi).

Alle Befehle laufen über den Runner des Kontexts (``guard_argv`` prüft sie). Benutzt werden nur
``wpctl set-default``, ``wpctl set-volume --limit`` und ``pactl move-sink-input``; nichts davon hält den
Audio-Stapel an.

``pactl`` erwartet als Index die ``object.serial`` des Streams (pipewire-pulse), **nicht** die pw-dump-ID
(Fixture: Onkyo pw-dump 69, pactl 2090 = ``object.serial``).
"""

from __future__ import annotations

import math
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pwairplay.errors import CommandFailed, PwairplayError
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import Op, spawn

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

#: Feste Obergrenze der Lautstärke (Konzept Abschnitt 0: 100 %, nicht einstellbar höher).
VOLUME_CAP = 1.0
#: Schritt für Mausrad (5 %).
VOLUME_STEP = 0.05
WPCTL_TIMEOUT_S = 5.0
PACTL_TIMEOUT_S = 5.0


def clamp_volume(value: float, cap: float = VOLUME_CAP) -> float:
    """Auf 0 … ``cap`` begrenzen (``cap`` selbst höchstens 1.0), auf 2 Stellen gerundet."""
    top = min(max(cap, 0.0), VOLUME_CAP)
    if math.isnan(value):
        return 0.0
    return round(min(max(value, 0.0), top), 2)


def step_volume(
    current: float | None, steps: int, *, step: float = VOLUME_STEP, cap: float = VOLUME_CAP
) -> float:
    """Neue Lautstärke nach ``steps`` Mausrad-Rasten (positiv = lauter), mit Deckel. Unbekannt → von 0."""
    return clamp_volume((current or 0.0) + steps * step, cap)


def set_default_argv(node_id: int) -> list[str]:
    return ["wpctl", "set-default", str(int(node_id))]


def move_stream_argv(stream_serial: int, sink_name: str) -> list[str]:
    if not sink_name or sink_name.startswith("-"):
        raise ValueError(f"ungültiger Ausgangsname: {sink_name!r}")
    return ["pactl", "move-sink-input", str(int(stream_serial)), sink_name]


def release_target_argv(stream_id: int, key: str) -> list[str]:
    """Gemerktes Ziel eines Streams freigeben (Wert -1 = dem Standardausgang folgen, ADR-0005 Abschnitt 4)."""
    if key not in ("target.object", "target.node"):
        raise ValueError(f"kein Ziel-Schlüssel: {key!r}")
    # "--" vor den Positionsargumenten: sonst hält pw-metadata den Wert "-1" für eine Option
    # ("invalid option -- '1'", Julian live 13.12.).
    return ["pw-metadata", "-n", "default", "--", str(int(stream_id)), key, "-1"]


def mute_argv(stream_serial: int, mute: bool) -> list[str]:
    return ["pactl", "set-sink-input-mute", str(int(stream_serial)), "1" if mute else "0"]


def set_volume_argv(node_id: int, value: float, cap: float = VOLUME_CAP) -> list[str]:
    top = clamp_volume(cap, VOLUME_CAP)
    return [
        "wpctl",
        "set-volume",
        "--limit",
        f"{top:.2f}",
        str(int(node_id)),
        f"{clamp_volume(value, top):.2f}",
    ]


def _checked(ctx: SystemContext, argv: Sequence[str], timeout: float) -> Op[CommandResult]:
    def flow() -> Generator[Op[Any], Any, CommandResult]:
        res: CommandResult = yield ctx.runner.run(list(argv), timeout=timeout)
        return res.check()

    return spawn(flow(), ctx.loop)


def set_default(ctx: SystemContext, node_id: int) -> Op[CommandResult]:
    """Ausgang zum System-Standardausgang machen (``wpctl set-default <id>``)."""
    return _checked(ctx, set_default_argv(node_id), WPCTL_TIMEOUT_S)


def set_volume(
    ctx: SystemContext, node_id: int, value: float, *, cap: float = VOLUME_CAP
) -> Op[CommandResult]:
    """Lautstärke setzen, nie über ``cap`` (wpctl ``--limit`` und eigene Begrenzung)."""
    return _checked(ctx, set_volume_argv(node_id, value, cap), WPCTL_TIMEOUT_S)


@dataclass(frozen=True, slots=True)
class Move:
    """Ein Stream (pw-dump-ID, ``object.serial`` für pactl) soll auf ``sink_name``."""

    stream_id: int
    stream_serial: int
    sink_name: str


def move_streams(ctx: SystemContext, moves: Sequence[Move]) -> Op[list[str]]:
    """Streams nacheinander verschieben. Ergebnis: Fehlertexte (leer = alles verschoben).

    Gilt „nur jetzt“: der System-Standardausgang bleibt, wie er ist.
    """

    def flow() -> Generator[Op[Any], Any, list[str]]:
        errors: list[str] = []
        for m in moves:
            try:
                yield _checked(ctx, move_stream_argv(m.stream_serial, m.sink_name), PACTL_TIMEOUT_S)
            except (CommandFailed, PwairplayError, ValueError) as exc:
                errors.append(f"#{m.stream_id}: {exc}")
        return errors

    return spawn(flow(), ctx.loop)


def release_targets(ctx: SystemContext, release: Sequence[tuple[int, str]]) -> Op[list[str]]:
    """Gemerkte Ziele freigeben (``pw-metadata … -1``); Ergebnis: Fehlertexte."""
    return _each(ctx, [release_target_argv(sid, key) for sid, key in release])


def set_mute(ctx: SystemContext, serials: Sequence[int], mute: bool) -> Op[list[str]]:
    """Streams (``object.serial``) stumm bzw. wieder laut schalten; Ergebnis: Fehlertexte."""
    return _each(ctx, [mute_argv(ser, mute) for ser in serials])


def _first_line(exc: Exception, limit: int = 160) -> str:
    """Kurzer Fehlertext für Tray/Popup: erste nicht leere Zeile, gekürzt (keine Hilfe-Ausgaben im Popup)."""
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    text = lines[0] if lines else type(exc).__name__
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _each(ctx: SystemContext, argvs: Sequence[Sequence[str]]) -> Op[list[str]]:
    def flow() -> Generator[Op[Any], Any, list[str]]:
        errors: list[str] = []
        for argv in argvs:
            try:
                yield _checked(ctx, argv, PACTL_TIMEOUT_S)
            except PwairplayError as exc:
                errors.append(f"{' '.join(argv[:2])}: {_first_line(exc)}")
        return errors

    return spawn(flow(), ctx.loop)
