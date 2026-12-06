"""„Spielt hier gerade wirklich Ton?“ für eigene AirPlay-Ausgänge (S2-16, ADR-0005 Nachtrag S2-16).

Live 05.12.: Die Claude-App und Chrome halten ihren Stream dauerhaft offen (RUNNING), meist ohne Ton. Die alte
Prüfung (Node oder Stream ``running``) meldete deshalb immer „belegt“, und ``apply`` brach ab.

Ein Ausgang zählt nur als **belegt**, wenn alles zutrifft:

1. der Ausgang (Audio/Sink) ist ``running`` (sonst ist er ohnehin still, nichts wird geweckt),
2. mindestens ein Stream darauf ist ``running`` und nicht stumm (``mute``) und nicht auf 0 % – pausierte
   (corked) Streams sind in PipeWire nicht ``running``,
3. der **Spitzenpegel** am Monitor des Ausgangs erreicht mindestens :data:`LEVEL_THRESHOLD` (linear,
   1,0 = Vollaussteuerung; 0,001 ≈ −60 dBFS), ausgewertet über mindestens :data:`LEVEL_SECONDS` echte Daten.

Messung nur lesend: ``timeout -s INT 3 parec -d <sink>.monitor --raw …`` in eine Datei unter
``$XDG_RUNTIME_DIR/pipewire-airplay-gui/``, alle Ausgänge parallel (``services.levels``). Abbruch, sobald der
Pegel die Schwelle erreicht; sonst wird bis :data:`LEVEL_MAX_S` gewartet, weil eine Quelle erst nach bis zu ~3 s
Daten liefert (0.1.2: eine kurze Messung lieferte eine falsche Null → „still“ → Ausblenden hätte laufende Musik
unterbrochen). Gemessen wird nur an einem Ausgang, der schon läuft (Punkt 1); ein Monitor-Mitschnitt weckt
keinen anderen Ausgang (anders als Pegelanzeigen für *alle* Ausgänge, S2-7).
Ist die Messung nicht möglich (parec fehlt, Fehler, weniger als :data:`LEVEL_SECONDS` an Daten), gilt der
Ausgang als belegt (sicherer Fehler, ``reason = "unmeasured"``).
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pwairplay.services import levels
from pwairplay.services.levels import peak_of
from pwairplay.state.graph import PwGraph, PwNode

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

LEVEL_THRESHOLD = 0.001  # ≈ −60 dBFS; Live 05.12.: Chrome mit Musik 0,02–0,2, stille Streams liefern 0
LEVEL_SECONDS = 0.3  # so viel echte Daten braucht ein „still“
LEVEL_MAX_S = 3.0  # so lange wird höchstens auf Daten gewartet
LEVEL_RATE = 8000
LEVEL_CHANNELS = 2
#: Mindestmenge an Daten (s16le), damit „still“ zählt; weniger = nicht messbar = belegt.
LEVEL_NEED_BYTES = int(LEVEL_SECONDS * LEVEL_RATE) * LEVEL_CHANNELS * 2
__all__ = ["peak_of"]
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
        f"{LEVEL_MAX_S:g}",
        "parec",
        "-d",
        monitor,
        "--raw",
        "--format=s16le",
        f"--channels={LEVEL_CHANNELS}",
        f"--rate={LEVEL_RATE}",
        "--latency-msec=50",
        str(path),
    ]


def _level_path(ctx: SystemContext, node_id: int) -> Path:
    base = ctx.paths.runtime_dir or ctx.paths.state_dir
    return base / f"level-{node_id}-{os.getpid()}.raw"


def measure_peaks(ctx: SystemContext, sinks: Iterable[PwNode]) -> dict[int, float | None]:
    """Pegel an den Monitoren von ``sinks`` parallel messen (nur lesend). None = nicht messbar."""
    jobs = [
        levels.LevelJob(str(s.id), tuple(level_argv(s.name + ".monitor", _level_path(ctx, s.id))),
                        _level_path(ctx, s.id))
        for s in sinks
    ]  # fmt: skip
    if not jobs:
        return {}
    levels.cleanup_stale(jobs[0].path.parent)
    res = levels.measure(ctx, jobs, max_s=LEVEL_MAX_S, need_bytes=LEVEL_NEED_BYTES, stop_peak=LEVEL_THRESHOLD)
    out: dict[int, float | None] = {}
    for job in jobs:
        r = res.get(job.key)
        out[int(job.key)] = None if r is None or r.state in ("unmeasured", "no_samples") else (r.peak or 0.0)
    return out


def measure_peak(ctx: SystemContext, sink_name: str, node_id: int) -> float | None:
    """Pegel am Monitor eines einzelnen Ausgangs (siehe :func:`measure_peaks`)."""
    node = PwNode(node_id, "running", {"node.name": sink_name}, None, (), None)
    return measure_peaks(ctx, [node]).get(node_id)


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
    cands: list[tuple[PwNode, tuple[str, ...], str | None, str]] = []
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
        cands.append((sink, names, tid, desc))
    peaks = measure_peaks(ctx, [c[0] for c in cands]) if measure else {}
    for sink, names, tid, desc in cands:
        if not measure:
            out.append(BusyOutput(sink.id, sink.name, tid, desc, "audible", None, names))
            continue
        peak = peaks.get(sink.id)
        if peak is None:
            out.append(BusyOutput(sink.id, sink.name, tid, desc, "unmeasured", None, names))
        elif peak >= LEVEL_THRESHOLD:
            out.append(BusyOutput(sink.id, sink.name, tid, desc, "audible", peak, names))
    return out
