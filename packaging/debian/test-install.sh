#!/usr/bin/env bash
# Frisch gebautes .deb in einem leeren Container installieren und prüfen (ohne PipeWire/systemd im Container).
#
#   packaging/debian/test-install.sh [IMAGE] [DEB]      Standard: ubuntu:24.04, dist/pipewire-airplay-gui_*_all.deb
#   packaging/debian/test-install.sh --inside DEB       (nur im Container)
#
# Erwartet: Installation klappt, airplayctl --help/--version laufen, airplayctl check meldet sauber FEHLT
# (Exit 1, kein Traceback), pwairplay.gui lässt sich importieren, .desktop und AppStream sind gültig,
# remove/purge räumen auf. Ab 0.1.1 (R-10): Paket-Unit liegt unter /usr/lib/systemd/user und ist global
# eingeschaltet (Link in /etc/systemd/user/…wants), ExecStartPre (ensure --prestart) erzeugt die Config ohne
# PipeWire/Avahi und ohne Fehler; uninstall bietet benutzerbezogenes Maskieren an.
set -euo pipefail

if [[ "${1:-}" == "--inside" ]]; then
	deb=$2
	export DEBIAN_FRONTEND=noninteractive
	apt-get update -qq
	apt-get install -y -qq "$deb" >/tmp/apt.log 2>&1 || { tail -20 /tmp/apt.log; exit 1; }
	apt-get install -y -qq --no-install-recommends desktop-file-utils appstream >/dev/null 2>&1
	useradd -m tester
	as() { su tester -c "$1"; }
	as 'airplayctl --help' >/dev/null
	as 'airplayctl --version'
	set +e
	out=$(as 'airplayctl check' 2>&1); rc=$?
	set -e
	echo "$out"
	if [[ $rc -gt 1 ]] || grep -q Traceback <<<"$out"; then echo "FEHLER: airplayctl check rc=$rc"; exit 1; fi
	as 'airplayctl check --json' | python3 -c 'import json,sys; d=json.load(sys.stdin); assert "items" in d; print("check --json ok")' || true
	as 'python3 -c "import pwairplay.gui, pwairplay; print(\"import pwairplay.gui ok\", pwairplay.__version__)"'
	unit=pipewire-airplay-gui-discover.service
	test -f /usr/lib/systemd/user/$unit || { echo "FEHLER: Paket-Unit fehlt"; exit 1; }
	ls -l /etc/systemd/user/*.wants/$unit || { echo "FEHLER: Unit nicht global eingeschaltet"; exit 1; }
	# S3-15: Zähldienst als System-Unit, eingeschaltet; Modul aus dem Systempfad importierbar (python3 -I).
	cunit=pipewire-airplay-gui-counters.service
	test -f /usr/lib/systemd/system/$cunit || { echo "FEHLER: Zähldienst-Unit fehlt"; exit 1; }
	ls -l /etc/systemd/system/multi-user.target.wants/$cunit || { echo "FEHLER: Zähldienst nicht eingeschaltet"; exit 1; }
	python3 -I -c 'import pwairplay_counters, sys; assert pwairplay_counters.__file__.startswith("/usr/lib/python3/"), pwairplay_counters.__file__; print("import pwairplay_counters ok")' \
		|| { echo "FEHLER: pwairplay_counters nicht im Systempfad"; exit 1; }
	as 'airplayctl ensure --prestart' || { echo "FEHLER: ensure --prestart"; exit 1; }
	as 'grep -q "airplay.config.mode" ~/.local/state/pipewire-airplay-gui/discover.conf' \
		|| { echo "FEHLER: keine discover.conf"; exit 1; }
	as 'airplayctl uninstall' | grep -q 'sudo apt remove pipewire-airplay-gui' \
		|| { echo "FEHLER: uninstall-Hinweis fehlt"; exit 1; }
	desktop-file-validate /usr/share/applications/io.github.dajuly20.PipewireAirplayGui.desktop
	desktop-file-validate /etc/xdg/autostart/io.github.dajuly20.PipewireAirplayGui.desktop
	appstreamcli validate --no-net /usr/share/metainfo/io.github.dajuly20.PipewireAirplayGui.metainfo.xml
	apt-get purge -y -qq pipewire-airplay-gui >/dev/null
	if [[ -e /etc/xdg/autostart/io.github.dajuly20.PipewireAirplayGui.desktop ]] || command -v airplayctl >/dev/null \
		|| ls /etc/systemd/user/*.wants/$unit >/dev/null 2>&1 \
		|| ls /etc/systemd/system/*.wants/$cunit >/dev/null 2>&1 || [[ -e /usr/lib/systemd/system/$cunit ]]; then
		echo "FEHLER: nach purge bleibt etwas übrig"; exit 1
	fi
	echo "OK: Installationstest bestanden"
	exit 0
fi

image=${1:-ubuntu:24.04}
repo=$(cd "$(dirname "$0")/../.." && pwd)
deb=${2:-$(ls "$repo"/dist/pipewire-airplay-gui_*_all.deb | tail -1)}
deb=$(cd "$(dirname "$deb")" && pwd)/$(basename "$deb")
name="pwairplay-debtest-$$"
echo "Teste $(basename "$deb") in $image (Container $name)"
docker run --rm --name "$name" \
	-v "$deb:/tmp/$(basename "$deb"):ro" -v "$repo/packaging/debian/test-install.sh:/test-install.sh:ro" \
	"$image" bash /test-install.sh --inside "/tmp/$(basename "$deb")"
