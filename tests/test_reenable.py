"""0.1.2: Nach ``airplayctl uninstall`` (Paket) + späterer Neuinstallation startet wieder alles (Julian-Bug).

uninstall maskiert die Paket-Unit (Link nach /dev/null) und sperrt den Tray-Autostart; beides liegt im Benutzerordner
und überlebt ``apt purge``. Lösung: uninstall schreibt eine Markierung, ``ensure`` hebt Maske und Sperre auf, wenn die
postinst bei einer frischen Installation (nicht bei Upgrade)
``/var/lib/pipewire-airplay-gui/installed-at`` neuer als die Markierung schreibt. Fremde Masken (ohne Markierung) bleiben unangetastet.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pwairplay.services import ensure as ens
from pwairplay.services import uninstall as un
from pwairplay.services.discover import DISCOVER_UNIT
from pwairplay.services.install import install
from test_apply import make
from test_ensure import _ok_check, pkg_root


def _mask_link(ctx: object) -> Path:
    link = ctx.paths.config_dir.parent / "systemd" / "user" / DISCOVER_UNIT  # type: ignore[attr-defined]
    link.parent.mkdir(parents=True, exist_ok=True)
    if not link.is_symlink():
        link.symlink_to(os.devnull)
    return link


def _installed_at(root: Path, when: float) -> None:
    """postinst bei frischer Installation: /var/lib/pipewire-airplay-gui/installed-at mit Unix-Zeit."""
    f = root / "var" / "lib" / "pipewire-airplay-gui" / "installed-at"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"{int(when)}\n", encoding="ascii")


def _uninstalled(tmp_path: Path) -> tuple[object, object, Path, Path]:
    ctx, sim = make(tmp_path, active=True, pid=10)
    root = pkg_root(tmp_path)
    plan = un.plan_uninstall(ctx, fs_root=root)
    un.execute(ctx, plan)
    assert plan.ok, plan.errors
    marker = un.uninstalled_marker(ctx.paths.state_dir)
    assert marker.exists()
    data = json.loads(marker.read_text(encoding="utf-8"))
    assert data["masked"] == [DISCOVER_UNIT] and data["autostart_blocked"] and data["time"]
    assert "Neuinstallation" in un.format_text(plan)
    _mask_link(ctx)
    return ctx, sim, root, marker


def test_reinstalled_package_unmasks_and_unblocks(tmp_path: Path) -> None:
    ctx, sim, root, marker = _uninstalled(tmp_path)
    _installed_at(root, marker.stat().st_mtime + 60)  # apt install danach
    block = ctx.paths.config_dir.parent / "autostart" / f"{un.APP_ID}.desktop"  # type: ignore[attr-defined]
    assert block.exists()
    sim.calls.clear()  # type: ignore[attr-defined]
    res = ens.ensure(ctx, fs_root=root)  # type: ignore[arg-type]
    assert res.ok and res.reenabled, res.error
    assert sim.verbs()[0] == ("unmask", DISCOVER_UNIT)  # type: ignore[attr-defined]
    assert not marker.exists() and not block.exists()
    assert ens.to_json(res)["reenabled"] is True
    sim.assert_audio_untouched()  # type: ignore[attr-defined]


def test_same_install_stays_off_with_hint(tmp_path: Path) -> None:
    ctx, sim, root, marker = _uninstalled(tmp_path)
    _installed_at(root, marker.stat().st_mtime - 3600)  # frische Installation vor dem uninstall
    sim.calls.clear()  # type: ignore[attr-defined]
    res = ens.ensure(ctx, fs_root=root)  # type: ignore[arg-type]
    assert not res.ok and res.error is not None and res.error[0] == "masked_by_uninstall"
    assert "airplayctl install --yes" in res.error[1]
    assert sim.verbs() == [] and marker.exists()  # type: ignore[attr-defined]
    assert ens.to_json(res)["reenabled"] is False


def test_missing_installed_at_counts_as_same_install(tmp_path: Path) -> None:
    ctx, sim, root, _marker = _uninstalled(tmp_path)
    sim.calls.clear()  # type: ignore[attr-defined]
    res = ens.ensure(ctx, fs_root=root)  # type: ignore[arg-type]
    assert res.error is not None and res.error[0] == "masked_by_uninstall" and sim.verbs() == []  # type: ignore[attr-defined]


def test_foreign_mask_without_marker_is_never_touched(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, masked=True)
    _mask_link(ctx)
    root = tmp_path / "root"
    _installed_at(root, 4102444800)  # sehr neu
    res = ens.ensure(ctx, fs_root=root)
    assert res.error is not None and res.error[0] == "masked" and not res.reenabled
    assert sim.verbs() == []


def test_marker_but_unit_not_linked_to_devnull_is_not_ours(tmp_path: Path) -> None:
    ctx, sim = make(tmp_path, masked=True)  # z. B. maskiert über /etc/systemd/user (Admin)
    marker = un.uninstalled_marker(ctx.paths.state_dir)
    marker.parent.mkdir(parents=True)
    marker.write_text("{}", encoding="utf-8")
    root = tmp_path / "root"
    _installed_at(root, marker.stat().st_mtime + 60)
    res = ens.ensure(ctx, fs_root=root)
    assert res.error is not None and res.error[0] == "masked" and sim.verbs() == []


def test_install_clears_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, sim, root, marker = _uninstalled(tmp_path)
    assert ens.uninstall_mask_state(ctx.paths, root) == "same_install"  # type: ignore[attr-defined]
    _ok_check(monkeypatch)
    res = install(ctx, yes=True, fs_root=root)  # type: ignore[arg-type]
    assert res.ok, res.errors
    assert ("unmask", DISCOVER_UNIT) in sim.verbs() and not marker.exists()  # type: ignore[attr-defined]


def test_upgrade_does_not_reenable(tmp_path: Path) -> None:
    """Upgrade: dpkg-Dateien neu, installed-at bleibt alt → weiter abgeschaltet."""
    ctx, sim, root, marker = _uninstalled(tmp_path)
    _installed_at(root, marker.stat().st_mtime - 3600)
    lst = root / "var" / "lib" / "dpkg" / "info" / "pipewire-airplay-gui.list"
    lst.parent.mkdir(parents=True)
    lst.write_text("/usr/bin/airplayctl\n", encoding="utf-8")
    os.utime(lst, (marker.stat().st_mtime + 60, marker.stat().st_mtime + 60))
    res = ens.ensure(ctx, fs_root=root)  # type: ignore[arg-type]
    assert res.error is not None and res.error[0] == "masked_by_uninstall" and not res.reenabled


DEB = Path(__file__).resolve().parent.parent / "packaging" / "debian"


def test_postinst_writes_installed_at_only_on_fresh_install() -> None:
    text = (DEB / "pipewire-airplay-gui.postinst").read_text(encoding="utf-8")
    assert 'if [ -z "${2:-}" ]; then' in text and "mark_fresh_install" in text
    assert '"${DPKG_ROOT:-}/var/lib/pipewire-airplay-gui"' in text
    assert text.count("installed-at") >= 1 and "rm " not in text


def test_postrm_purges_only_own_state_dir() -> None:
    path = DEB / "pipewire-airplay-gui.postrm"
    assert os.access(path, os.X_OK)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == "#!/bin/sh" and "set -e" in lines
    assert lines.count("#DEBHELPER#") == 1 and sum("#DEBHELPER#" in x for x in lines) == 1
    code = [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]
    rms = [x for x in code if "rm " in x]
    assert rms == ['rm -rf -- "${DPKG_ROOT:-}/var/lib/pipewire-airplay-gui" || true']
    assert 'if [ "$1" = "purge" ]; then' in code
    for word in ("systemctl", "restart", "pipewire.service", "wireplumber", "pipewire-pulse", "/home", "~"):
        assert not any(word in x for x in code), word
