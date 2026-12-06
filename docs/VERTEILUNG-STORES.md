# Verteilung: Stores und Paketquellen

Stand 2026-12-06 · Recherche für den Product Owner · Grundlage: `KONZEPT-GUI.md` 6 und 8, `packaging/README.md`,
ADR-0002 (Discover-Prozess), ADR-0004 (Tray), ADR-0005 (nie PipeWire-Neustart).
Aussagen mit Link sind belegt. **ungeprüft** heißt: plausibel, aber nicht nachgelesen oder nicht getestet.

## Kurzfassung

| # | Kanal | Für | Passt die Architektur? | Aufwand | Empfehlung |
|---|---|---|---|---|---|
| 1 | GitHub-Releases (.deb, .whl) | alle, sofort | ja, unverändert | S | **0.1** |
| 2 | Launchpad-PPA | Ubuntu, Mint | ja, unverändert | M | **0.2** |
| 3 | AUR | Arch, Manjaro | ja, unverändert | S | **0.2** |
| 4 | COPR / OBS | Fedora / openSUSE (+ viele) | ja, unverändert | M / L | COPR nach 0.2, OBS optional |
| 5 | Flathub | alle mit Flatpak, in Mint ab Werk | nur Store-Variante, deutliche Codeänderungen, Ablehnungsrisiko | L | nach 0.2, vorher Machbarkeitstest |
| 6 | Snap Store | Ubuntu | strikt: nur Store-Variante, manuelle Interface-Verbindungen; classic: praktisch chancenlos | L | zurückstellen |
| 7 | Cinnamon Spices | Cinnamon | nur als Zusatz-Applet, das `airplayctl --json` aufruft | M | später, optional |
| 8 | Debian/Ubuntu offiziell | alle Debian-Abkömmlinge | ja | L (Wartezeit) | langfristig, nach 1.0 |
| 9 | PyPI (pipx) | alle übrigen | ja; Name frei | S | **0.1** (zusammen mit 1) |

Gemeinsame Voraussetzung für alles: eine getaggte Version (`v0.1.0`), `pyproject.toml` ohne `.dev0`, gültige
AppStream-Datei mit Screenshots. Die Paketdateien unter `packaging/share/` gibt es schon
(`io.github.dajuly20.PipewireAirplayGui.metainfo.xml`, `.desktop`, Autostart, Dienst), `packaging/debian/` entsteht
gerade; die metainfo hat noch **keine Screenshots** (Flathub-Pflicht, für andere Kanäle Kür).

---

## 1. GitHub-Releases (Basis)

| | |
|---|---|
| Nötig | Git-Tag, Release auf GitHub, Assets: `.deb` (aus `packaging/debian/build.sh`), Wheel + sdist, `SHA256SUMS`. Konto hat Julian. |
| Review | keins |
| Architektur | unverändert (systemd-Benutzerdienst, Dateien nach `packaging/README.md`) |
| Aufwand | S; mit GitHub-Action (Build bei Tag, Upload) einmalig M |
| Grenzen | Keine automatischen Updates; Nutzer installieren mit `sudo apt install ./pipewire-airplay-gui_0.1.0_all.deb` (zieht Abhängigkeiten). Erscheint nicht in der Anwendungsverwaltung. |

Das sdist-Tarball des Releases ist zugleich die Quelle für PPA, AUR, COPR und Flathub (alle wollen eine feste
Quell-URL mit Prüfsumme).

## 2. Launchpad-PPA (Ubuntu, Mint)

| | |
|---|---|
| Konto | Launchpad-Konto (Ubuntu-SSO), **OpenPGP-Schlüssel** in Launchpad hinterlegt (Bestätigung per verschlüsselter Mail), PPA im Web anlegen, z. B. `ppa:dajuly20/pipewire-airplay-gui`. Das frühere Unterschreiben des Ubuntu Code of Conduct ist für PPAs **nicht mehr nötig** ([LP #673015](https://bugs.launchpad.net/launchpad/+bug/673015), Fix Released). |
| Dateien | Quellpaket: `.dsc`, `.changes` (signiert), Tarball; erzeugt mit `debuild -S -sa` (bzw. `dpkg-buildpackage -S`), hochgeladen mit `dput ppa:dajuly20/pipewire-airplay-gui ../pipewire-airplay-gui_<ver>_source.changes`. Launchpad baut die Binärpakete selbst (nur Quell-Uploads). |
| Serien | **noble** (24.04) – Mint 22.x basiert darauf; optional jammy (22.04, Mint 21: Python 3.10, PipeWire 0.3.48 – RAOP-Discover dort **ungeprüft**) und die aktuelle Ubuntu-Zwischenversion. Je Serie eigene Versionsnummer, z. B. `0.1.0-1~noble1`, `0.1.0-1~jammy1`. |
| Review | keins; Bauzeit Minuten bis ca. 1 h (**ungeprüft**, je nach Bauwarteschlange) |
| Architektur | unverändert. `Architecture: all`, Abhängigkeiten aus `packaging/debian/control` passen zu noble (am Laptop geprüft). |
| Aufwand | M (einmalig Schlüssel + Quellpaket-Workflow, danach je Release wenige Befehle) |

**Codeänderungen/Paketierung:**
- `debian/` muss im Quellpaket an der Wurzel liegen (heute unter `packaging/debian/`; `build.sh` muss das beim
  Quellpaket genauso tun wie beim Binärpaket).
- `debian/source/format` ist `3.0 (native)`. Für PPA geht das, aber dann braucht jede Serie eine eigene
  Upstream-Version. Besser **`3.0 (quilt)`** mit `pipewire-airplay-gui_0.1.0.orig.tar.gz` aus dem GitHub-Release;
  das braucht Debian später ohnehin (Kanal 8).

**AppStream / Mint-Anwendungsverwaltung:**
- Launchpad erzeugt für PPAs **keine** AppStream-Daten (DEP-11) – offener Fehler
  [LP #1574948](https://bugs.launchpad.net/bugs/1574948). GNOME Software / Ubuntu App Center zeigen PPA-Programme
  deshalb nicht als „App“ ([LP #1881894](https://bugs.launchpad.net/snap-store-desktop/+bug/1881894)).
  Umweg wie bei elementary: AppStream-Daten selbst erzeugen und als eigenes Paket ins PPA laden – Aufwand L, lohnt
  erst später.
- **Mint-Anwendungsverwaltung (mintinstall) ist anders:** Sie listet **alle** APT-Pakete aus dem apt-Cache (also auch
  aus PPAs), gefiltert nur nach Namensmustern (`lib*`, `-dev`, `-data` …); AppStream benutzt sie nur für Flatpak.
  Belegt im installierten Code auf dem Laptop (Mint 22.3):
  `/usr/lib/python3/dist-packages/mintcommon/installer/_apt.py`, `process_full_apt_cache`. Nach `add-apt-repository`
  ist `pipewire-airplay-gui` also in der Anwendungsverwaltung **such- und installierbar**, aber mit Paketbeschreibung
  statt Screenshots/Symbol (Darstellung im Detail **ungeprüft**, Live-Test nach erstem Upload).

## 3. AUR (Arch, Manjaro, EndeavourOS)

| | |
|---|---|
| Konto | AUR-Konto auf aur.archlinux.org + **SSH-Schlüssel** im Profil ([AUR submission guidelines](https://wiki.archlinux.org/title/AUR_submission_guidelines)) |
| Dateien | `PKGBUILD` + `.SRCINFO` (`makepkg --printsrcinfo > .SRCINFO`), Push per `git push ssh://aur@aur.archlinux.org/pipewire-airplay-gui.git` |
| Review | keins vorab; Pakete können auf Antrag gelöscht werden (Duplikat, kaputt, Lizenz) |
| Name | `pipewire-airplay-gui` ist frei (AUR-RPC `info` am 2026-12-06: `resultcount: 0`). Eine `-git`-Variante zusätzlich ist üblich. |
| Architektur | unverändert; `arch=('any')`, `depends=(python python-gobject python-yaml gtk3 pipewire libpulse avahi libayatana-appindicator wireplumber)` – Paketnamen **ungeprüft** (Konzept 6, Arch-Spalte), im `archlinux`-Container prüfen. Bau mit `python-build`/`python-installer`. |
| Aufwand | S |

## 4. COPR (Fedora) und OBS (openSUSE)

| | COPR | OBS (build.opensuse.org) |
|---|---|---|
| Konto | Fedora-Konto (FAS), Anmeldung auf copr.fedorainfracloud.org | openSUSE-Konto |
| Dateien | `.spec` (`%pyproject_*`-Makros); Build aus SRPM, aus Git (SCM, mit GitHub-Webhook bei Tag) oder direkt aus PyPI | `.spec` und/oder `debian/`; ein Projekt baut für openSUSE, Fedora, Debian, Ubuntu |
| Review | keins | keins |
| AppStream | Projekt-Einstellung „Generate AppStream metadata“ muss **eingeschaltet** sein, sonst sieht GNOME Software das Programm nicht ([Fedora Discussion](https://discussion.fedoraproject.org/t/copr-repo-not-generating-appstream-metadata/199623), [fedora-workstation #249](https://pagure.io/fedora-workstation/issue/249)) | **ungeprüft** |
| Architektur | unverändert (Dienst nach `/usr/lib/systemd/user/`, `noarch`) | unverändert |
| Aufwand | M | L (Einrichtung), danach ein Ort für viele Distributionen |

Abhängigkeitsnamen für Fedora/openSUSE sind laut Konzept 6 **ungeprüft** → vor dem ersten Build im Container belegen.
Empfehlung: COPR nach 0.2; OBS nur, wenn PPA + COPR zu viel Pflege werden.

## 5. Flathub

### Anforderungen (belegt)
| Punkt | Quelle |
|---|---|
| App-ID `io.github.dajuly20.PipewireAirplayGui` ist zulässig (Präfix `io.github.` für GitHub-Projekte), muss exakt der metainfo-ID entsprechen; noch nicht vergeben (Flathub-API 404) | [Requirements](https://docs.flathub.org/docs/for-app-authors/requirements) |
| Verifizierung „io.github.“: Anmeldung auf flathub.org mit dem GitHub-Konto, das Eigentümer des Repos ist | [Verification](https://docs.flathub.org/docs/for-app-authors/verification) |
| metainfo muss die Validierung bestehen (Screenshots, Release-Einträge, OARS/Content-Rating, Lizenz) | [Requirements](https://docs.flathub.org/docs/for-app-authors/requirements), [MetaInfo guidelines](https://docs.flathub.org/docs/for-app-authors/metainfo-guidelines) |
| Bau komplett aus Quellen, **ohne Netz beim Bau** (Python-Abhängigkeiten wie PyYAML als eigene Module mit Prüfsumme) | [Requirements](https://docs.flathub.org/docs/for-app-authors/requirements) |
| Statische Rechte „absolut minimal“; gibt es ein Portal, ist es **Pflicht** | [Requirements](https://docs.flathub.org/docs/for-app-authors/requirements) |
| Einreichung als PR gegen Branch `new-pr` von `flathub/flathub`; Rechte im PR begründen; Reviewer sind Ehrenamtliche, Dauer schwankt; danach Einladung ins eigene Repo `flathub/io.github.dajuly20.PipewireAirplayGui`, innerhalb einer Woche annehmen | [Submission](https://docs.flathub.org/docs/for-app-authors/submission) |
| **Ausschlussgründe**, die uns betreffen können: „Tray-only applications“, „System utilities which are generally used on host“, „Host-dependent applications … exceptions case by case“ | [Requirements – Impermissible submissions](https://docs.flathub.org/docs/for-app-authors/requirements) |

Einordnung: Wir haben ein Fenster (nicht tray-only). PipeWire-Werkzeuge mit Fenster sind auf Flathub üblich
(z. B. Helvum mit `--filesystem=xdg-run/pipewire-0`,
[Manifest](https://github.com/flathub/org.pipewire.Helvum/blob/master/org.pipewire.Helvum.json)). Das Risiko liegt bei
„host-dependent“ (Avahi-Daemon, PipeWire mit RAOP-tauglicher Gegenseite) – im PR offen ansprechen.

### Rechte (finish-args) der Store-Variante
| Recht | Wofür | Bewertung |
|---|---|---|
| `--filesystem=xdg-run/pipewire-0` | Discover-Kindprozess und `pw-dump`/`pw-cli` als Client des Haupt-PipeWire | üblich (Helvum) |
| `--share=network` | RAOP-Ton (TCP/UDP) an die Lautsprecher, Adressprüfung | nötig, begründbar |
| `--system-talk-name=org.freedesktop.Avahi` | raop-discover (libavahi-client) und unser `system/avahi.py` über D-Bus | einzelner Name, kein Wildcard → nach Linter zulässig ([Linter](https://docs.flathub.org/docs/for-app-authors/linter)); Moderator-Entscheid **ungeprüft** |
| `--talk-name=org.mpris.MediaPlayer2.*` | Play/Pause fremder Player | Linter hat dafür keine eigene Regel; Wildcard muss begründet werden, Annahme **ungeprüft**. Rückfall: Funktion in der Store-Variante weglassen. |
| `--talk-name=org.kde.StatusNotifierWatcher` | Tray Variante B (AppIndicator), auf Cinnamon über `xapp-sn-watcher` sichtbar | verbreitet, **ungeprüft** auf Flathub-Haltung |
| `--system-talk-name=org.freedesktop.login1` | Aufwachen nach Standby (ADR-0002) | optional; ohne: Neuaufbau über `network-changed` |
| `--socket=wayland`, `--socket=fallback-x11`, `--share=ipc` | Fenster | Standard |
| **nicht**: `--filesystem=xdg-config/...`, `--talk-name=org.freedesktop.Flatpak`, `--socket=session-bus` | | Session-/System-Bus komplett: nie gewährt; xdg-config: nur mit Ausnahme ([Linter](https://docs.flathub.org/docs/for-app-authors/linter)) |

### Was in der Sandbox nicht geht
| Heute | In Flatpak | Ersatz |
|---|---|---|
| systemd-Benutzerdienst `pipewire-airplay-gui-discover.service`, `systemctl --user`, `systemd-run --user` | nicht erreichbar | **Kindprozess** (ADR-0002 b, `discovery.backend: child`) – ist im Config-Schema vorgesehen, aber **noch nicht implementiert** |
| `pipewire`-Programm + `libpipewire-module-raop-discover.so` vom Host | **nicht in der Freedesktop-Laufzeit**: das Element schließt den Teil „daemon“ aus, zu dem `bin/pipewire*` und das raop-discover-Modul gehören ([pipewire.bst](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/master/elements/components/pipewire.bst), [pipewire-base.bst](https://gitlab.com/freedesktop-sdk/freedesktop-sdk/-/blob/master/elements/components/_private/pipewire-base.bst)) | PipeWire im Manifest **selbst bauen** (meson, nur benötigte Module: raop-discover, raop-sink, protocol-native, client-node, adapter; mit avahi + openssl). Versionsabstand zum Host-PipeWire 1.0.5: Protokoll ist abwärtskompatibel, praktisch **ungeprüft** |
| `wpctl` (WirePlumber) | nicht in der Laufzeit (`session-managers=[]`) | Standardausgang über `pw-metadata` setzen; Lautstärke über `pw-cli`/libpulse – Codeänderung in `control/audio.py` |
| `pactl` | **ungeprüft**, ob in der Laufzeit | mitbauen (pulseaudio-utils) oder durch `pw-cli`/`pw-dump` ersetzen |
| `busctl` (MPRIS) | nicht in der Sandbox | Gio.DBus statt `busctl` (ADR-0001 empfiehlt Gio ohnehin) |
| `pkexec`-Paketinstallation, Altlast-Entfernung, `~/.config/pipewire` schreiben, `pw-cli destroy` fremder Module (uninstall) | verboten bzw. sinnlos | in der Store-Variante ausblenden, Befehl zum Kopieren zeigen (Konzept 8) |
| Reparieren fremder Apps (ADR-0005, Signale an fremde PIDs) | kein Zugriff auf Host-Prozesse | nur Hinweis (ist in Konzept 8 so geplant) |
| Tray Variante A (XApp.StatusIcon) | XApp-Typelib nicht in der Laufzeit, D-Bus-Namen **ungeprüft** | in Flatpak Variante B erzwingen (`PIPEWIRE_AIRPLAY_GUI_TRAY=b`) |
| Autostart über `~/.config/autostart/*.desktop` | nicht schreibbar | **Background-Portal** `RequestBackground(autostart=true)` ([Portal-Doku](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html)); auf Cinnamon wird das über xdg-desktop-portal-xapp umgesetzt (**ungeprüft**) |

**`flatpak-spawn --host`** (Talk-Name `org.freedesktop.Flatpak`): technisch würde es den systemd-Dienst und alle
Host-Werkzeuge erreichbar machen. Der Linter gibt nur eine **Warnung** (`finish-args-flatpak-spawn-access`) und
verweist auf die Aufnahmeregeln ([Linter](https://docs.flathub.org/docs/for-app-authors/linter)); die Aufnahmeregeln
schließen „host-dependent applications“ aber grundsätzlich aus. Eine App, deren Kern nur über `flatpak-spawn --host`
läuft, ist faktisch ein Host-Programm im Flatpak-Mantel → **hohes Ablehnungsrisiko, nicht empfohlen**. (Kein
ausdrückliches Verbot gefunden – Einschätzung.)

**Aufwand:** L. Kindprozess-Backend + Waisenschutz (ADR-0002 b), `wpctl`/`busctl`-Ersatz, PipeWire-Modul im Manifest,
Background-Portal, Store-Erkennung in der Oberfläche, Screenshots. Erst ein **Machbarkeitstest** (lokal
`flatpak-builder`, Test 7 aus ADR-0002): erscheinen die Ausgänge, wenn ein in der Sandbox gebauter `pipewire -c …`
sich mit dem Host-PipeWire 1.0.5 verbindet?

## 6. Snap Store

| | |
|---|---|
| Konto | Ubuntu-SSO + Snapcraft-Entwicklerkonto, Name registrieren (`snapcraft register pipewire-airplay-gui`; Name am 2026-12-06 frei, snapcraft.io 404) |
| Dateien | `snapcraft.yaml` (core24, PipeWire per `stage-packages` aus noble mitliefern), Build lokal oder über Launchpad-Build-Dienst |
| Review | strikt: automatischer Review; Interfaces ohne Auto-Connect brauchen einen Antrag im Forum (Kategorie *store-requests*) oder der Nutzer verbindet selbst mit `snap connect` |

**Strikt (strict) – Interfaces** (Belege aus dem snapd-Quelltext, `interfaces/builtin/*.go`):
| Interface | Wofür | Auto-Connect |
|---|---|---|
| `pipewire` | Zugriff auf `/run/user/<uid>/pipewire-0` ([pipewire.go](https://github.com/canonical/snapd/blob/master/interfaces/builtin/pipewire.go)) | **nein** (`deny-auto-connection: true`) |
| `audio-playback` | Ton über pulse/pipewire-pulse ([audio_playback.go](https://github.com/canonical/snapd/blob/master/interfaces/builtin/audio_playback.go)) | ja |
| `avahi-observe` | mDNS-Suche über Avahi ([avahi_observe.go](https://github.com/canonical/snapd/blob/master/interfaces/builtin/avahi_observe.go)) | **nein** |
| `network-observe` | Routen/Adressen prüfen ([network_observe.go](https://github.com/canonical/snapd/blob/master/interfaces/builtin/network_observe.go)) | **nein** |
| `network` | RAOP-Ton | ja |
| `desktop` | Fenster; enthält Registrierung als StatusNotifierItem ([desktop.go](https://github.com/canonical/snapd/blob/master/interfaces/builtin/desktop.go)) | ja |
| `mpris` | nur **eigener** Player („allows operating as an MPRIS player“, [mpris.go](https://github.com/canonical/snapd/blob/master/interfaces/builtin/mpris.go)) – Fernsteuern fremder, nicht als Snap installierter Player geht damit nicht | – |

Gleiche Einschränkungen wie Flatpak (kein systemd-User-Dienst von außen, keine fremden Prozesse, kein `pkexec`),
plus: ohne genehmigtes Auto-Connect funktioniert das Programm nach `snap install` nicht, bis der Nutzer drei
Interfaces von Hand verbindet.

**Classic:** Antrag im Forum, Prüfung durch Security-Team/Architekten, Beginn der Prüfung laut Forum binnen ca.
zwei Wochen. Unterstützte Kategorien sind Compiler, Debugger, IDEs, Shells usw.; ausdrücklich **nicht** unterstützt
u. a. „dependent software available only on the host“, Zugriff auf Dotfiles in `$HOME`, „direct use of sudo or
pkexec“ ([Process for reviewing classic confinement snaps](https://forum.snapcraft.io/t/process-for-reviewing-classic-confinement-snaps/1460)).
Unser Programm trifft drei Ausschlussgründe → **classic praktisch chancenlos**.

Mint blockiert snapd ab Werk (`/etc/apt/preferences.d/nosnap.pref`, Konzept 8). Nutzen für die Zielgruppe gering.
**Aufwand:** L (Store-Variante wie Flatpak + Interface-Anträge). **Empfehlung:** zurückstellen, frühestens nach
Flathub, nur wenn Ubuntu-Nutzer danach fragen.

## 7. Cinnamon Spices (Applet)

Spices sind JavaScript-Erweiterungen; Einreichung als PR an
[linuxmint/cinnamon-spices-applets](https://github.com/linuxmint/cinnamon-spices-applets) mit `info.json`,
`metadata.json`, `applet.js`, Screenshot; Prüfung durch Menschen (und KI-Review), `validate-spice` vorab
([README](https://github.com/linuxmint/cinnamon-spices-applets/blob/master/README.md)). Der Autor pflegt sein Spice.

**Bewertung:** Ein Applet ersetzt das Programm nicht (kein Python, kein Discover-Prozess), wäre aber als **zweites
Frontend** denkbar: `Util.spawnCommandLineAsyncIO("airplayctl status --json")` lesen, Menü mit Zielen, Aktionen über
`airplayctl` (`status/check/apply --json` gibt es). Vorteile: echtes Cinnamon-Panel-Element, über
Systemeinstellungen → Applets installierbar. Nachteile: setzt installiertes Paket voraus (Applet-Beschreibung muss
darauf verweisen; ob Reviewer externe Abhängigkeiten akzeptieren: viele Applets rufen Systemprogramme auf, Regel
**ungeprüft**), doppelte Oberfläche neben Tray A, Pflege in JS. Würde ein `airplayctl`-Befehl zum Ändern (Ziel
wählen, Lautstärke) mit stabilem JSON brauchen. **Aufwand M, Empfehlung: später, optional** – Tray A (XApp) deckt
Cinnamon bereits gut ab.

## 8. Debian/Ubuntu offiziell

Weg: ITP-Fehlerbericht gegen `wnpp`, Paket auf [mentors.debian.net](https://mentors.debian.net/) hochladen, Sponsor
suchen (passend: Debian Python Team), Upload nach unstable → automatisch Ubuntu (Sync) → Mint mit der nächsten
Ubuntu-LTS-Basis ([Debian New Maintainers' Guide / Mentors](https://mentors.debian.net/intro-maintainers/)).
Braucht `3.0 (quilt)`, sauberes `debian/copyright`, Lintian ohne Fehler, Bereitschaft zur Pflege. Dauer: Wochen bis
Monate bis zum Sponsor, für Mint-Nutzer erst mit Ubuntu 28.04/Mint 24 (**ungeprüft**, Zeitplan). **Langfristig, nach
1.0.**

## 9. PyPI (pip/pipx)

Name `pipewire-airplay-gui` ist **frei** (`https://pypi.org/pypi/pipewire-airplay-gui/json` → 404 am 2026-12-06).
Konto auf pypi.org mit 2FA; am besten **Trusted Publishing** aus GitHub Actions (kein API-Token nötig,
[PyPI Docs](https://docs.pypi.org/trusted-publishers/)). Lohnt sich: macht den in Konzept 8 genannten Weg
`pipx install --system-site-packages pipewire-airplay-gui` überhaupt erst möglich, und `make install` könnte ohne
Git-Klon laufen. Systemabhängigkeiten (gi, PipeWire, Avahi) bleiben Sache von `airplayctl install`/`check`. Aufwand S.
Name vorsorglich früh mit 0.1.0 belegen.

---

## Empfehlung: Reihenfolge für Release 0.1 → 0.2

**0.1 (jetzt, WG-Test):**
1. Tag `v0.1.0`, GitHub-Release mit `.deb`, Wheel, sdist, Prüfsummen (GitHub-Action).
2. PyPI-Veröffentlichung per Trusted Publishing (Name sichern, pipx-Weg).
3. metainfo vervollständigen (Screenshots aus Fenster/Popup, `<releases>`, `<content_rating>`), mit
   `appstreamcli validate` prüfen.

**0.2 (stabil, breiter):**
4. Launchpad-PPA für noble (Mint 22) – wichtigster Kanal für Julians Umfeld; erscheint per apt auch in der
   Mint-Anwendungsverwaltung. Vorher `debian/source/format` auf `3.0 (quilt)`.
5. AUR (`pipewire-airplay-gui`, optional `-git`).
6. COPR mit eingeschalteter AppStream-Erzeugung.

**Danach (eigener Sprint):**
7. Flathub-Machbarkeitstest (Kindprozess-Backend + selbst gebautes raop-discover in der Sandbox); erst bei Erfolg
   Store-Variante bauen und einreichen.
8. Snap, Spices-Applet, Debian offiziell: zurückgestellt.

## Checkliste für Julian (nur er kann das)

- [ ] **Release freigeben:** Version 0.1.0 festlegen, Tag setzen lassen (Koordinator), Release auf GitHub
      veröffentlichen.
- [ ] **PyPI:** Konto auf pypi.org anlegen, 2FA einschalten, „pending publisher“ für
      `dajuly20/pipewire-airplay-gui` (Workflow-Datei-Name vom Koordinator) eintragen.
- [ ] **OpenPGP-Schlüssel** erzeugen (`gpg --full-generate-key`, ed25519/rsa4096), Widerrufszertifikat sicher ablegen,
      Schlüssel auf `keyserver.ubuntu.com` hochladen. Passphrase bleibt bei Julian.
- [ ] **Launchpad:** Konto anlegen (Name z. B. `dajuly20`; `launchpad.net/~dajuly20` ist am 2026-12-06 noch frei),
      OpenPGP-Fingerabdruck eintragen, Bestätigungsmail entschlüsseln, PPA `pipewire-airplay-gui` anlegen.
- [ ] **Signieren und Hochladen** (`debuild -S`, `dput`) selbst ausführen oder dafür die tmux-Pane-Bridge nutzen
      (Passphrase-Eingabe im Pane) – Claude lädt nichts hoch.
- [ ] **AUR:** Konto anlegen, SSH-Public-Key im Profil eintragen.
- [ ] **Fedora (später):** FAS-Konto für COPR.
- [ ] **Flathub (später):** Entscheidung, ob die Store-Variante (ohne Reparieren-Funktionen, Ausgänge nur solange das
      Programm läuft) gewollt ist; dann mit dem GitHub-Konto auf flathub.org anmelden (Verifizierung) und den
      Einreichungs-PR selbst öffnen.
- [ ] **Snap (zurückgestellt):** keine Aktion.
- [ ] Kontakt-Mail in Paketdateien festlegen (heute GitHub-noreply-Adresse in `debian/control`, `debian/changelog`
      und `arch/PKGBUILD` – öffentlich sichtbar in PPA/AUR/COPR).
