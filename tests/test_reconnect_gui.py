"""S3-11 (GUI): Zombie-Ausgang (Sink RUNNING, ``link`` = not_connected) ehrlich anzeigen, Knopf „Neu verbinden“,
automatisches Neuverbinden mit Gnadenfrist 30 s, Drossel 120 s und Abbruch nach 3 Versuchen. Nur Fakes, kein
Live-System (nie ein echtes reconnect/apply)."""

from __future__ import annotations

import dataclasses
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pwairplay.model import OutputState, OutputTraffic
from pwairplay.monitor import repair
from pwairplay.monitor import tray as T
from pwairplay.monitor import window as W
from pwairplay.monitor.tray import IconState, TrayMonitor, TrayState
from pwairplay.monitor.window import build_popup, build_window
from pwairplay.services import hide_now, linkstate, traffic
from pwairplay.services.discover import show_argv
from pwairplay.system.command import CommandResult
from pwairplay.system.fake import fake_paths
from pwairplay.system.ops import run_sync
from test_tray import LOCAL, ONKYO, _Actions, _gtk, refreshed, tray_ctx

CTL = "/opt/bin/airplayctl"


def _zombie(st: TrayState, link: str | None = T.LINK_NOT_CONNECTED) -> TrayState:
    return replace(st, sinks=tuple(replace(s, link=link) if s.name == ONKYO else s for s in st.sinks))


def _mon(tmp: Path) -> tuple[TrayMonitor, Any, Any, str]:
    mon = refreshed(tray_ctx(tmp))
    sink = mon.state.sink_by_name(ONKYO)
    assert sink is not None and sink.state == OutputState.STREAMING
    mon.state = _zombie(mon.state)
    return mon, mon.ctx.runner, mon.ctx.loop, T.reconnect_key(sink)


def _out(ok: bool, *, error: str | None = None, link: str = "connected", waited: float = 3.2) -> str:
    return json.dumps(
        {
            "ok": ok,
            "target": "x",
            "sink": ONKYO,
            "before": {"state": "running", "link": "not_connected"},
            "after": {"state": "running", "link": link},
            "waited_s": waited,
            "error": error,
        }
    )


def _argv(key: str) -> list[str]:
    return [CTL, "reconnect", key, "--json"]


# ---------------------------------------------------------------- rein


def test_link_value_and_is_zombie() -> None:
    assert T.link_value(None) is None
    assert T.link_value("connected") == "connected"
    assert T.link_value(SimpleNamespace(value="not_connected")) == "not_connected"  # Enum geht auch
    assert T.link_value("komisch") == "unknown"
    base = T.SinkInfo(1, "airplay.x", "X", True, True, OutputState.STREAMING, link="not_connected")
    assert T.is_zombie(base)
    assert not T.is_zombie(replace(base, link="unknown"))
    assert not T.is_zombie(replace(base, link=None))  # älteres Backend: kein Zombie-Verhalten
    assert not T.is_zombie(replace(base, state=OutputState.IDLE))
    assert not T.is_zombie(replace(base, airplay=False))
    assert not T.is_zombie(None)
    assert T.reconnect_key(base) == "airplay.x"
    assert T.reconnect_key(replace(base, target_id="onkyo")) == "airplay.x"  # type: ignore[arg-type]  # S3
    assert T.can_reconnect(base) and not T.can_reconnect(replace(base, name="raop_sink.h.1.2.3.4.7000"))


def test_sinks_from_reads_link_from_report(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    rep = mon.state.report
    assert rep is not None
    targets = tuple(
        replace(t, outputs=tuple(replace(o, link="not_connected") for o in t.outputs)) for t in rep.targets
    )
    sinks = T.sinks_from(mon._snap.graph, replace(rep, targets=targets))  # type: ignore[union-attr]
    onkyo = next(s for s in sinks if s.name == ONKYO)
    assert onkyo.link == "not_connected" and T.is_zombie(onkyo)
    assert next(s for s in sinks if s.name == LOCAL).link is None


def test_refresh_annotates_link_with_main_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mon = TrayMonitor(tray_ctx(tmp_path), airplayctl=CTL)
    pids: list[int | None] = []

    def reader(pid: int | None, pending: bool) -> linkstate.LinkContext:
        pids.append(pid)
        assert not pending
        return linkstate.LinkContext(pid, frozenset(), {})

    def annotate(report: Any, _l: Any) -> Any:
        ts = tuple(
            replace(t, outputs=tuple(replace(o, link="not_connected") for o in t.outputs))
            for t in report.targets
        )
        return replace(report, targets=ts)

    monkeypatch.setattr(T.linkstate, "annotate", annotate)
    mon.link_reader = reader
    st = run_sync(mon.refresh(full=True), mon.ctx.loop, timeout=60)
    assert pids == [10]  # MainPID des aktiven Suchdienstes
    assert T.is_zombie(st.sink_by_name(ONKYO))
    assert mon._zombie_since  # Takt zählt für die Gnadenfrist


def test_apply_pending_means_no_zombie(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Steht ein Neustart des Suchdienstes an (``hide_now.apply_pending``), gilt ``link`` als unknown: kein
    Zombie, keine Warnung, keine Automatik (wie ``airplayctl status``)."""
    ctx = dataclasses.replace(tray_ctx(tmp_path), paths=fake_paths(tmp_path / "pwa"))
    seen: list[bool] = []

    def reader(pid: int | None, pending: bool) -> linkstate.LinkContext:
        seen.append(pending)
        return linkstate.LinkContext(pid, frozenset(), {}, pending=pending)

    def annotate(report: Any, lctx: Any) -> Any:  # ohne pending: alle Ausgänge ohne Verbindung
        link = "unknown" if lctx.pending else "not_connected"
        ts = tuple(
            replace(t, outputs=tuple(replace(o, link=link) for o in t.outputs)) for t in report.targets
        )
        return replace(report, targets=ts)

    monkeypatch.setattr(T.linkstate, "annotate", annotate)
    mon = TrayMonitor(ctx, airplayctl=CTL)
    mon.link_reader = reader
    marker = hide_now.pending_path(ctx)
    assert marker is not None
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("pid=10\n", encoding="utf-8")  # gleiche MainPID wie der laufende Suchdienst
    st = run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    assert seen == [True]
    assert not T.zombie_sinks(st)
    m = T.build_menu(st)
    assert m.reconnect == () and not any("nicht verbunden" in p for p in m.problems)
    row = next(x for x in build_window(st).rows if x.sink_key == ONKYO)
    assert not row.zombie and row.dot == "live"
    ctx.loop.time += 10 * T.ZOMBIE_GRACE_S  # type: ignore[attr-defined]
    assert mon.auto_reconnect() is None
    marker.unlink()  # Neustart erledigt → Zombie wird wieder erkannt
    st = run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    assert seen[-1] is False and T.is_zombie(st.sink_by_name(ONKYO))


def test_fake_context_reads_no_proc(tmp_path: Path) -> None:
    assert TrayMonitor(tray_ctx(tmp_path), airplayctl=CTL).link_reader is None


# ---------------------------------------------------------------- Anzeige


def test_zombie_display_menu_popup_window(tmp_path: Path) -> None:
    mon, _r, _l, key = _mon(tmp_path)
    st = mon.state
    assert T.icon_state(st) == IconState.WARNING
    m = T.build_menu(st)
    assert "streamt" not in m.tooltip and "Gerät nicht verbunden" in m.tooltip
    assert m.header.startswith("Gerät nicht verbunden: ")
    assert any(p.endswith(": Gerät nicht verbunden") for p in m.problems)
    assert [(e.key, e.running) for e in m.reconnect] == [(key, False)] and m.reconnect_sensitive
    assert m.reconnect[0].label.endswith(" neu verbinden")
    onkyo_entry = next(e for e in m.outputs if e.key == ONKYO)
    assert onkyo_entry.label.endswith("– Gerät nicht verbunden")
    pm = build_popup(st)
    assert pm.np_kind == "warn" and pm.np_label == "Gerät nicht verbunden"
    assert next(i for i in pm.items if i.key == ONKYO).chip == "nicht verbunden"
    assert pm.reconnect == m.reconnect
    wm = build_window(st)
    row = next(r for r in wm.rows if r.sink_key == ONKYO)
    assert row.zombie and row.dot == "warn" and row.label_text == "Gerät nicht verbunden"
    assert row.state_line.startswith("Gerät nicht verbunden") and not row.playing
    assert row.reconnect_key == key and not row.reconnecting
    assert any(s.label == "Gerät" and s.kind == "bad" for s in row.steps)
    assert row.verdict is not None and row.verdict.level == "warn" and "nicht verbunden" in row.verdict.title
    assert "0 streamen" in wm.summary


def test_diag_not_connected_but_sleeping_is_idle(tmp_path: Path) -> None:
    """S4: ``not_connected`` ohne laufenden Sink ist kein Fehler, sondern „keine Sitzung (schläft)“."""
    st = refreshed(tray_ctx(tmp_path)).state
    idle = replace(
        st,
        sinks=tuple(
            replace(s, link="not_connected", state=OutputState.IDLE) if s.name == ONKYO else s
            for s in st.sinks
        ),
    )
    row = next(r for r in build_window(idle).rows if r.sink_key == ONKYO)
    step = next(s for s in row.steps if s.label == "Gerät")
    assert step.kind == "idle" and step.detail == "keine Sitzung (schläft)"
    assert not row.zombie and row.reconnect_key == ONKYO  # RECONNECT_ALWAYS: Knopf trotzdem
    row = next(r for r in build_window(_zombie(st)).rows if r.sink_key == ONKYO)
    assert next(s for s in row.steps if s.label == "Gerät").kind == "bad"


@pytest.mark.parametrize("link", [None, "unknown"])
def test_unknown_or_missing_link_shows_as_before(tmp_path: Path, link: str | None) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    st = _zombie(mon.state, link)
    assert T.icon_state(st) == IconState.STREAMING
    assert T.build_menu(st).reconnect == () and build_popup(st).np_label == "streamt"
    row = next(r for r in build_window(st).rows if r.sink_key == ONKYO)
    assert row.dot == "live" and row.reconnect_key == ONKYO  # RECONNECT_ALWAYS
    assert not any(s.label == "Gerät" for s in row.steps)


def test_connected_link_shows_device_step(tmp_path: Path) -> None:
    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    row = next(r for r in build_window(st).rows if r.sink_key == ONKYO)
    assert row.dot == "live" and any(s.label == "Gerät" and s.kind == "ok" for s in row.steps)


# ---------------------------------------------------------------- Knopf


def test_button_reconnects_with_spinner_and_event(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(_argv(key), _out(True))
    op = mon.reconnect(key)
    assert op is not None
    assert mon.reconnecting == key and mon.state.reconnecting == key and not mon.state.reconnect_free
    m = T.build_menu(mon.state)
    assert (
        m.reconnect[0].running
        and not m.reconnect_sensitive
        and not m.reconnect[0].label.endswith("verbinden")
    )
    assert not m.reapply_sensitive and not mon._may_ensure()  # kein ensure/Neu einlesen während reconnect
    assert next(x for x in build_window(mon.state).rows if x.sink_key == ONKYO).reconnecting
    assert mon.reconnect(key) is None and mon.auto_reconnect() is None  # nie zwei gleichzeitig
    res = run_sync(op, loop, timeout=10)
    assert res.ok and res.waited_s == 3.2
    assert r.calls.count(tuple(_argv(key))) == 1
    assert mon.state.reconnecting is None and mon.state.reconnect_free
    assert any("verbinden" in e and "neu verbunden (3.2 s)" in e for e in mon.events)


def test_button_failure_shows_warning(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(_argv(key), _out(False, error="Gerät antwortet nicht", link="not_connected"), returncode=1)
    op = mon.reconnect(key)
    assert op is not None
    res = run_sync(op, loop, timeout=10)
    assert not res.ok and res.error == "Gerät antwortet nicht"
    probs = T.build_menu(mon.state).problems
    assert any("Neu verbinden fehlgeschlagen – Gerät antwortet nicht" in p for p in probs)
    assert any("fehlgeschlagen" in e for e in mon.events)
    assert mon._auto_fails == {}  # Klick zählt nicht für die Automatik


def _coded(code: str, error: str | None = None, rc: int = 1) -> CommandResult:
    data = {"ok": False, "target": "x", "sink": ONKYO, "error": error, "code": code, "note": None}
    return CommandResult(("x",), rc, json.dumps(data), "")


def test_outcome_codes_and_note() -> None:
    out = T.reconnect_outcome(_coded("not_connected"), "k", "Onkyo")
    assert (
        not out.ok and out.code == "not_connected" and out.error == "Gerät danach weiterhin nicht verbunden"
    )
    out = T.reconnect_outcome(_coded("discover_not_running", "Suchdienst läuft nicht (x)", 4), "k", "O")
    assert out.error == "Suchdienst läuft nicht"
    assert T.reconnect_outcome(_coded("command_failed", "pactl: kaputt"), "k", "O").error == "pactl: kaputt"
    # Sink lief nicht: ok mit Hinweis, auch wenn danach (noch) nicht verbunden
    ok = json.dumps(
        {
            "ok": True,
            "after": {"state": "suspended", "link": "not_connected"},
            "waited_s": 0.0,
            "error": None,
            "code": None,
            "note": "verbindet beim nächsten Abspielen",
        }
    )
    out = T.reconnect_outcome(CommandResult(("x",), 0, ok, ""), "k", "O")
    assert out.ok and out.note == "verbindet beim nächsten Abspielen"
    assert not T.reconnect_outcome(CommandResult(("x",), 1, "kaputt", "fehler"), "k", "O").unsupported


def _auto(key: str) -> list[str]:
    return [CTL, "reconnect", key, "--if-zombie", "--json"]


def _code(code: str, *, ok: bool = False) -> str:
    return json.dumps({"ok": ok, "target": None, "sink": ONKYO, "error": None if ok else "x", "code": code})


def _grace(mon: TrayMonitor, loop: Any) -> Any:
    """Zombie zum ersten Mal sehen, Gnadenfrist abwarten, automatischen Versuch starten."""
    assert mon.auto_reconnect() is None
    loop.time += T.ZOMBIE_GRACE_S
    op = mon.auto_reconnect()
    assert op is not None
    return op


def _pids(r: Any, *pids: int) -> None:
    """``systemctl --user show``: nacheinander diese MainPIDs (für vorher/nachher)."""
    seq = iter(pids)

    def show(key: tuple[str, ...]) -> CommandResult:
        pid = next(seq, pids[-1])
        out = (
            f"LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\nMainPID={pid}\n"
        )
        return CommandResult(key, 0, out, "")

    r.responses[tuple(show_argv())] = show


def test_success_note_in_event(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    data = {
        "ok": True,
        "after": {"state": "idle", "link": "not_connected"},
        "waited_s": 0.0,
        "error": None,
        "code": None,
        "note": "verbindet beim nächsten Abspielen",
    }
    r.add(_argv(key), json.dumps(data))
    op = mon.reconnect(key)
    assert op is not None and run_sync(op, loop, timeout=10).ok
    assert any("neu verbunden – verbindet beim nächsten Abspielen" in e for e in mon.events)


# ---------------------------------------------------------------- Automatik


def test_auto_uses_if_zombie_click_does_not(tmp_path: Path) -> None:
    """B1: Automatik immer ``reconnect <sink.name> --if-zombie --json``, der Klick ohne --if-zombie."""
    mon, r, loop, key = _mon(tmp_path)
    assert key == ONKYO  # node.name, nie die Ziel-ID
    r.add(_auto(key), _out(True))
    run_sync(_grace(mon, loop), loop, timeout=10)
    r.add(_argv(key), _out(True))
    op = mon.reconnect(key)
    assert op is not None
    run_sync(op, loop, timeout=10)
    rec = [c for c in r.calls if c[1:2] == ("reconnect",)]
    assert rec == [tuple(_auto(key)), tuple(_argv(key))]


def test_not_zombie_is_no_failure_and_restarts_grace(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), _code("not_zombie", ok=True))
    res = run_sync(_grace(mon, loop), loop, timeout=10)
    assert res.ok and res.code == "not_zombie"
    assert mon._auto_fails == {} and key not in mon._success_at and key not in mon._zombie_since
    assert any("kein Zombie mehr" in e for e in mon.events)
    loop.time += 1
    assert mon.auto_reconnect() is None and mon._zombie_since[key] == loop.time  # Gnadenfrist neu


def test_auto_grace_throttle_give_up_and_reset(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), _out(False, error="aus", link="not_connected"), returncode=1)
    assert mon.auto_reconnect() is None  # zum ersten Mal gesehen
    loop.time += T.ZOMBIE_GRACE_S - 1
    assert mon.auto_reconnect() is None  # Gnadenfrist läuft
    loop.time += 1
    for n in (1, 2, 3):
        op = mon.auto_reconnect()
        assert op is not None, n
        assert not run_sync(op, loop, timeout=10).ok
        assert any(f"Versuch {n} von 3" in e for e in mon.events)
        loop.time += T.RECONNECT_THROTTLE_S - 1
        assert mon.auto_reconnect() is None  # Drossel: höchstens einmal je 120 s
        loop.time += 1
    assert r.calls.count(tuple(_auto(key))) == 3
    assert mon.auto_reconnect() is None  # aufgegeben
    loop.time += 10 * T.RECONNECT_THROTTLE_S
    assert mon.auto_reconnect() is None and r.calls.count(tuple(_auto(key))) == 3
    name = mon.state.sink_by_name(ONKYO).display  # type: ignore[union-attr]
    give_up = f"{name}: Gerät antwortet nicht – eingeschaltet? Neu verbinden"
    probs = T.build_menu(mon.state).problems
    assert give_up in probs and not any(p.endswith(": Gerät nicht verbunden") for p in probs)
    assert T.build_menu(mon.state).reconnect  # Knopf bleibt
    # connected zählt erst nach 60 s am Stück (S1)
    zombie = mon.state
    mon.state = _zombie(zombie, "connected")
    assert mon.auto_reconnect() is None
    loop.time += T.RECONNECT_CONFIRM_S - 1
    mon.auto_reconnect()
    assert key in mon._given_up  # 59 s reichen nicht
    loop.time += 1
    mon.auto_reconnect()
    assert (
        mon._auto_fails == {} and mon._given_up == set() and give_up not in T.build_menu(mon.state).problems
    )
    mon.state = zombie
    op = _grace(mon, loop)
    assert any("Versuch 1 von 3" in e for e in list(mon.events)[-2:])
    run_sync(op, loop, timeout=10)


def test_relapse_after_success_counts_as_failure(tmp_path: Path) -> None:
    """S1: Gerät nimmt kurz an und schickt dann RST → „Erfolg“ mit Rückfall innerhalb von 5 min zählt als
    Fehlversuch; nach 3 solchen Runden ist Schluss (keine Endlosschleife)."""
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), _out(True))
    op = _grace(mon, loop)
    for n in (1, 2, 3):
        assert run_sync(op, loop, timeout=10).ok
        assert key in mon._success_at
        loop.time += 5
        mon.auto_reconnect()  # nächster Takt: wieder Zombie
        assert mon._auto_fails[key] == n and key not in mon._success_at
        loop.time += T.RECONNECT_THROTTLE_S
        op = mon.auto_reconnect()
        if n < 3:
            assert op is not None
    assert op is None and key in mon._given_up
    assert sum("wieder verloren" in e for e in mon.events) == 3
    assert r.calls.count(tuple(_auto(key))) == 3


def test_success_confirmed_after_60s_and_late_relapse_is_new_episode(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    zombie = mon.state
    mon._auto_fails[key] = 2
    r.add(_auto(key), _out(True))
    run_sync(_grace(mon, loop), loop, timeout=10)
    assert mon._auto_fails[key] == 2  # noch nicht bestätigt
    mon.state = _zombie(zombie, "connected")
    mon.auto_reconnect()
    loop.time += T.RECONNECT_CONFIRM_S
    mon.auto_reconnect()
    assert mon._auto_fails == {} and key not in mon._success_at
    # ohne bestätigten Erfolg, aber nach mehr als 5 min: kein Fehlversuch
    mon._success_at[key] = loop.time
    mon.state = _zombie(zombie, "unknown")
    loop.time += T.RECONNECT_RELAPSE_S + 1
    mon.auto_reconnect()
    mon.state = zombie
    mon.auto_reconnect()
    assert mon._auto_fails == {}


def test_at_most_five_automatic_attempts_per_hour(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(
        _auto(key), _code("not_zombie", ok=True)
    )  # zählt nie als Fehlversuch – nur die Stundengrenze greift
    t0 = loop.time
    mon.auto_reconnect()
    loop.time += T.ZOMBIE_GRACE_S
    done = 0
    while loop.time < t0 + T.RECONNECT_HOUR_S - T.RECONNECT_THROTTLE_S:
        op = mon.auto_reconnect()
        if op is not None:
            run_sync(op, loop, timeout=10)
            done += 1
        loop.time += 5
    assert done == T.RECONNECT_HOURLY_MAX
    first = mon._auto_times[key][0]
    while loop.time < first + T.RECONNECT_HOUR_S:
        assert mon.auto_reconnect() is None
        loop.time += 30
    loop.time = first + T.RECONNECT_HOUR_S
    assert mon.auto_reconnect() is not None  # älteste Stunde vorbei


def test_not_own_final_only_with_same_main_pid(tmp_path: Path) -> None:
    """S2: not_own nur endgültig, wenn die MainPID vor und nach dem Aufruf gleich war."""
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), _code("not_own"), returncode=1)
    _pids(r, 10, 11)  # Suchdienst wurde dazwischen neu gestartet
    run_sync(_grace(mon, loop), loop, timeout=10)
    assert key not in mon._never_auto and mon._auto_fails == {}  # ignoriert
    loop.time += T.RECONNECT_THROTTLE_S
    _pids(r, 11, 11)
    op = mon.auto_reconnect()
    assert op is not None
    run_sync(op, loop, timeout=10)
    assert key in mon._never_auto
    loop.time += 10 * T.RECONNECT_THROTTLE_S
    assert mon.auto_reconnect() is None and r.calls.count(tuple(_auto(key))) == 2


def test_never_auto_cleared_by_click_and_by_confirmed_connection(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    zombie = mon.state
    r.add(_auto(key), _code("not_own"), returncode=1)
    run_sync(_grace(mon, loop), loop, timeout=10)  # gleiche MainPID (10/10) → keine Automatik mehr
    assert key in mon._never_auto
    r.add(_argv(key), _out(False, error="aus", link="not_connected"), returncode=1)
    op = mon.reconnect(key)  # Klick leert es
    assert op is not None and key not in mon._never_auto
    run_sync(op, loop, timeout=10)
    loop.time += T.RECONNECT_THROTTLE_S
    run_sync(mon.auto_reconnect(), loop, timeout=10)  # type: ignore[arg-type]  # wieder not_own → gesperrt
    assert key in mon._never_auto
    mon.state = _zombie(zombie, "connected")  # ≥ 60 s connected leert es auch
    mon.auto_reconnect()
    loop.time += T.RECONNECT_CONFIRM_S
    mon.auto_reconnect()
    assert key not in mon._never_auto


def test_unknown_output_counts_as_normal_failure(tmp_path: Path) -> None:
    """Sink kann bei gleicher MainPID während des Aufrufs verschwinden (mDNS) → kein Dauer-Aus, nur Fehlversuch."""
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), _code("unknown_output"), returncode=1)
    op = _grace(mon, loop)
    for n in (1, 2, 3):
        run_sync(op, loop, timeout=10)
        assert key not in mon._never_auto and mon._auto_fails[key] == n
        loop.time += T.RECONNECT_THROTTLE_S
        op = mon.auto_reconnect()
    assert op is None and key in mon._given_up  # nach 3 Fehlversuchen wie üblich aufgegeben


def test_manual_click_resets_give_up(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), _out(False, error="aus", link="not_connected"), returncode=1)
    r.add(_argv(key), _out(False, error="aus", link="not_connected"), returncode=1)
    mon.auto_reconnect()
    loop.time += T.ZOMBIE_GRACE_S
    for _n in range(3):
        op = mon.auto_reconnect()
        assert op is not None
        run_sync(op, loop, timeout=10)
        loop.time += T.RECONNECT_THROTTLE_S
    assert key in mon._given_up and mon.auto_reconnect() is None
    op = mon.reconnect(key)  # von Hand
    assert op is not None and key not in mon._given_up
    run_sync(op, loop, timeout=10)
    loop.time += T.RECONNECT_THROTTLE_S
    op = mon.auto_reconnect()  # Automatik wieder an
    assert op is not None
    run_sync(op, loop, timeout=10)
    assert mon._auto_fails[key] == 1


def test_interruption_restarts_grace(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    zombie = mon.state
    mon.auto_reconnect()
    loop.time += 10
    mon.state = _zombie(zombie, "unknown")  # kein Zombie mehr (Takt dazwischen)
    assert mon.auto_reconnect() is None and key not in mon._zombie_since
    mon.state = zombie
    loop.time += 10
    assert mon.auto_reconnect() is None  # Gnadenfrist beginnt neu
    loop.time += T.ZOMBIE_GRACE_S - 1
    assert mon.auto_reconnect() is None
    loop.time += 1
    r.add(_auto(key), _out(True))
    op = mon.auto_reconnect()
    assert op is not None and run_sync(op, loop, timeout=10).ok


@pytest.mark.parametrize("change", ["pid", "node"])
def test_main_pid_or_node_change_restarts_grace(tmp_path: Path, change: str) -> None:
    """S5: neuer Suchdienst (MainPID) bzw. neuer Ausgang (Node-ID) → Zombie-Zeit beginnt neu."""
    mon, r, loop, key = _mon(tmp_path)
    zombie = replace(mon.state, discover_pid=10)
    mon.state = zombie
    mon.auto_reconnect()
    loop.time += 10
    if change == "pid":
        mon.state = replace(zombie, discover_pid=11)
    else:
        mon.state = replace(
            zombie, sinks=tuple(replace(s, node_id=999) if s.name == ONKYO else s for s in zombie.sinks)
        )
    assert mon.auto_reconnect() is None and mon._zombie_since[key] == loop.time
    loop.time += T.ZOMBIE_GRACE_S - 1
    assert mon.auto_reconnect() is None
    loop.time += 1
    r.add(_auto(key), _out(True))
    assert mon.auto_reconnect() is not None


def test_unreadable_pipewire_does_not_reset(tmp_path: Path) -> None:
    mon, _r, loop, key = _mon(tmp_path)
    zombie = mon.state
    mon.auto_reconnect()
    mon.state = replace(zombie, pipewire_error="weg", sinks=())
    loop.time += T.ZOMBIE_GRACE_S
    assert mon.auto_reconnect() is None  # PipeWire weg: nichts tun …
    assert key in mon._zombie_since  # … und die Zeit nicht verwerfen


def test_no_auto_reconnect_while_apply_or_repair_runs(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    mon.auto_reconnect()
    loop.time += T.ZOMBIE_GRACE_S
    out = {"ok": True, "error": None, "apply": {"ok": True, "busy": False, "busy_outputs": []}}
    r.add([CTL, "apply", "--yes", "--json"], json.dumps(out))
    aop = mon.apply_now(force=False)
    assert mon.actions_running and not mon.state.reconnect_free
    assert mon.auto_reconnect() is None and mon.reconnect(key) is None
    assert not T.build_menu(mon.state).reconnect_sensitive
    run_sync(aop, loop, timeout=10)
    r.add(repair.repair_argv(CTL, execute=True), "{}")
    rop = mon.repair_run()
    assert mon.auto_reconnect() is None
    run_sync(rop, loop, timeout=10)
    assert not mon.actions_running
    r.add(_auto(key), _out(True))
    op = mon.auto_reconnect()
    assert op is not None
    run_sync(op, loop, timeout=10)
    assert [c for c in r.calls if c[1:2] == ("reconnect",)] == [tuple(_auto(key))]


# ---------------------------------------------------------------- raop_sink.* (S3)


def test_raop_sink_zombie_only_shown_never_reconnected(tmp_path: Path) -> None:
    """S3: raop_sink.*-Zombie mit zugeordneter Ziel-ID → nur Anzeige („Neu einlesen“ hilft), nie ein reconnect
    (insbesondere nicht auf airplay.<id>)."""
    mon, r, loop, _key = _mon(tmp_path)
    legacy = "raop_sink.onkyo.local.192.168.188.197.7000"
    st = mon.state
    onkyo = st.sink_by_name(ONKYO)
    assert onkyo is not None and onkyo.target_id is not None
    mon.state = replace(st, sinks=tuple(replace(s, name=legacy) if s.name == ONKYO else s for s in st.sinks))
    st = mon.state
    assert T.is_zombie(st.sink_by_name(legacy)) and not T.can_reconnect(st.sink_by_name(legacy))  # type: ignore[arg-type]
    m = T.build_menu(st)
    assert m.reconnect == () and any("„Neu einlesen“ hilft" in p for p in m.problems)
    assert build_popup(st).reconnect == ()
    row = next(x for x in build_window(st).rows if x.id == str(onkyo.target_id))
    assert row.zombie and row.reconnect_key is None
    assert row.verdict is not None and "Neu einlesen" in row.verdict.text
    assert mon.reconnect(legacy) is None  # auch von Hand nicht
    for _n in range(5):
        assert mon.auto_reconnect() is None
        loop.time += T.RECONNECT_THROTTLE_S
    assert not any(c[1:2] == ("reconnect",) for c in r.calls)  # weder raop_sink.* noch airplay.<id>


# ---------------------------------------------------------------- Kompatibilität


def test_missing_link_never_reconnects(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    loop: Any = mon.ctx.loop
    for _n in range(5):
        assert mon.auto_reconnect() is None
        loop.time += T.RECONNECT_THROTTLE_S
    assert not any("reconnect" in c for c in mon.ctx.runner.calls)  # type: ignore[attr-defined]


def test_exit_2_unknown_command_disables_button_and_automatic(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), "", returncode=2, stderr="airplayctl: error: argument cmd: invalid choice: 'reconnect'")
    res = run_sync(_grace(mon, loop), loop, timeout=10)
    assert res.unsupported and not mon.state.reconnect_supported
    assert T.build_menu(mon.state).reconnect == () and build_popup(mon.state).reconnect == ()
    row = next(x for x in build_window(mon.state).rows if x.sink_key == ONKYO)
    assert row.zombie and row.reconnect_key is None  # Anzeige bleibt ehrlich, nur ohne Knopf
    loop.time += 10 * T.RECONNECT_THROTTLE_S
    assert mon.auto_reconnect() is None and mon.reconnect(key) is None
    assert r.calls.count(tuple(_auto(key))) == 1
    assert any("Automatik für diese Sitzung aus" in e for e in mon.events)


def test_exit_2_without_if_zombie_disables_only_automatic(tmp_path: Path) -> None:
    """Älteres airplayctl mit reconnect, aber ohne --if-zombie: Automatik aus (unsicher), Knopf bleibt."""
    mon, r, loop, key = _mon(tmp_path)
    r.add(_auto(key), "", returncode=2, stderr="airplayctl: error: unrecognized arguments: --if-zombie")
    res = run_sync(_grace(mon, loop), loop, timeout=10)
    assert res.unsupported and mon.state.reconnect_supported and T.build_menu(mon.state).reconnect
    loop.time += 10 * T.RECONNECT_THROTTLE_S
    assert mon.auto_reconnect() is None and r.calls.count(tuple(_auto(key))) == 1
    r.add(_argv(key), _out(True))
    op = mon.reconnect(key)
    assert op is not None and run_sync(op, loop, timeout=10).ok


def test_exit_2_other_error_is_plain_failure() -> None:
    res = CommandResult(
        ("x",), 2, "", "airplayctl reconnect: error: the following arguments are required: ZIEL"
    )
    out = T.reconnect_outcome(res, "k", "O")
    assert not out.unsupported and not out.ok


# ---------------------------------------------------------------- statisch: was die GUI ohne Klick aufruft


def _app_calls() -> dict[str, set[str]]:
    """TrayApp-Methode → Monitor-Methoden, die sie aufruft (über ``mon`` bzw. ``self.monitor``)."""
    import ast

    src = (Path(T.__file__).parent.parent / "gui" / "app.py").read_text(encoding="utf-8")
    cls = next(n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name == "TrayApp")
    out: dict[str, set[str]] = {}
    for f in cls.body:
        if not isinstance(f, ast.FunctionDef):
            continue
        names: set[str] = set()
        for c in ast.walk(f):
            if not (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)):
                continue
            v = c.func.value
            on_mon = (isinstance(v, ast.Name) and v.id == "mon") or (
                isinstance(v, ast.Attribute) and v.attr == "monitor"
            )
            if on_mon:
                names.add(c.func.attr)
        out[f.name] = names
    return out


def test_gui_tick_only_calls_automatic_monitor_steps() -> None:
    """Nach jedem Einlesen ruft die GUI nur die automatischen Schritte (Einrichtung, Benennen, Nachholen, Neu
    verbinden) – nie apply, repair oder reconnect von Hand."""
    assert _app_calls()["_maybe_setup"] == {"auto_setup", "auto_name_new", "retry_deferred", "auto_reconnect"}


def test_reconnect_only_from_click_and_auto_only_from_tick() -> None:
    """S6 (über ganz TrayApp): ``mon.reconnect`` nur in ``TrayApp.reconnect`` (Klick), ``auto_reconnect`` nur in
    ``_maybe_setup``."""
    calls = _app_calls()
    assert {n for n, c in calls.items() if "reconnect" in c} == {"reconnect"}
    assert {n for n, c in calls.items() if "auto_reconnect" in c} == {"_maybe_setup"}


# ---------------------------------------------------------------- GTK (nur mit Display)


def test_gtk_reconnect_buttons(tmp_path: Path) -> None:
    _gtk()
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.tray.menu import build_menu as gtk_menu
    from pwairplay.gui.window import MainWindow

    mon, _r, _l, key = _mon(tmp_path)
    st = mon.state
    acts = _Actions()
    menu = gtk_menu(T.build_menu(st), acts, mnemonic=True)  # type: ignore[arg-type]
    item = [i for i in menu.get_children() if (i.get_label() or "").endswith(" neu verbinden")]
    assert len(item) == 1 and item[0].get_sensitive()
    item[0].activate()
    assert acts.calls == [("reconnect", (key,))]
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(st))
    assert panel.reconnect_box.get_visible() and panel.np_label.get_text() == "GERÄT NICHT VERBUNDEN"
    btn, spinner = panel.reconnect_buttons[key]
    btn.clicked()
    assert acts.calls[-1] == ("reconnect", (key,))
    panel.update(build_popup(replace(st, reconnecting=key, reconnect_free=False)))
    btn, spinner = panel.reconnect_buttons[key]
    assert not btn.get_sensitive() and spinner.get_visible()
    panel.update(build_popup(_zombie(st, "connected")))
    assert not panel.reconnect_box.get_visible()
    win = MainWindow(None, acts, no_tray=False)  # type: ignore[arg-type]
    win.update(build_window(st))
    row = next(w for w in win.rows.values() if w.row.sink_key == ONKYO)
    assert row.reconnect_line.get_visible() and row.reconnect_btn.get_sensitive()
    row.reconnect_btn.clicked()
    assert acts.calls[-1] == ("reconnect", (key,))
    win.select_diag(row.row.id)
    assert win.diag_reconnect.get_visible()
    win.diag_reconnect_btn.clicked()
    assert acts.calls[-1] == ("reconnect", (key,))
    win.update(build_window(replace(st, reconnecting=key, reconnect_free=False)))
    assert not row.reconnect_btn.get_sensitive() and row.reconnect_spinner.get_visible()
    win.update(build_window(_zombie(st, "unknown")))
    # RECONNECT_ALWAYS: auch ohne Zombie bleibt der Knopf
    assert row.reconnect_line.get_visible() and win.diag_reconnect.get_visible()
    win.destroy()


# ---------------------------------------------------------------- Live-Befunde 13.12.: Standby, Gerät aus


def test_grace_covers_standby_wakeup_of_20s(tmp_path: Path) -> None:
    """Onkyo aus dem Standby: frischer Sink ~20 s running + not_connected, bis die Sitzung steht – das darf die
    Automatik nicht unterbrechen (Gnadenfrist 30 s)."""
    assert T.ZOMBIE_GRACE_S == 30.0
    mon, r, loop, key = _mon(tmp_path)
    zombie = mon.state
    for _t in range(0, 21, 5):  # 5-s-Takte über 20 s
        assert mon.auto_reconnect() is None
        loop.time += 5
    mon.state = _zombie(zombie, "connected")  # Sitzung steht
    assert mon.auto_reconnect() is None
    assert not any(c[1:2] == ("reconnect",) for c in r.calls)
    mon.state = zombie  # später echter Zombie: erst nach vollen 30 s
    assert mon.auto_reconnect() is None
    loop.time += T.ZOMBIE_GRACE_S - 1
    assert mon.auto_reconnect() is None
    loop.time += 1
    r.add(_auto(key), _out(True))
    assert mon.auto_reconnect() is not None


def _unreachable(st: TrayState, reason: str | None = "peer_unreachable") -> TrayState:
    return replace(
        st,
        sinks=tuple(
            replace(s, link="not_connected", link_reason=reason) if s.name == ONKYO else s for s in st.sinks
        ),
    )


def test_sinks_from_reads_link_reason(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    rep = mon.state.report
    assert rep is not None
    targets = tuple(
        replace(
            t,
            outputs=tuple(
                replace(o, link="not_connected", link_reason="peer_unreachable") for o in t.outputs
            ),
        )
        for t in rep.targets
    )
    sinks = T.sinks_from(mon._snap.graph, replace(rep, targets=targets))  # type: ignore[union-attr]
    onkyo = next(s for s in sinks if s.name == ONKYO)
    assert onkyo.link_reason == "peer_unreachable" and T.peer_unreachable(onkyo)
    old = SimpleNamespace(node_id=onkyo.node_id, link="not_connected")  # Backend ohne link_reason
    t0 = next(t for t in rep.targets if any(o.node_id == onkyo.node_id for o in t.outputs))
    sinks = T.sinks_from(
        mon._snap.graph,  # type: ignore[union-attr]
        replace(rep, targets=(replace(t0, outputs=(old,)),)),  # type: ignore[arg-type]
    )
    onkyo = next(s for s in sinks if s.name == ONKYO)
    assert onkyo.link_reason is None and T.is_zombie(onkyo) and not T.peer_unreachable(onkyo)


def test_peer_unreachable_display_without_stream_arrow(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    st = _unreachable(mon.state)
    name = st.sink_by_name(ONKYO).display  # type: ignore[union-attr]
    m = T.build_menu(st)
    assert f"{name}: Gerät nicht erreichbar (ausgeschaltet?)" in m.problems
    assert not any(p.endswith("Gerät nicht verbunden") for p in m.problems)
    assert "→" not in m.header and "Gerät nicht erreichbar (ausgeschaltet?)" in m.header
    assert "streamt" not in m.tooltip and m.tooltip.endswith("Gerät nicht erreichbar (ausgeschaltet?)")
    assert next(e for e in m.outputs if e.key == ONKYO).label.endswith(
        "– Gerät nicht erreichbar (ausgeschaltet?)"
    )
    assert m.reconnect  # Knopf wie bei jedem Zombie
    pm = build_popup(st)
    assert pm.np_label == "Gerät nicht erreichbar (ausgeschaltet?)" and pm.np_kind == "warn"
    assert "→" not in pm.np_target and pm.np_target
    assert next(i for i in pm.items if i.key == ONKYO).chip == "nicht erreichbar"
    row = next(x for x in build_window(st).rows if x.sink_key == ONKYO)
    assert row.label_text == "Gerät nicht erreichbar (ausgeschaltet?)" and row.zombie and not row.playing
    assert row.state_line.startswith("Gerät nicht erreichbar (ausgeschaltet?)")
    step = next(s for s in row.steps if s.label == "Gerät")
    assert step.kind == "bad" and "nicht erreichbar" in step.detail


def test_no_streamt_event_to_unconnected_device(tmp_path: Path) -> None:
    """Kein „streamt … → Gerät“ im Ereignislog, solange das Gerät nicht verbunden bzw. nicht erreichbar ist."""
    for reason in ("peer_unreachable", None):
        mon = refreshed(tray_ctx(tmp_path))
        mon._logged_streams.clear()
        mon._good = None
        before = len(mon.events)
        st = mon.state
        mon._diff_events(replace(st, streams=()), _unreachable(st, reason))
        assert not any("streamt" in e for e in list(mon.events)[before:]), reason
        mon._diff_events(replace(st, streams=()), _zombie(st, "connected"))  # verbunden: wie bisher
        assert any("streamt" in e for e in list(mon.events)[before:])


def test_peer_unreachable_automatic_like_any_zombie(tmp_path: Path) -> None:
    mon, r, loop, key = _mon(tmp_path)
    mon.state = _unreachable(mon.state)
    r.add(_auto(key), _out(False, error="Gerät antwortet nicht", link="not_connected"), returncode=1)
    assert mon.auto_reconnect() is None
    loop.time += T.ZOMBIE_GRACE_S - 1
    assert mon.auto_reconnect() is None
    loop.time += 1
    for _n in range(3):
        op = mon.auto_reconnect()
        assert op is not None
        run_sync(op, loop, timeout=10)
        loop.time += T.RECONNECT_THROTTLE_S
    assert mon.auto_reconnect() is None and key in mon._given_up
    name = mon.state.sink_by_name(ONKYO).display  # type: ignore[union-attr]
    probs = T.build_menu(mon.state).problems
    assert f"{name}: Gerät antwortet nicht – eingeschaltet? Neu verbinden" in probs


def test_missing_link_reason_behaves_as_before(tmp_path: Path) -> None:
    st = _unreachable(refreshed(tray_ctx(tmp_path)).state, None)
    m = T.build_menu(st)
    assert any(p.endswith(": Gerät nicht verbunden") for p in m.problems) and "→" in m.header
    assert build_popup(st).np_label == "Gerät nicht verbunden" and build_popup(st).np_target.startswith("→ ")
    st2 = _unreachable(st, "no_session")
    assert T.build_menu(st2).problems == m.problems


# ---------------------------------------------------------------- Julian 13.12.: Knopf immer, Diagnose „Live“


def test_reconnect_button_always_for_connected_output(tmp_path: Path) -> None:
    assert T.RECONNECT_ALWAYS is True
    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    m = T.build_menu(st)
    assert m.reconnect == ()  # keine Warnleiste ohne Zombie
    keys = [e.key for e in m.reconnect_all]
    assert keys and keys[0] == ONKYO and all(k.startswith("airplay.") for k in keys)  # aktiver zuerst
    assert m.reconnect_active == ONKYO and m.reconnect_sensitive
    pm = build_popup(st)
    assert pm.np_reconnect is not None and pm.np_reconnect.key == ONKYO
    assert next(i for i in pm.items if i.key == ONKYO).reconnect_key == ONKYO
    assert next(i for i in pm.items if i.key == LOCAL).reconnect_key is None
    row = next(r for r in build_window(st).rows if r.sink_key == ONKYO)
    assert row.reconnect_key == ONKYO and not row.zombie


def test_reconnect_always_skips_raop_sink_and_can_be_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    legacy = "raop_sink.onkyo.local.192.168.188.197.7000"
    raop = replace(st, sinks=tuple(replace(s, name=legacy) if s.name == ONKYO else s for s in st.sinks))
    assert all(e.key != legacy for e in T.build_menu(raop).reconnect_all)
    assert next(i for i in build_popup(raop).items if i.key == legacy).reconnect_key is None
    monkeypatch.setattr(T, "RECONNECT_ALWAYS", False)  # später: nur bei Zombie/unsicher (S3-14)
    m = T.build_menu(st)
    assert m.reconnect_all == () and m.reconnect_active is None and build_popup(st).np_reconnect is None
    assert next(r for r in build_window(st).rows if r.sink_key == ONKYO).reconnect_key is None


def test_click_on_connected_output_reconnects_without_if_zombie(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    mon.state = _zombie(mon.state, "connected")
    r: Any = mon.ctx.runner
    r.add(_argv(ONKYO), _out(True))
    op = mon.reconnect(ONKYO)
    assert op is not None and T.build_menu(mon.state).reconnect_all[0].running
    assert run_sync(op, mon.ctx.loop, timeout=10).ok
    assert [c for c in r.calls if c[1:2] == ("reconnect",)] == [tuple(_argv(ONKYO))]
    assert any("Neu verbinden: " in e for e in mon.events) and any("neu verbunden" in e for e in mon.events)
    loop: Any = mon.ctx.loop
    for _n in range(5):  # verbunden: die Automatik tut nichts
        assert mon.auto_reconnect() is None
        loop.time += T.RECONNECT_THROTTLE_S


def _tcp(remote: tuple[str, int], *, q: int = 0, timer: int = 0, n: int = 0) -> linkstate.TcpConn:
    return linkstate.TcpConn(("192.168.188.3", 50000), remote, 1, 1, tx_queue=q, timer=timer, retrnsmt=n)


def test_conns_by_output_matches_port_or_ip() -> None:
    def tgt(tid: str, port: int, ip: str, pid: int = 10) -> Any:
        return SimpleNamespace(
            id=tid,
            port=port,
            address=SimpleNamespace(used=ip, reported=()),
            outputs=[SimpleNamespace(node_name=f"airplay.{tid}", client_pid=pid)],
        )

    report: Any = SimpleNamespace(
        targets=[
            tgt("onkyo", 7000, "192.168.188.197"),
            tgt("kueche", 5000, "192.168.188.77"),
            tgt("x", 1, "1.1.1.1", 99),
        ]
    )
    conns = [
        _tcp(("192.168.188.197", 7000), q=1234, timer=1, n=6),
        _tcp(("192.168.188.197", 7001)),
        _tcp(("192.168.188.50", 5000)),
    ]
    out = T.conns_by_output(report, {}, conns, 10)
    assert [c.remote for c in out["airplay.onkyo"]] == ["192.168.188.197:7000"]  # Port + IP vor nur-IP
    c = out["airplay.onkyo"][0]
    assert c.tx_queue == 1234 and c.retrnsmt == 6 and c.retransmit_timer and c.dead
    assert out["airplay.kueche"] == ()  # keine Verbindung
    assert "airplay.x" not in out  # fremder Client
    assert T.conn_info(_tcp(("fe80::1", 7000))).remote == "[fe80::1]:7000"


def test_live_lines_for_selected_target(tmp_path: Path) -> None:
    st = _unreachable(refreshed(tray_ctx(tmp_path)).state)
    onkyo = st.sink_by_name(ONKYO)
    assert onkyo is not None
    tid = str(onkyo.target_id)
    conn = T.ConnInfo("192.168.188.197:7000", 1234, 6, True, True)
    live = replace(st, conns={ONKYO: (conn,)}, conns_known=True, changed_at={ONKYO: "13:02:47"})
    lines = dict(T_live := W.live_lines(live, tid))
    assert lines["Zustand"] == onkyo.pw_state == "running"
    assert lines["Verbindung"] == "nicht erreichbar (peer_unreachable)"
    assert lines["TCP"] == (
        "192.168.188.197:7000 · unbestätigt 1234 B · Wiederholungen 6 · Retransmit-Timer ja · antwortet nicht"
    )
    assert "Google Chrome (läuft)" in lines["Programme"] and lines["Letzte Änderung"] == "13:02:47"
    assert T_live == next(r for r in build_window(live).rows if r.id == tid).live
    # mehrere Verbindungen: alle; nicht gelesen bzw. connected
    two = replace(live, conns={ONKYO: (conn, replace(conn, remote="192.168.188.197:7001", dead=False))})
    assert sum(k == "TCP" for k, _v in W.live_lines(two, tid)) == 2
    unread = dict(W.live_lines(replace(_zombie(st, "connected"), conns_known=False), tid))
    assert unread["TCP"] == "nicht gelesen" and unread["Verbindung"] == "verbunden"
    assert dict(W.live_lines(replace(live, conns={ONKYO: ()}), tid))["TCP"] == "keine Verbindung zum Gerät"
    assert (
        dict(W.live_lines(_unreachable(st, "no_session"), tid))["Verbindung"] == "keine Sitzung (no_session)"
    )
    assert W.RTSP_WATCH_HINT.endswith("rtsp-watch.py (braucht sudo)") and "sudo" not in W.RTSP_WATCH_CMD


def test_refresh_reads_tcp_and_change_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mon = TrayMonitor(tray_ctx(tmp_path), airplayctl=CTL)
    current = {"link": "connected"}

    def annotate(report: Any, _l: Any) -> Any:
        link = current["link"]
        ts = tuple(
            replace(t, outputs=tuple(replace(o, link=link) for o in t.outputs)) for t in report.targets
        )
        return replace(report, targets=ts)

    asked: list[int | None] = []

    def tcp(pid: int | None) -> list[linkstate.TcpConn]:
        asked.append(pid)
        return []

    monkeypatch.setattr(T.linkstate, "annotate", annotate)
    monkeypatch.setattr(
        T, "conns_by_output", lambda *_a: {ONKYO: (T.ConnInfo("1.2.3.4:7000", 0, 0, False, False),)}
    )
    mon.link_reader = lambda pid, pending: linkstate.LinkContext(pid, frozenset(), {}, pending=pending)
    mon.tcp_reader = tcp
    st = run_sync(mon.refresh(full=True), mon.ctx.loop, timeout=60)
    assert asked == [10] and st.conns_known and st.conns[ONKYO][0].remote == "1.2.3.4:7000"
    assert ONKYO in st.changed_at
    first_sig = mon._sig[ONKYO]
    current["link"] = "not_connected"
    st = run_sync(mon.refresh(full=True), mon.ctx.loop, timeout=60)
    assert mon._sig[ONKYO] != first_sig and ONKYO in st.changed_at
    assert TrayMonitor(tray_ctx(tmp_path), airplayctl=CTL).tcp_reader is None  # Fakes: kein /proc


def test_gtk_reconnect_always_and_live_box(tmp_path: Path) -> None:
    _gtk()
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.tray.menu import build_menu as gtk_menu
    from pwairplay.gui.window import MainWindow

    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    acts = _Actions()
    menu = gtk_menu(T.build_menu(st), acts, mnemonic=True)  # type: ignore[arg-type]
    parent = [i for i in menu.get_children() if i.get_label() == "Neu verbinden"]
    assert len(parent) == 1 and parent[0].get_submenu() is menu.reconnect_menu
    subs = menu.reconnect_menu.get_children()
    assert len(subs) == len(T.build_menu(st).reconnect_all)
    subs[0].activate()
    assert acts.calls == [("reconnect", (ONKYO,))]  # aktiver zuerst
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(st))
    assert panel.np_reconnect.get_visible() and panel.np_reconnect.get_sensitive()
    panel.np_reconnect.clicked()
    assert acts.calls[-1] == ("reconnect", (ONKYO,))
    assert ONKYO in panel.item_reconnect and LOCAL not in panel.item_reconnect
    panel.item_reconnect[ONKYO].clicked()
    assert acts.calls[-1] == ("reconnect", (ONKYO,))
    panel.update(build_popup(replace(st, reconnecting=ONKYO, reconnect_free=False)))
    assert not panel.np_reconnect.get_sensitive() and panel.np_reconnect_spinner.get_visible()
    assert ONKYO not in panel.item_reconnect  # läuft: Spinner statt Knopf
    win = MainWindow(None, acts, no_tray=False)  # type: ignore[arg-type]
    onkyo = st.sink_by_name(ONKYO)
    assert onkyo is not None
    conn = T.ConnInfo("192.168.188.197:7000", 0, 0, False, False)
    live = replace(st, conns={ONKYO: (conn,)}, conns_known=True, changed_at={ONKYO: "13:02:47"})
    win.update(build_window(live))
    win.select_diag(str(onkyo.target_id))
    assert win.diag_reconnect.get_visible() and win.diag_reconnect_btn.get_sensitive()
    win.diag_reconnect_btn.clicked()
    assert acts.calls[-1] == ("reconnect", (ONKYO,))
    texts = [c.get_text() for c in win.live_grid.get_children()]
    assert "192.168.188.197:7000 · unbestätigt 0 B · Wiederholungen 0 · Retransmit-Timer nein" in texts
    assert "13:02:47" in texts and "verbunden" in texts
    assert win.rtsp_hint.get_text() == W.RTSP_WATCH_HINT
    win.update(build_window(replace(live, changed_at={ONKYO: "13:03:07"})))  # nächster Takt
    assert "13:03:07" in [c.get_text() for c in win.live_grid.get_children()]
    win.destroy()


# ---------------------------------------------------------------- S3-14: Verkehr (Zähldienst, Variante 2)


def _tr(**kw: Any) -> OutputTraffic:
    base: dict[str, Any] = {
        "available": True,
        "ip": "192.168.188.197",
        "tx_kbps": 1410.0,
        "tx_pps": 125.0,
        "rx_pps": 0.4,
        "rx_last_s": 1.0,
    }
    base.update(kw)
    return OutputTraffic(**base)


def _with_traffic(st: TrayState, tr: OutputTraffic | None) -> TrayState:
    return replace(st, sinks=tuple(replace(s, traffic=tr) if s.name == ONKYO else s for s in st.sinks))


def test_traffic_texts() -> None:
    assert T.traffic_text(_tr()) == (
        "Übertragung",
        "1,41 Mbit/s raus · Antworten 0,4/s · letzte Antwort vor 1 s",
    )
    assert T.traffic_text(_tr(shared=True))[1].endswith(
        "(gemeinsam für alle Ziele dieses Music-Assistant-Rechners)"
    )
    assert T.traffic_text(_tr(rx_last_s=None))[1].endswith("noch keine Antwort gesehen")
    assert T.traffic_text(_tr(tx_kbps=None, rx_pps=None)) == ("Übertragung", "Messung läuft …")
    na = OutputTraffic(available=False, reason="no_data")
    assert T.traffic_text(na) == ("Übertragungsrate", "nicht verfügbar (Zähldienst nicht installiert)")
    for reason, part in (("stale", "keine neuen Werte"), ("ipv6", "IPv4"), ("not_own", "kein eigener")):
        assert part in T.traffic_text(OutputTraffic(available=False, reason=reason))[1]
    assert T.short_rate(1410.0) == "1,4 Mbit/s" and T.short_rate(96.0) == "96 kbit/s"


def test_traffic_in_live_box_card_and_heartbeat(tmp_path: Path) -> None:
    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    onkyo = st.sink_by_name(ONKYO)
    assert onkyo is not None
    tid = str(onkyo.target_id)
    assert "Übertragung" not in dict(W.live_lines(st, tid))  # nicht gemessen: keine Zeile
    live = _with_traffic(st, _tr())
    assert dict(W.live_lines(live, tid))["Übertragung"].startswith("1,41 Mbit/s raus")
    pm = build_popup(live)
    assert pm.np_rate == "1,4 Mbit/s" and pm.np_silent is None and pm.np_label == "streamt"
    na = _with_traffic(st, OutputTraffic(available=False, reason="no_data"))
    assert dict(W.live_lines(na, tid))["Übertragungsrate"] == "nicht verfügbar (Zähldienst nicht installiert)"
    assert build_popup(na).np_rate is None
    assert not any("Zähldienst" in p for p in T.build_menu(na).problems)  # keine Fehlermeldung
    silent = _with_traffic(st, _tr(rx_last_s=14.0, receiver_silent=True))
    note = f"{onkyo.display} antwortet seit 14 s nicht – spielt es etwas anderes? Neu verbinden"
    assert T.build_menu(silent).silent_note == note and build_popup(silent).np_silent == note
    assert build_popup(silent).np_reconnect is not None  # Knopf vorhanden
    assert any(h.text == note and h.level == "warn" for h in build_window(silent).hints)
    no_rx = _with_traffic(st, _tr(rx_last_s=None, receiver_silent=True))
    assert T.silent_note(no_rx) == f"{onkyo.display} antwortet nicht – spielt es etwas anderes? Neu verbinden"


def test_heartbeat_triggers_no_automatic_reconnect(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    mon.state = _with_traffic(_zombie(mon.state, "connected"), _tr(rx_last_s=60.0, receiver_silent=True))
    loop: Any = mon.ctx.loop
    for _n in range(5):
        assert mon.auto_reconnect() is None
        loop.time += T.RECONNECT_THROTTLE_S
    assert not any(c[1:2] == ("reconnect",) for c in mon.ctx.runner.calls)  # type: ignore[attr-defined]


def test_refresh_reads_traffic_file(tmp_path: Path) -> None:
    """Tray liest die Datei bei jedem Takt; fehlt sie, steht nur „nicht verfügbar“ da."""
    ctx = tray_ctx(tmp_path)
    r: Any = ctx.runner
    r.add(  # MainPID = Client des Onkyo-Ausgangs in der Fixture → eigener Ausgang
        show_argv(),
        "LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\nMainPID=951234\n",
    )
    mon = TrayMonitor(ctx, airplayctl=CTL)
    assert mon.traffic_reader is None  # Fakes lesen nie /run
    now = ctx.clock().timestamp()
    ip = "192.168.188.197"

    def sample(at: float, tx: int, rx: int) -> traffic.ReadResult:
        return traffic.ReadResult(
            traffic.Sample(
                at,
                {ip: traffic.Counter(tx * 1000, tx)},
                {ip: traffic.Counter(rx * 100, rx)},
                uids=(os.getuid(),),  # ADR-0007 S4: sonst not_counted
            ),
            None,
        )

    results = iter([traffic.ReadResult(None, "no_data"), sample(now - 2, 0, 0), sample(now - 1, 125, 1)])
    mon.traffic_reader = lambda: next(results)
    st = run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    tr = st.sink_by_name(ONKYO).traffic  # type: ignore[union-attr]
    assert tr is not None and not tr.available and tr.reason == "no_data"
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    st = run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    tr = st.sink_by_name(ONKYO).traffic  # type: ignore[union-attr]
    assert tr is not None and tr.available and tr.tx_kbps == 1000.0 and tr.rx_pps == 1.0
    assert T.active_rate(st) == "1,0 Mbit/s"


def test_refresh_traffic_with_mono_uses_boottime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live 13.12.: Der Zähldienst schreibt ``mono`` (CLOCK_BOOTTIME). Das Tray darf das Alter dann nicht gegen die
    Uhrzeit (Epoche) rechnen – sonst ist jeder Stand „stale“ und das Popup zeigt nie eine Rate."""
    ctx = tray_ctx(tmp_path)
    r: Any = ctx.runner
    r.add(
        show_argv(),
        "LoadState=loaded\nActiveState=active\nSubState=running\nUnitFileState=enabled\nMainPID=951234\n",
    )
    mon = TrayMonitor(ctx, airplayctl=CTL)
    ip = "192.168.188.197"
    monkeypatch.setattr(traffic, "boottime", lambda: 20001.5)

    def sample(at: float, mono: float, tx: int, rx: int) -> traffic.ReadResult:
        return traffic.ReadResult(
            traffic.Sample(
                at,
                {ip: traffic.Counter(tx * 1000, tx)},
                {ip: traffic.Counter(rx * 100, rx)},
                uids=(os.getuid(),),
                mono=mono,
            ),
            None,
        )

    wall = ctx.clock().timestamp()
    results = iter([sample(wall - 2, 19999.0, 0, 0), sample(wall - 1, 20000.0, 125, 1)])
    mon.traffic_reader = lambda: next(results)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    st = run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    tr = st.sink_by_name(ONKYO).traffic  # type: ignore[union-attr]
    assert tr is not None and tr.available, tr
    assert tr.tx_kbps == 1000.0 and T.active_rate(st) == "1,0 Mbit/s"


def test_gtk_popup_rate_and_heartbeat(tmp_path: Path) -> None:
    _gtk()
    from pwairplay.gui.popup import PopupPanel

    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    acts = _Actions()
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(_with_traffic(st, _tr())))
    assert panel.np_rate.get_visible() and panel.np_rate.get_text() == "1,4 Mbit/s"
    assert not panel.np_silent.get_visible()
    panel.update(build_popup(_with_traffic(st, _tr(rx_last_s=14.0, receiver_silent=True))))
    assert panel.np_silent.get_visible() and "antwortet seit 14 s nicht" in panel.np_silent.get_text()
    assert panel.np_reconnect.get_visible()
    panel.update(build_popup(_with_traffic(st, OutputTraffic(available=False, reason="no_data"))))
    assert not panel.np_rate.get_visible() and not panel.np_silent.get_visible()
    assert acts.calls == []


def test_counter_reasons_never_show_a_rate(tmp_path: Path) -> None:
    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    onkyo = st.sink_by_name(ONKYO)
    assert onkyo is not None
    tid = str(onkyo.target_id)
    for reason, text_ in (
        ("not_counted", "nicht verfügbar (Zähldienst zählt diesen Benutzer nicht)"),
        ("counter_error", "nicht verfügbar (Zähldienst meldet einen Fehler)"),
    ):
        for available in (False, True):  # auch mit available=True nie „0 kbit/s“
            tr = _tr(available=available, reason=reason, tx_kbps=0.0, rx_pps=0.0, receiver_silent=True)
            live = _with_traffic(st, tr)
            assert dict(W.live_lines(live, tid))["Übertragungsrate"] == text_
            assert build_popup(live).np_rate is None and T.silent_note(live) is None
            assert "kbit/s" not in str(W.live_lines(live, tid))


def test_shared_silence_only_subtle_in_live_box(tmp_path: Path) -> None:
    """K4: mehrere Ziele auf einer IP (Music Assistant): still nur dezent in der LIVE-Box."""
    st = _zombie(refreshed(tray_ctx(tmp_path)).state, "connected")
    onkyo = st.sink_by_name(ONKYO)
    assert onkyo is not None
    live = _with_traffic(st, _tr(shared=True, rx_last_s=30.0, receiver_silent=True))
    assert T.build_menu(live).silent_note is None
    pm = build_popup(live)
    assert pm.np_silent is None and pm.np_rate == "1,4 Mbit/s"
    assert not any("antwortet" in h.text for h in build_window(live).hints)
    line = dict(W.live_lines(live, str(onkyo.target_id)))["Übertragung"]
    assert line.endswith("· Empfänger still (gemeinsame Adresse, nicht eindeutig)")
    alone = _with_traffic(st, _tr(rx_last_s=30.0, receiver_silent=True))
    assert dict(W.live_lines(alone, str(onkyo.target_id)))["Übertragung"].endswith(
        "· Empfänger antwortet nicht"
    )
    assert T.build_menu(alone).silent_note is not None
