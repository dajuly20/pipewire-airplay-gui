"""Ergebnis externer Befehle, die Runner-Schnittstelle und die Sperre für den Audio-Stapel (ohne gi).

Externe Befehle laufen ausschließlich über einen Runner mit Argumentliste: nie Shell, nie zusammengesetzte
Strings, immer ``LC_ALL=C`` (Review-Befund 5 von setup-airplay.sh, ADR-0001 Abschnitt 3).

:func:`guard_argv` (ADR-0005 Abschnitt 6) läuft in :func:`validate_argv`, also für jeden Runner (GioRunner,
FakeRunner). Sie sperrt alles, was pipewire, pipewire-pulse, wireplumber oder den Session-Manager anhalten,
neu laden oder abschalten würde, und löst :class:`ForbiddenAudioAction` aus, **bevor** ein Prozess startet.
Einzige vorgesehene Ausnahme: ein :class:`AudioRestartPermit`, das nur ``pwairplay/control/emergency.py``
erzeugen darf (Knopf nach ausdrücklicher Rückfrage, Julian 06.12.; geprüft von ``tests/test_no_audio_restart.py``).
Der Runner nimmt ihn wie einen Grant entgegen (``grant=``); :func:`validate_argv` reicht ihn als Permit weiter.
"""

from __future__ import annotations

import fnmatch
import posixpath
import re
import shlex
from collections.abc import Mapping, Sequence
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
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        env: Mapping[str, str] | None = None,
        grant: Grant | None = None,
    ) -> Op[CommandResult]: ...


# ---------------------------------------------------------------- Sperre für den Audio-Stapel (ADR-0005)

#: Geschützte Units (ohne Endung). Gilt auch mit ``.service``/``.socket``, als Instanz (``name@x``) und als Pfad.
PROTECTED_UNIT_BASES: frozenset[str] = frozenset(
    {"pipewire", "pipewire-pulse", "wireplumber", "pipewire-session-manager", "pipewire-media-session"}
)
_PROTECTED_SUFFIXES = ("", ".service", ".socket")

#: systemctl-Verben, die nur lesen (bzw. bei ``daemon-reload`` nur Unit-Dateien neu einlesen). Erlaubt auf
#: jede Unit, auch geschützte.
SYSTEMCTL_READ_VERBS: frozenset[str] = frozenset(
    {
        "show",
        "status",
        "is-active",
        "is-enabled",
        "is-failed",
        "cat",
        "list-units",
        "list-dependencies",
        "list-unit-files",
        "list-sockets",
        "list-timers",
        "list-jobs",
        "list-paths",
        "get-default",
        "is-system-running",
        "show-environment",
        "daemon-reload",
    }
)

#: systemctl-Verben, die Units ändern (starten, anhalten, schalten, bearbeiten). Erlaubt nur, wenn **jede**
#: genannte Unit auf der Positivliste steht (:func:`is_allowed_unit`); ohne Unit (alle bzw. die ganze
#: Benutzerinstanz) immer gesperrt.
_SYSTEMCTL_UNIT_CHANGE_VERBS: frozenset[str] = frozenset(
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
        "reset-failed",
        "enable",
        "disable",
        "reenable",
        "preset",
        "mask",
        "unmask",
        "revert",
        "edit",
    ]
)

#: Alle übrigen bekannten Schreib-Verben (für die Mehrdeutigkeitsprüfung bei lesenden Aufrufen). Sie sind
#: immer gesperrt, weil sie keine (oder nicht nur) Units nehmen oder die ganze Benutzerinstanz betreffen.
_SYSTEMCTL_OTHER_CHANGE_VERBS: frozenset[str] = frozenset(
    [
        "isolate",
        "exit",
        "daemon-reexec",
        "bind",
        "mount-image",
        "service-log-level",
        "service-log-target",
        "preset-all",
        "link",
        "add-wants",
        "add-requires",
        "set-default",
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
        "sleep",
        "switch-root",
        "set-environment",
        "unset-environment",
        "import-environment",
        "log-level",
        "log-target",
        "enqueue-marked-jobs",
    ]
)
_SYSTEMCTL_CHANGE_VERBS = _SYSTEMCTL_UNIT_CHANGE_VERBS | _SYSTEMCTL_OTHER_CHANGE_VERBS

#: systemctl-Optionen mit Wert (als eigenes Argument oder angehängt), damit ``-p MainPID show`` richtig
#: gelesen wird. ``-j`` gibt es bei systemctl nicht, wird aber vorsichtshalber wie ``--job-mode`` behandelt.
_SYSTEMCTL_SHORT_WITH_VALUE = frozenset("ptMHnosjPC")
_SYSTEMCTL_LONG_WITH_VALUE: frozenset[str] = frozenset(
    {
        "--property",
        "--type",
        "--machine",
        "--host",
        "--lines",
        "--state",
        "--output",
        "--signal",
        "--kill-whom",
        "--kill-value",
        "--job-mode",
        "--root",
        "--image",
        "--image-policy",
        "--what",
        "--timestamp",
        "--message",
        "--preset-mode",
        "--boot-loader-entry",
        "--boot-loader-menu",
        "--reboot-argument",
        "--when",
        "--drop-in",
        "--check-inhibitors",
        "--legend",
        "--capsule",
    }
)
#: Erlaubte ``--job-mode``-Werte für Schreib-Verben (``isolate``, ``flush``, ``triggering``,
#: ``restart-dependencies`` … greifen auf fremde Units durch).
_SYSTEMCTL_JOB_MODES_OK = frozenset({"replace", "fail"})

#: Positivliste: eigene Units dieses Programms und die Altdienst-Unit aus setup-airplay.sh.
#: ``airplay-discover.service`` ist der Name aus Konzept 8 (``OWN_UNITS`` in services/uninstall.py).
_OWN_UNIT_RE = re.compile(
    r"^(?:pipewire-airplay-gui(?:-[a-z0-9][a-z0-9_.-]*)?|airplay-discover)\.(?:service|socket)$"
)
ALLOWED_LEGACY_UNITS: frozenset[str] = frozenset({"raop-music-assistant.service"})

#: Einzige Units, die ein :class:`AudioRestartPermit` (wieder) anlaufen lassen darf, jeweils allein.
_PERMIT_UNITS: frozenset[str] = frozenset(
    {"pipewire.service", "pipewire-pulse.service", "wireplumber.service"}
)
_PERMITTED_VERBS: frozenset[str] = frozenset({"start", "restart", "try-restart"})
_PERMIT_OPTIONS: frozenset[str] = frozenset({"--user", "--no-block", "-q", "--quiet", "--no-ask-password"})

#: Programme, die nie gestartet werden (Signale nur über pwairplay.system.signals, ADR-0005 Abschnitt 5).
_SIGNAL_PROGRAMS: frozenset[str] = frozenset({"kill", "pkill", "killall", "killall5", "skill", "snice"})

#: Unterbefehle, je Programm gesperrt (pw-cli auch in Kurzform: d = destroy, um = unload-module, q = quit).
_FORBIDDEN_SUBCOMMANDS: Mapping[str, frozenset[str]] = {
    "pactl": frozenset({"exit", "unload-module", "suspend-sink", "suspend-source", "set-card-profile"}),
    "pw-cli": frozenset({"destroy", "d", "quit", "q", "unload-module", "um"}),
    "loginctl": frozenset(
        {"terminate-user", "kill-user", "terminate-session", "kill-session", "terminate-seat"}
    ),
}

#: systemd-D-Bus-Methoden (Manager und Unit-Objekt), gesperrt für alle D-Bus-Programme, egal welches Ziel.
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
#: Der systemd-Dienst auf dem Bus. Außerhalb dieses Moduls darf der Name nirgends vorkommen (statischer Test).
SYSTEMD_BUS_NAME = "org.freedesktop.systemd1"
_SYSTEMD_BUS_PATH = "/org/freedesktop/systemd1"
_DBUS_PROGRAMS: frozenset[str] = frozenset(
    {"busctl", "gdbus", "dbus-send", "qdbus", "qdbus6", "qdbus-qt5", "qdbus-qt6"}
)
#: Lesende Zugriffe auf systemd über D-Bus (alles andere mit dem systemd-Ziel ist gesperrt).
_BUSCTL_READ_VERBS = frozenset({"get-property", "introspect", "tree", "status"})
_GDBUS_READ_VERBS = frozenset({"introspect"})
_DBUS_SEND_READ_METHODS = frozenset({"org.freedesktop.DBus.Properties.Get"})
_BUSCTL_SHORT_WITH_VALUE = frozenset("HMC")
_BUSCTL_LONG_WITH_VALUE = frozenset(
    {
        "--address",
        "--host",
        "--machine",
        "--capsule",
        "--match",
        "--size",
        "--timeout",
        "--json",
        "--destination",
    }
)

#: Shells und Interpreter: führen beliebigen Text aus, den guard_argv nicht prüfen kann. Nie als Programm.
_INTERPRETER_RE = re.compile(
    r"^(?:sh|bash|rbash|dash|zsh|fish|ksh|mksh|pdksh|csh|tcsh|yash|busybox|toybox"
    r"|python[0-9.]*|pypy[0-9.]*|perl[0-9.]*|ruby[0-9.]*|node|nodejs|deno|bun|lua[0-9.]*|luajit"
    r"|php[0-9.]*|tclsh[0-9.]*|expect|awk|gawk|mawk|nawk|osascript|pwsh)$"
)
#: Programme, die ein anderes Programm starten. Was dahinter steht, wird wie ein eigener Befehl geprüft.
_WRAPPER_PROGRAMS: frozenset[str] = frozenset(
    {
        "env",
        "nice",
        "ionice",
        "nohup",
        "setsid",
        "timeout",
        "stdbuf",
        "xargs",
        "sudo",
        "doas",
        "pkexec",
        "run0",
        "su",
        "systemd-run",
        "flatpak-spawn",
        "chrt",
        "taskset",
        "unshare",
        "nsenter",
        "setpriv",
        "runuser",
        "script",
        "watch",
        "time",
        "systemd-inhibit",
        "dbus-launch",
        "dbus-run-session",
    }
)

#: Optionen von ``env``, die ein Argument nehmen (kurz ohne ``-``).
_ENV_SHORT_WITH_VALUE = frozenset("uC")
_ENV_LONG_WITH_VALUE = frozenset({"--unset", "--chdir"})


@dataclass(frozen=True, slots=True)
class AudioRestartPermit:
    """Erlaubnis für einen Notfall-Neustart des Audio-Stapels nach ausdrücklicher Rückfrage (Julian, 05.12.).

    Darf **nur** in ``pwairplay/control/emergency.py`` erzeugt werden (statischer Test in
    ``tests/test_no_audio_restart.py``). Erlaubt ausschließlich ``systemctl --user start|restart|try-restart``
    mit **einer bis drei verschiedenen** Units aus ``_PERMIT_UNITS`` (exakt ``<name>.service``), ohne
    ``--job-mode``; alles andere (Abschalten, Maskieren, Signale, D-Bus, ``exit``, fremde Units) bleibt gesperrt.
    """

    reason: str


@dataclass(frozen=True, slots=True)
class RaopUnloadGrant:
    """Erlaubnis, **genau diese** RAOP-Module zu entladen (``airplayctl uninstall``, ADR-0006).

    ``pw_modules``: IDs von Modul-Objekten im Haupt-PipeWire (``pw-cli destroy <id>``), ``pulse_modules``:
    Modul-Indizes in pipewire-pulse (``pactl unload-module <index>``). Erzeugt nur
    ``pwairplay/services/uninstall.py``, nachdem es unmittelbar vorher geprüft hat, dass die ID ein Modul mit
    RAOP-Namen ist (statischer Test in ``tests/test_no_audio_restart.py``). Alles andere bleibt gesperrt:
    andere IDs, Core/Client/Node-Objekte, ``pw-cli quit``, ``pactl exit`` …. Ein Modul zu entladen ist kein
    Neustart: pipewire, pipewire-pulse und WirePlumber laufen weiter.
    """

    pw_modules: frozenset[int] = frozenset()
    pulse_modules: frozenset[int] = frozenset()
    #: IDs von RAOP-Ausgängen (Node ``raop_sink.*``, Audio/Sink) des Haupt-PipeWire (``pw-cli destroy <id>``).
    #: Module sind für Clients in PipeWire 1.0.5 nicht zerstörbar (Rechte r--m-), ihre Nodes schon (rwxm-).
    pw_nodes: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class OwnNodeDestroyGrant:
    """Erlaubnis, **genau einen** Ausgang ``airplay.<id>`` des **eigenen** Suchdienstes zu zerstören
    (``pw-cli destroy <node-id>``, S2-16: Ausblenden ohne Neustart, ADR-0005 Nachtrag S2-16).

    Erzeugt nur ``pwairplay/services/hide_now.py``, nachdem es unmittelbar vorher geprüft hat: Node mit
    ``node.name == airplay.<ausgeblendete id>``, Audio/Sink, Client-PID == MainPID von
    ``pipewire-airplay-gui-discover.service``, Rechte w+x (statischer Test in ``tests/test_no_audio_restart.py``).
    Erlaubt nur ``pw-cli destroy|d <genau diese ID>``; keine Module, kein pactl, nichts im Haupt-Daemon.
    """

    pw_node: int
    node_name: str


@dataclass(frozen=True, slots=True)
class LegacyNodeDestroyGrant:
    """Erlaubnis, **genau einen** Ausgang ``raop_sink.*`` der **alten Einrichtung** im Haupt-PipeWire zu zerstören,
    der zu einem ausgeblendeten Ziel gehört (S2-17b, ADR-0006 Nachtrag S2-17b).

    Erzeugt nur ``pwairplay/services/hide_now.py`` nach frischer Prüfung: Node ``raop_sink.*``, Audio/Sink, Client =
    Haupt-Daemon (``core.daemon``), Ziel ausgeblendet. Erlaubt nur ``pw-cli destroy|d <genau diese ID>``; keine
    Module, kein pactl, keine eigenen oder fremden anderen Nodes."""

    pw_node: int
    node_name: str


@dataclass(frozen=True, slots=True)
class OwnSinkSuspendGrant:
    """Erlaubnis, **genau einen** eigenen Ausgang ``airplay.<id>`` zu suspendieren (``pactl suspend-sink <name> 1``,
    S3-1, ADR-0005 Nachtrag S3-1).

    Zweck: raop-sink (PipeWire 1.0.5) schickt nur beim Suspendieren ein RTSP ``TEARDOWN``, nicht beim Beenden des
    Prozesses. Vor einem Neustart des eigenen Suchdienstes (und für „Neu verbinden“) wird deshalb jeder eigene,
    nicht suspendierte Ausgang suspendiert; beim nächsten Abspielen baut raop-sink eine neue Sitzung auf.

    Erzeugt nur ``pwairplay/services/routing.py``, nachdem es unmittelbar vorher geprüft hat: Node mit diesem
    ``node.name``, Audio/Sink, Client-PID == MainPID des eigenen Suchdienstes (statischer Test). Erlaubt nur
    ``pactl suspend-sink <genau dieser Name> 1``; nie ``0``, nie ``@DEFAULT_SINK@``, nie Indizes, nie fremde Sinks.
    """

    node_name: str


@dataclass(frozen=True, slots=True)
class MicLevelGrant:
    """Erlaubnis, den Pegel **genau einer** ALSA-Eingangsquelle zu messen (``airplayctl repair``, 0.1.2).

    Erzeugt nur ``pwairplay/services/repair.py`` (statischer Test). Erlaubt nur::

        parec -d <source> --raw --format=s16le --channels=1 --rate=16000 --latency-msec=50 <path>

    mit ``source`` = ``alsa_input.*`` (kein ``.monitor``) und ``path`` = genau die eigene Datei
    ``…/pipewire-airplay-gui/mic-<n>-<pid>.raw``. Die Datei wird sofort nach dem Auswerten gelöscht, nur der
    Spitzenpegel bleibt (nie Ton speichern)."""

    source: str
    path: str


@dataclass(frozen=True, slots=True)
class CardProfileGrant:
    """Erlaubnis, das Profil **genau einer** Karte auf ``off`` und zurück auf das gemerkte Profil zu stellen
    (``pactl set-card-profile <card> off|<profile>``, ``airplayctl repair``, 0.1.2).

    Erzeugt nur ``pwairplay/services/repair.py``, nachdem eine Quelle dieser Karte nachweislich keine Samples
    oder nur digitale Null geliefert hat (statischer Test). Andere Karten, andere Profile: gesperrt."""

    card: str
    profiles: frozenset[str]


#: Ein Grant für ``Runner.run``: Module/Nodes bei uninstall (ADR-0006), ein eigener Ausgang (S2-16), ein
#: Ausgang der alten Einrichtung zu einem ausgeblendeten Ziel (S2-17b), Mikro-Pegel/Kartenprofil bei repair
#: (0.1.2) oder – nur aus control/emergency.py – der Notfall-Neustart des Audio-Stapels.
Grant = (
    RaopUnloadGrant
    | OwnNodeDestroyGrant
    | LegacyNodeDestroyGrant
    | MicLevelGrant
    | CardProfileGrant
    | OwnSinkSuspendGrant
    | AudioRestartPermit
)


#: Aufnahme-Programme. ``parec`` nur in genau der Form der Pegelmessung (S2-16, ``services.busy.level_argv``);
#: alles andere, was aufnehmen kann, ist ganz gesperrt (nie das Mikrofon, nie ein freies Ausgabeziel).
_RECORD_FORBIDDEN = frozenset({"pacat", "parecord", "pw-cat", "pw-record", "pw-midirecord"})
_LEVEL_FILE_RE = re.compile(r"^/(?:[^/\x00]+/)*pipewire-airplay-gui/level-[0-9]{1,10}-[0-9]{1,10}\.raw$")
_LEVEL_DEVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@+-]{0,200}\.monitor$")
_MIC_FILE_RE = re.compile(r"^/(?:[^/\x00]+/)*pipewire-airplay-gui/mic-[0-9]{1,10}-[0-9]{1,10}\.raw$")
_MIC_DEVICE_RE = re.compile(r"^alsa_input\.[A-Za-z0-9._:@+-]{1,200}$")


def _check_parec_mic(args: Sequence[str], grant: MicLevelGrant) -> str | None:
    """``parec`` mit :class:`MicLevelGrant`: genau die Form aus ``services.repair.mic_argv``."""
    a = list(args[1:])
    want = ["-d", grant.source, "--raw", "--format=s16le", "--channels=1", "--rate=16000",
            "--latency-msec=50", grant.path]  # fmt: skip
    path = grant.path
    if (
        a != want
        or not _MIC_DEVICE_RE.match(grant.source)
        or grant.source.endswith(".monitor")
        or not _MIC_FILE_RE.match(path)
        or "/../" in path
        or "/./" in path
    ):
        return "parec nur in der Form der Mikro-Pegelmessung (genau diese Quelle, eigene Datei)"
    return None


def _check_parec(args: Sequence[str], grant: Grant | None = None) -> str | None:
    """``parec`` nur exakt so (Positivliste, keine gebündelten/abgekürzten/zusätzlichen Argumente)::

    parec -d <ausgang>.monitor --raw --format=s16le --channels=1|2 --rate=<8000..48000>
          [--latency-msec=<1..1000>] /…/pipewire-airplay-gui/level-<n>-<pid>.raw
    """
    if isinstance(grant, MicLevelGrant):
        return _check_parec_mic(args, grant)
    a = list(args[1:])
    bad = "parec nur in der Form der Pegelmessung (Monitor eines Ausgangs, eigene Datei)"
    if len(a) not in (7, 8) or a[0] != "-d" or not _LEVEL_DEVICE_RE.match(a[1]):
        return bad
    if a[2] != "--raw" or a[3] != "--format=s16le" or a[4] not in ("--channels=1", "--channels=2"):
        return bad
    rate = a[5].removeprefix("--rate=")
    if not a[5].startswith("--rate=") or not rate.isdigit() or not 8000 <= int(rate) <= 48000:
        return bad
    if len(a) == 8:
        lat = a[6].removeprefix("--latency-msec=")
        if not a[6].startswith("--latency-msec=") or not lat.isdigit() or not 1 <= int(lat) <= 1000:
            return bad
    path = a[-1]
    if not _LEVEL_FILE_RE.match(path) or "/../" in path or "/./" in path:
        return bad
    return None


#: Name eines eigenen Ausgangs (``airplay.<ziel-id>``, Ziel-IDs nach ADR-0001) für :class:`OwnSinkSuspendGrant`.
_OWN_SINK_RE = re.compile(r"airplay\.[a-z0-9][a-z0-9-]{0,47}")


def _granted(args: Sequence[str], prog: str, grant: Grant | None) -> bool:
    if isinstance(grant, CardProfileGrant):
        return (
            prog == "pactl"
            and len(args) == 4
            and args[1] == "set-card-profile"
            and args[2] == grant.card
            and args[3] in grant.profiles
            and not args[3].startswith("-")
        )
    if isinstance(grant, OwnSinkSuspendGrant):
        return (
            prog == "pactl"
            and len(args) == 4
            and args[1] == "suspend-sink"
            and args[2] == grant.node_name
            and _OWN_SINK_RE.fullmatch(grant.node_name) is not None
            and args[3] == "1"
        )
    if isinstance(grant, (MicLevelGrant, AudioRestartPermit)):
        return False
    if grant is None or len(args) != 3 or not args[2].isdigit() or int(args[2]) <= 0:
        return False
    if isinstance(grant, (OwnNodeDestroyGrant, LegacyNodeDestroyGrant)):
        prefix = "airplay." if isinstance(grant, OwnNodeDestroyGrant) else "raop_sink."
        return (
            prog == "pw-cli"
            and args[1] in ("destroy", "d")
            and int(args[2]) == grant.pw_node
            and grant.node_name.startswith(prefix)
        )
    if prog == "pw-cli" and args[1] in ("destroy", "d"):
        return int(args[2]) in grant.pw_modules or int(args[2]) in grant.pw_nodes
    if prog == "pactl" and args[1] == "unload-module":
        return int(args[2]) in grant.pulse_modules
    return False


#: systemd-run: nur diese Optionen (genaue Schreibweise, keine Abkürzungen, keine gebündelten Kurzoptionen).
_SYSTEMD_RUN_FLAGS = frozenset({"--user", "-q", "--quiet", "-G", "--collect"})
_SYSTEMD_RUN_WITH_VALUE = frozenset({"-E", "--setenv", "--description", "--unit", "-u"})


def _check_systemd_run(args: Sequence[str]) -> str | None:
    """Positivliste für ``systemd-run`` (sonst Hintertür: ``-p Conflicts=pipewire.service``, ``--scope`` …).

    Erlaubt: ``--user``, ``-q``/``--quiet``, ``-G``/``--collect``, ``-E``/``--setenv``, ``--description``,
    ``--unit``/``-u`` nur mit einer Unit der Positivliste (:func:`is_allowed_unit`). Danach der Befehl, der
    selbst wieder geprüft wird. Alles andere (``-p``/``--property``, ``--scope``, ``--slice``, ``--on-*``,
    ``--service-type``, ``--wait`` …) ist gesperrt.
    """
    rest = list(args[1:])
    i = 0
    user = False
    while i < len(rest):
        a = rest[i]
        if a == "--":
            i += 1
            break
        if not a.startswith("-") or a == "-":
            break
        name, eq, value = a.partition("=") if a.startswith("--") else (a, "", "")
        if a in _SYSTEMD_RUN_FLAGS:
            user = user or a == "--user"
            i += 1
            continue
        if name in _SYSTEMD_RUN_WITH_VALUE:
            if not eq:
                if i + 1 >= len(rest):
                    return f"systemd-run {name} (ohne Wert)"
                value = rest[i + 1]
                i += 2
            else:
                i += 1
            if name in ("--unit", "-u") and not is_allowed_unit(value):
                return f"systemd-run --unit={value}"
            continue
        return f"systemd-run {name}"
    if not user:
        return "systemd-run ohne --user"
    if i >= len(rest):
        return "systemd-run ohne Befehl"
    return None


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


def is_allowed_unit(token: str) -> bool:
    """Steht ``token`` auf der Positivliste für ändernde systemctl-Verben?

    Nur eigene Units (``pipewire-airplay-gui-*.service``/``.socket``, ``airplay-discover.service``) und der
    Altdienst ``raop-music-assistant.service``; ohne Endung zählt ``.service`` (wie bei systemctl). Keine
    Pfade, Muster, Instanzen, ``*.slice``/``*.target`` und erst recht keine geschützten Units.
    """
    if not token or "/" in token or any(ch in token for ch in "*?[]@\\") or is_protected_unit(token):
        return False
    name = token if "." in token else token + ".service"
    return name in ALLOWED_LEGACY_UNITS or bool(_OWN_UNIT_RE.match(name))


def _parse_options(
    args: Sequence[str], short_with_value: frozenset[str], long_with_value: frozenset[str]
) -> tuple[list[tuple[str, str]], list[str]]:
    """getopt-artig: ``([(option, wert)], [positionale Argumente])``; Optionen dürfen überall stehen.

    Kurzoptionen dürfen gebündelt sein (``-qp MainPID``, ``-pMainPID``), lange Optionen mit ``=`` oder mit
    dem Wert als nächstem Argument. Nach ``--`` ist alles positional.
    """
    opts: list[tuple[str, str]] = []
    pos: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            pos.extend(args[i:])
            break
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if not eq and name in long_with_value and i < len(args):
                val = args[i]
                i += 1
            opts.append((name, val))
            continue
        if a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], start=1):
                if ch in short_with_value:
                    val = a[k + 1 :]
                    if not val and i < len(args):
                        val = args[i]
                        i += 1
                    opts.append(("-" + ch, val))
                    break
                opts.append(("-" + ch, ""))
            continue
        pos.append(a)
    return opts, pos


def _split_env_string(value: str) -> list[str]:
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def _strip_env(args: Sequence[str]) -> list[str]:
    """``env [-i] [-u NAME] [VAR=wert …] befehl …`` → ``befehl …``.

    ``-S``/``--split-string`` (auch angehängt: ``-S"…"``, ``-iS…``, ``--split-string=…``) wird wie von env
    an Leerzeichen geteilt und gilt als Präfix des restlichen Befehls.
    """
    rest = list(args[1:])
    i = 0
    while i < len(rest):
        a = rest[i]
        i += 1
        if a == "--":
            break
        if a in ("-S", "--split-string"):
            return _split_env_string(" ".join(rest[i : i + 1])) + rest[i + 1 :]
        if a.startswith("--split-string="):
            return _split_env_string(a.split("=", 1)[1]) + rest[i:]
        if a.startswith("--"):
            if a in _ENV_LONG_WITH_VALUE:
                i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], start=1):
                if ch == "S":
                    tail = a[k + 1 :]
                    if tail:
                        return _split_env_string(tail) + rest[i:]
                    return _split_env_string(" ".join(rest[i : i + 1])) + rest[i + 1 :]
                if ch in _ENV_SHORT_WITH_VALUE:
                    if not a[k + 1 :]:
                        i += 1
                    break
            continue
        if "=" in a and not a.startswith("="):
            continue
        return rest[i - 1 :]
    return rest[i:]


def _check_systemctl(args: Sequence[str], permit: AudioRestartPermit | None) -> str | None:
    opts, pos = _parse_options(args[1:], _SYSTEMCTL_SHORT_WITH_VALUE, _SYSTEMCTL_LONG_WITH_VALUE)
    job_modes = [v for o, v in opts if o in ("--job-mode", "-j")]
    if "isolate" in job_modes:
        return "systemctl --job-mode=isolate"
    verb = pos[0] if pos else ""
    rest = pos[1:]
    if verb in SYSTEMCTL_READ_VERBS:
        # Mehrdeutig (z. B. verrutschte Argumente): ein Schreib-Verb hinter dem Lese-Verb wird nicht geraten.
        odd = [w for w in rest if w in _SYSTEMCTL_CHANGE_VERBS]
        return f"systemctl {verb} … {odd[0]}" if odd else None
    # R-10: Ändernde Aufrufe nur für die eigene Benutzerinstanz. ``--global`` (alle Benutzer, macht nur das
    # Systempaket mit root) und ``--system`` sind aus dem Programm heraus gesperrt.
    scope = [o for o, _v in opts if o in ("--global", "--system")]
    if scope:
        return f"systemctl {scope[0]} {verb or '(ohne Verb)'}"
    if (
        permit is not None
        and verb in _PERMITTED_VERBS
        and 1 <= len(rest) <= len(_PERMIT_UNITS)
        and len(set(rest)) == len(rest)
        and all(u in _PERMIT_UNITS for u in rest)
        and ("--user", "") in opts
        and not job_modes
        and all(o in _PERMIT_OPTIONS for o, _v in opts)
    ):
        return None
    if verb not in _SYSTEMCTL_UNIT_CHANGE_VERBS:
        return f"systemctl {verb or '(ohne Verb)'}"
    bad_modes = [m for m in job_modes if m not in _SYSTEMCTL_JOB_MODES_OK]
    if bad_modes:
        return f"systemctl {verb} --job-mode={bad_modes[0]}"
    units = rest[:1] if verb == "set-property" else rest
    if not units:
        return f"systemctl {verb} (ohne Unit)"
    bad = [u for u in units if not is_allowed_unit(u)]
    if bad:
        return f"systemctl {verb} {bad[0]}"
    return None


def _check_dbus(prog: str, args: Sequence[str]) -> str | None:
    for a in args[1:]:
        method = a.rsplit(".", 1)[-1]
        if method in DBUS_FORBIDDEN_METHODS:
            return f"{prog} {method}"
    if not any(SYSTEMD_BUS_NAME in a or _SYSTEMD_BUS_PATH in a for a in args[1:]):
        return None
    if prog == "busctl":
        _o, pos = _parse_options(args[1:], _BUSCTL_SHORT_WITH_VALUE, _BUSCTL_LONG_WITH_VALUE)
        ok = bool(pos) and pos[0] in _BUSCTL_READ_VERBS
    elif prog == "gdbus":
        _o, pos = _parse_options(args[1:], frozenset(), frozenset())
        ok = bool(pos) and pos[0] in _GDBUS_READ_VERBS
    elif prog == "dbus-send":
        _o, pos = _parse_options(args[1:], frozenset(), frozenset())
        ok = len(pos) >= 2 and pos[1] in _DBUS_SEND_READ_METHODS
    else:
        ok = False
    return None if ok else f"{prog} {SYSTEMD_BUS_NAME}"


def _check_one(
    args: Sequence[str], permit: AudioRestartPermit | None, grant: Grant | None = None
) -> str | None:
    prog = _basename(args[0])
    if prog == "env":
        inner = _strip_env(args)
        return _check_one(inner, permit) if inner else None
    if prog == "systemd-run":
        return _check_systemd_run(args)
    if prog == "systemctl":
        return _check_systemctl(args, permit)
    if prog in _SIGNAL_PROGRAMS:
        return prog
    if prog == "fuser":
        _o, _p = _parse_options(args[1:], frozenset("n"), frozenset({"--namespace"}))
        return "fuser -k" if any(o in ("-k", "--kill") for o, _v in _o) else None
    if prog in _RECORD_FORBIDDEN:
        return f"{prog} (Aufnahme gesperrt; Pegel nur über parec vom Monitor)"
    if prog == "parec":
        return _check_parec(args, grant)
    if prog == "pw-metadata":
        _o, _p = _parse_options(args[1:], frozenset("rn"), frozenset({"--remote", "--name"}))
        return "pw-metadata -d" if any(o in ("-d", "--delete") for o, _v in _o) else None
    sub = _FORBIDDEN_SUBCOMMANDS.get(prog)
    if sub is not None and _granted(args, prog, grant):
        return None
    if sub is not None:
        hit = [w for w in args[1:] if w and not w.startswith("-") and w in sub]
        return f"{prog} {hit[0]}" if hit else None
    if prog in _DBUS_PROGRAMS:
        return _check_dbus(prog, args)
    return None


def _interpreter_hit(piece: Sequence[str]) -> str | None:
    """Shell/Interpreter als Programm (vorn oder irgendwo hinter einem Starter wie env, nice, sudo …)."""
    behind_wrapper = False
    for i, token in enumerate(piece):
        name = _basename(token)
        if (i == 0 or behind_wrapper) and _INTERPRETER_RE.match(name):
            return name
        if name in _WRAPPER_PROGRAMS:
            behind_wrapper = True
    return None


def _pieces(argv: Sequence[str]) -> list[list[str]]:
    """Alle Befehlszeilen, die in ``argv`` stecken: argv selbst, jedes Argument mit Leerzeichen
    (``sh -c "…"``) und jeder Rest hinter ``env`` (``-S``/``--split-string``)."""
    args = list(argv)
    pieces: list[list[str]] = [args]
    pieces += [_split_env_string(a) for a in args if any(ch.isspace() for ch in a)]
    k = 0
    while k < len(pieces) and k < 64:
        piece = pieces[k]
        for i, token in enumerate(piece):
            if _basename(token) == "env":
                inner = _strip_env(piece[i:])
                if inner and inner not in pieces:
                    pieces.append(inner)
        k += 1
    return pieces


def guard_argv(
    argv: Sequence[str],
    *,
    permit: AudioRestartPermit | None = None,
    grant: Grant | None = None,
) -> None:
    """:class:`ForbiddenAudioAction`, wenn ``argv`` den Audio-Stapel anhalten, neu laden oder beenden könnte.

    Geprüft wird jede Stelle in ``argv``, an der ein bekanntes Programm steht (also auch hinter ``env``,
    ``systemd-run``, ``nice``, ``flatpak-spawn --host`` …), und jedes Argument mit Leerzeichen wird zusätzlich
    als eigene Befehlszeile gelesen (``sh -c "…"``). Shells und Interpreter sind als Programm ganz gesperrt.
    systemctl ändert nur Units der Positivliste (:func:`is_allowed_unit`).
    """
    args = list(argv)
    for piece in _pieces(args):
        hit = _interpreter_hit(piece)
        for i, token in enumerate(piece):
            if hit is not None:
                break
            if token:
                hit = _check_one(piece[i:], permit, grant)
        if hit is not None:
            raise ForbiddenAudioAction(
                f"gesperrt (ADR-0005, Ton und Mikro dürfen nie wegbrechen): {hit}",
                argv=" ".join(args),
                rule=hit,
            )


def validate_argv(
    argv: Sequence[str],
    *,
    permit: AudioRestartPermit | None = None,
    grant: Grant | None = None,
) -> tuple[str, ...]:
    """Argumentliste prüfen: nicht leer, nur Strings, kein einzelner String statt Liste, nichts gegen den
    Audio-Stapel (:func:`guard_argv`). Ein :class:`AudioRestartPermit` als ``grant`` gilt als Permit."""
    if isinstance(grant, AudioRestartPermit):
        permit, grant = grant, None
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
    guard_argv(out, permit=permit, grant=grant)
    return out
