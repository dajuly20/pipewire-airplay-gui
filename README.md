# PipeWire AirPlay GUI (RAOP) – `pipewire-airplay-gui`

> **Jetzt installieren:** klonen, dann `make install` – siehe [Jetzt installieren](#jetzt-installieren-entwicklungsstand) · Ausführlich, auch für später: [INSTALL.md](INSTALL.md).

> **Stand: Entwicklungsversion 0.1.0.dev0.** Heute gibt es `airplayctl status` und `airplayctl uninstall`.
> Alles Weitere in dieser README (Tray, Pakete, `install`) ist geplant und kann sich bis zur ersten Version ändern.

pipewire-airplay-gui macht AirPlay-Lautsprecher im Netz unter Linux zu ganz normalen Ausgängen, die man wie den
eingebauten Lautsprecher auswählen kann. Dazu gehören ein Symbol im Tray (`pipewire-airplay-gui`) und ein Befehl für
das Terminal (`airplayctl`).

## Was es kann
- AirPlay-Lautsprecher im Netz selbst finden und als Ausgänge anbieten.
- Kaputte Adressen selbst reparieren. Manche Geräte melden sich mit einer Adresse, die vom Rechner aus nicht
  erreichbar ist. pipewire-airplay-gui fragt dann den Rechnernamen im Netz ab und nimmt die richtige Adresse.
- Zeigen, welches Programm gerade auf welchen Lautsprecher spielt, und es umstellen.
- Play/Pause, Trennen und Lautstärke direkt im Tray.
- Typische Pannen („kein Ton“) mit einem Knopf beheben.
- Eigene Ziele von Hand eintragen, Geräte ausblenden oder umbenennen.

## Was es nicht kann
- **Nur AirPlay 1.** AirPlay 1 heißt technisch auch RAOP. PipeWire kann nur das senden. Das reicht für
  shairport-sync, Music Assistant, die meisten AV-Receiver und alles, was „AirPlay“ ohne „2“ kann.
  Geräte, die nur AirPlay 2 verstehen, gehen nicht.
- **Kein Multiroom-Sync.** Mehrere Lautsprecher gleichzeitig laufen nicht synchron.
- **Keine Musikbibliothek.** pipewire-airplay-gui spielt selbst nichts ab. Es leitet den Ton anderer Programme weiter.
- **Keine Fernbedienung für Music Assistant** oder andere Dienste. Die sind für pipewire-airplay-gui nur Ziele wie
  jeder andere Lautsprecher.
- **Store-Variante (Flatpak, Snap) ohne Reparieren fremder Apps.** In der Sandbox darf pipewire-airplay-gui andere
  Programme nicht anfassen. Statt des Knopfs „Reparieren“ zeigt es dort den Befehl zum Kopieren.

## Voraussetzungen
- Linux mit **PipeWire** (Standard bei fast allen aktuellen Distributionen).
- **Avahi** (findet Geräte im Netz).
- Ein Desktop, der Tray-Symbole zeigt:
  - Cinnamon, KDE Plasma, XFCE, MATE, Budgie: geht direkt.
  - GNOME: nur mit der Erweiterung „AppIndicator and KStatusNotifierItem Support“.
- Rechner und Lautsprecher im selben Netz.

Ob alles da ist, prüft `airplayctl install` selbst (siehe unten). Ohne Oberfläche läuft `airplayctl` auch
allein, zum Beispiel per SSH.

## Jetzt installieren (Entwicklungsstand)

So installierst du den heutigen Stand. Er kann bisher **anzeigen** (`airplayctl status`) und die alte Einrichtung
aus `setup-airplay.sh` **entfernen** (`airplayctl uninstall`). Tray, Fenster und der neue Suchdienst fehlen noch.
Es wird nur für deinen Benutzer installiert, nichts systemweit, und PipeWire wird nie neu gestartet.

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

Getestet am 05.12.2026 auf Linux Mint 22.3 mit PipeWire 1.0.5.

## Installation

> **Noch nicht verfügbar.** Die folgenden Wege sind geplant. Die Befehle zeigen, wie es aussehen soll.

### pipx (alle Distributionen)
Noch nicht verfügbar. Geplant:

```bash
pipx install --system-site-packages pipewire-airplay-gui
airplayctl install
```

Danach richtet `airplayctl install` alles ein und installiert fehlende Systempakete nach Rückfrage.

### .deb (Ubuntu, Linux Mint, Debian)
Noch nicht verfügbar. Geplant zuerst als Download aus den GitHub-Releases, später über ein PPA:

```bash
sudo apt install ./pipewire-airplay-gui_<version>_all.deb
```

Später mit PPA (erscheint dann auch in der Mint-Anwendungsverwaltung):

```bash
sudo add-apt-repository ppa:<name>/pipewire-airplay-gui
sudo apt install pipewire-airplay-gui
```

### AUR (Arch, Manjaro, EndeavourOS)
Noch nicht verfügbar. Geplant:

```bash
yay -S pipewire-airplay-gui
```

### Fedora (COPR)
Noch nicht verfügbar. Geplant:

```bash
sudo dnf copr enable <name>/pipewire-airplay-gui
sudo dnf install pipewire-airplay-gui
```

### Flatpak (Flathub, Store-Variante)
Noch nicht verfügbar. Geplant:

```bash
flatpak install flathub <app-id>
```

Store-Variante: AirPlay-Ausgänge gibt es nur, solange pipewire-airplay-gui läuft (startet per Autostart mit).
Fremde Apps kann es nicht reparieren.

### Snap (Snap Store, Store-Variante)
Noch nicht verfügbar. Geplant nach Flathub:

```bash
sudo snap install pipewire-airplay-gui
```

Es gelten dieselben Grenzen wie bei Flatpak.

### Einrichten mit `airplayctl install`
Bei .deb, AUR und COPR zieht der Paketmanager die Abhängigkeiten selbst. Bei pipx erledigt das
`airplayctl install`. Man kann es beliebig oft ausführen, es schadet nicht.

```bash
airplayctl install
```

Was es tut:
1. **Prüfen:** Erkennt die Distribution und schaut nach, ob PipeWire, die AirPlay-Module von PipeWire, Avahi und
   die Tray-Bibliotheken da sind.
2. **Fehlendes installieren:** Zeigt die passende Paketliste. Erst nach deiner Bestätigung installiert es, mit
   grafischer Passwortabfrage. Ohne Oberfläche gibt es den Befehl zum Kopieren aus.
3. **Eigene Dateien anlegen:** einen kleinen Hintergrunddienst für AirPlay und den Autostart für das Tray-Symbol.
   Bestehende Einstellungen werden nie überschrieben.
4. **Alte Einrichtung abschalten:** Findet es eine frühere Bastellösung (etwa `raop-discover.conf`), bietet es an,
   sie abzuschalten. Gelöscht wird nichts. So entstehen keine doppelten Ausgänge.
5. **Ergebnis zeigen:** Prüft, ob der Dienst läuft und die Lautsprecher erscheinen, und fasst alles zusammen.

**PipeWire wird dabei nie neu gestartet.** Laufende Programme wie Browser, Videocalls und Mikrofon bleiben
ungestört.

### Entfernen mit `airplayctl uninstall`

Entfernt die alte Einrichtung aus `setup-airplay.sh` (`raop-discover.conf`, `raop-music-assistant.service`,
`raop-music-assistant.conf`) und die eigenen Dateien (Suchdienst, Autostart, erzeugte Discover-Config). Dateien
gleichen Namens mit fremdem Inhalt bleiben stehen. Die eigene `config.yaml` bleibt ebenfalls.

```bash
airplayctl uninstall                                   # Probelauf: zeigt alles, ändert nichts
airplayctl uninstall --yes                             # ausführen (nie ein PipeWire-Neustart)
airplayctl uninstall --yes --force                     # auch wenn über den alten Dienst gerade Ton läuft
airplayctl uninstall --restore ~/.local/state/pipewire-airplay-gui/backup/<zeit> --yes
```

- Vor jeder Änderung wird gesichert: `~/.local/state/pipewire-airplay-gui/backup/<zeitstempel>/` mit
  `manifest.json` (Pfad, sha256, Art der Änderung, Unit-Zustand vorher). `--restore` schreibt genau das bitgenau
  zurück und schaltet Units wieder ein, die vorher eingeschaltet waren.
- PipeWire, pipewire-pulse und WirePlumber werden nie neu gestartet (ADR-0005, Ton und Mikro bleiben
  ungestört). raop-discover im Haupt-PipeWire läuft deshalb bis zum nächsten Neustart des Rechners weiter (mit
  Linger; ohne Linger bis zur nächsten Anmeldung). Die Option `--restart-pipewire` gibt es nicht mehr.
- Tote RAOP-Einträge von WirePlumber (`default-nodes`, `restore-stream`) werden nur angezeigt, nie geändert; sie
  sind harmlos. Alte Sicherungen mit WirePlumber-Dateien: diese Einträge überspringt `--restore`.
- Läuft gerade Ton über den alten Dienst, bricht `--yes` ohne `--force` ab, bevor sich etwas ändert.
- `--json` liefert einen Bericht mit stabilen Feldern (beschrieben in `pwairplay/services/uninstall.py`).

## Bedienung

> **Geplant.** Tray und Befehle gibt es noch nicht.

### Tray
- **Symbol:** grau = nichts aktiv, türkis = es spielt auf einen Lautsprecher, orange = ein Ziel ist nicht
  erreichbar.
- **Ziel wählen:** Symbol anklicken, Lautsprecher aus der Liste wählen. Der Ton geht ab sofort dorthin.
- **Play/Pause:** pausiert das Programm, das gerade auf diesen Lautsprecher spielt. Ist nicht eindeutig, welches
  Programm das ist (zum Beispiel zwei Browser-Tabs), ist der Knopf ausgegraut.
- **Trennen:** beendet die Verbindung zum Lautsprecher sicher. Der Ton springt dabei nicht laut auf den Laptop.
  Mittelklick auf das Symbol trennt ebenfalls.
- **Lautstärke:** Regler im Menü oder Mausrad über dem Symbol (wo der Desktop das kann).
- **Fenster öffnen:** zeigt Ziele, Programme, Regeln und eine Diagnose.

Verschwindet ein Lautsprecher, während er spielt, pausiert pipewire-airplay-gui die Wiedergabe. Der Ton kommt dann
nicht plötzlich aus dem Laptop.

### Kommandozeile
Zustand aller Ziele anzeigen:

```bash
airplayctl status
```

Erwartete Ausgabe (Beispiel):

```
Ziel                       Adresse            Zustand
Onkyo TX-NR575E            192.168.1.73       bereit
Küche                      192.168.1.77       streamt   (Firefox)
Wohnzimmer (Weiterleitung) 192.168.1.78       bereit    Adresse repariert
Testbox                    192.168.1.99       nicht erreichbar
```

Dasselbe maschinenlesbar, etwa für Skripte oder Panels:

```bash
airplayctl status --json
```

Erwartete Ausgabe (Ausschnitt, Beispiel):

```json
{
  "targets": [
    {
      "id": "onkyo-tx-nr575e.local:5000",
      "name": "Onkyo TX-NR575E",
      "address": "192.168.1.73",
      "label": "bereit"
    }
  ]
}
```

Geänderte Einstellungen übernehmen. Startet nur den eigenen AirPlay-Dienst neu, nie PipeWire. Klappt es nicht,
kehrt es zur alten Einstellung zurück:

```bash
airplayctl apply
```

Einrichten bzw. wieder entfernen:

```bash
airplayctl install
airplayctl uninstall
```

`uninstall` entfernt nur, was pipewire-airplay-gui selbst angelegt hat. Systempakete und eigene Einstellungen in
`~/.config/pipewire-airplay-gui/` bleiben.

## Wenn es hakt

### Ein Lautsprecher erscheint, aber es kommt nichts an
Meist hat sich das Gerät mit einer unbrauchbaren Adresse gemeldet. Das passiert zum Beispiel bei Music Assistant
in Home Assistant (meldet eine interne Docker-Adresse) oder bei Geräten, die nur eine IPv6-Adresse wie
`fe80::…` schicken. pipewire-airplay-gui erkennt das und **repariert die Adresse automatisch** über den Rechnernamen
des Geräts. In der Liste steht dann „Adresse repariert“.

Findet es keine passende Adresse, steht dort „nicht erreichbar“. Dann im Fenster unter **Regeln** auf
„Adresse von Hand eintragen“ gehen. Die Adresse steht meist in der App oder im Router.

### Kein Ton mehr nach einem PipeWire-Neustart
pipewire-airplay-gui startet PipeWire nie neu. Hat ein anderes Programm oder ein Update das getan, verbinden sich manche
Programme nicht neu, vor allem Chrome und Electron-Apps. Sie haben dann auf keinem Ausgang Ton.

Lösung: das betroffene Programm neu starten. Geplant ist außerdem der Knopf **„Kein Ton? Reparieren“**, der nur
den Audio-Teil des betroffenen Programms neu startet (nicht in der Store-Variante).

### Das Mikrofon ist nach einem PipeWire-Neustart stumm
Manche USB-Mikrofone liefern danach nichts mehr, obwohl sie aktiv und nicht stummgeschaltet sind. Lösung: das
Profil der Karte einmal aus- und wieder einschalten. Am einfachsten in `pavucontrol`, Reiter *Konfiguration*:
Profil auf „Aus“ und dann zurück.

Im Terminal geht es so. Zuerst den Namen der Karte suchen:

```bash
pactl list cards short
```

Erwartete Ausgabe (Beispiel):

```
52  alsa_card.usb-Mein_Mikrofon-00  alsa
```

Dann aus- und wieder einschalten (das zweite Profil ist das, was vorher aktiv war):

```bash
pactl set-card-profile alsa_card.usb-Mein_Mikrofon-00 off
pactl set-card-profile alsa_card.usb-Mein_Mikrofon-00 output:analog-stereo+input:mono-fallback
```

### Ton stottert oder bricht ab (Firewall)
Der Lautsprecher schickt Zeitsignale per UDP an den Rechner zurück. Eine Firewall wie UFW kann diese verwerfen.
Dann UDP aus dem eigenen Heimnetz erlauben, zum Beispiel:

```bash
sudo ufw allow from 192.168.1.0/24 proto udp
```

Erwartete Ausgabe:

```
Rule added
```

`192.168.1.0/24` durch das eigene Netz ersetzen.

### Der Ton kommt etwa 2 Sekunden zu spät
Das ist bei AirPlay normal. Für Musik spielt es keine Rolle. Videos sind dadurch nicht lippensynchron.

## Wie es funktioniert
pipewire-airplay-gui startet einen **eigenen kleinen PipeWire-Prozess** nur für AirPlay. Dieser sucht die Lautsprecher im
Netz und legt sie als Ausgänge im normalen Audiosystem an. Muss etwas neu geladen werden, startet nur dieser
Prozess neu. Das Haupt-PipeWire mit Browser, Videocall und Mikrofon bleibt unberührt. Meldet sich ein Gerät mit
einer Adresse, die nicht im eigenen Netz liegt, fragt pipewire-airplay-gui den **Rechnernamen** des Geräts per mDNS ab und
nimmt die erste Adresse, die wirklich erreichbar ist. Tray und `airplayctl` nutzen dafür dieselbe Bibliothek und
zeigen deshalb immer denselben Zustand.

## Lizenz
Noch offen.

---

**Hinweis für Maintainer:** `pipewire-airplay-gui` und `airplayctl` sind Arbeitstitel. „AirPlay“ ist eine Marke von
Apple. Vor einer Veröffentlichung in Paketquellen oder Stores den Namen prüfen und gegebenenfalls ändern
(siehe Backlog „Name / Marke“). Platzhalter wie `<name>` (PPA, COPR) und `<app-id>` (Flathub) sind dann ebenfalls
festzulegen.
