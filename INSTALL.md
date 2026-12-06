# Installation – PipeWire AirPlay GUI (RAOP)

Es gibt zwei Stände:

- **[A] Jetzt:** klonen, `make install` (prüft, entfernt Altlasten, installiert, richtet den Suchdienst ein und
  startet ihn). Die AirPlay-Lautsprecher erscheinen als Ausgänge; Bedienung über `airplayctl`.
- **[B] Wenn es fertig ist:** zusätzlich Tray und Fenster sowie normale Pakete (PPA, AUR, COPR, Flathub, Snap).

Voraussetzung in beiden Fällen: Linux mit **PipeWire ab 1.0** und **Avahi**. Prüfen:

```bash
pactl info | grep -i "server name\|Name des Servers"
```

Erwartet: `PulseAudio (on PipeWire 1.x.y)`.

---

## A) Jetzt (Stand 05.12.2026)

Der heutige Stand richtet den eigenen **Suchdienst** ein und startet ihn sofort: Die AirPlay-Lautsprecher erscheinen
als Ausgänge (Namen `airplay.<id>`, kaputte Adressen repariert, Start mit 30 % Lautstärke). Er startet danach bei
jeder Anmeldung von selbst. Dazu gibt es `airplayctl check`, `status`, `apply`, `install`, `uninstall`, `hide` und `show`.
Dazu kommt ein erster **Tray** (`pipewire-airplay-gui`, Probestand): Menü mit „Jetzt läuft“, Pause/Abspielen,
Trennen, Ausgang wählen, Neu einlesen, Fenster öffnen (alle Ziele mit Diagnose, ★ = angezeigt); auf Cinnamon Linksklick = kleines Popup mit Lautstärke, Mausrad =
Lautstärke (höchstens 100 %). `airplayctl install --yes` legt den Autostart an und startet den Tray sofort, wenn eine
grafische Sitzung da ist. PipeWire wird bei keinem dieser Schritte neu gestartet, Ton
und Mikro laufen weiter.
Ein Hörtest über den neuen Suchdienst steht noch aus.

### A1. Klonen und `make install`

**1. Voraussetzungen** (Linux Mint 22 / Ubuntu 24.04; meist schon vorhanden):

```bash
sudo apt install git make pipx python3-gi python3-yaml gir1.2-glib-2.0 gir1.2-gtk-3.0 gir1.2-xapp-1.0 gir1.2-ayatanaappindicator3-0.1 avahi-daemon pulseaudio-utils pipewire-bin libpipewire-0.3-modules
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
1. **Prüfen** (`make check`, ruft auch `airplayctl check` auf): PipeWire läuft, AirPlay-Module, Avahi, `pactl`,
   `pw-dump`, `wpctl`, `pipx`, Python-Pakete, systemd-Benutzerinstanz, Firewall. Fehlt etwas, bricht es ab und
   zeigt den passenden `apt`-Befehl.
2. **Installieren** mit pipx, nur für deinen Benutzer, verknüpft mit dem geklonten Ordner.
3. **Altlasten entfernen, einrichten und starten** (`airplayctl install --yes`): eine alte Einrichtung aus
   `setup-airplay.sh` (`raop-discover.conf`, alter Music-Assistant-Dienst) wird gesichert und entfernt; nichts da →
   nichts passiert. Dann wird der eigene Suchdienst `pipewire-airplay-gui-discover.service` (nur für deinen
   Benutzer) angelegt, eingeschaltet und über `airplayctl apply` gestartet. Neue Ausgänge starten mit 30 %.
   PipeWire wird **nicht** neu gestartet; alte Ausgänge bleiben bis zum nächsten Rechnerstart (siehe A2).
   Ein erneutes `make install` ist harmlos: der laufende eigene Dienst bleibt, nur Änderungen werden übernommen.

**4. Ausprobieren:**

```bash
airplayctl --version
airplayctl status
```

Erwartet: `airplayctl 0.1.0.dev0`, danach eine Liste der AirPlay-Lautsprecher im Netz mit Adresse, Zustand und
Ausgang, unten `Suchdienst: läuft, PID …, Config aktuell`. Die Lautsprecher stehen auch in den Toneinstellungen des
Desktops als Ausgänge. Meldet die Shell `command not found`, fehlt `~/.local/bin` im Pfad: einmal `pipx ensurepath` ausführen und ein
neues Terminal öffnen.

**Aktualisieren:**

```bash
git -C ~/git/pipewire-airplay-gui pull
```

Wegen der Verknüpfung (pipx `--editable`) ist danach sofort die neue Version aktiv, ohne Neuinstallation. Zeigt
`airplayctl status` danach `Config veraltet (airplayctl apply)`, einmal `airplayctl apply --yes` ausführen.

**Entfernen – ein Befehl:**

```bash
make uninstall
```

Beendet den Tray, entfernt **alle AirPlay-Ausgänge** (auch anders eingerichtete: AirPlay-Module im Haupt-PipeWire
und in pipewire-pulse werden entladen, ohne PipeWire-Neustart), die Einrichtung (mit Sicherung) und danach das
Programm. Lässt PipeWire das Entladen eines Moduls nicht zu (PipeWire 1.0: Rechte `r--m-`), werden seine Ausgänge
entfernt und das Modul selbst verschwindet erst beim nächsten Start (die Ausgabe sagt das als „[nicht möglich]“).
Systemweite Configs in `/etc` oder `/usr/share` werden nur gemeldet (mit `sudo` selbst entfernen). Läuft gerade Ton
über einen AirPlay-Ausgang, bricht es ab; dann `make uninstall FORCE=1`.
Zurückholen geht mit dem Befehl, den die Ausgabe nennt (`airplayctl uninstall --restore <sicherung> --yes`); das holt
nur Dateien zurück, die Module kommen mit dem nächsten Start bzw. `airplayctl install`.

**Weitere Ziele:** `make check` (nur prüfen), `make status` (Lautsprecher anzeigen), `make test` (Tests, braucht
pytest), `make help`.

<details><summary>Ohne make (einzelne Schritte)</summary>

```bash
PYTHONPATH=src python3 -m pwairplay.cli check              # nur prüfen
PYTHONPATH=src python3 -m pwairplay.cli uninstall --yes    # Altlasten entfernen (ohne --yes: Probelauf)
pipx install --editable --system-site-packages .
airplayctl install                                         # Probelauf: zeigt, was eingerichtet würde
airplayctl install --yes                                   # einrichten und starten
```

</details>

### A2. Übergang bis zum nächsten Rechnerstart

War vorher die alte Lösung aus `setup-airplay.sh` aktiv, läuft deren Suche im Haupt-PipeWire weiter, bis der
Rechner neu startet (PipeWire wird absichtlich nicht neu gestartet). Bis dahin legt der neue Suchdienst nur die
Lautsprecher an, die die alte Suche nicht schon anbietet, zum Beispiel die von Music Assistant. So gibt es keinen
Lautsprecher doppelt. `airplayctl apply` zeigt das so:

```
  Übergang: raop-discover läuft noch im Haupt-PipeWire. Ziele, die es bedient, bekommen keine eigene Regel (keine Duplikate); …
  eigener Ausgang airplay.onkyo-tx-nr575e-e6c195-music-assistant: Onkyo TX-NR575E E6C195 | Music Assistant → 192.168.188.197 (…)
  kein eigener Ausgang: Küche (bedient das alte Modul im Haupt-PipeWire)
```

Nach dem nächsten Rechnerstart ist die alte Suche weg, und der neue Suchdienst legt alle Lautsprecher an
(Namen `airplay.<id>`).

### A3. Befehle im Überblick

| Befehl | Was es tut | Ändert etwas? |
|---|---|---|
| `airplayctl check [--json]` | Voraussetzungen, Suchdienst, alte Einrichtung, Firewall prüfen | nein |
| `airplayctl status [--json]` | Lautsprecher, Adressen, Ausgänge, Programme, Suchdienst anzeigen | nein |
| `airplayctl install [--yes] [--force]` | einrichten und starten | nur mit `--yes` |
| `airplayctl apply [--yes] [--force] [--quiet] [--json]` | Regeln neu erzeugen, nur den eigenen Suchdienst neu starten | nur mit `--yes` |
| `airplayctl uninstall [--yes] [--force] [--restore …] [--json]` | Einrichtung entfernen bzw. zurückholen | nur mit `--yes` |
| `airplayctl hide <id>… \| --direct [--yes] [--no-apply] [--force] [--json]` | Ziele ausblenden (kein Ausgang); `--direct` = nur Ziele über Music Assistant behalten | nur mit `--yes` |
| `airplayctl show <id>… \| --all [--yes] [--no-apply] [--force] [--json]` | ausgeblendete Ziele wieder einblenden | nur mit `--yes` |

Lautsprecher ausblenden (kein Ausgang, z. B. nur noch die Wege über Music Assistant): `airplayctl hide --direct --yes`,
rückgängig mit `airplayctl show --all --yes`; gespeichert in `~/.config/pipewire-airplay-gui/settings.yaml`.
Ausblenden wirkt sofort ohne Neustart des Suchdienstes (nur die betroffenen Ausgänge verschwinden); Einblenden startet
den Suchdienst neu und wartet, solange irgendwo hörbarer Ton über AirPlay läuft (`--force` startet trotzdem).

Ohne `--yes` ist jeder ändernde Befehl ein Probelauf. `--force` heißt: auch dann, wenn gerade Ton über einen
betroffenen AirPlay-Ausgang läuft (der bricht dann kurz ab). Ausführlich mit Beispielausgaben: [README.md](README.md).

### A4. Aktualisieren und entfernen

```bash
git -C ~/git/pipewire-airplay-gui pull      # neue Version, wirkt sofort
airplayctl apply --yes                      # nur nötig, wenn status „Config veraltet“ meldet
cd ~/git/pipewire-airplay-gui && make uninstall   # Einrichtung + Programm entfernen
```

### A5. Alte Übergangslösung (nur noch zum Nachlesen)

Bis zum 05.12.2026 liefen die Lautsprecher über `setup-airplay.sh` aus
`~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay` (nicht in diesem Repo). Diese Lösung nimmt je
Lautsprecher nur die zuerst gemeldete Adresse und verliert dadurch Music Assistant, sobald es sich mit einer
Docker-Adresse meldet. `make install` entfernt sie automatisch, der neue Suchdienst ersetzt sie.

---

## B) Wenn es fertig ist (geplant)

> **Noch nicht verfügbar:** die Pakete unten (Phase 3–4). `airplayctl check`, `install`, `apply`, `status`,
> `uninstall`, `hide`/`show` und ein erster Tray mit Fenster gibt es schon (siehe Teil A); `install` richtet
> Suchdienst und Tray-Autostart ein, installiert aber keine fehlenden Systempakete.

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
airplayctl check          # prüft alles, ändert nichts (PipeWire, Avahi, Module, Firewall, alte Einrichtung)
airplayctl install --yes  # richtet Suchdienst und Tray-Autostart ein, startet beides, entfernt eine alte Einrichtung
```

`airplayctl install` startet PipeWire nicht neu. Danach **läuft alles sofort** (Suchdienst und Tray, ohne Ab- und
Anmelden) und startet bei jeder Anmeldung von selbst. Ist noch eine alte Einrichtung im
Haupt-PipeWire aktiv, gilt bis zum nächsten Rechnerstart der Übergang aus A2.

### B3. Benutzen

- **Cinnamon:** Symbol in der Leiste anklicken → kleines Fenster mit „Jetzt läuft“, ⏸, Trennen, Lautstärke und
  der Liste der Lautsprecher.
- **KDE, XFCE, MATE, Budgie, GNOME (mit AppIndicator-Erweiterung):** Symbol anklicken → Menü mit ⏸ Pause,
  ⏏ Trennen und den Lautsprechern. Lautstärke im Fenster oder per Mausrad.
- Ein gewählter Lautsprecher wird Standardausgang. Neue Lautsprecher starten mit 30 % Lautstärke, mehr als 100 %
  gibt es nicht.

### B4. Entfernen

```bash
airplayctl uninstall --yes      # Tray beenden, AirPlay-Module entladen, Dateien entfernen (mit Sicherung)
sudo apt remove pipewire-airplay-gui   # bzw. das Gegenstück deiner Paketverwaltung
```

PipeWire wird nicht neu gestartet; andere Audio-Einstellungen bleiben unangetastet.

---

Nur AirPlay 1 (RAOP) wird unterstützt, kein AirPlay 2. Mehrere Räume synchron gehen über Gruppen in einem
Empfänger wie Music Assistant, nicht über dieses Programm.
