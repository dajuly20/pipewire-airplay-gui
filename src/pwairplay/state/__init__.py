"""PipeWire-Graph lesen, Ausgänge und Programme zuordnen, Statusbericht bauen (ADR-0001 Abschnitt 5, 7, 9).

Kern ist ``report_from_snapshot`` (rein); ``build_status`` sammelt nur die Momentaufnahme über ``ctx``.
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pwairplay import addresses
from pwairplay.addresses import NetInfo, RouteInfo
from pwairplay.config import Config, ConfigIssue
from pwairplay.discovery import browse
from pwairplay.discovery.identity import assign_ids
from pwairplay.errors import AvahiUnavailable, PipeWireUnavailable
from pwairplay.model import (
    SCHEMA_VERSION,
    AddressInfo,
    AddressSource,
    AddressState,
    DiscoverStatus,
    Found,
    Issue,
    KnownTarget,
    Label,
    Output,
    OutputOwner,
    OutputState,
    Program,
    RaopService,
    Reachability,
    StatusReport,
    Target,
    TargetId,
)
from pwairplay.state.graph import RAOP_SINK, PwGraph, PwNode, parse_graph
from pwairplay.state.messages import issue_message
from pwairplay.system import pipewire as _pw
from pwairplay.system.ops import Op, gather, settle, spawn
from pwairplay.system.proc import unit_from_cgroup

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

__all__ = [
    "Snapshot",
    "build_status",
    "output_state",
    "parse_graph",
    "report_from_snapshot",
    "to_json",
]

NODE_NAME_RE = re.compile(
    r"^raop_sink\.(?P<host>.+)\.(?P<ip>\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]*:[0-9a-fA-F:]*)\.(?P<port>\d+)$"
)
OWN_PREFIX = "airplay."

_PW_STATE = {
    "suspended": OutputState.READY,
    "creating": OutputState.READY,
    "idle": OutputState.IDLE,
    "running": OutputState.STREAMING,
    "error": OutputState.ERROR,
}


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Alles, was ``status`` vom System braucht, als reine Daten (Tests bauen sie aus Fixtures)."""

    now: datetime
    host: str
    services: tuple[RaopService, ...] = ()
    net: NetInfo = field(default_factory=NetInfo)
    routes: Mapping[str, RouteInfo | None] = field(default_factory=dict)
    graph: PwGraph | None = None
    pipewire_error: str | None = None
    avahi_error: str | None = None
    known: tuple[KnownTarget, ...] = ()
    units_by_pid: Mapping[int, str] = field(
        default_factory=dict
    )  # PID → systemd-Unit (aus /proc/<pid>/cgroup)
    config_path: str = ""
    config_issues: tuple[ConfigIssue, ...] = ()


def output_state(pw_state: str) -> OutputState:
    """pw-dump-Zustand → OutputState (suspended→ready, idle→idle, running→streaming, error→error)."""
    return _PW_STATE.get(pw_state, OutputState.READY)


def _is_raop_output(node: PwNode) -> bool:
    if node.media_class != "Audio/Sink":
        return False
    p = node.props
    return (
        node.name.startswith(OWN_PREFIX)
        or node.name.startswith("raop_sink.")
        or p.get("sess.media") == "raop"
        or p.get("airplay.managed") in (True, "true")
    )


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _mdns(host: str) -> str:
    """Rechnername für rules.address: ohne Groß/Klein, ohne Schlusspunkt, ``.local`` ergänzt."""
    h = host.rstrip(".").casefold()
    return h if h.endswith(".local") else f"{h}.local"


def _glob(pattern: str, name: str) -> bool:
    return fnmatch.fnmatchcase(_norm(name), _norm(pattern))


def _owner(graph: PwGraph, node: PwNode) -> OutputOwner:
    """Besitzer nur fürs Anzeigen. Achtung: vor Reparieren/``pw-cli destroy`` die PID gegen den eigenen
    Discover-Prozess bzw. den Haupt-PipeWire prüfen (Konzept 7: PID, Binärpfad, Elternprozess), nicht hierauf
    verlassen."""
    if node.name.startswith(OWN_PREFIX) or node.props.get("airplay.managed") in (True, "true"):
        return OutputOwner.OWN
    client = graph.clients.get(node.client_id or -1, {})
    if client.get("core.daemon") is True:
        return OutputOwner.LEGACY_MAIN
    if client.get("application.process.binary") == "pipewire" or client.get("application.name") == "pipewire":
        return OutputOwner.LEGACY_SERVICE
    return OutputOwner.UNKNOWN


def _node_address(graph: PwGraph, node: PwNode) -> str | None:
    """Adresse, mit der der Ausgang sendet: aus Modul-args bzw. aus dem Node-Namen."""
    for mod in graph.modules.values():
        if mod.name == RAOP_SINK and _module_node_name(mod.args) == node.name:
            ip = mod.args.get("raop.ip")
            return str(ip) if ip else None
    m = NODE_NAME_RE.match(node.name)
    return m.group("ip") if m else None


def _module_node_name(args: Mapping[str, Any]) -> str | None:
    host, ip, port = args.get("raop.hostname"), args.get("raop.ip"), args.get("raop.port")
    if host and ip and port:
        return f"raop_sink.{host}.{ip}.{port}"
    return None


def _map_output(
    graph: PwGraph,
    node: PwNode,
    by_service: Mapping[str, TargetId],
    by_host_port: Mapping[tuple[str, int], TargetId],
    known_ids: set[str],
) -> TargetId | None:
    """Zuordnung Node → Ziel (ADR-0001 Abschnitt 5): airplay.<id>, Modul-args, Node-Name zerlegen."""
    if node.name.startswith(OWN_PREFIX):
        tid = node.props.get("airplay.target.id") or node.name[len(OWN_PREFIX) :]
        return TargetId(str(tid)) if str(tid) in known_ids else None
    for mod in graph.modules.values():
        if mod.name != RAOP_SINK or _module_node_name(mod.args) != node.name:
            continue
        sname = mod.args.get("raop.name")
        if isinstance(sname, str):
            tid = by_service.get(unicodedata.normalize("NFC", sname))
            if tid is not None:
                return tid
    m = NODE_NAME_RE.match(node.name)
    if m:
        return by_host_port.get((m.group("host").rstrip(".").casefold(), int(m.group("port"))))
    return None


def _programs(graph: PwGraph, sink_id: int) -> list[Program]:
    sources = {out for out, inp in graph.links if inp == sink_id}
    progs: list[Program] = []
    for nid in sorted(sources):
        node = graph.nodes.get(nid)
        if node is None or not node.media_class.startswith("Stream/Output"):
            continue
        p = node.props
        client = graph.clients.get(node.client_id or -1, {})

        def get(key: str, p: Mapping[str, Any] = p, client: Mapping[str, Any] = client) -> Any:
            return p.get(key, client.get(key))

        pid = get("application.process.id")
        app_id = get("pipewire.access.portal.app_id") or get("application.id")
        progs.append(
            Program(
                node_id=nid,
                app_name=str(get("application.name") or node.name or "?"),
                app_id=str(app_id) if app_id else None,
                binary=str(get("application.process.binary")) if get("application.process.binary") else None,
                pid=int(pid) if isinstance(pid, int) else None,
                media_name=str(p["media.name"]) if p.get("media.name") else None,
                pw_state=node.state,
            )
        )
    return progs


def _label(
    hidden: bool,
    outputs: Sequence[Output],
    programs: Sequence[Program],
    info: AddressInfo,
    reach: Reachability,
) -> Label:
    states = {o.state for o in outputs}
    if hidden:
        return Label.HIDDEN
    if OutputState.ERROR in states:
        return Label.ERROR
    if OutputState.STREAMING in states:
        return Label.STREAMING
    if OutputState.IDLE in states and programs:
        return Label.PAUSED
    if info.state == AddressState.UNUSABLE or reach in (
        Reachability.UNREACHABLE,
        Reachability.NO_RTSP,
        Reachability.AUTH,
    ):
        return Label.UNREACHABLE
    if reach == Reachability.BUSY:
        return Label.BUSY
    if not outputs:
        return Label.MISSING
    return Label.READY


def _issue(code: str, target_id: TargetId | None = None, **params: object) -> Issue:
    p = {k: str(v) for k, v in params.items()}
    return Issue(code=code, message=issue_message(code, p), target_id=target_id, params=p)


def report_from_snapshot(snap: Snapshot, cfg: Config) -> StatusReport:
    """Statusbericht aus einer Momentaufnahme (rein, Kern der Tests)."""
    issues: list[Issue] = []
    for ci in snap.config_issues:
        issues.append(_issue(ci.code, None, **dict(ci.params)))
    if snap.pipewire_error is not None:
        issues.append(_issue("pipewire_unavailable", detail=snap.pipewire_error))
    if snap.avahi_error is not None:
        issues.append(_issue("avahi_unavailable", detail=snap.avahi_error))

    reserved = [t.id for t in cfg.targets]
    ident = assign_ids(snap.services, snap.known, reserved=reserved)
    for sname in ident.ambiguous:
        issues.append(_issue("identity_ambiguous", ident.ids.get(sname), service_name=sname))
    for sname, diff in ident.changed.items():
        issues.append(
            _issue(
                "identity_recognized",
                ident.ids.get(sname),
                service_name=sname,
                changes="; ".join(f"{f}: {a} → {b}" for f, a, b in diff),
            )
        )

    by_service = {s.service_name: ident.ids[s.service_name] for s in snap.services}
    by_host_port: dict[tuple[str, int], TargetId] = {}
    for s in snap.services:
        by_host_port.setdefault((s.hostname.casefold(), s.port), ident.ids[s.service_name])
    for t in cfg.targets:
        for h in (t.host, t.ip):
            if h:
                by_host_port.setdefault((h.rstrip(".").casefold(), t.port), TargetId(t.id))
    known_ids = {str(v) for v in by_service.values()} | {t.id for t in cfg.targets}

    graph = snap.graph or PwGraph()
    outputs_by_target: dict[str, list[Output]] = {}
    programs_by_target: dict[str, list[Program]] = {}
    output_addr: dict[int, str | None] = {}
    legacy_units: dict[str, None] = {}
    for node in sorted(graph.nodes.values(), key=lambda n: n.id):
        if not _is_raop_output(node):
            continue
        owner = _owner(graph, node)
        pid = graph.client_pid(node.client_id)
        if owner == OutputOwner.LEGACY_SERVICE:
            unit = snap.units_by_pid.get(pid or -1) or str(
                graph.clients.get(node.client_id or -1, {}).get("config.name") or f"pid {pid}"
            )
            legacy_units.setdefault(unit)
        out = Output(
            node_id=node.id,
            node_name=node.name,
            description=str(node.props.get("node.description") or node.name),
            state=output_state(node.state),
            pw_state=node.state,
            owner=owner,
            client_pid=pid,
            volume=node.volume,
            muted=node.muted,
            volume_raw=node.volume_raw,
            is_default=bool(graph.default_sink) and graph.default_sink == node.name,
        )
        tid = _map_output(graph, node, by_service, by_host_port, known_ids)
        if tid is None:
            issues.append(_issue("unmapped_output", None, node_name=node.name))
            continue
        outputs_by_target.setdefault(tid, []).append(out)
        programs_by_target.setdefault(tid, []).extend(_programs(graph, node.id))
        output_addr[node.id] = _node_address(graph, node)

    targets: list[Target] = []
    ipv4_only = cfg.discovery.ipv4_only
    hide_ids = set(cfg.rules.hide_ids)
    for svc in snap.services:
        tid = ident.ids[svc.service_name]
        manual = next((ip for h, ip in cfg.rules.address.items() if _mdns(h) == _mdns(svc.hostname)), None)
        info = addresses.decide(svc, snap.net, snap.routes, manual=manual, ipv4_only=ipv4_only)
        name = svc.display_name
        renamed = False
        for pattern, new in cfg.rules.rename.items():
            if _glob(pattern, svc.display_name):
                name, renamed = new, True
                break
        hidden = tid in hide_ids or any(_glob(p, svc.display_name) for p in cfg.rules.hide)
        targets.append(
            _target(
                tid,
                name,
                svc.service_name,
                svc.hostname,
                svc.port,
                Found.FOUND,
                hidden,
                renamed,
                info,
                outputs_by_target,
                programs_by_target,
            )
        )
        _address_issues(issues, tid, svc, info, outputs_by_target.get(tid, []), output_addr, snap, ipv4_only)

    for mt in cfg.targets:
        tid = TargetId(mt.id)
        if mt.ip:
            reason = addresses.check(mt.ip, snap.net, snap.routes.get(mt.ip), ipv4_only=ipv4_only)
            info = AddressInfo(
                (), {mt.ip: reason} if reason else {}, mt.ip, AddressSource.TARGET, AddressState.MANUAL
            )
        else:
            info = AddressInfo((), {}, None, None, AddressState.UNUSABLE)
        targets.append(
            _target(
                tid,
                mt.name,
                None,
                mt.host,
                mt.port,
                Found.MANUAL,
                tid in hide_ids,
                False,
                info,
                outputs_by_target,
                programs_by_target,
            )
        )

    for tgt in targets:
        if len(tgt.outputs) > 1:
            issues.append(_issue("duplicate_output", tgt.id, count=len(tgt.outputs)))

    if graph.has_main_discover:
        issues.insert(0, _issue("legacy_main_discover"))
    for unit in legacy_units:
        issues.append(_issue("legacy_service", None, unit=unit))

    targets.sort(key=lambda t: (_norm(t.name), t.id))
    discover = DiscoverStatus(
        backend="none",
        running=False,
        pid=None,
        config_path=snap.config_path,
        config_current=False,
        restart_expected_until=None,
        legacy_main_discover=graph.has_main_discover,
        legacy_services=tuple(legacy_units),
    )
    return StatusReport(
        schema_version=SCHEMA_VERSION,
        generated_at=snap.now,
        host=snap.host,
        pipewire_version=graph.version,
        discover=discover,
        targets=tuple(targets),
        issues=tuple(issues),
    )


def _target(
    tid: TargetId,
    name: str,
    service_name: str | None,
    hostname: str | None,
    port: int,
    found: Found,
    hidden: bool,
    renamed: bool,
    info: AddressInfo,
    outputs_by_target: Mapping[str, list[Output]],
    programs_by_target: Mapping[str, list[Program]],
) -> Target:
    outs = tuple(outputs_by_target.get(tid, ()))
    progs = tuple(programs_by_target.get(tid, ()))
    reach = Reachability.UNKNOWN  # RTSP-OPTIONS-Prüfung folgt (ADR-0001 Abschnitt 7, nicht Teil von S1-4)
    return Target(
        id=tid,
        name=name,
        service_name=service_name,
        hostname=hostname,
        port=port,
        found=found,
        hidden=hidden,
        renamed=renamed,
        address=info,
        reachable=reach,
        outputs=outs,
        programs=progs,
        label=_label(hidden, outs, progs, info, reach),
    )


def _address_issues(
    issues: list[Issue],
    tid: TargetId,
    svc: RaopService,
    info: AddressInfo,
    outs: Sequence[Output],
    output_addr: Mapping[int, str | None],
    snap: Snapshot,
    ipv4_only: bool,
) -> None:
    if info.state == AddressState.UNUSABLE:
        issues.append(_issue("address_unusable", tid))
    if info.candidates:
        issues.append(_issue("address_candidates", tid, candidates=", ".join(info.candidates)))
    for code in addresses.manual_problems(info, svc.host_records):
        issues.append(
            _issue(
                code,
                tid,
                address=info.used or "",
                reason=str(info.rejected.get(info.used or "", "")),
                records=", ".join(svc.host_records),
            )
        )
    for out in outs:
        ip = output_addr.get(out.node_id)
        if not ip:
            continue
        reason = info.rejected.get(ip) or addresses.check(
            ip, snap.net, snap.routes.get(ip), ipv4_only=ipv4_only
        )
        if reason is not None:
            issues.append(
                _issue("output_bad_address", tid, node_name=out.node_name, address=ip, reason=str(reason))
            )


# ---------------------------------------------------------------- JSON


def _dt(v: datetime | None) -> str | None:
    return v.isoformat(timespec="seconds") if v is not None else None


def to_json(report: StatusReport) -> dict[str, Any]:
    """Format ``airplayctl status --json``, schema_version 1 (ADR-0001 Abschnitt 9)."""
    d = report.discover
    return {
        "schema_version": report.schema_version,
        "generated_at": _dt(report.generated_at),
        "host": report.host,
        "pipewire_version": report.pipewire_version,
        "discover": {
            "backend": d.backend,
            "running": d.running,
            "pid": d.pid,
            "config_path": d.config_path,
            "config_current": d.config_current,
            "restart_expected_until": _dt(d.restart_expected_until),
            "legacy_main_discover": d.legacy_main_discover,
            "legacy_services": list(d.legacy_services),
        },
        "targets": [_target_json(t) for t in report.targets],
        "issues": [
            {"code": i.code, "message": i.message, "target_id": i.target_id, "params": dict(i.params)}
            for i in report.issues
        ],
    }


def _target_json(t: Target) -> dict[str, Any]:
    a = t.address
    return {
        "id": t.id,
        "name": t.name,
        "service_name": t.service_name,
        "hostname": t.hostname,
        "port": t.port,
        "found": t.found.value,
        "hidden": t.hidden,
        "renamed": t.renamed,
        "address": {
            "reported": list(a.reported),
            "rejected": {ip: r.value for ip, r in a.rejected.items()},
            "used": a.used,
            "source": a.source.value if a.source else None,
            "state": a.state.value,
            "candidates": list(a.candidates),
        },
        "reachable": t.reachable.value,
        "outputs": [
            {
                "node_id": o.node_id,
                "node_name": o.node_name,
                "description": o.description,
                "state": o.state.value,
                "pw_state": o.pw_state,
                "owner": o.owner.value,
                "client_pid": o.client_pid,
                "volume": o.volume,
                "volume_raw": list(o.volume_raw),
                "muted": o.muted,
                "is_default": o.is_default,
                # S3-11: connected | not_connected | unknown (services.linkstate.annotate)
                "link": o.link,
                "link_reason": o.link_reason,
                # S3-2/S3-14: services.traffic.annotate (ADR-0007); null = nicht ermittelt
                "traffic": o.traffic.to_json() if o.traffic is not None else None,
            }
            for o in t.outputs
        ],
        "programs": [
            {
                "node_id": p.node_id,
                "app_name": p.app_name,
                "app_id": p.app_id,
                "binary": p.binary,
                "pid": p.pid,
                "media_name": p.media_name,
                "pw_state": p.pw_state,
                "mpris": p.mpris,
            }
            for p in t.programs
        ],
        "label": t.label.value,
        # S2-17b: Ausgänge der alten Einrichtung (raop-discover im Haupt-PipeWire / alter Zusatzdienst)
        "legacy_outputs": [
            {
                "node_id": o.node_id,
                "node_name": o.node_name,
                "owner": o.owner.value,
                "is_default": o.is_default,
            }
            for o in t.outputs
            if o.owner in (OutputOwner.LEGACY_MAIN, OutputOwner.LEGACY_SERVICE)
        ],
    }


# ---------------------------------------------------------------- mit System


def read_graph(ctx: SystemContext) -> Op[PwGraph]:
    def flow() -> Generator[Op[Any], Any, PwGraph]:
        objects = yield _pw.dump(ctx)
        return parse_graph(objects)

    return spawn(flow(), ctx.loop)


def collect_snapshot(
    ctx: SystemContext,
    cfg: Config,
    *,
    known: Sequence[KnownTarget] = (),
    config_issues: Sequence[ConfigIssue] = (),
    timeout: float = 6.0,
) -> Op[Snapshot]:
    """Momentaufnahme lesen: pw-dump, ip, Avahi (D-Bus) und ``ip route get`` je Adresse. Nur lesend."""

    def flow() -> Generator[Op[Any], Any, Snapshot]:
        graph_op, net_op, svc_op = yield gather(
            settle(read_graph(ctx)), settle(addresses.load_netinfo(ctx)), settle(browse(ctx, timeout=timeout))
        )
        graph: PwGraph | None = None
        pw_err: str | None = None
        exc = graph_op.exception()
        if exc is None:
            graph = graph_op.result()
        elif isinstance(exc, PipeWireUnavailable):
            pw_err = str(exc)
        else:
            raise exc
        services: list[RaopService] = []
        av_err: str | None = None
        exc = svc_op.exception()
        if exc is None:
            services = svc_op.result()
        elif isinstance(exc, AvahiUnavailable):
            av_err = str(exc)
        else:
            raise exc
        net: NetInfo = net_op.result()
        ips = addresses.addresses_to_check(services, cfg.rules.address)
        ips += [t.ip for t in cfg.targets if t.ip]
        graph_ips = []
        if graph is not None:
            for node in graph.nodes.values():
                if _is_raop_output(node):
                    ip = _node_address(graph, node)
                    if ip:
                        graph_ips.append(ip)
        routes = yield addresses.route_all(ctx, list(dict.fromkeys(ips + graph_ips)))
        units: dict[int, str] = {}
        if graph is not None:
            for props in graph.clients.values():
                pid = props.get("application.process.id")
                if props.get("application.process.binary") == "pipewire" and isinstance(pid, int):
                    unit = unit_from_cgroup(ctx.proc.cgroup(pid))
                    if unit:
                        units[pid] = unit
        return Snapshot(
            now=ctx.clock(),
            host=ctx.hostname,
            services=tuple(services),
            net=net,
            routes=routes,
            graph=graph,
            pipewire_error=pw_err,
            avahi_error=av_err,
            known=tuple(known),
            units_by_pid=units,
            config_path=str(ctx.paths.discover_conf),
            config_issues=tuple(config_issues),
        )

    return spawn(flow(), ctx.loop)


def build_status(
    ctx: SystemContext,
    cfg: Config,
    *,
    known: Sequence[KnownTarget] = (),
    config_issues: Sequence[ConfigIssue] = (),
    timeout: float = 6.0,
) -> Op[StatusReport]:
    """Momentaufnahme lesen und daraus den Bericht bauen. ``probe`` (RTSP) folgt in einem späteren Auftrag."""

    def flow() -> Generator[Op[Any], Any, StatusReport]:
        snap = yield collect_snapshot(ctx, cfg, known=known, config_issues=config_issues, timeout=timeout)
        return report_from_snapshot(snap, cfg)

    return spawn(flow(), ctx.loop)
