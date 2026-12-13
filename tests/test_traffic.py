"""S3-2/S3-14 (ADR-0007): ``services.traffic`` – traffic.json lesen, Raten, ``rx_last_s``, ``receiver_silent``,
Zuordnung zu Ausgängen, Feld ``traffic`` in ``status --json`` und die Textzeile. Nur Fake-Dateien unter tmp_path.

Adressen nur aus 192.0.2.0/24, 198.51.100.0/24 und 2001:db8::/32 (RFC 5737/3849).
"""

from __future__ import annotations

import io
import json
import os
import stat
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from pwairplay.cli import build_parser, cmd_status, format_status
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
    OutputTraffic,
    Reachability,
    StatusReport,
    Target,
    TargetId,
)
from pwairplay.services import traffic as tr
from pwairplay.state import to_json
from pwairplay.system.fake import fake_paths
from support.fixture_ctx import SYNTHETIC, fixture_ctx

PID = 4242
IP = "192.0.2.10"
MA_IP = "192.0.2.197"


def doc(
    t: float, tx: dict[str, tuple[int, int]], rx: dict[str, tuple[int, int]], **extra: Any
) -> dict[str, Any]:
    """traffic.json wie vom Zähldienst; Werte (bytes, packets) liegen bei udp, je 10 % zusätzlich bei tcp.
    ``uids`` enthält die eigene uid (sonst ``not_counted``); ``extra`` überschreibt Felder (mono, ok, …)."""

    def d(m: dict[str, tuple[int, int]]) -> dict[str, Any]:
        return {
            ip: {
                "udp": {"bytes": b - b // 10, "packets": p - p // 10},
                "tcp": {"bytes": b // 10, "packets": p // 10},
            }
            for ip, (b, p) in m.items()
        }

    return {"schema": 1, "generated_at": t, "uids": [os.getuid()], "tx": d(tx), "rx": d(rx), **extra}


def res(
    t: float, tx: dict[str, tuple[int, int]], rx: dict[str, tuple[int, int]], **extra: Any
) -> tr.ReadResult:
    s = tr.parse_sample(doc(t, tx, rx, **extra))
    assert s is not None
    return tr.ReadResult(s, None)


# ---------------------------------------------------------------- Datei lesen


def test_parse_sample_sums_protocols_and_skips_garbage() -> None:
    raw = doc(100.0, {IP: (1000, 10)}, {IP: (50, 2)})
    raw["tx"]["2001:db8::1"] = {"udp": {"bytes": 1, "packets": 1}}
    raw["tx"]["192.0.2.999"] = {"udp": {"bytes": 1, "packets": 1}}
    raw["tx"]["192.0.2.11"] = {"udp": {"bytes": True, "packets": 1}, "tcp": {"bytes": 4, "packets": 1}}
    raw["rx"]["192.0.2.12"] = "kaputt"
    s = tr.parse_sample(raw)
    assert s is not None
    assert s.tx == {IP: tr.Counter(1000, 10), "192.0.2.11": tr.Counter(4, 1)}
    assert s.rx == {IP: tr.Counter(50, 2)}


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": 2, "generated_at": 1.0, "tx": {}, "rx": {}},
        {"schema": 1, "generated_at": True, "tx": {}, "rx": {}},
        {"schema": 1, "generated_at": float("nan"), "tx": {}, "rx": {}},
        {"schema": 1, "generated_at": -5, "tx": {}, "rx": {}},
        {"schema": 1, "tx": {}, "rx": {}},
        [],
    ],
)
def test_parse_sample_rejects(bad: Any) -> None:
    assert tr.parse_sample(bad) is None


def test_read_sample_missing_invalid_large(tmp_path: Path) -> None:
    f = tmp_path / "traffic.json"
    assert tr.read_sample(f) == tr.ReadResult(None, tr.REASON_NO_DATA)
    f.write_text("{kein json")
    assert tr.read_sample(f).reason == tr.REASON_INVALID
    f.write_text(json.dumps({"schema": 1}))
    assert tr.read_sample(f).reason == tr.REASON_INVALID
    f.write_bytes(b" " * (tr.MAX_FILE_BYTES + 1))
    assert tr.read_sample(f).reason == tr.REASON_INVALID
    f.write_text(json.dumps(doc(5.0, {IP: (1, 1)}, {})))
    r = tr.read_sample(f)
    assert r.reason is None and r.sample is not None and r.sample.generated_at == 5.0


# ---------------------------------------------------------------- Raten und Herzschlag


def test_rates_from_two_samples() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {IP: (0, 0)}))
    first = t.info(IP, 100.5)
    assert first.available and first.tx_kbps is None and first.rx_pps is None  # nur ein Stand
    # 2 s: 352 500 Bytes = 1,41 Mbit/s, 250 Pakete = 125/s raus, 1 Antwort = 0,5/s
    t.observe(res(102.0, {IP: (352_500, 250)}, {IP: (100, 1)}))
    i = t.info(IP, 102.5)
    assert i == OutputTraffic(
        available=True,
        ip=IP,
        tx_kbps=1410.0,
        tx_pps=125.0,
        rx_pps=0.5,
        rx_last_s=0.5,
        receiver_silent=False,
        updated_at=102.0,
    )
    # unbekannte IP: alles 0, verfügbar
    other = t.info("192.0.2.99", 102.5)
    assert other.available and other.tx_kbps == 0.0 and other.rx_last_s is None


def test_same_sample_twice_keeps_baseline() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {}))
    t.observe(res(102.0, {IP: (2000, 20)}, {}))
    t.observe(res(102.0, {IP: (2000, 20)}, {}))  # Datei noch nicht neu geschrieben
    assert t.info(IP, 103.0).tx_pps == 10.0


def test_receiver_silent_after_ten_seconds() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {IP: (10, 1)}))
    t.observe(res(102.0, {IP: (40_000, 250)}, {IP: (20, 2)}))  # Antwort bei 102
    for k in range(1, 6):
        t.observe(res(102.0 + 2 * k, {IP: (40_000 * (k + 1), 250 * (k + 1))}, {IP: (20, 2)}))
    i = t.info(IP, 112.0)
    assert i.rx_last_s == 10.0 and not i.receiver_silent  # genau 10 s: noch nicht
    i = t.info(IP, 113.0)
    assert i.rx_last_s == 11.0 and i.receiver_silent and i.rx_pps == 0.0
    # Antwort kommt wieder
    t.observe(res(114.0, {IP: (40_000 * 7, 250 * 7)}, {IP: (30, 3)}))
    assert not t.info(IP, 114.5).receiver_silent


def test_never_answered_counts_from_start_of_sending() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {}))
    t.observe(res(105.0, {IP: (50_000, 100)}, {}))  # 20/s: sendet seit 105
    assert t.tx_active_since == {IP: 105.0}
    assert t.info(IP, 105.0).rx_last_s is None
    t.observe(res(111.0, {IP: (100_000, 220)}, {}))
    assert not t.info(IP, 111.0).receiver_silent  # erst 6 s
    t.observe(res(116.0, {IP: (150_000, 320)}, {}))
    assert t.info(IP, 116.0).receiver_silent and t.tx_active_since == {IP: 105.0}


def test_resume_after_pause_restarts_heartbeat() -> None:
    """S5: Pause (kaum Senden, keine Antworten) und Wiederaufnahme: keine Stille-Meldung, nur weil die letzte
    Antwort aus der Zeit vor der Pause stammt; erst 10 s nach der Wiederaufnahme ohne Antwort."""
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {IP: (0, 0)}))
    t.observe(res(102.0, {IP: (40_000, 250)}, {IP: (10, 2)}))  # spielt, Antwort bei 102
    tx, rx = (40_000, 250), (10, 2)
    for k in range(1, 31):  # 60 s Pause: 1 Paket/s, keine Antwort
        tx = (tx[0] + 200, tx[1] + 2)
        t.observe(res(102.0 + 2 * k, {IP: tx}, {IP: rx}))
    assert IP not in t.tx_active_since
    assert not t.info(IP, 162.0).receiver_silent
    tx = (tx[0] + 40_000, tx[1] + 250)
    t.observe(res(164.0, {IP: tx}, {IP: rx}))  # Wiederaufnahme
    i = t.info(IP, 164.0)
    assert i.tx_pps == 125.0 and i.rx_last_s == 62.0 and not i.receiver_silent
    for k in range(1, 6):
        tx = (tx[0] + 40_000, tx[1] + 250)
        t.observe(res(164.0 + 2 * k, {IP: tx}, {IP: rx}))
    assert not t.info(IP, 174.0).receiver_silent  # genau 10 s seit Wiederaufnahme
    assert t.info(IP, 174.5).receiver_silent


def test_low_tx_is_never_silent() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {}))
    t.observe(res(130.0, {IP: (3000, 30)}, {}))  # 1 Paket/s (z. B. Herzschlag-POST), kein Senden
    assert not t.info(IP, 130.0).receiver_silent


def test_stale_gap_and_reset() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {}))
    t.observe(res(102.0, {IP: (1000, 10)}, {}))
    stale = t.info(IP, 112.5)
    assert not stale.available and stale.reason == tr.REASON_STALE and stale.updated_at == 102.0
    # großer Abstand: keine Rate
    t.observe(res(200.0, {IP: (9000, 90)}, {}))
    assert t.info(IP, 200.0).tx_kbps is None
    # Zähler kleiner (Tabelle neu angelegt): keine Rate statt negativer Werte
    t.observe(res(202.0, {IP: (10, 1)}, {}))
    assert t.info(IP, 202.0).tx_kbps is None


def test_rx_increase_across_long_gap_uses_later_time() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {IP: (0, 0)}))
    t.observe(res(200.0, {IP: (0, 0)}, {IP: (100, 5)}))
    assert t.info(IP, 201.0).rx_last_s == 1.0


def test_clock_jump_back_restarts() -> None:
    t = tr.TrafficTracker()
    t.observe(res(1000.0, {IP: (0, 0)}, {IP: (1, 1)}))
    t.observe(res(1002.0, {IP: (10, 1)}, {IP: (2, 2)}))
    t.observe(res(500.0, {IP: (20, 2)}, {}))
    assert t.prev is None and t.cur is not None and t.cur.generated_at == 500.0
    assert t.rx_changed == {}


def test_mono_clock_for_rates_and_staleness() -> None:
    """K3: Raten aus ``mono`` (CLOCK_BOOTTIME), auch wenn die Uhrzeit springt; Alter ebenfalls aus ``mono``."""
    t = tr.TrafficTracker()
    t.observe(res(1000.0, {IP: (0, 0)}, {}, mono=50.0))
    t.observe(res(5000.0, {IP: (2000, 20)}, {}, mono=52.0))  # Uhr springt um eine Stunde
    i = t.info(IP, 52.5)
    assert i.available and i.tx_pps == 10.0 and i.updated_at == 5000.0
    assert t.info(IP, 63.0).reason == tr.REASON_STALE
    # Neustart des Rechners: mono beginnt klein → von vorn
    t.observe(res(5100.0, {IP: (10, 1)}, {}, mono=3.0))
    assert t.prev is None and t.cur is not None and t.cur.mono == 3.0
    # Datei ohne mono (ältere Fassung): Zeitbasis wechselt → von vorn
    t.observe(res(5102.0, {IP: (20, 2)}, {}))
    assert t.prev is None and t.cur is not None and t.cur.mono is None


def test_now_uses_boottime_with_mono(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tr, "boottime", lambda: 52.5)
    t = tr.TrafficTracker()
    t.observe(res(1000.0, {}, {}, mono=50.0))
    assert t.now() == 52.5
    assert t.info(IP).available


def test_counter_error_and_not_counted() -> None:
    """S4: ``ok: false`` → counter_error; eigene uid fehlt in ``uids`` → not_counted."""
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (1, 1)}, {}, ok=False, error="Regeln nicht gesetzt"))
    i = t.info(IP, 100.0)
    assert i == OutputTraffic(available=False, reason=tr.REASON_COUNTER_ERROR, ip=IP, updated_at=100.0)
    assert t.cur is not None and t.cur.error == "Regeln nicht gesetzt"
    t.observe(res(102.0, {IP: (1, 1)}, {}, uids=[os.getuid() + 1]))
    assert t.info(IP, 102.0).reason == tr.REASON_NOT_COUNTED
    t.observe(res(104.0, {IP: (1, 1)}, {}, uids=[]))
    assert t.info(IP, 104.0).reason == tr.REASON_NOT_COUNTED
    assert t.info(IP, 104.0, uid=4711).reason == tr.REASON_NOT_COUNTED
    t.observe(res(106.0, {IP: (1, 1)}, {}, uids=[4711]))
    assert t.info(IP, 106.0, uid=4711).available
    # Typen streng: ok muss True sein, uids nur Zahlen
    s = tr.parse_sample(doc(1.0, {}, {}, ok="yes", uids=["1000", True, 5]))
    assert s is not None and s.ok is False and s.uids == (5,)


def test_no_data_reason_from_observe() -> None:
    t = tr.TrafficTracker()
    t.observe(tr.ReadResult(None, tr.REASON_INVALID))
    assert t.info(IP, 1.0) == OutputTraffic(available=False, reason=tr.REASON_INVALID, ip=IP)


def test_tracker_roundtrip_and_file_mode(tmp_path: Path) -> None:
    paths = fake_paths(tmp_path)
    t = tr.TrafficTracker()
    t.observe(res(100.0, {IP: (0, 0)}, {IP: (0, 0)}))
    t.observe(res(102.0, {IP: (2000, 20)}, {IP: (10, 1)}))
    tr.save_tracker(paths, t)
    f = paths.runtime_dir / tr.STATE_NAME  # type: ignore[operator]
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    back = tr.load_tracker(paths)
    assert back.prev == t.prev and back.cur == t.cur and back.rx_changed == {IP: 102.0}
    assert back.tx_active_since == {} and t.tx_active_since == {}
    t2 = tr.TrafficTracker()
    t2.observe(res(100.0, {IP: (0, 0)}, {}, mono=7.0, ok=False, error="x"))
    t2.observe(res(102.0, {IP: (9000, 90)}, {}, mono=9.0, ok=False, error="x"))
    tr.save_tracker(paths, t2)
    back2 = tr.load_tracker(paths)
    assert back2.cur == t2.cur and back2.tx_active_since == {IP: 9.0}
    f.write_text("{kaputt")
    assert tr.load_tracker(paths).cur is None
    f.write_text(json.dumps({"schema": 1, "cur": {"generated_at": 1.0}}))  # alte Ablage: verworfen
    assert tr.load_tracker(paths).cur is None
    f.write_text(json.dumps({"schema": 2, "cur": {"generated_at": 1.0, "tx": {"x": [1, 2], IP: [1, -2]}}}))
    assert tr.load_tracker(paths).cur == tr.Sample(1.0, {}, {})
    # ohne XDG_RUNTIME_DIR: still nichts
    no_run = replace(paths, runtime_dir=None)
    tr.save_tracker(no_run, t)
    assert tr.load_tracker(no_run).cur is None


# ---------------------------------------------------------------- Ausgänge


def _out(nid: int, name: str, pid: int | None) -> Output:
    return Output(nid, name, name, OutputState.STREAMING, "running", OutputOwner.OWN, pid, 0.3, False, False)


def _target(tid: str, outs: tuple[Output, ...], ip: str | None = IP) -> Target:
    info = AddressInfo((ip,) if ip else (), {}, ip, AddressSource.ANNOUNCED, AddressState.OK)
    return Target(
        TargetId(tid), tid, tid, "x.local", 7000, Found.FOUND, False, False, info, Reachability.UNKNOWN,
        outs, (), Label.STREAMING,
    )  # fmt: skip


def report() -> StatusReport:
    targets = (
        _target("onkyo", (_out(1, "airplay.onkyo", PID),)),
        _target("onkyo-ma", (_out(2, "airplay.onkyo-ma", PID),), ip="192.0.2.50"),  # Regel-IP gewinnt
        _target("kueche-ma", (_out(3, "airplay.kueche-ma", PID),), ip=MA_IP),
        _target("lars-ma", (_out(4, "airplay.lars-ma", PID),), ip=MA_IP),
        _target("fremd", (_out(5, "airplay.fremd", PID + 1),)),
        _target("auffang", (_out(6, "raop_sink.pi4.local.192.0.2.77.7000", PID),)),
        _target("v6", (_out(7, "airplay.v6", PID),), ip="2001:db8::7"),
        _target("ohne", (_out(8, "airplay.ohne", PID),), ip=None),
    )
    discover = DiscoverStatus("systemd", True, PID, "/x", True, None, False, ())
    return StatusReport(1, datetime(2026, 12, 13, tzinfo=timezone.utc), "h", "1.0.5", discover, targets, ())


def test_annotate_maps_outputs_to_ips() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {}, {}))
    t.observe(res(102.0, {IP: (2000, 20), MA_IP: (8000, 40), "192.0.2.77": (100, 1)}, {MA_IP: (10, 2)}))
    rep = tr.annotate(report(), t, rule_ips={"airplay.onkyo-ma": IP}, main_pid=PID, now=102.5)
    got = {o.node_name: o.traffic for tt in rep.targets for o in tt.outputs}
    assert got["airplay.onkyo"] is not None and got["airplay.onkyo"].tx_pps == 10.0
    assert got["airplay.onkyo"].shared  # onkyo-ma zeigt laut Regel auf dieselbe IP
    assert got["airplay.onkyo-ma"] is not None and got["airplay.onkyo-ma"].ip == IP
    ma = got["airplay.kueche-ma"]
    assert ma is not None and ma.shared and ma.tx_kbps == 32.0 and ma.rx_pps == 1.0
    assert got["airplay.fremd"] == OutputTraffic(available=False, reason=tr.REASON_NOT_OWN)
    auffang = got["raop_sink.pi4.local.192.0.2.77.7000"]
    assert auffang is not None and auffang.ip == "192.0.2.77" and not auffang.shared
    assert got["airplay.v6"] == OutputTraffic(available=False, reason=tr.REASON_IPV6, ip="2001:db8::7")
    assert got["airplay.ohne"] == OutputTraffic(available=False, reason=tr.REASON_NO_IP)
    # JSON-Feld
    data = to_json(rep)
    first = data["targets"][0]["outputs"][0]["traffic"]
    assert set(first) == {
        "available", "reason", "ip", "shared", "tx_kbps", "tx_pps", "rx_pps", "rx_last_s",
        "receiver_silent", "updated_at",
    }  # fmt: skip
    assert first["tx_kbps"] == 8.0 and first["available"] is True
    # ohne Suchdienst: alles „nicht eigener Ausgang“
    none = tr.annotate(report(), t, rule_ips={}, main_pid=None, now=102.5)
    assert {o.traffic.reason for x in none.targets for o in x.outputs if o.traffic} == {tr.REASON_NOT_OWN}


# ---------------------------------------------------------------- Text


def test_format_line_and_rate() -> None:
    assert tr.format_rate(1410.0) == "1,41 Mbit/s"
    assert tr.format_rate(96.4) == "96 kbit/s"
    base = OutputTraffic(available=True, ip=IP, tx_kbps=1410.0, tx_pps=125.0, rx_pps=0.4, rx_last_s=1.0)
    assert tr.format_line(base) == "Übertragung: 1,41 Mbit/s raus · Antworten 0,4/s"
    assert tr.format_line(OutputTraffic(available=False, reason="stale")) is None
    assert tr.format_line(OutputTraffic(available=True, ip=IP)) == (
        "Übertragung: Messung läuft (gleich noch einmal abfragen)"
    )
    silent = replace(base, rx_pps=0.0, rx_last_s=14.2, receiver_silent=True)
    assert tr.format_line(silent) == (
        "Übertragung: 1,41 Mbit/s raus · Antworten 0,0/s – Empfänger antwortet seit 14 s nicht mehr"
    )
    shared = replace(base, shared=True)
    assert "(gemeinsam mit anderen Ausgängen zu 192.0.2.10)" in (tr.format_line(shared) or "")


def test_format_status_shows_traffic_line() -> None:
    t = tr.TrafficTracker()
    t.observe(res(100.0, {}, {}))
    t.observe(res(102.0, {IP: (352_500, 250)}, {IP: (2, 1)}))
    rep = tr.annotate(report(), t, rule_ips={}, main_pid=PID, now=102.5)
    text = format_status(rep)
    assert "    Übertragung: 1,41 Mbit/s raus · Antworten 0,5/s" in text


# ---------------------------------------------------------------- airplayctl status


def _fake_proc(root: Path, pid: int, conf: Path) -> Path:
    """/proc/<pid>/stat und cmdline (``pipewire -c <conf>``) für ``linkstate.rule_ips_of``."""
    base = root / str(pid)
    base.mkdir(parents=True)
    rest = ["S"] + ["0"] * 18 + ["123456"] + ["0"] * 10
    (base / "stat").write_text(f"{pid} (pipewire) " + " ".join(rest) + "\n", encoding="ascii")
    (base / "cmdline").write_bytes(b"/usr/bin/pipewire\0-c\0" + str(conf).encode() + b"\0")
    return root


def test_cmd_status_traffic_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zwei Aufrufe mit verschiedenen Ständen: beim zweiten gibt es eine Rate aus dem Verlauf in XDG_RUNTIME_DIR.
    Ziel-IP der Küche aus der Regel der laufenden Config (192.0.2.77)."""
    import time

    import pwairplay.services.apply as ap

    pid = 951234

    def fake_discover(_ctx: Any, rep: StatusReport, *_a: Any) -> DiscoverStatus:
        return replace(rep.discover, backend="systemd", running=True, pid=pid)

    monkeypatch.setattr(ap, "discover_status", fake_discover)
    tfile = tmp_path / "traffic.json"
    args = build_parser().parse_args(["status", "--json"])
    conf = tmp_path / "discover.conf"
    conf.write_text(
        '        actions = { create-stream = { raop.ip = "192.0.2.77" raop.ip.version = 4 stream.props = '
        '{ node.name = "airplay.kueche" } } }\n',
        encoding="utf-8",
    )
    proc = _fake_proc(tmp_path / "proc", pid, conf)

    def run() -> dict[str, Any]:
        ctx = fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json")
        monkeypatch.setattr(ctx, "paths", fake_paths(tmp_path / "home"))
        out = io.StringIO()
        assert (
            cmd_status(
                args,
                out,
                io.StringIO(),
                make_ctx=lambda: ctx,
                proc_root=proc,
                traffic_file=tfile,
            )
            == 0
        )
        return {
            o["node_name"]: o["traffic"] for t in json.loads(out.getvalue())["targets"] for o in t["outputs"]
        }

    got = run()  # Datei fehlt
    own = {k: v for k, v in got.items() if k.startswith("airplay.")}
    assert own and all(v["available"] is False for v in got.values())
    now = time.time()
    ip = next(v for v in own.values() if v.get("reason") != "no_ip")
    assert ip["reason"] in ("no_data", "ipv6")
    tfile.write_text(json.dumps(doc(now - 2, {}, {})))
    run()
    tfile.write_text(json.dumps(doc(now, {"192.0.2.77": (4000, 40)}, {"192.0.2.77": (100, 2)})))
    got = run()
    kueche = got["airplay.kueche"]
    assert kueche["available"] is True and kueche["tx_pps"] == 20.0 and kueche["rx_pps"] == 1.0
    assert kueche["ip"] == "192.0.2.77"
    assert os.path.exists(tmp_path / "home" / "run" / tr.STATE_NAME)
    # fremde uid im Zähldienst: not_counted
    tfile.write_text(json.dumps(doc(time.time(), {}, {}, uids=[os.getuid() + 1])))
    assert run()["airplay.kueche"]["reason"] == "not_counted"
