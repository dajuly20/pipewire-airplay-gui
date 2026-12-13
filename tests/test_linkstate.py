"""S3-11 Zombie-Ausgänge: RTSP-Verbindung je eigenem Ausgang aus /proc des Suchdienstes, ``status`` (Feld ``link``,
Hinweis) und ``airplayctl reconnect``. Nur Fake-/proc (tmp_path), FakeRunner und FakeLoop – nichts am echten System.

Adressen nur aus 192.0.2.0/24 und 2001:db8::/32 (Dokumentationsnetze), keine echten Geräte-Daten.
"""

from __future__ import annotations

import io
import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from pwairplay.cli import build_parser, cmd_reconnect, cmd_status, format_reconnect
from pwairplay.model import (
    AddressInfo,
    AddressSource,
    AddressState,
    DiscoverStatus,
    Found,
    Label,
    Output,
    OutputOwner,
    OutputState,
    Reachability,
    StatusReport,
    Target,
    TargetId,
)
from pwairplay.services import linkstate as ls
from pwairplay.services.discover import Candidate, plan_rules, render_conf, show_argv
from pwairplay.state import to_json
from pwairplay.system.command import CommandResult
from pwairplay.system.context import SystemContext
from pwairplay.system.fake import FakeAvahi, FakeLoop, FakeProc, FakeRunner, fake_paths
from support.fixture_ctx import SYNTHETIC, fixture_ctx

PID = 4242
ONKYO_IP = "192.0.2.10"
OTHER_IP = "192.0.2.20"
DIRECT_PORT = 60000  # Direktziel des Geräts
MA_PORT = 7331  # Music-Assistant-Ziel: gleiche IP, anderer Port


def hex4(ip: str) -> str:
    """IPv4 wie in /proc/net/tcp auf x86 (32-Bit-Wort little-endian)."""
    return bytes(int(x) for x in ip.split("."))[::-1].hex().upper()


def hex6(ip: str) -> str:
    import ipaddress

    raw = ipaddress.IPv6Address(ip).packed
    return "".join(raw[i : i + 4][::-1].hex().upper() for i in range(0, 16, 4))


HEAD4 = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def line4(sl: int, local: str, lport: int, remote: str, rport: int, st: str, inode: int) -> str:
    """Zeile im Format des Kernels (echte Spaltenfolge, Werte Platzhalter)."""
    return (
        f"  {sl:2d}: {hex4(local)}:{lport:04X} {hex4(remote)}:{rport:04X} {st} 00000000:00000000 00:00000000 "
        f"00000000  1000        0 {inode} 1 0000000000000000 20 4 30 10 -1\n"
    )


def line6(sl: int, local: str, lport: int, remote: str, rport: int, st: str, inode: int) -> str:
    return (
        f"  {sl:2d}: {hex6(local)}:{lport:04X} {hex6(remote)}:{rport:04X} {st} 00000000:00000000 00:00000000 "
        f"00000000  1000        0 {inode} 1 0000000000000000 20 4 30 10 -1\n"
    )


def fake_proc(
    root: Path,
    pid: int,
    *,
    tcp: str = "",
    tcp6: str | None = "",
    inodes: tuple[int, ...] = (),
    conf: Path | None = None,
    starttime: int = 123456,
) -> Path:
    base = root / str(pid)
    (base / "net").mkdir(parents=True, exist_ok=True)
    write_stat(root, pid, starttime)
    (base / "net" / "tcp").write_text(HEAD4 + tcp, encoding="ascii")
    if tcp6 is not None:
        (base / "net" / "tcp6").write_text(HEAD4 + tcp6, encoding="ascii")
    fd = base / "fd"
    fd.mkdir(exist_ok=True)
    for i, ino in enumerate((*inodes, 0)):
        target = f"socket:[{ino}]" if ino else "/dev/null"
        link = fd / str(10 + i)
        if link.is_symlink():
            link.unlink()
        os.symlink(target, link)
    if conf is not None:
        (base / "cmdline").write_bytes(b"/usr/bin/pipewire\0-c\0" + str(conf).encode() + b"\0")
    return root


def write_stat(root: Path, pid: int, starttime: int) -> None:
    """/proc/<pid>/stat mit Startzeit in Feld 22 (Programmname mit Leerzeichen wie beim Kernel möglich)."""
    rest = ["S"] + ["0"] * 18 + [str(starttime)] + ["0"] * 10
    (root / str(pid)).mkdir(parents=True, exist_ok=True)
    (root / str(pid) / "stat").write_text(f"{pid} (pipewire x) " + " ".join(rest) + "\n", encoding="ascii")


# ---------------------------------------------------------------- Parser


def test_parse_proc_net_tcp_ipv4_little_endian() -> None:
    text = HEAD4 + line4(0, "192.0.2.1", 0xEA84, ONKYO_IP, 5000, "01", 530822)
    text += line4(1, "0.0.0.0", 4713, "0.0.0.0", 0, "0A", 111)
    conns = ls.parse_proc_net_tcp(text, byteorder="little")
    assert conns[0] == ls.TcpConn(("192.0.2.1", 0xEA84), (ONKYO_IP, 5000), 1, 530822)
    assert conns[0].established and not conns[1].established  # 0A = LISTEN
    # echte Kernelzeile (Muster), Adresse ersetzt: 0A0200C0 = 192.0.2.10 little-endian, 1388 = 5000
    raw = "   3: 010200C0:EA84 0A0200C0:1388 01 00000000:00000000 00:00000000 00000000  1000        0 530822 1 0 20 4"
    assert ls.parse_proc_net_tcp(raw)[0].remote == (ONKYO_IP, 5000)


def test_parse_proc_net_tcp_big_endian_and_garbage() -> None:
    raw = "   0: C0000201:0050 C000020A:1388 01 0:0 0:0 0 0 0 77\nkaputt\n   x: 1:2 3:4 01 a b c d e 9\n"
    conns = ls.parse_proc_net_tcp(raw, byteorder="big")
    assert [(c.remote, c.inode) for c in conns] == [((ONKYO_IP, 5000), 77)]


def test_parse_proc_net_tcp6_mapped_and_native() -> None:
    text = HEAD4 + line6(0, "::ffff:192.0.2.1", 40000, "::ffff:" + ONKYO_IP, 7000, "01", 5)
    text += line6(1, "2001:db8::1", 40001, "2001:db8::10", 7000, "01", 6)
    conns = ls.parse_proc_net_tcp(text, byteorder="little")
    assert [c.remote for c in conns] == [(ONKYO_IP, 7000), ("2001:db8::10", 7000)]


def test_established_remotes_only_own_sockets(tmp_path: Path) -> None:
    tcp = line4(0, "192.0.2.1", 50001, ONKYO_IP, DIRECT_PORT, "01", 100)
    tcp += line4(1, "192.0.2.1", 50002, ONKYO_IP, MA_PORT, "01", 999)  # Socket eines anderen Prozesses
    tcp += line4(2, "192.0.2.1", 50003, OTHER_IP, 7000, "06", 101)  # TIME_WAIT
    root = fake_proc(tmp_path, PID, tcp=tcp, tcp6=None, inodes=(100, 101))
    assert ls.established_remotes(PID, root) == frozenset({(ONKYO_IP, DIRECT_PORT)})
    assert ls.established_remotes(PID + 1, root) is None  # /proc/<pid> fehlt
    assert ls.established_remotes(None, root) is None


# ---------------------------------------------------------------- Abgleich je Ausgang


def onkyo_conf(tmp_path: Path) -> Path:
    cands = [
        Candidate(TargetId("onkyo"), "Onkyo", "Onkyo", "onkyo.local", DIRECT_PORT, ONKYO_IP),
        Candidate(TargetId("onkyo-ma"), "Onkyo (MA)", "Onkyo (MA)", "music.local", MA_PORT, ONKYO_IP),
        Candidate(TargetId("kueche"), "Küche", "Küche", "pi.local", 7000, OTHER_IP),
    ]
    p = tmp_path / "discover.conf"
    p.write_text(render_conf(plan_rules(cands)), encoding="utf-8")
    return p


def test_parse_rule_ips_from_rendered_conf(tmp_path: Path) -> None:
    conf = onkyo_conf(tmp_path)
    assert ls.parse_rule_ips(conf.read_text(encoding="utf-8")) == {
        "airplay.onkyo": ONKYO_IP,
        "airplay.onkyo-ma": ONKYO_IP,
        "airplay.kueche": OTHER_IP,
    }
    root = fake_proc(tmp_path / "proc", PID, conf=conf)
    assert ls.config_path_of(PID, root) == conf
    assert ls.rule_ips_of(PID, root)["airplay.kueche"] == OTHER_IP
    assert ls.rule_ips_of(PID + 1, root) == {}


def test_same_ip_other_port_is_not_connected() -> None:
    rule_ips = {"airplay.onkyo": ONKYO_IP, "airplay.onkyo-ma": ONKYO_IP}
    ports = {"onkyo": DIRECT_PORT, "onkyo-ma": MA_PORT}
    remotes = frozenset({(ONKYO_IP, MA_PORT)})  # nur die MA-Sitzung steht
    direct = ls.endpoints_for("airplay.onkyo", rule_ips=rule_ips, ports=ports)
    ma = ls.endpoints_for("airplay.onkyo-ma", rule_ips=rule_ips, ports=ports)
    # Die MA-Verbindung gehört dem anderen eigenen Ausgang mit derselben IP → Direktziel nicht verbunden.
    assert ls.link_state(direct, remotes, ma) == ls.NOT_CONNECTED
    assert ls.link_state(ma, remotes, direct) == ls.CONNECTED
    # Review B1: ohne anderen Anspruch zählt jede Verbindung zur Ziel-IP (Port veraltet) als verbunden …
    assert ls.link_state(direct, remotes) == ls.CONNECTED
    # … eine Verbindung zu einer anderen IP aber nie.
    assert ls.link_state(direct, frozenset({(OTHER_IP, DIRECT_PORT)})) == ls.NOT_CONNECTED
    # Port unbekannt / /proc nicht lesbar → unknown
    assert ls.link_state(ls.endpoints_for("airplay.x", rule_ips=rule_ips, ports=ports), remotes) == ls.UNKNOWN
    assert ls.link_state(ma, None) == ls.UNKNOWN
    # Auffangregel: IP und Port aus dem Namen; Adresse aus dem Bericht ergänzt die Regel-IP
    fb = ls.endpoints_for(f"raop_sink.music.local.{ONKYO_IP}.{MA_PORT}", rule_ips={}, ports={})
    assert fb == frozenset({(ONKYO_IP, MA_PORT)})
    extra = ls.endpoints_for(
        "airplay.onkyo", rule_ips={}, ports=ports, extra_ips={"onkyo": ["::ffff:" + ONKYO_IP]}
    )
    assert extra == frozenset({(ONKYO_IP, DIRECT_PORT)})
    assert ls.is_zombie("running", ls.NOT_CONNECTED)
    assert not ls.is_zombie("idle", ls.NOT_CONNECTED) and not ls.is_zombie("running", ls.UNKNOWN)


def _out(nid: int, name: str, pw_state: str, pid: int | None) -> Output:
    return Output(nid, name, name, OutputState.STREAMING, pw_state, OutputOwner.OWN, pid, 0.3, False, False)


def _target(tid: str, port: int, outs: tuple[Output, ...], ip: str = ONKYO_IP) -> Target:
    info = AddressInfo((ip,), {}, ip, AddressSource.ANNOUNCED, AddressState.OK)
    return Target(
        TargetId(tid), tid, tid, "x.local", port, Found.FOUND, False, False, info, Reachability.UNKNOWN,
        outs, (), Label.STREAMING,
    )  # fmt: skip


def small_report() -> StatusReport:
    targets = (
        _target("onkyo", DIRECT_PORT, (_out(1, "airplay.onkyo", "running", PID),)),
        _target("onkyo-ma", MA_PORT, (_out(2, "airplay.onkyo-ma", "running", PID),)),
        _target("fremd", 7000, (_out(3, "airplay.fremd", "running", PID + 1),)),
    )
    discover = DiscoverStatus("systemd", True, PID, "/x", True, None, False, ())
    return StatusReport(1, datetime(2026, 12, 13, tzinfo=timezone.utc), "h", "1.0.5", discover, targets, ())


def test_annotate_and_status_json_field() -> None:
    lctx = ls.LinkContext(PID, frozenset({(ONKYO_IP, MA_PORT)}), {})
    rep = ls.annotate(small_report(), lctx)
    links = {o.node_name: o.link for t in rep.targets for o in t.outputs}
    assert links == {
        "airplay.onkyo": ls.NOT_CONNECTED,  # gleiche IP, anderer Port
        "airplay.onkyo-ma": ls.CONNECTED,
        "airplay.fremd": ls.UNKNOWN,  # gehört nicht dem Suchdienst-Prozess
    }
    data = to_json(rep)
    assert [o["link"] for t in data["targets"] for o in t["outputs"]] == [
        "not_connected",
        "connected",
        "unknown",
    ]
    none = ls.annotate(small_report(), ls.LinkContext(None, None, {}))
    assert {o.link for t in none.targets for o in t.outputs} == {ls.UNKNOWN}


# ---------------------------------------------------------------- airplayctl status


def test_cmd_status_link_and_zombie_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Synthetischer Graph: Ausgänge des Prozesses 951234; MA-Onkyo läuft ohne Verbindung (Zombie), Küche hat über
    die Regel-IP der laufenden Config eine Verbindung."""
    import pwairplay.services.apply as ap

    pid = 951234
    ctx = fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json")

    def fake_discover(_ctx: Any, report: StatusReport, *_a: Any) -> DiscoverStatus:
        return replace(report.discover, backend="systemd", running=True, pid=pid)

    monkeypatch.setattr(ap, "discover_status", fake_discover)
    args = build_parser().parse_args(["status", "--json"])
    out = io.StringIO()
    assert cmd_status(args, out, io.StringIO(), make_ctx=lambda: ctx, proc_root=tmp_path / "leer") == 0
    data = json.loads(out.getvalue())
    port = next(t["port"] for t in data["targets"] if t["id"] == "kueche")
    assert {o["link"] for t in data["targets"] for o in t["outputs"]} == {"unknown"}  # /proc nicht lesbar

    conf = tmp_path / "discover.conf"
    conf.write_text(
        '        actions = { create-stream = { raop.ip = "192.0.2.77" raop.ip.version = 4 stream.props = '
        '{ node.name = "airplay.kueche" } } }\n',
        encoding="utf-8",
    )
    root = fake_proc(
        tmp_path / "proc",
        pid,
        tcp=line4(0, "192.0.2.1", 40000, "192.0.2.77", port, "01", 55),
        inodes=(55,),
        conf=conf,
    )
    ctx = fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json")
    out = io.StringIO()
    assert cmd_status(args, out, io.StringIO(), make_ctx=lambda: ctx, proc_root=root) == 0
    links = {o["node_name"]: o["link"] for t in json.loads(out.getvalue())["targets"] for o in t["outputs"]}
    assert links["airplay.kueche"] == "connected"
    assert links["airplay.onkyo-tx-nr575e-e6c195-music-assistant"] == "not_connected"
    assert all(v == "unknown" for k, v in links.items() if not k.startswith("airplay."))

    ctx = fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json")
    out = io.StringIO()
    text_args = build_parser().parse_args(["status"])
    assert cmd_status(text_args, out, io.StringIO(), make_ctx=lambda: ctx, proc_root=root) == 0
    text = out.getvalue()
    assert "Gerät nicht verbunden – airplayctl reconnect onkyo-tx-nr575e-e6c195-music-assistant" in text
    assert text.count("Gerät nicht verbunden") == 1  # idle/suspended ohne Verbindung: kein Hinweis
    assert "Gerät verbunden" in text


# ---------------------------------------------------------------- airplayctl reconnect


class Dev:
    """Ein eigener Ausgang ``airplay.onkyo`` plus ein fremder; pactl suspend-sink nach Wunsch."""

    def __init__(self, state: str = "running", *, connect_after: float | None = 3.0) -> None:
        self.state = state
        self.connect_after = connect_after
        self.suspended_at: float | None = None
        self.suspend_rc = 0
        self.loop = FakeLoop()

    def dump(self) -> list[dict[str, Any]]:
        def node(nid: int, name: str, client: int, state: str) -> dict[str, Any]:
            return {
                "id": nid,
                "type": "PipeWire:Interface:Node",
                "info": {"state": state, "props": {"node.name": name, "media.class": "Audio/Sink", "client.id": client}},
            }  # fmt: skip

        return [
            {"id": 50, "type": "PipeWire:Interface:Client", "info": {"props": {"pipewire.sec.pid": PID}}},
            {"id": 51, "type": "PipeWire:Interface:Client", "info": {"props": {"pipewire.sec.pid": 777}}},
            node(60, "airplay.onkyo", 50, self.state),
            node(61, "airplay.fremd", 51, "running"),
        ]

    def remotes(self, _pid: int | None) -> frozenset[tuple[str, int]] | None:
        if self.suspended_at is None:
            return frozenset()  # Zombie: keine Verbindung
        if self.connect_after is not None and self.loop.now() - self.suspended_at >= self.connect_after:
            return frozenset({(ONKYO_IP, DIRECT_PORT)})
        return frozenset()

    def ctx(self) -> SystemContext:
        runner = FakeRunner()
        runner.add(("pw-dump",), "")
        runner.responses[("pw-dump",)] = lambda key: CommandResult(key, 0, json.dumps(self.dump()), "")

        def suspend(key: tuple[str, ...]) -> CommandResult:
            if self.suspend_rc == 0:
                self.suspended_at = self.loop.now()
            return CommandResult(key, self.suspend_rc, "", "Failure: kaputt" if self.suspend_rc else "")

        runner.responses[("pactl", "suspend-sink", "airplay.onkyo", "1")] = suspend
        runner.add(show_argv(), f"LoadState=loaded\nActiveState=active\nMainPID={PID}\n")
        return SystemContext(runner, FakeAvahi(), self.loop, fake_paths(), FakeProc())


def run_reconnect(dev: Dev, ref: str = "onkyo", **kw: Any) -> ls.ReconnectResult:
    ctx = dev.ctx()
    return ls.reconnect(
        ctx, ref, ports={"onkyo": DIRECT_PORT}, main_pid=PID, remotes_reader=dev.remotes, **kw
    )


def _rule_ips(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ls, "rule_ips_of", lambda _pid, _root=None: {"airplay.onkyo": ONKYO_IP})


def test_reconnect_success_waits_for_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev(connect_after=3.0)
    res = run_reconnect(dev)
    assert res.ok and res.error is None and res.code is None
    assert res.before == ls.LinkSnapshot("running", ls.NOT_CONNECTED, "no_session")
    assert res.after == ls.LinkSnapshot("running", ls.CONNECTED)
    assert 3.0 <= res.waited_s <= 3.5
    j = res.to_json()
    assert set(j) >= {"ok", "target", "sink", "before", "after", "waited_s", "error"}
    assert j["target"] == "onkyo" and j["sink"] == "airplay.onkyo"
    assert j["before"] == {"state": "running", "link": "not_connected", "link_reason": "no_session"}
    assert "neu verbunden" in format_reconnect(res)


def test_reconnect_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev(connect_after=None)
    res = run_reconnect(dev)
    assert not res.ok and res.code == "not_connected"
    assert res.waited_s == pytest.approx(ls.RECONNECT_WAIT_S, abs=0.6)
    assert res.after == ls.LinkSnapshot("running", ls.NOT_CONNECTED, "no_session")
    assert res.error and "nicht verbunden" in res.error


def test_reconnect_foreign_and_unknown_output(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev()
    res = run_reconnect(dev, "fremd")
    assert not res.ok and res.code == "not_own" and dev.suspended_at is None
    res = run_reconnect(dev, "gibts-nicht")
    assert not res.ok and res.code == "unknown_output" and res.before is None
    res = run_reconnect(dev, "--yes")
    assert not res.ok and res.code == "invalid"
    res = ls.reconnect(dev.ctx(), "onkyo", ports={}, main_pid=None)
    assert not res.ok and res.code == "discover_not_running"


def test_reconnect_sink_not_running_does_not_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev(state="idle", connect_after=None)
    res = run_reconnect(dev)
    assert res.ok and res.waited_s == 0.0 and dev.suspended_at is not None
    assert res.note and "nächsten Abspielen" in res.note
    assert dev.loop.now() < 1.0


def test_reconnect_pactl_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev()
    dev.suspend_rc = 1
    res = run_reconnect(dev)
    assert not res.ok and res.code == "command_failed" and res.error and "kaputt" in res.error


def test_cmd_reconnect_json_and_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI über Fake-/proc: Regel-IP aus der Config des laufenden Prozesses, Verbindung steht nach dem Suspend."""
    conf = onkyo_conf(tmp_path)
    dev = Dev()
    root = tmp_path / "proc"
    fake_proc(root, PID, conf=conf)  # noch keine Verbindung (Zombie)
    ctx = dev.ctx()
    orig = ctx.runner.responses[("pactl", "suspend-sink", "airplay.onkyo", "1")]

    def suspend_and_connect(key: tuple[str, ...]) -> CommandResult:
        res = orig(key)  # type: ignore[operator]
        fake_proc(root, PID, tcp=line4(0, "192.0.2.1", 40000, ONKYO_IP, DIRECT_PORT, "01", 9), inodes=(9,))
        return res

    ctx.runner.responses[("pactl", "suspend-sink", "airplay.onkyo", "1")] = suspend_and_connect
    # fake_paths hat keine state.json: Port wie aus dem Fingerabdruck vorgeben
    monkeypatch.setattr(ls, "known_ports", lambda *_a, **_k: {"onkyo": DIRECT_PORT})
    out, err = io.StringIO(), io.StringIO()
    args = build_parser().parse_args(["reconnect", "onkyo", "--json"])
    rc = cmd_reconnect(args, out, err, make_ctx=lambda: ctx, proc_root=root)
    data = json.loads(out.getvalue())
    assert rc == 0 and data["ok"] is True, data
    assert data["before"]["link"] == "not_connected" and data["after"]["link"] == "connected"

    out = io.StringIO()
    args = build_parser().parse_args(["reconnect", "fremd", "--json"])
    assert cmd_reconnect(args, out, err, make_ctx=lambda: dev.ctx(), proc_root=root) == 1
    assert json.loads(out.getvalue())["code"] == "not_own"


# ---------------------------------------------------------------- Review S3-11 (B1 und Kleinigkeiten)


def test_established_remotes_pid_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Startzeit vor und nach dem Lesen verschieden (PID neu vergeben) → None; ohne stat → None."""
    tcp = line4(0, "192.0.2.1", 50001, ONKYO_IP, DIRECT_PORT, "01", 100)
    root = fake_proc(tmp_path, PID, tcp=tcp, inodes=(100,))
    assert ls.established_remotes(PID, root) == frozenset({(ONKYO_IP, DIRECT_PORT)})
    orig = ls.socket_inodes

    def racing(pid: int, r: Path = ls.PROC) -> set[int] | None:
        out = orig(pid, r)
        write_stat(root, PID, 999999)  # anderer Prozess unter derselben PID
        return out

    monkeypatch.setattr(ls, "socket_inodes", racing)
    assert ls.established_remotes(PID, root) is None
    monkeypatch.setattr(ls, "socket_inodes", orig)
    (root / str(PID) / "stat").unlink()
    assert ls.established_remotes(PID, root) is None
    assert ls.config_path_of(PID, root) is None


def test_classify_ref() -> None:
    assert ls.classify_ref("onkyo") == ("airplay.onkyo", None)
    assert ls.classify_ref("airplay.onkyo") == ("airplay.onkyo", None)  # node.name vom Tray
    for bad in ("", "--yes", "Onkyo", "airplay.", "a b", "airplay.x/y", "x" * 49):
        assert ls.classify_ref(bad) == (None, "invalid"), bad
    name = f"raop_sink.music.local.{ONKYO_IP}.{MA_PORT}"
    assert ls.classify_ref(name) == (name, "not_supported_fallback")


def test_reconnect_fallback_not_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev()
    res = run_reconnect(dev, f"raop_sink.music.local.{ONKYO_IP}.{MA_PORT}")
    assert not res.ok and res.code == "not_supported_fallback" and dev.suspended_at is None


def test_if_zombie_connected_with_stale_port_does_not_suspend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Port in state.json veraltet: Verbindung zur Ziel-IP auf anderem Port, kein anderer eigener Ausgang mit der
    IP → connected, --if-zombie greift nicht ein."""
    _rule_ips(monkeypatch)
    dev = Dev()
    res = ls.reconnect(
        dev.ctx(),
        "airplay.onkyo",
        ports={"onkyo": 1234},  # veraltet
        main_pid=PID,
        if_zombie=True,
        pending=False,
        remotes_reader=lambda _pid: frozenset({(ONKYO_IP, DIRECT_PORT)}),
    )
    assert res.ok and res.code == "not_zombie" and dev.suspended_at is None
    assert res.before == ls.LinkSnapshot("running", ls.CONNECTED)
    assert res.to_json()["code"] == "not_zombie"
    assert "kein Zombie" in format_reconnect(res)


def test_if_zombie_suspends_real_zombie(monkeypatch: pytest.MonkeyPatch) -> None:
    _rule_ips(monkeypatch)
    dev = Dev(connect_after=2.0)
    res = run_reconnect(dev, if_zombie=True, pending=False)
    assert res.ok and res.code is None and dev.suspended_at is not None
    assert res.after == ls.LinkSnapshot("running", ls.CONNECTED)
    # idle ohne Verbindung ist kein Zombie
    dev = Dev(state="idle")
    res = run_reconnect(dev, if_zombie=True, pending=False)
    assert res.ok and res.code == "not_zombie" and dev.suspended_at is None


def test_apply_pending_changed_rule_ip_is_unknown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Regel-IP auf der Platte geändert, Neustart steht an: link unknown, --if-zombie suspendiert nicht."""
    import pwairplay.services.hide_now as hn

    monkeypatch.setattr(ls, "rule_ips_of", lambda _pid, _root=None: {"airplay.onkyo": OTHER_IP})  # neue IP
    monkeypatch.setattr(hn, "apply_pending", lambda _ctx, _pid=None: True)
    dev = Dev()
    res = run_reconnect(dev, if_zombie=True)  # pending=None → hide_now.apply_pending
    assert res.ok and res.code == "not_zombie" and dev.suspended_at is None
    assert res.before == ls.LinkSnapshot("running", ls.UNKNOWN)
    # annotate/read_context: pending → alles unknown, /proc wird gar nicht gelesen
    lctx = ls.read_context(PID, tmp_path / "gibts-nicht", pending=True)
    assert lctx.pending and lctx.remotes is None
    rep = ls.annotate(small_report(), ls.LinkContext(PID, frozenset({(ONKYO_IP, MA_PORT)}), {}, pending=True))
    assert {o.link for t in rep.targets for o in t.outputs} == {ls.UNKNOWN}


def test_status_apply_pending_gives_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pwairplay.services.apply as ap
    import pwairplay.services.hide_now as hn

    pid = 951234
    monkeypatch.setattr(
        ap,
        "discover_status",
        lambda _c, r, *_a: replace(r.discover, backend="systemd", running=True, pid=pid),
    )
    monkeypatch.setattr(hn, "apply_pending", lambda _ctx, _pid=None: True)
    root = fake_proc(tmp_path / "proc", pid)  # keine Verbindungen: ohne pending wäre der MA-Onkyo ein Zombie
    ctx = fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json")
    out = io.StringIO()
    args = build_parser().parse_args(["status"])
    assert cmd_status(args, out, io.StringIO(), make_ctx=lambda: ctx, proc_root=root) == 0
    assert "Gerät nicht verbunden" not in out.getvalue()


def test_reconnect_deadline_with_hanging_pw_dump(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jedes pw-dump nach dem Suspend dauert 5 s (simuliert): nach Ablauf der 12 s kein weiteres look()."""
    _rule_ips(monkeypatch)
    dev = Dev(connect_after=None)
    ctx = dev.ctx()
    looks: list[float] = []

    def slow(c: SystemContext) -> Any:
        from pwairplay.services import routing

        g = routing.read_graph(c)
        if dev.suspended_at is not None:
            looks.append(dev.loop.now())
            dev.loop.time += 5.0
        return g

    res = ls.reconnect(
        ctx, "onkyo", ports={"onkyo": DIRECT_PORT}, main_pid=PID, pending=False,
        remotes_reader=dev.remotes, graph_reader=slow,
    )  # fmt: skip
    assert not res.ok and res.code == "not_connected"
    assert all(t - dev.suspended_at <= ls.RECONNECT_WAIT_S for t in looks if dev.suspended_at is not None)
    assert res.waited_s < ls.RECONNECT_WAIT_S + 5.0 + ls.POLL_S


def test_cmd_reconnect_if_zombie_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import pwairplay.services.hide_now as hn

    monkeypatch.setattr(hn, "apply_pending", lambda _ctx, _pid=None: False)
    monkeypatch.setattr(ls, "known_ports", lambda *_a, **_k: {"onkyo": 1234})  # veraltet
    conf = onkyo_conf(tmp_path)
    root = fake_proc(
        tmp_path / "proc",
        PID,
        conf=conf,
        inodes=(9,),
        tcp=line4(0, "192.0.2.1", 40000, ONKYO_IP, 5555, "01", 9),
    )
    dev = Dev()
    out = io.StringIO()
    args = build_parser().parse_args(["reconnect", "airplay.onkyo", "--if-zombie", "--json"])
    assert cmd_reconnect(args, out, io.StringIO(), make_ctx=lambda: dev.ctx(), proc_root=root) == 0
    data = json.loads(out.getvalue())
    assert data["ok"] is True and data["code"] == "not_zombie" and dev.suspended_at is None


# ---------------------------------------------------------------- Live-Test 13.12.: Gerät ohne Strom (kein FIN/RST)

#: Zeile aus dem Live-Test 13.12. 13:04 mit den gemessenen Werten (tx_queue 0x17F4, Timer 01, retrnsmt 9);
#: nur die Adressen sind durch Platzhalter ersetzt (192.0.2.1 → 192.0.2.10:5000).
DEAD_LINE = (
    "   5: 010200C0:D082 0A0200C0:1388 01 000017F4:00000000 01:0000112E 00000009  1000        0 530900 1 "
    "0000000000000000 51456 4 30 10 -1"
)


def _variant(retrnsmt: int, tx: str = "000017F4", timer: str = "01") -> str:
    return DEAD_LINE.replace("01 000017F4:", f"01 {tx}:").replace(
        "01:0000112E 00000009", f"{timer}:0000112E {retrnsmt:08X}"
    )


def test_parse_dead_connection_fields() -> None:
    (c,) = ls.parse_proc_net_tcp(DEAD_LINE, byteorder="little")
    assert c.remote == (ONKYO_IP, 5000) and c.established
    assert (c.tx_queue, c.timer, c.retrnsmt) == (0x17F4, 1, 9)
    assert c.dead and not c.alive
    for n in (0, 1):  # normales kurzes Retransmit: lebendig
        (c,) = ls.parse_proc_net_tcp(_variant(n), byteorder="little")
        assert c.retrnsmt == n and not c.dead and c.alive
    (c,) = ls.parse_proc_net_tcp(_variant(9, tx="00000000"), byteorder="little")
    assert not c.dead  # nichts unbestätigt
    (c,) = ls.parse_proc_net_tcp(_variant(9, timer="02"), byteorder="little")
    assert not c.dead  # Keepalive-Timer, kein Retransmit


def test_connections_split_live_and_dead(tmp_path: Path) -> None:
    tcp = DEAD_LINE + "\n" + line4(1, "192.0.2.1", 40001, OTHER_IP, 7000, "01", 531)
    root = fake_proc(tmp_path, PID, tcp=tcp, inodes=(530900, 531))
    conns = ls.connections(PID, root)
    assert conns == ls.Conns(frozenset({(OTHER_IP, 7000)}), frozenset({(ONKYO_IP, 5000)}))
    assert ls.established_remotes(PID, root) == frozenset({(OTHER_IP, 7000)})  # tote zählen nicht


def test_link_info_peer_unreachable() -> None:
    eps = frozenset({(ONKYO_IP, 5000)})
    dead = ls.Conns(frozenset(), frozenset({(ONKYO_IP, 5000)}))
    assert ls.link_info(eps, dead) == (ls.NOT_CONNECTED, "peer_unreachable")
    # „irgendein Port zur Ziel-IP“ zählt tote Verbindungen ebenfalls nicht als verbunden
    stale = frozenset({(ONKYO_IP, 1234)})
    assert ls.link_info(stale, dead) == (ls.NOT_CONNECTED, "peer_unreachable")
    assert ls.link_info(eps, ls.Conns()) == (ls.NOT_CONNECTED, "no_session")
    assert ls.link_info(eps, ls.Conns(frozenset({(ONKYO_IP, 5000)}))) == (ls.CONNECTED, None)
    assert ls.link_info(eps, None) == (ls.UNKNOWN, None)
    # tote Verbindung gehört einem anderen eigenen Ausgang mit derselben IP → hier nur no_session
    assert ls.link_info(stale, dead, [(ONKYO_IP, 5000)]) == (ls.NOT_CONNECTED, "no_session")


def test_status_json_link_reason(tmp_path: Path) -> None:
    lctx = ls.LinkContext(
        PID, ls.Conns(frozenset({(ONKYO_IP, MA_PORT)}), frozenset({(ONKYO_IP, DIRECT_PORT)})), {}
    )
    data = to_json(ls.annotate(small_report(), lctx))
    got = [(o["node_name"], o["link"], o["link_reason"]) for t in data["targets"] for o in t["outputs"]]
    assert got == [
        ("airplay.onkyo", "not_connected", "peer_unreachable"),
        ("airplay.onkyo-ma", "connected", None),
        ("airplay.fremd", "unknown", None),
    ]


def test_reconnect_peer_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gerät ohne Strom: vorher ESTABLISHED, aber tot → Zombie; Suspend wie gehabt, danach keine Verbindung."""
    _rule_ips(monkeypatch)
    dev = Dev(connect_after=None)

    def remotes(_pid: int | None) -> ls.Conns:
        if dev.suspended_at is None:
            return ls.Conns(frozenset(), frozenset({(ONKYO_IP, DIRECT_PORT)}))
        return ls.Conns()  # Socket nach dem Suspend zu, neuer Aufbau scheitert

    res = ls.reconnect(
        dev.ctx(), "airplay.onkyo", ports={"onkyo": DIRECT_PORT}, main_pid=PID, if_zombie=True, pending=False,
        remotes_reader=remotes,
    )  # fmt: skip
    assert dev.suspended_at is not None
    assert res.before == ls.LinkSnapshot("running", ls.NOT_CONNECTED, "peer_unreachable")
    assert not res.ok and res.code == "not_connected"
    assert res.error and "Gerät nicht erreichbar (ausgeschaltet?)" in res.error
    assert res.to_json()["before"] == {
        "state": "running",
        "link": "not_connected",
        "link_reason": "peer_unreachable",
    }
