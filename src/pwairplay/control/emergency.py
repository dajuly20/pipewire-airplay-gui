"""Notfall: Audio-Stapel neu starten – **nur** auf ausdrückliche Anforderung mit Rückfrage (Julian 06.12.).

Einziger Codepfad im ganzen Paket, der ``pipewire``, ``pipewire-pulse`` und ``wireplumber`` neu startet
(KONZEPT §0 „Notfall-Neustart“, ADR-0005 Nachtrag 0.1.2). Bewusste Ausnahme von ADR-0005 Abschnitt 1:
Julian will einen Knopf („Ist ja schrecklich.“), aber nur Klick + Rückfrage. Hier und nur hier entsteht ein
:class:`AudioRestartPermit` (statischer Test in ``tests/test_no_audio_restart.py``). Aufgerufen wird das nur von
``airplayctl restart-pipewire --yes`` (die GUI startet diesen Befehl nach ihrer Rückfrage als Prozess);
tray-Automatik, apply, install, uninstall, ensure rufen es nie auf.

Ablauf mit ``--yes``:

1. MainPIDs der drei Units notieren (lesend),
2. ``systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service`` (ein Aufruf, mit
   Permit),
3. warten, bis alle drei ``active`` sind und ``pactl info`` antwortet (höchstens :data:`READY_TIMEOUT_S`),
4. neue MainPIDs notieren,
5. automatisch dieselbe Reparatur wie ``airplayctl repair --yes`` (Mikros mit Pegelprüfung/Profil-Reset,
   alte Audio-Dienste von Chrome/Claude per PID beenden).

Ohne ``--yes``: nur Warnung und Plan, Exit 1.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, TextIO

from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.system.command import AudioRestartPermit
from pwairplay.system.ops import Op, run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

COMMAND = "restart-pipewire"
AUDIO_UNITS = ("pipewire.service", "pipewire-pulse.service", "wireplumber.service")
RESTART_TIMEOUT_S = 30.0
READY_TIMEOUT_S = 15.0
READY_POLL_S = 0.5
SHORT_TIMEOUT_S = 5.0


class RepairResult(Protocol):
    """Ergebnis der anschließenden Reparatur (``services.repair.RepairReport``; control darf services nicht
    importieren, die CLI reicht die Funktion herein)."""

    @property
    def ok(self) -> bool: ...

    def to_json(self) -> dict[str, object]: ...


#: Reparatur nach dem Neustart: ``ctx → Bericht`` (die CLI übergibt ``services.repair.repair(ctx, yes=True)``).
RepairFn = Callable[["SystemContext"], RepairResult]


@dataclass
class RestartReport:
    yes: bool
    restarted: bool = False
    pids_before: dict[str, int | None] = field(default_factory=dict)
    pids_after: dict[str, int | None] = field(default_factory=dict)
    ready: bool = False
    repair: RepairResult | None = None
    error: tuple[str, str] | None = None

    @property
    def ok(self) -> bool:
        return (
            self.yes
            and self.error is None
            and self.restarted
            and self.ready
            and (self.repair is None or self.repair.ok)
        )

    def to_json(self) -> dict[str, object]:
        return {
            "command": COMMAND,
            "ok": self.ok,
            "dry_run": not self.yes,
            "restarted": self.restarted,
            "ready": self.ready,
            "units": list(AUDIO_UNITS),
            "pids_before": dict(self.pids_before),
            "pids_after": dict(self.pids_after),
            "repair": None if self.repair is None else self.repair.to_json(),
            "error": None if self.error is None else {"code": self.error[0], "message": self.error[1]},
        }


def restart_argv() -> list[str]:
    return ["systemctl", "--user", "restart", *AUDIO_UNITS]


def _sleep(ctx: SystemContext, seconds: float) -> None:
    op: Op[None] = Op()
    ctx.loop.call_later(seconds, lambda: op.set_result(None))
    run_sync(op, ctx.loop, timeout=seconds + 5)


def _short(ctx: SystemContext, argv: list[str]) -> tuple[bool, str]:
    try:
        res = run_sync(ctx.runner.run(argv, timeout=SHORT_TIMEOUT_S), ctx.loop, timeout=SHORT_TIMEOUT_S + 5)
    except PwairplayError:
        return False, ""
    return res.ok, res.stdout


def daemon_pid(ctx: SystemContext, unit: str) -> int | None:
    """MainPID einer User-Unit (nur lesend)."""
    ok, out = _short(ctx, ["systemctl", "--user", "show", "-p", "MainPID", "--value", unit])
    text = out.strip()
    return int(text) if ok and text.isdigit() and int(text) > 0 else None


def _pids(ctx: SystemContext) -> dict[str, int | None]:
    return {u: daemon_pid(ctx, u) for u in AUDIO_UNITS}


def _ready(ctx: SystemContext) -> bool:
    """Alle drei Units ``active`` (je Zeile; der Rückgabewert von is-active gilt schon bei einer) und pactl antwortet."""
    _ok, out = _short(ctx, ["systemctl", "--user", "is-active", *AUDIO_UNITS])
    states = out.split()
    if len(states) != len(AUDIO_UNITS) or any(s != "active" for s in states):
        return False
    ok, _out = _short(ctx, ["pactl", "info"])
    return ok


def restart_audio_stack(
    ctx: SystemContext,
    *,
    yes: bool,
    repair: RepairFn | None = None,
) -> RestartReport:
    """Neustart (nur mit ``yes``), warten, dann ``repair(ctx)``. Ohne ``yes`` nur PIDs lesen (Plan)."""
    rep = RestartReport(yes=yes)
    rep.pids_before = _pids(ctx)
    if not yes:
        return rep
    permit = AudioRestartPermit(reason="airplayctl restart-pipewire --yes nach Rückfrage")
    try:
        res = run_sync(
            ctx.runner.run(restart_argv(), timeout=RESTART_TIMEOUT_S, grant=permit),
            ctx.loop,
            timeout=RESTART_TIMEOUT_S + 5,
        )
    except PwairplayError as err:
        rep.error = (err.code, str(err)[:300])
        return rep
    if not res.ok:
        rep.error = ("restart_failed", res.stderr.strip()[:300] or f"systemctl: {res.returncode}")
        return rep
    rep.restarted = True
    waited = 0.0
    while True:
        if _ready(ctx):
            rep.ready = True
            break
        if waited >= READY_TIMEOUT_S:
            break
        _sleep(ctx, READY_POLL_S)
        waited += READY_POLL_S
    rep.pids_after = _pids(ctx)
    if not rep.ready:
        rep.error = (
            "not_ready",
            _("Audio-Dienste nach {s:g} s nicht bereit (systemctl --user status pipewire …)").format(
                s=READY_TIMEOUT_S
            ),
        )
        return rep
    if repair is not None:
        rep.repair = repair(ctx)
    return rep


# ---------------------------------------------------------------- CLI (Text bleibt in diesem Modul)


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        COMMAND,
        help=_(
            "NOTFALL: PipeWire, pipewire-pulse und WirePlumber neu starten (nur mit --yes), danach reparieren"
        ),
        description=_(
            "Startet pipewire, pipewire-pulse und wireplumber neu. Ton und Mikro brechen dabei kurz ab; Chrome "
            "und die Claude-App verlieren ihren Ton, bis ihr Audio-Dienst neu startet. Danach läuft automatisch "
            "die Reparatur (wie airplayctl repair --yes). Ohne --yes nur Warnung und Plan."
        ),
    )
    p.add_argument("--yes", action="store_true", help=_("wirklich neu starten (sonst nur Warnung, Exit 1)"))
    p.add_argument("--json", action="store_true", help=_("Ergebnis als JSON"))


WARNING = _(
    "WARNUNG: Das startet pipewire, pipewire-pulse und wireplumber neu. Jeder Ton und jedes Mikrofon bricht "
    "kurz ab (auch in laufenden Gesprächen); Chrome und die Claude-App verlieren den Ton, bis ihr Audio-Dienst "
    "neu startet. Danach wird automatisch repariert (Mikros prüfen, alte Audio-Dienste per PID beenden)."
)


def format_text(rep: RestartReport, format_repair: Callable[[Any], str] | None = None) -> str:
    lines: list[str] = []
    if not rep.yes:
        lines.append(WARNING)
        lines.append(_("Plan:"))
        lines.append("  1. " + " ".join(restart_argv()))
        lines.append(
            "  2. "
            + _("warten, bis alle drei aktiv sind und pactl antwortet (höchstens {s:g} s)").format(
                s=READY_TIMEOUT_S
            )
        )
        lines.append("  3. airplayctl repair --yes")
        pids = ", ".join(f"{u}={p or '-'}" for u, p in rep.pids_before.items())
        lines.append(_("Laufend: {pids}").format(pids=pids))
        lines.append(_("Nur mit --yes ausführen."))
        return "\n".join(lines)
    before = ", ".join(f"{u}={p or '-'}" for u, p in rep.pids_before.items())
    after = ", ".join(f"{u}={p or '-'}" for u, p in rep.pids_after.items())
    lines.append(_("Audio-Dienste neu gestartet: {r}").format(r=_("ja") if rep.restarted else _("nein")))
    lines.append(_("PIDs vorher: {p}").format(p=before))
    if rep.pids_after:
        lines.append(_("PIDs nachher: {p}").format(p=after))
    if rep.error is not None:
        lines.append(_("Fehler: {text}").format(text=rep.error[1]))
    if rep.repair is not None and format_repair is not None:
        lines.append("")
        lines.append(format_repair(rep.repair))
    return "\n".join(lines)


def cmd(
    args: argparse.Namespace,
    out: TextIO,
    err: TextIO,
    make_ctx: Callable[[], SystemContext],
    dump_json: Callable[[object, TextIO], None],
    safe_text: Callable[[str], str],
    repair: RepairFn | None = None,
    format_repair: Callable[[Any], str] | None = None,
) -> int:
    ctx = make_ctx()
    rep = restart_audio_stack(ctx, yes=bool(args.yes), repair=repair)
    if args.json:
        dump_json(rep.to_json(), out)
    else:
        text = format_text(rep, format_repair)
        out.write("\n".join(safe_text(line) for line in text.splitlines()) + "\n")
    return 0 if rep.ok else 1
