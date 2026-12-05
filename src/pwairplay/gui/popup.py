"""Steuerfeld (Popup von Variante A und oberer Teil des Statusfensters), ADR-0004 Abschnitt 3.

Inhalt: „Jetzt läuft“, Knöpfe Play/Pause und Trennen nebeneinander, Lautstärkeregler bis 100 % (Deckel),
Ziele als Auswahl (gewählt = System-Standardausgang), unten „Neu einlesen“ und „Status anzeigen …“.
Fremde Texte nur über ``set_text`` (nie Markup).
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from pwairplay.gui.tray import TrayActions  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.tray import ICON_EJECT, ICON_INFO, ICON_REFRESH, MenuModel, OutputEntry  # noqa: E402

VOLUME_DEBOUNCE_MS = 150
#: Klick aufs Symbol kurz nach dem Schließen durch Fokusverlust soll das Popup nicht gleich wieder öffnen.
REOPEN_GUARD_US = 300_000


def _button(label: str, icon: str) -> Any:
    b = Gtk.Button(label=label)
    b.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
    b.set_always_show_image(True)
    return b


class ControlPanel(Gtk.Box):  # type: ignore[misc]
    def __init__(self, actions: TrayActions, *, with_footer: bool = True) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_border_width(12)
        self._actions = actions
        self._model: MenuModel | None = None
        self._outputs: tuple[OutputEntry, ...] | None = None
        self._updating = False
        self._volume_source = 0

        self.header = Gtk.Label(xalign=0)
        self.header.set_line_wrap(True)
        self.header.set_max_width_chars(44)
        self.header.get_style_context().add_class("dim-label")
        self.pack_start(self.header, False, False, 0)

        self.problems = Gtk.Label(xalign=0)
        self.problems.set_line_wrap(True)
        self.problems.set_max_width_chars(44)
        self.pack_start(self.problems, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        self.play = _button(_("Pause"), "media-playback-pause-symbolic")
        self.play.connect("clicked", self._on_play)
        self.disc = _button(_("Trennen"), ICON_EJECT)
        self.disc.connect("clicked", lambda _b: actions.disconnect())
        row.pack_start(self.play, True, True, 0)
        row.pack_start(self.disc, True, True, 0)
        self.pack_start(row, False, False, 0)

        vol = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        vol_icon = Gtk.Image.new_from_icon_name("audio-volume-medium-symbolic", Gtk.IconSize.BUTTON)
        vol.pack_start(vol_icon, False, False, 0)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        self.scale.set_draw_value(True)
        self.scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale.set_digits(0)
        self.scale.set_hexpand(True)
        self.scale.connect("format-value", lambda _s, v: f"{round(v)} %")
        self.scale.connect("value-changed", self._on_volume)
        self.scale.get_accessible().set_name(_("Lautstärke"))
        vol.pack_start(self.scale, True, True, 0)
        self.pack_start(vol, False, False, 0)

        out_label = Gtk.Label(label=_("Ausgang"), xalign=0)
        out_label.get_style_context().add_class("dim-label")
        self.pack_start(out_label, False, False, 0)
        self.out_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.pack_start(self.out_box, False, False, 0)

        if with_footer:
            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
            again = _button(_("Neu einlesen"), ICON_REFRESH)
            again.connect("clicked", lambda _b: actions.reapply())
            status = _button(_("Status anzeigen …"), ICON_INFO)
            status.connect("clicked", lambda _b: actions.show_status())
            foot.pack_start(again, True, True, 0)
            foot.pack_start(status, True, True, 0)
            self.pack_start(foot, False, False, 0)

    def _on_play(self, _b: Any) -> None:
        if self._model is not None and self._model.play_bus is not None:
            self._actions.play_pause(self._model.play_bus)

    def _on_volume(self, scale: Any) -> None:
        if self._updating or self._model is None or self._model.volume_node is None:
            return
        if self._volume_source:
            GLib.source_remove(self._volume_source)
        node = self._model.volume_node
        value = scale.get_value() / 100.0

        def fire() -> bool:
            self._volume_source = 0
            self._actions.set_volume(node, value)
            return False

        self._volume_source = GLib.timeout_add(VOLUME_DEBOUNCE_MS, fire)

    def invalidate(self) -> None:
        """Auswahl beim nächsten ``update`` neu aufbauen (nach einem Fehler steht sonst das falsche Radio)."""
        self._outputs = None

    def update(self, model: MenuModel) -> None:
        self._model = model
        self._updating = True
        try:
            self.header.set_text(model.header)
            self.problems.set_text("\n".join("⚠ " + p for p in model.problems))
            self.problems.set_visible(bool(model.problems))
            self.play.set_label(model.play_label)
            self.play.set_image(Gtk.Image.new_from_icon_name(model.play_icon, Gtk.IconSize.BUTTON))
            self.play.set_sensitive(model.play_sensitive)
            self.disc.set_sensitive(model.disconnect_sensitive)
            self.scale.set_sensitive(model.volume is not None)
            if model.volume is not None and not self._volume_source:
                self.scale.set_value(round(model.volume * 100))
            if model.outputs != self._outputs:
                self._outputs = model.outputs
                self._rebuild_outputs(model.outputs)
        finally:
            self._updating = False

    def _rebuild_outputs(self, outputs: tuple[OutputEntry, ...]) -> None:
        for child in self.out_box.get_children():
            self.out_box.remove(child)
        group: Any = None
        if outputs and not any(e.active for e in outputs):
            group = Gtk.RadioButton()  # unsichtbarer Platzhalter: kein Ziel ist Standardausgang
            self._placeholder = group
        for entry in outputs:
            rb = Gtk.RadioButton.new_with_label_from_widget(group, entry.label)
            if group is None:
                group = rb
            rb.set_active(entry.active)
            rb.set_sensitive(entry.sensitive)
            rb.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            key = entry.key

            def toggled(w: Any, key: str = key) -> None:
                if w.get_active() and not self._updating:
                    self._actions.select_output(key)

            rb.connect("toggled", toggled)
            self.out_box.pack_start(rb, False, False, 0)
        self.out_box.show_all()


class PopupWindow(Gtk.Window):  # type: ignore[misc]
    """Kleines Fenster ohne Rahmen nahe dem Symbol; schließt bei Fokusverlust und Esc."""

    def __init__(self, actions: TrayActions) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.set_title(_("PipeWire AirPlay"))
        self.panel = ControlPanel(actions)
        frame = Gtk.Frame()
        frame.add(self.panel)
        self.add(frame)
        self._hidden_at = 0
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("key-press-event", self._on_key)
        self.connect("delete-event", lambda *_a: self.hide() or True)

    def _on_focus_out(self, *_a: Any) -> bool:
        if self.get_visible():
            self.hide()
            self._hidden_at = GLib.get_monotonic_time()
        return False

    def _on_key(self, _w: Any, event: Any) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        return False

    def update(self, model: MenuModel) -> None:
        self.panel.update(model)

    def invalidate(self) -> None:
        self.panel.invalidate()

    def toggle(self, x: int, y: int, position: int, time: int) -> None:
        if self.get_visible():
            self.hide()
            return
        if GLib.get_monotonic_time() - self._hidden_at < REOPEN_GUARD_US:
            return
        self.show_all()
        self.panel.problems.set_visible(bool(self.panel.problems.get_text()))
        _min, nat = self.get_preferred_size()
        w, h = nat.width, nat.height
        px, py = place(x, y, w, h, position, self._workarea(x, y))
        self.move(px, py)
        self.present_with_time(time)

    def _workarea(self, x: int, y: int) -> tuple[int, int, int, int]:
        display = Gdk.Display.get_default()
        mon = display.get_monitor_at_point(x, y) if display is not None else None
        if mon is None:
            return (0, 0, 1 << 15, 1 << 15)
        r = mon.get_workarea()
        return (r.x, r.y, r.width, r.height)


def place(x: int, y: int, w: int, h: int, position: int, area: tuple[int, int, int, int]) -> tuple[int, int]:
    """Lage des Popups: Panel unten → darüber, oben → darunter, links → rechts daneben, rechts → links daneben;
    immer ganz im Arbeitsbereich. ``position`` = Gtk.PositionType des Panels (0 links, 1 rechts, 2 oben, 3 unten)."""
    ax, ay, aw, ah = area
    if position == 3:  # unten
        px, py = x - w // 2, y - h
    elif position == 2:  # oben
        px, py = x - w // 2, y
    elif position == 0:  # links
        px, py = x, y - h // 2
    elif position == 1:  # rechts
        px, py = x - w, y - h // 2
    else:
        px, py = x - w // 2, y - h
    px = max(ax, min(px, ax + aw - w))
    py = max(ay, min(py, ay + ah - h))
    return px, py
