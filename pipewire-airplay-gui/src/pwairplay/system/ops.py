"""Kleine Zusagen (Op) und Generator-Abläufe ohne Threads, ohne gi (ADR-0001 Abschnitt 3).

Ein Ablauf ist ein Generator, der Ops liefert und deren Ergebnis zurückbekommt::

    def ablauf(ctx):
        graph = yield ctx.runner.run(["pw-dump"], timeout=5)
        return parse(graph.stdout)

    op = spawn(ablauf(ctx), ctx.loop)
    result = run_sync(op, ctx.loop, timeout=10)     # CLI; im Tray: op.add_done(...)
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Any, Generic, Protocol, TypeVar

from pwairplay.errors import OpCancelled, OpTimeout

T = TypeVar("T")

_UNSET: Any = object()


class Handle(Protocol):
    def cancel(self) -> None: ...


class Loop(Protocol):
    """Ereignis-Loop: GLib im Programm (system/gloop.py), FakeLoop in Tests."""

    def call_soon(self, cb: Callable[[], None]) -> None: ...

    def call_later(self, delay: float, cb: Callable[[], None]) -> Handle: ...

    def iterate(self, deadline: float) -> None:
        """Einen Schritt verarbeiten; höchstens bis ``deadline`` (Wert von ``now()``) blockieren."""
        ...

    def now(self) -> float: ...


class Op(Generic[T]):
    """Zusage auf ein Ergebnis oder eine Ausnahme. Rückrufe laufen genau einmal."""

    __slots__ = ("_value", "_exc", "_callbacks", "_on_cancel")

    def __init__(self) -> None:
        self._value: Any = _UNSET
        self._exc: BaseException | None = None
        self._callbacks: list[Callable[[Op[T]], None]] = []
        self._on_cancel: Callable[[], None] | None = None

    # -- Erzeuger
    @classmethod
    def resolved(cls, value: T) -> Op[T]:
        op: Op[T] = cls()
        op.set_result(value)
        return op

    @classmethod
    def failed(cls, exc: BaseException) -> Op[T]:
        op: Op[T] = cls()
        op.set_exception(exc)
        return op

    def set_result(self, value: T) -> None:
        if self.done():
            return
        self._value = value
        self._fire()

    def set_exception(self, exc: BaseException) -> None:
        if self.done():
            return
        self._exc = exc
        self._fire()

    def set_cancel_handler(self, cb: Callable[[], None]) -> None:
        self._on_cancel = cb

    # -- Verbraucher
    def done(self) -> bool:
        return self._value is not _UNSET or self._exc is not None

    def add_done(self, cb: Callable[[Op[T]], None]) -> None:
        if self.done():
            cb(self)
        else:
            self._callbacks.append(cb)

    def result(self) -> T:
        if self._exc is not None:
            raise self._exc
        if self._value is _UNSET:
            raise RuntimeError("Op ist noch nicht fertig")
        return self._value  # type: ignore[no-any-return]

    def exception(self) -> BaseException | None:
        return self._exc

    def cancel(self) -> None:
        if self.done():
            return
        handler, self._on_cancel = self._on_cancel, None
        if handler is not None:
            handler()
        self.set_exception(OpCancelled())

    def _fire(self) -> None:
        callbacks, self._callbacks = self._callbacks, []
        self._on_cancel = None
        for cb in callbacks:
            cb(self)


def spawn(gen: Generator[Op[Any], Any, T], loop: Loop) -> Op[T]:
    """Generator-Ablauf starten. Der erste Schritt läuft über ``loop.call_soon``."""
    result: Op[T] = Op()
    current: list[Op[Any] | None] = [None]

    def step(send: Any, exc: BaseException | None) -> None:
        if result.done():
            return
        try:
            nxt: Any = gen.throw(exc) if exc is not None else gen.send(send)
        except StopIteration as stop:
            result.set_result(stop.value)
            return
        except BaseException as err:  # noqa: BLE001 - Ausnahme gehört in die Op
            result.set_exception(err)
            return
        if not isinstance(nxt, Op):
            result.set_exception(TypeError(f"Ablauf lieferte {type(nxt).__name__} statt Op"))
            gen.close()
            return
        current[0] = nxt
        nxt.add_done(lambda o: loop.call_soon(lambda: _resume(o)))

    def _resume(o: Op[Any]) -> None:
        exc = o.exception()
        if exc is not None:
            step(None, exc)
        else:
            step(o.result(), None)

    def on_cancel() -> None:
        cur = current[0]
        if cur is not None:
            cur.cancel()
        gen.close()

    result.set_cancel_handler(on_cancel)
    loop.call_soon(lambda: step(None, None))
    return result


def gather(*ops: Op[Any]) -> Op[tuple[Any, ...]]:
    """Alle Ops parallel; erste Ausnahme gewinnt, sonst Tupel der Ergebnisse in Reihenfolge.

    Beim ersten Fehler werden die noch laufenden Geschwister abgebrochen (``cancel``), damit keine
    Kindprozesse oder D-Bus-Browser weiterlaufen, deren Ergebnis niemand mehr abholt. Wer Teilfehler
    behalten will, wickelt die Ops in ``settle``.
    """
    out: Op[tuple[Any, ...]] = Op()
    if not ops:
        out.set_result(())
        return out
    remaining = [len(ops)]

    def done(_: Op[Any]) -> None:
        if out.done():
            return
        exc = _.exception()
        if exc is not None:
            out.set_exception(exc)
            for o in ops:
                if not o.done():
                    o.cancel()
            return
        remaining[0] -= 1
        if remaining[0] == 0:
            out.set_result(tuple(o.result() for o in ops))

    for op in ops:
        op.add_done(done)

    def cancel_all() -> None:
        for o in ops:
            o.cancel()

    out.set_cancel_handler(cancel_all)
    return out


def settle(op: Op[T]) -> Op[Op[T]]:
    """Op, die nie fehlschlägt: liefert die fertige Op selbst (für gather mit Teilfehlern)."""
    out: Op[Op[T]] = Op()
    op.add_done(out.set_result)
    return out


def with_timeout(op: Op[T], loop: Loop, timeout: float, exc: Callable[[], BaseException]) -> Op[T]:
    """Op mit Zeitlimit: nach ``timeout`` Sekunden wird ``op`` abgebrochen und ``exc()`` gesetzt."""
    out: Op[T] = Op()

    def fire() -> None:
        if not out.done():
            out.set_exception(exc())
            op.cancel()

    handle = loop.call_later(timeout, fire)

    def done(o: Op[T]) -> None:
        handle.cancel()
        e = o.exception()
        if e is not None:
            out.set_exception(e)
        else:
            out.set_result(o.result())

    op.add_done(done)
    out.set_cancel_handler(op.cancel)
    return out


def run_sync(op: Op[T], loop: Loop, *, timeout: float) -> T:
    """Loop drehen, bis ``op`` fertig ist (CLI). Zeitlimit → OpTimeout, ``op`` wird abgebrochen."""
    deadline = loop.now() + timeout
    while not op.done():
        if loop.now() >= deadline:
            op.cancel()
            raise OpTimeout(f"Zeitlimit {timeout:g} s überschritten", timeout=timeout)
        loop.iterate(deadline)
    return op.result()
