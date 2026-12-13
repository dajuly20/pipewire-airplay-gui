"""Kommandozeile airplayctl (argparse), Text- und JSON-Ausgabe.

Exit-Codes: 0 = Bericht erzeugt (auch mit Hinweisen), 1 = Fehler (z. B. python3-gi fehlt, Zeitlimit,
PwairplayError; eine Zeile auf stderr, kein Traceback), 2 = Aufruf falsch (argparse, ohne Befehl),
3 = PipeWire nicht erreichbar, 4 = Discover-Prozess läuft nicht (noch nicht ausgelöst), 5 = Avahi nicht erreichbar, 78 = Config ungültig (EX_CONFIG aus sysexits.h;
Review S1-5, statt 2, damit sich das nicht mit Aufruffehlern deckt). Treffen mehrere zu: 3 → 5 → 78.

Textausgabe: fremde Zeichen (Dienstnamen, Rechnernamen, Programmtitel …) laufen durch ``safe_text``; Steuer-,
Format- und Trennzeichen (Unicode Cc/Cf/Zl/Zp) erscheinen als ``\\uXXXX``. JSON: zusätzlich C1-Steuerzeichen
(U+0080–U+009F) und U+2028/U+2029 als ``\\uXXXX`` (C0 maskiert ``json`` selbst).

Abbrüche: BrokenPipeError (z. B. ``airplayctl status | head -1``) → Exit 1 ohne Traceback, Strg+C → Exit 130.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import sys
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from pwairplay import __version__
from pwairplay.control import emergency
from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.model import StatusReport, Target

if TYPE_CHECKING:
    from pwairplay.services.apply import ApplyResult
    from pwairplay.services.busy import BusyOutput
    from pwairplay.services.linkstate import LinkSnapshot, ReconnectResult
    from pwairplay.services.visibility import VisibilityChange
    from pwairplay.system.context import SystemContext

PROG = "airplayctl"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CONFIG = 78  # EX_CONFIG
EXIT_PIPEWIRE = 3
EXIT_DISCOVER = 4  # DiscoverNotRunning (ADR-0001/-0002); wird erst mit apply/check ausgelöst
EXIT_AVAHI = 5
EXIT_INTERRUPTED = 130  # 128 + SIGINT

STATUS_TIMEOUT_S = 25.0
TIMEOUT_MIN_S = 0.5
TIMEOUT_MAX_S = 60.0


#: Steuer-, Format-, Zeilen- und Absatztrennzeichen (U+2028/U+2029 brechen sonst Zeilen um) und einzelne
#: Surrogate (ungültiges UTF-8 in Pfaden, surrogateescape) – die ließen sich sonst nicht ausgeben.
_MASKED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})


def safe_text(s: str) -> str:
    """Steuer-, Format- und Trennzeichen (Unicode Cc/Cf/Zl/Zp, z. B. ESC, Zeilenumbruch, RLO, U+2028) als
    ``\\uXXXX`` ausgeben."""
    out = []
    for ch in s:
        if unicodedata.category(ch) in _MASKED_CATEGORIES:
            cp = ord(ch)
            out.append(f"\\u{cp:04x}" if cp <= 0xFFFF else f"\\U{cp:08x}")
        else:
            out.append(ch)
    return "".join(out)


def dump_json(data: object, out: TextIO) -> None:
    """JSON (UTF-8, eingerückt) mit maskierten C1-Steuerzeichen, U+2028/U+2029 und einzelnen Surrogaten
    (surrogateescape aus Pfaden); bleibt gültiges JSON mit gleichem Inhalt und lässt sich immer als UTF-8
    schreiben."""
    text = json.dumps(data, ensure_ascii=False, indent=2)
    out.write(
        "".join(
            f"\\u{ord(c):04x}"
            if 0x80 <= ord(c) <= 0x9F or c in "\u2028\u2029" or 0xD800 <= ord(c) <= 0xDFFF
            else c
            for c in text
        )
    )
    out.write("\n")


def _timeout_arg(value: str) -> float:
    try:
        v = float(value.strip().replace(",", "."))  # deutsches Komma: 0,5
    except ValueError:
        raise argparse.ArgumentTypeError(_("keine Zahl: {value}").format(value=value)) from None
    if not math.isfinite(v) or not TIMEOUT_MIN_S <= v <= TIMEOUT_MAX_S:
        raise argparse.ArgumentTypeError(
            _("erlaubt sind {min} bis {max} Sekunden").format(
                min=f"{TIMEOUT_MIN_S:g}".replace(".", ","), max=f"{TIMEOUT_MAX_S:g}"
            )
        )
    return v


def build_parser() -> argparse.ArgumentParser:
    """Argument-Parser für airplayctl bauen."""
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=_("PipeWire AirPlay GUI (RAOP) – Kommandozeile."),
    )
    parser.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    sub = parser.add_subparsers(dest="command", metavar=_("BEFEHL"))
    p_status = sub.add_parser("status", help=_("AirPlay-Ziele, Adressen und Ausgänge anzeigen (nur lesend)"))
    p_status.add_argument("--json", action="store_true", help=_("Ausgabe als JSON (schema_version 1)"))
    p_status.add_argument(
        "--timeout",
        type=_timeout_arg,
        default=6.0,
        help=_("Suchzeit für Avahi in Sekunden, 0,5 bis 60 (Standard 6)"),
    )
    p_check = sub.add_parser(
        "check",
        help=_("Voraussetzungen, alte Einrichtung, Suchdienst und Firewall prüfen (nur lesend)"),
    )
    p_check.add_argument("--json", action="store_true", help=_("Ausgabe als JSON (schema_version 1)"))
    p_apply = sub.add_parser(
        "apply",
        help=_("Regeln erzeugen und nur den eigenen Suchdienst neu starten; ohne --yes nur Probelauf"),
        description=_(
            "Erzeugt die Discover-Config (stream.rules mit reparierten Adressen und festen Ausgangsnamen) und "
            "startet nur pipewire-airplay-gui-discover.service neu, wenn sie sich geändert hat. Ohne --yes "
            "wird nur angezeigt, was passieren würde. PipeWire, pipewire-pulse und WirePlumber werden nie "
            "neu gestartet."
        ),
    )
    p_apply.add_argument("--yes", action="store_true", help=_("wirklich ausführen (sonst Probelauf)"))
    p_apply.add_argument(
        "--force",
        action="store_true",
        help=_(
            "auch neu starten, wenn gerade Ton über einen eigenen AirPlay-Ausgang läuft (der bricht kurz ab)"
        ),
    )
    p_apply.add_argument("--quiet", action="store_true", help=_("Probelauf ohne die vollständige Config"))
    p_apply.add_argument("--json", action="store_true", help=_("Ergebnis als JSON (schema_version 1)"))
    p_inst = sub.add_parser(
        "install",
        help=_("prüfen, alte Einrichtung entfernen, Suchdienst einrichten und starten; ohne --yes Probelauf"),
        description=_(
            "Prüft die Voraussetzungen, entfernt die alte Einrichtung aus setup-airplay.sh (mit Sicherung), "
            "legt die eigene User-Unit an, schaltet sie ein und startet sie über apply. Ohne --yes nur "
            "Probelauf. PipeWire, pipewire-pulse und WirePlumber werden nie neu gestartet."
        ),
    )
    p_inst.add_argument("--yes", action="store_true", help=_("wirklich ausführen (sonst Probelauf)"))
    p_inst.add_argument(
        "--force",
        action="store_true",
        help=_("auch ausführen, wenn gerade Ton über einen betroffenen Dienst läuft"),
    )
    p_ens = sub.add_parser(
        "ensure",
        help=_("Einrichtung sicherstellen (Config, Suchdienst ein und an); idempotent, ohne Neustart"),
        description=_(
            "Erzeugt eine fehlende Discover-Config, schaltet den eigenen Suchdienst ein und startet ihn, wenn er "
            "steht (nie restart). Nach der Paketinstallation erledigt das die Unit selbst beim ersten Start "
            "(--prestart). Ohne Unit (pipx) wie install --yes; maskiert (nach uninstall) → nichts, Hinweis. "
            "PipeWire, pipewire-pulse und WirePlumber werden nie angefasst."
        ),
    )
    p_ens.add_argument(
        "--prestart",
        action="store_true",
        help=_("nur für ExecStartPre der Unit: nur die Config sicherstellen, kein systemctl"),
    )
    p_ens.add_argument(
        "--refresh",
        action="store_true",
        help=_(
            "zusätzlich apply, wenn neue Geräte noch keinen eigenen Ausgang airplay.<id> haben (startet nur den "
            "eigenen Suchdienst neu, nicht bei hörbarem Ton)"
        ),
    )
    p_ens.add_argument("--quiet", action="store_true", help=_("nur Warnungen und Fehler ausgeben"))
    p_ens.add_argument("--json", action="store_true", help=_("Ergebnis als JSON (schema_version 1)"))
    p_un = sub.add_parser(
        "uninstall",
        help=_("alte Einrichtung (setup-airplay.sh) und eigene Dateien entfernen; ohne --yes nur Probelauf"),
        description=_(
            "Entfernt raop-discover.conf, raop-music-assistant.service/.conf aus setup-airplay.sh und die "
            "eigenen Dateien von pipewire-airplay-gui. Ohne --yes wird nur angezeigt, was passieren würde. "
            "Vorher wird alles nach ~/.local/state/pipewire-airplay-gui/backup/<zeitstempel>/ gesichert. "
            "PipeWire, pipewire-pulse und WirePlumber werden nie neu gestartet (Ton und Mikro bleiben ungestört)."
        ),
    )
    p_un.add_argument("--yes", action="store_true", help=_("wirklich ausführen (sonst Probelauf)"))
    p_un.add_argument(
        "--force",
        action="store_true",
        help=_("auch ausführen, wenn über einen zu stoppenden Dienst gerade Ton läuft (der bricht dann ab)"),
    )
    p_un.add_argument(
        "--restore",
        metavar=_("SICHERUNG"),
        type=Path,
        help=_("Sicherungsordner zurückschreiben (wirkt nur mit --yes)"),
    )
    p_un.add_argument("--json", action="store_true", help=_("Bericht als JSON (schema_version 2)"))
    p_hide = sub.add_parser(
        "hide",
        help=_("Ziele ausblenden (kein Ausgang); ohne --yes nur Probelauf"),
        description=_(
            "Blendet Ziele aus: sie bekommen keinen Ausgang mehr (auch nicht im Sound-Menü), bleiben in "
            "airplayctl status aber sichtbar. Gespeichert in settings.yaml (rules.hide_ids), danach apply "
            "(nur der eigene Suchdienst startet neu, nie PipeWire). IDs zeigt airplayctl status."
        ),
    )
    p_hide.add_argument("ids", nargs="*", metavar="ID", help=_("Ziel-ID(s) aus airplayctl status"))
    p_hide.add_argument(
        "--direct",
        action="store_true",
        help=_("Schnellwahl: alle Direktwege ausblenden, nur Ziele über Music Assistant anzeigen"),
    )
    p_show = sub.add_parser(
        "show",
        help=_("ausgeblendete Ziele wieder einblenden; ohne --yes nur Probelauf"),
        description=_(
            "Blendet Ziele wieder ein (settings.yaml), danach apply. Was config.yaml ausblendet, bleibt aus "
            "(dort von Hand ändern)."
        ),
    )
    p_show.add_argument("ids", nargs="*", metavar="ID", help=_("Ziel-ID(s) aus airplayctl status"))
    p_show.add_argument(
        "--all", action="store_true", help=_("alle vom Programm ausgeblendeten Ziele wieder einblenden")
    )
    p_rep = sub.add_parser(
        "repair",
        help=_("Mikro und Ton reparieren, ohne PipeWire neu zu starten; ohne --yes nur Probelauf (misst)"),
        description=_(
            "Misst den Pegel aller ALSA-Mikrofone (bis 5 s, parallel). Liefert eines keine Samples oder nur "
            "digitale Null, wird das Profil seiner Karte aus- und wieder eingeschaltet, das Standard-Mikro "
            "wieder gesetzt und die Stummschaltung gelöst. Außerdem werden Audio-Dienste von Chrome und der "
            "Claude-App beendet, die älter sind als der laufende Audio-Daemon (genau per PID; sie starten von "
            "selbst neu). Ohne --yes nur Probelauf. PipeWire, pipewire-pulse und WirePlumber laufen weiter."
        ),
    )
    p_rep.add_argument("--yes", action="store_true", help=_("wirklich reparieren (sonst Probelauf)"))
    p_rep.add_argument("--json", action="store_true", help=_("Ergebnis als JSON"))
    emergency.add_parser(sub)
    p_rec = sub.add_parser(
        "reconnect",
        help=_("AirPlay-Ausgang neu mit dem Gerät verbinden (nur dieser Ausgang, kein Neustart)"),
        description=_(
            "Beendet die RAOP-Sitzung eines eigenen AirPlay-Ausgangs (pactl suspend-sink) und wartet bis 12 s, "
            "bis die neue Verbindung zum Gerät steht. Hilft, wenn das Gerät ohne Strom oder im Standby war und der "
            "Ausgang danach nicht mehr spielt. Unterbricht nur diesen einen Ausgang kurz; PipeWire und der "
            "Suchdienst laufen weiter."
        ),
    )
    p_rec.add_argument("target", metavar="ZIEL", help=_("Ziel-ID (airplayctl status) oder airplay.<id>"))
    p_rec.add_argument(
        "--if-zombie",
        action="store_true",
        help=_(
            "nur eingreifen, wenn der Ausgang läuft und keine Verbindung zum Gerät hat (für die Automatik); "
            "sonst nichts tun"
        ),
    )
    p_rec.add_argument("--json", action="store_true", help=_("Ergebnis als JSON"))
    for p in (p_hide, p_show):
        p.add_argument(
            "--yes", action="store_true", help=_("wirklich speichern und anwenden (sonst Probelauf)")
        )
        p.add_argument(
            "--no-apply",
            action="store_true",
            help=_(
                "nur settings.yaml schreiben, Suchdienst nicht neu starten (später: airplayctl apply --yes)"
            ),
        )
        p.add_argument(
            "--force",
            action="store_true",
            help=_(
                "auch neu starten, wenn gerade Ton über einen eigenen AirPlay-Ausgang läuft; bei --direct auch, "
                "wenn kein Ziel über Music Assistant gefunden wird"
            ),
        )
        p.add_argument("--json", action="store_true", help=_("Ergebnis als JSON (schema_version 1)"))
    return parser


def exit_code(report: StatusReport) -> int:
    codes = {i.code for i in report.issues}
    if "pipewire_unavailable" in codes:
        return EXIT_PIPEWIRE
    if "avahi_unavailable" in codes:
        return EXIT_AVAHI
    if codes & {"config_invalid", "config_too_new"}:
        return EXIT_CONFIG
    return EXIT_OK


def _live_context() -> SystemContext:
    from pwairplay.system.context import SystemContext

    return SystemContext.live()


def cmd_status(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    *,
    proc_root: Path = Path("/proc"),
    traffic_file: Path | None = None,
) -> int:
    from pwairplay.config import status_config
    from pwairplay.services import linkstate, traffic
    from pwairplay.state import build_status, to_json
    from pwairplay.system.ops import run_sync

    tfile = traffic.TRAFFIC_FILE if traffic_file is None else traffic_file

    try:
        ctx = make_ctx()
    except ImportError as exc:
        print(
            _(
                "airplayctl: Python-GObject (gi) mit Gio fehlt ({detail}). Bitte python3-gi installieren."
            ).format(detail=safe_text(str(exc))),
            file=err,
        )
        return EXIT_ERROR
    from dataclasses import replace

    from pwairplay.services import program_state
    from pwairplay.services.apply import discover_status

    cfg, cfg_issues = status_config(ctx.paths)
    state = program_state.load(ctx.paths)
    # S3-2/S3-14 (ADR-0007): Zählerstand vor und nach dem Bericht – dauert der länger als 2 s, gibt es schon beim
    # ersten Aufruf eine Rate; sonst aus dem Verlauf der vorigen Abfrage.
    tracker = traffic.load_tracker(ctx.paths)
    tracker.observe(traffic.read_sample(tfile))
    report = run_sync(
        build_status(ctx, cfg, known=state.targets, config_issues=cfg_issues, timeout=args.timeout),
        ctx.loop,
        timeout=STATUS_TIMEOUT_S + args.timeout,
    )
    if report.pipewire_version is not None:
        # Suchdienst-Zustand nicht ermittelbar: bleibt „none“
        with contextlib.suppress(PwairplayError):
            report = replace(report, discover=discover_status(ctx, report, cfg, state))
    # S3-11: RTSP-Verbindung je eigenem Ausgang (nur lesend aus /proc des Suchdienstes)
    # Neustart steht an (Config auf der Platte ≠ laufende Config): link bleibt unknown (Review S3-11 B1).
    from pwairplay.services.hide_now import apply_pending

    pid = report.discover.pid
    pending = bool(pid) and apply_pending(ctx, pid)
    lctx = linkstate.read_context(pid, proc_root, pending=pending)
    report = linkstate.annotate(report, lctx)
    tracker.observe(traffic.read_sample(tfile))
    report = traffic.annotate(report, tracker, rule_ips=lctx.rule_ips, main_pid=pid)
    traffic.save_tracker(ctx.paths, tracker)
    if args.json:
        dump_json(to_json(report), out)
    else:
        out.write(format_status(report))
    return exit_code(report)


def format_reconnect(res: ReconnectResult) -> str:
    """Textausgabe von ``airplayctl reconnect``."""

    def snap(s: LinkSnapshot | None) -> str:
        if s is None:
            return "?"
        return f"{s.state or _('fehlt')}, {s.link}"

    lines = []
    if res.ok and res.code == "not_zombie":
        lines.append(_("{sink}: kein Zombie, nichts getan").format(sink=res.sink))
    elif res.ok:
        lines.append(_("{sink}: neu verbunden").format(sink=res.sink))
    else:
        lines.append(_("{sink}: nicht neu verbunden").format(sink=res.sink))
    if res.before is not None or res.after is not None:
        lines.append("  " + _("vorher: {b}; nachher: {a}").format(b=snap(res.before), a=snap(res.after)))
    if res.waited_s:
        lines.append("  " + _("gewartet: {s:.1f} s").format(s=res.waited_s))
    if res.note:
        lines.append("  " + res.note)
    if res.error:
        lines.append("  " + _("Fehler: {e}").format(e=res.error))
    return "\n".join(safe_text(line) for line in lines) + "\n"


def cmd_reconnect(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    *,
    proc_root: Path = Path("/proc"),
) -> int:
    """``airplayctl reconnect <id> [--if-zombie]`` (S3-11). Exit 0 = verbunden, verbindet beim nächsten Abspielen oder
    (``--if-zombie``) kein Zombie (``code = "not_zombie"``);
    4 = Suchdienst läuft nicht; 1 = unbekannter/fremder Ausgang, pactl-Fehler oder nach dem Warten nicht verbunden."""
    from pwairplay.config import status_config
    from pwairplay.services import linkstate, program_state
    from pwairplay.services.apply import unit_info

    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR
    cfg, _issues = status_config(ctx.paths)
    state = program_state.load(ctx.paths)
    info = unit_info(ctx)
    res = linkstate.reconnect(
        ctx,
        args.target,
        ports=linkstate.known_ports(state.targets, cfg),
        main_pid=info.main_pid if info.active else None,
        if_zombie=args.if_zombie,
        proc_root=proc_root,
    )
    if args.json:
        dump_json(res.to_json(), out)
    else:
        out.write(format_reconnect(res))
    if res.ok:
        return EXIT_OK
    return EXIT_DISCOVER if res.code == "discover_not_running" else EXIT_ERROR


def cmd_uninstall(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    geteuid: Callable[[], int] = os.geteuid,
) -> int:
    """uninstall bzw. uninstall --restore: ohne --yes Probelauf, mit --yes ausführen (Fehler → 1).

    Als root: Abbruch (Exit 1). Der Sicherungsordner steht sofort nach dem Anlegen auf stderr. Strg+C während
    der Ausführung: Teilbericht mit „Zurückholen: …“ und Exit 130.
    """
    from pwairplay.services import uninstall as un

    un.refuse_root(geteuid())
    try:
        ctx = make_ctx()
    except ImportError as exc:
        print(
            _(
                "airplayctl: Python-GObject (gi) mit Gio fehlt ({detail}). Bitte python3-gi installieren."
            ).format(detail=safe_text(str(exc))),
            file=err,
        )
        return EXIT_ERROR
    if args.restore is not None:
        plan = un.plan_restore(ctx, args.restore)
    else:
        plan = un.plan_uninstall(ctx, force=args.force)
    plan.force = args.force

    def announce(path: Path) -> None:
        print(safe_text(_("Sicherung angelegt: {dir}").format(dir=path)), file=err, flush=True)

    code = EXIT_OK
    if args.yes:
        try:
            un.execute(ctx, plan, on_backup=announce)
        except KeyboardInterrupt:
            plan.interrupt()
            code = EXIT_INTERRUPTED
    if args.json:
        dump_json(un.to_json(plan), out)
    else:
        out.write("\n".join(safe_text(line) for line in un.format_text(plan).splitlines()) + "\n")
    if code == EXIT_OK and not plan.ok:
        code = EXIT_ERROR
    return code


def _make_ctx_or_fail(err: TextIO, make_ctx: Callable[[], SystemContext]) -> SystemContext | None:
    try:
        return make_ctx()
    except ImportError as exc:
        print(
            _(
                "airplayctl: Python-GObject (gi) mit Gio fehlt ({detail}). Bitte python3-gi installieren."
            ).format(detail=safe_text(str(exc))),
            file=err,
        )
        return None


def _error_exit(exc: PwairplayError) -> int:
    return {
        "pipewire_unavailable": EXIT_PIPEWIRE,
        "avahi_unavailable": EXIT_AVAHI,
        "config_invalid": EXIT_CONFIG,
        "config_too_new": EXIT_CONFIG,
    }.get(exc.code, EXIT_ERROR)


def cmd_check(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
) -> int:
    """check: nur lesend; Exit 0, wenn alle Voraussetzungen da sind, sonst 1."""
    from pwairplay.services import check as chk

    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR
    rep = chk.run_check(ctx)
    if args.json:
        dump_json(chk.to_json(rep), out)
    else:
        out.write("\n".join(safe_text(line) for line in chk.format_text(rep).splitlines()) + "\n")
    return EXIT_OK if rep.ok else EXIT_ERROR


def format_apply(res: ApplyResult, *, show_conf: bool = True) -> str:
    """Bericht von apply (Probelauf oder Ausführung)."""
    from pwairplay.services.discover import DISCOVER_UNIT

    lines: list[str] = []
    head = _("Probelauf (nichts geändert, mit --yes ausführen)") if res.dry_run else _("apply")
    lines.append(head + ":")
    if res.transition:
        lines.append(
            "  "
            + _(
                "Übergang: raop-discover läuft noch im Haupt-PipeWire. Ziele, die es bedient, bekommen keine eigene "
                "Regel (keine Duplikate); ohne Auffangregel. Benutzt wird {path} (verschwindet beim Rechnerstart, "
                "danach gilt die volle Config)."
            ).format(path=res.active_path)
        )
    for c in res.plan.targets:
        lines.append(
            "  "
            + _("eigener Ausgang {node}: {name} → {ip} (Dienst {service})").format(
                node="airplay." + c.id, name=c.name, ip=c.ip, service=c.service_name
            )
        )
    why_text = {
        "hidden": _("ausgeblendet"),
        "legacy": _("bedient das alte Modul im Haupt-PipeWire"),
        "no_address": _("keine gültige Adresse"),
    }
    for c, why in res.plan.skipped:
        lines.append(
            "  " + _("kein eigener Ausgang: {name} ({why})").format(name=c.name, why=why_text.get(why, why))
        )
    for host, ip in res.plan.hosts:
        lines.append("  " + _("neue Dienste auf {host} → {ip}").format(host=host, ip=ip))
    if not res.transition:
        lines.append("  " + _("Auffangregel: unbekannte Geräte (nur IPv4) bekommen einen Ausgang"))
    lines.append(
        "  "
        + (
            _("Config {path}: geändert").format(path=res.active_path)
            if res.active_changed
            else _("Config {path}: unverändert").format(path=res.active_path)
        )
    )
    if res.transition and res.full_changed:
        lines.append("  " + _("volle Config für nach dem Rechnerstart wird ebenfalls geschrieben"))
    if res.missing_before:
        lines.append(
            "  "
            + _("eigene Ausgänge fehlen (Config unverändert, z. B. nach Netzwechsel): {names}").format(
                names=", ".join(res.missing_before)
            )
        )
    if res.need_restart:
        verb = "restart" if res.unit.active else "start"
        lines.append(
            "  "
            + (
                _("würde ausführen: systemctl --user {verb} {unit}")
                if res.dry_run
                else _("ausgeführt: systemctl --user {verb} {unit}")
            ).format(verb=verb, unit=DISCOVER_UNIT)
        )
    elif res.deferred_reason == "airplay_in_use":
        lines.append(
            "  "
            + _(
                "kein Neustart: über AirPlay läuft gerade etwas ({what}); die Config ist geschrieben, der Neustart "
                "wird nachgeholt, sobald nichts mehr über AirPlay läuft (oder: airplayctl apply --yes)"
            ).format(
                what=", ".join(
                    sorted({f"{u.app} → {u.sink_label}" if u.app else u.sink_label for u in res.in_use})
                )
            )
        )
    elif res.deferred_reason == "bridge_only":
        lines.append(
            "  " + _("kein Neustart: nur Brücken-Duplikate (AirCast) neu, wirksam beim nächsten Neustart")
        )
    elif res.deferred:
        lines.append(
            "  "
            + (
                _("würde nur die ausgeblendeten Ausgänge entfernen, ohne Neustart des Suchdienstes")
                if res.dry_run
                else _("ohne Neustart des Suchdienstes; Neustart wird in einem ruhigen Moment nachgeholt")
            )
        )
    elif res.unit.loaded:
        lines.append("  " + _("kein Neustart nötig"))
    for name in res.removed_outputs:
        lines.append("  " + _("Ausgang entfernt: {node}").format(node=name))
    for tid in res.bridge_hidden:
        lines.append(
            "  "
            + _("Brücken-Duplikat (AirCast) ausgeblendet: {id} (★ im Fenster schaltet es wieder ein)").format(
                id=tid
            )
        )
    if res.suspended:
        lines.append(
            "  "
            + _("vor dem Neustart suspendiert (RTSP-TEARDOWN): {list}").format(list=", ".join(res.suspended))
        )
    for o in res.routing_restored:
        what = _("Standardausgang") if o.kind == "default" else (o.app or f"#{o.serial}")
        if o.action == "restored":
            lines.append("  " + _("zurückgeholt: {what} → {node}").format(what=what, node=o.sink_name))
        else:
            lines.append("  " + _("unverändert: {what} → {node}").format(what=what, node=o.sink_name))
    for r in res.routing_gone:
        lines.append(
            "  "
            + _(
                "Hinweis: {app} lief vorher über {node}, gibt es nach dem Neustart nicht mehr (Programm beendet?)"
            ).format(app=r.app, node=r.sink_name)
        )
    if res.dry_run:
        for name in res.legacy_to_remove:
            lines.append("  " + _("würde Ausgang der alten Einrichtung entfernen: {node}").format(node=name))
    for name in res.legacy_removed:
        lines.append("  " + _("Ausgang der alten Einrichtung entfernt: {node}").format(node=name))
    for mv in res.default_planned if res.dry_run else ():
        lines.append(
            "  " + _("würde Standardausgang umstellen: {old} → {new}").format(old=mv.old, new=mv.new_label)
        )
    for mv in res.default_moved:
        lines.append("  " + _("Standardausgang → {new} (vorher {old})").format(new=mv.new_label, old=mv.old))
    if res.pid:
        lines.append("  " + _("Suchdienst läuft, PID {pid}").format(pid=res.pid))
    for v in res.volumes:
        before = "?" if v.before is None else f"{round(v.before * 100)} %"
        lines.append(
            "  "
            + _("Lautstärke {node}: {before} → {after} %").format(
                node=v.node_name, before=before, after=round(v.after * 100)
            )
        )
    for m in res.missing_outputs:
        lines.append("  " + _("Warnung: Ausgang {node} fehlt noch (Gerät im Standby?)").format(node=m))
    for w in res.warnings:
        lines.append("  " + _("Warnung: {text}").format(text=w))
    if res.error:
        lines.append(_("Fehler: {text}").format(text=res.error))
        if res.rolled_back:
            lines.append("  " + _("vorige Config wiederhergestellt"))
        if res.journal:
            lines.append("  " + _("Journal:"))
            lines.extend("    " + line for line in res.journal.splitlines())
    if res.dry_run and show_conf:
        lines.append("")
        lines.append(_("Erzeugte Config ({path}):").format(path=res.active_path))
        lines.extend(res.active_text.rstrip("\n").splitlines())
    return "\n".join(safe_text(line) for line in lines) + "\n"


def cmd_apply(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    geteuid: Callable[[], int] = os.geteuid,
) -> int:
    from pwairplay.services import uninstall as un
    from pwairplay.services.apply import apply

    un.refuse_root(geteuid())
    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR
    try:
        res = apply(
            ctx, yes=args.yes, force=args.force, on_step=lambda t: print(safe_text(t), file=err, flush=True)
        )
    except PwairplayError as exc:
        code = _error_exit(exc)
        if getattr(args, "json", False):
            busy = tuple(getattr(exc, "busy_outputs", ()))
            dump_json(
                {
                    "schema_version": VISIBILITY_SCHEMA,
                    "command": "apply",
                    "ok": False,
                    "exit_code": code,
                    "apply": apply_json(None, busy_outputs=busy, error=str(exc)),
                    "error": {"code": exc.code, "message": str(exc)},
                },
                out,
            )
        else:
            print(f"{PROG}: {safe_text(str(exc))}", file=err)
        return code
    code = EXIT_OK if res.ok else EXIT_ERROR
    if getattr(args, "json", False):
        dump_json(
            {
                "schema_version": VISIBILITY_SCHEMA,
                "command": "apply",
                "ok": code == EXIT_OK,
                "exit_code": code,
                "apply": apply_json(res),
                "error": None if res.ok else {"code": "apply_failed", "message": res.error or ""},
            },
            out,
        )
        return code
    out.write(format_apply(res, show_conf=not args.quiet))
    return code


def cmd_install(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    geteuid: Callable[[], int] = os.geteuid,
) -> int:
    from pwairplay.services import check as chk
    from pwairplay.services import uninstall as un
    from pwairplay.services.install import install

    un.refuse_root(geteuid())
    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR

    def announce(path: object) -> None:
        print(safe_text(_("Sicherung angelegt: {dir}").format(dir=path)), file=err, flush=True)

    res = install(
        ctx,
        yes=args.yes,
        force=args.force,
        on_step=lambda t: print(safe_text("== " + t), file=err, flush=True),
        on_backup=announce,
    )
    out.write(chk.format_text(res.check))
    out.write("\n" + _("Alte Einrichtung:") + "\n")
    out.write(
        "\n".join(safe_text("  " + line) for line in un.format_text(res.legacy_plan).splitlines()) + "\n"
    )
    out.write(
        "\n"
        + (
            _("Unit {path}: wird geschrieben").format(path=res.unit_path)
            if res.unit_changed
            else _("Unit {path}: unverändert").format(path=res.unit_path)
        )
        + "\n"
    )
    if res.dry_run and res.unit_changed:
        out.write("".join(safe_text("  " + line) + "\n" for line in res.unit_text.splitlines()))
    if res.apply is not None:
        out.write("\n" + format_apply(res.apply))
    if res.autostart_path:
        out.write(
            safe_text(
                _("Tray-Autostart {path}: wird geschrieben").format(path=res.autostart_path)
                if res.autostart_changed
                else _("Tray-Autostart {path}: unverändert").format(path=res.autostart_path)
            )
            + "\n"
        )
    for h in res.hints:
        out.write(safe_text(_("Hinweis: {text}").format(text=h)) + "\n")
    for e in res.errors:
        out.write(safe_text(_("Fehler: {text}").format(text=e)) + "\n")
    if res.dry_run and not res.errors:
        out.write(_("Probelauf: nichts geändert. Ausführen mit: airplayctl install --yes") + "\n")
    return EXIT_OK if res.ok else EXIT_ERROR


def cmd_ensure(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    geteuid: Callable[[], int] = os.geteuid,
) -> int:
    """ensure: Exit 0 = eingerichtet (bzw. Config vorhanden), 1 = Fehler. ``--prestart`` braucht kein gi."""
    from pwairplay.services import ensure as ens
    from pwairplay.services import uninstall as un
    from pwairplay.system.paths import Paths

    un.refuse_root(geteuid())
    if args.prestart:
        res = ens.prestart(Paths.from_env(), make_ctx)
    else:
        ctx = _make_ctx_or_fail(err, make_ctx)
        if ctx is None:
            return EXIT_ERROR
        res = ens.ensure(
            ctx,
            refresh=args.refresh,
            on_step=None
            if args.json or args.quiet
            else lambda t: print(safe_text("== " + t), file=err, flush=True),
        )
    if args.json:
        dump_json(ens.to_json(res), out)
    else:
        text = ens.format_text(res)
        if args.quiet:
            text = "".join(
                line + "\n"
                for line in text.splitlines()
                if line.startswith((_("Warnung: {text}").split("{")[0], _("Fehler: {text}").split("{")[0]))
            )
        # ExecStartPre: Ausgabe landet im Journal der Unit.
        out.write("\n".join(safe_text(line) for line in text.splitlines()) + ("\n" if text else ""))
    return EXIT_OK if res.ok else EXIT_ERROR


def cmd_repair(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
) -> int:
    """repair: Exit 0 = nichts zu tun bzw. alles repariert (Probelauf: Plan erstellt), 1 = nicht alles
    repariert/Fehler, 3 = PipeWire nicht erreichbar."""
    from pwairplay.services import repair as rp

    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR
    rep = rp.repair(ctx, yes=bool(args.yes))
    if args.json:
        dump_json(rep.to_json(), out)
    else:
        out.write("\n".join(safe_text(line) for line in rp.format_text(rep).splitlines()) + "\n")
    if rep.error is not None and rep.error[0] == "pipewire_unavailable":
        return EXIT_PIPEWIRE
    return EXIT_OK if rep.ok else EXIT_ERROR


def cmd_emergency(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
) -> int:
    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR
    from pwairplay.services import repair as rp

    return emergency.cmd(
        args,
        out,
        err,
        lambda: ctx,
        dump_json,
        safe_text,
        repair=lambda c: rp.repair(c, yes=True),
        format_repair=rp.format_text,
    )


# ---------------------------------------------------------------- hide / show


VISIBILITY_SCHEMA = 1


def _moves_json(applied: ApplyResult | None, attr: str) -> list[dict[str, str]]:
    moves = getattr(applied, attr, None) if applied is not None else None
    return [m.to_json() for m in moves or ()]


def apply_json(
    applied: ApplyResult | None, *, busy_outputs: Sequence[BusyOutput] = (), error: str | None = None
) -> dict[str, object]:
    """``apply``-Objekt in JSON von hide/show/apply: ``dry_run``, ``ok``, ``busy`` (belegt → nicht angewendet),
    ``busy_outputs`` (Liste ``{node_id, node_name, target_id, name, reason: audible|unmeasured, peak, streams}``),
    ``deferred`` (Neustart wird nachgeholt; ausgeblendete Ausgänge direkt entfernt), ``removed_outputs``,
    ``not_removed``, ``need_restart``, ``restarted``, ``started``, ``rolled_back``, ``missing_outputs``, ``error``.
    S3-1: ``deferred_reason`` (``airplay_in_use`` | ``bridge_only`` | ``null``; nur bei ``ensure --refresh``),
    ``in_use`` (``[{kind: stream|default|unreadable, node_name, name, app, stream_state}]``), ``bridge_hidden``
    (eben ausgeblendete Ziel-IDs), ``bridge_outputs``, ``suspended`` (vor dem Neustart suspendierte Ausgänge),
    ``routing_saved`` (``{default_sink, streams: [{stream_id, serial, app, node_name}]}`` oder ``null``),
    ``routing_restored``/``routing_failed`` (``[{kind: default|stream, node_name, app, serial, action:
    restored|unchanged, reason: sink_missing|sink_not_expected|no_serial|command_failed|not_confirmed|unreadable,
    detail, sink_state}]``), ``routing_gone`` (``[{stream_id, serial, app, node_name}]``: Stream nach dem Neustart
    nicht mehr da, kein Fehler). Live-Bug 13.12.: ``restart_reason`` (``config_changed`` | ``not_running`` |
    ``pending`` | ``outputs_missing`` | ``null``), ``missing_before`` (erwartete eigene Ausgänge, die vor apply bei
    unveränderter Config fehlten)."""
    blocked = applied is None and bool(busy_outputs)  # BusyStreaming: nicht angewendet
    outs = list(busy_outputs) if applied is None else list(applied.busy_outputs)  # mit --force: trotzdem
    return {
        "dry_run": applied.dry_run if applied else False,
        "ok": bool(applied and applied.ok),
        "busy": blocked,
        "busy_outputs": [b.to_json() for b in outs],
        "deferred": bool(applied and applied.deferred),
        "removed_outputs": list(applied.removed_outputs) if applied else [],
        "not_removed": list(applied.not_removed) if applied else [],
        "collateral": list(getattr(applied, "collateral", ())) if applied else [],
        "legacy_to_remove": list(getattr(applied, "legacy_to_remove", ())) if applied else [],
        "legacy_removed": list(getattr(applied, "legacy_removed", ())) if applied else [],
        "default_planned": _moves_json(applied, "default_planned"),
        "default_moved": _moves_json(applied, "default_moved"),
        "need_restart": bool(applied and applied.need_restart),
        "restarted": bool(applied and applied.restarted),
        "started": bool(applied and applied.started),
        "rolled_back": bool(applied and applied.rolled_back),
        "missing_outputs": list(applied.missing_outputs) if applied else [],
        "deferred_reason": applied.deferred_reason if applied else None,
        "restart_reason": applied.restart_reason if applied else None,
        "missing_before": list(applied.missing_before) if applied else [],
        "in_use": [u.to_json() for u in applied.in_use] if applied else [],
        "bridge_hidden": list(applied.bridge_hidden) if applied else [],
        "bridge_outputs": list(applied.bridge_outputs) if applied else [],
        "suspended": list(applied.suspended) if applied else [],
        "routing_saved": applied.routing_saved.to_json() if applied and applied.routing_saved else None,
        "routing_restored": [o.to_json() for o in applied.routing_restored] if applied else [],
        "routing_failed": [o.to_json() for o in applied.routing_failed] if applied else [],
        "routing_gone": [r.to_json() for r in applied.routing_gone] if applied else [],
        "error": applied.error if applied else error,
    }


def visibility_json(
    command: str,
    code: int,
    change: VisibilityChange | None,
    applied: ApplyResult | None,
    busy: bool,
    error: tuple[str, str] | None,
    busy_outputs: Sequence[BusyOutput] = (),
) -> dict[str, object]:
    """JSON von ``hide``/``show`` (``schema_version`` 1, stabile Felder für das Fenster):

    ``ok`` (= ``exit_code == 0``), ``exit_code``, ``command``, ``dry_run``, ``written`` (settings.yaml geändert),
    ``hidden_before``/``hidden_after``/``hidden_now``/``shown_now`` (IDs aus settings.yaml), ``locked``
    (ID → ``config``|``pattern``|``invalid``), ``unknown``, ``apply`` (``null`` ohne apply, sonst ``dry_run``,
    ``ok``, ``busy``, ``need_restart``, ``restarted``, ``started``, ``rolled_back``, ``missing_outputs``,
    ``error``) und ``error`` (``null`` oder ``{code, message}``; Codes z. B. ``config_invalid``,
    ``config_too_new``, ``no_music_assistant``, ``busy_streaming``, ``locked``, ``apply_failed``).
    Ohne Änderung (Fehler vor dem Speichern) sind die ID-Listen leer und ``written`` false."""
    ch = change
    return {
        "schema_version": VISIBILITY_SCHEMA,
        "command": command,
        "ok": code == EXIT_OK,
        "exit_code": code,
        "dry_run": ch.dry_run if ch else None,
        "written": bool(ch and ch.written),
        "hidden_before": sorted(ch.before) if ch else [],
        "hidden_after": sorted(ch.after) if ch else [],
        "hidden_now": sorted(ch.hidden_now) if ch else [],
        "shown_now": sorted(ch.shown_now) if ch else [],
        "locked": dict(sorted(ch.locked.items())) if ch else {},
        "unknown": list(ch.unknown) if ch else [],
        "apply": None
        if applied is None and not busy
        else apply_json(applied, busy_outputs=busy_outputs, error=error[1] if error else None),
        "error": None if error is None else {"code": error[0], "message": error[1]},
    }


def format_visibility(change: VisibilityChange, names: dict[str, str]) -> str:
    """Bericht von hide/show (Probelauf oder gespeichert)."""

    def label(ids: Iterable[str]) -> str:
        return ", ".join(f"{names[i]} ({i})" if i in names else i for i in sorted(ids))

    lock_text = {
        "config": _("in config.yaml festgelegt, dort ändern"),
        "pattern": _("durch ein Muster in rules.hide ausgeblendet"),
        "invalid": _("Konfiguration fehlerhaft"),
    }
    if change.dry_run:
        head = _("Probelauf (nichts geändert, mit --yes ausführen)")
    elif change.written:
        head = _("settings.yaml gespeichert")
    else:
        head = _("settings.yaml unverändert")
    lines = [head + ":"]
    if change.hidden_now:
        lines.append("  " + _("ausblenden: {list}").format(list=label(change.hidden_now)))
    if change.shown_now:
        lines.append("  " + _("einblenden: {list}").format(list=label(change.shown_now)))
    if not change.changed:
        lines.append("  " + _("nichts zu ändern"))
    for i, why in sorted(change.locked.items()):
        lines.append(
            "  " + _("bleibt ausgeblendet: {name} – {why}").format(name=label([i]), why=lock_text[why])
        )
    if change.unknown:
        lines.append(
            "  "
            + _("gerade nicht gefunden (trotzdem übernommen): {list}").format(list=", ".join(change.unknown))
        )
    lines.append("  " + _("vom Programm ausgeblendet: {list}").format(list=label(change.after) or _("keine")))
    return "\n".join(safe_text(line) for line in lines) + "\n"


def cmd_visibility(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext] = _live_context,
    geteuid: Callable[[], int] = os.geteuid,
) -> int:
    """hide/show: settings.yaml ändern (ohne --yes Probelauf), danach apply (außer --no-apply).

    Exit: 0 ok · 1 Fehler (apply gescheitert, Ton läuft ohne --force, kein MA-Ziel bei --direct, Einblenden
    gesperrt) · 2 Aufruf falsch · 3/5 PipeWire/Avahi nicht erreichbar · 78 Config fehlerhaft."""
    from pwairplay.config import ID_RE
    from pwairplay.errors import BusyStreaming
    from pwairplay.services import uninstall as un
    from pwairplay.services import visibility as vis
    from pwairplay.services.apply import apply, prepare, reprepare

    hide = args.command == "hide"
    bulk = args.direct if hide else args.all
    if bulk == bool(args.ids):
        flag = "--direct" if hide else "--all"
        print(
            f"{PROG} {args.command}: " + _("entweder Ziel-IDs oder {flag} angeben").format(flag=flag),
            file=err,
        )
        return EXIT_USAGE
    bad = [i for i in args.ids if not ID_RE.match(i)]
    if bad:
        print(
            f"{PROG} {args.command}: "
            + _("ungültige Ziel-ID {id} (siehe airplayctl status)").format(id=safe_text(bad[0])),
            file=err,
        )
        return EXIT_USAGE
    un.refuse_root(geteuid())
    ctx = _make_ctx_or_fail(err, make_ctx)
    if ctx is None:
        return EXIT_ERROR
    dry = not args.yes
    applied: ApplyResult | None = None
    change: VisibilityChange | None = None
    error: tuple[str, str] | None = None
    busy = False
    busy_outputs: tuple[BusyOutput, ...] = ()
    code = EXIT_OK
    targets: tuple[Target, ...] = ()
    try:
        prepared = prepare(ctx) if (bulk and hide) or not args.no_apply else None
        targets = prepared.report.targets if prepared is not None else ()
        if hide and args.direct:
            change = vis.only_music_assistant(ctx, targets, dry_run=dry, force=args.force)
        elif hide:
            change = vis.set_hidden(ctx, args.ids, True, targets=targets, dry_run=dry)
        elif args.all:
            change = vis.show_all(ctx, targets=targets, dry_run=dry)
        else:
            change = vis.set_hidden(ctx, args.ids, False, targets=targets, dry_run=dry)
        if prepared is not None and not args.no_apply:
            p2 = reprepare(ctx, prepared, vis.config_after(ctx, change))
            try:
                applied = apply(
                    ctx,
                    yes=args.yes,
                    force=args.force,
                    prepared=p2,
                    on_step=lambda t: print(safe_text(t), file=err, flush=True),
                    # Nur ausgeblendet → ohne Neustart, nur diese Ausgänge entfernen (S2-16)
                    # (die genannten bzw. alle ausgeblendeten IDs, auch wenn schon gespeichert, z. B. nach „belegt“;
                    # apply rechnet nur die heraus, die in der benutzten discover.conf noch einen Ausgang haben)
                    hide_now=(frozenset(args.ids) if hide and not args.direct else change.after)
                    if hide and not change.shown_now
                    else (),
                )
            except BusyStreaming as exc:
                busy, code = True, EXIT_ERROR
                busy_outputs = tuple(getattr(exc, "busy_outputs", ()))
                error = (
                    exc.code,
                    str(exc) + " " + _("Gespeichert ist es; anwenden später mit: airplayctl apply --yes"),
                )
    except PwairplayError as exc:
        code = _error_exit(exc)
        if not args.json:
            print(f"{PROG}: {safe_text(str(exc))}", file=err)
            return code
        dump_json(
            visibility_json(args.command, code, change, applied, busy, (exc.code, str(exc)), busy_outputs),
            out,
        )
        return code
    assert change is not None
    if applied is not None and not applied.ok:
        code = EXIT_ERROR
        error = error or ("apply_failed", applied.error or "")
    if not hide and not args.all and change.locked:
        code = EXIT_ERROR  # gewünschtes Einblenden ging nicht
        error = error or (
            "locked",
            _("Einblenden gesperrt: {ids}").format(ids=", ".join(sorted(change.locked))),
        )
    if args.json:
        dump_json(visibility_json(args.command, code, change, applied, busy, error, busy_outputs), out)
        return code
    out.write(format_visibility(change, {str(t.id): t.name for t in targets}))
    if applied is not None:
        out.write(format_apply(applied, show_conf=False))
    elif args.no_apply and change.changed:
        out.write(
            _("Suchdienst nicht neu gestartet (--no-apply); anwenden mit: airplayctl apply --yes") + "\n"
        )
    if busy and error:
        out.write(safe_text(_("Fehler: {text}").format(text=error[1])) + "\n")
    return code


# ---------------------------------------------------------------- Textausgabe


def _pct(v: float | None) -> str:
    return "?" if v is None else f"{round(v * 100)} %"


def _source_text(code: str | None) -> str:
    return {
        "records": _("mDNS-Adresse des Rechners"),
        "announced": _("gemeldet"),
        "config": _("von Hand (rules.address)"),
        "target": _("eigenes Ziel"),
    }.get(code or "", _("keine"))


def _target_lines(t: Target) -> list[str]:
    from pwairplay.state.messages import (
        ADDRESS_STATE_TEXTS,
        LABEL_TEXTS,
        OUTPUT_STATE_TEXTS,
        OWNER_TEXTS,
        REASON_TEXTS,
        text,
    )

    lines = [f"{t.name}  [{text(LABEL_TEXTS, t.label.value)}]   id={t.id}"]
    host = f"{t.hostname}:{t.port}" if t.hostname else f":{t.port}"
    a = t.address
    used = a.used or "–"
    lines.append(
        "  "
        + _("Adresse {used} ({state}, {source}), Rechner {host}").format(
            used=used,
            state=text(ADDRESS_STATE_TEXTS, a.state.value),
            source=_source_text(a.source),
            host=host,
        )
    )
    if a.reported:
        lines.append("  " + _("gemeldet: {list}").format(list=", ".join(a.reported)))
    for ip, reason in a.rejected.items():
        lines.append(
            "  " + _("verworfen: {ip} – {reason}").format(ip=ip, reason=text(REASON_TEXTS, reason.value))
        )
    if a.candidates:
        lines.append("  " + _("mehrere gültige: {list}").format(list=", ".join(a.candidates)))
    if t.hidden and any(o.owner.value != "own" for o in t.outputs):
        lines.append(
            "  "
            + _(
                "ausgeblendet, aber die alte Einrichtung hat noch einen Ausgang (entfernt beim nächsten apply --yes)"
            )
        )
    if t.hidden:
        lines.append(
            "  "
            + _("ausgeblendet: bekommt keinen Ausgang (einblenden: airplayctl show {id})").format(id=t.id)
        )
    if not t.outputs:
        lines.append("  " + _("Ausgang: keiner"))
    for o in t.outputs:
        raw = ", ".join(f"{v:.2f}" for v in o.volume_raw) if o.volume_raw else "?"
        extra = [text(OUTPUT_STATE_TEXTS, o.state.value), text(OWNER_TEXTS, o.owner.value)]
        extra.append(_("Lautstärke {pct} (roh {raw})").format(pct=_pct(o.volume), raw=raw))
        if o.muted:
            extra.append(_("stumm"))
        if o.is_default:
            extra.append(_("Standardausgang"))
        if o.link == "connected":
            extra.append(_("Gerät verbunden"))
        lines.append(
            "  "
            + _("Ausgang #{id} {name}: {details}").format(
                id=o.node_id, name=o.node_name, details=", ".join(extra)
            )
        )
        if o.pw_state == "running" and o.link == "not_connected":
            # S3-11 Zombie: Sink läuft, aber keine RTSP-Verbindung zum Gerät
            if o.link_reason == "peer_unreachable":
                hint = _("Gerät nicht erreichbar (ausgeschaltet?) – airplayctl reconnect {id}")
            else:
                hint = _("Gerät nicht verbunden – airplayctl reconnect {id}")
            lines.append("    " + hint.format(id=t.id))
        if o.traffic is not None:
            from pwairplay.services.traffic import format_line

            tline = format_line(o.traffic)
            if tline:
                lines.append("    " + tline)
    for p in t.programs:
        media = f" – {p.media_name}" if p.media_name else ""
        lines.append(
            "  " + _("Programm: {app}{media} ({state})").format(app=p.app_name, media=media, state=p.pw_state)
        )
    return lines


def format_status(report: StatusReport) -> str:
    """Deutsche Kurzansicht (Texte über gettext)."""
    head = _("AirPlay-Ziele: {n}  (PipeWire {pw}, {time}, nur lesend)").format(
        n=len(report.targets),
        pw=report.pipewire_version or "?",
        time=report.generated_at.strftime("%H:%M:%S"),
    )
    lines = [head, ""]
    for t in report.targets:
        lines.extend(_target_lines(t))
        lines.append("")
    d = report.discover
    if d.backend != "none":
        state = _("läuft, PID {pid}").format(pid=d.pid) if d.running else _("läuft nicht")
        cur = _("Config aktuell") if d.config_current else _("Config veraltet (airplayctl apply)")
        lines.append(_("Suchdienst: {state}, {cur}").format(state=state, cur=cur))
    if d.legacy_main_discover or d.legacy_services:
        parts = []
        if d.legacy_main_discover:
            parts.append(_("raop-discover im Haupt-PipeWire"))
        parts.extend(d.legacy_services)
        lines.append(_("Alte Einrichtung aktiv: {list}").format(list=", ".join(parts)))
    if report.issues:
        lines.append(_("Hinweise ({n}):").format(n=len(report.issues)))
        names = {t.id: t.name for t in report.targets}
        for i in report.issues:
            who = f"{names.get(i.target_id, i.target_id)}: " if i.target_id else ""
            lines.append(f"  - {who}{i.message}")
    # Jede Zeile einzeln absichern: eigene Texte enthalten keine Steuerzeichen, fremde werden maskiert.
    return "\n".join(safe_text(line) for line in lines).rstrip() + "\n"


def _silence_stdout() -> None:
    """Nach BrokenPipeError stdout auf /dev/null legen, damit der Flush beim Beenden nicht erneut scheitert."""
    try:
        fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(fd, sys.stdout.fileno())
        os.close(fd)
    except (OSError, ValueError, AttributeError):  # z. B. StringIO in Tests
        pass


def main(argv: Sequence[str] | None = None) -> int:
    """Einstiegspunkt für airplayctl; gibt den Exit-Code zurück.

    Bekannte Fehler (PwairplayError, auch OpTimeout) → eine Zeile auf stderr und Exit 1, kein Traceback.
    Geschlossene Ausgabe (BrokenPipeError) → Exit 1, Strg+C → Exit 130, beides ohne Traceback.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    try:
        if args.command == "status":
            return cmd_status(args, sys.stdout, sys.stderr)
        if args.command == "uninstall":
            return cmd_uninstall(args, sys.stdout, sys.stderr)
        if args.command == "check":
            return cmd_check(args, sys.stdout, sys.stderr)
        if args.command == "apply":
            return cmd_apply(args, sys.stdout, sys.stderr)
        if args.command == "install":
            return cmd_install(args, sys.stdout, sys.stderr)
        if args.command == "ensure":
            return cmd_ensure(args, sys.stdout, sys.stderr)
        if args.command == "repair":
            return cmd_repair(args, sys.stdout, sys.stderr)
        if args.command == emergency.COMMAND:
            return cmd_emergency(args, sys.stdout, sys.stderr)
        if args.command in ("hide", "show"):
            return cmd_visibility(args, sys.stdout, sys.stderr)
        if args.command == "reconnect":
            return cmd_reconnect(args, sys.stdout, sys.stderr)
    except PwairplayError as exc:
        print(f"{PROG}: {safe_text(str(exc))}", file=sys.stderr)
        return EXIT_ERROR
    except BrokenPipeError:
        _silence_stdout()
        return EXIT_ERROR
    except KeyboardInterrupt:
        print(f"{PROG}: " + _("abgebrochen"), file=sys.stderr)
        return EXIT_INTERRUPTED
    parser.print_help(sys.stderr)  # pragma: no cover - argparse kennt nur die obigen Befehle
    return EXIT_USAGE


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
