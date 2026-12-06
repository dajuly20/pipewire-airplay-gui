# packaging/

Paketdateien für pipewire-airplay-gui. Grundlage: `KONZEPT-GUI.md` Abschnitt 6 (Installation) und 8 (Verteilung).
Stand 0.1.0: `.deb` und AUR-`PKGBUILD` lokal im Container gebaut und getestet; nichts davon ist veröffentlicht.

| Ordner | Format | Ziel | Stand |
|---|---|---|---|
| `share/` | AppStream-`metainfo.xml`, Starter-`.desktop`, Autostart-`.desktop`, User-Unit (vorbereitet) | von allen Formaten genutzt | fertig, validiert |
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
| Suchdienst | **nicht im Paket** (0.1.0), siehe unten | `share/pipewire-airplay-gui-discover.service` liegt vorbereitet |

### Systempaket und `airplayctl install`: keine doppelten Units

`airplayctl install` legt je Benutzer an: `~/.config/systemd/user/pipewire-airplay-gui-discover.service` (mit
absolutem Pfad zur eigenen `~/.local/state/pipewire-airplay-gui/discover.conf`), schaltet sie ein und schreibt
`~/.config/autostart/io.github.dajuly20.PipewireAirplayGui.desktop`.

- **Tray-Autostart:** Paket und `airplayctl install` nutzen **denselben Dateinamen**. Nach der XDG-Autostart-Regel
  überdeckt die Datei in `~/.config/autostart/` die in `/etc/xdg/autostart/`; es startet also nur ein Tray (der
  Tray ist außerdem eine einzige Instanz per Gtk.Application). Wer den Tray nicht will, schaltet ihn in den
  Startprogrammen ab (`Hidden=true` bzw. `X-GNOME-Autostart-enabled=false` im eigenen Home; `airplayctl install`
  respektiert das).
- **Suchdienst:** wird in 0.1.0 **nicht** nach `/usr/lib/systemd/user/` gelegt. Grund: Der Dienst braucht die
  Discover-Config, die erst `airplayctl install`/`apply` je Benutzer erzeugt (`ConditionPathExists`), und
  `install` schreibt ohnehin immer seine eigene Unit nach `~/.config`. Eine zusätzliche Paket-Unit gleichen Namens
  würde zwar keinen zweiten Prozess starten (die Datei im Home überdeckt sie), aber `check`, `status`, `apply` und
  der Tray werten „Unit geladen“ (`LoadState=loaded`) als „eingerichtet“ und würden ohne `airplayctl install`
  „eingerichtet, aber inactive“ bzw. „Neu einlesen startet ihn“ statt „noch nicht eingerichtet (airplayctl install)“
  melden – dann ohne Altlast-Abbau und ohne Einschalten. Deshalb bleibt es beim Benutzerweg: nach `apt install`
  einmal `airplayctl install --yes` je Benutzer.
- Vorbereitet ist `share/pipewire-airplay-gui-discover.service` mit `%S/pipewire-airplay-gui/discover.conf`
  (systemd setzt `%S` in User-Units auf `$XDG_STATE_HOME`, also `~/.local/state`) und `/usr/bin/pipewire`. Sie kommt
  ins Paket, sobald `airplayctl install` eine vorhandene Paket-Unit erkennt und nur noch einschaltet statt eine
  eigene zu schreiben (siehe „Offen“).
- `apt remove` entfernt Programm und Starter; `/etc/xdg/autostart/…` ist ein Conffile und geht erst mit
  `apt purge`. Die Dateien im Home entfernt nur `airplayctl uninstall --yes` (vor `apt remove`, je Benutzer).
  Nach `airplayctl uninstall` startet der Tray aus `/etc/xdg/autostart/` bei der nächsten Anmeldung wieder, solange
  das Paket installiert ist.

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

## Offen
- Suchdienst als Paket-Unit (siehe oben): braucht Änderungen in `src/pwairplay/services/install.py` und in der
  Bewertung „eingerichtet“ (`services/check.py`, `services/apply.py`, `monitor/tray.py`).
- Die Paketliste, die `airplayctl check` bei FEHLT ausgibt, nennt nur Debian-Namen; für Fedora/Arch/openSUSE die
  Namen aus der Tabelle oben nehmen (Konzept 6, Punkt 1–3).
- Manpages für `airplayctl` und `pipewire-airplay-gui` (lintian: `no-manual-page`), z. B. per argparse-manpage.
- AUR: echte `sha256sums` erst nach dem Tag `v0.1.0` (`updpkgsums`), dann `.SRCINFO` erzeugen.
- Name/Marke („AirPlay“ ist eine Marke von Apple) vor PPA/AUR/Stores klären (README, Hinweis für Maintainer).
- Maintainer-Adresse: in `debian/control`, `debian/changelog` und `arch/PKGBUILD` steht vorläufig der Platzhalter
  `Julian Wiche <7774238+dajuly20@users.noreply.github.com>`; Julian entscheidet, welche Adresse öffentlich im Paket steht.
