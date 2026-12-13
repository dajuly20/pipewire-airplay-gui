# Installation – PipeWire AirPlay GUI (RAOP)

```bash
wget https://github.com/dajuly20/pipewire-airplay-gui/releases/download/v0.1.3/pipewire-airplay-gui_0.1.3_all.deb
sudo apt install ./pipewire-airplay-gui_0.1.3_all.deb
```

(Bei 0.1.0 danach einmal `airplayctl install --yes`; ab 0.1.1 startet alles von selbst.
Alle Versionen: [Releases](https://github.com/dajuly20/pipewire-airplay-gui/releases).)

Version 0.1.3 (Alpha) lässt sich auf drei Wegen installieren, dazu kommen später weitere Pakete:

- **[A] `.deb`** aus den GitHub-Releases (Debian 12, Ubuntu 24.04, Linux Mint 22): `apt` zieht alle Abhängigkeiten.
- **[B] pipx** aus dem Git-Tag (alle Distributionen): nur für deinen Benutzer, Systempakete vorher selbst installieren.
- **[C] Klonen und `make install`** (Entwicklungsstand): prüft, entfernt Altlasten, installiert, richtet den
  Suchdienst ein und startet ihn.
- **[D] Später:** PPA, AUR, COPR, Flathub, Snap (geplant).

Bei A (ab 0.1.1) ist danach nichts zu tun: der Suchdienst ist für alle Benutzer eingeschaltet und richtet sich
beim ersten Start selbst ein; `airplayctl install --yes` ist optional. Bei B richtet jeder Benutzer einmal
`airplayctl install --yes` ein (Suchdienst, Tray-Autostart); bei C macht das `make install`. PipeWire wird bei
keinem Weg neu gestartet.

Voraussetzung in allen Fällen: Linux mit **PipeWire ab 1.0** und **Avahi**. Prüfen:

```bash
pactl info | grep -i "server name\|Name des Servers"
```

Erwartet: `PulseAudio (on PipeWire 1.x.y)`.

---

## A) `.deb` (Debian, Ubuntu, Linux Mint)

**1. Paket laden und installieren** (aus den [GitHub-Releases](https://github.com/dajuly20/pipewire-airplay-gui/releases)):

```bash
wget https://github.com/dajuly20/pipewire-airplay-gui/releases/download/v0.1.3/pipewire-airplay-gui_0.1.3_all.deb
sudo apt install ./pipewire-airplay-gui_0.1.3_all.deb
```

`apt` installiert die Abhängigkeiten mit (PipeWire-Werkzeuge und RAOP-Module, `pactl`, WirePlumber, Avahi,
Python-GObject, PyYAML; empfohlen: GTK 3 und AppIndicator bzw. XApp für den Tray, ab 0.1.4 `nftables` für den
Zähldienst). Das Paket legt ab:
Programme `/usr/bin/airplayctl` und `/usr/bin/pipewire-airplay-gui`, Starter im Menü, Symbol, AppStream-Daten und
den Tray-Autostart `/etc/xdg/autostart/io.github.dajuly20.PipewireAirplayGui.desktop`.

**2. Einrichten – ab 0.1.1 automatisch:**

Das Paket legt den Suchdienst nach `/usr/lib/systemd/user/pipewire-airplay-gui-discover.service` und schaltet ihn
für alle Benutzer ein. Die Installation startet ihn in laufenden Sitzungen sofort (nur diesen Dienst, nie
PipeWire), sonst startet er bei der nächsten Anmeldung. Beim ersten Start erzeugt er seine Config selbst
(`ExecStartPre=airplayctl ensure --prestart`: kurze Gerätesuche, ohne Netz eine Start-Config). Der Tray kommt bei
der nächsten Anmeldung von selbst oder sofort über das Anwendungsmenü („PipeWire AirPlay“).

```bash
airplayctl check          # prüft alles, ändert nichts
airplayctl ensure         # optional: Einrichtung sicherstellen (Config, Dienst ein und an), nie Neustart
airplayctl install --yes  # optional; nötig nur bei 0.1.0 oder um eine alte Einrichtung (setup-airplay.sh) aufzuräumen
```

Der Suchdienst läuft je Benutzer (systemd-Benutzerinstanz), nicht als Systemdienst.

**3. Aktualisieren:** neues `.deb` laden und `sudo apt install ./pipewire-airplay-gui_<version>_all.deb`.
Von 0.1.0 auf 0.1.1: die mit 0.1.0 angelegte eigene Unit unter `~/.config/systemd/user/` überdeckt die Paket-Unit
und läuft einfach weiter. Einmal `airplayctl install --yes` stellt auf die Paket-Unit um (die eigene wird gesichert
und entfernt, der laufende Dienst bleibt). Meldet
`airplayctl status` danach „Config veraltet“, einmal `airplayctl apply --yes`.

**4. Entfernen:**

```bash
sudo apt remove pipewire-airplay-gui   # ab 0.1.1: hält den Suchdienst in laufenden Sitzungen an; purge entfernt auch /etc-Dateien
airplayctl uninstall --yes             # nur für dich abschalten, Paket bleibt (Dienst maskiert, Tray-Autostart aus)
```

Ab 0.1.1 genügt `apt remove`. `airplayctl uninstall --yes` bei installiertem Paket schaltet nur den eigenen Benutzer
ab (`systemctl --user mask`, Autostart-Sperre in `~/.config/autostart/`) und nennt `sudo apt remove …`; wieder
einschalten mit `airplayctl install --yes`. Für 0.1.0 gilt noch:

**0.1.0: erst `airplayctl uninstall --yes`, dann `apt remove`.** Der Suchdienst ist ein eigener
`/usr/bin/pipewire`-Prozess; `apt remove` allein beendet ihn nicht, er läuft weiter und legt weiter
AirPlay-Ausgänge an. Schon ohne uninstall entfernt? Paket wieder installieren, `airplayctl uninstall --yes`,
dann erneut `sudo apt remove pipewire-airplay-gui`. Ohne Paket geht es von Hand:
`systemctl --user disable --now pipewire-airplay-gui-discover.service`, die Unit unter
`~/.config/systemd/user/` löschen, `systemctl --user daemon-reload`.

Nach `airplayctl uninstall` bei noch installiertem Paket startet der Tray beim nächsten Anmelden aus
`/etc/xdg/autostart/` und zeigt „nicht eingerichtet“, bis das Paket entfernt ist.

Ab 0.1.2: Nach einer **frischen** Neuinstallation (nicht nach einem Upgrade) schalten der Tray bzw. `airplayctl ensure`
die Abschaltung aus `airplayctl uninstall` selbst wieder ein; sonst hilft der Knopf „Wieder einschalten“ im Tray oder
`airplayctl install --yes`. `apt purge` entfernt auch `/var/lib/pipewire-airplay-gui`.

Ab 0.1.3: Neue Geräte werden nicht mehr mitten im Abspielen übernommen. Läuft etwas über AirPlay (auch pausiert),
zeigt der Tray die Leiste „Neue Geräte gefunden … Jetzt übernehmen“; sonst wird in Ruhe übernommen. Vor jedem
Neustart des Suchdienstes werden die eigenen Ausgänge getrennt und danach Standardausgang und Streams zurückgeholt.

Ab 0.1.4 (S3-15, ADR-0007): Das Paket bringt zusätzlich den **Systemdienst `pipewire-airplay-gui-counters`** mit und
schaltet ihn ein. Er legt die nftables-Tabelle `inet pwairplay` an, die nur zählt (nichts sperren, nichts
freigeben), und zwar nur die Pakete des eigenen Suchdienstes je Lautsprecher. Daraus zeigen Tray und
`airplayctl status` Übertragungsrate und ob der Empfänger noch antwortet. Der Dienst läuft als flüchtiger Benutzer
mit nur der Berechtigung `CAP_NET_ADMIN`. Ohne `nftables` startet er nicht; die Anzeige sagt dann „nicht verfügbar“.

```bash
systemctl status pipewire-airplay-gui-counters                 # läuft er?
sudo systemctl disable --now pipewire-airplay-gui-counters     # abschalten (Tabelle bleibt bis zum Entfernen)
sudo nft delete table inet pwairplay                           # Tabelle von Hand löschen (optional)
```

`apt remove` stoppt den Dienst und löscht Tabelle und `/run/pipewire-airplay-gui/traffic.json`.

---

## B) pipx (alle Distributionen)

**1. Systempakete** (Linux Mint 22 / Ubuntu 24.04 / Debian 12; andere Distributionen: Tabelle in
[packaging/README.md](packaging/README.md)):

```bash
sudo apt install pipx python3-gi python3-yaml gir1.2-glib-2.0 gir1.2-gtk-3.0 gir1.2-xapp-1.0 gir1.2-ayatanaappindicator3-0.1 avahi-daemon pulseaudio-utils pipewire-bin libpipewire-0.3-modules wireplumber
```

**2. Installieren und einrichten:**

```bash
pipx install --system-site-packages git+https://github.com/dajuly20/pipewire-airplay-gui@v0.1.3
airplayctl install --yes
```

`--system-site-packages` ist nötig, damit das Programm PyGObject (`gi`) aus der Distribution sieht. Den
Zähldienst für Übertragungsrate und Herzschlag (ab 0.1.4) installiert pipx bewusst nicht: Er braucht
Systemrechte und kommt nur aus dem `.deb`; ohne ihn zeigt das Tray „nicht verfügbar“. Meldet die
Shell `command not found`, einmal `pipx ensurepath` ausführen und ein neues Terminal öffnen.

**3. Aktualisieren:** `pipx install --force --system-site-packages git+https://github.com/dajuly20/pipewire-airplay-gui@v<neue-version>`,
danach bei „Config veraltet“ `airplayctl apply --yes`.

**4. Entfernen:**

```bash
airplayctl uninstall --yes
pipx uninstall pipewire-airplay-gui
```

---

## C) Klonen und `make install` (Entwicklungsstand)

Der heutige Stand richtet den eigenen **Suchdienst** ein und startet ihn sofort: Die AirPlay-Lautsprecher erscheinen
als Ausgänge (Namen `airplay.<id>`, kaputte Adressen repariert, Start mit 30 % Lautstärke). Er startet danach bei
jeder Anmeldung von selbst. Dazu gibt es `airplayctl check`, `status`, `apply`, `install`, `uninstall`, `hide` und `show`.
Dazu kommt ein erster **Tray** (`pipewire-airplay-gui`, Probestand): Menü mit „Jetzt läuft“, Pause/Abspielen,
Trennen, Ausgang wählen, Neu einlesen, Fenster öffnen (alle Ziele mit Diagnose, ★ = angezeigt); auf Cinnamon Linksklick = kleines Popup mit Lautstärke, Mausrad =
Lautstärke (höchstens 100 %). `airplayctl install --yes` legt den Autostart an und startet den Tray sofort, wenn eine
grafische Sitzung da ist. PipeWire wird bei keinem dieser Schritte neu gestartet, Ton
und Mikro laufen weiter.
Ein Hörtest über den neuen Suchdienst steht noch aus.

### C1. Klonen und `make install`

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
   PipeWire wird **nicht** neu gestartet; alte Ausgänge bleiben bis zum nächsten Rechnerstart (siehe C2).
   Ein erneutes `make install` ist harmlos: der laufende eigene Dienst bleibt, nur Änderungen werden übernommen.

**4. Ausprobieren:**

```bash
airplayctl --version
airplayctl status
```

Erwartet: `airplayctl 0.1.0` (oder neuer), danach eine Liste der AirPlay-Lautsprecher im Netz mit Adresse, Zustand und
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

### C2. Übergang bis zum nächsten Rechnerstart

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

### C3. Befehle im Überblick

| Befehl | Was es tut | Ändert etwas? |
|---|---|---|
| `airplayctl check [--json]` | Voraussetzungen, Suchdienst, alte Einrichtung, Firewall prüfen | nein |
| `airplayctl status [--json]` | Lautsprecher, Adressen, Ausgänge, Programme, Suchdienst anzeigen | nein |
| `airplayctl install [--yes] [--force]` | einrichten und starten | nur mit `--yes` |
| `airplayctl apply [--yes] [--force] [--quiet] [--json]` | Regeln neu erzeugen, nur den eigenen Suchdienst neu starten | nur mit `--yes` |
| `airplayctl uninstall [--yes] [--force] [--restore …] [--json]` | Einrichtung entfernen bzw. zurückholen | nur mit `--yes` |
| `airplayctl hide <id>… \| --direct [--yes] [--no-apply] [--force] [--json]` | Ziele ausblenden (kein Ausgang); `--direct` = nur Ziele über Music Assistant behalten | nur mit `--yes` |
| `airplayctl show <id>… \| --all [--yes] [--no-apply] [--force] [--json]` | ausgeblendete Ziele wieder einblenden | nur mit `--yes` |
| `airplayctl reconnect <id> [--if-zombie] [--json]` | hängenden AirPlay-Ausgang neu verbinden (z. B. nach Strom aus/Standby am Gerät), wartet bis 12 s; PipeWire und Suchdienst laufen weiter | ja |
| `airplayctl repair [--yes]` | Mikro/Ton reparieren **ohne** PipeWire-Neustart: misst alle Mikrofone (bis 5 s); liefert eines keine Samples, wird das Kartenprofil aus- und wieder eingeschaltet; alte Audio-Dienste von Chrome/Claude werden genau per PID beendet (starten von selbst neu). Ohne `--yes` nur Probelauf | nur mit `--yes` |
| `airplayctl restart-pipewire --yes` | **Notfall:** startet pipewire, pipewire-pulse und wireplumber neu (Ton und Mikro brechen kurz ab), danach automatisch `repair`. In der GUI nur nach Rückfrage | ja |

Lautsprecher ausblenden (kein Ausgang, z. B. nur noch die Wege über Music Assistant): `airplayctl hide --direct --yes`,
rückgängig mit `airplayctl show --all --yes`; gespeichert in `~/.config/pipewire-airplay-gui/settings.yaml`.
Ausblenden wirkt sofort ohne Neustart des Suchdienstes (nur die betroffenen Ausgänge verschwinden); Einblenden startet
den Suchdienst neu und wartet, solange irgendwo hörbarer Ton über AirPlay läuft (`--force` startet trotzdem).

Ohne `--yes` ist jeder ändernde Befehl ein Probelauf. `--force` heißt: auch dann, wenn gerade Ton über einen
betroffenen AirPlay-Ausgang läuft (der bricht dann kurz ab). Ausführlich mit Beispielausgaben: [README.md](README.md).

### C4. Aktualisieren und entfernen

```bash
git -C ~/git/pipewire-airplay-gui pull      # neue Version, wirkt sofort
airplayctl apply --yes                      # nur nötig, wenn status „Config veraltet“ meldet
cd ~/git/pipewire-airplay-gui && make uninstall   # Einrichtung + Programm entfernen
```

### C5. Alte Übergangslösung (nur noch zum Nachlesen)

Bis zum 05.12.2026 liefen die Lautsprecher über `setup-airplay.sh` aus
`~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay` (nicht in diesem Repo). Diese Lösung nimmt je
Lautsprecher nur die zuerst gemeldete Adresse und verliert dadurch Music Assistant, sobald es sich mit einer
Docker-Adresse meldet. `make install` entfernt sie automatisch, der neue Suchdienst ersetzt sie.

---

## D) Weitere Pakete (geplant)

> **Noch nicht verfügbar:** PPA, AUR, COPR, Flathub und Snap (Phase 3–4). Heute gibt es `.deb`, pipx und
> `make install` (Teil A–C). `airplayctl install` richtet Suchdienst und Tray-Autostart ein, installiert aber keine
> fehlenden Systempakete.

### D1. Paket installieren

Die Paketverwaltung zieht alle Abhängigkeiten (PipeWire-Module, Avahi, Python-GObject, Tray-Bibliothek) selbst nach.

| System | Befehl (geplant) |
|---|---|
| Linux Mint, Ubuntu, Debian | `sudo add-apt-repository ppa:dajuly20/pipewire-airplay-gui && sudo apt install pipewire-airplay-gui` |
| Arch, Manjaro, EndeavourOS | aus dem AUR: `pipewire-airplay-gui` |
| Fedora | `sudo dnf copr enable dajuly20/pipewire-airplay-gui && sudo dnf install pipewire-airplay-gui` |
| alle mit Flatpak | Flathub: `io.github.dajuly20.PipewireAirplayGui` (Store-Variante) |
| Ubuntu u. a. mit Snap | Snap Store (Store-Variante) |
| alle anderen | heute schon: pipx aus dem Git-Tag (Teil B); später auch `pipx install --system-site-packages pipewire-airplay-gui` von PyPI |

Die Store-Varianten (Flatpak, Snap) können AirPlay genauso, aber die Reparieren-Knöpfe für andere Programme
fehlen dort, weil die Sandbox das nicht erlaubt.

### D2. Einrichten

Wie beim `.deb` (Teil A) richtet jeder Benutzer einmal ein (geplant: mit einem Distributionspaket startet alles
von selbst bei der nächsten Anmeldung):

```bash
airplayctl check          # prüft alles, ändert nichts (PipeWire, Avahi, Module, Firewall, alte Einrichtung)
airplayctl install --yes  # richtet Suchdienst und Tray-Autostart ein, startet beides, entfernt eine alte Einrichtung
```

`airplayctl install` startet PipeWire nicht neu. Danach **läuft alles sofort** (Suchdienst und Tray, ohne Ab- und
Anmelden) und startet bei jeder Anmeldung von selbst. Ist noch eine alte Einrichtung im
Haupt-PipeWire aktiv, gilt bis zum nächsten Rechnerstart der Übergang aus C2.

### D3. Benutzen

- **Cinnamon:** Symbol in der Leiste anklicken → kleines Fenster mit „Jetzt läuft“, ⏸, Trennen, Lautstärke und
  der Liste der Lautsprecher.
- **KDE, XFCE, MATE, Budgie, GNOME (mit AppIndicator-Erweiterung):** Symbol anklicken → Menü mit ⏸ Pause,
  ⏏ Trennen und den Lautsprechern. Lautstärke im Fenster oder per Mausrad.
- Ein gewählter Lautsprecher wird Standardausgang. Neue Lautsprecher starten mit 30 % Lautstärke, mehr als 100 %
  gibt es nicht.

### D4. Entfernen

```bash
airplayctl uninstall --yes      # Tray beenden, AirPlay-Module entladen, Dateien entfernen (mit Sicherung)
sudo apt remove pipewire-airplay-gui   # bzw. das Gegenstück deiner Paketverwaltung
```

PipeWire wird nicht neu gestartet; andere Audio-Einstellungen bleiben unangetastet.

---

Nur AirPlay 1 (RAOP) wird unterstützt, kein AirPlay 2. Mehrere Räume synchron gehen über Gruppen in einem
Empfänger wie Music Assistant, nicht über dieses Programm.
