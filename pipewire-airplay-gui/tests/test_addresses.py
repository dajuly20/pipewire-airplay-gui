"""Adressprüfung und -auswahl mit den echten ip-Ausgaben (Konzept 3, ADR-0001 Abschnitt 7)."""

from __future__ import annotations

import json

import pytest

from pwairplay import addresses
from pwairplay.addresses import NetInfo, RouteInfo, check, decide, parse_netinfo, parse_route_get
from pwairplay.discovery import group
from pwairplay.model import AddressSource, AddressState, RaopAnnouncement, RaopService, RejectReason
from pwairplay.system.ops import run_sync
from support import avahi_fixture
from support.fixture_ctx import FIXTURES, fixture_ctx
from support.fixture_ctx import parse_route_get as parse_route_txt


@pytest.fixture(scope="module")
def netinfo() -> NetInfo:
    return parse_netinfo(
        json.loads((FIXTURES / "ip-addr.json").read_text()),
        json.loads((FIXTURES / "ip-route.json").read_text()),
    )


@pytest.fixture(scope="module")
def routes() -> dict[str, RouteInfo | None]:
    raw = parse_route_txt((FIXTURES / "ip-route-get.txt").read_text())
    return {ip: parse_route_get(obj) for ip, obj in raw.items()}


@pytest.fixture(scope="module")
def svcs() -> dict[str, RaopService]:
    anns, records = avahi_fixture.load(FIXTURES)
    return {s.display_name: s for s in group(anns, records)}


def test_netinfo_from_fixture(netinfo: NetInfo) -> None:
    assert netinfo.default_devs == {"enx5c857e3ef31e"}
    assert netinfo.gateways == {"192.168.188.1"}
    ifs = netinfo.interfaces
    assert ifs["docker0"].virtual and ifs["br-152ed4733874"].virtual and ifs["veth79a6cbe"].virtual
    assert not ifs["enx5c857e3ef31e"].virtual and not ifs["wlp147s0"].virtual and not ifs["lo"].virtual
    nets = {str(n) for n, _ in netinfo.virtual_routes}
    assert {"172.17.0.0/16", "172.24.0.0/16"} <= nets
    assert "192.168.188.0/24" not in nets


def test_netinfo_uses_linkinfo_kind() -> None:
    addr = [
        {
            "ifname": "lan0",
            "flags": ["UP"],
            "linkinfo": {"info_kind": "bridge"},
            "addr_info": [{"family": "inet", "local": "10.1.0.1", "prefixlen": 24}],
        },
        {
            "ifname": "br0",
            "flags": ["UP"],
            "linkinfo": {"info_kind": "bridge"},
            "addr_info": [{"family": "inet", "local": "192.168.1.10", "prefixlen": 24}],
        },
        {
            "ifname": "wg0",
            "flags": ["UP"],
            "linkinfo": {"info_kind": "wireguard"},
            "addr_info": [{"family": "inet", "local": "10.8.0.2", "prefixlen": 24}],
        },
    ]
    route = [{"dst": "default", "gateway": "192.168.1.1", "dev": "br0"}]
    ni = parse_netinfo(addr, route)
    assert ni.interfaces["lan0"].virtual  # Bridge ohne Default-Route = eigenes Netz (Name egal)
    assert not ni.interfaces["br0"].virtual  # LAN-Bridge mit Default-Route bleibt LAN
    assert not ni.interfaces["wg0"].virtual


@pytest.mark.parametrize(
    ("ip", "reason"),
    [
        ("fe80::2483:29ca:123c:88e4", RejectReason.LINK_LOCAL),
        ("172.17.0.1", RejectReason.LOCAL),  # eigene docker0-Adresse, route get: local … dev lo
        ("192.168.188.3", RejectReason.LOCAL),  # eigene LAN-Adresse
        ("172.30.32.1", RejectReason.VIA_GATEWAY),  # alte MA-Adresse, privat über Gateway
        ("192.168.188.197", None),
        ("192.168.188.77", None),
        ("192.168.188.70", None),
    ],
)
def test_check_with_fixture_routes(
    netinfo: NetInfo, routes: dict[str, RouteInfo | None], ip: str, reason: RejectReason | None
) -> None:
    assert check(ip, netinfo, routes.get(ip)) == reason


def test_check_own_bridge_also_linkdown(netinfo: NetInfo) -> None:
    # 172.24.0.0/16 (br-152ed4733874, linkdown) und Route über eine Bridge
    assert check("172.24.0.5", netinfo, RouteInfo(None, "br-152ed4733874", None)) == RejectReason.OWN_BRIDGE
    assert check("172.19.0.7", netinfo, None) == RejectReason.OWN_BRIDGE
    assert check("10.99.0.7", netinfo, RouteInfo(None, "veth79a6cbe", None)) == RejectReason.OWN_BRIDGE


def test_check_ipv6_global_and_no_route(netinfo: NetInfo) -> None:
    assert check("2001:db8::1", netinfo, None) == RejectReason.IPV6_DISABLED
    assert check("2001:db8::1", netinfo, RouteInfo(None, "enx5c857e3ef31e", None), ipv4_only=False) is None
    assert check("192.168.188.50", netinfo, None) == RejectReason.NO_ROUTE
    assert check("kein-ip", netinfo, None) == RejectReason.NO_ROUTE
    assert (
        check("8.8.8.8", netinfo, RouteInfo(None, "enx5c857e3ef31e", "192.168.188.1")) is None
    )  # öffentlich


def test_decide_music_assistant_repaired(
    svcs: dict[str, RaopService], netinfo: NetInfo, routes: dict[str, RouteInfo | None]
) -> None:
    """MA meldet 172.17.0.1 (Kabel) und .197 (WLAN); music.local → .197."""
    info = decide(svcs["Onkyo TX-NR575E E6C195 | Music Assistant"], netinfo, routes)
    assert info.reported == ("172.17.0.1", "192.168.188.197")
    assert info.rejected == {"172.17.0.1": RejectReason.LOCAL}
    assert (info.used, info.source, info.state) == (
        "192.168.188.197",
        AddressSource.RECORDS,
        AddressState.REPAIRED,
    )
    assert info.candidates == ()


def test_decide_kueche_ok_despite_fe80(
    svcs: dict[str, RaopService], netinfo: NetInfo, routes: dict[str, RouteInfo | None]
) -> None:
    info = decide(svcs["Küche"], netinfo, routes)
    assert info.reported == ("192.168.188.77", "fe80::2483:29ca:123c:88e4")
    assert info.rejected == {"fe80::2483:29ca:123c:88e4": RejectReason.LINK_LOCAL}
    assert (info.used, info.state) == ("192.168.188.77", AddressState.OK)


def test_no_fe80_or_docker_address_used(
    svcs: dict[str, RaopService], netinfo: NetInfo, routes: dict[str, RouteInfo | None]
) -> None:
    for svc in svcs.values():
        info = decide(svc, netinfo, routes)
        assert info.used is not None and info.used.startswith("192.168.188."), svc.display_name


def _svc(addrs: list[str], records: tuple[str, ...] = ()) -> RaopService:
    anns = tuple(RaopAnnouncement("eth0", "IPv4", "X@Box", "box.local", a, 7000) for a in addrs)
    return RaopService("X@Box", "Box", "X", "box.local", 7000, anns, records)


def test_decide_announced_without_records(netinfo: NetInfo) -> None:
    r = {"192.168.188.80": RouteInfo(None, "enx5c857e3ef31e", None)}
    info = decide(_svc(["192.168.188.80"]), netinfo, r)
    assert (info.used, info.source, info.state) == (
        "192.168.188.80",
        AddressSource.ANNOUNCED,
        AddressState.OK,
    )


def test_decide_candidates_and_unusable(netinfo: NetInfo) -> None:
    lan = RouteInfo(None, "enx5c857e3ef31e", None)
    r = {"192.168.188.81": lan, "192.168.188.80": lan}
    info = decide(_svc(["192.168.188.81"], ("192.168.188.81", "192.168.188.80")), netinfo, r)
    assert info.used == "192.168.188.80"  # numerisch erste gültige, deterministisch
    assert info.candidates == ("192.168.188.80", "192.168.188.81")
    bad = decide(_svc(["172.17.0.1", "fe80::1"]), netinfo, {"172.17.0.1": RouteInfo("local", "lo", None)})
    assert bad.state == AddressState.UNUSABLE and bad.used is None and bad.source is None


def test_decide_manual_checked(
    netinfo: NetInfo, routes: dict[str, RouteInfo | None], svcs: dict[str, RaopService]
) -> None:
    ma = svcs["Onkyo TX-NR575E E6C195 | Music Assistant"]
    stale = decide(
        ma,
        netinfo,
        {**routes, "192.168.188.178": RouteInfo(None, "enx5c857e3ef31e", None)},
        manual="192.168.188.178",
    )
    assert (stale.used, stale.source, stale.state) == (
        "192.168.188.178",
        AddressSource.CONFIG,
        AddressState.MANUAL,
    )
    assert addresses.manual_problems(stale, ma.host_records) == ["manual_address_differs"]
    invalid = decide(ma, netinfo, routes, manual="172.17.0.1")
    assert addresses.manual_problems(invalid, ma.host_records) == [
        "manual_address_invalid",
        "manual_address_differs",
    ]
    ok = decide(ma, netinfo, routes, manual="192.168.188.197")
    assert addresses.manual_problems(ok, ma.host_records) == []


def test_addresses_to_check_skips_fe80(svcs: dict[str, RaopService]) -> None:
    ips = addresses.addresses_to_check(list(svcs.values()), {"x.local": "192.168.188.9"})
    assert "fe80::2483:29ca:123c:88e4" not in ips
    assert {"172.17.0.1", "192.168.188.197", "192.168.188.9"} <= set(ips)


def test_load_netinfo_and_route_all_via_runner() -> None:
    ctx = fixture_ctx()
    ni = run_sync(addresses.load_netinfo(ctx), ctx.loop, timeout=5)
    assert "docker0" in ni.interfaces
    r = run_sync(
        addresses.route_all(ctx, ["172.17.0.1", "192.168.188.77", "172.17.0.1"]), ctx.loop, timeout=5
    )
    assert r["172.17.0.1"] == RouteInfo("local", "lo", None, "172.17.0.1")
    assert r["192.168.188.77"] is not None and r["192.168.188.77"].dev == "enx5c857e3ef31e"
    assert ctx.runner.calls.count(("ip", "-j", "-4", "route", "get", "172.17.0.1")) == 1  # type: ignore[attr-defined]


# ---------------------------------------------------------------- Review S1-5: macvlan, Nicht-Unicast, mehrere Defaults

LAN_ADDR = [
    {"ifname": "lo", "flags": ["LOOPBACK", "UP"], "addr_info": [{"local": "127.0.0.1", "prefixlen": 8}]},
    {"ifname": "enx0", "flags": ["UP"], "addr_info": [{"local": "192.168.188.3", "prefixlen": 24}]},
    {"ifname": "wlp", "flags": ["UP"], "addr_info": [{"local": "192.168.188.121", "prefixlen": 24}]},
    {
        "ifname": "mv0",
        "flags": ["UP"],
        "linkinfo": {"info_kind": "macvlan"},
        "addr_info": [{"local": "192.168.188.250", "prefixlen": 24}],
    },
    {
        "ifname": "docker0",
        "flags": ["UP"],
        "linkinfo": {"info_kind": "bridge"},
        "addr_info": [{"local": "172.17.0.1", "prefixlen": 16}],
    },
]
LAN_ROUTE = [
    {"dst": "default", "gateway": "192.168.188.1", "dev": "enx0", "metric": 100},
    {"dst": "default", "gateway": "192.168.188.1", "dev": "wlp", "metric": 600},
    {"dst": "192.168.188.0/24", "dev": "enx0"},
    {"dst": "192.168.188.0/24", "dev": "wlp"},
    {"dst": "192.168.188.200/32", "dev": "mv0"},
    {"dst": "172.17.0.0/16", "dev": "docker0"},
]


@pytest.fixture(scope="module")
def lan() -> NetInfo:
    return parse_netinfo(LAN_ADDR, LAN_ROUTE)


def test_macvlan_shim_is_not_virtual(lan: NetInfo) -> None:
    assert not lan.interfaces["mv0"].virtual
    assert lan.interfaces["docker0"].virtual
    # LAN-Gerät, Route über das echte Kabel: der Shim im selben /24 stört nicht mehr
    assert check("192.168.188.77", lan, RouteInfo(None, "enx0", None)) is None
    # Container hinter dem Shim (Route dev mv0) ist erreichbar
    assert check("192.168.188.200", lan, RouteInfo(None, "mv0", None)) is None
    # die Shim-Adresse selbst gehört dem Rechner
    assert check("192.168.188.250", lan, RouteInfo("local", "lo", None)) == RejectReason.LOCAL


def test_route_dev_decides_when_known(lan: NetInfo) -> None:
    # Adresse liegt im docker0-Netz, die Route sagt aber dev enx0 → nur route.dev zählt
    assert check("172.17.5.5", lan, RouteInfo(None, "enx0", None)) is None
    assert check("172.17.5.5", lan, RouteInfo(None, "docker0", None)) == RejectReason.OWN_BRIDGE
    # ohne Route: Netzzugehörigkeit als Ersatz
    assert check("172.17.5.5", lan, None) == RejectReason.OWN_BRIDGE
    assert check("192.168.188.77", lan, None) == RejectReason.NO_ROUTE


@pytest.mark.parametrize(
    "ip",
    ["224.0.0.251", "239.255.255.250", "0.0.0.0", "255.255.255.255", "240.0.0.1", "192.168.188.255"],
)
def test_not_unicast_rejected(lan: NetInfo, ip: str) -> None:
    assert check(ip, lan, RouteInfo(None, "enx0", None)) == RejectReason.NOT_UNICAST
    assert check(ip, lan, None) == RejectReason.NOT_UNICAST


def test_ipv6_multicast_and_unspecified(lan: NetInfo) -> None:
    assert check("ff02::fb", lan, None, ipv4_only=False) == RejectReason.NOT_UNICAST
    assert check("::", lan, None, ipv4_only=False) == RejectReason.NOT_UNICAST
    assert check("::1", lan, None, ipv4_only=False) == RejectReason.LOCAL


@pytest.mark.parametrize(
    ("rtype", "reason"),
    [
        ("broadcast", RejectReason.NOT_UNICAST),
        ("multicast", RejectReason.NOT_UNICAST),
        ("blackhole", RejectReason.NO_ROUTE),
        ("unreachable", RejectReason.NO_ROUTE),
        ("prohibit", RejectReason.NO_ROUTE),
        ("unicast", None),
    ],
)
def test_route_type_decides(lan: NetInfo, rtype: str, reason: RejectReason | None) -> None:
    assert check("192.168.188.77", lan, RouteInfo(rtype, "enx0", None)) == reason


def test_multiple_default_routes(lan: NetInfo) -> None:
    assert lan.default_devs == {"enx0", "wlp"}
    assert lan.gateways == {"192.168.188.1"}
    assert check("192.168.188.77", lan, RouteInfo(None, "wlp", None)) is None
    assert check("192.168.188.77", lan, RouteInfo(None, "enx0", None)) is None
    assert check("8.8.8.8", lan, RouteInfo(None, "wlp", "192.168.188.1")) is None
    assert check("172.30.32.1", lan, RouteInfo(None, "enx0", "192.168.188.1")) == RejectReason.VIA_GATEWAY
    assert check("172.17.0.1", lan, RouteInfo("local", "lo", None)) == RejectReason.LOCAL
