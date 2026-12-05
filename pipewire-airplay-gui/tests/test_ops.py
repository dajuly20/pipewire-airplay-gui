"""Op, spawn, gather, settle, with_timeout, run_sync mit FakeLoop (ohne gi)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

from pwairplay.errors import OpCancelled, OpTimeout
from pwairplay.system.fake import FakeLoop
from pwairplay.system.ops import Op, gather, run_sync, settle, spawn, with_timeout


def later(loop: FakeLoop, delay: float, value: Any) -> Op[Any]:
    op: Op[Any] = Op()
    loop.call_later(delay, lambda: op.set_result(value))
    return op


def test_op_result_and_callbacks() -> None:
    op: Op[int] = Op()
    seen: list[int] = []
    op.add_done(lambda o: seen.append(o.result()))
    assert not op.done()
    with pytest.raises(RuntimeError):
        op.result()
    op.set_result(3)
    op.set_result(4)  # zweites Setzen wird ignoriert
    assert seen == [3]
    op.add_done(lambda o: seen.append(o.result() * 10))
    assert seen == [3, 30]


def test_op_failed_raises() -> None:
    op: Op[int] = Op.failed(ValueError("x"))
    with pytest.raises(ValueError):
        op.result()


def test_spawn_sequential_and_exception_inside_generator() -> None:
    loop = FakeLoop()

    def flow() -> Generator[Op[Any], Any, int]:
        a = yield later(loop, 1.0, 2)
        try:
            yield Op.failed(KeyError("weg"))
        except KeyError:
            a += 10
        b = yield Op.resolved(5)
        return a + b

    assert run_sync(spawn(flow(), loop), loop, timeout=10) == 17
    assert loop.now() == pytest.approx(1.0)


def test_spawn_propagates_exception() -> None:
    loop = FakeLoop()

    def flow() -> Generator[Op[Any], Any, int]:
        yield Op.resolved(1)
        raise ValueError("kaputt")

    with pytest.raises(ValueError, match="kaputt"):
        run_sync(spawn(flow(), loop), loop, timeout=1)


def test_spawn_rejects_non_op() -> None:
    loop = FakeLoop()

    def flow() -> Generator[Any, Any, int]:
        yield 42
        return 1

    with pytest.raises(TypeError):
        run_sync(spawn(flow(), loop), loop, timeout=1)


def test_gather_parallel_keeps_order() -> None:
    loop = FakeLoop()
    op = gather(later(loop, 3, "a"), later(loop, 1, "b"), Op.resolved("c"))
    assert run_sync(op, loop, timeout=10) == ("a", "b", "c")
    assert loop.now() == pytest.approx(3)  # parallel, nicht 4
    assert run_sync(gather(), loop, timeout=1) == ()


def test_gather_first_error_wins_and_settle_keeps_errors() -> None:
    loop = FakeLoop()
    with pytest.raises(KeyError):
        run_sync(gather(later(loop, 1, 1), Op.failed(KeyError("x"))), loop, timeout=5)
    res = run_sync(gather(settle(Op.failed(KeyError("x"))), settle(Op.resolved(2))), loop, timeout=5)
    assert isinstance(res[0].exception(), KeyError)
    assert res[1].result() == 2


def test_run_sync_timeout_cancels() -> None:
    loop = FakeLoop()
    op = later(loop, 100, "spät")
    cancelled: list[bool] = []
    op.set_cancel_handler(lambda: cancelled.append(True))
    with pytest.raises(OpTimeout):
        run_sync(op, loop, timeout=5)
    assert cancelled == [True]
    assert isinstance(op.exception(), OpCancelled)


def test_with_timeout() -> None:
    loop = FakeLoop()
    slow = with_timeout(later(loop, 10, 1), loop, 2, lambda: TimeoutError("zu langsam"))
    with pytest.raises(TimeoutError):
        run_sync(slow, loop, timeout=50)
    fast = with_timeout(later(loop, 1, 7), loop, 2, lambda: TimeoutError())
    assert run_sync(fast, loop, timeout=50) == 7


def test_fake_loop_detects_deadlock() -> None:
    loop = FakeLoop()
    with pytest.raises(RuntimeError, match="nie fertig"):
        run_sync(Op(), loop, timeout=5)


def test_cancel_spawned_flow_cancels_current_op() -> None:
    loop = FakeLoop()
    inner = later(loop, 10, 1)

    def flow() -> Generator[Op[Any], Any, int]:
        yield inner
        return 1

    op = spawn(flow(), loop)
    loop.iterate(1)  # ersten Schritt ausführen
    op.cancel()
    assert isinstance(op.exception(), OpCancelled)
    assert isinstance(inner.exception(), OpCancelled)


def test_gather_cancels_siblings_on_first_error() -> None:
    loop = FakeLoop()
    cancelled: list[str] = []
    slow: Op[int] = Op()
    slow.set_cancel_handler(lambda: cancelled.append("slow"))
    fast: Op[int] = Op()
    done_ok: Op[int] = Op.resolved(1)
    g = gather(done_ok, fast, slow)
    loop.call_later(0.1, lambda: fast.set_exception(ValueError("kaputt")))
    with pytest.raises(ValueError):
        run_sync(g, loop, timeout=5)
    assert cancelled == ["slow"]
    assert isinstance(slow.exception(), OpCancelled)
    assert done_ok.result() == 1  # fertige Ops bleiben unberührt
