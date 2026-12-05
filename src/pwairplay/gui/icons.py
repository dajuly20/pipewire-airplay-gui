"""Tray-Symbole: eigene SVGs je Zustand (Form **und** Farbe, ADR-0004 Abschnitt 5), Rückfall Icon-Theme."""

from __future__ import annotations

from pathlib import Path

from pwairplay.monitor.tray import THEME_ICONS, IconState

ICON_DIR = Path(__file__).resolve().parent.parent / "data" / "icons"
PREFIX = "pipewire-airplay-gui-"


def own_icon_dir() -> Path | None:
    """Ordner mit den eigenen Symbolen, falls installiert (Paketdaten)."""
    return ICON_DIR if (ICON_DIR / f"{PREFIX}{IconState.IDLE.value}.svg").is_file() else None


def icon_name(state: IconState) -> str:
    """Name für AppIndicator (mit ``set_icon_theme_path(own_icon_dir())``) bzw. Theme-Rückfall."""
    return PREFIX + state.value if own_icon_dir() is not None else THEME_ICONS[state]


def icon_path_or_name(state: IconState) -> str:
    """Absoluter Pfad (XApp nimmt Pfade) bzw. Theme-Name als Rückfall."""
    d = own_icon_dir()
    if d is None:
        return THEME_ICONS[state]
    return str(d / f"{PREFIX}{state.value}.svg")
