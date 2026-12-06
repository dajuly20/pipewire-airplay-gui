"""„Spielt hier gerade wirklich Ton?“ für eigene AirPlay-Ausgänge (S2-16, ADR-0005 Nachtrag S2-16).

Live 05.12.: Die Claude-App und Chrome halten ihren Stream dauerhaft offen (RUNNING), meist ohne Ton. Die alte
Prüfung (Node oder Stream ``running``) meldete deshalb immer „belegt“, und ``apply`` brach ab.

Ein Ausgang zählt nur als **belegt**, wenn alles zutrifft:

1. der Ausgang (Audio/Sink) ist ``running`` (sonst ist er ohnehin still, nichts wird geweckt),
2. mindestens ein Stream darauf ist ``running`` und nicht stumm (``mute``) und nicht auf 0 % – pausierte
   (corked) Streams sind in PipeWire nicht ``running``,
3. der **Spitzenpegel** am Monitor des Ausgangs erreicht in :data:`LEVEL_SECONDS` mindestens
   :data:`LEVEL_THRESHOLD` (linear, 1,0 = Vollaussteuerung; 0,001 ≈ −60 dBFS).

Messung nur lesend: ``timeout -s INT 0.3 parec -d <sink>.monitor --raw …`` in eine Datei unter
``$XDG_RUNTIME_DIR/pipewire-airplay-gui/``. Gemessen wird nur an einem Ausgang, der schon läuft (Punkt 1);
ein Monitor-Mitschnitt weckt keinen anderen Ausgang (anders als Pegelanzeigen für *alle* Ausgänge, S2-7).
Ist die Messung nicht möglich (parec fehlt, Fehler, keine Daten), gilt der Ausgang als belegt (sicherer Fehler,
``reason = "unmeasured"``).
"""

from __future__ import annotations

import array
import contextlib
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pwairplay.errors import PwairplayError
from pwairplay.state.graph import PwGraph, PwNode
from pwairplay.system.ops import run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

LEVEL_THRESHOLD = 0.001  # ≈ −60 dBFS; Live 05.12.: Chrome mit Musik 0,02–0,2, stille Streams liefern 0
LEVEL_SECONDS = 0.3
LEVEL_RATE = 8000
OWN_PREFIX = "airplay."


@dataclass(frozen=True, slots=True)
class BusyOutput:
    """Ein eigener Ausgang, über den gerade hörbarer Ton läuft (oder dessen Pegel nicht messbar war)."""

    node_id: int
    node_name: str
    target_id: str | None
    name: str  # Anzeigename (node.description)
    reason: str  # "audible" | "unmeasured"
    peak: float | None = None
    streams: tuple[str, ...] = ()  # Programme, die darauf laufen

    def to_json(self) -> dict[str, object]:
        return {
            "node_id": self.node_id,
            "node_name": self.node_name,
            "target_id": self.target_id,
            "name": self.name,
            "reason": self.reason,
            "peak": None if self.peak is None else round(self.peak, 4),
            "streams": list(self.streams),
        }


def live_streams(graph: PwGraph, sink: PwNode) -> list[PwNode]:
    """Streams, die gerade in ``sink`` spielen könnten: ``running``, nicht stumm, Lautstärke > 0."""
    out: list[PwNode] = []
    for src, dst in graph.links:
        if dst != sink.id:
            continue
        n = graph.nodes.get(src)
        if n is None or n.state != "running" or n.muted is True:
            continue
        if n.volume is not None and n.volume <= 0.0:
            continue
        if n not in out:
            out.append(n)
    return out


def level_argv(monitor: str, path: Path) -> list[str]:
    return [
        "timeout",
        "-s",
        "INT",
        f"{LEVEL_SECONDS:g}",
        "parec",
        "-d",
        monitor,
        "--raw",
        "--format=s16le",
        "--channels=2",
        f"--rate={LEVEL_RATE}",
        "--latency-msec=50",
        str(path),
    ]


def peak_of(data: bytes) -> float | None:
    """Spitzenpegel (0..1) aus s16le-Daten; None ohne Daten."""
    if len(data) < 2:
        return None
    samples = array.array("h")
    samples.frombytes(data[: len(data) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    return max(abs(s) for s in samples) / 32768.0


def measure_peak(ctx: SystemContext, sink_name: str, node_id: int) -> float | None:
    """Pegel am Monitor von ``sink_name`` messen (nur lesend). None = nicht messbar."""
    base = ctx.paths.runtime_dir or ctx.paths.state_dir
    path = base / f"level-{node_id}-{os.getpid()}.raw"
    try:
        base.mkdir(parents=True, exist_ok=True)
        res = run_sync(
            ctx.runner.run(level_argv(sink_name + ".monitor", path), timeout=LEVEL_SECONDS + 3.0),
            ctx.loop,
            timeout=LEVEL_SECONDS + 8.0,
        )
        if res.returncode not in (0, 124):  # 124 = von timeout beendet (der Normalfall)
            return None
        return peak_of(path.read_bytes())
    except (PwairplayError, OSError):
        return None
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def own_sinks(graph: PwGraph, main_pid: int | None) -> list[PwNode]:
    """Eigene Ausgänge: Audio/Sink, ``airplay.<id>``, Client = Prozess mit ``main_pid`` (MainPID der Unit)."""
    if not main_pid:
        return []
    return [
        n
        for n in sorted(graph.nodes.values(), key=lambda n: n.id)
        if n.media_class == "Audio/Sink"
        and n.name.startswith(OWN_PREFIX)
        and graph.client_pid(n.client_id) == main_pid
    ]


def audible_outputs(
    ctx: SystemContext, graph: PwGraph, sinks: Iterable[PwNode], *, measure: bool = True
) -> list[BusyOutput]:
    """Belegte Ausgänge unter ``sinks`` (Regeln siehe Moduldoku). ``measure=False``: ohne Pegel (dann zählt
    jeder laufende, nicht stumme Stream – nur für Tests/Notfälle)."""
    out: list[BusyOutput] = []
    for sink in sinks:
        if sink.state != "running":
            continue
        streams = live_streams(graph, sink)
        if not streams:
            continue
        names = tuple(str(s.props.get("application.name") or s.name or s.id) for s in streams)
        tid = str(sink.props.get("airplay.target.id") or "") or (
            sink.name[len(OWN_PREFIX) :] if sink.name.startswith(OWN_PREFIX) else None
        )
        desc = str(sink.props.get("node.description") or sink.name)
        if not measure:
            out.append(BusyOutput(sink.id, sink.name, tid, desc, "audible", None, names))
            continue
        peak = measure_peak(ctx, sink.name, sink.id)
        if peak is None:
            out.append(BusyOutput(sink.id, sink.name, tid, desc, "unmeasured", None, names))
        elif peak >= LEVEL_THRESHOLD:
            out.append(BusyOutput(sink.id, sink.name, tid, desc, "audible", peak, names))
    return out
