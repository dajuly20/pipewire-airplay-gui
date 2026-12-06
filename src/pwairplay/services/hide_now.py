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
Prozess) gesetzt, bis ein ``apply`` den Suchdienst neu gestartet hat. Ein automatisches ``apply`` im Tray gibt es
noch nicht (Vorschlag im ADR-0005-Nachtrag S2-16); bis dahin ``airplayctl apply --yes`` bzw. der Knopf
„Jetzt anwenden“ im Fenster.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pwairplay.errors import PwairplayError
from pwairplay.services.busy import OWN_PREFIX
from pwairplay.state.graph import PwGraph, PwNode, parse_graph
from pwairplay.system import pipewire as _pw
from pwairplay.system.command import OwnNodeDestroyGrant
from pwairplay.system.files import atomic_write_bytes, remove_entry
from pwairplay.system.ops import run_sync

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
        if _perm(node.permissions) is False:
            res.not_removed.append(f"{node.name}: keine Rechte ({''.join(node.permissions or ())})")
            continue
        serial = _serial(node)
        before = {_serial(n): n.name for n in graph.nodes.values()}
        argv = ["pw-cli", "destroy", str(node.id)]
        try:
            run_sync(
                ctx.runner.run(
                    argv, timeout=DESTROY_TIMEOUT_S, grant=OwnNodeDestroyGrant(node.id, node.name)
                ),
                ctx.loop,
                timeout=DESTROY_TIMEOUT_S + 5,
            )
        except PwairplayError as exc:
            res.not_removed.append(f"{node.name}: {exc}")
            continue
        after = _read(ctx)
        if after is None:
            res.not_removed.append(f"{node.name}: nach pw-cli destroy nicht prüfbar")
            continue
        after_serials = {_serial(n) for n in after.nodes.values()}
        gone = [
            f"{name} (serial {s})" for s, name in before.items() if s != serial and s not in after_serials
        ]
        if gone:
            res.collateral += gone
        if serial in after_serials:
            res.not_removed.append(f"{node.name}: nach pw-cli destroy noch da")
        else:
            res.removed.append(node.name)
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


def mark_pending(ctx: SystemContext, main_pid: int | None, reason: str) -> None:
    p = pending_path(ctx)
    if p is not None:
        atomic_write_bytes(p, f"pid={main_pid or 0}\n{reason}\n".encode(), mode=0o600)


def clear_pending(ctx: SystemContext) -> None:
    p = pending_path(ctx)
    if p is not None:
        remove_entry(p)
