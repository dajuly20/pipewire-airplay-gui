# Installation – PipeWire AirPlay GUI (RAOP)

Es gibt zwei Stände:

- **[A] Jetzt:** klonen, alte Einrichtung entfernen, Entwicklungsstand von `airplayctl` installieren
  (kann bisher anzeigen und Altlasten entfernen).
- **[B] Wenn es fertig ist:** ein normales Paket plus `airplayctl install`, Tray und Fenster.

Voraussetzung in beiden Fällen: Linux mit **PipeWire ab 1.0** und **Avahi**. Prüfen:

```bash
pactl info | grep -i "server name\|Name des Servers"
```

Erwartet: `PulseAudio (on PipeWire 1.x.y)`.

---

## A) Jetzt (Stand 05.12.2026)

Der heutige Stand kann AirPlay-Lautsprecher **anzeigen** (`airplayctl status`) und eine **alte Einrichtung
entfernen** (`airplayctl uninstall`). Der neue Suchdienst, der die Lautsprecher als Ausgänge anlegt, kommt mit
Phase 1. PipeWire wird bei keinem dieser Schritte neu gestartet, Ton und Mikro laufen weiter.

### A1. Klonen, Altlasten entfernen, installieren

**1. Voraussetzungen** (Linux Mint 22 / Ubuntu 24.04; meist schon vorhanden):

```bash
sudo apt install git pipx python3-gi python3-yaml gir1.2-glib-2.0 avahi-daemon pulseaudio-utils pipewire-bin
```

**2. Klonen und in den Ordner wechseln:**

```bash
git clone https://github.com/dajuly20/pipewire-airplay-gui ~/git/pipewire-airplay-gui
cd ~/git/pipewire-airplay-gui
```

**3. Altlasten entfernen.** Hast du früher `setup-airplay.sh` oder eine eigene `raop-discover.conf` benutzt, räumt
das der Deinstaller ab. Er läuft direkt aus dem Ordner, ohne Installation. Erst ansehen, was passieren würde:

```bash
PYTHONPATH=src python3 -m pwairplay.cli uninstall
```

Erwartet: eine Liste mit `[würde] …`-Zeilen, es wird nichts geändert. Steht dort „nichts zu tun“, gibt es keine
Altlasten, weiter mit Schritt 4. Sonst ausführen:

```bash
PYTHONPATH=src python3 -m pwairplay.cli uninstall --yes
```

Vorher wird alles gesichert. Die Ausgabe nennt den Sicherungsordner und den Befehl zum Zurückholen
(`… uninstall --restore <sicherung> --yes`).

Gut zu wissen:
- Die alten AirPlay-Ausgänge verschwinden erst beim **nächsten Neustart des Rechners** (bei abgeschaltetem
  „Linger“ schon bei der nächsten Anmeldung). Bis dahin laufen sie weiter; das Programm startet PipeWire absichtlich
  nicht neu.
- Danach gibt es keine AirPlay-Ausgänge mehr, bis der neue Suchdienst (Phase 1) fertig ist, oder bis du mit
  `--restore` zurückgehst.
- Tote Einträge, die sich WirePlumber gemerkt hat, werden nur als „harmlos“ angezeigt und nicht verändert.
- Läuft gerade Ton über einen alten AirPlay-Ausgang, bricht der Deinstaller ab. Erst die Wiedergabe beenden.

**4. Installieren** (nur für deinen Benutzer, verknüpft mit dem geklonten Ordner):

```bash
pipx install --editable --system-site-packages .
```

`--system-site-packages` ist nötig, damit das Programm die Python-GObject-Bibliothek des Systems benutzt.
`--editable` heißt: Der Befehl läuft direkt aus dem geklonten Ordner.

**5. Ausprobieren:**

```bash
airplayctl --version          # airplayctl 0.1.0.dev0
airplayctl status             # alle AirPlay-Ziele, reparierte Adressen, Zustand
airplayctl status --json      # dasselbe maschinenlesbar
```

Meldet die Shell `command not found`: einmal `pipx ensurepath` ausführen und ein neues Terminal öffnen.

### A2. Aktualisieren und entfernen

```bash
git -C ~/git/pipewire-airplay-gui pull      # neue Version, wirkt sofort (wegen --editable)
pipx uninstall pipewire-airplay-gui         # Programm entfernen
```

### A3. Alte Übergangslösung (nur noch zum Nachlesen)

Bis zum 05.12.2026 liefen die Lautsprecher über `setup-airplay.sh` aus
`~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay` (nicht in diesem Repo). Diese Lösung nimmt je
Lautsprecher nur die zuerst gemeldete Adresse und verliert dadurch Music Assistant, sobald es sich mit einer
Docker-Adresse meldet. Sie wird von Schritt 3 entfernt und durch Phase 1 ersetzt.

---

## B) Wenn es fertig ist (geplant)

### B1. Paket installieren

Die Paketverwaltung zieht alle Abhängigkeiten (PipeWire-Module, Avahi, Python-GObject, Tray-Bibliothek) selbst nach.

| System | Befehl (geplant) |
|---|---|
| Linux Mint, Ubuntu, Debian | `sudo add-apt-repository ppa:dajuly20/pipewire-airplay-gui && sudo apt install pipewire-airplay-gui` |
| Arch, Manjaro, EndeavourOS | aus dem AUR: `pipewire-airplay-gui` |
| Fedora | `sudo dnf copr enable dajuly20/pipewire-airplay-gui && sudo dnf install pipewire-airplay-gui` |
| alle mit Flatpak | Flathub: `io.github.dajuly20.PipewireAirplayGui` (Store-Variante) |
| Ubuntu u. a. mit Snap | Snap Store (Store-Variante) |
| alle anderen | `pipx install --system-site-packages pipewire-airplay-gui` |

Die Store-Varianten (Flatpak, Snap) können AirPlay genauso, aber die Reparieren-Knöpfe für andere Programme
fehlen dort, weil die Sandbox das nicht erlaubt.

### B2. Einrichten

Mit einem Distributionspaket startet alles von selbst bei der nächsten Anmeldung. Sonst, oder zum Prüfen:

```bash
airplayctl check      # prüft alles, ändert nichts (PipeWire, Avahi, Module, Firewall, alte Einrichtung)
airplayctl install    # richtet Suchdienst und Tray ein, schaltet eine alte Einrichtung ab
```

`airplayctl install` startet PipeWire nicht neu. Danach **läuft alles sofort** (Suchdienst und Tray, ohne Ab- und Anmelden) und startet bei jeder Anmeldung von selbst. Nur wenn noch eine alte Einrichtung im Haupt-PipeWire aktiv ist,
fragt es einmal, ob es jetzt neu starten soll oder ob das bei der nächsten Anmeldung passieren soll.

### B3. Benutzen

- **Cinnamon:** Symbol in der Leiste anklicken → kleines Fenster mit „Jetzt läuft“, ⏸, Trennen, Lautstärke und
  der Liste der Lautsprecher.
- **KDE, XFCE, MATE, Budgie, GNOME (mit AppIndicator-Erweiterung):** Symbol anklicken → Menü mit ⏸ Pause,
  ⏏ Trennen und den Lautsprechern. Lautstärke im Fenster oder per Mausrad.
- Ein gewählter Lautsprecher wird Standardausgang. Neue Lautsprecher starten mit 30 % Lautstärke, mehr als 100 %
  gibt es nicht.

### B4. Entfernen

```bash
airplayctl uninstall --yes      # eigene Dateien entfernen (mit Sicherung)
sudo apt remove pipewire-airplay-gui   # bzw. das Gegenstück deiner Paketverwaltung
```

PipeWire selbst und andere Audio-Einstellungen bleiben unangetastet.

---

Nur AirPlay 1 (RAOP) wird unterstützt, kein AirPlay 2. Mehrere Räume synchron gehen über Gruppen in einem
Empfänger wie Music Assistant, nicht über dieses Programm.
