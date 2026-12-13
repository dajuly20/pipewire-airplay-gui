# PipeWire AirPlay GUI (RAOP) – `pipewire-airplay-gui`

**Code:** https://github.com/dajuly20/pipewire-airplay-gui · **Downloads:** [Releases](https://github.com/dajuly20/pipewire-airplay-gui/releases)

```bash
wget https://github.com/dajuly20/pipewire-airplay-gui/releases/download/v0.1.5/pipewire-airplay-gui_0.1.5_all.deb
sudo apt install ./pipewire-airplay-gui_0.1.5_all.deb
```

Bei 0.1.0 danach einmal `airplayctl install --yes` (ohne sudo). Ab 0.1.1 startet alles nach der Installation von
selbst.

**Erste Schritte:**
1. `airplayctl check` – prüft, ob alles da ist (ändert nichts).
2. Tray-Symbol (rote Note) anklicken → Lautsprecher wählen; er wird zum Standardausgang.
3. Im Tray „Alle Ziele …“ öffnet das Fenster mit allen Lautsprechern, Ausblenden (★) und Diagnose.
4. `airplayctl status` – zeigt Lautsprecher, Adressen, Ausgänge und was gerade wohin spielt.
5. Kein Ton oder Mikro tot? `airplayctl repair --yes` (oder im Tray „Mikro/Ton reparieren“) – ohne PipeWire-Neustart.
   Lautsprecher war aus oder im Standby und spielt nicht mehr? `airplayctl reconnect <id>` (oder im Tray „Neu verbinden“).
   Nur im Notfall: `airplayctl restart-pipewire --yes` (Ton und Mikro brechen kurz ab, danach automatisch repair).

> **Installieren:** `.deb` aus den GitHub-Releases, `pipx` oder klonen + `make install` – siehe [Installation](#installation) · Ausführlich: [INSTALL.md](INSTALL.md).

> **Stand: Version 0.1.5 (Alpha).** Heute gibt es die Kommandozeile `airplayctl` mit `check`, `install`,
> `ensure`, `apply`, `status`, `reconnect`, `uninstall`, `hide` und `show`. Mit dem `.deb` richtet sich der eigene Suchdienst
> nach der Installation selbst ein, und die AirPlay-Lautsprecher erscheinen als Ausgänge. Dazu gibt es einen ersten **Tray** mit Fenster (`pipewire-airplay-gui`, Probestand). Als Paket gibt
> es bisher nur das `.deb` (Debian, Ubuntu, Linux Mint); AUR, PPA, COPR, Flatpak und Snap sind geplant.
> Mit dem `.deb` kommt außerdem ein optionaler Zähldienst für Übertragungsrate und Herzschlag (nftables, zählt nur).

pipewire-airplay-gui macht AirPlay-Lautsprecher im Netz unter Linux zu ganz normalen Ausgängen, die man wie den
eingebauten Lautsprecher auswählen kann. Dazu gehören ein Symbol im Tray (`pipewire-airplay-gui`) und ein Befehl für
das Terminal (`airplayctl`).

## Was es kann
Schon heute (Kommandozeile `airplayctl`):
- AirPlay-Lautsprecher im Netz selbst finden und als Ausgänge anbieten. Jeder Ausgang hat einen festen Namen
  `airplay.<id>`, zum Beispiel `airplay.onkyo-tx-nr575e-e6c195-music-assistant`.
- Kaputte Adressen selbst reparieren. Manche Geräte melden sich mit einer Adresse, die vom Rechner aus nicht
  erreichbar ist. pipewire-airplay-gui fragt dann den Rechnernamen im Netz ab und nimmt die richtige Adresse.
  Beispiel: Music Assistant meldet `172.17.0.1` (eine Docker-Adresse), genommen wird `192.168.188.197`.
- Leise anfangen: Neue Ausgänge starten mit 30 % Lautstärke, mehr als 100 % geht nicht.
- Zeigen, welches Programm gerade auf welchem Lautsprecher spielt (`airplayctl status`).
- Prüfen, einrichten und wieder entfernen, ohne PipeWire neu zu starten (`check`, `install`, `uninstall`).

Schon heute im Tray (`pipewire-airplay-gui`, Probestand, siehe [Tray](#tray)):
- Zeigen, was gerade wohin spielt; Lautsprecher wählen (wird Standardausgang).
- Play/Pause, Trennen und Lautstärke (höchstens 100 %) direkt im Tray.

Geplant (Fenster, Phase 2):
- Programme einzeln auf einen anderen Lautsprecher umstellen.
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

Ob alles da ist, prüft `airplayctl check` (bei fehlenden Paketen mit dem passenden Befehl für Debian/Ubuntu/Mint,
Fedora, Arch oder openSUSE). Ohne Oberfläche läuft
`airplayctl` auch allein, zum Beispiel per SSH. Für das Tray-Symbol braucht es zusätzlich `gir1.2-gtk-3.0` und je
nach Desktop `gir1.2-xapp-1.0` (Cinnamon) bzw. `gir1.2-ayatanaappindicator3-0.1` (übrige); `airplayctl check` meldet,
was fehlt. Ohne Tray-Bereich öffnet sich ein Fenster.

## Installation

Drei Wege. Mit dem `.deb` ab 0.1.1 ist danach nichts mehr zu tun: der Suchdienst ist für alle Benutzer
eingeschaltet, startet sofort und bei jeder Anmeldung und richtet sich beim ersten Start selbst ein
(`airplayctl install` ist optional). Bei pipx richtet jeder Benutzer einmal `airplayctl install --yes` ein, bei
`make install` passiert das automatisch. PipeWire wird dabei nie neu gestartet.

| Weg | Für | Programm liegt | Entfernen |
|---|---|---|---|
| [a) `.deb`](#a-deb-debian-ubuntu-linux-mint) | Debian 12, Ubuntu 24.04, Linux Mint 22 | systemweit (`apt`) | `airplayctl uninstall --yes`, dann `sudo apt remove pipewire-airplay-gui` |
| [b) pipx](#b-pipx-alle-distributionen) | alle Distributionen | nur für dich (`~/.local`) | `airplayctl uninstall --yes`, dann `pipx uninstall pipewire-airplay-gui` |
| [c) klonen + `make install`](#c-klonen-und-make-install-entwicklungsstand) | Mitentwickeln, neuester Stand | nur für dich, verknüpft mit dem Ordner | `make uninstall` |

### a) .deb (Debian, Ubuntu, Linux Mint)

Das Paket aus den [GitHub-Releases](https://github.com/dajuly20/pipewire-airplay-gui/releases) laden und mit
`apt` installieren; `apt` zieht PipeWire-Module, Avahi, Python-GObject und die Tray-Bibliotheken selbst nach:

```bash
wget https://github.com/dajuly20/pipewire-airplay-gui/releases/download/v0.1.5/pipewire-airplay-gui_0.1.5_all.deb
sudo apt install ./pipewire-airplay-gui_0.1.5_all.deb
airplayctl install --yes        # nur bei 0.1.0: einmal je Benutzer, ohne sudo
```

Das Paket legt Programm, Starter im Menü, Symbol, den Tray-Autostart (`/etc/xdg/autostart/`) und ab 0.1.1 den
Suchdienst `/usr/lib/systemd/user/pipewire-airplay-gui-discover.service` an. Der ist für alle Benutzer
eingeschaltet; die Installation startet ihn in laufenden Sitzungen sofort, sonst startet er bei der nächsten
Anmeldung. Beim ersten Start erzeugt er seine Config selbst (`airplayctl ensure --prestart`, mit kurzer
Gerätesuche). Der Tray startet bei der nächsten Anmeldung – oder gleich über das Anwendungsmenü („PipeWire AirPlay“).

**Aktualisieren:** neues `.deb` laden und wieder mit `sudo apt install ./…deb` installieren.

**Entfernen:**

```bash
sudo apt remove pipewire-airplay-gui        # ab 0.1.1: hält den Suchdienst in laufenden Sitzungen an, entfernt alles
airplayctl uninstall --yes                  # nur für dich abschalten, Paket bleibt (Suchdienst maskiert, Tray-Autostart aus)
```

Ab 0.1.1 genügt `apt remove`; `airplayctl uninstall --yes` braucht es nur noch, wenn ein Benutzer es für sich
abschalten will, während das Paket bleibt (wieder einschalten: `airplayctl install --yes`), oder um eine Einrichtung
aus 0.1.0 (`~/.config/systemd/user/…`) samt Sicherung zu entfernen. Für 0.1.0 gilt noch:

**0.1.0: erst `airplayctl uninstall --yes`, dann `apt remove`.** Der Suchdienst ist ein eigener
`/usr/bin/pipewire`-Prozess; `apt remove` allein beendet ihn nicht, er läuft weiter und legt weiter
AirPlay-Ausgänge an. Schon ohne uninstall entfernt? Paket wieder installieren, `airplayctl uninstall --yes`,
dann erneut `sudo apt remove pipewire-airplay-gui`. Ohne Paket geht es von Hand:
`systemctl --user disable --now pipewire-airplay-gui-discover.service`, die Unit unter
`~/.config/systemd/user/` löschen, `systemctl --user daemon-reload`.

Bei 0.1.0 startete der Tray nach `airplayctl uninstall` beim nächsten Anmelden wieder aus `/etc/xdg/autostart/`;
ab 0.1.1 legt `uninstall` dafür eine abschaltende Datei in `~/.config/autostart/` an.

### b) pipx (alle Distributionen)

Erst die Systempakete (Python-GObject, PipeWire-Werkzeuge, Avahi; Namen je Distribution in
[packaging/README.md](packaging/README.md)), auf Mint/Ubuntu/Debian:

```bash
sudo apt install pipx python3-gi python3-yaml gir1.2-glib-2.0 gir1.2-gtk-3.0 gir1.2-xapp-1.0 gir1.2-ayatanaappindicator3-0.1 avahi-daemon pulseaudio-utils pipewire-bin libpipewire-0.3-modules wireplumber
pipx install --system-site-packages git+https://github.com/dajuly20/pipewire-airplay-gui@v0.1.5
airplayctl install --yes        # Suchdienst einrichten und starten, Tray-Autostart anlegen und Tray starten
```

`--system-site-packages` ist nötig, damit das Programm PyGObject (`gi`) aus der Distribution sieht.
`airplayctl install` installiert keine fehlenden Systempakete, sondern bricht ab und nennt sie.
Meldet die Shell `command not found`, einmal `pipx ensurepath` ausführen und ein neues Terminal öffnen.

**Aktualisieren:** dieselbe `pipx install`-Zeile mit der neuen Version und `--force`.

**Entfernen:**

```bash
airplayctl uninstall --yes
pipx uninstall pipewire-airplay-gui
```

### c) Klonen und `make install` (Entwicklungsstand)

So installierst du den neuesten Stand aus dem Repo. `make install` richtet alles ein und **startet den Suchdienst sofort**: Die
AirPlay-Lautsprecher erscheinen als Ausgänge, ohne Ab- und Anmelden. Danach startet der Suchdienst bei jeder
Anmeldung von selbst. Der Tray startet ebenfalls sofort (wenn eine grafische Sitzung da ist) und bei jeder
Anmeldung (Autostart); „Fenster öffnen …“ im Tray zeigt alle Ziele mit Diagnose.
Es wird nur für deinen Benutzer installiert, nichts systemweit, und PipeWire wird nie neu gestartet.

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
   PipeWire wird **nicht** neu gestartet; alte Ausgänge bleiben bis zum nächsten Rechnerstart (siehe „Übergang“ unten).
   Ein erneutes `make install` ist harmlos: der laufende eigene Dienst bleibt, nur Änderungen werden übernommen.

**Übergang bis zum nächsten Rechnerstart:** Läuft die alte Suche aus `setup-airplay.sh` noch im Haupt-PipeWire,
legt der neue Suchdienst nur die Lautsprecher an, die dort fehlen, zum Beispiel die von Music Assistant. So gibt
es keinen Lautsprecher doppelt. Nach dem nächsten Rechnerstart ist die alte Suche weg, und der neue Suchdienst legt
alle Lautsprecher an.

**4. Ausprobieren:**

```bash
airplayctl --version
airplayctl status
```

Erwartet: `airplayctl 0.1.0` (oder neuer), danach eine Liste der AirPlay-Lautsprecher im Netz mit Adresse, Zustand und
Ausgang, am Ende eine Zeile zum Suchdienst, etwa `Suchdienst: läuft, PID 12345, Config aktuell`. Die Lautsprecher
stehen jetzt auch in den Toneinstellungen des Desktops als Ausgänge. Meldet die Shell `command not found`, fehlt `~/.local/bin` im Pfad: einmal `pipx ensurepath` ausführen und ein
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

Entfernt die Einrichtung (mit Sicherung, ohne PipeWire-Neustart) und danach das Programm. Zurückholen geht mit
dem Befehl, den die Ausgabe nennt (`airplayctl uninstall --restore <sicherung> --yes`).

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

Getestet am 05.12.2026 auf Linux Mint 22.3 mit PipeWire 1.0.5: `make install` bis Sprint 1 und die Probeläufe von
`check`, `apply` und `install`. Ein Hörtest über den neuen Suchdienst steht noch aus.

## Weitere Pakete und Einrichtung

> **Noch nicht verfügbar:** die Pakete in diesem Abschnitt (AUR, COPR, PPA, Flatpak, Snap) sind geplant, die
> Befehle zeigen, wie es aussehen soll. Heute gibt es die Wege aus [Installation](#installation).

Später auch über ein PPA (erscheint dann in der Mint-Anwendungsverwaltung):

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

### Prüfen mit `airplayctl check`
Prüft alles und ändert nichts: läuft es als normaler Benutzer, PipeWire ab 1.0, AirPlay-Module, Avahi, die
nötigen Befehle, Python-Pakete, systemd-Benutzerinstanz, Suchdienst, alte Einrichtung und Firewall.

```bash
airplayctl check
```

Erwartete Ausgabe (Ausschnitt, vor dem Einrichten):

```
Prüfung (nur lesend):
  als normaler Benutzer                        ok
  PipeWire läuft (≥ 1.0)                       ok  (Version 1.0.5)
  Avahi (Gerätesuche)                          ok  (16 AirPlay-Meldungen)
  Suchdienst pipewire-airplay-gui-discover.service –  (noch nicht eingerichtet (airplayctl install))
  alte Einrichtung (setup-airplay.sh)          Hinweis  (raop-discover im Haupt-PipeWire)
  Firewall                                     ok  (ufw aus)

Alles da.
```

Exit-Code 0 heißt: alle Voraussetzungen da. 1 heißt: etwas fehlt. Alte Einrichtung, fehlender Suchdienst und
Firewall sind nur Hinweise. `airplayctl check --json` liefert dasselbe maschinenlesbar (`schema_version` 1).

### Einrichten mit `airplayctl install`
Ohne `--yes` ist es ein Probelauf: Es zeigt alles, was passieren würde, und ändert nichts. Man kann es beliebig
oft ausführen, es schadet nicht.

```bash
airplayctl install          # Probelauf
airplayctl install --yes    # wirklich einrichten und starten
```

Was es mit `--yes` tut:
1. **Prüfen** wie `airplayctl check`. Fehlt eine Voraussetzung, bricht es ab, bevor sich etwas ändert.
2. **Alte Einrichtung entfernen:** Dateien aus `setup-airplay.sh` (etwa `raop-discover.conf`) werden gesichert
   und entfernt, wie bei `airplayctl uninstall`.
3. **Suchdienst anlegen:** `~/.config/systemd/user/pipewire-airplay-gui-discover.service`. Eine fremde Datei gleichen
   Namens bleibt stehen, dann bricht es ab.
4. **Einschalten:** `systemctl --user enable` nur für diesen Dienst. Er startet danach bei jeder Anmeldung selbst.
5. **Starten** über `airplayctl apply` (siehe unten) und prüfen, ob die Ausgänge da sind.
6. **Tray-Autostart** `~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop` schreiben. Hast du den
   Autostart in den Startprogrammen abgeschaltet, bleibt das so (nur Hinweis); eine ältere eigene Fassung wird vorher
   gesichert.
7. **Tray sofort starten** (nur mit grafischer Sitzung, `systemd-run --user`, Unit `pipewire-airplay-gui-tray`).
   Läuft er schon, kommt nur der Hinweis „Tray läuft schon – zum Aktualisieren neu starten“.

Erwartete Ausgabe des Probelaufs (Ende):

```
Tray-Autostart ~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop: wird geschrieben
Probelauf: nichts geändert. Ausführen mit: airplayctl install --yes
```

Noch nicht dabei (geplant): Distribution erkennen und fehlende Systempakete nach Rückfrage installieren.

`--force`: auch ausführen, wenn gerade Ton über einen betroffenen Dienst läuft (der bricht dann kurz ab).

**PipeWire wird dabei nie neu gestartet.** Laufende Programme wie Browser, Videocalls und Mikrofon bleiben
ungestört.

### Übernehmen mit `airplayctl apply`
Erzeugt die Regeln für den Suchdienst neu (reparierte Adressen, feste Ausgangsnamen `airplay.<id>`) und startet
**nur den eigenen Suchdienst** neu, wenn sich etwas geändert hat. `install` ruft es selbst auf. Ohne `--yes` ist es
ein Probelauf und zeigt am Ende die erzeugte Config (`--quiet` lässt sie weg).

```bash
airplayctl apply            # Probelauf
airplayctl apply --yes      # übernehmen
```

Erwartete Ausgabe des Probelaufs (Ausschnitt, während des Übergangs):

```
Probelauf (nichts geändert, mit --yes ausführen):
  Übergang: raop-discover läuft noch im Haupt-PipeWire. Ziele, die es bedient, bekommen keine eigene Regel (keine Duplikate); …
  eigener Ausgang airplay.onkyo-tx-nr575e-e6c195-music-assistant: Onkyo TX-NR575E E6C195 | Music Assistant → 192.168.188.197 (…)
  kein eigener Ausgang: Küche (bedient das alte Modul im Haupt-PipeWire)
  neue Dienste auf music.local → 192.168.188.197
```

- Läuft gerade **hörbarer** Ton über einen eigenen AirPlay-Ausgang, startet `apply --yes` den Suchdienst nicht neu,
  sonst würde der Ton abbrechen (ein Neustart trennt alle AirPlay-Ausgänge kurz). `--force` startet trotzdem neu.
  „Hörbar“ heißt: der Stream läuft, ist nicht stumm, und der Pegel am Ausgang erreicht in 0,3 s mindestens −60 dBFS
  (gemessen nur an einem Ausgang, der ohnehin läuft). Programme, die ihren Stream nur offen halten (z. B. die
  Claude-App, stumme Chrome-Tabs), zählen nicht. `apply --json` liefert `apply.busy_outputs` und `apply.busy`.
- Klappt der Start nicht, stellt es die vorige Config wieder her und zeigt die letzten Zeilen aus dem Journal.
- Neue Ausgänge werden einmal auf 30 % gestellt; über 100 % wird auf 100 % begrenzt.

### Ziele aus- und einblenden mit `airplayctl hide` / `show`
Ausgeblendete Lautsprecher bekommen **keinen Ausgang** (auch nicht im Sound-Menü oder in pavucontrol), stehen in
`airplayctl status` aber weiter da (`[ausgeblendet]`), damit man sie wieder einschalten kann. Die IDs zeigt
`airplayctl status` (`id=…`).

```bash
airplayctl hide kueche                 # Probelauf: zeigt, was sich ändert und ob der Suchdienst neu startet
airplayctl hide kueche --yes           # speichern und anwenden (nur der eigene Suchdienst startet neu)
airplayctl hide --direct --yes         # Schnellwahl: nur noch Ziele über Music Assistant, alle Direktwege aus
airplayctl show kueche --yes           # wieder einblenden
airplayctl show --all --yes            # alles wieder einblenden, was das Programm ausgeblendet hat
airplayctl hide kueche --yes --no-apply   # nur speichern, später: airplayctl apply --yes
```

- Gespeichert wird in `~/.config/pipewire-airplay-gui/settings.yaml` (`rules.hide_ids`); die Datei schreibt nur das
  Programm (vorher Kopie `settings.yaml.bak`). Eigene Regeln gehören in `config.yaml`, die das Programm nie ändert.
- Was `config.yaml` ausblendet (`rules.hide_ids` oder ein Muster in `rules.hide`), bleibt aus; `show` meldet dann
  „in config.yaml festgelegt“ bzw. „durch ein Muster in rules.hide ausgeblendet“ und endet mit Exit 1.
- „Über Music Assistant“ erkennt das Programm am Namen (`… | Music Assistant`), den Music Assistant vergibt.
- **Ausblenden wirkt sofort und ohne Neustart:** genau die Ausgänge der ausgeblendeten Ziele werden entfernt
  (`pw-cli destroy` nur auf eigene `airplay.<id>`-Ausgänge des Suchdienstes); der Neustart des Suchdienstes, der die
  neuen Regeln lädt, wird in einem ruhigen Moment nachgeholt (`apply.deferred`, `airplayctl status` zeigt bis dahin
  „Config veraltet“; `airplayctl apply --yes` holt ihn sofort nach). Belegt ist nur, wenn auf einem der zu
  entfernenden Ausgänge hörbarer Ton läuft; `--force` entfernt ihn trotzdem (der Ton wechselt zum Standardausgang).
- **Einblenden braucht einen Neustart** des Suchdienstes; der trennt alle AirPlay-Ausgänge kurz. Läuft irgendwo
  hörbarer Ton, wird gespeichert, aber nicht neu gestartet (`--force` startet trotzdem).
- Ist `config.yaml` oder `settings.yaml` fehlerhaft, ändert sich nichts (Exit 78, die Meldung nennt Datei und Stelle).
- `hide --direct` verweigert (Exit 1), wenn gerade kein Ziel über Music Assistant gefunden wird – sonst wäre alles
  aus. Mit `--force` trotzdem.
- **Alte Einrichtung:** Läuft noch das alte raop-discover im Haupt-PipeWire (bis zum nächsten Rechnerstart), legt es
  ausgeblendete Lautsprecher womöglich wieder als `raop_sink.…` an. Jedes `apply` (auch `hide`) entfernt solche
  Ausgänge ausgeblendeter Ziele (nur `raop_sink.*` des Haupt-Daemons, frisch geprüft; hörbarer Ton → belegt), auch
  bei „Neu einlesen“ im Tray. War einer davon Standardausgang, wird vorher der **lokale Ausgang (Laptop)** Standard;
  erst wenn PipeWire die Umstellung nachweislich zeigt, wird der alte Ausgang entfernt. Der Probelauf zeigt die
  geplante Umstellung („würde Standardausgang umstellen: … → Built-in Audio …“). `status --json` zeigt je Ziel
  `legacy_outputs`; `apply --json` meldet `legacy_to_remove`, `legacy_removed`, `default_planned` und
  `default_moved` (Listen von `{from, to, to_name}`).
- Ein ausgeblendetes Gerät, das beim `apply` gerade aus ist, bekommt auch beim Wiederkommen keinen Ausgang (der
  Dienstname steht in `~/.local/state/pipewire-airplay-gui/state.json`).
- Fenster und Kommandozeile können gleichzeitig ändern: `hide`/`show <id>` rechnen auf dem frisch gelesenen Stand.
- `--json` (`schema_version` 1): `ok`, `exit_code`, `command`, `dry_run`, `written`, `hidden_before`, `hidden_after`,
  `hidden_now`, `shown_now`, `locked` (ID → `config`/`pattern`/`invalid`), `unknown`, `apply` (`null` oder `ok`,
  `busy`, `busy_outputs` (Liste mit `node_id`, `node_name`, `target_id`, `name`, `reason` audible/unmeasured, `peak`,
  `streams`), `deferred`, `removed_outputs`, `not_removed`, `need_restart`, `restarted`, `started`, `rolled_back`,
  `missing_outputs`, `error`) und `error`
  (`null` oder `{code, message}`, z. B. `busy_streaming`, `no_music_assistant`, `config_invalid`, `locked`).

### Entfernen mit `airplayctl uninstall`

Beendet den Tray und entfernt **alle AirPlay-Ausgänge**, auch solche, die auf anderem Weg eingerichtet wurden – sofort,
ohne PipeWire neu zu starten:
- Tray beenden (sauber über seine Aktion `quit`, dann `systemctl --user stop pipewire-airplay-gui-tray`).
- Ist der Standardausgang ein AirPlay-Ausgang, wird vorher der lokale Ausgang Standard.
- AirPlay-Module, die im Haupt-PipeWire (`libpipewire-module-raop-discover`/`-raop-sink`) oder in pipewire-pulse
  (`module-raop-discover`/`-raop-sink`) laufen, werden **entladen** (`pw-cli destroy <id>` bzw.
  `pactl unload-module <index>`). Nur diese Module, jede ID wird unmittelbar vorher erneut geprüft (ADR-0006).
  PipeWire 1.0 erlaubt Programmen das Entladen von Modulen aber nicht (Rechte `r--m-`); dann entfernt uninstall die
  **Ausgänge** dieser Module (`raop_sink.*` im Haupt-PipeWire, ebenfalls geprüft) und meldet ehrlich „[nicht möglich]“
  für das Modul: Es bleibt bis zum nächsten Start im Speicher und verschwindet dann, weil seine Config schon entfernt
  ist. Bis dahin könnte es für ein Gerät, das sich neu meldet, wieder einen Ausgang anlegen.
- Alte Einrichtung aus `setup-airplay.sh` (`raop-discover.conf`, `raop-music-assistant.service`,
  `raop-music-assistant.conf`), Nutzer-Configs in `~/.config/pipewire/pipewire.conf.d/` und
  `pipewire-pulse.conf.d/`, die AirPlay-Module laden, und die eigenen Dateien (Suchdienst, Autostart, erzeugte
  Discover-Config) – alles mit Sicherung.
- **Nur gemeldet, nicht angefasst:** systemweite Configs (`/etc/pipewire`, `/usr/share/pipewire`; kommen beim
  nächsten Start wieder, entfernen mit `sudo`), die eigene Haupt-Config `~/.config/pipewire/pipewire.conf`, der
  paprefs-Schalter.

Dateien gleichen Namens mit fremdem Inhalt bleiben stehen. Die eigene `config.yaml` bleibt ebenfalls. Der Probelauf
listet jedes Modul und jede Datei mit Herkunft.

```bash
airplayctl uninstall                                   # Probelauf: zeigt alles, ändert nichts
airplayctl uninstall --yes                             # ausführen (nie ein PipeWire-Neustart)
airplayctl uninstall --yes --force                     # auch wenn über einen AirPlay-Ausgang gerade Ton läuft
make uninstall FORCE=1                                 # dasselbe über make
airplayctl uninstall --restore ~/.local/state/pipewire-airplay-gui/backup/<zeit> --yes
```

- Vor jeder Änderung wird gesichert: `~/.local/state/pipewire-airplay-gui/backup/<zeitstempel>/` mit
  `manifest.json` (Pfad, sha256, Art der Änderung, Unit-Zustand vorher). `--restore` schreibt genau das bitgenau
  zurück und schaltet Units wieder ein, die vorher eingeschaltet waren.
- PipeWire, pipewire-pulse und WirePlumber werden nie neu gestartet (ADR-0005, Ton und Mikro bleiben
  ungestört); ein Modul zu entladen ist kein Neustart (ADR-0006). Ist PipeWire nicht lesbar, bleibt raop-discover
  bis zum nächsten Start geladen (Hinweis). Die Option `--restart-pipewire` gibt es nicht mehr.
- `--restore` holt nur Dateien zurück; die Module kommen mit dem nächsten Start bzw. `airplayctl install`.
- Tote RAOP-Einträge von WirePlumber (`default-nodes`, `restore-stream`) werden nur angezeigt, nie geändert; sie
  sind harmlos. Alte Sicherungen mit WirePlumber-Dateien: diese Einträge überspringt `--restore`.
- Läuft gerade Ton über den alten Dienst oder einen AirPlay-Ausgang der zu entladenden Module, bricht `--yes` ohne
  `--force` ab, bevor sich etwas ändert.
- `--json` liefert einen Bericht mit stabilen Feldern (beschrieben in `pwairplay/services/uninstall.py`).

## Bedienung

> **Kommandozeile: verfügbar.** `check`, `install`, `apply`, `status`, `uninstall`, `hide` und `show` gibt es schon.
> **Tray und Fenster: Probestand** (erste Version, Live-Test läuft).

### Tray
Start: `pipewire-airplay-gui` (startet nach `airplayctl install` von selbst; ein zweiter Aufruf öffnet das
Fenster). Auf Cinnamon öffnet ein Linksklick ein kleines Popup, ein Rechtsklick das Menü; anderswo zeigt der
Klick das Menü. Ohne Tray-Bereich öffnet sich ein Fenster.
- **Symbol:** eine rote Note; Zusatzzeichen zeigen den Zustand: Note allein = nichts aktiv, mit Wellen = es spielt,
  mit Balken = Pause, graue Note mit orangem × = Ziel nicht erreichbar oder Suchdienst aus, mit ! = Fehler.
- **Jetzt läuft:** Titel (wenn das Programm ihn meldet), Programm und Lautsprecher.
- **Ausgang wählen:** Lautsprecher (oder „Laptop (lokal)“) aus der Liste wählen; er wird Standardausgang. Programme,
  die sich ein eigenes Ziel gemerkt hatten, werden freigegeben und folgen mit.
- **Play/Pause:** pausiert das Programm, das gerade auf diesen Lautsprecher spielt. Ist nicht eindeutig, welches
  Programm das ist (zum Beispiel zwei Browser-Tabs), ist der Knopf ausgegraut.
- **Trennen:** pausiert das Programm und schiebt seinen Ton auf den Laptop; ist der Player nicht eindeutig, wird der
  Ton dort stumm geschaltet, damit nichts laut aus dem Laptop kommt. Der Standardausgang bleibt. Mittelklick trennt
  **nicht** (auf Cinnamon heißt Mittelklick „stumm“).
- **Lautstärke:** Regler im Popup oder Mausrad über dem Symbol, nur für AirPlay-Ziele, höchstens 100 %.
- **Neu einlesen** (`airplayctl apply --yes --json`, nur der eigene Suchdienst; fehlen erwartete Ausgänge, etwa nach
  einem Wechsel zwischen WLAN und LAN, startet es den Suchdienst neu), **Fenster öffnen …**, **Beenden**.
- **Gerät nicht verbunden (S3-11, ab 0.1.4):** War ein Lautsprecher ohne Strom oder im Standby, kann sein Ausgang
  weiter „laufen“, ohne dass etwas ankommt. Das Tray zeigt dann „Gerät nicht verbunden“ bzw. „Gerät nicht erreichbar
  (ausgeschaltet?)“ statt „streamt“, verbindet nach 30 s einmal von selbst neu (gedrosselt); nach drei Fehlversuchen: „antwortet nicht“.
  „Neu verbinden“ steht bei jedem eigenen AirPlay-Ausgang immer zur Verfügung, auch wenn das Tray nichts erkennt
  (z. B. wenn Music Assistant auf dem Gerät inzwischen etwas anderes spielt).
- **Übertragung und Herzschlag (S3-15, ab 0.1.4, nur `.deb`):** Je Lautsprecher zeigen Tray, Fenster und
  `airplayctl status`, wie viel gesendet wird und ob das Gerät noch antwortet („Empfänger antwortet seit 14 s nicht
  mehr“). Die Zahlen liefert der Systemdienst `pipewire-airplay-gui-counters` (nftables, zählt nur). Music-Assistant-
  Ziele teilen sich die Adresse des MA-Rechners, dort gelten die Zahlen gemeinsam. Ohne den Dienst (pipx, kein
  nftables): „nicht verfügbar“.
- **Neue Geräte (ab 0.1.3):** Taucht ein neues Gerät auf, während etwas über AirPlay verbunden ist (auch pausiert)
  oder ein AirPlay-Ziel Standardausgang ist, startet der Suchdienst **nicht** neu. Stattdessen erscheint die blaue
  Leiste „Neue Geräte gefunden … Jetzt übernehmen“; ohne Klick wird übernommen, sobald Ruhe ist. Bei jedem Neustart
  werden die eigenen Ausgänge vorher sauber getrennt und danach Standardausgang und Streams zurückgeholt; was nicht
  zurückkommt, meldet das Tray. AirCast-Brücken, die einen Receiver doppelt anbieten (Name mit „+“), sind
  standardmäßig ausgeblendet.
- Geplant: **Kein Ton? Reparieren**, Bereiche „Programme“ und „Regeln“ im Fenster.
- Variante erzwingen (Fehlersuche): `PIPEWIRE_AIRPLAY_GUI_TRAY=a|b|window pipewire-airplay-gui`.

### Fenster
<!-- Bildschirmfoto folgt: docs/img/fenster.png -->
Aufbau wie im Mockup: dunkle Kopfleiste mit Logo, links die Bereiche **Ziele · Programme · Regeln · Diagnose**
(unten PipeWire-Version, „AirPlay 1 (RAOP)“, Dienst läuft/aus).
- **Ziele:** Kopf mit Zusammenfassung („5 Ziele · 1 streamt · 3 Adressen repariert“), „Neu einlesen“ und
  „+ Ziel von Hand“ (führt vorerst zu „Regeln“), Hinweisbox zur Adress-Reparatur („Adressen ansehen“), Tabelle
  **Punkt · Ziel · Wiedergabe · Lautstärke · Standard · ★**. Unter dem Namen: Zustand + Programm
  („spielt · Google Chrome“) und die Adresse („192.168.188.197:7331“, darunter „repariert · statt 172.17.0.1“).
  Wiedergabe: runde Pause/Play-Taste und Trennen beim aktiven Ziel, sonst „–“. Standard: Knopf „als Standard“.
- **★ = angezeigt:** leerer Stern = ausgeblendet; das Ziel bekommt dann keinen Ausgang (verschwindet auch aus dem
  Sound-Menü), bleibt aber grau („verborgen“) in der Liste. Gespeichert in `settings.yaml`, danach wird nur der eigene Suchdienst neu
  eingelesen (wie `airplayctl hide|show <id> --yes`). Was `config.yaml` ausblendet, ist ausgegraut (Tooltip sagt
  warum). Spielt gerade etwas, wird es gespeichert und später angewendet.
- **Wartet es?** Läuft gerade Ton über einen betroffenen AirPlay-Ausgang, wird Aus-/Einblenden gespeichert, aber
  noch nicht angewendet. Dann steht oben auf „Ziele“ (und im Tray-Popup) eine orange Leiste „Ausblenden/Einblenden
  wartet, weil über <Ausgang> Ton läuft.“ mit dem Knopf **„Jetzt anwenden (Ton setzt kurz aus)“**
  (`airplayctl apply --yes --force`). Die Leiste verschwindet, sobald nichts mehr aussteht (ausgeblendete Ziele
  haben keinen Ausgang mehr, eingeblendete haben ihren Ausgang).
- **Schnellwahl:** „Nur über Music Assistant“ (alle Direktwege aus, `airplayctl hide --direct`) und „Alle anzeigen“.
- **Diagnose:** links die Ziele, rechts Prüfschritte (✓ ↻ ! –: Gefunden, Adresse, Ausgang, Programme, Mitleser,
  Hinweise) und ein Urteil; „Diagnose kopieren“ legt den Text in die Zwischenablage. Je Ziel eine Box **LIVE**
  (Zustand, Verbindung, TCP-Details, Programme, letzte Änderung). Darunter „AirPlay neu einlesen“, „Neu verbinden“ sowie „Ton einer App zurückholen“ und „Stummes Gerät wiederbeleben“ (kommen in Sprint 3) und
  **Letzte Ereignisse** (gefunden/weg, Adresse repariert, Stream startet/endet, Aktionen, Fehler; seit dem Start).
  Aufklappbar: „Bericht als Text“ (`airplayctl status`).
- **Programme:** kommt; bis dahin „Erweiterten Mixer öffnen (pavucontrol)“ – Achtung: pavucontrol liest alle
  Ausgänge mit und hält dabei alle AirPlay-Lautsprecher verbunden, nach Gebrauch schließen.
- **Regeln:** Adressen (Rechnername, gemeldet, verwendet, Quelle) und Ausblenden (Muster, Ziel-IDs) lesend;
  Umbenennen und eigene Ziele kommen. **Einrichtung …** (links unten): Platzhalter für den Erststart-Assistenten.

Verschwindet ein Lautsprecher, während er spielt, pausiert pipewire-airplay-gui die Wiedergabe. Der Ton kommt dann
nicht plötzlich aus dem Laptop.

### Kommandozeile
| Befehl | Was es tut | Ändert etwas? |
|---|---|---|
| `airplayctl check [--json]` | Voraussetzungen, Suchdienst, alte Einrichtung, Firewall prüfen | nein |
| `airplayctl status [--json]` | Lautsprecher, Adressen, Ausgänge, Programme, Suchdienst anzeigen | nein |
| `airplayctl install [--yes] [--force]` | einrichten und starten (nach dem `.deb` ab 0.1.1 optional) | nur mit `--yes` |
| `airplayctl ensure [--refresh] [--json]` | Einrichtung sicherstellen: fehlende Config erzeugen, eigenen Dienst einschalten und starten (nie neu starten); ohne Unit wie `install --yes`; `--refresh` holt für neue Geräte eigene Ausgänge nach, aber nur in Ruhe (sonst `refresh_deferred`, ab 0.1.3) | ja, idempotent |
| `airplayctl reconnect <id> [--if-zombie] [--json]` | einen hängenden AirPlay-Ausgang neu verbinden (kurz trennen, neue Sitzung zum Gerät, wartet bis 12 s); `--if-zombie` greift nur ein, wenn er läuft und keine Verbindung hat; PipeWire und Suchdienst laufen weiter | ja |
| `airplayctl apply [--yes] [--force] [--quiet] [--json]` | Regeln neu erzeugen, nur den eigenen Suchdienst neu starten | nur mit `--yes` |
| `airplayctl uninstall [--yes] [--force] [--restore …] [--json]` | Einrichtung entfernen bzw. zurückholen | nur mit `--yes` |
| `airplayctl hide <id>… \| --direct [--yes] [--no-apply] [--force] [--json]` | Ziele ausblenden (kein Ausgang); `--direct` = nur Ziele über Music Assistant behalten | nur mit `--yes` |
| `airplayctl show <id>… \| --all [--yes] [--no-apply] [--force] [--json]` | ausgeblendete Ziele wieder einblenden | nur mit `--yes` |

Keiner dieser Befehle startet PipeWire, pipewire-pulse oder WirePlumber neu.

Zustand aller Ziele anzeigen:

```bash
airplayctl status
```

Erwartete Ausgabe (Ausschnitt, echte Ausgabe vom 05.12.2026, vor dem Einrichten des Suchdienstes):

```
AirPlay-Ziele: 6  (PipeWire 1.0.5, 19:10:39, nur lesend)

Küche  [bereit]   id=kueche
  Adresse 192.168.188.77 (ok, mDNS-Adresse des Rechners), Rechner pi4remoteAudioSink.local:7000
  gemeldet: 192.168.188.77, fe80::2483:29ca:123c:88e4
  verworfen: fe80::2483:29ca:123c:88e4 – link-lokal (fe80)
  Ausgang #50 raop_sink.pi4remoteAudioSink.local.192.168.188.77.7000: bereit, alt: Haupt-PipeWire, Lautstärke 100 % (roh 1.00, 1.00)

Onkyo TX-NR575E E6C195 | Music Assistant  [kein Ausgang]   id=onkyo-tx-nr575e-e6c195-music-assistant
  Adresse 192.168.188.197 (repariert, mDNS-Adresse des Rechners), Rechner music.local:7331
  gemeldet: 172.17.0.1
  verworfen: 172.17.0.1 – eigene Adresse dieses Rechners
  Ausgang: keiner

Alte Einrichtung aktiv: raop-discover im Haupt-PipeWire
```

Nach `airplayctl install --yes` heißen die neuen Ausgänge `airplay.<id>`, und unten steht zusätzlich eine Zeile
`Suchdienst: läuft, PID …, Config aktuell` (bzw. `Config veraltet (airplayctl apply)`).

Dasselbe maschinenlesbar, etwa für Skripte oder Panels:

```bash
airplayctl status --json
```

Erwartete Ausgabe (Ausschnitt, echte Ausgabe vom 05.12.2026):

```json
{
  "schema_version": 1,
  "pipewire_version": "1.0.5",
  "discover": {
    "backend": "none",
    "running": false,
    "legacy_main_discover": true
  },
  "targets": [
    {
      "id": "onkyo-tx-nr575e-e6c195-music-assistant",
      "name": "Onkyo TX-NR575E E6C195 | Music Assistant",
      "hostname": "music.local",
      "port": 7331
    }
  ]
}
```

Die Felder sind in `schema_version` 1 festgelegt (ADR-0001).

Geänderte Einstellungen übernehmen (Details unter [Übernehmen mit `airplayctl apply`](#übernehmen-mit-airplayctl-apply)):

```bash
airplayctl apply --yes
```

Einrichten bzw. wieder entfernen:

```bash
airplayctl install --yes
airplayctl uninstall --yes
```

`uninstall` beendet den Tray, entlädt alle AirPlay-Module (ohne PipeWire-Neustart) und entfernt die alte
Einrichtung und, was pipewire-airplay-gui selbst angelegt hat (Suchdienst, Autostart, erzeugte Config).
Systempakete, systemweite Configs und eigene Einstellungen in `~/.config/pipewire-airplay-gui/` bleiben.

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
