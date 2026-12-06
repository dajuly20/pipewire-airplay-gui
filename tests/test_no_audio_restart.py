"""ADR-0005 Abschnitt 6 (P-3): Kein Codepfad stoppt, startet neu, beendet oder schaltet den Audio-Stapel ab.

Geschützt: pipewire, pipewire-pulse, wireplumber, pipewire-session-manager (Service und Socket). Ton und Mikro
dürfen nie wegbrechen (Julian, 05.12.).

1. AST über ``src/**/*.py``: kein Aufruf/keine Liste/kein Tupel mit Schreib-Verb **und** geschützter Unit
   (Modulkonstanten wie früher ``AUDIO_UNITS`` werden aufgelöst).
2. Textsuche über ``src/``, ``data/``, ``packaging/``: Schreib-Verb in der Nähe von pipewire/wireplumber nur in
   Kommentaren/Docstrings mit ``# erlaubt: ADR-0005``.
3. systemd-D-Bus-Methoden (RestartUnit …) nur in ``system/command.py`` (Sperrliste).
4. ``os.kill``/``os.killpg``/``signal.pthread_kill``/``os.system``/``os.exec*``/``os.spawn*`` nur in
   ``system/signals.py`` (darf noch fehlen), ``subprocess`` nirgends; Prozesse nur über den Runner (auch kein
   ``asyncio.create_subprocess_*``, ``Gio.AppInfo``/``DesktopAppInfo``, ``ctypes``). Der Bus-Name
   ``org.freedesktop.systemd1`` steht nur in ``system/command.py``; ``AudioRestartPermit`` und ``permit=``
   nur dort und in ``control/emergency.py``.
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
from pwairplay.system.command import (
    AudioRestartPermit,
    guard_argv,
    is_allowed_unit,
    is_protected_unit,
    validate_argv,
)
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


#: Module, die Prozesse starten oder Systemaufrufe am Runner vorbei erlauben (nirgends im Paket).
PROCESS_MODULES = frozenset({"subprocess", "pty", "ctypes", "cffi", "pexpect", "webbrowser", "sh", "plumbum"})
#: Attribute/Namen, die Prozesse starten: asyncio, Gio.AppInfo (startet .desktop-Programme), Kommandozeilen.
PROCESS_ATTRS = re.compile(
    r"^(create_subprocess_\w+|subprocess_exec|subprocess_shell|AppInfo|DesktopAppInfo|"
    r"launch_default_for_uri\w*|create_from_commandline|launch_uris\w*|CDLL|PyDLL|cdll|pydll)$"
)


def process_findings(name: str, text: str, *, signals_allowed: bool) -> list[str]:
    out: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Attribute) and PROCESS_ATTRS.match(node.attr):
            out.append(f"{name}:{node.lineno}: .{node.attr}")
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in PROCESS_MODULES:
                    out.append(f"{name}:{node.lineno}: import {a.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.split(".")[0] in PROCESS_MODULES:
                out.append(f"{name}:{node.lineno}: from {mod}")
            if any(PROCESS_ATTRS.match(a.name) for a in node.names):
                out.append(f"{name}:{node.lineno}: from {mod} import {', '.join(a.name for a in node.names)}")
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
    sneaky = (
        "import asyncio, ctypes\n"
        "from asyncio import create_subprocess_exec\n"
        "asyncio.create_subprocess_shell('x')\n"
        "loop.subprocess_exec(f, 'x')\n"
        "from gi.repository import Gio\n"
        "Gio.AppInfo.create_from_commandline('x', None, 0)\n"
        "Gio.DesktopAppInfo.new('x.desktop').launch([], None)\n"
        "Gio.AppInfo.launch_default_for_uri('file:///x', None)\n"
        "ctypes.CDLL(None).system(b'x')\n"
        "import webbrowser\n"
    )
    found = process_findings("x.py", sneaky, signals_allowed=True)
    for what in ("import ctypes", "create_subprocess_exec", "create_subprocess_shell", "subprocess_exec",
                 ".AppInfo", ".DesktopAppInfo", "create_from_commandline", "launch_default_for_uri", ".CDLL",
                 "import webbrowser"):  # fmt: skip
        assert any(what in f for f in found), (what, found)
    assert process_findings("ok.py", "import asyncio\nasyncio.sleep(1)\n", signals_allowed=False) == []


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


PERMIT = "AudioRestartPermit"


def permit_findings(name: str, text: str, *, is_command: bool = False) -> list[str]:
    """Jede Spur von ``AudioRestartPermit`` (Name, Attribut, Import, Alias, Zeichenkette) und jedes
    ``permit=``/``**{"permit": …}``/Parameter ``permit``. In ``command.py`` (Definition) zählt nur ein
    ``permit=``, das nicht einfach den eigenen Parameter ``permit`` weiterreicht."""
    out: list[str] = []
    for node in ast.walk(ast.parse(text)):
        line = getattr(node, "lineno", 0)
        forwarded = is_command and isinstance(getattr(node, "value", None), ast.Name)
        forwarded = forwarded and getattr(node.value, "id", "") == "permit"  # type: ignore[attr-defined]
        if isinstance(node, ast.keyword) and node.arg == "permit" and not forwarded:
            out.append(f"{name}:{line}: permit=")
        if is_command:
            continue
        if isinstance(node, ast.Name) and node.id == PERMIT:
            out.append(f"{name}:{line}: {PERMIT}")
        elif isinstance(node, ast.Attribute) and node.attr == PERMIT:
            out.append(f"{name}:{line}: .{PERMIT}")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if PERMIT in (a.name.rsplit(".", 1)[-1], a.asname):
                    out.append(f"{name}:{line}: import {PERMIT}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "Permit" in node.value or node.value == "permit":
                out.append(f"{name}:{line}: Zeichenkette {node.value[:40]!r}")
        elif isinstance(node, ast.arg) and node.arg == "permit":
            out.append(f"{name}:{line}: Parameter permit")
    return out


def test_audio_restart_permit_only_in_command_and_emergency() -> None:
    found: list[str] = []
    for p in py_files():
        found += permit_findings(rel(p), p.read_text(encoding="utf-8"), is_command=p == COMMAND)
    assert found == []


def test_permit_checker_self_test() -> None:
    bad = (
        "from pwairplay.system.command import AudioRestartPermit as P\n"
        "from pwairplay.system import command as c\n"
        "x = c.AudioRestartPermit('r')\n"
        "y = getattr(c, 'AudioRestartPermit')\n"
        "AudioRestartPermit\n"
        "validate_argv(argv, permit=p)\n"
        "guard_argv(argv, **{'permit': p})\n"
        "def run(argv, permit=None): ...\n"
    )
    lines = {int(f.split(":")[1]) for f in permit_findings("x.py", bad)}
    assert lines == {1, 3, 4, 5, 6, 7, 8}, permit_findings("x.py", bad)  # Zeile 2: Modulimport ist ok
    fwd = "def validate_argv(argv, *, permit=None):\n    guard_argv(argv, permit=permit)\n"
    assert permit_findings("command.py", fwd, is_command=True) == []
    assert len(permit_findings("command.py", "guard_argv(a, permit=make())\n", is_command=True)) == 1


def test_systemd_bus_name_only_in_command_py() -> None:
    """Kein D-Bus-Zugriff auf systemd am Runner vorbei (Gio.DBusProxy o. ä.): der Name steht nur in command.py."""
    found = [
        f"{rel(p)}:{no}"
        for p in text_files()
        if p != COMMAND
        for no, line in enumerate(p.read_text(encoding="utf-8", errors="replace").split("\n"), 1)
        if "org.freedesktop.systemd1" in line or "org/freedesktop/systemd1" in line
    ]
    assert found == []
    assert "org.freedesktop.systemd1" in COMMAND.read_text(encoding="utf-8")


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
    # P-3b, 1: systemctl ändert nur Units der Positivliste; Slices/Targets/Fremdes gesperrt
    ["systemctl", "--user", "stop", "app.slice"],
    ["systemctl", "--user", "stop", "session.slice"],
    ["systemctl", "--user", "start", "exit.target"],
    ["systemctl", "--user", "start", "shutdown.target"],
    ["systemctl", "--user", "start", "poweroff.target"],
    ["systemctl", "--user", "restart", "default.target"],
    ["systemctl", "--user", "start", "halt.target"],
    ["systemctl", "--user", "stop", "filter-chain.service"],
    ["systemctl", "--user", "restart", "pipewire-airplay-gui-discover.service", "pipewire.service"],
    ["systemctl", "--user", "restart", "pipewire-airplay-gui-*.service"],
    ["systemctl", "--user", "enable", "/home/x/.config/systemd/user/pipewire.service"],
    ["systemctl", "--user", "link", "/tmp/pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "add-wants", "default.target", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "set-property", "pipewire.service", "CPUQuota=1%"],
    ["systemctl", "--user", "freeze", "pipewire.service"],
    ["systemctl", "--user", "thaw", "wireplumber.service"],
    ["systemctl", "--user", "clean", "--what=all", "wireplumber.service"],
    ["systemctl", "--user", "revert", "pipewire.service"],
    ["systemctl", "--user", "edit", "pipewire-pulse.service"],
    ["systemctl", "--user", "preset", "pipewire.socket"],
    ["systemctl", "--user", "reset-failed"],
    ["systemctl", "--user", "daemon-reexec"],
    ["systemctl", "--user", "set-environment", "X=1"],
    ["systemctl", "--user", "--job-mode=isolate", "start", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "-j", "isolate", "start", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "--job-mode", "flush", "restart", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "--job-mode=restart-dependencies", "restart", "raop-music-assistant.service"],
    ["systemctl", "--user", "isolate", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "-pMainPID", "restart", "pipewire"],
    ["systemctl", "--user", "-qp", "MainPID", "stop", "wireplumber"],
    ["systemctl", "--user", "--property", "MainPID", "kill", "pipewire-pulse"],
    ["systemctl", "--user", "-t", "service", "stop", "pipewire"],
    ["systemctl", "--user", "--", "stop", "pipewire"],
    # P-3b, 2: systemd über D-Bus nur lesend
    ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
     "org.freedesktop.systemd1.Manager", "StartUnit", "ss", "pipewire.service", "replace"],
    ["busctl", "--user", "set-property", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
     "org.freedesktop.systemd1.Manager", "LogLevel", "s", "debug"],
    ["busctl", "--user", "call", ":1.5", "/org/freedesktop/systemd1", "org.freedesktop.DBus.Properties",
     "Set", "ssv", "x", "y", "s", "z"],
    ["gdbus", "call", "--session", "--dest", "org.freedesktop.systemd1", "--object-path",
     "/org/freedesktop/systemd1", "--method", "org.freedesktop.systemd1.Manager.StartUnit",
     "pipewire.service", "replace"],
    ["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.systemd1", "/org/freedesktop/systemd1",
     "org.freedesktop.systemd1.Manager.StartUnit", "string:pipewire.service", "string:replace"],
    ["qdbus", "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "Reload"],
    ["qdbus6", "org.freedesktop.systemd1", "/org/freedesktop/systemd1"],
    # P-3b, 3: Shells und Interpreter, auch hinter Startern
    ["sh", "x.sh"],
    ["/bin/bash", "-c", "true"],
    ["dash"],
    ["zsh", "-c", "true"],
    ["fish"],
    ["ksh"],
    ["python3", "-c", "print(1)"],
    ["/usr/bin/python3.12", "x.py"],
    ["perl", "-e", "1"],
    ["ruby", "-e", "1"],
    ["node", "x.js"],
    ["busybox", "sh"],
    ["lua", "x.lua"],
    ["php", "x.php"],
    ["env", "bash"],
    ["env", "-i", "PATH=/usr/bin", "python3", "x.py"],
    ["nice", "-n", "5", "sh", "x"],
    ["ionice", "-c", "3", "python3", "x"],
    ["nohup", "perl", "x"],
    ["setsid", "-f", "node", "x"],
    ["timeout", "5", "bash", "-c", "true"],
    ["stdbuf", "-oL", "sh", "x"],
    ["xargs", "-0", "sh", "-c", "x"],
    ["sudo", "-u", "root", "bash"],
    ["doas", "sh"],
    ["pkexec", "--user", "root", "python3"],
    ["systemd-run", "--user", "--scope", "sh", "-c", "true"],
    ["flatpak-spawn", "--host", "bash", "-c", "true"],
    ["env", "-S", "sh -c true"],
    ["env", "-Ssh -c true"],
    ["env", "-iS", "bash -c true"],
    ["env", "--split-string=python3 -c 1"],
    ["env", "--split-string=systemctl --user restart wireplumber"],
    ["env", "-S", "LC_ALL=C systemctl --user stop pipewire"],
    # P-3b, 4: Kurzformen und weitere Wege, Audio-Objekte abzuräumen
    ["pw-cli", "d", "29"],
    ["pw-cli", "um", "3"],
    ["pw-cli", "q"],
    ["killall5", "-15"],
    ["skill", "-KILL", "pipewire"],
    ["snice", "+19", "pipewire"],
    ["fuser", "-k", "/dev/snd/pcmC0D0p"],
    ["fuser", "-km", "/dev/snd"],
    ["fuser", "--kill", "/dev/snd/pcmC0D0p"],
    ["pactl", "suspend-sink", "@DEFAULT_SINK@", "1"],
    ["pactl", "suspend-source", "0", "1"],
    ["pw-metadata", "-d", "0", "default.audio.sink"],
    ["pw-metadata", "-n", "default", "-d", "0"],
    ["pw-metadata", "-r", "pipewire-0", "-d", "0"],
    ["pw-metadata", "--delete", "0"],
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
    # P-3b: Optionen mit Wert vor dem Verb, Positivliste, lesende D-Bus-Zugriffe
    ["systemctl", "--user", "-p", "MainPID", "show", "pipewire.service"],
    ["systemctl", "--user", "--property=MainPID", "show", "pipewire.service"],
    ["systemctl", "--user", "--property", "MainPID", "show", "wireplumber.service"],
    ["systemctl", "--user", "-pMainPID", "show", "pipewire-pulse.service"],
    ["systemctl", "--user", "-qp", "MainPID", "show", "pipewire.service"],
    ["systemctl", "--user", "-t", "service", "-o", "json", "list-units"],
    ["systemctl", "--user", "--state=running", "list-units", "pipewire*"],
    ["systemctl", "--user", "-n", "0", "status", "pipewire.service"],
    ["systemctl", "--user", "list-dependencies", "--reverse", "pipewire.service"],
    ["systemctl", "--user", "is-failed", "wireplumber.service"],
    ["systemctl", "--user", "enable", "--now", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "--job-mode=fail", "restart", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "--no-block", "restart", "pipewire-airplay-gui-discover"],
    ["systemctl", "--user", "start", "pipewire-airplay-gui-discover.socket"],
    ["systemctl", "--user", "stop", "airplay-discover.service"],
    ["systemctl", "--user", "disable", "--now", "raop-music-assistant"],
    ["systemctl", "--user", "set-property", "pipewire-airplay-gui-discover.service", "CPUWeight=20"],
    ["busctl", "--user", "introspect", "org.freedesktop.systemd1", "/org/freedesktop/systemd1"],
    ["busctl", "--user", "tree", "org.freedesktop.systemd1"],
    ["busctl", "--user", "status", "org.freedesktop.systemd1"],
    ["gdbus", "introspect", "--session", "--dest", "org.freedesktop.systemd1", "--object-path",
     "/org/freedesktop/systemd1"],
    ["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.systemd1",
     "/org/freedesktop/systemd1/unit/pipewire_2eservice", "org.freedesktop.DBus.Properties.Get",
     "string:org.freedesktop.systemd1.Unit", "string:ActiveState"],
    ["pw-cli", "ls", "Node"],
    ["pw-cli", "info", "42"],
    ["pw-metadata", "-n", "default", "0", "default.configured.audio.sink", '{"name":"x"}'],
    ["fuser", "-v", "/dev/snd/pcmC0D0p"],
    ["nice", "-n", "10", "pipewire", "-c", "x.conf"],
    ["timeout", "5", "pw-dump"],
    ["env", "LC_ALL=C", "pw-dump"],
    ["avahi-browse", "-rpt", "_raop._tcp"],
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


PERMIT_OK = [
    ["systemctl", "--user", "restart", "pipewire.service"],
    ["systemctl", "--user", "try-restart", "wireplumber.service"],
    ["systemctl", "--user", "--no-block", "start", "pipewire-pulse.service"],
    # 0.1.2 (Julian 06.12.: Knopf nach Rückfrage): alle drei in einem Aufruf
    ["systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service", "wireplumber.service"],
    ["systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service"],
]
PERMIT_STILL_FORBIDDEN = [
    ["systemctl", "--user", "restart", "pipewire.service", "pipewire.service"],  # doppelt
    ["systemctl", "--user", "restart", "pipewire.service", "pipewire-pulse.service", "wireplumber.service",
     "pipewire.socket"],
    ["systemctl", "--user", "restart", "pipewire.service", "pipewire-airplay-gui-discover.service"],
    ["systemctl", "--user", "restart", "pipewire"],  # nur exakt <name>.service
    ["systemctl", "--user", "restart", "pipewire.socket"],
    ["systemctl", "--user", "restart", "pipewire-session-manager.service"],
    ["systemctl", "--user", "restart", "pipewire*"],
    ["systemctl", "--user", "--job-mode=replace", "restart", "pipewire.service"],
    ["systemctl", "--user", "-j", "fail", "restart", "pipewire.service"],
    ["systemctl", "--user", "--job-mode=isolate", "start", "wireplumber.service"],
    ["systemctl", "--user", "-H", "host", "restart", "pipewire.service"],
    ["systemctl", "--user", "reload-or-restart", "pipewire.service"],
    ["systemctl", "--user", "stop", "pipewire.service"],
    ["systemctl", "--user", "disable", "pipewire.socket"],
    ["systemctl", "--user", "mask", "wireplumber.service"],
    ["systemctl", "--user", "exit"],
    ["systemctl", "restart", "pipewire.service"],  # ohne --user (System-Instanz)
    ["kill", "1"],
    ["sh", "-c", "systemctl --user restart pipewire.service"],
    ["busctl", "--user", "call", "x", "/", "org.freedesktop.systemd1.Manager", "RestartUnit", "ss",
     "pipewire.service"],
]  # fmt: skip


def test_permit_allows_only_the_three_audio_units() -> None:
    permit = AudioRestartPermit(reason="Test: Notfall nach Rückfrage")
    for argv in PERMIT_OK:
        guard_argv(argv, permit=permit)
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv)  # ohne Permit gesperrt
    for argv in PERMIT_STILL_FORBIDDEN:
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv, permit=permit)


def test_is_allowed_unit() -> None:
    for name in ("pipewire-airplay-gui-discover.service", "pipewire-airplay-gui-discover",
                 "pipewire-airplay-gui-tray.socket", "pipewire-airplay-gui.service", "airplay-discover.service",
                 "raop-music-assistant.service", "raop-music-assistant"):  # fmt: skip
        assert is_allowed_unit(name), name
    for name in ("pipewire.service", "pipewire", "wireplumber.service", "pipewire-pulse.socket",
                 "pipewire-session-manager.service", "app.slice", "exit.target", "default.target",
                 "pipewire-airplay-gui-discover.target", "pipewire-airplay-gui-*.service",
                 "pipewire-airplay-gui-discover@x.service", "/x/pipewire-airplay-gui-discover.service",
                 "filter-chain.service", "raop-music-assistant.socket", "", "pipewire-airplay-gui-.service"):  # fmt: skip
        assert not is_allowed_unit(name), name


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


# ---------------------------------------------------------------- systemd-run (Positivliste, Review B1)

SYSTEMD_RUN_FORBIDDEN = [
    ["systemd-run", "--user", "-p", "Conflicts=pipewire.service", "true"],
    ["systemd-run", "--user", "--property=PartOf=pipewire.service", "true"],
    ["systemd-run", "--user", "-pBindsTo=wireplumber.service", "true"],
    ["systemd-run", "--user", "--unit=pipewire.service", "true"],
    ["systemd-run", "--user", "--unit", "pipewire.service", "true"],
    ["systemd-run", "--user", "-u", "wireplumber", "true"],
    ["systemd-run", "--user", "--uni=pipewire.service", "true"],
    ["systemd-run", "--user", "--scope", "true"],
    ["systemd-run", "--user", "--slice=pipewire.slice", "true"],
    ["systemd-run", "--user", "--on-active=1", "true"],
    ["systemd-run", "--user", "--timer-property=x=y", "true"],
    ["systemd-run", "--user", "--service-type=oneshot", "true"],
    ["systemd-run", "--user", "--wait", "true"],
    ["systemd-run", "--user", "-qG", "true"],
    ["systemd-run", "true"],
    ["systemd-run", "--user"],
    ["systemd-run", "--user", "--unit=pipewire-airplay-gui-tray", "pw-cli", "destroy", "0"],
]
SYSTEMD_RUN_ALLOWED = [
    ["systemd-run", "--user", "--quiet", "--collect", "--unit=pipewire-airplay-gui-tray",
     "--description=pipewire-airplay-gui-tray", "--setenv=DISPLAY=:0", "/home/x/.local/bin/pipewire-airplay-gui"],
    ["systemd-run", "--user", "-q", "-G", "-u", "pipewire-airplay-gui-tray", "-E", "LANG=de_DE.UTF-8",
     "pipewire-airplay-gui"],
    ["systemd-run", "--user", "--", "pipewire-airplay-gui"],
]  # fmt: skip


@pytest.mark.parametrize("argv", SYSTEMD_RUN_FORBIDDEN)
def test_systemd_run_forbidden(argv: list[str]) -> None:
    with pytest.raises(ForbiddenAudioAction):
        guard_argv(argv)


@pytest.mark.parametrize("argv", SYSTEMD_RUN_ALLOWED)
def test_systemd_run_allowed(argv: list[str]) -> None:
    guard_argv(argv)


# ---------------------------------------------------------------- RAOP-Module entladen (ADR-0006)


def test_unload_grant_only_for_granted_ids() -> None:
    from pwairplay.system.command import RaopUnloadGrant

    g = RaopUnloadGrant(pw_modules=frozenset({205}), pulse_modules=frozenset({536870913}))
    guard_argv(["pw-cli", "destroy", "205"], grant=g)
    guard_argv(["pw-cli", "d", "205"], grant=g)
    guard_argv(["pactl", "unload-module", "536870913"], grant=g)
    for argv in (
        ["pw-cli", "destroy", "205"],  # ohne Grant
        ["pw-cli", "destroy", "0"],  # Core
        ["pw-cli", "destroy", "206"],  # fremdes Modul / Node
        ["pw-cli", "destroy", "205", "206"],
        ["pw-cli", "-r", "pipewire-0", "destroy", "205"],
        ["pw-cli", "quit"],
        ["pactl", "unload-module", "536870914"],  # anderes pipewire-pulse-Modul
        ["pactl", "unload-module", "module-raop-discover"],  # nach Name: alle gleichnamigen
        ["pactl", "exit"],
        ["env", "pw-cli", "destroy", "205"],
    ):
        kwargs = {} if argv == ["pw-cli", "destroy", "205"] else {"grant": g}
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv, **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ForbiddenAudioAction):
        guard_argv(["pw-cli", "destroy", "0"], grant=RaopUnloadGrant(pw_modules=frozenset({0})))


def test_unload_grant_created_only_in_uninstall() -> None:
    found = []
    for p in sorted(PKG.rglob("*.py")):
        if p in (COMMAND, PKG / "services" / "uninstall.py"):
            continue
        if re.search(r"\bRaopUnloadGrant\s*\(", p.read_text(encoding="utf-8")):
            found.append(rel(p))
    assert found == []


# ---------------------------------------------------------------- S2-16: eigene Ausgänge, Pegelmessung


def test_own_node_grant_only_that_node() -> None:
    from pwairplay.system.command import OwnNodeDestroyGrant

    g = OwnNodeDestroyGrant(160, "airplay.onkyo")
    guard_argv(["pw-cli", "destroy", "160"], grant=g)
    guard_argv(["pw-cli", "d", "160"], grant=g)
    for argv in (
        ["pw-cli", "destroy", "161"],
        ["pw-cli", "destroy", "0"],
        ["pw-cli", "destroy", "160", "161"],
        ["pw-cli", "quit"],
        ["pactl", "unload-module", "160"],
        ["env", "pw-cli", "destroy", "160"],
    ):
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv, grant=g)
    with pytest.raises(ForbiddenAudioAction):  # nur für airplay.*-Namen
        guard_argv(["pw-cli", "destroy", "48"], grant=OwnNodeDestroyGrant(48, "raop_sink.x"))


def test_own_node_grant_created_only_in_hide_now() -> None:
    found = []
    for p in sorted(PKG.rglob("*.py")):
        if p in (COMMAND, PKG / "services" / "hide_now.py"):
            continue
        if re.search(r"\bOwnNodeDestroyGrant\s*\(", p.read_text(encoding="utf-8")):
            found.append(rel(p))
    assert found == []


LEVEL_OK = [
    "parec", "-d", "airplay.onkyo.monitor", "--raw", "--format=s16le", "--channels=2", "--rate=8000",
    "--latency-msec=50", "/run/user/1000/pipewire-airplay-gui/level-160-4242.raw",
]  # fmt: skip


def test_level_measurement_exact_form_allowed() -> None:
    from pwairplay.services.busy import level_argv

    guard_argv(LEVEL_OK)
    guard_argv(["timeout", "-s", "INT", "0.3", *LEVEL_OK])
    guard_argv(
        level_argv("airplay.x.monitor", Path("/home/u/.local/state/pipewire-airplay-gui/level-1-2.raw"))
    )
    guard_argv(LEVEL_OK[:7] + LEVEL_OK[8:])  # ohne --latency-msec


def _with(i: int, value: str | None) -> list[str]:
    out = list(LEVEL_OK)
    if value is None:
        del out[i]
    else:
        out[i] = value
    return out


@pytest.mark.parametrize(
    "argv",
    [
        ["parec", "--raw", "x"],  # Standardquelle = Mikrofon
        ["timeout", "0.3", "parec", "-d", "alsa_input.usb-ReSpeaker", "x"],
        [*LEVEL_OK[:3], "-dalsa_input.mic", *LEVEL_OK[3:]],  # zweites, gebündeltes Gerät
        _with(1, "--dev=alsa_input.mic.monitor"),
        _with(1, "--device"),
        _with(2, "alsa_input.mic"),
        _with(2, "-x.monitor"),
        _with(3, "--rawx"),
        _with(4, "--format=float32le"),
        _with(5, "--channels=8"),
        _with(6, "--rate=1"),
        _with(7, "--latency-msec=999999"),
        _with(8, "/home/julian/.bashrc"),  # freies Ausgabeziel
        _with(8, "/run/user/1000/pipewire-airplay-gui/../../../home/julian/.bashrc"),
        _with(8, "/tmp/pipewire-airplay-gui/level-1-2.raw.sh"),
        _with(8, "relativ/pipewire-airplay-gui/level-1-2.raw"),
        [*LEVEL_OK, "--file-format=wav"],
        [*LEVEL_OK[:-1], "--file-format=wav", "/home/julian/.bashrc"],
        ["pacat", "--rec", "f"],
        ["pacat", "-rv", "f"],
        ["pacat", "-r", "-d", "airplay.x.monitor"],
        ["pacat", "-p", "datei.raw"],  # pacat ganz gesperrt (kann aufnehmen)
        ["parecord", "-d", "x.monitor", "f.wav"],
        ["pw-record", "--target", "airplay.x", "x.wav"],
        ["pw-cat", "--record", "x.wav"],
        ["pw-cat", "--rec", "f"],
        ["/usr/bin/pw-cat", "-r", "f"],
        ["env", "pw-record", "f"],
    ],
)
def test_recording_forbidden(argv: list[str]) -> None:
    with pytest.raises(ForbiddenAudioAction):
        guard_argv(argv)


def test_hide_does_not_restart_discover_service() -> None:
    """Statisch: services/hide_now.py ruft kein systemctl auf (Ausblenden ohne Neustart)."""
    text = (PKG / "services" / "hide_now.py").read_text(encoding="utf-8")
    assert '"systemctl"' not in text and "restart" not in text.replace("Neustart", "")


def test_legacy_node_grant_created_only_in_hide_now() -> None:
    """S2-17b: LegacyNodeDestroyGrant (alter raop_sink.* zu ausgeblendetem Ziel) nur in services/hide_now.py."""
    found = []
    for p in sorted(PKG.rglob("*.py")):
        if p in (COMMAND, PKG / "services" / "hide_now.py"):
            continue
        if re.search(r"\bLegacyNodeDestroyGrant\s*\(", p.read_text(encoding="utf-8")):
            found.append(rel(p))
    assert found == []


def test_kill_own_child_group_only_in_runner() -> None:
    """SIGKILL an eine Prozessgruppe (signals.kill_own_child_group) nur für eigene Kindprozesse des GioRunners."""
    found = [
        rel(p)
        for p in sorted(PKG.rglob("*.py"))
        if p not in (RUNNER, SIGNALS) and "kill_own_child_group" in p.read_text(encoding="utf-8")
    ]
    assert found == []
    assert "kill_own_child_group" in RUNNER.read_text(encoding="utf-8")


# ---------------------------------------------------------------- S3-1: eigenen Ausgang suspendieren (TEARDOWN)


def test_own_sink_suspend_grant_only_that_sink() -> None:
    from pwairplay.system.command import OwnSinkSuspendGrant

    g = OwnSinkSuspendGrant("airplay.kueche")
    guard_argv(["pactl", "suspend-sink", "airplay.kueche", "1"], grant=g)
    for argv in (
        ["pactl", "suspend-sink", "airplay.kueche", "0"],
        ["pactl", "suspend-sink", "airplay.other", "1"],
        ["pactl", "suspend-sink", "@DEFAULT_SINK@", "1"],
        ["pactl", "suspend-sink", "0", "1"],
        ["pactl", "suspend-sink", "airplay.kueche", "1", "x"],
        ["pactl", "suspend-source", "airplay.kueche", "1"],
        ["pactl", "unload-module", "1"],
        ["env", "pactl", "suspend-sink", "airplay.kueche", "1"],
    ):
        with pytest.raises(ForbiddenAudioAction):
            guard_argv(argv, grant=g)
    with pytest.raises(ForbiddenAudioAction):  # ohne Grant bleibt suspend-sink gesperrt
        guard_argv(["pactl", "suspend-sink", "airplay.kueche", "1"])
    for bad in ("raop_sink.x", "alsa_output.pci", "airplay.x\n", "airplay.", "airplay.X"):
        with pytest.raises(ForbiddenAudioAction):  # nur airplay.<ziel-id>, ganzer Name (fullmatch)
            guard_argv(["pactl", "suspend-sink", bad, "1"], grant=OwnSinkSuspendGrant(bad))


def test_own_sink_suspend_grant_only_in_routing() -> None:
    """AST: OwnSinkSuspendGrant wird nur in services/routing.py erzeugt und nur dort (und in command.py) importiert
    oder auch nur erwähnt."""
    allowed = {COMMAND, PKG / "services" / "routing.py"}
    found = []
    for p in sorted(PKG.rglob("*.py")):
        if p in allowed:
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(a.name == "OwnSinkSuspendGrant" for a in node.names):
                found.append(f"{rel(p)}: import")
            elif (
                isinstance(node, ast.Name)
                and node.id == "OwnSinkSuspendGrant"
                or isinstance(node, ast.Attribute)
                and node.attr == "OwnSinkSuspendGrant"
            ):
                found.append(f"{rel(p)}: {node.lineno}")
    assert found == []
