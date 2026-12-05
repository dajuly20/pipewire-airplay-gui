# ADR-0002: Discover-Prozess, erzeugte `stream.rules`, apply, Migration, Ereignisse

- **Status:** vorgeschlagen (Architekt, 2026-12-05, S1-2, überarbeitet S1-2b auf Konzept 2.1, Nachträge S1-2c:
  Journal-Erkennung, `pw-dump --monitor`-Format, Besitzprüfung, Entscheidungen aus Abschnitt 0 eingetragen;
  P-1: Abschnitte 1, 3, 5 nach **ADR-0005** – nie PipeWire/WirePlumber neu starten)
- **Bezug:** KONZEPT-GUI.md Abschnitt 0, 0a (Punkte 1, 2, 6, 7, 9–12, 14), 2, 3, 6, 7, 8 · ADR-0001, -0003, -0004

## Kontext
Ein eigener Prozess `pipewire -c <conf>` mit `libpipewire-module-raop-discover` legt Ausgänge im Haupt-Graphen an,
ohne das Haupt-PipeWire anzufassen (bewiesen für raop-sink: `raop-music-assistant.service` erzeugt so
`raop_sink.music-assistant.lan`, inklusive eigenem `node.name`/`node.description` aus `stream.props`). Für
**raop-discover** im eigenen Prozess fehlt der Beweis noch (Test 11).

Geprüft am Laptop (PipeWire 1.0.5, Quelltext 1.0.5 von `module-raop-discover.c`, `module-raop-sink.c`, `conf.c`,
pw-dump-Fixture, lesend):
- **Argumente von raop-discover 1.0.5:** `raop.latency.ms`, `stream.rules`. Ohne Regeln: jedes Gerät bekommt einen
  Ausgang.
- **Props für `matches`:** `raop.ip`, `raop.ip.version`, `raop.port`, `raop.name` (voller Dienstname mit Präfix),
  `raop.hostname`, `raop.domain`, `raop.device`, `raop.transport`, `raop.encryption.type`, `raop.audio.codec`,
  `audio.*`, `device.model`.
- **Match-Syntax:** exakt; `~` = POSIX-ERE; `!` verneint (auch `!~`). Ein verneinter Wert gilt als Treffer, wenn der
  Schlüssel fehlt. Objekte in `matches` = ODER, Schlüssel in einem Objekt = UND.
- **Duplikate:** `create-stream` schreibt seine Werte in dieselben Props und lädt sofort ein raop-sink; jede weitere
  passende Regel sieht die veränderten Werte und lädt noch eins. → Pro Meldung genau eine Regel, und keine Regel
  matcht auf einen Schlüssel, den eine Aktion verändert.
- **Deduplizierung im Modul** über den Dienstnamen: die erste Meldung, für die eine Regel trifft, gewinnt. Deshalb
  heute Küche = fe80 und alle MA-Ausgänge = 172.17.0.1 (0a.2).
- **raop-sink:** `node.name`/`node.description` nur gesetzt, wenn nicht vorhanden; `stream.props` gewinnen.
- **Altes Modul im Haupt-PipeWire:** `libpipewire-module-raop-discover`, Objekt-ID 29 im Fixture, Rechte für unseren
  Client nur `r, m` (alle RAOP-Module: `r, m`; Nodes und Clients: `r, w, x, m`). `pw-cli destroy 29` wird
  **sicher** abgelehnt: `registry_destroy()` verlangt `x`, Module haben fest `PW_MODULE_PERM_MASK = r|m`
  (Quelltext 1.0.5, ADR-0005 Kontext 1). Kein Versuch mehr im Code.
- **Journal** (Fixture `journal-raop.json`, gekürzt, siehe README dort): raop-sink meldet Abbrüche nur dort und
  **ohne Gerät**: 8773× `mod.raop-sink: error sending control packet: -9` (PRIORITY 4, `send_udp_sync_packet`,
  -9 = EBADF: Sync-Pakete an einen schon geschlossenen Socket) und 11× `mod.raop-sink: error -32` (PRIORITY 3), je
  direkt nach `default: 0x…: got connection error -32 (… broken pipe)` aus `rtsp-client.c`. **Ein hängender Ausgang
  schreibt ca. 1 Zeile/s**, zwei hängende ca. 2/s, so lange, bis er neu verbindet (heute stundenlang). Einziger
  Schlüssel ist der Zeiger des RTSP-Clients (`0x5c1ceb572e20`) in den `-32`-Zeilen, nicht in den control-packet-Zeilen.
  Einzige Zeile mit Gerät: `Could not connect to fe80::2483:…:7000: Das Argument ist ungültig`. Jede Zeile trägt
  `_PID` des schreibenden pipewire-Prozesses (hier 733375 = Haupt-PipeWire, also Altlast-Ausgänge).
- **`pw-dump --monitor -N`** (Fixture `pw-dump-monitor.json`): Folge von JSON-Arrays, erstes = voller Dump. Entfernte
  Objekte kommen als `{"id": N, "info": null}` **ohne `type`**. Metadata-Objekte haben `metadata` (Liste von
  `{subject, key, type, value}`) statt `info`, und Änderungen enthalten **nur die geänderten Schlüssel** (z. B. nur
  `restore.stream.…`). Mit `timeout 5` kam nur der Anfangs-Dump.
- **Vorlage-Dienst** `/usr/lib/systemd/user/filter-chain.service`: `After=pipewire.service
  pipewire-session-manager.service`, `BindsTo=pipewire.service`, Härtung (LockPersonality, MemoryDenyWriteExecute,
  NoNewPrivileges, RestrictNamespaces, SystemCallArchitectures=native, SystemCallFilter=@system-service),
  `Type=simple`, `Restart=on-failure`, `Slice=session.slice`, `WantedBy=default.target`, `Also=pipewire.socket`.
- `setpriv` (util-linux) kann `--pdeathsig`; `wpctl set-volume` kennt `--limit`; `pw-dump` kennt `-m/--monitor`, `-N`.

## Entscheidung

### 1. Ein Prozess, zwei Betriebsarten, eine Schnittstelle
```python
class DiscoverBackend(Protocol):          # pwairplay.services.discover
    kind: Literal["systemd", "child"]
    def status(self, ctx) -> Op[DiscoverStatus]: ...
    def start(self, ctx) -> Op[None]: ...
    def restart(self, ctx, *, timeout: float = 10.0) -> Op[None]: ...
    def stop(self, ctx) -> Op[None]: ...
def select_backend(ctx, cfg) -> DiscoverBackend        # cfg.discovery.backend: auto | systemd | child
```
`auto`: Flatpak/Snap (`FLATPAK_ID`, `SNAP`) → `child`. Sonst: systemd-Benutzerinstanz erreichbar (Busname
`org.freedesktop.systemd1` auf dem Session-Bus) **und** Unit bekannt → `systemd`. Sonst → `child`
(**Rückfall ohne systemd**, z. B. OpenRC/runit-Distributionen, 0a.14).

**a) systemd-Benutzerdienst `pipewire-airplay-gui-discover.service`** (Pakete: `/usr/lib/systemd/user/`, pipx:
`~/.config/systemd/user/`; Vorlage `data/pipewire-airplay-gui-discover.service.in`):
```ini
[Unit]
Description=PipeWire AirPlay GUI (RAOP): AirPlay-Ausgänge (raop-discover im eigenen Prozess)
After=pipewire.service pipewire-session-manager.service
BindsTo=pipewire.service

[Service]
LockPersonality=yes
MemoryDenyWriteExecute=yes
NoNewPrivileges=yes
RestrictNamespaces=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
Type=simple
# Kein Start, solange raop-discover noch im Haupt-PipeWire läuft (sonst doppelte Ausgänge), siehe 5.
ExecCondition=@AIRPLAYCTL@ discover may-start
# Grundconfig ohne Netz und ohne Avahi anlegen, falls noch keine erzeugt wurde (schnell, deterministisch).
ExecStartPre=@AIRPLAYCTL@ discover ensure-config
ExecStart=/usr/bin/pipewire -c %S/pipewire-airplay-gui/discover.conf
Restart=on-failure
RestartSec=5
Slice=session.slice

[Install]
WantedBy=default.target pipewire.service
```
- **Kein `Also=pipewire.socket`** (anders als die Vorlage): `systemctl --user disable` unserer Unit würde sonst
  `pipewire.socket` mit abschalten (ADR-0005 Kontext 8). Test: Unit-Vorlagen ohne `Also=`.
- Abweichungen von der Vorlage, begründet: `ExecCondition`/`ExecStartPre` (Migration, erste Config);
  `RestartSec=5` (kein schnelles Neustart-Karussell); zusätzlich `WantedBy=pipewire.service`, damit der Dienst nach
  einem automatischen Neustart von PipeWire (Restart=on-failure) wieder mitkommt – `BindsTo` stoppt ihn zwar mit,
  startet ihn aber nicht wieder.
- Die Härtung gilt auch für `ExecCondition`/`ExecStartPre` (Python). `MemoryDenyWriteExecute` kann ctypes-Rückrufe
  (libffi) stören; die beiden Unterbefehle importieren deshalb **kein gi und kein ctypes**. Prüfen mit
  `systemd-analyze --user verify` im Paketbau und Test 2.
- `@AIRPLAYCTL@` = absoluter Pfad, beim Paketbau bzw. von `airplayctl install` eingesetzt. `%S` = `~/.local/state`.
- Steuerung nur über `systemctl --user start|restart|stop pipewire-airplay-gui-discover.service` (nie eine andere
  Unit; `guard_argv` aus ADR-0005 sperrt pipewire/pipewire-pulse/wireplumber); PID, Zustand und
  Neustart-Zähler über `systemctl --user show -p MainPID,ActiveState,NRestarts` (oder D-Bus `org.freedesktop.systemd1`).

**b) Kindprozess des Tray-Programms** (Store-Variante und Rückfall ohne systemd):
- Start mit `Gio.Subprocess`: argv `["setpriv", "--pdeathsig", "TERM", "--", "pipewire", "-c", <abs. Pfad>]`,
  wenn `setpriv` vorhanden; sonst `Gio.SubprocessLauncher.set_child_setup` mit `prctl(PR_SET_PDEATHSIG, SIGTERM)`.
  stdout/stderr gehen in den Journal-Folger (Abschnitt 7).
- **Schutz gegen Waisen** (Lehre vom 2026-12-05: ein verwaister Test-pipewire hat eine Stunde 100 % CPU verbraucht):
  `$XDG_RUNTIME_DIR/pipewire-airplay-gui/discover-child.json` = `{pid, starttime, exe, config_path}`. Beim Start des
  Tray-Programms: passt **alles** (`/proc/<pid>/stat` Feld 22, `/proc/<pid>/exe` = pipewire, cmdline enthält genau
  unseren Config-Pfad), wird **genau diese PID** beendet (SIGTERM, 3 s, SIGKILL). Sonst Datei löschen, nichts tun.
  Nie per Namensmuster.
- Vor jedem Beenden/Neustart Besitz neu beweisen (ADR-0001 Abschnitt 5 „Besitz“: PID, `/proc/<pid>/exe`, cmdline mit
  unserem Config-Pfad, Elternprozess = Tray-Programm bzw. bei der Waise: Eltern nicht mehr wir, Startzeit passt).
- Stoppen/Neustart nur über das eigene Gio.Subprocess-Objekt. Unerwartetes Ende → Neustart mit Backoff
  (1, 2, 5, 10, 30 s), nach 5 Fehlern in 2 min Stopp + Fehler im Tray.
- `airplayctl` ohne laufendes Tray-Programm kann im child-Modus nicht neu starten → `DiscoverNotRunning` (Exit 4).

**Dateien:** `$XDG_STATE_HOME/pipewire-airplay-gui/discover.conf` (vollständig, absoluter Pfad, nicht im Suchpfad
von PipeWire), daneben `discover.conf.prev` (letzte funktionierende) und `rules.json` (Eingabe der Erzeugung, für
Diagnose). Inhalt wie `raop-music-assistant.conf` (protocol-native, client-node, adapter, spa-libs) plus
raop-discover mit Regeln plus je eigenem Ziel (`targets:`) ein `libpipewire-module-raop-sink`. In
`context.properties` steht `airplay.config.hash = "<sha256 der Regeln>"`; ob er an den Clients im Haupt-Graphen
sichtbar wird, klärt Test 11 (dann ist „Config geladen“ direkt prüfbar, sonst gilt 3.9).

### 2. Regeln erzeugen (`render_rules`, rein funktional)
Eingabe: Config (ADR-0003), Momentaufnahme der Dienste, Adressentscheidungen und Ziel-IDs (ADR-0001). Gematcht wird
nur auf `raop.name` und `raop.hostname` (und in Regel 3 auf `raop.ip.version`) – Werte, die keine Aktion verändert.

| # | Für | matches (ein Objekt, UND) | create-stream |
|---|---|---|---|
| 1 | **jedes bekannte, sichtbare Ziel** mit gültiger Adresse | `raop.name = "<voller Dienstname, exakt>"` | `raop.ip = "<used>"`, `raop.ip.version = 4`, ggf. `raop.latency.ms`, `stream.props = { node.name = "airplay.<id>" node.description = "<Name>" airplay.target.id = "<id>" airplay.managed = true }` |
| 2 | **jeden bekannten Rechner** (neue Dienste/Ports eines bekannten Hosts, z. B. neuer MA-Player) | `raop.hostname = "<host>"`, `raop.name = "!~<X>"` | `raop.ip = "<used des Hosts>"`, `raop.ip.version = 4`, `stream.props = { airplay.managed = true }` |
| 3 | **unbekannte Rechner** (Auffangregel) | `raop.ip.version = 4`, `raop.hostname = "!~^(<hosts aus 2>)$"`, `raop.name = "!~<X>"` | `stream.props = { airplay.managed = true }` |

`X` = **ein** ERE: `^(<Dienstnamen aus Regel 1>)$|<Ausblende-Muster>`. Jede Meldung trifft genau eine Regel.
Regeln 1/2 setzen zwar `raop.ip.version`, worauf Regel 3 matcht; Regel 3 schließt deren Meldungen aber über
`raop.hostname` und `raop.name` aus (beides ändert keine Aktion). Der Property-Test prüft genau das.
- **`raop.ip` in jeder Regel** (0a.2) außer der Auffangregel 3 (dort ist nichts bekannt). Regeln 1 und 2 matchen
  bewusst **ohne** `raop.ip.version`: auch eine zuerst eintreffende fe80-Meldung erzeugt dann den Ausgang mit der
  richtigen IPv4. Die Reihenfolge der Meldungen spielt keine Rolle mehr. Regel 3 nur IPv4 (0a.2).
- **Ausgeblendete Ziele** (Abschnitt 0): keine Regel 1, und `X` schließt sie in 2 und 3 aus → kein Ausgang.
- **Feste Namen** (0a.1): nur Regel 1 setzt `node.name = "airplay.<id>"`. Ausgänge aus 2 und 3 haben den
  raop-Standardnamen, bis der nächste `apply` dem neuen Ziel eine ID gibt (Abschnitt 6).
- **Glob → ERE** eigener Code: `*`→`.*`, `?`→`.`, `[..]` bleibt, Rest ERE-escaped; Groß/Klein über Zeichenklassen
  (`[kK]`), weil der Matcher kein REG_ICASE nutzt. Muster gelten für den Anzeigenamen: `^([^@]*@)?<muster>$`.
- **Quoting:** Strings als JSON-Strings (`json.dumps(…, ensure_ascii=False)`); beginnt ein exakter Name mit `!` oder
  `~`, wird er als `~^…$` ausgegeben.
- **Deterministisch:** gleiche Eingabe → byte-gleiche Datei. Grundlage für `config_current` und für „nur neu starten,
  wenn sich etwas geändert hat“ (0a.9).

Beispiel (Fixtures 16:20, `hide: ["*Lars Boxen*"]`, gekürzt):
```
stream.rules = [
  { matches = [ { raop.name = "E45F01642431@Küche" } ]
    actions = { create-stream = { raop.ip = "192.168.188.77" raop.ip.version = 4
      stream.props = { node.name = "airplay.kueche" node.description = "Küche"
                       airplay.target.id = "kueche" airplay.managed = true } } } }
  { matches = [ { raop.name = "4737AF9D15ED@Onkyo TX-NR575E E6C195 | Music Assistant" } ]
    actions = { create-stream = { raop.ip = "192.168.188.197" raop.ip.version = 4
      stream.props = { node.name = "airplay.onkyo-tx-nr575e-e6c195-music-assistant"
                       node.description = "Onkyo TX-NR575E E6C195 | Music Assistant" … } } } }
  … je ein Eintrag für die übrigen sichtbaren Ziele (Lars Boxen: keiner) …
  { matches = [ { raop.hostname = "music.local" raop.name = "!~<X>" } ]
    actions = { create-stream = { raop.ip = "192.168.188.197" raop.ip.version = 4 stream.props = { airplay.managed = true } } } }
  … Regel 2 für pi4remoteAudioSink.local (.77), Onkyo-TX-NR575E-E6C195.local (.173), sony-wohnzimmer.local (.70) …
  { matches = [ { raop.ip.version = "4" raop.hostname = "!~^(music[.]local|pi4remoteAudioSink[.]local|…)$" raop.name = "!~<X>" } ]
    actions = { create-stream = { stream.props = { airplay.managed = true } } } }
]
```

### 3. `apply` (`pwairplay.services.apply.apply(ctx, cfg, *, force=False, wait_s=15) -> Op[ApplyResult]`)
1. **Sperre** `$XDG_RUNTIME_DIR/pipewire-airplay-gui/apply.lock` (`fcntl.flock`, nicht blockierend; belegt →
   `LockBusy`). Gilt für CLI und Tray gemeinsam.
2. Config laden/prüfen (ADR-0003); Fehler → Abbruch, nichts geschrieben.
3. Frische Momentaufnahme: Avahi, A-Records, Adressprüfung, Ziel-IDs (nie alte Auflösungen wiederverwenden).
4. Datei erzeugen. **Gleich der aktuellen → fertig, kein Neustart** (`changed=False`).
5. Läuft ein Stream auf einem unserer Ausgänge → ohne `force` `BusyStreaming` (Tray fragt, CLI braucht `--force`).
6. **Eigenen Neustart ankündigen** (0a.9): `$XDG_RUNTIME_DIR/pipewire-airplay-gui/restart-expected` mit Frist
   (jetzt + `wait_s`). Der Verlust-Schutz (`monitor`) ignoriert in dieser Frist verschwindende eigene Ausgänge.
7. Alte Datei → `.prev`; neue **atomar** schreiben (tmp im selben Ordner, `fsync`, `os.replace`, Ordner-`fsync`).
   Ebenso `state.json` (neue Ziel-IDs).
8. Backend `restart`. Dienst startet wegen `ExecCondition` nicht → `ApplyResult(blocked_by_legacy=True)`, kein
   Rückfall (Datei ist richtig, wirkt nach der Migration).
9. **Erfolg = Prozess läuft + Config geladen** (0a.9): `ActiveState=active`, gleiche `MainPID` und unverändertes
   `NRestarts` über ≥ 3 s (pipewire beendet sich bei Fehlern in Config oder Modul-Ladevorgang), und ein Client mit
   dieser PID im Haupt-Graphen; wenn Test 11 es bestätigt, zusätzlich `airplay.config.hash`.
   **Fehlende Ausgänge sind nur Warnungen** (Gerät im Standby), kein Rückfall.
10. **Rückfall** nur, wenn 9 scheitert: `.prev` zurück, `restart`, `ApplyResult(rolled_back=True, error=…,
    journal=<letzte 20 Zeilen der Unit seit dem Neustart>)`.
11. Marker aus 6 löschen, Ereignis schreiben (journald im systemd-Modus über stdout, sonst Ereignisliste).
`airplayctl apply --dry-run` zeigt Datei und Diff.

**Grenzen von apply (ADR-0005):** apply startet ausschließlich das eigene Backend neu (Unit
`pipewire-airplay-gui-discover.service` bzw. eigenes Gio.Subprocess), auch im Rückfall. Es fasst weder
pipewire/pipewire-pulse/wireplumber noch `~/.config/pipewire/pipewire.conf.d/` noch `~/.local/state/wireplumber/` an.
Ist der Dienst wegen Altlast gesperrt (8), bleibt es bei `blocked_by_legacy=True` + Issue `legacy_pending`; apply
bietet **keinen** Neustart an.

### 4. `check` und `install` getrennt (0a.14)
- `airplayctl check [--json]`: **nur lesen**, auch ohne Rechte, beliebig oft. Prüft: PipeWire läuft und Version ≥
  Mindestversion (Abschnitt 9); RAOP-Module vorhanden (`libpipewire-module-raop-{discover,sink}.so` im Modulpfad);
  avahi-daemon über D-Bus erreichbar; `pw-dump`, `wpctl`, `pactl`; python3-gi + typelib Gio-2.0; für das
  Tray-Programm GTK3 + XApp bzw. AyatanaAppIndicator3 (ADR-0004); systemd-Benutzerinstanz; Unit installiert und
  aktiv; Altlasten (Abschnitt 5); **Firewall** (0a.14): ufw aktiv (`/etc/ufw/ufw.conf` `ENABLED=yes`, lesbar ohne root)
  bzw. firewalld (D-Bus) → Hinweis, dass raop-sink eingehende UDP-Pakete (Timing/Steuerung) braucht, mit
  Befehl zum Kopieren; ob die Regeln wirklich stören, ist ohne root nicht lesbar → Befund „unbekannt“.
- `airplayctl install`: ruft `check`, zeigt was fehlt, installiert nach Bestätigung (pkexec, Konzept 6), legt Unit,
  Autostart, Grundconfig an, Migration (Abschnitt 5), dann wieder `check`. Ändert nie bestehende Nutzer-Config.

### 5. Migration von der alten Einrichtung (0a.10)
Erkennung `pwairplay.services.legacy.detect(ctx) -> Op[LegacyState]`: Modul `libpipewire-module-raop-discover` im
Haupt-pw-dump (Module anderer Prozesse erscheinen dort nicht) + Herkunftsdatei in `~/.config/pipewire/pipewire.conf.d/`,
`/etc/pipewire/…`, `/usr/share/pipewire/…`; Altdienste wie `raop-music-assistant.service` (User-Units mit
`pipewire -c` und raop-Config), aktiv laut `systemctl --user is-active`.

Ablauf in `install` (jeder Schritt nach Bestätigung, gezielt über Namen/IDs; **ohne jeden Neustart des
Haupt-PipeWire, ADR-0005 Abschnitt 3**):
1. Altdienst (eigener Prozess, unkritisch): läuft ein Stream auf seinem Ausgang → `BusyStreaming` wie bei apply;
   sonst `systemctl --user stop raop-music-assistant.service`, dann `disable` (dessen `[Install]` hat kein `Also=`;
   vor jedem `disable` wird `[Install]` gelesen – steht `Also=` auf einer geschützten Unit, werden statt `disable` nur
   die eigenen `*.wants`-Links entfernt). Datei bleibt.
2. Nutzer-Datei `raop-discover.conf` → `raop-discover.conf.disabled-by-pipewire-airplay-gui`. Wirkt erst beim
   nächsten Start des Haupt-PipeWire.
3. **Das laufende Modul wird geduldet** bis zum nächsten Start des Haupt-PipeWire (Rechnerneustart, Update, Absturz).
   Kein `pw-cli destroy` (Module: `r, m`, nie erlaubt; Nodes: raop-discover legt sie bei der nächsten mDNS-Änderung
   wieder an → Duplikate), kein Verstecken (bräuchte WirePlumber-Neustart).
4. Bis dahin verhindert `discover may-start` (ExecCondition bzw. Prüfung vor dem Kindprozess) den neuen Prozess →
   nie doppelte Ausgänge. Issue `legacy_pending`: „Umstellung wirkt nach dem nächsten Neustart des Rechners“
   (bei `Linger=no` laut `loginctl show-user -p Linger`: „nach der nächsten Anmeldung“). Startet PipeWire irgendwann
   ohne die Datei, startet unser Dienst über `WantedBy=pipewire.service` von selbst.
5. Entfällt (früher: angekündigter Neustart des Haupt-PipeWire). Kein Knopf, keine Rückfrage, kein Hintergrund-Neustart.
- raop-discover aus **System**-Verzeichnissen kann ohne root nicht abgeschaltet werden → Befund mit Befehl zum Kopieren.
- `uninstall` stellt umbenannte Dateien nicht ungefragt wieder her.
- **WirePlumber-Zustand** (`~/.local/state/wireplumber/default-nodes`, `restore-stream`) wird weder bei `install`
  noch bei `uninstall`/`restore` geschrieben; tote `raop_sink.…`-Einträge sind harmlos und werden nur gemeldet
  (ADR-0005 Abschnitt 4).

### 6. Neu auflösen und Ziele festschreiben (0a.11)
`pwairplay.monitor` hört auf: Avahi `ItemNew/ItemRemove`, Avahi-A-Record-Änderungen, `Gio.NetworkMonitor`
(`network-changed`, läuft auch in Flatpak), logind `PrepareForSleep(false)` (Aufwachen; System-Bus, in Flatpak nur
mit `--system-talk-name=org.freedesktop.login1`), optional NetworkManager `PrimaryConnection`. Nach einem Ereignis
3 s entprellen, dann Momentaufnahme + `render_rules`. Ergebnis ≠ aktuelle Datei (neue Adresse, neues Ziel ohne
festen Namen) → `apply`:
- **Entschieden (Julian, Abschnitt 0 „Adresswechsel“):** automatisch, wenn auf keinem eigenen Ausgang ein Stream
  läuft (Neustart ist dann unhörbar, und mit festen Namen findet WirePlumber das Standardziel wieder); sonst Hinweis
  im Tray mit Knopf „Jetzt neu einlesen“ (`apply --force` nach Rückfrage).

### 7. Ereignisse und Fehler lesen
- **Graph:** `pw-dump --monitor -N` als Subprozess (über den Runner-Adapter); der Parser
  (`pwairplay.system.pipewire`, gi-frei, testbar mit `pw-dump-monitor.json`) liest die Folge von JSON-Arrays
  inkrementell (`json.JSONDecoder.raw_decode`) und hält eine Tabelle `id → Objekt`:
  - **Entfernt:** Objekt **ohne** `type` und mit `"info": null` → `id` aus der Tabelle löschen. Der Typ wird aus der
    Tabelle genommen (für Ereignisse „Ausgang weg“), **nie** aus dem Entfernt-Objekt. Entfernungen dürfen also nicht
    über `type` gefiltert werden. Unbekannte `id` beim Entfernen → ignorieren.
  - **Neu/geändert mit `info`:** Objekt ersetzen (pw-dump schickt das ganze `info`; `change-mask` nur als Hinweis).
  - **Metadata:** Feld `metadata` statt `info`; Einträge je `(subject, key)` **zusammenführen**, nicht ersetzen
    (Änderungen enthalten nur geänderte Schlüssel). `value: null` bzw. fehlender Wert = Schlüssel gelöscht
    (Annahme, im Fixture nicht belegt → Test siehe unten). Daraus `default.audio.sink` (Standardausgang) und
    `restore.stream.*` (gemerkte Ziele/Lautstärken, für 0a.6 und Test 14).
  - Erstes Array = voller Zustand; jedes weitere = Änderungen. Ersetzt `pw-mon`. Abbruch des Prozesses → Neustart
    mit Backoff + Tabelle aus dem neuen Anfangs-Dump neu aufbauen (nicht zusammenführen).
- **Journal (0a.12):** systemd-Modus `journalctl --user -u pipewire-airplay-gui-discover.service -f -o json -p warning`
  (Subprozess); child-Modus: stderr des Kindes. Altlast: dieselben Zeilen aus `-u pipewire.service` lesen (nur solange
  `legacy_main_discover`). Auswertung rein funktional (`pwairplay.monitor.journal`, testbar mit `journal-raop.json`):
  1. **Klassifizieren** nach `MESSAGE` (Muster, Zahlen/Zeiger herausgenommen): `control_packet`
     (`mod.raop-sink: error sending control packet: -N`), `connection_error` (`… got connection error -N` +
     `mod.raop-sink: error -N`), `connect_failed` (`Could not connect to <adresse>:<port>: …`). Andere Zeilen ignorieren.
  2. **Schwelle „hängt“:** **≥ 5 gleichartige Zeilen** (gleiche Klasse, gleicher `_PID`) **in 10 s** (gleitendes Fenster
     über `__REALTIME_TIMESTAMP`). Ein hängender Ausgang (~1/s) löst damit nach ca. 5 s aus. Die alte Schwelle
     „≥ 20 in 10 s“ hätte für **einen** hängenden Ausgang nie angeschlagen (nur ~10 Zeilen in 10 s). Ende: 30 s ohne
     gleichartige Zeile → Befund verschwindet. `connection_error` und `connect_failed` sind Einzelereignisse
     (Ereignisliste), keine Schwelle.
  3. **Ergebnis** ist zunächst nur **„irgendein AirPlay-Ausgang hängt“** (Issue `send_errors` **ohne** `target_id`,
     `params`: `count`, `window_s`, `pid`; Tray-Symbol „Fehler“, ADR-0004). Die Zeilen nennen kein Gerät.
  4. **Zuordnung zu einem Ziel nur, wenn eindeutig:** (a) die Zeile enthält eine Adresse (`connect_failed`), die genau
     zu einem Ausgang/Ziel passt (`raop.ip` im Node-Namen bzw. `used` des Ziels); oder (b) unter den Ausgängen,
     deren `client_pid` = `_PID` der Zeile ist, ist **genau einer aktiv** (pw-dump-Zustand `running` oder `idle`) im
     Fenster der Zeilen. Dann `target_id` gesetzt und `OutputState.ERROR` für diesen Ausgang. Sonst bleibt es beim
     Befund ohne Ziel. Nie raten, keine Zeitkorrelation (die Vermutung „Zeiger 0x5c1ceb572e20 = direkter Onkyo“ im
     Fixture-README ist genau so eine und bleibt unbewiesen).
  5. Bekannte Texte bekommen eine verständliche Meldung („AirPlay-Verbindung abgebrochen, der Ausgang sendet ins
     Leere. Ziel neu wählen oder ‚Reparieren‘.“). Rohzeilen in der Diagnose.
- **Verlust-Schutz (0a.7):** verschwindet ein eigener Ausgang mit Stream außerhalb der angekündigten Frist →
  Ereignis; Aktion nach `on_target_lost` (ADR-0003). WirePlumber verschiebt **vorher** schon; was hörbar wird, klärt
  Test 9, erst danach wird über einen Parkplatz entschieden (Test 14).

### 8. Wo Ausgänge des eigenen Prozesses erkannt werden
Anzeigen: `node.name` mit Präfix `airplay.` bzw. Node-Prop `airplay.managed = true`, oder `client.id` → PID des
Backends. Vor verändernden Aktionen zusätzlich der Besitzbeweis aus ADR-0001 Abschnitt 5.

### 9. PipeWire-Mindestversion (0a.14)
**Entschieden (Julian, Abschnitt 0): 1.0**, getestet wird auf 1.0.5. `check` meldet ältere Versionen als nicht unterstützt (Abbruch von
`install`, `--force` möglich). Grund: `stream.rules`/`create-stream` in raop-discover ist in der 1.0-Doku
beschrieben; ab welcher 0.3.x es zuverlässig geht, ist nicht belegt. Betroffen: Ubuntu 22.04/Mint 21 (0.3.48),
Debian 12 (0.3.65). Wer Debian 12 braucht, bekommt einen eigenen Test vor der Freigabe.

## Alternativen
- **Regeln im Haupt-PipeWire (`pipewire.conf.d`)**: jede Änderung braucht einen Haupt-Neustart. Verworfen (Konzept,
  Abschnitt 0 MUSS, ADR-0005).
- **Migration mit angekündigtem Haupt-Neustart** (S1-2b, Schritt 4 alt): brach am 05.12. dreimal Ton und Mikro.
  Verworfen (ADR-0005).
- **Nur explizite Regeln (ohne Auffangregel 3):** neue Geräte erst nach `apply`. Widerspricht Abschnitt 0 („überall
  automatisch“). Verworfen.
- **Regeln 1/2 mit `raop.ip.version = 4`** (S1-2): dann entscheidet die Reihenfolge der Meldungen (0a.2). Verworfen.
- **Nur raop-sink je Ziel** (wie raop-music-assistant.conf): jede neue Adresse/jeder Port braucht `apply`; hat den
  Altdienst ins Leere laufen lassen (.178 → .197). Verworfen; raop-sink nur für eigene Ziele.
- **Einzelne raop-sink-Nodes des alten Moduls zerstören statt Modul:** raop-discover legt sie bei der nächsten
  Meldung neu an. Verworfen.
- **Kindprozess per `systemd-run --user --scope`:** im Sandkasten meist nicht erlaubt; ohne systemd gar nicht.
- **Python-Threads + subprocess** (S1-2): widerspricht 0a.14. Verworfen.

## Folgen
- Neue Geräte bekommen sofort einen Ausgang (Regel 2/3); feste Namen erst nach dem nächsten `apply`, der im Ruhezustand
  von selbst kommt (Vorschlag 6).
- Discover-Neustart unterbricht AirPlay-Ton → `apply` startet nur bei Änderungen und nie während Wiedergabe ohne
  Rückfrage.
- Im child-Modus gibt es Ausgänge nur, solange das Tray-Programm läuft (Konzept 8, so gewollt).
- Tests: `render_rules` als Snapshot gegen die Fixtures; Exklusivität per Property-Test mit einem Python-Nachbau des
  1.0.5-Matchers (je Meldung genau eine Regel, auch bei IPv6-Meldung zuerst); Waisen-Schutz mit gefälschtem
  `/proc`-Baum; Journal-Schwelle und -Zuordnung mit `journal-raop.json` (ein bzw. zwei hängende Ausgänge, Rate 1/s und 2/s);
  Monitor-Parser mit `pw-dump-monitor.json` (Entfernen ohne `type`, Metadata-Teiländerung).

## Erst durch Live-Tests zu bestätigen (Konzept Abschnitt 10)
| Annahme | Test |
|---|---|
| raop-discover läuft im eigenen Prozess, Regeln mit `!~` wirken, `node.name` aus `stream.props` kommt an, keine Duplikate; `airplay.config.hash` sichtbar? | 11 |
| Regel ohne `raop.ip.version`: IPv6-Meldung zuerst ergibt trotzdem IPv4-Ausgang mit .77 | 10 |
| Neustart des Discover-Dienstes während Wiedergabe: wohin fällt der Ton, kommt er zurück | 1 |
| `BindsTo` + `WantedBy=pipewire.service`: Dienst kommt nach PipeWire-Start wieder, Härtung stört `ExecCondition` nicht | 2 → ADR-0005 N2 (nach Rechnerneustart, nie absichtlich PipeWire neu starten) |
| ~~`pw-cli destroy` auf das alte Modul~~ (laut Quelltext unmöglich); `may-start` sperrt bei Altlast, keine Duplikate | 12 → ADR-0005 N4 |
| Neu-Auflösen nach Aufwachen und WLAN↔LAN-Wechsel während Wiedergabe | 13 |
| Verlust: Weg und Dauer des hörbaren Tons | 9 |
| Kindprozess im Flatpak/strikten Snap (Socket, Avahi, `setpriv`/pdeathsig) | 7 |
| Journal-Zuordnung (b): ist ein hängender Ausgang in pw-dump `running`/`idle`? Konzept 0a.12 sah „suspended“ – dann greift (b) nie und es bleibt beim Befund ohne Ziel | neuer Test A4: bei Test 9 (Ziel verschwindet während Wiedergabe) `journalctl -f -o json` und `pw-dump --monitor -N` parallel mitschneiden (lesend) |
| Metadata-Löschung in `pw-dump --monitor` (`value: null` oder Eintrag fehlt?) | bei Test 14 mitschneiden |
| Kindprozess endet mit dem Tray-Programm (mit und ohne `setpriv`); Waisen-Schutz greift nach `kill -9` des Tray-Programms | neuer Test A2 (nur in Wegwerf-Sitzung, Prozess danach gezielt per PID prüfen) |

## Offene Fragen
1. ~~Tray löst `apply` selbst aus~~: entschieden (Abschnitt 0 „Adresswechsel“), siehe 6.
2. ~~Mindestversion~~: entschieden, PipeWire 1.0 (Abschnitt 0).
3. Fixtures Journal und `pw-dump --monitor` liegen vor (S1-1-Nachtrag). Offen: ein **Ausgang**, der verschwindet
   bzw. neu entsteht, im Monitor-Mitschnitt (bei Test 9/11, qa-tester).
4. Schwelle „≥ 5 in 10 s“ ist aus einer einzigen Aufnahme abgeleitet; nach Test A4 ggf. anpassen.
