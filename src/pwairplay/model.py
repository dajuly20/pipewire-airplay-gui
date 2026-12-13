"""Öffentliche Datenklassen und Enums (ohne I/O), ADR-0001 Abschnitt 4 und 5."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, NewType

SCHEMA_VERSION = 1

TargetId = NewType("TargetId", str)  # ^[a-z0-9][a-z0-9-]{0,47}$


class StrEnum(str, enum.Enum):
    """Wie enum.StrEnum (erst ab Python 3.11): Wert ist der Code, str() liefert den Code."""

    def __str__(self) -> str:
        return str(self.value)


class AddressState(StrEnum):
    OK = "ok"
    REPAIRED = "repaired"
    MANUAL = "manual"
    UNUSABLE = "unusable"


class AddressSource(StrEnum):
    ANNOUNCED = "announced"
    RECORDS = "records"  # A-Records über Avahi
    CONFIG = "config"
    TARGET = "target"


class RejectReason(StrEnum):
    LINK_LOCAL = "link_local"
    LOCAL = "local"
    OWN_BRIDGE = "own_bridge"
    VIA_GATEWAY = "via_gateway"
    IPV6_DISABLED = "ipv6_disabled"
    NO_ROUTE = "no_route"
    NOT_UNICAST = "not_unicast"  # Multicast, Broadcast, unspezifiziert, reserviert (neu ggü. ADR-0001)


class Found(StrEnum):
    FOUND = "found"
    MISSING = "missing"
    MANUAL = "manual"


class Reachability(StrEnum):
    REACHABLE = "reachable"
    BUSY = "busy"
    AUTH = "auth"
    NO_RTSP = "no_rtsp"
    UNREACHABLE = "unreachable"
    UNKNOWN = "unknown"


class OutputState(StrEnum):
    MISSING = "missing"
    READY = "ready"
    IDLE = "idle"
    STREAMING = "streaming"
    ERROR = "error"


class OutputOwner(StrEnum):
    OWN = "own"
    LEGACY_MAIN = "legacy-main"
    LEGACY_SERVICE = "legacy-service"
    UNKNOWN = "unknown"


class Label(StrEnum):
    STREAMING = "streaming"
    PAUSED = "paused"
    READY = "ready"
    BUSY = "busy"
    UNREACHABLE = "unreachable"
    MISSING = "missing"
    HIDDEN = "hidden"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class RaopAnnouncement:
    """Eine aufgelöste Avahi-Meldung (je Schnittstelle und Protokoll)."""

    interface: str
    protocol: Literal["IPv4", "IPv6"]
    service_name: str
    hostname: str
    address: str
    port: int
    txt: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RaopService:
    """Alle Meldungen eines Dienstnamens (Kabel/WLAN/IPv4/IPv6 zusammengeführt)."""

    service_name: str
    display_name: str
    prefix: str
    hostname: str
    port: int
    announcements: tuple[RaopAnnouncement, ...]
    host_records: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Fingerprint:
    display_name: str  # ohne Präfix, NFC, casefold
    port: int
    hostname: str  # casefold, ohne Schlusspunkt
    prefix: str  # "" wenn keiner


@dataclass(frozen=True, slots=True)
class KnownTarget:
    id: TargetId
    fingerprint: Fingerprint
    first_seen: datetime
    last_seen: datetime
    volume_initialized: bool = False
    #: zuletzt gesehener Dienstname (exakt, für Ausschlüsse ausgeblendeter Ziele, die gerade offline sind).
    #: Neu in S2-9; ältere state.json haben ihn nicht (None).
    service_name: str | None = None


@dataclass(frozen=True, slots=True)
class AddressInfo:
    reported: tuple[str, ...]
    rejected: Mapping[str, RejectReason]
    used: str | None
    source: AddressSource | None
    state: AddressState
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OutputTraffic:
    """S3-2/S3-14: gemessener Verkehr zum Ziel eines eigenen Ausgangs (``services.traffic``, ADR-0007).

    Quelle: ``/run/pipewire-airplay-gui/traffic.json`` vom root-Zähldienst; Raten aus der Differenz zweier
    Stände. ``available`` = False: ``reason`` sagt warum (``no_data`` Datei fehlt, ``invalid``, ``stale`` älter
    als 10 s, ``counter_error`` Zähldienst meldet ok=false, ``not_counted`` eigene uid wird nicht gezählt,
    ``not_own`` fremder Ausgang, ``no_ip`` Ziel-IP unbekannt, ``ipv6`` nur IPv4 wird gezählt).
    Raten/``rx_last_s`` sind None, solange nur ein Stand vorliegt bzw. noch kein Anstieg gesehen wurde."""

    available: bool
    reason: str | None = None
    ip: str | None = None
    #: mehrere eigene Ausgänge zeigen auf dieselbe IP (z. B. mehrere Music-Assistant-Ziele): Zahlen gemeinsam
    shared: bool = False
    tx_kbps: float | None = None
    tx_pps: float | None = None
    rx_pps: float | None = None
    rx_last_s: float | None = None
    receiver_silent: bool = False
    updated_at: float | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "available": self.available,
            "reason": self.reason,
            "ip": self.ip,
            "shared": self.shared,
            "tx_kbps": self.tx_kbps,
            "tx_pps": self.tx_pps,
            "rx_pps": self.rx_pps,
            "rx_last_s": self.rx_last_s,
            "receiver_silent": self.receiver_silent,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class Output:
    node_id: int
    node_name: str
    description: str
    state: OutputState
    pw_state: str
    owner: OutputOwner
    client_pid: int | None
    volume: float | None
    muted: bool | None
    is_default: bool
    #: channelVolumes roh (linear, wie in pw-dump); ``volume`` = Kubikwurzel des Mittels (wie wpctl).
    #: Neues Feld ggü. ADR-0001 (ohne Erhöhung von schema_version).
    volume_raw: tuple[float, ...] = ()
    #: S3-2/S3-11: RTSP-Verbindung des Suchdienstes zum Gerät (``connected`` | ``not_connected`` | ``unknown``),
    #: gesetzt von ``services.linkstate.annotate``. Neues Feld ohne Erhöhung von schema_version.
    link: str = "unknown"
    #: bei ``link = not_connected``: ``no_session`` (keine Verbindung) | ``peer_unreachable`` (Verbindung steht,
    #: Gerät antwortet nicht mehr, z. B. ohne Strom); sonst None
    link_reason: str | None = None
    #: S3-2/S3-14: Übertragungsrate und Antworten des Empfängers (``services.traffic.annotate``); None = nicht
    #: ermittelt. Neues Feld ohne Erhöhung von schema_version.
    traffic: OutputTraffic | None = None


@dataclass(frozen=True, slots=True)
class Program:
    node_id: int
    app_name: str
    app_id: str | None
    binary: str | None
    pid: int | None
    media_name: str | None
    pw_state: str
    mpris: str | None = None


@dataclass(frozen=True, slots=True)
class Target:
    id: TargetId
    name: str
    service_name: str | None
    hostname: str | None
    port: int
    found: Found
    hidden: bool
    renamed: bool
    address: AddressInfo
    reachable: Reachability
    outputs: tuple[Output, ...]
    programs: tuple[Program, ...]
    label: Label


@dataclass(frozen=True, slots=True)
class DiscoverStatus:
    backend: Literal["systemd", "child", "none"]
    running: bool
    pid: int | None
    config_path: str
    config_current: bool
    restart_expected_until: datetime | None
    legacy_main_discover: bool
    legacy_services: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Issue:
    code: str
    message: str
    target_id: TargetId | None = None
    params: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StatusReport:
    schema_version: int
    generated_at: datetime
    host: str
    pipewire_version: str | None
    discover: DiscoverStatus
    targets: tuple[Target, ...]
    issues: tuple[Issue, ...]
