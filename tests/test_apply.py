"""S2-2: apply / install / check mit simuliertem ``systemctl --user`` und pw-dump – nichts am echten System.

Alle Befehle laufen durch ``validate_argv`` (FakeRunner) und damit durch die Audio-Sperre (ADR-0005).
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from pwairplay.cli import build_parser, cmd_apply, cmd_check, cmd_install
from pwairplay.errors import BusyStreaming, LockBusy
from pwairplay.services import program_state
from pwairplay.services.apply import apply, apply_lock
from pwairplay.services.check import run_check
from pwairplay.services.discover import DISCOVER_UNIT, TRANSITION_CONF, TRANSITION_DROPIN
from pwairplay.services.install import install
from pwairplay.system.command import CommandResult, is_protected_unit
from pwairplay.system.context import SystemContext
from pwairplay.system.paths import Paths
from support.fixture_ctx import FIXTURES, fixture_ctx

CGROUP = "0::/user.slice/user-1000.slice/user@1000.service/session.slice/" + DISCOVER_UNIT + "\n"


def base_dump(*, main_discover: bool) -> list[dict[str, Any]]:
    """Fixture ohne alte raop-sink-Ausgänge; mit/ohne raop-discover im Haupt-PipeWire (Altlast-Modul)."""
    out = []
    for o in json.loads((FIXTURES / "pw-dump.json").read_text(encoding="utf-8")):
        info = o.get("info") or {}
        props = info.get("props") or {} if isinstance(info, dict) else {}
        name = info.get("name") if isinstance(info, dict) else None
        if str(props.get("node.name", "")).startswith("raop_sink."):
            continue
        if name == "libpipewire-module-raop-sink":
            continue
        if name == "libpipewire-module-raop-discover" and not main_discover:
            continue
        out.append(o)
    return out


@dataclass
class Sim:
    """Simuliert die eigene Unit (show/start/restart/enable/daemon-reload), pw-dump mit eigenem Client und
    eigenen Ausgängen, wpctl set-volume und journalctl."""

    ctx: SystemContext
    main_discover: bool = False
    loaded: bool = True
    active: bool = False
    enabled: str = "disabled"
    pid: int = 0
    n_restarts: int = 0
    fail_start: bool = False
    streaming: bool = False
    volume: float = 1.0
    failed: bool = False
    nodes: list[str] = field(default_factory=list)  # beim Start aus der benutzten Config gelesen
    calls: list[tuple[str, ...]] = field(default_factory=list)
    volumes: dict[int, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        r = self.ctx.runner
        orig = r.run  # type: ignore[attr-defined]

        def run(argv: Any, *, timeout: float, env: Any = None) -> Any:
            from pwairplay.system.command import validate_argv
            from pwairplay.system.ops import Op

            key = validate_argv(argv)
            self.calls.append(key)
            res = self.handle(key)
            if res is not None:
                return Op.resolved(res)
            return orig(argv, timeout=timeout, env=env)

        r.run = run  # type: ignore[method-assign]

    # -- Graph
    def own_nodes(self) -> list[str]:
        return self.nodes if self.active else []

    def read_nodes(self) -> list[str]:
        conf_path = self.used_conf()
        if not self.active or conf_path is None or not conf_path.exists():
            return []
        text = conf_path.read_text(encoding="utf-8")
        import re

        return re.findall(r'node\.name = "(airplay\.[^"]+)"', text)

    def used_conf(self) -> Path | None:
        p = self.ctx.paths
        assert p.runtime_dir is not None
        dropin = p.runtime_dir.parent / "systemd" / "user" / f"{DISCOVER_UNIT}.d" / TRANSITION_DROPIN
        if dropin.exists():
            return p.runtime_dir / TRANSITION_CONF
        return p.state_dir / "discover.conf"

    def dump(self) -> str:
        objs = base_dump(main_discover=self.main_discover)
        if self.active and not self.failed:
            objs.append(
                {
                    "id": 900,
                    "type": "PipeWire:Interface:Client",
                    "info": {
                        "props": {
                            "application.process.id": self.pid,
                            "pipewire.sec.pid": self.pid,
                            "application.name": "pipewire",
                        }
                    },
                }
            )
            for i, name in enumerate(self.own_nodes()):
                nid = 901 + i
                vol = self.volumes.get(nid, self.volume)
                objs.append(
                    {
                        "id": nid,
                        "type": "PipeWire:Interface:Node",
                        "info": {
                            "state": "running" if self.streaming else "suspended",
                            "props": {
                                "node.name": name,
                                "media.class": "Audio/Sink",
                                "client.id": 900,
                                "airplay.target.id": name[len("airplay.") :],
                                "airplay.managed": True,
                            },
                            "params": {"Props": [{"channelVolumes": [vol**3, vol**3], "mute": False}]},
                        },
                    }
                )
        return json.dumps(objs)

    def handle(self, key: tuple[str, ...]) -> CommandResult | None:
        def ok(out: str = "", rc: int = 0, err: str = "") -> CommandResult:
            return CommandResult(key, rc, out, err)

        if key == ("pw-dump",):
            return ok(self.dump())
        if key[0] == "wpctl" and key[1] == "set-volume":
            self.volumes[int(key[2])] = float(key[3])
            return ok()
        if key[0] == "journalctl":
            return ok("mod.raop-discover: simuliert\n")
        if key[:2] == ("loginctl", "show-user"):
            return ok("Linger=yes\n")
        if key[:2] != ("systemctl", "--user"):
            return None
        verb = key[2]
        if verb == "show" and key[-1] == DISCOVER_UNIT:
            if not self.loaded:
                return ok("LoadState=not-found\nActiveState=inactive\nMainPID=0\nUnitFileState=\n")
            state = "failed" if self.failed else ("active" if self.active else "inactive")
            return ok(
                f"LoadState=loaded\nActiveState={state}\nSubState=running\nUnitFileState={self.enabled}\n"
                f"MainPID={self.pid if self.active else 0}\nNRestarts={self.n_restarts}\n"
            )
        if verb == "show":
            return ok("Version=255\n")
        if verb in ("restart", "start") and key[3] == DISCOVER_UNIT:
            self.active = True
            self.failed = self.fail_start
            self.nodes = self.read_nodes()
            self.pid += 100
            self.ctx.proc.cgroups[self.pid] = CGROUP  # type: ignore[attr-defined]
            return ok()
        if verb == "enable":
            self.enabled = "enabled"
            return ok()
        if verb == "daemon-reload":
            self.loaded = (
                self.ctx.paths.config_dir.parent / "systemd" / "user" / DISCOVER_UNIT
            ).exists() or self.loaded
            return ok()
        if verb in ("is-enabled", "is-active"):
            return ok("disabled\n" if verb == "is-enabled" else "inactive\n", rc=1)
        return None

    def verbs(self) -> list[tuple[str, ...]]:
        return [c[2:] for c in self.calls if c[:2] == ("systemctl", "--user") and c[2] not in ("show",)]

    def assert_audio_untouched(self) -> None:
        for c in self.calls:
            if c[:1] == ("systemctl",) and c[2] not in ("show", "is-active", "is-enabled"):
                assert not any(is_protected_unit(a) for a in c[3:]), c


def make(tmp: Path, **kw: Any) -> tuple[SystemContext, Sim]:
    ctx = fixture_ctx()
    home = tmp / "home"
    ctx.paths = Paths(
        config_dir=home / ".config" / "pipewire-airplay-gui",
        state_dir=home / ".local" / "state" / "pipewire-airplay-gui",
        runtime_dir=tmp / "run" / "pipewire-airplay-gui",
    )
    ctx.env = {"HOME": str(home), "USER": "tester", "PATH": "/nonexistent"}
    sim = Sim(ctx, **kw)
    return ctx, sim


# ---------------------------------------------------------------- apply


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    res = apply(ctx, yes=False)
    assert res.dry_run and res.active_changed and res.need_restart
    assert not ctx.paths.state_dir.exists()
    assert sim.verbs() == []


def test_changed_config_restarts_only_own_unit_once(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    res = apply(ctx, yes=True)
    assert res.ok, res.error
    assert sim.verbs() == [("restart", DISCOVER_UNIT)]
    assert res.restarted and res.pid == 110
    assert ctx.paths.discover_conf.exists() and not (ctx.paths.state_dir / "discover.conf.prev").exists()
    assert res.missing_outputs == []
    sim.assert_audio_untouched()
    # Startlautstärke: alle eigenen Ausgänge von 100 % auf 30 %, gemerkt.
    assert res.volumes and all(v.after == pytest.approx(0.30) for v in res.volumes)
    st = program_state.load(ctx.paths)
    assert all(st.volume_initialized(c.id) for c in res.plan.targets)

    # Zweiter Lauf: nichts geändert → kein Neustart, keine Lautstärke mehr.
    sim.calls.clear()
    sim.volume = 0.8  # Nutzer hat aufgedreht: bleibt
    res2 = apply(ctx, yes=True)
    assert res2.ok and not res2.active_changed and not res2.restarted
    assert sim.verbs() == []
    assert res2.volumes == []


def test_volume_capped_at_100(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    apply(ctx, yes=True)
    sim.calls.clear()
    sim.volume = 1.5
    sim.volumes.clear()
    res = apply(ctx, yes=True)
    assert res.volumes and all(v.after == 1.0 for v in res.volumes)


def test_inactive_unit_is_started(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=False)
    res = apply(ctx, yes=True)
    assert res.ok and res.started
    assert sim.verbs() == [("start", DISCOVER_UNIT)]


def test_failure_rolls_back_previous_config(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    ctx.paths.state_dir.mkdir(parents=True)
    ctx.paths.discover_conf.write_text("# alte Config\n", encoding="utf-8")
    sim.fail_start = True
    res = apply(ctx, yes=True, wait_s=5)
    assert not res.ok and res.rolled_back
    assert "fehlgeschlagen" in (res.error or "") or "nicht" in (res.error or "")
    assert ctx.paths.discover_conf.read_text(encoding="utf-8") == "# alte Config\n"
    assert (ctx.paths.state_dir / "discover.conf.prev").read_text(encoding="utf-8") == "# alte Config\n"
    assert sim.verbs() == [("restart", DISCOVER_UNIT), ("restart", DISCOVER_UNIT)]
    assert "simuliert" in res.journal
    sim.assert_audio_untouched()


def test_busy_streaming_blocks_without_force(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10)
    apply(ctx, yes=True)
    # Config ändert sich (neues Ausblende-Ziel simuliert durch Löschen) und es läuft Ton.
    ctx.paths.discover_conf.write_text("# veraltet\n", encoding="utf-8")
    sim.streaming = True
    sim.calls.clear()
    with pytest.raises(BusyStreaming):
        apply(ctx, yes=True)
    assert sim.verbs() == []
    assert ctx.paths.discover_conf.read_text(encoding="utf-8") == "# veraltet\n"  # nichts geschrieben
    res = apply(ctx, yes=True, force=True)
    assert res.ok and ("restart", DISCOVER_UNIT) in sim.verbs()


def test_lock_busy(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    with apply_lock(ctx), pytest.raises(LockBusy):
        apply(ctx, yes=True)


def test_unit_not_installed_only_writes_config(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, loaded=False)
    res = apply(ctx, yes=True)
    assert res.ok and not res.restarted and not res.started
    assert ctx.paths.discover_conf.exists()
    assert sim.verbs() == []
    assert any("nicht eingerichtet" in w for w in res.warnings)


def test_transition_uses_runtime_dropin_and_full_conf_for_reboot(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, active=True, pid=10, main_discover=True)
    res = apply(ctx, yes=True)
    assert res.ok and res.transition
    assert ctx.paths.runtime_dir is not None
    dropin = ctx.paths.runtime_dir.parent / "systemd" / "user" / f"{DISCOVER_UNIT}.d" / TRANSITION_DROPIN
    trans = ctx.paths.runtime_dir / TRANSITION_CONF
    assert dropin.exists() and trans.exists()
    assert 'airplay.config.mode = "uebergang"' in trans.read_text(encoding="utf-8")
    full = ctx.paths.discover_conf.read_text(encoding="utf-8")
    assert 'airplay.config.mode = "voll"' in full and "# fallback" in full
    assert sim.verbs() == [("daemon-reload",), ("restart", DISCOVER_UNIT)]
    # Nach dem Rechnerstart (Altlast weg): Drop-in wird entfernt, volle Config benutzt.
    sim.main_discover = False
    sim.calls.clear()
    res2 = apply(ctx, yes=True)
    assert res2.ok and not res2.transition
    assert not dropin.exists() and not trans.exists()
    assert sim.verbs() == [("daemon-reload",), ("restart", DISCOVER_UNIT)]


# ---------------------------------------------------------------- install / check


def _assert_install(ctx: SystemContext, sim: Sim, res: Any, legacy: Path) -> None:
    assert res.ok, (res.errors, res.apply and res.apply.error)
    assert not legacy.exists()  # Altlast entfernt (mit Sicherung)
    assert res.legacy_plan.backup_dir is not None
    unit = Path(res.unit_path)
    assert unit.exists() and "ExecStart=/usr/bin/pipewire -c " in unit.read_text(encoding="utf-8")
    verbs = sim.verbs()
    assert (
        verbs.index(("daemon-reload",))
        < verbs.index(("enable", DISCOVER_UNIT))
        < verbs.index(("start", DISCOVER_UNIT))
    )
    assert ("enable", "--now", DISCOVER_UNIT) not in verbs
    sim.assert_audio_untouched()


def test_install_order_with_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pwairplay.services import install as inst
    from pwairplay.services.check import CheckReport

    monkeypatch.setattr(inst, "run_check", lambda ctx: CheckReport())
    ctx, sim = make(tmp_path, loaded=False)
    home = Path(ctx.env["HOME"])
    legacy = home / ".config" / "pipewire" / "pipewire.conf.d" / "raop-discover.conf"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes((FIXTURES / "uninstall" / "raop-discover.conf").read_bytes())
    sim.main_discover = True
    _assert_install(ctx, sim, install(ctx, yes=True), legacy)


def test_install_dry_run_and_foreign_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pwairplay.services import install as inst
    from pwairplay.services.check import CheckReport

    monkeypatch.setattr(inst, "run_check", lambda ctx: CheckReport())
    ctx, sim = make(tmp_path, loaded=False)
    res = install(ctx, yes=False)
    assert res.ok and res.dry_run and res.apply is not None and res.apply.dry_run
    assert sim.verbs() == [] and not Path(res.unit_path).exists()
    Path(res.unit_path).parent.mkdir(parents=True)
    Path(res.unit_path).write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")
    res = install(ctx, yes=True)
    assert not res.ok and sim.verbs() == []
    assert Path(res.unit_path).read_text(encoding="utf-8") == "[Service]\nExecStart=/bin/true\n"


def test_install_aborts_on_missing_prerequisites(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, loaded=False)
    res = install(ctx, yes=True)  # PATH=/nonexistent → Befehle fehlen
    assert not res.ok and any("Voraussetzungen" in e for e in res.errors)
    assert sim.verbs() == []


def test_uninstall_knows_own_unit_and_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pwairplay.services import install as inst
    from pwairplay.services import uninstall as un
    from pwairplay.services.check import CheckReport

    monkeypatch.setattr(inst, "run_check", lambda ctx: CheckReport())
    ctx, sim = make(tmp_path, loaded=False)
    assert install(ctx, yes=True).ok
    plan = un.plan_uninstall(ctx)
    reasons = {a.reason for a in plan.actions if a.kind in ("remove_unit", "remove_file")}
    assert {"own_unit", "own_discover_conf"} <= reasons


def test_check_report(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10, main_discover=True)
    root = tmp_path / "root"
    mod = root / "usr" / "lib" / "x86_64-linux-gnu" / "pipewire-0.3"
    mod.mkdir(parents=True)
    for m in ("raop-discover", "raop-sink"):
        (mod / f"libpipewire-module-{m}.so").write_bytes(b"")
    (root / "etc" / "ufw").mkdir(parents=True)
    (root / "etc" / "ufw" / "ufw.conf").write_text("ENABLED=yes\n", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for c in ("pipewire", "pw-dump", "wpctl", "pactl", "systemctl"):
        (bindir / c).write_text("#!/bin/sh\n", encoding="utf-8")
        (bindir / c).chmod(0o755)
    ctx.env = {**ctx.env, "PATH": str(bindir)}
    rep = run_check(ctx, fs_root=root, geteuid=lambda: 1000, find_spec=lambda m: object())
    assert rep.ok, [i for i in rep.items if i.status != "ok"]
    by = {i.key: i for i in rep.items}
    assert by["legacy"].status == "warning" and by["firewall"].status == "warning"
    assert by["discover"].status == "ok"
    assert any("ufw" in h for h in rep.hints)
    rep2 = run_check(ctx, fs_root=tmp_path / "leer", geteuid=lambda: 0, find_spec=lambda m: None)
    assert not rep2.ok and {i.key for i in rep2.missing()} >= {"not_root", "raop_modules", "py_gi"}


def test_cli_commands(tmp_path: Path) -> None:
    ctx, _sim = make(tmp_path, active=True, pid=10)
    parser = build_parser()
    out, err = io.StringIO(), io.StringIO()
    rc = cmd_apply(parser.parse_args(["apply"]), out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000)
    assert rc == 0 and "Probelauf" in out.getvalue() and "stream.rules" in out.getvalue()
    out = io.StringIO()
    rc = cmd_apply(
        parser.parse_args(["apply", "--yes"]), out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000
    )
    assert rc == 0 and "restart" in out.getvalue()
    out = io.StringIO()
    rc = cmd_check(parser.parse_args(["check", "--json"]), out, err, make_ctx=lambda: ctx)
    data = json.loads(out.getvalue())
    assert data["schema_version"] == 1 and rc == (0 if data["ok"] else 1)
    out = io.StringIO()
    cmd_install(parser.parse_args(["install"]), out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000)
    assert "Unit" in out.getvalue()
