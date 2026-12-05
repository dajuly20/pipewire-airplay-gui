"""Ziel-Identität und Wiedererkennung (ADR-0001 Abschnitt 4). Rein, ohne I/O."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from pwairplay.model import Fingerprint, KnownTarget, RaopService, TargetId

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
MAX_LEN = 48
MIN_MATCHES = 2
#: Standard-Ports von RAOP (shairport-sync, AirPlay-Geräte); zählen nicht als Merkmal (Review S1-5).
COMMON_PORTS = frozenset({5000, 7000})
_UMLAUTS = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}


def slugify(name: str) -> str:
    """Anzeigename → ID-Slug: Umlaute ausschreiben, ASCII, Nicht-Alnum → ``-``, höchstens 48 Zeichen."""
    text = unicodedata.normalize("NFC", name).lower()
    for src, dst in _UMLAUTS.items():
        text = text.replace(src, dst)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    text = text[:MAX_LEN].rstrip("-")
    return text or "ziel"


def is_valid_id(value: str) -> bool:
    return bool(ID_RE.match(value))


def fingerprint(svc: RaopService) -> Fingerprint:
    return Fingerprint(
        display_name=unicodedata.normalize("NFC", svc.display_name).casefold(),
        port=svc.port,
        hostname=unicodedata.normalize("NFC", svc.hostname).rstrip(".").casefold(),
        prefix=unicodedata.normalize("NFC", svc.prefix).casefold(),
    )


def matching_features(a: Fingerprint, b: Fingerprint) -> frozenset[str]:
    """Gleiche Merkmale: ``display_name``, ``prefix`` (stark), ``hostname``, ``port`` (schwach).

    Präfix und Rechnername zählen nur, wenn beide nicht leer sind (Nach-Review S1-8); Port zählt nicht, wenn
    er ein Standard-Port (5000/7000) ist.
    """
    out = set()
    if a.display_name == b.display_name:
        out.add("display_name")
    if a.prefix and b.prefix and a.prefix == b.prefix:
        out.add("prefix")
    if a.hostname and b.hostname and a.hostname == b.hostname:
        out.add("hostname")
    if a.port == b.port and a.port not in COMMON_PORTS:
        out.add("port")
    return frozenset(out)


STRONG_FEATURES = frozenset({"display_name", "prefix"})


def score(a: Fingerprint, b: Fingerprint) -> int:
    """Wiedererkennungs-Wert: Anzahl gleicher Merkmale, aber 0 ohne starkes Merkmal (Name ohne Präfix/Präfix).

    Rechnername + Port allein reichen nicht: ein neuer Player auf einem frei gewordenen Port desselben
    Rechners ist ein anderes Ziel. Ebenso Name + Standard-Port 7000 (fremde „Küche“).
    """
    feats = matching_features(a, b)
    return len(feats) if feats & STRONG_FEATURES else 0


def changes(old: Fingerprint, new: Fingerprint) -> tuple[tuple[str, str, str], ...]:
    """Geänderte Merkmale (Feld, vorher, nachher) eines wiedererkannten Ziels."""
    out = []
    for name in ("display_name", "hostname", "port", "prefix"):
        before, after = str(getattr(old, name)), str(getattr(new, name))
        if before != after:
            out.append((name, before, after))
    return tuple(out)


def unique_id(base: str, taken: set[str]) -> TargetId:
    if base not in taken:
        return TargetId(base)
    n = 2
    while True:
        suffix = f"-{n}"
        candidate = base[: MAX_LEN - len(suffix)].rstrip("-") + suffix
        if candidate not in taken:
            return TargetId(candidate)
        n += 1


@dataclass(frozen=True, slots=True)
class IdentityResult:
    ids: Mapping[str, TargetId]  # Dienstname → Ziel-ID
    matched: Mapping[str, TargetId] = field(default_factory=dict)  # nur wiedererkannte
    ambiguous: tuple[str, ...] = ()  # Dienstnamen mit Gleichstand zweier bekannter Ziele
    #: wiedererkannt, aber mit geänderten Merkmalen: Dienstname → ((Feld, vorher, nachher), …)
    changed: Mapping[str, tuple[tuple[str, str, str], ...]] = field(default_factory=dict)


def assign_ids(
    services: Sequence[RaopService],
    known: Sequence[KnownTarget],
    *,
    reserved: Iterable[str] = (),
) -> IdentityResult:
    """Ziel-IDs vergeben: bekannte Ziele wiedererkennen (≥ 2 gleiche Merkmale, davon ≥ 1 starkes), sonst neue Slugs.

    ``reserved``: IDs eigener Ziele aus der Config; ein gefundenes Ziel mit gleichem Slug bekommt den Zusatz.
    Jedes bekannte Ziel wird höchstens einmal vergeben (absteigend nach Trefferzahl). Gleichstand zweier
    bekannter Ziele für einen Dienst → ``ambiguous``, der Dienst bekommt eine neue ID (nichts raten).
    """
    fps = {s.service_name: fingerprint(s) for s in services}
    pairs: list[tuple[int, str, int]] = []  # (score, service_name, known_index)
    ambiguous: set[str] = set()
    for svc in services:
        scores = [(score(fps[svc.service_name], k.fingerprint), i) for i, k in enumerate(known)]
        good = [(s, i) for s, i in scores if s >= MIN_MATCHES]
        if not good:
            continue
        best = max(s for s, _ in good)
        if sum(1 for s, _ in good if s == best) > 1:
            ambiguous.add(svc.service_name)
            continue
        pairs.extend((s, svc.service_name, i) for s, i in good)

    pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
    matched: dict[str, TargetId] = {}
    used_known: set[int] = set()
    for _s, name, idx in pairs:
        if name in matched or idx in used_known:
            continue
        matched[name] = known[idx].id
        used_known.add(idx)

    taken: set[str] = {str(k.id) for k in known} | {str(r) for r in reserved}
    # Reservierte IDs gewinnen auch gegen wiedererkannte gefundene Ziele.
    # Reihenfolge für Slug-Kollisionen ohne Präfix (der kann sich ändern), damit IDs stabil bleiben.
    ids: dict[str, TargetId] = {}
    order = sorted(
        services,
        key=lambda s: (
            fps[s.service_name].display_name,
            fps[s.service_name].hostname,
            s.port,
            s.service_name,
        ),
    )
    for svc in order:
        name = svc.service_name
        if name in matched and str(matched[name]) not in {str(r) for r in reserved}:
            ids[name] = matched[name]
            continue
        new = unique_id(slugify(svc.display_name), taken)
        taken.add(new)
        ids[name] = new
    final = {k: v for k, v in matched.items() if ids.get(k) == v}
    by_id = {str(k.id): k for k in known}
    changed = {
        name: diff
        for name, tid in sorted(final.items())
        if (diff := changes(by_id[str(tid)].fingerprint, fps[name]))
    }
    return IdentityResult(ids=ids, matched=final, ambiguous=tuple(sorted(ambiguous)), changed=changed)
