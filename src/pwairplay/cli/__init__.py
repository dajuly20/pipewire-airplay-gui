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
import json
import math
import os
import sys
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from pwairplay import __version__
from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.model import StatusReport, Target

if TYPE_CHECKING:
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
    return parser


def exit_code(report: StatusReport) -> int:
    codes = {i.code for i in report.issues}
    if "pipewire_unavailable" in codes:
        return EXIT_PIPEWIRE
    if "avahi_unavailable" in codes:
        return EXIT_AVAHI
    if "config_invalid" in codes:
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
) -> int:
    from pwairplay.config import status_config
    from pwairplay.state import build_status, to_json
    from pwairplay.system.ops import run_sync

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
    cfg, cfg_issues = status_config(ctx.paths)
    report = run_sync(
        build_status(ctx, cfg, config_issues=cfg_issues, timeout=args.timeout),
        ctx.loop,
        timeout=STATUS_TIMEOUT_S + args.timeout,
    )
    if args.json:
        dump_json(to_json(report), out)
    else:
        out.write(format_status(report))
    return exit_code(report)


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
        lines.append(
            "  "
            + _("Ausgang #{id} {name}: {details}").format(
                id=o.node_id, name=o.node_name, details=", ".join(extra)
            )
        )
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
