# Fixtures (echte Systemausgaben)

Aufgenommen am **2026-12-05, 16:20–16:21 (CET)** auf julian-Precision-7560-3000 (Mint 22.3, PipeWire 1.0.5,
WirePlumber 0.4.17), Aufgabe S1-1. Nur lesende Befehle. Nichts anonymisiert.

**Lage beim Aufnehmen:** Es spielte **nichts**. Keine Ausgabe-Streams (`pactl-sink-inputs.json` = `[]`),
alle Sinks `SUSPENDED`. Chrome (PID 60246) hatte einen SoundCloud-Tab **pausiert** (MPRIS `Paused`).
Laptop hing gleichzeitig per **Kabel** (`enx5c857e3ef31e`, 192.168.188.3) und **WLAN** (`wlp147s0`,
192.168.188.121) im selben Netz 192.168.188.0/24. Default-Route über Kabel. Laufend: Haupt-PipeWire,
WirePlumber, pipewire-pulse, `raop-music-assistant.service` (eigener pipewire-Prozess, PID 874680),
ein `pw-top` (PID 872432).

**Zugangsdaten:** keine gefunden, nichts ersetzt. Geprüft per grep auf token/passw/secret/api-key/bearer/auth.
Harmlos und unverändert: `"cookie"` in pw-dump.json (PipeWire-Core-Cookie), `pk=` in RAOP-TXT (öffentlicher
Schlüssel des Lautsprechers), `uuid`/`base_url` in der Home-Assistant-TXT.

## Dateien

| Datei | Befehl | Zeit | Besonderheiten |
|---|---|---|---|
| `pw-dump.json` | `pw-dump` | 16:20:04 | Komplett (~490 KB). 11 Audio/Sink, davon 8 RAOP. Nur zwei Streams: `cinnamon` „Peak detect“ (Stream/Input/Audio, Monitor des Sound-Applets), keine Ausgabe-Streams. RAOP-Module mit `args` (raop.ip/port/hostname) als Objekte `PipeWire:Interface:Module`. `raop_sink.music-assistant.lan` (id 203) kommt von `raop-music-assistant.service` (client 249); dessen Modul ist **nicht** im Dump (gehört zum anderen Prozess), `raop.ip` steht nicht in den Node-Props. |
| `pactl-sinks.json` | `pactl -f json list sinks` | 16:20:04 | pactl schrieb 12× `Invalid non-ASCII character: 0xffffffc3` nach stderr (nicht gespeichert). Folge: **`description` = `"(null)"`** bei „Küche“ und „Küche \| Music Assistant“ (Umlaut). Indizes (`index`) ≠ pw-dump-IDs (z. B. Onkyo: pactl 2090, pw-dump 69). Namen also aus pw-dump lesen. |
| `pactl-sink-inputs.json` | `pactl -f json list sink-inputs` | 16:20:04 | `[]` – nichts spielte. |
| `avahi-browse-raop.txt` | `timeout 8 avahi-browse -rtp _raop._tcp` | 16:20:04–07 | rc=0, stderr leer. 18 `+`-, 18 `=`-Zeilen. Jeder Dienst **doppelt** (Kabel + WLAN) und teils zusätzlich als IPv6-Protokolleintrag. Namen mit avahi-Escapes (`\064`=@, `\032`=Leerzeichen, `\124`=\|, `\195\188`=ü). Music Assistant meldet sich jetzt als **`music.local`** (nicht mehr `d5369777-music-assistant.local`): über Kabel mit **172.17.0.1** (= eigene docker0-Adresse des Laptops!), über WLAN mit 192.168.188.197. Küche (`pi4remoteAudioSink.local`): einmal `fe80::2483:29ca:123c:88e4` (WLAN/IPv6), sonst 192.168.188.77. Onkyo-IPv6-Eintrag mit IPv4-Adresse. „Speaker Lars Boxen \| Music Assistant“ vorhanden. |
| `avahi-browse-home-assistant.txt` | `timeout 6 avahi-browse -rtp _home-assistant._tcp` | 16:20:07–10 | rc=0. 4× derselbe Dienst (2 Schnittstellen × IPv4/IPv6), immer 192.0.2.178:80, Host `0123456789abcdef0123456789abcdef.local`. TXT mit base/internal/external_url, keine Tokens. Anonymisiert 06.12.2026 (192.0.2.x, example.org, Name/UUID ersetzt). |
| `avahi-resolve.txt` | `timeout 5 avahi-resolve -4 -n <host>` und `-6 -n` für alle Hosts aus der raop-Liste + `d5369777-music-assistant.local` | 16:20:16 | Format `### Befehl` / Ausgabe / `# rc=`. `music.local` → 192.168.188.197 / fe80::be24:11ff:fee1:8460; Onkyo → .173 / fe80::209:b0ff:fee6:c195; pi4 → .77 / fe80::2483:…; sony -4 → .70, **-6 Timeout** (rc 124, „Got SIGTERM“); **`d5369777-music-assistant.local` -4 und -6 Timeout** (Name existiert nicht mehr). |
| `ip-route-get.txt` | `ip route get <ip>` für jede IPv4 aus raop/HA/resolve, plus 172.30.32.1 (alte MA-Adresse) und die beiden fe80-Adressen | 16:20:36 | `172.17.0.1` → **`local … dev lo`** (eigene Adresse); 192.168.188.x → `dev enx…` direkt; `172.30.32.1 via 192.168.188.1` (Gateway); fe80 → `dev veth79a6cbe` (Docker-veth, also falsche Schnittstelle). |
| `ip-route.json` | `ip -j route` | 16:20:36 | Default über enx…; Docker-Netze **172.17–172.24** (8 Bridges, 4 davon `linkdown`), nicht nur 172.17–20 wie in CLAUDE.md. |
| `ip-route6.json` | `ip -j -6 route` | 16:20:36 | Zusatz (nicht verlangt): fe80::/64 auf vielen Schnittstellen inkl. veth/br-. |
| `ip-addr.json` | `ip -j addr` | 16:20:36 | Zwei Adressen im LAN (Kabel .3, WLAN .121), docker0 DOWN mit 172.17.0.1, 5 veth, 3 weitere enx DOWN. |
| `busctl-mpris.txt` | `busctl --user list \| grep -i mpris` | 16:20:42 | Ein Player: `org.mpris.MediaPlayer2.chromium.instance60246` (PID 60246, chrome). Eine Zeile, mit Leerzeichen ausgerichtet. |
| `mpris-players.txt` | je Player `gdbus call --session … Properties.Get org.mpris.MediaPlayer2.Player PlaybackStatus` und `… Metadata`, zusätzlich `org.mpris.MediaPlayer2 Identity` | 16:20:42 | GVariant-Text. `Paused`; Metadata mit `xesam:title` (SoundCloud-Stream), `xesam:artist` = `['']`, leeres Album, `mpris:length`. Identity `Chrome`. |

## Auffälligkeiten (für Implementierung und Tests wichtig)
1. **MA-Adresse hat sich geändert:** Hostname jetzt `music.local`, gute Adresse 192.168.188.197 (nicht .178).
   `raop-music-assistant.conf` zeigt fest auf 192.168.188.178:7331 → vermutlich veraltet (nicht geprüft).
2. **Fall „eigenes Docker-Netz“ ist live:** raop-discover hat alle vier „… | Music Assistant“-Sinks mit
   `172.17.0.1` angelegt (Kabel-Meldung gewann). `ip route get` meldet dafür `local … dev lo`, nicht `via`.
   Erkennung muss also auch `local`/`dev lo` und Adressen eigener Schnittstellen abfangen.
3. **Küche läuft als fe80-Sink** (`raop_sink.pi4remoteAudioSink.local.fe80::…`), obwohl IPv4 .77 gemeldet wird.
4. **Duplikate durch zwei Schnittstellen** im selben Subnetz und durch IPv4/IPv6-Protokolleinträge.
   Dasselbe Ziel kann je Schnittstelle **unterschiedliche** Adressen melden (MA: 172.17.0.1 vs. .197).
5. **pactl-JSON zerstört Umlaute** (`(null)`), pw-dump nicht → Konzept „lesen mit pw-dump“ bestätigt.
6. Chrome-MPRIS-Name enthält die Browser-PID (60246); Audio-Client „Google Chrome input“ hat PID 740034.

## Nicht abgedeckte Randfälle (für spätere synthetische Fixtures)
- Ein Stream **spielt** auf einem RAOP-Sink (Zustand RUNNING, sink-input vorhanden, Chrome-Stille-Stream).
- Mehrere MPRIS-Player bzw. Chrome mit zwei tönenden Tabs; Player ohne Metadata / mit Fehler bei Properties.Get.
- Gerät verschwindet (`-`-Zeile in avahi-browse ohne `-t`), Gerät mit neuer Adresse, raop-discover ohne Treffer.
  (pw-dump-Seite jetzt teilweise abgedeckt: `pw-dump-monitor.json` zeigt einen Stream, der verschwindet; ein
  **Ausgang**, der verschwindet bzw. neu entsteht, fehlt noch → bei Test 9/11 mit `pw-dump --monitor -N` mitschneiden.)
- Leere avahi-Antwort, avahi-daemon läuft nicht (`Failed to create client object`), avahi-resolve „Timeout reached“.
- Mehrere **gültige** IPv4-Kandidaten aus avahi-resolve (Oberfläche muss fragen).
- Nur IPv6 global (nicht fe80) gemeldet; fe80 **mit** Scope (`%iface`).
- Adresse in einem `linkdown`-Docker-Netz bzw. in einem Netz, das nicht 172.x ist (z. B. 10.x/192.168.x-Bridges, Podman, libvirt `virbr0`).
- RFC1918-Adresse über VPN/WireGuard-Route (nicht Gateway, aber auch nicht LAN).
- Namen mit weiteren Sonderzeichen: Emoji, `'`, `"`, `;` (Trenner in -p-Ausgabe!), `\` selbst, sehr lange Namen.
- Name ohne `XXXXXXXXXXXX@`-Präfix bzw. mit wechselndem Präfix (stabile ID).
- Manuelles Ziel aus `config.yaml` (`targets:`) mit Port ≠ 5000/7000.
- pw-dump während Discover-Neustart (Sinks fehlen kurz), pw-dump mit Fehler/leer, sehr großes Dump.
- `pactl` ohne `-f json`-Unterstützung (ältere pulseaudio-utils) bzw. andere Locale (Beschreibungen englisch).
- Laptop nur per WLAN bzw. ohne Default-Route (offline).
- Anderer Rechner: kein Docker, andere Schnittstellennamen (`eth0`, `wlan0`), mehrere Default-Routen.

## Nachtrag 2026-12-05, 17:18–17:20 (Folgeauftrag S1-1: Journal, Monitor, Avahi-D-Bus)
Nur lesende Befehle. **Lage:** Claude-App-Stream („Claude“, `media.name` Playback, node 148) lief auf
`raop_sink.music-assistant.lan` (RUNNING) und **endete von selbst** während der 20-s-Monitor-Probe (nicht von uns
ausgelöst). Sonst wie oben (Kabel + WLAN, raop-discover im Haupt-PipeWire, `raop-music-assistant.service`).

| Datei | Befehl | Zeit | Besonderheiten |
|---|---|---|---|
| `journal-raop.json` | `journalctl --user -u pipewire --since today -o json --no-pager`, gefiltert auf Einträge, deren JSON irgendwo `raop` enthält (MESSAGE **oder** `CODE_FILE` `…/module-raop/rtsp-client.c`) | 17:18:06 | NDJSON (ein Objekt je Zeile, wie `journalctl -o json`). **Gekürzt:** von 8796 Treffern (12:32:34–16:24:00) behalten: die ersten 100, die letzten 100 und **alle** 15 übrigen, die nicht `error sending control packet` sind → 215 Zeilen. **8581 gleichförmige `control packet`-Zeilen aus der Mitte (ca. 12:34:45–14:09:00) entfernt**, keine Markierungszeile eingefügt. Alle Einträge von PID 733375 (Haupt-pipewire). Unverändert, keine Zugangsdaten (`_BOOT_ID`, `_MACHINE_ID`, Cursor sind drin). |
| `pw-dump-monitor.json` | `timeout 20 pw-dump --monitor -N` | 17:18:58–17:19:18 | rc 124 (timeout, normal). Folge von **28 JSON-Arrays**: 1. = voller Dump (153 Objekte), danach 27 Änderungs-Arrays mit 53 Objekten. Enthält: Link-Zustände `negotiating→active→paused`, Node `raop_sink.music-assistant.lan` `running→idle→suspended`, Stream „Claude“ verschwindet, **Entfernungen als `{"id":N,"info":null}`** (ohne `type`!), Metadata-Änderung (`default`, Objekt mit `metadata` statt `info`), `change-mask` je Objekt. Ein erster Versuch mit `timeout 5` (17:18:48) brachte **nur den Anfangs-Dump** (keine Änderungen, nicht gespeichert). `raop.password=<password for auth>` ist nur Modul-Hilfetext. |
| `avahi-dbus.txt` | `gdbus introspect --system --dest org.freedesktop.Avahi --object-path /`; `gdbus call … --method org.freedesktop.Avahi.Server.{GetAPIVersion,GetVersionString,GetState,GetHostName,GetDomainName,GetHostNameFqdn,GetNetworkInterfaceNameByIndex 2}`; `ResolveHostName -1 0 music.local 0 0` (2×), `… d5369777-music-assistant.local …`, `GetNetworkInterfaceNameByIndex 29`, `ResolveHostName … pi4remoteAudioSink.local` mit aprotocol 1 und 0 | 17:19:46–17:19:57 | Format `### Befehl` / Ausgabe / `# rc=`. Avahi **0.8**, API **516**, State 2 (running). Introspection zeigt **`org.freedesktop.Avahi.Server2` mit `ServiceBrowserPrepare`, `RecordBrowserPrepare` usw.** `ResolveHostName music.local` → `(29, 0, 'music.local', 0, '172.17.0.1', uint32 5)`: Schnittstelle 29 = `enx5c857e3ef31e` (Kabel), also die **Docker-Adresse**, obwohl `avahi-resolve -4` um 16:20 .197 lieferte. pi4: IPv6 → `fe80::2483:29ca:123c:88e4` **ohne Scope**, Scope nur über das Interface-Feld (29); IPv4 → .77. Flags 5 = CACHED\|MULTICAST. `d5369777-…` → rc 124 (gdbus wartet länger als 5 s). |

### Auffälligkeiten aus dem Nachtrag
7. **Journal-Fehler (Haupt-pipewire, raop-discover-Ausgänge):**
   - `mod.raop-sink: error sending control packet: -9` (8773×, `send_udp_sync_packet`, PRIORITY 4 = warning):
     12:33–13:13 ca. **1/s**, 13:13–14:09 ca. **2/s** (zwei Ausgänge), kurze Delle 13:34–13:41 auf 1/s, Pause
     14:09–15:12, 15:12:40–15:13:42 noch einmal. `-9` = EBADF: Sync-Pakete an einen schon geschlossenen UDP-Socket,
     d. h. der Ausgang sendet nach einem Verbindungsabbruch weiter.
   - `mod.raop-sink: error -32` (11×, `rtsp_error`, PRIORITY 3), jeweils direkt nach
     `default: 0x…: got connection error -32 (Datenübergabe unterbrochen (broken pipe))` aus `rtsp-client.c`
     (`on_source_io`). Zeiten: 12:32:34, 12:33:09, 12:39:44 (2×), 12:52:02 (2×), 13:13:30, 13:38:57, 13:41:06,
     15:12:40, 16:24:00.
   - `default: Could not connect to fe80::2483:29ca:123c:88e4:7000: Das Argument ist ungültig` (14:04:22,
     `pw_rtsp_client_connect`): **einzige Zeile mit Gerät** (Küche/pi4) – fe80 ohne Scope-ID ist nicht verbindbar.
   - **Zuordnung zu Geräten:** die raop-sink-Zeilen nennen weder Name noch IP (wie ADR-0002 7 annimmt). Einziger
     Schlüssel ist der Zeiger des RTSP-Clients (`0x5c1ceb572e20` taucht 13:38, 13:41, 15:12, 16:24 auf = derselbe
     Ausgang). 16:24:00 liegt 1 s nach dem Neustart von `raop-music-assistant.service` (16:23:59, Test 1), als der
     Claude-Stream kurz auf den **direkten Onkyo** auswich und zurückkam → `0x5c1ceb572e20` ist **vermutlich der
     direkte Onkyo-Ausgang** (Zeitkorrelation, nicht bewiesen). Die Sprünge von 1/s auf 2/s fallen mit
     `error -32`-Zeiten zusammen (13:13:30, 13:41:06) → jeder abgebrochene Ausgang flutet mit 1 Zeile/s, bis er
     neu verbindet. Für die Schwelle „≥ 20 Zeilen in 10 s“ (ADR-0002 7) heißt das: **ein** hängender Ausgang
     erzeugt nur 10 Zeilen in 10 s → Schwelle würde nicht anschlagen; besser Rate je Minute oder „läuft > 30 s“.
   - `raop-music-assistant.service` (eigener Prozess) hat heute **keine** solchen Zeilen.
   - Haupt-pipewire wurde heute um 12:18:24 neu gestartet (nicht von uns), außerdem `spa.alsa: hw:3c … Kein
     passendes Gerät gefunden` (06:03–10:39, Dock/USB) – ohne raop-Bezug, nicht im Fixture.
8. **Avahi hat `Server2`/`ServiceBrowserPrepare`** (Ubuntu/Mint-Avahi 0.8, API 516). ADR-0001 2 geht von „Avahi 0.8
   hat kein ServiceBrowserPrepare“ aus → Architekt prüfen lassen (Prepare nutzen, Puffer als Rückfall).
9. **`ResolveHostName` über D-Bus liefert für `music.local` 172.17.0.1** (über das Kabel). Bestätigt die
   ADR-Entscheidung, **alle** A-Records per `RecordBrowserNew` zu sammeln statt einer Auflösung zu trauen.
10. **pw-dump --monitor:** entfernte Objekte haben **kein** `type`-Feld; Metadata-Objekte haben `metadata` statt
   `info`. Der Parser darf Entfernungen nicht über `type` filtern.

Live-Tests (Konzept Abschnitt 10, nicht ausgeführt): siehe `../LIVE-TESTS.md`.

## `uninstall/` (S1-9, 2026-12-05 ~18:00, nur lesend kopiert)

| Datei | Quelle | Besonderheiten |
|---|---|---|
| `raop-discover.conf` | `~/.config/pipewire/pipewire.conf.d/` | Stand mit `stream.rules` (192.168.x, fe80 nur pi4). |
| `raop-music-assistant.service` | `~/.config/systemd/user/` | `ExecStart=/usr/bin/pipewire -c raop-music-assistant.conf`, `WantedBy=pipewire.service`. |
| `raop-music-assistant.conf` | `~/.config/pipewire/` | raop-sink mit fester LAN-IP. |
| `default-nodes` | `~/.local/state/wireplumber/` | vollständig; 5 `raop_sink.`-Werte in der Sink-Liste, Standard zeigt auf einen davon. |
| `restore-stream` | `~/.local/state/wireplumber/` | **Auszug** (32 Zeilen inkl. Gruppenzeile, Original ~185): RAOP-Einträge mit Umlaut und `\s`, `squeezeplay:` mit Doppelpunkten im Namen, fremde Einträge mit `\o…\c`. |


## nftables (S3-2/S3-14, root-Zähldienst, 2026-12-13)

| Datei | Befehl | Besonderheiten |
|---|---|---|
| `nft-list-table-pwairplay.json` | `nft -j list table inet pwairplay` (nftables 1.0.9, Kernel 7.0) | Aufgenommen in einem unprivilegierten Wegwerf-Namensraum (`unshare -rn`), Tabelle aus `pwairplay_counters.rules_script`, Verkehr über `lo`. Danach ersetzt: Adressen 127.0.0.x → 192.0.2.x (RFC 5737), cgroup-Pfad und Kommentar auf den Suchdienst (`session.slice`, `cgid=4242`). Struktur sonst unverändert (Sets mit `size 1024`, `elem`/`counter`; in-Regel mit Lookup `@tx`; Regeln mit `comment`). Neu aufgenommen nach dem Sicherheits-Review (S3). |
