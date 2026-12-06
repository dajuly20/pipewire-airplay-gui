# Änderungen

Alle nennenswerten Änderungen an pipewire-airplay-gui. Format nach
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach [Semantic Versioning](https://semver.org/lang/de/).

## [Unveröffentlicht]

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

[Unveröffentlicht]: https://github.com/dajuly20/pipewire-airplay-gui/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/dajuly20/pipewire-airplay-gui/releases/tag/v0.1.0
