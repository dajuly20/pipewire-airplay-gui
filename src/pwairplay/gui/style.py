"""Aussehen nach Mockup „Konzept 2.0“ (Canvas, Seiten V2-Ziele/-Diagnose/-Programme/-Regeln/-Tray):
Farbpalette hell/dunkel, CSS für Fenster und Popup, SVG-Symbole aus dem Mockup, runde Zustandspunkte.

Farben stehen nur hier. Jeder Zustand ist zusätzlich als Text da (nie nur Farbe, ADR-0004 §5).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gtk  # noqa: E402

ICON_DIR = Path(__file__).resolve().parent.parent / "data" / "icons"
LOGO_FILE = ICON_DIR / "pipewire-airplay-gui-logo.svg"

#: Palette aus dem Mockup (hell) und eine lesbare dunkle Entsprechung.
LIGHT: Mapping[str, str] = {
    "bg": "#f4f6f8",
    "card": "#ffffff",
    "border": "#d3dae0",
    "border2": "#b9c2cb",
    "line": "#eef1f4",
    "nav": "#e9edf0",
    "text": "#1c242c",
    "muted": "#4f5b67",
    "mono_fg": "#3f4a55",
    "faint": "#55616d",
    "accent": "#0b6b66",
    "accent_fg": "#ffffff",
    "accent_soft": "#e8f4f3",
    "info_bg": "#e4f2f0",
    "info_border": "#a9d6d1",
    "repair": "#0b5f5a",
    "live_row": "#f3faf8",
    "foot": "#f7f9fa",
    "head": "#2b3138",
    "head_fg": "#e8edf2",
    "events_bg": "#1f262d",
    "events_fg": "#d7dee5",
    "ok_fg": "#17643a",
    "ok_bg": "#d9f0e2",
    "fix_fg": "#0b5f5a",
    "fix_bg": "#e4f2f0",
    "bad_fg": "#a3301f",
    "bad_bg": "#f8e1dc",
    "idle_fg": "#47525d",
    "idle_bg": "#eceff2",
    "pause_fg": "#7a3a05",
    "pause_bg": "#fbeedd",
    "v_ok": "#eef8f2",
    "v_idle": "#f4f6f8",
    "v_bad": "#fbefe9",
    "v_warn": "#fdf5ea",
    "np_live_bg": "#eef8f2",
    "np_live_border": "#bfe3cd",
    "np_pause_bg": "#fdf5ea",
    "np_pause_border": "#efd2a8",
    "np_off_bg": "#f4f6f8",
    "np_off_border": "#d3dae0",
    "warn_box_bg": "#fdf5ea",
    "warn_box_border": "#efd2a8",
    "popup_bg": "#fbfbfc",
    "popup_border": "#c9d0d7",
    "outline": "#9aa6b2",
    "divider": "#e3e7eb",
    "halo": "#d5efe0",
}
DARK: Mapping[str, str] = {
    **LIGHT,
    "bg": "#1d2329",
    "card": "#262d34",
    "border": "#3a434c",
    "border2": "#4a545e",
    "line": "#2f373f",
    "nav": "#20272d",
    "text": "#e6ebf0",
    "muted": "#aab5c0",
    "mono_fg": "#c3ccd5",
    "faint": "#9aa6b2",
    "accent": "#2fa39b",
    "accent_soft": "#1f3a39",
    "info_bg": "#1f3a39",
    "info_border": "#2f6a65",
    "repair": "#7fd6cf",
    "live_row": "#20322d",
    "foot": "#22292f",
    "ok_fg": "#8fe0ae",
    "ok_bg": "#1f3a2a",
    "fix_fg": "#7fd6cf",
    "fix_bg": "#1f3a39",
    "bad_fg": "#f3a99c",
    "bad_bg": "#4a2620",
    "idle_fg": "#c3ccd5",
    "idle_bg": "#323a42",
    "pause_fg": "#f5c98f",
    "pause_bg": "#4a3720",
    "v_ok": "#1f3a2a",
    "v_idle": "#262d34",
    "v_bad": "#4a2620",
    "v_warn": "#4a3720",
    "np_live_bg": "#1f3a2a",
    "np_live_border": "#2f6a45",
    "np_pause_bg": "#4a3720",
    "np_pause_border": "#7a5a2a",
    "np_off_bg": "#262d34",
    "np_off_border": "#3a434c",
    "warn_box_bg": "#4a3720",
    "warn_box_border": "#7a5a2a",
    "popup_bg": "#262d34",
    "popup_border": "#3a434c",
    "outline": "#6b7783",
    "divider": "#3a434c",
    "halo": "#1f3a2a",
}

#: Punktfarben (Zustand) wie im Mockup.
DOT: Mapping[str, str] = {
    "live": "#1f8f4e",
    "pause": "#c27a1a",
    "ok": "#9aa6b2",
    "warn": "#d08a17",
    "bad": "#c0392b",
    "hidden": "#c3ccd5",
}

MONO = "'JetBrains Mono', 'DejaVu Sans Mono', monospace"

CSS_TEMPLATE = """
.pa-window, .pa-window .pa-page {{ background-color: {bg}; color: {text}; }}
.pa-headerbar {{ background-image: none; background-color: {head}; color: {head_fg}; border: none;
  box-shadow: none; min-height: 40px; padding: 0 8px; }}
.pa-headerbar label {{ color: {head_fg}; font-weight: 600; font-size: 13px; }}
.pa-headerbar button {{ color: {head_fg}; }}
.pa-nav {{ background-color: {nav}; border-right: 1px solid {border}; padding: 14px 10px; }}
.pa-nav-btn {{ background-image: none; background-color: transparent; border: none; box-shadow: none;
  min-height: 40px; padding: 0 12px; border-radius: 8px; color: {text}; font-size: 14px; }}
.pa-nav-btn label {{ color: {text}; }}
.pa-nav-btn:hover {{ background-color: alpha({card}, 0.6); }}
.pa-nav-active, .pa-nav-active:hover {{ background-color: {card}; }}
.pa-nav-active label {{ color: {accent}; font-weight: 600; }}
.pa-nav-info {{ font-family: {font}; font-size: 11px; color: {faint}; padding: 0 12px; }}
.pa-h1 {{ font-size: 22px; font-weight: 600; color: {text}; }}
.pa-h2 {{ font-size: 15px; font-weight: 600; color: {text}; }}
.pa-sub {{ font-size: 13px; color: {muted}; }}
.pa-small {{ font-size: 12px; color: {muted}; }}
.pa-btn {{ background-image: none; background-color: {card}; border: 1px solid {border2}; border-radius: 8px;
  min-height: 34px; padding: 0 14px; color: {text}; font-weight: 500; font-size: 13px; box-shadow: none; }}
.pa-btn label {{ color: {text}; }}
.pa-btn:disabled label {{ color: {faint}; }}
.pa-btn-primary {{ background-image: none; background-color: {accent}; border: none; border-radius: 8px;
  min-height: 34px; padding: 0 14px; font-weight: 500; font-size: 13px; box-shadow: none; }}
.pa-btn-primary label {{ color: {accent_fg}; }}
.pa-btn-primary:disabled {{ opacity: 0.45; }}
.pa-link {{ background-image: none; background-color: transparent; border: none; box-shadow: none; padding: 0 6px;
  min-height: 28px; }}
.pa-link label {{ color: {accent}; font-weight: 500; font-size: 13px; }}
.pa-infobox {{ background-color: {info_bg}; border: 1px solid {info_border}; border-radius: 8px; padding: 10px 14px; }}
.pa-infobox label {{ color: {text}; font-size: 13px; }}
.pa-infobox .pa-link label, .pa-cardfoot .pa-link label, .pa-warnbox .pa-link label {{ color: {accent}; }}
.pa-warnbox {{ background-color: {warn_box_bg}; border: 1px solid {warn_box_border}; border-radius: 8px;
  padding: 10px 14px; }}
.pa-warnbox label {{ color: {text}; font-size: 13px; }}
.pa-card {{ background-color: {card}; border: 1px solid {border}; border-radius: 8px; }}
.pa-pad {{ padding: 14px; }}
.pa-colhead {{ font-family: {font}; font-size: 11px; font-weight: 500; color: {faint}; }}
.pa-colhead-row {{ border-bottom: 1px solid {line}; padding: 6px 14px; }}
.pa-row {{ border-bottom: 1px solid {line}; padding: 4px 14px; min-height: 50px; background-color: {card}; }}
.pa-row-live {{ background-color: {live_row}; }}
.pa-row-hidden label {{ color: {faint}; }}
.pa-name {{ font-size: 14px; font-weight: 500; color: {text}; }}
.pa-state {{ font-size: 12px; color: {muted}; }}
.pa-addr {{ font-family: {font}; font-size: 12px; color: {mono_fg}; }}
.pa-repaired {{ font-family: {font}; font-size: 11px; color: {repair}; }}
.pa-mono {{ font-family: {font}; font-size: 12px; color: {mono_fg}; }}
.pa-dash {{ font-size: 12px; color: {faint}; }}
.pa-std {{ font-size: 12px; color: {accent}; font-weight: 600; }}
.pa-round {{ background-image: none; border-radius: 999px; min-width: 34px; min-height: 34px; padding: 0;
  box-shadow: none; }}
.pa-round-primary {{ background-color: {accent}; border: none; }}
.pa-round-outline {{ background-color: {card}; border: 1px solid {outline}; }}
.pa-star {{ background-image: none; background-color: transparent; border: none; box-shadow: none; padding: 4px;
  border-radius: 6px; }}
.pa-cardfoot {{ background-color: {foot}; border-top: 1px solid {line}; padding: 2px 10px; }}
.pa-cardfoot label {{ font-size: 13px; }}
.pa-diag-target {{ background-image: none; background-color: {card}; border: 1px solid {border}; border-radius: 8px;
  min-height: 40px; padding: 0 12px; box-shadow: none; }}
.pa-diag-target label {{ color: {text}; font-size: 13px; }}
.pa-diag-sel {{ background-color: {accent_soft}; border-color: {accent}; }}
.pa-diag-sel label {{ font-weight: 600; }}
.pa-step {{ border-bottom: 1px solid {line}; padding: 0 14px; min-height: 40px; }}
.pa-step-label {{ font-size: 13px; font-weight: 500; color: {text}; }}
.pa-ic {{ border-radius: 999px; min-width: 22px; min-height: 22px; font-weight: 600; font-size: 12px; }}
.pa-ic-ok {{ color: {ok_fg}; background-color: {ok_bg}; }}
.pa-ic-fix {{ color: {fix_fg}; background-color: {fix_bg}; }}
.pa-ic-bad {{ color: {bad_fg}; background-color: {bad_bg}; }}
.pa-ic-idle {{ color: {idle_fg}; background-color: {idle_bg}; }}
.pa-verdict {{ padding: 12px 14px; }}
.pa-verdict-ok {{ background-color: {v_ok}; }}
.pa-verdict-idle, .pa-verdict-info {{ background-color: {v_idle}; }}
.pa-verdict-bad {{ background-color: {v_bad}; }}
.pa-verdict-warn {{ background-color: {v_warn}; }}
.pa-verdict-title {{ font-size: 13px; font-weight: 600; color: {text}; }}
.pa-verdict-text {{ font-size: 13px; color: {mono_fg}; }}
.pa-tool {{ background-color: {card}; border: 1px solid {border}; border-radius: 8px; padding: 12px 14px; }}
.pa-tool-title {{ font-size: 14px; font-weight: 600; color: {text}; }}
.pa-events, .pa-events text {{ background-color: {events_bg}; color: {events_fg}; font-family: {font}; font-size: 12px; }}
.pa-events-frame {{ background-color: {events_bg}; border-radius: 8px; padding: 10px 14px; }}
.pa-seg {{ background-image: none; background-color: {card}; border: 1px solid {border2}; border-radius: 6px;
  min-height: 26px; padding: 0 10px; box-shadow: none; }}
.pa-seg label {{ font-size: 12px; color: {muted}; }}
.pa-seg-on {{ background-color: {accent}; border-color: {accent}; }}
.pa-seg-on label {{ color: {accent_fg}; }}
.pa-tag {{ background-color: {idle_bg}; border-radius: 99px; padding: 2px 4px 2px 10px; }}
.pa-tag label {{ font-family: {font}; font-size: 12px; color: {text}; }}
.pa-chip {{ font-family: {font}; font-size: 11px; font-weight: 500; border-radius: 99px; padding: 2px 8px; }}
.pa-chip-live {{ color: {ok_fg}; background-color: {ok_bg}; }}
.pa-chip-pause {{ color: {pause_fg}; background-color: {pause_bg}; }}
.pa-chip-idle {{ color: {idle_fg}; background-color: {idle_bg}; }}
.pa-chip-warn {{ color: {pause_fg}; background-color: {pause_bg}; }}
.pa-chip-bad {{ color: {bad_fg}; background-color: {bad_bg}; }}
.pa-popup {{ background-color: {popup_bg}; border: 1px solid {popup_border}; border-radius: 10px; }}
.pa-popup label {{ color: {text}; }}
.pa-popup-title {{ font-size: 15px; font-weight: 600; }}
.pa-np {{ border-radius: 8px; padding: 10px 12px; border: 1px solid {np_off_border}; background-color: {np_off_bg}; }}
.pa-np-live {{ background-color: {np_live_bg}; border-color: {np_live_border}; }}
.pa-np-pause, .pa-np-warn {{ background-color: {np_pause_bg}; border-color: {np_pause_border}; }}
.pa-np-bad {{ background-color: {v_bad}; border-color: {bad_bg}; }}
.pa-np-label {{ font-family: {font}; font-size: 11px; font-weight: 500; }}
.pa-np-label-live {{ color: {ok_fg}; }}
.pa-np-label-pause, .pa-np-label-warn {{ color: {pause_fg}; }}
.pa-np-label-off {{ color: {idle_fg}; }}
.pa-np-label-bad {{ color: {bad_fg}; }}
.pa-np-title {{ font-size: 14px; font-weight: 600; }}
.pa-pill {{ background-image: none; background-color: {card}; border: 1px solid {outline}; border-radius: 99px;
  min-height: 38px; padding: 0 12px; box-shadow: none; }}
.pa-pill label {{ color: {text}; font-weight: 500; }}
.pa-item {{ background-image: none; background-color: transparent; border: none; box-shadow: none; border-radius: 8px;
  min-height: 44px; padding: 4px 10px; }}
.pa-item-active {{ background-color: {accent_soft}; }}
.pa-popup-foot {{ border-top: 1px solid {divider}; padding: 4px 8px 6px; }}
"""


_DARK_NAME_RE = re.compile(r"(?:[-_]dark(?:er)?$|:dark$)", re.IGNORECASE)


def is_dark_name(theme_name: str) -> bool:
    """„Mint-Y-Dark“, „Adwaita:dark“, „Yaru-dark“ → dunkel; „Mint-Y“, „Darkroom-light“ → hell."""
    return bool(_DARK_NAME_RE.search(theme_name.strip()))


def is_dark() -> bool:
    settings = Gtk.Settings.get_default()
    if settings is None:
        return False
    if settings.props.gtk_application_prefer_dark_theme:
        return True
    return is_dark_name(str(settings.props.gtk_theme_name or ""))


def palette() -> Mapping[str, str]:
    return DARK if is_dark() else LIGHT


def css(dark: bool) -> str:
    return CSS_TEMPLATE.format(**{**(DARK if dark else LIGHT), "font": MONO})


def text_color() -> str:
    return palette()["text"]


_PROVIDER: list[Any] = []


def _load() -> None:
    screen = Gdk.Screen.get_default()
    if screen is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(css(is_dark()).encode("utf-8"))
    for old in _PROVIDER:
        Gtk.StyleContext.remove_provider_for_screen(screen, old)
    _PROVIDER[:] = [provider]
    Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def install_css() -> None:
    """CSS einmal je Bildschirm laden (Klassen ``pa-*``) und bei Theme-Wechsel (hell/dunkel) austauschen."""
    if _PROVIDER or Gdk.Screen.get_default() is None:
        return
    _load()
    settings = Gtk.Settings.get_default()
    if settings is not None:
        settings.connect("notify::gtk-theme-name", lambda *_a: _load())
        settings.connect("notify::gtk-application-prefer-dark-theme", lambda *_a: _load())


def add(widget: Any, *classes: str) -> Any:
    ctx = widget.get_style_context()
    for c in classes:
        ctx.add_class(c)
    return widget


def set_classes(widget: Any, prefix: str, active: str) -> None:
    """Alle Klassen ``prefix*`` entfernen und ``prefix+active`` setzen."""
    ctx = widget.get_style_context()
    for c in ctx.list_classes():
        if c.startswith(prefix):
            ctx.remove_class(c)
    ctx.add_class(prefix + active)


# ---------------------------------------------------------------- SVG-Symbole aus dem Mockup

SVG_PAUSE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#ffffff">'
    '<rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>'
)
SVG_PLAY = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#ffffff">'
    '<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5z"/></svg>'
)
SVG_DISCONNECT = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{c}" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M9 17H7A5 5 0 0 1 7 7"/>'
    '<path d="M15 7h2a5 5 0 0 1 4 8"/><path d="M8 12h4"/><path d="m2 2 20 20"/></svg>'
)
SVG_STAR = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{fill}" stroke="#55616d" '
    'stroke-width="2" stroke-linejoin="round"><path d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z"/></svg>'
)
SVG_WRENCH = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#0b6b66" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0'
    'l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>'
)
SVG_WARN = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#c27a1a" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3'
    'L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>'
)


def svg_image(svg: str, size: int) -> Any:
    """Gtk.Image aus SVG-Text (über GdkPixbuf, ohne Datei)."""
    loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
    loader.set_size(size, size)
    loader.write(svg.encode("utf-8"))
    loader.close()
    return Gtk.Image.new_from_pixbuf(loader.get_pixbuf())


def logo_image(size: int, color: str | None = None) -> Any:
    try:
        svg = LOGO_FILE.read_text(encoding="utf-8")
    except OSError:
        return Gtk.Image.new_from_icon_name("audio-speakers-symbolic", Gtk.IconSize.MENU)
    if color:
        svg = svg.replace("#0b6b66", color)
    return svg_image(svg, size)


class Dot(Gtk.DrawingArea):  # type: ignore[misc]
    """Runder Zustandspunkt (Farbe je Zustand, bei „streamt“ mit hellem Ring wie im Mockup)."""

    def __init__(self, size: int = 12) -> None:
        super().__init__()
        self._size = size
        self._kind = "ok"
        self.set_size_request(size + 8, size + 8)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._draw)

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self.queue_draw()

    @property
    def kind(self) -> str:
        return self._kind

    def _draw(self, _w: Any, cr: Any) -> bool:
        w, h = self.get_allocated_width(), self.get_allocated_height()
        cx, cy, r = w / 2, h / 2, self._size / 2
        if self._kind == "live":
            _rgb(cr, palette()["halo"])
            cr.arc(cx, cy, r + 4, 0, 6.2832)
            cr.fill()
        _rgb(cr, DOT.get(self._kind, DOT["ok"]))
        cr.arc(cx, cy, r, 0, 6.2832)
        cr.fill()
        return False


def _rgb(cr: Any, hex_color: str) -> None:
    v = hex_color.lstrip("#")
    cr.set_source_rgb(int(v[0:2], 16) / 255, int(v[2:4], 16) / 255, int(v[4:6], 16) / 255)
