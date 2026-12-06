"""S3-1 „Ton bricht nie weg“: automatische Neustarts nur in Ruhe, Routing über jeden Neustart retten, TEARDOWN vor
dem Neustart (suspend-sink), AirCast-Brücken-Duplikate. Nur FakeRunner/Fixtures – nichts am echten System.

Adressen in diesem Test nur aus 192.0.2.0/24 (Dokumentationsnetz), keine echten Geräte-Daten.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from pwairplay.cli import apply_json, format_apply
from pwairplay.config import load as load_config
from pwairplay.errors import PwairplayError
from pwairplay.model import (
    AddressInfo,
    AddressState,
    Fingerprint,
    Found,
    KnownTarget,
    Label,
    RaopAnnouncement,
    Reachability,
    Target,
    TargetId,
)
from pwairplay.services import ensure as ens
from pwairplay.services import routing
from pwairplay.services.apply import apply
from pwairplay.services.discover import DISCOVER_UNIT
from pwairplay.services.hide_now import apply_pending, pending_reason
from pwairplay.services.visibility import bridge_duplicates
from pwairplay.state.graph import parse_graph
from pwairplay.system.command import CommandResult
from support.fixture_ctx import add_route
from test_apply import Sim, make

FALLBACK = "alsa_output.pci-0000_00_1f.3.analog-stereo"  # im Fixture vorhanden (id 89)
FALLBACK_ID = 89
BRIDGE_IP = "192.0.2.178"
BRIDGE_HOST = "a0d7b954-aircast.local"


@dataclass
class Stream:
    serial: int
    app: str
    sink: str | None  # node.name des Ausgangs; None = Rückfall auf den lokalen Ausgang
    state: str = "running"
    muted: bool = False
    linked: bool = True  # False: pausierter Stream ganz ohne Link
    pid: int | None = None  # application.process.id


@dataclass
class RSim(Sim):
    """Sim aus test_apply plus Streams mit ``object.serial`` (auch pausiert), Rückfall beim Neustart wie live am
    06.12. (Streams und Standard landen auf dem lokalen Ausgang und kommen nicht von selbst zurück),
    ``pactl move-sink-input`` und ``pactl suspend-sink``."""

    pstreams: list[Stream] = field(default_factory=list)
    suspended: list[str] = field(default_factory=list)
    moves: list[tuple[int, str]] = field(default_factory=list)
    drop_after_restart: set[str] = field(default_factory=set)
    unmapped: list[str] = field(
        default_factory=list
    )  # Ausgänge der Auffangregel (raop_sink.…, eigener Prozess)
    move_ignored: bool = False
    #: Review K6: jeder Neustart vergibt neue IDs und Serials für die eigenen Ausgänge
    gen: int = 0
    #: gemerkte Ziele in Metadaten ``default``: Stream-Serial → Wert (target.node)
    meta_targets: dict[int, str] = field(default_factory=dict)
    meta_key: str = "target.node"
    #: Review S1: nach so vielen ``systemctl show`` der Unit wechselt die MainPID (fremder Neustart)
    bump_pid_after_shows: int | None = None
    shows: int = 0
    dump_fail: bool = False
    #: Review S4: so viele Sekunden (simuliert) dauert ein pactl suspend-sink
    suspend_cost_s: float = 0.0

    def node_id(self, name: str) -> int:
        return self.node_ids.setdefault(name, 901 + 100 * self.gen + len(self.node_ids))

    def dump(self) -> str:
        objs: list[dict[str, Any]] = json.loads(super().dump())
        for o in objs:
            props = (o.get("info") or {}).get("props") or {} if isinstance(o.get("info"), dict) else {}
            if o.get("type") == "PipeWire:Interface:Node" and props.get("client.id") == 900:
                props["object.serial"] = int(o["id"]) + 50000
        ids = {
            str(o["info"]["props"].get("node.name")): int(o["id"])
            for o in objs
            if o.get("type") == "PipeWire:Interface:Node"
        }
        if self.active and not self.failed:
            for i, name in enumerate(self.unmapped):
                nid = 950 + i
                ids[name] = nid
                objs.append(
                    {
                        "id": nid,
                        "type": "PipeWire:Interface:Node",
                        "info": {
                            "state": "suspended",
                            "props": {
                                "node.name": name,
                                "node.description": "Gerät " + str(i),
                                "media.class": "Audio/Sink",
                                "client.id": 900,
                                "airplay.managed": True,
                            },
                        },
                    }
                )
        busy = {st.sink for st in self.pstreams if st.state == "running"}
        for o in objs:
            if o.get("type") == "PipeWire:Interface:Node" and o["info"]["props"].get("node.name") in busy:
                o["info"]["state"] = "running"
        if self.meta_targets:
            objs.append(
                {
                    "id": 2900,
                    "type": "PipeWire:Interface:Metadata",
                    "props": {"metadata.name": "default"},
                    "metadata": [
                        {"subject": 3000 + i, "key": self.meta_key, "value": self.meta_targets[st.serial]}
                        for i, st in enumerate(self.pstreams)
                        if st.serial in self.meta_targets
                    ],
                }
            )
        for i, st in enumerate(self.pstreams):
            sid = 3000 + i
            objs.append(
                {
                    "id": sid,
                    "type": "PipeWire:Interface:Node",
                    "info": {
                        "state": st.state,
                        "props": {
                            "node.name": st.app,
                            "media.class": "Stream/Output/Audio",
                            "application.name": st.app,
                            "object.serial": st.serial,
                            **({"application.process.id": st.pid} if st.pid else {}),
                        },
                        "params": {"Props": [{"channelVolumes": [1.0, 1.0], "mute": st.muted}]},
                    },
                }
            )
            dst = ids.get(st.sink or "", FALLBACK_ID)
            if not st.linked:
                continue
            objs.append(
                {
                    "id": sid + 1000,
                    "type": "PipeWire:Interface:Link",
                    "info": {"output-node-id": sid, "input-node-id": dst, "state": "active"},
                }
            )
        return json.dumps(objs)

    def handle(self, key: tuple[str, ...]) -> CommandResult | None:
        if key == ("pw-dump",) and self.dump_fail:
            return CommandResult(key, 1, "", "kaputt")
        if key[:2] == ("pactl", "suspend-sink"):
            self.ctx.loop.time += self.suspend_cost_s  # type: ignore[attr-defined]
            self.suspended.append(key[2])
            return CommandResult(key, 0, "", "")
        if key[:2] == ("pactl", "move-sink-input"):
            self.moves.append((int(key[2]), key[3]))
            if not self.move_ignored:
                for st in self.pstreams:
                    if st.serial == int(key[2]):
                        st.sink = key[3]
            return CommandResult(key, 0, "", "")
        restarting = key[:3] == ("systemctl", "--user", "restart") and key[3] == DISCOVER_UNIT
        if key[:3] == ("systemctl", "--user", "show") and key[-1] == DISCOVER_UNIT:
            self.shows += 1
            if self.bump_pid_after_shows is not None and self.shows > self.bump_pid_after_shows:
                self.pid += 7
                self.bump_pid_after_shows = None
        if restarting:
            self.gen += 1
            self.node_ids.clear()
        res = super().handle(key)
        if restarting:
            # Live 06.12.: alles fällt auf den lokalen Ausgang, nichts kommt von selbst zurück.
            for st in self.pstreams:
                if st.sink and st.sink.startswith(("airplay.", "raop_sink.")):
                    st.sink = None
            if self.default and self.default.startswith("airplay."):
                self.default = FALLBACK
            self.nodes = [n for n in self.nodes if n not in self.drop_after_restart]
        return res


def rmake(tmp: Path, **kw: Any) -> tuple[Any, RSim]:
    ctx, _old = make(tmp)  # nur für ctx/Paths; Sim wird ersetzt
    sim = RSim(ctx, active=True, pid=10, **kw)
    return ctx, sim


def settle(ctx: Any, sim: RSim) -> str:
    """Erstes apply (wie nach der Einrichtung); liefert einen eigenen Ausgang."""
    res = apply(ctx, yes=True)
    assert res.ok, res.error
    sim.calls.clear()
    return sorted(sim.nodes)[0]


def stale(ctx: Any) -> None:
    """Config veraltet (z. B. neues Gerät) → apply will neu starten."""
    ctx.paths.discover_conf.write_text("# veraltet\n", encoding="utf-8")


def restarts(sim: RSim) -> list[tuple[str, ...]]:
    return [v for v in sim.verbs() if v[0] in ("restart", "start")]


# ---------------------------------------------------------------- 1. automatische Neustarts strenger


def test_auto_defers_when_paused_stream_on_airplay(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused")]
    stale(ctx)
    res = apply(ctx, yes=True, auto=True)
    assert res.ok and res.deferred and res.deferred_reason == "airplay_in_use"
    assert restarts(sim) == [] and sim.suspended == []
    assert [(u.kind, u.app) for u in res.in_use] == [("stream", "Google Chrome")]
    assert ctx.paths.discover_conf.read_text(encoding="utf-8") != "# veraltet\n"  # Config geschrieben
    assert apply_pending(ctx, 110) and (pending_reason(ctx) or "").startswith("auto airplay_in_use")
    assert res.missing_outputs == []
    js = apply_json(res)
    assert js["deferred"] is True and js["deferred_reason"] == "airplay_in_use"
    assert js["in_use"][0]["app"] == "Google Chrome"  # type: ignore[index]
    assert "kein Neustart: über AirPlay läuft gerade etwas" in format_apply(res)

    # In Ruhe: nächstes auto-apply holt den Neustart nach (ausstehend).
    sim.pstreams = []
    sim.calls.clear()
    res2 = apply(ctx, yes=True, auto=True)
    assert res2.ok and res2.restarted and res2.deferred_reason is None
    assert restarts(sim) == [("restart", DISCOVER_UNIT)]
    assert not apply_pending(ctx)


def test_auto_defers_when_default_is_own_output(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.default = out
    stale(ctx)
    res = apply(ctx, yes=True, auto=True)
    assert res.deferred_reason == "airplay_in_use" and restarts(sim) == []
    assert [u.kind for u in res.in_use] == ["default"]


def test_manual_apply_still_restarts_with_silent_stream(tmp_path: Path) -> None:
    """Manuell („Neu einlesen“) zählt weiter nur hörbarer Ton (S2-16); stumm → Neustart erlaubt."""
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4711, "Google Chrome", out, muted=True)]
    stale(ctx)
    res = apply(ctx, yes=True)
    assert res.ok and res.restarted and res.deferred_reason is None


def test_auto_unreadable_graph_counts_as_in_use() -> None:
    assert [u.kind for u in routing.in_use(None, 10)] == ["unreadable"]


# ---------------------------------------------------------------- 2. Routing über jeden Neustart retten


def test_restart_restores_default_and_streams_and_suspends_first(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.default = out
    sim.pstreams = [
        Stream(4711, "Google Chrome", out, state="paused"),
        Stream(4712, "Claude", out, muted=True),
        Stream(4713, "Spotify", None),  # lag schon lokal: wird nicht angefasst
    ]
    stale(ctx)
    res = apply(ctx, yes=True, force=True)
    assert res.ok and res.restarted, res.error
    # Reihenfolge: suspend-sink vor dem Neustart; nur der laufende Ausgang (Claude, stumm)
    idx_susp = sim.calls.index(("pactl", "suspend-sink", out, "1"))
    idx_restart = sim.calls.index(("systemctl", "--user", "restart", DISCOVER_UNIT))
    assert idx_susp < idx_restart and res.suspended == [out]
    assert res.routing_saved is not None and res.routing_saved.default_sink == out
    assert {r.serial for r in res.routing_saved.streams} == {4711, 4712}
    assert sim.default == out
    assert sorted(sim.moves) == [(4711, out), (4712, out)]
    assert {(o.kind, o.serial, o.action) for o in res.routing_restored} == {
        ("default", None, "restored"),
        ("stream", 4711, "restored"),
        ("stream", 4712, "restored"),
    }
    assert res.routing_failed == []
    assert all(o.sink_state is not None for o in res.routing_restored)
    text = format_apply(res)
    assert "zurückgeholt: Standardausgang" in text and "RTSP-TEARDOWN" in text
    js = apply_json(res)
    assert js["routing_saved"]["default_sink"] == out  # type: ignore[index]
    assert len(js["routing_restored"]) == 3  # type: ignore[arg-type]
    sim.assert_audio_untouched()


def test_restore_reports_missing_sink_and_does_not_guess(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused")]
    sim.drop_after_restart = {out}
    stale(ctx)
    res = apply(ctx, yes=True, wait_s=3)
    assert res.ok and res.restarted
    assert sim.moves == []
    assert [(o.reason, o.serial) for o in res.routing_failed] == [("sink_missing", 4711)]
    assert any("nicht nach" in w and out in w for w in res.warnings)


def test_restore_not_confirmed_is_reported(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused")]
    sim.move_ignored = True
    stale(ctx)
    res = apply(ctx, yes=True)
    assert [o.reason for o in res.routing_failed] == ["not_confirmed"]


def test_gone_stream_is_no_failure(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused")]
    snap = routing.snapshot(routing.read_graph(ctx), sim.pid)
    sim.pstreams = []
    rr = routing.restore(ctx, snap, wait_s=1)
    assert rr.failed == [] and [r.serial for r in rr.gone] == [4711]


def test_rollback_also_tries_to_restore(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused")]
    sim.fail_start = True
    stale(ctx)
    res = apply(ctx, yes=True, wait_s=3)
    assert res.rolled_back
    assert res.routing_saved is not None and not res.routing_saved.empty
    assert [o.serial for o in res.routing_failed] == [4711]  # Dienst kaputt → Ausgang fehlt, gemeldet


def test_snapshot_and_in_use_see_metadata_target_without_link() -> None:
    g = parse_graph(
        [
            {"id": 1, "type": "PipeWire:Interface:Client", "info": {"props": {"pipewire.sec.pid": 10}}},
            {
                "id": 5,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "suspended",
                    "props": {"node.name": "airplay.kueche", "media.class": "Audio/Sink", "client.id": 1,
                              "object.serial": 55},
                },
            },
            {
                "id": 7,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "state": "paused",
                    "props": {"node.name": "x", "media.class": "Stream/Output/Audio", "object.serial": 77,
                              "application.name": "Firefox"},
                },
            },
            {
                "id": 9,
                "type": "PipeWire:Interface:Metadata",
                "props": {"metadata.name": "default"},
                "metadata": [{"subject": 7, "key": "target.object", "value": "55"}],
            },
        ]
    )  # fmt: skip
    snap = routing.snapshot(g, 10)
    assert [(r.serial, r.sink_name) for r in snap.streams] == [(77, "airplay.kueche")]
    assert [u.app for u in routing.in_use(g, 10)] == ["Firefox"]
    # anderer Prozess mit eigenem Client: nicht unser Ausgang; MainPID ohne Client im Graphen: unbestimmbar
    assert [u.kind for u in routing.in_use(g, 11)] == ["unreadable"]


# ---------------------------------------------------------------- TEARDOWN / Neu verbinden


def test_reconnect_output_only_own_sink(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    assert routing.reconnect_output(ctx, out) is None
    assert sim.suspended == [out]
    err = routing.reconnect_output(ctx, FALLBACK)
    assert err is not None and sim.suspended == [out]


def test_suspend_failure_is_only_a_warning(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [Stream(4712, "Claude", out, muted=True)]
    stale(ctx)
    orig = sim.handle

    def failing(key: tuple[str, ...]) -> CommandResult | None:
        if key[:2] == ("pactl", "suspend-sink"):
            return CommandResult(key, 1, "", "Failure: kaputt")
        return orig(key)

    sim.handle = failing  # type: ignore[method-assign]
    res = apply(ctx, yes=True, force=True)
    assert res.ok and res.restarted and res.suspended == []
    assert any("nicht suspendiert" in w and out in w for w in res.warnings)


# ---------------------------------------------------------------- 3. AirCast-Brücken-Duplikate


def _target(tid: str, service: str, host: str) -> Target:
    return Target(
        id=TargetId(tid),
        name=service.partition("@")[2],
        service_name=service,
        hostname=host,
        port=5000,
        found=Found.FOUND,
        hidden=False,
        renamed=False,
        address=AddressInfo((), {}, None, None, AddressState.OK),
        reachable=Reachability.UNKNOWN,
        outputs=(),
        programs=(),
        label=Label.READY,
    )


def test_bridge_duplicates_rules() -> None:
    onkyo = _target("onkyo", "AA@Onkyo TX", "onkyo.local")
    plus = _target("onkyo-2", "BB@Onkyo TX+", BRIDGE_HOST)
    lone = _target("kitchen", "CC@Kitchen speaker", "ff00aa-aircast.local")
    plus_no_host = _target("tv-2", "DD@TV+", "tv-bridge.local")
    tv = _target("tv", "EE@tv", "tv.local")
    assert [t.id for t in bridge_duplicates([onkyo, plus, lone, plus_no_host, tv])] == ["onkyo-2", "tv-2"]
    # Brücke ohne Original: einziger Weg zum Gerät → kein Duplikat
    assert bridge_duplicates([plus]) == []
    # Original im Standby, aber aus state.json bekannt
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    kt = KnownTarget(TargetId("onkyo"), Fingerprint("onkyo tx", 5000, "onkyo.local", "aa"), now, now)
    assert [t.id for t in bridge_duplicates([plus], [kt], now=now)] == ["onkyo-2"]
    assert bridge_duplicates([plus], [kt]) == []  # ohne now keine Originale aus state.json
    old = KnownTarget(
        TargetId("onkyo"), Fingerprint("onkyo tx", 5000, "onkyo.local", "aa"), now, now - timedelta(days=31)
    )
    assert bridge_duplicates([plus], [old], now=now) == []  # zu lange nicht gesehen
    # „aircast“ nur als Label des Rechnernamens
    fake = _target("onkyo-3", "FF@Onkyo TX", "myaircastbox.local")
    assert bridge_duplicates([onkyo, fake]) == []
    # Brücke selbst in state.json zählt nicht als Original
    kb = KnownTarget(
        TargetId("kitchen"), Fingerprint("kitchen speaker", 5000, "ff00aa-aircast.local", "cc"), now, now
    )
    assert bridge_duplicates([lone], [kb], now=now) == []


def _add_bridge(ctx: Any) -> None:
    ctx.avahi.announcements.append(
        RaopAnnouncement(
            interface="enx5c857e3ef31e",
            protocol="IPv4",
            service_name="AABBCCDDEEFF@Onkyo TX-NR575E E6C195+",
            hostname=BRIDGE_HOST,
            address=BRIDGE_IP,
            port=5000,
            txt={},
        )
    )
    add_route(ctx.runner, BRIDGE_IP, {"dst": BRIDGE_IP, "dev": "enx5c857e3ef31e"})


def _bridge_id(res: Any) -> str:
    assert len(res.bridge_hidden) == 1, res.bridge_hidden
    return str(res.bridge_hidden[0])


def test_new_bridge_is_hidden_by_default_and_needs_no_auto_restart(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    _add_bridge(ctx)
    res = apply(ctx, yes=True, auto=True)
    bid = _bridge_id(res)
    assert res.ok and res.deferred_reason == "bridge_only", (res.deferred_reason, res.error)
    assert restarts(sim) == [] and sim.suspended == []
    assert bid in load_config(ctx.paths).config.rules.hide_ids  # ★ aus, in settings.yaml
    assert any(c.id == bid for c, why in res.plan.skipped if why == "hidden")
    assert (pending_reason(ctx) or "").startswith("auto bridge_only")
    assert "Brücken-Duplikat (AirCast) ausgeblendet" in format_apply(res)

    # Noch einmal auto: weiterhin kein Neustart nur für die Brücke.
    sim.calls.clear()
    res2 = apply(ctx, yes=True, auto=True)
    assert res2.deferred_reason == "bridge_only" and res2.bridge_hidden == [] and restarts(sim) == []

    # Manuell (Neu einlesen) holt den Neustart nach.
    res3 = apply(ctx, yes=True)
    assert res3.restarted and not apply_pending(ctx)


def test_bridge_dry_run_writes_nothing(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    _add_bridge(ctx)
    res = apply(ctx, yes=False, auto=True)
    _bridge_id(res)
    assert not (ctx.paths.config_dir / "settings.yaml").exists()


def test_bridge_shown_again_by_user_stays_shown(tmp_path: Path) -> None:
    from pwairplay.services.visibility import set_hidden

    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    _add_bridge(ctx)
    bid = _bridge_id(apply(ctx, yes=True))
    set_hidden(ctx, [bid], False)
    res = apply(ctx, yes=True)
    assert res.bridge_hidden == []  # schon bekannt: nicht wieder ausblenden
    assert bid not in load_config(ctx.paths).config.rules.hide_ids


def test_bridge_plus_real_change_restarts_when_idle(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    _add_bridge(ctx)
    stale(ctx)  # zusätzlich eine echte Änderung
    res = apply(ctx, yes=True, auto=True)
    assert res.restarted and res.deferred_reason is None


# ---------------------------------------------------------------- ensure --refresh (JSON für den Tray)


def test_ensure_refresh_deferred_json(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.default = out
    sim.unmapped = ["raop_sink.neu.local.192.0.2.10.7000"]
    add_route(ctx.runner, "192.0.2.10", {"dst": "192.0.2.10", "dev": "enx5c857e3ef31e"})
    stale(ctx)
    res = ens.ensure(ctx, refresh=True)
    assert res.ok, res.error
    data = ens.to_json(res)
    assert data["refresh_deferred"] is True and data["deferred_reason"] == "airplay_in_use"
    assert data["refreshed"] is False
    assert data["new_devices"] == [{"node_name": "raop_sink.neu.local.192.0.2.10.7000", "name": "Gerät 0"}]
    assert data["in_use"][0]["kind"] == "default"
    assert any("sobald nichts über AirPlay läuft" in h for h in data["hints"])
    assert restarts(sim) == []

    # Später in Ruhe: ensure --refresh holt nach, auch ohne neue Ausgänge (Neustart steht aus).
    sim.default = FALLBACK
    sim.unmapped = []
    sim.calls.clear()
    res2 = ens.ensure(ctx, refresh=True)
    assert res2.refreshed and ens.to_json(res2)["refresh_deferred"] is False
    assert restarts(sim) == [("restart", DISCOVER_UNIT)]


def test_ensure_refresh_bridge_only(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    _add_bridge(ctx)
    sim.unmapped = [f"raop_sink.{BRIDGE_HOST}.{BRIDGE_IP}.5000"]
    res = ens.ensure(ctx, refresh=True)
    data = ens.to_json(res)
    assert data["deferred_reason"] == "bridge_only" and data["new_devices"] == []
    assert data["bridge_outputs"] == sim.unmapped and len(data["bridge_hidden"]) == 1
    assert restarts(sim) == []
    # Nur Brücke ausstehend: kein Nachholen per ensure --refresh ohne neue Ausgänge
    sim.unmapped = []
    sim.calls.clear()
    ens.ensure(ctx, refresh=True)
    assert restarts(sim) == []


# ---------------------------------------------------------------- Review S3-1 (B1, S1–S5, K4–K6)


def test_b1_stream_on_foreign_sink_with_stale_metadata_is_not_ours(tmp_path: Path) -> None:
    """Link auf einen fremden Ausgang + veraltetes target.node (nackte ID bzw. Serial des eigenen Ausgangs)."""
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    own_id = sim.node_id(out)
    sim.pstreams = [Stream(4711, "Google Chrome", None)]  # spielt lokal (fremder Ausgang)
    for value in (str(own_id), str(own_id + 50000), out):
        sim.meta_targets = {4711: value}
        g = routing.read_graph(ctx)
        assert routing.snapshot(g, sim.pid).streams == ()
        assert routing.in_use(g, sim.pid) == []
    stale(ctx)
    res = apply(ctx, yes=True)
    assert res.restarted and sim.moves == [] and res.routing_restored == []
    sim.calls.clear()
    stale(ctx)
    res2 = apply(ctx, yes=True, auto=True)
    assert res2.restarted and res2.deferred_reason is None  # nicht für immer aufgeschoben


def test_b1_unlinked_stream_counts_only_by_serial_or_name(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    own_id = sim.node_id(out)
    sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused", linked=False)]
    sim.meta_targets = {4711: str(own_id)}  # nackte ID: zählt nicht
    assert routing.snapshot(routing.read_graph(ctx), sim.pid).streams == ()
    sim.meta_targets = {4711: str(own_id + 50000)}  # Serial, aber unter target.node: zählt nicht (K-b)
    assert routing.snapshot(routing.read_graph(ctx), sim.pid).streams == ()
    sim.meta_key = "target.object"  # Serial unter target.object: zählt
    assert [r.sink_name for r in routing.snapshot(routing.read_graph(ctx), sim.pid).streams] == [out]
    sim.meta_targets = {4711: out}  # Name
    assert [u.app for u in routing.in_use(routing.read_graph(ctx), sim.pid)] == ["Google Chrome"]


def test_s3_unlinked_stream_confirmed_by_metadata() -> None:
    def graph(meta: str, link: bool) -> Any:
        objs: list[dict[str, Any]] = [
            {"id": 5, "type": "PipeWire:Interface:Node",
             "info": {"state": "idle", "props": {"node.name": "airplay.k", "media.class": "Audio/Sink",
                                                 "object.serial": 55}}},
            {"id": 6, "type": "PipeWire:Interface:Node",
             "info": {"state": "idle", "props": {"node.name": FALLBACK, "media.class": "Audio/Sink",
                                                 "object.serial": 66}}},
            {"id": 7, "type": "PipeWire:Interface:Node",
             "info": {"state": "paused", "props": {"node.name": "x", "media.class": "Stream/Output/Audio",
                                                   "object.serial": 77}}},
            {"id": 9, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
             "metadata": [{"subject": 7, "key": "target.object", "value": meta}]},
        ]  # fmt: skip
        if link:
            objs.append({"id": 8, "type": "PipeWire:Interface:Link",
                         "info": {"output-node-id": 7, "input-node-id": 6}})  # fmt: skip
        return parse_graph(objs)

    o = routing.RouteOutcome("stream", "airplay.k", "x", 77, action="restored")
    assert routing._confirmed(graph("55", False), o)
    assert routing._confirmed(graph("airplay.k", False), o)
    assert not routing._confirmed(graph("5", False), o)  # nackte ID zählt nicht
    assert not routing._confirmed(graph("55", True), o)  # Link auf fremden Ausgang entscheidet


def test_s1_pid_change_under_lock_defers_auto_and_aborts_manual(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    stale(ctx)
    sim.bump_pid_after_shows = sim.shows + 1  # zweite Abfrage (unter der Sperre) sieht eine neue PID
    res = apply(ctx, yes=True, auto=True)
    assert res.deferred_reason == "airplay_in_use" and [u.kind for u in res.in_use] == ["unreadable"]
    assert restarts(sim) == [] and sim.suspended == []
    assert apply_pending(ctx, sim.pid)  # Marker gilt für den neuen Prozess
    stale(ctx)
    sim.bump_pid_after_shows = sim.shows + 1
    with pytest.raises(PwairplayError, match="erneut"):
        apply(ctx, yes=True)
    assert restarts(sim) == []


def test_s1_auto_rechecks_in_use_under_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Vor der Sperre frei, unter der Sperre belegt (Chrome hat gerade auf AirPlay gewechselt) → aufschieben."""
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    stale(ctx)
    calls = {"n": 0}
    orig = routing.in_use

    def in_use(graph: Any, pid: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            sim.pstreams = [Stream(4711, "Google Chrome", out, state="paused")]
            graph = routing.read_graph(ctx)
        return orig(graph, pid)

    monkeypatch.setattr(routing, "in_use", in_use)
    res = apply(ctx, yes=True, auto=True)
    assert calls["n"] == 2 and res.deferred_reason == "airplay_in_use" and restarts(sim) == []


def test_s1_service_active_but_not_in_graph_is_unreadable(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    g = routing.read_graph(ctx)
    assert [u.kind for u in routing.in_use(g, sim.pid + 1)] == ["unreadable"]


def test_n1_gone_stream_is_not_replaced_by_same_app_stream(tmp_path: Path) -> None:
    """Chrome: Tab A (AirPlay) endet während des Neustarts, Tab B (Meet auf Bluetooth/lokal) läuft im selben
    Prozess weiter → kein Move, A steht in routing_gone (Review N1: nicht raten)."""
    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    sim.pstreams = [
        Stream(4711, "Google Chrome", out, state="paused", pid=5000),
        Stream(4720, "Google Chrome", None, pid=5000),  # fremder Tab auf dem lokalen Ausgang
    ]
    stale(ctx)

    orig = sim.handle

    def handle(key: tuple[str, ...]) -> CommandResult | None:
        r = orig(key)
        if key[:3] == ("systemctl", "--user", "restart"):
            sim.pstreams = [st for st in sim.pstreams if st.serial != 4711]
        return r

    sim.handle = handle  # type: ignore[method-assign]
    res = apply(ctx, yes=True)
    assert res.restarted and sim.moves == []
    assert [r.serial for r in res.routing_gone] == [4711] and res.routing_failed == []
    assert sim.pstreams[0].sink is None  # Tab B bleibt, wo er war
    js = apply_json(res)
    assert js["routing_gone"][0]["serial"] == 4711  # type: ignore[index]
    assert "gibt es nach dem Neustart nicht mehr" in format_apply(res)


def test_ka_in_use_counts_mixed_links_snapshot_does_not() -> None:
    g = parse_graph(
        [
            {"id": 1, "type": "PipeWire:Interface:Client", "info": {"props": {"pipewire.sec.pid": 10}}},
            {"id": 5, "type": "PipeWire:Interface:Node",
             "info": {"state": "running", "props": {"node.name": "airplay.k", "media.class": "Audio/Sink",
                                                    "client.id": 1}}},
            {"id": 6, "type": "PipeWire:Interface:Node",
             "info": {"state": "running", "props": {"node.name": FALLBACK, "media.class": "Audio/Sink"}}},
            {"id": 7, "type": "PipeWire:Interface:Node",
             "info": {"state": "running", "props": {"node.name": "x", "media.class": "Stream/Output/Audio",
                                                    "object.serial": 77, "application.name": "Chrome"}}},
            {"id": 8, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 7, "input-node-id": 5}},
            {"id": 9, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 7, "input-node-id": 6}},
        ]
    )  # fmt: skip
    assert [u.app for u in routing.in_use(g, 10)] == ["Chrome"]
    assert routing.snapshot(g, 10).streams == ()


def test_kb_target_node_matches_only_by_name() -> None:
    sink = parse_graph(
        [{"id": 5, "type": "PipeWire:Interface:Node",
          "info": {"props": {"node.name": "airplay.k", "media.class": "Audio/Sink", "object.serial": 55}}}]
    ).nodes[5]  # fmt: skip
    assert routing._target_matches("55", sink, "target.object")
    assert not routing._target_matches("55", sink, "target.node")
    assert routing._target_matches("airplay.k", sink, "target.node")
    assert not routing._target_matches("5", sink, "target.object")


def test_s4_suspend_deadline_and_unreadable_warning(tmp_path: Path) -> None:
    from pwairplay.services.apply import ApplyResult, _before_restart

    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    sim.streaming = True  # alle eigenen Ausgänge laufen
    sim.suspend_cost_s = 0.9
    res = apply(ctx, yes=False)
    assert isinstance(res, ApplyResult)
    done, warns = routing.suspend_own_outputs(ctx, sim.pid)
    assert len(done) == 3 and len(sim.nodes) > 3
    assert any("Frist" in w for w in warns)
    sim.dump_fail = True
    _before_restart(ctx, res, sim.pid)
    assert any("nicht gesichert" in w for w in res.warnings)


def test_s5_plan_rename() -> None:
    from pwairplay.services.apply import _plan_rename
    from pwairplay.services.discover import Candidate, plan_rules

    kueche = Candidate(TargetId("kueche"), "Küche", "AA@Küche", "pi4.local", 7000, "192.0.2.77")
    hidden = Candidate(TargetId("tv"), "TV", "BB@TV", "tv.local", 7000, "192.0.2.5", hidden=True)
    rename = _plan_rename(plan_rules([kueche, hidden]))
    assert rename("airplay.kueche") == "airplay.kueche"
    assert rename("airplay.tv") is None  # ausgeblendet: entsteht nicht wieder
    assert rename("raop_sink.pi4.local.192.0.2.77.7000") == "airplay.kueche"
    assert rename("raop_sink.tv.local.192.0.2.5.7000") is None
    assert rename("raop_sink.fremd.local.192.0.2.9.5000") == "raop_sink.fremd.local.192.0.2.9.5000"
    snap = routing.RoutingSnapshot(
        "raop_sink.tv.local.192.0.2.5.7000",
        (routing.StreamRoute(1, 11, "Chrome", "raop_sink.pi4.local.192.0.2.77.7000"),),
    )
    new, failed = routing.remap(snap, rename)
    assert new.default_sink is None and new.streams[0].sink_name == "airplay.kueche"
    assert [(o.kind, o.reason) for o in failed] == [("default", "sink_not_expected")]


def test_k5_rollback_keeps_bridge_hiding_with_warning(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    _add_bridge(ctx)
    stale(ctx)
    sim.fail_start = True
    res = apply(ctx, yes=True, wait_s=3)
    assert res.rolled_back and res.bridge_hidden
    assert any("Brücken-Duplikate" in w and "bleibt" in w for w in res.warnings)


def test_k6_stream_on_catchall_output_defers_auto(tmp_path: Path) -> None:
    ctx, sim = rmake(tmp_path)
    settle(ctx, sim)
    catch = "raop_sink.neu.local.192.0.2.10.7000"
    sim.unmapped = [catch]
    add_route(ctx.runner, "192.0.2.10", {"dst": "192.0.2.10", "dev": "enx5c857e3ef31e"})
    sim.pstreams = [Stream(4711, "Google Chrome", catch, state="paused")]
    stale(ctx)
    res = apply(ctx, yes=True, auto=True)
    assert res.deferred_reason == "airplay_in_use" and restarts(sim) == []
    assert [u.sink_name for u in res.in_use] == [catch]


def test_k6_hide_marker_plus_auto_while_busy(tmp_path: Path) -> None:
    from pwairplay.services.hide_now import mark_pending

    ctx, sim = rmake(tmp_path)
    out = settle(ctx, sim)
    mark_pending(ctx, sim.pid, "hide kueche")
    sim.default = out
    res = apply(ctx, yes=True, auto=True)
    assert res.deferred_reason == "airplay_in_use" and restarts(sim) == []
    assert apply_pending(ctx, sim.pid)
    sim.default = FALLBACK
    res2 = apply(ctx, yes=True, auto=True)
    assert res2.restarted and not apply_pending(ctx)
