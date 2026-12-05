"""airplayctl: --version, Hilfe, status (Text/JSON) und Exit-Codes nach ADR-0001 Abschnitt 9."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import pwairplay
from pwairplay.cli import build_parser, cmd_status, dump_json, exit_code, format_status, main, safe_text
from pwairplay.config import ConfigIssue
from pwairplay.system.context import SystemContext
from support.fixture_ctx import SYNTHETIC, fixture_ctx


def run_status(*argv: str, ctx: SystemContext | None = None) -> tuple[int, str, str]:
    args = build_parser().parse_args(["status", *argv])
    out, err = io.StringIO(), io.StringIO()
    c = ctx or fixture_ctx()
    rc = cmd_status(args, out, err, make_ctx=lambda: c)
    return rc, out.getvalue(), err.getvalue()


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"airplayctl {pwairplay.__version__}"


def test_without_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "status" in capsys.readouterr().err


def test_status_json_exit_0() -> None:
    rc, out, _ = run_status("--json")
    assert rc == 0
    data = json.loads(out)
    assert data["schema_version"] == 1
    assert len(data["targets"]) == 7
    assert "Küche" in out  # ensure_ascii=False


def test_status_text_german() -> None:
    rc, out, _ = run_status()
    assert rc == 0
    assert out.startswith("AirPlay-Ziele: 7")
    assert "Küche  [bereit]   id=kueche" in out
    assert "verworfen: 172.17.0.1 – eigene Adresse dieses Rechners" in out
    assert "verworfen: fe80::2483:29ca:123c:88e4 – link-lokal (fe80)" in out
    assert "Adresse 192.168.188.197 (repariert" in out
    assert "raop-discover im Haupt-PipeWire, raop-music-assistant.service" in out
    assert "Hinweise" in out


def test_status_text_streaming_program_and_volume() -> None:
    rc, out, _ = run_status(ctx=fixture_ctx(pw_dump=SYNTHETIC / "pw-dump-streaming.json"))
    assert rc == 0
    assert "[streamt]" in out and "Programm: Google Chrome – Playback (running)" in out
    assert "Lautstärke 30 % (roh 0.03, 0.03)" in out and "Standardausgang" in out
    assert "[Pause]" in out and "[Fehler]" in out


def test_exit_3_when_pipewire_unavailable() -> None:
    ctx = fixture_ctx()
    ctx.runner.add(("pw-dump",), "", returncode=1)  # type: ignore[attr-defined]
    rc, out, _ = run_status("--json", ctx=ctx)
    assert rc == 3
    assert json.loads(out)["issues"][0]["code"] == "pipewire_unavailable"  # JSON trotzdem


def test_exit_5_when_avahi_unavailable() -> None:
    rc, out, _ = run_status("--json", ctx=fixture_ctx(avahi_unavailable=True))
    assert rc == 5
    assert json.loads(out)["targets"] == []


def test_exit_code_order() -> None:
    from pwairplay.config import Config
    from pwairplay.state import Snapshot, report_from_snapshot
    from pwairplay.system.fake import FIXED_NOW

    def rep(*codes: str) -> int:
        issues = tuple(ConfigIssue(c, "", "", "error", {}) for c in codes)
        return exit_code(report_from_snapshot(Snapshot(FIXED_NOW, "h", config_issues=issues), Config()))

    assert rep() == 0
    assert rep("config_invalid") == 78
    assert rep("config_invalid", "avahi_unavailable") == 5
    assert rep("config_invalid", "avahi_unavailable", "pipewire_unavailable") == 3
    assert rep("config_not_loaded") == 0


def test_missing_gi_is_reported() -> None:
    args = build_parser().parse_args(["status"])
    err = io.StringIO()

    def no_gi() -> SystemContext:
        raise ImportError("No module named 'gi'")

    assert cmd_status(args, io.StringIO(), err, make_ctx=no_gi) == 1
    assert "python3-gi" in err.getvalue()


def test_format_status_without_targets() -> None:
    from pwairplay.config import Config
    from pwairplay.state import Snapshot, report_from_snapshot
    from pwairplay.system.fake import FIXED_NOW

    text = format_status(report_from_snapshot(Snapshot(FIXED_NOW, "h"), Config()))
    assert text == "AirPlay-Ziele: 0  (PipeWire ?, 16:30:00, nur lesend)\n"


def test_module_call(src_env: dict[str, str]) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pwairplay.cli", "--version"],
        capture_output=True,
        text=True,
        env=src_env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("airplayctl ")


def test_console_script() -> None:
    """Nur wenn installiert (pip install -e): das Skript neben dem Interpreter aufrufen."""
    script = Path(sys.executable).parent / "airplayctl"
    exe = str(script) if script.exists() else shutil.which("airplayctl")
    if exe is None:
        pytest.skip("airplayctl nicht installiert")
    proc = subprocess.run(
        [exe, "--version"], capture_output=True, text=True, timeout=30, check=False, env=dict(os.environ)
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"airplayctl {pwairplay.__version__}"


# ---------------------------------------------------------------- Review S1-5: Steuerzeichen, Exit-Codes


EVIL = ["\x1b[2J", "a\nb", "\u202e", "x\x85y"]


def _evil_report() -> object:
    from pwairplay.config import Config
    from pwairplay.discovery import group
    from pwairplay.model import RaopAnnouncement
    from pwairplay.state import Snapshot, report_from_snapshot
    from pwairplay.system.fake import FIXED_NOW

    anns = [
        RaopAnnouncement("wlp", "IPv4", f"AA{i}@{name}", f"h{i}.local", "192.168.188.9", 6000 + i)
        for i, name in enumerate(EVIL)
    ]
    return report_from_snapshot(Snapshot(FIXED_NOW, "h", services=tuple(group(anns, {}))), Config())


def test_safe_text() -> None:
    assert safe_text("\x1b[2J") == "\\u001b[2J"
    assert safe_text("a\nb") == "a\\u000ab"
    assert safe_text("\u202eabc") == "\\u202eabc"
    assert safe_text("Küche | Music Assistant 🎵") == "Küche | Music Assistant 🎵"
    assert safe_text("\U000e0001") == "\\U000e0001"  # Cf außerhalb der BMP


def test_text_output_masks_control_characters() -> None:
    text = format_status(_evil_report())  # type: ignore[arg-type]
    assert "\x1b" not in text and "\u202e" not in text and "\x85" not in text
    assert "\\u001b[2J" in text and "a\\u000ab" in text and "\\u202e" in text and "x\\u0085y" in text
    assert not any(line.startswith("b") for line in text.splitlines())  # kein eingeschleuster Umbruch


def test_issue_messages_masked() -> None:
    from pwairplay.config import Config
    from pwairplay.state import Snapshot, report_from_snapshot
    from pwairplay.state.graph import parse_graph
    from pwairplay.system.fake import FIXED_NOW

    node = {
        "id": 50,
        "type": "PipeWire:Interface:Node",
        "info": {
            "state": "suspended",
            "props": {"node.name": "raop_sink.x\x1b[2J.1.2.3.4.7000", "media.class": "Audio/Sink"},
        },
    }
    rep = report_from_snapshot(Snapshot(FIXED_NOW, "h", graph=parse_graph([node])), Config())
    assert rep.issues[0].code == "unmapped_output"
    text = format_status(rep)
    assert "\x1b" not in text and "raop_sink.x\\u001b[2J" in text


def test_json_masks_c1_and_roundtrips() -> None:
    from pwairplay.state import to_json

    data = to_json(_evil_report())  # type: ignore[arg-type]
    buf = io.StringIO()
    dump_json(data, buf)
    raw = buf.getvalue()
    assert not any(0x80 <= ord(c) <= 0x9F for c in raw)
    assert not any(ord(c) < 0x20 and c != "\n" for c in raw)
    assert "x\\u0085y" in raw
    assert json.loads(raw) == data
    assert "Küche" in json.dumps({"n": "Küche"}, ensure_ascii=False)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0.4", "61", "-1", "abc"])
def test_timeout_rejected(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["status", "--timeout", value])
    assert exc.value.code == 2
    assert "--timeout" in capsys.readouterr().err


@pytest.mark.parametrize(("value", "expected"), [("0.5", 0.5), ("60", 60.0), ("6", 6.0)])
def test_timeout_accepted(value: str, expected: float) -> None:
    assert build_parser().parse_args(["status", "--timeout", value]).timeout == expected


def test_pwairplay_error_one_line_exit_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import pwairplay.cli as cli
    from pwairplay.errors import OpTimeout

    def boom(*_a: object, **_k: object) -> int:
        raise OpTimeout("Zeitlimit 31 s überschritten\x1b[2J", timeout=31)

    monkeypatch.setattr(cli, "cmd_status", boom)
    assert main(["status"]) == 1
    err = capsys.readouterr().err
    assert err == "airplayctl: Zeitlimit 31 s überschritten\\u001b[2J\n"
    assert "Traceback" not in err


def test_config_invalid_exit_78() -> None:
    from pwairplay.config import Config
    from pwairplay.state import Snapshot, report_from_snapshot
    from pwairplay.system.fake import FIXED_NOW

    issues = (ConfigIssue("config_invalid", "rules", "config.yaml", "error", {"detail": "x"}),)
    rep = report_from_snapshot(Snapshot(FIXED_NOW, "h", config_issues=issues), Config())
    assert exit_code(rep) == 78


# ---------------------------------------------------------------- Nach-Review S1-8


@pytest.mark.parametrize(("value", "expected"), [("0,5", 0.5), (" 2,25 ", 2.25), ("60,0", 60.0)])
def test_timeout_accepts_comma(value: str, expected: float) -> None:
    assert build_parser().parse_args(["status", "--timeout", value]).timeout == expected


def test_timeout_comma_out_of_range(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["status", "--timeout", "0,4"])
    assert "0,5 bis 60" in capsys.readouterr().err


def test_safe_text_masks_line_and_paragraph_separators() -> None:
    assert safe_text("a\u2028b\u2029c") == "a\\u2028b\\u2029c"
    buf = io.StringIO()
    dump_json({"n": "a\u2028b"}, buf)
    assert "\u2028" not in buf.getvalue() and json.loads(buf.getvalue()) == {"n": "a\u2028b"}


@pytest.mark.parametrize(("exc", "code"), [(BrokenPipeError(), 1), (KeyboardInterrupt(), 130)])
def test_broken_pipe_and_interrupt(
    exc: BaseException, code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import pwairplay.cli as cli

    def boom(*_a: object, **_k: object) -> int:
        raise exc

    monkeypatch.setattr(cli, "cmd_status", boom)
    monkeypatch.setattr(cli, "_silence_stdout", lambda: None)  # echtes stdout von pytest nicht umbiegen
    assert main(["status"]) == code
    assert "Traceback" not in capsys.readouterr().err


def test_broken_pipe_real_process(src_env: dict[str, str]) -> None:
    """``airplayctl --help | head -c1``-Fall: geschlossene Pipe → kein Traceback auf stderr."""
    code = (
        "import sys, pwairplay.cli as c\n"
        "def big(*a, **k):\n"
        "    for _ in range(100000): sys.stdout.write('x' * 100 + '\\n')\n"
        "    sys.stdout.flush(); return 0\n"
        "c.cmd_status = big\n"
        "sys.exit(c.main(['status']))\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=src_env
    )
    assert proc.stdout is not None and proc.stderr is not None
    proc.stdout.read(10)
    proc.stdout.close()
    err = proc.stderr.read().decode()
    assert proc.wait(timeout=30) == 1
    assert "Traceback" not in err and "BrokenPipe" not in err
