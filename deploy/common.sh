# shellcheck shell=bash
# shellcheck source-path=SCRIPTDIR
# Shared code for carvera-web-{start,stop,restart}.sh (sourced, not executed).
#
# Configuration (all optional), in this order of precedence:
#   command line (--port, --pid-file, ...)  >  environment  >  deploy/carvera-web.conf  >  defaults
#   CARVERA_WEB_PORT (8765), CARVERA_WEB_HOST (127.0.0.1), CARVERA_WEB_ALLOW_HOSTS,
#   CARVERA_WEB_CHECK_HOST (127.0.0.1), CARVERA_WEB_CONF (deploy/carvera-web.conf),
#   CARVERA_WEB_PID_FILE (carvera_web/run/launcher.pid), CARVERA_WEB_LOG_DIR (carvera_web/logs),
#   CARVERA_WEB_PYTHON (carvera_web/.venv/bin/python), CARVERA_WEB_UNIT (carvera-web.service),
#   CARVERA_WEB_TERM_TIMEOUT (15), CARVERA_WEB_ALLOW_FAKE (tests only),
#   CARVERA_WEB_SYSTEMD_RUNDIR (/run/systemd/system; tests: simulate a host without systemd),
#   CARVERA_WEB_X11_DIR (/tmp/.X11-unix; X sockets for the display fallback without systemd),
#   CARVERA_WEB_AUTOSTART_DELAY (3) / CARVERA_WEB_DISPLAY_WAIT (60): start --autostart only (seconds),
#   CARVERA_WEB_OPEN_URL (http://localhost:<port>): what carvera-web-gui.sh open shows in the browser
# --port / --pid-file on the command line imply --no-systemd.
# Hosts where PID 1 is not systemd (e.g. MX Linux with sysvinit): the systemd --user unit is never
# used, everything works with the PID file (XDG autostart / manual start) - automatically.
#
# Exit codes: 0 OK | 1 chyba / odmítnuto (cizí proces na portu, fake server, volby) |
#             2 odmítnuto (stroj pracuje, použij --force) |
#             3 stav nelze ověřit (web neodpovídá / neplatná odpověď) | 4 proces nejde zastavit

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF_FILE="${CARVERA_WEB_CONF:-$REPO_ROOT/deploy/carvera-web.conf}"
if [[ -f "$CONF_FILE" ]]; then
    # only fill in what the environment did not set
    _saved_env="$(declare -px 2>/dev/null | grep -E '^declare -x CARVERA_WEB_' || true)"
    set -a
    # shellcheck source=/dev/null
    . "$CONF_FILE"
    set +a
    eval "$_saved_env"
    unset _saved_env
fi

PORT="${CARVERA_WEB_PORT:-8765}"
CHECK_HOST="${CARVERA_WEB_CHECK_HOST:-127.0.0.1}"
PID_FILE="${CARVERA_WEB_PID_FILE:-$REPO_ROOT/carvera_web/run/launcher.pid}"
LOG_DIR="${CARVERA_WEB_LOG_DIR:-$REPO_ROOT/carvera_web/logs}"
VENV_PY="$REPO_ROOT/carvera_web/.venv/bin/python"
PY="${CARVERA_WEB_PYTHON:-$VENV_PY}"
UNIT="${CARVERA_WEB_UNIT:-carvera-web.service}"
SYSTEMD_RUNDIR="${CARVERA_WEB_SYSTEMD_RUNDIR:-/run/systemd/system}"
X11_DIR="${CARVERA_WEB_X11_DIR:-/tmp/.X11-unix}"
# Python for the safety check only (stdlib): the venv one if present, else the system python3.
if [[ -x "$VENV_PY" ]]; then CHECK_PY="$VENV_PY"; else CHECK_PY="$(command -v python3 || true)"; fi
CHECK_SCRIPT="$REPO_ROOT/deploy/safety_check.py"
FORCE=0
DRY_RUN=0
USE_SYSTEMD=auto
STOP_TIMEOUT=30
TERM_TIMEOUT="${CARVERA_WEB_TERM_TIMEOUT:-15}"
START_TIMEOUT=60
EXTRA_ARGS=()
CHILD_PID=""
AUTOSTART=0

say() { printf 'carvera-web: %s\n' "$*"; }
err() { printf 'carvera-web: %s\n' "$*" >&2; }

usage_common() {
    cat <<'USAGE'
Volby:
  --port N         port webu (výchozí 8765 / CARVERA_WEB_PORT); zadáno na příkazové řádce => --no-systemd
  --pid-file F     PID soubor launcheru (výchozí carvera_web/run/launcher.pid); na příkazové řádce => --no-systemd
  --force          nekontrolovat stav stroje (může přerušit spojení Controlleru se strojem!)
  --dry-run        jen zkontrolovat a vypsat, co by se udělalo; nic nezastaví ani nespustí
  --no-systemd     ignorovat systemd --user jednotku, pracovat přímo s procesem (PID soubor)
  --timeout S      jak dlouho čekat na ukončení po SIGINT (celé sekundy, výchozí 30)
  -- ARGY          (jen start/restart) další argumenty pro launcher, např. -- --host 0.0.0.0
USAGE
}

_need_value() {
    [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || { err "volba $1 potřebuje hodnotu"; usage >&2; exit 1; }
}

# _int_in VALUE MIN MAX: VALUE is a decimal integer in [MIN, MAX]
_int_in() {
    [[ "$1" =~ ^[0-9]{1,6}$ ]] || return 1
    (( 10#$1 >= $2 && 10#$1 <= $3 ))
}

parse_args() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --port) _need_value "$@"; PORT="$2"; USE_SYSTEMD=no; shift 2 ;;
            --port=*) PORT="${1#*=}"; USE_SYSTEMD=no; shift ;;
            --pid-file) _need_value "$@"; PID_FILE="$2"; USE_SYSTEMD=no; shift 2 ;;
            --pid-file=*) PID_FILE="${1#*=}"; USE_SYSTEMD=no; shift ;;
            --force) FORCE=1; shift ;;
            --dry-run) DRY_RUN=1; shift ;;
            --no-systemd) USE_SYSTEMD=no; shift ;;
            --timeout) _need_value "$@"; STOP_TIMEOUT="$2"; shift 2 ;;
            --timeout=*) STOP_TIMEOUT="${1#*=}"; shift ;;
            --autostart) AUTOSTART=1; shift ;;  # XDG autostart entry: log file, wait for the display
            -h|--help) usage; exit 0 ;;
            --) shift; EXTRA_ARGS=("$@"); break ;;
            *) err "neznámá volba: $1"; usage >&2; exit 1 ;;
        esac
    done
    _int_in "$PORT" 1 65535 || { err "neplatný port: $PORT"; exit 1; }
    _int_in "$STOP_TIMEOUT" 1 3600 || { err "neplatný --timeout: $STOP_TIMEOUT (celé sekundy 1–3600)"; exit 1; }
    _int_in "$TERM_TIMEOUT" 1 3600 || { err "neplatné CARVERA_WEB_TERM_TIMEOUT: $TERM_TIMEOUT"; exit 1; }
    PORT=$((10#$PORT)); STOP_TIMEOUT=$((10#$STOP_TIMEOUT)); TERM_TIMEOUT=$((10#$TERM_TIMEOUT))
    [[ -n "$CHECK_PY" ]] || { err "chybí python3 pro kontrolu stavu ($VENV_PY ani python3 v PATH)"; exit 1; }
    if [[ "$USE_SYSTEMD" == auto ]] && ! systemd_is_init; then
        USE_SYSTEMD=no
        say "systemd neběží jako init (PID 1) – jednotku $UNIT nepoužívám, pracuji přímo s procesem (PID soubor)."
    fi
}

# Is systemd the init system (PID 1)? Same test as sd_booted(3). Without it there is no user manager:
# `systemctl --user` fails or (with shims) does something unexpected, so it is not used at all.
systemd_is_init() { [[ -d "$SYSTEMD_RUNDIR" ]]; }

# The launcher's python must exist: never fall back to some other interpreter (missing deps,
# wrong Controller version).
require_py() {
    [[ -x "$PY" ]] && return 0
    err "python launcheru $PY neexistuje / není spustitelný – vytvoř venv podle carvera_web/README.md (nebo nastav CARVERA_WEB_PYTHON)."
    return 1
}

base_url() { printf 'http://%s:%s' "$CHECK_HOST" "$PORT"; }

# Does anything listen on CHECK_HOST:PORT (HTTP or not)?
port_in_use() {
    timeout 2 bash -c 'exec 3<>"/dev/tcp/$1/$2"' _ "$CHECK_HOST" "$PORT" 2>/dev/null
}

# Is the process command line ours? Exact argv tokens "-m carvera_web.launcher" or
# "-m carvera_web.fake_server" (no substring matching).
_cmdline_ours() {
    local pid="$1" prev="" a
    [[ -r "/proc/$pid/cmdline" ]] || return 1
    while IFS= read -r -d '' a; do
        if [[ "$prev" == "-m" && ( "$a" == carvera_web.launcher || "$a" == carvera_web.fake_server ) ]]; then
            return 0
        fi
        prev="$a"
    done < "/proc/$pid/cmdline"
    return 1
}

# Does process $1 hold the PID file open (it keeps it open + flock-ed for its whole lifetime)?
_holds_pid_file() {
    local pid="$1" want fd
    want="$(readlink -f -- "$PID_FILE" 2>/dev/null)" || return 1
    for fd in /proc/"$pid"/fd/*; do
        [[ "$(readlink -- "$fd" 2>/dev/null)" == "$want" ]] && return 0
    done
    return 1
}

# PID of the running launcher, or nothing. Running = PID file exists, is flock-ed, and the PID in it
# is a live process with our command line that holds that very file open (a stale PID file after a
# crash is not locked; an old PID still in the file during a new owner's startup does not hold it).
running_pid() {
    [[ -f "$PID_FILE" ]] || return 1
    local pid
    pid="$(head -c 32 "$PID_FILE" 2>/dev/null | tr -dc '0-9')"
    [[ -n "$pid" ]] || return 1
    if flock -n "$PID_FILE" true 2>/dev/null; then
        return 1  # nobody holds the lock -> stale
    fi
    _pid_alive "$pid" || return 1
    _cmdline_ours "$pid" || return 1
    _holds_pid_file "$pid" || return 1
    printf '%s' "$pid"
}

systemd_available() {
    [[ "$USE_SYSTEMD" != no ]] && systemd_is_init && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}
# The unit is active AND it is the process we manage: when our PID file names a running launcher,
# it must be the unit's MainPID (otherwise the unit runs something else, e.g. another port).
systemd_active() {
    systemd_available && systemctl --user is-active --quiet "$UNIT" 2>/dev/null || return 1
    local pid main
    pid="$(running_pid)" || return 0
    main="$(systemctl --user show -p MainPID --value "$UNIT" 2>/dev/null)"
    [[ "$main" == "$pid" ]]
}
systemd_enabled() { systemd_available && systemctl --user is-enabled --quiet "$UNIT" 2>/dev/null; }

# Scratch dir for HTTP bodies (passed to python as files, not argv). Removed on exit of the
# (sub)shell that created it.
_TMPD=""
_tmpdir_init() {
    [[ -n "$_TMPD" && -d "$_TMPD" ]] && return 0
    _TMPD="$(mktemp -d "${TMPDIR:-/tmp}/carvera-web-check.XXXXXX")" || return 1
    # shellcheck disable=SC2064  # expand now: the path is fixed
    trap "rm -rf '$_TMPD'" EXIT
}

# Safety check against /api/state (+ /api/jobs). 0 = safe, 2 = unsafe (reasons printed), 3 = cannot verify.
safety_check() {
    local d rc
    _tmpdir_init || { echo "  - nelze vytvořit dočasný adresář"; return 3; }
    d="$_TMPD"
    if ! curl -fsS --max-time 4 -o "$d/state.json" "$(base_url)/api/state" 2>/dev/null; then
        echo "  - web na $(base_url) neodpovídá (/api/state)"
        return 3
    fi
    if ! curl -fsS --max-time 4 -o "$d/jobs.json" "$(base_url)/api/jobs" 2>/dev/null; then
        echo "  - web na $(base_url) neodpovídá (/api/jobs) – nelze ověřit, zda se negeneruje G-code"
        return 3
    fi
    "$CHECK_PY" -I "$CHECK_SCRIPT" check "$d/state.json" "$d/jobs.json" 2>/dev/null; rc=$?
    case "$rc" in 0|2|3) return "$rc" ;; *) echo "  - kontrola stavu selhala (python exit $rc)"; return 3 ;; esac
}

# Does the web on the port report the fake adapter ("fake": true in /api/state)?
web_is_fake() {
    local d
    _tmpdir_init || return 1
    d="$_TMPD"
    curl -fsS --max-time 4 -o "$d/fake_state.json" "$(base_url)/api/state" 2>/dev/null || return 1
    "$CHECK_PY" -I "$CHECK_SCRIPT" fake "$d/fake_state.json" >/dev/null 2>&1
}

# A restart of a fake server would start the REAL launcher (which connects to the CNC). Only allowed
# with CARVERA_WEB_ALLOW_FAKE=1 (tests, together with a CARVERA_WEB_PYTHON wrapper).
refuse_fake_restart() {
    web_is_fake || return 0
    [[ "${CARVERA_WEB_ALLOW_FAKE:-0}" == 1 ]] && { say "na $(base_url) běží fake server (CARVERA_WEB_ALLOW_FAKE=1)."; return 0; }
    err "ODMÍTNUTO: na $(base_url) běží fake server (\"fake\": true) – restart by místo něj spustil skutečný"
    err "Controller, který se připojí ke stroji. Fake zastav sám (Ctrl+C / kill), nebo nastav CARVERA_WEB_ALLOW_FAKE=1."
    exit 1
}

# Run the check and decide. Returns 0 if we may proceed; exits 2/3 otherwise.
# $2 = "quiet": print nothing on success (re-check right before the stop signal).
check_or_refuse() {
    local action="$1" mode="${2:-}" out rc
    if [[ "$FORCE" == 1 ]]; then
        [[ "$mode" == quiet ]] || say "--force: stav stroje nekontroluji."
        return 0
    fi
    out="$(safety_check)"; rc=$?
    case "$rc" in
        0)
            if [[ "$mode" == quiet ]]; then say "kontrola stavu těsně před zastavením OK."
            else say "kontrola stavu OK:"; printf '%s\n' "$out"; fi
            return 0 ;;
        2)
            err "ODMÍTNUTO: $action teď není bezpečný, protože:"
            printf '%s\n' "$out" >&2
            err "Počkej, až stroj skončí (Idle), nebo použij --force (na vlastní riziko – Controller ztratí spojení se strojem)."
            exit 2 ;;
        *)
            err "ODMÍTNUTO: nelze ověřit stav stroje ($(base_url)):"
            [[ -n "$out" ]] && printf '%s\n' "$out" >&2
            err "Pokud víš, že stroj nic nedělá, použij --force."
            exit 3 ;;
    esac
}

# Process exists and is not a zombie (an exited child of someone that did not reap it yet).
_pid_alive() {
    kill -0 "$1" 2>/dev/null || return 1
    local st
    st="$(sed -E 's/^.*\) ([A-Za-z]).*$/\1/' "/proc/$1/stat" 2>/dev/null)" || return 1
    [[ "$st" != Z && "$st" != X ]]
}

# Stop the process from the PID file: SIGINT, then SIGTERM after STOP_TIMEOUT. Returns 0 when gone.
stop_pid() {
    local pid="$1" i
    say "posílám SIGINT procesu $pid (čekám max. ${STOP_TIMEOUT} s)…"
    kill -INT "$pid" 2>/dev/null || return 0
    for ((i = 0; i < STOP_TIMEOUT * 2; i++)); do
        _pid_alive "$pid" || { say "zastaveno."; return 0; }
        sleep 0.5
    done
    say "proces nereaguje na SIGINT, posílám SIGTERM (čekám ${TERM_TIMEOUT} s)…"
    kill -TERM "$pid" 2>/dev/null || return 0
    for ((i = 0; i < TERM_TIMEOUT * 2; i++)); do
        _pid_alive "$pid" || { say "zastaveno."; return 0; }
        sleep 0.5
    done
    if [[ "$FORCE" == 1 ]]; then
        say "--force: posílám SIGKILL."
        kill -KILL "$pid" 2>/dev/null
        for ((i = 0; i < 10; i++)); do
            _pid_alive "$pid" || { say "zastaveno (SIGKILL)."; return 0; }
            sleep 0.2
        done
    fi
    err "proces $pid se nepodařilo zastavit – ukonči ho ručně (kill -9 $pid)."
    return 4
}

# Stop (systemd unit or PID file). Assumes the safety check already passed; re-checks right before
# the signal is sent (the machine may have started something in between).
do_stop() {
    local pid action="${1:-stop}"
    if systemd_active; then
        if [[ "$DRY_RUN" == 1 ]]; then say "[dry-run] zastavil bych: systemctl --user stop $UNIT"; return 0; fi
        check_or_refuse "$action" quiet
        say "systemctl --user stop $UNIT"
        systemctl --user stop "$UNIT" || return 4
        return 0
    fi
    if pid="$(running_pid)"; then
        if [[ "$DRY_RUN" == 1 ]]; then say "[dry-run] zastavil bych proces $pid (SIGINT, po ${STOP_TIMEOUT} s SIGTERM)"; return 0; fi
        check_or_refuse "$action" quiet
        stop_pid "$pid"
        return $?
    fi
    say "launcher neběží (PID soubor $PID_FILE)."
    return 0
}

# Make DISPLAY/XAUTHORITY of the graphical session available. From SSH (SSH_CONNECTION set) prefer
# the session's variables from the systemd user manager over a forwarded DISPLAY (X11 forwarding would
# put the Controller window on the remote machine and kill it with the SSH session).
# Without systemd (no user manager): the first local X server socket ($X11_DIR/X<n>) as DISPLAY=:<n>,
# XAUTHORITY ~/.Xauthority if it exists.
# $1 = "report": only print what would be used, change nothing.
_local_x_display() {
    local s
    for s in "$X11_DIR"/X[0-9]*; do
        [[ -S "$s" ]] || continue
        printf ':%s' "${s##*/X}"
        return 0
    done
    return 1
}

ensure_display() {
    local mode="${1:-}" line sd_display="" sd_wayland="" vars=()
    if systemd_is_init && command -v systemctl >/dev/null 2>&1; then
        while IFS= read -r line; do
            case "$line" in
                DISPLAY=*) sd_display="${line#DISPLAY=}"; vars+=("$line") ;;
                WAYLAND_DISPLAY=*) sd_wayland="${line#WAYLAND_DISPLAY=}"; vars+=("$line") ;;
                XAUTHORITY=*|XDG_RUNTIME_DIR=*|DBUS_SESSION_BUS_ADDRESS=*|XDG_SESSION_TYPE=*|XDG_CURRENT_DESKTOP=*)
                    vars+=("$line") ;;
            esac
        done < <(systemctl --user show-environment 2>/dev/null)
    fi
    local use_sd=0 use_x=0 x_display=""
    local need_other=0
    if [[ -n "${SSH_CONNECTION:-}" ]] || [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then need_other=1; fi
    if [[ "$need_other" == 1 ]]; then
        if [[ -n "$sd_display$sd_wayland" ]]; then
            use_sd=1
        elif ! systemd_is_init && x_display="$(_local_x_display)"; then
            use_x=1
        fi
    fi
    if [[ "$mode" == report ]]; then
        if [[ "$use_sd" == 1 ]]; then
            say "[dry-run] grafická relace ze systemd --user: DISPLAY=${sd_display:-} WAYLAND_DISPLAY=${sd_wayland:-}"
        elif [[ "$use_x" == 1 ]]; then
            say "[dry-run] grafická relace z lokálního X serveru: DISPLAY=$x_display (XAUTHORITY ~/.Xauthority)"
        elif [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then
            say "[dry-run] grafická relace z prostředí: DISPLAY=${DISPLAY:-} WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-}"
        else
            say "[dry-run] VAROVÁNÍ: není dostupná grafická relace (DISPLAY / WAYLAND_DISPLAY) – start by selhal."
        fi
        return 0
    fi
    if [[ "$use_sd" == 1 ]]; then
        unset DISPLAY WAYLAND_DISPLAY
        for line in "${vars[@]}"; do export "${line?}"; done
    elif [[ "$use_x" == 1 ]]; then
        unset WAYLAND_DISPLAY
        export DISPLAY="$x_display"
        if [[ -f "${HOME:-/nonexistent}/.Xauthority" ]]; then export XAUTHORITY="$HOME/.Xauthority"; fi
        say "používám lokální X server DISPLAY=$DISPLAY (bez systemd; okno Controlleru se objeví na tomto notebooku)."
    fi
    [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]]
}

start_desc() {
    if systemd_enabled || systemd_active; then
        printf 'systemctl --user start %s' "$UNIT"
    else
        printf '(cd %s && setsid nohup %s -m carvera_web.launcher --port %s --pid-file %s %s)' \
            "$REPO_ROOT" "$PY" "$PORT" "$PID_FILE" "${EXTRA_ARGS[*]}"
    fi
}

# Something answers on the port, but it is not a launcher we manage (no locked PID file, no active
# unit): starting would only collide with it (and the new Controller would still connect to the CNC).
refuse_unmanaged_port() {
    port_in_use || return 0
    err "na portu $PORT ($CHECK_HOST) běží něco, co neumím zastavit (žádný launcher s PID souborem"
    err "$PID_FILE ani aktivní jednotka $UNIT) – nespouštím druhou instanci. Zastav to ručně."
    exit 1
}

# Serialise concurrent starts (autostart + a click on the desktop icon, two clicks …): the second one
# waits until the first one finished, then sees the running launcher. fd 9 is closed for the launcher.
_start_lock() {
    [[ "$DRY_RUN" == 1 ]] && return 0
    mkdir -p "$(dirname "$PID_FILE")" || return 1
    exec 9>>"$PID_FILE.startlock" || return 1
    flock -w $((START_TIMEOUT + STOP_TIMEOUT + TERM_TIMEOUT)) 9 && return 0
    err "jiný start / restart pořád běží (zámek $PID_FILE.startlock) – zkus to za chvíli znovu."
    return 1
}

do_start() {
    local pid out
    if pid="$(running_pid)"; then
        say "už běží (PID $pid) – nespouštím druhou instanci."
        return 0
    fi
    _start_lock || return 1
    if pid="$(running_pid)"; then
        say "už běží (PID $pid, spustil ho souběžný start) – nespouštím druhou instanci."
        return 0
    fi
    if systemd_enabled || systemd_active; then
        systemd_active || refuse_unmanaged_port
        if [[ "$DRY_RUN" == 1 ]]; then say "[dry-run] spustil bych: systemctl --user start $UNIT"; return 0; fi
        say "systemctl --user start $UNIT"
        systemctl --user start "$UNIT" || return 1
        wait_up "" && return 0
        err "jednotka nastartovala, ale web zatím neodpovídá – viz journalctl --user -u $UNIT"
        return 1
    fi
    refuse_unmanaged_port
    if [[ "$DRY_RUN" == 1 ]]; then
        require_py || return 1
        say "[dry-run] spustil bych: $(start_desc)"
        ensure_display report
        return 0
    fi
    require_py || return 1
    if ! ensure_display; then
        err "není dostupná grafická relace (DISPLAY / WAYLAND_DISPLAY) – Controller je GUI aplikace."
        return 1
    fi
    mkdir -p "$LOG_DIR" "$(dirname "$PID_FILE")"
    out="$LOG_DIR/launcher.out"
    if [[ -f "$out" ]] && (( $(stat -c %s "$out") > 5242880 )); then mv -f "$out" "$out.1"; fi
    printf '\n===== %s start (%s) =====\n' "$(date '+%F %T')" "$0" >> "$out"
    (
        cd "$REPO_ROOT" || exit 1
        exec setsid nohup "$PY" -m carvera_web.launcher --port "$PORT" --pid-file "$PID_FILE" "${EXTRA_ARGS[@]}" \
            >> "$out" 2>&1 < /dev/null 9>&-
    ) &
    CHILD_PID=$!  # setsid/nohup exec in place: this is the launcher's PID
    disown 2>/dev/null || true
    say "spouštím launcher (PID $CHILD_PID, výstup: $out)…"
    wait_up "$out"
}

# Wait until the PID file is locked and /api/state answers. Stops waiting early when the started
# child (CHILD_PID) or the unit died.
wait_up() {
    local out="$1" i pid
    for ((i = 0; i < START_TIMEOUT * 2; i++)); do
        if pid="$(running_pid)" && curl -fsS --max-time 2 "$(base_url)/api/state" >/dev/null 2>&1; then
            say "běží: PID $pid, $(base_url)"
            return 0
        fi
        if [[ -n "$CHILD_PID" ]] && ! _pid_alive "$CHILD_PID"; then
            err "launcher (PID $CHILD_PID) skončil hned po startu."
            [[ -n "$out" && -f "$out" ]] && { err "konec $out:"; tail -n 30 "$out" >&2; }
            return 1
        fi
        if [[ -z "$CHILD_PID" && "$USE_SYSTEMD" != no ]] && (( i > 4 )) \
            && [[ "$(systemctl --user show -p ActiveState --value "$UNIT" 2>/dev/null)" =~ ^(failed|inactive)$ ]]; then
            err "jednotka $UNIT neběží – viz journalctl --user -u $UNIT"
            return 1
        fi
        sleep 0.5
    done
    if pid="$(running_pid)"; then
        err "launcher běží (PID $pid), ale web na $(base_url) neodpovídá – viz $LOG_DIR/carvera_web.log"
        return 1
    fi
    err "launcher se nespustil."
    [[ -n "$out" && -f "$out" ]] && { err "konec $out:"; tail -n 30 "$out" >&2; }
    return 1
}

# ---------------------------------------------------------------------------------- XDG autostart
# carvera-web-start.sh --autostart runs at login (Xfce/GNOME autostart), without a terminal and maybe
# before the X server accepts clients: everything goes to $LOG_DIR/autostart.log, it waits
# CARVERA_WEB_AUTOSTART_DELAY s and then up to CARVERA_WEB_DISPLAY_WAIT s for the display.

# Is the display usable? Local X (:N) = its socket in X11_DIR exists (or `xset q` answers);
# Wayland = the socket in XDG_RUNTIME_DIR exists; anything else (remote DISPLAY) is trusted.
_display_ready() {
    if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then
        if [[ "$WAYLAND_DISPLAY" == /* ]]; then [[ -S "$WAYLAND_DISPLAY" ]] && return 0
        elif [[ -n "${XDG_RUNTIME_DIR:-}" && -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]; then return 0
        fi
    fi
    local d="${DISPLAY:-}"
    [[ -n "$d" ]] || return 1
    if [[ "$d" =~ ^(unix)?:([0-9]+)(\.[0-9]+)?$ ]]; then
        [[ -S "$X11_DIR/X${BASH_REMATCH[2]}" ]] && return 0
        command -v xset >/dev/null 2>&1 && timeout 3 xset q >/dev/null 2>&1 && return 0
        return 1
    fi
    return 0
}

autostart_prepare() {
    local delay="${CARVERA_WEB_AUTOSTART_DELAY:-3}" wait="${CARVERA_WEB_DISPLAY_WAIT:-60}" i
    _int_in "$delay" 0 600 || delay=3
    _int_in "$wait" 0 3600 || wait=60
    if mkdir -p "$LOG_DIR" 2>/dev/null; then
        exec >> "$LOG_DIR/autostart.log" 2>&1
    fi
    printf '\n===== %s autostart (%s, DISPLAY=%s) =====\n' "$(date '+%F %T')" "$0" "${DISPLAY:-}"
    (( 10#$delay > 0 )) && sleep "$((10#$delay))"
    for ((i = 0; i <= 10#$wait; i++)); do
        if [[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]]; then ensure_display >/dev/null 2>&1 || true; fi
        if _display_ready; then
            (( i > 0 )) && say "displej ${DISPLAY:-${WAYLAND_DISPLAY:-}} je připravený po ${i} s."
            return 0
        fi
        (( i < 10#$wait )) && sleep 1
    done
    err "grafický displej (DISPLAY=${DISPLAY:-}) není ani po ${wait} s připravený – hub nespouštím."
    return 1
}

# Best-effort desktop notification after a failed autostart (no terminal is there to show errors).
autostart_failed() {
    command -v notify-send >/dev/null 2>&1 || return 0
    timeout 5 notify-send -u critical -i dialog-error "Carvera HUB se nespustil" \
        "Podrobnosti: $LOG_DIR/autostart.log. Zkus ikonu \"Carvera HUB\" na ploše." >/dev/null 2>&1 || true
}
