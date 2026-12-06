"""S2-16: Ausblenden ohne Neustart, „belegt“ nur bei hörbarem Ton auf betroffenen Ausgängen.

Simuliert wie in test_apply (Sim): eigene Ausgänge, Streams (Claude still/RUNNING, Chrome stumm, echte Musik),
Pegelmessung über ``timeout … parec -d <sink>.monitor``, ``pw-cli destroy`` nur mit OwnNodeDestroyGrant.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from pwairplay.cli import build_parser, cmd_apply
from pwairplay.errors import BusyStreaming
from pwairplay.services import busy, hide_now
from pwairplay.services import visibility as vis
from pwairplay.services.apply import apply
from pwairplay.services.discover import DISCOVER_UNIT
from pwairplay.state.graph import PwGraph, PwNode
from test_apply import make
from test_visibility import run

ONKYO = "onkyo-tx-nr575e-e6c195"
ONKYO_MA = "onkyo-tx-nr575e-e6c195-music-assistant"
SILENT = [("Claude", False, 0.0), ("Google Chrome", True, 0.4)]  # Claude still, Chrome stumm


def started(tmp_path: Path, **kw: object) -> tuple[object, object]:
    ctx, sim = make(tmp_path, active=True, pid=10, **kw)  # type: ignore[arg-type]
    assert apply(ctx, yes=True).ok  # Suchdienst läuft mit aktueller Config, alle Ausgänge da
    sim.calls.clear()  # type: ignore[attr-defined]
    return ctx, sim


def own(sim: object) -> set[str]:
    return set(sim.nodes)  # type: ignore[attr-defined]


# ---------------------------------------------------------------- rein


def test_peak_and_live_streams() -> None:
    assert busy.peak_of(b"") is None
    assert busy.peak_of((16384).to_bytes(2, "little", signed=True) * 4) == pytest.approx(0.5)
    sink = PwNode(1, "running", {"node.name": "airplay.x", "media.class": "Audio/Sink"}, None, (), None)
    nodes = {
        1: sink,
        2: PwNode(2, "running", {"node.name": "claude"}, 1.0, (), False),
        3: PwNode(3, "running", {"node.name": "chrome"}, 1.0, (), True),  # stumm
        4: PwNode(4, "paused", {"node.name": "corked"}, 1.0, (), False),  # pausiert (corked)
        5: PwNode(5, "running", {"node.name": "leise"}, 0.0, (), False),  # 0 %
    }
    g = PwGraph("1.0.5", nodes, {}, {}, ((2, 1), (3, 1), (4, 1), (5, 1)), None, {})
    assert [n.id for n in busy.live_streams(g, sink)] == [2]


# ---------------------------------------------------------------- Ausblenden ohne Neustart


def test_hide_with_silent_streams_removes_now_without_restart(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    sim.streams = {ONKYO_MA: SILENT}  # type: ignore[attr-defined]
    rc, out, err = run(ctx, "hide", ONKYO, "kueche", "--yes", "--json")
    data = json.loads(out)
    assert rc == 0, out + err
    a = data["apply"]
    assert a["deferred"] and not a["busy"] and not a["restarted"] and a["busy_outputs"] == []
    assert set(a["removed_outputs"]) == {f"airplay.{ONKYO}", "airplay.kueche"}
    assert sim.verbs() == []  # type: ignore[attr-defined]  # kein restart-Verb
    assert f"airplay.{ONKYO}" not in own(sim) and f"airplay.{ONKYO_MA}" in own(sim)
    assert hide_now.apply_pending(ctx)  # type: ignore[arg-type]
    sim.assert_audio_untouched()  # type: ignore[attr-defined]
    # Später, in Ruhe: apply holt den Neustart nach und löscht den Marker.
    res = apply(ctx, yes=True)  # type: ignore[arg-type]
    assert res.ok and res.restarted and not hide_now.apply_pending(ctx)  # type: ignore[arg-type]
    assert sim.verbs() == [("restart", DISCOVER_UNIT)]  # type: ignore[attr-defined]


def test_hide_target_with_audible_sound_is_busy_only_for_that_output(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    # Musik auf dem MA-Weg (nicht betroffen) stört das Ausblenden des Direktwegs nicht.
    sim.streams = {ONKYO_MA: [("Spotify", False, 0.3)]}  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "hide", "kueche", "--yes", "--json")
    assert rc == 0 and json.loads(out)["apply"]["deferred"]
    # Musik auf dem auszublendenden Ausgang → belegt, nichts entfernt.
    sim.streams = {ONKYO: [("Spotify", False, 0.3)]}  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "hide", ONKYO, "--yes", "--json")
    data = json.loads(out)
    assert rc == 1 and data["written"] and data["apply"]["busy"] and not data["apply"]["deferred"]
    assert [b["target_id"] for b in data["apply"]["busy_outputs"]] == [ONKYO]
    assert data["apply"]["busy_outputs"][0]["reason"] == "audible"
    assert data["error"]["code"] == "busy_streaming"
    assert f"airplay.{ONKYO}" in own(sim)
    # --force: Ausgang wird trotzdem entfernt (Ton wandert zum Standardausgang), weiter ohne Neustart.
    rc, out, _err = run(ctx, "hide", ONKYO, "--yes", "--force", "--json")
    data = json.loads(out)
    assert rc == 0 and data["apply"]["deferred"] and f"airplay.{ONKYO}" not in own(sim)
    assert sim.verbs() == []  # type: ignore[attr-defined]


def test_unmeasurable_level_counts_as_busy(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    sim.streams = {ONKYO: [("Claude", False, 0.0)]}  # type: ignore[attr-defined]
    orig = sim.handle  # type: ignore[attr-defined]

    def handle(key: tuple[str, ...]) -> object:
        if key[0] == "timeout":
            from pwairplay.system.command import CommandResult

            return CommandResult(key, 1, "", "Verbindung abgelehnt")
        return orig(key)

    sim.handle = handle  # type: ignore[attr-defined]
    vis.set_hidden(ctx, [ONKYO], True)  # type: ignore[arg-type]
    with pytest.raises(BusyStreaming) as ei:
        apply(ctx, yes=True, hide_now={ONKYO})  # type: ignore[arg-type]
    assert [b.reason for b in ei.value.busy_outputs] == ["unmeasured"]  # type: ignore[attr-defined]


def test_hide_not_deferred_when_config_was_stale(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)  # Suchdienst läuft, Config nie geschrieben
    rc, out, _err = run(ctx, "hide", "kueche", "--yes", "--json")
    data = json.loads(out)
    assert rc == 0 and not data["apply"]["deferred"] and data["apply"]["restarted"]
    assert sim.verbs() == [("restart", DISCOVER_UNIT)]


# ---------------------------------------------------------------- Neustart (Einblenden): alle Ausgänge prüfen


def test_show_needs_restart_silent_streams_are_not_busy(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    run(ctx, "hide", "kueche", "--yes")
    apply(ctx, yes=True)  # type: ignore[arg-type]  # Neustart nachgeholt
    sim.calls.clear()  # type: ignore[attr-defined]
    sim.streams = {ONKYO_MA: SILENT}  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "show", "kueche", "--yes", "--json")
    data = json.loads(out)
    assert rc == 0 and data["apply"]["restarted"] and not data["apply"]["deferred"]
    assert sim.verbs() == [("restart", DISCOVER_UNIT)]  # type: ignore[attr-defined]
    # Mit hörbarem Ton auf irgendeinem eigenen Ausgang: belegt (Neustart trennt alle).
    run(ctx, "hide", "kueche", "--yes")
    apply(ctx, yes=True)  # type: ignore[arg-type]
    sim.streams = {ONKYO_MA: [("Google Chrome", False, 0.2)]}  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "show", "kueche", "--yes")
    assert rc == 1 and "trennt alle" in out


def test_apply_json_for_gui_button(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    ctx.paths.discover_conf.write_text("# veraltet\n", encoding="utf-8")  # type: ignore[attr-defined]
    sim.streams = {ONKYO_MA: [("Google Chrome", False, 0.2)]}  # type: ignore[attr-defined]
    parser = build_parser()

    def call(*argv: str) -> tuple[int, dict[str, object]]:
        out = io.StringIO()
        rc = cmd_apply(
            parser.parse_args(list(argv)), out, io.StringIO(), make_ctx=lambda: ctx, geteuid=lambda: 1000
        )  # type: ignore[arg-type,return-value]
        return rc, json.loads(out.getvalue())

    rc, data = call("apply", "--yes", "--json")
    assert rc == 1 and data["command"] == "apply" and data["error"]["code"] == "busy_streaming"  # type: ignore[index]
    a = data["apply"]
    assert a["busy"] and a["busy_outputs"][0]["target_id"] == ONKYO_MA  # type: ignore[index]
    rc, data = call("apply", "--yes", "--force", "--json")
    a = data["apply"]
    assert rc == 0 and data["ok"] and a["restarted"] and not a["busy"] and not a["deferred"]  # type: ignore[index]
    assert a["busy_outputs"][0]["name"]  # type: ignore[index]  # mit --force trotzdem genannt


# ---------------------------------------------------------------- Review S2-16


def test_collateral_loss_is_reported_loudly(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    orig = sim.handle  # type: ignore[attr-defined]
    victims = ["airplay.sony-wohnzimmer", "airplay.speaker-lars-boxen-music-assistant"]

    def handle(key: tuple[str, ...]) -> object:
        res = orig(key)
        if key[:2] == (
            "pw-cli",
            "destroy",
        ):  # simuliert: ID war neu vergeben, ein anderer Node verschwindet mit
            gone = victims.pop(0)
            sim.nodes = [n for n in sim.nodes if n != gone]  # type: ignore[attr-defined]
        return res

    sim.handle = handle  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "hide", "kueche", "--yes")
    assert rc == 0 and "ACHTUNG" in out and "airplay.sony-wohnzimmer" in out
    rc, out, _err = run(ctx, "hide", ONKYO, "--yes", "--json")
    a = json.loads(out)["apply"]
    assert a["removed_outputs"] == [f"airplay.{ONKYO}"]
    assert any("speaker-lars-boxen" in c for c in a["collateral"])


def test_pending_marker_only_for_same_pid(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    run(ctx, "hide", "kueche", "--yes")
    pid = sim.pid  # type: ignore[attr-defined]
    assert hide_now.apply_pending(ctx, pid)  # type: ignore[arg-type]
    assert not hide_now.apply_pending(ctx, pid + 1)  # type: ignore[arg-type]  # anders neu gestartet
    assert not hide_now.apply_pending(ctx, 0)  # type: ignore[arg-type]  # Dienst läuft nicht
    # Fremder Neustart (andere MainPID): apply sieht keinen ausstehenden Neustart mehr.
    sim.pid += 7  # type: ignore[attr-defined]
    sim.calls.clear()  # type: ignore[attr-defined]
    res = apply(ctx, yes=True)  # type: ignore[arg-type]
    assert res.ok and not res.restarted and sim.verbs() == []  # type: ignore[attr-defined]


def test_already_hidden_id_does_not_force_restart(tmp_path: Path) -> None:
    ctx, sim = started(tmp_path)
    run(ctx, "hide", "kueche", "--yes")
    apply(ctx, yes=True)  # type: ignore[arg-type]  # Neustart nachgeholt, kueche in discover.conf ausgeblendet
    sim.calls.clear()  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "hide", "kueche", ONKYO, "--yes", "--json")
    a = json.loads(out)["apply"]
    assert rc == 0 and a["deferred"] and a["removed_outputs"] == [f"airplay.{ONKYO}"]
    assert sim.verbs() == []  # type: ignore[attr-defined]
    rc, out, _err = run(ctx, "hide", "--direct", "--yes", "--json")
    a = json.loads(out)["apply"]
    assert rc == 0 and a["deferred"] and sim.verbs() == []  # type: ignore[attr-defined]
