"""Texte für Issue-Codes und Anzeige-Codes (gettext, Quelle deutsch). Codes bleiben stabil, Texte nicht."""

from __future__ import annotations

from collections.abc import Mapping

from pwairplay.i18n import N_, _

ISSUE_TEXTS: Mapping[str, str] = {
    "pipewire_unavailable": N_("PipeWire ist nicht erreichbar ({detail})."),
    "avahi_unavailable": N_("Avahi ist nicht erreichbar, es werden keine Geräte gefunden ({detail})."),
    "legacy_main_discover": N_("raop-discover läuft noch im Haupt-PipeWire und erzeugt eigene Ausgänge."),
    "legacy_service": N_("Alter Zusatzdienst {unit} erzeugt eigene AirPlay-Ausgänge."),
    "duplicate_output": N_("Ziel hat {count} Ausgänge."),
    "unmapped_output": N_("Ausgang {node_name} gehört zu keinem gefundenen Ziel."),
    "output_bad_address": N_("Ausgang {node_name} nutzt die unbrauchbare Adresse {address} ({reason})."),
    "address_unusable": N_("Keine brauchbare Adresse gefunden."),
    "address_candidates": N_("Mehrere brauchbare Adressen: {candidates}."),
    "manual_address_invalid": N_("Von Hand eingetragene Adresse {address} ist unbrauchbar ({reason})."),
    "manual_address_differs": N_(
        "Von Hand eingetragene Adresse {address} weicht von mDNS ab ({records}). Eintrag veraltet?"
    ),
    "identity_ambiguous": N_(
        "Ziel {service_name} passt gleich gut zu zwei bekannten Zielen, neue ID vergeben."
    ),
    "identity_recognized": N_("Ziel {service_name} wiedererkannt, Merkmale geändert: {changes}."),
    "config_not_loaded": N_("{path} wird von dieser Version noch nicht ausgewertet (Standardwerte aktiv)."),
    "config_invalid": N_("Konfiguration ungültig: {detail}"),
    "config_too_new": N_(
        "{file} hat Version {version}, unterstützt ist {supported}: nur lesen, apply und Speichern gesperrt."
    ),
    "config_version_missing": N_("{file}: version fehlt, wird als 1 gelesen."),
    "unknown_key": N_("{file}: unbekannter Schlüssel {key} (wird ignoriert)."),
    "overridden_by_config": N_("{path} aus settings.yaml wird durch config.yaml überstimmt."),
}

REASON_TEXTS: Mapping[str, str] = {
    "link_local": N_("link-lokal (fe80)"),
    "local": N_("eigene Adresse dieses Rechners"),
    "own_bridge": N_("eigenes Bridge-/Docker-Netz"),
    "via_gateway": N_("nur über das Gateway erreichbar"),
    "ipv6_disabled": N_("IPv6 abgeschaltet"),
    "no_route": N_("keine Route"),
    "not_unicast": N_("keine Einzeladresse (Multicast/Broadcast)"),
}

LABEL_TEXTS: Mapping[str, str] = {
    "streaming": N_("streamt"),
    "paused": N_("Pause"),
    "ready": N_("bereit"),
    "busy": N_("belegt"),
    "unreachable": N_("nicht erreichbar"),
    "missing": N_("kein Ausgang"),
    "hidden": N_("ausgeblendet"),
    "error": N_("Fehler"),
}

OUTPUT_STATE_TEXTS: Mapping[str, str] = {
    "missing": N_("fehlt"),
    "ready": N_("bereit"),
    "idle": N_("Leerlauf"),
    "streaming": N_("streamt"),
    "error": N_("Fehler"),
}

OWNER_TEXTS: Mapping[str, str] = {
    "own": N_("eigener Discover-Prozess"),
    "legacy-main": N_("alt: Haupt-PipeWire"),
    "legacy-service": N_("alt: Zusatzdienst"),
    "unknown": N_("unbekannt"),
}

ADDRESS_STATE_TEXTS: Mapping[str, str] = {
    "ok": N_("ok"),
    "repaired": N_("repariert"),
    "manual": N_("von Hand"),
    "unusable": N_("unbrauchbar"),
}


class _Safe(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def text(table: Mapping[str, str], code: str) -> str:
    src = table.get(code)
    return _(src) if src is not None else code


def issue_message(code: str, params: Mapping[str, str]) -> str:
    src = ISSUE_TEXTS.get(code)
    if src is None:
        return code
    p = dict(params)
    if "reason" in p:
        p["reason"] = text(REASON_TEXTS, p["reason"])
    return _(src).format_map(_Safe(p))
