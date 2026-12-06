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
6. Tray-Autostart ``~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop`` schreiben (nur wenn
   anders; fremde Datei gleichen Namens bleibt). ``uninstall`` entfernt sie wieder (Grund ``own_autostart``).
**Systempaket (R-10, 0.1.1):** Liegt die Unit unter ``/usr/lib/systemd/user/`` (bzw. ``/etc/systemd/user/``),
schreibt ``install`` **keine** eigene Unit: eine eigene ältere aus 0.1.0 unter ``~/.config/systemd/user/`` wird
gesichert, abgeschaltet und entfernt (sonst überdeckte sie die Paket-Unit), eine Maskierung aus ``uninstall`` wird
aufgehoben (``systemctl --user unmask``, nur die eigene Unit), dann nur einschalten (falls nicht schon global) und
``apply``. Eine Autostart-Sperre, die ``uninstall`` angelegt hat (``X-PipewireAirplayGui-Uninstalled``), wird
ersetzt.

7. Gibt es eine grafische Sitzung (``DISPLAY``/``WAYLAND_DISPLAY``) und läuft der Tray noch nicht, wird er sofort
   losgelöst gestartet: ``systemd-run --user`` als eigene, flüchtige Unit (``pipewire-airplay-gui-tray``), damit
   der Tray weder an diesem Prozess noch an dessen Ausgabe hängt. Klappt das nicht → nur Hinweis.

Nie: PipeWire, pipewire-pulse oder WirePlumber neu starten (ADR-0005), sudo, Dateien außerhalb des eigenen HOME.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.services import discover as _disc
from pwairplay.services import uninstall as un
from pwairplay.services.apply import ApplyResult, apply, pipewire_binary, unit_info
from pwairplay.services.check import CheckReport, run_check
from pwairplay.services.discover import DISCOVER_UNIT, render_unit
from pwairplay.system.files import atomic_write_bytes

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext


class InstallError(PwairplayError):
    code = "install_failed"


GUI_COMMAND = "pipewire-airplay-gui"
AUTOSTART_TEMPLATE = f"{un.APP_ID}.desktop.in"
TRAY_UNIT = "pipewire-airplay-gui-tray"
TRAY_START_TIMEOUT_S = 15.0
#: Umgebung, die der losgelöst gestartete Tray aus der Sitzung braucht (systemd-run --setenv).
SESSION_ENV = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "PATH",
    "LANG",
    "LANGUAGE",
    "LC_MESSAGES",
)
_DESKTOP_SPECIAL = set(' \t\n"`$\\')
#: Kennzeichen der Autostart-Sperre, die ``uninstall`` bei installiertem Paket schreibt (install ersetzt sie).
UNINSTALL_MARKER = un.UNINSTALL_MARKER


def desktop_exec(path: str) -> str:
    """Programmpfad für ``Exec=`` (Desktop-Entry-Spezifikation: bei Sonderzeichen in Anführungszeichen)."""
    if not any(ch in _DESKTOP_SPECIAL for ch in path):
        return path.replace("%", "%%")
    inner = "".join("\\" + ch if ch in '"`$\\' else ch for ch in path)
    return '"' + inner.replace("%", "%%") + '"'


def gui_command(env: Mapping[str, str]) -> str:
    """Absoluter Pfad von ``pipewire-airplay-gui`` aus dem PATH, sonst der bloße Name."""
    found = shutil.which(GUI_COMMAND, path=env.get("PATH"))
    return os.path.abspath(found) if found else GUI_COMMAND


_DISABLED_RE = re.compile(r"^\s*(?:X-GNOME-Autostart-enabled\s*=\s*false|Hidden\s*=\s*true)\s*$", re.M | re.I)


def autostart_disabled(data: bytes) -> bool:
    """Hat der Nutzer den Autostart abgeschaltet (Startprogramme: ``X-GNOME-Autostart-enabled=false`` bzw.
    ``Hidden=true``)? Dann wird die Datei nicht überschrieben."""
    return bool(_DISABLED_RE.search(data.decode("utf-8", "replace")))


def uninstall_marked(data: bytes) -> bool:
    """Autostart-Sperre aus ``uninstall`` (Paket installiert)? Die ersetzt ``install`` wieder."""
    return UNINSTALL_MARKER.encode() in data


def render_autostart(exec_path: str) -> str:
    """Starter aus der Vorlage. ``@EXEC@`` gequotet nach Desktop-Entry-Spezifikation, ``@TRYEXEC@`` roh
    (``TryExec`` ist ein Pfad bzw. Programmname, kein Befehl, und wird nicht gequotet)."""
    template = (resources.files("pwairplay") / "data" / AUTOSTART_TEMPLATE).read_text(encoding="utf-8")
    icon = resources.files("pwairplay") / "data" / "icons" / "pipewire-airplay-gui-idle.svg"
    icon_value = str(icon) if icon.is_file() else "audio-speakers"  # rote Note, Rückfall Theme-Symbol
    return (
        template.replace("@TRYEXEC@", exec_path)
        .replace("@EXEC@", desktop_exec(exec_path))
        .replace("@ICON@", icon_value)
    )


def graphical_session(env: Mapping[str, str]) -> bool:
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def tray_running_argv() -> list[str]:
    """Läuft schon eine Instanz? (Gtk.Application besitzt dann ihren Busnamen; Exit 0 = ja)"""
    return ["busctl", "--user", "--no-pager", "status", un.APP_ID]


def tray_start_argv(gui: str, env: Mapping[str, str]) -> list[str]:
    """Tray losgelöst als flüchtige User-Unit starten (kein Kindprozess dieses Aufrufs)."""
    argv = [
        "systemd-run",
        "--user",
        "--quiet",
        "--collect",
        f"--unit={TRAY_UNIT}",
        f"--description={TRAY_UNIT}",
    ]
    argv += [f"--setenv={k}={env[k]}" for k in SESSION_ENV if env.get(k)]
    argv.append(gui)
    return argv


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
    autostart_path: str = ""
    autostart_text: str = ""
    autostart_changed: bool = False
    tray_started: bool = False
    #: R-10: Unit aus dem Systempaket (dann keine eigene unter ~/.config) bzw. leer
    package_unit: str = ""
    #: eigene alte Unit unter ~/.config wird entfernt (Paket-Unit übernimmt) / Maskierung aufgehoben
    remove_user_unit: bool = False
    unmask: bool = False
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
    fs_root: Path | None = None,
) -> InstallResult:
    """Siehe Moduldoku. Ohne ``yes``: Probelauf (zeigt Prüfung, Altlast, Unit und die erzeugten Regeln)."""

    def step(text: str) -> None:
        res.steps.append(text)
        if on_step is not None:
            on_step(text)

    check = run_check(ctx)
    legacy = legacy_only(un.plan_uninstall(ctx, force=force, live_modules=False))
    legacy.force = force
    unit_path = ctx.paths.config_dir.parent / "systemd" / "user" / DISCOVER_UNIT
    pkg = _disc.package_unit(fs_root or Path("/"))
    masked = unit_path.is_symlink() and os.path.realpath(unit_path) == os.devnull
    if pkg is not None:
        unit_text = pkg.read_text(encoding="utf-8", errors="replace")
    else:
        unit_text = render_unit(
            pipewire_bin=pipewire_binary(dict(ctx.env)), discover_conf=ctx.paths.discover_conf
        )
    try:
        current = None if masked else unit_path.read_bytes()
    except FileNotFoundError:
        current = None
    info = unit_info(ctx)
    autostart_path = ctx.paths.config_dir.parent / "autostart" / f"{un.APP_ID}.desktop"
    autostart_text = render_autostart(gui_command(ctx.env))
    try:
        autostart_current: bytes | None = autostart_path.read_bytes()
    except FileNotFoundError:
        autostart_current = None
    except OSError:
        autostart_current = b""
    res = InstallResult(
        dry_run=not yes,
        check=check,
        legacy_plan=legacy,
        unit_path=str(unit_path),
        unit_text=unit_text,
        unit_changed=pkg is None and current != unit_text.encode("utf-8"),
        unit_enabled_before=info.unit_file_state or "unknown",
        autostart_path=str(autostart_path),
        autostart_text=autostart_text,
        autostart_changed=autostart_current != autostart_text.encode("utf-8"),
    )
    if pkg is not None:
        res.package_unit = str(pkg)
        res.remove_user_unit = current is not None and un.owns_unit(DISCOVER_UNIT, current)
    res.unmask = masked
    marked = autostart_current is not None and uninstall_marked(autostart_current)
    autostart_foreign = (
        autostart_current is not None and not marked and not un.owns_file("own_autostart", autostart_current)
    )
    autostart_off = (
        autostart_current is not None
        and not marked
        and not autostart_foreign
        and autostart_disabled(autostart_current)
    )
    if autostart_off:
        res.autostart_changed = False
        res.hints.append(
            _(
                "Tray-Autostart ist abgeschaltet (Startprogramme) und bleibt so: {path}. Einschalten in den "
                "Startprogrammen oder Datei löschen und airplayctl install --yes erneut ausführen."
            ).format(path=autostart_path)
        )
    if autostart_foreign:
        res.autostart_changed = False
        res.hints.append(
            _(
                "{path} gehört nicht zu pipewire-airplay-gui (fremder Inhalt), Tray-Autostart bleibt unverändert."
            ).format(path=autostart_path)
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

    # 3. Unit schreiben (ohne Paket-Unit) bzw. eigene alte entfernen / Maskierung aufheben (mit Paket-Unit).
    try:
        if res.unmask:
            step(_("systemctl --user unmask {unit}").format(unit=DISCOVER_UNIT))
            _ok(ctx, ["unmask", DISCOVER_UNIT])
        # 0.1.2: Markierung aus uninstall gilt nicht mehr (der Nutzer hat wieder eingeschaltet).
        with contextlib.suppress(OSError):
            un.uninstalled_marker(ctx.paths.state_dir).unlink()
        if res.remove_user_unit and current is not None:
            step(
                _("Eigene Unit {path} entfernen (Paket-Unit {pkg} übernimmt)").format(path=unit_path, pkg=pkg)
            )
            bak = ctx.paths.state_dir / "backup" / f"unit-{ctx.clock().strftime('%Y%m%d-%H%M%S')}.service"
            atomic_write_bytes(bak, current, mode=0o600)
            res.hints.append(_("Vorige eigene Unit gesichert: {path}").format(path=bak))
            # Nur die Links dieser Benutzer-Unit; der laufende Prozess läuft weiter (gleicher Unit-Name).
            _ok(ctx, ["disable", DISCOVER_UNIT])
            os.unlink(unit_path)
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

    # 6. Tray-Autostart.
    if res.autostart_changed:
        step(_("Tray-Autostart schreiben: {path}").format(path=autostart_path))
        try:
            if autostart_current:  # eigene, ältere Fassung vorher sichern
                bak = (
                    ctx.paths.state_dir
                    / "backup"
                    / f"autostart-{ctx.clock().strftime('%Y%m%d-%H%M%S')}.desktop"
                )
                atomic_write_bytes(bak, autostart_current, mode=0o600)
                res.hints.append(_("Vorige Autostart-Datei gesichert: {path}").format(path=bak))
            atomic_write_bytes(autostart_path, autostart_text.encode("utf-8"), mode=0o644)
        except OSError as exc:
            res.errors.append(str(exc))
            return res

    # 7. Tray gleich starten (nur mit grafischer Sitzung).
    if not autostart_foreign and not autostart_off:
        _start_tray(ctx, res, step)
    return res


def _start_tray(ctx: SystemContext, res: InstallResult, step: Callable[[str], None]) -> None:
    from pwairplay.services.apply import _run

    later = _(
        "Der Tray startet bei der nächsten Anmeldung oder jetzt per Befehl pipewire-airplay-gui "
        "(bzw. über das Anwendungsmenü)."
    )
    env = dict(ctx.env)
    if not graphical_session(env):
        res.hints.append(_("Keine grafische Sitzung gefunden.") + " " + later)
        return
    try:
        if _run(ctx, tray_running_argv(), TRAY_START_TIMEOUT_S).ok:
            res.hints.append(
                _(
                    "Tray läuft schon – zum Aktualisieren beenden (Menü „Beenden“) und neu starten: pipewire-airplay-gui"
                )
            )
            return
        step(_("Tray starten (systemd-run --user, Unit {unit})").format(unit=TRAY_UNIT))
        started = _run(ctx, tray_start_argv(gui_command(env), env), TRAY_START_TIMEOUT_S)
    except PwairplayError as exc:
        res.hints.append(_("Tray nicht gestartet ({detail}).").format(detail=exc) + " " + later)
        return
    if started.ok:
        res.tray_started = True
        res.hints.append(_("Tray gestartet."))
    else:
        detail = started.stderr.strip()[:200] or f"Exit {started.returncode}"
        res.hints.append(_("Tray nicht gestartet ({detail}).").format(detail=detail) + " " + later)


def _ok(ctx: SystemContext, args: list[str]) -> None:
    from pwairplay.services.apply import _check, _systemctl

    _check(_systemctl(ctx, *args), "systemctl --user " + " ".join(args))
