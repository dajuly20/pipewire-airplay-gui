"""Großes Fenster (S2-10, ADR-0004 §6, Mockup „Konzept 2.0“): Kopfzeile, Ziele, Diagnose je Ziel.

Zeigt nur das :class:`~pwairplay.monitor.window.WindowModel`; alle Aktionen gehen an ``TrayActions``. Zeilen
werden je Ziel-ID wiederverwendet (aufgeklappte Diagnose und ein gerade gezogener Regler bleiben beim
Aktualisieren erhalten). Fremde Texte nur über ``set_text``/``set_tooltip_text``, nie Markup.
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
from pwairplay.monitor.tray import ICON_EJECT, ICON_REFRESH  # noqa: E402
from pwairplay.monitor.window import LEVEL_MARK, Check, Level, TargetRow, WindowModel  # noqa: E402

VOLUME_DEBOUNCE_MS = 150

#: Farben je Stufe, lesbar auf hellem und dunklem Theme; der Zustand steht immer auch als Text/Zeichen da.
CSS = b"""
.pa-ok { color: #2ec27e; }
.pa-info { opacity: 0.75; }
.pa-warn { color: #e5a50a; }
.pa-bad { color: #e01b24; }
.pa-dot { font-weight: bold; }
.pa-name { font-weight: bold; }
.pa-summary { font-weight: bold; font-size: larger; }
.pa-hidden { opacity: 0.55; }
.pa-row { padding: 8px 10px; }
"""
_CSS_DONE: list[bool] = []


def _css_once() -> None:
    screen = Gdk.Screen.get_default()
    if screen is None or _CSS_DONE:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _CSS_DONE.append(True)


def _level(widget: Any, level: str) -> None:
    ctx = widget.get_style_context()
    for lv in ("ok", "info", "warn", "bad"):
        ctx.remove_class(f"pa-{lv}")
    ctx.add_class(f"pa-{level}")


def _label(text: str = "", *, xalign: float = 0.0, wrap: bool = False, cls: str | None = None) -> Any:
    lab = Gtk.Label(xalign=xalign)
    lab.set_text(text)
    if wrap:
        lab.set_line_wrap(True)
        lab.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if cls:
        lab.get_style_context().add_class(cls)
    return lab


def _icon_button(label: str, icon: str) -> Any:
    b = Gtk.Button(label=label)
    b.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
    b.set_always_show_image(True)
    return b


def _mark(level: Level) -> str:
    return LEVEL_MARK[level]


def _check_line(c: Check) -> Any:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    mark = _label(_mark(c.level), cls="pa-dot")
    _level(mark, c.level)
    box.pack_start(mark, False, False, 0)
    box.pack_start(_label(c.text, wrap=True), True, True, 0)
    return box


class TargetRowWidget(Gtk.ListBoxRow):  # type: ignore[misc]
    """Eine Zeile „Ziel“: Punkt + Etikett, Name, Weg, Adresse, Standard, Lautstärke, Knöpfe, Häkchen, Diagnose."""

    def __init__(self, actions: TrayActions, row: TargetRow) -> None:
        super().__init__()
        self.set_activatable(False)
        self.set_selectable(False)
        self._actions = actions
        self._row = row
        self._play_bus: str | None = None
        self._updating = False
        self._volume_source = 0
        self._diag_key: tuple[object, ...] | None = None
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.get_style_context().add_class("pa-row")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.dot = _label(cls="pa-dot")
        self.state = _label()
        self.name = _label(cls="pa-name")
        self.name.set_ellipsize(Pango.EllipsizeMode.END)
        self.default = _label()
        self.shown = Gtk.CheckButton(label=_("anzeigen"))
        self.shown.connect("toggled", self._on_shown)
        self.spinner = Gtk.Spinner()
        self.spinner.set_no_show_all(True)
        top.pack_start(self.dot, False, False, 0)
        top.pack_start(self.state, False, False, 0)
        top.pack_start(self.name, True, True, 0)
        top.pack_start(self.default, False, False, 0)
        top.pack_end(self.shown, False, False, 0)
        top.pack_end(self.spinner, False, False, 0)
        box.pack_start(top, False, False, 0)

        self.detail = _label(wrap=True)
        self.detail.get_style_context().add_class("dim-label")
        box.pack_start(self.detail, False, False, 0)

        ctl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.make_default = Gtk.Button(label=_("als Standard"))
        self.make_default.connect("clicked", self._on_default)
        self.play = _icon_button(_("Pause"), "media-playback-pause-symbolic")
        self.play.connect("clicked", self._on_play)
        self.disc = _icon_button(_("Trennen"), ICON_EJECT)
        self.disc.connect("clicked", lambda _b: actions.disconnect())
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        self.scale.set_digits(0)
        self.scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale.set_size_request(180, -1)
        self.scale.connect("format-value", lambda _s, v: f"{round(v)} %")
        self.scale.connect("value-changed", self._on_volume)
        self.scale.get_accessible().set_name(_("Lautstärke"))
        ctl.pack_start(self.make_default, False, False, 0)
        ctl.pack_start(self.play, False, False, 0)
        ctl.pack_start(self.disc, False, False, 0)
        ctl.pack_end(self.scale, False, False, 0)
        box.pack_start(ctl, False, False, 0)

        self.expander = Gtk.Expander(label=_("Diagnose"))
        self.checks = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.checks.set_margin_start(12)
        self.expander.add(self.checks)
        box.pack_start(self.expander, False, False, 0)
        self.add(box)
        self.update(row)

    @property
    def row(self) -> TargetRow:
        return self._row

    def _on_shown(self, button: Any) -> None:
        if not self._updating:
            self._actions.set_target_shown(self._row.id, bool(button.get_active()))

    def _on_default(self, _b: Any) -> None:
        if self._row.sink_key:
            self._actions.select_output(self._row.sink_key)

    def _on_play(self, _b: Any) -> None:
        if self._play_bus:
            self._actions.play_pause(self._play_bus)

    def _on_volume(self, scale: Any) -> None:
        if self._updating or self._row.volume_node is None:
            return
        if self._volume_source:
            GLib.source_remove(self._volume_source)
        node, value = self._row.volume_node, scale.get_value() / 100.0

        def fire() -> bool:
            self._volume_source = 0
            self._actions.set_volume(node, value)
            return False

        self._volume_source = GLib.timeout_add(VOLUME_DEBOUNCE_MS, fire)

    def update(
        self, row: TargetRow, *, play_label: str = "", play_icon: str = "", play_bus: str | None = None
    ) -> None:
        self._row = row
        self._play_bus = play_bus
        self._updating = True
        try:
            self.dot.set_text(_mark(row.level))
            _level(self.dot, row.level)
            self.state.set_text(row.label_text)
            _level(self.state, row.level)
            self.name.set_text(row.name)
            self.name.set_tooltip_text(row.name)
            self.default.set_text(_("Standard") if row.is_default else "")
            self.detail.set_text(f"{row.route} · {row.address}")
            self.shown.set_active(row.shown)
            self.shown.set_sensitive(row.locked is None and not row.pending)
            if row.pending:
                self.shown.set_tooltip_text(_("Wird gespeichert und neu eingelesen …"))
                self.spinner.show()
                self.spinner.start()
            else:
                self.shown.set_tooltip_text(row.lock_tooltip or _("Abwählen: kein Ausgang für dieses Ziel"))
                self.spinner.stop()
                self.spinner.hide()
            self.make_default.set_visible(row.sink_key is not None and not row.is_default)
            self.play.set_visible(row.active)
            self.disc.set_visible(row.active)
            if row.active:
                self.play.set_label(play_label or _("Pause"))
                icon = play_icon or "media-playback-pause-symbolic"
                self.play.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
                self.play.set_sensitive(play_bus is not None)
            self.scale.set_visible(row.volume is not None)
            if row.volume is not None and not self._volume_source:
                self.scale.set_value(round(row.volume * 100))
            style = self.get_style_context()
            if row.shown:
                style.remove_class("pa-hidden")
            else:
                style.add_class("pa-hidden")
            key = (row.checks, row.guess, row.guess_level)
            if key != self._diag_key:  # Diagnose nur bei Änderung neu aufbauen
                self._diag_key = key
                for child in self.checks.get_children():
                    self.checks.remove(child)
                for c in row.checks:
                    self.checks.pack_start(_check_line(c), False, False, 0)
                guess = Check(row.guess_level, _("Vermutung: {text}").format(text=row.guess))
                self.checks.pack_start(_check_line(guess), False, False, 4)
                self.checks.show_all()
            bad = row.guess_level in ("warn", "bad")
            self.expander.set_label(_("Diagnose – {text}").format(text=row.guess) if bad else _("Diagnose"))
        finally:
            self._updating = False


class MainWindow(Gtk.ApplicationWindow):  # type: ignore[misc]
    def __init__(self, app: Any, actions: TrayActions, *, no_tray: bool) -> None:
        super().__init__(application=app, title=_("PipeWire AirPlay"))
        _css_once()
        self.set_default_size(760, 620)
        self._actions = actions
        self._rows: dict[str, TargetRowWidget] = {}
        self._hints_key: tuple[Check, ...] | None = None
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer.set_border_width(10)

        if no_tray:
            hint = _label(
                _(
                    "Kein Tray-Bereich gefunden, deshalb dieses Fenster. "
                    "Für GNOME die Erweiterung „AppIndicator“ installieren."
                ),
                wrap=True,
            )
            hint.get_style_context().add_class("dim-label")
            outer.pack_start(hint, False, False, 0)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.summary = _label(cls="pa-summary")
        self.service = _label()
        head.pack_start(self.summary, True, True, 0)
        head.pack_end(self.service, False, False, 0)
        outer.pack_start(head, False, False, 0)
        self.now = _label(wrap=True)
        self.now.get_style_context().add_class("dim-label")
        outer.pack_start(self.now, False, False, 0)

        self.hints = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        outer.pack_start(self.hints, False, False, 0)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.only_ma = Gtk.Button(label=_("Nur über Music Assistant"))
        self.only_ma.set_tooltip_text(
            _("Alle Direktwege ausblenden, nur Ziele über Music Assistant anzeigen")
        )
        self.only_ma.connect("clicked", lambda _b: actions.only_music_assistant())
        show_all = Gtk.Button(label=_("Alle anzeigen"))
        show_all.connect("clicked", lambda _b: actions.show_all_targets())
        again = _icon_button(_("Neu einlesen"), ICON_REFRESH)
        again.connect("clicked", lambda _b: actions.reapply())
        bar.pack_start(self.only_ma, False, False, 0)
        bar.pack_start(show_all, False, False, 0)
        bar.pack_end(again, False, False, 0)
        outer.pack_start(bar, False, False, 0)

        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list.set_placeholder(_label(_("Noch keine AirPlay-Ziele gefunden."), xalign=0.5))
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add(self.list)
        outer.pack_start(scroll, True, True, 0)

        self.report = Gtk.Expander(label=_("Bericht als Text (airplayctl status)"))
        self.view = Gtk.TextView()
        self.view.set_editable(False)
        self.view.set_monospace(True)
        rs = Gtk.ScrolledWindow()
        rs.set_min_content_height(200)
        rs.add(self.view)
        self.report.add(rs)
        self.report.connect("notify::expanded", self._on_report)
        outer.pack_start(self.report, False, False, 0)
        self.add(outer)
        self._loader: Any = None

    # -- Bericht als Text (nur auf Wunsch, läuft als Prozess über den Runner)
    def set_loader(self, loader: Any) -> None:
        self._loader = loader

    def _on_report(self, exp: Any, _p: Any) -> None:
        if exp.get_expanded() and self._loader is not None:
            self.view.get_buffer().set_text(_("Lese Status …"))
            self._loader(self.view.get_buffer().set_text)

    def load(self) -> None:
        """Bericht neu laden, wenn er aufgeklappt ist."""
        self._on_report(self.report, None)

    @property
    def rows(self) -> dict[str, TargetRowWidget]:
        return self._rows

    def invalidate(self) -> None:
        for w in self._rows.values():
            self.list.remove(w)
        self._rows.clear()

    def update(self, model: WindowModel) -> None:
        self.summary.set_text(model.summary)
        self.service.set_text(model.service)
        _level(self.service, model.service_level)
        self.now.set_text(model.menu.header)
        if model.hints != self._hints_key:
            self._hints_key = model.hints
            for child in self.hints.get_children():
                self.hints.remove(child)
            for h in model.hints:
                self.hints.pack_start(_check_line(h), False, False, 0)
            self.hints.show_all()
        self.only_ma.set_sensitive(model.can_quick_ma)
        ids = [r.id for r in model.rows]
        if list(self._rows) != ids:  # Ziele dazu/weg: Liste neu, aufgeklappte Diagnosen behalten
            expanded = {i for i, w in self._rows.items() if w.expander.get_expanded()}
            self.invalidate()
            for r in model.rows:
                w = TargetRowWidget(self._actions, r)
                w.expander.set_expanded(r.id in expanded)
                self._rows[r.id] = w
                self.list.add(w)
            self.list.show_all()
        m = model.menu
        for r in model.rows:  # nach show_all: Sichtbarkeit der Knöpfe aus dem Modell
            self._rows[r.id].update(r, play_label=m.play_label, play_icon=m.play_icon, play_bus=m.play_bus)
