"""Verbindungszustand der eigenen AirPlay-Ausgänge und „Neu verbinden“ (S3-2, S3-6, S3-11; ADR-0005 Nachtrag S3-6).

Live-Befund 13.12.: raop-sink (PipeWire 1.0.5) merkt nicht, wenn das Gerät die RTSP-Verbindung verliert (ohne
Strom, Standby, TCP-RST vom Gerät). Der Ausgang bleibt RUNNING/IDLE, Streams laufen hinein, es gibt aber keine
TCP-Verbindung mehr zu Ziel-IP:Port und keinen neuen Versuch („Zombie“). ``pactl suspend-sink <name> 1`` behebt es
(TEARDOWN, beim nächsten Abspielen ANNOUNCE/SETUP/RECORD neu) – dafür gibt es ``routing.reconnect_output``.

**Erkennung, nur lesend, ohne externe Befehle:**

- Verbindungen: ``/proc/<MainPID>/net/tcp`` und ``tcp6`` (Zustand ``01`` = ESTABLISHED), gefiltert auf die
  Sockets, die der Suchdienst-Prozess selbst offen hat (Inodes aus ``/proc/<MainPID>/fd``). ``net/tcp`` allein
  zeigt alle Sockets des Netz-Namensraums, also auch die des Haupt-PipeWire oder eines alten Zusatzdienstes.
- Ziel je Ausgang: Port + IP. ``airplay.<id>``: IP aus der Regel der Config, mit der der Suchdienst **läuft**
  (Pfad aus ``/proc/<MainPID>/cmdline``, ``pipewire -c <pfad>``; Regel mit ``node.name = "airplay.<id>"`` →
  ``raop.ip``), dazu (nur bei ``status``) die Adressen des Ziels aus dem Statusbericht. Port aus dem
  Statusbericht (mDNS, live) bzw. ``state.json`` (Fingerabdruck, bei ``reconnect``). Ausgänge der Auffang-/
  Rechner-Regel (``raop_sink.<rechner>.<ip>.<port>``) tragen IP und Port im Namen.
- Regel (Review S3-11 B1, lieber kein Fehlalarm): ``connected``, wenn eine Verbindung genau zu IP:Port besteht
  oder zur Ziel-IP auf irgendeinem Port eine, die keinem anderen eigenen Ausgang gehört. Der Port trennt nur
  Ausgänge mit derselben IP (Direkt- und Music-Assistant-Ziel desselben Geräts); ein veralteter Port macht keinen
  funktionierenden Ausgang zum Zombie.
- Steht ein Neustart des Suchdienstes an (``hide_now.apply_pending``), ist die Config auf der Platte nicht die
  laufende: dann ``unknown``.
- /proc-Lesen ist gegen PID-Wiederverwendung abgesichert (Startzeit aus ``/proc/<pid>/stat`` vorher = nachher).

Ergebnis je Ausgang: ``connected`` | ``not_connected`` | ``unknown`` (/proc nicht lesbar, Suchdienst läuft nicht,
IP oder Port unbekannt, fremder Ausgang). **Zombie** = Sink ``running`` und ``not_connected``; die Gnadenfrist
(Neuaufbau beim Onkyo bis 9 s bis RECORD) entscheidet der Aufrufer (Tray).

Der Journal-Hinweis „error sending control packet: -9“ wird bewusst nicht benutzt: er nennt den Ausgang nicht.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from pwairplay.i18n import _
from pwairplay.model import KnownTarget, Output, StatusReport
from pwairplay.services import routing
from pwairplay.services.discover import OWN_NODE_PREFIX
from pwairplay.state.graph import PwGraph, PwNode
from pwairplay.system.signals import parse_stat_starttime

if TYPE_CHECKING:
    from pwairplay.config import Config
    from pwairplay.system.context import SystemContext

PROC = Path("/proc")

CONNECTED = "connected"
NOT_CONNECTED = "not_connected"
UNKNOWN = "unknown"

#: ``st`` in /proc/net/tcp: 01 = TCP_ESTABLISHED (include/net/tcp_states.h)
TCP_ESTABLISHED = 0x01

#: Höchstens so lange wartet ``reconnect`` auf die neue Verbindung (Onkyo: bis 9 s bis RECORD).
RECONNECT_WAIT_S = 12.0
POLL_S = 0.5

#: raop_sink.<rechner>.<ip>.<port> (Auffang-/Rechner-Regel, wie in ``pwairplay.state``)
_RAOP_SINK_RE = re.compile(
    r"^raop_sink\.(?P<host>.+)\.(?P<ip>\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]*:[0-9a-fA-F:]*)\.(?P<port>\d+)$"
)
_RULE_IP_RE = re.compile(r'\braop\.ip = "([^"\\]*)"')
_RULE_NODE_RE = re.compile(r'\bnode\.name = "(' + re.escape(OWN_NODE_PREFIX) + r'[^"\\]+)"')

#: Muster des Suspend-Grants (``system.command``): nur solche Namen dürfen suspendiert werden.
_OWN_SINK_RE = re.compile(r"airplay\.[a-z0-9][a-z0-9-]{0,47}")

Endpoint = tuple[str, int]
T = TypeVar("T")


# ---------------------------------------------------------------- /proc lesen (rein bzw. mit Fake-/proc)


@dataclass(frozen=True, slots=True)
class TcpConn:
    """Eine Zeile aus /proc/net/tcp(6)."""

    local: Endpoint
    remote: Endpoint
    state: int
    inode: int

    @property
    def established(self) -> bool:
        return self.state == TCP_ESTABLISHED


def norm_ip(text: str) -> str | None:
    """Adresse vereinheitlichen (IPv4-gemappte IPv6 → IPv4, Zone weg); None, wenn keine Adresse."""
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0].strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def _hex_ip(text: str, byteorder: str) -> str | None:
    """Hex-Adresse aus /proc/net/tcp(6): je 32-Bit-Wort in Host-Byte-Reihenfolge (x86: little-endian)."""
    if len(text) not in (8, 32):
        return None
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        return None
    if byteorder == "little":
        raw = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    try:
        return norm_ip(str(ipaddress.ip_address(raw)))
    except ValueError:
        return None


def _endpoint(text: str, byteorder: str) -> Endpoint | None:
    addr, sep, port = text.partition(":")
    ip = _hex_ip(addr, byteorder)
    if not sep or ip is None:
        return None
    try:
        return ip, int(port, 16)
    except ValueError:
        return None


def parse_proc_net_tcp(text: str, *, byteorder: str = sys.byteorder) -> list[TcpConn]:
    """``/proc/<pid>/net/tcp`` bzw. ``tcp6`` → Verbindungen. Kopfzeile und kaputte Zeilen werden übersprungen."""
    out: list[TcpConn] = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 10 or not f[0].endswith(":") or not f[0][:-1].isdigit():
            continue
        local, remote = _endpoint(f[1], byteorder), _endpoint(f[2], byteorder)
        try:
            state, inode = int(f[3], 16), int(f[9])
        except ValueError:
            continue
        if local is None or remote is None:
            continue
        out.append(TcpConn(local, remote, state, inode))
    return out


def socket_inodes(pid: int, root: Path = PROC) -> set[int] | None:
    """Inodes aller Sockets, die ``pid`` offen hat (``/proc/<pid>/fd/* -> socket:[N]``); None, wenn nicht lesbar."""
    base = root / str(int(pid)) / "fd"
    try:
        names = os.listdir(base)
    except OSError:
        return None
    out: set[int] = set()
    for name in names:
        try:
            target = os.readlink(base / name)
        except OSError:
            continue  # gerade geschlossen
        if target.startswith("socket:[") and target.endswith("]"):
            with contextlib.suppress(ValueError):
                out.add(int(target[8:-1]))
    return out


def _starttime(pid: int, root: Path) -> int | None:
    try:
        text = (root / str(int(pid)) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return parse_stat_starttime(text)


def _same_process(pid: int, root: Path, read: Callable[[], T | None]) -> T | None:
    """``read`` nur gelten lassen, wenn ``pid`` vorher und nachher derselbe Prozess ist (Startzeit aus
    ``/proc/<pid>/stat`` gleich). Schutz gegen PID-Wiederverwendung während des Lesens; sonst None."""
    before = _starttime(pid, root)
    if before is None:
        return None
    value = read()
    return value if _starttime(pid, root) == before else None


def established_remotes(pid: int | None, root: Path = PROC) -> frozenset[Endpoint] | None:
    """Gegenstellen (IP, Port) aller ESTABLISHED-TCP-Verbindungen des Prozesses ``pid`` selbst.

    None = nicht bestimmbar (keine PID, /proc nicht lesbar, PID während des Lesens gewechselt). Fehlt nur ``tcp6``
    (IPv6 aus), reicht ``tcp``."""
    if not pid or pid <= 0:
        return None

    def read() -> frozenset[Endpoint] | None:
        assert pid is not None
        inodes = socket_inodes(pid, root)
        if inodes is None:
            return None
        texts: list[str] = []
        for name in ("tcp", "tcp6"):
            with contextlib.suppress(OSError):
                texts.append(
                    (root / str(int(pid)) / "net" / name).read_text(encoding="ascii", errors="replace")
                )
        if not texts:
            return None
        return frozenset(
            c.remote for t in texts for c in parse_proc_net_tcp(t) if c.established and c.inode in inodes
        )

    return _same_process(pid, root, read)


def config_path_of(pid: int | None, root: Path = PROC) -> Path | None:
    """Config, mit der der Suchdienst läuft: ``-c <pfad>`` (bzw. ``--config``) aus ``/proc/<pid>/cmdline``."""
    if not pid or pid <= 0:
        return None

    def read() -> Path | None:
        try:
            raw = (root / str(int(pid)) / "cmdline").read_bytes()
        except OSError:
            return None
        argv = [a.decode("utf-8", "surrogateescape") for a in raw.split(b"\0") if a]
        for i, a in enumerate(argv[:-1]):
            if a in ("-c", "--config"):
                return Path(argv[i + 1])
        for a in argv:
            if a.startswith("--config="):
                return Path(a.split("=", 1)[1])
        return None

    return _same_process(pid, root, read)


def parse_rule_ips(conf_text: str) -> dict[str, str]:
    """Discover-Config → ``{node.name: raop.ip}`` für die Ziel-Regeln (``airplay.<id>``). Jede Regel steht in
    ``render_rules`` in einer Zeile ``actions = { create-stream = { raop.ip = … stream.props = { node.name = … } } }``.
    """
    out: dict[str, str] = {}
    for line in conf_text.splitlines():
        m_node, m_ip = _RULE_NODE_RE.search(line), _RULE_IP_RE.search(line)
        if m_node is None or m_ip is None:
            continue
        ip = norm_ip(m_ip.group(1))
        if ip is not None:
            out.setdefault(m_node.group(1), ip)
    return out


def rule_ips_of(pid: int | None, root: Path = PROC) -> dict[str, str]:
    """Regel-IPs der Config, mit der ``pid`` gestartet wurde; leer, wenn nicht lesbar."""
    path = config_path_of(pid, root)
    if path is None:
        return {}
    try:
        return parse_rule_ips(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


# ---------------------------------------------------------------- Abgleich (rein)


def endpoints_for(
    node_name: str,
    *,
    rule_ips: Mapping[str, str],
    ports: Mapping[str, int],
    extra_ips: Mapping[str, Iterable[str]] | None = None,
) -> frozenset[Endpoint]:
    """Mögliche Ziele (IP, Port) der RTSP-Verbindung eines Ausgangs; leer = unbekannt.

    ``airplay.<id>``: Port aus ``ports[id]``, IPs = Regel-IP (``rule_ips[node_name]``) plus ``extra_ips[id]``
    (Adressen aus dem Statusbericht; es wird ohnehin nur eine davon benutzt). ``raop_sink.<rechner>.<ip>.<port>``:
    aus dem Namen."""
    m = _RAOP_SINK_RE.match(node_name)
    if m is not None:
        ip = norm_ip(m.group("ip"))
        return frozenset({(ip, int(m.group("port")))}) if ip else frozenset()
    if not node_name.startswith(OWN_NODE_PREFIX):
        return frozenset()
    tid = node_name[len(OWN_NODE_PREFIX) :]
    port = ports.get(tid)
    if not port or port <= 0:
        return frozenset()
    ips: set[str] = set()
    if node_name in rule_ips:
        ips.add(rule_ips[node_name])
    for raw in (extra_ips or {}).get(tid, ()):
        ip = norm_ip(raw)
        if ip:
            ips.add(ip)
    return frozenset((ip, port) for ip in ips)


def link_state(
    endpoints: Iterable[Endpoint],
    remotes: frozenset[Endpoint] | None,
    others: Iterable[Endpoint] = (),
) -> str:
    """Verbindungszustand eines Ausgangs (Review S3-11 B1: lieber „verbunden“ als ein falscher Zombie).

    - ``unknown`` ohne Ziele oder ohne /proc.
    - ``connected``, wenn eine Verbindung genau zu einem Ziel (IP **und** Port) besteht, **oder** wenn zu einer
      Ziel-IP auf irgendeinem Port eine Verbindung besteht, die keinem anderen eigenen Ausgang gehört
      (``others`` = Ziele der übrigen eigenen Ausgänge). So macht ein veralteter Port (state.json, mDNS) keinen
      funktionierenden Ausgang zum Zombie; der Port trennt nur Ausgänge mit derselben IP.
    - sonst ``not_connected``."""
    eps = frozenset(endpoints)
    if remotes is None or not eps:
        return UNKNOWN
    if eps & remotes:
        return CONNECTED
    ips = {ip for ip, _port in eps}
    claimed = frozenset(others) - eps
    if any(r[0] in ips and r not in claimed for r in remotes):
        return CONNECTED
    return NOT_CONNECTED


def is_zombie(pw_state: str | None, link: str) -> bool:
    """Zombie-Ausgang (S3-11): Sink läuft und hat keine RTSP-Verbindung. Gnadenfrist entscheidet der Aufrufer."""
    return pw_state == "running" and link == NOT_CONNECTED


@dataclass(frozen=True, slots=True)
class LinkContext:
    """Was der Abgleich braucht: MainPID, Gegenstellen des Prozesses (None = nicht lesbar), Regel-IPs.

    ``pending``: ein Neustart des Suchdienstes steht an (``hide_now.apply_pending``) – die Config auf der Platte
    ist dann nicht die laufende, alle Ausgänge bekommen ``unknown``."""

    main_pid: int | None
    remotes: frozenset[Endpoint] | None
    rule_ips: Mapping[str, str]
    pending: bool = False


def read_context(main_pid: int | None, root: Path = PROC, *, pending: bool = False) -> LinkContext:
    """Nur lesend aus /proc; ohne laufenden Suchdienst alles unbekannt."""
    if pending:
        return LinkContext(main_pid, None, {}, pending=True)
    return LinkContext(main_pid, established_remotes(main_pid, root), rule_ips_of(main_pid, root))


def _report_addresses(report: StatusReport) -> tuple[dict[str, int], dict[str, list[str]]]:
    ports: dict[str, int] = {}
    ips: dict[str, list[str]] = {}
    for t in report.targets:
        if t.port:
            ports[str(t.id)] = t.port
        lst = [a for a in (t.address.used, *t.address.reported) if a]
        ips[str(t.id)] = lst
    return ports, ips


def annotate(report: StatusReport, lctx: LinkContext) -> StatusReport:
    """``Output.link`` für alle Ausgänge setzen (rein). Nur Ausgänge des Suchdienst-Prozesses (Client-PID ==
    MainPID) werden bewertet, alle anderen bleiben ``unknown``; bei ``lctx.pending`` alle ``unknown``."""
    ports, ips = _report_addresses(report)
    own: dict[str, frozenset[Endpoint]] = {}
    if lctx.main_pid and not lctx.pending:
        for t in report.targets:
            for o in t.outputs:
                if o.client_pid == lctx.main_pid:
                    own[o.node_name] = endpoints_for(
                        o.node_name, rule_ips=lctx.rule_ips, ports=ports, extra_ips=ips
                    )

    def one(o: Output) -> Output:
        if o.node_name not in own or o.client_pid != lctx.main_pid:
            return replace(o, link=UNKNOWN)
        others = [ep for name, eps in own.items() if name != o.node_name for ep in eps]
        return replace(o, link=link_state(own[o.node_name], lctx.remotes, others))

    targets = tuple(replace(t, outputs=tuple(one(o) for o in t.outputs)) for t in report.targets)
    return replace(report, targets=targets)


# ---------------------------------------------------------------- Neu verbinden


@dataclass(frozen=True, slots=True)
class LinkSnapshot:
    state: str | None  # pw-Zustand des Sinks (running/idle/suspended) oder None = fehlt
    link: str

    def to_json(self) -> dict[str, object]:
        return {"state": self.state, "link": self.link}


@dataclass(frozen=True, slots=True)
class ReconnectResult:
    """Ergebnis von ``airplayctl reconnect``.

    ``code``: bei Fehler ``invalid`` | ``not_supported_fallback`` | ``discover_not_running`` | ``unreadable`` |
    ``unknown_output`` | ``not_own`` | ``command_failed`` | ``not_connected``; bei Erfolg ohne Eingriff
    ``not_zombie`` (``--if-zombie``, Ausgang ist kein Zombie, nichts suspendiert). ``note``: Hinweis auch bei Erfolg
    (z. B. „verbindet beim nächsten Abspielen“)."""

    ok: bool
    target: str | None
    sink: str
    before: LinkSnapshot | None = None
    after: LinkSnapshot | None = None
    waited_s: float = 0.0
    error: str | None = None
    code: str | None = None
    note: str | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "target": self.target,
            "sink": self.sink,
            "before": self.before.to_json() if self.before else None,
            "after": self.after.to_json() if self.after else None,
            "waited_s": round(self.waited_s, 1),
            "error": self.error,
            "code": self.code,
            "note": self.note,
        }


def classify_ref(ref: str) -> tuple[str | None, str | None]:
    """Ziel-ID, ``airplay.<id>`` (node.name) oder ``raop_sink.…`` → (Ausgangsname, Fehlercode).

    ``airplay.<id>`` muss dem Muster des Suspend-Grants entsprechen (``airplay.[a-z0-9][a-z0-9-]{0,47}``,
    fullmatch), sonst ``invalid``. ``raop_sink.…`` (Auffangregel) → ``not_supported_fallback``: der Grant erlaubt
    nur ``airplay.*``."""
    ref = ref.strip()
    if ref.startswith("raop_sink.") and not any(c.isspace() or ord(c) < 32 for c in ref):
        return ref, "not_supported_fallback"
    name = ref if ref.startswith(OWN_NODE_PREFIX) else OWN_NODE_PREFIX + ref
    if _OWN_SINK_RE.fullmatch(name) is None:
        return None, "invalid"
    return name, None


def sink_name_for(ref: str) -> str | None:
    """Ziel-ID oder ``airplay.<id>`` → Ausgangsname eines eigenen Ausgangs; None, wenn ungültig."""
    name, code = classify_ref(ref)
    return name if code is None else None


def known_ports(known: Sequence[KnownTarget], cfg: Config | None = None) -> dict[str, int]:
    """Ports je Ziel-ID aus ``state.json`` (Fingerabdruck), ergänzt um eigene Ziele aus config.yaml."""
    out = {str(k.id): k.fingerprint.port for k in known if k.fingerprint.port}
    if cfg is not None:
        for t in cfg.targets:
            if t.port:
                out.setdefault(t.id, t.port)
    return out


def _sink_node(graph: PwGraph, name: str) -> PwNode | None:
    return next((n for n in graph.nodes.values() if n.name == name and n.media_class == "Audio/Sink"), None)


def reconnect(
    ctx: SystemContext,
    ref: str,
    *,
    ports: Mapping[str, int],
    main_pid: int | None,
    if_zombie: bool = False,
    pending: bool | None = None,
    proc_root: Path = PROC,
    wait_s: float = RECONNECT_WAIT_S,
    graph_reader: Callable[[SystemContext], PwGraph | None] = routing.read_graph,
    remotes_reader: Callable[[int | None], frozenset[Endpoint] | None] | None = None,
) -> ReconnectResult:
    """Eigenen Ausgang neu verbinden: prüfen (eigener ``airplay.*``-Ausgang des laufenden Suchdienstes), dann
    ``routing.reconnect_output`` (suspend → TEARDOWN). Lief der Sink vorher, bis ``wait_s`` (``ctx.loop``) auf
    ``connected`` warten; sonst gilt „verbindet beim nächsten Abspielen“. Keine Rückfrage: das unterbricht nur
    diesen einen Ausgang kurz.

    ``if_zombie`` (Automatik im Tray): nur suspendieren, wenn die frische Prüfung ``running`` + ``not_connected``
    ergibt; sonst ``ok`` mit ``code = "not_zombie"`` und ohne Eingriff. ``pending`` (Neustart steht an, None =
    selbst über ``hide_now.apply_pending`` prüfen): Verbindung ``unknown``."""
    from pwairplay.services.apply import sleep
    from pwairplay.services.hide_now import apply_pending

    sink_name, bad = classify_ref(ref)
    if sink_name is None:
        return ReconnectResult(
            False, None, ref, error=_("ungültiges Ziel {ref!r}").format(ref=ref), code="invalid"
        )
    if bad == "not_supported_fallback":
        return ReconnectResult(
            False,
            None,
            sink_name,
            error=_(
                "{node}: Ausgang der Auffangregel, Neu verbinden nur für eigene airplay.*-Ausgänge (airplayctl apply)"
            ).format(node=sink_name),
            code="not_supported_fallback",
        )
    tid = sink_name[len(OWN_NODE_PREFIX) :]
    if not main_pid:
        return ReconnectResult(
            False,
            tid,
            sink_name,
            error=_("Suchdienst läuft nicht (airplayctl ensure)"),
            code="discover_not_running",
        )
    if pending is None:
        pending = apply_pending(ctx, main_pid)
    rule_ips = {} if pending else rule_ips_of(main_pid, proc_root)
    eps = frozenset() if pending else endpoints_for(sink_name, rule_ips=rule_ips, ports=ports)

    def remotes() -> frozenset[Endpoint] | None:
        if pending:
            return None
        if remotes_reader is not None:
            return remotes_reader(main_pid)
        return established_remotes(main_pid, proc_root)

    def others(g: PwGraph) -> list[Endpoint]:
        return [
            ep
            for n in routing.own_sink_nodes(g, main_pid)
            if n.name != sink_name
            for ep in endpoints_for(n.name, rule_ips=rule_ips, ports=ports)
        ]

    def look() -> tuple[PwGraph | None, LinkSnapshot | None]:
        g = graph_reader(ctx)
        if g is None:
            return None, None
        node = _sink_node(g, sink_name)
        return g, LinkSnapshot(node.state if node else None, link_state(eps, remotes(), others(g)))

    graph, before = look()
    if graph is None:
        return ReconnectResult(
            False, tid, sink_name, error=_("PipeWire-Graph nicht lesbar"), code="unreadable"
        )
    node = _sink_node(graph, sink_name)
    if node is None:
        return ReconnectResult(
            False,
            tid,
            sink_name,
            error=_("{node}: Ausgang unbekannt (airplayctl status zeigt die Ziel-IDs)").format(
                node=sink_name
            ),
            code="unknown_output",
        )
    if graph.client_pid(node.client_id) != main_pid:
        return ReconnectResult(
            False,
            tid,
            sink_name,
            before,
            error=_("{node} ist kein eigener AirPlay-Ausgang des Suchdienstes").format(node=sink_name),
            code="not_own",
        )
    if if_zombie and (before is None or not is_zombie(before.state, before.link)):
        return ReconnectResult(
            True,
            tid,
            sink_name,
            before,
            before,
            code="not_zombie",
            note=_(
                "kein Zombie (Sink läuft nicht oder Verbindung besteht bzw. ist nicht prüfbar), nichts getan"
            ),
        )

    err = routing.reconnect_output(ctx, sink_name, main_pid)
    if err is not None:
        _g, after = look()
        return ReconnectResult(False, tid, sink_name, before, after, error=err, code="command_failed")

    start = ctx.loop.now()
    was_running = before is not None and before.state == "running"
    if not was_running:
        _g, after = look()
        return ReconnectResult(
            True, tid, sink_name, before, after, note=_("verbindet beim nächsten Abspielen")
        )
    if not eps:
        _g, after = look()
        return ReconnectResult(
            True,
            tid,
            sink_name,
            before,
            after,
            note=_("neu verbunden; Verbindung nicht prüfbar (IP oder Port des Ziels unbekannt)"),
        )
    after = before
    while True:
        left = wait_s - (ctx.loop.now() - start)
        if left <= 0:
            break
        sleep(ctx, min(POLL_S, left))
        # Gesamtfrist vor jedem look(): ein hängendes pw-dump darf die Frist nicht vervielfachen.
        if ctx.loop.now() - start > wait_s:
            break
        _g, now = look()
        if now is not None:
            after = now
        if now is not None and now.link == CONNECTED:
            return ReconnectResult(True, tid, sink_name, before, now, waited_s=ctx.loop.now() - start)
        if now is not None and now.link == UNKNOWN:
            return ReconnectResult(
                True,
                tid,
                sink_name,
                before,
                now,
                waited_s=ctx.loop.now() - start,
                note=_("neu verbunden; Verbindung nicht prüfbar (/proc des Suchdienstes nicht lesbar)"),
            )
    waited = ctx.loop.now() - start
    if after is not None and after.state != "running":
        return ReconnectResult(
            True,
            tid,
            sink_name,
            before,
            after,
            waited_s=waited,
            note=_("Ausgang spielt gerade nicht; verbindet beim nächsten Abspielen"),
        )
    return ReconnectResult(
        False,
        tid,
        sink_name,
        before,
        after,
        waited_s=waited,
        error=_(
            "Gerät nach {s:g} s nicht verbunden. Ist es eingeschaltet und im Netz? Sonst am Gerät AirPlay "
            "neu starten (Strom kurz trennen)."
        ).format(s=round(waited)),
        code="not_connected",
    )
