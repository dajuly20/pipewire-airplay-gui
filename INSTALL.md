# Installation – PipeWire AirPlay GUI (RAOP)

Es gibt zwei Stände:

- **[A] Jetzt:** klonen, `make install` (prüft, entfernt Altlasten, installiert). Kann bisher anzeigen und
  Altlasten entfernen.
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

### A1. Klonen und `make install`

**1. Voraussetzungen** (Linux Mint 22 / Ubuntu 24.04; meist schon vorhanden):

```bash
sudo apt install git make pipx python3-gi python3-yaml gir1.2-glib-2.0 avahi-daemon pulseaudio-utils pipewire-bin libpipewire-0.3-modules
```

**2. Klonen und in den Ordner wechseln:**

```bash
git clone https://github.com/dajuly20/pipewire-airplay-gui ~/git/pipewire-airplay-gui
cd ~/git/pipewire-airplay-gui
```

**3. Installieren – ein Befehl:**

```bash
make install
```

`make install` macht nacheinander:
1. **Prüfen** (`make check`): PipeWire läuft, AirPlay-Modul, Avahi, `pactl`, `pw-dump`, `pipx`, Python-Pakete.
   Fehlt etwas, bricht es ab und zeigt den passenden `apt`-Befehl.
2. **Altlasten entfernen:** eine alte Einrichtung aus `setup-airplay.sh` (`raop-discover.conf`, alter
   Music-Assistant-Dienst) wird gesichert und entfernt. Nichts da → nichts passiert. Die alten Ausgänge verschwinden
   erst beim nächsten Neustart des Rechners, PipeWire wird **nicht** neu gestartet.
3. **Installieren** mit pipx, nur für deinen Benutzer, verknüpft mit dem geklonten Ordner.
4. **Einrichten und starten** (`airplayctl install`): kommt mit Phase 1/2; bis dahin meldet `make install`, dass
   nur die Kommandozeile installiert ist.

**4. Ausprobieren:**

```bash
airplayctl --version
airplayctl status
```

Erwartet: `airplayctl 0.1.0.dev0`, danach eine Liste der AirPlay-Lautsprecher im Netz mit Adresse und Zustand.
Meldet die Shell `command not found`, fehlt `~/.local/bin` im Pfad: einmal `pipx ensurepath` ausführen und ein
neues Terminal öffnen.

**Aktualisieren:**

```bash
git -C ~/git/pipewire-airplay-gui pull
```

Wegen der Verknüpfung (pipx `--editable`) ist danach sofort die neue Version aktiv, ohne Neuinstallation.

**Entfernen – ein Befehl:**

```bash
make uninstall
```

Entfernt die Einrichtung (mit Sicherung, ohne PipeWire-Neustart) und danach das Programm. Zurückholen geht mit
dem Befehl, den die Ausgabe nennt (`airplayctl uninstall --restore <sicherung> --yes`).

**Weitere Ziele:** `make check` (nur prüfen), `make status` (Lautsprecher anzeigen), `make test` (Tests, braucht
pytest), `make help`.

<details><summary>Ohne make (einzelne Schritte)</summary>

```bash
PYTHONPATH=src python3 -m pwairplay.cli uninstall          # Probelauf: zeigt nur, was entfernt würde
PYTHONPATH=src python3 -m pwairplay.cli uninstall --yes    # Altlasten entfernen
pipx install --editable --system-site-packages .
```

</details>

### A2. Aktualisieren und entfernen

```bash
git -C ~/git/pipewire-airplay-gui pull      # neue Version, wirkt sofort
cd ~/git/pipewire-airplay-gui && make uninstall   # Einrichtung + Programm entfernen
```

### A3. Alte Übergangslösung (nur noch zum Nachlesen)

Bis zum 05.12.2026 liefen die Lautsprecher über `setup-airplay.sh` aus
`~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay` (nicht in diesem Repo). Diese Lösung nimmt je
Lautsprecher nur die zuerst gemeldete Adresse und verliert dadurch Music Assistant, sobald es sich mit einer
Docker-Adresse meldet. `make install` entfernt sie automatisch; Phase 1 ersetzt sie.

---

## B) Wenn es fertig ist (geplant – diese Befehle gibt es noch nicht)

> **Noch nicht verfügbar.** `airplayctl check` und `airplayctl install` kommen mit Phase 1/2. Heute gibt es nur
> `airplayctl status` und `airplayctl uninstall` – und `make install` / `make uninstall` (siehe Teil A).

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
