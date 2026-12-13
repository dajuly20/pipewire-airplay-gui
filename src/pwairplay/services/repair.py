"""``airplayctl repair``: Mikro und Ton reparieren, **ohne** den Audio-Stapel neu zu starten (0.1.2).

Anlass (Julian 06.12., 08:13): Das ReSpeaker-Mikro lieferte 0 Samples, obwohl PipeWire lief. Behoben per
``pactl set-card-profile <karte> off`` → altes Profil, danach Standardquelle setzen und Stummschaltung aus.

a) **Mikros:** Für jede ALSA-Eingangsquelle (``alsa_input.*``, kein ``.monitor``) den Pegel messen
   (``services.levels``, parallel, wartet auf echte Daten bis :data:`MIC_MAX_S`). Nur bei **„keine Samples“**
   oder **„nur digitale Null“** wird die Karte zurückgesetzt: Profil merken, ``off``, gemerktes Profil zurück
   (:class:`CardProfileGrant` nur für genau diese Karte und genau diese zwei Profile), vorherige Standardquelle
   wieder setzen, Quelle laut schalten, nachmessen. „Nicht messbar“ (parec-Fehler, unklar) → nie umschalten.
b) **Audio-Hilfsprozesse** von Chrome und der Claude-App, die **vor** dem laufenden Audio-Daemon gestartet
   wurden (dann hängen sie an einem toten Anschluss): nur exakt per PID nach frischer Prüfung von
   ``/proc/<pid>/cmdline`` (``--type=utility`` und ``--utility-sub-type=audio…``), Programmdatei (Chrome bzw.
   claude-desktop), gleicher Benutzer, Startzeit vor dem Start von pipewire **und** pipewire-pulse (der spätere
   zählt; Chrome/Electron hängen an pipewire-pulse). ``SIGTERM`` nur über ``pwairplay.system.signals``; nach 2 s
   prüfen. Die Programme starten ihren Audio-Dienst von selbst neu.

Ohne ``yes`` nur Probelauf: misst (lesend) und zeigt, was getan würde – der Dialog im Tray zeigt diesen Plan
als Rückfrage.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.services import levels
from pwairplay.system import pipewire as _pw
from pwairplay.system import signals
from pwairplay.system.command import CardProfileGrant, MicLevelGrant
from pwairplay.system.ops import Op, run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

MIC_RATE = 16000
MIC_MAX_S = 5.0  # Live 06.12.: eine schlafende Quelle liefert erst nach bis zu ~3 s Daten
MIC_NEED_S = 0.5
MIC_NEED_BYTES = int(MIC_RATE * MIC_NEED_S) * 2  # mono, s16le
PROFILE_OFF_S = 1.0
PROFILE_SETTLE_S = 2.0
TERM_WAIT_S = 2.0
PW_DUMP_TIMEOUT_S = 10.0
PACTL_TIMEOUT_S = 5.0

#: Programmdateien, deren Audio-Hilfsprozess beendet werden darf (Anzeige-Name).
AUDIO_APPS: Mapping[str, str] = {
    "/opt/google/chrome/chrome": "chrome",
    "/opt/google/chrome-beta/chrome": "chrome",
    "/usr/lib/claude-desktop/claude-desktop": "claude-desktop",
}
#: Audio-Daemons, deren Start die Grenze bildet (nur lesend: ``systemctl --user show -p MainPID``).
AUDIO_DAEMON_UNITS = ("pipewire.service", "pipewire-pulse.service")


# ---------------------------------------------------------------- Ergebnis


@dataclass
class MicResult:
    source: str
    name: str
    card: str | None
    profile: str | None
    card_has_output: bool = False
    card_name: str | None = None
    before_state: str = "unmeasured"  # ok | zero | no_samples | unmeasured
    before_peak: float | None = None
    after_state: str | None = None
    after_peak: float | None = None
    action: str = "none"  # none | reset_profile | skipped
    fixed: bool | None = None
    error: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "source": self.source,
            "name": self.name,
            "card": self.card,
            "profile": self.profile,
            "card_has_output": self.card_has_output,
            "card_name": self.card_name,
            "before_state": self.before_state,
            "before_peak": _round(self.before_peak),
            "after_state": self.after_state,
            "after_peak": _round(self.after_peak),
            "action": self.action,
            "fixed": self.fixed,
            "error": self.error,
        }


@dataclass
class ProcResult:
    pid: int
    app: str
    started: str | None  # ISO-Zeit
    action: str = "terminate"  # terminate | none
    ended: bool | None = None
    error: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "pid": self.pid,
            "app": self.app,
            "started": self.started,
            "action": self.action,
            "ended": self.ended,
            "error": self.error,
        }


@dataclass
class RepairReport:
    dry_run: bool
    mics: list[MicResult] = field(default_factory=list)
    processes: list[ProcResult] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    error: tuple[str, str] | None = None  # (code, message)
    audio_started: str | None = None

    @property
    def needed(self) -> bool:
        return any(m.action == "reset_profile" for m in self.mics) or any(
            p.action == "terminate" for p in self.processes
        )

    @property
    def ok(self) -> bool:
        if self.error is not None:
            return False
        if self.dry_run:
            return True
        mics_ok = all(m.fixed is not False for m in self.mics)
        procs_ok = all(p.action != "terminate" or p.ended for p in self.processes)
        return mics_ok and procs_ok

    def to_json(self) -> dict[str, object]:
        return {
            "command": "repair",
            "ok": self.ok,
            "dry_run": self.dry_run,
            "needed": self.needed,
            "audio_started": self.audio_started,
            "mics": [m.to_json() for m in self.mics],
            "processes": [p.to_json() for p in self.processes],
            "messages": list(self.messages),
            "error": None if self.error is None else {"code": self.error[0], "message": self.error[1]},
        }


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 5)


# ---------------------------------------------------------------- Hilfen


def sleep(ctx: SystemContext, seconds: float) -> None:
    op: Op[None] = Op()
    ctx.loop.call_later(seconds, lambda: op.set_result(None))
    run_sync(op, ctx.loop, timeout=seconds + 5)


def run_quiet(ctx: SystemContext, argv: Sequence[str], **kw: Any) -> tuple[bool, str]:
    """(ok, Fehlertext) eines kurzen Befehls; Fehler werden zu Text, nie zur Ausnahme."""
    try:
        res = run_sync(
            ctx.runner.run(argv, timeout=PACTL_TIMEOUT_S, **kw), ctx.loop, timeout=PACTL_TIMEOUT_S + 5
        )
    except PwairplayError as err:
        return False, str(err)[:200]
    return res.ok, res.stderr.strip()[:200] or (f"Rückgabewert {res.returncode}" if not res.ok else "")


# ---------------------------------------------------------------- a) Mikros


@dataclass(frozen=True, slots=True)
class InputSource:
    source: str  # node.name
    name: str  # node.description
    card: str | None  # device.name (alsa_card.*)
    profile: str | None  # aktives Profil der Karte
    card_has_output: bool = False  # Karte hat auch einen Ausgang (Ton setzt beim Zurücksetzen kurz aus)
    card_name: str | None = None  # device.description


def _props(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    info = obj.get("info")
    props = info.get("props") if isinstance(info, Mapping) else None
    return props if isinstance(props, Mapping) else {}


def _active_profile(dev: Mapping[str, Any]) -> str | None:
    info = dev.get("info")
    params = info.get("params") if isinstance(info, Mapping) else None
    prof = params.get("Profile") if isinstance(params, Mapping) else None
    if isinstance(prof, list) and prof and isinstance(prof[0], Mapping):
        name = prof[0].get("name")
        return str(name) if name else None
    return None


def input_sources(objects: Iterable[Mapping[str, Any]]) -> list[InputSource]:
    """ALSA-Eingangsquellen (``alsa_input.*``, Audio/Source, kein Monitor) mit Karte und aktivem Profil."""
    objs = list(objects)
    devices = {o.get("id"): o for o in objs if str(o.get("type", "")).endswith(":Device")}
    sink_devices = {
        _props(o).get("device.id")
        for o in objs
        if str(o.get("type", "")).endswith(":Node") and _props(o).get("media.class") == "Audio/Sink"
    }
    out: list[InputSource] = []
    for o in objs:
        if not str(o.get("type", "")).endswith(":Node"):
            continue
        p = _props(o)
        name = str(p.get("node.name") or "")
        if (
            p.get("media.class") != "Audio/Source"
            or not name.startswith("alsa_input.")
            or name.endswith(".monitor")
        ):
            continue
        dev = devices.get(p.get("device.id"))
        card = str(_props(dev).get("device.name") or "") or None if dev else None
        profile = _active_profile(dev) if dev else None
        card_name = str(_props(dev).get("device.description") or "") or card if dev else None
        out.append(
            InputSource(
                name,
                str(p.get("node.description") or name),
                card,
                profile,
                p.get("device.id") in sink_devices,
                card_name,
            )
        )
    return sorted(out, key=lambda s: s.source)


def default_source(objects: Iterable[Mapping[str, Any]]) -> str | None:
    """``default.audio.source`` aus dem Metadata-Objekt ``default``."""
    for o in objects:
        if not str(o.get("type", "")).endswith(":Metadata") or _props(o).get("metadata.name") != "default":
            continue
        for entry in o.get("metadata") or []:
            if isinstance(entry, Mapping) and entry.get("key") == "default.audio.source":
                val = entry.get("value")
                if isinstance(val, Mapping) and val.get("name"):
                    return str(val["name"])
    return None


def mic_path(ctx: SystemContext, index: int) -> Path:
    base = ctx.paths.runtime_dir or ctx.paths.state_dir
    return base / f"mic-{index}-{os.getpid()}.raw"


def mic_argv(source: str, path: Path) -> list[str]:
    return [
        "timeout",
        "-s",
        "INT",
        f"{MIC_MAX_S:g}",
        "parec",
        "-d",
        source,
        "--raw",
        "--format=s16le",
        "--channels=1",
        f"--rate={MIC_RATE}",
        "--latency-msec=50",
        str(path),
    ]


def measure_mics(ctx: SystemContext, sources: Sequence[str]) -> dict[str, levels.LevelResult]:
    """Pegel aller ``sources`` parallel. Erlaubnis je Quelle: genau diese Quelle, genau die eigene Datei."""
    jobs = []
    for i, src in enumerate(sources):
        path = mic_path(ctx, i)
        jobs.append(levels.LevelJob(src, tuple(mic_argv(src, path)), path, MicLevelGrant(src, str(path))))
    if not jobs:
        return {}
    return levels.measure(ctx, jobs, max_s=MIC_MAX_S, need_bytes=MIC_NEED_BYTES, stop_peak=1e-9)


@contextlib.contextmanager
def hold_interrupts(pending: list[int]) -> Iterator[None]:
    """SIGINT/SIGTERM zurückstellen, solange eine Karte auf ``off`` steht (sonst bliebe sie ohne Profil).

    Nur im Hauptthread möglich (sonst ohne Wirkung). Die zurückgestellten Signale stellt der Aufrufer danach
    mit :func:`signal.raise_signal` an sich selbst zu (Strg+C wirkt also, nur 1–2 s später)."""
    old: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(ValueError, OSError):
                old[sig] = signal.signal(sig, lambda signum, _frame: pending.append(signum))
    try:
        yield
    finally:
        for old_sig, handler in old.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(old_sig, handler)


def restore_command(card: str, profile: str) -> str:
    """Kopierbarer Befehl, falls das Zurücksetzen scheitert."""
    return shlex.join(["pactl", "set-card-profile", card, profile])


def _reset_card(ctx: SystemContext, card: str, profile: str) -> str | None:
    """Profil ``off`` und zurück. Fehlertext oder None.

    Das Zurücksetzen steht in ``finally`` (auch bei Zeitlimit oder Strg+C) und wird einmal wiederholt;
    SIGINT/SIGTERM werden in diesem Fenster zurückgestellt (:func:`hold_interrupts`)."""
    grant = CardProfileGrant(card, frozenset({"off", profile}))
    back = ["pactl", "set-card-profile", card, profile]
    pending: list[int] = []
    err: str | None = None
    with hold_interrupts(pending):
        try:
            ok, why = run_quiet(ctx, ["pactl", "set-card-profile", card, "off"], grant=grant)
            if not ok:
                err = _("Profil „off“ ließ sich nicht setzen: {why}").format(why=why)
            else:
                sleep(ctx, PROFILE_OFF_S)
        finally:
            ok, why = run_quiet(ctx, back, grant=grant)
            if not ok:
                with contextlib.suppress(PwairplayError):
                    sleep(ctx, PROFILE_OFF_S)
                ok, why = run_quiet(ctx, back, grant=grant)
            if not ok:
                err = _(
                    "Profil {profile} ließ sich nicht wieder setzen ({why}). Bitte von Hand ausführen: {cmd}"
                ).format(profile=profile, why=why, cmd=restore_command(card, profile))
    for sig in pending:
        signal.raise_signal(sig)
    return err


def repair_mics(
    ctx: SystemContext, objects: Sequence[Mapping[str, Any]], rep: RepairReport, *, yes: bool
) -> None:
    srcs = input_sources(objects)
    prev_default = default_source(objects)
    if not srcs:
        rep.messages.append(_("Keine ALSA-Eingangsquelle gefunden."))
        return
    before = measure_mics(ctx, [s.source for s in srcs])
    by_card: dict[str, list[MicResult]] = {}
    for s in srcs:
        m = MicResult(s.source, s.name, s.card, s.profile, s.card_has_output, s.card_name)
        r = before.get(s.source)
        if r is not None:
            m.before_state, m.before_peak = r.state, r.peak
            if r.state == "unmeasured":
                m.error = _("nicht messbar ({detail}) – nichts umgeschaltet").format(detail=r.detail)
        rep.mics.append(m)
        if r is None or not r.dead:
            continue
        if not s.card or not s.profile or s.profile == "off":
            m.action = "skipped"
            m.error = _("Karte oder Profil unbekannt – nichts umgeschaltet")
            continue
        m.action = "reset_profile"
        by_card.setdefault(s.card, []).append(m)
    if not yes or not by_card:
        return
    for card, ms in by_card.items():
        profile = ms[0].profile or ""
        err = _reset_card(ctx, card, profile)
        for m in ms:
            m.error = err
            if err is not None:
                m.fixed = False
    sleep(ctx, PROFILE_SETTLE_S)
    if prev_default:
        ok, why = run_quiet(ctx, ["pactl", "set-default-source", prev_default])
        if not ok:
            rep.messages.append(_("Standard-Mikro ließ sich nicht wieder setzen: {why}").format(why=why))
    todo = [m for ms in by_card.values() for m in ms if m.fixed is None]
    for m in todo:
        ok, why = run_quiet(ctx, ["pactl", "set-source-mute", m.source, "0"])
        if not ok:
            rep.messages.append(
                _("{source}: Stummschaltung ließ sich nicht lösen: {why}").format(source=m.source, why=why)
            )
    after = measure_mics(ctx, [m.source for m in todo])
    for m in todo:
        r = after.get(m.source)
        if r is None:
            m.after_state, m.fixed = "unmeasured", False
            continue
        m.after_state, m.after_peak = r.state, r.peak
        m.fixed = r.state == "ok"
        if not m.fixed:
            m.error = _("nach dem Zurücksetzen weiter {state}").format(state=_state_text(r.state))


# ---------------------------------------------------------------- b) Audio-Hilfsprozesse


def helper_args(argv: Sequence[str]) -> tuple[str, ...]:
    """Argumente für die **Erkennung** eines Audio-Dienstes.

    S3-9 (Julian live 13.12.): Chrome und Electron (Claude-App) überschreiben ihren Prozesstitel; dann steht in
    ``/proc/<pid>/cmdline`` die ganze Befehlszeile als **ein** Eintrag ohne NUL-Trennung. Nur in diesem Fall
    (genau ein Eintrag mit Leerzeichen) wird nach Leerzeichen geteilt. Nur für die Erkennung: Die
    Identitätsprüfung vor dem Signal (``signals.same_process``) vergleicht weiter die rohe Befehlszeile, dazu
    Programmdatei, Benutzer und Startzeit."""
    if len(argv) == 1 and " " in argv[0]:
        return tuple(a for a in argv[0].split(" ") if a)
    return tuple(argv)


def is_audio_helper(ident: signals.ProcIdentity) -> bool:
    """Audio-Dienst von Chrome bzw. der Claude-App: Befehlszeile **und** Programmdatei passen."""
    argv = helper_args(ident.argv)
    sub = any(a == "--utility-sub-type=audio" or a.startswith("--utility-sub-type=audio.") for a in argv)
    return "--type=utility" in argv and sub and ident.exe in AUDIO_APPS


def daemon_pid(ctx: SystemContext, unit: str) -> int | None:
    """MainPID einer User-Unit (nur lesend)."""
    try:
        res = run_sync(
            ctx.runner.run(
                ["systemctl", "--user", "show", "-p", "MainPID", "--value", unit], timeout=PACTL_TIMEOUT_S
            ),
            ctx.loop,
            timeout=PACTL_TIMEOUT_S + 5,
        )
    except PwairplayError:
        return None
    text = res.stdout.strip()
    return int(text) if res.ok and text.isdigit() and int(text) > 0 else None


def audio_start_ticks(ctx: SystemContext, root: Path) -> int | None:
    """Startzeit (Takte seit Systemstart) des **zuletzt** gestarteten Audio-Daemons (pipewire, pipewire-pulse)."""
    starts = []
    for unit in AUDIO_DAEMON_UNITS:
        pid = daemon_pid(ctx, unit)
        ident = signals.read_identity(pid, root) if pid else None
        if ident is not None:
            starts.append(ident.starttime)
    return max(starts) if starts else None


def _iso(ticks: int, root: Path) -> str | None:
    bt = signals.boot_time(root)
    if bt is None:
        return None
    return (
        datetime.fromtimestamp(bt + ticks / signals.clock_ticks(), tz=timezone.utc)
        .astimezone()
        .isoformat(timespec="seconds")
    )


def client_pids(objects: Iterable[Mapping[str, Any]]) -> set[int]:
    """PIDs aller Clients im pw-dump: ``application.process.id`` (auch Programme über pipewire-pulse) und
    ``pipewire.sec.pid`` (native Clients)."""
    out: set[int] = set()
    for o in objects:
        if not str(o.get("type", "")).endswith(":Client"):
            continue
        p = _props(o)
        for key in ("application.process.id", "pipewire.sec.pid"):
            v = p.get(key)
            with contextlib.suppress(TypeError, ValueError):
                if v is not None and not isinstance(v, bool) and int(v) > 0:
                    out.add(int(v))
    return out


def stale_helpers(
    root: Path, ref_ticks: int, uid: int, connected: set[int] | frozenset[int] = frozenset()
) -> list[signals.ProcIdentity]:
    """Audio-Dienste, die älter sind als der Audio-Daemon **und** nicht als Client verbunden (sonst hat sich der
    Helfer z. B. bei Socket-Aktivierung Millisekunden vor pipewire-pulse gestartet und funktioniert)."""
    out = []
    for pid in signals.list_pids(root):
        ident = signals.read_identity(pid, root)
        if ident is None or ident.uid != uid or not is_audio_helper(ident):
            continue
        if ident.starttime < ref_ticks and ident.pid not in connected:
            out.append(ident)
    return out


def _dump(ctx: SystemContext) -> list[dict[str, Any]]:
    return run_sync(_pw.dump(ctx, timeout=PW_DUMP_TIMEOUT_S), ctx.loop, timeout=PW_DUMP_TIMEOUT_S + 5)


def repair_processes(
    ctx: SystemContext,
    rep: RepairReport,
    *,
    yes: bool,
    root: Path,
    uid: int,
    send: Callable[[int, int], None] | None,
    connected: set[int] | None,
) -> None:
    if connected is None:
        rep.messages.append(_("pw-dump nicht lesbar – keine Audio-Dienste beendet."))
        return
    ref = audio_start_ticks(ctx, root)
    if ref is None:
        rep.messages.append(
            _("Startzeit von pipewire/pipewire-pulse unbekannt – keine Audio-Dienste beendet.")
        )
        return
    rep.audio_started = _iso(ref, root)
    helpers = stale_helpers(root, ref, uid, connected)
    for ident in helpers:
        rep.processes.append(
            ProcResult(ident.pid, AUDIO_APPS.get(ident.exe, ident.exe), _iso(ident.starttime, root))
        )
    if not yes or not helpers:
        return
    # Unmittelbar vorher noch einmal: wer inzwischen verbunden ist, bleibt.
    try:
        now_connected = client_pids(_dump(ctx))
    except PwairplayError:
        for pr in rep.processes[-len(helpers) :]:
            pr.action, pr.error = "none", _("pw-dump nicht lesbar – nicht beendet")
        return
    kw = {} if send is None else {"send": send}
    sent: list[tuple[signals.ProcIdentity, ProcResult]] = []
    for ident, pr in zip(helpers, rep.processes[-len(helpers) :], strict=True):
        # Frisch prüfen: immer noch Audio-Dienst, gleicher Benutzer, älter als der Audio-Daemon.
        fresh = signals.read_identity(ident.pid, root)
        if fresh is None:
            pr.ended = True
            continue
        if fresh.pid in now_connected:
            pr.action, pr.ended = "none", None
            pr.error = _("inzwischen mit dem Audio-Daemon verbunden – nicht beendet")
            continue
        if not (
            signals.same_process(ident, fresh)
            and is_audio_helper(fresh)
            and fresh.uid == uid
            and fresh.starttime < ref
        ):
            pr.action, pr.ended = "none", None
            pr.error = _("Prozess hat sich verändert – nicht beendet")
            continue
        try:
            signals.terminate(fresh, root=root, **kw)
        except (signals.ProcessChanged, OSError) as err:
            pr.ended, pr.error = False, str(err)[:200]
            continue
        sent.append((fresh, pr))
    if sent:
        sleep(ctx, TERM_WAIT_S)
    for ident, pr in sent:
        pr.ended = not signals.alive(ident, root)
        if not pr.ended:
            pr.error = _("läuft nach {s:g} s noch").format(s=TERM_WAIT_S)


# ---------------------------------------------------------------- Ablauf


def repair(
    ctx: SystemContext,
    *,
    yes: bool = False,
    mics: bool = True,
    processes: bool = True,
    proc_root: Path | None = None,
    uid: int | None = None,
    send: Callable[[int, int], None] | None = None,
) -> RepairReport:
    """Mikros und Audio-Dienste prüfen und (mit ``yes``) reparieren. Startet nie etwas am Audio-Stapel neu."""
    rep = RepairReport(dry_run=not yes)
    levels.cleanup_stale(ctx.paths.runtime_dir or ctx.paths.state_dir)
    objects: list[dict[str, Any]] | None = None
    try:
        objects = _dump(ctx)
    except PwairplayError as err:
        if mics:
            rep.error = (err.code, str(err)[:300])
            return rep
    if mics and objects is not None:
        repair_mics(ctx, objects, rep, yes=yes)
    if processes:
        root = signals.PROC if proc_root is None else proc_root
        repair_processes(
            ctx,
            rep,
            yes=yes,
            root=root,
            uid=os.getuid() if uid is None else uid,
            send=send,
            connected=None if objects is None else client_pids(objects),
        )
    return rep


# ---------------------------------------------------------------- Text


def _state_text(state: str | None) -> str:
    return {
        "ok": _("Pegel da"),
        "zero": _("nur digitale Null"),
        "no_samples": _("keine Samples"),
        "unmeasured": _("nicht messbar"),
        None: "–",
    }.get(state, state or "–")


def _peak(v: float | None) -> str:
    return "–" if v is None else f"{v:.4f}"


def format_text(rep: RepairReport) -> str:
    lines: list[str] = []
    head = _("Probelauf (nichts geändert; mit --yes ausführen)") if rep.dry_run else _("Reparatur ausgeführt")
    lines.append(head)
    if rep.error is not None:
        lines.append(_("Fehler: {text}").format(text=rep.error[1]))
        return "\n".join(lines)
    lines.append(_("Mikrofone:"))
    if not rep.mics:
        lines.append("  " + _("keine"))
    for m in rep.mics:
        state = f"{_state_text(m.before_state)} ({_peak(m.before_peak)})"
        if m.action == "reset_profile":
            plan = (
                _("Profil {profile} aus/an").format(profile=m.profile)
                + (
                    " " + _("(Ton auf {card} setzt kurz aus)").format(card=m.card_name or m.card)
                    if m.card_has_output
                    else ""
                )
                if rep.dry_run
                else _("Profil aus/an → {after} ({peak}) {verdict}").format(
                    after=_state_text(m.after_state),
                    peak=_peak(m.after_peak),
                    verdict=_("repariert") if m.fixed else _("NICHT repariert"),
                )
            )
        elif m.action == "skipped":
            plan = _("übersprungen")
        else:
            plan = _("nichts zu tun")
        lines.append(f"  {m.name} [{m.source}]: {state} – {plan}")
        if m.error:
            lines.append("    " + m.error)
    lines.append(
        _("Audio-Dienste (älter als der Audio-Daemon{since}):").format(
            since=f", {rep.audio_started}" if rep.audio_started else ""
        )
    )
    if not rep.processes:
        lines.append("  " + _("keine"))
    for p in rep.processes:
        if rep.dry_run:
            what = _("würde beendet") if p.action == "terminate" else _("bleibt")
        elif p.action != "terminate":
            what = _("nicht beendet")
        else:
            what = _("beendet (startet von selbst neu)") if p.ended else _("NICHT beendet")
        lines.append(f"  {p.app} PID {p.pid} ({_('gestartet')} {p.started or '?'}): {what}")
        if p.error:
            lines.append("    " + p.error)
    for msg in rep.messages:
        lines.append(_("Hinweis: {text}").format(text=msg))
    if rep.dry_run:
        lines.append(_("Zu tun: {n}").format(n=_("ja") if rep.needed else _("nichts")))
    else:
        lines.append(_("Ergebnis: {r}").format(r=_("in Ordnung") if rep.ok else _("nicht alles repariert")))
    return "\n".join(lines)
