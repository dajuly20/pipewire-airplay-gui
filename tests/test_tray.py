"""Tray-Logik (Phase 2) ohne Bildschirm: Menümodell, MPRIS-Zuordnung, Trennen-/Auswahl-Plan, Lautstärke-Deckel,
Variantenwahl, Sperre. GTK-Teile nur mit gi und Display, ohne Hauptschleife."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

import pytest

from pwairplay.control import audio, mpris
from pwairplay.control.mpris import MprisPlayer, match_player, parse_busctl_list, parse_properties
from pwairplay.monitor import tray as T
from pwairplay.monitor.tray import IconState, TrayMonitor, TrayState
from pwairplay.services.discover import show_argv
from pwairplay.state.graph import parse_graph
from pwairplay.system.command import guard_argv
from pwairplay.system.context import SystemContext
from pwairplay.system.fake import fake_paths
from pwairplay.system.ops import run_sync
from pwairplay.system.proc import ancestors, parse_stat_ppid
from support.fixture_ctx import FIXTURES, SYNTHETIC, fixture_ctx

CHROME_BUS = "org.mpris.MediaPlayer2.chromium.instance60246"
ONKYO = "airplay.onkyo-tx-nr575e-e6c195-music-assistant"
LOCAL = "alsa_output.pci-0000_00_1f.3.analog-stereo"
DOCK = "alsa_output.usb-DisplayLink_USB3.0_Dual_Video_Dock_000800160529039-02.analog-stereo"
TITLE = "LEIKA & VERO | B2B | Queens Gambit"
PROPS_OUT = (
    '{"type":"s","data":"Playing"}\n'
    '{"type":"a{sv}","data":{"mpris:length":{"type":"x","data":8633757780},'
    '"xesam:artist":{"type":"as","data":[""]},"xesam:title":{"type":"s","data":"' + TITLE + '"}}}\n'
)


def streaming_dump(
    tmp: Path, *, default: str = ONKYO, remembered: dict[int, dict[str, str]] | None = None
) -> Path:
    """Synthetisches pw-dump + lokale Ausgänge (eingebaut, Dock) + object.serial an den Streams."""
    objs: list[dict[str, Any]] = json.loads(
        (SYNTHETIC / "pw-dump-streaming.json").read_text(encoding="utf-8")
    )
    for o in objs:
        info = o.get("info")
        if o.get("id") in (501, 502) and isinstance(info, dict):
            info["props"]["object.serial"] = o["id"] * 10
        if o.get("type") == "PipeWire:Interface:Metadata":
            for m in o.get("metadata") or ():
                if m.get("key") == "default.audio.sink":
                    m["value"] = {"name": default}
            for sid, keys in (remembered or {}).items():
                for k, v in keys.items():
                    o["metadata"].append({"subject": sid, "key": k, "type": "", "value": v})
    for nid, name, desc, prio in (
        (89, LOCAL, "Eingebautes Tonsystem Analog Stereo", 1009),
        (85, DOCK, "Dock", 1009),
    ):
        objs.append(
            {
                "id": nid,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "suspended",
                    "props": {
                        "node.name": name,
                        "node.description": desc,
                        "media.class": "Audio/Sink",
                        "object.serial": nid + 1,
                        "priority.session": prio,
                    },
                    "params": {"Props": [{"channelVolumes": [0.125, 0.125], "mute": False}]},
                },
            }
        )
    path = tmp / "pw-dump.json"
    path.write_text(json.dumps(objs), encoding="utf-8")
    return path


def tray_ctx(
    tmp: Path,
    *,
    default: str = ONKYO,
    unit: str = "active",
    players: bool = True,
    remembered: dict[int, dict[str, str]] | None = None,
) -> SystemContext:
    ctx = fixture_ctx(pw_dump=streaming_dump(tmp, default=default, remembered=remembered))
    r: Any = ctx.runner
    if players:
        r.add(mpris.LIST_ARGV, (FIXTURES / "busctl-mpris.txt").read_text(encoding="utf-8"))
        r.add(mpris.properties_argv(CHROME_BUS), PROPS_OUT)
    else:
        r.add(mpris.LIST_ARGV, "")
    r.add(
        show_argv(),
        f"LoadState=loaded\nActiveState={unit}\nSubState=running\nUnitFileState=enabled\nMainPID=10\n",
    )
    ctx.proc.parents[740034] = 60246  # type: ignore[attr-defined]  # Chrome: Audio-Hilfsprozess → Browser
    ctx.proc.parents[60246] = 1500  # type: ignore[attr-defined]
    return ctx


def with_conf(ctx: SystemContext, tmp: Path, *, conf: bool = True) -> SystemContext:
    """Kontext mit echten Pfaden unter ``tmp``; ``conf`` = Discover-Config vorhanden (R-10: „eingerichtet“)."""
    paths = fake_paths(tmp / "pwa")
    if conf:
        paths.discover_conf.parent.mkdir(parents=True, exist_ok=True)
        paths.discover_conf.write_text("# discover\n", encoding="utf-8")
    return dataclasses.replace(ctx, paths=paths)


def refreshed(ctx: SystemContext) -> TrayMonitor:
    mon = TrayMonitor(ctx, airplayctl="/opt/bin/airplayctl")
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    return mon


# ---------------------------------------------------------------- Menümodell


def test_menu_model_streaming(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path))
    st = mon.state
    assert st.default_sink is not None and st.default_sink.name == ONKYO
    m = T.build_menu(st)
    assert m.header.startswith("Jetzt läuft: " + TITLE)
    assert "(Google Chrome) → " in m.header
    assert m.play_sensitive and m.play_bus == CHROME_BUS and m.play_label == "Pause"
    assert m.play_icon == "media-playback-pause-symbolic"
    assert m.disconnect_sensitive
    assert m.icon == IconState.STREAMING
    keys = [e.key for e in m.outputs]
    assert ONKYO in keys and keys[-1] == LOCAL  # eingebaute Karte als „Laptop (lokal)“, nicht das Dock
    assert m.outputs[-1].label == "Laptop (lokal)" and not m.outputs[-1].airplay
    assert DOCK not in keys
    active = [e for e in m.outputs if e.active]
    assert [e.key for e in active] == [ONKYO]
    # Altlast raop_sink.unbekannt… (ohne Ziel) erscheint auch
    assert any(k.startswith("raop_sink.unbekannt") for k in keys)
    # Lautstärke des aktiven Ziels, Deckel 100 %
    assert m.volume is not None and 0 <= m.volume <= 1.0 and m.volume_node == 412
    assert ": streamt" in m.tooltip
    assert "Ein AirPlay-Ausgang hängt" in m.problems  # Sony-MA im Fehlerzustand, nicht aktiv


def test_menu_model_nothing_running(tmp_path: Path) -> None:
    ctx = fixture_ctx()  # echte Aufnahme: nichts spielt
    r: Any = ctx.runner
    r.add(mpris.LIST_ARGV, "")
    r.add(show_argv(), "LoadState=not-found\nActiveState=inactive\n")
    mon = refreshed(ctx)
    m = T.build_menu(mon.state)
    assert m.header.startswith("Nichts läuft")
    assert not m.play_sensitive and not m.disconnect_sensitive
    assert m.icon == IconState.IDLE
    assert m.tooltip == "Kein AirPlay-Ausgang aktiv" or ":" in m.tooltip
    assert any(e.label == "Laptop (lokal)" for e in m.outputs)


def test_paused_player_without_stream_shows_play(tmp_path: Path) -> None:
    st = TrayState(
        sinks=(T.SinkInfo(1, ONKYO, "Onkyo", True, True, T.OutputState.READY, target_name="Onkyo"),),
        players=(MprisPlayer(CHROME_BUS, 60246, "chrome", "Paused", "Lied"),),
    )
    m = T.build_menu(st)
    assert m.play_label == "Abspielen" and m.play_icon == "media-playback-start-symbolic" and m.play_sensitive
    assert m.header == "Pausiert: Lied (chrome)"  # Stream schon zu: kein Ziel


def test_service_down_and_pipewire_error_icons(tmp_path: Path) -> None:
    ctx = with_conf(tray_ctx(tmp_path, unit="failed"), tmp_path)
    mon = refreshed(ctx)
    assert T.icon_state(mon.state) == IconState.WARNING
    assert any("Suchdienst" in p for p in T.build_menu(mon.state).problems)
    bad = TrayState(pipewire_error="pw-dump: not found")
    assert T.icon_state(bad) == IconState.ERROR
    assert T.build_menu(bad).header == "PipeWire nicht erreichbar"


def test_clean_text_masks_control_and_bidi() -> None:
    assert T.clean_text("Evil‮Name\nX\x1b[31m") == "Evil Name X [31m"
    long = T.clean_text("x" * 200, 10)
    assert len(long) == 10 and long.endswith("…")


# ---------------------------------------------------------------- MPRIS


def test_parse_busctl_and_properties() -> None:
    rows = parse_busctl_list((FIXTURES / "busctl-mpris.txt").read_text(encoding="utf-8"))
    assert rows == [(CHROME_BUS, 60246, "chrome")]
    assert parse_busctl_list("NAME PID PROCESS\norg.mpris.MediaPlayer2.x;rm 1 a\n") == []
    assert parse_properties(PROPS_OUT) == ("Playing", TITLE, None)
    assert parse_properties("kaputt\n") == (None, None, None)


def test_match_player_process_tree_and_ambiguity() -> None:
    chrome = MprisPlayer(CHROME_BUS, 60246, "chrome")
    ff = MprisPlayer("org.mpris.MediaPlayer2.firefox.instance_1_9", 777, "firefox")
    assert match_player((740034, 60246, 1500), "chrome", [chrome, ff]) == chrome
    assert match_player((12345,), "firefox", [chrome, ff]) == ff  # Name als Rückfall
    chrome2 = MprisPlayer("org.mpris.MediaPlayer2.chromium.instance99", 99, "chrome")
    assert match_player((5,), "chrome", [chrome, chrome2]) is None  # zwei Kandidaten → keiner
    twice = MprisPlayer("org.mpris.MediaPlayer2.chromium.instance60246b", 60246, "chrome")
    assert match_player((60246,), None, [chrome, twice]) is None


def test_proc_ancestors() -> None:
    from pwairplay.system.fake import FakeProc

    proc = FakeProc(parents={740034: 60246, 60246: 1500, 1500: 1})
    assert ancestors(proc, 740034) == (740034, 60246, 1500)
    assert parse_stat_ppid("740034 (chrome (helper)) S 60246 1 2 3") == 60246
    assert parse_stat_ppid("garbage") is None


# ---------------------------------------------------------------- Pläne und Aktionen


def test_disconnect_pauses_player_then_moves_default_unchanged(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path)
    mon = refreshed(ctx)
    plan = T.disconnect_plan(mon.state)
    assert plan is not None and plan.source.name == ONKYO and plan.dest.name == LOCAL
    assert [(m.stream_id, m.stream_serial, m.sink_name) for m in plan.moves] == [(501, 5010, LOCAL)]
    assert plan.pause == (CHROME_BUS,) and plan.mute == ()
    r: Any = ctx.runner
    r.add(mpris.pause_argv(CHROME_BUS), "")
    r.add(["pactl", "move-sink-input", "5010", LOCAL], "")
    r.calls.clear()
    assert run_sync(mon.disconnect(), ctx.loop, timeout=10) == []
    # erst Pause, dann verschieben; kein wpctl set-default, kein Umschalten per PlayPause
    assert r.calls == [tuple(mpris.pause_argv(CHROME_BUS)), ("pactl", "move-sink-input", "5010", LOCAL)]


def test_disconnect_without_player_mutes_and_select_unmutes(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path, players=False)
    mon = refreshed(ctx)
    plan = T.disconnect_plan(mon.state)
    assert plan is not None and plan.pause == () and plan.mute == ((501, 5010),)
    r: Any = ctx.runner
    r.add(["pactl", "move-sink-input", "5010", LOCAL], "")
    r.add(audio.mute_argv(5010, True), "")
    r.add(audio.mute_argv(5010, False), "")
    r.add(["wpctl", "set-default", "412"], "")
    r.calls.clear()
    assert run_sync(mon.disconnect(), ctx.loop, timeout=10) == []
    assert r.calls == [("pactl", "move-sink-input", "5010", LOCAL), tuple(audio.mute_argv(5010, True))]
    r.calls.clear()
    assert run_sync(mon.select_output(ONKYO), ctx.loop, timeout=10) == []
    assert r.calls == [("wpctl", "set-default", "412"), tuple(audio.mute_argv(5010, False))]


def test_disconnect_prefers_last_local_default(tmp_path: Path) -> None:
    st = refreshed(tray_ctx(tmp_path)).state
    st2 = TrayState(sinks=st.sinks, streams=st.streams, report=st.report, local_hint=DOCK)
    plan = T.disconnect_plan(st2)
    assert plan is not None and plan.dest.name == DOCK


def test_select_output_sets_default_without_move(tmp_path: Path) -> None:
    """Ausgang wählen: nur wpctl set-default; Streams ohne eigenes Ziel folgen von selbst (kein move-sink-input,
    das würde WirePlumber dauerhaft merken)."""
    ctx = tray_ctx(tmp_path)
    mon = refreshed(ctx)
    r: Any = ctx.runner
    r.add(["wpctl", "set-default", "89"], "")
    r.calls.clear()
    assert run_sync(mon.select_output(LOCAL), ctx.loop, timeout=10) == []
    assert r.calls == [("wpctl", "set-default", "89")]
    assert not any(c[:2] == ("pactl", "move-sink-input") for c in r.calls)
    with pytest.raises(Exception, match="gibt es nicht"):
        run_sync(mon.select_output("weg"), ctx.loop, timeout=10)


def test_select_output_releases_remembered_targets(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path, remembered={501: {"target.object": "90", "target.node": "-1"}})
    mon = refreshed(ctx)
    st = next(s for s in mon.state.streams if s.node_id == 501)
    assert st.remembered == ("target.object",)
    r: Any = ctx.runner
    r.add(["wpctl", "set-default", "412"], "")
    r.add(audio.release_target_argv(501, "target.object"), "")
    r.calls.clear()
    assert run_sync(mon.select_output(ONKYO), ctx.loop, timeout=10) == []
    assert r.calls == [
        ("wpctl", "set-default", "412"),
        ("pw-metadata", "-n", "default", "--", "501", "target.object", "-1"),
    ]
    guard_argv(audio.release_target_argv(501, "target.node"))
    with pytest.raises(ValueError):
        audio.release_target_argv(501, "default.audio.sink")


def test_owner_pid_prefers_sec_pid_for_native_clients() -> None:
    native = T.StreamInfo(1, "mpv", "running", pid=50, sec_pid=60, native=True)
    pulse = T.StreamInfo(2, "Chrome", "running", pid=740034, sec_pid=733382, native=False)
    fallback = T.StreamInfo(3, "x", "running", pid=70)
    assert native.owner_pid == 60 and pulse.owner_pid == 740034 and fallback.owner_pid == 70
    graph = parse_graph(json.loads((SYNTHETIC / "pw-dump-streaming.json").read_text(encoding="utf-8")))
    chrome = next(s for s in T.streams_from(graph) if s.node_id == 501)
    assert not chrome.native and chrome.sec_pid == 733382 and chrome.owner_pid == 740034
    players = [MprisPlayer("org.mpris.MediaPlayer2.mpv", 60, "mpv")]
    st = TrayState(streams=(native,), players=tuple(players))
    assert T.stream_player(st, native) == players[0]


def test_volume_cap_and_scroll(tmp_path: Path) -> None:
    assert audio.clamp_volume(1.7) == 1.0 and audio.clamp_volume(-1) == 0.0
    assert audio.clamp_volume(float("nan")) == 0.0
    assert audio.step_volume(0.98, 1) == 1.0 and audio.step_volume(0.3, -2) == 0.2
    assert audio.step_volume(None, 1) == 0.05
    assert audio.set_volume_argv(412, 3.0) == ["wpctl", "set-volume", "--limit", "1.00", "412", "1.00"]
    assert audio.set_volume_argv(412, 0.5, cap=5.0)[3] == "1.00"  # Deckel nie über 100 %
    ctx = tray_ctx(tmp_path)
    mon = refreshed(ctx)
    sink = T.volume_target(mon.state)
    assert sink is not None and sink.node_id == 412
    r: Any = ctx.runner
    expected = audio.step_volume(sink.volume, 1)
    r.add(audio.set_volume_argv(412, expected), "")
    op = mon.change_volume(1)
    assert op is not None
    run_sync(op, ctx.loop, timeout=5)
    # Zwischenstand gilt sofort (Mausrad schneller als pw-dump)
    assert T.volume_target(mon.state).volume == expected  # type: ignore[union-attr]
    for k in range(21):
        r.add(audio.set_volume_argv(412, k * 0.05), "")
    for _ in range(40):
        op = mon.change_volume(1)
        assert op is not None
        run_sync(op, ctx.loop, timeout=5)
    assert T.volume_target(mon.state).volume == 1.0  # type: ignore[union-attr]


def test_reapply_and_status_use_airplayctl(tmp_path: Path) -> None:
    ctx = tray_ctx(tmp_path)
    mon = TrayMonitor(ctx, airplayctl="/opt/bin/airplayctl")
    r: Any = ctx.runner
    r.add(
        ["/opt/bin/airplayctl", "apply", "--yes", "--json"], json.dumps({"ok": True, "apply": {"ok": True}})
    )
    r.add(["/opt/bin/airplayctl", "status"], "AirPlay-Ziele: 3")
    assert run_sync(mon.reapply(), ctx.loop, timeout=5).ok
    # älteres airplayctl ohne --json: Rückfall auf --quiet
    r.add(
        ["/opt/bin/airplayctl", "apply", "--yes", "--json"],
        "",
        returncode=2,
        stderr="unrecognized arguments: --json",
    )
    r.add(["/opt/bin/airplayctl", "apply", "--yes", "--quiet"], "ok")
    assert run_sync(mon.reapply(), ctx.loop, timeout=5).ok
    assert r.calls[-1] == ("/opt/bin/airplayctl", "apply", "--yes", "--quiet")
    assert run_sync(mon.status_text(), ctx.loop, timeout=5) == "AirPlay-Ziele: 3"
    none = TrayMonitor(ctx, airplayctl=None)
    assert "nicht gefunden" in run_sync(none.status_text(), ctx.loop, timeout=5)


def test_find_airplayctl(tmp_path: Path) -> None:
    exe = tmp_path / "airplayctl"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    assert T.find_airplayctl({"PATH": "/nonexistent"}, str(tmp_path / "pipewire-airplay-gui")) == str(exe)
    assert T.find_airplayctl({"PATH": str(tmp_path)}) == str(exe)
    assert T.find_airplayctl({"PATH": "/nonexistent"}) is None


@pytest.mark.parametrize(
    "argv",
    [
        audio.set_default_argv(89),
        audio.set_volume_argv(412, 0.5),
        audio.move_stream_argv(5010, LOCAL),
        mpris.play_pause_argv(CHROME_BUS),
        mpris.properties_argv(CHROME_BUS),
        list(mpris.LIST_ARGV),
        ["/home/x/.local/bin/airplayctl", "apply", "--yes", "--quiet"],
    ],
)
def test_guard_allows_tray_commands(argv: list[str]) -> None:
    guard_argv(argv)


def test_bad_names_rejected() -> None:
    with pytest.raises(ValueError):
        mpris.play_pause_argv("org.freedesktop.systemd1")
    with pytest.raises(ValueError):
        audio.move_stream_argv(1, "--evil")


# ---------------------------------------------------------------- Variantenwahl


@pytest.mark.parametrize(
    ("probe", "variant"),
    [
        (dict(desktop="X-Cinnamon", xapp=True, xapp_monitors=True, indicator=True, sni_host=True), "a"),
        (dict(desktop="X-Cinnamon", xapp=True, xapp_monitors=False, indicator=True, sni_host=True), "b"),
        (dict(desktop="KDE", xapp=True, xapp_monitors=True, indicator=True, sni_host=True), "b"),
        (dict(desktop="GNOME", indicator=True, sni_host=False), "window"),
        (dict(desktop="GNOME", indicator=False, sni_host=True), "window"),
        (dict(desktop="ubuntu:GNOME", indicator=True, sni_host=True), "b"),
        (dict(desktop="KDE", forced="window", indicator=True, sni_host=True), "window"),
        (dict(desktop="KDE", forced="a", xapp=False, indicator=True, sni_host=True), "b"),
        (dict(desktop="X-Cinnamon", forced="b", xapp=True, xapp_monitors=True, indicator=True), "b"),
    ],
)
def test_choose_variant(probe: dict[str, Any], variant: str) -> None:
    from pwairplay.gui.tray.select import Probe, choose_variant

    assert choose_variant(Probe(**probe)) == variant


# ---------------------------------------------------------------- GTK (ohne Hauptschleife)


def _gtk() -> Any:
    pytest.importorskip("gi")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("kein Display")
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    if not Gtk.init_check([])[0]:
        pytest.skip("GTK lässt sich nicht starten")
    return Gtk


def test_popup_place_inside_workarea() -> None:
    pytest.importorskip("gi")
    try:
        from pwairplay.gui.popup import place
    except (ImportError, ValueError) as exc:
        pytest.skip(f"GTK fehlt: {exc}")
    area = (0, 0, 1920, 1050)
    assert place(1800, 1050, 300, 400, 3, area) == (1620, 650)  # Panel unten: darüber, nicht über den Rand
    assert place(100, 30, 300, 400, 2, area) == (0, 30)  # Panel oben: darunter
    assert place(40, 500, 300, 400, 0, area) == (40, 300)  # links
    assert place(1900, 500, 300, 400, 1, area) == (1600, 300)  # rechts


class _Actions:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def __getattr__(self, name: str) -> Any:
        return lambda *a: self.calls.append((name, a))


def test_gtk_menu_and_panel_build(tmp_path: Path) -> None:
    Gtk = _gtk()
    from pwairplay.gui.tray.menu import build_menu

    model = T.build_menu(refreshed(tray_ctx(tmp_path)).state)
    acts = _Actions()
    menu = build_menu(model, acts, mnemonic=True)  # type: ignore[arg-type]
    items = menu.get_children()
    labels = [i.get_label() for i in items if not isinstance(i, Gtk.SeparatorMenuItem)]
    assert labels[0].startswith("Jetzt läuft") and "Neu einlesen" in labels and "Beenden" in labels
    radios = [i for i in items if isinstance(i, Gtk.RadioMenuItem)]
    assert len(radios) == len(model.outputs) and sum(r.get_active() for r in radios) == 1
    assert acts.calls == []  # Aufbau löst keine Aktion aus
    radios[-1].set_active(True)
    assert acts.calls == [("select_output", (LOCAL,))]
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.monitor.window import build_popup

    st = refreshed(tray_ctx(tmp_path)).state
    pm = build_popup(st, model)
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(pm)
    assert panel.np_label.get_text() == "STREAMT" and panel.np_target.get_text().startswith("→ ")
    assert panel.subtitle.get_text().endswith("Ziele · AirPlay 1")
    assert panel.scale.get_value() == round((pm.volume or 0) * 100)
    assert len(panel.items_box.get_children()) == len(pm.items)
    assert "pa-np-live" in panel.np.get_style_context().list_classes()
    assert acts.calls == [("select_output", (LOCAL,))]


# ---------------------------------------------------------------- Einlesen: belegt, Fehler (Review K11)


def test_refresh_coalesces_and_handles_pipewire_error(tmp_path: Path) -> None:
    from pwairplay.errors import CommandMissing

    ctx = tray_ctx(tmp_path)
    mon = TrayMonitor(ctx, airplayctl=None)
    op1 = mon.refresh(full=True)
    op2 = mon.refresh()
    assert op1 is op2  # läuft schon → dieselbe Op
    run_sync(op1, ctx.loop, timeout=60)
    r: Any = ctx.runner
    r.add_error(("pw-dump",), CommandMissing("pw-dump: not found", command="pw-dump"))
    st = run_sync(mon.refresh(), ctx.loop, timeout=60)  # Teil-Einlesen: nur pw-dump
    assert st.pipewire_error is not None and st.sinks == ()
    assert T.icon_state(st) == IconState.ERROR and T.build_menu(st).header == "PipeWire nicht erreichbar"


def test_list_players_tolerates_errors(tmp_path: Path) -> None:
    ctx = fixture_ctx()
    r: Any = ctx.runner
    r.add(mpris.LIST_ARGV, (FIXTURES / "busctl-mpris.txt").read_text(encoding="utf-8"))
    r.add(mpris.properties_argv(CHROME_BUS), "", returncode=1, stderr="No such object")
    players = run_sync(mpris.list_players(ctx), ctx.loop, timeout=10)
    assert players == [MprisPlayer(CHROME_BUS, 60246, "chrome")]
    r.add(mpris.LIST_ARGV, "", returncode=1)
    assert run_sync(mpris.list_players(ctx), ctx.loop, timeout=10) == []


def test_volume_only_for_airplay_target(tmp_path: Path) -> None:
    mon = refreshed(tray_ctx(tmp_path, default=LOCAL, players=False))
    from dataclasses import replace

    quiet = tuple(replace(x, state=T.OutputState.READY) for x in mon.state.sinks)
    st = TrayState(sinks=quiet, report=mon.state.report)  # nichts spielt, Standard = Laptop
    assert T.volume_target(st) is None
    m = T.build_menu(st)
    assert m.volume is None and m.volume_node is None
    mon.state = st
    assert mon.change_volume(1) is None  # Mausrad tut auf lokalem Ausgang nichts


def test_tray_icons_red_note_and_distinct() -> None:
    icon_dir = Path(T.__file__).resolve().parent.parent / "data" / "icons"
    texts = {}
    for st in IconState:
        svg = (icon_dir / f"pipewire-airplay-gui-{st.value}.svg").read_text(encoding="utf-8")
        assert svg.startswith("<svg") and "<ellipse" in svg  # Notenkopf
        texts[st] = svg
    assert "#e01b24" in texts[IconState.IDLE]  # Grundform: rote Note
    assert len(set(texts.values())) == len(texts)  # jeder Zustand eigene Form


def test_release_target_argv_ends_options_before_minus_one() -> None:
    """Julian live 13.12.: ``pw-metadata -n default 501 target.object -1`` → „invalid option -- '1'“.
    Vor den Positionsargumenten muss ``--`` stehen, und der Guard muss das erlauben."""
    from pwairplay.system.command import validate_argv

    argv = audio.release_target_argv(501, "target.object")
    assert argv[:4] == ["pw-metadata", "-n", "default", "--"]
    assert argv[-1] == "-1"
    validate_argv(argv)


def test_error_text_for_popup_is_one_short_line() -> None:
    exc = RuntimeError(
        "pw-metadata: invalid option -- '1'\npw-metadata [options] [ id [ key ]]\n  -h, --help ..."
    )
    text = audio._first_line(exc)
    assert "\n" not in text and text.startswith("pw-metadata: invalid option")
    assert len(audio._first_line(RuntimeError("x" * 500))) <= 160
