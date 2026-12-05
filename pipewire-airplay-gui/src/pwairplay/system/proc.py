"""Lesender Zugriff auf /proc (ohne gi). Nur lesen, nie Signale senden."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol


class ProcReader(Protocol):
    def cgroup(self, pid: int) -> str | None:
        """Inhalt von /proc/<pid>/cgroup oder None."""
        ...


class LiveProc:
    def __init__(self, root: Path = Path("/proc")) -> None:
        self._root = root

    def cgroup(self, pid: int) -> str | None:
        try:
            return (self._root / str(int(pid)) / "cgroup").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None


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
