# Installation – PipeWire AirPlay GUI (RAOP)

Es gibt zwei Stände:

- **[A] Jetzt:** die bewährte Übergangslösung `setup-airplay.sh` (spielt) und der Entwicklungsstand von
  `airplayctl` (kann bisher nur anzeigen).
- **[B] Wenn es fertig ist:** ein normales Paket plus `airplayctl install`, Tray und Fenster.

Voraussetzung in beiden Fällen: Linux mit **PipeWire ab 1.0** und **Avahi**. Prüfen:

```bash
pactl info | grep -i "server name\|Name des Servers"
```

Erwartet: `PulseAudio (on PipeWire 1.x.y)`.

---

## A) Jetzt (Stand 05.12.2026)

### A1. Übergangslösung: AirPlay-Lautsprecher als Ausgänge (funktioniert, Hörtest ok)

Das Skript liegt eine Ebene höher im Projektordner. Es legt eine Einstellungsdatei für PipeWire an, die alle
AirPlay-Geräte im Netz als Ausgänge anbietet und kaputte Docker-Adressen herausfiltert.

```bash
cd ~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay
./setup-airplay.sh --check     # nur prüfen, ändert nichts
./setup-airplay.sh             # einrichten, fragt vor dem PipeWire-Neustart
```

**Nach dem PipeWire-Neustart:** Chrome und die Claude-App neu starten (sie verlieren sonst den Ton). Bleibt
das USB-Mikrofon stumm: in pavucontrol unter *Konfiguration* das Profil auf „Aus“ und zurück stellen.

Danach im Sound-Menü den Lautsprecher wählen. „… | Music Assistant“ geht über Music Assistant, Einträge ohne
Zusatz gehen direkt zum Gerät.

### A2. Entwicklungsstand von `airplayctl` (nur anzeigen, ändert nichts)

Für Tests und zum Mitverfolgen. Installiert nur für deinen Benutzer, nichts systemweit:

```bash
pipx install --editable --system-site-packages \
  ~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay/pipewire-airplay-gui
```

`--system-site-packages` ist nötig, damit `airplayctl` die Python-GObject-Bibliothek des Systems benutzt.
`--editable` heißt: Änderungen im Code wirken sofort, ohne Neuinstallation.

```bash
airplayctl --version          # airplayctl 0.1.0.dev0
airplayctl status             # alle AirPlay-Ziele, reparierte Adressen, Zustand
airplayctl status --json      # dasselbe maschinenlesbar
```

Fehlt `pipx`: `sudo apt install pipx` (Mint/Ubuntu/Debian). Wieder entfernen:

```bash
pipx uninstall pipewire-airplay-gui
```

### A3. Alte Einrichtung entfernen (`airplayctl uninstall`, in Arbeit)

Wird gerade gebaut (Sprint 1, S1-9). Geplante Bedienung:

```bash
airplayctl uninstall                          # Probelauf: zeigt nur, was entfernt würde
airplayctl uninstall --yes --restart-pipewire # entfernt alles, sichert vorher, startet PipeWire neu
airplayctl uninstall --restore <sicherung>    # alles wieder zurück
```

Entfernt wird, was `setup-airplay.sh` angelegt hat (`raop-discover.conf`, den alten Music-Assistant-Dienst samt
Konfiguration) und tote AirPlay-Einträge, die sich WirePlumber gemerkt hat. Jede Datei wird vorher unter
`~/.local/state/pipewire-airplay-gui/backup/<Zeitpunkt>/` gesichert.

**Achtung:** Danach gibt es keine AirPlay-Ausgänge mehr, bis der neue Suchdienst (Phase 1) fertig ist,
oder bis du mit `--restore` zurückgehst.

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

`airplayctl install` startet PipeWire nicht neu. Nur wenn noch eine alte Einrichtung im Haupt-PipeWire aktiv ist,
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
