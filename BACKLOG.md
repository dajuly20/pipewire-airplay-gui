# Backlog airplay-panel

Product Owner: Julian · Koordinator: Hauptsitzung · Grundlage: `KONZEPT-GUI.md` (Konzept 2.0)
Status: `offen` · `läuft` · `Review` · `fertig` · `blockiert`

## ⚠ Höchste Priorität (Julian, 05.12.): Ton und Mikro dürfen nie wegbrechen
| # | Aufgabe | Rolle | Status |
|---|---|---|---|
| P-1 | ✅ ADR-0005: kein Neustart von pipewire/pipewire-pulse/wireplumber in irgendeinem Codepfad; Discover nur als eigener Prozess; Migration ohne Neustart; Notfall-Neustart nur nach Rückfrage + automatische Wiederverbindung (Chrome/Claude, USB-Mikro mit Pegelprüfung) | architekt | läuft |
| P-2 | ✅ `--restart-pipewire` entfernt; WirePlumber-Zustand wird nie geschrieben, tote Einträge nur gemeldet; BusyStreaming/--force, install_also, legacy_pending | backend-entwickler | fertig (Review: ja) |
| P-3 | ✅ Test: kein `restart`/`stop` von pipewire*/wireplumber im Code (AST/Text), Review-Prüfpunkt in code-reviewer.md | backend-entwickler + code-reviewer | fertig (Review: ja) |

| P-3b | Lücken in guard_argv schließen (Review 05.12.): *.slice/exit.target/shutdown.target/--job-mode=isolate sperren oder Positivliste; systemd-D-Bus (busctl/gdbus/dbus-send/qdbus) grundsätzlich sperren außer lesend; Shells/Interpreter als Programm sperren, `env -S…`; pw-cli d/um/q, killall5, fuser -k, pactl suspend-*; Permit-Referenzen statisch verbieten; asyncio/Gio.AppInfo/ctypes-Prozessstarts; Restore prüft Unit-Inhalt; `-p MainPID show` nicht sperren; sec.pid bevorzugen | backend-entwickler | siehe S2-1 (fertig, Review läuft) |
| A-1 | Automatisch starten (Julian): `airplayctl install` → eigener Dienst `enable --now` + Tray sofort + Autostart; Pakete: globale Aktivierung + XDG-Autostart, Sofortstart in laufender Sitzung klären; Flatpak/Snap: Background-Portal. Live-Test: nach install ohne Abmelden sind Dienst + Tray da, nach Neuanmeldung ebenfalls | release-paketierer + backend-entwickler | teilweise: Suchdienst `install` → enable + sofort über apply, startet bei Anmeldung (S2-2); Tray-Autostart (`~/.config/autostart/…desktop`, abgeschalteter Autostart bleibt) + Sofortstart per `systemd-run --user` (S2-8, Code fertig, Live-Test offen); Pakete, Portal offen (Phase 3+) |
| M-1 | ✅ Makefile: `make install` (check → uninstall Altlasten → pipx → airplayctl install, sobald vorhanden), `make uninstall`, `check`, `status`, `test`; getestet mit Wegwerf-pipx, PipeWire unberührt | Koordinator | fertig |
| M-2 | `make check` an `airplayctl check` übergeben, sobald es existiert (✅ ruft es auf, wenn vorhanden – die eigene Grundprüfung läuft noch davor); Spaltenausrichtung bei Umlauten | backend-entwickler | teilweise (Ausrichtung offen) |
| P-4 | ADR-0005 an Julians Entscheidung anpassen: Notfall-Neustart nur nach Rückfrage als einziger gekapselter Codepfad (+ danach Reparatur mit Rückfrage); Test erlaubt Neustart nur dort | architekt | offen |

**Bis P-1–P-3 erledigt sind: keine Live-Schritte, die PipeWire neu starten.**

## Sprint 2 – „Es läuft“ (gestartet 05.12.2026 abends)
**Ziel (Julian: „Ich will, dass das läuft“):** `make install` richtet den eigenen Suchdienst ein und startet ihn
sofort; alle AirPlay-Lautsprecher inkl. Music Assistant (repariert auf die LAN-Adresse) sind als Ausgänge da,
leise Startlautstärke, Hörtest mit Julian bestanden. Nie ein Neustart von PipeWire/pipewire-pulse/WirePlumber.

| # | Aufgabe | Rolle | Status |
|---|---|---|---|
| S2-1 | P-3b: Lücken in guard_argv schließen (siehe P-3b) | backend-entwickler (A) | fertig (Review läuft) |
| S2-2 | Phase 1: Discover-Config-Generator (stream.rules nach ADR-0002/0005, feste node.name `airplay.<id>`, raop.ip explizit, ausgeblendete nicht anlegen), eigene User-Unit, `airplayctl apply` (atomisch, Sperre, nur eigene Unit neu, Rückfall), `airplayctl check` (lesend), `airplayctl install` (check → Altlasten → Unit + Autostart-Platzhalter → enable --now → apply), uninstall kennt eigene Dateien. **Übergang:** solange das alte raop-discover im Haupt-PipeWire läuft, nur Ziele anlegen, die es nicht schon bedient (kein Duplikat); nach Rechnerstart alle. Startlautstärke ≤ 30 % | backend-entwickler (B) | fertig (Review läuft; Probeläufe check/apply/install am Laptop ok, Hörtest offen) |
| S2-3 | Review S2-1 + S2-2 (MUSS-Regel blockierend) | code-reviewer | offen |
| S2-4 | Live: `make install`, Ausgänge prüfen, Hörtest **leise** (20 %) Onkyo über MA, dann Küche; Ton/Mikro der Apps bleibt ungestört (PIDs von pipewire* unverändert) | Koordinator + Julian | **Onkyo über MA: Hörtest ok (19:48, Julian hörte den Testton)**; Küche offen |
| S2-9 | **Julian 05.12.: Ziele per Häkchen aus-/einblenden.** Großes Fenster (ADR-0004 §6), Bereich **Ziele**: je Lautsprecher Häkchen „anzeigen“; abgewählt = Ausgang wird gar nicht angelegt (Regel `rules.hide_ids`, verschwindet auch aus Sound-Menü/pavucontrol). Speichern in `settings.yaml` (ADR-0003: Programm schreibt nur dort, `config.yaml` bleibt beim Menschen), danach `apply` = nur eigenen Suchdienst neu starten (nie PipeWire). Schnellwahl „nur über Music Assistant anzeigen“ (alle Direktwege aus). Voraussetzung: config.yaml/settings.yaml lesen+schreiben. Ausgeblendete im Fenster grau weiter sichtbar, damit man sie wieder einschalten kann; `airplayctl hide/show <id>` für die Kommandozeile | gui-entwickler + backend-entwickler | **Backend fertig (Review offen):** config.yaml/settings.yaml laden/prüfen/schreiben (ADR-0003 + Nachtrag `rules.hide_ids`), `services/visibility.py` (`set_hidden`, `hidden_ids`, `only_music_assistant`, `show_all`, `visibility`), `airplayctl hide <id>…\|--direct`, `show <id>…\|--all` (Probelauf, `--yes`, `--no-apply`, `--force`, `--json` schema_version 1); Review-Fixes umgesetzt (offline Ausgeblendete per state.json ausgeschlossen, relative Schreibvorgänge unter Sperre, `--direct` ohne MA-Ziel verweigert, `locked="invalid"`); **GUI fertig (Code + Tests):** Häkchen „anzeigen“ je Ziel im Fenster (gesperrt mit Tooltip bei config.yaml/Muster), Schnellwahl „Nur über Music Assistant“/„Alle anzeigen“, Anwenden als Prozess `airplayctl hide\|show … --yes`, BusyStreaming → Hinweis „gespeichert, wird angewendet …“; Live-Test offen |
| S2-10 | **Julian 05.12.: Status ist „underwhelming“.** Das Statusfenster zeigt nur den Text von `airplayctl status`. Ersetzen durch die Ansichten aus dem Mockup (Canvas, Seite „Konzept 2.0“): **Ziele** als Liste mit Zustandspunkt + Etikett (streamt/Pause/bereit/nicht erreichbar), Weg (direkt / über Music Assistant), Adresse inkl. „repariert statt …“, Lautstärke, Standard, Play/Pause/Trennen, Häkchen „anzeigen“ (S2-9); **Diagnose** je Ziel mit Prüfschritten und Vermutung; Kopfzeile mit Zusammenfassung („6 Ziele · 1 streamt · 3 Adressen repariert“), Hinweise farbig statt Textblock. Live aktualisiert über pw-dump --monitor | gui-entwickler | **Neu nach Mockup aufgebaut (Julian „wie das Mockup“):** Kopfleiste mit Logo, Navigation Ziele·Programme·Regeln·Diagnose, Ziele-Tabelle (Punkt·Ziel·Wiedergabe·Lautstärke·Standard·★), Diagnose mit Zielliste/Prüfschritten/Urteil/Werkzeug-Karten/Ereignissen, Regeln (Adressen, Ausblenden lesend), Programme (Platzhalter + pavucontrol), Einrichtung (Platzhalter); hell/dunkel; Code + Tests fertig, Live-Test offen |
| S2-7 | **Neu (Hörtest 05.12.):** Ein Programm, das Pegel mitliest (pavucontrol, Lautstärkeregler mit Pegelanzeige), weckt *alle* AirPlay-Ausgänge: Der Laptop verbindet sich dann mit jedem Lautsprecher und belegt ihn mit Stille für die ganze WG; der direkte Onkyo-Ausgang hat dabei MA vom Onkyo verdrängt, die MA-Verbindung hing danach stumm. Lösung suchen (z. B. AirPlay-Ausgänge nur mitlesen lassen, wenn sie ohnehin spielen; im Tray/`airplayctl status` warnen „hält N Lautsprecher belegt“). Außerdem: kommt direkt nach dem Ende einer MA-Sitzung (≈2 s) eine neue, startet MA sie nicht → kurz warten oder Wiederholung | architekt + backend-entwickler | offen |
| S2-8 | **Tray Phase 2, erster Stand:** `pipewire-airplay-gui` mit Variante A (Cinnamon: XApp + Popup mit Regler, Rechtsklick-Menü, Mausrad), B (AppIndicator-Menü), ohne Host Fenster; „Jetzt läuft“ (MPRIS-Titel), Pause/Abspielen, Trennen (Pause → verschieben, sonst stumm), Ausgang wählen (= Standard, gemerkte Ziele per pw-metadata -1 freigeben), Neu einlesen, Status, Beenden; Zustandssymbole (rote Note + Zeichen, Julian 05.12.); einzige Instanz; install: Autostart + Sofortstart; uninstall: Tray beenden (GAction quit) | gui-entwickler | Review-Fixes umgesetzt (B1 systemd-run-Positivliste, S1–S7, K1–K11); **Live-Test mit Julian offen** (Popup-Lage/Fokus, Pause/Trennen/Ausgang/Mausrad, WP-Verhalten nach move/-1, B auf KDE/GNOME) |
| S2-11 | **uninstall entfernt alle AirPlay-Ausgänge** (Julian): Tray beenden, Standard vorher lokal, RAOP-Module im Haupt-PipeWire (`pw-cli destroy <id>`) und pipewire-pulse (`pactl unload-module <index>`) entladen – nur geprüfte IDs mit `RaopUnloadGrant` (ADR-0006), Nutzer-Configs in `pipewire(-pulse).conf.d` sichern + entfernen, systemweite Configs/paprefs nur melden, BusyStreaming | gui-entwickler (Auftrag Koordinator) | Live 20:16: Modul-destroy wirkungslos (`r--m-`) → jetzt RAOP-**Nodes** des Haupt-Daemons zerstören (Grant `pw_nodes`), nach jedem Schritt neu lesen, „[nicht möglich]“ ehrlich melden (ADR-0006); `make uninstall FORCE=1`; Live-Wiederholung offen |
| S2-12 | Tray-Menüpunkt „Kein Ton? Reparieren“ (ADR-0004 §3/§4) fehlt noch („Fenster öffnen“ ✅ mit S2-10); Fenster-Bereiche „Programme“/„Regeln“; Tray erkennt einen später auftauchenden Tray-Host nicht (NameOwnerChanged); `pw-dump --monitor` statt Abfrage alle 5 s | gui-entwickler | offen |
| S2-13 | **Tray-Popup Variante A wie Mockup „V2-Tray“** (Julian): Logo-Kopf, „Jetzt läuft“-Karte (streamt/Pause/nichts aktiv/Fehler farbig), runde Pause, Trennen-Pille, Regler mit %, Zielliste mit ● ★ und Zustands-Chip, „Alle Ziele …“/„Kein Ton? Diagnose …“; Tray-Symbol bleibt rote Note | gui-entwickler | Code + Tests fertig, Live-Test offen |
| S2-14 | „Letzte Ereignisse“ (Ringpuffer 200 im TrayMonitor: gefunden/weg, repariert, Stream an/aus, Aktionen, apply/hide/show, Fehler) und „Erweiterten Mixer öffnen (pavucontrol)“ über `systemd-run --user` (Unit pipewire-airplay-gui-mixer) mit Warnhinweis „liest alle Ausgänge mit“ | gui-entwickler | Code + Tests fertig, Live-Test offen |
| S2-15 | Offen aus Grafik-Review 05.12.: Diagnose-Schritt „Erreichbar“ (TCP/RTSP-Prüfung, G13), Einrichtung als eigener Erststart-Dialog statt Platzhalterseite (G16), Programme-Seite mit echten Zeilen (Programm · spielt auf · Steuerung, „nur jetzt“/„immer so“), Regeln bearbeiten (Muster, Umbenennen, eigene Ziele, Reparatur-Modus, Anwenden) | gui-entwickler + backend-entwickler | offen (Sprint 3) |
| S2-5 | Doku überall (README, INSTALL, CLAUDE.md, BACKLOG, Makefile-Kommentare): check/apply/install/status, Übergang, Startlautstärke | doku-ux/Koordinator | fertig (nach Hörtest S2-4 „Getestet“-Zeile nachziehen) |

## Sprint 1 – Fundament (geplant 2026-12-05)
**Ziel:** Am Ende zeigt `airplayctl status --json` alle AirPlay-Ziele mit reparierter Adresse und Zustand, rein
lesend, getestet mit echten Fixtures. Die riskanten Annahmen aus Konzept Abschnitt 10 sind live geklärt.

| # | Aufgabe | Rolle | hängt ab von | Status |
|---|---|---|---|---|
| S1-1 | Fixtures vom Laptop aufzeichnen (pw-dump, pactl json, avahi-browse/-resolve, ip route) + Anleitungen für Live-Tests 1–7 | qa-tester | – | fertig |
| S1-2 | ADR-0001 Paketstruktur und Bibliotheks-Schnittstellen · ADR-0002 Discover-Prozess als Dienst **und** Kindprozess (Store-Variante) · ADR-0003 Config-Schema `config.yaml` | architekt | – | fertig (Review offen) |
| S1-2b | ADRs auf Konzept 2.1 + Namen (pwairplay, pipewire-airplay-gui) + Entscheidungen von Julian anpassen | architekt | – | fertig |
| S1-2c | ADR-Nachträge: Avahi Server2/ServiceBrowserPrepare ist vorhanden (API 516); Journal-Fehlerschwelle neu (1 Zeile/s je hängendem Ausgang, Zeilen ohne Gerätebezug); pw-dump-monitor-Format (entfernt = info:null) | architekt | – | fertig |
| S1-3 | Projektgerüst ``: pyproject, Paketlayout nach ADR-0001, pytest, Lint | release-paketierer | S1-2 | fertig |
| S1-4 | Bibliothek lesend: avahi-Parser, Adress-Prüfung (Route, fe80::, eigene Docker-Netze) + Auflösung, Zustand aus pw-dump, `airplayctl status [--json]` | backend-entwickler | S1-1, S1-3 | fertig |
| S1-5 | Review von S1-3 und S1-4 | code-reviewer | S1-3, S1-4 | fertig: nichts Blockierendes, 8× „sollte“ |
| S1-8 | Review-Befunde beheben (Avahi-Freigabe, Rückfall, Identität, macvlan, Steuerzeichen, Exit-Codes, Import-Test, Kleinigkeiten) | backend-entwickler | S1-5 | fertig (Nach-Review: commitbar) |
| S1-9 | `airplayctl uninstall` (Probelauf, Sicherung, --restore, Altlasten + WirePlumber-Zustand, optional PipeWire-Neustart) + 4 Kleinigkeiten aus Nach-Review | backend-entwickler | S1-8 | fertig (Review: freigegeben, 7× sollte offen; live ausgeführt 18:08) |
| S1-10 | Review-Befunde uninstall: WirePlumber nach Stop-Fehler wieder starten, Signale im kritischen Abschnitt sperren, Sicherungspfad bei Abbruch ausgeben, Root/unknown-Unit abbrechen, Hinweistexte, Manifest-Felder prüfen (mode, link_target), wpstate nur an \n trennen, Konzept 6/ADR-0002 §5 nachziehen | backend-entwickler + architekt | S1-9 | offen |
| S1-6 | Live-Tests 1–4 (Dienst-Neustart bei laufendem Stream, PipeWire-Neustart, Hörtest reparierte Adressen, Trennen) | Koordinator + Julian | S1-1 | offen |
| S1-7 | README-Gerüst für airplay-panel (was es kann, was nicht, AirPlay 1) | doku-ux | – | fertig (Fragen offen) |

Parallel startbar: S1-1, S1-2, S1-7. Danach S1-3 → S1-4 → S1-5. S1-6 wenn Julian Zeit hat und gerade keine Musik läuft.

## Product Backlog (spätere Sprints)
| Thema | Inhalt | Phase |
|---|---|---|
| apply mit Rückfall | Config → stream.rules → Discover-Dienst neu → Ausgänge prüfen → sonst zurück (✅ Sprint 2, S2-2) | 1 |
| Discover-Dienst | systemd-User-Unit (✅ Sprint 2) + Kindprozess-Modus (offen) | 1 |
| install/uninstall | Fähigkeitsprüfung + alte Einrichtung entfernen (✅ Sprint 2); Distro-Erkennung, pkexec-Installation offen | 1 |
| Trennen + Schutz bei Verlust | Streams verschieben, MPRIS-Pause bei eindeutiger Zuordnung, Ereignisse aus pw-mon | 1–2 |
| Tray + Fenster | Ziele, Programme, Regeln, Diagnose, Einrichtungsdialog (Mockups) | 2 |
| Distro-Tests | Container Debian/Fedora/Arch/openSUSE, Tray auf GNOME/KDE/XFCE | 3 |
| Pakete | GitHub + pipx + .deb, AUR, PPA, COPR, Flathub, Snap (Konzept Abschnitt 8) | 3–4 |
| Name / Marke | endgültiger Name vor Store-Veröffentlichung („AirPlay“ ist eine Apple-Marke) | vor 4 |
| legacy | setup-airplay.sh + raop-*.conf/.service nach `legacy/`, alte Einrichtung abschalten | nach Phase 1 |
