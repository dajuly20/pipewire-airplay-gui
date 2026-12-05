"""SystemContext aus den Fixtures (FakeRunner, FakeAvahi, FakeLoop, FakeProc) – ohne Systemzugriff."""

from __future__ import annotations

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

from pwairplay.system import net
from pwairplay.system.context import SystemContext
from pwairplay.system.fake import FIXED_NOW, FakeAvahi, FakeLoop, FakeProc, FakeRunner, fake_paths
from support import avahi_fixture

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SYNTHETIC = FIXTURES / "synthetic"

#: PID von raop-music-assistant.service im Fixture (Client 249).
MA_SERVICE_PID = 874680
MA_SERVICE_CGROUP = (
    "0::/user.slice/user-1000.slice/user@1000.service/app.slice/raop-music-assistant.service\n"
)


def route_get_json(line: str) -> dict[str, Any]:
    """Textzeile von ``ip route get`` → Objekt wie ``ip -j route get``."""
    tokens = line.split()
    obj: dict[str, Any] = {}
    if tokens and tokens[0] in ("local", "broadcast", "unreachable", "prohibit", "blackhole"):
        obj["type"] = tokens.pop(0)
    obj["dst"] = tokens.pop(0)
    for key, name in (("via", "gateway"), ("dev", "dev"), ("src", "prefsrc"), ("from", "from")):
        if key in tokens:
            obj[name] = tokens[tokens.index(key) + 1]
    return obj


def parse_route_get(text: str) -> dict[str, dict[str, Any] | None]:
    """ip-route-get.txt → Adresse → JSON-Objekt (None bei rc ≠ 0)."""
    out: dict[str, dict[str, Any] | None] = {}
    blocks = re.split(r"^### ip route get ", text, flags=re.M)
    for block in blocks[1:]:
        lines = block.splitlines()
        ip = lines[0].strip()
        rc = next((int(x.split("=")[1]) for x in lines if x.startswith("# rc=")), 1)
        out[ip] = route_get_json(lines[1]) if rc == 0 and len(lines) > 1 else None
    return out


def fixture_runner(fixtures: Path = FIXTURES, pw_dump: Path | None = None) -> FakeRunner:
    runner = FakeRunner()
    runner.add(("pw-dump",), (pw_dump or fixtures / "pw-dump.json").read_text(encoding="utf-8"))
    runner.add(net.IP_ADDR, (fixtures / "ip-addr.json").read_text(encoding="utf-8"))
    runner.add(net.IP_ROUTE, (fixtures / "ip-route.json").read_text(encoding="utf-8"))
    for ip, obj in parse_route_get((fixtures / "ip-route-get.txt").read_text(encoding="utf-8")).items():
        runner.add(net.route_get_argv(ip), json.dumps([obj]) if obj else "", returncode=0 if obj else 2)
    return runner


def add_route(runner: FakeRunner, ip: str, obj: dict[str, Any] | None) -> None:
    ipaddress.ip_address(ip)
    runner.add(net.route_get_argv(ip), json.dumps([obj]) if obj else "", returncode=0 if obj else 2)


def fixture_ctx(
    fixtures: Path = FIXTURES,
    *,
    pw_dump: Path | None = None,
    avahi_unavailable: bool = False,
) -> SystemContext:
    anns, records = avahi_fixture.load(fixtures)
    loop = FakeLoop()
    runner = fixture_runner(fixtures, pw_dump)
    # Unbekannter Ausgang in pw-dump-streaming.json
    add_route(runner, "192.168.188.250", {"dst": "192.168.188.250", "dev": "enx5c857e3ef31e"})
    return SystemContext(
        runner=runner,
        avahi=FakeAvahi(anns, records, unavailable=avahi_unavailable),
        loop=loop,
        paths=fake_paths(),
        proc=FakeProc({MA_SERVICE_PID: MA_SERVICE_CGROUP}),
        clock=lambda: FIXED_NOW,
        hostname="julian-Precision-7560-3000",
        env={"LC_ALL": "C"},
    )
