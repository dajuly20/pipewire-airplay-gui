# Synthetische Fixtures (von Hand gebaut, nicht vom System aufgenommen)

| Datei | Zweck |
|---|---|
| `pw-dump-streaming.json` | Kleines pw-dump (S1-4) für Ausgang-Zustände und Programme, wie es **nach** einem `apply` aussehen soll: eigener Discover-Prozess (Client 500, PID 951234) mit `airplay.<id>`-Ausgängen. `airplay.onkyo-…-music-assistant` **running** mit Chrome-Stream (zwei Links, ein Programm) und Standardausgang, Lautstärke 0.027 roh = 30 %; `airplay.kueche` suspended + Altlast `raop_sink.pi4…fe80…` (Haupt-PipeWire, Modul 205 mit `raop.name` „E45F01642431@Küche“) → Duplikat; `airplay.sony-wohnzimmer` **idle** mit pausiertem Firefox (Flatpak-App-ID) → Etikett „Pause“; `airplay.sony-wohnzimmer-music-assistant` **error**; `raop_sink.unbekannt.local…` ohne Ziel → `unmapped_output`; Modul raop-discover im Haupt-PipeWire. |
