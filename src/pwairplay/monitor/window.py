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
    MenuModel,
    SinkInfo,
    TrayState,
    active_airplay_sink,
    build_menu,
    clean_text,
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
    pending: bool = False  # Speichern läuft: Häkchen zeigt den gewünschten Wert, Zeile ausgegraut


@dataclass(frozen=True, slots=True)
class WindowModel:
    summary: str
    service: str
    service_level: Level
    hints: tuple[Check, ...]
    rows: tuple[TargetRow, ...]
    menu: MenuModel
    can_quick_ma: bool  # Schnellwahl „Nur über Music Assistant“ sinnvoll (es gibt MA-Ziele)


def _summary(targets: Sequence[Target], sinks: Sequence[SinkInfo]) -> str:
    n = len(targets)
    streaming = sum(1 for t in targets if t.label == Label.STREAMING)
    repaired = sum(1 for t in targets if t.address.state == AddressState.REPAIRED)
    hidden = sum(1 for t in targets if t.hidden)
    parts = [
        _("{n} Ziele").format(n=n) if n != 1 else _("1 Ziel"),
        _("{n} streamt").format(n=streaming) if streaming == 1 else _("{n} streamen").format(n=streaming),
        _("{n} Adressen repariert").format(n=repaired) if repaired != 1 else _("1 Adresse repariert"),
    ]
    if hidden:
        parts.append(_("{n} ausgeblendet").format(n=hidden))
    return " · ".join(parts)


def _service(state: TrayState) -> tuple[str, Level]:
    if state.pipewire_error is not None:
        return _("PipeWire nicht erreichbar"), "bad"
    if not state.service_loaded:
        return _("Suchdienst nicht eingerichtet (airplayctl install)"), "warn"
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
        first(_("Ausgeblendet – Häkchen „anzeigen“ setzen, um es wieder zu benutzen."), "info")
    elif sinks:
        names = ", ".join(clean_text(s.name, 60) for s in sinks)
        out.append(Check("ok", _("Ausgang angelegt: {names}").format(names=names)))
        if len(sinks) > 1:
            out.append(Check("warn", _("{n} Ausgänge für dasselbe Gerät (doppelt)").format(n=len(sinks))))
    else:
        out.append(Check("bad", _("Kein Ausgang angelegt")))
        if state.service_loaded and state.service_running is False:
            first(_("Der Suchdienst läuft nicht – „Neu einlesen“ startet ihn."), "warn")
        else:
            first(_("Gerät im Standby oder noch nicht neu eingelesen – „Neu einlesen“."), "warn")

    if any(s.state == OutputState.ERROR for s in sinks):
        out.append(Check("bad", _("Ausgang hängt (Fehlerzustand)")))
        first(_("Der Ausgang hängt – „Neu einlesen“ legt ihn neu an."), "bad")
    if t.programs:
        apps = ", ".join(clean_text(p.app_name, 30) for p in t.programs)
        if t.label == Label.STREAMING:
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


def build_window(state: TrayState) -> WindowModel:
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
                    _("config.yaml/settings.yaml fehlerhaft – Häkchen gesperrt, bis die Datei repariert ist.")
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
    hints: list[Check] = []
    for issue in report.issues if report is not None else ():
        if issue.target_id is None:
            level: Level = "bad" if issue.code in ("pipewire_unavailable", "config_invalid") else "warn"
            hints.append(Check(level, clean_text(issue.message, 200)))
    service, service_level = _service(state)
    return WindowModel(
        summary=_summary(targets, state.sinks),
        service=service,
        service_level=service_level,
        hints=tuple(hints),
        rows=tuple(rows),
        menu=menu,
        can_quick_ma=any(r.via_ma for r in rows),
    )


def with_pending(model: WindowModel, pending: Mapping[str, bool], *, all_rows: bool = False) -> WindowModel:
    """Laufendes Speichern einblenden: gewünschter Häkchen-Wert (``pending``) bzw. alle Zeilen gesperrt
    (Schnellwahl), bis ``airplayctl hide|show`` fertig ist."""
    if not pending and not all_rows:
        return model
    rows = tuple(
        replace(r, shown=pending.get(r.id, r.shown), pending=True) if all_rows or r.id in pending else r
        for r in model.rows
    )
    return replace(model, rows=rows)
