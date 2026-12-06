"""Ausgeblendete Ziele **sofort** entfernen, ohne den Suchdienst neu zu starten (S2-16, ADR-0005 Nachtrag S2-16).

Ein Neustart des eigenen Suchdienstes trennt **alle** AirPlay-Ausgänge kurz. Beim Ausblenden ist das unnötig: Es
reicht, genau die Ausgänge ``airplay.<id>`` der neu ausgeblendeten Ziele zu zerstören (``pw-cli destroy
<node-id>``). Die neue Config wird trotzdem geschrieben; sie wirkt beim nächsten Start des Suchdienstes
(nachgeholtes ``apply``, Marker ``apply-pending``).

Grant eng (eigener Typ ``OwnNodeDestroyGrant``, genau eine Node-ID), unmittelbar vorher neu gelesen:

- ``node.name == "airplay.<id>"`` für eine ausgeblendete ID, ``media.class == "Audio/Sink"``,
- Client-PID == MainPID von ``pipewire-airplay-gui-discover.service`` (unser eigener Prozess, nie der
  Haupt-Daemon),
- Rechte: ``pw-dump`` zeigt die Rechte **des lesenden Clients** (pw-dump), nicht die von ``pw-cli``; ``w`` + ``x``
  ist deshalb nur eine Plausibilitätsprüfung (live 05.12.: eigene Nodes ``rwxm``).

**ID-Wiederverwendung:** ``pw-cli`` (PipeWire 1.0.5) zerstört nur per Objekt-ID, nicht per ``object.serial``.
Zwischen Lesen und ``destroy`` könnte die ID theoretisch frei und neu vergeben werden (Fenster wenige ms).
Nachkontrolle: die Serial des Ausgangs muss danach fehlen, und kein anderer vorher vorhandener Node darf
verschwunden sein (Links an den zerstörten Node verschwinden erwartungsgemäß mit). Sonst laute Warnung
(``RemoveResult.collateral``) – Restrisiko steht im ADR-0006-Nachtrag.

Grenze: Das raop-sink-Modul im eigenen Prozess bleibt als Leiche bis zum nächsten Neustart (harmlos, nur eigener
Prozess). Meldet sich das Gerät per mDNS neu (Standby/zurück), legt raop-discover den Ausgang mit den **alten**
Regeln wieder an. Deshalb bleibt ``apply-pending`` (mit der MainPID des Suchdienstes; gilt nur für genau diesen
Prozess) gesetzt, bis ein ``apply`` den Suchdienst neu gestartet hat: manuell (``airplayctl apply --yes``, Knopf
„Jetzt anwenden“ im Fenster) oder automatisch über ``ensure --refresh`` (S3-1, ``apply(auto=True)``), dann aber nur,
solange nichts über AirPlay läuft (sonst bleibt der Neustart weiter aufgeschoben, ADR-0005 Nachtrag S3-1).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pwairplay.errors import PwairplayError
from pwairplay.model import OutputOwner, Target
from pwairplay.services.busy import OWN_PREFIX
from pwairplay.services.uninstall import local_output
from pwairplay.state.graph import PwGraph, PwNode, parse_graph
from pwairplay.system import pipewire as _pw
from pwairplay.system.command import Grant, LegacyNodeDestroyGrant, OwnNodeDestroyGrant
from pwairplay.system.files import atomic_write_bytes, remove_entry
from pwairplay.system.ops import Op, run_sync

if TYPE_CHECKING:
    from pathlib import Path

    from pwairplay.system.context import SystemContext

DESTROY_TIMEOUT_S = 5.0
PW_DUMP_TIMEOUT_S = 10.0
PENDING_NAME = "apply-pending"


@dataclass
class RemoveResult:
    removed: list[str] = field(default_factory=list)  # node.name
    not_removed: list[str] = field(default_factory=list)  # "node.name: Grund"
    absent: list[str] = field(default_factory=list)  # Ziel-IDs ohne eigenen Ausgang (schon weg)
    #: Nachkontrolle: andere Nodes, die mit verschwunden sind (ID-Wiederverwendung?) – laut melden
    collateral: list[str] = field(default_factory=list)
    #: S2-17b: Standard-Umstellungen je altem Ausgang (nur nachweislich erfolgte)
    default_moved: list[DefaultMove] = field(default_factory=list)


def _read(ctx: SystemContext) -> PwGraph | None:
    try:
        objects: list[dict[str, Any]] = run_sync(
            _pw.dump(ctx, timeout=PW_DUMP_TIMEOUT_S), ctx.loop, timeout=PW_DUMP_TIMEOUT_S + 5
        )
    except PwairplayError:
        return None
    return parse_graph(objects)


def _serial(node: PwNode) -> str:
    v = node.props.get("object.serial")
    return str(v) if v is not None else f"id:{node.id}"


def own_node(graph: PwGraph, target_id: str, main_pid: int | None) -> PwNode | None:
    """Der eigene Ausgang ``airplay.<target_id>`` des Suchdienstes (geprüft), sonst None."""
    if not main_pid:
        return None
    for n in graph.nodes.values():
        if (
            n.name == OWN_PREFIX + target_id
            and n.media_class == "Audio/Sink"
            and graph.client_pid(n.client_id) == main_pid
        ):
            return n
    return None


def _perm(perms: tuple[str, ...] | None) -> bool | None:
    return None if perms is None else ("w" in perms and "x" in perms)


def _destroy_checked(
    ctx: SystemContext, graph: PwGraph, node: PwNode, grant: Grant, res: RemoveResult
) -> None:
    """``pw-cli destroy`` mit Grant, danach Nachkontrolle per ``object.serial`` (siehe Moduldoku)."""
    if _perm(node.permissions) is False:
        res.not_removed.append(f"{node.name}: keine Rechte ({''.join(node.permissions or ())})")
        return
    serial = _serial(node)
    before = {_serial(n): n.name for n in graph.nodes.values()}
    try:
        run_sync(
            ctx.runner.run(["pw-cli", "destroy", str(node.id)], timeout=DESTROY_TIMEOUT_S, grant=grant),
            ctx.loop,
            timeout=DESTROY_TIMEOUT_S + 5,
        )
    except PwairplayError as exc:
        res.not_removed.append(f"{node.name}: {exc}")
        return
    after = _read(ctx)
    if after is None:
        res.not_removed.append(f"{node.name}: nach pw-cli destroy nicht prüfbar")
        return
    after_serials = {_serial(n) for n in after.nodes.values()}
    res.collateral += [
        f"{name} (serial {s})" for s, name in before.items() if s != serial and s not in after_serials
    ]
    if serial in after_serials:
        res.not_removed.append(f"{node.name}: nach pw-cli destroy noch da")
    else:
        res.removed.append(node.name)


def remove_own_outputs(ctx: SystemContext, target_ids: Iterable[str], main_pid: int | None) -> RemoveResult:
    """Eigene Ausgänge der ``target_ids`` zerstören (siehe Moduldoku). Nie etwas anderes."""
    res = RemoveResult()
    for tid in sorted(set(target_ids)):
        graph = _read(ctx)
        if graph is None:
            res.not_removed.append(f"{OWN_PREFIX}{tid}: pw-dump nicht lesbar")
            continue
        node = own_node(graph, tid, main_pid)
        if node is None:
            res.absent.append(tid)
            continue
        _destroy_checked(ctx, graph, node, OwnNodeDestroyGrant(node.id, node.name), res)
    return res


# ---------------------------------------------------------------- alte Einrichtung (S2-17b)


@dataclass(frozen=True, slots=True)
class LegacyOutput:
    """Ausgang der alten Einrichtung (raop-discover im Haupt-PipeWire), der zu einem ausgeblendeten Ziel gehört."""

    node_name: str
    target_id: str


@dataclass(frozen=True, slots=True)
class DefaultMove:
    """Standardausgang wird bzw. wurde vom alten Ausgang ``old`` auf den lokalen Ausgang ``new`` umgestellt."""

    old: str
    new: str  # node.name
    new_label: str  # node.description, z. B. „Laptop“/„Built-in Audio Analog Stereo“

    def to_json(self) -> dict[str, str]:
        return {"from": self.old, "to": self.new, "to_name": self.new_label}


def hidden_legacy_outputs(targets: Sequence[Target]) -> list[LegacyOutput]:
    """Ausgänge der alten Einrichtung im Haupt-PipeWire (Besitzer ``legacy-main``), die zu **ausgeblendeten**
    Zielen gehören. Zuordnung macht der Statusbericht (Modul-args ``raop.name`` → Dienstname, sonst Rechner + Port
    aus dem Node-Namen, wie ``legacy_served``)."""
    return [
        LegacyOutput(o.node_name, str(t.id))
        for t in targets
        if t.hidden
        for o in t.outputs
        if o.owner == OutputOwner.LEGACY_MAIN and o.node_name.startswith("raop_sink.")
    ]


def plan_default_moves(graph: PwGraph, outputs: Iterable[LegacyOutput]) -> list[DefaultMove]:
    """Geplante Umstellungen (für Probelauf, Text, JSON): ist einer der alten Ausgänge Standard → lokaler Ausgang
    (Julian 06.12.: immer der Laptop, nicht „derselbe Lautsprecher über Music Assistant“)."""
    names = {lo.node_name for lo in outputs}
    if graph.default_sink not in names:
        return []
    local = local_output(graph)
    if local is None:
        return []
    node = graph.nodes.get(local[0])
    label = str(node.props.get("node.description") or local[1]) if node is not None else local[1]
    return [DefaultMove(str(graph.default_sink), local[1], label)]


def legacy_node(graph: PwGraph, node_name: str) -> PwNode | None:
    """Der Ausgang ``node_name`` der alten Einrichtung, frisch geprüft: ``raop_sink.*``, Audio/Sink, Client =
    Haupt-Daemon (``core.daemon``). Sonst None."""
    if not node_name.startswith("raop_sink.") or graph.main_pid is None:
        return None
    for n in graph.nodes.values():
        if (
            n.name == node_name
            and n.media_class == "Audio/Sink"
            and graph.client_pid(n.client_id) == graph.main_pid
        ):
            return n
    return None


DEFAULT_WAIT_S = 2.0
DEFAULT_POLL_S = 0.2


def _sleep(ctx: SystemContext, seconds: float) -> None:
    op: Op[None] = Op()
    ctx.loop.call_later(seconds, lambda: op.set_result(None))
    run_sync(op, ctx.loop, timeout=seconds + 5)


def _move_default(ctx: SystemContext, graph: PwGraph, legacy: LegacyOutput, res: RemoveResult) -> bool:
    """War der alte Ausgang Standard: vorher auf den **lokalen** Ausgang umstellen und warten, bis
    ``default.audio.sink`` es wirklich zeigt (Name und Serial des lokalen Ausgangs unverändert). Rückgabe: darf
    zerstört werden?"""
    if graph.default_sink != legacy.node_name:
        return True
    moves = plan_default_moves(graph, [legacy])
    if not moves:
        res.not_removed.append(f"{legacy.node_name}: Standardausgang, aber kein lokaler Ausgang da")
        return False
    move = moves[0]
    local = next((n for n in graph.nodes.values() if n.name == move.new), None)
    if local is None:
        return False
    serial = _serial(local)
    try:
        r = run_sync(
            ctx.runner.run(["wpctl", "set-default", str(local.id)], timeout=5.0), ctx.loop, timeout=10
        )
    except PwairplayError as exc:
        res.not_removed.append(f"{legacy.node_name}: Standard nicht umgestellt ({exc})")
        return False
    if not r.ok:
        res.not_removed.append(f"{legacy.node_name}: Standard nicht umgestellt ({r.stderr.strip()[:100]})")
        return False
    waited = 0.0
    while True:
        now = _read(ctx)
        if now is not None and now.default_sink == move.new:
            cur = next((n for n in now.nodes.values() if n.name == move.new), None)
            if cur is not None and _serial(cur) == serial:
                res.default_moved.append(move)
                return True
        if waited >= DEFAULT_WAIT_S:
            res.not_removed.append(
                f"{legacy.node_name}: Standard nach wpctl set-default nicht auf {move.new} – nicht entfernt"
            )
            return False
        _sleep(ctx, DEFAULT_POLL_S)
        waited += DEFAULT_POLL_S


def remove_legacy_outputs(ctx: SystemContext, outputs: Iterable[LegacyOutput]) -> RemoveResult:
    """Ausgänge der alten Einrichtung zu ausgeblendeten Zielen zerstören (``LegacyNodeDestroyGrant``), vorher
    ggf. den Standardausgang auf den lokalen Ausgang umstellen (und das abwarten). Nur ``raop_sink.*`` des
    Haupt-Daemons, frisch gelesen, Serial-Nachkontrolle. Die Modul-Leiche (raop-discover im Haupt-PipeWire) kann
    sie bis zum Rechnerstart neu anlegen; dann entfernt das nächste ``apply --yes`` (auch „Neu einlesen“) sie
    wieder."""
    res = RemoveResult()
    for lo in sorted(set(outputs), key=lambda x: x.node_name):
        graph = _read(ctx)
        if graph is None:
            res.not_removed.append(f"{lo.node_name}: pw-dump nicht lesbar")
            continue
        node = legacy_node(graph, lo.node_name)
        if node is None:
            res.absent.append(lo.node_name)
            continue
        if not _move_default(ctx, graph, lo, res):
            continue  # Standard nicht nachweislich umgestellt: nicht entfernen (WirePlumber spränge irgendwohin)
        fresh = _read(ctx) or graph
        node = legacy_node(fresh, lo.node_name)
        if node is None:
            res.absent.append(lo.node_name)
            continue
        _destroy_checked(ctx, fresh, node, LegacyNodeDestroyGrant(node.id, node.name), res)
    return res


def pending_path(ctx: SystemContext) -> Path | None:
    return ctx.paths.runtime_dir / PENDING_NAME if ctx.paths.runtime_dir else None


def apply_pending(ctx: SystemContext, main_pid: int | None = None) -> bool:
    """Wartet ein Neustart des Suchdienstes (nach Ausblenden ohne Neustart)? Für Tray/Status.

    Der Marker trägt die MainPID des Suchdienstes beim Ausblenden. Mit ``main_pid`` (aktuelle MainPID, 0 = läuft
    nicht) gilt er nur bei gleicher PID: ist der Dienst inzwischen anders neu gestartet worden, hat er die neuen
    Regeln schon geladen. Ohne ``main_pid``: nur „Marker vorhanden“."""
    p = pending_path(ctx)
    if p is None:
        return False
    try:
        first = p.read_text(encoding="utf-8").splitlines()[:1]
    except OSError:
        return False
    if main_pid is None:
        return True
    return bool(first) and first[0] == f"pid={main_pid}" and main_pid > 0


def pending_reason(ctx: SystemContext) -> str | None:
    """Grund im Marker (zweite Zeile, z. B. ``hide kueche`` oder ``auto airplay_in_use …``); None = kein Marker."""
    p = pending_path(ctx)
    if p is None:
        return None
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return lines[1] if len(lines) > 1 else ""


def mark_pending(ctx: SystemContext, main_pid: int | None, reason: str) -> None:
    p = pending_path(ctx)
    if p is not None:
        atomic_write_bytes(p, f"pid={main_pid or 0}\n{reason}\n".encode(), mode=0o600)


def clear_pending(ctx: SystemContext) -> None:
    p = pending_path(ctx)
    if p is not None:
        remove_entry(p)
