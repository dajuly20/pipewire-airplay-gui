"""PipeWire AirPlay GUI (RAOP): gemeinsame Bibliothek für airplayctl und pipewire-airplay-gui."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("pipewire-airplay-gui")
except PackageNotFoundError:  # pragma: no cover - nur ohne Installation (z. B. PYTHONPATH=src)
    __version__ = "0.1.0.dev0"

__all__ = ["__version__"]
