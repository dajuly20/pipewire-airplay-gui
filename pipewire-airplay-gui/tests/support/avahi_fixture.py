"""avahi-browse -rtp / avahi-resolve (Fixtures 16:20) → Daten für FakeAvahi.

Das Programm ruft avahi-browse nicht auf (ADR-0001: Avahi über D-Bus); diese Übersetzung gibt es nur für Tests.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Literal, cast

from pwairplay.model import RaopAnnouncement

_ESC = re.compile(rb"\\(\d{3})|\\(.)")


def unescape(text: str) -> str:
    """avahi-Escapes ``\\DDD`` (dezimales Byte) und ``\\x`` auflösen; Bytes als UTF-8 lesen."""
    raw = text.encode("utf-8")

    def repl(m: re.Match[bytes]) -> bytes:
        if m.group(1) is not None:
            return bytes([int(m.group(1))])
        return m.group(2)

    return _ESC.sub(repl, raw).decode("utf-8")


def parse_browse(text: str) -> list[RaopAnnouncement]:
    """Nur aufgelöste ``=``-Zeilen. Felder: =;iface;proto;name;type;domain;host;address;port;txt."""
    out: list[RaopAnnouncement] = []
    for line in text.splitlines():
        if not line.startswith("="):
            continue
        parts = line.split(";", 9)
        if len(parts) < 9:
            continue
        _, iface, proto, name, _stype, _domain, host, address, port = parts[:9]
        txt: dict[str, str] = {}
        if len(parts) > 9 and parts[9]:
            for item in shlex.split(parts[9]):
                key, _sep, value = item.partition("=")
                txt[key] = value
        out.append(
            RaopAnnouncement(
                interface=iface,
                protocol=cast(Literal["IPv4", "IPv6"], proto),
                service_name=unescape(name),
                hostname=host,
                address=address,
                port=int(port),
                txt=txt,
            )
        )
    return out


def parse_resolve(text: str) -> dict[str, tuple[str, ...]]:
    """avahi-resolve.txt (``### Befehl`` / Ausgabe / ``# rc=``) → Rechner → IPv4-Adressen (nur ``-4``)."""
    records: dict[str, list[str]] = {}
    current_v4 = False
    for line in text.splitlines():
        if line.startswith("### "):
            current_v4 = " -4 " in line
            continue
        if line.startswith("#") or not current_v4:
            continue
        fields = line.split()
        if len(fields) == 2 and "." in fields[1] and ":" not in fields[1]:
            records.setdefault(fields[0], []).append(fields[1])
    return {k: tuple(v) for k, v in records.items()}


def load(fixtures: Path) -> tuple[list[RaopAnnouncement], dict[str, tuple[str, ...]]]:
    return (
        parse_browse((fixtures / "avahi-browse-raop.txt").read_text(encoding="utf-8")),
        parse_resolve((fixtures / "avahi-resolve.txt").read_text(encoding="utf-8")),
    )
