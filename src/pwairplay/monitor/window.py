"""Modell des großen Fensters (S2-10, ADR-0004 §6, Mockup „Konzept 2.0“): Kopfzeile, Ziele, Diagnose. Ohne gi.

:func:`build_window` macht aus dem :class:`~pwairplay.monitor.tray.TrayState` reine Daten, die ``gui/window.py``
nur noch anzeigt. Fremde Texte (Gerätenamen, Titel) laufen durch :func:`~pwairplay.monitor.tray.clean_text` und
werden im Fenster nur per ``set_text`` gesetzt (kein Markup).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from pwairplay.control import audio
from pwairplay.i18n import _
from pwairplay.model import AddressState, Found, Label, OutputState, Target
from pwairplay.monitor.tray import (
    LINK_CONNECTED,
    LINK_NOT_CONNECTED,
    MenuModel,
    ReconnectEntry,
    SinkInfo,
    TrayState,
    active_airplay_sink,
    build_menu,
    can_reconnect,
    clean_text,
    is_legacy_sink,
    is_zombie,
    peer_unreachable,
    reconnect_key,
    traffic_text,
    zombie_text,
)
from pwairplay.services.visibility import is_music_assistant
from pwairplay.state.messages import LABEL_TEXTS, REASON_TEXTS, text

Level = Literal["ok", "info", "warn", "bad"]

#: Etikett → Stufe für Punkt und Farbe (Zustand steht zusätzlich als Text daneben, nie nur Farbe).
LABEL_LEVEL: dict[str, Level] = {
    "streaming": "ok",
    "paused": "info",
    "ready": "info",
    "busy": "warn",
    "unreachable": "warn",
    "missing": "warn",
    "hidden": "info",
    "error": "bad",
}
#: Zeichen vor dem Etikett (Form statt nur Farbe)
LEVEL_MARK: dict[Level, str] = {"ok": "●", "info": "○", "warn": "▲", "bad": "✖"}


@dataclass(frozen=True, slots=True)
class Check:
    level: Level
    text: str


StepKind = Literal["ok", "fix", "bad", "idle"]
STEP_ICON: dict[StepKind, str] = {"ok": "✓", "fix": "↻", "bad": "!", "idle": "–"}


@dataclass(frozen=True, slots=True)
class DiagStep:
    """Ein Prüfschritt wie im Mockup „Diagnose“: Kreis-Symbol, Bezeichnung, Mono-Detail."""

    kind: StepKind
    label: str
    detail: str


@dataclass(frozen=True, slots=True)
class Verdict:
    level: Literal["ok", "info", "idle", "warn", "bad"]
    title: str
    text: str


@dataclass(frozen=True, slots=True)
class AddressRow:
    """Regeln → Adressen (nur lesend): Rechnername, gemeldet (mit Grund), verwendet, Quelle."""

    host: str
    reported: tuple[tuple[str, str], ...]
    used: str
    source: str


@dataclass(frozen=True, slots=True)
class TargetRow:
    id: str
    name: str
    label: str  # Code aus LABEL_TEXTS
    label_text: str
    level: Level
    route: str  # „über Music Assistant“ / „direkt“
    via_ma: bool
    address: str
    repaired: bool
    is_default: bool
    sink_key: str | None  # node.name für „als Standard“; None = kein Ausgang
    volume: float | None
    volume_node: int | None
    active: bool  # Play/Pause/Trennen in dieser Zeile
    shown: bool
    locked: str | None  # "config" | "pattern" | "invalid" | None
    lock_tooltip: str
    checks: tuple[Check, ...]
    guess: str
    guess_level: Level
    pending: bool = False  # Speichern läuft: ★ zeigt den gewünschten Wert, Zeile ausgegraut
    dot: str = "ok"  # live | pause | ok | warn | bad | hidden (Punktfarbe)
    state_line: str = ""  # „streamt · Google Chrome“ bzw. „verborgen“
    addr: str = ""  # verwendete Adresse (Mono)
    was: str | None = None  # gemeldete, unbrauchbare Adresse („repariert · statt …“)
    has_stream: bool = False  # Wiedergabe-Spalte: Pause/Trennen statt „–“
    playing: bool = False
    steps: tuple[DiagStep, ...] = ()
    verdict: Verdict | None = None
    #: S2-17: Ausgang stammt aus der alten Einrichtung (raop_sink.* im Haupt-PipeWire) – obwohl ausgeblendet
    legacy_output: bool = False
    legacy_tooltip: str = ""
    #: S3-11: Ausgang läuft, Gerät aber nicht verbunden (statt „streamt“ → „Gerät nicht verbunden“)
    zombie: bool = False
    #: S3-11: Schlüssel für „Neu verbinden“ (None = kein Knopf), läuft gerade, bedienbar
    reconnect_key: str | None = None
    reconnecting: bool = False
    reconnect_sensitive: bool = True
    #: Diagnose „Live“: (Bezeichnung, Wert) je Zeile, bei jedem Einlesen neu
    live: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class WindowModel:
    summary: str
    service: str
    service_level: Level
    hints: tuple[Check, ...]
    rows: tuple[TargetRow, ...]
    menu: MenuModel
    can_quick_ma: bool  # Schnellwahl „Nur über Music Assistant“ sinnvoll (es gibt MA-Ziele)
    nav_info: tuple[str, ...] = ()  # unten links: PipeWire-Version, AirPlay 1 (RAOP), Dienst
    infobox: str | None = None  # Ziele: Hinweis zur Adress-Reparatur (Mockup-Infobox)
    footer: str | None = None  # Ziele: „n Ziele ausgeblendet …“
    addresses: tuple[AddressRow, ...] = ()
    hide_ids: tuple[str, ...] = ()
    hide_patterns: tuple[str, ...] = ()
    events: tuple[str, ...] = ()
    #: S2-17: Standardausgang ist ein ausgeblendetes Ziel / ein Ausgang der alten Einrichtung
    default_note: str | None = None
    #: S2-16: Aus-/Einblenden ausstehend → orange Leiste mit „Jetzt anwenden“ (None = nichts aussteht)
    pending_apply: str | None = None
    #: True = Knopf „Jetzt anwenden (Ton setzt kurz aus)“ (apply --force), False = „Suchdienst neu starten“
    pending_force: bool = True
    #: S3-1: Neustart aufgeschoben (AirPlay belegt) → blaue Leiste mit „Jetzt übernehmen“ (None = nichts)
    deferred_note: str | None = None


def _summary(targets: Sequence[Target], zombies: frozenset[str] = frozenset()) -> str:
    """„4 sichtbar · 1 ausgeblendet · 1 streamt · 3 Adressen repariert“ (passt zum Popup „4 Ziele“). Zombie-Ziele
    (S3-11) zählen nicht als „streamt“."""
    hidden = sum(1 for t in targets if t.hidden)
    streaming = sum(1 for t in targets if t.label == Label.STREAMING and str(t.id) not in zombies)
    repaired = sum(1 for t in targets if t.address.state == AddressState.REPAIRED)
    parts = [_("{n} sichtbar").format(n=len(targets) - hidden)]
    if hidden:
        parts.append(_("{n} ausgeblendet").format(n=hidden))
    parts.append(
        _("{n} streamt").format(n=streaming) if streaming == 1 else _("{n} streamen").format(n=streaming)
    )
    parts.append(
        _("{n} Adressen repariert").format(n=repaired) if repaired != 1 else _("1 Adresse repariert")
    )
    return " · ".join(parts)


def _general_hints(state: TrayState) -> list[Check]:
    """Allgemeine Hinweise (ohne Ziel) zu **einem** Balken zusammengefasst, Anzeigenamen statt airplay.<id>."""
    report = state.report
    texts: list[str] = []
    level: Level = "warn"
    for issue in report.issues if report is not None else ():
        if issue.target_id is not None:
            continue
        msg = issue.message
        node = issue.params.get("node_name")
        sink = state.sink_by_name(node) if node else None
        if node and sink is not None and sink.description and sink.description != node:
            msg = msg.replace(node, sink.description)
        if issue.code in ("pipewire_unavailable", "config_invalid"):
            level = "bad"
        texts.append(clean_text(msg, 200))
    return [Check(level, " · ".join(dict.fromkeys(texts)))] if texts else []


def _service(state: TrayState) -> tuple[str, Level]:
    if state.pipewire_error is not None:
        return _("PipeWire nicht erreichbar"), "bad"
    if not state.service_configured:
        if state.setup is not None and state.setup.off:
            return state.setup.text, "info"
        if state.setup is not None and state.setup.running:
            return _("Suchdienst wird eingerichtet …"), "warn"
        return _("Suchdienst nicht eingerichtet"), "warn"
    if state.service_running:
        return _("Suchdienst läuft"), "ok"
    return _("Suchdienst läuft nicht – „Neu einlesen“ startet ihn"), "warn"


def _address(t: Target) -> tuple[str, bool]:
    a = t.address
    used = a.used or "–"
    if a.state == AddressState.REPAIRED and a.rejected:
        bad = next(iter(a.rejected))
        return _("{used} (repariert statt {bad})").format(used=used, bad=bad), True
    if a.state == AddressState.MANUAL:
        return _("{used} (von Hand)").format(used=used), False
    if a.state == AddressState.UNUSABLE:
        return _("keine brauchbare Adresse"), False
    return used, False


def _checks(state: TrayState, t: Target, sinks: Sequence[SinkInfo]) -> tuple[tuple[Check, ...], str, Level]:
    """Prüfschritte (Mockup „Diagnose“) und eine Vermutung, was los ist."""
    out: list[Check] = []
    guess: tuple[str, Level] | None = None

    def first(text_: str, level: Level) -> None:
        nonlocal guess
        if guess is None:
            guess = (text_, level)

    if t.found == Found.FOUND:
        host = clean_text(t.hostname or "", 40)
        out.append(
            Check("ok", _("Gefunden per mDNS ({host})").format(host=host) if host else _("Gefunden per mDNS"))
        )
    elif t.found == Found.MANUAL:
        out.append(Check("info", _("Von Hand eingetragen (config.yaml)")))
    else:
        out.append(Check("bad", _("Nicht gefunden – Gerät aus oder in einem anderen Netz?")))
        first(_("Gerät ist aus oder nicht im selben Netz."), "bad")

    a = t.address
    if a.state == AddressState.REPAIRED:
        bad = next(iter(a.rejected), "?")
        reason = text(REASON_TEXTS, a.rejected[bad].value) if bad in a.rejected else "?"
        out.append(
            Check(
                "ok",
                _("Adresse repariert: {used} statt {bad} ({reason})").format(
                    used=a.used, bad=bad, reason=reason
                ),
            )
        )
    elif a.state == AddressState.OK:
        out.append(Check("ok", _("Adresse {used} brauchbar").format(used=a.used or "–")))
    elif a.state == AddressState.MANUAL:
        out.append(Check("info", _("Adresse von Hand: {used}").format(used=a.used or "–")))
    else:
        out.append(Check("bad", _("Keine brauchbare Adresse")))
        first(_("Das Gerät meldet keine vom Laptop erreichbare Adresse (anderes Netz, VPN, Docker?)."), "bad")

    if t.hidden:
        out.append(Check("info", _("Ausgeblendet: kein Ausgang angelegt")))
        first(_("Auf der Seite Ziele den ★ antippen, um es wieder zu benutzen."), "info")
    elif sinks:
        names = ", ".join(clean_text(s.name, 60) for s in sinks)
        out.append(Check("ok", _("Ausgang angelegt: {names}").format(names=names)))
        if len(sinks) > 1:
            out.append(Check("warn", _("{n} Ausgänge für dasselbe Gerät (doppelt)").format(n=len(sinks))))
    else:
        out.append(Check("bad", _("Kein Ausgang angelegt")))
        if state.service_configured and state.service_running is False:
            first(_("Der Suchdienst läuft nicht – „Neu einlesen“ startet ihn."), "warn")
        else:
            first(_("Gerät im Standby oder noch nicht neu eingelesen – „Neu einlesen“."), "warn")

    if any(s.state == OutputState.ERROR for s in sinks):
        out.append(Check("bad", _("Ausgang hängt (Fehlerzustand)")))
        first(_("Der Ausgang hängt – „Neu einlesen“ legt ihn neu an."), "bad")
    zombie = any(is_zombie(s) for s in sinks)
    if zombie:
        out.append(Check("bad", _("Ausgang läuft, aber keine Verbindung zum Gerät – der Ton geht ins Leere")))
        first(zombie_guess(sinks), "warn")
    if t.programs:
        apps = ", ".join(dict.fromkeys(clean_text(p.app_name, 30) for p in t.programs))
        if zombie:
            out.append(Check("warn", _("Programm spielt, kommt aber nicht an: {apps}").format(apps=apps)))
        elif t.label == Label.STREAMING:
            out.append(Check("ok", _("Stream verbunden: {apps}").format(apps=apps)))
        else:
            out.append(Check("info", _("Programm verbunden, spielt gerade nicht: {apps}").format(apps=apps)))
    elif sinks:
        out.append(Check("info", _("Kein Programm verbunden")))

    readers = sorted({r for s in sinks for r in state.readers.get(s.node_id, ())})
    if readers:
        out.append(
            Check(
                "warn",
                _("{apps} liest den Ausgang mit – hält den Lautsprecher verbunden").format(
                    apps=", ".join(clean_text(r, 30) for r in readers)
                ),
            )
        )
        first(
            _(
                "Ein Programm mit Pegelanzeige (z. B. pavucontrol) hält den Lautsprecher verbunden – bei Bedarf schließen."
            ),
            "warn",
        )

    report = state.report
    for issue in report.issues if report is not None else ():
        if issue.target_id == t.id:
            out.append(Check("warn", clean_text(issue.message, 200)))
    final = guess or (_("Alles in Ordnung."), "ok")
    return tuple(out), final[0], final[1]


ZOMBIE_GUESS = _(
    "Das Gerät hat die Verbindung beendet (ohne Strom, Standby?). Gerät einschalten und „Neu verbinden“."
)
ZOMBIE_GUESS_LEGACY = _(
    "Das Gerät hat die Verbindung beendet (ohne Strom, Standby?). Dieser Ausgang lässt sich nicht einzeln neu "
    "verbinden – Gerät einschalten und „Neu einlesen“."
)


def zombie_guess(sinks: Sequence[SinkInfo]) -> str:
    """S3-11: „Neu verbinden“ nur für eigene airplay.*-Ausgänge, sonst hilft „Neu einlesen“."""
    return ZOMBIE_GUESS if any(is_zombie(s) and can_reconnect(s) for s in sinks) else ZOMBIE_GUESS_LEGACY


def pending_visibility(state: TrayState) -> tuple[str, ...]:
    """Ziele, deren Sichtbarkeit noch nicht angewendet ist: ausgeblendet, aber ``airplay.<id>`` existiert noch;
    in dieser Sitzung eingeblendet (``recently_shown``), aber noch ohne Ausgang – solange der Suchdienst läuft.

    „Eingeblendet ohne Ausgang“ allein reicht nicht: viele Ziele haben aus anderen Gründen keinen Ausgang
    (Standby, im Übergang vom alten raop-discover bedient)."""
    report = state.report
    if report is None or state.pipewire_error is not None:
        return ()
    names = {s.name for s in state.sinks}
    out: list[str] = []
    for t in report.targets:
        own = f"airplay.{t.id}" in names
        if (
            t.hidden
            and own
            or (
                not t.hidden
                and str(t.id) in state.recently_shown
                and state.service_running
                and t.found == Found.FOUND
                and t.address.state in (AddressState.OK, AddressState.REPAIRED)
                and not any(s.target_id == t.id for s in state.sinks)
            )
        ):
            out.append(t.name)
    return tuple(out)


def pending_text(state: TrayState, busy_outputs: Sequence[str] = (), wait: str | None = None) -> str | None:
    """Text der Leiste: „wartet, weil über … Ton läuft“ nur nach einer Belegt-Meldung (``wait="busy"``), sonst
    „wartet auf einen Neustart des Suchdienstes“ (z. B. Gerät per mDNS wiedergekehrt, Entfernen fehlgeschlagen)."""
    from pwairplay.monitor.tray import adopt_busy_text, waiting_text

    if not pending_visibility(state):
        # S3-1: „Jetzt übernehmen“ traf auf hörbaren Ton → derselbe Ablauf mit „Jetzt anwenden“ (--force)
        if wait == "busy" and state.refresh_deferred:
            return adopt_busy_text(busy_outputs)
        return None
    return waiting_text(busy_outputs, "busy" if wait == "busy" else "restart")


def deferred_note(state: TrayState, pending_apply: str | None) -> str | None:
    """S3-1: Text der blauen Leiste; weicht der orangen Leiste, solange die etwas anbietet."""
    from pwairplay.monitor.tray import deferred_text

    if not state.refresh_deferred or pending_apply is not None:
        return None
    return deferred_text(state.deferred_devices)


def build_window(state: TrayState, busy_outputs: Sequence[str] = (), wait: str | None = None) -> WindowModel:
    menu = build_menu(state)
    report = state.report
    targets = report.targets if report is not None else ()
    act = active_airplay_sink(state)
    rows: list[TargetRow] = []
    for t in targets:
        sinks = [s for s in state.sinks if s.target_id == t.id]
        sink = next((s for s in sinks if s.is_default), sinks[0] if sinks else None)
        v = state.visibility.get(str(t.id))
        via_ma = v.via_music_assistant if v is not None else is_music_assistant(t)
        locked: str | None = "invalid" if state.visibility_error else (v.locked if v is not None else None)
        address, repaired = _address(t)
        checks, guess, guess_level = _checks(state, t, sinks)
        code = t.label.value
        is_active = act is not None and sink is not None and act.node_id == sink.node_id
        rows.append(
            TargetRow(
                id=str(t.id),
                name=clean_text(t.name, 70),
                label=code,
                label_text=text(LABEL_TEXTS, code),
                level=LABEL_LEVEL.get(code, "info"),
                route=_("über Music Assistant") if via_ma else _("direkt"),
                via_ma=via_ma,
                address=address,
                repaired=repaired,
                is_default=sink is not None and sink.is_default,
                sink_key=sink.name if sink is not None else None,
                volume=audio.clamp_volume(sink.volume)
                if sink is not None and sink.volume is not None
                else None,
                volume_node=sink.node_id if sink is not None else None,
                active=is_active,
                shown=not t.hidden,
                locked=locked,
                lock_tooltip=(
                    _("config.yaml/settings.yaml fehlerhaft – ★ gesperrt, bis die Datei repariert ist.")
                    if locked == "invalid"
                    else _("In config.yaml ausgeblendet – dort ändern.")
                    if locked == "config"
                    else _("Durch ein Muster in rules.hide ausgeblendet – dort ändern.")
                    if locked == "pattern"
                    else ""
                ),
                checks=checks,
                guess=guess,
                guess_level=guess_level,
            )
        )
    bus_known = menu.play_bus is not None  # einmal berechnet, nicht je Zeile
    rows = [_enrich(state, t, r, bus_known) for t, r in zip(targets, rows, strict=True)]
    rows = [_with_reconnect(state, menu, r) for r in rows]
    rows = [replace(r, live=live_lines(state, r.id)) for r in rows]
    rows.sort(key=lambda r: not r.shown)  # angezeigte (★) zuerst, ausgeblendete ans Ende (stabil)
    hints = _general_hints(state)
    note = default_note(state)
    if note:
        hints = [Check("warn", note), *hints]
    if state.routing_note:  # S3-1: nach dem Neustart nicht zurückgeholt
        hints = [Check("warn", state.routing_note), *hints]
    if menu.silent_note:  # S3-14 Herzschlag
        hints = [Check("warn", menu.silent_note), *hints]
    service, service_level = _service(state)
    pend = pending_text(state, busy_outputs, wait)
    return WindowModel(
        summary=_summary(targets, frozenset(r.id for r in rows if r.zombie)),
        service=service,
        service_level=service_level,
        hints=tuple(hints),
        rows=tuple(rows),
        menu=menu,
        can_quick_ma=any(r.via_ma for r in rows),
        nav_info=(
            f"PipeWire {report.pipewire_version}"
            if report is not None and report.pipewire_version
            else "PipeWire ?",
            "AirPlay 1 (RAOP)",
            _("Dienst: läuft") if state.service_running else _("Dienst: aus"),
        ),
        infobox=_infobox(targets),
        footer=_footer(rows),
        addresses=_addresses(targets),
        hide_ids=state.hide_ids,
        hide_patterns=state.hide_patterns,
        events=state.events,
        pending_apply=pend,
        pending_force=wait == "busy",
        default_note=default_note(state),
        deferred_note=deferred_note(state, pend),
    )


def with_pending(model: WindowModel, pending: Mapping[str, bool], *, all_rows: bool = False) -> WindowModel:
    """Laufendes Speichern einblenden: gewünschter ★-Wert (``pending``) bzw. alle Zeilen gesperrt
    (Schnellwahl), bis ``airplayctl hide|show`` fertig ist."""
    if not pending and not all_rows:
        return model
    rows = tuple(
        replace(r, shown=pending.get(r.id, r.shown), pending=True) if all_rows or r.id in pending else r
        for r in model.rows
    )
    return replace(model, rows=rows)


# ---------------------------------------------------------------- S2-17: alte Einrichtung ehrlich zeigen

LEGACY_TIP = (
    "Dieser Ausgang kommt aus der alten Einrichtung (raop-discover im Haupt-PipeWire), nicht aus "
    "pipewire-airplay-gui. Er verschwindet nach einem Neustart des Rechners."
)


def default_note(state: TrayState) -> str | None:
    """Hinweis, wenn der Standardausgang ein ausgeblendetes Ziel bzw. ein Ausgang der alten Einrichtung ist."""
    d = state.default_sink
    if d is None or not d.airplay:
        return None
    if is_legacy_sink(d) and (d.hidden or d.target_id is None):
        return _(
            "Standardausgang: {name} (alte Einrichtung, verschwindet nach Neustart des Rechners)"
        ).format(name=clean_text(d.display, 50))
    if d.hidden:
        return _("Standardausgang: {name} (ausgeblendet)").format(name=clean_text(d.display, 50))
    return None


# ---------------------------------------------------------------- Mockup-Felder (S2-10 v2)


def _enrich(state: TrayState, t: Target, r: TargetRow, bus_known: bool = False) -> TargetRow:
    sinks = [s for s in state.sinks if s.target_id == t.id]
    a = t.address
    was = next(iter(a.rejected), None) if a.state == AddressState.REPAIRED else None
    port = f":{t.port}" if a.used and t.port else ""
    apps = ", ".join(dict.fromkeys(clean_text(p.app_name, 30) for p in t.programs))
    legacy = t.hidden and any(is_legacy_sink(s) for s in sinks)
    zombie = not t.hidden and any(is_zombie(s) for s in sinks)
    if legacy:
        dot, line = "hidden", _("verborgen · alte Einrichtung")
    elif t.hidden:
        dot, line = "hidden", _("verborgen")
    elif zombie:  # S3-11: nie „streamt“, wenn das Gerät nicht verbunden ist
        ztext = zombie_text(next(s for s in sinks if is_zombie(s)))
        dot, line = "warn", ztext + (f" · {apps}" if apps else "")
    else:
        dot = {
            "streaming": "live",
            "paused": "pause",
            "error": "bad",
            "unreachable": "warn",
            "busy": "warn",
        }.get(t.label.value, "ok")
        line = r.label_text + (f" · {apps}" if apps and t.label in (Label.STREAMING, Label.PAUSED) else "")
    has_stream = r.active and bool(t.programs) and t.label in (Label.STREAMING, Label.PAUSED)
    steps, verdict = _steps(state, t, sinks, r, bus_known)
    if zombie:
        r = replace(r, label_text=zombie_text(next(s for s in sinks if is_zombie(s))), level="warn")
    return replace(
        r,
        zombie=zombie,
        dot=dot,
        state_line=line,
        addr=(a.used + port) if a.used else _("keine brauchbare Adresse"),
        was=was,
        has_stream=has_stream,
        playing=t.label == Label.STREAMING and not zombie,
        steps=steps,
        verdict=verdict,
        legacy_output=legacy,
        legacy_tooltip=LEGACY_TIP if legacy else "",
    )


#: Diagnose „Live“: Hinweis zum Kopieren (wird nie gestartet)
RTSP_WATCH_CMD = "python3 tools/rtsp-watch.py"  # im Repo-Ordner von pipewire-airplay-gui ausführen
RTSP_WATCH_HINT = _("Rohen AirPlay-Verkehr (RTSP-Header) mitlesen: {cmd} (braucht sudo)").format(
    cmd=RTSP_WATCH_CMD
)


def _link_text(sink: SinkInfo) -> str:
    if sink.link is None:
        return _("– (Backend meldet keine Verbindung)")
    if sink.link == LINK_CONNECTED:
        return _("verbunden")
    if sink.link == LINK_NOT_CONNECTED:
        if sink.link_reason == "peer_unreachable":
            return _("nicht erreichbar (peer_unreachable)")
        return _("keine Sitzung") + (f" ({sink.link_reason})" if sink.link_reason else "")
    return _("unbekannt")


def live_lines(state: TrayState, target_id: str) -> tuple[tuple[str, str], ...]:
    """Diagnose „Live“ für ein Ziel: je Ausgang Zustand, Verbindung, TCP-Details, Programme, letzte Änderung.
    Nur Daten ohne root (pw-dump, /proc des eigenen Suchdienstes)."""
    sinks = [s for s in state.sinks if s.target_id is not None and str(s.target_id) == target_id]
    out: list[tuple[str, str]] = []
    for s in sinks:
        if len(sinks) > 1:
            out.append((_("Ausgang"), clean_text(s.name, 80)))
        out.append((_("Zustand"), s.pw_state or "–"))
        out.append((_("Verbindung"), _link_text(s)))
        if not state.conns_known:
            out.append((_("TCP"), _("nicht gelesen")))
        elif s.name not in state.conns:
            out.append((_("TCP"), _("kein eigener Ausgang des Suchdienstes")))
        elif not state.conns[s.name]:
            out.append((_("TCP"), _("keine Verbindung zum Gerät")))
        for c in state.conns.get(s.name, ()):
            out.append(
                (
                    _("TCP"),
                    _("{remote} · unbestätigt {q} B · Wiederholungen {n} · Retransmit-Timer {t}").format(
                        remote=c.remote,
                        q=c.tx_queue,
                        n=c.retrnsmt,
                        t=_("ja") if c.retransmit_timer else _("nein"),
                    )
                    + (_(" · antwortet nicht") if c.dead else ""),
                )
            )
        apps = [
            clean_text(st.app_name, 30) + (_(" (läuft)") if st.running else _(" (pausiert)"))
            for st in state.streams
            if st.sink_id == s.node_id
        ]
        out.append((_("Programme"), ", ".join(dict.fromkeys(apps)) or _("keine")))
        if s.traffic is not None:  # S3-14: Zähldienst (fehlt er: „nicht verfügbar“, keine Fehlermeldung)
            out.append(traffic_text(s.traffic))
        out.append((_("Letzte Änderung"), state.changed_at.get(s.name, "–")))
    return tuple(out)


def _with_reconnect(state: TrayState, menu: MenuModel, r: TargetRow) -> TargetRow:
    """S3-11: Knopf „Neu verbinden“ in Zeile und Diagnose: bei einem Zombie-Ausgang des Ziels, mit
    :data:`~pwairplay.monitor.tray.RECONNECT_ALWAYS` bei jedem eigenen airplay.*-Ausgang (Zombie zuerst)."""
    own = [
        s
        for s in state.sinks
        if s.target_id is not None and str(s.target_id) == r.id and can_reconnect(s) and not s.hidden
    ]
    zombies = {reconnect_key(s) for s in own if is_zombie(s)}
    entry = next((e for e in menu.reconnect if e.key in zombies), None)
    if entry is None:
        keys = {reconnect_key(s) for s in own}
        entry = next((e for e in menu.reconnect_all if e.key in keys), None)
    if entry is None:
        return r
    return replace(
        r, reconnect_key=entry.key, reconnecting=entry.running, reconnect_sensitive=menu.reconnect_sensitive
    )


def _steps(
    state: TrayState, t: Target, sinks: Sequence[SinkInfo], r: TargetRow, bus_known: bool = False
) -> tuple[tuple[DiagStep, ...], Verdict]:
    a = t.address
    out: list[DiagStep] = []
    if t.found == Found.FOUND:
        out.append(DiagStep("ok", _("Gefunden"), "mDNS _raop._tcp · " + clean_text(t.hostname or "?", 60)))
    elif t.found == Found.MANUAL:
        out.append(DiagStep("idle", _("Gefunden"), _("von Hand eingetragen (config.yaml)")))
    else:
        out.append(DiagStep("bad", _("Gefunden"), _("nicht im Netz gemeldet")))
    if a.state == AddressState.REPAIRED and a.rejected:
        bad = next(iter(a.rejected))
        reason = text(REASON_TEXTS, a.rejected[bad].value)
        out.append(DiagStep("fix", _("Adresse"), f"{bad} ({reason}) → {a.used}"))
    elif a.state == AddressState.UNUSABLE:
        out.append(DiagStep("bad", _("Adresse"), _("keine brauchbare Adresse")))
    else:
        out.append(DiagStep("ok" if a.state == AddressState.OK else "idle", _("Adresse"), a.used or "–"))
    if t.hidden:
        out.append(DiagStep("idle", _("Ausgang"), _("ausgeblendet, kein Ausgang")))
    elif not sinks:
        out.append(DiagStep("bad", _("Ausgang"), _("kein Ausgang angelegt")))
    elif any(s.state == OutputState.ERROR for s in sinks):
        out.append(DiagStep("bad", _("Ausgang"), _("Fehlerzustand · ") + clean_text(sinks[0].name, 60)))
    elif any(is_zombie(s) for s in sinks):
        out.append(DiagStep("bad", _("Ausgang"), _("läuft ins Leere · ") + clean_text(sinks[0].name, 60)))
    elif t.label == Label.STREAMING:
        out.append(DiagStep("ok", _("Ausgang"), _("streamt · ") + clean_text(sinks[0].name, 60)))
    else:
        out.append(DiagStep("idle", _("Ausgang"), _("bereit, schläft · ") + clean_text(sinks[0].name, 60)))
    links = {s.link for s in sinks}
    if not t.hidden:  # S3-11: nur bei bekanntem ``link`` (unknown/fehlend: Anzeige wie bisher)
        if any(is_zombie(s) for s in sinks):  # bad nur, wenn der Sink läuft (Review S4)
            if any(peer_unreachable(s) for s in sinks):
                out.append(
                    DiagStep("bad", _("Gerät"), _("nicht erreichbar (ausgeschaltet?, antwortet nicht)"))
                )
            else:
                out.append(DiagStep("bad", _("Gerät"), _("nicht verbunden (keine RTSP-Sitzung)")))
        elif LINK_NOT_CONNECTED in links:
            out.append(DiagStep("idle", _("Gerät"), _("keine Sitzung (schläft)")))
        elif LINK_CONNECTED in links:
            out.append(DiagStep("ok", _("Gerät"), _("verbunden (RTSP-Sitzung steht)")))
    zombie = any(is_zombie(s) for s in sinks)
    if t.programs:
        apps = ", ".join(dict.fromkeys(clean_text(p.app_name, 30) for p in t.programs))
        mpris = _(" (MPRIS eindeutig)") if r.active and bus_known else ""
        kind: StepKind = "ok" if t.label == Label.STREAMING and not zombie else "idle"
        out.append(DiagStep(kind, _("Programme"), apps + mpris))
    else:
        out.append(DiagStep("idle", _("Programme"), _("keine")))
    readers = sorted({x for s in sinks for x in state.readers.get(s.node_id, ())})
    if readers:
        out.append(
            DiagStep(
                "bad",
                _("Mitleser"),
                _("{apps} liest mit – hält den Lautsprecher verbunden").format(
                    apps=", ".join(clean_text(x, 30) for x in readers)
                ),
            )
        )
    report = state.report
    for issue in report.issues if report is not None else ():
        if issue.target_id == t.id:
            out.append(DiagStep("bad", _("Hinweis"), clean_text(issue.message, 200)))
    if zombie and not t.hidden:
        verdict = Verdict("warn", _("Vermutung: Gerät nicht verbunden"), zombie_guess(sinks))
    elif r.guess_level in ("warn", "bad"):
        verdict = Verdict(r.guess_level, _("Vermutung: {text}").format(text=r.guess.rstrip(".")), r.guess)
    elif t.label == Label.STREAMING:
        why = (
            _("Die gemeldete Adresse war unbrauchbar und wurde über den Rechnernamen ersetzt.")
            if a.state == AddressState.REPAIRED
            else _("Ton läuft über dieses Ziel.")
        )
        verdict = Verdict("ok", _("Alles in Ordnung"), why)
    elif t.hidden:
        verdict = Verdict(
            "idle", _("Ausgeblendet"), _("Auf der Seite Ziele den ★ antippen, um es wieder zu benutzen.")
        )
    else:
        verdict = Verdict(
            "idle", _("Bereit"), _("Spielt gerade nichts. Zum Testen im Tray auswählen und Musik starten.")
        )
    return tuple(out), verdict


def _infobox(targets: Sequence[Target]) -> str | None:
    repaired = [t for t in targets if t.address.state == AddressState.REPAIRED]
    if not repaired:
        return None
    hidden = sum(1 for t in repaired if t.hidden)
    n = len(repaired)
    head = _("{n} Ziele").format(n=n) if n != 1 else _("1 Ziel")
    if hidden:
        head += " " + _("({h} davon ausgeblendet)").format(h=hidden)
    return (
        head
        + " "
        + _(
            "haben eine Adresse gemeldet, die von hier aus nicht erreichbar ist. Über ihren Rechnernamen wurde "
            "automatisch die richtige gefunden."
        )
    )


def _footer(rows: Sequence[TargetRow]) -> str | None:
    hidden = [r for r in rows if not r.shown]
    if not hidden:
        return None
    by_rule = [r for r in hidden if r.locked in ("config", "pattern")]
    if by_rule:
        return _("{n} ausgeblendet, davon {k} per Regel").format(n=len(hidden), k=len(by_rule))
    return _("{n} ausgeblendet (★ antippen zum Einblenden)").format(n=len(hidden))


def _addresses(targets: Sequence[Target]) -> tuple[AddressRow, ...]:
    groups: dict[str, list[Target]] = {}
    for t in targets:
        if t.hostname:
            groups.setdefault(t.hostname.rstrip(".").casefold(), []).append(t)
    out: list[AddressRow] = []
    for host, ts in sorted(groups.items()):
        t0 = ts[0]
        a = t0.address
        reported = tuple((ip, text(REASON_TEXTS, r.value)) for ip, r in a.rejected.items()) or tuple(
            (ip, "") for ip in a.reported[:2]
        )
        src = {
            "records": "mDNS",
            "announced": _("gemeldet"),
            "config": _("von Hand"),
            "target": _("eigenes Ziel"),
        }
        source = src.get(a.source.value if a.source else "", "–")
        n = len(ts)
        out.append(
            AddressRow(
                host=clean_text(t0.hostname or host, 60),
                reported=reported,
                used=a.used or "–",
                source=f"{source} · " + (_("{n} Ziele").format(n=n) if n != 1 else _("1 Ziel")),
            )
        )
    return tuple(out)


def diagnosis_text(row: TargetRow) -> str:
    """„Diagnose kopieren“: Klartext für die Zwischenablage."""
    lines = [f"{row.name}  [{row.label_text}]", f"{row.route} · {row.addr}"]
    for st in row.steps:
        lines.append(f"  {STEP_ICON[st.kind]} {st.label:<10} {st.detail}")
    if row.verdict is not None:
        lines.append(f"{row.verdict.title}: {row.verdict.text}")
    return "\n".join(lines)


# ---------------------------------------------------------------- Popup (Variante A, S2-13)


@dataclass(frozen=True, slots=True)
class PopupItem:
    key: str
    name: str
    sub: str
    chip: str
    chip_kind: str  # live | pause | idle | warn | bad
    active: bool
    sensitive: bool
    star: bool  # angezeigt (★)
    airplay: bool
    #: „Neu verbinden“ in dieser Zeile (eigener airplay.*-Ausgang), None = kein Knopf
    reconnect_key: str | None = None
    reconnecting: bool = False


@dataclass(frozen=True, slots=True)
class PopupModel:
    subtitle: str  # „6 Ziele · AirPlay 1“
    np_kind: str  # live | pause | off | warn | bad
    np_label: str
    np_target: str
    np_title: str
    np_app: str
    play_label: str
    play_pause_icon: bool  # True = Pause-Symbol zeigen (es spielt)
    play_bus: str | None
    disconnect_sensitive: bool
    volume: float | None
    volume_node: int | None
    items: tuple[PopupItem, ...]
    problems: tuple[str, ...]
    pending_apply: str | None = None  # S2-16, wie im Fenster
    pending_force: bool = True
    default_note: str | None = None  # S2-17
    #: R-10: „AirPlay wird eingerichtet …“/„Einrichtung fertig“ (ein Fehler steht in ``problems``)
    setup_note: str | None = None
    setup_retry: bool = False  # Knopf „Einrichtung erneut versuchen“
    setup_reenable: bool = False  # Knopf „Wieder einschalten“ (nach airplayctl uninstall, Unit maskiert)
    deferred_note: str | None = None  # S3-1: blaue Leiste „Neue Geräte gefunden …“ + „Jetzt übernehmen“
    adopt_sensitive: bool = True  # S3-1: gesperrt, solange ``ensure --refresh`` läuft
    reconnect: tuple[ReconnectEntry, ...] = ()  # S3-11: „Neu verbinden“ je Zombie-Ausgang
    reconnect_sensitive: bool = True
    #: aktiver Ausgang lässt sich neu verbinden → prominenter Knopf neben „Trennen“ (None = keiner)
    np_reconnect: ReconnectEntry | None = None
    #: S3-14: Rate des aktiven AirPlay-Ausgangs („1,4 Mbit/s“), None = nicht gemessen
    np_rate: str | None = None
    #: S3-14 Herzschlag: „<Gerät> antwortet seit N s nicht – …“ (Knopf „Neu verbinden“ daneben)
    np_silent: str | None = None


def build_popup(
    state: TrayState,
    menu: MenuModel | None = None,
    busy_outputs: Sequence[str] = (),
    wait: str | None = None,
) -> PopupModel:
    from pwairplay.monitor.tray import (
        IconState,
        active_rate,
        now_playing,
        output_entries,
        spare_paused_player,
    )

    m = menu or build_menu(state)
    report = state.report
    targets = {str(t.id): t for t in (report.targets if report is not None else ())}
    n_targets = sum(1 for t in targets.values() if not t.hidden)
    np = now_playing(state)
    player = np.player if np is not None else None
    target = clean_text(np.sink.display, 50) if np is not None and np.sink is not None else ""
    no_output = False
    no_arrow = False
    if m.icon == IconState.ERROR:
        kind, label = "bad", (m.problems[0] if m.problems else _("Fehler"))
    elif np is not None and is_zombie(np.sink):  # S3-11: läuft ins Leere – nicht „streamt“
        kind, label = "warn", zombie_text(np.sink)
        no_arrow = peer_unreachable(np.sink)  # Gerät aus: Name ohne „→“ (kein Streamen-Pfeil)
    elif m.icon == IconState.WARNING:
        kind, label = "warn", (m.problems[0] if m.problems else _("nicht erreichbar"))
    elif (
        np is not None
        and np.stream is not None
        and np.stream.running
        and np.sink is not None
        and np.sink.airplay
        and not (player is not None and player.status == "Paused")  # Paused hat Vorrang (Stream noch offen)
    ):
        kind, label = "live", _("streamt")
    elif (
        np is not None
        and np.stream is not None
        and np.stream.running
        and np.sink is not None
        and not np.sink.airplay
        and not (player is not None and player.status == "Paused")
    ):
        kind, label = "local", _("lokal")  # Ton läuft, aber auf einem lokalen Ausgang (z. B. nach Trennen)
        target = _local_name(np.sink)
    elif np is not None and player is not None and player.playing:
        # Player spielt, aber ohne (laufenden) Stream an AirPlay: ehrlich, mit Pause-Knopf
        kind, label = "local", _("spielt (nicht über AirPlay)")
        target = _local_name(np.sink) if np.sink is not None and not np.sink.airplay else ""
    elif np is not None and player is not None and player.status == "Paused":
        # „verbunden“ nur, wenn der Stream wirklich an einem AirPlay-Ausgang hängt (S2-17, Julian).
        connected = np.stream is not None and np.sink is not None and np.sink.airplay
        kind, label = "pause", (_("Pause · verbunden") if connected else _("Pause"))
        if np.sink is not None and not np.sink.airplay:
            target = _local_name(np.sink)
        elif np.sink is None:
            target = ""
            no_output = True
    else:
        kind, label = "off", _("nichts aktiv")
        np = None if np is None or np.stream is None or not np.stream.running else np
    if np is None:
        title = _("Nichts verbunden")
        default = state.default_sink
        app = _("Ausgang: {name}").format(name=clean_text(default.display, 50)) if default else ""
        target = ""
    else:
        app_name = np.stream.app_name if np.stream is not None else (player.process if player else "?")
        title = (
            clean_text(player.title, 60) if player is not None and player.title else clean_text(app_name, 40)
        )
        app = clean_text(app_name or "?", 40)
    spare = spare_paused_player(state, np)
    if spare is not None and kind in ("local", "off"):  # pausierter Player bleibt per ▶ erreichbar
        who = clean_text(spare.title or spare.process or "?", 40)
        app = (app + " · " if app else "") + _("▶ pausiert: {who}").format(who=who)
    np_target = (target if no_arrow else "→ " + target) if target else ""
    pend = pending_text(state, busy_outputs, wait)
    if no_output:
        np_target = _("kein AirPlay-Ausgang verbunden")
    items: list[PopupItem] = []
    all_rec = {r.key: r for r in m.reconnect_all}  # Schlüssel = node.name = OutputEntry.key
    for e in output_entries(state):
        sink = state.sink_by_name(e.key)
        t = targets.get(str(sink.target_id)) if sink is not None and sink.target_id else None
        if e.key.startswith("target:"):
            sub, chip_kind, chip = _("kein Ausgang angelegt"), "idle", _("kein Ausgang")
        elif e.airplay and t is not None and t.hidden:
            legacy = sink is not None and is_legacy_sink(sink)
            sub = t.address.used or "–"
            chip_kind, chip = "warn", (_("alte Einrichtung") if legacy else text(LABEL_TEXTS, "hidden"))
        elif e.airplay and t is not None:
            sub = t.address.used or "–"
            if t.address.state == AddressState.REPAIRED:
                sub += " · " + _("repariert")
            chip_kind, chip = _chip(state, sink, t)
        elif e.airplay:
            sub, chip_kind, chip = _("alter Ausgang ohne Ziel"), "warn", _("alt")
        else:
            sub, chip_kind, chip = _("kein AirPlay, zum Zurückschalten"), "idle", _("lokal")
        items.append(
            PopupItem(
                key=e.key,
                name=e.label,
                sub=sub,
                chip=chip,
                chip_kind=chip_kind,
                active=e.active,
                sensitive=e.sensitive,
                star=e.airplay and t is not None and not t.hidden or e.key.startswith("target:"),
                airplay=e.airplay,
                reconnect_key=rec.key if (rec := all_rec.get(e.key)) is not None else None,
                reconnecting=rec is not None and rec.running,
            )
        )
    np_rec = all_rec.get(m.reconnect_active) if m.reconnect_active else None
    return PopupModel(
        subtitle=_("{n} Ziele · AirPlay 1").format(n=n_targets),
        np_kind=kind,
        np_label=label,
        np_target=np_target,
        np_title=title,
        np_app=app,
        play_label=m.play_label,
        play_pause_icon=bool(player is not None and player.playing),
        play_bus=m.play_bus,
        disconnect_sensitive=m.disconnect_sensitive,
        volume=m.volume,
        volume_node=m.volume_node,
        items=tuple(items),
        problems=m.problems,
        pending_apply=pend,
        pending_force=wait == "busy",
        default_note=default_note(state),
        deferred_note=deferred_note(state, pend),
        adopt_sensitive=m.reapply_sensitive,
        setup_note=m.setup_note if not m.setup_retry else None,
        setup_retry=m.setup_retry,
        setup_reenable=m.setup_reenable,
        reconnect=m.reconnect,
        reconnect_sensitive=m.reconnect_sensitive,
        np_reconnect=np_rec,
        np_rate=active_rate(state),
        np_silent=m.silent_note,
    )


def _local_name(sink: SinkInfo) -> str:
    return _("Laptop (lokal)") if sink.name.startswith("alsa_output.pci-") else clean_text(sink.display, 40)


def _chip(state: TrayState, sink: SinkInfo | None, t: Target) -> tuple[str, str]:
    """Zustands-Chip einer Popup-Zeile aus **derselben Quelle** wie die Karte „Jetzt läuft“ (Ausgang + Streams),
    damit „nichts aktiv“ und „streamt“ sich nie widersprechen."""
    if t.label in (Label.UNREACHABLE, Label.BUSY):
        return "warn", text(LABEL_TEXTS, t.label.value)
    if sink is None:
        return "warn", text(LABEL_TEXTS, "missing")
    if sink.state == OutputState.ERROR:
        return "bad", text(LABEL_TEXTS, "error")
    if is_zombie(sink):
        return "warn", _("nicht erreichbar") if peer_unreachable(sink) else _("nicht verbunden")
    on_sink = [st for st in state.streams if st.sink_id == sink.node_id]
    if any(st.running for st in on_sink):
        return "live", text(LABEL_TEXTS, "streaming")
    if on_sink:
        return "pause", text(LABEL_TEXTS, "paused")
    return "idle", text(LABEL_TEXTS, "ready")
