"""S3-1 (GUI): aufgeschobener Neustart des Suchdienstes – blaue Leiste mit „Jetzt übernehmen“, Nachholen in Ruhe
(höchstens alle 60 s, keine Schleife), Routing-Ergebnis und Brücken als Ereignisse. Nur Fakes, kein Live-System."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from pwairplay.monitor import tray as T
from pwairplay.monitor.tray import TrayMonitor, TrayState
from pwairplay.monitor.window import build_popup, build_window
from pwairplay.system.command import CommandResult
from pwairplay.system.context import SystemContext
from pwairplay.system.ops import run_sync
from test_setup_autostart import CTL, UNKNOWN, ctx_unmapped, mon_for
from test_tray import LOCAL, ONKYO, _Actions, _gtk

ENSURE = (CTL, "ensure", "--refresh", "--json")
HINT = "Neue Geräte werden übernommen, sobald nichts über AirPlay läuft (Jetzt übernehmen: …)."
DEFERRED = {
    "ok": True,
    "refreshed": False,
    "refresh_deferred": True,
    "deferred_reason": "airplay_in_use",
    "unmapped_outputs": [UNKNOWN],
    "new_devices": [{"node_name": UNKNOWN, "name": "Onkyo-2"}],
    "in_use": [{"kind": "stream", "node_name": ONKYO, "name": "Onkyo", "app": "Google Chrome"}],
    "bridge_hidden": [],
    "routing_restored": [],
    "routing_failed": [],
    "hints": [HINT],
}
DONE = {
    "ok": True,
    "refreshed": True,
    "refresh_deferred": False,
    "deferred_reason": None,
    "unmapped_outputs": [],
    "new_devices": [],
    "routing_restored": [
        {"kind": "default", "node_name": ONKYO, "app": None, "serial": None, "action": "restored"},
        {"kind": "stream", "node_name": ONKYO, "app": "Google Chrome", "serial": 5010, "action": "unchanged"},
    ],
    "routing_failed": [],
}


def _free(st: TrayState) -> TrayState:
    """Nichts über AirPlay: keine Streams, Standard = Laptop."""
    return replace(st, streams=(), sinks=tuple(replace(s, is_default=s.name == LOCAL) for s in st.sinks))


def _deferred_mon(tmp: Path) -> tuple[SystemContext, TrayMonitor, Any]:
    ctx = ctx_unmapped(tmp)
    r: Any = ctx.runner
    r.add(list(ENSURE), json.dumps(DEFERRED))
    mon = mon_for(ctx)
    op = mon.auto_name_new()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) == ()
    return ctx, mon, r


# ---------------------------------------------------------------- rein


def test_airplay_free(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    st = mon_for(ctx).state
    assert not T.airplay_free(st)  # Chrome streamt auf den Onkyo, Standard = Onkyo
    assert T.airplay_free(_free(st))
    paused = replace(_free(st), streams=tuple(replace(s, pw_state="paused") for s in st.streams))
    assert not T.airplay_free(paused)  # auch ein pausierter Stream an AirPlay belegt
    default_air = replace(_free(st), sinks=tuple(replace(s, is_default=s.name == ONKYO) for s in st.sinks))
    assert not T.airplay_free(default_air)
    assert not T.airplay_free(replace(_free(st), pipewire_error="weg"))
    assert not T.airplay_free(TrayState())


def test_routing_texts_bridges_and_reasons(tmp_path: Path) -> None:
    st = mon_for(ctx_unmapped(tmp_path)).state
    ok, bad = T.routing_texts(
        st,
        DONE["routing_restored"],
        [
            {"kind": "stream", "node_name": "airplay.weg", "app": "Spotify‮", "reason": "sink_missing"},
            {
                "kind": "stream",
                "node_name": LOCAL,
                "app": None,
                "serial": 7,
                "reason": "command_failed",
                "detail": "x",
            },
            {"kind": "default", "node_name": ONKYO, "reason": "neu"},
        ],
    )
    assert len(ok) == 1 and ok[0].startswith("Nach dem Neustart zurückgeholt: Standardausgang → ")
    assert (
        bad[0]
        == "Nach dem Neustart nicht zurückgeholt: Spotify → airplay.weg (Ausgang nach dem Neustart nicht wieder da)"
    )
    assert (
        bad[1]
        == "Nach dem Neustart nicht zurückgeholt: Stream #7 → Laptop (lokal) (Befehl fehlgeschlagen: x)"
    )
    assert bad[2].startswith("Nach dem Neustart nicht zurückgeholt: Standardausgang → ") and bad[2].endswith(
        "(neu)"
    )
    assert T.routing_texts(st, None, "kaputt") == ((), ())
    assert st.report is not None
    t0 = st.report.targets[0]
    assert T.bridge_names(st, [str(t0.id), "fremd"]) == (t0.name, "fremd")
    assert (
        T.deferred_text(())
        == "Neue Geräte gefunden. Sie werden übernommen, sobald nichts über AirPlay läuft."
    )
    assert not T.deferred_reason({"refresh_deferred": True, "deferred_reason": "bridge_only"})


# ---------------------------------------------------------------- Aufschub → Leiste


def test_deferred_shows_blue_bar_in_window_popup_and_menu(tmp_path: Path) -> None:
    _ctx, mon, _r = _deferred_mon(tmp_path)
    st = mon.state
    assert st.refresh_deferred and st.deferred_devices == ("Onkyo-2",)
    want = "Neue Geräte gefunden: Onkyo-2. Sie werden übernommen, sobald nichts über AirPlay läuft."
    assert build_window(st).deferred_note == want and build_window(st).pending_apply is None
    assert build_popup(st).deferred_note == want
    assert T.build_menu(st).deferred_note == want
    assert any("aufschub" in e and "Onkyo-2" in e for e in mon.events)
    # nochmal einlesen: Aufschub bleibt stehen
    st2 = run_sync(mon.refresh(full=True), mon.ctx.loop, timeout=60)
    assert st2.refresh_deferred and build_window(st2).deferred_note == want
    # „Jetzt übernehmen“ traf auf hörbaren Ton → orange Leiste (S2-16) mit --force, blaue weicht
    wm = build_window(st2, ("Onkyo",), "busy")
    assert wm.pending_apply == "Übernehmen der neuen Geräte wartet, weil über Onkyo Ton läuft."
    assert wm.pending_force and wm.deferred_note is None
    assert build_popup(st2, None, ("Onkyo",), "busy").deferred_note is None
    # bridge_only zeigt keine Leiste
    assert build_window(replace(st2, refresh_deferred=False)).deferred_note is None


# ---------------------------------------------------------------- Nachholen in Ruhe, Drosselung


def test_retry_only_when_free_and_throttled(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    loop: Any = ctx.loop
    busy = mon.state
    loop.time += 10 * T.DEFERRED_RETRY_S
    assert mon.retry_deferred() is None  # belegt → nichts
    mon.state = _free(busy)
    loop.time -= 10 * T.DEFERRED_RETRY_S
    assert mon.retry_deferred() is None  # frei, aber < 60 s seit dem letzten ensure
    loop.time += 10 * T.DEFERRED_RETRY_S
    r.add(list(ENSURE), json.dumps(DEFERRED))  # Backend schiebt nochmal auf (Rennen)
    op = mon.retry_deferred()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) is False
    assert mon.state.refresh_deferred
    mon.state = _free(mon.state)
    assert mon.retry_deferred() is None  # keine Schleife: frühestens 60 s nach dem letzten Versuch
    loop.time += T.DEFERRED_RETRY_S - 1
    assert mon.retry_deferred() is None and r.calls.count(ENSURE) == 2
    loop.time += 1
    r.add(list(ENSURE), json.dumps(DONE))
    op = mon.retry_deferred()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) is True
    st = mon.state
    assert not st.refresh_deferred and st.deferred_devices == () and build_window(st).deferred_note is None
    assert any("nachgeholt" in e for e in mon.events)
    assert any("zurück" in e and "Standardausgang" in e for e in mon.events)
    assert not any(
        "Google Chrome" in e and "zurückgeholt" in e for e in mon.events
    )  # unchanged: kein Ereignis
    assert mon.retry_deferred() is None and r.calls.count(ENSURE) == 3


def test_retry_without_tray_ever_seeing_busy(tmp_path: Path) -> None:
    """K-d: der Tray hat „belegt“ nie gesehen (Backend sah etwas, das der Tray nicht sieht) → trotzdem nachholen."""
    ctx, mon, r = _deferred_mon(tmp_path)
    loop: Any = ctx.loop
    mon.state = _free(mon.state)  # erster Blick nach dem Aufschub: frei
    loop.time += T.DEFERRED_RETRY_S
    r.add(list(ENSURE), json.dumps(DONE))
    op = mon.retry_deferred()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) is True


def test_deferred_cleared_callback_and_ensure_running(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    loop: Any = ctx.loop
    calls: list[int] = []
    mon.on_deferred_cleared = lambda: calls.append(1)
    mon.state = _free(mon.state)
    loop.time += T.DEFERRED_RETRY_S
    r.add(list(ENSURE), json.dumps(DONE))
    op = mon.retry_deferred()
    assert op is not None and mon.ensure_running and mon.state.ensure_running
    assert not T.build_menu(mon.state).reapply_sensitive and not build_popup(mon.state).adopt_sensitive
    run_sync(op, ctx.loop, timeout=10)
    assert not mon.ensure_running and not mon.state.ensure_running and calls == [1]
    assert T.build_menu(mon.state).reapply_sensitive
    mon.clear_deferred("nochmal")  # nichts aufgeschoben → kein zweiter Aufruf
    assert calls == [1]


def test_routing_note_cleared_on_clean_restart(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    mon = mon_for(ctx)
    failed = [{"kind": "default", "node_name": ONKYO, "reason": "sink_missing"}]
    mon.note_apply_output(CommandResult(("x",), 0, _apply_out(routing_failed=failed), ""))
    assert mon.state.routing_note is not None
    mon.note_apply_output(CommandResult(("x",), 0, _apply_out(restarted=False, routing_failed=[]), ""))
    assert mon.state.routing_note is not None  # kein Neustart: bleibt
    mon.note_apply_output(
        CommandResult(("x",), 0, _apply_out(restarted=True, routing_restored=[], routing_failed=[]), "")
    )
    assert mon.state.routing_note is None  # Neustart ohne Fehlschlag, auch ohne zurückgeholte Einträge


def test_monitor_builds_apply_only_in_reapply_and_apply_now() -> None:
    """K-g (statisch): ``apply``/``--force`` setzt der Monitor nur in reapply und apply_now zusammen; das
    automatische Benennen/Nachholen ruft nur ``ensure --refresh --json``, das automatische Neuverbinden (S3-11)
    nur ``reconnect <id> --json`` – nie apply, nie --force."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(T))
    mon_cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TrayMonitor")
    funcs = {f.name: f for f in mon_cls.body if isinstance(f, ast.FunctionDef)}

    def literals(node: ast.AST) -> set[str]:
        return {c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str)}

    def argv_words(node: ast.AST) -> set[str]:
        """Zeichenketten in Listen-Literalen (argv), z. B. ``[cmd, "apply", "--yes"]``."""
        return {w for lst in ast.walk(node) if isinstance(lst, ast.List) for w in literals(lst)}

    with_apply = {name for name, f in funcs.items() if "apply" in argv_words(f)}
    with_force = {name for name, f in funcs.items() if "--force" in literals(f)}
    assert with_apply == {"reapply", "apply_now"}
    assert with_force == {"apply_now"}
    # S3-11: ``reconnect`` setzt nur _run_reconnect zusammen, ohne --yes/--force/apply
    with_reconnect = {name for name, f in funcs.items() if "reconnect" in argv_words(f)}
    assert with_reconnect == {"_run_reconnect"}
    rec_lists = [
        [e.value for e in n.elts if isinstance(e, ast.Constant)]
        for n in ast.walk(funcs["_run_reconnect"])
        if isinstance(n, ast.List)
    ]
    # Automatik mit --if-zombie (Backend prüft frisch), Klick ohne
    assert rec_lists == [["reconnect", "--if-zombie", "--json"], ["reconnect", "--json"]]
    helper = {
        "auto_name_new": "_ensure_refresh",
        "retry_deferred": "_ensure_refresh",
        "auto_reconnect": "_run_reconnect",
    }
    for name, via in [*helper.items(), ("_track_links", None)]:
        lits = literals(funcs[name])
        assert not lits & {"apply", "--force", "--yes", "ensure", "reconnect", "repair"}
        assert not any(isinstance(a, ast.Attribute) and a.attr == "runner" for a in ast.walk(funcs[name]))
        calls = {
            c.func.attr
            for c in ast.walk(funcs[name])
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
        }
        if via is not None:
            assert via in calls
        assert not calls & {"reapply", "apply_now", "apply_force", "repair_run", "restart_audio", "reconnect"}
    ens = funcs["_ensure_refresh"]
    lists = [
        [e.value for e in n.elts if isinstance(e, ast.Constant)]
        for n in ast.walk(ens)
        if isinstance(n, ast.List)
    ]
    assert lists == [["ensure", "--refresh", "--json"]]


def test_retry_ignores_named_tried_but_not_running_ops(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    loop: Any = ctx.loop
    assert UNKNOWN in mon._named_tried  # auto_name_new nimmt das Gerät nicht noch einmal
    assert mon.auto_name_new() is None
    mon.retry_deferred()  # belegt → scharf
    mon.state = _free(mon.state)
    loop.time += T.DEFERRED_RETRY_S
    mon2_state = mon.state
    mon.state = replace(mon2_state, service_configured=False)
    assert mon.retry_deferred() is None  # nicht eingerichtet: nichts
    mon.state = mon2_state
    r.add(list(ENSURE), json.dumps(DONE))
    op = mon.retry_deferred()
    assert op is not None
    assert mon.retry_deferred() is None  # läuft schon
    assert run_sync(op, ctx.loop, timeout=10) is True


def test_retry_command_error_is_logged(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    loop: Any = ctx.loop
    mon.retry_deferred()
    mon.state = _free(mon.state)
    loop.time += T.DEFERRED_RETRY_S
    r.add(list(ENSURE), returncode=1, stderr="kaputt")
    op = mon.retry_deferred()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) is False
    assert mon.state.refresh_deferred and any("Nachholen fehlgeschlagen: kaputt" in e for e in mon.events)


# ---------------------------------------------------------------- Jetzt übernehmen = apply --yes --json


def _apply_out(**apply: Any) -> str:
    base: dict[str, Any] = {"ok": True, "busy": False, "busy_outputs": [], "not_removed": []}
    base.update(apply)
    return json.dumps({"ok": True, "error": None, "apply": base})


def test_adopt_now_clears_deferred_and_reports_routing(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    failed = [{"kind": "stream", "node_name": ONKYO, "app": "Google Chrome", "reason": "not_confirmed"}]
    r.add([CTL, "apply", "--yes", "--json"], _apply_out(routing_restored=[], routing_failed=failed))
    res = run_sync(mon.apply_now(force=False), ctx.loop, timeout=5)
    assert res.ok
    st = mon.state
    assert not st.refresh_deferred
    note = st.routing_note
    assert note is not None and note.startswith("Nach dem Neustart nicht zurückgeholt: Google Chrome → ")
    assert note.endswith("(nicht bestätigt)")
    assert note in T.build_menu(st).problems and note in build_popup(st).problems
    assert any(h.level == "warn" and h.text == note for h in build_window(st).hints)
    assert any("warnung" in e and "nicht zurückgeholt" in e for e in mon.events)
    # Einlesen behält die Warnung; „Ausgang wählen“ von Hand räumt sie ab
    st = run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    assert st.routing_note == note
    r.add(["wpctl", "set-default", "89"], "")
    assert run_sync(mon.select_output(LOCAL), ctx.loop, timeout=5) == []
    assert mon.state.routing_note is None


def test_adopt_busy_keeps_deferred(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    busy = [{"node_id": 412, "node_name": ONKYO, "name": "Onkyo", "reason": "audible"}]
    out = json.dumps(
        {"ok": False, "error": {"code": "busy", "message": ""}, "apply": {"busy": True, "busy_outputs": busy}}
    )
    r.add([CTL, "apply", "--yes", "--json"], out, returncode=75)
    res = run_sync(mon.apply_now(force=False), ctx.loop, timeout=5)
    assert not res.ok and res.busy_outputs == ("Onkyo",)
    assert mon.state.refresh_deferred  # wartet weiter; die GUI bietet jetzt „Jetzt anwenden“ (--force)


def test_bridge_hidden_from_hide_show_and_ensure(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    mon = mon_for(ctx)
    assert mon.state.report is not None
    t0 = mon.state.report.targets[0]
    mon.note_apply_output(CommandResult(("x",), 0, _apply_out(bridge_hidden=[str(t0.id)]), ""))
    want = f"AirCast-Brücke {t0.name} erkannt und ausgeblendet (★ zum Einblenden)"
    assert any(want in e for e in mon.events)
    mon.note_apply_output(CommandResult(("x",), 0, "kein json", ""))  # ohne JSON: nichts, kein Fehler
    r: Any = ctx.runner
    r.add(list(ENSURE), json.dumps({**DONE, "bridge_hidden": ["fremd"], "routing_restored": []}))
    op = mon.auto_name_new()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) == (UNKNOWN,)
    assert any("AirCast-Brücke fremd erkannt" in e for e in mon.events)
    assert not mon.state.refresh_deferred


# ---------------------------------------------------------------- GTK (nur mit Display)


def test_gtk_deferred_bar(tmp_path: Path) -> None:
    _gtk()
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.tray.menu import build_menu as gtk_menu
    from pwairplay.gui.window import MainWindow

    _ctx, mon, _r = _deferred_mon(tmp_path)
    st = mon.state
    acts = _Actions()
    win = MainWindow(None, acts, no_tray=False)  # type: ignore[arg-type]
    win.update(build_window(st))
    assert win.deferred.get_visible() and win.deferred_text.get_text().startswith(
        "Neue Geräte gefunden: Onkyo-2."
    )
    assert not win.pending.get_visible()
    assert "pa-infobox" in win.deferred.get_style_context().list_classes()
    assert win.adopt_now.get_label() == "Jetzt übernehmen (AirPlay setzt kurz aus)"
    win.adopt_now.clicked()
    assert acts.calls == [("adopt_now", ())]
    win.set_applying(True)
    assert not win.adopt_now.get_sensitive()
    win.set_applying(False)
    assert win.adopt_now.get_sensitive() and win.again.get_sensitive()
    win.update(build_window(replace(st, ensure_running=True)))  # K-f: ensure --refresh läuft
    assert not win.adopt_now.get_sensitive() and not win.again.get_sensitive()
    win.set_applying(False)
    assert not win.adopt_now.get_sensitive()
    win.update(build_window(st))
    assert win.adopt_now.get_sensitive() and win.again.get_sensitive()
    win.update(build_window(st, ("Onkyo",), "busy"))
    assert not win.deferred.get_visible() and win.pending.get_visible()
    assert win.apply_now.get_label() == "Jetzt anwenden (Ton setzt kurz aus)"
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(st))
    assert panel.deferred.get_visible() and "Onkyo-2" in panel.deferred_text.get_text()
    assert panel.adopt_now.get_sensitive()
    panel.update(build_popup(replace(st, ensure_running=True)))
    assert not panel.adopt_now.get_sensitive()
    panel.update(build_popup(st))
    panel.adopt_now.clicked()
    assert acts.calls[-1] == ("adopt_now", ())
    panel.update(build_popup(replace(st, refresh_deferred=False)))
    assert not panel.deferred.get_visible()
    menu = gtk_menu(T.build_menu(st), acts, mnemonic=True)  # type: ignore[arg-type]
    item = [i for i in menu.get_children() if i.get_label() == "Jetzt übernehmen (AirPlay setzt kurz aus)"]
    assert len(item) == 1
    item[0].activate()
    assert acts.calls[-1] == ("adopt_now", ())
    win.destroy()


def test_retry_clears_when_nothing_left(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    loop: Any = ctx.loop
    mon.retry_deferred()
    mon.state = _free(mon.state)
    loop.time += T.DEFERRED_RETRY_S
    r.add(list(ENSURE), json.dumps({"ok": True, "refreshed": False, "unmapped_outputs": []}))
    op = mon.retry_deferred()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) is True
    assert not mon.state.refresh_deferred and any("kein Neustart mehr nötig" in e for e in mon.events)


def test_new_reason_gone_and_unknown_reason(tmp_path: Path) -> None:
    st = mon_for(ctx_unmapped(tmp_path)).state
    _ok, bad = T.routing_texts(
        st,
        [],
        [
            {"kind": "stream", "node_name": "airplay.x", "app": "Chrome", "reason": "sink_not_expected"},
            {"kind": "stream", "node_name": "airplay.x", "app": "Chrome", "reason": "ganz_neu"},
        ],
    )
    assert bad[0].endswith(
        "(Ausgang gibt es nach den neuen Regeln nicht mehr (ausgeblendet oder ohne eigene Regel))"
    )
    assert bad[1].endswith("(ganz_neu)")  # unbekannte Gründe roh
    gone = T.gone_texts(
        st, [{"stream_id": 5, "serial": 50, "app": "mpv", "node_name": LOCAL}, {"serial": 9}, "x"]
    )
    assert gone == (
        "mpv lief vorher auf Laptop (lokal), gibt es nach dem Neustart nicht mehr (Programm beendet?)",
        "Stream #9 lief vorher auf ?, gibt es nach dem Neustart nicht mehr (Programm beendet?)",
    )


def test_routing_gone_only_event_no_warning(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    mon = mon_for(ctx)
    gone = [{"stream_id": 5, "serial": 50, "app": "mpv", "node_name": ONKYO}]
    mon.note_apply_output(CommandResult(("x",), 0, _apply_out(routing_gone=gone, routing_restored=[]), ""))
    assert any("mpv lief vorher auf" in e for e in mon.events)
    assert mon.state.routing_note is None and not any(
        "lief vorher" in p for p in T.build_menu(mon.state).problems
    )


def test_unreadable_in_use_keeps_device_names(tmp_path: Path) -> None:
    """``in_use.kind = unreadable`` (z. B. PID-Wechsel des Suchdienstes): Leiste nennt nur new_devices bzw. die
    vom Tray gesehenen neuen Ausgänge, nie Einträge aus ``in_use``."""
    ctx = ctx_unmapped(tmp_path)
    r: Any = ctx.runner
    unreadable = [
        {"kind": "unreadable", "node_name": "", "name": "Suchdienst (PID 42) nicht im PipeWire-Graphen"}
    ]
    r.add(list(ENSURE), json.dumps({**DEFERRED, "in_use": unreadable, "new_devices": []}))
    mon = mon_for(ctx)
    op = mon.auto_name_new()
    assert op is not None
    run_sync(op, ctx.loop, timeout=10)
    note = build_window(mon.state).deferred_note
    assert note is not None and "PID" not in note and "Suchdienst" not in note
    assert mon.state.deferred_devices == (mon.state.sink_by_name(UNKNOWN).display,)  # type: ignore[union-attr]


def test_reapply_reports_routing_and_clears_deferred(tmp_path: Path) -> None:
    ctx, mon, r = _deferred_mon(tmp_path)
    failed = [{"kind": "default", "node_name": ONKYO, "reason": "sink_missing"}]
    r.add([CTL, "apply", "--yes", "--json"], _apply_out(routing_failed=failed))
    res = run_sync(mon.reapply(), ctx.loop, timeout=5)
    assert res.ok and not mon.state.refresh_deferred
    assert mon.state.routing_note is not None and "Standardausgang" in mon.state.routing_note
    busy = [{"node_id": 412, "node_name": ONKYO, "name": "Onkyo", "reason": "audible"}]
    out = json.dumps({"ok": False, "error": None, "apply": {"busy": True, "busy_outputs": busy}})
    r.add([CTL, "apply", "--yes", "--json"], out, returncode=75)
    res = run_sync(mon.reapply(), ctx.loop, timeout=5)
    assert not res.ok and res.busy_outputs == ("Onkyo",)
