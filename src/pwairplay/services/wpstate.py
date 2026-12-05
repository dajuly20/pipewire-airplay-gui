"""WirePlumber-Zustandsdateien (GLib-Keyfile) lesen: tote RAOP-Einträge **nur für die Anzeige** finden. Rein, ohne I/O.

ADR-0005 Abschnitt 4: pwairplay schreibt diese Dateien nie (WirePlumber überschreibt sie selbst, solange es
läuft; tote Einträge sind harmlos). ``EditResult.data`` zeigt nur, wie die Datei ohne die Einträge aussähe, und
dient den Tests als Beleg, dass die Zuordnung stimmt; ``uninstall`` nutzt allein ``removed`` (Art
``stale_state``).

Format (WirePlumber 0.4, ``~/.local/state/wireplumber/``): Gruppen ``[name]``, Zeilen ``schlüssel=wert``. Zeilen
enden nur an ``\\n`` (GLib); andere Unicode-Zeilentrenner (U+0085, U+2028 …) gehören zum Inhalt. Im Schlüssel
escapet WirePlumber ``' '`` als ``\\s``, ``=`` als ``\\e``, ``[`` als ``\\o``, ``]`` als ``\\c`` und ``\\`` als
``\\\\``; Umlaute bleiben UTF-8. Alle nicht betroffenen Zeilen bleiben byte-gleich (auch Zeilenenden,
Kommentare, fremde Gruppen); ohne Treffer kommt der Text unverändert zurück.

- ``default-nodes``: Werte, die mit ``raop_sink.`` beginnen, fallen aus den Listen ``<basis>.N``; die übrigen
  werden lückenlos neu nummeriert (Reihenfolge nach altem N). Zeigt ``<basis>`` selbst auf ``raop_sink.…``, bekommt
  es den ersten verbleibenden Listenwert, sonst entfällt die Zeile.
- ``restore-stream``: alle Schlüssel mit ``:media.name:RAOP\\sto\\s`` (gemerkte Lautstärken der alten Ausgänge) und
  alle Einträge, deren Wert mit ``raop_sink.`` beginnt (gemerkte Ziele von Programmen).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LEGACY_NODE_PREFIX = "raop_sink."
RAOP_MEDIA_KEYS = (":media.name:RAOP\\sto\\s", ":media.name:RAOP to ")
_LIST_KEY = re.compile(r"^(?P<base>.+)\.(?P<n>\d+)$")
_ENCODING = "utf-8"
_ERRORS = "surrogateescape"  # fremde Bytes bleiben bitgenau erhalten


@dataclass(frozen=True, slots=True)
class EditResult:
    data: bytes
    #: Lesbare Beschreibung der entfernten bzw. geänderten Einträge (ohne Escapes).
    removed: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return bool(self.removed)


def unescape(value: str) -> str:
    """Escapes für die Anzeige auflösen: GLib (``\\s \\n \\t \\r \\\\``) und WirePlumber-Schlüssel
    (``\\e`` → ``=``, ``\\o`` → ``[``, ``\\c`` → ``]``). Unbekannte Escapes bleiben stehen."""
    out = []
    i = 0
    table = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\", "e": "=", "o": "[", "c": "]"}
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value) and value[i + 1] in table:
            out.append(table[value[i + 1]])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


#: Nur ASCII-Leerraum wie GLib (g_strstrip); U+0085/U+2028 sind Inhalt, kein Leerraum.
_WS = " \t\r\n\f\v"


def lines_keepends(text: str) -> list[str]:
    """Text nur an ``\\n`` in Zeilen teilen (mit Zeilenende), anders als ``str.splitlines``."""
    parts = text.split("\n")
    out = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def _split(line: str) -> tuple[str, str] | None:
    """``schlüssel=wert`` ohne Zeilenende; None für Gruppen, Kommentare, Leerzeilen."""
    body = line.rstrip("\r\n")
    stripped = body.strip(_WS)
    if not stripped or stripped.startswith(("#", "[")) or "=" not in body:
        return None
    key, value = body.split("=", 1)
    return key.strip(_WS), value.strip(_WS)


def _group(line: str) -> str | None:
    s = line.strip(_WS)
    if s.startswith("[") and s.endswith("]"):
        return s[1:-1]
    return None


def _ending(line: str) -> str:
    return line[len(line.rstrip("\r\n")) :]


def _is_legacy(value: str) -> bool:
    return value.startswith(LEGACY_NODE_PREFIX)


def edit_default_nodes(data: bytes) -> EditResult:
    """Tote RAOP-Einträge in ``default-nodes`` finden (siehe Moduldoku; nur Anzeige, nie geschrieben)."""
    text = data.decode(_ENCODING, _ERRORS)
    lines = lines_keepends(text)
    group: str | None = None
    # Erster Durchgang: Listen je Basis (nur Gruppe default-nodes).
    lists: dict[str, list[tuple[int, str]]] = {}
    for line in lines:
        g = _group(line)
        if g is not None:
            group = g
            continue
        kv = _split(line)
        if group != "default-nodes" or kv is None:
            continue
        m = _LIST_KEY.match(kv[0])
        if m:
            lists.setdefault(m["base"], []).append((int(m["n"]), kv[1]))
    renumber: dict[str, dict[int, int]] = {}
    first_kept: dict[str, str] = {}
    for base, items in lists.items():
        kept = sorted((n, v) for n, v in items if not _is_legacy(v))
        renumber[base] = {n: i for i, (n, _v) in enumerate(kept)}
        if kept:
            first_kept[base] = kept[0][1]

    removed: list[str] = []
    out: list[str] = []
    group = None
    for line in lines:
        g = _group(line)
        if g is not None:
            group = g
            out.append(line)
            continue
        kv = _split(line)
        if group != "default-nodes" or kv is None:
            out.append(line)
            continue
        key, value = kv
        m = _LIST_KEY.match(key)
        if m:
            if _is_legacy(value):
                removed.append(f"{key}={value}")
                continue
            new_n = renumber[m["base"]][int(m["n"])]
            if new_n != int(m["n"]):
                out.append(f"{m['base']}.{new_n}={value}{_ending(line)}")
            else:
                out.append(line)
            continue
        if _is_legacy(value):
            repl = first_kept.get(key)
            if repl is None:
                removed.append(f"{key}={value}")
            else:
                removed.append(f"{key}={value} → {repl}")
                out.append(f"{key}={repl}{_ending(line)}")
            continue
        out.append(line)
    if not removed:
        return EditResult(data, ())
    return EditResult("".join(out).encode(_ENCODING, _ERRORS), tuple(removed))


def _stream_label(key: str) -> str:
    """``Audio/Sink:media.name:RAOP\\sto\\sKüche:volume`` → ``Audio/Sink:media.name:RAOP to Küche``."""
    head, sep, _prop = key.rpartition(":")
    return unescape(head if sep else key)


def edit_restore_stream(data: bytes) -> EditResult:
    """Tote RAOP-Einträge in ``restore-stream`` finden (siehe Moduldoku; nur Anzeige, nie geschrieben).

    ``removed`` nennt je betroffenem Stream einen Eintrag (Schlüssel ohne letzte Eigenschaft, unescaped), bei
    Ziel-Einträgen zusätzlich den Wert.
    """
    text = data.decode(_ENCODING, _ERRORS)
    lines = lines_keepends(text)
    group: str | None = None
    out: list[str] = []
    removed: list[str] = []
    for line in lines:
        g = _group(line)
        if g is not None:
            group = g
            out.append(line)
            continue
        kv = _split(line)
        if group != "restore-stream" or kv is None:
            out.append(line)
            continue
        key, value = kv
        if any(mark in key for mark in RAOP_MEDIA_KEYS):
            label = _stream_label(key)
        elif _is_legacy(value):
            label = f"{unescape(key)}={value}"
        else:
            out.append(line)
            continue
        if label not in removed:
            removed.append(label)
    if not removed:
        return EditResult(data, ())
    return EditResult("".join(out).encode(_ENCODING, _ERRORS), tuple(removed))
