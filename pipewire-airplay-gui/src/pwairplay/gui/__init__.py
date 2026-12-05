"""Tray und Fenster pipewire-airplay-gui (GTK3 + AppIndicator/XApp); einziges Paket, das `gi` importiert."""

from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Einstiegspunkt für pipewire-airplay-gui; gi wird erst hier geladen."""
    try:
        import gi  # noqa: F401  (Systempaket python3-gi, keine pip-Abhängigkeit)
    except ImportError:
        print(
            "pipewire-airplay-gui: Python-GObject (gi) fehlt. Bitte das Systempaket installieren, "
            "z. B. python3-gi und gir1.2-gtk-3.0 (Debian/Ubuntu/Mint).",
            file=sys.stderr,
        )
        return 1
    print("pipewire-airplay-gui: Oberfläche noch nicht implementiert (Gerüst).", file=sys.stderr)
    return 0
