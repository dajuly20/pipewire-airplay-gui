"""Nutzer-Konfiguration laden, prüfen, zusammenführen und ``settings.yaml`` schreiben (ADR-0003).

Zwei Dateien, gleiche Struktur (Schema Version 1):

- ``config.yaml``  – nur der Mensch schreibt sie; das Programm liest sie nur (Kommentare bleiben unberührt).
- ``settings.yaml`` – nur das Programm schreibt sie (Fenster, ``airplayctl hide/show``), über
  :func:`update_settings`: atomar, vorher ``settings.yaml.bak``, unbekannte Schlüssel bleiben erhalten.

Zusammenführen (ADR-0003 §1): Listen (``rules.hide``, ``rules.hide_ids``, ``targets``,
``preferences.app_routes``) werden **vereinigt**; Zuordnungen und Einzelwerte: ``config.yaml`` gewinnt
(Warnung ``overridden_by_config``). Für das Ausblenden heißt das: was ``config.yaml`` ausblendet, kann die
Oberfläche nicht wieder einblenden (sie zeigt es schreibgeschützt an); ``settings.yaml`` kann nur zusätzlich
ausblenden. Es gibt bewusst keinen „show“-Schlüssel, der config.yaml überstimmt.

``rules.hide_ids`` (Nachtrag S2-9 zu ADR-0003): exakte Ziel-IDs (ADR-0001), die keinen Ausgang bekommen. Das ist
der Schreibweg der Häkchen im Fenster und von ``airplayctl hide/show``; ``rules.hide`` bleibt für Globs auf den
Anzeigenamen.

Paket ``config`` ist reine Daten + Laden/Prüfen (ADR-0001): kein gi, kein Runner, kein Avahi.
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import ipaddress
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from pwairplay.errors import ConfigInvalid, ConfigTooNew
from pwairplay.system.files import atomic_write_bytes
from pwairplay.system.paths import Paths

SUPPORTED_VERSION = 1
MAX_BYTES = 256 * 1024
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")  # wie discovery.identity.ID_RE (ADR-0001 §4)
SETTINGS_HEADER = (
    "# settings.yaml – wird von pipewire-airplay-gui geschrieben (Fenster, airplayctl hide/show).\n"
    "# Eigene Regeln bitte in config.yaml eintragen; diese Datei wird bei jeder Änderung neu geschrieben.\n"
)

Source = Literal["config", "settings"]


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
    hide_ids: tuple[str, ...] = ()  # exakte Ziel-IDs ohne Ausgang (S2-9)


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
class VolumeConfig:
    start_percent: int = 30
    max_percent: int = 100


@dataclass(frozen=True, slots=True)
class AppRoute:
    app: str
    target: str


@dataclass(frozen=True, slots=True)
class Preferences:
    on_target_lost: Literal["pause", "laptop"] = "pause"
    latency_ms: Mapping[str, int] = field(default_factory=dict)
    app_routes: tuple[AppRoute, ...] = ()


@dataclass(frozen=True, slots=True)
class Config:
    version: int = 1
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    rules: Rules = field(default_factory=Rules)
    targets: tuple[ManualTarget, ...] = ()
    volume: VolumeConfig = field(default_factory=VolumeConfig)
    preferences: Preferences = field(default_factory=Preferences)


@dataclass(frozen=True, slots=True)
class ConfigIssue:
    code: str
    path: str
    source: str
    severity: Literal["error", "warning"]
    params: Mapping[str, str] = field(default_factory=dict)


#: Geprüfter Teil einer Datei: nur vorhandene, gültige Werte, verschachtelt wie die Datei
#: (z. B. ``{"rules": {"hide_ids": ("kueche",)}}``). Fehlt ein Schlüssel, gilt der Standardwert.
PartialConfig = dict[str, Any]


@dataclass(frozen=True, slots=True)
class LoadResult:
    config: Config
    issues: tuple[ConfigIssue, ...]
    user: PartialConfig  # aus config.yaml (geprüft)
    settings: PartialConfig  # aus settings.yaml (geprüft)
    sources: tuple[Path, ...]  # vorhandene Dateien

    @property
    def errors(self) -> tuple[ConfigIssue, ...]:
        return tuple(i for i in self.issues if i.severity == "error")

    @property
    def ok(self) -> bool:
        return not self.errors


# ---------------------------------------------------------------- Prüfen

_SCHEMA_KEYS: Mapping[str, frozenset[str]] = {
    "": frozenset({"version", "discovery", "rules", "targets", "volume", "preferences"}),
    "discovery": frozenset({"enabled", "backend", "ipv4_only", "repair_addresses"}),
    "rules": frozenset({"hide", "hide_ids", "rename", "address"}),
    "volume": frozenset({"start_percent", "max_percent"}),
    "preferences": frozenset({"on_target_lost", "latency_ms", "app_routes"}),
    "targets[]": frozenset({"id", "name", "host", "ip", "port", "transport", "encryption"}),
}


class _V:
    """Sammelt die Meldungen einer Datei."""

    def __init__(self, source: Source) -> None:
        self.source = source
        self.file = f"{source}.yaml"
        self.issues: list[ConfigIssue] = []

    def err(self, path: str, detail: str) -> None:
        where = f"{self.file}: {path}: " if path else f"{self.file}: "
        self.issues.append(
            ConfigIssue(
                "config_invalid", path, self.file, "error", {"detail": where + detail, "file": self.file}
            )
        )

    def warn(self, code: str, path: str, **params: str) -> None:
        self.issues.append(ConfigIssue(code, path, self.file, "warning", {"file": self.file, **params}))

    def unknown(self, section: str, data: Mapping[Any, Any], prefix: str) -> None:
        allowed = _SCHEMA_KEYS[section]
        for k in data:
            if k not in allowed:
                self.warn("unknown_key", f"{prefix}{k}", key=f"{prefix}{k}")


def _is_ipv4(value: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(value), ipaddress.IPv4Address)
    except ValueError:
        return False


def _enum(
    v: _V, data: Mapping[str, Any], key: str, path: str, allowed: tuple[str, ...], out: dict[str, Any]
) -> None:
    if key not in data:
        return
    val = data[key]
    if key == "repair_addresses" and val is False:  # YAML 1.1: unquotiertes off → False
        val = "off"
    if not isinstance(val, str) or val not in allowed:
        v.err(path, "erlaubt: " + ", ".join(allowed))
        return
    out[key] = val


def _bool(v: _V, data: Mapping[str, Any], key: str, path: str, out: dict[str, Any]) -> None:
    if key in data:
        if isinstance(data[key], bool):
            out[key] = data[key]
        else:
            v.err(path, "Wert muss true oder false sein")


def _int(v: _V, data: Mapping[str, Any], key: str, path: str, lo: int, hi: int, out: dict[str, Any]) -> None:
    if key not in data:
        return
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int) or not lo <= val <= hi:
        v.err(path, f"Ganzzahl {lo}..{hi} erwartet")
        return
    out[key] = val


def _str_list(v: _V, val: Any, path: str) -> tuple[str, ...] | None:
    if val is None:
        return ()
    if not isinstance(val, list):
        v.err(path, "Liste erwartet")
        return None
    out: list[str] = []
    for i, item in enumerate(val):
        if not isinstance(item, str) or not item.strip():
            v.err(f"{path}[{i}]", "Wert muss Text sein")
            return None
        out.append(item)
    return tuple(out)


def _section(v: _V, raw: Mapping[str, Any], key: str) -> Mapping[str, Any] | None:
    val = raw.get(key)
    if val is None:
        return None
    if not isinstance(val, dict):
        v.err(key, "Abschnitt muss eine Zuordnung sein")
        return None
    v.unknown(key, val, key + ".")
    return val


def validate(raw: Any, *, source: Source) -> tuple[PartialConfig, list[ConfigIssue]]:
    """Rohdaten einer Datei prüfen. Rückgabe: geprüfte Teil-Config und Meldungen (Fehler + Warnungen)."""
    v = _V(source)
    out: PartialConfig = {}
    if raw is None:
        return out, v.issues
    if not isinstance(raw, dict):
        v.err("", "oberste Ebene muss eine Zuordnung sein")
        return out, v.issues
    v.unknown("", raw, "")

    if "version" not in raw:
        v.warn("config_version_missing", "version")
    else:
        ver = raw["version"]
        if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
            v.err("version", "Ganzzahl ≥ 1 erwartet")
        elif ver > SUPPORTED_VERSION:
            v.issues.append(
                ConfigIssue(
                    "config_too_new",
                    "version",
                    v.file,
                    "error",
                    {"file": v.file, "version": str(ver), "supported": str(SUPPORTED_VERSION)},
                )
            )
        else:
            out["version"] = ver

    if (d := _section(v, raw, "discovery")) is not None:
        o: dict[str, Any] = {}
        _bool(v, d, "enabled", "discovery.enabled", o)
        _enum(v, d, "backend", "discovery.backend", ("auto", "systemd", "child"), o)
        _bool(v, d, "ipv4_only", "discovery.ipv4_only", o)
        _enum(v, d, "repair_addresses", "discovery.repair_addresses", ("auto", "ask", "off"), o)
        out["discovery"] = o

    if (r := _section(v, raw, "rules")) is not None:
        out["rules"] = _rules(v, r)

    if raw.get("targets") is not None:
        tl = raw["targets"]
        if not isinstance(tl, list):
            v.err("targets", "Liste erwartet")
        else:
            seen: set[str] = set()
            found = [_target(v, t, f"targets[{i}]", seen) for i, t in enumerate(tl)]
            out["targets"] = tuple(t for t in found if t is not None)

    if (vol := _section(v, raw, "volume")) is not None:
        o = {}
        _int(v, vol, "start_percent", "volume.start_percent", 0, 100, o)
        _int(v, vol, "max_percent", "volume.max_percent", 1, 100, o)
        out["volume"] = o

    if (pr := _section(v, raw, "preferences")) is not None:
        out["preferences"] = _preferences(v, pr)
    return out, v.issues


def _rules(v: _V, r: Mapping[str, Any]) -> dict[str, Any]:
    o: dict[str, Any] = {}
    if "hide" in r and (h := _str_list(v, r["hide"], "rules.hide")) is not None:
        o["hide"] = h
    if "hide_ids" in r and (ids := _str_list(v, r["hide_ids"], "rules.hide_ids")) is not None:
        bad = [i for i in ids if not ID_RE.match(i)]
        if bad:
            v.err("rules.hide_ids", f"ungültige Ziel-ID {bad[0]!r}")
        else:
            o["hide_ids"] = tuple(dict.fromkeys(ids))
    for key in ("rename", "address"):
        if r.get(key) is None:
            continue
        m = r[key]
        if not isinstance(m, dict):
            v.err(f"rules.{key}", "Zuordnung erwartet")
            continue
        good: dict[str, str] = {}
        for mk, mv in m.items():
            p = f'rules.{key}["{mk}"]'
            if not isinstance(mk, str) or not isinstance(mv, str) or not mv.strip():
                v.err(p, "Wert muss Text sein")
            elif key == "address" and not _is_ipv4(mv):
                v.err(p, "IPv4-Adresse erwartet")
            else:
                good[mk] = mv
        o[key] = good
    return o


def _preferences(v: _V, pr: Mapping[str, Any]) -> dict[str, Any]:
    o: dict[str, Any] = {}
    _enum(v, pr, "on_target_lost", "preferences.on_target_lost", ("pause", "laptop"), o)
    if pr.get("latency_ms") is not None:
        lm = pr["latency_ms"]
        if not isinstance(lm, dict):
            v.err("preferences.latency_ms", "Zuordnung erwartet")
        else:
            good: dict[str, int] = {}
            for k, val in lm.items():
                p = f'preferences.latency_ms["{k}"]'
                if not isinstance(k, str) or not ID_RE.match(k):
                    v.err(p, "ungültige Ziel-ID")
                elif isinstance(val, bool) or not isinstance(val, int) or not 0 <= val <= 10000:
                    v.err(p, "Ganzzahl 0..10000 erwartet")
                else:
                    good[k] = val
            o["latency_ms"] = good
    if pr.get("app_routes") is not None:
        ar = pr["app_routes"]
        if not isinstance(ar, list):
            v.err("preferences.app_routes", "Liste erwartet")
        else:
            routes: list[AppRoute] = []
            for i, item in enumerate(ar):
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("app"), str)
                    or not isinstance(item.get("target"), str)
                    or not ID_RE.match(item["target"])
                ):
                    v.err(f"preferences.app_routes[{i}]", "app (Text) und target (Ziel-ID) erwartet")
                else:
                    routes.append(AppRoute(item["app"], item["target"]))
            o["app_routes"] = tuple(routes)
    return o


def _target(v: _V, t: Any, path: str, seen: set[str]) -> ManualTarget | None:
    if not isinstance(t, dict):
        v.err(path, "Zuordnung erwartet")
        return None
    v.unknown("targets[]", t, path + ".")
    tid, name, port = t.get("id"), t.get("name"), t.get("port")
    host, ip = t.get("host"), t.get("ip")
    transport, encryption = t.get("transport", "udp"), t.get("encryption", "none")
    problem: tuple[str, str] | None = None
    if not isinstance(tid, str) or not ID_RE.match(tid):
        problem = (".id", "ungültige Ziel-ID")
    elif tid in seen:
        problem = (".id", f"doppelte id {tid!r}")
    elif not isinstance(name, str) or not name.strip():
        problem = (".name", "Wert muss Text sein")
    elif isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        problem = (".port", "Port 1..65535 erwartet")
    elif (host is None) == (ip is None):
        problem = ("", "genau eins von host und ip angeben")
    elif host is not None and (not isinstance(host, str) or not host.strip()):
        problem = (".host", "Wert muss Text sein")
    elif ip is not None and (not isinstance(ip, str) or not _is_ipv4(ip)):
        problem = (".ip", "IPv4-Adresse erwartet")
    elif transport not in ("udp", "tcp"):
        problem = (".transport", "erlaubt: udp, tcp")
    elif encryption not in ("none", "RSA", "auth_setup"):
        problem = (".encryption", "erlaubt: none, RSA, auth_setup")
    if isinstance(tid, str):
        seen.add(tid)
    if (
        problem is not None
        or not isinstance(tid, str)
        or not isinstance(name, str)
        or not isinstance(port, int)
    ):
        if problem is not None:
            v.err(path + problem[0], problem[1])
        return None
    return ManualTarget(tid, name, port, host, ip, transport, encryption)


# ---------------------------------------------------------------- Zusammenführen


def _get(p: PartialConfig, section: str, key: str) -> Any:
    return (p.get(section) or {}).get(key)


def _overridden(path: str) -> ConfigIssue:
    return ConfigIssue(
        "overridden_by_config", path, "settings.yaml", "warning", {"path": path, "file": "settings.yaml"}
    )


def merge(user: PartialConfig, settings: PartialConfig) -> tuple[Config, list[ConfigIssue]]:
    """config.yaml (``user``) + settings.yaml → Config. Listen vereinigt, sonst gewinnt config.yaml."""
    issues: list[ConfigIssue] = []

    def scalar(section: str, key: str, default: Any) -> Any:
        u, s = _get(user, section, key), _get(settings, section, key)
        if u is not None and s is not None and u != s:
            issues.append(_overridden(f"{section}.{key}"))
        return u if u is not None else (s if s is not None else default)

    def mapping(section: str, key: str) -> dict[str, Any]:
        u = dict(_get(user, section, key) or {})
        out = dict(u)
        for k, val in (_get(settings, section, key) or {}).items():
            if k not in u:
                out[k] = val
            elif u[k] != val:
                issues.append(_overridden(f'{section}.{key}["{k}"]'))
        return out

    def union(section: str, key: str) -> tuple[Any, ...]:
        return tuple(
            dict.fromkeys([*(_get(user, section, key) or ()), *(_get(settings, section, key) or ())])
        )

    tmap: dict[str, ManualTarget] = {t.id: t for t in user.get("targets", ())}
    for t in settings.get("targets", ()):
        if t.id not in tmap:
            tmap[t.id] = t
        elif tmap[t.id] != t:
            issues.append(_overridden(f"targets[{t.id}]"))
    d0, v0, p0 = DiscoveryConfig(), VolumeConfig(), Preferences()
    cfg = Config(
        version=SUPPORTED_VERSION,
        discovery=DiscoveryConfig(
            enabled=scalar("discovery", "enabled", d0.enabled),
            backend=scalar("discovery", "backend", d0.backend),
            ipv4_only=scalar("discovery", "ipv4_only", d0.ipv4_only),
            repair_addresses=scalar("discovery", "repair_addresses", d0.repair_addresses),
        ),
        rules=Rules(
            hide=union("rules", "hide"),
            rename=mapping("rules", "rename"),
            address=mapping("rules", "address"),
            hide_ids=union("rules", "hide_ids"),
        ),
        targets=tuple(tmap.values()),
        volume=VolumeConfig(
            start_percent=scalar("volume", "start_percent", v0.start_percent),
            max_percent=scalar("volume", "max_percent", v0.max_percent),
        ),
        preferences=Preferences(
            on_target_lost=scalar("preferences", "on_target_lost", p0.on_target_lost),
            latency_ms=mapping("preferences", "latency_ms"),
            app_routes=union("preferences", "app_routes"),
        ),
    )
    return cfg, issues


# ---------------------------------------------------------------- Laden


def read_raw(path: Path, source: Source) -> tuple[Any, list[ConfigIssue]]:
    """YAML-Datei lesen (``yaml.safe_load``, höchstens :data:`MAX_BYTES`). Fehlt sie → ``None`` ohne Meldung."""
    v = _V(source)
    try:
        with path.open("rb") as fh:
            data = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None, []
    except OSError as exc:
        v.err("", f"nicht lesbar ({exc.strerror or exc})")
        return None, v.issues
    if len(data) > MAX_BYTES:
        v.err("", f"Datei größer als {MAX_BYTES // 1024} KB")
        return None, v.issues
    try:
        return yaml.safe_load(data.decode("utf-8")), []
    except UnicodeDecodeError:
        v.err("", "kein gültiges UTF-8")
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        v.err("", f"YAML-Fehler in Zeile {mark.line + 1}" if mark is not None else "YAML-Fehler")
    return None, v.issues


def load(paths: Paths) -> LoadResult:
    """Beide Dateien lesen, prüfen, zusammenführen. Fehlende Dateien sind gültig (Standardwerte).

    Bei Fehlern (``severity == "error"``) enthält ``config`` die Standardwerte (ADR-0003 §3: ``status`` läuft
    weiter, ``apply`` verweigert).
    """
    issues: list[ConfigIssue] = []
    parts: dict[str, PartialConfig] = {}
    sources: list[Path] = []
    files: tuple[tuple[Source, Path], ...] = (
        ("config", paths.config_file),
        ("settings", paths.settings_file),
    )
    for src, path in files:
        raw, read_issues = read_raw(path, src)
        if path.exists():
            sources.append(path)
        part, more = validate(raw, source=src)
        issues += read_issues + more
        parts[src] = part
    cfg, merge_issues = merge(parts["config"], parts["settings"])
    issues += merge_issues
    if any(i.severity == "error" for i in issues):
        cfg = Config()
    return LoadResult(cfg, tuple(issues), parts["config"], parts["settings"], tuple(sources))


def status_config(paths: Paths) -> tuple[Config, list[ConfigIssue]]:
    """Config + Meldungen für ``status``, ``apply`` und Tray (Kurzform von :func:`load`)."""
    res = load(paths)
    return res.config, list(res.issues)


# ---------------------------------------------------------------- settings.yaml schreiben

#: Änderung an den Rohdaten von settings.yaml: bekommt eine Kopie, gibt die neuen Rohdaten zurück.
SettingsChange = Callable[[dict[str, Any]], dict[str, Any]]


@contextlib.contextmanager
def _settings_lock(paths: Paths) -> Iterator[None]:
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.config_dir / ".settings.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def render_settings(raw: Mapping[str, Any]) -> str:
    """Rohdaten → Text von settings.yaml (Kopfkommentar, Reihenfolge erhalten, UTF-8). PyYAML setzt Werte wie
    ``"off"`` selbst in Anführungszeichen, damit sie nicht als Wahrheitswert zurückkommen."""
    body = yaml.safe_dump(dict(raw), sort_keys=False, allow_unicode=True, default_flow_style=False)
    return SETTINGS_HEADER + body


def preview_settings(paths: Paths, change: SettingsChange) -> tuple[dict[str, Any], PartialConfig]:
    """Wie :func:`update_settings`, aber ohne zu schreiben: (neue Rohdaten, geprüfte Teil-Config)."""
    raw, issues = read_raw(paths.settings_file, "settings")
    if issues:
        raise ConfigInvalid(issues[0].params.get("detail", "settings.yaml"))
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigInvalid("settings.yaml: oberste Ebene muss eine Zuordnung sein")
    ver = raw.get("version")
    if isinstance(ver, int) and not isinstance(ver, bool) and ver > SUPPORTED_VERSION:
        raise ConfigTooNew(f"settings.yaml: Version {ver} ist neuer als {SUPPORTED_VERSION}", version=ver)
    _old, old_problems = validate(raw, source="settings")
    old_errors = [p for p in old_problems if p.severity == "error"]
    if old_errors:  # kaputte Datei nicht überschreiben: erst von Hand reparieren (Sicherung wäre sonst Müll)
        raise ConfigInvalid(old_errors[0].params.get("detail", "settings.yaml"))
    new = change(copy.deepcopy(raw))
    new = {"version": SUPPORTED_VERSION, **{k: val for k, val in new.items() if k != "version"}}
    part, problems = validate(new, source="settings")
    errors = [p for p in problems if p.severity == "error"]
    if errors:
        raise ConfigInvalid(errors[0].params.get("detail", "settings.yaml"))
    return new, part


def update_settings(paths: Paths, change: SettingsChange) -> bool:
    """Einziger Schreibweg für settings.yaml. Rückgabe: True, wenn die Datei geändert wurde.

    Liest die Rohdaten (unbekannte Schlüssel bleiben erhalten), wendet ``change`` an, prüft das Ergebnis
    (:class:`ConfigInvalid` bei Fehlern, :class:`ConfigTooNew` bei neuerer Version → nichts geschrieben),
    sichert die alte Datei als ``settings.yaml.bak`` und schreibt atomar. ``config.yaml`` wird nie berührt.
    """
    with _settings_lock(paths):
        new, _part = preview_settings(paths, change)
        data = render_settings(new).encode("utf-8")
        old = paths.settings_file.read_bytes() if paths.settings_file.exists() else None
        if old == data or (old is None and set(new) == {"version"}):  # nichts zu speichern: keine leere Datei
            return False
        if old is not None:
            atomic_write_bytes(paths.settings_file.with_name("settings.yaml.bak"), old, mode=0o600)
        atomic_write_bytes(paths.settings_file, data, mode=0o600)
        return True


def edit_hide_ids(fn: Callable[[frozenset[str]], Iterable[str]]) -> SettingsChange:
    """:data:`SettingsChange` für ``rules.hide_ids``: ``fn`` bekommt die **frisch unter der Sperre gelesenen** IDs
    aus settings.yaml und liefert die neuen (sortiert gespeichert; leer → Schlüssel entfernen). So gehen
    gleichzeitige Änderungen (Fenster + CLI) nicht verloren."""

    def change(raw: dict[str, Any]) -> dict[str, Any]:
        rules = raw.get("rules")
        rules = dict(rules) if isinstance(rules, dict) else {}
        cur = rules.get("hide_ids")
        current = frozenset(x for x in cur if isinstance(x, str)) if isinstance(cur, list) else frozenset()
        wanted = sorted(set(fn(current)))
        if wanted:
            rules["hide_ids"] = wanted
        else:
            rules.pop("hide_ids", None)
        if rules:
            raw["rules"] = rules
        else:
            raw.pop("rules", None)
        return raw

    return change


def with_hide_ids(ids: Iterable[str]) -> SettingsChange:
    """``rules.hide_ids`` absolut setzen (für „alles einblenden“)."""
    wanted = frozenset(ids)
    return edit_hide_ids(lambda _cur: wanted)


def add_hide_ids(ids: Iterable[str]) -> SettingsChange:
    """IDs relativ hinzufügen (auf den frisch gelesenen Stand)."""
    add = frozenset(ids)
    return edit_hide_ids(lambda cur: cur | add)


def remove_hide_ids(ids: Iterable[str]) -> SettingsChange:
    """IDs relativ entfernen (auf den frisch gelesenen Stand)."""
    drop = frozenset(ids)
    return edit_hide_ids(lambda cur: cur - drop)
