"""``airplayctl uninstall``: alte Einrichtung (setup-airplay.sh) und eigene Dateien entfernen, mit Sicherung.

Ablauf (S1-9, ADR-0002 Abschnitt 5, ADR-0005):

1. :func:`plan_uninstall` liest nur: welche Dateien da sind, ob sie wirklich von uns bzw. setup-airplay.sh stammen
   (Inhalt prüfen; fremde Dateien gleichen Namens bleiben), Zustand der Units (``systemctl --user is-enabled`` /
   ``is-active``; ``unknown`` → Fehler im Plan, es wird nichts ausgeführt), ``[Install]`` der Units (``Also=``),
   ob gerade Ton über die Ausgänge eines Dienstes läuft (pw-dump), ob raop-discover noch im Haupt-PipeWire läuft
   und tote Einträge in den WirePlumber-Zustandsdateien (nur zur Anzeige). Ohne ``--yes`` ist das der Probelauf.
2. :func:`execute` prüft die Wiedergabe erneut (``BusyStreaming`` ohne ``force``), sichert **zuerst** jede
   betroffene Datei nach ``$XDG_STATE_HOME/pipewire-airplay-gui/backup/<zeitstempel>/`` (``manifest.json``
   zuletzt und atomar = Commit-Punkt, Pfad sofort über ``on_backup``), dann: Units stoppen und abschalten (nur
   genau diese Namen; steht in ``[Install]`` ein ``Also=`` auf eine geschützte Unit, kein ``disable``, nur die
   eigenen ``*.wants``-Links entfernen), Unit-Dateien und Links entfernen, ``daemon-reload``, übrige Dateien.
3. :func:`plan_restore` / :func:`execute` mit einem Restore-Plan schreiben die Sicherung bitgenau zurück (Inhalt,
   Rechte, Symlinks), sichern vorher die aktuelle abweichende Version (neuer Sicherungsordner), ``daemon-reload``,
   ``enable``/``start`` für Units, die vorher enabled/active waren. Wiederhergestellt werden nur Pfade, die
   ``uninstall`` selbst entfernen würde; jedes Manifest-Feld wird geprüft. WirePlumber-Einträge alter Sicherungen
   werden übersprungen (``keep``, Grund ``wp_runtime_owned``).

Zusätzlich (Julian 05.12., ADR-0006) entfernt ``uninstall`` **alle** AirPlay-Ausgänge sofort, ohne Neustart:

- laufendes Tray-Programm beenden (GAction ``quit`` über ``org.gtk.Actions``, dann
  ``systemctl --user stop pipewire-airplay-gui-tray.service``; nie per Name/PID),
- ist der Standardausgang ein AirPlay-Ausgang, vorher auf den lokalen Ausgang setzen (``wpctl set-default``),
- RAOP-Module im Haupt-PipeWire (``pw-cli destroy <id>``) und in pipewire-pulse (``pactl unload-module <index>``)
  entladen – nur Modul-IDs mit genau diesen Namen, unmittelbar vorher erneut geprüft, nur mit
  :class:`~pwairplay.system.command.RaopUnloadGrant`,
- Nutzer-Configs in ``~/.config/pipewire/pipewire.conf.d`` und ``pipewire-pulse.conf.d``, die RAOP-Module laden,
  sichern und entfernen. Systemweite Dateien (``/etc``, ``/usr/share``), die Haupt-Config des Nutzers und der
  paprefs-Schalter werden nur gemeldet.

``--restore`` stellt nur Dateien wieder her; Module kommen mit dem nächsten Start bzw. ``airplayctl install``.

**Systempaket installiert** (R-10: Unit unter ``/usr/lib/systemd/user/`` bzw. ``/etc/xdg/autostart/…desktop``):
``uninstall`` kann (ohne sudo) nur diesen Benutzer abmelden: die eigene Unit benutzerbezogen stoppen und
**maskieren** (``systemctl --user mask pipewire-airplay-gui-discover.service`` – sonst startete sie über das
globale Einschalten bei der nächsten Anmeldung wieder) und den Tray-Autostart mit einer eigenen Datei gleichen
Namens in ``~/.config/autostart/`` abschalten (``Hidden=true``, Kennzeichen ``X-PipewireAirplayGui-Uninstalled``).
Hinweis: ganz entfernen mit ``sudo apt remove pipewire-airplay-gui``. ``airplayctl install --yes`` hebt beides auf.

Nie (ADR-0005): pipewire, pipewire-pulse oder wireplumber stoppen, neu starten oder abschalten (``guard_argv``
sperrt es zusätzlich), WirePlumber-Dateien schreiben, Prozesse beenden, sudo, als root laufen, Dateien außerhalb
der Liste unten, Symlink-Ziele (nur der Link wird entfernt).

JSON (``airplayctl uninstall --json``, ``schema_version`` 2, Felder stabil; 2 = ohne ``restart_pipewire``):

- ``command``: ``"uninstall"`` | ``"restore"``; ``dry_run``: bool; ``force``: bool; ``ok``: bool
- ``busy_streaming``: bool – über die Ausgänge eines zu stoppenden Dienstes läuft Ton (bzw. nicht prüfbar)
- ``legacy_pending``: null | ``{"until": "reboot" | "login", "linger": "yes" | "no" | null}``
- ``backup_dir``: angelegter Sicherungsordner (bzw. bei restore die Quelle) oder null
- ``actions``: Liste von ``{kind, category, reason, path, unit, entries, before, streaming, disable, status,
  error}``

  - ``kind``: ``remove_file`` | ``remove_unit`` | ``keep`` | ``stale_state`` | ``legacy_pending`` |
    ``restore_file`` | ``enable_unit`` | ``start_unit`` | ``daemon_reload`` | ``stop_tray`` | ``set_default`` |
    ``unload_module`` (``entries``: Name, ID/Index, Herkunft) | ``remove_output`` (RAOP-Node des Haupt-PipeWire) |
    ``mask_unit`` (Paket-Unit für diesen Benutzer stoppen + maskieren) | ``block_autostart`` (Tray-Autostart
    des Pakets für diesen Benutzer abschalten)
  - ``category``: ``legacy`` (setup-airplay.sh/Handarbeit) | ``own`` (pipewire-airplay-gui) | ``wireplumber`` |
    ``system`` | ``live`` (laufende Module, Nutzer-Configs, die sie laden)
  - ``reason``: stabiler Code, siehe :data:`REASON_TEXTS`
  - ``entries``: tote WirePlumber-Einträge (``stale_state``) bzw. geschützte ``Also=``-Units (``remove_unit``,
    ``keep``/``also_protected``) bzw. Befunde der Inhaltsprüfung (``keep``/``unit_unsafe``, z. B.
    ``not_owned``, ``PartOf=pipewire.service``, ``ExecStop=…systemctl``), sonst ``[]``
  - ``before``: ``{enabled, active}`` bei Units, sonst null
  - ``streaming``: Ausgänge (node.name) mit laufendem Ton bei ``remove_unit``, ``null`` = nicht prüfbar, sonst ``[]``
  - ``disable``: bei ``remove_unit`` true (``systemctl disable``) oder false (nur Links, wegen ``Also=``), sonst null
  - ``status``: ``planned`` (Probelauf) | ``done`` | ``unchanged`` | ``skipped`` | ``failed`` | ``interrupted`` |
    ``not_possible`` (PipeWire verweigert das Entfernen; kein Fehler, steht in ``hints``);
    ``error``: Text oder null
- ``errors``: Liste von Texten; ``hints``: Liste von Texten
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from pwairplay import __version__
from pwairplay.errors import BusyStreaming, PwairplayError
from pwairplay.i18n import N_, _
from pwairplay.services.wpstate import EditResult, edit_default_nodes, edit_restore_stream
from pwairplay.state.graph import PwGraph, PwNode, parse_graph
from pwairplay.system import pipewire as _pw
from pwairplay.system.command import CommandResult, RaopUnloadGrant, is_protected_unit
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
from pwairplay.system.proc import ProcReader, unit_from_cgroup

#: Version der JSON-Ausgabe von ``airplayctl uninstall --json``.
SCHEMA_VERSION = 2
#: Version von ``manifest.json`` in Sicherungen (unverändert, alte Sicherungen bleiben lesbar).
MANIFEST_VERSION = 1
MANIFEST = "manifest.json"
APP_ID = "io.github.dajuly20.PipewireAirplayGui"
LEGACY_UNIT = "raop-music-assistant.service"
#: ADR-0002 nennt den Namen ``pipewire-airplay-gui-discover.service``, Konzept 8 ``airplay-discover.service``.
OWN_UNITS = ("pipewire-airplay-gui-discover.service", "airplay-discover.service")
DISABLED_SUFFIX = ".disabled-by-pipewire-airplay-gui"
DISCOVER_UNIT = "pipewire-airplay-gui-discover.service"
#: Kennzeichen der Autostart-Sperre bei installiertem Paket (``install`` ersetzt sie wieder).
UNINSTALL_MARKER = "X-PipewireAirplayGui-Uninstalled=true"
AUTOSTART_BLOCK = (
    "[Desktop Entry]\n"
    "# Von airplayctl uninstall angelegt: schaltet den Tray-Autostart aus /etc/xdg/autostart/ für diesen Benutzer\n"
    "# ab. Wieder einschalten: airplayctl install --yes (oder diese Datei löschen).\n"
    "Type=Application\n"
    "Name=PipeWire AirPlay\n"
    "Exec=pipewire-airplay-gui\n"
    "Hidden=true\n"
    "X-GNOME-Autostart-enabled=false\n"
    f"{UNINSTALL_MARKER}\n"
)
#: 0.1.2: Markierung, dass **uninstall** die Paket-Unit maskiert bzw. den Tray-Autostart gesperrt hat (unter
#: ``~/.local/state/pipewire-airplay-gui/``). ``ensure`` hebt beides nach einer späteren Neuinstallation des Pakets
#: wieder auf (``/var/lib/pipewire-airplay-gui/installed-at`` aus postinst neuer als die Markierung); eine fremde Maske ohne Markierung bleibt unangetastet.
UNINSTALLED_FILE = "uninstalled"
SYSTEMCTL_TIMEOUT_S = 20.0
LOGINCTL_TIMEOUT_S = 5.0
PW_DUMP_TIMEOUT_S = 10.0
MODE_MASK = 0o777
_ACTIVE_STATES = ("active", "activating", "reloading", "deactivating")

REASON_TEXTS: Mapping[str, str] = {
    "legacy_discover_conf": N_("raop-discover im Haupt-PipeWire, aus setup-airplay.sh"),
    "legacy_discover_disabled": N_("abgeschaltete raop-discover-Datei"),
    "legacy_ma_conf": N_("Config des Zusatzdienstes Music Assistant"),
    "legacy_unit": N_("alter Zusatzdienst"),
    "legacy_unit_link": N_("Einschalt-Link des alten Zusatzdienstes"),
    "own_unit": N_("eigener Suchdienst"),
    "own_unit_link": N_("Einschalt-Link des eigenen Suchdienstes"),
    "own_autostart": N_("Autostart des Tray-Programms"),
    "package_unit": N_("Suchdienst aus dem Systempaket, nur für diesen Benutzer"),
    "package_autostart": N_("Tray-Autostart aus dem Systempaket, nur für diesen Benutzer"),
    "own_discover_conf": N_("erzeugte Discover-Config"),
    "own_discover_prev": N_("vorige Discover-Config"),
    "own_rules": N_("Eingabe der Regel-Erzeugung"),
    "wp_default_nodes": N_("WirePlumber: gemerkte Standardausgänge"),
    "wp_restore_stream": N_("WirePlumber: gemerkte Lautstärken und Ziele"),
    "wp_runtime_owned": N_("WirePlumber-Zustand gehört WirePlumber, wird nicht zurückgeschrieben"),
    "also_protected": N_("[Install] nennt eine Audio-Unit unter Also=, nur Links werden zurückgeschrieben"),
    "unit_unsafe": N_(
        "Unit aus der Sicherung ist nicht von uns oder greift auf eine Audio-Unit durch; "
        "wird weder zurückgeschrieben noch eingeschaltet oder gestartet"
    ),
    "foreign_content": N_("fremder Inhalt, bleibt"),
    "main_discover_running": N_("raop-discover läuft im Haupt-PipeWire weiter"),
    "units_changed": N_("systemd neu einlesen"),
    "restore": N_("aus der Sicherung"),
    "own_tray": N_("laufendes Tray-Programm"),
    "default_to_local": N_("Standardausgang ist ein AirPlay-Ausgang, wird vorher auf den lokalen gesetzt"),
    "live_pw_module": N_("AirPlay-Modul im Haupt-PipeWire, entladen ohne Neustart"),
    "live_pulse_module": N_("AirPlay-Modul in pipewire-pulse, entladen ohne Neustart"),
    "live_raop_node": N_("AirPlay-Ausgang eines Moduls im Haupt-PipeWire, wird entfernt (kein Neustart)"),
    "user_raop_conf": N_("Nutzer-Config lädt ein AirPlay-Modul"),
    "user_main_conf": N_(
        "Haupt-Config des Nutzers lädt ein AirPlay-Modul; wird nicht automatisch geändert, bitte die Zeile entfernen"
    ),
    "system_raop_conf": N_("systemweit eingerichtet – kommt beim nächsten Start wieder; entfernen mit sudo"),
    "paprefs_raop": N_("paprefs/gsettings-Schalter „AirPlay-Geräte im Netz“ ist an"),
}

#: Modulnamen, die uninstall entladen darf (exakt).
RAOP_PW_MODULES = ("libpipewire-module-raop-discover", "libpipewire-module-raop-sink")
RAOP_PULSE_MODULES = ("module-raop-discover", "module-raop-sink")
TRAY_UNIT = "pipewire-airplay-gui-tray.service"
TRAY_OBJECT_PATH = "/" + APP_ID.replace(".", "/")
PACTL_MODULES_ARGV = ("pactl", "list", "modules", "short")
PAPREFS_ARGV = (
    "gsettings",
    "get",
    "org.freedesktop.pulseaudio.module-group:/org/freedesktop/pulseaudio/module-groups/raop-discover/",
    "enabled",
)
UNLOAD_TIMEOUT_S = 10.0
_RAOP_ANY_RE = re.compile(r"\b(?:libpipewire-)?module-raop-(?:discover|sink)\b")
_PULSE_LINE_RE = re.compile(r"^(\d+)\t(\S+)")


class UninstallError(PwairplayError):
    code = "uninstall_failed"


def refuse_root(euid: int) -> None:
    """Als root abbrechen: uninstall arbeitet nur im eigenen HOME und mit ``systemctl --user``."""
    if euid == 0:
        raise UninstallError(
            _("airplayctl uninstall läuft nicht als root. Bitte als normaler Benutzer ohne sudo starten.")
        )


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
        """WirePlumber-Zustand: wird nur gelesen und gemeldet, nie geschrieben (ADR-0005 Abschnitt 4)."""
        return [
            (self.wireplumber_dir / "default-nodes", "wp_default_nodes", edit_default_nodes),
            (self.wireplumber_dir / "restore-stream", "wp_restore_stream", edit_restore_stream),
        ]

    def is_wireplumber(self, path: Path) -> bool:
        return path.parent == self.wireplumber_dir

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
        """Darf restore diesen Pfad schreiben? Nur Pfade, die uninstall selbst entfernen würde (nie WirePlumber)."""
        known = {p for p, _c, _r in self.files()}
        units = {u for u, _c in self.units()}
        known |= {self.unit_dir / u for u in units}
        if path in known:
            return True
        if path.parent in (
            self.pipewire_dir / "pipewire.conf.d",
            self.pipewire_dir / "pipewire-pulse.conf.d",
        ):
            return path.name.endswith(".conf") and "/" not in path.name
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


def install_also(data: bytes) -> tuple[str, ...]:
    """Alle Units aus ``Also=`` im Abschnitt ``[Install]`` (Fortsetzungszeilen mit ``\\`` berücksichtigt)."""
    text = data.decode("utf-8", "replace").replace("\\\n", " ")
    section: str | None = None
    out: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section != "Install":
            continue
        key, sep, value = line.partition("=")
        if sep and key.strip() == "Also":
            out.extend(value.split())
    return tuple(out)


def protected_also(lay: Layout, unit: str, data: bytes) -> tuple[str, ...]:
    """Geschützte Units aus ``Also=`` der Unit und ihrer Drop-ins (``<unit>.d/*.conf``)."""
    also = list(install_also(data))
    dropin = lay.unit_dir / f"{unit}.d"
    if dropin.is_dir():
        for conf in sorted(dropin.glob("*.conf")):
            extra = _read(conf)
            if extra is not None:
                also.extend(install_also(extra))
    return tuple(u for u in also if is_protected_unit(u))


#: Abhängigkeiten, über die unsere Unit eine Audio-Unit anhalten, neu laden oder anwerfen könnte (ADR-0005).
_COUPLING_KEYS = frozenset(
    {
        "Conflicts",
        "PartOf",
        "Requisite",
        "PropagatesStopTo",
        "StopPropagatedFrom",
        "PropagatesReloadTo",
        "ReloadPropagatedFrom",
        "OnFailure",
        "OnSuccess",
        "Upholds",
    }
)
#: Programme, die in Exec*-Zeilen einer zurückgeschriebenen Unit nichts zu suchen haben.
_EXEC_FORBIDDEN_RE = re.compile(
    r"\b(systemctl|kill|pkill|killall5?|pw-cli|pactl|busctl|gdbus|dbus-send|qdbus6?)\b"
)


def unit_restore_problems(unit: str, data: bytes | None) -> tuple[str, ...]:
    """Befunde gegen das Zurückschreiben/Einschalten einer Unit aus der Sicherung (leer = unbedenklich).

    ``not_owned`` (Inhalt stammt nicht von setup-airplay.sh/pipewire-airplay-gui), ``<Schlüssel>=<Unit>`` für
    ``Conflicts=``/``PartOf=``/``Requisite=``/``PropagatesStopTo=`` … auf eine geschützte Unit und
    ``<Exec*>=…<programm>`` für systemctl, kill, pw-cli, pactl, D-Bus-Programme in ``Exec*=``.
    """
    if data is None:
        return ("not_owned",)
    out: list[str] = []
    if not owns_unit(unit, data):
        out.append("not_owned")
    text = data.decode("utf-8", "replace").replace("\\\n", " ")
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep:
            continue
        if key in _COUPLING_KEYS:
            out += [f"{key}={u}" for u in value.split() if is_protected_unit(u)]
        elif key.startswith("Exec"):
            out += [f"{key}=…{m.group(1)}" for m in _EXEC_FORBIDDEN_RE.finditer(value)]
    return tuple(out)


def streaming_outputs(graph: PwGraph, proc: ProcReader, unit: str) -> tuple[str, ...]:
    """Ausgänge (Audio/Sink) des Prozesses von ``unit``, auf denen gerade Ton läuft (Node oder Stream running).

    Zuordnung über die PID des Clients und dessen cgroup (``/proc/<pid>/cgroup``), nicht über Namen.
    """
    out: list[str] = []
    for node in graph.nodes.values():
        if node.media_class != "Audio/Sink":
            continue
        pid = graph.client_pid(node.client_id)
        if pid is None or unit_from_cgroup(proc.cgroup(pid)) != unit:
            continue
        feeding = (graph.nodes.get(src) for src, dst in graph.links if dst == node.id)
        if node.state == "running" or any(n is not None and n.state == "running" for n in feeding):
            out.append(node.name or str(node.id))
    return tuple(out)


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
    #: remove_unit: Ausgänge mit laufendem Ton; None = nicht prüfbar (pw-dump fehlt)
    streaming: tuple[str, ...] | None = ()
    #: remove_unit: ``systemctl disable`` (True) oder nur Links entfernen (False, ``Also=`` geschützt)
    disable: bool | None = None
    #: nur restore: Eintrag aus dem Manifest
    manifest_entry: dict[str, Any] | None = None
    links: tuple[Path, ...] = ()
    #: unload_module/set_default: ID (pw-dump) bzw. Index (pactl); nicht im JSON (steht in ``entries``)
    object_id: int | None = None
    #: unload_module: erwarteter Modulname
    module_name: str | None = None

    @property
    def busy(self) -> bool:
        """Läuft Ton über diesen Dienst (bzw. ist es bei laufendem Dienst nicht prüfbar)?"""
        if self.kind not in ("remove_unit", "unload_module", "remove_output", "mask_unit"):
            return False
        if self.kind in ("unload_module", "remove_output") and self.status == "not_possible":
            return False  # bleibt geladen, der Ton läuft weiter
        if self.streaming is None:
            return (self.before or {}).get("active") in _ACTIVE_STATES
        return bool(self.streaming)

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "category": self.category,
            "reason": self.reason,
            "path": str(self.path) if self.path else None,
            "unit": self.unit,
            "entries": list(self.entries),
            "before": self.before,
            "streaming": None if self.streaming is None else list(self.streaming),
            "disable": self.disable,
            "status": self.status,
            "error": self.error,
        }


@dataclass
class Plan:
    command: str  # "uninstall" | "restore"
    actions: list[Action] = field(default_factory=list)
    source_dir: Path | None = None  # restore: Sicherungsordner
    backup_dir: Path | None = None  # angelegte Sicherung
    errors: list[str] = field(default_factory=list)
    dry_run: bool = True
    backup_root: Path | None = None
    force: bool = False
    #: Linger der Benutzerinstanz (``loginctl``): "yes" | "no" | None (unbekannt)
    linger: str | None = None
    #: Aktion, die gerade läuft (für den Teilbericht bei Strg+C)
    current: Action | None = None
    #: R-10: Systempaket installiert (Paket-Unit bzw. /etc/xdg/autostart) → Hinweis „sudo apt remove …“
    package: bool = False

    @property
    def ok(self) -> bool:
        # „not_possible“ (PipeWire verweigert das Entladen) ist kein Fehler: Dateien sind weg, Modul geht beim
        # nächsten Start; steht deutlich im Bericht.
        return not self.errors and not any(a.status in ("failed", "interrupted") for a in self.actions)

    @property
    def busy_streaming(self) -> bool:
        return any(a.busy for a in self.actions)

    @property
    def legacy_pending(self) -> bool:
        return any(a.kind == "legacy_pending" for a in self.actions)

    def changes(self) -> list[Action]:
        return [a for a in self.actions if a.kind not in ("keep", "stale_state", "legacy_pending")]

    def interrupt(self) -> None:
        """Nach Strg+C: laufende Aktion als ``interrupted``, alle geplanten als ``skipped`` markieren."""
        if self.current is not None and self.current.status == "planned":
            self.current.status = "interrupted"
        _skip_rest(self)
        self.errors.append(_("abgebrochen (Strg+C)"))


# ---------------------------------------------------------------- Lesen: systemctl, loginctl, pw-dump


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


def linger_state(ctx: SystemContext) -> str | None:
    """``yes``/``no`` aus ``loginctl show-user <user> -p Linger`` (nur lesend), sonst None."""
    user = ctx.env.get("USER") or ctx.env.get("LOGNAME") or str(os.getuid())
    try:
        res = _run(ctx, ["loginctl", "show-user", user, "-p", "Linger"], LOGINCTL_TIMEOUT_S)
    except PwairplayError:
        return None
    if not res.ok:
        return None
    for line in res.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "Linger" and value.strip() in ("yes", "no"):
            return value.strip()
    return None


def read_graph(ctx: SystemContext) -> PwGraph | None:
    """pw-dump einmal lesen; None, wenn PipeWire nicht erreichbar ist."""
    try:
        objects: list[dict[str, Any]] = run_sync(
            _pw.dump(ctx, timeout=PW_DUMP_TIMEOUT_S), ctx.loop, timeout=PW_DUMP_TIMEOUT_S + 5
        )
    except PwairplayError:
        return None
    return parse_graph(objects)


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


def plan_uninstall(
    ctx: SystemContext, *, force: bool = False, live_modules: bool = True, fs_root: Path = Path("/")
) -> Plan:
    """Nur lesen: was uninstall tun würde.

    ``live_modules=False`` (für ``install``): keine laufenden Module/Tray/Configs außerhalb der Altlast-Liste;
    raop-discover im Haupt-PipeWire bleibt dann bis zum nächsten Start (``legacy_pending``).
    """
    lay = Layout.from_ctx(ctx)
    plan = Plan("uninstall", backup_root=lay.backup_root, force=force)
    graph = read_graph(ctx)
    if live_modules:
        _plan_tray(ctx, plan)
    for unit, category in lay.units():
        path = lay.unit_dir / unit
        if not _exists(path):
            continue
        data = _read(path)
        if data is None or not owns_unit(unit, data):
            plan.actions.append(Action("keep", category, "foreign_content", path=path, unit=unit))
            continue
        reason = "legacy_unit" if category == "legacy" else "own_unit"
        before = unit_state(ctx, unit)
        if "unknown" in before.values():
            plan.errors.append(
                _("Zustand von {unit} nicht ermittelbar (systemctl --user), es wird nichts geändert.").format(
                    unit=unit
                )
            )
        protected = protected_also(lay, unit, data)
        plan.actions.append(
            Action(
                "remove_unit",
                category,
                reason,
                path=path,
                unit=unit,
                before=before,
                links=tuple(lay.unit_links(unit)),
                entries=tuple(f"Also={u}" for u in protected),
                disable=not protected,
                streaming=None if graph is None else streaming_outputs(graph, ctx.proc, unit),
            )
        )
    if any(a.kind == "remove_unit" for a in plan.actions):
        plan.actions.append(Action("daemon_reload", "system", "units_changed"))
    from pwairplay.services import discover as _disc

    pkg_unit = _disc.package_unit(fs_root)
    sys_autostart = _disc.package_autostart(fs_root) is not None
    plan.package = pkg_unit is not None or sys_autostart
    autostart_user = lay.config_home / "autostart" / f"{APP_ID}.desktop"
    autostart_blocked = False
    for path, category, reason in lay.files():
        if not _exists(path):
            continue
        data = _read(path)
        if reason == "own_autostart" and data is not None and UNINSTALL_MARKER.encode() in data:
            autostart_blocked = True
            if sys_autostart:
                continue  # Sperre aus einem früheren uninstall: bleibt
        if data is None or not owns_file(reason, data):
            plan.actions.append(Action("keep", category, "foreign_content", path=path))
            continue
        plan.actions.append(Action("remove_file", category, reason, path=path))
    if live_modules and pkg_unit is not None:
        before = unit_state(ctx, DISCOVER_UNIT)
        if before.get("enabled") == "unknown":
            plan.errors.append(
                _("Zustand von {unit} nicht ermittelbar (systemctl --user), es wird nichts geändert.").format(
                    unit=DISCOVER_UNIT
                )
            )
        if before.get("enabled") not in ("masked", "masked-runtime"):
            plan.actions.append(
                Action(
                    "mask_unit",
                    "own",
                    "package_unit",
                    path=pkg_unit,
                    unit=DISCOVER_UNIT,
                    before=before,
                    streaming=None if graph is None else streaming_outputs(graph, ctx.proc, DISCOVER_UNIT),
                )
            )
    foreign_autostart = any(a.kind == "keep" and a.path == autostart_user for a in plan.actions)
    if live_modules and sys_autostart and not autostart_blocked and not foreign_autostart:
        plan.actions.append(Action("block_autostart", "own", "package_autostart", path=autostart_user))
    for path, reason, finder in lay.wp_files():
        data = _read(path)
        if data is None:
            continue
        stale = finder(data).removed
        if stale:
            plan.actions.append(Action("stale_state", "wireplumber", reason, path=path, entries=stale))
    # raop-discover im Haupt-PipeWire bleibt geladen, bis PipeWire das nächste Mal startet (ADR-0005 Abschnitt 3).
    removes_conf = any(
        a.kind == "remove_file" and a.reason in ("legacy_discover_conf", "legacy_discover_disabled")
        for a in plan.actions
    )
    kept_conf = any(
        a.kind == "keep" and a.path is not None and a.path.name == "raop-discover.conf" for a in plan.actions
    )
    unloading = False
    if live_modules:
        _plan_live_conf(lay, plan, fs_root)
        unloading = _plan_live_modules(ctx, plan, graph)
        _plan_paprefs(ctx, plan)
        _plan_default(plan, graph)
    running = None if graph is None else graph.has_main_discover
    if (running is True and not kept_conf and not unloading) or (running is None and removes_conf):
        plan.linger = linger_state(ctx)
        plan.actions.append(Action("legacy_pending", "legacy", "main_discover_running"))
    return plan


# ---------------------------------------------------------------- Planen: laufende Module, Tray, Configs


def _try_run(ctx: SystemContext, argv: Sequence[str], timeout: float = 10.0) -> CommandResult | None:
    try:
        return _run(ctx, argv, timeout)
    except PwairplayError:
        return None


def tray_running(ctx: SystemContext) -> tuple[bool, str]:
    """(Busname des Trays belegt?, Zustand der Tray-Unit) – nur lesend."""
    res = _try_run(ctx, ["busctl", "--user", "--no-pager", "status", APP_ID])
    if res is None or not res.ok:
        return False, "inactive"  # ohne Busnamen läuft kein Tray (Gtk.Application hält ihn immer)
    active = _try_run(ctx, ["systemctl", "--user", "is-active", TRAY_UNIT])
    state = (active.stdout.strip().splitlines() or ["unknown"])[0] if active is not None else "unknown"
    return True, state


def _plan_tray(ctx: SystemContext, plan: Plan) -> None:
    bus, state = tray_running(ctx)
    if bus or state in _ACTIVE_STATES:
        plan.actions.append(
            Action(
                "stop_tray",
                "own",
                "own_tray",
                unit=TRAY_UNIT,
                before={"bus": "yes" if bus else "no", "active": state},
            )
        )


def raop_conf_hit(data: bytes) -> bool:
    """Lädt diese Config (aktive Zeilen) ein RAOP-Modul (PipeWire oder pipewire-pulse)?"""
    return bool(_RAOP_ANY_RE.search(_active_lines(data.decode("utf-8", "replace"))))


def _conf_files(base: Path) -> list[Path]:
    out: list[Path] = []
    for name in ("pipewire.conf", "pipewire-pulse.conf"):
        out.append(base / name)
    for d in ("pipewire.conf.d", "pipewire-pulse.conf.d"):
        dd = base / d
        if dd.is_dir():
            out += sorted(p for p in dd.iterdir() if p.name.endswith(".conf"))
    return out


def _origins(lay: Layout, fs_root: Path) -> list[tuple[Path, str]]:
    """(Datei, Art) aller Configs, die RAOP-Module laden: user_conf.d, user_main, system."""
    out: list[tuple[Path, str]] = []
    for path in _conf_files(lay.pipewire_dir):
        data = _read(path)
        if data is not None and raop_conf_hit(data):
            out.append((path, "user_raop_conf" if path.parent.name.endswith(".conf.d") else "user_main_conf"))
    for base in (fs_root / "etc" / "pipewire", fs_root / "usr" / "share" / "pipewire"):
        for path in _conf_files(base):
            data = _read(path)
            if data is not None and raop_conf_hit(data):
                out.append((path, "system_raop_conf"))
    return out


def _plan_live_conf(lay: Layout, plan: Plan, fs_root: Path) -> None:
    known = {p for p, _c, _r in lay.files()}
    for path, kind in _origins(lay, fs_root):
        if path in known:
            continue  # schon als Altlast (raop-discover.conf) geplant
        if kind == "user_raop_conf":
            plan.actions.append(Action("remove_file", "live", kind, path=path))
        elif kind == "user_main_conf":
            plan.actions.append(Action("keep", "live", kind, path=path))
        else:
            how = f"sudo rm {path}" if path.parent.name.endswith(".conf.d") else f"sudoedit {path}"
            plan.actions.append(Action("keep", "system", kind, path=path, entries=(how,)))


def _origin_text(plan: Plan, name: str) -> str:
    short = name.removeprefix("lib").removeprefix("pipewire-")
    files = [
        str(a.path)
        for a in plan.actions
        if a.path is not None
        and a.reason in ("user_raop_conf", "user_main_conf", "system_raop_conf", "legacy_discover_conf")
        and short in (_read(a.path) or b"").decode("utf-8", "replace")
    ]
    if files:
        return _("Herkunft: {files}").format(files=", ".join(files))
    if name.endswith("raop-sink"):
        return _("Herkunft: vermutlich von raop-discover angelegt oder zur Laufzeit geladen")
    return _("Herkunft: unbekannt (zur Laufzeit geladen, z. B. mit pactl oder pw-cli)")


def pulse_modules(ctx: SystemContext) -> list[tuple[int, str]] | None:
    """RAOP-Module in pipewire-pulse (Index, Name) aus ``pactl list modules short``; None = nicht lesbar."""
    res = _try_run(ctx, PACTL_MODULES_ARGV)
    if res is None or not res.ok:
        return None
    out: list[tuple[int, str]] = []
    for line in res.stdout.splitlines():
        m = _PULSE_LINE_RE.match(line)
        if m and m.group(2) in RAOP_PULSE_MODULES:
            out.append((int(m.group(1)), m.group(2)))
    return out


def live_raop_outputs(graph: PwGraph) -> list[str]:
    """RAOP-Ausgänge, die zu Modulen im Haupt-PipeWire oder in pipewire-pulse gehören, mit laufendem Ton."""
    main = graph.main_pid
    out: list[str] = []
    for node in graph.nodes.values():
        if node.media_class != "Audio/Sink" or not node.name.startswith("raop_sink."):
            continue
        client = graph.clients.get(node.client_id or -1, {})
        pid = graph.client_pid(node.client_id)
        if not (
            (main is not None and pid == main) or client.get("application.process.binary") == "pipewire-pulse"
        ):
            continue
        feeding = (graph.nodes.get(src) for src, dst in graph.links if dst == node.id)
        if node.state == "running" or any(n is not None and n.state == "running" for n in feeding):
            out.append(node.name)
    return sorted(out)


def main_raop_nodes(graph: PwGraph) -> list[PwNode]:
    """RAOP-Ausgänge (``raop_sink.*``, Audio/Sink) des Haupt-PipeWire (Client-PID = Haupt-Daemon)."""
    main = graph.main_pid
    if main is None:
        return []
    return sorted(
        (
            n
            for n in graph.nodes.values()
            if n.media_class == "Audio/Sink"
            and n.name.startswith("raop_sink.")
            and graph.client_pid(n.client_id) == main
        ),
        key=lambda n: n.id,
    )


def _node_running(graph: PwGraph, node: PwNode) -> bool:
    feeding = (graph.nodes.get(src) for src, dst in graph.links if dst == node.id)
    return node.state == "running" or any(n is not None and n.state == "running" for n in feeding)


def perm_text(perms: Sequence[str] | None) -> str:
    """``("r", "m")`` → ``r--m-`` (wie ``pw-cli info``: r w x m l)."""
    if perms is None:
        return "?"
    return "".join(c if c in perms else "-" for c in "rwxml")


def can_destroy(perms: Sequence[str] | None) -> bool | None:
    """Darf der Client das Objekt zerstören? Braucht w und x (Live 05.12.: Module ``r--m-`` → nein).
    None = Rechte unbekannt (dann versuchen und danach prüfen)."""
    if perms is None:
        return None
    return "w" in perms and "x" in perms


def _not_possible(a: Action, perms: str) -> None:
    a.status = "not_possible"
    note = _(
        "PipeWire erlaubt das Entladen nicht (Rechte {perms}); verschwindet beim nächsten Start, die Dateien sind "
        "schon entfernt"
    ).format(perms=perms)
    if note not in a.entries:
        a.entries = (*a.entries, note)


def _plan_live_modules(ctx: SystemContext, plan: Plan, graph: PwGraph | None) -> bool:
    lay = Layout.from_ctx(ctx)
    streaming: tuple[str, ...] | None = None if graph is None else tuple(live_raop_outputs(graph))
    first = True
    if graph is not None:
        mods = sorted(
            (m for m in graph.modules.values() if m.name in RAOP_PW_MODULES),
            key=lambda m: (m.name != RAOP_PW_MODULES[0], m.id),  # raop-discover zuerst
        )
        for m in mods:
            a = Action(
                "unload_module",
                "live",
                "live_pw_module",
                entries=(m.name, f"id {m.id}", _origin_text(plan, m.name)),
                before={"permissions": perm_text(m.permissions)},
                object_id=m.id,
                module_name=m.name,
                streaming=streaming if first else (),
            )
            if can_destroy(m.permissions) is False:
                _not_possible(a, perm_text(m.permissions))  # schon im Probelauf ehrlich ankündigen
                a.streaming = ()
            plan.actions.append(a)
            first = False
        # Module sind für Clients oft nicht zerstörbar (PipeWire 1.0.5: r--m-), ihre Ausgänge schon (rwxm-).
        for node in main_raop_nodes(graph):
            a = Action(
                "remove_output",
                "live",
                "live_raop_node",
                entries=(node.name, f"id {node.id}"),
                before={"permissions": perm_text(node.permissions)},
                object_id=node.id,
                module_name=node.name,
                streaming=(node.name,) if _node_running(graph, node) else (),
            )
            if can_destroy(node.permissions) is False:
                _not_possible(a, perm_text(node.permissions))
                a.streaming = ()
            plan.actions.append(a)
            first = False
    for idx, name in pulse_modules(ctx) or []:
        plan.actions.append(
            Action(
                "unload_module",
                "live",
                "live_pulse_module",
                entries=(name, f"index {idx}", _origin_text(plan, name)),
                object_id=idx,
                module_name=name,
                streaming=streaming if first else (),
            )
        )
        first = False
    del lay
    return not first


def _plan_paprefs(ctx: SystemContext, plan: Plan) -> None:
    res = _try_run(ctx, PAPREFS_ARGV, 5.0)
    if res is not None and res.ok and res.stdout.strip() == "true":
        cmd = " ".join(PAPREFS_ARGV).replace(" get ", " set ") + " false"
        plan.actions.append(Action("keep", "system", "paprefs_raop", entries=(cmd,)))


def local_output(graph: PwGraph) -> tuple[int, str] | None:
    """Lokaler Ausgang (kein RAOP): eingebaute Karte bevorzugt, sonst höchste ``priority.session``."""
    best: tuple[tuple[bool, int, int], int, str] | None = None
    for node in graph.nodes.values():
        if node.media_class != "Audio/Sink" or node.name.startswith(("raop_sink.", "airplay.")):
            continue
        if node.props.get("sess.media") == "raop":
            continue
        prio = node.props.get("priority.session")
        key = (node.name.startswith("alsa_output.pci-"), prio if isinstance(prio, int) else 0, -node.id)
        if best is None or key > best[0]:
            best = (key, node.id, node.name)
    return None if best is None else (best[1], best[2])


def _plan_default(plan: Plan, graph: PwGraph | None) -> None:
    if (
        graph is None
        or not graph.default_sink
        or not graph.default_sink.startswith(("raop_sink.", "airplay."))
    ):
        return
    if not any(
        a.kind == "remove_unit"
        or (a.kind in ("unload_module", "remove_output") and a.status != "not_possible")
        for a in plan.actions
    ):
        return
    local = local_output(graph)
    if local is None:
        return
    plan.actions.append(
        Action(
            "set_default",
            "live",
            "default_to_local",
            entries=(graph.default_sink, local[1]),
            object_id=local[0],
        )
    )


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
            "schema_version": MANIFEST_VERSION,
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
            entry = {"type": "file", "link_target": None, "mode": stat.S_IMODE(st.st_mode) & MODE_MASK}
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
        """Manifest atomar schreiben (Commit-Punkt). Ohne Einträge: nichts anlegen.

        ``ensure_ascii``: Pfade mit ungültigem UTF-8 (surrogateescape) bleiben als ``\\udcXX`` erhalten.
        """
        if self._dir is None:
            return
        data = json.dumps(self.manifest, ensure_ascii=True, indent=2).encode("ascii") + b"\n"
        atomic_write_bytes(self._dir / MANIFEST, data, mode=0o600)


# ---------------------------------------------------------------- Ausführen

BackupCallback = Callable[[Path], None]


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


def _announce(plan: Plan, backup: Backup, on_backup: BackupCallback | None) -> None:
    backup.commit()
    if backup.dir is not None and plan.backup_dir != backup.dir:
        plan.backup_dir = backup.dir
        if on_backup is not None:
            on_backup(backup.dir)


def _busy_check(ctx: SystemContext, plan: Plan) -> None:
    """Unmittelbar vor dem ersten Eingriff erneut prüfen, ob Ton über einen zu stoppenden Dienst läuft."""
    units = [a for a in plan.actions if a.kind in ("remove_unit", "mask_unit") and a.unit is not None]
    unloads = [a for a in plan.actions if a.kind == "unload_module"]
    if not units and not unloads and not any(a.kind == "remove_output" for a in plan.actions):
        return
    graph = read_graph(ctx)
    for a in units:
        assert a.unit is not None
        a.streaming = None if graph is None else streaming_outputs(graph, ctx.proc, a.unit)
    for i, a in enumerate(unloads):
        a.streaming = None if graph is None else (tuple(live_raop_outputs(graph)) if i == 0 else ())
    for a in plan.actions:
        if a.kind == "remove_output" and a.status == "planned":
            node = None if graph is None else graph.nodes.get(a.object_id or -1)
            running = graph is not None and node is not None and _node_running(graph, node)
            a.streaming = None if graph is None else ((a.module_name or "?",) if running else ())
    if plan.busy_streaming and not plan.force:
        names = [n for a in units for n in (a.streaming or ()) if a.busy] or [
            a.unit or "?" for a in units if a.busy
        ]
        raise BusyStreaming(
            _(
                "Über {outputs} läuft gerade Ton (oder es ist nicht prüfbar). Erst die Wiedergabe beenden "
                "oder mit --force ausführen."
            ).format(outputs=", ".join(names)),
            outputs=", ".join(names),
        )


def _soft(plan: Plan, a: Action, fn: Callable[[], None]) -> None:
    """Schritt, dessen Fehlschlag den Rest nicht aufhält (Fehler steht trotzdem im Bericht)."""
    plan.current = a
    try:
        fn()
        a.status = "done"
    except (PwairplayError, OSError) as exc:
        _fail(plan, a, exc)
    plan.current = None


def _pre_step(ctx: SystemContext, a: Action) -> None:
    if a.kind == "set_default" and a.object_id is not None:
        _check(_run(ctx, ["wpctl", "set-default", str(a.object_id)], 5.0), "wpctl set-default")
    elif a.kind == "stop_tray":
        _stop_tray(ctx, a)


def _stop_tray(ctx: SystemContext, a: Action) -> None:
    """Tray beenden: GAction ``quit`` (sauber), dann die flüchtige Unit stoppen. Nie per Name/PID."""
    before = a.before or {}
    if before.get("bus") == "yes":
        _try_run(
            ctx,
            ["busctl", "--user", "call", APP_ID, TRAY_OBJECT_PATH, "org.gtk.Actions", "Activate", "sava{sv}",
             "quit", "0", "0"],
        )  # fmt: skip
    if before.get("active") in _ACTIVE_STATES:
        _check(_systemctl(ctx, "stop", TRAY_UNIT), f"systemctl --user stop {TRAY_UNIT}")


def _unload(ctx: SystemContext, a: Action) -> bool:
    """Ein RAOP-Modul entladen – unmittelbar vorher prüfen, dass die ID noch genau dieses Modul ist, und danach
    neu lesen, ob es wirklich weg ist (ADR-0006). True = weg; False = ``not_possible`` gesetzt."""
    oid, name = a.object_id, a.module_name
    if oid is None or name is None:
        raise UninstallError(_("Modul ohne ID"))
    if a.reason == "live_pw_module":
        if name not in RAOP_PW_MODULES:
            raise UninstallError(_("{name} ist kein AirPlay-Modul").format(name=name))
        graph = read_graph(ctx)
        if graph is None:
            raise UninstallError(_("pw-dump nicht lesbar, Modul {id} wird nicht angefasst").format(id=oid))
        mod = graph.modules.get(oid)
        if mod is None:
            a.entries = (*a.entries, _("schon weg (mit raop-discover entladen)"))
            return True
        if mod.name != name or graph.main_pid is None:
            raise UninstallError(
                _("ID {id} ist nicht mehr {name} im Haupt-PipeWire, nichts entladen").format(
                    id=oid, name=name
                )
            )
        if can_destroy(mod.permissions) is False:
            _not_possible(a, perm_text(mod.permissions))
            return False
        grant = RaopUnloadGrant(pw_modules=frozenset({oid}))
        argv = ["pw-cli", "destroy", str(oid)]
    else:
        if name not in RAOP_PULSE_MODULES:
            raise UninstallError(_("{name} ist kein AirPlay-Modul").format(name=name))
        current = pulse_modules(ctx)
        if current is None:
            raise UninstallError(_("pactl nicht lesbar, Modul {id} wird nicht angefasst").format(id=oid))
        if (oid, name) not in current:
            a.entries = (*a.entries, _("schon weg"))
            return True
        grant = RaopUnloadGrant(pulse_modules=frozenset({oid}))
        argv = ["pactl", "unload-module", str(oid)]
    res = run_sync(
        ctx.runner.run(argv, timeout=UNLOAD_TIMEOUT_S, grant=grant), ctx.loop, timeout=UNLOAD_TIMEOUT_S + 5
    )
    # pw-cli meldet einen verweigerten destroy nicht immer über den Exit-Code → immer neu lesen.
    if a.reason == "live_pw_module":
        after = read_graph(ctx)
        still = after is None or oid in after.modules
        perms = (
            perm_text(after.modules[oid].permissions) if after is not None and oid in after.modules else "?"
        )
    else:
        listed = pulse_modules(ctx)
        still = listed is None or (oid, name) in listed
        perms = "?"
    if still:
        _not_possible(a, perms)
        detail = (res.stderr or res.stdout).strip()[:200]
        if detail:
            a.entries = (*a.entries, detail)
        return False
    return True


def _remove_output(ctx: SystemContext, a: Action) -> bool:
    """Einen RAOP-Ausgang des Haupt-PipeWire zerstören (ADR-0006): vorher neu lesen und prüfen (Node da,
    Audio/Sink, ``raop_sink.*``, gleicher Name, Client = Haupt-Daemon), danach prüfen, ob er weg ist."""
    oid, name = a.object_id, a.module_name
    if oid is None or name is None or not name.startswith("raop_sink."):
        raise UninstallError(_("Ausgang ohne ID oder kein AirPlay-Ausgang"))
    graph = read_graph(ctx)
    if graph is None:
        raise UninstallError(_("pw-dump nicht lesbar, Ausgang {id} wird nicht angefasst").format(id=oid))
    node = graph.nodes.get(oid)
    if node is None:
        a.entries = (*a.entries, _("schon weg"))
        return True
    if (
        node.name != name
        or node.media_class != "Audio/Sink"
        or graph.main_pid is None
        or graph.client_pid(node.client_id) != graph.main_pid
    ):
        raise UninstallError(
            _("ID {id} ist nicht mehr der AirPlay-Ausgang {name} im Haupt-PipeWire, nichts entfernt").format(
                id=oid, name=name
            )
        )
    if can_destroy(node.permissions) is False:
        _not_possible(a, perm_text(node.permissions))
        return False
    argv = ["pw-cli", "destroy", str(oid)]
    res = run_sync(
        ctx.runner.run(argv, timeout=UNLOAD_TIMEOUT_S, grant=RaopUnloadGrant(pw_nodes=frozenset({oid}))),
        ctx.loop,
        timeout=UNLOAD_TIMEOUT_S + 5,
    )
    after = read_graph(ctx)
    if after is None or oid in after.nodes:
        _not_possible(a, perm_text(after.nodes[oid].permissions) if after is not None else "?")
        detail = (res.stderr or res.stdout).strip()[:200]
        if detail:
            a.entries = (*a.entries, detail)
        return False
    return True


def _execute_uninstall(ctx: SystemContext, plan: Plan, on_backup: BackupCallback | None) -> None:
    lay = Layout.from_ctx(ctx)
    _busy_check(ctx, plan)
    backup = Backup(
        lay.backup_root,
        _stamp(ctx),
        {"command": "uninstall", "created_at": ctx.clock().isoformat()},
    )
    # 1. Sicherung aller Dateien, die gleich entfernt werden.
    for a in plan.actions:
        if a.kind == "remove_unit" and a.path is not None and a.unit is not None:
            backup.add_unit(a.unit, a.path, a.before or {})
            backup.add_file(a.path, change="remove", category=a.category, reason=a.reason)
            link_reason = a.reason + "_link"
            for link in a.links:
                backup.add_file(link, change="remove", category=a.category, reason=link_reason)
        elif a.kind == "remove_file" and a.path is not None:
            backup.add_file(a.path, change="remove", category=a.category, reason=a.reason)
    _announce(plan, backup, on_backup)

    # 2. Standardausgang auf lokal, Tray beenden (beides nicht zwingend).
    for a in plan.actions:
        if a.kind in ("set_default", "stop_tray"):
            _soft(plan, a, partial(_pre_step, ctx, a))

    # 3. Units: genau diese Namen stoppen und abschalten, dann Dateien/Links weg; dann RAOP-Module entladen.
    try:
        for a in plan.actions:
            if a.kind != "remove_unit" or a.path is None or a.unit is None:
                continue
            plan.current = a
            before = a.before or {}
            res = _systemctl(ctx, "stop", a.unit)
            if before.get("active") in _ACTIVE_STATES:
                _check(res, f"systemctl --user stop {a.unit}")
            if a.disable:
                res = _systemctl(ctx, "disable", a.unit)
                if before.get("enabled") == "enabled":
                    _check(res, f"systemctl --user disable {a.unit}")
            # Ohne disable (Also= auf eine Audio-Unit) entfernen wir nur die eigenen Links.
            for link in lay.unit_links(a.unit):
                remove_entry(link)
            remove_entry(a.path)
            a.status = "done"
        # Paket-Unit: nur für diesen Benutzer stoppen und maskieren (genau diese eine Unit; guard_argv prüft).
        for a in plan.actions:
            if a.kind != "mask_unit" or a.unit is None:
                continue
            plan.current = a
            before = a.before or {}
            res = _systemctl(ctx, "stop", a.unit)
            if before.get("active") in _ACTIVE_STATES:
                _check(res, f"systemctl --user stop {a.unit}")
            _check(_systemctl(ctx, "mask", a.unit), f"systemctl --user mask {a.unit}")
            a.status = "done"
        for a in plan.actions:
            if a.kind == "unload_module" and a.status == "planned":
                plan.current = a
                if _unload(ctx, a):
                    a.status = "done"
        for a in plan.actions:
            if a.kind == "remove_output" and a.status == "planned":
                plan.current = a
                if _remove_output(ctx, a):
                    a.status = "done"
        for a in plan.actions:
            if a.kind == "daemon_reload":
                plan.current = a
                _check(_systemctl(ctx, "daemon-reload"), "systemctl --user daemon-reload")
                a.status = "done"
        # 3. Übrige Dateien.
        for a in plan.actions:
            if a.kind == "remove_file" and a.path is not None:
                plan.current = a
                remove_entry(a.path)
                a.status = "done"
        for a in plan.actions:
            if a.kind == "block_autostart" and a.path is not None:
                plan.current = a
                atomic_write_bytes(a.path, AUTOSTART_BLOCK.encode("utf-8"), mode=0o644)
                a.status = "done"
        plan.current = None
        _write_uninstalled_marker(ctx, plan)
    except (PwairplayError, OSError) as exc:
        _fail(plan, plan.current, exc)
        plan.current = None
        _skip_rest(plan)


def uninstalled_marker(state_dir: Path) -> Path:
    return state_dir / UNINSTALLED_FILE


def _write_uninstalled_marker(ctx: SystemContext, plan: Plan) -> None:
    """Nach maskieren/Autostart sperren: Markierung mit Zeitstempel und was gesperrt wurde (0.1.2)."""
    masked = [a.unit for a in plan.actions if a.kind == "mask_unit" and a.status == "done" and a.unit]
    blocked = [
        str(a.path) for a in plan.actions if a.kind == "block_autostart" and a.status == "done" and a.path
    ]
    if not masked and not blocked:
        return
    data = {"time": ctx.clock().isoformat(timespec="seconds"), "version": __version__, "masked": masked,
            "autostart_blocked": blocked}  # fmt: skip
    try:
        ctx.paths.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write_bytes(
            uninstalled_marker(ctx.paths.state_dir), (json.dumps(data, indent=2) + "\n").encode(), mode=0o600
        )
    except OSError:  # nur ein Komfort für die Neuinstallation; uninstall selbst ist erledigt
        pass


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
    except ValueError as exc:  # auch UnicodeDecodeError
        raise UninstallError(_("manifest.json ist kein gültiges JSON: {detail}").format(detail=exc)) from None
    if not isinstance(data, dict) or data.get("schema_version") != MANIFEST_VERSION:
        raise UninstallError(_("manifest.json hat eine unbekannte Version."))
    if not isinstance(data.get("files", []), list) or not isinstance(data.get("units", []), list):
        raise UninstallError(_("manifest.json: files/units sind keine Listen."))
    return data


def _bad(name: object) -> UninstallError:
    return UninstallError(_("Ungültiger Eintrag im Manifest: {name}").format(name=name))


def validate_entry(entry: object) -> dict[str, Any]:
    """Felder eines Datei-Eintrags prüfen (Typen, Wertebereiche). Ungültig → UninstallError."""
    if not isinstance(entry, dict):
        raise _bad(entry)
    path = entry.get("path")
    if not isinstance(path, str) or not path:
        raise _bad(path)
    if not isinstance(entry.get("backup"), str) or not isinstance(entry.get("sha256"), str):
        raise _bad(path)
    kind = entry.get("type")
    mode = entry.get("mode")
    target = entry.get("link_target")
    if kind == "file":
        if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= MODE_MASK:
            raise _bad(path)
        if target is not None:
            raise _bad(path)
    elif kind == "symlink":
        if mode is not None or not isinstance(target, str) or not target:
            raise _bad(path)
    else:
        raise _bad(path)
    return entry


def _backup_payload(source: Path, entry: Mapping[str, Any]) -> bytes:
    rel = Path(str(entry.get("backup", "")))
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise UninstallError(_("Ungültiger Eintrag im Manifest: {name}").format(name=rel))
    data = (source / rel).read_bytes()
    if sha256_bytes(data) != entry.get("sha256"):
        raise UninstallError(_("Prüfsumme stimmt nicht: {name}").format(name=rel))
    if entry.get("type") == "symlink" and data != str(entry.get("link_target")).encode(
        "utf-8", "surrogateescape"
    ):
        raise UninstallError(_("Linkziel passt nicht zur Sicherung: {name}").format(name=rel))
    return data


def _current_matches(path: Path, entry: Mapping[str, Any], payload: bytes) -> bool:
    try:
        if entry.get("type") == "symlink":
            return path.is_symlink() and os.readlink(path) == entry.get("link_target")
        if path.is_symlink() or not path.is_file():
            return False
        return (stat.S_IMODE(path.stat().st_mode) & MODE_MASK) == entry.get(
            "mode"
        ) and path.read_bytes() == payload
    except OSError:
        return False


def plan_restore(ctx: SystemContext, source: Path) -> Plan:
    """Nur lesen: Manifest und Prüfsummen prüfen, Plan zum Zurückschreiben erstellen."""
    lay = Layout.from_ctx(ctx)
    source = source.expanduser()
    manifest = load_manifest(source)
    plan = Plan("restore", source_dir=source, backup_root=lay.backup_root)
    seen: set[str] = set()
    unit_payloads: dict[Path, bytes] = {}
    checked: list[tuple[Path, dict[str, Any], str, bytes]] = []
    for raw in manifest.get("files", []):
        entry = validate_entry(raw)
        if entry["path"] in seen:
            raise UninstallError(_("Pfad doppelt im Manifest: {path}").format(path=entry["path"]))
        seen.add(entry["path"])
        path = Path(entry["path"])
        if not path.is_absolute():
            raise UninstallError(_("Pfad aus dem Manifest ist nicht erlaubt: {path}").format(path=path))
        category = str(entry.get("category", ""))
        if category == "wireplumber" or lay.is_wireplumber(path):
            # Sicherungen älterer Versionen (S1-9) enthalten WirePlumber-Dateien: nie zurückschreiben.
            plan.actions.append(Action("keep", "wireplumber", "wp_runtime_owned", path=path))
            continue
        if not lay.is_allowed(path):
            raise UninstallError(_("Pfad aus dem Manifest ist nicht erlaubt: {path}").format(path=path))
        checked.append((path, entry, category, _backup_payload(source, entry)))
    unit_names = {name for name, _c in lay.units()}
    # Inhalt der Units aus der Sicherung prüfen, bevor irgendetwas zurückgeschrieben wird (P-3b).
    unsafe: dict[str, tuple[str, ...]] = {}
    for path, entry, _category, payload in checked:
        if path.parent == lay.unit_dir and path.name in unit_names:
            # Liegt die Unit als Link (z. B. ins Repo), zählt der Inhalt des Linkziels.
            content = payload if entry["type"] == "file" else _read(path.parent / os.fsdecode(payload))
            problems = unit_restore_problems(path.name, content)
            if problems:
                unsafe[path.name] = problems
    for path, entry, category, payload in checked:
        if path.name in unsafe:
            # Unit-Datei und ihre *.wants-Links bleiben weg; enable/start entfällt unten.
            plan.actions.append(Action("keep", category, "unit_unsafe", path=path, entries=unsafe[path.name]))
            continue
        if entry["type"] == "file":
            unit_payloads[path] = payload
        a = Action("restore_file", category, "restore", path=path, manifest_entry=dict(entry))
        if _current_matches(path, entry, payload):
            a.status = "unchanged"
        plan.actions.append(a)
    units = manifest.get("units", [])
    touches_units = any(
        a.kind == "restore_file"
        and a.path is not None
        and lay.unit_dir in (a.path.parent, a.path.parent.parent)
        for a in plan.actions
    )
    if units or touches_units:
        plan.actions.append(Action("daemon_reload", "system", "units_changed"))
    for u in units:
        if not isinstance(u, dict):
            raise _bad(u)
        unit = str(u.get("unit", ""))
        if unit not in unit_names:
            raise UninstallError(_("Unit aus dem Manifest ist nicht erlaubt: {unit}").format(unit=unit))
        before = {"enabled": str(u.get("enabled_before")), "active": str(u.get("active_before"))}
        cat = "legacy" if unit == LEGACY_UNIT else "own"
        if before["enabled"] != "enabled" and before["active"] != "active":
            continue
        data = unit_payloads.get(lay.unit_dir / unit) or _read(lay.unit_dir / unit)
        problems = unsafe.get(unit) or unit_restore_problems(unit, data)
        if problems:
            # Weder enable noch start: der Inhalt (aus der Sicherung bzw. auf der Platte) ist nicht geprüft gut.
            if unit not in unsafe:
                plan.actions.append(Action("keep", cat, "unit_unsafe", unit=unit, entries=problems))
            continue
        if before["enabled"] == "enabled":
            protected = protected_also(lay, unit, data or b"")
            if protected:
                # enable würde die Audio-Unit mit einschalten; die *.wants-Links kommen aus der Sicherung.
                plan.actions.append(
                    Action(
                        "keep",
                        cat,
                        "also_protected",
                        unit=unit,
                        entries=tuple(f"Also={p}" for p in protected),
                    )
                )
            else:
                plan.actions.append(Action("enable_unit", cat, "restore", unit=unit, before=before))
        if before["active"] == "active":
            plan.actions.append(Action("start_unit", cat, "restore", unit=unit, before=before))
    return plan


def _write_back(source: Path, a: Action) -> None:
    entry = a.manifest_entry or {}
    assert a.path is not None
    payload = _backup_payload(source, entry)
    if entry.get("type") == "symlink":
        atomic_symlink(a.path, str(entry["link_target"]))
    else:
        atomic_write_bytes(a.path, payload, mode=int(entry["mode"]) & MODE_MASK)


def _execute_restore(ctx: SystemContext, plan: Plan, on_backup: BackupCallback | None) -> None:
    lay = Layout.from_ctx(ctx)
    assert plan.source_dir is not None
    source = plan.source_dir
    files = [a for a in plan.actions if a.kind == "restore_file"]
    backup = Backup(
        lay.backup_root,
        _stamp(ctx) + "-vor-restore",
        {"command": "restore", "created_at": ctx.clock().isoformat(), "source": str(source)},
    )
    for a in files:
        if a.status == "planned" and a.path is not None and _exists(a.path):
            backup.add_file(a.path, change="overwrite", category=a.category, reason="restore")
    _announce(plan, backup, on_backup)
    try:
        for a in files:
            if a.status != "planned":
                continue
            plan.current = a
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
                plan.current = a
                args = (verb,) if a.unit is None else (verb, a.unit)
                _check(_systemctl(ctx, *args), "systemctl --user " + " ".join(args))
                a.status = "done"
        plan.current = None
    except (PwairplayError, OSError) as exc:
        _fail(plan, plan.current, exc)
        plan.current = None
        _skip_rest(plan)


def execute(ctx: SystemContext, plan: Plan, *, on_backup: BackupCallback | None = None) -> Plan:
    """Plan ausführen (``--yes``). Fehler landen in ``plan.errors``/``action.error``, nicht als Ausnahme.

    Hat der Plan schon Fehler (z. B. Unit-Zustand ``unknown``), wird nichts ausgeführt. ``on_backup`` bekommt
    den Sicherungsordner, sobald ``manifest.json`` geschrieben ist (vor der ersten Änderung). Strg+C
    (KeyboardInterrupt) wird nicht abgefangen; der Aufrufer ruft dann :meth:`Plan.interrupt`.
    """
    plan.dry_run = False
    if plan.errors:
        _skip_rest(plan)
        return plan
    try:
        if plan.command == "restore":
            _execute_restore(ctx, plan, on_backup)
        else:
            _execute_uninstall(ctx, plan, on_backup)
    except (PwairplayError, OSError, ValueError) as exc:  # z. B. Sicherung nicht schreibbar, BusyStreaming
        _fail(plan, None, exc)
        _skip_rest(plan)
    return plan


# ---------------------------------------------------------------- Ausgabe


def legacy_pending_text(linger: str | None) -> str:
    if linger == "no":
        return _(
            "raop-discover läuft im Haupt-PipeWire weiter bis zur nächsten Anmeldung; bis dahin bleiben die alten "
            "AirPlay-Ausgänge. PipeWire wird nicht neu gestartet (Ton und Mikro bleiben ungestört)."
        )
    return _(
        "raop-discover läuft im Haupt-PipeWire weiter bis zum nächsten Neustart des Rechners; bis dahin bleiben "
        "die alten AirPlay-Ausgänge. PipeWire wird nicht neu gestartet (Ton und Mikro bleiben ungestört)."
    )


def hints(plan: Plan) -> list[str]:
    out: list[str] = []
    if plan.backup_dir is not None and not plan.dry_run:
        out.append(_("Zurückholen: airplayctl uninstall --restore {dir} --yes").format(dir=plan.backup_dir))
    if plan.busy_streaming and not plan.force:
        names = [n for a in plan.actions if a.busy for n in (a.streaming or (a.unit or "?",))]
        out.append(
            _(
                "Über {outputs} läuft gerade Ton (oder es ist nicht prüfbar): ohne --force wird nichts geändert; "
                "mit --force bricht der Ton dort ab."
            ).format(outputs=", ".join(names))
        )
    if plan.legacy_pending:
        out.append(legacy_pending_text(plan.linger))
    if plan.package and plan.command == "uninstall":
        out.append(
            _(
                "Das Systempaket ist installiert: ganz entfernen (für alle Benutzer) mit "
                "sudo apt remove pipewire-airplay-gui (Arch: sudo pacman -R, Fedora: sudo dnf remove). "
                "uninstall schaltet nur für diesen Benutzer ab (Suchdienst maskiert, Tray-Autostart aus); "
                "wieder einschalten: airplayctl install --yes. Nach einer späteren Neuinstallation einmal "
                "airplayctl install --yes oder das Tray starten."
            )
        )
    blocked = [a for a in plan.actions if a.kind == "unload_module" and a.status == "not_possible"]
    outputs = [a for a in plan.actions if a.kind == "remove_output"]
    outputs_ok = [a for a in outputs if a.status != "not_possible"]
    if blocked and outputs_ok:
        out.append(
            _(
                "AirPlay-Ausgänge werden entfernt; die Module selbst bleiben bis zum nächsten Start im Speicher "
                "(PipeWire erlaubt kein Entladen, Rechte {perms}). raop-discover kann neue Ausgänge anlegen, falls "
                "sich ein Gerät neu meldet – die Config ist entfernt, nach dem Neustart ist es endgültig weg."
            ).format(perms=", ".join(sorted({(a.before or {}).get("permissions", "?") for a in blocked})))
        )
    elif blocked or (outputs and not outputs_ok):
        out.append(
            _(
                "ACHTUNG: {n} AirPlay-Modul(e)/Ausgänge ließen sich nicht entfernen – PipeWire erlaubt es nicht. "
                "Sie bleiben bis zum nächsten Start von PipeWire (Abmelden bzw. Neustart des Rechners); die Dateien, "
                "die sie laden, sind schon entfernt."
            ).format(n=len(blocked) + len(outputs) - len(outputs_ok))
        )
    if any(a.kind == "unload_module" and a.status != "not_possible" for a in plan.actions):
        out.append(
            _(
                "AirPlay-Module werden entladen, PipeWire, pipewire-pulse und WirePlumber laufen weiter. "
                "--restore holt nur Dateien zurück; Module kommen mit dem nächsten Start bzw. airplayctl install."
            )
        )
    if any(a.reason == "system_raop_conf" for a in plan.actions):
        out.append(
            _(
                "Systemweit eingerichtete AirPlay-Module kommen beim nächsten Start wieder; die genannten Dateien "
                "bitte selbst mit sudo entfernen bzw. bearbeiten."
            )
        )
    if any(a.kind == "stale_state" for a in plan.actions):
        out.append(
            _(
                "Tote WirePlumber-Einträge sind harmlos (WirePlumber nimmt den nächsten vorhandenen Ausgang) "
                "und werden nicht geändert. Standardausgang umstellen: wpctl set-default <id> oder im Panel."
            )
        )
    if any(a.reason == "wp_runtime_owned" for a in plan.actions):
        out.append(
            _(
                "WirePlumber-Dateien aus dieser Sicherung werden übersprungen: WirePlumber verwaltet sie selbst, "
                "solange es läuft."
            )
        )
    return out


def to_json(plan: Plan) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "command": plan.command,
        "dry_run": plan.dry_run,
        "force": plan.force,
        "ok": plan.ok,
        "busy_streaming": plan.busy_streaming,
        "legacy_pending": (
            {"until": "login" if plan.linger == "no" else "reboot", "linger": plan.linger}
            if plan.legacy_pending
            else None
        ),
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
    "interrupted": N_("ABGEBROCHEN"),
    "not_possible": N_("nicht möglich"),
}


def _reason(code: str) -> str:
    return _(REASON_TEXTS.get(code, code))


def _action_line(a: Action) -> list[str]:
    st = _(_STATUS_TEXT.get(a.status, a.status))
    path = str(a.path) if a.path else ""
    lines: list[str]
    if a.kind == "remove_unit":
        b = a.before or {}
        verb = (
            _("stoppen, abschalten und entfernen") if a.disable else _("stoppen und entfernen (ohne disable)")
        )
        lines = [
            _("[{st}] Dienst {unit} {verb} ({why}; vorher {en}, {act})").format(
                st=st,
                unit=a.unit,
                verb=verb,
                why=_reason(a.reason),
                en=b.get("enabled", "?"),
                act=b.get("active", "?"),
            ),
            f"      {path}",
        ]
        lines += [f"      {link}" for link in a.links]
        if a.entries:
            lines.append(
                "      "
                + _("[Install] {also}: nur die Links werden entfernt").format(also=", ".join(a.entries))
            )
        if a.streaming is None and a.busy:
            lines.append("      " + _("Wiedergabe nicht prüfbar (pw-dump fehlt)"))
        elif a.streaming:
            lines.append("      " + _("spielt gerade: {list}").format(list=", ".join(a.streaming)))
    elif a.kind == "remove_file":
        lines = [_("[{st}] entfernen: {path}  ({why})").format(st=st, path=path, why=_reason(a.reason))]
    elif a.kind == "mask_unit":
        b = a.before or {}
        lines = [
            _("[{st}] Dienst {unit} stoppen und maskieren ({why}; vorher {en}, {act})").format(
                st=st, unit=a.unit, why=_reason(a.reason), en=b.get("enabled", "?"), act=b.get("active", "?")
            ),
            f"      {path}",
        ]
        if a.streaming is None and a.busy:
            lines.append("      " + _("Wiedergabe nicht prüfbar (pw-dump fehlt)"))
        elif a.streaming:
            lines.append("      " + _("spielt gerade: {list}").format(list=", ".join(a.streaming)))
    elif a.kind == "block_autostart":
        lines = [
            _("[{st}] Tray-Autostart abschalten: {path}  ({why})").format(
                st=st, path=path, why=_reason(a.reason)
            )
        ]
    elif a.kind == "keep":
        what = path or a.unit or ""
        lines = [_("[bleibt] {path}  ({why})").format(path=what, why=_reason(a.reason))]
        lines += [f"      - {e}" for e in a.entries]
    elif a.kind == "stale_state":
        lines = [
            _("[Hinweis, harmlos] {path}  ({why}, {n} tote Einträge, bleiben)").format(
                path=path, why=_reason(a.reason), n=len(a.entries)
            )
        ]
        lines += [f"      - {e}" for e in a.entries]
    elif a.kind == "legacy_pending":
        lines = [_("[läuft weiter] {what}").format(what=_reason(a.reason))]
    elif a.kind == "restore_file":
        lines = [_("[{st}] zurückschreiben: {path}").format(st=st, path=path)]
    elif a.kind in ("enable_unit", "start_unit"):
        verb = "enable" if a.kind == "enable_unit" else "start"
        lines = [f"[{st}] systemctl --user {verb} {a.unit}"]
    elif a.kind == "daemon_reload":
        lines = [f"[{st}] systemctl --user daemon-reload"]
    elif a.kind == "stop_tray":
        lines = [
            _("[{st}] Tray beenden ({why}, Unit {unit})").format(st=st, why=_reason(a.reason), unit=a.unit)
        ]
    elif a.kind == "set_default":
        old, new = (*a.entries, "?", "?")[:2]
        lines = [_("[{st}] Standardausgang {old} → {new}").format(st=st, old=old, new=new)]
    elif a.kind == "remove_output":
        lines = [
            _("[{st}] Ausgang entfernen: {what}  ({why})").format(
                st=st, what=" ".join(a.entries[:2]), why=_reason(a.reason)
            )
        ]
        lines += [f"      {e}" for e in a.entries[2:]]
        if a.streaming:
            lines.append("      " + _("spielt gerade: {list}").format(list=", ".join(a.streaming)))
    elif a.kind == "unload_module":
        lines = [
            _("[{st}] entladen: {what}  ({why})").format(
                st=st, what=" ".join(a.entries[:2]), why=_reason(a.reason)
            )
        ]
        lines += [f"      {e}" for e in a.entries[2:]]
        if a.streaming is None and a.busy:
            lines.append("      " + _("Wiedergabe nicht prüfbar (pw-dump fehlt)"))
        elif a.streaming:
            lines.append("      " + _("spielt gerade: {list}").format(list=", ".join(a.streaming)))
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
    "install_also",
    "linger_state",
    "load_manifest",
    "owns_file",
    "owns_unit",
    "unit_restore_problems",
    "plan_restore",
    "plan_uninstall",
    "refuse_root",
    "streaming_outputs",
    "to_json",
    "unit_state",
    "validate_entry",
]
