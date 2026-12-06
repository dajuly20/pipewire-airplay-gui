"""Mikro/Ton reparieren und Notfall-Neustart aus der GUI (Eilauftrag 06.12.), dazu „Wieder einschalten“ nach
``airplayctl uninstall`` (ensure-Fehler ``masked``/``masked_by_uninstall``, ``reenabled``).

Alles mit Fake-Runner: die GUI ruft nur ``airplayctl`` als Prozess auf; ohne Klick läuft nichts, der Neustart nur
nach Bestätigung der Warnung."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pwairplay.monitor import repair as R
from pwairplay.monitor import tray as T
from pwairplay.monitor.repair import Outcome, RepairFlow
from pwairplay.monitor.tray import IconState, SetupStatus, TrayMonitor, TrayState
from pwairplay.monitor.window import build_popup, build_window
from pwairplay.system.command import CommandResult
from pwairplay.system.ops import run_sync
from test_setup_autostart import CTL, HELP_NEW, ctx_with, mon_for, unit
from test_tray import _Actions, _gtk, tray_ctx

ROOT = Path(__file__).resolve().parent.parent
PLAN = [CTL, "repair", "--json"]
RUN = [CTL, "repair", "--yes", "--json"]
RESTART = [CTL, R.AUDIO_RESTART_CMD, "--yes", "--json"]

MIC_DEAD = {
    "source": "alsa_input.usb-SEEED_ReSpeaker",
    "name": "ReSpeaker 4 Mic Array",
    "card": "alsa_card.usb-SEEED",
    "profile": "input:multichannel-input",
    "before_peak": 0.0,
    "after_peak": None,
    "action": "reset_profile",
    "fixed": None,
    "error": None,
}
CHROME = {
    "pid": 4711,
    "app": "Chrome",
    "started": "10:01",
    "action": "terminate",
    "ended": None,
    "error": None,
}


def plan_json(mics: list[dict[str, Any]], procs: list[dict[str, Any]], **kw: Any) -> str:
    data = {
        "command": "repair",
        "ok": True,
        "dry_run": True,
        "mics": mics,
        "processes": procs,
        "messages": [],
    }
    data.update(kw)
    return json.dumps(data)


class FakeView:
    def __init__(self) -> None:
        self.log: list[tuple[str, Any]] = []
        self.on_ok: Callable[[], None] | None = None
        self.danger: bool | None = None

    def busy(self, title: str, text: str) -> None:
        self.log.append(("busy", text))

    def question(self, title: str, text: str, ok_label: str, on_ok: Callable[[], None], danger: bool) -> None:
        self.log.append(("question", text))
        self.on_ok, self.danger = on_ok, danger
        self.ok_label = ok_label

    def result(self, outcome: Outcome) -> None:
        self.log.append(("result", outcome))

    @property
    def last(self) -> tuple[str, Any]:
        return self.log[-1]


def _setup(tmp: Path) -> tuple[Any, TrayMonitor, FakeView, RepairFlow, list[Outcome]]:
    ctx = tray_ctx(tmp)
    mon = TrayMonitor(ctx, airplayctl=CTL)
    view = FakeView()
    done: list[Outcome] = []
    return ctx, mon, view, RepairFlow(mon, view, on_finish=done.append), done


def _ctl_calls(r: Any) -> list[tuple[str, ...]]:
    return [c for c in r.calls if c and c[0] == CTL]


# ---------------------------------------------------------------- Mikro/Ton reparieren


def test_nothing_to_do_says_all_good(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    ok_mic = {**MIC_DEAD, "before_peak": 0.4, "action": "none"}
    r.add(PLAN, plan_json([ok_mic], []))
    assert flow.start_repair()
    assert view.log[0][0] == "busy" and flow.running
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    kind, outcome = view.last
    assert kind == "result" and outcome.ok and outcome.title == "Alles in Ordnung – Mikro liefert Ton"
    assert _ctl_calls(r) == [tuple(PLAN)]  # nur der Plan, nichts mit --yes
    assert not flow.running and done == [outcome]


def test_dead_mic_not_fixable_is_not_all_good(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    skipped = {**MIC_DEAD, "action": "skipped", "error": "Karte oder Profil unbekannt – nichts umgeschaltet"}
    r.add(PLAN, plan_json([skipped], []))
    flow.start_repair()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    outcome = view.last[1]
    assert not outcome.ok and outcome.title == "Nichts automatisch reparierbar"
    assert "Karte oder Profil unbekannt" in outcome.text
    assert _ctl_calls(r) == [tuple(PLAN)]


def test_plan_dialog_text_then_repair_on_click(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    r.add(PLAN, plan_json([MIC_DEAD], [CHROME]))
    flow.start_repair()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    kind, text = view.last
    assert kind == "question" and view.danger is False and view.ok_label == "Reparieren"
    assert text.startswith("Folgendes wird gemacht:")
    assert "Mikro „ReSpeaker 4 Mic Array“ einmal aus- und wieder einschalten" in text
    assert "Audio-Hilfsprozess von Chrome (PID 4711) beenden – startet von selbst neu" in text
    assert _ctl_calls(r) == [tuple(PLAN)]  # Rückfrage offen: noch nichts ausgeführt
    fixed = {**MIC_DEAD, "after_peak": 0.3, "fixed": True}
    r.add(RUN, plan_json([fixed], [{**CHROME, "ended": True}], dry_run=False))
    assert view.on_ok is not None
    view.on_ok()
    assert view.last[0] == "busy"
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    kind, outcome = view.last
    assert kind == "result" and outcome.ok and outcome.title == "Mikro liefert wieder Ton"
    assert "Mikro „ReSpeaker 4 Mic Array“ liefert wieder Ton" in outcome.text
    assert "Chrome: Ton neu verbunden" in outcome.text
    assert _ctl_calls(r) == [tuple(PLAN), tuple(RUN)]
    assert any("reparatur" in e and "repair --yes" in e for e in mon.events)
    assert any("Mikro liefert wieder Ton" in e for e in mon.events)


def test_cancel_runs_nothing(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    r.add(PLAN, plan_json([MIC_DEAD], []))
    flow.start_repair()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    flow.cancel()
    assert not flow.running and _ctl_calls(r) == [tuple(PLAN)]


def test_repair_result_errors(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    r.add(PLAN, plan_json([MIC_DEAD], [CHROME]))
    flow.start_repair()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    still = {**MIC_DEAD, "fixed": False, "after_peak": 0.0}
    proc_err = {
        **CHROME,
        "ended": False,
        "error": {"code": "pid_changed", "message": "PID gehört jetzt <b>x</b>"},
    }
    out = plan_json(
        [still], [proc_err], ok=False, dry_run=False, error={"code": "partial", "message": "teilweise"}
    )
    r.add(RUN, out, returncode=1)
    assert view.on_ok is not None
    view.on_ok()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    outcome = view.last[1]
    assert not outcome.ok and outcome.title == "Nicht alles hat geklappt"
    assert "liefert weiter keinen Ton" in outcome.text and "PID gehört jetzt <b>x</b>" in outcome.text
    assert outcome.text.splitlines()[0] == "teilweise"


def test_plan_error_and_runner_error(tmp_path: Path) -> None:
    from pwairplay.errors import CommandTimeout

    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    r.add(PLAN, "", returncode=1, stderr="Traceback\nFehler: pactl fehlt\n")
    flow.start_repair()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    assert view.last[1].title == "Prüfen fehlgeschlagen" and "pactl fehlt" in view.last[1].text
    r.add_error(PLAN, CommandTimeout(CTL, command=CTL))
    flow.start_repair()
    with pytest.raises(CommandTimeout):
        run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    assert view.last[0] == "result" and not view.last[1].ok and not flow.running


def test_old_backend_says_not_yet(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    err = "airplayctl: error: argument BEFEHL: invalid choice: 'repair'\n"
    r.add(PLAN, "", returncode=2, stderr=err)
    flow.start_repair()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    assert view.last[1].text == "Diese Version kann das noch nicht." and not view.last[1].ok
    r.add(RESTART, "", returncode=2, stderr=err)
    flow.start_restart()
    assert view.on_ok is not None
    view.on_ok()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    assert view.last[1].text == "Diese Version kann das noch nicht."


def test_without_airplayctl(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path)
    view = FakeView()
    flow = RepairFlow(TrayMonitor(ctx, airplayctl=None), view)
    flow.start_repair()
    assert view.last[0] == "result" and "airplayctl nicht gefunden" in view.last[1].text


def test_second_start_while_running_is_ignored(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    r.add(PLAN, plan_json([MIC_DEAD], []))
    assert flow.start_repair()
    assert not flow.start_repair() and not flow.start_restart()


# ---------------------------------------------------------------- Notfall-Neustart


def test_restart_only_after_confirmation(tmp_path: Path) -> None:
    ctx, mon, view, flow, done = _setup(tmp_path)
    r: Any = ctx.runner
    assert flow.start_restart()
    kind, text = view.last
    assert kind == "question" and view.danger is True and view.ok_label == "PipeWire neu starten"
    assert "Alle Programme verlieren kurz den Ton, laufende Anrufe/Aufnahmen brechen ab." in text
    assert "Mikro und Chrome/Claude automatisch wieder verbunden" in text
    assert _ctl_calls(r) == []  # Rückfrage offen: nichts gestartet
    flow.cancel()
    assert _ctl_calls(r) == [] and not flow.running
    rep = json.loads(plan_json([{**MIC_DEAD, "fixed": True}], [{**CHROME, "ended": True}], dry_run=False))
    out = {"command": R.AUDIO_RESTART_CMD, "ok": True, "restarted": True, "pids_before": {}, "pids_after": {}}
    r.add(RESTART, json.dumps({**out, "repair": rep, "error": None}))
    flow.start_restart()
    assert view.on_ok is not None
    view.on_ok()
    run_sync(flow.op, ctx.loop, timeout=5)  # type: ignore[arg-type]
    outcome = view.last[1]
    assert outcome.ok and outcome.title == "PipeWire neu gestartet – Ton wieder verbunden"
    assert "liefert wieder Ton" in outcome.text
    assert _ctl_calls(r) == [tuple(RESTART)]
    assert any("neustart" in e and "bestätigt" in e for e in mon.events)


def test_restart_failure_text() -> None:
    res = CommandResult(
        (), 1, json.dumps({"ok": False, "restarted": False, "error": {"message": "kaputt"}}), ""
    )
    out = R.restart_result(R.parse_restart(res))
    assert not out.ok and out.text.splitlines() == ["kaputt", "PipeWire wurde nicht neu gestartet."]


def test_no_backend_call_without_click(tmp_path: Path) -> None:
    """Einlesen, Menü/Popup/Fenster-Modell und Flow-Aufbau rufen weder repair noch den Neustart auf."""
    ctx = tray_ctx(tmp_path)
    mon = TrayMonitor(ctx, airplayctl=CTL)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    m = T.build_menu(mon.state)
    build_popup(mon.state, m)
    build_window(mon.state)
    RepairFlow(mon, FakeView())
    r: Any = ctx.runner
    assert not any(len(c) > 1 and c[1] in ("repair", R.AUDIO_RESTART_CMD) for c in r.calls)


def test_restart_command_only_in_repair_module() -> None:
    """Der Notfall-Befehl steht in der GUI nur in monitor/repair.py und wird nur aus RepairFlow._run_restart (nach
    der Bestätigung) über TrayMonitor.restart_audio gestartet."""
    pkg = ROOT / "src" / "pwairplay"
    gui_files = [p for d in ("gui", "monitor") for p in (pkg / d).rglob("*.py")]
    users = {
        str(p.relative_to(pkg))
        for p in gui_files
        if "AUDIO_RESTART_CMD" in p.read_text(encoding="utf-8")
        or "restart_argv" in p.read_text(encoding="utf-8")
    }
    assert users <= {"monitor/repair.py", "monitor/tray.py"}
    calls = {str(p.relative_to(pkg)) for p in gui_files if "restart_audio()" in p.read_text(encoding="utf-8")}
    assert calls <= {"monitor/repair.py", "gui/tray/menu.py", "gui/popup.py", "gui/window.py"}
    text = (pkg / "monitor" / "repair.py").read_text(encoding="utf-8")
    assert text.count("self.monitor.restart_audio()") == 1
    run_restart = text[text.index("def _run_restart") : text.index("def _restart_done")]
    assert "restart_audio()" in run_restart


@pytest.mark.parametrize(
    ("res", "unsupported"),
    [
        (CommandResult((), 2, "", "usage: airplayctl\nerror: invalid choice: 'repair'"), True),
        (CommandResult((), 2, '{"ok": false, "error": {"code": "usage"}}', ""), False),
        (CommandResult((), 0, "{}", ""), False),
    ],
)
def test_unsupported_detection(res: CommandResult, unsupported: bool) -> None:
    assert R.parse_repair(res).unsupported is unsupported


def test_plan_with_bad_values_and_markup() -> None:
    data = {
        "ok": True,
        "mics": [{"name": "<i>Mic‮</i>", "action": "reset"}, "kaputt"],
        "processes": [{"pid": True}],
    }
    rep = R.parse_repair(CommandResult((), 0, json.dumps(data), ""))
    assert rep.mics[0].name == "<i>Mic </i>" and rep.processes[0].pid is None
    assert rep.todo is True
    assert R.plan_text(R.parse_repair(CommandResult((), 0, '{"ok": true}', ""))) is None


# ---------------------------------------------------------------- Wieder einschalten (ensure masked)


@pytest.mark.parametrize("code", ["masked_by_uninstall", "masked"])
def test_masked_is_neutral_with_reenable(tmp_path: Path, code: str) -> None:
    ctx = ctx_with(tmp_path, unit("inactive", "masked"), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "--help"], HELP_NEW)
    err = {
        "ok": False,
        "error": {"code": code, "message": "Unit maskiert – airplayctl install schaltet wieder ein"},
    }
    r.add([CTL, "ensure", "--json"], json.dumps(err), returncode=1)
    mon = mon_for(ctx)
    op = mon.auto_setup()
    assert op is not None
    status = run_sync(op, ctx.loop, timeout=10)
    assert (
        status.off and not status.failed and status.text == "AirPlay ist abgeschaltet (airplayctl uninstall)"
    )
    st = mon.state
    assert T.icon_state(st) != IconState.WARNING
    m = T.build_menu(st)
    # keine Warnung aus der Einrichtung (die Fixture hat unabhängig davon einen hängenden Ausgang)
    assert m.setup_reenable and not m.setup_retry and m.problems == ("Ein AirPlay-Ausgang hängt",)
    assert m.setup_note == status.text and T.OFF_TEXT not in m.problems
    pm = build_popup(st, m)
    assert pm.setup_reenable and not pm.setup_retry and pm.setup_note == status.text
    assert build_window(st).service == status.text
    assert mon.auto_setup() is None  # kein automatisches Wieder-Einschalten
    assert (CTL, "install", "--yes") not in r.calls
    # „Wieder einschalten“ (Klick) → install --yes, Ergebnis im Log
    r.add([CTL, "install", "--yes"], "ok\n")
    again = run_sync(mon.reenable(), ctx.loop, timeout=10)
    assert again.phase == "done" and again.text == "AirPlay ist wieder eingeschaltet."
    assert any("wieder einschalten: airplayctl install --yes" in e for e in mon.events)
    assert any("AirPlay ist wieder eingeschaltet." in e for e in mon.events)


def test_reenable_failure_and_without_airplayctl(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit("inactive", "masked"), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "install", "--yes"], "", returncode=1, stderr="Fehler: check fehlgeschlagen\n")
    mon = mon_for(ctx)
    st = run_sync(mon.reenable(), ctx.loop, timeout=10)
    assert st.failed and st.text == "Einschalten fehlgeschlagen: Fehler: check fehlgeschlagen"
    assert T.build_menu(mon.state).setup_retry
    none = mon_for(ctx, airplayctl=None)
    assert "airplayctl nicht gefunden" in run_sync(none.reenable(), ctx.loop, timeout=5).text


def test_reenabled_event(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "--help"], HELP_NEW)
    r.add([CTL, "ensure", "--json"], json.dumps({"ok": True, "changed": True, "reenabled": True}))
    mon = mon_for(ctx)
    op = mon.auto_setup()
    assert op is not None
    status = run_sync(op, ctx.loop, timeout=10)
    assert status.phase == "done" and "wieder eingeschaltet" in status.text
    assert any("nach Neuinstallation wieder eingeschaltet" in e for e in mon.events)


# ---------------------------------------------------------------- GTK (nur mit Display)


def test_gtk_repair_dialog_texts() -> None:
    _gtk()
    from pwairplay.gui.repair import RepairDialog

    cancelled: list[bool] = []
    dlg = RepairDialog(None, on_cancel=lambda: cancelled.append(True))
    try:
        dlg.busy("Mikro/Ton reparieren", "Prüfe Mikro und Ton …")
        assert dlg.spinner.get_visible() and not dlg.ok_btn.get_visible() and not dlg.cancel_btn.get_visible()
        clicked: list[bool] = []
        evil = "Folgendes wird gemacht:\n• Mikro „<b>Böse</b> & Co“ aus/ein"
        dlg.question("Mikro/Ton reparieren", evil, "Reparieren", lambda: clicked.append(True), False)
        assert dlg.text.get_text() == evil and not dlg.text.get_use_markup()  # kein Markup
        assert dlg.ok_btn.get_label() == "Reparieren" and dlg.ok_btn.get_visible()
        assert dlg.cancel_btn.get_label() == "Abbrechen" and not dlg.spinner.get_visible()
        dlg.ok_btn.clicked()
        assert clicked == [True]
        dlg.ok_btn.clicked()  # nur einmal
        assert clicked == [True]
        dlg.question(R.RESTART_WARNING_TITLE, R.RESTART_WARNING, "PipeWire neu starten", lambda: None, True)
        assert dlg.mark.get_text() == "▲" and "Anrufe/Aufnahmen brechen ab" in dlg.text.get_text()
        assert (
            "pa-btn-primary" not in dlg.ok_btn.get_style_context().list_classes()
        )  # Gefahr nicht hervorgehoben
        dlg.cancel_btn.clicked()
        assert cancelled == [True] and not dlg.get_visible()
        dlg.result(Outcome(True, "Alles in Ordnung – Mikro liefert Ton", ""))
        assert dlg.mark.get_text() == "●" and dlg.cancel_btn.get_label() == "Schließen"
        assert not dlg.ok_btn.get_visible() and not dlg.text.get_visible()
        dlg.cancel_btn.clicked()
        assert cancelled == [True]  # Schließen nach Ergebnis ist kein Abbrechen
    finally:
        dlg.destroy()


def test_gtk_menu_popup_window_entries(tmp_path: Path) -> None:
    _gtk()
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.tray.menu import build_menu as gtk_menu
    from pwairplay.gui.window import MainWindow

    off = TrayState(service_known=True, setup=SetupStatus("off", T.OFF_TEXT))
    m = T.build_menu(off)
    acts = _Actions()
    menu = gtk_menu(m, acts, mnemonic=True)  # type: ignore[arg-type]
    labels = [i.get_label() for i in menu.get_children()]
    assert T.OFF_TEXT in labels and "Einrichtung erneut versuchen" not in labels
    by = {i.get_label(): i for i in menu.get_children()}
    for label in ("Wieder einschalten", "Kein Ton? Reparieren …", "PipeWire neu starten …"):
        by[label].activate()
    assert [c[0] for c in acts.calls] == ["reenable_setup", "repair_audio", "restart_audio"]

    acts = _Actions()
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(off, m))
    assert panel.setup_reenable.get_visible() and not panel.setup_retry.get_visible()
    assert T.OFF_TEXT in panel.problems.get_text()
    panel.setup_reenable.clicked()
    panel.repair_link.clicked()
    panel.restart_link.clicked()
    assert [c[0] for c in acts.calls] == ["reenable_setup", "repair_audio", "restart_audio"]

    acts = _Actions()
    win = MainWindow(None, acts, no_tray=True)  # type: ignore[arg-type]
    try:
        assert acts.calls == []
        win.repair_btn.clicked()
        win.restart_btn.clicked()
        assert [c[0] for c in acts.calls] == ["repair_audio", "restart_audio"]
        win.set_repair_state(True)
        assert not win.repair_btn.get_sensitive() and win.repair_spinner.get_visible()
        win.set_repair_state(False, "Mikro liefert wieder Ton – <b>ok</b>")
        assert (
            win.repair_btn.get_sensitive()
            and win.repair_status.get_text() == "Mikro liefert wieder Ton – <b>ok</b>"
        )
    finally:
        win.destroy()
