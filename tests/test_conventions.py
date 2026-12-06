"""Konventionen für die Tests selbst.

pytest 7 (Debian 12, .deb-Bau in CI) ruft Modulfunktionen namens ``setup``/``teardown`` als nose-Setup mit
dem Modul als Argument auf; lokal mit pytest 8 fällt das nicht auf (CI 0.1.2 war deshalb rot).
Hilfsfunktionen in Testdateien daher nie so nennen (z. B. ``_setup``).
"""

from __future__ import annotations

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent
_FORBIDDEN = re.compile(r"^def (setup|teardown|setup_module|teardown_module)\b", re.MULTILINE)


def test_no_module_level_setup_or_teardown() -> None:
    hits = [
        f"{p.name}: {m.group(0)}"
        for p in sorted(TESTS.glob("*.py"))
        for m in _FORBIDDEN.finditer(p.read_text(encoding="utf-8"))
    ]
    assert not hits, hits
