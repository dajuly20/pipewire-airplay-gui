"""Großes Fenster (S2-10): Modell ohne Display, GTK-Aufbau nur mit Display (ohne Hauptschleife)."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pwairplay.model import AddressState
from pwairplay.monitor import tray as T
from pwairplay.monitor.window import LEVEL_MARK, build_window
from pwairplay.services.visibility import TargetVisibility
from pwairplay.system.ops import run_sync
from test_tray import ONKYO, refreshed, tray_ctx


def _state(tmp: Path) -> T.TrayState:
    return refreshed(tray_ctx(tmp)).state


def test_window_model_summary_rows_and_routes(tmp_path: Path) -> None:
    st = _state(tmp_path)
    wm = build_window(st)
    report = st.report
    assert report is not None
    n = len(report.targets)
    assert wm.summary.startswith(f"{n} Ziele · 1 streamt")
    assert "Adresse" in wm.summary
    assert wm.service == "Suchdienst läuft" and wm.service_level == "ok"
    onkyo = next(r for r in wm.rows if r.sink_key == ONKYO)
    assert onkyo.label == "streaming" and onkyo.level == "ok" and onkyo.label_text == "spielt"
    assert onkyo.via_ma and onkyo.route == "über Music Assistant"
    assert onkyo.is_default and onkyo.active and onkyo.shown and onkyo.locked is None
    assert onkyo.volume is not None and onkyo.volume <= 1.0 and onkyo.volume_node == 412
    assert any(c.text.startswith("Stream verbunden: Google Chrome") for c in onkyo.checks)
    assert any(c.text.startswith("Ausgang angelegt") for c in onkyo.checks)
    direct = [r for r in wm.rows if not r.via_ma]
    assert direct and all(r.route == "direkt" for r in direct)
    assert wm.can_quick_ma
    err = next(r for r in wm.rows if r.label == "error")
    assert err.level == "bad" and err.guess_level == "bad" and "hängt" in err.guess
    assert set(LEVEL_MARK) == {"ok", "info", "warn", "bad"}


def test_window_repaired_address_hidden_locked_and_readers(tmp_path: Path) -> None:
    st = _state(tmp_path)
    assert st.report is not None
    repaired = [t for t in st.report.targets if t.address.state == AddressState.REPAIRED]
    wm = build_window(st)
    for t in repaired:
        row = next(r for r in wm.rows if r.id == t.id)
        assert row.repaired and "(repariert statt " in row.address
        assert any(c.text.startswith("Adresse repariert:") for c in row.checks)
    onkyo = next(r for r in wm.rows if r.sink_key == ONKYO)
    target = next(t for t in st.report.targets if str(t.id) == onkyo.id)
    hidden_t = replace(target, hidden=True, label=T.Label.HIDDEN)
    report = replace(
        st.report, targets=tuple(hidden_t if t.id == target.id else t for t in st.report.targets)
    )
    vis = {onkyo.id: TargetVisibility(onkyo.id, onkyo.name, True, True, "config")}
    st2 = replace(st, report=report, visibility=vis, readers={412: ("pavucontrol",)})
    wm2 = build_window(st2)
    row = next(r for r in wm2.rows if r.id == onkyo.id)
    assert not row.shown and row.locked == "config" and "config.yaml" in row.lock_tooltip
    assert row.label_text == "ausgeblendet"
    assert "1 ausgeblendet" in wm2.summary
    assert any(
        "pavucontrol liest den Ausgang mit – hält den Lautsprecher verbunden" in c.text for c in row.checks
    )
    assert not any("belegt" in c.text for c in row.checks)


def test_window_service_states_and_general_hints() -> None:
    assert build_window(T.TrayState()).service.startswith("Suchdienst nicht eingerichtet")
    down = build_window(T.TrayState(service_loaded=True, service_running=False))
    assert down.service_level == "warn" and "läuft nicht" in down.service
    pw = build_window(T.TrayState(pipewire_error="weg"))
    assert pw.service_level == "bad" and pw.rows == ()


def test_change_visibility_runs_airplayctl(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path)
    mon = T.TrayMonitor(ctx, airplayctl="/opt/bin/airplayctl")
    r: Any = ctx.runner
    r.add(["/opt/bin/airplayctl", "hide", "kueche", "--yes", "--json"], "{}")
    r.add(["/opt/bin/airplayctl", "hide", "--direct", "--yes", "--json"], "{}")
    r.add(["/opt/bin/airplayctl", "show", "--all", "--yes", "--json"], "{}")
    for args in (["hide", "kueche"], ["hide", "--direct"], ["show", "--all"]):
        assert run_sync(mon.change_visibility(args), ctx.loop, timeout=5).ok
    with pytest.raises(Exception, match="hide/show"):
        run_sync(mon.change_visibility(["apply"]), ctx.loop, timeout=5)


def test_readers_from_graph() -> None:
    from pwairplay.state.graph import PwGraph, PwNode

    sink = PwNode(1, "running", {"node.name": "airplay.x", "media.class": "Audio/Sink"}, None, (), None)
    pav = PwNode(
        2,
        "running",
        {"media.class": "Stream/Input/Audio", "application.name": "PulseAudio Volume Control"},
        None,
        (),
        None,
    )
    out = PwNode(
        3, "running", {"media.class": "Stream/Output/Audio", "application.name": "Chrome"}, None, (), None
    )
    g = PwGraph(nodes={1: sink, 2: pav, 3: out}, links=((1, 2), (3, 1)))
    assert T.readers_from(g) == {1: ("PulseAudio Volume Control",)}


class _Actions:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return lambda *a: self.calls.append((name, a))


def test_gtk_main_window_build(tmp_path: Path) -> None:
    pytest.importorskip("gi")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("kein Display")
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    if not Gtk.init_check([])[0]:
        pytest.skip("GTK lässt sich nicht starten")
    from pwairplay.gui.window import MainWindow

    st = _state(tmp_path)
    wm = build_window(st)
    evil = replace(wm.rows[0], name="<b>Böse</b> & Co")
    wm = replace(wm, rows=(evil, *wm.rows[1:]))
    acts = _Actions()
    win = MainWindow(None, acts, no_tray=True)  # type: ignore[arg-type]
    win.update(wm)
    assert len(win.rows) == len(wm.rows)
    assert win.summary.get_text() == wm.summary
    w0 = win.rows[evil.id]
    assert w0.name.get_text() == "<b>Böse</b> & Co"  # kein Markup
    assert acts.calls == []  # Aufbau löst nichts aus
    w0.expander.set_expanded(True)
    win.update(wm)  # Aktualisieren behält Zeilen und aufgeklappte Diagnose
    assert win.rows[evil.id] is w0 and w0.expander.get_expanded()
    w0.shown.set_active(not evil.shown)
    assert acts.calls == [("set_target_shown", (evil.id, not evil.shown))]
    from pwairplay.monitor.window import with_pending

    busy = with_pending(wm, {evil.id: not evil.shown})
    win.update(busy)  # Speichern läuft: gewünschter Wert, ausgegraut, Spinner
    assert w0.shown.get_active() is (not evil.shown) and not w0.shown.get_sensitive()
    assert w0.spinner.get_visible()
    diag = w0.checks.get_children()
    win.update(busy)  # unverändert: Diagnose nicht neu aufgebaut
    assert w0.checks.get_children() == diag
    win.update(wm)  # fertig (z. B. Fehler): echter Stand zurück, Zeile bleibt dieselbe
    assert win.rows[evil.id] is w0 and w0.shown.get_active() is evil.shown and not w0.spinner.get_visible()
    assert len(acts.calls) == 1  # Zurücksetzen löst keine Aktion aus
    active = next(w for w in win.rows.values() if w.row.active)
    assert active.play.get_visible() and active.disc.get_visible()
    win.destroy()


# ---------------------------------------------------------------- Auswertung hide/show --json (Review 4)


def _res(stdout: str, rc: int = 0, stderr: str = "") -> Any:
    from pwairplay.system.command import CommandResult

    return CommandResult(("airplayctl",), rc, stdout, stderr)


def test_visibility_outcome_ok_busy_and_errors() -> None:
    import json

    vo = T.visibility_outcome
    ok = vo(_res(json.dumps({"written": True, "apply": {"ok": True, "error": None, "busy": False}})))
    assert ok.ok and ok.written and ok.message is None
    busy = vo(_res(json.dumps({"written": True, "apply": {"ok": False, "error": "spielt", "busy": True}}), 1))
    assert busy.busy and busy.written and busy.message is not None and busy.message.startswith("Gespeichert;")
    # heutiges Schema: BusyStreaming → apply null, error gesetzt, gespeichert
    legacy = vo(_res(json.dumps({"written": True, "apply": None, "error": "Ton läuft"}), 1))
    assert legacy.busy and legacy.message is not None and "sobald nichts mehr" in legacy.message
    failed = vo(_res(json.dumps({"written": True, "apply": {"ok": False, "error": "Unit kaputt"}}), 1))
    assert not failed.ok and not failed.busy and failed.message is not None
    assert "Gespeichert, aber Anwenden fehlgeschlagen: Unit kaputt" in failed.message
    locked = vo(_res(json.dumps({"written": False, "locked": {"kueche": "config"}, "apply": None}), 1))
    assert locked.message is not None and "Nicht änderbar" in locked.message and "kueche" in locked.message
    garbage = vo(_res("kein json", 1, "airplayctl: config.yaml ungültig"))
    assert not garbage.ok and garbage.message is not None and "config.yaml ungültig" in garbage.message
    evil = vo(_res(json.dumps({"written": False, "error": "x\u202ey"}), 1))
    assert evil.message is not None and "\u202e" not in evil.message


def test_with_pending_holds_wanted_value(tmp_path: Path) -> None:
    from pwairplay.monitor.window import with_pending

    wm = build_window(_state(tmp_path))
    first = wm.rows[0]
    held = with_pending(wm, {first.id: not first.shown})
    assert held.rows[0].shown is (not first.shown) and held.rows[0].pending
    assert not any(r.pending for r in held.rows[1:])
    all_rows = with_pending(wm, {}, all_rows=True)
    assert all(r.pending for r in all_rows.rows)
    assert with_pending(wm, {}) is wm


def test_invalid_config_locks_checkboxes(tmp_path: Path) -> None:
    st = replace(_state(tmp_path), visibility={}, visibility_error=True)
    wm = build_window(st)
    assert wm.rows and all(r.locked == "invalid" for r in wm.rows)
    assert "fehlerhaft" in wm.rows[0].lock_tooltip


def test_visibility_only_on_full_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    orig = T.vis.visibility

    def counting(ctx: Any, targets: Any) -> Any:
        calls.append(1)
        return orig(ctx, targets)

    monkeypatch.setattr(T.vis, "visibility", counting)
    ctx = tray_ctx(tmp_path)
    mon = T.TrayMonitor(ctx, airplayctl=None)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    run_sync(mon.refresh(), ctx.loop, timeout=60)  # 5-s-Takt: nur pw-dump
    run_sync(mon.refresh(), ctx.loop, timeout=60)
    assert len(calls) == 1 and mon.state.visibility
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    assert len(calls) == 2
