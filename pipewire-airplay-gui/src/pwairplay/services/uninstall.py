"""``airplayctl uninstall``: alte Einrichtung (setup-airplay.sh) und eigene Dateien entfernen, mit Sicherung.

Ablauf (S1-9, ADR-0002 Abschnitt 5):

1. :func:`plan_uninstall` liest nur: welche Dateien da sind, ob sie wirklich von uns bzw. setup-airplay.sh stammen
   (Inhalt prüfen; fremde Dateien gleichen Namens bleiben), Zustand der Units (``systemctl --user is-enabled`` /
   ``is-active``), was in den WirePlumber-Zustandsdateien entfernt würde. Ohne ``--yes`` ist das der Probelauf.
2. :func:`execute` sichert **zuerst** jede betroffene Datei nach
   ``$XDG_STATE_HOME/pipewire-airplay-gui/backup/<zeitstempel>/`` (``manifest.json`` zuletzt und atomar = Commit-
   Punkt), dann: Units stoppen/abschalten (nur genau diese Namen), Unit-Dateien und ``*.wants``-Links entfernen,
   ``daemon-reload``, übrige Dateien entfernen. Mit ``restart_pipewire``: ``stop wireplumber`` → WirePlumber-Dateien
   sichern und ändern → ``restart pipewire pipewire-pulse`` → ``start wireplumber`` (WirePlumber überschreibt die
   Dateien, solange es läuft). Ohne Neustart werden die WirePlumber-Einträge nur als „bleibt bis Neustart“ gemeldet.
3. :func:`plan_restore` / :func:`execute` mit einem Restore-Plan schreiben die Sicherung bitgenau zurück (Inhalt,
   Rechte, Symlinks), sichern vorher die aktuelle abweichende Version (neuer Sicherungsordner), ``daemon-reload``,
   ``enable``/``start`` für Units, die vorher enabled/active waren. WirePlumber-Dateien nur mit ``restart_pipewire``.
   Wiederhergestellt werden nur Pfade, die ``uninstall`` selbst anfassen würde (Manifest wird nicht blind vertraut).

Nie: Prozesse beenden, sudo, Dateien außerhalb der Liste unten, Symlink-Ziele (nur der Link wird entfernt).

JSON (``airplayctl uninstall --json``, ``schema_version`` 1, Felder stabil):

- ``command``: ``"uninstall"`` | ``"restore"``; ``dry_run``: bool; ``restart_pipewire``: bool; ``ok``: bool
- ``backup_dir``: angelegter Sicherungsordner (bzw. bei restore die Quelle) oder null
- ``actions``: Liste von ``{kind, category, reason, path, unit, entries, before, status, error}``

  - ``kind``: ``remove_file`` | ``remove_unit`` | ``edit_file`` | ``keep`` | ``pending_restart`` |
    ``restore_file`` | ``enable_unit`` | ``start_unit`` | ``daemon_reload`` | ``restart_audio``
  - ``category``: ``legacy`` (setup-airplay.sh/Handarbeit) | ``own`` (pipewire-airplay-gui) | ``wireplumber`` |
    ``system``
  - ``reason``: stabiler Code, siehe :data:`REASON_TEXTS`
  - ``entries``: betroffene Einträge (WirePlumber) bzw. ``[]``; ``before``: ``{enabled, active}`` bei Units, sonst null
  - ``status``: ``planned`` (Probelauf) | ``done`` | ``unchanged`` | ``skipped`` | ``failed``; ``error``: Text oder null
- ``errors``: Liste von Texten; ``hints``: Liste von Texten
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pwairplay import __version__
from pwairplay.errors import PwairplayError
from pwairplay.i18n import N_, _
from pwairplay.services.wpstate import EditResult, edit_default_nodes, edit_restore_stream
from pwairplay.system.command import CommandResult
from pwairplay.system.context import SystemContext
from pwairplay.system.files import (
    atomic_symlink,
    atomic_write_bytes,
    fsync_dir,
    remove_entry,
    sha256_bytes,
)
from pwairplay.system.ops import run_sync
from pwairplay.system.paths import APP

SCHEMA_VERSION = 1
MANIFEST = "manifest.json"
APP_ID = "io.github.dajuly20.PipewireAirplayGui"
LEGACY_UNIT = "raop-music-assistant.service"
#: ADR-0002 nennt den Namen ``pipewire-airplay-gui-discover.service``, Konzept 8 ``airplay-discover.service``.
OWN_UNITS = ("pipewire-airplay-gui-discover.service", "airplay-discover.service")
DISABLED_SUFFIX = ".disabled-by-pipewire-airplay-gui"
SYSTEMCTL_TIMEOUT_S = 20.0
RESTART_TIMEOUT_S = 45.0
AUDIO_UNITS = ("pipewire.service", "pipewire-pulse.service")
WP_UNIT = "wireplumber.service"

AFTER_RESTART_HINT = N_(
    "Nach dem Neustart: Chrome und Claude-App neu starten; ReSpeaker ggf. in pavucontrol aus/an. "
    "AirPlay-Ausgänge gibt es danach erst wieder mit dem neuen Suchdienst (Phase 1) oder per --restore."
)

REASON_TEXTS: Mapping[str, str] = {
    "legacy_discover_conf": N_("raop-discover im Haupt-PipeWire, aus setup-airplay.sh"),
    "legacy_discover_disabled": N_("abgeschaltete raop-discover-Datei"),
    "legacy_ma_conf": N_("Config des Zusatzdienstes Music Assistant"),
    "legacy_unit": N_("alter Zusatzdienst"),
    "legacy_unit_link": N_("Einschalt-Link des alten Zusatzdienstes"),
    "own_unit": N_("eigener Suchdienst"),
    "own_unit_link": N_("Einschalt-Link des eigenen Suchdienstes"),
    "own_autostart": N_("Autostart des Tray-Programms"),
    "own_discover_conf": N_("erzeugte Discover-Config"),
    "own_discover_prev": N_("vorige Discover-Config"),
    "own_rules": N_("Eingabe der Regel-Erzeugung"),
    "wp_default_nodes": N_("WirePlumber: gemerkte Standardausgänge"),
    "wp_restore_stream": N_("WirePlumber: gemerkte Lautstärken und Ziele"),
    "foreign_content": N_("fremder Inhalt, bleibt"),
    "main_discover_running": N_("raop-discover läuft im Haupt-PipeWire weiter"),
    "units_changed": N_("systemd neu einlesen"),
    "audio_restart": N_("PipeWire neu starten"),
    "restore": N_("aus der Sicherung"),
}


class UninstallError(PwairplayError):
    code = "uninstall_failed"


# ---------------------------------------------------------------- Pfade


@dataclass(frozen=True, slots=True)
class Layout:
    """Alle Pfade, die uninstall anfassen darf (und sonst keine)."""

    config_home: Path
    state_home: Path

    @classmethod
    def from_ctx(cls, ctx: SystemContext) -> Layout:
        return cls(config_home=ctx.paths.config_dir.parent, state_home=ctx.paths.state_dir.parent)

    @property
    def app_state(self) -> Path:
        return self.state_home / APP

    @property
    def backup_root(self) -> Path:
        return self.app_state / "backup"

    @property
    def unit_dir(self) -> Path:
        return self.config_home / "systemd" / "user"

    @property
    def pipewire_dir(self) -> Path:
        return self.config_home / "pipewire"

    @property
    def wireplumber_dir(self) -> Path:
        return self.state_home / "wireplumber"

    def files(self) -> list[tuple[Path, str, str]]:
        """(Pfad, Kategorie, Grund) aller Einzeldateien außer Units und WirePlumber."""
        dropin = self.pipewire_dir / "pipewire.conf.d"
        return [
            (dropin / "raop-discover.conf", "legacy", "legacy_discover_conf"),
            (dropin / ("raop-discover.conf" + DISABLED_SUFFIX), "legacy", "legacy_discover_disabled"),
            (self.pipewire_dir / "raop-music-assistant.conf", "legacy", "legacy_ma_conf"),
            (self.config_home / "autostart" / f"{APP_ID}.desktop", "own", "own_autostart"),
            (self.app_state / "discover.conf", "own", "own_discover_conf"),
            (self.app_state / "discover.conf.prev", "own", "own_discover_prev"),
            (self.app_state / "rules.json", "own", "own_rules"),
        ]

    def units(self) -> list[tuple[str, str]]:
        """(Unit-Name, Kategorie)."""
        return [(LEGACY_UNIT, "legacy"), *((u, "own") for u in OWN_UNITS)]

    def wp_files(self) -> list[tuple[Path, str, Callable[[bytes], EditResult]]]:
        return [
            (self.wireplumber_dir / "default-nodes", "wp_default_nodes", edit_default_nodes),
            (self.wireplumber_dir / "restore-stream", "wp_restore_stream", edit_restore_stream),
        ]

    def unit_links(self, unit: str) -> list[Path]:
        """Symlinks ``<unit_dir>/*.wants|*.requires/<unit>`` (nur Links, keine echten Dateien)."""
        out: list[Path] = []
        if not self.unit_dir.is_dir():
            return out
        for d in sorted(self.unit_dir.iterdir()):
            if d.is_dir() and not d.is_symlink() and d.name.endswith((".wants", ".requires")):
                link = d / unit
                if link.is_symlink():
                    out.append(link)
        return out

    def is_allowed(self, path: Path) -> bool:
        """Darf restore diesen Pfad schreiben? Nur Pfade, die uninstall selbst anfassen würde."""
        known = {p for p, _c, _r in self.files()} | {p for p, _r, _f in self.wp_files()}
        units = {u for u, _c in self.units()}
        known |= {self.unit_dir / u for u in units}
        if path in known:
            return True
        parent = path.parent
        return (
            path.name in units
            and parent.parent == self.unit_dir
            and parent.name.endswith((".wants", ".requires"))
        )


# ---------------------------------------------------------------- Prüfungen (rein)

_MODULE_RE = re.compile(r"libpipewire-module-raop-discover\b")
_SINK_RE = re.compile(r"libpipewire-module-raop-sink\b")
_LEGACY_EXEC_RE = re.compile(r"^\s*ExecStart\s*=.*\bpipewire\s+-c\s+\S*raop-music-assistant\.conf\b", re.M)
_OWN_EXEC_RE = re.compile(
    r"^\s*ExecStart\s*=.*\bpipewire\s+-c\s+\S*pipewire-airplay-gui/discover\.conf\b", re.M
)


def _active_lines(text: str) -> str:
    """Zeilen ohne Kommentare (``#``) – ein auskommentiertes Modul zählt nicht."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", ";")))


def owns_file(reason: str, data: bytes) -> bool:
    """Stammt die Datei wirklich von setup-airplay.sh bzw. pipewire-airplay-gui? Fremde gleichen Namens: False."""
    text = _active_lines(data.decode("utf-8", "replace"))
    if reason in ("legacy_discover_conf", "legacy_discover_disabled"):
        return bool(_MODULE_RE.search(text))
    if reason == "legacy_ma_conf":
        return bool(_SINK_RE.search(text))
    if reason == "own_autostart":
        return bool(re.search(r"^\s*Exec\s*=.*pipewire-airplay-gui", text, re.M))
    return reason.startswith("own_")  # own_discover_*/own_rules liegen in unserem eigenen Zustandsordner


def owns_unit(unit: str, data: bytes) -> bool:
    text = _active_lines(data.decode("utf-8", "replace"))
    if unit == LEGACY_UNIT:
        return bool(_LEGACY_EXEC_RE.search(text))
    return bool(_OWN_EXEC_RE.search(text))


# ---------------------------------------------------------------- Datenmodell


@dataclass
class Action:
    kind: str
    category: str
    reason: str
    path: Path | None = None
    unit: str | None = None
    entries: tuple[str, ...] = ()
    before: dict[str, str] | None = None
    status: str = "planned"
    error: str | None = None
    #: nur restore: Eintrag aus dem Manifest
    manifest_entry: dict[str, Any] | None = None
    links: tuple[Path, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "category": self.category,
            "reason": self.reason,
            "path": str(self.path) if self.path else None,
            "unit": self.unit,
            "entries": list(self.entries),
            "before": self.before,
            "status": self.status,
            "error": self.error,
        }


@dataclass
class Plan:
    command: str  # "uninstall" | "restore"
    restart_pipewire: bool
    actions: list[Action] = field(default_factory=list)
    source_dir: Path | None = None  # restore: Sicherungsordner
    backup_dir: Path | None = None  # angelegte Sicherung
    errors: list[str] = field(default_factory=list)
    dry_run: bool = True
    backup_root: Path | None = None

    @property
    def ok(self) -> bool:
        return not self.errors and not any(a.status == "failed" for a in self.actions)

    def changes(self) -> list[Action]:
        return [a for a in self.actions if a.kind not in ("keep", "pending_restart")]


# ---------------------------------------------------------------- systemctl


def _run(ctx: SystemContext, argv: Sequence[str], timeout: float = SYSTEMCTL_TIMEOUT_S) -> CommandResult:
    return run_sync(ctx.runner.run(list(argv), timeout=timeout), ctx.loop, timeout=timeout + 5)


def _systemctl(ctx: SystemContext, *args: str, timeout: float = SYSTEMCTL_TIMEOUT_S) -> CommandResult:
    return _run(ctx, ["systemctl", "--user", *args], timeout)


def unit_state(ctx: SystemContext, unit: str) -> dict[str, str]:
    """``{"enabled": …, "active": …}`` laut systemctl (nur lesend); ``unknown``, wenn nicht ermittelbar."""
    out: dict[str, str] = {}
    for key, verb in (("enabled", "is-enabled"), ("active", "is-active")):
        try:
            res = _systemctl(ctx, verb, unit)
            out[key] = res.stdout.strip().splitlines()[0] if res.stdout.strip() else "unknown"
        except PwairplayError:
            out[key] = "unknown"
    return out


def _check(res: CommandResult, what: str) -> None:
    if not res.ok:
        raise UninstallError(
            _("{what} fehlgeschlagen (Exit {rc}): {detail}").format(
                what=what, rc=res.returncode, detail=res.stderr.strip()[:300]
            )
        )


# ---------------------------------------------------------------- Planen


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def _exists(path: Path) -> bool:
    return path.is_symlink() or path.exists()


def plan_uninstall(ctx: SystemContext, *, restart_pipewire: bool) -> Plan:
    """Nur lesen: was uninstall tun würde."""
    lay = Layout.from_ctx(ctx)
    plan = Plan("uninstall", restart_pipewire, backup_root=lay.backup_root)
    for unit, category in lay.units():
        path = lay.unit_dir / unit
        if not _exists(path):
            continue
        data = _read(path)
        if data is None or not owns_unit(unit, data):
            plan.actions.append(Action("keep", category, "foreign_content", path=path, unit=unit))
            continue
        reason = "legacy_unit" if category == "legacy" else "own_unit"
        plan.actions.append(
            Action(
                "remove_unit",
                category,
                reason,
                path=path,
                unit=unit,
                before=unit_state(ctx, unit),
                links=tuple(lay.unit_links(unit)),
            )
        )
    if any(a.kind == "remove_unit" for a in plan.actions):
        plan.actions.append(Action("daemon_reload", "system", "units_changed"))
    for path, category, reason in lay.files():
        if not _exists(path):
            continue
        data = _read(path)
        if data is None or not owns_file(reason, data):
            plan.actions.append(Action("keep", category, "foreign_content", path=path))
            continue
        plan.actions.append(Action("remove_file", category, reason, path=path))
    removes_main_discover = any(
        a.kind == "remove_file" and a.reason == "legacy_discover_conf" for a in plan.actions
    )
    for path, reason, editor in lay.wp_files():
        data = _read(path)
        if data is None:
            continue
        res = editor(data)
        if not res.changed:
            continue
        kind = "edit_file" if restart_pipewire else "pending_restart"
        plan.actions.append(Action(kind, "wireplumber", reason, path=path, entries=res.removed))
    if restart_pipewire:
        plan.actions.append(Action("restart_audio", "system", "audio_restart"))
    elif removes_main_discover:
        plan.actions.append(Action("pending_restart", "legacy", "main_discover_running"))
    return plan


# ---------------------------------------------------------------- Sicherung


def _stamp(ctx: SystemContext) -> str:
    return ctx.clock().strftime("%Y%m%d-%H%M%S")


class Backup:
    """Sicherungsordner mit ``manifest.json``. Dateien zuerst, Manifest zuletzt und atomar (Commit-Punkt)."""

    def __init__(self, root: Path, stamp: str, meta: Mapping[str, Any]) -> None:
        self._root = root
        self._stamp = stamp
        self._dir: Path | None = None  # wird erst beim ersten Eintrag angelegt
        self.manifest: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "tool": f"airplayctl {__version__}",
            **meta,
            "files": [],
            "units": [],
        }

    @property
    def dir(self) -> Path | None:
        return self._dir

    def _ensure(self) -> Path:
        if self._dir is None:
            self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
            path = self._root / self._stamp
            n = 2
            while _exists(path):
                path = self._root / f"{self._stamp}-{n}"
                n += 1
            path.mkdir(mode=0o700)
            (path / "files").mkdir(mode=0o700)
            fsync_dir(self._root)
            self._dir = path
        return self._dir

    def add_file(self, path: Path, *, change: str, category: str, reason: str) -> dict[str, Any] | None:
        """Aktuellen Stand von ``path`` sichern (Datei oder Symlink). None, wenn es ihn nicht gibt."""
        idx = len(self.manifest["files"]) + 1
        name = f"files/{idx:03d}-{path.name}"
        if path.is_symlink():
            target = os.readlink(path)
            payload = target.encode("utf-8", "surrogateescape")
            entry: dict[str, Any] = {"type": "symlink", "link_target": target, "mode": None}
        else:
            try:
                st = path.stat()
                payload = path.read_bytes()
            except FileNotFoundError:
                return None
            entry = {"type": "file", "link_target": None, "mode": stat.S_IMODE(st.st_mode)}
        atomic_write_bytes(self._ensure() / name, payload, mode=0o600)
        entry.update(
            {
                "path": str(path),
                "backup": name,
                "sha256": sha256_bytes(payload),
                "size": len(payload),
                "change": change,
                "category": category,
                "reason": reason,
            }
        )
        self.manifest["files"].append(entry)
        return entry

    def add_unit(self, unit: str, path: Path, before: Mapping[str, str]) -> None:
        self._ensure()
        self.manifest["units"].append(
            {
                "unit": unit,
                "path": str(path),
                "enabled_before": before.get("enabled", "unknown"),
                "active_before": before.get("active", "unknown"),
            }
        )

    def commit(self) -> None:
        """Manifest atomar schreiben (Commit-Punkt). Ohne Einträge: nichts anlegen."""
        if self._dir is None:
            return
        data = json.dumps(self.manifest, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        atomic_write_bytes(self._dir / MANIFEST, data, mode=0o600)


# ---------------------------------------------------------------- Ausführen


def _fail(plan: Plan, action: Action | None, exc: BaseException) -> None:
    msg = str(exc) or type(exc).__name__
    if action is not None:
        action.status = "failed"
        action.error = msg
    plan.errors.append(msg)


def _skip_rest(plan: Plan) -> None:
    for a in plan.actions:
        if a.status == "planned":
            a.status = "skipped"


def _wp_sequence(
    ctx: SystemContext, plan: Plan, work: Callable[[], None], restart_action: Action | None
) -> None:
    """``stop wireplumber`` → work() → ``restart pipewire pipewire-pulse`` → ``start wireplumber``.

    Scheitert work(), werden PipeWire und WirePlumber trotzdem wieder gestartet (nie ohne Ton zurücklassen).
    """
    try:
        _check(_systemctl(ctx, "stop", WP_UNIT), "systemctl --user stop wireplumber")
    except PwairplayError as exc:
        _fail(plan, restart_action, exc)
        return
    try:
        work()
    finally:
        try:
            _check(
                _systemctl(ctx, "restart", *AUDIO_UNITS, timeout=RESTART_TIMEOUT_S),
                "systemctl --user restart pipewire pipewire-pulse",
            )
            if restart_action is not None and restart_action.status == "planned":
                restart_action.status = "done"
        except PwairplayError as exc:
            _fail(plan, restart_action, exc)
        try:
            _check(_systemctl(ctx, "start", WP_UNIT), "systemctl --user start wireplumber")
        except PwairplayError as exc:
            _fail(plan, restart_action, exc)


def _execute_uninstall(ctx: SystemContext, plan: Plan) -> None:
    lay = Layout.from_ctx(ctx)
    backup = Backup(
        lay.backup_root,
        _stamp(ctx),
        {
            "command": "uninstall",
            "created_at": ctx.clock().isoformat(),
            "restart_pipewire": plan.restart_pipewire,
        },
    )
    # 1. Sicherung aller Dateien, die gleich entfernt werden (WirePlumber erst nach dessen Stopp, siehe unten).
    for a in plan.actions:
        if a.kind == "remove_unit" and a.path is not None and a.unit is not None:
            backup.add_unit(a.unit, a.path, a.before or {})
            backup.add_file(a.path, change="remove", category=a.category, reason=a.reason)
            link_reason = a.reason + "_link"
            for link in a.links:
                backup.add_file(link, change="remove", category=a.category, reason=link_reason)
        elif a.kind == "remove_file" and a.path is not None:
            backup.add_file(a.path, change="remove", category=a.category, reason=a.reason)
    backup.commit()
    plan.backup_dir = backup.dir

    # 2. Units: genau diese Namen stoppen und abschalten, dann Dateien/Links weg.
    current: Action | None = None
    try:
        for a in plan.actions:
            if a.kind != "remove_unit" or a.path is None or a.unit is None:
                continue
            current = a
            before = a.before or {}
            res = _systemctl(ctx, "stop", a.unit)
            if before.get("active") in ("active", "activating", "reloading"):
                _check(res, f"systemctl --user stop {a.unit}")
            res = _systemctl(ctx, "disable", a.unit)
            if before.get("enabled") == "enabled":
                _check(res, f"systemctl --user disable {a.unit}")
            for link in lay.unit_links(a.unit):
                remove_entry(link)
            remove_entry(a.path)
            a.status = "done"
        current = None
        for a in plan.actions:
            if a.kind == "daemon_reload":
                current = a
                _check(_systemctl(ctx, "daemon-reload"), "systemctl --user daemon-reload")
                a.status = "done"
        # 3. Übrige Dateien.
        for a in plan.actions:
            if a.kind == "remove_file" and a.path is not None:
                current = a
                remove_entry(a.path)
                a.status = "done"
        current = None
    except (PwairplayError, OSError) as exc:
        _fail(plan, current, exc)
        _skip_rest(plan)
        return

    # 4. WirePlumber-Zustand und Neustart.
    if not plan.restart_pipewire:
        return
    restart = next((a for a in plan.actions if a.kind == "restart_audio"), None)
    edits = [a for a in plan.actions if a.kind == "edit_file"]

    def work() -> None:
        cur: Action | None = None
        try:
            # WirePlumber ist gestoppt: jetzt den endgültigen Stand lesen, sichern, dann ändern.
            pending: list[tuple[Action, bytes]] = []
            for a in edits:
                cur = a
                assert a.path is not None
                data = _read(a.path)
                editor = next(f for p, _r, f in lay.wp_files() if p == a.path)
                res = editor(data) if data is not None else None
                if res is None or not res.changed:
                    a.status = "unchanged"
                    continue
                a.entries = res.removed
                backup.add_file(a.path, change="edit", category=a.category, reason=a.reason)
                pending.append((a, res.data))
            backup.commit()
            plan.backup_dir = backup.dir
            for a, new in pending:
                cur = a
                assert a.path is not None
                mode = stat.S_IMODE(a.path.stat().st_mode)
                atomic_write_bytes(a.path, new, mode=mode)
                a.status = "done"
        except (PwairplayError, OSError) as exc:
            _fail(plan, cur, exc)
            for a in edits:
                if a.status == "planned":
                    a.status = "skipped"

    _wp_sequence(ctx, plan, work, restart)


# ---------------------------------------------------------------- Restore


def load_manifest(source: Path) -> dict[str, Any]:
    try:
        raw = (source / MANIFEST).read_bytes()
    except OSError as exc:
        raise UninstallError(
            _("Keine gültige Sicherung in {dir}: {detail}").format(dir=source, detail=exc.strerror or exc)
        ) from None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise UninstallError(_("manifest.json ist kein gültiges JSON: {detail}").format(detail=exc)) from None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise UninstallError(_("manifest.json hat eine unbekannte Version."))
    return data


def _backup_payload(source: Path, entry: Mapping[str, Any]) -> bytes:
    rel = Path(str(entry.get("backup", "")))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise UninstallError(_("Ungültiger Eintrag im Manifest: {name}").format(name=rel))
    data = (source / rel).read_bytes()
    if sha256_bytes(data) != entry.get("sha256"):
        raise UninstallError(_("Prüfsumme stimmt nicht: {name}").format(name=rel))
    return data


def _current_matches(path: Path, entry: Mapping[str, Any], payload: bytes) -> bool:
    if entry.get("type") == "symlink":
        return path.is_symlink() and os.readlink(path) == entry.get("link_target")
    if path.is_symlink() or not path.is_file():
        return False
    return path.read_bytes() == payload and stat.S_IMODE(path.stat().st_mode) == entry.get("mode")


def plan_restore(ctx: SystemContext, source: Path, *, restart_pipewire: bool) -> Plan:
    """Nur lesen: Manifest und Prüfsummen prüfen, Plan zum Zurückschreiben erstellen."""
    lay = Layout.from_ctx(ctx)
    source = source.expanduser()
    manifest = load_manifest(source)
    plan = Plan("restore", restart_pipewire, source_dir=source, backup_root=lay.backup_root)
    for entry in manifest.get("files", []):
        path = Path(str(entry.get("path", "")))
        if not path.is_absolute() or not lay.is_allowed(path):
            raise UninstallError(_("Pfad aus dem Manifest ist nicht erlaubt: {path}").format(path=path))
        if entry.get("type") not in ("file", "symlink"):
            raise UninstallError(_("Ungültiger Eintrag im Manifest: {name}").format(name=path))
        payload = _backup_payload(source, entry)
        category = str(entry.get("category", ""))
        wp = category == "wireplumber"
        kind = "restore_file" if (restart_pipewire or not wp) else "pending_restart"
        a = Action(kind, category, "restore", path=path, manifest_entry=dict(entry))
        if kind == "restore_file" and _current_matches(path, entry, payload):
            a.status = "unchanged"
        plan.actions.append(a)
    units = manifest.get("units", [])
    touches_units = any(
        a.path is not None and lay.unit_dir in (a.path.parent, a.path.parent.parent) for a in plan.actions
    )
    if units or touches_units:
        plan.actions.append(Action("daemon_reload", "system", "units_changed"))
    for u in units:
        unit = str(u.get("unit", ""))
        if unit not in {name for name, _c in lay.units()}:
            raise UninstallError(_("Unit aus dem Manifest ist nicht erlaubt: {unit}").format(unit=unit))
        before = {"enabled": str(u.get("enabled_before")), "active": str(u.get("active_before"))}
        cat = "legacy" if unit == LEGACY_UNIT else "own"
        if before["enabled"] == "enabled":
            plan.actions.append(Action("enable_unit", cat, "restore", unit=unit, before=before))
        if before["active"] == "active":
            plan.actions.append(Action("start_unit", cat, "restore", unit=unit, before=before))
    if restart_pipewire:
        plan.actions.append(Action("restart_audio", "system", "audio_restart"))
    return plan


def _write_back(source: Path, a: Action) -> None:
    entry = a.manifest_entry or {}
    assert a.path is not None
    payload = _backup_payload(source, entry)
    if entry.get("type") == "symlink":
        atomic_symlink(a.path, str(entry.get("link_target")))
    else:
        atomic_write_bytes(a.path, payload, mode=int(entry.get("mode") or 0o644))


def _execute_restore(ctx: SystemContext, plan: Plan) -> None:
    lay = Layout.from_ctx(ctx)
    assert plan.source_dir is not None
    source = plan.source_dir
    files = [a for a in plan.actions if a.kind == "restore_file"]
    normal = [a for a in files if a.category != "wireplumber"]
    wp = [a for a in files if a.category == "wireplumber"]
    backup = Backup(
        lay.backup_root,
        _stamp(ctx) + "-vor-restore",
        {"command": "restore", "created_at": ctx.clock().isoformat(), "source": str(source)},
    )

    def save_current(actions: list[Action]) -> None:
        for a in actions:
            if a.status == "planned" and a.path is not None and _exists(a.path):
                backup.add_file(a.path, change="overwrite", category=a.category, reason="restore")
        backup.commit()
        plan.backup_dir = backup.dir

    current: Action | None = None
    try:
        save_current(normal)
        for a in normal:
            if a.status != "planned":
                continue
            current = a
            _write_back(source, a)
            a.status = "done"
        for kind, verb in (
            ("daemon_reload", "daemon-reload"),
            ("enable_unit", "enable"),
            ("start_unit", "start"),
        ):
            for a in plan.actions:
                if a.kind != kind:
                    continue
                current = a
                args = (verb,) if a.unit is None else (verb, a.unit)
                _check(_systemctl(ctx, *args), "systemctl --user " + " ".join(args))
                a.status = "done"
        current = None
    except (PwairplayError, OSError) as exc:
        _fail(plan, current, exc)
        _skip_rest(plan)
        return
    if not plan.restart_pipewire:
        return
    restart = next((a for a in plan.actions if a.kind == "restart_audio"), None)

    def work() -> None:
        cur: Action | None = None
        try:
            for a in wp:  # WirePlumber steht: jetzt erst vergleichen und sichern
                assert a.path is not None and a.manifest_entry is not None
                if _current_matches(a.path, a.manifest_entry, _backup_payload(source, a.manifest_entry)):
                    a.status = "unchanged"
            save_current(wp)
            for a in wp:
                if a.status != "planned":
                    continue
                cur = a
                _write_back(source, a)
                a.status = "done"
        except (PwairplayError, OSError) as exc:
            _fail(plan, cur, exc)
            for a in wp:
                if a.status == "planned":
                    a.status = "skipped"

    _wp_sequence(ctx, plan, work, restart)


def execute(ctx: SystemContext, plan: Plan) -> Plan:
    """Plan ausführen (``--yes``). Fehler landen in ``plan.errors``/``action.error``, nicht als Ausnahme."""
    plan.dry_run = False
    try:
        if plan.command == "restore":
            _execute_restore(ctx, plan)
        else:
            _execute_uninstall(ctx, plan)
    except (PwairplayError, OSError) as exc:  # z. B. Sicherung nicht schreibbar: noch nichts geändert
        _fail(plan, None, exc)
        _skip_rest(plan)
    return plan


# ---------------------------------------------------------------- Ausgabe


def hints(plan: Plan) -> list[str]:
    out: list[str] = []
    if plan.backup_dir is not None and plan.command == "uninstall" and not plan.dry_run:
        out.append(
            _("Zurückholen: airplayctl uninstall --restore {dir} --yes{restart}").format(
                dir=plan.backup_dir, restart=" --restart-pipewire" if plan.restart_pipewire else ""
            )
        )
    if any(a.kind == "pending_restart" for a in plan.actions):
        out.append(
            _(
                "Ohne --restart-pipewire bleiben raop-discover im Haupt-PipeWire und die WirePlumber-Einträge bis "
                "zum nächsten Neustart von PipeWire (spätestens nach der nächsten Anmeldung)."
            )
        )
    out.append(_(AFTER_RESTART_HINT))
    return out


def to_json(plan: Plan) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "command": plan.command,
        "dry_run": plan.dry_run,
        "restart_pipewire": plan.restart_pipewire,
        "ok": plan.ok,
        "backup_dir": str(plan.backup_dir or plan.source_dir or "") or None,
        "actions": [a.to_json() for a in plan.actions],
        "errors": list(plan.errors),
        "hints": hints(plan),
    }


_STATUS_TEXT = {
    "planned": N_("würde"),
    "done": N_("erledigt"),
    "unchanged": N_("unverändert"),
    "skipped": N_("übersprungen"),
    "failed": N_("FEHLER"),
}


def _reason(code: str) -> str:
    return _(REASON_TEXTS.get(code, code))


def _action_line(a: Action) -> list[str]:
    st = _(_STATUS_TEXT.get(a.status, a.status))
    path = str(a.path) if a.path else ""
    lines: list[str]
    if a.kind == "remove_unit":
        b = a.before or {}
        lines = [
            _("[{st}] Dienst {unit} stoppen, abschalten und entfernen ({why}; vorher {en}, {act})").format(
                st=st, unit=a.unit, why=_reason(a.reason), en=b.get("enabled", "?"), act=b.get("active", "?")
            ),
            f"      {path}",
        ]
        lines += [f"      {link}" for link in a.links]
    elif a.kind == "remove_file":
        lines = [_("[{st}] entfernen: {path}  ({why})").format(st=st, path=path, why=_reason(a.reason))]
    elif a.kind == "edit_file":
        lines = [
            _("[{st}] ändern: {path}  ({why}, {n} Einträge)").format(
                st=st, path=path, why=_reason(a.reason), n=len(a.entries)
            )
        ]
        lines += [f"      - {e}" for e in a.entries]
    elif a.kind == "keep":
        lines = [_("[bleibt] {path}  ({why})").format(path=path, why=_reason(a.reason))]
    elif a.kind == "pending_restart":
        target = path or _reason(a.reason)
        lines = [_("[bleibt bis Neustart] {what}").format(what=target)]
        if a.path is not None:
            lines[0] += "  " + _("({why}, {n} Einträge)").format(why=_reason(a.reason), n=len(a.entries))
        lines += [f"      - {e}" for e in a.entries]
    elif a.kind == "restore_file":
        lines = [_("[{st}] zurückschreiben: {path}").format(st=st, path=path)]
    elif a.kind in ("enable_unit", "start_unit"):
        verb = "enable" if a.kind == "enable_unit" else "start"
        lines = [f"[{st}] systemctl --user {verb} {a.unit}"]
    elif a.kind == "daemon_reload":
        lines = [f"[{st}] systemctl --user daemon-reload"]
    elif a.kind == "restart_audio":
        lines = [
            _(
                "[{st}] PipeWire neu starten: stop wireplumber → WirePlumber-Dateien → "
                "restart pipewire pipewire-pulse → start wireplumber"
            ).format(st=st)
        ]
    else:  # pragma: no cover - alle Arten oben
        lines = [f"[{st}] {a.kind} {path}"]
    if a.error:
        lines.append("      " + _("Fehler: {err}").format(err=a.error))
    return lines


def format_text(plan: Plan) -> str:
    if plan.command == "restore":
        head = _("airplayctl uninstall --restore {dir}").format(dir=plan.source_dir)
    else:
        head = "airplayctl uninstall"
    head += " – " + (_("Probelauf, es wird nichts geändert") if plan.dry_run else _("ausgeführt"))
    lines = [head, ""]
    if not plan.actions:
        lines.append(_("Nichts zu tun: keine alte Einrichtung und keine eigenen Dateien gefunden."))
    for a in plan.actions:
        lines.extend(_action_line(a))
    lines.append("")
    if plan.dry_run and plan.changes():
        if plan.command == "uninstall":
            lines.append(
                _("Sicherung ginge nach {dir}/<zeitstempel>/ (mit manifest.json).").format(
                    dir=plan.backup_root
                )
            )
        lines.append(_("Ausführen: denselben Befehl mit --yes."))
    elif plan.backup_dir is not None:
        lines.append(_("Sicherung: {dir}").format(dir=plan.backup_dir))
    for e in plan.errors:
        lines.append(_("Fehler: {err}").format(err=e))
    lines.extend(hints(plan))
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "Action",
    "Backup",
    "Layout",
    "Plan",
    "UninstallError",
    "execute",
    "format_text",
    "load_manifest",
    "owns_file",
    "owns_unit",
    "plan_restore",
    "plan_uninstall",
    "to_json",
    "unit_state",
]
