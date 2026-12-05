"""airplayctl uninstall (S1-9): Probelauf, Besitzprüfung, Sicherung, WirePlumber-Dateien, Restore, Abbruch.

Alles mit temporärem HOME und einem Fake für ``systemctl --user`` – nichts am echten System.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pwairplay.cli import build_parser, cmd_uninstall
from pwairplay.errors import UnexpectedCommand
from pwairplay.services import uninstall as un
from pwairplay.services.wpstate import edit_default_nodes, edit_restore_stream, unescape
from pwairplay.system import files
from pwairplay.system.command import CommandResult, validate_argv
from pwairplay.system.context import SystemContext
from pwairplay.system.fake import FIXED_NOW, FakeAvahi, FakeLoop, FakeProc
from pwairplay.system.ops import Op
from pwairplay.system.paths import Paths

FIX = Path(__file__).resolve().parent / "fixtures" / "uninstall"
OWN_UNIT_TEXT = """[Unit]
Description=PipeWire AirPlay GUI (RAOP)
[Service]
ExecStart=/usr/bin/pipewire -c %S/pipewire-airplay-gui/discover.conf
[Install]
WantedBy=default.target pipewire.service
"""


# ---------------------------------------------------------------- Fake systemctl


@dataclass
class FakeSystemctl:
    """Simuliert ``systemctl --user``: Zustände je Unit, disable entfernt *.wants-Links. Alles andere → Fehler."""

    home: Path
    enabled: dict[str, str] = field(default_factory=dict)
    active: dict[str, str] = field(default_factory=dict)
    fail: dict[tuple[str, ...], int] = field(default_factory=dict)
    raise_on: dict[tuple[str, ...], BaseException] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    on_call: Callable[[tuple[str, ...]], None] | None = None

    def run(
        self, argv: Sequence[str], *, timeout: float, env: Mapping[str, str] | None = None
    ) -> Op[CommandResult]:
        key = validate_argv(argv)
        self.calls.append(key)
        if self.on_call is not None:
            self.on_call(key)
        if key in self.raise_on:
            raise self.raise_on[key]
        if key[:2] != ("systemctl", "--user"):
            return Op.failed(UnexpectedCommand(" ".join(key)))
        verb, *units = key[2:]
        if key in self.fail:
            return Op.resolved(CommandResult(key, self.fail[key], "", "simulierter Fehler"))
        out = ""
        if verb == "is-enabled":
            out = self.enabled.get(units[0], "")
        elif verb == "is-active":
            out = self.active.get(units[0], "inactive")
        elif verb == "stop":
            for u in units:
                self.active[u] = "inactive"
        elif verb in ("start", "restart"):
            for u in units:
                self.active[u] = "active"
        elif verb == "disable":
            for u in units:
                self.enabled[u] = "disabled"
                udir = self.home / ".config" / "systemd" / "user"
                for link in udir.glob(f"*.wants/{u}"):
                    link.unlink()
        elif verb == "enable":
            for u in units:
                self.enabled[u] = "enabled"
        elif verb != "daemon-reload":
            return Op.failed(UnexpectedCommand(" ".join(key)))
        rc = 0 if verb not in ("is-enabled",) or out == "enabled" else 1
        return Op.resolved(CommandResult(key, rc, out + "\n" if out else "", ""))

    def verbs(self) -> list[tuple[str, ...]]:
        return [c[2:] for c in self.calls if c[2] not in ("is-enabled", "is-active")]


def make_ctx(home: Path, runner: FakeSystemctl | None = None) -> tuple[SystemContext, FakeSystemctl]:
    r = runner or FakeSystemctl(home)
    ctx = SystemContext(
        runner=r,
        avahi=FakeAvahi(),
        loop=FakeLoop(),
        paths=Paths.from_env({"HOME": str(home)}),
        proc=FakeProc(),
        clock=lambda: FIXED_NOW,
        hostname="test",
        env={"HOME": str(home)},
    )
    return ctx, r


# ---------------------------------------------------------------- Home-Aufbau


def P(home: Path) -> dict[str, Path]:
    c = home / ".config"
    s = home / ".local" / "state"
    return {
        "discover": c / "pipewire" / "pipewire.conf.d" / "raop-discover.conf",
        "ma_conf": c / "pipewire" / "raop-music-assistant.conf",
        "unit": c / "systemd" / "user" / "raop-music-assistant.service",
        "wants": c / "systemd" / "user" / "pipewire.service.wants" / "raop-music-assistant.service",
        "own_unit": c / "systemd" / "user" / "pipewire-airplay-gui-discover.service",
        "own_wants": c
        / "systemd"
        / "user"
        / "default.target.wants"
        / "pipewire-airplay-gui-discover.service",
        "autostart": c / "autostart" / "io.github.dajuly20.PipewireAirplayGui.desktop",
        "own_conf": s / "pipewire-airplay-gui" / "discover.conf",
        "own_cfg": c / "pipewire-airplay-gui" / "config.yaml",
        "dn": s / "wireplumber" / "default-nodes",
        "rs": s / "wireplumber" / "restore-stream",
        "other_unit": c / "systemd" / "user" / "autopull.service",
        "backup": s / "pipewire-airplay-gui" / "backup",
    }


def write(path: Path, data: bytes | str, mode: int = 0o664) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    os.chmod(path, mode)


def install_all(home: Path, *, enabled: bool = True) -> dict[str, Path]:
    p = P(home)
    write(p["discover"], (FIX / "raop-discover.conf").read_bytes())
    write(p["ma_conf"], (FIX / "raop-music-assistant.conf").read_bytes(), 0o600)
    write(p["unit"], (FIX / "raop-music-assistant.service").read_bytes())
    write(p["own_unit"], OWN_UNIT_TEXT, 0o644)
    write(p["autostart"], "[Desktop Entry]\nType=Application\nExec=pipewire-airplay-gui --tray\n")
    write(p["own_conf"], "context.modules = []\n", 0o600)
    write(p["own_cfg"], "schema_version: 1\n")
    write(p["dn"], (FIX / "default-nodes").read_bytes())
    write(p["rs"], (FIX / "restore-stream").read_bytes())
    write(p["other_unit"], "[Service]\nExecStart=/bin/true\n")
    if enabled:
        p["wants"].parent.mkdir(parents=True, exist_ok=True)
        p["wants"].symlink_to(p["unit"])
        p["own_wants"].parent.mkdir(parents=True, exist_ok=True)
        p["own_wants"].symlink_to(p["own_unit"])
    return p


def snapshot(home: Path) -> dict[str, tuple[str, bytes | str, int]]:
    """Alle Einträge unter HOME (ohne Sicherungen): Art, Inhalt bzw. Linkziel, Rechte."""
    out: dict[str, tuple[str, bytes | str, int]] = {}
    for path in sorted(home.rglob("*")):
        rel = str(path.relative_to(home))
        if "pipewire-airplay-gui/backup" in rel:
            continue
        if path.is_symlink():
            out[rel] = ("link", os.readlink(path), 0)
        elif path.is_file():
            out[rel] = ("file", path.read_bytes(), path.stat().st_mode & 0o7777)
    return out


def states(r: FakeSystemctl, active: bool = False) -> None:
    for u in ("raop-music-assistant.service", "pipewire-airplay-gui-discover.service"):
        r.enabled[u] = "enabled"
        r.active[u] = "active" if active else "inactive"


# ---------------------------------------------------------------- Probelauf und Planung


def test_nothing_installed(tmp_path: Path) -> None:
    ctx, r = make_ctx(tmp_path)
    plan = un.plan_uninstall(ctx, restart_pipewire=False)
    assert plan.actions == []
    un.execute(ctx, plan)
    assert plan.ok and plan.backup_dir is None
    assert r.calls == []
    assert not (tmp_path / ".local").exists()
    assert "Nichts zu tun" in un.format_text(plan)


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    before = snapshot(tmp_path)
    plan = un.plan_uninstall(ctx, restart_pipewire=True)
    assert snapshot(tmp_path) == before
    assert not p["backup"].exists()
    assert all(c[2] in ("is-enabled", "is-active") for c in r.calls)  # nur lesend
    kinds = {(a.kind, a.reason) for a in plan.actions}
    assert ("remove_unit", "legacy_unit") in kinds and ("remove_unit", "own_unit") in kinds
    assert ("remove_file", "legacy_discover_conf") in kinds
    assert ("remove_file", "legacy_ma_conf") in kinds
    assert ("remove_file", "own_autostart") in kinds and ("remove_file", "own_discover_conf") in kinds
    assert ("edit_file", "wp_default_nodes") in kinds and ("edit_file", "wp_restore_stream") in kinds
    text = un.format_text(plan)
    assert "Probelauf, es wird nichts geändert" in text
    assert "[würde] entfernen:" in text and "--yes" in text
    assert "Chrome und Claude-App neu starten" in text
    assert "config.yaml" not in text  # Nutzer-Config bleibt unerwähnt und unangetastet


def test_cli_dry_run_exit_0_and_json(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    before = snapshot(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(["uninstall", "--json"])
    assert cmd_uninstall(args, out, err, make_ctx=lambda: ctx) == 0
    data = json.loads(out.getvalue())
    assert data["schema_version"] == 1 and data["dry_run"] is True and data["ok"] is True
    assert data["command"] == "uninstall" and data["backup_dir"] is None
    assert {a["status"] for a in data["actions"]} == {"planned"}
    wp = [a for a in data["actions"] if a["category"] == "wireplumber"]
    assert {a["kind"] for a in wp} == {"pending_restart"}  # ohne --restart-pipewire
    assert any(a["reason"] == "main_discover_running" for a in data["actions"])
    assert set(data["actions"][0]) == {
        "kind", "category", "reason", "path", "unit", "entries", "before", "status", "error",
    }  # fmt: skip
    assert snapshot(tmp_path) == before


def test_foreign_files_same_name_are_kept(tmp_path: Path) -> None:
    p = P(tmp_path)
    write(
        p["discover"],
        "# eigene Sachen\ncontext.properties = { log.level = 2 }\n# libpipewire-module-raop-discover\n",
    )
    write(p["ma_conf"], "context.modules = []\n")
    write(p["unit"], "[Service]\nExecStart=/usr/bin/pipewire -c anderes.conf\n")
    write(p["own_unit"], "[Service]\nExecStart=/usr/bin/true\n")
    write(p["autostart"], "[Desktop Entry]\nExec=etwas-anderes\n")
    ctx, r = make_ctx(tmp_path)
    before = snapshot(tmp_path)
    plan = un.plan_uninstall(ctx, restart_pipewire=False)
    assert {a.kind for a in plan.actions} == {"keep"}
    assert all(a.reason == "foreign_content" for a in plan.actions)
    un.execute(ctx, plan)
    assert snapshot(tmp_path) == before
    assert r.calls == []  # fremde Units werden nicht einmal abgefragt
    assert "[bleibt]" in un.format_text(plan)


def test_owns_checks() -> None:
    assert un.owns_file("legacy_discover_conf", (FIX / "raop-discover.conf").read_bytes())
    assert not un.owns_file("legacy_discover_conf", b"#{ name = libpipewire-module-raop-discover }\n")
    assert un.owns_file("legacy_ma_conf", (FIX / "raop-music-assistant.conf").read_bytes())
    assert un.owns_unit("raop-music-assistant.service", (FIX / "raop-music-assistant.service").read_bytes())
    assert not un.owns_unit(
        "raop-music-assistant.service", b"# ExecStart=pipewire -c raop-music-assistant.conf\n"
    )
    assert un.owns_unit("pipewire-airplay-gui-discover.service", OWN_UNIT_TEXT.encode())
    assert not un.owns_file("unbekannt", b"x")


# ---------------------------------------------------------------- Ausführen


def test_execute_without_restart(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    wp_before = (p["dn"].read_bytes(), p["rs"].read_bytes())
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=False))
    assert plan.ok, plan.errors
    for key in ("discover", "ma_conf", "unit", "wants", "own_unit", "own_wants", "autostart", "own_conf"):
        assert not p[key].exists() and not p[key].is_symlink(), key
    # Unangetastet: Nutzer-Config, fremde Unit, WirePlumber (läuft noch)
    assert p["own_cfg"].exists() and p["other_unit"].exists()
    assert (p["dn"].read_bytes(), p["rs"].read_bytes()) == wp_before
    assert r.verbs() == [
        ("stop", "raop-music-assistant.service"),
        ("disable", "raop-music-assistant.service"),
        ("stop", "pipewire-airplay-gui-discover.service"),
        ("disable", "pipewire-airplay-gui-discover.service"),
        ("daemon-reload",),
    ]
    # kein Neustart, nichts an wireplumber/pipewire
    assert not any("pipewire.service" in c or "wireplumber.service" in c for c in r.calls)
    manifest = json.loads((plan.backup_dir / "manifest.json").read_text())  # type: ignore[operator]
    paths = {e["path"] for e in manifest["files"]}
    assert str(p["discover"]) in paths and str(p["wants"]) in paths
    unit = next(u for u in manifest["units"] if u["unit"] == "raop-music-assistant.service")
    assert unit == {
        "unit": "raop-music-assistant.service",
        "path": str(p["unit"]),
        "enabled_before": "enabled",
        "active_before": "active",
    }
    text = un.format_text(plan)
    assert "[bleibt bis Neustart]" in text and "Zurückholen: airplayctl uninstall --restore" in text


def test_execute_with_restart_order_and_wp_edit(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    seen: list[bytes] = []

    def on_call(argv: tuple[str, ...]) -> None:  # WP-Datei beim Neustart schon geändert?
        if argv[2:3] == ("restart",):
            seen.append(p["dn"].read_bytes())

    r.on_call = on_call
    orig_dn = p["dn"].read_bytes()
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=True))
    assert plan.ok, plan.errors
    v = r.verbs()
    tail = v[v.index(("daemon-reload",)) + 1 :]
    assert tail == [
        ("stop", "wireplumber.service"),
        ("restart", "pipewire.service", "pipewire-pulse.service"),
        ("start", "wireplumber.service"),
    ]
    assert seen and b"raop_sink." not in seen[0]
    dn = p["dn"].read_text()
    assert "raop_sink." not in dn
    assert "default.configured.audio.sink=alsa_output.pci-0000_00_1f.3.analog-stereo\n" in dn
    assert "default.configured.audio.sink.0=alsa_output.pci-0000_00_1f.3.analog-stereo\n" in dn
    assert "RAOP\\sto" not in p["rs"].read_text()
    assert "Audio/Sink:node.name:auto_null:volume=1.0" in p["rs"].read_text()
    # Sicherung enthält den Stand direkt vor der Änderung
    manifest = json.loads((plan.backup_dir / "manifest.json").read_text())  # type: ignore[operator]
    dn_entry = next(e for e in manifest["files"] if e["path"] == str(p["dn"]))
    assert dn_entry["change"] == "edit"
    assert (plan.backup_dir / dn_entry["backup"]).read_bytes() == orig_dn


def test_symlinked_file_only_link_removed(tmp_path: Path) -> None:
    """Liegt die Datei als Link ins Repo, wird nur der Link entfernt, nie das Repo-Original."""
    repo = tmp_path / "repo"
    write(repo / "raop-discover.conf", (FIX / "raop-discover.conf").read_bytes())
    p = P(tmp_path / "home")
    p["discover"].parent.mkdir(parents=True)
    p["discover"].symlink_to(repo / "raop-discover.conf")
    ctx, _r = make_ctx(tmp_path / "home")
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=False))
    assert plan.ok
    assert not p["discover"].is_symlink()
    assert (repo / "raop-discover.conf").read_bytes() == (FIX / "raop-discover.conf").read_bytes()
    restore = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir, restart_pipewire=False))  # type: ignore[arg-type]
    assert restore.ok
    assert os.readlink(p["discover"]) == str(repo / "raop-discover.conf")


# ---------------------------------------------------------------- Restore


def test_restore_bit_exact(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    before = snapshot(tmp_path)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=True))
    assert plan.ok and plan.backup_dir is not None
    assert snapshot(tmp_path) != before

    # Probelauf des Restore ändert nichts
    mid = snapshot(tmp_path)
    dry = un.plan_restore(ctx, plan.backup_dir, restart_pipewire=True)
    assert snapshot(tmp_path) == mid
    assert "Probelauf" in un.format_text(dry)

    r.calls.clear()
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir, restart_pipewire=True))
    assert res.ok, res.errors
    assert snapshot(tmp_path) == before  # Inhalt, Rechte, Symlinks
    v = r.verbs()
    assert ("enable", "raop-music-assistant.service") in v and ("start", "raop-music-assistant.service") in v
    assert v.index(("daemon-reload",)) < v.index(("enable", "raop-music-assistant.service"))
    assert v[-3:] == [
        ("stop", "wireplumber.service"),
        ("restart", "pipewire.service", "pipewire-pulse.service"),
        ("start", "wireplumber.service"),
    ]


def test_restore_without_restart_leaves_wireplumber(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=True))
    edited = p["dn"].read_bytes()
    r.calls.clear()
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir, restart_pipewire=False))  # type: ignore[arg-type]
    assert res.ok
    assert p["dn"].read_bytes() == edited
    assert p["discover"].exists()
    assert any(a.kind == "pending_restart" for a in res.actions)
    assert not any("wireplumber.service" in c or "pipewire.service" in c for c in r.calls)


def test_restore_rejects_foreign_paths_and_bad_checksum(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=False))
    bdir = plan.backup_dir
    assert bdir is not None
    manifest_path = bdir / "manifest.json"
    good = manifest_path.read_text()

    m = json.loads(good)
    m["files"][0]["path"] = str(tmp_path / ".bashrc")
    manifest_path.write_text(json.dumps(m))
    with pytest.raises(un.UninstallError, match="nicht erlaubt"):
        un.plan_restore(ctx, bdir, restart_pipewire=False)

    m = json.loads(good)
    m["files"][0]["backup"] = "../../../../.bashrc"
    manifest_path.write_text(json.dumps(m))
    with pytest.raises(un.UninstallError, match="Ungültiger Eintrag"):
        un.plan_restore(ctx, bdir, restart_pipewire=False)

    manifest_path.write_text(good)
    (bdir / json.loads(good)["files"][0]["backup"]).write_bytes(b"manipuliert")
    with pytest.raises(un.UninstallError, match="Prüfsumme"):
        un.plan_restore(ctx, bdir, restart_pipewire=False)

    with pytest.raises(un.UninstallError, match="Keine gültige Sicherung"):
        un.plan_restore(ctx, tmp_path / "gibtsnicht", restart_pipewire=False)


def test_restore_backs_up_current_version_first(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=False))
    write(p["discover"], "# inzwischen neu geschrieben\n")
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir, restart_pipewire=False))  # type: ignore[arg-type]
    assert res.ok and res.backup_dir is not None and res.backup_dir != plan.backup_dir
    m = json.loads((res.backup_dir / "manifest.json").read_text())
    assert [e["path"] for e in m["files"]] == [str(p["discover"])]
    assert (res.backup_dir / m["files"][0]["backup"]).read_text() == "# inzwischen neu geschrieben\n"


# ---------------------------------------------------------------- Abbruch


def test_abort_midway_backup_complete_and_restorable(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    before = snapshot(tmp_path)
    r.fail[("systemctl", "--user", "stop", "pipewire-airplay-gui-discover.service")] = 1
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=True))
    assert not plan.ok and plan.errors
    # Erster Dienst ist schon weg, der zweite und alle Dateien noch da → kein Neustart ausgelöst
    assert not any(c[2:3] == ("restart",) for c in r.calls)
    statuses = {(a.kind, a.reason): a.status for a in plan.actions}
    assert statuses[("remove_unit", "legacy_unit")] == "done"
    assert statuses[("remove_unit", "own_unit")] == "failed"
    assert statuses[("remove_file", "legacy_discover_conf")] == "skipped"
    # Sicherung war vor der ersten Änderung vollständig und stellt alles wieder her
    assert plan.backup_dir is not None and (plan.backup_dir / "manifest.json").exists()
    r.fail.clear()
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir, restart_pipewire=False))
    assert res.ok, res.errors
    assert snapshot(tmp_path) == before
    assert "FEHLER" in un.format_text(plan)


def test_abort_before_change_when_backup_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    before = snapshot(tmp_path)
    calls = {"n": 0}
    real = files.atomic_write_bytes

    def flaky(path: Path, data: bytes, *, mode: int = 0o644) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError(28, "Kein Platz auf dem Gerät")
        real(path, data, mode=mode)

    monkeypatch.setattr(un, "atomic_write_bytes", flaky)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=True))
    assert not plan.ok
    assert snapshot(tmp_path) == before  # nichts geändert
    assert r.verbs() == []  # kein stop/disable/restart
    assert {a.status for a in plan.actions} == {"skipped"}


def test_wp_edit_failure_still_restarts_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    real = files.atomic_write_bytes

    def fail_wp(path: Path, data: bytes, *, mode: int = 0o644) -> None:
        if path == p["rs"]:
            raise OSError(5, "E/A-Fehler")
        real(path, data, mode=mode)

    monkeypatch.setattr(un, "atomic_write_bytes", fail_wp)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=True))
    assert not plan.ok
    assert r.verbs()[-2:] == [
        ("restart", "pipewire.service", "pipewire-pulse.service"),
        ("start", "wireplumber.service"),
    ]
    # Sicherung der WP-Dateien liegt vor
    m = json.loads((plan.backup_dir / "manifest.json").read_text())  # type: ignore[operator]
    assert str(p["rs"]) in {e["path"] for e in m["files"]}


def test_cli_execute_and_exit_1_on_error(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    r.fail[("systemctl", "--user", "daemon-reload")] = 1
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(["uninstall", "--yes"])
    assert cmd_uninstall(args, out, err, make_ctx=lambda: ctx) == 1
    assert "FEHLER" in out.getvalue() and "daemon-reload" in out.getvalue()


def test_cli_restore_requires_yes(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx, restart_pipewire=False))
    out = io.StringIO()
    args = build_parser().parse_args(["uninstall", "--restore", str(plan.backup_dir), "--json"])
    assert cmd_uninstall(args, out, io.StringIO(), make_ctx=lambda: ctx) == 0
    data = json.loads(out.getvalue())
    assert data["command"] == "restore" and data["dry_run"] is True
    assert not p["discover"].exists()
    args = build_parser().parse_args(["uninstall", "--restore", str(plan.backup_dir), "--yes"])
    assert cmd_uninstall(args, io.StringIO(), io.StringIO(), make_ctx=lambda: ctx) == 0
    assert p["discover"].read_bytes() == (FIX / "raop-discover.conf").read_bytes()


# ---------------------------------------------------------------- WirePlumber-Keyfiles


def test_default_nodes_real_fixture() -> None:
    res = edit_default_nodes((FIX / "default-nodes").read_bytes())
    text = res.data.decode()
    assert "raop_sink." not in text
    sinks = [line for line in text.splitlines() if line.startswith("default.configured.audio.sink.")]
    assert [s.split("=")[0] for s in sinks] == [f"default.configured.audio.sink.{i}" for i in range(11)]
    assert sinks[0].endswith("=alsa_output.pci-0000_00_1f.3.analog-stereo")
    assert "default.configured.audio.sink=alsa_output.pci-0000_00_1f.3.analog-stereo" in text
    # Quellen unverändert
    src = [line for line in (FIX / "default-nodes").read_text().splitlines() if ".source" in line]
    assert all(line in text.splitlines() for line in src)
    assert len(res.removed) == 6  # 5 Listeneinträge + Standard
    assert any("→ alsa_output.pci-0000_00_1f.3.analog-stereo" in e for e in res.removed)


def test_default_nodes_only_raop_and_unchanged() -> None:
    data = b"[default-nodes]\ndefault.configured.audio.sink=raop_sink.a\ndefault.configured.audio.sink.0=raop_sink.a\n"
    res = edit_default_nodes(data)
    assert res.data == b"[default-nodes]\n"
    clean = b"[default-nodes]\r\ndefault.configured.audio.sink=alsa\r\n"
    assert edit_default_nodes(clean).data is clean and not edit_default_nodes(clean).changed


def test_default_nodes_keeps_crlf_and_foreign_groups() -> None:
    data = (
        b"# Kommentar\r\n[andere]\r\nx.0=raop_sink.bleibt\r\n[default-nodes]\r\n"
        b"default.configured.audio.sink.1=raop_sink.b\r\ndefault.configured.audio.sink.3=alsa\xc3\xa4\r\n"
    )
    res = edit_default_nodes(data)
    assert res.data == (
        b"# Kommentar\r\n[andere]\r\nx.0=raop_sink.bleibt\r\n[default-nodes]\r\n"
        b"default.configured.audio.sink.0=alsa\xc3\xa4\r\n"
    )


def test_restore_stream_umlauts_and_escapes() -> None:
    data = (FIX / "restore-stream").read_bytes()
    res = edit_restore_stream(data)
    text = res.data.decode()
    assert "RAOP" not in text
    assert "Audio/Sink:media.name:RAOP to Küche | Music Assistant" in res.removed
    assert "Audio/Sink:media.name:RAOP to Küche" in res.removed
    assert "Audio/Sink:media.name:RAOP to squeezeplay: 00:00:00:00:00:00 | Music Assistant" in res.removed
    assert len(res.removed) == 3
    # alle übrigen Zeilen byte-gleich, inkl. \o\c-Escapes
    kept = [line for line in data.decode().splitlines(keepends=True) if "RAOP\\sto" not in line]
    assert text == "".join(kept)
    assert "Input/Audio:application.name:ALSA\\splug-in\\s\\oaudacity\\c:volume=1.0" in text


def test_restore_stream_target_entries_and_invalid_utf8() -> None:
    data = (
        b"[restore-stream]\n"
        b"Output/Audio:application.name:Google\\sChrome:target=raop_sink.music.local.192.168.188.197.7331\n"
        b"Output/Audio:application.name:Google\\sChrome:volume=1.0\n"
        b"Output/Audio:application.name:Kaputt\xff:volume=1.0\n"
    )
    res = edit_restore_stream(data)
    assert res.removed == (
        "Output/Audio:application.name:Google Chrome:target=raop_sink.music.local.192.168.188.197.7331",
    )
    assert res.data == (
        b"[restore-stream]\n"
        b"Output/Audio:application.name:Google\\sChrome:volume=1.0\n"
        b"Output/Audio:application.name:Kaputt\xff:volume=1.0\n"
    )


def test_unescape() -> None:
    assert unescape("RAOP\\sto\\sKüche\\\\x\\o") == "RAOP to Küche\\x\\o"
