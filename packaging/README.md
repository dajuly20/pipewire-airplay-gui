# packaging/

Paketdateien für pipewire-airplay-gui. Grundlage: `KONZEPT-GUI.md` Abschnitt 6 (Installation) und 8 (Verteilung).
Stand 0.1.1: `.deb` lokal im Container gebaut und getestet (0.1.0 ist als `.deb` veröffentlicht); AUR-`PKGBUILD`
noch auf dem Stand 0.1.0 (ohne Paket-Unit, siehe „Offen“).

| Ordner | Format | Ziel | Stand |
|---|---|---|---|
| `share/` | AppStream-`metainfo.xml`, Starter-`.desktop`, Autostart-`.desktop`, User-Unit (ab 0.1.1 im `.deb`) | von allen Formaten genutzt | fertig, validiert |
| `debian/` | `.deb` (debhelper 13, dh-python, pybuild) | Debian 12, Ubuntu 24.04, Linux Mint 22 | gebaut + getestet; Kanal: GitHub-Releases, später PPA |
| `arch/` | `PKGBUILD` | Arch, Manjaro, EndeavourOS | Entwurf, im Container gebaut + getestet; Kanal: AUR (Prüfsumme fehlt noch) |
| `rpm/` | `.spec` | Fedora (COPR) | geplant |
| `flatpak/`, `snap/` | Store-Variante | Flathub, Snap Store | geplant (Konzept 8) |

Ohne eigenen Ordner: `pipx install --system-site-packages git+https://github.com/dajuly20/pipewire-airplay-gui@v0.1.0`
(direkt aus `pyproject.toml`). AppImage ist nicht geplant.

## Bauen und testen (nur im Container)

```bash
packaging/debian/build.sh [IMAGE] [AUSGABE]     # Standard debian:bookworm → dist/pipewire-airplay-gui_0.1.0_all.deb
packaging/debian/test-install.sh [IMAGE] [DEB]  # Standard ubuntu:24.04: apt install ./deb, airplayctl --help/check,
                                                # import pwairplay.gui, desktop-file-validate, appstreamcli, purge
packaging/arch/build.sh [AUSGABE]               # archlinux:latest: makepkg als Nicht-root, namcap, pacman -U, Test
```

Auf diesem Laptop vorher `export DOCKER_CONTEXT=default`. Das Repo wird nur lesend eingehängt; gebaut wird in einer
Kopie, in der `packaging/debian` nach `debian/` kopiert wird. Die CI (`.github/workflows/ci.yml`) macht dasselbe;
`release.yml` hängt bei einem Tag `v*` `.deb`, Wheel und sdist an ein GitHub-Release (Notizen aus `CHANGELOG.md`,
Abbruch, wenn Tag, `pyproject.toml` und `debian/changelog` nicht dieselbe Version haben).

Das `.deb` ist `Architecture: all` und reines Python: einmal auf Debian 12 gebaut, installiert es auch auf
Ubuntu 24.04 (geprüft) und damit Mint 22. Beim Bau laufen die Tests ohne `live` (`pytest -m "not live"`).

## Ablage der Dateien in Systempaketen (deb, arch, später rpm)

| Datei | Ziel | Quelle |
|---|---|---|
| Programme | `/usr/bin/airplayctl`, `/usr/bin/pipewire-airplay-gui` | Einstiegspunkte aus `pyproject.toml` |
| Starter | `/usr/share/applications/io.github.dajuly20.PipewireAirplayGui.desktop` | `share/` |
| AppStream | `/usr/share/metainfo/io.github.dajuly20.PipewireAirplayGui.metainfo.xml` | `share/` |
| Symbol | `/usr/share/icons/hicolor/scalable/apps/io.github.dajuly20.PipewireAirplayGui.svg` | `src/pwairplay/data/icons/pipewire-airplay-gui-logo.svg` (beim Bau umbenannt) |
| Tray-Autostart | `/etc/xdg/autostart/io.github.dajuly20.PipewireAirplayGui.desktop` | `share/autostart/` |
| Suchdienst | `/usr/lib/systemd/user/pipewire-airplay-gui-discover.service`, global eingeschaltet (ab 0.1.1) | `share/pipewire-airplay-gui-discover.service` |

### Systempaket und `airplayctl install`: keine doppelten Units (ab 0.1.1, R-10)

Julian 06.12.: „Nach der Installation … sollte es automatisch starten.“ Deshalb liegt der Suchdienst ab 0.1.1 im
Paket, und niemand muss nach `apt install` noch `airplayctl install` ausführen.

- **Unit:** `share/pipewire-airplay-gui-discover.service` → `/usr/lib/systemd/user/` (`dh_installsystemduser
  --name=pipewire-airplay-gui-discover`). `ExecStart=/usr/bin/pipewire -c %S/pipewire-airplay-gui/discover.conf`
  (`%S` = `$XDG_STATE_HOME` bzw. `~/.local/state`), kein `ConditionPathExists` mehr, kein `Also=`,
  `StartLimitBurst=5`/`StartLimitIntervalSec=120`, `TimeoutStartSec=60`.
- **Config beim ersten Start:** `ExecStartPre=/usr/bin/airplayctl ensure --prestart --quiet`. Fehlt
  `discover.conf`, entsteht sie dort: mit kurzer Gerätesuche (pw-dump + Avahi, 3 s) die volle Config wie bei `apply`,
  sonst (kein Netz, kein Avahi, gi fehlt, Config fehlerhaft) eine **Start-Config** (`airplay.config.mode = "start"`,
  nur Auffangregel mit den Ausblende-Regeln; mit alter Einrichtung im Haupt-PipeWire ganz ohne Regel). `--prestart`
  ruft kein `systemctl` auf und scheitert nicht am Netz → keine Neustart-Schleife. Geprüft: PyGObject/Avahi laufen
  auch unter `MemoryDenyWriteExecute=yes` (Test mit `prctl(PR_SET_MDWE)` am Laptop).
  **Entscheidung `ensure` statt `apply --no-restart`:** `apply` startet am Ende selbst die Unit (aus `ExecStartPre`
  heraus ein Job-Konflikt mit dem laufenden Start), wartet auf Stabilität, nimmt die Sperre und kennt Rückfall und
  Laufzeit-Drop-in; das alles ist in ExecStartPre falsch. `ensure --prestart` schreibt nur `discover.conf` (und
  `state.json`), nie WirePlumber-Dateien, startet nichts.
- **Global einschalten:** die Snippets von `dh_installsystemduser` (`deb-systemd-helper --user enable` im postinst →
  Links in `/etc/systemd/user/default.target.wants/` und `pipewire.service.wants/`; `apt purge` → `--user purge`).
  Nach `apt remove` bleiben bis `purge` tote Links in `/etc/systemd/user/…wants/` (Debian-Standard, harmlos).
- **Sofortstart in laufenden Sitzungen:** postinst ruft für jeden Benutzer (UID ≥ 1000) mit laufender
  systemd-Benutzerinstanz `systemctl --user -M <user>@ start --no-block pipewire-airplay-gui-discover.service`
  (nur `start`, nur diese Unit, Fehler ignoriert; maskiert → systemd verweigert, gewollt). prerm bei `remove`
  entsprechend `stop`. Der **Tray** wird nicht aus dem postinst gestartet (keine grafische Umgebung aus root heraus):
  er kommt bei der nächsten Anmeldung aus `/etc/xdg/autostart/` oder sofort über das Anwendungsmenü und ruft beim
  Start `airplayctl ensure --json`, falls noch nichts eingerichtet ist.
- **`airplayctl install`** erkennt die Paket-Unit und schreibt dann **keine** eigene nach `~/.config`: eine eigene
  aus 0.1.0 wird gesichert, abgeschaltet und entfernt (die Paket-Unit übernimmt, der laufende Prozess bleibt), eine
  Maskierung aus `uninstall` aufgehoben, eingeschaltet nur, falls nicht schon global, dann `apply`.
- **„Eingerichtet“** hängt nicht mehr an `LoadState` (die Paket-Unit ist immer geladen), sondern an Config und
  `UnitFileState` (Benutzer oder global, `systemctl --user show` meldet beides als `enabled`). `apply` startet einen
  ausgeschalteten Dienst nicht.
- **Tray-Autostart:** wie bisher; Paket und `airplayctl install` nutzen denselben Dateinamen, die Datei in
  `~/.config/autostart/` hat Vorrang.
- **`airplayctl uninstall`** bei installiertem Paket: kann ohne sudo nur den eigenen Benutzer abmelden – Unit stoppen
  und `systemctl --user mask` (nur diese Unit; `guard_argv` sperrt `--global`/`--system`), Autostart-Sperre
  `~/.config/autostart/<App-ID>.desktop` mit `Hidden=true` und `X-PipewireAirplayGui-Uninstalled=true`, Hinweis
  `sudo apt remove pipewire-airplay-gui`. `airplayctl install --yes` hebt beides auf.
- **Grenze:** setzt ein Benutzer `XDG_STATE_HOME` nur in der Sitzung, nicht in der systemd-Benutzerinstanz, zeigen
  `%S` und `airplayctl apply` auf verschiedene Ordner. Dann `systemctl --user import-environment XDG_STATE_HOME`.

## Abhängigkeiten im `.deb`

| Feld | Pakete | Warum |
|---|---|---|
| Depends | `python3`, `python3-yaml`, `python3-gi`, `gir1.2-glib-2.0` | Programm, Config, GLib/Gio (Avahi über D-Bus) |
| Depends | `pipewire-bin`, `libpipewire-0.3-modules` | `pipewire` (Suchdienst-Prozess), `pw-dump`, `pw-cli`, `pw-metadata`; RAOP-Module |
| Depends | `pulseaudio-utils`, `wireplumber` | `pactl`/`parec`; `wpctl` (von `airplayctl check` als Pflicht geprüft) |
| Depends | `avahi-daemon`, `systemd` | Gerätesuche; `systemctl --user`, `systemd-run`, `busctl` |
| Recommends | `pipewire-pulse` | PulseAudio-Server für `pactl` (auf PipeWire-Desktops ohnehin da) |
| Recommends | `gir1.2-gtk-3.0`, `gir1.2-ayatanaappindicator3-0.1 \| gir1.2-xapp-1.0` | nur für Tray/Fenster; `airplayctl` geht ohne. Auf Mint ist XApp schon da, sonst kommt AppIndicator |

## Paketnamen je Distribution (belegt)

Belegt am 06.12.2026 in Containern: Pakete installiert, dann Besitzer der Dateien abgefragt (`dpkg -S`,
`rpm -qf`, `pacman -Qo`, `pacman -F`). Ersetzt die ungeprüften Spalten in `KONZEPT-GUI.md` Abschnitt 6.

| Fähigkeit (Datei) | Debian 12 / Ubuntu 24.04 / Mint 22 | Fedora (latest) | Arch (latest) | openSUSE Tumbleweed |
|---|---|---|---|---|
| RAOP-Module (`libpipewire-module-raop-*.so`) | libpipewire-0.3-modules | pipewire-libs | **pipewire-zeroconf** (nicht in `pipewire`) | pipewire-modules-0_3 |
| `pipewire` | pipewire-bin | pipewire | pipewire | pipewire |
| `pw-dump` | pipewire-bin | pipewire-utils | pipewire | pipewire-tools |
| `pactl` | pulseaudio-utils | pulseaudio-utils | libpulse | pulseaudio-utils |
| `wpctl` | wireplumber | wireplumber | wireplumber | wireplumber |
| `avahi-daemon` / `avahi-browse` | avahi-daemon / avahi-utils | avahi / avahi-tools | avahi / avahi | avahi / avahi-utils |
| Python `gi` | python3-gi | python3-gobject (Datei aus python3-gobject-base) | python-gobject | python3-gobject (= python313-gobject) |
| Python `yaml` | python3-yaml | python3-pyyaml | python-yaml | python3-PyYAML (= python313-PyYAML) |
| GTK-3-Typelib | gir1.2-gtk-3.0 | gtk3 | gtk3 | typelib-1_0-Gtk-3_0 |
| AppIndicator-Typelib | gir1.2-ayatanaappindicator3-0.1 | libayatana-appindicator-gtk3 | libayatana-appindicator | typelib-1_0-AyatanaAppIndicator3-0_1 |
| XApp-Typelib (Cinnamon) | gir1.2-xapp-1.0 | xapps | xapp | typelib-1_0-XApp-1_0 |

Abweichungen von der alten Tabelle im Konzept: Arch braucht `pipewire-zeroconf` für die RAOP-Module; Fedora hat die
Module in `pipewire-libs` (kommt mit `pipewire`); openSUSE GTK-Python ist `python3-gobject` +
`typelib-1_0-Gtk-3_0` (nicht `python3-gobject-Gdk`).

pipx-Weg im Container geprüft (Systempakete, `pipx install --system-site-packages` aus einer Repo-Kopie,
`airplayctl --version`/`--help`/`check --json`, `import pwairplay.gui`, GTK 3 ladbar): Ubuntu 24.04,
Fedora latest (Python 3.15), Arch latest (Python 3.14) – alle ok. Auf Ubuntu 24.04 zusätzlich
`pipx install --system-site-packages git+https://github.com/dajuly20/pipewire-airplay-gui` (main) ok. Ohne PipeWire,
Avahi und systemd-Benutzerinstanz im Container meldet `check` diese drei sauber als FEHLT (Exit 1, kein Absturz).
openSUSE: nur Paketnamen belegt, pipx-Weg nicht getestet.

## Release-Checkliste (je Version)
1. Version gleich in `pyproject.toml`, `packaging/debian/changelog`, `CHANGELOG.md` (Eintrag + Vergleichslinks);
   `release.yml` bricht sonst ab.
2. `pytest -q`, `ruff check .`, `ruff format --check .`, `mypy`; `packaging/debian/build.sh` und
   `packaging/debian/test-install.sh` im Container.
3. Nach dem Tag und dem GitHub-Release: **Download-Zeile im README (ganz oben und Abschnitt a) und in INSTALL.md
   (ganz oben und Teil A) auf die neue Version setzen** (`v<VERSION>/pipewire-airplay-gui_<VERSION>_all.deb`), den
   Hinweis zu 0.1.0 dort entfernen, sobald 0.1.1 veröffentlicht ist; pipx-Zeilen `@v<VERSION>` ebenso.
4. AUR: `pkgver`, `updpkgsums`, `.SRCINFO`.

## Offen
- AUR-`PKGBUILD` und spätere `.spec`: Paket-Unit nach `/usr/lib/systemd/user/` legen und global einschalten
  (Arch: `systemctl --global enable` per `.install`-Hook bzw. Preset; Fedora: `%systemd_user_post`). Noch nicht
  umgesetzt (0.1.1 nur `.deb`).
- `monitor/tray.py` (gui-entwickler): „eingerichtet“ aus Config + Enable statt LoadState – in 0.1.1 erledigt.
- Manpages für `airplayctl` und `pipewire-airplay-gui` (lintian: `no-manual-page`), z. B. per argparse-manpage.
- AUR: echte `sha256sums` erst nach dem Tag `v0.1.0` (`updpkgsums`), dann `.SRCINFO` erzeugen.
- Name/Marke („AirPlay“ ist eine Marke von Apple) vor PPA/AUR/Stores klären (README, Hinweis für Maintainer).
- Maintainer-Adresse: in `debian/control`, `debian/changelog` und `arch/PKGBUILD` steht vorläufig der Platzhalter
  `Julian Wiche <7774238+dajuly20@users.noreply.github.com>`; Julian entscheidet, welche Adresse öffentlich im Paket steht.
