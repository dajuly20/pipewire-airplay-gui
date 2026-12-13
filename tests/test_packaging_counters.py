"""S3-15 (ADR-0007 §7): Paketierung des Zähldienstes im .deb – statische Prüfungen der Paketdateien."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEB = ROOT / "packaging" / "debian"
UNIT = "pipewire-airplay-gui-counters"


def test_rules_install_counters_as_system_unit() -> None:
    rules = (DEB / "rules").read_text(encoding="utf-8")
    assert f"src/pwairplay_counters/systemd/{UNIT}.service" in rules
    assert f"debian/pipewire-airplay-gui.{UNIT}.service" in rules
    # Julian 13.12.: eingeschaltet und gestartet → keine --no-enable/--no-start
    line = next(x for x in rules.splitlines() if "dh_installsystemd " in x)
    assert f"--name={UNIT}" in line
    assert "--no-enable" not in line and "--no-start" not in line


def test_control_recommends_nftables_not_depends() -> None:
    control = (DEB / "control").read_text(encoding="utf-8")
    depends = re.search(r"^Depends:(.*?)^\S", control, re.S | re.M)
    recommends = re.search(r"^Recommends:(.*?)^\S", control, re.S | re.M)
    assert depends and recommends
    assert "nftables" not in depends.group(1)
    assert "nftables" in recommends.group(1)


def test_prerm_removes_table_only_on_remove_after_stop() -> None:
    text = (DEB / "pipewire-airplay-gui.prerm").read_text(encoding="utf-8")
    lines = text.splitlines()
    i_debhelper = lines.index("#DEBHELPER#")
    i_remove = next(i for i, x in enumerate(lines) if "-m pwairplay_counters --remove" in x)
    assert i_remove > i_debhelper  # erst stoppt dh_installsystemd den Dienst, dann Tabelle weg
    assert "/usr/bin/python3 -I -m pwairplay_counters --remove" in text
    code = [x for x in lines[i_debhelper:i_remove] if not x.lstrip().startswith("#")]
    assert "remove | deconfigure)" in [x.strip() for x in code]
    assert not any("upgrade" in x for x in code)


def test_postrm_fallback_deletes_only_own_table() -> None:
    text = (DEB / "pipewire-airplay-gui.postrm").read_text(encoding="utf-8")
    nft = [x for x in text.splitlines() if x.strip().startswith(("nft ", "/usr/sbin/nft "))]
    assert nft and all("delete table inet pwairplay" in x for x in nft)
    assert "flush ruleset" not in text


def test_unit_template_runs_module_from_system_python() -> None:
    unit = (ROOT / "src" / "pwairplay_counters" / "systemd" / f"{UNIT}.service").read_text(encoding="utf-8")
    assert "ExecStart=/usr/bin/python3 -I -m pwairplay_counters" in unit
    assert "ConditionPathExists=/usr/sbin/nft" in unit
    assert "DynamicUser=yes" in unit and "CapabilityBoundingSet=CAP_NET_ADMIN" in unit
    assert "WantedBy=multi-user.target" in unit
