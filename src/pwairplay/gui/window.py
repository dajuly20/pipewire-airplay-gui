"""Statusfenster: Text von ``airplayctl status``; ohne Tray-Bereich zusätzlich das Steuerfeld oben.

Das volle Fenster mit Ziele · Programme · Regeln · Diagnose (ADR-0004 Abschnitt 6) folgt; bis dahin ist dies
das Fenster, das „Status anzeigen …“, ein zweiter Programmstart und der Fall „kein Tray-Bereich“ öffnen.
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

from pwairplay.gui.popup import ControlPanel  # noqa: E402
from pwairplay.gui.tray import TrayActions  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.tray import MenuModel  # noqa: E402


class StatusWindow(Gtk.ApplicationWindow):  # type: ignore[misc]
    def __init__(self, app: Any, actions: TrayActions, *, with_controls: bool) -> None:
        super().__init__(application=app, title=_("PipeWire AirPlay – Status"))
        self.set_default_size(720, 520)
        self._actions = actions
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.panel: ControlPanel | None = None
        if with_controls:
            hint = Gtk.Label(
                label=_(
                    "Kein Tray-Bereich gefunden, deshalb dieses Fenster. "
                    "Für GNOME die Erweiterung „AppIndicator“ installieren."
                ),
                xalign=0,
            )
            hint.set_line_wrap(True)
            hint.set_margin_start(12)
            hint.set_margin_top(8)
            box.pack_start(hint, False, False, 0)
            self.panel = ControlPanel(actions, with_footer=False)
            box.pack_start(self.panel, False, False, 0)
            box.pack_start(Gtk.Separator(), False, False, 0)
        self.view = Gtk.TextView()
        self.view.set_editable(False)
        self.view.set_cursor_visible(False)
        self.view.set_monospace(True)
        self.view.set_left_margin(8)
        self.view.set_top_margin(8)
        self.view.get_accessible().set_name(_("Status"))
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.view)
        scroll.set_vexpand(True)
        box.pack_start(scroll, True, True, 0)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_border_width(8)
        again = Gtk.Button(label=_("Aktualisieren"))
        again.connect("clicked", lambda _b: self.load())
        reapply = Gtk.Button(label=_("Neu einlesen"))
        reapply.connect("clicked", lambda _b: actions.reapply())
        close = Gtk.Button(label=_("Schließen"))
        close.connect("clicked", lambda _b: self.close())
        buttons.pack_start(again, False, False, 0)
        buttons.pack_start(reapply, False, False, 0)
        buttons.pack_end(close, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self.add(box)
        self._loader: Any = None

    def set_loader(self, loader: Any) -> None:
        """``loader(callback)`` liest den Statustext und ruft ``callback(text)`` im Hauptloop auf."""
        self._loader = loader

    def load(self) -> None:
        self.set_text(_("Lese Status …"))
        if self._loader is not None:
            self._loader(self.set_text)

    def set_text(self, text: str) -> None:
        self.view.get_buffer().set_text(text)

    def update(self, model: MenuModel) -> None:
        if self.panel is not None:
            self.panel.update(model)

    def invalidate(self) -> None:
        if self.panel is not None:
            self.panel.invalidate()
