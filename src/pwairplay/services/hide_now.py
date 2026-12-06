"""Ausgeblendete Ziele **sofort** entfernen, ohne den Suchdienst neu zu starten (S2-16, ADR-0005 Nachtrag S2-16).

Ein Neustart des eigenen Suchdienstes trennt **alle** AirPlay-Ausgänge kurz. Beim Ausblenden ist das unnötig: Es
reicht, genau die Ausgänge ``airplay.<id>`` der neu ausgeblendeten Ziele zu zerstören (``pw-cli destroy
<node-id>``). Die neue Config wird trotzdem geschrieben; sie wirkt beim nächsten Start des Suchdienstes
(nachgeholtes ``apply``, Marker ``apply-pending``).

Grant eng (eigener Typ ``OwnNodeDestroyGrant``, genau eine Node-ID), unmittelbar vorher neu gelesen:

- ``node.name == "airplay.<id>"`` für eine ausgeblendete ID, ``media.class == "Audio/Sink"``,
- Client-PID == MainPID von ``pipewire-airplay-gui-discover.service`` (unser eigener Prozess, nie der
  Haupt-Daemon),
- Rechte ``w`` und ``x`` (live 05.12.: eigene Nodes ``rwxm``),

danach erneut gelesen: nur was wirklich weg ist, gilt als entfernt.

Grenze: Das raop-sink-Modul im eigenen Prozess bleibt als Leiche bis zum nächsten Neustart (harmlos, nur eigener
Prozess). Meldet sich das Gerät per mDNS neu (Standby/zurück), legt raop-discover den Ausgang mit den **alten**
Regeln wieder an. Deshalb bleibt ``apply-pending`` gesetzt, bis ein ``apply`` den Suchdienst in einem ruhigen
Moment neu gestartet hat (Tray: automatisch, sobald nichts Hörbares über AirPlay läuft; sonst ``airplayctl
apply --yes``).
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


def _read(ctx: SystemContext) -> PwGraph | None:
    try:
        objects: list[dict[str, Any]] = run_sync(
            _pw.dump(ctx, timeout=PW_DUMP_TIMEOUT_S), ctx.loop, timeout=PW_DUMP_TIMEOUT_S + 5
        )
    except PwairplayError:
        return None
    return parse_graph(objects)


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
        if after is None or node.id in after.nodes:
            res.not_removed.append(f"{node.name}: nach pw-cli destroy noch da")
        else:
            res.removed.append(node.name)
    return res


def pending_path(ctx: SystemContext) -> Path | None:
    return ctx.paths.runtime_dir / PENDING_NAME if ctx.paths.runtime_dir else None


def apply_pending(ctx: SystemContext) -> bool:
    """Wartet ein Neustart des Suchdienstes (nach Ausblenden ohne Neustart)? Für Tray/Status."""
    p = pending_path(ctx)
    return bool(p and p.exists())


def mark_pending(ctx: SystemContext, reason: str) -> None:
    p = pending_path(ctx)
    if p is not None:
        atomic_write_bytes(p, (reason + "\n").encode(), mode=0o600)


def clear_pending(ctx: SystemContext) -> None:
    p = pending_path(ctx)
    if p is not None:
        remove_entry(p)
