"""AvahiDBus mit einem Fake-Bus (nur GLib.Variant/GLib.Error, kein echter D-Bus), Review S1-5 Befund 1 und 2.

Der Fake-Bus antwortet erst, wenn der Test es sagt; so lassen sich verspätete Antworten nach dem Zeitlimit
nachstellen (Browser-Leck, späte ResolveService-Antworten).
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any

import pytest

from pwairplay.errors import AvahiUnavailable
from pwairplay.system.fake import FakeLoop
from pwairplay.system.ops import run_sync

pytestmark = pytest.mark.skipif(importlib.util.find_spec("gi") is None, reason="python3-gi fehlt")

UNKNOWN_METHOD = "org.freedesktop.DBus.Error.UnknownMethod"
BROWSER = "/Client1/ServiceBrowser1"
RECORDS = "/Client1/RecordBrowser1"


@dataclass
class Call:
    path: str
    iface: str
    method: str
    params: Any
    flags: Any
    callback: Any
    reply: Any = None
    error: Any = None
    answered: bool = False


class FakeBus:
    """Nachbau der benutzten Gio.DBusConnection-Methoden: call/call_finish/signal_subscribe/-unsubscribe."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.subs: dict[int, tuple[str, Any]] = {}
        self.unsubscribed: list[int] = []
        self._next = 1

    # -- Gio.DBusConnection
    def call(
        self,
        _name: str,
        path: str,
        iface: str,
        method: str,
        params: Any,
        _reply_type: Any,
        flags: Any,
        _timeout: int,
        _cancellable: Any,
        callback: Any,
    ) -> None:
        self.calls.append(Call(path, iface, method, params, flags, callback))

    def call_finish(self, res: Call) -> Any:
        if res.error is not None:
            raise res.error
        return res.reply

    def signal_subscribe(self, *args: Any) -> int:
        sid = self._next
        self._next += 1
        self.subs[sid] = (args[1], args[6])
        return sid

    def signal_unsubscribe(self, sid: int) -> None:
        self.subs.pop(sid, None)
        self.unsubscribed.append(sid)

    # -- Steuerung durch den Test
    def pending(self, method: str) -> Call:
        return next(c for c in self.calls if c.method == method and not c.answered)

    def answer(self, method: str, reply: Any = None, *, error: Any = None) -> Call:
        c = self.pending(method)
        c.reply, c.error, c.answered = reply, error, True
        c.callback(self, c)
        return c

    def emit(self, path: str, iface: str, name: str, params: Any) -> None:
        for sub_iface, cb in list(self.subs.values()):
            if sub_iface == iface:
                cb(self, "org.freedesktop.Avahi", path, iface, name, params)

    def freed(self) -> list[str]:
        return [c.path for c in self.calls if c.method == "Free"]


def _gi() -> tuple[Any, Any]:
    from gi.repository import Gio, GLib

    return Gio, GLib


def _path(p: str) -> Any:
    _gio, glib = _gi()
    return glib.Variant("(o)", (p,))


def _dbus_error(name: str, msg: str = "x") -> Any:
    gio, _glib = _gi()
    return gio.DBusError.new_for_dbus_error(name, msg)


def _client(bus: FakeBus) -> tuple[Any, FakeLoop]:
    from pwairplay.system.avahi import AvahiDBus

    loop = FakeLoop()
    return AvahiDBus(loop, bus=bus), loop


def _spin(loop: FakeLoop) -> None:
    while loop._soon:  # noqa: SLF001 - nur Aufräum-Rückrufe abarbeiten
        loop.iterate(loop.now())


def test_browser_created_after_timeout_is_freed() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    res = run_sync(av.browse_raop(timeout=1.0), loop, timeout=5)
    assert res == []
    assert bus.unsubscribed  # Signal-Abo beendet
    bus.answer("ServiceBrowserPrepare", _path(BROWSER))  # Antwort kommt nach dem Zeitlimit
    assert bus.freed() == [BROWSER]
    assert not any(c.method == "Start" for c in bus.calls)  # nicht mehr starten


def test_browser_start_after_timeout_is_freed() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=1.0)
    bus.answer("ServiceBrowserPrepare", _path(BROWSER))
    assert run_sync(op, loop, timeout=5) == []
    bus.answer("Start")  # Start-Antwort nach dem Zeitlimit
    assert bus.freed() == [BROWSER]


def test_fallback_new_after_timeout_is_freed() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=1.0)
    bus.answer("ServiceBrowserPrepare", error=_dbus_error(UNKNOWN_METHOD))
    assert run_sync(op, loop, timeout=5) == []
    bus.answer("ServiceBrowserNew", _path(BROWSER))
    assert bus.freed() == [BROWSER]


def test_record_browser_after_timeout_is_freed() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    assert run_sync(av.host_records("music.local", timeout=0.5), loop, timeout=5) == ()
    bus.answer("RecordBrowserPrepare", _path(RECORDS))
    assert bus.freed() == [RECORDS]


def test_late_resolve_does_not_change_result() -> None:
    _gio, glib = _gi()
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=1.0)
    bus.answer("ServiceBrowserPrepare", _path(BROWSER))
    bus.answer("Start")
    item = glib.Variant("(iisssu)", (2, 0, "AA@Küche", "_raop._tcp", "local", 0))
    bus.emit(BROWSER, "org.freedesktop.Avahi.ServiceBrowser", "ItemNew", item)
    res = run_sync(op, loop, timeout=5)
    assert res == []
    assert bus.freed() == [BROWSER]
    reply = glib.Variant(
        "(iissssisqaayu)",
        (2, 0, "AA@Küche", "_raop._tcp", "local", "pi.local", 0, "192.168.1.5", 7000, [b"am=X"], 0),
    )
    bus.answer("ResolveService", reply)
    _spin(loop)
    assert res == []  # zurückgegebene Liste bleibt unverändert


def test_browse_full_run_and_all_for_now() -> None:
    _gio, glib = _gi()
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=5.0)
    bus.answer("ServiceBrowserPrepare", _path(BROWSER))
    # Signal vor Start (gepuffert) und von einem fremden Browser (ignoriert)
    item = glib.Variant("(iisssu)", (2, 0, "AA@Küche", "_raop._tcp", "local", 0))
    bus.emit(BROWSER, "org.freedesktop.Avahi.ServiceBrowser", "ItemNew", item)
    bus.emit("/Client1/ServiceBrowser9", "org.freedesktop.Avahi.ServiceBrowser", "ItemNew", item)
    bus.answer("Start")
    bus.emit(BROWSER, "org.freedesktop.Avahi.ServiceBrowser", "AllForNow", glib.Variant("()", ()))
    assert not op.done()  # Auflösung läuft noch
    bus.answer(
        "ResolveService",
        glib.Variant(
            "(iissssisqaayu)",
            (2, 0, "AA@Küche", "_raop._tcp", "local", "pi.local", 0, "192.168.1.5", 7000, [b"am=X"], 0),
        ),
    )
    (ann,) = run_sync(op, loop, timeout=5)
    assert (ann.service_name, ann.hostname, ann.address, ann.port, ann.txt) == (
        "AA@Küche",
        "pi.local",
        "192.168.1.5",
        7000,
        {"am": "X"},
    )
    assert len([c for c in bus.calls if c.method == "ResolveService"]) == 1
    assert bus.freed() == [BROWSER]


def test_prepare_other_error_no_fallback() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=5.0)
    bus.answer(
        "ServiceBrowserPrepare", error=_dbus_error("org.freedesktop.DBus.Error.ServiceUnknown", "kein Avahi")
    )
    with pytest.raises(AvahiUnavailable) as exc:
        run_sync(op, loop, timeout=5)
    assert exc.value.params["dbus_error"] == "org.freedesktop.DBus.Error.ServiceUnknown"
    assert not any(c.method == "ServiceBrowserNew" for c in bus.calls)


def test_prepare_unknown_method_falls_back_to_new() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.host_records("music.local", timeout=5.0)
    bus.answer("RecordBrowserPrepare", error=_dbus_error(UNKNOWN_METHOD))
    bus.answer("RecordBrowserNew", _path(RECORDS))
    _gio, glib = _gi()
    rdata = glib.Variant("(iisqqayu)", (2, 0, "music.local", 1, 1, bytes([192, 168, 188, 197]), 0))
    bus.emit(RECORDS, "org.freedesktop.Avahi.RecordBrowser", "ItemNew", rdata)
    bus.emit(RECORDS, "org.freedesktop.Avahi.RecordBrowser", "AllForNow", glib.Variant("()", ()))
    assert run_sync(op, loop, timeout=5) == ("192.168.188.197",)
    assert bus.freed() == [RECORDS]


def test_start_failure_frees_prepared_browser() -> None:
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=5.0)
    bus.answer("ServiceBrowserPrepare", _path(BROWSER))
    bus.answer("Start", error=_dbus_error("org.freedesktop.Avahi.BadStateError"))
    with pytest.raises(AvahiUnavailable):
        run_sync(op, loop, timeout=5)
    assert bus.freed() == [BROWSER]


def test_all_calls_use_no_auto_start() -> None:
    gio, _glib = _gi()
    bus = FakeBus()
    av, loop = _client(bus)
    op = av.browse_raop(timeout=1.0)
    bus.answer("ServiceBrowserPrepare", error=_dbus_error(UNKNOWN_METHOD))
    run_sync(op, loop, timeout=5)
    bus.answer("ServiceBrowserNew", _path(BROWSER))
    assert {c.method for c in bus.calls} == {"ServiceBrowserPrepare", "ServiceBrowserNew", "Free"}
    assert all(c.flags == gio.DBusCallFlags.NO_AUTO_START for c in bus.calls)


def test_dbus_error_name() -> None:
    from pwairplay.system.avahi import dbus_error_name

    gio, glib = _gi()
    assert dbus_error_name(_dbus_error(UNKNOWN_METHOD)) == UNKNOWN_METHOD
    assert dbus_error_name(_dbus_error("org.freedesktop.Avahi.NotFoundError")) == (
        "org.freedesktop.Avahi.NotFoundError"
    )
    local = glib.Error.new_literal(gio.io_error_quark(), "zu spät", gio.IOErrorEnum.TIMED_OUT)
    assert dbus_error_name(local) is None
