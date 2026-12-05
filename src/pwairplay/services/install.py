"""``airplayctl install``: prüfen → Altlast entfernen → eigene Unit → einschalten → apply (Konzept 6, Abschnitt 0).

Reihenfolge mit ``yes=True``:

1. ``check`` (nur lesend). Fehlt eine Voraussetzung → Abbruch, nichts geändert.
2. Altlast aus setup-airplay.sh entfernen – mit dem Code von ``uninstall`` (Sicherung, Besitzprüfung,
   ``BusyStreaming``), aber nur Kategorie ``legacy``. Das laufende raop-discover im Haupt-PipeWire bleibt bis zum
   nächsten Rechnerstart (ADR-0005 Abschnitt 3); ``apply`` erzeugt bis dahin die Übergangs-Config.
3. Unit ``~/.config/systemd/user/pipewire-airplay-gui-discover.service`` schreiben (nur wenn anders; eine fremde
   Datei gleichen Namens bleibt → Abbruch), ``systemctl --user daemon-reload``.
4. ``systemctl --user enable pipewire-airplay-gui-discover.service`` (nur die eigene Unit; kein ``--now``: gestartet
   wird in 5, erst wenn die Config existiert – die Unit hat ``ConditionPathExists``).
5. ``apply`` (Config schreiben, Dienst starten, prüfen, Startlautstärke).
6. Tray-Autostart: folgt mit Phase 2 (es gibt noch kein Tray-Programm); nur Hinweis.

Nie: PipeWire, pipewire-pulse oder WirePlumber neu starten (ADR-0005), sudo, Dateien außerhalb des eigenen HOME.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.services import uninstall as un
from pwairplay.services.apply import ApplyResult, apply, pipewire_binary, unit_info
from pwairplay.services.check import CheckReport, run_check
from pwairplay.services.discover import DISCOVER_UNIT, render_unit
from pwairplay.system.files import atomic_write_bytes

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext


class InstallError(PwairplayError):
    code = "install_failed"


@dataclass
class InstallResult:
    dry_run: bool
    check: CheckReport
    legacy_plan: un.Plan
    unit_path: str
    unit_text: str
    unit_changed: bool
    unit_enabled_before: str
    apply: ApplyResult | None = None
    steps: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and self.legacy_plan.ok and (self.apply is None or self.apply.ok)


def legacy_only(plan: un.Plan) -> un.Plan:
    """Nur die Altlast-Aktionen aus einem uninstall-Plan (eigene Dateien/Unit bleiben, WirePlumber nur Anzeige)."""
    keep = [a for a in plan.actions if a.category == "legacy"]
    if any(a.kind == "remove_unit" for a in keep):
        keep += [a for a in plan.actions if a.kind == "daemon_reload"]
    plan.actions = keep
    return plan


def install(
    ctx: SystemContext,
    *,
    yes: bool,
    force: bool = False,
    on_step: Callable[[str], None] | None = None,
    on_backup: Callable[[object], None] | None = None,
) -> InstallResult:
    """Siehe Moduldoku. Ohne ``yes``: Probelauf (zeigt Prüfung, Altlast, Unit und die erzeugten Regeln)."""
    from pathlib import Path

    def step(text: str) -> None:
        res.steps.append(text)
        if on_step is not None:
            on_step(text)

    check = run_check(ctx)
    legacy = legacy_only(un.plan_uninstall(ctx, force=force))
    legacy.force = force
    unit_path = ctx.paths.config_dir.parent / "systemd" / "user" / DISCOVER_UNIT
    unit_text = render_unit(
        pipewire_bin=pipewire_binary(dict(ctx.env)), discover_conf=ctx.paths.discover_conf
    )
    try:
        current = unit_path.read_bytes()
    except FileNotFoundError:
        current = None
    info = unit_info(ctx)
    res = InstallResult(
        dry_run=not yes,
        check=check,
        legacy_plan=legacy,
        unit_path=str(unit_path),
        unit_text=unit_text,
        unit_changed=current != unit_text.encode("utf-8"),
        unit_enabled_before=info.unit_file_state or "unknown",
    )
    if current is not None and not un.owns_unit(DISCOVER_UNIT, current):
        res.errors.append(
            _(
                "{path} gehört nicht zu pipewire-airplay-gui (fremder Inhalt), es wird nichts geändert."
            ).format(path=unit_path)
        )
    if not check.ok:
        res.errors.append(
            _("Voraussetzungen fehlen: {list}").format(list=", ".join(i.label for i in check.missing()))
        )
    res.hints.append(
        _(
            "Tray-Autostart folgt mit Phase 2 (Tray-Programm gibt es noch nicht); der Suchdienst startet von selbst."
        )
    )
    if not yes:
        if not res.errors:
            try:
                res.apply = apply(ctx, yes=False)
            except PwairplayError as exc:
                res.errors.append(str(exc))
        return res
    if res.errors:
        return res

    # 2. Altlast entfernen (mit Sicherung).
    if legacy.changes():
        step(_("Alte Einrichtung entfernen (mit Sicherung)"))
        un.execute(ctx, legacy, on_backup=on_backup)
        if not legacy.ok:
            res.errors.append(_("Alte Einrichtung konnte nicht entfernt werden, Abbruch."))
            return res

    # 3. Unit schreiben.
    try:
        if res.unit_changed:
            step(_("Unit schreiben: {path}").format(path=unit_path))
            atomic_write_bytes(Path(unit_path), unit_text.encode("utf-8"), mode=0o644)
        step("systemctl --user daemon-reload")
        _ok(ctx, ["daemon-reload"])
        # 4. Nur die eigene Unit einschalten.
        if unit_info(ctx).unit_file_state != "enabled":
            step(_("systemctl --user enable {unit}").format(unit=DISCOVER_UNIT))
            _ok(ctx, ["enable", DISCOVER_UNIT])
    except (PwairplayError, OSError) as exc:
        res.errors.append(str(exc))
        return res

    # 5. apply (startet den Dienst).
    step(_("Regeln erzeugen und Suchdienst starten (apply)"))
    try:
        res.apply = apply(ctx, yes=True, force=force, on_step=on_step)
    except PwairplayError as exc:
        res.errors.append(str(exc))
    return res


def _ok(ctx: SystemContext, args: list[str]) -> None:
    from pwairplay.services.apply import _check, _systemctl

    _check(_systemctl(ctx, *args), "systemctl --user " + " ".join(args))
