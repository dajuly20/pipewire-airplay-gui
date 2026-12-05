# packaging/

Gerüst. Noch keine Paketdateien; nichts davon ist gebaut oder veröffentlicht.
Grundlage: `KONZEPT-GUI.md` Abschnitt 6 (Installation) und 8 (Verteilung).

| Unterordner (geplant) | Format | Ziel | Kanal (Reihenfolge laut Konzept 8) |
|---|---|---|---|
| `debian/` | `.deb` (dh-python, pybuild) | Debian, Ubuntu, Mint | 1. Download in GitHub-Releases, 3. Launchpad-PPA |
| `arch/` | `PKGBUILD` | Arch, Manjaro, EndeavourOS | 2. AUR |
| `rpm/` | `.spec` | Fedora (openSUSE optional über OBS) | 3. COPR |
| `flatpak/` | Manifest + Berechtigungen | alle mit Flatpak (Store-Variante, Discover als Kindprozess) | 4. Flathub |
| `snap/` | `snapcraft.yaml` (strict, kein classic) | Ubuntu und alle mit snapd (Store-Variante) | 4. Snap Store, nach Flathub |
| `share/` | `*.metainfo.xml`, `*.desktop`, Symbol (SVG), `airplay-discover.service`, Autostart-`.desktop` | von allen Formaten genutzt | – |

Ohne eigenen Ordner: `pipx install --system-site-packages pipewire-airplay-gui` (direkt aus `pyproject.toml`).
AppImage ist nicht geplant.

## Ablage der Dateien in Systempaketen (deb/arch/rpm)
- Dienst: `/usr/lib/systemd/user/airplay-discover.service`
- Tray-Autostart: `/etc/xdg/autostart/pipewire-airplay-gui.desktop`
- Starter: `/usr/share/applications/pipewire-airplay-gui.desktop`
- AppStream: `/usr/share/metainfo/<app-id>.metainfo.xml` (App-ID noch offen)
- Symbol: `/usr/share/icons/hicolor/scalable/apps/<app-id>.svg`

Beim pipx-Weg legt `airplayctl install` Dienst und Autostart unter `~/.config/systemd/user/` und
`~/.config/autostart/` an.

## Systemabhängigkeiten (nicht über pip)
PyGObject (`gi`), GTK3-Typelib, Ayatana-AppIndicator-Typelib (bzw. XApp auf Cinnamon), PipeWire mit RAOP-Modulen,
`pw-dump`, `pactl`, Avahi. Paketnamen je Distribution: Tabelle in `KONZEPT-GUI.md` Abschnitt 6. Nur die
Debian/Ubuntu/Mint-Spalte ist geprüft (Laptop, Mint 22.3); Fedora, Arch und openSUSE sind **ungeprüft** und werden
beim Paketbau in Containern belegt.
