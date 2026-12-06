"""Pegel messen, ohne auf eine falsche Null hereinzufallen (0.1.2; gemeinsam für busy.py und repair.py).

Live 06.12. (Koordinator am Laptop): Eine kurze Messung (``timeout 0.7``, auch 2 s) liefert für **alle** Quellen 0,
weil eine schlafende Quelle erst nach bis zu ~3 s Daten schickt. Wer nach 0,5 s auswertet, hält jedes Mikro für
tot (und ein Monitor-Mitschnitt hielte laufende Musik für still).

Deshalb: Mitschnitt bis höchstens ``max_s`` in eine eigene Datei, die Datei alle :data:`POLL_S` ansehen und
früh abbrechen, sobald genug echte Daten da sind und das Ergebnis feststeht (``stop_peak`` erreicht). Mehrere
Messungen laufen **parallel**, damit es nicht ``max_s`` × N dauert. Ausgewertet wird nur der Spitzenpegel; die
Datei wird sofort gelöscht (nie Ton speichern).

Ergebnis je Messung (:class:`LevelResult`):

- ``bytes == 0`` nach vollem Zeitlimit (parec endete normal durch ``timeout``) → ``no_samples``,
- Daten ≥ ``need_bytes``, alle exakt 0 → ``zero`` (digitale Null; Raumstille ist nie exakt 0),
- Spitzenpegel > 0 → ``ok``,
- sonst (parec-Fehler, abgebrochen, zu wenig Daten) → ``unmeasured``. Daraus folgt **nie** ein Eingriff.
"""

from __future__ import annotations

import array
import contextlib
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pwairplay.errors import OpCancelled, PwairplayError
from pwairplay.system.command import CommandResult, Grant
from pwairplay.system.ops import Op, run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

POLL_S = 0.1
#: Rückgabewert von ``timeout``, wenn es den Befehl beendet hat (der Normalfall bei vollem Zeitlimit).
TIMEOUT_RC = 124


@dataclass(frozen=True, slots=True)
class LevelJob:
    key: str
    argv: tuple[str, ...]
    path: Path
    grant: Grant | None = None


@dataclass(frozen=True, slots=True)
class LevelResult:
    key: str
    state: str  # "ok" | "zero" | "no_samples" | "unmeasured"
    peak: float | None  # 0..1, None ohne Daten
    nbytes: int
    detail: str = ""

    @property
    def dead(self) -> bool:
        return self.state in ("zero", "no_samples")


def peak_of(data: bytes) -> float | None:
    """Spitzenpegel (0..1) aus s16le-Daten; None ohne Daten."""
    if len(data) < 2:
        return None
    samples = array.array("h")
    samples.frombytes(data[: len(data) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return max(abs(s) for s in samples) / 32768.0


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def classify(
    data: bytes, *, returncode: int | None, need_bytes: int, early: bool, detail: str = ""
) -> tuple[str, float | None, str]:
    """(state, peak, detail) nach den Regeln der Moduldoku. ``returncode`` None = abgebrochen/Fehler."""
    peak = peak_of(data)
    if (
        peak is not None
        and peak > 0.0
        and (early or returncode in (0, TIMEOUT_RC) or len(data) >= need_bytes)
    ):
        return "ok", peak, detail
    if returncode == TIMEOUT_RC and not data:
        return "no_samples", None, detail or "keine Samples bis zum Zeitlimit"
    if returncode in (0, TIMEOUT_RC) and len(data) >= need_bytes:
        return "zero", peak, detail or "nur digitale Null"
    if returncode not in (None, 0, TIMEOUT_RC):
        return "unmeasured", peak, detail or f"parec endete mit {returncode}"
    return "unmeasured", peak, detail or "zu wenig Daten"


@dataclass
class _Run:
    job: LevelJob
    op: Op[CommandResult] | None = None
    early: bool = False
    result: LevelResult | None = None
    detail: str = field(default="")


_OWN_FILE_RE = re.compile(r"^(?:mic|level)-[0-9]{1,10}-([0-9]{1,10})\.raw$")


def cleanup_stale(directory: Path, proc_root: Path = Path("/proc")) -> int:
    """Liegengebliebene eigene Messdateien (``mic-*.raw``, ``level-*.raw``) löschen, deren Prozess nicht mehr
    läuft (Absturz, SIGKILL). Dateien laufender Messungen (andere PID lebt) bleiben. Anzahl gelöschter Dateien."""
    n = 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    for f in entries:
        m = _OWN_FILE_RE.match(f.name)
        if m is None or f.is_symlink() or not f.is_file():
            continue
        if (proc_root / m.group(1)).exists():
            continue
        with contextlib.suppress(OSError):
            f.unlink()
            n += 1
    return n


def _bind(fn: Callable[[_Run, Op[CommandResult]], None], r: _Run) -> Callable[[Op[CommandResult]], None]:
    return lambda op: fn(r, op)


def measure(
    ctx: SystemContext,
    jobs: Sequence[LevelJob],
    *,
    max_s: float,
    need_bytes: int,
    stop_peak: float,
) -> dict[str, LevelResult]:
    """Alle ``jobs`` parallel messen (siehe Moduldoku). Früher Abbruch, sobald ≥ ``need_bytes`` Daten da sind und
    der Spitzenpegel ≥ ``stop_peak`` ist (eindeutig „ok“/„hörbar“); sonst bis ``max_s``. Abbrechen beendet nur den
    eigenen Kindprozess samt seiner Prozessgruppe (Op.cancel, im GioRunner kill_own_child: timeout und parec)."""
    runs = [_Run(j) for j in jobs]
    all_done: Op[None] = Op()

    def finish(r: _Run, res: CommandResult | None, detail: str = "") -> None:
        if r.result is not None:
            return
        data = _read(r.job.path)
        with contextlib.suppress(OSError):
            r.job.path.unlink()
        rc = None if res is None else res.returncode
        state, peak, why = classify(data, returncode=rc, need_bytes=need_bytes, early=r.early, detail=detail)
        r.result = LevelResult(r.job.key, state, peak, len(data), why)

    def on_done(r: _Run, op: Op[CommandResult]) -> None:
        exc = op.exception()
        if exc is None:
            finish(r, op.result())
        elif isinstance(exc, OpCancelled) and r.early:
            finish(r, None)
        else:
            finish(r, None, str(exc)[:200] or type(exc).__name__)
        check_all()

    def check_all() -> None:
        if not all_done.done() and all(r.result is not None for r in runs):
            all_done.set_result(None)

    for r in runs:
        try:
            r.job.path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                r.job.path.unlink()
            r.op = ctx.runner.run(r.job.argv, timeout=max_s + 3.0, grant=r.job.grant)
        except (PwairplayError, OSError, TypeError, ValueError) as err:
            finish(r, None, str(err)[:200])
            continue
        r.op.add_done(_bind(on_done, r))

    def poll() -> None:
        if all_done.done():
            return
        for r in runs:
            if r.result is not None or r.op is None:
                continue
            data = _read(r.job.path)
            peak = peak_of(data)
            if len(data) >= need_bytes and peak is not None and peak >= stop_peak and stop_peak > 0:
                r.early = True
                r.op.cancel()
        check_all()
        if not all_done.done():
            ctx.loop.call_later(POLL_S, poll)

    check_all()
    if not all_done.done():
        ctx.loop.call_later(POLL_S, poll)
    try:
        run_sync(all_done, ctx.loop, timeout=max_s + 10.0)
    except PwairplayError:
        for r in runs:
            if r.result is None:
                if r.op is not None:
                    r.op.cancel()
                finish(r, None, "Zeitlimit der Messung")
    return {r.job.key: r.result for r in runs if r.result is not None}
