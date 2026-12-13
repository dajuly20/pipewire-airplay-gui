"""Live-Bug 13.12. (Netzwechsel WLAN → LAN): raop-discover 1.0.5 baut alle airplay.*-Sinks ab und legt sie nicht neu
an; die Config ist unverändert. apply und ``ensure --refresh`` müssen den eigenen Suchdienst dann trotzdem neu
starten (``restart_reason = "outputs_missing"``). Nur Sims aus test_apply/test_routing – nichts am echten System.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from pwairplay.cli import apply_json
from pwairplay.services import ensure as ens
from pwairplay.services.apply import MISSING_RETRY_S, apply, missing_outputs_now, read_graph
from pwairplay.services.discover import DISCOVER_UNIT
from pwairplay.services.visibility import set_hidden
from test_routing import Stream, restarts, rmake, settle


def test_missing_outputs_unchanged_config_restarts(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    expected = sorted(sim.nodes)
    assert len(expected) >= 2
    sim.nodes = []  # alle Sinks weg, Config unverändert
    res = apply(ctx, yes=True)
    assert res.ok, res.error
    assert not res.active_changed
    assert res.restart_reason == "outputs_missing" and res.missing_before == expected
    assert restarts(sim) == [("restart", DISCOVER_UNIT)]
    assert sorted(sim.nodes) == expected and res.missing_outputs == []
    data = apply_json(res)
    assert data["restart_reason"] == "outputs_missing" and data["missing_before"] == expected

    # Danach alles da: kein Neustart, kein Grund
    sim.calls.clear()
    res2 = apply(ctx, yes=True)
    assert res2.restart_reason is None and res2.missing_before == [] and restarts(sim) == []


def test_restart_reason_config_changed_and_dry_run(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    res = apply(ctx, yes=False)
    assert res.restart_reason == "config_changed"
    settle(ctx, sim)
    sim.nodes = sim.nodes[1:]
    res = apply(ctx, yes=False)  # Probelauf: meldet, startet nicht
    assert res.need_restart and res.restart_reason == "outputs_missing" and len(res.missing_before) == 1
    assert restarts(sim) == []


def test_hidden_targets_do_not_count_as_missing(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    hid = sorted(sim.nodes)[0][len("airplay.") :]
    set_hidden(ctx, [hid], True)
    apply(ctx, yes=True)  # Config geändert → Neustart, Ausgang des ausgeblendeten Ziels weg
    assert "airplay." + hid not in sim.nodes
    sim.calls.clear()
    res = apply(ctx, yes=True)
    assert res.restart_reason is None and res.missing_before == [] and restarts(sim) == []
    # missing_outputs_now filtert ausgeblendete IDs auch dann, wenn der Plan sie (noch) enthielte
    plan = apply(ctx, yes=False).plan
    names = sorted(plan.expected_nodes())
    sim.nodes = []
    g = read_graph(ctx)
    assert missing_outputs_now(g, plan, [n[len("airplay.") :] for n in names]) == []
    assert missing_outputs_now(None, plan) == []


def test_auto_busy_defers_missing_restart(tmp_path: Path) -> None:
    """auto (ensure --refresh): ein Stream (pausiert) auf dem verbliebenen Ausgang → aufgeschoben, später in Ruhe
    nachgeholt."""
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    keep, *gone = sorted(sim.nodes)
    sim.nodes = [keep]
    sim.pstreams = [Stream(4711, "Google Chrome", keep, state="paused")]
    res = apply(ctx, yes=True, auto=True)
    assert res.ok and res.deferred_reason == "airplay_in_use" and res.restart_reason == "outputs_missing"
    assert res.missing_before == gone and restarts(sim) == []
    # in Ruhe: ensure --refresh holt nach (Neustart steht aus)
    sim.pstreams = []
    sim.calls.clear()
    out = ens.ensure(ctx, refresh=True)
    assert out.refreshed and restarts(sim) == [("restart", DISCOVER_UNIT)]


def test_ensure_refresh_detects_missing_and_does_not_loop(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    expected = sorted(sim.nodes)
    sim.nodes = []
    res = ens.ensure(ctx, refresh=True)
    data = ens.to_json(res)
    assert data["restart_reason"] == "outputs_missing" and data["missing_before"] == expected
    assert restarts(sim) == [("restart", DISCOVER_UNIT)] and sorted(sim.nodes) == expected

    # Modul legt einen Ausgang nie an: höchstens ein automatischer Neustart, keine Schleife
    never = expected[0]
    orig = sim.read_nodes
    sim.read_nodes = lambda: [n for n in orig() if n != never]  # type: ignore[method-assign]
    sim.nodes = [n for n in sim.nodes if n != never]
    sim.calls.clear()
    ens.ensure(ctx, refresh=True)
    assert restarts(sim) == [("restart", DISCOVER_UNIT)]
    for _ in range(3):  # gleiche Lage, gleiche MainPID: keine neue Gerätesuche, kein Neustart
        sim.calls.clear()
        again = ens.ensure(ctx, refresh=True)
        assert restarts(sim) == [] and again.applied is None
    # neue MainPID (anderer Neustart), gleiche Lage innerhalb der Sperrfrist: apply prüft, startet aber nicht neu
    sim.pid += 1000
    sim.calls.clear()
    again = ens.ensure(ctx, refresh=True)
    assert restarts(sim) == [] and again.applied is not None
    assert again.applied.restart_reason is None and any(
        "fehlen weiterhin" in w for w in again.applied.warnings
    )
    # Klick (kein auto) startet trotzdem
    sim.calls.clear()
    res = apply(ctx, yes=True)
    assert res.restart_reason == "outputs_missing" and restarts(sim) == [("restart", DISCOVER_UNIT)]


def test_auto_retry_after_period(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    never = sorted(sim.nodes)[0]
    orig = sim.read_nodes
    sim.read_nodes = lambda: [n for n in orig() if n != never]  # type: ignore[method-assign]
    sim.nodes = [n for n in sim.nodes if n != never]
    assert apply(ctx, yes=True, auto=True).restart_reason == "outputs_missing"
    sim.calls.clear()
    assert apply(ctx, yes=True, auto=True).restart_reason is None and restarts(sim) == []
    now = ctx.clock()
    ctx.clock = lambda: now + timedelta(seconds=MISSING_RETRY_S + 1)
    assert apply(ctx, yes=True, auto=True).restart_reason == "outputs_missing"
