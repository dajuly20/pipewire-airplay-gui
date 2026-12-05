"""pw-dump → PwGraph (rein). Liest Nodes, Clients, Module, Links und Standardausgang."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

NODE = "PipeWire:Interface:Node"
CLIENT = "PipeWire:Interface:Client"
MODULE = "PipeWire:Interface:Module"
LINK = "PipeWire:Interface:Link"
METADATA = "PipeWire:Interface:Metadata"
CORE = "PipeWire:Interface:Core"

RAOP_DISCOVER = "libpipewire-module-raop-discover"
RAOP_SINK = "libpipewire-module-raop-sink"


@dataclass(frozen=True, slots=True)
class PwNode:
    id: int
    state: str
    props: Mapping[str, Any]
    volume: float | None  # wie wpctl: Kubikwurzel des Mittels von channelVolumes
    volume_raw: tuple[float, ...]  # channelVolumes roh (linear)
    muted: bool | None
    #: Rechte des lesenden Clients (pw-dump ``permissions``); None = unbekannt
    permissions: tuple[str, ...] | None = None

    @property
    def name(self) -> str:
        return str(self.props.get("node.name") or "")

    @property
    def media_class(self) -> str:
        return str(self.props.get("media.class") or "")

    @property
    def client_id(self) -> int | None:
        v = self.props.get("client.id")
        return int(v) if isinstance(v, int) else None


@dataclass(frozen=True, slots=True)
class PwModule:
    id: int
    name: str
    args: Mapping[str, Any]  # geparst, {} wenn keine JSON-Argumente
    #: Rechte des lesenden Clients auf dieses Objekt (pw-dump ``permissions``, z. B. ("r", "m")); None = unbekannt
    permissions: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class PwGraph:
    version: str | None = None
    nodes: Mapping[int, PwNode] = field(default_factory=dict)
    clients: Mapping[int, Mapping[str, Any]] = field(default_factory=dict)
    modules: Mapping[int, PwModule] = field(default_factory=dict)
    links: tuple[tuple[int, int], ...] = ()  # (output-node-id, input-node-id)
    default_sink: str | None = None
    #: gemerkte Ziele je Stream aus den Metadaten ``default`` (Subjekt = Stream-ID → target.object/target.node)
    stream_targets: Mapping[int, Mapping[str, str]] = field(default_factory=dict)

    def client_pid(self, client_id: int | None) -> int | None:
        """PID des Prozesses hinter dem Client, für die Zuordnung zu Dienst/cgroup.

        ``pipewire.sec.pid`` (vom Server über ``SO_PEERCRED`` gesetzt, nicht fälschbar) geht vor
        ``application.process.id`` (vom Client selbst gemeldet). Bei pipewire-pulse-Clients ist ``sec.pid`` der
        pipewire-pulse-Prozess, nicht die App: für „wem gehört dieser Ausgang“ ist genau das richtig.
        """
        if client_id is None:
            return None
        return client_props_pid(self.clients.get(client_id, {}))

    @property
    def main_pid(self) -> int | None:
        """PID des Haupt-PipeWire (Client mit ``core.daemon``)."""
        for props in self.clients.values():
            if props.get("core.daemon") is True:
                return client_props_pid(props)
        return None

    @property
    def has_main_discover(self) -> bool:
        return any(m.name == RAOP_DISCOVER for m in self.modules.values())


def client_props_pid(props: Mapping[str, Any]) -> int | None:
    """``pipewire.sec.pid`` bevorzugt, sonst ``application.process.id``; nur positive Ganzzahlen."""
    for key in ("pipewire.sec.pid", "application.process.id"):
        v = props.get(key)
        if v is None or isinstance(v, bool):
            continue
        try:
            pid = int(v)
        except (TypeError, ValueError):
            continue
        if pid > 0:
            return pid
    return None


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        val = json.loads(raw)
    except ValueError:
        return {}  # SPA-JSON mit Kommentaren o. ä.: für uns ohne Belang
    return val if isinstance(val, dict) else {}


def _volume(params: Mapping[str, Any]) -> tuple[float | None, tuple[float, ...], bool | None]:
    props = params.get("Props")
    if not isinstance(props, list):
        return None, (), None
    for p in props:
        if isinstance(p, dict) and "channelVolumes" in p:
            raw = tuple(float(v) for v in p.get("channelVolumes") or () if isinstance(v, (int, float)))
            muted = p.get("mute")
            vol = None
            if raw:
                mean = sum(raw) / len(raw)
                vol = round(mean ** (1.0 / 3.0), 3) if mean > 0 else 0.0
            return vol, raw, bool(muted) if isinstance(muted, bool) else None
    return None, (), None


def parse_graph(objects: Sequence[Mapping[str, Any]]) -> PwGraph:
    nodes: dict[int, PwNode] = {}
    clients: dict[int, Mapping[str, Any]] = {}
    modules: dict[int, PwModule] = {}
    links: list[tuple[int, int]] = []
    version: str | None = None
    default_sink: str | None = None
    targets: dict[int, dict[str, str]] = {}
    for o in objects:
        typ = o.get("type")
        oid = o.get("id")
        info = o.get("info")
        if not isinstance(oid, int):
            continue
        if typ == METADATA:
            mprops = (o.get("props") or {}) if isinstance(o.get("props"), dict) else {}
            name = mprops.get("metadata.name")
            for m in o.get("metadata") or ():
                if not isinstance(m, dict) or name not in (None, "default"):
                    continue
                subject = m.get("subject")
                if (
                    m.get("key") in ("target.object", "target.node")
                    and isinstance(subject, int)
                    and subject > 0
                ):
                    targets.setdefault(subject, {})[str(m["key"])] = str(m.get("value"))
                    continue
                if m.get("key") != "default.audio.sink":
                    continue
                val = m.get("value")
                if isinstance(val, dict) and val.get("name"):
                    default_sink = str(val["name"])
            continue
        if not isinstance(info, dict):
            continue
        raw_props = info.get("props")
        props: Mapping[str, Any] = raw_props if isinstance(raw_props, dict) else {}
        if typ == CORE:
            version = str(info["version"]) if info.get("version") else None
        elif typ == NODE:
            vol, raw, muted = _volume(info.get("params") or {})
            nperms = o.get("permissions")
            nodes[oid] = PwNode(
                oid,
                str(info.get("state") or ""),
                props,
                vol,
                raw,
                muted,
                tuple(str(x) for x in nperms) if isinstance(nperms, list) else None,
            )
        elif typ == CLIENT:
            clients[oid] = props
        elif typ == MODULE:
            perms = o.get("permissions")
            modules[oid] = PwModule(
                oid,
                str(info.get("name") or ""),
                _parse_args(info.get("args")),
                tuple(str(x) for x in perms) if isinstance(perms, list) else None,
            )
        elif typ == LINK:
            out_id, in_id = info.get("output-node-id"), info.get("input-node-id")
            if isinstance(out_id, int) and isinstance(in_id, int):
                links.append((out_id, in_id))
    return PwGraph(version, nodes, clients, modules, tuple(links), default_sink, targets)
