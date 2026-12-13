#!/usr/bin/env python3
"""rtsp-watch – AirPlay-Steuerverkehr (RTSP) live und lesbar mitlesen, je Ziel benannt.

Zeigt für jede Anfrage des Laptops und jede Antwort des AirPlay-Ziels eine Zeile:

    15:47:40  →  Onkyo | Music Assistant ★   POST /feedback            CSeq 115
    15:47:40  ←  Onkyo | Music Assistant ★   501 Not Implemented       CSeq 115  (AirTunes/105.1)

★ = das Ziel, auf das gerade der Standard-Ausgang zeigt (wird alle 5 s neu gelesen).
Nur lesen: tcpdump (per sudo, Passwort im Terminal), Zuordnung über `airplayctl status --json`.
Aufruf (im Repo-Ordner): python3 tools/rtsp-watch.py [--alle]   (ohne --alle: Herzschlag POST /feedback nur alle 30 s zeigen)
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time

SHOW_ALL = "--alle" in sys.argv
COL = {"cur": "\033[1;32m", "dim": "\033[2m", "err": "\033[1;31m", "end": "\033[0m"}
if not sys.stdout.isatty():
    COL = dict.fromkeys(COL, "")

targets: dict[tuple[str, int], dict] = {}
lock = threading.Lock()


def load_targets() -> list[int]:
    try:
        out = subprocess.run(
            ["airplayctl", "status", "--json"], capture_output=True, text=True, timeout=20
        ).stdout
        data = json.loads(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    new: dict[tuple[str, int], dict] = {}
    for t in data.get("targets", []):
        ip, port = (t.get("address") or {}).get("used"), t.get("port")
        if not ip or not port:
            continue
        outs = t.get("outputs") or []
        new[(ip, int(port))] = {
            "name": t.get("name") or t.get("id"),
            "default": any(o.get("is_default") for o in outs),
            "state": ",".join(o.get("pw_state", "") for o in outs) or "kein Ausgang",
        }
    with lock:
        targets.clear()
        targets.update(new)
    return sorted({p for _ip, p in new})


def refresher() -> None:
    while True:
        time.sleep(5)
        load_targets()


HEAD = re.compile(r"^(\d\d:\d\d:\d\d)\.\d+ \S+ +(In|Out|P|B|M) +IP6? (\S+)\.(\d+) > (\S+)\.(\d+):")
MSG = re.compile(
    r"(RTSP/1\.0 \d{3}[^\r\n]*|(?:OPTIONS|ANNOUNCE|SETUP|RECORD|SET_PARAMETER|GET_PARAMETER|FLUSH|TEARDOWN"
    r"|POST|GET) \S+ RTSP/1\.0)"
)
last_feedback: dict[tuple[str, int], float] = {}


def emit(ts: str, src: tuple[str, int], dst: tuple[str, int], text: str) -> None:
    m = MSG.search(text)
    if not m:
        return
    with lock:
        if dst in targets:
            key, arrow = dst, "→"
        elif src in targets:
            key, arrow = src, "←"
        else:
            return
        t = targets[key]
    first = m.group(1)
    if first.startswith("RTSP/1.0"):
        first = first[len("RTSP/1.0 ") :]
    else:
        first = " ".join(first.split()[:2]).replace("rtsp://", "")
        first = re.sub(r" \S+/\d+$", "", first) if not first.startswith("POST") else first
    cseq = re.search(r"CSeq: *(\d+)", text)
    extra = []
    srv = re.search(r"Server: *([^\r\n]+)", text)
    if srv:
        extra.append(srv.group(1).strip())
    body = re.search(r"\n(volume: [^\r\n]+|progress: [^\r\n]+)", text)
    if body:
        extra.append(body.group(1).strip())
    if "/feedback" in first or (arrow == "←" and first.startswith("501")):
        now = time.time()
        if not SHOW_ALL and now - last_feedback.get((key[0], key[1], arrow), 0) < 30:  # type: ignore[index]
            return
        last_feedback[(key[0], key[1], arrow)] = now  # type: ignore[index]
    color = COL["cur"] if t["default"] else ""
    if (
        arrow == "←"
        and re.match(r"[45]\d\d", first)
        and "/feedback" not in first
        and not first.startswith("501")
    ):
        color = COL["err"]
    star = " ★" if t["default"] else "  "
    name = (t["name"][:30] + star).ljust(33)
    print(
        f"{color}{ts}  {arrow}  {name} {first:<28} CSeq {cseq.group(1) if cseq else '?':<5}"
        f"{('  (' + '; '.join(extra) + ')') if extra else ''}{COL['end']}",
        flush=True,
    )


def main() -> None:
    ports = load_targets()
    if not ports:
        print("Keine AirPlay-Ziele gefunden (airplayctl status --json).", file=sys.stderr)
        sys.exit(1)
    print(f"{COL['dim']}Ziele:", file=sys.stderr)
    with lock:
        for (ip, port), t in sorted(targets.items(), key=lambda kv: kv[1]["name"]):
            print(
                f"  {t['name']:<40} {ip}:{port}  {t['state']}{'  ★ Standard' if t['default'] else ''}",
                file=sys.stderr,
            )
    print(
        f"Herzschlag (POST /feedback) {'jedes Mal' if SHOW_ALL else 'nur alle 30 s'} · Strg+C beendet{COL['end']}\n",
        file=sys.stderr,
    )
    threading.Thread(target=refresher, daemon=True).start()
    flt = "tcp and (" + " or ".join(f"port {p}" for p in ports) + ")"
    proc = subprocess.Popen(
        ["sudo", "tcpdump", "-l", "-i", "any", "-nn", "-A", "-s", "0", flt],
        stdout=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    assert proc.stdout is not None
    cur: tuple[str, tuple[str, int], tuple[str, int]] | None = None
    buf: list[str] = []
    try:
        for line in proc.stdout:
            h = HEAD.match(line)
            if h:
                if cur:
                    emit(cur[0], cur[1], cur[2], "\n".join(buf))
                cur = (h.group(1), (h.group(3), int(h.group(4))), (h.group(5), int(h.group(6))))
                buf = []
            else:
                buf.append(line.rstrip("\n"))
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()


if __name__ == "__main__":
    main()
