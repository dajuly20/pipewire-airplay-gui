# Live-Tests (Konzept Abschnitt 10)

Anleitungen für die Tests, die das System verändern oder Ton brauchen. **Nicht automatisch ausführen.**
Durchführung nur durch den Koordinator **mit Julian**; vorher fragen, ob gerade Musik/Meeting läuft.
Befehle mit `sudo` nur über die tmux-Pane-Bridge (`~/BashScripts/scripts/claude-run-in-pane.sh`).
Prozesse nie per Namensmuster beenden, immer per PID oder systemd-Unit.

Stand 2026-12-05. `airplay-discover.service` gibt es noch nicht; bis dahin steht
`raop-music-assistant.service` (eigener `pipewire -c …`-Prozess, gleiche Bauart) stellvertretend dafür.
Variable unten: `UNIT=raop-music-assistant.service` (später `pipewire-airplay-gui-discover.service`, ADR-0002).
Tests 8–15 und A1–A3 ergänzt am 2026-12-05 (Konzept Abschnitt 10 und ADR-0001…0004, Abschnitt „Erst durch Live-Tests
zu bestätigen“).

## Lautstärke-Regel für alle Tests mit Ton (Tests 1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 15)
**Leise beginnen.** Vor dem ersten Ton den Zielausgang auf 20 % setzen und den alten Wert notieren:
```bash
SINK=<node.name des Ausgangs>
wpctl get-volume "$(pw-dump | jq -r --arg n "$SINK" '.[]|select(.info.props["node.name"]==$n)|.id')"   # notieren
pactl get-sink-volume "$SINK"                                                                     # notieren
pactl set-sink-volume "$SINK" 20%
```
Hintergrund (gelesen am 2026-12-05 17:20): `raop_sink.music-assistant.lan` und „Onkyo TX-NR575E E6C195 | Music
Assistant“ stehen auf `channelVolumes` **1.95** (= 195 % linear, `wpctl` zeigt 1.25, `pactl` ca. 125 %). WirePlumber
merkt sich das in `~/.local/state/wireplumber/restore-stream` unter
`Audio/Sink:media.name:RAOP\sto\sOnkyo\sTX-NR575E\sE6C195\s|\sMusic\sAssistant` und setzt es beim nächsten Entstehen
des Ausgangs wieder. Der direkte Onkyo-Ausgang steht auf 1.0. `pactl … 20%` ist kubisch (linear ≈ 0.008), also
wirklich leise. Am Gerät (Onkyo-Display) zusätzlich die Lautstärke ablesen.
Achtung: Standard-Ausgang laut `~/.local/state/wireplumber/default-nodes` ist der **direkte Onkyo-Ausgang**; fällt ein
Ziel weg, kann der Ton dort landen (siehe Ergebnis Test 1). Den daher vor Tests mit Ton ebenfalls auf 20 % setzen.
Rückweg: alten Wert wieder setzen (`pactl set-sink-volume "$SINK" <alt>`), wenn Julian das will.

## Gemeinsame Hilfsbefehle (nur lesend)
```bash
# Zustand aller Sinks (Name, Zustand) aus pw-dump
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|[.id,.info.state,.info.props["node.name"],.info.props["node.description"]]|@tsv'
# Welche Streams spielen wohin
pactl list sink-inputs short; pactl list sinks short
# Dienste
systemctl --user status pipewire wireplumber pipewire-pulse "$UNIT" --no-pager
journalctl --user -u "$UNIT" --since "-10min" --no-pager
# MPRIS
busctl --user list | grep -i mpris
# Verbindung zum Lautsprecher (RTSP/TCP) besteht?
ss -tnp | grep -E ':(5000|7000|1064|7[0-9]{3})\b'
```

## Allgemeiner Rückweg (wenn Ton weg ist)
1. Status prüfen: `systemctl --user is-active pipewire wireplumber pipewire-pulse`.
2. Nur wenn **nicht** aktiv: Julian fragen, dann `systemctl --user start <unit>` (start, nicht restart).
3. Chrome-Ton tot: Chrome vollständig beenden und neu starten (Julian macht das selbst, Tabs werden wiederhergestellt).
4. Claude-Desktop-App ohne Ton: App beenden und neu starten (Julian).
5. ReSpeaker hängt (kein Mikro / falsches Profil): in `pavucontrol` → Konfiguration → ReSpeaker-Profil auf
   „Aus“ und wieder auf das vorherige Profil (heute `iec958-stereo` / Digitales Stereo), oder
   `pactl set-card-profile <karte> off` und danach `pactl set-card-profile <karte> <altes-profil>`
   (Karte/Profil vorher mit `pactl list cards short` und `pactl list cards | grep -A3 ReSpeaker` notieren).
6. Standardausgang zurück: `pactl set-default-sink alsa_output.pci-0000_00_1f.3.analog-stereo` (bzw. vorher notierten).

---

## Test 1 – Discover-Dienst neu starten, während ein AirPlay-Stream läuft
**Ziel:** Kommt der Stream nach dem Neustart des Discover-Prozesses auf denselben AirPlay-Ausgang zurück, oder landet
er (laut!) auf dem Laptop? Bestimmt, ob `apply` vorher pausieren/umleiten muss.

**Voraussetzungen:** Julian ist da, Lautsprecher (Onkyo über „Music Assistant (Onkyo, via LAN)“) an und leise.
Kein Meeting. Laptop-Lautsprecher **stumm** oder sehr leise (damit ein Rückfall nicht laut wird).

**Schritte:**
```bash
UNIT=raop-music-assistant.service
pactl get-default-sink                         # notieren
pactl get-sink-mute @DEFAULT_SINK@             # notieren
# 1. In Chrome etwas abspielen und per Lautstärkeregler auf "Music Assistant (Onkyo, via LAN)" legen
# 2. Ausgangszustand festhalten
pactl list sink-inputs short ; pw-dump > /tmp/t1-vorher.json
# 3. Nur diesen Dienst neu starten (nie pipewire selbst)
systemctl --user restart "$UNIT"
# 4. 15 s beobachten
for i in $(seq 1 15); do date +%T; pactl list sink-inputs short; sleep 1; done
pw-dump > /tmp/t1-nachher.json
```
**Erwartetes Ergebnis (eine von drei Varianten, alle dokumentieren):**
a) Stream springt auf Laptop/Standardausgang und bleibt dort → `apply` muss vorher pausieren oder umleiten.
b) Stream springt kurz um, kommt nach Neuentstehen des Sinks zurück (WirePlumber `restore-stream`).
c) Stream hängt ohne Ausgabe (verbunden mit nichts).

**Prüfbefehl:** `pactl list sink-inputs | grep -E 'Sink:|application.name'` + `pactl list sinks short`
(gehört die Sink-Nummer des Chrome-Inputs zu `raop_sink.music-assistant.lan`?). Hörprüfung durch Julian.
Neustartzeit: `journalctl --user -u "$UNIT" --since -2min`.

**Risiko:** gering bis mittel. Ton kann kurz aus dem Laptop kommen. Haupt-PipeWire bleibt unberührt.
**Rückweg:** Chrome-Tab pausieren, Stream in pavucontrol zurück auf den gewünschten Ausgang ziehen.
Dienst läuft nicht wieder an → `systemctl --user start "$UNIT"`, Log lesen.

---

## Test 2 – Haupt-PipeWire neu starten (Abhängigkeit des Discover-Dienstes)
**Ziel:** Startet der Discover-Dienst nach einem PipeWire-Neustart von selbst wieder (BindsTo/WantedBy), ohne
doppelte Ausgänge?

**Voraussetzungen:** **Ausdrückliches Ja von Julian** (harte Regel: Neustart des Haupt-PipeWire trennt Chrome und
Claude vom Ton, ReSpeaker hängt danach). Nichts spielt, kein Meeting, Chrome und Claude-App dürfen danach neu
gestartet werden. Am besten als letzter Test des Tages.

**Schritte:**
```bash
UNIT=raop-music-assistant.service
systemctl --user show "$UNIT" -p BindsTo -p WantedBy -p After -p ActiveEnterTimestamp -p MainPID
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|.info.props["node.name"]' | sort > /tmp/t2-vorher.txt
pactl list cards short > /tmp/t2-karten.txt ; pactl list cards | grep -A40 ReSpeaker | grep -E 'Name|Active Profile|Aktives Profil' >> /tmp/t2-karten.txt
# Neustart (nur nach Ja von Julian)
systemctl --user restart pipewire.service
# 20 s warten, dann:
systemctl --user is-active pipewire wireplumber pipewire-pulse "$UNIT"
systemctl --user show "$UNIT" -p ActiveEnterTimestamp -p MainPID -p NRestarts
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|.info.props["node.name"]' | sort > /tmp/t2-nachher.txt
diff /tmp/t2-vorher.txt /tmp/t2-nachher.txt
```
**Erwartetes Ergebnis:** alle vier Units `active`; `$UNIT` mit **neuer** MainPID und neuem ActiveEnterTimestamp;
Sink-Liste vorher = nachher (keine Duplikate, `raop_sink.music-assistant.lan` genau einmal).

**Prüfbefehl:** obiges `diff` leer; `pactl list sinks short | sort -k2 | uniq -d -f1` leer.

**Risiko:** **hoch** für laufende Apps (Chrome, Claude-App, Meeting), ReSpeaker-Profil kann hängen.
**Rückweg:** Allgemeiner Rückweg Punkte 3–6. Bleibt `$UNIT` inaktiv: `systemctl --user start "$UNIT"` und
Ergebnis „BindsTo reicht nicht, `WantedBy=pipewire.service` + `PartOf` prüfen“ notieren.

---

## Test 3 – Hörtest über reparierte Adressen
**Ziel:** Jeder Ausgang, der über eine reparierte Adresse entsteht, gibt wirklich Ton aus (bisher wurde keiner
angespielt). Ziele: „Küche | Music Assistant“, „sony-wohnzimmer | Music Assistant“, „Onkyo TX-NR575E E6C195 |
Music Assistant“, „Speaker Lars Boxen | Music Assistant“, „Küche“ (pi4).

**Achtung (Fixtures 2026-12-05):** MA meldet sich jetzt als `music.local` mit 172.17.0.1 (eigene docker0-Adresse)
bzw. 192.168.188.197. Reparierte Adresse daher vorher neu bestimmen, nicht .178 annehmen.

**Voraussetzungen:** reparierte Sinks existieren (nach `airplayctl apply` oder einer Test-Config für den
Discover-Prozess), Julian ist an den jeweiligen Lautsprechern bzw. hört sie, Lautstärke niedrig. Kein Meeting.

**Schritte (je Ziel):**
```bash
avahi-resolve -4 -n music.local ; avahi-resolve -4 -n pi4remoteAudioSink.local
pw-dump | jq -r '.[]|select(.info.props["node.name"]|tostring|startswith("raop_sink"))|[.id,.info.props["node.name"],.info.props["node.description"]]|@tsv'
SINK=<node.name aus der Liste>
# kurzer Testton, 3 s, leise (nur mit Julian!)
pw-play --target "$SINK" --volume 0.2 /usr/share/sounds/alsa/Front_Center.wav
# alternativ: paplay -d "$SINK" /usr/share/sounds/alsa/Front_Center.wav
```
**Erwartetes Ergebnis:** Ton nach ≤ 2–3 s (RAOP-Latenz) am richtigen Lautsprecher; Sink-Zustand geht auf
`running` und danach wieder `idle`/`suspended`. Kein Sink trägt `172.17.0.1`, `172.30.32.1` oder `fe80::` im Namen.

**Prüfbefehl:** währenddessen `pactl list sinks short | grep raop`, `ss -tn | grep <ip>` (TCP-Verbindung zur
reparierten IP besteht), `journalctl --user -u "$UNIT" --since -2min` (keine RTSP-Fehler). Ergebnis je Ziel in eine
Tabelle: Ziel · IP:Port · Ton ja/nein · Verzögerung.

**Risiko:** gering (kurzer leiser Ton). Ton am falschen Lautsprecher möglich.
**Rückweg:** `pw-play` endet selbst; sonst Strg+C im eigenen Terminal (nicht per Namensmuster beenden).

---

## Test 4 – Trennen bei Chrome-Stille-Stream
**Ziel:** Nach „Trennen“ (Stream auf stummen Laptop-Ausgang bzw. Null-Sink verschieben + MPRIS-Pause) ist der
Lautsprecher wirklich frei, d. h. andere Quellen (z. B. Music Assistant, Handy) können ihn sofort nutzen.

**Voraussetzungen:** Julian da. Chrome spielt auf einen RAOP-Ausgang, dann in Chrome pausieren → Chrome hält einen
Stille-Stream offen (Sink bleibt RUNNING). Zweite Quelle bereit (MA-App oder Handy-AirPlay auf dasselbe Gerät).

**Schritte:**
```bash
pactl list sink-inputs short                       # Chrome-Input-ID = IN, Sink = RAOP
ss -tn | grep <lautsprecher-ip>                    # Verbindung besteht
# Null-Ausgang anlegen (nur für den Test, Modul-ID notieren)
NULLMOD=$(pactl load-module module-null-sink sink_name=airplay_panel_null sink_properties=device.description=airplay-panel-null)
pactl move-sink-input <IN> airplay_panel_null
gdbus call --session --dest org.mpris.MediaPlayer2.chromium.instance<PID> --object-path /org/mpris/MediaPlayer2 --method org.mpris.MediaPlayer2.Player.Pause
sleep 10
ss -tn | grep <lautsprecher-ip>
pactl list sinks short | grep raop
```
**Erwartetes Ergebnis:** RAOP-Sink geht auf IDLE/SUSPENDED, TCP-Verbindung zum Lautsprecher ist nach ≤ 10 s weg,
zweite Quelle kann den Lautsprecher sofort übernehmen (Hörprüfung).

**Prüfbefehl:** `ss -tn | grep <ip>` leer; `pactl list sinks short | grep <raop-sink>` zeigt `SUSPENDED`/`IDLE`.
Zum Vergleich auch Variante „nur auf Laptop-Ausgang stumm verschieben“ testen.

**Risiko:** gering. Null-Sink bleibt sonst als Ausgang übrig; Chrome-Ton kann auf dem Null-Sink „verschwinden“.
**Rückweg:** `pactl unload-module $NULLMOD`; Chrome-Stream in pavucontrol auf den gewünschten Ausgang ziehen.

---

## Test 5 – Chrome mit zwei Tabs, die Ton machen
**Ziel:** Wie eindeutig ist die Zuordnung Stream → MPRIS-Player, wenn Chrome zwei tönende Tabs hat? Entscheidet,
wann Play/Pause ausgegraut wird.

**Voraussetzungen:** Julian da, Lautstärke niedrig, zwei Tabs mit Ton (z. B. SoundCloud + YouTube), beide auf
den Laptop-Ausgang oder einen RAOP-Ausgang.

**Schritte (nur lesen, außer dem Abspielen durch Julian):**
```bash
busctl --user list | grep -i mpris                 # wie viele Chrome-Player? (instance<PID> ein- oder mehrfach?)
for n in $(busctl --user list | awk '/mpris/{print $1}'); do
  echo "== $n"
  gdbus call --session --dest $n --object-path /org/mpris/MediaPlayer2 --method org.freedesktop.DBus.Properties.Get org.mpris.MediaPlayer2.Player PlaybackStatus
  gdbus call --session --dest $n --object-path /org/mpris/MediaPlayer2 --method org.freedesktop.DBus.Properties.Get org.mpris.MediaPlayer2.Player Metadata
done
pw-dump | jq '.[]|select(.info.props["media.class"]=="Stream/Output/Audio")|{id:.id,app:.info.props["application.name"],pid:.info.props["application.process.id"],media:.info.props["media.name"]}'
ps -o pid,ppid,comm -p <stream-pid>                 # Elternkette bis Browser-PID
```
Danach je einen Tab pausieren und erneut lesen. Bitte die Ausgaben als neue Fixtures sichern
(`tests/fixtures/chrome-two-tabs-*.txt|json`).

**Erwartetes Ergebnis:** dokumentieren: ein MPRIS-Player (nur aktiver Tab) oder mehrere; ein Stream je Tab oder
ein gemeinsamer; ob `media.name` den Tab erkennen lässt. Erwartung laut Konzept: nicht eindeutig → ausgegraut.

**Prüfbefehl:** die obigen Ausgaben; Zuordnung per Prozessbaum (Stream-PID ≠ Browser-PID, Eltern = Browser).
**Risiko:** keins (nur lesen). **Rückweg:** Tabs pausieren.

---

## Test 6 – Tray in GNOME, KDE, XFCE (VM)
**Ziel:** Zeigt StatusNotifier/AppIndicator das Symbol samt Menü, Mittelklick und Mausrad überall?

**Voraussetzungen:** Prototyp des Trays (Phase 2) bzw. Minimal-Skript mit AyatanaAppIndicator3; VMs (z. B. Fedora
Workstation = GNOME, Kubuntu/Fedora KDE, Xubuntu = XFCE) in GNOME Boxes/virt-manager/Proxmox. **Kein Audio nötig.**
GNOME: Erweiterung „AppIndicator and KStatusNotifierItem Support“ einmal ohne, einmal mit testen.

**Schritte (in der VM):**
```bash
# Abhängigkeiten laut Konzept Abschnitt 6 installieren (in der VM, nicht am Laptop)
python3 -c "import gi; gi.require_version('AyatanaAppIndicator3','0.1'); from gi.repository import AyatanaAppIndicator3; print('ok')"
busctl --user list | grep -i -E 'StatusNotifierWatcher|kde.StatusNotifier'
python3 -m airplay_panel.tray --demo     # bzw. Minimal-Skript
```
**Erwartetes Ergebnis:** Symbol sichtbar, Menü öffnet, Farbwechsel (grau/türkis/orange) sichtbar, Mittelklick/Mausrad
je Desktop notieren. GNOME ohne Erweiterung: kein Symbol, Programm erkennt fehlenden Watcher und zeigt Hinweis.

**Prüfbefehl:** `busctl --user list | grep StatusNotifierWatcher` (Watcher vorhanden?), Screenshot je Desktop.
**Risiko:** keins am Laptop. **Rückweg:** VM-Snapshot zurücksetzen.

---

## Test 7 – Discover-Prozess als Kindprozess aus Flatpak bzw. striktem Snap
**Ziel:** Reichen PipeWire-Socket- und Avahi-Rechte ohne „classic“, damit ein aus der Sandbox gestarteter
`pipewire -c airplay-discover.conf` RAOP-Ausgänge im Haupt-Graphen anlegt?

**Voraussetzungen:** Test-Flatpak/-Snap mit Store-Variante (Phase 3). Am besten in einer VM; am Laptop nur mit Julian,
weil zusätzliche RAOP-Sinks entstehen (Duplikate zu raop-discover im Haupt-PipeWire und zu `$UNIT`).
Flatpak-Rechte laut Konzept 8: `--filesystem=xdg-run/pipewire-0`, `--system-talk-name=org.freedesktop.Avahi`,
`--talk-name=org.mpris.MediaPlayer2.*`. Snap: `audio-playback`/`pipewire`, `avahi-observe`, `network-observe`.

**Schritte:**
```bash
flatpak run --command=sh <app-id> -c 'ls -l $XDG_RUNTIME_DIR/pipewire-0; pipewire -c airplay-discover.conf' &
# bzw. snap run --shell <snap> -c '...'
sleep 15
pw-dump | jq -r '.[]|select(.type=="PipeWire:Interface:Client")|[.id,.info.props["application.name"],.info.props["pipewire.access"]//"",.info.props["application.process.id"]]|@tsv'
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|.info.props["node.name"]' | grep raop
journalctl --user --since -2min | grep -i -E 'avahi|raop|denied|apparmor'
```
**Erwartetes Ergebnis:** Client mit `pipewire.access=flatpak` (bzw. snap) erscheint; RAOP-Sinks entstehen; keine
AppArmor/portal-Ablehnung. Falls Avahi per CLI nicht geht: dokumentieren, dass Discover über D-Bus laufen muss.

**Prüfbefehl:** Sinks aus dem Sandbox-Client sichtbar (`client.id` des Sinks = Sandbox-Client); ein kurzer Hörtest
nur mit Julian (wie Test 3).
**Risiko:** mittel am Laptop (Duplikat-Sinks, ggf. falscher Standardausgang), keins in der VM.
**Rückweg:** Sandbox-Prozess über **seine PID** beenden (`kill <PID>` aus `flatpak ps` bzw. `snap`-Ausgabe, nie per
Namensmuster) → Sinks verschwinden; `pactl get-default-sink` prüfen und ggf. zurücksetzen.

---

## Test 8 – Erstes Verbinden: mit welcher Lautstärke kommt der Onkyo?
**Ziel:** Klären, welche Lautstärke beim ersten Verbinden am Gerät ankommt (Sink-Wert, von WirePlumber
wiederhergestellter Wert, Gerätewert) und ob der Lautstärke-Schutz (ADR-0001 8, `volume.start_percent` 30 %) wirkt,
bevor Ton fließt. Zusätzlich: hält das Mausrad den Deckel (`wpctl set-volume --limit`, ADR-0004)?

**Voraussetzungen:** Julian sitzt am Onkyo und liest das Display ab. Kein Meeting. Onkyo an, Eingang NET.
Lautstärke-Regel oben beachten: **jeder** Onkyo-Ausgang vorher auf 20 %.

**Schritte:**
```bash
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|select(.info.props["node.name"]|test("Onkyo|music"))|[.id,.info.props["node.name"],(.info.params.Props[0].channelVolumes|tostring)]|@tsv'
grep -i onkyo ~/.local/state/wireplumber/restore-stream          # gemerkte Werte notieren (1.95 erwartet)
SINK=raop_sink.Onkyo-TX-NR575E-E6C195.local.192.168.188.173.5000  # direkter Weg zuerst
pactl set-sink-volume "$SINK" 20%
pactl get-sink-volume "$SINK"
# Julian: Onkyo-Display ablesen (Ruhezustand)
pw-play --target "$SINK" /usr/share/sounds/alsa/Front_Center.wav
# Julian: Display während/nach dem Ton ablesen; ändert der Onkyo seine Lautstärke beim Verbinden?
pactl get-sink-volume "$SINK"
# danach dasselbe mit "Onkyo TX-NR575E E6C195 | Music Assistant" (Sink-Name aus pw-dump) – gemerkt ist dort 1.95!
# Nach Phase 1 zusätzlich: Ausgang neu entstehen lassen (apply) und prüfen, ob airplayctl 30 % setzt, BEVOR gespielt wird
```
**Erwartetes Ergebnis:** RAOP überträgt die Lautstärke per `SET_PARAMETER volume` (dB, -30…0; -144 = stumm).
20 % am Sink → Onkyo deutlich leiser als im Ruhezustand oder bleibt bei seinem eigenen Wert (dokumentieren, welche
Variante). Werte über 100 % (1.95) werden vom Gerät gekappt (0 dB) und erzeugen zusätzlich digitale Verstärkung →
Grund für den Deckel. Nach Phase 1: der Startwert steht vor dem ersten Ton und WirePlumber überschreibt ihn nicht
mit 1.95 aus `restore-stream`.

**Prüfbefehl:** `pactl get-sink-volume "$SINK"` vor/nach dem Ton gleich; `grep -i onkyo
~/.local/state/wireplumber/restore-stream` zeigt nach dem Test den neuen Wert; Display-Wert des Onkyo (Julian) in die
Ergebnistabelle: Weg · Sink-% · Onkyo-Display vorher · während · nachher.

**Risiko:** mittel (Lautstärke). Durch 20 % + kurzer Systemton begrenzt. Änderung des gemerkten Werts in
`restore-stream` ist dauerhaft (gewollt: leiser).
**Rückweg:** `pw-play` endet selbst; Onkyo am Gerät leiser drehen; alten Wert per `pactl set-sink-volume` nur auf
Wunsch zurück.

---

## Test 9 – Ziel verschwindet während der Wiedergabe
**Ziel:** Wohin springt der Ton, wenn ein Ausgang während der Wiedergabe wegfällt, und wie lange ist er dort hörbar?
Entscheidet `on_target_lost` (ADR-0003: Vorschlag `pause`) und ob ein Parkplatz nötig ist (Test 14).

**Voraussetzungen:** Julian da. Lautstärke-Regel: Zielausgang **und** Standard-Ausgang (direkter Onkyo laut
`default-nodes`) **und** Laptop-Lautsprecher auf 20 % bzw. stumm. Ziel: ein Gerät, das Julian ausschalten kann,
z. B. „Küche“ (pi4) oder „sony-wohnzimmer“. Zwei Varianten: (a) Gerät **sauber** abmelden (pi4: `shairport-sync`
bzw. Dienst auf dem pi4 stoppen, sendet mDNS-Goodbye), (b) **Stecker ziehen** (kein Goodbye).

**Schritte:**
```bash
SINK=<node.name des Ziels>; pactl set-sink-volume "$SINK" 20%
# Chrome spielt leise auf $SINK (Julian schiebt den Tab per Lautstärkeregler dorthin)
( for i in $(seq 1 120); do date +%T.%N | cut -c1-12; pactl list sink-inputs short; pactl list sinks short | grep -E 'raop|alsa_output.pci'; sleep 1; done ) > /tmp/t9-verlauf.txt 2>&1 &
# Julian: Gerät aus (Variante a oder b), Uhrzeit notieren
journalctl --user -u pipewire --since -3min -o short-precise --no-pager | grep -i -E 'raop|rtsp'
```
**Erwartetes Ergebnis:**
- (a) Goodbye: raop-discover entfernt den Ausgang innerhalb von Sekunden; WirePlumber verschiebt Chrome auf den
  Standard-Ausgang (heute: **direkter Onkyo**, also ein anderer Lautsprecher!) bzw. den Laptop. Ton dort hörbar bis
  Chrome pausiert wird (heute: dauerhaft, es gibt noch keinen Verlust-Schutz).
- (b) Stecker: Ausgang bleibt bestehen (mDNS-Eintrag läuft erst nach TTL ab, bis zu 75 min), Ton geht ins Leere,
  Journal füllt sich mit `mod.raop-sink: error sending control packet: -9` (1/s je Ausgang) und
  `got connection error -32` → genau das Muster aus `fixtures/journal-raop.json`. Kein Verschieben.
- Mit Phase 1 (`on_target_lost: pause`): Chrome wird per MPRIS pausiert, Ton auf dem Ersatz-Ausgang ≤ 1 s.

**Prüfbefehl:** `/tmp/t9-verlauf.txt` (Zeitpunkt, zu dem der Sink-Eintrag verschwindet bzw. der Input den Sink
wechselt); `journalctl … | grep -c 'control packet'` in Variante b; Hördauer am Ersatz-Lautsprecher (Julian, Sekunden).

**Risiko:** mittel: Ton kann unerwartet auf einem anderen Lautsprecher (Onkyo direkt) erscheinen. Journal läuft in
(b) voll, bis das Gerät wieder an ist oder der Ausgang verschwindet.
**Rückweg:** Chrome pausieren; Gerät wieder einschalten; Hintergrundschleife endet nach 120 s von selbst (nicht per
Namensmuster beenden, ggf. `kill %1` in derselben Shell).

---

## Test 10 – IPv6-Meldung zuerst, per Regel verworfen: entsteht der IPv4-Ausgang trotzdem?
**Ziel:** Bestätigen, dass die erzeugten Regeln (ADR-0002 2, Regeln 1/2 **ohne** `raop.ip.version`, mit festem
`raop.ip`) auch dann einen IPv4-Ausgang mit 192.168.188.77 erzeugen, wenn die fe80-Meldung der Küche zuerst kommt.
Heute läuft die Küche im Haupt-PipeWire als **fe80-Ausgang** (`raop_sink.pi4remoteAudioSink.local.fe80::…`), und das
Journal zeigt `Could not connect to fe80::2483:29ca:123c:88e4:7000: Das Argument ist ungültig` (fehlende Scope-ID).

**Voraussetzungen:** Test 11 bestanden (Discover-Prozess mit Regeln läuft als Test-Unit). Küche (pi4) an.
Lautstärke-Regel für den Hörteil.

**Schritte:**
```bash
avahi-browse -rtp _raop._tcp | grep -i pi4          # Reihenfolge/Protokolle der Meldungen ansehen
# Test-Unit 3× neu starten (nur die Test-Unit aus Test 11, nie pipewire.service), jeweils danach:
systemctl --user restart airplay-test-discover.service ; sleep 8
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|select(.info.props["node.name"]|test("kueche|pi4";"i"))|[.id,.info.props["node.name"],.info.props["client.id"]]|@tsv'
pw-dump | jq -r '.[]|select(.type=="PipeWire:Interface:Module")|select(.info.name|test("raop-sink"))|.info.args|tostring' | grep -i pi4
```
Für den IPv6-zuerst-Fall gezielt: Julian startet den Dienst auf dem pi4 neu, während der Test-Discover läuft
(pi4 meldet sich neu; die WLAN-IPv6-Meldung kommt erfahrungsgemäß als eine der ersten).

**Erwartetes Ergebnis:** aus dem Test-Prozess genau **ein** Ausgang `airplay.kueche` mit `raop.ip = 192.168.188.77`
(im Modul-args), kein Ausgang mit `fe80` aus dem Test-Prozess, auch nach jedem der Neustarts. Kurzer Hörtest
(20 %) mit `pw-play --target airplay.kueche …` gibt Ton.

**Prüfbefehl:** obige `pw-dump`-Abfragen: Anzahl Treffer mit Client des Test-Prozesses = 1, `raop.ip` = .77.
`journalctl --user -u airplay-test-discover --since -5min | grep -i fe80` leer.

**Risiko:** gering (nur Test-Unit, Doppel-Ausgänge neben dem Haupt-PipeWire sind erwartet).
**Rückweg:** `systemctl --user stop airplay-test-discover.service`.

---

## Test 11 – raop-discover im eigenen Prozess
**Ziel:** Bisher ist nur raop-**sink** im eigenen Prozess bewiesen (`raop-music-assistant.service`). Prüfen, dass
raop-**discover** mit erzeugten `stream.rules` in einem eigenen `pipewire -c` läuft: Regeln mit `!~` wirken,
`node.name`/`node.description` aus `stream.props` kommen im Haupt-Graphen an, keine Duplikate innerhalb des
Prozesses, und ob `airplay.config.hash` aus `context.properties` am Client sichtbar ist (ADR-0002 1).

**Voraussetzungen:** Julian da. Config `discover.conf` erzeugt (nach Phase 1 per `airplayctl apply --dry-run` bzw.
`airplayctl discover ensure-config`, sonst von Hand nach ADR-0002 2) unter einem **absoluten Pfad außerhalb** des
PipeWire-Suchpfads, z. B. `~/.local/state/pipewire-airplay-gui/discover.conf`. Doppelte Ausgänge neben dem
Haupt-PipeWire (raop-discover läuft dort noch) sind **erwartet**; Standard-Ausgang vorher notieren.

**Schritte:**
```bash
CONF=$HOME/.local/state/pipewire-airplay-gui/discover.conf
pactl get-default-sink                                                 # notieren
# Start als transiente Unit (sauberer Stopp über den Unit-Namen, kein kill nach Muster)
systemd-run --user --unit=airplay-test-discover --property=Restart=no /usr/bin/pipewire -c "$CONF"
sleep 10
systemctl --user show airplay-test-discover -p MainPID -p ActiveState -p NRestarts
P=$(systemctl --user show airplay-test-discover -p MainPID --value)
pw-dump | jq -r --argjson p "$P" '.[]|select(.type=="PipeWire:Interface:Client")|select(.info.props["application.process.id"]==$p)|{id,props:.info.props}'
pw-dump | jq -r '.[]|select(.info.props["media.class"]=="Audio/Sink")|select(.info.props["airplay.managed"]==true or (.info.props["node.name"]|startswith("airplay.")))|[.id,.info.props["node.name"],.info.props["node.description"],.info.props["airplay.target.id"]//"",.info.props["client.id"]]|@tsv'
journalctl --user -u airplay-test-discover --since -2min --no-pager
```
**Erwartetes Ergebnis:** Unit `active`, `NRestarts=0`, MainPID stabil über ≥ 3 s. Ein Client mit dieser PID.
Für jedes sichtbare Ziel genau **ein** Ausgang aus diesem Prozess; Regel-1-Ziele heißen `airplay.<id>` mit
`node.description` = Anzeigename (Umlaut „Küche“ korrekt); ausgeblendete Ziele (`hide`) fehlen; kein Ausgang mit
172.17.0.1/fe80. `airplay.config.hash`: dokumentieren, ob er in den Client-Props steht (wenn nein, gilt ADR-0002 3.9
ohne Hash). Kurzer Hörtest auf **einem** `airplay.*`-Ausgang mit 20 % (Lautstärke-Regel).

**Prüfbefehl:** zweite `pw-dump`-Abfrage: keine doppelten `node.name`; `| awk -F'\t' '{print $2}' | sort | uniq -d`
leer. `pactl get-default-sink` unverändert.

**Risiko:** mittel: zusätzliche Ausgänge, WirePlumber könnte einen davon zum Standard machen.
**Rückweg:** `systemctl --user stop airplay-test-discover` (Ausgänge verschwinden); `pactl set-default-sink <alt>`.

---

## Test 12 – Migration: alte raop-discover.conf + neuer Dienst
**Ziel:** Gibt es doppelte Ausgänge, wenn alt (raop-discover im Haupt-PipeWire, `~/.config/pipewire/pipewire.conf.d/`)
und neu gleichzeitig laufen? Verhindert `discover may-start` den Start? Lässt sich das alte Modul zur Laufzeit mit
`pw-cli destroy` entfernen (ADR-0002 5, Schritt 3)?

**Voraussetzungen:** Julian da. Phase 1 (`airplayctl discover may-start`) bzw. Test 11 bestanden. Nichts spielt.
**Kein** Neustart des Haupt-PipeWire in diesem Test (Schritt 4 der Migration ist Test 2 bzw. Julians Entscheidung).

**Vorab gelesen (2026-12-05 17:20, `pw-dump`):** Modul `libpipewire-module-raop-discover` hat **id 29**,
`permissions: ["r","m"]` (alle raop-Module so), Clients haben `r,w,x,m`. Das Modul gehört dem Haupt-PipeWire selbst.

**Schritte:**
```bash
pw-dump | jq -c '.[]|select(.type=="PipeWire:Interface:Module")|select(.info.name|test("raop"))|{id,permissions,name:.info.name}'
ls -l ~/.config/pipewire/pipewire.conf.d/ /etc/pipewire/pipewire.conf.d/ 2>/dev/null
# a) Sperre: neuer Dienst darf nicht starten, solange alt läuft
airplayctl discover may-start; echo rc=$?
# b) Laufzeit-Entfernung versuchen (ID frisch aus pw-dump, Name muss libpipewire-module-raop-discover sein)
ID=$(pw-dump | jq -r '.[]|select(.type=="PipeWire:Interface:Module" and .info.name=="libpipewire-module-raop-discover")|.id')
pw-cli destroy "$ID"; echo rc=$?
pw-dump | jq -r '.[]|select(.type=="PipeWire:Interface:Module")|.info.name' | grep -c raop
# c) nur falls b) wider Erwarten klappt: Ausgänge des alten Moduls weg? Dann Test-Unit aus Test 11 starten und
#    auf Duplikate prüfen.
```
**Erwartetes Ergebnis:**
- a) `may-start` endet mit rc ≠ 0 (Altlast erkannt), Dienst startet nicht.
- b) **`pw-cli destroy` wird abgelehnt**, weil der Client auf dem Modul nur `r, m` hat (kein `w`/`x`): Fehlermeldung
  in der Art `Operation not permitted` (EPERM) bzw. `error … destroy … -1`; Modul und seine raop-sink-Ausgänge
  bleiben. Folge für die Migration: Schritt 4 (angekündigter Neustart / nächste Anmeldung).
- Falls b) **doch** klappt: Modul und alle seine raop-sink-Ausgänge verschwinden ohne Neustart → im ADR vermerken.

**Prüfbefehl:** rc und Text von `pw-cli destroy`; Anzahl `raop`-Module vorher/nachher gleich; `pactl list sinks
short | grep -c raop` gleich.

**Risiko:** gering, solange b) abgelehnt wird. Klappt b), verschwinden die alten AirPlay-Ausgänge im Haupt-PipeWire
bis zum nächsten PipeWire-Start (laufende AirPlay-Wiedergabe würde verschoben, deshalb „nichts spielt“).
**Rückweg:** keiner nötig bei Ablehnung. Bei Erfolg: Test-Unit aus Test 11 starten (liefert die Ausgänge neu) bzw.
mit Julian die nächste Anmeldung abwarten; **kein** eigenmächtiger PipeWire-Neustart.

---

## Test 13 – Standby/Aufwachen, WLAN↔LAN-Wechsel während Wiedergabe
**Ziel:** Wird nach Aufwachen bzw. Schnittstellenwechsel neu aufgelöst (ADR-0002 6: Avahi, `Gio.NetworkMonitor`,
logind `PrepareForSleep`) und läuft die Wiedergabe weiter? Besonderheit Laptop: Kabel (`enx5c857e3ef31e`, .3) und WLAN
(`wlp147s0`, .121) im selben Netz; MA meldet über Kabel 172.17.0.1, über WLAN .197.

**Voraussetzungen:** Julian da, Lautstärke-Regel, Chrome spielt leise auf einen AirPlay-Ausgang (Onkyo direkt und,
nach Phase 1, `airplay.*`). Standby/Kabel macht Julian selbst (Deckel bzw. Stecker), nicht per Befehl.

**Schritte:**
```bash
ip -br addr show enx5c857e3ef31e wlp147s0 ; ip route get 192.168.188.173
( for i in $(seq 1 180); do date +%T; ip route get 192.168.188.173 | head -1; pactl list sink-inputs short; pactl list sinks short | grep raop; sleep 1; done ) > /tmp/t13.txt 2>&1 &
# Variante A: Julian zieht das LAN-Kabel (WLAN bleibt), wartet 60 s, steckt es wieder ein
# Variante B: Julian klappt den Deckel zu (Standby), 2 min warten, aufwachen
journalctl --user -u pipewire --since -10min -o short-precise --no-pager | grep -i -E 'raop|rtsp'
journalctl --user -u airplay-test-discover --since -10min --no-pager   # bzw. die echte Unit nach Phase 1
avahi-browse -rtp _raop._tcp | grep -c '^='
```
**Erwartetes Ergebnis:**
- A: Route zu .173 wechselt auf `wlp147s0`; der RTSP/TCP-Strom kann abreißen (`got connection error -32`), der
  Ausgang bleibt, Ton nach kurzer Pause zurück oder bleibt weg (dokumentieren). Avahi-Meldungen über das Kabel
  verschwinden (`-`), die über WLAN bleiben. Nach Phase 1: `monitor` löst nach 3 s Entprellung neu auf; `apply` nur,
  wenn sich die Regeln ändern und nichts spielt.
- B: nach dem Aufwachen `error -32` im Journal, ggf. Flut `error sending control packet: -9` (wie im Fixture), bis
  der Ausgang neu verbindet. Nach Phase 1: Neuauflösung nach `PrepareForSleep(false)` sichtbar im Log.

**Prüfbefehl:** `/tmp/t13.txt` (Zeitpunkte Routenwechsel, Sink-Zustand, ob der Input den Sink wechselt);
`journalctl … | grep -c 'control packet'` (sollte nach Rückkehr nicht weiter steigen).

**Risiko:** mittel: Ton kann auf einem anderen Ausgang landen; Journal-Flut. Standby unterbricht alles auf dem Laptop.
**Rückweg:** Kabel wieder einstecken; Chrome pausieren/neu auf den Ausgang ziehen. Hört die Flut nicht auf: Julian
schaltet den Lautsprecher kurz aus/an, bzw. (nur mit Ja) Test-Unit neu starten.

---

## Test 14 – Parkplatz/Null-Sink aus einem Client-Prozess: wird das Ziel gemerkt?
**Ziel:** Grundlage für „Trennen“ und „nur jetzt“ vs. „immer so“ (ADR-0001 8, ADR-0003, WirePlumber 0.4.17): Merkt
sich WirePlumber den Parkplatz als Ziel des Programms (`restore-stream`), und was passiert, wenn der Parkplatz-Prozess
endet? Lässt sich das Gemerkte wieder löschen?

**Voraussetzungen:** Julian da. Chrome spielt leise (Lautstärke-Regel) auf einen AirPlay-Ausgang. Kein Meeting.

**Schritte:**
```bash
cp ~/.local/state/wireplumber/restore-stream /tmp/t14-restore-vorher
cp ~/.local/state/wireplumber/default-nodes /tmp/t14-default-vorher
# Parkplatz als Node eines eigenen Clients: lebt nur, solange pw-cli läuft (object.linger=false)
# In einem EIGENEN Terminal interaktiv starten (ein einmaliger "pw-cli create-node" endet sofort und nimmt den
# Node mit) und dort eingeben:
#   pw-cli
#   create-node adapter { factory.name=support.null-audio-sink node.name=airplay.park node.description="AirPlay Parkplatz" media.class=Audio/Sink audio.position=[FL FR] object.linger=false }
#   (pw-cli offen lassen = Parkplatz lebt)
IN=$(pactl list sink-inputs short | awk '/chrom|Chrome/{print $1; exit}'); echo $IN
pactl move-sink-input "$IN" airplay.park
sleep 2; diff /tmp/t14-restore-vorher ~/.local/state/wireplumber/restore-stream
# Parkplatz beenden: pw-cli im eigenen Terminal mit "quit" verlassen (nicht per Namensmuster)
sleep 3; pactl list sink-inputs short ; diff /tmp/t14-restore-vorher ~/.local/state/wireplumber/restore-stream
# Variante "nur jetzt": danach das gemerkte Ziel löschen (so wie ADR-0001 8 es vorhat) und Chrome neu starten lassen
pw-metadata -n default 0 | grep -i target
```
**Erwartetes Ergebnis:**
- Nach `move-sink-input` schreibt WirePlumber für Chrome einen `target.node`/`target.object`-Eintrag in
  `restore-stream` (0.4.17: `restore-target` ist standardmäßig an) → **„immer so“ ist der Normalfall**, „nur jetzt“
  braucht aktives Löschen.
- Endet der Parkplatz-Prozess, verschwindet `airplay.park`; Chrome wird auf den Standard-Ausgang verschoben (heute
  Onkyo direkt!) und spielt dort, falls nicht pausiert → Parkplatz nur zusammen mit MPRIS-Pause einsetzen.
- Startet Chrome später neu, landet sein Stream auf dem gemerkten Ziel, falls vorhanden, sonst Standard.

**Prüfbefehl:** `diff` von `restore-stream` (welche Schlüssel, z. B. `Output/Audio:application.name:Google Chrome`);
`pactl list sink-inputs` nach dem Ende des Parkplatzes; Hörprüfung, wo Ton erscheint.

**Risiko:** mittel: Chrome-Ton kann auf dem Standard-Ausgang hörbar werden; `restore-stream` wird dauerhaft geändert.
**Rückweg:** Chrome pausieren; Chrome-Stream in pavucontrol auf den gewünschten Ausgang ziehen; `restore-stream`
**nicht** per Hand zurückkopieren, solange WirePlumber läuft (es überschreibt die Datei) – stattdessen gemerktes Ziel
durch erneutes Verschieben setzen oder später mit Julian bereinigen.

---

## Test 15 – Ein zweites Gerät spielt schon auf denselben Lautsprecher
**Ziel:** Was meldet PipeWire bzw. der Lautsprecher, wenn er schon belegt ist (Handy per AirPlay oder Music Assistant
auf den Onkyo)? Wie antwortet das Gerät auf `OPTIONS` im belegten Zustand, und stört `OPTIONS` die laufende Sitzung
nicht (ADR-0001: `Reachability.BUSY`)?

**Voraussetzungen:** Julian da, zweites Gerät (Handy/MA) spielt leise auf den Onkyo. Lautstärke-Regel für den
Laptop-Ausgang (20 %).

**Schritte:**
```bash
# 1) OPTIONS-Probe im Ruhezustand und während das Handy spielt (nur lesend, ein Request)
printf 'OPTIONS * RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: pipewire-airplay-gui-test\r\n\r\n' | timeout 3 nc 192.168.188.173 5000; echo rc=$?
# Julian: hört man beim Handy-Ton einen Aussetzer? (OPTIONS darf die Sitzung nicht stören)
# 2) Laptop spielt zusätzlich auf denselben Lautsprecher
SINK=raop_sink.Onkyo-TX-NR575E-E6C195.local.192.168.188.173.5000; pactl set-sink-volume "$SINK" 20%
pw-play --target "$SINK" /usr/share/sounds/alsa/Front_Center.wav; echo rc=$?
journalctl --user -u pipewire --since -1min -o short-precise --no-pager | grep -i -E 'raop|rtsp'
pw-dump | jq -r --arg n "$SINK" '.[]|select(.info.props["node.name"]==$n)|[.info.state,.info.error]|@tsv'
```
**Erwartetes Ergebnis:** OPTIONS: `RTSP/1.0 200 OK` auch im belegten Zustand (Belegt-Zustand erst bei ANNOUNCE/SETUP
sichtbar) oder `453 Not Enough Bandwidth`/`503` – dokumentieren. Laptop-Ton: entweder **übernimmt** der Onkyo (Handy
bricht ab, typisch für AirPlay 1) oder raop-sink bekommt einen Fehler (`mod.raop-sink: error …` im Journal,
Node-Zustand `error` bzw. bleibt `idle`). Kein Absturz von PipeWire.

**Prüfbefehl:** Antwortzeile der OPTIONS-Probe; Journalzeilen; Node-`state`/`error`; Hörprüfung (wer spielt danach?).
**Risiko:** gering bis mittel: Handy-Wiedergabe kann abbrechen; Systemton am Onkyo.
**Rückweg:** Handy neu verbinden; nichts am Laptop nötig (`pw-play` endet selbst).

---

## Test A1 – Avahi-Signal-Wettlauf (50× `airplayctl status`)
**Ziel:** Ohne `ServiceBrowserPrepare` können Avahi-Signale vor der Antwort auf `ServiceBrowserNew` kommen; der Puffer
aus ADR-0001 2 soll das abfangen. 50 Läufe müssen dieselbe Zielzahl liefern.
**Hinweis (Fixture `avahi-dbus.txt`, 17:19):** Avahi 0.8 am Laptop hat **`org.freedesktop.Avahi.Server2`** mit
`ServiceBrowserPrepare` u. a. (API 516). Der Test gilt also für den Puffer-Weg; ob Server2 genutzt wird, entscheidet
der Architekt.

**Voraussetzungen:** Phase 1 (`airplayctl status --json`). Nur lesend, keine Audio-Änderung → darf auch ohne Julian
laufen, aber Netz muss stabil sein (keine Geräte an/aus währenddessen).

**Schritte:**
```bash
for i in $(seq 1 50); do airplayctl status --json | jq '[.targets|length, ([.targets[]|.id]|sort|join(","))]|@tsv' -r; done | sort | uniq -c
avahi-browse -rtp _raop._tcp | awk -F';' '/^=/{print $4}' | sort -u | wc -l    # Vergleich
```
**Erwartetes Ergebnis:** genau **eine** Zeile mit Anzahl 50 (immer gleiche Ziele), Zielzahl = Anzahl eindeutiger
Dienstnamen aus `avahi-browse` (abzüglich `hide`).
**Prüfbefehl:** obige `uniq -c`-Ausgabe. **Risiko:** keins. **Rückweg:** keiner.

---

## Test A2 – Kindprozess endet mit dem Tray-Programm; Waisen-Schutz nach `kill -9`
**Ziel:** Im child-Modus (ADR-0002 1b) endet der Discover-`pipewire` mit dem Tray-Programm (`setpriv --pdeathsig TERM`
bzw. `prctl`), und der Waisen-Schutz (`$XDG_RUNTIME_DIR/pipewire-airplay-gui/discover-child.json`) beendet beim
nächsten Start **genau** die alte PID. Lehre vom 2026-12-05: ein verwaister Test-pipewire lief eine Stunde mit 100 % CPU.

**Voraussetzungen:** **nur in einer Wegwerf-Sitzung** (VM oder zweiter Benutzer), nicht in Julians laufender Sitzung.
Phase 2 (Tray-Programm mit `discovery.backend: child`).

**Schritte:**
```bash
PIPEWIRE_AIRPLAY_GUI_TRAY=window pipewire-airplay-gui &    # bzw. Tray-Start laut Paket; PID merken:
TRAY=$!; sleep 8
cat $XDG_RUNTIME_DIR/pipewire-airplay-gui/discover-child.json
CHILD=$(jq -r .pid $XDG_RUNTIME_DIR/pipewire-airplay-gui/discover-child.json)
ps -o pid,ppid,etimes,cmd -p "$CHILD"
# a) normales Beenden: Tray über Menü "Beenden" schließen
sleep 4; ps -p "$CHILD" || echo "Kind weg"
# b) harter Tod: Tray neu starten, dann gezielt per PID
kill -9 "$TRAY"; sleep 4; ps -o pid,ppid,stat,cmd -p "$CHILD" || echo "Kind weg (pdeathsig)"
# c) ohne setpriv: in der VM setpriv aus dem PATH nehmen (z. B. PATH ohne /usr/bin-Kopie bzw. Paket-Schalter),
#    Schritt b wiederholen
# d) Waisen-Schutz: Kind künstlich überleben lassen (Variante c ohne prctl, falls möglich), Tray erneut starten
pipewire-airplay-gui & sleep 8; ps -p "$CHILD" || echo "alte PID beendet"; cat $XDG_RUNTIME_DIR/pipewire-airplay-gui/discover-child.json
```
**Erwartetes Ergebnis:** a) und b): Kind nach ≤ 3 s weg. c): mit `prctl`-Rückfall ebenso. d): beim Neustart wird
**nur** die PID aus der Datei beendet, wenn `starttime` (Feld 22 in `/proc/<pid>/stat`), `exe` = pipewire und der
Config-Pfad passen; ein fremder `pipewire` mit gleicher PID-Nummer bzw. anderem Config-Pfad bleibt unberührt
(gegenprobe: Datei mit falscher `starttime` von Hand schreiben → Datei wird gelöscht, nichts beendet).
**Prüfbefehl:** `ps -p <CHILD>`; `pgrep -a -f discover.conf` nur zum **Lesen**; neue `discover-child.json` hat neue PID.
**Risiko:** keins am Laptop (Wegwerf-Sitzung). **Rückweg:** VM-Snapshot; Reste gezielt per PID beenden.

---

## Test A3 – Cinnamon: Popup-Lage (Variante A) und `get_state` bei Cinnamon-Neustart
**Ziel:** ADR-0004 3: Das eigene Popup erscheint bei Panel unten/oben/links/rechts und auf mehreren Monitoren an der
richtigen Stelle; nach einem Neustart von Cinnamon erkennt das Programm den XApp-Zustand neu (kein totes Symbol,
ggf. Rückfall auf B oder Fenster, ADR-0004 2).

**Voraussetzungen:** Julian an seinem Cinnamon (Mint 22.3) mit Dock-Monitoren; Phase 2 (Variante A). Panel-Umbau und
Cinnamon-Neustart macht Julian selbst (Rechtsklick Panel → „Panel bearbeiten“ bzw. `Strg+Alt+Esc`). Kein Ton nötig.

**Schritte:**
```bash
echo $XDG_CURRENT_DESKTOP
python3 -c "import gi; gi.require_version('XApp','1.0'); from gi.repository import XApp; print(XApp.StatusIcon.any_monitors())"
PIPEWIRE_AIRPLAY_GUI_TRAY=a pipewire-airplay-gui &   # bzw. normaler Start; PID merken
# Julian: Panel unten → Linksklick, Screenshot; Panel oben/links/rechts → je Linksklick, Screenshot
# Julian: Symbol auf Monitor 1 und 2 (je Panel) anklicken
# Julian: Cinnamon neu starten (Strg+Alt+Esc), 10 s warten, Symbol erneut anklicken
journalctl --user --since -5min --no-pager | grep -i -E 'pipewire-airplay|xapp|statusicon'
```
**Erwartetes Ergebnis:** Popup liegt vollständig auf dem Monitor des Symbols, am Panel ausgerichtet, nicht über das
Panel hinaus. Nach Cinnamon-Neustart: Symbol erscheint von selbst wieder (`state-changed`), Linksklick öffnet das Popup;
falls XApp vorübergehend keine Unterstützung meldet, Rückfall auf B bzw. Fenster und danach zurück auf A.
**Prüfbefehl:** Screenshots je Panel-Lage/Monitor; Programm läuft nach Cinnamon-Neustart noch (`ps -p <PID>`), Log ohne
Traceback.
**Risiko:** gering (Cinnamon-Neustart schließt keine Programme, kann aber Applets kurz entfernen).
**Rückweg:** Panel-Lage zurückstellen (Julian); Programm über das Menü beenden und neu starten.

## Ergebnisse
### 2026-12-05 16:27 – Test 1 (nebenbei, Koordinator)
Anlass: Music Assistant war umgezogen (.178 → .197); `raop-music-assistant.service` per
`setup-airplay.sh --no-restart --ma-host 192.168.188.197 --ma-port 7331` neu gestartet, während der Claude-App-Stream
(kein Ton, nur offener Kanal) auf `raop_sink.music-assistant.lan` lief.
- Während des Neustarts hat WirePlumber den Stream auf **einen anderen AirPlay-Ausgang** (Onkyo direkt, IDLE) verschoben,
  **nicht** auf den Laptop.
- Nach dem Neustart war der Ausgang wieder da und der Stream **von selbst zurück** auf `raop_sink.music-assistant.lan`.
- `setup-airplay.sh` meldete im Ergebnis-Block den Ausgang noch als fehlend (bekannter Befund: `sleep 2` zu kurz).
Folgerung: Ein Neustart des Discover-Prozesses unterbricht nur kurz; der Ersatz-Ausgang ist zufällig. Bei echter Musik
kann der Ton also kurz aus einem anderen Lautsprecher kommen → „Schutz bei Verlust“ muss auch beim eigenen Neustart greifen
(vorher pausieren oder Streams gezielt parken).

### 2026-12-05 18:08 – Deinstallation der alten Einrichtung (statt Test 12, mit Julian)
- `airplayctl uninstall --yes`: Legacy-Unit, raop-discover.conf, raop-music-assistant.conf entfernt, gesichert unter
  `~/.local/state/pipewire-airplay-gui/backup/20261205-180816`, rc=0.
- `airplayctl uninstall --restart-pipewire --yes`: 6 Einträge default-nodes, 9 restore-stream bereinigt, Neustart
  stop wireplumber → Dateien → restart pipewire pipewire-pulse → start wireplumber; Sicherung `…/20261205-180826`, rc=0.
- Danach: pipewire/pipewire-pulse/wireplumber aktiv, 0 RAOP-Ausgänge, Standard = alsa_output.pci-…analog-stereo,
  keine raop-Reste in WirePlumber-Dateien, ReSpeaker liefert Pegel (peak 8268) ohne Profil-Trick.
- Offen: Chrome und Claude-App müssen neu gestartet werden (Julian). `--restore` live noch nicht getestet.

### 2026-12-05 19:30–19:48 – Hörtest Onkyo über Music Assistant (S2-4, mit Julian)
- 19:30 Testton an `airplay.onkyo-tx-nr575e-e6c195-music-assistant`: MA meldet „Streaming to Onkyo via RAOP“.
- 19:32:36 pavucontrol geöffnet → alle AirPlay-Ausgänge verbinden sich (Pegelanzeige liest jeden Ausgang mit):
  MA startet Sitzungen für Sony und Lars' Boxen, 19:32:39 „Onkyo ended the AirPlay session (another sender took over)“.
  Danach blieb die Laptop→MA-Verbindung offen, aber stumm; weitere Testtöne lösten in MA nichts aus. (MA-Protokoll in UTC.)
- Radio direkt aus MA auf dem Onkyo: hörbar (Weg MA→Onkyo ok).
- pavucontrol geschlossen (Julians OK, exakte PID), Standardausgang kurz auf den Dock-Ausgang → alle AirPlay-Ausgänge
  SUSPENDED, Verbindungen getrennt.
- 19:47:31 Testton: Verbindung steht, MA startet aber nicht (2 s nach Ende der alten Sitzung).
- 19:48:13 Testton: MA „Playback started“ → „Streaming to Onkyo via RAOP“; **Julian hört den Ton.** Standardausgang zurück.
- PipeWire-PIDs unverändert, kein Neustart. Folgepunkt S2-7 im BACKLOG.

### 2026-12-05 20:16 – `airplayctl uninstall --yes --force` (S2-11, vormals S2-9, Julian)
- PipeWire-, pipewire-pulse-, WirePlumber-PIDs unverändert (kein Neustart). Tray, Suchdienst, Autostart,
  discover.conf entfernt; Standardausgang vorher auf `alsa_output.pci-…`, Chrome dorthin gewandert.
- **Befund:** `pw-cli destroy` auf die Modul-IDs 29 (raop-discover) und 39/46/51 (raop-sink) lief mit Exit 0, aber
  **ohne Wirkung**: Module und Ausgänge raop_sink.Onkyo (48), pi4 (50), sony (53) blieben. `pw-cli info 29`:
  Rechte `r--m-` (Modul-Objekte für Clients nicht zerstörbar); Nodes 48 und interne Clients 47: `rwxm-`.
  uninstall meldete fälschlich „[erledigt] entladen“ → behoben (neu lesen; „[nicht möglich]“, Rechte schon im
  Probelauf).

### 2026-12-05 20:2x – `pw-cli destroy` auf die raop_sink-Nodes (Koordinator von Hand)
- Nodes 48/50/53 des Haupt-Daemons zerstört: Ausgänge sofort weg, PipeWire-PIDs unverändert, Standard blieb lokal.
- Modul-Objekte 39/46/51 und raop-discover 29 bleiben bis zum nächsten Start (`r--m-`); eine TCP-Verbindung zu Sony
  192.168.188.70:1064 blieb offen.
- Folge (Julian: „Das soll beim Uninstall weg sein“): uninstall zerstört die RAOP-Nodes des Haupt-Daemons (geprüft,
  mit Grant auf genau diese IDs), ADR-0006 ergänzt. Live-Wiederholung mit dem neuen Code offen.

### 2026-12-05 ~20:35 – make install nach uninstall (Koordinator, Julians OK)
- `make install` rc ok, Tray startet sofort (rote Note), Suchdienst läuft; PipeWire-PIDs unverändert.
- Fehler: Übergangsmodus nahm Onkyo direkt, Küche, Sony direkt aus (gemerkte `legacy_served` aus state.json), obwohl
  uninstall deren alte Ausgänge entfernt hatte → Ziele fehlten ganz. Fix: nur *aktuelle* Ausgänge des alten Moduls zählen.
- Danach `airplayctl apply --yes`: 6 Ausgänge `airplay.*` (Onkyo, Küche, Sony direkt + Onkyo/Sony/Lars über MA), je 30 %.

### 2026-12-05 20:32 – make uninstall mit neuem Code (Julian)
- Alles weg: Tray beendet, Suchdienst inaktiv, Autostart entfernt, `airplayctl` deinstalliert, keine `airplay.*`/`raop_sink.*`
  mehr im Mixer (Julian bestätigt). Sicherung `backup/20261205-203240`.
- PipeWire-PIDs unverändert (1103412/1103415/1103414), Laptop-Ausgang spielt weiter.
