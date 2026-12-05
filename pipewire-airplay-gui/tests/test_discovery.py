"""Avahi-Fixture-Übersetzung, Zusammenführung der Doppelmeldungen, Wiedererkennung (ADR-0001 Abschnitt 4)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pwairplay.discovery import browse, group, normalize_host, split_service_name
from pwairplay.discovery.identity import (
    assign_ids,
    changes,
    fingerprint,
    is_valid_id,
    matching_features,
    score,
    slugify,
    unique_id,
)
from pwairplay.errors import AvahiUnavailable
from pwairplay.model import Fingerprint, KnownTarget, RaopAnnouncement, RaopService, TargetId
from pwairplay.system.ops import run_sync
from support import avahi_fixture
from support.fixture_ctx import FIXTURES, fixture_ctx

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def services() -> list[RaopService]:
    anns, records = avahi_fixture.load(FIXTURES)
    return group(anns, records)


def by_name() -> dict[str, RaopService]:
    return {s.display_name: s for s in services()}


# ---------------------------------------------------------------- Fixture-Übersetzung


def test_unescape_umlaut_and_specials() -> None:
    assert avahi_fixture.unescape(r"E45F01642431\064K\195\188che") == "E45F01642431@Küche"
    assert avahi_fixture.unescape(r"a\032\124\032b\059c\\d") == "a | b;c\\d"


def test_parse_browse_fixture() -> None:
    anns = avahi_fixture.parse_browse((FIXTURES / "avahi-browse-raop.txt").read_text(encoding="utf-8"))
    assert len(anns) == 18
    kueche = [a for a in anns if a.service_name == "E45F01642431@Küche"]
    assert {a.address for a in kueche} == {"192.168.188.77", "fe80::2483:29ca:123c:88e4"}
    assert kueche[0].txt["am"] == "ShairportSync"


def test_parse_resolve_fixture() -> None:
    rec = avahi_fixture.parse_resolve((FIXTURES / "avahi-resolve.txt").read_text(encoding="utf-8"))
    assert rec["music.local"] == ("192.168.188.197",)
    assert rec["pi4remoteAudioSink.local"] == ("192.168.188.77",)
    assert "d5369777-music-assistant.local" not in rec  # Timeout


# ---------------------------------------------------------------- Zusammenführung


def test_split_service_name() -> None:
    assert split_service_name("E45F01642431@Küche") == ("E45F01642431", "Küche")
    assert split_service_name("Ohne Präfix") == ("", "Ohne Präfix")
    assert split_service_name("A@b@c") == ("A", "b@c")


def test_group_merges_duplicates_into_seven_services() -> None:
    svcs = services()
    assert len(svcs) == 7
    assert len({s.service_name for s in svcs}) == 7
    names = by_name()
    ma = names["Onkyo TX-NR575E E6C195 | Music Assistant"]
    assert ma.hostname == "music.local" and ma.port == 7331
    assert {a.address for a in ma.announcements} == {"172.17.0.1", "192.168.188.197"}
    assert {a.interface for a in ma.announcements} == {"enx5c857e3ef31e", "wlp147s0"}
    assert ma.host_records == ("192.168.188.197",)
    assert ma.prefix == "4737AF9D15ED"
    onkyo = names["Onkyo TX-NR575E E6C195"]
    assert len(onkyo.announcements) == 4  # Kabel/WLAN × IPv4/IPv6-Protokolleintrag
    assert onkyo.host_records == ("192.168.188.173",)


def test_group_umlaut_and_nfc() -> None:
    nfd = "E45F01642431@Küche"
    a = RaopAnnouncement("eth0", "IPv4", nfd, "pi.local.", "192.168.1.5", 7000)
    b = RaopAnnouncement("wlan0", "IPv4", "E45F01642431@Küche", "pi.local", "192.168.1.5", 7000)
    (svc,) = group([a, b, b], {"PI.local": ["192.168.1.5"]})
    assert svc.display_name == "Küche"
    assert svc.hostname == "pi.local"
    assert len(svc.announcements) == 2  # exakte Doppelmeldung entfernt
    assert svc.host_records == ("192.168.1.5",)


def test_browse_collects_records_per_host() -> None:
    ctx = fixture_ctx()
    svcs = run_sync(browse(ctx), ctx.loop, timeout=10)
    assert len(svcs) == 7
    assert sorted(ctx.avahi.record_calls) == sorted(  # type: ignore[attr-defined]
        ["music.local", "Onkyo-TX-NR575E-E6C195.local", "pi4remoteAudioSink.local", "sony-wohnzimmer.local"]
    )


def test_browse_avahi_unavailable() -> None:
    ctx = fixture_ctx(avahi_unavailable=True)
    with pytest.raises(AvahiUnavailable):
        run_sync(browse(ctx), ctx.loop, timeout=10)


# ---------------------------------------------------------------- Identität


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Küche", "kueche"),
        ("Onkyo TX-NR575E E6C195 | Music Assistant", "onkyo-tx-nr575e-e6c195-music-assistant"),
        ("Straße Öl Ärger", "strasse-oel-aerger"),
        ("Café 🎵 ;'\"", "cafe"),
        ("!!!", "ziel"),
        ("x" * 80, "x" * 48),
    ],
)
def test_slugify(name: str, slug: str) -> None:
    assert slugify(name) == slug
    assert is_valid_id(slug)


def test_unique_id_suffix_respects_length() -> None:
    base = "a" * 48
    assert unique_id(base, {base}) == "a" * 46 + "-2"
    assert unique_id("kueche", {"kueche", "kueche-2"}) == "kueche-3"


def test_ids_from_fixture() -> None:
    res = assign_ids(services(), [])
    ids = {s.display_name: res.ids[s.service_name] for s in services()}
    assert ids["Küche"] == "kueche"
    assert ids["Küche | Music Assistant"] == "kueche-music-assistant"
    assert ids["Onkyo TX-NR575E E6C195 | Music Assistant"] == "onkyo-tx-nr575e-e6c195-music-assistant"
    assert ids["sony-wohnzimmer"] == "sony-wohnzimmer"
    assert len(set(ids.values())) == 7
    assert all(is_valid_id(i) for i in ids.values())


def known(tid: str, display: str, port: int, host: str, prefix: str) -> KnownTarget:
    return KnownTarget(
        TargetId(tid), Fingerprint(display.casefold(), port, host.casefold(), prefix.casefold()), T0, T0
    )


def test_recognizes_ma_move_new_host_and_prefix() -> None:
    """MA-Umzug: d5369777-music-assistant.local → music.local, Präfix neu; Name + Port = 2 → dasselbe Ziel."""
    old = known(
        "wohnzimmer-alt",
        "Onkyo TX-NR575E E6C195 | Music Assistant",
        7331,
        "d5369777-music-assistant.local",
        "E17DAC19ED2C",
    )
    res = assign_ids(services(), [old])
    svc = by_name()["Onkyo TX-NR575E E6C195 | Music Assistant"]
    assert res.ids[svc.service_name] == "wohnzimmer-alt"
    assert res.matched == {svc.service_name: "wohnzimmer-alt"}


def test_recognizes_new_port_same_name_and_host() -> None:
    old = known("kueche", "Küche", 6999, "pi4remoteAudioSink.local", "")
    res = assign_ids(services(), [old])
    assert res.ids["E45F01642431@Küche"] == "kueche"


def test_direct_and_ma_onkyo_stay_different() -> None:
    names = by_name()
    a = fingerprint(names["Onkyo TX-NR575E E6C195"])
    b = fingerprint(names["Onkyo TX-NR575E E6C195 | Music Assistant"])
    assert score(a, b) == 0


def test_single_match_is_not_enough() -> None:
    old = known("altes-ziel", "Anderer Name", 7000, "anderer.local", "")  # nur Port gleich
    res = assign_ids(services(), [old])
    assert "altes-ziel" not in res.ids.values()


def test_known_target_used_once_best_score_wins() -> None:
    k = known("kueche", "Küche", 7000, "pi4remoteAudioSink.local", "E45F01642431")
    res = assign_ids(services(), [k])
    assert res.ids["E45F01642431@Küche"] == "kueche"
    # „Küche | Music Assistant“ teilt nur … nichts Ausreichendes → neue ID, nicht „kueche“
    assert res.ids["4C201FF993D8@Küche | Music Assistant"] == "kueche-music-assistant"


def test_ambiguous_tie_gets_new_id() -> None:
    a = known("a", "Küche", 6001, "x.local", "E45F01642431")
    b = known("b", "Küche", 6002, "y.local", "E45F01642431")
    res = assign_ids(services(), [a, b])
    assert "E45F01642431@Küche" in res.ambiguous
    assert res.ids["E45F01642431@Küche"] not in ("a", "b")


def test_new_ids_never_steal_known_or_reserved() -> None:
    absent = known("kueche", "Ganz anders", 1, "weg.local", "")  # bekannt, aber jetzt nicht da
    res = assign_ids(services(), [absent], reserved=["sony-wohnzimmer"])
    assert res.ids["E45F01642431@Küche"] == "kueche-2"
    assert res.ids["D8D43C4A473D@sony-wohnzimmer"] == "sony-wohnzimmer-2"


# ---------------------------------------------------------------- Review S1-5: strengere Wiedererkennung


def svc(display: str, host: str, port: int, prefix: str = "") -> RaopService:
    name = f"{prefix}@{display}" if prefix else display
    ann = RaopAnnouncement("wlp", "IPv4", name, host, "192.168.1.9", port)
    return RaopService(name, display, prefix, host, port, (ann,))


def test_foreign_kueche_on_7000_is_not_taken_over() -> None:
    """Fremde „Küche“ (anderer Rechner, anderes Präfix) auf Standard-Port 7000: nur der Name passt."""
    k = known("kueche", "Küche", 7000, "pi4remoteAudioSink.local", "E45F01642431")
    fremd = svc("Küche", "nachbar-pi.local", 7000, "AABBCCDDEEFF")
    res = assign_ids([fremd], [k])
    assert res.ids[fremd.service_name] == "kueche-2"
    assert res.matched == {}
    assert matching_features(fingerprint(fremd), k.fingerprint) == {"display_name"}  # 7000 zählt nicht


def test_new_ma_player_on_freed_port_is_not_taken_over() -> None:
    """Neuer MA-Player auf frei gewordenem Port desselben Rechners: Rechnername + Port allein reichen nicht."""
    k = known("kueche-music-assistant", "Küche | Music Assistant", 7331, "music.local", "4C201FF993D8")
    neu = svc("Bad | Music Assistant", "music.local", 7331, "112233445566")
    res = assign_ids([neu], [k])
    assert res.ids[neu.service_name] == "bad-music-assistant"
    assert score(fingerprint(neu), k.fingerprint) == 0


def test_common_ports_do_not_count() -> None:
    a = fingerprint(svc("Küche", "a.local", 5000))
    assert matching_features(a, fingerprint(svc("Küche", "b.local", 5000))) == {"display_name"}
    assert matching_features(a, fingerprint(svc("Küche", "b.local", 5001))) == {"display_name"}
    assert score(fingerprint(svc("X", "h.local", 6000)), fingerprint(svc("Y", "h.local", 6000))) == 0
    assert (
        score(fingerprint(svc("X", "h.local", 6000, "AA")), fingerprint(svc("Y", "h.local", 6000, "AA"))) == 3
    )


def test_recognized_with_changes_reported() -> None:
    old = known(
        "wohnzimmer-alt",
        "Onkyo TX-NR575E E6C195 | Music Assistant",
        7331,
        "d5369777-music-assistant.local",
        "E17DAC19ED2C",
    )
    res = assign_ids(services(), [old])
    svc_ma = by_name()["Onkyo TX-NR575E E6C195 | Music Assistant"]
    assert res.changed == {
        svc_ma.service_name: (
            ("hostname", "d5369777-music-assistant.local", "music.local"),
            ("prefix", "e17dac19ed2c", "4737af9d15ed"),
        )
    }
    same = known("kueche", "Küche", 7000, "pi4remoteAudioSink.local", "E45F01642431")
    assert assign_ids(services(), [same]).changed == {}
    assert changes(same.fingerprint, same.fingerprint) == ()


def test_slug_collision_order_ignores_prefix() -> None:
    """Gleicher Anzeigename: Reihenfolge nach (Name, Rechner, Port), nicht nach Dienstname mit Präfix."""
    a1 = svc("Küche", "a.local", 7000, "FFFF00000000")
    b1 = svc("Küche", "b.local", 7000, "000000000000")
    ids1 = assign_ids([a1, b1], []).ids
    assert (ids1[a1.service_name], ids1[b1.service_name]) == ("kueche", "kueche-2")
    a2 = svc("Küche", "a.local", 7000, "000000000001")  # Präfix von a hat sich geändert
    ids2 = assign_ids([b1, a2], []).ids
    assert (ids2[a2.service_name], ids2[b1.service_name]) == ("kueche", "kueche-2")


def test_normalize_host_nfc() -> None:
    nfd = "ku\u0308che.local."
    assert normalize_host(nfd) == "küche.local"
    a = RaopAnnouncement("eth0", "IPv4", "K", nfd, "192.168.1.5", 7000)
    b = RaopAnnouncement("wlan0", "IPv4", "K", "küche.local", "192.168.1.5", 7000)
    (s,) = group([a, b], {"KÜCHE.local": ["192.168.1.5"]})
    assert s.hostname == "küche.local" and s.host_records == ("192.168.1.5",)


def test_empty_hostname_is_no_feature() -> None:
    """Nach-Review S1-8: zwei leere Rechnernamen sind kein gemeinsames Merkmal."""
    a = Fingerprint("küche", 6001, "", "aa")
    b = Fingerprint("andere", 6001, "", "bb")
    assert matching_features(a, b) == {"port"}
    assert "hostname" not in matching_features(a, Fingerprint("küche", 6002, "", "aa"))
    assert "hostname" in matching_features(
        Fingerprint("x", 1, "h.local", ""), Fingerprint("y", 2, "h.local", "")
    )
