"""S2-9: Ziele aus-/einblenden (services.visibility) und ``airplayctl hide/show`` – offline mit Laptop-Fixtures.

Der Suchdienst wird wie in test_apply simuliert; nie PipeWire/WirePlumber (``assert_audio_untouched``).
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from pwairplay.cli import build_parser, cmd_status, cmd_visibility, format_status
from pwairplay.config import load
from pwairplay.model import Label
from pwairplay.services import visibility as vis
from pwairplay.services.apply import prepare
from pwairplay.services.discover import DISCOVER_UNIT, candidates_from_report, plan_rules
from pwairplay.state import report_from_snapshot
from test_apply import make

MA = {
    "kueche-music-assistant",
    "onkyo-tx-nr575e-e6c195-music-assistant",
    "sony-wohnzimmer-music-assistant",
    "speaker-lars-boxen-music-assistant",
}
DIRECT = {"kueche", "onkyo-tx-nr575e-e6c195", "sony-wohnzimmer"}


def run(ctx: object, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(list(argv))
    rc = cmd_visibility(args, out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000)  # type: ignore[arg-type,return-value]
    return rc, out.getvalue(), err.getvalue()


def test_is_music_assistant_on_fixture(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    targets = prepare(ctx).report.targets
    assert {str(t.id) for t in targets if vis.is_music_assistant(t)} == MA
    assert {str(t.id) for t in targets if not vis.is_music_assistant(t)} == DIRECT


def test_set_hidden_marks_target_and_creates_no_output(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    p = prepare(ctx)
    ch = vis.set_hidden(ctx, {"kueche"}, True, targets=p.report.targets)
    assert ch.written and ch.hidden_now == {"kueche"} and ch.unknown == ()
    assert vis.hidden_ids(ctx) == {"kueche"}
    cfg = load(ctx.paths).config
    rep = report_from_snapshot(p.snap, cfg)
    by = {str(t.id): t for t in rep.targets}
    assert by["kueche"].hidden and by["kueche"].label == Label.HIDDEN  # bleibt sichtbar, grau
    assert not by["kueche-music-assistant"].hidden
    plan = plan_rules(candidates_from_report(rep), hide=cfg.rules.hide)
    assert "kueche" not in {str(c.id) for c in plan.targets}
    assert ("kueche", "hidden") in {(str(c.id), why) for c, why in plan.skipped}
    # Einblenden
    ch2 = vis.set_hidden(ctx, ["kueche"], False, targets=p.report.targets)
    assert ch2.shown_now == {"kueche"} and vis.hidden_ids(ctx) == frozenset()


def test_dry_run_writes_nothing_and_unknown_ids(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    targets = prepare(ctx).report.targets
    ch = vis.set_hidden(ctx, ["gibts-nicht"], True, targets=targets, dry_run=True)
    assert ch.dry_run and not ch.written and ch.unknown == ("gibts-nicht",)
    assert not ctx.paths.settings_file.exists()


def test_only_music_assistant_and_show_all(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    targets = prepare(ctx).report.targets
    vis.set_hidden(ctx, ["speaker-lars-boxen-music-assistant", "alt-offline"], True)
    ch = vis.only_music_assistant(ctx, targets)
    # Direktwege aus, MA-Ziele an, nicht gefundene behalten ihren Zustand
    assert ch.after == DIRECT | {"alt-offline"}
    assert ch.shown_now == {"speaker-lars-boxen-music-assistant"}
    rows = {r.id: r for r in vis.visibility(ctx, targets)}
    assert rows["kueche"].via_music_assistant is False and rows["kueche-music-assistant"].via_music_assistant
    ch2 = vis.show_all(ctx, targets=targets)
    assert ch2.after == frozenset() and ch2.shown_now == DIRECT | {"alt-offline"}
    assert vis.hidden_ids(ctx) == frozenset()


def test_config_yaml_hidden_is_locked(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    ctx.paths.config_dir.mkdir(parents=True)
    ctx.paths.config_file.write_text(
        "version: 1\nrules:\n  hide_ids: [kueche]\n  hide: ['*Lars Boxen*']\n", encoding="utf-8"
    )
    p = prepare(ctx)
    ch = vis.set_hidden(
        ctx, ["kueche", "speaker-lars-boxen-music-assistant"], False, targets=p.report.targets
    )
    assert ch.locked == {"kueche": "config", "speaker-lars-boxen-music-assistant": "pattern"}
    assert vis.hidden_ids(ctx) == {"kueche"}  # bleibt aus config.yaml
    ch2 = vis.only_music_assistant(ctx, p.report.targets)
    assert ch2.locked == {"speaker-lars-boxen-music-assistant": "pattern"}
    assert "kueche" in ch2.after  # Direktweg, zusätzlich auch in settings.yaml
    rows = {r.id: r for r in vis.visibility(ctx, p.report.targets)}
    assert rows["kueche"].locked == "config" and rows["sony-wohnzimmer"].locked is None


# ---------------------------------------------------------------- CLI


def test_cli_hide_dry_run_then_yes(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    rc, out, _err = run(ctx, "hide", "kueche")
    assert rc == 0 and "Probelauf" in out and "Küche (kueche)" in out
    assert "würde ausführen: systemctl --user restart" in out
    assert not ctx.paths.settings_file.exists() and sim.verbs() == []

    rc, out, err = run(ctx, "hide", "kueche", "--yes")
    assert rc == 0, out + err
    assert "settings.yaml gespeichert" in out
    assert sim.verbs() == [("restart", DISCOVER_UNIT)]
    conf = ctx.paths.discover_conf.read_text(encoding="utf-8")
    assert '"airplay.kueche"' not in conf and '"airplay.kueche-music-assistant"' in conf
    sim.assert_audio_untouched()

    sim.calls.clear()
    rc, out, _err = run(ctx, "show", "--all", "--yes")
    assert rc == 0 and "einblenden: Küche (kueche)" in out
    assert '"airplay.kueche"' in ctx.paths.discover_conf.read_text(encoding="utf-8")
    assert sim.verbs() == [("restart", DISCOVER_UNIT)]


def test_cli_hide_direct_no_apply_json(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    rc, out, _err = run(ctx, "hide", "--direct", "--yes", "--no-apply", "--json")
    data = json.loads(out)
    assert rc == 0 and data["written"] and set(data["hidden_after"]) == DIRECT and data["apply"] is None
    assert sim.verbs() == []


def test_cli_show_locked_exit_1_and_usage_errors(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    ctx.paths.config_dir.mkdir(parents=True)
    ctx.paths.config_file.write_text("version: 1\nrules:\n  hide_ids: [kueche]\n", encoding="utf-8")
    rc, out, _err = run(ctx, "show", "kueche", "--yes", "--no-apply")
    assert rc == 1 and "in config.yaml festgelegt" in out
    assert run(ctx, "hide")[0] == 2
    assert run(ctx, "hide", "kueche", "--direct")[0] == 2
    assert run(ctx, "show", "--all", "kueche")[0] == 2
    rc, _out, err = run(ctx, "hide", "Küche")
    assert rc == 2 and "ungültige Ziel-ID" in err


def test_cli_invalid_config_exit_78(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    ctx.paths.config_dir.mkdir(parents=True)
    ctx.paths.config_file.write_text("volume:\n  max_percent: 150\n", encoding="utf-8")
    rc, _out, err = run(ctx, "hide", "kueche", "--yes")
    assert rc == 78 and "max_percent" in err
    assert not ctx.paths.settings_file.exists() and sim.verbs() == []


def test_cli_busy_streaming_keeps_saved_setting(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    run(ctx, "hide", "sony-wohnzimmer", "--yes")  # erster Lauf, Ausgänge da
    sim.streaming = True
    sim.calls.clear()
    rc, out, _err = run(ctx, "hide", "kueche", "--yes")
    assert rc == 1 and "airplayctl apply --yes" in out
    assert vis.hidden_ids(ctx) == {"kueche", "sony-wohnzimmer"}
    assert sim.verbs() == []
    rc, _out, _err = run(ctx, "hide", "kueche", "--yes", "--force")
    # S2-16: nur ausgeblendet → Ausgang direkt entfernt, kein Neustart (wird nachgeholt)
    assert rc == 0 and sim.verbs() == [] and "airplay.kueche" not in sim.nodes


def test_status_marks_hidden(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    vis.set_hidden(ctx, ["kueche"], True)
    out = io.StringIO()
    args = build_parser().parse_args(["status", "--json"])
    cmd_status(args, out, io.StringIO(), make_ctx=lambda: ctx)
    by = {t["id"]: t for t in json.loads(out.getvalue())["targets"]}
    assert by["kueche"]["hidden"] is True and by["kueche"]["label"] == "hidden"
    rep = prepare(ctx).report
    text = format_status(rep)
    assert "[ausgeblendet]" in text and "airplayctl show kueche" in text


@pytest.mark.parametrize("cmd", [["hide", "kueche"], ["show", "--all"]])
def test_cli_root_refused(tmp_path: Path, cmd: list[str]) -> None:
    from pwairplay.errors import PwairplayError

    ctx, _sim = make(tmp_path)
    args = build_parser().parse_args(cmd)
    with pytest.raises(PwairplayError):
        cmd_visibility(args, io.StringIO(), io.StringIO(), make_ctx=lambda: ctx, geteuid=lambda: 0)


# ---------------------------------------------------------------- Nach-Review S2-9


def _drop(ctx: object, pred: object) -> list[object]:
    """Meldungen aus der Fake-Avahi nehmen (Gerät offline); Rückgabe: die entfernten."""
    av = ctx.avahi  # type: ignore[attr-defined]
    gone = [a for a in av.announcements if pred(a)]  # type: ignore[operator]
    av.announcements = [a for a in av.announcements if not pred(a)]  # type: ignore[operator]
    return gone


def _props(a: object) -> dict[str, str]:
    return {
        "raop.name": a.service_name,  # type: ignore[attr-defined]
        "raop.hostname": a.hostname,  # type: ignore[attr-defined]
        "raop.ip": "192.168.188.77",
        "raop.ip.version": "4",
    }


@pytest.mark.parametrize("old_state", [False, True])
def test_hidden_offline_target_gets_no_rule(tmp_path: Path, old_state: bool) -> None:
    from pwairplay.services.apply import apply
    from pwairplay.services.discover import match_rules

    ctx, _sim = make(tmp_path, active=True, pid=10)
    assert apply(ctx, yes=True).ok  # state.json kennt jetzt alle Ziele samt Dienstnamen
    if old_state:  # state.json von vor S2-9: ohne service_name → Rückfall auf den Fingerabdruck
        doc = json.loads(ctx.paths.state_file.read_text(encoding="utf-8"))
        for t in doc["targets"]:
            t.pop("service_name", None)
        ctx.paths.state_file.write_text(json.dumps(doc), encoding="utf-8")
    vis.set_hidden(ctx, ["kueche"], True)
    gone = _drop(ctx, lambda a: a.service_name == "E45F01642431@Küche")
    assert gone
    p = prepare(ctx)
    assert "kueche" not in {str(t.id) for t in p.report.targets}
    for plan in (p.full_plan, p.plan):
        assert match_rules(plan, _props(gone[0])) == []
        # Gegenprobe: ein anderer Dienst auf demselben Rechner fällt weiter unter die Auffangregel.
        other = {**_props(gone[0]), "raop.name": "AAAA@Neu"}
        assert match_rules(plan, other)


def test_concurrent_changes_are_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pwairplay.config import add_hide_ids, preview_settings, update_settings

    ctx, _sim = make(tmp_path)
    # Zwei Schreiber lesen denselben (leeren) Stand, dann schreiben beide nacheinander.
    a, b = add_hide_ids(["kueche"]), add_hide_ids(["sony-wohnzimmer"])
    preview_settings(ctx.paths, a)
    preview_settings(ctx.paths, b)
    update_settings(ctx.paths, a)
    update_settings(ctx.paths, b)
    assert vis.hidden_ids(ctx) == {"kueche", "sony-wohnzimmer"}
    # Fenster hat einen veralteten Stand geladen, CLI blendet dazwischen etwas aus.
    stale = vis.load(ctx.paths)
    vis.set_hidden(ctx, ["onkyo-tx-nr575e-e6c195"], True)
    monkeypatch.setattr(vis, "load", lambda _p: stale)
    ch = vis.set_hidden(ctx, ["kueche"], False)
    assert ch.after == {"sony-wohnzimmer", "onkyo-tx-nr575e-e6c195"}
    monkeypatch.undo()
    assert vis.hidden_ids(ctx) == {"sony-wohnzimmer", "onkyo-tx-nr575e-e6c195"}


def test_backup_holds_previous_version(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path)
    vis.set_hidden(ctx, ["kueche"], True)
    first = ctx.paths.settings_file.read_bytes()
    vis.set_hidden(ctx, ["sony-wohnzimmer"], True)
    assert (ctx.paths.config_dir / "settings.yaml.bak").read_bytes() == first
    # show --all ohne vorhandene Datei legt keine leere Datei an
    ctx2, _ = make(tmp_path / "zwei")
    assert not vis.show_all(ctx2).written and not ctx2.paths.settings_file.exists()


def test_direct_refused_without_music_assistant(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    _drop(ctx, lambda a: "Music Assistant" in a.service_name)
    rc, out, _err = run(ctx, "hide", "--direct", "--yes", "--json")
    data = json.loads(out)
    assert rc == 1 and not data["ok"] and data["exit_code"] == 1
    assert data["error"]["code"] == "no_music_assistant" and not data["written"]
    assert not ctx.paths.settings_file.exists() and sim.verbs() == []
    rc, out, err = run(ctx, "hide", "--direct", "--yes")
    assert rc == 1 and "Music Assistant" in err
    rc, _out, _err = run(ctx, "hide", "--direct", "--yes", "--force", "--no-apply")
    assert rc == 0 and vis.hidden_ids(ctx) == DIRECT


def test_visibility_rows_invalid_and_pattern(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    targets = prepare(ctx).report.targets
    ctx.paths.config_dir.mkdir(parents=True, exist_ok=True)
    ctx.paths.config_file.write_text("volume:\n  max_percent: 500\n", encoding="utf-8")
    assert {r.locked for r in vis.visibility(ctx, targets)} == {"invalid"}
    # Ziel per Muster ausgeblendet (z. B. Glob, den _lock_reason nicht selbst nachbilden kann) → pattern
    ctx.paths.config_file.write_text("version: 1\n", encoding="utf-8")
    from dataclasses import replace

    hidden = [replace(t, hidden=True) if t.id == "kueche" else t for t in targets]
    rows = {r.id: r.locked for r in vis.visibility(ctx, hidden)}
    assert rows["kueche"] == "pattern" and rows["sony-wohnzimmer"] is None
    vis.set_hidden(ctx, ["kueche"], True)
    assert {r.id: r.locked for r in vis.visibility(ctx, hidden)}["kueche"] is None


def test_json_schema_busy_and_success(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    rc, out, _err = run(ctx, "hide", "kueche", "--yes", "--json")
    data = json.loads(out)
    assert rc == 0 and data["schema_version"] == 1 and data["ok"] and data["exit_code"] == 0
    assert data["command"] == "hide" and data["written"] and data["hidden_now"] == ["kueche"]
    assert data["apply"]["ok"] and not data["apply"]["busy"] and data["error"] is None
    sim.streaming = True
    rc, out, _err = run(ctx, "hide", "sony-wohnzimmer", "--yes", "--json")
    data = json.loads(out)
    assert rc == 1 and not data["ok"] and data["written"]
    assert data["apply"]["busy"] and not data["apply"]["ok"]
    assert data["error"]["code"] == "busy_streaming"
    ctx.paths.config_file.write_text("volume:\n  max_percent: 500\n", encoding="utf-8")
    rc, out, _err = run(ctx, "show", "--all", "--yes", "--json")
    data = json.loads(out)
    assert rc == 78 and data["error"]["code"] == "config_invalid" and not data["written"]
