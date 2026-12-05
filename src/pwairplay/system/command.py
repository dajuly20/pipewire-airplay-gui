"""Ergebnis externer Befehle, die Runner-Schnittstelle und die Sperre für den Audio-Stapel (ohne gi).

Externe Befehle laufen ausschließlich über einen Runner mit Argumentliste: nie Shell, nie zusammengesetzte
Strings, immer ``LC_ALL=C`` (Review-Befund 5 von setup-airplay.sh, ADR-0001 Abschnitt 3).

:func:`guard_argv` (ADR-0005 Abschnitt 6) läuft in :func:`validate_argv`, also für jeden Runner (GioRunner,
FakeRunner). Sie sperrt alles, was pipewire, pipewire-pulse, wireplumber oder den Session-Manager anhalten,
neu laden oder abschalten würde, und löst :class:`ForbiddenAudioAction` aus, **bevor** ein Prozess startet.
Einzige vorgesehene Ausnahme: ein :class:`AudioRestartPermit`, das nur ``pwairplay/control/emergency.py``
erzeugen darf (Notfall nach ausdrücklicher Rückfrage, Sprint 2; geprüft von ``tests/test_no_audio_restart.py``).
"""

from __future__ import annotations

import fnmatch
import posixpath
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from pwairplay.errors import CommandFailed, ForbiddenAudioAction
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


# ---------------------------------------------------------------- Sperre für den Audio-Stapel (ADR-0005)

#: Geschützte Units (ohne Endung). Gilt auch mit ``.service``/``.socket``, als Instanz (``name@x``) und als Pfad.
PROTECTED_UNIT_BASES: frozenset[str] = frozenset(
    {"pipewire", "pipewire-pulse", "wireplumber", "pipewire-session-manager", "pipewire-media-session"}
)
_PROTECTED_SUFFIXES = ("", ".service", ".socket")

#: systemctl-Verben, die auf geschützte Units erlaubt sind (nur lesend).
SYSTEMCTL_READ_VERBS: frozenset[str] = frozenset(
    {"show", "status", "is-active", "is-enabled", "is-failed", "cat", "list-units", "list-dependencies"}
)

#: Alle übrigen systemctl-Verben (ändern etwas). Steht eines davon neben einer geschützten Unit → gesperrt.
_SYSTEMCTL_CHANGE_VERBS: frozenset[str] = frozenset(
    [
        "start",
        "stop",
        "reload",
        "restart",
        "try-restart",
        "reload-or-restart",
        "try-reload-or-restart",
        "condrestart",
        "condreload",
        "condstop",
        "force-reload",
        "kill",
        "clean",
        "freeze",
        "thaw",
        "set-property",
        "bind",
        "mount-image",
        "service-log-level",
        "service-log-target",
        "reset-failed",
        "enable",
        "disable",
        "reenable",
        "preset",
        "preset-all",
        "mask",
        "unmask",
        "link",
        "revert",
        "add-wants",
        "add-requires",
        "edit",
        "set-default",
        "isolate",
        "exit",
        "daemon-reexec",
        "default",
        "rescue",
        "emergency",
        "halt",
        "poweroff",
        "reboot",
        "kexec",
        "soft-reboot",
        "suspend",
        "hibernate",
        "hybrid-sleep",
        "suspend-then-hibernate",
        "switch-root",
        "set-environment",
        "unset-environment",
        "import-environment",
        "log-level",
        "log-target",
    ]
)

#: systemctl-Verben, die immer gesperrt sind (beenden die Benutzerinstanz oder alles darin).
_SYSTEMCTL_ALWAYS_FORBIDDEN: frozenset[str] = frozenset(
    {
        "exit",
        "isolate",
        "poweroff",
        "reboot",
        "halt",
        "kexec",
        "soft-reboot",
        "switch-root",
        "emergency",
        "rescue",
    }
)

#: Programme, die nie gestartet werden (Signale nur über pwairplay.system.signals, ADR-0005 Abschnitt 5).
_SIGNAL_PROGRAMS: frozenset[str] = frozenset({"kill", "pkill", "killall", "skill"})

#: Unterbefehle, je Programm gesperrt.
_FORBIDDEN_SUBCOMMANDS: Mapping[str, frozenset[str]] = {
    "pactl": frozenset({"exit", "unload-module"}),
    "pw-cli": frozenset({"destroy", "quit", "unload-module"}),
    "loginctl": frozenset(
        {"terminate-user", "kill-user", "terminate-session", "kill-session", "terminate-seat"}
    ),
}

#: systemd-D-Bus-Methoden (Manager und Unit-Objekt), gesperrt für busctl/gdbus/dbus-send.
DBUS_FORBIDDEN_METHODS: frozenset[str] = frozenset(
    {
        "RestartUnit",
        "StopUnit",
        "KillUnit",
        "TryRestartUnit",
        "ReloadOrRestartUnit",
        "ReloadOrTryRestartUnit",
        "RestartUnitWithMode",
        "EnqueueUnitJob",
        "MaskUnitFiles",
        "DisableUnitFiles",
        "DisableUnitFilesWithFlags",
        "DisableUnitFilesWithFlagsAndInstallInfo",
        "Restart",
        "Stop",
        "Kill",
        "TryRestart",
        "ReloadOrRestart",
        "ReloadOrTryRestart",
        "Exit",
    }
)
_DBUS_PROGRAMS: frozenset[str] = frozenset({"busctl", "gdbus", "dbus-send"})

#: Optionen von ``env``, die ein Argument nehmen.
_ENV_ARG_OPTIONS = frozenset({"-u", "--unset", "-C", "--chdir"})


@dataclass(frozen=True, slots=True)
class AudioRestartPermit:
    """Erlaubnis für einen Notfall-Neustart des Audio-Stapels nach ausdrücklicher Rückfrage (Julian, 05.12.).

    Darf **nur** in ``pwairplay/control/emergency.py`` erzeugt werden (Sprint 2; statischer Test in
    ``tests/test_no_audio_restart.py``). Erlaubt ausschließlich ``systemctl --user start|restart|try-restart``
    geschützter Units; alles andere (Abschalten, Maskieren, Signale, D-Bus, ``exit``) bleibt gesperrt.
    """

    reason: str


_PERMITTED_VERBS: frozenset[str] = frozenset({"start", "restart", "try-restart"})


def _basename(token: str) -> str:
    return posixpath.basename(token)


def is_protected_unit(token: str) -> bool:
    """Bezeichnet ``token`` eine geschützte Unit? Auch Pfade, Instanzen (``x@y``) und Muster (``pipe*``)."""
    name = _basename(token)
    if any(ch in name for ch in "*?["):
        return any(
            fnmatch.fnmatchcase(base + suffix, name)
            for base in PROTECTED_UNIT_BASES
            for suffix in _PROTECTED_SUFFIXES
        )
    for suffix in (".service", ".socket"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name.split("@", 1)[0] in PROTECTED_UNIT_BASES


def _positional(args: Iterable[str]) -> list[str]:
    return [a for a in args if a and not a.startswith("-")]


def _strip_env(args: Sequence[str]) -> list[str]:
    """``env [-i] [-u NAME] [VAR=wert …] befehl …`` → ``befehl …``; ``-S "…"`` wird an Leerzeichen geteilt."""
    rest = list(args[1:])
    out: list[str] = []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in _ENV_ARG_OPTIONS:
            i += 2
            continue
        if a in ("-S", "--split-string"):
            out.extend(" ".join(rest[i + 1 :]).split())
            return out
        if a.startswith("--split-string="):
            out.extend(a.split("=", 1)[1].split())
            out.extend(rest[i + 1 :])
            return out
        if a.startswith("-") or ("=" in a and not a.startswith("=")):
            i += 1
            continue
        return rest[i:]
    return out


def _check_systemctl(args: Sequence[str], permit: AudioRestartPermit | None) -> str | None:
    words = _positional(args[1:])
    always = [w for w in words if w in _SYSTEMCTL_ALWAYS_FORBIDDEN]
    if always:
        return f"systemctl {always[0]}"
    units = [w for w in words if is_protected_unit(w)]
    if not units:
        return None
    changes = [w for w in words if w in _SYSTEMCTL_CHANGE_VERBS]
    reads = [w for w in words if w in SYSTEMCTL_READ_VERBS]
    if not changes and reads and words[0] in SYSTEMCTL_READ_VERBS:
        return None
    if permit is not None and changes and set(changes) <= _PERMITTED_VERBS and "--user" in args:
        return None
    verb = changes[0] if changes else (words[0] if words else "?")
    return f"systemctl {verb} {units[0]}"


def _check_one(args: Sequence[str], permit: AudioRestartPermit | None) -> str | None:
    prog = _basename(args[0])
    if prog == "env":
        inner = _strip_env(args)
        return _check_one(inner, permit) if inner else None
    if prog == "systemctl":
        return _check_systemctl(args, permit)
    if prog in _SIGNAL_PROGRAMS:
        return prog
    sub = _FORBIDDEN_SUBCOMMANDS.get(prog)
    if sub is not None:
        hit = [w for w in _positional(args[1:]) if w in sub]
        return f"{prog} {hit[0]}" if hit else None
    if prog in _DBUS_PROGRAMS:
        for a in args[1:]:
            method = a.rsplit(".", 1)[-1]
            if method in DBUS_FORBIDDEN_METHODS:
                return f"{prog} {method}"
    return None


def guard_argv(argv: Sequence[str], *, permit: AudioRestartPermit | None = None) -> None:
    """:class:`ForbiddenAudioAction`, wenn ``argv`` den Audio-Stapel anhalten, neu laden oder beenden könnte.

    Geprüft wird jede Stelle in ``argv``, an der ein bekanntes Programm steht (also auch hinter ``env``,
    ``systemd-run``, ``nice``, ``flatpak-spawn --host`` …), und jedes Argument mit Leerzeichen wird zusätzlich
    als eigene Befehlszeile gelesen (``sh -c "…"``).
    """
    args = list(argv)
    pieces: list[list[str]] = [args]
    pieces += [a.split() for a in args if any(ch.isspace() for ch in a)]
    for piece in pieces:
        for i, token in enumerate(piece):
            if not token:
                continue
            hit = _check_one(piece[i:], permit)
            if hit is not None:
                raise ForbiddenAudioAction(
                    f"gesperrt (ADR-0005, Ton und Mikro dürfen nie wegbrechen): {hit}",
                    argv=" ".join(args),
                    rule=hit,
                )


def validate_argv(argv: Sequence[str], *, permit: AudioRestartPermit | None = None) -> tuple[str, ...]:
    """Argumentliste prüfen: nicht leer, nur Strings, kein einzelner String statt Liste, nichts gegen den
    Audio-Stapel (:func:`guard_argv`)."""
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
    guard_argv(out, permit=permit)
    return out
