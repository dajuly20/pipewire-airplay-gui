"""Ergebnis externer Befehle und die Runner-Schnittstelle (ohne gi).

Externe Befehle laufen ausschließlich über einen Runner mit Argumentliste: nie Shell, nie zusammengesetzte
Strings, immer ``LC_ALL=C`` (Review-Befund 5 von setup-airplay.sh, ADR-0001 Abschnitt 3).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from pwairplay.errors import CommandFailed
from pwairplay.system.ops import Op

#: Feste Umgebung für alle Befehle (Ausgaben parsebar, keine Übersetzungen).
BASE_ENV: Mapping[str, str] = {"LC_ALL": "C"}


@dataclass(frozen=True, slots=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def check(self) -> CommandResult:
        """CommandFailed bei Rückgabewert ≠ 0, sonst self."""
        if self.returncode != 0:
            raise CommandFailed(
                self.stderr.strip()[:500],
                argv=" ".join(self.argv),
                returncode=self.returncode,
            )
        return self


class Runner(Protocol):
    def run(
        self, argv: Sequence[str], *, timeout: float, env: Mapping[str, str] | None = None
    ) -> Op[CommandResult]: ...


def validate_argv(argv: Sequence[str]) -> tuple[str, ...]:
    """Argumentliste prüfen: nicht leer, nur Strings, kein einzelner String statt Liste."""
    if isinstance(argv, (str, bytes)):
        raise TypeError("argv muss eine Liste sein, kein String (keine Shell-Befehle)")
    out = tuple(argv)
    if not out:
        raise ValueError("argv ist leer")
    for a in out:
        if not isinstance(a, str):
            raise TypeError(f"argv enthält {type(a).__name__} statt str")
        if "\x00" in a:
            raise ValueError("argv enthält NUL")
    return out
