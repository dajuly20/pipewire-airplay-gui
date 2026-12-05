# Makefile – PipeWire AirPlay GUI (RAOP)
#
#   make install     prüfen → alte Einrichtung entfernen → installieren → Suchdienst einrichten + starten
#   make uninstall   eigene Dateien + Altlasten entfernen (mit Sicherung) → Programm entfernen
#   make check       nur prüfen, ändert nichts (inkl. airplayctl check)
#   make status      AirPlay-Ziele anzeigen
#   make test        Tests (braucht pytest)
#
# Installiert nur für den aktuellen Benutzer (pipx), nichts systemweit, kein sudo.
# PipeWire, pipewire-pulse und WirePlumber werden von keinem Ziel neu gestartet (ADR-0005).

SHELL       := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

PYTHON   ?= python3
PIPX     ?= pipx
APP      := pipewire-airplay-gui
# airplayctl direkt aus dem Quellordner, ohne Installation (für check/uninstall vor dem Installieren)
SRC_CTL  := PYTHONPATH=$(CURDIR)/src $(PYTHON) -m pwairplay.cli

.PHONY: help check install uninstall status test

help:
	@sed -n '3,10p' Makefile | sed 's/^# \{0,1\}//'

## Voraussetzungen prüfen (ändert nichts). Eigene Grundprüfung (pipx, Python-Pakete), danach `airplayctl check`
## aus dem Quellordner, falls vorhanden (Suchdienst, alte Einrichtung, Firewall).
check:
	@ok=1; \
	say() { printf '  %-26s %s\n' "$$1" "$$2"; }; \
	echo "Voraussetzungen:"; \
	if pactl info 2>/dev/null | grep -qi 'on PipeWire'; then say "PipeWire läuft" "ok"; else say "PipeWire läuft" "FEHLT"; ok=0; fi; \
	raop=no; for f in /usr/lib*/pipewire-0.3/libpipewire-module-raop-sink.so /usr/lib/*/pipewire-0.3/libpipewire-module-raop-sink.so; do [ -e "$$f" ] && raop=yes; done; \
	if [ $$raop = yes ]; then say "AirPlay-Modul (RAOP)" "ok"; else say "AirPlay-Modul (RAOP)" "FEHLT"; ok=0; fi; \
	if systemctl is-active -q avahi-daemon 2>/dev/null; then say "Avahi (Gerätesuche)" "ok"; else say "Avahi (Gerätesuche)" "FEHLT"; ok=0; fi; \
	for c in pactl pw-dump $(PIPX); do if command -v $$c >/dev/null; then say "$$c" "ok"; else say "$$c" "FEHLT"; ok=0; fi; done; \
	if $(PYTHON) -c 'import gi, yaml' 2>/dev/null; then say "Python: gi, yaml" "ok"; else say "Python: gi, yaml" "FEHLT"; ok=0; fi; \
	if [ "$$(id -u)" = 0 ]; then echo "  Bitte nicht als root ausführen."; ok=0; fi; \
	if $(SRC_CTL) check --help >/dev/null 2>&1; then $(SRC_CTL) check || ok=0; fi; \
	if [ $$ok = 1 ]; then echo "Alles da."; else \
	  echo; echo "Fehlt etwas? Mint/Ubuntu/Debian:"; \
	  echo "  sudo apt install pipx python3-gi python3-yaml gir1.2-glib-2.0 avahi-daemon pulseaudio-utils pipewire-bin libpipewire-0.3-modules"; \
	  exit 1; fi

## 1. prüfen  2. Altlasten entfernen (Sicherung, kein PipeWire-Neustart)  3. pipx-Installation
## 4. airplayctl install --yes: Suchdienst pipewire-airplay-gui-discover.service anlegen, enable, über apply starten
# Altlasten (setup-airplay.sh) räumt `airplayctl install` selbst ab – nur die alte Einrichtung, der eigene,
# schon laufende Suchdienst bleibt dabei unangetastet. Mehrfaches `make install` ist deshalb harmlos.
install: check
	@echo; echo "== Installieren (pipx, nur für $$USER) =="
	@$(PIPX) install --force --editable --system-site-packages $(CURDIR)
	@echo; echo "== Altlasten entfernen, einrichten und starten (airplayctl install) =="
	@if $(SRC_CTL) install --help >/dev/null 2>&1; then \
	  $(SRC_CTL) install --yes; \
	else \
	  echo "  airplayctl install fehlt in diesem Stand: nur Altlasten entfernen."; \
	  $(SRC_CTL) uninstall --yes; \
	fi
	@command -v airplayctl >/dev/null || echo "Hinweis: ~/.local/bin fehlt im PATH -> einmal 'pipx ensurepath', dann neues Terminal."

## eigene Dateien + Altlasten entfernen (mit Sicherung), dann das Programm selbst
uninstall:
	@echo "== Einrichtung entfernen (mit Sicherung, kein PipeWire-Neustart) =="
	@$(SRC_CTL) uninstall --yes
	@echo; echo "== Programm entfernen =="
	@if $(PIPX) list --short 2>/dev/null | grep -q '^$(APP) '; then $(PIPX) uninstall $(APP); else echo "  $(APP) war nicht mit pipx installiert."; fi

status:
	@$(SRC_CTL) status

test:
	@PYTHONPATH=$(CURDIR)/src $(PYTHON) -m pytest -q
