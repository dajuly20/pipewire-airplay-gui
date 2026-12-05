# PC → WG-Lautsprecher per AirPlay (PipeWire RAOP)

Host: julian-Precision-7560-3000 (Linux Mint 22.3, PipeWire 1.0.5)

## Einrichtung
`raop-discover.conf` nach `~/.config/pipewire/pipewire.conf.d/` kopieren, dann:

    systemctl --user restart pipewire pipewire-pulse wireplumber
    pactl list short sinks | grep raop

Voraussetzung: `avahi-daemon` läuft (findet die Empfänger per mDNS). Das Modul
`libpipewire-module-raop-discover` ist bei Mint/Ubuntu schon dabei.

## Gefundene Ausgänge (Stand 2026-12-05)
| Sink | Gerät |
|---|---|
| raop_sink.pi4remoteAudioSink… 192.168.188.77 | Küche (pi4, shairport) |
| raop_sink.Onkyo-TX-NR575E… 192.168.188.173 | Onkyo-Receiver direkt |
| raop_sink.sony-wohnzimmer… 192.168.188.70 | Sony Wohnzimmer |
| raop_sink.d5369777-music-assistant… 172.30.32.1 | Music-Assistant-Weiterleitung zum Onkyo (Docker-IP, vom PC aus evtl. nicht erreichbar) |

## Benutzen
Im Lautstärke-/Sound-Menü (Cinnamon) oder `pavucontrol` den Ausgang wählen, oder:

    # Standard seit 2026-12-05: Onkyo
    pactl set-default-sink raop_sink.Onkyo-TX-NR575E-E6C195.local.192.168.188.173.5000

Latenz ca. 2 s (AirPlay-typisch) – für Musik ok, für Videos nicht lippensynchron.

## Bekannte Stolpersteine
- UFW ist aktiv. Falls Ton stottert/abbricht: der Empfänger schickt Timing-Pakete
  per UDP an den PC zurück, die UFW evtl. verwirft. Dann UDP aus 192.168.188.0/24 erlauben.
- Getestet: Stream an Küche geht in RUNNING, keine RAOP-Fehler im Log. Hörtest steht noch aus.
- **Nach jedem PipeWire-Neustart haben Chrome und die Claude-Desktop-App keinen Ton/kein Mikro mehr** (kein Pegel, auf keinem Ausgang). Chrome
  verbindet sich nicht neu. Lösung: Chrome neu starten, oder nur den Audio-Dienst beenden:
  `pkill -f '^/opt/google/chrome/chrome --type=utility --utility-sub-type=audio'`, danach Pause/Play. Claude-Desktop genauso: `pkill -f '^/usr/lib/claude-desktop/claude-desktop --type=utility --utility-sub-type=audio'`.
- **„Onkyo … | Music Assistant“ (automatisch gefunden) geht nicht:** PipeWire nimmt die Docker-Adresse
  172.30.32.1. Erreichbar ist der AirPlay-Eingang von Music Assistant nur über die LAN-IP des
  HA-Rechners (192.168.188.178:7331). Lösung: `raop-music-assistant.conf` als eigener kleiner
  PipeWire-Prozess → Ausgang **„Music Assistant (Onkyo, via LAN)“**. Startet automatisch per
  User-Dienst `raop-music-assistant.service` (Kopie in `~/.config/systemd/user/`, hängt an pipewire.service):
  `systemctl --user status raop-music-assistant`. Port 7331 ist fest eingetragen – vergibt Music Assistant
  mal einen anderen Port, in der .conf anpassen (`avahi-browse -rt _raop._tcp | grep -A3 Music`).
  Music Assistant bietet genauso „sony-wohnzimmer | Music Assistant“ auf Port 7607 an (gleiches Problem).
  Getestet 2026-12-05: Stream kommt in Music Assistant an.
- **ReSpeaker-Mikro liefert nach dem Neustart 0 Samples** (Mikro „tot“, obwohl RUNNING/nicht stumm).
  Lösung: Karten-Profil einmal aus- und wieder einschalten:
  `pactl set-card-profile alsa_card.usb-SEEED_ReSpeaker_4_Mic_Array__UAC1.0_-00 off` und dann
  `… output:analog-stereo+input:mono-fallback` (oder in pavucontrol → Konfiguration).
