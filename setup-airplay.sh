#!/usr/bin/env bash
# setup-airplay.sh – AirPlay-Ausgabe (PipeWire RAOP) einrichten, Docker-Adressen herausgefiltert.
#
#   ./setup-airplay.sh            einrichten (fragt vor dem PipeWire-Neustart)
#   ./setup-airplay.sh --check    nur prüfen, nichts ändern
#   ./setup-airplay.sh --yes      ohne Rückfragen
#   ./setup-airplay.sh --no-restart        Dateien installieren, PipeWire nicht neu starten
#   ./setup-airplay.sh --with-ma  zusätzlich festen Ausgang „Music Assistant (Onkyo, via LAN)“ (Notlösung,
#                                 seit 05.12.2026 nicht mehr nötig: raop-discover filtert Docker-Adressen)
#   ./setup-airplay.sh --with-ma --ma-host IP --ma-port PORT   dabei den Eingang von Hand vorgeben
#
# Wiederholbar: mehrfach ausführen schadet nicht. Kein sudo nötig (alles im User-Kontext),
# außer es fehlen Pakete – dann wird nur der passende apt-Befehl angezeigt.
# Hintergrund und Stolpersteine: README.md im selben Ordner.

set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PW_CONF_D="$HOME/.config/pipewire/pipewire.conf.d"
PW_DIR="$HOME/.config/pipewire"
SD_DIR="$HOME/.config/systemd/user"
SERVICE=raop-music-assistant.service
MA_CONF_NAME=raop-music-assistant.conf

# Werte aus der Vorlage (WG-Stand); werden per Auto-Erkennung oder Parameter überschrieben
MA_HOST_DEFAULT="$(sed -n 's/.*raop.ip *= *"\(.*\)".*/\1/p' "$DIR/$MA_CONF_NAME")"
MA_PORT_DEFAULT="$(sed -n 's/.*raop.port *= *\([0-9]*\).*/\1/p' "$DIR/$MA_CONF_NAME")"

CHECK=0; YES=0; RESTART=1; WITH_MA=0; MA_HOST=""; MA_PORT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --check) CHECK=1 ;;
        --yes|-y) YES=1 ;;
        --no-restart) RESTART=0 ;;
        --with-ma) WITH_MA=1 ;;
        --no-ma) WITH_MA=0 ;;   # alter Schalter, ist jetzt Standard
        --ma-host) MA_HOST="$2"; shift ;;
        --ma-port) MA_PORT="$2"; shift ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "Unbekannte Option: $1 (siehe --help)"; exit 2 ;;
    esac
    shift
done

RED='\033[0;31m'; GRN='\033[0;32m'; YEL='\033[0;33m'; BLU='\033[0;34m'; NC='\033[0m'
ok()   { echo -e "  ${GRN}✔${NC} $*"; }
warn() { echo -e "  ${YEL}!${NC} $*"; }
bad()  { echo -e "  ${RED}✘${NC} $*"; }
step() { echo -e "\n${BLU}== $* ==${NC}"; }
run()  { echo -e "  ${YEL}\$ $*${NC}"; "$@"; }
confirm() {
    
    [ "$YES" = 1 ] && return 0
    local a; read -r -p "  $1 [j/N] " a; [[ "$a" =~ ^[jJyY]$ ]]
}

# ---------------------------------------------------------------- 1. Voraussetzungen
step "Voraussetzungen"
MISSING=0
for c in pipewire pactl avahi-browse systemctl; do
    if command -v "$c" >/dev/null; then ok "$c vorhanden"; else bad "$c fehlt"; MISSING=1; fi
done
MODDIR="$(dirname "$(find /usr/lib* -name 'libpipewire-module-raop-sink.so' 2>/dev/null | head -1)")"
if [ -n "$MODDIR" ] && [ -f "$MODDIR/libpipewire-module-raop-discover.so" ]; then
    ok "RAOP-Module vorhanden ($MODDIR)"
else
    bad "RAOP-Module fehlen"; MISSING=1
fi
for u in pipewire pipewire-pulse wireplumber; do
    if systemctl --user is-active -q "$u"; then ok "$u läuft"; else bad "$u läuft nicht"; MISSING=1; fi
done
if systemctl is-active -q avahi-daemon; then ok "avahi-daemon läuft"; else bad "avahi-daemon läuft nicht"; MISSING=1; fi
if [ "$MISSING" = 1 ]; then
    echo
    warn "Fehlende Teile installieren (Mint/Ubuntu), dann Skript erneut starten:"
    echo "    sudo apt install pipewire pipewire-pulse wireplumber libpipewire-0.3-modules avahi-daemon avahi-utils pulseaudio-utils"
    echo "    sudo systemctl enable --now avahi-daemon"
    exit 1
fi

# ---------------------------------------------------------------- 2. Music Assistant finden
if [ "$WITH_MA" = 1 ]; then
    step "Music-Assistant-AirPlay-Eingang"
    # Port: aus der AirPlay-Meldung "Onkyo … | Music Assistant" (avahi schreibt Leerzeichen als \032).
    if [ -z "$MA_PORT" ]; then
        MA_PORT="$(timeout 8 avahi-browse -rtp _raop._tcp 2>/dev/null \
            | awk -F';' '$1=="=" && $3=="IPv4" && $4 ~ /Onkyo/ && $4 ~ /Music.*Assistant/ {print $9; exit}')"
        [ -n "$MA_PORT" ] && ok "Port aus AirPlay-Meldung: $MA_PORT" || warn "Port nicht gefunden – nehme Vorlage"
    fi
    # Adresse: per mDNS kommt teils nur eine Docker-Adresse (172.x). Music Assistant läuft seit 05.12.2026
    # als eigene Instanz; maßgeblich ist der Pi-hole-Name music.mrz.ip (zeigt auf deren LAN-IP).
    if [ -z "$MA_HOST" ]; then
        MA_HOST="$(getent ahostsv4 music.mrz.ip 2>/dev/null | awk '$1 !~ /^172\./ {print $1; exit}')"
        [ -n "$MA_HOST" ] && ok "music.mrz.ip → $MA_HOST" || warn "music.mrz.ip nicht auflösbar (anderes Netz?) – nehme Vorlage"
    fi
    MA_HOST="${MA_HOST:-$MA_HOST_DEFAULT}"; MA_PORT="${MA_PORT:-$MA_PORT_DEFAULT}"
    if timeout 3 bash -c "echo > /dev/tcp/$MA_HOST/$MA_PORT" 2>/dev/null; then
        ok "$MA_HOST:$MA_PORT erreichbar"
    else
        warn "$MA_HOST:$MA_PORT nicht erreichbar (anderes Netz? Music Assistant aus?) – richte trotzdem ein"
    fi
fi

# ---------------------------------------------------------------- 3. Ist-Stand / Check
step "Ist-Stand"
NEED_RESTART=0
if cmp -s "$DIR/raop-discover.conf" "$PW_CONF_D/raop-discover.conf"; then
    ok "raop-discover.conf aktuell"
else
    warn "raop-discover.conf fehlt oder weicht ab"; NEED_RESTART=1
fi
if [ "$WITH_MA" = 1 ]; then
    GEN="$(sed -e "s/\(raop.ip *= *\)\"[^\"]*\"/\1\"$MA_HOST\"/" \
               -e "s/\(raop.port *= *\)[0-9]*/\1$MA_PORT/" "$DIR/$MA_CONF_NAME")"
    if [ "$GEN" = "$(cat "$PW_DIR/$MA_CONF_NAME" 2>/dev/null)" ]; then
        ok "$MA_CONF_NAME aktuell"; MA_CONF_CHANGED=0
    else
        warn "$MA_CONF_NAME fehlt oder weicht ab"; MA_CONF_CHANGED=1
    fi
    if cmp -s "$DIR/$SERVICE" "$SD_DIR/$SERVICE"; then ok "$SERVICE aktuell"; SVC_CHANGED=0
    else warn "$SERVICE fehlt oder weicht ab"; SVC_CHANGED=1; fi
    systemctl --user is-enabled -q "$SERVICE" 2>/dev/null && ok "$SERVICE aktiviert" || warn "$SERVICE nicht aktiviert"
    systemctl --user is-active -q "$SERVICE" 2>/dev/null && ok "$SERVICE läuft" || warn "$SERVICE läuft nicht"
elif systemctl --user is-enabled -q "$SERVICE" 2>/dev/null; then
    warn "$SERVICE (alte Notlösung) ist noch aktiv – wird abgeschaltet"; OLD_SVC=1
fi
echo "  AirPlay-Ausgänge gerade:"
pactl list short sinks | awk '/raop_sink/{print "    "$2"  ("$NF")"}'

if [ "$CHECK" = 1 ]; then echo; echo "Nur Prüfung (--check), nichts geändert."; exit 0; fi

# ---------------------------------------------------------------- 4. Installieren
step "Installieren"
mkdir -p "$PW_CONF_D" "$SD_DIR"
if [ "$NEED_RESTART" = 1 ]; then
    run cp "$DIR/raop-discover.conf" "$PW_CONF_D/"
fi
if [ "${OLD_SVC:-0}" = 1 ]; then
    run systemctl --user disable --now "$SERVICE"
fi
if [ "$WITH_MA" = 1 ]; then
    if [ "$MA_CONF_CHANGED" = 1 ]; then
        echo -e "  ${YEL}\$ (Vorlage mit $MA_HOST:$MA_PORT) > $PW_DIR/$MA_CONF_NAME${NC}"
        printf '%s\n' "$GEN" > "$PW_DIR/$MA_CONF_NAME"
    fi
    if [ "$SVC_CHANGED" = 1 ]; then
        run cp "$DIR/$SERVICE" "$SD_DIR/"
        run systemctl --user daemon-reload
    fi
    run systemctl --user enable "$SERVICE"
    if [ "$MA_CONF_CHANGED" = 1 ] || [ "$SVC_CHANGED" = 1 ]; then
        run systemctl --user restart "$SERVICE"
    else
        run systemctl --user start "$SERVICE"
    fi
fi

# ---------------------------------------------------------------- 5. PipeWire neu starten
if [ "$NEED_RESTART" = 1 ]; then
    step "PipeWire-Neustart"
    echo "  Nötig, damit die AirPlay-Geräte im Netz gefunden werden."
    echo -e "  ${RED}Danach haben Chrome und die Claude-Desktop-App keinen Ton/kein Mikro mehr,${NC}"
    echo -e "  ${RED}bis sie neu gestartet werden.${NC}"
    if [ "$RESTART" = 1 ] && confirm "PipeWire jetzt neu starten?"; then
        run systemctl --user restart pipewire pipewire-pulse wireplumber
        sleep 5
    else
        warn "Nicht neu gestartet. Später: systemctl --user restart pipewire pipewire-pulse wireplumber"
    fi
fi

# ---------------------------------------------------------------- 6. Ergebnis
step "Ergebnis"
sleep 2
pactl list short sinks | awk '/raop_sink/{print "    "$2"  ("$NF")"}'
if [ "$WITH_MA" = 1 ]; then
    if pactl list short sinks | grep -q 'raop_sink.music-assistant.lan'; then
        ok "Ausgang „Music Assistant (Onkyo, via LAN)“ ist da"
    else
        bad "Ausgang „Music Assistant (Onkyo, via LAN)“ fehlt – siehe: journalctl --user -u $SERVICE"
    fi
fi
cat <<'EOF'

  Ausgang wählen: Sound-Menü oder pavucontrol. „… | Music Assistant“ = über Music Assistant,
  ohne Zusatz = Lautsprecher direkt. Docker-Adressen werden nicht angelegt, siehe README.md.
  Kein Ton nach Neustart?  Chrome/Claude-App neu starten.  Mikro tot?  README.md → Stolpersteine.
EOF
