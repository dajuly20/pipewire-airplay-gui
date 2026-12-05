"""Fehlerarten von pwairplay (ADR-0001 Abschnitt 6).

Jede Ausnahme trägt einen stabilen ``code`` (snake_case) und ``params``; lesbarer Text entsteht erst bei der
Ausgabe über gettext.
"""

from __future__ import annotations

from collections.abc import Mapping


class PwairplayError(Exception):
    code = "error"

    def __init__(self, detail: str = "", **params: object) -> None:
        super().__init__(detail or self.code)
        self.detail = detail
        self.params: Mapping[str, str] = {k: str(v) for k, v in params.items()}


class CommandMissing(PwairplayError):
    code = "command_missing"


class CommandTimeout(PwairplayError):
    code = "command_timeout"


class CommandFailed(PwairplayError):
    code = "command_failed"


class OpTimeout(PwairplayError):
    """Ein Ablauf wurde in run_sync nicht rechtzeitig fertig."""

    code = "op_timeout"


class OpCancelled(PwairplayError):
    code = "op_cancelled"


class AvahiUnavailable(PwairplayError):
    code = "avahi_unavailable"


class PipeWireUnavailable(PwairplayError):
    code = "pipewire_unavailable"


class ConfigInvalid(PwairplayError):
    code = "config_invalid"


class ConfigTooNew(PwairplayError):
    code = "config_too_new"


class LockBusy(PwairplayError):
    code = "lock_busy"


class BusyStreaming(PwairplayError):
    code = "busy_streaming"


class NoMusicAssistantTargets(PwairplayError):
    """``hide --direct``: im Bericht ist kein Ziel über Music Assistant – sonst würde alles ausgeblendet."""

    code = "no_music_assistant"


class DiscoverNotRunning(PwairplayError):
    code = "discover_not_running"


class LegacyActive(PwairplayError):
    code = "legacy_active"


class ForbiddenAudioAction(PwairplayError):
    """Befehl würde pipewire, pipewire-pulse, wireplumber oder den Session-Manager stoppen, neu starten, beenden
    oder abschalten (ADR-0005 Abschnitt 6). Wird vor dem Start des Prozesses ausgelöst."""

    code = "forbidden_audio_action"


class UnexpectedCommand(PwairplayError):
    """Nur in Tests: FakeRunner kennt den Befehl nicht."""

    code = "unexpected_command"
