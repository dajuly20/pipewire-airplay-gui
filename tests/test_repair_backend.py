"""Backend von ``airplayctl repair`` und ``airplayctl restart-pipewire`` (0.1.2, Eilauftrag 06.12.).

Offline: FakeRunner-Ableitung simuliert pw-dump, parec (schreibt die Messdatei), pactl, systemctl; ein Fake-/proc
im ``tmp_path`` simuliert Prozesse. Die GUI-Seite testet ``tests/test_repair.py`` (gui-entwickler).
"""

from __future__ import annotations

import array
import ast
import io
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from pwairplay.cli import build_parser, cmd_emergency, cmd_repair
from pwairplay.control import emergency
from pwairplay.errors import ForbiddenAudioAction, UnexpectedCommand
from pwairplay.services import busy, levels
from pwairplay.services import repair as rp
from pwairplay.system import signals
from pwairplay.system.command import (
    AudioRestartPermit,
    CardProfileGrant,
    CommandResult,
    Grant,
    MicLevelGrant,
    guard_argv,
    validate_argv,
)
from pwairplay.system.context import SystemContext
from pwairplay.system.fake import FakeAvahi, FakeLoop, FakeProc
from pwairplay.system.ops import Op
from pwairplay.system.paths import Paths

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "src" / "pwairplay"
RESPEAKER = "alsa_input.usb-SEEED_ReSpeaker_4_Mic_Array__UAC1.0_-00.mono-fallback"
CARD = "alsa_card.usb-SEEED_ReSpeaker_4_Mic_Array__UAC1.0_-00"
PROFILE = "output:analog-stereo+input:mono-fallback"
INTERNAL = "alsa_input.pci-0000_00_1f.3.analog-stereo"
ICARD = "alsa_card.pci-0000_00_1f.3"
IPROFILE = "output:analog-stereo+input:analog-stereo"
CHROME = "/opt/google/chrome/chrome"
CLAUDE = "/usr/lib/claude-desktop/claude-desktop"
UID = 1000


def samples(values: Sequence[int], n: int) -> bytes:
    return array.array("h", list(values) * n).tobytes()


SILENT_ZERO = samples([0], 16000)  # 1 s digitale Null
VOICE = samples([0, 120, -80], 6000)


def pw_dump(profiles: Mapping[str, str], default: str = RESPEAKER) -> str:
    objs: list[dict[str, Any]] = [
        {"id": 65, "type": "PipeWire:Interface:Device",
         "info": {"props": {"device.name": CARD, "device.bus": "usb"},
                  "params": {"Profile": [{"index": 1, "name": profiles.get(CARD, PROFILE)}]}}},
        {"id": 115, "type": "PipeWire:Interface:Device",
         "info": {"props": {"device.name": ICARD, "device.bus": "pci"},
                  "params": {"Profile": [{"index": 1, "name": profiles.get(ICARD, IPROFILE)}]}}},
        {"id": 174, "type": "PipeWire:Interface:Node",
         "info": {"state": "running", "props": {"node.name": RESPEAKER, "media.class": "Audio/Source",
                                                "device.id": 65, "node.description": "ReSpeaker 4 Mic Array"}}},
        {"id": 92, "type": "PipeWire:Interface:Node",
         "info": {"state": "suspended", "props": {"node.name": INTERNAL, "media.class": "Audio/Source",
                                                  "device.id": 115, "node.description": "Eingebaut"}}},
        {"id": 93, "type": "PipeWire:Interface:Node",
         "info": {"props": {"node.name": INTERNAL + ".monitor", "media.class": "Audio/Source", "device.id": 115}}},
        {"id": 126, "type": "PipeWire:Interface:Node",
         "info": {"props": {"node.name": "bluez_input.x", "media.class": "Audio/Source"}}},
        {"id": 40, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
         "info": {"props": {"metadata.name": "default"}},
         "metadata": [{"subject": 0, "key": "default.audio.source", "type": "Spa:String:JSON",
                       "value": {"name": default}}]},
    ]  # fmt: skip
    return json.dumps(objs)


@dataclass
class Sim:
    """Runner: antwortet wie das System; prüft jedes argv mit validate_argv (inkl. Grant)."""

    #: Was parec je Quelle liefert: Bytes, oder (Bytes, Rückgabewert). Nach einem Profil-Reset: ``after``.
    levels: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    profiles: dict[str, str] = field(default_factory=lambda: {CARD: PROFILE, ICARD: IPROFILE})
    reset_cards: set[str] = field(default_factory=set)
    calls: list[tuple[str, ...]] = field(default_factory=list)
    grants: list[Grant | None] = field(default_factory=list)
    pids: dict[str, int] = field(
        default_factory=lambda: {
            "pipewire.service": 2620,
            "pipewire-pulse.service": 2625,
            "wireplumber.service": 2624,
        }
    )
    active: bool = True
    pactl_ok: bool = True
    restart_rc: int = 0
    on_restart: Callable[[], None] | None = None

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        env: Mapping[str, str] | None = None,
        grant: Grant | None = None,
    ) -> Op[CommandResult]:
        key = validate_argv(argv, grant=grant)
        self.calls.append(key)
        self.grants.append(grant)
        res = self.handle(key)
        if res is None:
            return Op.failed(UnexpectedCommand(" ".join(key)))
        return Op.resolved(res)

    def handle(self, key: tuple[str, ...]) -> CommandResult | None:
        def ok(out: str = "", rc: int = 0, err: str = "") -> CommandResult:
            return CommandResult(key, rc, out, err)

        if key == ("pw-dump",):
            return ok(pw_dump(self.profiles))
        if key[0] == "timeout" and "parec" in key:
            src = key[key.index("-d") + 1]
            table = (
                self.after
                if any(src.startswith(c.replace("alsa_card", "alsa_input")) for c in self.reset_cards)
                else self.levels
            )
            val = table.get(src, VOICE)
            data, rc = val if isinstance(val, tuple) else (val, 124)
            Path(key[-1]).write_bytes(data)
            return ok(rc=rc)
        if key[:2] == ("pactl", "set-card-profile"):
            card, prof = key[2], key[3]
            if prof == "off":
                self.reset_cards.add(card)
            self.profiles[card] = prof
            return ok()
        if key[:2] in (("pactl", "set-default-source"), ("pactl", "set-source-mute")):
            return ok()
        if key == ("pactl", "info"):
            return ok("Server Name: PulseAudio (on PipeWire 1.0.5)\n", 0 if self.pactl_ok else 1)
        if key[:5] == ("systemctl", "--user", "show", "-p", "MainPID"):
            return ok(f"{self.pids.get(key[-1], 0)}\n")
        if key[:3] == ("systemctl", "--user", "is-active"):
            return ok("".join(("active" if self.active else "activating") + "\n" for _u in key[3:]))
        if key == tuple(emergency.restart_argv()):
            if self.on_restart:
                self.on_restart()
            return ok(rc=self.restart_rc, err="" if self.restart_rc == 0 else "Job failed")
        return None

    def pactl_calls(self) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c[0] == "pactl" and c[1] != "info"]


def make_ctx(tmp_path: Path, sim: Sim) -> SystemContext:
    paths = Paths(
        config_dir=tmp_path / "cfg",
        state_dir=tmp_path / "state",
        runtime_dir=tmp_path / "run" / "pipewire-airplay-gui",
    )
    return SystemContext(runner=sim, avahi=FakeAvahi(), loop=FakeLoop(), paths=paths, proc=FakeProc())  # type: ignore[arg-type]


# ---------------------------------------------------------------- Fake-/proc


def add_proc(root: Path, pid: int, exe: str, argv: Sequence[str], start: int, uid: int = UID) -> None:
    d = root / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    fields = ["S", "1", "1", "1", "0", "-1", "0"] + ["0"] * 12 + [str(start)] + ["0"] * 10
    (d / "stat").write_text(f"{pid} (proc name) " + " ".join(fields) + "\n")
    (d / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    exe_link = d / "exe"
    if exe_link.is_symlink():
        exe_link.unlink()
    exe_link.symlink_to(exe)


HELPER = ["--type=utility", "--utility-sub-type=audio.mojom.AudioService", "--lang=de"]


def proc_tree(root: Path) -> Path:
    (root).mkdir(parents=True, exist_ok=True)
    (root / "stat").write_text("cpu 0 0\nbtime 1796500000\n")
    add_proc(root, 2620, "/usr/bin/pipewire", ["/usr/bin/pipewire"], 5000)
    add_proc(root, 2625, "/usr/bin/pipewire-pulse", ["/usr/bin/pipewire-pulse"], 5100)
    add_proc(root, 2624, "/usr/bin/wireplumber", ["/usr/bin/wireplumber"], 5050)
    add_proc(root, 193625, CHROME, [CHROME, *HELPER], 4000)  # älter → beenden
    add_proc(
        root, 192283, CLAUDE + " (deleted)", [CLAUDE, *HELPER], 3000
    )  # älter, Binary aktualisiert → beenden
    add_proc(
        root, 300, CHROME, [CHROME, "--type=renderer", "--utility-sub-type=audio"], 1000
    )  # falsche cmdline
    add_proc(root, 301, CHROME, [CHROME, *HELPER], 1000, uid=1001)  # fremder Benutzer
    add_proc(root, 302, CHROME, [CHROME, *HELPER], 9000)  # jünger als pipewire-pulse
    add_proc(root, 303, "/usr/bin/firefox", ["/usr/bin/firefox", *HELPER], 1000)  # falsches Programm
    add_proc(
        root, 304, "/tmp/chrome", ["/opt/google/chrome/chrome", *HELPER], 1000
    )  # exe passt nicht zur cmdline
    return root


@dataclass
class Killer:
    root: Path
    sent: list[tuple[int, int]] = field(default_factory=list)
    survive: set[int] = field(default_factory=set)

    def __call__(self, pid: int, sig: int) -> None:
        self.sent.append((pid, sig))
        if pid not in self.survive:
            import shutil

            shutil.rmtree(self.root / str(pid))


# ---------------------------------------------------------------- Messung (levels)


@pytest.mark.parametrize(
    ("data", "rc", "early", "state"),
    [
        (b"", 124, False, "no_samples"),  # 1: nach vollem Zeitlimit keine Bytes
        (SILENT_ZERO, 124, False, "zero"),  # 2: ≥ 0,5 s digitale Null
        (VOICE, 124, False, "ok"),  # 3: Pegel da
        (VOICE[:4000], None, True, "ok"),  # früher Abbruch mit Pegel
        (samples([0], 100), 124, False, "unmeasured"),  # zu wenig Daten, alle 0
        (b"", 1, False, "unmeasured"),  # parec-Fehler
        (b"", None, False, "unmeasured"),  # abgebrochen ohne Ergebnis
        (SILENT_ZERO, 1, False, "unmeasured"),  # Null, aber parec-Fehler → nie „tot“
    ],
)
def test_classify(data: bytes, rc: int | None, early: bool, state: str) -> None:
    got, _peak, _why = levels.classify(data, returncode=rc, need_bytes=rp.MIC_NEED_BYTES, early=early)
    assert got == state


def test_measure_waits_for_data_and_stops_early(tmp_path: Path) -> None:
    """Quelle schläft 2,5 s (keine Bytes), dann kommen Daten: kein falsches „tot“, Abbruch sobald 0,5 s Pegel da."""
    loop = FakeLoop()
    path = tmp_path / "pipewire-airplay-gui" / "mic-0-1.raw"
    pending: list[Op[CommandResult]] = []
    cancelled: list[bool] = []

    class Slow:
        def run(
            self, argv: Sequence[str], *, timeout: float, env: Any = None, grant: Any = None
        ) -> Op[CommandResult]:
            validate_argv(argv, grant=grant)
            op: Op[CommandResult] = Op()
            op.set_cancel_handler(lambda: cancelled.append(True))
            pending.append(op)
            loop.call_later(2.5, lambda: path.write_bytes(samples([0, 0, 50], 3000)))
            return op

    ctx = SystemContext(runner=Slow(), avahi=FakeAvahi(), loop=loop, paths=Paths(tmp_path, tmp_path, tmp_path),  # type: ignore[arg-type]
                        proc=FakeProc())  # fmt: skip
    job = levels.LevelJob(
        RESPEAKER, tuple(rp.mic_argv(RESPEAKER, path)), path, MicLevelGrant(RESPEAKER, str(path))
    )
    res = levels.measure(ctx, [job], max_s=5.0, need_bytes=rp.MIC_NEED_BYTES, stop_peak=1e-9)
    assert res[RESPEAKER].state == "ok" and cancelled == [True]
    assert 2.5 <= loop.now() < 3.0
    assert not path.exists()  # Datei sofort gelöscht


# ---------------------------------------------------------------- a) Mikros


def test_dead_mic_profile_off_and_back_then_remeasured(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""}, after={RESPEAKER: VOICE})
    ctx = make_ctx(tmp_path, sim)
    rep = rp.repair(ctx, yes=True, processes=False)
    assert rep.ok and not rep.dry_run
    m = {x.source: x for x in rep.mics}
    assert m[RESPEAKER].before_state == "no_samples" and m[RESPEAKER].action == "reset_profile"
    assert m[RESPEAKER].fixed is True and m[RESPEAKER].after_state == "ok" and m[RESPEAKER].after_peak
    assert m[INTERNAL].action == "none" and m[INTERNAL].fixed is None
    assert INTERNAL + ".monitor" not in m and "bluez_input.x" not in m
    assert sim.pactl_calls() == [
        ("pactl", "set-card-profile", CARD, "off"),
        ("pactl", "set-card-profile", CARD, PROFILE),
        ("pactl", "set-default-source", RESPEAKER),
        ("pactl", "set-source-mute", RESPEAKER, "0"),
    ]
    g = [gr for c, gr in zip(sim.calls, sim.grants, strict=True) if c[:2] == ("pactl", "set-card-profile")]
    assert g == [CardProfileGrant(CARD, frozenset({"off", PROFILE}))] * 2
    assert sim.profiles[CARD] == PROFILE
    assert list(tmp_path.rglob("*.raw")) == []  # kein Mitschnitt bleibt liegen
    data = rep.to_json()
    assert data["command"] == "repair" and data["error"] is None
    assert set(data["mics"][0]) >= {"source", "name", "card", "profile", "before_peak", "after_peak", "action",  # type: ignore[index]
                                    "fixed", "error"}  # fmt: skip


def test_digital_zero_counts_as_dead_but_not_fixed(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: SILENT_ZERO}, after={RESPEAKER: SILENT_ZERO})
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, processes=False)
    m = rep.mics[1] if rep.mics[0].source == INTERNAL else rep.mics[0]
    assert m.before_state == "zero" and m.fixed is False and m.after_state == "zero"
    assert not rep.ok


@pytest.mark.parametrize("val", [(b"", 1), (samples([0], 50), 124), (SILENT_ZERO, 1)])
def test_unmeasurable_never_switches_profile(tmp_path: Path, val: Any) -> None:
    sim = Sim(levels={RESPEAKER: val})
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, processes=False)
    assert sim.pactl_calls() == []
    m = next(x for x in rep.mics if x.source == RESPEAKER)
    assert m.before_state == "unmeasured" and m.action == "none" and m.error
    assert rep.ok


def test_dry_run_measures_but_changes_nothing(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""})
    rep = rp.repair(make_ctx(tmp_path, sim), yes=False, processes=False)
    assert rep.dry_run and rep.ok and rep.needed and sim.pactl_calls() == []
    assert "Profil" in rp.format_text(rep)


def test_card_off_profile_is_skipped(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""}, profiles={CARD: "off", ICARD: IPROFILE})
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, processes=False)
    assert sim.pactl_calls() == [] and next(m for m in rep.mics if m.source == RESPEAKER).action == "skipped"


# ---------------------------------------------------------------- b) Audio-Dienste


def test_only_old_chrome_and_claude_helpers_are_terminated(tmp_path: Path) -> None:
    root = proc_tree(tmp_path / "proc")
    kill = Killer(root)
    sim = Sim()
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, mics=False, proc_root=root, uid=UID, send=kill)
    assert sorted(p for p, _s in kill.sent) == [192283, 193625]
    assert {s for _p, s in kill.sent} == {15}
    assert rep.ok and all(p.ended for p in rep.processes)
    assert {p.app for p in rep.processes} == {"chrome", "claude-desktop"}
    assert rep.processes[0].started and rep.audio_started


def test_dry_run_lists_helpers_without_signal(tmp_path: Path) -> None:
    root = proc_tree(tmp_path / "proc")
    kill = Killer(root)
    rep = rp.repair(make_ctx(tmp_path, Sim()), yes=False, mics=False, proc_root=root, uid=UID, send=kill)
    assert kill.sent == [] and sorted(p.pid for p in rep.processes) == [192283, 193625] and rep.needed


def test_pid_reused_between_check_and_signal_is_not_killed(tmp_path: Path) -> None:
    root = proc_tree(tmp_path / "proc")
    ident = signals.read_identity(193625, root)
    assert ident is not None
    add_proc(root, 193625, CHROME, [CHROME, "--type=renderer"], 9999)  # neue Identität, gleiche PID
    kill = Killer(root)
    with pytest.raises(signals.ProcessChanged):
        signals.terminate(ident, root=root, send=kill)
    assert kill.sent == []


def test_helper_surviving_term_is_reported(tmp_path: Path) -> None:
    root = proc_tree(tmp_path / "proc")
    kill = Killer(root, survive={193625})
    rep = rp.repair(make_ctx(tmp_path, Sim()), yes=True, mics=False, proc_root=root, uid=UID, send=kill)
    chrome = next(p for p in rep.processes if p.pid == 193625)
    assert chrome.ended is False and chrome.error and not rep.ok


def test_unknown_audio_start_kills_nothing(tmp_path: Path) -> None:
    root = proc_tree(tmp_path / "proc")
    kill = Killer(root)
    sim = Sim(pids={})
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, mics=False, proc_root=root, uid=UID, send=kill)
    assert kill.sent == [] and rep.processes == [] and rep.messages


def test_stat_parsing_with_odd_comm() -> None:
    line = "42 (a ) b (c) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 777 0 0"
    assert signals.parse_stat_starttime(line) == 777


# ---------------------------------------------------------------- CLI repair


def run_cli(cmd: Callable[..., int], argv: list[str], ctx: SystemContext) -> tuple[int, str, str]:
    args = build_parser().parse_args(argv)
    out, err = io.StringIO(), io.StringIO()
    rc = cmd(args, out, err, make_ctx=lambda: ctx)
    return rc, out.getvalue(), err.getvalue()


def test_cli_repair_json_dry_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signals, "PROC", tmp_path / "noproc")
    sim = Sim(levels={RESPEAKER: b""})
    ctx = make_ctx(tmp_path, sim)
    rc, out, _err = run_cli(cmd_repair, ["repair", "--json"], ctx)
    data = json.loads(out)
    assert rc == 0 and data["dry_run"] and data["needed"] and sim.pactl_calls() == []
    assert {"command", "ok", "dry_run", "mics", "processes", "messages", "error"} <= set(data)


def test_cli_repair_pipewire_unavailable(tmp_path: Path) -> None:
    sim = Sim()
    sim.handle = lambda key: CommandResult(key, 1, "", "kein PipeWire") if key == ("pw-dump",) else None  # type: ignore[method-assign]
    rc, out, _err = run_cli(cmd_repair, ["repair", "--json"], make_ctx(tmp_path, sim))
    assert rc == 3 and json.loads(out)["error"]["code"] == "pipewire_unavailable"


# ---------------------------------------------------------------- Teil 2: restart-pipewire


def test_restart_without_yes_only_warns(tmp_path: Path) -> None:
    sim = Sim()
    rc, out, _err = run_cli(cmd_emergency, ["restart-pipewire", "--json"], make_ctx(tmp_path, sim))
    data = json.loads(out)
    assert rc == 1 and data["dry_run"] and not data["restarted"] and data["repair"] is None
    assert data["pids_before"] == {
        "pipewire.service": 2620,
        "pipewire-pulse.service": 2625,
        "wireplumber.service": 2624,
    }
    assert all(c[:3] != ("systemctl", "--user", "restart") for c in sim.calls)
    rc, out, _err = run_cli(cmd_emergency, ["restart-pipewire"], make_ctx(tmp_path, sim))
    assert rc == 1 and "WARNUNG" in out and "--yes" in out


def test_restart_with_yes_uses_permit_then_repairs(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""}, after={RESPEAKER: VOICE})
    sim.active = False

    def restarted() -> None:
        sim.pids = {"pipewire.service": 9001, "pipewire-pulse.service": 9002, "wireplumber.service": 9003}
        sim.active = True

    sim.on_restart = restarted
    ctx = make_ctx(tmp_path, sim)
    rep = emergency.restart_audio_stack(
        ctx, yes=True, repair=lambda c: rp.repair(c, yes=True, processes=False)
    )
    assert rep.restarted and rep.ready and rep.ok
    i = sim.calls.index(tuple(emergency.restart_argv()))
    assert isinstance(sim.grants[i], AudioRestartPermit)
    assert sim.calls[i] == ("systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service",
                            "wireplumber.service")  # fmt: skip
    data = rep.to_json()
    assert data["pids_before"]["pipewire.service"] == 2620 and data["pids_after"]["pipewire.service"] == 9001  # type: ignore[index]
    assert data["repair"]["mics"] and data["repair"]["dry_run"] is False  # type: ignore[index]
    assert ("pactl", "set-card-profile", CARD, "off") in sim.calls


def test_restart_not_ready_reports_error(tmp_path: Path) -> None:
    sim = Sim(pactl_ok=False)
    ctx = make_ctx(tmp_path, sim)
    called: list[bool] = []
    rep = emergency.restart_audio_stack(ctx, yes=True, repair=lambda c: called.append(True))  # type: ignore[arg-type, func-returns-value]
    assert rep.restarted and not rep.ready and not rep.ok and rep.error and rep.error[0] == "not_ready"
    assert called == [] and ctx.loop.now() >= emergency.READY_TIMEOUT_S


def test_restart_failure(tmp_path: Path) -> None:
    sim = Sim(restart_rc=1)
    rep = emergency.restart_audio_stack(make_ctx(tmp_path, sim), yes=True)
    assert not rep.restarted and rep.error and rep.error[0] == "restart_failed"


# ---------------------------------------------------------------- guard-Tabellen


MIC_PATH = "/run/user/1000/pipewire-airplay-gui/mic-0-4242.raw"


def test_mic_grant_exact_form() -> None:
    g = MicLevelGrant(RESPEAKER, MIC_PATH)
    argv = rp.mic_argv(RESPEAKER, Path(MIC_PATH))
    guard_argv(argv, grant=g)
    with pytest.raises(ForbiddenAudioAction):
        guard_argv(argv)  # ohne Grant: Mikro nie
    bad = [
        rp.mic_argv(INTERNAL, Path(MIC_PATH)),  # andere Quelle
        rp.mic_argv(RESPEAKER, Path("/run/user/1000/pipewire-airplay-gui/mic-1-4242.raw")),  # andere Datei
        [*argv[:-1], "--file-format=wav", MIC_PATH],
        [a.replace("--channels=1", "--channels=2") for a in argv],
    ]
    for a in bad:
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(a, grant=g)
    for g2 in (MicLevelGrant(RESPEAKER + ".monitor", MIC_PATH), MicLevelGrant(RESPEAKER, "/home/julian/.bashrc"),
               MicLevelGrant("bluez_input.x", MIC_PATH),
               MicLevelGrant(RESPEAKER, "/run/user/1000/pipewire-airplay-gui/../mic-0-1.raw")):  # fmt: skip
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(["parec", "-d", g2.source, "--raw", "--format=s16le", "--channels=1", "--rate=16000",
                        "--latency-msec=50", g2.path], grant=g2)  # fmt: skip


def test_card_profile_grant_only_that_card_and_profiles() -> None:
    g = CardProfileGrant(CARD, frozenset({"off", PROFILE}))
    guard_argv(["pactl", "set-card-profile", CARD, "off"], grant=g)
    guard_argv(["pactl", "set-card-profile", CARD, PROFILE], grant=g)
    for argv, grant in [
        (["pactl", "set-card-profile", CARD, "off"], None),  # ohne Grant gesperrt
        (["pactl", "set-card-profile", ICARD, "off"], g),
        (["pactl", "set-card-profile", CARD, "pro-audio"], g),
        (["pactl", "set-card-profile", CARD, "off", "x"], g),
        (["pactl", "unload-module", "42"], g),
        (["pactl", "exit"], g),
        (["pw-cli", "destroy", "65"], g),
    ]:
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv, grant=grant)


def test_other_grants_do_not_open_restart() -> None:
    for g in (MicLevelGrant(RESPEAKER, MIC_PATH), CardProfileGrant(CARD, frozenset({"off"}))):
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(emergency.restart_argv(), grant=g)
    with pytest.raises(ForbiddenAudioAction):
        guard_argv(["pactl", "set-card-profile", CARD, "off"], grant=AudioRestartPermit("x"))
    validate_argv(emergency.restart_argv(), grant=AudioRestartPermit("x"))


# ---------------------------------------------------------------- statisch


def _src_files() -> list[Path]:
    return sorted(PKG.rglob("*.py"))


def _creators(name: str) -> list[str]:
    pat = re.compile(rf"\b{name}\s*\(")
    return sorted(str(p.relative_to(PKG)) for p in _src_files() if pat.search(p.read_text(encoding="utf-8")) and
                  p.name != "command.py")  # fmt: skip


def test_mic_and_card_grants_created_only_in_repair() -> None:
    assert _creators("MicLevelGrant") == ["services/repair.py"]
    assert _creators("CardProfileGrant") == ["services/repair.py"]


def test_permit_created_only_in_emergency() -> None:
    assert _creators("AudioRestartPermit") == ["control/emergency.py"]


def test_emergency_only_reachable_from_cli() -> None:
    """Ausführen (restart_audio_stack/cmd) nur über die CLI; andere dürfen höchstens den Befehlsnamen COMMAND
    importieren (die GUI startet ``airplayctl restart-pipewire --yes`` als Prozess nach ihrer Rückfrage)."""
    runners: list[str] = []
    for p in _src_files():
        if p.name == "emergency.py":
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        rel = str(p.relative_to(PKG))
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and (n.module or "").endswith("emergency"):
                assert {a.name for a in n.names} <= {"COMMAND"}, rel
            if (
                isinstance(n, ast.Attribute)
                and n.attr in ("restart_audio_stack", "cmd", "add_parser")
                and (isinstance(n.value, ast.Name) and n.value.id == "emergency")
            ):
                runners.append(rel)
    assert sorted(set(runners)) == ["cli/__init__.py"]
    for rel in ("services/apply.py", "services/install.py", "services/uninstall.py", "services/ensure.py",
                "services/repair.py", "monitor/tray.py"):  # fmt: skip
        assert "emergency" not in (PKG / rel).read_text(encoding="utf-8"), rel


def test_signals_terminate_called_only_from_repair() -> None:
    users = sorted(
        str(p.relative_to(PKG))
        for p in _src_files()
        if p.name != "signals.py" and re.search(r"\bterminate\(", p.read_text(encoding="utf-8"))
        and "signals" in p.read_text(encoding="utf-8")
    )  # fmt: skip
    assert users == ["services/repair.py"]


def test_os_kill_only_in_signals() -> None:
    found = [
        str(p.relative_to(PKG))
        for p in _src_files()
        if re.search(r"\bos\.kill\b|from os import[^\n]*\bkill\b", p.read_text(encoding="utf-8"))
    ]
    assert found == ["system/signals.py"]


def test_busy_too_few_bytes_is_unmeasured(tmp_path: Path) -> None:
    sim = Sim()

    def handle(key: tuple[str, ...]) -> CommandResult | None:
        if key[0] == "timeout":
            Path(key[-1]).write_bytes(samples([0, 0], 10))  # Quelle hat noch kaum geliefert
            return CommandResult(key, 124, "", "")
        return None

    sim.handle = handle  # type: ignore[method-assign]
    ctx = make_ctx(tmp_path, sim)
    assert busy.measure_peak(ctx, "airplay.x", 7) is None
    sim.handle = lambda key: (
        Path(key[-1]).write_bytes(samples([0, 0], 4000)),
        CommandResult(key, 124, "", ""),
    )[1]  # type: ignore[method-assign]
    assert busy.measure_peak(ctx, "airplay.x", 7) == 0.0


# ---------------------------------------------------------------- Folge-Review (0.1.2)


def test_connected_helper_is_not_terminated(tmp_path: Path) -> None:
    """Socket-Aktivierung: Helfer startet Millisekunden vor pipewire-pulse, ist aber verbunden → bleibt."""
    root = proc_tree(tmp_path / "proc")
    add_proc(root, 193625, CHROME, [CHROME, *HELPER], 5099)  # 1 Takt vor pipewire-pulse
    kill = Killer(root)
    sim = Sim()
    orig = sim.handle
    client = {"id": 80, "type": "PipeWire:Interface:Client",
              "info": {"props": {"application.process.id": 193625, "pipewire.sec.pid": 2625}}}  # fmt: skip

    def handle(key: tuple[str, ...]) -> CommandResult | None:
        if key == ("pw-dump",):
            return CommandResult(key, 0, json.dumps([*json.loads(pw_dump(sim.profiles)), client]), "")
        return orig(key)

    sim.handle = handle  # type: ignore[method-assign]
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, mics=False, proc_root=root, uid=UID, send=kill)
    assert [p for p, _s in kill.sent] == [192283]  # nur der unverbundene Claude-Helfer
    assert 193625 not in {p.pid for p in rep.processes}


def test_no_pw_dump_kills_nothing(tmp_path: Path) -> None:
    root = proc_tree(tmp_path / "proc")
    kill = Killer(root)
    sim = Sim()
    orig = sim.handle
    sim.handle = lambda key: CommandResult(key, 1, "", "x") if key == ("pw-dump",) else orig(key)  # type: ignore[method-assign]
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, mics=False, proc_root=root, uid=UID, send=kill)
    assert kill.sent == [] and rep.messages


def test_restore_fails_twice_gives_copyable_command(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""})
    orig = sim.handle

    def handle(key: tuple[str, ...]) -> CommandResult | None:
        if key == ("pactl", "set-card-profile", CARD, PROFILE):
            return CommandResult(key, 1, "", "Failure: No such entity")
        return orig(key)

    sim.handle = handle  # type: ignore[method-assign]
    rep = rp.repair(make_ctx(tmp_path, sim), yes=True, processes=False)
    m = next(x for x in rep.mics if x.source == RESPEAKER)
    assert m.fixed is False and m.error and f"pactl set-card-profile {CARD} {PROFILE}" in m.error
    assert sim.pactl_calls().count(("pactl", "set-card-profile", CARD, PROFILE)) == 2


def test_profile_restored_even_on_interrupt(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""})
    ctx = make_ctx(tmp_path, sim)
    calls = {"n": 0}
    orig_sleep = rp.sleep

    def boom(c: SystemContext, s: float) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyboardInterrupt
        orig_sleep(c, s)

    import pwairplay.services.repair as mod

    mod.sleep = boom  # type: ignore[assignment]
    try:
        with pytest.raises(KeyboardInterrupt):
            rp.repair(ctx, yes=True, processes=False)
    finally:
        mod.sleep = orig_sleep  # type: ignore[assignment]
    assert sim.pactl_calls()[-1] == ("pactl", "set-card-profile", CARD, PROFILE)
    assert sim.profiles[CARD] == PROFILE


def test_sigint_is_deferred_while_card_is_off(tmp_path: Path) -> None:
    import signal as sg

    sim = Sim(levels={RESPEAKER: b""}, after={RESPEAKER: VOICE})
    orig = sim.handle

    def handle(key: tuple[str, ...]) -> CommandResult | None:
        if key == ("pactl", "set-card-profile", CARD, "off"):
            sg.raise_signal(sg.SIGINT)  # Strg+C genau im Fenster
        return orig(key)

    sim.handle = handle  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        rp.repair(make_ctx(tmp_path, sim), yes=True, processes=False)
    assert sim.pactl_calls()[:2] == [("pactl", "set-card-profile", CARD, "off"),
                                     ("pactl", "set-card-profile", CARD, PROFILE)]  # fmt: skip
    assert sg.getsignal(sg.SIGINT) is sg.default_int_handler


def test_plan_mentions_output_on_same_card(tmp_path: Path) -> None:
    sim = Sim(levels={RESPEAKER: b""})
    orig = sim.handle
    sink = {"id": 175, "type": "PipeWire:Interface:Node",
            "info": {"props": {"node.name": "alsa_output.usb-SEEED", "media.class": "Audio/Sink", "device.id": 65}}}  # fmt: skip

    def handle(key: tuple[str, ...]) -> CommandResult | None:
        if key == ("pw-dump",):
            return CommandResult(key, 0, json.dumps([*json.loads(pw_dump(sim.profiles)), sink]), "")
        return orig(key)

    sim.handle = handle  # type: ignore[method-assign]
    rep = rp.repair(make_ctx(tmp_path, sim), yes=False, processes=False)
    m = next(x for x in rep.mics if x.source == RESPEAKER)
    assert m.card_has_output and "setzt kurz aus" in rp.format_text(rep)
    assert next(x for x in rep.mics if x.source == INTERNAL).card_has_output is False


def test_cleanup_stale_measure_files(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    d = tmp_path / "run"
    d.mkdir()
    for name in ("mic-0-999999.raw", "level-3-999999.raw", "mic-0-4242.raw", "andere.raw", "mic-x-1.raw"):
        (d / name).write_bytes(b"x")
    assert levels.cleanup_stale(d, proc) == 2
    assert sorted(p.name for p in d.iterdir()) == ["andere.raw", "mic-0-4242.raw", "mic-x-1.raw"]


def test_terminate_via_pidfd_on_own_child() -> None:
    """Echter Kindprozess des Tests (sleep): pidfd-Weg mit Identitätsprüfung, danach ist er beendet."""
    import subprocess

    if not hasattr(os, "pidfd_open"):
        pytest.skip("kein pidfd")
    child = subprocess.Popen(["sleep", "30"])
    try:
        ident = None
        for _ in range(100):
            ident = signals.read_identity(child.pid)
            if ident is not None and ident.argv[:1] == ("sleep",):
                break
        assert ident is not None
        signals.terminate(ident)
        assert child.wait(timeout=5) == -15
        signals.terminate(ident)  # Prozess weg: zählt als erledigt, kein Signal an eine fremde PID
    finally:
        if child.poll() is None:
            child.kill()


def _add_proc_raw(root: Path, pid: int, exe: str, cmdline: bytes, start: int, uid: int = UID) -> None:
    add_proc(root, pid, exe, ["x"], start, uid)
    (root / str(pid) / "cmdline").write_bytes(cmdline)


def test_s3_9_single_string_cmdline_is_detected(tmp_path: Path) -> None:
    """Julian live 13.12.: Chrome/Electron überschreiben den Prozesstitel, die ganze Befehlszeile steht als ein
    Eintrag (ohne NUL-Trennung, mit Leerzeichen) in /proc/<pid>/cmdline. Vorher wurde so kein Audio-Dienst
    erkannt (Mikro der Claude-App tot, Chrome spielte ins Leere)."""
    root = tmp_path / "proc"
    root.mkdir()
    (root / "stat").write_text("cpu 0 0\nbtime 1796500000\n")
    one = (CLAUDE + " " + " ".join(HELPER) + " --enable-features=A,B").encode()
    _add_proc_raw(root, 10873, CLAUDE, one, 3000)  # Electron, ein String ohne NUL am Ende
    _add_proc_raw(root, 14479, CHROME, (CHROME + " " + " ".join(HELPER)).encode() + b"\0", 3000)  # mit NUL
    _add_proc_raw(root, 500, CHROME, (CHROME + " --type=renderer --utility-sub-type=audio").encode(), 3000)
    _add_proc_raw(root, 501, "/usr/bin/firefox", ("/usr/bin/firefox " + " ".join(HELPER)).encode(), 3000)
    found = sorted(i.pid for i in rp.stale_helpers(root, 5000, UID))
    assert found == [10873, 14479]


def test_s3_9_helper_args_only_splits_single_entry() -> None:
    assert rp.helper_args(("/a b/c", "--type=utility")) == ("/a b/c", "--type=utility")
    assert rp.helper_args(("/x --type=utility  --y",)) == ("/x", "--type=utility", "--y")
    assert rp.helper_args(("/x",)) == ("/x",)
    assert rp.helper_args(()) == ()
