"""Discover-Prozess: ``stream.rules`` erzeugen, ``discover.conf`` schreiben, eigene User-Unit (ADR-0002, ADR-0005).

Rein (ohne I/O): :func:`candidates_from_report`, :func:`plan_rules`, :func:`render_conf`, :func:`render_unit`,
:func:`match_rules` (Nachbau des Matchers von PipeWire 1.0.5 für Tests und Diagnose).

**Regeln** (ADR-0002 Abschnitt 2, gematcht wird nur auf ``raop.name``/``raop.hostname``/``raop.ip.version``, die
keine Aktion verändert – sonst entstehen Duplikate):

1. je sichtbarem Ziel mit gültiger IPv4: ``raop.name = "<voller Dienstname>"`` → ``raop.ip`` = reparierte
   Adresse, ``raop.ip.version = 4``, ``stream.props`` mit festem ``node.name = airplay.<id>``,
   ``node.description``, eigenem ``media.name`` (``AirPlay: <id>``; damit greifen alte restore-stream-Einträge
   „RAOP to …“ mit 100–195 % nicht), ``airplay.target.id``, ``airplay.managed`` und ``channelmix.max-volume = 1.0``
   (Deckel 100 %).
2. je bekanntem Rechner (neue Dienste/Ports, z. B. neuer Music-Assistant-Player): ``raop.hostname`` (ohne
   Groß/Klein) und ``raop.name !~ X`` → ``raop.ip`` des Rechners.
3. Auffangregel für Unbekannte, nur IPv4: ``raop.ip.version = 4``, Rechner nicht aus 2, ``raop.name !~ X``.

``X`` = alle bekannten Dienstnamen (Regel 1, ausgeblendete, vom alten Modul bediente, ohne gültige Adresse) und die
Ausblende-Muster. ``X`` wird in Stücke ≤ :data:`MAX_VALUE_BYTES` geteilt (PipeWire liest einen Wert in einen Puffer
von 1024 Byte; ein längerer Wert würde still übergangen). Mehrere gleiche Schlüssel in einem Objekt = UND.

**Übergang mit Altlast** (Abweichung von ADR-0002 Abschnitt 1/5 und ADR-0005 Abschnitt 3, Auftrag S2-2): Läuft
raop-discover noch im Haupt-PipeWire, sperrt ``may-start`` den Dienst **nicht** mehr. Stattdessen bekommen die
Ziele, die das alte Modul schon bedient (gleicher Dienstname oder gleicher Rechner + Port), keine Regel; deren
Rechner bekommen keine Regel 2, und die Auffangregel 3 entfällt (das alte Modul fängt selbst alles mit
192.168.x ab). Diese Übergangs-Config liegt in ``$XDG_RUNTIME_DIR`` und wird über ein Laufzeit-Drop-in der eigenen
Unit benutzt; beides verschwindet beim nächsten Rechnerstart (dann ist auch das alte Modul weg), und der Dienst
startet von selbst mit der vollen ``discover.conf``.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Literal

from pwairplay.discovery.identity import fingerprint
from pwairplay.errors import ConfigInvalid
from pwairplay.model import Found, KnownTarget, OutputOwner, RaopService, StatusReport, TargetId
from pwairplay.services.program_state import LegacyServed, ProgramState

#: Eigene Unit (ADR-0002). Steuerung nur hierüber; ``guard_argv`` sperrt alle Audio-Units.
DISCOVER_UNIT = "pipewire-airplay-gui-discover.service"
UNIT_TEMPLATE = "pipewire-airplay-gui-discover.service.in"
DEFAULT_PIPEWIRE_BIN = "/usr/bin/pipewire"
#: Laufzeit-Drop-in für den Übergang (verschwindet beim Rechnerstart mit ``$XDG_RUNTIME_DIR``).
TRANSITION_DROPIN = "50-uebergang.conf"
TRANSITION_CONF = "discover-uebergang.conf"
#: Wo Systempakete die Unit ablegen (R-10). Liegt sie dort, schreibt ``install`` keine eigene nach ~/.config.
PACKAGE_UNIT_DIRS = ("usr/lib/systemd/user", "usr/local/lib/systemd/user", "etc/systemd/user")
#: UnitFileState, die als „eingeschaltet“ gilt: per ``systemctl --user enable`` oder global (Paket,
#: ``systemctl --global enable`` bzw. Preset) – ``systemctl --user show`` meldet beides als ``enabled``.
ENABLED_UNIT_STATES = frozenset(
    {"enabled", "enabled-runtime", "static", "generated", "linked", "linked-runtime"}
)
#: Wert-Puffer im Matcher von PipeWire 1.0.5 (``char val[1024]``), mit Reserve.
MAX_VALUE_BYTES = 900
#: Startlautstärke neuer eigener Ausgänge (0a.8) und Deckel (Abschnitt 0).
START_VOLUME = 0.30
MAX_VOLUME = 1.0
OWN_NODE_PREFIX = "airplay."
HEADER = (
    "# Erzeugt von pipewire-airplay-gui (airplayctl apply). Nicht von Hand ändern, wird überschrieben.\n"
    "# Eigener PipeWire-Client-Prozess: legt AirPlay-Ausgänge im Haupt-Graphen an (ADR-0002, ADR-0005).\n"
)

# ---------------------------------------------------------------- ERE und SPA-JSON

#: Zeichen mit Sonderbedeutung in POSIX-ERE (außerhalb von Klammern); ``]`` und ``}`` sind dort wörtlich.
_ERE_SPECIAL = frozenset("\\.[()*+?{|^$")


def _is_control(ch: str) -> bool:
    return unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Cs")


def ere_escape(text: str, *, icase: bool = False) -> str:
    """Wörtlicher Text als POSIX-ERE (glibc ``regcomp(REG_EXTENDED)``), auch für Python ``re`` gültig.

    Steuer-/Formatzeichen werden zu ``.`` (passt auf genau ein Zeichen; nie ein ``\\uXXXX`` im SPA-JSON).
    ``icase``: Buchstaben als ``[aA]`` (ASCII) bzw. ``(ä|Ä)`` (Mehrbyte, nicht in Klammern), weil der Matcher kein
    REG_ICASE kennt.
    """
    out: list[str] = []
    for ch in text:
        if _is_control(ch):
            out.append(".")
        elif ch in _ERE_SPECIAL:
            out.append("\\" + ch)
        elif icase and ch.lower() != ch.upper() and len(ch.lower()) == 1 and len(ch.upper()) == 1:
            lo, up = ch.lower(), ch.upper()
            out.append(f"[{lo}{up}]" if ch.isascii() else f"({lo}|{up})")
        else:
            out.append(ch)
    return "".join(out)


def glob_to_ere(pattern: str) -> str:
    """Ausblende-Muster (Glob, ohne Groß/Klein) → ERE für den vollen Dienstnamen ``^([^@]*@)?<muster>$``."""
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        elif ch == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            body = pattern[i + 1 : j]
            if j >= n or not body or not body.isascii() or any(_is_control(c) for c in body):
                out.append(ere_escape("[", icase=True))  # kein gültiger Bereich: wörtlich
            else:
                if body[0] == "!":
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = j
        else:
            out.append(ere_escape(ch, icase=True))
        i += 1
    return "^([^@]*@)?" + "".join(out) + "$"


def spa_string(value: str) -> str:
    """Zeichenkette für SPA-JSON: wie JSON in Anführungszeichen (``\\"`` und ``\\\\``), Steuerzeichen ersetzt."""
    clean = "".join("�" if _is_control(ch) else ch for ch in value)
    return json.dumps(clean, ensure_ascii=False)


def exact_value(text: str) -> str:
    """Matcher-Wert für „genau dieser Text“. Beginnt er mit ``!``/``~`` oder enthält Steuerzeichen → ``~^…$``."""
    if text[:1] in ("!", "~") or any(_is_control(ch) for ch in text):
        return "~^" + ere_escape(text) + "$"
    return text


def _utf8_len(s: str) -> int:
    return len(s.encode("utf-8"))


def chunk_alternatives(
    alternatives: Sequence[str], *, limit: int = MAX_VALUE_BYTES, prefix: str = ""
) -> list[str]:
    """Alternativen (fertige ERE-Stücke) zu Werten ``prefix + alt1|alt2|…`` mit höchstens ``limit`` Byte bündeln."""
    out: list[str] = []
    cur: list[str] = []
    for alt in alternatives:
        if _utf8_len(prefix + alt) > limit:
            raise ConfigInvalid(
                f"Muster zu lang für PipeWire ({_utf8_len(alt)} Byte): {alt[:60]}…", pattern=alt
            )
        if cur and _utf8_len(prefix + "|".join([*cur, alt])) > limit:
            out.append(prefix + "|".join(cur))
            cur = []
        cur.append(alt)
    if cur:
        out.append(prefix + "|".join(cur))
    return out


# ---------------------------------------------------------------- Planung (rein)


@dataclass(frozen=True, slots=True)
class Candidate:
    """Ein gefundenes Ziel, wie es die Regel-Erzeugung braucht (aus dem Statusbericht)."""

    id: TargetId
    name: str  # Anzeigename (nach rename)
    service_name: str
    hostname: str
    port: int
    ip: str | None  # gültige IPv4 (repariert/von Hand) oder None
    hidden: bool = False
    legacy: bool = False  # vom alten raop-discover im Haupt-PipeWire bedient


@dataclass(frozen=True, slots=True)
class Match:
    key: str
    value: str  # Matcher-Wert: exakt, ``~ERE``, ``!…``


@dataclass(frozen=True, slots=True)
class Rule:
    kind: Literal["target", "host", "fallback"]
    label: str  # nur ASCII (Ziel-ID/„Rechner N“), für den Kommentar
    matches: tuple[Match, ...]
    create: tuple[tuple[str, str | int], ...] = ()
    stream_props: tuple[tuple[str, str | bool | float], ...] = ()


@dataclass(frozen=True, slots=True)
class RulePlan:
    rules: tuple[Rule, ...]
    transition: bool
    targets: tuple[Candidate, ...]  # mit eigener Regel 1 (eigener Ausgang airplay.<id>)
    skipped: tuple[tuple[Candidate, str], ...]  # (Ziel, Grund: hidden | legacy | no_address)
    hosts: tuple[tuple[str, str], ...]  # Regel 2: (Rechner, IPv4)

    def expected_nodes(self) -> dict[str, Candidate]:
        return {OWN_NODE_PREFIX + c.id: c for c in self.targets}


def _is_ipv4(ip: str | None) -> bool:
    return bool(ip) and re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip or "") is not None


def legacy_served(report: StatusReport, state: ProgramState) -> tuple[LegacyServed, ...]:
    """Vom alten raop-discover im Haupt-PipeWire bediente Ziele: nur die, für die es *jetzt* einen Ausgang
    (Besitzer ``legacy-main``) gibt. Gemerkte Einträge aus ``state.json`` zählen nicht mehr: hat ``uninstall``
    die alten Ausgänge entfernt (Modul-Leiche, Live-Befund 05.12.), fehlten diese Ziele sonst ganz. Legt das
    alte Modul später wieder einen an, entsteht bis zum Rechnerstart höchstens ein Duplikat. Ohne Altlast: leer."""
    del state  # bewusst ungenutzt (siehe oben)
    if not report.discover.legacy_main_discover:
        return ()
    found: dict[tuple[str, str, int], LegacyServed] = {}
    for t in report.targets:
        if t.service_name and t.hostname and any(o.owner == OutputOwner.LEGACY_MAIN for o in t.outputs):
            found[(t.service_name, t.hostname.casefold(), t.port)] = LegacyServed(
                t.service_name, t.hostname, t.port
            )
    return tuple(found[k] for k in sorted(found))


def candidates_from_report(report: StatusReport, legacy: Iterable[LegacyServed] = ()) -> list[Candidate]:
    """Gefundene Ziele (mDNS) des Berichts → Kandidaten; ``legacy`` markiert vom alten Modul bediente
    (gleicher Dienstname oder gleicher Rechner + Port)."""
    leg = list(legacy)
    names = {x.service_name for x in leg}
    host_ports = {(x.hostname.rstrip(".").casefold(), x.port) for x in leg}
    out: list[Candidate] = []
    for t in report.targets:
        if t.found != Found.FOUND or not t.service_name or not t.hostname:
            continue
        ip = t.address.used if _is_ipv4(t.address.used) else None
        is_legacy = t.service_name in names or (t.hostname.rstrip(".").casefold(), t.port) in host_ports
        out.append(Candidate(t.id, t.name, t.service_name, t.hostname, t.port, ip, t.hidden, is_legacy))
    return out


def hidden_offline_patterns(
    hide_ids: Iterable[str], known: Iterable[KnownTarget], present: Iterable[str]
) -> list[str]:
    """ERE-Alternativen für per ID ausgeblendete Ziele, die gerade **nicht** gefunden werden (Standby, offline).

    Ohne sie bekäme ein solches Ziel beim Wiederauftauchen über Regel 2 oder die Auffangregel doch einen Ausgang,
    weil sein Dienstname nicht unter den bekannten ist. Quelle: ``state.json`` (ID → Dienstname). Fehlt der
    Dienstname (ältere state.json), wird er aus dem Fingerabdruck gebaut (Präfix@Anzeigename, ohne
    Groß/Klein-Unterschied)."""
    wanted = set(hide_ids) - {str(i) for i in present}
    out: list[str] = []
    for kt in known:
        if str(kt.id) not in wanted:
            continue
        if kt.service_name:
            out.append("^(" + ere_escape(kt.service_name) + ")$")
        else:
            fp = kt.fingerprint
            name = f"{fp.prefix}@{fp.display_name}" if fp.prefix else fp.display_name
            out.append("^(" + ere_escape(name, icase=True) + ")$")
    return sorted(set(out))


def _target_rule(c: Candidate) -> Rule:
    assert c.ip is not None
    return Rule(
        "target",
        str(c.id),
        (Match("raop.name", exact_value(c.service_name)),),
        create=(("raop.ip", c.ip), ("raop.ip.version", 4)),
        stream_props=(
            ("node.name", OWN_NODE_PREFIX + c.id),
            ("node.description", c.name),
            ("media.name", f"AirPlay: {c.id}"),
            ("airplay.target.id", str(c.id)),
            ("airplay.managed", True),
            ("channelmix.max-volume", MAX_VOLUME),
        ),
    )


def plan_rules(
    candidates: Sequence[Candidate],
    *,
    hide: Sequence[str] = (),
    transition: bool = False,
    exclude_ere: Sequence[str] = (),
) -> RulePlan:
    """Regeln 1–3 nach ADR-0002 (mit Übergang, siehe Moduldoku). Deterministisch: gleiche Eingabe → gleiche Regeln."""
    cands = sorted(candidates, key=lambda c: (str(c.id), c.service_name))
    targets: list[Candidate] = []
    skipped: list[tuple[Candidate, str]] = []
    for c in cands:
        if c.hidden:
            skipped.append((c, "hidden"))
        elif transition and c.legacy:
            skipped.append((c, "legacy"))
        elif c.ip is None:
            skipped.append((c, "no_address"))
        else:
            targets.append(c)

    # X: alle bekannten Dienstnamen (exakt) und die Ausblende-Muster.
    known_names = sorted({c.service_name for c in cands})
    alternatives = ["^(" + ere_escape(n) + ")$" for n in known_names]
    alternatives += [glob_to_ere(p) for p in hide]
    alternatives += sorted(set(exclude_ere))  # ausgeblendete, gerade nicht gefundene Ziele (S2-9)
    not_x = [Match("raop.name", v) for v in chunk_alternatives(alternatives, prefix="!~")]

    # Regel 2: je Rechner mit gültiger Adresse; im Übergang nicht für Rechner, die das alte Modul bedient.
    by_host: dict[str, list[Candidate]] = {}
    for c in cands:
        by_host.setdefault(c.hostname.rstrip(".").casefold(), []).append(c)
    hosts: list[tuple[str, str]] = []
    rule2: list[Rule] = []
    all_hosts = sorted(by_host)
    for i, key in enumerate(all_hosts, start=1):
        group = by_host[key]
        if transition and any(c.legacy for c in group):
            continue
        ips = Counter(c.ip for c in group if c.ip is not None)
        if not ips:
            continue
        ip = sorted(ips.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        hostname = sorted(c.hostname.rstrip(".") for c in group)[0]
        hosts.append((hostname, ip))
        rule2.append(
            Rule(
                "host",
                f"Rechner {i}",
                (Match("raop.hostname", "~^" + ere_escape(hostname, icase=True) + "[.]?$"), *not_x),
                create=(("raop.ip", ip), ("raop.ip.version", 4)),
                stream_props=(("airplay.managed", True), ("channelmix.max-volume", MAX_VOLUME)),
            )
        )

    rules: list[Rule] = [_target_rule(c) for c in targets]
    rules += rule2
    if not transition:
        host_alts = ["^(" + ere_escape(h.rstrip("."), icase=True) + ")[.]?$" for h in all_hosts]
        not_hosts = [Match("raop.hostname", v) for v in chunk_alternatives(host_alts, prefix="!~")]
        rules.append(
            Rule(
                "fallback",
                "Auffangregel",
                (Match("raop.ip.version", "4"), *not_hosts, *not_x),
                stream_props=(("airplay.managed", True), ("channelmix.max-volume", MAX_VOLUME)),
            )
        )
    return RulePlan(tuple(rules), transition, tuple(targets), tuple(skipped), tuple(hosts))


# ---------------------------------------------------------------- Matcher-Nachbau (PipeWire 1.0.5, conf.c)


def value_matches(value: str, actual: str | None) -> bool:
    """Ein Matcher-Wert gegen eine Property: exakt; ``~`` = ERE (nicht verankert); ``!`` verneint, und ein
    verneinter Wert trifft auch, wenn die Property fehlt."""
    negate = value.startswith("!")
    if negate:
        value = value[1:]
    if actual is None:
        hit = False
    elif value.startswith("~"):
        hit = re.search(value[1:], actual, re.DOTALL) is not None  # glibc: "." trifft auch \n
    else:
        hit = value == actual
    return not hit if negate else hit


def match_rules(plan: RulePlan, props: Mapping[str, str]) -> list[int]:
    """Indizes der Regeln, die auf eine Meldung (Props von raop-discover) passen. Objekt = UND."""
    return [
        i
        for i, r in enumerate(plan.rules)
        if all(value_matches(m.value, props.get(m.key)) for m in r.matches)
    ]


# ---------------------------------------------------------------- Ausgabe


def _scalar(v: str | int | bool | float) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    return spa_string(v)


def render_rules(plan: RulePlan) -> str:
    lines = ["stream.rules = ["]
    for r in plan.rules:
        lines.append(f"    # {r.kind}: {r.label}")
        lines.append("    {")
        lines.append(
            "        matches = [ { "
            + " ".join(f"{m.key} = {spa_string(m.value)}" for m in r.matches)
            + " } ]"
        )
        create = [f"{k} = {_scalar(v)}" for k, v in r.create]
        if r.stream_props:
            sp = " ".join(f"{k} = {_scalar(v)}" for k, v in r.stream_props)
            create.append("stream.props = { " + sp + " }")
        lines.append("        actions = { create-stream = { " + " ".join(create) + " } }")
        lines.append("    }")
    lines.append("]")
    return "\n".join(lines)


def render_conf(plan: RulePlan, *, mode: str | None = None) -> str:
    """Vollständige Config für ``pipewire -c`` (wie raop-music-assistant.conf + raop-discover mit Regeln).
    Deterministisch; ``airplay.config.hash`` = sha256 der Regeln. ``mode`` überschreibt ``airplay.config.mode``
    (``start`` = Erst-Config von ``airplayctl ensure`` ohne Gerätesuche)."""
    rules = render_rules(plan)
    digest = hashlib.sha256(rules.encode("utf-8")).hexdigest()
    mode = mode or ("uebergang" if plan.transition else "voll")
    body = "\n".join("            " + line for line in rules.splitlines())
    return (
        HEADER
        + "context.properties = {\n"
        + f'    airplay.config.hash = "{digest}"\n'
        + f'    airplay.config.mode = "{mode}"\n'
        + "}\n"
        + "context.spa-libs = {\n"
        + "    audio.convert.* = audioconvert/libspa-audioconvert\n"
        + "    support.*       = support/libspa-support\n"
        + "}\n"
        + "context.modules = [\n"
        + "    { name = libpipewire-module-rt args = { } flags = [ ifexists nofail ] }\n"
        + "    { name = libpipewire-module-protocol-native }\n"
        + "    { name = libpipewire-module-client-node }\n"
        + "    { name = libpipewire-module-adapter }\n"
        + "    { name = libpipewire-module-raop-discover\n"
        + "        args = {\n"
        + body
        + "\n        }\n"
        + "    }\n"
        + "]\n"
    )


def config_hash(conf_text: str) -> str | None:
    m = re.search(r'airplay\.config\.hash = "([0-9a-f]{64})"', conf_text)
    return m.group(1) if m else None


# ---------------------------------------------------------------- Unit

_UNSAFE_UNIT_PATH = re.compile(r"[\s%$\"'\\;`]")


def render_unit(*, pipewire_bin: str, discover_conf: Path) -> str:
    """Unit-Datei aus der Vorlage im Paket. Pfade absolut und ohne Zeichen, die systemd umdeutet."""
    conf = str(discover_conf)
    for label, value in (("pipewire", pipewire_bin), ("discover.conf", conf)):
        if not value.startswith("/") or _UNSAFE_UNIT_PATH.search(value):
            raise ConfigInvalid(
                f"Pfad für {label} ist für eine systemd-Unit ungeeignet (absolut, ohne Leer-/Sonderzeichen): {value}",
                path=value,
            )
    template = (resources.files("pwairplay") / "data" / UNIT_TEMPLATE).read_text(encoding="utf-8")
    return template.replace("@PIPEWIRE@", pipewire_bin).replace("@DISCOVER_CONF@", conf)


def render_dropin(*, pipewire_bin: str, transition_conf: Path) -> str:
    """Laufzeit-Drop-in für den Übergang: ExecStart zeigt auf die Übergangs-Config in ``$XDG_RUNTIME_DIR``."""
    render_unit(pipewire_bin=pipewire_bin, discover_conf=transition_conf)  # prüft die Pfade
    return (
        "# Erzeugt von pipewire-airplay-gui (airplayctl apply): Übergang, solange raop-discover noch im\n"
        "# Haupt-PipeWire läuft. Liegt in $XDG_RUNTIME_DIR und verschwindet beim nächsten Rechnerstart.\n"
        "[Unit]\n"
        f"ConditionPathExists={transition_conf}\n"
        "[Service]\n"
        "ExecStart=\n"
        f"ExecStart={pipewire_bin} -c {transition_conf}\n"
    )


# ---------------------------------------------------------------- systemctl show


@dataclass(frozen=True, slots=True)
class UnitInfo:
    load_state: str = "unknown"
    active_state: str = "unknown"
    sub_state: str = ""
    unit_file_state: str = ""
    main_pid: int | None = None
    n_restarts: int | None = None
    fragment_path: str = ""
    dropin_paths: tuple[str, ...] = ()
    error: str | None = None

    @property
    def loaded(self) -> bool:
        return self.load_state == "loaded"

    @property
    def active(self) -> bool:
        return self.active_state == "active"

    @property
    def masked(self) -> bool:
        return self.load_state == "masked" or self.unit_file_state in ("masked", "masked-runtime")

    @property
    def enabled(self) -> bool:
        """Eingeschaltet – für diesen Benutzer oder global (Paket). Nicht an LoadState festmachen (R-10)."""
        return self.unit_file_state in ENABLED_UNIT_STATES

    @property
    def usable(self) -> bool:
        """Darf ``apply`` den Dienst (an)starten? Geladen, nicht maskiert und eingeschaltet bzw. schon aktiv."""
        return self.loaded and not self.masked and (self.enabled or self.active)


SHOW_PROPS = "LoadState,ActiveState,SubState,UnitFileState,MainPID,NRestarts,FragmentPath,DropInPaths"


def parse_show(text: str) -> UnitInfo:
    vals: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep:
            vals[k.strip()] = v.strip()

    def num(key: str) -> int | None:
        try:
            return int(vals[key])
        except (KeyError, ValueError):
            return None

    pid = num("MainPID")
    return UnitInfo(
        load_state=vals.get("LoadState", "unknown"),
        active_state=vals.get("ActiveState", "unknown"),
        sub_state=vals.get("SubState", ""),
        unit_file_state=vals.get("UnitFileState", ""),
        main_pid=pid if pid else None,
        n_restarts=num("NRestarts"),
        fragment_path=vals.get("FragmentPath", ""),
        dropin_paths=tuple(vals.get("DropInPaths", "").split()),
    )


def package_unit(fs_root: Path = Path("/")) -> Path | None:
    """Unit aus einem Systempaket (``/usr/lib/systemd/user/…`` usw.) oder None."""
    for d in PACKAGE_UNIT_DIRS:
        p = fs_root / d / DISCOVER_UNIT
        if p.is_file():
            return p
    return None


def package_autostart(fs_root: Path = Path("/")) -> Path | None:
    """Tray-Autostart aus einem Systempaket (``/etc/xdg/autostart/<App-ID>.desktop``) oder None."""
    p = fs_root / "etc" / "xdg" / "autostart" / "io.github.dajuly20.PipewireAirplayGui.desktop"
    return p if p.is_file() else None


def show_argv() -> list[str]:
    return ["systemctl", "--user", "show", "-p", SHOW_PROPS, DISCOVER_UNIT]


# ---------------------------------------------------------------- Programmzustand


def update_known(
    state: ProgramState,
    services: Sequence[RaopService],
    ids: Mapping[str, TargetId],
    legacy: Sequence[LegacyServed],
    now: datetime,
) -> ProgramState:
    """Gesehene Ziele in ``state.json`` übernehmen (Fingerabdruck, ``last_seen``), ``volume_initialized`` und
    ``first_seen`` bleiben; ``legacy_served`` ersetzen."""
    by_id: dict[str, KnownTarget] = {t.id: t for t in state.targets}
    for svc in services:
        tid = ids.get(svc.service_name)
        if tid is None:
            continue
        old = by_id.get(tid)
        by_id[tid] = KnownTarget(
            id=tid,
            fingerprint=fingerprint(svc),
            first_seen=old.first_seen if old else now,
            last_seen=now,
            volume_initialized=old.volume_initialized if old else False,
            service_name=svc.service_name,
        )
    return ProgramState(targets=tuple(by_id[k] for k in sorted(by_id)), legacy_served=tuple(legacy))


@dataclass(frozen=True, slots=True)
class DiscoverFiles:
    """Dateien des Discover-Prozesses (persistent und Übergang)."""

    discover_conf: Path
    discover_prev: Path
    transition_conf: Path | None
    dropin_dir: Path | None
    unit_file: Path

    @property
    def dropin(self) -> Path | None:
        return self.dropin_dir / TRANSITION_DROPIN if self.dropin_dir else None


def discover_paths(state_dir: Path, config_dir: Path, runtime_app_dir: Path | None) -> DiscoverFiles:
    """``state_dir``/``config_dir``: Ordner der App (``~/.local/state/pipewire-airplay-gui``, ``~/.config/…``);
    ``runtime_app_dir``: ``$XDG_RUNTIME_DIR/pipewire-airplay-gui`` oder None."""
    runtime = runtime_app_dir.parent if runtime_app_dir else None
    return DiscoverFiles(
        discover_conf=state_dir / "discover.conf",
        discover_prev=state_dir / "discover.conf.prev",
        transition_conf=runtime_app_dir / TRANSITION_CONF if runtime_app_dir else None,
        dropin_dir=runtime / "systemd" / "user" / f"{DISCOVER_UNIT}.d" if runtime else None,
        unit_file=config_dir.parent / "systemd" / "user" / DISCOVER_UNIT,
    )
