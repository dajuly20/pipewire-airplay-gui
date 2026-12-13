"""``airplayctl ensure``: Einrichtung sicherstellen, idempotent, ohne Neustart (R-10, 0.1.1).

Zwei Aufrufer:

* **Die Unit selbst** (``ExecStartPre=airplayctl ensure --prestart`` in der Paket-Unit
  ``/usr/lib/systemd/user/pipewire-airplay-gui-discover.service``): fehlt ``discover.conf``, wird sie erzeugt –
  mit kurzer Gerätesuche (pw-dump + Avahi, :data:`PRESTART_AVAHI_S`) die volle Config wie bei ``apply``, sonst
  (Avahi/Netz/PipeWire nicht da, gi fehlt, Config fehlerhaft) eine **Start-Config** aus lokalen Dateien
  (``airplay.config.mode = "start"``: nur die Auffangregel mit den Ausblende-Regeln aus config.yaml/settings.yaml
  und state.json). ``--prestart`` ruft **kein** ``systemctl`` auf (die Unit startet ja gerade) und scheitert nicht
  an fehlendem Netz – sonst liefe der Dienst in die Neustart-Schleife (``StartLimitBurst``). Exit ≠ 0 nur, wenn
  die Datei nicht geschrieben werden kann.
* **Tray/Mensch** (``airplayctl ensure [--json] [--refresh]``): Unit vorhanden (Paket oder ~/.config)?

  1. maskiert: hat **uninstall** maskiert (Markierung ``~/.local/state/pipewire-airplay-gui/uninstalled`` und
     ``~/.config/systemd/user/<unit>`` → ``/dev/null``) **und** ist das Paket seitdem frisch installiert worden
     (``/var/lib/pipewire-airplay-gui/installed-at`` aus postinst – nur bei Neuinstallation, nicht bei Upgrade –
     neuer als die Markierung; fehlt sie → gleiche Installation, 0.1.2) →
     ``systemctl --user unmask`` (nur die eigene Unit), eigene Autostart-Sperre entfernen, Markierung löschen,
     ``reenabled``, weiter wie 3. Sonst (gleiche Installation, bewusst deinstalliert) → nichts tun, Fehler
     ``masked_by_uninstall`` mit Hinweis ``airplayctl install --yes``; fremde Maske ohne Markierung → ``masked``,
     nie anfassen;
  2. gar keine Unit (pipx ohne ``install``) → ``install --yes`` (wie bisher der Tray);
  3. sonst: nicht eingeschaltet → ``systemctl --user enable`` (nur die eigene Unit); ``discover.conf`` fehlt →
     ``apply --yes`` (schreibt sie und **startet** den Dienst; scheitert apply an Avahi/PipeWire → Start-Config);
     Dienst steht → ``systemctl --user start`` (nie ``restart``).
  4. Ausgänge, die der eigene Prozess über die Auffang- bzw. Rechner-Regel angelegt hat (``airplay.managed``, aber
     kein ``airplay.<id>``: neue Geräte seit dem letzten apply), stehen in ``unmapped_outputs``. Nur mit
     ``--refresh`` folgt ``apply --yes`` (eigener Dienst startet neu, nicht bei hörbarem Ton → Hinweis), danach
     haben sie eigene Regeln mit ``airplay.<id>`` und lesbarem Namen.
  5. S3-1: ``--refresh`` ruft ``apply(auto=True)``: ist AirPlay belegt (irgendein Stream auf einem eigenen
     Ausgang, auch pausiert, oder Standardausgang = eigener Ausgang) oder sind die neuen Ausgänge nur
     Brücken-Duplikate (AirCast), startet nichts neu; die Config wird geschrieben, der Neustart als ausstehend
     gemerkt (``refresh_deferred``). Ein späteres ``ensure --refresh`` in Ruhe holt ihn nach – auch wenn dann keine
     neuen Ausgänge mehr gemeldet werden, aber ein Neustart (außer für Brücken) aussteht.
  6. Live-Bug 13.12. (Netzwechsel): fehlen eigene Ausgänge, für die die Config eine Regel hat (``node.name =
     "airplay.<id>"``), im Graphen, ruft ``--refresh`` ebenfalls ``apply(auto=True)``; apply prüft dann mit
     frischer Gerätesuche, ob sie wirklich erwartet sind (``restart_reason = "outputs_missing"``). Damit nicht jede
     Runde eine Avahi-Suche kostet, während ein Gerät im Standby ist, merkt sich ``ensure`` (MainPID, fehlende
     Namen) in ``$XDG_RUNTIME_DIR/pipewire-airplay-gui/outputs-missing-checked`` und prüft dieselbe Lage nicht
     erneut.

Nie: pipewire, pipewire-pulse oder wireplumber anfassen (ADR-0005), WirePlumber-Dateien schreiben, sudo.

JSON (``--json``, ``schema_version`` 1): ``ok``, ``changed`` (False = war schon eingerichtet), ``error``
(``null`` oder ``{code, message}``; Codes ``masked``, ``masked_by_uninstall``, ``systemd_unavailable``, ``install_failed``,
``start_failed``, ``config_write_failed``, ``apply_failed``), ``config`` (``{path, created, mode}``; mode ``voll`` |
``uebergang`` | ``start`` | ``null`` = war schon da), ``unit`` (``{source: package|user|none, path,
enabled_before, active_before}``), ``enabled``, ``started``, ``installed``, ``applied``, ``unmapped_outputs``,
``refreshed``, ``reenabled`` (0.1.2: Maske/Sperre aus uninstall nach Neuinstallation aufgehoben), ``warnings``,
``hints``. S3-1: ``refresh_deferred`` (bool: Neustart aufgeschoben), ``deferred_reason`` (``airplay_in_use`` |
``bridge_only`` | ``null``), ``new_devices`` (``[{node_name, name}]``: neue Ausgänge ohne eigene Regel, keine
Brücken-Duplikate – warten auf den Neustart), ``bridge_outputs`` (node.name der Brücken-Duplikate),
``bridge_hidden`` (eben ausgeblendete Ziel-IDs), ``in_use`` (``[{kind: stream|default|unreadable, node_name, name,
app, stream_state}]``), ``routing_restored``/``routing_failed`` (``[{kind, node_name, app, serial, action, reason,
detail, sink_state}]``, nur nach einem Neustart), ``routing_gone`` (``[{stream_id, serial, app, node_name}]``).
Live-Bug 13.12.: ``restart_reason`` (``config_changed`` | ``not_running`` | ``pending`` | ``outputs_missing`` |
``null``) und ``missing_before`` (aus dem apply dieser Runde).
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pwairplay.config import load as load_config
from pwairplay.errors import BusyStreaming, PwairplayError
from pwairplay.i18n import _
from pwairplay.services import program_state
from pwairplay.services.discover import (
    DISCOVER_UNIT,
    OWN_NODE_PREFIX,
    PACKAGE_UNIT_DIRS,
    hidden_offline_patterns,
    plan_rules,
    render_conf,
)
from pwairplay.services.uninstall import APP_ID, UNINSTALL_MARKER, uninstalled_marker
from pwairplay.system.files import atomic_write_bytes
from pwairplay.system.paths import Paths

if TYPE_CHECKING:
    from pwairplay.services.apply import ApplyResult
    from pwairplay.services.discover import UnitInfo
    from pwairplay.state.graph import PwGraph
    from pwairplay.system.context import SystemContext

SCHEMA_VERSION = 1
#: Kurze Gerätesuche in ExecStartPre (systemd wartet; TimeoutStartSec der Unit reicht mit Reserve).
PRESTART_AVAHI_S = 3.0
START_WAIT_S = 15.0
_LEGACY_DIRS = ("etc/pipewire/pipewire.conf.d", "usr/share/pipewire/pipewire.conf.d")


class EnsureError(PwairplayError):
    code = "ensure_failed"


# ---------------------------------------------------------------- rein / nur lesen


def unit_source(info: UnitInfo, home: Path) -> str:
    """``package`` (Unit unter /usr/lib|/etc/systemd/user), ``user`` (~/.config/systemd/user) oder ``none``."""
    if not info.loaded:
        return "none"
    frag = info.fragment_path
    if frag.startswith("/") and any(frag.startswith("/" + d + "/") for d in PACKAGE_UNIT_DIRS):
        return "package"
    if frag:
        return "user" if frag.startswith(str(home)) else "package"
    return "user"


def legacy_discover_offline(home_config: Path, fs_root: Path = Path("/")) -> list[str]:
    """Configs, die raop-discover ins **Haupt**-PipeWire laden (nur Dateien lesen, kein pw-dump). Dann läuft das
    alte Modul (PipeWire liest sie beim Start), und die Start-Config darf keine Auffangregel haben (Duplikate)."""
    from pwairplay.services.uninstall import owns_file

    cands: list[Path] = [home_config / "pipewire" / "pipewire.conf"]
    dirs = [home_config / "pipewire" / "pipewire.conf.d", *(fs_root / d for d in _LEGACY_DIRS)]
    for d in dirs:
        try:
            cands += sorted(p for p in d.iterdir() if p.name.endswith(".conf"))
        except OSError:
            continue
    hits: list[str] = []
    for p in cands:
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if owns_file("legacy_discover_conf", data):
            hits.append(str(p))
    return hits


def start_config(paths: Paths, *, legacy: bool) -> tuple[str, list[str]]:
    """Start-Config ohne Gerätesuche: Auffangregel (nur IPv4) mit den Ausblende-Regeln. Mit Altlast oder
    fehlerhafter config.yaml/settings.yaml: **keine** Regel (der Prozess läuft, legt aber nichts an; das nächste
    ``apply`` holt die Ausgänge nach)."""
    warnings: list[str] = []
    loaded = load_config(paths)
    state = program_state.load(paths)
    if loaded.errors:
        warnings.append(
            _(
                "config.yaml/settings.yaml fehlerhaft: Start-Config ohne Regeln (airplayctl check, dann apply)."
            )
        )
        plan = plan_rules([], transition=True)
    else:
        cfg = loaded.config
        exclude = hidden_offline_patterns(cfg.rules.hide_ids, state.targets, ())
        plan = plan_rules([], hide=cfg.rules.hide, transition=legacy, exclude_ere=exclude)
        if legacy:
            warnings.append(
                _(
                    "raop-discover läuft noch im Haupt-PipeWire (alte Einrichtung): Start-Config ohne Auffangregel, "
                    "keine Duplikate. airplayctl install --yes räumt die alte Einrichtung auf."
                )
            )
    return render_conf(plan, mode="start"), warnings


def unmapped_outputs(graph: PwGraph) -> list[str]:
    """Eigene Ausgänge ohne eigene Regel: ``airplay.managed`` gesetzt (Auffang-/Rechner-Regel), Name nicht
    ``airplay.<id>`` – z. B. ``raop_sink.<rechner>.<ip>.<port>`` eines Geräts, das nach dem letzten apply kam."""
    out: list[str] = []
    for n in sorted(graph.nodes.values(), key=lambda n: n.id):
        managed = n.props.get("airplay.managed")
        if (
            n.media_class == "Audio/Sink"
            and managed in (True, "true", "1")
            and not n.name.startswith(OWN_NODE_PREFIX)
        ):
            out.append(n.name or str(n.id))
    return out


# ---------------------------------------------------------------- Ergebnis


@dataclass
class EnsureResult:
    prestart: bool
    config_path: str
    config_created: bool = False
    config_mode: str | None = None
    unit_source: str = "none"
    unit_path: str = ""
    enabled_before: str = ""
    active_before: str = ""
    enabled: bool = False
    started: bool = False
    installed: bool = False
    applied: ApplyResult | None = None
    unmapped: list[str] = field(default_factory=list)
    refreshed: bool = False
    reenabled: bool = False
    #: S3-1: neue Ausgänge ohne Brücken-Duplikate (node.name, Anzeigename)
    new_devices: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    error: tuple[str, str] | None = None

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def changed(self) -> bool:
        return bool(
            self.config_created
            or self.enabled
            or self.started
            or self.installed
            or self.refreshed
            or self.reenabled
            or (self.applied is not None and (self.applied.started or self.applied.restarted))
        )


def refresh_deferred(res: EnsureResult) -> bool:
    """S3-1: hat ``--refresh`` den Neustart aufgeschoben (AirPlay belegt bzw. nur Brücken-Duplikate)?"""
    return res.applied is not None and res.applied.deferred_reason is not None


def to_json(res: EnsureResult) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "ensure",
        "prestart": res.prestart,
        "ok": res.ok,
        "changed": res.changed,
        "error": None if res.error is None else {"code": res.error[0], "message": res.error[1]},
        "config": {"path": res.config_path, "created": res.config_created, "mode": res.config_mode},
        "unit": {
            "source": res.unit_source,
            "path": res.unit_path or None,
            "enabled_before": res.enabled_before or None,
            "active_before": res.active_before or None,
        },
        "enabled": res.enabled,
        "started": res.started,
        "installed": res.installed,
        "applied": res.applied is not None,
        "unmapped_outputs": list(res.unmapped),
        "refreshed": res.refreshed,
        "reenabled": res.reenabled,
        "refresh_deferred": refresh_deferred(res),
        "deferred_reason": res.applied.deferred_reason if res.applied is not None else None,
        "new_devices": [{"node_name": n, "name": label} for n, label in res.new_devices],
        "bridge_outputs": list(res.applied.bridge_outputs) if res.applied is not None else [],
        "bridge_hidden": list(res.applied.bridge_hidden) if res.applied is not None else [],
        "in_use": [u.to_json() for u in res.applied.in_use] if res.applied is not None else [],
        "routing_restored": [o.to_json() for o in res.applied.routing_restored] if res.applied else [],
        "routing_failed": [o.to_json() for o in res.applied.routing_failed] if res.applied else [],
        "routing_gone": [r.to_json() for r in res.applied.routing_gone] if res.applied else [],
        "restart_reason": res.applied.restart_reason if res.applied is not None else None,
        "missing_before": list(res.applied.missing_before) if res.applied is not None else [],
        "warnings": list(res.warnings),
        "hints": list(res.hints),
    }


def format_text(res: EnsureResult) -> str:
    lines: list[str] = []
    if res.config_created:
        lines.append(
            _("Discover-Config erzeugt ({mode}): {path}").format(mode=res.config_mode, path=res.config_path)
        )
    elif res.ok and not res.installed:
        lines.append(_("Discover-Config vorhanden: {path}").format(path=res.config_path))
    if res.reenabled:
        lines.append(
            _(
                "Paket neu installiert: Abschaltung aus airplayctl uninstall aufgehoben (unmask, Autostart wieder an)."
            )
        )
    if res.installed:
        lines.append(_("Eingerichtet über airplayctl install --yes (keine Unit vorhanden)."))
    if res.enabled:
        lines.append(_("Suchdienst eingeschaltet: {unit}").format(unit=DISCOVER_UNIT))
    if res.started or (res.applied is not None and res.applied.started):
        lines.append(_("Suchdienst gestartet."))
    if res.unmapped:
        lines.append(
            _("Ausgänge ohne eigene Regel (neue Geräte): {list}").format(list=", ".join(res.unmapped))
        )
    if res.refreshed and not refresh_deferred(res):
        lines.append(_("apply ausgeführt: sie haben jetzt eigene Ausgänge airplay.<id>."))
    if res.applied is not None and res.applied.bridge_hidden:
        lines.append(
            _("Brücken-Duplikat (AirCast) ausgeblendet: {list}").format(
                list=", ".join(res.applied.bridge_hidden)
            )
        )
    for o in res.applied.routing_restored if res.applied is not None else ():
        if o.action == "restored":
            lines.append(
                _("Zurückgeholt: {what} → {node}").format(
                    what=o.app or _("Standardausgang"), node=o.sink_name
                )
            )
    if res.ok and not res.changed and not res.prestart:
        lines.append(_("War schon eingerichtet, nichts geändert."))
    for w in res.warnings:
        lines.append(_("Warnung: {text}").format(text=w))
    for h in res.hints:
        lines.append(_("Hinweis: {text}").format(text=h))
    if res.error is not None:
        lines.append(_("Fehler: {text}").format(text=res.error[1]))
    return "\n".join(lines) + ("\n" if lines else "")


# ---------------------------------------------------------------- Config


def _write_conf(paths: Paths, text: str) -> bool:
    """Atomar schreiben, nur wenn sie (noch) fehlt. True = geschrieben."""
    if paths.discover_conf.exists():
        return False
    paths.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_bytes(paths.discover_conf, text.encode("utf-8"), mode=0o644)
    return True


def ensure_config(
    res: EnsureResult,
    paths: Paths,
    make_ctx: Callable[[], SystemContext] | None,
    *,
    fs_root: Path = Path("/"),
) -> None:
    """``discover.conf`` erzeugen, wenn sie fehlt: erst voll (kurze Gerätesuche), sonst Start-Config. Schreibt
    nichts anderes als discover.conf und state.json, startet nichts."""
    if paths.discover_conf.exists():
        return
    text: str | None = None
    mode = "start"
    if make_ctx is not None:
        try:
            from pwairplay.services.apply import _ids, prepare
            from pwairplay.services.discover import update_known

            ctx = make_ctx()
            p = prepare(ctx, avahi_timeout=PRESTART_AVAHI_S)
            # Mit Altlast im Haupt-PipeWire: die Übergangsregeln (ohne Duplikate); apply stellt später um.
            text = p.active_text if p.transition else p.full_text
            mode = "uebergang" if p.transition else "voll"
            res.warnings += p.warnings
            state = update_known(p.state, p.snap.services, _ids(p.report), p.legacy, ctx.clock())
            program_state.save(paths, state)
        except Exception as exc:  # noqa: BLE001 - nie am Netz/Avahi/gi scheitern (Neustart-Schleife)
            res.warnings.append(
                _("Gerätesuche nicht möglich ({detail}), Start-Config ohne Geräteliste.").format(
                    detail=str(exc)[:200] or type(exc).__name__
                )
            )
            text = None
    if text is None:
        legacy = bool(legacy_discover_offline(paths.config_dir.parent, fs_root))
        text, warns = start_config(paths, legacy=legacy)
        res.warnings += warns
        mode = "start"
    try:
        if _write_conf(paths, text):
            res.config_created, res.config_mode = True, mode
    except OSError as exc:
        res.error = (
            "config_write_failed",
            _("{path} nicht schreibbar: {detail}").format(
                path=paths.discover_conf, detail=exc.strerror or exc
            ),
        )


def prestart(
    paths: Paths, make_ctx: Callable[[], SystemContext] | None, *, fs_root: Path = Path("/")
) -> EnsureResult:
    """ExecStartPre: nur ``discover.conf`` sicherstellen (kein systemctl)."""
    res = EnsureResult(prestart=True, config_path=str(paths.discover_conf))
    ensure_config(res, paths, make_ctx, fs_root=fs_root)
    return res


# ---------------------------------------------------------------- ensure (Tray/Mensch)


#: Von postinst nur bei einer frischen Installation geschrieben (``configure`` ohne alte Version), Inhalt: Unix-Zeit.
#: Ein Upgrade ändert sie nicht; ``apt purge`` entfernt den Ordner (postrm).
INSTALLED_AT = "var/lib/pipewire-airplay-gui/installed-at"


def _user_unit_link(paths: Paths) -> Path:
    return paths.config_dir.parent / "systemd" / "user" / DISCOVER_UNIT


def package_installed_at(fs_root: Path = Path("/")) -> float | None:
    """Zeit der letzten frischen Paketinstallation (None = Datei fehlt → als gleiche Installation behandeln)."""
    path = fs_root / INSTALLED_AT
    try:
        text = path.read_text(encoding="ascii", errors="replace").strip()
        mtime = path.stat().st_mtime
    except OSError:
        return None
    try:
        return float(text)
    except ValueError:
        return mtime


def uninstall_mask_state(paths: Paths, fs_root: Path = Path("/")) -> str:
    """``none`` (keine Maske von uns: keine Markierung oder kein Link nach /dev/null), ``same_install``
    (von uninstall maskiert, Paket seitdem nicht frisch installiert) oder ``reinstalled``."""
    marker = uninstalled_marker(paths.state_dir)
    link = _user_unit_link(paths)
    try:
        marked_at = marker.stat().st_mtime
    except OSError:
        return "none"
    if not (link.is_symlink() and os.readlink(link) == os.devnull):
        return "none"
    pkg = package_installed_at(fs_root)
    return "reinstalled" if pkg is not None and pkg > marked_at else "same_install"


def _drop_autostart_block(paths: Paths) -> None:
    """Eigene Autostart-Sperre aus uninstall entfernen (nur mit Kennzeichen; fremde Dateien bleiben)."""
    path = paths.config_dir.parent / "autostart" / f"{APP_ID}.desktop"
    try:
        data = path.read_bytes()
    except OSError:
        return
    if UNINSTALL_MARKER.encode() in data and not path.is_symlink():
        with contextlib.suppress(OSError):
            path.unlink()


def ensure(
    ctx: SystemContext,
    *,
    refresh: bool = False,
    fs_root: Path = Path("/"),
    on_step: Callable[[str], None] | None = None,
    wait_s: float = START_WAIT_S,
) -> EnsureResult:
    from pwairplay.services.apply import _systemctl, apply, unit_info, verify

    def step(text: str) -> None:
        if on_step is not None:
            on_step(text)

    paths = ctx.paths
    res = EnsureResult(prestart=False, config_path=str(paths.discover_conf))
    info = unit_info(ctx)
    home = Path(ctx.env.get("HOME") or paths.config_dir.parent.parent)
    res.unit_source = unit_source(info, home)
    res.unit_path = info.fragment_path
    res.enabled_before = info.unit_file_state
    res.active_before = info.active_state
    if info.error is not None:
        res.error = (
            "systemd_unavailable",
            _("systemd-Benutzerinstanz nicht erreichbar: {detail}").format(detail=info.error),
        )
        return res
    if info.masked and uninstall_mask_state(paths, fs_root) == "reinstalled":
        step(_("systemctl --user unmask {unit} (Paket neu installiert)").format(unit=DISCOVER_UNIT))
        try:
            r = _systemctl(ctx, "unmask", DISCOVER_UNIT)
        except PwairplayError as exc:
            res.error = ("start_failed", str(exc))
            return res
        if not r.ok:
            res.error = ("start_failed", _("unmask fehlgeschlagen: {why}").format(why=r.stderr.strip()[:200]))
            return res
        _drop_autostart_block(paths)
        with contextlib.suppress(OSError):
            uninstalled_marker(paths.state_dir).unlink()
        res.reenabled = True
        info = unit_info(ctx)
        res.enabled_before = info.unit_file_state
        res.active_before = info.active_state
    if info.masked and uninstall_mask_state(paths, fs_root) == "same_install":
        res.error = (
            "masked_by_uninstall",
            _(
                "Der Suchdienst wurde mit airplayctl uninstall für diesen Benutzer abgeschaltet. "
                "airplayctl install --yes schaltet wieder ein."
            ),
        )
        return res
    if info.masked:
        res.error = (
            "masked",
            _(
                "Der Suchdienst ist für diesen Benutzer abgeschaltet (maskiert, z. B. durch airplayctl uninstall). "
                "Wieder einschalten: airplayctl install --yes"
            ),
        )
        return res
    if not info.loaded:
        # Keine Unit (pipx ohne install): wie bisher der Tray → install --yes.
        from pwairplay.services.install import install

        step(_("Keine Unit vorhanden: airplayctl install --yes"))
        inst = install(ctx, yes=True, on_step=on_step)
        res.installed = True
        res.applied = inst.apply
        res.hints += inst.hints
        if not inst.ok:
            msg = "; ".join(inst.errors) or (inst.apply.error if inst.apply and inst.apply.error else "")
            res.error = ("install_failed", msg or _("install fehlgeschlagen"))
        res.config_created = paths.discover_conf.exists()
        return res

    try:
        if not info.enabled:
            step(_("systemctl --user enable {unit}").format(unit=DISCOVER_UNIT))
            r = _systemctl(ctx, "enable", DISCOVER_UNIT)
            if not r.ok:
                res.warnings.append(
                    _("Einschalten fehlgeschlagen: {detail}").format(detail=r.stderr.strip()[:200])
                )
            else:
                res.enabled = True
        starting = info.active_state in ("activating", "reloading")
        if not paths.discover_conf.exists() and not info.active and not starting:
            step(_("Regeln erzeugen und Suchdienst starten (apply)"))
            try:
                applied = apply(ctx, yes=True, wait_s=wait_s, on_step=on_step)
                res.applied = applied
                res.config_created = paths.discover_conf.exists()
                res.config_mode = "voll" if res.config_created else None
                if not applied.ok:
                    res.error = ("apply_failed", applied.error or _("apply fehlgeschlagen"))
                return _finish(ctx, res, refresh=False)
            except PwairplayError as exc:
                res.warnings.append(
                    _("apply nicht möglich ({detail}), Start-Config ohne Geräteliste.").format(detail=exc)
                )
                ensure_config(res, paths, None, fs_root=fs_root)
                if res.error is not None:
                    return res
        elif not paths.discover_conf.exists():
            ensure_config(res, paths, lambda: ctx, fs_root=fs_root)
            if res.error is not None:
                return res
        if not info.active and not starting:
            step(_("systemctl --user start {unit}").format(unit=DISCOVER_UNIT))
            r = _systemctl(ctx, "start", DISCOVER_UNIT)
            ok, why, _pid = (False, r.stderr.strip()[:300], None) if not r.ok else verify(ctx, wait_s)
            if not ok:
                res.error = ("start_failed", _("Suchdienst startet nicht: {why}").format(why=why))
                return res
            res.started = True
            return _finish(ctx, res, refresh=refresh)
    except PwairplayError as exc:
        res.error = ("start_failed", str(exc))
        return res
    return _finish(ctx, res, refresh=refresh)


def _finish(ctx: SystemContext, res: EnsureResult, *, refresh: bool) -> EnsureResult:
    from pwairplay.services.apply import BRIDGE_PENDING, apply, read_graph, unit_info
    from pwairplay.services.hide_now import apply_pending, pending_reason

    graph = read_graph(ctx)
    if graph is None:
        return res
    res.unmapped = unmapped_outputs(graph)
    waiting = False  # S3-1: steht ein echter (nicht nur Brücken-)Neustart aus?
    if refresh and res.ok and not res.unmapped:
        info = unit_info(ctx)
        waiting = (
            info.active
            and apply_pending(ctx, info.main_pid)
            and not (pending_reason(ctx) or "").startswith(BRIDGE_PENDING)
        )
    missing_check = False  # Live-Bug 13.12.: eigene Ausgänge fehlen bei unveränderter Config
    if refresh and res.ok and not res.unmapped and not waiting:
        info = unit_info(ctx)
        if info.active and info.main_pid:
            missing = configured_missing(ctx, graph)
            missing_check = bool(missing) and _checked(ctx) != (info.main_pid, missing)
    if (res.unmapped or waiting or missing_check) and refresh and res.ok:
        try:
            applied = apply(ctx, yes=True, auto=True)
        except BusyStreaming:
            res.hints.append(
                _(
                    "Über einen AirPlay-Ausgang läuft gerade Ton: Neu einlesen (apply) später, dann bekommen die neuen "
                    "Geräte eigene Ausgänge."
                )
            )
            return res
        except PwairplayError as exc:
            res.warnings.append(_("apply nicht möglich: {detail}").format(detail=exc))
            return res
        res.applied = applied
        g2 = read_graph(ctx)
        if missing_check:
            after = unit_info(ctx)
            if after.active and after.main_pid:
                _remember_checked(ctx, after.main_pid, configured_missing(ctx, g2) if g2 is not None else [])
        if applied.ok:
            res.refreshed = applied.deferred_reason is None
            res.unmapped = unmapped_outputs(g2) if g2 is not None else res.unmapped
            if applied.deferred_reason == "airplay_in_use":
                res.hints.append(
                    _(
                        "Neue Geräte werden übernommen, sobald nichts über AirPlay läuft (Jetzt übernehmen: "
                        "Neu einlesen bzw. airplayctl apply --yes)."
                    )
                )
        else:
            res.error = ("apply_failed", applied.error or _("apply fehlgeschlagen"))
        g = g2 or graph
        bridge = set(applied.bridge_outputs)
        res.new_devices = [
            (n, str(node.props.get("node.description") or n) if (node := _node(g, n)) else n)
            for n in res.unmapped
            if n not in bridge
        ]
    elif res.unmapped and not refresh:
        res.hints.append(
            _(
                "Neue Geräte haben noch keinen eigenen Ausgang airplay.<id>: airplayctl apply --yes (bzw. Neu einlesen)."
            )
        )
    return res


CHECKED_NAME = "outputs-missing-checked"


def configured_missing(ctx: SystemContext, graph: PwGraph) -> list[str]:
    """Eigene Ausgänge mit Regel in der benutzten Config (Übergangs-Config, falls vorhanden, sonst
    ``discover.conf``), die im Graphen fehlen. Billig (nur Dateien und Graph, keine Gerätesuche)."""
    from pwairplay.services.apply import files_for
    from pwairplay.services.linkstate import parse_rule_ips

    files = files_for(ctx)
    path = (
        files.transition_conf
        if files.transition_conf is not None and files.transition_conf.is_file()
        else files.discover_conf
    )
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    present = {n.name for n in graph.nodes.values()}
    return sorted(set(parse_rule_ips(text)) - present)


def _checked_path(ctx: SystemContext) -> Path | None:
    return ctx.paths.runtime_dir / CHECKED_NAME if ctx.paths.runtime_dir else None


def _checked(ctx: SystemContext) -> tuple[int, list[str]] | None:
    path = _checked_path(ctx)
    if path is None:
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return int(lines[0].removeprefix("pid=")), lines[1].split() if len(lines) > 1 else []
    except (OSError, ValueError, IndexError):
        return None


def _remember_checked(ctx: SystemContext, main_pid: int, missing: list[str]) -> None:
    path = _checked_path(ctx)
    if path is not None:
        with contextlib.suppress(OSError):
            atomic_write_bytes(path, f"pid={main_pid}\n{' '.join(sorted(missing))}\n".encode(), mode=0o600)


def _node(graph: PwGraph, name: str) -> Any:
    return next((n for n in graph.nodes.values() if n.name == name), None)
