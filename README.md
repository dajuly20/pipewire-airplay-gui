# PC → WG-Lautsprecher per AirPlay (PipeWire RAOP)

Host: julian-Precision-7560-3000 (Linux Mint 22.3, PipeWire 1.0.5) · Stand: 2026-12-05

## Kurzfassung
- Laptop-Ton geht per AirPlay auf alle WG-Lautsprecher, Auswahl im Sound-Menü oder in `pavucontrol`.
- **Standard-Ausgang:** „Music Assistant (Onkyo, via LAN)“ → Stream läuft über Music Assistant zum Onkyo.
- Alternativ direkt: „Onkyo TX-NR575E“ (ohne Music Assistant).
- Seit 05.12.2026 abends filtert `raop-discover.conf` Docker-Adressen weg (`stream.rules`). Die
  „… | Music Assistant“-Einträge erscheinen deshalb nur noch mit der LAN-Adresse 192.168.188.197 und sind
  erreichbar (Port-Test ok, Hörtest steht aus). „Onkyo … | Music Assistant“ ist damit dasselbe Ziel wie
  „Music Assistant (Onkyo, via LAN)“.

## Bestandteile
| Datei (hier im Ordner) | Liegt aktiv unter | Zweck |
|---|---|---|
| `setup-airplay.sh` | – | richtet alles ein / prüft den Stand (siehe unten) |
| `raop-discover.conf` | `~/.config/pipewire/pipewire.conf.d/` (Kopie) | AirPlay-Geräte im LAN automatisch als Ausgänge |
| `raop-music-assistant.conf` | `~/.config/pipewire/` (vom Skript erzeugt, mit erkannter IP/Port) | Vorlage für festen Ausgang zum Music-Assistant-Eingang über LAN-IP |
| `raop-music-assistant.service` | `~/.config/systemd/user/` (Kopie) | startet den festen Ausgang automatisch mit PipeWire |

## Einrichtung (neuer Rechner / neu aufsetzen)
    ~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay/setup-airplay.sh

Das Skript prüft die Voraussetzungen (zeigt bei fehlenden Paketen den `apt`-Befehl), sucht Port und
LAN-Adresse von Music Assistant selbst im Netz, kopiert die Dateien, richtet den Dienst ein und fragt
vor dem PipeWire-Neustart. Kein sudo nötig. Mehrfach ausführen schadet nicht.

| Option | Wirkung |
|---|---|
| `--check` | nur prüfen, nichts ändern |
| `--yes` | ohne Rückfragen |
| `--no-restart` | PipeWire nicht neu starten |
| `--ma-host IP --ma-port PORT` | Music-Assistant-Eingang von Hand vorgeben |
| `--no-ma` | nur AirPlay-Geräte, ohne festen Music-Assistant-Ausgang |

**Achtung:** Ein PipeWire-Neustart trennt laufende Programme vom Sound (siehe Stolpersteine) – danach
Chrome und Claude-Desktop neu starten. Das Skript startet PipeWire nur neu, wenn `raop-discover.conf`
neu ist.

## Ausgänge
| Ausgang (Anzeige) | Sink | Ziel | Geht? |
|---|---|---|---|
| Music Assistant (Onkyo, via LAN) | `raop_sink.music-assistant.lan` | MA-Eingang 192.168.188.197:7331 (music.mrz.ip) → Onkyo | ✅ Standard |
| Onkyo TX-NR575E | `raop_sink.Onkyo-TX-NR575E…192.168.188.173.5000` | Onkyo direkt | ✅ getestet |
| pi4remoteAudioSink / Küche | `raop_sink.pi4remoteAudioSink…192.168.188.77.7000` | Küche (pi4, shairport) | technisch ok, kein Hörtest |
| sony-wohnzimmer | `raop_sink.sony-wohnzimmer…192.168.188.70.1064` | Sony Wohnzimmer direkt | nicht getestet |
| Onkyo … \| Music Assistant | `raop_sink.music.local.192.168.188.197.7331` | MA → Onkyo (gleich wie oben) | Port ok, kein Hörtest |
| sony-wohnzimmer \| Music Assistant | `raop_sink.music.local.192.168.188.197.7607` | MA → Sony | Port ok, kein Hörtest |
| Speaker Lars Boxen \| Music Assistant | `raop_sink.music.local.192.168.188.197.7269` | MA → Lars' Boxen | Port ok, kein Hörtest |

Einträge mit Docker-Adresse (172.x) oder fremder fe80-Adresse legt `raop-discover.conf` gar nicht mehr an.
Erlaubt sind nur 192.168.x und fe80 für die Küche (pi4). Ändern heißt PipeWire neu starten (siehe Stolpersteine).

## Benutzen
- **Sound-Menü** (Cinnamon): Ausgang wählen.
- **`pavucontrol`** („PulseAudio-Lautstärkeregler“): Reiter *Wiedergabe* = Ausgang pro Programm
  (z. B. nur Chrome auf den Onkyo), Reiter *Ausgabegeräte* = Pegelanzeige, ob überhaupt Ton rausgeht.
- **`qpwgraph`** (Flatpak): alle Verbindungen als Kabel-Diagramm, gut zur Fehlersuche.
- Terminal:

      pactl set-default-sink raop_sink.music-assistant.lan

Latenz ca. 2 s (AirPlay-typisch) – für Musik ok, für Videos nicht lippensynchron.

## Warum „… | Music Assistant“ eine Docker-IP hat
> **Stand 05.12.2026:** Music Assistant läuft nicht mehr als HA-Add-on auf 192.168.188.178, sondern als
> eigene Instanz auf **192.168.188.197** (`music.mrz.ip`, Pi-hole). AirPlay-Eingänge dort: 7331 (Onkyo),
> 7607 (Sony). Vorlage und `setup-airplay.sh` (löst `music.mrz.ip` auf) sind umgestellt. Der Abschnitt
> unten beschreibt, warum es den festen Ausgang überhaupt gibt (alte Add-on-Situation).

„Onkyo | Music Assistant“ ist nicht der Onkyo, sondern ein AirPlay-Eingang von Music Assistant, der
alles an den Onkyo weitergibt. Music Assistant läuft als Add-on in Home Assistant OS, also in Docker.
Der HA-Rechner hat dadurch zwei Adressen: 192.168.188.178 (WG-LAN) und 172.30.32.1 (internes
Docker-Netz `hassio`). Music Assistant meldet seinen Eingang per mDNS mit **beiden** Adressen. Der Laptop
hängt doppelt im LAN (Dock-Kabel + WLAN); über das Kabel kam die Meldung mit der Docker-Adresse zuerst,
und PipeWire hat diese genommen. Die ist von außen nicht erreichbar → es kommt nichts an.

Lösung: `raop-music-assistant.conf` trägt die LAN-IP fest ein und läuft als eigener kleiner
PipeWire-Prozess (Dienst `raop-music-assistant.service`, hängt an `pipewire.service`):

    systemctl --user status raop-music-assistant

Vergibt Music Assistant einen anderen Port oder zieht um: `setup-airplay.sh` erneut laufen lassen (Port per mDNS, Adresse über `music.mrz.ip`). Von Hand nachschauen:

    avahi-browse -rt _raop._tcp | grep -A4 'Music Assistant'

Für „sony-wohnzimmer | Music Assistant“ (Port 7607) bei Bedarf genauso einen zweiten Block anlegen.
Offen: ob man in Music Assistant / HA abschalten kann, dass die Docker-Adresse gemeldet wird.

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
