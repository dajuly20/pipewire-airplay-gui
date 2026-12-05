"""Avahi über D-Bus mit Gio.DBus (ADR-0001 Abschnitt 2). Kein avahi-browse, keine Threads.

Ablauf ``browse_raop``:
1. ``signal_subscribe`` auf ``org.freedesktop.Avahi.ServiceBrowser``, dann ``Server2.ServiceBrowserPrepare``
   und ``ServiceBrowser.Start`` (kein Signal geht verloren; Avahi 0.8/API 516 hat Server2, Fixture
   ``avahi-dbus.txt``). Rückfall ohne Server2: ``Server.ServiceBrowserNew``; Signale vor der Antwort werden
   dann gepuffert (Abo ohne Pfadfilter).
2. Je ``ItemNew``: ``Server.ResolveService(..., aprotocol=-1)`` → eine RaopAnnouncement je Schnittstelle/Protokoll.
3. ``AllForNow`` → fertig, sobald alle Auflösungen zurück sind (höchstens 3 s danach); Zeitlimit → fertig
   mit dem, was da ist.
``host_records``: ``RecordBrowserPrepare(-1, -1, host, IN, A)`` + Start (Rückfall ``RecordBrowserNew``) → alle
IPv4-Adressen des Rechners. Nicht ``ResolveHostName``: liefert nur eine, oft die falsche (music.local →
172.17.0.1 über Kabel).

Regeln (Review S1-5): alle Aufrufe mit ``NO_AUTO_START`` (ein lesendes ``status`` startet avahi-daemon nicht per
D-Bus-Aktivierung). Rückfall Prepare → New nur bei ``UnknownMethod``/``UnknownInterface``. Ein Browser, der erst
nach Ende (Zeitlimit/Abbruch) entsteht, wird sofort wieder freigegeben; späte Antworten ändern das Ergebnis nicht.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from pwairplay.errors import AvahiUnavailable  # noqa: E402
from pwairplay.model import RaopAnnouncement  # noqa: E402
from pwairplay.system.ops import Loop, Op  # noqa: E402

AVAHI = "org.freedesktop.Avahi"
SERVER_IFACE = "org.freedesktop.Avahi.Server"
SERVER2_IFACE = "org.freedesktop.Avahi.Server2"
BROWSER_IFACE = "org.freedesktop.Avahi.ServiceBrowser"
RECORD_IFACE = "org.freedesktop.Avahi.RecordBrowser"
RAOP_TYPE = "_raop._tcp"
IF_UNSPEC = -1
PROTO_UNSPEC = -1
PROTO_INET = 0
DNS_CLASS_IN = 1
DNS_TYPE_A = 1
CALL_TIMEOUT_MS = 5000
RESOLVE_GRACE_S = 3.0
#: Nur bei diesen D-Bus-Fehlern auf ``Server.<kind>New`` zurückfallen (Avahi ohne Server2).
FALLBACK_ERRORS = frozenset(
    {"org.freedesktop.DBus.Error.UnknownMethod", "org.freedesktop.DBus.Error.UnknownInterface"}
)


def dbus_error_name(err: Any) -> str | None:
    """D-Bus-Fehlername eines GLib.Error (z. B. ``org.freedesktop.DBus.Error.UnknownMethod``) oder None."""
    try:
        name = Gio.DBusError.get_remote_error(err)
    except (TypeError, AttributeError):
        name = None
    if name:
        return str(name)
    for code, dname in (
        (Gio.DBusError.UNKNOWN_METHOD, "org.freedesktop.DBus.Error.UnknownMethod"),
        (Gio.DBusError.UNKNOWN_INTERFACE, "org.freedesktop.DBus.Error.UnknownInterface"),
        (Gio.DBusError.SERVICE_UNKNOWN, "org.freedesktop.DBus.Error.ServiceUnknown"),
    ):
        if err.matches(Gio.DBusError.quark(), code):
            return dname
    return None


def _ifname(index: int) -> str:
    try:
        return socket.if_indextoname(index)
    except OSError:
        return str(index)


def _txt(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in raw or ():
        text = bytes(item).decode("utf-8", errors="replace")
        key, sep, value = text.partition("=")
        out[key] = value if sep else ""
    return out


class _SignalCollector:
    """Abo auf ein Avahi-Browser-Interface ohne Pfadfilter; puffert Signale, bis der Pfad bekannt ist."""

    def __init__(self, bus: Any, interface: str) -> None:
        self._bus = bus
        self._buffer: list[tuple[str, str, tuple[Any, ...]]] = []
        self._path: str | None = None
        self._handler: Callable[[str, tuple[Any, ...]], None] | None = None
        self._sub = bus.signal_subscribe(
            AVAHI, interface, None, None, None, Gio.DBusSignalFlags.NONE, self._on_signal
        )

    def _on_signal(self, _bus: Any, _sender: Any, path: str, _iface: str, name: str, params: Any) -> None:
        args = tuple(params.unpack())
        if self._path is None:
            self._buffer.append((path, name, args))
        elif path == self._path and self._handler is not None:
            self._handler(name, args)

    def attach(self, path: str, handler: Callable[[str, tuple[Any, ...]], None]) -> None:
        self._path = path
        self._handler = handler
        buffered, self._buffer = self._buffer, []
        for p, name, args in buffered:
            if p == path:
                handler(name, args)

    def close(self) -> None:
        if self._sub:
            self._bus.signal_unsubscribe(self._sub)
            self._sub = 0
        self._handler = None


class AvahiDBus:
    """AvahiClient über den System-Bus (Gio.DBus)."""

    def __init__(self, loop: Loop, bus: Any | None = None) -> None:
        self._loop = loop
        self._bus = bus

    # -- Hilfen
    def _get_bus(self) -> Any:
        if self._bus is None:
            try:
                self._bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            except GLib.Error as err:
                raise AvahiUnavailable(err.message) from err
        return self._bus

    def _call(
        self, path: str, iface: str, method: str, params: Any, reply: str | None
    ) -> Op[tuple[Any, ...]]:
        op: Op[tuple[Any, ...]] = Op()
        bus = self._get_bus()

        def done(b: Any, res: Any) -> None:
            try:
                value = b.call_finish(res)
            except GLib.Error as err:
                op.set_exception(
                    AvahiUnavailable(err.message, method=method, dbus_error=dbus_error_name(err) or "")
                )
                return
            op.set_result(tuple(value.unpack()) if value is not None else ())

        bus.call(
            AVAHI,
            path,
            iface,
            method,
            params,
            GLib.VariantType.new(reply) if reply else None,
            Gio.DBusCallFlags.NO_AUTO_START,
            CALL_TIMEOUT_MS,
            None,
            done,
        )
        return op

    def _free(self, path: str, iface: str) -> None:
        # Browser freigeben; Antwort egal (bei Fehler hat Avahi ihn ohnehin verworfen).
        self._call(path, iface, "Free", None, None).add_done(lambda _o: None)

    def _start_browser(
        self,
        kind: str,
        iface: str,
        signature: str,
        args: tuple[Any, ...],
        collector: _SignalCollector,
        on_signal: Callable[[str, tuple[Any, ...]], None],
    ) -> Op[str]:
        """Browser anlegen: Server2.<kind>Prepare + Start; ohne Server2 Rückfall auf Server.<kind>New.

        Wird die zurückgegebene Op vorher abgebrochen (``cancel``), gibt jede danach eintreffende Antwort den
        Browser sofort per ``Free`` frei. Schlägt ``Start`` fehl, wird der vorbereitete Browser ebenfalls frei.
        """
        out: Op[str] = Op()

        def started(o: Op[tuple[Any, ...]], path: str) -> None:
            exc = o.exception()
            if out.done() or exc is not None:
                self._free(path, iface)
            if exc is not None:
                out.set_exception(exc)
            else:
                out.set_result(path)

        def prepared(o: Op[tuple[Any, ...]]) -> None:
            exc = o.exception()
            if exc is not None:
                if out.done():
                    return
                if isinstance(exc, AvahiUnavailable) and exc.params.get("dbus_error") in FALLBACK_ERRORS:
                    self._call(
                        "/", SERVER_IFACE, f"{kind}New", GLib.Variant(signature, args), "(o)"
                    ).add_done(created)
                else:
                    out.set_exception(exc)
                return
            path = str(o.result()[0])
            if out.done():
                self._free(path, iface)
                return
            collector.attach(path, on_signal)
            self._call(path, iface, "Start", None, None).add_done(lambda s: started(s, path))

        def created(o: Op[tuple[Any, ...]]) -> None:
            exc = o.exception()
            if exc is not None:
                out.set_exception(exc)
                return
            path = str(o.result()[0])
            if out.done():
                self._free(path, iface)
                return
            collector.attach(path, on_signal)
            out.set_result(path)

        self._call("/", SERVER2_IFACE, f"{kind}Prepare", GLib.Variant(signature, args), "(o)").add_done(
            prepared
        )
        return out

    # -- Schnittstelle AvahiClient
    def browse_raop(self, *, timeout: float) -> Op[list[RaopAnnouncement]]:
        result: Op[list[RaopAnnouncement]] = Op()
        try:
            bus = self._get_bus()
        except AvahiUnavailable as err:
            return Op.failed(err)
        collector = _SignalCollector(bus, BROWSER_IFACE)
        found: list[RaopAnnouncement] = []
        pending = [0]
        all_for_now = [False]
        closed = [False]
        browser_path: list[str | None] = [None]
        grace: list[Any] = []
        start: list[Op[str]] = []

        def finish(exc: BaseException | None = None) -> None:
            if closed[0]:
                return
            closed[0] = True
            handle.cancel()
            for g in grace:
                g.cancel()
            collector.close()
            if browser_path[0]:
                self._free(browser_path[0], BROWSER_IFACE)
            for s in start:
                s.cancel()  # später eintreffender Browser wird in _start_browser freigegeben
            if exc is not None:
                result.set_exception(exc)
            else:
                result.set_result(list(found))  # Kopie: späte Antworten ändern das Ergebnis nicht

        def maybe_done() -> None:
            if all_for_now[0] and pending[0] == 0:
                finish()

        def resolved(o: Op[tuple[Any, ...]]) -> None:
            if closed[0]:
                return  # späte ResolveService-Antwort nach Zeitlimit/Abbruch
            pending[0] -= 1
            if o.exception() is None:
                (iface, proto, name, _type, _domain, host, aproto, address, port, txt, _flags) = o.result()
                found.append(
                    RaopAnnouncement(
                        interface=_ifname(int(iface)),
                        protocol="IPv6" if int(proto) == 1 else "IPv4",
                        service_name=str(name),
                        hostname=str(host),
                        address=str(address),
                        port=int(port),
                        txt=_txt(txt),
                    )
                )
            maybe_done()

        def on_signal(name: str, args: tuple[Any, ...]) -> None:
            if closed[0]:
                return
            if name == "ItemNew":
                iface, proto, sname, stype, domain, _flags = args
                pending[0] += 1
                self._call(
                    "/",
                    SERVER_IFACE,
                    "ResolveService",
                    GLib.Variant("(iisssiu)", (iface, proto, sname, stype, domain, PROTO_UNSPEC, 0)),
                    "(iissssisqaayu)",
                ).add_done(resolved)
            elif name == "AllForNow":
                all_for_now[0] = True
                maybe_done()
                if not closed[0]:
                    # Einzelne Auflösungen (oft IPv6-Einträge) hängen bis zum Avahi-Zeitlimit;
                    # nach AllForNow nur noch kurz warten.
                    grace.append(self._loop.call_later(RESOLVE_GRACE_S, finish))
            elif name == "Failure":
                finish(AvahiUnavailable(str(args[0]) if args else "Failure"))

        def created(o: Op[str]) -> None:
            exc = o.exception()
            if exc is not None:
                finish(exc)
                return
            if closed[0]:  # zu spät: sofort freigeben (Review S1-5, Browser-Leck)
                self._free(o.result(), BROWSER_IFACE)
                return
            browser_path[0] = o.result()

        handle = self._loop.call_later(timeout, finish)
        op = self._start_browser(
            "ServiceBrowser",
            BROWSER_IFACE,
            "(iissu)",
            (IF_UNSPEC, PROTO_UNSPEC, RAOP_TYPE, "", 0),
            collector,
            on_signal,
        )
        start.append(op)
        op.add_done(created)
        result.set_cancel_handler(lambda: finish())
        return result

    def host_records(self, hostname: str, *, timeout: float) -> Op[tuple[str, ...]]:
        result: Op[tuple[str, ...]] = Op()
        try:
            bus = self._get_bus()
        except AvahiUnavailable as err:
            return Op.failed(err)
        collector = _SignalCollector(bus, RECORD_IFACE)
        addrs: list[str] = []
        path: list[str | None] = [None]
        closed = [False]
        start: list[Op[str]] = []

        def finish(exc: BaseException | None = None) -> None:
            if closed[0]:
                return
            closed[0] = True
            handle.cancel()
            collector.close()
            if path[0]:
                self._free(path[0], RECORD_IFACE)
            for s in start:
                s.cancel()
            if exc is not None:
                result.set_exception(exc)
            else:
                result.set_result(tuple(addrs))

        def on_signal(name: str, args: tuple[Any, ...]) -> None:
            if closed[0]:
                return
            if name == "ItemNew":
                rdata = bytes(args[5])
                if len(rdata) == 4:
                    ip = socket.inet_ntop(socket.AF_INET, rdata)
                    if ip not in addrs:
                        addrs.append(ip)
            elif name == "AllForNow":
                finish()
            elif name == "Failure":
                finish()  # kein A-Record ist kein Fehler des Daemons

        def created(o: Op[str]) -> None:
            exc = o.exception()
            if exc is not None:
                finish(exc)
                return
            if closed[0]:
                self._free(o.result(), RECORD_IFACE)
                return
            path[0] = o.result()

        handle = self._loop.call_later(timeout, finish)
        op = self._start_browser(
            "RecordBrowser",
            RECORD_IFACE,
            "(iisqqu)",
            (IF_UNSPEC, PROTO_UNSPEC, hostname, DNS_CLASS_IN, DNS_TYPE_A, 0),
            collector,
            on_signal,
        )
        start.append(op)
        op.add_done(created)
        result.set_cancel_handler(lambda: finish())
        return result
