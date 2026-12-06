"""R-10 (0.1.1): Paket-Unit startet von selbst – ``airplayctl ensure`` (ExecStartPre und Tray), ``install`` mit
Paket-Unit, ``uninstall`` maskiert nur benutzerbezogen, „eingerichtet“ ohne LoadState, Paketnamen je Distribution,
``--global`` gesperrt, Paket-Unit und Debian-Skripte."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from pwairplay.cli import build_parser, cmd_ensure
from pwairplay.errors import ForbiddenAudioAction as CommandRefused
from pwairplay.services import ensure as ens
from pwairplay.services import uninstall as un
from pwairplay.services.apply import apply
from pwairplay.services.check import install_hints, os_family, run_check
from pwairplay.services.discover import DISCOVER_UNIT, parse_show
from pwairplay.services.install import install, render_autostart
from pwairplay.state.graph import parse_graph
from pwairplay.system.command import validate_argv
from pwairplay.system.paths import Paths
from test_apply import make

ROOT = Path(__file__).resolve().parent.parent
PKG_UNIT_SRC = ROOT / "packaging" / "share" / "pipewire-airplay-gui-discover.service"


def no_ctx() -> Any:
    raise ImportError("gi fehlt (Test)")


def paths(tmp: Path) -> Paths:
    home = tmp / "home"
    return Paths(
        config_dir=home / ".config" / "pipewire-airplay-gui",
        state_dir=home / ".local" / "state" / "pipewire-airplay-gui",
        runtime_dir=tmp / "run" / "pipewire-airplay-gui",
    )


def pkg_root(tmp: Path, *, autostart: bool = True) -> Path:
    root = tmp / "root"
    unit = root / "usr" / "lib" / "systemd" / "user" / DISCOVER_UNIT
    unit.parent.mkdir(parents=True)
    unit.write_text(PKG_UNIT_SRC.read_text(encoding="utf-8"), encoding="utf-8")
    if autostart:
        a = root / "etc" / "xdg" / "autostart" / f"{un.APP_ID}.desktop"
        a.parent.mkdir(parents=True)
        a.write_text("[Desktop Entry]\nExec=pipewire-airplay-gui\n", encoding="utf-8")
    return root


# ---------------------------------------------------------------- ensure --prestart (ExecStartPre)


def test_prestart_offline_writes_start_config_once(tmp_path: Path) -> None:
    p = paths(tmp_path)
    p.config_dir.mkdir(parents=True)
    p.config_file.write_text("rules:\n  hide: ['Sony*']\n", encoding="utf-8")
    res = ens.prestart(p, no_ctx, fs_root=tmp_path / "leer")
    assert res.ok and res.config_created and res.config_mode == "start"
    text = p.discover_conf.read_text(encoding="utf-8")
    assert 'airplay.config.mode = "start"' in text and "# fallback" in text
    assert "[sS][oO][nN][yY]" in text  # Ausblende-Muster gilt schon in der Start-Config
    assert any("Gerätesuche nicht möglich" in w for w in res.warnings)
    # Idempotent: zweiter Lauf ändert nichts.
    again = ens.prestart(p, no_ctx, fs_root=tmp_path / "leer")
    assert again.ok and not again.config_created and not again.changed
    assert p.discover_conf.read_text(encoding="utf-8") == text


def test_prestart_with_legacy_discover_has_no_fallback(tmp_path: Path) -> None:
    p = paths(tmp_path)
    legacy = p.config_dir.parent / "pipewire" / "pipewire.conf.d" / "raop-discover.conf"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("context.modules = [ { name = libpipewire-module-raop-discover } ]\n", encoding="utf-8")
    res = ens.prestart(p, no_ctx, fs_root=tmp_path / "leer")
    assert res.ok and res.config_created
    text = p.discover_conf.read_text(encoding="utf-8")
    assert "# fallback" not in text and "stream.rules = [\n" in text
    assert any("Haupt-PipeWire" in w for w in res.warnings)


def test_prestart_with_broken_config_writes_empty_rules(tmp_path: Path) -> None:
    p = paths(tmp_path)
    p.config_dir.mkdir(parents=True)
    p.config_file.write_text("rules: [kaputt\n", encoding="utf-8")
    res = ens.prestart(p, no_ctx, fs_root=tmp_path / "leer")
    assert res.ok and res.config_created  # nie scheitern → keine Neustart-Schleife
    assert "# fallback" not in p.discover_conf.read_text(encoding="utf-8")
    assert any("fehlerhaft" in w for w in res.warnings)


def test_prestart_full_with_device_search(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path)
    res = ens.prestart(ctx.paths, lambda: ctx, fs_root=tmp_path / "leer")
    assert res.ok and res.config_created and res.config_mode == "voll"
    text = ctx.paths.discover_conf.read_text(encoding="utf-8")
    assert 'node.name = "airplay.' in text
    assert ctx.paths.state_file.exists()
    assert sim.verbs() == []  # kein systemctl in ExecStartPre


def test_prestart_unwritable_is_error(tmp_path: Path) -> None:
    p = paths(tmp_path)
    p.state_dir.parent.mkdir(parents=True)
    p.state_dir.write_text("keine Datei-Ordner", encoding="utf-8")  # Ordner nicht anlegbar
    res = ens.prestart(p, no_ctx, fs_root=tmp_path / "leer")
    assert not res.ok and res.error is not None


# ---------------------------------------------------------------- ensure (Tray/Mensch)


def test_ensure_masked_does_nothing(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, masked=True)
    res = ens.ensure(ctx)
    assert not res.ok and res.error is not None and res.error[0] == "masked"
    assert "install --yes" in res.error[1]
    assert sim.verbs() == [] and not ctx.paths.discover_conf.exists()


def test_ensure_package_unit_first_run_applies_and_starts(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, fragment="/usr/lib/systemd/user/" + DISCOVER_UNIT)
    res = ens.ensure(ctx)
    assert res.ok, res.error
    assert res.unit_source == "package" and res.config_created and res.changed
    assert sim.verbs() == [("start", DISCOVER_UNIT)]
    sim.assert_audio_untouched()
    # Zweiter Aufruf: war schon eingerichtet.
    sim.calls.clear()
    res2 = ens.ensure(ctx)
    assert res2.ok and not res2.changed and sim.verbs() == []
    data = ens.to_json(res2)
    assert data["ok"] is True and data["changed"] is False and data["error"] is None


def test_ensure_enables_disabled_unit_and_starts_with_existing_config(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, enabled="disabled")
    ctx.paths.state_dir.mkdir(parents=True)
    ctx.paths.discover_conf.write_text("# alt\n", encoding="utf-8")
    res = ens.ensure(ctx)
    assert res.ok and res.enabled and res.started
    assert sim.verbs() == [("enable", DISCOVER_UNIT), ("start", DISCOVER_UNIT)]  # nie restart


def test_ensure_without_unit_runs_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, sim = make(tmp_path, loaded=False)
    from pwairplay.services import check as chk
    from pwairplay.services import install as inst

    rep = chk.CheckReport(items=[chk.CheckItem("x", "x", "ok")])
    monkeypatch.setattr(inst, "run_check", lambda c: rep)
    res = ens.ensure(ctx)
    assert res.ok and res.installed, res.error
    assert ("enable", DISCOVER_UNIT) in sim.verbs()


def test_unmapped_outputs_only_own_raw_names() -> None:
    def node(i: int, name: str, managed: Any) -> dict[str, Any]:
        props: dict[str, Any] = {"node.name": name, "media.class": "Audio/Sink"}
        if managed is not None:
            props["airplay.managed"] = managed
        return {"id": i, "type": "PipeWire:Interface:Node", "info": {"props": props, "state": "idle"}}

    g = parse_graph(
        [
            node(1, "airplay.kueche", True),
            node(2, "raop_sink.a0d7b954-aircast.local.192.0.2.178.5000", True),
            node(3, "raop_sink.alt.local.192.0.2.9.7000", None),  # alte Einrichtung, nicht unsere
            node(4, "alsa_output.pci", None),
        ]
    )
    assert ens.unmapped_outputs(g) == ["raop_sink.a0d7b954-aircast.local.192.0.2.178.5000"]


def test_cli_ensure_json_and_help(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    ctx.paths.state_dir.mkdir(parents=True)
    ctx.paths.discover_conf.write_text("# da\n", encoding="utf-8")
    args = build_parser().parse_args(["ensure", "--json"])
    out, err = io.StringIO(), io.StringIO()
    code = cmd_ensure(args, out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000)
    data = json.loads(out.getvalue())
    assert code == 0 and data["ok"] is True and data["changed"] is False and data["error"] is None
    assert data["command"] == "ensure" and data["schema_version"] == 1
    helptext = build_parser().format_help()
    assert "    ensure " in helptext  # daran erkennt der Tray ensure


def test_cli_ensure_prestart_without_gi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    args = build_parser().parse_args(["ensure", "--prestart", "--quiet"])
    out, err = io.StringIO(), io.StringIO()
    code = cmd_ensure(args, out, err, make_ctx=no_ctx, geteuid=lambda: 1000)
    assert code == 0
    assert (home / ".local" / "state" / "pipewire-airplay-gui" / "discover.conf").exists()
    assert "Warnung:" in out.getvalue() and "Discover-Config erzeugt" not in out.getvalue()


# ---------------------------------------------------------------- „eingerichtet“ ohne LoadState


def test_unitinfo_enabled_and_masked() -> None:
    assert parse_show("LoadState=loaded\nUnitFileState=enabled\n").enabled
    assert not parse_show("LoadState=loaded\nUnitFileState=disabled\n").usable
    assert parse_show("LoadState=loaded\nUnitFileState=disabled\nActiveState=active\n").usable
    m = parse_show("LoadState=masked\nUnitFileState=masked\n")
    assert m.masked and not m.usable


def test_apply_does_not_start_disabled_unit(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, enabled="disabled")
    res = apply(ctx, yes=True)
    assert res.ok and not res.started and not res.need_restart
    assert ("start", DISCOVER_UNIT) not in sim.verbs()
    assert any("nicht eingeschaltet" in w for w in res.warnings)
    assert ctx.paths.discover_conf.exists()


def test_check_package_unit_enabled_without_config(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path)
    root = pkg_root(tmp_path)
    rep = run_check(ctx, fs_root=root)
    item = next(i for i in rep.items if i.key == "discover")
    assert item.status == "info" and "ersten Start" in item.detail
    assert rep.discover["package_unit"] and rep.discover["enabled"] is True


def test_check_masked(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, masked=True)
    item = next(i for i in run_check(ctx, fs_root=tmp_path).items if i.key == "discover")
    assert "maskiert" in item.detail


@pytest.mark.parametrize(
    ("release", "family"),
    [
        ('ID=linuxmint\nID_LIKE="ubuntu debian"\n', "debian"),
        ("ID=fedora\n", "fedora"),
        ("ID=endeavouros\nID_LIKE=arch\n", "arch"),
        ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n', "opensuse"),
        ("ID=gentoo\n", None),
    ],
)
def test_os_family(tmp_path: Path, release: str, family: str | None) -> None:
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "os-release").write_text(release, encoding="utf-8")
    assert os_family(tmp_path) == family


def test_install_hints_per_family() -> None:
    assert install_hints("arch") == [
        "Arch/Manjaro: sudo pacman -S --needed python-gobject python-yaml pipewire pipewire-zeroconf libpulse "
        "wireplumber avahi"
    ]
    assert any("pipewire-libs" in h for h in install_hints("fedora"))
    assert any("pipewire-modules-0_3" in h for h in install_hints("opensuse"))
    assert len(install_hints(None)) == 4


# ---------------------------------------------------------------- install mit Paket-Unit


def _ok_check(monkeypatch: pytest.MonkeyPatch) -> None:
    from pwairplay.services import check as chk
    from pwairplay.services import install as inst

    rep = chk.CheckReport(items=[chk.CheckItem("x", "x", "ok")])
    monkeypatch.setattr(inst, "run_check", lambda c: rep)


def test_install_with_package_unit_writes_no_user_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ok_check(monkeypatch)
    ctx, sim = make(tmp_path, fragment="/usr/lib/systemd/user/" + DISCOVER_UNIT)
    res = install(ctx, yes=True, fs_root=pkg_root(tmp_path))
    assert res.ok, (res.errors, res.apply and res.apply.error)
    assert res.package_unit and not res.unit_changed and not Path(res.unit_path).exists()
    assert ("enable", DISCOVER_UNIT) not in sim.verbs()  # global schon eingeschaltet
    assert ("start", DISCOVER_UNIT) in sim.verbs()


def test_install_with_package_unit_migrates_own_unit_and_unmasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ok_check(monkeypatch)
    ctx, sim = make(tmp_path)
    unit = ctx.paths.config_dir.parent / "systemd" / "user" / DISCOVER_UNIT
    unit.parent.mkdir(parents=True)
    unit.write_text(
        "[Service]\nExecStart=/usr/bin/pipewire -c /h/.local/state/pipewire-airplay-gui/discover.conf\n",
        encoding="utf-8",
    )
    res = install(ctx, yes=True, fs_root=pkg_root(tmp_path))
    assert res.ok and res.remove_user_unit and not unit.exists()
    assert sim.verbs().index(("disable", DISCOVER_UNIT)) < sim.verbs().index(("daemon-reload",))
    assert any("gesichert" in h for h in res.hints)
    # Maskiert (uninstall) → install hebt auf.
    sim.calls.clear()
    os.symlink(os.devnull, unit)
    sim.masked = True
    res2 = install(ctx, yes=True, fs_root=pkg_root(tmp_path / "b"))
    assert res2.ok, res2.errors
    assert ("unmask", DISCOVER_UNIT) in sim.verbs()


# ---------------------------------------------------------------- uninstall mit Paket


def test_uninstall_with_package_masks_and_blocks_autostart(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    root = pkg_root(tmp_path)
    plan = un.plan_uninstall(ctx, fs_root=root)
    kinds = [a.kind for a in plan.actions]
    assert "mask_unit" in kinds and "block_autostart" in kinds and plan.package
    text = un.format_text(plan)
    assert "sudo apt remove pipewire-airplay-gui" in text
    un.execute(ctx, plan)
    assert plan.ok, (plan.errors, [a.error for a in plan.actions])
    assert ("stop", DISCOVER_UNIT) in sim.verbs() and ("mask", DISCOVER_UNIT) in sim.verbs()
    block = ctx.paths.config_dir.parent / "autostart" / f"{un.APP_ID}.desktop"
    data = block.read_text(encoding="utf-8")
    assert "Hidden=true" in data and un.UNINSTALL_MARKER in data
    sim.assert_audio_untouched()
    # Zweites uninstall: Sperre bleibt, nicht noch einmal maskieren.
    plan2 = un.plan_uninstall(ctx, fs_root=root)
    assert not [a for a in plan2.actions if a.kind in ("mask_unit", "block_autostart", "remove_file")]
    # install ersetzt die Sperre durch den normalen Autostart.
    assert "Hidden=true" not in render_autostart("/usr/bin/pipewire-airplay-gui")


def test_install_replaces_uninstall_autostart_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ok_check(monkeypatch)
    ctx, _sim = make(tmp_path)
    block = ctx.paths.config_dir.parent / "autostart" / f"{un.APP_ID}.desktop"
    block.parent.mkdir(parents=True)
    block.write_text(un.AUTOSTART_BLOCK, encoding="utf-8")
    res = install(ctx, yes=True, fs_root=pkg_root(tmp_path))
    assert res.ok and res.autostart_changed
    assert "Hidden=true" not in block.read_text(encoding="utf-8")


def test_render_autostart_tryexec_raw_path() -> None:
    text = render_autostart("/opt/mein programm/pipewire-airplay-gui")
    assert "TryExec=/opt/mein programm/pipewire-airplay-gui\n" in text
    assert 'Exec="/opt/mein programm/pipewire-airplay-gui"\n' in text


# ---------------------------------------------------------------- guard_argv


def test_guard_mask_only_own_unit_and_no_global() -> None:
    assert validate_argv(["systemctl", "--user", "mask", DISCOVER_UNIT])
    assert validate_argv(["systemctl", "--user", "unmask", DISCOVER_UNIT])
    for bad in (
        ["systemctl", "--user", "mask", "pipewire.service"],
        ["systemctl", "--user", "mask", "wireplumber"],
        ["systemctl", "--global", "enable", DISCOVER_UNIT],
        ["systemctl", "--user", "--global", "disable", DISCOVER_UNIT],
        ["systemctl", "--system", "start", DISCOVER_UNIT],
    ):
        with pytest.raises(CommandRefused):
            validate_argv(bad)
    assert validate_argv(["systemctl", "--global", "is-enabled", DISCOVER_UNIT])  # lesend erlaubt


# ---------------------------------------------------------------- Paket


def test_package_unit_file() -> None:
    text = PKG_UNIT_SRC.read_text(encoding="utf-8")
    assert "ExecStartPre=/usr/bin/airplayctl ensure --prestart" in text
    assert "ExecStart=/usr/bin/pipewire -c %S/pipewire-airplay-gui/discover.conf" in text
    assert "ConditionPathExists" not in text  # Config entsteht in ExecStartPre
    assert "StartLimitBurst=5" in text and "\nAlso=" not in text
    assert un.owns_unit(DISCOVER_UNIT, text.encode())


def test_debian_maintainer_scripts_only_own_unit() -> None:
    deb = ROOT / "packaging" / "debian"
    rules = (deb / "rules").read_text(encoding="utf-8")
    assert "dh_installsystemduser --name=pipewire-airplay-gui-discover" in rules
    for name in ("pipewire-airplay-gui.postinst", "pipewire-airplay-gui.prerm"):
        text = (deb / name).read_text(encoding="utf-8")
        lines = text.splitlines()
        assert lines.count("#DEBHELPER#") == 1 and sum("#DEBHELPER#" in x for x in lines) == 1
        assert "UNIT=pipewire-airplay-gui-discover.service" in text
        # Einzige erlaubte Erwähnung von pipewire.service: die lesende Abfrage `is-active --quiet`
        # (postinst startet die eigene Unit nur, wenn PipeWire schon läuft – Review 0.1.1).
        code = [
            x
            for x in lines
            if not x.lstrip().startswith("#") and "is-active --quiet pipewire.service" not in x
        ]
        for word in ("restart", "pipewire.service", "wireplumber", "pipewire-pulse"):
            assert not any(word in x for x in code), (name, word)
