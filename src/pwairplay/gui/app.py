"""Gtk.Application des Tray-Programms (einzige Instanz, App-ID io.github.dajuly20.PipewireAirplayGui).

- Start: Variante wählen (A/B/Fenster), Zustand einlesen, danach alle 5 s und beim Öffnen von Menü/Popup.
- Zweiter Start: die laufende Instanz zeigt das Statusfenster (``activate``).
- Alles Langsame läuft als ``Op`` über den Runner im GLib-Hauptloop; keine Threads.
"""

from __future__ import annotations

import os
import signal
import sys
from dataclasses import replace
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from pwairplay.errors import PwairplayError  # noqa: E402
from pwairplay.gui import icons  # noqa: E402
from pwairplay.gui.tray import select  # noqa: E402
from pwairplay.gui.window import StatusWindow  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.tray import (  # noqa: E402
    APP_ID,
    IconState,
    MenuModel,
    TrayMonitor,
    build_menu,
    find_airplayctl,
    live_context,
)

REFRESH_S = 5
AFTER_ACTION_MS = 500
MENU_REFRESH_MIN_US = 1_500_000


def _log(text: str) -> None:
    print(f"pipewire-airplay-gui: {text}", file=sys.stderr, flush=True)


class TrayApp(Gtk.Application):  # type: ignore[misc]
    def __init__(self) -> None:
        flags = getattr(Gio.ApplicationFlags, "DEFAULT_FLAGS", Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=APP_ID, flags=flags)
        self.variant: select.Variant = "window"
        self.frontend: Any = None
        self.window: StatusWindow | None = None
        self.monitor: TrayMonitor | None = None
        self._activated = False
        self._error: str | None = None
        self._busy_text: str | None = None
        self._last_menu_refresh = 0
        self._held = False

    # ---------------------------------------------------------------- Lebenszyklus
    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self.monitor = TrayMonitor(live_context(), airplayctl=find_airplayctl(os.environ, sys.argv[0]))
        probe = select.probe(os.environ)
        self.variant = select.choose_variant(probe)
        own = icons.own_icon_dir()
        if own is not None:  # Fenster-Icon = rote Note wie im Tray
            Gtk.Window.set_default_icon_from_file(icons.icon_path_or_name(IconState.IDLE))
        self._start_frontend()
        # GAction „quit“: airplayctl uninstall beendet den Tray darüber (org.gtk.Actions.Activate), ohne Kill.
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_a: self.quit())
        self.add_action(quit_action)
        GLib.timeout_add_seconds(REFRESH_S, self._tick)
        for sig in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_signal)
        self.refresh(full=True)

    def _start_frontend(self) -> None:
        try:
            if self.variant == "a":
                from pwairplay.gui.tray.xapp import XAppTray

                self.frontend = XAppTray(self)
            elif self.variant == "b":
                from pwairplay.gui.tray.indicator import IndicatorTray

                self.frontend = IndicatorTray(self)
        except Exception as exc:  # noqa: BLE001 - Rückfall: Fenster statt unsichtbar laufen
            _log(f"Tray {self.variant} nicht möglich ({exc}), öffne Fenster")
            self.variant, self.frontend = "window", None
        _log(f"Variante {self.variant}")
        if self.frontend is not None and not self._held:
            self.hold()
            self._held = True

    def do_activate(self) -> None:
        first = not self._activated
        self._activated = True
        if first and self.frontend is not None:
            return  # nur das Tray-Symbol
        self.show_status()

    def do_shutdown(self) -> None:
        if self.frontend is not None:
            self.frontend.destroy()
        Gtk.Application.do_shutdown(self)

    def _on_signal(self) -> bool:
        self.quit()
        return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

    def _refresh_once(self) -> bool:
        self.refresh()
        return False

    def _tick(self) -> bool:
        self.refresh()
        return GLib.SOURCE_CONTINUE  # type: ignore[no-any-return]

    # ---------------------------------------------------------------- Zustand
    def refresh(self, *, full: bool = False) -> None:
        mon = self.monitor
        if mon is None:
            return
        op = mon.refresh(full=full)

        def done(o: Any) -> None:
            exc = o.exception()
            if exc is not None:
                _log(f"Einlesen fehlgeschlagen: {exc}")
            self._render()

        op.add_done(done)

    def _model(self) -> MenuModel | None:
        if self.monitor is None:
            return None
        model = build_menu(self.monitor.state)
        extra = tuple(t for t in (self._busy_text, self._error) if t)
        if extra:
            model = replace(model, problems=extra + model.problems)
        return model

    def _render(self) -> None:
        model = self._model()
        if model is None:
            return
        if self.frontend is not None:
            self.frontend.update(model)
        if self.window is not None:
            self.window.update(model)

    def _after_action(self, what: str, op: Any) -> None:
        def done(o: Any) -> None:
            exc = o.exception()
            errors = [] if exc is not None else o.result()
            if exc is not None:
                self._error = _("{what} fehlgeschlagen: {detail}").format(what=what, detail=exc)
            elif isinstance(errors, list) and errors:
                self._error = _("{what}: {detail}").format(what=what, detail="; ".join(errors))
            else:
                self._error = None
            if self._error:
                _log(self._error)
                self._invalidate()
            GLib.timeout_add(AFTER_ACTION_MS, self._refresh_once)

        op.add_done(done)

    def _invalidate(self) -> None:
        if self.frontend is not None:
            self.frontend.invalidate()
        if self.window is not None:
            self.window.invalidate()

    # ---------------------------------------------------------------- TrayActions
    def play_pause(self, bus_name: str) -> None:
        if self.monitor is not None:
            self._after_action(_("Abspielen/Pause"), self.monitor.play_pause(bus_name))

    def disconnect(self) -> None:
        if self.monitor is not None:
            self._after_action(_("Trennen"), self.monitor.disconnect())

    def select_output(self, key: str) -> None:
        if self.monitor is not None:
            self._after_action(_("Ausgang wählen"), self.monitor.select_output(key))

    def scroll_volume(self, steps: int) -> None:
        if self.monitor is None:
            return
        op = self.monitor.change_volume(steps)
        if op is not None:
            self._render()
            self._after_action(_("Lautstärke"), op)

    def set_volume(self, node_id: int, value: float) -> None:
        if self.monitor is not None:
            self._after_action(_("Lautstärke"), self.monitor.set_volume(node_id, value))

    def reapply(self) -> None:
        mon = self.monitor
        if mon is None or self._busy_text:
            return
        self._busy_text = _("Neu einlesen läuft …")
        self._render()
        op = mon.reapply()

        def done(o: Any) -> None:
            self._busy_text = None
            exc = o.exception()
            if exc is not None:
                self._error = _("Neu einlesen fehlgeschlagen: {detail}").format(detail=exc)
            elif not o.result().ok:
                tail = (o.result().stderr or o.result().stdout).strip().splitlines()[-3:]
                self._error = _("Neu einlesen fehlgeschlagen: {detail}").format(detail=" / ".join(tail))
            else:
                self._error = None
            if self._error:
                _log(self._error)
            self.refresh(full=True)

        op.add_done(done)

    def show_status(self) -> None:
        if self.window is None:
            self.window = StatusWindow(self, self, with_controls=self.frontend is None)
            self.window.set_loader(self._load_status)
            self.window.connect("delete-event", self._on_window_delete)
        self.window.show_all()
        self.window.present()
        self.window.load()
        self._render()

    def _load_status(self, callback: Any) -> None:
        if self.monitor is None:
            return
        op = self.monitor.status_text()

        def done(o: Any) -> None:
            exc = o.exception()
            callback(str(exc) if exc is not None else o.result())

        op.add_done(done)

    def _on_window_delete(self, *_a: Any) -> bool:
        if self.frontend is None:
            return False  # ohne Tray: Fenster schließen beendet das Programm
        if self.window is not None:
            self.window.hide()
        return True

    def refresh_now(self) -> None:
        now = GLib.get_monotonic_time()
        if now - self._last_menu_refresh >= MENU_REFRESH_MIN_US:
            self._last_menu_refresh = now
            self.refresh()

    def quit_app(self) -> None:
        self.quit()

    def tray_lost(self) -> None:
        _log("Tray-Bereich weg, öffne Fenster")
        if self.frontend is not None:
            self.frontend.destroy()
            self.frontend = None
        if self._held:
            self.release()
            self._held = False
        if self.window is not None:
            self.window.destroy()  # altes Fenster (ohne Steuerfeld) weg, neues mit Steuerfeld
        self.window = None
        self.show_status()


def run(argv: list[str]) -> int:
    app = TrayApp()
    try:
        return int(app.run(argv))
    except PwairplayError as exc:
        _log(str(exc))
        return 1
