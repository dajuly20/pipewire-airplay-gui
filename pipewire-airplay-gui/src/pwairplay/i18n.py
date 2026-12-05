"""gettext für pwairplay, Domäne ``pipewire-airplay-gui``. Quelltexte (msgid) sind deutsch."""

from __future__ import annotations

import gettext as _gettext

DOMAIN = "pipewire-airplay-gui"

_translation: _gettext.NullTranslations = _gettext.translation(DOMAIN, fallback=True)


def _(message: str) -> str:
    """Text übersetzen (Fallback: deutscher Quelltext)."""
    return _translation.gettext(message)


def N_(message: str) -> str:
    """Nur zum Markieren für xgettext; übersetzt wird später mit ``_()``."""
    return message


def set_translation(translation: _gettext.NullTranslations) -> None:
    """Übersetzung austauschen (Tests, später Sprachwahl)."""
    global _translation
    _translation = translation
