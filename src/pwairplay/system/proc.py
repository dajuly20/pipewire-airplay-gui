"""Lesender Zugriff auf /proc (ohne gi). Nur lesen, nie Signale senden."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class ProcReader(Protocol):
    def cgroup(self, pid: int) -> str | None:
        """Inhalt von /proc/<pid>/cgroup oder None."""
        ...

    def parent(self, pid: int) -> int | None:
        """Elternprozess (PPid) oder None."""
        ...


class LiveProc:
    def __init__(self, root: Path = Path("/proc")) -> None:
        self._root = root

    def cgroup(self, pid: int) -> str | None:
        try:
            return (self._root / str(int(pid)) / "cgroup").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def parent(self, pid: int) -> int | None:
        try:
            text = (self._root / str(int(pid)) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return parse_stat_ppid(text)


def parse_stat_ppid(text: str) -> int | None:
    """PPid aus ``/proc/<pid>/stat`` (Feld 4; der Programmname in Klammern darf Leerzeichen enthalten)."""
    _head, sep, rest = text.rpartition(")")
    fields = rest.split()
    if not sep or len(fields) < 2:
        return None
    try:
        ppid = int(fields[1])
    except ValueError:
        return None
    return ppid if ppid > 0 else None


def ancestors(proc: ProcReader, pid: int, *, limit: int = 32) -> tuple[int, ...]:
    """``pid`` und alle Vorfahren bis vor PID 1 (höchstens ``limit``), nur lesend."""
    out: list[int] = []
    cur: int | None = pid
    while cur is not None and cur > 1 and cur not in out and len(out) < limit:
        out.append(cur)
        cur = proc.parent(cur)
    return tuple(out)


def unit_from_cgroup(text: str | None) -> str | None:
    """systemd-Unit (``….service``) aus einer cgroup-Zeile, z. B. ``raop-music-assistant.service``."""
    if not text:
        return None
    for line in text.splitlines():
        path = line.rsplit(":", 1)[-1]
        for part in reversed(path.split("/")):
            if part.endswith(".service") and not part.startswith("user@"):
                return part
    return None
