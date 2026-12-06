"""Mikro/Ton reparieren und Notfall-Neustart des Audio-Stapels aus der GUI (Eilauftrag Julian, 06.12.), ohne gi.

Die GUI ruft nur ``airplayctl`` als Prozess über den Runner auf (nie selbst pactl/systemctl):

- ``airplayctl repair --json`` = Plan (Probelauf, ändert nichts, misst den Mikro-Pegel),
  ``airplayctl repair --yes --json`` = ausführen.
- Notfall: der CLI-Befehl :data:`AUDIO_RESTART_CMD` mit ``--yes --json`` startet die drei Audio-Dienste neu und
  repariert danach automatisch. Einziger GUI-Pfad dorthin ist :meth:`RepairFlow.start_restart` →
  Rückfrage mit Warnung → Bestätigung (Konzept §0 „Notfall-Neustart“; ausgeführt wird er in
  ``control/emergency.py``).  # erlaubt: ADR-0005

Rein (getestet): :func:`parse_repair`, :func:`parse_restart`, :func:`plan_text`, :func:`repair_result`,
:func:`restart_result`. :class:`RepairFlow` ist der Ablauf (Plan → Rückfrage → Ausführen → Ergebnis) gegen eine
schmale Anzeige-Schnittstelle :class:`RepairView`, damit er ohne Bildschirm testbar ist.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pwairplay.control.emergency import COMMAND as AUDIO_RESTART_SUBCOMMAND
from pwairplay.i18n import _
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import Op

if TYPE_CHECKING:
    from pwairplay.monitor.tray import TrayMonitor

REPAIR_CMD = "repair"
#: Name des Notfall-Befehls, aus control/emergency.py (einzige Stelle, die ihn festlegt und ausführt).
AUDIO_RESTART_CMD = AUDIO_RESTART_SUBCOMMAND
#: Plan misst ~0,5 s je Quelle; Ausführen schaltet Profile und wartet auf Pegel.
REPAIR_TIMEOUT_S = 90.0
RESTART_TIMEOUT_S = 180.0
#: ``action`` aus dem Plan, die „nichts zu tun“ bedeuten.
_NO_ACTION = frozenset({"", "none", "ok", "skip", "skipped", "nothing", "keep"})


def repair_argv(cmd: str, *, execute: bool) -> list[str]:
    return [cmd, REPAIR_CMD, *(["--yes"] if execute else []), "--json"]


def restart_argv(cmd: str) -> list[str]:
    return [cmd, AUDIO_RESTART_CMD, "--yes", "--json"]


# ---------------------------------------------------------------- Daten


@dataclass(frozen=True, slots=True)
class MicInfo:
    source: str
    name: str
    action: str = ""
    before_peak: float | None = None
    after_peak: float | None = None
    fixed: bool | None = None
    error: str | None = None

    @property
    def needs_action(self) -> bool:
        return self.action.strip().lower() not in _NO_ACTION


@dataclass(frozen=True, slots=True)
class ProcInfo:
    pid: int | None
    app: str
    action: str = ""
    ended: bool | None = None
    error: str | None = None

    @property
    def needs_action(self) -> bool:
        return self.action.strip().lower() not in _NO_ACTION


@dataclass(frozen=True, slots=True)
class RepairReport:
    ok: bool
    dry_run: bool
    mics: tuple[MicInfo, ...] = ()
    processes: tuple[ProcInfo, ...] = ()
    messages: tuple[str, ...] = ()
    error: str | None = None
    #: airplayctl kennt den Befehl noch nicht (Exit 2 ohne JSON)
    unsupported: bool = False

    @property
    def todo(self) -> bool:
        return any(m.needs_action for m in self.mics) or any(p.needs_action for p in self.processes)


@dataclass(frozen=True, slots=True)
class RestartReport:
    ok: bool
    restarted: bool = False
    repair: RepairReport | None = None
    error: str | None = None
    unsupported: bool = False


@dataclass(frozen=True, slots=True)
class Outcome:
    """Was der Dialog am Ende zeigt."""

    ok: bool
    title: str
    text: str


# ---------------------------------------------------------------- Auswerten


def _clean(value: Any, limit: int = 160) -> str:
    from pwairplay.monitor.tray import clean_text

    return clean_text(value if isinstance(value, str) else ("" if value is None else str(value)), limit)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _error_text(err: Any) -> str | None:
    if err is None or err is False:
        return None
    if isinstance(err, Mapping):
        return _clean(err.get("message") or err.get("code") or "?", 200)
    return _clean(err, 200) or None


def _unsupported(res: CommandResult) -> bool:
    return res.returncode == 2 and not res.stdout.strip().startswith("{")


def _json(res: CommandResult) -> dict[str, Any] | None:
    out = res.stdout.strip()
    if not out.startswith("{"):
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _fail_text(res: CommandResult) -> str:
    tail = " / ".join((res.stderr or res.stdout).strip().splitlines()[-3:])
    return _clean(tail, 200) or f"Exit {res.returncode}"


def _repair_from(data: Mapping[str, Any], returncode: int) -> RepairReport:
    mics = tuple(
        MicInfo(
            source=_clean(m.get("source"), 120),
            name=_clean(m.get("name") or m.get("source") or "?"),
            action=_clean(m.get("action"), 60),
            before_peak=_num(m.get("before_peak")),
            after_peak=_num(m.get("after_peak")),
            fixed=m.get("fixed") if isinstance(m.get("fixed"), bool) else None,
            error=_error_text(m.get("error")),
        )
        for m in data.get("mics") or ()
        if isinstance(m, Mapping)
    )
    procs = tuple(
        ProcInfo(
            pid=p.get("pid")
            if isinstance(p.get("pid"), int) and not isinstance(p.get("pid"), bool)
            else None,
            app=_clean(p.get("app") or "?", 60),
            action=_clean(p.get("action"), 60),
            ended=p.get("ended") if isinstance(p.get("ended"), bool) else None,
            error=_error_text(p.get("error")),
        )
        for p in data.get("processes") or ()
        if isinstance(p, Mapping)
    )
    msgs = tuple(_clean(m, 200) for m in data.get("messages") or () if isinstance(m, str) and m.strip())
    err = _error_text(data.get("error"))
    return RepairReport(
        ok=returncode == 0 and data.get("ok", True) is not False and err is None,
        dry_run=bool(data.get("dry_run", False)),
        mics=mics,
        processes=procs,
        messages=msgs,
        error=err,
    )


def parse_repair(res: CommandResult) -> RepairReport:
    """Ergebnis von ``airplayctl repair [--yes] --json``."""
    if _unsupported(res):
        return RepairReport(ok=False, dry_run=True, unsupported=True)
    data = _json(res)
    if data is None:
        return RepairReport(ok=False, dry_run=True, error=_fail_text(res))
    return _repair_from(data, res.returncode)


def parse_restart(res: CommandResult) -> RestartReport:
    """Ergebnis des Notfall-Befehls (``--yes --json``)."""
    if _unsupported(res):
        return RestartReport(ok=False, unsupported=True)
    data = _json(res)
    if data is None:
        return RestartReport(ok=False, error=_fail_text(res))
    rep = data.get("repair")
    repair = _repair_from(rep, 0) if isinstance(rep, Mapping) else None
    err = _error_text(data.get("error"))
    return RestartReport(
        ok=res.returncode == 0 and data.get("ok", True) is not False and err is None,
        restarted=bool(data.get("restarted", False)),
        repair=repair,
        error=err,
    )


# ---------------------------------------------------------------- Texte

UNSUPPORTED = _("Diese Version kann das noch nicht.")
ALL_GOOD = _("Alles in Ordnung – Mikro liefert Ton")


def plan_lines(rep: RepairReport) -> list[str]:
    lines: list[str] = []
    for m in rep.mics:
        if m.needs_action:
            lines.append(
                _("Mikro „{name}“ einmal aus- und wieder einschalten (liefert gerade keinen Ton)").format(
                    name=m.name
                )
            )
    for p in rep.processes:
        if p.needs_action:
            pid = _(" (PID {pid})").format(pid=p.pid) if p.pid is not None else ""
            lines.append(
                _("Audio-Hilfsprozess von {app}{pid} beenden – startet von selbst neu").format(
                    app=p.app, pid=pid
                )
            )
    return lines


def plan_text(rep: RepairReport) -> str | None:
    """Text für die Rückfrage; None = nichts zu tun."""
    lines = plan_lines(rep)
    if not lines:
        return None
    text = _("Folgendes wird gemacht:") + "\n" + "\n".join(f"• {line}" for line in lines)
    notes = [*problem_lines(rep), *rep.messages]
    if notes:
        text += "\n\n" + "\n".join(notes)
    return text


def problem_lines(rep: RepairReport) -> list[str]:
    """Mikros, die der Plan nicht anfasst, obwohl etwas nicht stimmt (nicht messbar, Profil unbekannt)."""
    return [
        _("Mikro „{name}“: {error}").format(name=m.name, error=m.error)
        for m in rep.mics
        if m.error and not m.needs_action
    ]


def _repair_details(rep: RepairReport) -> tuple[bool, list[str]]:
    """(alles geklappt, Zeilen) für ein ausgeführtes repair."""
    good = True
    lines: list[str] = []
    for m in rep.mics:
        if not m.needs_action and m.fixed is None and m.error is None:
            continue
        if m.error:
            good = False
            lines.append(_("Mikro „{name}“: nicht repariert – {error}").format(name=m.name, error=m.error))
        elif m.fixed is False:
            good = False
            lines.append(_("Mikro „{name}“ liefert weiter keinen Ton").format(name=m.name))
        else:
            lines.append(_("Mikro „{name}“ liefert wieder Ton").format(name=m.name))
    for p in rep.processes:
        if not p.needs_action and p.ended is None and p.error is None:
            continue
        if p.error:
            good = False
            lines.append(_("{app}: Hilfsprozess nicht beendet – {error}").format(app=p.app, error=p.error))
        elif p.ended is False:
            good = False
            lines.append(_("{app}: Hilfsprozess läuft noch").format(app=p.app))
        else:
            lines.append(_("{app}: Ton neu verbunden").format(app=p.app))
    lines += list(rep.messages)
    return good, lines


def repair_result(rep: RepairReport) -> Outcome:
    if rep.unsupported:
        return Outcome(False, _("Mikro/Ton reparieren"), UNSUPPORTED)
    good, lines = _repair_details(rep)
    if rep.error:
        lines.insert(0, rep.error)
    if rep.ok and good:
        title = _("Mikro liefert wieder Ton") if any(m.needs_action for m in rep.mics) else _("Repariert")
        return Outcome(True, title, "\n".join(lines) or _("Fertig."))
    return Outcome(False, _("Nicht alles hat geklappt"), "\n".join(lines) or _("Unbekannter Fehler."))


def restart_result(rep: RestartReport) -> Outcome:
    if rep.unsupported:
        return Outcome(False, _("PipeWire neu starten"), UNSUPPORTED)
    lines: list[str] = []
    if rep.error:
        lines.append(rep.error)
    lines.append(_("PipeWire neu gestartet.") if rep.restarted else _("PipeWire wurde nicht neu gestartet."))
    good = rep.ok and rep.restarted
    if rep.repair is not None:
        rgood, rlines = _repair_details(rep.repair)
        good = good and rgood and rep.repair.error is None
        if rep.repair.error:
            lines.append(rep.repair.error)
        lines += rlines
    title = _("PipeWire neu gestartet – Ton wieder verbunden") if good else _("Nicht alles hat geklappt")
    return Outcome(good, title, "\n".join(lines))


RESTART_WARNING_TITLE = _("PipeWire wirklich neu starten?")
RESTART_WARNING = _(
    "Alle Programme verlieren kurz den Ton, laufende Anrufe/Aufnahmen brechen ab. "
    "Danach werden Mikro und Chrome/Claude automatisch wieder verbunden."
)


# ---------------------------------------------------------------- Ablauf


class RepairView(Protocol):
    """Anzeige des Ablaufs (GTK-Dialog in ``gui/repair.py``, Attrappe im Test)."""

    def busy(self, title: str, text: str) -> None: ...

    def question(
        self, title: str, text: str, ok_label: str, on_ok: Callable[[], None], danger: bool
    ) -> None: ...

    def result(self, outcome: Outcome) -> None: ...


class RepairFlow:
    """Plan → Rückfrage → Ausführen → Ergebnis. Läuft schon ein Ablauf, wird ein zweiter Start ignoriert.

    Es läuft nichts ohne Klick: ``start_repair`` liest nur den Plan (ändert nichts); ausgeführt wird erst über
    den ``on_ok`` der Rückfrage. ``start_restart`` fragt zuerst und startet sonst nichts.
    """

    def __init__(
        self,
        monitor: TrayMonitor,
        view: RepairView,
        on_finish: Callable[[Outcome], None] | None = None,
    ) -> None:
        self.monitor = monitor
        self.view = view
        self.on_finish = on_finish
        self.op: Op[Any] | None = None
        self.running = False

    # -- Mikro/Ton reparieren
    def start_repair(self) -> bool:
        if self.running:
            return False
        self.running = True
        self.view.busy(_("Mikro/Ton reparieren"), _("Prüfe Mikro und Ton … (ändert noch nichts)"))
        self.op = self.monitor.repair_plan()
        self.op.add_done(self._plan_done)
        return True

    def _plan_done(self, op: Op[RepairReport]) -> None:
        exc = op.exception()
        if exc is not None:
            self._finish(Outcome(False, _("Mikro/Ton reparieren"), _clean(str(exc), 200)))
            return
        rep = op.result()
        if rep.unsupported:
            self._finish(Outcome(False, _("Mikro/Ton reparieren"), UNSUPPORTED))
            return
        if rep.error is not None:
            self._finish(Outcome(False, _("Prüfen fehlgeschlagen"), rep.error))
            return
        text = plan_text(rep)
        if text is None:
            problems = problem_lines(rep)
            if problems:  # nichts reparierbar, aber nicht „alles in Ordnung“
                self._finish(
                    Outcome(False, _("Nichts automatisch reparierbar"), "\n".join([*problems, *rep.messages]))
                )
                return
            extra = "\n".join(rep.messages)
            self._finish(Outcome(True, ALL_GOOD, extra or _("Nichts zu tun.")))
            return
        self.view.question(_("Mikro/Ton reparieren"), text, _("Reparieren"), self._run_repair, False)

    def _run_repair(self) -> None:
        self.view.busy(_("Mikro/Ton reparieren"), _("Repariere …"))
        self.op = self.monitor.repair_run()
        self.op.add_done(self._repair_done)

    def _repair_done(self, op: Op[RepairReport]) -> None:
        exc = op.exception()
        if exc is not None:
            self._finish(Outcome(False, _("Nicht alles hat geklappt"), _clean(str(exc), 200)))
        else:
            self._finish(repair_result(op.result()))

    # -- Notfall-Neustart
    def start_restart(self) -> bool:
        if self.running:
            return False
        self.running = True
        self.view.question(
            RESTART_WARNING_TITLE, RESTART_WARNING, _("PipeWire neu starten"), self._run_restart, True
        )
        return True

    def _run_restart(self) -> None:
        self.view.busy(
            _("PipeWire neu starten"), _("PipeWire wird neu gestartet, danach Mikro und Ton verbunden …")
        )
        self.op = self.monitor.restart_audio()
        self.op.add_done(self._restart_done)

    def _restart_done(self, op: Op[RestartReport]) -> None:
        exc = op.exception()
        if exc is not None:
            self._finish(Outcome(False, _("Nicht alles hat geklappt"), _clean(str(exc), 200)))
        else:
            self._finish(restart_result(op.result()))

    # -- gemeinsam
    def cancel(self) -> None:
        """Abbrechen in der Rückfrage (vor dem Ausführen)."""
        self.running = False

    def _finish(self, outcome: Outcome) -> None:
        self.running = False
        self.view.result(outcome)
        if self.on_finish is not None:
            self.on_finish(outcome)


def outcome_event(outcome: Outcome) -> str:
    """Eine Zeile fürs Ereignis-Log."""
    first = outcome.text.splitlines()[0] if outcome.text else ""
    return outcome.title + (f" – {first}" if first and first != outcome.title else "")
