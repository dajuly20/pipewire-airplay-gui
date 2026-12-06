# CLAUDE.md – PipeWire AirPlay GUI (RAOP) · pipewire-airplay-gui

Repo: https://github.com/dajuly20/pipewire-airplay-gui (öffentlich). Bis 05.12.2026 entstanden in
`~/BashScripts/claudeProjects/musicAssistantStreamToByAirPLay` (dort bleibt die alte Bastellösung `setup-airplay.sh`).

Projekt: AirPlay-Lautsprecher (AirPlay 1/RAOP) unter Linux zuverlässig als PipeWire-Ausgänge nutzbar machen,
mit Tray + Fenster (`pipewire-airplay-gui`) und CLI (`airplayctl`). Läuft auf jeder Distribution mit PipeWire,
zu Hause auf Cinnamon. Music Assistant ist nur ein Ziel, keine Integration.

## Wichtige Dateien
| Datei | Inhalt |
|---|---|
| `KONZEPT-GUI.md` | **Konzept 2.1**, verbindlich. Abschnitt 0 = Julians Entscheidungen, 0a = Review-Änderungen |
| `KONZEPT-GUI-v1.md`, `REVIEW-2026-12-05.md` | Vorgeschichte, Review von setup-airplay.sh |
| `BACKLOG.md` | Product Backlog + aktueller Sprint |
| `Makefile` | `make install` (check → Altlasten entfernen → pipx → `airplayctl install --yes`, startet den Suchdienst sofort), `make uninstall`, `check` (ruft `airplayctl check`), `status`, `test` |
| `src/pwairplay/cli/__init__.py` | `airplayctl` mit `check`, `status`, `apply`, `install`, `ensure`, `uninstall`, `hide`, `show`, `repair`, `restart-pipewire` (ändernde Befehle ohne `--yes` = Probelauf; `ensure` ist idempotent) |
| `src/pwairplay/services/ensure.py` | R-10 (0.1.1): `ensure --prestart` (ExecStartPre der Paket-Unit: fehlende discover.conf erzeugen, voll oder Start-Config, kein systemctl) und `ensure` (Tray: einschalten/starten, nie restart; ohne Unit → install; maskiert → nichts) |
| `src/pwairplay/config/__init__.py` | ADR-0003: `config.yaml` (nur Mensch) + `settings.yaml` (nur Programm) laden, prüfen, zusammenführen (Listen vereinigt, sonst config.yaml gewinnt); `update_settings` = einziger Schreibweg (atomar, `.bak`, unbekannte Schlüssel bleiben); Fehler → apply verweigert, Exit 78 |
| `src/pwairplay/services/busy.py`, `hide_now.py` | S2-16: „belegt“ nur bei hörbarem Ton (Pegel am Monitor ≥ −60 dBFS, nur betroffene Ausgänge); Ausblenden ohne Neustart = eigene `airplay.<id>`-Nodes zerstören (`OwnNodeDestroyGrant`), Neustart nachgeholt (`apply-pending`) |
| `src/pwairplay/services/visibility.py` | S2-9 Ziele aus-/einblenden: `set_hidden`, `hidden_ids`, `only_music_assistant`, `show_all`, `visibility` (Zeilen fürs Fenster, `locked` = in config.yaml/Muster), `is_music_assistant`; speichert `rules.hide_ids` in settings.yaml, wirksam per apply |
| `src/pwairplay/services/repair.py`, `services/levels.py`, `system/signals.py` | 0.1.2: `airplayctl repair [--yes]` ohne Neustart: Mikro-Pegel parallel (bis 5 s auf echte Daten warten; nur bei keine Samples/digitale Null Kartenprofil aus/an mit `CardProfileGrant`, Pegel nur mit `MicLevelGrant`), alte Chrome/Claude-Audio-Dienste per PID (`signals.terminate`, einziger Ort mit `os.kill`) |
| `src/pwairplay/control/emergency.py` | 0.1.2: `airplayctl restart-pipewire --yes`, **einziger** Pfad mit `AudioRestartPermit` (Julian 06.12.: Knopf nur mit Rückfrage), danach automatisch repair; ADR-0005 Nachtrag 0.1.2 |
| `src/pwairplay/services/check.py` | `airplayctl check [--json]`: Voraussetzungen, Suchdienst, Altlast, Firewall – nur lesend |
| `src/pwairplay/services/discover.py` | Discover-Config (`stream.rules`, `node.name = airplay.<id>`, `raop.ip` explizit, Startlautstärke 30 %, Deckel 100 %) und User-Unit `pipewire-airplay-gui-discover.service` |
| `src/pwairplay/services/apply.py` | `airplayctl apply`: Config schreiben, nur den eigenen Suchdienst neu starten, prüfen, Rückfall; Übergangs-Config unter `/run/user/<uid>/pipewire-airplay-gui/` solange altes raop-discover im Haupt-PipeWire läuft |
| `src/pwairplay/services/install.py` | `airplayctl install`: check → Altlast entfernen → Unit → enable → apply → Tray-Autostart (`~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop`) → Tray sofort per `systemd-run --user` (Unit `pipewire-airplay-gui-tray`), wenn grafische Sitzung |
| `src/pwairplay/monitor/window.py` | Modell von Fenster (S2-10) und Popup (S2-13) nach Mockup: Ziel-Zeilen (Punkt, Zustand + Programm, Adresse/repariert, ★ = angezeigt), Diagnose-Schritte + Urteil, Adressen/Ausblenden, Ereignisse; Anzeige in `gui/window.py`, `gui/popup.py`, Farben/CSS/SVG in `gui/style.py` |
| `src/pwairplay/monitor/tray.py` | Tray-Logik ohne gi: Zustand (pw-dump, Statusbericht, MPRIS, Unit), Menümodell, Trennen-/Auswahl-Plan, `TrayMonitor` |
| `src/pwairplay/control/` | `audio.py` (wpctl set-default/set-volume --limit, pactl move-sink-input über `object.serial`), `mpris.py` (busctl, Zuordnung Stream↔Player) |
| `src/pwairplay/gui/` | Tray `pipewire-airplay-gui`: `app.py` (Gtk.Application, einzige Instanz), `tray/` (A = XApp + Popup auf Cinnamon, B = AppIndicator, sonst Fenster; `PIPEWIRE_AIRPLAY_GUI_TRAY=a\|b\|window`), `popup.py`, `window.py` |
| `src/pwairplay/services/program_state.py` | Programmzustand `state.json` (bekannte Ziele, `volume_initialized`) |
| `src/pwairplay/services/uninstall.py` | `airplayctl uninstall`: Tray beenden (GAction quit + `systemctl --user stop pipewire-airplay-gui-tray`), Standard auf lokal, **alle** RAOP-Module entladen (Haupt-PipeWire `pw-cli destroy <id>`, pipewire-pulse `pactl unload-module <index>`, nur mit `RaopUnloadGrant`, ID vorher neu geprüft, ADR-0006), Altlast + Nutzer-Configs + eigene Dateien entfernen (Sicherung, `--restore`); systemweite Configs nur melden |
| `README.md`, `INSTALL.md` | Nutzer-Doku; die alte Übergangslösung `setup-airplay.sh` liegt in BashScripts, nicht hier |
| `docs/linux-audio-stapel.html` | Erklärseite Linux-Audio (Artifact) |
| `src/`, `tests/`, `packaging/`, `pyproject.toml` | Code (Python-Paket `pwairplay`, Tests, Paketierung) |
| `docs/adr/` | Architektur-Entscheidungen |

Mockups: Design-Canvas https://claude.ai/artifact/S1kncVRcULN2PaS4nbGMHT (Seite „Konzept 2.0“).

## Arbeitsweise: Koordinator + Team (Scrum-artig)
- **Product Owner:** Julian. Entscheidet Umfang, Reihenfolge und alles in Konzept Abschnitt 0.
- **Koordinator (Scrum Master + Tech Lead):** die Hauptsitzung. Plant Sprints in `BACKLOG.md`, verteilt Aufgaben an
  die Subagents, prüft Ergebnisse, führt Live-Schritte am Laptop mit Julian durch, committet.
- **Team** (`.claude/agents/`): `architekt`, `backend-entwickler`, `gui-entwickler`, `qa-tester`,
  `code-reviewer`, `release-paketierer`, `doku-ux`, `grafik-designer`.
- Unabhängige Aufgaben parallel an Subagents geben; jedem Auftrag Ziel, Dateien, Grenzen und „fertig heißt“ mitgeben.

**Definition of Done (je Aufgabe)**
1. Umgesetzt wie im Konzept/ADR; Abweichungen begründet.
2. `pytest -q` grün, neue Logik hat Tests (offline, mit Fixtures).
3. Bei GUI-Änderungen hat `grafik-designer` mit den Mockups verglichen (erst grobe Struktur: Bereiche, Tabellen,
   Spalten; dann Optik) und der `gui-entwickler` die Befunde umgesetzt. Danach hat `code-reviewer` den Diff
   geprüft, blockierende Befunde sind behoben.
4. Texte von `doku-ux` geprüft, wenn Nutzer sie sehen.
5. Koordinator hat das Ergebnis selbst angesehen; erst dann Commit.

## Harte Regeln (für alle, auch Subagents)
- **Nie** Haupt-PipeWire, WirePlumber oder pipewire-pulse neu starten (trennt Chrome/Claude vom Ton, ReSpeaker hängt
  danach). Ist es doch nötig: Julian vorher fragen und hinterher Chrome/Claude neu starten lassen.
  Einzige Ausnahme im Code: `control/emergency.py` (`airplayctl restart-pipewire --yes`, nur auf Klick mit Rückfrage,
  live nie durch Subagents).
- Module im Haupt-PipeWire/pipewire-pulse entladen (`pw-cli destroy`, `pactl unload-module`) ist kein Neustart, aber
  nur `airplayctl uninstall` darf es: nur RAOP-Module, nur unmittelbar vorher geprüfte IDs, nur mit `RaopUnloadGrant`
  (ADR-0006). Live nur mit Julian.
- **Nie** Prozesse per Namensmuster beenden. Ein breites `pgrep -f` traf hier schon den Audio-Dienst der Claude-App.
- Kein sudo direkt; dafür die tmux-Pane-Bridge (siehe `~/BashScripts/CLAUDE.md`).
- Live-Tests mit Ton (Hörtest, Trennen, Dienst-Neustart während Wiedergabe) nur mit Julian; vorher fragen, ob gerade
  Musik läuft.
- Subagents committen nicht; Commits macht der Koordinator, nur die eigenen Dateien
  (`done/2026-12-03.md` und LibreOffice-Dateien gehören nicht dazu).

## Laptop-Fakten (Stand 2026-12-05)
Mint 22.3, PipeWire 1.0.5, WirePlumber 0.4.17, Cinnamon mit `xapp-sn-watcher` (zeigt AppIndicator-Symbole).
Music Assistant ist am 2026-12-05 umgezogen: Rechnername jetzt `music.local` → 192.168.188.197 (vorher
d5369777-music-assistant.local → .178). Gemeldet wird 172.17.0.1, das ist die **eigene** docker0-Adresse des Laptops
(`ip route get` → `local … dev lo`). Küche (pi4) meldet fe80::…, richtig 192.168.188.77. Jedes Ziel kommt doppelt
(Kabel .3 + WLAN .121). UFW-Dienst läuft, Firewall aber aus (`/etc/ufw/ufw.conf`: ENABLED=no; `systemctl is-active ufw` täuscht). Eigene Docker-Netze 172.17–172.24. `pactl -f json` zerstört Umlaute → pw-dump lesen.
Der alte Extra-Dienst `raop-music-assistant` wurde auf .197 umgestellt (Beweis, dass feste Adressen veralten).
Seit 05.12.2026 abends: `raop-discover.conf` hat `stream.rules` (nur 192.168.x, fe80 nur pi4remoteAudioSink); damit
kommen die MA-Eingänge mit .197 an (Hörtest Onkyo über MA ok). Extra-Dienst `raop-music-assistant` deaktiviert,
`setup-airplay.sh` richtet ihn nur noch mit `--with-ma` ein. Standard-Ausgang: `raop_sink.music.local.192.168.188.197.7331`.

## Doku-Regel
Jede Änderung an Bedienung, Befehlen oder Installation **sofort** in README.md, INSTALL.md, CLAUDE.md und
BACKLOG.md nachziehen (Julian 05.12.: „überall dran denken“). Prüfen: `grep -rn` nach alten Befehlen.
