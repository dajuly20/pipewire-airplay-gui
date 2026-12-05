"""GLib-Loop als ``Loop`` (ADR-0001 Abschnitt 3). Nur GLib, keine Threads."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402


class _SourceHandle:
    __slots__ = ("_source",)

    def __init__(self, source: Any) -> None:
        self._source = source

    def cancel(self) -> None:
        if self._source is not None and not self._source.is_destroyed():
            self._source.destroy()
        self._source = None


class GLibLoop:
    """Loop über einen GLib.MainContext.

    ``GLibLoop.private()`` (CLI): eigener Kontext, wird als Thread-Standard gesetzt, damit Gio-Rückrufe
    (Subprocess, D-Bus) dort ankommen; ``run_sync`` dreht ihn. ``GLibLoop.default()`` (Tray): Hauptkontext.
    """

    def __init__(self, context: Any, *, pushed: bool) -> None:
        self.context = context
        self._pushed = pushed

    @classmethod
    def private(cls) -> GLibLoop:
        ctx = GLib.MainContext.new()
        ctx.push_thread_default()
        return cls(ctx, pushed=True)

    @classmethod
    def default(cls) -> GLibLoop:
        return cls(GLib.MainContext.default(), pushed=False)

    def close(self) -> None:
        if self._pushed:
            self.context.pop_thread_default()
            self._pushed = False

    def now(self) -> float:
        return float(GLib.get_monotonic_time()) / 1_000_000.0

    @staticmethod
    def _once(cb: Callable[[], None]) -> Callable[..., bool]:
        def run(*_args: object) -> bool:
            cb()
            return False  # GLib.SOURCE_REMOVE

        return run

    def call_soon(self, cb: Callable[[], None]) -> None:
        src = GLib.idle_source_new()
        src.set_callback(self._once(cb))
        src.attach(self.context)

    def call_later(self, delay: float, cb: Callable[[], None]) -> _SourceHandle:
        src = GLib.timeout_source_new(max(0, int(delay * 1000)))
        src.set_callback(self._once(cb))
        src.attach(self.context)
        return _SourceHandle(src)

    def iterate(self, deadline: float) -> None:
        # Weckt spätestens zur Frist auf, damit run_sync das Zeitlimit prüfen kann.
        wake = self.call_later(max(0.0, deadline - self.now()), lambda: None)
        try:
            self.context.iteration(True)
        finally:
            wake.cancel()
