"""Importregeln (ADR-0001 Abschnitt 1).

- ``gi`` nur in ``pwairplay.gui`` und den gi-Adaptern ``system/runner.py``, ``gloop.py``, ``avahi.py``.
- In ``system`` nur ``GLib``, ``GObject``, ``Gio``; ``Gtk``, ``Gdk``, ``XApp``, App-Indicator nur in ``gui``.
- Reine Logik (alles außer gui und den gi-Adaptern in system) lädt ohne gi.
- Abhängigkeiten zwischen Unterpaketen nur laut ``ALLOWED`` (auch Importe unter TYPE_CHECKING und in
  Funktionen). Niemand importiert ``pwairplay.gui``.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "src" / "pwairplay"

#: Module in system, die gi importieren dürfen (Adapter auf GLib/Gio).
GI_ADAPTERS = {"pwairplay.system.gloop", "pwairplay.system.runner", "pwairplay.system.avahi"}
SYSTEM_GI_FREE = {"fake.py", "paths.py"}
SYSTEM_ALLOWED_GI = {"GLib", "GObject", "Gio"}

# Kindprozess: gi blockieren, alle Module außer gui und den gi-Adaptern importieren, gi darf nicht geladen sein.
_BLOCKED_GI = textwrap.dedent(
    """
    import importlib, importlib.abc, pkgutil, sys

    SKIP = set(sys.argv[1].split(","))

    class BlockGi(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "gi" or name.startswith("gi."):
                raise ImportError("gi ist in diesem Test blockiert: " + name)
            return None

    sys.meta_path.insert(0, BlockGi())
    import pwairplay
    names = ["pwairplay"]
    for info in pkgutil.walk_packages(pwairplay.__path__, "pwairplay."):
        if info.name == "pwairplay.gui" or info.name.startswith("pwairplay.gui."):
            continue
        if info.name.endswith(".__main__") or info.name in SKIP:
            continue
        importlib.import_module(info.name)
        names.append(info.name)
    assert not any(m == "gi" or m.startswith("gi.") for m in sys.modules), "gi wurde geladen"
    print("\\n".join(names))
    """
)

EXPECTED = {
    "pwairplay",
    "pwairplay.model",
    "pwairplay.errors",
    "pwairplay.i18n",
    "pwairplay.system",
    "pwairplay.system.ops",
    "pwairplay.system.command",
    "pwairplay.system.context",
    "pwairplay.system.fake",
    "pwairplay.system.paths",
    "pwairplay.system.proc",
    "pwairplay.system.net",
    "pwairplay.system.pipewire",
    "pwairplay.discovery",
    "pwairplay.discovery.identity",
    "pwairplay.addresses",
    "pwairplay.state",
    "pwairplay.state.graph",
    "pwairplay.state.messages",
    "pwairplay.control",
    "pwairplay.config",
    "pwairplay.services",
    "pwairplay.cli",
}


def test_all_logic_modules_import_without_gi(src_env: dict[str, str]) -> None:
    proc = subprocess.run(
        [sys.executable, "-c", _BLOCKED_GI, ",".join(sorted(GI_ADAPTERS))],
        capture_output=True,
        text=True,
        env=src_env,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    imported = set(proc.stdout.split())
    missing = EXPECTED - imported
    assert not missing, f"Module fehlen: {sorted(missing)}"


def _gi_imports(tree: ast.AST) -> list[str]:
    """Alle gi-Importe als Namen: ``gi``, ``gi.repository.Gio`` usw."""
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names if a.name == "gi" or a.name.startswith("gi."))
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (node.module == "gi" or node.module.startswith("gi."))
        ):
            out.extend(f"{node.module}.{a.name}" for a in node.names)
    return out


def _require_versions(tree: ast.AST) -> list[str]:
    out = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "require_version"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            out.append(str(node.args[0].value))
    return out


def test_gi_only_in_gui_and_system() -> None:
    offenders = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        if rel.parts[0] in ("gui", "system"):
            continue
        if _gi_imports(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            offenders.append(str(rel))
    assert not offenders, f"gi-Import außerhalb von pwairplay.gui/system: {offenders}"


def test_system_only_glib_gio_gobject() -> None:
    offenders = []
    for path in sorted((PKG / "system").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports = _gi_imports(tree)
        if path.name in SYSTEM_GI_FREE and imports:
            offenders.append(f"{path.name}: darf kein gi importieren")
        for name in imports:
            if name.startswith("gi.repository."):
                lib = name.rsplit(".", 1)[1]
                if lib not in SYSTEM_ALLOWED_GI:
                    offenders.append(f"{path.name}: {lib}")
        for lib in _require_versions(tree):
            if lib not in SYSTEM_ALLOWED_GI:
                offenders.append(f"{path.name}: require_version {lib}")
    assert not offenders, offenders


def test_gi_adapter_list_is_complete() -> None:
    users = {
        f"pwairplay.system.{p.stem}"
        for p in (PKG / "system").glob("*.py")
        if _gi_imports(ast.parse(p.read_text(encoding="utf-8")))
    }
    assert users == GI_ADAPTERS


def test_nobody_imports_gui() -> None:
    offenders = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        if rel.parts[0] == "gui":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            if any(m == "pwairplay.gui" or m.startswith("pwairplay.gui.") for m in mods):
                offenders.append(str(rel))
    assert not offenders, f"pwairplay.gui wird importiert von: {offenders}"


def test_no_shell_true_anywhere() -> None:
    offenders = []
    for path in sorted(PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                offenders.append(str(path.relative_to(PKG)))
            if (
                isinstance(node, ast.Attribute)
                and node.attr in ("system", "popen")
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
            ):
                offenders.append(str(path.relative_to(PKG)))
    assert not offenders, offenders


#: Unterpaket/Modul → erlaubte andere Unterpakete (Review S1-5, ADR-0001 Abschnitt 1). Innerhalb des eigenen
#: Unterpakets ist alles erlaubt; ``pwairplay`` selbst (``__version__``) für alle.
BASE = {"errors", "i18n", "model"}
ALLOWED: dict[str, set[str]] = {
    "model": set(),
    "errors": set(),
    "i18n": set(),
    "system": {"errors", "model"},
    "config": BASE | {"system"},  # reine Daten; system nur für paths (gi-frei)
    "addresses": BASE | {"system", "config"},
    "discovery": BASE | {"system", "config"},
    "control": BASE | {"system", "config"},
    "state": BASE | {"addresses", "discovery", "config", "system"},
    "services": BASE | {"config", "discovery", "addresses", "state", "system"},
    "monitor": BASE | {"services", "state", "control", "addresses", "discovery", "config", "system"},
    "cli": BASE | {"system", "config", "addresses", "discovery", "state", "control", "services", "monitor"},
    "gui": BASE | {"monitor", "services", "state", "control", "config"},
}
#: config darf aus system nur diese Module (gi-frei). system.files (atomar schreiben, S2-9) braucht
#: ``update_settings`` (ADR-0003 §4: settings.yaml atomar mit fsync).
CONFIG_SYSTEM_OK = {"pwairplay.system.paths", "pwairplay.system.files"}
SUBPACKAGES = {p.stem if p.is_file() else p.name for p in PKG.iterdir() if p.suffix == ".py" or p.is_dir()}


def _pwairplay_imports(tree: ast.AST) -> list[str]:
    """Alle Ziele aus pwairplay als volle Modulnamen (``from pwairplay import addresses`` → pwairplay.addresses)."""
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names if a.name.split(".")[0] == "pwairplay")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module == "pwairplay":
                out.extend(
                    f"pwairplay.{a.name}" if a.name in SUBPACKAGES else "pwairplay" for a in node.names
                )
            elif node.module.startswith("pwairplay."):
                out.append(node.module)
        elif isinstance(node, ast.ImportFrom) and node.level > 0:
            out.append("<relativ>")
    return out


def _owner(rel: Path) -> str:
    return rel.parts[0] if len(rel.parts) > 1 else rel.stem


def test_import_table_covers_all_subpackages() -> None:
    owners = {_owner(p.relative_to(PKG)) for p in PKG.rglob("*.py")} - {"__init__"}
    assert owners <= set(ALLOWED), f"Unterpaket ohne Eintrag in ALLOWED: {sorted(owners - set(ALLOWED))}"


def test_imports_follow_table() -> None:
    offenders = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        owner = _owner(rel)
        if owner == "__init__":
            owner = "pwairplay"
        for target in _pwairplay_imports(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if target == "<relativ>":
                offenders.append(f"{rel}: relativer Import")
                continue
            if target == "pwairplay":
                continue
            dep = target.split(".")[1]
            if dep == owner:
                continue
            if owner == "pwairplay" or dep not in ALLOWED.get(owner, set()):
                offenders.append(f"{rel} → {target}")
            elif owner == "config" and dep == "system" and target not in CONFIG_SYSTEM_OK:
                offenders.append(f"{rel} → {target} (config nur system.paths/files)")
    assert not offenders, offenders


def test_import_table_rejects_examples() -> None:
    """Gegenprobe: der Prüfer erkennt verbotene Kanten (state → cli, addresses → state, config → avahi)."""
    tree = ast.parse(
        "from pwairplay import cli\nfrom pwairplay.state import x\nimport pwairplay.system.avahi\n"
    )
    assert _pwairplay_imports(tree) == ["pwairplay.cli", "pwairplay.state", "pwairplay.system.avahi"]
    assert "cli" not in ALLOWED["state"]
    assert "state" not in ALLOWED["addresses"]
    assert "gui" not in ALLOWED["cli"]


def test_gi_only_in_adapters_and_gui_toolkits_only_in_gui() -> None:
    gui_only = {"Gtk", "Gdk", "XApp", "AyatanaAppIndicator3", "AppIndicator3"}
    offenders = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        mod = "pwairplay." + ".".join(rel.with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = _gi_imports(tree)
        if rel.parts[0] == "gui" or not imports:
            continue
        if mod not in GI_ADAPTERS:
            offenders.append(f"{rel}: gi außerhalb der Adapter")
        libs = {n.rsplit(".", 1)[1] for n in imports if n.startswith("gi.repository.")}
        libs |= set(_require_versions(tree))
        if libs & gui_only:
            offenders.append(f"{rel}: {sorted(libs & gui_only)}")
    assert not offenders, offenders


def test_version_attribute() -> None:
    import pwairplay

    assert isinstance(pwairplay.__version__, str)
    assert pwairplay.__version__
