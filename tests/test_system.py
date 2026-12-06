"""Systemadapter: CommandResult, argv-Prüfung, FakeRunner, Pfade, cgroup, pw-dump, ip; GioRunner (mit gi)."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import signal
from pathlib import Path

import pytest

from pwairplay.errors import (
    CommandFailed,
    CommandMissing,
    CommandTimeout,
    PipeWireUnavailable,
    UnexpectedCommand,
)
from pwairplay.system import net, pipewire
from pwairplay.system.command import CommandResult, validate_argv
from pwairplay.system.fake import FakeRunner
from pwairplay.system.ops import OpCancelled, run_sync
from pwairplay.system.paths import Paths
from pwairplay.system.proc import LiveProc, unit_from_cgroup
from support.fixture_ctx import fixture_ctx

HAS_GI = importlib.util.find_spec("gi") is not None


def test_validate_argv_rejects_strings_and_empty() -> None:
    with pytest.raises(TypeError):
        validate_argv("pw-dump | jq")
    with pytest.raises(ValueError):
        validate_argv([])
    with pytest.raises(TypeError):
        validate_argv(["ip", 4])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        validate_argv(["a\x00b"])
    assert validate_argv(["ip", "-j", "route"]) == ("ip", "-j", "route")


def test_command_result_check() -> None:
    ok = CommandResult(("true",), 0, "", "")
    assert ok.check() is ok and ok.ok
    with pytest.raises(CommandFailed) as exc:
        CommandResult(("false",), 1, "", "nope").check()
    assert exc.value.params["returncode"] == "1"


def test_fake_runner_unknown_command() -> None:
    ctx = fixture_ctx()
    op = ctx.runner.run(["rm", "-rf", "/"], timeout=1)
    with pytest.raises(UnexpectedCommand):
        op.result()


def test_route_get_argv_validates_ip() -> None:
    assert net.route_get_argv("192.168.188.77") == ("ip", "-j", "-4", "route", "get", "192.168.188.77")
    assert net.route_get_argv("fe80::1%wlp147s0") == ("ip", "-j", "-6", "route", "get", "fe80::1")
    with pytest.raises(ValueError):
        net.route_get_argv("1.2.3.4; reboot")


def test_paths_from_env() -> None:
    p = Paths.from_env({"HOME": "/h", "XDG_STATE_HOME": "/s", "XDG_RUNTIME_DIR": "/run/user/1000"})
    assert p.config_file == Path("/h/.config/pipewire-airplay-gui/config.yaml")
    assert p.discover_conf == Path("/s/pipewire-airplay-gui/discover.conf")
    assert p.runtime_dir == Path("/run/user/1000/pipewire-airplay-gui")
    assert Paths.from_env({"HOME": "/h"}).runtime_dir is None


def test_paths_reject_relative_xdg() -> None:
    """K-3: relative XDG_*-Werte sind ungültig (XDG-Spezifikation) und werden verworfen."""
    p = Paths.from_env(
        {"HOME": "/h", "XDG_CONFIG_HOME": "cfg", "XDG_STATE_HOME": "./s", "XDG_RUNTIME_DIR": "run/user/1000"}
    )
    assert p.config_dir == Path("/h/.config/pipewire-airplay-gui")
    assert p.state_dir == Path("/h/.local/state/pipewire-airplay-gui")
    assert p.runtime_dir is None
    assert Paths.from_env({"HOME": "/h", "XDG_CONFIG_HOME": ""}).config_dir == Path(
        "/h/.config/pipewire-airplay-gui"
    )


def test_safe_text_masks_lone_surrogates() -> None:
    from pwairplay.cli import safe_text

    assert safe_text("a\udcffb") == "a\\udcffb"
    safe_text("a\udcffb").encode("utf-8")


def test_unit_from_cgroup() -> None:
    assert (
        unit_from_cgroup(
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/raop-music-assistant.service\n"
        )
        == "raop-music-assistant.service"
    )
    assert unit_from_cgroup("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-x.scope") is None
    assert unit_from_cgroup(None) is None


def test_live_proc_missing_pid(tmp_path: Path) -> None:
    (tmp_path / "42").mkdir()
    (tmp_path / "42" / "cgroup").write_text("0::/a/b.service\n")
    proc = LiveProc(tmp_path)
    assert proc.cgroup(42) == "0::/a/b.service\n"
    assert proc.cgroup(43) is None


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (CommandMissing("pw-dump"), "command_missing"),
        (CommandTimeout("pw-dump"), "command_timeout"),
        (CommandResult(("pw-dump",), 1, "", "connect failed"), "returncode"),
        (CommandResult(("pw-dump",), 0, "kein json", ""), "json"),
        (CommandResult(("pw-dump",), 0, "[]", ""), "empty"),
    ],
)
def test_pw_dump_errors(response: object, reason: str) -> None:
    ctx = fixture_ctx()
    runner = FakeRunner()
    if isinstance(response, BaseException):
        runner.add_error(("pw-dump",), response)
    else:
        assert isinstance(response, CommandResult)
        runner.add(("pw-dump",), response.stdout, returncode=response.returncode, stderr=response.stderr)
    ctx.runner = runner
    with pytest.raises(PipeWireUnavailable) as exc:
        run_sync(pipewire.dump(ctx), ctx.loop, timeout=5)
    assert exc.value.params["reason"] == reason


def test_net_tolerates_missing_ip_command() -> None:
    ctx = fixture_ctx()
    runner = FakeRunner()
    runner.add_error(net.IP_ADDR, CommandMissing("ip"))
    runner.add(net.IP_ROUTE, "kaputt")
    runner.add_error(net.route_get_argv("192.168.188.77"), CommandTimeout("ip"))
    ctx.runner = runner
    assert run_sync(net.read_addr_route(ctx), ctx.loop, timeout=5) == ([], [])
    assert run_sync(net.route_get(ctx, "192.168.188.77"), ctx.loop, timeout=5) is None


def test_fixture_runner_uses_only_argv_lists() -> None:
    ctx = fixture_ctx()
    run_sync(pipewire.dump(ctx), ctx.loop, timeout=5)
    assert isinstance(ctx.runner, FakeRunner)
    assert ctx.runner.calls == [("pw-dump",)]
    assert json.loads(ctx.runner.responses[("pw-dump",)].stdout)  # type: ignore[union-attr]


# ---------------------------------------------------------------- GioRunner (echtes Gio, kurze Befehle)

gi_only = pytest.mark.skipif(not HAS_GI, reason="python3-gi fehlt")


@gi_only
def test_gio_runner_echo_and_lc_all() -> None:
    from pwairplay.system.gloop import GLibLoop
    from pwairplay.system.runner import GioRunner

    loop = GLibLoop.private()
    try:
        runner = GioRunner(loop)
        env = shutil.which("env")
        assert env
        res = run_sync(
            runner.run([env], timeout=5, env={"LC_ALL": "de_DE.UTF-8", "X_TEST": "ä"}), loop, timeout=10
        )
        assert res.returncode == 0
        assert "LC_ALL=C" in res.stdout.splitlines()  # LC_ALL=C gewinnt immer
        assert "X_TEST=ä" in res.stdout.splitlines()
        # Keine Shell (guard_argv sperrt Interpreter, P-3b): Fehler und stderr über ein echtes Programm.
        res = run_sync(runner.run(["ls", "/nonexistent-pwairplay-xyz"], timeout=5), loop, timeout=10)
        assert res.returncode == 2 and "nonexistent-pwairplay-xyz" in res.stderr
    finally:
        loop.close()


@gi_only
def test_gio_runner_missing_and_timeout() -> None:
    from pwairplay.system.gloop import GLibLoop
    from pwairplay.system.runner import GioRunner

    loop = GLibLoop.private()
    try:
        runner = GioRunner(loop)
        with pytest.raises(CommandMissing):
            run_sync(runner.run(["/nonexistent/pwairplay-xyz"], timeout=1), loop, timeout=5)
        sleep = shutil.which("sleep")
        assert sleep
        with pytest.raises(CommandTimeout):
            run_sync(runner.run([sleep, "5"], timeout=0.2), loop, timeout=5)
    finally:
        loop.close()


@gi_only
def test_gio_runner_glib_error_without_timeout_is_command_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review S1-5: Lese-/Pipe-Fehler ohne Zeitlimit → CommandFailed, nicht CommandTimeout."""
    from gi.repository import Gio, GLib

    from pwairplay.system import runner as runner_mod
    from pwairplay.system.fake import FakeLoop

    class FakeProc:
        def communicate_async(self, _input: object, _cancellable: object, cb: object) -> None:
            cb(self, None)  # type: ignore[operator]

        def communicate_finish(self, _res: object) -> None:
            raise GLib.Error.new_literal(Gio.io_error_quark(), "Broken pipe", Gio.IOErrorEnum.BROKEN_PIPE)

        def force_exit(self) -> None:
            pass

    class FakeLauncher:
        @staticmethod
        def new(_flags: object) -> FakeLauncher:
            return FakeLauncher()

        def setenv(self, *_a: object) -> None:
            pass

        def spawnv(self, _argv: object) -> FakeProc:
            return FakeProc()

    monkeypatch.setattr(runner_mod.Gio, "SubprocessLauncher", FakeLauncher)
    loop = FakeLoop()
    op = runner_mod.GioRunner(loop).run(["pw-dump"], timeout=5)
    with pytest.raises(CommandFailed) as exc:
        run_sync(op, loop, timeout=10)
    assert "Broken pipe" in str(exc.value)


def _procs_with_arg(marker: str) -> list[int]:
    """PIDs aller Prozesse, deren Kommandozeile ``marker`` als eigenes Argument enthält (nur lesen)."""
    found = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            args = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if marker.encode() in args:
            found.append(int(d.name))
    return found


def _wait_gone(marker: str, seconds: float = 3.0) -> list[int]:
    import time

    end = time.monotonic() + seconds
    left = _procs_with_arg(marker)
    while left and time.monotonic() < end:
        time.sleep(0.05)
        left = _procs_with_arg(marker)
    return left


@gi_only
@pytest.mark.skipif(shutil.which("timeout") is None, reason="timeout fehlt")
@pytest.mark.parametrize("how", ["timeout", "cancel"])
def test_gio_runner_kills_grandchild_of_timeout(how: str) -> None:
    """Julian-Bug 06.12.: Abbruch einer Messung ``timeout … parec`` ließ parec verwaist am Mikro hängen.
    Zeitlimit und Op.cancel müssen auch den Enkel in der Prozessgruppe von ``timeout`` beenden."""
    from pwairplay.system.gloop import GLibLoop
    from pwairplay.system.runner import GioRunner

    marker = f"{300 + os.getpid() % 1000}.{len(how)}7"  # eindeutige Dauer als Erkennungszeichen
    loop = GLibLoop.private()
    try:
        runner = GioRunner(loop)
        if how == "timeout":
            with pytest.raises(CommandTimeout):
                run_sync(
                    runner.run(["timeout", "-s", "INT", "60", "sleep", marker], timeout=0.5), loop, timeout=5
                )
        else:
            op = runner.run(["timeout", "-s", "INT", "60", "sleep", marker], timeout=30)
            loop.call_later(0.5, op.cancel)
            with pytest.raises(OpCancelled):
                run_sync(op, loop, timeout=5)
        assert _wait_gone(marker) == []
    finally:
        for pid in _procs_with_arg(
            marker
        ):  # Aufräumen, falls der Test rot ist (nur die eigenen Testprozesse)
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        loop.close()
