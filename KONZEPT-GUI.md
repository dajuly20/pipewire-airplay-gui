# Konzept 2.1: PipeWire AirPlay GUI (RAOP) – pipewire-airplay-gui + airplayctl

Stand 2026-12-05 · löst `KONZEPT-GUI-v1.md` ab · Grundlage: v1, `REVIEW-2026-12-05.md`, drei externe
KI-Reviews und Tests am Laptop (julian-Precision-7560-3000, Mint 22.3, PipeWire 1.0.5)
Mockups (Design-Canvas, privat): https://claude.ai/artifact/S1kncVRcULN2PaS4nbGMHT

## 0. Entscheidungen (Julian, 2026-12-05)
| Frage | Entscheidung |
|---|---|
| Oberfläche | Tray-Symbol + kleines Fenster, **auf Cinnamon zu Hause**, aber auf jedem Linux mit PipeWire lauffähig |
| Zielsysteme | alle Distributionen mit PipeWire, nicht nur Mint |
| Music Assistant | **wird nicht eingebunden.** MA ist für das Programm nur ein AirPlay-Ziel wie jedes andere |
| setup-airplay.sh | bleibt vorerst als Ideengeber; seine Aufgaben übernimmt `airplayctl install` automatisch, inklusive Abhängigkeitsprüfung |
| Name | **PipeWire AirPlay GUI (RAOP)**; technisch `pipewire-airplay-gui` (Ordner, Repo, Paket, Tray-Programm), `airplayctl` (Kommandozeile), `pwairplay` (Python-Modul). Store-Name ggf. später anpassen („AirPlay“ ist Apple-Marke) |
| Lizenz | GPL-3.0 |
| Ausblenden | ausgeblendete Ziele werden gar nicht erst als Ausgang angelegt |
| Ziel wählen | macht den Lautsprecher zum **System-Standardausgang** (wie heute) |
| Programm umstellen | gilt **nur jetzt**; „immer so“ ist ein bewusstes Häkchen und wird angezeigt |
| Fremde Netze | Geräte erscheinen **überall automatisch** als Ausgänge |
| Adresswechsel | Tray startet den Suchprozess **selbst neu, wenn nichts auf AirPlay spielt**; sonst Hinweis mit Knopf |
| Mindestversion | **PipeWire 1.0** (Mint 22, Ubuntu 24.04, Debian 13, Fedora, Arch, Tumbleweed) |
| App-ID | `io.github.dajuly20.PipewireAirplayGui` |
| Lautstärke | Obergrenze fest **100 %**, nicht einstellbar höher; Mausrad in Variante B = Lautstärke mit Deckel |
| Bei Zielverlust | vorläufig pausieren, endgültig nach Live-Test 9 |
| **MUSS: Ton und Mikro brechen nie weg** | Julian 05.12.: „das darf im finalen nicht mehr passieren“. **Kein Codepfad** (install, uninstall, apply, Regeln, GUI) startet pipewire, pipewire-pulse oder wireplumber neu. AirPlay-Suche läuft nur als eigener Prozess (`pipewire -c …` in eigener User-Unit), Änderungen = nur diese Unit neu starten. Migration aus pipewire.conf.d ohne Neustart (Datei weg, die laufenden alten Ausgänge bis zum nächsten Rechnerstart dulden, neuer Dienst wartet; ADR-0005 §3); ist ein Neustart unvermeidbar: nur nach ausdrücklicher Rückfrage und danach automatisch Chrome/Claude-Audio neu verbinden (Audio-Hilfsprozesse mit Startzeit vor dem Neustart, per PID + Binärpfad) und USB-Mikro-Profil zurücksetzen mit Pegelprüfung. Ein Test verbietet Restart-Aufrufe im Code. |
| Notfall-Neustart | Julian 05.12.: **nur nach ausdrücklicher Rückfrage** (Dialog mit deutlicher Warnung), nie automatisch, nie in install/uninstall/apply. Einziger erlaubter Codepfad, gekapselt und vom Test gesondert geprüft. **Julian 06.12.: Knopf gewollt** („so schnell wie möglich … ist ja schrecklich“), nur Klick + Rückfrage: `airplayctl restart-pipewire --yes` (einziger Pfad `control/emergency.py` mit `AudioRestartPermit`), danach automatisch `repair`. Tray-Automatik, apply, install, uninstall, ensure rufen ihn nie auf (ADR-0005 Nachtrag 0.1.2) |
| Mikro/Ton reparieren | Julian 06.12. (ReSpeaker hing bei 0 Samples ohne Neustart): `airplayctl repair [--yes]` **ohne** Neustart: Mikro-Pegel messen (wartet bis 5 s auf echte Daten), nur bei „keine Samples“/„digitale Null“ Kartenprofil aus/an + Standard-Mikro + laut; alte Audio-Dienste von Chrome/Claude genau per PID beenden. GUI: Knopf mit Plan als Rückfrage |
| Reparatur nach fremdem Neustart | **mit Rückfrage** per Benachrichtigung („Ton in Chrome und Claude getrennt – jetzt reparieren?“) |
| Linger | bleibt an; Umstieg wirkt nach dem nächsten Rechnerstart, bis dahin laufen die alten Ausgänge ohne Duplikate weiter |
| **Automatisch starten** | Julian 05.12.: Nach der Installation **läuft es sofort** (Suchdienst + Tray, ohne Ab-/Anmelden) und startet **bei jeder Anmeldung** von selbst. pipx: `airplayctl install` macht `systemctl --user enable --now` für den **eigenen** Dienst (kein PipeWire-Neustart) und startet den Tray losgelöst; Autostart über `~/.config/autostart/`. Pakete (.deb/.rpm/AUR): Dienst global aktiviert (`/usr/lib/systemd/user`, `dh_installsystemduser`), Tray über `/etc/xdg/autostart/`; ob der laufenden Sitzung sofort gestartet werden kann, klärt der release-paketierer, sonst startet der Tray beim ersten Aufruf aus dem Menü und richtet den Rest ein. Flatpak/Snap: beim ersten Start Autostart über das Background-Portal anfragen. |
| Tray | **A auf Cinnamon** (XApp-Statussymbol, eigenes Popup mit Reglern), **B überall sonst** (AppIndicator-Textmenü mit Symbolen, ohne Lauter/Leiser); ohne Tray-Host öffnet das Fenster |

## 0a. Änderungen 2.1 (Review Claude 2026-12-05, am Laptop nachgeprüft)
Übernommen; Details landen in den ADRs (Überarbeitung S1-2b):
1. **Feste Ausgangsnamen:** jede Regel setzt `node.name = airplay.<ziel-id>` und `node.description`. Sonst ist jeder
   Adresswechsel für WirePlumber ein neues Gerät (belegt: tote `d5369777…172.30.32.1`-Einträge in default-nodes).
2. **`raop.ip` in jeder Regel ausdrücklich setzen**, auch bei gültigen Zielen; sonst gewinnt die zuerst fertige Meldung
   (Küche: mal fe80, mal .77). Auffangregel für Unbekannte nur IPv4.
3. **Alle Adressen sammeln** über Avahi per D-Bus (nicht avahi-browse parsen; ein Codepfad auch für Flatpak).
4. **Erreichbarkeit per `OPTIONS * RTSP/1.0`** statt nur TCP; **„belegt“** als eigener Zustand (zu testen).
5. **Wiedererkennung über mehrere Merkmale** (Name ohne Präfix, Port, Rechnername, Präfix; ≥ 2 Treffer). Regeln ohne
   Treffer in der Diagnose zeigen; von Hand gesetzte Adressen ebenfalls prüfen.
6. **WirePlumber merkt sich Umleitungen** (`restore-target = true`): nach Trennen/Parken das gemerkte Ziel löschen;
   „nur jetzt“ vs. „immer so“ siehe Abschnitt 0.
7. **Schutz bei Verlust:** WirePlumber verschiebt sofort, das Panel kommt danach. Erst messen (wohin, wie lange
   hörbar), dann entscheiden, ob ein Parkplatz nötig ist.
8. **Lautstärke-Schutz:** neue Ziele mit Startlautstärke (z. B. 30 %) anlegen, Regler bei 100 % deckeln, Hörtests leise
   beginnen. Belegt: mehrere RAOP-Ausgänge stehen auf 100–125 %.
9. **apply:** Erfolg = Prozess läuft + Config geladen; fehlende Ausgänge (Standby) nur Warnung. Nur neu starten, wenn die
   erzeugte Config sich geändert hat. apply kennt den eigenen Verlust-Schutz. Sperre gegen gleichzeitiges apply,
   atomisch schreiben.
10. **Migration:** ~~zur Laufzeit entladen (`pw-cli destroy`), sonst angekündigter PipeWire-Neustart~~ – ersetzt
    durch ADR-0005: Module sind nicht entladbar (Rechte `r, m`), ein Neustart ist verboten (Abschnitt 0, MUSS).
    Datei umbenennen, das laufende Modul bis zum nächsten Rechnerstart dulden, neuer Dienst bis dahin gesperrt.
11. **Neu auflösen** auch nach dem Aufwachen (logind) und bei Netzwechsel (NetworkManager).
12. **Fehler aus dem Journal lesen:** raop-sink meldet Abbrüche nur dort (heute 8773× „error sending control packet“,
    Ausgänge zeigten „suspended“).
13. **Tray:** AppIndicator-Menüs können keine Regler/Knöpfe → Vergleich A/B, Entscheidung offen. Ohne Tray-Host Fenster
    öffnen. Zustand auch über Form/Punkt (einfarbige Symbole). Mittelklick nicht für Trennen (Cinnamon: stumm).
14. **Technik:** `pw-dump --monitor` statt pw-mon; PyGObject 3.48 → Gio.Subprocess + async D-Bus im GLib-Loop statt
    Threads; gettext (de/en) von Anfang an; Dienst nach Vorlage `filter-chain.service` (BindsTo, Slice=session.slice);
    Kindprozess-Modus auch als Rückfall ohne systemd; MPRIS-Zuordnung zusätzlich über `pipewire.sec.pid`/App-ID
    (Flatpak-Apps); Firewall-Prüfung in check; PipeWire-Mindestversion festlegen; Nutzer-Config und Programmzustand
    in getrennten Dateien (Kommentare bleiben erhalten); `install` und `check` getrennt.
15. Neue Live-Tests: siehe Abschnitt 10, Tests 8–15.

## 1. Was es ist, was es nicht ist
**Ist:** ein kleines Werkzeug, das AirPlay-Lautsprecher im Netz zuverlässig als PipeWire-Ausgänge bereitstellt,
kaputte Adressen selbst repariert, zeigt, was wohin spielt, und die typischen Pannen mit einem Knopf behebt.

**Ist nicht:** kein eigener Soundserver, kein Multiroom-Sync, keine Musikbibliothek, keine Fernbedienung für
Music Assistant oder andere Dienste. **Nur AirPlay 1** (RAOP), weil PipeWire nur das senden kann. Das reicht für
shairport-sync, Music Assistant, die meisten AV-Receiver und alles, was „AirPlay“ ohne „2“ kann. Das steht so
auch in Oberfläche und README.

## 2. Architektur
```
 pipewire-airplay-gui (GTK3 + StatusNotifier/AppIndicator)        airplayctl (CLI, auch per SSH)
          │                                                         │
          └──────────────┬──────────────────────────────────────────┘
                         ▼
               airplay (Python-Bibliothek, kein GTK)
   lesen:  pw-dump (JSON) · avahi-browse/avahi-resolve · ip route · D-Bus/MPRIS
   schalten: pactl / wpctl · systemctl --user · D-Bus/MPRIS
                         │ schreibt Config, startet nur diesen Dienst neu
                         ▼
   airplay-discover.service  = eigener Prozess `pipewire -c airplay-discover.conf`
   (raop-discover + erzeugte stream.rules) → legt Ausgänge im Haupt-Graphen an
                         │
                         ▼
   Haupt-PipeWire / WirePlumber   ← wird nie angefasst oder neu gestartet
```
- **Eigener Discover-Prozess:** bewiesen, dass er ohne `PIPEWIRE_REMOTE` o. Ä. seine Ausgänge im Haupt-Graphen
  anlegt (läuft heute schon so für den Music-Assistant-Ausgang). Ein Neustart betrifft nur AirPlay-Streams, nie
  Chrome-, Meeting- oder Mikrofon-Ton. Ersetzt `raop-discover.conf` im Haupt-PipeWire, `raop-music-assistant.*`
  und damit den heutigen PipeWire-Neustart bei der Einrichtung.
- **Bibliothek zuerst:** Oberfläche und CLI rufen dieselben Funktionen auf. Die Oberfläche blockiert nie, alles
  Langsame läuft im Hintergrund.
- **Lesen mit `pw-dump`, schalten mit `pactl`/`wpctl`.** `airplayctl status --json` gibt denselben Zustand aus,
  den die Oberfläche zeigt (auch nutzbar für Desklets, Polybar, Skripte, Claude).

## 3. Adressen automatisch reparieren (allgemein, ohne Wissen über einzelne Geräte)
Problem: Manche Geräte melden sich mit einer Adresse, die vom Rechner aus nicht erreichbar ist
(Docker-Netz `172.30.32.1` bei Music Assistant, IPv6 `fe80::…` ohne Schnittstelle bei der Küche).

**Erkennen** (je gemeldetem Ziel):
1. IPv6 link-local (`fe80::`) → unbrauchbar für raop-sink.
2. `ip route get <ip>` geht über das Standard-Gateway, obwohl die Adresse privat ist (RFC1918) → nicht im LAN.
   Beispiel heute: `172.30.32.1 via 192.168.188.1` = falsch, `192.168.188.178 dev enx…` = richtig.
3. Die Adresse gehört dem Rechner selbst oder einem **eigenen** Netz (Docker-/Bridge-Schnittstellen, hier 172.17–172.24):
   `ip route get` liefert `local … dev lo` oder eine Bridge/veth → falsch. Live passiert am 2026-12-05: Music
   Assistant meldete nach einem Umzug 172.17.0.1, die eigene docker0-Adresse des Laptops.

**Reparieren:** den Rechnernamen aus der Meldung per mDNS auflösen (`avahi-resolve -4 -n <host>`) und die
erste Adresse nehmen, die die Prüfung besteht. Getestet: `d5369777-music-assistant.local → 192.168.188.178` (vor dem Umzug), danach
`music.local → 192.168.188.197`, `pi4remoteAudioSink.local → 192.168.188.77`. Lehre: **feste Adressen veralten**
(der alte Extra-Dienst zeigte nach dem Umzug ins Leere). Deshalb wird bei jedem Start und auf Knopfdruck neu aufgelöst.
Jedes Ziel kann mehrfach kommen (je Netzwerkschnittstelle, IPv4/IPv6) → Zusammenführen über Rechnername + Port. Mehrere gültige Kandidaten → Oberfläche fragt nach, statt zu raten.
Kein Treffer → Ziel bleibt sichtbar mit „nicht erreichbar“ und dem Knopf „Adresse von Hand eintragen“.

**Umsetzung:** `airplayctl apply` erzeugt daraus `stream.rules` für raop-discover, je Rechnername genau eine
Regel, die sich mit den anderen ausschließt (Lehre aus dem Test: überlappende Regeln erzeugen Duplikate).
Die Auflösung wird bei jedem `apply` und auf Knopfdruck „Neu einlesen“ wiederholt, damit ein Adresswechsel
nicht still alles kaputt macht.

## 4. Konfiguration und Zustand
**Eine Datei für bewusste Entscheidungen:** `~/.config/pipewire-airplay-gui/config.yaml`. Gefundene Geräte werden
**nicht** hineingeschrieben, nur was der Nutzer festlegt.
```yaml
version: 1
discovery:
  enabled: true
  ipv4_only: true
  repair_addresses: auto        # auto | ask | off
rules:
  hide:   [ "*Lars Boxen*" ]    # Platzhalter erlaubt, nie nur exakter Name
  rename: { "Onkyo TX-NR575E*| Music Assistant": "Wohnzimmer (Weiterleitung)" }
  address: { "d5369777-music-assistant.local": "192.168.188.178" }   # nur bei „von Hand“ oder bestätigtem Vorschlag
targets:                        # Ziele, die nicht per mDNS kommen
  - id: testbox
    name: Testbox
    ip: 192.168.188.99
    port: 5000
preferences:
  default_target: auto          # Ziel-ID oder auto (= zuletzt benutzt)
  on_target_lost: pause         # pause | laptop
  latency_ms: {}                # optional je Ziel, sonst raop-Standard
```
Ziele bekommen eine **stabile ID** aus Rechnername + Port (nicht aus dem Anzeigenamen, der Präfixe wie
`E17DAC19ED2C@` enthält, die sich ändern können).

**Zustand (nur im Speicher, getrennte Dimensionen):**
| Dimension | Werte | Quelle |
|---|---|---|
| gefunden | ja / nein / von Hand | avahi |
| Adresse | ok / repariert / unbrauchbar | Route + avahi-resolve |
| erreichbar | ja / nein / unbekannt | TCP-Verbindung zum Port |
| Ausgang | fehlt / bereit / Pause / streamt / Fehler | pw-dump (SUSPENDED / IDLE / RUNNING) |
| Programme | Liste der Apps auf diesem Ziel | pw-dump (Streams) |
| Wiedergabe | spielt / pausiert / unbekannt | MPRIS, nur bei eindeutiger Zuordnung |

Die Oberfläche fasst das zu **einem** Etikett zusammen (streamt · Pause · bereit · nicht erreichbar) und zeigt
die Einzelheiten in der Diagnose.

## 5. Bedienung
**Tray** (StatusNotifier/AppIndicator: läuft in Cinnamon über den vorhandenen `xapp-sn-watcher`, in KDE, XFCE,
MATE, Budgie direkt, in GNOME mit der AppIndicator-Erweiterung)
- Symbolfarbe: grau = nichts aktiv, türkis = streamt, orange = Ziel nicht erreichbar / Dienst-Fehler.
- „Jetzt läuft“: Ziel, Titel, Programm, Play/Pause, **Trennen**, Lautstärke.
- Liste der Ziele (Favoriten zuerst), „Fenster öffnen“, „Kein Ton? Reparieren“.
- Mittelklick = Trennen, Mausrad = Lautstärke des aktiven Ziels (wo der Desktop das unterstützt).
- **Stand 05.12. (S2-13, Julian):** Tray-Symbol = **rote Note** (Zustand über Zeichen: Wellen, Balken, ×, !);
  Mittelklick trennt **nicht** (Cinnamon: stumm). Popup Variante A nach Mockup „V2-Tray“: Kopf mit Logo (teal
  Bildschirm + Dreieck, `data/icons/pipewire-airplay-gui-logo.svg`), „AirPlay · n Ziele · AirPlay 1“, Karte
  „Jetzt läuft“ (grün = streamt, orange = Pause, grau = nichts aktiv, farbig bei Fehler/nicht erreichbar) mit
  runder Pause-Taste, „Trennen“-Pille und Regler mit %, darunter „Ausgang wählen“ (● ★ Name, Adresse, Zustands-Chip,
  aktive Zeile hervorgehoben), unten „Alle Ziele …“ / „Kein Ton? Diagnose …“. ★ = angezeigt (S2-9). Variante B
  bleibt Textmenü.

**Fenster** mit vier Bereichen: **Ziele** · **Programme** (welche App spielt wohin, umstellen) · **Regeln**
(Adressen, Ausblenden, Umbenennen, eigene Ziele) · **Diagnose** (Prüfungen, Reparieren, Ereignisse).
Umsetzung S2-10 nach Mockup „V2-Ziele/-Programme/-Regeln/-Diagnose“: dunkle Kopfleiste mit Logo, Navigation links
(unten PipeWire-Version, AirPlay 1 (RAOP), Dienst), Ziele-Tabelle (Punkt · Ziel · Wiedergabe · Lautstärke ·
Standard · ★); Abweichungen: Adresse unter dem Namen, Knopf „als Standard“ statt Radio, ★ = angezeigt.

**Wiedergabe-Knöpfe**
- **Play/Pause:** MPRIS `PlayPause` an das Programm, das auf dieses Ziel spielt. Zuordnung über den Prozessbaum:
  der Audio-Stream gehört zu einem Hilfsprozess (Chrome-Audio-Dienst, PID ≠ Browser-PID 60246), MPRIS zum
  Hauptprozess. Nicht eindeutig (mehrere Player, mehrere Tabs) → Knopf ausgegraut mit Hinweis.
- **Trennen** (statt „Stopp“): die Streams dieses Ziels auf den Laptop-Ausgang **stumm** bzw. einen Null-Ausgang
  verschieben und, falls eindeutig, das Programm pausieren. Damit endet die AirPlay-Verbindung sicher, auch bei
  Chromes Stille-Stream. Kein `suspend-sink` (beendet nichts sauber).
- **Schutz bei Verlust:** verschwindet ein Ziel, während darauf gespielt wird, pausiert pipewire-airplay-gui zuerst alle
  Player (`on_target_lost: pause`), damit der Ton nicht plötzlich aus dem Laptop kommt.

## 6. Installation (Nachfolger von setup-airplay.sh)
`airplayctl install` macht alles in einem Durchgang und ist beliebig oft ausführbar:
1. **System erkennen** über `/etc/os-release` (`ID`, `ID_LIKE`): Debian/Ubuntu/Mint, Fedora, Arch, openSUSE.
2. **Abhängigkeiten nach Fähigkeit prüfen, nicht nach Paketname:** PipeWire läuft, RAOP-Module vorhanden
   (`libpipewire-module-raop-*.so`), avahi-daemon läuft, `pactl`, `pw-dump`, Python-GObject, AppIndicator-Typelib.
3. **Fehlendes installieren:** passende Paketliste anzeigen, nach Bestätigung mit `pkexec <paketmanager>`
   installieren (grafische Passwortabfrage; ohne Oberfläche: Befehl zum Kopieren). avahi-daemon bei Bedarf
   einschalten.
4. **Eigene Dateien anlegen:** Discover-Config, User-Dienst, Autostart-Eintrag für den Tray. Bestehende
   Einstellungen werden nie überschrieben.
5. **Altes übernehmen:** findet es `raop-discover.conf` oder `raop-music-assistant.service` aus setup-airplay.sh,
   bietet es an, sie abzuschalten (nicht zu löschen), damit keine doppelten Ausgänge entstehen. **Ohne Neustart**
   (ADR-0005): der Altdienst ist ein eigener Prozess und wird nur selbst gestoppt; `raop-discover.conf` wird
   umbenannt, das schon geladene Modul im Haupt-PipeWire läuft bis zum nächsten Rechnerstart weiter (mit
   Linger überlebt PipeWire das Abmelden). Bis dahin startet der neue Suchdienst nicht (keine Duplikate), und
   Tray/`status` zeigen „Umstellung wirkt nach dem nächsten Neustart des Rechners“.
6. **Prüfen:** Dienst läuft, Ausgänge erscheinen, Zusammenfassung wie `setup-airplay.sh --check`.

`airplayctl uninstall` entfernt nur, was pipewire-airplay-gui selbst angelegt hat (bzw. auf Wunsch die Altlast aus
setup-airplay.sh, mit Sicherung). **Kein Neustart von pipewire, pipewire-pulse oder wireplumber**, weder bei
Installation noch bei Deinstallation noch bei `--restore`; die Option `--restart-pipewire` entfällt (ADR-0005).
WirePlumber-Zustandsdateien (`~/.local/state/wireplumber/`) werden nie geschrieben: WirePlumber überschreibt sie
selbst, solange es läuft, und tote `raop_sink.…`-Einträge sind harmlos (es nimmt einfach den nächsten vorhandenen
Ausgang). Sie werden nur als Hinweis gezeigt. Standardausgang umstellen geht zur Laufzeit wie im Panel
(`wpctl set-default`).

**Reparieren nach einem fremden PipeWire-Neustart** (Update, Absturz, von Hand): `airplayctl repair audio` bzw. Tray
„Kein Ton? Reparieren“ (`pwairplay.control.recover`, ADR-0005 Abschnitt 5) startet nur Audio-Hilfsprozesse von
Chrome/Electron-Apps neu, die **vor** dem PipeWire-Start entstanden sind (PID + Startzeit + Binärpfad +
Elternprozess, nie per Name), und setzt USB-Mikrofone nur dann per Profil aus/an zurück, wenn die Pegelprüfung
(kurz `parec`, Peak > 0) scheitert. Das Programm selbst löst nie einen Neustart aus.

| Fähigkeit | Debian/Ubuntu/Mint (geprüft) | Fedora | Arch | openSUSE |
|---|---|---|---|---|
| RAOP-Module | libpipewire-0.3-modules | pipewire | pipewire | pipewire-modules-0_3 |
| pw-dump | pipewire-bin | pipewire-utils | pipewire | pipewire-tools |
| pactl | pulseaudio-utils | pulseaudio-utils | libpulse | pulseaudio-utils |
| Avahi | avahi-daemon, avahi-utils | avahi, avahi-tools | avahi | avahi, avahi-utils |
| GTK-Python | python3-gi, gir1.2-gtk-3.0 | python3-gobject, gtk3 | python-gobject, gtk3 | python3-gobject-Gdk |
| Tray | gir1.2-ayatanaappindicator3-0.1 | libayatana-appindicator-gtk3 | libayatana-appindicator | typelib-1_0-AyatanaAppIndicator3-0_1 |

Nur die Debian-Spalte ist am Laptop geprüft; die anderen sind aus der Erinnerung und werden beim Bauen in
Containern der jeweiligen Distribution verifiziert.

## 7. Robustheit
- **apply mit Rückfall:** neue Config prüfen → schreiben → nur den Discover-Dienst neu starten → warten, bis die
  erwarteten Ausgänge da sind → sonst alte Config zurückspielen und Fehler zeigen.
- **Nie den Audio-Stapel neu starten** (Abschnitt 0, ADR-0005): eine Sperre in der Befehlsausführung und ein Test
  verbieten `systemctl restart/stop/kill/disable/mask …` für pipewire, pipewire-pulse und wireplumber.
- **Reparieren nur zielgenau:** Prozesse über PID, Binärpfad und Elternprozess bestimmen, nie per Namensmuster.
  (Heute passiert: ein breites `pgrep`-Muster traf vier Prozesse, darunter den Audio-Dienst der Claude-App.)
  Zustand vorher und nachher erfassen und das Ergebnis melden.
- **Ereignisse statt Abfragen:** `pw-mon` und `avahi-browse` (ohne `-t`) laufen mit und melden Änderungen.
- **Log:** journald (`journalctl --user -u airplay-discover`) plus eine verständliche Ereignisliste in der Diagnose.

## 8. Verteilung
**Form:** reines Python-Paket (`pyproject.toml`, kein kompilierter Code, läuft auf jeder Architektur). Die schweren
Abhängigkeiten (PipeWire-Module, Avahi, Python-GObject, AppIndicator) kommen aus der Distribution.

**Snap und Flatpak: nur mit einer Store-Variante**
Snap und Flatpak sperren Programme in eine Sandbox. Die volle Variante braucht aber `systemctl --user`, Schreiben in
`~/.config/pipewire`, `pactl`/`avahi-browse` vom System und das gezielte Neustarten fremder Audio-Prozesse.
Mint blockiert Snap außerdem ab Werk (`/etc/apt/preferences.d/nosnap.pref`; auf dem Laptop entfernt).

Machbar ist eine **Store-Variante**, wenn der Discover-Prozess nicht als systemd-Dienst läuft, sondern **vom Programm
selbst als Kindprozess** gestartet wird (`pipewire -c …` aus dem Paket). Er verbindet sich wie heute als Client mit
dem Haupt-PipeWire (bewiesen), braucht also nur Zugriff auf den PipeWire-Socket. Folge: AirPlay-Ausgänge gibt es nur,
solange pipewire-airplay-gui läuft (per Autostart unkritisch).

| | Flatpak (Flathub) | Snap (Snap Store) |
|---|---|---|
| PipeWire-Socket | `--filesystem=xdg-run/pipewire-0` | Interface `audio-playback` / `pipewire` |
| Avahi | `--system-talk-name=org.freedesktop.Avahi` (D-Bus statt avahi-browse) | Interface `avahi-observe` |
| Play/Pause (MPRIS) | `--talk-name=org.mpris.MediaPlayer2.*` | zu prüfen (Interface `mpris` ist für Player, nicht für Fernsteuerung) |
| Routen prüfen | `/proc/net/route` lesbar | `network-observe` |
| Reparieren fremder Apps | **nein** | **nein** |
| Prüfung im Store | Flathub-Review, Berechtigungen müssen begründet sein | strikt: automatisch; „classic“ (volle Rechte) nur mit Einzelfreigabe durch Canonical |

Die Store-Variante zeigt die Reparieren-Knöpfe für fremde Apps nicht an, sondern den Befehl zum Kopieren.
Ob Snap ohne „classic“ wirklich reicht, ist ein eigener Test (Abschnitt 10). **Reihenfolge:** Flathub vor Snap,
weil Mint Flathub ab Werk in der Anwendungsverwaltung hat; Snap danach für Ubuntu.

**Sichtbar in Software-Centern auch ohne Snap/Flatpak:** Mit AppStream-Metadaten (`*.metainfo.xml`), `.desktop`-Datei
und Symbol erscheinen die normalen Pakete aus PPA/COPR in GNOME Software, KDE Discover und der Mint-Anwendungsverwaltung,
sofern das Repository AppStream-Daten mitliefert (bei PPAs zu prüfen).

**AppImage:** nicht geplant (für Einzelprogramme gedacht, nicht für Hintergrundprozess + Systembibliotheken).

**Wege**
| Weg | Für | Aufwand |
|---|---|---|
| `.deb` über Launchpad-PPA (anfangs als Download in GitHub-Releases) | Ubuntu, Mint (nimmt Ubuntu-PPAs, erscheint in der Anwendungsverwaltung), Debian | mittel |
| AUR (PKGBUILD) | Arch, Manjaro, EndeavourOS | klein |
| COPR (RPM) | Fedora | mittel |
| `pipx install --system-site-packages pipewire-airplay-gui` | alle übrigen, sofort | klein |
| Option: openSUSE Open Build Service | baut .deb und .rpm für viele Distributionen aus einer Quelle | Einrichtung aufwendiger |
| Flathub (Store-Variante) | alle mit Flatpak, in Mint ab Werk sichtbar | mittel, Review |
| Snap Store (Store-Variante) | Ubuntu und alle mit snapd | mittel, Interfaces prüfen |

**Folgen für die Installation**
- Bei Distributionspaketen zieht der Paketmanager die Abhängigkeiten. `airplayctl install` prüft dann nur und richtet
  Benutzerdinge ein; die automatische Paketinstallation (Abschnitt 6) braucht vor allem der pipx-Weg.
- Systempakete liefern den Dienst nach `/usr/lib/systemd/user/airplay-discover.service` und den Tray-Autostart nach
  `/etc/xdg/autostart/`. So startet beides für jeden Benutzer, ohne dass `airplayctl install` laufen muss.
- pipx-Weg: `airplayctl install` legt dieselben Dateien unter `~/.config/systemd/user/` und `~/.config/autostart/` an.

**Reihenfolge:** 1. GitHub-Repo + pipx + `.deb` als Download (WG kann sofort loslegen) · 2. AUR ·
3. PPA und COPR, wenn es stabil läuft · 4. Flathub, dann Snap Store (Store-Variante).

## 9. Phasen
1. **Unterbau:** Bibliothek + `airplayctl` (`status [--json]`, `apply`, `install`, `uninstall`, `repair …`),
   Discover-Dienst, Adress-Reparatur, apply mit Rückfall. Danach Hörtest aller Ziele.
2. **Oberfläche:** Tray + Fenster (Ziele, Programme, Regeln, Diagnose), Play/Pause, Trennen, Schutz bei Verlust.
3. **Verteilen:** Test auf Fedora/Arch/openSUSE (Container/VM), dann Pakete nach Abschnitt 8.
4. **Später, wenn gewünscht:** Favoriten, automatisches Wiederverbinden, Regeln pro App („Chrome immer auf …“),
   Latenz-Einstellung, Benachrichtigungen.

## 10. Vor dem Bauen testen
| # | Test | Warum |
|---|---|---|
| 1 | Discover-Dienst neu starten, während ein AirPlay-Stream läuft | Kommt der Stream zurück, oder landet er auf dem Laptop? |
| 2 | ~~Haupt-PipeWire neu starten~~ → nach einem **Rechnerneustart** prüfen (ADR-0005 N2) | Startet der Discover-Dienst sauber mit (BindsTo/WantedBy)? |
| 3 | Hörtest über reparierte Adressen (alle vier „… \| Music Assistant“, Küche) | Ausgänge entstehen, angespielt wurde noch keiner |
| 4 | Trennen bei Chrome-Stille-Stream | Ist der Lautsprecher danach wirklich frei? |
| 5 | Chrome mit zwei Tabs, die Ton machen | Wie eindeutig ist die MPRIS-Zuordnung? |
| 6 | Tray in GNOME, KDE, XFCE (VM) | Taugt AppIndicator überall? |
| 7 | Discover-Prozess als Kindprozess aus Flatpak bzw. striktem Snap | Reichen Socket- und Avahi-Rechte ohne „classic“? |
| 8 | Erstes Verbinden: mit welcher Lautstärke kommt der Onkyo? | leise anfangen |
| 9 | Ziel verschwindet während der Wiedergabe | wohin springt der Ton, wie lange hörbar? |
| 10 | IPv6-Meldung zuerst und per Regel verworfen | entsteht der IPv4-Ausgang trotzdem? |
| 11 | raop-discover im eigenen Prozess | bisher nur raop-sink bewiesen |
| 12 | Migration: alte raop-discover.conf + neuer Dienst | sperrt `may-start`, keine Duplikate? (`pw-cli destroy` auf Module ist laut Quelltext unmöglich, ADR-0005 N4) |
| 13 | Standby/Aufwachen, WLAN↔LAN-Wechsel während Wiedergabe | wird neu aufgelöst? |
| 14 | Parkplatz/Null-Sink aus Client-Prozess, wird das Ziel gemerkt? | Grundlage für Trennen |
| 15 | Zweites Gerät spielt schon auf denselben Lautsprecher | was meldet PipeWire („belegt“)? |
| 16 | Discover-Dienst neu starten, während Chrome hörbar auf dem Laptop spielt und `parec` vom ReSpeaker misst (ADR-0005 N1) | bleiben Chrome-Ton und Mikro-Pegel ungestört? |
| 17 | Nur nach einem ohnehin passierten PipeWire-Neustart: `airplayctl repair audio` (ADR-0005 R1/R2) | trifft es nur die alten Audio-Hilfsprozesse, spielt Chrome/Claude danach wieder? |

## 11. Offen
- Endgültiger Name (Vorschläge aus den Reviews: airplayctl, airpipe).
- Wann setup-airplay.sh und die alten Dateien nach `legacy/` wandern (Vorschlag: nach Phase 1 + Hörtest).
- Bei Zielverlust lieber pausieren (Vorschlag) oder auf den Laptop umschalten?
