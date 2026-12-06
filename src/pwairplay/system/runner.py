"""GioRunner: externe Befehle über Gio.Subprocess, asynchron im GLib-Loop (ADR-0001 Abschnitt 3).

Nie Shell, nie String-Befehle, immer ``LC_ALL=C``. Zeitlimit und Abbruch beenden **nur den eigenen** Kindprozess,
und zwar samt seiner eigenen Prozessgruppe, falls er eine anlegt.

Live 06.12. (Julian-Bug): ``timeout -s INT 5 parec …`` legt per ``setpgid`` eine eigene Prozessgruppe an. Ein
``force_exit`` (SIGKILL) traf nur ``timeout``. ``parec`` lief verwaist weiter (Eltern-PID 1) und blieb als Aufnahme
am Mikro hängen, 15 Stück nach fünf ``repair``-Läufen. Deshalb geht das Signal an die ganze Gruppe, aber nur, wenn
der eigene Kindprozess ihr Anführer ist (pgid == pid) und es nicht die Gruppe dieses Programms ist.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping, Sequence
from typing import Any

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from pwairplay.errors import CommandFailed, CommandMissing, CommandTimeout  # noqa: E402
from pwairplay.system.command import BASE_ENV, CommandResult, Grant, validate_argv  # noqa: E402
from pwairplay.system.ops import Loop, Op  # noqa: E402
from pwairplay.system.signals import kill_own_child_group  # noqa: E402


def _decode(data: Any) -> str:
    if data is None:
        return ""
    raw = data.get_data() if hasattr(data, "get_data") else data
    return bytes(raw or b"").decode("utf-8", errors="replace")


def kill_own_child(proc: Any) -> None:
    """Eigenen Kindprozess sofort beenden, samt der Prozessgruppe, die er selbst angelegt hat.

    Solange Gio den Prozess nicht geerntet hat, liefert ``get_identifier`` seine PID (danach None), und die Nummer
    ist nicht neu vergeben. Gio erntet im eigenen Worker-Thread; das Restfenster zwischen Abfrage und Signal
    bräuchte eine PID-Wiederverwendung in Mikrosekunden durch einen neuen Gruppenanführer und ist vernachlässigbar."""
    ident = proc.get_identifier() if hasattr(proc, "get_identifier") else None
    if ident:
        with contextlib.suppress(ValueError):
            kill_own_child_group(int(ident))
    proc.force_exit()


class GioRunner:
    def __init__(self, loop: Loop) -> None:
        self._loop = loop

    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        env: Mapping[str, str] | None = None,
        grant: Grant | None = None,
    ) -> Op[CommandResult]:
        # Nur uninstall (RaopUnloadGrant, ADR-0006) und hide_now (OwnNodeDestroyGrant, S2-16) reichen einen Grant durch.
        args = validate_argv(argv) if grant is None else validate_argv(argv, grant=grant)
        op: Op[CommandResult] = Op()
        launcher = Gio.SubprocessLauncher.new(
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE  # stdin = /dev/null
        )
        for key, value in {**(env or {}), **BASE_ENV}.items():
            launcher.setenv(key, value, True)
        start = self._loop.now()
        try:
            proc = launcher.spawnv(list(args))
        except GLib.Error as err:  # meist ENOENT (Programm fehlt), sonst nicht startbar
            return Op.failed(CommandMissing(err.message, command=args[0]))

        cancellable = Gio.Cancellable.new()
        timed_out = [False]

        def on_timeout() -> None:
            timed_out[0] = True
            kill_own_child(proc)  # nur dieser eigene Kindprozess (samt eigener Gruppe, z. B. timeout → parec)
            cancellable.cancel()

        handle = self._loop.call_later(timeout, on_timeout)

        def done(p: Any, res: Any) -> None:
            handle.cancel()
            if timed_out[0]:
                op.set_exception(CommandTimeout(" ".join(args), timeout=timeout, command=args[0]))
                return
            try:
                _ok, out, err = p.communicate_finish(res)
            except GLib.Error as e:
                # Kein Zeitlimit (das ist oben behandelt): Lese-/Pipe-Fehler oder Abbruch von außen.
                op.set_exception(CommandFailed(e.message, command=args[0]))
                return
            op.set_result(
                CommandResult(
                    argv=args,
                    returncode=p.get_exit_status() if p.get_if_exited() else -1,
                    stdout=_decode(out),
                    stderr=_decode(err),
                    duration_s=self._loop.now() - start,
                )
            )

        proc.communicate_async(None, cancellable, done)

        def cancel() -> None:
            handle.cancel()
            kill_own_child(proc)
            cancellable.cancel()

        op.set_cancel_handler(cancel)
        return op
