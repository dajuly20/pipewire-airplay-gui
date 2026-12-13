"""Gemeinsame pytest-Einstellungen für pwairplay."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

# Läuft auch ohne Installation (z. B. `python3 -m pytest` direkt im Checkout).
if importlib.util.find_spec("pwairplay") is None:
    sys.path.insert(0, str(SRC))


@pytest.fixture
def fixture_dir() -> Path:
    """Verzeichnis mit den echten Systemausgaben (S1-1)."""
    return FIXTURES


@pytest.fixture
def src_env() -> dict[str, str]:
    """Umgebung für Kindprozesse, die pwairplay auch ohne Installation finden."""
    import os

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(SRC), env.get("PYTHONPATH", "")) if p)
    return env


@pytest.fixture(autouse=True)
def _no_host_package_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-10: Tests sehen nie die Paket-Unit des Rechners (``/usr/lib/systemd/user/…``), nur ein ``fs_root``,
    das der Test selbst vorgibt."""
    from pwairplay.services import discover

    for name in ("package_unit", "package_autostart"):
        orig = getattr(discover, name)

        def only_test_root(fs_root: Path = Path("/"), _orig: Any = orig) -> Path | None:
            return None if Path(fs_root) == Path("/") else _orig(fs_root)

        monkeypatch.setattr(discover, name, only_test_root)


@pytest.fixture(autouse=True)
def _no_host_traffic_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """ADR-0007: Tests lesen nie das echte ``/run/pipewire-airplay-gui/traffic.json`` des Rechners."""
    from pwairplay.services import traffic

    monkeypatch.setattr(traffic, "TRAFFIC_FILE", tmp_path / "keine-traffic.json")
