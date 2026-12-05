"""Netzwerk lesen über ``ip -j`` (ohne gi; läuft über den Runner des Kontexts). Nur lesende Befehle."""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from pwairplay.errors import CommandMissing, CommandTimeout
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import Op, spawn

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

#: ``-d`` liefert zusätzlich ``linkinfo.info_kind`` (bridge, veth, …) in derselben Antwort.
IP_ADDR = ("ip", "-j", "-d", "addr")
IP_ROUTE = ("ip", "-j", "route")


def route_get_argv(ip: str) -> tuple[str, ...]:
    """``ip -j route get <ip>``; die Adresse wird vorher geprüft (nie freier Text in argv)."""
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    return ("ip", "-j", "-6" if addr.version == 6 else "-4", "route", "get", str(addr))


def _json_list(res: CommandResult) -> list[dict[str, Any]]:
    if not res.ok:
        return []
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        return []
    return [o for o in data if isinstance(o, dict)] if isinstance(data, list) else []


def read_addr_route(
    ctx: SystemContext, *, timeout: float = 5.0
) -> Op[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """(ip -j -d addr, ip -j route) als Rohdaten. Fehler → leere Listen (Prüfung wird dann vorsichtig)."""

    def flow() -> Generator[Op[Any], Any, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        out: list[list[dict[str, Any]]] = []
        for argv in (IP_ADDR, IP_ROUTE):
            try:
                res: CommandResult = yield ctx.runner.run(argv, timeout=timeout)
            except (CommandMissing, CommandTimeout):
                out.append([])
            else:
                out.append(_json_list(res))
        return out[0], out[1]

    return spawn(flow(), ctx.loop)


def route_get(ctx: SystemContext, ip: str, *, timeout: float = 3.0) -> Op[dict[str, Any] | None]:
    """Rohantwort von ``ip -j route get`` (erstes Objekt) oder None (keine Route/Fehler)."""

    def flow() -> Generator[Op[Any], Any, dict[str, Any] | None]:
        try:
            res: CommandResult = yield ctx.runner.run(route_get_argv(ip), timeout=timeout)
        except (CommandMissing, CommandTimeout):
            return None
        items = _json_list(res)
        return items[0] if items else None

    return spawn(flow(), ctx.loop)
