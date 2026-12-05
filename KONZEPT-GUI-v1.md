# Konzept v1 (abgelöst durch KONZEPT-GUI.md, Konzept 2.0): AirPlay-GUI für den Laptop

Stand 2026-12-05 · Grundlage: `REVIEW-2026-12-05.md` und Recherche zu vorhandenen Tools
Mockup (Design-Canvas, privat): https://claude.ai/artifact/S1kncVRcULN2PaS4nbGMHT – Tray-Menü, Hauptfenster „Ziele“, „Reparieren & Diagnose“

## 1. Gibt es das schon?
Nicht vollständig. Gesucht wurde nach vier Dingen:
(1) Empfänger finden, (2) Ton hinschicken, (3) Empfänger per IP:Port **von Hand / mit IP-Korrektur**
eintragen, (4) Gruppen, Lautstärke und Status.

| Tool | Deckt ab | Warum nicht einfach das nehmen |
|---|---|---|
| PipeWire raop-discover/raop-sink | 1, 2, 3 (nur per Config) | Motor ohne Oberfläche, bleibt die Basis |
| paprefs, GNOME „PipeWire AirPlay Toggle“, Kast (GNOME) | nur 1 (Discovery an/aus, Ausgang wählen) | GNOME-only bzw. kein manuelles Ziel, keine IP-Korrektur |
| pavucontrol / qpwgraph / Helvum | 2 (Programm → Ausgang) | gut als Ergänzung, kennt kein AirPlay |
| OwnTone (Web-UI) | 4, AirPlay 1+2 Multiroom | eigener Server, Desktop-Ton nur über Umwege (Pipe), doppelt zu Music Assistant |
| Music Assistant (AirPlay-Receiver-Plugin) | 4 – **zeigt auch MA-Gruppen als AirPlay-Ziel** | nimmt den Ton an, ist aber kein Sender am PC |
| Snapcast, AirConnect, shairport-sync, uxplay | – | andere Richtung bzw. kein AirPlay |

**Fazit:** Eine kleine eigene GUI lohnt sich. Sie soll nichts neu erfinden, sondern drei Dinge zusammenkleben:
PipeWire-Module (Ton), Music Assistant (Gruppen und Sync) und pavucontrol (Feinrouting).
Multiroom-Sync bauen wir nicht selbst: Ein Stream geht an eine **MA-Gruppe**, und MA verteilt synchron.
PipeWire kann nur AirPlay 1. Für AirPlay-2-Senden gibt es unter Linux nichts Brauchbares, für unsere
Ziele (MA, Onkyo, shairport) ist das aber auch nicht nötig.

## 2. Architektur

```
 ┌──────────── GUI (Tray-Icon + Fenster) ─────────────┐
 │  Ziele-Liste · Standard wählen · Lautstärke ·      │
 │  Regeln/Korrekturen · Reparieren-Knöpfe · Log      │
 └───────────────┬────────────────────────────────────┘
                 │ ruft auf (gleiche Funktionen wie CLI)
 ┌───────────────▼───────────── airplayctl (CLI/Lib) ─┐
 │ discover: avahi (_raop._tcp, _home-assistant._tcp) │
 │ rules:    erzeugt raop-discover-Config aus YAML    │
 │ control:  pactl/wpctl (Default, Volume, Moves)     │
 │ health:   TCP-Check, Sink-Status, Journal          │
 │ ma:       (Phase 3) Music-Assistant-API            │
 └───────────────┬────────────────────────────────────┘
                 │ schreibt / startet neu
 ┌───────────────▼────────────────────────────────────┐
 │ eigener PipeWire-Prozess „airplay-discover“        │  ← Neustart stört Chrome/Claude NICHT
 │   raop-discover + stream.rules (IP-Korrektur,      │
 │   nur IPv4, Ausblenden)                             │
 └────────────────────────────────────────────────────┘
          Haupt-PipeWire bleibt unangetastet
```

Kernentscheidungen:
- **Ein Prozess für alle AirPlay-Ziele.** Ein eigener PipeWire-Prozess mit raop-discover und Regeln ersetzt
  `raop-discover.conf` im Haupt-PipeWire, `raop-music-assistant.conf` und den bisherigen Dienst.
  Im Test bewiesen: Der Prozess legt die Ausgänge im Haupt-Graphen an.
- **Eine Quelle der Wahrheit:** `~/.config/pipewire-airplay-gui/targets.yaml` (Korrekturen, eigene Ziele,
  ausgeblendete Ziele, Anzeigenamen). Die GUI schreibt nur diese Datei. `airplayctl apply` erzeugt daraus
  die PipeWire-Config und startet den Discover-Prozess neu.
- **CLI zuerst, GUI obendrauf.** `airplayctl` ersetzt `setup-airplay.sh` und ist ohne GUI nutzbar
  (SSH, Skripte, Claude). Die GUI ist nur eine Oberfläche dafür.

```yaml
# targets.yaml (Beispiel)
ip_rewrite:                       # automatisch vorgeschlagen, wenn Docker-IP erkannt
  - from: 172.30.32.1
    to: auto-home-assistant       # oder feste IP
ipv4_only: true
hide: [ "Speaker Lars Boxen | Music Assistant" ]
names:  { "Onkyo TX-NR575E E6C195 | Music Assistant": "Wohnzimmer (über MA)" }
manual: [ { name: Testbox, ip: 192.168.188.99, port: 5000 } ]
default: "Wohnzimmer (über MA)"
```

## 3. Funktionen der GUI

**Ziele-Liste** (Hauptfenster und Tray-Menü)
- Je Ziel: Anzeigename, Weg (direkt / über MA / Gruppe), IP:Port, Status-Punkt
  (grün = läuft, grau = bereit, rot = nicht erreichbar), Lautstärkeregler, Häkchen „Standard“.
- Klick = Standardausgang (`pactl set-default-sink`), laufende Streams wandern optional mit.
- Ausblenden, umbenennen, „nur Chrome hierhin“ (Liste der laufenden Programme, sonst Verweis auf pavucontrol).

**Status und Play/Stop je Ziel** (Wunsch 2026-12-05, im Mockup umgesetzt)
- Status pro Ziel aus PipeWire: `RUNNING` = **streamt**, `IDLE` = **Pause, noch verbunden**, `SUSPENDED` = **bereit**.
  Dazu, welches Programm gerade dorthin spielt (`pactl list sink-inputs`).
- Titel und Play/Pause über MPRIS (D-Bus `org.mpris.MediaPlayer2.*`), getestet: Chrome meldet `PlaybackStatus`
  und den Titel. Play/Pause schickt `PlayPause` an genau das Programm, das auf dieses Ziel spielt.
  (Kein Zusatzpaket nötig, `gdbus` reicht; `playerctl` wäre bequemer, ist aber nicht installiert.)
- **Stopp** = Programm pausieren **und** die AirPlay-Verbindung trennen (`pactl suspend-sink <ziel> 1`),
  damit der Lautsprecher sofort für andere frei ist, statt Stille zu bekommen (siehe Chrome-Stillstrom).
- Nicht sichtbar ohne Music Assistant: ob am Ziel gerade **jemand anderes** spielt. Das kommt in Phase 3 über die MA-API.

**Automatische Korrektur**
- Erkennt Ziele mit nicht erreichbarer IP (Docker 172.30.x, IPv6 link-local) und schlägt die LAN-IP des
  HA-Rechners vor. Mit einem Klick wird daraus eine Regel.
- Bei mehreren HA-Kandidaten fragt die GUI nach, statt zu raten (Review-Befund 7).

**Reparieren-Knöpfe** (bündelt die README-Stolpersteine)
- „Chrome-/Claude-Ton zurückholen“: Audio-Utility-Prozess beenden.
- „ReSpeaker wiederbeleben“: Kartenprofil aus- und wieder einschalten.
- „AirPlay neu einlesen“: nur den Discover-Prozess neu starten.
- „Diagnose kopieren“: avahi-Liste, Sinks und Journal in die Zwischenablage.

**Phase 3: Music Assistant**
- Über die MA-API (WebSocket, Token in `~/.config/pipewire-airplay-gui/secrets`, nicht im Repo):
  Gruppen anzeigen, Player einschalten, Lautstärke am Ziel statt am Stream, „was läuft gerade“.

## 4. Technik-Vorschlag
| Frage | Vorschlag | Alternative |
|---|---|---|
| Sprache | Python 3 (pactl/avahi/YAML einfach, kein Build) | Rust + GTK (schneller, mehr Aufwand) |
| Oberfläche | **Tray-Icon + kleines Fenster** (PyGObject: GTK3 + AyatanaAppIndicator, passt zu Cinnamon) | lokale Web-UI auf localhost (auch vom Handy, aber Ton käme trotzdem vom Laptop) |
| Daten | `pw-dump` (JSON) + `pactl -f json` + `avahi-browse -rtp` | python-pulsectl, dbus-avahi |
| Dienste | systemd-User-Units: `airplay-discover.service` (PipeWire-Prozess), GUI per Autostart | – |
| Installation | `airplayctl install` (idempotent, kein sudo, zeigt nötige apt-Pakete an) | .deb/Flatpak später |

## 5. Phasen
1. **Unterbau (klein, sofort nützlich):** `airplayctl` mit `status`, `apply`, `install`, `uninstall`.
   Discover-Prozess mit Regeln, Review-Befunde 1–7 sind damit erledigt, der alte Dienst wird abgelöst.
   Hörtest aller vier MA-Ziele.
2. **GUI:** Tray und Fenster mit Liste, Standard, Lautstärke, Ausblenden/Umbenennen, Reparieren-Knöpfe.
3. **Music Assistant:** Gruppen, Einschalten, Now-Playing.
4. Optional: Paket/Flatpak, damit andere in der WG es auch nutzen können.

## 6. Offene Fragen an Julian
- Tray-App (Cinnamon) oder Web-UI?
- Nur dieser Laptop, oder sollen andere WG-Rechner (andere Distros/Desktops) es auch nutzen?
- Wie tief soll Music Assistant eingebunden werden (Phase 3 überhaupt)?
- Die bestehenden Dateien (setup-airplay.sh, raop-music-assistant.*) nach Phase 1 löschen oder als
  „Plan B“ behalten?
- Name?
