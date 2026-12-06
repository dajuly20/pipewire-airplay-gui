"""Ton bricht nie weg: Routing über einen Neustart des eigenen Suchdienstes retten (S3-1, ADR-0005 Nachtrag S3-1).

Live-Bug 06.12.: Ein automatisches ``ensure --refresh`` startete den Suchdienst neu, alle eigenen Ausgänge
verschwanden kurz, Chromes Stream fiel auf Bluetooth zurück und kam nie wieder; der Standardausgang auch nicht.

Drei Bausteine, alle ohne gi, nur über ``ctx.runner`` (``guard_argv``):

1. :func:`in_use` – „ist AirPlay gerade belegt?“ für **automatische** Neustarts (``apply(auto=True)``), strenger
   als ``services.busy`` (das nur hörbaren Ton zählt): belegt, sobald **irgendein** Stream (auch pausiert,
   corked, stumm, 0 %) mit einem eigenen Ausgang verbunden ist (Link oder gemerktes Ziel in den Metadaten
   ``default``) **oder** der Standardausgang ein eigener Ausgang ist. „Eigener Ausgang“ = Audio/Sink des
   Suchdienst-Prozesses (Client-PID == MainPID), also ``airplay.<id>`` **und** Ausgänge der Auffang-/
   Rechner-Regel (``raop_sink.…``) – auch die verschwinden beim Neustart. pw-dump nicht lesbar → belegt.
2. :func:`snapshot` / :func:`restore` – vor **jedem** Neustart (manuell, ``--force``, Rückfall) Standardausgang und
   Streams auf eigenen Ausgängen merken (``node.name`` des Ausgangs, ``object.serial`` des Streams); danach, sobald
   ein Ausgang mit **gleichem** ``node.name`` wieder da ist: ``wpctl set-default <frische ID>`` bzw.
   ``pactl move-sink-input <serial> <node.name>`` und nachkontrollieren. Fehlt der Ausgang nach dem Warten, wird
   das gemeldet (``reason = "sink_missing"``), nichts geraten (kein „ähnlicher“ Ausgang). Ausgänge der
   Auffangregel heißen nach dem Neustart anders (``airplay.<id>``) und werden deshalb nur gemeldet.
3. :func:`suspend_own_outputs` / :func:`reconnect_output` – raop-sink (PipeWire 1.0.5) schickt beim Beenden des
   Prozesses **kein** RTSP ``TEARDOWN`` (Receiver behält eine hängende Sitzung), wohl aber beim Suspendieren
   (Format NULL). Vor jedem Neustart wird deshalb jeder eigene ``airplay.*``-Ausgang, der nicht ``suspended`` ist,
   mit ``pactl suspend-sink <name> 1`` suspendiert (eng: :class:`~pwairplay.system.command.OwnSinkSuspendGrant`,
   nur ``1``, nur dieser eigene Name, unmittelbar vorher geprüft) und höchstens :data:`SUSPEND_WAIT_S` gewartet.
   Fehler sind nur Warnungen, der Neustart läuft trotzdem.

**ADR-0004 (gemerkte Ziele):** ``pactl move-sink-input`` lässt WirePlumber (``restore-stream``) das neue Ziel des
Programms merken. Hier ist das gewollt und ändert nichts: der Stream lag vor dem Neustart genau dort, und die
Rücknahme stellt nur den Zustand von vorher wieder her (nie einen neuen Wunsch des Programms). Der
Standardausgang wird über ``wpctl set-default`` gesetzt, wie es das Panel tut (ADR-0005 Abschnitt 4).

Nie (ADR-0005): pipewire, pipewire-pulse oder wireplumber anfassen, WirePlumber-Dateien schreiben.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.services.busy import OWN_PREFIX
from pwairplay.state.graph import PwGraph, PwNode, parse_graph
from pwairplay.system import pipewire as _pw
from pwairplay.system.command import CommandResult, OwnSinkSuspendGrant
from pwairplay.system.ops import Op, run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

STREAM_CLASS = "Stream/Output/Audio"
CMD_TIMEOUT_S = 5.0
PW_DUMP_TIMEOUT_S = 10.0
POLL_S = 0.25
#: So lange wird nach dem Zurückholen höchstens auf die Bestätigung im Graphen gewartet.
VERIFY_S = 2.0
#: Gesamtwartezeit nach ``suspend-sink``, damit das TEARDOWN rausgeht (Auftrag: ≤ 1 s).
SUSPEND_WAIT_S = 0.5
#: Gesamtfrist für den ganzen Suspend-Block vor dem Neustart (Befehle + Warten) und Frist je pactl-Aufruf.
SUSPEND_TOTAL_S = 2.0
SUSPEND_CMD_TIMEOUT_S = 1.0


# ---------------------------------------------------------------- Lesen (rein)


def read_graph(ctx: SystemContext) -> PwGraph | None:
    try:
        objects: list[dict[str, Any]] = run_sync(
            _pw.dump(ctx, timeout=PW_DUMP_TIMEOUT_S), ctx.loop, timeout=PW_DUMP_TIMEOUT_S + 5
        )
    except PwairplayError:
        return None
    return parse_graph(objects)


def own_sink_nodes(graph: PwGraph, main_pid: int | None) -> list[PwNode]:
    """Alle Ausgänge (Audio/Sink) des Suchdienst-Prozesses: ``airplay.<id>`` und ``raop_sink.…`` der Auffang- bzw.
    Rechner-Regel. Ohne MainPID: keine."""
    if not main_pid:
        return []
    return [
        n
        for n in sorted(graph.nodes.values(), key=lambda n: n.id)
        if n.media_class == "Audio/Sink" and graph.client_pid(n.client_id) == main_pid
    ]


def _serial(node: PwNode) -> int | None:
    v = node.props.get("object.serial")
    if isinstance(v, bool):
        return None
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _app(node: PwNode) -> str:
    return str(node.props.get("application.name") or node.props.get("node.name") or f"#{node.id}")


def _label(node: PwNode) -> str:
    return str(node.props.get("node.description") or node.name)


def _target_matches(value: str, sink: PwNode, key: str = "target.object") -> bool:
    """Gemerktes Ziel zeigt auf ``sink``? ``target.object``: ``object.serial`` oder ``node.name``; ``target.node``:
    nur ``node.name`` (dort steht sonst eine Objekt-ID). Nie die nackte Objekt-ID: IDs werden neu vergeben, ein
    veraltetes Ziel träfe sonst einen fremden Ausgang (Review S3-1, B1/K-b)."""
    v = value.strip().strip('"')
    if not v:
        return False
    if v == sink.name:
        return True
    serial = _serial(sink)
    return key == "target.object" and serial is not None and v == str(serial)


def linked_streams(graph: PwGraph) -> set[int]:
    """IDs aller Streams mit Link zu **irgendeinem** Audio/Sink (eigen oder fremd)."""
    out: set[int] = set()
    for src, dst in graph.links:
        n = graph.nodes.get(dst)
        if n is not None and n.media_class == "Audio/Sink":
            out.add(src)
    return out


def stream_sinks(graph: PwGraph, stream: PwNode) -> list[PwNode]:
    """Ausgänge, mit denen ``stream`` gerade verbunden ist (Links Stream → Audio/Sink)."""
    out: list[PwNode] = []
    for src, dst in graph.links:
        if src != stream.id:
            continue
        n = graph.nodes.get(dst)
        if n is not None and n.media_class == "Audio/Sink" and n not in out:
            out.append(n)
    return out


def streams_on(
    graph: PwGraph, sinks: Sequence[PwNode], *, exclusive: bool = True
) -> list[tuple[PwNode, PwNode]]:
    """(Stream, Ausgang) für alle Streams auf ``sinks`` – egal ob laufend, pausiert (corked), stumm oder 0 %.

    Der **Link** entscheidet: Stream → Ausgang. Ein gemerktes Ziel in den Metadaten ``default`` (Serial oder Name
    eines der Ausgänge) zählt nur für Streams, die mit **keinem** Audio/Sink verbunden sind (pausierter Stream ohne
    Link). Ein Stream, der auf einem fremden Ausgang (z. B. Bluetooth) spielt, zählt nie – auch nicht über
    veraltete Metadaten (Review S3-1, B1). ``exclusive`` (Schnappschuss/Zurückholen): ein Stream, der zusätzlich an
    einem fremden Ausgang hängt, zählt nicht (sonst würde er beim Zurückholen von dort weggezogen). Für
    :func:`in_use` (``exclusive=False``) reicht jeder Link auf einen eigenen Ausgang (Review K-a)."""
    by_id = {s.id: s for s in sinks}
    out: list[tuple[PwNode, PwNode]] = []
    seen: set[int] = linked_streams(graph) - {src for src, dst in graph.links if dst in by_id}
    for src, dst in graph.links:
        sink = by_id.get(dst)
        stream = graph.nodes.get(src)
        if sink is None or stream is None or stream.media_class != STREAM_CLASS or stream.id in seen:
            continue
        if exclusive and any(n.id not in by_id for n in stream_sinks(graph, stream)):
            continue  # hängt (auch) an einem fremden Ausgang: nicht unserer
        seen.add(stream.id)
        out.append((stream, sink))
    for sid, targets in sorted(graph.stream_targets.items()):
        stream = graph.nodes.get(sid)
        if stream is None or stream.media_class != STREAM_CLASS or sid in seen:
            continue
        for key, value in targets.items():
            hit = next((s for s in sinks if _target_matches(value, s, key)), None)
            if hit is not None:
                seen.add(sid)
                out.append((stream, hit))
                break
    return out


@dataclass(frozen=True, slots=True)
class InUse:
    """Warum AirPlay als belegt gilt (für den Hinweis im Tray)."""

    kind: str  # "stream" | "default" | "unreadable"
    sink_name: str
    sink_label: str
    app: str | None = None
    stream_state: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "node_name": self.sink_name,
            "name": self.sink_label,
            "app": self.app,
            "stream_state": self.stream_state,
        }


def in_use(graph: PwGraph | None, main_pid: int | None) -> list[InUse]:
    """Belegungen der eigenen Ausgänge für automatische Neustarts (Regeln siehe Moduldoku). Leer = frei."""
    if graph is None:
        return [InUse("unreadable", "", _("PipeWire-Graph nicht lesbar"))]
    if main_pid and not any(graph.client_pid(cid) == main_pid for cid in graph.clients):
        # Dienst aktiv, aber kein Client mit dieser MainPID im Graphen: eigene Ausgänge nicht bestimmbar.
        return [
            InUse(
                "unreadable", "", _("Suchdienst (PID {pid}) nicht im PipeWire-Graphen").format(pid=main_pid)
            )
        ]
    sinks = own_sink_nodes(graph, main_pid)
    out = [
        InUse("stream", sink.name, _label(sink), _app(stream), stream.state)
        for stream, sink in streams_on(graph, sinks, exclusive=False)
    ]
    default = next((s for s in sinks if s.name and s.name == graph.default_sink), None)
    if default is not None:
        out.append(InUse("default", default.name, _label(default)))
    return out


# ---------------------------------------------------------------- Schnappschuss


@dataclass(frozen=True, slots=True)
class StreamRoute:
    stream_id: int
    serial: int | None
    app: str
    sink_name: str

    def to_json(self) -> dict[str, object]:
        return {
            "stream_id": self.stream_id,
            "serial": self.serial,
            "app": self.app,
            "node_name": self.sink_name,
        }


@dataclass(frozen=True, slots=True)
class RoutingSnapshot:
    """Standardausgang (nur wenn er ein eigener Ausgang ist) und Streams auf eigenen Ausgängen."""

    default_sink: str | None = None
    streams: tuple[StreamRoute, ...] = ()

    @property
    def empty(self) -> bool:
        return self.default_sink is None and not self.streams

    def sink_names(self) -> set[str]:
        names = {r.sink_name for r in self.streams}
        if self.default_sink:
            names.add(self.default_sink)
        return names

    def to_json(self) -> dict[str, object]:
        return {"default_sink": self.default_sink, "streams": [r.to_json() for r in self.streams]}


def snapshot(graph: PwGraph | None, main_pid: int | None) -> RoutingSnapshot:
    """Schnappschuss vor dem Neustart (rein)."""
    if graph is None:
        return RoutingSnapshot()
    sinks = own_sink_nodes(graph, main_pid)
    names = {s.name for s in sinks if s.name}
    default = graph.default_sink if graph.default_sink in names else None
    routes = tuple(
        StreamRoute(stream.id, _serial(stream), _app(stream), sink.name)
        for stream, sink in streams_on(graph, sinks)
        if sink.name
    )
    return RoutingSnapshot(default, routes)


def remap(
    snap: RoutingSnapshot, rename: Callable[[str], str | None]
) -> tuple[RoutingSnapshot, list[RouteOutcome]]:
    """Ausgangsnamen nach dem Neustart umschreiben (S3-1, Review S5): ``rename`` liefert den Namen, unter dem der
    Ausgang nach den neuen Regeln wieder entsteht (z. B. ``raop_sink.<rechner>.…`` → ``airplay.<id>``), oder None,
    wenn er nicht wieder entstehen kann. Solche Einträge werden sofort als ``sink_not_expected`` gemeldet – auf sie
    wird nicht gewartet."""
    failed: list[RouteOutcome] = []
    default = snap.default_sink
    if default is not None:
        new = rename(default)
        if new is None:
            failed.append(RouteOutcome("default", default, reason="sink_not_expected"))
        default = new
    routes: list[StreamRoute] = []
    for r in snap.streams:
        new = rename(r.sink_name)
        if new is None:
            failed.append(RouteOutcome("stream", r.sink_name, r.app, r.serial, reason="sink_not_expected"))
        else:
            routes.append(replace(r, sink_name=new))
    return RoutingSnapshot(default, tuple(routes)), failed


# ---------------------------------------------------------------- Zurückholen


@dataclass(frozen=True, slots=True)
class RouteOutcome:
    """Ergebnis je gemerktem Eintrag.

    ``kind``: ``default`` | ``stream``; ``action`` (bei Erfolg): ``restored`` (zurückgeholt) | ``unchanged`` (lag
    schon richtig, z. B. hat WirePlumber selbst zurückgeholt); ``reason`` (bei Fehler): ``sink_missing`` (Ausgang
    nach dem Warten nicht da) | ``no_serial`` | ``command_failed`` | ``not_confirmed`` (Befehl ok, im Graphen nicht
    bestätigt) | ``unreadable``. ``sink_state``: Zustand des Ausgangs danach (für S3-6, Hänger-Erkennung)."""

    kind: str
    sink_name: str
    app: str | None = None
    serial: int | None = None
    action: str | None = None
    reason: str | None = None
    detail: str = ""
    sink_state: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "node_name": self.sink_name,
            "app": self.app,
            "serial": self.serial,
            "action": self.action,
            "reason": self.reason,
            "detail": self.detail,
            "sink_state": self.sink_state,
        }


@dataclass
class RestoreResult:
    restored: list[RouteOutcome] = field(default_factory=list)
    failed: list[RouteOutcome] = field(default_factory=list)
    #: Streams, die es nach dem Neustart nicht mehr gibt (Programm beendet) – kein Fehler
    gone: list[StreamRoute] = field(default_factory=list)


def _sleep(ctx: SystemContext, seconds: float) -> None:
    op: Op[None] = Op()
    ctx.loop.call_later(seconds, lambda: op.set_result(None))
    run_sync(op, ctx.loop, timeout=seconds + 5)


def _run(
    ctx: SystemContext, argv: Sequence[str], *, timeout: float = CMD_TIMEOUT_S, slack: float = 5.0, **kw: Any
) -> CommandResult:
    return run_sync(ctx.runner.run(list(argv), timeout=timeout, **kw), ctx.loop, timeout=timeout + slack)


def _sink(graph: PwGraph, name: str) -> PwNode | None:
    return next((n for n in graph.nodes.values() if n.name == name and n.media_class == "Audio/Sink"), None)


def _stream_by_serial(graph: PwGraph, serial: int | None) -> PwNode | None:
    if serial is None:
        return None
    return next(
        (n for n in graph.nodes.values() if n.media_class == STREAM_CLASS and _serial(n) == serial), None
    )


def _wait_for_sinks(
    ctx: SystemContext, names: set[str], wait_s: float, reader: Callable[[SystemContext], PwGraph | None]
) -> PwGraph | None:
    start = ctx.loop.now()
    while True:
        graph = reader(ctx)
        present = {n.name for n in graph.nodes.values()} if graph is not None else set()
        if (graph is not None and names <= present) or ctx.loop.now() - start >= wait_s:
            return graph
        _sleep(ctx, POLL_S)


def _cmd(ctx: SystemContext, argv: Sequence[str]) -> str | None:
    """Befehl ausführen; Fehlertext oder None."""
    try:
        res = _run(ctx, argv)
    except (PwairplayError, ValueError) as exc:
        return str(exc)[:200]
    return None if res.ok else (res.stderr.strip()[:200] or f"Exit {res.returncode}")


def restore(
    ctx: SystemContext,
    snap: RoutingSnapshot,
    *,
    wait_s: float,
    reader: Callable[[SystemContext], PwGraph | None] = read_graph,
) -> RestoreResult:
    """Nach dem Neustart: Standardausgang und Streams zurückholen (siehe Moduldoku), dann nachkontrollieren.

    Wartet höchstens ``wait_s`` auf die gemerkten Ausgänge und :data:`VERIFY_S` auf die Bestätigung."""
    res = RestoreResult()
    if snap.empty:
        return res
    graph = _wait_for_sinks(ctx, snap.sink_names(), wait_s, reader)
    if graph is None:
        if snap.default_sink:
            res.failed.append(RouteOutcome("default", snap.default_sink, reason="unreadable"))
        res.failed += [
            RouteOutcome("stream", r.sink_name, r.app, r.serial, reason="unreadable") for r in snap.streams
        ]
        return res

    # (Eintrag, erwartet) für die Nachkontrolle; Eintrag ohne Aktion = lag schon richtig
    pending: list[RouteOutcome] = []
    if snap.default_sink:
        name = snap.default_sink
        sink = _sink(graph, name)
        if sink is None:
            res.failed.append(RouteOutcome("default", name, reason="sink_missing"))
        elif graph.default_sink == name:
            pending.append(RouteOutcome("default", name, action="unchanged"))
        else:
            err = _cmd(ctx, set_default_argv(sink.id))
            if err is not None:
                res.failed.append(RouteOutcome("default", name, reason="command_failed", detail=err))
            else:
                pending.append(RouteOutcome("default", name, action="restored"))
    for r in snap.streams:
        stream = _stream_by_serial(graph, r.serial)
        if r.serial is None:
            res.failed.append(RouteOutcome("stream", r.sink_name, r.app, None, reason="no_serial"))
            continue
        if stream is None:
            # Nicht raten (Review N1): Chrome spielt alle Tabs aus einem Prozess; ein Stream mit gleichem Programm
            # und gleicher PID kann ein ganz anderer sein (Meet-Anruf auf Bluetooth). Verschwunden = routing_gone.
            res.gone.append(r)
            continue
        serial = r.serial
        if _sink(graph, r.sink_name) is None:
            res.failed.append(RouteOutcome("stream", r.sink_name, r.app, r.serial, reason="sink_missing"))
            continue
        if any(s.name == r.sink_name for s in stream_sinks(graph, stream)):
            pending.append(RouteOutcome("stream", r.sink_name, r.app, r.serial, action="unchanged"))
            continue
        err = _cmd(ctx, move_stream_argv(serial, r.sink_name))
        if err is not None:
            res.failed.append(
                RouteOutcome("stream", r.sink_name, r.app, r.serial, reason="command_failed", detail=err)
            )
        else:
            pending.append(RouteOutcome("stream", r.sink_name, r.app, r.serial, action="restored"))
    if not pending:
        return res

    # Nachkontrolle: neu lesen, bis alles bestätigt ist (höchstens VERIFY_S).
    start = ctx.loop.now()
    while True:
        now = reader(ctx)
        ok = [o for o in pending if now is not None and _confirmed(now, o)]
        if len(ok) == len(pending) or ctx.loop.now() - start >= VERIFY_S:
            break
        _sleep(ctx, POLL_S)
    for o in pending:
        state = _sink_state(now, o.sink_name) if now is not None else None
        if o in ok:
            res.restored.append(_with(o, sink_state=state))
        else:
            res.failed.append(_with(o, action=None, reason="not_confirmed", sink_state=state))
    return res


def _with(o: RouteOutcome, **kw: Any) -> RouteOutcome:
    return replace(o, **kw)


def _sink_state(graph: PwGraph, name: str) -> str | None:
    sink = _sink(graph, name)
    return sink.state if sink is not None else None


def _confirmed(graph: PwGraph, o: RouteOutcome) -> bool:
    """Bestätigt: Standard zeigt auf den Ausgang bzw. Stream ist mit ihm verbunden; ein Stream **ohne** Link
    (pausiert) gilt auch als bestätigt, wenn sein gemerktes Ziel Serial oder Name des neuen Ausgangs ist."""
    sink = _sink(graph, o.sink_name)
    if o.kind == "default":
        return graph.default_sink == o.sink_name and sink is not None
    stream = _stream_by_serial(graph, o.serial)
    if stream is None or sink is None:
        return False
    linked = stream_sinks(graph, stream)
    if linked:
        return any(s.name == o.sink_name for s in linked)
    return any(_target_matches(v, sink, k) for k, v in graph.stream_targets.get(stream.id, {}).items())


def restored_sink_states(graph: PwGraph, outcomes: Iterable[RouteOutcome]) -> list[dict[str, object]]:
    """Für S3-6 (Hänger nach Neustart): je zurückgeholtem Stream der aktuelle Zustand von Stream und Ausgang
    (``running``/``idle``/``suspended``/None = fehlt). Rein; der Aufrufer liest den Graphen frisch."""
    out: list[dict[str, object]] = []
    for o in outcomes:
        if o.kind != "stream":
            continue
        stream = _stream_by_serial(graph, o.serial)
        out.append(
            {
                "serial": o.serial,
                "app": o.app,
                "node_name": o.sink_name,
                "sink_state": _sink_state(graph, o.sink_name),
                "stream_state": stream.state if stream is not None else None,
            }
        )
    return out


# ---------------------------------------------------------------- TEARDOWN vor dem Neustart / Neu verbinden


def set_default_argv(node_id: int) -> list[str]:
    """Wie ``control.audio.set_default_argv`` (services darf control nicht importieren, test_imports)."""
    return ["wpctl", "set-default", str(int(node_id))]


def move_stream_argv(stream_serial: int, sink_name: str) -> list[str]:
    """Wie ``control.audio.move_stream_argv``: pactl erwartet die ``object.serial`` des Streams (Index in
    pipewire-pulse). Den Ausgang löst pipewire-pulse über den **Namen** (``node.name``) frisch auf – deshalb wird
    hier der Name übergeben, nicht die nach dem Neustart neu vergebene ID."""
    if not sink_name or sink_name.startswith("-"):
        raise ValueError(f"ungültiger Ausgangsname: {sink_name!r}")
    return ["pactl", "move-sink-input", str(int(stream_serial)), sink_name]


def suspend_argv(sink_name: str) -> list[str]:
    return ["pactl", "suspend-sink", sink_name, "1"]


def _own_airplay_sink(graph: PwGraph, name: str, main_pid: int | None) -> PwNode | None:
    sink = _sink(graph, name)
    if (
        sink is None
        or not name.startswith(OWN_PREFIX)
        or not main_pid
        or graph.client_pid(sink.client_id) != main_pid
    ):
        return None
    return sink


def _suspend(ctx: SystemContext, sink_name: str, timeout: float = SUSPEND_CMD_TIMEOUT_S) -> str | None:
    try:
        # Ohne Zuschlag: die Gesamtfrist des Suspend-Blocks (≤ 2 s) muss halten (Review K-h).
        res = _run(
            ctx, suspend_argv(sink_name), timeout=timeout, slack=0.0, grant=OwnSinkSuspendGrant(sink_name)
        )
    except PwairplayError as exc:
        return str(exc)[:200]
    return None if res.ok else (res.stderr.strip()[:200] or f"Exit {res.returncode}")


def suspend_own_outputs(
    ctx: SystemContext, main_pid: int | None, *, graph: PwGraph | None = None, wait_s: float = SUSPEND_WAIT_S
) -> tuple[list[str], list[str]]:
    """Vor einem Neustart: jeden eigenen ``airplay.*``-Ausgang, der nicht ``suspended`` ist, suspendieren, damit
    raop-sink ein RTSP ``TEARDOWN`` schickt; danach höchstens ``wait_s`` warten. Rückgabe: (suspendiert,
    Warnungen). Fehler verhindern den Neustart nicht."""
    g = graph if graph is not None else read_graph(ctx)
    if g is None:
        return [], [_("Ausgänge vor dem Neustart nicht suspendiert: PipeWire-Graph nicht lesbar")]
    done: list[str] = []
    warnings: list[str] = []
    start = ctx.loop.now()
    for sink in own_sink_nodes(g, main_pid):
        if not sink.name.startswith(OWN_PREFIX) or sink.state == "suspended":
            continue
        left = SUSPEND_TOTAL_S - (ctx.loop.now() - start)
        if left <= 0.05:
            warnings.append(
                _("{node} vor dem Neustart nicht suspendiert: Frist ({s:g} s) abgelaufen").format(
                    node=sink.name, s=SUSPEND_TOTAL_S
                )
            )
            continue
        err = _suspend(ctx, sink.name, min(SUSPEND_CMD_TIMEOUT_S, left))
        if err is None:
            done.append(sink.name)
        else:
            warnings.append(
                _("{node} vor dem Neustart nicht suspendiert (kein TEARDOWN): {detail}").format(
                    node=sink.name, detail=err
                )
            )
    left = SUSPEND_TOTAL_S - (ctx.loop.now() - start)
    if done and wait_s > 0 and left > 0:
        _sleep(ctx, min(wait_s, left, 1.0))
    return done, warnings


def reconnect_output(ctx: SystemContext, sink_name: str, main_pid: int | None = None) -> str | None:
    """„Neu verbinden“: eigenen Ausgang ``sink_name`` suspendieren (RTSP ``TEARDOWN``); beim nächsten Abspielen baut
    raop-sink eine neue Sitzung auf (ANNOUNCE/SETUP/RECORD). Nur eigene ``airplay.*``-Ausgänge des Suchdienstes
    (frisch geprüft). ``main_pid`` fehlt → MainPID der Unit lesen. Rückgabe: Fehlertext oder None."""
    if main_pid is None:
        from pwairplay.services.apply import unit_info

        info = unit_info(ctx)
        main_pid = info.main_pid if info.active else None
    graph = read_graph(ctx)
    if graph is None:
        return _("PipeWire-Graph nicht lesbar")
    if _own_airplay_sink(graph, sink_name, main_pid) is None:
        return _("{node} ist kein eigener AirPlay-Ausgang des Suchdienstes").format(node=sink_name)
    return _suspend(ctx, sink_name)
