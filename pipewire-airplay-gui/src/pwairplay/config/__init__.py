"""Nutzer-Konfiguration laden, prüfen, migrieren und schreiben (ADR-0003).

Stand S1-4: nur die Datenklassen mit Standardwerten, die ``status`` braucht. Laden/Prüfen/Zusammenführen von
config.yaml + settings.yaml folgt in einem eigenen Auftrag; bis dahin meldet ``status_config`` vorhandene Dateien
als Hinweis ``config_not_loaded`` statt sie still zu ignorieren.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from pwairplay.system.paths import Paths


@dataclass(frozen=True, slots=True)
class DiscoveryConfig:
    enabled: bool = True
    backend: Literal["auto", "systemd", "child"] = "auto"
    ipv4_only: bool = True
    repair_addresses: Literal["auto", "ask", "off"] = "auto"


@dataclass(frozen=True, slots=True)
class Rules:
    hide: tuple[str, ...] = ()
    rename: Mapping[str, str] = field(default_factory=dict)  # Glob → Anzeigename (Dateireihenfolge)
    address: Mapping[str, str] = field(default_factory=dict)  # Rechnername → IPv4


@dataclass(frozen=True, slots=True)
class ManualTarget:
    id: str
    name: str
    port: int
    host: str | None = None
    ip: str | None = None
    transport: Literal["udp", "tcp"] = "udp"
    encryption: Literal["none", "RSA", "auth_setup"] = "none"


@dataclass(frozen=True, slots=True)
class Config:
    version: int = 1
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    rules: Rules = field(default_factory=Rules)
    targets: tuple[ManualTarget, ...] = ()


@dataclass(frozen=True, slots=True)
class ConfigIssue:
    code: str
    path: str
    source: str
    severity: Literal["error", "warning"]
    params: Mapping[str, str] = field(default_factory=dict)


def status_config(paths: Paths) -> tuple[Config, list[ConfigIssue]]:
    """Config für ``status``. S1-4: Standardwerte; vorhandene Dateien → Warnung ``config_not_loaded``."""
    issues = [
        ConfigIssue("config_not_loaded", "", p.name, "warning", {"path": str(p)})
        for p in (paths.config_file, paths.settings_file)
        if p.exists()
    ]
    return Config(), issues
