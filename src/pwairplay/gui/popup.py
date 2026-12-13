"""Popup von Variante A (Cinnamon/XApp) nach Mockup „V2-Tray“ / „V2-Tray-Vergleich“, linke Spalte (S2-13).

Aufbau wie im Mockup (340 px): Kopf mit Logo, „AirPlay“ und „n Ziele · AirPlay 1“; Karte „Jetzt läuft“
(Punkt + Mono-Etikett „STREAMT → Ziel“, Titel fett, Programm, runde Pause/Play-Taste, „Trennen“-Pille, Regler
mit %); „Ausgang wählen“ mit Zielliste (Punkt, ★ = angezeigt, Name, Adresse, Zustands-Chip; aktive Zeile
hervorgehoben); unten „Alle Ziele …“ und „Diagnose …“ (öffnen das Fenster), darunter
„Kein Ton? Reparieren …“ und „PipeWire neu starten …“ (Dialog). Das Tray-Symbol bleibt die
rote Note. Fremde Texte nur über ``set_text`` (nie Markup).
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from pwairplay.gui import style  # noqa: E402
from pwairplay.gui.style import add  # noqa: E402
from pwairplay.gui.tray import TrayActions  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.tray import ADOPT_LABEL, RECONNECT_LABEL, ReconnectEntry  # noqa: E402
from pwairplay.monitor.window import PopupItem, PopupModel  # noqa: E402

VOLUME_DEBOUNCE_MS = 150
POPUP_WIDTH = 340
#: Klick aufs Symbol kurz nach dem Schließen durch Fokusverlust soll das Popup nicht gleich wieder öffnen.
REOPEN_GUARD_US = 300_000
NP_DOT = {"live": "live", "pause": "pause", "off": "ok", "warn": "warn", "bad": "bad"}


def _label(text: str = "", *cls: str, xalign: float = 0.0, ellipsize: bool = False) -> Any:
    lab = Gtk.Label(xalign=xalign)
    lab.set_text(text)
    if ellipsize:
        lab.set_ellipsize(Pango.EllipsizeMode.END)
    return add(lab, *cls) if cls else lab


class PopupPanel(Gtk.Box):  # type: ignore[misc]
    def __init__(self, actions: TrayActions) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        style.install_css()
        add(self, "pa-popup")
        self.set_size_request(POPUP_WIDTH, -1)
        self._actions = actions
        self._model: PopupModel | None = None
        self._items: tuple[tuple[PopupItem, ...], bool] | None = None
        #: Zielliste: Schlüssel → Knopf „Neu verbinden“ der Zeile
        self.item_reconnect: dict[str, Any] = {}
        self._updating = False
        self._volume_source = 0
        self._play_icon: bool | None = None
        self._reconnect_key: tuple[tuple[ReconnectEntry, ...], bool] | None = None
        #: S3-11: Schlüssel → (Knopf, Spinner) der Leiste „Neu verbinden“
        self.reconnect_buttons: dict[str, tuple[Any, Any]] = {}

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        head.set_margin_start(16)
        head.set_margin_end(16)
        head.set_margin_top(12)
        head.set_margin_bottom(8)
        head.pack_start(style.logo_image(20), False, False, 0)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        titles.pack_start(_label(_("AirPlay"), "pa-popup-title"), False, False, 0)
        self.subtitle = _label("", "pa-small")
        titles.pack_start(self.subtitle, False, False, 0)
        head.pack_start(titles, True, True, 0)
        self.pack_start(head, False, False, 0)

        # Jetzt läuft
        self.np = add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "pa-np")
        self.np.set_margin_start(12)
        self.np.set_margin_end(12)
        self.np.set_margin_bottom(8)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.np_dot = style.Dot(10)
        self.np_label = _label("", "pa-np-label")
        self.np_target = _label("", "pa-small", xalign=1.0, ellipsize=True)
        self.np_target.set_max_width_chars(24)
        top.pack_start(self.np_dot, False, False, 0)
        top.pack_start(self.np_label, False, False, 0)
        top.pack_start(self.np_target, True, True, 0)
        # S3-14: Rate des aktiven AirPlay-Ausgangs (Zähldienst), klein
        self.np_rate = _label("", "pa-small", "pa-mono", xalign=1.0)
        self.np_rate.set_no_show_all(True)
        top.pack_start(self.np_rate, False, False, 0)
        self.np.pack_start(top, False, False, 0)
        self.np_title = _label("", "pa-np-title", ellipsize=True)
        self.np_app = _label("", "pa-small", ellipsize=True)
        self.np.pack_start(self.np_title, False, False, 0)
        self.np.pack_start(self.np_app, False, False, 0)
        # S3-14 Herzschlag: Empfänger antwortet nicht (Knopf „Neu verbinden“ steht darunter neben „Trennen“)
        self.np_silent = _label("", "pa-small")
        self.np_silent.set_line_wrap(True)
        self.np_silent.set_no_show_all(True)
        self.np.pack_start(self.np_silent, False, False, 0)
        ctl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.play = add(Gtk.Button(), "pa-round", "pa-round-primary")
        self.play.set_size_request(40, 40)
        self.play.connect("clicked", self._on_play)
        self.disc = add(Gtk.Button(), "pa-pill")
        disc_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        disc_box.pack_start(
            style.svg_image(style.SVG_DISCONNECT.replace("{c}", style.text_color()), 15), False, False, 0
        )
        disc_box.pack_start(_label(_("Trennen")), False, False, 0)
        self.disc.add(disc_box)
        self.disc.connect("clicked", lambda _b: actions.disconnect())
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.connect("value-changed", self._on_volume)
        self.scale.get_accessible().set_name(_("Lautstärke"))
        self.vol_text = _label("", "pa-mono", xalign=1.0)
        self.vol_text.set_size_request(40, -1)
        # RECONNECT_ALWAYS: aktiver Ausgang → „Neu verbinden“ prominent neben „Trennen“
        self.np_reconnect = add(Gtk.Button(label=RECONNECT_LABEL), "pa-pill")
        self.np_reconnect.set_tooltip_text(_("Verbindung zum Gerät neu aufbauen (nur dieser Ausgang)"))
        self.np_reconnect.connect("clicked", self._on_np_reconnect)
        self.np_reconnect.set_no_show_all(True)
        self.np_reconnect_spinner = Gtk.Spinner()
        self.np_reconnect_spinner.set_no_show_all(True)
        for w in (self.play, self.disc, self.np_reconnect, self.np_reconnect_spinner):
            ctl.pack_start(w, False, False, 0)
        ctl.pack_start(self.scale, True, True, 0)
        ctl.pack_start(self.vol_text, False, False, 0)
        self.np.pack_start(ctl, False, False, 0)
        self.pack_start(self.np, False, False, 0)

        self.problems = _label("", "pa-small")
        self.problems.set_line_wrap(True)
        self.problems.set_margin_start(16)
        self.problems.set_margin_end(16)
        self.problems.set_no_show_all(True)
        self.pack_start(self.problems, False, False, 0)
        # S3-11: Zombie-Ausgang → je Ausgang „Neu verbinden“ (mit Spinner, solange es läuft)
        self.reconnect_box = add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "pa-warnbox")
        self.reconnect_box.set_margin_start(12)
        self.reconnect_box.set_margin_end(12)
        self.reconnect_box.set_margin_bottom(8)
        self.reconnect_box.set_no_show_all(True)
        self.pack_start(self.reconnect_box, False, False, 0)
        # R-10: Einrichtung fehlgeschlagen → „Einrichtung erneut versuchen“
        self.setup_retry = add(Gtk.Button(label=_("Einrichtung erneut versuchen")), "pa-btn")
        self.setup_retry.set_halign(Gtk.Align.START)
        self.setup_retry.set_margin_start(16)
        self.setup_retry.set_margin_bottom(8)
        self.setup_retry.set_no_show_all(True)
        self.setup_retry.connect("clicked", lambda _b: actions.retry_setup())
        self.pack_start(self.setup_retry, False, False, 0)
        # nach airplayctl uninstall (Unit maskiert): neutraler Hinweis steht in problems, dazu „Wieder einschalten“
        self.setup_reenable = add(Gtk.Button(label=_("Wieder einschalten")), "pa-btn")
        self.setup_reenable.set_halign(Gtk.Align.START)
        self.setup_reenable.set_margin_start(16)
        self.setup_reenable.set_margin_bottom(8)
        self.setup_reenable.set_no_show_all(True)
        self.setup_reenable.connect("clicked", lambda _b: actions.reenable_setup())
        self.pack_start(self.setup_reenable, False, False, 0)

        # S2-16: Aus-/Einblenden wartet → kurze Leiste mit „Jetzt anwenden“
        self.pending = add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "pa-warnbox")
        self.pending.set_margin_start(12)
        self.pending.set_margin_end(12)
        self.pending.set_margin_bottom(8)
        self.pending_text = _label("")
        self.pending_text.set_line_wrap(True)
        self.pending.pack_start(self.pending_text, False, False, 0)
        self.apply_now = add(Gtk.Button(label=_("Jetzt anwenden (Ton setzt kurz aus)")), "pa-btn")
        self.apply_now.set_halign(Gtk.Align.START)
        self.apply_now.connect("clicked", lambda _b: actions.apply_now())
        self.pending.pack_start(self.apply_now, False, False, 0)
        self.pending.set_no_show_all(True)
        self.pending_text.show()
        self.apply_now.show()
        self.pack_start(self.pending, False, False, 0)
        # S3-1: Neustart aufgeschoben (AirPlay belegt) → neutrale Leiste mit „Jetzt übernehmen“
        self.deferred = add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "pa-infobox")
        self.deferred.set_margin_start(12)
        self.deferred.set_margin_end(12)
        self.deferred.set_margin_bottom(8)
        self.deferred_text = _label("")
        self.deferred_text.set_line_wrap(True)
        self.deferred.pack_start(self.deferred_text, False, False, 0)
        self.adopt_now = add(Gtk.Button(label=ADOPT_LABEL), "pa-btn")
        self.adopt_now.set_halign(Gtk.Align.START)
        self.adopt_now.connect("clicked", lambda _b: actions.adopt_now())
        self.deferred.pack_start(self.adopt_now, False, False, 0)
        self.deferred.set_no_show_all(True)
        self.deferred_text.show()
        self.adopt_now.show()
        self.pack_start(self.deferred, False, False, 0)

        pick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pick.set_margin_start(16)
        pick.set_margin_end(16)
        pick.set_margin_bottom(4)
        pick.pack_start(_label(_("Ausgang wählen"), "pa-small"), True, True, 0)
        pick.pack_start(_label(_("★ angezeigt"), "pa-small"), False, False, 0)
        self.pack_start(pick, False, False, 0)
        self.items_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.items_box.set_margin_start(8)
        self.items_box.set_margin_end(8)
        self.pack_start(self.items_box, False, False, 0)

        foot = add(Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0), "pa-popup-foot")
        foot.set_margin_top(4)
        all_targets = add(Gtk.Button(label=_("Alle Ziele …")), "pa-link")
        all_targets.connect("clicked", lambda _b: actions.open_window("ziele"))
        diag = add(Gtk.Button(label=_("Diagnose …")), "pa-link")
        diag.connect("clicked", lambda _b: actions.open_window("diagnose"))
        foot.pack_start(all_targets, False, False, 0)
        foot.pack_end(diag, False, False, 0)
        self.pack_start(foot, False, False, 0)
        # Mikro/Ton reparieren (Dialog erscheint als eigenes Fenster); Notfall-Neustart fragt zuerst mit Warnung
        fix = add(Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0), "pa-popup-foot")
        self.repair_link = add(Gtk.Button(label=_("Kein Ton? Reparieren …")), "pa-link")
        self.repair_link.connect("clicked", lambda _b: actions.repair_audio())
        self.restart_link = add(Gtk.Button(label=_("PipeWire neu starten …")), "pa-link")
        self.restart_link.connect("clicked", lambda _b: actions.restart_audio())
        fix.pack_start(self.repair_link, False, False, 0)
        fix.pack_end(self.restart_link, False, False, 0)
        self.pack_start(fix, False, False, 0)

    def invalidate(self) -> None:
        """Zielliste beim nächsten ``update`` neu aufbauen (z. B. nach einem Fehler)."""
        self._items = None

    def _on_np_reconnect(self, _b: Any) -> None:
        rec = self._model.np_reconnect if self._model is not None else None
        if rec is not None and not rec.running:
            self._actions.reconnect(rec.key)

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
        self.vol_text.set_text(f"{round(value * 100)} %")

        def fire() -> bool:
            self._volume_source = 0
            self._actions.set_volume(node, value)
            return False

        self._volume_source = GLib.timeout_add(VOLUME_DEBOUNCE_MS, fire)

    def update(self, model: PopupModel) -> None:
        self._model = model
        self._updating = True
        try:
            self.subtitle.set_text(model.subtitle)
            style.set_classes(self.np, "pa-np-", model.np_kind)
            self.np_dot.set_kind(NP_DOT.get(model.np_kind, "ok"))
            self.np_label.set_text(model.np_label.upper())
            style.set_classes(self.np_label, "pa-np-label-", model.np_kind)
            self.np_target.set_text(model.np_target)
            self.np_title.set_text(model.np_title)
            self.np_app.set_text(model.np_app)
            if model.play_pause_icon != self._play_icon:
                self._play_icon = model.play_pause_icon
                self.play.set_image(
                    style.svg_image(style.SVG_PAUSE if model.play_pause_icon else style.SVG_PLAY, 16)
                )
            self.play.set_tooltip_text(model.play_label)
            self.play.set_sensitive(model.play_bus is not None)
            self.disc.set_sensitive(model.disconnect_sensitive)
            self.scale.set_sensitive(model.volume is not None)
            if model.volume is not None and not self._volume_source:
                self.scale.set_value(round(model.volume * 100))
                self.vol_text.set_text(f"{round(model.volume * 100)} %")
            elif model.volume is None:
                self.vol_text.set_text("–")
            self.pending_text.set_text(model.pending_apply or "")
            self.pending.set_visible(bool(model.pending_apply))
            self.apply_now.set_label(
                _("Jetzt anwenden (Ton setzt kurz aus)")
                if model.pending_force
                else _("Suchdienst neu starten")
            )
            self.deferred_text.set_text(model.deferred_note or "")
            self.deferred.set_visible(bool(model.deferred_note))
            self.adopt_now.set_sensitive(model.adopt_sensitive)
            notes = (
                *model.problems,
                *((model.setup_note,) if model.setup_note else ()),
                *((model.default_note,) if model.default_note else ()),
            )
            self.setup_retry.set_visible(model.setup_retry)
            self.setup_reenable.set_visible(model.setup_reenable)
            self.problems.set_text("\n".join(notes))
            self.problems.set_visible(bool(notes))
            self._update_reconnect(model.reconnect, model.reconnect_sensitive)
            self.np_rate.set_text(model.np_rate or "")
            self.np_rate.set_visible(bool(model.np_rate))
            self.np_silent.set_text(model.np_silent or "")
            self.np_silent.set_visible(bool(model.np_silent))
            rec = model.np_reconnect
            self.np_reconnect.set_visible(rec is not None)
            self.np_reconnect.set_sensitive(rec is not None and model.reconnect_sensitive and not rec.running)
            running = rec is not None and rec.running
            self.np_reconnect_spinner.set_visible(running)
            (self.np_reconnect_spinner.start if running else self.np_reconnect_spinner.stop)()
            items_key = (model.items, model.reconnect_sensitive)
            if items_key != self._items:
                self._items = items_key
                self._rebuild(model.items, model.reconnect_sensitive)
        finally:
            self._updating = False

    def _update_reconnect(self, entries: tuple[ReconnectEntry, ...], sensitive: bool) -> None:
        key = (entries, sensitive)
        if key == self._reconnect_key:
            return
        self._reconnect_key = key
        for child in self.reconnect_box.get_children():
            self.reconnect_box.remove(child)
        self.reconnect_buttons = {}
        for e in entries:
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            line.pack_start(_label(e.name, ellipsize=True), True, True, 0)
            spinner = Gtk.Spinner()
            btn = add(Gtk.Button(label=RECONNECT_LABEL), "pa-btn")
            btn.set_tooltip_text(
                _("Baut die Verbindung zu {name} neu auf (nur dieser Ausgang)").format(name=e.name)
            )
            btn.set_sensitive(sensitive and not e.running)
            btn.connect("clicked", lambda _b, k=e.key: self._actions.reconnect(k))
            line.pack_start(spinner, False, False, 0)
            line.pack_start(btn, False, False, 0)
            self.reconnect_box.pack_start(line, False, False, 0)
            line.show_all()
            spinner.set_visible(e.running)
            (spinner.start if e.running else spinner.stop)()
            self.reconnect_buttons[e.key] = (btn, spinner)
        self.reconnect_box.set_visible(bool(entries))

    def _rebuild(self, items: tuple[PopupItem, ...], reconnect_sensitive: bool = True) -> None:
        for child in self.items_box.get_children():
            self.items_box.remove(child)
        self.item_reconnect = {}
        for it in items:
            b = add(Gtk.Button(), "pa-item")
            if it.active:
                add(b, "pa-item-active")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            dot = style.Dot(10)
            dot.set_kind(
                {"live": "live", "pause": "pause", "warn": "warn", "bad": "bad"}.get(it.chip_kind, "ok")
            )
            row.pack_start(dot, False, False, 0)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            name = ("★ " if it.star else "") + it.name
            texts.pack_start(_label(name, "pa-name", ellipsize=True), False, False, 0)
            texts.pack_start(_label(it.sub, "pa-small", ellipsize=True), False, False, 0)
            row.pack_start(texts, True, True, 0)
            chip = _label(it.chip, "pa-chip", f"pa-chip-{it.chip_kind}")
            chip.set_valign(Gtk.Align.CENTER)
            row.pack_start(chip, False, False, 0)
            b.add(row)
            b.set_sensitive(it.sensitive)
            b.set_tooltip_text(_("Standardausgang") if it.active else _("Als Standardausgang wählen"))
            if not it.active:
                b.connect("clicked", lambda _b, k=it.key: self._actions.select_output(k))
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            line.pack_start(b, True, True, 0)
            if (
                it.reconnect_key is not None
            ):  # eigener airplay.*-Ausgang: kleiner Knopf (nicht im Zeilen-Knopf)
                if it.reconnecting:
                    spin = Gtk.Spinner()
                    spin.start()
                    spin.set_valign(Gtk.Align.CENTER)
                    line.pack_start(spin, False, False, 0)
                else:
                    rb = add(Gtk.Button(), "pa-link")
                    rb.set_image(Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU))
                    rb.set_tooltip_text(_("{name} neu verbinden").format(name=it.name))
                    rb.get_accessible().set_name(_("{name} neu verbinden").format(name=it.name))
                    rb.set_valign(Gtk.Align.CENTER)
                    rb.set_sensitive(reconnect_sensitive)
                    rb.connect("clicked", lambda _b, k=it.reconnect_key: self._actions.reconnect(k))
                    line.pack_start(rb, False, False, 0)
                    self.item_reconnect[it.reconnect_key] = rb
            self.items_box.pack_start(line, False, False, 0)
        self.items_box.show_all()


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
        self.set_title(_("PipeWire AirPlay GUI"))
        self.panel = PopupPanel(actions)
        self.add(self.panel)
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

    def update(self, model: PopupModel) -> None:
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
