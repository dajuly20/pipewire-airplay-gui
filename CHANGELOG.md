# Änderungen

Alle nennenswerten Änderungen an pipewire-airplay-gui. Format nach
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach [Semantic Versioning](https://semver.org/lang/de/).

## [Unveröffentlicht]

## [0.1.5] – 2026-12-13

### Behoben
- **Tray zeigte keine Übertragungsrate** (0.1.4): Das Tray verglich den Zeitstempel des Zähldienstes (Zeit seit dem
  Rechnerstart) mit der Uhrzeit und hielt deshalb jeden Stand für veraltet. Jetzt erscheint die Rate in der Karte
  „Jetzt läuft“ und in der Diagnose-Box LIVE. `airplayctl status` war nicht betroffen.

## [0.1.4] – 2026-12-13

### Neu
- **Hängende AirPlay-Ausgänge werden erkannt und neu verbunden** (S3-11, Live-Befund 13.12.): War ein Gerät ohne
  Strom oder im Standby, blieb sein Ausgang „läuft“, ohne Verbindung zum Gerät. Jetzt zeigt das Tray „Gerät nicht
  verbunden“ bzw. „Gerät nicht erreichbar (ausgeschaltet?)“ statt „streamt“ und bietet „Neu verbinden“ (nur eigene
  AirPlay-Ausgänge). Ein Gerät ohne Strom wird an unbestätigten, wiederholt gesendeten Daten erkannt, auch wenn die
  Verbindung auf dem Rechner noch offen aussieht. Automatisch wird nach 30 s
  neu verbunden, höchstens einmal je 120 s und fünfmal je Stunde und Ausgang; erfolgreich gilt es erst nach 60 s
  stabiler Verbindung, nach drei Fehlversuchen kommt die Warnung „antwortet nicht“.
- `airplayctl reconnect <id> [--if-zombie] [--json]`: verbindet einen Ausgang neu (kurz trennen, neue Sitzung zum
  Gerät) und wartet bis 12 s auf die Verbindung. PipeWire und der Suchdienst laufen weiter.
- `status --json`: Feld `link` je Ausgang (`connected`, `not_connected`, `unknown`) und `link_reason`
  (`peer_unreachable`, `no_session` oder leer); die Textausgabe zeigt „Gerät
  nicht verbunden – airplayctl reconnect <id>“.
- **Übertragungsrate und Empfänger-Herzschlag je Lautsprecher** (S3-15, ADR-0007): Der neue Systemdienst
  `pipewire-airplay-gui-counters` zählt mit einer eigenen nftables-Tabelle (`inet pwairplay`, nur zählen, nie
  blockieren) die Pakete des Suchdienstes je Ziel und schreibt alle 2 s `/run/pipewire-airplay-gui/traffic.json`.
  Tray, Fenster und `airplayctl status` zeigen daraus „Übertragung: … Mbit/s raus · Antworten …/s“ und warnen, wenn
  ein Empfänger seit über 10 s nicht mehr antwortet; `status --json` hat je Ausgang das Feld `traffic`. Der Dienst
  läuft als flüchtiger Benutzer mit nur `CAP_NET_ADMIN`. Das `.deb` schaltet ihn bei der Installation ein,
  `nftables` ist empfohlen (ohne nft bleibt er aus, die Anzeige sagt „nicht verfügbar“). pipx und `make install`
  installieren ihn nicht.
- **„Neu verbinden“ immer sichtbar** für jeden eigenen AirPlay-Ausgang (Popup-Zeile, Knopf neben „Trennen“,
  Fensterzeile, Diagnose, Menü „Neu verbinden ▸“), weil sich nicht jede verworfene Sitzung erkennen lässt (z. B.
  Music Assistant spielt auf dem Gerät inzwischen etwas anderes). Die Automatik verbindet weiter nur hängende
  Ausgänge neu.
- **Diagnose: Box „LIVE“** je Ziel (Zustand, Verbindung, TCP-Details, Programme, letzte Änderung) und „Neu verbinden“
  neben „Neu einlesen“. Für Fehlersuche: `tools/rtsp-watch.py` zeigt die RTSP-Header live je Ziel (braucht sudo).

### Behoben
- **Neu einlesen nach Netzwechsel:** War der Rechner per WLAN und LAN verbunden und fiel eins weg, entfernte
  PipeWires Suchdienst alle AirPlay-Ausgänge, obwohl die Geräte weiter erreichbar waren; „Neu einlesen“ meldete
  „kein Neustart nötig“. Jetzt startet es den eigenen Suchdienst neu, wenn erwartete Ausgänge fehlen
  (`restart_reason` `outputs_missing`, Feld `missing_before`), automatisch nur in Ruhe und höchstens alle 10 min.
- „Ausgang wählen“ gibt gemerkte Stream-Ziele jetzt wirklich frei: `pw-metadata … target.object -1` las `-1` als
  Option, das Popup zeigte dann die komplette Hilfe von pw-metadata. Jetzt mit `--` davor; im Fehlerfall zeigt das
  Popup nur noch eine kurze Zeile.

### Geändert
- ADR-0005, Nachtrag „S3-6 Zombie-Sinks“.

## [0.1.3] – 2026-12-13

### Behoben
- **Ton bricht nicht mehr weg, wenn ein neues Gerät auftaucht** (S3-1, Julians Fehlermeldung vom 06.12.): Der
  Suchdienst startet nicht mehr von selbst neu, solange etwas über AirPlay verbunden ist (auch pausiert) oder der
  Standardausgang ein AirPlay-Ziel ist. Neue Geräte werden übernommen, sobald Ruhe ist; im Tray erscheint bis dahin
  die blaue Leiste „Neue Geräte gefunden … Jetzt übernehmen“.
- Vor jedem Neustart des Suchdienstes werden die eigenen AirPlay-Ausgänge sauber getrennt (der Receiver bekommt ein
  ordentliches Ende statt einer hängenden Verbindung). Danach holt das Programm Standardausgang und Streams auf
  dieselben Ausgänge zurück; was nicht klappt, meldet das Tray.
- AirCast-Brücken, die einen Receiver ein zweites Mal anbieten (Name mit „+“), werden erkannt und standardmäßig
  ausgeblendet. Genau so ein Duplikat hatte den Neustart ausgelöst.
- **„Mikro/Ton reparieren“ findet hängende Audio-Dienste von Chrome und der Claude-App wieder** (S3-9): Diese
  Programme melden ihre Befehlszeile als einen einzigen Text; die Erkennung zerlegt ihn jetzt. Vor dem Beenden gilt
  weiter die strenge Prüfung von Programmpfad und Elternprozess.

### Geändert
- „Neu einlesen“ im Tray läuft über `apply --json` und zeigt das Ergebnis.
- `ensure --json` meldet zusätzlich `refresh_deferred`, `deferred_reason`, `new_devices`, `bridge_outputs`,
  `bridge_hidden`, `in_use`, `routing_restored`, `routing_failed`, `routing_gone`; `apply --json` zusätzlich
  `suspended` und `routing_saved`.
- ADR-0005, Nachtrag S3-1: eng begrenzte Erlaubnis, nur die eigenen AirPlay-Ausgänge vor einem Neustart des
  eigenen Suchdienstes zu trennen.

## [0.1.2] – 2026-12-06

### Neu
- `airplayctl repair` und Tray/Fenster „Mikro/Ton reparieren“: misst alle Mikrofone; liefert eines keine Samples,
  wird das Kartenprofil aus- und wieder eingeschaltet; hängende Audio-Dienste von Chrome/Claude werden genau per PID
  beendet. Kein PipeWire-Neustart.
- `airplayctl restart-pipewire --yes` und Knopf „PipeWire neu starten“ (nur nach Rückfrage): Notfall-Neustart von
  pipewire, pipewire-pulse und wireplumber, danach automatisch repair. Einziger Codepfad, der das darf (ADR-0005).
- „Wieder einschalten“: Wurde nach `airplayctl uninstall` das Paket neu installiert, heben Tray bzw. `ensure` die
  eigene Abschaltung (Masken, Autostart-Sperre) selbst auf.

### Geändert
- Pegelmessung (auch „Ton läuft gerade“-Prüfung) wartet auf echte Daten statt still als belegt zu gelten.

### Behoben
- Keine verwaisten `parec` mehr am Mikrofon nach repair bzw. Pegelmessung: Bei Zeitlimit und Abbruch beendet der
  Runner die ganze Prozessgruppe des Kindes, nicht nur das Kind selbst.

## [0.1.1] – 2026-12-06

### Neu
- **Startet nach der Paketinstallation von selbst** (Julian: „komisch, dass man es von Hand aufrufen muss“): das
  `.deb` legt den Suchdienst nach `/usr/lib/systemd/user/` und schaltet ihn für alle Benutzer ein. Beim ersten
  Start richtet er sich selbst ein (`ExecStartPre=airplayctl ensure --prestart`: kurze Gerätesuche, sonst
  Start-Config; scheitert nicht an fehlendem Netz). In laufenden Sitzungen startet die Installation ihn sofort.
  `airplayctl install` ist nach der Paketinstallation nicht mehr nötig (bleibt für pipx/`make install`).
- **`airplayctl ensure`**: Einrichtung sicherstellen, idempotent, nie Neustart (Config erzeugen, eigenen Dienst
  einschalten und starten; ohne Unit wie `install --yes`). Der Tray ruft es beim Start, wenn nichts eingerichtet
  ist. `--refresh` holt für neu aufgetauchte Geräte eigene Ausgänge `airplay.<id>` nach; `--json` für den Tray.
- **`airplayctl check`** nennt fehlende Pakete passend zur Distribution (Debian/Ubuntu/Mint, Fedora, Arch,
  openSUSE; aus `/etc/os-release`).

### Geändert
- „Eingerichtet“ hängt an Config und Einschalt-Zustand (für den Benutzer oder global), nicht mehr daran, ob die
  Unit geladen ist (die Paket-Unit ist immer geladen). `apply` startet einen ausgeschalteten Dienst nicht.
- `airplayctl install` schreibt keine eigene Unit mehr, wenn die Paket-Unit da ist; eine eigene aus 0.1.0 wird
  gesichert und entfernt, eine Maskierung aufgehoben.
- `airplayctl uninstall` bei installiertem Paket: schaltet nur für diesen Benutzer ab (Suchdienst maskiert,
  Tray-Autostart aus) und nennt `sudo apt remove pipewire-airplay-gui`.
- `airplayctl --version` ohne Installation: `unknown` statt einer veralteten festen Zahl.
- Starter: Kategorien ohne `Settings`, `TryExec` mit dem rohen Programmpfad.
- Test-Aufzeichnungen ohne echte Domains und Adressen.

## [0.1.0] – 2026-12-06

Erste installierbare Version („Stufe 1“). Alpha: läuft im Alltag am Laptop des Autors (Linux Mint 22.3,
PipeWire 1.0.5), auf anderen Systemen noch wenig erprobt.

### Neu
- **Eigener Suchdienst** `pipewire-airplay-gui-discover.service` (nur für den eigenen Benutzer): findet
  AirPlay-1-Lautsprecher (RAOP) im Netz und legt sie als normale PipeWire-Ausgänge an, mit festem Namen
  `airplay.<id>`.
- **Adressen reparieren:** Meldet ein Gerät eine Adresse, die vom Rechner aus nicht erreichbar ist (Docker-Adresse,
  `fe80::`), wird der Rechnername neu aufgelöst und die richtige Adresse genommen.
- **Leise anfangen:** neue Ausgänge starten mit 30 % Lautstärke, mehr als 100 % geht nicht.
- **Kommandozeile `airplayctl`:** `check` (nur prüfen), `install`, `apply`, `status`, `hide`/`show`
  (Ziele aus- und einblenden), `uninstall` (mit Sicherung und `--restore`). Ändernde Befehle ohne `--yes` sind ein
  Probelauf; `--json` für Skripte.
- **Tray `pipewire-airplay-gui`** (Probestand): auf Cinnamon Popup mit „Jetzt läuft“, Pause, Trennen, Lautstärke
  und Zielliste; sonst AppIndicator-Menü; ohne Tray-Bereich ein Fenster. Großes Fenster mit Zielen, Diagnose,
  Adressen und letzten Ereignissen. Startet nach `airplayctl install` sofort und bei jeder Anmeldung.
- **Status aus echtem Zustand:** `status`, Tray und Fenster lesen den tatsächlichen Zustand von Dienst, Modulen und
  Ausgängen, nicht nur die Config.
- **Ausblenden wirkt sofort**, ohne Neustart; solange über einen betroffenen Ausgang hörbar Ton läuft, wartet es
  und zeigt das an.
- **Alte Einrichtung übernehmen:** `airplayctl install` sichert und entfernt eine Einrichtung aus
  `setup-airplay.sh`; bis zum nächsten Rechnerstart gibt es keinen Lautsprecher doppelt.
- **Installation:** `.deb` für Debian/Ubuntu/Linux Mint, `pipx install --system-site-packages`, oder klonen und
  `make install`. AppStream-Metadaten, Starter und Symbol für Software-Center.

### Sicherheit und Robustheit
- PipeWire, pipewire-pulse und WirePlumber werden nie neu gestartet, auch nicht bei Installation oder
  Deinstallation; Ton und Mikrofon anderer Programme laufen weiter.
- Ausgänge im Haupt-PipeWire entfernen nur `airplayctl uninstall`, `hide` und `apply` bzw. „Neu einlesen“: nur
  AirPlay-Ausgänge, nur unmittelbar vorher geprüfte IDs, mit eigener Freigabe je Fall. War ein solcher Ausgang der
  Standard-Ausgang, wird vorher auf den lokalen Ausgang umgestellt.

### Bekannte Grenzen
- Nur AirPlay 1 (RAOP), kein AirPlay 2.
- Programme, die Pegel aller Ausgänge mitlesen (z. B. pavucontrol), wecken alle AirPlay-Lautsprecher.
- Tray und Fenster sind ein erster Stand; „Kein Ton? Reparieren“, Programme- und Regeln-Seite fehlen noch.

[Unveröffentlicht]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.5...HEAD
[0.1.5]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/dajuly20/pipewire-airplay-gui/releases/tag/v0.1.0
