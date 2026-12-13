"""pwairplay_counters – root-Zähldienst für den AirPlay-Verkehr des Suchdienstes (ADR-0007, S3-2/S3-14).

Läuft als eigener systemd-Systemdienst (``pipewire-airplay-gui-counters.service``, ``DynamicUser`` mit nur
``CAP_NET_ADMIN``; ``--remove`` als root aus prerm) und zählt mit nftables **nur** Pakete aus bzw. an die cgroup
des Suchdienstes ``pipewire-airplay-gui-discover.service`` (je Benutzer), je Gegenstelle (IPv4) und Protokoll.
Eingehend zählt nur, was von einer Gegenstelle kommt, an die der Suchdienst selbst gesendet hat (Lookup ``@tx``). Das Ergebnis liegt alle 2 s in
``/run/pipewire-airplay-gui/traffic.json`` (0644); ``pwairplay.services.traffic`` liest es ohne root.

Absichtlich **nur Standardbibliothek und kein Import aus ``pwairplay``**: als root soll so wenig Code wie möglich
laufen. Die Datei ist auch allein lauffähig (``python3 -I __init__.py``). Sie muss aus einem root-eigenen
Systempfad kommen (Systempaket), nie aus pipx/venv oder mit PYTHONPATH (ADR-0007, MUSS).

Sicherheitsgrenzen (ADR-0007):

- nftables-Tabelle ``inet pwairplay``: alle Chains ``policy accept``, keine Regel mit drop/reject/mark – der
  Dienst kann keinen Verkehr verändern, nur zählen.
- nft nur über ``/usr/sbin/nft`` mit Argumentliste (kein Shell); Regeltext entsteht aus festen Vorlagen und
  geprüften cgroup-Pfaden (uid nur Ziffern, Slice aus fester Liste, kein Symlink).
- Kein Netz-Socket, keine Konfiguration von außen. Fehler werden geloggt (nur bei Änderung), der Dienst läuft weiter.
- SIGTERM lässt die Tabelle stehen (Zähler überleben einen Neustart des Dienstes); ``--remove`` löscht sie
  (für postrm beim Deinstallieren).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NFT = "/usr/sbin/nft"
CGROUP_ROOT = "/sys/fs/cgroup"
OUT_DIR = Path("/run/pipewire-airplay-gui")
OUT_FILE = OUT_DIR / "traffic.json"
SCHEMA = 1
INTERVAL_S = 2.0
NFT_TIMEOUT_S = 10.0
#: höchstens so viel stdout/stderr von nft lesen (Schutz gegen übergroße Ausgabe)
NFT_MAX_OUT = 4 << 20
NFT_MAX_ERR = 64 << 10
#: höchstens so viele Gegenstellen in traffic.json (nach Bytes, tx + rx)
MAX_IPS = 256
#: Größe der Sets (Zähleinträge); volle Sets nehmen keine neuen Einträge auf, Verkehr läuft weiter
SET_SIZE = 1024
SET_TIMEOUT_S = 600

TABLE = "pwairplay"
FAMILY = "inet"
SET_TX = "tx"
SET_RX = "rx"
CHAIN_OUT = "out"
CHAIN_IN = "in"
UNIT = "pipewire-airplay-gui-discover.service"
#: Slices, in denen der Suchdienst liegen darf. Paket- und Nutzer-Unit setzen ``Slice=session.slice``;
#: ``app.slice`` ist der systemd-Standard für Nutzer-Units ohne ``Slice=``.
SLICES = ("session.slice", "app.slice")
#: Kennung im Kommentar der eigenen Regeln
COMMENT_PREFIX = "pwairplay-counters"

#: Feste Vorlage der Tabelle. Nur Zählen: beide Chains ``policy accept``, Regeln nur ``update @set``.
#: ``add`` ist idempotent; vorhandene Sets (und ihre Zähler) bleiben erhalten.
TABLE_TEMPLATE = f"""\
add table {FAMILY} {TABLE}
add set {FAMILY} {TABLE} {SET_TX} {{ type ipv4_addr . inet_proto; size {SET_SIZE}; flags dynamic,timeout; timeout {SET_TIMEOUT_S}s; counter; }}
add set {FAMILY} {TABLE} {SET_RX} {{ type ipv4_addr . inet_proto; size {SET_SIZE}; flags dynamic,timeout; timeout {SET_TIMEOUT_S}s; counter; }}
add chain {FAMILY} {TABLE} {CHAIN_OUT} {{ type filter hook output priority filter; policy accept; }}
add chain {FAMILY} {TABLE} {CHAIN_IN} {{ type filter hook input priority filter; policy accept; }}
"""

#: Tabelle löschen, auch wenn sie fehlt (erst anlegen, dann löschen – in einer Transaktion).
REMOVE_TEMPLATE = f"""\
add table {FAMILY} {TABLE}
delete table {FAMILY} {TABLE}
"""

_UID_SLICE_RE = re.compile(r"user-([0-9]{1,10})\.slice", re.ASCII)
_PATH_RE = re.compile(
    r"/sys/fs/cgroup/user\.slice/user-(?P<uid>[0-9]{1,10})\.slice/user@(?P=uid)\.service/"
    r"(?P<slice>session\.slice|app\.slice)/pipewire-airplay-gui-discover\.service",
    re.ASCII,
)
_COMMENT_RE = re.compile(
    rf"{COMMENT_PREFIX} uid=(?P<uid>[0-9]{{1,10}}) slice=(?P<slice>[a-z.]+) cgid=(?P<cgid>[0-9]{{1,20}})",
    re.ASCII,
)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- cgroup-Pfade


@dataclass(frozen=True, slots=True)
class Cgroup:
    """Geprüfte cgroup des Suchdienstes eines Benutzers. ``cgid`` = Inode = cgroup-ID (ändert sich bei jedem
    Neustart des Dienstes; nft löst den Pfad beim Laden der Regel in diese ID auf)."""

    uid: int
    slice: str
    cgid: int

    @property
    def rel(self) -> str:
        """Pfad unterhalb von /sys/fs/cgroup (so erwartet ihn nft)."""
        return f"user.slice/user-{self.uid}.slice/user@{self.uid}.service/{self.slice}/{UNIT}"

    @property
    def level(self) -> int:
        """Anzahl der Pfadteile unterhalb von /sys/fs/cgroup."""
        return len(self.rel.split("/"))

    @property
    def comment(self) -> str:
        return f"{COMMENT_PREFIX} uid={self.uid} slice={self.slice} cgid={self.cgid}"


def check_path(path: str, *, root: str = CGROUP_ROOT) -> Cgroup | None:
    """``path`` nur annehmen, wenn er **genau** dem Muster entspricht, ein echtes Verzeichnis ist und kein Teil
    ein Symlink ist. ``root`` nur für Tests (Fake-Baum); das Muster wird immer gegen den echten Präfix geprüft.
    """
    if not path.startswith(root + "/"):
        return None
    canonical = CGROUP_ROOT + path[len(root) :]
    m = _PATH_RE.fullmatch(canonical)
    if m is None:
        return None
    uid = int(m.group("uid"))
    if str(uid) != m.group("uid"):  # führende Nullen: kein echter user-<uid>.slice-Name
        return None
    try:
        if os.path.realpath(path) != path:
            return None
        st = os.lstat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    return Cgroup(uid=uid, slice=m.group("slice"), cgid=st.st_ino)


def find_cgroups(root: str = CGROUP_ROOT) -> list[Cgroup]:
    """Alle vorhandenen Suchdienst-cgroups, sortiert nach uid und Slice."""
    found: list[Cgroup] = []
    users = os.path.join(root, "user.slice")
    try:
        names = sorted(e.name for e in os.scandir(users))
    except OSError:
        return found
    for name in names:
        m = _UID_SLICE_RE.fullmatch(name)
        if m is None:
            continue
        uid = m.group(1)
        for sl in SLICES:
            cg = check_path(f"{users}/user-{uid}.slice/user@{uid}.service/{sl}/{UNIT}", root=root)
            if cg is not None:
                found.append(cg)
    return sorted(found, key=lambda c: (c.uid, c.slice))


# ---------------------------------------------------------------- Regeln


def rule_lines(cg: Cgroup) -> list[str]:
    """nft-Befehle für die beiden Zählregeln einer cgroup. Nur IPv4, nur TCP/UDP (spart die Socket-Suche für
    alle anderen Pakete). Eingehend nur von Gegenstellen, die schon in ``@tx`` stehen (wir haben an sie gesendet):
    so kann niemand von außen ``@rx`` mit beliebigen Absendern füllen."""
    sock = f'socket cgroupv2 level {cg.level} "{cg.rel}"'
    return [
        f"add rule {FAMILY} {TABLE} {CHAIN_OUT} meta l4proto {{ tcp, udp }} {sock} "
        f'update @{SET_TX} {{ ip daddr . meta l4proto }} comment "{cg.comment}"',
        f"add rule {FAMILY} {TABLE} {CHAIN_IN} meta l4proto {{ tcp, udp }} ip saddr . meta l4proto @{SET_TX} "
        f'{sock} update @{SET_RX} {{ ip saddr . meta l4proto }} comment "{cg.comment}"',
    ]


def rules_script(cgroups: Sequence[Cgroup]) -> str:
    """Eine Transaktion: Tabelle sicherstellen, beide Chains leeren, Regeln für alle cgroups neu anlegen.
    Die Sets (mit ihren Zählern) bleiben dabei erhalten."""
    lines = [
        TABLE_TEMPLATE.rstrip("\n"),
        f"flush chain {FAMILY} {TABLE} {CHAIN_OUT}",
        f"flush chain {FAMILY} {TABLE} {CHAIN_IN}",
    ]
    for cg in cgroups:
        lines.extend(rule_lines(cg))
    return "\n".join(lines) + "\n"


def desired_comments(cgroups: Iterable[Cgroup]) -> dict[str, list[str]]:
    want = sorted(cg.comment for cg in cgroups)
    return {CHAIN_OUT: list(want), CHAIN_IN: list(want)}


# ---------------------------------------------------------------- nft -j lesen


@dataclass(frozen=True, slots=True)
class TableState:
    """Was der Dienst aus ``nft -j list table`` braucht."""

    sets_ok: bool
    chains_ok: bool
    comments: dict[str, list[str]]
    tx: dict[str, dict[str, dict[str, int]]]
    rx: dict[str, dict[str, dict[str, int]]]


def _proto_name(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[a-z0-9-]{1,16}", value):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255:
        return {6: "tcp", 17: "udp"}.get(value, str(value))
    return None


def _ipv4(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    parts = value.split(".")
    if len(parts) != 4 or not all(p.isdigit() and len(p) <= 3 and int(p) <= 255 for p in parts):
        return None
    return ".".join(str(int(p)) for p in parts)


def parse_set_elements(elems: Any) -> dict[str, dict[str, dict[str, int]]]:
    """``elem``-Liste eines Sets (``nft -j``) → ``{ip: {proto: {"bytes", "packets"}}}``. Unbekanntes wird
    übersprungen."""
    out: dict[str, dict[str, dict[str, int]]] = {}
    if not isinstance(elems, list):
        return out
    for item in elems:
        e = item.get("elem") if isinstance(item, dict) else None
        if not isinstance(e, dict):
            continue
        val = e.get("val")
        concat = val.get("concat") if isinstance(val, dict) else None
        counter = e.get("counter")
        if not (isinstance(concat, list) and len(concat) == 2 and isinstance(counter, dict)):
            continue
        ip, proto = _ipv4(concat[0]), _proto_name(concat[1])
        b, p = counter.get("bytes"), counter.get("packets")
        if ip is None or proto is None or not isinstance(b, int) or not isinstance(p, int):
            continue
        if isinstance(b, bool) or isinstance(p, bool) or b < 0 or p < 0:
            continue
        slot = out.setdefault(ip, {}).setdefault(proto, {"bytes": 0, "packets": 0})
        slot["bytes"] += b
        slot["packets"] += p
    return out


def set_matches(s: Mapping[str, Any]) -> bool:
    """Set so wie in der Vorlage: Typ, Flags, Timeout, Größe."""
    flags = s.get("flags")
    return (
        s.get("type") == ["ipv4_addr", "inet_proto"]
        and isinstance(flags, list)
        and sorted(map(str, flags)) == ["dynamic", "timeout"]
        and s.get("timeout") == SET_TIMEOUT_S
        and s.get("size") == SET_SIZE
    )


def parse_table(doc: Any) -> TableState:
    """Ausgabe von ``nft -j list table inet pwairplay`` auswerten. Prüft dabei, dass die Tabelle noch so aussieht,
    wie die Vorlage sie anlegt (Sets vorhanden, Chains mit richtigem Hook und ``policy accept``)."""
    items = doc.get("nftables") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        raise ValueError("keine nftables-Liste")
    sets: dict[str, Any] = {}
    chains: dict[str, Any] = {}
    comments: dict[str, list[str]] = {CHAIN_OUT: [], CHAIN_IN: []}
    for item in items:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("set"), dict):
            s = item["set"]
            if s.get("table") == TABLE and s.get("family") == FAMILY:
                sets[str(s.get("name"))] = s
        elif isinstance(item.get("chain"), dict):
            c = item["chain"]
            if c.get("table") == TABLE and c.get("family") == FAMILY:
                chains[str(c.get("name"))] = c
        elif isinstance(item.get("rule"), dict):
            r = item["rule"]
            if r.get("table") == TABLE and r.get("chain") in comments:
                comments[r["chain"]].append(str(r.get("comment", "")))
    sets_ok = all(n in sets and set_matches(sets[n]) for n in (SET_TX, SET_RX))
    chains_ok = all(
        n in chains and chains[n].get("hook") == hook and chains[n].get("policy") == "accept"
        for n, hook in ((CHAIN_OUT, "output"), (CHAIN_IN, "input"))
    ) and set(chains) <= {CHAIN_OUT, CHAIN_IN}
    for k in comments:
        comments[k].sort()
    return TableState(
        sets_ok=sets_ok,
        chains_ok=chains_ok,
        comments=comments,
        tx=parse_set_elements(sets.get(SET_TX, {}).get("elem")),
        rx=parse_set_elements(sets.get(SET_RX, {}).get("elem")),
    )


# ---------------------------------------------------------------- nft aufrufen


@dataclass(frozen=True, slots=True)
class NftResult:
    rc: int
    out: str
    err: str


Runner = Callable[[Sequence[str], str | None], NftResult]


def run_nft(
    args: Sequence[str],
    stdin: str | None = None,
    *,
    argv0: str = NFT,
    max_out: int = NFT_MAX_OUT,
    timeout: float = NFT_TIMEOUT_S,
) -> NftResult:
    """``/usr/sbin/nft`` mit fester Argumentliste, ohne Shell, mit leerer Umgebung (nur PATH/LC_ALL).

    stdout höchstens ``max_out`` Bytes, stderr höchstens 64 KiB; mehr → Prozess beenden, rc 126 (nichts davon
    auswerten). ``argv0`` nur für Tests."""
    try:
        p = subprocess.Popen(
            [argv0, *args],
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        )
    except OSError as exc:
        return NftResult(127, "", str(exc))
    assert p.stdout is not None and p.stderr is not None
    out_fd, err_fd = p.stdout.fileno(), p.stderr.fileno()
    bufs: dict[int, bytearray] = {out_fd: bytearray(), err_fd: bytearray()}
    limits = {out_fd: max_out, err_fd: NFT_MAX_ERR}
    too_big = timed_out = False
    try:
        if p.stdin is not None:
            # Eingabe ist ein kleines Regelskript (wenige KiB, < Pipe-Puffer)
            with contextlib.suppress(BrokenPipeError):
                p.stdin.write((stdin or "").encode())
            p.stdin.close()
        sel = selectors.DefaultSelector()
        sel.register(p.stdout, selectors.EVENT_READ)
        sel.register(p.stderr, selectors.EVENT_READ)
        deadline = time.monotonic() + timeout
        open_fds = 2
        while open_fds and not too_big:
            left = deadline - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            for key, _ev in sel.select(left):
                fd = key.fd
                chunk = os.read(fd, 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                    open_fds -= 1
                    continue
                bufs[fd] += chunk
                if len(bufs[fd]) > limits[fd]:
                    too_big = True
        sel.close()
    finally:
        if too_big or timed_out:
            p.kill()
        try:
            rc = p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
            rc = p.wait()
        p.stdout.close()
        p.stderr.close()
    if timed_out:
        return NftResult(124, "", "nft: Zeitlimit")
    if too_big:
        return NftResult(126, "", "nft: Ausgabe zu groß")
    return NftResult(rc, bufs[out_fd].decode("utf-8", "replace"), bufs[err_fd].decode("utf-8", "replace"))


# ---------------------------------------------------------------- Ausgabe


def _total(d: Mapping[str, Mapping[str, int]] | None) -> int:
    return sum(c.get("bytes", 0) for c in d.values()) if d else 0


def top_ips(
    tx: Mapping[str, dict[str, dict[str, int]]],
    rx: Mapping[str, dict[str, dict[str, int]]],
    limit: int = MAX_IPS,
) -> set[str]:
    """Die ``limit`` Gegenstellen mit den meisten Bytes (tx + rx); bei Gleichstand nach Adresse."""
    ips = set(tx) | set(rx)
    ranked = sorted(ips, key=lambda ip: (-(_total(tx.get(ip)) + _total(rx.get(ip))), ip))
    return set(ranked[:limit])


def traffic_doc(
    state: TableState | None,
    cgroups: Sequence[Cgroup],
    now: float,
    mono: float,
    error: str | None = None,
) -> dict[str, Any]:
    """Inhalt von traffic.json (schema 1). ``mono`` = CLOCK_BOOTTIME (für Raten, unabhängig von der Uhrzeit);
    ``ok``/``error``: Zählen gerade gestört (dann sind die Zähler leer oder veraltet)."""
    tx = state.tx if state else {}
    rx = state.rx if state else {}
    keep = top_ips(tx, rx)
    return {
        "schema": SCHEMA,
        "generated_at": now,
        "mono": mono,
        "ok": error is None and state is not None,
        "error": error if error is not None else (None if state is not None else "Tabelle nicht lesbar"),
        "uids": sorted({cg.uid for cg in cgroups}),
        "tx": {ip: v for ip, v in tx.items() if ip in keep},
        "rx": {ip: v for ip, v in rx.items() if ip in keep},
    }


def boottime() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def write_atomic(path: Path, data: bytes) -> None:
    """Atomar schreiben: Ordner 0755 (kein Symlink, gehört uns), tmp-Datei 0644, fsync, ``os.replace``."""
    d = path.parent
    with contextlib.suppress(FileExistsError):
        os.mkdir(d, 0o755)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        raise PermissionError(f"{d}: kein eigener Ordner")
    if stat.S_IMODE(st.st_mode) != 0o755:
        os.chmod(d, 0o755)
    tmp = d / f".{path.name}.tmp-{os.getpid()}"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fchmod(fd, 0o644)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- Schleife


class Counters:
    """Ein Durchlauf pro ``step()``; alle Systemzugriffe sind austauschbar (Tests)."""

    def __init__(
        self,
        runner: Runner = run_nft,
        *,
        cgroup_root: str = CGROUP_ROOT,
        out_file: Path = OUT_FILE,
        clock: Callable[[], float] = time.time,
        mono: Callable[[], float] = boottime,
        logger: Callable[[str], None] = log,
    ) -> None:
        self.runner = runner
        self.cgroup_root = cgroup_root
        self.out_file = out_file
        self.clock = clock
        self.mono = mono
        self._log = logger
        self._last_error: str | None = None

    def _error(self, msg: str | None) -> None:
        """Fehler nur bei Änderung loggen (sonst alle 2 s dieselbe Zeile im Journal)."""
        if msg != self._last_error:
            if msg is not None:
                self._log(f"pwairplay-counters: {msg}")
            elif self._last_error is not None:
                self._log("pwairplay-counters: wieder in Ordnung")
            self._last_error = msg

    def _list(self) -> TableState | None:
        r = self.runner(["-j", "list", "table", FAMILY, TABLE], None)
        if r.rc != 0:
            return None
        try:
            return parse_table(json.loads(r.out))
        except ValueError:
            return None

    def step(self) -> bool:
        """Tabelle prüfen, Regeln abgleichen, Zähler schreiben. True = alles ok."""
        errors: list[str] = []
        cgroups = find_cgroups(self.cgroup_root)
        state = self._list()
        if state is not None and not (state.sets_ok and state.chains_ok):
            # Jemand hat die Tabelle verändert: neu anlegen (Zähler beginnen bei 0).
            r = self.runner(["-f", "-"], REMOVE_TEMPLATE)
            if r.rc != 0:
                errors.append(f"Tabelle nicht ersetzbar: {r.err.strip()[:200]}")
            state = None
        if state is None or state.comments != desired_comments(cgroups):
            script = rules_script(cgroups)
            r = self.runner(["-f", "-"], script)
            if r.rc != 0:
                # z. B. Set mit anderer Größe/Flags von außen angelegt: „add set“ scheitert. Einmal ganz neu.
                self.runner(["-f", "-"], REMOVE_TEMPLATE)
                r = self.runner(["-f", "-"], script)
            if r.rc != 0:
                errors.append(f"Regeln nicht gesetzt: {r.err.strip()[:200]}")
            state = self._list()
            if state is None:
                errors.append("Tabelle nicht lesbar")
            elif r.rc == 0 and not (state.sets_ok and state.chains_ok):
                errors.append("Tabelle entspricht nicht der Vorlage")
        err = "; ".join(errors) if errors else None
        doc = traffic_doc(state, cgroups, self.clock(), self.mono(), err)
        try:
            write_atomic(self.out_file, json.dumps(doc, separators=(",", ":"), sort_keys=True).encode())
        except OSError as exc:
            errors.append(f"{self.out_file} nicht schreibbar: {exc}")
        self._error("; ".join(errors) if errors else None)
        return not errors

    def remove(self) -> bool:
        """Tabelle löschen (idempotent), traffic.json löschen, den Ordner nur, wenn er dann leer ist."""
        r = self.runner(["-f", "-"], REMOVE_TEMPLATE)
        with contextlib.suppress(OSError):
            os.unlink(self.out_file)
        with contextlib.suppress(OSError):
            os.rmdir(self.out_file.parent)
        if r.rc != 0:
            self._log(f"pwairplay-counters: Tabelle nicht gelöscht: {r.err.strip()[:200]}")
        return r.rc == 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    os.umask(0o022)
    c = Counters()
    if args == ["--remove"]:
        return 0 if c.remove() else 1
    if args == ["--once"]:
        return 0 if c.step() else 1
    if args:
        log("Aufruf: pwairplay-counters [--once | --remove]")
        return 2
    stop = threading.Event()

    def _term(_sig: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    log(f"pwairplay-counters: gestartet (alle {INTERVAL_S:g} s → {OUT_FILE})")
    while not stop.is_set():
        try:
            c.step()
        except Exception as exc:  # weiterlaufen, nur loggen
            c._error(f"unerwarteter Fehler: {type(exc).__name__}: {exc}")
        stop.wait(INTERVAL_S)
    log("pwairplay-counters: beendet (Tabelle bleibt; löschen mit --remove)")
    return 0


__all__ = ["Counters", "check_path", "find_cgroups", "main", "parse_table"]

if __name__ == "__main__":
    sys.exit(main())
