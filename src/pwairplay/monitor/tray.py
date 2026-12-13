"""Tray-Zustand und Tray-Aktionen (ADR-0004), ohne gi.

Rein (ohne System, getestet): :func:`sinks_from`, :func:`streams_from`, :func:`now_playing`,
:func:`disconnect_plan`, :func:`select_plan`, :func:`icon_state`, :func:`build_menu`.

:class:`TrayMonitor` liest den Zustand über den Runner im Loop des Kontexts ein (im Tray: GLib-Hauptloop, nur
``Op.add_done``, nie ``run_sync``) und führt Aktionen aus:

- **Ziel wählen** = System-Standardausgang (``wpctl set-default``) und laufende Streams mitnehmen.
- **Trennen** = Streams des aktiven AirPlay-Ziels auf den lokalen Ausgang verschieben, „nur jetzt“: der
  Standardausgang bleibt, wie er ist.
- **Lautstärke** mit Deckel 100 % (``wpctl set-volume --limit``).
- **Neu einlesen** = ``airplayctl apply --yes`` (startet höchstens den eigenen Suchdienst neu, ADR-0005).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import unicodedata
from collections import deque
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pwairplay.config import Config, ConfigIssue, status_config
from pwairplay.control import audio, mpris
from pwairplay.control.audio import Move
from pwairplay.control.mpris import MprisPlayer
from pwairplay.errors import PipeWireUnavailable, PwairplayError
from pwairplay.i18n import _
from pwairplay.model import Label, OutputState, OutputTraffic, StatusReport, StrEnum, Target, TargetId
from pwairplay.monitor import repair
from pwairplay.monitor.repair import RepairReport, RestartReport
from pwairplay.services import hide_now, linkstate, program_state, traffic
from pwairplay.services import visibility as vis
from pwairplay.services.discover import UnitInfo, parse_show, show_argv
from pwairplay.services.ensure import unmapped_outputs
from pwairplay.services.visibility import TargetVisibility
from pwairplay.state import Snapshot, collect_snapshot, read_graph, report_from_snapshot
from pwairplay.state.graph import PwGraph, PwNode
from pwairplay.state.messages import LABEL_TEXTS, text
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import Op, gather, settle, spawn
from pwairplay.system.proc import LiveProc, ancestors

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

APP_ID = "io.github.dajuly20.PipewireAirplayGui"
#: Volles Einlesen (mit Avahi) höchstens so oft; dazwischen nur pw-dump, MPRIS und Unit-Zustand.
FULL_REFRESH_S = 60.0
#: Eigene Lautstärke-Änderungen gelten so lange vor dem gelesenen Wert (Mausrad schneller als pw-dump).
PENDING_VOLUME_S = 6.0
APPLY_TIMEOUT_S = 120.0
STATUS_TIMEOUT_S = 45.0
SHOW_TIMEOUT_S = 5.0
#: Einrichtung beim Start (``airplayctl ensure``/``install --yes``): check + apply, kann dauern.
SETUP_TIMEOUT_S = 180.0
HELP_TIMEOUT_S = 10.0
#: UnitFileState, die als „eingeschaltet“ gilt: per ``systemctl --user enable`` (~/.config/systemd/user) oder
#: global (Paket/Preset unter /etc/systemd/user bzw. /usr/lib/systemd/user) – ``systemctl --user show`` meldet beides.
ENABLED_UNIT_STATES = frozenset({"enabled", "enabled-runtime", "static", "generated"})
#: „activating“ zählt mit: während ExecStartPre (Einrichtung im Dienst) nicht noch einmal einrichten.
ACTIVE_UNIT_STATES = frozenset({"active", "activating", "reloading"})
LABEL_MAX = 60
EVENTS_MAX = 200
#: S3-1: aufgeschobenes ``ensure --refresh`` höchstens so oft nachholen (seit dem letzten Aufruf)
DEFERRED_RETRY_S = 60.0
#: S3-11: so lange muss ein Ausgang ununterbrochen Zombie sein (über mehrere Takte), bevor der Tray neu verbindet
ZOMBIE_GRACE_S = 30.0  # Live 13.12.: Onkyo aus dem Standby braucht ~20 s bis zur Sitzung
#: S3-11: höchstens ein automatischer Versuch je Ausgang in dieser Zeit
RECONNECT_THROTTLE_S = 120.0
#: S3-11: nach so vielen erfolglosen automatischen Versuchen in Folge keine Automatik mehr für den Ausgang
RECONNECT_MAX_FAILS = 3
#: ``airplayctl reconnect`` wartet bis ~12 s auf die neue Sitzung (Onkyo bis 9 s)
RECONNECT_TIMEOUT_S = 30.0
#: Julian 13.12.: „Neu verbinden“ für jeden eigenen airplay.*-Ausgang zeigen, auch wenn ``link`` connected meldet
#: (Sitzungsende beim Empfänger ist noch nicht sicher erkennbar, z. B. Music Assistant wechselt aufs Radio).
#: Später nur bei Zombie/unsicher (S3-14) → dann False.
RECONNECT_ALWAYS = True
#: S3-11 (Review S1): ein „Erfolg“ zählt erst, wenn ``connected`` so lange am Stück hält …
RECONNECT_CONFIRM_S = 60.0
#: … und ein Zombie innerhalb dieser Zeit nach einem „Erfolg“ zählt als Fehlversuch (Gerät nimmt an, dann RST)
RECONNECT_RELAPSE_S = 300.0
#: höchstens so viele automatische Versuche je Ausgang und Stunde
RECONNECT_HOURLY_MAX = 5
RECONNECT_HOUR_S = 3600.0
#: ``link`` je Ausgang (``airplayctl status --json``): RTSP-Sitzung zum Gerät steht / steht nicht / unklar
LINK_CONNECTED = "connected"
LINK_NOT_CONNECTED = "not_connected"
LINK_UNKNOWN = "unknown"


class IconState(StrEnum):
    IDLE = "idle"
    STREAMING = "streaming"
    PAUSED = "paused"
    WARNING = "unreachable"
    ERROR = "error"


#: Symbole aus dem Icon-Theme (Rückfall, wenn die eigenen Symbole fehlen); unterschiedliche Formen je Zustand.
THEME_ICONS: Mapping[IconState, str] = {
    IconState.IDLE: "audio-speakers-symbolic",
    IconState.STREAMING: "audio-volume-high-symbolic",
    IconState.PAUSED: "media-playback-pause-symbolic",
    IconState.WARNING: "dialog-warning-symbolic",
    IconState.ERROR: "dialog-error-symbolic",
}

ICON_PLAY = "media-playback-start-symbolic"
ICON_PAUSE = "media-playback-pause-symbolic"
ICON_EJECT = "media-eject-symbolic"
ICON_SPEAKER = "audio-speakers-symbolic"
ICON_LAPTOP = "computer-symbolic"
ICON_REFRESH = "view-refresh-symbolic"
ICON_INFO = "dialog-information-symbolic"
ICON_QUIT = "application-exit-symbolic"


# ---------------------------------------------------------------- Daten


@dataclass(frozen=True, slots=True)
class SinkInfo:
    node_id: int
    name: str
    description: str
    airplay: bool
    is_default: bool
    state: OutputState
    volume: float | None = None
    serial: int | None = None
    priority: int = 0
    target_id: TargetId | None = None
    target_name: str | None = None
    label: Label | None = None
    hidden: bool = False
    #: S3-11: ``link`` des Ausgangs (connected | not_connected | unknown); None = älteres Backend ohne das Feld
    link: str | None = None
    #: S3-11: Grund zu not_connected: "peer_unreachable" (Gerät antwortet nicht, TCP hängt) | "no_session" | None
    link_reason: str | None = None
    #: roher PipeWire-Zustand (running/idle/suspended …) für die Live-Box der Diagnose
    pw_state: str = ""
    #: S3-14: gemessener Verkehr zum Ziel (``services.traffic``); None = nicht gemessen
    traffic: OutputTraffic | None = None

    @property
    def display(self) -> str:
        return self.target_name or self.description or self.name


@dataclass(frozen=True, slots=True)
class StreamInfo:
    node_id: int
    app_name: str
    pw_state: str
    sink_id: int | None = None
    serial: int | None = None
    binary: str | None = None
    pid: int | None = None
    media_name: str | None = None
    #: ``pipewire.sec.pid`` des Clients (vom Server gesetzt, nicht fälschbar)
    sec_pid: int | None = None
    #: nativer PipeWire-Client (bei pipewire-pulse ist ``sec.pid`` die PID von pipewire-pulse, nicht der App)
    native: bool = True
    #: Schlüssel mit gemerktem Ziel in den Metadaten ``default`` (target.object/target.node, nicht -1)
    remembered: tuple[str, ...] = ()

    @property
    def running(self) -> bool:
        return self.pw_state == "running"

    @property
    def owner_pid(self) -> int | None:
        """PID für die MPRIS-Zuordnung: ``pipewire.sec.pid`` bevorzugt, ``application.process.id`` nur als
        Rückfall bzw. bei pipewire-pulse-Clients (ADR-0001 Abschnitt 8)."""
        if self.native and self.sec_pid:
            return self.sec_pid
        return self.pid


@dataclass(frozen=True, slots=True)
class SetupStatus:
    """R-10: Zustand der Einrichtung, die der Tray beim Start selbst anstößt."""

    phase: str  # "running" | "done" | "failed" | "off" (bewusst abgeschaltet, Unit maskiert)
    text: str

    @property
    def running(self) -> bool:
        return self.phase == "running"

    @property
    def failed(self) -> bool:
        return self.phase == "failed"

    @property
    def off(self) -> bool:
        """``airplayctl uninstall`` hat abgeschaltet (Unit maskiert): neutraler Hinweis + „Wieder einschalten“."""
        return self.phase == "off"


@dataclass(frozen=True, slots=True)
class ConnInfo:
    """Eine TCP-Verbindung des Suchdienstes zum Gerät (aus /proc, ohne root)."""

    remote: str  # ip:port
    tx_queue: int  # unbestätigte Bytes
    retrnsmt: int  # Retransmit-Timeouts ohne Antwort
    retransmit_timer: bool  # Retransmit-Timer aktiv
    dead: bool  # Gegenstelle antwortet nicht mehr (Backend-Kriterium)


@dataclass(frozen=True, slots=True)
class TrayState:
    sinks: tuple[SinkInfo, ...] = ()
    streams: tuple[StreamInfo, ...] = ()
    players: tuple[MprisPlayer, ...] = ()
    #: Stream-ID → PID des Streams und ihre Vorfahren (für die MPRIS-Zuordnung)
    pid_chains: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    report: StatusReport | None = None
    service_loaded: bool = False
    service_running: bool | None = None
    #: R-10: eingerichtet = Discover-Config da und Unit eingeschaltet (user oder global) bzw. aktiv. Nicht an
    #: LoadState/FragmentPath festgemacht: die Paket-Unit unter /usr/lib/systemd/user ist normal.
    service_configured: bool = False
    #: ``systemctl --user show`` hat geantwortet (sonst ist „nicht eingerichtet“ nur geraten)
    service_known: bool = False
    #: R-10: Einrichtung beim Start (läuft / fertig / fehlgeschlagen), None = nichts anzuzeigen
    setup: SetupStatus | None = None
    #: R-10: eigene Ausgänge ohne ``airplay.<id>`` (neues Gerät über die Auffangregel), node.name
    unmapped: tuple[str, ...] = ()
    pipewire_error: str | None = None
    #: zuletzt gesehener Nicht-AirPlay-Standardausgang (Ziel für „Trennen“)
    local_hint: str | None = None
    #: Ziel-ID → Sichtbarkeit (S2-9: Häkchen „anzeigen“, über Music Assistant, schreibgeschützt)
    visibility: Mapping[str, TargetVisibility] = field(default_factory=dict)
    #: config.yaml/settings.yaml nicht lesbar → Häkchen gesperrt
    visibility_error: bool = False
    #: Regeln (nur lesend fürs Fenster): rules.hide (Muster) und rules.hide_ids
    hide_patterns: tuple[str, ...] = ()
    hide_ids: tuple[str, ...] = ()
    #: S2-16: Ziel-IDs, die gerade (in dieser Sitzung) eingeblendet wurden und noch keinen Ausgang haben
    recently_shown: frozenset[str] = frozenset()
    #: letzte Ereignisse (älteste zuerst), Zeilen „HH:MM:SS  art  text“
    events: tuple[str, ...] = ()
    #: Ausgang (Node-ID) → Programme, die ihn mitlesen (Stream/Input am Monitor, z. B. pavucontrol, S2-7)
    readers: Mapping[int, tuple[str, ...]] = field(default_factory=dict)
    #: S3-1: ``ensure --refresh`` hat den Neustart aufgeschoben, weil über AirPlay etwas läuft (blaue Leiste)
    refresh_deferred: bool = False
    #: S3-1: Anzeigenamen der neuen Geräte, die auf den aufgeschobenen Neustart warten
    deferred_devices: tuple[str, ...] = ()
    #: S3-1: nach dem letzten Neustart nicht zurückgeholt (Warn-Leiste), None = nichts offen
    routing_note: str | None = None
    #: S3-1: ``ensure --refresh`` des Trays läuft gerade → „Neu einlesen“/„Jetzt übernehmen“ gesperrt
    ensure_running: bool = False
    #: S3-11: Schlüssel (Ziel-ID bzw. node.name) des Ausgangs, der gerade neu verbunden wird; None = keiner
    reconnecting: str | None = None
    #: S3-11: „Neu verbinden“ jetzt möglich (kein reconnect, apply, ensure, repair, hide/show läuft)
    reconnect_free: bool = True
    #: S3-11: False = dieses airplayctl kennt ``reconnect`` nicht (Exit 2) → kein Knopf, keine Automatik
    reconnect_supported: bool = True
    #: S3-11: Warnungen je Ausgang (Schlüssel → Text): Neu verbinden fehlgeschlagen bzw. Automatik aufgegeben
    reconnect_notes: Mapping[str, str] = field(default_factory=dict)
    #: MainPID des laufenden Suchdienstes (None = läuft nicht/unbekannt); S3-11: Wechsel = neue Gnadenfrist
    discover_pid: int | None = None
    #: Diagnose „Live“: TCP-Verbindungen des Suchdienstes je eigenem Ausgang (node.name → Verbindungen);
    #: ``conns_known`` False = nicht gelesen bzw. nicht lesbar
    conns: Mapping[str, tuple[ConnInfo, ...]] = field(default_factory=dict)
    conns_known: bool = False
    #: Diagnose „Live“: node.name → Uhrzeit der letzten Änderung von Zustand/Verbindung (HH:MM:SS)
    changed_at: Mapping[str, str] = field(default_factory=dict)

    def sink(self, node_id: int | None) -> SinkInfo | None:
        return next((s for s in self.sinks if s.node_id == node_id), None)

    def sink_by_name(self, name: str) -> SinkInfo | None:
        return next((s for s in self.sinks if s.name == name), None)

    @property
    def default_sink(self) -> SinkInfo | None:
        return next((s for s in self.sinks if s.is_default), None)


@dataclass(frozen=True, slots=True)
class NowPlaying:
    stream: StreamInfo | None
    sink: SinkInfo | None
    player: MprisPlayer | None


@dataclass(frozen=True, slots=True)
class DisconnectPlan:
    """Trennen (Konzept 5): erst ``pause`` (eindeutige Player), dann ``moves``, danach ``mute`` (Streams ohne
    eindeutigen Player: (Stream-ID, serial))."""

    source: SinkInfo
    dest: SinkInfo
    moves: tuple[Move, ...]
    pause: tuple[str, ...] = ()
    mute: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class SelectPlan:
    """Ziel wählen: Standardausgang setzen und gemerkte Ziele freigeben (``release``: (Stream-ID, Schlüssel)),
    damit die Streams dem Standard folgen. Kein move-sink-input (würde WirePlumber dauerhaft merken)."""

    sink: SinkInfo
    release: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class OutputEntry:
    key: str  # node.name des Ausgangs; „target:<id>“ für Ziele ohne Ausgang
    label: str
    icon_name: str
    active: bool
    sensitive: bool
    airplay: bool


@dataclass(frozen=True, slots=True)
class ReconnectEntry:
    """S3-11: Knopf „Neu verbinden“ für einen Zombie-Ausgang."""

    key: str  # Ziel-ID bzw. node.name (Argument für ``airplayctl reconnect``)
    name: str  # Anzeigename
    label: str  # Text im Menü
    running: bool = False  # wird gerade neu verbunden (Spinner)


@dataclass(frozen=True, slots=True)
class MenuModel:
    header: str
    tooltip: str
    icon: IconState
    play_label: str
    play_icon: str
    play_sensitive: bool
    play_bus: str | None
    disconnect_label: str
    disconnect_sensitive: bool
    outputs: tuple[OutputEntry, ...]
    volume: float | None
    volume_node: int | None
    problems: tuple[str, ...] = ()
    #: R-10: „AirPlay wird eingerichtet …“ / „Einrichtung fertig“ / Fehlertext (der steht auch in ``problems``)
    setup_note: str | None = None
    setup_running: bool = False
    #: Einrichtung fehlgeschlagen → Knopf/Menüpunkt „Erneut versuchen“
    setup_retry: bool = False
    #: bewusst abgeschaltet (maskiert) → Knopf/Menüpunkt „Wieder einschalten“ (statt Warnung)
    setup_reenable: bool = False
    #: S3-1: Neustart aufgeschoben → Hinweis + „Jetzt übernehmen (AirPlay setzt kurz aus)“
    deferred_note: str | None = None
    #: S3-1: „Neu einlesen“ und „Jetzt übernehmen“ bedienbar (False, solange ``ensure --refresh`` läuft)
    reapply_sensitive: bool = True
    #: S3-11: „Neu verbinden“ je Zombie-Ausgang
    reconnect: tuple[ReconnectEntry, ...] = ()
    #: S3-11: Knöpfe „Neu verbinden“ bedienbar (nicht während reconnect, apply, ensure, repair)
    reconnect_sensitive: bool = True
    #: :data:`RECONNECT_ALWAYS`: alle eigenen airplay.*-Ausgänge (aktiver zuerst) für Untermenü, Liste, Zeilen
    reconnect_all: tuple[ReconnectEntry, ...] = ()
    #: Schlüssel des aktiven Ausgangs, wenn er sich neu verbinden lässt (Knopf neben „Trennen“)
    reconnect_active: str | None = None
    #: S3-14 Herzschlag: aktiver Ausgang sendet, der Empfänger antwortet nicht (Hinweis, keine Automatik)
    silent_note: str | None = None


# ---------------------------------------------------------------- Texte


_MASKED = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co"})


def clean_text(value: str | None, limit: int = LABEL_MAX) -> str:
    """Fremden Text (Gerätenamen, Titel) anzeigbar machen: Steuer-/Bidi-Zeichen entfernen, Leerraum
    zusammenfassen, auf ``limit`` Zeichen kürzen (… am Ende). Nie Markup (ADR-0004 Folgen)."""
    if not value:
        return ""
    s = "".join(" " if unicodedata.category(ch) in _MASKED else ch for ch in value)
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[: max(1, limit - 1)].rstrip() + "…"
    return s


# ---------------------------------------------------------------- aus dem Graph


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v)
    return None


def _state(pw_state: str) -> OutputState:
    return {
        "idle": OutputState.IDLE,
        "running": OutputState.STREAMING,
        "error": OutputState.ERROR,
    }.get(pw_state, OutputState.READY)


def _is_airplay_node(node: PwNode) -> bool:
    p = node.props
    return (
        node.name.startswith(("airplay.", "raop_sink."))
        or p.get("sess.media") == "raop"
        or p.get("airplay.managed") in (True, "true")
    )


def sinks_from(graph: PwGraph, report: StatusReport | None = None) -> tuple[SinkInfo, ...]:
    """Alle Audio-Ausgänge (AirPlay und lokal) mit Ziel aus dem Statusbericht."""
    by_node: dict[int, Target] = {}
    links: dict[int, str | None] = {}
    reasons: dict[int, str | None] = {}
    traffics: dict[int, OutputTraffic | None] = {}
    if report is not None:
        for tgt in report.targets:
            for o in tgt.outputs:
                by_node[o.node_id] = tgt
                links[o.node_id] = link_value(getattr(o, "link", None))
                raw_reason = getattr(o, "link_reason", None)
                reasons[o.node_id] = str(raw_reason) if raw_reason else None
                raw_traffic = getattr(o, "traffic", None)
                traffics[o.node_id] = raw_traffic if isinstance(raw_traffic, OutputTraffic) else None
    out: list[SinkInfo] = []
    for node in sorted(graph.nodes.values(), key=lambda n: n.id):
        if node.media_class != "Audio/Sink":
            continue
        t = by_node.get(node.id)
        out.append(
            SinkInfo(
                node_id=node.id,
                name=node.name,
                description=str(
                    node.props.get("node.description") or node.props.get("node.nick") or node.name
                ),
                airplay=t is not None or _is_airplay_node(node),
                is_default=bool(graph.default_sink) and graph.default_sink == node.name,
                state=_state(node.state),
                volume=node.volume,
                serial=_int(node.props.get("object.serial")),
                priority=_int(node.props.get("priority.session")) or 0,
                target_id=t.id if t is not None else None,
                target_name=t.name if t is not None else None,
                label=t.label if t is not None else None,
                hidden=bool(t.hidden) if t is not None else False,
                link=links.get(node.id),
                link_reason=reasons.get(node.id),
                pw_state=node.state,
                traffic=traffics.get(node.id),
            )
        )
    return tuple(out)


def link_value(raw: object) -> str | None:
    """``link`` eines Ausgangs (Text oder Enum) → connected | not_connected | unknown; None = Feld fehlt (älteres
    Backend: kein Zombie-Verhalten). Unbekannte Werte gelten als unknown."""
    if raw is None:
        return None
    value = str(getattr(raw, "value", raw))
    return value if value in (LINK_CONNECTED, LINK_NOT_CONNECTED, LINK_UNKNOWN) else LINK_UNKNOWN


def is_zombie(sink: SinkInfo | None) -> bool:
    """S3-11: AirPlay-Ausgang läuft (RUNNING), hat aber keine Verbindung zum Gerät – Ton geht ins Leere."""
    return (
        sink is not None
        and sink.airplay
        and sink.state == OutputState.STREAMING
        and sink.link == LINK_NOT_CONNECTED
    )


def zombie_sinks(state: TrayState) -> tuple[SinkInfo, ...]:
    return tuple(s for s in state.sinks if is_zombie(s))


def reconnect_key(sink: SinkInfo) -> str:
    """Argument für ``airplayctl reconnect``: immer der node.name des Ausgangs, nie die Ziel-ID (Review S3: ein
    raop_sink.*-Ausgang mit zugeordnetem Ziel darf nicht auf ``airplay.<id>`` umgelenkt werden)."""
    return sink.name


def can_reconnect(sink: SinkInfo) -> bool:
    """Nur eigene ``airplay.*``-Ausgänge lassen sich einzeln neu verbinden; raop_sink.* nur anzeigen."""
    return sink.name.startswith("airplay.")


#: S3-11: Anzeige statt „streamt“, wenn der Ausgang läuft, das Gerät aber nicht verbunden ist
NOT_CONNECTED_TEXT = _("Gerät nicht verbunden")
RECONNECT_LABEL = _("Neu verbinden")
#: S3-11: ``link_reason = peer_unreachable`` (Gerät aus, TCP-Verbindung hängt noch)
UNREACHABLE_TEXT = _("Gerät nicht erreichbar (ausgeschaltet?)")
PEER_UNREACHABLE = "peer_unreachable"


def peer_unreachable(sink: SinkInfo | None) -> bool:
    return is_zombie(sink) and sink is not None and sink.link_reason == PEER_UNREACHABLE


def zombie_text(sink: SinkInfo | None) -> str:
    """Anzeige statt „streamt“: „Gerät nicht erreichbar (ausgeschaltet?)“ bzw. „Gerät nicht verbunden“."""
    return UNREACHABLE_TEXT if peer_unreachable(sink) else NOT_CONNECTED_TEXT


LEGACY_ZOMBIE_TEXT = _("{name}: Gerät nicht verbunden – „Neu einlesen“ hilft")


def give_up_text(name: str) -> str:
    return _("{name}: Gerät antwortet nicht – eingeschaltet? Neu verbinden").format(name=name)


def streams_from(graph: PwGraph) -> tuple[StreamInfo, ...]:
    """Wiedergabe-Streams (Stream/Output/Audio) mit dem Ausgang, an dem sie hängen."""
    sinks = {n.id for n in graph.nodes.values() if n.media_class == "Audio/Sink"}
    target: dict[int, int] = {}
    for out_id, in_id in graph.links:
        if in_id in sinks:
            target.setdefault(out_id, in_id)
    out: list[StreamInfo] = []
    for node in sorted(graph.nodes.values(), key=lambda n: n.id):
        if not node.media_class.startswith("Stream/Output/Audio"):
            continue
        client = graph.clients.get(node.client_id or -1, {})

        def get(key: str, p: Mapping[str, Any] = node.props, c: Mapping[str, Any] = client) -> Any:
            v = p.get(key)
            return v if v not in (None, "") else c.get(key)

        target_obj = _int(node.props.get("target.object")) if node.id not in target else None
        remembered = tuple(
            k
            for k, v in sorted(graph.stream_targets.get(node.id, {}).items())
            if v not in ("-1", "", "None", "null")
        )
        binary = get("application.process.binary")
        media = get("media.name")
        out.append(
            StreamInfo(
                node_id=node.id,
                app_name=str(get("application.name") or node.name or "?"),
                pw_state=node.state,
                sink_id=target.get(node.id, target_obj if target_obj in sinks else None),
                serial=_int(node.props.get("object.serial")),
                binary=str(binary) if binary else None,
                pid=_int(get("application.process.id")),
                media_name=str(media) if media else None,
                sec_pid=_int(client.get("pipewire.sec.pid")),
                native=client.get("client.api") != "pipewire-pulse",
                remembered=remembered,
            )
        )
    return tuple(out)


def readers_from(graph: PwGraph) -> dict[int, tuple[str, ...]]:
    """Ausgang → Programme, die seinen Monitor mitlesen (Pegelanzeigen wie pavucontrol wecken AirPlay-Ausgänge)."""
    sinks = {n.id for n in graph.nodes.values() if n.media_class == "Audio/Sink"}
    out: dict[int, list[str]] = {}
    for src, dst in graph.links:
        node = graph.nodes.get(dst)
        if src not in sinks or node is None or not node.media_class.startswith("Stream/Input"):
            continue
        client = graph.clients.get(node.client_id or -1, {})
        name = str(node.props.get("application.name") or client.get("application.name") or node.name or "?")
        if name not in out.setdefault(src, []):
            out[src].append(name)
    return {k: tuple(v) for k, v in out.items()}


# ---------------------------------------------------------------- Auswertung (rein)


def local_sink(state: TrayState) -> SinkInfo | None:
    """Lokaler Ausgang für „Laptop (lokal)“ und „Trennen“: zuletzt benutzter, aktueller Standard, eingebaute
    Soundkarte (``alsa_output.pci-…``), sonst höchste ``priority.session``."""
    local = [s for s in state.sinks if not s.airplay]
    if not local:
        return None
    if state.local_hint:
        hit = next((s for s in local if s.name == state.local_hint), None)
        if hit is not None:
            return hit
    hit = next((s for s in local if s.is_default), None)
    if hit is not None:
        return hit
    return max(local, key=lambda s: (s.name.startswith("alsa_output.pci-"), s.priority, -s.node_id))


def now_playing(state: TrayState) -> NowPlaying | None:
    """Was läuft gerade? Streng aus Sink-/Stream-Zustand (S2-17), MPRIS nur für Titel und Steuerung:

    1. ein laufender Stream auf einem AirPlay-Ausgang (Standardausgang zuerst) → streamt;
    2. sonst genau ein MPRIS-Player, der spielt oder pausiert (Chrome schließt den Stream nach Pause) →
       Pause bzw. lokal, mit seinem eigenen Stream, falls einer zugeordnet ist;
    3. sonst ein laufender Stream auf einem lokalen Ausgang → lokal (z. B. Claude-App auf dem Laptop);
    4. sonst nichts.
    """
    running = [s for s in state.streams if s.sink_id is not None and s.running]

    def on_airplay(s: StreamInfo) -> bool:
        sink = state.sink(s.sink_id)
        return sink is not None and sink.airplay

    def rank(s: StreamInfo) -> tuple[int, int]:
        sink = state.sink(s.sink_id)
        return (0 if sink is not None and sink.is_default else 1, s.node_id)

    live = sorted((s for s in running if on_airplay(s)), key=rank)
    if live:
        best = live[0]
        return NowPlaying(best, state.sink(best.sink_id), stream_player(state, best))
    active = [p for p in state.players if p.status in ("Playing", "Paused")]
    single = active[0] if len(active) == 1 else None
    own = (
        next((s for s in state.streams if s.sink_id is not None and stream_player(state, s) == single), None)
        if single is not None
        else None
    )
    own_sink = state.sink(own.sink_id) if own is not None else None
    # Player mit eigenem Stream an AirPlay (z. B. pausiert, Stream noch offen) oder Player, der spielt.
    if single is not None and ((own_sink is not None and own_sink.airplay) or single.playing):
        return NowPlaying(own, own_sink, single)
    if running:  # laufender lokaler Stream vor einem pausierten Player ohne Stream (Review S2-17)
        best = sorted(running, key=rank)[0]
        return NowPlaying(best, state.sink(best.sink_id), stream_player(state, best))
    if single is not None:
        return NowPlaying(own, own_sink, single)
    return None


def spare_paused_player(state: TrayState, np: NowPlaying | None) -> MprisPlayer | None:
    """Ein einzelner pausierter Player, der nicht „Jetzt läuft“ ist (z. B. Karte „lokal“): bleibt per ▶
    erreichbar."""
    paused = [p for p in state.players if p.status == "Paused"]
    if len(paused) == 1 and (np is None or np.player is None or np.player != paused[0]):
        return paused[0]
    return None


def stream_player(state: TrayState, stream: StreamInfo) -> MprisPlayer | None:
    """Eindeutig zugeordneter MPRIS-Player eines Streams (sonst None)."""
    owner = stream.owner_pid
    chain = state.pid_chains.get(stream.node_id) or ((owner,) if owner else ())
    return mpris.match_player(chain, stream.binary, state.players)


def active_airplay_sink(state: TrayState) -> SinkInfo | None:
    """Das AirPlay-Ziel, um das es gerade geht: Ausgang des laufenden Streams, sonst Standardausgang, sonst ein
    spielender AirPlay-Ausgang."""
    np = now_playing(state)
    if np is not None and np.stream is not None and np.sink is not None and np.sink.airplay:
        return np.sink
    d = state.default_sink
    if d is not None and d.airplay:
        return d
    return next((s for s in state.sinks if s.airplay and s.state == OutputState.STREAMING), None)


def volume_target(state: TrayState) -> SinkInfo | None:
    """Ausgang für Mausrad und Regler: nur das aktive AirPlay-Ziel (lokale Ausgänge regelt das Panel)."""
    return active_airplay_sink(state)


def _moves(state: TrayState, from_ids: set[int], dest: SinkInfo) -> tuple[Move, ...]:
    return tuple(
        Move(s.node_id, s.serial, dest.name)
        for s in state.streams
        if s.sink_id in from_ids and s.sink_id != dest.node_id and s.serial is not None
    )


def disconnect_plan(state: TrayState) -> DisconnectPlan | None:
    """Trennen: Streams des aktiven AirPlay-Ziels auf den lokalen Ausgang. None, wenn nichts zu tun ist."""
    src = active_airplay_sink(state)
    dest = local_sink(state)
    if src is None or dest is None:
        return None
    moves = _moves(state, {src.node_id}, dest)
    if not moves:
        return None
    pause: list[str] = []
    mute: list[tuple[int, int]] = []
    by_id = {s.node_id: s for s in state.streams}
    for m in moves:
        player = stream_player(state, by_id[m.stream_id])
        if player is not None:
            if player.playing and player.bus_name not in pause:
                pause.append(player.bus_name)
        else:
            mute.append((m.stream_id, m.stream_serial))
    return DisconnectPlan(src, dest, moves, tuple(pause), tuple(mute))


def select_plan(state: TrayState, key: str) -> SelectPlan | None:
    """Ziel wählen: neuer Standardausgang; alle Streams mit gemerktem Ziel (z. B. nach „Trennen“) werden
    freigegeben und folgen dem Standard."""
    sink = state.sink_by_name(key)
    if sink is None:
        return None
    release = tuple((s.node_id, k) for s in state.streams for k in s.remembered)
    return SelectPlan(sink, release)


def icon_state(state: TrayState) -> IconState:
    """Fehler (PipeWire weg, aktiver Ausgang hängt) → Warnung (Suchdienst aus, Ziel nicht erreichbar) → spielt →
    Pause → nichts aktiv. Ein hängender *anderer* Ausgang steht nur als Hinweis im Menü."""
    if state.pipewire_error is not None:
        return IconState.ERROR
    act = active_airplay_sink(state)
    if act is not None and act.state == OutputState.ERROR:
        return IconState.ERROR
    if state.service_configured and state.service_running is False:
        return IconState.WARNING
    if state.setup is not None and state.setup.failed:
        return IconState.WARNING
    if act is not None and act.label in (Label.UNREACHABLE, Label.BUSY, Label.MISSING):
        return IconState.WARNING
    if any(is_zombie(s) for s in state.sinks):  # S3-11: läuft, aber Gerät nicht verbunden – nie „streamt“
        return IconState.WARNING
    if any(s.airplay and s.state == OutputState.STREAMING for s in state.sinks):
        return IconState.STREAMING
    if act is not None and act.state == OutputState.IDLE:
        np = now_playing(state)
        if np is not None and np.sink is not None and np.sink.node_id == act.node_id:
            return IconState.PAUSED
    return IconState.IDLE


def _local_label(sink: SinkInfo) -> str:
    if sink.name.startswith("alsa_output.pci-"):
        return _("Laptop (lokal)")
    return _("{name} (lokal)").format(name=clean_text(sink.description, 40))


def _sink_label(state: TrayState, sink: SinkInfo | None) -> str:
    if sink is None:
        return "?"
    return _local_label(sink) if not sink.airplay else clean_text(sink.display)


def is_legacy_sink(sink: SinkInfo) -> bool:
    """Ausgang der alten Einrichtung (raop-discover im Haupt-PipeWire bzw. Zusatzdienst): ``raop_sink.*``."""
    return sink.name.startswith("raop_sink.")


def output_entries(state: TrayState) -> tuple[OutputEntry, ...]:
    """Auswahl „Ausgang“: alle AirPlay-Ziele (eigene airplay.* und alte raop_sink.*), dann der lokale Ausgang."""
    entries: list[OutputEntry] = []
    seen: set[int] = set()
    report = state.report
    if report is not None:
        for t in report.targets:
            sinks = [s for s in state.sinks if s.target_id == t.id]
            if t.hidden:
                default = next((s for s in sinks if s.is_default), None)
                if (
                    default is not None
                ):  # ausgeblendet, aber Standardausgang (alte Einrichtung): ehrlich zeigen
                    seen.add(default.node_id)
                    why = _("alte Einrichtung") if is_legacy_sink(default) else _("ausgeblendet")
                    label = _("{name} – {why}").format(name=clean_text(t.name), why=why)
                    entries.append(OutputEntry(default.name, label, ICON_SPEAKER, True, True, True))
                continue
            for s in sinks:
                seen.add(s.node_id)
            name = clean_text(t.name)
            if not sinks:
                entries.append(
                    OutputEntry(
                        f"target:{t.id}",
                        _("{name} – kein Ausgang").format(name=name),
                        ICON_SPEAKER,
                        False,
                        False,
                        True,
                    )
                )
                continue
            sink = next((s for s in sinks if s.is_default), sinks[0])
            bad = t.label in (Label.UNREACHABLE, Label.BUSY)
            label = (
                _("{name} – {state}").format(name=name, state=text(LABEL_TEXTS, t.label.value))
                if bad
                else _("{name} – {state}").format(
                    name=name, state=zombie_text(next(s for s in sinks if is_zombie(s)))
                )
                if any(is_zombie(s) for s in sinks)
                else name
            )
            entries.append(OutputEntry(sink.name, label, ICON_SPEAKER, sink.is_default, not bad, True))
    for s in state.sinks:
        if s.airplay and s.node_id not in seen and not s.hidden:
            entries.append(OutputEntry(s.name, clean_text(s.display), ICON_SPEAKER, s.is_default, True, True))
    loc = local_sink(state)
    if loc is not None:
        entries.append(OutputEntry(loc.name, _local_label(loc), ICON_LAPTOP, loc.is_default, True, False))
    return tuple(entries)


def _header(state: TrayState, np: NowPlaying | None) -> str:
    if state.pipewire_error is not None:
        return _("PipeWire nicht erreichbar")
    if np is None:
        return _("Nichts läuft · Ausgang: {target}").format(target=_sink_label(state, state.default_sink))
    player = np.player
    if np.stream is not None:
        app = clean_text(np.stream.app_name, 30)
    else:
        app = clean_text(player.process if player and player.process else "?", 30)
    title = clean_text(player.title, 45) if player is not None and player.title else ""
    target = _sink_label(state, np.sink)
    if peer_unreachable(np.sink):  # Gerät aus: kein Pfeil zum Gerät
        return _("{target}: {state} · {app}").format(target=target, state=UNREACHABLE_TEXT, app=app)
    if is_zombie(np.sink):  # S3-11: Ton geht ins Leere – nicht „Jetzt läuft“
        return _("{state}: {app} → {target}").format(state=NOT_CONNECTED_TEXT, app=app, target=target)
    paused = (player is not None and player.status == "Paused") or (
        np.stream is not None and not np.stream.running
    )
    head = (
        (_("Pausiert: {title} ({app})") if paused else _("Jetzt läuft: {title} ({app})")).format(
            title=title, app=app
        )
        if title
        else (_("Pausiert: {app}") if paused else _("Jetzt läuft: {app}")).format(app=app)
    )
    # Ohne Stream (Player pausiert, Stream schon geschlossen) gibt es kein Ziel – kein „→ ?“.
    return head + (f" → {target}" if np.sink is not None else "")


def _problems(state: TrayState) -> tuple[str, ...]:
    out: list[str] = []
    if state.pipewire_error is not None:
        out.append(_("PipeWire nicht erreichbar"))
    if state.setup is not None and state.setup.failed:
        out.append(state.setup.text)
    if state.service_configured and state.service_running is False:
        out.append(_("AirPlay-Suchdienst läuft nicht – „Neu einlesen“ startet ihn"))
    if any(s.airplay and s.state == OutputState.ERROR for s in state.sinks):
        out.append(_("Ein AirPlay-Ausgang hängt"))
    for z in zombie_sinks(state):  # S3-11 (aufgegebene stehen unten mit eigenem Text)
        if not can_reconnect(z):  # raop_sink.*: kein Einzel-Neuverbinden
            out.append(LEGACY_ZOMBIE_TEXT.format(name=clean_text(z.display)))
        elif reconnect_key(z) not in state.reconnect_notes:
            out.append(_("{name}: {state}").format(name=clean_text(z.display), state=zombie_text(z)))
    out.extend(state.reconnect_notes.values())
    act = active_airplay_sink(state)
    if act is not None and act.label in (Label.UNREACHABLE, Label.BUSY, Label.MISSING):
        out.append(
            _("{name}: {state}").format(
                name=clean_text(act.display), state=text(LABEL_TEXTS, act.label.value)
            )
        )
    if state.routing_note:
        out.append(state.routing_note)
    return tuple(out)


def build_menu(state: TrayState) -> MenuModel:
    """Inhalt für Textmenü und Popup (gleich für Variante A und B)."""
    np = now_playing(state)
    icon = icon_state(state)
    player = np.player if np is not None else None
    if player is None:
        player = spare_paused_player(state, np)  # ▶ für den pausierten Player bleibt erreichbar
    if player is not None:
        playing = player.playing
        play_label = _("Pause") if playing else _("Abspielen")
        play_icon = ICON_PAUSE if playing else ICON_PLAY
    else:
        play_label, play_icon = _("Pause"), ICON_PAUSE
    act = active_airplay_sink(state)
    problems = _problems(state)
    if act is not None:
        st = {
            IconState.STREAMING: _("streamt"),
            IconState.PAUSED: _("Pause"),
            IconState.WARNING: problems[0] if problems else _("Warnung"),
            IconState.ERROR: problems[0] if problems else _("Fehler"),
        }.get(icon, _("bereit"))
        if is_zombie(act):  # S3-11: das aktive Ziel selbst ist nicht verbunden
            st = zombie_text(act)
        tooltip = _("{target}: {state}").format(target=clean_text(act.display), state=st)
    elif problems:
        tooltip = problems[0]
    elif state.setup is not None:
        tooltip = state.setup.text
    else:
        tooltip = _("Kein AirPlay-Ausgang aktiv")
    setup = state.setup
    vt = volume_target(state)
    reconnect = reconnect_entries(state)
    return MenuModel(
        header=_header(state, np),
        tooltip=tooltip,
        icon=icon,
        play_label=play_label,
        play_icon=play_icon,
        play_sensitive=player is not None,
        play_bus=player.bus_name if player is not None else None,
        disconnect_label=_("Trennen"),
        disconnect_sensitive=disconnect_plan(state) is not None,
        outputs=output_entries(state),
        volume=audio.clamp_volume(vt.volume) if vt is not None and vt.volume is not None else None,
        volume_node=vt.node_id if vt is not None else None,
        problems=problems,
        setup_note=setup.text if setup is not None else None,
        setup_running=setup is not None and setup.running,
        setup_retry=setup is not None and setup.failed,
        setup_reenable=setup is not None and setup.off,
        deferred_note=deferred_text(state.deferred_devices) if state.refresh_deferred else None,
        reapply_sensitive=not state.ensure_running and state.reconnecting is None,
        reconnect=reconnect,
        reconnect_sensitive=state.reconnect_free,
        reconnect_all=(all_ := reconnect_targets(state)),
        reconnect_active=_active_reconnect(state, all_),
        silent_note=silent_note(state),
    )


# ---------------------------------------------------------------- S3-14: Verkehr (Zähldienst)


def _de(x: float, digits: int) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def short_rate(kbps: float) -> str:
    """Rate klein für die Karte „Jetzt läuft“: 1410 → „1,4 Mbit/s“, 96 → „96 kbit/s“."""
    if kbps >= 1000:
        return _("{v} Mbit/s").format(v=_de(kbps / 1000, 1))
    return _("{v} kbit/s").format(v=_de(kbps, 0))


TRAFFIC_REASONS: Mapping[str, str] = {
    "no_data": _("Zähldienst nicht installiert"),
    "stale": _("Zähldienst liefert keine neuen Werte"),
    "invalid": _("Daten des Zähldienstes unlesbar"),
    "not_own": _("kein eigener Ausgang"),
    "no_ip": _("Ziel-Adresse unbekannt"),
    "ipv6": _("nur IPv4 wird gezählt"),
    "not_counted": _("Zähldienst zählt diesen Benutzer nicht"),
    "counter_error": _("Zähldienst meldet einen Fehler"),
}
#: Gründe, bei denen nie eine Rate gezeigt wird (auch nicht „0 kbit/s“), selbst wenn ``available`` gesetzt wäre
TRAFFIC_NO_RATE = frozenset({"not_counted", "counter_error"})


def traffic_ok(tr: OutputTraffic | None) -> bool:
    """Zahlen des Zähldienstes vorhanden und verwertbar?"""
    return tr is not None and tr.available and tr.reason not in TRAFFIC_NO_RATE


def traffic_text(tr: OutputTraffic) -> tuple[str, str]:
    """Zeile der Live-Box: (Bezeichnung, Wert)."""
    if not traffic_ok(tr):
        why = TRAFFIC_REASONS.get(tr.reason or "no_data", clean_text(tr.reason or "?", 40))
        return _("Übertragungsrate"), _("nicht verfügbar ({why})").format(why=why)
    if tr.tx_kbps is None or tr.rx_pps is None:
        value = _("Messung läuft …")
    else:
        value = _("{rate} raus · Antworten {rx}/s").format(
            rate=traffic.format_rate(tr.tx_kbps), rx=_de(tr.rx_pps, 1)
        )
        value += " · " + (
            _("letzte Antwort vor {s} s").format(s=_de(tr.rx_last_s, 0))
            if tr.rx_last_s is not None
            else _("noch keine Antwort gesehen")
        )
    if tr.shared:
        value += " " + _("(gemeinsam für alle Ziele dieses Music-Assistant-Rechners)")
    if tr.receiver_silent:  # bei shared nur hier, dezent (K4: ein lebendes Ziel verdeckt ein totes)
        value += " · " + (
            _("Empfänger still (gemeinsame Adresse, nicht eindeutig)")
            if tr.shared
            else _("Empfänger antwortet nicht")
        )
    return _("Übertragung"), value


def active_rate(state: TrayState) -> str | None:
    """Rate des aktiven AirPlay-Ausgangs für die Karte „Jetzt läuft“; None = nicht gemessen."""
    act = active_airplay_sink(state)
    tr = act.traffic if act is not None else None
    if tr is None or not traffic_ok(tr) or tr.tx_kbps is None:
        return None
    return short_rate(tr.tx_kbps)


def silent_note(state: TrayState) -> str | None:
    """Herzschlag: aktiver Ausgang sendet, der Empfänger antwortet nicht (z. B. spielt er schon etwas anderes)."""
    act = active_airplay_sink(state)
    tr = act.traffic if act is not None else None
    if act is None or tr is None or not traffic_ok(tr) or not tr.receiver_silent or tr.shared:
        return None  # shared (Music Assistant): nur dezent in der LIVE-Box (K4)
    name = clean_text(act.display)
    if tr.rx_last_s is not None:
        return _("{name} antwortet seit {s} s nicht – spielt es etwas anderes? Neu verbinden").format(
            name=name, s=_de(tr.rx_last_s, 0)
        )
    return _("{name} antwortet nicht – spielt es etwas anderes? Neu verbinden").format(name=name)


def reconnect_targets(state: TrayState) -> tuple[ReconnectEntry, ...]:
    """:data:`RECONNECT_ALWAYS`: „Neu verbinden“ für jeden eigenen, angezeigten ``airplay.*``-Ausgang, der aktive
    zuerst; raop_sink.* nie. Leer, wenn abgeschaltet oder airplayctl ``reconnect`` nicht kennt."""
    if not RECONNECT_ALWAYS or not state.reconnect_supported:
        return ()
    act = active_airplay_sink(state)
    cands = sorted(
        (s for s in state.sinks if s.airplay and can_reconnect(s) and not s.hidden),
        key=lambda s: (act is None or s.node_id != act.node_id, s.node_id),
    )
    out: dict[str, ReconnectEntry] = {}
    for s in cands:
        key = reconnect_key(s)
        name = clean_text(s.display)
        running = state.reconnecting == key
        label = _("{name}: wird neu verbunden …").format(name=name) if running else name
        out.setdefault(key, ReconnectEntry(key, name, label, running))
    return tuple(out.values())


def _active_reconnect(state: TrayState, entries: Sequence[ReconnectEntry]) -> str | None:
    act = active_airplay_sink(state)
    if act is None or not can_reconnect(act):
        return None
    key = reconnect_key(act)
    return key if any(e.key == key for e in entries) else None


def reconnect_entries(state: TrayState) -> tuple[ReconnectEntry, ...]:
    """S3-11: „Neu verbinden“ für jeden Zombie-Ausgang (je Schlüssel einmal); keiner, wenn airplayctl
    ``reconnect`` nicht kennt."""
    if not state.reconnect_supported:
        return ()
    out: dict[str, ReconnectEntry] = {}
    for z in zombie_sinks(state):
        if not can_reconnect(z):
            continue
        key = reconnect_key(z)
        name = clean_text(z.display)
        running = state.reconnecting == key
        label = (_("{name}: wird neu verbunden …") if running else _("{name} neu verbinden")).format(
            name=name
        )
        out.setdefault(key, ReconnectEntry(key, name, label, running))
    return tuple(out.values())


# ---------------------------------------------------------------- S3-1: aufgeschobener Neustart, Routing


ADOPT_LABEL = _("Jetzt übernehmen (AirPlay setzt kurz aus)")
#: ``routing_failed[].reason`` → Text (Backend ``services/routing.py``)
ROUTE_REASONS: Mapping[str, str] = {
    "sink_missing": _("Ausgang nach dem Neustart nicht wieder da"),
    "no_serial": _("Stream ohne Kennung"),
    "command_failed": _("Befehl fehlgeschlagen"),
    "not_confirmed": _("nicht bestätigt"),
    "unreadable": _("PipeWire nicht lesbar"),
    "sink_not_expected": _(
        "Ausgang gibt es nach den neuen Regeln nicht mehr (ausgeblendet oder ohne eigene Regel)"
    ),
}


def _own_airplay(sink: SinkInfo) -> bool:
    return sink.airplay or sink.name.startswith(("airplay.", "raop_sink."))


def airplay_free(state: TrayState) -> bool:
    """Läuft gerade nichts über AirPlay? Kein Stream (auch pausiert) an einem ``airplay.*``/``raop_sink.*``-Ausgang
    und der Standardausgang ist kein AirPlay. PipeWire nicht lesbar bzw. keine Ausgänge bekannt → nicht frei."""
    if state.pipewire_error is not None or not state.sinks:
        return False
    default = state.default_sink
    if default is not None and _own_airplay(default):
        return False
    air = {s.node_id for s in state.sinks if _own_airplay(s)}
    return not any(st.sink_id in air for st in state.streams)


def deferred_text(names: Sequence[str]) -> str:
    if names:
        return _(
            "Neue Geräte gefunden: {names}. Sie werden übernommen, sobald nichts über AirPlay läuft."
        ).format(names=", ".join(names))
    return _("Neue Geräte gefunden. Sie werden übernommen, sobald nichts über AirPlay läuft.")


def adopt_busy_text(outputs: Sequence[str] = ()) -> str:
    """„Jetzt übernehmen“ traf auf hörbaren Ton (BusyStreaming): orange Leiste mit „Jetzt anwenden“ (S2-16)."""
    if outputs:
        return _("Übernehmen der neuen Geräte wartet, weil über {outs} Ton läuft.").format(
            outs=", ".join(outputs)
        )
    return _("Übernehmen der neuen Geräte wartet, weil gerade Ton über AirPlay läuft.")


def deferred_reason(data: Mapping[str, Any]) -> bool:
    """``ensure --json``: Neustart aufgeschoben, weil über AirPlay etwas läuft (``bridge_only`` zählt nicht)."""
    return data.get("refresh_deferred") is True and data.get("deferred_reason") == "airplay_in_use"


def new_device_names(raw: object) -> tuple[str, ...]:
    """``new_devices`` (``[{node_name, name}]``) → Anzeigenamen."""
    if not isinstance(raw, list):
        return ()
    out = [
        clean_text(str(d.get("name") or d.get("node_name")), 60)
        for d in raw
        if isinstance(d, dict) and (d.get("name") or d.get("node_name"))
    ]
    return tuple(dict.fromkeys(out))


def _sink_text(state: TrayState, node_name: str) -> str:
    sink = state.sink_by_name(node_name)
    if sink is None:
        return clean_text(node_name, 60)
    return _local_label(sink) if not sink.airplay else clean_text(sink.display, 60)


def routing_texts(
    state: TrayState, restored: object, failed: object
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``routing_restored``/``routing_failed`` → (Ereignisse „zurückgeholt“, Warnungen „nicht zurückgeholt“).
    ``action: unchanged`` (war schon richtig) erscheint nicht."""

    def what(o: Mapping[str, Any]) -> str:
        if o.get("kind") == "default":
            return _("Standardausgang")
        if o.get("app"):
            return clean_text(str(o["app"]), 40)
        return _("Stream #{serial}").format(serial=o.get("serial") or "?")

    ok: list[str] = []
    for o in restored if isinstance(restored, list) else ():
        if isinstance(o, dict) and o.get("action") == "restored":
            ok.append(
                _("Nach dem Neustart zurückgeholt: {what} → {out}").format(
                    what=what(o), out=_sink_text(state, str(o.get("node_name") or "?"))
                )
            )
    bad: list[str] = []
    for o in failed if isinstance(failed, list) else ():
        if not isinstance(o, dict):
            continue
        reason = str(o.get("reason") or "")
        why = ROUTE_REASONS.get(reason, clean_text(reason, 40) or "?")
        if reason == "command_failed" and o.get("detail"):
            why += ": " + clean_text(str(o["detail"]), 80)
        bad.append(
            _("Nach dem Neustart nicht zurückgeholt: {what} → {out} ({why})").format(
                what=what(o), out=_sink_text(state, str(o.get("node_name") or "?")), why=why
            )
        )
    return tuple(ok), tuple(bad)


def gone_texts(state: TrayState, raw: object) -> tuple[str, ...]:
    """``routing_gone`` (``[{stream_id, serial, app, node_name}]``): Stream war vor dem Neustart da, danach nicht
    mehr – nur als Ereignis."""
    out: list[str] = []
    for o in raw if isinstance(raw, list) else ():
        if not isinstance(o, dict):
            continue
        app = (
            clean_text(str(o["app"]), 40)
            if o.get("app")
            else _("Stream #{serial}").format(serial=o.get("serial") or "?")
        )
        out.append(
            _("{app} lief vorher auf {out}, gibt es nach dem Neustart nicht mehr (Programm beendet?)").format(
                app=app, out=_sink_text(state, str(o.get("node_name") or "?"))
            )
        )
    return tuple(out)


def bridge_names(state: TrayState, raw: object) -> tuple[str, ...]:
    """``bridge_hidden`` (Ziel-IDs) → Anzeigenamen aus dem Statusbericht (sonst die ID)."""
    if not isinstance(raw, list):
        return ()
    names = {str(t.id): t.name for t in (state.report.targets if state.report is not None else ())}
    return tuple(clean_text(names.get(str(tid), str(tid)), 60) for tid in raw if tid)


def _json_dict(res: CommandResult) -> dict[str, Any] | None:
    try:
        data = json.loads(res.stdout) if res.stdout.strip().startswith("{") else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- Ergebnis von airplayctl hide/show --json


def default_moved_text(applied: object) -> str | None:
    """``apply.default_moved`` ({from, to}): Backend hat den Standard auf den Laptop umgestellt (Julian)."""
    moved = applied.get("default_moved") if isinstance(applied, dict) else None
    if isinstance(moved, list):  # mehrere Umstellungen: die letzte zählt
        moved = next((m for m in reversed(moved) if isinstance(m, dict) and m.get("to")), None)
    if not isinstance(moved, dict) or not moved.get("to"):
        return None
    return _("Standardausgang auf Laptop umgestellt (vorher {old}).").format(
        old=clean_text(str(moved.get("from") or "?"), 60)
    )


@dataclass(frozen=True, slots=True)
class VisibilityOutcome:
    """Auswertung von ``airplayctl hide|show … --yes --json`` für das Fenster (nie über Textstellen).

    Erwartetes Schema (backend-entwickler, S2-9): ``written`` (bool), ``apply`` (null oder
    ``{ok, error, busy}``), ``locked`` ({id: Grund}), ``error`` (Text oder null) und der Exit-Code.
    """

    ok: bool
    written: bool
    busy: bool
    message: str | None  # Hinweis im Fenster (None = alles gut)
    #: S2-16: Anzeigenamen der Ausgänge, über die gerade Ton läuft (``apply.busy_outputs[].name``)
    busy_outputs: tuple[str, ...] = ()
    #: S2-16: warum es wartet: "busy" (hörbarer Ton, nicht angewendet) | "restart" (Neustart des Suchdienstes
    #: nötig, z. B. Entfernen fehlgeschlagen) | None (nichts wartet)
    wait: str | None = None
    #: Backend hat den Standardausgang umgestellt (``apply.default_moved``) → Hinweis/Ereignis
    note: str | None = None


def output_names(raw: object) -> tuple[str, ...]:
    """``apply.busy_outputs`` (Liste von ``{node_id, node_name, target_id, name, reason, peak, streams}``) →
    Anzeigenamen; ältere Fassungen mit bloßen Texten gehen auch."""
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            name = item.get("name") or item.get("node_name") or item.get("target_id")
        else:
            name = item
        if name:
            out.append(clean_text(str(name), 60))
    return tuple(dict.fromkeys(out))


def waiting_text(outputs: Sequence[str] = (), reason: str = "busy") -> str:
    """S2-16: sichtbarer Hinweis, wenn Aus-/Einblenden noch nicht angewendet ist (laufender Ton bzw. Neustart)."""
    if reason == "restart":
        return _("Ausblenden/Einblenden wartet auf einen Neustart des Suchdienstes.")
    if outputs:
        return _("Ausblenden/Einblenden wartet, weil über {outs} Ton läuft.").format(outs=", ".join(outputs))
    return _("Ausblenden/Einblenden wartet, weil gerade Ton über AirPlay läuft.")


@dataclass(frozen=True, slots=True)
class ApplyNowResult:
    ok: bool
    error: str | None = None
    busy_outputs: tuple[str, ...] = ()  # belegt (nur ohne --force möglich)
    not_removed: tuple[str, ...] = ()
    note: str | None = None  # Standardausgang umgestellt (``apply.default_moved``)


def _error_text(err: object) -> str | None:
    if isinstance(err, dict):
        err = err.get("message") or err.get("code")
    return clean_text(str(err), 200) if err else None


def apply_force_outcome(res: CommandResult) -> ApplyNowResult:
    """Ergebnis von ``airplayctl apply --yes [--force] [--json]`` (Schema: ``ok``, ``error`` {code, message},
    ``apply`` {busy, busy_outputs, not_removed, error …})."""
    try:
        data = json.loads(res.stdout) if res.stdout.strip().startswith("{") else None
    except ValueError:
        data = None
    if isinstance(data, dict):
        raw = data.get("apply")
        applied: dict[str, Any] = raw if isinstance(raw, dict) else {}
        outs = output_names(applied.get("busy_outputs")) if applied.get("busy") else ()
        not_removed = tuple(clean_text(str(x), 120) for x in applied.get("not_removed") or ())
        err = _error_text(data.get("error")) or _error_text(applied.get("error"))
        ok = bool(data.get("ok", res.returncode == 0)) and not err and not not_removed
        if not_removed and not err:
            err = _("Nicht entfernt: {list}").format(list="; ".join(not_removed))
        return ApplyNowResult(
            ok,
            None if ok else (err or f"Exit {res.returncode}"),
            outs,
            not_removed,
            default_moved_text(applied),
        )
    if res.ok:
        return ApplyNowResult(True)
    tail = " / ".join((res.stderr or res.stdout).strip().splitlines()[-3:]) or f"Exit {res.returncode}"
    return ApplyNowResult(False, clean_text(tail, 200))


def visibility_outcome(res: CommandResult) -> VisibilityOutcome:
    try:
        data = json.loads(res.stdout) if res.stdout.strip() else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        tail = " / ".join((res.stderr or res.stdout).strip().splitlines()[-3:]) or f"Exit {res.returncode}"
        return VisibilityOutcome(
            False, False, False, _("Anzeigen/Ausblenden fehlgeschlagen: {detail}").format(detail=tail)
        )
    written = bool(data.get("written"))
    applied = data.get("apply") if isinstance(data.get("apply"), dict) else None
    error = data.get("error")
    # deferred = ausgeblendete Ausgänge sind schon direkt entfernt, nur der Neustart kommt später: kein Warten.
    busy = bool((applied or {}).get("busy") or data.get("busy"))
    outs = output_names((applied or {}).get("busy_outputs"))
    not_removed = tuple(clean_text(str(x), 120) for x in (applied or {}).get("not_removed") or ())
    if not busy and written and applied is None and error:
        busy = True  # gespeichert, apply wegen laufendem Ton nicht gestartet (BusyStreaming)
    locked = data.get("locked") if isinstance(data.get("locked"), dict) else {}
    if busy:
        return VisibilityOutcome(False, written, True, waiting_text(outs), outs, "busy")
    if not_removed:
        return VisibilityOutcome(
            False,
            written,
            False,
            _("Ausgang nicht entfernt: {list} – „Suchdienst neu starten“ wendet es an.").format(
                list="; ".join(not_removed)
            ),
            (),
            "restart",
        )
    if applied is not None and not applied.get("ok", True):
        detail = clean_text(str(applied.get("error") or "?"), 200)
        msg = (
            _("Gespeichert, aber Anwenden fehlgeschlagen: {detail}")
            if written
            else _("Anwenden fehlgeschlagen: {detail}")
        )
        return VisibilityOutcome(False, written, False, msg.format(detail=detail))
    if locked and res.returncode != 0:
        return VisibilityOutcome(
            False,
            written,
            False,
            _("Nicht änderbar: in config.yaml bzw. per Muster ausgeblendet ({ids})").format(
                ids=", ".join(sorted(str(k) for k in locked))
            ),
        )
    if res.returncode != 0 or error:
        detail = clean_text(str(error or res.stderr.strip() or f"Exit {res.returncode}"), 200)
        return VisibilityOutcome(
            False, written, False, _("Anzeigen/Ausblenden fehlgeschlagen: {detail}").format(detail=detail)
        )
    return VisibilityOutcome(True, written, False, None, note=default_moved_text(applied))


# ---------------------------------------------------------------- S3-11: Neu verbinden


@dataclass(frozen=True, slots=True)
class ReconnectResult:
    """Ergebnis von ``airplayctl reconnect <id> --json`` (Schema: ``ok``, ``target``, ``sink``, ``before``/``after``
    {state, link}, ``waited_s``, ``error``)."""

    ok: bool
    key: str
    name: str
    error: str | None = None
    #: Exit 2 ohne JSON (argparse): ``code`` = unsupported_command (kein reconnect) bzw. unsupported_flag
    #: (kein --if-zombie)
    unsupported: bool = False
    waited_s: float | None = None
    link_after: str | None = None
    #: Code des Backends: invalid | discover_not_running | unreadable | unknown_output | not_own |
    #: command_failed | not_connected | not_zombie (ok, nichts getan) | not_supported_fallback (raop_sink.*)
    code: str | None = None
    #: Hinweis auch bei Erfolg (z. B. „verbindet beim nächsten Abspielen“)
    note: str | None = None


#: S3-11: bei diesem Code ist der Ausgang kein eigener → keine Automatik (nur bei gleicher MainPID)
RECONNECT_NO_AUTO_CODES = frozenset({"not_own"})
# ``unknown_output`` zählt als normaler Fehlversuch: der Sink kann bei gleicher MainPID während des Aufrufs
# verschwinden (mDNS entfernt ein ausgeschaltetes Gerät).


def reconnect_outcome(res: CommandResult, key: str, name: str) -> ReconnectResult:
    """Auswertung; Erfolg = ``ok`` und Exit 0 und danach nicht ``not_connected``."""
    data = _json_dict(res)
    if data is None:
        err_text = res.stderr or ""
        if res.returncode == 2 and ("invalid choice" in err_text or "unrecognized arguments" in err_text):
            command = "invalid choice" in err_text
            return ReconnectResult(
                False,
                key,
                name,
                _("airplayctl kennt „reconnect“ nicht")
                if command
                else _("airplayctl kennt „reconnect --if-zombie“ nicht"),
                unsupported=True,
                code="unsupported_command" if command else "unsupported_flag",
            )
        tail = " / ".join((res.stderr or res.stdout).strip().splitlines()[-2:]) or f"Exit {res.returncode}"
        return ReconnectResult(False, key, name, clean_text(tail, 200))
    raw_after = data.get("after")
    after: dict[str, Any] = raw_after if isinstance(raw_after, dict) else {}
    link_after = link_value(after.get("link"))
    waited = data.get("waited_s")
    waited_s = float(waited) if isinstance(waited, (int, float)) and not isinstance(waited, bool) else None
    code = str(data["code"]) if data.get("code") else None
    note = clean_text(str(data["note"]), 160) if data.get("note") else None
    # Erfolg entscheidet das Backend (es wartet bis 12 s und meldet sonst ok=false, code not_connected).
    ok = data.get("ok") is True and res.returncode == 0
    err = None
    if not ok:
        if code == "discover_not_running":
            err = _("Suchdienst läuft nicht")
        elif code == "not_connected" and not data.get("error"):
            err = _("Gerät danach weiterhin nicht verbunden")
        else:
            err = _error_text(data.get("error")) or f"Exit {res.returncode}"
    return ReconnectResult(ok, key, name, err, waited_s=waited_s, link_after=link_after, code=code, note=note)


# ---------------------------------------------------------------- Einrichtung beim Start (R-10)


def service_configured(info: UnitInfo | None, conf_exists: bool) -> bool:
    """Eingerichtet = Unit aktiv (bzw. startet gerade) oder Discover-Config vorhanden und Unit eingeschaltet
    (user oder global). LoadState/FragmentPath spielen keine Rolle (Paket-Unit unter /usr/lib/systemd/user)."""
    if info is None:
        return False
    if info.active_state in ACTIVE_UNIT_STATES:
        return True
    return conf_exists and info.unit_file_state in ENABLED_UNIT_STATES


def needs_setup(state: TrayState) -> bool:
    """Soll der Tray die Einrichtung selbst anstoßen? Nur wenn der Unit-Zustand bekannt ist, PipeWire antwortet
    und nichts eingerichtet ist (kein PipeWire-Neustart nötig, daher ohne Rückfrage)."""
    return state.service_known and state.pipewire_error is None and not state.service_configured


_ENSURE_RE = re.compile(r"[{,]ensure[,}]|^\s{2,}ensure\b", re.M)


def has_ensure(help_text: str) -> bool:
    """Kennt dieses airplayctl ``ensure``? (Unterbefehlsliste in ``airplayctl --help``)"""
    return bool(_ENSURE_RE.search(help_text))


def setup_argv(cmd: str, *, ensure: bool, json_out: bool = True) -> list[str]:
    if ensure:
        return [cmd, "ensure", *(["--json"] if json_out else [])]
    return [cmd, "install", "--yes"]


#: ``ensure --json``: Unit maskiert (``masked_by_uninstall`` = bewusst per ``airplayctl uninstall``)
MASKED_CODES = frozenset({"masked", "masked_by_uninstall"})
OFF_TEXT = _("AirPlay ist abgeschaltet (airplayctl uninstall)")
REENABLED_TEXT = _("AirPlay nach Neuinstallation wieder eingeschaltet.")


def reenable_argv(cmd: str) -> list[str]:
    """„Wieder einschalten“ nach ``airplayctl uninstall``: richtet neu ein (kein PipeWire-Neustart)."""
    return [cmd, "install", "--yes"]


def setup_status(res: CommandResult) -> SetupStatus:
    """Ergebnis von ``airplayctl ensure [--json]`` bzw. ``install --yes`` als Hinweis. JSON (ensure): ``ok``,
    ``error`` {code, message} bzw. Text, ``errors`` [Text], ``changed`` (False = war schon eingerichtet)."""
    try:
        data = json.loads(res.stdout) if res.stdout.strip().startswith("{") else None
    except ValueError:
        data = None
    if isinstance(data, dict):
        code = data.get("error", {}).get("code") if isinstance(data.get("error"), dict) else None
        if code in MASKED_CODES:
            return SetupStatus("off", OFF_TEXT)
        errs = data.get("errors")
        err = _error_text(data.get("error")) or (
            _error_text(errs[0]) if isinstance(errs, list) and errs else None
        )
        ok = res.returncode == 0 and data.get("ok", True) is not False and not err
        if ok:
            if data.get("reenabled") is True:
                return SetupStatus("done", REENABLED_TEXT)
            if data.get("changed") is False:
                return SetupStatus("done", _("AirPlay war schon eingerichtet."))
            return SetupStatus("done", _("Einrichtung fertig – der AirPlay-Suchdienst läuft."))
        return SetupStatus(
            "failed", _("Einrichtung fehlgeschlagen: {detail}").format(detail=err or f"Exit {res.returncode}")
        )
    if res.ok:
        return SetupStatus("done", _("Einrichtung fertig – der AirPlay-Suchdienst läuft."))
    tail = " / ".join((res.stderr or res.stdout).strip().splitlines()[-3:]) or f"Exit {res.returncode}"
    return SetupStatus(
        "failed", _("Einrichtung fehlgeschlagen: {detail}").format(detail=clean_text(tail, 200))
    )


# ---------------------------------------------------------------- pavucontrol

MIXER_UNIT = "pipewire-airplay-gui-mixer"
_MIXER_ENV = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "LANG",
)


def mixer_argv(path: str, env: Mapping[str, str]) -> list[str]:
    """``systemd-run --user … -- /absoluter/pfad/pavucontrol`` (Basename geprüft), keine weiteren Argumente."""
    if not os.path.isabs(path) or Path(path).name != "pavucontrol":
        raise ValueError(f"kein absoluter pavucontrol-Pfad: {path!r}")
    argv = ["systemd-run", "--user", "--quiet", "--collect", f"--unit={MIXER_UNIT}"]
    argv += [f"--setenv={k}={env[k]}" for k in _MIXER_ENV if env.get(k)]
    return [*argv, "--", path]


def mixer_active_argv() -> list[str]:
    return ["systemctl", "--user", "is-active", f"{MIXER_UNIT}.service"]


# ---------------------------------------------------------------- airplayctl finden


def find_airplayctl(env: Mapping[str, str], argv0: str | None = None) -> str | None:
    """``airplayctl`` neben dem eigenen Programm (pipx-Ordner), sonst im PATH."""
    if argv0:
        cand = Path(argv0).absolute().parent / "airplayctl"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return shutil.which("airplayctl", path=env.get("PATH"))


# ---------------------------------------------------------------- mit System


def conn_info(c: linkstate.TcpConn) -> ConnInfo:
    ip, port = c.remote
    remote = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
    return ConnInfo(remote, c.tx_queue, c.retrnsmt, c.timer == 1, c.dead)


def conns_by_output(
    report: StatusReport,
    rule_ips: Mapping[str, str],
    conns: Sequence[linkstate.TcpConn],
    main_pid: int | None,
) -> dict[str, tuple[ConnInfo, ...]]:
    """Live-Box: Verbindungen je eigenem Ausgang des Suchdienstes. Ziel-Endpunkte wie ``linkstate.annotate``
    (``endpoints_for`` mit Regel-IP, Port und Adressen aus dem Bericht); passt Port + IP oder nur die IP."""
    ports = {str(t.id): t.port for t in report.targets if t.port}
    ips = {str(t.id): [a for a in (t.address.used, *t.address.reported) if a] for t in report.targets}
    out: dict[str, tuple[ConnInfo, ...]] = {}
    for t in report.targets:
        for o in t.outputs:
            if not main_pid or o.client_pid != main_pid:
                continue
            eps = linkstate.endpoints_for(o.node_name, rule_ips=rule_ips, ports=ports, extra_ips=ips)
            hosts = {ip for ip, _p in eps}
            hit = [c for c in conns if c.remote in eps] or [c for c in conns if c.remote[0] in hosts]
            out[o.node_name] = tuple(conn_info(c) for c in hit)
    return out


def _live_tcp_conns(main_pid: int | None) -> list[linkstate.TcpConn] | None:
    """Übergang, bis das Backend eine öffentliche Funktion mit den TcpConn-Details liefert: ESTABLISHED-Verbindungen
    des Suchdienst-Prozesses selbst (nur lesend aus /proc, wie ``linkstate.connections``)."""
    if not main_pid or main_pid <= 0:
        return None
    inodes = linkstate.socket_inodes(main_pid)
    if inodes is None:
        return None
    out: list[linkstate.TcpConn] = []
    read = False
    for name in ("tcp", "tcp6"):
        try:
            text_ = (linkstate.PROC / str(int(main_pid)) / "net" / name).read_text(
                encoding="ascii", errors="replace"
            )
        except OSError:
            continue
        read = True
        out += [c for c in linkstate.parse_proc_net_tcp(text_) if c.established and c.inode in inodes]
    return out if read else None


def _live_link_reader(main_pid: int | None, pending: bool) -> linkstate.LinkContext:
    return linkstate.read_context(main_pid, pending=pending)


def live_context() -> SystemContext:
    """Echter Kontext auf dem GLib-Hauptloop (für das Tray-Programm). Braucht python3-gi."""
    from pwairplay.system.context import SystemContext

    return SystemContext.live(main_loop=True)


class TrayMonitor:
    """Liest den Tray-Zustand ein und führt Aktionen aus; alles als ``Op`` im Loop des Kontexts."""

    def __init__(self, ctx: SystemContext, *, airplayctl: str | None = None) -> None:
        self.ctx = ctx
        self.airplayctl = airplayctl
        cfg, issues = status_config(ctx.paths)
        self.cfg: Config = cfg
        self.cfg_issues: list[ConfigIssue] = issues
        self.state = TrayState()
        self._snap: Snapshot | None = None
        self._last_full = -math.inf
        self._local_hint: str | None = None
        self._pending: dict[int, tuple[float, float]] = {}
        self._busy: Op[TrayState] | None = None
        #: von „Trennen“ stumm geschaltete Streams (Stream-ID, serial); „Ausgang wählen“ schaltet sie wieder laut
        self._muted: set[tuple[int, int]] = set()
        self._full_wanted = False
        self._visible: dict[str, TargetVisibility] | None = None
        #: Ringpuffer „Letzte Ereignisse“ (Diagnose)
        self.events: deque[str] = deque(maxlen=EVENTS_MAX)
        #: Stream-ID → AirPlay-Ausgang, für den „streamt“ geloggt ist
        self._logged_streams: dict[int, int] = {}
        self._good: TrayState | None = None  # letzter Zustand mit lesbarem PipeWire
        self._recently_shown: set[str] = set()
        self._visible_error = False
        self._setup: SetupStatus | None = None
        self._setup_tried = False  # R-10: höchstens einmal pro Start automatisch
        self._setup_op: Op[SetupStatus] | None = None
        #: R-10: Ausgänge ohne eigene Regel, für die ``ensure --refresh`` schon lief (je Gerät einmal pro Start)
        self._named_tried: set[str] = set()
        self._name_op: Op[Any] | None = None
        #: S3-1: aufgeschobener Neustart (Anzeigenamen der neuen Geräte), None = nichts aufgeschoben
        self._deferred: tuple[str, ...] | None = None
        self._last_ensure = -math.inf  # letzter Aufruf von ``ensure --refresh`` (Drosselung)
        #: S3-1: wird gerufen, wenn ein Aufschub erledigt ist (GUI setzt dann ihre Belegt-Meldung zurück)
        self.on_deferred_cleared: Callable[[], None] | None = None
        self._routing_note: str | None = None
        #: laufende ändernde Aufrufe (S3-11: solange keine Automatik „Neu verbinden“)
        self._apply_op: Op[Any] | None = None
        self._vis_op: Op[Any] | None = None
        self._repair_op: Op[Any] | None = None
        #: S3-11: Neu verbinden (je Schlüssel = Ziel-ID bzw. node.name)
        self._reconnect_op: Op[ReconnectResult] | None = None
        self._reconnect_key: str | None = None
        self._reconnect_supported = True
        self._zombie_since: dict[str, float] = {}  # seit wann ununterbrochen Zombie (Loop-Zeit)
        self._last_auto: dict[str, float] = {}  # letzter automatischer Versuch
        self._auto_fails: dict[str, int] = {}  # erfolglose automatische Versuche in Folge
        self._given_up: set[str] = set()  # Automatik aus, bis ≥ 60 s connected oder Klick
        self._never_auto: set[str] = set()  # nie automatisch (not_own/unknown_output bei gleicher MainPID)
        self._auto_supported = True  # False: airplayctl ohne --if-zombie → keine Automatik (unsicher)
        self._zombie_ident: dict[str, tuple[int | None, int]] = {}  # (MainPID, Node-ID) beim Beginn
        self._connected_since: dict[str, float] = {}
        self._success_at: dict[str, float] = {}  # „Erfolg“, noch nicht 60 s bestätigt
        self._auto_times: dict[str, list[float]] = {}  # automatische Versuche der letzten Stunde
        self._reconnect_notes: dict[str, str] = {}
        #: S3-11: Verbindungszustand je Ausgang lesen (nur lesend aus /proc des Suchdienstes); None = nicht lesen
        #: (Fakes ohne echtes /proc). Tests setzen hier einen eigenen Leser ein.
        #: Aufruf: ``link_reader(main_pid, pending)``; ``pending`` = Neustart steht an (alles unknown).
        self.link_reader: Callable[[int | None, bool], linkstate.LinkContext] | None = (
            _live_link_reader if isinstance(ctx.proc, LiveProc) else None
        )
        #: Diagnose „Live“: TCP-Details des Suchdienstes lesen; None = nicht lesen (Fakes)
        self.tcp_reader: Callable[[int | None], Sequence[linkstate.TcpConn] | None] | None = (
            _live_tcp_conns if isinstance(ctx.proc, LiveProc) else None
        )
        #: S3-14: Verkehrszähler (root-Zähldienst, Datei ohne root lesbar); None = nicht lesen (Fakes)
        self.traffic_reader: Callable[[], traffic.ReadResult] | None = (
            traffic.read_sample if isinstance(ctx.proc, LiveProc) else None
        )
        self.traffic_tracker = traffic.TrafficTracker()
        self._sig: dict[str, tuple[str, str | None, str | None]] = {}
        self._changed_at: dict[str, str] = {}

    # -- Einlesen
    def refresh(self, *, full: bool = False) -> Op[TrayState]:
        """Zustand neu einlesen. Läuft schon ein Durchgang, kommt dessen Op zurück (ein voller wird nachgeholt)."""
        if self._busy is not None and not self._busy.done():
            self._full_wanted = self._full_wanted or full
            return self._busy
        full = full or self._full_wanted
        self._full_wanted = False
        op = spawn(self._refresh_flow(full), self.ctx.loop)
        self._busy = op
        return op

    def _refresh_flow(self, full: bool) -> Generator[Op[Any], Any, TrayState]:
        ctx = self.ctx
        now = ctx.loop.now()
        snap = self._snap
        computed_full = full or snap is None or now - self._last_full >= FULL_REFRESH_S
        if computed_full or snap is None:
            # Config bei jedem vollen Einlesen neu laden (geändert seit dem Start?, Review S3).
            self.cfg, self.cfg_issues = status_config(ctx.paths)
            known = program_state.load(ctx.paths).targets
            snap = yield collect_snapshot(
                ctx, self.cfg, known=known, config_issues=self.cfg_issues, timeout=4.0
            )
            self._last_full = now
        else:
            try:
                graph = yield read_graph(ctx)
                snap = replace(snap, graph=graph, pipewire_error=None, now=ctx.clock())
            except PipeWireUnavailable as exc:
                snap = replace(snap, graph=None, pipewire_error=str(exc), now=ctx.clock())
        self._snap = snap
        report = report_from_snapshot(snap, self.cfg)
        players_op, unit_op = yield gather(
            settle(mpris.list_players(ctx)), settle(ctx.runner.run(show_argv(), timeout=SHOW_TIMEOUT_S))
        )
        players: tuple[MprisPlayer, ...] = ()
        if players_op.exception() is None:
            players = tuple(players_op.result())
        loaded, running = False, None
        info: UnitInfo | None = None
        if unit_op.exception() is None and unit_op.result().ok:
            info = parse_show(unit_op.result().stdout)
            loaded = info.loaded
            running = info.active if loaded else None
        configured = service_configured(info, ctx.paths.discover_conf.is_file())
        conns: dict[str, tuple[ConnInfo, ...]] = {}
        conns_known = False
        rule_ips: Mapping[str, str] = {}
        if self.link_reader is not None and snap.graph is not None:
            # S3-11: ``link`` je eigenem Ausgang bei jedem Takt frisch (Zombie-Erkennung, Gnadenfrist)
            main_pid = info.main_pid if info is not None and info.active else None
            with contextlib.suppress(OSError, ValueError, PwairplayError):  # sonst unknown: wie bisher
                # Neustart des Suchdienstes steht an → Config auf der Platte passt nicht: alles unknown (wie status)
                pending = bool(main_pid) and hide_now.apply_pending(ctx, main_pid)
                lctx = self.link_reader(main_pid, pending)
                rule_ips = lctx.rule_ips
                report = linkstate.annotate(report, lctx)
                if self.tcp_reader is not None and not pending:
                    raw = self.tcp_reader(main_pid)
                    if raw is not None:
                        conns = conns_by_output(report, lctx.rule_ips, raw, main_pid)
                        conns_known = True
        if self.traffic_reader is not None and snap.graph is not None:
            # S3-14: Rate und Antworten des Empfängers; fehlt die Datei (pipx, kein root-Teil): nur „nicht verfügbar“
            with contextlib.suppress(OSError, ValueError, PwairplayError):
                self.traffic_tracker.observe(self.traffic_reader())
                # Zeitbasis des Stands: mit ``mono`` (Zähldienst ab 0.1.4) CLOCK_BOOTTIME über tracker.now(),
                # nur ohne ``mono`` die Uhrzeit. Sonst gilt jeder echte Stand als „stale“ (Live 13.12.).
                cur = self.traffic_tracker.cur
                report = traffic.annotate(
                    report,
                    self.traffic_tracker,
                    rule_ips=rule_ips,
                    main_pid=info.main_pid if info is not None and info.active else None,
                    now=None if cur is not None and cur.mono is not None else ctx.clock().timestamp(),
                )
        graph = snap.graph or PwGraph()
        sinks = sinks_from(graph, report)
        sinks = self._with_pending(sinks, ctx.loop.now())
        streams = streams_from(graph)
        default = next((s for s in sinks if s.is_default), None)
        if default is not None and not default.airplay:
            self._local_hint = default.name
        chains = {s.node_id: ancestors(ctx.proc, s.owner_pid) for s in streams if s.owner_pid}
        if computed_full or self._visible is None:
            # Nur beim vollen Einlesen (liest config.yaml/settings.yaml), nicht bei jedem 5-s-Takt.
            try:
                self._visible = {v.id: v for v in vis.visibility(ctx, report.targets)}
                self._visible_error = False
            except PwairplayError:
                # config.yaml/settings.yaml fehlerhaft: Häkchen werden im Fenster gesperrt (locked="invalid").
                self._visible, self._visible_error = {}, True
        new_state = TrayState(
            hide_patterns=tuple(self.cfg.rules.hide),
            hide_ids=tuple(self.cfg.rules.hide_ids),
            visibility=self._visible,
            visibility_error=self._visible_error,
            readers=readers_from(graph),
            sinks=sinks,
            streams=streams,
            players=players,
            pid_chains=chains,
            report=report,
            service_loaded=loaded,
            service_running=running,
            service_configured=configured,
            service_known=info is not None,
            unmapped=tuple(unmapped_outputs(graph)) if snap.graph is not None else (),
            pipewire_error=snap.pipewire_error,
            local_hint=self._local_hint,
            discover_pid=info.main_pid if info is not None and info.active else None,
            conns=conns,
            conns_known=conns_known,
            changed_at=self._note_changes(sinks),
        )
        self._diff_events(self.state, new_state)
        self._track_links(new_state, ctx.loop.now())
        with_output = {str(s.target_id) for s in new_state.sinks if s.target_id is not None}
        self._recently_shown -= with_output  # Ausgang ist da → nicht mehr ausstehend
        self.state = replace(
            new_state,
            events=tuple(self.events),
            recently_shown=frozenset(self._recently_shown),
            setup=self._setup,
            refresh_deferred=self._deferred is not None,
            deferred_devices=self._deferred or (),
            routing_note=self._routing_note,
            ensure_running=self.ensure_running,
            **self._reconnect_fields(),
        )
        return self.state

    def _note_changes(self, sinks: Sequence[SinkInfo]) -> dict[str, str]:
        """Live-Box: Uhrzeit der letzten Änderung von Zustand, ``link`` oder ``link_reason`` je AirPlay-Ausgang (erste
        Beobachtung zählt mit)."""
        stamp = self.ctx.clock().strftime("%H:%M:%S")
        for s in sinks:
            if not s.airplay:
                continue
            sig = (s.pw_state, s.link, s.link_reason)
            if self._sig.get(s.name) != sig:
                self._sig[s.name] = sig
                self._changed_at[s.name] = stamp
        return dict(self._changed_at)

    def _with_pending(self, sinks: Sequence[SinkInfo], now: float) -> tuple[SinkInfo, ...]:
        self._pending = {k: v for k, v in self._pending.items() if now - v[1] < PENDING_VOLUME_S}
        return tuple(
            replace(s, volume=self._pending[s.node_id][0]) if s.node_id in self._pending else s for s in sinks
        )

    def _remember_volume(self, node_id: int, value: float) -> None:
        self._pending[node_id] = (value, self.ctx.loop.now())
        self.state = replace(self.state, sinks=self._with_pending(self.state.sinks, self.ctx.loop.now()))

    # -- Aktionen
    def play_pause(self, bus_name: str) -> Op[None]:
        return mpris.play_pause(self.ctx, bus_name)

    def select_output(self, key: str) -> Op[list[str]]:
        """Ziel wählen: Standardausgang setzen, laufende Streams mitnehmen. Ergebnis: Fehlertexte."""
        plan = select_plan(self.state, key)
        if plan is None:
            return Op.failed(PwairplayError(_("Ausgang {name} gibt es nicht mehr").format(name=key)))

        present = {s.node_id: s.serial for s in self.state.streams}
        unmute = [(sid, ser) for sid, ser in self._muted if present.get(sid) == ser]

        def flow() -> Generator[Op[Any], Any, list[str]]:
            yield audio.set_default(self.ctx, plan.sink.node_id)
            errors: list[str] = yield audio.release_targets(self.ctx, plan.release)
            errors += yield audio.set_mute(self.ctx, [ser for _sid, ser in unmute], False)
            self._muted.clear()
            if not errors and self._routing_note is not None:  # von Hand neu gewählt: Warnung erledigt
                self._routing_note = None
                self._publish()
            return errors

        return spawn(flow(), self.ctx.loop)

    def disconnect(self) -> Op[list[str]]:
        """Trennen (Konzept 5): eindeutige Player pausieren, Streams auf den lokalen Ausgang verschieben, Streams
        ohne eindeutigen Player stumm schalten. Der Standardausgang bleibt.

        Bewusste Abweichung von „nur jetzt“ (ADR-0004): ``pactl move-sink-input`` lässt WirePlumber das lokale
        Ziel für dieses Programm merken; das nächste „Ausgang wählen“ gibt es wieder frei.
        """
        plan = disconnect_plan(self.state)
        if plan is None:
            return Op.resolved([])

        def flow() -> Generator[Op[Any], Any, list[str]]:
            errors: list[str] = []
            for bus in plan.pause:
                try:
                    yield mpris.pause(self.ctx, bus)
                except PwairplayError as exc:
                    errors.append(f"{bus}: {exc}")
            errors += yield audio.move_streams(self.ctx, plan.moves)
            errors += yield audio.set_mute(self.ctx, [ser for _sid, ser in plan.mute], True)
            self._muted.update(plan.mute)
            return errors

        return spawn(flow(), self.ctx.loop)

    def change_volume(self, steps: int) -> Op[CommandResult] | None:
        """Mausrad: ±5 % je Raste, Deckel 100 %. None, wenn kein Ausgang da ist."""
        sink = volume_target(self.state)
        if sink is None or steps == 0:
            return None
        new = audio.step_volume(sink.volume, steps)
        self._remember_volume(sink.node_id, new)
        return audio.set_volume(self.ctx, sink.node_id, new)

    def set_volume(self, node_id: int, value: float) -> Op[CommandResult]:
        new = audio.clamp_volume(value)
        self._remember_volume(node_id, new)
        return audio.set_volume(self.ctx, node_id, new)

    def reapply(self) -> Op[ApplyNowResult]:
        """„Neu einlesen“: ``airplayctl apply --yes --json`` (eigener Suchdienst, nie das Haupt-PipeWire); kennt ein
        älteres airplayctl ``--json`` nicht (Exit 2), wird mit ``--quiet`` wiederholt. Brücken und Routing nach dem
        Neustart wie bei :meth:`apply_now`; Erfolg erledigt einen aufgeschobenen Neustart (S3-1)."""
        cmd = self.airplayctl
        if not cmd:
            return Op.failed(PwairplayError(_("airplayctl nicht gefunden")))

        def flow() -> Generator[Op[Any], Any, ApplyNowResult]:
            res: CommandResult = yield self.ctx.runner.run(
                [cmd, "apply", "--yes", "--json"], timeout=APPLY_TIMEOUT_S
            )
            if res.returncode == 2 and "--json" in res.stderr:
                res = yield self.ctx.runner.run([cmd, "apply", "--yes", "--quiet"], timeout=APPLY_TIMEOUT_S)
            out = apply_force_outcome(res)
            self.note_apply_output(res)
            if out.ok:
                self.clear_deferred(_("neue Geräte übernommen (Neu einlesen)"))
            return out

        return self._track_action("_apply_op", spawn(flow(), self.ctx.loop))

    def mark_shown(self, ids: Sequence[str]) -> None:
        """S2-16: diese Ziele wurden eingeblendet; bis ihr Ausgang da ist, gilt das als ausstehend."""
        self._recently_shown |= set(ids)
        self.state = replace(self.state, recently_shown=frozenset(self._recently_shown))

    def apply_now(self, *, force: bool) -> Op[ApplyNowResult]:
        """S2-16: ausstehendes Aus-/Einblenden anwenden: ``airplayctl apply --yes [--force] --json``
        („Jetzt anwenden (Ton setzt kurz aus)“ = mit ``--force``, „Suchdienst neu starten“ = ohne). Kennt ein
        älteres airplayctl ``--json`` noch nicht (Exit 2), wird ohne ``--json`` wiederholt."""
        cmd = self.airplayctl
        if not cmd:
            return Op.failed(PwairplayError(_("airplayctl nicht gefunden")))
        base = [cmd, "apply", "--yes", *(["--force"] if force else [])]

        def flow() -> Generator[Op[Any], Any, ApplyNowResult]:
            res: CommandResult = yield self.ctx.runner.run([*base, "--json"], timeout=APPLY_TIMEOUT_S)
            if res.returncode == 2 and "--json" in res.stderr:
                res = yield self.ctx.runner.run([*base, "--quiet"], timeout=APPLY_TIMEOUT_S)
            out = apply_force_outcome(res)
            self.log_event(
                "apply",
                _("Jetzt angewendet – ok")
                if out.ok
                else _("Anwenden fehlgeschlagen: {e}").format(e=out.error),
            )
            self.note_apply_output(res)
            if out.ok and self._deferred is not None:
                self.clear_deferred(_("neue Geräte übernommen"))
            return out

        return self._track_action("_apply_op", spawn(flow(), self.ctx.loop))

    def apply_force(self) -> Op[ApplyNowResult]:
        return self.apply_now(force=True)

    def change_visibility(self, args: Sequence[str]) -> Op[CommandResult]:
        """Ziele aus-/einblenden (S2-9) als Prozess: ``airplayctl hide|show … --yes`` (speichert in settings.yaml,
        danach apply = nur der eigene Suchdienst). Nicht im GTK-Loop rechnen."""
        if not self.airplayctl:
            return Op.failed(PwairplayError(_("airplayctl nicht gefunden")))
        if not args or args[0] not in ("hide", "show"):
            return Op.failed(PwairplayError("hide/show erwartet"))
        return self._track_action(
            "_vis_op",
            self.ctx.runner.run([self.airplayctl, *args, "--yes", "--json"], timeout=APPLY_TIMEOUT_S),
        )

    # (Auswertung des Ergebnisses: :func:`visibility_outcome`)

    # -- Einrichtung beim Start (R-10)
    def _set_setup(self, status: SetupStatus | None) -> None:
        self._setup = status
        self.state = replace(self.state, setup=status)

    def auto_setup(self) -> Op[SetupStatus] | None:
        """Nach dem Einlesen: ist nichts eingerichtet, die Einrichtung **einmal pro Start** selbst anstoßen (ohne
        Rückfrage, kein PipeWire-Neustart). None = nichts zu tun bzw. schon versucht."""
        if self._setup_tried or not needs_setup(self.state):
            return None
        return self.run_setup(auto=True)

    def run_setup(self, *, auto: bool = False) -> Op[SetupStatus]:
        """Einrichtung als Prozess: ``airplayctl ensure --json``, wenn dieses airplayctl ``ensure`` kennt (laut
        ``--help``), sonst ``airplayctl install --yes``. Läuft schon eine, kommt deren Op zurück."""
        if self._setup_op is not None and not self._setup_op.done():
            return self._setup_op
        self._setup_tried = True
        cmd = self.airplayctl
        if not cmd:
            status = SetupStatus(
                "failed",
                _("Einrichtung fehlgeschlagen: {detail}").format(detail=_("airplayctl nicht gefunden")),
            )
            self._set_setup(status)
            self.log_event(_("einrichtung"), status.text)
            return Op.resolved(status)
        self._set_setup(
            SetupStatus("running", _("AirPlay wird eingerichtet … (kein Neustart von PipeWire nötig)"))
        )

        def flow() -> Generator[Op[Any], Any, SetupStatus]:
            ensure = False
            try:
                helped: CommandResult = yield self.ctx.runner.run([cmd, "--help"], timeout=HELP_TIMEOUT_S)
                ensure = helped.ok and has_ensure(helped.stdout)
            except PwairplayError:
                ensure = False
            argv = setup_argv(cmd, ensure=ensure)
            self.log_event(
                _("einrichtung"),
                (_("automatisch gestartet: {cmd}") if auto else _("gestartet: {cmd}")).format(
                    cmd=" ".join(["airplayctl", *argv[1:]])
                ),
            )
            try:
                res: CommandResult = yield self.ctx.runner.run(argv, timeout=SETUP_TIMEOUT_S)
                if ensure and res.returncode == 2 and "--json" in res.stderr:
                    res = yield self.ctx.runner.run(
                        setup_argv(cmd, ensure=True, json_out=False), timeout=SETUP_TIMEOUT_S
                    )
                status = setup_status(res)
            except PwairplayError as exc:
                status = SetupStatus(
                    "failed",
                    _("Einrichtung fehlgeschlagen: {detail}").format(detail=clean_text(str(exc), 200)),
                )
            self._set_setup(status)
            self.log_event(_("einrichtung"), status.text)
            if status.text == REENABLED_TEXT:
                self.log_event(_("einrichtung"), _("nach Neuinstallation wieder eingeschaltet"))
            return status

        op = spawn(flow(), self.ctx.loop)
        self._setup_op = op
        return op

    def reenable(self) -> Op[SetupStatus]:
        """Knopf „Wieder einschalten“ (nur auf Klick): ``airplayctl install --yes`` über den Runner, Ergebnis ins
        Ereignis-Log. Läuft schon eine Einrichtung, kommt deren Op zurück."""
        if self._setup_op is not None and not self._setup_op.done():
            return self._setup_op
        cmd = self.airplayctl
        if not cmd:
            status = SetupStatus(
                "failed",
                _("Einschalten fehlgeschlagen: {detail}").format(detail=_("airplayctl nicht gefunden")),
            )
            self._set_setup(status)
            self.log_event(_("einrichtung"), status.text)
            return Op.resolved(status)
        self._set_setup(SetupStatus("running", _("AirPlay wird wieder eingeschaltet …")))
        self.log_event(_("einrichtung"), _("wieder einschalten: airplayctl install --yes"))

        def flow() -> Generator[Op[Any], Any, SetupStatus]:
            try:
                res: CommandResult = yield self.ctx.runner.run(reenable_argv(cmd), timeout=SETUP_TIMEOUT_S)
                if res.ok:
                    status = SetupStatus("done", _("AirPlay ist wieder eingeschaltet."))
                else:
                    tail = (
                        " / ".join((res.stderr or res.stdout).strip().splitlines()[-3:])
                        or f"Exit {res.returncode}"
                    )
                    status = SetupStatus(
                        "failed",
                        _("Einschalten fehlgeschlagen: {detail}").format(detail=clean_text(tail, 200)),
                    )
            except PwairplayError as exc:
                status = SetupStatus(
                    "failed",
                    _("Einschalten fehlgeschlagen: {detail}").format(detail=clean_text(str(exc), 200)),
                )
            self._set_setup(status)
            self.log_event(_("einrichtung"), status.text)
            return status

        op = spawn(flow(), self.ctx.loop)
        self._setup_op = op
        return op

    # -- Mikro/Ton reparieren, Notfall-Neustart (nur als airplayctl-Prozess, Ablauf in monitor/repair.py)
    def repair_plan(self) -> Op[RepairReport]:
        """``airplayctl repair --json``: nur Plan, ändert nichts."""
        return self._repair(execute=False)

    def repair_run(self) -> Op[RepairReport]:
        """``airplayctl repair --yes --json``: erst nach Bestätigung im Dialog (``RepairFlow``)."""
        return self._repair(execute=True)

    def _repair(self, *, execute: bool) -> Op[RepairReport]:
        cmd = self.airplayctl
        if not cmd:
            return Op.failed(PwairplayError(_("airplayctl nicht gefunden")))
        if execute:
            self.log_event(_("reparatur"), _("gestartet: airplayctl repair --yes"))

        def flow() -> Generator[Op[Any], Any, RepairReport]:
            res: CommandResult = yield self.ctx.runner.run(
                repair.repair_argv(cmd, execute=execute), timeout=repair.REPAIR_TIMEOUT_S
            )
            rep = repair.parse_repair(res)
            if execute:
                self.log_event(_("reparatur"), repair.outcome_event(repair.repair_result(rep)))
            elif rep.unsupported:
                self.log_event(_("reparatur"), repair.UNSUPPORTED)
            return rep

        op = spawn(flow(), self.ctx.loop)
        return self._track_action("_repair_op", op) if execute else op

    def restart_audio(self) -> Op[RestartReport]:
        """Notfall-Neustart als airplayctl-Prozess; nur aus ``RepairFlow`` nach der Rückfrage mit Warnung."""
        cmd = self.airplayctl
        if not cmd:
            return Op.failed(PwairplayError(_("airplayctl nicht gefunden")))
        self.log_event(_("neustart"), _("PipeWire-Neustart bestätigt und gestartet"))

        def flow() -> Generator[Op[Any], Any, RestartReport]:
            res: CommandResult = yield self.ctx.runner.run(
                repair.restart_argv(cmd), timeout=repair.RESTART_TIMEOUT_S
            )
            rep = repair.parse_restart(res)
            self.log_event(_("neustart"), repair.outcome_event(repair.restart_result(rep)))
            return rep

        return self._track_action("_repair_op", spawn(flow(), self.ctx.loop))

    def auto_name_new(self) -> Op[tuple[str, ...]] | None:
        """Neue Geräte über die Auffangregel (``airplay.managed`` ohne ``airplay.<id>``) bekommen einen eigenen,
        benannten Ausgang: **je Gerät einmal pro Start** ``airplayctl ensure --refresh --json``. Läuft gerade etwas
        über AirPlay, schiebt das Backend den Neustart auf (S3-1, ``refresh_deferred``) → blaue Leiste, Nachholen
        über :meth:`retry_deferred`. Ergebnis: die benannten Ausgänge (node.name)."""
        st = self.state
        cmd = self.airplayctl
        new = tuple(n for n in st.unmapped if n not in self._named_tried)
        if not new or not cmd or not self._may_ensure():
            return None
        self._named_tried.update(new)
        labels = {n: clean_text(s.display if (s := st.sink_by_name(n)) else n) for n in new}

        def flow() -> Generator[Op[Any], Any, tuple[str, ...]]:
            got = yield from self._ensure_refresh(cmd, _("Neues Gerät benennen: {e}"))
            if got is None:
                return ()
            res, data = got
            left = {str(x) for x in data.get("unmapped_outputs") or ()}
            named = tuple(n for n in new if n not in left) if data.get("refreshed") else ()
            for n in named:
                self.log_event(_("gefunden"), _("neues Gerät {name} benannt").format(name=labels[n]))
            rest = [labels[n] for n in new if n not in named]
            if rest:
                why = _error_text(data.get("error")) or next(
                    (clean_text(str(h), 160) for h in data.get("hints") or ()), None
                )
                self.log_event(
                    _("gefunden"),
                    _("neues Gerät {name} noch nicht benannt: {why}").format(
                        name=", ".join(rest), why=why or f"Exit {res.returncode}"
                    ),
                )
            self._note_ensure(data, fallback=tuple(rest))
            return named

        return self._track_ensure(spawn(flow(), self.ctx.loop))

    def retry_deferred(self) -> Op[bool] | None:
        """S3-1: aufgeschobenen Neustart in Ruhe nachholen. Nach jedem Einlesen aufrufen: steht ein Aufschub aus und
        ist AirPlay jetzt frei (:func:`airplay_free`), einmal ``ensure --refresh --json``. Höchstens alle
        :data:`DEFERRED_RETRY_S` Sekunden seit dem letzten ``ensure --refresh`` (schiebt das Backend erneut auf,
        frühestens nach weiteren 60 s; das ist der Schutz gegen Schleifen). ``_named_tried`` spielt keine Rolle.
        Ergebnis: True = übernommen; None = nichts zu tun."""
        cmd = self.airplayctl
        if (
            self._deferred is None
            or not airplay_free(self.state)
            or not cmd
            or not self._may_ensure()
            or self.ctx.loop.now() - self._last_ensure < DEFERRED_RETRY_S
        ):
            return None
        self.log_event(_("aufschub"), _("AirPlay ist frei – aufgeschobener Neustart wird nachgeholt"))

        def flow() -> Generator[Op[Any], Any, bool]:
            got = yield from self._ensure_refresh(cmd, _("Nachholen fehlgeschlagen: {e}"))
            if got is None:
                return False
            self._note_ensure(got[1])
            return self._deferred is None

        return self._track_ensure(spawn(flow(), self.ctx.loop))

    # -- S3-11: Zombie-Ausgang neu verbinden
    @property
    def reconnecting(self) -> str | None:
        """Schlüssel des Ausgangs, der gerade neu verbunden wird (None = keiner)."""
        op = self._reconnect_op
        return self._reconnect_key if op is not None and not op.done() else None

    @property
    def actions_running(self) -> bool:
        """Läuft gerade apply, ensure (Einrichtung, Benennen, Nachholen), repair/Neustart oder hide/show?"""
        return any(
            op is not None and not op.done()
            for op in (self._apply_op, self._vis_op, self._repair_op, self._name_op, self._setup_op)
        )

    def _track_action(self, attr: str, op: Op[Any]) -> Op[Any]:
        setattr(self, attr, op)
        self._publish()
        op.add_done(lambda _o: self._publish())
        return op

    def _reconnect_fields(self) -> dict[str, Any]:
        return {
            "reconnecting": self.reconnecting,
            "reconnect_free": self._may_reconnect(),
            "reconnect_supported": self._reconnect_supported,
            "reconnect_notes": dict(self._reconnect_notes),
        }

    def _may_reconnect(self) -> bool:
        return (
            bool(self.airplayctl)
            and self._reconnect_supported
            and self.state.pipewire_error is None
            and self.reconnecting is None
            and not self.actions_running
        )

    def _key_name(self, key: str) -> str:
        sink = next((s for s in self.state.sinks if s.airplay and reconnect_key(s) == key), None)
        return clean_text(sink.display) if sink is not None else clean_text(key)

    def _track_links(self, state: TrayState, now: float) -> None:
        """Zombie-Zeiten fortschreiben (nur ``airplay.*``): seit wann ununterbrochen Zombie, neu bei Wechsel von
        MainPID oder Node-ID (S5). ``connected`` ≥ :data:`RECONNECT_CONFIRM_S` am Stück bestätigt einen Erfolg und
        setzt Fehlversuche/Aufgeben zurück; ein Zombie bis :data:`RECONNECT_RELAPSE_S` nach einem „Erfolg“ zählt als
        Fehlversuch (S1). PipeWire nicht lesbar → nichts ändern."""
        if state.pipewire_error is not None:
            return
        present: set[str] = set()
        zombies: set[str] = set()
        for s in state.sinks:
            if not s.airplay:
                continue
            key = reconnect_key(s)
            present.add(key)
            if s.link == LINK_CONNECTED:
                if now - self._connected_since.setdefault(key, now) >= RECONNECT_CONFIRM_S:
                    self._confirm_connected(key)
            else:
                self._connected_since.pop(key, None)
            succ = self._success_at.get(key)
            if succ is not None and now - succ > RECONNECT_RELAPSE_S:
                del self._success_at[key]
            if not (is_zombie(s) and can_reconnect(s)):
                continue
            zombies.add(key)
            ident = (state.discover_pid, s.node_id)
            if self._zombie_ident.get(key) != ident:
                self._zombie_ident[key] = ident
                self._zombie_since[key] = now
            if self._success_at.pop(key, None) is not None:
                name = clean_text(s.display)
                self.log_event(
                    _("verbinden"),
                    _(
                        "{name}: Verbindung nach dem Neuverbinden wieder verloren – zählt als Fehlversuch"
                    ).format(name=name),
                )
                self._count_fail(key, name)
        for key in list(self._zombie_since):
            if key not in zombies:
                del self._zombie_since[key]
                self._zombie_ident.pop(key, None)
        for key in list(self._reconnect_notes):
            if key not in present:  # Ausgang weg: Warnung erledigt
                del self._reconnect_notes[key]

    def _confirm_connected(self, key: str) -> None:
        self._auto_fails.pop(key, None)
        self._given_up.discard(key)
        self._never_auto.discard(key)
        self._reconnect_notes.pop(key, None)
        self._success_at.pop(key, None)

    def _count_fail(self, key: str, name: str) -> None:
        fails = self._auto_fails.get(key, 0) + 1
        self._auto_fails[key] = fails
        if fails >= RECONNECT_MAX_FAILS and key not in self._given_up:
            self._given_up.add(key)
            self._reconnect_notes[key] = give_up_text(name)
            self.log_event(
                _("verbinden"),
                _("{name}: nach {n} Versuchen keine Automatik mehr – „Neu verbinden“ von Hand").format(
                    name=name, n=fails
                ),
            )

    def reconnect(self, key: str) -> Op[ReconnectResult] | None:
        """Knopf „Neu verbinden“ (nur auf Klick): ``airplayctl reconnect <sink.name> --json`` (ohne --if-zombie).
        Setzt Fehlversuche und Aufgeben der Automatik zurück. None = gerade nicht möglich (läuft schon ein
        reconnect, apply, ensure, repair oder hide/show) bzw. kein eigener ``airplay.*``-Ausgang."""
        if not self._may_reconnect() or not key.startswith("airplay."):
            return None
        self._auto_fails.pop(key, None)
        self._given_up.discard(key)
        self._never_auto.discard(key)
        self._reconnect_notes.pop(key, None)
        self.log_event(_("verbinden"), _("Neu verbinden: {name}").format(name=self._key_name(key)))
        return self._run_reconnect(key, auto=False)

    def auto_reconnect(self) -> Op[ReconnectResult] | None:
        """Nach jedem Einlesen aufrufen: ist ein ``airplay.*``-Ausgang seit mindestens :data:`ZOMBIE_GRACE_S`
        ununterbrochen Zombie, einmal ``reconnect <sink.name> --if-zombie`` – höchstens alle
        :data:`RECONNECT_THROTTLE_S` und :data:`RECONNECT_HOURLY_MAX`-mal je Stunde und Ausgang, nach
        :data:`RECONNECT_MAX_FAILS` Fehlschlägen in Folge nicht mehr (bis ≥ 60 s ``connected`` oder Klick). Nie
        parallel zu einem anderen reconnect, apply, ensure oder repair. None = nichts zu tun."""
        now = self.ctx.loop.now()
        self._track_links(self.state, now)
        self._publish()  # Warnungen (bestätigt, Rückfall) sofort sichtbar
        if not self._auto_supported or not self._may_reconnect():
            return None
        for key, since in sorted(self._zombie_since.items()):
            if key in self._given_up or key in self._never_auto or now - since < ZOMBIE_GRACE_S:
                continue
            if now - self._last_auto.get(key, -math.inf) < RECONNECT_THROTTLE_S:
                continue
            recent = [t for t in self._auto_times.get(key, ()) if now - t < RECONNECT_HOUR_S]
            self._auto_times[key] = recent
            if len(recent) >= RECONNECT_HOURLY_MAX:
                continue
            recent.append(now)
            self._last_auto[key] = now
            n = self._auto_fails.get(key, 0) + 1
            self.log_event(
                _("verbinden"),
                _("automatisch: {name} seit {s} s nicht verbunden – Versuch {n} von {m}").format(
                    name=self._key_name(key), s=int(now - since), n=n, m=RECONNECT_MAX_FAILS
                ),
            )
            return self._run_reconnect(key, auto=True)
        return None

    def _read_main_pid(self) -> Generator[Op[Any], Any, int | None]:
        """MainPID des Suchdienstes (nur lesend, ``systemctl --user show``); None = läuft nicht/unbekannt."""
        try:
            res: CommandResult = yield self.ctx.runner.run(show_argv(), timeout=SHOW_TIMEOUT_S)
        except PwairplayError:
            return None
        if not res.ok:
            return None
        info = parse_show(res.stdout)
        return info.main_pid if info.active else None

    def _run_reconnect(self, key: str, *, auto: bool) -> Op[ReconnectResult]:
        """Einziger Ort mit ``airplayctl reconnect`` (ohne --yes/--force, nie apply). Die Automatik immer mit
        ``--if-zombie`` (das Backend prüft selbst frisch und tut sonst nichts), der Klick ohne."""
        cmd = self.airplayctl or "airplayctl"
        name = self._key_name(key)
        argv = [cmd, "reconnect", key, "--if-zombie", "--json"] if auto else [cmd, "reconnect", key, "--json"]

        def flow() -> Generator[Op[Any], Any, ReconnectResult]:
            pid_before = yield from self._read_main_pid()
            try:
                res: CommandResult = yield self.ctx.runner.run(argv, timeout=RECONNECT_TIMEOUT_S)
                out = reconnect_outcome(res, key, name)
            except PwairplayError as exc:
                out = ReconnectResult(False, key, name, clean_text(str(exc), 200))
            same_pid = False
            if out.code in RECONNECT_NO_AUTO_CODES:
                pid_after = yield from self._read_main_pid()
                same_pid = pid_before is not None and pid_before == pid_after
            self._note_reconnect(out, auto=auto, same_pid=same_pid)
            return out

        self._reconnect_key = key
        op = spawn(flow(), self.ctx.loop)
        self._reconnect_op = op
        self._publish()
        op.add_done(lambda _o: self._publish())
        return op

    def _note_reconnect(self, out: ReconnectResult, *, auto: bool, same_pid: bool = False) -> None:
        key, name = out.key, out.name
        now = self.ctx.loop.now()
        if out.unsupported:
            self._auto_supported = False  # ohne --if-zombie wäre die Automatik unsicher
            if out.code == "unsupported_command":
                self._reconnect_supported = False
            self.log_event(
                _("verbinden"),
                _("Dieses airplayctl kann noch nicht sicher neu verbinden – Automatik für diese Sitzung aus"),
            )
            if not auto:
                self._reconnect_notes[key] = _(
                    "{name}: Neu verbinden wird von diesem airplayctl nicht unterstützt"
                ).format(name=name)
            return
        if out.code == "not_zombie":  # Backend sah frisch keinen Zombie: kein Fehlversuch, Gnadenfrist neu
            self.log_event(_("verbinden"), _("{name}: kein Zombie mehr – nichts zu tun").format(name=name))
            self._zombie_since.pop(key, None)
            self._zombie_ident.pop(key, None)
            return
        if out.ok:
            took = _(" ({s} s)").format(s=f"{out.waited_s:.1f}") if out.waited_s else ""
            self.log_event(
                _("verbinden"),
                _("{name} neu verbunden").format(name=name) + took + (f" – {out.note}" if out.note else ""),
            )
            # zählt erst nach 60 s connected (S1); bis dahin gilt ein Rückfall als Fehlversuch
            self._success_at[key] = now
            self._reconnect_notes.pop(key, None)
            self._zombie_since.pop(key, None)
            self._zombie_ident.pop(key, None)
            return
        self.log_event(
            _("verbinden"),
            _("Neu verbinden fehlgeschlagen: {name} – {e}").format(name=name, e=out.error or "?"),
        )
        self._reconnect_notes[key] = _("{name}: Neu verbinden fehlgeschlagen – {e}").format(
            name=name, e=out.error or "?"
        )
        if out.code == "not_supported_fallback":
            self._never_auto.add(key)
            self._reconnect_notes[key] = LEGACY_ZOMBIE_TEXT.format(name=name)
            return
        if out.code in RECONNECT_NO_AUTO_CODES:
            # nur endgültig, wenn der Suchdienst derselbe blieb (sonst evtl. nur ein Neustart dazwischen)
            if same_pid:
                self._never_auto.add(key)
                self.log_event(
                    _("verbinden"),
                    _("{name}: kein eigener Ausgang – keine Automatik").format(name=name),
                )
            return
        if auto:
            self._count_fail(key, name)

    @property
    def ensure_running(self) -> bool:
        """Läuft gerade ein ``ensure --refresh`` des Trays (Benennen bzw. Nachholen)?"""
        return self._name_op is not None and not self._name_op.done()

    def _track_ensure(self, op: Op[Any]) -> Op[Any]:
        self._name_op = op
        self._publish()
        op.add_done(lambda _o: self._publish())
        return op

    def _may_ensure(self) -> bool:
        st = self.state
        return (
            st.service_configured
            and st.pipewire_error is None
            and (self._name_op is None or self._name_op.done())
            and (self._setup_op is None or self._setup_op.done())
            and self.reconnecting is None
        )

    def _ensure_refresh(
        self, cmd: str, err_text: str
    ) -> Generator[Op[Any], Any, tuple[CommandResult, dict[str, Any]] | None]:
        """``airplayctl ensure --refresh --json`` über den Runner; Fehler bzw. kein JSON → Ereignis, None."""
        self._last_ensure = self.ctx.loop.now()
        try:
            res: CommandResult = yield self.ctx.runner.run(
                [cmd, "ensure", "--refresh", "--json"], timeout=SETUP_TIMEOUT_S
            )
        except PwairplayError as exc:
            self.log_event(_("fehler"), err_text.format(e=clean_text(str(exc), 160)))
            return None
        data = _json_dict(res)
        if data is None:
            tail = (
                " / ".join((res.stderr or res.stdout).strip().splitlines()[-2:]) or f"Exit {res.returncode}"
            )
            self.log_event(_("fehler"), err_text.format(e=clean_text(tail, 160)))
            return None
        return res, data

    def _note_ensure(self, data: Mapping[str, Any], *, fallback: tuple[str, ...] = ()) -> None:
        """Ergebnis von ``ensure --refresh --json`` übernehmen: Aufschub (blaue Leiste), nachgeholt, Brücken,
        Routing nach dem Neustart."""
        if deferred_reason(data):
            names = new_device_names(data.get("new_devices")) or fallback or (self._deferred or ())
            if self._deferred is None:
                self.log_event(
                    _("aufschub"),
                    _("Neustart aufgeschoben, weil über AirPlay etwas läuft: {names}").format(
                        names=", ".join(names) or _("neue Geräte")
                    ),
                )
            self._deferred = names
        elif self._deferred is not None and data.get("ok", True) is not False and data.get("refreshed"):
            self.clear_deferred(_("aufgeschobener Neustart nachgeholt, neue Geräte übernommen"))
        elif (
            self._deferred is not None
            and data.get("ok", True) is not False
            and not data.get("unmapped_outputs")
        ):
            self.clear_deferred(
                _("kein Neustart mehr nötig")
            )  # nichts mehr offen (z. B. anderweitig neu gestartet)
        self._note_restart(data)
        self._publish()

    def note_apply_output(self, res: CommandResult) -> None:
        """Ausgabe von ``airplayctl apply|hide|show … --json`` auswerten: Brücken und Routing nach dem Neustart
        (``apply``-Objekt) als Ereignisse bzw. Warn-Leiste. Ohne JSON: nichts."""
        data = _json_dict(res)
        applied = data.get("apply") if data is not None else None
        if isinstance(applied, dict):
            self._note_restart(applied)
            self._publish()

    def _note_restart(self, data: Mapping[str, Any]) -> None:
        for name in bridge_names(self.state, data.get("bridge_hidden")):
            self.log_event(
                _("brücke"),
                _("AirCast-Brücke {name} erkannt und ausgeblendet (★ zum Einblenden)").format(name=name),
            )
        restored, failed = data.get("routing_restored"), data.get("routing_failed")
        ok, bad = routing_texts(self.state, restored, failed)
        for t in ok:
            self.log_event(_("zurück"), t)
        for t in bad:
            self.log_event(_("warnung"), t)
        for t in gone_texts(self.state, data.get("routing_gone")):
            self.log_event(_("zurück"), t)
        if bad:
            self._routing_note = " · ".join(bad)
        elif (
            data.get("restarted") is True
            or data.get("refreshed") is True
            or (isinstance(restored, list) and bool(restored))
        ):
            self._routing_note = None  # erfolgreicher Neustart ohne Fehlschlag: Warnung erledigt

    def clear_deferred(self, why: str | None = None) -> None:
        """Aufschub erledigt (Neustart lief, z. B. „Jetzt übernehmen“ oder „Neu einlesen“)."""
        if self._deferred is None:
            return
        self._deferred = None
        if why:
            self.log_event(_("aufschub"), why)
        self._publish()
        if self.on_deferred_cleared is not None:
            self.on_deferred_cleared()

    def _publish(self) -> None:
        self.state = replace(
            self.state,
            refresh_deferred=self._deferred is not None,
            deferred_devices=self._deferred or (),
            routing_note=self._routing_note,
            ensure_running=self.ensure_running,
            **self._reconnect_fields(),
        )

    def clear_setup_note(self) -> None:
        """Den Hinweis „Einrichtung fertig“ nach kurzer Zeit wieder ausblenden (Fehler bleiben stehen)."""
        if self._setup is not None and self._setup.phase == "done":
            self._set_setup(None)

    # -- Ereignisse
    def log_event(self, kind: str, text_: str) -> None:
        """Ein Ereignis für „Letzte Ereignisse“ (Zeitstempel HH:MM:SS aus der Uhr des Kontexts)."""
        line = f"{self.ctx.clock().strftime('%H:%M:%S')}  {kind:<10} {clean_text(text_, 160)}"
        self.events.append(line)
        self.state = replace(self.state, events=tuple(self.events))

    def _diff_events(self, old: TrayState, new: TrayState) -> None:
        """Ziel gefunden/verschwunden (mit Adress-Reparatur), Stream startet/endet – aus zwei Zuständen.

        Ist PipeWire gerade nicht lesbar, wird nichts verglichen; danach gegen den letzten guten Zustand."""
        if new.pipewire_error is not None:
            return
        old = self._good if self._good is not None else old
        self._good = new
        old_t = {t.id: t for t in (old.report.targets if old.report else ())}
        new_t = {t.id: t for t in (new.report.targets if new.report else ())}
        if new.report is not None:
            for tid, t in new_t.items():
                if tid in old_t:
                    continue
                a = t.address
                if a.state.value == "repaired" and a.rejected:
                    bad = next(iter(a.rejected))
                    self.log_event(_("gefunden"), f"{t.name}  {bad} → {_('repariert')} {a.used}")
                else:
                    self.log_event(_("gefunden"), f"{t.name}  {a.used or '–'}")
            if old.report is not None:
                for tid, t in old_t.items():
                    if tid not in new_t:
                        self.log_event(_("weg"), t.name)
        # Nur Streams auf AirPlay-Ausgängen; je Stream einmal „streamt“ (bzw. bei Wechsel des Ziels), Pause/Weiter
        # wird nicht protokolliert (kein Pendeln), „beendet“ nur für vorher protokollierte.
        new_s = {s.node_id: s for s in new.streams}
        for sid, st in new_s.items():
            sink = new.sink(st.sink_id)
            if sink is None or not sink.airplay or not st.running or is_zombie(sink):
                continue  # S3-11: kein „streamt → Gerät“, solange das Gerät nicht verbunden ist
            if self._logged_streams.get(sid) != sink.node_id:
                self._logged_streams[sid] = sink.node_id
                self.log_event(_("streamt"), f"{st.app_name} → {sink.display}")
        for sid in list(self._logged_streams):
            if sid not in new_s:
                old_st = next((x for x in old.streams if x.node_id == sid), None)
                del self._logged_streams[sid]
                self.log_event(_("beendet"), old_st.app_name if old_st is not None else f"#{sid}")

    # -- Erweiterter Mixer (pavucontrol)
    def pavucontrol_path(self) -> str | None:
        return shutil.which("pavucontrol", path=self.ctx.env.get("PATH"))

    def open_mixer(self) -> Op[str | None]:
        """pavucontrol losgelöst starten (systemd-run --user, eigene flüchtige Unit; sonst würde das Zeitlimit des
        Runners pavucontrol mit beenden). Ergebnis: None = gestartet, sonst Hinweistext (läuft schon, Fehler).
        Ereignisse landen im Protokoll."""
        path = self.pavucontrol_path()
        if not path:
            return Op.failed(PwairplayError(_("pavucontrol ist nicht installiert (Paket pavucontrol).")))

        def flow() -> Generator[Op[Any], Any, str | None]:
            active: CommandResult = yield self.ctx.runner.run(mixer_active_argv(), timeout=SHOW_TIMEOUT_S)
            if active.stdout.strip() in ("active", "activating"):
                msg = _("pavucontrol läuft schon.")
                self.log_event(_("mixer"), msg)
                return msg
            res: CommandResult = yield self.ctx.runner.run(
                mixer_argv(path, self.ctx.env), timeout=SHOW_TIMEOUT_S
            )
            if not res.ok:
                msg = _("pavucontrol nicht gestartet (Exit {rc}): {detail}").format(
                    rc=res.returncode, detail=clean_text(res.stderr.strip(), 160) or "?"
                )
                self.log_event(_("fehler"), msg)
                return msg
            self.log_event(_("mixer"), _("pavucontrol geöffnet – liest alle Ausgänge mit"))
            return None

        return spawn(flow(), self.ctx.loop)

    def status_text(self) -> Op[str]:
        """Text von ``airplayctl status`` (nur lesend)."""
        cmd = self.airplayctl

        def flow() -> Generator[Op[Any], Any, str]:
            if not cmd:
                return _("airplayctl nicht gefunden.")
            res: CommandResult = yield self.ctx.runner.run([cmd, "status"], timeout=STATUS_TIMEOUT_S)
            body = res.stdout.rstrip()
            if res.stderr.strip():
                body += "\n\n" + res.stderr.strip()
            return body or _("(keine Ausgabe, Exit {rc})").format(rc=res.returncode)

        return spawn(flow(), self.ctx.loop)
