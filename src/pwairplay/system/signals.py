"""Einziger Ort, an dem ein fremder Prozess ein Signal bekommt (ADR-0005 Abschnitt 5 und 6, 0.1.2).

Nur ``SIGTERM`` an **genau eine PID**, deren Identität unmittelbar vorher neu gelesen und verglichen wurde
(Startzeit, Programmdatei, Benutzer, Befehlszeile) – Schutz gegen PID-Wiederverwendung. Nie per Namensmuster,
nie ``SIGKILL``, nie über eine Shell oder ein Kommandozeilenprogramm. Welche Prozesse überhaupt in Frage
kommen, entscheidet allein ``pwairplay.services.repair`` (statischer Test: nur dort wird :func:`terminate`
aufgerufen).

Zweiter, getrennter Fall: :func:`kill_own_child_group` beendet die Prozessgruppe, die ein **eigener, noch nicht
geernteter** Kindprozess des GioRunners selbst angelegt hat (``timeout … parec``). Das sind keine fremden Prozesse.
Aufgerufen wird es nur aus ``pwairplay.system.runner`` (Julian-Bug 06.12.: verwaiste parec am Mikro).

Lesen aus ``/proc`` ist hier gekapselt, damit Tests mit einem Fake-/proc (Ordner in ``tmp_path``) laufen.
"""

from __future__ import annotations

import contextlib
import os
import signal
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PROC = Path("/proc")
_DELETED = " (deleted)"


@dataclass(frozen=True, slots=True)
class ProcIdentity:
    pid: int
    starttime: int  # /proc/<pid>/stat Feld 22, Takte seit Systemstart
    exe: str  # Ziel von /proc/<pid>/exe ohne " (deleted)"
    deleted: bool
    uid: int  # reale UID aus /proc/<pid>/status
    argv: tuple[str, ...]  # /proc/<pid>/cmdline


class ProcessChanged(Exception):
    """Die PID gehört nicht mehr zu dem geprüften Prozess (beendet oder wiederverwendet)."""


def parse_stat_starttime(text: str) -> int | None:
    """Startzeit (Feld 22) aus ``/proc/<pid>/stat``; der Programmname in Klammern darf alles enthalten."""
    _head, sep, rest = text.rpartition(")")
    fields = rest.split()
    # rest beginnt bei Feld 3 (state); Feld 22 ist also Index 19.
    if not sep or len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def _uid(status: str) -> int | None:
    for line in status.splitlines():
        if line.startswith("Uid:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1])
    return None


def read_identity(pid: int, root: Path = PROC) -> ProcIdentity | None:
    """Identität von ``pid`` oder None (Prozess weg, kein Zugriff, unlesbar)."""
    base = root / str(int(pid))
    try:
        stat = (base / "stat").read_text(encoding="utf-8", errors="replace")
        status = (base / "status").read_text(encoding="utf-8", errors="replace")
        raw = (base / "cmdline").read_bytes()
        exe = os.readlink(base / "exe")
    except OSError:
        return None
    start = parse_stat_starttime(stat)
    uid = _uid(status)
    if start is None or uid is None:
        return None
    deleted = exe.endswith(_DELETED)
    if deleted:
        exe = exe[: -len(_DELETED)]
    argv = tuple(a.decode("utf-8", "replace") for a in raw.split(b"\0") if a)
    return ProcIdentity(int(pid), start, exe, deleted, uid, argv)


def list_pids(root: Path = PROC) -> list[int]:
    """Alle numerischen Einträge unter ``root`` (nur lesen)."""
    try:
        return sorted(int(p.name) for p in root.iterdir() if p.name.isdigit())
    except OSError:
        return []


def boot_time(root: Path = PROC) -> float | None:
    """Systemstart (Unix-Zeit, ``btime`` aus /proc/stat)."""
    try:
        text = (root / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("btime "):
            try:
                return float(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def clock_ticks() -> int:
    try:
        return int(os.sysconf("SC_CLK_TCK")) or 100
    except (ValueError, OSError, AttributeError):
        return 100


def same_process(a: ProcIdentity, b: ProcIdentity | None) -> bool:
    return (
        b is not None
        and a.pid == b.pid
        and a.starttime == b.starttime
        and a.exe == b.exe
        and a.uid == b.uid
        and a.argv == b.argv
    )


def alive(ident: ProcIdentity, root: Path = PROC) -> bool:
    """Läuft genau dieser Prozess noch (gleiche PID **und** gleiche Identität)?"""
    return same_process(ident, read_identity(ident.pid, root))


def terminate(
    ident: ProcIdentity,
    *,
    root: Path = PROC,
    send: Callable[[int, int], None] | None = None,
) -> None:
    """``SIGTERM`` an genau ``ident.pid``, wenn die frisch gelesene Identität noch übereinstimmt.

    Live (``root`` = /proc, kein ``send``): über ein **pidfd** – erst ``os.pidfd_open``, dann die Identität erneut
    prüfen, dann ``signal.pidfd_send_signal``. Das pidfd hängt am Prozess, nicht an der Nummer; zwischen Prüfung
    und Signal kann die PID also nicht wiederverwendet werden. Ohne pidfd-Unterstützung (älterer Kernel/Python)
    bzw. mit ``send`` (Tests): Prüfung, dann ``os.kill``.

    :class:`ProcessChanged`, wenn die Identität nicht passt (dann wird nichts gesendet). ``ProcessLookupError``
    (gerade beendet) zählt als erledigt. PID ≤ 1 und die eigene PID werden nie angefasst."""
    if ident.pid <= 1 or ident.pid == os.getpid():
        raise ProcessChanged(f"PID {ident.pid} wird nie beendet")
    pidfd_open = getattr(os, "pidfd_open", None)
    pidfd_send = getattr(signal, "pidfd_send_signal", None)
    if send is None and root == PROC and pidfd_open is not None and pidfd_send is not None:
        try:
            fd = pidfd_open(ident.pid)
        except ProcessLookupError:
            return
        except OSError:
            fd = None  # z. B. ENOSYS: unten ohne pidfd
        if fd is not None:
            try:
                if not same_process(ident, read_identity(ident.pid, root)):
                    raise ProcessChanged(f"PID {ident.pid} gehört nicht mehr zum geprüften Prozess")
                with contextlib.suppress(ProcessLookupError):
                    pidfd_send(fd, signal.SIGTERM)
                return
            finally:
                os.close(fd)
    if not same_process(ident, read_identity(ident.pid, root)):
        raise ProcessChanged(f"PID {ident.pid} gehört nicht mehr zum geprüften Prozess")
    try:
        (send or os.kill)(ident.pid, signal.SIGTERM)
    except ProcessLookupError:
        return


def kill_own_child_group(pid: int) -> bool:
    """SIGKILL an die Prozessgruppe ``pid``, aber nur, wenn ``pid`` ihr Anführer ist (pgid == pid) und es nicht die
    eigene Gruppe ist. Nur für den eigenen Kindprozess des GioRunners, solange er noch nicht geerntet ist: Dann ist
    die Nummer nicht neu vergeben. Fall: ``timeout`` legt per ``setpgid`` eine eigene Gruppe an, ein SIGKILL nur an
    ``timeout`` ließ ``parec`` verwaist weiterlaufen. True, wenn das Signal gesendet wurde."""
    if pid <= 1:
        return False
    try:
        if os.getpgid(pid) != pid or pid == os.getpgrp():
            return False
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        return False
    return True
