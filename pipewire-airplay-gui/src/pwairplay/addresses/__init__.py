"""Gemeldete Adressen prüfen, auflösen und die nutzbare auswählen (ADR-0001 Abschnitt 7, Konzept 3).

Keine festen Netzbereiche: geprüft wird gegen die eigenen Schnittstellen und Routen dieses Rechners.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pwairplay.model import AddressInfo, AddressSource, AddressState, RaopService, RejectReason
from pwairplay.system import net as _net
from pwairplay.system.ops import Op, gather, spawn

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

#: linkinfo.info_kind, die ein eigenes, virtuelles Netz dieses Rechners bedeuten. ``macvlan``/``ipvlan`` nicht:
#: ein macvlan-Shim liegt meist im echten LAN (Docker-macvlan-Netz erreichbar machen, Review S1-5).
VIRTUAL_KINDS = frozenset({"bridge", "veth", "dummy", "vxlan", "vrf", "geneve"})
#: ``ip route get``-Typen, die keine Unicast-Zustellung sind.
NOT_UNICAST_ROUTES = frozenset({"broadcast", "multicast", "anycast"})
#: ``ip route get``-Typen, über die nichts ankommt.
DEAD_ROUTES = frozenset({"blackhole", "unreachable", "prohibit", "throw"})
#: Namensmuster, falls ``linkinfo`` fehlt (``ip -j addr`` ohne ``-d``).
VIRTUAL_NAME_RE = re.compile(
    r"^(docker\d*|br-[0-9a-f]+|virbr\d+|veth[0-9a-zA-Z]*|podman\d+|cni\d+|lxcbr\d+|lxdbr\d+)$"
)


@dataclass(frozen=True, slots=True)
class Interface:
    name: str
    kind: str | None
    virtual: bool
    up: bool
    addresses: tuple[IPAddress, ...]
    networks: tuple[IPNetwork, ...]


@dataclass(frozen=True, slots=True)
class NetInfo:
    interfaces: Mapping[str, Interface] = field(default_factory=dict)
    default_devs: frozenset[str] = frozenset()
    gateways: frozenset[str] = frozenset()
    #: Netze aus der Routing-Tabelle, deren Gerät virtuell ist (auch ``linkdown``).
    virtual_routes: tuple[tuple[IPNetwork, str], ...] = ()

    @property
    def own_addresses(self) -> frozenset[IPAddress]:
        return frozenset(a for i in self.interfaces.values() for a in i.addresses)


@dataclass(frozen=True, slots=True)
class RouteInfo:
    """Antwort von ``ip route get`` für eine Adresse."""

    type: str | None  # "local", "unicast" (None = unicast)
    dev: str | None
    gateway: str | None
    prefsrc: str | None = None


def _ip(value: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return None


def parse_interfaces(
    addr_json: Sequence[Mapping[str, Any]], default_devs: frozenset[str]
) -> dict[str, Interface]:
    out: dict[str, Interface] = {}
    for item in addr_json:
        name = str(item.get("ifname") or "")
        if not name:
            continue
        kind_raw = (
            (item.get("linkinfo") or {}).get("info_kind") if isinstance(item.get("linkinfo"), dict) else None
        )
        kind = str(kind_raw) if kind_raw else None
        virtual = name not in default_devs and (
            (kind in VIRTUAL_KINDS)
            or bool(VIRTUAL_NAME_RE.match(name))
            or (kind is None and "master" in item and name.startswith("veth"))
        )
        addrs: list[IPAddress] = []
        nets: list[IPNetwork] = []
        for a in item.get("addr_info") or ():
            if not isinstance(a, dict) or "local" not in a:
                continue
            ip = _ip(str(a["local"]))
            if ip is None:
                continue
            addrs.append(ip)
            with contextlib.suppress(ValueError):
                nets.append(
                    ipaddress.ip_network(f"{ip}/{int(a.get('prefixlen', ip.max_prefixlen))}", strict=False)
                )
        flags = item.get("flags") or ()
        out[name] = Interface(
            name=name,
            kind=kind,
            virtual=virtual,
            up="UP" in flags,
            addresses=tuple(addrs),
            networks=tuple(nets),
        )
    return out


def parse_netinfo(addr_json: Sequence[Mapping[str, Any]], route_json: Sequence[Mapping[str, Any]]) -> NetInfo:
    """``ip -j -d addr`` + ``ip -j route`` → NetInfo (rein)."""
    default_devs = frozenset(str(r["dev"]) for r in route_json if r.get("dst") == "default" and r.get("dev"))
    gateways = frozenset(
        str(r["gateway"]) for r in route_json if r.get("dst") == "default" and r.get("gateway")
    )
    ifaces = parse_interfaces(addr_json, default_devs)
    vroutes: list[tuple[IPNetwork, str]] = []
    for r in route_json:
        dev = str(r.get("dev") or "")
        dst = str(r.get("dst") or "")
        if not dev or dst == "default":
            continue
        iface = ifaces.get(dev)
        is_virtual = (
            iface.virtual if iface else (dev not in default_devs and bool(VIRTUAL_NAME_RE.match(dev)))
        )
        if not is_virtual:
            continue
        try:
            vroutes.append((ipaddress.ip_network(dst, strict=False), dev))
        except ValueError:
            continue
    return NetInfo(
        interfaces=ifaces, default_devs=default_devs, gateways=gateways, virtual_routes=tuple(vroutes)
    )


def parse_route_get(obj: Mapping[str, Any] | None) -> RouteInfo | None:
    if not obj:
        return None
    return RouteInfo(
        type=str(obj["type"]) if obj.get("type") else None,
        dev=str(obj["dev"]) if obj.get("dev") else None,
        gateway=str(obj["gateway"]) if obj.get("gateway") else None,
        prefsrc=str(obj["prefsrc"]) if obj.get("prefsrc") else None,
    )


def _is_broadcast(addr: IPAddress, net: NetInfo) -> bool:
    """Gerichteter Broadcast eines eigenen IPv4-Netzes (``x.y.z.255`` bei /24)."""
    if addr.version != 4:
        return False
    return any(
        n.version == 4 and n.prefixlen <= 30 and addr == n.broadcast_address
        for i in net.interfaces.values()
        for n in i.networks
    )


def check(ip: str, net: NetInfo, route: RouteInfo | None, *, ipv4_only: bool = True) -> RejectReason | None:
    """Adresse prüfen; erste zutreffende Regel gewinnt. None = brauchbar.

    1. fe80::/10 → link_local  2. IPv6 bei ipv4_only → ipv6_disabled  3. Loopback, eigene Adresse, Route
    ``local``/``dev lo`` → local  4. kein Unicast (unspezifiziert, Multicast, reserviert inkl. 255.255.255.255,
    Broadcast eines eigenen Netzes, Route ``broadcast``/``multicast``) → not_unicast  5. Route ``blackhole``/
    ``unreachable``/``prohibit`` → no_route  6. eigenes virtuelles Netz → own_bridge: ist eine Route bekannt,
    entscheidet **nur** ``route.dev``; Netzzugehörigkeit (auch ``linkdown``) nur ersatzweise ohne Route
    7. keine Route → no_route  8. privat und über das Gateway → via_gateway.
    """
    addr = _ip(ip)
    if addr is None:
        return RejectReason.NO_ROUTE
    if addr.version == 6 and addr.is_link_local:
        return RejectReason.LINK_LOCAL
    if addr.version == 6 and ipv4_only:
        return RejectReason.IPV6_DISABLED
    if addr.is_loopback or addr in net.own_addresses:
        return RejectReason.LOCAL
    if addr.is_unspecified or addr.is_multicast or addr.is_reserved or _is_broadcast(addr, net):
        return RejectReason.NOT_UNICAST
    if route is not None:
        if route.type == "local" or route.dev == "lo":
            return RejectReason.LOCAL
        if route.type in NOT_UNICAST_ROUTES:
            return RejectReason.NOT_UNICAST
        if route.type in DEAD_ROUTES:
            return RejectReason.NO_ROUTE
        route_iface = net.interfaces.get(route.dev or "")
        if route_iface is not None and route_iface.virtual:
            return RejectReason.OWN_BRIDGE
        if route_iface is None and route.dev and any(dev == route.dev for _n, dev in net.virtual_routes):
            return RejectReason.OWN_BRIDGE
        if addr.is_private and route.gateway:
            return RejectReason.VIA_GATEWAY
        return None
    for iface in net.interfaces.values():
        if iface.virtual and any(addr in n for n in iface.networks):
            return RejectReason.OWN_BRIDGE
    if any(addr in n for n, _dev in net.virtual_routes):
        return RejectReason.OWN_BRIDGE
    return RejectReason.NO_ROUTE


def _sort_key(ip: str) -> tuple[int, int, str]:
    a = _ip(ip)
    return (a.version, int(a), ip) if a is not None else (9, 0, ip)


def decide(
    svc: RaopService,
    net: NetInfo,
    routes: Mapping[str, RouteInfo | None],
    *,
    manual: str | None = None,
    ipv4_only: bool = True,
) -> AddressInfo:
    """Nutzbare Adresse wählen (rein).

    (1) ``manual`` (rules.address) → source config, Zustand manual (wird trotzdem geprüft, siehe
    ``manual_problems``). (2) gültige A-Records → records. (3) gültige gemeldete IPv4 → announced.
    Mehrere verschiedene gültige → ``candidates``. ``repaired``, wenn eine gemeldete IPv4 verworfen wurde.
    """
    reported = tuple(sorted({a.address for a in svc.announcements}, key=_sort_key))
    rejected: dict[str, RejectReason] = {}

    def valid(ip: str) -> bool:
        reason = check(ip, net, routes.get(ip), ipv4_only=ipv4_only)
        if reason is not None:
            rejected[ip] = reason
            return False
        return True

    ok_reported = [ip for ip in reported if valid(ip)]
    ok_records = [ip for ip in sorted(set(svc.host_records), key=_sort_key) if valid(ip)]
    ok_reported_v4 = [ip for ip in ok_reported if (a := _ip(ip)) is not None and a.version == 4]
    reported_v4_rejected = any(
        (a := _ip(ip)) is not None and a.version == 4 for ip in rejected if ip in reported
    )

    all_valid = list(dict.fromkeys(ok_records + ok_reported_v4))
    candidates = tuple(all_valid) if len(all_valid) > 1 else ()

    if manual:
        valid(manual)
        return AddressInfo(
            reported=reported,
            rejected=rejected,
            used=manual,
            source=AddressSource.CONFIG,
            state=AddressState.MANUAL,
            candidates=candidates,
        )
    if ok_records:
        used, source = ok_records[0], AddressSource.RECORDS
    elif ok_reported_v4:
        used, source = ok_reported_v4[0], AddressSource.ANNOUNCED
    else:
        return AddressInfo(reported, rejected, None, None, AddressState.UNUSABLE, ())
    state = AddressState.REPAIRED if reported_v4_rejected else AddressState.OK
    return AddressInfo(reported, rejected, used, source, state, candidates)


def manual_problems(info: AddressInfo, host_records: Sequence[str]) -> list[str]:
    """Codes für eine Handadresse: ``manual_address_invalid`` / ``manual_address_differs`` (0a.5)."""
    if info.source != AddressSource.CONFIG or info.used is None:
        return []
    out = []
    if info.used in info.rejected:
        out.append("manual_address_invalid")
    if host_records and info.used not in host_records:
        out.append("manual_address_differs")
    return out


def addresses_to_check(services: Sequence[RaopService], manual: Mapping[str, str]) -> list[str]:
    """Alle Adressen, für die ``ip route get`` gebraucht wird (ohne fe80 – die fallen ohnehin raus)."""
    seen: dict[str, None] = {}
    for svc in services:
        for ip in [a.address for a in svc.announcements] + list(svc.host_records):
            a = _ip(ip)
            if a is not None and not (a.version == 6 and a.is_link_local):
                seen.setdefault(ip)
    for ip in manual.values():
        if _ip(ip) is not None:
            seen.setdefault(ip)
    return sorted(seen, key=_sort_key)


# ---------------------------------------------------------------- mit System (über ctx)


def load_netinfo(ctx: SystemContext) -> Op[NetInfo]:
    def flow() -> Generator[Op[Any], Any, NetInfo]:
        addr, route = yield _net.read_addr_route(ctx)
        return parse_netinfo(addr, route)

    return spawn(flow(), ctx.loop)


def route_get(ctx: SystemContext, ip: str) -> Op[RouteInfo | None]:
    def flow() -> Generator[Op[Any], Any, RouteInfo | None]:
        raw = yield _net.route_get(ctx, ip)
        return parse_route_get(raw)

    return spawn(flow(), ctx.loop)


def route_all(ctx: SystemContext, ips: Sequence[str]) -> Op[dict[str, RouteInfo | None]]:
    """``ip route get`` für alle Adressen parallel (je Lauf einmal je Adresse)."""

    def flow() -> Generator[Op[Any], Any, dict[str, RouteInfo | None]]:
        uniq = list(dict.fromkeys(ips))
        results = yield gather(*(route_get(ctx, ip) for ip in uniq))
        return dict(zip(uniq, results, strict=True))

    return spawn(flow(), ctx.loop)
