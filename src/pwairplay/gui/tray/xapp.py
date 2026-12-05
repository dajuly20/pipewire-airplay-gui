"""Variante A (Cinnamon): XApp.StatusIcon + eigenes Popup (ADR-0004 Abschnitt 3).

- Linksklick: Popup an der Klickposition (Panel-Lage beachtet).
- Rechtsklick: Textmenü (wie Variante B).
- Mausrad: Lautstärke ±5 % mit Deckel 100 %.
- Mittelklick: nichts (auf Cinnamon heißt Mittelklick bei Ton-Symbolen „stumm“).
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("XApp", "1.0")
from gi.repository import XApp  # noqa: E402

from pwairplay.gui import icons  # noqa: E402
from pwairplay.gui.popup import PopupWindow  # noqa: E402
from pwairplay.gui.tray import TrayActions  # noqa: E402
from pwairplay.gui.tray.menu import build_menu  # noqa: E402
from pwairplay.monitor.tray import APP_ID, IconState, MenuModel  # noqa: E402
from pwairplay.monitor.window import PopupModel  # noqa: E402


class XAppTray:
    def __init__(self, actions: TrayActions) -> None:
        self._actions = actions
        self._model: MenuModel | None = None
        self._menu: Any = None
        self.icon: Any = XApp.StatusIcon.new_with_name(APP_ID)
        self.icon.set_icon_name(icons.icon_path_or_name(IconState.IDLE))
        self.icon.set_tooltip_text("PipeWire AirPlay")
        self.popup = PopupWindow(actions)
        self.icon.connect("button-release-event", self._on_release)
        self.icon.connect("scroll-event", self._on_scroll)
        self.icon.connect("state-changed", self._on_state)
        self.icon.set_visible(True)

    def _on_release(self, _icon: Any, x: int, y: int, button: int, time: int, position: int) -> None:
        if button == 1:
            self._actions.refresh_now()
            self.popup.toggle(int(x), int(y), int(position), int(time))

    def _on_scroll(self, _icon: Any, delta: int, direction: Any, _time: int) -> None:
        steps = max(1, abs(int(delta)) or 1)
        if direction == XApp.ScrollDirection.UP:
            self._actions.scroll_volume(steps)
        elif direction == XApp.ScrollDirection.DOWN:
            self._actions.scroll_volume(-steps)

    def _on_state(self, _icon: Any, state: Any) -> None:
        if state == XApp.StatusIconState.NO_SUPPORT:
            self._actions.tray_lost()

    def update(self, model: MenuModel, popup: PopupModel | None = None) -> None:
        self.icon.set_icon_name(icons.icon_path_or_name(model.icon))  # bleibt die rote Note (Julian)
        self.icon.set_tooltip_text(model.tooltip)
        if popup is not None:
            self.popup.update(popup)
        if model == self._model:
            return
        self._model = model
        self._menu = build_menu(model, self._actions, mnemonic=False)
        self.icon.set_secondary_menu(self._menu)

    def invalidate(self) -> None:
        self._model = None
        self.popup.invalidate()

    def destroy(self) -> None:
        self.popup.destroy()
        self.icon.set_visible(False)
