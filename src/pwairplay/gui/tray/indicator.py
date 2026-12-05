"""Variante B: AyatanaAppIndicator3 (Rückfall AppIndicator3) mit Textmenü (ADR-0004 Abschnitt 4).

Kein Lauter/Leiser im Menü; Mausrad = Lautstärke ±5 % mit Deckel 100 % (wo der Host das Ereignis liefert).
Das Menü wird nur neu gebaut, wenn sich der Inhalt ändert (sonst klappt es in KDE zu).
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk  # noqa: E402

from pwairplay.gui import icons  # noqa: E402
from pwairplay.gui.tray import TrayActions  # noqa: E402
from pwairplay.gui.tray.menu import build_menu  # noqa: E402
from pwairplay.gui.tray.select import indicator_module  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.tray import APP_ID, IconState, MenuModel  # noqa: E402


class IndicatorTray:
    def __init__(self, actions: TrayActions) -> None:
        mod: Any = indicator_module()
        if mod is None:
            raise RuntimeError("AppIndicator fehlt")
        self._actions = actions
        self._model: MenuModel | None = None
        self._menu: Any = None
        self.ind: Any = mod.Indicator.new(
            APP_ID, icons.icon_name(IconState.IDLE), mod.IndicatorCategory.HARDWARE
        )
        icon_dir = icons.own_icon_dir()
        if icon_dir is not None:
            self.ind.set_icon_theme_path(str(icon_dir))
        self.ind.set_title(_("PipeWire AirPlay"))
        self.ind.set_status(mod.IndicatorStatus.ACTIVE)
        self.ind.connect("scroll-event", self._on_scroll)

    def _on_scroll(self, _ind: Any, delta: int, direction: Any) -> None:
        if direction == Gdk.ScrollDirection.UP:
            self._actions.scroll_volume(max(1, abs(int(delta)) or 1))
        elif direction == Gdk.ScrollDirection.DOWN:
            self._actions.scroll_volume(-max(1, abs(int(delta)) or 1))

    def update(self, model: MenuModel, popup: object = None) -> None:
        self.ind.set_icon_full(icons.icon_name(model.icon), model.tooltip)
        self.ind.set_title(model.tooltip)
        if model == self._model:
            return
        self._model = model
        menu = build_menu(model, self._actions, mnemonic=True)
        self.ind.set_menu(menu)
        self.ind.set_secondary_activate_target(menu.status_item)
        self._menu = menu  # Referenz halten

    def invalidate(self) -> None:
        self._model = None

    def destroy(self) -> None:
        mod: Any = indicator_module()
        if mod is not None:
            self.ind.set_status(mod.IndicatorStatus.PASSIVE)
