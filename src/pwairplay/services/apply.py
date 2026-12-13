"""``airplayctl apply``: Regeln erzeugen, Config atomar schreiben, nur die eigene Unit neu starten (ADR-0002 §3).

Ablauf mit ``yes=True``:

1. Sperre ``apply.lock`` (``fcntl.flock``, nicht blockierend → :class:`LockBusy`).
2. Frische Momentaufnahme (pw-dump, Avahi, Routen), Ziel-IDs mit ``state.json``.
3. Volle Config (``discover.conf``) und – solange raop-discover im Haupt-PipeWire läuft – Übergangs-Config +
   Laufzeit-Drop-in erzeugen (siehe ``services.discover``).
4. Hat sich die **benutzte** Config (oder das Drop-in) nicht geändert und der Dienst läuft → kein Neustart.
5. Läuft **hörbarer** Ton über einen betroffenen eigenen Ausgang (``services.busy``: Stream läuft, nicht stumm,
   Pegel ≥ −60 dBFS) → ohne ``force`` :class:`BusyStreaming` (vor dem ersten Schreiben). Nur Ausblenden
   (``hide_now``): kein Neustart, betroffen sind nur die zu entfernenden Ausgänge (S2-16).
6. Atomar schreiben (alte ``discover.conf`` → ``discover.conf.prev``), ggf. ``daemon-reload``, dann **nur**
   ``systemctl --user restart pipewire-airplay-gui-discover.service`` (bzw. ``start``, wenn nicht aktiv).
7. Erfolg = Dienst ``active`` mit gleicher MainPID und gleichem NRestarts über ≥ 3 s **und** ein Client mit dieser
   PID im Haupt-Graphen. Sonst Rückfall: vorige Dateien zurück, noch einmal neu starten, Fehler mit Journal-Auszug.
8. Routing (S3-1, ``services.routing``): vor **jedem** Neustart (auch ``--force`` und Rückfall) Standardausgang und
   Streams auf eigenen Ausgängen merken und eigene ``airplay.*``-Ausgänge suspendieren (RTSP ``TEARDOWN``); danach
   zurückholen und nachkontrollieren (``routing_restored``/``routing_failed``).
9. ``auto=True`` (nur ``ensure --refresh``, kein Mensch hat geklickt): kein Neustart, solange AirPlay belegt ist
   (**irgendein** Stream auf einem eigenen Ausgang, auch pausiert/stumm, oder Standardausgang = eigener Ausgang,
   ``routing.in_use``) oder sich nur Brücken-Duplikate geändert haben (AirCast, ``visibility.bridge_duplicates``).
   Dann: Config schreiben, Neustart als ausstehend merken (``apply-pending``), ``deferred_reason``
   ``airplay_in_use`` bzw. ``bridge_only``. Manuelles apply bleibt bei der Prüfung auf hörbaren Ton (Punkt 5).
10. Neue Brücken-Duplikate (noch nicht in ``state.json``) werden beim ersten Sehen ausgeblendet
   (``rules.hide_ids`` in settings.yaml, ★ aus; einblenden wie jedes andere Ziel).
11. Fehlende Ausgänge (Gerät im Standby) sind nur Warnungen. Startlautstärke: neue eigene Ausgänge einmalig auf
   30 % (``wpctl set-volume``), gemerkt in ``state.json`` (``volume_initialized``); über 100 % → 100 %.
12. Fehlende Ausgänge bei unveränderter Config (Live-Bug 13.12.: Netzwechsel WLAN → LAN, raop-discover 1.0.5 baut
   bei „removed“ auf einer Schnittstelle alle Sinks ab und legt sie nicht neu an, obwohl Avahi die Dienste weiter
   sieht): läuft der Suchdienst und fehlen erwartete eigene Ausgänge (``plan.expected_nodes()``, ohne
   ausgeblendete) im Graphen, gilt ``need_restart`` (``restart_reason = "outputs_missing"``, ``missing_before``).
   Belegt-Prüfung wie gehabt (``auto``: nur in Ruhe, sonst aufgeschoben; Klick: hörbarer Ton). ``auto`` startet
   für dieselbe fehlende Menge höchstens alle :data:`MISSING_RETRY_S` Sekunden neu (kein Neustart-Kreislauf, wenn
   das Modul einen Ausgang nie anlegt).

Nie (ADR-0005): pipewire, pipewire-pulse oder wireplumber anfassen, WirePlumber-Dateien schreiben.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pwairplay.config import Config
from pwairplay.config import load as load_config
from pwairplay.errors import (
    AvahiUnavailable,
    BusyStreaming,
    ConfigInvalid,
    ConfigTooNew,
    LockBusy,
    PipeWireUnavailable,
    PwairplayError,
)
from pwairplay.i18n import _
from pwairplay.model import DiscoverStatus, StatusReport
from pwairplay.services import program_state, routing
from pwairplay.services.busy import OWN_PREFIX, BusyOutput, audible_outputs, own_sinks
from pwairplay.services.discover import (
    DEFAULT_PIPEWIRE_BIN,
    DISCOVER_UNIT,
    MAX_VOLUME,
    START_VOLUME,
    DiscoverFiles,
    RulePlan,
    UnitInfo,
    candidates_from_report,
    discover_paths,
    hidden_offline_patterns,
    legacy_served,
    parse_show,
    plan_rules,
    render_conf,
    render_dropin,
    show_argv,
    update_known,
)
from pwairplay.services.hide_now import (
    DefaultMove,
    LegacyOutput,
    apply_pending,
    clear_pending,
    hidden_legacy_outputs,
    mark_pending,
    pending_reason,
    plan_default_moves,
    remove_legacy_outputs,
    remove_own_outputs,
)
from pwairplay.services.program_state import ProgramState
from pwairplay.services.routing import InUse, RouteOutcome, RoutingSnapshot, StreamRoute
from pwairplay.services.visibility import bridge_duplicates, set_hidden
from pwairplay.state import Snapshot, collect_snapshot, report_from_snapshot
from pwairplay.state.graph import PwGraph, parse_graph
from pwairplay.state.messages import issue_message
from pwairplay.system import pipewire as _pw
from pwairplay.system.command import CommandResult
from pwairplay.system.files import atomic_write_bytes, remove_entry
from pwairplay.system.ops import Op, run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

SYSTEMCTL_TIMEOUT_S = 30.0
WPCTL_TIMEOUT_S = 5.0
PW_DUMP_TIMEOUT_S = 10.0
AVAHI_TIMEOUT_S = 6.0
STABLE_S = 3.0
POLL_S = 0.5
WAIT_S = 15.0
LOCK_NAME = "apply.lock"
RESTART_MARKER = "restart-expected"
#: Punkt 12: letzter Neustart wegen fehlender Ausgänge (Zeit + Namen), gegen einen Neustart-Kreislauf bei ``auto``
MISSING_MARKER = "outputs-missing-restart"
MISSING_RETRY_S = 600.0
#: Grund im Marker ``apply-pending``, wenn nur Brücken-Duplikate auf den Neustart warten (S3-1).
BRIDGE_PENDING = "auto bridge_only"
#: Auf gemerkte Ausgänge, die nach ``wait_for_outputs`` noch fehlen, nicht noch einmal lange warten.
RESTORE_EXTRA_WAIT_S = 5.0


# ---------------------------------------------------------------- kleine Helfer


def _run(ctx: SystemContext, argv: Sequence[str], timeout: float) -> CommandResult:
    return run_sync(ctx.runner.run(list(argv), timeout=timeout), ctx.loop, timeout=timeout + 5)


def _systemctl(ctx: SystemContext, *args: str) -> CommandResult:
    return _run(ctx, ["systemctl", "--user", *args], SYSTEMCTL_TIMEOUT_S)


def _check(res: CommandResult, what: str) -> None:
    if not res.ok:
        raise PwairplayError(
            _("{what} fehlgeschlagen (Exit {rc}): {detail}").format(
                what=what, rc=res.returncode, detail=res.stderr.strip()[:300]
            )
        )


def sleep(ctx: SystemContext, seconds: float) -> None:
    """Im Loop warten (FakeLoop: simulierte Zeit)."""
    op: Op[None] = Op()
    ctx.loop.call_later(seconds, lambda: op.set_result(None))
    run_sync(op, ctx.loop, timeout=seconds + 5)


def unit_info(ctx: SystemContext) -> UnitInfo:
    """``systemctl --user show`` der eigenen Unit (nur lesend). Fehler → ``UnitInfo(error=…)``."""
    try:
        res = _run(ctx, show_argv(), SYSTEMCTL_TIMEOUT_S)
    except PwairplayError as exc:
        return UnitInfo(error=str(exc))
    if not res.ok:
        return UnitInfo(error=res.stderr.strip()[:300] or f"Exit {res.returncode}")
    return parse_show(res.stdout)


def read_graph(ctx: SystemContext) -> PwGraph | None:
    try:
        objects = run_sync(_pw.dump(ctx, timeout=PW_DUMP_TIMEOUT_S), ctx.loop, timeout=PW_DUMP_TIMEOUT_S + 5)
    except PwairplayError:
        return None
    return parse_graph(objects)


def pipewire_binary(env: dict[str, str] | None = None) -> str:
    """Absoluter Pfad von ``pipewire`` aus PATH (sonst /usr/bin/pipewire); nie aus einem venv/pipx-Ordner."""
    path = env.get("PATH") if env is not None else os.environ.get("PATH")
    found = shutil.which("pipewire", path=path)
    if found and os.path.isabs(found) and "/venvs/" not in found and "/.venv" not in found:
        return found
    return DEFAULT_PIPEWIRE_BIN


def _read(path: Path | None) -> bytes | None:
    if path is None:
        return None
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None


@contextlib.contextmanager
def apply_lock(ctx: SystemContext) -> Iterator[None]:
    """Gemeinsame Sperre für CLI und Tray (``$XDG_RUNTIME_DIR/pipewire-airplay-gui/apply.lock``)."""
    base = ctx.paths.runtime_dir or ctx.paths.state_dir
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(base / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockBusy(_("apply läuft schon (Sperre {path}).").format(path=base / LOCK_NAME)) from None
        yield
    finally:
        os.close(fd)


# ---------------------------------------------------------------- Ergebnis


@dataclass
class VolumeChange:
    node_id: int
    node_name: str
    before: float | None
    after: float


@dataclass
class ApplyResult:
    dry_run: bool
    transition: bool
    plan: RulePlan
    full_plan: RulePlan
    active_path: Path
    active_text: str
    active_changed: bool
    full_changed: bool
    dropin_changed: bool
    unit: UnitInfo
    need_restart: bool
    legacy: tuple[program_state.LegacyServed, ...] = ()
    restarted: bool = False
    started: bool = False
    rolled_back: bool = False
    error: str | None = None
    journal: str = ""
    missing_outputs: list[str] = field(default_factory=list)
    volumes: list[VolumeChange] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    pid: int | None = None
    #: S2-16: belegte Ausgänge (hörbarer Ton), auf die die Prüfung traf
    busy_outputs: list[BusyOutput] = field(default_factory=list)
    #: S2-16: Neustart nachgeholt später (nur ausgeblendet, Ausgänge direkt entfernt)
    deferred: bool = False
    removed_outputs: list[str] = field(default_factory=list)
    not_removed: list[str] = field(default_factory=list)
    collateral: list[str] = field(default_factory=list)  # Nachkontrolle hide_now (ID-Wiederverwendung?)
    #: S2-17b: Ausgänge der alten Einrichtung zu ausgeblendeten Zielen (geplant / entfernt), Standard umgestellt
    legacy_to_remove: list[str] = field(default_factory=list)
    legacy_removed: list[str] = field(default_factory=list)
    #: S2-17b: geplante (Probelauf und vorher) und nachweislich erfolgte Standard-Umstellungen → lokaler Ausgang
    default_planned: list[DefaultMove] = field(default_factory=list)
    default_moved: list[DefaultMove] = field(default_factory=list)
    #: S3-1: Grund für den aufgeschobenen Neustart bei ``auto``: ``airplay_in_use`` | ``bridge_only`` | None
    #: (beim Ausblenden ohne Neustart, S2-16, bleibt er None, ``deferred`` ist dann trotzdem True)
    deferred_reason: str | None = None
    #: Warum ein Neustart nötig ist (auch wenn er dann aufgeschoben wird): ``config_changed`` | ``not_running`` |
    #: ``pending`` | ``outputs_missing`` | None (kein Neustart nötig)
    restart_reason: str | None = None
    #: Punkt 12: erwartete eigene Ausgänge, die **vor** apply im Graphen fehlten (nur bei unveränderter Config)
    missing_before: list[str] = field(default_factory=list)
    #: S3-1: Belegungen der eigenen Ausgänge (nur bei ``auto`` geprüft)
    in_use: list[InUse] = field(default_factory=list)
    #: S3-1: neu ausgeblendete Brücken-Duplikate (Ziel-IDs) und Ausgänge aller Brücken-Duplikate (node.name)
    bridge_hidden: list[str] = field(default_factory=list)
    bridge_outputs: list[str] = field(default_factory=list)
    #: S3-1: Routing vor dem Neustart, danach zurückgeholt bzw. nicht zurückgeholt; vor dem Neustart suspendiert
    routing_saved: RoutingSnapshot | None = None
    routing_restored: list[RouteOutcome] = field(default_factory=list)
    routing_failed: list[RouteOutcome] = field(default_factory=list)
    #: S3-1: gemerkte Streams, die es nach dem Neustart nicht mehr gibt (Programm beendet) – kein Fehler
    routing_gone: list[StreamRoute] = field(default_factory=list)
    suspended: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None


# ---------------------------------------------------------------- Vorbereitung (nur lesen)


@dataclass
class Prepared:
    snap: Snapshot
    report: StatusReport
    cfg: Config
    state: ProgramState
    files: DiscoverFiles
    transition: bool
    legacy: tuple[program_state.LegacyServed, ...]
    full_plan: RulePlan
    plan: RulePlan
    full_text: str
    active_text: str
    active_path: Path
    dropin_text: str | None
    warnings: list[str]


def files_for(ctx: SystemContext) -> DiscoverFiles:
    return discover_paths(ctx.paths.state_dir, ctx.paths.config_dir, ctx.paths.runtime_dir)


def plan_from_report(
    ctx: SystemContext,
    report: StatusReport,
    cfg: Config,
    state: ProgramState,
    *,
    pipewire_bin: str | None = None,
) -> tuple[RulePlan, RulePlan, str, str, Path, str | None, tuple[program_state.LegacyServed, ...]]:
    """(volle Regeln, benutzte Regeln, voller Text, benutzter Text, benutzter Pfad, Drop-in, Altlast-Ziele)."""
    files = files_for(ctx)
    transition = report.discover.legacy_main_discover
    legacy = legacy_served(report, state)
    cands = candidates_from_report(report, legacy)
    exclude = hidden_offline_patterns(cfg.rules.hide_ids, state.targets, (c.id for c in cands))
    full_plan = plan_rules(cands, hide=cfg.rules.hide, transition=False, exclude_ere=exclude)
    full_text = render_conf(full_plan)
    if not transition:
        return full_plan, full_plan, full_text, full_text, files.discover_conf, None, legacy
    if files.transition_conf is None or files.dropin is None:
        raise PwairplayError(
            _("XDG_RUNTIME_DIR fehlt: die Übergangs-Config (alte Einrichtung läuft noch) braucht ihn.")
        )
    plan = plan_rules(cands, hide=cfg.rules.hide, transition=True, exclude_ere=exclude)
    text = render_conf(plan)
    dropin = render_dropin(
        pipewire_bin=pipewire_bin or pipewire_binary(dict(ctx.env)), transition_conf=files.transition_conf
    )
    return full_plan, plan, full_text, text, files.transition_conf, dropin, legacy


def config_for_apply(ctx: SystemContext) -> tuple[Config, list[str]]:
    """config.yaml + settings.yaml laden. Fehler → :class:`ConfigInvalid` bzw. :class:`ConfigTooNew` (apply
    schreibt dann nichts, der Suchdienst läuft mit der letzten Config weiter, ADR-0003 §3). Warnungen als Text."""
    loaded = load_config(ctx.paths)
    for ci in loaded.errors:
        msg = issue_message(ci.code, dict(ci.params))
        if ci.code == "config_too_new":
            raise ConfigTooNew(msg, **{k: v for k, v in ci.params.items() if k != "detail"})
        raise ConfigInvalid(msg, **{k: v for k, v in ci.params.items() if k != "detail"})
    return loaded.config, [issue_message(ci.code, dict(ci.params)) for ci in loaded.issues]


def prepare(
    ctx: SystemContext, *, avahi_timeout: float = AVAHI_TIMEOUT_S, cfg: Config | None = None
) -> Prepared:
    """Momentaufnahme + Regeln. ``cfg`` gibt eine Config vor (z. B. Vorschau von ``hide``, ohne zu schreiben);
    sonst wird sie geladen."""
    if cfg is None:
        cfg, warnings = config_for_apply(ctx)
    else:
        warnings = []
    state = program_state.load(ctx.paths)
    if state.problems:
        warnings.append(
            _("state.json verworfen ({why}), IDs werden neu vergeben.").format(why=state.problems[0])
        )
    snap: Snapshot = run_sync(
        collect_snapshot(ctx, cfg, known=state.targets, timeout=avahi_timeout),
        ctx.loop,
        timeout=avahi_timeout + 40,
    )
    if snap.pipewire_error is not None:
        raise PipeWireUnavailable(snap.pipewire_error)
    if snap.avahi_error is not None:
        raise AvahiUnavailable(snap.avahi_error)
    report = report_from_snapshot(snap, cfg)
    full_plan, plan, full_text, text, path, dropin, legacy = plan_from_report(ctx, report, cfg, state)
    return Prepared(
        snap=snap,
        report=report,
        cfg=cfg,
        state=state,
        files=files_for(ctx),
        transition=report.discover.legacy_main_discover,
        legacy=legacy,
        full_plan=full_plan,
        plan=plan,
        full_text=full_text,
        active_text=text,
        active_path=path,
        dropin_text=dropin,
        warnings=warnings,
    )


def reprepare(ctx: SystemContext, prev: Prepared, cfg: Config) -> Prepared:
    """Wie :func:`prepare` mit anderer Config, aber ohne neue Momentaufnahme (gleiche Geräte, gleiche IDs).

    Für ``hide``/``show``: Vorschau und anschließendes apply ohne zweite Avahi-Suche. Die Momentaufnahme hängt
    nur über ``rules.address``/``targets`` von der Config ab, die ``hide``/``show`` nicht ändern."""
    report = report_from_snapshot(prev.snap, cfg)
    full_plan, plan, full_text, text, path, dropin, legacy = plan_from_report(ctx, report, cfg, prev.state)
    return replace(
        prev,
        report=report,
        cfg=cfg,
        transition=report.discover.legacy_main_discover,
        legacy=legacy,
        full_plan=full_plan,
        plan=plan,
        full_text=full_text,
        active_text=text,
        active_path=path,
        dropin_text=dropin,
        warnings=list(prev.warnings),
    )


# ---------------------------------------------------------------- Prüfen nach dem Neustart


def verify(ctx: SystemContext, wait_s: float) -> tuple[bool, str, int | None]:
    """Dienst aktiv, MainPID und NRestarts ≥ :data:`STABLE_S` gleich, Client mit dieser PID im Graphen."""
    start = ctx.loop.now()
    seen: tuple[int | None, int | None] | None = None
    since = start
    last = _("Dienst wurde nicht aktiv")
    while ctx.loop.now() - start <= wait_s:
        info = unit_info(ctx)
        if info.active_state == "failed":
            return False, _("Dienst ist fehlgeschlagen (failed)"), None
        if info.active and info.main_pid:
            key = (info.main_pid, info.n_restarts)
            if key != seen:
                seen, since = key, ctx.loop.now()
            elif ctx.loop.now() - since >= STABLE_S:
                graph = read_graph(ctx)
                if graph is not None and any(graph.client_pid(cid) == info.main_pid for cid in graph.clients):
                    return True, "", info.main_pid
                last = _("kein Client mit PID {pid} im PipeWire-Graphen").format(pid=info.main_pid)
        else:
            seen = None
            last = _("Dienst nicht aktiv ({state})").format(state=info.active_state)
        sleep(ctx, POLL_S)
    return False, last, None


def journal_tail(ctx: SystemContext) -> str:
    try:
        res = _run(
            ctx,
            ["journalctl", "--user", "-u", DISCOVER_UNIT, "-n", "20", "--no-pager", "-o", "cat"],
            10.0,
        )
    except PwairplayError:
        return ""
    return res.stdout.strip() if res.ok else ""


# ---------------------------------------------------------------- Lautstärke-Schutz


def protect_volumes(
    ctx: SystemContext, graph: PwGraph, plan: RulePlan, state: ProgramState
) -> tuple[list[VolumeChange], set[str], list[str]]:
    """Neue eigene Ausgänge einmalig auf :data:`START_VOLUME`, alle eigenen auf höchstens :data:`MAX_VOLUME`.

    Rückgabe: (Änderungen, Ziel-IDs mit erledigter Startlautstärke, Warnungen). Nur Knoten ``airplay.<id>``.
    """
    expected = plan.expected_nodes()
    changes: list[VolumeChange] = []
    done: set[str] = set()
    warnings: list[str] = []
    for node in sorted(graph.nodes.values(), key=lambda n: n.id):
        if node.media_class != "Audio/Sink" or node.name not in expected:
            continue
        tid = str(expected[node.name].id)
        target: float | None = None
        if not state.volume_initialized(tid):
            if node.volume is None:
                continue  # Lautstärke unbekannt: beim nächsten Mal
            if node.volume > START_VOLUME + 0.005:
                target = START_VOLUME
            done.add(tid)
        elif node.volume is not None and node.volume > MAX_VOLUME + 0.005:
            target = MAX_VOLUME
        if target is None:
            continue
        try:
            res = _run(ctx, ["wpctl", "set-volume", str(node.id), f"{target:.2f}"], WPCTL_TIMEOUT_S)
        except PwairplayError as exc:
            res = CommandResult(("wpctl",), 1, "", str(exc))
        if res.ok:
            changes.append(VolumeChange(node.id, node.name, node.volume, target))
        else:
            done.discard(tid)
            warnings.append(
                _("Lautstärke von {node} nicht gesetzt: {detail}").format(
                    node=node.name, detail=res.stderr.strip()[:200]
                )
            )
    return changes, done, warnings


def wait_for_outputs(ctx: SystemContext, plan: RulePlan, wait_s: float) -> tuple[PwGraph | None, list[str]]:
    """Bis zu ``wait_s`` warten, bis alle erwarteten eigenen Ausgänge da sind. Rückgabe: Graph, fehlende."""
    expected = set(plan.expected_nodes())
    start = ctx.loop.now()
    graph: PwGraph | None = None
    while True:
        graph = read_graph(ctx)
        present = {n.name for n in graph.nodes.values()} if graph else set()
        missing = sorted(expected - present)
        if not missing or ctx.loop.now() - start >= wait_s:
            return graph, missing
        sleep(ctx, 1.0)


# ---------------------------------------------------------------- apply


def _current_without(ctx: SystemContext, p: Prepared, hide_ids: frozenset[str], cur: bytes | None) -> bool:
    """War die benutzte Config vor dem Ausblenden von ``hide_ids`` aktuell? Nur dann ist „ohne Neustart“
    richtig; sonst stecken noch andere Änderungen drin (z. B. reparierte Adresse, erste Einrichtung)."""
    if cur is None:
        return False
    # Nur IDs herausrechnen, die in der benutzten Config noch einen eigenen Ausgang haben (Regel 1 mit
    # ``airplay.target.id``); schon vorher ausgeblendete (oder adresslose) bleiben drin → kein unnötiger Neustart.
    text_now = cur.decode("utf-8", errors="replace")
    visible = {i for i in hide_ids if f'airplay.target.id = "{i}"' in text_now}
    rules = replace(p.cfg.rules, hide_ids=tuple(i for i in p.cfg.rules.hide_ids if i not in visible))
    old_cfg = replace(p.cfg, rules=rules)
    report = report_from_snapshot(p.snap, old_cfg)
    try:
        _f, _p, _ft, text, _path, _d, _l = plan_from_report(ctx, report, old_cfg, p.state)
    except PwairplayError:
        return False
    return text.encode("utf-8") == cur


def _legacy_busy(ctx: SystemContext, legacy: Sequence[LegacyOutput]) -> list[BusyOutput]:
    """Hörbarer Ton auf Ausgängen der alten Einrichtung, die entfernt werden sollen (wie bei eigenen).

    Hinweis: Die Pegelmessung erlaubt nur Gerätenamen aus ``[A-Za-z0-9._:@+-]`` (Positivliste in ``guard_argv``).
    Alte Ausgänge mit exotischem Namen (z. B. Leerzeichen, Umlaute, IPv6 mit ``%``) lassen sich deshalb nicht
    messen und gelten dann – sicherer Fehler – als belegt (``reason = "unmeasured"``); ``--force`` hilft."""
    graph = read_graph(ctx)
    if graph is None:
        return [BusyOutput(0, lo.node_name, lo.target_id, lo.node_name, "unmeasured") for lo in legacy]
    by_name = {lo.node_name: lo for lo in legacy}
    sinks = [n for n in graph.nodes.values() if n.name in by_name and n.media_class == "Audio/Sink"]
    out = audible_outputs(ctx, graph, sinks)
    return [replace(b, target_id=by_name[b.node_name].target_id) for b in out]


def _busy_outputs(
    ctx: SystemContext, main_pid: int | None, only_ids: frozenset[str] | None
) -> list[BusyOutput]:
    """Belegte eigene Ausgänge (``services.busy``): nur ``only_ids`` (Ausblenden ohne Neustart) oder alle
    (Neustart trennt alle). pw-dump nicht lesbar → als belegt melden (sicherer Fehler)."""
    graph = read_graph(ctx)
    if graph is None:
        return [BusyOutput(0, DISCOVER_UNIT, None, DISCOVER_UNIT, "unmeasured")]
    sinks = own_sinks(graph, main_pid)
    if only_ids is not None:
        sinks = [s for s in sinks if s.name[len(OWN_PREFIX) :] in only_ids]
    return audible_outputs(ctx, graph, sinks)


def _bridge_only(
    ctx: SystemContext,
    p: Prepared,
    bridge_ids: frozenset[str],
    cur: bytes | None,
    *,
    active_changed: bool,
    dropin_changed: bool,
    pending: bool,
) -> bool:
    """Wäre der Neustart **nur** wegen neuer Brücken-Duplikate nötig (S3-1)? Dann startet ``auto`` nicht neu.

    Ja, wenn die benutzte Config ohne diese Ziele unverändert wäre (wie :func:`_current_without`) bzw. – bei
    unveränderter Datei – nur ein Brücken-Neustart aussteht. Steht ein anderer Neustart aus (Ausblenden, frühere
    Aufschübe), nein."""
    if dropin_changed:
        return False
    reason = pending_reason(ctx) if pending else None
    if pending and not (reason or "").startswith(BRIDGE_PENDING):
        return False
    if not active_changed:
        return pending
    if not bridge_ids or cur is None:
        return False
    report = replace(p.report, targets=tuple(t for t in p.report.targets if str(t.id) not in bridge_ids))
    try:
        _f, _p, _ft, text, _path, _d, _l = plan_from_report(ctx, report, p.cfg, p.state)
    except PwairplayError:
        return False
    return text.encode("utf-8") == cur


def _plan_rename(plan: RulePlan) -> Callable[[str], str | None]:
    """Name eines eigenen Ausgangs vor dem Neustart → Name danach (Review S5).

    ``airplay.<id>``: bleibt, wenn die neuen Regeln ihn erzeugen, sonst None (ausgeblendet/offline). ``raop_sink.<rechner>.
    <ip>.<port>`` (Auffang-/Rechner-Regel): gehört er zu **genau einem** Ziel der neuen Regeln (Rechner + Port) →
    ``airplay.<id>``; zu einem bekannten Ziel ohne eigene Regel → None (die Regeln schließen bekannte Dienstnamen aus,
    der Name entsteht nicht wieder); sonst (unbekanntes Gerät) unverändert."""
    expected = plan.expected_nodes()
    known = [*plan.targets, *(c for c, _why in plan.skipped)]

    def hits(name: str, cands: Sequence[Any]) -> list[Any]:
        low = name.casefold()
        return [
            c
            for c in cands
            if low.startswith(f"raop_sink.{c.hostname.rstrip('.').casefold()}.")
            and low.endswith(f".{c.port}")
        ]

    def rename(name: str) -> str | None:
        if name.startswith("airplay."):
            return name if name in expected else None
        own = hits(name, plan.targets)
        if len(own) == 1:
            return "airplay." + str(own[0].id)
        if own or hits(name, known):
            return None
        return name

    return rename


def _restore_routing(
    ctx: SystemContext,
    result: ApplyResult,
    saved: RoutingSnapshot,
    wait_s: float,
    rename: Callable[[str], str | None] | None = None,
) -> None:
    failed: list[RouteOutcome] = []
    if rename is not None:
        saved, failed = routing.remap(saved, rename)
    rr = routing.restore(ctx, saved, wait_s=wait_s, reader=read_graph)
    result.routing_restored += rr.restored
    result.routing_failed += failed + rr.failed
    result.routing_gone += rr.gone
    for o in failed + rr.failed:
        what = (
            _("Standardausgang")
            if o.kind == "default"
            else _("Stream {app}").format(app=o.app or f"#{o.serial}")
        )
        result.warnings.append(
            _("{what} nicht nach {node} zurückgeholt ({reason})").format(
                what=what, node=o.sink_name, reason=o.reason
            )
            + (f": {o.detail}" if o.detail else "")
        )


def _before_restart(ctx: SystemContext, result: ApplyResult, main_pid: int | None) -> RoutingSnapshot:
    """Vor jedem Neustart: Routing merken, dann eigene ``airplay.*``-Ausgänge suspendieren (TEARDOWN)."""
    graph = read_graph(ctx)
    saved = routing.snapshot(graph, main_pid)
    if graph is None:
        result.warnings.append(
            _(
                "Routing vor dem Neustart nicht gesichert und Ausgänge nicht suspendiert: PipeWire-Graph nicht lesbar"
            )
        )
    else:
        done, warns = routing.suspend_own_outputs(ctx, main_pid, graph=graph)
        result.suspended += done
        result.warnings += warns
    return saved


def _write(path: Path, text: str | None) -> None:
    if text is None:
        remove_entry(path)
    else:
        atomic_write_bytes(path, text.encode("utf-8"), mode=0o644)


def _restore(path: Path, data: bytes | None) -> None:
    if data is None:
        remove_entry(path)
    else:
        atomic_write_bytes(path, data, mode=0o644)


def missing_outputs_now(graph: PwGraph | None, plan: RulePlan, hide_ids: Collection[str] = ()) -> list[str]:
    """Punkt 12: erwartete eigene Ausgänge (``plan.expected_nodes()`` ohne ausgeblendete Ziel-IDs), die im Graphen
    fehlen. Graph nicht lesbar → leer (nichts raten)."""
    if graph is None:
        return []
    hidden = {OWN_PREFIX + str(i) for i in hide_ids}
    expected = set(plan.expected_nodes()) - hidden
    present = {n.name for n in graph.nodes.values()}
    return sorted(expected - present)


def _missing_path(ctx: SystemContext) -> Path | None:
    return ctx.paths.runtime_dir / MISSING_MARKER if ctx.paths.runtime_dir else None


def _note_missing_restart(ctx: SystemContext, names: Sequence[str]) -> None:
    path = _missing_path(ctx)
    if path is not None:
        text = ctx.clock().isoformat(timespec="seconds") + "\n" + " ".join(sorted(names)) + "\n"
        with contextlib.suppress(OSError):
            atomic_write_bytes(path, text.encode(), mode=0o600)


def _missing_recently_restarted(ctx: SystemContext, names: Sequence[str]) -> bool:
    """Wurde für genau diese fehlenden Ausgänge in den letzten :data:`MISSING_RETRY_S` s schon neu gestartet?"""
    raw = _read(_missing_path(ctx))
    if not raw:
        return False
    lines = raw.decode("utf-8", "replace").splitlines()
    try:
        at = datetime.fromisoformat(lines[0].strip())
    except (IndexError, ValueError):
        return False
    same = (lines[1].split() if len(lines) > 1 else []) == sorted(names)
    return same and timedelta(0) <= ctx.clock() - at < timedelta(seconds=MISSING_RETRY_S)


def _marker(ctx: SystemContext) -> Path | None:
    return ctx.paths.runtime_dir / RESTART_MARKER if ctx.paths.runtime_dir else None


def apply(
    ctx: SystemContext,
    *,
    yes: bool,
    force: bool = False,
    wait_s: float = WAIT_S,
    prepared: Prepared | None = None,
    on_step: Callable[[str], None] | None = None,
    hide_now: Collection[str] = (),
    auto: bool = False,
) -> ApplyResult:
    """Siehe Moduldoku. Ohne ``yes``: nur Probelauf (nichts schreiben, nichts starten).

    ``hide_now`` (S2-16): IDs, die gerade **nur** ausgeblendet wurden. Läuft der Suchdienst, wird er dann nicht
    neu gestartet: die Config wird geschrieben, genau die Ausgänge ``airplay.<id>`` werden zerstört
    (``services.hide_now``), der Neustart wird nachgeholt (``apply-pending``, ``result.deferred``). Belegt ist
    dann nur, was auf diesen Ausgängen hörbar spielt; sonst (Neustart) alle eigenen Ausgänge
    (``services.busy``).

    ``auto`` (S3-1): Aufruf ohne Klick (``ensure --refresh``). Belegtes AirPlay oder nur Brücken-Duplikate →
    kein Neustart, sondern aufgeschoben (``deferred_reason``); siehe Moduldoku Punkt 9."""
    p = prepared or prepare(ctx)
    # S3-1: neue Brücken-Duplikate (AirCast) beim ersten Sehen ausblenden (geschrieben wird erst mit ``yes``).
    known_ids = {str(k.id) for k in p.state.targets}
    new_bridges = sorted(
        str(t.id)
        for t in bridge_duplicates(p.report.targets, p.state.targets, now=ctx.clock())
        if not t.hidden and str(t.id) not in known_ids
    )
    if new_bridges:
        ids = tuple(sorted(set(p.cfg.rules.hide_ids) | set(new_bridges)))
        p = reprepare(ctx, p, replace(p.cfg, rules=replace(p.cfg.rules, hide_ids=ids)))
    bridges = bridge_duplicates(p.report.targets, p.state.targets, now=ctx.clock())
    fresh_bridge_ids = frozenset(str(t.id) for t in bridges if t.hidden and str(t.id) not in known_ids)
    files = p.files
    cur_active = _read(p.active_path)
    cur_full = _read(files.discover_conf)
    cur_dropin = _read(files.dropin)
    active_changed = cur_active != p.active_text.encode("utf-8")
    full_changed = cur_full != p.full_text.encode("utf-8")
    want_dropin = p.dropin_text.encode("utf-8") if p.dropin_text is not None else None
    dropin_changed = cur_dropin != want_dropin
    info = unit_info(ctx)
    # Ausblenden ohne Neustart: Neustart steht noch aus (S2-16); gilt nur für denselben Suchdienst-Prozess.
    pending = apply_pending(ctx, info.main_pid if info.active else 0)
    restart_reason: str | None = None
    if active_changed or dropin_changed:
        restart_reason = "config_changed"
    elif info.usable and not info.active:
        restart_reason = "not_running"
    elif pending and info.active:
        restart_reason = "pending"
    missing_before: list[str] = []
    missing_warning: str | None = None
    if restart_reason is None and info.usable and info.active:
        missing_before = missing_outputs_now(read_graph(ctx), p.plan, p.cfg.rules.hide_ids)
        if missing_before:
            if auto and _missing_recently_restarted(ctx, missing_before):
                missing_warning = _(
                    "Eigene Ausgänge fehlen weiterhin ({names}); der Suchdienst wurde dafür eben erst neu gestartet, "
                    "nächster automatischer Versuch frühestens in {min:g} min (sofort: Neu einlesen)."
                ).format(names=", ".join(missing_before), min=MISSING_RETRY_S / 60)
            else:
                restart_reason = "outputs_missing"
    need_restart = restart_reason is not None
    result = ApplyResult(
        dry_run=not yes,
        transition=p.transition,
        plan=p.plan,
        full_plan=p.full_plan,
        active_path=p.active_path,
        active_text=p.active_text,
        active_changed=active_changed,
        full_changed=full_changed,
        dropin_changed=dropin_changed,
        unit=info,
        need_restart=need_restart and info.usable,
        legacy=p.legacy,
        warnings=list(p.warnings),
        bridge_hidden=list(new_bridges),
        bridge_outputs=sorted({o.node_name for t in bridges for o in t.outputs}),
        restart_reason=restart_reason if info.usable else None,
        missing_before=missing_before,
    )
    if missing_warning is not None:
        result.warnings.append(missing_warning)
    hide_ids = frozenset(str(i) for i in hide_now)
    # S2-17b: Ausgänge der alten Einrichtung zu ausgeblendeten Zielen (bei jedem apply entfernen)
    legacy_hidden = hidden_legacy_outputs(p.report.targets)
    result.legacy_to_remove = [lo.node_name for lo in legacy_hidden]
    if legacy_hidden:
        g = read_graph(ctx)
        result.default_planned = plan_default_moves(g, legacy_hidden) if g is not None else []
    defer = (
        bool(hide_ids)
        and need_restart
        and info.usable
        and info.active
        and not dropin_changed
        # Steht schon ein Neustart aus, darf ein weiteres Ausblenden ihn erneut verschieben (der Prozess hat
        # ohnehin noch die alten Regeln; ADR-0005 Nachtrag S2-16, Punkt 2).
        and (pending or _current_without(ctx, p, hide_ids, cur_active))
    )
    if defer:
        result.need_restart = False
        result.deferred = True
    auto_reason: str | None = None
    if auto and not defer and need_restart and info.usable and info.active:
        result.in_use = routing.in_use(read_graph(ctx), info.main_pid)
        if _bridge_only(
            ctx,
            p,
            fresh_bridge_ids,
            cur_active,
            active_changed=active_changed,
            dropin_changed=dropin_changed,
            pending=pending,
        ):
            auto_reason = "bridge_only"
        elif result.in_use:
            auto_reason = "airplay_in_use"
    if auto_reason is not None:
        result.need_restart = False
        result.deferred = True
        result.deferred_reason = auto_reason
    if info.masked:
        result.warnings.append(
            _(
                "Suchdienst {unit} ist für diesen Benutzer abgeschaltet (maskiert): wieder einschalten mit "
                "airplayctl install --yes."
            ).format(unit=DISCOVER_UNIT)
        )
    elif not info.loaded:
        result.warnings.append(
            _("Suchdienst {unit} ist nicht eingerichtet: erst airplayctl install --yes.").format(
                unit=DISCOVER_UNIT
            )
        )
    elif not info.usable:
        result.warnings.append(
            _("Suchdienst {unit} ist nicht eingeschaltet: airplayctl ensure (bzw. install --yes).").format(
                unit=DISCOVER_UNIT
            )
        )
    if not yes:
        return result

    def step(text: str) -> None:
        if on_step is not None:
            on_step(text)

    with apply_lock(ctx):
        restart = need_restart and info.usable and not defer and auto_reason is None
        pending_pid = info.main_pid
        if (restart or defer) and info.active:
            # Review S1: unter der Sperre frisch prüfen – hat jemand den Suchdienst inzwischen neu gestartet, gelten
            # Belegt-Prüfung, Schnappschuss und Suspend der alten MainPID nicht mehr.
            fresh = unit_info(ctx)
            changed_pid = not fresh.active or fresh.main_pid != info.main_pid
            use: list[InUse] = []
            if changed_pid:
                if not (auto and restart):
                    raise PwairplayError(
                        _(
                            "Der Suchdienst wurde während apply neu gestartet (PID {old} → {new}): bitte apply erneut "
                            "ausführen."
                        ).format(old=info.main_pid, new=fresh.main_pid)
                    )
                use = [InUse("unreadable", "", _("Suchdienst wurde inzwischen neu gestartet"))]
                pending_pid = fresh.main_pid if fresh.active else 0
            elif auto and restart:
                use = routing.in_use(read_graph(ctx), info.main_pid)
            if use:
                restart = False
                auto_reason = "airplay_in_use"
                result.in_use = use
                result.need_restart = False
                result.deferred = True
                result.deferred_reason = auto_reason
        busy: list[BusyOutput] = []
        if (restart or defer) and info.active:
            busy += _busy_outputs(ctx, info.main_pid, hide_ids if defer else None)
        if legacy_hidden:
            busy += _legacy_busy(ctx, legacy_hidden)
        if busy:
            result.busy_outputs = busy
            if not force:
                names = ", ".join(b.name for b in busy)
                text = (
                    _(
                        "Über {outputs} läuft gerade hörbarer Ton (oder der Pegel ist nicht messbar). Ausblenden "
                        "entfernt genau diesen Ausgang, der Ton wechselt dann zum Standardausgang: erst die "
                        "Wiedergabe beenden oder mit --force."
                    )
                    if defer or not restart
                    else _(
                        "Über {outputs} läuft gerade hörbarer Ton (oder der Pegel ist nicht messbar). Ein Neustart "
                        "des Suchdienstes (nötig z. B. zum Einblenden oder nach Adressänderungen) trennt alle "
                        "AirPlay-Ausgänge kurz: erst die Wiedergabe beenden oder mit --force."
                    )
                ).format(outputs=names)
                exc = BusyStreaming(text, outputs=names)
                exc.busy_outputs = tuple(busy)  # type: ignore[attr-defined]
                raise exc

        # Schreiben (vorher Stand merken für den Rückfall).
        if new_bridges:
            set_hidden(ctx, new_bridges, True)
        if full_changed:
            if cur_full is not None:
                atomic_write_bytes(files.discover_prev, cur_full, mode=0o644)
            _write(files.discover_conf, p.full_text)
        if p.transition:
            assert files.dropin is not None and files.transition_conf is not None
            if active_changed:
                _write(files.transition_conf, p.active_text)
            if dropin_changed:
                _write(files.dropin, p.dropin_text)
        elif files.dropin is not None and cur_dropin is not None:
            remove_entry(files.dropin)
            if files.transition_conf is not None:
                remove_entry(files.transition_conf)
        if dropin_changed and info.loaded:
            _check(_systemctl(ctx, "daemon-reload"), "systemctl --user daemon-reload")

        state = update_known(p.state, p.snap.services, _ids(p.report), p.legacy, ctx.clock())
        program_state.save(ctx.paths, state)

        if legacy_hidden:
            step(_("Ausgänge der alten Einrichtung zu ausgeblendeten Zielen entfernen"))
            lr = remove_legacy_outputs(ctx, legacy_hidden)
            result.legacy_removed = lr.removed
            result.not_removed += lr.not_removed
            result.collateral += lr.collateral
            result.default_moved = list(lr.default_moved)
            for line in lr.not_removed:
                result.warnings.append(
                    _("Ausgang der alten Einrichtung nicht entfernt: {detail}").format(detail=line)
                )
            for line in lr.collateral:
                result.warnings.append(
                    _(
                        "ACHTUNG: nach pw-cli destroy fehlt zusätzlich {node} – möglicherweise wurde eine Objekt-ID "
                        "neu vergeben. Bitte prüfen (airplayctl status, pavucontrol)."
                    ).format(node=line)
                )
        if defer:
            step(_("Ausgeblendete Ausgänge entfernen (ohne Neustart des Suchdienstes)"))
            rr = remove_own_outputs(ctx, hide_ids, info.main_pid)
            result.removed_outputs = rr.removed
            result.not_removed += rr.not_removed
            for line in rr.not_removed:
                result.warnings.append(_("Ausgang nicht entfernt: {detail}").format(detail=line))
            for line in rr.collateral:
                result.warnings.append(
                    _(
                        "ACHTUNG: nach pw-cli destroy fehlt zusätzlich {node} – möglicherweise wurde eine Objekt-ID "
                        "neu vergeben. Bitte prüfen (airplayctl status, pavucontrol)."
                    ).format(node=line)
                )
            result.collateral += rr.collateral
            mark_pending(ctx, info.main_pid, "hide " + " ".join(sorted(hide_ids)))
            result.pid = info.main_pid
        elif auto_reason is not None:
            step(_("Neustart des Suchdienstes aufgeschoben ({why})").format(why=auto_reason))
            tag = BRIDGE_PENDING if auto_reason == "bridge_only" else "auto " + auto_reason
            mark_pending(ctx, pending_pid, (tag + " " + " ".join(sorted(fresh_bridge_ids))).strip())
            result.pid = pending_pid
        elif restart:
            verb = "restart" if info.active else "start"
            saved = RoutingSnapshot()
            if info.active:
                saved = _before_restart(ctx, result, info.main_pid)
                result.routing_saved = saved
            # Marker erst nach Schnappschuss/Suspend (≤ 2 s), damit seine Frist den Neustart wirklich abdeckt.
            marker = _marker(ctx)
            if marker is not None:
                until = ctx.clock() + timedelta(seconds=wait_s + 5)
                atomic_write_bytes(marker, until.isoformat(timespec="seconds").encode() + b"\n", mode=0o600)
            step(_("systemctl --user {verb} {unit}").format(verb=verb, unit=DISCOVER_UNIT))
            res = _systemctl(ctx, verb, DISCOVER_UNIT)
            ok, why, pid = (False, res.stderr.strip()[:300], None) if not res.ok else verify(ctx, wait_s)
            if not ok:
                result.error = _("Suchdienst läuft nach dem Neustart nicht: {why}").format(why=why)
                result.journal = journal_tail(ctx)
                step(_("Rückfall auf die vorige Config"))
                if p.transition:
                    assert files.transition_conf is not None and files.dropin is not None
                    _restore(files.transition_conf, cur_active)
                    _restore(files.dropin, cur_dropin)
                else:
                    if files.dropin is not None and cur_dropin is not None:
                        _restore(files.dropin, cur_dropin)
                _restore(files.discover_conf, cur_full)
                if dropin_changed:
                    _systemctl(ctx, "daemon-reload")
                now = unit_info(ctx)
                if now.active:
                    _before_restart(ctx, result, now.main_pid)  # TEARDOWN auch vor dem Rückfall-Neustart
                _systemctl(ctx, "restart", DISCOVER_UNIT)
                result.rolled_back = True
                if new_bridges:
                    result.warnings.append(
                        _(
                            "Rückfall: die Ausblendung der Brücken-Duplikate {ids} bleibt in settings.yaml stehen "
                            "(★ im Fenster schaltet sie wieder ein)."
                        ).format(ids=", ".join(new_bridges))
                    )
                if not saved.empty:
                    step(_("Routing zurückholen (Standardausgang, Streams)"))
                    _restore_routing(ctx, result, saved, wait_s)
                if marker is not None:
                    remove_entry(marker)
                return result
            result.restarted = info.active
            result.started = not info.active
            result.pid = pid
            if restart_reason == "outputs_missing":
                _note_missing_restart(ctx, missing_before)
            if marker is not None:
                remove_entry(marker)
            clear_pending(ctx)
        else:
            result.pid = info.main_pid

        if info.usable:
            graph, missing = wait_for_outputs(ctx, p.plan, wait_s if restart else 0.0)
            # Aufgeschoben (auto): neue Ausgänge fehlen erwartungsgemäß bis zum Neustart, keine Standby-Warnung.
            result.missing_outputs = [] if result.deferred_reason else missing
            if result.routing_saved is not None and not result.routing_saved.empty:
                step(_("Routing zurückholen (Standardausgang, Streams)"))
                _restore_routing(
                    ctx,
                    result,
                    result.routing_saved,
                    min(wait_s, RESTORE_EXTRA_WAIT_S),
                    rename=_plan_rename(p.plan),
                )
                graph = read_graph(ctx) or graph
            if graph is not None:
                changes, done, warns = protect_volumes(ctx, graph, p.plan, state)
                result.volumes = changes
                result.warnings += warns
                if done:
                    program_state.save(ctx.paths, state.with_volume_initialized(done))
    return result


def _ids(report: StatusReport) -> dict[str, Any]:
    return {t.service_name: t.id for t in report.targets if t.service_name}


# ---------------------------------------------------------------- Status


def discover_status(
    ctx: SystemContext, report: StatusReport, cfg: Config, state: ProgramState
) -> DiscoverStatus:
    """DiscoverStatus für ``status``: Backend systemd, läuft, PID, benutzte Config aktuell?"""
    info = unit_info(ctx)
    files = files_for(ctx)
    try:
        _f, _p, _ft, text, path, dropin, _l = plan_from_report(ctx, report, cfg, state)
        current = (
            _read(path) == text.encode("utf-8")
            and _read(files.dropin) == (dropin.encode("utf-8") if dropin is not None else None)
            # Ausblenden ohne Neustart: der Prozess kennt die Regeln noch nicht
            and not apply_pending(ctx, info.main_pid if info.active else 0)
        )
    except PwairplayError:
        path, current = files.discover_conf, False
    until: datetime | None = None
    marker = _marker(ctx)
    raw = _read(marker)
    if raw:
        with contextlib.suppress(ValueError):
            until = datetime.fromisoformat(raw.decode().strip())
            if until < ctx.clock():
                until = None
    return replace(
        report.discover,
        backend="systemd" if info.loaded else "none",
        running=info.active,
        pid=info.main_pid if info.active else None,
        config_path=str(path),
        config_current=current,
        restart_expected_until=until,
    )
