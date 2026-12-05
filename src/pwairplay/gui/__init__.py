"""Tray und Fenster pipewire-airplay-gui (GTK3 + AppIndicator/XApp); einziges Paket, das `gi` importiert.

Aufbau (ADR-0004): ``app`` (Gtk.Application, einzige Instanz), ``tray/`` (Erkennung, Variante A = XApp auf
Cinnamon, Variante B = AppIndicator, gemeinsames Textmenü), ``popup`` (Popup von A und Steuerfeld),
``window`` (Statusfenster). Logik liegt in ``pwairplay.monitor.tray``. gi wird erst in ``main`` geladen.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Einstiegspunkt für pipewire-airplay-gui."""
    try:
        import gi  # Systempaket python3-gi, keine pip-Abhängigkeit

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # noqa: F401
    except (ImportError, ValueError) as exc:
        print(
            f"pipewire-airplay-gui: Python-GObject (gi) mit GTK 3 fehlt ({exc}). Bitte die Systempakete "
            "installieren, z. B. python3-gi und gir1.2-gtk-3.0 (Debian/Ubuntu/Mint).",
            file=sys.stderr,
        )
        return 1
    from pwairplay.gui.app import run

    return run(list(sys.argv) if argv is None else ["pipewire-airplay-gui", *argv])
