# ADR-0006: RAOP-Module entladen ist kein Neustart (nur bei `uninstall`, nur geprüfte IDs)

- **Status:** vorgeschlagen (gui-entwickler im Auftrag des Koordinators, 2026-12-05, Zusatzauftrag Julian)
- **Bezug:** ADR-0005 (MUSS: nie pipewire, pipewire-pulse oder WirePlumber neu starten), ADR-0002 Abschnitt 5,
  BACKLOG S2-11 (vormals S2-9)
- **Ändert:** ADR-0005 Abschnitt 3 für `uninstall`: raop-discover im Haupt-PipeWire bleibt dort nicht mehr bis zum
  nächsten Start geladen, sondern wird entladen. `install` (Übergang) bleibt wie in ADR-0005.

## Kontext
Julian: `airplayctl uninstall` soll **alle** AirPlay-Ausgänge sofort entfernen, auch solche, die auf anderem Weg
eingerichtet wurden (Datei in `pipewire.conf.d`, `/etc`, `pactl load-module module-raop-discover`, paprefs). Ein
Neustart des Haupt-PipeWire kommt nicht in Frage (ADR-0005). PipeWire und pipewire-pulse können ein einzelnes Modul
zur Laufzeit entladen: `pw-cli destroy <modul-id>` (Registry-Objekt `PipeWire:Interface:Module`) bzw.
`pactl unload-module <index>`. Dabei laufen alle Daemons weiter; nur die Ausgänge dieses Moduls verschwinden, und
Programme darauf wechseln auf den Standardausgang.

`guard_argv` sperrte `pw-cli destroy|d` und `pactl unload-module` bisher ganz, weil sie mit einer falschen ID
Core, Clients, Nodes oder Protokoll-Module abräumen (Ton weg wie bei einem Neustart).

## Entscheidung
1. **Nur `services/uninstall.py`** entlädt Module, und nur Module mit genau diesen Namen:
   `libpipewire-module-raop-discover`, `libpipewire-module-raop-sink` (Haupt-PipeWire, aus `pw-dump`) und
   `module-raop-discover`, `module-raop-sink` (pipewire-pulse, aus `pactl list modules short`).
2. **Unmittelbar vor jedem Entladen** wird neu gelesen: Die ID muss noch ein Modul mit genau dem erwarteten Namen
   sein; im Haupt-PipeWire muss der Haupt-Daemon erkennbar sein (`core.daemon`). Sonst Fehler, nichts entladen.
   raop-discover zuerst; seine raop-sink-Module verschwinden mit ihm und werden dann als „schon weg“ gemeldet.
3. **Kapselung in `guard_argv`:** `pw-cli destroy <id>` und `pactl unload-module <index>` sind nur mit einem
   `RaopUnloadGrant` erlaubt, das genau diese ID enthält (Module oder – siehe Befund – RAOP-Nodes), in genau dieser Form (drei Argumente, ID > 0). Erzeugt
   wird es nur in `services/uninstall.py` (statischer Test). Alles andere bleibt gesperrt: andere IDs, Core 0,
   Nodes, fremde Module, `pw-cli quit`, `pactl exit`, Aufrufe hinter `env`/Startern.
4. **Vorher:** läuft Ton über einen Ausgang dieser Module → `BusyStreaming` (ohne `--force` Abbruch). Ist der
   Standardausgang ein AirPlay-Ausgang, wird vorher der lokale Ausgang Standard (`wpctl set-default`).
5. **Dateien:** Nutzer-Configs in `~/.config/pipewire/pipewire.conf.d/` und `pipewire-pulse.conf.d/`, die
   RAOP-Module laden, werden gesichert und entfernt (`--restore` holt sie zurück). Systemweite Dateien
   (`/etc/pipewire`, `/usr/share/pipewire`), die Haupt-Config des Nutzers und der paprefs-Schalter werden nur
   gemeldet (kein sudo). `--restore` stellt keine Module wieder her; sie kommen mit dem nächsten Start bzw.
   `airplayctl install`.

## Befund live (05.12., 20:16 und 20:2x) und Entscheidung Node-Destroy (Julian)
- `airplayctl uninstall --yes --force` (20:16): PipeWire-PIDs unverändert, Tray/Suchdienst/Autostart/discover.conf
  weg, Standard → `alsa_output.pci-…`, Chrome dorthin gewandert. **Aber:** `pw-cli destroy` auf die Modul-IDs
  29/39/46/51 war wirkungslos (Exit 0!), Module und Ausgänge blieben. `pw-cli info 29`: Rechte `r--m-` – Modul-Objekte
  sind für Clients in PipeWire 1.0.5 nicht zerstörbar. Ausgänge (Nodes, z. B. 48) und interne Clients: `rwxm-`.
  uninstall meldete trotzdem „[erledigt] entladen“ (behoben: siehe unten).
- Von Hand (20:2x): `pw-cli destroy` auf die `raop_sink.*`-Nodes 48/50/53 des Haupt-Daemons entfernt die Ausgänge
  sofort; PipeWire-PIDs unverändert, Standard blieb lokal. Die Modul-Objekte 39/46/51 und raop-discover 29 bleiben
  als Leichen bis zum nächsten Start; eine TCP-Verbindung zu Sony .70:1064 blieb offen.
- **Entscheidung (Julian: „Das soll beim Uninstall weg sein.“):** uninstall zerstört zusätzlich die Ausgänge
  (Nodes `raop_sink.*`, Audio/Sink, Client = Haupt-Daemon). Der Grant kennt dafür `pw_nodes` (genau diese IDs).
  Vor jedem Zerstören wird neu gelesen (Node da, gleicher Name, Audio/Sink, Haupt-Daemon), laufender Ton → ohne
  `--force` Abbruch.
- **Ehrliche Meldung:** Rechte aus `pw-dump` (`permissions`); ohne `w`+`x` steht schon im Probelauf
  „[nicht möglich] … PipeWire erlaubt das Entladen nicht (Rechte r--m-); verschwindet beim nächsten Start, die
  Dateien sind schon entfernt“. Nach jedem destroy/unload wird neu gelesen; nur was wirklich weg ist, heißt
  „erledigt“. „nicht möglich“ ist kein Fehler-Exitcode, steht aber deutlich in den Hinweisen: „Ausgang entfernt; das
  Modul selbst bleibt bis zum nächsten Start im Speicher …, raop-discover kann neue Ausgänge anlegen, falls sich ein
  Gerät neu meldet – Config ist entfernt, nach dem Neustart endgültig weg.“
- **Offen:** raop-discover (Leiche) kann bis zum Neustart neue Ausgänge anlegen; offene TCP-Verbindungen der
  Modul-Leichen. Ein erneuter `uninstall` räumt neue Ausgänge wieder ab.

## Folgen
- `uninstall` hinterlässt keine laufenden AirPlay-Ausgänge mehr (außer systemweit eingerichtete nach dem nächsten
  Start, darauf weist der Bericht hin).
- Neue gesperrte/erlaubte Fälle in `tests/test_no_audio_restart.py`; Ablauf in `tests/test_uninstall.py`.
- Live-Test mit Julian offen: nach `uninstall --yes` laufen pipewire, pipewire-pulse, WirePlumber mit denselben PIDs,
  Chrome/Claude/Mikro haben Ton, keine `raop_sink.*`/`airplay.*` mehr in `wpctl status`.

## Nachtrag S2-16: eigener Grant für eigene Ausgänge
`RaopUnloadGrant` bleibt uninstall vorbehalten. Für das Ausblenden ohne Neustart gibt es `OwnNodeDestroyGrant`
(`system/command.py`): genau **eine** Node-ID, Name muss mit `airplay.` beginnen, nur `pw-cli destroy|d <id>`.
Erzeugt nur `services/hide_now.py` nach Prüfung (Client = MainPID des eigenen Suchdienstes, Audio/Sink, w+x);
statischer Test und Grant-Tests in `tests/test_no_audio_restart.py`. Details: ADR-0005, Nachtrag S2-16.

### Nachtrag S2-16 nach Review (2026-12-06)
- **Rechte nur plausibel:** `pw-dump` zeigt die Rechte des *lesenden* Clients (pw-dump), nicht die von `pw-cli`.
  „w+x“ ist deshalb nur eine Plausibilitätsprüfung; maßgeblich ist die Nachkontrolle.
- **ID-Wiederverwendung (Restrisiko):** `pw-cli` in PipeWire 1.0.5 zerstört nur per Objekt-ID (`destroy
  <object-id>`), nicht per `object.serial`. Zwischen dem frischen Lesen und dem `destroy` liegen wenige
  Millisekunden; würde die ID in diesem Fenster frei und neu vergeben, träfe `destroy` ein fremdes Objekt. Das
  Fenster lässt sich mit `pw-cli` nicht schließen. Nachkontrolle in `services/hide_now.py`: danach muss die
  Serial des Ausgangs fehlen, und kein anderer vorher vorhandener Node darf verschwunden sein (Links an den
  zerstörten Node verschwinden erwartungsgemäß). Sonst laute Warnung („ACHTUNG …“, JSON `apply.collateral`).
  Dasselbe Restrisiko hat `uninstall` (Abschnitt „Node-Destroy“). Abhilfe später: Destroy über eine eigene
  Verbindung mit Registry-Ereignissen (Serial prüfen und im selben Client zerstören), sobald es eine
  gi-freie Bindung gibt.
- **Aufnahme-Positivliste:** `parec` nur exakt in der Form der Pegelmessung
  (`parec -d <ausgang>.monitor --raw --format=s16le --channels=1|2 --rate=… [--latency-msec=…]
  /…/pipewire-airplay-gui/level-<n>-<pid>.raw`); `pacat`, `parecord`, `pw-cat`, `pw-record`, `pw-midirecord`
  sind ganz gesperrt. Umgehungsfälle (`-dalsa_input…`, `--dev=`, `pacat --rec/-rv`, `pw-cat --rec`,
  `--file-format=wav ~/.bashrc`, `..` im Pfad) sind Tests in `tests/test_no_audio_restart.py`.

## Nachtrag S2-17b (2026-12-06): Ausgänge der alten Einrichtung zu ausgeblendeten Zielen
**Kontext (Julian live):** Onkyo direkt und Sony direkt waren ausgeblendet; das alte raop-discover im Haupt-PipeWire
(Modul-Leiche bis zum Rechnerstart) legte `raop_sink.Onkyo-…173.5000` und `raop_sink.sony-wohnzimmer…` wieder an,
Onkyo direkt war sogar Standardausgang.

**Entscheidung:** Jedes `apply` (auch `hide`) entfernt Ausgänge der alten Einrichtung, die laut Statusbericht zu
**ausgeblendeten** Zielen gehören (Besitzer `legacy-main`; Zuordnung wie `legacy_served`: Modul-args `raop.name`,
sonst Rechner + Port aus dem Node-Namen). Eigener, enger Grant **`LegacyNodeDestroyGrant`** statt `RaopUnloadGrant`
(der bleibt uninstall vorbehalten und kann Module/pulse): genau eine Node-ID, Name `raop_sink.*`, nur `pw-cli
destroy|d`, erzeugt nur in `services/hide_now.py` (statischer Test). Vorher frisch gelesen (Name, Audio/Sink, Client =
Haupt-Daemon), danach Serial-Nachkontrolle wie bei eigenen Ausgängen (Restrisiko ID-Wiederverwendung wie oben).
War der Ausgang Standard: vorher `wpctl set-default` auf den **lokalen Ausgang** (`uninstall.local_output`, Laptop)
– **Entscheidung Julian 06.12.**: nicht „derselbe Lautsprecher über Music Assistant“ (ein Lautsprecher, der
plötzlich Standard wird, kann unerwartet in der WG laut werden). Die geplante Umstellung zeigen Probelauf, Text und
JSON (`default_planned`, „würde Standardausgang umstellen: … → Built-in Audio …“). Busy wie bei eigenen Ausgängen (nur hörbarer Ton, `services/busy.py`). Der alte Zusatzdienst
(`legacy-service`) wird hier nicht angefasst (das macht install/uninstall).
**Folge:** Die Leiche kann die Ausgänge bei der nächsten mDNS-Meldung erneut anlegen; das nächste `apply` entfernt sie
wieder. Endgültig weg erst nach dem Rechnerstart (Config ist entfernt).

**Nach Review (Julian 06.12.):**
- **Bei jedem `apply --yes`**, ausdrücklich auch bei „Neu einlesen“ im Tray (das ruft `apply --yes`), werden alte
  Ausgänge ausgeblendeter Ziele entfernt. Abwägung: Die Modul-Leiche legt sie bei jeder mDNS-Meldung neu an; ohne
  regelmäßiges Entfernen tauchen ausgeblendete Lautsprecher wieder im Sound-Menü auf und können Standard werden
  (Live-Befund). Risiko je Lauf: ein `pw-cli destroy` auf eine frisch geprüfte ID im Haupt-PipeWire (Restrisiko
  ID-Wiederverwendung wie oben, Serial-Nachkontrolle); kein Neustart, Ton/Mikro der Apps unberührt; hörbarer Ton
  darauf → belegt (ohne `--force` nichts entfernt). Julian hat das bewusst so entschieden.
- **Standard nachweislich umgestellt (je Ausgang):** Nach `wpctl set-default <id>` wird bis zu 2 s neu gelesen, bis
  `default.audio.sink` den lokalen Ausgang zeigt (Name gleich, Serial unverändert). Erst dann wird dieser alte
  Ausgang zerstört; sonst bleibt er (Warnung „… nicht entfernt“). `default_moved` ist eine Liste je Ausgang und
  enthält nur nachweisliche Umstellungen. **Restrisiko wpctl-ID-Rennen:** `wpctl set-default` nimmt eine Objekt-ID;
  würde die ID des lokalen Ausgangs zwischen Lesen und Aufruf neu vergeben, zeigte die Nachkontrolle einen anderen
  Standard → kein Zerstören, Warnung; der falsche Standard bliebe dann bis zur Korrektur von Hand gesetzt.
- **Pegel bei exotischen Namen:** Die Aufnahme-Positivliste erlaubt nur Gerätenamen aus `[A-Za-z0-9._:@+-]`. Alte
  Ausgänge mit anderen Zeichen (Leerzeichen, Umlaute, IPv6 mit `%`) sind nicht messbar und gelten als belegt
  (`reason = "unmeasured"`); dann hilft `--force`.
