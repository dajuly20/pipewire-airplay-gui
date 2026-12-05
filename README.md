# PC → WG-Lautsprecher per AirPlay (PipeWire RAOP)

Host: julian-Precision-7560-3000 (Linux Mint 22.3, PipeWire 1.0.5) · Stand: 2026-12-05

## Kurzfassung
- Laptop-Ton geht per AirPlay auf alle WG-Lautsprecher, Auswahl im Sound-Menü oder in `pavucontrol`.
- **„… | Music Assistant“** = über Music Assistant (verteilt weiter), **ohne Zusatz** = Lautsprecher direkt.
- **Standard-Ausgang:** „Onkyo TX-NR575E E6C195 | Music Assistant“ (Hörtest 05.12.2026 ok).
- `raop-discover.conf` filtert Docker-Adressen weg (`stream.rules`). Früher tauchten die
  Music-Assistant-Einträge mit 172.x auf und gingen nicht; jetzt kommen sie mit 192.168.188.197.
- Der feste Extra-Ausgang „Music Assistant (Onkyo, via LAN)“ ist seitdem überflüssig und abgeschaltet
  (Dienst `raop-music-assistant` deaktiviert, mit `setup-airplay.sh --with-ma` wieder einschaltbar).

## Bestandteile
| Datei (hier im Ordner) | Liegt aktiv unter | Zweck |
|---|---|---|
| `setup-airplay.sh` | – | richtet alles ein / prüft den Stand (siehe unten) |
| `raop-discover.conf` | `~/.config/pipewire/pipewire.conf.d/` (Kopie) | AirPlay-Geräte im LAN als Ausgänge, nur 192.168.x (+ fe80 für Küche) |
| `raop-music-assistant.conf` | (nur mit `--with-ma`) `~/.config/pipewire/` | Notlösung: fester Ausgang zum Music-Assistant-Eingang über LAN-IP |
| `raop-music-assistant.service` | (nur mit `--with-ma`) `~/.config/systemd/user/` | startet die Notlösung mit PipeWire |

## Einrichtung (neuer Rechner / neu aufsetzen)
    ~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay/setup-airplay.sh

Das Skript prüft die Voraussetzungen (zeigt bei fehlenden Paketen den `apt`-Befehl), kopiert
`raop-discover.conf` und fragt vor dem PipeWire-Neustart. Ist die alte Notlösung noch aktiv, schaltet es
sie ab. Kein sudo nötig. Mehrfach ausführen schadet nicht.

| Option | Wirkung |
|---|---|
| `--check` | nur prüfen, nichts ändern |
| `--yes` | ohne Rückfragen |
| `--no-restart` | PipeWire nicht neu starten |
| `--with-ma` | zusätzlich die Notlösung „Music Assistant (Onkyo, via LAN)“ einrichten |
| `--with-ma --ma-host IP --ma-port PORT` | dabei den Music-Assistant-Eingang von Hand vorgeben |

**Achtung:** Ein PipeWire-Neustart trennt laufende Programme vom Sound (siehe Stolpersteine) – danach
Chrome und Claude-Desktop neu starten. Das Skript startet PipeWire nur neu, wenn `raop-discover.conf`
neu ist.

## Ausgänge (Stand 05.12.2026)
| Ausgang (Anzeige) | Sink | Ziel | Geht? |
|---|---|---|---|
| Onkyo TX-NR575E E6C195 \| Music Assistant | `raop_sink.music.local.192.168.188.197.7331` | MA → Onkyo | ✅ Standard, Hörtest ok |
| sony-wohnzimmer \| Music Assistant | `raop_sink.music.local.192.168.188.197.7607` | MA → Sony | Port ok, kein Hörtest |
| Speaker Lars Boxen \| Music Assistant | `raop_sink.music.local.192.168.188.197.7269` | MA → Lars' Boxen | Port ok, kein Hörtest |
| Onkyo TX-NR575E E6C195 | `raop_sink.Onkyo-TX-NR575E…192.168.188.173.5000` | Onkyo direkt | ✅ getestet |
| sony-wohnzimmer | `raop_sink.sony-wohnzimmer…192.168.188.70.1064` | Sony direkt | nicht getestet |
| Küche | `raop_sink.pi4remoteAudioSink…192.168.188.77.7000` | Küche (pi4, shairport) | technisch ok, kein Hörtest |

Einträge mit Docker-Adresse (172.x) oder fremder fe80-Adresse legt `raop-discover.conf` gar nicht an.
Erlaubt sind 192.168.x und fe80 nur für die Küche (pi4). Ändern heißt PipeWire neu starten.

## Benutzen
- **Sound-Menü** (Cinnamon): Ausgang wählen.
- **`pavucontrol`** („PulseAudio-Lautstärkeregler“): Reiter *Wiedergabe* = Ausgang pro Programm
  (z. B. nur Chrome auf den Onkyo), Reiter *Ausgabegeräte* = Pegelanzeige, ob überhaupt Ton rausgeht.
- **`qpwgraph`** (Flatpak): alle Verbindungen als Kabel-Diagramm, gut zur Fehlersuche.
- Terminal:

      pactl set-default-sink raop_sink.music.local.192.168.188.197.7331

Latenz ca. 2 s (AirPlay-typisch) – für Musik ok, für Videos nicht lippensynchron.

## Warum „… | Music Assistant“ eine Docker-IP hatte
„Onkyo | Music Assistant“ ist nicht der Onkyo, sondern ein AirPlay-Eingang von Music Assistant, der
alles an den Onkyo weitergibt. Music Assistant läuft in Docker und meldet seine Eingänge per mDNS mit
allen Adressen, die es sieht: der LAN-Adresse und einer Docker-internen (früher als HA-Add-on 172.30.32.1,
seit dem Umzug auf 192.168.188.197 / `music.mrz.ip` dann 172.17.0.1 und fe80-IPv6). Der Laptop hängt
doppelt im LAN (Dock-Kabel + WLAN); PipeWire nahm die erste Meldung, oft die Docker-Adresse. Die ist von
außen nicht erreichbar → es kam nichts an.

Erste Lösung (05.12. mittags): fester Ausgang mit LAN-IP als eigener PipeWire-Prozess
(`raop-music-assistant.conf` + `.service`). Nachteil: Adresse/Port fest, musste beim Umzug schon
nachgezogen werden.

Jetzige Lösung (05.12. abends): `stream.rules` in `raop-discover.conf` legen nur Ziele mit 192.168.x an.
Damit gewinnt automatisch die richtige Adresse, Port und Adresse kommen immer aktuell per mDNS.
Von Hand nachschauen:

    avahi-browse -rt _raop._tcp | grep -A4 'Music Assistant'

## Bekannte Stolpersteine
- **Nach jedem PipeWire-Neustart haben Chrome und die Claude-Desktop-App keinen Ton / kein Mikro mehr**
  (kein Pegel, auf keinem Ausgang) – sie verbinden sich nicht neu. Lösung: App neu starten, oder nur
  deren Audio-Dienst beenden (startet beim nächsten Abspielen/Aufnehmen neu):

      pkill -f '^/opt/google/chrome/chrome --type=utility --utility-sub-type=audio'
      pkill -f '^/usr/lib/claude-desktop/claude-desktop --type=utility --utility-sub-type=audio'

- **ReSpeaker-Mikro liefert nach dem Neustart 0 Samples** („tot“, obwohl aktiv und nicht stumm).
  Lösung: Karten-Profil aus- und wieder einschalten (oder pavucontrol → *Konfiguration*):

      pactl set-card-profile alsa_card.usb-SEEED_ReSpeaker_4_Mic_Array__UAC1.0_-00 off
      pactl set-card-profile alsa_card.usb-SEEED_ReSpeaker_4_Mic_Array__UAC1.0_-00 output:analog-stereo+input:mono-fallback

- **UFW ist aktiv.** Falls Ton stottert/abbricht: der Empfänger schickt Timing-Pakete per UDP zurück,
  die UFW evtl. verwirft. Dann UDP aus 192.168.188.0/24 erlauben. (Bisher kein Problem aufgetreten.)

## Vom Handy (Android) – für alle in der WG
Ziel: Music Assistant als zentrale Stelle, die an alle Lautsprecher verteilt. Chromecast hilft
dabei nicht (nur der Onkyo kann es, Music Assistant empfängt kein Chromecast).

Stand MA 2.10.15 (2026-12-05), installierte Plugins: AirPlay Receiver, **AriaCast Receiver**,
Sendspin Source, Home Assistant, Party, Music Quiz, Endless Mix, Smart Playlists, Library
Recommendations. **Spotify Connect ist nicht installiert.**

1. **AriaCast** (MA-Plugin „AriaCast Receiver“ ✅ installiert + Android-App AriaCast): schickt den
   Handy-Ton an Music Assistant, das ihn auf einen beliebigen Lautsprecher legt. Plugin ist ALPHA.
   Mit dem Handy noch nicht getestet. https://airplr.github.io/ariacast
2. **Spotify Connect** (MA-Plugin, ❌ noch nicht installiert – „Plugin hinzufügen“): Die MA-Lautsprecher
   erscheinen in der Spotify-App jedes Handys. Keine Zusatz-App, braucht Spotify Premium.
3. **AirMusic** (Play Store): echtes AirPlay vom Handy an die MA-Eingänge oder direkt an die Geräte.
   Ohne Root nur Ton von Apps, die Mitschneiden erlauben. Gratis-Version eingeschränkt, Pro werbefrei.
4. **Lampan** (F-Droid, Open Source): AirPlay-Sender ohne Werbung. Gleiche Android-Einschränkung,
   mit shairport-sync / MA nicht getestet.

Am Onkyo selbst geht zusätzlich Chromecast (Cast-Symbol in der App).
