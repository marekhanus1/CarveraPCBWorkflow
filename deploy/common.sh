# shellcheck shell=bash
# Shared code for carvera-web-{start,stop,restart}.sh (sourced, not executed).
#
# Configuration (all optional), in this order of precedence:
#   command line (--port, --pid-file, ...)  >  environment  >  deploy/carvera-web.conf  >  defaults
#   CARVERA_WEB_PORT (8765), CARVERA_WEB_HOST (127.0.0.1), CARVERA_WEB_ALLOW_HOSTS,
#   CARVERA_WEB_PID_FILE (carvera_web/run/launcher.pid), CARVERA_WEB_LOG_DIR (carvera_web/logs),
#   CARVERA_WEB_PYTHON (carvera_web/.venv/bin/python), CARVERA_WEB_UNIT (carvera-web.service)
#
# Exit codes: 0 OK | 1 chyba | 2 odmítnuto (stroj pracuje, použij --force) |
#             3 stav nelze ověřit (web neodpovídá) | 4 proces nejde zastavit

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
PY="${CARVERA_WEB_PYTHON:-$REPO_ROOT/carvera_web/.venv/bin/python}"
UNIT="${CARVERA_WEB_UNIT:-carvera-web.service}"
FORCE=0
DRY_RUN=0
USE_SYSTEMD=auto
STOP_TIMEOUT=30
START_TIMEOUT=60
EXTRA_ARGS=()

say() { printf 'carvera-web: %s\n' "$*"; }
err() { printf 'carvera-web: %s\n' "$*" >&2; }

usage_common() {
    cat <<'USAGE'
Volby:
  --port N         port webu (výchozí 8765 / CARVERA_WEB_PORT)
  --pid-file F     PID soubor launcheru (výchozí carvera_web/run/launcher.pid)
  --force          nekontrolovat stav stroje (může přerušit spojení Controlleru se strojem!)
  --dry-run        jen zkontrolovat a vypsat, co by se udělalo; nic nezastaví ani nespustí
  --no-systemd     ignorovat systemd --user jednotku, pracovat přímo s procesem (PID soubor)
  --timeout S      jak dlouho čekat na ukončení po SIGINT (výchozí 30 s)
  -- ARGY          (jen start/restart) další argumenty pro launcher, např. -- --host 0.0.0.0
USAGE
}

parse_args() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --port) PORT="$2"; shift 2 ;;
            --port=*) PORT="${1#*=}"; shift ;;
            --pid-file) PID_FILE="$2"; shift 2 ;;
            --pid-file=*) PID_FILE="${1#*=}"; shift ;;
            --force) FORCE=1; shift ;;
            --dry-run) DRY_RUN=1; shift ;;
            --no-systemd) USE_SYSTEMD=no; shift ;;
            --timeout) STOP_TIMEOUT="$2"; shift 2 ;;
            --autostart) shift ;;  # marker used by the .desktop entry (logs only)
            -h|--help) usage; exit 0 ;;
            --) shift; EXTRA_ARGS=("$@"); break ;;
            *) err "neznámá volba: $1"; usage >&2; exit 1 ;;
        esac
    done
    [[ "$PORT" =~ ^[0-9]+$ ]] || { err "neplatný port: $PORT"; exit 1; }
    [[ -x "$PY" ]] || PY="$(command -v python3)"
}

base_url() { printf 'http://%s:%s' "$CHECK_HOST" "$PORT"; }

# PID of the running launcher, or nothing. Running = PID file exists, is flock-ed by a live process
# whose command line is ours (a stale PID file after a crash is not locked any more).
running_pid() {
    [[ -f "$PID_FILE" ]] || return 1
    local pid
    pid="$(tr -dc '0-9' < "$PID_FILE" 2>/dev/null)"
    [[ -n "$pid" ]] || return 1
    if flock -n "$PID_FILE" true 2>/dev/null; then
        return 1  # nobody holds the lock -> stale
    fi
    kill -0 "$pid" 2>/dev/null || return 1
    tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q 'carvera_web' || return 1
    printf '%s' "$pid"
}

systemd_available() {
    [[ "$USE_SYSTEMD" != no ]] && command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}
systemd_active() { systemd_available && systemctl --user is-active --quiet "$UNIT" 2>/dev/null; }
systemd_enabled() { systemd_available && systemctl --user is-enabled --quiet "$UNIT" 2>/dev/null; }

# Safety check against /api/state (+ /api/jobs). 0 = safe, 2 = unsafe (reasons printed), 3 = cannot verify.
safety_check() {
    local state jobs
    if ! state="$(curl -fsS --max-time 4 "$(base_url)/api/state" 2>/dev/null)"; then
        return 3
    fi
    jobs="$(curl -fsS --max-time 4 "$(base_url)/api/jobs" 2>/dev/null || echo '[]')"
    "$PY" - "$state" "$jobs" <<'PYEOF'
import json, sys
try:
    s = json.loads(sys.argv[1])
except ValueError:
    print("  - /api/state nevrátil platný JSON")
    sys.exit(3)
try:
    jobs = json.loads(sys.argv[2])
except ValueError:
    jobs = []
reasons = []
st = str(s.get("state") or "")
prog = (s.get("progress") or {}).get("percent", 0)
fname = s.get("file") or "?"
if s.get("playing"):
    reasons.append("běží úloha %s (%s %%)" % (fname, prog))
if st == "Tool":
    reasons.append("stroj čeká na výměnu nástroje (stav Tool) – potvrzuje se v Controlleru")
elif st in ("Run", "Hold", "Pause", "Home", "Homing", "Jog"):
    reasons.append("stroj je ve stavu %s" % st)
up = s.get("upload") or {}
if s.get("upload_in_progress") or up.get("state") == "uploading":
    reasons.append("probíhá přenos souboru do Carvery (%s)" % (up.get("file") or "?"))
elif s.get("busy"):
    reasons.append("Controller právě přenáší / načítá soubor")
gen = [j.get("name") or j.get("id") for j in jobs if isinstance(j, dict) and j.get("status") == "generating"]
if gen:
    reasons.append("generuje se G-code (job %s)" % ", ".join(map(str, gen)))
print("  stav: %s, připojeno: %s, playing: %s" % (st or "?", bool(s.get("connected")), bool(s.get("playing"))))
for r in reasons:
    print("  - " + r)
sys.exit(2 if reasons else 0)
PYEOF
}

# Run the check and decide. Returns 0 if we may proceed.
check_or_refuse() {
    local action="$1" out rc
    if [[ "$FORCE" == 1 ]]; then
        say "--force: stav stroje nekontroluji."
        return 0
    fi
    out="$(safety_check)"; rc=$?
    case "$rc" in
        0) say "kontrola stavu OK:"; printf '%s\n' "$out"; return 0 ;;
        2)
            err "ODMÍTNUTO: $action teď není bezpečný, protože:"
            printf '%s\n' "$out" >&2
            err "Počkej, až stroj skončí (Idle), nebo použij --force (na vlastní riziko – Controller ztratí spojení se strojem)."
            exit 2 ;;
        *)
            err "ODMÍTNUTO: nelze ověřit stav stroje – web na $(base_url) neodpovídá."
            [[ -n "$out" ]] && printf '%s\n' "$out" >&2
            err "Pokud víš, že stroj nic nedělá, použij --force."
            exit 3 ;;
    esac
}

# Stop the process from the PID file: SIGINT, then SIGTERM after STOP_TIMEOUT. Returns 0 when gone.
stop_pid() {
    local pid="$1" i
    say "posílám SIGINT procesu $pid (čekám max. ${STOP_TIMEOUT} s)…"
    kill -INT "$pid" 2>/dev/null || return 0
    for ((i = 0; i < STOP_TIMEOUT * 2; i++)); do
        kill -0 "$pid" 2>/dev/null || { say "zastaveno."; return 0; }
        sleep 0.5
    done
    say "proces nereaguje na SIGINT, posílám SIGTERM (čekám 15 s)…"
    kill -TERM "$pid" 2>/dev/null || return 0
    for ((i = 0; i < 30; i++)); do
        kill -0 "$pid" 2>/dev/null || { say "zastaveno."; return 0; }
        sleep 0.5
    done
    if [[ "$FORCE" == 1 ]]; then
        say "--force: posílám SIGKILL."
        kill -KILL "$pid" 2>/dev/null
        sleep 1
        kill -0 "$pid" 2>/dev/null || return 0
    fi
    err "proces $pid se nepodařilo zastavit – ukonči ho ručně (kill -9 $pid)."
    return 4
}

# Stop (systemd unit or PID file). Assumes the safety check already passed.
do_stop() {
    local pid
    if systemd_active; then
        if [[ "$DRY_RUN" == 1 ]]; then say "[dry-run] zastavil bych: systemctl --user stop $UNIT"; return 0; fi
        say "systemctl --user stop $UNIT"
        systemctl --user stop "$UNIT" || return 4
        return 0
    fi
    if pid="$(running_pid)"; then
        if [[ "$DRY_RUN" == 1 ]]; then say "[dry-run] zastavil bych proces $pid (SIGINT, po ${STOP_TIMEOUT} s SIGTERM)"; return 0; fi
        stop_pid "$pid"
        return $?
    fi
    say "launcher neběží (PID soubor $PID_FILE)."
    return 0
}

ensure_display() {
    [[ -n "${DISPLAY:-}" || -n "${WAYLAND_DISPLAY:-}" ]] && return 0
    # e.g. started from SSH: borrow the graphical session's variables from the systemd user manager
    local line
    while IFS= read -r line; do
        case "$line" in
            DISPLAY=*|WAYLAND_DISPLAY=*|XAUTHORITY=*|XDG_RUNTIME_DIR=*|DBUS_SESSION_BUS_ADDRESS=*|XDG_SESSION_TYPE=*|XDG_CURRENT_DESKTOP=*)
                export "${line?}" ;;
        esac
    done < <(systemctl --user show-environment 2>/dev/null)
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

do_start() {
    local pid i out
    if pid="$(running_pid)"; then
        say "už běží (PID $pid) – nespouštím druhou instanci."
        return 0
    fi
    if systemd_enabled || systemd_active; then
        if [[ "$DRY_RUN" == 1 ]]; then say "[dry-run] spustil bych: systemctl --user start $UNIT"; return 0; fi
        say "systemctl --user start $UNIT"
        systemctl --user start "$UNIT" || return 1
        wait_up "" && return 0
        err "jednotka nastartovala, ale web zatím neodpovídá – viz journalctl --user -u $UNIT"
        return 1
    fi
    if [[ "$DRY_RUN" == 1 ]]; then
        say "[dry-run] spustil bych: $(start_desc)"
        return 0
    fi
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
            >> "$out" 2>&1 < /dev/null
    ) &
    disown 2>/dev/null || true
    say "spouštím launcher (výstup: $out)…"
    wait_up "$out"
}

# Wait until the PID file is locked and /api/state answers.
wait_up() {
    local out="$1" i pid
    for ((i = 0; i < START_TIMEOUT * 2; i++)); do
        if pid="$(running_pid)" && curl -fsS --max-time 2 "$(base_url)/api/state" >/dev/null 2>&1; then
            say "běží: PID $pid, $(base_url)"
            return 0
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
