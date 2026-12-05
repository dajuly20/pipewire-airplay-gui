"""S2-2: Regel-Erzeugung (ADR-0002 §2, Übergang), discover.conf, Unit-Vorlage, state.json – offline."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pwairplay.config import Config, Rules
from pwairplay.errors import ConfigInvalid
from pwairplay.model import KnownTarget, TargetId
from pwairplay.services import program_state
from pwairplay.services.discover import (
    DISCOVER_UNIT,
    MAX_VALUE_BYTES,
    Candidate,
    candidates_from_report,
    chunk_alternatives,
    config_hash,
    ere_escape,
    exact_value,
    glob_to_ere,
    legacy_served,
    match_rules,
    parse_show,
    plan_rules,
    render_conf,
    render_dropin,
    render_unit,
    update_known,
)
from pwairplay.services.program_state import LegacyServed, ProgramState
from pwairplay.state import build_status
from pwairplay.system.fake import FIXED_NOW
from pwairplay.system.ops import run_sync
from support.fixture_ctx import FIXTURES, fixture_ctx

PW_DUMP = FIXTURES / "pw-dump.json"


# ---------------------------------------------------------------- Hilfen


def dump_variant(tmp: Path, *, main_discover: bool, keep_legacy: set[str] | None = None) -> Path:
    """pw-dump-Fixture abwandeln: ohne raop-discover-Modul und/oder nur bestimmte alte raop-sink-Ausgänge
    (``keep_legacy`` = Teile von node.name; None = alle behalten)."""
    data: list[dict[str, Any]] = json.loads(PW_DUMP.read_text(encoding="utf-8"))
    out = []
    for o in data:
        info = o.get("info") or {}
        name = info.get("name") if isinstance(info, dict) else None
        props = (info.get("props") or {}) if isinstance(info, dict) else {}
        if (
            o.get("type", "").endswith("Module")
            and name == "libpipewire-module-raop-discover"
            and not main_discover
        ):
            continue
        nn = str(props.get("node.name", ""))
        if keep_legacy is not None and nn.startswith("raop_sink.") and not any(k in nn for k in keep_legacy):
            continue
        if (
            keep_legacy is not None
            and o.get("type", "").endswith("Module")
            and name == "libpipewire-module-raop-sink"
        ):
            args = json.dumps(info.get("args"))
            if not any(k.split(".")[0] in args for k in keep_legacy):
                continue
        out.append(o)
    path = tmp / "pw-dump.json"
    path.write_text(json.dumps(out), encoding="utf-8")
    return path


def report_for(
    tmp: Path, *, main_discover: bool, keep_legacy: set[str] | None = None, cfg: Config | None = None
):  # type: ignore[no-untyped-def]
    ctx = fixture_ctx(pw_dump=dump_variant(tmp, main_discover=main_discover, keep_legacy=keep_legacy))
    rep = run_sync(build_status(ctx, cfg or Config()), ctx.loop, timeout=60)
    return ctx, rep


def announcement_props(ctx) -> list[dict[str, str]]:  # type: ignore[no-untyped-def]
    out = []
    for a in ctx.avahi.announcements:
        out.append(
            {
                "raop.name": a.service_name,
                "raop.hostname": a.hostname,
                "raop.ip": a.address,
                "raop.ip.version": "4" if a.protocol == "IPv4" else "6",
                "raop.port": str(a.port),
            }
        )
    return out


def cand(id_: str, name: str, service: str, host: str, port: int, ip: str | None, **kw: Any) -> Candidate:
    return Candidate(TargetId(id_), name, service, host, port, ip, **kw)


# ---------------------------------------------------------------- Mini-Parser für SPA-JSON (Rückweg-Test)


def spa_tokens(text: str) -> list[tuple[str, str]]:
    toks: list[tuple[str, str]] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c.isspace() or c in ",":
            i += 1
        elif c == "#":
            while i < len(text) and text[i] != "\n":
                i += 1
        elif c in "{}[]=:":
            toks.append(("p", c))
            i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while text[j] != '"':
                if text[j] == "\\":
                    nxt = text[j + 1]
                    buf.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/"}.get(nxt, nxt))
                    assert nxt != "u", "SPA-JSON soll keine \\u-Escapes enthalten"
                    j += 2
                else:
                    buf.append(text[j])
                    j += 1
            toks.append(("s", "".join(buf)))
            i = j + 1
        else:
            j = i
            while j < len(text) and not text[j].isspace() and text[j] not in '{}[]=:,"#':
                j += 1
            toks.append(("w", text[i:j]))
            i = j
    return toks


def spa_parse(text: str) -> list[tuple[str, Any]]:
    toks = spa_tokens(text)
    pos = [0]

    def value() -> Any:
        kind, v = toks[pos[0]]
        pos[0] += 1
        if (kind, v) == ("p", "{"):
            return obj("}")
        if (kind, v) == ("p", "["):
            items = []
            while toks[pos[0]] != ("p", "]"):
                items.append(value())
            pos[0] += 1
            return items
        assert kind in ("s", "w"), (kind, v)
        return v

    def obj(end: str) -> list[tuple[str, Any]]:
        pairs = []
        while pos[0] < len(toks) and toks[pos[0]] != ("p", end):
            kind, key = toks[pos[0]]
            assert kind in ("s", "w"), (kind, key)
            pos[0] += 1
            if toks[pos[0]] in (("p", "="), ("p", ":")):
                pos[0] += 1
            pairs.append((key, value()))
        pos[0] += 1
        return pairs

    return obj("<eof>")


def get(pairs: list[tuple[str, Any]], key: str) -> Any:
    return next(v for k, v in pairs if k == key)


def rules_from_conf(text: str) -> list[list[tuple[str, Any]]]:
    top = spa_parse(text)
    mods = get(top, "context.modules")
    disc = next(m for m in mods if get(m, "name") == "libpipewire-module-raop-discover")
    return get(get(disc, "args"), "stream.rules")  # type: ignore[no-any-return]


# ---------------------------------------------------------------- ERE / Quoting


def test_ere_escape_is_literal_in_python_re() -> None:
    for name in ["Onkyo | Music Assistant", "a.b*c+d?(e)[f]{g}^h$i\\j", "Küche", "~tilde", "!bang"]:
        assert re.fullmatch(ere_escape(name), name)
        assert not re.fullmatch(ere_escape(name), name + "x")


def test_ere_icase_and_control_chars() -> None:
    rx = ere_escape("Küche.local", icase=True)
    assert re.fullmatch(rx, "KÜCHE.LOCAL") and re.fullmatch(rx, "küche.local")
    assert not re.fullmatch(rx, "küchexlocal")
    assert ere_escape("a\nb") == "a.b"


def test_glob_to_ere() -> None:
    rx = glob_to_ere("*Lars Boxen*")
    assert re.search(rx, "3EAE1B4D661E@Speaker Lars Boxen | Music Assistant")
    assert re.search(rx, "speaker lars boxen")
    assert not re.search(rx, "Küche")
    assert re.search(glob_to_ere("K?che"), "E45F@Küche")
    assert re.search(glob_to_ere("[ks]ony*"), "sony-wohnzimmer")
    assert re.search(glob_to_ere("a[b"), "a[b")  # ungültige Klammer = wörtlich


def test_exact_value_escapes_matcher_prefixes() -> None:
    assert exact_value("Küche") == "Küche"
    assert exact_value("!evil").startswith("~^") and exact_value("~evil").startswith("~^")
    assert re.fullmatch(exact_value("!evil")[1:], "!evil")


def test_chunking_respects_pipewire_buffer() -> None:
    alts = [f"^(name-{i:03d}-{'x' * 40})$" for i in range(60)]
    chunks = chunk_alternatives(alts, prefix="!~")
    assert len(chunks) > 1
    assert all(len(c.encode()) <= MAX_VALUE_BYTES for c in chunks)
    assert sum(c.count("^(") for c in chunks) == 60
    with pytest.raises(ConfigInvalid):
        chunk_alternatives(["x" * 2000])


# ---------------------------------------------------------------- Regeln aus den Fixtures (volle Config)


def test_full_rules_repair_ma_and_kitchen(tmp_path: Path) -> None:
    ctx, rep = report_for(tmp_path, main_discover=False, keep_legacy=set())
    assert not rep.discover.legacy_main_discover
    plan = plan_rules(candidates_from_report(rep), transition=False)
    by_id = {c.id: c for c in plan.targets}
    assert by_id[TargetId("onkyo-tx-nr575e-e6c195-music-assistant")].ip == "192.168.188.197"
    assert by_id[TargetId("kueche")].ip == "192.168.188.77"
    assert [r.kind for r in plan.rules][-1] == "fallback"
    # Jede Meldung trifft genau eine Regel – auch die fe80-/172.17.0.1-Meldungen –, und die Aktion setzt die
    # reparierte IPv4 (Reihenfolge der Meldungen egal).
    for props in announcement_props(ctx):
        hits = match_rules(plan, props)
        assert len(hits) == 1, (props, hits)
        rule = plan.rules[hits[0]]
        assert rule.kind == "target"
        create = dict(rule.create)
        tid = dict(rule.stream_props)["airplay.target.id"]
        assert create["raop.ip"] == by_id[TargetId(tid)].ip
        assert not create["raop.ip"].startswith(("172.17.", "fe80"))  # type: ignore[union-attr]
        # Nach der Aktion (Props verändert) darf keine weitere Regel treffen (sonst Duplikat).
        after = {**props, "raop.ip": str(create["raop.ip"]), "raop.ip.version": "4"}
        assert match_rules(plan, after) == hits


def test_unknown_devices_and_new_ma_player(tmp_path: Path) -> None:
    _ctx, rep = report_for(tmp_path, main_discover=False, keep_legacy=set())
    plan = plan_rules(candidates_from_report(rep), transition=False)
    new_ma = {
        "raop.name": "AAAA@Neuer Player | Music Assistant",
        "raop.hostname": "music.local",
        "raop.ip": "172.17.0.1",
        "raop.ip.version": "4",
    }
    hits = match_rules(plan, new_ma)
    assert len(hits) == 1 and plan.rules[hits[0]].kind == "host"
    assert dict(plan.rules[hits[0]].create)["raop.ip"] == "192.168.188.197"
    stranger = {
        "raop.name": "B@Fremd",
        "raop.hostname": "fremd.local",
        "raop.ip": "192.168.188.9",
        "raop.ip.version": "4",
    }
    hits = match_rules(plan, stranger)
    assert len(hits) == 1 and plan.rules[hits[0]].kind == "fallback"
    stranger6 = {**stranger, "raop.ip": "fe80::1", "raop.ip.version": "6"}
    assert match_rules(plan, stranger6) == []  # Auffangregel nur IPv4


def test_hidden_targets_get_no_output(tmp_path: Path) -> None:
    cfg = Config(rules=Rules(hide=("*Lars Boxen*",)))
    ctx, rep = report_for(tmp_path, main_discover=False, keep_legacy=set(), cfg=cfg)
    plan = plan_rules(candidates_from_report(rep), hide=cfg.rules.hide, transition=False)
    assert all("lars" not in c.id for c in plan.targets)
    assert any(why == "hidden" for _c, why in plan.skipped)
    for props in announcement_props(ctx):
        if "Lars Boxen" in props["raop.name"]:
            assert match_rules(plan, props) == []
    # Auch ein neuer Dienst mit passendem Namen auf einem fremden Rechner bekommt keinen Ausgang.
    assert (
        match_rules(plan, {"raop.name": "X@lars boxen 2", "raop.hostname": "x.local", "raop.ip.version": "4"})
        == []
    )


def test_conf_is_deterministic_and_hash(tmp_path: Path) -> None:
    _ctx, rep = report_for(tmp_path, main_discover=False, keep_legacy=set())
    a = render_conf(plan_rules(candidates_from_report(rep)))
    b = render_conf(plan_rules(list(reversed(candidates_from_report(rep)))))
    assert a == b
    assert config_hash(a) and len(config_hash(a) or "") == 64
    assert 'node.name = "airplay.kueche"' in a
    assert 'media.name = "AirPlay: kueche"' in a  # alte restore-stream-Einträge „RAOP to …“ greifen nicht
    assert "channelmix.max-volume = 1.0" in a


# ---------------------------------------------------------------- Übergang mit Altlast


def test_transition_skips_legacy_targets_without_duplicates(tmp_path: Path) -> None:
    keep = {"Onkyo-TX-NR575E-E6C195.local", "pi4remoteAudioSink.local", "sony-wohnzimmer.local"}
    ctx, rep = report_for(tmp_path, main_discover=True, keep_legacy=keep)
    assert rep.discover.legacy_main_discover
    legacy = legacy_served(rep, ProgramState())
    assert {x.service_name for x in legacy} == {
        "0009B0E6C195@Onkyo TX-NR575E E6C195",
        "E45F01642431@Küche",
        "D8D43C4A473D@sony-wohnzimmer",
    }
    plan = plan_rules(candidates_from_report(rep, legacy), transition=True)
    ids = {c.id for c in plan.targets}
    assert ids == {
        "kueche-music-assistant",
        "onkyo-tx-nr575e-e6c195-music-assistant",
        "sony-wohnzimmer-music-assistant",
        "speaker-lars-boxen-music-assistant",
    }
    assert "fallback" not in [r.kind for r in plan.rules]
    assert [h for h, _ip in plan.hosts] == ["music.local"]
    for props in announcement_props(ctx):
        hits = match_rules(plan, props)
        if props["raop.name"] in {x.service_name for x in legacy}:
            assert hits == [], props  # das alte Modul bedient sie schon
        else:
            assert len(hits) == 1, props
    # Neuer Dienst auf einem Altlast-Rechner: kein eigener Ausgang (das alte Modul fängt ihn ab).
    assert (
        match_rules(
            plan,
            {
                "raop.name": "N@Neu",
                "raop.hostname": "sony-wohnzimmer.local",
                "raop.ip": "192.168.188.70",
                "raop.ip.version": "4",
            },
        )
        == []
    )


def test_legacy_only_counts_live_outputs(tmp_path: Path) -> None:
    """Kein alter Ausgang mehr für Küche (z. B. von uninstall entfernt, Modul-Leiche): gemerkter Eintrag zählt
    nicht, Küche bekommt einen eigenen Ausgang (Live-Befund 05.12.: sonst fehlte das Ziel ganz)."""
    _ctx, rep = report_for(tmp_path, main_discover=True, keep_legacy={"sony-wohnzimmer.local"})
    state = ProgramState(
        legacy_served=(LegacyServed("E45F01642431@Küche", "pi4remoteAudioSink.local", 7000),)
    )
    legacy = legacy_served(rep, state)
    plan = plan_rules(candidates_from_report(rep, legacy), transition=True)
    assert "kueche" in {c.id for c in plan.targets}
    # Ohne Altlast-Modul zählt der gemerkte Eintrag nicht mehr.
    _ctx2, rep2 = report_for(tmp_path, main_discover=False, keep_legacy=set())
    assert legacy_served(rep2, state) == ()


def test_legacy_match_by_host_and_port(tmp_path: Path) -> None:
    """Gleicher Rechner + Port (ohne Groß/Klein) zählt als Altlast, auch wenn der Dienstname anders ist."""
    _ctx, rep = report_for(tmp_path, main_discover=False, keep_legacy=set())
    leg = [LegacyServed("ALT@anderer Name", "onkyo-tx-nr575e-e6c195.local", 5000)]
    plan = plan_rules(candidates_from_report(rep, leg), transition=True)
    assert "onkyo-tx-nr575e-e6c195" not in {c.id for c in plan.targets}
    assert "onkyo-tx-nr575e-e6c195-music-assistant" in {c.id for c in plan.targets}


# ---------------------------------------------------------------- feindliche Namen


EVIL = [
    'Böse" } ] actions = { create-stream = { raop.ip = "6.6.6.6" } } { matches = [ {',
    "Zeilen\numbruch # Kommentar",
    "~^.*$",
    "!negiert",
    'back\\slash \\" quote',
    "Umläute ÄÖÜß 🎵 | Pipe (Klammer) [eckig] {geschweift} $^.*+?",
]


def test_hostile_names_cannot_break_the_conf() -> None:
    cands = [
        cand(f"ziel-{i}", name, f"P{i}@{name}", f"host{i}.local", 7000 + i, f"192.168.188.{10 + i}")
        for i, name in enumerate(EVIL)
    ]
    plan = plan_rules(cands, hide=("*[böse*", 'a"b'), transition=False)
    text = render_conf(plan)
    parsed = rules_from_conf(text)
    assert len(parsed) == len(plan.rules)
    for rule, raw in zip(plan.rules, parsed, strict=True):
        (match_obj,) = get(raw, "matches")
        assert [(k, v) for k, v in match_obj] == [(m.key, m.value) for m in rule.matches]
        create = get(get(raw, "actions"), "create-stream")
        assert all(k != "raop.ip" or v != "6.6.6.6" for k, v in create)
    # Jeder böse Dienst trifft genau seine eigene Regel.
    for i, name in enumerate(EVIL):
        props = {"raop.name": f"P{i}@{name}", "raop.hostname": f"host{i}.local", "raop.ip.version": "4"}
        hits = match_rules(plan, props)
        assert len(hits) == 1 and dict(plan.rules[hits[0]].stream_props)["airplay.target.id"] == f"ziel-{i}"


# ---------------------------------------------------------------- Unit-Vorlage, Drop-in, show


def test_unit_template_follows_filter_chain_without_also() -> None:
    text = render_unit(
        pipewire_bin="/usr/bin/pipewire",
        discover_conf=Path("/home/u/.local/state/pipewire-airplay-gui/discover.conf"),
    )
    keys = [line.split("=", 1)[0] for line in text.splitlines() if "=" in line and not line.startswith("#")]
    assert "Also" not in keys and "PartOf" not in keys and "Requisite" not in keys
    for needed in (
        "BindsTo=pipewire.service",
        "Restart=on-failure",
        "Slice=session.slice",
        "WantedBy=default.target pipewire.service",
        "ExecStart=/usr/bin/pipewire -c /home/u/.local/state/pipewire-airplay-gui/discover.conf",
    ):
        assert needed in text.splitlines()
    assert "@" not in text.split("[Service]")[1].split("SystemCallFilter")[0]  # alle Platzhalter ersetzt
    assert "@PIPEWIRE@" not in text and "@DISCOVER_CONF@" not in text
    # uninstall erkennt die Unit als eigene
    from pwairplay.services.uninstall import owns_unit

    assert owns_unit(DISCOVER_UNIT, text.encode())


@pytest.mark.parametrize("bad", ["relative/pipewire", "/home/a b/pipewire", "/x/%h", "/x/$HOME"])
def test_unit_rejects_unsafe_paths(bad: str) -> None:
    with pytest.raises(ConfigInvalid):
        render_unit(pipewire_bin=bad, discover_conf=Path("/ok/discover.conf"))


def test_dropin_overrides_execstart() -> None:
    text = render_dropin(
        pipewire_bin="/usr/bin/pipewire",
        transition_conf=Path("/run/user/1000/pipewire-airplay-gui/discover-uebergang.conf"),
    )
    lines = text.splitlines()
    assert lines.index("ExecStart=") < lines.index(
        "ExecStart=/usr/bin/pipewire -c /run/user/1000/pipewire-airplay-gui/discover-uebergang.conf"
    )


def test_parse_show() -> None:
    info = parse_show(
        "LoadState=loaded\nActiveState=active\nMainPID=4242\nNRestarts=0\nUnitFileState=enabled\n"
    )
    assert info.loaded and info.active and info.main_pid == 4242 and info.n_restarts == 0
    assert parse_show("LoadState=not-found\nMainPID=0\n").main_pid is None


# ---------------------------------------------------------------- state.json


def test_program_state_roundtrip(tmp_path: Path) -> None:
    from pwairplay.system.paths import Paths

    paths = Paths(config_dir=tmp_path / "c", state_dir=tmp_path / "s", runtime_dir=None)
    assert program_state.load(paths) == ProgramState()
    ctx = fixture_ctx()
    from pwairplay.discovery import browse

    services = run_sync(browse(ctx), ctx.loop, timeout=30)
    ids = {s.service_name: TargetId(f"id-{i}") for i, s in enumerate(services)}
    st = update_known(ProgramState(), services, ids, [LegacyServed("a", "b.local", 1)], FIXED_NOW)
    st = st.with_volume_initialized({"id-0"})
    program_state.save(paths, st)
    back = program_state.load(paths)
    assert back == st and back.volume_initialized("id-0") and not back.volume_initialized("id-1")
    later = update_known(back, services, ids, [], FIXED_NOW + timedelta(days=1))
    t0 = next(t for t in later.targets if t.id == "id-0")
    assert t0.volume_initialized and t0.first_seen == FIXED_NOW and t0.last_seen > FIXED_NOW


def test_program_state_garbage_is_discarded(tmp_path: Path) -> None:
    assert program_state.parse(b"{kaputt").problems
    assert program_state.parse(b'{"version": 99}').problems
    dup = {
        "version": 1,
        "targets": [
            {
                "id": "a",
                "display_name": "x",
                "port": 1,
                "hostname": "h",
                "prefix": "",
                "first_seen": FIXED_NOW.isoformat(),
                "last_seen": FIXED_NOW.isoformat(),
            }
        ]
        * 2,
    }
    assert program_state.parse(json.dumps(dup).encode()).problems


def test_known_ids_are_reused(tmp_path: Path) -> None:
    """IDs aus state.json werden wiedererkannt (Fingerabdruck), auch wenn der Slug anders wäre."""
    from pwairplay.model import Fingerprint

    known = KnownTarget(
        TargetId("mein-kuechenziel"),
        Fingerprint("küche", 7000, "pi4remoteaudiosink.local", "e45f01642431"),
        FIXED_NOW,
        FIXED_NOW,
    )
    ctx = fixture_ctx(pw_dump=dump_variant(tmp_path, main_discover=False, keep_legacy=set()))
    rep = run_sync(build_status(ctx, Config(), known=[known]), ctx.loop, timeout=60)
    plan = plan_rules(candidates_from_report(rep))
    assert "mein-kuechenziel" in {c.id for c in plan.targets}
    assert 'node.name = "airplay.mein-kuechenziel"' in render_conf(plan)
