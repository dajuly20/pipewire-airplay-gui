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
    assert wm.summary.startswith(f"{n} sichtbar · 1 streamt")
    assert "Adresse" in wm.summary
    assert wm.service == "Suchdienst läuft" and wm.service_level == "ok"
    onkyo = next(r for r in wm.rows if r.sink_key == ONKYO)
    assert onkyo.label == "streaming" and onkyo.level == "ok" and onkyo.label_text == "streamt"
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
    assert "6 sichtbar · 1 ausgeblendet" in wm2.summary
    assert any(
        "pavucontrol liest den Ausgang mit – hält den Lautsprecher verbunden" in c.text for c in row.checks
    )
    assert not any("belegt" in c.text for c in row.checks)


def test_window_service_states_and_general_hints() -> None:
    assert build_window(T.TrayState()).service.startswith("Suchdienst nicht eingerichtet")
    down = build_window(T.TrayState(service_configured=True, service_running=False))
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
    win.update(wm)  # Aktualisieren behält die Zeilen
    assert win.rows[evil.id] is w0
    w0.star.clicked()  # ★ = anzeigen umschalten
    assert acts.calls == [("set_target_shown", (evil.id, not evil.shown))]
    from pwairplay.monitor.window import with_pending

    busy = with_pending(wm, {evil.id: not evil.shown})
    win.update(busy)  # Speichern läuft: gewünschter Wert, Stern gesperrt, Spinner
    assert w0.row.shown is (not evil.shown) and not w0.star.get_sensitive()
    assert w0.spinner.get_visible()
    w0.star.clicked()  # gesperrt: keine zweite Aktion
    win.update(wm)  # fertig: echter Stand zurück, Zeile bleibt dieselbe
    assert win.rows[evil.id] is w0 and w0.row.shown is evil.shown and not w0.spinner.get_visible()
    assert len(acts.calls) == 1
    active = next(w for w in win.rows.values() if w.row.has_stream)
    assert active.play.get_visible() and active.disc.get_visible() and not active.dash.get_visible()
    assert "pa-row-live" in active.get_style_context().list_classes()
    # Navigation wie im Mockup, Seiten vorhanden
    assert [b.get_label() for b in win._nav_buttons.values()] == ["Ziele", "Programme", "Regeln", "Diagnose"]
    for page in ("programme", "regeln", "diagnose", "einrichtung", "ziele"):
        win.show_page(page)
        assert win.page == page
    assert win.nav_info.get_text().startswith("PipeWire ")
    # Diagnose: Prüfschritte + Urteil des gewählten Ziels, Kopieren als Text
    win.select_diag(active.row.id)
    assert len(win.diag_steps.get_children()) == len(active.row.steps)
    assert win.verdict_title.get_text() == active.row.verdict.title  # type: ignore[union-attr]
    assert active.row.name in win.copy_text() and "Gefunden" in win.copy_text()
    win.set_mixer_available(None)
    assert (
        not win.mixer_btn.get_sensitive() and "Paket „pavucontrol“ installieren" in win.mixer_hint.get_text()
    )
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
    assert (
        busy.busy
        and busy.written
        and busy.message is not None
        and busy.message.startswith("Ausblenden/Einblenden wartet")
    )
    # heutiges Schema: BusyStreaming → apply null, error gesetzt, gespeichert
    legacy = vo(_res(json.dumps({"written": True, "apply": None, "error": "Ton läuft"}), 1))
    assert legacy.busy and legacy.message is not None and "gerade Ton über AirPlay" in legacy.message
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


# ---------------------------------------------------------------- Mockup-Modell (S2-10 v2, S2-13)


def test_mockup_fields_rows_steps_verdict(tmp_path: Path) -> None:
    from pwairplay.monitor.window import STEP_ICON, diagnosis_text

    wm = build_window(_state(tmp_path))
    onkyo = next(r for r in wm.rows if r.sink_key == ONKYO)
    assert onkyo.dot == "live" and onkyo.state_line == "streamt · Google Chrome"
    assert onkyo.has_stream and onkyo.playing
    assert onkyo.addr.startswith("192.168.188.197") and onkyo.was == "172.17.0.1"
    assert [s.label for s in onkyo.steps][:4] == ["Gefunden", "Adresse", "Ausgang", "Programme"]
    assert onkyo.steps[1].kind == "fix" and "→ 192.168.188.197" in onkyo.steps[1].detail
    assert onkyo.verdict is not None and onkyo.verdict.title == "Alles in Ordnung"
    assert onkyo.verdict.level == "ok"
    err = next(r for r in wm.rows if r.label == "error")
    assert err.dot == "bad" and err.verdict is not None and err.verdict.level == "bad"
    assert wm.infobox is not None and "über ihren rechnernamen" in wm.infobox.casefold()
    assert wm.nav_info[1] == "AirPlay 1 (RAOP)" and wm.nav_info[2] == "Dienst: läuft"
    assert any(a.used == "192.168.188.197" and a.reported for a in wm.addresses)
    text = diagnosis_text(onkyo)
    assert STEP_ICON["fix"] in text and "Alles in Ordnung" in text
    hidden = replace(onkyo, shown=False)
    assert hidden.shown is False


def _dump_variant(
    tmp: Path, *, state_501: str | None = None, sink_501: int | None = None, drop_501: bool = False
) -> str:
    """Synthetisches pw-dump (wie tray_ctx) mit geändertem Chrome-Stream 501."""
    import json

    from test_tray import streaming_dump

    objs = json.loads(streaming_dump(tmp).read_text(encoding="utf-8"))
    out = []
    for o in objs:
        info = o.get("info")
        if o.get("id") == 501 and drop_501:
            continue
        if isinstance(info, dict) and o.get("id") == 501 and state_501:
            info["state"] = state_501
        is_link = o.get("type") == "PipeWire:Interface:Link" and isinstance(info, dict)
        if is_link and info.get("output-node-id") == 501:
            if drop_501:
                continue
            if sink_501 is not None:
                info["input-node-id"] = sink_501
        out.append(o)
    return json.dumps(out)


def test_events_ring_buffer(tmp_path: Path) -> None:
    from pwairplay.errors import CommandMissing

    ctx = tray_ctx(tmp_path)
    mon = T.TrayMonitor(ctx, airplayctl=None)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    ev = mon.state.events
    assert any("gefunden" in e and "repariert" in e for e in ev)
    assert sum("streamt" in e and "Google Chrome →" in e for e in ev) == 1
    assert all(e[2] == ":" and e[5] == ":" for e in ev)  # HH:MM:SS
    n = len(ev)
    run_sync(mon.refresh(), ctx.loop, timeout=60)
    assert len(mon.state.events) == n  # nichts geändert, keine neuen Zeilen
    r: Any = ctx.runner
    for st in ("idle", "running", "idle", "running"):  # Pause/Weiter pendelt: kein neues „streamt“
        r.add(("pw-dump",), _dump_variant(tmp_path, state_501=st))
        run_sync(mon.refresh(), ctx.loop, timeout=60)
    assert len(mon.state.events) == n
    r.add_error(("pw-dump",), CommandMissing("weg", command="pw-dump"))
    run_sync(mon.refresh(), ctx.loop, timeout=60)  # PipeWire kurz weg: nichts „beendet“
    assert not any("beendet" in e for e in mon.state.events)
    r.add(("pw-dump",), _dump_variant(tmp_path, drop_501=True))
    run_sync(mon.refresh(), ctx.loop, timeout=60)  # Stream wirklich weg
    assert sum("beendet" in e for e in mon.state.events) == 1
    mon.log_event("aktion", "Trennen – ok\n<b>x</b>")
    assert mon.state.events[-1].endswith("Trennen – ok <b>x</b>")  # Umbruch maskiert, Text bleibt Text
    for i in range(300):
        mon.log_event("x", str(i))
    assert len(mon.state.events) == T.EVENTS_MAX


def test_events_only_for_airplay_streams_and_popup_local(tmp_path: Path) -> None:
    from pwairplay.monitor.window import build_popup
    from test_tray import LOCAL

    ctx = tray_ctx(tmp_path, default=LOCAL)
    r: Any = ctx.runner
    r.add(("pw-dump",), _dump_variant(tmp_path, sink_501=89))  # Chrome spielt auf dem Laptop
    mon = T.TrayMonitor(ctx, airplayctl=None)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    assert not any("streamt" in e for e in mon.state.events)
    pm = build_popup(mon.state)
    assert pm.np_kind == "local" and pm.np_label == "lokal" and pm.np_target == "→ Laptop (lokal)"
    assert pm.np_title != "Nichts verbunden"
    onkyo = next(i for i in pm.items if i.key == ONKYO)
    assert onkyo.chip_kind == "idle" and onkyo.chip == "bereit"  # gleiche Quelle wie die Karte


def test_mixer_argv_only_pavucontrol() -> None:
    from pwairplay.system.command import guard_argv

    argv = T.mixer_argv("/usr/bin/pavucontrol", {"DISPLAY": ":0", "PATH": "/x"})
    assert argv[:2] == ["systemd-run", "--user"] and argv[-2:] == ["--", "/usr/bin/pavucontrol"]
    assert "--unit=pipewire-airplay-gui-mixer" in argv and "--setenv=DISPLAY=:0" in argv
    guard_argv(argv)
    for bad in ("/usr/bin/bash", "pavucontrol", "bin/pavucontrol"):
        with pytest.raises(ValueError):
            T.mixer_argv(bad, {})


def test_open_mixer_paths(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path)
    ctx.env = {**ctx.env, "PATH": str(tmp_path / "leer")}
    mon = T.TrayMonitor(ctx, airplayctl=None)
    with pytest.raises(Exception, match="nicht installiert"):
        run_sync(mon.open_mixer(), ctx.loop, timeout=5)
    exe = tmp_path / "bin" / "pavucontrol"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    ctx.env = {**ctx.env, "PATH": str(exe.parent)}
    r: Any = ctx.runner
    r.add(T.mixer_active_argv(), "active\n")
    assert run_sync(mon.open_mixer(), ctx.loop, timeout=5) == "pavucontrol läuft schon."
    r.add(T.mixer_active_argv(), "inactive\n", returncode=3)
    start = T.mixer_argv(str(exe), ctx.env)
    r.add(start, "", returncode=1, stderr="Failed to start transient service unit")
    msg = run_sync(mon.open_mixer(), ctx.loop, timeout=5)
    assert msg is not None and msg.startswith("pavucontrol nicht gestartet (Exit 1)")
    assert "fehler" in mon.state.events[-1]
    r.add(start, "")
    assert run_sync(mon.open_mixer(), ctx.loop, timeout=5) is None
    assert "pavucontrol geöffnet" in mon.state.events[-1]


def test_popup_pause_and_warn_states(tmp_path: Path) -> None:
    from pwairplay.control.mpris import MprisPlayer
    from pwairplay.monitor.window import build_popup

    st = _state(tmp_path)
    streams = tuple(replace(x, pw_state="idle") for x in st.streams)
    bus = "org.mpris.MediaPlayer2.chromium.instance60246"
    paused = replace(st, streams=streams, players=(MprisPlayer(bus, 60246, "chrome", "Paused", "Lied"),))
    pm = build_popup(paused)
    assert pm.np_kind == "pause" and pm.np_label == "Pause · verbunden" and not pm.play_pause_icon
    warn = build_popup(replace(st, service_configured=True, service_running=False))
    assert warn.np_kind == "warn" and "Suchdienst" in warn.np_label
    old = next(i for i in pm.items if i.key.startswith("raop_sink.unbekannt"))
    assert old.chip_kind == "warn" and not old.star  # alter Ausgang ohne Ziel: kein ★


def test_theme_detection_and_dark_css() -> None:
    pytest.importorskip("gi")
    try:
        from pwairplay.gui import style
    except (ImportError, ValueError) as exc:
        pytest.skip(f"GTK fehlt: {exc}")
    for name, dark in (
        ("Mint-Y-Dark", True), ("Adwaita:dark", True), ("Yaru-dark", True), ("Mint-Y", False),
        ("Darkroom-light", False), ("Mint-Y-Darker", True),
    ):  # fmt: skip
        assert style.is_dark_name(name) is dark, name
    light, dark_css = style.css(False), style.css(True)
    assert "#f4f6f8" in light and style.DARK["bg"] in dark_css
    outline = dark_css.split(".pa-round-outline")[1].split("}")[0]
    assert style.DARK["outline"] in outline


def test_general_hints_combined_with_display_names(tmp_path: Path) -> None:
    wm = build_window(_state(tmp_path))
    assert len(wm.hints) == 1
    assert "airplay.sony-wohnzimmer-music-assistant" not in wm.hints[0].text
    shown = [r.shown for r in wm.rows]
    assert shown == sorted(shown, reverse=True)  # angezeigte (★) zuerst


def test_popup_model_states(tmp_path: Path) -> None:
    from pwairplay.monitor.window import build_popup

    st = _state(tmp_path)
    pm = build_popup(st)
    assert pm.np_kind == "live" and pm.np_label == "streamt" and pm.np_target.startswith("→ Onkyo")
    assert pm.play_pause_icon and pm.play_bus is not None and pm.disconnect_sensitive
    active = [i for i in pm.items if i.active]
    assert len(active) == 1 and active[0].key == ONKYO and active[0].chip_kind == "live"
    assert pm.items[-1].sub == "kein AirPlay, zum Zurückschalten" and not pm.items[-1].star
    assert any("repariert" in i.sub for i in pm.items)
    off = build_popup(T.TrayState())
    assert off.np_kind == "off" and off.np_title == "Nichts verbunden" and not off.items
    bad = build_popup(T.TrayState(pipewire_error="weg"))
    assert bad.np_kind == "bad"


# ---------------------------------------------------------------- S2-16: ausstehendes Aus-/Einblenden


def test_pending_visibility_and_banner_text(tmp_path: Path) -> None:

    from pwairplay.monitor.window import build_popup, pending_visibility

    st = _state(tmp_path)
    assert st.report is not None
    assert pending_visibility(st) == ()
    assert build_window(st).pending_apply is None
    kueche = next(t for t in st.report.targets if str(t.id) == "kueche")
    hid = replace(kueche, hidden=True)
    rep = replace(st.report, targets=tuple(hid if t.id == kueche.id else t for t in st.report.targets))
    pend = replace(st, report=rep)  # ausgeblendet, aber airplay.kueche gibt es noch
    assert pending_visibility(pend) == (kueche.name,)
    wm = build_window(pend, ("Onkyo | Music Assistant",), "busy")
    assert wm.pending_apply == "Ausblenden/Einblenden wartet, weil über Onkyo | Music Assistant Ton läuft."
    assert wm.pending_force
    assert build_window(pend, (), "busy").pending_apply == (
        "Ausblenden/Einblenden wartet, weil gerade Ton über AirPlay läuft."
    )
    # ohne Belegt-Meldung (z. B. Gerät per mDNS wiedergekehrt): Neustart des Suchdienstes
    re = build_window(pend)
    assert re.pending_apply == "Ausblenden/Einblenden wartet auf einen Neustart des Suchdienstes."
    assert not re.pending_force
    assert build_popup(pend).pending_apply is not None
    # eingeblendet, aber ohne Ausgang (Suchdienst läuft) → ebenfalls ausstehend
    nosink = replace(st, sinks=tuple(x for x in st.sinks if x.target_id != kueche.id))
    assert pending_visibility(nosink) == ()  # ohne eigenes Einblenden: Standby o. Ä., nicht „ausstehend“
    shown = replace(nosink, recently_shown=frozenset({str(kueche.id)}))
    assert pending_visibility(shown) == (kueche.name,)
    assert pending_visibility(replace(shown, service_running=False)) == ()


# ---------------------------------------------------------------- Vertragstests mit der echten CLI-JSON-Ausgabe


def _busy(name: str, node: int) -> Any:
    from pwairplay.services.busy import BusyOutput

    return BusyOutput(node, f"airplay.{name.lower()}", name.lower(), name, "audible", 0.2, ("Google Chrome",))


def _applied(**kw: Any) -> Any:
    """Echtes ApplyResult (Pflichtfelder mit leeren Werten) für ``cli.apply_json``."""
    from pathlib import Path as _P

    from pwairplay.services.apply import ApplyResult
    from pwairplay.services.discover import RulePlan, UnitInfo

    plan = RulePlan((), False, (), (), ())
    res = ApplyResult(False, False, plan, plan, _P("/x"), "", False, False, False, UnitInfo(), False)
    for k, v in kw.items():
        setattr(res, k, v)
    return res


def test_visibility_outcome_contract_with_cli_json() -> None:
    import json

    from pwairplay import cli

    # Belegt (BusyStreaming): apply = apply_json(None, busy_outputs=…) mit Dicts → Anzeigenamen, kein Dict-Text
    data = cli.visibility_json(
        "hide", 1, None, None, True, ("busy_streaming", "läuft Ton"), (_busy("Onkyo", 5), _busy("Küche", 7))
    )
    vo = T.visibility_outcome(_res(json.dumps(data), 1))
    assert vo.busy and vo.wait == "busy" and vo.busy_outputs == ("Onkyo", "Küche")
    assert vo.message == "Ausblenden/Einblenden wartet, weil über Onkyo, Küche Ton läuft."
    assert "{" not in vo.message and "node_id" not in vo.message
    # deferred: ausgeblendete Ausgänge schon entfernt, Neustart später → kein Warten, kein Fehler
    ok = cli.visibility_json(
        "hide", 0, None, _applied(deferred=True, removed_outputs=["airplay.x"]), False, None
    )
    vo = T.visibility_outcome(_res(json.dumps(ok), 0))
    assert vo.ok and not vo.busy and vo.wait is None and vo.message is None
    # not_removed → Hinweis + „Suchdienst neu starten“
    nr = cli.visibility_json(
        "hide", 0, None, _applied(deferred=True, not_removed=["airplay.x: Rechte r--m-"]), False, None
    )
    vo = T.visibility_outcome(_res(json.dumps(nr), 0))
    assert not vo.ok and vo.wait == "restart" and vo.message is not None
    assert "airplay.x: Rechte r--m-" in vo.message and "Suchdienst neu starten" in vo.message
    assert T.output_names(["alt", {"node_name": "airplay.y"}, {"name": "<b>Z</b>\u202e"}]) == (
        "alt",
        "airplay.y",
        "<b>Z</b>",
    )


def test_mark_shown_clears_when_output_appears(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path)
    mon = T.TrayMonitor(ctx, airplayctl=None)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    mon.mark_shown(["kueche", "gibt-es-nicht"])
    assert mon.state.recently_shown == frozenset({"kueche", "gibt-es-nicht"})
    run_sync(mon.refresh(), ctx.loop, timeout=60)  # airplay.kueche existiert → nicht mehr ausstehend
    assert mon.state.recently_shown == frozenset({"gibt-es-nicht"})


def test_apply_now_contract_with_cmd_apply_json(tmp_path: Path) -> None:
    """Echte JSON-Ausgabe von ``airplayctl apply --yes [--force] --json`` (Simulator aus test_busy)."""
    import io
    import json

    from pwairplay.cli import build_parser, cmd_apply
    from test_busy import ONKYO_MA, started

    ctx, sim = started(tmp_path)
    ctx.paths.discover_conf.write_text("# veraltet\n", encoding="utf-8")  # type: ignore[attr-defined]
    sim.streams = {ONKYO_MA: [("Google Chrome", False, 0.2)]}  # type: ignore[attr-defined]

    def call(*argv: str) -> Any:
        out = io.StringIO()
        rc = cmd_apply(
            build_parser().parse_args(list(argv)),
            out,
            io.StringIO(),
            make_ctx=lambda: ctx,
            geteuid=lambda: 1000,
        )  # type: ignore[arg-type]
        return _res(out.getvalue(), rc)

    busy = T.apply_force_outcome(call("apply", "--yes", "--json"))
    assert not busy.ok and busy.busy_outputs and "{" not in busy.busy_outputs[0]
    assert busy.error is not None
    json.loads(call("apply", "--yes", "--force", "--json").stdout)
    forced = T.apply_force_outcome(call("apply", "--yes", "--force", "--json"))
    assert forced.ok and forced.error is None


def test_apply_now_runner_and_fallback(tmp_path: Path) -> None:
    import json

    ctx = tray_ctx(tmp_path)
    mon = T.TrayMonitor(ctx, airplayctl="/opt/bin/airplayctl")
    r: Any = ctx.runner
    with_json = ["/opt/bin/airplayctl", "apply", "--yes", "--force", "--json"]
    r.add(with_json, json.dumps({"ok": True, "error": None, "apply": {"ok": True}}))
    assert run_sync(mon.apply_force(), ctx.loop, timeout=5).ok
    assert "Jetzt angewendet" in mon.state.events[-1]
    restart = ["/opt/bin/airplayctl", "apply", "--yes", "--json"]
    r.add(restart, json.dumps({"ok": True, "apply": {"ok": True, "not_removed": ["airplay.x: kaputt"]}}))
    res = run_sync(mon.apply_now(force=False), ctx.loop, timeout=5)
    assert not res.ok and res.not_removed == ("airplay.x: kaputt",) and "Nicht entfernt" in (res.error or "")
    err = {"ok": False, "error": {"code": "apply_failed", "message": "Unit\u202e kaputt"}}
    r.add(with_json, json.dumps(err), returncode=1)
    res = run_sync(mon.apply_force(), ctx.loop, timeout=5)
    assert not res.ok and res.error is not None and "\u202e" not in res.error and "kaputt" in res.error
    r.add(with_json, "", returncode=2, stderr="airplayctl: error: unrecognized arguments: --json")
    r.add(["/opt/bin/airplayctl", "apply", "--yes", "--force", "--quiet"], "apply:\n  ok\n")
    assert run_sync(mon.apply_force(), ctx.loop, timeout=5).ok
    assert T.apply_force_outcome(_res("", 1, "Fehler: x\nletzte Zeile")).error == "Fehler: x / letzte Zeile"


def test_gtk_pending_banner(tmp_path: Path) -> None:
    pytest.importorskip("gi")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("kein Display")
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    if not Gtk.init_check([])[0]:
        pytest.skip("GTK lässt sich nicht starten")
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.window import MainWindow
    from pwairplay.monitor.window import build_popup

    wm = replace(
        build_window(_state(tmp_path)),
        pending_apply="Ausblenden/Einblenden wartet, weil über X Ton läuft.",
        pending_force=True,
    )
    acts = _Actions()
    win = MainWindow(None, acts, no_tray=False)  # type: ignore[arg-type]
    win.update(wm)
    assert win.pending.get_visible() and win.pending_text.get_text().endswith("über X Ton läuft.")
    win.apply_now.clicked()
    assert acts.calls == [("apply_now", ())]
    win.set_applying(True)
    assert not win.apply_now.get_sensitive() and win.pending_spinner.get_visible()
    win.set_applying(False)
    assert win.apply_now.get_label() == "Jetzt anwenden (Ton setzt kurz aus)"
    win.update(replace(wm, pending_force=False))
    assert win.apply_now.get_label() == "Suchdienst neu starten"
    win.update(replace(wm, pending_apply=None))
    assert not win.pending.get_visible()
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    pm = replace(build_popup(_state(tmp_path)), pending_apply="wartet")
    panel.update(pm)
    assert panel.pending.get_visible() and panel.pending_text.get_text() == "wartet"
    panel.update(replace(pm, pending_apply=None))
    assert not panel.pending.get_visible()
    win.destroy()


# ---------------------------------------------------------------- S2-17: Live-Zustand 06.12. 01:37 (Julian)

LEGACY_PI4 = "raop_sink.pi4remoteAudioSink.local.fe80::2483:29ca:123c:88e4.7000"


def _s217_state(tmp: Path, *, claude_state: str = "running") -> T.TrayState:
    """Alle AirPlay-Ausgänge SUSPENDED, einziger Stream „Claude – Playback“ auf dem Laptop, Chrome-MPRIS Paused
    ohne Stream, Standard = alter raop_sink.* des Haupt-PipeWire, dessen Ziel ausgeblendet ist."""
    import json

    from pwairplay.control import mpris
    from pwairplay.services.discover import show_argv
    from support.fixture_ctx import FIXTURES, fixture_ctx
    from test_tray import CHROME_BUS, streaming_dump

    objs = json.loads(streaming_dump(tmp, default=LEGACY_PI4).read_text(encoding="utf-8"))
    out = []
    for o in objs:
        info = o.get("info")
        if o.get("id") in (501, 502):
            continue
        is_link = o.get("type") == "PipeWire:Interface:Link" and isinstance(info, dict)
        if is_link and info.get("output-node-id") in (501, 502):
            continue
        if o.get("type") == "PipeWire:Interface:Node" and info["props"].get("media.class") == "Audio/Sink":
            info["state"] = "suspended"
        out.append(o)
    out.append(
        {
            "id": 700,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": claude_state,
                "props": {
                    "node.name": "Claude",
                    "media.class": "Stream/Output/Audio",
                    "application.name": "Claude",
                    "media.name": "Playback",
                    "object.serial": 7000,
                    "application.process.id": 4242,
                },
            },
        }
    )
    out.append(
        {"id": 701, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 700, "input-node-id": 89}}
    )
    path = tmp / "s217.json"
    path.write_text(json.dumps(out), encoding="utf-8")
    ctx = fixture_ctx(pw_dump=path)
    r: Any = ctx.runner
    r.add(mpris.LIST_ARGV, (FIXTURES / "busctl-mpris.txt").read_text(encoding="utf-8"))
    paused = (
        '{"type":"s","data":"Paused"}\n{"type":"a{sv}","data":{"xesam:title":{"type":"s","data":"Lied"}}}\n'
    )
    r.add(mpris.properties_argv(CHROME_BUS), paused)
    r.add(show_argv(), "LoadState=loaded\nActiveState=active\n")
    st = refreshed(ctx).state
    assert st.report is not None
    kueche = next(t for t in st.report.targets if str(t.id) == "kueche")
    hid = replace(kueche, hidden=True, label=T.Label.HIDDEN)
    rep = replace(st.report, targets=tuple(hid if t.id == kueche.id else t for t in st.report.targets))
    sinks = tuple(replace(s, hidden=True) if s.target_id == kueche.id else s for s in st.sinks)
    return replace(st, report=rep, sinks=sinks)


def test_s217_local_stream_wins_paused_player_stays_reachable(tmp_path: Path) -> None:
    from pwairplay.monitor.window import build_popup
    from test_tray import CHROME_BUS

    st = _s217_state(tmp_path)
    m = T.build_menu(st)
    pm = build_popup(st, m)
    # laufender lokaler Stream (Claude) vor pausiertem Player ohne Stream; ▶ für Chrome bleibt erreichbar
    assert pm.np_kind == "local" and pm.np_target == "→ Laptop (lokal)" and pm.np_title == "Claude"
    assert "▶ pausiert: Lied" in pm.np_app
    assert pm.play_bus == CHROME_BUS and not pm.play_pause_icon and m.play_label == "Abspielen"
    assert not pm.disconnect_sensitive
    # ohne den lokalen Stream: Karte „PAUSE“ ohne „verbunden“
    (tmp_path / "p").mkdir()
    only = build_popup(_s217_state(tmp_path / "p", claude_state="idle"))
    assert only.np_kind == "pause" and only.np_label == "Pause"
    assert only.np_target == "kein AirPlay-Ausgang verbunden" and only.np_title == "Lied"
    assert only.play_bus == CHROME_BUS
    assert all(i.chip_kind != "live" for i in pm.items)
    wm = build_window(st)
    assert all(r.dot != "live" and not r.has_stream for r in wm.rows)
    assert "streamt" not in m.header and m.icon != T.IconState.STREAMING
    # Ziele ohne Ausgang sind keine „alten Ausgänge“
    no_out = [i for i in pm.items if i.key.startswith("target:")]
    assert no_out and all(i.chip == "kein Ausgang" for i in no_out)


def test_s217_local_claude_without_player_and_nothing(tmp_path: Path) -> None:
    from pwairplay.monitor.window import build_popup

    st = _s217_state(tmp_path)
    local = build_popup(replace(st, players=()))
    assert local.np_kind == "local" and local.np_target == "→ Laptop (lokal)" and local.play_bus is None
    (tmp_path / "q").mkdir()
    quiet = _s217_state(tmp_path / "q", claude_state="idle")
    off = build_popup(replace(quiet, players=()))
    assert off.np_kind == "off" and off.np_label == "nichts aktiv" and off.play_bus is None


def test_s217_hidden_target_with_legacy_default_is_honest(tmp_path: Path) -> None:
    from pwairplay.monitor.window import build_popup

    st = _s217_state(tmp_path)
    wm = build_window(st)
    row = next(r for r in wm.rows if r.id == "kueche")
    assert row.legacy_output and "alte Einrichtung" in row.state_line
    assert "Neustart des Rechners" in row.legacy_tooltip
    assert wm.default_note is not None and "alte Einrichtung" in wm.default_note
    pm = build_popup(st)
    active = [i for i in pm.items if i.active]
    assert len(active) == 1 and active[0].chip == "alte Einrichtung" and "Neustart" in pm.default_note  # type: ignore[operator]


def test_s217_gtk_shows_legacy_and_greys_buttons(tmp_path: Path) -> None:
    pytest.importorskip("gi")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("kein Display")
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    if not Gtk.init_check([])[0]:
        pytest.skip("GTK lässt sich nicht starten")
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.window import MainWindow
    from pwairplay.monitor.window import build_popup

    st = _s217_state(tmp_path)
    acts = _Actions()
    win = MainWindow(None, acts, no_tray=False)  # type: ignore[arg-type]
    win.update(build_window(st))
    row = win.rows["kueche"]
    assert "alte Einrichtung" in row.state.get_text() and "Neustart" in (row.state.get_tooltip_text() or "")
    assert all(not w.play.get_visible() for w in win.rows.values())  # nichts streamt: keine toten Knöpfe
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(replace(st, players=())))
    assert not panel.play.get_sensitive() and not panel.disc.get_sensitive()  # ausgegraut statt tot
    assert "alte Einrichtung" in panel.problems.get_text()
    panel.update(build_popup(st))  # Claude lokal, Chrome pausiert: ▶ bleibt bedienbar
    assert panel.play.get_sensitive() and panel.np_label.get_text() == "LOKAL"
    assert "▶ pausiert" in panel.np_app.get_text()
    win.destroy()


def test_s217_review_paused_beats_live_and_playing_without_stream(tmp_path: Path) -> None:
    from pwairplay.control.mpris import MprisPlayer
    from pwairplay.monitor.window import build_popup
    from test_tray import CHROME_BUS

    st = _state(tmp_path)  # Chrome-Stream läuft auf Onkyo (AirPlay)
    paused = replace(st, players=(MprisPlayer(CHROME_BUS, 60246, "chrome", "Paused", "Lied"),))
    pm = build_popup(paused)
    m = T.build_menu(paused)
    assert pm.np_kind == "pause" and pm.np_label == "Pause · verbunden"  # nicht „streamt“
    assert m.header.startswith("Pausiert: Lied") and m.play_label == "Abspielen"
    # Player spielt, aber ohne Stream: nicht „nichts aktiv“, sondern ehrlich mit Pause-Knopf
    nostream = replace(st, streams=(), players=(MprisPlayer(CHROME_BUS, 60246, "chrome", "Playing", "Lied"),))
    pp = build_popup(nostream)
    assert pp.np_kind == "local" and pp.np_label == "spielt (nicht über AirPlay)"
    assert pp.play_bus == CHROME_BUS and pp.play_pause_icon


def test_default_moved_note() -> None:
    import json

    assert T.default_moved_text({"default_moved": {"from": "raop_sink.x", "to": "alsa_output.pci"}}) == (
        "Standardausgang auf Laptop umgestellt (vorher raop_sink.x)."
    )
    assert T.default_moved_text({"default_moved": [{"from": "a", "to": "b"}]}) is not None
    assert T.default_moved_text({}) is None
    res = _res(
        json.dumps({"written": True, "apply": {"ok": True, "default_moved": {"from": "o", "to": "l"}}})
    )
    assert T.visibility_outcome(res).note == "Standardausgang auf Laptop umgestellt (vorher o)."
    now = T.apply_force_outcome(
        _res(json.dumps({"ok": True, "apply": {"default_moved": {"from": "o", "to": "l"}}}))
    )
    assert now.ok and now.note is not None
