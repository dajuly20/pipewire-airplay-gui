"""Welche Tray-Variante? (ADR-0004 Abschnitt 2)

:func:`choose_variant` ist rein (getestet). :func:`probe` prüft das System (gi wird erst dort geladen).

1. **A** (XApp-Statussymbol + eigenes Popup): Cinnamon **und** typelib XApp **und** ``any_monitors()``.
2. **B** (AppIndicator-Textmenü): typelib AyatanaAppIndicator3/AppIndicator3 **und** ein StatusNotifier-Host.
3. **window**: kein Tray-Bereich → Fenster öffnen.

``PIPEWIRE_AIRPLAY_GUI_TRAY=a|b|window`` erzwingt eine Variante, soweit die Bibliothek dafür da ist.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Variant = Literal["a", "b", "window"]
ENV_FORCE = "PIPEWIRE_AIRPLAY_GUI_TRAY"
SNI_WATCHER = "org.kde.StatusNotifierWatcher"
SNI_PATH = "/StatusNotifierWatcher"


@dataclass(frozen=True, slots=True)
class Probe:
    desktop: str = ""
    forced: str | None = None
    xapp: bool = False
    xapp_monitors: bool = False
    indicator: bool = False
    sni_host: bool = False


def is_cinnamon(desktop: str) -> bool:
    return any(p.strip().casefold() in ("x-cinnamon", "cinnamon") for p in desktop.split(":"))


def choose_variant(p: Probe) -> Variant:
    forced = (p.forced or "").strip().casefold()
    if forced == "window":
        return "window"
    if forced == "a" and p.xapp:
        return "a"
    if forced == "b" and p.indicator:
        return "b"
    if is_cinnamon(p.desktop) and p.xapp and p.xapp_monitors:
        return "a"
    if p.indicator and p.sni_host:
        return "b"
    return "window"


def _xapp() -> tuple[bool, bool]:
    try:
        import gi

        gi.require_version("XApp", "1.0")
        from gi.repository import XApp
    except (ImportError, ValueError):
        return False, False
    try:
        return True, bool(XApp.StatusIcon.any_monitors())
    except Exception:  # noqa: BLE001 - ältere XApp ohne any_monitors
        return True, False


def indicator_module() -> object | None:
    """AyatanaAppIndicator3, sonst AppIndicator3, sonst None."""
    import gi

    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            module = __import__("gi.repository", fromlist=[name])
            found: object = getattr(module, name)
            return found
        except (ImportError, ValueError, AttributeError):
            continue
    return None


def _sni_host() -> bool:
    """Hat der Session-Bus einen StatusNotifier-Watcher mit registriertem Host? (kurzer Aufruf, 1 s)"""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        res = bus.call_sync(
            SNI_WATCHER,
            SNI_PATH,
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", (SNI_WATCHER, "IsStatusNotifierHostRegistered")),
            GLib.VariantType.new("(v)"),
            Gio.DBusCallFlags.NONE,
            1000,
            None,
        )
        return bool(res.unpack()[0])
    except Exception:  # noqa: BLE001 - kein Watcher, kein Bus: kein Host
        return False


def probe(env: Mapping[str, str]) -> Probe:
    xapp, monitors = _xapp()
    return Probe(
        desktop=env.get("XDG_CURRENT_DESKTOP", ""),
        forced=env.get(ENV_FORCE) or None,
        xapp=xapp,
        xapp_monitors=monitors,
        indicator=indicator_module() is not None,
        sni_host=_sni_host(),
    )
