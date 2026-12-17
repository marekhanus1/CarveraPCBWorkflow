#!/usr/bin/env bash
# Instalace / kontrola prostředí CarveraPCBWorkflow (pcbcam + PyQt GUI + webový hub carvera_web)
# na notebooku u Carvery. Spouštěj z kořene repozitáře jako běžný uživatel (ne root). Návod: deploy/INSTALL.md
#
#   deploy/install.sh --check       jen kontrola: vypíše, co chybí; nic nemění (exit 1 = chybí něco povinného)
#   deploy/install.sh               instalace: venvy + pip balíčky (přesné verze), deploy/carvera-web.conf
#   deploy/install.sh --autostart   navíc XDG autostart (~/.config/autostart/carvera-web.desktop) – doporučeno
#   deploy/install.sh --systemd     navíc systemd --user jednotka (jen když je systemd init; bez spuštění)
#   --desktop                       ikony Carvera HUB / – restartovat / – zastavit na plochu a do menu
#   --move-old-controller           přesune AppImage starého Controlleru z plochy do ~/Applications/carvera-old
#                                   (nic nemaže; starý Controller nikdy nespouštěj současně s hubem)
#   --no-gui                        bez .venv pro desktopové PyQt GUI (main.py)
#
# Skript NIKDY nespouští launcher ani Controller, nesahá na /dev/ttyUSB* (jen zjistí, zda existuje / kdo ho
# drží – přes /proc, bez otevření), nepoužívá sudo: systémové balíčky jen vypíše jako příkaz `sudo apt install …`.
# Pro testy: CARVERA_WEB_SYSTEMD_RUNDIR (výchozí /run/systemd/system), CARVERA_INSTALL_LDCONFIG (ldconfig),
# PCB2GCODE (binárka pcb2gcode; jako hub: PCB2GCODE v deploy/carvera-web.conf > prostředí > PATH).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
WEB_VENV="$REPO_ROOT/carvera_web/.venv"
GUI_VENV="$REPO_ROOT/.venv"
CONF="$REPO_ROOT/deploy/carvera-web.conf"
CONF_EXAMPLE="$REPO_ROOT/deploy/carvera-web.conf.example"
DESKTOP_TEMPLATE="$REPO_ROOT/deploy/carvera-web.desktop"
LAUNCHERS=(carvera-hub.desktop carvera-hub-restart.desktop carvera-hub-stop.desktop)
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
OLD_CONTROLLER_DIR="$HOME/Applications/carvera-old"
UNIT_TEMPLATE="$REPO_ROOT/deploy/carvera-web.service"
UNIT_NAME="carvera-web.service"
SYSTEMD_RUNDIR="${CARVERA_WEB_SYSTEMD_RUNDIR:-/run/systemd/system}"
CONTROLLER_VERSION="2.3.0"
PCB2GCODE_TESTED="3.0.4"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

MODE=install
WANT_AUTOSTART=0
WANT_SYSTEMD=0
WANT_DESKTOP=0
WANT_MOVE_OLD=0
WITH_GUI=1

usage() {
    sed -n '2,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --check) MODE=check ;;
        --autostart) WANT_AUTOSTART=1 ;;
        --systemd) WANT_SYSTEMD=1 ;;
        --desktop) WANT_DESKTOP=1 ;;
        --move-old-controller) WANT_MOVE_OLD=1 ;;
        --no-gui) WITH_GUI=0 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'install.sh: neznámá volba: %s\n' "$1" >&2; usage >&2; exit 1 ;;
    esac
    shift
done

if [[ "$WANT_AUTOSTART" == 1 && "$WANT_SYSTEMD" == 1 ]]; then
    echo "install.sh: --autostart a --systemd najednou ne – použij jen jednu variantu automatického startu." >&2
    exit 1
fi
if [[ "$MODE" == check && "$WANT_AUTOSTART$WANT_SYSTEMD$WANT_DESKTOP$WANT_MOVE_OLD" != 0000 ]]; then
    echo "install.sh: --check nic neinstaluje; --autostart / --systemd / --desktop / --move-old-controller použij bez --check." >&2
    exit 1
fi
if [[ "$(id -u)" == 0 ]]; then
    echo "install.sh: nespouštěj jako root / přes sudo – spusť jako běžný uživatel, který sedí u Carvery." >&2
    exit 1
fi

MISSING=0
WARNINGS=0
APT_PKGS=()

ok()   { printf '  [ OK ]   %s\n' "$*"; }
info() { printf '  [info]   %s\n' "$*"; }
warn() { printf '  [POZOR]  %s\n' "$*"; WARNINGS=$((WARNINGS + 1)); }
miss() { printf '  [CHYBÍ]  %s\n' "$*"; MISSING=$((MISSING + 1)); }
head_() { printf '\n== %s\n' "$*"; }
need_apt() {
    local p q
    for p in "$@"; do
        for q in "${APT_PKGS[@]+"${APT_PKGS[@]}"}"; do [[ "$q" == "$p" ]] && continue 2; done
        APT_PKGS+=("$p")
    done
}
systemd_is_init() { [[ -d "$SYSTEMD_RUNDIR" ]]; }

# ------------------------------------------------------------------------------------------ checks

LDCONFIG_OUT=""
_ldconfig_load() {
    local ldc="${CARVERA_INSTALL_LDCONFIG:-}"
    if [[ -z "$ldc" ]]; then
        ldc="$(command -v ldconfig 2>/dev/null || true)"
        [[ -z "$ldc" && -x /sbin/ldconfig ]] && ldc=/sbin/ldconfig
        [[ -z "$ldc" && -x /usr/sbin/ldconfig ]] && ldc=/usr/sbin/ldconfig
    fi
    [[ -n "$ldc" ]] || return 1
    LDCONFIG_OUT="$("$ldc" -p 2>/dev/null || true)"
    [[ -n "$LDCONFIG_OUT" ]]
}
have_lib() { awk -v l="$1" '$1 == l { f = 1 } END { exit !f }' <<<"$LDCONFIG_OUT"; }

# lib_check LEVEL(miss|warn) SONAME APT_PACKAGE DESCRIPTION
lib_check() {
    if have_lib "$2"; then ok "$2 ($4)"
    elif [[ "$1" == miss ]]; then miss "$2 – $4 (balíček $3)"; need_apt "$3"
    else warn "$2 – $4 (doporučeno: balíček $3)"; need_apt "$3"
    fi
}

check_system() {
    head_ "Systém"
    if [[ -r /etc/os-release ]]; then
        # shellcheck source=/dev/null
        info "OS: $(. /etc/os-release && printf '%s' "${PRETTY_NAME:-?}")"
        # shellcheck source=/dev/null
        if ! (. /etc/os-release && [[ "${ID:-}" == debian || " ${ID_LIKE:-} " == *" debian "* ]]); then
            warn "není to Debian / MX Linux – názvy balíčků níže jsou pro Debian 13, ověř je."
        fi
    fi
    if systemd_is_init; then
        info "init: systemd (lze použít --systemd i --autostart)"
    else
        info "init: NENÍ systemd (např. MX Linux se sysvinit) – automatický start jen přes --autostart (XDG);"
        info "      deploy/carvera-web-*.sh to poznají samy a pracují s PID souborem."
    fi
    local c pkg
    for c in git curl flock setsid timeout ss; do
        case "$c" in flock|setsid) pkg=util-linux ;; timeout) pkg=coreutils ;; ss) pkg=iproute2 ;; *) pkg="$c" ;; esac
        if command -v "$c" >/dev/null 2>&1; then ok "$c"
        elif [[ "$c" == ss ]]; then warn "ss (kontrola obsazeného portu) – balíček $pkg"; need_apt "$pkg"
        else miss "$c (balíček $pkg)"; need_apt "$pkg"
        fi
    done
}

PY_OK=0
PYDEV_OK=0
# web_controller_version: Controller version installed in carvera_web/.venv (empty if none / broken venv)
web_controller_version() {
    venv_ok "$WEB_VENV" || return 0
    "$WEB_VENV/bin/python" -c 'import aiohttp, importlib.metadata as m; print(m.version("carvera-controller-community"))' \
        2>/dev/null || true
}
check_python() {
    head_ "Python"
    local v
    if ! command -v python3 >/dev/null 2>&1; then
        miss "python3"; need_apt python3 python3-venv python3-dev; return 0
    fi
    v="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
    case "$v" in
        3.9|3.1[0-3]) ok "python3 $v" ;;
        "") miss "python3 nejde spustit"; return 0 ;;
        *) warn "python3 $v – Controller $CONTROLLER_VERSION je ověřený s Pythonem 3.9–3.13 (vývoj: 3.13.5), ověř." ;;
    esac
    if python3 -c 'import venv, ensurepip' >/dev/null 2>&1; then
        ok "python3 -m venv (ensurepip)"; PY_OK=1
    else
        miss "modul venv/ensurepip (balíček python3-venv)"; need_apt python3-venv
    fi
    # Controller 2.3.0 needs pyquicklz, which has no wheel for Python 3.13 -> pip builds it (needs Python.h)
    local inc
    inc="$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["include"])' 2>/dev/null || true)"
    if [[ -n "$inc" && -f "$inc/Python.h" ]]; then
        ok "hlavičky Pythonu ($inc/Python.h) – pro sestavení pyquicklz"; PYDEV_OK=1
    elif [[ "$(web_controller_version)" == "$CONTROLLER_VERSION" ]]; then
        info "chybí ${inc:-?}/Python.h (balíček python3-dev) – Controller už je nainstalovaný, potřeba jen při přeinstalaci"
        need_apt python3-dev
    else
        miss "hlavičky Pythonu ${inc:-?}/Python.h (balíček python3-dev) – pip ze zdrojů sestavuje pyquicklz (Controller $CONTROLLER_VERSION)"
        need_apt python3-dev
    fi
}

check_libs() {
    head_ "Systémové knihovny (Kivy / Controller, PyQt6 GUI)"
    if ! _ldconfig_load; then
        warn "ldconfig není k dispozici – knihovny nekontroluji."
        return 0
    fi
    lib_check miss libGL.so.1 libgl1 "OpenGL pro okno Controlleru (Kivy)"
    lib_check warn libmtdev.so.1 libmtdev1t64 "Kivy multitouch (jinak jen varování v logu)"
    lib_check warn libhidapi-hidraw.so.0 libhidapi-hidraw0 "USB pendant WHB04 v Controlleru (volitelné)"
    if command -v xclip >/dev/null 2>&1 || command -v xsel >/dev/null 2>&1; then ok "xclip/xsel (schránka)"
    else warn "xclip ani xsel – kopírování ze schránky v Controlleru (doporučeno: balíček xclip)"; need_apt xclip
    fi
    if [[ "$WITH_GUI" == 1 ]]; then
        local spec so pkg
        for spec in libEGL.so.1:libegl1 libxcb-cursor.so.0:libxcb-cursor0 libxkbcommon-x11.so.0:libxkbcommon-x11-0 \
                    libxcb-icccm.so.4:libxcb-icccm4 libxcb-image.so.0:libxcb-image0 libxcb-keysyms.so.1:libxcb-keysyms1 \
                    libxcb-render-util.so.0:libxcb-render-util0 libxcb-shape.so.0:libxcb-shape0 libxcb-xkb.so.1:libxcb-xkb1; do
            so="${spec%%:*}"; pkg="${spec#*:}"
            lib_check miss "$so" "$pkg" "PyQt6 GUI (main.py); bez GUI použij --no-gui"
        done
    fi
}

# _conf_raw KEY: value of KEY from deploy/carvera-web.conf only (not the example), plain text parsing –
# never sourced/evaluated; optional leading `export `, surrounding quotes stripped. Empty when not set.
_conf_raw() {
    local line v=""
    [[ -f "$CONF" ]] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line#export }"
        [[ "$line" == "$1="* ]] || continue
        v="${line#"$1="}"
        v="${v%"${v##*[![:space:]]}"}"
        if [[ ${#v} -ge 2 && ( ( "$v" == \"*\" ) || ( "$v" == \'*\' ) ) ]]; then v="${v:1:${#v}-2}"; fi
    done < "$CONF"
    printf '%s' "$v"
}

check_pcb2gcode() {
    head_ "pcb2gcode (jen pro PCB joby; G-code joby ho nepotřebují)"
    # stejně jako hub (common.sh / systemd EnvironmentFile): PCB2GCODE z deploy/carvera-web.conf, jinak
    # z prostředí, jinak pcb2gcode z PATH
    local name src bin conf_val v
    conf_val="$(_conf_raw PCB2GCODE)"
    if [[ -n "$conf_val" && -n "${PCB2GCODE:-}" && "$conf_val" != "$PCB2GCODE" ]]; then
        info "  PCB2GCODE: hub použije hodnotu z carvera-web.conf ($conf_val); PCB2GCODE z prostředí ($PCB2GCODE) se ignoruje"
    fi
    if [[ -n "$conf_val" ]]; then name="$conf_val"; src="z carvera-web.conf"
    elif [[ -n "${PCB2GCODE:-}" ]]; then name="$PCB2GCODE"; src="prostředí"
    else name="pcb2gcode"; src="PATH"
    fi
    if [[ "$name" == */* ]]; then
        bin="$name"
        if [[ ! -f "$bin" || ! -x "$bin" ]]; then
            if [[ "$src" == "z carvera-web.conf" ]]; then
                miss "pcb2gcode: $bin (PCB2GCODE v deploy/carvera-web.conf) neexistuje nebo není spustitelný – oprav cestu (absolutní, bez \$HOME) nebo sestav pcb2gcode (deploy/INSTALL.md, krok 3)"
            else
                miss "pcb2gcode: $bin (PCB2GCODE z prostředí) neexistuje nebo není spustitelný – oprav cestu nebo sestav pcb2gcode (deploy/INSTALL.md, krok 3)"
            fi
            return 0
        fi
    else
        bin="$(command -v -- "$name" 2>/dev/null || true)"
        if [[ -z "$bin" ]]; then
            miss "$name není v PATH ani v PCB2GCODE (deploy/carvera-web.conf) – v Debianu 13 není balíček, sestav ze zdrojů (deploy/INSTALL.md, krok 3)"
            info "  balíčky pro sestavení: sudo apt install cmake pkgconf libboost-program-options-dev gerbv libgtk2.0-dev librsvg2-dev libgeos-dev libgeos++-dev"
            info "  po instalaci do ~/.local zapiš do deploy/carvera-web.conf plnou cestu: PCB2GCODE=$HOME/.local/bin/pcb2gcode"
            return 0
        fi
    fi
    if command -v timeout >/dev/null 2>&1; then
        v="$(timeout 10 "$bin" --version 2>/dev/null | head -n 1 || true)"
    else
        v="$("$bin" --version 2>/dev/null | head -n 1 || true)"
    fi
    if [[ "$v" == "$PCB2GCODE_TESTED" ]]; then ok "pcb2gcode $v ($bin, $src)"
    elif [[ -n "$v" ]]; then warn "pcb2gcode $v ($bin, $src) – testováno s $PCB2GCODE_TESTED, ověř na testovací desce."
    else miss "$bin --version selhal (chybí knihovny? spusť ho ručně)"; return 0
    fi
    if [[ "$src" == "z carvera-web.conf" ]] && ! command -v pcb2gcode >/dev/null 2>&1; then
        info "  pcb2gcode není v PATH – v terminálu ho napiš celou cestou ($bin); hubu to nevadí (čte PCB2GCODE z carvera-web.conf)"
    fi
}

check_serial() {
    head_ "Sériový port (USB kabel ke Carveře)"
    local user groups_now
    user="$(id -un)"
    groups_now=" $(id -nG) "
    if [[ "$groups_now" == *" dialout "* ]]; then
        ok "uživatel $user je ve skupině dialout"
    elif getent group dialout 2>/dev/null | awk -F: -v u="$user" '{ n = split($4, a, ","); for (i = 1; i <= n; i++) if (a[i] == u) f = 1 } END { exit !f }'; then
        miss "$user je v dialout, ale tato relace o tom ještě neví – odhlas se a znovu přihlas (nebo restartuj)"
    else
        miss "$user není ve skupině dialout – spusť: sudo usermod -aG dialout $user  (pak odhlásit / přihlásit)"
    fi
    local dev found=0
    for dev in /dev/ttyUSB* /dev/ttyACM*; do
        [[ -e "$dev" ]] || continue
        found=1
        info "nalezeno $dev ($(stat -c '%U:%G %A' "$dev" 2>/dev/null || echo '?')) – jen informace, port neotevírám"
    done
    [[ "$found" == 1 ]] || info "žádné /dev/ttyUSB* – Carvera není připojená / zapnutá (pro instalaci nevadí)"
    if command -v brltty >/dev/null 2>&1; then
        warn "je nainstalovaný brltty – na některých systémech zabírá převodník CH340 (ttyUSB zmizí);"
        warn "  pokud Controller port nevidí, ověř 'sudo dmesg | grep -i -e ch34 -e brltty' (viz INSTALL.md)."
    fi
    # who holds a serial port open (fd symlinks in /proc via find -lname; the device itself is never opened)
    local fd target pid
    while IFS= read -r fd; do
        target="$(readlink "$fd" 2>/dev/null)" || continue
        pid="${fd#/proc/}"; pid="${pid%%/*}"
        warn "$target drží otevřený proces $pid: $(_cmdline "$pid") – na port smí jen jeden program."
    done < <(find /proc/[0-9]*/fd -maxdepth 1 \( -lname '/dev/ttyUSB*' -o -lname '/dev/ttyACM*' \) 2>/dev/null || true)
}

_cmdline() { tr '\0' ' ' 2>/dev/null < "/proc/$1/cmdline" | cut -c1-160; }

check_processes() {
    head_ "Běžící Controller / hub"
    local p cmd old=0
    while read -r p cmd; do
        [[ "$p" == "$$" || -z "$cmd" ]] && continue
        cmd="${cmd:0:160}"
        if [[ "$cmd" == *"-m carvera_web.launcher"* ]]; then
            info "hub (carvera_web.launcher) už běží: PID $p – změny se projeví po deploy/carvera-web-restart.sh"
            continue
        fi
        [[ "$cmd" == *carvera_web* || "$cmd" == *install.sh* ]] && continue
        if [[ "${cmd,,}" =~ carvera[\ _-]?controller ]]; then
            warn "běží jiný (starý?) Carvera Controller: PID $p: $cmd"
            old=1
        fi
    done < <(ps -eo pid=,args= 2>/dev/null || true)
    if [[ "$old" == 1 ]]; then
        warn "  Před prvním spuštěním hubu ho zavři (a vypni jeho autostart) – USB port smí mít jen jeden program."
    else
        ok "žádný jiný Carvera Controller neběží"
    fi
    if command -v ss >/dev/null 2>&1; then
        local port
        port="$(_conf_value CARVERA_WEB_PORT 8765)"
        if [[ -n "$(ss -Hltn "sport = :$port" 2>/dev/null || true)" ]]; then
            info "na portu $port už něco poslouchá (běžící hub?) – kontroluji jen seznam soketů, nepřipojuji se"
        fi
    fi
}

# _conf_value KEY DEFAULT: value from deploy/carvera-web.conf (or the example), without sourcing it
_conf_value() {
    local f v=""
    for f in "$CONF" "$CONF_EXAMPLE"; do
        [[ -f "$f" ]] || continue
        v="$(sed -n "s/^$1=//p" "$f" | tail -n 1)"
        break
    done
    printf '%s' "${v:-$2}"
}

check_autostart() {
    head_ "Automatický start"
    local f
    shopt -s nullglob
    for f in "$AUTOSTART_DIR"/*.desktop /etc/xdg/autostart/*.desktop; do
        [[ "$(basename "$f")" == carvera-web.desktop ]] && continue
        if grep -qiE 'carvera[ _-]?controller' "$f" 2>/dev/null; then
            if [[ "$f" == /etc/* ]]; then
                warn "systémový autostart starého Controlleru: $f – vypni ho v Nastavení relace a spouštění (Session and Startup)"
            else
                warn "autostart starého Controlleru: $f – vypni ho (Hidden=true nebo smaž soubor, viz INSTALL.md)"
            fi
        fi
    done
    shopt -u nullglob
    f="$AUTOSTART_DIR/carvera-web.desktop"
    if [[ -e "$f" ]]; then
        if grep -qF "Exec=$REPO_ROOT/deploy/carvera-web-start.sh" "$f"; then ok "XDG autostart hubu: $f"
        else warn "$f nespouští $REPO_ROOT/deploy/carvera-web-start.sh – přegeneruj: deploy/install.sh --autostart"
        fi
    else
        info "XDG autostart hubu není nainstalovaný (deploy/install.sh --autostart)"
    fi
    f="$SYSTEMD_USER_DIR/$UNIT_NAME"
    if [[ -e "$f" ]]; then
        if systemd_is_init; then info "systemd --user jednotka: $f"
        else warn "$f existuje, ale systemd tu neběží – jednotka se nepoužije (použij --autostart)"
        fi
    fi
    local n dd
    dd="$(desktop_dir)"
    for n in "${LAUNCHERS[@]}"; do
        f="$dd/$n"
        if [[ ! -e "$f" ]]; then info "ikona $n na ploše ($dd) chybí (deploy/install.sh --desktop)"
        elif grep -qF "Exec=$REPO_ROOT/deploy/carvera-web-gui.sh" "$f"; then ok "ikona na ploše: $f"
        else warn "$f nespouští $REPO_ROOT/deploy/carvera-web-gui.sh – přegeneruj: deploy/install.sh --desktop"
        fi
    done
    while IFS= read -r f; do
        info "na ploše je starý Controller: $f (přesune deploy/install.sh --move-old-controller)"
    done < <(old_controller_files)
}

# Desktop directory of the user (xdg-user-dir DESKTOP, e.g. ~/Plocha), fallback ~/Desktop.
desktop_dir() {
    local d=""
    if command -v xdg-user-dir >/dev/null 2>&1; then d="$(xdg-user-dir DESKTOP 2>/dev/null || true)"; fi
    d="${d%/}"
    if [[ -z "$d" || "$d" == "${HOME%/}" ]]; then d="$HOME/Desktop"; fi
    printf '%s' "$d"
}

# AppImages of the old Carvera Controller on the desktop (xdg desktop dir and ~/Desktop), one per line.
old_controller_files() {
    local d f seen=" "
    shopt -s nullglob nocaseglob
    for d in "$(desktop_dir)" "$HOME/Desktop"; do
        [[ -d "$d" ]] || continue
        for f in "$d"/carvera*controller*.appimage; do
            [[ -f "$f" && ! -L "$f" ]] || continue
            [[ "$seen" == *" $(readlink -f "$f") "* ]] && continue
            seen+="$(readlink -f "$f") "
            printf '%s\n' "$f"
        done
    done
    shopt -u nullglob nocaseglob
}

check_kivy_config() {
    head_ "Konfigurace Controlleru (~/.kivy)"
    local d="${KIVY_HOME:-$HOME/.kivy}"
    if [[ -n "${KIVY_HOME:-}" ]]; then
        warn "je nastavené KIVY_HOME=$KIVY_HOME – hub pak použije tuto konfiguraci, ne ~/.kivy (záměr?)"
    fi
    if [[ -f "$d/config.ini" ]]; then
        info "$d/config.ini existuje – sdílí ho starý i nový Controller; zálohuj: cp -a $d $d.zaloha-\$(date +%F)"
        local ar
        ar="$(sed -n 's/^auto_reconnect_enabled *= *//p' "$d/config.ini" | head -n 1)"
        info "auto_reconnect_enabled = ${ar:-(není, výchozí 1)} – Controller se po startu sám připojí ke stroji"
        if [[ "${ar,,}" =~ ^(0|false|no|off)$ ]]; then
            warn "auto_reconnect_enabled je vypnuté – po autostartu / restartu se Controller ke stroji sám nepřipojí"
            warn "  (Controller: Nastavení → Controller → Auto-Reconnection = zapnuto)"
        fi
        local rm ud
        rm="$(sed -n 's/^reconnect_method *= *//p' "$d/config.ini" | head -n 1)"
        ud="$(sed -n 's/^usb_device_id *= *//p' "$d/config.ini" | head -n 1)"
        if [[ "${rm,,}" == usb ]]; then
            ok "reconnect_method = usb (po startu se Controller připojí přes USB)"
        else
            warn "reconnect_method = ${rm:-(není, výchozí wifi)} – po autostartu / restartu se Controller přes USB sám NEpřipojí."
            warn "  V Controlleru: Nastavení (ozubené kolo) → Controller → Preferred reconnection method = usb"
        fi
        if [[ -n "$ud" ]]; then ok "usb_device_id = $ud (zapamatovaný USB převodník stroje)"
        else info "usb_device_id je prázdné – připoj se v Controlleru jednou ručně přes USB, Controller si ho zapamatuje"
        fi
    else
        info "$d/config.ini zatím neexistuje (vytvoří ho Controller při prvním startu)"
    fi
}

# venv_python VENV: prints the python path if the venv is usable
venv_ok() { [[ -x "$1/bin/python" ]] && "$1/bin/python" -c 'pass' >/dev/null 2>&1; }

check_venvs() {
    head_ "Python prostředí (venv)"
    local v
    if venv_ok "$WEB_VENV"; then
        v="$(web_controller_version)"
        if [[ "$v" == "$CONTROLLER_VERSION" ]]; then ok "carvera_web/.venv: Controller $v + aiohttp"
        else miss "carvera_web/.venv: Controller ${v:-chybí} (potřeba $CONTROLLER_VERSION) – spusť deploy/install.sh"
        fi
    elif [[ -e "$WEB_VENV" ]]; then
        miss "carvera_web/.venv je rozbitý (zkopírovaný odjinud?) – smaž ho (rm -rf carvera_web/.venv) a spusť deploy/install.sh"
    else
        miss "carvera_web/.venv neexistuje – vytvoří ho deploy/install.sh"
    fi
    [[ "$WITH_GUI" == 1 ]] || { info ".venv (GUI) přeskočeno (--no-gui)"; return 0; }
    if venv_ok "$GUI_VENV"; then
        v="$("$GUI_VENV/bin/python" -c 'import PyQt6.QtCore, pytest; print("ok")' 2>/dev/null || true)"
        if [[ "$v" == ok ]]; then ok ".venv: PyQt6 + pytest"
        else miss ".venv: chybí PyQt6 / pytest – spusť deploy/install.sh"
        fi
    elif [[ -e "$GUI_VENV" ]]; then
        miss ".venv je rozbitý – smaž ho (rm -rf .venv) a spusť deploy/install.sh"
    else
        miss ".venv neexistuje – vytvoří ho deploy/install.sh"
    fi
}

check_files() {
    head_ "Soubory v repozitáři"
    if [[ -f "$CONF" ]]; then
        ok "deploy/carvera-web.conf (host $(_conf_value CARVERA_WEB_HOST 127.0.0.1), port $(_conf_value CARVERA_WEB_PORT 8765))"
    else
        info "deploy/carvera-web.conf chybí – install.sh ho vytvoří z carvera-web.conf.example"
    fi
    if [[ -f "$REPO_ROOT/tool_library.json" ]]; then ok "tool_library.json"
    else info "tool_library.json chybí – install.sh ho obnoví z gitu"
    fi
    if [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then ok "grafická relace (DISPLAY=${DISPLAY:-} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-})"
    else warn "bez grafické relace (DISPLAY) – Controller je GUI, spouštěj ho z přihlášené plochy"
    fi
}

run_checks() {
    check_system
    check_python
    check_libs
    check_pcb2gcode
    check_serial
    check_processes
    check_autostart
    check_kivy_config
    check_venvs
    check_files
}

summary() {
    head_ "Souhrn"
    if [[ ${#APT_PKGS[@]} -gt 0 ]]; then
        echo "  Systémové balíčky nainstaluj sám (skript sudo nepoužívá):"
        echo "    sudo apt update && sudo apt install ${APT_PKGS[*]}"
    fi
    if [[ "$MISSING" -gt 0 ]]; then
        echo "  Chybí povinných položek: $MISSING (výše [CHYBÍ]); varování: $WARNINGS."
    else
        echo "  Vše povinné je v pořádku; varování: $WARNINGS."
    fi
}

# ------------------------------------------------------------------------------------------ install

pip_install() {
    local venv="$1"; shift
    echo "  $venv/bin/python -m pip install $*"
    if ! "$venv/bin/python" -m pip install --disable-pip-version-check "$@"; then
        echo "install.sh: pip install do $venv selhal (výpis výše). Oprav příčinu (internet, chybějící" >&2
        echo "            systémový balíček) a spusť deploy/install.sh znovu – je idempotentní." >&2
        exit 1
    fi
}

make_venv() {
    local venv="$1" label="$2"
    if venv_ok "$venv"; then
        echo "  $label: venv existuje, jen doinstaluji / sjednotím verze"
        return 0
    fi
    if [[ -e "$venv" ]]; then
        echo "install.sh: $venv existuje, ale nefunguje (zkopírovaný z jiného stroje?). Smaž ho ručně: rm -rf '$venv'" >&2
        return 1
    fi
    echo "  $label: python3 -m venv $venv"
    python3 -m venv "$venv"
}

safe_path() { [[ "$1" =~ ^[A-Za-z0-9_./@+:-]+$ ]]; }

install_autostart() {
    head_ "XDG autostart"
    if ! safe_path "$REPO_ROOT"; then
        echo "install.sh: cesta k repozitáři '$REPO_ROOT' obsahuje mezery / zvláštní znaky – v Exec= .desktop" >&2
        echo "            by ji bylo nutné escapovat. Přesuň repozitář (např. ~/CarveraPCBWorkflow)." >&2
        return 1
    fi
    mkdir -p "$AUTOSTART_DIR"
    local dst="$AUTOSTART_DIR/carvera-web.desktop" tmp
    tmp="$(mktemp "$AUTOSTART_DIR/.carvera-web.desktop.XXXXXX")"
    {
        echo "# Vygenerováno deploy/install.sh --autostart z $DESKTOP_TEMPLATE"
        sed -e "s|^Exec=.*|Exec=$REPO_ROOT/deploy/carvera-web-start.sh --autostart|" \
            -e "s|^Icon=.*/deploy/icons/|Icon=$REPO_ROOT/deploy/icons/|" "$DESKTOP_TEMPLATE"
    } > "$tmp"
    [[ -L "$dst" ]] && rm -f "$dst"
    mv -f "$tmp" "$dst"
    chmod 644 "$dst"
    echo "  $dst -> $REPO_ROOT/deploy/carvera-web-start.sh (po příštím přihlášení; teď nic nespouštím)"
    if [[ -e "$SYSTEMD_USER_DIR/graphical-session.target.wants/$UNIT_NAME" ]]; then
        echo "  POZOR: je povolená i systemd jednotka $UNIT_NAME – použij jen jednu variantu:" >&2
        echo "         systemctl --user disable $UNIT_NAME" >&2
    fi
}

# Mark a desktop launcher as trusted (best effort, never fails the install): executable bit (Xfce 4.18+,
# GNOME) + gio metadata (Xfce: metadata::xfce-exe-checksum = sha256 of the file; GNOME: metadata::trusted).
trust_launcher() {
    local f="$1" sum bus
    chmod 755 "$f"
    if ! command -v gio >/dev/null 2>&1; then
        echo "  (gio chybí – Xfce se při prvním spuštění zeptá: zvol \"Označit jako spustitelné\")"
        return 0
    fi
    sum="$(sha256sum "$f" 2>/dev/null | cut -d' ' -f1)" || return 0
    bus="${DBUS_SESSION_BUS_ADDRESS:-}"
    if [[ -z "$bus" && -S "/run/user/$(id -u)/bus" ]]; then bus="unix:path=/run/user/$(id -u)/bus"; fi
    if [[ -n "$sum" ]] && DBUS_SESSION_BUS_ADDRESS="$bus" timeout 10 gio set -t string "$f" \
            metadata::xfce-exe-checksum "$sum" >/dev/null 2>&1; then
        DBUS_SESSION_BUS_ADDRESS="$bus" timeout 10 gio set -t string "$f" metadata::trusted true >/dev/null 2>&1 || true
        echo "  důvěryhodná: $f"
    else
        echo "  (gio set selhal – Xfce se při prvním spuštění $f zeptá: zvol \"Označit jako spustitelné\")"
    fi
    return 0
}

install_desktop() {
    head_ "Ikony na ploše a v menu"
    if ! safe_path "$REPO_ROOT"; then
        echo "install.sh: cesta k repozitáři '$REPO_ROOT' obsahuje mezery / zvláštní znaky – přesuň repozitář." >&2
        return 1
    fi
    local dd n dir dst tmp
    dd="$(desktop_dir)"
    mkdir -p "$dd" "$APPS_DIR"
    for n in "${LAUNCHERS[@]}"; do
        for dir in "$dd" "$APPS_DIR"; do
            dst="$dir/$n"
            tmp="$(mktemp "$dir/.$n.XXXXXX")"
            {
                echo "# Vygenerováno deploy/install.sh --desktop z $REPO_ROOT/deploy/$n"
                sed -e "s|^Exec=[^ ]*/deploy/|Exec=$REPO_ROOT/deploy/|" \
                    -e "s|^Icon=.*/deploy/icons/|Icon=$REPO_ROOT/deploy/icons/|" "$REPO_ROOT/deploy/$n"
            } > "$tmp"
            [[ -L "$dst" ]] && rm -f "$dst"
            mv -f "$tmp" "$dst"
            chmod 644 "$dst"
            if [[ "$dir" == "$dd" ]]; then trust_launcher "$dst"; else echo "  menu: $dst"; fi
        done
    done
    echo "  plocha: $dd (Carvera HUB, Carvera HUB – restartovat, Carvera HUB – zastavit)"
}

# Is there a process (other than this script) whose command line contains $1?
_process_mentions() {
    local p cmd
    while read -r p cmd; do
        [[ "$p" == "$$" ]] && continue
        [[ "$cmd" == *"$1"* ]] && return 0
    done < <(ps -eo pid=,args= 2>/dev/null || true)
    return 1
}

move_old_controller() {
    head_ "Starý Carvera Controller z plochy"
    local f name dst moved=0 refs
    while IFS= read -r f; do
        name="$(basename "$f")"
        dst="$OLD_CONTROLLER_DIR/$name"
        if _process_mentions "$name"; then
            echo "  POZOR: $name právě běží – nepřesouvám ho. Zavři ho a spusť install.sh znovu." >&2
            continue
        fi
        if [[ -e "$dst" ]]; then
            echo "  POZOR: $dst už existuje – $f nechávám na místě (nic nepřepisuji)." >&2
            continue
        fi
        mkdir -p "$OLD_CONTROLLER_DIR"
        mv -n -- "$f" "$dst"
        if [[ -e "$dst" && ! -e "$f" ]]; then
            echo "  přesunuto: $f -> $dst"
            moved=1
            refs="$(grep -lsF -- "$f" "$AUTOSTART_DIR"/*.desktop "$APPS_DIR"/*.desktop "$(desktop_dir)"/*.desktop \
                "$HOME/Desktop"/*.desktop 2>/dev/null | sort -u || true)"
            [[ -z "$refs" ]] || echo "  POZOR: na původní cestu $f odkazuje: ${refs//$'\n'/, } – uprav cestu nebo ho skryj." >&2
        else
            echo "  POZOR: přesun $f se nepovedl – nechávám ho na místě." >&2
        fi
    done < <(old_controller_files)
    if [[ "$moved" == 0 ]]; then
        echo "  na ploše žádný starý Controller (carvera*controller*.AppImage) k přesunu není"
        return 0
    fi
    echo "  Nic jsem nesmazal. Nouzově (jen když hub NEběží – USB port smí mít jen jeden program):"
    echo "    ikona \"Carvera HUB – zastavit\" (nebo deploy/carvera-web-stop.sh), pak spusť $OLD_CONTROLLER_DIR/<AppImage>."
    echo "  Starý Controller NIKDY nespouštěj současně s hubem. Zpět na plochu: mv $OLD_CONTROLLER_DIR/*.appimage $(desktop_dir)/"
}

install_systemd() {
    head_ "systemd --user jednotka"
    if ! systemd_is_init; then
        echo "install.sh: systemd tu neběží jako init (PID 1) – jednotka by se nikdy nespustila." >&2
        echo "            Použij XDG autostart: deploy/install.sh --autostart" >&2
        return 1
    fi
    if ! safe_path "$REPO_ROOT"; then
        echo "install.sh: cesta k repozitáři '$REPO_ROOT' obsahuje mezery / zvláštní znaky – přesuň repozitář." >&2
        return 1
    fi
    mkdir -p "$SYSTEMD_USER_DIR"
    local dst="$SYSTEMD_USER_DIR/$UNIT_NAME" tmp
    tmp="$(mktemp "$SYSTEMD_USER_DIR/.carvera-web.service.XXXXXX")"
    {
        echo "# Vygenerováno deploy/install.sh --systemd z $UNIT_TEMPLATE"
        sed -e "s|%h/Documents/CarveraPCB/CarveraPCBWorkflow|$REPO_ROOT|g" "$UNIT_TEMPLATE"
    } > "$tmp"
    [[ -L "$dst" ]] && rm -f "$dst"
    mv -f "$tmp" "$dst"
    chmod 644 "$dst"
    echo "  $dst"
    systemctl --user daemon-reload
    # enable only (starts with the next graphical login); never --now: that would start the Controller
    systemctl --user enable "$UNIT_NAME"
    echo "  jednotka povolená, NEspuštěná (spustí se po příštím přihlášení nebo deploy/carvera-web-start.sh)"
    if [[ -e "$AUTOSTART_DIR/carvera-web.desktop" ]]; then
        echo "  POZOR: existuje i $AUTOSTART_DIR/carvera-web.desktop – použij jen jednu variantu (smaž ho)." >&2
    fi
}

do_install() {
    head_ "Instalace"
    if [[ "$PY_OK" != 1 ]]; then
        echo "install.sh: chybí python3 s modulem venv – nejdřív nainstaluj systémové balíčky (viz Souhrn)." >&2
        summary
        exit 1
    fi
    # conf + tool library first: they must not depend on pip succeeding
    if [[ -f "$CONF" ]]; then
        echo "  deploy/carvera-web.conf existuje – neměním"
    else
        cp "$CONF_EXAMPLE" "$CONF"
        echo "  vytvořen deploy/carvera-web.conf (jen tento notebook: 127.0.0.1:8765; LAN viz INSTALL.md)"
    fi
    if [[ -f "$REPO_ROOT/tool_library.json" ]]; then
        echo "  tool_library.json existuje – neměním"
    elif git -C "$REPO_ROOT" cat-file -e HEAD:tool_library.json 2>/dev/null; then
        git -C "$REPO_ROOT" show HEAD:tool_library.json > "$REPO_ROOT/tool_library.json"
        echo "  tool_library.json obnoven z gitu (výchozí knihovna nástrojů)"
    else
        echo "  POZOR: tool_library.json chybí a v gitu není – knihovnu nastav na webu (záložka Nástroje)" >&2
    fi
    if [[ "$PYDEV_OK" != 1 && "$(web_controller_version)" != "$CONTROLLER_VERSION" ]]; then
        echo "install.sh: chybí hlavičky Pythonu (Python.h) – Controller $CONTROLLER_VERSION potřebuje sestavit pyquicklz." >&2
        echo "            Nainstaluj: sudo apt install python3-dev  a spusť deploy/install.sh znovu." >&2
        summary
        exit 1
    fi
    make_venv "$WEB_VENV" "carvera_web/.venv"
    pip_install "$WEB_VENV" -r "$REPO_ROOT/carvera_web/requirements.txt" -c "$REPO_ROOT/deploy/constraints-web.txt"
    if [[ "$WITH_GUI" == 1 ]]; then
        make_venv "$GUI_VENV" ".venv"
        pip_install "$GUI_VENV" -r "$REPO_ROOT/requirements.txt" -r "$REPO_ROOT/requirements-dev.txt" \
            -c "$REPO_ROOT/deploy/constraints-gui.txt"
    fi
    if [[ "$WANT_AUTOSTART" == 1 ]]; then install_autostart; fi
    if [[ "$WANT_SYSTEMD" == 1 ]]; then install_systemd; fi
    if [[ "$WANT_DESKTOP" == 1 ]]; then install_desktop; fi
    if [[ "$WANT_MOVE_OLD" == 1 ]]; then move_old_controller; fi
}

# ------------------------------------------------------------------------------------------ main

echo "CarveraPCBWorkflow: $REPO_ROOT ($([[ "$MODE" == check ]] && echo 'jen kontrola, nic neměním' || echo instalace))"
run_checks

if [[ "$MODE" == check ]]; then
    summary
    [[ "$MISSING" -eq 0 ]] || exit 1
    exit 0
fi

do_install
echo
echo "======== Kontrola po instalaci"
MISSING=0; WARNINGS=0; APT_PKGS=()
run_checks
summary
echo
echo "Hub ani Controller jsem NESPUSTIL. První spuštění (připojí se ke Carveře!): deploy/carvera-web-start.sh"
echo "(nebo ikona \"Carvera HUB\" na ploše po deploy/install.sh --desktop)"
echo "– postup a co čekat viz deploy/INSTALL.md, krok 7."
[[ "$MISSING" -eq 0 ]] || exit 1
