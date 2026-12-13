"""Textmenü aus dem MenuModel (Variante B, Rechtsklick in Variante A). Nur Anzeige und Weiterleitung."""

from __future__ import annotations

import warnings
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

from pwairplay.gui.tray import TrayActions  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.tray import (  # noqa: E402
    ADOPT_LABEL,
    ICON_EJECT,
    ICON_QUIT,
    ICON_REFRESH,
    RECONNECT_LABEL,
    MenuModel,
)

ICON_WARNING = "dialog-warning-symbolic"
ICON_WINDOW = "window-new-symbolic"
ICON_REPAIR = "audio-input-microphone-symbolic"


def _escape(label: str, mnemonic: bool) -> str:
    # dbusmenu (AppIndicator) liest „_“ als Tastenkürzel; fremde Namen sollen es nicht verschlucken.
    return label.replace("_", "__") if mnemonic else label


def _item(label: str, icon: str | None, mnemonic: bool) -> Any:
    if icon is None:
        item = Gtk.MenuItem(label=_escape(label, mnemonic), use_underline=mnemonic)
        return item
    with warnings.catch_warnings():  # Gtk.ImageMenuItem ist veraltet, aber nur so kommen Symbole in dbusmenu
        warnings.simplefilter("ignore")
        item = Gtk.ImageMenuItem(label=_escape(label, mnemonic), use_underline=mnemonic)
        item.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
        item.set_always_show_image(True)
    return item


def build_menu(model: MenuModel, actions: TrayActions, *, mnemonic: bool) -> Any:
    """Gtk.Menu nach ADR-0004 Abschnitt 4. ``mnemonic=True`` für AppIndicator (Unterstriche schützen)."""
    menu = Gtk.Menu()

    def add(item: Any) -> Any:
        menu.append(item)
        return item

    head = add(_item(model.header, None, mnemonic))
    head.set_sensitive(False)
    for text in model.problems:
        add(_item(text, ICON_WARNING, mnemonic)).set_sensitive(False)
    for rc in model.reconnect:  # S3-11: Zombie-Ausgang → „<Name> neu verbinden“
        rec = add(_item(rc.label, ICON_REFRESH, mnemonic))
        rec.set_sensitive(model.reconnect_sensitive and not rc.running)
        rec.connect("activate", lambda _w, k=rc.key: actions.reconnect(k))
    # R-10: „AirPlay wird eingerichtet …“ / „Einrichtung fertig“ (ein Fehlertext steht schon in problems)
    if (
        model.setup_note and not model.setup_retry
    ):  # auch „AirPlay ist abgeschaltet …“ (neutral, ohne Warnsymbol)
        note = add(_item(model.setup_note, ICON_REFRESH if model.setup_running else None, mnemonic))
        note.set_sensitive(False)
    if model.setup_retry:
        add(_item(_("Einrichtung erneut versuchen"), ICON_REFRESH, mnemonic)).connect(
            "activate", lambda _w: actions.retry_setup()
        )
    if model.setup_reenable:
        add(_item(_("Wieder einschalten"), ICON_REFRESH, mnemonic)).connect(
            "activate", lambda _w: actions.reenable_setup()
        )

    if model.deferred_note:  # S3-1: Neustart aufgeschoben (AirPlay belegt)
        add(_item(model.deferred_note, None, mnemonic)).set_sensitive(False)
        adopt = add(_item(ADOPT_LABEL, ICON_REFRESH, mnemonic))
        adopt.connect("activate", lambda _w: actions.adopt_now())
        adopt.set_sensitive(model.reapply_sensitive)

    play = add(_item(model.play_label, model.play_icon, mnemonic))
    play.set_sensitive(model.play_sensitive)
    bus = model.play_bus
    if bus is not None:
        play.connect("activate", lambda _w: actions.play_pause(bus))
    disc = add(_item(model.disconnect_label, ICON_EJECT, mnemonic))
    disc.set_sensitive(model.disconnect_sensitive)
    disc.connect("activate", lambda _w: actions.disconnect())
    if model.reconnect_all:  # RECONNECT_ALWAYS: „Neu verbinden ▸“ mit allen eigenen airplay.*-Ausgängen
        sub = Gtk.Menu()
        for rc in model.reconnect_all:  # der aktive zuerst
            it = _item(rc.label, None, mnemonic)
            it.set_sensitive(model.reconnect_sensitive and not rc.running)
            it.connect("activate", lambda _w, k=rc.key: actions.reconnect(k))
            sub.append(it)
        parent = add(_item(RECONNECT_LABEL, ICON_REFRESH, mnemonic))
        parent.set_submenu(sub)
        menu.reconnect_menu = sub  # für Tests

    add(Gtk.SeparatorMenuItem())
    add(_item(_("Ausgang"), None, mnemonic)).set_sensitive(False)
    group: Any = None
    for entry in model.outputs:
        radio = Gtk.RadioMenuItem(label=_escape(entry.label, mnemonic), use_underline=mnemonic)
        if group is None:
            group = radio
        else:
            radio.join_group(group)
        radio.set_active(entry.active)
        radio.set_sensitive(entry.sensitive)
        key = entry.key

        def toggled(w: Any, key: str = key) -> None:
            if w.get_active():
                actions.select_output(key)

        radio.connect("toggled", toggled)
        add(radio)
    if group is not None and not any(e.active for e in model.outputs):
        # Kein Eintrag ist Standardausgang: unsichtbarer Platzhalter trägt die Auswahl (GTK hält immer einen aktiv).
        placeholder = Gtk.RadioMenuItem()
        placeholder.join_group(group)
        placeholder.set_active(True)
        menu.placeholder = placeholder

    add(Gtk.SeparatorMenuItem())
    add(_item(_("Kein Ton? Reparieren …"), ICON_REPAIR, mnemonic)).connect(
        "activate", lambda _w: actions.repair_audio()
    )
    add(_item(_("PipeWire neu starten …"), None, mnemonic)).connect(
        "activate",
        lambda _w: actions.restart_audio(),  # fragt zuerst mit Warnung
    )
    again = add(_item(_("Neu einlesen"), ICON_REFRESH, mnemonic))
    again.connect("activate", lambda _w: actions.reapply())
    again.set_sensitive(model.reapply_sensitive)  # nicht während ensure --refresh (S3-1)
    status = add(_item(_("Fenster öffnen …"), ICON_WINDOW, mnemonic))
    status.connect("activate", lambda _w: actions.open_window())
    add(_item(_("Beenden"), ICON_QUIT, mnemonic)).connect("activate", lambda _w: actions.quit_app())
    menu.connect("show", lambda _w: actions.refresh_now())
    menu.show_all()
    menu.status_item = status  # für set_secondary_activate_target
    return menu
