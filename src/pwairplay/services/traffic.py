"""Übertragungsrate und Antworten des Empfängers je eigenem Ausgang (S3-2, Grundlage für S3-14; ADR-0007).

Liest ohne root ``/run/pipewire-airplay-gui/traffic.json``, das der Zähldienst ``pwairplay_counters`` alle
2 s schreibt (Zähler je Gegenstelle-IPv4 und Protokoll, nur Verkehr der cgroup des Suchdienstes)::

    {"schema": 1, "generated_at": <unix>, "mono": <CLOCK_BOOTTIME>, "ok": true, "error": null, "uids": [1000],
     "tx": {"<ip>": {"udp": {"bytes": .., "packets": ..}, "tcp": {..}}}, "rx": {...}}

Raten entstehen aus der Differenz zweier Stände, gemessen an ``mono`` (fehlt es: ``generated_at``). Den vorigen
Stand hält ``TrafficTracker``: im Tray im Speicher, für die CLI in
``$XDG_RUNTIME_DIR/pipewire-airplay-gui/traffic-state.json`` (``load_tracker``/``save_tracker``).

Je Ausgang (``OutputTraffic``):

- ``tx_kbps``/``tx_pps``/``rx_pps`` aus den letzten beiden Ständen (Abstand höchstens ``MAX_GAP_S``), sonst None.
- ``rx_last_s`` = Sekunden seit dem letzten beobachteten Anstieg der rx-Pakete (Zeitabgleich UDP 6002,
  Nachforderungen UDP 6001, RTSP). Lag zwischen zwei Ständen ein Anstieg, zählt der spätere Zeitpunkt (eher
  zu kurz als zu lang → kein Fehlalarm).
- ``receiver_silent`` (Herzschlag, S3-14): wir senden (> ``SILENT_TX_PPS`` Pakete/s) und seit
  ``max(letzter rx-Anstieg, Beginn des Sendens)`` sind mehr als ``SILENT_AFTER_S`` vergangen. Nach einer Pause
  beginnt die Frist also neu (``tx_active_since``).
- ``available = False`` mit ``reason``: ``no_data`` (Datei fehlt), ``invalid``, ``stale`` (älter als
  ``STALE_S``), ``counter_error`` (Zähldienst meldet ``ok: false``), ``not_counted`` (eigene uid steht nicht in
  ``uids``: unser Suchdienst wird gerade nicht gezählt), ``not_own``, ``no_ip``, ``ipv6``.

Zuordnung Ausgang → IP: ``airplay.<id>`` über die Regel-IP der laufenden Config (``linkstate.rule_ips_of``),
sonst ``address.used`` des Ziels; ``raop_sink.<rechner>.<ip>.<port>`` aus dem Namen. Nur Ausgänge des
Suchdienst-Prozesses (Client-PID = MainPID), denn nur dessen Verkehr wird gezählt. Mehrere eigene Ausgänge mit
derselben IP (z. B. mehrere Music-Assistant-Ziele auf einem Rechner) teilen sich die Zahlen (``shared``).
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pwairplay.i18n import _
from pwairplay.model import Output, OutputTraffic, StatusReport, Target
from pwairplay.services import linkstate
from pwairplay.services.discover import OWN_NODE_PREFIX
from pwairplay.system.files import atomic_write_bytes
from pwairplay.system.paths import Paths

TRAFFIC_FILE = Path("/run/pipewire-airplay-gui/traffic.json")
STATE_NAME = "traffic-state.json"
SCHEMA = 1
#: Version der CLI-Ablage (traffic-state.json); ältere werden verworfen
STATE_SCHEMA = 2

#: Datei älter als das → nicht verfügbar (Zähldienst schreibt alle 2 s)
STALE_S = 10.0
#: Stände weiter auseinander → keine Rate (wäre ein Mittel über eine lange Zeit)
MAX_GAP_S = 30.0
#: Herzschlag: so viele Pakete/s raus zählen als „wir senden“
SILENT_TX_PPS = 10.0
#: … und so lange ohne Antwort heißt „Empfänger schweigt“
SILENT_AFTER_S = 10.0
#: größer wird die Datei nie (höchstens 256 Ziele); Schutz gegen Unsinn
MAX_FILE_BYTES = 1 << 20

REASON_NO_DATA = "no_data"
REASON_STALE = "stale"
REASON_INVALID = "invalid"
REASON_COUNTER_ERROR = "counter_error"
REASON_NOT_COUNTED = "not_counted"
REASON_NOT_OWN = "not_own"
REASON_NO_IP = "no_ip"
REASON_IPV6 = "ipv6"


def boottime() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


@dataclass(frozen=True, slots=True)
class Counter:
    bytes: int
    packets: int


@dataclass(frozen=True, slots=True)
class Sample:
    """Ein Stand von traffic.json, je IP über alle Protokolle summiert."""

    generated_at: float
    tx: Mapping[str, Counter]
    rx: Mapping[str, Counter]
    #: CLOCK_BOOTTIME des Zähldienstes; None bei älteren Dateien
    mono: float | None = None
    uids: tuple[int, ...] = ()
    ok: bool = True
    error: str | None = None

    @property
    def t(self) -> float:
        """Zeitbasis für Raten und Fristen: ``mono``, sonst Uhrzeit."""
        return self.mono if self.mono is not None else self.generated_at


def _num(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _float(v: Any) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        return float(v)
    return None


def _norm_ipv4(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        return str(ipaddress.IPv4Address(raw))
    except ValueError:
        return None


def _parse_dir(d: Any) -> dict[str, Counter]:
    out: dict[str, Counter] = {}
    if not isinstance(d, dict):
        return out
    for raw_ip, protos in d.items():
        ip = _norm_ipv4(raw_ip)
        if ip is None or not isinstance(protos, dict):
            continue
        b = p = 0
        for c in protos.values():
            if not isinstance(c, dict):
                continue
            cb, cp = _num(c.get("bytes")), _num(c.get("packets"))
            if cb is None or cp is None:
                continue
            b += cb
            p += cp
        out[ip] = Counter(b, p)
    return out


def _uids(v: Any) -> tuple[int, ...]:
    if not isinstance(v, list):
        return ()
    return tuple(u for u in v if _num(u) is not None)


def parse_sample(doc: Any) -> Sample | None:
    """Inhalt von traffic.json prüfen; None bei falschem Schema oder Format. ``mono``, ``ok``, ``error`` sind
    optional (``ok`` fehlt → True)."""
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    t = _float(doc.get("generated_at"))
    if t is None or t <= 0:
        return None
    mono = _float(doc.get("mono"))
    ok = doc.get("ok", True)
    err = doc.get("error")
    return Sample(
        t,
        _parse_dir(doc.get("tx")),
        _parse_dir(doc.get("rx")),
        mono=mono if mono is not None and mono >= 0 else None,
        uids=_uids(doc.get("uids")),
        ok=ok is True,
        error=err[:200] if isinstance(err, str) else None,
    )


@dataclass(frozen=True, slots=True)
class ReadResult:
    sample: Sample | None
    reason: str | None  # None = gelesen; sonst no_data | invalid


def read_sample(path: Path | None = None) -> ReadResult:
    p = TRAFFIC_FILE if path is None else path
    try:
        with p.open("rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except OSError:
        return ReadResult(None, REASON_NO_DATA)
    if len(data) > MAX_FILE_BYTES:
        return ReadResult(None, REASON_INVALID)
    try:
        sample = parse_sample(json.loads(data))
    except ValueError:
        return ReadResult(None, REASON_INVALID)
    return ReadResult(sample, None if sample else REASON_INVALID)


# ---------------------------------------------------------------- Verlauf


@dataclass
class TrafficTracker:
    """Merkt die letzten beiden Stände, je IP den letzten rx-Anstieg und seit wann wir senden. Tray: ein Objekt im
    Speicher, alle paar Sekunden ``observe(read_sample())``; CLI: ``load_tracker``/``save_tracker``.

    Alle Zeitpunkte in der Zeitbasis der Stände (``Sample.t``)."""

    prev: Sample | None = None
    cur: Sample | None = None
    #: IP → Zeitpunkt des letzten gesehenen rx-Anstiegs
    rx_changed: dict[str, float] = field(default_factory=dict)
    #: IP → seit wann ununterbrochen > SILENT_TX_PPS gesendet wird
    tx_active_since: dict[str, float] = field(default_factory=dict)
    #: Grund aus dem letzten ``observe`` (no_data/invalid), None = Datei gelesen
    last_reason: str | None = REASON_NO_DATA

    def observe(self, res: ReadResult) -> None:
        self.last_reason = res.reason
        s = res.sample
        if s is None:
            return
        cur = self.cur
        if cur is not None and (cur.mono is None) != (s.mono is None):
            cur = None  # Zeitbasis gewechselt: von vorn
            self.prev, self.cur, self.rx_changed, self.tx_active_since = None, None, {}, {}
        if cur is not None and s.t <= cur.t:
            if s.t < cur.t - MAX_GAP_S:
                # Neustart des Rechners (mono) bzw. Uhr zurückgestellt: von vorn
                self.prev, self.cur, self.rx_changed, self.tx_active_since = None, s, {}, {}
            return
        if cur is not None:
            zero = Counter(0, 0)
            for ip, c in s.rx.items():
                if c.packets > cur.rx.get(ip, zero).packets:
                    self.rx_changed[ip] = s.t
            dt = s.t - cur.t
            active: dict[str, float] = {}
            if dt <= MAX_GAP_S:
                for ip, c in s.tx.items():
                    old = cur.tx.get(ip, zero)
                    if c.packets >= old.packets and (c.packets - old.packets) / dt > SILENT_TX_PPS:
                        active[ip] = self.tx_active_since.get(ip, s.t)
            self.tx_active_since = active
        self.prev, self.cur = cur, s
        live = set(s.tx) | set(s.rx)
        self.rx_changed = {ip: t for ip, t in self.rx_changed.items() if ip in live}

    def now(self) -> float:
        """Jetzt, in der Zeitbasis des aktuellen Stands."""
        if self.cur is not None and self.cur.mono is not None:
            return boottime()
        return time.time()

    def info(self, ip: str, now: float | None = None, *, uid: int | None = None) -> OutputTraffic:
        cur = self.cur
        if cur is None:
            return OutputTraffic(available=False, reason=self.last_reason or REASON_NO_DATA, ip=ip)
        when = self.now() if now is None else now
        me = os.getuid() if uid is None else uid
        if when - cur.t > STALE_S:
            return OutputTraffic(available=False, reason=REASON_STALE, ip=ip, updated_at=cur.generated_at)
        if not cur.ok:
            return OutputTraffic(
                available=False, reason=REASON_COUNTER_ERROR, ip=ip, updated_at=cur.generated_at
            )
        if me not in cur.uids:
            return OutputTraffic(
                available=False, reason=REASON_NOT_COUNTED, ip=ip, updated_at=cur.generated_at
            )
        tx_kbps = tx_pps = rx_pps = None
        prev = self.prev
        if prev is not None and 0 < cur.t - prev.t <= MAX_GAP_S:
            dt = cur.t - prev.t
            zero = Counter(0, 0)
            t1, t0 = cur.tx.get(ip, zero), prev.tx.get(ip, zero)
            r1, r0 = cur.rx.get(ip, zero), prev.rx.get(ip, zero)
            if t1.bytes >= t0.bytes and t1.packets >= t0.packets:
                tx_kbps = round((t1.bytes - t0.bytes) * 8 / 1000 / dt, 1)
                tx_pps = round((t1.packets - t0.packets) / dt, 1)
            if r1.packets >= r0.packets:
                rx_pps = round((r1.packets - r0.packets) / dt, 1)
        changed = self.rx_changed.get(ip)
        rx_last_s = round(max(0.0, when - changed), 1) if changed is not None else None
        silent = False
        since = self.tx_active_since.get(ip)
        if tx_pps is not None and tx_pps > SILENT_TX_PPS and since is not None:
            start = max(since, changed) if changed is not None else since
            silent = when - start > SILENT_AFTER_S
        return OutputTraffic(
            available=True,
            ip=ip,
            tx_kbps=tx_kbps,
            tx_pps=tx_pps,
            rx_pps=rx_pps,
            rx_last_s=rx_last_s,
            receiver_silent=silent,
            updated_at=cur.generated_at,
        )

    # ---- Ablage für die CLI

    def to_json(self) -> dict[str, Any]:
        def smp(s: Sample | None) -> dict[str, Any] | None:
            if s is None:
                return None
            return {
                "generated_at": s.generated_at,
                "mono": s.mono,
                "uids": list(s.uids),
                "ok": s.ok,
                "error": s.error,
                "tx": {ip: [c.bytes, c.packets] for ip, c in s.tx.items()},
                "rx": {ip: [c.bytes, c.packets] for ip, c in s.rx.items()},
            }

        return {
            "schema": STATE_SCHEMA,
            "prev": smp(self.prev),
            "cur": smp(self.cur),
            "rx_changed": self.rx_changed,
            "tx_active_since": self.tx_active_since,
        }

    @classmethod
    def from_json(cls, doc: Any) -> TrafficTracker:
        if not isinstance(doc, dict) or doc.get("schema") != STATE_SCHEMA:
            return cls()

        def dirn(x: Any) -> dict[str, Counter]:
            out: dict[str, Counter] = {}
            if isinstance(x, dict):
                for ip, v in x.items():
                    if (
                        _norm_ipv4(ip) == ip
                        and isinstance(v, list)
                        and len(v) == 2
                        and all(_num(n) is not None for n in v)
                    ):
                        out[ip] = Counter(v[0], v[1])
            return out

        def smp(d: Any) -> Sample | None:
            if not isinstance(d, dict):
                return None
            t = _float(d.get("generated_at"))
            if t is None:
                return None
            err = d.get("error")
            return Sample(
                t,
                dirn(d.get("tx")),
                dirn(d.get("rx")),
                mono=_float(d.get("mono")),
                uids=_uids(d.get("uids")),
                ok=d.get("ok", True) is True,
                error=err if isinstance(err, str) else None,
            )

        def times(x: Any) -> dict[str, float]:
            if not isinstance(x, dict):
                return {}
            out: dict[str, float] = {}
            for k, v in x.items():
                f = _float(v)
                if _norm_ipv4(k) == k and f is not None:
                    out[k] = f
            return out

        return cls(
            prev=smp(doc.get("prev")),
            cur=smp(doc.get("cur")),
            rx_changed=times(doc.get("rx_changed")),
            tx_active_since=times(doc.get("tx_active_since")),
        )


def _state_file(paths: Paths) -> Path | None:
    return paths.runtime_dir / STATE_NAME if paths.runtime_dir is not None else None


def load_tracker(paths: Paths) -> TrafficTracker:
    """Verlauf der CLI aus ``$XDG_RUNTIME_DIR``; fehlt/kaputt → leer."""
    f = _state_file(paths)
    if f is None:
        return TrafficTracker()
    try:
        return TrafficTracker.from_json(json.loads(f.read_bytes()[:MAX_FILE_BYTES]))
    except (OSError, ValueError):
        return TrafficTracker()


def save_tracker(paths: Paths, tracker: TrafficTracker) -> None:
    """Verlauf ablegen (0600, atomar); Fehler werden ignoriert (nur Komfort für die nächste Abfrage)."""
    f = _state_file(paths)
    if f is None:
        return
    with contextlib.suppress(OSError):
        atomic_write_bytes(f, json.dumps(tracker.to_json()).encode(), mode=0o600)


# ---------------------------------------------------------------- Zuordnung zu Ausgängen


def output_ip(o: Output, t: Target, rule_ips: Mapping[str, str]) -> str | None:
    """Ziel-IP eines Ausgangs (IPv4 oder IPv6, normalisiert) oder None."""
    eps = linkstate.endpoints_for(o.node_name, rule_ips={}, ports={})
    if eps:
        return sorted(eps)[0][0]
    if not o.node_name.startswith(OWN_NODE_PREFIX):
        return None
    raw = rule_ips.get(o.node_name) or t.address.used
    return linkstate.norm_ip(raw) if raw else None


def annotate(
    report: StatusReport,
    tracker: TrafficTracker,
    *,
    rule_ips: Mapping[str, str],
    main_pid: int | None,
    now: float | None = None,
    uid: int | None = None,
) -> StatusReport:
    """``Output.traffic`` für alle Ausgänge setzen (rein bis auf Uhr und ``os.getuid``). ``now`` in der
    Zeitbasis der Stände (``tracker.now()``), ``uid`` nur für Tests."""
    when = tracker.now() if now is None else now
    ips: dict[str, str | None] = {}
    for t in report.targets:
        for o in t.outputs:
            own = bool(main_pid) and o.client_pid == main_pid
            ips[o.node_name] = output_ip(o, t, rule_ips) if own else None
    counts: dict[str, int] = {}
    for ip in ips.values():
        if ip:
            counts[ip] = counts.get(ip, 0) + 1

    def one(o: Output) -> Output:
        own = bool(main_pid) and o.client_pid == main_pid
        if not own:
            return replace(o, traffic=OutputTraffic(available=False, reason=REASON_NOT_OWN))
        ip = ips.get(o.node_name)
        if ip is None:
            return replace(o, traffic=OutputTraffic(available=False, reason=REASON_NO_IP))
        if ":" in ip:
            return replace(o, traffic=OutputTraffic(available=False, reason=REASON_IPV6, ip=ip))
        info = replace(tracker.info(ip, when, uid=uid), shared=counts.get(ip, 0) > 1)
        return replace(o, traffic=info)

    targets = tuple(replace(t, outputs=tuple(one(o) for o in t.outputs)) for t in report.targets)
    return replace(report, targets=targets)


# ---------------------------------------------------------------- Text


def _de(x: float, digits: int) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def format_rate(kbps: float) -> str:
    """1410.0 → „1,41 Mbit/s“, 96.0 → „96 kbit/s“."""
    if kbps >= 1000:
        return _("{v} Mbit/s").format(v=_de(kbps / 1000, 2))
    return _("{v} kbit/s").format(v=_de(kbps, 0))


def format_line(tr: OutputTraffic) -> str | None:
    """Zeile für ``airplayctl status``; None = nichts anzeigen (nicht verfügbar)."""
    if not tr.available:
        return None
    if tr.tx_kbps is None or tr.rx_pps is None:
        return _("Übertragung: Messung läuft (gleich noch einmal abfragen)")
    line = _("Übertragung: {rate} raus · Antworten {rx}/s").format(
        rate=format_rate(tr.tx_kbps), rx=_de(tr.rx_pps, 1)
    )
    if tr.shared:
        line += " " + _("(gemeinsam mit anderen Ausgängen zu {ip})").format(ip=tr.ip)
    if tr.receiver_silent:
        if tr.rx_last_s is not None:
            line += " – " + _("Empfänger antwortet seit {s} s nicht mehr").format(s=_de(tr.rx_last_s, 0))
        else:
            line += " – " + _("Empfänger antwortet nicht")
    return line
