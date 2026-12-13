# ADR-0005: Nie PipeWire, pipewire-pulse oder WirePlumber neu starten

- **Status:** vorgeschlagen (Architekt, 2026-12-05, Auftrag P-1); Nachtrag 0.1.2 (06.12.): Knopf auf Anforderung
- **Bezug:** KONZEPT-GUI.md Abschnitt 0 („MUSS: Ton und Mikro brechen nie weg“), 0a.10, 2, 6, 7 · ADR-0001
  (Besitz, Fehlerarten), ADR-0002 (Abschnitte 1, 3, 5), ADR-0003 (`preferences`) · LIVE-TESTS.md (Test 1, 16:27;
  Deinstallation 18:08)
- **Ändert:** ADR-0002 Abschnitt 1 (Unit ohne `Also=`), 3 (apply), 5 (Migration komplett neu), Konzept 0a.10 und 6

## Kontext
Am 2026-12-05 brachen dreimal Ton (Chrome, Claude-App) und Mikro (ReSpeaker) weg, jedes Mal nach einem Neustart des
Haupt-PipeWire: 17:42, 18:08 (`airplayctl uninstall --restart-pipewire`), 18:09:53 (`--restore --restart-pipewire`).
Julian: „das darf im finalen nicht mehr passieren“ (Abschnitt 0, MUSS).

Lesend am Laptop geprüft (PipeWire 1.0.5, WirePlumber 0.4.17, 18:13), dazu Quelltext 1.0.5 von `impl-core.c`,
`impl-module.c`, `module-raop-discover.c`, `module-raop-sink.c` und `/usr/share/wireplumber/scripts/restore-stream.lua`:

1. **Rechte im Haupt-Graphen (pw-dump):** alle Module `permissions: [r, m]` (fest im Code: `PW_MODULE_PERM_MASK`),
   raop-sink-Nodes und Clients `[r, w, x, m]`, Metadata `default`/`route-settings` `[r, w, x]`.
   `registry_destroy()` verlangt `X` → **`pw-cli destroy` auf ein Modul wird immer abgelehnt** (auch für
   „unrestricted“-Clients); auf raop-sink-Nodes/Clients wäre es erlaubt.
2. **raop-discover 1.0.5 legt zerstörte Ausgänge wieder an:** stirbt ein raop-sink-Untermodul (Node zerstört →
   Stream-Fehler → `pw_impl_module_schedule_destroy`; Client zerstört → `core_destroy`), setzt `submodule_destroy`
   nur `t->module = NULL`; der Tunnel bleibt. Bei der nächsten mDNS-Meldung nach einem `REMOVE` (Gerät Standby/zurück,
   Netzwechsel, MA-Neustart, IPv6 weg) entsteht der Ausgang neu. Altausgänge lassen sich also nur **zeitweise** entfernen.
3. **Altlast läuft gerade wieder:** nach dem Restore 18:09:53 ist `~/.config/pipewire/pipewire.conf.d/raop-discover.conf`
   zurück, Modul id 29 geladen, drei Ausgänge (`raop_sink.…`); `raop-music-assistant.service` liegt wieder in
   `~/.config/systemd/user/`.
4. **`Linger=yes`** für julian: die systemd-Benutzerinstanz und damit PipeWire überleben das **Abmelden**. „Wirkt
   nach der nächsten Anmeldung“ stimmt hier nicht; erst ein Neustart des Rechners (oder ein Absturz/Update von
   PipeWire) lädt die Config neu.
5. **WirePlumber 0.4.17 schreibt seinen Zustand selbst und komplett:** `restore-stream.lua` speichert die ganze
   Tabelle 1 s nach jeder Änderung (`storeAfterTimeout`), `module-default-nodes` nach `save-interval-ms`
   (Liste `default.configured.audio.sink.0…15`, neuester vorn). Eine Datei, die man bei laufendem WirePlumber ändert,
   wird bei der nächsten Änderung überschrieben – deshalb hat `uninstall --restart-pipewire` WirePlumber gestoppt.
   Es gibt **keinen Laufzeitweg zum Löschen** von `restore-stream`-Einträgen (`route-settings` ignoriert `value == nil`);
   Ziel-Einträge verschwinden nur, wenn ein **laufender** Stream `target.object = -1` bekommt.
6. **Tote Einträge sind harmlos:** `restoreTarget` sucht den Node per Name, findet keinen → tut nichts.
   `default-nodes` nimmt beim Fehlen des Standardziels den nächsten **vorhandenen** Namen aus der Liste. Heute:
   `default.configured.audio.sink = raop_sink.music.local.…7331` (gibt es nicht) → wirksam ist
   `alsa_output.pci-0000_00_1f.3.analog-stereo`. Mit festen Namen `airplay.<id>` (ADR-0002) entstehen keine neuen
   toten Einträge; die alten `raop_sink.…` kommen nach der Migration nur wieder, wenn ein Ausgang der Auffangregel
   zufällig denselben Standardnamen bekommt (dann verhält er sich wie heute).
7. **Discover als eigener Prozess** ist ein gewöhnlicher Client (`pipewire -c …`, Vorlage `filter-chain.service`).
   Sein Neustart entfernt nur seine eigenen Nodes; Streams darauf wandern um und kommen zurück (Test 1, 16:27:
   Claude-Stream sprang auf einen anderen AirPlay-Ausgang und kam von selbst zurück). Chrome, Claude und das Mikro
   hängen an `pipewire-pulse` bzw. ALSA-Nodes des Haupt-PipeWire, nicht an diesem Prozess.
8. **Achtung `Also=pipewire.socket`:** `filter-chain.service` (und ADR-0002 Abschnitt 1) hat es im `[Install]`.
   `systemctl --user disable <unsere-unit>` schaltet `Also=`-Units **mit ab** → `uninstall` hätte `pipewire.socket`
   deaktiviert. Für ein Paket von PipeWire selbst sinnvoll, für uns falsch.
9. **Audio-Hilfsprozesse (lesend):** Chrome `1108178` (Eltern 60246, `/opt/google/chrome/chrome`), Claude-App
   `1104174` (Eltern 4068, `/usr/lib/claude-desktop/claude-desktop (deleted)` – Binärdatei nach Update ersetzt),
   whatsie (Flatpak, `/app/lib/libexec/QtWebEngineProcess`, gestartet 03.12., also vor dem Neustart). Chrome und
   Claude haben ihren Audio-Dienst nach 18:09:53 neu (18:13:41 bzw. 18:11:01), ohne dass der Browser neu startete.
   Ob das Chromium von selbst tut oder Julian nachgeholfen hat, ist offen (Test R1).

## Entscheidung

### 1. Grundsatz (ohne Ausnahme im Produkt)
Kein Codepfad von `pwairplay`, `airplayctl` oder `pipewire-airplay-gui` stoppt, startet neu, beendet, maskiert oder
deaktiviert `pipewire`, `pipewire-pulse`, `wireplumber` (Service **und** Socket) oder `pipewire-session-manager`.
Auch kein Notfallknopf. Ein Neustart, der doch nötig scheint, wird **als Befehl zum Kopieren** angezeigt, nie
ausgeführt. Das ist strenger als Abschnitt 0 („nur nach ausdrücklicher Rückfrage“) und erfüllt ihn; siehe offene Frage 1.

Erlaubt bleiben lesende Abfragen (`systemctl --user show|is-active|is-enabled|status|cat` auf diese Units, `pw-dump`,
`pw-metadata` lesen) und Schalten über die normalen Schnittstellen (`wpctl set-default|set-volume`,
`pactl move-sink-input`, `pw-metadata -n default … target.object`), die auch das Panel benutzt.

### 2. AirPlay-Suche nur als eigener Prozess
Wie ADR-0002 Abschnitt 1. Änderungen an `stream.rules` = nur `pipewire-airplay-gui-discover.service` (bzw. das eigene
Kindprozess-Objekt) neu starten. Ergänzungen:
- **Kein `Also=` im `[Install]`** der Unit (Kontext 8). `WantedBy=default.target pipewire.service`, `BindsTo=pipewire.service`
  bleiben (wirken nur in Richtung PipeWire → unser Dienst).
- Ein Neustart des eigenen Dienstes berührt Chrome/Claude/Mikro nicht (Kontext 7). Er unterbricht nur AirPlay-Streams;
  dafür gilt weiter ADR-0002 Abschnitt 3 (nur bei Änderung, `BusyStreaming` ohne `--force`, Verlust-Schutz-Frist).
  Bestätigung durch Live-Test N1 (unten), weil Test 1 nur einen stummen Claude-Stream hatte.

### 3. Migration aus `pipewire.conf.d` ohne Neustart: **dulden bis zum nächsten PipeWire-Start**
Ablauf in `install` (ersetzt ADR-0002 Abschnitt 5, Schritte 3 und 4):
1. Altdienst (`raop-music-assistant.service`, eigener Prozess): wie bisher stoppen und abschalten (nach Rückfrage,
   `BusyStreaming`-Prüfung wie bei apply). Unkritisch, Kontext 7.
2. Nutzer-Datei `raop-discover.conf` → `raop-discover.conf.disabled-by-pipewire-airplay-gui`. Harmlos: PipeWire liest
   sie nur beim Start.
3. **Das laufende Modul bleibt bis zum nächsten Start des Haupt-PipeWire** (Neustart des Rechners, PipeWire-Update,
   Absturz). Kein `pw-cli destroy`, kein Verstecken.
4. Bis dahin verhindert `discover may-start` (ExecCondition bzw. Prüfung vor dem Kindprozess) den neuen Prozess →
   **keine Duplikate**. Die alten Ausgänge funktionieren weiter wie heute. `apply` schreibt die Config trotzdem
   (`blocked_by_legacy=True`). Sobald PipeWire irgendwann ohne die Datei startet, startet unser Dienst über
   `WantedBy=pipewire.service` von selbst.
5. Status/Tray/CLI: Issue `legacy_pending` („Umstellung wirkt nach dem nächsten Neustart des Rechners. Bis dahin
   gelten die alten AirPlay-Ausgänge.“). Bei `Linger=no` darf der Text „nach der nächsten Anmeldung“ lauten
   (`loginctl show-user -p Linger`, lesend).
- raop-discover aus **System**-Verzeichnissen: unverändert Befund mit Befehl zum Kopieren.

Begründung: Module sind nicht entladbar (Kontext 1). Nodes zerstören ginge, aber raop-discover legt sie bei der nächsten
mDNS-Änderung wieder an (Kontext 2) – dann gäbe es Duplikate zum neuen Prozess, und ist ein `raop_sink.…`-Name noch das
gemerkte Standardziel, springt der Standardausgang auf den Wiedergänger. „Verstecken“ geht in WirePlumber 0.4 nur per
Config-Regel, die selbst einen WirePlumber-Neustart braucht. Dulden kostet nur Zeit (neue Regeln wirken erst nach dem
nächsten Rechnerstart) und hat kein Risiko für Ton und Mikro.

### 4. WirePlumber-Zustand: **nicht anfassen**
- Kein Schreiben in `~/.local/state/wireplumber/*` (weder `uninstall` noch `restore` noch `install`). Ohne Stopp von
  WirePlumber sinnlos (Kontext 5), mit Stopp verboten.
- Tote Einträge werden nur **gemeldet** (Diagnose/`uninstall`-Probelauf, Kategorie `wireplumber`, Art `stale_state`,
  „harmlos“). `pwairplay.services.wpstate` bleibt als reiner Parser für diese Anzeige.
- Laufzeit-Schalter, die WirePlumber selbst speichert, sind erlaubt und genügen:
  - Standardziel: `wpctl set-default <id>` bzw. `pw-metadata -n default 0 default.configured.audio.sink
    '{ "name": "<node.name>" }' Spa:String:JSON` (dasselbe, was das Panel tut).
  - Gemerktes Programm-Ziel löschen (0a.6, „nur jetzt“): bei **laufendem** Stream `target.object = -1` in Metadata
    `default` (`restore-stream` entfernt dann `…:target`). Für beendete Programme bleibt der tote Eintrag (harmlos).
- Nebenbefund für 0a.8 (Startlautstärke): `restore-stream` merkt Lautstärken der Ausgänge über `media.name`
  („RAOP to Küche“), nicht über `node.name`. Der neue Prozess erbt also die alten 100–125 %. Vorschlag für ADR-0002
  Regel 1: `stream.props` mit `state.restore-props = false` **oder** eigenem `media.name`; Entscheidung bei S2-Planung.

### 5. Reparieren nach einem fremden Neustart: `pwairplay.control.recover`
Das Programm startet nie neu, aber PipeWire kann trotzdem neu starten (Update, Absturz, Julian von Hand). Danach
repariert `recover` die bekannten Folgen. Es ist der **einzige** Ort, an dem fremde Prozesse ein Signal bekommen.
```python
# pwairplay.control.recover  (Kern ohne gi; Signale nur über pwairplay.system.signals)
@dataclass(frozen=True, slots=True)
class AudioStack:                       # nur lesend: systemctl --user show -p MainPID,ExecMainStartTimestampMonotonic
    pipewire_pid: int | None; pulse_pid: int | None; wireplumber_pid: int | None
    started_mono_us: int | None         # Start von pipewire-pulse (Chrome/Electron hängen dort), sonst pipewire

@dataclass(frozen=True, slots=True)
class ProcIdentity:                     # Beweis gegen PID-Wiederverwendung
    pid: int; starttime_ticks: int      # /proc/<pid>/stat Feld 22
    exe: str                            # /proc/<pid>/exe, Suffix " (deleted)" abgeschnitten, deleted: bool extra
    deleted: bool; uid: int; ppid: int; parent_exe: str

@dataclass(frozen=True, slots=True)
class AudioHelper:
    ident: ProcIdentity
    app: str                            # Anzeige: Programmname aus parent_exe (chrome, claude-desktop, …)
    sandboxed: bool                     # Flatpak/Snap (exe beginnt mit /app/ oder /snap/, oder cgroup app-flatpak-*)

class HelperAction(StrEnum): RESTARTED="restarted"; WAITING="waiting_for_playback"; SKIPPED="skipped"; FAILED="failed"
class InputAction(StrEnum):  OK="ok"; RESET_OK="reset_ok"; RESET_FAILED="reset_failed"; SKIPPED="skipped"

@dataclass(frozen=True, slots=True)
class InputCard:
    card_name: str; profile: str; source_name: str      # nur Karten mit Eingang, device.bus = usb

@dataclass(frozen=True, slots=True)
class RecoverReport:
    stack: AudioStack
    helpers: tuple[tuple[AudioHelper, HelperAction, str | None], ...]
    inputs: tuple[tuple[InputCard, InputAction, float | None], ...]   # Peak nachher (0..1) oder None
    dry_run: bool

def audio_stack(ctx) -> Op[AudioStack]
def find_stale_audio_helpers(ctx, stack: AudioStack) -> Op[list[AudioHelper]]
def restart_audio_helper(ctx, helper: AudioHelper, *, wait_s: float = 5.0) -> Op[HelperAction]
def find_input_cards(ctx) -> Op[list[InputCard]]
def input_peak(ctx, source_name: str, *, seconds: float = 1.0) -> Op[float]   # parec --raw, eigenes Zeitlimit
def reset_input_card(ctx, card: InputCard) -> Op[InputAction]
def recover(ctx, *, dry_run: bool = True, helpers: bool = True, inputs: bool = True) -> Op[RecoverReport]
```
**Audio-Hilfsprozess = alles zugleich** (nie per Namensmuster, Konzept 7):
`/proc/<pid>/cmdline` als argv enthält genau `--type=utility` **und** `--utility-sub-type=audio.mojom.AudioService`;
gleiche UID; `starttime` **vor** `AudioStack.started_mono_us` (Umrechnung über `CLK_TCK` und Boot-Zeit); `exe` des
Prozesses = `exe` des Elternprozesses (Chromium/Electron startet Helfer aus demselben Binary; QtWebEngine: Elternteil
lädt `QtWebEngineProcess` → als bekannte Ausnahme über Pfad-Endung `/QtWebEngineProcess`); Elternprozess lebt.
`sandboxed` → nicht anfassen, nur melden (Store-Variante, Konzept 8).
**`restart_audio_helper`:** Identität **unmittelbar vorher neu lesen** und vergleichen (PID, starttime, exe, ppid);
dann `SIGTERM` an genau diese PID (`pwairplay.system.signals.terminate(ident)` vergleicht noch einmal), höchstens
`wait_s` warten. Danach: neuer Helfer mit demselben Elternprozess → `RESTARTED`; keiner → `WAITING` (Chromium startet
ihn erfahrungsgemäß bei der nächsten Wiedergabe; Test R1). Nie `SIGKILL`, nie den Elternprozess.
**Mikro:** `find_input_cards` aus pw-dump (Device mit `device.bus = usb` und mindestens einem `Audio/Source`-Node).
`input_peak` startet `parec --device=<source> --raw --format=s16le --channels=1` als **eigenes** Gio.Subprocess,
liest `seconds`, beendet nur dieses Objekt. Peak > 0 → `OK`, keine Änderung. Peak = 0 oder kein Datenstrom →
`pactl set-card-profile <karte> off`, 1 s, altes Profil zurück, erneut messen → `RESET_OK`/`RESET_FAILED`. Nie während
das Mikro von einem Programm aufgenommen wird **und** Pegel > 0 hat.
**Auslöser:**
- CLI: `airplayctl repair audio [--yes] [--json]` (ohne `--yes` Probelauf: zeigt, wen es träfe).
- Tray: „Kein Ton? Reparieren“ und automatisch, wenn der Monitor einen **neuen** pipewire-/pipewire-pulse-MainPID
  sieht (pw-dump-Monitor bricht ab und verbindet neu). Verhalten nach ADR-0003 `preferences.recover_after_audio_restart:
  auto | ask | "off"`, Vorschlag **`ask`** (Benachrichtigung mit Knopf), weil das Beenden fremder Prozesse eine
  Rückfrage verdient; Abschnitt 0 sagt „automatisch“ → offene Frage 2.

### 6. Durchsetzung im Code (P-3)
- **Laufzeit-Sperre** `pwairplay.system.command.guard_argv(argv)`, aufgerufen in `validate_argv` (also für
  `GioRunner` **und** `FakeRunner`). Neue Fehlerart `ForbiddenAudioAction(PwairplayError)`, `code =
  "forbidden_audio_action"`, Exit 1. Regel: Programmname (Basename, auch nach `env`) `systemctl` und irgendein Argument
  ist eine geschützte Unit (`pipewire`, `pipewire-pulse`, `wireplumber`, `pipewire-session-manager`, jeweils ohne
  Endung oder mit `.service`/`.socket`) **und** das Verb ist **nicht** in der Lesemenge {`show`, `status`, `is-active`,
  `is-enabled`, `is-failed`, `cat`, `list-units`, `list-dependencies`} → Sperre. Ebenso gesperrt: `systemctl … isolate`,
  `systemctl --user exit`, `kill`/`pkill`/`killall` als Programm, `pactl exit`, `pactl unload-module` (bis Test 14 einen
  Parkplatz per pactl beschließt; dann nur IDs aus dem eigenen Register), `pw-cli destroy`,
  `pw-cli quit`, `busctl`/`gdbus`/`dbus-send` mit `RestartUnit|StopUnit|KillUnit|TryRestartUnit|ReloadOrRestartUnit|
  ReloadOrTryRestartUnit|RestartUnitWithMode|EnqueueUnitJob`, `systemd-run` mit `systemctl` dahinter.
- **Signale** nur in `pwairplay.system.signals` (`terminate(ident)`); eigene Kindprozesse nur über ihr
  Gio.Subprocess-Objekt (`force_exit`/`send_signal`).
- **Statischer Test** `tests/test_no_audio_restart.py`:
  1. AST über `src/**/*.py`: Jede `Call`/`List`/`Tuple`, deren Zeichenketten (auch über Modulkonstanten aufgelöst, z. B.
     `AUDIO_UNITS`) ein Schreib-Verb **und** eine geschützte Unit enthalten → Fehler. Keine Ausnahmeliste.
  2. Text-Suche über `src/`, `data/`, `packaging/` (Unit-Vorlagen, Skripte): Regex
     `(restart|stop|kill|try-restart|reload-or-restart|condrestart|mask|disable)\b.{0,80}\b(pipewire|wireplumber)` und
     umgekehrt; Treffer nur in Kommentaren/Docstrings erlaubt, die mit `# erlaubt: ADR-0005` markiert sind.
  3. Die D-Bus-Methodennamen oben kommen außerhalb von `command.py` (Sperrliste) nicht vor.
  4. `os.kill`, `os.killpg`, `signal.pthread_kill`, `subprocess`, `os.system`, `os.exec*` nur in den erlaubten Modulen
     (`system/signals.py`; `subprocess` nirgends).
  5. Unit-Vorlagen: kein `Also=`, kein `PartOf=`/`Requisite=` auf geschützte Units; nur `BindsTo/After/WantedBy`.
  6. `guard_argv`-Tabelle: verbotene Varianten (`systemctl --user --no-block restart pipewire`, `/usr/bin/systemctl
     restart --user wireplumber.service`, `env LC_ALL=C systemctl stop pipewire-pulse.socket`, `systemctl --user
     disable pipewire.socket`, `busctl --user call … RestartUnit ss pipewire.service replace`) → `ForbiddenAudioAction`;
     erlaubte (`systemctl --user restart pipewire-airplay-gui-discover.service`, `systemctl --user show -p MainPID
     pipewire.service`, `systemctl --user stop raop-music-assistant.service`) → ok.
- **Review-Prüfpunkt** (code-reviewer.md Punkt 4): zusätzlich „keine Umgehung von `validate_argv` (kein eigener
  Subprocess-Start)“ und „kein Schreiben unter `~/.local/state/wireplumber/`“.

## Alternativen
- **`pw-cli destroy` auf das alte Modul:** unmöglich (`PW_MODULE_PERM_MASK = r|m`, Kontext 1). Verworfen.
- **Alte raop-sink-Nodes/Clients zerstören + Wächter, der Wiedergänger sofort wieder zerstört:** technisch erlaubt (`x`),
  aber Duplikate und springende Standardausgänge bis der Wächter greift; Eingriff in Objekte des Haupt-PipeWire
  im Dauerbetrieb. Verworfen; als Forschung Test N3 (optional, nur mit Julian).
- **WirePlumber-Regel zum Verstecken:** braucht WirePlumber-Neustart. Verworfen.
- **WirePlumber stoppen, Dateien ändern, starten** (S1-9): genau die Ursache der Ausfälle. Verworfen.
- **Default-Liste durch 16× `set-default` „wegschieben“:** schaltet den Ton 16-mal um. Verworfen.
- **Neustart nach Rückfrage im Produkt** (Wortlaut Abschnitt 0): nicht nötig, weil die Migration ohne auskommt;
  jeder vorhandene Codepfad wäre eine Gefahr bei Fehlbedienung. Zurückgestellt (offene Frage 1).

## Folgen
- `uninstall`/`restore` verlieren `--restart-pipewire`, das Schreiben der WirePlumber-Dateien und die Aktion
  `restart_audio`; JSON `schema_version` 2 (Feld `restart_pipewire` entfällt, Art `pending_restart` → `stale_state`
  bzw. `legacy_pending`). Alte Sicherungen mit WirePlumber-Dateien: diese Einträge werden beim Restore übersprungen
  (`keep`, Grund `wp_runtime_owned`).
- Nach `install` laufen bis zum nächsten Rechnerstart die alten Ausgänge; neue Regeln (Ausblenden, Umbenennen,
  Adressreparatur) wirken erst danach. Das muss im Tray sichtbar sein (Issue `legacy_pending`).
- Konzept 10, Test 2 („Haupt-PipeWire neu starten“) darf kein Teammitglied ausführen; er wird zu „nach Neustart des
  Rechners prüfen“ (N2).
- Neues Modul `control/recover.py`, `system/signals.py`, Fehlerart `ForbiddenAudioAction`, Config-Schlüssel
  `preferences.recover_after_audio_restart`, Issue-Codes `legacy_pending`, `audio_restart_detected`, `stale_state`.

## Live-Tests, die das bestätigen müssen
| # | Test | Bedingung |
|---|---|---|
| N1 | Discover-Dienst (bzw. heute `raop-music-assistant.service`) neu starten, während Chrome **hörbar** auf dem Laptop spielt, die Claude-App offen ist und `parec` vom ReSpeaker misst: PIDs von pipewire/pulse/wireplumber gleich, Chrome-sink-input-ID gleich, Peak durchgehend > 0 | Julian da, kein Meeting |
| N2 | Nach Neustart des **Rechners** (ersetzt Test 2): alte Datei umbenannt → kein Modul 29, unser Dienst läuft, keine Duplikate, Standardausgang sinnvoll | ergibt sich bei der Migration |
| N3 | optional: `pw-cli destroy <node>` auf einen alten raop-sink (nicht Modul): verschwindet er, kommt er wieder (wann)? | nur Julian, nichts spielt |
| N4 | `install` mit laufender Altlast: `may-start` sperrt, `legacy_pending` sichtbar, kein Ton bricht weg | nach P-2 |
| R1 | Nur wenn PipeWire **ohnehin** neu gestartet ist (Update/Absturz): `airplayctl repair audio` (Probelauf, dann `--yes`): findet nur Helfer mit Startzeit davor; Chrome/Claude spielen danach wieder; startet Chromium den Helfer selbst neu? | Julian entscheidet, nie absichtlich neu starten |
| R2 | ReSpeaker-Pegelprüfung ohne Neustart (nur `input_peak`, lesend) und, falls Peak = 0, Profil aus/an | Julian, kein Meeting |

## Offene Fragen an Julian
1. Abschnitt 0 erlaubt einen Neustart „nach ausdrücklicher Rückfrage“. Vorschlag hier: **gar keiner im Programm**,
   nur Befehl zum Kopieren. Einverstanden?
2. Reparatur nach fremdem PipeWire-Neustart: **automatisch** (Abschnitt 0) oder **Rückfrage per Benachrichtigung**
   (Vorschlag, weil fremde Prozesse beendet werden)?
3. Migration: bis zum nächsten **Rechnerstart** mit den alten Ausgängen leben (Linger ist an)? Oder Linger ausschalten,
   damit Abmelden reicht?

## Nachtrag S2-16 (Architekt/Backend, 2026-12-05): Ausblenden ohne Neustart, „belegt“ nur bei hörbarem Ton
**Kontext (live, Julian):** `hide` schrieb `settings.yaml`, aber `apply` brach immer mit `BusyStreaming` ab: Auf
„Onkyo | Music Assistant“ hielten die Claude-App und Chrome ihre Streams dauerhaft RUNNING (meist still). Die
ausgeblendeten Ziele (Onkyo direkt, Küche) hatten gar keinen Stream. Lesend geprüft: eigene Nodes `airplay.*` des
Suchdienstes haben `rwxm` (Client = MainPID der Unit), Chrome-Stream läuft unstumm (`Corked: no`).

**Entscheidung:**
1. **Ausblenden = Ausgänge gezielt zerstören, kein Neustart.** Für neu ausgeblendete IDs zerstört
   `services/hide_now.py` genau die Nodes `airplay.<id>` (`pw-cli destroy <node-id>`) – nur nach frischer Prüfung:
   Name, Audio/Sink, Client-PID == MainPID von `pipewire-airplay-gui-discover.service`, Rechte w+x (nur
   plausibel: `pw-dump` zeigt die Rechte des Lesers); danach neu gelesen, nur Weggefallenes gilt als entfernt
   (Nachkontrolle per `object.serial`, Restrisiko ID-Wiederverwendung: ADR-0006, Nachtrag S2-16). Eigener Grant `OwnNodeDestroyGrant` (eine Node-ID, nur Namen
   `airplay.*`, nur `pw-cli destroy|d`), erzeugt nur in `hide_now.py` (statischer Test). Das betrifft nur den
   eigenen Prozess; Haupt-PipeWire, pipewire-pulse, WirePlumber bleiben unberührt.
2. **Config trotzdem schreiben, Neustart nachholen.** Der laufende Suchdienst hat noch die alten Regeln; meldet sich
   ein ausgeblendetes Gerät per mDNS neu (Standby/zurück), legt raop-discover den Ausgang wieder an. Deshalb Marker
   `$XDG_RUNTIME_DIR/pipewire-airplay-gui/apply-pending`: `apply` startet dann neu (Busy-Prüfung wie unten),
   `status` zeigt „Config veraltet“. Ein automatisches `apply` im Tray gibt es noch nicht. **Vorschlag für den Tray:** `apply --yes` automatisch, sobald
   `hide_now.apply_pending()` und keine hörbare AirPlay-Wiedergabe (Konzept 0 „Adresswechsel“: selbst neu starten,
   wenn nichts spielt), außerdem einen wiedergekehrten ausgeblendeten Ausgang sofort erneut per hide_now entfernen.
   Die raop-sink-Modul-Leiche im eigenen Prozess bleibt bis zum Neustart (harmlos).
   Der Marker trägt die MainPID des Suchdienstes (`pid=<N>`) und gilt nur für genau diesen Prozess; ist der Dienst
   anders neu gestartet worden, hat er die neuen Regeln schon. **Verschiebung:** Steht schon ein Neustart aus,
   darf ein weiteres Ausblenden ihn erneut verschieben (der Prozess hat ohnehin die alten Regeln); so kann der
   Neustart bei häufigem Ausblenden länger ausbleiben – bis zum nächsten ruhigen `apply`.
   „Schon vorher aktuell“ wird ohne die IDs geprüft, die in der benutzten `discover.conf` noch eine eigene Regel
   haben; bereits ausgeblendete IDs erzwingen keinen Neustart.
   Ohne Abkürzung (normaler Neustart) bleibt es, wenn die Config schon vor dem Ausblenden veraltet war, sich das
   Drop-in ändert oder etwas eingeblendet wird.
3. **Busy nur auf betroffenen Ausgängen:** beim Ausblenden nur die zu entfernenden, beim Neustart (Einblenden,
   Adressänderung) alle eigenen Ausgänge – der Neustart trennt alle kurz; das sagt die Meldung.
4. **„Spielt“ = hörbar** (`services/busy.py`): Ausgang `running`, ein Stream darauf `running`, nicht `mute`,
   Lautstärke > 0 (corked = nicht running), **und** Spitzenpegel am Monitor ≥ **0,001 (≈ −60 dBFS)** in **0,3 s**
   (`timeout -s INT 0.3 parec -d <sink>.monitor --raw --format=s16le --channels=2 --rate=8000` in eine Datei unter
   `$XDG_RUNTIME_DIR`). Gemessen wird nur an bereits laufenden Ausgängen (weckt nichts, anders als Pegelanzeigen
   für alle Ausgänge, S2-7). Nicht messbar → belegt (sicherer Fehler). `guard_argv`: `parec` nur exakt in dieser
   Form (Positivliste, Datei unter `…/pipewire-airplay-gui/`), `pacat`/`parecord`/`pw-cat`/`pw-record` ganz
   gesperrt (ADR-0006, Nachtrag S2-16). Live-Messung 05.12. 23:33: Chrome
   auf Onkyo|MA lieferte 0,02–0,22 (Musik lief), stille Streams liefern 0.
5. **`uninstall`** nutzt weiter die alte, strengere Prüfung (running = belegt); bewusst nicht geändert.

**Alternativen:** Neustart trotz stiller Streams (bricht Claude/Chrome-Streams kurz, verschiebt sie) – verworfen;
nur `Corked`/`mute` werten – reicht nicht (Claude/Chrome laufen unstumm, aber still); WirePlumber-Regel zum
Verstecken – braucht WirePlumber-Neustart, verboten.

## Nachtrag 0.1.2 (Backend/Architekt, 2026-12-06): Reparatur-Knopf und Notfall-Neustart auf Anforderung
**Kontext:** Julian 06.12. (Eilauftrag): „Bitte so schnell wie möglich einen Pipewire-Restart-Knopf in die GUI
einbauen. Ist ja schrecklich.“ Anlass: ReSpeaker hing 08:13 bei 0 Samples **ohne** PipeWire-Neustart; behoben per
`pactl set-card-profile <karte> off` → altes Profil, danach Standardquelle setzen und laut schalten. Damit ist offene
Frage 1 beantwortet: **ein Neustart im Programm ist gewollt, aber nur per Klick mit Rückfrage**. Das ist eine bewusste
Ausnahme von Abschnitt 1 („auch kein Notfallknopf“), keine Aufweichung für andere Pfade.

**Entscheidung:**
1. **`airplayctl repair [--yes] [--json]`** (`services/repair.py`, **kein** Neustart; ersetzt das geplante
   `control/recover`/`repair audio` aus Abschnitt 5): ohne `--yes` Probelauf (misst lesend, zeigt den Plan; die GUI
   zeigt ihn als Rückfrage).
   - **Mikros:** jede `alsa_input.*`-Quelle (kein Monitor) parallel messen (`services/levels.py`): Mitschnitt bis
     5 s, Abbruch sobald ≥ 0,5 s Daten mit Pegel > 0 da sind. Live 06.12.: eine schlafende Quelle liefert erst nach
     bis zu ~3 s Daten; eine feste 0,5-s-Messung hielte jedes Mikro für tot. Urteil: keine Bytes nach 5 s =
     `no_samples`, ≥ 0,5 s nur exakt 0 = `zero` (Raumstille ist nie exakt 0), sonst `ok`; parec-Fehler/unklar =
     `unmeasured` → **nie** umschalten. Nur bei `no_samples`/`zero`: Profil merken, `off`, 1 s, Profil zurück, 2 s,
     vorherige Standardquelle setzen, Quelle laut, nachmessen (gleiche Regeln).
   - **Audio-Dienste:** Prozesse mit `--type=utility` **und** `--utility-sub-type=audio…` in `/proc/<pid>/cmdline`,
     `exe` = `/opt/google/chrome/chrome` (auch `chrome-beta`) bzw. `/usr/lib/claude-desktop/claude-desktop`
     (Suffix „ (deleted)“ nach Updates zählt), gleiche UID, Startzeit (`/proc/<pid>/stat` Feld 22) **vor** dem Start
     des zuletzt gestarteten Daemons aus pipewire und pipewire-pulse (MainPID lesend über `systemctl --user show`;
     Chrome/Electron hängen an pipewire-pulse). `SIGTERM` nur über `system/signals.terminate`, das die Identität
     unmittelbar vorher neu liest und vergleicht; nach 2 s prüfen. Nie Namensmuster, nie `SIGKILL`.
   - Neue Grants (nur in `services/repair.py` erzeugt, statischer Test): **`MicLevelGrant(source, path)`** – nur
     `parec -d <genau diese alsa_input-Quelle> --raw --format=s16le --channels=1 --rate=16000 --latency-msec=50
     <genau die eigene Datei …/pipewire-airplay-gui/mic-<n>-<pid>.raw>`; **`CardProfileGrant(card, {off, profil})`** –
     nur `pactl set-card-profile <genau diese Karte> off|<profil>`. `pactl set-card-profile` ist ohne Grant gesperrt.
2. **`airplayctl restart-pipewire --yes [--json]`** (`control/emergency.py`, einziger Pfad): ohne `--yes` nur Warnung
   + Plan, Exit 1. Mit `--yes`: MainPIDs notieren, **ein** Aufruf `systemctl --user restart pipewire.service
   pipewire-pulse.service wireplumber.service` mit `AudioRestartPermit` (nur dort erzeugbar; Permit erlaubt jetzt 1–3
   **verschiedene** dieser drei Units, weiter nur `start|restart|try-restart`, nur `--user`, ohne `--job-mode`),
   warten bis alle drei `active` sind und `pactl info` antwortet (≤ 15 s), dann automatisch `repair --yes`.
   Der Runner nimmt den Permit als `grant=`; `validate_argv` reicht ihn als Permit an `guard_argv` weiter.
   Wortlaut des Befehls und der Warnung stehen nur in `emergency.py` (Textsuche des statischen Tests schließt nur
   diese Datei aus).
3. **Wer darf aufrufen:** nur die CLI (`cli/__init__.py` → `emergency.cmd`); die GUI startet `airplayctl
   restart-pipewire --yes` nach ihrer Warn-Rückfrage als Prozess. Tray-Automatik, `apply`, `install`, `uninstall`,
   `ensure`, `repair` rufen ihn nie auf (statischer Test `tests/test_repair_backend.py`).
4. **busy.py** (Nachtrag S2-16, Punkt 4) übernimmt dieselbe Messlogik: bis 3 s auf Daten warten, Abbruch bei
   Pegel ≥ Schwelle, weniger als 0,3 s Daten = nicht messbar = belegt (sonst hielte eine falsche Null laufende Musik
   für still, und Ausblenden unterbräche sie). Kostet bei stillen Streams bis zu 3 s, alle Ausgänge parallel.

**Folgen:** Live-Test R1/R2 werden mit dem Knopf möglich (Julian entscheidet). Offen: automatische
Reparatur-Benachrichtigung nach fremdem Neustart (Abschnitt 5, Rückfrage) – Sache des Trays.


**Nachbesserung nach Review (a7a81ad):** Profil-Rücksetzen steht in `finally`, SIGINT/SIGTERM werden im 1–2-s-Fenster
zurückgestellt und danach zugestellt; scheitert das Zurücksetzen zweimal, nennt die Meldung den Befehl zum Kopieren
(`pactl set-card-profile <karte> <profil>`). Hat die Karte auch einen Ausgang, sagt der Plan „Ton auf <Karte> setzt
kurz aus“. Ein Audio-Dienst wird nur beendet, wenn seine PID im aktuellen pw-dump **nicht** als Client auftaucht
(`application.process.id`/`pipewire.sec.pid`; vor dem Signal erneut geprüft) – sonst träfe es bei Socket-Aktivierung
einen funktionierenden Helfer, der Millisekunden vor pipewire-pulse startete. Ohne lesbares pw-dump wird nichts
beendet. Signal live über pidfd (`os.pidfd_open` → Identität erneut prüfen → `signal.pidfd_send_signal`).
Liegengebliebene eigene `mic-*.raw`/`level-*.raw` (Prozess tot) werden beim Start gelöscht.
Wieder-Einschalten nach uninstall nur nach **frischer Installation**: postinst schreibt bei `configure` ohne alte
Version `/var/lib/pipewire-airplay-gui/installed-at`, postrm entfernt den Ordner bei `purge`; `ensure` vergleicht
mit dieser Datei (fehlt sie oder ist sie älter als die Markierung → gleiche Installation, `masked_by_uninstall`).

## Nachtrag S3-1 (06.12.2026): Suchdienst nie beiläufig neu starten, Routing retten, TEARDOWN

**Anlass:** Ein automatisches `ensure --refresh` (R-10, neues Gerät = AirCast-Brücke „…+“ auf `…-aircast.local`)
startete den eigenen Suchdienst neu, während der Standardausgang ein eigener AirPlay-Ausgang war und Chrome
(pausiert) darauf lag. `services.busy` zählt nur hörbaren Ton, deshalb lief der Neustart; Chrome fiel auf Bluetooth,
Standard und Stream kamen nie zurück. Danach hing der Receiver (raop-sink 1.0.5 schickt beim Beenden kein TEARDOWN).

1. **Automatik strenger (`apply(auto=True)`, nur aus `ensure --refresh`):** belegt ist AirPlay schon, wenn
   **irgendein** Stream (auch pausiert/stumm/0 %) mit einem Ausgang des Suchdienst-Prozesses verbunden ist (Link oder
   gemerktes Ziel in Metadaten `default`) oder der Standardausgang einer davon ist (`services.routing.in_use`; pw-dump
   nicht lesbar = belegt). Dann: Config schreiben, Neustart über `apply-pending` merken, `deferred_reason =
   airplay_in_use`. Ein späteres `ensure --refresh` in Ruhe holt ihn nach. Manuelles apply bleibt bei S2-16 (hörbar,
   `--force`).
2. **Routing über jeden Neustart** (auch `--force`, auch Rückfall): vorher Standardausgang und Streams (`object.serial`
   → `node.name` des Ausgangs) merken, danach bei gleichem `node.name` `wpctl set-default` bzw. `pactl
   move-sink-input` und nachkontrollieren; fehlt der Ausgang: melden, nichts raten. Dass WirePlumber das Ziel per
   `move-sink-input` merkt (ADR-0004), ist hier gewollt: es ist das Ziel von vorher.
3. **TEARDOWN vor dem Neustart:** jeder eigene `airplay.*`-Ausgang, der nicht `suspended` ist, wird mit
   `pactl suspend-sink <name> 1` suspendiert (≤ 0,5 s Wartezeit). `suspend-sink` bleibt in `guard_argv` gesperrt;
   erlaubt ist es nur mit dem neuen, engen `OwnSinkSuspendGrant` (genau dieser Name, Muster `airplay.<id>`, nur
   Wert `1`, erzeugt nur in `services/routing.py` nach frischer Prüfung Client-PID == MainPID; statischer Test).
   Suspendieren hält kein Gerät und keinen Dienst an, es beendet nur die RAOP-Sitzung des eigenen Ausgangs; das
   nächste Abspielen baut sie neu auf. Fehler sind Warnungen. `routing.reconnect_output` nutzt dasselbe für einen
   späteren „Neu verbinden“-Knopf.
4. **Brücken-Duplikate:** Ziel mit `aircast` im Rechnernamen oder `+` am Namensende **und** einem Original gleichen
   Namens (gefunden oder in `state.json`) wird beim ersten Sehen in `settings.yaml` (`rules.hide_ids`) ausgeblendet
   (★ aus, normal wieder einschaltbar) und löst bei `auto` keinen Neustart aus (`deferred_reason = bridge_only`,
   Marker `auto bridge_only`, den nur ein manuelles apply oder eine echte Änderung einlöst). Eine Brücke ohne
   Original ist der einzige Weg zu ihrem Gerät und bleibt ein normales Ziel.
5. **Nach Review:** Ob ein Stream zu uns gehört, entscheidet der **Link**. Gemerkte Ziele in den Metadaten
   zählen nur bei Streams ganz ohne Link und nur über `object.serial` oder `node.name`, nie über die nackte ID,
   weil IDs neu vergeben werden. Unter der Sperre werden MainPID und (bei `auto`) die Belegung frisch geprüft:
   Bei geänderter PID schiebt `auto` auf, manuell bricht apply ab. Liegt die MainPID nicht im Graphen, gilt
   AirPlay als belegt. Der Suspend-Block hat eine Gesamtfrist von 2 s. Ausgänge der Auffangregel werden über
   die neuen Regeln auf `airplay.<id>` abgebildet; Namen, die nicht wieder entstehen, melden `sink_not_expected`
   sofort, statt auf sie zu warten.

## Nachtrag S3-6 (13.12.2026): Zombie-Sinks erkennen und neu verbinden (S3-2, S3-11)

**Anlass (live 13.12.):** raop-sink (PipeWire 1.0.5) merkt nicht, wenn das Gerät die RTSP-Verbindung verliert
(ohne Strom, Standby, TCP-RST vom Gerät). Der Ausgang bleibt RUNNING/IDLE, Streams laufen hinein, zu Ziel-IP:Port
besteht keine TCP-Verbindung mehr und es gibt keinen neuen Versuch; im Journal des Suchdienstes steht jede Sekunde
„error sending control packet: -9“. `pactl suspend-sink <name> 1` behebt es (TEARDOWN, beim nächsten Abspielen
ANNOUNCE/SETUP/RECORD neu).

1. **Erkennung nur lesend, ohne neue externe Befehle** (`services/linkstate.py`): ESTABLISHED-Verbindungen aus
   `/proc/<MainPID>/net/tcp` und `tcp6`, gefiltert auf die Socket-Inodes aus `/proc/<MainPID>/fd` (sonst zählten
   Sockets des Haupt-PipeWire oder eines alten Zusatzdienstes im selben Netz-Namensraum mit). Ziel je Ausgang:
   `airplay.<id>` → IP aus der Regel der Config, mit der der Prozess läuft (`-c <pfad>` aus `/proc/<MainPID>/cmdline`,
   `node.name` → `raop.ip`), bei `status` ergänzt um die Adressen des Ziels; Port aus dem Statusbericht (mDNS) bzw.
   `state.json`. `raop_sink.<rechner>.<ip>.<port>` trägt beides im Namen. Der Port entscheidet mit: Direkt- und
   Music-Assistant-Ziel desselben Geräts haben dieselbe IP. Ergebnis `connected` | `not_connected` | `unknown`
   (`/proc` nicht lesbar, IP/Port unbekannt, fremder Ausgang). Der Journal-Hinweis „-9“ wird nicht benutzt, er ist
   nicht ausgangsgenau.
2. **Zombie** = Sink `running` und `not_connected`. Die Gnadenfrist (Neuaufbau beim Onkyo bis 9 s bis RECORD)
   entscheidet der Tray, nicht das Backend.
3. **`airplayctl status`:** je Ausgang Feld `link` (ohne Erhöhung von `schema_version`); Text bei RUNNING +
   `not_connected`: „Gerät nicht verbunden – airplayctl reconnect <id>“.
4. **`airplayctl reconnect <id|airplay.<id>> [--json]`:** nur eigener `airplay.*`-Ausgang des laufenden Suchdienstes
   (Client-PID == MainPID), dann `routing.reconnect_output` (bestehender enger Suspend-Grant, wird weiter nur in
   `routing.py` erzeugt). Lief der Sink, wird bis 12 s auf `connected` gewartet; sonst „verbindet beim nächsten
   Abspielen“. Keine Rückfrage: das unterbricht nur diesen einen Ausgang kurz, kein Dienst wird neu gestartet.
   JSON `{ok, target, sink, before:{state,link}, after:{state,link}, waited_s, error, code, note}`; Exit 0 bei
   Erfolg, 4 Suchdienst läuft nicht, sonst 1.
5. Automatisches Neu-Verbinden (gedrosselt) und der Knopf im Tray sind Sache der GUI (S3-11 Teil 2).
6. **Nach Review (B1):** Die Automatik ruft `airplayctl reconnect <airplay.id> --if-zombie`. Suspendiert wird nur,
   wenn die frische Prüfung `running` + `not_connected` ergibt, sonst `ok=true`, `code="not_zombie"`, kein Eingriff.
   „Nicht verbunden“ heißt: zur Ziel-IP besteht auf **keinem** Port eine Verbindung des Suchdienstes, die nicht
   einem anderen eigenen Ausgang mit derselben IP gehört. Ein veralteter Port macht also keinen Zombie, der Port
   trennt nur Ausgänge mit gleicher IP. Steht `apply_pending` an, ist `link` immer `unknown`. Das /proc-Lesen ist
   gegen PID-Wiederverwendung gesichert (Startzeit vorher = nachher). `raop_sink.*` →
   `code="not_supported_fallback"`, ungültige Namen (nicht `airplay.[a-z0-9][a-z0-9-]{0,47}`) → `invalid`.
