#!/usr/bin/env bash
# .deb von pipewire-airplay-gui bauen – im Docker-Container, das Repo wird nur gelesen.
#
#   packaging/debian/build.sh [IMAGE] [AUSGABE]      Standard: debian:bookworm, ./dist
#   packaging/debian/build.sh --inside SRC AUSGABE   (nur im Container/CI: baut direkt, braucht root für apt)
#
# Das Paket ist Architecture: all und reines Python; gebaut auf Debian 12 läuft es auch auf Ubuntu 24.04 und
# Linux Mint 22. Ergebnis: AUSGABE/pipewire-airplay-gui_<version>_all.deb
set -euo pipefail

if [[ "${1:-}" == "--inside" ]]; then
	src=$2 out=$3
	export DEBIAN_FRONTEND=noninteractive
	apt-get update -qq
	apt-get install -y -qq --no-install-recommends build-essential devscripts equivs lintian >/dev/null
	work=$(mktemp -d)
	mkdir -p "$work/pipewire-airplay-gui"
	# Kopie ohne Git- und Bauordner; debian/ liegt im Repo unter packaging/debian.
	tar -C "$src" \
		--exclude=.git --exclude='*.egg-info' --exclude=__pycache__ --exclude=.venv --exclude=venv \
		--exclude=./dist --exclude=./build --exclude=.pytest_cache --exclude=.mypy_cache --exclude=.ruff_cache \
		-cf - . | tar -C "$work/pipewire-airplay-gui" -xf -
	cd "$work/pipewire-airplay-gui"
	rm -rf debian && cp -r packaging/debian debian && rm -f debian/build.sh
	mk-build-deps --install --remove --tool 'apt-get -y -qq --no-install-recommends' debian/control >/dev/null
	dpkg-buildpackage -us -uc -b
	mkdir -p "$out"
	cp -v ../pipewire-airplay-gui_*_all.deb "$out"/
	if command -v lintian >/dev/null; then lintian ../pipewire-airplay-gui_*_all.deb || true; fi
	exit 0
fi

image=${1:-debian:bookworm}
repo=$(cd "$(dirname "$0")/../.." && pwd)
out=$(mkdir -p "${2:-$repo/dist}" && cd "${2:-$repo/dist}" && pwd)
name="pwairplay-debbuild-$$"
echo "Baue .deb in $image (Container $name) → $out"
docker run --rm --name "$name" \
	-v "$repo:/src:ro" -v "$out:/out" \
	"$image" bash /src/packaging/debian/build.sh --inside /src /out
# Dateien im Ausgabeordner gehören sonst root.
docker run --rm --name "$name-chown" -v "$out:/out" "$image" chown -R "$(id -u):$(id -g)" /out
