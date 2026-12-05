# ADR-0004: Tray und Oberfläche (Variante A/B, Erkennung, Rückfall, Symbole)

- **Status:** vorgeschlagen (Architekt, 2026-12-05, S1-2b, Nachträge S1-2c: App-ID, Mausrad B, Sendefehler,
  fremde Namen)
- **Bezug:** KONZEPT-GUI.md Abschnitt 0 (Oberfläche, Tray), 0a.13, 5 · ADR-0001 (Importregeln, `control`), ADR-0002
  (`monitor`), ADR-0003 (`state.json`, `volume`)

## Kontext
Julian hat entschieden (Abschnitt 0): **A auf Cinnamon** (XApp-Statussymbol, eigenes Popup mit Reglern), **B überall
sonst** (AppIndicator-Textmenü mit Symbolen, ohne Lauter/Leiser); ohne Tray-Host öffnet das Fenster. 0a.13: Zustand
auch über Form/Punkt (einfarbige Symbole), Mittelklick nicht für Trennen (auf Cinnamon = stumm schalten).

Geprüft am Laptop (lesend): `XDG_CURRENT_DESKTOP=X-Cinnamon`; gir1.2-xapp-1.0 3.2.4 und
gir1.2-ayatanaappindicator3-0.1 0.5.93 installiert; `XApp.StatusIcon.any_monitors()` = True;
`org.kde.StatusNotifierWatcher.IsStatusNotifierHostRegistered` = true (xapp-sn-watcher). `XApp.StatusIcon` bietet
`set_icon_name`, `set_tooltip_text`, `set_label`, `set_primary_menu`/`set_secondary_menu`, `popup_menu`, `get_state`
(nativ / Rückfall / keine Unterstützung) und Klick-, Scroll- und Zustands-Signale mit Position und Panel-Lage.
AppIndicator-Menüs (dbusmenu) können nur Einträge, Häkchen, Radio, Untermenüs, Trenner und Symbole – keine Regler,
keine Knöpfe nebeneinander.

## Entscheidung

### 1. Aufbau
```
pwairplay/gui/
  app.py            # Gtk.Application (einzige Instanz, App-ID io.github.dajuly20.PipewireAirplayGui), main()
  tray/
    base.py         # TrayFrontend (Protocol): show(model), set_state(icon_state), destroy(); Ereignisse an app
    xapp.py         # Variante A: XApp.StatusIcon + PopupWindow
    indicator.py    # Variante B: AyatanaAppIndicator3 (Rückfall: AppIndicator3) + Gtk.Menu
    select.py       # Erkennung + Rückfall (Abschnitt 2)
  popup.py          # A: eigenes Popup (Gtk.Window, Typ POPUP, Lage aus Klickposition + Panel-Lage)
  window.py         # Fenster: Ziele · Programme · Regeln · Diagnose
  icons/            # (in data/icons/hicolor/scalable/status/) einfarbige -symbolic-Symbole
```
Tray und Fenster lesen nur einen gemeinsamen Zustand (`StatusReport` aus `monitor`, ADR-0001) und rufen
`pwairplay.control`/`services` auf. Keine Logik in Tray-Klassen außer Anzeige und Weiterleitung.

### 2. Erkennung und Rückfall (`tray/select.py`)
Reihenfolge beim Start, danach erneut bei Änderungen (Busname-Besitzer, XApp `state-changed`):
1. **A**, wenn `XDG_CURRENT_DESKTOP` (durch `:` getrennt) `X-Cinnamon` oder `Cinnamon` enthält **und** typelib
   `XApp-1.0` ladbar **und** `XApp.StatusIcon.any_monitors()` wahr. Fällt `get_state()` später auf „keine
   Unterstützung“ → wie 4.
2. **B**, wenn typelib `AyatanaAppIndicator3-0.1` (sonst `AppIndicator3-0.1`) ladbar **und** auf dem Session-Bus
   `org.kde.StatusNotifierWatcher` einen Besitzer hat **und** `IsStatusNotifierHostRegistered` wahr ist.
3. Cinnamon ohne XApp-Monitor, aber mit SNI-Host → B (sinnvoller Rückfall innerhalb von Julians Regel: A geht nicht).
4. **Kein Tray-Host** (z. B. GNOME ohne AppIndicator-Erweiterung): **Fenster öffnen**, mit Hinweis in der Diagnose
   („Kein Tray-Bereich gefunden; für GNOME die Erweiterung AppIndicator installieren“). Schließen des Fensters beendet
   das Programm dann **nicht**, wenn der Discover-Prozess als Kind läuft (ADR-0002, sonst wären die Ausgänge weg),
   sondern minimiert; sonst beendet es.
5. Taucht ein Host später auf (NameOwnerChanged), wird das Tray-Symbol nachträglich angelegt; ein offenes Fenster
   bleibt offen.
- Kein XEmbed-/`Gtk.StatusIcon`-Rückfall (veraltet, unter Wayland unsichtbar).
- Umgebungsvariable `PIPEWIRE_AIRPLAY_GUI_TRAY=a|b|window` erzwingt eine Variante (für Tests 6 und Fehlersuche).
  Variante A außerhalb von Cinnamon ist **nicht** vorgesehen (Entscheidung Julian), auch wenn XApp-Applets in MATE/Xfce
  es könnten.

### 3. Variante A (Cinnamon): XApp-Statussymbol + eigenes Popup
- **Linksklick:** Popup an der Klickposition (Panel-Lage beachten: unten/oben/links/rechts). Inhalt nach Mockup:
  „Jetzt läuft“ (Ziel, Titel, Programm), Knöpfe Play/Pause und **Trennen**, Lautstärkeregler (endet bei
  `volume.max_percent`), Liste der Ziele als Auswahl (gewählt = System-Standardausgang, Abschnitt 0), unten
  „Fenster öffnen“ und „Kein Ton? Reparieren“. Popup schließt bei Fokusverlust und Esc.
- **Rechtsklick:** kurzes Gtk.Menu (`set_secondary_menu`): Fenster öffnen, Neu einlesen, Beenden.
- **Mausrad:** Lautstärke des aktiven Ziels in 5-%-Schritten, mit Deckel (`wpctl set-volume --limit`).
- **Mittelklick: nichts** (bzw. wie Linksklick). Nicht Trennen: auf Cinnamon bedeutet Mittelklick bei Ton-Symbolen
  „stumm“, Trennen wäre eine Überraschung und unterbricht Wiedergabe.
- Tooltip: „<Ziel>: <Zustand>“ bzw. „Kein AirPlay-Ausgang aktiv“.

### 4. Variante B (überall sonst): AppIndicator-Textmenü mit Symbolen
Menü (wird bei Zustandsänderung neu aufgebaut, höchstens alle 500 ms, um Flackern/zugeklappte Menüs in KDE zu
vermeiden):
```
▶ Onkyo … | Music Assistant – <Titel> (Chrome)      (nicht anklickbar, Symbol = Zustand)
   Pause / Fortsetzen                               (ausgegraut, wenn MPRIS nicht eindeutig)
   Trennen
───────────
 ◉ Onkyo … | Music Assistant                        (Radio = System-Standardausgang)
 ○ Küche
 ○ Laptop-Lautsprecher
 ⚠ Testbox – nicht erreichbar                       (ausgegraut)
───────────
   Fenster öffnen
   Kein Ton? Reparieren
   Beenden
```
- **Kein** Lauter/Leiser im Menü (Abschnitt 0). Lautstärke im Fenster.
- Symbole je Eintrag über Symbolnamen (dbusmenu `icon-name`), nicht nur Unicode-Zeichen; Zeichen nur als Zusatz.
- Linksklick öffnet je nach Desktop das Menü (KDE/GNOME/XFCE verhalten sich verschieden; der „secondary activate
  target“ wird auf „Fenster öffnen“ gesetzt, wo unterstützt). Kein Mittelklick-Trennen.
- Mausrad (`scroll-event` des Indicators, wo der Host es liefert): Lautstärke des aktiven Ziels in 5-%-Schritten
  **mit Deckel 100 %** (entschieden, Abschnitt 0). Kein Menüeintrag Lauter/Leiser.

### 5. Zustand über Form, nicht nur Farbe (0a.13)
Einfarbige `-symbolic`-SVGs (Panel-Themes färben sie um; Farbe darf nie die einzige Information sein):
| Zustand | Symbolname | Form |
|---|---|---|
| nichts aktiv | `pipewire-airplay-gui-idle-symbolic` | Lautsprecher, Umriss |
| streamt | `pipewire-airplay-gui-streaming-symbolic` | Lautsprecher gefüllt + Schallwellen |
| Pause | `pipewire-airplay-gui-paused-symbolic` | Lautsprecher + zwei Balken |
| Ziel nicht erreichbar / belegt | `pipewire-airplay-gui-unreachable-symbolic` | Lautsprecher durchgestrichen |
| Dienst-Fehler / Sendefehler | `pipewire-airplay-gui-error-symbolic` | Lautsprecher + Ausrufezeichen-Punkt |

Sendefehler aus dem Journal (ADR-0002 Abschnitt 7) sind oft **keinem Ziel zuordenbar**: dann Symbol „Fehler“ und
im Popup/Menü ein allgemeiner Eintrag „Ein AirPlay-Ausgang hängt – Reparieren“, kein Ziel rot markieren. Nur bei
`target_id` wird das Ziel selbst als Fehler gezeigt.
| Umstellung wartet (Migration) | `pipewire-airplay-gui-pending-symbolic` | Lautsprecher + Uhr-Punkt |
Farbe (türkis/orange aus Konzept 5) nur zusätzlich in vollfarbigen Varianten für das Fenster. Jeder Zustand steht
auch im Tooltip und als Text in Popup/Menü (Barrierefreiheit, Bildschirmleser).

### 6. Fenster
GTK3 (`Gtk.ApplicationWindow` + `Gtk.Stack`/`Gtk.StackSidebar`), vier Bereiche nach Konzept 5. Alles Langsame über
`Op` im GLib-Loop (ADR-0001), nie blockierend. Texte über gettext. Regeln aus `config.yaml` schreibgeschützt mit
Herkunft (ADR-0003). „Programm umstellen“ mit Häkchen „immer so“ (Abschnitt 0), standardmäßig aus; gesetzte
„immer so“-Regeln sind in „Programme“ sichtbar und einzeln entfernbar.

### 7. Abhängigkeiten der Oberfläche
Pflicht: python3-gi, GTK 3 typelib. Je Variante: A `gir1.2-xapp-1.0` (nur Cinnamon, dort ohnehin installiert),
B `gir1.2-ayatanaappindicator3-0.1` (oder AppIndicator3). Fehlt die jeweilige typelib → nächster Schritt aus
Abschnitt 2, `check` meldet es (ADR-0002 Abschnitt 4).

### 8. Umsetzung Phase 2 (Stand 05.12., Review-Fixes)
- **Ausgang wählen:** nur `wpctl set-default`; Streams ohne eigenes Ziel folgen dem Standard. Streams mit gemerktem
  Ziel (Metadaten `default`, `target.object`/`target.node`) werden mit `pw-metadata -n default <id> <key> -1`
  freigegeben (ADR-0005 Abschnitt 4). Kein `pactl move-sink-input` (WirePlumber würde das Ziel dauerhaft merken).
- **Trennen (Konzept 5):** erst `Pause` an den eindeutig zugeordneten MPRIS-Player, dann Stream per
  `pactl move-sink-input` auf den lokalen Ausgang; ohne eindeutigen Player danach `pactl set-sink-input-mute … 1`
  (das nächste „Ausgang wählen“ schaltet wieder laut). **Bewusste Abweichung von „nur jetzt“:** WirePlumber 0.4
  merkt sich nach dem Verschieben das lokale Ziel für dieses Programm; das nächste „Ausgang wählen“ gibt es per
  `pw-metadata … -1` wieder frei. Genauer Mechanismus → Test 14.
- **MPRIS-Zuordnung:** `pipewire.sec.pid` bei nativen Clients, sonst (pipewire-pulse) `application.process.id`,
  jeweils mit Vorfahren; dann Programmname; nur eindeutige Treffer.
- **Lautstärke** (Regler, Mausrad) nur für das aktive AirPlay-Ziel; lokale Ausgänge regelt das Panel.
- **Symbole (Julian 05.12.):** Grundform rote Note (♪) statt Lautsprecher, auffälliger im Panel; Zustände: Note
  allein (nichts aktiv), + Wellen (spielt), + Pausebalken (Pause), graue Note + orangem × (nicht erreichbar /
  Suchdienst aus), + ! (Fehler). Gleiche SVGs für A, B und das Fenster-Icon; Abschnitt 5 (Lautsprecher) überholt.
- **Fenster (S2-10, Stand 05.12.):** eine Liste statt `Gtk.Stack`/`StackSidebar`: Kopfzeile (Zusammenfassung,
  Suchdienst, „Jetzt läuft“, allgemeine Hinweise), Schnellwahl „Nur über Music Assistant“/„Alle anzeigen“, je Ziel
  eine Zeile (Zustand mit Zeichen + Text, Weg, Adresse „repariert statt …“, Standard/„als Standard“, Lautstärke nur
  AirPlay, Pause/Trennen beim aktiven Ziel, ★ = angezeigt (`airplayctl hide|show <id> --yes` als Prozess))
  mit aufklappbarer Diagnose (Prüfschritte + Vermutung) und unten „Bericht als Text“. Modell rein in
  `monitor/window.py` (getestet), Anzeige `gui/window.py`. Bereiche „Programme“ und „Regeln“ folgen.
  Tray-Menüpunkt „Status anzeigen …“ heißt jetzt „Fenster öffnen …“; zweiter Start öffnet das Fenster.
- **Fenster v2 (Julian: „wie das Mockup“):** Navigation statt einer Liste – `Gtk.Stack` mit eigener linker Leiste
  (176 px, aktive Seite weiß/teal), Seiten Ziele · Programme · Regeln · Diagnose (+ Platzhalter „Einrichtung“),
  dunkle `GtkHeaderBar` mit Logo. Farben aus dem Mockup in `gui/style.py` (hell + dunkle Entsprechung), Zustand immer
  auch als Text/Zeichen. Abweichungen vom Mockup: Adresse unter dem Namen statt eigener Spalte, „als Standard“ statt
  Radio, ★ = angezeigt.
- **pavucontrol einbetten:** nicht möglich/sinnvoll – GTK3 kann fremde Programme nur über `GtkSocket`/`GtkPlug`
  (XEmbed, nur X11, pavucontrol bietet keinen Plug) einbetten; unter Wayland gar nicht. Deshalb nur „Erweiterten
  Mixer öffnen“ (losgelöst über `systemd-run --user`) mit Warnung, dass pavucontrol alle Ausgänge mitliest.
- **Popup A v2 (S2-13):** nach Mockup „V2-Tray“; Logo nur im Popup-Kopf und in der Kopfleiste, das Tray-Symbol
  bleibt die rote Note.
- Noch offen: „Kein Ton? Reparieren“, Host-Erkennung zur Laufzeit, `pw-dump --monitor` (BACKLOG S2-12).

## Alternativen
- **Nur B überall** (auch Cinnamon): einfacher, aber keine Regler/Knöpfe im Popup. Julian hat A für Cinnamon gewählt.
- **Eigenes Popup auch in B** (Klick auf Indicator → Fenster an der Mausposition): unter Wayland keine verlässliche
  Position, Indicator liefert keine Klickkoordinaten. Verworfen; B öffnet bei Bedarf das normale Fenster.
- **Gtk.StatusIcon/XEmbed:** veraltet, unter Wayland und GNOME nicht sichtbar. Verworfen.
- **Zustand nur über Farbe** (Konzept 5 alt): auf einfarbigen Panels unsichtbar, nicht barrierefrei. Verworfen (0a.13).
- **Mittelklick = Trennen** (Konzept 5 alt): kollidiert mit Cinnamon-Gewohnheit „stumm“. Verworfen (0a.13).

## Folgen
- Zwei Tray-Implementierungen hinter einer Schnittstelle; Tests der Logik über ein Fake-Frontend, die echten
  Varianten nur im Live-Test.
- Eigene Symbole müssen gezeichnet werden (6 Zustände, symbolic). doku-ux/gui-entwickler.
- App-ID `io.github.dajuly20.PipewireAirplayGui` (Abschnitt 0) gilt für `Gtk.Application`, D-Bus-Name, .desktop,
  metainfo. Symbolnamen bleiben `pipewire-airplay-gui-*-symbolic` (Vorschlag: so lassen, Symbol-Themes erwarten
  kurze Namen; Store-Paket installiert sie unter dem App-ID-Präfix, falls Flathub das verlangt).
- Namen fremder Geräte (Avahi) sind nicht vertrauenswürdig: in GTK-Labels **ohne Pango-Markup** setzen
  (`set_text`, nie `set_markup` mit fremdem Text), Steuer- und Bidi-Zeichen wie in der CLI maskieren
  (ADR-0001 Abschnitt 9), lange Namen kürzen (Ellipse).

## Erst durch Live-Tests zu bestätigen (Konzept Abschnitt 10)
| Annahme | Test |
|---|---|
| B in GNOME (mit Erweiterung), KDE, XFCE: Menü mit Symbolen, Radio-Einträge, Neuaufbau ohne Zuklappen, Scroll-Ereignis | 6 |
| Erkennung „kein Tray-Host“ in GNOME ohne Erweiterung öffnet das Fenster | 6 |
| A: Popup-Lage bei Panel unten/oben/seitlich, mehrere Monitore; `get_state` bei Neustart von Cinnamon | neuer Test A3 (Cinnamon, Julian) |
| Lautstärke per Mausrad hält den Deckel und kommt am Gerät an | 8 |

## Offene Fragen
1. ~~Mausrad in Variante B~~: entschieden (Abschnitt 0): Lautstärke mit Deckel.
2. Keine weiteren offenen Fragen aus S1-2c.
