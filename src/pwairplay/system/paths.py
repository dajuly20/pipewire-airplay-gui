"""XDG-Pfade und Umgebung (ohne gi)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

APP = "pipewire-airplay-gui"


def _xdg(env: Mapping[str, str], key: str) -> str | None:
    """Wert einer XDG-Variable, nur wenn absolut."""
    value = env.get(key) or ""
    return value if value.startswith("/") else None


@dataclass(frozen=True, slots=True)
class Paths:
    config_dir: Path
    state_dir: Path
    runtime_dir: Path | None

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.yaml"

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.yaml"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def discover_conf(self) -> Path:
        return self.state_dir / "discover.conf"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Paths:
        """Pfade nach XDG. Relative ``XDG_*``-Werte sind laut Spezifikation ungültig und werden verworfen
        (sonst hinge der Ort vom aktuellen Ordner ab)."""
        e = os.environ if env is None else env
        home = Path(e.get("HOME") or Path.home())
        config = Path(_xdg(e, "XDG_CONFIG_HOME") or home / ".config")
        state = Path(_xdg(e, "XDG_STATE_HOME") or home / ".local" / "state")
        runtime = _xdg(e, "XDG_RUNTIME_DIR")
        return cls(
            config_dir=config / APP,
            state_dir=state / APP,
            runtime_dir=Path(runtime) / APP if runtime else None,
        )
