"""Ziele aus- und einblenden (S2-9, Julian 05.12.: „Ziele per Häkchen“). Rein, ohne gi, offline testbar.

Ausgeblendet = **kein Ausgang** (Konzept Abschnitt 0): das Ziel bekommt keine Regel 1, und Regel 2/3 schließen
seinen Dienstnamen aus (``services.discover.plan_rules``). Im Statusbericht bleibt es mit ``hidden=True`` (Etikett
``hidden``), damit das Fenster es grau zeigen und wieder einschalten kann.

Gespeichert wird nur in ``settings.yaml`` unter ``rules.hide_ids`` (ADR-0003: das Programm schreibt nur dort).
Was ``config.yaml`` ausblendet (``rules.hide_ids`` oder ein Glob in ``rules.hide``) oder ein Glob in
``settings.yaml`` ausblendet, lässt sich hier **nicht** einblenden; das meldet :class:`VisibilityChange` unter
``locked`` (Grund ``config`` bzw. ``pattern``), das Fenster zeigt solche Häkchen schreibgeschützt.

Wirksam wird eine Änderung erst durch ``apply`` (nur der eigene Suchdienst startet neu, nie PipeWire,
ADR-0005). Das macht der Aufrufer (CLI: ``--yes`` ohne ``--no-apply``; Fenster: nach dem Speichern).
"""

from __future__ import annotations

import fnmatch
import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from pwairplay.config import Config, LoadResult, edit_hide_ids, load, merge, preview_settings, update_settings
from pwairplay.errors import ConfigInvalid, ConfigTooNew, NoMusicAssistantTargets
from pwairplay.i18n import _
from pwairplay.model import Found, KnownTarget, Target

if TYPE_CHECKING:
    from pwairplay.system.context import SystemContext

LockReason = Literal["config", "pattern", "invalid"]

#: Music Assistant hängt an jeden seiner AirPlay-Ausgänge „ | Music Assistant“ an den Anzeigenamen
#: (Fixture 05.12.: „Onkyo TX-NR575E E6C195 | Music Assistant“). TXT-Einträge unterscheiden sich nicht
#: (``am=ShairportSync`` wie bei shairport-sync direkt), deshalb ist der Name das einzige Merkmal.
MA_SUFFIX_RE = re.compile(r"\|\s*music\s+assistant\s*$", re.IGNORECASE)


def is_music_assistant(target: Target) -> bool:
    """Läuft das Ziel über Music Assistant? Erkennung über den Anzeigenamen aus mDNS (vor ``rename``)."""
    for text in (target.service_name, target.name):
        if text and MA_SUFFIX_RE.search(unicodedata.normalize("NFC", text)):
            return True
    return False


#: AirCast/AirConnect-Brücke (Chromecast → AirPlay): Rechnername enthält „aircast“ (live 06.12.:
#: ``<hex>-aircast.local``), und der Anzeigename trägt oft ein „+“ am Ende („Onkyo TX-NR575E E6C195+“).
#: Nur als eigenes Label des Rechnernamens (``…-aircast.local``, ``aircast.local``), nicht als beliebiger Teil.
AIRCAST_HOST_RE = re.compile(r"(^|[.-])aircast(\.|$)", re.IGNORECASE)
#: Originale aus ``state.json`` zählen nur, wenn sie höchstens so lange nicht mehr gesehen wurden.
KNOWN_ORIGINAL_MAX_AGE = timedelta(days=30)


def _bridge_like(t: Target) -> bool:
    return bool(t.hostname and AIRCAST_HOST_RE.search(t.hostname)) or _display_name(t).rstrip().endswith("+")


def _twin_key(name: str) -> str:
    return _norm(name).rstrip().rstrip("+").rstrip()


def bridge_duplicates(
    targets: Sequence[Target], known: Iterable[KnownTarget] = (), *, now: datetime | None = None
) -> list[Target]:
    """Ziele, die nur ein **Brücken-Duplikat** eines schon vorhandenen Geräts sind (S3-1).

    Brücke = Rechnername enthält ``aircast`` **oder** der Anzeigename endet auf ``+``. Duplikat = es gibt ein
    anderes Ziel (gefunden oder von Hand), das selbst keine Brücke ist, mit gleichem Anzeigenamen ohne ``+``
    (ohne Groß/Klein), oder ein solches bekanntes Ziel in ``state.json`` (``known``: das Original ist gerade im
    Standby; nur mit ``last_seen`` höchstens :data:`KNOWN_ORIGINAL_MAX_AGE` vor ``now``, ohne ``now`` keine). Eine
    Brücke **ohne** Original ist der einzige Weg zu ihrem Gerät und gilt nicht als Duplikat."""
    originals: dict[str, set[str]] = {}
    for t in targets:
        if not _bridge_like(t):
            originals.setdefault(_twin_key(_display_name(t)), set()).add(str(t.id))
    for kt in known:
        if now is None or now - kt.last_seen > KNOWN_ORIGINAL_MAX_AGE:
            continue
        fp = kt.fingerprint
        if AIRCAST_HOST_RE.search(fp.hostname) or fp.display_name.rstrip().endswith("+"):
            continue
        originals.setdefault(_twin_key(fp.display_name), set()).add(str(kt.id))
    return [
        t
        for t in targets
        if t.found == Found.FOUND
        and _bridge_like(t)
        and bool(originals.get(_twin_key(_display_name(t)), set()) - {str(t.id)})
    ]


@dataclass(frozen=True, slots=True)
class TargetVisibility:
    """Eine Zeile im Bereich „Ziele“ des Fensters."""

    id: str
    name: str
    hidden: bool
    via_music_assistant: bool
    locked: LockReason | None  # None = Häkchen bedienbar


@dataclass(frozen=True, slots=True)
class VisibilityChange:
    """Ergebnis von :func:`set_hidden`, :func:`only_music_assistant`, :func:`show_all`."""

    before: frozenset[str]  # rules.hide_ids in settings.yaml vorher
    after: frozenset[str]  # … nachher (bzw. nach dem Probelauf)
    locked: dict[str, LockReason] = field(default_factory=dict)  # nicht änderbar (nur bei „einblenden“)
    unknown: tuple[str, ...] = ()  # IDs, die im Bericht nicht vorkommen (trotzdem gespeichert)
    written: bool = False  # settings.yaml geschrieben (False im Probelauf oder ohne Änderung)
    dry_run: bool = False

    @property
    def changed(self) -> bool:
        return self.before != self.after

    @property
    def hidden_now(self) -> frozenset[str]:
        return self.after - self.before

    @property
    def shown_now(self) -> frozenset[str]:
        return self.before - self.after


# ---------------------------------------------------------------- Lesen


def _settings_ids(loaded: LoadResult) -> frozenset[str]:
    return frozenset((loaded.settings.get("rules") or {}).get("hide_ids", ()))


def _config_ids(loaded: LoadResult) -> frozenset[str]:
    return frozenset((loaded.user.get("rules") or {}).get("hide_ids", ()))


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _display_name(t: Target) -> str:
    if t.service_name:
        return t.service_name.partition("@")[2] if "@" in t.service_name else t.service_name
    return t.name


def _lock_reason(t: Target, loaded: LoadResult) -> LockReason | None:
    """Warum sich das Häkchen nicht bedienen lässt: in config.yaml (``config``), sonst ausgeblendet, aber nicht über
    settings.yaml-IDs (also durch ein Muster in ``rules.hide``, ``pattern``), sonst None."""
    tid = str(t.id)
    if tid in _config_ids(loaded):
        return "config"
    if t.hidden and tid not in _settings_ids(loaded):
        return "pattern"
    patterns = loaded.config.rules.hide
    if t.found != Found.MANUAL and any(
        fnmatch.fnmatchcase(_norm(_display_name(t)), _norm(p)) for p in patterns
    ):
        return "pattern"
    return None


def _require_ok(loaded: LoadResult) -> None:
    for ci in loaded.errors:
        detail = ci.params.get("detail") or ci.params.get("file") or ci.code
        if ci.code == "config_too_new":
            raise ConfigTooNew(detail, **{k: v for k, v in ci.params.items() if k != "detail"})
        raise ConfigInvalid(detail, **{k: v for k, v in ci.params.items() if k != "detail"})


def hidden_ids(ctx: SystemContext) -> frozenset[str]:
    """Alle per ID ausgeblendeten Ziele (``rules.hide_ids`` aus config.yaml ∪ settings.yaml).

    Per Glob ausgeblendete stehen nicht darin; die zeigt ``Target.hidden`` im Statusbericht."""
    return frozenset(load(ctx.paths).config.rules.hide_ids)


def visibility(ctx: SystemContext, targets: Sequence[Target]) -> list[TargetVisibility]:
    """Zeilen für den Bereich „Ziele“: ausgeblendet?, über Music Assistant?, schreibgeschützt (warum)?

    Ist config.yaml oder settings.yaml fehlerhaft, sind alle Zeilen ``locked="invalid"`` (Speichern würde
    ohnehin verweigert)."""
    loaded = load(ctx.paths)
    invalid = not loaded.ok
    return [
        TargetVisibility(
            id=str(t.id),
            name=t.name,
            hidden=t.hidden,
            via_music_assistant=is_music_assistant(t),
            locked="invalid" if invalid else _lock_reason(t, loaded),
        )
        for t in targets
    ]


# ---------------------------------------------------------------- Schreiben


def _run(
    ctx: SystemContext, fn: Callable[[frozenset[str]], Iterable[str]], dry_run: bool
) -> tuple[frozenset[str], frozenset[str], bool]:
    """``fn`` unter der Sperre auf die frisch gelesenen ``hide_ids`` anwenden. Rückgabe: (vorher, nachher,
    geschrieben). Probelauf: gleiche Prüfungen, nichts schreiben."""
    seen: dict[str, frozenset[str]] = {}

    def recorder(cur: frozenset[str]) -> frozenset[str]:
        after = frozenset(fn(cur))
        seen["before"], seen["after"] = cur, after
        return after

    change = edit_hide_ids(recorder)
    if dry_run:
        preview_settings(ctx.paths, change)
        written = False
    else:
        written = update_settings(ctx.paths, change)
    return seen["before"], seen["after"], written


def set_hidden(
    ctx: SystemContext,
    ids: Iterable[str],
    hidden: bool,
    *,
    targets: Sequence[Target] = (),
    dry_run: bool = False,
) -> VisibilityChange:
    """Ziele per ID aus- (``hidden=True``) oder einblenden. Schreibt nur ``settings.yaml``, **relativ** zum frisch
    gelesenen Stand (gleichzeitige Änderungen bleiben erhalten).

    ``targets`` (aus dem letzten Statusbericht) dient nur zum Melden unbekannter IDs und gesperrter Ziele;
    leer → keine solche Prüfung. Ungültige IDs (nicht ``^[a-z0-9][a-z0-9-]{0,47}$``) → :class:`ConfigInvalid`.
    """
    loaded = load(ctx.paths)
    _require_ok(loaded)
    wanted = frozenset(dict.fromkeys(str(i) for i in ids))
    by_id = {str(t.id): t for t in targets}
    locked: dict[str, LockReason] = {}
    if not hidden:
        for i in sorted(wanted):
            t = by_id.get(i)
            if i in _config_ids(loaded):
                locked[i] = "config"
            elif t is not None and (reason := _lock_reason(t, loaded)) is not None:
                locked[i] = reason
    unknown = tuple(sorted(i for i in wanted if targets and i not in by_id))
    fn: Callable[[frozenset[str]], Iterable[str]] = (
        (lambda cur: cur | wanted) if hidden else (lambda cur: cur - wanted)
    )
    before, after, written = _run(ctx, fn, dry_run)
    return VisibilityChange(before, after, locked, unknown, written, dry_run)


def only_music_assistant(
    ctx: SystemContext, targets: Sequence[Target], *, dry_run: bool = False, force: bool = False
) -> VisibilityChange:
    """Schnellwahl „nur über Music Assistant“: alle Direktwege aus, alle MA-Ziele an.

    Direktweg = jedes Ziel im Bericht, das nicht über MA läuft (auch eigene Ziele aus ``targets``). Ziele, die
    gerade nicht im Bericht stehen, behalten ihren Zustand. MA-Ziele, die config.yaml oder ein Glob ausblendet,
    bleiben aus (``locked``). Ist kein MA-Ziel im Bericht (MA aus?), würde alles ausgeblendet →
    :class:`NoMusicAssistantTargets`, außer mit ``force``."""
    loaded = load(ctx.paths)
    _require_ok(loaded)
    ma = frozenset(str(t.id) for t in targets if is_music_assistant(t))
    if not ma and not force:
        raise NoMusicAssistantTargets(
            _(
                "Kein Ziel über Music Assistant gefunden (läuft Music Assistant?). Sonst würden alle Lautsprecher "
                "ausgeblendet; trotzdem: mit --force."
            )
        )
    direct = frozenset(str(t.id) for t in targets) - ma
    locked: dict[str, LockReason] = {}
    for t in targets:
        if str(t.id) in ma and (reason := _lock_reason(t, loaded)) is not None:
            locked[str(t.id)] = reason
    before, after, written = _run(ctx, lambda cur: (cur - ma) | direct, dry_run)
    return VisibilityChange(before, after, locked, (), written, dry_run)


def show_all(
    ctx: SystemContext, *, targets: Sequence[Target] = (), dry_run: bool = False
) -> VisibilityChange:
    """Alles einblenden, was das Programm ausgeblendet hat (``rules.hide_ids`` in settings.yaml leeren).

    Ausblendungen aus config.yaml und Globs bleiben; mit ``targets`` werden sie unter ``locked`` gemeldet."""
    loaded = load(ctx.paths)
    _require_ok(loaded)
    locked: dict[str, LockReason] = {}
    for t in targets:
        if t.hidden and (reason := _lock_reason(t, loaded)) is not None:
            locked[str(t.id)] = reason
    before, after, written = _run(ctx, lambda _cur: (), dry_run)
    return VisibilityChange(before, after, locked, (), written, dry_run)


def config_after(ctx: SystemContext, change: VisibilityChange) -> Config:
    """Wirksame Config nach ``change`` (auch im Probelauf, ohne zu schreiben): für Vorschau und apply."""
    loaded = load(ctx.paths)
    _require_ok(loaded)
    settings = dict(loaded.settings)
    settings["rules"] = {**(settings.get("rules") or {}), "hide_ids": tuple(sorted(change.after))}
    cfg, _issues = merge(loaded.user, settings)
    return cfg
