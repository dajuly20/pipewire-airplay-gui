#!/usr/bin/env bash
# PKGBUILD im archlinux-Container testen (makepkg als Nicht-root). Da der Tag v<pkgver> noch nicht veröffentlicht
# sein muss, wird das Quellarchiv aus dem lokalen Arbeitsstand erzeugt und statt des GitHub-Downloads benutzt.
#
#   packaging/arch/build.sh [AUSGABE]      Standard: ./dist
set -euo pipefail

if [[ "${1:-}" == "--inside" ]]; then
	src=$2 out=$3
	pacman -Syu --noconfirm --needed -q base-devel python-build python-installer python-setuptools python-wheel \
		python-pytest python python-yaml python-gobject pipewire pipewire-zeroconf libpulse wireplumber avahi namcap >/dev/null
	useradd -m builder
	ver=$(sed -n 's/^pkgver=//p' "$src/packaging/arch/PKGBUILD")
	work=/home/builder/pkg
	mkdir -p "$work/stage/pipewire-airplay-gui-$ver"
	tar -C "$src" --exclude=.git --exclude='*.egg-info' --exclude=__pycache__ --exclude=./dist --exclude=./build \
		-cf - . | tar -C "$work/stage/pipewire-airplay-gui-$ver" -xf -
	tar -C "$work/stage" -czf "$work/pipewire-airplay-gui-$ver.tar.gz" "pipewire-airplay-gui-$ver"
	rm -rf "$work/stage"
	cp "$src/packaging/arch/PKGBUILD" "$work/"
	chown -R builder "$work"
	su builder -c "cd $work && makepkg --noconfirm --nodeps -f"
	namcap "$work"/PKGBUILD "$work"/pipewire-airplay-gui-*.pkg.tar.zst || true
	pacman -U --noconfirm "$work"/pipewire-airplay-gui-*.pkg.tar.zst >/dev/null
	useradd -m tester
	su tester -c 'airplayctl --version && airplayctl --help >/dev/null && echo help-ok'
	su tester -c 'airplayctl check' || echo "check rc=$? (ohne PipeWire im Container erwartet: 1)"
	su tester -c 'python -c "import pwairplay.gui; print(\"import pwairplay.gui ok\")"'
	mkdir -p "$out" && cp -v "$work"/pipewire-airplay-gui-*.pkg.tar.zst "$out"/
	exit 0
fi

repo=$(cd "$(dirname "$0")/../.." && pwd)
out=$(mkdir -p "${1:-$repo/dist}" && cd "${1:-$repo/dist}" && pwd)
name="pwairplay-archbuild-$$"
docker run --rm --name "$name" -v "$repo:/src:ro" -v "$out:/out" archlinux:latest \
	bash /src/packaging/arch/build.sh --inside /src /out
docker run --rm --name "$name-chown" -v "$out:/out" archlinux:latest chown -R "$(id -u):$(id -g)" /out
