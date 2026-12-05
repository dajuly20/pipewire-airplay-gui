"""S2-9: config.yaml + settings.yaml laden, prüfen, zusammenführen, settings.yaml schreiben (ADR-0003)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pwairplay.config import (
    MAX_BYTES,
    Config,
    load,
    merge,
    update_settings,
    validate,
    with_hide_ids,
)
from pwairplay.errors import ConfigInvalid, ConfigTooNew
from pwairplay.system.paths import Paths

USER_YAML = """\
# Meine Regeln – von Hand gepflegt
version: 1
discovery:
  repair_addresses: off      # YAML 1.1: wird als False gelesen
rules:
  hide: [ "*Lars Boxen*" ]   # Kommentar bleibt
  hide_ids: [ kueche ]
  rename:
    "Onkyo*": "Wohnzimmer"
volume:
  max_percent: 80
"""


def paths(tmp: Path) -> Paths:
    return Paths(config_dir=tmp / "cfg", state_dir=tmp / "state", runtime_dir=None)


def write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def codes(res: object) -> set[str]:
    return {i.code for i in res.issues}  # type: ignore[attr-defined]


def test_missing_files_are_defaults(tmp_path: Path) -> None:
    res = load(paths(tmp_path))
    assert res.ok and res.config == Config() and res.issues == () and res.sources == ()


def test_merge_union_and_config_wins(tmp_path: Path) -> None:
    p = paths(tmp_path)
    write(p.config_file, USER_YAML)
    write(
        p.settings_file,
        "version: 1\nrules:\n  hide_ids: [sony-wohnzimmer, kueche]\n  rename:\n    'Onkyo*': 'Anders'\n"
        "volume:\n  max_percent: 50\n  start_percent: 20\n",
    )
    res = load(p)
    assert res.ok, res.issues
    c = res.config
    assert c.discovery.repair_addresses == "off"
    assert c.rules.hide == ("*Lars Boxen*",)
    assert c.rules.hide_ids == ("kueche", "sony-wohnzimmer")
    assert c.rules.rename == {"Onkyo*": "Wohnzimmer"}
    assert c.volume.max_percent == 80 and c.volume.start_percent == 20
    over = {i.path for i in res.issues if i.code == "overridden_by_config"}
    assert over == {'rules.rename["Onkyo*"]', "volume.max_percent"}


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("volume:\n  max_percent: 150\n", "volume.max_percent"),
        ("rules:\n  hide_ids: [Küche]\n", "rules.hide_ids"),
        ("rules:\n  address:\n    music.local: fe80::1\n", "rules.address"),
        ("targets:\n  - {id: a, name: A, port: 5000, host: a.local, ip: 1.2.3.4}\n", "targets[0]"),
        (
            "targets:\n  - {id: a, name: A, port: 5000, ip: 1.2.3.4}\n  - {id: a, name: B, port: 1, ip: 1.2.3.5}\n",
            "targets[1].id",
        ),
        ("discovery:\n  backend: docker\n", "discovery.backend"),
        ("preferences:\n  latency_ms: {kueche: -1}\n", "preferences.latency_ms"),
        ("- nur\n- eine Liste\n", ""),
        ("rules: [kaputt\n", ""),
    ],
)
def test_errors_give_defaults_and_config_invalid(tmp_path: Path, text: str, where: str) -> None:
    p = paths(tmp_path)
    write(p.config_file, "version: 1\n" + text if not text.startswith("-") else text)
    res = load(p)
    assert not res.ok and res.config == Config()
    err = res.errors[0]
    assert err.code == "config_invalid" and err.path.startswith(where)
    assert err.params["detail"].startswith("config.yaml")


def test_warnings_unknown_key_and_missing_version(tmp_path: Path) -> None:
    p = paths(tmp_path)
    write(p.config_file, "rules:\n  hide: []\n  zukunft: 1\npreferences:\n  default_target: x\n")
    res = load(p)
    assert res.ok
    assert {"unknown_key", "config_version_missing"} <= codes(res)
    assert {i.params.get("key") for i in res.issues if i.code == "unknown_key"} == {
        "rules.zukunft",
        "preferences.default_target",
    }


def test_too_new_and_too_large(tmp_path: Path) -> None:
    p = paths(tmp_path)
    write(p.settings_file, "version: 2\n")
    res = load(p)
    assert "config_too_new" in codes(res) and not res.ok
    with pytest.raises(ConfigTooNew):
        update_settings(p, with_hide_ids(["kueche"]))
    write(p.settings_file, "# " + "x" * MAX_BYTES + "\n")
    assert not load(p).ok


def test_update_settings_keeps_unknown_keys_and_never_touches_config(tmp_path: Path) -> None:
    p = paths(tmp_path)
    write(p.config_file, USER_YAML)
    write(p.settings_file, "version: 1\nzukunft:\n  wert: 3\nrules:\n  hide: ['*Test*']\n")
    before_cfg = p.config_file.read_bytes()
    old_settings = p.settings_file.read_bytes()
    assert update_settings(p, with_hide_ids(["onkyo-tx-nr575e-e6c195", "kueche"]))
    assert p.config_file.read_bytes() == before_cfg  # Kommentare unangetastet
    assert (p.config_dir / "settings.yaml.bak").read_bytes() == old_settings
    text = p.settings_file.read_text(encoding="utf-8")
    assert text.startswith("# settings.yaml")
    assert "zukunft:" in text and "'*Test*'" in text
    res = load(p)
    assert res.settings["rules"]["hide_ids"] == ("kueche", "onkyo-tx-nr575e-e6c195")
    assert not any(p.config_dir.glob(".settings.yaml.tmp-*"))
    # Gleiches noch einmal → keine Änderung, kein neues .bak
    assert not update_settings(p, with_hide_ids(["kueche", "onkyo-tx-nr575e-e6c195"]))
    # Leeren entfernt den Schlüssel, rules.hide bleibt
    assert update_settings(p, with_hide_ids([]))
    assert "hide_ids" not in p.settings_file.read_text(encoding="utf-8")
    assert load(p).config.rules.hide == ("*Lars Boxen*", "*Test*")


def test_update_settings_quotes_yaml11_words(tmp_path: Path) -> None:
    p = paths(tmp_path)
    write(p.settings_file, "version: 1\ndiscovery:\n  repair_addresses: 'off'\n")
    update_settings(p, with_hide_ids(["kueche"]))
    assert load(p).config.discovery.repair_addresses == "off"


def test_update_settings_refuses_broken_file_and_invalid_result(tmp_path: Path) -> None:
    p = paths(tmp_path)
    write(p.settings_file, "rules: [kaputt\n")
    broken = p.settings_file.read_bytes()
    with pytest.raises(ConfigInvalid):
        update_settings(p, with_hide_ids(["kueche"]))
    assert p.settings_file.read_bytes() == broken
    write(p.settings_file, "version: 1\nvolume:\n  max_percent: 500\n")
    with pytest.raises(ConfigInvalid):
        update_settings(p, with_hide_ids(["kueche"]))
    p.settings_file.unlink()
    with pytest.raises(ConfigInvalid):
        update_settings(p, with_hide_ids(["NICHT gültig"]))
    assert not p.settings_file.exists()


def test_validate_and_merge_pure() -> None:
    part, issues = validate({"version": 1, "rules": {"hide_ids": ["a", "a", "b"]}}, source="settings")
    assert issues == [] and part["rules"]["hide_ids"] == ("a", "b")
    cfg, _ = merge({"rules": {"hide_ids": ("c",)}}, part)
    assert cfg.rules.hide_ids == ("c", "a", "b")
