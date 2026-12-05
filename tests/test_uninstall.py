"""airplayctl uninstall (S1-9, P-2/ADR-0005): Probelauf, Besitzprüfung, Sicherung, Restore, Abbruch, nie Neustart.

Alles mit temporärem HOME und einem Fake für ``systemctl --user``/``pw-dump``/``loginctl`` – nichts am echten
System. Der Fake läuft über ``validate_argv`` und damit über ``guard_argv``: jeder Versuch, den Audio-Stapel
anzufassen, würde hier als ForbiddenAudioAction scheitern.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pwairplay.cli import build_parser, cmd_uninstall, dump_json, safe_text
from pwairplay.errors import UnexpectedCommand
from pwairplay.services import uninstall as un
from pwairplay.services.wpstate import edit_default_nodes, edit_restore_stream, unescape
from pwairplay.system import files
from pwairplay.system.command import CommandResult, is_protected_unit, validate_argv
from pwairplay.system.context import SystemContext
from pwairplay.system.fake import FIXED_NOW, FakeAvahi, FakeLoop, FakeProc
from pwairplay.system.ops import Op
from pwairplay.system.paths import Paths

FIX = Path(__file__).resolve().parent / "fixtures" / "uninstall"
PW_DUMP = Path(__file__).resolve().parent / "fixtures" / "pw-dump.json"
#: Im pw-dump-Fixture: Node 203 gehört Client 249 = PID 874680 = raop-music-assistant.service.
MA_PID = 874680
MA_NODE = 203
CGROUPS = {
    MA_PID: "0::/user.slice/user-1000.slice/user@1000.service/app.slice/raop-music-assistant.service\n",
    733375: "0::/user.slice/user-1000.slice/user@1000.service/session.slice/pipewire.service\n",
}
OWN_UNIT_TEXT = """[Unit]
Description=PipeWire AirPlay GUI (RAOP)
[Service]
ExecStart=/usr/bin/pipewire -c %S/pipewire-airplay-gui/discover.conf
[Install]
WantedBy=default.target pipewire.service
"""
PROTECTED = ("pipewire", "pipewire-pulse", "wireplumber", "pipewire-session-manager")


# ---------------------------------------------------------------- Fake systemctl / pw-dump / loginctl


def pw_dump_text(
    running_node: int | None = None, *, main_discover: bool = True, module_perms: list[str] | None = None
) -> str:
    """Echtes Fixture: Module mit Rechten r--m- (nicht zerstörbar, wie live 05.12.), Nodes rwxm-.
    ``module_perms`` überschreibt die Modul-Rechte (z. B. für Systeme, die das Entladen erlauben)."""
    data = json.loads(PW_DUMP.read_text(encoding="utf-8"))
    if module_perms is not None:
        for o in data:
            if o.get("type") == "PipeWire:Interface:Module":
                o["permissions"] = list(module_perms)
    for o in data:
        info = o.get("info") or {}
        if running_node is not None and o.get("id") == running_node:
            info["state"] = "running"
    if not main_discover:  # ohne raop-discover auch keine von ihm angelegten raop-sink-Module und Ausgänge
        data = [
            o
            for o in data
            if not (
                o.get("type") == "PipeWire:Interface:Module"
                and (o.get("info") or {}).get("name") in un.RAOP_PW_MODULES
            )
            and not (
                o.get("type") == "PipeWire:Interface:Node"
                and str(((o.get("info") or {}).get("props") or {}).get("node.name", "")).startswith(
                    "raop_sink."
                )
                and ((o.get("info") or {}).get("props") or {}).get("client.id")
                != 249  # 249 = alter MA-Dienst
            )
        ]
    return json.dumps(data)


def destroy_object(dump: str, oid: int) -> str:
    """pw-cli destroy wie PipeWire: ohne w+x-Recht passiert nichts; Modul weg nimmt bei raop-discover seine
    raop-sink-Module mit; Node weg nimmt seine Links mit (das Modul bleibt)."""
    data = json.loads(dump)
    hit = next(o for o in data if o.get("id") == oid)
    assert hit.get("type") in ("PipeWire:Interface:Module", "PipeWire:Interface:Node"), hit.get("type")
    perms = hit.get("permissions") or []
    if "w" not in perms or "x" not in perms:
        return dump  # verweigert, Exit-Code trotzdem 0 (wie pw-cli)
    drop = {oid}
    if (hit.get("info") or {}).get("name") == "libpipewire-module-raop-discover":
        drop |= {
            o["id"]
            for o in data
            if o.get("type") == "PipeWire:Interface:Module"
            and (o.get("info") or {}).get("name") == "libpipewire-module-raop-sink"
        }
    return json.dumps([o for o in data if o.get("id") not in drop])


@dataclass
class FakeSystemctl:
    """Simuliert ``systemctl --user`` (Zustände je Unit, disable entfernt *.wants-Links), ``pw-dump`` und
    ``loginctl show-user``. Alles andere → UnexpectedCommand."""

    home: Path
    enabled: dict[str, str] = field(default_factory=dict)
    active: dict[str, str] = field(default_factory=dict)
    fail: dict[tuple[str, ...], int] = field(default_factory=dict)
    raise_on: dict[tuple[str, ...], BaseException] = field(default_factory=dict)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    on_call: Callable[[tuple[str, ...]], None] | None = None
    pw_dump: str | None = field(default_factory=pw_dump_text)
    linger: str | None = "yes"
    #: pactl list modules short (Index, Name)
    pulse: list[tuple[int, str]] = field(default_factory=list)
    tray_bus: bool = False
    #: pw-cli destroy / pactl unload-module ohne Wirkung (Exit 0), wie live am 05.12. bei Modulen
    noop_unload: bool = False
    paprefs: str | None = None
    grants: list[object] = field(default_factory=list)

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        env: Mapping[str, str] | None = None,
        grant: object = None,
    ) -> Op[CommandResult]:
        key = validate_argv(argv) if grant is None else validate_argv(argv, grant=grant)  # type: ignore[arg-type]
        if grant is not None:
            self.grants.append(grant)
        self.calls.append(key)
        if self.on_call is not None:
            self.on_call(key)
        if key in self.raise_on:
            raise self.raise_on[key]
        if key == ("pw-dump",):
            if self.pw_dump is None:
                return Op.resolved(CommandResult(key, 1, "", "keine Verbindung"))
            return Op.resolved(CommandResult(key, 0, self.pw_dump, ""))
        if key == un.PACTL_MODULES_ARGV:
            out = "".join(f"{i}\t{n}\t\t\n" for i, n in self.pulse)
            return Op.resolved(CommandResult(key, 0, "1\tlibpipewire-module-rt\t{\n" + out, ""))
        if key[:2] in (("pactl", "unload-module"), ("pw-cli", "destroy")) and self.noop_unload:
            return Op.resolved(CommandResult(key, 0, "", ""))
        if key[:2] == ("pactl", "unload-module"):
            self.pulse = [(i, n) for i, n in self.pulse if i != int(key[2])]
            return Op.resolved(CommandResult(key, 0, "", ""))
        if key[:2] == ("pw-cli", "destroy"):
            assert self.pw_dump is not None
            self.pw_dump = destroy_object(self.pw_dump, int(key[2]))
            return Op.resolved(CommandResult(key, 0, "", ""))
        if key[:2] == ("wpctl", "set-default"):
            return Op.resolved(CommandResult(key, 0, "", ""))
        if key == un.PAPREFS_ARGV:
            if self.paprefs is None:
                return Op.resolved(CommandResult(key, 1, "", "No such schema"))
            return Op.resolved(CommandResult(key, 0, self.paprefs + "\n", ""))
        if key[:2] == ("busctl", "--user") and key[2:4] == ("--no-pager", "status"):
            return Op.resolved(CommandResult(key, 0 if self.tray_bus else 1, "", ""))
        if key[:3] == ("busctl", "--user", "call") and "org.gtk.Actions" in key:
            self.tray_bus = False
            return Op.resolved(CommandResult(key, 0, "", ""))
        if key[:2] == ("loginctl", "show-user") and key[3:] == ("-p", "Linger"):
            if self.linger is None:
                return Op.resolved(CommandResult(key, 1, "", "kein Benutzer"))
            return Op.resolved(CommandResult(key, 0, f"Linger={self.linger}\n", ""))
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
        elif verb == "start":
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
        return [
            c[2:]
            for c in self.calls
            if c[:2] == ("systemctl", "--user") and c[2] not in ("is-enabled", "is-active")
        ]


def make_ctx(home: Path, runner: FakeSystemctl | None = None) -> tuple[SystemContext, FakeSystemctl]:
    r = runner or FakeSystemctl(home)
    ctx = SystemContext(
        runner=r,
        avahi=FakeAvahi(),
        loop=FakeLoop(),
        paths=Paths.from_env({"HOME": str(home)}),
        proc=FakeProc(dict(CGROUPS)),
        clock=lambda: FIXED_NOW,
        hostname="test",
        env={"HOME": str(home), "USER": "tester"},
    )
    return ctx, r


def assert_audio_stack_untouched(r: FakeSystemctl) -> None:
    """Kein einziger Aufruf darf eine geschützte Unit mit etwas anderem als Lesen ansprechen."""
    for call in r.calls:
        if call[:1] == ("systemctl",):
            assert not any(is_protected_unit(a) for a in call[2:]), call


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


def install_all(home: Path, *, enabled: bool = True, own_unit: str = OWN_UNIT_TEXT) -> dict[str, Path]:
    p = P(home)
    write(p["discover"], (FIX / "raop-discover.conf").read_bytes())
    write(p["ma_conf"], (FIX / "raop-music-assistant.conf").read_bytes(), 0o600)
    write(p["unit"], (FIX / "raop-music-assistant.service").read_bytes())
    write(p["own_unit"], own_unit, 0o644)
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
    r.pw_dump = pw_dump_text(main_discover=False)
    plan = un.plan_uninstall(ctx)
    assert plan.actions == []
    un.execute(ctx, plan)
    assert plan.ok and plan.backup_dir is None
    assert r.verbs() == []
    assert not (tmp_path / ".local").exists()
    assert "Nichts zu tun" in un.format_text(plan)


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    before = snapshot(tmp_path)
    plan = un.plan_uninstall(ctx)
    assert snapshot(tmp_path) == before
    assert not p["backup"].exists()
    assert r.verbs() == []  # nur lesend
    kinds = {(a.kind, a.reason) for a in plan.actions}
    assert ("remove_unit", "legacy_unit") in kinds and ("remove_unit", "own_unit") in kinds
    assert ("remove_file", "legacy_discover_conf") in kinds
    assert ("remove_file", "legacy_ma_conf") in kinds
    assert ("remove_file", "own_autostart") in kinds and ("remove_file", "own_discover_conf") in kinds
    assert ("stale_state", "wp_default_nodes") in kinds and ("stale_state", "wp_restore_stream") in kinds
    # raop-discover im Haupt-PipeWire wird jetzt entladen statt „läuft weiter“ (ADR-0006)
    assert ("legacy_pending", "main_discover_running") not in kinds
    assert ("unload_module", "live_pw_module") in kinds and ("set_default", "default_to_local") in kinds
    text = un.format_text(plan)
    assert "Probelauf, es wird nichts geändert" in text
    assert "[würde] entfernen:" in text and "--yes" in text
    assert "[Hinweis, harmlos]" in text and "nicht geändert" in text
    assert "[nicht möglich] entladen: libpipewire-module-raop-discover id" in text and "Herkunft: " in text
    assert "Rechte r--m-" in text and "verschwindet beim nächsten Start" in text
    assert "[würde] Ausgang entfernen: raop_sink.sony-wohnzimmer" in text
    assert "Module selbst bleiben bis zum nächsten Start im Speicher" in text
    assert "config.yaml" not in text  # Nutzer-Config bleibt unerwähnt und unangetastet
    assert "--restart-pipewire" not in text


def test_cli_dry_run_exit_0_and_json(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    before = snapshot(tmp_path)
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(["uninstall", "--json"])
    assert cmd_uninstall(args, out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000) == 0
    data = json.loads(out.getvalue())
    assert data["schema_version"] == 2 and data["dry_run"] is True and data["ok"] is True
    assert "restart_pipewire" not in data
    assert data["command"] == "uninstall" and data["backup_dir"] is None
    assert data["busy_streaming"] is False and data["force"] is False
    assert data["legacy_pending"] is None  # wird entladen (ADR-0006)
    # Module sind nicht zerstörbar (r--m-): schon im Probelauf ehrlich „nicht möglich“
    assert {a["status"] for a in data["actions"]} == {"planned", "not_possible"}
    wp = [a for a in data["actions"] if a["category"] == "wireplumber"]
    assert {a["kind"] for a in wp} == {"stale_state"}
    assert set(data["actions"][0]) == {
        "kind", "category", "reason", "path", "unit", "entries", "before", "streaming", "disable", "status",
        "error",
    }  # fmt: skip
    assert snapshot(tmp_path) == before


def test_restart_pipewire_option_is_gone() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["uninstall", "--restart-pipewire"])
    for name in (
        "restart_audio",
        "_wp_sequence",
        "AUDIO_UNITS",
        "WP_UNIT",
        "RESTART_TIMEOUT_S",
        "AFTER_RESTART_HINT",
    ):
        assert not hasattr(un, name), name


def test_legacy_pending_linger_no_and_unknown(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    r.linger = "no"
    plan = un.plan_uninstall(ctx, live_modules=False)  # wie install: Modul bleibt bis zum nächsten Start
    assert plan.linger == "no"
    assert "bis zur nächsten Anmeldung" in un.format_text(plan)
    assert un.to_json(plan)["legacy_pending"] == {"until": "login", "linger": "no"}
    assert ("loginctl", "show-user", "tester", "-p", "Linger") in r.calls
    r.linger = None  # loginctl scheitert → vorsichtiger Text
    plan = un.plan_uninstall(ctx, live_modules=False)
    assert plan.linger is None and "Neustart des Rechners" in un.format_text(plan)


def test_legacy_pending_only_when_module_runs_or_unknown(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    r.pw_dump = pw_dump_text(main_discover=False)
    plan = un.plan_uninstall(ctx)
    assert not plan.legacy_pending
    assert not any(c[:1] == ("loginctl",) for c in r.calls)
    r.pw_dump = None  # PipeWire nicht lesbar: Datei wird entfernt → vorsichtshalber Hinweis
    plan = un.plan_uninstall(ctx)
    assert plan.legacy_pending


def test_legacy_pending_after_earlier_rename(tmp_path: Path) -> None:
    """Datei schon weg (z. B. früher umbenannt), Modul läuft noch → Hinweis bleibt."""
    ctx, r = make_ctx(tmp_path)
    plan = un.plan_uninstall(ctx, live_modules=False)
    assert [a.kind for a in plan.actions] == ["legacy_pending"]
    assert plan.changes() == []
    plan = un.plan_uninstall(ctx)  # uninstall: Modul wird entladen, kein Hinweis „läuft weiter“
    assert not plan.legacy_pending and any(a.kind == "unload_module" for a in plan.actions)


def test_unknown_unit_state_is_plan_error_and_nothing_runs(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    r.enabled["raop-music-assistant.service"] = ""  # leere Antwort → unknown
    before = snapshot(tmp_path)
    plan = un.plan_uninstall(ctx)
    assert not plan.ok and "nicht ermittelbar" in plan.errors[0]
    un.execute(ctx, plan)
    assert snapshot(tmp_path) == before and r.verbs() == []
    assert not P(tmp_path)["backup"].exists()
    assert {a.status for a in plan.actions} - {"not_possible"} == {"skipped"}


def test_root_is_refused(tmp_path: Path) -> None:
    ctx, _r = make_ctx(tmp_path)
    args = build_parser().parse_args(["uninstall"])
    with pytest.raises(un.UninstallError, match="nicht als root"):
        cmd_uninstall(args, io.StringIO(), io.StringIO(), make_ctx=lambda: ctx, geteuid=lambda: 0)
    un.refuse_root(1000)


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
    r.pw_dump = pw_dump_text(main_discover=False)
    before = snapshot(tmp_path)
    plan = un.plan_uninstall(ctx)
    assert {a.kind for a in plan.actions} == {"keep"}
    assert all(a.reason == "foreign_content" for a in plan.actions)
    un.execute(ctx, plan)
    assert snapshot(tmp_path) == before
    assert not any(c[:1] == ("systemctl",) for c in r.calls)  # fremde Units werden nicht einmal abgefragt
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


def test_install_also_parser() -> None:
    data = (
        b"[Unit]\nAlso=nicht-hier.service\n[Install]\n# Also=auskommentiert.socket\n"
        b"Also=pipewire.socket  foo.service\nAlso = a.socket \\\n  b.socket\nWantedBy=default.target\n"
    )
    assert un.install_also(data) == ("pipewire.socket", "foo.service", "a.socket", "b.socket")
    assert un.install_also((FIX / "raop-music-assistant.service").read_bytes()) == ()


# ---------------------------------------------------------------- Ausführen


def test_execute_removes_everything_without_touching_audio(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    wp_before = (p["dn"].read_bytes(), p["rs"].read_bytes())
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok, plan.errors
    for key in ("discover", "ma_conf", "unit", "wants", "own_unit", "own_wants", "autostart", "own_conf"):
        assert not p[key].exists() and not p[key].is_symlink(), key
    # Unangetastet: Nutzer-Config, fremde Unit, WirePlumber (wird nie geschrieben)
    assert p["own_cfg"].exists() and p["other_unit"].exists()
    assert (p["dn"].read_bytes(), p["rs"].read_bytes()) == wp_before
    assert r.verbs() == [
        ("stop", "raop-music-assistant.service"),
        ("disable", "raop-music-assistant.service"),
        ("stop", "pipewire-airplay-gui-discover.service"),
        ("disable", "pipewire-airplay-gui-discover.service"),
        ("daemon-reload",),
    ]
    assert_audio_stack_untouched(r)
    manifest = json.loads((plan.backup_dir / "manifest.json").read_text())  # type: ignore[operator]
    assert manifest["schema_version"] == 1 and "restart_pipewire" not in manifest
    paths = {e["path"] for e in manifest["files"]}
    assert str(p["discover"]) in paths and str(p["wants"]) in paths
    assert not any("wireplumber" in x for x in paths)
    unit = next(u for u in manifest["units"] if u["unit"] == "raop-music-assistant.service")
    assert unit == {
        "unit": "raop-music-assistant.service",
        "path": str(p["unit"]),
        "enabled_before": "enabled",
        "active_before": "active",
    }
    # Module (r--m-) werden gar nicht erst versucht; die Ausgänge des Haupt-PipeWire (rwxm-) werden zerstört.
    destroys = [c for c in r.calls if c[:2] == ("pw-cli", "destroy")]
    main_nodes = {"50", "69", "83", "287", "290", "322", "334"}
    assert {c[2] for c in destroys} == main_nodes and len(r.grants) == len(main_nodes)
    left = json.loads(r.pw_dump or "[]")
    assert not any(str(o.get("id")) in main_nodes for o in left)
    assert any((o.get("info") or {}).get("name") == "libpipewire-module-raop-discover" for o in left)
    mods = [a for a in plan.actions if a.kind == "unload_module"]
    assert mods and {a.status for a in mods} == {"not_possible"}
    assert plan.ok  # nicht möglich ist kein Fehler-Exitcode
    assert ("wpctl", "set-default", "89") in r.calls  # Standard war ein AirPlay-Ausgang → vorher lokal
    assert r.calls.index(("wpctl", "set-default", "89")) < r.calls.index(destroys[0])
    text = un.format_text(plan)
    assert "[nicht möglich] entladen:" in text and "[erledigt] Ausgang entfernen:" in text
    assert "Zurückholen: airplayctl uninstall --restore" in text
    assert "--restart-pipewire" not in text


def test_also_protected_unit_is_not_disabled(tmp_path: Path) -> None:
    """Unit mit ``Also=pipewire.socket``: kein ``systemctl disable`` (würde pipewire.socket abschalten)."""
    unit = OWN_UNIT_TEXT + "Also=pipewire.socket\n"
    p = install_all(tmp_path, own_unit=unit)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    plan = un.plan_uninstall(ctx)
    own = next(a for a in plan.actions if a.unit == "pipewire-airplay-gui-discover.service")
    assert own.disable is False and own.entries == ("Also=pipewire.socket",)
    assert "nur die Links werden entfernt" in un.format_text(plan)
    un.execute(ctx, plan)
    assert plan.ok, plan.errors
    assert ("disable", "pipewire-airplay-gui-discover.service") not in r.verbs()
    assert ("stop", "pipewire-airplay-gui-discover.service") in r.verbs()
    assert not p["own_wants"].is_symlink() and not p["own_unit"].exists()
    assert_audio_stack_untouched(r)


def test_also_in_dropin_counts(tmp_path: Path) -> None:
    install_all(tmp_path)
    write(
        tmp_path / ".config/systemd/user/raop-music-assistant.service.d/x.conf",
        "[Install]\nAlso=wireplumber.service\n",
    )
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.plan_uninstall(ctx)
    legacy = next(a for a in plan.actions if a.unit == "raop-music-assistant.service")
    assert legacy.disable is False


def test_busy_streaming_blocks_without_force(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    r.pw_dump = pw_dump_text(running_node=MA_NODE)
    before = snapshot(tmp_path)
    plan = un.plan_uninstall(ctx)
    legacy = next(a for a in plan.actions if a.unit == "raop-music-assistant.service")
    assert legacy.streaming == ("raop_sink.music-assistant.lan",)
    assert plan.busy_streaming and "--force" in un.format_text(plan)
    un.execute(ctx, plan)
    assert not plan.ok and "läuft gerade Ton" in plan.errors[0]
    assert snapshot(tmp_path) == before and r.verbs() == []
    assert not P(tmp_path)["backup"].exists()


def test_busy_streaming_detected_again_at_execute(tmp_path: Path) -> None:
    """Zwischen Probelauf und Ausführung beginnt die Wiedergabe → trotzdem kein Eingriff."""
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    plan = un.plan_uninstall(ctx)
    assert not plan.busy_streaming
    r.pw_dump = pw_dump_text(running_node=MA_NODE)
    un.execute(ctx, plan)
    assert not plan.ok and r.verbs() == []


def test_busy_streaming_with_force_and_unknown(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    r.pw_dump = None  # nicht prüfbar, Dienste laufen → wie belegt
    plan = un.plan_uninstall(ctx)
    assert plan.busy_streaming
    assert un.to_json(plan)["actions"][0]["streaming"] is None
    un.execute(ctx, plan)
    assert not plan.ok and r.verbs() == []
    r.pw_dump = pw_dump_text(running_node=MA_NODE)
    plan = un.execute(ctx, un.plan_uninstall(ctx, force=True))
    assert plan.ok, plan.errors
    assert ("stop", "raop-music-assistant.service") in r.verbs()
    assert_audio_stack_untouched(r)


def test_streaming_outputs_by_cgroup_not_name() -> None:
    from pwairplay.state.graph import parse_graph

    graph = parse_graph(json.loads(pw_dump_text(running_node=MA_NODE)))
    proc = FakeProc(dict(CGROUPS))
    assert un.streaming_outputs(graph, proc, "raop-music-assistant.service") == (
        "raop_sink.music-assistant.lan",
    )
    assert un.streaming_outputs(graph, proc, "pipewire-airplay-gui-discover.service") == ()
    assert un.streaming_outputs(graph, FakeProc({}), "raop-music-assistant.service") == ()
    idle = parse_graph(json.loads(pw_dump_text()))
    assert un.streaming_outputs(idle, proc, "raop-music-assistant.service") == ()


def _graph_with_client_props(**props: object) -> object:
    from pwairplay.state.graph import parse_graph

    data = json.loads(pw_dump_text(running_node=MA_NODE))
    for o in data:
        if o.get("type") == "PipeWire:Interface:Client" and o.get("id") == 249:  # Client von Node 203
            o["info"]["props"].update(props)
    return parse_graph(data)


def test_streaming_outputs_prefers_sec_pid() -> None:
    """P-3b, 9: ``pipewire.sec.pid`` (vom Server gesetzt) schlägt die selbst gemeldete ``application.process.id``."""
    proc = FakeProc(dict(CGROUPS))
    unit = "raop-music-assistant.service"
    # Client lügt bei application.process.id, sec.pid stimmt → Zuordnung bleibt richtig.
    g = _graph_with_client_props(**{"application.process.id": 1, "pipewire.sec.pid": MA_PID})
    assert un.streaming_outputs(g, proc, unit) == ("raop_sink.music-assistant.lan",)  # type: ignore[arg-type]
    assert g.client_pid(249) == MA_PID  # type: ignore[attr-defined]
    # sec.pid zeigt auf einen anderen Prozess → nicht unser Dienst, egal was application.process.id sagt.
    g = _graph_with_client_props(**{"application.process.id": MA_PID, "pipewire.sec.pid": 733375})
    assert un.streaming_outputs(g, proc, unit) == ()  # type: ignore[arg-type]
    # Ohne sec.pid: Rückfall auf application.process.id; Unsinn (bool, 0, Text) zählt nicht.
    g = _graph_with_client_props(**{"pipewire.sec.pid": None, "application.process.id": str(MA_PID)})
    assert g.client_pid(249) == MA_PID  # type: ignore[attr-defined]
    g = _graph_with_client_props(**{"pipewire.sec.pid": True, "application.process.id": "x"})
    assert g.client_pid(249) is None  # type: ignore[attr-defined]


def test_symlinked_file_only_link_removed(tmp_path: Path) -> None:
    """Liegt die Datei als Link ins Repo, wird nur der Link entfernt, nie das Repo-Original."""
    repo = tmp_path / "repo"
    write(repo / "raop-discover.conf", (FIX / "raop-discover.conf").read_bytes())
    p = P(tmp_path / "home")
    p["discover"].parent.mkdir(parents=True)
    p["discover"].symlink_to(repo / "raop-discover.conf")
    ctx, _r = make_ctx(tmp_path / "home")
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok
    assert not p["discover"].is_symlink()
    assert (repo / "raop-discover.conf").read_bytes() == (FIX / "raop-discover.conf").read_bytes()
    restore = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir))  # type: ignore[arg-type]
    assert restore.ok
    assert os.readlink(p["discover"]) == str(repo / "raop-discover.conf")


# ---------------------------------------------------------------- Restore


def test_restore_bit_exact(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    before = snapshot(tmp_path)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok and plan.backup_dir is not None
    assert snapshot(tmp_path) != before

    # Probelauf des Restore ändert nichts
    mid = snapshot(tmp_path)
    dry = un.plan_restore(ctx, plan.backup_dir)
    assert snapshot(tmp_path) == mid
    assert "Probelauf" in un.format_text(dry)

    r.calls.clear()
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir))
    assert res.ok, res.errors
    assert snapshot(tmp_path) == before  # Inhalt, Rechte, Symlinks
    v = r.verbs()
    assert ("enable", "raop-music-assistant.service") in v and ("start", "raop-music-assistant.service") in v
    assert v.index(("daemon-reload",)) < v.index(("enable", "raop-music-assistant.service"))
    assert_audio_stack_untouched(r)


def _old_manifest_with_wireplumber(tmp_path: Path) -> tuple[Path, dict[str, Path]]:
    """Sicherung wie von der alten Version (``--restart-pipewire``) mit WirePlumber-Dateien."""
    p = install_all(tmp_path)
    b = un.Backup(p["backup"], "20261205-180826", {"command": "uninstall", "restart_pipewire": True})
    b.add_file(p["discover"], change="remove", category="legacy", reason="legacy_discover_conf")
    b.add_file(p["dn"], change="edit", category="wireplumber", reason="wp_default_nodes")
    b.add_file(p["rs"], change="edit", category="legacy", reason="wp_restore_stream")  # Kategorie gelogen
    b.commit()
    assert b.dir is not None
    p["discover"].unlink()
    write(p["dn"], "[default-nodes]\n")
    write(p["rs"], "[restore-stream]\n")
    return b.dir, p


def test_restore_skips_wireplumber_from_old_manifest(tmp_path: Path) -> None:
    bdir, p = _old_manifest_with_wireplumber(tmp_path)
    ctx, r = make_ctx(tmp_path)
    plan = un.plan_restore(ctx, bdir)
    wp = [a for a in plan.actions if a.category == "wireplumber"]
    assert {(a.kind, a.reason) for a in wp} == {("keep", "wp_runtime_owned")} and len(wp) == 2
    assert "werden übersprungen" in un.format_text(plan)
    un.execute(ctx, plan)
    assert plan.ok, plan.errors
    assert p["discover"].exists()
    assert p["dn"].read_text() == "[default-nodes]\n" and p["rs"].read_text() == "[restore-stream]\n"
    assert_audio_stack_untouched(r)


def test_restore_also_protected_not_enabled(tmp_path: Path) -> None:
    unit = OWN_UNIT_TEXT + "Also=pipewire.socket\n"
    p = install_all(tmp_path, own_unit=unit)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    before = snapshot(tmp_path)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok, plan.errors
    r.calls.clear()
    res = un.plan_restore(ctx, plan.backup_dir)  # type: ignore[arg-type]
    assert ("keep", "also_protected") in {(a.kind, a.reason) for a in res.actions}
    un.execute(ctx, res)
    assert res.ok, res.errors
    assert ("enable", "pipewire-airplay-gui-discover.service") not in r.verbs()
    assert ("enable", "raop-music-assistant.service") in r.verbs()
    assert p["own_wants"].is_symlink()  # Link kommt aus der Sicherung
    assert snapshot(tmp_path) == before
    assert_audio_stack_untouched(r)


# P-3b, 7: Inhalt der Units vor dem Zurückschreiben prüfen
UNSAFE_UNITS = {
    "partof": (OWN_UNIT_TEXT.replace("[Service]", "PartOf=pipewire.service\n[Service]"), "PartOf=pipewire.service"),
    "conflicts": (OWN_UNIT_TEXT.replace("[Service]", "Conflicts=wireplumber.service\n[Service]"),
                  "Conflicts=wireplumber.service"),
    "requisite": (OWN_UNIT_TEXT.replace("[Service]", "Requisite=pipewire-pulse.socket\n[Service]"),
                  "Requisite=pipewire-pulse.socket"),
    "propagates": (OWN_UNIT_TEXT.replace("[Service]", "PropagatesStopTo=pipewire\n[Service]"),
                   "PropagatesStopTo=pipewire"),
    "exec_systemctl": (OWN_UNIT_TEXT.replace("[Install]", "ExecStopPost=/usr/bin/systemctl --user restart "
                                             "wireplumber.service\n[Install]"), "ExecStopPost=…systemctl"),
    "exec_kill": (OWN_UNIT_TEXT.replace("[Install]", "ExecStartPre=-/bin/kill -HUP 1\n[Install]"),
                  "ExecStartPre=…kill"),
    "exec_pwcli": (OWN_UNIT_TEXT.replace("[Install]", "ExecStartPost=pw-cli destroy 29\n[Install]"),
                   "ExecStartPost=…pw-cli"),
    "exec_pactl": (OWN_UNIT_TEXT.replace("[Install]", "ExecReload=pactl exit\n[Install]"), "ExecReload=…pactl"),
    "foreign": ("[Service]\nExecStart=/usr/bin/true\n[Install]\nWantedBy=default.target\n", "not_owned"),
}  # fmt: skip


def test_unit_restore_problems() -> None:
    assert (
        un.unit_restore_problems(
            "raop-music-assistant.service", (FIX / "raop-music-assistant.service").read_bytes()
        )
        == ()
    )
    assert un.unit_restore_problems("pipewire-airplay-gui-discover.service", OWN_UNIT_TEXT.encode()) == ()
    harmless = OWN_UNIT_TEXT.replace("[Service]", "Conflicts=other.service\nPartOf=foo.target\n"
                                     "# PartOf=pipewire.service\n[Service]")  # fmt: skip
    assert un.unit_restore_problems("pipewire-airplay-gui-discover.service", harmless.encode()) == ()
    for text, expected in UNSAFE_UNITS.values():
        problems = un.unit_restore_problems("pipewire-airplay-gui-discover.service", text.encode())
        assert expected in problems, (expected, problems)
    assert un.unit_restore_problems("raop-music-assistant.service", None) == ("not_owned",)
    assert "not_owned" in un.unit_restore_problems("raop-music-assistant.service", OWN_UNIT_TEXT.encode())


@pytest.mark.parametrize("variant", sorted(UNSAFE_UNITS))
def test_restore_unsafe_unit_is_kept_not_enabled_or_started(tmp_path: Path, variant: str) -> None:
    """Manipulierte/fremde Unit in der Sicherung: weder zurückschreiben noch enable/start, Rest normal."""
    text, expected = UNSAFE_UNITS[variant]
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok and plan.backup_dir is not None, plan.errors
    # Sicherung nachträglich verändern (Inhalt + Prüfsumme), wie es ein Angreifer oder Fehler könnte.
    mpath = plan.backup_dir / un.MANIFEST
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    entry = next(e for e in manifest["files"] if e["path"] == str(p["own_unit"]))
    (plan.backup_dir / entry["backup"]).write_bytes(text.encode())
    entry["sha256"] = files.sha256_bytes(text.encode())
    entry["size"] = len(text.encode())
    mpath.write_text(json.dumps(manifest), encoding="utf-8")

    r.calls.clear()
    res = un.plan_restore(ctx, plan.backup_dir)
    kept = [a for a in res.actions if a.kind == "keep" and a.reason == "unit_unsafe"]
    assert {a.path for a in kept} == {p["own_unit"], p["own_wants"]}
    assert all(expected in a.entries for a in kept)
    own = "pipewire-airplay-gui-discover.service"
    assert not [a for a in res.actions if a.unit == own and a.kind in ("enable_unit", "start_unit")]
    assert "greift auf eine Audio-Unit durch" in un.format_text(res)
    un.execute(ctx, res)
    assert res.ok, res.errors
    assert not p["own_unit"].exists() and not p["own_wants"].is_symlink()
    v = r.verbs()
    assert ("enable", own) not in v and ("start", own) not in v
    assert ("enable", "raop-music-assistant.service") in v and ("start", "raop-music-assistant.service") in v
    assert_audio_stack_untouched(r)


def test_restore_unit_only_in_units_list_checks_disk_content(tmp_path: Path) -> None:
    """Steht die Unit nur in ``units`` (Datei nicht gesichert), entscheidet der Inhalt auf der Platte."""
    text, _expected = UNSAFE_UNITS["partof"]
    p = install_all(tmp_path, own_unit=text)
    b = un.Backup(p["backup"], "20261205-200000", {"command": "uninstall"})
    b.add_unit(
        "pipewire-airplay-gui-discover.service", p["own_unit"], {"enabled": "enabled", "active": "active"}
    )
    b.add_unit("raop-music-assistant.service", p["unit"], {"enabled": "enabled", "active": "active"})
    b.commit()
    assert b.dir is not None
    ctx, r = make_ctx(tmp_path)
    res = un.plan_restore(ctx, b.dir)
    kinds = {(a.kind, a.unit) for a in res.actions}
    assert ("keep", "pipewire-airplay-gui-discover.service") in kinds
    assert ("enable_unit", "pipewire-airplay-gui-discover.service") not in kinds
    assert ("start_unit", "pipewire-airplay-gui-discover.service") not in kinds
    assert ("enable_unit", "raop-music-assistant.service") in kinds
    un.execute(ctx, res)
    assert res.ok, res.errors
    assert_audio_stack_untouched(r)


def test_restore_symlinked_unit_checks_link_target(tmp_path: Path) -> None:
    text, expected = UNSAFE_UNITS["exec_systemctl"]
    repo = tmp_path / "repo"
    write(repo / "pipewire-airplay-gui-discover.service", text)
    p = P(tmp_path / "home")
    p["own_unit"].parent.mkdir(parents=True)
    p["own_unit"].symlink_to(repo / "pipewire-airplay-gui-discover.service")
    ctx, r = make_ctx(tmp_path / "home")
    r.enabled["pipewire-airplay-gui-discover.service"] = "enabled"
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok, plan.errors
    res = un.plan_restore(ctx, plan.backup_dir)  # type: ignore[arg-type]
    kept = [a for a in res.actions if a.kind == "keep" and a.reason == "unit_unsafe"]
    assert [a.path for a in kept] == [p["own_unit"]] and expected in kept[0].entries
    assert not [a for a in res.actions if a.kind in ("enable_unit", "start_unit")]


def test_restore_rejects_foreign_paths_and_bad_checksum(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    bdir = plan.backup_dir
    assert bdir is not None
    manifest_path = bdir / "manifest.json"
    good = manifest_path.read_text()

    def bad(change: Callable[[dict[str, object]], None], match: str) -> None:
        m = json.loads(good)
        change(m)
        manifest_path.write_text(json.dumps(m))
        with pytest.raises(un.UninstallError, match=match):
            un.plan_restore(ctx, bdir)

    bad(lambda m: m["files"][0].update(path=str(tmp_path / ".bashrc")), "nicht erlaubt")  # type: ignore[index]
    bad(lambda m: m["files"][0].update(backup="../../../../.bashrc"), "Ungültiger Eintrag")  # type: ignore[index]
    manifest_path.write_text(good)
    (bdir / json.loads(good)["files"][0]["backup"]).write_bytes(b"manipuliert")
    with pytest.raises(un.UninstallError, match="Prüfsumme"):
        un.plan_restore(ctx, bdir)

    with pytest.raises(un.UninstallError, match="Keine gültige Sicherung"):
        un.plan_restore(ctx, tmp_path / "gibtsnicht")


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"mode": "644"}, "Ungültiger Eintrag"),
        ({"mode": True}, "Ungültiger Eintrag"),
        ({"mode": -1}, "Ungültiger Eintrag"),
        ({"mode": 0o1000}, "Ungültiger Eintrag"),
        ({"mode": None}, "Ungültiger Eintrag"),
        ({"link_target": "x"}, "Ungültiger Eintrag"),
        ({"type": "fifo"}, "Ungültiger Eintrag"),
        ({"path": 5}, "Ungültiger Eintrag"),
        ({"sha256": None}, "Ungültiger Eintrag"),
    ],
)
def test_validate_entry_rejects(change: dict[str, object], match: str) -> None:
    entry = {
        "type": "file",
        "path": "/x",
        "backup": "files/001-x",
        "sha256": "0",
        "mode": 0o644,
        "link_target": None,
    }
    entry.update(change)
    with pytest.raises(un.UninstallError, match=match):
        un.validate_entry(entry)


def test_validate_symlink_entry() -> None:
    base = {
        "type": "symlink",
        "path": "/x",
        "backup": "f",
        "sha256": "0",
        "mode": None,
        "link_target": "/ziel",
    }
    assert un.validate_entry(dict(base))
    for change in ({"mode": 0o777}, {"link_target": None}, {"link_target": ""}, {"link_target": 3}):
        with pytest.raises(un.UninstallError):
            un.validate_entry({**base, **change})


def test_restore_rejects_duplicate_paths_and_link_mismatch(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    bdir = plan.backup_dir
    assert bdir is not None
    mp = bdir / "manifest.json"
    good = json.loads(mp.read_text())
    m = json.loads(json.dumps(good))
    m["files"].append(dict(m["files"][0]))
    mp.write_text(json.dumps(m))
    with pytest.raises(un.UninstallError, match="doppelt"):
        un.plan_restore(ctx, bdir)
    m = json.loads(json.dumps(good))
    link = next(e for e in m["files"] if e["type"] == "symlink")
    link["link_target"] = "/etc/passwd"  # Prüfsumme der Nutzlast stimmt, Feld weicht ab
    mp.write_text(json.dumps(m))
    with pytest.raises(un.UninstallError, match="Linkziel"):
        un.plan_restore(ctx, bdir)


def test_restore_mode_zero_bit_exact(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    os.chmod(p["ma_conf"], 0)
    ctx, r = make_ctx(tmp_path)
    states(r)
    b = un.Backup(p["backup"], "t", {"command": "uninstall"})
    os.chmod(p["ma_conf"], 0o600)
    b.add_file(p["ma_conf"], change="remove", category="legacy", reason="legacy_ma_conf")
    b.commit()
    assert b.dir is not None
    m = json.loads((b.dir / "manifest.json").read_text())
    m["files"][0]["mode"] = 0  # Datei hatte keine Rechte
    (b.dir / "manifest.json").write_text(json.dumps(m))
    p["ma_conf"].unlink()
    res = un.execute(ctx, un.plan_restore(ctx, b.dir))
    assert res.ok, res.errors
    assert p["ma_conf"].stat().st_mode & 0o7777 == 0
    os.chmod(p["ma_conf"], 0o600)


def test_restore_backs_up_current_version_first(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    write(p["discover"], "# inzwischen neu geschrieben\n")
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir))  # type: ignore[arg-type]
    assert res.ok and res.backup_dir is not None and res.backup_dir != plan.backup_dir
    m = json.loads((res.backup_dir / "manifest.json").read_text())
    assert [e["path"] for e in m["files"]] == [str(p["discover"])]
    assert (res.backup_dir / m["files"][0]["backup"]).read_text() == "# inzwischen neu geschrieben\n"
    assert "Zurückholen: airplayctl uninstall --restore" in un.format_text(res)


def test_backup_with_undecodable_path_roundtrips(tmp_path: Path) -> None:
    """K-2: Pfade mit ungültigem UTF-8 (surrogateescape) → Manifest ASCII, Ausgabe ohne UnicodeEncodeError."""
    root = tmp_path / "b"
    odd = Path(os.fsdecode(bytes(tmp_path) + b"/kaputt\xff.conf"))
    odd.write_bytes(b"x")
    b = un.Backup(root, "t", {"command": "uninstall"})
    b.add_file(odd, change="remove", category="legacy", reason="x")
    b.commit()
    assert b.dir is not None
    raw = (b.dir / "manifest.json").read_bytes()
    raw.decode("ascii")
    assert json.loads(raw)["files"][0]["path"] == str(odd)
    out = io.StringIO()
    dump_json({"path": str(odd)}, out)
    out.getvalue().encode("utf-8")
    assert json.loads(out.getvalue())["path"] == str(odd)
    safe_text(str(odd)).encode("utf-8")


# ---------------------------------------------------------------- Abbruch


def test_abort_midway_backup_complete_and_restorable(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    before = snapshot(tmp_path)
    r.fail[("systemctl", "--user", "stop", "pipewire-airplay-gui-discover.service")] = 1
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert not plan.ok and plan.errors
    statuses = {(a.kind, a.reason): a.status for a in plan.actions}
    assert statuses[("remove_unit", "legacy_unit")] == "done"
    assert statuses[("remove_unit", "own_unit")] == "failed"
    assert statuses[("remove_file", "legacy_discover_conf")] == "skipped"
    # Sicherung war vor der ersten Änderung vollständig und stellt alles wieder her
    assert plan.backup_dir is not None and (plan.backup_dir / "manifest.json").exists()
    r.fail.clear()
    res = un.execute(ctx, un.plan_restore(ctx, plan.backup_dir))
    assert res.ok, res.errors
    assert snapshot(tmp_path) == before
    assert "FEHLER" in un.format_text(plan)
    assert_audio_stack_untouched(r)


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
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert not plan.ok
    assert snapshot(tmp_path) == before  # nichts geändert
    assert r.verbs() == []  # kein stop/disable
    assert {a.status for a in plan.actions} - {"not_possible"} == {"skipped"}


def test_backup_path_announced_before_first_change(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    seen: list[tuple[Path, int]] = []
    plan = un.plan_uninstall(ctx)
    un.execute(ctx, plan, on_backup=lambda d: seen.append((d, len(r.verbs()))))
    assert seen == [(plan.backup_dir, 0)]
    assert (seen[0][0] / "manifest.json").exists()


def test_cli_prints_backup_path_and_handles_ctrl_c(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r, active=True)
    r.raise_on[("systemctl", "--user", "stop", "pipewire-airplay-gui-discover.service")] = KeyboardInterrupt()
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(["uninstall", "--yes"])
    assert cmd_uninstall(args, out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000) == 130
    assert "Sicherung angelegt: " in err.getvalue()
    text = out.getvalue()
    assert "ABGEBROCHEN" in text and "abgebrochen (Strg+C)" in text
    assert "Zurückholen: airplayctl uninstall --restore " in text
    assert not p["unit"].exists()  # erster Dienst war schon entfernt
    assert p["discover"].exists()  # Rest übersprungen


def test_cli_execute_and_exit_1_on_error(tmp_path: Path) -> None:
    install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    r.fail[("systemctl", "--user", "daemon-reload")] = 1
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(["uninstall", "--yes"])
    assert cmd_uninstall(args, out, err, make_ctx=lambda: ctx, geteuid=lambda: 1000) == 1
    assert "FEHLER" in out.getvalue() and "daemon-reload" in out.getvalue()


def test_cli_restore_requires_yes(tmp_path: Path) -> None:
    p = install_all(tmp_path)
    ctx, r = make_ctx(tmp_path)
    states(r)
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    out = io.StringIO()
    args = build_parser().parse_args(["uninstall", "--restore", str(plan.backup_dir), "--json"])
    assert cmd_uninstall(args, out, io.StringIO(), make_ctx=lambda: ctx, geteuid=lambda: 1000) == 0
    data = json.loads(out.getvalue())
    assert data["command"] == "restore" and data["dry_run"] is True
    assert not p["discover"].exists()
    args = build_parser().parse_args(["uninstall", "--restore", str(plan.backup_dir), "--yes"])
    assert cmd_uninstall(args, io.StringIO(), io.StringIO(), make_ctx=lambda: ctx, geteuid=lambda: 1000) == 0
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
    assert unescape("RAOP\\sto\\sKüche\\\\x") == "RAOP to Küche\\x"
    assert unescape("ALSA\\splug-in\\s\\oaudacity\\c") == "ALSA plug-in [audacity]"
    assert unescape("a\\eb") == "a=b"
    assert unescape("\\q\\") == "\\q\\"  # Unbekanntes und Escape am Ende bleiben


def test_only_newline_splits_lines() -> None:
    """U+2028, U+0085 & Co. sind Inhalt, keine Zeilenenden (GLib trennt nur an \\n)."""
    data = (
        "[restore-stream]\n"
        "Output/Audio:application.name:X Output/Audio:application.name:Y:target=raop_sink.a\n"
        "Output/Audio:application.name:Z\x85:volume=1.0 \n"
    ).encode()
    res = edit_restore_stream(data)
    # Eine logische Zeile mit U+2028 im Schlüssel; ihr Wert beginnt mit raop_sink. → genau ein Eintrag
    assert res.removed == (
        "Output/Audio:application.name:X Output/Audio:application.name:Y:target=raop_sink.a",
    )
    # U+0085/U+2028 am Ende bleiben byte-gleich (kein Leerraum für GLib)
    assert res.data.decode() == "[restore-stream]\nOutput/Audio:application.name:Z\x85:volume=1.0 \n"
    dn = "[default-nodes]\ndefault.configured.audio.sink.0=alsa raop_sink.x\n".encode()
    assert not edit_default_nodes(dn).changed  # Wert beginnt nicht mit raop_sink.
    dn2 = "[default-nodes]\ndefault.configured.audio.sink.0=x\x85\ndefault.configured.audio.sink.1=raop_sink.y\n"
    res2 = edit_default_nodes(dn2.encode())
    assert res2.removed == ("default.configured.audio.sink.1=raop_sink.y",)
    assert res2.data.decode() == "[default-nodes]\ndefault.configured.audio.sink.0=x\x85\n"


# ---------------------------------------------------------------- Alle AirPlay-Ausgänge weg (ADR-0006)

TRAY_UNIT = "pipewire-airplay-gui-tray.service"


def test_uninstall_stops_tray_via_gaction_and_unit(tmp_path: Path) -> None:
    ctx, r = make_ctx(tmp_path)
    r.pw_dump = pw_dump_text(main_discover=False)
    r.tray_bus = True
    r.active[TRAY_UNIT] = "active"
    plan = un.plan_uninstall(ctx)
    tray = next(a for a in plan.actions if a.kind == "stop_tray")
    assert tray.before == {"bus": "yes", "active": "active"}
    assert "Tray beenden" in un.format_text(plan)
    un.execute(ctx, plan)
    assert plan.ok, plan.errors
    calls = [c for c in r.calls if "org.gtk.Actions" in c or c[2:] == ("stop", TRAY_UNIT)]
    assert calls[0][:3] == ("busctl", "--user", "call") and calls[0][-3:] == ("quit", "0", "0")
    assert calls[1] == ("systemctl", "--user", "stop", TRAY_UNIT)
    assert not any(c[0] in ("kill", "pkill", "killall") for c in r.calls)


def test_uninstall_unloads_pulse_modules_only_granted(tmp_path: Path) -> None:
    ctx, r = make_ctx(tmp_path)
    r.pw_dump = pw_dump_text(main_discover=False)
    r.pulse = [(536870913, "module-raop-discover"), (536870914, "module-raop-sink")]
    plan = un.plan_uninstall(ctx)
    unl = [a for a in plan.actions if a.kind == "unload_module"]
    assert [a.entries[:2] for a in unl] == [
        ("module-raop-discover", "index 536870913"),
        ("module-raop-sink", "index 536870914"),
    ]
    assert "Herkunft: unbekannt" in unl[0].entries[2]
    un.execute(ctx, plan)
    assert plan.ok, plan.errors
    assert [c for c in r.calls if c[:2] == ("pactl", "unload-module")] == [
        ("pactl", "unload-module", "536870913"),
        ("pactl", "unload-module", "536870914"),
    ]
    assert r.pulse == []


def test_uninstall_reverifies_module_id_before_destroy(tmp_path: Path) -> None:
    ctx, r = make_ctx(tmp_path)
    r.pw_dump = pw_dump_text(module_perms=["r", "w", "x", "m"])  # System, das Entladen erlaubt
    plan = un.plan_uninstall(ctx)
    disc = next(a for a in plan.actions if a.module_name == "libpipewire-module-raop-discover")
    assert disc.object_id == 29
    data = json.loads(r.pw_dump or "[]")
    for o in data:  # zwischen Probelauf und Ausführung: ID 29 ist jetzt ein anderes Modul
        if o.get("id") == 29:
            o["info"]["name"] = "libpipewire-module-protocol-pulse"
    r.pw_dump = json.dumps(data)
    un.execute(ctx, plan)
    assert not plan.ok and disc.status == "failed" and "nicht mehr" in (disc.error or "")
    assert not any(c[:2] == ("pw-cli", "destroy") for c in r.calls)


def test_uninstall_busy_on_main_raop_output_blocks(tmp_path: Path) -> None:
    ctx, r = make_ctx(tmp_path)
    r.pw_dump = pw_dump_text(running_node=334)  # Ausgang aus raop-discover im Haupt-PipeWire spielt
    plan = un.plan_uninstall(ctx)
    assert plan.busy_streaming
    assert "raop_sink.music.local.172.17.0.1.7331" in un.format_text(plan)
    un.execute(ctx, plan)
    assert not plan.ok and "läuft gerade Ton" in plan.errors[0]
    assert not any(c[0] in ("pw-cli", "wpctl") for c in r.calls)
    plan = un.execute(ctx, un.plan_uninstall(ctx, force=True))
    assert plan.ok, plan.errors
    assert any(c[:2] == ("pw-cli", "destroy") for c in r.calls)


def test_uninstall_user_conf_removed_system_conf_reported(tmp_path: Path) -> None:
    home = tmp_path / "home"
    root = tmp_path / "root"
    user_pulse = home / ".config/pipewire/pipewire-pulse.conf.d/airplay.conf"
    write(user_pulse, "pulse.cmd = [ { cmd = load-module args = module-raop-discover } ]\n")
    user_other = home / ".config/pipewire/pipewire.conf.d/10-rt.conf"
    write(user_other, "context.modules = [ { name = libpipewire-module-rt } ]\n")
    commented = home / ".config/pipewire/pipewire.conf.d/20-alt.conf"
    write(commented, "# { name = libpipewire-module-raop-discover }\n")
    sysfile = root / "etc/pipewire/pipewire.conf.d/raop.conf"
    write(sysfile, "context.modules = [ { name = libpipewire-module-raop-discover } ]\n")
    usrfile = root / "usr/share/pipewire/pipewire.conf"
    write(usrfile, "context.modules = [\n#{ name = libpipewire-module-raop-discover }\n]\n")
    ctx, r = make_ctx(home)
    r.pw_dump = pw_dump_text(main_discover=False)
    r.paprefs = "true"
    plan = un.plan_uninstall(ctx, fs_root=root)
    by = {(a.kind, a.reason): a for a in plan.actions}
    assert by[("remove_file", "user_raop_conf")].path == user_pulse
    assert by[("keep", "system_raop_conf")].path == sysfile
    assert by[("keep", "system_raop_conf")].entries == (f"sudo rm {sysfile}",)
    assert ("keep", "paprefs_raop") in by
    assert not any(a.path in (user_other, commented, usrfile) for a in plan.actions)
    text = un.format_text(plan)
    assert "kommt beim nächsten Start wieder" in text and "sudo" in text
    un.execute(ctx, plan)
    assert plan.ok, plan.errors
    assert not user_pulse.exists() and user_other.exists() and sysfile.exists()
    restore = un.plan_restore(ctx, plan.backup_dir)  # type: ignore[arg-type]
    un.execute(ctx, restore)
    assert restore.ok, restore.errors
    assert user_pulse.exists()


def test_unload_without_effect_is_reported_not_done(tmp_path: Path) -> None:
    """Live 05.12. 20:16: pw-cli destroy lief ohne Fehler, die Module blieben → jetzt „nicht möglich“, kein Exit 1."""
    ctx, r = make_ctx(tmp_path)
    r.pw_dump = pw_dump_text(module_perms=["r", "w", "x", "m"])  # Rechte sehen gut aus …
    r.pulse = [(536870913, "module-raop-discover")]
    r.noop_unload = True  # … aber nichts passiert
    plan = un.execute(ctx, un.plan_uninstall(ctx))
    assert plan.ok, plan.errors
    unl = [a for a in plan.actions if a.kind in ("unload_module", "remove_output")]
    assert unl and {a.status for a in unl} == {"not_possible"}
    text = un.format_text(plan)
    assert "[nicht möglich]" in text and "[erledigt] entladen" not in text and "ACHTUNG" in text
    assert "verschwindet beim nächsten Start" in text


def test_remove_output_reverifies_node(tmp_path: Path) -> None:
    ctx, r = make_ctx(tmp_path)
    plan = un.plan_uninstall(ctx)
    sony = next(a for a in plan.actions if a.kind == "remove_output" and a.object_id == 50)
    data = json.loads(r.pw_dump or "[]")
    for o in data:  # ID 50 ist inzwischen ein anderer Node (z. B. ein Mikrofon)
        if o.get("id") == 50:
            o["info"]["props"]["node.name"] = "alsa_input.x"
            o["info"]["props"]["media.class"] = "Audio/Source"
    r.pw_dump = json.dumps(data)
    un.execute(ctx, plan)
    assert not plan.ok and sony.status == "failed" and "nicht mehr" in (sony.error or "")
    assert ("pw-cli", "destroy", "50") not in r.calls


def test_node_grant_in_guard() -> None:
    from pwairplay.errors import ForbiddenAudioAction
    from pwairplay.system.command import RaopUnloadGrant, guard_argv

    g = RaopUnloadGrant(pw_nodes=frozenset({50}))
    guard_argv(["pw-cli", "destroy", "50"], grant=g)
    for bad in (["pw-cli", "destroy", "51"], ["pw-cli", "destroy", "0"], ["pactl", "unload-module", "50"]):
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(bad, grant=g)
