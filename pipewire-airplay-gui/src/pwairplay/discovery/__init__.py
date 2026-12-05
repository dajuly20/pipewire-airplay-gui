"""RAOP-Dienste über Avahi finden und gruppieren (ADR-0001 Abschnitt 2 und 7)."""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Generator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pwairplay.model import RaopAnnouncement, RaopService
from pwairplay.system.ops import Op, gather, settle, spawn

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext


def split_service_name(service_name: str) -> tuple[str, str]:
    """``"E45F01642431@Küche"`` → (``"E45F01642431"``, ``"Küche"``); ohne ``@`` → (``""``, Name). NFC."""
    name = unicodedata.normalize("NFC", service_name)
    prefix, sep, rest = name.partition("@")
    if not sep:
        return "", name
    return prefix, rest


def normalize_host(hostname: str) -> str:
    """Rechnername ohne Schlusspunkt, NFC (mDNS-Namen kommen auch zerlegt, z. B. aus macOS)."""
    return unicodedata.normalize("NFC", hostname).rstrip(".")


def group(anns: Sequence[RaopAnnouncement], records: Mapping[str, Sequence[str]]) -> list[RaopService]:
    """Meldungen je Dienstname zusammenführen (Kabel/WLAN, IPv4/IPv6 → ein Dienst).

    ``records``: Rechnername → A-Records (Groß/Klein egal). Reihenfolge: nach Dienstname sortiert.
    Doppelte Meldungen (gleiche Schnittstelle, Protokoll, Adresse, Port) werden entfernt.
    """
    rec = {normalize_host(k).casefold(): tuple(v) for k, v in records.items()}
    by_name: dict[str, list[RaopAnnouncement]] = {}
    for a in anns:
        key = unicodedata.normalize("NFC", a.service_name)
        lst = by_name.setdefault(key, [])
        if not any(
            (b.interface, b.protocol, b.address, b.port, b.hostname)
            == (a.interface, a.protocol, a.address, a.port, a.hostname)
            for b in lst
        ):
            lst.append(a)
    services: list[RaopService] = []
    for name in sorted(by_name):
        lst = sorted(by_name[name], key=lambda a: (a.interface, a.protocol, a.address))
        hostname = normalize_host(Counter(a.hostname for a in lst).most_common(1)[0][0])
        port = Counter(a.port for a in lst).most_common(1)[0][0]
        prefix, display = split_service_name(name)
        services.append(
            RaopService(
                service_name=name,
                display_name=display,
                prefix=prefix,
                hostname=hostname,
                port=port,
                announcements=tuple(lst),
                host_records=rec.get(hostname.casefold(), ()),
            )
        )
    return services


def browse(
    ctx: SystemContext, *, timeout: float = 6.0, records_timeout: float = 3.0
) -> Op[list[RaopService]]:
    """Avahi lesen: alle RAOP-Meldungen, dann A-Records je Rechner (parallel), dann gruppieren.

    AvahiUnavailable wird durchgereicht; fehlende A-Records eines Rechners sind kein Fehler.
    """

    def flow() -> Generator[Op[Any], Any, list[RaopService]]:
        anns: list[RaopAnnouncement] = yield ctx.avahi.browse_raop(timeout=timeout)
        hosts = sorted({normalize_host(a.hostname) for a in anns}, key=str.casefold)
        settled: tuple[Op[tuple[str, ...]], ...] = yield gather(
            *(settle(ctx.avahi.host_records(h, timeout=records_timeout)) for h in hosts)
        )
        records = {
            h: (o.result() if o.exception() is None else ()) for h, o in zip(hosts, settled, strict=True)
        }
        return group(anns, records)

    return spawn(flow(), ctx.loop)
