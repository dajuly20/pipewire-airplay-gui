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
from pwairplay.gui.window import MainWindow  # noqa: E402
from pwairplay.i18n import _  # noqa: E402
from pwairplay.monitor.repair import Outcome, RepairFlow, outcome_event  # noqa: E402
from pwairplay.monitor.tray import (  # noqa: E402
    APP_ID,
    IconState,
    MenuModel,
    TrayMonitor,
    build_menu,
    find_airplayctl,
    live_context,
    visibility_outcome,
)
from pwairplay.monitor.window import (  # noqa: E402
    Check,
    build_popup,
    build_window,
    pending_visibility,
    with_pending,
)

REFRESH_S = 5
AFTER_ACTION_MS = 500
MENU_REFRESH_MIN_US = 1_500_000
#: R-10: „Einrichtung fertig“ so lange zeigen, dann ausblenden
SETUP_NOTE_S = 20


def _log(text: str) -> None:
    print(f"pipewire-airplay-gui: {text}", file=sys.stderr, flush=True)


class TrayApp(Gtk.Application):  # type: ignore[misc]
    def __init__(self) -> None:
        flags = getattr(Gio.ApplicationFlags, "DEFAULT_FLAGS", Gio.ApplicationFlags.FLAGS_NONE)
        super().__init__(application_id=APP_ID, flags=flags)
        self.variant: select.Variant = "window"
        self.frontend: Any = None
        self.window: MainWindow | None = None
        self.monitor: TrayMonitor | None = None
        self._activated = False
        self._error: str | None = None
        self._busy_text: str | None = None
        self._last_menu_refresh = 0
        self._held = False
        self._vis_running = False
        self._busy_outputs: tuple[str, ...] = ()  # S2-16: Ausgänge mit laufendem Ton (aus hide/show --json)
        self._applying = False
        self._wait: str | None = None  # S2-16: "busy" | "restart" | None (Grund aus der letzten Meldung)
        self._vis_pending: dict[str, bool] = {}
        self._vis_all = False
        self._repair_dialog: Any = None
        self._repair_flow: RepairFlow | None = None
        self._repair_note: str | None = None  # letztes Ergebnis für die Karte im Fenster

    # ---------------------------------------------------------------- Lebenszyklus
    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self.monitor = TrayMonitor(live_context(), airplayctl=find_airplayctl(os.environ, sys.argv[0]))
        self.monitor.on_deferred_cleared = self._deferred_cleared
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
        self.open_window()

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
            self._maybe_setup()

        op.add_done(done)

    # ---------------------------------------------------------------- Einrichtung beim Start (R-10)
    def _maybe_setup(self) -> None:
        """Nichts eingerichtet (Paket frisch installiert, Tray per /etc/xdg/autostart oder Startmenü)? Dann die
        Einrichtung einmal pro Start selbst anstoßen – ohne Rückfrage, weil PipeWire nie neu startet."""
        mon = self.monitor
        if mon is None:
            return
        op = mon.auto_setup()
        if op is not None:
            self._watch_setup(op)
            return
        named = mon.auto_name_new()  # neues Gerät über die Auffangregel → eigener Ausgang airplay.<id>
        if named is not None:
            named.add_done(lambda _o: self.refresh(full=True))
            return
        if self._applying or self._busy_text or self._vis_running or self._repair_running():
            return  # läuft schon ein apply/hide/show/repair: nicht dazwischen nachholen oder neu verbinden
        retried = mon.retry_deferred()  # S3-1: aufgeschobenen Neustart nachholen, sobald AirPlay frei ist
        if retried is not None:
            retried.add_done(lambda _o: self.refresh(full=True))
            return
        # S3-11: Zombie-Ausgang ≥ 30 s (ZOMBIE_GRACE_S) → einmal neu verbinden (gedrosselt, höchstens 3 Versuche in Folge)
        healed = mon.auto_reconnect()
        if healed is not None:
            self._watch_reconnect(healed)

    def _repair_running(self) -> bool:
        return self._repair_flow is not None and self._repair_flow.running

    # ---------------------------------------------------------------- S3-11: Neu verbinden
    def reconnect(self, key: str) -> None:
        """Knopf „Neu verbinden“ (Popup, Fenster, Diagnose, Menü): ``airplayctl reconnect <id> --json``. Nicht
        parallel zu einem anderen reconnect, apply, hide/show oder repair."""
        mon = self.monitor
        if mon is None or self._applying or self._busy_text or self._vis_running or self._repair_running():
            self._render()
            return
        op = mon.reconnect(key)
        if op is None:
            self._render()
            return
        self._watch_reconnect(op)

    def _watch_reconnect(self, op: Any) -> None:
        self._render()  # Spinner an

        def done(o: Any) -> None:
            exc = o.exception()
            if exc is not None:
                _log(f"Neu verbinden: {exc}")
            elif not o.result().ok:
                _log(f"Neu verbinden fehlgeschlagen: {o.result().name} – {o.result().error}")
            if self.frontend is not None:
                self.frontend.invalidate()
            self.refresh(full=True)  # frischer Zustand (link) gleich danach

        op.add_done(done)

    def retry_setup(self) -> None:
        """Knopf „Erneut versuchen“ nach fehlgeschlagener Einrichtung (nur auf Klick, kein Schleifen-Retry)."""
        mon = self.monitor
        if mon is None or (mon.state.setup is not None and mon.state.setup.running):
            return
        self._watch_setup(mon.run_setup())

    def reenable_setup(self) -> None:
        """Knopf „Wieder einschalten“ nach ``airplayctl uninstall`` (nur auf Klick): ``airplayctl install --yes``."""
        mon = self.monitor
        if mon is None or (mon.state.setup is not None and mon.state.setup.running):
            return
        self._watch_setup(mon.reenable())

    # ---------------------------------------------------------------- Mikro/Ton reparieren, Notfall-Neustart
    def _flow(self) -> RepairFlow | None:
        """Dialog + Ablauf (einmal angelegt, wiederverwendet). Elternfenster: das Hauptfenster, wenn sichtbar."""
        if self.monitor is None:
            return None
        from pwairplay.gui.repair import RepairDialog

        parent = self.window if self.window is not None and self.window.get_visible() else None
        if self._repair_dialog is None:
            self._repair_dialog = RepairDialog(parent, on_cancel=self._repair_cancelled)
            # nicht add_window: ein ausgeblendeter Dialog soll das Beenden ohne Tray nicht aufhalten
            self._repair_flow = RepairFlow(self.monitor, self._repair_dialog, on_finish=self._repair_finished)
        elif self._repair_flow is not None and not self._repair_flow.running:
            self._repair_dialog.set_transient_for(parent)
        return self._repair_flow

    def repair_audio(self) -> None:
        """„Mikro/Ton reparieren“ (Fenster, Popup, Menü): erst Plan, dann Rückfrage, dann ausführen."""
        flow = self._flow()
        if flow is None:
            return
        if flow.start_repair():
            self._set_repair_card(True, None)
        else:
            self._repair_dialog.present()  # läuft schon: Dialog nach vorn

    def restart_audio(self) -> None:
        """„PipeWire neu starten …“: nur die Rückfrage mit Warnung; ausgeführt wird erst nach Bestätigung."""
        flow = self._flow()
        if flow is None:
            return
        if flow.start_restart():
            self._set_repair_card(True, None)
        else:
            self._repair_dialog.present()

    def _repair_cancelled(self) -> None:
        if self._repair_flow is not None:
            self._repair_flow.cancel()
        self._set_repair_card(False, self._repair_note)

    def _repair_finished(self, outcome: Outcome) -> None:
        self._repair_note = outcome_event(outcome)
        _log(self._repair_note)
        self._set_repair_card(False, self._repair_note)
        self._render()
        GLib.timeout_add(AFTER_ACTION_MS, self._refresh_once)

    def _set_repair_card(self, running: bool, text: str | None) -> None:
        if self.window is not None:
            self.window.set_repair_state(running, text)

    def _watch_setup(self, op: Any) -> None:
        self._render()

        def done(o: Any) -> None:
            exc = o.exception()
            status = None if exc is not None else o.result()
            if exc is not None:
                _log(f"Einrichtung: {exc}")
            elif status is not None and status.failed:
                _log(status.text)
            if status is not None and not status.failed:
                GLib.timeout_add_seconds(SETUP_NOTE_S, self._clear_setup_note)
            self.refresh(full=True)

        op.add_done(done)

    def _clear_setup_note(self) -> bool:
        if self.monitor is not None:
            self.monitor.clear_setup_note()
            self._render()
        return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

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
        if self.frontend is not None and self.monitor is not None:
            self.frontend.update(
                model, build_popup(self.monitor.state, model, self._busy_outputs, self._wait)
            )
        if self.window is not None and self.monitor is not None and self.window.get_visible():
            state = self.monitor.state
            wm = with_pending(
                build_window(state, self._busy_outputs, self._wait), self._vis_pending, all_rows=self._vis_all
            )
            if wm.pending_apply is None:
                self._busy_outputs, self._wait = (), None  # nichts steht mehr aus
            extra = tuple(Check("warn", t) for t in (self._busy_text, self._error) if t)
            self.window.update(replace(wm, menu=model, hints=extra + wm.hints))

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
            if self.monitor is not None and what != _("Lautstärke"):
                self.monitor.log_event(_("aktion"), what + (f" – {self._error}" if self._error else " – ok"))
            if self._error:
                _log(self._error)
                self._invalidate()
            GLib.timeout_add(AFTER_ACTION_MS, self._refresh_once)

        op.add_done(done)

    def _invalidate(self) -> None:
        if self.frontend is not None:
            self.frontend.invalidate()
        # Fenster-Zeilen nicht neu bauen: sie übernehmen den echten Stand beim nächsten update (Diagnose bleibt auf).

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

    def _deferred_cleared(self) -> None:
        """S3-1: Aufschub erledigt → Belegt-Meldung aus „Jetzt übernehmen“ verwerfen (sonst böte die nächste orange
        Leiste unnötig --force an). Wartet noch ein Aus-/Einblenden (S2-16), bleibt sie."""
        if self.monitor is not None and not pending_visibility(self.monitor.state):
            self._busy_outputs, self._wait = (), None

    def reapply(self) -> None:
        mon = self.monitor
        if mon is None or self._busy_text or mon.ensure_running:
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
                res = o.result()
                if res.note:
                    mon.log_event(_("standard"), res.note)
                detail = (
                    _("über {outs} läuft Ton").format(outs=", ".join(res.busy_outputs))
                    if res.busy_outputs
                    else res.error
                )
                self._error = _("Neu einlesen fehlgeschlagen: {detail}").format(detail=detail)
            else:
                if o.result().note:
                    mon.log_event(_("standard"), o.result().note)
                self._error = None
            mon.log_event("apply", self._error or _("Neu eingelesen – ok"))
            if self._error:
                _log(self._error)
            self.refresh(full=True)

        op.add_done(done)

    def open_window(self, page: str | None = None) -> None:
        if self.window is None:
            self.window = MainWindow(self, self, no_tray=self.frontend is None)
            self.window.set_loader(self._load_status)
            self.window.connect("delete-event", self._on_window_delete)
        self.window.show_all()
        if self.monitor is not None:
            self.window.set_mixer_available(self.monitor.pavucontrol_path())
        running = self._repair_flow is not None and self._repair_flow.running
        self.window.set_repair_state(running, self._repair_note)
        if page:
            self.window.show_page(page)
        self.window.present()
        self.window.load()
        self._render()  # nach show_all: Knöpfe je Zeile wieder nach Modell
        self.refresh_now()

    # ---------------------------------------------------------------- Ziele aus-/einblenden (S2-9)
    def _visibility(self, args: list[str], *, target: str | None = None, shown: bool | None = None) -> None:
        mon = self.monitor
        if mon is None or self._busy_text or self._vis_running:
            self._render()  # ★ zurück auf den echten Stand (es läuft schon etwas)
            return
        self._vis_running = True
        if target is not None and shown is not None:
            self._vis_pending = {target: shown}  # gewünschten Wert halten, Zeile ausgegraut
        else:
            self._vis_all = True
        self._busy_text = _("Speichern und neu einlesen …")
        self._render()

        def done(o: Any) -> None:
            self._busy_text = None
            exc = o.exception()
            if exc is not None:
                self._error = _("Anzeigen/Ausblenden fehlgeschlagen: {detail}").format(detail=exc)
            else:
                outcome = visibility_outcome(o.result())
                mon.note_apply_output(o.result())  # S3-1: Brücken, Routing nach dem Neustart
                if outcome.note:
                    mon.log_event(_("standard"), outcome.note)
                self._busy_outputs, self._wait = outcome.busy_outputs, outcome.wait
                # Wartet es wegen laufendem Ton, zeigt die orange Leiste das (mit „Jetzt anwenden“), kein Fehler;
                # „nicht entfernt“ (Grund restart) steht als Hinweis da und die Leiste bietet „Suchdienst neu starten“.
                self._error = None if outcome.busy else outcome.message
            mon.log_event(
                " ".join(args[:1]) or "hide/show",
                " ".join(args[1:]) + (f" – {self._error}" if self._error else " – ok"),
            )
            if self._error:
                _log(self._error)
                if self.frontend is not None:
                    self.frontend.invalidate()  # Fenster-Zeilen bleiben (aufgeklappte Diagnose)

            def finished(_o: Any) -> None:
                self._vis_running, self._vis_pending, self._vis_all = False, {}, False
                self._render()

            self.refresh(full=True)
            assert self.monitor is not None
            self.monitor.refresh(full=True).add_done(finished)

        mon.change_visibility(args).add_done(done)

    def open_mixer(self) -> None:
        mon = self.monitor
        if mon is None:
            return

        def done(o: Any) -> None:
            exc = o.exception()
            self._error = str(exc) if exc is not None else o.result()
            if exc is not None:
                mon.log_event(_("fehler"), str(exc))
            self._render()

        mon.open_mixer().add_done(done)

    def apply_now(self) -> None:
        """S2-16: ausstehendes Aus-/Einblenden anwenden: belegt → ``apply --yes --force`` („Jetzt anwenden (Ton
        setzt kurz aus)“), sonst ``apply --yes`` („Suchdienst neu starten“)."""
        mon = self.monitor
        if mon is None or self._applying:
            return
        self._applying = True
        if self.window is not None:
            self.window.set_applying(True)

        def done(o: Any) -> None:
            self._applying = False
            if self.window is not None:
                self.window.set_applying(False)
            exc = o.exception()
            if exc is not None:
                self._error = _("Anwenden fehlgeschlagen: {detail}").format(detail=exc)
            else:
                res = o.result()
                if res.note:
                    mon.log_event(_("standard"), res.note)
                if res.ok:
                    self._error, self._busy_outputs, self._wait = None, (), None
                elif res.busy_outputs:  # Neustart war belegt → jetzt „Jetzt anwenden (Ton setzt kurz aus)“
                    self._error, self._busy_outputs, self._wait = None, res.busy_outputs, "busy"
                else:
                    self._error = _("Anwenden fehlgeschlagen: {detail}").format(detail=res.error)
                    if res.not_removed:
                        self._wait = "restart"
            self.refresh(full=True)

        mon.apply_now(force=self._wait == "busy").add_done(done)

    def adopt_now(self) -> None:
        """S3-1: „Jetzt übernehmen (AirPlay setzt kurz aus)“: ``apply --yes --json`` (ohne --force). Belegt →
        orange Leiste mit „Jetzt anwenden (Ton setzt kurz aus)“ (S2-16, --force). Das Backend holt Standardausgang
        und Streams nach dem Neustart selbst zurück."""
        if self._applying or (self.monitor is not None and self.monitor.ensure_running):
            return
        self._busy_outputs, self._wait = (), None
        self.apply_now()

    def set_target_shown(self, target_id: str, shown: bool) -> None:
        if shown and self.monitor is not None:
            self.monitor.mark_shown([target_id])
        self._visibility(["show" if shown else "hide", target_id], target=target_id, shown=shown)

    def only_music_assistant(self) -> None:
        self._visibility(["hide", "--direct"])

    def show_all_targets(self) -> None:
        if self.monitor is not None and self.monitor.state.report is not None:
            self.monitor.mark_shown([str(t.id) for t in self.monitor.state.report.targets if t.hidden])
        self._visibility(["show", "--all"])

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
        self.open_window()


def run(argv: list[str]) -> int:
    app = TrayApp()
    try:
        return int(app.run(argv))
    except PwairplayError as exc:
        _log(str(exc))
        return 1
