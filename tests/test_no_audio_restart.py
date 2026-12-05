"""ADR-0005 Abschnitt 6 (P-3): Kein Codepfad stoppt, startet neu, beendet oder schaltet den Audio-Stapel ab.

Geschützt: pipewire, pipewire-pulse, wireplumber, pipewire-session-manager (Service und Socket). Ton und Mikro
dürfen nie wegbrechen (Julian, 05.12.).

1. AST über ``src/**/*.py``: kein Aufruf/keine Liste/kein Tupel mit Schreib-Verb **und** geschützter Unit
   (Modulkonstanten wie früher ``AUDIO_UNITS`` werden aufgelöst).
2. Textsuche über ``src/``, ``data/``, ``packaging/``: Schreib-Verb in der Nähe von pipewire/wireplumber nur in
   Kommentaren/Docstrings mit ``# erlaubt: ADR-0005``.
3. systemd-D-Bus-Methoden (RestartUnit …) nur in ``system/command.py`` (Sperrliste).
4. ``os.kill``/``os.killpg``/``signal.pthread_kill``/``os.system``/``os.exec*``/``os.spawn*`` nur in
   ``system/signals.py`` (darf noch fehlen), ``subprocess`` nirgends; Prozesse nur über den Runner.
5. Unit-Vorlagen: kein ``Also=``, kein ``PartOf=``/``Requisite=`` auf geschützte Units.
6. ``guard_argv``: Tabelle verbotener und erlaubter Befehle.

Einzige Ausnahme (Julian, Notfall nach ausdrücklicher Rückfrage, Sprint 2): ``src/pwairplay/control/emergency.py``
darf 1–3 verletzen und als einzige Datei ein ``AudioRestartPermit`` erzeugen. Sonst gibt es keine Ausnahmeliste.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path

import pytest

from pwairplay.errors import ForbiddenAudioAction, PwairplayError
from pwairplay.system.command import AudioRestartPermit, guard_argv, is_protected_unit, validate_argv
from pwairplay.system.fake import FakeRunner

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
PKG = SRC / "pwairplay"
#: Einzige Datei, die einen Neustart (nach Rückfrage) auslösen darf. Existiert erst ab Sprint 2.
EMERGENCY = PKG / "control" / "emergency.py"
COMMAND = PKG / "system" / "command.py"
SIGNALS = PKG / "system" / "signals.py"
RUNNER = PKG / "system" / "runner.py"
TEXT_DIRS = [ROOT / "src", ROOT / "data", ROOT / "packaging"]
MARKER = "erlaubt: ADR-0005"

#: Eigenständig definiert (nicht aus command.py), damit der Test die Sperre unabhängig prüft.
PROTECTED_RE = re.compile(
    r"^(?:.*/)?(pipewire|pipewire-pulse|wireplumber|pipewire-session-manager)(?:@[^/]*)?(?:\.(service|socket))?$"
)
WRITE_VERBS = frozenset(
    {
        "restart",
        "stop",
        "kill",
        "try-restart",
        "reload-or-restart",
        "try-reload-or-restart",
        "condrestart",
        "mask",
        "disable",
        "isolate",
        "exit",
        "reenable",
        "destroy",
        "quit",
        "unload-module",
    }
)
TEXT_RE = re.compile(
    r"\b(restart|stop|kill|try-restart|reload-or-restart|condrestart|mask|disable)\b.{0,80}"
    r"\b(pipewire|wireplumber)\b(?!-airplay)"
    r"|\b(pipewire|wireplumber)\b(?!-airplay).{0,80}"
    r"\b(restart|stop|kill|try-restart|reload-or-restart|condrestart|mask|disable)\b",
    re.IGNORECASE,
)
DBUS_METHODS = (
    "RestartUnit",
    "StopUnit",
    "KillUnit",
    "TryRestartUnit",
    "ReloadOrRestartUnit",
    "ReloadOrTryRestartUnit",
    "RestartUnitWithMode",
    "EnqueueUnitJob",
)
OS_FORBIDDEN = re.compile(r"^(kill|killpg|system|popen|fork|forkpty|posix_spawnp?|exec\w*|spawn\w*)$")
SIGNAL_FORBIDDEN = frozenset({"pthread_kill", "pidfd_send_signal"})


def py_files() -> list[Path]:
    return sorted(p for p in PKG.rglob("*.py") if p != EMERGENCY)


def rel(path: Path) -> str:
    return str(path.relative_to(ROOT))


# ---------------------------------------------------------------- 1. AST


def _const_strings(node: ast.AST, consts: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Zeichenketten, die ``node`` direkt darstellt: Konstante, f-String-Teile, aufgelöste Namen."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
    if isinstance(node, ast.Starred):
        return _const_strings(node.value, consts)
    if isinstance(node, ast.Name):
        return list(consts.get(node.id, ()))
    if isinstance(node, ast.Attribute):
        return list(consts.get(node.attr, ()))
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [s for e in node.elts for s in _const_strings(e, consts)]
    if isinstance(node, ast.Call):  # frozenset({...}), tuple([...]), "a b".split()
        out = [s for a in node.args for s in _const_strings(a, consts)]
        if isinstance(node.func, ast.Attribute):
            out += _const_strings(node.func.value, consts)
        return out
    return []


def module_constants(trees: Iterable[ast.Module]) -> dict[str, tuple[str, ...]]:
    """Modulweite Konstanten (Name → Zeichenketten) aller Module; Namen gelten modulübergreifend (Importe)."""
    consts: dict[str, tuple[str, ...]] = {}
    for _round in range(2):  # zweite Runde löst Konstanten auf, die andere Konstanten verwenden
        for tree in trees:
            for stmt in tree.body:
                targets: list[ast.expr] = []
                value: ast.expr | None = None
                if isinstance(stmt, ast.Assign):
                    targets, value = list(stmt.targets), stmt.value
                elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                    targets, value = [stmt.target], stmt.value
                if value is None:
                    continue
                strings = tuple(_const_strings(value, consts))
                for t in targets:
                    if isinstance(t, ast.Name) and strings:
                        consts[t.id] = strings
    return consts


def _tokens(strings: Iterable[str]) -> set[str]:
    return {tok for s in strings for tok in s.split()}


def ast_findings(sources: Mapping[str, str]) -> list[str]:
    trees = {name: ast.parse(text, filename=name) for name, text in sources.items()}
    consts = module_constants(trees.values())
    out: list[str] = []
    for name, tree in trees.items():
        seen: set[int] = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Call, ast.List, ast.Tuple, ast.Set)):
                continue
            children: list[ast.AST]
            if isinstance(node, ast.Call):
                children = [*node.args, *(k.value for k in node.keywords)]
            else:
                children = list(node.elts)
            toks = _tokens(s for c in children for s in _const_strings(c, consts))
            verbs = toks & WRITE_VERBS
            units = {t for t in toks if PROTECTED_RE.match(t)}
            if verbs and units and node.lineno not in seen:
                seen.add(node.lineno)
                out.append(f"{name}:{node.lineno}: {sorted(verbs)} + {sorted(units)}")
    return out


def test_ast_no_write_verb_with_protected_unit() -> None:
    sources = {rel(p): p.read_text(encoding="utf-8") for p in py_files()}
    assert ast_findings(sources) == []


def test_ast_checker_finds_old_restart_code() -> None:
    """Selbsttest: genau die Muster aus S1-9 (``--restart-pipewire``) werden erkannt."""
    old = """
AUDIO_UNITS = ("pipewire.service", "pipewire-pulse.service")
WP_UNIT = "wireplumber.service"
def f(ctx):
    _systemctl(ctx, "stop", WP_UNIT)
    _systemctl(ctx, "restart", *AUDIO_UNITS, timeout=45)
    run(["systemctl", "--user", "disable", "pipewire.socket"])
    run([f"systemctl", "mask", "wireplumber"])
"""
    other = 'VERB = "kill"\n'
    uses = 'from m import VERB\nrun(["pkill", VERB, "pipewire-pulse"])\n'
    found = ast_findings({"old.py": old, "other.py": other, "uses.py": uses})
    assert len(found) == 5, found
    ok = 'run(["systemctl", "--user", "restart", "pipewire-airplay-gui-discover.service"])\n'
    ok += 'run(["systemctl", "--user", "show", "-p", "MainPID", "pipewire.service"])\n'
    ok += 'run(["pipewire", "-c", "x.conf"])\n'
    assert ast_findings({"ok.py": ok}) == []


# ---------------------------------------------------------------- 2. Textsuche


def _allowed_lines_py(text: str) -> tuple[set[int], dict[int, int]]:
    """Docstring-Zeilen und Spalte des Kommentars je Zeile (für die Markierung)."""
    doc_lines: set[int] = set()
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                doc_lines.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    comments: dict[int, int] = {}
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            comments[tok.start[0]] = tok.start[1]
    return doc_lines, comments


def text_findings(path: Path, text: str) -> list[str]:
    out: list[str] = []
    is_py = path.suffix == ".py"
    doc_lines, comments = _allowed_lines_py(text) if is_py else (set(), {})
    for no, line in enumerate(text.split("\n"), start=1):
        for m in TEXT_RE.finditer(line):
            if MARKER in line:
                if is_py and (no in doc_lines or (no in comments and m.start() >= comments[no])):
                    continue
                if not is_py and line.lstrip().startswith("#"):
                    continue
            out.append(f"{path}:{no}: {m.group(0)!r}")
    return out


def text_files() -> Iterator[Path]:
    for d in TEXT_DIRS:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if (
                p.is_file()
                and p != EMERGENCY
                and "__pycache__" not in p.parts
                and not any(part.endswith(".egg-info") for part in p.parts)
                and p.suffix not in (".pyc", ".mo")
            ):
                yield p


def test_text_no_restart_near_audio_units() -> None:
    found: list[str] = []
    for p in text_files():
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found += text_findings(Path(rel(p)), text)
    assert found == []


def test_text_checker_self_test() -> None:
    bad = "x = 1\nrun('systemctl --user restart pipewire')\n# stop wireplumber\n"
    assert len(text_findings(Path("a.py"), bad)) == 2
    marked = (
        '"""Doku: systemctl restart pipewire  erlaubt: ADR-0005"""\n'
        "x = 1  # früher: stop wireplumber  # erlaubt: ADR-0005\n"
        "y = 'restart pipewire'  # erlaubt: ADR-0005\n"
    )
    assert len(text_findings(Path("b.py"), marked)) == 1  # Code vor dem Kommentar zählt
    assert (
        text_findings(Path("c.py"), "run(['systemctl', 'restart', 'pipewire-airplay-gui-discover'])\n") == []
    )
    assert len(text_findings(Path("x.service"), "ExecStop=systemctl stop pipewire\n")) == 1
    assert text_findings(Path("x.service"), "# stop pipewire  erlaubt: ADR-0005\n") == []


# ---------------------------------------------------------------- 3. D-Bus-Methoden


def test_dbus_methods_only_in_command_py() -> None:
    pattern = re.compile(r"\b(" + "|".join(DBUS_METHODS) + r")\b")
    found = [
        f"{rel(p)}:{no}"
        for p in text_files()
        if p != COMMAND and p.suffix in (".py", ".in", ".service", ".sh", ".desktop", "")
        for no, line in enumerate(p.read_text(encoding="utf-8", errors="replace").split("\n"), 1)
        if pattern.search(line)
    ]
    assert found == []
    text = COMMAND.read_text(encoding="utf-8")
    assert all(m in text for m in DBUS_METHODS)  # die Sperrliste selbst ist vollständig


# ---------------------------------------------------------------- 4. Signale und Prozesse


def process_findings(name: str, text: str, *, signals_allowed: bool) -> list[str]:
    out: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in ("subprocess", "pty"):
                    out.append(f"{name}:{node.lineno}: import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.split(".")[0] in ("subprocess", "pty"):
                out.append(f"{name}:{node.lineno}: from {mod}")
            if not signals_allowed and mod == "os" and any(OS_FORBIDDEN.match(a.name) for a in node.names):
                out.append(f"{name}:{node.lineno}: from os import …")
            if (
                not signals_allowed
                and mod == "signal"
                and any(a.name in SIGNAL_FORBIDDEN for a in node.names)
            ):
                out.append(f"{name}:{node.lineno}: from signal import …")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and not signals_allowed:
            if node.value.id == "os" and OS_FORBIDDEN.match(node.attr):
                out.append(f"{name}:{node.lineno}: os.{node.attr}")
            if node.value.id == "signal" and node.attr in SIGNAL_FORBIDDEN:
                out.append(f"{name}:{node.lineno}: signal.{node.attr}")
    return out


def test_signals_and_processes_only_in_allowed_modules() -> None:
    found: list[str] = []
    for p in sorted(PKG.rglob("*.py")):
        found += process_findings(rel(p), p.read_text(encoding="utf-8"), signals_allowed=p == SIGNALS)
    assert found == []


def test_process_checker_self_test() -> None:
    bad = "import os, signal, subprocess\nos.kill(1, 15)\nos.execvp('x', [])\nsignal.pthread_kill(1, 9)\n"
    bad += "from os import killpg\n"
    assert len(process_findings("x.py", bad, signals_allowed=False)) == 5
    assert process_findings("s.py", "import os\nos.kill(1, 15)\n", signals_allowed=True) == []
    assert len(process_findings("s.py", "import subprocess\n", signals_allowed=True)) == 1


def test_only_runner_starts_processes() -> None:
    """Keine Umgehung von validate_argv: Gio-Prozesse nur in runner.py, und der ruft validate_argv auf."""
    pattern = re.compile(r"SubprocessLauncher|Gio\.Subprocess\b|GLib\.spawn|spawn_async|spawn_sync")
    found = [
        rel(p)
        for p in sorted(PKG.rglob("*.py"))
        if p != RUNNER and pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert found == []
    assert "validate_argv(argv)" in RUNNER.read_text(encoding="utf-8")
    assert "validate_argv(argv)" in (PKG / "system" / "fake.py").read_text(encoding="utf-8")


def test_audio_restart_permit_only_in_emergency_module() -> None:
    found: list[str] = []
    for p in py_files():
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
                if name == "AudioRestartPermit":
                    found.append(f"{rel(p)}:{node.lineno}")
    assert found == []


# ---------------------------------------------------------------- 5. Unit-Vorlagen


def unit_findings(name: str, text: str) -> list[str]:
    out: list[str] = []
    for no, raw in enumerate(text.replace("\\\n", " ").split("\n"), start=1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep:
            continue
        if key == "Also":
            out.append(f"{name}:{no}: Also=")
        if key in ("PartOf", "Requisite", "PropagatesStopTo", "StopPropagatedFrom", "Conflicts") and any(
            PROTECTED_RE.match(u) for u in value.split()
        ):
            out.append(f"{name}:{no}: {key}={value.strip()}")
    return out


def unit_templates() -> Iterator[Path]:
    for d in TEXT_DIRS[1:]:
        if d.is_dir():
            for p in sorted(d.rglob("*")):
                if p.is_file() and re.search(r"\.(service|socket|target|timer)(\.in)?$", p.name):
                    yield p


def test_unit_templates_have_no_also_or_stop_coupling() -> None:
    found: list[str] = []
    for p in unit_templates():
        found += unit_findings(rel(p), p.read_text(encoding="utf-8"))
    assert found == []


def test_adr_0002_unit_example_is_clean() -> None:
    adr = ROOT / "docs" / "adr" / "0002-discover-prozess.md"
    if not adr.is_file():
        pytest.skip("ADR-0002 liegt nicht neben dem Paket")
    blocks = re.findall(r"```ini\n(.*?)```", adr.read_text(encoding="utf-8"), re.S)
    units = [b for b in blocks if "[Install]" in b]
    assert units
    for b in units:
        assert unit_findings("ADR-0002", b) == []


def test_unit_checker_self_test() -> None:
    bad = "[Unit]\nPartOf=pipewire.service\nBindsTo=pipewire.service\n[Install]\nAlso=pipewire.socket\n"
    assert len(unit_findings("x", bad)) == 2
    assert unit_findings("x", "[Unit]\nBindsTo=pipewire.service\nAfter=pipewire.service\n") == []


# ---------------------------------------------------------------- 6. guard_argv

FORBIDDEN = [
    ["systemctl", "--user", "--no-block", "restart", "pipewire"],
    ["/usr/bin/systemctl", "restart", "--user", "wireplumber.service"],
    ["env", "LC_ALL=C", "systemctl", "stop", "pipewire-pulse.socket"],
    ["systemctl", "--user", "disable", "pipewire.socket"],
    ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
     "org.freedesktop.systemd1.Manager", "RestartUnit", "ss", "pipewire.service", "replace"],
    ["systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service"],
    ["systemctl", "--user", "stop", "wireplumber"],
    ["systemctl", "--user", "start", "wireplumber.service"],
    ["systemctl", "--user", "mask", "pipewire-session-manager"],
    ["systemctl", "--user", "kill", "pipewire-pulse"],
    ["systemctl", "--user", "try-restart", "pipewire.service"],
    ["systemctl", "--user", "reload-or-restart", "pipewire.service"],
    ["systemctl", "--user", "restart", "pipewire*"],
    ["systemctl", "--user", "stop", "*.socket"],
    ["systemctl", "--user", "restart", "wireplumber@main.service"],
    ["systemctl", "--user", "-p", "show", "restart", "pipewire"],
    ["systemctl", "--user", "show", "pipewire.service", "restart"],
    ["systemctl", "--user", "pipewire.service"],
    ["systemctl", "--user", "exit"],
    ["systemctl", "--user", "isolate", "default.target"],
    ["kill", "-TERM", "1234"],
    ["/usr/bin/pkill", "-f", "pipewire"],
    ["killall", "wireplumber"],
    ["pactl", "exit"],
    ["pactl", "unload-module", "42"],
    ["pw-cli", "destroy", "29"],
    ["pw-cli", "-r", "pipewire-0", "quit"],
    ["gdbus", "call", "--session", "--method", "org.freedesktop.systemd1.Manager.StopUnit", "pipewire.service"],
    ["dbus-send", "--session", "--dest=org.freedesktop.systemd1",
     "org.freedesktop.systemd1.Manager.KillUnit", "string:wireplumber.service"],
    ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1/unit/pipewire_2eservice",
     "org.freedesktop.systemd1.Unit", "Restart", "s", "replace"],
    ["systemd-run", "--user", "systemctl", "--user", "restart", "pipewire"],
    ["nice", "systemctl", "--user", "stop", "pipewire"],
    ["flatpak-spawn", "--host", "systemctl", "--user", "restart", "wireplumber"],
    ["sh", "-c", "systemctl --user restart pipewire"],
    ["env", "-S", "systemctl --user stop pipewire"],
    ["env", "-u", "X", "systemctl", "--user", "stop", "pipewire"],
    ["loginctl", "terminate-user", "julian"],
]  # fmt: skip

ALLOWED = [
    ["systemctl", "--user", "restart", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "show", "-p", "MainPID", "pipewire.service"],
    ["systemctl", "--user", "stop", "raop-music-assistant.service"],
    ["systemctl", "--user", "disable", "raop-music-assistant.service"],
    ["systemctl", "--user", "is-active", "pipewire.service"],
    ["systemctl", "--user", "is-enabled", "wireplumber.service"],
    ["systemctl", "--user", "status", "pipewire-pulse.socket"],
    ["systemctl", "--user", "cat", "pipewire.service"],
    ["systemctl", "--user", "list-units", "pipewire*"],
    ["systemctl", "--user", "daemon-reload"],
    ["systemctl", "--user", "show", "-p", "MainPID,ExecMainStartTimestampMonotonic", "pipewire-pulse.service"],
    ["pw-dump"],
    ["pw-metadata", "-n", "default"],
    ["pipewire", "-c", "/home/x/.local/state/pipewire-airplay-gui/discover.conf"],
    ["wpctl", "set-default", "57"],
    ["pactl", "move-sink-input", "12", "alsa_output.x"],
    ["pactl", "-f", "json", "list", "sinks"],
    ["loginctl", "show-user", "julian", "-p", "Linger"],
    ["journalctl", "--user", "-u", "pipewire.service", "-o", "json"],
    ["busctl", "--user", "get-property", "org.freedesktop.systemd1", "/org/freedesktop/systemd1/unit/x",
     "org.freedesktop.systemd1.Unit", "ActiveState"],
    ["env", "LC_ALL=C", "ip", "-j", "route"],
]  # fmt: skip


@pytest.mark.parametrize("argv", FORBIDDEN, ids=lambda a: " ".join(a)[:60])
def test_guard_forbids(argv: list[str]) -> None:
    with pytest.raises(ForbiddenAudioAction) as info:
        guard_argv(argv)
    assert info.value.code == "forbidden_audio_action"
    assert isinstance(info.value, PwairplayError)
    with pytest.raises(ForbiddenAudioAction):
        validate_argv(argv)


@pytest.mark.parametrize("argv", ALLOWED, ids=lambda a: " ".join(a)[:60])
def test_guard_allows(argv: list[str]) -> None:
    guard_argv(argv)
    assert validate_argv(argv) == tuple(argv)


def test_fake_runner_is_guarded_before_recording() -> None:
    runner = FakeRunner()
    runner.add(["systemctl", "--user", "restart", "pipewire"], "")
    with pytest.raises(ForbiddenAudioAction):
        runner.run(["systemctl", "--user", "restart", "pipewire"], timeout=1)
    assert runner.calls == []  # nicht einmal „ausgeführt“


def test_permit_allows_only_restart_or_start_with_user() -> None:
    permit = AudioRestartPermit(reason="Test: Notfall nach Rückfrage")
    guard_argv(
        ["systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service"], permit=permit
    )
    guard_argv(["systemctl", "--user", "start", "wireplumber.service"], permit=permit)
    for argv in (
        ["systemctl", "--user", "stop", "pipewire"],
        ["systemctl", "--user", "disable", "pipewire.socket"],
        ["systemctl", "--user", "mask", "wireplumber"],
        ["systemctl", "--user", "exit"],
        ["systemctl", "restart", "pipewire"],  # ohne --user (System-Instanz)
        ["kill", "1"],
        [
            "busctl",
            "--user",
            "call",
            "x",
            "/",
            "org.freedesktop.systemd1.Manager",
            "RestartUnit",
            "ss",
            "pipewire",
        ],
    ):
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv, permit=permit)


def test_is_protected_unit() -> None:
    for name in ("pipewire", "pipewire.socket", "pipewire-pulse.service", "wireplumber@x.service",
                 "/usr/lib/systemd/user/pipewire.service", "pipewire-session-manager", "pipe*", "*.socket"):  # fmt: skip
        assert is_protected_unit(name), name
    for name in (
        "pipewire-airplay-gui-discover.service",
        "raop-music-assistant.service",
        "filter-chain.service",
    ):
        assert not is_protected_unit(name), name


def test_gio_runner_is_guarded() -> None:
    """GioRunner prüft vor dem Start (kein Prozess entsteht); läuft nur mit python3-gi."""
    pytest.importorskip("gi")
    from pwairplay.system.gloop import GLibLoop
    from pwairplay.system.runner import GioRunner

    loop = GLibLoop.private()
    try:
        with pytest.raises(ForbiddenAudioAction):
            GioRunner(loop).run(["systemctl", "--user", "restart", "pipewire.service"], timeout=1)
    finally:
        loop.close()
