"""``airplayctl check``: Voraussetzungen, Altlast, Suchdienst, Firewall – **nur lesend** (ADR-0002 Abschnitt 4).

Exit 0, wenn alle Pflicht-Voraussetzungen erfüllt sind (Altlast, fehlender Dienst und Firewall sind nur Hinweise),
sonst 1.

JSON (``airplayctl check --json``, ``schema_version`` 1): ``ok`` (bool), ``items`` (Liste von ``{key, label,
status, detail, required}``; ``status``: ``ok`` | ``missing`` | ``warning`` | ``info`` | ``unknown``),
``legacy`` (``{main_discover, files, units}``), ``discover`` (``{unit_file, load_state, active_state,
unit_file_state, pid, transition, config, config_hash}``), ``hints`` (Texte).
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pwairplay.errors import PwairplayError
from pwairplay.i18n import _
from pwairplay.services import discover as _disc
from pwairplay.services import uninstall as un
from pwairplay.services.apply import files_for, read_graph, unit_info
from pwairplay.services.discover import DISCOVER_UNIT, config_hash
from pwairplay.system.ops import run_sync

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

SCHEMA_VERSION = 1
MIN_PIPEWIRE = (1, 0)
COMMANDS = ("pipewire", "pw-dump", "wpctl", "pactl", "systemctl")
AVAHI_TIMEOUT_S = 3.0


@dataclass
class CheckItem:
    key: str
    label: str
    status: str  # ok | missing | warning | info | unknown
    detail: str = ""
    required: bool = True

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "status": self.status,
            "detail": self.detail,
            "required": self.required,
        }


@dataclass
class CheckReport:
    items: list[CheckItem] = field(default_factory=list)
    legacy: dict[str, Any] = field(default_factory=dict)
    discover: dict[str, Any] = field(default_factory=dict)
    hints: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.required and i.status != "ok" for i in self.items)

    def missing(self) -> list[CheckItem]:
        return [i for i in self.items if i.required and i.status != "ok"]


def parse_version(text: str | None) -> tuple[int, ...] | None:
    if not text:
        return None
    m = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(g) for g in m.groups() if g is not None) if m else None


def raop_modules(fs_root: Path) -> dict[str, str | None]:
    """Pfade von raop-discover/raop-sink (Debian: /usr/lib/<triplet>/, Fedora: /usr/lib64/, Arch: /usr/lib/)."""
    out: dict[str, str | None] = {}
    for mod in ("raop-discover", "raop-sink"):
        name = f"libpipewire-module-{mod}.so"
        hits = sorted(
            {
                *fs_root.glob(f"usr/lib*/pipewire-0.3/{name}"),
                *fs_root.glob(f"usr/lib/*/pipewire-0.3/{name}"),
            }
        )
        out[mod] = str(hits[0]) if hits else None
    return out


def ufw_enabled(fs_root: Path) -> bool | None:
    try:
        text = (fs_root / "etc" / "ufw" / "ufw.conf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r"^\s*ENABLED\s*=\s*(\w+)", text, re.M)
    return None if m is None else m.group(1).lower() == "yes"


_GIR_DIRS = ("usr/lib/girepository-1.0", "usr/lib64/girepository-1.0", "usr/lib/*/girepository-1.0")


def typelib(fs_root: Path, name: str) -> str | None:
    """Pfad der typelib ``name`` (z. B. ``Gtk-3.0``) oder None – nur Dateien prüfen, gi wird nicht geladen."""
    for pattern in _GIR_DIRS:
        for d in sorted(fs_root.glob(pattern)):
            f = d / f"{name}.typelib"
            if f.is_file():
                return str(f)
    return None


#: Paketbefehle je Distributionsfamilie (Namen belegt in packaging/README.md, Container 06.12.2026).
INSTALL_COMMANDS: dict[str, str] = {
    "debian": "sudo apt install pipx python3-gi python3-yaml gir1.2-glib-2.0 avahi-daemon pulseaudio-utils "
    "pipewire-bin libpipewire-0.3-modules wireplumber",
    "fedora": "sudo dnf install python3-gobject python3-pyyaml pipewire pipewire-libs pipewire-utils "
    "pulseaudio-utils wireplumber avahi avahi-tools",
    "arch": "sudo pacman -S --needed python-gobject python-yaml pipewire pipewire-zeroconf libpulse wireplumber "
    "avahi",
    "opensuse": "sudo zypper install python3-gobject python3-PyYAML pipewire pipewire-modules-0_3 pipewire-tools "
    "pulseaudio-utils wireplumber avahi avahi-utils",
}
FAMILY_LABELS = {
    "debian": "Mint/Ubuntu/Debian",
    "fedora": "Fedora",
    "arch": "Arch/Manjaro",
    "opensuse": "openSUSE",
}
#: Tray-Typelibs je Familie: (GTK 3, XApp, AppIndicator)
TRAY_PACKAGES: dict[str, tuple[str, str, str]] = {
    "debian": ("gir1.2-gtk-3.0", "gir1.2-xapp-1.0", "gir1.2-ayatanaappindicator3-0.1"),
    "fedora": ("gtk3", "xapps", "libayatana-appindicator-gtk3"),
    "arch": ("gtk3", "xapp", "libayatana-appindicator"),
    "opensuse": ("typelib-1_0-Gtk-3_0", "typelib-1_0-XApp-1_0", "typelib-1_0-AyatanaAppIndicator3-0_1"),
}
_INSTALL_VERB = {
    "debian": "sudo apt install",
    "fedora": "sudo dnf install",
    "arch": "sudo pacman -S",
    "opensuse": "sudo zypper install",
}


def os_family(fs_root: Path) -> str | None:
    """Distributionsfamilie aus ``/etc/os-release`` (``ID``, ``ID_LIKE``): debian | fedora | arch | opensuse."""
    text = ""
    for rel in ("etc/os-release", "usr/lib/os-release"):
        try:
            text = (fs_root / rel).read_text(encoding="utf-8", errors="replace")
            break
        except OSError:
            continue
    ids: list[str] = []
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in ("ID", "ID_LIKE"):
            ids += value.strip().strip("\"'").lower().split()
    for i in ids:
        if i in ("debian", "ubuntu", "linuxmint", "pop", "elementary", "raspbian"):
            return "debian"
        if i in ("fedora", "rhel", "centos", "nobara"):
            return "fedora"
        if i in ("arch", "archlinux", "manjaro", "endeavouros", "cachyos"):
            return "arch"
        if i.startswith("opensuse") or i in ("suse", "sles"):
            return "opensuse"
    return None


def install_hints(family: str | None) -> list[str]:
    """Paketbefehl für die erkannte Distribution, sonst alle bekannten."""
    fams = [family] if family in INSTALL_COMMANDS else list(INSTALL_COMMANDS)
    return [f"{FAMILY_LABELS[f]}: {INSTALL_COMMANDS[f]}" for f in fams if f is not None]


def run_check(
    ctx: SystemContext,
    *,
    fs_root: Path = Path("/"),
    geteuid: Callable[[], int] = os.geteuid,
    find_spec: Callable[[str], object | None] = importlib.util.find_spec,
) -> CheckReport:
    rep = CheckReport()
    add = rep.items.append

    add(
        CheckItem(
            "not_root",
            _("als normaler Benutzer"),
            "ok" if geteuid() != 0 else "missing",
            "" if geteuid() != 0 else _("bitte nicht als root/sudo ausführen"),
        )
    )

    graph = read_graph(ctx)
    if graph is None:
        add(CheckItem("pipewire", _("PipeWire läuft"), "missing", _("pw-dump liefert nichts")))
    else:
        ver = parse_version(graph.version)
        good = ver is not None and ver[:2] >= MIN_PIPEWIRE
        add(
            CheckItem(
                "pipewire",
                _("PipeWire läuft (≥ 1.0)"),
                "ok" if good else "missing",
                _("Version {v}").format(v=graph.version or "?"),
            )
        )

    mods = raop_modules(fs_root)
    missing_mods = [m for m, p in mods.items() if p is None]
    add(
        CheckItem(
            "raop_modules",
            _("AirPlay-Module (RAOP)"),
            "missing" if missing_mods else "ok",
            ", ".join(missing_mods) if missing_mods else (mods.get("raop-discover") or ""),
        )
    )

    try:
        anns = run_sync(
            ctx.avahi.browse_raop(timeout=AVAHI_TIMEOUT_S), ctx.loop, timeout=AVAHI_TIMEOUT_S + 10
        )
        add(
            CheckItem(
                "avahi",
                _("Avahi (Gerätesuche)"),
                "ok",
                _("{n} AirPlay-Meldungen").format(n=len(anns)),
            )
        )
    except PwairplayError as exc:
        add(CheckItem("avahi", _("Avahi (Gerätesuche)"), "missing", str(exc)[:200]))

    path = ctx.env.get("PATH")
    for cmd in COMMANDS:
        found = shutil.which(cmd, path=path)
        add(CheckItem(f"cmd_{cmd}", cmd, "ok" if found else "missing", found or ""))

    for mod in ("gi", "yaml"):
        try:
            spec = find_spec(mod)
        except (ImportError, ValueError):
            spec = None
        add(CheckItem(f"py_{mod}", f"Python: {mod}", "ok" if spec is not None else "missing"))

    # ---------------------------------------------------------- Tray (optional: airplayctl läuft auch ohne)
    family = os_family(fs_root)
    tray_pkgs = TRAY_PACKAGES.get(family or "debian", TRAY_PACKAGES["debian"])
    verb = _INSTALL_VERB.get(family or "debian", "sudo apt install")
    gtk = typelib(fs_root, "Gtk-3.0")
    xapp = typelib(fs_root, "XApp-1.0")
    ind = typelib(fs_root, "AyatanaAppIndicator3-0.1") or typelib(fs_root, "AppIndicator3-0.1")
    for key, label, found, pkg in (
        ("gir_gtk", _("Tray: GTK 3 ({pkg})").format(pkg=tray_pkgs[0]), gtk, tray_pkgs[0]),
        ("gir_xapp", _("Tray A, Cinnamon: XApp ({pkg})").format(pkg=tray_pkgs[1]), xapp, tray_pkgs[1]),
        ("gir_indicator", _("Tray B: AppIndicator ({pkg})").format(pkg=tray_pkgs[2]), ind, tray_pkgs[2]),
    ):
        add(
            CheckItem(
                key,
                label,
                "ok" if found else "warning",
                found or _("fehlt (nur für den Tray)"),
                required=False,
            )
        )
        if not found:
            rep.hints.append(
                _("Für den Tray fehlt {pkg} (z. B. {verb} {pkg}); airplayctl geht auch ohne.").format(
                    pkg=pkg, verb=verb
                )
            )

    info = unit_info(ctx)
    try:
        res = run_sync(
            ctx.runner.run(["systemctl", "--user", "show", "-p", "Version"], timeout=10), ctx.loop, timeout=15
        )
        sd_ok = res.ok and "Version=" in res.stdout
        sd_detail = res.stdout.strip() if sd_ok else res.stderr.strip()[:200]
    except PwairplayError as exc:
        sd_ok, sd_detail = False, str(exc)[:200]
    add(CheckItem("systemd_user", _("systemd-Benutzerinstanz"), "ok" if sd_ok else "missing", sd_detail))

    # ---------------------------------------------------------- Suchdienst (Hinweis, keine Voraussetzung)
    files = files_for(ctx)
    conf = None
    transition = bool(files.dropin is not None and files.dropin.exists())
    active_conf = files.transition_conf if transition and files.transition_conf else files.discover_conf
    try:
        conf = active_conf.read_text(encoding="utf-8")
    except OSError:
        conf = None
    pkg_unit = _disc.package_unit(fs_root)
    rep.discover = {
        "unit_file": str(files.unit_file) if files.unit_file.exists() else None,
        "package_unit": str(pkg_unit) if pkg_unit is not None else None,
        "enabled": info.enabled,
        "masked": info.masked,
        "load_state": info.load_state,
        "active_state": info.active_state,
        "unit_file_state": info.unit_file_state,
        "pid": info.main_pid if info.active else None,
        "transition": transition,
        "config": str(active_conf) if conf is not None else None,
        "config_hash": config_hash(conf) if conf else None,
    }
    # R-10: „eingerichtet“ = Config + eingeschaltet (für den Benutzer oder global), nicht LoadState – die
    # Paket-Unit ist immer geladen.
    if info.active:
        state, detail = "ok", _("läuft, PID {pid}").format(pid=info.main_pid)
    elif info.masked:
        state, detail = (
            "info",
            _("für diesen Benutzer abgeschaltet (maskiert); einschalten: airplayctl install --yes"),
        )
    elif info.loaded and info.enabled and conf is not None:
        state, detail = "warning", _("eingerichtet, aber {state}").format(state=info.active_state)
    elif info.loaded and info.enabled:
        state, detail = (
            "info",
            _("eingeschaltet, richtet sich beim ersten Start selbst ein (jetzt starten: airplayctl ensure)"),
        )
    elif info.loaded:
        state, detail = "info", _("vorhanden, aber nicht eingeschaltet (airplayctl ensure)")
    elif pkg_unit is not None:
        state, detail = "info", _("aus dem Systempaket ({path}), Zustand nicht lesbar").format(path=pkg_unit)
    else:
        state, detail = "info", _("noch nicht eingerichtet (airplayctl install)")
    if transition:
        detail += " · " + _("Übergangs-Config (alte Einrichtung läuft noch)")
    add(
        CheckItem(
            "discover", _("Suchdienst {unit}").format(unit=DISCOVER_UNIT), state, detail, required=False
        )
    )

    # ---------------------------------------------------------- Altlast
    lay = un.Layout.from_ctx(ctx)
    legacy_files = [
        str(p) for p, cat, _r in lay.files() if cat == "legacy" and (p.exists() or p.is_symlink())
    ]
    legacy_units = [u for u, cat in lay.units() if cat == "legacy" and (lay.unit_dir / u).exists()]
    main = graph.has_main_discover if graph is not None else None
    rep.legacy = {"main_discover": main, "files": legacy_files, "units": legacy_units}
    if main or legacy_files or legacy_units:
        parts = []
        if main:
            parts.append(_("raop-discover im Haupt-PipeWire"))
        parts += legacy_files + legacy_units
        add(
            CheckItem(
                "legacy",
                _("alte Einrichtung (setup-airplay.sh)"),
                "warning",
                ", ".join(parts),
                required=False,
            )
        )
        if main:
            rep.hints.append(
                un.legacy_pending_text(un.linger_state(ctx))
                + " "
                + _(
                    "Bis dahin legt der eigene Suchdienst nur Ausgänge für Ziele an, die das alte Modul nicht "
                    "bedient (keine Duplikate)."
                )
            )
    else:
        add(CheckItem("legacy", _("alte Einrichtung (setup-airplay.sh)"), "ok", _("keine"), required=False))

    # ---------------------------------------------------------- Firewall
    ufw = ufw_enabled(fs_root)
    firewalld = (fs_root / "usr" / "sbin" / "firewalld").exists()
    if ufw:
        add(CheckItem("firewall", _("Firewall"), "warning", _("ufw ist aktiv"), required=False))
        rep.hints.append(
            _(
                "ufw ist aktiv: AirPlay (raop-sink) braucht eingehende UDP-Pakete für Zeit und Steuerung. Ob die "
                "Regeln stören, ist ohne root nicht lesbar. Falls Ausgänge stumm bleiben, z. B.: "
                "sudo ufw allow from 192.168.0.0/16 proto udp"
            )
        )
    elif firewalld:
        add(
            CheckItem(
                "firewall",
                _("Firewall"),
                "unknown",
                _("firewalld installiert, nicht geprüft"),
                required=False,
            )
        )
    else:
        add(
            CheckItem(
                "firewall",
                _("Firewall"),
                "ok",
                _("ufw aus") if ufw is False else _("keine erkannt"),
                required=False,
            )
        )

    if rep.missing():
        rep.hints += install_hints(family)
    return rep


def to_json(rep: CheckReport) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": rep.ok,
        "items": [i.to_json() for i in rep.items],
        "legacy": rep.legacy,
        "discover": rep.discover,
        "hints": list(rep.hints),
    }


_MARK = {"ok": "ok", "missing": "FEHLT", "warning": "Hinweis", "info": "–", "unknown": "?"}


def format_text(rep: CheckReport) -> str:
    lines = [_("Prüfung (nur lesend):")]
    for i in rep.items:
        mark = _(_MARK.get(i.status, i.status))
        detail = f"  ({i.detail})" if i.detail else ""
        lines.append(f"  {i.label:<44} {mark}{detail}")
    lines.append("")
    lines.append(_("Alles da.") if rep.ok else _("Es fehlt etwas (siehe FEHLT)."))
    for h in rep.hints:
        lines.append(_("Hinweis: {text}").format(text=h))
    return "\n".join(lines) + "\n"
