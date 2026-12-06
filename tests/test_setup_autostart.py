"""R-10 (0.1.1): „eingerichtet“ aus Config + Enable/Active statt LoadState, Einrichtung beim Tray-Start
(``airplayctl ensure --json`` bzw. ``install --yes``, einmal pro Start), Starter-Datei ohne Validator-Warnung."""

from __future__ import annotations

import json
import shutil
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from pwairplay.monitor import tray as T
from pwairplay.monitor.tray import IconState, SetupStatus, TrayMonitor, TrayState
from pwairplay.monitor.window import build_popup, build_window
from pwairplay.services.discover import parse_show, show_argv
from pwairplay.system.command import CommandResult
from pwairplay.system.context import SystemContext
from pwairplay.system.ops import run_sync
from test_tray import tray_ctx, with_conf

CTL = "/opt/bin/airplayctl"
HELP_NEW = (
    "usage: airplayctl [-h] [--version] BEFEHL ...\n\npositional arguments:\n"
    "  BEFEHL\n    status   …\n    ensure   Einrichtung sicherstellen\n    install  …\n"
)
HELP_OLD = (
    "usage: airplayctl [-h] [--version] BEFEHL ...\n\npositional arguments:\n"
    "  {status,check,apply,install,uninstall,hide,show}\n    status   …\n    install  …\n"
)
PKG_UNIT = "/usr/lib/systemd/user/pipewire-airplay-gui-discover.service"


def unit(active: str = "inactive", file_state: str = "", load: str = "loaded", path: str = PKG_UNIT) -> str:
    return f"LoadState={load}\nActiveState={active}\nSubState=dead\nUnitFileState={file_state}\nFragmentPath={path}\n"


def ctx_with(tmp: Path, show: str, *, conf: bool) -> SystemContext:
    ctx = with_conf(tray_ctx(tmp), tmp, conf=conf)
    r: Any = ctx.runner
    r.add(show_argv(), show)
    return ctx


def mon_for(ctx: SystemContext, airplayctl: str | None = CTL) -> TrayMonitor:
    mon = TrayMonitor(ctx, airplayctl=airplayctl)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    return mon


# ---------------------------------------------------------------- eingerichtet?


@pytest.mark.parametrize(
    ("show", "conf", "expected"),
    [
        (unit("active", "disabled"), False, True),  # läuft → eingerichtet
        (unit("activating", ""), False, True),  # ExecStartPre (Einrichtung im Dienst) läuft gerade
        (unit("inactive", "enabled"), True, True),  # Paket-Unit global eingeschaltet + Config
        (unit("inactive", "enabled"), False, False),  # global eingeschaltet, aber noch keine Config
        (unit("inactive", "disabled"), True, False),  # Config da, Unit aus
        (unit("inactive", "", load="not-found", path=""), False, False),
        (unit("failed", "enabled"), True, True),  # eingerichtet, läuft aber nicht → Warnung, kein Setup
    ],
)
def test_service_configured(show: str, conf: bool, expected: bool) -> None:
    assert T.service_configured(parse_show(show), conf) is expected


def test_service_configured_unknown_unit() -> None:
    assert T.service_configured(None, True) is False


def test_package_unit_is_normal_no_warning(tmp_path: Path) -> None:
    """Paket-Unit unter /usr/lib/systemd/user, global eingeschaltet, Config da, gerade aus: kein „nicht
    eingerichtet“, keine Einrichtung; der Hinweis lautet „läuft nicht“."""
    mon = mon_for(ctx_with(tmp_path, unit("inactive", "enabled"), conf=True))
    st = mon.state
    assert st.service_configured and st.service_known and not T.needs_setup(st)
    wm = build_window(st)
    assert "nicht eingerichtet" not in wm.service and "läuft nicht" in wm.service
    assert mon.auto_setup() is None
    running = mon_for(ctx_with(tmp_path, unit("active", "enabled"), conf=True))
    assert build_window(running.state).service == "Suchdienst läuft"


def test_not_configured_window_text(tmp_path: Path) -> None:
    st = mon_for(ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)).state
    assert not st.service_configured and T.needs_setup(st)
    assert build_window(st).service == "Suchdienst nicht eingerichtet"
    assert T.icon_state(st) != IconState.WARNING  # nicht eingerichtet allein ist keine Warnung


def test_no_setup_without_unit_info_or_pipewire() -> None:
    assert not T.needs_setup(TrayState(service_known=False))
    assert not T.needs_setup(TrayState(service_known=True, pipewire_error="weg"))
    assert T.needs_setup(TrayState(service_known=True))


# ---------------------------------------------------------------- Einrichtung beim Start


def test_auto_setup_prefers_ensure_and_runs_once(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "--help"], HELP_NEW)
    r.add([CTL, "ensure", "--json"], json.dumps({"ok": True, "changed": True}))
    mon = mon_for(ctx)
    op = mon.auto_setup()
    assert op is not None
    assert mon.state.setup is not None and mon.state.setup.running  # sofort sichtbar
    assert T.build_menu(mon.state).setup_running
    assert build_window(mon.state).service == "Suchdienst wird eingerichtet …"
    status = run_sync(op, ctx.loop, timeout=10)
    assert status.phase == "done" and "fertig" in status.text
    assert (CTL, "ensure", "--json") in r.calls and (CTL, "install", "--yes") not in r.calls
    assert any("einrichtung" in e and "airplayctl ensure --json" in e for e in mon.events)
    assert any("Einrichtung fertig" in e for e in mon.events)
    m = T.build_menu(mon.state)
    assert m.setup_note and "fertig" in m.setup_note and not m.setup_retry and not m.setup_running
    n = len(r.calls)
    assert mon.auto_setup() is None  # nur einmal pro Start
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)
    assert mon.auto_setup() is None and mon.state.setup == status  # Hinweis überlebt das Einlesen
    assert not any(c[0] == CTL for c in r.calls[n:])
    mon.clear_setup_note()
    assert mon.state.setup is None and T.build_menu(mon.state).setup_note is None


def test_auto_setup_falls_back_to_install(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "--help"], HELP_OLD)
    r.add([CTL, "install", "--yes"], "ok\n")
    mon = mon_for(ctx)
    op = mon.auto_setup()
    assert op is not None
    assert run_sync(op, ctx.loop, timeout=10).phase == "done"
    assert (CTL, "install", "--yes") in r.calls
    assert not any(len(c) > 1 and c[1] == "ensure" for c in r.calls)


def test_ensure_without_json_is_retried_plain(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "--help"], HELP_NEW)
    r.add([CTL, "ensure", "--json"], returncode=2, stderr="airplayctl: error: unrecognized arguments: --json")
    r.add([CTL, "ensure"], "eingerichtet\n")
    mon = mon_for(ctx)
    op = mon.auto_setup()
    assert op is not None and run_sync(op, ctx.loop, timeout=10).phase == "done"
    assert (CTL, "ensure") in r.calls


def test_setup_failure_shows_retry_and_warns(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    r: Any = ctx.runner
    r.add([CTL, "--help"], HELP_NEW)
    err = {"ok": False, "error": {"code": "check_failed", "message": "raop-discover fehlt\u202e"}}
    r.add([CTL, "ensure", "--json"], json.dumps(err), returncode=1)
    mon = mon_for(ctx)
    op = mon.auto_setup()
    assert op is not None
    status = run_sync(op, ctx.loop, timeout=10)
    assert status.failed and status.text == "Einrichtung fehlgeschlagen: raop-discover fehlt"
    st = mon.state
    assert T.icon_state(st) == IconState.WARNING
    m = T.build_menu(st)
    assert m.setup_retry and status.text in m.problems and status.text in m.tooltip
    pm = build_popup(st, m)
    assert pm.setup_retry and pm.setup_note is None and status.text in pm.problems
    assert mon.auto_setup() is None  # kein Schleifen-Retry
    # „Erneut versuchen“ (Klick) läuft trotzdem, diesmal erfolgreich
    r.add([CTL, "ensure", "--json"], json.dumps({"ok": True, "changed": False}))
    again = run_sync(mon.run_setup(), ctx.loop, timeout=10)
    assert again.phase == "done" and again.text == "AirPlay war schon eingerichtet."
    mon.clear_setup_note()
    assert mon.state.setup is None


def test_setup_without_airplayctl(tmp_path: Path) -> None:
    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    mon = mon_for(ctx, airplayctl=None)
    op = mon.auto_setup()
    assert op is not None
    status = run_sync(op, ctx.loop, timeout=5)
    assert status.failed and "airplayctl nicht gefunden" in status.text
    mon.clear_setup_note()  # Fehler bleiben stehen
    assert mon.state.setup == status


def test_setup_command_error_and_concurrent_run(tmp_path: Path) -> None:
    from pwairplay.errors import CommandTimeout

    ctx = ctx_with(tmp_path, unit(load="not-found", path=""), conf=False)
    r: Any = ctx.runner
    r.add_error([CTL, "--help"], CommandTimeout(CTL, command=CTL))  # Hilfe hängt → install
    r.add_error([CTL, "install", "--yes"], CommandTimeout(CTL, command=CTL))
    mon = mon_for(ctx)
    status = run_sync(mon.run_setup(), ctx.loop, timeout=10)
    assert status.failed and "Einrichtung fehlgeschlagen" in status.text


@pytest.mark.parametrize(
    ("res", "phase", "needle"),
    [
        (CommandResult((), 0, '{"ok": true}', ""), "done", "fertig"),
        (CommandResult((), 0, '{"ok": true, "changed": false}', ""), "done", "schon eingerichtet"),
        (CommandResult((), 1, '{"ok": false, "errors": ["Unit fehlt"]}', ""), "failed", "Unit fehlt"),
        (CommandResult((), 3, '{"ok": true}', ""), "failed", "Exit 3"),
        (CommandResult((), 1, "", "a\nb\nFehler: kaputt\n"), "failed", "Fehler: kaputt"),
        (CommandResult((), 0, "Text\n", ""), "done", "fertig"),
    ],
)
def test_setup_status_parsing(res: CommandResult, phase: str, needle: str) -> None:
    st = T.setup_status(res)
    assert st.phase == phase and needle in st.text


def test_has_ensure() -> None:
    assert T.has_ensure(HELP_NEW)
    assert T.has_ensure("usage: airplayctl {status,ensure,install}")
    assert not T.has_ensure(HELP_OLD)
    assert not T.has_ensure("  --ensure-irgendwas")


def test_setup_status_props() -> None:
    assert SetupStatus("running", "x").running and SetupStatus("failed", "x").failed


# ---------------------------------------------------------------- GTK (nur mit Display)


def test_gtk_setup_widgets(tmp_path: Path) -> None:
    from test_tray import _Actions, _gtk

    _gtk()
    from pwairplay.gui.popup import PopupPanel
    from pwairplay.gui.tray.menu import build_menu as gtk_menu

    failed = TrayState(service_known=True, setup=SetupStatus("failed", "Einrichtung fehlgeschlagen: x"))
    m = T.build_menu(failed)
    acts = _Actions()
    menu = gtk_menu(m, acts, mnemonic=True)  # type: ignore[arg-type]
    retry = [i for i in menu.get_children() if i.get_label() == "Einrichtung erneut versuchen"]
    assert len(retry) == 1
    retry[0].activate()
    assert acts.calls == [("retry_setup", ())]
    panel = PopupPanel(acts)  # type: ignore[arg-type]
    panel.update(build_popup(failed, m))
    assert panel.setup_retry.get_visible() and "fehlgeschlagen" in panel.problems.get_text()
    running = TrayState(service_known=True, setup=SetupStatus("running", "AirPlay wird eingerichtet …"))
    panel.update(build_popup(running))
    assert not panel.setup_retry.get_visible() and "eingerichtet" in panel.problems.get_text()


# ---------------------------------------------------------------- Starter-Datei


def test_desktop_template_categories_and_tryexec(tmp_path: Path) -> None:
    from pwairplay.services.install import render_autostart

    raw = (
        resources.files("pwairplay") / "data" / "io.github.dajuly20.PipewireAirplayGui.desktop.in"
    ).read_text(encoding="utf-8")
    assert "Categories=AudioVideo;Audio;\n" in raw and "Settings" not in raw
    text = render_autostart("/home/u/.local/bin/pipewire-airplay-gui")
    assert "TryExec=/home/u/.local/bin/pipewire-airplay-gui\n" in text
    assert "Exec=/home/u/.local/bin/pipewire-airplay-gui\n" in text
    validator = shutil.which("desktop-file-validate")
    if validator is None:
        pytest.skip("desktop-file-validate fehlt")
    path = tmp_path / "io.github.dajuly20.PipewireAirplayGui.desktop"
    path.write_text(text, encoding="utf-8")
    res = subprocess.run([validator, str(path)], capture_output=True, text=True, check=False)
    assert res.returncode == 0 and not res.stdout.strip(), res.stdout + res.stderr


# ---------------------------------------------------------------- neues Gerät über die Auffangregel benennen

UNKNOWN = "raop_sink.unbekannt.local.192.168.188.250.7000"


def ctx_unmapped(tmp: Path) -> SystemContext:
    """Eingerichtet + laufend; der Ausgang „Unbekannt“ kommt von der eigenen Auffangregel (airplay.managed)."""
    ctx = ctx_with(tmp, unit("active", "enabled"), conf=True)
    r: Any = ctx.runner
    objs = json.loads(r.responses[("pw-dump",)].stdout)
    for o in objs:
        props = (o.get("info") or {}).get("props") or {}
        if props.get("node.name") == UNKNOWN:
            props["airplay.managed"] = True
    r.add(["pw-dump"], json.dumps(objs))
    return ctx


def test_new_device_is_named_once(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    r: Any = ctx.runner
    argv = [CTL, "ensure", "--refresh", "--json"]
    r.add(argv, json.dumps({"ok": True, "refreshed": True, "unmapped_outputs": []}))
    mon = mon_for(ctx)
    assert mon.state.unmapped == (UNKNOWN,)
    assert mon.auto_setup() is None  # eingerichtet → keine Einrichtung
    op = mon.auto_name_new()
    assert op is not None
    assert run_sync(op, ctx.loop, timeout=10) == (UNKNOWN,)
    assert any("neues Gerät Unbekannt benannt" in e for e in mon.events)
    run_sync(mon.refresh(full=True), ctx.loop, timeout=60)  # Fixture: weiter unbenannt
    assert mon.auto_name_new() is None  # je Gerät nur einmal, kein Schleifen-Retry
    assert r.calls.count(tuple(argv)) == 1


def test_new_device_busy_only_logged(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    r: Any = ctx.runner
    hint = "Über einen AirPlay-Ausgang läuft gerade Ton: Neu einlesen (apply) später"
    out = {"ok": True, "refreshed": False, "unmapped_outputs": [UNKNOWN], "hints": [hint]}
    r.add([CTL, "ensure", "--refresh", "--json"], json.dumps(out))
    mon = mon_for(ctx)
    op = mon.auto_name_new()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) == ()
    assert any("noch nicht benannt" in e and "läuft gerade Ton" in e for e in mon.events)
    assert mon.auto_name_new() is None


def test_new_device_not_while_unconfigured_or_setup(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    mon = mon_for(ctx, airplayctl=None)
    assert mon.auto_name_new() is None  # ohne airplayctl
    st = TrayState(unmapped=(UNKNOWN,), service_known=True, service_configured=False)
    mon2 = TrayMonitor(ctx, airplayctl=CTL)
    mon2.state = st
    assert mon2.auto_name_new() is None  # nicht eingerichtet: das macht die Einrichtung


def test_new_device_bad_answer_logged(tmp_path: Path) -> None:
    ctx = ctx_unmapped(tmp_path)
    r: Any = ctx.runner
    r.add([CTL, "ensure", "--refresh", "--json"], returncode=2, stderr="invalid choice: 'ensure'")
    mon = mon_for(ctx)
    op = mon.auto_name_new()
    assert op is not None and run_sync(op, ctx.loop, timeout=10) == ()
    assert any("Neues Gerät benennen" in e for e in mon.events)
