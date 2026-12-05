"""XDG-Pfade und Umgebung (ohne gi)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

APP = "pipewire-airplay-gui"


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
        e = os.environ if env is None else env
        home = Path(e.get("HOME") or Path.home())
        config = Path(e.get("XDG_CONFIG_HOME") or home / ".config")
        state = Path(e.get("XDG_STATE_HOME") or home / ".local" / "state")
        runtime = e.get("XDG_RUNTIME_DIR")
        return cls(
            config_dir=config / APP,
            state_dir=state / APP,
            runtime_dir=Path(runtime) / APP if runtime else None,
        )
