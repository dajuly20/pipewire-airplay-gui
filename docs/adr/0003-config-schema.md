# ADR-0003: Nutzer-Config, Einstellungen aus der Oberfläche und Programmzustand

- **Status:** vorgeschlagen (Architekt, 2026-12-05, S1-2, überarbeitet S1-2b auf Konzept 2.1, Nachträge S1-2c:
  Exit-Code 78, Importregel, Lautstärke-Deckel nach Abschnitt 0)
- **Bezug:** KONZEPT-GUI.md Abschnitt 0, 0a (Punkte 5, 6, 8, 14), 3, 4 · ADR-0001, ADR-0002

## Kontext
Konzept 4: eine Datei nur für **bewusste** Entscheidungen. Konzept 0a.14: Nutzer-Config und Programmzustand in
**getrennten Dateien**, damit Kommentare erhalten bleiben; dann reicht PyYAML (python3-ruamel.yaml ist am Laptop
nicht installiert und nicht überall Standard). Lehren vom 2026-12-05:
- Gespeicherte Adressen veralten still (MA: 192.168.188.178 fest eingetragen, jetzt `music.local` → .197).
- PyYAML (YAML 1.1) liest unquotiertes `off`/`no` als `False` (`repair_addresses: off` würde kaputtgehen).
- Ziel-IDs sind jetzt Slugs mit Wiedererkennung (ADR-0001 Abschnitt 4) statt `host:port` → Schlüssel wie
  `latency_ms` überleben Port- und Rechnerwechsel.

Julians Entscheidungen, die das Schema betreffen (Abschnitt 0): Ausblenden = gar nicht anlegen; Ziel wählen =
System-Standardausgang; Programm umstellen nur jetzt, „immer so“ als Häkchen; Geräte überall automatisch (keine
Netz-Liste).

## Entscheidung

### 1. Drei Dateien, klar getrennt
| Datei | Wer schreibt | Inhalt |
|---|---|---|
| `~/.config/pipewire-airplay-gui/config.yaml` | **nur der Mensch** (Editor). Das Programm legt sie einmal als kommentierte Vorlage an und schreibt sie danach **nie** | bewusste Regeln von Hand |
| `~/.config/pipewire-airplay-gui/settings.yaml` | **nur das Programm** (Oberfläche, `airplayctl rule …`) | bewusste Entscheidungen, die in der Oberfläche getroffen wurden; Kopfkommentar „wird vom Programm geschrieben, eigene Regeln in config.yaml“ |
| `~/.local/state/pipewire-airplay-gui/state.json` | nur das Programm | Programmzustand: bekannte Ziele (ID, Fingerabdruck, gesehen, `volume_initialized`), Fenstergröße, letzte Ansicht |

Dazu (nicht Config, ADR-0002): `~/.local/state/pipewire-airplay-gui/discover.conf`, `.prev`, `rules.json`;
`$XDG_RUNTIME_DIR/pipewire-airplay-gui/` mit `apply.lock`, `restart-expected`, `discover-child.json`.

**Zusammenführen** (`config.yaml` + `settings.yaml` → eine `Config`): gleiche Struktur in beiden Dateien. Listen
(`rules.hide`, `targets`, `preferences.app_routes`) werden vereinigt; Zuordnungen (`rules.rename`, `rules.address`,
`preferences.latency_ms`) und Einzelwerte: **config.yaml gewinnt**, Warnung `overridden_by_config` mit Pfad. Die
Oberfläche zeigt Regeln aus `config.yaml` schreibgeschützt („in config.yaml festgelegt“). So bleiben Kommentare
von Hand erhalten, und PyYAML genügt.

### 2. Schema (Version 1, gilt für beide YAML-Dateien)
```yaml
version: 1                       # Pflicht, Ganzzahl
discovery:
  enabled: true                  # false = kein Discover-Prozess, nur eigene Ziele
  backend: auto                  # auto | systemd | child (ADR-0002)
  ipv4_only: true                # betrifft nur die Auffangregel für unbekannte Geräte (ADR-0002, Regel 3)
  repair_addresses: auto         # auto | ask | "off"   (off in Anführungszeichen; False wird als "off" gelesen)
rules:
  hide: [ "*Lars Boxen*" ]       # Globs auf den Anzeigenamen; Treffer bekommen KEINEN Ausgang (Abschnitt 0)
  rename:                        # Glob → neuer Anzeigename; erste passende Regel (Dateireihenfolge) gewinnt
    "Onkyo TX-NR575E*| Music Assistant": "Wohnzimmer (Weiterleitung)"
  address:                       # Rechnername → IPv4; NUR von Hand oder bestätigter Vorschlag
    "music.local": "192.168.188.197"
targets:                         # Ziele ohne mDNS
  - id: testbox                  # ^[a-z0-9][a-z0-9-]{0,47}$ (wie Ziel-IDs, ADR-0001), eindeutig
    name: Testbox
    host: testbox.local          # Rechnername (empfohlen, wird bei jedem apply aufgelöst) ODER
    # ip: 192.168.188.99         # feste IPv4 (genau eins von host/ip)
    port: 5000                   # 1..65535
    transport: udp               # optional: udp | tcp            (Standard udp)
    encryption: none             # optional: none | RSA | auth_setup (Standard none)
volume:
  start_percent: 30              # Startlautstärke für neu erkannte Ziele (0a.8), 0..100
  max_percent: 100               # Deckel für Regler und Schutz, 1..100 (nur senken; über 100 % nie, Abschnitt 0)
preferences:
  on_target_lost: pause          # pause | laptop   (vorläufig, Entscheidung nach Test 9)
  latency_ms: {}                 # Ziel-ID → 0..10000
  app_routes: []                 # „immer so“-Häkchen, nur aus der Oberfläche (settings.yaml):
  #  - app: "flatpak:com.spotify.Client"   # App-Schlüssel: flatpak:<id> | binary:<name> | name:<application.name>
  #    target: onkyo-tx-nr575e-e6c195-music-assistant
```
Änderungen ggü. S1-2:
- **`preferences.default_target` entfällt.** Ziel wählen setzt den System-Standardausgang (Abschnitt 0); das merkt
  sich WirePlumber über den jetzt festen `node.name` (`airplay.<id>`). Ein zweites „Standardziel“ im Programm würde
  dem widersprechen. Steht es in einer alten Datei: Warnung `unknown_key`.
- **`targets[].host`** neu (alte Frage 3 entschieden: Rechnername erlaubt und empfohlen); `ip` bleibt für Geräte ohne
  mDNS-Namen.
- **`volume`** neu (0a.8). `max_percent` > 100 ist ein **Fehler** (Julian, Abschnitt 0: „Obergrenze fest 100 %,
  nicht einstellbar höher“); S1-2b hatte bis 150 erlaubt, das widersprach der Entscheidung. **`app_routes`** neu (Abschnitt 0 „immer so“, 0a.6).
- `hide` legt **keinen** Ausgang an (alte Frage 4, von Julian entschieden). Es gibt keine Netz-Liste und keinen
  Schalter „nur in bekannten Netzen“ (Abschnitt 0, fremde Netze).
- Schlüssel von `latency_ms`/`app_routes` sind stabile Ziel-IDs (alte Frage 2 erledigt).

Einzelregeln:
- **Globs** (`hide`, `rename`): `*`, `?`, `[..]`, sonst wörtlich (auch `|`). Gegen den **Anzeigenamen** (Dienstname
  ohne Präfix bis zum ersten `@`), ohne Groß/Klein-Unterschied, NFC. Umsetzung in ERE: ADR-0002.
- **`rules.address`**: Schlüssel = mDNS-Rechnername, exakt (ohne Groß/Klein, `.local` wird ergänzt), kein Glob.
  Wert = IPv4. Wird **bei jedem Lauf geprüft** (0a.5): fällt durch die Adressprüfung → `manual_address_invalid`;
  weicht von allen A-Records ab → `manual_address_differs` („Eintrag veraltet?“, Knopf „Eintrag entfernen“, der nur
  in `settings.yaml` löschen kann; steht er in `config.yaml`, zeigt die Oberfläche die Zeile zum Bearbeiten).
- **`app_routes`**: nur Anzeige und Wiederherstellung durch uns, wenn WirePlumber es nicht tut (Test 14). Entfernen
  des Häkchens löscht den Eintrag **und** das von WirePlumber gemerkte Ziel.
- Leere/fehlende Abschnitte = Standardwerte. Fehlende Dateien sind gültig.

### 3. Laden und Prüfen
```python
pwairplay.config.load(paths: Paths) -> LoadResult                       # LoadResult(config, issues, sources)
pwairplay.config.validate(raw: dict, *, source: Literal["config","settings"]) -> tuple[PartialConfig, list[ConfigIssue]]
pwairplay.config.merge(user: PartialConfig, settings: PartialConfig) -> tuple[Config, list[ConfigIssue]]
pwairplay.config.update_settings(paths: Paths, change: SettingsChange) -> None   # einziger Schreibweg für settings.yaml
pwairplay.config.write_template(path) -> bool                           # Vorlage, nur wenn config.yaml fehlt
pwairplay.config.program_state.load(paths) -> ProgramState; .save(paths, state) -> None   # state.json (im Paket config)
# Paths = pwairplay.system.paths.Paths (XDG-Pfade, aus der Umgebung gebaut; Tests: Temp-Ordner)
@dataclass(frozen=True) class ConfigIssue:
    code: str; path: str; source: str; severity: Literal["error","warning"]; params: Mapping[str, str]
```
- **Paket `config` ist reine Daten + Laden/Prüfen** (ADR-0001 Importregeln): importiert nur `model`, `errors`, `i18n`
  und `system.paths` (gi-frei), keinen Runner, kein Avahi, kein gi. Die Pfade kommen als Argument (Tests geben
  einen Temp-Ordner); `addresses`, `discovery`, `state` dürfen `config` importieren.
- `yaml.safe_load`, Größenlimit 256 KB, eigener Validator (keine jsonschema/pydantic). Meldungen über gettext,
  mit Datei und Pfad, z. B. `config.yaml: rules.rename["Onkyo*"]: Wert muss Text sein`.
- **Fehler** (falscher Typ, ungültige IP/Port/ID, doppelte `id`, `host` und `ip` zugleich, ungültiger Glob, ungültiger
  Enum-Wert): `apply` verweigert, nichts wird geschrieben, Discover läuft mit der letzten Datei weiter. `status` läuft
  mit Standardwerten + Issue `config_invalid` (**Exit 78**, ADR-0001 Abschnitt 9; 2 ist argparse vorbehalten).
- **Warnungen**: verdeckte Rename-Muster; `latency_ms`/`app_routes` mit unbekannter ID; Hide und Rename auf dasselbe
  Ziel (Hide gewinnt); `overridden_by_config`; `unknown_key`.
- Typ-Normalisierung nur für die YAML-1.1-Falle (`False` bei `repair_addresses` → `"off"`).
- **Unbekannte Felder**: Warnung `unknown_key`, keine Fehler (Vorwärtskompatibilität). In `settings.yaml` bleiben
  sie beim Zurückschreiben erhalten (Rohdaten werden mitgeführt); `config.yaml` wird ohnehin nie geschrieben.

### 4. Schreiben
- `settings.yaml` nur nach einer Nutzeraktion (Oberfläche „Regeln“, `airplayctl rule add/remove …`, Bestätigung
  eines Adressvorschlags bei `ask`, Häkchen „immer so“). Atomar (tmp im selben Ordner, `fsync`, `os.replace`),
  vorher Kopie `settings.yaml.bak`. Enum-Werte immer in Anführungszeichen.
- `state.json` atomar, ohne Sicherung (wegwerfbar). Geht sie verloren, entstehen dieselben IDs neu
  (deterministisch, ADR-0001); nur `volume_initialized` geht verloren → Startlautstärke wird erneut gesetzt
  (sicherer Fehler).
- `config.yaml`: Vorlage mit Kommentaren beim ersten `install`, sonst nie.

### 5. Migration
- `version` fehlt → als 1 lesen, Warnung. `version` > unterstützt → nur lesen: `status` best effort, `apply` und
  Schreiben von `settings.yaml` verweigert (`ConfigTooNew`).
- Ältere Versionen → Kette `migrate_N_to_N+1(raw) -> raw` im Speicher; `settings.yaml` wird beim nächsten Schreiben
  migriert (Sicherung `settings.yaml.v<N>.bak`); `config.yaml` bleibt unangetastet, die Oberfläche zeigt einen
  Hinweis mit der neuen Schreibweise. Jede Migration hat einen Fixture-Test.
- `state.json` hat eigenes `version`; Unbekanntes → Datei verwerfen und neu aufbauen.

### 6. Was NIE automatisch in config.yaml oder settings.yaml landet
- gefundene Geräte, Namen, Ports, Präfixe, Dienstnamen, Fingerabdrücke (→ `state.json`)
- aufgelöste oder reparierte Adressen im Modus `auto` (→ nur in `discover.conf`, bei jedem `apply` neu)
- PipeWire-IDs, Node-Namen, Zustände, Erreichbarkeit, Lautstärken
- Fenstergröße und Tray-Kleinkram (→ `state.json`)

## Alternativen
- **Eine Datei, vom Programm mit PyYAML zurückgeschrieben** (S1-2): Kommentare gehen verloren. Widerspricht 0a.14.
  Verworfen.
- **ruamel.yaml** (Kommentare bleiben in einer Datei): zusätzliche, nicht überall vorhandene Abhängigkeit; mit der
  Trennung unnötig. Verworfen.
- **settings als JSON**: einfacher, aber zwei Formate für dieselbe Struktur verwirren beim Nachsehen. Verworfen.
- **Reparierte Adressen automatisch speichern**: genau der Fehler, der den Altdienst ins Leere laufen ließ. Verworfen.
- **`default_target` behalten**: siehe Änderungen; widerspricht „Ziel wählen = System-Standardausgang“. Verworfen.
- **TOML**: Konzept hat YAML festgelegt. Nicht geändert.

## Folgen
- Von Hand gepflegte Dateien bleiben unangetastet, samt Kommentaren.
- Jede Regel hat eine sichtbare Herkunft (config/settings); Konflikte werden angezeigt statt still gelöst.
- Adresswechsel werden ohne Zutun beim nächsten `apply` korrigiert; nur Handeinträge können veralten, und das wird
  angezeigt.

## Erst durch Live-Tests zu bestätigen (Konzept Abschnitt 10)
| Annahme | Test |
|---|---|
| Startlautstärke 30 % wirkt beim ersten Verbinden am Gerät (Onkyo) | 8 |
| „Immer so“ lässt sich über WirePlumber 0.4.17 behalten bzw. wieder löschen | 14 |
| `on_target_lost`: Standard `pause` ist sinnvoll (wohin springt der Ton, wie lange hörbar) | 9 |

## Offene Fragen
1. `on_target_lost`: Julian hat entschieden „vorläufig pausieren, endgültig nach Live-Test 9“ (Abschnitt 0). Standard
   `pause`; der Wert `laptop` bleibt im Schema, bis Test 9 entschieden ist.
2. ~~`max_percent` über 100~~: entschieden (Abschnitt 0), höchstens 100. Wer einen leisen Lautsprecher hat, muss am
   Gerät lauter stellen; das steht so in der Hilfe.

## Nachtrag S2-9 (Backend, 2026-12-05): Ausblenden per Häkchen
- **Neuer Schlüssel `rules.hide_ids`** (Liste exakter Ziel-IDs, `^[a-z0-9][a-z0-9-]{0,47}$`), in beiden Dateien
  erlaubt. Treffer bekommen keinen Ausgang wie bei `rules.hide` (Konzept Abschnitt 0), bleiben im Statusbericht mit
  `hidden=True`/Etikett `hidden`. Grund: Häkchen im Fenster und `airplayctl hide/show <id>` arbeiten je Ziel;
  ein Glob auf den Anzeigenamen träfe bei Music Assistant und Direktweg denselben Namen („Küche“ und
  „Küche | Music Assistant“) bzw. alle MA-Ziele. `rules.hide` (Globs) bleibt unverändert.
- **Zusammenführen wie §1:** `hide_ids` ist eine Liste → **vereinigt**. Es gibt **keinen** Schlüssel, mit dem
  `settings.yaml` ein Ausblenden aus `config.yaml` aufhebt (config.yaml gewinnt, die Oberfläche zeigt solche Ziele
  schreibgeschützt: `locked = "config"`; durch Glob ausgeblendete: `locked = "pattern"`). `show --all` leert nur
  `rules.hide_ids` in `settings.yaml`.
- **Schnellwahl „nur über Music Assistant“:** MA-Ziele = Dienstname/Anzeigename endet auf `| Music Assistant`
  (so benennt MA seine AirPlay-Ausgänge; TXT unterscheidet sich nicht, `am=ShairportSync`). Alle übrigen Ziele des
  aktuellen Berichts kommen in `hide_ids`, MA-Ziele heraus; nicht gefundene behalten ihren Zustand.
- **Umsetzung:** `pwairplay.config.load/validate/merge/update_settings` (§3/§4), `SettingsChange` ist eine Funktion
  `dict → dict` auf den Rohdaten (unbekannte Schlüssel bleiben), dazu `preview_settings` (Probelauf, gleiche
  Prüfungen) und Sperre `.settings.lock`. Eine kaputte `settings.yaml` wird nicht überschrieben (`ConfigInvalid`).
  `config` importiert dafür zusätzlich `system.files` (atomar schreiben, gi-frei; Importtest angepasst).
- **Noch nicht verdrahtet:** `volume.*`, `preferences.*`, `discovery.enabled/backend/repair_addresses` werden gelesen
  und geprüft, wirken aber noch nicht (Startlautstärke/Deckel sind weiter die Konstanten in `services.discover`).
  `write_template` (Vorlage bei `install`) und Migrationen (§5) fehlen noch.
- **Nach Review (S2-9):** (a) Ausgeblendete Ziele, die beim `apply` gerade nicht gefunden werden, schließt
  `services.discover.hidden_offline_patterns` trotzdem aus Regel 2 und der Auffangregel aus – über `state.json`
  (neues optionales Feld `targets[].service_name`; fehlt es, wird `Präfix@Anzeigename` ohne Groß/Klein gebaut).
  (b) `hide`/`show <id>` schreiben **relativ** auf den unter der Sperre frisch gelesenen Stand
  (`config.edit_hide_ids`, `add_hide_ids`, `remove_hide_ids`), damit Fenster und CLI sich nicht gegenseitig
  überschreiben; `show --all` und `--direct` setzen absolut bzw. relativ zur MA-Menge. (c) `--direct` ohne MA-Ziel
  → `NoMusicAssistantTargets` (nur mit `force`). (d) Fehlerhafte Config → alle Zeilen `locked = "invalid"`.
