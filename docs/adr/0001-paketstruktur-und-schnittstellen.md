# ADR-0001: Paketstruktur, Bibliotheks-Schnittstellen, Ziel-Identität und `status --json`

- **Status:** vorgeschlagen (Architekt, 2026-12-05, S1-2, überarbeitet S1-2b auf Konzept 2.1, Nachträge S1-2c:
  Avahi Server2, Importregeln, Issue-Codes, Exit-Codes, Wiedererkennung, Adressprüfung, Besitz, Textausgabe)
- **Bezug:** KONZEPT-GUI.md Abschnitt 0, 0a (Punkte 1–5, 8, 12, 14), 2, 3, 4, 7 · Fixtures
  `tests/fixtures/` (S1-1) · Gerüst S1-3 (`pyproject.toml`) · ADR-0002 bis -0004

## Kontext
Tray-Programm (`pipewire-airplay-gui`) und Kommandozeile (`airplayctl`) nutzen dieselbe Bibliothek, Importpaket
**`pwairplay`** (`airplay` ist auf PyPI belegt). Das Gerüst aus S1-3 steht: `src/pwairplay/` mit `model.py`,
`errors.py` und den Unterpaketen `system, discovery, addresses, state, control, config, services, cli, gui`;
ruff sperrt `gi` außerhalb von `gui` (TID251). Konzept 2.1 verlangt Avahi über D-Bus, Gio.Subprocess und
asynchrones D-Bus im GLib-Loop statt Threads (0a.3, 0a.14). Das passt nicht zur Sperre „gi nur in gui“ und wird
hier neu geregelt.

Fakten vom Laptop (Fixtures 16:20 und lesende Prüfung 2026-12-05):
- Jeder Dienst kommt **mehrfach**: Kabel (`enx…`, .3) und WLAN (`wlp…`, .121), je IPv4/IPv6. **Dasselbe Ziel meldet
  je Schnittstelle andere Adressen**: Music Assistant 172.17.0.1 über Kabel, 192.168.188.197 über WLAN.
- Music Assistant heißt jetzt `music.local` → **192.168.188.197**. Gemeldet wird auch **172.17.0.1 = eigene
  docker0-Adresse** (`ip route get` → `local … dev lo`). Eigene Docker-Netze 172.17–172.24. Der alte Name
  `d5369777-music-assistant.local` löst nicht mehr auf.
- Küche (`pi4remoteAudioSink.local`) meldet auch `fe80::…`; raop-discover hat sie als fe80-Ausgang angelegt.
- raop-discover legt je Dienstname einen Ausgang mit der **zuerst** fertigen Adresse an (0a.2).
- WirePlumber merkt sich Standardausgänge über `node.name` (`~/.local/state/wireplumber/default-nodes` enthält tote
  Einträge wie `raop_sink.d5369777-music-assistant.local.172.30.32.1.7331`, 0a.1). Lautstärken merkt es sich unter
  `media.name` („RAOP to Onkyo … | Music Assistant“: `channelVolumes=1.95` ≈ 125 %, 0a.8).
- `pactl -f json` zerstört Umlaute („Küche“ → `(null)`), pactl-Indizes ≠ pw-dump-IDs.
- **`pipewire.sec.pid` taugt nicht für Pulse-Programme:** Der Client „Google Chrome input“ hat
  `application.process.id = 740034`, aber `pipewire.sec.pid = 733382` = pipewire-pulse selbst.
- Avahi 0.8, D-Bus-API 516: neben `org.freedesktop.Avahi.Server` (`ServiceBrowserNew`, `RecordBrowserNew`, …)
  gibt es **`org.freedesktop.Avahi.Server2`** mit `ServiceBrowserPrepare`, `ServiceResolverPrepare`,
  `RecordBrowserPrepare` usw. (Fixture `avahi-dbus.txt`, 17:19; die S1-2b-Aussage „kein Prepare“ war falsch).
- `ResolveHostName(-1, 0, "music.local", 0, 0)` liefert **172.17.0.1** über Schnittstelle 29 (Kabel) = Docker-Adresse,
  obwohl `avahi-resolve -4` vorher .197 lieferte. Eine Einzelauflösung ist also Glückssache.
- Installiert: python3-gi 3.48.2, gir1.2-glib-2.0 2.80, python3-dbus 1.3.2, python3-yaml 6.0.1, Python 3.12;
  **nicht** installiert: python3-ruamel.yaml.

## Entscheidung

### 1. Layout (Gerüst S1-3 übernommen, ergänzt)
```
                   # Repo, Dist-Paket, Tray-Programm
  pyproject.toml                        # Python >= 3.10, pip-Abhängigkeit nur PyYAML; gi kommt aus der Distribution
  src/pwairplay/
    __init__.py                         # __version__
    model.py                            # öffentliche Datenklassen + Enums (ohne I/O)
    errors.py                           # Fehlerarten (Abschnitt 6)
    i18n.py                             # NEU: gettext, Domäne "pipewire-airplay-gui"
    system/                             # Adapter für ALLE Systemzugriffe; EINZIGER Ort außer gui mit `gi`
      context.py                        #   SystemContext (runner, avahi, pw, loop, clock, env, paths) – ohne gi
      ops.py                            #   Op[T] (kleine Zusage), spawn() für Generator-Abläufe, run_sync() – ohne gi
      command.py                        #   CommandResult, Runner-Protocol, BASE_ENV (LC_ALL=C) – ohne gi
      runner.py                         #   GioRunner (Gio.Subprocess) – gi
      gloop.py                          #   GLibLoop (Loop auf GLib.MainContext) – gi
      avahi.py                          #   AvahiDBus (Gio.DBus): Server2-Prepare, Browser, Resolver, RecordBrowser – gi
      pipewire.py                       #   pw-dump einmalig + `pw-dump --monitor` als Ereignisstrom (über Runner) – ohne gi
      net.py                            #   ip -j -d addr, ip -j route, ip route get (über Runner) – ohne gi
      rtsp.py                           #   RTSP-OPTIONS-Prüfung (Gio.SocketClient, Phase 1 später) – gi
      proc.py                           #   /proc lesen (cgroup, stat, exe, Elternprozess) – ohne gi, sendet nie Signale
      watch.py                          #   logind PrepareForSleep, Gio.NetworkMonitor, Journal-Folger – gi (später)
      paths.py                          #   XDG-Pfade, Umgebung (FLATPAK_ID, SNAP) – ohne gi
      fake.py                           #   FakeRunner, FakeAvahi, FakePipeWire, FakeLoop – ohne gi
    discovery/                          # Meldungen → Dienste; identity.py: Wiedererkennung (Abschnitt 4)
    addresses/                          # Adresse prüfen, auflösen, auswählen
    state/                              # Graph lesen, Ausgänge/Programme zuordnen, StatusReport, JSON
    control/                            # Standardausgang, Streams verschieben, Trennen, Lautstärke, MPRIS
    config/                             # config.yaml + settings.yaml + state.json (ADR-0003)
    services/                           # Discover-Prozess, Regeln, apply, check, install, legacy (ADR-0002)
    monitor/                            # NEU: Ereignisse zusammenführen, Entprellen, Neu-Auflösen, Verlust-Schutz
    cli/                                # airplayctl
    gui/                                # Tray + Fenster (ADR-0004)
  po/                                   # NEU: de.po, en.po (Quelltexte deutsch, msgid = deutscher Text)
  data/                                 # NEU: Unit-Vorlage, .desktop, metainfo, Symbole (ADR-0002, -0004)
```
**Neu ggü. S1-3 (Entscheidung, der Backend-Entwickler richtet sich danach):** Modul `i18n.py`, Unterpaket
`monitor/`, Modul `discovery/identity.py`, Ordner `po/` und `data/`. Kein Unterpaket wird umbenannt.

**Importregeln** (per AST-Test in `tests/test_imports.py` geprüft, zusätzlich ruff):
- `gi` ist erlaubt in `pwairplay.gui` und in `system` **nur in den Adaptern** `runner.py`, `gloop.py`, `avahi.py`
  (später `rtsp.py`, `watch.py`; neue Adapter werden hier und in `GI_ADAPTERS` des Tests nachgetragen). Alle übrigen
  `system`-Module (`command`, `ops`, `context`, `pipewire`, `net`, `proc`, `paths`, `fake`) sind gi-frei; `context`
  lädt die Adapter erst in `SystemContext.live()` (verzögerter Import). In `system` nur `GLib`, `GObject`, `Gio`
  (`gi.require_version` nur für diese). `Gtk`, `Gdk`, `XApp`, `AyatanaAppIndicator3`, `AppIndicator3` nur in `gui`.
- **ruff-Änderung (für release-paketierer):** `per-file-ignores` für TID251 nur auf die Adapter-Dateien, nicht
  `system/**`; Meldung „gi nur in pwairplay.gui und den gi-Adaptern in pwairplay.system (ADR-0001)“.
- Abhängigkeiten zwischen Unterpaketen (Pfeil = darf importieren; `model`, `errors`, `i18n` darf jeder):
  | Paket | darf importieren |
  |---|---|
  | `gui` | monitor, services, state, control, config, system |
  | `cli` | alles außer gui |
  | `monitor` | services, state, control, addresses, discovery, config, system |
  | `services` | state, addresses, discovery, config, system |
  | `state` | **addresses, discovery, config, system** |
  | `control` | config, system |
  | `addresses`, `discovery` | config, system |
  | `config` | nur model, errors, i18n und **`system.paths`** (gi-frei, nur Pfade); reine Daten + Laden/Prüfen, kein Runner, kein Avahi, kein gi |
  | `system` | nichts außer model, errors |
  | `model`, `errors`, `i18n` | nichts aus pwairplay |
  Niemand importiert `gui`. Rückwärtskanten (z. B. `addresses → state`, `system → config`, `config → state`) sind verboten. Der
  AST-Test liest alle `import`/`from … import` (auch in Funktionen) und prüft gegen diese Tabelle.
- Reine Logik (Parser, `check`, `decide`, Identität, `render_rules`, `build_status` aus einer Momentaufnahme) kommt
  **ohne gi** aus und ist ohne python3-gi testbar (zweiter Test: alle Module außer gui und Adaptern bei blockiertem
  `gi` importieren).

Einstiegspunkte (aus S1-3): `airplayctl = "pwairplay.cli:main"`, `pipewire-airplay-gui = "pwairplay.gui:main"`
(gui lädt `gi` erst in `main`).

**Folge für die CLI:** `airplayctl status` braucht jetzt python3-gi (GLib/Gio, **nicht** GTK), weil Avahi über
D-Bus läuft. Über SSH ohne Bildschirm geht das weiter. `airplayctl check` importiert gi verzögert und meldet ein
fehlendes gi als Befund, statt abzustürzen.

### 2. Avahi über D-Bus: Gio.DBus, nicht python3-dbus
Geprüft (lesend): beide Bindungen sind am Laptop vorhanden. Entscheidung **Gio.DBus (PyGObject)**, weil:
- PyGObject wird ohnehin gebraucht (Gio.Subprocess, Tray) → keine zweite D-Bus-Bindung, ein Ereignis-Loop.
- Gio.DBus ist asynchron im GLib-Loop (`call`, `signal_subscribe`), so wie 0a.14 es verlangt; dbus-python
  bräuchte dafür ebenfalls `dbus.mainloop.glib` und blockiert bei normalen Aufrufen.
- dbus-python ist eine eigene Abhängigkeit, die in Flatpak-Laufzeiten nicht sicher dabei ist; Gio ist überall dabei,
  wo PyGObject ist. dbus-python empfiehlt für neue Programme selbst andere Bindungen.
- Gio zieht **kein GTK** nach (nur libglib/libgio, typelib `Gio-2.0`).

Ablauf in `system/avahi.py` (ein Codepfad für Paket und Flatpak, 0a.3), gilt gleich für ServiceBrowser und
RecordBrowser:
1. **Signale abonnieren** (`signal_subscribe` auf `org.freedesktop.Avahi.ServiceBrowser` bzw. `.RecordBrowser`,
   Absender `org.freedesktop.Avahi`, ohne Objektpfad-Filter; danach nach Pfad filtern).
2. **Prepare:** `Server2.ServiceBrowserPrepare(-1, -1, "_raop._tcp", "", 0)` bzw.
   `Server2.RecordBrowserPrepare(-1, -1, host, 1, 1, 0)` → Objektpfad; der Browser sendet noch nichts.
3. **Start:** `org.freedesktop.Avahi.ServiceBrowser.Start()` bzw. `.RecordBrowser.Start()` auf diesem Pfad. Erst
   jetzt kommen Signale; kein Wettlauf, kein Puffer nötig.
4. **Rückfall** nur, wenn Prepare mit `org.freedesktop.DBus.Error.UnknownMethod` oder `…UnknownInterface` scheitert
   (ältere Avahi): `Server.ServiceBrowserNew`/`Server.RecordBrowserNew`, Signale vorher abonniert, früh
   eingetroffene Signale für noch unbekannte Pfade puffern und nach der Antwort zuordnen. Andere Fehler → kein
   Rückfall, sondern `AvahiUnavailable`.
5. Alle Aufrufe mit `Gio.DBusCallFlags.NO_AUTO_START` (kein D-Bus-Aktivieren von avahi-daemon durch uns).
6. **Freigeben:** jeder Browser wird per `Free()` freigegeben, wenn der Ablauf endet (fertig, Zeitlimit, `cancel()`,
   Fehler). Kommt der Objektpfad erst **nach** Zeitlimit/Abbruch an, wird er trotzdem sofort mit `Free()`
   freigegeben (sonst bleibt der Browser im Daemon bis zum Ende der D-Bus-Verbindung). Signal-Abos werden ebenso
   abgemeldet. Test mit FakeAvahi: späte Antwort nach `cancel()` → genau ein `Free`.
7. Je `ItemNew(interface, protocol, name, type, domain, flags)`: `ResolveService(interface, protocol, …,
   aprotocol=-1)` → eine `RaopAnnouncement` je Schnittstelle und Protokoll. Namen kommen als UTF-8, ohne
   `\DDD`-Escapes.
8. **Alle Adressen eines Rechners** sammeln: RecordBrowser (Klasse IN = 1, Typ A = 1) je Rechnername → **alle**
   IPv4-Adressen über alle Schnittstellen, bis `AllForNow` oder Zeitlimit. Das ersetzt `avahi-resolve -4 -n`.
   **`ResolveHostName` wird nicht verwendet** (liefert eine zufällige Adresse; für `music.local` die Docker-Adresse
   172.17.0.1, Fixture `avahi-dbus.txt`).
9. `ItemRemove` → Ereignis „Dienst weg“; `AllForNow` → erste Momentaufnahme fertig; `Failure` → `AvahiUnavailable`.
10. avahi-daemon fehlt (`org.freedesktop.Avahi` hat keinen Besitzer) → `AvahiUnavailable`, Status zeigt es als Befund.

`avahi-browse`/`avahi-resolve` werden im Programm **nicht** mehr aufgerufen. Die Fixtures
`avahi-browse-raop.txt` und `avahi-resolve.txt` bleiben Testeingaben: ein Test-Hilfsmodul
(`tests/support/avahi_fixture.py`) übersetzt sie einmalig in das Format, das `FakeAvahi` liefert.

### 3. Asynchroner Unterbau ohne Threads
```python
class Op(Generic[T]):                 # pwairplay.system.ops – kleine Zusage, ohne gi
    def add_done(self, cb: Callable[[Op[T]], None]) -> None: ...
    def result(self) -> T: ...        # wirft die gespeicherte Ausnahme
    def cancel(self) -> None: ...
def spawn(gen: Generator[Op[Any], Any, T], loop: Loop) -> Op[T]   # Ablauf als Generator: x = yield ctx.pw.dump()
def gather(*ops: Op[Any]) -> Op[tuple[Any, ...]]                  # parallel (z. B. alle RTSP-Prüfungen)
def run_sync(op: Op[T], loop: Loop, *, timeout: float) -> T        # CLI: eigenen GLib.MainContext drehen

@dataclass(frozen=True, slots=True)  # pwairplay.system.command – ohne gi
class CommandResult: argv: tuple[str, ...]; returncode: int; stdout: str; stderr: str; duration_s: float
class Runner(Protocol):                 # pwairplay.system.command – ohne gi
    def run(self, argv: Sequence[str], *, timeout: float, env: Mapping[str, str] | None = None) -> Op[CommandResult]
```
- Typen (`CommandResult`, `Runner`, `BASE_ENV`) liegen in `system/command.py`, damit Fakes, Parser und Tests sie
  ohne gi nutzen. `GioRunner` (`system/runner.py`) und `GLibLoop` (`system/gloop.py`) sind die gi-Umsetzungen.
- `GioRunner`: `Gio.SubprocessLauncher` mit `LC_ALL=C`, `communicate_utf8_async`, Zeitlimit über
  `GLib.timeout_add` → `force_exit()` **nur auf das eigene Gio.Subprocess-Objekt**. Nie Shell, nie String-Befehle.
- Abläufe (`build_status`, `apply`) sind Generatoren; dieselbe Funktion läuft im Tray (GLib-Hauptloop) und in der
  CLI (`run_sync`). Keine Hintergrund-Threads in der Bibliothek.
- `FakeLoop` + Fakes erfüllen Ops sofort (bzw. nach einer simulierten Zeit), ohne gi. `SystemContext.fake(dir)`
  baut FakeRunner, FakeAvahi, FakePipeWire, feste Uhr. Unbekannte argv → `UnexpectedCommand`.
- Alle öffentlichen Funktionen bekommen `ctx: SystemContext` als erstes Argument; keine globalen Singletons.

### 4. Ziel-Identität (ersetzt die ID `hostname:port`, 0a.1 + 0a.5)
```python
TargetId = NewType("TargetId", str)    # ^[a-z0-9][a-z0-9-]{0,47}$, z. B. "kueche", "onkyo-tx-nr575e-e6c195-music-assistant"
@dataclass(frozen=True, slots=True)
class Fingerprint:
    display_name: str                  # Dienstname ohne Präfix bis zum ersten '@', NFC, casefold
    port: int
    hostname: str                      # casefold, ohne Schlusspunkt
    prefix: str                        # Teil vor '@' (oft MAC, z. B. 0009B0E6C195), "" wenn keiner
@dataclass(frozen=True, slots=True)
class KnownTarget:                     # steht in state.json (ADR-0003), nicht in config.yaml
    id: TargetId; fingerprint: Fingerprint; first_seen: datetime; last_seen: datetime; volume_initialized: bool
def assign_ids(services: Sequence[RaopService], known: Sequence[KnownTarget]) -> IdentityResult
```
- **Wiedererkennung:** Merkmale Anzeigename, Präfix (**stark**) sowie Rechnername, Port (**schwach**). Präfix zählt
  nur, wenn nicht leer; **Port 5000 und 7000 zählen nicht** (AirPlay-Standardports, fast jedes Gerät hat sie). Ein
  Dienst gehört zu einem bekannten Ziel, wenn **mindestens 2** Merkmale gleich sind **und mindestens eins davon
  stark** ist. Rechnername + Port allein reicht also nicht (z. B. ein anderer MA-Player, der den Port eines
  verschwundenen bekommt). Bester Treffer gewinnt; jedes bekannte Ziel wird je Momentaufnahme höchstens einmal
  vergeben (absteigend nach Trefferzahl). Gleichstand zweier bekannter Ziele → Issue `identity_ambiguous`, der Dienst
  bekommt eine neue ID (nichts raten). Jede Wiedererkennung, bei der sich ein Merkmal geändert hat (Rechner, Port,
  Präfix), meldet Issue `identity_recognized` mit `params` alt/neu (Hinweis, kein Fehler).
- Beispiele aus echten Daten: MA-Umzug `d5369777-music-assistant.local:7331` → `music.local:7331`, Präfix
  `E17DAC19ED2C` → `4737AF9D15ED`: Anzeigename (stark) + Port 7331 = 2 → **dasselbe Ziel**. Neuer MA-Port für denselben
  Player: Anzeigename (stark) + Rechnername = 2 → dasselbe Ziel. „Onkyo TX-NR575E E6C195“ (direkt) vs. „… | Music
  Assistant“: Name, Rechner, Port, Präfix verschieden = 0 → verschiedene Ziele. Zwei Geräte mit gleichem Rechner und
  Port 7000: Port zählt nicht → nur 1 Merkmal → verschieden.
- **Neue ID** = Slug des Anzeigenamens (ä→ae, ö→oe, ü→ue, ß→ss, dann NFKD/ASCII, Nicht-Alnum → `-`, gekürzt auf 48).
  **Kollisionen:** die neuen Dienste mit gleichem Slug werden nach `(display_name, hostname, port)` sortiert; der
  erste bekommt den Slug, die weiteren `-2`, `-3` (Kürzung so, dass die Gesamtlänge ≤ 48 bleibt). Schon vergebene IDs
  (bekannte Ziele, eigene `targets:`) sind belegt. Deterministisch: geht `state.json` verloren, entstehen für
  dieselbe Momentaufnahme dieselben IDs, unabhängig von der Reihenfolge der Avahi-Meldungen.
- Eigene Ziele (`targets:` in der Config) behalten ihre `id`; Kollision mit einem gefundenen Ziel → das gefundene
  bekommt den Zusatz.
- **Feste Ausgangsnamen:** jeder Ausgang eines bekannten Ziels heißt `node.name = "airplay.<id>"` mit
  `node.description = <Anzeigename oder Umbenennung>` (ADR-0002). Adresswechsel ändern den Namen nicht mehr, damit
  findet WirePlumber das gemerkte Standardziel wieder.

### 5. Öffentliche Datenklassen (`pwairplay.model`, alle `frozen=True, slots=True`)
```python
class AddressState(StrEnum):  OK="ok"; REPAIRED="repaired"; MANUAL="manual"; UNUSABLE="unusable"
class AddressSource(StrEnum): ANNOUNCED="announced"; RECORDS="records"     # A-Records über Avahi (Abschnitt 2.3)
                              CONFIG="config"; TARGET="target"
class RejectReason(StrEnum):  LINK_LOCAL="link_local"; LOCAL="local"; OWN_BRIDGE="own_bridge"
                              VIA_GATEWAY="via_gateway"; IPV6_DISABLED="ipv6_disabled"; NO_ROUTE="no_route"
                              NOT_UNICAST="not_unicast"   # NEU S1-2c: Multicast, Broadcast, 0.0.0.0, Loopback, ungültig
class Found(StrEnum):         FOUND="found"; MISSING="missing"; MANUAL="manual"
class Reachability(StrEnum):  REACHABLE="reachable"   # RTSP-Antwort 200 auf OPTIONS
                              BUSY="busy"             # Antwort, die „belegt“ bedeutet (Test 15, Abschnitt 7)
                              AUTH="auth"             # 401/403: Passwort/Pairing nötig → für raop-sink unbrauchbar
                              NO_RTSP="no_rtsp"       # TCP offen, aber keine RTSP-Antwort
                              UNREACHABLE="unreachable"; UNKNOWN="unknown"
class OutputState(StrEnum):   MISSING="missing"; READY="ready"; IDLE="idle"; STREAMING="streaming"; ERROR="error"
class OutputOwner(StrEnum):   OWN="own"; LEGACY_MAIN="legacy-main"; LEGACY_SERVICE="legacy-service"; UNKNOWN="unknown"
class Label(StrEnum):         STREAMING="streaming"; PAUSED="paused"; READY="ready"; BUSY="busy"
                              UNREACHABLE="unreachable"; MISSING="missing"; HIDDEN="hidden"; ERROR="error"

@dataclass class RaopAnnouncement:   # eine aufgelöste Avahi-Meldung (je Schnittstelle + Protokoll)
    interface: str; protocol: Literal["IPv4","IPv6"]; service_name: str; hostname: str
    address: str; port: int; txt: Mapping[str, str]
@dataclass class RaopService:        # alle Meldungen eines Dienstnamens
    service_name: str; display_name: str; prefix: str; hostname: str; port: int
    announcements: tuple[RaopAnnouncement, ...]; host_records: tuple[str, ...]   # alle A-Records des Rechners
@dataclass class AddressInfo:
    reported: tuple[str, ...]; rejected: Mapping[str, RejectReason]
    used: str | None; source: AddressSource | None; state: AddressState
    candidates: tuple[str, ...]      # >1 gültige → Oberfläche fragt (repair_addresses: ask)
@dataclass class Output:
    node_id: int; node_name: str; description: str; state: OutputState; pw_state: str
    owner: OutputOwner; client_pid: int | None; volume: float | None; muted: bool | None
    is_default: bool                 # ist System-Standardausgang (Metadaten default.audio.sink)
    volume_raw: tuple[float, ...] = ()   # NEU S1-2c: channelVolumes roh (linear, wie pw-dump)
    # volume = Kubikwurzel des Mittels von volume_raw = Prozentwert wie bei wpctl (0.027 roh ≈ 0.30 = 30 %)
@dataclass class Program:
    node_id: int; app_name: str; app_id: str | None   # Flatpak-/Desktop-App-ID, falls ermittelbar
    binary: str | None; pid: int | None; media_name: str | None; pw_state: str
    mpris: str | None                # Busname, nur bei eindeutiger Zuordnung (Abschnitt 8)
@dataclass class Target:
    id: TargetId; name: str; service_name: str | None; hostname: str | None; port: int
    found: Found; hidden: bool; renamed: bool
    address: AddressInfo; reachable: Reachability
    outputs: tuple[Output, ...]      # >1 = Duplikat (alt + neu) → Warnung
    programs: tuple[Program, ...]; label: Label
@dataclass class DiscoverStatus:
    backend: Literal["systemd","child","none"]; running: bool; pid: int | None
    config_path: str; config_current: bool; restart_expected_until: datetime | None
    legacy_main_discover: bool; legacy_services: tuple[str, ...]
@dataclass class Issue: code: str; message: str; target_id: TargetId | None = None; params: Mapping[str, str] = {}
@dataclass class StatusReport:
    schema_version: int; generated_at: datetime; host: str; pipewire_version: str | None
    discover: DiscoverStatus; targets: tuple[Target, ...]; issues: tuple[Issue, ...]
```
Neu ggü. S1-2: `Reachability.BUSY/AUTH/NO_RTSP`, `Output.volume/muted/is_default`, `Program.app_id/mpris`,
`Label` als Enum (Codes statt deutscher Wörter), `Issue.params`, `RaopService.host_records/prefix`,
`AddressSource.RECORDS` ersetzt `RESOLVED`, `OutputOwner.OWN` ersetzt `PANEL="airplay-panel"`.
Neu S1-2c: `Output.volume_raw`, `RejectReason.NOT_UNICAST` (beides ohne Erhöhung von `schema_version`).

**Lautstärke:** `volume` ist der Wert, den `wpctl get-volume` zeigt und `wpctl set-volume` erwartet (Kubikwurzel
der linearen `channelVolumes`, Mittel über die Kanäle); Deckel und Startlautstärke (Abschnitt 8) beziehen sich auf
diesen Wert. `volume_raw` ist nur zur Diagnose (z. B. WirePlumber-Wert `1.95` ≈ 125 %).

**Besitz `own` (zwei Stufen):**
- **Anzeigen:** `own`, wenn `node.name` mit `airplay.` beginnt bzw. `airplay.managed = true` (Regel 1/2/3 aus
  ADR-0002) **oder** die Client-PID gleich der PID des Discover-Prozesses ist. Das reicht für Status und Tray.
- **Vor jeder verändernden Aktion** an Prozessen oder Objekten (Reparieren, Neustart im child-Modus, `pw-cli destroy`,
  Beenden einer Waise) wird der Besitz **neu bewiesen**: PID des Discover-Prozesses (systemd `MainPID` bzw. eigenes
  Gio.Subprocess), `/proc/<pid>/exe` = pipewire-Binärpfad, cmdline enthält genau unseren Config-Pfad, und
  Elternprozess = `systemd --user` (systemd-Modus) bzw. unser eigener Prozess (child-Modus). Passt etwas nicht →
  keine Aktion, Issue/Fehler. Nie per Namensmuster (Konzept 7). Lesen über `system/proc.py`.

**Ausgang-Zustand aus pw-dump:** `suspended → ready`, `idle → idle` (Etikett `paused` nur mit Programmen, sonst
`ready`), `running → streaming`, `error → error`, kein Node → `missing`. Zusätzlich `error`, wenn der Journal-Folger
(ADR-0002, 0a.12) für dieses Ziel Sendefehler meldet. Rohwert in `pw_state`.

**Zuordnung Node → Ziel:** (1) `node.name` beginnt mit `airplay.` → Rest ist die Ziel-ID; (2) Modul-`args` aus
pw-dump (`raop.name`, nur für Module im Haupt-PipeWire, also Altlasten); (3) `node.name` von hinten zerlegen
`^raop_sink\.(?P<host>.+)\.(?P<ip>[0-9.]+|[0-9a-fA-F:]+)\.(?P<port>\d+)$` und über Rechnername + Port zuordnen
(Ausgänge der Auffangregel, ADR-0002). Ohne Treffer → Issue `unmapped_output`.
**Besitzer** über `client.id` → `application.process.id` (für Ausgänge ist das die PID des pipewire-Prozesses,
der das raop-sink geladen hat): `own` siehe „Besitz“ oben, Modul im Haupt-Dump = `legacy-main`, bekannter Altdienst
= `legacy-service` (Issue `legacy_service`), sonst `unknown`. Ein eigener Ausgang, dessen Adresse im Node-Namen
(Auffangregel) die Adressprüfung nicht besteht → Issue `output_bad_address`.

### 6. Fehlerarten (`pwairplay.errors`)
`PwairplayError` (Basis) → `CommandMissing`, `CommandTimeout`, `CommandFailed` (nur über `result.check()`),
`OpTimeout`, `OpCancelled` (Zusage abgelaufen/abgebrochen), `AvahiUnavailable`, `PipeWireUnavailable`,
`ConfigInvalid`, `ConfigTooNew`, `LockBusy`, `BusyStreaming`, `DiscoverNotRunning` (Kindprozess-Modus ohne laufendes
Tray-Programm), `LegacyActive`, `UnexpectedCommand` (nur Tests).
Jede Ausnahme trägt `code` (snake_case, stabil) und `params`; der Text wird erst bei der Ausgabe über gettext erzeugt.

### 7. Prüfungen und Auswahl (öffentliche Funktionen, Sprint 1 lesend)
```python
pwairplay.discovery.browse(ctx, *, timeout: float = 6.0) -> Op[list[RaopAnnouncement]]  # bis AllForNow/Zeitlimit
pwairplay.discovery.group(anns, records: Mapping[str, Sequence[str]]) -> list[RaopService]
pwairplay.discovery.identity.assign_ids(services, known) -> IdentityResult               # rein
pwairplay.addresses.load_netinfo(ctx) -> Op[NetInfo]        # ip -j -d addr (mit linkinfo.info_kind), ip -j route
pwairplay.addresses.check(ip, net: NetInfo, route: RouteInfo | None) -> RejectReason | None   # rein
pwairplay.addresses.route_get(ctx, ip) -> Op[RouteInfo]     # ip -j route get <ip>, je Lauf gecacht
pwairplay.addresses.decide(svc, net, routes, cfg) -> AddressInfo                         # rein
pwairplay.addresses.probe(ctx, ip, port, *, timeout: float = 1.5) -> Op[Reachability]    # RTSP OPTIONS
pwairplay.state.read_graph(ctx) -> Op[PwGraph]              # pw-dump; pactl wird zum LESEN nicht benutzt
pwairplay.state.build_status(ctx, cfg, *, probe: bool = True, timeout: float = 6.0) -> Op[StatusReport]
pwairplay.state.report_from_snapshot(snapshot: Snapshot, cfg) -> StatusReport            # rein, Kern der Tests
pwairplay.state.to_json(report) -> dict
```
**Regeln für `check`** (erste trifft):
1. Keine gültige Adresse, Multicast (224/4, ff00::/8), Broadcast (255.255.255.255 oder Broadcast-Adresse eines
   eigenen Netzes), unspezifiziert (0.0.0.0, ::), Loopback (127/8, ::1) → `not_unicast`.
2. `fe80::/10` → `link_local`; IPv6 bei `ipv4_only` → `ipv6_disabled`.
3. Eigene Adresse oder Route Typ `local`/`dev lo` → `local`.
4. **Ist eine Route bekannt** (`ip route get`), entscheidet **`route.dev`**: virtuelle eigene Schnittstelle →
   `own_bridge`; sonst weiter mit 5. Nur **ohne** Route wird über die Netze aus `ip -j -d addr` geschlossen (Adresse
   liegt im Netz einer virtuellen Schnittstelle, auch `linkdown` → `own_bridge`).
   *Virtuell* = `linkinfo.info_kind` ∈ {bridge, veth, dummy, vxlan, vrf, geneve}.
   **`macvlan` und `ipvlan` sind nicht virtuell** (sie hängen direkt im physischen LAN, z. B. Host-Schnittstelle zu
   Containern mit eigener LAN-Adresse); ebenso `wireguard`/`tun` (VPN, siehe unten). Fehlt `linkinfo`, Rückfall auf Namen `docker*`, `br-*`, `virbr*`, `veth*`.
5. RFC1918 mit Route über das Default-Gateway (`via` = Gateway der Default-Route) → `via_gateway`.
6. Keine Route → `no_route`.
Keine festen Netzbereiche. Eine RFC1918-Route über ein anderes `via` (VPN/WireGuard) gilt als gültig.

**Auswahl `decide`:** (1) `rules.address` für den Rechnernamen → `config`, Zustand `manual`; die Adresse wird
**trotzdem geprüft** (0a.5): fällt sie durch `check` → Issue `manual_address_invalid`, weicht sie von allen
A-Records ab → `manual_address_differs`. (2) Sonst gültige A-Records (`host_records`) → `records`. (3) Sonst
gültige gemeldete IPv4 → `announced`. Mehrere verschiedene gültige → `candidates`. Zustand `repaired`, wenn
mindestens eine gemeldete IPv4 verworfen wurde; `unusable`, wenn nichts Gültiges bleibt.
**Wichtig (0a.2):** auch bei `ok` steht `used` immer in der Regel (ADR-0002); `repaired` ist nur noch Anzeige.

**Erreichbarkeit `probe` (0a.4):** TCP auf `used:port`, dann `OPTIONS * RTSP/1.0\r\nCSeq: 1\r\nUser-Agent:
<v>\r\n\r\n`, erste Antwortzeile lesen. `200` → `reachable`; `401/403` → `auth`; `453`
oder anderer Code, den Test 15 als „belegt“ ausweist → `busy`; Verbindung ok, aber keine RTSP-Zeile in 1,5 s →
`no_rtsp`; Verbindung abgelehnt/Zeitlimit → `unreachable`. Prüfungen parallel (`gather`), nur für sichtbare Ziele,
höchstens alle 30 s je Ziel (OPTIONS auf ein Gerät, das gerade spielt, soll selten sein).

### 8. Programme, MPRIS und Lautstärke (Schnittstelle, umgesetzt in Phase 1–2)
```python
pwairplay.control.set_default(ctx, target_id) -> Op[None]           # wpctl set-default <node-id> (Ziel wählen, Abschnitt 0)
pwairplay.control.move_program(ctx, node_id, target_id, *, remember: bool = False) -> Op[None]
pwairplay.control.disconnect(ctx, target_id) -> Op[DisconnectResult]   # Trennen, Details nach Test 4 + 14
pwairplay.control.set_volume(ctx, target_id, value: float) -> Op[None] # wpctl set-volume --limit <max>
pwairplay.control.match_mpris(ctx, program: Program) -> Op[str | None] # Busname oder None (nicht eindeutig)
pwairplay.control.play_pause(ctx, bus_name) -> Op[None]
```
- **`move_program(remember=False)`** = „nur jetzt“ (Abschnitt 0): verschieben, danach das von WirePlumber gemerkte
  Ziel für diese App entfernen (0a.6). `remember=True` = Häkchen „immer so“: WirePlumber darf es behalten, und die
  Entscheidung steht in `settings.yaml` (ADR-0003), damit die Oberfläche sie anzeigt. Genauer Mechanismus
  (Metadaten `target.object` vs. restore-stream-Datei von WirePlumber 0.4.17) → **Test 14**.
- **MPRIS-Zuordnung** (0a.14), Reihenfolge: (1) App-ID: Flatpak-Programme über `pipewire.access.portal.app_id`
  bzw. die cgroup `app-flatpak-<id>-*.scope` der Programm-PID; MPRIS-Seite über
  `GetConnectionUnixProcessID` des Busnamens → dieselbe cgroup/App-ID. (2) Prozessbaum: `application.process.id`
  und deren Vorfahren gegen die MPRIS-PID (Chrome: Audio-Hilfsprozess 740034 → Browser 60246). (3)
  `pipewire.sec.pid` **nur für native PipeWire-Clients**; bei Pulse-Clients ist es die PID von pipewire-pulse
  (Fixture: 733382) und wird ignoriert. Mehr als ein Kandidat → `None`, Knopf ausgegraut.
- **Lautstärke-Schutz (0a.8):** erscheint der Ausgang eines Ziels mit `volume_initialized = false` (state.json),
  setzt `monitor` die Startlautstärke (`volume.start_percent`, Standard 30 %) **bevor** ein Programm darauf spielt,
  und merkt sich das. Jeder Wert über `volume.max_percent` (Standard 100 %) wird beim Erkennen einmal auf den Deckel
  gesetzt (Ereignis im Log). Regler in der Oberfläche enden beim Deckel. Ob die Lautstärke des Knotens beim Gerät
  ankommt und wie WirePlumber sie über `media.name` wiederherstellt → **Test 8**.

### 9. Format `airplayctl status --json`
- Oberste Ebene: `schema_version` (jetzt **1**), `generated_at` (ISO 8601 mit Zone), `host`, `pipewire_version`,
  `discover`, `targets`, `issues`. Feldnamen `snake_case`, Enums als Codes (nicht übersetzt). `message` in
  `issues` ist in der Sprache der Umgebung (gettext); Skripte werten `code` aus.
- `schema_version` steigt nur bei Umbenennen/Entfernen/Bedeutungsänderung; neue Felder ohne Erhöhung, Leser
  ignorieren Unbekanntes. Ziele sortiert nach `name`, dann `id`.
- **Exit-Codes** (gelten für alle `airplayctl`-Befehle):
  | Code | Bedeutung |
  |---|---|
  | 0 | ok; bei `status`: Bericht erzeugt (auch mit Issues) |
  | 1 | Fehler (unerwartete Ausnahme, Befehl fehlgeschlagen, `LockBusy`, `BusyStreaming` ohne `--force`) |
  | 2 | Bedienfehler (argparse: unbekannte Option, fehlendes Argument) – nur argparse vergibt 2 |
  | 3 | PipeWire nicht erreichbar (JSON trotzdem, ohne Ausgänge) |
  | 4 | `DiscoverNotRunning` (child-Modus ohne laufendes Tray-Programm, ADR-0002) |
  | 5 | Avahi nicht erreichbar (JSON mit Ausgängen, ohne Funde) |
  | 78 | Config ungültig (`EX_CONFIG` aus sysexits.h; Bericht mit Standardwerten + Issue `config_invalid`) |
  Treffen mehrere zu, gilt die **Rangfolge 3 → 5 → 78** (erster Treffer); 4 und 1 kommen nur aus Befehlen, die
  keinen Bericht erzeugen. **Änderung ggü. S1-2b:** Config ungültig war 2 und kollidierte mit argparse.
- **Issue-Codes** (`code` ist stabil, `params` als Text; neue Codes ohne Erhöhung von `schema_version`):
  | Code | Ebene | Bedeutung, wichtige `params` |
  |---|---|---|
  | `pipewire_unavailable` | global | pw-dump scheitert (Exit 3) |
  | `avahi_unavailable` | global | avahi-daemon fehlt/Fehler (Exit 5) |
  | `config_invalid` | global | Config-Fehler, Standardwerte benutzt (Exit 78); `path`, `source` |
  | `config_not_loaded` | global | Config-Datei vorhanden, wird aber (noch) nicht ausgewertet – Standardwerte aktiv (Sprint 1, solange `config.load` fehlte; seit S2-9 nicht mehr erzeugt, stattdessen `config_invalid`, `config_too_new`, `config_version_missing`, `unknown_key`, `overridden_by_config`); `path`. Ob die erzeugte Discover-Config geladen ist, steht in `discover.config_current`, nicht als Issue |
  | `legacy_main_discover` | global | raop-discover im Haupt-PipeWire aktiv |
  | `legacy_service` | global | Altdienst aktiv (`raop-music-assistant.service`); `unit` |
  | `unmapped_output` | global | RAOP-Ausgang ohne Ziel; `node_name` |
  | `send_errors` | global/Ziel | Sendefehler aus dem Journal (ADR-0002 Abschnitt 7); `count`, `window_s` |
  | `duplicate_output` | Ziel | mehr als ein Ausgang; `count` |
  | `output_bad_address` | Ziel | vorhandener Ausgang nutzt eine Adresse, die `check` verwirft (z. B. heute 172.17.0.1, fe80); `node_name`, `address`, `reason` |
  | `address_unusable` | Ziel | keine gültige Adresse (`AddressState.UNUSABLE`) |
  | `address_candidates` | Ziel | mehrere gültige Adressen, Nutzer soll wählen; `candidates` (kommagetrennt) |
  | `manual_address_invalid` | Ziel | Handeintrag fällt durch `check`; `address`, `reason` |
  | `manual_address_differs` | Ziel | Handeintrag weicht von allen A-Records ab; `address`, `records` |
  | `identity_recognized` | Ziel | bekanntes Ziel mit geändertem Rechner/Port/Präfix wiedererkannt; `changed`, `old`, `new` |
  | `identity_ambiguous` | Ziel | Wiedererkennung nicht eindeutig, neue ID vergeben; `candidates` |
  Config-Warnungen aus ADR-0003 (`unknown_key`, `overridden_by_config`, …) erscheinen mit `code` aus ADR-0003.
  Die Liste ist abschließend für Sprint 1; neue Codes werden hier nachgetragen.
- **Textausgabe** (`airplayctl status` ohne `--json`): Namen, Dienstnamen, TXT-Werte und Rechnernamen kommen von
  fremden Geräten. Steuerzeichen (Unicode-Kategorie `Cc`/`Cf` außer normalem Leerzeichen, insbesondere ESC, CR, LF,
  BEL, Bidi-Steuerzeichen U+202A–U+202E, U+2066–U+2069) werden vor der Ausgabe maskiert (`\x1b`, `‮`), damit kein
  Gerät das Terminal steuern oder Zeilen fälschen kann. JSON bleibt inhaltlich unverändert (json.dumps maskiert
  Zeichen < 0x20 selbst; Bidi-Zeichen bleiben drin, Leser von `--json` müssen selbst maskieren).

Beispiel (gekürzt, Werte aus den Fixtures 16:20; Zustand **nach** einem `apply` mit `hide: ["*Lars Boxen*"]`,
Altlasten noch aktiv):
```json
{
  "schema_version": 1, "generated_at": "2026-12-05T16:30:00+01:00",
  "host": "julian-Precision-7560-3000", "pipewire_version": "1.0.5",
  "discover": {
    "backend": "systemd", "running": true, "pid": 951234,
    "config_path": "/home/julian/.local/state/pipewire-airplay-gui/discover.conf",
    "config_current": true, "restart_expected_until": null,
    "legacy_main_discover": true, "legacy_services": ["raop-music-assistant.service"]
  },
  "targets": [
    {
      "id": "kueche", "name": "Küche", "service_name": "E45F01642431@Küche",
      "hostname": "pi4remoteAudioSink.local", "port": 7000,
      "found": "found", "hidden": false, "renamed": false,
      "address": {"reported": ["192.168.188.77", "fe80::2483:29ca:123c:88e4"],
                  "rejected": {"fe80::2483:29ca:123c:88e4": "link_local"},
                  "used": "192.168.188.77", "source": "records", "state": "ok", "candidates": []},
      "reachable": "reachable",
      "outputs": [{"node_id": 415, "node_name": "airplay.kueche", "description": "Küche",
                   "state": "ready", "pw_state": "suspended", "owner": "own", "client_pid": 951234,
                   "volume": 0.3, "volume_raw": [0.027, 0.027], "muted": false, "is_default": false},
                  {"node_id": 322, "node_name": "raop_sink.pi4remoteAudioSink.local.fe80::2483:29ca:123c:88e4.7000",
                   "description": "Küche", "state": "ready", "pw_state": "suspended", "owner": "legacy-main",
                   "client_pid": 733375, "volume": 1.0, "volume_raw": [1.0, 1.0], "muted": false,
                   "is_default": false}],
      "programs": [], "label": "ready"
    },
    {
      "id": "onkyo-tx-nr575e-e6c195-music-assistant",
      "name": "Onkyo TX-NR575E E6C195 | Music Assistant",
      "service_name": "4737AF9D15ED@Onkyo TX-NR575E E6C195 | Music Assistant",
      "hostname": "music.local", "port": 7331,
      "found": "found", "hidden": false, "renamed": false,
      "address": {"reported": ["172.17.0.1", "192.168.188.197"], "rejected": {"172.17.0.1": "local"},
                  "used": "192.168.188.197", "source": "records", "state": "repaired", "candidates": []},
      "reachable": "reachable",
      "outputs": [{"node_id": 412, "node_name": "airplay.onkyo-tx-nr575e-e6c195-music-assistant",
                   "description": "Onkyo TX-NR575E E6C195 | Music Assistant", "state": "streaming",
                   "pw_state": "running", "owner": "own", "client_pid": 951234,
                   "volume": 0.3, "volume_raw": [0.027, 0.027], "muted": false, "is_default": true}],
      "programs": [{"node_id": 501, "app_name": "Google Chrome", "app_id": null, "binary": "chrome",
                    "pid": 740034, "media_name": "Playback", "pw_state": "running",
                    "mpris": "org.mpris.MediaPlayer2.chromium.instance60246"}],
      "label": "streaming"
    },
    {
      "id": "speaker-lars-boxen-music-assistant", "name": "Speaker Lars Boxen | Music Assistant",
      "service_name": "3EAE1B4D661E@Speaker Lars Boxen | Music Assistant",
      "hostname": "music.local", "port": 7269, "found": "found", "hidden": true, "renamed": false,
      "address": {"reported": ["172.17.0.1", "192.168.188.197"], "rejected": {"172.17.0.1": "local"},
                  "used": "192.168.188.197", "source": "records", "state": "repaired", "candidates": []},
      "reachable": "unknown", "outputs": [], "programs": [], "label": "hidden"
    },
    {
      "id": "testbox", "name": "Testbox", "service_name": null, "hostname": null, "port": 5000,
      "found": "manual", "hidden": false, "renamed": false,
      "address": {"reported": [], "rejected": {}, "used": "192.168.188.99", "source": "target",
                  "state": "manual", "candidates": []},
      "reachable": "unreachable", "outputs": [], "programs": [], "label": "unreachable"
    }
  ],
  "issues": [
    {"code": "legacy_main_discover", "message": "raop-discover läuft noch im Haupt-PipeWire und erzeugt doppelte Ausgänge.", "target_id": null, "params": {}},
    {"code": "legacy_service", "message": "Alter Zusatzdienst raop-music-assistant.service erzeugt eigene AirPlay-Ausgänge.", "target_id": null, "params": {"unit": "raop-music-assistant.service"}},
    {"code": "duplicate_output", "message": "Ziel hat 2 Ausgänge.", "target_id": "kueche", "params": {"count": "2"}},
    {"code": "output_bad_address", "message": "Ausgang raop_sink.pi4remoteAudioSink.local.fe80::2483:29ca:123c:88e4.7000 nutzt die unbrauchbare Adresse fe80::2483:29ca:123c:88e4 (link-lokal (fe80)).", "target_id": "kueche", "params": {"node_name": "raop_sink.pi4remoteAudioSink.local.fe80::2483:29ca:123c:88e4.7000", "address": "fe80::2483:29ca:123c:88e4", "reason": "link_local"}},
    {"code": "unmapped_output", "message": "Ausgang raop_sink.music-assistant.lan gehört zu keinem gefundenen Ziel.", "target_id": null, "params": {"node_name": "raop_sink.music-assistant.lan"}}
  ]
}
```
Ausgeblendete Ziele erscheinen mit `hidden: true` und **ohne** Ausgang (Abschnitt 0: werden gar nicht angelegt),
damit „Regeln“ sie anzeigen kann. `reachable` wird für sie nicht geprüft.

## Alternativen
- **gi ganz aus der Bibliothek heraushalten** (avahi-browse parsen, subprocess + Threads): so war S1-2; widerspricht
  0a.3 und 0a.14 und braucht für Flatpak ohnehin einen zweiten Avahi-Weg. Verworfen.
- **python3-dbus** für Avahi: siehe Abschnitt 2. Verworfen.
- **asyncio** statt eigener `Op`: PyGObject 3.48 hat keine asyncio-Anbindung an den GLib-Loop (erst ab 3.50, als
  Versuch). Zwei Loops in einem Programm wären fehleranfällig. Wieder prüfen, wenn die Mindestversion ≥ 3.50 ist.
- **ID `hostname:port`** (S1-2): bricht bei MA-Umzug und dynamischen Ports, und WirePlumber verliert das gemerkte
  Standardziel. Verworfen zugunsten von Abschnitt 4.
- **ID aus zufälliger UUID**: eindeutig, aber unlesbar in `pactl list`, `wpctl status` und `config.yaml`. Verworfen.
- **pactl zum Lesen:** zerstört Umlaute, andere IDs. Verworfen; pactl/wpctl nur zum Schalten.
- **`ResolveHostName` statt RecordBrowser:** liefert nur eine, zufällige Adresse (für `music.local` die eigene
  Docker-Adresse 172.17.0.1). Verworfen.
- **Immer `ServiceBrowserNew` + Signalpuffer** (S1-2b): wettlaufanfällig; `Server2.*Prepare` + `Start` gibt es ab
  Avahi 0.8 (API 516). Bleibt nur Rückfall für ältere Avahi.

## Folgen
- Reine Logik bleibt ohne gi testbar; die Adapter in `system/` brauchen für ihre eigenen Tests python3-gi (in CI als
  Systempaket bzw. als `live`-Marker).
- CLI braucht python3-gi + typelib Gio-2.0; `check`/`install` melden das.
- Skripte, die bisher Exit 2 als „Config ungültig“ werten würden, müssen 78 prüfen (vor der ersten Veröffentlichung,
  daher ohne Übergang).
- `state.json` wird zur Pflicht-Datei für die Wiedererkennung; ihr Verlust ist harmlos (deterministische IDs).
- Akzeptanztest S1-4 (offline): aus den Fixtures 7 Ziele, MA-Ziele mit 192.168.188.197 (`repaired`), Küche mit .77
  und `ok`, IDs wie im Beispiel, keine fe80-Adresse in `used`.
- CLAUDE.md ist noch auf Konzept 2.0/`airplay-panel` (Koordinator).

## Erst durch Live-Tests zu bestätigen (Konzept Abschnitt 10)
| Annahme | Test |
|---|---|
| `node.name`/`node.description` aus `stream.props` der Regel kommen im Haupt-Graphen an | 11 |
| Lautstärke-Schutz: Startwert wirkt am Gerät, WirePlumber-Wiederherstellung über `media.name` stört nicht | 8 |
| Antwort auf OPTIONS, wenn ein anderes Gerät schon spielt („belegt“); OPTIONS stört die laufende Sitzung nicht | 15 |
| MPRIS-Zuordnung bei zwei tönenden Chrome-Tabs und bei einer Flatpak-App | 5 (+ Flatpak-Fall ergänzen) |
| „Nur jetzt“ vs. „immer so“ bei WirePlumber 0.4.17 | 14 |
| Prepare → Start liefert alle Dienste; `Free` räumt auf (auch nach Zeitlimit); `Start`/`Free` am Browser-Objekt wie im Avahi-0.8-Quelltext (im Fixture nur die Server-Schnittstelle introspektiert) | Test A1: 50× `airplayctl status`, immer gleiche Zielzahl; danach `busctl --system tree org.freedesktop.Avahi` (lesend): keine übrig gebliebenen Browser-Objekte |

## Offene Fragen
1. ~~App-ID~~: entschieden (Abschnitt 0): `io.github.dajuly20.PipewireAirplayGui`.
2. `idle` ohne Programme gilt als `ready` (Vorschlag) – Julian hat das nicht entschieden, ist aber reine Anzeige;
   ohne Widerspruch so.
