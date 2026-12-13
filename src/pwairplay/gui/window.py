"""Großes Fenster nach Mockup „Konzept 2.0“ (Canvas, V2-Ziele/-Programme/-Regeln/-Diagnose; S2-10).

Aufbau wie im Mockup: dunkle Kopfleiste (Logo + Name), links Navigation (Ziele · Programme · Regeln · Diagnose,
unten Mono-Infos), rechts die Seite. Zeigt nur das :class:`~pwairplay.monitor.window.WindowModel`; Aktionen
gehen an ``TrayActions``. Zeilen werden je Ziel-ID wiederverwendet. Fremde Texte nur per ``set_text``.

Bewusste Abweichungen (Julian): Adresse unter dem Namen statt eigener Spalte, Knopf „als Standard“ statt Radio,
★ = „angezeigt“ (leer = ausgeblendet).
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
from pwairplay.monitor.tray import ADOPT_LABEL, RECONNECT_LABEL, clean_text  # noqa: E402
from pwairplay.monitor.window import (  # noqa: E402
    RTSP_WATCH_CMD,
    RTSP_WATCH_HINT,
    STEP_ICON,
    Check,
    TargetRow,
    WindowModel,
    diagnosis_text,
)

VOLUME_DEBOUNCE_MS = 150
PAGES = ("ziele", "programme", "regeln", "diagnose", "einrichtung")
NAV = (("ziele", "Ziele"), ("programme", "Programme"), ("regeln", "Regeln"), ("diagnose", "Diagnose"))
#: Spaltenbreiten der Ziele-Tabelle (Mockup: 18 · Ziel · Wiedergabe 92 · Lautstärke 110 · Standard · ★ 32)
COL_DOT, COL_PLAY, COL_VOL, COL_STD, COL_STAR = 20, 92, 120, 104, 34


def _label(
    text: str = "", *cls: str, xalign: float = 0.0, wrap: bool = False, ellipsize: bool = False
) -> Any:
    lab = Gtk.Label(xalign=xalign)
    lab.set_text(text)
    if wrap:
        lab.set_line_wrap(True)
        lab.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        lab.set_ellipsize(Pango.EllipsizeMode.END)
    return add(lab, *cls) if cls else lab


def _button(text: str, *cls: str) -> Any:
    b = Gtk.Button(label=text)
    return add(b, *cls)


def _hbox(spacing: int = 0) -> Any:
    return Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)


def _vbox(spacing: int = 0) -> Any:
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


def _clear(box: Any) -> None:
    for child in box.get_children():
        box.remove(child)


def _page_head(title: str, sub: str) -> tuple[Any, Any, Any]:
    """Kopf einer Seite: groß der Titel, darunter grau der Untertitel; rechts Platz für Knöpfe."""
    head = _hbox(12)
    left = _vbox(2)
    left.pack_start(_label(title, "pa-h1"), False, False, 0)
    sub_label = _label(sub, "pa-sub", wrap=True)
    left.pack_start(sub_label, False, False, 0)
    head.pack_start(left, True, True, 0)
    return head, sub_label, left


def _sized(widget: Any, width: int) -> Any:
    widget.set_size_request(width, -1)
    return widget


# ---------------------------------------------------------------- Ziele: eine Zeile


class TargetRowWidget(Gtk.Box):  # type: ignore[misc]
    """Zeile der Ziele-Tabelle: Punkt · Ziel (Name, Zustand + Programm, Adresse) · Wiedergabe · Lautstärke ·
    Standard · ★."""

    def __init__(self, actions: TrayActions, row: TargetRow) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        add(self, "pa-row")
        self._actions = actions
        self._row = row
        self._play_bus: str | None = None
        self._updating = False
        self._volume_source = 0
        self._icons: tuple[object, ...] | None = None

        self.dot = style.Dot(12)
        self.dot.set_size_request(COL_DOT, 22)
        self.pack_start(self.dot, False, False, 0)

        name_col = _vbox(1)
        name_col.set_valign(Gtk.Align.CENTER)
        self.name = _label("", "pa-name", ellipsize=True)
        self.state = _label("", "pa-state", ellipsize=True)
        self.addr = _label("", "pa-addr", ellipsize=True)
        self.repaired = _label("", "pa-repaired", ellipsize=True)
        self.repaired.set_no_show_all(True)
        for w in (self.name, self.state, self.addr, self.repaired):
            name_col.pack_start(w, False, False, 0)
        # S3-11: Zombie-Ausgang → „Neu verbinden“ (Spinner, solange es läuft)
        self.reconnect_line = _hbox(6)
        self.reconnect_btn = _button(RECONNECT_LABEL, "pa-btn")
        self.reconnect_btn.set_tooltip_text(_("Verbindung zum Gerät neu aufbauen (nur dieser Ausgang)"))
        self.reconnect_btn.connect("clicked", self._on_reconnect)
        self.reconnect_spinner = Gtk.Spinner()
        self.reconnect_line.pack_start(self.reconnect_btn, False, False, 0)
        self.reconnect_line.pack_start(self.reconnect_spinner, False, False, 0)
        self.reconnect_line.set_no_show_all(True)
        self.reconnect_btn.show()
        name_col.pack_start(self.reconnect_line, False, False, 0)
        self.pack_start(name_col, True, True, 0)

        play_col = _sized(_hbox(6), COL_PLAY)
        play_col.set_valign(Gtk.Align.CENTER)
        self.play = add(Gtk.Button(), "pa-round", "pa-round-primary")
        self.play.connect("clicked", self._on_play)
        self.disc = add(Gtk.Button(), "pa-round", "pa-round-outline")
        self.disc.set_image(style.svg_image(style.SVG_DISCONNECT.replace("{c}", style.text_color()), 14))
        self.disc.set_tooltip_text(_("Trennen: Stream von diesem Ziel lösen"))
        self.disc.connect("clicked", lambda _b: actions.disconnect())
        self.dash = _label("–", "pa-dash")
        for w in (self.play, self.disc, self.dash):
            w.set_no_show_all(True)
            play_col.pack_start(w, False, False, 0)
        self.pack_start(play_col, False, False, 0)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        self.scale.set_draw_value(False)
        self.scale.set_valign(Gtk.Align.CENTER)
        self.scale.connect("value-changed", self._on_volume)
        self.scale.get_accessible().set_name(_("Lautstärke"))
        self.no_vol = _label("–", "pa-dash")
        vol_col = _sized(_hbox(0), COL_VOL)
        vol_col.pack_start(self.scale, True, True, 0)
        vol_col.pack_start(self.no_vol, False, False, 0)
        self.scale.set_no_show_all(True)
        self.no_vol.set_no_show_all(True)
        self.pack_start(vol_col, False, False, 0)

        std_col = _sized(_hbox(0), COL_STD)
        std_col.set_valign(Gtk.Align.CENTER)
        self.std_label = _label(_("Standard"), "pa-std", xalign=0.5)
        self.make_default = _button(_("als Standard"), "pa-btn")
        self.make_default.connect("clicked", self._on_default)
        for w in (self.std_label, self.make_default):
            w.set_no_show_all(True)
            std_col.pack_start(w, True, True, 0)
        self.pack_start(std_col, False, False, 0)

        star_col = _sized(_hbox(0), COL_STAR)
        star_col.set_valign(Gtk.Align.CENTER)
        self.star = add(Gtk.Button(), "pa-star")
        self.star.connect("clicked", self._on_star)
        self.spinner = Gtk.Spinner()
        self.spinner.set_no_show_all(True)
        star_col.pack_start(self.star, False, False, 0)
        star_col.pack_start(self.spinner, False, False, 0)
        self.pack_start(star_col, False, False, 0)
        self.update(row)

    @property
    def row(self) -> TargetRow:
        return self._row

    # Kompatibilität (Tests/ältere Aufrufer): „angezeigt“ als Zustand des Sterns
    @property
    def shown_active(self) -> bool:
        return self._row.shown

    def _on_star(self, _b: Any) -> None:
        if not self._updating and self._row.locked is None and not self._row.pending:
            self._actions.set_target_shown(self._row.id, not self._row.shown)

    def _on_reconnect(self, _b: Any) -> None:
        if self._row.reconnect_key is not None and not self._row.reconnecting:
            self._actions.reconnect(self._row.reconnect_key)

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

    def update(self, row: TargetRow, *, play_bus: str | None = None, playing: bool = False) -> None:
        self._row = row
        self._play_bus = play_bus
        self._updating = True
        try:
            self.dot.set_kind(row.dot)
            self.name.set_text(row.name)
            self.name.set_tooltip_text(f"{row.name} · {row.route}")
            self.state.set_text(row.state_line or row.label_text)
            self.state.set_tooltip_text(row.legacy_tooltip or None)
            self.addr.set_text(row.addr)
            self.repaired.set_text(_("repariert · statt {was}").format(was=row.was) if row.was else "")
            self.repaired.set_visible(bool(row.was))
            _set_reconnect(self.reconnect_line, self.reconnect_btn, self.reconnect_spinner, row)
            ctx = self.get_style_context()
            for cls, on in (("pa-row-live", row.dot == "live"), ("pa-row-hidden", not row.shown)):
                (ctx.add_class if on else ctx.remove_class)(cls)
            self.play.set_visible(row.has_stream)
            self.disc.set_visible(row.has_stream)
            self.dash.set_visible(not row.has_stream)
            icons = (row.has_stream, playing, row.shown)
            if icons != self._icons:  # Bilder nur bei Änderung neu erzeugen
                self._icons = icons
                self.play.set_image(style.svg_image(style.SVG_PAUSE if playing else style.SVG_PLAY, 14))
                fill = "#e0a526" if row.shown else "none"
                self.star.set_image(style.svg_image(style.SVG_STAR.replace("{fill}", fill), 16))
            self.play.set_tooltip_text(_("Pause") if playing else _("Abspielen"))
            self.play.set_sensitive(play_bus is not None)
            self.scale.set_visible(row.volume is not None)
            self.no_vol.set_visible(row.volume is None)
            if row.volume is not None and not self._volume_source:
                self.scale.set_value(round(row.volume * 100))
                self.scale.set_tooltip_text(f"{round(row.volume * 100)} %")
            self.std_label.set_visible(row.is_default)
            self.make_default.set_visible(row.sink_key is not None and not row.is_default)
            self.star.set_sensitive(row.locked is None and not row.pending)
            if row.pending:
                self.star.set_tooltip_text(_("Wird gespeichert und neu eingelesen …"))
                self.spinner.show()
                self.spinner.start()
            else:
                tip = row.lock_tooltip or (
                    _("Angezeigt – antippen zum Ausblenden (kein Ausgang)")
                    if row.shown
                    else _("Ausgeblendet – antippen zum Anzeigen")
                )
                self.star.set_tooltip_text(tip)
                self.spinner.stop()
                self.spinner.hide()
        finally:
            self._updating = False


def _set_reconnect(line: Any, btn: Any, spinner: Any, row: TargetRow | None) -> None:
    """S3-11: Knopf „Neu verbinden“ zeigen (nur bei Zombie), sperren und Spinner, solange es läuft."""
    show = row is not None and row.reconnect_key is not None
    line.set_visible(show)
    btn.set_sensitive(show and row is not None and row.reconnect_sensitive and not row.reconnecting)
    running = show and row is not None and row.reconnecting
    spinner.set_visible(running)
    (spinner.start if running else spinner.stop)()


# ---------------------------------------------------------------- Fenster


class MainWindow(Gtk.ApplicationWindow):  # type: ignore[misc]
    def __init__(self, app: Any, actions: TrayActions, *, no_tray: bool) -> None:
        super().__init__(application=app, title=_("PipeWire AirPlay GUI"))
        style.install_css()
        add(self, "pa-window")
        self.set_default_size(980, 720)
        self._actions = actions
        self._rows: dict[str, TargetRowWidget] = {}
        self._model: WindowModel | None = None
        self._applying = False  # „Jetzt anwenden/übernehmen“ läuft (set_applying)
        self._ensure_free = True  # kein ensure --refresh des Trays läuft (S3-1)
        self._diag_sel: str | None = None
        self._hints_key: object = None
        self._diag_key: object = None
        self._loader: Any = None

        # Kopfleiste (dunkel, Logo + Programmname, Fensterknöpfe)
        bar = add(Gtk.HeaderBar(), "pa-headerbar")
        bar.set_show_close_button(True)
        title = _hbox(10)
        title.pack_start(style.logo_image(16, "#7fd6cf"), False, False, 0)
        title.pack_start(_label(_("PipeWire AirPlay GUI")), False, False, 0)
        bar.set_custom_title(title)
        bar.set_decoration_layout("menu:minimize,maximize,close")
        self.set_titlebar(bar)

        body = _hbox(0)
        # Navigation links
        nav = add(_sized(_vbox(4), 176), "pa-nav")
        self._nav_buttons: dict[str, Any] = {}
        for key, text in NAV:
            b = _button(_(text), "pa-nav-btn")
            b.get_child().set_xalign(0)
            b.connect("clicked", lambda _b, k=key: self.show_page(k))
            nav.pack_start(b, False, False, 0)
            self._nav_buttons[key] = b
        nav.pack_start(Gtk.Box(), True, True, 0)
        setup = _button(_("Einrichtung …"), "pa-link")
        setup.connect("clicked", lambda _b: self.show_page("einrichtung"))
        nav.pack_start(setup, False, False, 0)
        self.nav_info = _label("", "pa-nav-info")
        nav.pack_start(self.nav_info, False, False, 0)
        body.pack_start(nav, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.stack.add_named(self._page_ziele(no_tray), "ziele")
        self.stack.add_named(self._page_programme(), "programme")
        self.stack.add_named(self._page_regeln(), "regeln")
        self.stack.add_named(self._page_diagnose(), "diagnose")
        self.stack.add_named(self._page_einrichtung(), "einrichtung")
        body.pack_start(self.stack, True, True, 0)
        self.add(body)
        body.show_all()  # Stack wählt nur sichtbare Seiten; no_show_all-Widgets bleiben aus
        self.show_page("ziele")

    # ---------------------------------------------------------------- Navigation
    def show_page(self, key: str) -> None:
        if key not in PAGES:
            return
        self.stack.set_visible_child_name(key)
        for k, b in self._nav_buttons.items():
            ctx = b.get_style_context()
            (ctx.add_class if k == key else ctx.remove_class)("pa-nav-active")

    @property
    def page(self) -> str:
        return str(self.stack.get_visible_child_name())

    def _page(self) -> Any:
        box = add(_vbox(10), "pa-page")
        box.set_border_width(0)
        box.set_margin_start(22)
        box.set_margin_end(22)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        return box

    # ---------------------------------------------------------------- Ziele
    def _page_ziele(self, no_tray: bool) -> Any:
        page = self._page()
        if no_tray:
            page.pack_start(
                _label(
                    _(
                        "Kein Tray-Bereich gefunden, deshalb dieses Fenster. "
                        "Für GNOME die Erweiterung „AppIndicator“ installieren."
                    ),
                    "pa-small",
                    wrap=True,
                ),
                False,
                False,
                0,
            )
        head, self.summary, _left = _page_head(_("Ziele"), "")
        again = self.again = _button(_("Neu einlesen"), "pa-btn")
        again.set_valign(Gtk.Align.END)
        again.connect("clicked", lambda _b: self._actions.reapply())
        manual = _button(_("+ Ziel von Hand"), "pa-btn-primary")
        manual.set_valign(Gtk.Align.END)
        manual.set_tooltip_text(_("Eigene Ziele kommen im Bereich „Regeln“"))
        manual.connect("clicked", lambda _b: self.show_page("regeln"))
        head.pack_start(again, False, False, 0)
        head.pack_start(manual, False, False, 0)
        page.pack_start(head, False, False, 0)

        self.infobox = add(_hbox(12), "pa-infobox")
        self.infobox.pack_start(style.svg_image(style.SVG_WRENCH, 18), False, False, 0)
        self.infobox_text = _label("", wrap=True)
        self.infobox.pack_start(self.infobox_text, True, True, 0)
        link = _button(_("Adressen ansehen"), "pa-link")
        link.connect("clicked", lambda _b: self.show_page("regeln"))
        self.infobox.pack_start(link, False, False, 0)
        page.pack_start(self.infobox, False, False, 0)
        # S2-16: Aus-/Einblenden wartet (laufender Ton) → orange Leiste mit „Jetzt anwenden“
        self.pending = add(_hbox(10), "pa-warnbox")
        self.pending.pack_start(style.svg_image(style.SVG_WARN, 18), False, False, 0)
        self.pending_text = _label("", wrap=True)
        self.pending.pack_start(self.pending_text, True, True, 0)
        self.pending_spinner = Gtk.Spinner()
        self.pending_spinner.set_no_show_all(True)
        self.pending.pack_start(self.pending_spinner, False, False, 0)
        self.apply_now = _button(_("Jetzt anwenden (Ton setzt kurz aus)"), "pa-btn")
        self.apply_now.connect("clicked", lambda _b: self._actions.apply_now())
        self.pending.pack_start(self.apply_now, False, False, 0)
        page.pack_start(self.pending, False, False, 0)
        # S3-1: Neustart aufgeschoben, weil über AirPlay etwas läuft → neutrale Leiste mit „Jetzt übernehmen“
        self.deferred = add(_hbox(10), "pa-infobox")
        self.deferred.set_no_show_all(True)
        self.deferred_text = _label("", wrap=True)
        self.deferred_text.show()
        self.deferred.pack_start(self.deferred_text, True, True, 0)
        self.adopt_now = _button(ADOPT_LABEL, "pa-btn")
        self.adopt_now.show()
        self.adopt_now.connect("clicked", lambda _b: self._actions.adopt_now())
        self.deferred.pack_start(self.adopt_now, False, False, 0)
        page.pack_start(self.deferred, False, False, 0)
        # R-10: Einrichtung beim Start (läuft → Spinner, fertig → kurz, Fehler → „Erneut versuchen“)
        self.setup = add(_hbox(10), "pa-infobox")
        self.setup.set_no_show_all(True)
        self.setup_spinner = Gtk.Spinner()
        self.setup_spinner.set_no_show_all(True)
        self.setup.pack_start(self.setup_spinner, False, False, 0)
        self.setup_text = _label("", wrap=True)
        self.setup_text.show()
        self.setup.pack_start(self.setup_text, True, True, 0)
        self.setup_retry = _button(_("Erneut versuchen"), "pa-btn")
        self.setup_retry.set_no_show_all(True)
        self.setup_retry.connect("clicked", lambda _b: self._actions.retry_setup())
        self.setup.pack_start(self.setup_retry, False, False, 0)
        self.setup_reenable = _button(_("Wieder einschalten"), "pa-btn")
        self.setup_reenable.set_no_show_all(True)
        self.setup_reenable.connect("clicked", lambda _b: self._actions.reenable_setup())
        self.setup.pack_start(self.setup_reenable, False, False, 0)
        page.pack_start(self.setup, False, False, 0)
        self.hints = _vbox(4)
        page.pack_start(self.hints, False, False, 0)

        card = add(_vbox(0), "pa-card")
        cols = add(_hbox(12), "pa-colhead-row")
        for text, width, expand in (
            ("", COL_DOT, False),
            (_("ZIEL"), -1, True),
            (_("WIEDERGABE"), COL_PLAY, False),
            (_("LAUTSTÄRKE"), COL_VOL, False),
            (_("STANDARD"), COL_STD, False),
            ("★", COL_STAR, False),
        ):
            lab = _label(text, "pa-colhead")
            if width > 0:
                lab.set_size_request(width, -1)
            cols.pack_start(lab, expand, expand, 0)
        card.pack_start(cols, False, False, 0)
        self.table = _vbox(0)
        self.placeholder = _label(_("Noch keine AirPlay-Ziele gefunden."), "pa-small", xalign=0.5)
        self.placeholder.set_margin_top(20)
        self.placeholder.set_margin_bottom(20)
        self.table.pack_start(self.placeholder, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.add(self.table)
        card.pack_start(scroll, True, True, 0)
        foot = add(_hbox(8), "pa-cardfoot")
        self.footer = _label("", "pa-small")
        foot.pack_start(self.footer, True, True, 0)
        self.only_ma = _button(_("Nur über Music Assistant"), "pa-link")
        self.only_ma.set_tooltip_text(
            _("Alle Direktwege ausblenden, nur Ziele über Music Assistant anzeigen")
        )
        self.only_ma.connect("clicked", lambda _b: self._actions.only_music_assistant())
        show_all = _button(_("Alle anzeigen"), "pa-link")
        show_all.connect("clicked", lambda _b: self._actions.show_all_targets())
        foot.pack_end(show_all, False, False, 0)
        foot.pack_end(self.only_ma, False, False, 0)
        card.pack_start(foot, False, False, 0)
        page.pack_start(card, True, True, 0)

        self.now = _label("", "pa-small", ellipsize=True)
        page.pack_start(self.now, False, False, 0)
        return page

    # ---------------------------------------------------------------- Programme
    def _page_programme(self) -> Any:
        page = self._page()
        head, _sub, _l = _page_head(
            _("Programme"), _("Welches Programm spielt wohin. Umstellen wirkt sofort, ohne Neustart.")
        )
        page.pack_start(head, False, False, 0)
        card = add(_vbox(8), "pa-card")
        add(card, "pa-pad")
        cols = _hbox(12)
        for text in (_("PROGRAMM"), _("SPIELT AUF"), _("STEUERUNG"), ""):
            cols.pack_start(_label(text, "pa-colhead"), True, True, 0)
        card.pack_start(cols, False, False, 0)
        card.pack_start(
            _label(
                _("Kommt: Programme einzeln umstellen („nur jetzt“ / „immer so“) und per MPRIS steuern."),
                "pa-small",
                wrap=True,
            ),
            False,
            False,
            0,
        )
        page.pack_start(card, False, False, 0)
        mixer = add(_vbox(8), "pa-tool")
        mixer.pack_start(_label(_("Erweiterter Mixer"), "pa-tool-title"), False, False, 0)
        mixer.pack_start(
            _label(
                _("Bis die Programme-Seite fertig ist, stellt pavucontrol Programme einzeln um."),
                "pa-small",
                wrap=True,
            ),
            False,
            False,
            0,
        )
        row = _hbox(10)
        self.mixer_btn = _button(_("Erweiterten Mixer öffnen (pavucontrol)"), "pa-btn")
        self.mixer_btn.connect("clicked", lambda _b: self._actions.open_mixer())
        row.pack_start(self.mixer_btn, False, False, 0)
        self.mixer_hint = _label("", "pa-small", wrap=True)
        row.pack_start(self.mixer_hint, True, True, 0)
        mixer.pack_start(row, False, False, 0)
        warn = add(_hbox(10), "pa-warnbox")
        warn.pack_start(style.svg_image(style.SVG_WARN, 18), False, False, 0)
        warn.pack_start(
            _label(
                _(
                    "pavucontrol liest alle Ausgänge mit und hält dabei alle AirPlay-Lautsprecher verbunden – "
                    "nach Gebrauch schließen."
                ),
                wrap=True,
            ),
            True,
            True,
            0,
        )
        mixer.pack_start(warn, False, False, 0)
        page.pack_start(mixer, False, False, 0)
        loss = add(_vbox(6), "pa-tool")
        loss.pack_start(
            _label(_("Wenn ein Ziel während der Wiedergabe verschwindet"), "pa-tool-title"), False, False, 0
        )
        loss.pack_start(
            _label(
                _(
                    "Zum Beispiel Lautsprecher ausgeschaltet oder WLAN weg. Sonst kommt der Ton plötzlich aus dem Laptop."
                ),
                "pa-small",
                wrap=True,
            ),
            False,
            False,
            0,
        )
        radios = _hbox(16)
        group: Any = None
        for text in (_("Alle Player pausieren"), _("Auf den Laptop umschalten"), _("Nichts tun")):
            rb = Gtk.RadioButton.new_with_label_from_widget(group, text)
            group = group or rb
            rb.set_sensitive(False)
            rb.set_tooltip_text(_("kommt in Sprint 3"))
            radios.pack_start(rb, False, False, 0)
        loss.pack_start(radios, False, False, 0)
        page.pack_start(loss, False, False, 0)
        page.pack_start(
            _label(
                _(
                    "Steuerung über MPRIS. „Eindeutig“ heißt: genau ein Player gehört zu diesem Audio-Stream "
                    "(Zuordnung über den Prozessbaum). Bei mehreren Tabs mit Ton bleibt Pause gesperrt, Umstellen und "
                    "Trennen gehen immer."
                ),
                "pa-small",
                wrap=True,
            ),
            False,
            False,
            0,
        )
        return page

    def set_mixer_available(self, path: str | None) -> None:
        self.mixer_btn.set_sensitive(path is not None)
        self.mixer_hint.set_text(
            "" if path else _("pavucontrol ist nicht installiert – Paket „pavucontrol“ installieren.")
        )

    # ---------------------------------------------------------------- Regeln
    def _page_regeln(self) -> Any:
        page = self._page()
        head, _sub, _l = _page_head(
            _("Regeln"),
            _(
                "Nur was du hier festlegst, wird gespeichert. Gefundene Geräte kommen jedes Mal frisch aus dem Netz."
            ),
        )
        page.pack_start(head, False, False, 0)
        addr = add(_vbox(6), "pa-card")
        add(addr, "pa-pad")
        h = _hbox(10)
        h.pack_start(_label(_("Adressen"), "pa-h2"), False, False, 0)
        h.pack_start(_label(_("Reparatur:"), "pa-small"), False, False, 0)
        for text, on in ((_("automatisch"), True), (_("nachfragen"), False), (_("aus"), False)):
            seg = _button(text, "pa-seg")
            if on:
                add(seg, "pa-seg-on")
            else:
                seg.set_sensitive(False)
                seg.set_tooltip_text(_("kommt in Sprint 3"))
            h.pack_start(seg, False, False, 0)
        addr.pack_start(h, False, False, 0)
        self.addr_grid = Gtk.Grid(column_spacing=16, row_spacing=6)
        addr.pack_start(self.addr_grid, False, False, 0)
        page.pack_start(addr, False, False, 0)

        two = _hbox(10)
        hide = add(_vbox(6), "pa-card")
        add(hide, "pa-pad")
        hide.pack_start(_label(_("Ausblenden"), "pa-h2"), False, False, 0)
        self.hide_list = _vbox(2)
        hide.pack_start(self.hide_list, False, False, 0)
        hide.pack_start(
            _label(_("Neue Muster: kommt (heute in config.yaml, rules.hide)."), "pa-small"), False, False, 0
        )
        two.pack_start(hide, True, True, 0)
        ren = add(_vbox(6), "pa-card")
        add(ren, "pa-pad")
        ren.pack_start(_label(_("Umbenennen"), "pa-h2"), False, False, 0)
        ren.pack_start(
            _label(_("Kommt (heute in config.yaml, rules.rename)."), "pa-small", wrap=True), False, False, 0
        )
        two.pack_start(ren, True, True, 0)
        page.pack_start(two, False, False, 0)

        own = add(_vbox(6), "pa-card")
        add(own, "pa-pad")
        oh = _hbox(10)
        oh.pack_start(_label(_("Eigene Ziele"), "pa-h2"), False, False, 0)
        oh.pack_start(_label(_("für Geräte, die sich nicht von selbst melden"), "pa-small"), False, False, 0)
        own.pack_start(oh, False, False, 0)
        own.pack_start(_label(_("Kommt (heute in config.yaml, targets)."), "pa-small"), False, False, 0)
        page.pack_start(own, False, False, 0)
        page.pack_start(Gtk.Box(), True, True, 0)
        foot = _hbox(12)
        foot.pack_start(
            _label(
                _(
                    "Gespeichert in ~/.config/pipewire-airplay-gui/config.yaml (von Hand) und settings.yaml (Programm). "
                    "Anwenden prüft die Regeln, startet nur den AirPlay-Dienst neu und geht bei einem Fehler auf den "
                    "letzten Stand zurück."
                ),
                "pa-small",
                wrap=True,
            ),
            True,
            True,
            0,
        )
        apply_btn = _button(_("Anwenden"), "pa-btn-primary")
        apply_btn.set_sensitive(False)
        apply_btn.set_tooltip_text(_("kommt mit dem Bearbeiten der Regeln (Sprint 3)"))
        foot.pack_start(apply_btn, False, False, 0)
        page.pack_start(foot, False, False, 0)
        return page

    # ---------------------------------------------------------------- Diagnose
    def _page_diagnose(self) -> Any:
        page = self._page()
        head, _sub, _l = _page_head(
            _("Diagnose"), _("Prüft ein Ziel Schritt für Schritt und sagt, woran es liegt.")
        )
        copy = _button(_("Diagnose kopieren"), "pa-btn")
        copy.set_valign(Gtk.Align.END)
        copy.connect("clicked", self._on_copy)
        head.pack_start(copy, False, False, 0)
        page.pack_start(head, False, False, 0)

        mid = _hbox(12)
        self.diag_list = _vbox(4)
        ls = Gtk.ScrolledWindow()
        ls.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        ls.set_size_request(230, 220)
        ls.add(self.diag_list)
        mid.pack_start(ls, False, False, 0)
        self.diag_card = add(_vbox(0), "pa-card")
        self.diag_steps = _vbox(0)
        self.diag_card.pack_start(self.diag_steps, False, False, 0)
        self.verdict = add(_vbox(4), "pa-verdict", "pa-verdict-idle")
        self.verdict_title = _label("", "pa-verdict-title", wrap=True)
        self.verdict_text = _label("", "pa-verdict-text", wrap=True)
        self.verdict.pack_start(self.verdict_title, False, False, 0)
        self.verdict.pack_start(self.verdict_text, False, False, 0)
        self.diag_card.pack_end(self.verdict, False, False, 0)
        # S3-11: Zombie-Ausgang des gewählten Ziels → „Neu verbinden“ direkt in der Diagnose
        self.diag_reconnect = _hbox(6)  # sitzt neben „Neu einlesen“ (Julian 13.12.)
        self.diag_reconnect_btn = _button(RECONNECT_LABEL, "pa-btn")
        self.diag_reconnect_btn.connect("clicked", self._on_diag_reconnect)
        self.diag_reconnect_spinner = Gtk.Spinner()
        self.diag_reconnect.pack_start(self.diag_reconnect_btn, False, False, 0)
        self.diag_reconnect.pack_start(self.diag_reconnect_spinner, False, False, 0)
        self.diag_reconnect.set_no_show_all(True)
        self.diag_reconnect_btn.show()
        mid.pack_start(self.diag_card, True, True, 0)
        page.pack_start(mid, False, False, 0)

        # „Live“: gewähltes Ziel, bei jedem Einlesen (5 s) neu – Zustand, Verbindung, TCP, Programme, Änderung
        live = add(_vbox(4), "pa-card")
        add(live, "pa-pad")
        live.pack_start(_label(_("LIVE"), "pa-colhead"), False, False, 0)
        self.live_grid = Gtk.Grid(column_spacing=12, row_spacing=2)
        live.pack_start(self.live_grid, False, False, 0)
        self._live_key: tuple[tuple[str, str], ...] | None = None
        hint = _hbox(8)
        self.rtsp_hint = _label(RTSP_WATCH_HINT, "pa-small", wrap=True)
        self.rtsp_hint.set_selectable(True)
        hint.pack_start(self.rtsp_hint, True, True, 0)
        self.rtsp_copy = _button(_("Befehl kopieren"), "pa-link")
        self.rtsp_copy.set_tooltip_text(_("Kopiert nur den Befehl; gestartet wird nichts."))
        self.rtsp_copy.connect("clicked", self._on_copy_rtsp)
        hint.pack_start(self.rtsp_copy, False, False, 0)
        live.pack_start(hint, False, False, 0)
        page.pack_start(live, False, False, 0)

        tools = _hbox(10)
        tools.set_homogeneous(True)
        # Mikro/Ton reparieren (aktiv): erst Plan (ändert nichts), dann Rückfrage, dann Ergebnis (gui/repair.py)
        card = add(_vbox(6), "pa-tool")
        card.pack_start(_label(_("Mikro/Ton reparieren"), "pa-tool-title", wrap=True), False, False, 0)
        card.pack_start(
            _label(
                _(
                    "Holt Mikro und den Ton von Chrome/Claude zurück, ohne PipeWire-Neustart: schaltet ein stummes "
                    "USB-Mikro einmal aus und an (mit Pegelprüfung) und startet nur die Audio-Hilfsprozesse der Apps neu."
                ),
                "pa-small",
                wrap=True,
            ),
            True,
            True,
            0,
        )
        rrow = _hbox(8)
        self.repair_btn = _button(_("Prüfen und reparieren …"), "pa-btn-primary")
        self.repair_btn.connect("clicked", lambda _b: self._actions.repair_audio())
        rrow.pack_start(self.repair_btn, False, False, 0)
        self.repair_spinner = Gtk.Spinner()
        self.repair_spinner.set_no_show_all(True)
        rrow.pack_start(self.repair_spinner, False, False, 0)
        card.pack_start(rrow, False, False, 0)
        self.repair_status = _label("", "pa-small", wrap=True)
        self.repair_status.set_no_show_all(True)
        card.pack_start(self.repair_status, False, False, 0)
        # Notfall: dezent (Link), fragt zuerst mit deutlicher Warnung
        self.restart_btn = _button(_("PipeWire neu starten …"), "pa-link")
        self.restart_btn.set_halign(Gtk.Align.START)
        self.restart_btn.set_tooltip_text(
            _("Nur wenn Reparieren nicht hilft. Alle Programme verlieren kurz den Ton.")
        )
        self.restart_btn.connect("clicked", lambda _b: self._actions.restart_audio())
        card.pack_start(self.restart_btn, False, False, 0)
        tools.pack_start(card, True, True, 0)

        card = add(_vbox(6), "pa-tool")
        card.pack_start(_label(_("AirPlay neu einlesen"), "pa-tool-title", wrap=True), False, False, 0)
        card.pack_start(
            _label(_("Startet nur den AirPlay-Dienst neu. Anderer Ton läuft weiter."), "pa-small", wrap=True),
            True,
            True,
            0,
        )
        b = _button(_("Neu einlesen"), "pa-btn-primary")
        b.set_halign(Gtk.Align.START)
        b.connect("clicked", lambda _b: self._actions.reapply())
        brow = _hbox(8)
        brow.pack_start(b, False, False, 0)
        brow.pack_start(self.diag_reconnect, False, False, 0)  # „Neu verbinden“ für das gewählte Ziel
        card.pack_start(brow, False, False, 0)
        tools.pack_start(card, True, True, 0)
        page.pack_start(tools, False, False, 0)

        eh = _hbox(10)
        eh.pack_start(_label(_("LETZTE EREIGNISSE"), "pa-colhead"), False, False, 0)
        eh.pack_start(_label(_("neueste oben, seit dem Start des Programms"), "pa-small"), False, False, 0)
        page.pack_start(eh, False, False, 0)
        self.events = add(Gtk.TextView(), "pa-events")
        self.events.set_editable(False)
        self.events.set_cursor_visible(False)
        self.events.set_monospace(True)
        self.events.set_left_margin(14)
        self.events.set_top_margin(10)
        es = add(Gtk.ScrolledWindow(), "pa-events-frame")
        es.set_vexpand(True)
        es.set_min_content_height(110)
        es.add(self.events)
        page.pack_start(es, True, True, 0)

        rep = Gtk.Expander(label=_("Bericht als Text (airplayctl status)"))
        self.view = Gtk.TextView()
        self.view.set_editable(False)
        self.view.set_monospace(True)
        rs = Gtk.ScrolledWindow()
        rs.set_min_content_height(160)
        rs.add(self.view)
        rep.add(rs)
        rep.connect("notify::expanded", self._on_report)
        self.report = rep
        page.pack_start(rep, False, False, 0)
        return page

    # ---------------------------------------------------------------- Einrichtung (Platzhalter)
    def _page_einrichtung(self) -> Any:
        page = self._page()
        head, _sub, _l = _page_head(_("Voraussetzungen prüfen"), _("Einrichtung beim ersten Start."))
        page.pack_start(head, False, False, 0)
        card = add(_vbox(8), "pa-card")
        add(card, "pa-pad")
        card.pack_start(
            _label(
                _(
                    "Kommt: Prüfliste (PipeWire, RAOP-Module, Avahi, Firewall …), fehlende Pakete mit Befehl zum "
                    "Kopieren, frühere Einrichtung abschalten. Heute im Terminal: airplayctl check bzw. "
                    "airplayctl install --yes. Kein Neustart von PipeWire nötig."
                ),
                wrap=True,
            ),
            False,
            False,
            0,
        )
        page.pack_start(card, False, False, 0)
        return page

    # ---------------------------------------------------------------- Mikro/Ton reparieren
    def set_repair_state(self, running: bool, text: str | None = None) -> None:
        """Karte „Mikro/Ton reparieren“: Spinner während Prüfen/Ausführen, danach das letzte Ergebnis (Fremdtext
        nur per ``set_text``)."""
        self.repair_btn.set_sensitive(not running)
        self.restart_btn.set_sensitive(not running)
        self.repair_spinner.set_visible(running)
        (self.repair_spinner.start if running else self.repair_spinner.stop)()
        self.repair_status.set_text(text or "")
        self.repair_status.set_visible(bool(text))

    # ---------------------------------------------------------------- Bericht / Kopieren
    def set_loader(self, loader: Any) -> None:
        self._loader = loader

    def _on_report(self, exp: Any, _p: Any) -> None:
        if exp.get_expanded() and self._loader is not None:
            self.view.get_buffer().set_text(_("Lese Status …"))
            self._loader(self.view.get_buffer().set_text)

    def load(self) -> None:
        self._on_report(self.report, None)

    def _selected_row(self) -> TargetRow | None:
        if self._model is None or not self._model.rows:
            return None
        return next((r for r in self._model.rows if r.id == self._diag_sel), self._model.rows[0])

    def _on_copy_rtsp(self, _b: Any) -> None:
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(RTSP_WATCH_CMD, -1)

    def update_live(self, row: TargetRow | None) -> None:
        """Live-Box (nur ``set_text``, Fremdtexte nie als Markup)."""
        lines = row.live if row is not None else ()
        if lines == self._live_key:
            return
        self._live_key = lines
        _clear(self.live_grid)
        if not lines:
            self.live_grid.attach(_label(_("Kein eigener Ausgang für dieses Ziel."), "pa-small"), 0, 0, 2, 1)
        for i, (k, v) in enumerate(lines):
            self.live_grid.attach(_label(k, "pa-small"), 0, i, 1, 1)
            self.live_grid.attach(_label(v, "pa-mono", wrap=True), 1, i, 1, 1)
        self.live_grid.show_all()

    def _on_diag_reconnect(self, _b: Any) -> None:
        row = self._selected_row()
        if row is not None and row.reconnect_key is not None and not row.reconnecting:
            self._actions.reconnect(row.reconnect_key)

    def copy_text(self) -> str:
        row = self._selected_row()
        return diagnosis_text(row) if row is not None else ""

    def _on_copy(self, _b: Any) -> None:
        text = self.copy_text()
        if text:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)

    # ---------------------------------------------------------------- Aktualisieren
    @property
    def rows(self) -> dict[str, TargetRowWidget]:
        return self._rows

    def invalidate(self) -> None:
        for w in self._rows.values():
            self.table.remove(w)
        self._rows.clear()

    def update(self, model: WindowModel) -> None:
        self._model = model
        self.nav_info.set_text("\n".join(model.nav_info))
        self.summary.set_text(model.summary)
        self.now.set_text(model.menu.header)
        self.infobox_text.set_text(model.infobox or "")
        self.infobox.set_visible(bool(model.infobox))
        self.pending_text.set_text(model.pending_apply or "")
        self.pending.set_visible(bool(model.pending_apply))
        self.apply_now.set_label(
            _("Jetzt anwenden (Ton setzt kurz aus)") if model.pending_force else _("Suchdienst neu starten")
        )
        self.deferred_text.set_text(model.deferred_note or "")
        self.deferred.set_visible(bool(model.deferred_note))
        self._ensure_free = model.menu.reapply_sensitive  # S3-1: nicht während ensure --refresh
        self.again.set_sensitive(self._ensure_free)
        self.adopt_now.set_sensitive(self._ensure_free and not self._applying)
        self._update_setup(model)
        if model.hints != self._hints_key:
            self._hints_key = model.hints
            _clear(self.hints)
            for h in model.hints:
                self.hints.pack_start(self._hint(h), False, False, 0)
            self.hints.show_all()
        self.only_ma.set_sensitive(model.can_quick_ma)
        self.footer.set_text(model.footer or "")
        ids = [r.id for r in model.rows]
        if list(self._rows) != ids:
            self.invalidate()
            for r in model.rows:
                w = TargetRowWidget(self._actions, r)
                self._rows[r.id] = w
                self.table.pack_start(w, False, False, 0)
            self.table.show_all()
        self.placeholder.set_visible(not model.rows)
        m = model.menu
        for r in model.rows:
            self._rows[r.id].update(r, play_bus=m.play_bus, playing=m.play_icon.endswith("pause-symbolic"))
        self._update_regeln(model)
        self._update_diagnose(model)

    def _update_setup(self, model: WindowModel) -> None:
        m = model.menu
        text = m.setup_note
        self.setup_text.set_text(text or "")  # Fremdtext (Fehlermeldung) nur per set_text
        ctx = self.setup.get_style_context()
        (ctx.add_class if m.setup_retry else ctx.remove_class)("pa-warnbox")
        (ctx.remove_class if m.setup_retry else ctx.add_class)("pa-infobox")
        self.setup_retry.set_visible(m.setup_retry)
        self.setup_reenable.set_visible(m.setup_reenable)
        self.setup_spinner.set_visible(m.setup_running)
        if m.setup_running:
            self.setup_spinner.start()
        else:
            self.setup_spinner.stop()
        self.setup.set_visible(bool(text))

    def set_applying(self, busy: bool) -> None:
        """Spinner und gesperrter Knopf, solange „Jetzt anwenden“ läuft."""
        self._applying = busy
        self.apply_now.set_sensitive(not busy)
        self.adopt_now.set_sensitive(not busy and self._ensure_free)
        self.pending_spinner.set_visible(busy)
        if busy:
            self.pending_spinner.start()
        else:
            self.pending_spinner.stop()

    def _hint(self, c: Check) -> Any:
        box = add(_hbox(10), "pa-warnbox" if c.level in ("warn", "bad") else "pa-infobox")
        box.pack_start(style.svg_image(style.SVG_WARN, 16), False, False, 0)
        box.pack_start(_label(c.text, wrap=True), True, True, 0)
        link = _button(_("Diagnose …"), "pa-link")
        link.connect("clicked", lambda _b: self.show_page("diagnose"))
        box.pack_start(link, False, False, 0)
        return box

    def _update_regeln(self, model: WindowModel) -> None:
        key = (model.addresses, model.hide_ids, model.hide_patterns, tuple(r.name for r in model.rows))
        if key == getattr(self, "_regeln_key", None):
            return
        self._regeln_key = key
        _clear(self.addr_grid)
        for col, text in enumerate((_("RECHNERNAME"), _("GEMELDET"), _("VERWENDET"), _("QUELLE"))):
            self.addr_grid.attach(_label(text, "pa-colhead"), col, 0, 1, 1)
        for i, a in enumerate(model.addresses, start=1):
            self.addr_grid.attach(_label(clean_text(a.host, 60), "pa-mono"), 0, i, 1, 1)
            rep = _vbox(0)
            for ip, why in a.reported or (("–", ""),):
                rep.pack_start(_label(clean_text(ip, 60), "pa-mono"), False, False, 0)
                if why:
                    rep.pack_start(_label(clean_text(why, 80), "pa-small"), False, False, 0)
            self.addr_grid.attach(rep, 1, i, 1, 1)
            self.addr_grid.attach(_label(clean_text(a.used, 60), "pa-mono"), 2, i, 1, 1)
            self.addr_grid.attach(_label(clean_text(a.source, 60), "pa-small"), 3, i, 1, 1)
        self.addr_grid.show_all()
        _clear(self.hide_list)
        names = {r.id: r.name for r in model.rows}
        chips: list[tuple[str, str | None]] = [(clean_text(p, 60), None) for p in model.hide_patterns]
        chips += [(clean_text(names.get(i, i), 60), i) for i in model.hide_ids]
        for text, target_id in chips:
            tag = add(_hbox(4), "pa-tag")
            tag.pack_start(_label(text, ellipsize=True), True, True, 0)
            x = _button("×", "pa-star")
            if target_id is None:
                x.set_sensitive(False)
                x.set_tooltip_text(_("Muster in config.yaml – dort entfernen"))
            else:
                x.set_tooltip_text(_("Wieder anzeigen"))
                x.connect("clicked", lambda _b, i=target_id: self._actions.set_target_shown(i, True))
            tag.pack_start(x, False, False, 0)
            line = _hbox(0)
            line.pack_start(tag, False, False, 0)
            self.hide_list.pack_start(line, False, False, 0)
        if not chips:
            self.hide_list.pack_start(_label(_("Nichts ausgeblendet."), "pa-small"), False, False, 0)
        self.hide_list.show_all()

    def _update_diagnose(self, model: WindowModel) -> None:
        if self._diag_sel not in {r.id for r in model.rows}:
            self._diag_sel = model.rows[0].id if model.rows else None
        key = (tuple((r.id, r.name, r.dot) for r in model.rows), self._diag_sel)
        if key != self._diag_key:
            self._diag_key = key
            _clear(self.diag_list)
            for r in model.rows:
                b = add(Gtk.Button(), "pa-diag-target")
                inner = _hbox(10)
                dot = style.Dot(10)
                dot.set_kind(r.dot)
                inner.pack_start(dot, False, False, 0)
                inner.pack_start(_label(r.name, ellipsize=True), True, True, 0)
                b.add(inner)
                b.set_tooltip_text(r.name)
                if r.id == self._diag_sel:
                    add(b, "pa-diag-sel")
                b.connect("clicked", lambda _b, i=r.id: self.select_diag(i))
                self.diag_list.pack_start(b, False, False, 0)
            self.diag_list.show_all()
        row = self._selected_row()
        _set_reconnect(self.diag_reconnect, self.diag_reconnect_btn, self.diag_reconnect_spinner, row)
        self.update_live(row)
        steps_key = (row.steps, row.verdict) if row is not None else None
        if steps_key != getattr(self, "_steps_key", 0):
            self._steps_key = steps_key
            _clear(self.diag_steps)
            for st in row.steps if row is not None else ():
                line = add(_hbox(10), "pa-step")
                ic = add(_label(STEP_ICON[st.kind], xalign=0.5), "pa-ic", f"pa-ic-{st.kind}")
                ic.set_size_request(24, 22)
                ic.set_valign(Gtk.Align.CENTER)
                line.pack_start(ic, False, False, 0)
                line.pack_start(_sized(_label(st.label, "pa-step-label"), 140), False, False, 0)
                line.pack_start(_label(st.detail, "pa-mono", ellipsize=True), True, True, 0)
                self.diag_steps.pack_start(line, False, False, 0)
            self.diag_steps.show_all()
            v = row.verdict if row is not None else None
            self.verdict_title.set_text(v.title if v else _("Kein Ziel gewählt"))
            self.verdict_text.set_text(v.text if v else "")
            style.set_classes(self.verdict, "pa-verdict-", v.level if v else "idle")
        buf = self.events.get_buffer()
        text = "\n".join(reversed(model.events)) if model.events else _("Noch keine Ereignisse.")
        if buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False) != text:
            buf.set_text(text)

    def select_diag(self, target_id: str) -> None:
        self._diag_sel = target_id
        self._diag_key = None
        if self._model is not None:
            self._update_diagnose(self._model)
