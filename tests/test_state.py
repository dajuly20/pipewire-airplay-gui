"""Graph lesen, Ausgänge/Programme zuordnen, StatusReport und JSON-Format (ADR-0001 Abschnitt 5 und 9)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from pwairplay.config import Config, ConfigIssue, ManualTarget, Rules
from pwairplay.model import Label, OutputOwner, OutputState, Reachability, StatusReport, Target
from pwairplay.state import build_status, output_state, report_from_snapshot, to_json
from pwairplay.state.graph import parse_graph
from pwairplay.system.ops import run_sync
from support.fixture_ctx import FIXTURES, SYNTHETIC, add_route, fixture_ctx


def report(cfg: Config | None = None, **kw: Any) -> StatusReport:
    ctx = fixture_ctx(**kw)
    return run_sync(build_status(ctx, cfg or Config()), ctx.loop, timeout=30)


def tmap(rep: StatusReport) -> dict[str, Target]:
    return {t.id: t for t in rep.targets}


# ---------------------------------------------------------------- Graph


def test_parse_graph_fixture() -> None:
    g = parse_graph(json.loads((FIXTURES / "pw-dump.json").read_text(encoding="utf-8")))
    assert g.version == "1.0.5"
    assert g.default_sink == "raop_sink.music-assistant.lan"
    assert g.has_main_discover
    assert g.main_pid == 733375
    assert g.nodes[322].props["node.description"] == "Küche"  # Umlaut aus pw-dump, nicht pactl
    ma = g.nodes[334]
    assert ma.volume == pytest.approx(1.25, abs=0.001)  # channelVolumes 1.95 roh ≈ 125 % (Befund 0a.8)
    assert ma.volume_raw == pytest.approx((1.95, 1.95), abs=0.01)
    assert g.modules[289].args["raop.name"] == "4737AF9D15ED@Onkyo TX-NR575E E6C195 | Music Assistant"
    assert g.modules[29].args == {}  # SPA-JSON mit Kommentar → leer, kein Absturz


def test_volume_cubic_like_wpctl() -> None:
    objs = [
        {
            "id": 1,
            "type": "PipeWire:Interface:Node",
            "info": {
                "state": "idle",
                "props": {},
                "params": {"Props": [{"channelVolumes": [1.95, 1.95], "mute": True}]},
            },
        }
    ]
    n = parse_graph(objs).nodes[1]
    assert n.volume == pytest.approx(1.25, abs=0.001)  # 1.95 roh ≈ 125 %
    assert n.volume_raw == (1.95, 1.95)
    assert n.muted is True


def test_parse_graph_tolerates_removed_objects() -> None:
    g = parse_graph(
        [{"id": 5, "info": None}, {"id": "x"}, {"id": 6, "type": "PipeWire:Interface:Node", "info": {}}]
    )
    assert list(g.nodes) == [6]


@pytest.mark.parametrize(
    ("pw", "state"),
    [
        ("suspended", OutputState.READY),
        ("idle", OutputState.IDLE),
        ("running", OutputState.STREAMING),
        ("error", OutputState.ERROR),
        ("creating", OutputState.READY),
    ],
)
def test_output_state_mapping(pw: str, state: OutputState) -> None:
    assert output_state(pw) == state


# ---------------------------------------------------------------- Bericht aus den Fixtures 16:20


def test_report_fixture_targets_and_addresses() -> None:
    rep = report()
    t = tmap(rep)
    assert len(rep.targets) == 7  # Akzeptanz S1-4: 7 Ziele
    ma_ids = [i for i in t if i.endswith("music-assistant")]
    assert len(ma_ids) == 4
    for i in ma_ids:
        a = t[i].address
        assert a.used == "192.168.188.197" and a.state.value == "repaired", i
        assert a.rejected == {"172.17.0.1": "local"}
    k = t["kueche"]
    assert k.name == "Küche" and k.address.used == "192.168.188.77" and k.address.state.value == "ok"
    assert k.address.rejected == {"fe80::2483:29ca:123c:88e4": "link_local"}
    assert all(":" not in (x.address.used or "") for x in rep.targets)  # keine fe80/IPv6 in used
    assert [x.name for x in rep.targets] == sorted((x.name for x in rep.targets), key=str.casefold)


def test_report_fixture_outputs_mapped_and_legacy() -> None:
    rep = report()
    t = tmap(rep)
    (out,) = t["kueche"].outputs
    assert out.node_id == 322 and out.owner == OutputOwner.LEGACY_MAIN and out.client_pid == 733375
    assert out.state == OutputState.READY and out.pw_state == "suspended"
    assert [o.node_id for o in t["onkyo-tx-nr575e-e6c195-music-assistant"].outputs] == [334]
    assert [o.node_id for o in t["onkyo-tx-nr575e-e6c195"].outputs] == [69]
    assert all(x.label == Label.READY for x in rep.targets)
    assert all(x.reachable == Reachability.UNKNOWN for x in rep.targets)
    codes = [i.code for i in rep.issues]
    assert codes[0] == "legacy_main_discover"
    unmapped = [i for i in rep.issues if i.code == "unmapped_output"]
    assert [i.params["node_name"] for i in unmapped] == ["raop_sink.music-assistant.lan"]
    bad = {(i.target_id, i.params["address"]) for i in rep.issues if i.code == "output_bad_address"}
    assert ("kueche", "fe80::2483:29ca:123c:88e4") in bad
    assert ("onkyo-tx-nr575e-e6c195-music-assistant", "172.17.0.1") in bad
    assert rep.discover.legacy_main_discover is True
    assert rep.discover.legacy_services == ("raop-music-assistant.service",)
    assert "legacy_service" in codes
    assert rep.pipewire_version == "1.0.5"


def test_umlaut_survives_json_roundtrip() -> None:
    text = json.dumps(to_json(report()), ensure_ascii=False)
    data = json.loads(text)
    names = {t["name"] for t in data["targets"]}
    assert {"Küche", "Küche | Music Assistant"} <= names
    assert "E45F01642431@Küche" in {t["service_name"] for t in data["targets"]}


# ---------------------------------------------------------------- JSON-Schema (ADR-0001 Abschnitt 9)

TOP = {"schema_version", "generated_at", "host", "pipewire_version", "discover", "targets", "issues"}
DISCOVER = {
    "backend",
    "running",
    "pid",
    "config_path",
    "config_current",
    "restart_expected_until",
    "legacy_main_discover",
    "legacy_services",
}
TARGET = {
    "id",
    "name",
    "service_name",
    "hostname",
    "port",
    "found",
    "hidden",
    "renamed",
    "address",
    "reachable",
    "outputs",
    "programs",
    "label",
    "legacy_outputs",  # S2-17b
}
ADDRESS = {"reported", "rejected", "used", "source", "state", "candidates"}
OUTPUT = {
    "node_id",
    "node_name",
    "description",
    "state",
    "pw_state",
    "owner",
    "client_pid",
    "volume",
    "muted",
    "is_default",
}
PROGRAM = {"node_id", "app_name", "app_id", "binary", "pid", "media_name", "pw_state", "mpris"}
ISSUE = {"code", "message", "target_id", "params"}


def test_json_schema_fields() -> None:
    ctx = fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json")
    data = to_json(run_sync(build_status(ctx, Config()), ctx.loop, timeout=30))
    json.dumps(data)  # serialisierbar
    assert set(data) == TOP
    assert data["schema_version"] == 1
    assert data["generated_at"] == "2026-12-05T16:30:00+01:00"
    assert data["host"] == "julian-Precision-7560-3000"
    assert set(data["discover"]) == DISCOVER
    assert data["discover"]["config_path"].endswith("pipewire-airplay-gui-test/state/discover.conf") or data[
        "discover"
    ]["config_path"].endswith("state/discover.conf")
    for t in data["targets"]:
        assert set(t) == TARGET
        assert set(t["address"]) == ADDRESS
        assert all(isinstance(v, str) for v in t["address"]["rejected"].values())
        for o in t["outputs"]:
            assert set(o) >= OUTPUT and set(o) - OUTPUT == {"volume_raw", "link", "link_reason", "traffic"}
            assert o["link"] in ("connected", "not_connected", "unknown")
        for p in t["programs"]:
            assert set(p) == PROGRAM
    for i in data["issues"]:
        assert set(i) == ISSUE and isinstance(i["message"], str) and i["message"]
    enums = {(t["found"], t["label"], t["reachable"], t["address"]["state"]) for t in data["targets"]}
    for found, label, reach, state in enums:
        assert found in {"found", "missing", "manual"}
        assert label in {"streaming", "paused", "ready", "busy", "unreachable", "missing", "hidden", "error"}
        assert reach in {"reachable", "busy", "auth", "no_rtsp", "unreachable", "unknown"}
        assert state in {"ok", "repaired", "manual", "unusable"}


# ---------------------------------------------------------------- Ausgang-Zustände (synthetisch)


def test_output_states_and_programs_synthetic() -> None:
    rep = report(pw_dump=SYNTHETIC / "pw-dump-streaming.json")
    t = tmap(rep)
    ma = t["onkyo-tx-nr575e-e6c195-music-assistant"]
    (o,) = ma.outputs
    assert (o.state, o.owner, o.client_pid, o.is_default) == (
        OutputState.STREAMING,
        OutputOwner.OWN,
        951234,
        True,
    )
    assert o.volume == pytest.approx(0.3)
    assert ma.label == Label.STREAMING
    (prog,) = ma.programs  # zwei Links, ein Programm
    assert (prog.app_name, prog.pid, prog.binary, prog.media_name, prog.pw_state) == (
        "Google Chrome",
        740034,
        "chrome",
        "Playback",
        "running",
    )
    sony = t["sony-wohnzimmer"]
    assert sony.outputs[0].state == OutputState.IDLE and sony.label == Label.PAUSED
    assert sony.programs[0].app_id == "org.mozilla.firefox"
    assert t["sony-wohnzimmer-music-assistant"].label == Label.ERROR
    kueche = t["kueche"]
    assert {o.owner for o in kueche.outputs} == {OutputOwner.OWN, OutputOwner.LEGACY_MAIN}
    assert kueche.label == Label.READY
    assert t["kueche-music-assistant"].label == Label.MISSING  # gefunden, aber kein Ausgang
    dup = [i for i in rep.issues if i.code == "duplicate_output"]
    assert [(i.target_id, i.params["count"]) for i in dup] == [("kueche", "2")]
    assert any(i.code == "unmapped_output" and "unbekannt" in i.params["node_name"] for i in rep.issues)


# ---------------------------------------------------------------- Regeln und eigene Ziele


def test_hide_and_rename_and_manual_target() -> None:
    cfg = Config(
        rules=Rules(
            hide=("*lars boxen*",),
            rename={"Onkyo TX-NR575E*| Music Assistant": "Wohnzimmer (Weiterleitung)"},
            address={"music": "192.168.188.197"},
        ),
        targets=(ManualTarget(id="testbox", name="Testbox", port=5000, ip="192.168.188.99"),),
    )
    ctx = fixture_ctx()
    add_route(ctx.runner, "192.168.188.99", {"dst": "192.168.188.99", "dev": "enx5c857e3ef31e"})  # type: ignore[arg-type]
    t = tmap(run_sync(build_status(ctx, cfg), ctx.loop, timeout=30))
    assert t["speaker-lars-boxen-music-assistant"].hidden
    assert t["speaker-lars-boxen-music-assistant"].label == Label.HIDDEN
    w = t["onkyo-tx-nr575e-e6c195-music-assistant"]
    assert (w.name, w.renamed) == ("Wohnzimmer (Weiterleitung)", True)
    assert (w.address.source, w.address.state) == ("config", "manual")  # rules.address, .local ergänzt
    box = t["testbox"]
    assert (box.found, box.address.used, box.address.source, box.address.state) == (
        "manual",
        "192.168.188.99",
        "target",
        "manual",
    )
    assert box.service_name is None and box.label == Label.MISSING


def test_manual_address_issues() -> None:
    cfg = Config(rules=Rules(address={"music.local": "172.17.0.1"}))
    rep = report(cfg)
    codes = {(i.code, i.target_id) for i in rep.issues}
    assert ("manual_address_invalid", "onkyo-tx-nr575e-e6c195-music-assistant") in codes
    assert ("manual_address_differs", "onkyo-tx-nr575e-e6c195-music-assistant") in codes


def test_reserved_manual_id_wins() -> None:
    cfg = Config(targets=(ManualTarget(id="kueche", name="Andere Küche", port=5000, host="x.local"),))
    t = tmap(report(cfg))
    assert t["kueche"].found == "manual"
    assert t["kueche-2"].service_name == "E45F01642431@Küche"


# ---------------------------------------------------------------- Fehlerfälle


def test_pipewire_unavailable_still_reports_targets() -> None:
    ctx = fixture_ctx()
    ctx.runner.add(("pw-dump",), "", returncode=1, stderr="failed to connect")  # type: ignore[attr-defined]
    rep = run_sync(build_status(ctx, Config()), ctx.loop, timeout=30)
    assert len(rep.targets) == 7
    assert all(not t.outputs and t.label == Label.MISSING for t in rep.targets)
    assert rep.issues[0].code == "pipewire_unavailable"
    assert rep.pipewire_version is None


def test_avahi_unavailable_still_reports_outputs() -> None:
    rep = report(avahi_unavailable=True)
    assert rep.targets == ()
    codes = [i.code for i in rep.issues]
    assert "avahi_unavailable" in codes
    assert codes.count("unmapped_output") == 8  # alle RAOP-Ausgänge ohne Funde


def test_config_issues_passed_through() -> None:
    ctx = fixture_ctx()
    ci = ConfigIssue("config_invalid", "rules", "config.yaml", "error", {"detail": "kaputt"})
    rep = run_sync(build_status(ctx, Config(), config_issues=[ci]), ctx.loop, timeout=30)
    assert rep.issues[1].code == "config_invalid" and "kaputt" in rep.issues[1].message


def test_report_from_snapshot_is_pure() -> None:
    from pwairplay.state import Snapshot
    from pwairplay.system.fake import FIXED_NOW

    rep = report_from_snapshot(Snapshot(now=FIXED_NOW, host="h"), Config())
    assert rep.targets == () and rep.issues == () and rep.discover.backend == "none"


@pytest.mark.parametrize(
    ("name", "host", "ip", "port"),
    [
        ("raop_sink.music.local.172.17.0.1.7331", "music.local", "172.17.0.1", "7331"),
        (
            "raop_sink.pi4remoteAudioSink.local.fe80::2483:29ca:123c:88e4.7000",
            "pi4remoteAudioSink.local",
            "fe80::2483:29ca:123c:88e4",
            "7000",
        ),
        ("raop_sink.a.b.c.local.10.0.0.1.5000", "a.b.c.local", "10.0.0.1", "5000"),
    ],
)
def test_node_name_regex(name: str, host: str, ip: str, port: str) -> None:
    from pwairplay.state import NODE_NAME_RE

    m = NODE_NAME_RE.match(name)
    assert m is not None and (m["host"], m["ip"], m["port"]) == (host, ip, port)
    assert NODE_NAME_RE.match("raop_sink.music-assistant.lan") is None


@pytest.mark.parametrize(
    "name",
    [
        "raop_sink.h.local.::ffff:192.168.1.5.7000",  # IPv4-mapped IPv6
        "raop_sink.h.local.fe80::1%wlp2s0.7000",  # mit Zonen-Index
    ],
)
def test_node_name_regex_unmapped_documented(name: str) -> None:
    """Dokumentiert (Review S1-5): diese Namen zerlegt die Regex nicht → Issue ``unmapped_output``.

    raop-sink erzeugt sie bei ipv4_only nicht; eigene Ausgänge heißen ohnehin ``airplay.<id>``.
    """
    from pwairplay.state import NODE_NAME_RE, Snapshot
    from pwairplay.system.fake import FIXED_NOW

    assert NODE_NAME_RE.match(name) is None
    node = {
        "id": 70,
        "type": "PipeWire:Interface:Node",
        "info": {"state": "suspended", "props": {"node.name": name, "media.class": "Audio/Sink"}},
    }
    rep = report_from_snapshot(Snapshot(FIXED_NOW, "h", graph=parse_graph([node])), Config())
    assert [(i.code, i.params["node_name"]) for i in rep.issues] == [("unmapped_output", name)]


def test_identity_recognized_issue() -> None:
    from datetime import datetime, timezone

    from pwairplay.model import Fingerprint, KnownTarget, TargetId

    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    old = KnownTarget(
        TargetId("wohnzimmer"),
        Fingerprint(
            "onkyo tx-nr575e e6c195 | music assistant", 7331, "d5369777-music-assistant.local", "e17dac19ed2c"
        ),
        t0,
        t0,
    )
    ctx = fixture_ctx()
    rep = run_sync(build_status(ctx, Config(), known=[old]), ctx.loop, timeout=30)
    (issue,) = [i for i in rep.issues if i.code == "identity_recognized"]
    assert issue.target_id == "wohnzimmer"
    assert issue.params["changes"] == (
        "hostname: d5369777-music-assistant.local → music.local; prefix: e17dac19ed2c → 4737af9d15ed"
    )
    assert "wiedererkannt" in issue.message
    assert "wohnzimmer" in tmap(rep)
