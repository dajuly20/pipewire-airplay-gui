"""Dialog für „Mikro/Ton reparieren“ und „PipeWire neu starten …“ (Anzeige von :class:`RepairFlow`).

Ein eigenes kleines Fenster, damit es auch aus dem Tray (ohne Hauptfenster) erscheint. Zustände: prüfen/läuft
(Spinner), Rückfrage ([Reparieren]/[PipeWire neu starten] + [Abbrechen]), Ergebnis ([Schließen]). Blockiert den
GTK-Loop nie (kein ``Gtk.Dialog.run``). Alle Texte – auch Gerätenamen und Fehlermeldungen von airplayctl – nur
per ``set_text``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from pwairplay.gui import style  # noqa: E402
from pwairplay.gui.style import add  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.repair import Outcome  # noqa: E402

MARK_OK = "●"
MARK_WARN = "▲"


class RepairDialog(Gtk.Window):  # type: ignore[misc]
    """Erfüllt :class:`pwairplay.monitor.repair.RepairView`."""

    def __init__(self, parent: Any = None, on_cancel: Callable[[], None] | None = None) -> None:
        super().__init__(title=_("Mikro/Ton reparieren"))
        style.install_css()
        if parent is not None:
            self.set_transient_for(parent)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_default_size(460, -1)
        self.set_resizable(False)
        self._on_cancel = on_cancel
        self._on_ok: Callable[[], None] | None = None
        self.state = "idle"  # busy | question | result

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("start", "end", "top", "bottom"):
            getattr(box, f"set_margin_{side}")(18)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.spinner = Gtk.Spinner()
        self.spinner.set_no_show_all(True)
        head.pack_start(self.spinner, False, False, 0)
        self.mark = Gtk.Label()
        self.mark.set_no_show_all(True)
        head.pack_start(self.mark, False, False, 0)
        self.title_label = add(Gtk.Label(xalign=0.0), "pa-h2")
        self.title_label.set_line_wrap(True)
        head.pack_start(self.title_label, True, True, 0)
        box.pack_start(head, False, False, 0)
        self.text = Gtk.Label(xalign=0.0)
        self.text.set_line_wrap(True)
        self.text.set_selectable(True)
        self.text.set_max_width_chars(60)
        self.text.set_no_show_all(True)
        box.pack_start(self.text, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        self.cancel_btn = add(Gtk.Button(label=_("Abbrechen")), "pa-btn")
        self.cancel_btn.connect("clicked", self._on_cancel_clicked)
        self.ok_btn = add(Gtk.Button(label=_("Reparieren")), "pa-btn-primary")
        self.ok_btn.connect("clicked", self._on_ok_clicked)
        self.ok_btn.set_no_show_all(True)
        self.cancel_btn.set_no_show_all(True)
        buttons.pack_start(self.cancel_btn, False, False, 0)
        buttons.pack_start(self.ok_btn, False, False, 0)
        box.pack_start(buttons, False, False, 0)
        self.add(box)
        self.connect("delete-event", self._on_delete)

    # ---------------------------------------------------------------- RepairView
    def busy(self, title: str, text: str) -> None:
        self.state = "busy"
        self._on_ok = None
        self._set(title, text)
        self.mark.hide()
        self.spinner.show()
        self.spinner.start()
        self.ok_btn.hide()
        self.cancel_btn.hide()  # läuft schon; Fenster schließen blendet es nur aus
        self._present()

    def question(self, title: str, text: str, ok_label: str, on_ok: Callable[[], None], danger: bool) -> None:
        self.state = "question"
        self._on_ok = on_ok
        self._set(title, text)
        self.spinner.stop()
        self.spinner.hide()
        self.mark.set_text(MARK_WARN if danger else "")
        self.mark.set_visible(danger)
        self.ok_btn.set_label(ok_label)
        ctx = self.ok_btn.get_style_context()
        # Gefährliche Aktion nicht als Hauptknopf hervorheben; Abbrechen ist vorausgewählt.
        (ctx.remove_class if danger else ctx.add_class)("pa-btn-primary")
        (ctx.add_class if danger else ctx.remove_class)("pa-btn")
        self.ok_btn.show()
        self.cancel_btn.set_label(_("Abbrechen"))
        self.cancel_btn.show()
        self._present()
        (self.cancel_btn if danger else self.ok_btn).grab_focus()

    def result(self, outcome: Outcome) -> None:
        self.state = "result"
        self._on_ok = None
        self._set(outcome.title, outcome.text)
        self.spinner.stop()
        self.spinner.hide()
        self.mark.set_text(MARK_OK if outcome.ok else MARK_WARN)  # Zustand nicht nur über Farbe
        self.mark.show()
        self.ok_btn.hide()
        self.cancel_btn.set_label(_("Schließen"))
        self.cancel_btn.show()
        self._present()
        self.cancel_btn.grab_focus()

    # ---------------------------------------------------------------- intern
    def _set(self, title: str, text: str) -> None:
        self.title_label.set_text(title)
        self.text.set_text(text)
        self.text.set_visible(bool(text))

    def _present(self) -> None:
        self.show()
        self.get_child().show_all()
        self.present()

    def _on_ok_clicked(self, _b: Any) -> None:
        cb, self._on_ok = self._on_ok, None
        if cb is not None and self.state == "question":
            cb()

    def _on_cancel_clicked(self, _b: Any) -> None:
        self._close()

    def _on_delete(self, *_a: Any) -> bool:
        self._close()
        return True  # nur ausblenden; das Fenster wird wiederverwendet

    def _close(self) -> None:
        if self.state == "question" and self._on_cancel is not None:
            self._on_cancel()
        if self.state != "busy":
            self.state = "idle"
        self._on_ok = None
        self.hide()
