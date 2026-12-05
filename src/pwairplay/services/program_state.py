"""Programmzustand ``state.json`` (ADR-0003 Abschnitt 1 und 4): bekannte Ziele, Lautstärke-Schutz, Übergang.

Wegwerfbar: geht die Datei verloren oder ist sie unlesbar, entstehen dieselben IDs neu (deterministisch,
ADR-0001); nur ``volume_initialized`` geht verloren → die Startlautstärke wird erneut gesetzt (sicherer Fehler).

Abweichung von ADR-0003 (``pwairplay.config.program_state``): liegt in ``services``, weil ``config`` außer
``system.paths`` nichts aus ``system`` importieren darf und hier atomar geschrieben wird (``system.files``).

Format (``version`` 1)::

    {"version": 1,
     "targets": [{"id", "display_name", "port", "hostname", "prefix", "first_seen", "last_seen",
                  "volume_initialized", "service_name" (optional, seit S2-9)}],
     "legacy_served": [{"service_name", "hostname", "port"}]}

``legacy_served``: Ziele, die das alte raop-discover im Haupt-PipeWire bedient (Übergang, siehe
``services.discover``). Bleibt gesetzt, solange das alte Modul läuft – auch wenn ein Ausgang gerade fehlt
(Standby), damit beim Wiederauftauchen kein Duplikat entsteht.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from pwairplay.model import Fingerprint, KnownTarget, TargetId
from pwairplay.system.files import atomic_write_bytes
from pwairplay.system.paths import Paths

STATE_VERSION = 1
MAX_SIZE = 256 * 1024


@dataclass(frozen=True, slots=True)
class LegacyServed:
    service_name: str
    hostname: str
    port: int


@dataclass(frozen=True, slots=True)
class ProgramState:
    targets: tuple[KnownTarget, ...] = ()
    legacy_served: tuple[LegacyServed, ...] = ()
    #: Gründe, warum die Datei verworfen wurde (nur Anzeige)
    problems: tuple[str, ...] = field(default=(), compare=False)

    def volume_initialized(self, target_id: str) -> bool:
        return any(t.id == target_id and t.volume_initialized for t in self.targets)

    def with_volume_initialized(self, target_ids: set[str]) -> ProgramState:
        return replace(
            self,
            targets=tuple(
                replace(t, volume_initialized=True) if t.id in target_ids else t for t in self.targets
            ),
        )


def _dt(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Zeitpunkt fehlt")
    return datetime.fromisoformat(value)


def _target(raw: Any) -> KnownTarget:
    if not isinstance(raw, dict):
        raise ValueError("Ziel ist kein Objekt")
    port = raw.get("port")
    if isinstance(port, bool) or not isinstance(port, int):
        raise ValueError("port")
    for key in ("id", "display_name", "hostname", "prefix"):
        if not isinstance(raw.get(key), str):
            raise ValueError(key)
    return KnownTarget(
        id=TargetId(raw["id"]),
        fingerprint=Fingerprint(
            display_name=raw["display_name"], port=port, hostname=raw["hostname"], prefix=raw["prefix"]
        ),
        first_seen=_dt(raw.get("first_seen")),
        last_seen=_dt(raw.get("last_seen")),
        volume_initialized=raw.get("volume_initialized") is True,
        service_name=raw["service_name"] if isinstance(raw.get("service_name"), str) else None,
    )


def _legacy(raw: Any) -> LegacyServed:
    if not isinstance(raw, dict):
        raise ValueError("Eintrag ist kein Objekt")
    port = raw.get("port")
    if isinstance(port, bool) or not isinstance(port, int):
        raise ValueError("port")
    if not isinstance(raw.get("service_name"), str) or not isinstance(raw.get("hostname"), str):
        raise ValueError("service_name/hostname")
    return LegacyServed(raw["service_name"], raw["hostname"], port)


def parse(data: bytes) -> ProgramState:
    """state.json lesen. Unbekannte Version oder kaputte Datei → leerer Zustand mit ``problems``."""
    try:
        raw = json.loads(data)
        if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
            return ProgramState(problems=("state_version",))
        targets = tuple(_target(t) for t in raw.get("targets") or ())
        legacy = tuple(_legacy(x) for x in raw.get("legacy_served") or ())
    except (ValueError, TypeError) as exc:
        return ProgramState(problems=(f"state_invalid: {exc}",))
    ids = [t.id for t in targets]
    if len(ids) != len(set(ids)):
        return ProgramState(problems=("state_duplicate_id",))
    return ProgramState(targets=targets, legacy_served=legacy)


def load(paths: Paths) -> ProgramState:
    try:
        with open(paths.state_file, "rb") as fh:
            data = fh.read(MAX_SIZE + 1)
    except FileNotFoundError:
        return ProgramState()
    except OSError as exc:
        return ProgramState(problems=(f"state_unreadable: {exc.strerror or exc}",))
    if len(data) > MAX_SIZE:
        return ProgramState(problems=("state_too_large",))
    return parse(data)


def to_bytes(state: ProgramState) -> bytes:
    doc = {
        "version": STATE_VERSION,
        "targets": [
            {
                "id": t.id,
                "display_name": t.fingerprint.display_name,
                "port": t.fingerprint.port,
                "hostname": t.fingerprint.hostname,
                "prefix": t.fingerprint.prefix,
                "first_seen": t.first_seen.isoformat(timespec="seconds"),
                "last_seen": t.last_seen.isoformat(timespec="seconds"),
                "volume_initialized": t.volume_initialized,
                **({"service_name": t.service_name} if t.service_name is not None else {}),
            }
            for t in sorted(state.targets, key=lambda t: t.id)
        ],
        "legacy_served": [
            {"service_name": x.service_name, "hostname": x.hostname, "port": x.port}
            for x in sorted(state.legacy_served, key=lambda x: (x.service_name, x.hostname, x.port))
        ],
    }
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


def save(paths: Paths, state: ProgramState) -> None:
    atomic_write_bytes(paths.state_file, to_bytes(state), mode=0o600)
