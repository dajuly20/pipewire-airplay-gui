# ADR-0007: root-Zähldienst für AirPlay-Verkehr

- **Status:** Entwurf (backend-entwickler, 2026-12-13, Auftrag „Variante 2“ von Julian); überarbeitet nach
  Sicherheits-Review und Release-Sitzung (13.12.: S1–S6, K1–K6, R1, R4; Paketierung von Julian entschieden)
- **Bezug:** BACKLOG S3-2 (ehrlicher Status: „streamt“ nur, wenn wirklich gesendet wird), S3-14 (anderer Absender
  übernimmt das Gerät), S3-13 (Sitzung bleibt offen), S3-11 (Zombie-Erkennung über /proc), ADR-0001 (externe
  Befehle nur als Argumentliste), ADR-0005 (nie PipeWire-Neustart)
- **Code:** `src/pwairplay_counters/` (privilegierter Teil), `src/pwairplay/services/traffic.py` (Leser ohne
  Rechte), Unit-Vorlage `src/pwairplay_counters/systemd/pipewire-airplay-gui-counters.service`

„root-Zähldienst“ heißt: der Teil, der nftables-Rechte braucht. Er läuft **nicht** als uid 0, sondern als
`DynamicUser` mit nur `CAP_NET_ADMIN` (Abschnitt 6); nur `--remove` aus prerm läuft als root.

## Kontext
Am 13.12. zeigte das Tray mehrmals „streamt“, obwohl am Gerät nichts ankam: Sink RUNNING, RTSP-Verbindung steht,
aber der Empfänger spielt etwas anderes (S3-14) oder hat die Sitzung intern verworfen (S3-11 Nachtrag). Die
TCP-Sicht aus `/proc/<pid>/net/tcp` (S3-11) erkennt nur fehlende Verbindungen, keine stillen Empfänger.

Was wir brauchen, je AirPlay-Ziel: (1) wie viel wir senden (RTP-Audio, UDP), (2) ob der Empfänger antwortet
(Zeitabgleich UDP 6002, Nachforderungen UDP 6001, RTSP-Antworten). Senden wir und es kommt > 10 s keine Antwort,
spielt der Empfänger uns nicht mehr ab (Herzschlag).

Ohne Rechte zählt Linux das nicht je Gegenstelle: `/proc/net/udp` hat keine Byte-Zähler, `ss -i` nur für TCP,
`/proc/<pid>/io` nicht je Ziel, eBPF und Paketmitschnitt brauchen Rechte.

Geprüft am 13.12. (Kernel 7.0, nftables 1.0.9), lesend bzw. nur in unprivilegierten Wegwerf-Namensräumen
(`unshare -rn`, eigener Netz-Namensraum, keine Wirkung auf den Rechner):

1. `socket cgroupv2 level N "<pfad>"` greift im **output**- und im **input**-Hook, für TCP und für UDP – auch für
   ungebundene/unverbundene UDP-Sockets, die Pakete per `recvfrom` bekommen (der Kernel sucht den Socket im
   input-Hook selbst, `nf_sk_lookup_slow_v4`). Antworten an den Zeitabgleichs-Port des Suchdienstes werden also
   richtig dem Suchdienst zugeordnet.
2. nft löst den Pfad **beim Laden der Regel** in die cgroup-ID auf (= Inode des Verzeichnisses). Startet der
   Suchdienst neu, entsteht eine neue cgroup mit neuer ID; die alte Regel zeigt danach ins Leere
   (`nft list` zeigt dann nur noch die Zahl). Regeln müssen also bei jeder neuen ID neu geladen werden.
3. Der Suchdienst liegt in `user@<uid>.service/session.slice/` (Unit setzt `Slice=session.slice`), nicht in
   `app.slice` wie im Auftrag angenommen.
4. nft läuft als **Nicht-root** (uid 61000) mit nur `CAP_NET_ADMIN` (ambient, `NoNewPrivileges`): Tabelle
   anlegen, `-j list`, `socket cgroupv2`-Pfad auflösen, `Counters.step()` mit echter cgroup-Suche, Schreiben in
   einen eigenen Ordner, `--remove`. Geprüft mit `unshare --map-root-user --map-auto -n -m` + `setpriv --reuid=61000
   --inh-caps/--ambient-caps/--bounding-set=+net_admin --no-new-privs`. Das bildet `DynamicUser=yes` +
   `AmbientCapabilities=CAP_NET_ADMIN` nach; die echte Unit unter systemd ist erst beim Live-Test belegt.
5. `ip saddr . meta l4proto @tx` im input-Hook: Pakete von einer Gegenstelle, an die nie gesendet wurde, landen
   nicht in `@rx` (geprüft mit einem dritten Absender).

## Entscheidung

### 1. Ein kleiner Dienst, getrennt vom Paket `pwairplay`
`pwairplay_counters` ist ein eigenes Top-Level-Paket unter `src/` (eine Datei Logik, nur Standardbibliothek, kein
Import aus `pwairplay`; statisch getestet). Gründe: mit Rechten läuft so wenig Code wie möglich (kein PyYAML, keine
gi-Adapter, keine Config des Nutzers); `setuptools` nimmt es ohne Änderung an `pyproject.toml` ins Wheel/`.deb`
auf (`packages.find where=src`); die Datei läuft auch allein (`python3 -I …/__init__.py`), falls ein Format sie
lieber nach `/usr/libexec` kopiert. `tools/` schied aus, weil es nicht installiert wird.

Start: `/usr/bin/python3 -I -m pwairplay_counters` (System-Unit, `WantedBy=multi-user.target`).

**MUSS (S1):** Der privilegierte Teil kommt **nur aus root-eigenen Systempfaden** (Systempaket: `.deb`, Arch,
später rpm – `/usr/lib/python3/dist-packages` o. ä.). **Nie** aus pipx, einer venv oder einem Checkout, **nie**
mit `PYTHONPATH`, `Environment=` oder Pfaden unter `$HOME`. Wer Code in diesen Pfaden ändern kann, hätte sonst
`CAP_NET_ADMIN`. Eine pipx-Installation bekommt keinen Zähldienst (Leser zeigen dann `no_data`). Test:
`test_unit_template_hardening` (kein `PYTHONPATH`, kein `Environment`, kein `$HOME`/`%h`/`~`/`/home`, `-I`).

### 2. nftables-Tabelle `inet pwairplay`, nur Zählen
```
table inet pwairplay {
  set tx { type ipv4_addr . inet_proto; size 1024; flags dynamic,timeout; timeout 600s; counter; }
  set rx { type ipv4_addr . inet_proto; size 1024; flags dynamic,timeout; timeout 600s; counter; }
  chain out { type filter hook output priority filter; policy accept;
    meta l4proto { tcp, udp } socket cgroupv2 level 5 "user.slice/user-1000.slice/user@1000.service/session.slice/pipewire-airplay-gui-discover.service"
      update @tx { ip daddr . meta l4proto } comment "pwairplay-counters uid=1000 slice=session.slice cgid=<inode>" }
  chain in  { type filter hook input  priority filter; policy accept;
    meta l4proto { tcp, udp } ip saddr . meta l4proto @tx socket cgroupv2 level 5 "…"
      update @rx { ip saddr . meta l4proto } comment "…" }
}
```
- Keine Regel mit drop/reject/mark/queue/NAT; beide Chains `policy accept`. Eine accept-Chain in eigener Tabelle
  hebt Drops anderer Tabellen nicht auf – der Dienst kann Verkehr weder blockieren noch freigeben.
- `meta l4proto { tcp, udp }` vor `socket`: die Socket-Suche im input-Hook läuft nur für TCP/UDP.
- **input-Hook mit `socket cgroupv2`** statt conntrack-Mark: Der Empfänger beginnt den Zeitabgleich selbst
  (Gerät → Laptop:6002); conntrack sähe das als neue Verbindung ohne Mark aus der Ausgangsrichtung. Die
  Socket-Suche ordnet es richtig zu (Kontext 1).
- **rx nur von Gegenstellen aus `@tx` (S3):** Eingehendes zählt nur, wenn wir an genau diese Adresse und dieses
  Protokoll schon gesendet haben (Kontext 5). Niemand im Netz kann `@rx` mit beliebigen Absendern füllen; die
  Lookup-Prüfung steht vor der Socket-Suche und spart sie für fremde Pakete.
- **Sets `size 1024`, `timeout 600s` (S3):** Ziele ohne Verkehr verschwinden nach 10 Minuten (`update` verlängert).
  Ist ein Set voll, kommen keine neuen Einträge dazu; der Verkehr selbst läuft weiter.
- **Je Benutzer getrennt?** Nein, gemeinsame Sets für alle Benutzer: getrennte Sets je uid bräuchten
  dynamische Set-Namen und mehr privilegierten Code; das Zielsystem ist ein Laptop mit einem Benutzer.
  `traffic.json` nennt die gezählten uids (`uids`). Folgen für Mehrbenutzer-Rechner: siehe Risiken (K1).

### 3. Schleife alle 2 s
1. cgroups finden: unter `/sys/fs/cgroup/user.slice/` nur Einträge `user-<ziffern>.slice`; daraus der Pfad nach
   fester Vorlage `…/user@<uid>.service/{session.slice|app.slice}/pipewire-airplay-gui-discover.service`.
   Angenommen nur bei exaktem Muster (ASCII-Ziffern, keine führende Null, uid in beiden Teilen gleich), echtem
   Verzeichnis und `realpath == pfad` (kein Symlink in irgendeinem Teil). Level = Anzahl der Pfadteile (5).
2. `nft -j list table inet pwairplay` lesen (stdout höchstens 4 MiB, stderr 64 KiB, 10 s; mehr → Prozess
   beenden, nichts auswerten). Prüfen, ob die Tabelle der Vorlage entspricht: Sets mit Typ, **Flags, Timeout und
   Größe** (S6), Chains mit Hook und `policy accept`, keine fremde Chain. Weicht etwas ab: löschen und neu anlegen.
3. Fehlt die Tabelle oder weichen die Regel-Kommentare (uid, Slice, **cgid = Inode**) vom Soll ab – auch wenn
   jemand die Chains oder den ganzen Regelsatz von außen geleert hat (K6) –: **eine Transaktion** über `nft -f -`
   (Vorlage `add table/set/chain`, `flush chain out/in`, Regeln neu). Die Sets und ihre Zähler bleiben.
   **Scheitert die Transaktion** (z. B. ein von außen angelegtes Set mit anderer Größe lässt `add set` scheitern),
   einmal `--remove`-Vorlage und die Transaktion wiederholen (S6).
4. Zähler nach `/run/pipewire-airplay-gui/traffic.json`: höchstens **256 Gegenstellen** (nach Bytes tx + rx),
   atomar (tmp mit `O_EXCL|O_NOFOLLOW`, fsync, `os.replace`; Datei 0644, Ordner 0755, nur wenn der Ordner dem
   Dienst gehört – mit `DynamicUser` dem dynamischen Benutzer – und kein Symlink ist). Bei Fehlern trotzdem
   schreiben, mit `ok: false` und `error`.
- Fehler: ins Journal, nur bei Änderung (keine Zeile alle 2 s), weiterlaufen.
- SIGTERM: Tabelle bleibt. `--remove` löscht sie idempotent (`add table` + `delete table` in einer Transaktion),
  dazu `traffic.json` und den Ordner `/run/pipewire-airplay-gui/`, wenn er dann leer ist. `--once`: ein
  Durchlauf (Fehlersuche).

### 4. Format `traffic.json` (schema 1)
```json
{"schema": 1, "generated_at": 1797175319.40, "mono": 14926.97, "ok": true, "error": null, "uids": [1000],
 "tx": {"192.0.2.197": {"udp": {"bytes": 123456, "packets": 900}, "tcp": {"bytes": 5000, "packets": 40}}},
 "rx": {"192.0.2.197": {"udp": {"bytes": 3200, "packets": 50}, "tcp": {"bytes": 2100, "packets": 30}}}}
```
- `generated_at`: Uhrzeit (Anzeige). `mono`: `CLOCK_BOOTTIME` (K3) – Raten und Alter werden daraus berechnet,
  unabhängig von Uhrzeit-Sprüngen; fehlt es (ältere Datei), gilt `generated_at`.
- `ok`/`error` (S4, optional; fehlt `ok`, gilt true): `ok: false`, wenn Regeln nicht gesetzt, die Tabelle nicht
  lesbar oder die Datei sonst unvollständig ist. Die Zähler sind dann leer oder veraltet.
- `uids`: Benutzer, deren Suchdienst gerade gezählt wird.
- Zähler sind kumulativ seit dem Anlegen des Set-Eintrags. Leser vertragen fehlende Protokolle, unbekannte
  Schlüssel und Zahlen statt Namen (`"132"` für sctp).

### 5. Leser ohne Rechte: `pwairplay.services.traffic`
- `TrafficTracker.observe(read_sample())`: im Tray ein Objekt im Speicher (alle paar Sekunden), in der CLI aus
  `$XDG_RUNTIME_DIR/pipewire-airplay-gui/traffic-state.json` (0600, Ablage-Schema 2). `airplayctl status` liest die
  Datei vor und nach dem Bericht – dauert der länger als 2 s, gibt es schon beim ersten Aufruf eine Rate.
- `annotate(report, tracker, rule_ips=…, main_pid=…)` setzt `Output.traffic` (`model.OutputTraffic`):
```json
"traffic": {"available": true, "reason": null, "ip": "192.0.2.197", "shared": true,
            "tx_kbps": 1410.0, "tx_pps": 125.0, "rx_pps": 0.4, "rx_last_s": 1.2,
            "receiver_silent": false, "updated_at": 1797175319.40}
```
  `available: false` mit `reason` (in dieser Prüfreihenfolge):

  | reason | Bedeutung |
  |---|---|
  | `no_data` | Datei fehlt (Dienst nicht installiert/gestoppt) |
  | `invalid` | Datei kaputt, falsches Schema, > 1 MiB |
  | `stale` | letzter Stand älter als 10 s |
  | `counter_error` | Zähldienst meldet `ok: false` (Text in `traffic.json` → `error`) |
  | `not_counted` | eigene uid (`os.getuid()`) steht nicht in `uids`: unser Suchdienst wird nicht gezählt (S4) |
  | `not_own` | Ausgang gehört nicht dem Suchdienst-Prozess |
  | `no_ip` | Ziel-IP unbekannt |
  | `ipv6` | Ziel per IPv6, nur IPv4 wird gezählt |

  Raten sind `null`, solange nur ein Stand vorliegt oder Stände > 30 s auseinander liegen (bzw. Zähler fielen).
- `rx_last_s` = Sekunden seit dem letzten gesehenen Anstieg der rx-Pakete (bei Lücken der spätere Zeitpunkt, also
  eher zu kurz → kein Fehlalarm).
- **Herzschlag (S5):** je IP `tx_active_since` = seit wann ununterbrochen > 10 Pakete/s gesendet werden (fällt
  weg, sobald das Senden aufhört oder eine Rate fehlt). `receiver_silent` = `tx_pps > 10` und
  `jetzt − max(letzter rx-Anstieg, tx_active_since) > 10 s`. Nach einer Pause meldet der Herzschlag also nicht
  sofort Stille, nur weil die letzte Antwort vor der Pause lag.
- Zuordnung: `airplay.<id>` über die Regel-IP der laufenden Config (`linkstate.rule_ips_of`), sonst
  `address.used`; `raop_sink.<rechner>.<ip>.<port>` aus dem Namen. `shared: true`, wenn mehrere eigene Ausgänge
  dieselbe IP haben – typisch alle Music-Assistant-Ziele eines MA-Rechners; dann gelten die Zahlen gemeinsam.
- Text in `airplayctl status`: „Übertragung: 1,41 Mbit/s raus · Antworten 0,4/s“, bei Stille
  „… – Empfänger antwortet seit 14 s nicht mehr“.

### 6. systemd-Unit (Vorlage) und Härtung
`DynamicUser=yes`, `AmbientCapabilities=CAP_NET_ADMIN`, `CapabilityBoundingSet=CAP_NET_ADMIN` (S2, statt root),
`NoNewPrivileges`, `ProtectSystem=strict` + `ReadWritePaths=/run/pipewire-airplay-gui`
(`RuntimeDirectory=pipewire-airplay-gui`, 0755, gehört dem dynamischen Benutzer), `ProtectHome`, `PrivateTmp`,
`PrivateDevices`, `ProtectControlGroups` (cgroupfs bleibt lesbar; die Pfade bis zum Suchdienst sind 0755),
`ProtectKernel*`, `ProtectProc=invisible`, `RestrictAddressFamilies=AF_NETLINK AF_UNIX`, `IPAddressDeny=any`,
`MemoryDenyWriteExecute`, `SystemCallFilter=@system-service`. **Nicht** `PrivateNetwork`/`PrivateUsers` (Regeln
landeten sonst in einem eigenen Namensraum bzw. CAP_NET_ADMIN gälte dort nicht). `systemd-analyze verify` ohne
Befund, `security --offline`: 1,3 „OK“. Kernel-Module (nf_tables, nft_socket) lädt der Kernel selbst nach;
`ProtectKernelModules` stört das nicht.

**Offen bis zum Live-Test:** dass die Unit mit `DynamicUser` unter systemd genauso läuft wie die Nachbildung
(Kontext 4), insbesondere das Nachladen der Kernel-Module beim ersten Start ohne root.

### 7. Paketierung (Julian, 13.12.; R1)
- Unit nach `/usr/lib/systemd/system/pipewire-airplay-gui-counters.service`; bei der Installation **eingeschaltet
  und gestartet** (`enable --now`, deb: `dh_installsystemd --name=pipewire-airplay-gui-counters`).
- `nftables` nur als **Recommends** (nicht Depends). Ohne nft startet die Unit nicht
  (`ConditionPathExists=/usr/sbin/nft`), die Leser zeigen `no_data`; der Rest des Programms läuft normal.
- **prerm** (nur bei `remove`/`deconfigure`, **nicht** bei `upgrade`): nach dem Stoppen der Unit
  `/usr/bin/python3 -I -m pwairplay_counters --remove || true` (als root; löscht Tabelle, `traffic.json` und den
  leeren Ordner). Bei `upgrade` bleiben Tabelle und Zähler, der neue Dienst übernimmt sie.
- **postrm** (bei `remove`/`purge`, Rückfall, falls prerm nicht lief oder die Python-Dateien schon weg sind):
  `[ -x /usr/sbin/nft ] && nft delete table inet pwairplay 2>/dev/null || true`.
- Nur Systempakete installieren den Dienst (MUSS aus Abschnitt 1).

## Alternativen
- **conntrack-Mark** (`ct mark set` im output, im input auf `ct mark` zählen): verfehlt Verkehr, den der
  Empfänger beginnt (Zeitabgleich), und braucht conntrack für jeden Fluss. Verworfen (Kontext 1 belegt, dass
  der bessere Weg geht).
- **Als root statt DynamicUser**: einfacher, aber volle Rechte für einen Dienst, der nur nftables braucht.
  Verworfen (S2), Nachbildung belegt, dass CAP_NET_ADMIN reicht.
- **Zähler im Dienst schon als Raten** (Differenz dort rechnen): einfacher für Leser, aber Logik (Herzschlag,
  Schwellen) gehört ins Paket ohne Rechte; Datei bleibt roh und klein.
- **Je Benutzer eigene Sets**: mehr privilegierter Code, kein Nutzen auf einem Ein-Benutzer-Laptop (später
  möglich; behebt K1).
- **eBPF/cgroup-skb** oder **tcpdump**: mehr Rechte, mehr Code, Abhängigkeiten (bcc/libpcap). Verworfen.
- **Ohne Rechte über /proc**: keine Byte-Zähler je UDP-Ziel. Reicht nur für die TCP-Sicht (S3-11, bleibt).
- **Rückkanal je Gerät** (MA-API, eISCP, S3-5/S3-14): ergänzt das, ersetzt es nicht – der Herzschlag funktioniert
  für jedes AirPlay-1-Gerät.

## Sicherheitsgrenzen
- Code nur aus Systempfaden (MUSS, Abschnitt 1). Dienst als `DynamicUser` mit nur `CAP_NET_ADMIN`.
- Eingaben von außen: nur Verzeichnisnamen unter `/sys/fs/cgroup/user.slice` (geprüft, s. o.) und die Ausgabe von
  nft (begrenzt auf 4 MiB, höchstens 256 Gegenstellen in der Datei). Kein Socket, keine Config, keine
  Umgebungsvariablen (nft läuft mit `PATH`/`LC_ALL` fest, Python mit `-I`).
- Ein Benutzer kann in seinem delegierten Teilbaum selbst ein Verzeichnis
  `…/app.slice/pipewire-airplay-gui-discover.service` anlegen und Prozesse hineinlegen. Folge: deren Verkehr wird
  mitgezählt – nur Zählen, kein Rechtegewinn (aber siehe K1).
- Die Tabelle kann Verkehr nicht verändern (nur accept, nur `update @set`, Lookup `@tx`). Sets je 1024 Einträge.
- Pakete von fremden Absendern füllen `@rx` nicht (nur Gegenstellen aus `@tx`).

## Folgen und Risiken
- **K1, Mehrbenutzer: Benutzer B kann die Zahlen von A verfälschen.** Die Sets sind gemeinsam; B kann (über
  seinen eigenen Suchdienst oder eine nachgebaute cgroup, s. o.) an dieselbe IP senden wie A. Dann steigen tx
  (A sieht eine falsche Rate) und – antwortet das Gerät B – auch rx (A sieht keinen Herzschlag-Alarm, obwohl sein
  Empfänger schweigt). Nur Anzeige, kein Eingriff in den Ton. Abhilfe später: Sets je uid.
- Mehrbenutzer: `traffic.json` (0644) zeigt allen, welche AirPlay-IPs irgendein Benutzer gerade bespielt.
- Last: Lookup in `@tx` für jedes eingehende TCP/UDP-Paket, Socket-Suche nur für Pakete bekannter Gegenstellen;
  auf einem Laptop vernachlässigbar.
- Nach einem Neustart des Suchdienstes fehlen bis zu 2 s Zähler (neue cgroup-ID, Regeln werden nachgezogen).
- Music-Assistant-Ziele teilen sich die IP des MA-Rechners: Rate und Herzschlag gelten für alle zusammen (`shared`).
- Nur IPv4 (Ziele per IPv6 → `available: false, reason: ipv6`); `tx6/rx6` mit `ipv6_addr` wäre die Erweiterung.
- `socket cgroupv2` gibt es ab Kernel 5.13; ob ältere Kernel den `socket`-Ausdruck schon im output-Hook erlauben,
  ist ungeprüft (getestet nur auf 7.0). Schlägt das Laden fehl, loggt der Dienst einmal und schreibt
  `ok: false` (Leser: `counter_error`).
